"""Secret resolution as the suite sees it: never from a developer's `.env`."""

from __future__ import annotations

import types
from typing import ClassVar

import google.cloud.storage
import pytest
from google.api_core.exceptions import NotFound, PermissionDenied
from google.cloud import secretmanager

from finances import settings


def test_a_dotenv_in_the_working_directory_supplies_no_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Regression: conftest's stub once patched `settings.dotenv`, a re-export
    appkit.keyvault never calls, so a developer's `.env` reached the tests."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("RESEND_API_KEY=from-a-developers-dotenv\n")
    monkeypatch.delenv("RESEND_API_KEY", raising=False)

    assert settings.optional_secret("RESEND-API-KEY") is None


def test_a_secret_comes_from_the_environment_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_VALUE", "from-env")
    settings.secret.cache_clear()
    assert settings.secret("SOME-VALUE") == "from-env"


def test_a_missing_secret_with_no_project_says_what_to_do(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_PASSCODE", raising=False)
    settings.secret.cache_clear()
    with pytest.raises(RuntimeError, match="gcloud secrets"):
        settings.secret("APP-PASSCODE")


class _FakeSecretManager:
    """The `SecretManagerServiceClient` surface appkit uses."""

    requested: ClassVar[list[str]] = []
    secrets: ClassVar[dict[str, bytes]] = {}
    raises: ClassVar[Exception | None] = None

    def __enter__(self) -> _FakeSecretManager:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def access_secret_version(self, name: str) -> object:
        self.requested.append(name)
        if self.raises is not None:
            raise self.raises
        secret_id = name.split("/")[3]
        if secret_id not in self.secrets:
            raise NotFound(f"{name} has no version")
        return types.SimpleNamespace(payload=types.SimpleNamespace(data=self.secrets[secret_id]))


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setenv("GCP_PROJECT", "test-project")
    monkeypatch.delenv("APP_PASSCODE", raising=False)
    settings.settings.cache_clear()
    settings.secret.cache_clear()
    settings.optional_secret.cache_clear()
    monkeypatch.setattr(secretmanager, "SecretManagerServiceClient", _FakeSecretManager)
    monkeypatch.setattr(_FakeSecretManager, "requested", [])
    monkeypatch.setattr(_FakeSecretManager, "secrets", {"APP-PASSCODE": b"from-the-manager"})
    monkeypatch.setattr(_FakeSecretManager, "raises", None)
    return _FakeSecretManager.requested


def test_a_secret_falls_through_to_secret_manager(manager: list[str]) -> None:
    assert settings.secret("APP-PASSCODE") == "from-the-manager"
    assert manager == ["projects/test-project/secrets/APP-PASSCODE/versions/latest"]


def test_the_environment_still_wins_over_secret_manager(
    manager: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_PASSCODE", "from-env")
    settings.secret.cache_clear()
    assert settings.secret("APP-PASSCODE") == "from-env"
    assert manager == []


def test_a_secret_is_resolved_once_and_cached(manager: list[str]) -> None:
    """`lifespan` leans on this: the passcode is fetched at start-up, not per request."""
    assert settings.secret("APP-PASSCODE") == settings.secret("APP-PASSCODE")
    assert len(manager) == 1


def test_an_optional_secret_with_no_version_is_none(manager: list[str]) -> None:
    assert settings.optional_secret("DIGEST-EMAIL-TO") is None


def test_a_denied_read_is_not_reported_as_an_absent_secret(
    manager: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_FakeSecretManager, "raises", PermissionDenied("not an accessor"))
    with pytest.raises(PermissionDenied):
        settings.optional_secret("APP-PASSCODE")


def test_the_storage_client_is_for_the_configured_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    projects: list[str | None] = []
    monkeypatch.setattr(
        google.cloud.storage, "Client", lambda project=None: projects.append(project)
    )
    monkeypatch.setenv("GCP_PROJECT", "test-project")
    settings.settings.cache_clear()
    settings.storage_client.cache_clear()

    settings.storage_client()
    assert projects == ["test-project"]


@pytest.mark.parametrize("marker", ["K_SERVICE", "CLOUD_RUN_JOB"])
def test_a_cloud_run_service_or_job_is_recognised(
    monkeypatch: pytest.MonkeyPatch, marker: str
) -> None:
    assert settings.on_cloud_run() is False
    monkeypatch.setenv(marker, "finances")
    assert settings.on_cloud_run() is True
