"""An edit page left open while someone else changed the same thing."""

from __future__ import annotations

from datetime import date

import pytest
from test_lost_figures import _fixed_today, open_page, reload  # noqa: F401

from finances import store
from finances.model import Pot


def save(change) -> None:
    document, generation = store.load()
    change(document)
    store.save(document, generation)


@pytest.fixture
def things(client):
    """A debt line, a debt pot, a renewal and a pension with every box filled in."""

    def fill(document) -> None:
        line, pot = document.outgoings[0], document.pots[0]
        line.set_group("debt")
        line.owed_pence, line.ends_on = 500_000, date(2028, 1, 5)
        line.left_pence, line.left_on = 300_000, date(2026, 9, 10)
        pot.owed_pence, pot.ends_on = 90_000, date(2027, 5, 1)
        pot.set_purpose("debt")
        document.pots.append(Pot(id="aaaaaaaa", name="Clearing", category="debt"))
        renewal = document.renewals[0]
        renewal.company, renewal.comment, renewal.notice_days = "Acme", "by phone", 10
        renewal.expires_on, renewal.rolling = date(2027, 3, 1), False
        account = document.wealth_accounts[0]
        account.notes, account.target_retirement_year = "old scheme", 2050
        account.assumed_growth_rate, account.editable = 0.05, True

    save(fill)
    return client


def _pages(document) -> dict[str, tuple[str, str]]:
    """Each edit page, and where it posts."""
    pot, line = document.pots[0].id, document.outgoings[0].id
    renewal, account = document.renewals[0].id, document.wealth_accounts[0].id
    return {
        "pots": (f"/pots/{pot}/edit", f"/pots/{pot}/edit"),
        "outgoings": (f"/monthly/{line}", f"/monthly/{line}/edit"),
        "renewals": (f"/renewals/{renewal}", f"/renewals/{renewal}"),
        "wealth_accounts": (f"/wealth/{account}/edit", f"/wealth/accounts/{account}"),
    }


# What someone else changes on each, then what this person types in another box.
APART = [
    ("pots", {"monthly_pence": 50_000}, {"name": "Renamed"}),
    ("pots", {"name": "Theirs", "counts_toward_payday": False}, {"monthly": "12"}),
    ("pots", {"owed_pence": 1_00, "ends_on": None, "paid_off": True}, {"name": "Renamed"}),
    ("outgoings", {"amount_pence": 50_000}, {"name": "Renamed"}),
    ("outgoings", {"name": "Theirs", "active": False}, {"amount": "12"}),
    ("outgoings", {"owed_pence": 1_00, "paid_off": True}, {"name": "Renamed"}),
    ("outgoings", {"pot_id": "aaaaaaaa", "ends_on": date(2029, 1, 5)}, {"name": "Renamed"}),
    ("outgoings", {"left_pence": 7_00, "left_on": date(2026, 9, 20)}, {"name": "Renamed"}),
    ("outgoings", {"group": "housing"}, {"name": "Renamed"}),
    ("renewals", {"comment": "theirs", "notice_days": 30}, {"kind": "Renamed"}),
    ("renewals", {"rolling": True, "expires_on": None}, {"kind": "Renamed"}),
    ("renewals", {"line_id": None, "company": "Theirs"}, {"comment": "mine"}),
    ("renewals", {"archived": True}, {"comment": "mine"}),
    ("wealth_accounts", {"target_retirement_year": 2060}, {"company": "Renamed"}),
    ("wealth_accounts", {"still_contributing": True, "notes": "x"}, {"company": "Renamed"}),
    ("wealth_accounts", {"assumed_growth_rate": 0.0725}, {"company": "Renamed"}),
]


@pytest.mark.parametrize(("kind", "theirs", "typed"), APART)
def test_saving_an_old_page_keeps_what_someone_else_changed(things, kind, theirs, typed):
    path, action = _pages(reload())[kind]
    page = open_page(things, path)
    save(lambda d: getattr(d, kind)[0].__dict__.update(theirs))
    saved = page.press(action, **typed)
    assert not saved.refused, saved.text
    stored = getattr(reload(), kind)[0]
    assert {k: getattr(stored, k) for k in theirs} == theirs
    [(box, mine)] = typed.items()
    assert open_page(things, path).box(action, box) in (mine, f"{mine}.00")


# The same box changed twice: what theirs shows as, what is typed and what is stored of it.
CLASHES = [
    ("pots", "monthly_pence", 50_000, "Monthly amount is now £500", "monthly", "700", 70_000),
    ("pots", "name", "Theirs", "Name is now Theirs", "name", "Mine", "Mine"),
    ("outgoings", "amount_pence", 50_000, "Amount a month is now £500", "amount", "7", 700),
    (
        "outgoings",
        "ends_on",
        date(2029, 1, 5),
        "End date is now 5 Jan 2029",
        "ends_on",
        "2030-01-05",
        date(2030, 1, 5),
    ),
    ("outgoings", "owed_pence", None, "Total owed is now empty", "owed", "7", 700),
    ("renewals", "comment", "theirs", "Note is now theirs", "comment", "mine", "mine"),
    (
        "wealth_accounts",
        "assumed_growth_rate",
        0.07,
        "Assumed growth % is now 7",
        "assumed_growth_rate",
        "9",
        0.09,
    ),
]


@pytest.mark.parametrize(("kind", "field", "theirs", "says", "box", "typed", "kept"), CLASHES)
def test_the_same_box_changed_twice_asks_first(things, kind, field, theirs, says, box, typed, kept):
    path, action = _pages(reload())[kind]
    page = open_page(things, path)
    save(lambda d: setattr(getattr(d, kind)[0], field, theirs))
    before = reload()
    refused = page.press(action, **{box: typed})
    assert refused.response.status_code == 409
    assert says in refused.text
    assert refused.box(action, box) == typed
    assert reload() == before
    assert not refused.press(action).refused  # told, so it is theirs to replace
    assert getattr(getattr(reload(), kind)[0], field) == kept


def test_a_pot_linked_elsewhere_is_named_when_both_changed_it(things):
    save(lambda d: d.pots.append(Pot(id="bbbbbbbb", name="Other", category="debt")))
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)
    save(lambda d: setattr(d.outgoings[0], "pot_id", "aaaaaaaa"))
    refused = page.press(action, pot_id="bbbbbbbb")
    assert "Savings pot is now Clearing" in refused.text


def test_a_figure_typed_another_way_is_not_a_change(things):
    path, action = _pages(reload())["pots"]
    page = open_page(things, path)
    typed = f"{reload().pots[0].monthly_pence // 100}"
    save(lambda d: setattr(d.pots[0], "monthly_pence", 50_000))
    assert not page.press(action, monthly=typed, name="Renamed").refused
    assert reload().pots[0].monthly_pence == 50_000


def test_both_changing_a_box_to_the_same_thing_is_no_clash(things):
    path, action = _pages(reload())["pots"]
    page = open_page(things, path)
    save(lambda d: setattr(d.pots[0], "monthly_pence", 50_000))
    assert not page.press(action, monthly="500").refused
    assert reload().pots[0].monthly_pence == 50_000


@pytest.mark.parametrize("kind", ["pots", "outgoings", "renewals", "wealth_accounts"])
def test_a_page_refused_for_something_else_shows_the_others_change(things, kind):
    """Or pressing Save again would count the old figure as typed."""
    field, theirs, name = {
        "pots": ("monthly_pence", 50_000, "name"),
        "outgoings": ("active", False, "name"),
        "renewals": ("comment", "theirs", "kind"),
        "wealth_accounts": ("still_contributing", True, "company"),
    }[kind]
    path, action = _pages(reload())[kind]
    page = open_page(things, path)
    save(lambda d: setattr(getattr(d, kind)[0], field, theirs))
    refused = page.press(action, **{name: " "})
    assert refused.refused
    assert not refused.press(action, **{name: "Renamed"}).refused
    assert getattr(getattr(reload(), kind)[0], field) == theirs


def test_what_was_typed_for_money_out_is_not_dropped_when_it_is_money_in_now(things):
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)

    def move(document) -> None:
        line = document.outgoings.pop(0)
        line.owed_pence = line.ends_on = line.left_pence = line.left_on = None
        line.set_group(None)
        document.income.append(line)

    save(move)
    before = reload()
    refused = page.press(action, category="housing")
    assert refused.refused and "Money in now" in refused.text
    assert reload() == before


def test_a_moved_line_keeps_its_new_side_on_an_old_page(things):
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)

    def move(document) -> None:
        line = document.outgoings.pop(0)
        document.income.append(line)

    save(move)
    name = reload().income[-1].id
    assert not page.press(action, name="Renamed").refused
    assert [x.name for x in reload().income if x.id == name] == ["Renamed"]
