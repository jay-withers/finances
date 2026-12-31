"""Where the finances document lives: one JSON object in a bucket, read and written whole.

Every error raises: the document is the product, and an empty fallback would
be saved over the household's savings. Only a never-created object reads as
empty. Writes match the generation read (0 for a create), and `update()`
retries once on a conflict. With no bucket configured the document is a local
file, except on Cloud Run.
"""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Callable, Collection
from typing import Any

from appkit.integrity import IntegrityError

from . import integrity
from .model import Document
from .settings import on_cloud_run, settings, storage_client

logger = logging.getLogger(__name__)

BLOB_NAME = "finances.json"


class ConflictError(RuntimeError):
    """The document changed between being read and being written."""


def load() -> tuple[Document, int | None]:
    """Read the document and its generation; a never-created object is empty, not a failure."""
    blob = _blob()
    if blob is None:
        return _load_local()

    raw = _download(blob)
    if raw is None:
        logger.info("no document yet; starting an empty one")
        return Document(), None
    return Document.from_json(raw.decode("utf-8")), blob.generation


def save(
    document: Document, generation: int | None = None, *, tolerated: Collection[str] = ()
) -> int | None:
    """Write the document, refusing to clobber one that moved underneath us.

    `generation` None means "must be a create". `tolerated` are integrity
    problems the stored document already had, so an old one can't block every write.
    """
    problems = [p for p in integrity.check(document) if p not in tolerated]
    if problems:
        raise IntegrityError(problems)

    blob = _blob()
    if blob is None:
        _save_local(document)
        return None  # a local file has no generation

    from google.api_core.exceptions import PreconditionFailed

    try:
        blob.upload_from_string(
            document.to_json().encode("utf-8"),
            content_type="application/json",
            if_generation_match=0 if generation is None else generation,
        )
    except PreconditionFailed as exc:
        raise ConflictError("the document changed while this change was being written") from exc

    written: int | None = blob.generation
    return written


def update(change: Callable[[Document], Document]) -> Document:
    """Read, apply `change`, write, retrying once if the document moved.

    `change` must be pure: on a conflict it runs a second time, so any
    `new_id()` must come from inside it.
    """
    for attempt in (1, 2):
        document, generation = load()
        # Read before `change`, which may mutate the document it is handed.
        already = integrity.check(document)
        updated = change(document)
        try:
            save(updated, generation, tolerated=already)
        except ConflictError:
            # The library retries a write whose reply was lost, and that retry conflicts
            # with the write itself.
            if load_raw() == updated.to_json().encode("utf-8"):
                return updated
            if attempt == 2:
                raise
            logger.warning("document changed under us, retrying against the newer document")
            continue
        return updated
    raise AssertionError("unreachable")


def load_raw() -> bytes | None:
    """The document's bytes exactly as stored, for the backup, or None if never written."""
    blob = _blob()
    if blob is None:
        path = local_path()
        return path.read_bytes() if path.exists() else None
    return _download(blob)


def _blob() -> Any:
    """The document's object in the state bucket, or None when none is configured."""
    bucket = settings().state_bucket
    if not bucket:
        if on_cloud_run():
            # A file there goes with the instance, taking whatever was saved.
            raise RuntimeError("STATE_BUCKET is not set")
        return None
    return storage_client().bucket(bucket).blob(BLOB_NAME)


def _download(blob: Any) -> bytes | None:
    """The object's bytes, or None if it has never been written."""
    from google.api_core.exceptions import NotFound

    try:
        data: bytes = blob.download_as_bytes()
    except NotFound:
        # A missing bucket is a 404 too, and must not read as a first run: listing raises for it.
        list(storage_client().list_blobs(settings().state_bucket, prefix=blob.name, max_results=1))
        return None
    return data


def local_path() -> pathlib.Path:
    return pathlib.Path(settings().local_state_path)


def _load_local() -> tuple[Document, int | None]:
    path = local_path()
    if not path.exists():
        logger.info("no local document at %s; starting an empty one", path)
        return Document(), None
    return Document.from_json(path.read_text(encoding="utf-8")), None


def _save_local(document: Document) -> None:
    """Write via a temporary file and rename, which is atomic. No generation: one writer locally."""
    path = local_path()
    tmp = path.with_suffix(path.suffix + ".tmp")
    # Only its owner may read it: after a restore it is the real document.
    tmp.unlink(missing_ok=True)
    tmp.touch(mode=0o600)
    tmp.write_text(document.to_json(), encoding="utf-8")
    tmp.replace(path)
    return None
