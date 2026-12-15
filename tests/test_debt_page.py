"""The Debt section, black box: the home tile and /debt, read back through HTML.

Debt is pots whose purpose is Debt and money-out lines in the "Debt & credit"
category, brought together with the monthly total and what is set aside.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

import pytest

from finances import calc, store
from finances.model import Document, Line, Pot, PotEntry, Transfer
from finances.money import format_money


def _save(document: Document) -> Document:
    store.save(document)
    return document


def _debt_pot(name: str, monthly: int, **kwargs) -> Pot:
    pot = Pot(name=name, monthly_pence=monthly, **kwargs)
    pot.set_purpose("debt")
    return pot


def _debt_line(name: str, amount: int, **kwargs) -> Line:
    line = Line(name=name, amount_pence=amount, **kwargs)
    line.set_group("debt")
    return line


def _opening(pot: Pot, pence: int) -> PotEntry:
    return PotEntry(pot_id=pot.id, on=date(2026, 9, 1), amount_pence=pence, kind="opening")


def _figure(html: str, label: str) -> str:
    """The value beside one of the page's headline figures."""
    match = re.search(
        rf'<div class="label">{re.escape(label)}</div>\s*<div class="value">([^<]*)</div>', html
    )
    assert match is not None, f"no {label} figure"
    return match.group(1).strip()


def _tile(html: str, title: str) -> str:
    start = html.index(f'<div class="label">{title}</div>')
    opening = html.rindex("<a ", 0, start)
    return html[opening : html.index("</a>", start)]


def _home(client, monkeypatch) -> str:
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 9, 20))
    return client.get("/").text


@pytest.fixture
def debts() -> dict[str, Any]:
    """A document with every kind of debt item the page has to sort out."""
    document = Document()
    document.income = [
        Line(name="Salary", amount_pence=300_000),
        # Money in is never debt, whatever its name says.
        Line(name="Loan repayment from Dad", amount_pence=5_000),
    ]
    card = _debt_line("Credit card", 20_000)
    guessed = Line(name="Car finance", amount_pence=15_000)  # no category chosen: guessed
    gone = _debt_line("Old overdraft", 9_900, active=False)
    not_debt = Line(name="Klarna shoes", amount_pence=4_000)
    not_debt.set_group("other")  # chosen away from debt despite the name
    document.outgoings = [card, guessed, gone, not_debt, Line(name="Mortgage", amount_pence=90_000)]

    live = _debt_pot("Loan pot", 5_000)
    off_payday = _debt_pot("Lump sum", 7_000, counts_toward_payday=False)
    archived_held = _debt_pot("Old card pot", 1_000, archived=True)
    archived_empty = _debt_pot("Paid off", 3_000, archived=True)
    overdrawn = _debt_pot("Overdrawn", 2_000)
    savings = Pot(name="Holiday", monthly_pence=50_000)  # not debt
    document.pots = [live, off_payday, archived_held, archived_empty, overdrawn, savings]
    document.pot_entries = [
        _opening(live, 12_345),
        _opening(off_payday, 100_000),
        _opening(archived_held, 500),
        _opening(overdrawn, -2_500),
        _opening(savings, 999_900),
    ]
    document.transfers = [Transfer(label="Pots", amount_pence=None, tracks_pots=True)]
    _save(document)
    return {
        "doc": document,
        "card": card,
        "guessed": guessed,
        "gone": gone,
        "not_debt": not_debt,
        "live": live,
        "off_payday": off_payday,
        "archived_held": archived_held,
        "archived_empty": archived_empty,
        "overdrawn": overdrawn,
        "savings": savings,
    }


# --- access -------------------------------------------------------------------


def test_the_debt_page_needs_the_passcode(anonymous):
    response = anonymous.get("/debt")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_the_debt_page_is_read_only(client):
    assert client.post("/debt").status_code in (404, 405)


# --- what is on the page --------------------------------------------------------


def test_the_debt_page_links_every_debt_item_to_its_edit_page(client, debts):
    html = client.get("/debt").text
    for key in ("card", "guessed", "gone"):
        line = debts[key]
        assert f'href="/monthly/{line.id}?from=debt"' in html, key
    for key in ("live", "off_payday", "archived_held", "overdrawn"):
        pot = debts[key]
        assert f'href="/pots/{pot.id}?from=debt"' in html, key


def test_the_debt_page_leaves_out_what_is_not_debt(client, debts):
    html = client.get("/debt").text
    assert "Salary" not in html and "Loan repayment from Dad" not in html
    assert "Mortgage" not in html and "Holiday" not in html
    assert "Klarna shoes" not in html  # chosen category wins over the name
    assert f"/pots/{debts['savings'].id}" not in html


def test_an_archived_debt_pot_with_nothing_in_it_is_left_out(client, debts):
    html = client.get("/debt").text
    assert "Paid off" not in html
    assert f"/pots/{debts['archived_empty'].id}" not in html


def test_an_archived_debt_pot_still_holding_money_is_shown_and_marked(client, debts):
    html = client.get("/debt").text
    row = html[html.index("Old card pot") :]
    row = row[: row.index("</tr>")]
    assert "archived" in row and "£5" in row


def test_an_inactive_debt_line_is_shown_but_marked(client, debts):
    html = client.get("/debt").text
    row = html[html.index("Old overdraft") :]
    row = row[: row.index("</tr>")]
    assert "inactive" in row


def test_an_overdrawn_debt_pot_shows_a_negative_balance_in_pounds(client, debts):
    html = client.get("/debt").text
    row = html[html.index(">Overdrawn<") :]
    row = row[: row.index("</tr>")]
    assert "-£25" in row.replace("\u2060", "")
    assert "-25.0" not in row and "-2500" not in row


def test_a_name_is_escaped_on_the_debt_page(client):
    _save(Document(outgoings=[_debt_line("<script>alert(1)</script> card", 1_000)]))
    html = client.get("/debt").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_a_pre_category_debt_pot_and_line_still_count(client):
    # Stored before `category`: only the flags say debt.
    pot = Pot(name="Old style pot", monthly_pence=1_000, debt=True)
    line = Line(name="Old style payment", amount_pence=2_000, debt=True)
    _save(
        Document(
            outgoings=[line],
            pots=[pot],
            transfers=[Transfer(label="Pots", amount_pence=None, tracks_pots=True)],
        )
    )
    html = client.get("/debt").text
    assert f"/pots/{pot.id}" in html and f"/monthly/{line.id}" in html
    assert _figure(html, "Monthly") == "£30"


# --- the figures ------------------------------------------------------------------


def test_the_monthly_total_is_active_lines_and_the_payday_pots(client, debts):
    # Lines: 200 + 150 active (99 inactive left out). Pots topped up on payday:
    # Loan pot 50 and Overdrawn 20; not Lump sum (off payday) nor the archived ones.
    html = client.get("/debt").text
    assert _figure(html, "Monthly") == "£420"


def test_in_debt_pots_is_every_debt_pot_balance(client, debts):
    # 123.45 + 1000 + 5 (archived, still held) - 25 (overdrawn).
    html = client.get("/debt").text
    assert _figure(html, "In debt pots") == "£1,103.45"


def test_the_home_tile_matches_the_page(client, debts, monkeypatch):
    tile = _tile(_home(client, monkeypatch), "Debt")
    assert 'href="/debt"' in tile
    page = client.get("/debt").text
    assert _figure(page, "Monthly") in tile


def test_the_monthly_total_matches_debt_in_where_the_income_goes(client, debts):
    """The same debt, two screens: /debt and Insights' debt part must agree."""
    document = debts["doc"]
    expected = calc.summary(document).parts["debt"]
    html = client.get("/debt").text
    assert _figure(html, "Monthly") == format_money(expected)


def test_insights_debt_breakdown_lists_the_same_items(client, debts):
    """Everything counted in /insights/debt (active) is on /debt too."""
    insights = client.get("/insights/debt").text
    debt = client.get("/debt").text
    for href in set(re.findall(r'href="(/(?:monthly|pots)/[0-9a-f]+)"', insights)):
        assert href in debt, href


def _footers(html: str) -> list[str]:
    """Every "Total" row's figures, in page order."""
    feet = re.findall(r"<tfoot>(.*?)</tfoot>", html, re.S)
    return re.findall(r'<th class="num">([^<]*)</th>', feet[0]) if feet else []


def _listed_monthly(html: str) -> int:
    """The payments total plus the pots' monthly total, as the page's own tables show them."""
    from finances.money import parse_money

    payments = html[html.index("Monthly payments") : html.index("Debt pots")]
    pots = html[html.index("Debt pots") :]
    total = 0
    found = _footers(payments)
    if found:
        total += parse_money(found[0].replace("£", "").replace(",", ""))
    found = _footers(pots)
    if found:
        total += parse_money(found[0].replace("£", "").replace(",", ""))
    return total


def test_the_headline_monthly_is_what_the_tables_list(client, debts):
    html = client.get("/debt").text
    assert _figure(html, "Monthly") == format_money(_listed_monthly(html))


def test_with_no_transfer_tracking_the_pots_the_headline_is_insights_figure(client):
    """No transfer tops the pots up, so Insights counts only the line; the pot
    shows a dash for monthly and the headline agrees with Insights."""
    _save(Document(pots=[_debt_pot("Loan pot", 5_000)], outgoings=[_debt_line("Card", 1_000)]))
    html = client.get("/debt").text
    assert _figure(html, "Monthly") == "£10"
    assert _figure(html, "Monthly") == format_money(_listed_monthly(html))
    row = html[html.index("Loan pot") :]
    row = row[: row.index("</tr>")]
    assert "&mdash;" in row and "£50" not in row
    assert "only counts what Payday tops up" in html


def test_a_debt_pot_is_counted_per_tracking_transfer_in_headline_and_row(client):
    """Two tracking transfers top the pot up twice a month, as Insights counts it."""
    _save(
        Document(
            pots=[_debt_pot("Loan pot", 5_000)],
            outgoings=[_debt_line("Card", 1_000)],
            transfers=[
                Transfer(label="Pots A", amount_pence=None, tracks_pots=True),
                Transfer(label="Pots B", amount_pence=None, tracks_pots=True),
            ],
        )
    )
    html = client.get("/debt").text
    assert _figure(html, "Monthly") == "£110"
    assert _figure(html, "Monthly") == format_money(_listed_monthly(html))
    row = html[html.index("Loan pot") :]
    row = row[: row.index("</tr>")]
    assert "£100" in row


def test_a_bills_pot_named_like_a_loan_is_listed_with_its_monthly(client):
    """pot_part goes by name for a bills pot, so Insights counts "Car loan" as
    debt; the page lists it, so the headline has a row to explain it."""
    pot = Pot(name="Car loan", monthly_pence=10_000)
    pot.set_purpose("bills")
    _save(
        Document(
            pots=[pot],
            transfers=[Transfer(label="Pots", amount_pence=None, tracks_pots=True)],
        )
    )
    html = client.get("/debt").text
    assert f'href="/pots/{pot.id}?from=debt"' in html
    assert _figure(html, "Monthly") == "£100"
    assert _figure(html, "Monthly") == format_money(_listed_monthly(html))


def test_the_tile_does_not_say_nothing_tracked_while_debt_pots_hold_money(client, monkeypatch):
    pot = _debt_pot("Lump sum", 0, counts_toward_payday=False)
    _save(Document(pots=[pot], pot_entries=[_opening(pot, 100_000)]))
    assert "Lump sum" in client.get("/debt").text
    tile = _tile(_home(client, monkeypatch), "Debt")
    assert "nothing tracked" not in tile
    assert "no monthly payments" in tile


def test_the_headline_is_the_sum_of_listed_rows_and_insights_total(client, debts):
    """One set of rules: the headline, the rows, and /insights/debt agree."""
    html = client.get("/debt").text
    insights = client.get("/insights/debt").text
    headline = _figure(html, "Monthly")
    assert headline == format_money(_listed_monthly(html))
    assert headline == format_money(calc.summary(debts["doc"]).parts["debt"])
    assert f"{headline} a month" in insights


def test_the_set_aside_figure_is_called_in_debt_pots(client, debts):
    html = client.get("/debt").text
    assert _figure(html, "In debt pots") == "£1,103.45"
    assert "Set aside" not in html


def test_the_payments_table_has_column_headers(client, debts):
    html = client.get("/debt").text
    payments = html[html.index("Monthly payments") : html.index("Debt pots")]
    assert "<thead>" in payments and "Payment" in payments and "Monthly" in payments


def test_no_note_when_every_debt_pot_is_topped_up_on_payday(client):
    pot = _debt_pot("Loan pot", 5_000)
    _save(
        Document(
            pots=[pot], transfers=[Transfer(label="Pots", amount_pence=None, tracks_pots=True)]
        )
    )
    assert "only counts what Payday tops up" not in client.get("/debt").text


def test_pence_are_shown_on_the_monthly_total(client):
    _save(
        Document(
            outgoings=[_debt_line("Card", 1_234)],
            pots=[_debt_pot("Pot", 1)],
            transfers=[Transfer(label="Pots", amount_pence=None, tracks_pots=True)],
        )
    )
    html = client.get("/debt").text
    assert _figure(html, "Monthly") == "£12.35"


def test_a_line_moved_out_of_debt_leaves_the_page(client):
    line = _debt_line("Card", 1_000)
    _save(Document(outgoings=[line]))
    assert f"/monthly/{line.id}" in client.get("/debt").text
    client.post(
        f"/monthly/{line.id}/edit",
        data={
            "name": "Card",
            "amount": "10",
            "side": "outgoing",
            "active": "on",
            "category": "other",
        },
    )
    assert f"/monthly/{line.id}" not in client.get("/debt").text


def test_a_pot_given_the_debt_purpose_joins_the_page(client):
    client.post("/pots/add", data={"name": "New loan pot", "monthly": "40", "purpose": "debt"})
    html = client.get("/debt").text
    assert "New loan pot" in html


# --- empty -------------------------------------------------------------------------


def test_an_empty_document_shows_the_debt_page_and_tile(client, monkeypatch):
    _save(Document())
    response = client.get("/debt")
    assert response.status_code == 200
    assert _figure(response.text, "Monthly") == "£0"
    tile = _tile(_home(client, monkeypatch), "Debt")
    assert "£" not in tile or "£0" in tile


def test_only_archived_empty_debt_pots_is_the_empty_state(client):
    _save(Document(pots=[_debt_pot("Gone", 1_000, archived=True)]))
    html = client.get("/debt").text
    assert "Gone" not in html
    assert "No debt pots yet." in html


def test_the_debt_page_does_not_write_the_document(client, debts):
    before = store.load_raw() if hasattr(store, "load_raw") else None
    client.get("/debt")
    if before is not None:
        assert store.load_raw() == before
