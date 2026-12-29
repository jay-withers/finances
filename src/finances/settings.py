"""Configuration and secret resolution.

Secrets come from the environment, then `.env`, then Secret Manager, so
`make run` needs no Google Cloud. `secret("APP-PASSCODE")` reads `$APP_PASSCODE`
first.
"""

from __future__ import annotations

import os
import re
from functools import cache, lru_cache
from typing import Any

from appkit import secretmanager

# Re-exported: conftest clears its cache.
from appkit.keyvault import dotenv as dotenv
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Non-secret configuration. Anything in this class is safe in a log line."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "dev"

    gcp_project: str = ""

    # Empty means the document lives in a local file instead (see store.py).
    state_bucket: str = ""

    local_state_path: str = ".finances.json"

    # On by default, so forgetting to configure it fails closed.
    require_passcode: bool = True

    # Absent means a key derived from the passcode: a per-process key would log
    # the phone out on every scale-from-zero.
    cookie_secret: str = ""

    # Thirty days: it's opened once or twice a month.
    cookie_max_age_seconds: int = 60 * 60 * 24 * 30

    # Where people open the app, for Google sign-in. Empty hides its button, and anything
    # but an origin counts as empty rather than stopping the passcode too.
    public_url: str = ""

    # --- the reminder digest --------------------------------------------------

    # Must be on the verified finances.jaywithers.uk exactly: the root isn't verified.
    digest_email_from: str = "Finances <finances@finances.jaywithers.uk>"

    # Per-renewal `notice_days` overrides it.
    default_notice_days: int = 60

    # Matches the quarterly reminder this replaced.
    wealth_stale_days: int = 90

    # Clamps the rate a retirement projection compounds: one noisy reading over
    # decades turns a small pot into millions.
    retirement_growth_cap: float = 0.10

    # The owner's age public key; its private half never leaves their password manager.
    backup_bucket: str = ""
    backup_r2_endpoint: str = ""
    backup_age_recipient: str = ""
    log_level: str = Field(default="INFO")

    @field_validator("public_url")
    @classmethod
    def _origin(cls, value: str) -> str:
        found = re.fullmatch(r"(https?://[\w.-]+(?::\d+)?)/?", value.strip())
        return found.group(1) if found else ""


def on_cloud_run() -> bool:
    """Whether this process is a Cloud Run service or job."""
    return bool(os.environ.get("K_SERVICE") or os.environ.get("CLOUD_RUN_JOB"))


@lru_cache(maxsize=1)
def settings() -> Settings:
    return Settings()


@cache
def secret(name: str) -> str:
    """Resolve a secret by its hyphenated Secret Manager name, raising if it is absent."""
    return secretmanager.resolve(name, project=settings().gcp_project)


@cache
def optional_secret(name: str) -> str | None:
    """Resolve a secret that may not be set, or None. Auth and network errors still raise."""
    return secretmanager.resolve_optional(name, project=settings().gcp_project)


@lru_cache(maxsize=1)
def storage_client() -> Any:
    """The Cloud Storage client, on Application Default Credentials."""
    from google.cloud import storage

    return storage.Client(project=settings().gcp_project or None)
