"""Where a page leads back to, what Today opens, and the wording."""

from __future__ import annotations

import re
from datetime import date

import pytest
from test_navigation import back_link

from finances import calc, store
from finances.model import Document, Line, PaydayRun, Pot, PotEntry, Renewal

TODAY = date(2026, 9, 29)


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


ORIGINS = {
    "debt": ("/debt", "Debt"),
    "renewals": ("/renewals", "Renewals"),
    "insights": ("/insights", "Insights"),
    "today": ("/today", "Today"),
}


@pytest.mark.parametrize("origin", ORIGINS)
def test_a_line_leads_back_to_where_it_was_opened_from(client, stored, origin):
    line = stored.outgoings[0]
    url = f"/monthly/{line.id}?from={origin}"
    assert back_link(client.get(url).text) == ORIGINS[origin]
    data = {"name": "Mortgage", "amount": "900", "side": "outgoing", "active": "1"}
    saved = client.post(f"/monthly/{line.id}/edit?from={origin}", data=data)
    assert saved.url.path == ORIGINS[origin][0]


@pytest.mark.parametrize("origin", ORIGINS)
def test_a_renewal_leads_back_to_where_it_was_opened_from(client, stored, origin):
    renewal = stored.renewals[0]
    url = f"/renewals/{renewal.id}"
    assert back_link(client.get(f"{url}?from={origin}").text) == ORIGINS[origin]
    saved = client.post(f"{url}?from={origin}", data={"kind": "MOT", "expires_on": "2027-01-01"})
    assert saved.url.path == ORIGINS[origin][0]


@pytest.mark.parametrize("origin", ["https://evil.example", "//evil.example", "Today", ""])
def test_an_unknown_origin_is_ignored(client, stored, origin):
    line = stored.outgoings[0]
    html = client.get(f"/monthly/{line.id}", params={"from": origin}).text
    assert back_link(html) == ("/monthly/out", "Money out")
    saved = client.post(
        f"/monthly/{line.id}/delete", params={"from": origin}, follow_redirects=False
    )
    assert saved.headers["location"] == "/monthly/out"


# --- today --------------------------------------------------------------------


def _short_of(line_name: str = "Car loan") -> tuple[Document, Line, Pot]:
    pot = Pot(name="Loan pot", monthly_pence=0)
    pot.set_purpose("debt")
    line = Line(name=line_name, amount_pence=1_000, owed_pence=90_000, pot_id=pot.id)
    line.set_group("debt")
    line.ends_on = date(2026, 10, 10)
    return Document(outgoings=[line], pots=[pot]), line, pot


def test_today_opens_the_thing_itself(client, stored):
    mot = stored.renewals[0]
    mot.expires_on = date(2026, 10, 10)
    car = stored.pots[1]
    pension = stored.wealth_accounts[0]
    store.save(stored, store.load()[1])
    html = client.get("/today").text
    for href in (f"/renewals/{mot.id}", f"/pots/{car.id}", f"/wealth/{pension.id}", "/payday"):
        assert f'href="{href}?from=today"' in html, href
    assert "Pension figures are out of date" in html and "Wealth" not in html


def test_a_short_debt_opens_its_line_from_today_and_still_shows_on_the_debt_tile(client):
    document, line, _ = _short_of()
    store.save(document)
    assert f'href="/monthly/{line.id}?from=today"' in client.get("/today").text
    home = client.get("/").text
    assert re.search(r'href="/debt">\s*<div class="label">Debt</div>\s*<div[^>]*>Car loan', home)


# --- wording ------------------------------------------------------------------


def test_a_ledger_row_without_a_note_says_what_happened(client):
    pot = Pot(name="Car")
    entries = [
        PotEntry(pot_id=pot.id, on=date(2026, 9, 1), amount_pence=-100, kind="spend"),
        PotEntry(pot_id=pot.id, on=date(2026, 9, 2), amount_pence=200, kind="deposit"),
        PotEntry(
            pot_id=pot.id,
            on=date(2026, 9, 3),
            amount_pence=300,
            kind="payday",
            note="Payday 2026-09",
        ),
    ]
    store.save(Document(pots=[pot], pot_entries=entries))
    html = client.get(f"/pots/{pot.id}/ledger").text
    cells = [" ".join(c.split()) for c in re.findall(r"<td>(.*?)</td>", html, re.S)]
    assert cells == ["Payday September", "Added", "Spent"]
    assert "Payday September" in client.get("/pots/months").text


def test_one_pot_is_not_one_pots(client):
    store.save(Document(pots=[Pot(name="Car")]))
    assert "across 1 pot<" in client.get("/pots").text
    assert "1 pot to top up" in client.get("/today").text


def test_payday_transfers_are_headed_and_say_what_each_figure_is(client, stored):
    html = client.get("/payday").text
    card = html[html.index('id="transfers"') :]
    assert re.search(r'<th>To</th>\s*<th class="num">Amount</th>', card)
    assert "Pot top-ups" in card and "Left over" in card


def test_an_insights_category_looks_like_something_to_tap(client, stored):
    html = client.get("/insights/income").text
    assert re.search(r'<a class="part" href="/insights/housing">Housing &rsaquo;</a>', html)
    assert back_link(client.get("/insights/housing").text) == ("/insights/income", "Where it goes")


def test_a_money_in_line_has_no_category_box(client, stored):
    assert 'name="category"' not in client.get(f"/monthly/{stored.income[0].id}").text
    assert 'name="category"' in client.get(f"/monthly/{stored.outgoings[0].id}").text


def test_the_record_box_refuses_a_negative_in_the_browser(client, stored):
    html = client.get(f"/pots/{stored.pots[0].id}/entry").text
    assert re.search(r'id="amount" name="amount"[^>]*min="0.01"', html)


# --- renewals need a date -----------------------------------------------------


@pytest.mark.parametrize("path", ["/renewals/add", "edit"])
def test_a_renewal_needs_a_date_unless_it_is_rolling(client, stored, path):
    url = f"/renewals/{stored.renewals[0].id}" if path == "edit" else path
    response = client.post(url, data={"kind": "Typed"}, headers={"accept": "text/html"})
    assert response.status_code == 422
    assert "Pick a date, or tick Rolling." in response.text and 'value="Typed"' in response.text
    assert client.post(url, data={"kind": "Typed", "rolling": "1"}).status_code == 200


def test_a_stored_renewal_without_a_date_still_shows(client):
    renewal = Renewal(kind="Passport")
    store.save(Document(renewals=[renewal]))
    assert "no date" in client.get("/renewals").text
    assert client.get(f"/renewals/{renewal.id}").status_code == 200


# --- nothing to show ----------------------------------------------------------


def test_the_debt_pots_table_is_hidden_when_every_one_is_linked(client):
    document, _, _ = _short_of()
    store.save(document)
    assert "Debt pots" not in client.get("/debt").text


def test_an_empty_document_has_no_flat_chart_or_nought_movements(client):
    store.save(Document())
    assert "data-chart" not in client.get("/insights/balance").text
    assert "Nothing moved in the last 7 days" in client.get("/").text


def test_a_payday_with_nothing_in_the_week_is_still_counted():
    document = Document(payday_runs=[PaydayRun(month="2026-09", run_on=TODAY)])
    assert calc.recent_movements(document, TODAY)
