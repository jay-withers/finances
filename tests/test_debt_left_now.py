"""A debt line's typed "left now", which overrides what Debt works out."""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import date

import pytest
from appkit import integrity as kit
from hypothesis import given
from hypothesis import strategies as st
from test_debt_to_money_in import drop
from test_forms import submit

from finances import calc, integrity, store
from finances.model import Document, Line, Pot, PotEntry

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


def _line(amount: int = 10_000, **kwargs) -> Line:
    line = Line(name="Sofa loan", amount_pence=amount, **kwargs)
    line.set_group("debt")
    return line


def _typed(pence: int = 50_000, on: date = TODAY, **kwargs) -> Line:
    return _line(left_pence=pence, left_on=on, **kwargs)


def _linked(saved: int = 25_000, **kwargs) -> Document:
    pot = Pot(name="Clearing pot")
    pot.set_purpose("debt")
    line = _typed(100_000, pot_id=pot.id, **kwargs)
    holding = PotEntry(pot_id=pot.id, on=date(2026, 9, 1), amount_pence=saved, kind="opening")
    return Document(outgoings=[line], pots=[pot], pot_entries=[holding])


def _save(document: Document) -> None:
    store.save(document, store.load()[1])


def _debt(line: Line, today: date) -> calc.Debt:
    (debt,) = calc.debts(Document(outgoings=[line]), today)
    return debt


def _text(fragment: str) -> str:
    return " ".join(html_lib.unescape(re.sub(r"<[^>]*>", " ", fragment)).split())


def _row(client, name: str = "Sofa loan") -> str:
    page = client.get("/debt").text
    rows = [_text(r) for r in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S)]
    (row,) = [r for r in rows if r.startswith(name)]
    return row


def _stored() -> Line:
    return store.load()[0].outgoings[0]


def _post(client, line: Line, **extra: str):
    data = {
        "name": line.name,
        "amount": "100",
        "side": "outgoing",
        "was": "outgoing",
        "active": "1",
        "category": "debt",
        **extra,
    }
    return client.post(f"/monthly/{line.id}/edit", data=data, headers={"accept": "text/html"})


# --- 11. typing it, and counting down --------------------------------------------


def test_a_typed_left_now_is_stored_with_todays_date_and_shown(client):
    line = _line(owed_pence=200_000, ends_on=date(2028, 1, 25))
    _save(Document(outgoings=[line]))
    _post(client, line, left_now="500.50", owed="2000", ends_on="2028-01-25")
    assert (_stored().left_pence, _stored().left_on) == (50_050, TODAY)
    row = _row(client)
    assert "Left £500.50" in row
    assert "Paid £1,499.50" in row


def test_without_a_total_or_end_date_left_shows_and_paid_is_a_dash(client):
    _save(Document(outgoings=[_typed()]))
    row = _row(client)
    assert "Left £500" in row
    assert "Paid —" in row
    page = _text(client.get("/debt").text)
    assert "Left to pay £500" in page
    assert "Left to pay covers 1 of 1 debts and Paid or saved covers 0" in page


@pytest.mark.parametrize(
    ("ends_on", "typed_on", "today", "left"),
    [
        (date(2028, 1, 25), TODAY, TODAY, 50_000),
        (date(2028, 1, 25), TODAY, date(2026, 9, 24), 50_000),
        (date(2028, 1, 25), TODAY, date(2026, 9, 25), 40_000),
        (date(2028, 1, 25), TODAY, date(2026, 10, 25), 30_000),
        # Typed on a payment day, that day's payment is already in the figure.
        (date(2028, 1, 25), date(2026, 9, 25), date(2026, 9, 25), 50_000),
        (None, TODAY, date(2026, 10, 19), 50_000),
        (None, TODAY, date(2026, 10, 20), 40_000),
        (None, date(2027, 1, 31), date(2027, 2, 28), 40_000),
        (None, TODAY, date(2030, 1, 1), 0),
    ],
)
def test_left_now_reduces_on_each_later_payment_day(ends_on, typed_on, today, left):
    assert _debt(_typed(on=typed_on, ends_on=ends_on), today).left == left


def test_left_now_without_a_monthly_amount_stays_as_typed():
    assert _debt(_typed(amount=0), date(2027, 9, 20)).left == 50_000


def test_paid_is_never_below_nothing():
    debt = _debt(_typed(owed_pence=40_000), TODAY)
    assert (debt.left, debt.paid) == (50_000, 0)


_days = st.dates(min_value=date(2020, 1, 1), max_value=date(2040, 12, 31))


@given(st.integers(1, 31), st.lists(_days, min_size=3, max_size=3))
def test_payments_counted_in_two_stretches_add_up(day, dates):
    first, middle, last = sorted(dates)
    assert calc.payments_between(day, first, middle) + calc.payments_between(
        day, middle, last
    ) == calc.payments_between(day, first, last)


# --- 12. saving again ------------------------------------------------------------


def _save_as_shown(client, line: Line, **changes: str | None):
    """Press Save on the line's page, with only `changes` typed."""
    url = f"/monthly/{line.id}"
    response = submit(client, url, f"{url}/edit", **changes)
    assert response.status_code == 200
    return response


def test_saving_again_without_changing_it_keeps_the_date(client):
    line = _typed(on=date(2026, 6, 1))
    _save(Document(outgoings=[line]))
    _save_as_shown(client, line)
    assert (_stored().left_pence, _stored().left_on) == (50_000, date(2026, 6, 1))
    _post(client, line)
    assert (_stored().left_pence, _stored().left_on) == (50_000, date(2026, 6, 1))


def test_changing_it_restarts_from_today_and_emptying_it_clears_it(client):
    line = _typed(on=date(2026, 6, 1))
    _save(Document(outgoings=[line]))
    _post(client, line, left_now="450")
    assert (_stored().left_pence, _stored().left_on) == (45_000, TODAY)
    _post(client, line, left_now="")
    assert (_stored().left_pence, _stored().left_on) == (None, None)


def test_emptying_it_goes_back_to_the_automatic_figure(client):
    line = _typed(owed_pence=200_000, ends_on=date(2026, 11, 25))
    _save(Document(outgoings=[line]))
    _post(client, line, left_now="", owed="2000", ends_on="2026-11-25")
    assert "Left £300" in _row(client)


def test_a_line_moved_to_money_in_loses_it(client):
    line = _typed()
    _save(Document(outgoings=[line]))
    asked = _post(client, line, side="income", left_now="500")
    _post(client, line, side="income", left_now="500", drop=drop(asked))
    moved = store.load()[0].income[0]
    assert (moved.left_pence, moved.left_on) == (None, None)


@pytest.mark.parametrize("typed", ["-1", "lots"])
def test_a_bad_left_now_is_refused_and_kept_in_the_box(client, typed):
    line = _line()
    _save(Document(outgoings=[line]))
    response = _post(client, line, left_now=typed)
    assert response.status_code == 422
    assert f'value="{typed}"' in response.text
    assert _stored().left_pence is None


def test_unset_it_is_stored_as_nothing_so_an_older_release_reads_it():
    doc = Document(outgoings=[_line()])

    def previous_release(document: Document) -> str:
        data = json.loads(document.to_json())
        for item in data["outgoings"]:
            item.pop("left_pence", None)
            item.pop("left_on", None)
        return json.dumps(data)

    stored = json.loads(doc.to_json())["outgoings"][0]
    assert (stored["left_pence"], stored["left_on"]) == (None, None)
    assert kit.roundtrip(doc.to_json().encode(), integrity.parse, previous_release) == []


# --- the box shows today's figure -------------------------------------------------


def test_the_box_shows_todays_figure_and_untouched_changes_nothing(client, monkeypatch):
    line = _typed()
    _save(Document(outgoings=[line]))
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 12, 25))
    assert 'value="200.00"' in client.get(f"/monthly/{line.id}").text
    _save_as_shown(client, line, name="Renamed")
    assert (_stored().left_pence, _stored().left_on) == (50_000, TODAY)


def test_typing_the_first_figure_again_restarts_from_today(client, monkeypatch):
    line = _typed()
    _save(Document(outgoings=[line]))
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 12, 25))
    _save_as_shown(client, line, left_now="500")
    assert (_stored().left_pence, _stored().left_on) == (50_000, date(2026, 12, 25))


def test_a_page_left_open_over_a_payment_day_does_not_undo_the_payment(client, monkeypatch):
    line = _typed()
    _save(Document(outgoings=[line]))
    url = f"/monthly/{line.id}"
    opened = client.get(url).text
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 12, 25))
    submit(client, opened, f"{url}/edit")
    assert (_stored().left_pence, _stored().left_on) == (50_000, TODAY)


# --- a later edit keeps the payments already made ---------------------------------


def _left(today: date) -> int | None:
    document = store.load()[0]
    return calc.line_debt(document, document.outgoings[0], today).left


def _on(monkeypatch, today: date) -> None:
    monkeypatch.setattr("finances.api.routes._today", lambda: today)


@pytest.mark.parametrize(
    ("ends_on", "changes"),
    [
        (None, {"amount": "200.00"}),
        (None, {"ends_on": "2028-01-05"}),
        (date(2028, 1, 20), {"ends_on": "2028-01-05"}),
        (date(2028, 1, 20), {"ends_on": ""}),
    ],
)
def test_changing_a_line_keeps_the_payments_already_made(client, monkeypatch, ends_on, changes):
    line = _typed(100_000, ends_on=ends_on)
    _save(Document(outgoings=[line]))
    _on(monkeypatch, date(2026, 12, 25))
    _save_as_shown(client, line, **changes)
    assert _left(date(2026, 12, 25)) == 70_000


def test_changing_the_amount_keeps_the_payment_day(client, monkeypatch):
    line = _typed(100_000)
    _save(Document(outgoings=[line]))
    _on(monkeypatch, date(2026, 12, 19))
    _save_as_shown(client, line, amount="200.00")
    assert _left(date(2026, 12, 19)) == 80_000
    assert _left(date(2026, 12, 20)) == 60_000


@pytest.mark.parametrize(
    ("stop", "start"),
    [({"active": None}, {"active": "1"}), ({"paid_off": "1"}, {"paid_off": None})],
    ids=["inactive", "paid off"],
)
def test_months_a_line_is_not_being_paid_are_not_deducted(client, monkeypatch, stop, start):
    line = _typed(100_000)
    _save(Document(outgoings=[line]))
    _on(monkeypatch, date(2026, 12, 25))
    _save_as_shown(client, line, **stop)
    _on(monkeypatch, date(2027, 2, 1))
    assert 'value="700.00"' in client.get(f"/monthly/{line.id}").text
    _save_as_shown(client, line, name="Still stopped")
    _on(monkeypatch, date(2027, 3, 1))
    _save_as_shown(client, line, **start)
    assert _left(date(2027, 3, 1)) == 70_000
    assert _left(date(2027, 4, 1)) == 60_000


def test_extending_a_linked_lines_end_date_deducts_nothing_for_the_gap(client, monkeypatch):
    document = _linked(ends_on=date(2026, 12, 25))
    _save(document)
    _on(monkeypatch, date(2027, 6, 1))
    _save_as_shown(client, document.outgoings[0], ends_on="2028-12-25")
    stored = store.load()[0]
    debt = calc.line_debt(stored, stored.outgoings[0], date(2027, 6, 1))
    assert debt.left_now == 60_000


def test_unlinking_after_the_end_date_deducts_nothing_more(client, monkeypatch):
    document = _linked(ends_on=date(2026, 12, 25))
    _save(document)
    _on(monkeypatch, date(2027, 6, 1))
    _save_as_shown(client, document.outgoings[0], pot_id="")
    assert _left(date(2027, 6, 1)) == 60_000


# --- 13. the form says which is in use -------------------------------------------


def test_the_form_shows_when_it_was_typed_and_what_debt_works_out(client):
    line = _typed(on=date(2026, 8, 1), owed_pence=200_000, ends_on=date(2026, 11, 25))
    _save(Document(outgoings=[line]))
    page = client.get(f"/monthly/{line.id}").text
    assert 'name="left_now"' in page
    assert 'value="400.00"' in page
    assert "In use from 1 Aug 2026: £400 left. Empty the box for £300." in _text(page)


def test_the_form_says_the_automatic_figure_is_in_use(client):
    line = _line(owed_pence=200_000, ends_on=date(2026, 11, 25))
    _save(Document(outgoings=[line]))
    text = _text(client.get(f"/monthly/{line.id}").text)
    assert "Not set: Debt shows £300 left." in text


def test_a_debt_pot_has_no_left_now(client):
    document = _linked()
    _save(document)
    assert 'name="left_now"' not in client.get(f"/pots/{document.pots[0].id}").text


# --- 14. with a linked pot --------------------------------------------------------


def test_a_linked_debt_saves_for_what_will_be_owed_on_the_end_date(client):
    _save(_linked(ends_on=date(2026, 12, 25)))
    row = _row(client)
    assert "Left now £1,000" in row
    assert "To clear at end £600" in row
    assert "Saved £250" in row
    assert "Still to find £350" in row


@pytest.mark.parametrize(
    ("today", "left_now"),
    [(date(2026, 10, 26), 80_000), (date(2027, 6, 1), 60_000)],
)
def test_a_linked_debts_left_now_reduces_until_the_end_date(today, left_now):
    (debt,) = calc.debts(_linked(ends_on=date(2026, 12, 25)), today)
    assert (debt.left_now, debt.owed, debt.left) == (left_now, 60_000, 35_000)


@pytest.mark.parametrize(
    ("ends_on", "saved", "headline"),
    [(date(2026, 12, 25), 25_000, "£750"), (None, 25_000, "£750"), (None, 150_000, "£0")],
)
def test_left_to_pay_counts_a_linked_typed_debt_as_left_now_less_the_pot(
    client, ends_on, saved, headline
):
    _save(_linked(saved, ends_on=ends_on))
    assert f"Left to pay {headline}" in _text(client.get("/debt").text)


def test_without_a_monthly_amount_the_target_is_the_typed_figure():
    (debt,) = calc.debts(_linked(amount=0, ends_on=date(2026, 12, 25)), TODAY)
    assert (debt.left_now, debt.owed, debt.left) == (100_000, 100_000, 75_000)


def test_today_warns_of_what_is_still_to_find_for_the_target():
    (item,) = calc.attention(_linked(ends_on=date(2026, 10, 5)), TODAY).items
    assert item.detail == "£650 still to find — due in 15 days"


def test_a_linked_debt_without_an_end_date_has_no_target_or_warning(client):
    document = _linked()
    _save(document)
    row = _row(client)
    assert "Left now £1,000" in row
    assert "Saved £250" in row
    assert "To clear at end" not in row
    assert "Still to find" not in row
    assert calc.attention(document, TODAY).items == []


def test_a_linked_lines_form_says_what_the_pot_is_saving_for(client):
    document = _linked(ends_on=date(2026, 12, 25), owed_pence=500_000)
    _save(document)
    text = _text(client.get(f"/monthly/{document.outgoings[0].id}").text)
    assert "In use from 20 Sep 2026: £350 still to find. Empty the box for £4,750." in text
