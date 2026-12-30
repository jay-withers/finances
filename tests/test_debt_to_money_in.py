"""Moving a debt to Money in deletes its details, so it asks first."""

from __future__ import annotations

import re
from datetime import date
from html import unescape

import pytest
from test_lost_figures import _fixed_today, open_page, reload  # noqa: F401
from test_stale_edits import save

from finances.model import Pot

BUTTON = "Move it and delete them"


def drop(response) -> str:
    """What the button that agrees to the question sends."""
    assert response.status_code == 409
    if "json" in response.headers["content-type"]:
        return response.json()["detail"]
    return unescape(re.findall(r'name="drop" value="([^"]*)"', response.text)[0])


@pytest.fixture
def debt(client):
    def fill(document) -> None:
        line = document.outgoings[0]
        line.set_group("debt")
        line.owed_pence, line.ends_on = 500_000, date(2028, 1, 5)
        line.left_pence, line.left_on = 300_000, date(2026, 9, 10)
        document.pots.append(Pot(id="aaaaaaaa", name="Clearing", category="debt"))
        line.pot_id = "aaaaaaaa"

    save(fill)
    return open_page(client, f"/monthly/{reload().outgoings[0].id}")


def press(page, **typed):
    return page.press(f"/monthly/{reload().outgoings[0].id}/edit", **typed)


def test_moving_a_debt_to_money_in_says_what_goes_and_keeps_it(debt):
    before = reload()
    asked = press(debt, side="income", name="Renamed")
    assert asked.response.status_code == 409
    for detail in (
        "Debt & credit category",
        "Total owed £5,000",
        "End date 5 Jan 2028",
        "Left now £3,000",
        "Savings pot Clearing",
    ):
        assert detail in asked.text
    assert BUTTON in asked.text
    assert reload() == before
    assert press(asked, side="income").refused  # Save alone never says yes


def test_choosing_to_move_it_does(debt):
    line = reload().outgoings[0].id
    asked = press(debt, side="income", name="Renamed")
    [(name, details)] = [c for c in asked.choices if c[0] == "drop"]
    moved = asked.press(f"/monthly/{line}/edit", choose=details)
    assert name and not moved.refused
    [stored] = [x for x in reload().income if x.id == line]
    assert stored.name == "Renamed"
    assert stored.owed_pence is stored.ends_on is stored.pot_id is stored.left_pence is None


def test_a_detail_added_since_the_question_is_asked_about_too(debt):
    asked = press(debt, side="income")
    details = next(v for n, v in asked.choices if n == "drop")
    save(lambda d: setattr(d.outgoings[0], "owed_pence", 900_000))
    again = press(asked, choose=details)
    assert again.refused and "Total owed £9,000" in again.text
    assert reload().outgoings[0].owed_pence == 900_000


def test_details_emptied_on_the_page_need_no_question(debt):
    empty = {"owed": "", "ends_on": "", "left_now": "", "pot_id": ""}
    assert not press(debt, side="income", **empty).refused


def test_details_kept_by_a_line_that_is_no_longer_a_debt_are_asked_about(debt, client):
    save(lambda d: d.outgoings[0].set_group("housing"))
    line = reload().outgoings[0].id
    asked = press(open_page(client, f"/monthly/{line}"), side="income")
    assert asked.refused and "Total owed £5,000" in asked.text


def test_a_line_with_no_debt_details_moves_as_before(client):
    line = reload().outgoings[0].id
    assert not press(open_page(client, f"/monthly/{line}"), side="income").refused
    assert line in [x.id for x in reload().income]


def test_going_back_to_auto_while_moving_needs_no_question(client):
    save(lambda d: d.outgoings[0].set_group("housing"))
    page = open_page(client, f"/monthly/{reload().outgoings[0].id}")
    assert not press(page, side="income", category="guess").refused


def test_a_category_typed_in_the_same_press_is_asked_about(client):
    line = reload().outgoings[0].id
    page = open_page(client, f"/monthly/{line}")
    asked = press(page, side="income", category="transport")
    assert asked.refused and "Transport category" in asked.text
    details = next(v for n, v in asked.choices if n == "drop")
    assert press(asked).refused
    assert not press(asked, choose=details).refused
    assert line in [x.id for x in reload().income]


def test_the_answer_sits_under_the_question_and_enter_never_gives_it(debt):
    asked = press(debt, side="income")
    assert f"Press “{BUTTON}”, or choose Money out and save to keep them. {BUTTON} " in asked.text
    form = asked.response.text.split('class="card">')[1]
    first = form[form.index("<button") :].split(">")[0]  # the one Enter presses
    assert 'name="drop"' not in first
