"""Browser tests: the real app under uvicorn, driven by Chromium."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from appkit import testing
from playwright.sync_api import BrowserType, Page

PASSCODE = "e2e-passcode"


@pytest.fixture(scope="session")
def browser_type(browser_type: BrowserType) -> BrowserType:
    """pytest-playwright's, checked before its `browser` fixture launches."""
    testing.require_browser(browser_type)
    return browser_type


@pytest.fixture(scope="session")
def server_env(
    browser_type: BrowserType, no_dotenv: None, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, str]:
    """The environment of a server with a freshly seeded document."""
    env = {
        "APP_PASSCODE": PASSCODE,
        "REQUIRE_PASSCODE": "true",
        "LOCAL_STATE_PATH": str(tmp_path_factory.mktemp("e2e") / "finances.json"),
        # Whatever the developer's shell has set.
        "STATE_BUCKET": "",
        "GCP_PROJECT": "",
        "K_SERVICE": "",
        "CLOUD_RUN_JOB": "",
        "CSP_FORM_ACTION": "",
        "PUBLIC_URL": "",
        "GOOGLE_SIGN_IN": "",
        "SENTRY_DSN": "",
    }
    seeded = subprocess.run(
        [testing.console_script("finances"), "seed", "--force"],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
    )
    if seeded.returncode != 0:
        pytest.fail(f"finances seed failed:\n{seeded.stdout}{seeded.stderr}", pytrace=False)
    return env


@pytest.fixture(scope="session")
def base_url(server_env: dict[str, str]) -> Iterator[str]:
    """pytest-playwright's base URL: finances serving the seeded document."""
    argv = [testing.console_script("finances"), "serve", "--host", "{host}", "--port", "{port}"]
    with testing.live_server(argv, env=server_env) as url:
        yield url


@pytest.fixture(scope="session")
def google_url(server_env: dict[str, str]) -> Iterator[str]:
    """The app again, with Google sign-in set up."""
    argv = [sys.executable, "-m", "e2e.google_app", "{port}"]
    tests = str(Path(__file__).resolve().parents[1])
    with testing.live_server(argv, env={**server_env, "PYTHONPATH": tests}) as url:
        yield url


@pytest.fixture(autouse=True)
def console_errors(page: Page) -> Iterator[list[str]]:
    """Every journey ends with no console error: a CSP block is one."""
    errors = testing.watch_console(page)
    yield errors
    assert errors == [], errors


@pytest.fixture
def signed_in(page: Page) -> Page:
    testing.log_in(page, PASSCODE)
    return page
