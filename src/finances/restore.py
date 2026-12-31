"""`finances restore`: turn a backup downloaded from R2 into the local document."""

from __future__ import annotations

from appkit.restore import LocalFile, Restore

from . import integrity, store
from .settings import settings

RESTORE = Restore(
    [
        LocalFile(
            store.BLOB_NAME,
            "a finances document",
            "pots",
            store.local_path,
            integrity.parse,
            dump=integrity.dump,
            check=integrity.check,
        )
    ],
    remote=lambda: "STATE_BUCKET" if settings().state_bucket else "",
)


def run(path: str, *, force: bool = False) -> int:
    return RESTORE.run({store.BLOB_NAME: path}, force=force)
