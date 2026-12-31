"""Saves when Cloud Storage misbehaves, through the app's forms and the real client library."""

from __future__ import annotations

import json
import random
import types
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient
from google.api_core.retry import retry_base, retry_unary
from httpx import Response
from test_double_saves import ADDS
from test_forms import submit, visible
from test_store import _real_client, _Session

from finances.api.main import create_app
from finances.model import Document, Pot, WealthAccount

Fault = Callable[["Google"], int | str | None]


class Google(_Session):
    """Cloud Storage holding one object, judging each upload's generation.

    `faults` run one per upload, `read_faults` one per read: each raises, returns an
    error status or a damaged body, or returns None to let the request through.
    """

    def __init__(self, document: Document) -> None:
        super().__init__()
        self.text = document.to_json()
        self.generation = 1000
        self.writes: list[str] = []
        self.faults: list[Fault] = []
        self.read_faults: list[Fault] = []
        self.uploading = ""
        self.expected = 0

    def request(self, method: str, url: str, *args: object, **kwargs: object) -> requests.Response:  # type: ignore[override]
        self.sent.append((method, url))
        if method == "GET":
            fault = self.read_faults.pop(0)(self) if self.read_faults else None
            if isinstance(fault, int):
                return self.answer(method, url, fault, "{}")
            body = self.text if fault is None else fault
            return self.answer(method, url, 200, body, {"X-Goog-Generation": str(self.generation)})
        self.uploading = _uploaded(kwargs["data"])
        self.expected = int(parse_qs(urlsplit(url).query)["ifGenerationMatch"][0])
        fault = self.faults.pop(0)(self) if self.faults else None
        status = fault if isinstance(fault, int) else self.write()
        return self.answer(method, url, status, json.dumps({"generation": str(self.generation)}))

    def write(self) -> int:
        """Judge the upload in hand as the service would."""
        if self.expected != self.generation:
            return 412
        self.store(self.uploading)
        return 200

    def store(self, text: str) -> None:
        self.text = text
        self.generation += 1
        self.writes.append(text)

    @property
    def document(self) -> Document:
        return Document.from_json(self.text)


def _uploaded(body: object) -> str:
    """The object inside a multipart upload, after its metadata."""
    assert isinstance(body, bytes)
    boundary = body.split(b"\r\n", 1)[0]
    return body.split(boundary)[2].split(b"\r\n\r\n", 1)[1].removesuffix(b"\r\n").decode()


def lost_reply(google: Google) -> None:
    """The upload is judged, but the connection drops before the answer."""
    google.write()
    raise requests.ConnectionError("connection reset")


def timeout(google: Google) -> None:
    raise requests.ReadTimeout("no answer")


def refused(status: int) -> Fault:
    return lambda google: status


def someone_else_adds(name: str) -> Fault:
    """Another writer lands just before the upload is judged."""

    def fault(google: Google) -> None:
        document = google.document
        document.pots.append(Pot(name=name))
        google.store(document.to_json())

    return fault


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch) -> None:
    """The library's back-off passes at once, its deadline included."""
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    clock = types.SimpleNamespace(sleep=sleep, monotonic=lambda: now[0])
    monkeypatch.setattr(retry_unary, "time", clock)
    monkeypatch.setattr(retry_base, "time", clock)


@pytest.fixture(autouse=True)
def _today(monkeypatch) -> None:
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 9, 20))


@pytest.fixture
def google(monkeypatch, doc) -> Google:
    session = Google(doc)
    _real_client(monkeypatch, session)
    return session


@pytest.fixture
def app(google, passcode) -> Iterator[TestClient]:
    """Signed in, and answering an unhandled error with a 500 as the server does."""
    from conftest import login_data

    with TestClient(
        create_app(), base_url="https://testserver", raise_server_exceptions=False
    ) as client:
        assert client.post("/login", data=login_data(client, passcode)).status_code == 200
        yield client


SAYS = {
    "spend": "Recorded £20",
    "valuation": "Valuation recorded",
    "move": "Moved £20 to Car",
    "transfer": "Saved",
}
MORE_ADDS = {
    "move": ("/pots/{pot}/transfer", "/pots/{pot}/transfer", {"amount": "20", "to": "{car}"}),
    "transfer": ("/payday", "/payday/transfers/add", {"label": "Joint", "amount": "5"}),
}


def things(document: Document) -> int:
    return sum(len(v) for v in document.model_dump().values() if isinstance(v, list))


@pytest.mark.parametrize("what", [*ADDS, *MORE_ADDS])
def test_an_add_whose_reply_was_lost_is_stored_once_and_confirmed(app, google, doc, what):
    page, action, typed = {**ADDS, **MORE_ADDS}[what]
    ids = {"pot": doc.pots[0].id, "car": doc.pots[1].id, "account": doc.wealth_accounts[0].id}
    typed = {name: value.format(**ids) for name, value in typed.items()}
    google.faults = [lost_reply]

    answer = submit(app, page.format(**ids), action.format(**ids), **typed)

    assert answer.status_code == 200 and len(google.writes) == 1
    assert things(google.document) == things(doc) + (2 if what == "move" else 1)
    assert "nothing added" not in visible(answer.text)
    assert SAYS.get(what, "Added") in visible(answer.text)


ARCHIVE = {"archive": "1"}
CHANGES: dict[str, tuple[str, str, dict[str, str], dict[str, str], str]] = {
    "edit a pot": ("/pots/{pot}/edit", "/pots/{pot}/edit", {}, {"name": "New"}, "Saved"),
    "edit a line": ("/monthly/{line}", "/monthly/{line}/edit", {}, {"amount": "7"}, "Saved"),
    "delete a line": ("/monthly/{line}", "/monthly/{line}/delete", {}, {}, "Deleted"),
    "edit a renewal": ("/renewals/{renewal}",) * 2 + ({}, {"company": "New"}, "Saved"),
    "archive a renewal": ("/renewals/{renewal}",) * 2 + (ARCHIVE, {}, "Archived"),
    "delete a renewal": ("/renewals/{old}", "/renewals/{old}/delete", {}, {}, "Deleted"),
    "archive an account": (
        "/wealth/{account}/edit",
        "/wealth/accounts/{account}",
        ARCHIVE,
        {},
        "Archived",
    ),
    "delete an account": (
        "/wealth/{closed}",
        "/wealth/accounts/{closed}/delete",
        {},
        {},
        "Deleted",
    ),
}


@pytest.mark.parametrize("what", CHANGES)
def test_a_change_whose_reply_was_lost_is_reported_as_done(app, google, doc, what):
    doc.renewals[1].archived = True
    doc.wealth_accounts.append(WealthAccount(company="Closed", archived=True))
    google.text = doc.to_json()
    ids = {
        "pot": doc.pots[0].id,
        "line": doc.outgoings[0].id,
        "renewal": doc.renewals[0].id,
        "old": doc.renewals[1].id,
        "account": doc.wealth_accounts[0].id,
        "closed": doc.wealth_accounts[-1].id,
    }
    page, action, button, typed, says = CHANGES[what]
    google.faults = [lost_reply]

    answer = submit(app, page.format(**ids), action.format(**ids), button, **typed)

    assert answer.status_code == 200, visible(answer.text)[:300]
    assert says in visible(answer.text)
    assert google.document != doc and len(google.writes) == 1


def add_boat(app: TestClient) -> Response:
    return submit(app, "/pots/add", "/pots/add", name="Boat")


def pots(google: Google) -> list[str]:
    return [p.name for p in google.document.pots if p.name not in ("Holidays", "Car", "Savings")]


def test_a_reply_lost_after_a_real_conflict_is_still_confirmed(app, google):
    google.faults = [someone_else_adds("Theirs"), lost_reply]
    answer = add_boat(app)
    assert answer.status_code == 200, "refused though it was stored"
    assert "Added" in visible(answer.text)
    assert pots(google) == ["Theirs", "Boat"]


def test_a_change_made_at_the_same_moment_as_another_keeps_both(app, google):
    google.faults = [someone_else_adds("Theirs")]
    assert "Added" in visible(add_boat(app).text)
    assert pots(google) == ["Theirs", "Boat"]


def test_two_real_conflicts_in_a_row_say_it_was_not_saved(app, google):
    google.faults = [someone_else_adds("Theirs"), someone_else_adds("Theirs too")]
    answer = add_boat(app)
    assert answer.status_code == 409
    assert "this was not saved. Try again." in visible(answer.text)
    assert pots(google) == ["Theirs", "Theirs too"]


FOREVER = 1000


@pytest.mark.parametrize(
    "fault",
    [timeout, *map(refused, (400, 403, 404, 429, 503))],
    ids=["timeout", "cut-off upload", "no access", "no bucket", "too many", "down"],
)
def test_a_save_that_never_lands_is_not_reported_as_saved(app, google, fault):
    google.faults = [fault] * FOREVER
    answer = add_boat(app)
    assert answer.status_code == 500 and "Added" not in visible(answer.text)
    assert google.writes == []


@pytest.mark.parametrize(
    "fault", [timeout, refused(429), refused(503)], ids=["timeout", "too many", "down"]
)
def test_a_brief_fault_costs_the_person_nothing(app, google, fault):
    google.faults, google.read_faults = [fault], [lambda google: None, fault]
    assert "Added" in visible(add_boat(app).text)
    assert pots(google) == ["Boat"]


def test_a_lost_reply_that_cant_be_checked_is_not_reported_as_saved(app, google):
    page = app.get("/pots/add").text
    google.faults = [lost_reply]
    google.read_faults = [lambda google: None, *[timeout] * FOREVER]
    answer = submit(app, page, "/pots/add", name="Boat")
    assert answer.status_code == 500 and not answer.history, "it went on to the next page"


@pytest.mark.parametrize(
    "fault",
    [
        timeout,
        *map(refused, (403, 404, 429, 503)),
        lambda google: google.text[: len(google.text) // 2],
        lambda google: "",
    ],
    ids=["timeout", "no access", "no bucket", "too many", "down", "cut off", "nothing sent"],
)
def test_a_failed_read_is_an_error_not_an_empty_document(app, google, fault):
    page = app.get("/pots/add").text
    google.read_faults = [fault] * FOREVER
    assert app.get("/pots").status_code == 500
    assert submit(app, page, "/pots/add", name="Boat").status_code == 500
    assert google.writes == []


UPLOAD_FAULTS = [lost_reply, timeout, *map(refused, (403, 429, 503))]
READ_FAULTS = [timeout, *map(refused, (403, 429, 503))]


@pytest.mark.parametrize("seed", range(5))
def test_whatever_fails_a_save_reported_as_done_is_stored_exactly_once(app, google, seed):
    chance = random.Random(seed)  # noqa: S311
    held: dict[str, set[int]] = {}  # how many of each there may be
    trace: list[str] = []

    def someone_else(google: Google) -> None:
        name = f"theirs {len(held)}"
        someone_else_adds(name)(google)
        held[name] = {1}
        trace.append(name)

    def some(faults: list[Fault], share: float) -> list[Fault]:
        return [
            chance.choice(faults) if chance.random() < share else lambda google: None
            for _ in range(6)
        ]

    for step in range(40):
        google.faults = some([*UPLOAD_FAULTS, someone_else, someone_else], 0.5)
        google.read_faults = some(READ_FAULTS, 0.1)
        there = [p.id for p in google.document.pots if held.get(p.name) == {1}]
        if there and chance.random() < 0.3:
            pot = chance.choice(there)
            name = next(p.name for p in google.document.pots if p.id == pot)
            action, typed, done = f"/pots/{pot}/edit", {"name": f"{name}, renamed"}, {0}
        else:
            name = f"mine {step}"
            once = f"{chance.getrandbits(32):08x}"
            action, typed, done = "/pots/add", {"name": name, "once": once}, {1}
        status = app.post(action, data=typed, follow_redirects=False).status_code
        trace.append(f"{action} {typed}: {status}")
        held[name] = done if status == 303 else {0, 1}
        if done == {0}:
            held[typed["name"]] = {1} if status == 303 else {0, 1}

        stored = Counter(p.name for p in google.document.pots)
        wrong = {n: stored[n] for n, may in held.items() if stored[n] not in may}
        assert not wrong, "\n".join([str(wrong), *trace])

    assert {"303", "500"} <= {line[-3:] for line in trace}
