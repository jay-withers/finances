"""Each area opens on tiles, and each tile opens a page of its own."""

from __future__ import annotations

import re
from datetime import date

import pytest
from test_navigation import back_link

from finances import store

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


def tiles(html: str) -> dict[str, str]:
    """Each tile's title and where it goes."""
    found = re.findall(
        r'<a class="tile[^"]*" href="([^"]*)">\s*<div class="label">([^<]*)</div>', html
    )
    return {title.strip(): href for href, title in found}


def tile(html: str, title: str) -> str:
    start = html.index(f'<div class="label">{title}</div>')
    return html[html.rindex("<a ", 0, start) : html.index("</a>", start)]


def _pot(doc, name):
    return next(p for p in doc.pots if p.name == name)


# --- a savings pot ------------------------------------------------------------


def test_a_pot_is_figures_and_a_tile_for_each_thing_to_do(client, stored):
    pot = _pot(stored, "Car")
    html = client.get(f"/pots/{pot.id}").text
    base = f"/pots/{pot.id}"
    assert tiles(html) == {
        "Record": f"{base}/entry",
        "Transfer": f"{base}/transfer",
        "Ledger": f"{base}/ledger",
        "Edit pot": f"{base}/edit",
    }
    assert "<input" not in html.replace('type="hidden"', "")
    assert "-⁠£300" in tile(html, "Ledger")


@pytest.mark.parametrize("page", ["entry", "transfer", "ledger", "edit"])
def test_a_pots_page_goes_back_to_the_pot_and_keeps_where_it_came_from(client, stored, page):
    pot = _pot(stored, "Car")
    url = f"/pots/{pot.id}/{page}"
    assert back_link(client.get(url).text) == (f"/pots/{pot.id}", "Car")
    assert back_link(client.get(f"{url}?from=debt").text) == (f"/pots/{pot.id}?from=debt", "Car")
    parent = client.get(f"/pots/{pot.id}?from=debt").text
    assert all(href.endswith("?from=debt") for href in tiles(parent).values())


def test_a_lone_pot_offers_no_transfer(client, stored):
    stored.pots = [_pot(stored, "Car")]
    stored.pot_entries = []
    store.save(stored, store.load()[1])
    html = client.get(f"/pots/{stored.pots[0].id}").text
    assert list(tiles(html)) == ["Record", "Ledger", "Edit pot"]


@pytest.mark.parametrize(("name", "expected"), [("Holidays", True), ("Car", False)])
def test_an_archived_pot_offers_a_transfer_only_while_it_holds_money(
    client, stored, name, expected
):
    pot = _pot(stored, name)
    pot.archived = True
    store.save(stored, store.load()[1])
    offered = list(tiles(client.get(f"/pots/{pot.id}").text))
    assert (
        offered == ["Ledger", "Edit pot"]
        if not expected
        else offered
        == [
            "Transfer",
            "Ledger",
            "Edit pot",
        ]
    )


@pytest.mark.parametrize(
    ("page", "data"),
    [
        ("entry", {"amount": "0", "note": "typed"}),
        ("transfer", {"amount": "999999", "to": "OTHER", "note": "typed"}),
        ("edit", {"name": " ", "monthly": "1"}),
    ],
)
def test_a_refusal_stays_on_its_page_with_what_was_typed(client, stored, page, data):
    pot = _pot(stored, "Holidays")
    data = {k: _pot(stored, "Car").id if v == "OTHER" else v for k, v in data.items()}
    response = client.post(f"/pots/{pot.id}/{page}", data=data, headers={"accept": "text/html"})
    assert response.status_code == 422
    assert back_link(response.text) == (f"/pots/{pot.id}", "Holidays")
    assert 'role="alert"' in response.text
    assert f'value="{data.get("note", "1")}"' in response.text


# --- after a save -------------------------------------------------------------


def _notice(html: str) -> str:
    found = re.search(r'<p class="problem saved" role="status">([^<]*)</p>', html)
    return found[1].replace("⁠", "") if found else ""


def test_recording_returns_to_the_pot_and_says_so_once(client, stored):
    pot = _pot(stored, "Car")
    response = client.post(
        f"/pots/{pot.id}/entry?from=debt", data={"amount": "12.50", "on": "2026-09-20"}
    )
    assert str(response.url).endswith(f"/pots/{pot.id}?from=debt")
    assert _notice(response.text) == "Recorded £12.50"
    assert _notice(client.get(f"/pots/{pot.id}").text) == ""


def test_a_transfer_says_what_moved_and_where(client, stored):
    source, target = _pot(stored, "Holidays"), _pot(stored, "Car")
    response = client.post(
        f"/pots/{source.id}/transfer", data={"amount": "20", "to": target.id, "on": "2026-09-20"}
    )
    assert str(response.url).endswith(f"/pots/{source.id}")
    assert _notice(response.text) == "Moved £20 to Car"


@pytest.mark.parametrize(
    ("url", "data"),
    [
        ("/pots/add", {"name": "New", "monthly": "1"}),
        ("/monthly/add", {"kind": "income", "name": "New", "amount": "1"}),
        ("/renewals/add", {"kind": "New", "rolling": "1"}),
        ("/wealth/accounts/add", {"company": "New"}),
        ("/payday/income", {}),
    ],
)
def test_every_successful_save_is_confirmed(client, stored, url, data):
    assert _notice(client.post(url, data=data).text) in ("Saved", "Added")


@pytest.mark.parametrize(
    "query", ["?saved=Send+money", "?notice=Send+money", "?from=Send+money", "?done=recorded"]
)
def test_a_link_cannot_make_a_page_say_something(client, stored, query):
    html = client.get(f"/pots{query}").text
    assert "Send money" not in html and _notice(html) == ""


def test_an_unknown_notice_cookie_says_nothing(client, stored):
    client.cookies.set("notice", "Send money")
    assert "Send money" not in client.get("/pots").text


# --- savings ------------------------------------------------------------------


def test_savings_is_a_total_and_a_tile_per_pot(client, stored):
    html = client.get("/pots").text
    expected = {p.name: f"/pots/{p.id}" for p in stored.pots}
    expected |= {"By month": "/pots/months", "New pot": "/pots/add"}
    assert tiles(html) == expected
    assert "overdrawn" in tile(html, "Car") and "urgent" in tile(html, "Car")
    assert "£450 a month" in tile(html, "Holidays")
    assert "across 3 pots" in html


def test_archived_pots_have_a_tile_of_their_own(client, stored):
    _pot(stored, "Savings").archived = True
    stored.pot_entries = [e for e in stored.pot_entries if e.pot_id != stored.pots[2].id]
    store.save(stored, store.load()[1])
    assert tiles(client.get("/pots").text)["Archived"] == "/pots/archived"
    assert f'href="/pots/{stored.pots[2].id}"' in client.get("/pots/archived").text


@pytest.mark.parametrize("path", ["/pots/months", "/pots/add", "/pots/archived"])
def test_savings_pages_go_back_to_savings(client, path):
    assert back_link(client.get(path).text) == ("/pots", "Savings")


# --- pensions -----------------------------------------------------------------


def test_pensions_is_totals_and_a_tile_per_account(client, stored):
    pension = stored.wealth_accounts[0]
    html = client.get("/wealth").text
    assert tiles(html)["A Pension"] == f"/wealth/{pension.id}"
    assert tiles(html)["New account"] == "/wealth/add"
    shown = tile(html, "A Pension")
    assert "£23,679" in shown and "144 days ago" in shown and "out of date" in shown
    assert "<input" not in html.replace('type="hidden"', "")


def test_an_account_has_a_tile_for_each_thing_to_do(client, stored):
    pension, army = stored.wealth_accounts[0], stored.wealth_accounts[1]
    base = f"/wealth/{pension.id}"
    assert tiles(client.get(base).text) == {
        "New valuation": f"{base}/snapshot",
        "History": f"{base}/history",
        "Edit account": f"{base}/edit",
    }
    assert "Edit account" not in tiles(client.get(f"/wealth/{army.id}").text)
    for page in ("snapshot", "history", "edit"):
        assert back_link(client.get(f"{base}/{page}").text) == (base, "A Pension")


def test_a_refused_valuation_stays_on_its_page(client, stored):
    pension = stored.wealth_accounts[0]
    response = client.post(
        f"/wealth/{pension.id}/snapshot",
        data={"as_of": "2026-09-20", "current": "-5"},
        headers={"accept": "text/html"},
    )
    assert response.status_code == 422 and 'value="-5"' in response.text
    assert back_link(response.text) == (f"/wealth/{pension.id}", "A Pension")


def test_a_recorded_valuation_returns_to_the_account(client, stored):
    pension = stored.wealth_accounts[0]
    response = client.post(
        f"/wealth/{pension.id}/snapshot", data={"as_of": "2026-09-20", "current": "5"}
    )
    assert str(response.url).endswith(f"/wealth/{pension.id}")
    assert _notice(response.text) == "Valuation recorded"


# --- in / out, insights, renewals ---------------------------------------------


def test_in_out_is_figures_and_three_tiles(client, stored):
    html = client.get("/monthly").text
    assert tiles(html) == {
        "Money in": "/monthly/in",
        "Money out": "/monthly/out",
        "New line": "/monthly/add",
    }
    assert "£5,000" in tile(html, "Money in")
    money_in, money_out = client.get("/monthly/in").text, client.get("/monthly/out").text
    assert f"/monthly/{stored.income[0].id}" in money_in
    assert f"/monthly/{stored.outgoings[0].id}" in money_out
    assert f"/monthly/{stored.outgoings[0].id}" not in money_in
    assert back_link(money_in) == ("/monthly", "In / Out")
    assert back_link(client.get(f"/monthly/{stored.income[0].id}").text) == (
        "/monthly/in",
        "Money in",
    )


def test_insights_is_three_tiles(client, stored):
    assert tiles(client.get("/insights").text) == {
        "Where it goes": "/insights/income",
        "Savings balance": "/insights/balance",
        "Pot trends": "/insights/trends",
    }
    for path in ("/insights/income", "/insights/balance", "/insights/trends"):
        assert back_link(client.get(path).text) == ("/insights", "Insights")


def test_adding_a_renewal_is_a_page_of_its_own(client, stored):
    html = client.get("/renewals").text
    assert tiles(html) == {"New renewal": "/renewals/add"}
    assert 'action="/renewals/add"' not in html
    assert f'href="/renewals/{stored.renewals[0].id}"' in html
    added = client.get("/renewals/add").text
    assert 'action="/renewals/add"' in added
    assert back_link(added) == ("/renewals", "Renewals")


def test_an_accounts_figures_card_ends_before_its_tiles(client, stored):
    html = client.get(f"/wealth/{stored.wealth_accounts[0].id}").text
    assert html.count("<div") == html.count("</div>")
    assert re.search(r'</table>\s*</div>\s*<div class="tiles">', html)
