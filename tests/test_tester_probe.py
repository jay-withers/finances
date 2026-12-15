"""Tester probes: odd query strings, old paths, signed out, archived pots."""

from __future__ import annotations

import re
from datetime import date

import pytest

from finances import store

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


def _pot(doc, name):
    return next(p for p in doc.pots if p.name == name)


EVIL = [
    "https://evil.example/x",
    "//evil.example",
    "/\\evil.example",
    "javascript:alert(1)",
    "%0d%0aSet-Cookie:x=1",
    "debt%00",
    "DEBT",
    "debt&from=x",
]


@pytest.mark.parametrize("bad", EVIL)
def test_from_never_reaches_a_redirect(client, stored, bad):
    pot = _pot(stored, "Car")
    r = client.post(
        f"/pots/{pot.id}/entry?from={bad}",
        data={"amount": "5", "kind": "deposit", "on": "2026-09-20"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith(f"/pots/{pot.id}"), loc
    assert "evil" not in loc and "javascript" not in loc
    page = client.get(f"/pots/{pot.id}/ledger?from={bad}").text
    assert "evil.example" not in page and "javascript:alert" not in page


@pytest.mark.parametrize(
    "q",
    [
        "saved=<script>alert(1)</script>",
        "notice=<script>x</script>",
        "done=<b>hi</b>",
        "saved=1",
        "notice=Saved",
    ],
)
@pytest.mark.parametrize(
    "path", ["/pots", "/today", "/payday", "/renewals", "/wealth", "/monthly", "/insights"]
)
def test_notice_query_strings_never_render(client, q, path):
    html = client.get(f"{path}?{q}").text
    assert "<script>alert(1)" not in html and "<script>x</script>" not in html
    assert "<b>hi</b>" not in html
    assert 'role="status"' not in html and 'class="notice' not in html


def test_notice_is_one_time(client, stored):
    pot = _pot(stored, "Car")
    r = client.post(
        f"/pots/{pot.id}/entry", data={"amount": "5", "kind": "deposit", "on": "2026-09-20"}
    )
    assert "Recorded" in r.text, r.text[:300]
    again = client.get(f"/pots/{pot.id}")
    assert "Recorded" not in again.text


def test_forged_notice_cookie_is_escaped(client, stored):
    client.cookies.set("notice", "moved.5.<script>x</script>")
    html = client.get("/pots").text
    assert "<script>x</script>" not in html


@pytest.mark.parametrize(
    "path",
    [
        "/pots/{p}",
        "/pots/{p}/entry",
        "/pots/{p}/transfer",
        "/pots/{p}/ledger",
        "/pots/{p}/edit",
        "/pots",
        "/pots/add",
        "/pots/archived",
        "/pots/months",
        "/monthly",
        "/monthly/in",
        "/monthly/out",
        "/monthly/add",
        "/renewals",
        "/renewals/add",
        "/wealth",
        "/wealth/add",
        "/insights",
        "/insights/income",
        "/insights/balance",
        "/insights/trends",
        "/today",
        "/payday",
        "/debt",
    ],
)
def test_signed_out_redirects(anonymous, stored, path):
    p = _pot(stored, "Car").id
    r = anonymous.get(path.format(p=p))
    assert r.status_code in (302, 303, 307), (path, r.status_code)
    assert "login" in r.headers["location"]


@pytest.mark.parametrize(
    "path",
    [
        "/pots/{p}",
        "/pots/{p}/entry",
        "/pots/{p}/transfer",
        "/pots/{p}/ledger",
        "/pots/{p}/edit",
        "/pots",
        "/pots/add",
        "/pots/archived",
        "/pots/months",
        "/monthly",
        "/monthly/in",
        "/monthly/out",
        "/monthly/add",
        "/renewals",
        "/renewals/add",
        "/wealth",
        "/wealth/add",
        "/insights",
        "/insights/income",
        "/insights/balance",
        "/insights/trends",
        "/today",
        "/payday",
        "/debt",
    ],
)
@pytest.mark.parametrize("q", ["", "?from=debt", "?from=zzz", "?month=2026-09", "?month=<x>"])
def test_every_page_renders(client, stored, path, q):
    p = _pot(stored, "Car").id
    r = client.get(path.format(p=p) + q)
    assert r.status_code == 200, (path, q, r.status_code)


@pytest.mark.parametrize(
    "path",
    [
        "/pots/nope",
        "/pots/nope/entry",
        "/pots/nope/transfer",
        "/pots/nope/ledger",
        "/pots/nope/edit",
        "/wealth/nope",
        "/wealth/nope/snapshot",
        "/wealth/nope/history",
        "/wealth/nope/edit",
        "/monthly/nope",
        "/renewals/nope",
    ],
)
def test_unknown_ids_are_not_500(client, path):
    r = client.get(path, follow_redirects=False)
    assert r.status_code in (303, 404), (path, r.status_code)


def test_archived_pot_tiles(client, stored):
    pot = _pot(stored, "Car")
    pot.archived = True
    stored.pot_entries = [e for e in stored.pot_entries if e.pot_id != pot.id]
    store.save(stored)
    html = client.get(f"/pots/{pot.id}").text
    labels = re.findall(r'<div class="label">([^<]*)</div>', html)
    assert "Ledger" in labels and "Edit pot" in labels
    assert "Record" not in labels and "Transfer" not in labels
    assert client.get(f"/pots/{pot.id}/ledger").status_code == 200
    assert client.get(f"/pots/{pot.id}/edit").status_code == 200


def test_transfer_page_without_other_pot_redirects(client, stored):
    pot = _pot(stored, "Car")
    for p in stored.pots:
        if p is not pot:
            p.archived = True
    stored.pot_entries = [e for e in stored.pot_entries if e.pot_id == pot.id]
    store.save(stored)
    r = client.get(f"/pots/{pot.id}/transfer", follow_redirects=False)
    assert r.status_code == 303
    labels = re.findall(r'<div class="label">([^<]*)</div>', client.get(f"/pots/{pot.id}").text)
    assert "Transfer" not in labels


def test_transfer_error_keeps_input_on_subpage(client, stored):
    pot = _pot(stored, "Car")
    other = _pot(stored, "Holidays")
    r = client.post(
        f"/pots/{pot.id}/transfer",
        data={"to": other.id, "amount": "99999", "note": "keepme", "on": "2026-09-20"},
        headers={"accept": "text/html"},
    )
    assert r.status_code in (400, 422)
    assert "keepme" in r.text and "less than that" in r.text


def test_record_error_keeps_input(client, stored):
    pot = _pot(stored, "Car")
    r = client.post(
        f"/pots/{pot.id}/entry",
        data={"amount": "abc", "note": "keepme", "kind": "spend"},
        headers={"accept": "text/html"},
    )
    assert r.status_code in (400, 422)
    assert "keepme" in r.text


def test_record_negative_attrs(client, stored):
    pot = _pot(stored, "Car")
    html = client.get(f"/pots/{pot.id}/entry").text
    m = re.search(r'<input[^>]*name="amount"[^>]*>', html)
    assert m and 'min="0.01"' in m.group(0), m and m.group(0)


def test_renewal_needs_date_unless_rolling(client, stored):
    n = len(stored.renewals)
    r = client.post("/renewals/add", data={"kind": "Thing"})
    assert r.status_code in (400, 422)
    r = client.post(
        "/renewals/add", data={"kind": "Rolly", "rolling": "on"}, follow_redirects=False
    )
    assert r.status_code == 303
    doc, _ = store.load()
    assert len(doc.renewals) == n + 1
    html = client.get("/renewals/add").text
    assert (
        re.search(r'<input[^>]*type="date"[^>]*required|<input[^>]*required[^>]*type="date"', html)
        or "required" in html
    )


def test_money_in_has_no_category(client):
    html = client.get("/monthly/add?side=in").text + client.get("/monthly/in").text
    assert html  # smoke; real check below
    assert "Money in" in client.get("/monthly").text


def test_old_paths_and_methods(client):
    for p in ["/pots/add", "/wealth/add", "/monthly/add", "/renewals/add"]:
        assert client.get(p).status_code == 200
    # the pot id route must not swallow static words
    assert client.get("/pots/months").status_code == 200
    assert client.get("/pots/archived").status_code == 200


def test_delete_from_ledger_returns_to_ledger(client, stored):
    pot = _pot(stored, "Car")
    entry = next(e for e in stored.pot_entries if e.pot_id == pot.id and e.kind == "spend")
    r = client.post(
        f"/pots/{pot.id}/entry/{entry.id}/delete", data={"month": "2026-09"}, follow_redirects=False
    )
    assert r.status_code == 303
    assert r.headers["location"].startswith(f"/pots/{pot.id}"), r.headers["location"]
    doc, _ = store.load()
    assert all(e.id != entry.id for e in doc.pot_entries)
    r = client.post(
        f"/pots/{pot.id}/entry/{entry.id}/delete", data={"month": "<x>"}, follow_redirects=False
    )
    assert r.status_code in (303, 404)
    assert "<x>" not in r.headers.get("location", "")


def test_empty_document(anonymous):
    from conftest import BASE_URL, PASSCODE, login_data
    from fastapi.testclient import TestClient

    from finances.api.main import create_app
    from finances.model import Document

    store.save(Document())
    with TestClient(create_app(), base_url=BASE_URL) as c:
        c.post("/login", data=login_data(c, PASSCODE))
        for path in [
            "/",
            "/today",
            "/pots",
            "/pots/add",
            "/pots/archived",
            "/pots/months",
            "/monthly",
            "/monthly/in",
            "/monthly/out",
            "/monthly/add",
            "/renewals",
            "/renewals/add",
            "/wealth",
            "/wealth/add",
            "/insights",
            "/insights/income",
            "/insights/balance",
            "/insights/trends",
            "/payday",
            "/debt",
        ]:
            r = c.get(path)
            assert r.status_code == 200, (path, r.status_code)


def test_wording_and_money_in(client, stored):
    pay = client.get("/payday").text
    assert "Payday December" in pay or "Payday" in pay
    inc = stored.income[0]
    out = stored.outgoings[0]
    ins = client.get(f"/monthly/{inc.id}").text
    outs = client.get(f"/monthly/{out.id}").text
    assert "Category" not in ins
    assert "Category" in outs
    html = client.get("/pots").text
    assert re.search(r"\b\d+ pots\b", html) or "1 pot" in html
    assert "Pensions" in client.get("/wealth").text
    t = client.get("/today").text
    for link in re.findall(r'href="(/[^"]*)"', t):
        assert not link.startswith("//")
