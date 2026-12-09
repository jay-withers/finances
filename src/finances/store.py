"""Where the finances document lives: one JSON blob, read whole and written whole.

Every error raises: the document is the product, and an empty fallback would
be saved over the household's savings. Only a never-created blob reads as
empty. Writes carry `If-Match`, and `update()` retries once on a conflict.
With no container configured the document is a local file.
"""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Callable, Collection
from typing import Any

from appkit.integrity import IntegrityError

from . import integrity
from .model import Document
from .settings import credential, settings

logger = logging.getLogger(__name__)

BLOB_NAME = "finances.json"


class ConflictError(RuntimeError):
    """The document changed between being read and being written."""


def load() -> tuple[Document, str | None]:
    """Read the document and its ETag; a never-created blob is empty, not a failure."""
    blob = _blob()
    if blob is None:
        return _load_local()

    from azure.core.exceptions import ResourceNotFoundError

    try:
        stream = blob.download_blob()
        raw = stream.readall()
    except ResourceNotFoundError:
        logger.info("no document yet; starting an empty one")
        return Document(), None

    etag = stream.properties.etag
    return Document.from_json(raw.decode("utf-8")), etag


def save(
    document: Document, etag: str | None = None, *, tolerated: Collection[str] = ()
) -> str | None:
    """Write the document, refusing to clobber one that moved underneath us.

    `etag` None means "must be a create". `tolerated` are integrity problems
    the stored document already had, so an old one can't block every write.
    """
    problems = [p for p in integrity.check(document) if p not in tolerated]
    if problems:
        raise IntegrityError(problems)

    blob = _blob()
    if blob is None:
        _save_local(document)
        return None  # a local file has no etag

    from azure.core import MatchConditions
    from azure.core.exceptions import ResourceExistsError, ResourceModifiedError

    body = document.to_json().encode("utf-8")
    try:
        if etag is None:
            result = blob.upload_blob(body, overwrite=False)
        else:
            result = blob.upload_blob(
                body,
                overwrite=True,
                etag=etag,
                match_condition=MatchConditions.IfNotModified,
            )
    except (ResourceModifiedError, ResourceExistsError) as exc:
        raise ConflictError("the document changed while this change was being written") from exc

    return result.get("etag") if isinstance(result, dict) else None


def update(change: Callable[[Document], Document]) -> Document:
    """Read, apply `change`, write, retrying once if the document moved.

    `change` must be pure: on a conflict it runs a second time, so any
    `new_id()` must come from inside it.
    """
    for attempt in (1, 2):
        document, etag = load()
        # Read before `change`, which may mutate the document it is handed.
        already = integrity.check(document)
        updated = change(document)
        try:
            save(updated, etag, tolerated=already)
        except ConflictError:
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

    from azure.core.exceptions import ResourceNotFoundError

    try:
        data: bytes = blob.download_blob().readall()
    except ResourceNotFoundError:
        return None
    return data


def _blob() -> Any:
    """A client for the document, or None when no container is configured."""
    url = settings().state_container_url
    if not url:
        return None

    from azure.storage.blob import BlobClient

    return BlobClient.from_blob_url(f"{url.rstrip('/')}/{BLOB_NAME}", credential=credential())


def local_path() -> pathlib.Path:
    return pathlib.Path(settings().local_state_path)


def _load_local() -> tuple[Document, str | None]:
    path = local_path()
    if not path.exists():
        logger.info("no local document at %s; starting an empty one", path)
        return Document(), None
    return Document.from_json(path.read_text(encoding="utf-8")), None


def _save_local(document: Document) -> None:
    """Write via a temporary file and rename, which is atomic. No ETag: one writer locally."""
    path = local_path()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(document.to_json(), encoding="utf-8")
    tmp.replace(path)
    return None
