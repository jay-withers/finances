"""`finances selfcheck`: prove a job's container could do a real run, and do nothing.

Loads settings, resolves the digest's secrets and round-trips the stored
document, but writes and sends nothing. Exits 1 on any failure, never
printing a value.
"""

from __future__ import annotations

from appkit import selfcheck as kit

# Checked only in the job given a bucket, so a missing R2 key fails that job alone.
from appkit.backup import SECRETS as BACKUP_SECRETS

SECRETS = ("RESEND-API-KEY",)
OPTIONAL_SECRETS = ("DIGEST-EMAIL-TO",)

__all__ = ["BACKUP_SECRETS", "OPTIONAL_SECRETS", "SECRETS", "checks", "run"]


def checks() -> list[kit.Check]:
    from . import backup, integrity, store
    from .settings import optional_secret, secret, settings

    return [
        ("settings", settings),
        *kit.secret_checks(SECRETS, secret),
        *kit.optional_secret_checks(OPTIONAL_SECRETS, optional_secret),
        ("storage", store.load),
        # The round trip only: one old rule violation would otherwise block every release.
        *kit.integrity_checks(store.BLOB_NAME, store.load_raw, integrity.parse, integrity.dump),
        *kit.backup_checks(backup.JOB),
    ]


def run() -> int:
    return kit.run(checks())
