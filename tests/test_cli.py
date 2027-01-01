"""The single entrypoint: a broken subcommand is an outage or a lost document."""

from __future__ import annotations

import signal
from typing import Any

import pytest

from finances import settings as settings_module
from finances import store
from finances.cli import _terminate, main
from finances.importer import Result
from finances.model import Document
from finances.seed import sample_document


@pytest.fixture(autouse=True)
def _restore_sigterm():
    before = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, before)


def test_serve_runs_the_app_with_the_access_log_off(monkeypatch):
    import uvicorn

    calls: list[tuple] = []
    monkeypatch.setattr(uvicorn, "run", lambda target, **kwargs: calls.append((target, kwargs)))

    assert main(["serve", "--port", "9000"]) == 0

    target, kwargs = calls[0]
    assert target == "finances.api.main:serving"
    assert kwargs["factory"] is True
    assert (kwargs["host"], kwargs["port"]) == ("0.0.0.0", 9000)
    assert kwargs["access_log"] is False
    assert kwargs["log_config"] is None


def test_a_slow_request_leaves_time_to_flush_before_cloud_run_kills_the_app(monkeypatch):
    import uvicorn
    from fastapi.testclient import TestClient

    from finances.api import main as api

    started: dict[str, Any] = {}
    flushed: list[int] = []
    monkeypatch.setattr(uvicorn, "run", lambda _target, **kwargs: started.update(kwargs))
    monkeypatch.setattr(api, "flush", flushed.append)
    main(["serve"])
    with TestClient(api.create_app()):
        assert flushed == []
    assert flushed == [3000]
    assert started["timeout_graceful_shutdown"] == 6


def test_serve_stopped_by_sigterm_is_not_a_failure(monkeypatch):
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *_a, **_k: _terminate(signal.SIGTERM, None))

    assert main(["serve"]) == 0


def test_a_job_stopped_by_sigterm_is_a_failure(monkeypatch):
    monkeypatch.setattr("finances.backup.run", lambda: _terminate(signal.SIGTERM, None))

    with pytest.raises(SystemExit) as stopped:
        main(["backup"])

    assert stopped.value.code not in (0, None)


def test_show_prints_the_document(capsys):
    store.save(sample_document())

    assert main(["show"]) == 0
    assert Document.from_json(capsys.readouterr().out) == store.load()[0]


def test_seed_refuses_to_touch_the_real_document(monkeypatch):
    monkeypatch.setenv("STATE_BUCKET", "real-bucket")
    settings_module.settings.cache_clear()
    monkeypatch.setattr(store, "save", lambda *_a: pytest.fail("wrote to the bucket"))

    assert main(["seed", "--force"]) == 1


def test_seed_keeps_an_existing_local_document_unless_forced():
    assert main(["seed"]) == 0
    store.save(Document(), store.load()[1])

    assert main(["seed"]) == 1
    assert not store.load()[0].pots
    assert main(["seed", "--force"]) == 0
    assert store.load()[0].pots


def test_import_refuses_a_populated_document_unless_forced(monkeypatch):
    imported = Result(document=Document(), checks=[], skipped=[])
    monkeypatch.setattr("finances.importer.import_workbook", lambda *_a, **_k: imported)
    store.save(sample_document())

    assert main(["import", "Finances.xlsx"]) == 1
    assert store.load()[0].pots
    assert main(["import", "Finances.xlsx", "--force"]) == 0
    assert not store.load()[0].pots


def test_digest_passes_its_options_and_never_fails_the_job(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr("finances.digest.run", lambda **kwargs: calls.append(kwargs))

    assert main(["digest", "--dry-run", "--url", "https://example.test"]) == 0
    assert calls == [{"dry_run": True, "app_url": "https://example.test"}]
