"""Payday and add forms, driven the way a browser drives them: load the page,
fill in its own form, press its own button, then read the stored document."""

from __future__ import annotations

import re
from datetime import date
from html import unescape
from html.parser import HTMLParser
from typing import Any

import pytest
from fastapi.testclient import TestClient

from finances import calc, store
from finances.api import routes
from finances.model import Document, PaydayRun, PotEntry


class _Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict[str, Any]] = []
        self._select: str | None = None
        self._button: dict[str, str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v if v is not None else "" for k, v in attrs}
        if tag == "form":
            self.forms.append({"action": a.get("action", ""), "fields": {}, "buttons": []})
        if not self.forms:
            return
        form = self.forms[-1]
        if tag == "input" and a.get("name"):
            if a.get("type") in ("checkbox", "radio") and "checked" not in a:
                return
            form["fields"][a["name"]] = a.get("value", "")
        elif tag == "textarea" and a.get("name"):
            form["fields"][a["name"]] = ""
        elif tag == "select":
            self._select = a.get("name")
        elif tag == "option" and self._select:
            if "selected" in a or self._select not in form["fields"]:
                form["fields"][self._select] = a.get("value", "")
        elif tag == "button":
            self._button = {**a, "text": ""}
            form["buttons"].append(self._button)

    def handle_data(self, data: str) -> None:
        if self._button is not None:
            self._button["text"] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "button":
            self._button = None
        if tag == "select":
            self._select = None


class Page:
    """A page left open: it can be sent more than once."""

    def __init__(self, client: TestClient, url: str) -> None:
        self.client, self.url = client, url
        response = client.get(url)
        assert response.status_code == 200, url
        self._read(response.text)

    @classmethod
    def of(cls, client: TestClient, html: str) -> Page:
        """The page a refused or half-saved form was answered with."""
        page = cls.__new__(cls)
        page.client, page.url = client, ""
        page._read(html)
        return page

    def _read(self, html: str) -> None:
        self.html = html
        parser = _Forms()
        parser.feed(self.html)
        self.forms = parser.forms

    def buttons(self) -> list[str]:
        return [" ".join(b["text"].split()) for f in self.forms for b in f["buttons"]]

    def press(self, text: str, **typed: str) -> Any:
        for form in self.forms:
            for button in form["buttons"]:
                if text in " ".join(button["text"].split()) and "first" not in button.get(
                    "class", ""
                ):
                    data = {**form["fields"], **typed}
                    if button.get("name"):
                        data[button["name"]] = button.get("value", "")
                    action = button.get("formaction") or form["action"] or self.url
                    return self.client.post(action, data=data, follow_redirects=False)
        raise AssertionError(f"no button {text!r} in {self.buttons()}")


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch) -> Any:
    def set_date(year: int, month: int, day: int) -> date:
        monkeypatch.setattr(routes, "_today", lambda: date(year, month, day))
        return date(year, month, day)

    return set_date


def _doc() -> Document:
    return store.load()[0]


def _months() -> list[str]:
    return sorted(r.month for r in _doc().payday_runs)


def _sums() -> dict[str, int]:
    """What each run put in, from the entries it names, checked to be there once."""
    doc = _doc()
    by_id = {e.id: e for e in doc.pot_entries}
    assert len(by_id) == len(doc.pot_entries), "an entry id is stored twice"
    named = [i for r in doc.payday_runs for i in r.entry_ids]
    assert len(named) == len(set(named)), "two runs name one entry"
    orphans = [e for e in doc.pot_entries if e.kind == "payday" and e.id not in named]
    assert not orphans, f"payday entries no run names: {orphans}"
    return {r.month: sum(by_id[i].amount_pence for i in r.entry_ids) for r in doc.payday_runs}


def _record(client: TestClient, url: str = "/payday", **typed: str) -> Any:
    response = Page(client, url).press("payday", **typed)
    assert response.status_code == 303, response.text
    return response


REMOVE = "Yes, delete"  # the first on the page: the transfers' come after
USUAL = 50_000  # Holidays 450 and Car 50, in `doc`


# --- a missed month ---------------------------------------------------------------


def _november(client: TestClient, at: Any) -> None:
    at(2026, 11, 28)
    _record(client)


def test_a_december_payday_done_in_january_leaves_room_for_januarys(client, at):
    _november(client, at)
    at(2027, 1, 2)
    _record(client)
    assert _months() == ["2026-11", "2026-12"]
    december = _doc().payday_run_for("2026-12")
    assert december is not None and december.run_on == date(2027, 1, 2)
    at(2027, 1, 28)
    _record(client)
    assert _sums() == {"2026-11": USUAL, "2026-12": USUAL, "2027-01": USUAL}


def test_a_december_payday_done_after_januarys_twenty_eighth(client, at):
    """January is recorded first, then December's, late."""
    _november(client, at)
    at(2027, 1, 29)
    _record(client)
    page = Page(client, "/payday?on=2026-12-28")
    assert page.press("payday").status_code == 303
    assert _sums() == {"2026-11": USUAL, "2026-12": USUAL, "2027-01": USUAL}


def test_two_missed_months_are_recorded_as_themselves(client, at):
    _november(client, at)
    at(2027, 2, 2)
    _record(client)
    assert _months() == ["2026-11", "2027-01"]
    assert Page(client, "/payday?on=2026-12-28").press("payday").status_code == 303
    at(2027, 2, 28)
    _record(client)
    assert _sums() == dict.fromkeys(["2026-11", "2026-12", "2027-01", "2027-02"], USUAL)


def test_a_late_page_sent_after_the_twenty_eighth_still_records_its_own_month(client, at):
    _november(client, at)
    at(2027, 1, 27)
    late = Page(client, "/payday")
    at(2027, 1, 28)
    _record(client)
    late.press("December")
    assert _sums()["2027-01"] == USUAL, "January was replaced"
    assert _sums() == {"2026-11": USUAL, "2026-12": USUAL, "2027-01": USUAL}


def test_a_late_page_sent_twice_records_one_month_once(client, at):
    _november(client, at)
    at(2027, 1, 2)
    late = Page(client, "/payday")
    late.press("December")
    late.press("December")
    assert _sums() == {"2026-11": USUAL, "2026-12": USUAL}


def test_a_page_open_from_december_sent_in_january_never_replaces_a_run(client, at):
    _november(client, at)
    at(2026, 12, 31)
    page = Page(client, "/payday")
    at(2027, 1, 1)
    page.press("payday")
    assert _sums() == {"2026-11": USUAL, "2026-12": USUAL}


def test_someone_new_is_not_asked_for_a_month_they_never_did(client, at):
    at(2027, 1, 2)
    assert "Payday not yet run" not in client.get("/today").text
    assert "wasn&#39;t recorded" not in client.get("/payday").text
    _record(client)
    assert _months() == ["2027-01"]


def test_the_late_month_is_asked_for_until_done_everywhere(client, at):
    _november(client, at)
    at(2027, 1, 2)
    assert "December 2026" in client.get("/today").text
    _record(client)
    assert "Payday not yet run" not in client.get("/today").text


def test_a_run_stored_before_this_change_still_counts_as_its_own_month(client, at, stored):
    """An old document: December's money already saved as January's is left alone."""
    entry = PotEntry(
        pot_id=stored.pots[0].id, on=date(2027, 1, 2), amount_pence=45_000, kind="payday"
    )
    stored.pot_entries.append(entry)
    stored.payday_runs = [PaydayRun(month="2027-01", run_on=date(2027, 1, 2), entry_ids=[entry.id])]
    store.save(stored)
    before = _doc()
    at(2027, 1, 3)
    for url in ("/", "/today", "/payday", "/payday?on=2026-12-28", "/pots", "/insights"):
        assert client.get(url).status_code == 200
    assert _doc() == before


# --- removing a payday ---------------------------------------------------------------


def _remove(client: TestClient, url: str = "/payday") -> Any:
    response = Page(client, url).press(REMOVE)
    assert response.status_code == 303, response.text
    return response


def test_a_removed_payday_leaves_everything_else_and_can_be_recorded_again(client, at):
    _november(client, at)
    at(2026, 12, 28)
    before = _doc()
    _record(client)
    _remove(client)
    assert _doc() == before
    assert "Payday not yet run for December 2026" in client.get("/today").text
    _record(client)
    assert _sums() == {"2026-11": USUAL, "2026-12": USUAL}


def test_removing_a_late_payday_takes_out_that_month_only(client, at):
    _november(client, at)
    at(2027, 1, 2)
    before = _doc()
    _record(client)
    _remove(client, "/payday?on=2026-12-28")
    assert _doc() == before
    assert "December 2026" in client.get("/today").text


def test_removing_december_after_januarys_was_recorded_keeps_january(client, at):
    _november(client, at)
    at(2027, 1, 2)
    _record(client)
    at(2027, 1, 28)
    _record(client)
    _remove(client, "/payday?on=2026-12-28")
    assert _sums() == {"2026-11": USUAL, "2027-01": USUAL}


def test_removing_a_payday_whose_entry_was_deleted_and_whose_pot_was_spent_from(client, at, stored):
    holidays, car = stored.pots[0], stored.pots[1]
    at(2026, 9, 28)
    before = {p.id: calc.pot_balance(_doc(), p.id, date.max) for p in stored.pots}
    _record(client)
    gone = next(e for e in _doc().pot_entries if e.kind == "payday" and e.pot_id == car.id)
    client.post(f"/pots/{car.id}/entry/{gone.id}/delete")
    Page(client, f"/pots/{holidays.id}/entry").press("", amount="20", kind="spend")
    _remove(client)
    doc = _doc()
    assert calc.pot_balance(doc, holidays.id, date.max) == before[holidays.id] - 2_000
    assert calc.pot_balance(doc, car.id, date.max) == before[car.id]
    assert not doc.payday_runs


def test_a_remove_sent_twice_takes_out_one_payday(client, at):
    _november(client, at)
    at(2026, 12, 28)
    _record(client)
    page = Page(client, "/payday")
    page.press(REMOVE)
    again = page.press(REMOVE)
    assert again.status_code < 500
    assert _sums() == {"2026-11": USUAL}


# --- add forms sent twice -------------------------------------------------------------

ADDS: list[tuple[str, str, str, dict[str, str]]] = [
    ("/pots/{pot}/entry", "", "pot_entries", {"amount": "20", "kind": "spend"}),
    ("/pots/{pot}/entry", "", "pot_entries", {"amount": "20", "kind": "deposit"}),
    ("/pots/add", "", "pots", {"name": "Boiler", "monthly": "10"}),
    ("/monthly/add", "", "outgoings", {"name": "Gym", "amount": "30", "kind": "outgoing"}),
    ("/monthly/add", "", "income", {"name": "Bonus", "amount": "30", "kind": "income"}),
    ("/payday", "Add", "transfers", {"label": "ISA", "amount": "25"}),
    ("/renewals/add", "", "renewals", {"kind": "Boiler cover", "expires_on": "2027-05-01"}),
    ("/wealth/add", "", "wealth_accounts", {"company": "New pension"}),
]


def _count(what: str) -> int:
    return len(getattr(_doc(), what))


@pytest.mark.parametrize(("url", "button", "what", "typed"), ADDS)
def test_an_add_sent_twice_is_one_and_two_pages_are_two(client, stored, url, button, what, typed):
    url = url.format(pot=stored.pots[0].id)
    before = _count(what)
    page, other_tab = Page(client, url), Page(client, url)
    for _ in range(3):
        assert page.press(button, **typed).status_code == 303
    assert _count(what) == before + 1
    assert other_tab.press(button, **typed).status_code == 303
    assert _count(what) == before + 2
    assert Page(client, url).press(button, **typed).status_code == 303
    assert _count(what) == before + 3


@pytest.mark.parametrize(("url", "button", "what", "typed"), ADDS)
def test_a_page_sent_again_with_something_else_typed_adds_that_too(
    client, stored, url, button, what, typed
):
    url = url.format(pot=stored.pots[0].id)
    before = _count(what)
    page = Page(client, url)
    page.press(button, **typed)
    field = "amount" if "amount" in typed else next(iter(typed))
    changed = {**typed, field: "7" if field == "amount" else "Another"}
    assert page.press(button, **changed).status_code == 303
    assert _count(what) == before + 2


def test_a_transfer_between_pots_sent_twice_moves_the_money_once(client, stored):
    holidays, _car, general = stored.pots
    page = Page(client, f"/pots/{general.id}/transfer")
    typed = {"amount": "100", "to": holidays.id}
    page.press("", **typed)
    page.press("", **typed)
    assert calc.pot_balance(_doc(), general.id, date.max) == 620_000
    assert calc.pot_balance(_doc(), holidays.id, date.max) == 137_500


def test_an_entry_refused_then_put_right_is_stored(client, stored):
    pot = stored.pots[0]
    page = Page(client, f"/pots/{pot.id}/entry")
    before = _count("pot_entries")
    assert page.press("", amount="nonsense", kind="spend").status_code == 422
    assert page.press("", amount="20", kind="spend").status_code == 303
    assert _count("pot_entries") == before + 1


def test_a_valuation_sent_twice_is_one(client, stored):
    account = stored.wealth_accounts[0]
    page = Page(client, f"/wealth/{account.id}/snapshot")
    before = _count("wealth_snapshots")
    for _ in range(2):
        assert page.press("", current="100", as_of="2026-09-20").status_code == 303
    assert _count("wealth_snapshots") == before + 1


# --- the checklist ----------------------------------------------------------------


def visible(html: str) -> str:
    html = re.sub(r"<(style|script).*?</\1>", " ", html, flags=re.S)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _checklist(client: TestClient, url: str = "/payday") -> str:
    html = client.get(url).text
    return visible(html[html.index('<div class="card" id="transfers"') :])


def test_the_checklist_uses_the_top_ups_recorded_for_this_month(client, at, stored):
    at(2026, 9, 28)
    pot = stored.pots[0]
    _record(client, **{f"amount_{pot.id}": "500"})
    page = _checklist(client)
    assert "Pot top-ups £550 " in page
    assert "£3,350" in page  # 5,000 in, less 550 and 1,100
    at(2026, 10, 1)
    page = _checklist(client)
    assert "Pot top-ups £500 " in page and "£3,400" in page


# --- from reading the code -----------------------------------------------------------


def test_the_missed_months_page_records_it_whatever_day_is_typed(client, at):
    """The page says "This page records it as December's, whatever day it is done"."""
    _november(client, at)
    at(2027, 1, 2)
    page = Page(client, "/payday?on=2026-12-28")
    assert "whatever day it is done" in page.html
    page.press("Record December's payday", on="2027-01-02")
    assert _months() != ["2026-11", "2027-01"], "December's payday was saved as January's"


def test_a_december_page_left_open_and_dated_january_is_not_silently_januarys(client, at):
    """Opened on the 31st, done on the 2nd with the date put right."""
    _november(client, at)
    at(2026, 12, 31)
    page = Page(client, "/payday")
    assert "December 2026" in page.html
    at(2027, 1, 2)
    page.press("Record December's payday", on="2027-01-02")
    assert _months() != ["2026-11", "2027-01"], "December's payday was saved as January's"


def test_putting_the_date_back_after_a_save_keeps_the_missed_month(client, at):
    """The date is changed, something else is saved, and the date is changed back."""
    _november(client, at)
    at(2027, 1, 2)
    first = Page(client, "/payday")
    boxes = {k: "111" for k in first.forms[0]["fields"] if k.startswith("amount_")}
    shown = first.press(
        "Save transfers",
        on="2026-12-30",
        **boxes,
    )
    again = Page.of(client, shown.text)
    assert "whatever day it is done" in again.html
    again.press("Record December's payday", on="2027-01-02")
    assert _months() != ["2026-11", "2027-01"], "December's payday was saved as January's"


def test_removing_a_payday_from_a_pot_archived_since_still_adds_up(client, at, stored):
    """The pot's money was spent, the pot archived, then its payday removed."""
    car = stored.pots[1]
    at(2026, 9, 28)
    before = calc.pots_total(_doc(), date.max)
    _record(client, **{f"amount_{car.id}": "100"})
    assert calc.pot_balance(_doc(), car.id, date.max) == 0
    data = {"name": "Car", "monthly": "50", "counts": "1", "archived": "1", "purpose": "savings"}
    client.post(f"/pots/{car.id}/edit", data=data)
    archived = _doc().pot(car.id)
    assert archived is not None and archived.archived
    _remove(client)
    assert calc.pots_total(_doc(), date.max) == before
    assert calc.pot_balance(_doc(), car.id, date.max) == -10_000
    assert "£100 not topped up · overdrawn" in visible(client.get("/pots").text)


def test_a_lost_race_between_two_taps_stores_one(client, stored, monkeypatch):
    """The second tap's write lands between the first's read and its write."""
    page = Page(client, f"/pots/{stored.pots[0].id}/entry")
    before = _count("pot_entries")
    save = store.save
    raced: list[bool] = []

    def race(*args: Any, **kwargs: Any) -> Any:
        if not raced:
            raced.append(True)
            assert page.press("", amount="20", kind="spend").status_code == 303
            raise store.ConflictError("moved")
        return save(*args, **kwargs)

    monkeypatch.setattr(store, "save", race)
    assert page.press("", amount="20", kind="spend").status_code == 303
    assert _count("pot_entries") == before + 1


def test_the_late_months_checklist_goes_by_its_own_top_ups(client, at, stored):
    _november(client, at)
    at(2027, 1, 2)
    _record(client, **{f"amount_{stored.pots[0].id}": "500"})
    page = _checklist(client, "/payday?on=2026-12-28")
    assert "Pot top-ups £550 " in page and "£3,350" in page
    page = _checklist(client)
    assert "Pot top-ups £500 " in page and "£3,400" in page


def test_a_payday_replaced_with_other_figures_is_removed_whole(client, at, stored):
    pot = stored.pots[0]
    at(2026, 9, 28)
    before = _doc()
    _record(client)
    Page(client, "/payday").press("Replace", **{f"amount_{pot.id}": "10"})
    stale = Page(client, "/payday")
    Page(client, "/payday").press("Replace", **{f"amount_{pot.id}": "20"})
    assert stale.press(REMOVE).status_code == 409
    assert _sums() == {"2026-09": 7_000}
    _remove(client)
    assert _doc() == before


def test_removing_with_top_ups_typed_keeps_them_and_the_month(client, at, stored):
    _november(client, at)
    at(2027, 1, 2)
    _record(client)
    page = Page(client, "/payday?on=2026-12-28")
    shown = page.press(REMOVE, **{f"amount_{stored.pots[0].id}": "10"})
    assert shown.status_code == 200
    Page.of(client, shown.text).press("Record December")
    assert _sums() == {"2026-11": USUAL, "2026-12": 6_000}


def test_correcting_a_late_payday_keeps_its_month(client, at, stored):
    _november(client, at)
    at(2027, 1, 2)
    _record(client)
    at(2027, 1, 28)
    _record(client)
    page = Page(client, "/payday?on=2026-12-28")
    page.press("Replace December", on="2027-01-05", **{f"amount_{stored.pots[0].id}": "10"})
    assert _sums() == {"2026-11": USUAL, "2026-12": 6_000, "2027-01": USUAL}


def test_no_top_up_typed_can_reach_another_months_run(client, at, stored):
    """December's page, redated into a January already recorded."""
    _november(client, at)
    at(2026, 12, 28)
    page = Page(client, "/payday")
    _record(client)
    recorded = Page(client, "/payday")
    at(2027, 1, 28)
    _record(client)
    for stale in (page, recorded):
        for on in ("2026-12-28", "2027-01-28", "2026-11-28", "2027-02-01"):
            stale.press("payday", on=on, **{f"amount_{stored.pots[0].id}": "1"})
            sums = _sums()
            assert sums["2026-11"] == sums["2027-01"] == USUAL, on


def test_two_tabs_recording_the_missed_month_differently_keep_the_first(client, at, stored):
    _november(client, at)
    at(2027, 1, 2)
    one, two = Page(client, "/payday"), Page(client, "/payday")
    one.press("December")
    refused = two.press("December", **{f"amount_{stored.pots[0].id}": "1"})
    assert refused.status_code == 409
    assert _sums() == {"2026-11": USUAL, "2026-12": USUAL}
