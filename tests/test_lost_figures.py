"""Nothing typed or recorded is lost, using the forms as a browser without JavaScript would."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode

import pytest

from finances import calc, store
from finances.model import (
    Document,
    Line,
    PaydayRun,
    Pot,
    PotEntry,
    Transfer,
    WealthAccount,
    WealthSnapshot,
)

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


@dataclass
class Form:
    action: str
    fields: list[tuple[str, str, bool]] = field(default_factory=list)  # name, value, sent
    actions: list[str] = field(default_factory=list)  # every place a button posts it


class _Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[Form] = []
        self.form: Form | None = None
        self.select: str | None = None
        self.options: list[tuple[str, bool]] = []
        self.text: list[str] = []
        self.silent = False
        # Every button that deletes, and whether it sits in a closed toggle of
        # its own (a second tap) rather than only in a list that opens once.
        self.deletes: list[tuple[str, bool]] = []
        self.choices: list[tuple[str, str]] = []  # each named button's name and value
        self.toggles: list[bool] = []  # each open <details>: starts closed?

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v if v is not None else "" for k, v in attrs}
        if tag in ("style", "script"):
            self.silent = True
        if tag == "details":
            self.toggles.append("open" not in a)
        if tag == "form":
            self.form = Form(a["action"])
            self.forms.append(self.form)
        if self.form is None:
            return
        name = a.get("name", "")
        if tag == "input" and name:
            checkable = a.get("type") in ("checkbox", "radio")
            self.form.fields.append(
                (name, a.get("value", "on" if checkable else ""), not checkable or "checked" in a)
            )
        if tag == "select":
            self.select, self.options = name, []
        if tag == "option":
            self.options.append((a.get("value", ""), "selected" in a))
        if tag == "button":
            action = a.get("formaction", self.form.action)
            self.form.actions.append(action)
            if name:
                self.choices.append((name, a.get("value", "")))
            if action.endswith("/delete"):
                self.deletes.append((action, bool(self.toggles) and self.toggles[-1]))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "script"):
            self.silent = False
        if tag == "details" and self.toggles:
            self.toggles.pop()
        if tag == "select" and self.form is not None and self.select:
            chosen = next((v for v, on in self.options if on), self.options[0][0])
            self.form.fields.append((self.select, chosen, True))
            self.select = None
        if tag == "form":
            self.form = None

    def handle_data(self, data: str) -> None:
        if not self.silent:
            self.text.append(data)


class Screen:
    """A page in a browser with JavaScript off."""

    def __init__(self, client: Any, response: Any) -> None:
        self.client, self.response = client, response
        parser = _Forms()
        parser.feed(response.text)
        self.forms, self.deletes = parser.forms, parser.deletes
        self.choices = parser.choices
        self.text = re.sub(r"\s+", " ", " ".join(parser.text))

    @property
    def refused(self) -> bool:
        return 400 <= self.response.status_code < 500

    def form(self, action: str) -> Form:
        return next(f for f in self.forms if action in (f.action, *f.actions))

    def press(
        self, action: str, *, tick: Any = (), untick: Any = (), choose: str = "", **typed: str
    ) -> Screen:
        """Type into the form holding the button that posts to `action`, press it."""
        fields = self.form(action).fields
        assert set(typed) <= {name for name, _, _ in fields}, "no such box"
        sent = [
            (name, typed.get(name, value))
            for name, value, on in fields
            if (on or name in tick) and name not in untick
        ]
        if choose:
            sent.append(next(c for c in self.choices if c[1] == choose))
        return Screen(
            self.client,
            self.client.post(
                action,
                content=urlencode(sent),
                headers={
                    "content-type": "application/x-www-form-urlencoded",
                    "accept": "text/html,application/xhtml+xml",
                },
            ),
        )

    def box(self, action: str, name: str) -> str | None:
        """What a box holds, or None for an unticked tick box."""
        return next(v if on else None for n, v, on in self.form(action).fields if n == name)


def open_page(client: Any, path: str) -> Screen:
    return Screen(client, client.get(path, headers={"accept": "text/html"}))


def reload() -> Document:
    return store.load()[0]


def pot_id(name: str) -> str:
    return next(p.id for p in reload().pots if p.name == name)


def topped_up(month: str) -> dict[str, int]:
    """What the month's payday put in each pot."""
    document = reload()
    run = document.payday_run_for(month)
    assert run is not None, f"no payday for {month}"
    names = {p.id: p.name for p in document.pots}
    return {names[e.pot_id]: e.amount_pence for e in document.pot_entries if e.id in run.entry_ids}


def record(client: Any, on: str = "2026-09-20", page: str = "/payday", **amounts: str) -> Screen:
    return open_page(client, page).press(
        "/payday/run", on=on, **{f"amount_{pot_id(n)}": v for n, v in amounts.items()}
    )


# --- 1. correcting a payday ---------------------------------------------------


def test_correcting_one_pot_leaves_the_others_as_recorded(client):
    record(client, Holidays="12.34", Car="7")
    record(client, Holidays="20")
    assert topped_up("2026-09") == {"Holidays": 2000, "Car": 700}


def test_a_pot_recorded_as_nothing_stays_at_nothing(client):
    record(client, Holidays="10", Car="0")
    record(client, Holidays="20")
    assert topped_up("2026-09") == {"Holidays": 2000}


def test_a_payday_of_explicit_zeros_can_have_its_date_corrected(client):
    """An explicit 0 is a figure: the page shows it back, so saving works."""
    record(client, Holidays="0", Car="0")
    screen = record(client, on="2026-09-18")
    assert not screen.refused, screen.text
    run = reload().payday_run_for("2026-09")
    assert run is not None
    assert run.run_on == date(2026, 9, 18)


def test_a_payday_of_explicit_zeros_is_not_replaced_unseen(client):
    stale = open_page(client, "/payday")
    record(client, Holidays="0", Car="0")
    stale.press("/payday/run")
    assert topped_up("2026-09") == {}


def test_moving_the_date_onto_a_recorded_month_asks_first(client):
    record(client, on="2026-08-28", page="/payday?on=2026-08-28", Holidays="1", Car="2")
    screen = record(client, on="2026-08-30", Holidays="99")
    assert topped_up("2026-08") == {"Holidays": 100, "Car": 200}
    assert "August" in screen.text
    assert screen.box("/payday/run", f"amount_{pot_id('Holidays')}") == "99"
    # Pressing it again, now the figures are on the page, replaces them.
    assert not screen.press("/payday/run").refused
    assert topped_up("2026-08") == {"Holidays": 9900, "Car": 200}


def test_a_payday_recorded_in_another_tab_is_not_replaced_unseen(client):
    first = open_page(client, "/payday")
    record(client, Holidays="5", Car="6")
    first.press("/payday/run", **{f"amount_{pot_id('Holidays')}": "50"})
    assert topped_up("2026-09") == {"Holidays": 500, "Car": 600}


def test_a_correction_made_in_another_tab_is_not_overwritten_unseen(client):
    record(client, Holidays="5", Car="6")
    stale = open_page(client, "/payday")
    record(client, Car="60")
    stale.press("/payday/run", **{f"amount_{pot_id('Holidays')}": "50"})
    assert topped_up("2026-09")["Car"] == 6000


def test_a_pot_archived_since_keeps_its_recorded_top_up(client):
    record(client, Holidays="5", Car="6")
    document = reload()
    car = next(p for p in document.pots if p.name == "Car")
    car.archived = True
    store.save(document, store.load()[1])
    record(client, Holidays="50")
    assert topped_up("2026-09") == {"Holidays": 5000, "Car": 600}


def test_a_pot_no_longer_topped_up_keeps_its_recorded_top_up(client):
    record(client, Holidays="5", Car="6")
    path = f"/pots/{pot_id('Car')}"
    open_page(client, f"{path}/edit").press(f"{path}/edit", untick=("counts",))
    record(client, Holidays="50")
    assert topped_up("2026-09") == {"Holidays": 5000, "Car": 600}


def test_a_payday_with_every_box_blank_is_refused(client):
    screen = record(client, Holidays="", Car="")
    assert screen.refused
    assert reload().payday_run_for("2026-09") is None


# --- 1b. a recorded payday given a date in another month ----------------------

# The doc's balances before any payday.
HOLIDAYS, CAR = 127_500, -10_000


def balances() -> tuple[int, int]:
    document = reload()
    held = calc.pot_balances(document)
    return held[pot_id("Holidays")], held[pot_id("Car")]


def months() -> list[str]:
    return sorted(r.month for r in reload().payday_runs)


def asked_about_october(client: Any) -> Screen:
    """September's payday (5 and 6) given October's date, and Holidays changed."""
    record(client, Holidays="5", Car="6")
    screen = record(client, on="2026-10-01", Holidays="7")
    assert screen.refused
    return screen


def settle(client: Any, asked: Screen, choice: str) -> tuple[Screen, str]:
    """Where a choice is confirmed, and the button that does it: moving is a
    button on the page, a separate payday a link to a page of its own."""
    if choice == "move":
        return asked, "move"
    link = re.search(r'href="(/payday\?on=[^"]+)"', asked.response.text)
    assert link
    return open_page(client, link[1]), ""


def test_a_new_month_asks_and_changes_nothing_yet(client):
    screen = asked_about_october(client)
    assert months() == ["2026-09"]
    assert balances() == (HOLIDAYS + 500, CAR + 600)
    assert screen.box("/payday/run", "on") == "2026-10-01"
    assert screen.box("/payday/run", f"amount_{pot_id('Holidays')}") == "7"


def test_moving_the_payday_counts_it_once(client):
    assert not asked_about_october(client).press("/payday/run", choose="move").refused
    assert months() == ["2026-10"]
    assert topped_up("2026-10") == {"Holidays": 700, "Car": 600}
    assert balances() == (HOLIDAYS + 700, CAR + 600)


def test_a_separate_payday_leaves_the_first_one_alone(client):
    page, _ = settle(client, asked_about_october(client), "separate")
    assert months() == ["2026-09"], "opening it records nothing"
    assert not page.press("/payday/run").refused
    assert months() == ["2026-09", "2026-10"]
    assert topped_up("2026-09") == {"Holidays": 500, "Car": 600}
    # The usual amounts, not September's one-off ones.
    assert topped_up("2026-10") == {"Holidays": 45_000, "Car": 5_000}
    assert balances() == (HOLIDAYS + 45_500, CAR + 5_600)


@pytest.mark.parametrize("choice", ["move", "separate"])
def test_choosing_twice_counts_once(client, choice):
    screen, button = settle(client, asked_about_october(client), choice)
    screen.press("/payday/run", choose=button)
    after = balances(), months()
    screen.press("/payday/run", choose=button)
    assert (balances(), months()) == after


@pytest.mark.parametrize("choice", ["move", "separate"])
def test_a_choice_never_replaces_the_month_another_tab_recorded(client, choice):
    screen, button = settle(client, asked_about_october(client), choice)
    document = reload()
    entry = PotEntry(
        pot_id=pot_id("Holidays"), on=date(2026, 10, 2), amount_pence=9900, kind="payday"
    )
    document.pot_entries.append(entry)
    document.payday_runs.append(
        PaydayRun(month="2026-10", run_on=date(2026, 10, 2), entry_ids=[entry.id])
    )
    store.save(document, store.load()[1])
    assert screen.press("/payday/run", choose=button).refused
    assert topped_up("2026-10") == {"Holidays": 9900}
    assert topped_up("2026-09") == {"Holidays": 500, "Car": 600}


def test_moving_keeps_a_correction_made_in_another_tab(client):
    screen = asked_about_october(client)
    record(client, Car="60")
    screen.press("/payday/run", choose="move")
    assert [topped_up(m)["Car"] for m in months()] == [6000]


def test_moving_onto_a_recorded_month_never_replaces_it_silently(client):
    record(client, on="2026-08-28", page="/payday?on=2026-08-28", Holidays="1", Car="2")
    record(client, Holidays="5", Car="6")
    screen = record(client, on="2026-08-30", Holidays="7")
    assert screen.refused
    assert topped_up("2026-08") == {"Holidays": 100, "Car": 200}
    assert topped_up("2026-09") == {"Holidays": 500, "Car": 600}


@pytest.mark.parametrize("choice", ["move", "separate"])
def test_putting_the_date_back_before_choosing_is_a_plain_correction(client, choice):
    screen, button = settle(client, asked_about_october(client), choice)
    screen.press("/payday/run", choose=button, on="2026-09-21")
    assert months() == ["2026-09"]
    assert balances() in ((HOLIDAYS + 700, CAR + 600), (HOLIDAYS + 500, CAR + 600))


def test_saving_transfers_while_being_asked_still_asks(client):
    saved = asked_about_october(client).press("/payday/transfers")
    assert saved.box("/payday/run", f"amount_{pot_id('Holidays')}") == "7"
    assert saved.press("/payday/run").refused
    assert months() == ["2026-09"]


# --- 1c. a page left open while a pot changes ---------------------------------


@pytest.mark.parametrize("change", ["archived", "counts"])
def test_an_open_page_puts_nothing_in_a_pot_that_left_payday(client, change):
    document = reload()
    document.pots.append(Pot(name="Gifts", monthly_pence=2500))
    store.save(document, store.load()[1])
    stale = open_page(client, "/payday")
    path = f"/pots/{pot_id('Gifts')}"
    flip: dict[str, Any] = {"tick" if change == "archived" else "untick": (change,)}
    assert not open_page(client, f"{path}/edit").press(f"{path}/edit", **flip).refused
    done = stale.press("/payday/run")
    assert calc.pot_balances(reload())[pot_id("Gifts")] == 0
    # Recorded for the others, or refused: never neither.
    assert done.refused or topped_up("2026-09") == {"Holidays": 45_000, "Car": 5_000}


@pytest.mark.parametrize("change", ["archived", "counts"])
def test_an_open_correction_adds_nothing_to_a_pot_that_left_payday(client, change):
    """The run's own figure stays, but a page opened before can't raise it."""
    document = reload()
    document.pots.append(Pot(name="Gifts", monthly_pence=2500))
    store.save(document, store.load()[1])
    record(client, Gifts="25")
    path = f"/pots/{pot_id('Gifts')}"
    open_page(client, f"{path}/entry").press(f"{path}/entry", amount="25")  # spent, so it is empty
    stale = open_page(client, "/payday")
    flip: dict[str, Any] = {"tick" if change == "archived" else "untick": (change,)}
    assert not open_page(client, f"{path}/edit").press(f"{path}/edit", **flip).refused
    stale.press("/payday/run", **{f"amount_{pot_id('Gifts')}": "50"})
    assert calc.pot_balances(reload())[pot_id("Gifts")] == 0


def test_moving_onto_an_identical_payday_says_so(client):
    """Most months' paydays are the same figures, so this is not a double tap."""
    record(client, on="2026-08-28", Holidays="5", Car="6")
    record(client, on="2026-09-20", Holidays="5", Car="6")
    assert record(client, on="2026-08-28").refused


def test_a_run_stored_with_no_entries_is_not_replaced_unseen(client):
    """What an all-zero payday looked like before zeros were kept."""
    stale = open_page(client, "/payday")
    document = reload()
    document.payday_runs.append(PaydayRun(month="2026-09", run_on=date(2026, 9, 18)))
    store.save(document, store.load()[1])
    assert stale.press("/payday/run").refused
    assert balances() == (HOLIDAYS, CAR)


# --- 2. valuations ------------------------------------------------------------


def value(client: Any, company: str, **typed: str) -> Screen:
    account = next(a for a in reload().wealth_accounts if a.company == company)
    return open_page(client, f"/wealth/{account.id}/snapshot").press(
        f"/wealth/{account.id}/snapshot", **typed
    )


def snapshots(company: str) -> list[WealthSnapshot]:
    document = reload()
    account = next(a for a in document.wealth_accounts if a.company == company)
    return document.snapshots_for(account.id)


@pytest.mark.parametrize("projection", ["", "1234"])
def test_a_valuation_with_no_value_is_refused_for_a_valued_account(client, projection):
    screen = value(client, "A Pension", current="", projection=projection, as_of="2026-09-19")
    assert screen.refused, "saved with no value, so the total leaves it out"
    assert len(snapshots("A Pension")) == 1
    action = next(f.action for f in screen.forms if f.action.endswith("/snapshot"))
    assert screen.box(action, "as_of") == "2026-09-19"
    assert screen.box(action, "projection") == projection


def test_a_pension_worth_nothing_can_say_so(client):
    assert not value(client, "A Pension", current="0").refused
    assert snapshots("A Pension")[0].current_pence == 0


def test_an_income_only_pension_still_takes_a_valuation(client):
    assert not value(client, "Army", current="", projection="9000").refused
    assert snapshots("Army")[0].yearly_projection_pence == 900_000


@pytest.mark.parametrize("typed", [{"current": "-5"}, {"projection": "-5"}])
def test_a_valuation_cannot_be_negative(client, typed):
    assert value(client, "A Pension", **typed).refused
    assert len(snapshots("A Pension")) == 1


def test_a_valuation_is_dated_today_at_the_latest(client):
    """By the server's clock, which is UTC: just after midnight in summer the
    household is already on the next day, so one more is allowed."""
    assert value(client, "A Pension", as_of="2026-09-22", current="5").refused
    assert not value(client, "A Pension", as_of="2026-09-21", current="5").refused
    assert not value(client, "A Pension", as_of="2026-09-20", current="5").refused


def test_an_older_valuation_needs_only_the_figures_there_are(client):
    added = value(client, "A Pension", as_of="2025-01-01", current="", projection="1000")
    assert not added.refused, added.text
    assert "£23,679" in open_page(client, "/").text
    blank = value(client, "A Pension", as_of="2025-01-02", current="", projection="")
    assert blank.refused


def test_deleting_the_newest_valuation_falls_back_on_one_with_a_value(client):
    """A partial older one can become the newest, which the totals read."""
    value(client, "A Pension", as_of="2026-05-01", current="30000", projection="")
    value(client, "A Pension", as_of="2026-04-30", current="", projection="1000")
    newest = snapshots("A Pension")[0]
    account = newest.account_id
    open_page(client, f"/wealth/{account}/history").press(
        f"/wealth/{account}/snapshot/{newest.id}/delete"
    )
    assert "£23,679" in open_page(client, "/").text


def test_a_second_valuation_on_the_latest_day_needs_every_figure(client):
    """The later of two on one day is the one the totals read."""
    assert value(client, "A Pension", as_of="2026-04-29", current="", projection="1").refused


# --- 3. deletes ---------------------------------------------------------------


def test_no_delete_is_one_tap(client):
    document = reload()
    pot, line, renewal = document.pots[0], document.outgoings[0], document.renewals[0]
    # Only an archived one offers its delete.
    document.wealth_accounts[0].archived = renewal.archived = True
    store.save(document, store.load()[1])
    seen = 0
    for path in (
        "/payday",
        f"/wealth/{document.wealth_accounts[0].id}/history",
        f"/wealth/{document.wealth_accounts[0].id}",
        f"/pots/{pot.id}/ledger",
        f"/monthly/{line.id}",
        f"/renewals/{renewal.id}",
    ):
        for action, behind_a_toggle in open_page(client, path).deletes:
            seen += 1
            assert behind_a_toggle, f"{path}: {action} deletes on one tap"
    assert seen >= 8


# --- 4. payday's parts --------------------------------------------------------


def _unsaved(client: Any) -> tuple[Screen, dict[str, str], str]:
    document = reload()
    bills = next(t for t in document.transfers if t.label == "Bills account")
    salary = next(i for i in document.income if i.name == "Salary")
    typed = {
        f"amount_{pot_id('Holidays')}": "12.34",
        f"transfer_{bills.id}": "1111",
        f"note_{bills.id}": "standing order",
        "on": "2026-09-19",
        "label": "ISA",
        "amount": "25",
    }
    return open_page(client, "/payday"), typed, f"funds_{salary.id}"


@pytest.mark.parametrize("button", ["/payday/income", "/payday/transfers", "/payday/transfers/add"])
def test_saving_one_part_of_payday_keeps_what_is_typed_in_the_others(client, button):
    screen, typed, salary = _unsaved(client)
    saved = screen.press(button, untick=(salary,), **typed)
    assert not saved.refused, saved.text
    # The new transfer is added by any of the buttons, so it isn't lost either.
    assert [t.amount_pence for t in reload().transfers if t.label == "ISA"] == [2500]
    del typed["label"], typed["amount"]
    for name, want in typed.items():
        shown = saved.box(button, name)
        assert shown in (want, f"{want}.00"), name
    assert saved.box(button, salary) is None


def test_deleting_a_transfer_keeps_what_is_typed_elsewhere(client):
    screen, typed, salary = _unsaved(client)
    current = next(t for t in reload().transfers if t.label == "Current")
    saved = screen.press(f"/payday/transfers/{current.id}/delete", untick=(salary,), **typed)
    assert "Current" not in [t.label for t in reload().transfers]
    assert saved.box("/payday/run", f"amount_{pot_id('Holidays')}") == "12.34"
    assert saved.box("/payday/run", "on") == "2026-09-19"
    assert saved.box("/payday/run", salary) is None


def test_recording_payday_does_not_drop_unsaved_transfers_or_money_in(client):
    """Recording leaves the page, so anything typed in the other parts is
    either saved with it or still there to save."""
    screen, typed, salary = _unsaved(client)
    del typed["label"], typed["amount"]
    after = screen.press("/payday/run", untick=(salary,), **typed)
    assert topped_up("2026-09")["Holidays"] == 1234
    bills = next(t for t in reload().transfers if t.label == "Bills account")
    income = next(i for i in reload().income if i.name == "Salary")
    if after.response.url.path.startswith("/payday"):
        assert after.box("/payday/run", f"transfer_{bills.id}") == "1111"
    else:
        assert bills.amount_pence == 111_100
        assert bills.note == "standing order"
        assert not income.funds_payday


def test_a_stale_payday_page_does_not_undo_transfers_changed_elsewhere(client):
    stale = open_page(client, "/payday")
    bills = next(t for t in reload().transfers if t.label == "Bills account")
    current = next(t for t in reload().transfers if t.label == "Current")
    open_page(client, "/payday").press("/payday/transfers", **{f"transfer_{bills.id}": "1500"})
    stale.press("/payday/transfers", **{f"note_{current.id}": "spends"})
    stored = {t.label: t for t in reload().transfers}
    assert stored["Bills account"].amount_pence == 150_000
    assert stored["Current"].note == "spends"


@pytest.mark.xfail(reason="a follow-up: pot and line edits save every box, changed or not")
@pytest.mark.parametrize(
    ("start", "box", "changed", "other", "read"),
    [
        ("/pots/POT", "monthly", "500", "name", lambda d: d.pots[0].monthly_pence),
        ("/monthly/LINE", "amount", "500", "name", lambda d: d.outgoings[0].amount_pence),
    ],
)
def test_a_stale_edit_page_does_not_overwrite_a_figure_changed_elsewhere(
    client, start, box, changed, other, read
):
    path = _ids(start)
    stale = open_page(client, path)
    open_page(client, f"{path}/edit").press(f"{path}/edit", **{box: changed})
    stale.press(f"{path}/edit", **{other: "Renamed"})
    assert read(reload()) == 50_000


# --- 5. archiving -------------------------------------------------------------


def test_a_pot_that_holds_money_cannot_be_archived_out_of_the_totals(client):
    path = f"/pots/{pot_id('Holidays')}"
    open_page(client, f"{path}/edit").press(f"{path}/edit", tick=("archived",))
    for page in ("/", "/pots", "/insights/balance"):
        assert "£7,475" in open_page(client, page).text, page


def test_the_savings_totals_agree_for_a_pot_archived_before(client):
    document = reload()
    document.pots[0].archived = True
    store.save(document, store.load()[1])
    for page in ("/", "/pots", "/insights/balance"):
        assert "£7,475" in open_page(client, page).text, page


# --- 6. clearing a transfer ---------------------------------------------------


def test_a_cleared_transfer_amount_can_be_put_back(client):
    bills = next(t for t in reload().transfers if t.label == "Bills account")
    name = f"transfer_{bills.id}"
    cleared = open_page(client, "/payday").press("/payday/transfers", **{name: ""})
    assert not cleared.refused
    open_page(client, "/payday").press("/payday/transfers", **{name: "1100"})
    restored = next(t for t in reload().transfers if t.label == "Bills account")
    assert restored.amount_pence == 110_000


def test_an_explicit_zero_transfer_is_not_the_remainder(client):
    bills = next(t for t in reload().transfers if t.label == "Bills account")
    name = f"transfer_{bills.id}"
    open_page(client, "/payday").press("/payday/transfers", **{name: "0"})
    assert next(t for t in reload().transfers if t.id == bills.id).amount_pence == 0
    shown = open_page(client, "/payday").box("/payday/transfers", name)
    assert shown is not None
    assert float(shown) == 0


# --- 7 and 8. wrong input -----------------------------------------------------

SPACES = ["   ", "\t", "\u00a0\u2003"]

# The form, what is typed into it, and what the refusal leaves unchanged.
BAD: list[tuple[str, str, dict[str, str]]] = [
    ("/pots/add", "/pots/add", {"name": " ", "monthly": "5"}),
    ("/pots/add", "/pots/add", {"name": "New", "monthly": "-5"}),
    ("/pots/add", "/pots/add", {"name": "New", "monthly": "five"}),
    ("/pots/POT/edit", "/pots/POT/edit", {"name": " "}),
    ("/pots/POT/edit", "/pots/POT/edit", {"monthly": "-1"}),
    ("/pots/POT/entry", "/pots/POT/entry", {"amount": "", "note": "lunch"}),
    ("/pots/POT/entry", "/pots/POT/entry", {"amount": "5", "on": "0026-01-05", "note": "lunch"}),
    ("/pots/POT/entry", "/pots/POT/entry", {"amount": "5", "on": "", "note": "lunch"}),
    ("/pots/POT/entry", "/pots/POT/entry", {"amount": "abc", "note": "lunch"}),
    ("/monthly/add", "/monthly/add", {"name": " ", "amount": "5"}),
    ("/monthly/LINE", "/monthly/LINE/edit", {"name": " "}),
    ("/monthly/LINE", "/monthly/LINE/edit", {"amount": "-5"}),
    ("/monthly/LINE", "/monthly/LINE/edit", {"amount": ""}),
    ("/renewals/add", "/renewals/add", {"kind": " ", "expires_on": "2027-01-01"}),
    ("/renewals/add", "/renewals/add", {"kind": "MOT", "expires_on": "0026-01-01"}),
    ("/renewals/RENEWAL", "/renewals/RENEWAL", {"kind": " "}),
    ("/renewals/RENEWAL", "/renewals/RENEWAL", {"expires_on": "0026-01-01"}),
    ("/renewals/RENEWAL", "/renewals/RENEWAL", {"notice_days": "-5"}),
    ("/wealth/add", "/wealth/accounts/add", {"company": " "}),
    ("/wealth/ACCOUNT/edit", "/wealth/accounts/ACCOUNT", {"company": " "}),
    ("/wealth/ACCOUNT/edit", "/wealth/accounts/ACCOUNT", {"target_retirement_year": "48"}),
    ("/wealth/ACCOUNT/edit", "/wealth/accounts/ACCOUNT", {"target_retirement_year": "soon"}),
    ("/wealth/ACCOUNT/edit", "/wealth/accounts/ACCOUNT", {"assumed_growth_rate": "lots"}),
    (
        "/wealth/ACCOUNT/snapshot",
        "/wealth/ACCOUNT/snapshot",
        {"current": "5", "as_of": "0026-01-01"},
    ),
    ("/wealth/ACCOUNT/snapshot", "/wealth/ACCOUNT/snapshot", {"current": "-5"}),
    ("/payday", "/payday/run", {"on": "0026-01-01"}),
    ("/payday", "/payday/transfers", {"label_TRANSFER": " "}),
    ("/payday", "/payday/transfers", {"transfer_TRANSFER": "-5"}),
    ("/payday", "/payday/transfers/add", {"label": " ", "amount": "5"}),
    ("/payday", "/payday/transfers/add", {"label": "ISA", "amount": "-5"}),
]


def _ids(text: str) -> str:
    document = reload()
    for word, found in (
        ("POT", document.pots[0].id),
        ("LINE", document.outgoings[0].id),
        ("RENEWAL", document.renewals[0].id),
        ("ACCOUNT", document.wealth_accounts[0].id),
        ("TRANSFER", document.transfers[1].id),
    ):
        text = text.replace(word, found)
    return text


@pytest.mark.parametrize(("path", "action", "typed"), BAD)
def test_wrong_input_is_refused_with_what_was_typed_kept(client, path, action, typed):
    action = _ids(action)
    typed = {_ids(name): value for name, value in typed.items()}
    before = reload().to_json()
    screen = open_page(client, _ids(path))
    was = set(re.findall(r"[^.!?]+[.!?]", screen.text))
    refused = screen.press(action, **typed)
    assert refused.refused, refused.response.status_code
    assert refused.response.headers["content-type"].startswith("text/html")
    assert reload().to_json() == before
    for name, shown in typed.items():
        assert refused.box(action, name) == shown
    assert set(re.findall(r"[^.!?]+[.!?]", refused.text)) - was, "no reason given"


@pytest.mark.parametrize("spaces", SPACES)
def test_a_name_of_only_spaces_is_refused(client, spaces):
    before = reload().to_json()
    assert open_page(client, "/pots/add").press("/pots/add", name=spaces, monthly="1").refused
    assert open_page(client, "/wealth/add").press("/wealth/accounts/add", company=spaces).refused
    assert reload().to_json() == before


def test_a_name_keeps_its_unicode(client):
    open_page(client, "/pots/add").press("/pots/add", name="Été ☀ <b>", monthly="0")
    assert pot_id("Été ☀ <b>")


@pytest.mark.parametrize(
    "path",
    [
        "/pots/add",
        "/pots/nope/edit",
        "/pots/nope/entry",
        "/monthly/add",
        "/monthly/nope/edit",
        "/monthly/nope/delete",
        "/renewals/add",
        "/renewals/nope",
        "/wealth/accounts/add",
        "/wealth/nope/snapshot",
        "/wealth/accounts/nope/delete",
        "/payday/run",
        "/payday/transfers/nope/delete",
    ],
)
def test_a_refused_post_is_a_page_with_a_way_back(client, path):
    response = client.post(path, headers={"accept": "text/html"})
    assert response.status_code < 500
    assert response.headers["content-type"].startswith("text/html")
    assert '{"detail"' not in response.text
    assert 'href="/' in response.text


# --- stored oddities ----------------------------------------------------------


def test_a_document_with_every_odd_value_still_loads_and_saves(client):
    document = reload()
    document.outgoings.append(Line(name="   ", amount_pence=-500))
    document.transfers.append(Transfer(label="  ", amount_pence=-500))
    document.pots.append(Pot(name=" "))
    document.pot_entries.append(
        PotEntry(pot_id=document.pots[0].id, on=date(26, 1, 5), amount_pence=100)
    )
    odd = WealthAccount(company=" ", target_retirement_year=48, assumed_growth_rate=0.05)
    document.wealth_accounts.append(odd)
    document.wealth_snapshots.append(
        WealthSnapshot(account_id=odd.id, as_of=date(26, 1, 1), current_pence=1000)
    )
    document.renewals[0].expires_on = date(26, 1, 1)
    document.payday_runs.append(PaydayRun(month="0026-01", run_on=date(26, 1, 5)))
    store.save(document, store.load()[1])
    for path in (
        "/",
        "/today",
        "/payday",
        "/pots",
        "/monthly",
        "/renewals",
        "/wealth",
        "/insights",
    ):
        assert open_page(client, path).response.status_code == 200, path
    for path in (f"/pots/{document.pots[0].id}", f"/renewals/{document.renewals[0].id}"):
        assert open_page(client, path).response.status_code == 200, path
    # An odd value the user didn't touch doesn't stop an unrelated save.
    saved = record(client, Holidays="5", Car="6")
    assert not saved.refused, saved.text
    assert topped_up("2026-09")["Holidays"] == 500
