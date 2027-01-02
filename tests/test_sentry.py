"""Errors and page timings sent to Sentry, with a stand-in for it on localhost."""

from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import httpx2
import pytest
from appkit import secretmanager, sentry, testing
from conftest import _clear_caches, login_data
from fake_sentry import KEY, FakeSentry
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from google.api_core.exceptions import NotFound, PermissionDenied
from pyrage import x25519
from test_backup import BUCKET, FakeR2
from test_store import _real_client
from test_store_faults import Google

from finances import backup, cli, integrity, store, telemetry
from finances.api import routes
from finances.api.main import create_app
from finances.model import Document, PaydayRun, PotEntry

TYPED = "Zqmarker"
# £73,915.37 as typed, as shown and as stored.
AMOUNT = "73915.37"
PRIVATE = (TYPED, AMOUNT, "73,915.37", "7391537", "2026-08")


@pytest.fixture
def fake(monkeypatch) -> Iterator[FakeSentry]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    fake = FakeSentry()
    yield fake
    fake.close()


@pytest.fixture(autouse=True)
def reset(monkeypatch) -> Iterator[None]:
    """Undo what appkit.sentry changes in the process."""
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    names = ("finances", "appkit", "mcp.server.mcpserver")
    before = {name: list(logging.getLogger(name).handlers) for name in names}
    yield
    for name, handlers in before.items():
        logging.getLogger(name).handlers = handlers
    if sentry._reporter:
        sentry._reporter.client.close(timeout=0)
    sentry._reporter = None


@pytest.fixture
def google(monkeypatch, doc) -> Google:
    """The bucket, holding `doc`."""
    session = Google(doc)
    _real_client(monkeypatch, session)
    return session


@pytest.fixture
def deployed(monkeypatch, google, fake) -> FakeSentry:
    """Settings as on Cloud Run."""
    for name, value in {
        "K_SERVICE": "finances",
        "GCP_PROJECT": "test-project",
        "ENVIRONMENT": "staging",
        "IMAGE_TAG": "v1.2.3",
        "SENTRY_DSN": fake.dsn,
    }.items():
        monkeypatch.setenv(name, value)
    # Or its button's secret would be looked up.
    monkeypatch.setattr("finances.api.deps.google.available", lambda: False)
    _clear_caches()
    return fake


@pytest.fixture
def visitor(deployed, passcode) -> Iterator[TestClient]:
    """Signed in to the deployed app."""
    telemetry.send_errors()
    with TestClient(create_app(), base_url="https://testserver") as client:
        assert client.post("/login", data=login_data(client, passcode)).status_code == 200
        yield client


def test_a_crashed_page_is_one_event_with_its_route_and_nothing_else_from_the_request(
    deployed, visitor, doc, monkeypatch
):
    def broken(document: object, *_args: object) -> None:
        raise ValueError(f"can't show {doc.pots[0].name}")

    monkeypatch.setattr("finances.calc.summary", broken)
    answer = visitor.get(
        "/monthly?q=query-value",
        headers={"User-Agent": "agent-value", "X-Forwarded-For": "203.0.113.9"},
    )
    assert answer.status_code == 500
    sentry.flush()
    assert len(deployed.events()) == 1
    (event,) = deployed.events()
    assert event["tags"] == {"service": "finances", "cloud": "gcp"}
    assert event["release"] == "finances@v1.2.3"
    assert event["environment"] == "staging"
    assert event["transaction"] == "GET /monthly"
    crash = event["exception"]["values"][-1]
    assert crash["type"] == "ValueError"
    assert crash["stacktrace"]["frames"][-1]["function"].endswith("broken")
    private = [doc.pots[0].name, "query-value", "agent-value", "203.0.113.9"]
    cookies = list(visitor.cookies.values())
    assert cookies
    assert [value for value in [*private, *cookies] if value in deployed.raw()] == []


def test_a_page_is_timed_by_its_route_with_nothing_from_the_request(deployed, visitor, doc):
    pot = doc.pots[0].id
    visitor.cookies.set("marked", "cookie-value")
    answer = visitor.get(
        f"/pots/{pot}?q=query-value",
        headers={"User-Agent": "agent-value", "X-Forwarded-For": "203.0.113.9"},
    )
    assert answer.status_code == 200
    sentry.flush()
    (timing,) = [t for t in deployed.timings() if t["transaction"] == "GET /pots/{pot_id}"]
    assert timing["tags"] == {"service": "finances", "cloud": "gcp"}
    assert timing["contexts"]["trace"]["data"] == {"http.response.status_code": 200}
    assert timing["timestamp"] > timing["start_timestamp"]
    private = [pot, doc.pots[0].name, "query-value", "agent-value", "203.0.113.9"]
    cookies = list(visitor.cookies.values())
    assert "cookie-value" in cookies
    assert [value for value in [*private, *cookies] if value in deployed.raw()] == []


def test_probes_icons_and_the_sign_in_callback_are_not_timed(deployed, visitor):
    sentry.flush()
    before = len(deployed.timings())
    for path in (
        "/health",
        "/healthz",
        "/ready",
        "/readyz",
        "/favicon.ico",
        "/icon.svg",
        "/icons/icon-192.png",
        "/manifest.json",
        "/login/google/callback?code=code-value",
        "/no-such-page",
    ):
        visitor.get(path, follow_redirects=False)
    visitor.get("/pots")
    sentry.flush()
    assert [timing["transaction"] for timing in deployed.timings()[before:]] == ["GET /pots"]


def call_tool(client: TestClient, tool: str, **arguments: object) -> dict[str, Any]:
    answer: dict[str, Any] = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        },
        headers={"Accept": "application/json", "Authorization": "Bearer test-mcp-token"},
    ).json()
    return answer


def test_a_crashed_mcp_tool_is_one_event_without_its_arguments_or_the_exceptions_text(
    deployed, visitor, doc, monkeypatch
):
    def broken(*_args: object, **_kwargs: object) -> None:
        raise ValueError(f"can't list {doc.pots[0].name}")

    monkeypatch.setenv("MCP_TOKEN", "test-mcp-token")
    monkeypatch.setattr("finances.mcp._pots_called", broken)
    answer = call_tool(visitor, "pot_entries", pot=doc.pots[0].id)
    assert answer["result"]["isError"] is True
    sentry.flush()
    assert len(deployed.events()) == 1
    (event,) = deployed.events()
    assert event["logentry"] == {"message": "Tool %r raised an unexpected exception"}
    crash = event["exception"]["values"][0]
    assert crash["type"] == "ValueError"
    assert crash["stacktrace"]["frames"][-1]["function"].endswith("broken")
    private = [doc.pots[0].name, doc.pots[0].id, "test-mcp-token"]
    assert [value for value in private if value in deployed.raw()] == []


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("pot_entries", {"pot": TYPED}),
        ("finances_summary", {"days": 99}),
        ("no_such_tool", {}),
    ],
    ids=["unknown pot", "invalid", "unknown tool"],
)
def test_what_a_caller_gets_wrong_at_mcp_makes_no_event(
    deployed, visitor, monkeypatch, tool, arguments
):
    monkeypatch.setenv("MCP_TOKEN", "test-mcp-token")
    answer = call_tool(visitor, tool, **arguments)
    assert "error" in answer or answer["result"]["isError"] is True
    sentry.flush()
    assert deployed.events() == []


def test_a_refused_save_logs_which_lists_are_wrong_and_tells_only_the_person_more(
    deployed, visitor, doc, google, monkeypatch, caplog
):
    spent = PotEntry(pot_id=doc.pots[0].id, on=date(2026, 8, 17), amount_pence=7391537)
    spent.kind, spent.note = "spend", TYPED
    runs = [PaydayRun(month="2026-08", run_on=date(2026, 8, 17)) for _ in range(2)]
    broken = doc.model_copy(
        update={"pot_entries": [*doc.pot_entries, spent], "payday_runs": runs}, deep=True
    )
    problems = integrity.check(broken)
    answers = iter([[], problems])
    monkeypatch.setattr("finances.store.integrity.check", lambda _doc: next(answers))
    answer = visitor.post("/pots/add", data={"name": TYPED, "monthly": AMOUNT})
    assert answer.status_code == 422
    assert all(problem in answer.json()["detail"] for problem in problems)
    (line,) = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert line == "write refused: 2 problem(s) in payday_runs, pot_entries"
    sentry.flush()
    (event,) = deployed.events()
    assert event["logentry"] == {"message": "write refused: %d problem(s) in %s"}
    private = [TYPED, "73915", "2026-08", spent.id]
    assert [value for value in private if value in deployed.raw()] == []


@pytest.fixture
def unreadable(google, doc) -> str:
    """A stored document with a name where an amount goes, which pydantic's errors quote."""
    doc.pots[0].name = TYPED
    damaged = json.loads(doc.to_json())
    damaged["pots"][0]["monthly_pence"] = f"{TYPED} {AMOUNT}"
    google.text = json.dumps(damaged)
    return google.text


def test_a_failed_readiness_check_logs_only_the_kind_of_error(visitor, unreadable, caplog):
    assert visitor.get("/ready").status_code == 503
    (line,) = [r.getMessage() for r in caplog.records if r.name == "appkit.health"]
    assert line == "readiness check failed: can't read the document: ValidationError"


def test_an_unreadable_document_puts_nothing_it_holds_in_an_event_or_the_logs(
    deployed, visitor, unreadable, monkeypatch, caplog
):
    monkeypatch.setenv("MCP_TOKEN", "test-mcp-token")
    assert visitor.get("/pots").status_code == 500
    assert visitor.post("/pots/add", data={"name": TYPED}).status_code == 500
    assert call_tool(visitor, "savings_pots")["result"]["isError"] is True
    sentry.flush()
    assert [event.get("transaction") for event in deployed.events()] == [
        "GET /pots",
        "POST /pots/add",
        None,
    ]
    assert "ValidationError" in caplog.text
    for private in (TYPED, "73915"):
        assert private not in deployed.raw()
        assert private not in caplog.text


def _writes(doc: Document) -> list[tuple[str, dict[str, str]]]:
    """A form for each route that writes, with something recognisable in every box."""
    pot, other = doc.pots[0].id, doc.pots[1].id
    line, renewal = doc.outgoings[0].id, doc.renewals[0].id
    account, transfer = doc.wealth_accounts[0].id, doc.transfers[1].id
    money, on = {"amount": AMOUNT}, {"on": "2026-08-17"}
    name, note = {"name": TYPED}, {"note": TYPED}
    archive = {"company": TYPED, "notes": TYPED, "archive": "1"}
    return [
        ("/payday/run", {**on, "month": "2026-08", f"amount_{pot}": AMOUNT}),
        ("/payday/runs/none/delete", {}),
        ("/payday/transfers", {f"transfer_{transfer}": AMOUNT}),
        ("/payday/income", {f"label_{transfer}": TYPED}),
        ("/payday/transfers/add", {"label": TYPED, **money}),
        (f"/payday/transfers/{transfer}/delete", {}),
        ("/pots/add", {**name, "monthly": AMOUNT}),
        (f"/pots/{pot}/edit", {**name, "monthly": AMOUNT}),
        (f"/pots/{pot}/entry", {**money, **on, **note}),
        (f"/pots/{pot}/transfer", {**money, **on, **note, "to": other}),
        (f"/pots/{pot}/entry/{doc.pot_entries[0].id}/delete", {}),
        ("/monthly/add", {"kind": "outgoing", **name, **money}),
        (f"/monthly/{line}/edit", {"side": "outgoing", **name, **money}),
        (f"/monthly/{line}/delete", {}),
        ("/renewals/add", {"kind": TYPED, "company": TYPED, "expires_on": "2026-08-17"}),
        (f"/renewals/{renewal}", {"kind": TYPED, "comment": TYPED, "rolling": "1", "archive": "1"}),
        (f"/renewals/{renewal}/delete", {}),
        ("/wealth/accounts/add", {"company": TYPED, "notes": TYPED}),
        (f"/wealth/{account}/snapshot", {"as_of": "2026-08-17", "current": AMOUNT}),
        (f"/wealth/{account}/snapshot/{doc.wealth_snapshots[0].id}/delete", {}),
        (f"/wealth/accounts/{account}", archive),
        (f"/wealth/accounts/{account}/restore", {}),
        (f"/wealth/accounts/{account}", archive),
        (f"/wealth/accounts/{account}/delete", {}),
    ]


def test_a_crashed_save_sends_nothing_typed_or_stored_and_a_good_one_sends_nothing(
    deployed, visitor, doc, google, monkeypatch
):
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 9, 20))
    monkeypatch.setattr(sentry, "_PER_WINDOW", 1000)
    save = store.save

    def crash(document: Document, *_args: object, **_kwargs: object) -> None:
        raise ValueError(document.to_json())

    for action, form in _writes(doc):
        monkeypatch.setattr(store, "save", crash)
        visitor.post(action, data=form)
        monkeypatch.setattr(store, "save", save)
        sentry.flush()
        before = len(deployed.events())
        assert visitor.post(action, data=form).status_code < 500, action
        sentry.flush()
        assert len(deployed.events()) == before, action
    assert TYPED in google.text
    assert "7391537" in google.text
    posts = {
        f"POST {r.path}"
        for r in routes.router.routes
        if isinstance(r, APIRoute) and "POST" in (r.methods or ())
    }
    assert posts - {"POST /logout"} - {e["transaction"] for e in deployed.events()} == set()
    assert posts - {"POST /logout"} - {t["transaction"] for t in deployed.timings()} == set()
    assert [private for private in PRIVATE if private in deployed.raw()] == []


def test_off_cloud_run_nothing_is_sent_and_the_stored_dsn_is_left_unread(deployed, monkeypatch):
    monkeypatch.delenv("K_SERVICE")
    reads: list[str] = []
    monkeypatch.setattr(telemetry, "optional_secret", reads.append)
    telemetry.send_errors()
    assert reads == []
    assert sentry._reporter is None


def test_a_dsn_that_cant_be_read_costs_one_warning_naming_only_the_reason(
    deployed, monkeypatch, passcode, caplog
):
    def refuse(_name: str, _project: str) -> str:
        raise PermissionDenied(f"refused {deployed.dsn}")

    monkeypatch.delenv("SENTRY_DSN")
    monkeypatch.setattr(secretmanager, "_access", refuse)
    telemetry.send_errors()
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("WARNING", "Sentry is off: PermissionDenied")
    ]
    with TestClient(create_app(), base_url="https://testserver") as client:
        assert client.get("/ready").status_code == 200
        assert client.post("/login", data=login_data(client, passcode)).status_code == 200
        assert client.get("/pots").status_code == 200


@pytest.mark.parametrize(
    ("dsn", "warnings"),
    [
        ("", []),
        (f"not a dsn {KEY}", ["Sentry is off: BadDsn"]),
        (f"http://{KEY}@127.0.0.1:1/42", []),
    ],
    ids=["none", "bad", "down"],
)
def test_pages_work_without_a_usable_sentry_and_the_dsn_is_never_logged(
    deployed, monkeypatch, passcode, caplog, dsn, warnings
):
    def no_version(_name: str, _project: str) -> str:
        raise NotFound("no version")

    monkeypatch.setattr(secretmanager, "_access", no_version)
    monkeypatch.setenv("SENTRY_DSN", dsn)
    _clear_caches()
    telemetry.send_errors()
    with TestClient(create_app(), base_url="https://testserver") as client:
        assert client.get("/ready").status_code == 200
        assert client.post("/login", data=login_data(client, passcode)).status_code == 200
        logging.getLogger("finances").error("for Sentry")
        for section in routes.SECTIONS:
            assert client.get(f"/{section}").status_code == 200, section
        assert client.post("/pots/add", data={"name": "Boat"}).status_code == 200
    about_sentry = [r.getMessage() for r in caplog.records if "Sentry is" in r.getMessage()]
    assert about_sentry == warnings
    assert KEY not in caplog.text


@pytest.fixture
def slow() -> Iterator[Callable[[float], FakeSentry]]:
    """Starts a stand-in that takes so many seconds to answer."""
    started: list[FakeSentry] = []

    def start(seconds: float) -> FakeSentry:
        started.append(FakeSentry(seconds))
        return started[-1]

    yield start
    for fake in started:
        fake.close()


def served(tmp_path: Path, dsn: str) -> tuple[list[dict[str, str]], float]:
    """Serve as Cloud Run does, open a page that breaks, and stop it with SIGTERM.

    Returns what it logged, and how many seconds it took to stop.
    """
    port, output = testing.free_port(), tmp_path / "output"
    env = {
        # With no STATE_BUCKET, every read of the document raises.
        "K_SERVICE": "finances",
        "REQUIRE_PASSCODE": "false",
        "SENTRY_DSN": dsn,
        "NO_PROXY": "127.0.0.1",
    }
    with output.open("w") as out:
        process = subprocess.Popen(
            [testing.console_script("finances"), "serve", "--port", str(port)],
            env={**os.environ, **env},
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        try:
            until = time.monotonic() + 30
            # trust_env: never through a proxy.
            with httpx2.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                while True:
                    try:
                        assert client.get("/pots").status_code == 500
                        break
                    except httpx2.TransportError:
                        if time.monotonic() > until or process.poll() is not None:
                            pytest.fail(f"it never answered: {output.read_text()}")
                        time.sleep(0.05)
            stopping = time.monotonic()
            process.send_signal(signal.SIGTERM)
            assert process.wait(timeout=30) == 0, output.read_text()
            seconds = time.monotonic() - stopping
        finally:
            process.kill()
            process.wait()
    return [json.loads(line) for line in output.read_text().splitlines()], seconds


def test_what_is_still_being_sent_arrives_when_cloud_run_stops_the_app(tmp_path, slow):
    fake = slow(1)
    served(tmp_path, fake.dsn)
    assert [event["transaction"] for event in fake.events()] == ["GET /pots"]


def test_a_sentry_that_hangs_holds_up_stopping_only_for_the_one_flush(tmp_path, slow):
    _, seconds = served(tmp_path, slow(20).dsn)
    # The SDK times its flush by the wall clock, which WSL can set back a second or more.
    assert seconds < telemetry.FLUSH_SECONDS + 5


def test_a_dead_sentry_adds_no_error_to_the_logs_and_the_dsn_stays_out_of_them(tmp_path):
    lines, _ = served(tmp_path, f"http://{KEY}@127.0.0.1:{testing.free_port()}/42")
    assert [line["logger"] for line in lines if line["severity"] not in ("INFO", "WARNING")] == [
        "appkit.headers"
    ]
    assert KEY not in json.dumps(lines)


def test_a_line_logged_as_the_app_fails_to_start_is_sent(deployed, slow, monkeypatch):
    fake = slow(0.5)
    monkeypatch.setenv("SENTRY_DSN", fake.dsn)
    _clear_caches()
    telemetry.send_errors()
    monkeypatch.delenv("APP_PASSCODE")
    monkeypatch.setenv("GCP_PROJECT", "")
    _clear_caches()
    logging.getLogger("finances").error("starting")
    with pytest.raises(RuntimeError, match="APP-PASSCODE"), TestClient(create_app()):
        pass
    assert [event["logentry"]["message"] for event in fake.events()] == ["starting"]


def test_importing_the_app_sends_nothing(fake):
    code = """
import logging
from appkit import sentry
import finances.api.main
logging.getLogger("finances").error("imported")
sentry.flush()
"""
    env = {"K_SERVICE": "finances", "SENTRY_DSN": fake.dsn}
    subprocess.run([sys.executable, "-c", code], env={**os.environ, **env}, check=True)
    assert fake.events() == []


def run_job(dsn: str, *args: str, **env: str) -> tuple[int, str, float]:
    """Run the command as its Cloud Run job does: its exit code, output and seconds."""
    # With no STATE_BUCKET, every read of the document raises.
    job = {"CLOUD_RUN_JOB": "finances-job", "SENTRY_DSN": dsn, "NO_PROXY": "127.0.0.1"}
    started = time.monotonic()
    done = subprocess.run(
        [testing.console_script("finances"), *args],
        env={**os.environ, **job, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.returncode, done.stdout + done.stderr, time.monotonic() - started


def test_a_job_that_crashes_sends_one_event_with_its_name_before_it_exits(slow):
    fake = slow(1)
    code, output, _ = run_job(fake.dsn, "digest")
    assert code == 1
    assert "RuntimeError: STATE_BUCKET is not set" in output
    (event,) = fake.events()
    assert event["tags"] == {"service": "finances", "cloud": "gcp", "job": "digest"}
    assert event["exception"]["values"][-1]["type"] == "RuntimeError"
    assert "STATE_BUCKET" not in fake.raw()


def test_a_job_that_logs_an_error_sends_one_event_with_its_name_before_it_exits(slow):
    fake = slow(1)
    code, output, _ = run_job(fake.dsn, "backup")
    assert code == 1
    assert "backup: not configured, BACKUP_BUCKET" in output
    (event,) = fake.events()
    assert event["tags"]["job"] == "backup"
    assert event["logentry"] == {"message": "backup: %s"}


def test_every_job_terraform_schedules_sends_its_errors():
    jobs = Path(__file__).parents[1].glob("terraform/main.cloud-run-job.*.tf")
    scheduled = [re.search(r'args\s*=\s*\["(\w+)"\]', job.read_text()) for job in jobs]
    assert sorted(found.group(1) for found in scheduled if found) == sorted(cli.SCHEDULED)


@pytest.mark.parametrize(
    "args",
    [
        ("selfcheck",),
        ("show",),
        ("seed",),
        ("import", "no-such.xlsx"),
        ("restore", "no-such.json.age"),
    ],
    ids=lambda args: args[0],
)
def test_any_other_command_sends_nothing_however_it_fails(fake, args):
    # The bucket is refused by `seed`, and no credentials can read it.
    code, _, _ = run_job(fake.dsn, *args, STATE_BUCKET="test-bucket", GCE_METADATA_HOST="127.0.0.1")
    assert code != 0
    assert fake.bodies == []


def test_a_sentry_that_hangs_costs_a_failing_job_only_the_flush(slow):
    code, output, seconds = run_job(slow(20).dsn, "backup")
    assert code == 1
    assert "backup: not configured" in output
    assert seconds < 5 + 5


@pytest.mark.parametrize("dsn", ["", f"not a dsn {KEY}", f"http://{KEY}@127.0.0.1:1/42"])
def test_a_job_fails_as_before_without_a_usable_sentry(dsn):
    code, output, _ = run_job(dsn, "backup")
    assert code == 1
    assert "backup: not configured" in output
    assert KEY not in output


def test_a_job_that_goes_well_sends_nothing(deployed, monkeypatch, caplog):
    monkeypatch.setenv("CLOUD_RUN_JOB", "finances-digest")
    monkeypatch.setattr("finances.mailer.optional_secret", lambda _name: None)
    monkeypatch.setattr(cli.signal, "signal", lambda *_args: None)
    caplog.set_level(logging.INFO)
    assert cli.main(["digest"]) == 0
    assert "digest run for" in caplog.text
    sentry.flush()
    assert deployed.bodies == []


def test_a_backup_of_an_unreadable_document_keeps_what_it_holds_out_of_the_logs(
    deployed, unreadable, monkeypatch, caplog
):
    key = x25519.Identity.generate()
    monkeypatch.setenv("BACKUP_BUCKET", BUCKET)
    monkeypatch.setenv("BACKUP_R2_ENDPOINT", "https://r2.example.com")
    monkeypatch.setenv("BACKUP_AGE_RECIPIENT", str(key.to_public()))
    monkeypatch.setenv("BACKUP_AGE_DRILL_KEY", str(key))
    _clear_caches()
    telemetry.send_errors(job="backup")
    assert backup.run(client=FakeR2()) == 1
    assert "ValidationError" in caplog.text
    sentry.flush()
    assert deployed.events()
    for private in (TYPED, "73915"):
        assert private not in caplog.text
        assert private not in deployed.raw()
