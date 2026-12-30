"""The walkthrough's fixes 5 to 10, tested from the request alone: two people's edits, debt
details, corrected valuations, pension history, entries dated ahead and paid-off debts."""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from test_lost_figures import Screen, open_page, pot_id, reload

from finances import digest, mcp, store
from finances.model import Document, Line, PaydayRun, Pot, PotEntry, WealthAccount

TODAY = date(2026, 9, 20)
LINE, FUND = "aaaaaaaa", "bbbbbbbb"
EDIT = f"/monthly/{LINE}/edit"


@pytest.fixture(autouse=True)
def clock(monkeypatch) -> Callable[[date], None]:
    def on(day: date) -> None:
        monkeypatch.setattr("finances.api.routes._today", lambda: day)
        monkeypatch.setattr(mcp, "_today", lambda: day)

    on(TODAY)
    return on


def save(change: Callable[[Document], Any]) -> None:
    document, generation = store.load()
    change(document)
    store.save(document, generation)


def clean(text: str) -> str:
    return text.replace("\u2060", "")


def see(client: Any, path: str) -> str:
    return clean(open_page(client, path).text)


# --- 5: two people, the same page ---------------------------------------------


@pytest.fixture
def home(client):
    """A debt line with every box filled, a debt pot, a full renewal and a pension."""

    def fill(d: Document) -> None:
        d.pots.append(Pot(id="cccccccc", name="Clearing", category="debt", monthly_pence=10_000))
        d.outgoings.append(
            Line(
                id=LINE,
                name="Car loan",
                amount_pence=20_000,
                group="debt",
                category="debt",
                debt=True,
                owed_pence=500_000,
                ends_on=date(2028, 1, 5),
            )
        )
        pot = d.pots[0]
        pot.set_purpose("debt")
        pot.owed_pence, pot.ends_on = 900_000, date(2027, 5, 1)
        r = d.renewals[0]
        r.company, r.comment, r.notice_days = "Acme", "by phone", 10
        a = d.wealth_accounts[0]
        a.notes, a.target_retirement_year, a.assumed_growth_rate = "old scheme", 2050, 0.05

    save(fill)
    return client


def pages() -> dict[str, tuple[str, str]]:
    d = reload()
    pot, renewal, account = d.pots[0].id, d.renewals[0].id, d.wealth_accounts[0].id
    return {
        "line": (f"/monthly/{LINE}", EDIT),
        "pot": (f"/pots/{pot}/edit", f"/pots/{pot}/edit"),
        "renewal": (f"/renewals/{renewal}", f"/renewals/{renewal}"),
        "pension": (f"/wealth/{account}/edit", f"/wealth/accounts/{account}"),
    }


# For each page, every box and two different things to type in it.
BOXES: dict[str, dict[str, tuple[str, str]]] = {
    "line": {
        "name": ("Hers", "His"),
        "amount": ("210", "220.50"),
        "category": ("housing", "transport"),
        "owed": ("6000", ""),
        "ends_on": ("2029-02-03", "2030-03-04"),
        "left_now": ("1000", "2000"),
        "pot_id": ("cccccccc", ""),
    },
    "pot": {
        "name": ("Hers", "His"),
        "monthly": ("210", "0"),
        "purpose": ("bills", "savings"),
        "owed": ("6000", "7000"),
        "ends_on": ("2029-02-03", "2030-03-04"),
    },
    "renewal": {
        "kind": ("Hers", "His"),
        "company": ("Hers Ltd", ""),
        "expires_on": ("2028-02-03", "2029-03-04"),
        "notice_days": ("0", "99"),
        "comment": ("hers & <b>co</b>", "\u00e9\u20ac \U0001f697"),
    },
    "pension": {
        "company": ("Hers", "His"),
        "target_retirement_year": ("2055", "2060"),
        "assumed_growth_rate": ("0", "7.25"),
        "notes": ("hers", ""),
    },
}
TICKS = {
    "line": ("active", "paid_off"),
    "pot": ("counts", "paid_off"),
    "renewal": ("rolling",),
    "pension": ("still_contributing",),
}


def boxes_of(client: Any, kind: str) -> dict[str, str | None]:
    """What the page shows now, box by box."""
    path, action = pages()[kind]
    return {
        name: (value if sent else None)
        for name, value, sent in open_page(client, path).form(action).fields
        if name not in ("loaded",)
    }


PAIRS = [
    (kind, a, b)
    for kind, boxes in BOXES.items()
    for a, b in itertools.permutations(boxes, 2)
    # A category or purpose that isn't debt takes the debt boxes off the page.
    if not {"category", "purpose"} & {a, b}
]


@pytest.mark.parametrize(("kind", "hers", "his"), PAIRS)
def test_two_peoples_edits_to_different_boxes_both_survive(home, kind, hers, his):
    path, action = pages()[kind]
    first, second = open_page(home, path), open_page(home, path)
    before = boxes_of(home, kind)
    assert not first.press(action, **{hers: BOXES[kind][hers][0]}).refused
    after_hers = boxes_of(home, kind)
    saved = second.press(action, **{his: BOXES[kind][his][1]})
    assert not saved.refused, saved.text
    now = boxes_of(home, kind)
    assert now[hers] == after_hers[hers] != before[hers]
    others = set(now) - {hers, his, "left_now"}
    assert {k: now[k] for k in others} == {k: before[k] for k in others}


@pytest.mark.parametrize(
    ("kind", "tick", "box"),
    [(kind, tick, box) for kind in TICKS for tick in TICKS[kind] for box in ("name", "k")],
)
def test_a_tick_and_a_box_changed_at_once_both_survive(home, kind, tick, box):
    path, action = pages()[kind]
    typed = {"line": "name", "pot": "name", "renewal": "kind", "pension": "company"}[kind]
    first, second = open_page(home, path), open_page(home, path)
    was = boxes_of(home, kind)[tick]
    how: dict[str, Any] = {"tick" if was is None else "untick": (tick,)}
    if box == "k":  # the one ticking is the one with the old page
        first, second = second, first
        assert not first.press(action, **{typed: "Hers"}).refused
        assert not second.press(action, **how).refused
    else:
        assert not first.press(action, **how).refused
        assert not second.press(action, **{typed: "Hers"}).refused
    now = boxes_of(home, kind)
    assert (now[tick] is None) != (was is None)
    assert now[typed] == "Hers"


@pytest.mark.parametrize(
    ("kind", "box"), [(kind, box) for kind in BOXES for box in BOXES[kind] if box != "pot_id"]
)
def test_a_clash_on_one_box_is_never_settled_silently(home, kind, box):
    path, action = pages()[kind]
    first, second = open_page(home, path), open_page(home, path)
    hers, his = BOXES[kind][box]
    assert not first.press(action, **{box: hers}).refused
    before = reload()
    clash = second.press(action, **{box: his})
    assert clash.refused, clash.text
    assert reload() == before
    # What he typed is still there, and a third change since is asked about again.
    assert dict((n, v) for n, v, s in clash.form(action).fields if s)[box] == his


def test_a_date_typed_while_someone_ticks_rolling_is_not_dropped_silently(home):
    path, action = pages()["renewal"]
    first, second = open_page(home, path), open_page(home, path)
    assert not first.press(action, tick=("rolling",)).refused
    saved = second.press(action, expires_on="2029-03-04")
    assert saved.refused or reload().renewals[0].expires_on == date(2029, 3, 4), (
        "his date is gone and nothing said so"
    )


@pytest.mark.parametrize(
    ("box", "typed", "field", "kept"),
    [
        ("owed", "6000", "owed_pence", 600_000),
        ("ends_on", "2029-02-03", "ends_on", date(2029, 2, 3)),
        ("left_now", "1000", "left_pence", 100_000),
        ("pot_id", "cccccccc", "pot_id", "cccccccc"),
    ],
)
def test_a_debt_box_typed_while_someone_changes_the_category_is_not_dropped_silently(
    home, box, typed, field, kept
):
    path, action = pages()["line"]
    save(lambda d: setattr(d.outgoings[-1], "name", "Thing"))
    first, second = open_page(home, path), open_page(home, path)
    assert not first.press(action, category="housing").refused
    saved = second.press(action, **{box: typed})
    assert saved.refused or getattr(reload().outgoings[-1], field) == kept


def test_a_third_change_after_the_question_is_asked_about_too(home):
    path, action = pages()["line"]
    first, second = open_page(home, path), open_page(home, path)
    first.press(action, amount="210")
    asked = second.press(action, amount="220")
    assert asked.refused
    assert not open_page(home, path).press(action, amount="230").refused
    again = asked.press(action)
    assert again.refused and "\u00a3230" in again.text
    assert reload().outgoings[-1].amount_pence == 23_000
    assert not again.press(action).refused
    assert reload().outgoings[-1].amount_pence == 22_000


def test_a_clash_on_one_box_does_not_lose_the_other_changes(home):
    path, action = pages()["renewal"]
    first, second = open_page(home, path), open_page(home, path)
    first.press(action, company="Hers", comment="hers too")
    asked = second.press(action, company="His", notice_days="42")
    assert asked.refused
    assert not asked.press(action).refused
    r = reload().renewals[0]
    assert (r.company, r.comment, r.notice_days) == ("His", "hers too", 42)


@pytest.mark.parametrize("kind", ["renewal", "pension"])
def test_archiving_from_an_old_page_keeps_the_other_persons_change(home, kind):
    path, action = pages()[kind]
    box = {"renewal": "comment", "pension": "notes"}[kind]
    first, second = open_page(home, path), open_page(home, path)
    first.press(action, **{box: "hers"})
    assert not second.press(action, choose="1").refused
    d = reload()
    thing: Any = d.renewals[0] if kind == "renewal" else d.wealth_accounts[0]
    assert thing.archived
    assert (thing.comment if kind == "renewal" else thing.notes) == "hers"


@pytest.mark.parametrize("kind", ["line", "pot", "renewal", "pension"])
@pytest.mark.parametrize("loaded", ["", "[]", "{", "null", "7", '{"name": 7}', '{"amount": null}'])
def test_a_garbled_page_never_breaks_and_never_blanks(home, kind, loaded):
    path, action = pages()[kind]
    before = boxes_of(home, kind)
    answer = open_page(home, path).press(action, loaded=loaded)
    assert answer.response.status_code < 500
    assert boxes_of(home, kind) == before


# --- 6: a debt moved to Money in ----------------------------------------------


def test_a_debt_moved_to_money_in_and_back_keeps_or_names_its_details(home):
    page = open_page(home, f"/monthly/{LINE}")
    before = reload()
    asked = page.press(EDIT, side="income")
    assert asked.refused and reload() == before
    for named in ("\u00a35,000", "5 Jan 2028"):
        assert named in asked.text
    # Put back to Money out: nothing is lost.
    assert not asked.press(EDIT, side="outgoing").refused
    assert reload().outgoings == before.outgoings


@pytest.mark.parametrize("category", ["housing", "guess"])
def test_a_debt_put_in_another_category_and_back_keeps_or_names_its_details(home, category):
    path = f"/monthly/{LINE}"
    details = {"pot_id": "cccccccc", "left_pence": 300_000, "left_on": TODAY}
    save(lambda d: d.outgoings[-1].__dict__.update(name="Thing", **details))
    before = reload().outgoings[-1]
    page = open_page(home, path)
    moved = page.press(EDIT, category=category)
    if moved.refused:
        assert "\u00a35,000" in moved.text
        return
    assert not open_page(home, path).press(EDIT, category="debt").refused
    assert reload().outgoings[-1] == before


def test_a_debt_pot_given_another_purpose_and_back_keeps_or_names_its_details(home):
    path, action = pages()["pot"]
    moved = open_page(home, path).press(action, purpose="savings")
    if moved.refused:
        assert "\u00a39,000" in moved.text
        return
    assert not open_page(home, path).press(action, purpose="debt").refused
    assert (reload().pots[0].owed_pence, reload().pots[0].ends_on) == (900_000, date(2027, 5, 1))


@pytest.mark.parametrize(
    "detail",
    [
        {"owed_pence": 100},
        {"ends_on": date(2028, 1, 5)},
        {"left_pence": 0, "left_on": TODAY},
        {"paid_off": True},
        {"pot_id": "cccccccc"},
    ],
)
def test_each_debt_detail_alone_is_asked_about(home, detail):
    def only(d: Document) -> None:
        line = d.outgoings[-1]
        line.owed_pence = line.ends_on = None
        line.__dict__.update(detail)

    save(only)
    before = reload()
    assert open_page(home, f"/monthly/{LINE}").press(EDIT, side="income").refused
    assert reload() == before


# --- 7 and 8: a mistyped valuation, and the history --------------------------

VALUES = [
    (date(2025, 1, 10), "10000", "390"),
    (date(2025, 9, 19), "10500", "400"),
    (date(2026, 6, 1), "11000", "420"),
    (date(2026, 9, 19), "11400", "450"),
]


@pytest.fixture
def fund(client):
    save(
        lambda d: d.wealth_accounts.append(
            WealthAccount(id=FUND, company="Fund", target_retirement_year=2036)
        )
    )
    return client


def value(client: Any, on: date, current: str, projection: str = "") -> None:
    done = open_page(client, f"/wealth/{FUND}/snapshot").press(
        f"/wealth/{FUND}/snapshot", as_of=on.isoformat(), current=current, projection=projection
    )
    assert not done.refused, done.text


def undo(client: Any, on: date, pence: int | None = None) -> None:
    snapshot = next(
        s
        for s in reload().wealth_snapshots
        if s.account_id == FUND and s.as_of == on and pence in (None, s.current_pence)
    )
    client.post(f"/wealth/{FUND}/snapshot/{snapshot.id}/delete")


def every_figure(client: Any) -> dict[str, Any]:
    """Every place a figure from the valuations is shown."""
    page = json.loads(mcp.pensions())
    account = next(a for a in page["wealth_accounts"] if a["id"] == FUND)
    email = digest.compose(reload(), TODAY)
    return {
        "account": see(client, f"/wealth/{FUND}"),
        "pensions": see(client, "/wealth"),
        "history": see(client, f"/wealth/{FUND}/history"),
        "home": see(client, "/"),
        "today": re.sub(r"Last 7 days.*", "", see(client, "/today")),
        "mcp": {k: v for k, v in account.items() if k != "id"},
        "mcp totals": {k: v for k, v in page.items() if k.endswith("_pence")},
        "mcp rows": [
            {k: v for k, v in s.items() if k != "id"}
            for s in page["wealth_snapshots"]
            if s["account_id"] == FUND
        ],
        "email": clean(email.text),
    }


@pytest.fixture
def right_first_time(fund) -> dict[str, Any]:
    for v in VALUES:
        value(fund, *v)
    shown = every_figure(fund)

    def forget(d: Document) -> None:
        d.wealth_snapshots = [s for s in d.wealth_snapshots if s.account_id != FUND]

    save(forget)
    return shown


@pytest.mark.parametrize("wrong", range(4))
@pytest.mark.parametrize("stored_growth", [False, True])
@pytest.mark.parametrize("delete_first", [False, True])
def test_a_corrected_valuation_gives_what_right_first_time_would(
    fund, right_first_time, wrong, stored_growth, delete_first
):
    for i, (on, current, projection) in enumerate(VALUES):
        value(fund, on, "1050" if i == wrong else current, projection)
        if stored_growth:  # what an older release wrote with each valuation
            store_growth(on)
    on, current, projection = VALUES[wrong]
    if delete_first:
        undo(fund, on)
        value(fund, on, current, projection)
    else:
        value(fund, on, current, projection)
        undo(fund, on, 105_000)
    assert every_figure(fund) == right_first_time


def store_growth(on: date) -> None:
    """The growth an older release worked out and stored with a valuation."""

    def add(d: Document) -> None:
        history = d.snapshots_for(FUND)
        newest = next(s for s in history if s.as_of == on)
        before = [s for s in history if s.as_of < on and s.current_pence]
        if before and newest.current_pence:
            old = before[0]
            days = (on - old.as_of).days
            newest.year_growth = (newest.current_pence / (old.current_pence or 1)) ** (
                365.25 / days
            ) - 1

    save(add)


@pytest.mark.parametrize("order", list(itertools.permutations(range(4))))
def test_valuations_entered_in_any_order_give_the_same(fund, right_first_time, order):
    for i in order:
        value(fund, *VALUES[i])
    assert every_figure(fund) == right_first_time


def test_growth_left_over_from_a_mistake_an_older_release_corrected_never_comes_back(fund):
    """It worked growth out once, as each valuation was recorded. So correcting the first
    left the mistyped one's growth stored beside the next, and deleting the first now
    must not bring that back as if it had been typed in the spreadsheet."""
    first, second = date(2025, 9, 19), date(2026, 9, 19)
    value(fund, first, "1050")
    value(fund, second, "11000")
    store_growth(second)
    save(lambda d: d.wealth_snapshots.pop(-2))  # deleted by the older release
    value(fund, first, "10500")
    assert "Year growth 4.7" in see(fund, f"/wealth/{FUND}")
    undo(fund, first)
    assert "Year growth" not in see(fund, f"/wealth/{FUND}")
    assert json.loads(mcp.pensions())["retirement_estimate_total_pence"] == 0


def test_a_valuation_typed_again_the_same_day_without_deleting_is_the_one_used(
    fund, right_first_time
):
    for i, (on, current, projection) in enumerate(VALUES):
        value(fund, on, "1050" if i in (1, 3) else current, projection)
    for i in (3, 1):
        value(fund, *VALUES[i])
    now = every_figure(fund)
    for shown in (now, right_first_time):  # the activity lists both, rightly
        shown["email"] = re.sub(r"(?s)Last 7 days.*?This month", "", shown["email"])
    for page in ("pensions", "home", "email", "today", "mcp totals", "mcp"):
        assert now[page] == right_first_time[page], page


def test_state_and_army_history_shows_the_figures(client):
    for name, figure in (("Army", "\u00a38,500"), ("State", "\u00a311,500")):
        account = next(a for a in reload().wealth_accounts if a.company == name)
        text = see(client, f"/wealth/{account.id}/history")
        assert f"17 Jul 26 {figure}" in text, text


# --- 9: an entry dated ahead --------------------------------------------------


def today_figures(client: Any, day: date) -> dict[str, str]:
    """Every page's text that says what the savings are today."""
    holidays = pot_id("Holidays")
    email = digest.compose(reload(), day)
    return {
        "home": see(client, "/"),
        "pots": see(client, "/pots"),
        "pot": see(client, f"/pots/{holidays}"),
        "payday": see(client, "/payday"),
        "balance": see(client, "/insights/balance"),
        "trends": see(client, "/insights/trends"),
        "insights": see(client, "/insights"),
        "today": see(client, "/today"),
        "mcp": mcp.finances_summary(),
        "email": clean(email.text),
        "email html": clean(re.sub(r"<[^>]+>", " ", email.html)),
    }


def add_entry(client: Any, on: date, amount: str, kind: str, name: str = "Holidays") -> Screen:
    path = f"/pots/{pot_id(name)}/entry"
    screen = open_page(client, path)
    typed = {"on": on.isoformat(), "amount": amount}
    return screen.press(path, **typed, **({"kind": kind} if kind else {}))


@pytest.mark.parametrize("later", [1, 10, 11, 41, 400])
def test_an_entry_dated_ahead_is_in_no_figure_until_its_day(client, clock, later):
    day = TODAY + timedelta(days=later)
    before = today_figures(client, TODAY)
    save(
        lambda d: d.pot_entries.append(
            PotEntry(
                id="dddddddd", pot_id=pot_id("Holidays"), on=day, amount_pence=-33_300, kind="spend"
            )
        )
    )
    after = today_figures(client, TODAY)
    for page, text in before.items():
        figures = re.findall(r"-?\u00a3[\d,.]+", text)
        # What is free to move is less, or a transfer today would short the booked spend.
        shown = after[page].replace("\u00a3942 to move", "\u00a31,275 to move")
        shown = re.sub(r"-\u00a3333 still to come", "", shown)
        assert re.findall(r"-?\u00a3[\d,.]+", shown) == figures, page
    clock(day)
    for page in ("pots", "pot", "balance", "home", "mcp", "email"):
        text = today_figures(client, day)[page]
        assert "still to come" not in text, page
        assert ("\u00a3942" if page == "pot" else "\u00a37,142") in text, (page, text)


# --- 10: a paid-off debt ------------------------------------------------------


def monthly(client: Any) -> dict[str, Any]:
    plan = json.loads(mcp.money_in_and_out())
    email = digest.compose(reload(), TODAY)
    return {
        "home": see(client, "/"),
        "in/out": see(client, "/monthly"),
        "insights": see(client, "/insights/income"),
        "insights tile": see(client, "/insights"),
        "mcp": {k: v for k, v in plan.items() if k.endswith("_pence")},
        "mcp income": json.loads(mcp.where_the_income_goes()),
        "mcp debts": json.loads(mcp.debts())["monthly_pence"],
        "summary": mcp.finances_summary(),
        "email": clean(email.text),
    }


def test_paid_off_is_as_if_the_line_were_gone_and_unticking_restores_it(home):
    path = f"/monthly/{LINE}"
    # No end date, so that nothing but the monthly figures can differ.
    save(lambda d: d.outgoings[-1].__dict__.update(ends_on=None))
    before = monthly(home)
    save(lambda d: setattr(d.outgoings[-1], "active", False))
    without = monthly(home)
    save(lambda d: setattr(d.outgoings[-1], "active", True))
    assert before != without
    assert not open_page(home, path).press(EDIT, tick=("paid_off",)).refused
    after = monthly(home)
    for page in without:
        assert after[page] == without[page], page
    assert not open_page(home, path).press(EDIT, untick=("paid_off",)).refused
    assert monthly(home) == before


def link(d: Document) -> None:
    d.outgoings[-1].__dict__.update(ends_on=None, pot_id="cccccccc")


def test_a_paid_off_debts_pot_is_as_if_it_were_not_topped_up(home):
    def gone(on: bool) -> Callable[[Document], None]:
        def change(d: Document) -> None:
            d.outgoings[-1].active = not on
            d.pots[-1].counts_toward_payday = not on

        return change

    save(link)
    before = monthly(home)
    save(gone(True))
    without = monthly(home)
    save(gone(False))
    open_page(home, f"/monthly/{LINE}").press(EDIT, tick=("paid_off",))
    after = monthly(home)
    for page in without:
        assert after[page] == without[page], page
    assert "Clearing" not in see(home, "/payday")
    open_page(home, f"/monthly/{LINE}").press(EDIT, untick=("paid_off",))
    assert monthly(home) == before


def test_correcting_a_payday_keeps_the_top_up_of_a_debt_paid_off_since(home):
    save(link)
    open_page(home, "/payday").press("/payday/run")
    put = {e.pot_id: e.amount_pence for e in reload().pot_entries if e.kind == "payday"}
    assert put["cccccccc"] == 10_000
    open_page(home, f"/monthly/{LINE}").press(EDIT, tick=("paid_off",))
    assert not open_page(home, "/payday").press("/payday/run").refused
    now = {e.pot_id: e.amount_pence for e in reload().pot_entries if e.kind == "payday"}
    assert now == put


def test_a_due_renewal_does_not_quote_a_paid_off_debt_as_still_costing(home):
    def due(d: Document) -> None:
        d.renewals[0].line_id = LINE
        d.renewals[0].expires_on = TODAY + timedelta(days=5)

    save(due)
    open_page(home, f"/monthly/{LINE}").press(EDIT, tick=("paid_off",))
    text = see(home, "/today")
    assert "\u00a3200 a month" not in text or "\u00a3200 a month, paid off" in text, text


def test_renaming_a_paid_off_debt_does_not_start_it_counting_again(client):
    """Its category is worked out from its name while none is chosen."""
    add = open_page(client, "/monthly/add")
    assert not add.press("/monthly/add", name="Car loan", amount="200", kind="outgoing").refused
    line = reload().outgoings[-1]
    path, edit = f"/monthly/{line.id}", f"/monthly/{line.id}/edit"
    was = json.loads(mcp.money_in_and_out())["outgoings_pence"]
    assert not open_page(client, path).press(edit, tick=("paid_off",)).refused
    cleared = json.loads(mcp.money_in_and_out())["outgoings_pence"]
    assert cleared == was - 20_000
    renamed = open_page(client, path).press(edit, name="Red car")
    assert renamed.refused or json.loads(mcp.money_in_and_out())["outgoings_pence"] == cleared


def test_a_debt_past_its_end_date_is_asked_about_until_ticked(home, clock):
    for day, asked in ((date(2028, 1, 4), False), (date(2028, 1, 6), True)):
        clock(day)
        assert ("Car loan" in see(home, "/today").split("Last 7 days")[0]) == asked
        assert ("Is Car loan paid off?" in digest.compose(reload(), day).text) == asked
        assert ("Is Car loan paid off?" in mcp.finances_summary()) == asked
    open_page(home, f"/monthly/{LINE}").press(EDIT, tick=("paid_off",))
    assert "Car loan" not in see(home, "/today").split("Last 7 days")[0]


# --- looking changes nothing --------------------------------------------------


def test_looking_at_an_old_document_rewrites_nothing(home, client):
    def old(d: Document) -> None:
        d.outgoings[-1].paid_off = True
        d.wealth_snapshots[0].year_growth = 0.29
        entry = PotEntry(
            id="eeeeeeee",
            pot_id=d.pots[1].id,
            on=TODAY + timedelta(days=9),
            amount_pence=5_000,
            kind="payday",
        )
        d.pot_entries.append(entry)
        d.payday_runs.append(PaydayRun(month="2026-09", run_on=entry.on, entry_ids=[entry.id]))

    save(old)
    raw, generation = store.load()
    links, seen = ["/"], set()
    while links:
        path = links.pop()
        if path in seen:
            continue
        seen.add(path)
        answer = client.get(path, headers={"accept": "text/html"})
        assert answer.status_code == 200, path
        links += re.findall(r'href="(/[^"#]*)"', answer.text)
        links = [x for x in links if not x.startswith(("/static", "/manifest"))]
    for tool in (mcp.finances_summary, mcp.savings_pots, mcp.debts, mcp.pensions, mcp.payday):
        tool()
    assert store.load() == (raw, generation)
