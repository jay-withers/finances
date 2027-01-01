"""Shared fixtures."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date
from typing import TYPE_CHECKING

import pytest
from hypothesis import HealthCheck, settings

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

from finances import settings as settings_module
from finances.api import deps
from finances.model import (
    Document,
    Line,
    Pot,
    PotEntry,
    Renewal,
    Transfer,
    WealthAccount,
    WealthSnapshot,
)


def login_data(client: TestClient, passcode: str) -> dict[str, str]:
    """What the login form posts: the passcode and the page's CSRF token."""
    from appkit import csrf

    return {"passcode": passcode, "csrf_token": csrf.token_in(client.get("/login").text)}


PASSCODE = "test-passcode"

# No deadline: a shared runner's pauses would read as flaky. The fixture check is
# off because `_isolated` is autouse, so a property test must take no fixtures.
settings.register_profile(
    "dev", deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
# Built on Hypothesis' `ci` profile, which is derandomized.
_builtin_ci = settings.get_profile("ci")
settings.register_profile(
    "ci",
    parent=_builtin_ci,
    max_examples=1000,
    suppress_health_check=[
        *_builtin_ci.suppress_health_check,
        HealthCheck.function_scoped_fixture,
    ],
)
settings.load_profile("ci" if os.environ.get("CI", "").lower() in {"true", "1"} else "dev")


@pytest.fixture(scope="session", autouse=True)
def no_dotenv(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Run from an empty directory: the app reads `.env` from the working one, even
    for a variable set to nothing, and a developer's holds real secrets."""
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(tmp_path_factory.mktemp("cwd"))
        yield


@pytest.fixture
def passcode() -> str:
    """The passcode `_isolated` configures. A fixture rather than an import,
    because `tests/` is not a package and a relative import would not resolve."""
    return PASSCODE


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch) -> Iterator[None]:
    """Every test gets its own document, passcode and clean caches."""
    monkeypatch.setenv("APP_PASSCODE", PASSCODE)
    monkeypatch.setenv("LOCAL_STATE_PATH", str(tmp_path / "finances.json"))
    monkeypatch.delenv("STATE_BUCKET", raising=False)
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    # Or a shell that looks like Cloud Run would switch the logs to JSON.
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("CLOUD_RUN_JOB", raising=False)
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    monkeypatch.delenv("GOOGLE_SIGN_IN", raising=False)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    # A failed read of GOOGLE-SIGN-IN is remembered for a minute, across tests.
    monkeypatch.setattr(deps.google, "_retry_at", 0.0)

    _clear_caches()
    yield
    _clear_caches()


def _clear_caches() -> None:
    settings_module.settings.cache_clear()
    settings_module.secret.cache_clear()
    settings_module.optional_secret.cache_clear()
    settings_module.dotenv.cache_clear()
    settings_module.storage_client.cache_clear()


@pytest.fixture
def today() -> date:
    """A fixed date, so "in 23 days" means the same thing on every run."""
    return date(2026, 9, 20)


@pytest.fixture
def doc(today: date) -> Document:
    """A small document exercising every collection."""
    document = Document()

    document.income = [
        Line(name="Salary", amount_pence=400_000),
        Line(name="Other", amount_pence=100_000),
        Line(name="Cancelled", amount_pence=50_000, active=False),
    ]
    document.outgoings = [
        Line(name="Mortgage", amount_pence=90_000),
        Line(name="Bills", amount_pence=10_000),
        Line(name="Old thing", amount_pence=5_000, active=False),
    ]

    holidays = Pot(name="Holidays", monthly_pence=45_000)
    car = Pot(name="Car", monthly_pence=5_000)
    general = Pot(name="Savings", monthly_pence=0, counts_toward_payday=False)
    document.pots = [holidays, car, general]

    document.pot_entries = [
        PotEntry(pot_id=holidays.id, on=date(2026, 8, 31), amount_pence=127_500, kind="opening"),
        PotEntry(pot_id=car.id, on=date(2026, 8, 31), amount_pence=20_000, kind="opening"),
        PotEntry(pot_id=car.id, on=date(2026, 9, 2), amount_pence=-30_000, kind="spend"),
        PotEntry(pot_id=general.id, on=date(2026, 8, 31), amount_pence=630_000, kind="opening"),
    ]

    document.transfers = [
        Transfer(label="Savings", amount_pence=None, tracks_pots=True),
        Transfer(label="Bills account", amount_pence=110_000),
        Transfer(label="Current", amount_pence=None, note="remainder"),
    ]

    document.renewals = [
        Renewal(kind="Car MOT", expires_on=date(2026, 11, 6)),
        Renewal(kind="Mortgage", company="A Bank", expires_on=date(2027, 5, 31)),
        Renewal(kind="SIM", company="A Telco", rolling=True),
    ]

    # A defined-contribution pension beside the two defined-benefit ones.
    pension = WealthAccount(company="A Pension", still_contributing=True)
    army = WealthAccount(company="Army", editable=False)
    state = WealthAccount(company="State", editable=False)
    document.wealth_accounts = [pension, army, state]
    document.wealth_snapshots = [
        WealthSnapshot(account_id=pension.id, as_of=date(2026, 4, 29), current_pence=2_367_900),
        WealthSnapshot(
            account_id=army.id, as_of=date(2026, 7, 17), yearly_projection_pence=850_000
        ),
        WealthSnapshot(
            account_id=state.id, as_of=date(2026, 7, 17), yearly_projection_pence=1_150_000
        ),
    ]

    return document


@pytest.fixture
def stored(doc: Document) -> Document:
    """`doc`, already written to the local file the app will read."""
    from finances import store

    store.save(doc)
    return doc


# https: the session cookie is `Secure`, so a plain-http client silently drops it.
BASE_URL = "https://testserver"


@pytest.fixture
def client(stored: Document):
    """A logged-in test client against a document that already has data."""
    from fastapi.testclient import TestClient

    from finances.api.main import create_app

    with TestClient(create_app(), base_url=BASE_URL) as test_client:
        response = test_client.post("/login", data=login_data(test_client, PASSCODE))
        # Fail loudly here rather than leaving every test in the module to fail
        # on a redirect to /login.
        assert response.status_code == 200, "the fixture failed to log in"
        yield test_client


@pytest.fixture
def anonymous(stored: Document):
    """A client that has not presented the passcode."""
    from fastapi.testclient import TestClient

    from finances.api.main import create_app

    with TestClient(create_app(), base_url=BASE_URL, follow_redirects=False) as test_client:
        yield test_client
