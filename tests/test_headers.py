"""Security headers (api/headers.py) on the pages a browser actually renders."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from appkit import headers
from fastapi import FastAPI
from fastapi.testclient import TestClient

import finances


def _nonce(response) -> str:
    policy = response.headers["content-security-policy"]
    match = re.search(r"script-src 'self' 'nonce-([^']+)'", policy)
    assert match, policy
    return match.group(1)


def test_a_page_carries_every_security_header(client):
    response = client.get("/")

    assert response.status_code == 200
    for name, value in headers.STATIC_HEADERS.items():
        assert response.headers[name] == value
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_every_inline_script_carries_this_responses_nonce(client):
    """A script without the nonce is silently blocked in the browser, and
    nothing server-side would notice."""
    response = client.get("/")
    nonce = _nonce(response)

    scripts = re.findall(r"<script\b[^>]*>", response.text, re.IGNORECASE)
    assert scripts == [s for s in scripts if f'nonce="{nonce}"' in s]


def test_no_inline_event_handlers(client):
    """The CSP blocks `on*=` attributes outright; a nonce cannot cover them."""
    assert not re.search(r"<[^>]+\son[a-z]+=", client.get("/").text)


def test_the_nonce_is_fresh_per_response(client):
    assert _nonce(client.get("/")) != _nonce(client.get("/"))


def test_the_login_page_carries_the_headers_too(anonymous):
    """The one page ZAP can reach without the passcode."""
    response = anonymous.get("/login")

    assert "content-security-policy" in response.headers
    hsts = headers.STATIC_HEADERS["Strict-Transport-Security"]
    assert response.headers["strict-transport-security"] == hsts


def test_an_unhandled_error_still_carries_the_headers():
    """ServerErrorMiddleware would otherwise send a bare 500."""
    app = FastAPI()
    headers.install(app)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("boom")

    response = TestClient(app, raise_server_exceptions=False).get("/boom")

    assert response.status_code == 500
    assert response.headers["x-frame-options"] == "DENY"
    assert "content-security-policy" in response.headers


def test_csp_form_action_adds_redirect_origins(monkeypatch):
    """Behind Cloudflare Access a POST can bounce to the team domain."""
    monkeypatch.setenv("CSP_FORM_ACTION", "https://team.cloudflareaccess.com")
    app = FastAPI()
    headers.install(app)
    app.get("/")(lambda: {})

    policy = TestClient(app).get("/").headers["content-security-policy"]

    assert "form-action 'self' https://team.cloudflareaccess.com;" in policy


def test_form_action_defaults_to_self(client):
    assert "form-action 'self';" in client.get("/").headers["content-security-policy"]


TEMPLATES = sorted(
    p
    for p in (Path(finances.__file__).parent / "templates").rglob("*.html")
    if "email" not in p.parts
)


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_no_template_has_an_inline_event_handler(template):
    """Checked in the source, not a rendered page: which page renders which
    partial depends on the data, and a test against `/` alone passed with the
    handlers this replaced still in place."""
    assert not re.search(r"<[^>]+\son[a-z]+\s*=", template.read_text(), re.IGNORECASE)


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_every_template_script_carries_the_nonce(template):
    for tag in re.findall(r"<script\b[^>]*>", template.read_text(), re.IGNORECASE):
        if "src=" not in tag.lower():
            assert 'nonce="{{ request.state.csp_nonce }}"' in tag, tag


def test_the_scripts_are_where_they_are_expected():
    """The nonce tests above check every script; this keeps track of where they
    are, so a new one is added deliberately rather than slipped in."""
    found = [p.name for p in TEMPLATES if "<script" in p.read_text().lower()]
    assert found == [
        "_form.html",
        "base.html",
        "insights_balance.html",
        "payday.html",
        "renewal_add.html",
    ]


def test_a_rendered_script_carries_this_responses_nonce(client):
    """The template test reads the source; this checks the nonce that reaches
    the browser is the one the CSP header allows."""
    response = client.get("/insights/balance")
    nonce = re.search(r"'nonce-([^']+)'", response.headers["content-security-policy"])
    assert nonce is not None
    assert f'<script nonce="{nonce.group(1)}">' in response.text


def _renewal_pages(client) -> list[str]:
    from finances import store

    document, _generation = store.load()
    return ["/renewals", *(f"/renewals/{r.id}" for r in document.renewals)]


def test_the_renewal_pages_keep_to_the_csp(client):
    """The list and each renewal's own page: no `on*=` handler, and any
    inline script carries the response's nonce."""
    for path in _renewal_pages(client):
        response = client.get(path)
        assert response.status_code == 200, path
        assert not re.search(r"<[^>]+\son[a-z]+=", response.text), path
        nonce = _nonce(response)
        scripts = re.findall(r"<script\b[^>]*>", response.text, re.IGNORECASE)
        assert scripts == [s for s in scripts if f'nonce="{nonce}"' in s], path
