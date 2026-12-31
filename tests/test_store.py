"""Persistence, including the inversion that matters."""

from __future__ import annotations

import io
import json
import types
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import google.cloud.storage
import pytest
import requests
import urllib3
from google.api_core.exceptions import (
    Forbidden,
    NotFound,
    PreconditionFailed,
    ServiceUnavailable,
)
from google.auth.credentials import AnonymousCredentials

from finances import settings as settings_module
from finances import store
from finances.model import Document, Line


def _with_income(name: str) -> Callable[[Document], Document]:
    """A pure change, as `update` requires: a fixed id, so a retry writes the same line."""

    def change(document: Document) -> Document:
        return document.model_copy(
            update={"income": [*document.income, Line(id=name, name=name, amount_pence=100)]}
        )

    return change


# --- the local file -----------------------------------------------------------


def test_a_missing_file_is_a_first_run_not_a_failure():
    document, generation = store.load()
    assert document == Document()
    assert generation is None


def test_a_saved_document_reads_back(doc):
    store.save(doc)
    assert store.load()[0] == doc


def test_update_applies_and_persists(doc):
    store.save(doc)
    store.update(_with_income("Bonus"))
    assert [line.name for line in store.load()[0].income][-1] == "Bonus"


def test_a_corrupt_document_raises_rather_than_starting_fresh():
    """The failure this exists to prevent: an empty document written over real savings."""
    store.local_path().write_text("{ this is not json", encoding="utf-8")
    with pytest.raises((json.JSONDecodeError, ValueError)):
        store.load()


def test_a_local_save_returns_no_generation(doc):
    """A local file has no generation, and None is what callers read as "none"."""
    assert store.save(doc) is None


def test_a_local_write_is_atomic(doc):
    """Written via a temp file and renamed, so no stray temp file survives a write."""
    store.save(doc)
    path = store.local_path()
    assert path.exists()
    assert list(path.parent.glob("*.tmp")) == []


# --- the bucket --------------------------------------------------------------
#
# Everything above runs against the local file, which is what `make run` uses.
# What follows is the path that runs on Google Cloud, faked at
# `google.cloud.storage.Client`; the fake enforces generation preconditions
# itself, as the service does. Worth faking rather than leaving uncovered
# because this is where the inversion lives (a failed read must raise, and a
# write that lost its race must be reported), and the local path exercises
# neither.

BUCKET = "test-state-bucket"


class _FakeBucketStore:
    def __init__(self) -> None:
        self.projects: list[str | None] = []
        self.bucket_name = ""
        self.bucket_exists = True
        self.objects: dict[str, tuple[bytes, int]] = {}
        self.uploads: list[dict] = []
        self.download_raises: Exception | None = None
        self.upload_raises: list[Exception] = []
        # Another writer, landing just before the next upload is judged.
        self.before_upload: list[Callable[[], None]] = []

    def put(self, name: str, content: bytes) -> int:
        generation = self.objects.get(name, (b"", 1000))[1] + 1
        self.objects[name] = (content, generation)
        return generation

    def content(self, name: str = "finances.json") -> bytes:
        return self.objects[name][0]


class _FakeBlob:
    def __init__(self, store_: _FakeBucketStore, name: str) -> None:
        self._store = store_
        self.name = name
        self.generation: int | None = None

    def download_as_bytes(self) -> bytes:
        if self._store.download_raises is not None:
            raise self._store.download_raises
        if not self._store.bucket_exists or self.name not in self._store.objects:
            raise NotFound("not there")
        content, self.generation = self._store.objects[self.name]
        return content

    def upload_from_string(
        self, data: bytes | str, content_type: str, if_generation_match: int | None = None
    ) -> None:
        body = data.encode("utf-8") if isinstance(data, str) else data
        self._store.uploads.append({"name": self.name, "match": if_generation_match})
        if self._store.before_upload:
            self._store.before_upload.pop(0)()
        if self._store.upload_raises:
            raise self._store.upload_raises.pop(0)
        if not self._store.bucket_exists:
            raise NotFound("no such bucket")
        current = self._store.objects.get(self.name, (b"", 0))[1]
        if if_generation_match is not None and if_generation_match != current:
            raise PreconditionFailed("the generation moved")
        self.generation = self._store.put(self.name, body)


@pytest.fixture
def bucket(monkeypatch):
    """Point the store at a fake bucket and hand it back."""
    monkeypatch.setenv("STATE_BUCKET", BUCKET)
    monkeypatch.setenv("GCP_PROJECT", "test-project")
    settings_module.settings.cache_clear()
    fake = _FakeBucketStore()

    class _Client:
        def __init__(self, project: str | None = None) -> None:
            fake.projects.append(project)

        def bucket(self, name: str) -> object:
            fake.bucket_name = name
            return types.SimpleNamespace(blob=lambda blob_name: _FakeBlob(fake, blob_name))

        def list_blobs(self, name: str, prefix: str, max_results: int) -> list[str]:
            if not fake.bucket_exists:
                raise NotFound("no such bucket")
            return [n for n in fake.objects if n.startswith(prefix)][:max_results]

    monkeypatch.setattr(google.cloud.storage, "Client", _Client)
    return fake


def _stored(document: Document) -> bytes:
    return document.to_json().encode("utf-8")


def test_the_document_is_finances_json_in_the_state_bucket(bucket):
    store.save(Document())
    assert bucket.bucket_name == BUCKET
    assert list(bucket.objects) == ["finances.json"]
    assert bucket.projects == ["test-project"]


def test_an_object_that_has_never_existed_is_a_first_run(bucket):
    """The one tolerated absence: no document yet is not a lost document."""
    document, generation = store.load()
    assert document == Document()
    assert generation is None


def test_a_missing_bucket_raises_rather_than_reading_as_empty(bucket):
    """A mistyped bucket must not look like a first run."""
    bucket.bucket_exists = False
    with pytest.raises(NotFound):
        store.load()
    with pytest.raises(NotFound):
        store.load_raw()


@pytest.mark.parametrize("error", [ServiceUnavailable("down"), Forbidden("no access")])
def test_an_unreadable_object_raises_rather_than_reading_as_empty(bucket, error):
    """Swallowed, this would hand back an empty document for the next save to write."""
    bucket.download_raises = error
    with pytest.raises(type(error)):
        store.load()
    with pytest.raises(type(error)):
        store.load_raw()


def test_a_read_hands_back_the_generation_to_write_against(bucket, doc):
    generation = bucket.put("finances.json", _stored(doc))
    assert store.load() == (doc, generation)


def test_a_first_write_only_creates(bucket):
    """No generation means "this must be a create", which is what stops two first runs racing."""
    store.save(Document())
    assert bucket.uploads == [{"name": "finances.json", "match": 0}]


def test_a_first_write_never_replaces_an_existing_document(bucket, doc):
    existing = _stored(doc)
    bucket.put("finances.json", existing)
    with pytest.raises(store.ConflictError):
        store.save(Document())
    assert bucket.content() == existing


def test_a_later_write_matches_the_generation_it_read(bucket):
    generation = bucket.put("finances.json", _stored(Document()))
    written = store.save(_with_income("Bonus")(Document()), generation)
    assert bucket.uploads[0]["match"] == generation
    assert written == bucket.objects["finances.json"][1]


def test_a_write_against_a_stale_generation_is_a_conflict_and_changes_nothing(bucket, doc):
    stale = bucket.put("finances.json", _stored(Document()))
    newer = _stored(doc)
    bucket.put("finances.json", newer)
    with pytest.raises(store.ConflictError):
        store.save(Document(), stale)
    assert bucket.content() == newer


@pytest.mark.parametrize("error", [ServiceUnavailable("down"), Forbidden("no access")])
def test_a_failed_write_raises(bucket, error):
    bucket.upload_raises = [error]
    with pytest.raises(type(error)):
        store.save(Document())


def test_update_retries_once_against_the_newer_document(bucket, doc):
    """Two browsers at once costs a retry, not a payday."""
    read = bucket.put("finances.json", _stored(doc))
    bucket.upload_raises = [PreconditionFailed("moved")]

    updated = store.update(_with_income("Bonus"))

    assert updated.income[-1].name == "Bonus"
    assert len(bucket.uploads) == 2
    # The second attempt read again first, so it wrote against the fresh generation.
    assert bucket.uploads[1]["match"] == read


def test_update_gives_up_after_the_second_conflict(bucket, doc):
    """Two in a row is not contention any more, and retrying forever would hide it."""
    bucket.put("finances.json", _stored(doc))
    bucket.upload_raises = [PreconditionFailed("moved"), PreconditionFailed("again")]

    with pytest.raises(store.ConflictError):
        store.update(_with_income("Bonus"))
    assert len(bucket.uploads) == 2


def test_the_retry_applies_the_change_to_what_the_other_writer_left(bucket, doc):
    """`update` re-runs `change` against the newer document, which is why it must be pure."""
    bucket.put("finances.json", _stored(doc))
    bucket.before_upload = [
        lambda: bucket.put("finances.json", _stored(_with_income("Theirs")(doc)))
    ]

    store.update(_with_income("Mine"))

    written = Document.from_json(bucket.content().decode("utf-8"))
    assert [line.name for line in written.income][-2:] == ["Theirs", "Mine"]
    assert len(bucket.uploads) == 2


def test_load_raw_returns_the_object_exactly_as_stored(bucket):
    """The backup copies bytes, not this version's re-serialisation of them."""
    bucket.put("finances.json", b'{"pots": [],  "odd spacing": 1}')
    assert store.load_raw() == b'{"pots": [],  "odd spacing": 1}'


def test_load_raw_of_an_object_that_never_existed_is_none(bucket):
    assert store.load_raw() is None


def test_load_raw_reads_the_local_file_without_a_bucket():
    assert store.load_raw() is None
    store.local_path().write_bytes(b"document bytes")
    assert store.load_raw() == b"document bytes"


@pytest.mark.parametrize("marker", ["K_SERVICE", "CLOUD_RUN_JOB"])
def test_on_cloud_run_no_bucket_is_an_error_not_a_local_file(monkeypatch, marker):
    """A file there goes with the instance, and an empty one reads as a first run."""
    monkeypatch.setenv(marker, "finances")
    for operation in (store.load, lambda: store.save(Document()), store.load_raw):
        with pytest.raises(RuntimeError, match="STATE_BUCKET"):
            operation()
    assert not store.local_path().exists()


# --- the real client library -------------------------------------------------
#
# The conflict check rests on the library reporting the generation it downloaded
# and sending it back, which the fake above takes on trust.


class _Session(requests.Session):
    """The HTTP the library sends, answered with no network."""

    is_mtls = False

    def __init__(self, upload_status: int = 200) -> None:
        super().__init__()
        self.sent: list[tuple[str, str]] = []
        self.upload_status = upload_status

    def request(self, method: str, url: str, *args: object, **kwargs: object) -> requests.Response:  # type: ignore[override]
        self.sent.append((method, url))
        if method == "GET":
            return self.answer(
                method, url, 200, Document().to_json(), {"X-Goog-Generation": "1234"}
            )
        return self.answer(method, url, self.upload_status, '{"generation": "1235"}')

    def answer(
        self, method: str, url: str, status: int, text: str, headers: dict[str, str] | None = None
    ) -> requests.Response:
        body = text.encode("utf-8")
        response = requests.Response()
        response.request = requests.Request(method, url).prepare()
        response.status_code = status
        response.headers["Content-Type"] = "application/json"
        response.headers["Content-Length"] = str(len(body))
        response.headers.update(headers or {})
        response.raw = urllib3.HTTPResponse(
            body=io.BytesIO(body), headers=response.headers, preload_content=False
        )
        return response


def _real_client(monkeypatch, session: _Session) -> None:
    client = google.cloud.storage.Client(
        project="test-project", credentials=AnonymousCredentials(), _http=session
    )
    monkeypatch.setenv("STATE_BUCKET", BUCKET)
    settings_module.settings.cache_clear()
    monkeypatch.setattr(store, "storage_client", lambda: client)


def _preconditions(session: _Session) -> list[list[str]]:
    return [
        parse_qs(urlsplit(url).query)["ifGenerationMatch"]
        for method, url in session.sent
        if method != "GET"
    ]


def test_the_library_writes_back_the_generation_it_read(monkeypatch):
    session = _Session()
    _real_client(monkeypatch, session)

    document, generation = store.load()
    assert generation == 1234
    assert store.save(document, generation) == 1235
    store.save(document)
    assert _preconditions(session) == [["1234"], ["0"]]


def test_the_librarys_precondition_failure_is_a_conflict(monkeypatch):
    _real_client(monkeypatch, _Session(upload_status=412))
    with pytest.raises(store.ConflictError):
        store.save(Document(), 1234)


# --- the integrity guard --------------------------------------------------------


def _orphaned(doc: Document) -> Document:
    from datetime import date

    from finances.model import PotEntry

    doc.pot_entries.append(PotEntry(pot_id="nopot000", on=date(2026, 9, 1), amount_pence=100))
    return doc


def test_a_broken_document_is_refused_and_the_local_file_is_untouched(doc):
    """A route bug must not be able to put an orphaned entry in storage."""
    from appkit.integrity import IntegrityError

    store.save(doc)
    before = store.local_path().read_bytes()
    with pytest.raises(IntegrityError, match="points at no pot"):
        store.save(_orphaned(doc))
    assert store.local_path().read_bytes() == before


def test_a_broken_document_is_never_sent_to_the_bucket(bucket, doc):
    from appkit.integrity import IntegrityError

    with pytest.raises(IntegrityError):
        store.save(_orphaned(doc), 1001)
    assert bucket.uploads == []


def test_update_refuses_a_change_that_breaks_a_rule(doc):
    from appkit.integrity import IntegrityError

    store.save(doc)
    with pytest.raises(IntegrityError):
        store.update(_orphaned)
    assert store.load()[0] == doc


def test_a_violation_already_stored_does_not_block_unrelated_writes(doc):
    """Otherwise one old problem makes the app read-only, the repair included."""
    from finances import integrity

    broken = _orphaned(doc)
    store.local_path().write_text(broken.to_json(), encoding="utf-8")  # as if written before
    assert integrity.check(store.load()[0])  # it is broken

    store.update(_with_income("Bonus"))
    assert [line.name for line in store.load()[0].income][-1] == "Bonus"


def test_a_change_that_adds_a_second_violation_is_still_refused(doc):
    from datetime import date

    from appkit.integrity import IntegrityError

    from finances.model import PotEntry

    store.local_path().write_text(_orphaned(doc).to_json(), encoding="utf-8")

    def another(document: Document) -> Document:
        document.pot_entries.append(
            PotEntry(id="second00", pot_id="nopot000", on=date(2026, 9, 1), amount_pence=1)
        )
        return document

    with pytest.raises(IntegrityError, match="second00"):
        store.update(another)
