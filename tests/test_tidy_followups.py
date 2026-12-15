"""Follow-ups to the tile pages: renewals, plain figures, tile wording, the notice cookie."""

from __future__ import annotations

import pathlib
import re
from datetime import date

import pytest
from starlette.requests import Request
from test_tiles import _pot, tile, tiles

from finances import store
from finances.api import routes

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


def _renewal(doc, kind):
    return next(r for r in doc.renewals if r.kind == kind)


# --- renewals -----------------------------------------------------------------


def test_a_renewal_saved_without_a_date_can_still_be_edited(client, stored):
    renewal = stored.renewals[0]
    renewal.expires_on, renewal.rolling = None, False
    store.save(stored)
    response = client.post(
        f"/renewals/{renewal.id}", data={"kind": "Renamed"}, follow_redirects=False
    )
    assert response.status_code == 303
    saved = store.load()[0].renewals[0]
    assert (saved.kind, saved.expires_on) == ("Renamed", None)


def test_a_dated_renewal_cannot_have_its_date_cleared_without_rolling(client, stored):
    renewal = stored.renewals[0]
    renewal.expires_on, renewal.rolling = date(2027, 1, 1), False
    store.save(stored)
    response = client.post(f"/renewals/{renewal.id}", data={"kind": renewal.kind})
    assert response.status_code == 422
    assert store.load()[0].renewals[0].expires_on == date(2027, 1, 1)


PAGE = {"accept": "text/html"}


def test_the_add_form_requires_a_date_unless_rolling_is_ticked(client):
    box = re.search(r'<input[^>]*id="expires_on"[^>]*>', client.get("/renewals/add").text)
    assert box and "required" in box.group(0)
    refused = client.post("/renewals/add", data={"kind": "Thing"}, headers=PAGE)
    assert "Pick a date, or tick Rolling." in refused.text


def test_the_add_form_keeps_the_date_optional_when_rolling_was_ticked(client):
    response = client.post("/renewals/add", data={"kind": "", "rolling": "1"}, headers=PAGE)
    box = re.search(r'<input[^>]*id="expires_on"[^>]*>', response.text)
    assert box and "required" not in box.group(0)


# --- figures and tiles --------------------------------------------------------


@pytest.mark.parametrize("path", ["/pots", "/monthly", "/wealth"])
def test_headline_figures_are_plain_not_tiles(client, path):
    assert '<div class="figures plain">' in client.get(path).text


def test_a_pots_figures_are_plain(client, stored):
    assert '<div class="figures plain">' in client.get(f"/pots/{_pot(stored, 'Car').id}").text


def test_add_tiles_say_add_and_keep_the_count_beside(client):
    for path, label, value in [
        ("/pots", "New pot", "+ Add a pot"),
        ("/monthly", "New line", "+ Add a line"),
        ("/wealth", "New account", "+ Add an account"),
        ("/renewals", "New renewal", "+ Add a renewal"),
    ]:
        box = tile(client.get(path).text, label)
        assert f'<div class="value">{value}</div>' in box, path
        assert '<div class="detail">' in box, path


def test_a_pots_action_tiles_say_the_action_and_carry_the_state_beside(client, stored):
    html = client.get(f"/pots/{_pot(stored, 'Car').id}").text
    for label, value in [
        ("Record", "Spend or add"),
        ("Transfer", "Move money"),
        ("Edit pot", "Change details"),
    ]:
        box = tile(html, label)
        assert f'<div class="value">{value}</div>' in box
        assert '<div class="detail">' in box


def test_an_accounts_action_tiles_say_the_action(client, stored):
    pension = next(a for a in stored.wealth_accounts if a.editable)
    html = client.get(f"/wealth/{pension.id}").text
    assert '<div class="value">Add a valuation</div>' in tile(html, "New valuation")
    assert '<div class="value">Change details</div>' in tile(html, "Edit account")


def test_a_tile_value_does_not_break_inside_a_word():
    base = pathlib.Path(routes.__file__).parent.parent / "templates" / "base.html"
    value = re.search(r"\.tile \.value \{[^}]*\}", base.read_text())
    assert value and "overflow-wrap: normal" in value.group(0)


# --- the transfer page with nowhere to go -------------------------------------


def test_transfer_with_no_other_pot_goes_back_to_the_pot_and_says_why(client, stored):
    pot = _pot(stored, "Car")
    for other in stored.pots:
        other.archived = other is not pot
    stored.pot_entries = [e for e in stored.pot_entries if e.pot_id == pot.id]
    store.save(stored)
    assert "Transfer" not in tiles(client.get(f"/pots/{pot.id}").text)
    response = client.get(f"/pots/{pot.id}/transfer?from=debt")
    assert str(response.url).endswith(f"/pots/{pot.id}?from=debt")
    assert "There is no other pot to move money to" in response.text


# --- the notice cookie --------------------------------------------------------


def _request(host: str) -> Request:
    return Request(
        {
            "type": "http",
            "scheme": "http",
            "server": (host, 80),
            "path": "/",
            "headers": [(b"host", host.encode())],
        }
    )


def test_the_notice_cookie_is_secure_except_on_a_local_address():
    # Behind the platform's ingress the app sees plain http, so Secure is the default.
    assert routes.notice_cookie_flags(_request("finances.jaywithers.uk"))["secure"] is True
    assert routes.notice_cookie_flags(_request("localhost"))["secure"] is False
    assert routes.notice_cookie_flags(_request("127.0.0.1"))["secure"] is False


def test_a_save_sets_the_notice_cookie_secure_on_https(client, stored):
    pot = _pot(stored, "Car")
    response = client.post(
        f"/pots/{pot.id}/entry",
        data={"amount": "5", "on": "2026-09-20"},
        follow_redirects=False,
    )
    header = response.headers["set-cookie"].lower()
    assert "notice=" in header and "secure" in header and "httponly" in header


def test_a_page_that_printed_the_notice_deletes_it_with_the_same_attributes(client):
    client.cookies.set("notice", "saved.0.")
    response = client.get("/pots")
    header = response.headers["set-cookie"].lower()
    assert "notice=" in header and "max-age=0" in header
    assert "secure" in header and "httponly" in header and "samesite=lax" in header


def test_a_page_that_did_not_print_the_notice_leaves_it(client):
    client.cookies.set("notice", "saved.0.")
    response = client.get("/healthz")
    assert "notice" not in response.headers.get("set-cookie", "")


# --- empty Money in and Money out ----------------------------------------------


@pytest.mark.parametrize(
    ("path", "side"), [("/monthly/in", "income"), ("/monthly/out", "outgoing")]
)
def test_an_empty_side_offers_to_add_a_line(client, stored, path, side):
    stored.income, stored.outgoings = [], []
    store.save(stored)
    html = client.get(path).text
    assert f'href="/monthly/add?kind={side}"' in html


def test_a_side_with_lines_has_no_extra_add_button(client):
    assert "/monthly/add?kind=" not in client.get("/monthly/in").text


def test_the_add_page_opens_on_the_side_asked_for(client):
    html = client.get("/monthly/add?kind=income").text
    assert '<option value="income" selected>' in html
    assert "selected" not in client.get("/monthly/add").text.split('value="income"')[1][:30]
