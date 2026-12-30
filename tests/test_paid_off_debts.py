"""A debt marked Paid off stops counting as money out; one past its end date is asked about."""

from __future__ import annotations

import json
from datetime import date

import pytest
from test_lost_figures import _fixed_today, open_page, pot_id, reload  # noqa: F401
from test_stale_edits import save

from finances import calc, digest, mcp
from finances.model import Line, Pot

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _mcp_today(monkeypatch):
    monkeypatch.setattr(mcp, "_today", lambda: TODAY)


@pytest.fixture
def loan(client):
    """In £5,000, out £1,000 and a £200 loan, transfers £1,100 and the pots £500."""
    save(
        lambda d: d.outgoings.append(
            Line(id="aaaaaaaa", name="Car loan", amount_pence=200_00, group="debt")
        )
    )
    return client


def press(client, path: str, action: str, **kwargs) -> None:
    saved = open_page(client, path).press(action, **kwargs)
    assert not saved.refused, saved.text


def tick(client, on: bool = True) -> None:
    how = {"tick" if on else "untick": ("paid_off",)}
    press(client, "/monthly/aaaaaaaa", "/monthly/aaaaaaaa/edit", **how)


def test_paid_off_stops_the_payment_counting_everywhere_and_unticking_brings_it_back(loan):
    def shown() -> dict[str, bool]:
        """Whether the £200 is counted, place by place."""
        plan = json.loads(mcp.money_in_and_out())
        email = digest.compose(reload(), TODAY)
        return {
            "home": "£2,200 spare a month" in open_page(loan, "/").text,
            "in/out": "Money out £1,200" in open_page(loan, "/monthly").text,
            "money out": "Total £1,200" in open_page(loan, "/monthly/out").text,
            "debt": "Monthly £200" in open_page(loan, "/debt").text,
            "insights": "Car loan" in open_page(loan, "/insights/debt").text,
            "mcp": plan["outgoings_pence"] == 1_200_00 and plan["spare_pence"] == 2_200_00,
            "mcp debts": json.loads(mcp.debts())["monthly_pence"] == 200_00,
            "email": "Car loan £200" in email.text and "£1,200" in email.html,
        }

    assert set(shown().values()) == {True}, shown()
    tick(loan)
    assert set(shown().values()) == {False}, shown()
    assert "£2,400 spare a month" in open_page(loan, "/").text
    assert "Car loan · paid off" in open_page(loan, "/monthly/out").text
    stored = next(x for x in reload().outgoings if x.id == "aaaaaaaa")
    assert (stored.active, stored.amount_pence, stored.paid_off) == (True, 200_00, True)
    tick(loan, on=False)
    assert set(shown().values()) == {True}, shown()


def test_paid_off_means_nothing_on_a_line_that_is_no_longer_a_debt(loan):
    save(lambda d: d.outgoings[-1].__dict__.update(paid_off=True, group="housing"))
    assert calc.summary(reload()).outgoings == 1_200_00


def clearing(document) -> None:
    document.pots.append(Pot(id="bbbbbbbb", name="Clearing", monthly_pence=70_00, category="debt"))


def test_a_paid_off_debt_pot_is_not_topped_up_on_payday(client):
    save(clearing)
    assert "Clearing" in open_page(client, "/payday").text
    press(client, "/pots/bbbbbbbb/edit", "/pots/bbbbbbbb/edit", tick=("paid_off",))
    payday = open_page(client, "/payday").text
    assert "Clearing" not in payday and "Total £500" in payday
    assert "Monthly £0" in open_page(client, "/debt").text
    for path in ("/pots", "/pots/bbbbbbbb"):
        assert "£70" not in open_page(client, path).text, path
    [pot] = [p for p in json.loads(mcp.savings_pots())["pots"] if p["id"] == "bbbbbbbb"]
    assert pot["topped_up"] is False
    press(client, "/pots/bbbbbbbb/edit", "/pots/bbbbbbbb/edit", untick=("paid_off",))
    assert "Clearing" in open_page(client, "/payday").text


def test_a_paid_off_lines_pot_stops_too(loan):
    save(clearing)
    save(lambda d: setattr(d.outgoings[-1], "pot_id", "bbbbbbbb"))
    assert "Monthly £270" in open_page(loan, "/debt").text
    tick(loan)
    assert "Monthly £0" in open_page(loan, "/debt").text
    assert "Clearing" not in open_page(loan, "/payday").text


def ask(document, today: date = TODAY) -> list[tuple[str, str, str]]:
    items = calc.attention(document, today).items
    return [(i.title, i.detail, i.href) for i in items if i.debt]


@pytest.mark.parametrize(
    ("today", "asked"),
    [(date(2026, 9, 5), False), (date(2026, 9, 6), True)],
)
def test_a_debt_past_its_end_date_is_asked_about(loan, today, asked):
    save(lambda d: d.outgoings[-1].__dict__.update(ends_on=date(2026, 9, 5), owed_pence=1_000_00))
    question = (
        "Is Car loan paid off?",
        "ended 5 Sep 2026, £200 a month still counted",
        "/monthly/aaaaaaaa",
    )
    assert (question in ask(reload(), today)) == asked
    assert calc.summary(reload()).outgoings == 1_200_00  # until they say so


def test_ticking_paid_off_answers_it(loan):
    save(lambda d: setattr(d.outgoings[-1], "ends_on", date(2026, 9, 5)))
    assert "Is Car loan paid off?" in open_page(loan, "/today").text
    tick(loan)
    assert "Is Car loan paid off?" not in open_page(loan, "/today").text


def test_a_switched_off_line_is_not_asked_about(loan):
    save(lambda d: d.outgoings[-1].__dict__.update(ends_on=date(2026, 9, 5), active=False))
    assert ask(reload()) == []


def test_a_short_pot_past_its_date_is_one_item_that_asks(client):
    save(clearing)
    save(lambda d: d.pots[-1].__dict__.update(owed_pence=500_00, ends_on=date(2026, 9, 17)))
    [(title, detail, href)] = ask(reload())
    assert title == "Clearing" and href == "/pots/bbbbbbbb/edit"
    assert detail == "£500 left to pay — was due 3 days ago. Tick Paid off if it is"


def test_a_pot_that_saved_enough_is_asked_about_after_its_date(client):
    save(clearing)
    save(lambda d: d.pots[-1].__dict__.update(ends_on=date(2026, 9, 17)))
    assert ask(reload()) == [
        (
            "Is Clearing paid off?",
            "ended 17 Sep 2026, £70 a month still counted",
            "/pots/bbbbbbbb/edit",
        )
    ]
