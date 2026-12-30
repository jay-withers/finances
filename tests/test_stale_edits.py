"""An edit page left open while someone else changed the same thing."""

from __future__ import annotations

from datetime import date

import pytest
from test_lost_figures import _fixed_today, open_page, reload  # noqa: F401

from finances import store
from finances.api import forms, routes
from finances.model import Document, Line, Pot, Renewal, WealthAccount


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


def test_a_box_the_page_never_had_is_shown_as_stored_when_refused(things):
    """Or the next save would take it as emptied."""
    save(lambda d: d.outgoings[0].set_group("housing"))
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)
    save(lambda d: d.outgoings[0].set_group("debt"))
    before = reload().outgoings[0]
    refused = page.press(action, name=" ")
    assert refused.refused and refused.box(action, "owed") == "5000.00"
    assert not refused.press(action, name=before.name).refused
    assert reload().outgoings[0] == before


def _renewal(things):
    path, action = _pages(reload())["renewals"]
    return open_page(things, path), action


def _roll(document) -> None:
    document.renewals[0].__dict__.update(rolling=True, expires_on=None)


def test_a_date_typed_on_a_renewal_made_rolling_waits_for_it_to_be_unticked(things):
    page, action = _renewal(things)
    save(_roll)
    refused = page.press(action, expires_on="2029-03-04")
    for _ in range(2):
        assert refused.refused and "untick Rolling to use the date" in refused.text
        assert "Save again" not in refused.text
        assert refused.box(action, "expires_on") == "2029-03-04"
        assert reload().renewals[0].rolling
        refused = refused.press(action)
    assert not refused.press(action, untick=("rolling",)).refused
    stored = reload().renewals[0]
    assert (stored.rolling, stored.expires_on) == (False, date(2029, 3, 4))


def test_a_box_both_changed_is_still_named_beside_the_date(things):
    page, action = _renewal(things)
    save(_roll)
    save(lambda d: setattr(d.renewals[0], "company", "Theirs"))
    refused = page.press(action, expires_on="2029-03-04", company="Mine")
    assert "Company is now Theirs" in refused.text and "untick Rolling" in refused.text


def test_ticking_rolling_keeps_no_date_it_opened_with(things):
    page, action = _renewal(things)
    assert not page.press(action, tick=("rolling",)).refused
    assert reload().renewals[0].expires_on is None


def test_ticking_rolling_asks_before_dropping_a_date_someone_else_changed(things):
    page, action = _renewal(things)
    save(lambda d: setattr(d.renewals[0], "expires_on", date(2029, 3, 4)))
    refused = page.press(action, tick=("rolling",))
    assert refused.refused and "Expires is now 4 Mar 2029" in refused.text
    assert not refused.press(action).refused
    assert reload().renewals[0].rolling


def test_a_new_renewal_cant_be_rolling_with_a_date(things):
    path = "/renewals/add"
    page = open_page(things, path)
    refused = page.press(path, kind="Gas", expires_on="2029-03-04", tick=("rolling",))
    assert refused.refused and "untick Rolling to use the date" in refused.text


DEBT_BOXES = [
    ("owed", "6000", "owed_pence", 600_000),
    ("ends_on", "2029-02-03", "ends_on", date(2029, 2, 3)),
    ("left_now", "1000", "left_pence", 100_000),
    ("pot_id", "aaaaaaaa", "pot_id", "aaaaaaaa"),
]


@pytest.mark.parametrize(("box", "typed", "field", "kept"), DEBT_BOXES)
@pytest.mark.parametrize("by_them", [True, False])
def test_a_debt_box_typed_on_a_line_put_in_another_category(
    things, by_them, box, typed, field, kept
):
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)
    if by_them:
        save(lambda d: d.outgoings[0].set_group("housing"))
    before = reload()
    refused = page.press(action, **{box: typed}, **({} if by_them else {"category": "housing"}))
    for _ in range(2):
        assert refused.refused and "is under Housing" in refused.text
        assert refused.box(action, box) == typed
        assert reload() == before
        refused = refused.press(action)
    assert not refused.press(action, category="debt").refused
    line = reload().outgoings[0]
    assert (line.spent_on, getattr(line, field)) == ("debt", kept)


def test_a_debt_box_put_back_lets_the_rest_be_saved(things):
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)
    save(lambda d: d.outgoings[0].set_group("housing"))
    refused = page.press(action, owed="6000", name="Renamed")
    assert not refused.press(action, owed="5000").refused
    line = reload().outgoings[0]
    assert (line.name, line.owed_pence, line.spent_on) == ("Renamed", 500_000, "housing")


@pytest.mark.parametrize("box", ["owed", "ends_on"])
@pytest.mark.parametrize("by_them", [True, False])
def test_a_debt_box_typed_on_a_pot_given_another_purpose(things, by_them, box):
    path, action = _pages(reload())["pots"]
    page = open_page(things, path)
    if by_them:
        save(lambda d: d.pots[0].set_purpose("savings"))
    before = reload()
    typed = {"owed": "6000", "ends_on": "2029-02-03"}[box]
    refused = page.press(action, **{box: typed}, **({} if by_them else {"purpose": "savings"}))
    assert refused.refused and "isn't a debt pot" in refused.text
    assert refused.box(action, box) == typed and reload() == before
    assert not refused.press(action, purpose="debt").refused
    assert reload().pots[0].purpose == "debt" and reload().pots[0] != before.pots[0]


def test_a_debt_box_typed_on_a_pot_linked_since_is_not_hidden(things):
    path, action = _pages(reload())["pots"]
    page = open_page(things, path)
    save(lambda d: setattr(d.outgoings[0], "pot_id", d.pots[0].id))
    before = reload()
    refused = page.press(action, owed="6000")
    assert refused.refused and f"linked to {before.outgoings[0].name}" in refused.text
    assert reload() == before


def test_a_debt_box_typed_when_moving_a_line_already_moved_to_money_in(things):
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)

    def move(document) -> None:
        line = document.outgoings.pop(0)
        line.owed_pence = line.ends_on = line.left_pence = line.left_on = None
        line.set_group(None)
        document.income.append(line)

    save(move)
    refused = page.press(action, side="income", owed="6000")
    assert refused.refused and "Money in now" in refused.text


def test_a_bills_pot_named_like_a_debt_saves_the_debt_boxes_it_shows(things):
    save(lambda d: d.pots.append(Pot(id="bbbbbbbb", name="Credit card", category="bills")))
    path = "/pots/bbbbbbbb/edit"
    page = open_page(things, path)
    saved = page.press(path, owed="6000", ends_on="2029-02-03", tick=("paid_off",))
    assert not saved.refused, saved.text
    pot = reload().pots[-1]
    assert (pot.owed_pence, pot.ends_on, pot.paid_off) == (600_000, date(2029, 2, 3), True)
    refused = open_page(things, path).press(path, name="Broadband", owed="7000")
    assert refused.refused and "isn't a debt pot" in refused.text


def test_a_clash_on_a_box_with_no_place_is_named_too(things):
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)
    save(lambda d: d.outgoings[0].set_group("housing"))
    save(lambda d: setattr(d.outgoings[0], "owed_pence", 700_000))
    refused = page.press(action, owed="6000")
    assert "Total owed is now £7,000." in refused.text and "is under Housing" in refused.text
    assert "Save again" not in refused.text  # it would be refused again


CLEARED = {"owed": "", "ends_on": ""}


def test_clearing_a_debt_while_moving_it_to_another_category_is_saved(things):
    def paid(document) -> None:
        document.outgoings[0].paid_off, document.outgoings[0].pot_id = True, "aaaaaaaa"

    save(paid)
    path, action = _pages(reload())["outgoings"]
    typed = {**CLEARED, "left_now": "", "pot_id": "", "category": "housing"}
    saved = open_page(things, path).press(action, untick=("paid_off",), **typed)
    assert not saved.refused, saved.text
    line = reload().outgoings[0]
    left = (line.owed_pence, line.ends_on, line.left_pence, line.left_on, line.pot_id)
    assert (line.spent_on, line.paid_off, *left) == ("housing", *[None] * 6)


def test_clearing_a_debt_pot_while_giving_it_another_purpose_is_saved(things):
    save(lambda d: setattr(d.pots[0], "paid_off", True))
    path, action = _pages(reload())["pots"]
    typed = {**CLEARED, "purpose": "savings"}
    saved = open_page(things, path).press(action, untick=("paid_off",), **typed)
    assert not saved.refused, saved.text
    pot = reload().pots[0]
    assert (pot.purpose, pot.owed_pence, pot.ends_on, pot.paid_off) == ("savings", *[None] * 3)


def test_paid_off_is_named_when_a_pot_has_no_place_for_it(things):
    path, action = _pages(reload())["pots"]
    page = open_page(things, path)
    refused = page.press(action, purpose="savings", tick=("paid_off",))
    assert "to save Paid off, or" in refused.text


def test_every_box_a_refusal_can_name_has_a_label():
    line, pot, renewal = Line(name="x"), Pot(name="x"), Renewal(kind="x")
    named = (
        {*routes._line_boxes(Document(outgoings=[line]), line, "outgoing", date(2026, 9, 20))}
        | {*routes._pot_boxes(pot), *routes._renewal_boxes(renewal)}
        | {*routes._account_boxes(WealthAccount(company="x"))}
    )
    # A tick or the side has two values, so two people can only change it to the same one.
    never = (forms._TICKS - {"paid_off"}) | {"side"}
    assert (named | routes._OUT_ONLY | routes._DEBT_ONLY) - never <= set(forms._LABELS)


def test_a_paid_off_line_in_another_category_can_let_its_pot_go(things):
    def cleared(document) -> None:
        document.outgoings[0].__dict__.update(paid_off=True, pot_id="aaaaaaaa")
        document.outgoings[0].set_group("housing")

    save(cleared)
    path, action = _pages(reload())["outgoings"]
    page = open_page(things, path)
    assert page.box(action, "pot_id") == "aaaaaaaa" and "Clearing" in page.text
    assert not page.press(action, name="Renamed").refused
    assert reload().outgoings[0].pot_id == "aaaaaaaa"
    assert not open_page(things, path).press(action, pot_id="").refused
    line = reload().outgoings[0]
    assert (line.pot_id, line.paid_off) == (None, True)
    assert "Clearing" not in open_page(things, path).text
