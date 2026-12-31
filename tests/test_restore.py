"""`finances restore`: a downloaded backup becomes the local document, with real age keys."""

from __future__ import annotations

import getpass
import json
import pathlib
import stat

import pyrage
import pytest
from pyrage import x25519

from finances import settings as settings_module
from finances import store
from finances.cli import main
from finances.seed import sample_document

OWNER = x25519.Identity.generate()
DRILL = x25519.Identity.generate()
DOCUMENT = sample_document().to_json().encode()


def _sealed(path: pathlib.Path, raw: bytes) -> str:
    path.write_bytes(pyrage.encrypt(raw, [OWNER.to_public(), DRILL.to_public()]))
    return str(path)


@pytest.fixture
def backup(tmp_path: pathlib.Path) -> str:
    return _sealed(tmp_path / "finances.json.age", DOCUMENT)


@pytest.fixture(autouse=True)
def typed_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(getpass, "getpass", lambda *_a, **_k: f"{OWNER}\n")


def test_the_restored_document_is_the_backup_and_only_its_owner_can_read_it(backup: str) -> None:
    assert main(["restore", backup]) == 0
    assert store.local_path().read_bytes() == DOCUMENT
    assert stat.S_IMODE(store.local_path().stat().st_mode) == 0o600


def test_an_edit_keeps_the_document_readable_only_by_its_owner(backup: str) -> None:
    main(["restore", backup])
    store.save(store.load()[0])
    assert stat.S_IMODE(store.local_path().stat().st_mode) == 0o600


def test_a_wrong_key_writes_nothing(
    backup: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(getpass, "getpass", lambda *_a, **_k: str(x25519.Identity.generate()))
    assert main(["restore", backup]) == 1
    assert not store.local_path().exists()
    assert "this key doesn't open" in caplog.text


@pytest.mark.parametrize("raw", [b"not json", b'{"sessions": []}', b'{"pots": 3}'])
def test_another_apps_backup_or_a_damaged_one_writes_nothing(
    tmp_path: pathlib.Path, raw: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    assert main(["restore", _sealed(tmp_path / "other.age", raw)]) == 1
    assert not store.local_path().exists()
    assert "is not a finances document" in caplog.text


def test_an_existing_local_document_needs_force(backup: str) -> None:
    store.local_path().write_text("mine")
    assert main(["restore", backup]) == 1
    assert store.local_path().read_text() == "mine"
    assert main(["restore", backup, "--force"]) == 0
    assert store.local_path().read_bytes() == DOCUMENT


def test_it_refuses_while_the_bucket_is_set(
    backup: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("STATE_BUCKET", "real")
    settings_module.settings.cache_clear()
    assert main(["restore", backup]) == 1
    assert "STATE_BUCKET is set" in caplog.text


def test_a_document_breaking_a_rule_is_restored_with_a_warning(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    payload = json.loads(DOCUMENT)
    payload["pots"].append(payload["pots"][0])
    assert main(["restore", _sealed(tmp_path / "f.age", json.dumps(payload).encode())]) == 0
    assert len(store.load()[0].pots) == len(payload["pots"])
    assert "is used 2 times" in caplog.text
