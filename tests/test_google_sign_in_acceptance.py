"""Google sign-in from the request alone: who gets in, who doesn't, and what stays put."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import logging
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit

import fake_google
import httpx2
import pytest
from appkit import csrf, googlesignin
from fastapi.testclient import TestClient

from finances import settings as settings_module
from finances.api import deps
from finances.api.main import create_app

PASSCODE = "test-passcode"
PERSON = "pat@example.com"
OTHER = "sam@example.com"
SECRET = "the-client-secret"


class Google:
    """Google's token endpoint, with claims a test can change."""

    def __init__(self) -> None:
        self.claims: dict[str, Any] = {}
        self.drop: set[str] = set()
        self.raises: Exception | None = None
        self.raw: bytes | None = None
        self.calls = 0

    def urlopen(self, request: Any, timeout: float) -> io.BytesIO:
        self.calls += 1
        if self.raises:
            raise self.raises
        if self.raw is not None:
            return io.BytesIO(self.raw)
        form = dict(parse_qsl(request.data.decode()))
        claims = {
            "iss": "https://accounts.google.com",
            "aud": form["client_id"],
            "exp": int(time.time()) + 3600,
            "nonce": form["code"],
            "email": PERSON,
            "email_verified": True,
            **self.claims,
        }
        for name in self.drop:
            del claims[name]
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()
        return io.BytesIO(json.dumps({"id_token": f"header.{body}.signature"}).encode())


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> Google:
    fake = Google()
    fake_google.set_up(monkeypatch, fake_google.config(PERSON))
    monkeypatch.setattr(googlesignin, "urlopen", fake.urlopen)
    return fake


@pytest.fixture
def new_browser(stored: Any) -> Iterator[Callable[[], TestClient]]:
    """New browsers, each against a freshly started app."""
    opened: list[TestClient] = []

    def new() -> TestClient:
        client = TestClient(create_app(), base_url="https://testserver", follow_redirects=False)
        client.__enter__()
        opened.append(client)
        return client

    yield new
    for client in opened:
        client.__exit__(None, None, None)


def sign_in(client: TestClient) -> httpx2.Response:
    return client.get(fake_google.start(client))


def passcode_sign_in(client: TestClient) -> httpx2.Response:
    token = csrf.token_in(client.get("/login").text)
    return client.post("/login", data={"passcode": PASSCODE, "csrf_token": token})


def signed_in(client: TestClient) -> bool:
    response = client.get("/pots")
    assert response.status_code in (200, 303)
    return response.status_code == 200


def session_cookie(response: httpx2.Response) -> str:
    found = [
        c
        for c in response.headers.get_list("set-cookie")
        if c.startswith(f"{deps.COOKIE_NAME}=") and not c.startswith(f"{deps.COOKIE_NAME}=;")
    ]
    assert len(found) <= 1
    return found[0] if found else ""


def attributes(cookie: str) -> set[str]:
    return {
        part.strip().lower()
        for part in cookie.split(";")[1:]
        if not part.strip().lower().startswith("expires")
    }


def refused(client: TestClient, response: httpx2.Response) -> str:
    """Refused, told so on the page, and not signed in. Returns the page."""
    if response.status_code == 303:
        response = client.get(response.headers["location"])
    assert response.status_code < 500
    assert session_cookie(response) == ""
    assert not signed_in(client)
    assert 'name="passcode"' in response.text, "the fallback isn't offered"
    assert 'role="alert"' in response.text or "error" in response.text.lower()
    return response.text


def restart_with(monkeypatch: pytest.MonkeyPatch, config: str | None) -> None:
    if config is None:
        monkeypatch.delenv("GOOGLE_SIGN_IN")
    else:
        monkeypatch.setenv("GOOGLE_SIGN_IN", config)
    monkeypatch.setattr(deps.google, "_retry_at", 0.0)
    fake_google.forget_settings()


# --- 1: a listed person gets in, for as long as the passcode would


def test_a_listed_person_reaches_the_first_page(google, new_browser):
    client = new_browser()
    page = client.get("/login").text
    assert "Sign in with Google" in page
    assert 'name="passcode"' in page
    response = sign_in(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert client.get("/").status_code == 200


def test_the_google_cookie_is_kept_and_guarded_like_the_passcode_one(google, new_browser):
    by_google = session_cookie(sign_in(new_browser()))
    by_passcode = session_cookie(passcode_sign_in(new_browser()))
    assert attributes(by_google) == attributes(by_passcode)
    assert {"httponly", "secure", f"max-age={30 * 86400}"} <= attributes(by_google)


@pytest.mark.parametrize(("age", "works"), [(30 * 86400 - 60, True), (30 * 86400 + 60, False)])
def test_both_sessions_end_on_the_server_at_thirty_days(
    google, new_browser, monkeypatch, age, works
):
    people = [new_browser(), new_browser()]
    sign_in(people[0])
    passcode_sign_in(people[1])
    cookies = [c.cookies[deps.COOKIE_NAME] for c in people]
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + age)
    for cookie in cookies:
        client = new_browser()
        client.cookies.set(deps.COOKIE_NAME, cookie)
        assert signed_in(client) is works


@pytest.mark.parametrize("listed", ["Pat@Example.com", " pat@example.com "])
def test_the_list_ignores_case_and_stray_spaces(google, new_browser, monkeypatch, listed):
    restart_with(monkeypatch, fake_google.config(listed))
    client = new_browser()
    sign_in(client)
    assert signed_in(client)


def test_a_restart_with_the_same_list_keeps_the_session(google, new_browser, monkeypatch):
    client = new_browser()
    sign_in(client)
    restart_with(monkeypatch, fake_google.config(OTHER, PERSON))
    again = new_browser()
    again.cookies.set(deps.COOKIE_NAME, client.cookies[deps.COOKIE_NAME])
    assert signed_in(again)


# --- 2: everyone else is refused and told so


@pytest.mark.parametrize(
    "claims",
    [
        {"email": OTHER},
        {"email": "pat@example.com.evil.example"},
        {"email": "xpat@example.com"},
        {"email": "p\u0430t@example.com"},
        {"email": ""},
        {"email": None},
        {"email": [PERSON]},
        {"email_verified": False},
        {"email_verified": "false"},
        {"email_verified": None},
        {"email_verified": 0},
        {"aud": "another-client"},
        {"iss": "https://evil.example"},
        {"exp": 1},
        {"nonce": "another"},
    ],
    ids=str,
)
def test_an_account_that_should_not_get_in_is_refused(google, new_browser, claims):
    google.claims = claims
    client = new_browser()
    refused(client, sign_in(client))
    passcode_sign_in(client)
    assert signed_in(client)


@pytest.mark.parametrize("claim", ["email", "email_verified", "aud", "iss", "exp", "nonce"])
def test_an_answer_missing_a_claim_is_refused(google, new_browser, claim):
    google.drop = {claim}
    client = new_browser()
    refused(client, sign_in(client))


def test_the_refusal_escapes_what_google_sends(google, new_browser):
    google.claims = {"email": "<script>alert(1)</script>@example.com"}
    client = new_browser()
    assert "<script>alert(1)" not in refused(client, sign_in(client))


@pytest.mark.parametrize("allowed", [[], [""], ["@example.com"], ["*"]])
def test_an_empty_or_wild_list_lets_nobody_in(google, new_browser, monkeypatch, allowed):
    restart_with(monkeypatch, fake_google.config(*allowed))
    google.claims = {"email": "" if allowed == [""] else PERSON}
    client = new_browser()
    response = client.get("/login/google")
    assert response.status_code < 500
    if urlsplit(response.headers.get("location", "")).hostname == "accounts.google.com":
        client.get(fake_google.approve(response.headers["location"]))
    assert not signed_in(client)


# --- the round trip belongs to one new_browser, once


def test_another_browsers_callback_is_refused(google, new_browser):
    callback = fake_google.start(new_browser())
    victim = new_browser()
    refused(victim, victim.get(callback))
    assert google.calls == 0


@pytest.mark.parametrize(
    "query",
    ["", "code=x", "state=x", "code=x&state=x", "code=&state=", "error=access_denied",
     "error=%3Cscript%3Ealert(1)%3C/script%3E", "code=%00&state=%ff", "code=x&state=n%C3%A4"],
)  # fmt: skip
@pytest.mark.parametrize("begun", [True, False])
def test_a_made_up_callback_is_refused(google, new_browser, query, begun):
    client = new_browser()
    if begun:
        fake_google.start(client)
    page = refused(client, client.get(f"/login/google/callback?{query}"))
    assert "<script>alert" not in page
    assert google.calls == 0


def test_cancelling_at_google_with_the_right_state_is_explained(google, new_browser):
    client = new_browser()
    state = dict(parse_qsl(urlsplit(fake_google.start(client)).query))["state"]
    query = urlencode({"error": "access_denied", "state": state})
    refused(client, client.get(f"/login/google/callback?{query}"))


def test_a_callback_does_not_work_twice(google, new_browser):
    client = new_browser()
    callback = fake_google.start(client)
    client.get(callback)
    client.post("/logout", data={})
    client.cookies.delete(deps.COOKIE_NAME) if deps.COOKIE_NAME in client.cookies else None
    client.get(callback)
    assert not signed_in(client)


def test_the_callback_cannot_send_the_browser_elsewhere(google, new_browser):
    client = new_browser()
    callback = fake_google.start(client)
    response = client.get(f"{callback}&next=https://evil.example&redirect_uri=//evil.example")
    assert "evil" not in response.headers.get("location", "")


def test_the_redirect_uri_is_the_public_one_whatever_host_was_asked(google, new_browser):
    response = new_browser().get("/login/google", headers={"Host": "evil.example"})
    assert "evil" not in response.headers.get("location", "")


# --- 3: taken off the list


@pytest.mark.parametrize("config", [fake_google.config(OTHER), None, "not json", ""])
def test_a_removed_persons_session_ends_at_the_next_start(google, new_browser, monkeypatch, config):
    client, by_passcode = new_browser(), new_browser()
    sign_in(client)
    passcode_sign_in(by_passcode)
    assert signed_in(client)
    restart_with(monkeypatch, config)
    for old, works in ((client, False), (by_passcode, True)):
        again = new_browser()
        again.cookies.set(deps.COOKIE_NAME, old.cookies[deps.COOKIE_NAME])
        assert signed_in(again) is works


# --- 4: not set up


@pytest.mark.parametrize(
    ("config", "public_url"),
    [("", "https://testserver"), ("  ", "https://testserver"), (fake_google.config(PERSON), "")],
)
def test_without_the_set_up_there_is_only_the_passcode(
    google, new_browser, monkeypatch, config, public_url
):
    fake_google.set_up(monkeypatch, config, public_url)
    client = new_browser()
    page = client.get("/login")
    assert page.status_code == 200
    assert "google" not in page.text.lower()
    assert 'name="passcode"' in page.text
    for path in ("/login/google", "/login/google/callback?code=x&state=y"):
        response = client.get(path)
        assert response.status_code < 500
        assert "accounts.google.com" not in response.headers.get("location", "")
    passcode_sign_in(client)
    assert signed_in(client)


# --- 5: broken


@pytest.mark.parametrize(
    "config",
    [
        "not json",
        "[]",
        "null",
        "1",
        '"text"',
        "{}",
        '{"client_id": "a"}',
        '{"client_id": "a", "client_secret": "b", "allowed_emails": "pat@example.com"}',
        '{"client_id": "a", "client_secret": "b", "allowed_emails": null}',
        '{"client_id": "a", "client_secret": "b", "allowed_emails": [1, null]}',
        '{"client_id": 1, "client_secret": {}, "allowed_emails": ["pat@example.com"]}',
        '{"client_id": "", "client_secret": "", "allowed_emails": ["pat@example.com"]}',
        "\ufeff{}",
    ],
)
def test_a_malformed_secret_leaves_the_passcode_working(google, new_browser, monkeypatch, config):
    restart_with(monkeypatch, config)
    client = new_browser()
    assert client.get("/login").status_code == 200
    assert client.get("/login/google").status_code < 500
    passcode_sign_in(client)
    assert signed_in(client)


@pytest.mark.parametrize("url", ["not a url", "https://", "ftp://x", "https://testserver/path"])
def test_a_bad_public_url_leaves_the_passcode_working(google, new_browser, monkeypatch, url):
    fake_google.set_up(monkeypatch, fake_google.config(PERSON), url)
    client = new_browser()
    assert client.get("/login").status_code == 200
    assert client.get("/login/google").status_code < 500
    passcode_sign_in(client)
    assert signed_in(client)


def test_an_unreadable_secret_leaves_the_passcode_working(google, new_browser, monkeypatch):
    def denied(name: str, *, project: str) -> str:
        raise PermissionError(f"no access to {name}")

    # A Google session from before must fail closed, not crash, while it can't be read.
    before = new_browser()
    sign_in(before)
    monkeypatch.setattr("finances.settings.secretmanager.resolve_optional", denied)
    restart_with(monkeypatch, None)
    client = new_browser()
    assert client.get("/login").status_code == 200
    passcode_sign_in(client)
    assert signed_in(client)
    assert not signed_in(before)


@pytest.mark.parametrize(
    "broken",
    [
        {"raises": URLError("down")},
        {"raises": TimeoutError("slow")},
        {"raises": ConnectionResetError("gone")},
        {"raises": HTTPError("https://x", 400, "Bad", Message(), io.BytesIO(b"{}"))},
        {"raw": b""},
        {"raw": b"<html>"},
        {"raw": b"[]"},
        {"raw": b"{}"},
        {"raw": b'{"id_token": null}'},
        {"raw": b'{"id_token": "a.b"}'},
        {"raw": b'{"id_token": "a.!!!.c"}'},
        {"raw": b'{"id_token": "a.W10.c"}'},
        {"raw": b"\xff\xfe"},
    ],
    ids=str,
)
def test_google_failing_is_explained_and_the_passcode_works(google, new_browser, broken):
    for name, value in broken.items():
        setattr(google, name, value)
    client = new_browser()
    refused(client, sign_in(client))
    passcode_sign_in(client)
    assert signed_in(client)


# --- 6: /mcp


def test_mcp_takes_its_token_and_no_google_session(google, new_browser, monkeypatch):
    monkeypatch.setenv("MCP_TOKEN", "test-mcp-token")
    settings_module.optional_secret.cache_clear()
    client = new_browser()
    sign_in(client)
    cookie = client.cookies[deps.COOKIE_NAME]
    accept = {"Accept": "application/json, text/event-stream"}
    ask = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for headers in ({}, {"Authorization": f"Bearer {cookie}"}):
        assert client.post("/mcp", json=ask, headers=accept | headers).status_code == 401
    bearer = accept | {"Authorization": "Bearer test-mcp-token"}
    assert client.post("/mcp", json=ask, headers=bearer).status_code == 200
    assert new_browser().post("/mcp", json=ask, headers=bearer).status_code == 200
    # The token opens no page, and doesn't start or finish a Google sign-in.
    assert new_browser().get("/pots", headers=bearer).status_code == 303


# --- 7: the logs


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.parametrize("cloud", [False, True])
def test_a_served_sign_in_writes_nothing_private_to_the_logs(tmp_path, cloud):
    """The real server, as its access log is where a callback's query would show."""
    port = free_port()
    tests = str(Path(__file__).resolve().parent)
    env = {
        **os.environ,
        "PYTHONPATH": tests,
        "APP_PASSCODE": PASSCODE,
        "LOCAL_STATE_PATH": str(tmp_path / "finances.json"),
        "STATE_BUCKET": "",
        "GCP_PROJECT": "",
        "K_SERVICE": "finances" if cloud else "",
    }
    log = tmp_path / "log"
    with log.open("w") as out:
        server = subprocess.Popen(
            [sys.executable, "-m", "e2e.google_app", str(port)],
            env=env,
            cwd=tmp_path,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        try:
            with httpx2.Client(base_url=f"http://127.0.0.1:{port}", timeout=30) as client:
                for _ in range(120):
                    try:
                        client.get("/login")
                        break
                    except httpx2.TransportError:
                        time.sleep(0.25)
                begun = client.get("/login/google")
                # By hand: the cookie is Secure, and httpx2 won't send it over http.
                flow = begun.headers["set-cookie"].split(";")[0]
                client.headers["Cookie"] = flow
                callback = fake_google.approve(begun.headers["location"])
                sent = dict(parse_qsl(urlsplit(callback).query))
                done = client.get(callback)
                assert done.headers["location"] == "/"
                cookie = session_cookie(done).split(";")[0].partition("=")[2]
                assert cookie
                # Refused too, spelled so that a filter on the exact path would miss it.
                client.get(callback)
                client.get(callback.replace("/callback?", "/callback/?"))
                client.get(callback.replace("/callback?", "/%63allback?"))
                client.head(callback)
                client.post(callback)
        finally:
            server.terminate()
            server.wait(20)
    written = log.read_text()
    assert written, "nothing was logged, so this proves nothing"
    for private in (sent["code"], sent["state"], flow, PERSON, SECRET, cookie, PASSCODE):
        assert private not in written


def test_no_outcome_logs_anything_private(google, new_browser, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    private = {PERSON, OTHER, SECRET, PASSCODE}

    def attempt() -> None:
        client = new_browser()
        callback = fake_google.start(client)
        private.update(dict(parse_qsl(urlsplit(callback).query)).values())
        client.get(callback)

    attempt()
    google.claims = {"email": OTHER}
    attempt()
    google.claims = {"email_verified": False}
    attempt()
    google.raises = HTTPError(
        "https://x",
        400,
        "Bad",
        Message(),
        io.BytesIO(f"{SECRET} {PERSON}".encode()),
    )
    attempt()
    google.raises = ValueError(f"{SECRET} {PERSON}")
    with contextlib.suppress(ValueError):
        attempt()
    google.raises, google.raw = None, f"{SECRET} {PERSON}".encode()
    attempt()
    restart_with(monkeypatch, fake_google.config(PERSON)[:-3])
    new_browser().get("/login")
    restart_with(monkeypatch, fake_google.config(PERSON).replace("client_id", "id"))
    new_browser().get("/login")
    # The test client logs its own requests, under httpx's name.
    ours = [r for r in caplog.records if not r.name.startswith("http")]
    said = "\n".join(caplog.handler.format(r) for r in ours)
    assert "google sign-in" in said, "nothing was logged, so this proves nothing"
    for word in private:
        assert word not in said


# --- 8: logging out


@pytest.mark.parametrize("way_in", [sign_in, passcode_sign_in])
def test_logging_out_signs_out_that_browser_only(google, new_browser, way_in):
    client, elsewhere = new_browser(), new_browser()
    way_in(client)
    way_in(elsewhere)
    page = client.get("/").text
    data = {"csrf_token": csrf.token_in(page)} if 'name="csrf_token"' in page else {}
    assert client.post("/logout", data=data).status_code == 303
    assert not signed_in(client)
    assert signed_in(elsewhere)


def test_logging_out_after_both_ways_in_leaves_neither(google, new_browser):
    client = new_browser()
    passcode_sign_in(client)
    sign_in(client)
    client.post("/logout")
    assert not signed_in(client)


# --- the pages themselves


def test_the_new_routes_send_the_security_headers_and_are_not_cached(google, new_browser):
    client = new_browser()
    callback = fake_google.start(client)
    google.claims = {"email": OTHER}
    for response in (client.get("/login"), client.get("/login/google"), client.get(callback)):
        assert "content-security-policy" in response.headers
        assert response.headers.get("cache-control", "").find("public") == -1
        assert not re.search(r"\son\w+=", response.text)


def test_a_google_session_can_save_a_change(google, new_browser):
    client = new_browser()
    sign_in(client)
    assert (
        client.post("/renewals/add", data={"kind": "Boiler service", "rolling": "1"}).status_code
        == 303
    )
    assert "Boiler service" in client.get("/renewals").text
