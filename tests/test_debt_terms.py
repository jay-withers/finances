"""A debt's total and end date: what is left, what is paid or saved, and its linked pot."""

from __future__ import annotations

import html as html_lib
import json
import re
from calendar import monthrange
from datetime import date, timedelta

import pytest
from appkit import integrity as kit
from hypothesis import given
from hypothesis import strategies as st
from test_debt_to_money_in import drop

from finances import calc, store
from finances.model import Document, Line, Pot, PotEntry, Transfer

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


def _save(document: Document) -> None:
    store.save(document, store.load()[1])


def _line(name: str = "Sofa loan", amount: int = 10_000, **kwargs) -> Line:
    line = Line(name=name, amount_pence=amount, **kwargs)
    line.set_group("debt")
    return line


def _pot(name: str = "Clearing pot", monthly: int = 0, **kwargs) -> Pot:
    pot = Pot(name=name, monthly_pence=monthly, **kwargs)
    pot.set_purpose("debt")
    return pot


def _holding(pot: Pot, pence: int) -> PotEntry:
    return PotEntry(pot_id=pot.id, on=date(2026, 9, 1), amount_pence=pence, kind="opening")


def _text(fragment: str) -> str:
    return " ".join(html_lib.unescape(re.sub(r"<[^>]*>", " ", fragment)).split())


def _row(page: str, name: str) -> str:
    """The text of the one table row naming `name` first."""
    rows = [_text(r) for r in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S)]
    found = [r for r in rows if r.startswith(name)]
    assert len(found) == 1, f"{len(found)} rows for {name}: {rows}"
    return found[0]


def _figure(page: str, label: str) -> str:
    match = re.search(
        rf'<div class="label">{re.escape(label)}</div>\s*<div class="value">([^<]*)</div>', page
    )
    assert match is not None, f"no {label} figure"
    return html_lib.unescape(match.group(1).strip())


def _outgoing(line_id: str) -> Line:
    return next(x for x in store.load()[0].outgoings if x.id == line_id)


def _stored_pot(pot_id: str) -> Pot:
    pot = store.load()[0].pot(pot_id)
    assert pot is not None
    return pot


def _post_line(client, line: Line, **extra: str):
    data = {
        "name": line.name,
        "amount": "100",
        "side": "outgoing",
        "was": "outgoing",
        "active": "1",
        "category": "debt",
        **extra,
    }
    return client.post(f"/monthly/{line.id}/edit", data=data)


def _post_pot(client, pot: Pot, **extra: str):
    data = {"name": pot.name, "monthly": "0", "counts": "1", "purpose": "debt", **extra}
    return client.post(f"/pots/{pot.id}/edit", data=data)


# --- 1. saving a total and an end date ------------------------------------------


def test_a_debt_lines_total_and_end_date_are_saved_in_pence(client):
    line = _line()
    _save(Document(outgoings=[line]))
    page = client.get(f"/monthly/{line.id}").text
    assert 'name="owed"' in page and 'name="ends_on"' in page
    assert _post_line(client, line, owed="1234.56", ends_on="2027-03-05").status_code == 200
    saved = _outgoing(line.id)
    assert (saved.owed_pence, saved.ends_on) == (123_456, date(2027, 3, 5))
    assert 'value="1234.56"' in client.get(f"/monthly/{line.id}").text


def test_a_post_without_the_fields_keeps_them_and_an_emptied_field_clears(client):
    line = _line(owed_pence=5_000, ends_on=date(2027, 1, 1))
    _save(Document(outgoings=[line]))
    _post_line(client, line)
    saved = _outgoing(line.id)
    assert (saved.owed_pence, saved.ends_on) == (5_000, date(2027, 1, 1))
    _post_line(client, line, owed="", ends_on="")
    saved = _outgoing(line.id)
    assert (saved.owed_pence, saved.ends_on) == (None, None)


@pytest.mark.parametrize(
    "fields",
    [
        {"owed": "lots"},
        {"owed": "-5"},
        {"owed": "0"},
        {"ends_on": "soon"},
        {"ends_on": "0026-01-01"},
    ],
)
def test_a_bad_total_or_end_date_is_refused(client, fields):
    line, pot = _line(owed_pence=5_000), _pot(owed_pence=5_000)
    _save(Document(outgoings=[line], pots=[pot]))
    assert _post_line(client, line, **fields).status_code == 422
    assert _post_pot(client, pot, **fields).status_code == 422
    assert _outgoing(line.id).owed_pence == _stored_pot(pot.id).owed_pence == 5_000


def test_a_debt_pots_total_and_end_date_are_saved_kept_and_cleared(client):
    pot = _pot()
    _save(Document(pots=[pot]))
    page = client.get(f"/pots/{pot.id}/edit").text
    assert 'name="owed"' in page and 'name="ends_on"' in page
    _post_pot(client, pot, owed="900", ends_on="2027-03-05")
    _post_pot(client, pot)
    saved = _stored_pot(pot.id)
    assert (saved.owed_pence, saved.ends_on) == (90_000, date(2027, 3, 5))
    _post_pot(client, pot, owed="", ends_on="")
    saved = _stored_pot(pot.id)
    assert (saved.owed_pence, saved.ends_on) == (None, None)


def test_a_bills_pot_counted_as_debt_by_its_name_has_the_fields(client):
    pot = Pot(name="Car loan")
    pot.set_purpose("bills")
    _save(Document(pots=[pot]))
    assert 'name="owed"' in client.get(f"/pots/{pot.id}/edit").text


def test_only_debt_has_the_fields(client):
    line = Line(name="Energy", amount_pence=100)
    pot = Pot(name="Holiday")
    _save(Document(outgoings=[line], pots=[pot]))
    for path in (f"/monthly/{line.id}", f"/pots/{pot.id}"):
        assert 'name="owed"' not in client.get(path).text


def test_a_line_moved_to_money_in_loses_its_debt_details(client):
    pot = _pot()
    line = _line(owed_pence=5_000, ends_on=date(2027, 1, 1), pot_id=pot.id)
    _save(Document(outgoings=[line], pots=[pot]))
    _post_line(client, line, side="income", drop=drop(_post_line(client, line, side="income")))
    saved = store.load()[0].income[0]
    assert (saved.owed_pence, saved.ends_on, saved.pot_id) == (None, None, None)


def test_unset_debt_fields_are_stored_as_nothing_so_a_rollback_reads_the_document():
    doc = Document(outgoings=[_line()], pots=[_pot()])

    def previous_release(document: Document) -> str:
        data = json.loads(document.to_json())
        for item in data["outgoings"] + data["pots"]:
            for name in ("owed_pence", "ends_on", "pot_id"):
                item.pop(name, None)
        return json.dumps(data)

    raw = doc.to_json().encode()
    assert kit.roundtrip(raw, lambda r: Document.from_json(r.decode()), previous_release) == []
    old = Document.from_json(previous_release(doc))
    assert (old.outgoings[0].owed_pence, old.pots[0].ends_on) == (None, None)
    stored = json.loads(raw)
    assert stored["outgoings"][0]["pot_id"] is None and stored["pots"][0]["owed_pence"] is None


# --- 2. a debt paid monthly -----------------------------------------------------


@pytest.mark.parametrize(
    ("ends_on", "today", "count"),
    [
        (date(2026, 9, 25), TODAY, 1),
        (date(2026, 9, 20), TODAY, 0),
        (date(2026, 9, 19), TODAY, 0),
        (date(2026, 12, 25), TODAY, 4),
        (date(2026, 12, 15), TODAY, 3),
        (date(2027, 3, 31), date(2027, 1, 1), 3),
        (date(2027, 3, 31), date(2027, 2, 28), 1),
        (date(2027, 3, 30), date(2027, 2, 27), 2),
        (date(2026, 1, 31), date(2026, 2, 15), 0),
    ],
)
def test_payments_fall_on_the_end_dates_day_each_month(ends_on, today, count):
    assert calc.payments_after(ends_on, today) == count


@given(st.dates(date(2000, 1, 1), date(2100, 12, 31)), st.integers(-100, 2000))
def test_the_payment_count_matches_walking_the_months(ends_on, days_before):
    today = ends_on - timedelta(days=days_before)
    year, month, count = ends_on.year, ends_on.month, 0
    while date(year, month, min(ends_on.day, monthrange(year, month)[1])) > today:
        count += 1
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    assert calc.payments_after(ends_on, today) == count


def test_a_monthly_debt_shows_its_end_date_left_and_paid(client):
    # 25 Sep, 25 Oct, 25 Nov, 25 Dec: four payments of £100 to come.
    _save(Document(outgoings=[_line(owed_pence=100_000, ends_on=date(2026, 12, 25))]))
    row = _row(client.get("/debt").text, "Sofa loan")
    assert "Left £400 " in row and "Paid £600 " in row and "Ends 25 Dec 26" in row


def test_left_is_never_more_than_the_total(client):
    _save(Document(outgoings=[_line(owed_pence=15_000, ends_on=date(2027, 12, 25))]))
    row = _row(client.get("/debt").text, "Sofa loan")
    assert "Left £150 " in row and "Paid £0 " in row


def test_after_the_end_date_nothing_is_left(client):
    _save(Document(outgoings=[_line(owed_pence=15_000, ends_on=date(2026, 8, 1))]))
    row = _row(client.get("/debt").text, "Sofa loan")
    assert "Left £0 " in row and "Paid £150 " in row and "Ended 1 Aug 26" in row


# --- 3. a debt saved for in a pot -----------------------------------------------


def test_a_debt_pot_shows_saved_and_left_of_its_total(client):
    pot = _pot(owed_pence=90_000, ends_on=date(2027, 3, 5))
    _save(Document(pots=[pot], pot_entries=[_holding(pot, 30_000)]))
    row = _row(client.get("/debt").text, "Clearing pot")
    assert "Left £600" in row and "Ends 5 Mar 27" in row and "£300" in row


def test_a_pot_saved_past_its_total_has_nothing_left(client):
    pot = _pot(owed_pence=1_000)
    _save(Document(pots=[pot], pot_entries=[_holding(pot, 3_000)]))
    assert "Left £0 " in _row(client.get("/debt").text, "Clearing pot")


# --- 4. missing figures ---------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "ends"),
    [
        ({}, "Ends —"),
        ({"owed_pence": 1_000}, "Ends —"),
        ({"ends_on": date(2027, 3, 5)}, "Ends 5 Mar 27"),
    ],
)
def test_a_monthly_debt_missing_a_figure_shows_dashes(client, kwargs, ends):
    _save(Document(outgoings=[_line(**kwargs)]))
    page = client.get("/debt").text
    row = _row(page, "Sofa loan")
    assert "Left —" in row and "Paid —" in row and ends in row and "£100" in row
    assert _figure(page, "Monthly") == "£100"


def test_a_debt_with_no_payment_amount_is_not_guessed_as_paid(client):
    _save(Document(outgoings=[_line(amount=0, owed_pence=1_000, ends_on=date(2027, 3, 5))]))
    row = _row(client.get("/debt").text, "Sofa loan")
    assert "Left —" in row and "Paid —" in row


def test_a_pot_without_a_total_shows_a_dash_for_left(client):
    pot = _pot()
    _save(Document(pots=[pot], pot_entries=[_holding(pot, 30_000)]))
    row = _row(client.get("/debt").text, "Clearing pot")
    assert "Left —" in row and "£300" in row


def test_an_inactive_debt_shows_no_left_or_paid(client):
    _save(Document(outgoings=[_line(active=False, owed_pence=1_000, ends_on=date(2027, 3, 5))]))
    page = client.get("/debt").text
    row = _row(page, "Sofa loan")
    assert "Left" not in row and "Paid" not in row
    assert _figure(page, "Left to pay") == "—"


# --- 5. totals ------------------------------------------------------------------


def test_the_totals_add_what_can_be_worked_out_and_say_how_many(client):
    pot = _pot(owed_pence=90_000)
    _save(
        Document(
            outgoings=[
                _line(owed_pence=100_000, ends_on=date(2026, 12, 25)),
                _line("Card"),
                _line("Gone", active=False, owed_pence=7_000, ends_on=date(2027, 1, 1)),
            ],
            pots=[pot, _pot("Unknown")],
            pot_entries=[_holding(pot, 30_000)],
        )
    )
    page = client.get("/debt").text
    assert _figure(page, "Left to pay") == "£1,000"
    assert _figure(page, "Paid or saved") == "£900"
    assert "cover 2 of 4 debts" in page


def test_the_totals_say_nothing_about_coverage_when_they_cover_everything(client):
    _save(Document(outgoings=[_line(owed_pence=100_000, ends_on=date(2026, 12, 25))]))
    assert "Paid or saved cover" not in client.get("/debt").text


def test_the_totals_are_dashes_when_nothing_can_be_worked_out(client):
    _save(Document(outgoings=[_line()]))
    page = client.get("/debt").text
    assert _figure(page, "Left to pay") == _figure(page, "Paid or saved") == "—"


# --- 6. the warning -------------------------------------------------------------


def _debt_warnings(document: Document) -> list[calc.Item]:
    return [i for i in calc.attention(document, TODAY).items if i.debt]


def _saving(ends_on: date | None, saved: int = 30_000, owed: int | None = 90_000) -> Document:
    pot = _pot(owed_pence=owed, ends_on=ends_on)
    return Document(pots=[pot], pot_entries=[_holding(pot, saved)])


@pytest.mark.parametrize(
    ("days", "detail", "urgent"),
    [
        (60, "£600 left to pay — due in 60 days", False),
        (14, "£600 left to pay — due in 14 days", True),
        (0, "£600 left to pay — due today", True),
        (-3, "£600 left to pay — was due 3 days ago. Tick Paid off if it is", True),
    ],
)
def test_a_debt_pot_short_of_its_total_near_the_end_date_warns(days, detail, urgent):
    [item] = _debt_warnings(_saving(TODAY + timedelta(days=days)))
    assert (item.title, item.detail, item.urgent) == ("Clearing pot", detail, urgent)


@pytest.mark.parametrize(
    "document",
    [
        _saving(TODAY + timedelta(days=61)),
        _saving(None),
        _saving(TODAY, owed=None),
        _saving(TODAY, saved=90_000),
        Document(outgoings=[_line(owed_pence=1_000_000, ends_on=TODAY + timedelta(days=5))]),
    ],
    ids=["further out", "no end date", "no total", "saved in full", "paid monthly"],
)
def test_no_debt_warning_without_a_shortfall_that_is_due(document):
    assert _debt_warnings(document) == []


def test_today_and_the_home_tile_show_the_debt_warning(client):
    _save(_saving(TODAY + timedelta(days=5)))
    today = client.get("/today").text
    assert '?from=today"' in today and "£600 left to pay" in today
    home = client.get("/").text
    start = home.index('href="/debt"')
    tile = home[home.rindex("<a ", 0, start) : home.index("</a>", start)]
    assert "urgent" in tile and "Clearing pot" in tile and "due in 5 days" in tile


# --- 7. renewals ----------------------------------------------------------------


def test_the_renewals_page_says_debts_are_tracked_under_debt(client):
    page = client.get("/renewals").text
    assert re.search(r'[Dd]ebts.{0,80}<a href="/debt">Debt</a>', page, re.S)


# --- 8. linking a pot -----------------------------------------------------------


def test_a_debt_line_can_be_linked_to_a_debt_pot_and_unlinked(client):
    line, pot, savings = _line(), _pot(), Pot(name="Holiday")
    _save(Document(outgoings=[line], pots=[pot, savings]))
    page = client.get(f"/monthly/{line.id}").text
    assert f'value="{pot.id}"' in page and f'value="{savings.id}"' not in page
    _post_line(client, line, pot_id=pot.id)
    assert _outgoing(line.id).pot_id == pot.id
    _post_line(client, line)
    assert _outgoing(line.id).pot_id == pot.id
    _post_line(client, line, pot_id="")
    assert _outgoing(line.id).pot_id is None


def test_a_pot_links_to_only_one_line(client):
    pot = _pot()
    first, second = _line("First", pot_id=pot.id), _line("Second")
    _save(Document(outgoings=[first, second], pots=[pot]))
    assert f'value="{pot.id}"' not in client.get(f"/monthly/{second.id}").text
    response = _post_line(client, second, pot_id=pot.id)
    assert response.status_code == 422 and "First" in response.text
    assert _outgoing(second.id).pot_id is None


def test_a_pot_that_is_not_debt_cannot_be_linked(client):
    line, savings = _line(), Pot(name="Holiday")
    _save(Document(outgoings=[line], pots=[savings]))
    assert _post_line(client, line, pot_id=savings.id).status_code == 422
    assert _post_line(client, line, pot_id="ffffffff").status_code == 422
    assert _outgoing(line.id).pot_id is None


def test_a_pot_can_be_taken_from_a_line_no_longer_counted_as_debt(client):
    pot = _pot()
    old, new = _line("Old", pot_id=pot.id), _line("New")
    old.set_group("other")
    _save(Document(outgoings=[old, new], pots=[pot]))
    _post_line(client, new, pot_id=pot.id)
    assert (_outgoing(new.id).pot_id, _outgoing(old.id).pot_id) == (pot.id, None)


# --- 9. a linked debt -----------------------------------------------------------


def _linked(ends_on: date | None = date(2027, 3, 5), saved: int = 30_000) -> Document:
    pot = _pot("Clearing pot", 5_000, owed_pence=11_100, ends_on=date(2026, 9, 21))
    line = _line(owed_pence=90_000, ends_on=ends_on, pot_id=pot.id)
    return Document(
        outgoings=[line],
        pots=[pot],
        pot_entries=[_holding(pot, saved)],
        transfers=[Transfer(label="Pots", amount_pence=None, tracks_pots=True)],
    )


def test_a_linked_line_and_pot_are_shown_once_as_one_debt(client):
    document = _linked()
    _save(document)
    page = client.get("/debt").text
    row = _row(page, "Sofa loan")
    for words in ("To clear at end £900", "Saved £300", "Still to find £600", "Ends 5 Mar 27"):
        assert words in row
    assert "Paid" not in row
    assert page.count("Clearing pot") == 1
    assert f'href="/pots/{document.pots[0].id}?from=debt"' in page
    assert f'href="/monthly/{document.outgoings[0].id}?from=debt"' in page


def test_a_linked_debt_counts_once_and_the_monthly_sums_are_unchanged(client):
    _save(_linked())
    page = client.get("/debt").text
    assert _figure(page, "Left to pay") == "£600"
    assert _figure(page, "Paid or saved") == "£300"
    assert "Paid or saved cover" not in page
    assert _figure(page, "Monthly") == "£150"
    assert _figure(page, "In debt pots") == "£300"
    assert "£150" in _text(re.findall(r"<tfoot>(.*?)</tfoot>", page, re.S)[0])
    assert "No debt pots yet" not in page


@pytest.mark.parametrize("broken", ["deleted", "archived and empty", "not debt"])
def test_a_link_to_a_pot_that_no_longer_counts_is_ignored(client, broken):
    document = _linked(saved=0)
    pot = document.pots[0]
    if broken == "deleted":
        document.pots, document.pot_entries = [], []
    elif broken == "archived and empty":
        pot.archived, document.pot_entries = True, []
    else:
        pot.set_purpose("savings")
    _save(document)
    row = _row(client.get("/debt").text, "Sofa loan")
    assert "Left £600" in row and "To clear at end" not in row
    assert client.get(f"/monthly/{document.outgoings[0].id}").status_code == 200
    assert _debt_warnings(store.load()[0]) == []


def test_an_inactive_lines_link_is_ignored(client):
    document = _linked()
    document.outgoings[0].active = False
    _save(document)
    page = client.get("/debt").text
    assert "To clear at end" not in page
    assert "Left £0" not in _row(page, "Sofa loan")
    assert "Clearing pot" in _row(page, "Clearing pot")


# --- 10. a linked debt's warning ------------------------------------------------


def test_a_linked_debt_warns_on_the_lines_total_and_end_date():
    [item] = _debt_warnings(_linked(ends_on=TODAY + timedelta(days=5)))
    assert (item.title, item.detail) == ("Sofa loan", "£600 left to pay — due in 5 days")


def test_a_linked_pots_own_total_and_date_are_not_used():
    # The pot alone would be due tomorrow.
    assert _debt_warnings(_linked()) == []
    assert _debt_warnings(_linked(ends_on=None)) == []


def test_the_pot_page_says_it_is_linked(client):
    document = _linked()
    _save(document)
    pot, line = document.pots[0], document.outgoings[0]
    page = client.get(f"/pots/{pot.id}/edit").text
    assert "Linked to" in page and f'href="/monthly/{line.id}"' in page
    assert 'name="owed"' not in page and 'name="ends_on"' not in page
    _post_pot(client, pot)
    assert _stored_pot(pot.id).owed_pence == 11_100


# --- paid off -------------------------------------------------------------------


def _tick(**extra: str) -> dict[str, str]:
    return {"has_paid_off": "1", **extra}


def test_a_debt_pot_ticked_paid_off_has_nothing_left_and_stops_warning(client):
    pot = _pot(owed_pence=90_000, ends_on=TODAY)
    _save(Document(pots=[pot]))
    assert 'name="paid_off"' in client.get(f"/pots/{pot.id}/edit").text
    _post_pot(client, pot, owed="900", ends_on=TODAY.isoformat(), **_tick(paid_off="1"))
    assert _stored_pot(pot.id).paid_off is True
    page = client.get("/debt").text
    row = _row(page, "Clearing pot")
    assert "Paid off" in row and "Left £0" in row
    assert _figure(page, "Left to pay") == "£0" and _figure(page, "Paid or saved") == "£900"
    assert _debt_warnings(store.load()[0]) == []


@pytest.mark.parametrize("linked", [True, False])
def test_a_debt_line_ticked_paid_off_has_nothing_left(client, linked):
    document = _linked(ends_on=TODAY + timedelta(days=400))
    if not linked:
        document.outgoings[0].pot_id = None
    _save(document)
    line = document.outgoings[0]
    assert 'name="paid_off"' in client.get(f"/monthly/{line.id}").text
    _post_line(client, line, **_tick(paid_off="1"))
    row = _row(client.get("/debt").text, "Sofa loan")
    assert "Paid off" in row and "Left £0" in row and "Paid £900" in row
    assert _debt_warnings(store.load()[0]) == []


def test_paid_off_is_kept_by_an_old_page_and_unticked_is_stored_as_nothing(client):
    line, pot = _line(paid_off=True), _pot(paid_off=True)
    _save(Document(outgoings=[line], pots=[pot]))
    _post_line(client, line)
    _post_pot(client, pot)
    assert _outgoing(line.id).paid_off and _stored_pot(pot.id).paid_off
    _post_line(client, line, **_tick())
    _post_pot(client, pot, **_tick())
    assert _outgoing(line.id).paid_off is None and _stored_pot(pot.id).paid_off is None
    assert Line.model_validate({"name": "x", "paid_off": False}).paid_off is None


def test_a_paid_off_debt_with_no_total_needs_none(client):
    _save(Document(outgoings=[_line(paid_off=True)]))
    page = client.get("/debt").text
    assert "Paid or saved cover" not in page


# --- links that outlive the pot or line ----------------------------------------


@pytest.mark.parametrize("change", ["not debt", "archived"])
def test_saving_a_line_keeps_a_link_to_a_pot_that_stopped_counting(client, change):
    document = _linked(saved=0)
    pot, line = document.pots[0], document.outgoings[0]
    if change == "not debt":
        pot.set_purpose("savings")
    else:
        pot.archived, document.pot_entries = True, []
    _save(document)
    page = client.get(f"/monthly/{line.id}").text
    assert re.search(rf'<option value="{pot.id}" selected>[^<]*not counting', page)
    _post_line(client, line, pot_id=pot.id)
    assert _outgoing(line.id).pot_id == pot.id
    _post_line(client, line, pot_id="")
    assert _outgoing(line.id).pot_id is None


def test_an_inactive_line_does_not_reserve_its_pot(client):
    pot = _pot()
    old, new = _line("Old", active=False, pot_id=pot.id), _line("New")
    _save(Document(outgoings=[old, new], pots=[pot]))
    assert f'value="{pot.id}"' in client.get(f"/monthly/{new.id}").text
    assert _post_line(client, new, pot_id=pot.id).status_code == 200
    assert (_outgoing(new.id).pot_id, _outgoing(old.id).pot_id) == (pot.id, None)


def test_an_overdrawn_pot_counts_as_nothing_saved(client):
    _save(_linked(saved=-5_000))
    page = client.get("/debt").text
    row = _row(page, "Sofa loan")
    assert "Saved £0" in row and "Still to find £900" in row
    assert _figure(page, "Paid or saved") == "£0"


# --- the form and the way around ------------------------------------------------


def test_the_form_says_a_linked_total_is_due_at_the_end(client):
    line = _line()
    _save(Document(outgoings=[line], pots=[_pot()]))
    assert "due at the end" in _text(client.get(f"/monthly/{line.id}").text)


def test_with_no_free_pot_the_form_says_how_to_get_one(client):
    line = _line()
    _save(Document(outgoings=[line]))
    page = client.get(f"/monthly/{line.id}").text
    assert "No free debt pot" in page and 'href="/pots"' in page


@pytest.mark.parametrize("category", ["debt", "guess"])
def test_a_line_that_becomes_debt_stays_on_its_page(client, category):
    line = Line(name="Sofa loan", amount_pence=100)
    line.set_group("other")
    _save(Document(outgoings=[line]))
    response = _post_line(client, line, category=category)
    assert response.url.path == f"/monthly/{line.id}"
    assert 'name="owed"' in response.text
    assert _post_line(client, line).url.path == "/monthly/out"


def test_adding_a_debt_line_opens_it(client):
    data = {"kind": "outgoing", "name": "Sofa", "amount": "1", "category": "debt"}
    response = client.post("/monthly/add", data=data)
    assert re.fullmatch(r"/monthly/[0-9a-f]{8}", response.url.path)
    data["category"] = "housing"
    assert client.post("/monthly/add", data=data).url.path == "/monthly/out"


def test_the_debt_page_says_how_to_add_one_even_with_debts(client):
    _save(Document(outgoings=[_line()], pots=[_pot()]))
    page = client.get("/debt").text
    assert "Add a debt" in page and 'href="/monthly"' in page and 'href="/pots"' in page


def test_a_line_opened_from_debt_goes_back_there(client):
    client.headers["accept"] = "text/html"
    line = _line()
    _save(Document(outgoings=[line]))
    assert f'href="/monthly/{line.id}?from=debt"' in client.get("/debt").text
    page = client.get(f"/monthly/{line.id}?from=debt").text
    assert 'class="back" href="/debt"' in page
    assert f'action="/monthly/{line.id}/edit?from=debt"' in page
    data = {"name": "Sofa", "amount": "1", "side": "outgoing", "active": "1", "category": "debt"}
    assert client.post(f"/monthly/{line.id}/edit?from=debt", data=data).url.path == "/debt"
    data["amount"] = "-1"
    refused = client.post(f"/monthly/{line.id}/edit?from=debt", data=data)
    assert refused.status_code == 422 and 'class="back" href="/debt"' in refused.text
    assert client.post(f"/monthly/{line.id}/delete?from=debt").url.path == "/debt"


def test_a_pot_opened_from_debt_goes_back_there(client):
    pot = _pot()
    _save(Document(pots=[pot], pot_entries=[_holding(pot, 100)]))
    assert f'href="/pots/{pot.id}?from=debt"' in client.get("/debt").text
    assert 'class="back" href="/debt"' in client.get(f"/pots/{pot.id}?from=debt").text
    page = client.get(f"/pots/{pot.id}/edit?from=debt").text
    assert f'action="/pots/{pot.id}/edit?from=debt"' in page
    entry = client.post(f"/pots/{pot.id}/entry?from=debt", data={"amount": "1", "on": "2026-09-20"})
    assert str(entry.url).endswith(f"/pots/{pot.id}?from=debt")
    gone = store.load()[0].pot_entries[0].id
    ledger = client.get(f"/pots/{pot.id}/ledger?from=debt").text
    assert f'action="/pots/{pot.id}/entry/{gone}/delete?from=debt"' in ledger
    deleted = client.post(
        f"/pots/{pot.id}/entry/{gone}/delete?from=debt", data={"month": "2026-09"}
    )
    assert str(deleted.url).endswith(f"/pots/{pot.id}/ledger?month=2026-09&from=debt")
    data = {"name": "Pot", "monthly": "0", "purpose": "debt"}
    assert client.post(f"/pots/{pot.id}/edit?from=debt", data=data).url.path == "/debt"


def test_a_pot_opened_from_savings_still_goes_back_there(client):
    pot = _pot()
    _save(Document(pots=[pot]))
    assert 'class="back" href="/pots"' in client.get(f"/pots/{pot.id}").text
