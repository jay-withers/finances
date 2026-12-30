"""The forms, end to end: submit, then read the document back."""

from __future__ import annotations

import html as htmllib
import re
from datetime import date

import pytest

from finances import calc, store
from finances.api import routes
from finances.model import (
    Document,
    Line,
    PaydayRun,
    Pot,
    Transfer,
    WealthAccount,
    WealthSnapshot,
)
from finances.money import format_pounds


# Lookups that return None for "not there". In a test that expects it there,
# fail on that line rather than with an AttributeError on the next.
def _run(document: Document, month: str) -> PaydayRun:
    run = document.payday_run_for(month)
    assert run is not None, f"no payday run for {month}"
    return run


def _account(document: Document, account_id: str) -> WealthAccount:
    account = document.account(account_id)
    assert account is not None, f"no account {account_id}"
    return account


def _latest(document: Document, account_id: str) -> WealthSnapshot:
    snapshot = document.latest_snapshot(account_id)
    assert snapshot is not None, f"no snapshot for {account_id}"
    return snapshot


def reload() -> Document:
    document, _generation = store.load()
    return document


def pot_named(document: Document, name: str):
    return next(p for p in document.pots if p.name == name)


# --- home ---------------------------------------------------------------------


def _home(client, monkeypatch, today: date) -> str:
    monkeypatch.setattr("finances.api.routes._today", lambda: today)
    return client.get("/").text


def _tile(html: str, title: str) -> str:
    """The HTML of one tile, from its label to the next tile."""
    start = html.index(f'<div class="label">{title}</div>')
    opening = html.rindex("<a ", 0, start)
    return html[opening : html.index("</a>", start)]


def test_home_is_a_tile_per_area_and_nothing_else(client, monkeypatch):
    html = _home(client, monkeypatch, date(2026, 9, 20))
    for title, href in [
        ("Today", "/today"),
        ("Payday", "/payday"),
        ("Savings", "/pots"),
        ("In / Out", "/monthly"),
        ("Renewals", "/renewals"),
        ("Debt", "/debt"),
        ("Pensions", "/wealth"),
        ("Insights", "/insights"),
    ]:
        assert f'href="{href}"' in _tile(html, title), title
    # The attention list and the week's movements live on Today now.
    assert "Needs attention" not in html and "Last 7 days" not in html
    assert "/logout" in html


def test_the_today_tile_counts_what_needs_attention(client, monkeypatch):
    # 29 Sep: payday a day late, the MOT due, pensions stale, Car overdrawn.
    tile = _tile(_home(client, monkeypatch, date(2026, 9, 29)), "Today")
    assert "4 things to look at" in tile
    assert "Payday not yet run for September 2026, and 3 more" in tile  # the first first
    assert "urgent" in tile


def test_the_today_tile_is_all_clear_with_nothing_to_do(client, monkeypatch):
    store.save(Document())
    tile = _tile(_home(client, monkeypatch, date(2026, 9, 29)), "Today")
    assert "All clear" in tile and "Nothing moved in the last 7 days" in tile
    assert "urgent" not in tile and "warn" not in tile
    html = _home(client, monkeypatch, date(2026, 9, 29))
    assert "none coming up" in _tile(html, "Renewals")
    assert "No pots to top up" in _tile(html, "Payday")
    assert "None yet" in _tile(html, "Pensions")


def test_the_payday_tile_follows_the_month(client, stored, monkeypatch):
    before = _tile(_home(client, monkeypatch, date(2026, 9, 20)), "Payday")
    assert "Due 28 Sep" in before and "£500 to top up" in before
    assert "warn" not in before

    on_the_day = _tile(_home(client, monkeypatch, date(2026, 9, 28)), "Payday")
    assert "Not yet run" in on_the_day and "warn" in on_the_day

    late = _tile(_home(client, monkeypatch, date(2026, 9, 29)), "Payday")
    assert "urgent" in late

    holidays = pot_named(stored, "Holidays")
    client.post("/payday/run", data={"on": "2026-09-29", f"amount_{holidays.id}": "450"})
    done = _tile(_home(client, monkeypatch, date(2026, 9, 30)), "Payday")
    assert "Done for September" in done and "run 29 Sep" in done


def test_an_overdrawn_pot_shows_its_balance_in_pounds_not_a_float(client, monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 9, 20))
    assert "balance -£100" in client.get("/today").text


def test_the_savings_tile_flags_an_overdrawn_pot(client, monkeypatch):
    tile = _tile(_home(client, monkeypatch, date(2026, 9, 20)), "Savings")
    assert "£7,475" in tile  # every live pot
    assert "1 pot overdrawn" in tile and "urgent" in tile


def test_the_money_tile_shows_spare_or_the_shortfall(client, monkeypatch):
    tile = _tile(_home(client, monkeypatch, date(2026, 9, 20)), "In / Out")
    assert "£2,400" in tile and "spare a month" in tile
    client.post("/monthly/add", data={"kind": "outgoing", "name": "Yacht", "amount": "9000"})
    tile = _tile(_home(client, monkeypatch, date(2026, 9, 20)), "In / Out")
    assert "a month more out than in" in tile and "urgent" in tile


def test_the_renewals_tile_names_the_next_one(client, monkeypatch):
    soon = _tile(_home(client, monkeypatch, date(2026, 10, 7)), "Renewals")
    assert "Car MOT" in soon and "in 30 days" in soon and "warn" in soon
    # Red from two weeks out, matching the Today tile for the same renewal.
    close = _tile(_home(client, monkeypatch, date(2026, 10, 23)), "Renewals")
    assert "in 14 days" in close and "urgent" in close
    # Once expired the MOT stays named, since it is what needs dealing with.
    expired = _tile(_home(client, monkeypatch, date(2026, 11, 8)), "Renewals")
    assert "Car MOT" in expired and "expired 2 days ago" in expired and "urgent" in expired

    mot = next(r for r in reload().renewals if r.kind == "Car MOT")
    client.post(f"/renewals/{mot.id}", data={"kind": "Car MOT", "expires_on": "2027-11-06"})
    later = _tile(_home(client, monkeypatch, date(2026, 11, 8)), "Renewals")
    assert "Mortgage" in later and "in 204 days" in later and "warn" not in later
    all_expired = _tile(_home(client, monkeypatch, date(2028, 1, 1)), "Renewals")
    assert "expired" in all_expired and "urgent" in all_expired


def test_the_pensions_tile_says_when_figures_are_stale(client, monkeypatch):
    tile = _tile(_home(client, monkeypatch, date(2026, 9, 20)), "Pensions")
    assert "figures out of date" in tile and "warn" in tile
    fresh = _tile(_home(client, monkeypatch, date(2026, 5, 1)), "Pensions")
    assert "3 accounts" in fresh and "warn" not in fresh


def test_the_today_page_has_the_attention_list_and_the_week(client, monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 9, 4))
    html = client.get("/today").text
    assert "Needs attention" in html and "Last 7 days" in html
    assert "Car" in html  # the 2 Sep spend, inside the week


# --- payday -------------------------------------------------------------------


def test_payday_run_tops_up_every_pot(client, stored):
    holidays = pot_named(stored, "Holidays")
    car = pot_named(stored, "Car")

    response = client.post(
        "/payday/run",
        data={
            "on": "2026-09-25",
            f"amount_{holidays.id}": "450",
            f"amount_{car.id}": "50",
        },
    )
    assert response.status_code == 200

    document = reload()
    balances = calc.pot_balances(document, date.max)
    assert balances[holidays.id] == 127_500 + 45_000
    assert balances[car.id] == -10_000 + 5_000

    run = _run(document, "2026-09")
    assert run.run_on == date(2026, 9, 25)
    assert len(run.entry_ids) == 2


def test_payday_skips_a_pot_left_blank(client, stored):
    """An unusual month is recorded as what happened, not as the default."""
    holidays = pot_named(stored, "Holidays")
    car = pot_named(stored, "Car")

    client.post(
        "/payday/run",
        data={"on": "2026-09-25", f"amount_{holidays.id}": "450", f"amount_{car.id}": ""},
    )

    document = reload()
    assert calc.pot_balances(document, date.max)[car.id] == -10_000  # untouched
    assert len(_run(document, "2026-09").entry_ids) == 1


def test_payday_accepts_an_unusual_amount(client, stored):
    holidays = pot_named(stored, "Holidays")
    client.post("/payday/run", data={"on": "2026-09-25", f"amount_{holidays.id}": "900"})
    assert calc.pot_balances(reload(), date.max)[holidays.id] == 127_500 + 90_000


def test_rerunning_payday_replaces_rather_than_doubles(client, stored):
    """The correction path. Two runs for one month would double every balance."""
    holidays = pot_named(stored, "Holidays")
    form = {"on": "2026-09-25", f"amount_{holidays.id}": "450"}

    client.post("/payday/run", data=form)
    client.post("/payday/run", data=form)

    document = reload()
    assert calc.pot_balances(document, date.max)[holidays.id] == 127_500 + 45_000
    assert len(document.payday_runs) == 1
    assert len([e for e in document.pot_entries if e.kind == "payday"]) == 1


def test_rerunning_with_a_different_amount_corrects_it(client, stored):
    holidays = pot_named(stored, "Holidays")
    client.post("/payday/run", data={"on": "2026-09-25", f"amount_{holidays.id}": "450"})
    # As the page opened on the recorded payday sends it.
    seen = routes._seen(_run(reload(), "2026-09"))
    client.post(
        "/payday/run",
        data={"on": "2026-09-25", f"amount_{holidays.id}": "500", "seen": seen},
    )
    assert calc.pot_balances(reload(), date.max)[holidays.id] == 127_500 + 50_000


def test_payday_zero_amount_is_treated_as_skipped(client, stored):
    """Typed as "0" rather than left blank, a pot still sits this month out."""
    holidays = pot_named(stored, "Holidays")
    client.post("/payday/run", data={"on": "2026-09-25", f"amount_{holidays.id}": "0"})

    document = reload()
    assert calc.pot_balances(document, date.max)[holidays.id] == 127_500  # untouched
    assert _run(document, "2026-09").entry_ids == []


def test_payday_transfer_amount_is_saved(client, stored):
    fixed = next(t for t in stored.transfers if not t.tracks_pots and t.amount_pence is not None)
    client.post("/payday/transfers", data={f"transfer_{fixed.id}": "1250"})
    assert calc.transfer_amount(reload(), fixed.id) == 125_000


def test_payday_transfer_can_be_renamed(client, stored):
    """A transfer's destination changes (Chase to Plum), so its label is editable."""
    fixed = next(t for t in stored.transfers if not t.tracks_pots and t.amount_pence is not None)
    client.post(
        "/payday/transfers",
        data={f"label_{fixed.id}": "  Plum  ", f"transfer_{fixed.id}": "1100"},
    )
    updated = next(t for t in reload().transfers if t.id == fixed.id)
    assert updated.label == "Plum"
    assert updated.amount_pence == 110_000


def test_a_blank_transfer_label_is_refused(client, stored):
    fixed = next(t for t in stored.transfers if not t.tracks_pots and t.amount_pence is not None)
    response = client.post("/payday/transfers", data={f"label_{fixed.id}": "   "})
    assert response.status_code == 422
    assert reload() == stored


def test_the_payday_form_offers_each_transfer_label_for_editing(client, stored):
    html = client.get("/payday").text
    for transfer in stored.transfers:
        assert re.search(rf'name="label_{transfer.id}"\s+value="{transfer.label}"', html)


def test_a_transfer_note_can_be_edited_or_cleared(client, stored):
    """The note under a step may still name the old destination."""
    remainder = next(t for t in stored.transfers if t.amount_pence is None and not t.tracks_pots)
    tracking = next(t for t in stored.transfers if t.tracks_pots)
    client.post(
        "/payday/transfers",
        data={f"note_{remainder.id}": "  what Lloyds keeps  ", f"note_{tracking.id}": ""},
    )
    notes = {t.id: t.note for t in reload().transfers}
    assert notes[remainder.id] == "what Lloyds keeps"
    assert notes[tracking.id] == ""


def test_a_missing_note_field_keeps_the_note(client, stored):
    remainder = next(t for t in stored.transfers if t.amount_pence is None and not t.tracks_pots)
    client.post("/payday/transfers", data={f"label_{remainder.id}": "Lloyds"})
    assert next(t for t in reload().transfers if t.id == remainder.id).note == "remainder"


def test_the_payday_form_offers_each_transfer_note_for_editing(client, stored):
    html = client.get("/payday").text
    for transfer in stored.transfers:
        assert re.search(rf'name="note_{transfer.id}"\s+value="{transfer.note}"', html)


def test_payday_transfer_can_be_deleted(client, stored):
    fixed = next(t for t in stored.transfers if not t.tracks_pots and t.amount_pence is not None)
    client.post(f"/payday/transfers/{fixed.id}/delete")
    assert fixed.id not in [t.id for t in reload().transfers]


def test_payday_clears_the_today_nag(client, stored, monkeypatch):
    """The nag only starts on the 28th, so the Today page's clock is pinned here
    rather than relying on whatever day the suite happens to run on."""
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 9, 29))
    assert "Payday not yet run" in client.get("/today").text
    holidays = pot_named(stored, "Holidays")
    client.post("/payday/run", data={"on": "2026-09-25", f"amount_{holidays.id}": "450"})
    assert "Payday not yet run" not in client.get("/today").text


# --- pots ---------------------------------------------------------------------


def test_spend_is_stored_negative_whatever_sign_is_typed(client, stored):
    """ "100" and "-100" in the spend box must mean the same thing."""
    holidays = pot_named(stored, "Holidays")
    client.post(
        f"/pots/{holidays.id}/entry",
        data={"amount": "-100", "kind": "spend", "on": "2026-09-10", "note": "Deposit"},
    )
    assert calc.pot_balances(reload(), date.max)[holidays.id] == 127_500 - 10_000


def test_deposit_is_stored_positive(client, stored):
    car = pot_named(stored, "Car")
    client.post(
        f"/pots/{car.id}/entry",
        data={"amount": "25", "kind": "deposit", "on": "2026-09-10", "note": "Refund"},
    )
    assert calc.pot_balances(reload(), date.max)[car.id] == -10_000 + 2_500


def test_entry_can_be_deleted(client, stored):
    car = pot_named(stored, "Car")
    entry = reload().entries_for(car.id)[0]
    client.post(f"/pots/{car.id}/entry/{entry.id}/delete")
    assert entry.id not in [e.id for e in reload().pot_entries]


def test_deleting_a_payday_entry_detaches_it_from_the_run(client, stored):
    """Otherwise re-running the month would try to remove an entry already gone."""
    holidays = pot_named(stored, "Holidays")
    client.post("/payday/run", data={"on": "2026-09-25", f"amount_{holidays.id}": "450"})
    entry_id = _run(reload(), "2026-09").entry_ids[0]

    client.post(f"/pots/{holidays.id}/entry/{entry_id}/delete")
    assert _run(reload(), "2026-09").entry_ids == []

    # And re-running still works, from a page showing what is left of it.
    client.post(
        "/payday/run",
        data={
            "on": "2026-09-25",
            f"amount_{holidays.id}": "450",
            "seen": routes._seen(_run(reload(), "2026-09")),
        },
    )
    assert calc.pot_balances(reload(), date.max)[holidays.id] == 127_500 + 45_000


def test_add_and_edit_a_pot(client):
    client.post("/pots/add", data={"name": "New roof", "monthly": "75"})
    pot = pot_named(reload(), "New roof")
    assert pot.monthly_pence == 7_500
    assert pot.counts_toward_payday is True

    client.post(
        f"/pots/{pot.id}/edit",
        data={"name": "Roof", "monthly": "80", "counts": "1", "archived": "1"},
    )
    updated = next(p for p in reload().pots if p.id == pot.id)
    assert (updated.name, updated.monthly_pence, updated.archived) == ("Roof", 8_000, True)


def test_unchecking_counts_toward_payday_removes_it_from_the_run(client, stored):
    car = pot_named(stored, "Car")
    client.post(f"/pots/{car.id}/edit", data={"name": "Car", "monthly": "50"})
    assert "Car" not in [p.name for p in calc.payday_pots(reload())]


def test_pots_page_lists_largest_balance_first(client, stored):
    balances = calc.pot_balances(stored, date.max)
    expected = [p.name for p in sorted(stored.pots, key=lambda p: balances[p.id], reverse=True)]

    html = client.get("/pots").text

    positions = [html.index(f'<div class="label">{name}</div>') for name in expected]
    assert positions == sorted(positions)
    assert "/move" not in html


def test_pot_page_groups_its_ledger_by_month(client, stored):
    car = pot_named(stored, "Car")
    client.post(
        f"/pots/{car.id}/entry",
        data={"amount": "12.34", "kind": "deposit", "on": "2026-10-05", "note": "refund"},
    )

    html = client.get(f"/pots/{car.id}/ledger").text

    # Newest month first, and only the newest open.
    assert html.index("October 2026") < html.index("September 2026") < html.index("August 2026")
    assert html.count('" open>') == 1
    assert "in £12.34" in html
    assert "imported £200" in html
    assert "refund" in html
    assert f"/pots/{car.id}/entry/" in html  # the delete buttons survive


def test_deleting_an_entry_comes_back_to_its_month(client, stored):
    car = pot_named(stored, "Car")
    for on in ("2026-09-10", "2026-09-11", "2026-10-05"):
        client.post(f"/pots/{car.id}/entry", data={"amount": "1", "on": on})
    doomed = next(e for e in reload().pot_entries if e.on == date(2026, 9, 10))

    response = client.post(
        f"/pots/{car.id}/entry/{doomed.id}/delete",
        data={"month": "2026-09"},
        follow_redirects=False,
    )
    assert response.headers["location"] == f"/pots/{car.id}/ledger?month=2026-09"

    html = client.get(response.headers["location"]).text
    assert html.count('<details class="month"') == 3
    assert '<details class="month" id="month-2026-09" open' in html
    assert '<details class="month" id="month-2026-10" open' not in html


def test_a_month_not_in_the_ledger_opens_the_newest(client, stored):
    car = pot_named(stored, "Car")
    for month in ("nonsense", "2020-01"):
        html = client.get(f"/pots/{car.id}/ledger?month={month}").text
        assert '<details class="month" id="month-2026-09" open' in html


def test_a_month_that_is_not_a_month_is_not_put_in_the_redirect(client, stored):
    car = pot_named(stored, "Car")
    entry = next(e for e in stored.pot_entries if e.pot_id == car.id)
    response = client.post(
        f"/pots/{car.id}/entry/{entry.id}/delete",
        data={"month": "x\r\nSet-Cookie: a=b"},
        follow_redirects=False,
    )
    assert response.headers["location"] == f"/pots/{car.id}/ledger"


def test_pot_page_with_no_entries_says_so(client):
    client.post("/pots/add", data={"name": "Empty", "monthly": ""})
    pot = pot_named(reload(), "Empty")
    assert "Nothing recorded yet." in client.get(f"/pots/{pot.id}/ledger").text


def test_pots_page_has_every_pot_by_month(client, stored):
    by_month = client.get("/pots/months").text
    assert "September 2026" in by_month and "August 2026" in by_month
    # Labelled with the pot it belongs to, and no delete from here.
    assert ">Car</a>" in by_month
    assert "/delete" not in by_month
    assert "imported" in by_month
    # "out" says the direction; a minus as well would read as money coming back.
    assert "out £300" in by_month and "out -£300" not in by_month


def test_unknown_pot_redirects_rather_than_500s(client):
    assert client.get("/pots/nope").status_code == 200


# --- insights -----------------------------------------------------------------


@pytest.fixture
def november(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 11, 5))


def test_insights_shows_the_year_the_pots_and_the_split(client, stored, november):
    html = "".join(client.get(f"/insights/{page}").text for page in ("income", "balance", "trends"))

    assert "Saved, 12 months" not in html and "In and out" not in html
    assert "Bills a month" not in html  # nor the plan's tiles
    assert "September 2026: £7,475" in html  # the balance chart's tip for that month
    # Every pot, linked, with a verdict; Car is overdrawn by its spend.
    for pot in stored.pots:
        assert f'href="/pots/{pot.id}?from=trends"' in html
    assert "overdrawn" in html
    # Income 5000: Mortgage's 900 is housing, Bills' 100 says nothing so is
    # other, the pots' 500 savings, and spends the other transfer's 1100 plus
    # the 2400 left over. The bar draws its four in their order with other
    # folded into the grey; the list under it names every part, largest first.
    assert (
        'aria-label="Spends &amp; left over £3,500 (70%), Savings &amp; overpayments £500 (10%), '
        'Housing £900 (18%), Everything else £100 (2%)"'
    ) in html
    rows = html[html.index('<table class="parts">') :]
    rows = rows[: rows.index("</table>")]
    assert "Spends &amp; left over &rsaquo;</a></td>" in rows and "£3,500" in rows and "70%" in rows
    assert '<span class="swatch c-rest"></span><a class="part" href="/insights/other">' in rows
    order = ["Spends &amp; left over", "Housing", "Savings &amp; overpayments", "Other"]
    assert [rows.index(x) for x in order] == sorted(rows.index(x) for x in order)
    assert "Debt" not in rows  # a part with nothing in it isn't drawn
    assert "Everything else" not in rows
    assert "Other transfers" not in html and "Spare" not in html


def test_insights_shows_each_category_and_the_bar_folds_the_rest(client, stored, november):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    bills = next(line for line in stored.outgoings if line.name == "Bills")
    car = pot_named(stored, "Car")
    edit_line(client, mortgage, category="debt")
    edit_line(client, bills, category="utilities")
    client.post(
        f"/pots/{car.id}/edit",
        data={"name": "Car", "monthly": "50", "counts": "1", "purpose": "debt"},
    )
    html = client.get("/insights/income").text
    # Mortgage and Car are debt, Holidays savings, Bills utilities.
    assert (
        "Debt &amp; credit £950 (19%), Spends &amp; left over £3,500 (70%), "
        "Savings &amp; overpayments £450 (9%), Everything else £100 (2%)"
    ) in html
    assert 'href="/insights/utilities">Utilities &rsaquo;</a>' in html


def test_insights_says_when_the_plan_spends_more_than_comes_in(client, stored, november):
    client.post("/monthly/add", data={"kind": "outgoing", "name": "Yacht", "amount": "9000"})
    html = client.get("/insights/income").text
    assert "more than comes in" in html
    assert 'class="split"' not in html


def test_insights_with_nothing_in_the_document(client, november):
    store.save(Document())
    assert "No pots yet." in client.get("/insights/trends").text
    assert "No income recorded." in client.get("/insights/income").text


# --- the monthly picture ------------------------------------------------------


def edit_line(client, line, **changes):
    """Save a line's edit form as the page would send it, with `changes` on top."""
    side = "income" if line.id in [x.id for x in reload().income] else "outgoing"
    data = {
        "name": line.name,
        "amount": format_pounds(line.amount_pence),
        "side": side,
        "was": side,
        "active": "1" if line.active else "",
    }
    data.update(changes)
    return client.post(f"/monthly/{line.id}/edit", data={k: v for k, v in data.items() if v})


def test_the_monthly_page_lists_lines_as_links(client, stored):
    html = client.get("/monthly/in").text + client.get("/monthly/out").text
    for line in [*stored.income, *stored.outgoings]:
        assert f'href="/monthly/{line.id}"' in html
    assert 'name="amount_' not in html  # read only: no inline boxes
    assert 'name="debt_' not in html
    assert "inactive" in html  # "Old thing"


def test_a_line_opens_in_edit_mode(client, stored):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    html = client.get(f"/monthly/{mortgage.id}").text
    assert f'action="/monthly/{mortgage.id}/edit"' in html
    assert 'value="Mortgage"' in html and 'value="900.00"' in html
    assert '<option value="outgoing" selected>' in html
    assert f'action="/monthly/{mortgage.id}/delete"' in html


def test_an_unknown_line_goes_back_to_the_list(client, stored):
    response = client.get("/monthly/nosuchid", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/monthly"


def test_editing_a_line_saves_every_field(client, stored):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    edit_line(client, mortgage, name="Home loan", amount="950", category="debt", active="")
    line = next(x for x in reload().outgoings if x.id == mortgage.id)
    assert (line.name, line.amount_pence, line.group, line.debt, line.active) == (
        "Home loan",
        95_000,
        "debt",
        True,
        False,
    )
    assert '<option value="debt" selected>' in client.get(f"/monthly/{line.id}").text


def test_a_line_page_has_no_purpose_select(client, stored):
    """A line's category says what it is for; only pots still pick one."""
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    assert 'name="purpose"' not in client.get(f"/monthly/{mortgage.id}").text
    assert 'name="purpose"' not in client.get("/monthly").text.split("Add a line")[1]


def test_switching_a_lines_side_moves_it(client, stored):
    bills = next(line for line in stored.outgoings if line.name == "Bills")
    salary = next(line for line in stored.income if line.name == "Salary")
    edit_line(client, bills, side="income")
    edit_line(client, salary, side="outgoing")
    document = reload()
    assert document.income[-1].id == bills.id
    assert document.outgoings[-1].id == salary.id
    assert bills.id not in [x.id for x in document.outgoings]
    assert salary.id not in [x.id for x in document.income]


def test_a_debt_moved_to_money_in_loses_its_purpose(client, stored):
    """Only money out has a purpose, even with the select still on debt."""
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    edit_line(client, mortgage, purpose="debt")
    edit_line(client, mortgage, side="income", purpose="debt")
    line = next(x for x in reload().income if x.id == mortgage.id)
    assert (line.category, line.debt) == (None, False)


def test_a_source_switched_off_for_payday_loses_the_switch_in_money_out(client, stored):
    """The switch means nothing on money out, where nothing shows or clears
    it: kept, it would block a rollback and bring the line back off."""
    salary = next(line for line in stored.income if line.name == "Salary")
    client.post("/payday/income", data={f"income_{salary.id}": "1"})
    edit_line(client, salary, side="outgoing")
    moved = next(x for x in reload().outgoings if x.id == salary.id)
    assert moved.skips_payday is None
    edit_line(client, moved, side="income")
    assert next(x for x in reload().income if x.id == salary.id).funds_payday


def test_a_line_moved_to_money_out_starts_as_bills(client, stored):
    """Its page showed the money-in default, so nothing was chosen."""
    salary = next(line for line in stored.income if line.name == "Salary")
    client.post(
        f"/monthly/{salary.id}/edit",
        data={"name": "Salary", "amount": "5000", "side": "outgoing", "was": "income"},
    )
    assert next(x for x in reload().outgoings if x.id == salary.id).purpose == "bills"


def test_a_page_from_before_categories_still_marks_a_debt_or_savings(client, stored):
    """Such a page posts a purpose or the old debt tick box instead of a
    category: debt and savings name one, bills and spends change nothing."""
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    old_page = {"name": "Mortgage", "amount": "900", "side": "outgoing", "was": "outgoing"}

    def saved():
        return next(x for x in reload().outgoings if x.id == mortgage.id)

    client.post(f"/monthly/{mortgage.id}/edit", data={**old_page, "purpose": "bills"})
    assert (saved().group, saved().purpose) == (None, "bills")
    client.post(f"/monthly/{mortgage.id}/edit", data={**old_page, "purpose": "debt"})
    assert (saved().group, saved().debt) == ("debt", True)
    client.post(f"/monthly/{mortgage.id}/edit", data={**old_page, "purpose": "spends"})
    assert saved().group == "debt"
    client.post(f"/monthly/{mortgage.id}/edit", data={**old_page, "purpose": "savings"})
    assert saved().group == "savings"
    client.post(
        "/monthly/add", data={"kind": "outgoing", "name": "Loan", "amount": "1", "debt": "1"}
    )
    assert next(x for x in reload().outgoings if x.name == "Loan").group == "debt"


def test_the_other_breakdown_says_its_pots_match_no_category(client, stored, november):
    assert "whose name matches no category" in client.get("/insights/other").text


def test_a_line_saved_without_a_category_keeps_its_purpose(client, stored):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    edit_line(client, mortgage, category="savings")
    edit_line(client, mortgage, amount="901")
    line = next(x for x in reload().outgoings if x.id == mortgage.id)
    assert (line.purpose, line.group, line.amount_pence) == ("savings", "savings", 90_100)


def test_money_out_is_grouped_under_category_headings(client, stored):
    html = client.get("/monthly/out").text
    # The `doc` fixture's Mortgage is guessed as housing; Bills guesses nothing.
    assert '<tr class="group"><th>Housing</th><th class="num">£900</th></tr>' in html
    assert '<tr class="group"><th>Other</th><th class="num">£100</th></tr>' in html
    assert html.index("Housing") < html.index("Mortgage") < html.index("<th>Other</th>")


def test_choosing_a_lines_category_saves_it_and_regroups_it(client, stored):
    bills = next(line for line in stored.outgoings if line.name == "Bills")
    edit_line(client, bills, category="utilities")
    assert next(x for x in reload().outgoings if x.id == bills.id).group == "utilities"
    assert '<tr class="group"><th>Utilities</th>' in client.get("/monthly/out").text
    page = client.get(f"/monthly/{bills.id}").text
    assert '<option value="utilities" selected>' in page


def test_a_line_page_says_what_an_unchosen_category_looks_like(client, stored):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    page = client.get(f"/monthly/{mortgage.id}").text
    assert '<option value="guess" selected>Auto: Housing</option>' in page


def test_not_chosen_goes_back_to_the_guess(client, stored):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    edit_line(client, mortgage, category="other")
    edit_line(client, mortgage, category="guess")
    line = next(x for x in reload().outgoings if x.id == mortgage.id)
    assert (line.group, line.spent_on) == (None, "housing")


def test_a_page_without_the_category_select_keeps_the_category(client, stored):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    edit_line(client, mortgage, category="savings")
    edit_line(client, mortgage, amount="901")
    assert next(x for x in reload().outgoings if x.id == mortgage.id).group == "savings"


def test_a_line_moved_to_money_in_loses_its_category(client, stored):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    edit_line(client, mortgage, category="housing")
    edit_line(client, mortgage, side="income", category="housing")
    assert next(x for x in reload().income if x.id == mortgage.id).group is None


def test_adding_a_line_with_a_category(client, stored):
    client.post(
        "/monthly/add",
        data={
            "kind": "outgoing",
            "name": "Netflix",
            "amount": "10.99",
            "category": "subscriptions",
        },
    )
    client.post(
        "/monthly/add",
        data={"kind": "income", "name": "Rent in", "amount": "500", "category": "housing"},
    )
    document = reload()
    assert next(x for x in document.outgoings if x.name == "Netflix").group == "subscriptions"
    assert next(x for x in document.income if x.name == "Rent in").group is None


@pytest.mark.parametrize("path", ["add", "edit"])
def test_an_unknown_category_is_refused(client, stored, path):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    if path == "add":
        response = client.post(
            "/monthly/add",
            data={"kind": "outgoing", "name": "X", "amount": "1", "category": "yachts"},
        )
    else:
        response = edit_line(client, mortgage, category="yachts")
    assert response.status_code == 422
    assert "category" in response.text
    assert next(x for x in reload().outgoings if x.id == mortgage.id).group is None


def test_a_save_from_a_stale_page_keeps_another_tabs_move(client, stored):
    """Two people share the passcode. A page opened before the other moved
    the line still says "Money out"; saving it must not move the line back."""
    bills = next(line for line in stored.outgoings if line.name == "Bills")
    edit_line(client, bills, side="income")  # tab B
    # Tab A, opened earlier: rendered as money out, side left alone, amount fixed.
    client.post(
        f"/monthly/{bills.id}/edit",
        data={
            "name": "Bills",
            "amount": "120",
            "side": "outgoing",
            "was": "outgoing",
            "active": "1",
        },
    )
    line = next(x for x in reload().income if x.id == bills.id)
    assert line.amount_pence == 12_000


def test_a_save_without_an_amount_is_refused_not_zeroed(client, stored):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    response = client.post(
        f"/monthly/{mortgage.id}/edit",
        data={"name": "Mortgage", "side": "outgoing", "was": "outgoing", "active": "1"},
    )
    assert response.status_code == 422
    assert reload() == stored


def test_editing_a_line_in_place_keeps_the_order(client, stored):
    bills = next(line for line in stored.outgoings if line.name == "Bills")
    edit_line(client, bills, amount="110")
    document = reload()
    assert [x.id for x in document.outgoings] == [x.id for x in stored.outgoings]
    assert next(x for x in document.outgoings if x.id == bills.id).amount_pence == 11_000


def test_the_money_out_footer_has_no_purpose_split(client, stored):
    """The category headings say it now; the footer is only the total."""
    footer = client.get("/monthly/out").text
    footer = footer[footer.index("<tfoot>") : footer.index("</tfoot>")]
    assert "Bills £" not in footer and "<th>Total</th>" in footer


def test_an_unknown_side_is_refused(client, stored):
    bills = next(line for line in stored.outgoings if line.name == "Bills")
    response = edit_line(client, bills, side="sideways")
    assert response.status_code == 422
    assert response.json() == {"detail": "A line is either money in or money out."}
    assert reload() == stored


def test_editing_a_deleted_line_says_so(client, stored):
    response = client.post(
        "/monthly/nosuchid/edit", data={"name": "X", "amount": "1", "side": "outgoing"}
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "That line no longer exists."}


def test_a_typo_in_a_lines_amount_is_refused(client, stored):
    bills = next(line for line in stored.outgoings if line.name == "Bills")
    response = edit_line(client, bills, amount="ten")
    assert response.status_code == 422
    assert reload() == stored


def test_a_pot_opens_in_edit_mode(client, stored):
    car = pot_named(stored, "Car")
    html = client.get(f"/pots/{car.id}/edit").text
    assert f'action="/pots/{car.id}/edit"' in html
    assert "Edit this pot" not in html  # not behind a details toggle
    assert "<details" not in html


def test_add_an_outgoing_debt_by_category(client):
    client.post(
        "/monthly/add",
        data={"kind": "outgoing", "name": "Loan", "amount": "150", "category": "debt"},
    )
    loan = next(x for x in reload().outgoings if x.name == "Loan")
    assert (loan.group, loan.purpose, loan.debt) == ("debt", "debt", True)


def test_money_in_is_added_without_a_purpose(client):
    client.post(
        "/monthly/add",
        data={"kind": "income", "name": "Bonus", "amount": "150", "purpose": "spends"},
    )
    bonus = next(x for x in reload().income if x.name == "Bonus")
    assert (bonus.category, bonus.debt) == (None, False)


def test_a_line_purpose_is_ignored(client, stored):
    """A form from before categories may still send one; it isn't an error."""
    response = client.post(
        "/monthly/add",
        data={"kind": "outgoing", "name": "X", "amount": "1", "purpose": "lottery"},
    )
    assert response.status_code == 200
    added = next(x for x in reload().outgoings if x.name == "X")
    assert (added.group, added.purpose) == (None, "bills")


def test_add_and_edit_a_pots_purpose(client, stored):
    client.post("/pots/add", data={"name": "Car loan", "monthly": "80", "purpose": "debt"})
    pot = pot_named(reload(), "Car loan")
    assert (pot.debt, pot.bills) == (True, False)
    assert "&middot; debt" in client.get(f"/pots/{pot.id}").text
    assert '<option value="debt" selected>' in client.get(f"/pots/{pot.id}/edit").text

    edit = {"name": "Car loan", "monthly": "80", "counts": "1"}
    client.post(f"/pots/{pot.id}/edit", data={**edit, "purpose": "bills"})
    pot = pot_named(reload(), "Car loan")
    assert (pot.debt, pot.bills, pot.purpose) == (False, True, "bills")
    assert "bills" in client.get("/pots").text

    # Left out, as from a page loaded before the field existed: kept.
    client.post(f"/pots/{pot.id}/edit", data=edit)
    assert pot_named(reload(), "Car loan").purpose == "bills"
    client.post(f"/pots/{pot.id}/edit", data={**edit, "purpose": "spends"})
    pot = pot_named(reload(), "Car loan")
    assert (pot.purpose, pot.debt, pot.bills) == ("spends", False, False)
    assert "spends" in client.get("/pots").text
    client.post(f"/pots/{pot.id}/edit", data={**edit, "purpose": "savings"})
    assert pot_named(reload(), "Car loan").purpose == "savings"


def test_an_unknown_pot_purpose_is_refused(client, stored):
    car = pot_named(stored, "Car")
    response = client.post(
        f"/pots/{car.id}/edit", data={"name": "Car", "monthly": "50", "purpose": "lottery"}
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "Pick bills, savings, spends or debt."}
    assert reload() == stored


def test_a_bills_pot_counts_where_its_name_says(client, stored, november):
    """A pot put by for a known bill is money already spent on it."""
    car = pot_named(stored, "Car")
    client.post(
        f"/pots/{car.id}/edit",
        data={"name": "Car", "monthly": "50", "counts": "1", "purpose": "bills"},
    )
    html = client.get("/insights/income").text
    assert 'href="/insights/transport">Transport &rsaquo;</a>' in html
    transport = client.get("/insights/transport").text
    assert f'href="/pots/{car.id}?from=insights"' in transport
    assert "Transport, £50 a month" in transport
    assert f'href="/pots/{car.id}' not in client.get("/insights/savings").text


def test_the_pot_tracking_transfer_cannot_be_overwritten(client, stored):
    """The whole point: one source for the pot contributions, not two."""
    tracking = next(t for t in stored.transfers if t.tracks_pots)
    client.post("/payday/transfers", data={f"transfer_{tracking.id}": "999"})

    document = reload()
    updated = next(t for t in document.transfers if t.id == tracking.id)
    assert updated.amount_pence is None
    assert calc.transfer_amount(document, tracking.id) == 50_000


def test_add_and_delete_lines(client):
    client.post("/monthly/add", data={"kind": "outgoing", "name": "Water", "amount": "28.36"})
    line = next(line for line in reload().outgoings if line.name == "Water")
    assert line.amount_pence == 2_836

    client.post(f"/monthly/{line.id}/delete")
    assert "Water" not in [line.name for line in reload().outgoings]


def test_add_an_income_line(client):
    client.post("/monthly/add", data={"kind": "income", "name": "Bonus", "amount": "500"})
    line = next(line for line in reload().income if line.name == "Bonus")
    assert line.amount_pence == 50_000


def test_add_a_remainder_transfer(client):
    client.post("/payday/transfers/add", data={"label": "Spare", "amount": "", "note": "left"})
    transfer = next(t for t in reload().transfers if t.label == "Spare")
    assert transfer.amount_pence is None


# --- renewals -----------------------------------------------------------------


def test_add_edit_archive_and_delete_a_renewal(client):
    client.post(
        "/renewals/add",
        data={"kind": "Boiler", "company": "A Gas Co", "expires_on": "2027-01-15"},
    )
    renewal = next(r for r in reload().renewals if r.kind == "Boiler")
    assert renewal.expires_on == date(2027, 1, 15)

    client.post(
        f"/renewals/{renewal.id}",
        data={
            "kind": "Boiler service",
            "company": "A Gas Co",
            "expires_on": "2027-02-01",
            "notice_days": "90",
        },
    )
    updated = next(r for r in reload().renewals if r.id == renewal.id)
    assert (updated.kind, updated.notice_days) == ("Boiler service", 90)

    client.post(f"/renewals/{renewal.id}", data={"kind": "Boiler", "rolling": "1", "archive": "1"})
    client.post(f"/renewals/{renewal.id}/delete")
    assert renewal.id not in [r.id for r in reload().renewals]


def test_a_renewal_opens_in_edit_mode(client, stored):
    mot = next(r for r in stored.renewals if r.kind == "Car MOT")
    html = client.get(f"/renewals/{mot.id}").text
    assert f'action="/renewals/{mot.id}"' in html
    assert 'value="Car MOT"' in html
    assert f'value="{mot.expires_on.isoformat()}"' in html
    assert 'name="archive"' in html
    assert 'href="/renewals"' in html  # the way back


def test_saving_from_a_renewal_page_returns_to_the_list(client, stored):
    mot = next(r for r in stored.renewals if r.kind == "Car MOT")
    response = client.post(
        f"/renewals/{mot.id}",
        data={"kind": "Car MOT", "expires_on": "2027-11-06"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/renewals"


def test_an_unknown_renewal_goes_back_to_the_list(client, stored):
    response = client.get("/renewals/nosuchid", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/renewals"


def test_editing_a_deleted_renewal_says_so(client, stored):
    """A renewal's page can be open while another tab deletes it: the save
    must not look as if it worked."""
    response = client.post(
        "/renewals/nosuchid", data={"kind": "Boiler", "expires_on": "2027-01-01"}
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "That renewal no longer exists."}
    assert reload() == stored


def test_deleting_a_deleted_renewal_says_so(client, stored):
    """As for a save: a page left open after another tab deleted the renewal
    must not look as if its delete worked."""
    response = client.post("/renewals/nosuchid/delete")
    assert response.status_code == 404
    assert response.json() == {"detail": "That renewal no longer exists."}
    assert reload() == stored


def test_a_stored_unnamed_renewal_can_still_be_opened(client, stored):
    """A renewal saved with no name before names were required still gets a
    link with text, a title and, once archived, a delete button that say what it is."""
    unnamed = stored.renewals[0]
    unnamed.kind = ""
    store.save(stored)
    html = client.get("/renewals").text
    match = re.search(rf'<a href="/renewals/{unnamed.id}"[^>]*>(.*?)</a>', html, re.S)
    assert match and match.group(1).strip() == "Unnamed renewal"
    unnamed.archived = True
    store.save(stored, store.load()[1])
    page = client.get(f"/renewals/{unnamed.id}").text
    assert "<title>Unnamed renewal &middot; finances</title>" in page
    assert "Yes, delete Unnamed renewal" in page


def test_a_blank_renewal_name_is_refused_on_add(client, stored):
    response = client.post("/renewals/add", data={"kind": "   "})
    assert response.status_code == 422
    assert response.json() == {"detail": "A renewal needs a name."}
    assert reload() == stored


# The renewal page, as someone uses it: open a renewal from its name, edit or
# delete it there.


def _renewal(document: Document, kind: str):
    return next(r for r in document.renewals if r.kind == kind)


def test_every_renewal_name_is_the_link_to_its_own_page(client, stored):
    """The name itself is the link (rolling and dated alike), not a separate
    button, and the list has no edit-everything toggle: only the add form."""
    html = client.get("/renewals").text
    for renewal in stored.renewals:
        assert f'<a href="/renewals/{renewal.id}"' in html
        anchor = html.index(f'<a href="/renewals/{renewal.id}"')
        assert renewal.kind in html[anchor : html.index("</a>", anchor)]
        assert f'action="/renewals/{renewal.id}' not in html
    assert "<summary>Edit</summary>" not in html
    assert 'action="/renewals/add"' not in html


def test_the_renewal_page_shows_every_stored_field(client, stored):
    mortgage = _renewal(stored, "Mortgage")
    client.post(
        f"/renewals/{mortgage.id}",
        data={
            "kind": "Mortgage",
            "company": "A Bank",
            "expires_on": "2027-05-31",
            "notice_days": "120",
            "comment": "fixed rate ends",
        },
    )
    html = client.get(f"/renewals/{mortgage.id}").text
    assert 'value="A Bank"' in html
    assert 'value="2027-05-31"' in html
    assert 'value="120"' in html
    assert 'value="fixed rate ends"' in html
    rolling = re.search(r'<input[^>]*name="rolling"[^>]*>', html)
    assert rolling and "checked" not in rolling.group(0)


def test_a_rolling_renewal_opens_ticked_rolling(client, stored):
    sim = _renewal(stored, "SIM")
    html = client.get(f"/renewals/{sim.id}").text
    assert 'name="rolling" value="1"' in html
    assert re.search(r'name="rolling"[^>]*\bchecked\b', html)


def test_a_zero_day_notice_survives_opening_and_saving_unchanged(client, stored):
    """0 days' notice is a real choice (warn only on the day), not "default"."""
    mot = _renewal(stored, "Car MOT")
    client.post(
        f"/renewals/{mot.id}",
        data={"kind": "Car MOT", "expires_on": "2026-11-06", "notice_days": "0"},
    )
    assert _renewal(reload(), "Car MOT").notice_days == 0
    html = client.get(f"/renewals/{mot.id}").text
    assert re.search(r'name="notice_days"[^>]*value="0"', html), "the page hides the 0"


def test_clearing_fields_on_the_renewal_page_clears_them(client, stored):
    mortgage = _renewal(stored, "Mortgage")
    client.post(
        f"/renewals/{mortgage.id}",
        data={
            "kind": "Mortgage",
            "company": "",
            "expires_on": "2027-05-31",
            "notice_days": "",
            "comment": "",
        },
    )
    updated = next(r for r in reload().renewals if r.id == mortgage.id)
    assert (updated.company, updated.expires_on, updated.notice_days, updated.comment) == (
        "",
        date(2027, 5, 31),
        None,
        "",
    )


def test_saving_one_renewal_leaves_the_others_alone(client, stored):
    mot = _renewal(stored, "Car MOT")
    client.post(f"/renewals/{mot.id}", data={"kind": "MOT", "expires_on": "2026-12-01"})
    after = reload()
    assert [r for r in after.renewals if r.id != mot.id] == [
        r for r in stored.renewals if r.id != mot.id
    ]
    assert _renewal(after, "MOT").expires_on == date(2026, 12, 1)


def test_deleting_from_the_renewal_page_removes_only_that_one(client, stored):
    mot = _renewal(stored, "Car MOT")
    client.post(f"/renewals/{mot.id}", data={"kind": "Car MOT", "rolling": "1", "archive": "1"})
    response = client.post(f"/renewals/{mot.id}/delete", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/renewals"
    after = reload()
    assert [r.id for r in after.renewals] == [r.id for r in stored.renewals if r.id != mot.id]
    # Its page has gone too: back to the list.
    gone = client.get(f"/renewals/{mot.id}", follow_redirects=False)
    assert gone.status_code == 303 and gone.headers["location"] == "/renewals"


def test_the_delete_on_the_renewal_page_sits_behind_a_toggle(client, stored):
    mot = _renewal(stored, "Car MOT")
    client.post(f"/renewals/{mot.id}", data={"kind": "Car MOT", "rolling": "1", "archive": "1"})
    html = client.get(f"/renewals/{mot.id}").text
    details = html[html.index("<details") : html.index("</details>")]
    assert f'action="/renewals/{mot.id}/delete"' in details


def test_a_renewal_name_with_markup_is_escaped_in_the_list_and_on_its_page(client, stored):
    mot = _renewal(stored, "Car MOT")
    name = 'Café "<b>x</b>" & <script>alert(1)</script>'
    client.post(
        f"/renewals/{mot.id}",
        data={"kind": name, "comment": "naïve 💡", "expires_on": "2027-01-01"},
    )
    assert _renewal(reload(), name).comment == "naïve 💡"
    for path in ("/renewals", f"/renewals/{mot.id}"):
        html = client.get(path).text
        assert "<script>alert(1)</script>" not in html, path
        assert "<b>x</b>" not in html, path
        assert "Café" in html and "naïve 💡" in html, path


def test_the_renewal_page_shows_the_release_beside_the_name(client, stored, monkeypatch):
    monkeypatch.setenv("IMAGE_TAG", "v1.2.3")
    mot = _renewal(stored, "Car MOT")
    assert '<span class="version">v1.2.3</span>' in client.get(f"/renewals/{mot.id}").text


def test_the_renewal_page_is_titled_with_its_name(client, stored):
    mot = _renewal(stored, "Car MOT")
    assert "<title>Car MOT &middot; finances</title>" in client.get(f"/renewals/{mot.id}").text


def test_a_blank_name_never_leaves_a_renewal_that_cannot_be_opened(client, stored):
    """The name is now the only way into a renewal. A whitespace name saved
    as "" renders an empty, zero-size link, and the renewal can't be opened,
    edited or deleted again. (A line's edit keeps its stored name on a blank.)"""
    mot = _renewal(stored, "Car MOT")
    client.post(f"/renewals/{mot.id}", data={"kind": "   ", "expires_on": "2026-11-06"})
    html = client.get("/renewals").text
    match = re.search(rf'<a href="/renewals/{mot.id}"[^>]*>(.*?)</a>', html, re.S)
    assert match, "the renewal's link is gone"
    assert match.group(1).strip(), "the renewal's link has no text to click"


def test_adding_a_blank_named_renewal_leaves_nothing_unopenable(client, stored):
    """The add form's `required` lets "   " through, and with no edit-all
    section an unnamed renewal could never be opened or deleted."""
    client.post("/renewals/add", data={"kind": "   "})
    html = client.get("/renewals").text
    for renewal in reload().renewals:
        match = re.search(rf'<a href="/renewals/{renewal.id}"[^>]*>(.*?)</a>', html, re.S)
        assert match and match.group(1).strip(), renewal.id


def test_marking_a_renewal_rolling_clears_its_date(client, stored):
    """A rolling contract has no expiry, so it can never be due."""
    mot = next(r for r in stored.renewals if r.kind == "Car MOT")
    client.post(
        f"/renewals/{mot.id}",
        data={"kind": "Car MOT", "expires_on": "2026-11-06", "rolling": "1"},
    )
    updated = next(r for r in reload().renewals if r.id == mot.id)
    assert updated.rolling is True
    assert updated.expires_on is None


def test_a_due_renewal_shows_on_the_today_page(client):
    assert "Car MOT" in client.get("/today").text


# --- debt --------------------------------------------------------------------


def test_debt_page_empty(client):
    html = client.get("/debt").text
    assert "No debt payments yet." in html
    assert "No debt pots yet." in html


def test_debt_page_with_items(client, stored):
    loan = Pot(name="Car loan", monthly_pence=5_000)
    loan.set_purpose("debt")
    stored.pots.append(loan)
    klarna = Line(name="Klarna", amount_pence=1_500)
    klarna.set_group("debt")
    stored.outgoings.append(klarna)
    from finances import store as _store

    _store.save(stored)

    html = client.get("/debt").text
    pot = next(p for p in stored.pots if p.name == "Car loan")
    assert f'href="/pots/{pot.id}?from=debt"' in html
    assert f'href="/monthly/{klarna.id}?from=debt"' in html
    assert ">£15<" in html  # Klarna's monthly row


def test_debt_tile_shows_monthly_total(client, stored, monkeypatch):
    loan = Pot(name="Car loan", monthly_pence=10_000)
    loan.set_purpose("debt")
    stored.pots.append(loan)
    klarna = Line(name="Klarna", amount_pence=2_000)
    klarna.set_group("debt")
    stored.outgoings.append(klarna)
    from finances import store as _store

    _store.save(stored)

    stored.transfers = [Transfer(label="Pots", amount_pence=None, tracks_pots=True)]
    _store.save(stored)

    tile = _tile(_home(client, monkeypatch, date(2026, 9, 20)), "Debt")
    assert "£120" in tile
    assert "a month" in tile
    assert 'href="/debt"' in tile


def test_debt_tile_shows_nothing_tracked_when_empty(client, monkeypatch):
    tile = _tile(_home(client, monkeypatch, date(2026, 9, 20)), "Debt")
    assert "nothing tracked yet" in tile


# --- wealth -------------------------------------------------------------------


def test_recording_a_valuation_appends_rather_than_replaces(client, stored):
    """The trend is the point; the spreadsheet threw every previous reading away."""
    pension = stored.wealth_accounts[0]
    history = stored.snapshots_for(pension.id)
    before = len(history)

    client.post(
        f"/wealth/{pension.id}/snapshot",
        data={"as_of": "2026-09-20", "current": "25000"},
    )

    document = reload()
    assert len(document.snapshots_for(pension.id)) == before + 1
    latest = _latest(document, pension.id)
    assert latest.as_of == date(2026, 9, 20)
    assert latest.current_pence == 2_500_000
    # Worked out from the account's history when shown, and never stored.
    expected = calc.annualised_growth(history, 2_500_000, date(2026, 9, 20))
    assert latest.year_growth is None
    assert calc.year_growth(document.snapshots_for(pension.id), latest) == expected


@pytest.mark.parametrize(
    ("current", "pence"),
    [
        # A digit too many, the day after the last reading: annualising a 10x
        # day overflowed a float.
        ("10000", 1_000_000),
    ],
)
def test_a_valuation_whose_growth_means_nothing_still_saves(client, current, pence):
    """It used to be a 500, so the reading couldn't be recorded at all."""

    def one_reading(document: Document) -> Document:
        account = WealthAccount(company="Fresh")
        document.wealth_accounts.append(account)
        document.wealth_snapshots.append(
            WealthSnapshot(account_id=account.id, as_of=date(2026, 9, 19), current_pence=100_000)
        )
        return document

    account = store.update(one_reading).wealth_accounts[-1]

    response = client.post(
        f"/wealth/{account.id}/snapshot", data={"as_of": "2026-09-20", "current": current}
    )

    assert response.status_code == 200
    latest = _latest(reload(), account.id)
    assert latest.current_pence == pence
    assert calc.year_growth(reload().snapshots_for(account.id), latest) is None


def test_a_mistyped_valuation_can_be_deleted(client, stored):
    pension = stored.wealth_accounts[0]
    mistyped = stored.latest_snapshot(pension.id)

    client.post(f"/wealth/{pension.id}/snapshot/{mistyped.id}/delete")

    document = reload()
    assert mistyped.id not in [s.id for s in document.snapshots_for(pension.id)]


def test_deleting_a_valuation_under_the_wrong_account_is_a_noop(client, stored):
    """A stale form from a since-deleted account must not delete a reading
    that has since been reassigned to a different one."""
    pension, army = stored.wealth_accounts[0], stored.wealth_accounts[1]
    snapshot = stored.latest_snapshot(pension.id)

    client.post(f"/wealth/{army.id}/snapshot/{snapshot.id}/delete")

    document = reload()
    assert snapshot.id in [s.id for s in document.snapshots_for(pension.id)]


def test_a_fresh_valuation_clears_the_stale_warning(client, monkeypatch, today):
    monkeypatch.setattr("finances.api.routes._today", lambda: today)
    assert "out of date" in client.get("/today").text
    for account in reload().wealth_accounts:
        client.post(
            f"/wealth/{account.id}/snapshot",
            data={"as_of": "2026-09-20", "current": "1000", "projection": "0"},
        )
    assert "out of date" not in client.get("/today").text


def test_a_drop_in_value_is_shown_in_the_bad_colour(client, stored):
    pension = stored.wealth_accounts[0]
    client.post(f"/wealth/{pension.id}/snapshot", data={"as_of": "2026-09-20", "current": "100"})
    text = client.get(f"/wealth/{pension.id}").text.replace("\u2060", "")
    assert "-£23,579" in text
    assert "var(--bad)" in text


def test_sparkline_handles_a_flat_valuation():
    """Two equal readings must not divide by a zero span."""
    from finances.api.routes import _sparkline
    from finances.model import WealthSnapshot

    flat = [
        WealthSnapshot(account_id="a", as_of=date(2026, 1, 1), current_pence=1_000),
        WealthSnapshot(account_id="a", as_of=date(2026, 4, 1), current_pence=1_000),
    ]
    points = _sparkline(flat)
    assert points is not None
    assert "inf" not in points.line and "nan" not in points.line
    assert "inf" not in points.area and "nan" not in points.area


def test_no_sparkline_with_only_one_valuation(client):
    """A single reading has no trend to draw."""
    assert "<svg" not in client.get("/wealth").text


def test_a_second_valuation_draws_a_sparkline(client, stored):
    pension = stored.wealth_accounts[0]
    client.post(f"/wealth/{pension.id}/snapshot", data={"as_of": "2026-09-20", "current": "25000"})
    text = client.get(f"/wealth/{pension.id}").text
    assert "<polyline points=" in text
    assert "<polygon points=" in text
    # A rise from £23,679 to £25,000: shown as the change over the whole
    # tracked history, not just the latest step.
    assert "+£1,321" in text
    assert "since 29 Apr 26" in text


def test_add_and_delete_an_account_removes_its_snapshots(client):
    client.post("/wealth/accounts/add", data={"company": "A Fund"})
    account = next(a for a in reload().wealth_accounts if a.company == "A Fund")
    client.post(f"/wealth/{account.id}/snapshot", data={"as_of": "2026-09-01", "current": "500"})
    assert reload().snapshots_for(account.id)

    client.post(f"/wealth/accounts/{account.id}", data={"company": "A Fund", "archive": "1"})
    client.post(f"/wealth/accounts/{account.id}/delete")
    document = reload()
    assert account.id not in [a.id for a in document.wealth_accounts]
    # An orphaned snapshot would be invisible and counted by nothing.
    assert document.snapshots_for(account.id) == []


def test_editing_an_unknown_account_is_a_noop(client, stored):
    before = len(stored.wealth_accounts)
    response = client.post("/wealth/accounts/does-not-exist", data={"company": "Ghost"})
    assert response.status_code == 200
    assert len(reload().wealth_accounts) == before


def test_army_and_state_cannot_be_edited(client, stored):
    """There is exactly one of each; nothing about them is ever renamed."""
    army = next(a for a in stored.wealth_accounts if a.company == "Army")
    client.post(f"/wealth/accounts/{army.id}", data={"company": "Renamed"})
    assert _account(reload(), army.id).company == "Army"


def test_army_and_state_cannot_be_deleted(client, stored):
    army = next(a for a in stored.wealth_accounts if a.company == "Army")
    client.post(f"/wealth/accounts/{army.id}/delete")
    assert army.id in [a.id for a in reload().wealth_accounts]


def test_army_and_state_still_take_new_valuations(client, stored):
    """Editing the account is blocked; recording what it pays is not — that's
    how its yearly projection gets updated over time."""
    army = next(a for a in stored.wealth_accounts if a.company == "Army")
    client.post(f"/wealth/{army.id}/snapshot", data={"as_of": "2026-09-20", "projection": "9000"})
    latest = _latest(reload(), army.id)
    assert latest.yearly_projection_pence == 900_000


def test_army_and_state_have_no_edit_account_section_on_the_page(client, stored):
    army = next(a for a in stored.wealth_accounts if a.company == "Army")
    assert "Edit account" not in client.get(f"/wealth/{army.id}").text


def test_editing_an_account_updates_its_fields(client, stored):
    pension = stored.wealth_accounts[0]
    client.post(
        f"/wealth/accounts/{pension.id}",
        data={
            "company": "Fidelity Renamed",
            "notes": "moved provider",
            "still_contributing": "1",
            "target_retirement_year": "2051",
        },
    )
    updated = next(a for a in reload().wealth_accounts if a.id == pension.id)
    assert updated.company == "Fidelity Renamed"
    assert updated.notes == "moved provider"
    assert updated.still_contributing is True
    assert updated.target_retirement_year == 2051


def test_editing_an_account_sets_an_assumed_growth_rate(client, stored):
    pension = stored.wealth_accounts[0]
    client.post(
        f"/wealth/accounts/{pension.id}",
        data={"company": pension.company, "assumed_growth_rate": "4.5"},
    )
    assert _account(reload(), pension.id).assumed_growth_rate == pytest.approx(0.045)

    # Blank clears it back to the observed rate.
    client.post(f"/wealth/accounts/{pension.id}", data={"company": pension.company})
    assert _account(reload(), pension.id).assumed_growth_rate is None


def test_unticking_still_contributing_clears_it(client, stored):
    pension = stored.wealth_accounts[0]
    client.post(
        f"/wealth/accounts/{pension.id}",
        data={"company": pension.company, "still_contributing": "1"},
    )
    assert _account(reload(), pension.id).still_contributing is True

    # No `still_contributing` key at all: an unticked checkbox submits nothing.
    client.post(f"/wealth/accounts/{pension.id}", data={"company": pension.company})
    assert _account(reload(), pension.id).still_contributing is False


def test_still_contributing_accounts_are_listed_first(client, stored):
    """Newly marked as contributing, an account jumps ahead of the household's
    fixed, never-contributing ones."""
    dormant = next(a for a in stored.wealth_accounts if a.company == "Army")
    client.post(
        "/wealth/accounts/add", data={"company": "A New Pension", "still_contributing": "1"}
    )
    text = client.get("/wealth").text
    assert text.index("A New Pension") < text.index(dormant.company)


def test_a_target_retirement_year_estimates_a_value_once_growth_is_known(client):
    """The stand-in for a figure a defined-contribution pension never states outright."""
    client.post("/wealth/accounts/add", data={"company": "A Fund"})
    account = next(a for a in reload().wealth_accounts if a.company == "A Fund")
    client.post(
        f"/wealth/accounts/{account.id}",
        data={"company": account.company, "target_retirement_year": "2050"},
    )

    row = "<td>Projected pot</td>"
    client.post(f"/wealth/{account.id}/snapshot", data={"as_of": "2026-01-01", "current": "1000"})
    # A first valuation has no previous figure to grow from, so no rate to compound.
    assert row not in client.get(f"/wealth/{account.id}").text

    client.post(f"/wealth/{account.id}/snapshot", data={"as_of": "2026-09-20", "current": "1100"})
    assert row in client.get(f"/wealth/{account.id}").text


def test_the_wealth_page_headline_never_counts_an_estimated_pot_value(client, stored):
    """The "Yearly projection" headline stays income figures once an account has a pot estimate."""
    headline = '<div class="label">Yearly projection</div><div class="value">£20,000</div>'
    assert headline in client.get("/wealth").text

    client.post("/wealth/accounts/add", data={"company": "A Fund"})
    account = next(a for a in reload().wealth_accounts if a.company == "A Fund")
    client.post(
        f"/wealth/accounts/{account.id}",
        data={"company": account.company, "target_retirement_year": "2060"},
    )
    client.post(f"/wealth/{account.id}/snapshot", data={"as_of": "2026-01-01", "current": "1000"})
    client.post(f"/wealth/{account.id}/snapshot", data={"as_of": "2026-09-20", "current": "1100"})

    text = client.get("/wealth").text
    assert (
        "<td>Projected pot</td>" in client.get(f"/wealth/{account.id}").text
    )  # the account's own page shows it...
    assert headline in text  # ...but the "Yearly projection" headline is unmoved


def test_the_retirement_estimate_headline_counts_estimated_accounts(client, stored):
    """The lump-sum counterpart to the "Yearly projection" headline, kept
    as its own separate total for the same reason the two rows are never
    merged."""
    zero = '<div class="label">Projected pot</div>\n    <div class="value">£0</div>'
    assert zero in client.get("/wealth").text

    client.post("/wealth/accounts/add", data={"company": "A Fund"})
    account = next(a for a in reload().wealth_accounts if a.company == "A Fund")
    client.post(
        f"/wealth/accounts/{account.id}",
        data={"company": account.company, "target_retirement_year": "2060"},
    )
    client.post(f"/wealth/{account.id}/snapshot", data={"as_of": "2026-01-01", "current": "1000"})
    client.post(f"/wealth/{account.id}/snapshot", data={"as_of": "2026-09-20", "current": "1100"})

    assert zero not in client.get("/wealth").text


def test_a_first_valuation_has_no_previous_figure_to_grow_from(client):
    client.post("/wealth/accounts/add", data={"company": "A Fund"})
    account = next(a for a in reload().wealth_accounts if a.company == "A Fund")

    response = client.post(
        f"/wealth/{account.id}/snapshot", data={"as_of": "2026-09-20", "current": "100"}
    )
    assert response.status_code == 200
    assert (
        calc.year_growth(reload().snapshots_for(account.id), _latest(reload(), account.id)) is None
    )


# --- general ------------------------------------------------------------------


def test_a_conflicting_write_is_reported_as_409(client, stored, monkeypatch):
    """The one retry in `store.update` already failed twice; the caller must know."""
    from finances import store

    def always_conflicts(_change):
        raise store.ConflictError("the document changed while this change was being written")

    monkeypatch.setattr(store, "update", always_conflicts)
    response = client.post(
        "/monthly/add", data={"kind": "outgoing", "name": "Water", "amount": "1"}
    )
    assert response.status_code == 409
    assert "changed" in response.json()["detail"]


def test_a_blank_date_is_refused_rather_than_500ing(client, stored):
    """`<input type="date">` submits an empty string when left blank. It used
    to be read as today, which is a guess."""
    car = pot_named(stored, "Car")
    response = client.post(
        f"/pots/{car.id}/entry", data={"amount": "10", "kind": "deposit", "on": ""}
    )
    assert response.status_code == 422
    assert reload() == stored


def test_every_write_redirects(client, stored):
    """A reload after a write must not offer to submit it again."""
    car = pot_named(stored, "Car")
    response = client.post(
        f"/pots/{car.id}/entry",
        data={"amount": "1", "kind": "deposit", "on": "2026-09-20"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/pots/{car.id}"


# --- icon ---------------------------------------------------------------------


def test_favicon_is_served_rather_than_404ing(client):
    """The one request a browser makes that nothing in the HTML asks for."""
    response = client.get("/favicon.ico")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert response.text.startswith("<svg")


def test_icon_and_favicon_are_the_same_bytes(client):
    assert client.get("/icon.svg").content == client.get("/favicon.ico").content


def test_manifest_names_android_icons(client):
    """Android Chrome installs from a raster icon of at least 192px, and wants a
    separate maskable one for the launcher's own shape."""
    icons = client.get("/manifest.json").json()["icons"]
    assert {(i["sizes"], i["purpose"]) for i in icons} == {
        ("192x192", "any"),
        ("512x512", "any"),
        ("512x512", "maskable"),
    }
    assert all(i["type"] == "image/png" for i in icons)


def test_the_installed_app_opens_on_the_home_page(client):
    """And keeps its identity if the start page ever moves."""
    manifest = client.get("/manifest.json").json()
    assert manifest["start_url"] == "/"
    assert manifest["id"] == "/"


def test_manifest_icons_are_served_outside_the_gate(anonymous):
    """The login page is where a fresh install starts, before any cookie."""
    for icon in anonymous.get("/manifest.json").json()["icons"]:
        response = anonymous.get(icon["src"])
        assert response.status_code == 200, icon["src"]
        assert response.headers["content-type"] == "image/png"
        assert response.content.startswith(b"\x89PNG")


def test_unknown_icon_is_a_404(anonymous):
    assert anonymous.get("/icons/nope.png").status_code == 404


# --- refused input ---------------------------------------------------------------


@pytest.mark.parametrize("amount", ["0", "0.00", "£0"])
def test_a_zero_entry_is_refused_and_nothing_written(client, stored, amount):
    car = pot_named(stored, "Car")
    response = client.post(f"/pots/{car.id}/entry", data={"amount": amount, "kind": "deposit"})
    assert response.status_code == 422
    assert response.json() == {"detail": "An amount of zero records nothing."}
    assert reload() == stored


def test_an_entry_for_a_pot_that_no_longer_exists_says_so(client, stored):
    """Was a silent no-op that redirected back as if it had saved."""
    response = client.post("/pots/nopot000/entry", data={"amount": "10", "on": "2026-09-20"})
    assert response.status_code == 404
    assert response.json() == {"detail": "That pot no longer exists."}
    assert reload() == stored


def test_an_amount_that_isnt_a_number_is_refused_not_a_500(client, stored):
    car = pot_named(stored, "Car")
    response = client.post(f"/pots/{car.id}/entry", data={"amount": "ten", "kind": "deposit"})
    assert response.status_code == 422
    assert reload() == stored


def test_a_negative_payday_amount_is_refused_and_nothing_written(client, stored):
    holidays = pot_named(stored, "Holidays")
    response = client.post(
        "/payday/run", data={"on": "2026-09-25", f"amount_{holidays.id}": "-450"}
    )
    assert response.status_code == 422
    assert reload() == stored


def test_a_write_the_store_refuses_is_a_422_naming_no_amounts(client, stored, monkeypatch):
    """The backstop: a route bug the checks above missed is refused at save."""
    # Broken only once the deposit is in, so the problem is one the change adds.
    monkeypatch.setattr(
        "finances.integrity.check",
        lambda doc: (
            ["pot_entries (id abcd1234): points at no pot"]
            if any(e.amount_pence == 2_500 for e in doc.pot_entries)
            else []
        ),
    )
    car = pot_named(stored, "Car")
    response = client.post(f"/pots/{car.id}/entry", data={"amount": "25", "on": "2026-09-20"})
    assert response.status_code == 422
    assert response.json()["detail"].startswith(
        "Not saved: 1 problem(s): pot_entries (id abcd1234)"
    )
    assert reload() == stored


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/pots/add", {"name": "Boat", "monthly": "ten"}),
        ("/monthly/add", {"kind": "outgoing", "name": "Gym", "amount": "ten"}),
    ],
)
def test_a_typo_in_any_money_box_is_refused_not_a_500(client, stored, path, data):
    response = client.post(path, data=data)
    assert response.status_code == 422
    assert response.json() == {"detail": "That amount isn't a number."}
    assert reload() == stored


def test_a_valuation_for_an_account_that_no_longer_exists_says_so(client, stored):
    response = client.post(
        "/wealth/noacct00/snapshot", data={"as_of": "2026-09-20", "current": "100"}
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "That account no longer exists."}
    assert reload() == stored


# --- the plan's breakdowns ----------------------------------------------------


def test_each_part_of_the_plan_links_to_its_breakdown(client, stored, november):
    html = client.get("/insights/income").text
    for part in ("housing", "savings", "spends", "other"):
        assert f'href="/insights/{part}"' in html


def test_a_breakdown_lists_what_makes_up_the_figure(client, stored, november):
    mortgage = next(line for line in stored.outgoings if line.name == "Mortgage")
    car = pot_named(stored, "Car")
    edit_line(client, mortgage, category="debt")
    client.post(
        f"/pots/{car.id}/edit",
        data={"name": "Car", "monthly": "50", "counts": "1", "purpose": "debt"},
    )
    html = client.get("/insights/debt").text
    assert "Debt &amp; credit, £950 a month" in html
    assert f'href="/monthly/{mortgage.id}?from=insights"' in html
    assert f'href="/pots/{car.id}?from=insights"' in html
    housing = client.get("/insights/housing").text
    assert "Housing, £0 a month" in housing and "Mortgage" not in housing


def test_an_empty_category_breakdown_says_why(client, stored, november):
    assert "Nothing is in Pets" in client.get("/insights/pets").text


def test_an_empty_breakdown_says_why(client, stored, november):
    assert "Nothing is in Debt &amp; credit" in client.get("/insights/debt").text


def test_the_spends_breakdown_includes_the_transfers_and_what_is_left(client, stored, november):
    html = client.get("/insights/spends").text
    assert "Spends &amp; left over, £3,500 a month" in html
    assert "Left over" in html and "£2,400" in html and "£1,100" in html


def test_the_old_transfers_breakdown_goes_back_to_insights(client, stored, november):
    response = client.get("/insights/transfers", follow_redirects=False)
    assert response.headers["location"] == "/insights"


def test_an_unknown_breakdown_goes_back_to_insights(client, stored, november):
    response = client.get("/insights/lottery", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/insights"


# --- the release in the header ------------------------------------------------


def test_a_signed_in_page_shows_the_release_beside_the_name(client, monkeypatch):
    monkeypatch.setenv("IMAGE_TAG", "v1.2.3")
    page = client.get("/")
    assert page.status_code == 200
    assert '<span class="version">v1.2.3</span>' in page.text


def test_the_sign_in_page_never_shows_the_release(anonymous, monkeypatch):
    """Not before the passcode. Not a secret either: /healthz reports it."""
    monkeypatch.setenv("IMAGE_TAG", "v1.2.3")
    page = anonymous.get("/login")
    assert page.status_code == 200
    assert "v1.2.3" not in page.text


@pytest.mark.parametrize("tag", [None, "", "  "])
def test_no_release_is_shown_when_none_is_deployed(client, monkeypatch, tag):
    """A local `make run` has no IMAGE_TAG; it shows nothing rather than a blank tag."""
    if tag is None:
        monkeypatch.delenv("IMAGE_TAG", raising=False)
    else:
        monkeypatch.setenv("IMAGE_TAG", tag)
    page = client.get("/")
    assert page.status_code == 200
    assert 'class="version"' not in page.text


# --- payday transfers, from the request ---------------------------------------
#
# The payday transfers section, from the request rather than the code.
#
# "Have now changed to Plum instead of Chase. Just show Plum instead of
# something like 'Savings to Jay's Chase', and the amount is just numbers, not
# also 'from savings'. Lloyds remainder should then be actual remain amount."
#
# So: any step can be renamed (no names baked in), the savings step shows only
# its figure, and the remainder step shows the money actually left, kept in step
# with everything that feeds it.


def _section(page: str) -> str:
    """The "Payday transfers" form only, so the pots table can't satisfy an assertion."""
    start = page.index('id="transfers"')
    return page[start : page.index("<details", start)]


def _rows(page: str) -> list[str]:
    section = _section(page)
    return re.findall(r"<tr>.*?</tr>", section, flags=re.S)


def _row_for(page: str, transfer_id: str) -> str:
    rows = [r for r in _rows(page) if f'name="label_{transfer_id}"' in r]
    assert len(rows) == 1, f"expected one row for {transfer_id}, got {len(rows)}"
    return rows[0]


def _text(row: str) -> str:
    """What a reader sees in a row: tags stripped, entities decoded, input values kept."""
    values = " ".join(re.findall(r'value="([^"]*)"', row))
    visible = re.sub(r"<[^>]+>", " ", row)
    return htmllib.unescape(f"{values} {visible}").replace("\u2060", "")


def _tracking(doc: Document) -> Transfer:
    return next(t for t in doc.transfers if t.tracks_pots)


def _fixed(doc: Document) -> Transfer:
    return next(t for t in doc.transfers if not t.tracks_pots and t.amount_pence is not None)


def _remainder(doc: Document) -> Transfer:
    return next(t for t in doc.transfers if not t.tracks_pots and t.amount_pence is None)


def _form_as_rendered(page: str) -> dict[str, str]:
    """Every named input of the transfers form with the value the page gave it."""
    return {
        htmllib.unescape(name): htmllib.unescape(value)
        for name, value in re.findall(r'name="([^"]+)"\s+value="([^"]*)"', _section(page))
    }


# --- renaming -----------------------------------------------------------------


def test_the_savings_step_can_become_plum(client, stored):
    """The exact case in the request: a 'Savings to Jay's Chase' step renamed to Plum."""
    tracking = _tracking(stored)
    client.post("/payday/transfers", data={f"label_{tracking.id}": "Savings to Jay's Chase"})
    client.post("/payday/transfers", data={f"label_{tracking.id}": "Plum"})

    after = _tracking(reload())
    assert after.label == "Plum"
    assert after.tracks_pots, "renaming must not stop the step following the pots"

    row = _row_for(client.get("/payday").text, tracking.id)
    assert 'value="Plum"' in row
    assert "Chase" not in _text(row)


def test_renaming_every_step_in_one_save_keeps_order_and_amounts(client, stored):
    before = [(t.id, t.amount_pence, t.tracks_pots, t.note) for t in stored.transfers]
    names = ["Plum", "First Direct", "Lloyds"]
    data = {f"label_{t.id}": n for t, n in zip(stored.transfers, names, strict=True)}
    client.post("/payday/transfers", data=data)

    after = reload().transfers
    assert [t.label for t in after] == names
    assert [(t.id, t.amount_pence, t.tracks_pots, t.note) for t in after] == before


def test_renaming_one_step_leaves_the_others_alone(client, stored):
    fixed = _fixed(stored)
    client.post("/payday/transfers", data={f"label_{fixed.id}": "Plum"})
    after = {t.id: t.label for t in reload().transfers}
    for transfer in stored.transfers:
        expected = "Plum" if transfer.id == fixed.id else transfer.label
        assert after[transfer.id] == expected


def test_a_label_with_quotes_and_markup_round_trips_and_is_escaped(client, stored):
    """'Jay's Chase' has an apostrophe; a label is user text, so it must not break the page."""
    fixed = _fixed(stored)
    nasty = 'Jay\'s "Plum" <b>pot</b> & co'
    client.post("/payday/transfers", data={f"label_{fixed.id}": nasty})
    assert next(t for t in reload().transfers if t.id == fixed.id).label == nasty

    page = client.get("/payday").text
    assert "<b>pot</b>" not in page
    assert _form_as_rendered(page)[f"label_{fixed.id}"] == nasty


def test_a_unicode_label_is_kept(client, stored):
    fixed = _fixed(stored)
    client.post("/payday/transfers", data={f"label_{fixed.id}": "Plum 🐷 Épargne"})
    assert next(t for t in reload().transfers if t.id == fixed.id).label == "Plum 🐷 Épargne"


def test_a_label_left_out_of_the_post_keeps_the_stored_one(client, stored):
    """An older page (or a form with only amounts) must not wipe the names."""
    fixed = _fixed(stored)
    client.post("/payday/transfers", data={f"transfer_{fixed.id}": "900"})
    after = {t.id: t for t in reload().transfers}
    assert [after[t.id].label for t in stored.transfers] == [t.label for t in stored.transfers]
    assert after[fixed.id].amount_pence == 90_000


def test_a_renamed_step_is_renamed_in_the_remove_list_too(client, stored):
    fixed = _fixed(stored)
    client.post("/payday/transfers", data={f"label_{fixed.id}": "Plum"})
    page = client.get("/payday").text
    remove = page[page.index("Remove a transfer") :]
    assert "Plum" in remove
    assert fixed.label not in remove


def test_submitting_the_form_unchanged_changes_nothing(client, stored):
    """Idempotence: the page's own values posted straight back are a no-op."""
    page = client.get("/payday").text
    data = _form_as_rendered(page)
    assert {f"label_{t.id}" for t in stored.transfers} <= data.keys()
    client.post("/payday/transfers", data=data)
    after = reload().transfers
    assert [(t.id, t.label, t.amount_pence, t.tracks_pots) for t in after] == [
        (t.id, t.label, t.amount_pence, t.tracks_pots) for t in stored.transfers
    ]


def test_no_destination_name_is_hard_coded(client, stored):
    """Nothing on the page names a bank the document doesn't."""
    section = _section(client.get("/payday").text)
    for bank in ("Chase", "Plum", "Lloyds", "First Direct"):
        assert bank not in section


# --- the savings step: just the amount --------------------------------------


def test_the_savings_step_shows_only_its_amount(client, stored):
    tracking = _tracking(stored)
    row = _row_for(client.get("/payday").text, tracking.id)
    # Holidays 450 + Car 50; the general Savings pot doesn't count toward payday.
    assert "£500" in row
    assert "savings" not in _text(row).lower().replace(tracking.label.lower(), "")
    assert "from" not in _text(row).lower()
    assert f'name="transfer_{tracking.id}"' not in row


def test_the_savings_step_follows_the_pots(client, stored):
    car = next(p for p in stored.pots if p.name == "Car")
    client.post(f"/pots/{car.id}/edit", data={"name": "Car", "monthly": "75.50", "counts": "1"})
    row = _row_for(client.get("/payday").text, _tracking(stored).id)
    assert "£525.50" in row


def test_the_savings_amount_cannot_be_overridden_by_a_crafted_post(client, stored):
    tracking = _tracking(stored)
    client.post("/payday/transfers", data={f"transfer_{tracking.id}": "1"})
    assert calc.transfer_amount(reload(), tracking.id) == 50_000


# --- the remainder: the actual amount left -----------------------------------


def _remainder_text(client, document: Document) -> str:
    return _text(_row_for(client.get("/payday").text, _remainder(document).id))


def test_the_remainder_shows_the_amount_left(client, stored):
    # Income 4,000 + 1,000 (the inactive 500 excluded), less the transfers
    # 500 (pots) + 1,100. The outgoings are paid from what the transfers move.
    remainder = _remainder(stored)
    text = _remainder_text(client, stored).replace(remainder.note, "")
    assert "£3,400" in text
    assert "remainder" not in text.lower()


def test_the_remainder_drops_when_another_transfer_grows(client, stored):
    client.post("/payday/transfers", data={f"transfer_{_fixed(stored).id}": "1500"})
    assert "£3,000" in _remainder_text(client, stored)


def test_the_remainder_follows_a_pot_change(client, stored):
    holidays = next(p for p in stored.pots if p.name == "Holidays")
    client.post(
        f"/pots/{holidays.id}/edit", data={"name": "Holidays", "monthly": "250", "counts": "1"}
    )
    assert "£3,600" in _remainder_text(client, stored)


def test_the_remainder_follows_income_but_not_outgoings(client, stored):
    client.post("/monthly/add", data={"kind": "outgoing", "name": "Gym", "amount": "40"})
    assert "£3,400" in _remainder_text(client, stored)
    client.post("/monthly/add", data={"kind": "income", "name": "Bonus", "amount": "100.25"})
    assert "£3,500.25" in _remainder_text(client, stored)


def test_a_cleared_fixed_amount_becomes_a_remainder_step(client, stored):
    """Clearing an amount is how a step becomes 'whatever is left' (blank = remainder)."""
    fixed = _fixed(stored)
    client.post("/payday/transfers", data={f"transfer_{fixed.id}": ""})
    assert next(t for t in reload().transfers if t.id == fixed.id).amount_pence is None


def test_an_overspent_plan_shows_a_negative_remainder(client, stored):
    client.post("/payday/transfers", data={f"transfer_{_fixed(stored).id}": "5000.01"})
    assert "-£500.01" in _remainder_text(client, stored)
    row = _row_for(client.get("/payday").text, _remainder(stored).id)
    assert 'class="neg"' in row


def test_a_zero_remainder_shows_zero(client, stored):
    client.post("/payday/transfers", data={f"transfer_{_fixed(stored).id}": "4500"})
    text = _remainder_text(client, stored)
    assert re.search(r"£0(\.00)?\b", text), text


def test_the_remainder_can_be_renamed_lloyds_and_keeps_being_the_remainder(client, stored):
    remainder = _remainder(stored)
    client.post("/payday/transfers", data={f"label_{remainder.id}": "Lloyds"})
    after = next(t for t in reload().transfers if t.id == remainder.id)
    assert after.label == "Lloyds" and after.amount_pence is None
    row = _row_for(client.get("/payday").text, remainder.id)
    assert 'value="Lloyds"' in row
    assert "£3,400" in _text(row)


def test_the_remainder_counts_the_savings_step_only_once(client, doc):
    """Without a pot-tracking step the pots aren't moved, so they aren't subtracted."""
    doc.transfers = [t for t in doc.transfers if not t.tracks_pots]
    store.save(doc)
    assert "£3,900" in _remainder_text(client, doc)


def test_a_plan_with_only_a_remainder_step_shows_all_the_income(client):
    document = Document()
    document.income = [Line(name="Pay", amount_pence=300_000)]
    document.outgoings = [Line(name="Rent", amount_pence=120_000)]
    document.pots = [Pot(name="Rainy day", monthly_pence=10_000)]
    document.transfers = [Transfer(label="Lloyds")]
    store.save(document)
    assert "£3,000" in _remainder_text(client, document)


def test_two_remainder_steps_do_not_each_claim_the_whole_spare(client, stored):
    """Only the last step is what is left; an earlier one keeps the word."""
    client.post("/payday/transfers/add", data={"label": "Second remainder", "amount": ""})
    page = client.get("/payday").text
    shown = [
        _text(_row_for(page, t.id))
        for t in reload().transfers
        if not t.tracks_pots and t.amount_pence is None
    ]
    assert len(shown) == 2
    assert "£3,400" not in shown[0] and "Remainder" in shown[0]
    assert "£3,400" in shown[1] and "Remainder" not in shown[1]


# --- money in: which sources fund the payday transfers ------------------------


def _money_in(page: str) -> str:
    """The "Money in" form only."""
    start = page.index('id="money-in"')
    return page[start : page.index('id="transfers"', start)]


def _income_row(page: str, line_id: str) -> str:
    rows = [
        r
        for r in re.findall(r"<tr>.*?</tr>", _money_in(page), flags=re.S)
        if f'name="funds_{line_id}"' in r
    ]
    assert len(rows) == 1, f"expected one row for {line_id}, got {len(rows)}"
    return rows[0]


def _income(doc: Document, name: str) -> Line:
    return next(line for line in doc.income if line.name == name)


def test_money_in_lists_each_active_source_switched_on(client, stored):
    page = client.get("/payday").text
    section = _money_in(page)
    for line in stored.income:
        if line.active:
            row = _income_row(page, line.id)
            assert line.name in row and "checked" in row
        else:
            assert f"funds_{line.id}" not in section
    # Salary 4,000 + Other 1,000, the inactive 500 left out.
    assert "£5,000" in htmllib.unescape(section)


def test_switching_a_source_off_and_on_again_is_remembered(client, stored):
    salary, other = _income(stored, "Salary"), _income(stored, "Other")
    # Unchecked: the box posts nothing, only its row's marker.
    form = {f"income_{salary.id}": "1", f"income_{other.id}": "1", f"funds_{other.id}": "1"}
    client.post("/payday/income", data=form)
    assert not _income(reload(), "Salary").funds_payday
    assert _income(reload(), "Other").funds_payday

    page = client.get("/payday").text
    assert "checked" not in _income_row(page, salary.id)
    assert "£1,000" in htmllib.unescape(_money_in(page))
    # 1,000 in, less 500 + 1,100 moved: overdrawn, so red.
    assert "-£600" in _remainder_text(client, stored)
    assert 'class="neg"' in _row_for(page, _remainder(stored).id)

    form[f"funds_{salary.id}"] = "1"
    client.post("/payday/income", data=form)
    assert _income(reload(), "Salary").funds_payday
    assert "£3,400" in _remainder_text(client, stored)


def test_a_source_not_on_the_posted_form_keeps_its_switch(client, stored):
    """A line added in another tab, or an inactive one, posts no marker."""
    other = _income(stored, "Other")
    cancelled = _income(stored, "Cancelled")
    client.post("/payday/income", data={f"income_{other.id}": "1"})
    after = reload()
    assert not _income(after, "Other").funds_payday
    assert _income(after, "Salary").funds_payday
    assert _income(after, "Cancelled").funds_payday is cancelled.funds_payday


def test_switching_money_in_off_leaves_the_monthly_spare_alone(client, stored):
    before = calc.summary(reload()).spare
    salary = _income(stored, "Salary")
    client.post("/payday/income", data={f"income_{salary.id}": "1"})
    assert calc.summary(reload()).spare == before


def test_money_in_says_so_when_there_is_none(client):
    store.save(Document(transfers=[Transfer(label="Lloyds")]))
    page = client.get("/payday").text
    assert "No money in" in _money_in(page)


# --- limits on what a transfer can be called ----------------------------------


def test_the_transfer_inputs_carry_their_limits(client, stored):
    fixed = _fixed(stored)
    row = _row_for(client.get("/payday").text, fixed.id)
    label = re.search(rf'<input[^>]*name="label_{fixed.id}"[^>]*>', row)
    note = re.search(rf'<input[^>]*name="note_{fixed.id}"[^>]*>', row)
    assert label and "required" in label.group(0) and 'maxlength="80"' in label.group(0)
    assert note and 'maxlength="200"' in note.group(0)


def test_an_overlong_label_or_note_is_refused(client, stored):
    fixed = _fixed(stored)
    response = client.post("/payday/transfers", data={f"label_{fixed.id}": "x" * 81})
    assert response.status_code == 422
    response = client.post("/payday/transfers", data={f"note_{fixed.id}": "x" * 201})
    assert response.status_code == 422
    after = next(t for t in reload().transfers if t.id == fixed.id)
    assert (after.label, after.note) == (fixed.label, fixed.note)


def test_labels_and_notes_at_the_limit_are_kept(client, stored):
    fixed = _fixed(stored)
    client.post(
        "/payday/transfers", data={f"label_{fixed.id}": "x" * 80, f"note_{fixed.id}": "y" * 200}
    )
    after = next(t for t in reload().transfers if t.id == fixed.id)
    assert (after.label, after.note) == ("x" * 80, "y" * 200)


def test_adding_a_transfer_with_a_blank_name_is_refused(client, stored):
    response = client.post("/payday/transfers/add", data={"label": "   ", "amount": "10"})
    assert response.status_code == 422
    assert len(reload().transfers) == len(stored.transfers)


def test_adding_a_transfer_with_an_overlong_name_or_note_is_refused(client, stored):
    response = client.post("/payday/transfers/add", data={"label": "x" * 81})
    assert response.status_code == 422
    response = client.post("/payday/transfers/add", data={"label": "Plum", "note": "y" * 201})
    assert response.status_code == 422
    assert len(reload().transfers) == len(stored.transfers)
