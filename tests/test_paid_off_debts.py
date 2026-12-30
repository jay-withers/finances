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
LOAN = "/monthly/aaaaaaaa"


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


def box_shown(client) -> bool:
    return any(n == "paid_off" for f in open_page(client, LOAN).forms for n, _, _ in f.fields)


@pytest.mark.parametrize("change", [{"category": "housing"}, {"category": "guess", "name": "Red"}])
def test_a_paid_off_line_stays_out_whatever_its_category_until_unticked(loan, change):
    tick(loan)
    press(loan, LOAN, f"{LOAN}/edit", **change)
    assert calc.summary(reload()).outgoings == 1_000_00
    assert box_shown(loan)
    tick(loan, on=False)
    assert calc.summary(reload()).outgoings == 1_200_00
    assert not box_shown(loan)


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


@pytest.mark.parametrize("change", [{"untick": ("active",)}, {"category": "housing"}])
def test_a_paid_off_lines_pot_stays_stopped_when_the_line_changes(loan, change):
    save(clearing)
    save(lambda d: d.outgoings[-1].__dict__.update(pot_id="bbbbbbbb"))
    save(lambda d: d.pots[-1].__dict__.update(ends_on=date(2026, 9, 5), owed_pence=500_00))
    tick(loan)
    press(loan, LOAN, f"{LOAN}/edit", **change)
    assert "Clearing" not in open_page(loan, "/payday").text
    debt = open_page(loan, "/debt").text
    assert "Monthly £0" in debt and "Pot: Clearing" in debt and "Paid off" in debt
    assert "Still to find" not in debt
    assert "Linked to Car loan" in open_page(loan, "/pots/bbbbbbbb").text
    assert ask(reload()) == []


def test_a_pot_given_to_another_debt_is_topped_up_again(loan):
    save(clearing)
    save(lambda d: d.outgoings[-1].__dict__.update(pot_id="bbbbbbbb", paid_off=True, active=False))
    save(lambda d: d.outgoings.append(Line(id="cccccccc", name="Card", group="debt")))
    press(loan, "/monthly/cccccccc", "/monthly/cccccccc/edit", pot_id="bbbbbbbb")
    assert "Clearing" in open_page(loan, "/payday").text


@pytest.mark.parametrize("active", [True, False])
def test_a_renewal_linked_to_a_paid_off_debt_says_so(loan, active):
    def link(document) -> None:
        document.outgoings[-1].__dict__.update(paid_off=True, active=active)
        document.renewals[0].line_id = "aaaaaaaa"
        document.renewals[0].expires_on = date(2026, 9, 25)

    save(link)
    assert "£200 a month, paid off" in open_page(loan, "/today").text
    renewal = reload().renewals[0].id
    assert "£200 a month · paid off" in open_page(loan, f"/renewals/{renewal}").text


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


WARNING = "Clearing's £70 payday top-up will start again."


@pytest.mark.parametrize("change", [{}, {"active": False}, {"group": "housing"}])
def test_deleting_a_paid_off_line_says_its_pots_top_up_will_start_again(loan, change):
    save(clearing)
    save(lambda d: d.outgoings[-1].__dict__.update(pot_id="bbbbbbbb", paid_off=True, **change))
    assert WARNING in open_page(loan, LOAN).text
    loan.post(f"{LOAN}/delete")
    assert "Clearing" in open_page(loan, "/payday").text


@pytest.mark.parametrize(
    ("line", "pot"),
    [
        ({"paid_off": None}, {}),  # topped up already
        ({"pot_id": None}, {}),
        ({}, {"counts_toward_payday": False}),
        ({}, {"archived": True}),
        ({}, {"monthly_pence": 0}),
        ({}, {"paid_off": True}),
    ],
)
def test_a_delete_that_starts_no_top_up_says_nothing(loan, line, pot):
    save(clearing)
    save(lambda d: d.outgoings[-1].__dict__.update({"pot_id": "bbbbbbbb", "paid_off": True} | line))
    save(lambda d: d.pots[-1].__dict__.update(pot))
    assert "will start again" not in open_page(loan, LOAN).text
