"""What a form does with input it refuses, and with what else was typed."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from html import unescape
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any

import pytest

from finances import calc, digest, store
from finances.model import Document, Pot, PotEntry, Transfer, WealthSnapshot

if TYPE_CHECKING:
    from httpx import Response

HTML = {"accept": "text/html,application/xhtml+xml,*/*;q=0.8"}


@dataclass
class Form:
    action: str
    fields: dict[str, str] = field(default_factory=dict)
    boxes: dict[str, str] = field(default_factory=dict)  # every checkbox, ticked or not
    # Each address a button posts to, and the toggles that button is behind.
    actions: dict[str, list[str]] = field(default_factory=dict)

    text: str = ""


class _Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[Form] = []
        self.form: Form | None = None
        self.select: str | None = None
        self.summaries: list[str] = []
        self.in_summary = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        at = {k: v or "" for k, v in attrs}
        if tag == "details":
            self.summaries.append("")
        elif tag == "summary":
            self.in_summary = True
        elif tag == "form":
            self.form = Form(at.get("action", ""))
            self.forms.append(self.form)
        elif self.form is None:
            return
        elif tag == "input" and "name" in at:
            if at.get("type") == "checkbox":
                self.form.boxes[at["name"]] = at.get("value", "on")
                if "checked" not in at:
                    return
            self.form.fields[at["name"]] = at.get("value", "")
        elif tag == "select":
            self.select = at["name"]
        elif tag == "option" and self.select is not None:
            if "selected" in at or self.select not in self.form.fields:
                self.form.fields[self.select] = at.get("value", "")
        elif tag == "button":
            action = at.get("formaction") or self.form.action
            self.form.actions[action] = list(self.summaries)

    def handle_endtag(self, tag: str) -> None:
        if tag == "details":
            self.summaries.pop()
        elif tag == "summary":
            self.in_summary = False
        elif tag == "form":
            self.form = None
        elif tag == "select":
            self.select = None

    def handle_data(self, data: str) -> None:
        if self.in_summary:
            self.summaries[-1] += data
        if self.form is not None:
            self.form.text += data


def forms(html: str) -> list[Form]:
    parser = _Forms()
    parser.feed(html)
    return parser.forms


def form(html: str, action: str) -> Form:
    """The form that a button posting to `action` belongs to."""
    found = [f for f in forms(html) if action in f.actions]
    assert len(found) == 1, f"{len(found)} forms post to {action}"
    return found[0]


def submit(client, page: str, action: str, button: Any = None, **changes: str | None) -> Response:
    """Press the button that posts to `action`, with `changes` typed first."""
    html = page if "<" in page else client.get(page, headers=HTML).text
    data: dict[str, str] = dict(form(html, action).fields)
    for name, value in changes.items():
        assert name in data or name in form(html, action).boxes, f"no {name} on the form"
        if value is None:
            data.pop(name, None)
        else:
            data[name] = value
    data |= button or {}
    response: Response = client.post(action, data=data, headers=HTML)
    return response


def reload() -> Document:
    document, _generation = store.load()
    return document


def pot(document: Document, name: str) -> str:
    return next(p.id for p in document.pots if p.name == name)


def visible(html: str) -> str:
    return unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)))


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 12, 3))


# --- correcting a payday ------------------------------------------------------


@pytest.fixture
def paid(client, stored) -> Document:
    """November and December both run, with unusual figures and Car left out
    of December."""
    holidays, car = pot(stored, "Holidays"), pot(stored, "Car")
    client.post(
        "/payday/run",
        data={"on": "2026-11-28", f"amount_{holidays}": "111", f"amount_{car}": "22"},
    )
    client.post(
        "/payday/run",
        data={"on": "2026-12-02", f"amount_{holidays}": "900", f"amount_{car}": ""},
    )
    return reload()


def payday_amounts(document: Document, month: str) -> dict[str, int]:
    run = document.payday_run_for(month)
    assert run is not None
    names = {p.id: p.name for p in document.pots}
    return {names[e.pot_id]: e.amount_pence for e in document.pot_entries if e.id in run.entry_ids}


def test_a_recorded_payday_opens_with_what_was_recorded(client, paid):
    fields = form(client.get("/payday").text, "/payday/run").fields
    assert fields[f"amount_{pot(paid, 'Holidays')}"] == "900.00"
    assert fields[f"amount_{pot(paid, 'Car')}"] == ""  # skipped, so still blank
    assert fields["on"] == "2026-12-02"


def test_correcting_one_pot_keeps_the_others_as_recorded(client, paid):
    submit(client, "/payday", "/payday/run", **{f"amount_{pot(paid, 'Car')}": "60"})
    assert payday_amounts(reload(), "2026-12") == {"Holidays": 90_000, "Car": 6_000}


def top_up_total(html: str) -> str:
    match = re.search(r'<output id="top-up-total"[^>]*>(.*?)</output>', html, re.S)
    assert match, "no total"
    return match[1].strip()


def test_the_payday_total_is_what_the_boxes_add_up_to(client, stored):
    holidays, car = (f"amount_{pot(stored, name)}" for name in ("Holidays", "Car"))
    page = client.get("/payday").text
    assert top_up_total(page) == "£500"

    # Refused for its date, then saved without recording: both keep the boxes.
    refused = submit(client, page, "/payday/run", on="", **{holidays: "800.50"})
    assert refused.status_code == 422 and top_up_total(refused.text) == "£850.50"
    saved = submit(client, page, "/payday/transfers", **{holidays: "800", car: ""})
    assert saved.status_code == 200 and top_up_total(saved.text) == "£800"

    # No total to give while a box holds something that can't be recorded.
    for bad in ("12x", "-5"):
        refused = submit(client, page, "/payday/run", **{holidays: bad})
        assert refused.status_code == 422 and top_up_total(refused.text) == "—"


def test_a_recorded_payday_opens_on_the_total_recorded(client, paid):
    assert top_up_total(client.get("/payday").text) == "£900"


def test_a_date_in_a_month_already_run_asks_first_showing_its_figures(client, paid):
    holidays, car = pot(paid, "Holidays"), pot(paid, "Car")
    typed = {"on": "2026-11-27", f"amount_{car}": "33"}
    response = submit(client, "/payday", "/payday/run", **typed)
    assert response.status_code == 409
    assert reload() == paid
    # November's figures are in the boxes, with what was typed kept.
    fields = form(response.text, "/payday/run").fields
    assert (fields[f"amount_{holidays}"], fields[f"amount_{car}"]) == ("111.00", "33")
    assert fields["on"] == "2026-11-27"
    assert "recorded £22" in visible(response.text)
    assert "November" in visible(response.text)

    submit(client, response.text, "/payday/run")
    after = reload()
    assert payday_amounts(after, "2026-11") == {"Holidays": 11_100, "Car": 3_300}
    assert payday_amounts(after, "2026-12") == {"Holidays": 90_000}


def test_a_page_opened_before_someone_else_ran_payday_asks_first(client, stored):
    page = client.get("/payday").text
    holidays = pot(stored, "Holidays")
    submit(client, page, "/payday/run", **{f"amount_{holidays}": "900"})
    assert submit(client, page, "/payday/run").status_code == 409
    assert payday_amounts(reload(), "2026-12")["Holidays"] == 90_000


def test_the_same_payday_twice_is_not_a_question(client, stored):
    """A double tap sends the same figures again, so nothing would be lost."""
    page = client.get("/payday").text
    submit(client, page, "/payday/run")
    before = reload()
    assert submit(client, page, "/payday/run").status_code == 200
    assert reload() == before


def test_a_correction_keeps_a_pot_that_is_no_longer_topped_up(client, stored):
    """Replacing the run deletes its entries, so every one has to be shown."""
    submit(client, "/payday", "/payday/run")
    car = pot(stored, "Car")
    client.post(f"/pots/{car}/edit", data={"name": "Car", "monthly": "50"})
    submit(client, "/payday", "/payday/run", **{f"amount_{pot(stored, 'Holidays')}": "1"})
    assert payday_amounts(reload(), "2026-12") == {"Holidays": 100, "Car": 5_000}


MOVE = {"as": "move"}


def test_a_recorded_paydays_date_moved_to_another_month_asks_which_is_meant(client, paid):
    """It said "Replace December's payday" and topped every pot up twice."""
    car = f"amount_{pot(paid, 'Car')}"
    response = submit(client, "/payday", "/payday/run", on="2026-10-28", **{car: "5"})
    assert response.status_code == 409
    assert reload() == paid
    assert "Move December's payday" in visible(response.text)
    assert 'href="/payday?on=2026-10-28"' in response.text
    fields = form(response.text, "/payday/run").fields
    assert (fields["on"], fields[car]) == ("2026-10-28", "5")
    # Saving something else from there doesn't settle it either.
    page = submit(client, response.text, "/payday/transfers").text
    assert submit(client, page, "/payday/run").status_code == 409

    submit(client, page, "/payday/run", MOVE)
    after = reload()
    assert after.payday_run_for("2026-12") is None
    assert payday_amounts(after, "2026-10") == {"Holidays": 90_000, "Car": 500}
    assert len([e for e in after.pot_entries if e.kind == "payday"]) == 4


def test_a_moved_date_never_replaces_a_payday_already_there(client, paid):
    """The date can be changed again once the choice is on the page."""
    page = submit(client, "/payday", "/payday/run", on="2026-10-28").text
    assert submit(client, page, "/payday/run", MOVE, on="2026-11-01").status_code == 409
    assert reload() == paid


def test_a_payday_page_opened_for_a_date_starts_from_that_month(client, paid):
    holidays = f"amount_{pot(paid, 'Holidays')}"
    fields = form(client.get("/payday?on=2026-10-28").text, "/payday/run").fields
    assert (fields["on"], fields[holidays]) == ("2026-10-28", "450.00")
    fields = form(client.get("/payday?on=2026-11-03").text, "/payday/run").fields
    assert (fields["on"], fields[holidays]) == ("2026-11-28", "111.00")


@pytest.mark.parametrize("on", ["0026-10-28", "2062-10-28", "soon"])
def test_a_payday_page_for_a_date_that_cannot_be_right_is_refused(client, on):
    response = client.get(f"/payday?on={on}", headers=HTML)
    assert response.status_code == 422
    assert 'class="btn" href="/payday"' in response.text


def test_a_payday_whose_entries_were_deleted_opens_with_the_usual_amounts(client, paid):
    """All zeros looks the same once stored, and Replace then did nothing."""
    for entry in paid.pot_entries:
        if entry.on == date(2026, 12, 2):
            client.post(f"/pots/{entry.pot_id}/entry/{entry.id}/delete")
    page = client.get("/payday").text
    assert "Nothing is recorded for it now" in visible(page)
    submit(client, page, "/payday/run")
    assert payday_amounts(reload(), "2026-12") == {"Holidays": 45_000, "Car": 5_000}


def test_a_payday_corrected_elsewhere_is_not_moved_unseen(client, paid):
    page = submit(client, "/payday", "/payday/run", on="2026-10-28").text
    submit(client, "/payday", "/payday/run", **{f"amount_{pot(paid, 'Holidays')}": "1"})
    response = submit(client, page, "/payday/run", MOVE)
    assert response.status_code == 409
    fields = form(response.text, "/payday/run").fields
    assert fields[f"amount_{pot(paid, 'Holidays')}"] == "1.00"
    assert payday_amounts(reload(), "2026-12") == {"Holidays": 100}


def test_a_payday_moved_elsewhere_is_not_recorded_again_by_an_open_page(client, paid):
    page = client.get("/payday").text
    moving = submit(client, page, "/payday/run", on="2026-10-28").text
    submit(client, moving, "/payday/run", MOVE)
    response = submit(client, page, "/payday/run")
    assert response.status_code == 409
    assert reload().payday_run_for("2026-12") is None
    # The date that was posted, not the one it was moved to.
    assert form(response.text, "/payday/run").fields["on"] == "2026-12-02"


def test_a_page_left_open_cannot_top_up_a_pot_archived_since(client, stored):
    page = client.get("/payday").text
    stored.pots[1].archived = True  # Car
    store.save(stored)
    response = submit(client, page, "/payday/run")
    assert response.status_code == 422
    assert "Car isn't topped up on payday any more" in visible(response.text)
    assert reload() == stored
    submit(client, response.text, "/payday/run")
    assert payday_amounts(reload(), "2026-12") == {"Holidays": 45_000}


def test_a_payday_refused_for_a_transfer_says_it_was_not_recorded(client, stored):
    name = f"transfer_{next(t.id for t in stored.transfers if t.amount_pence)}"
    response = submit(client, "/payday", "/payday/run", **{name: "-5"})
    refused = "December's payday not recorded. Bills account can't be negative."
    assert refused in visible(response.text)


def test_a_payday_with_every_box_blank_is_refused(client, stored):
    blank = {f"amount_{pot(stored, name)}": "" for name in ("Holidays", "Car")}
    response = submit(client, "/payday", "/payday/run", **blank)
    assert response.status_code == 422
    assert "Every box is blank" in response.text
    assert reload() == stored


# --- saving one part of payday keeps the rest ---------------------------------


def fixed(document: Document) -> Transfer:
    return next(t for t in document.transfers if t.amount_pence is not None)


def test_recording_payday_saves_the_transfers_and_money_in_typed_too(client, stored):
    bills, salary = fixed(stored), stored.income[0]
    submit(
        client,
        "/payday",
        "/payday/run",
        **{f"transfer_{bills.id}": "1234", f"funds_{salary.id}": None, "label": "Joint"},
    )
    after = reload()
    assert after.payday_run_for("2026-12") is not None
    assert fixed(after).amount_pence == 123_400
    assert not after.income[0].funds_payday
    assert after.transfers[-1].label == "Joint"


@pytest.mark.parametrize("action", ["income", "transfers", "transfers/add", "delete"])
def test_every_other_button_keeps_the_top_ups_typed(client, stored, action):
    bills, holidays = fixed(stored), pot(stored, "Holidays")
    current = stored.transfers[-1]
    path = f"transfers/{current.id}/delete" if action == "delete" else action
    response = submit(
        client,
        "/payday",
        f"/payday/{path}",
        **{
            f"amount_{holidays}": "777",
            "on": "2026-12-01",
            f"transfer_{bills.id}": "1234",
            "label": "Joint" if action == "transfers/add" else "",
        },
    )
    assert response.status_code == 200
    fields = form(response.text, "/payday/run").fields
    assert (fields[f"amount_{holidays}"], fields["on"]) == ("777", "2026-12-01")
    assert "not recorded." in visible(response.text)
    after = reload()
    assert after.payday_runs == []
    assert fixed(after).amount_pence == 123_400

    # And they can be recorded from there.
    submit(client, response.text, "/payday/run")
    assert payday_amounts(reload(), "2026-12")["Holidays"] == 77_700


def test_a_settings_save_with_no_top_up_typed_redirects(client, stored):
    """A reload must not offer to submit it again."""
    page = client.get("/payday").text
    data = form(page, "/payday/transfers").fields
    response = client.post("/payday/transfers", data=data, headers=HTML, follow_redirects=False)
    assert response.headers["location"] == "/payday"
    assert reload() == stored


def test_a_page_left_open_does_not_undo_another_tabs_change(client, stored):
    """Every button posts the whole page, so only what was changed on it is
    saved."""
    page = client.get("/payday").text
    bills, salary = fixed(stored), stored.income[0]
    client.post(
        "/payday/transfers", data={f"transfer_{bills.id}": "1500", f"label_{bills.id}": "New"}
    )
    client.post("/payday/income", data={f"income_{salary.id}": "1"})
    submit(client, page, "/payday/run")
    after = reload()
    assert (fixed(after).label, fixed(after).amount_pence) == ("New", 150_000)
    assert not after.income[0].funds_payday


def test_an_add_submitted_again_by_a_reload_adds_one_transfer(client, stored):
    page = client.get("/payday").text
    typed = {"label": "Joint", "amount": "5", f"amount_{pot(stored, 'Car')}": "7"}
    for _ in range(2):
        submit(client, page, "/payday/transfers/add", **typed)
    assert [t.label for t in reload().transfers].count("Joint") == 1
    # The page brought back with the browser's Back button is a new transfer.
    for _ in range(2):
        submit(client, page, "/payday/transfers/add", **{**typed, "label": "Other"})
    assert [t.label for t in reload().transfers].count("Other") == 1


def test_half_a_new_transfer_is_refused_by_any_button(client, stored):
    response = submit(client, "/payday", "/payday/run", amount="50")
    assert response.status_code == 422
    assert "A transfer needs a name." in response.text
    assert form(response.text, "/payday/run").fields["amount"] == "50"
    assert reload() == stored


def test_enter_in_a_box_never_records_a_payday(client, stored):
    """Enter presses a form's first button."""
    page = client.get("/payday").text
    assert next(iter(form(page, "/payday/run").actions)) == "/payday/transfers"


def test_a_cleared_transfer_amount_can_be_typed_again(client, stored):
    bills = fixed(stored)
    submit(client, "/payday", "/payday/transfers", **{f"transfer_{bills.id}": ""})
    assert all(t.amount_pence is None for t in reload().transfers)
    submit(client, "/payday", "/payday/transfers", **{f"transfer_{bills.id}": "1100"})
    assert reload() == stored


# --- valuations ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("company", "typed"),
    [
        ("A Pension", {"current": ""}),
        ("A Pension", {"current": "", "projection": "5000"}),
        ("Army", {"projection": ""}),
        ("Army", {"projection": "", "current": "100"}),
    ],
)
def test_a_valuation_missing_a_figure_is_refused(client, stored, company, typed):
    account = next(a for a in stored.wealth_accounts if a.company == company)
    response = submit(
        client, f"/wealth/{account.id}/snapshot", f"/wealth/{account.id}/snapshot", **typed
    )
    assert response.status_code == 422
    refused = form(response.text, f"/wealth/{account.id}/snapshot")
    assert "last valuation had" in refused.text or "Type a figure" in refused.text
    assert typed.items() <= refused.fields.items()
    assert reload() == stored


def test_an_older_valuation_needs_only_the_figures_it_has(client, stored):
    """Filling in history doesn't change the newest, which the totals read."""
    army = next(a.id for a in stored.wealth_accounts if a.company == "Army")
    older = {"current": "100", "projection": ""}
    action = f"/wealth/{army}/snapshot"
    assert submit(client, action, action, as_of="2026-07-17", **older).status_code == 422
    assert submit(client, action, action, as_of="2026-07-16", **older).status_code == 200
    assert calc.projection_total(reload()) == calc.projection_total(stored)


def test_a_valuation_cannot_be_dated_after_today(client, stored):
    """It would be the newest until then, hiding every real one."""
    action = f"/wealth/{stored.wealth_accounts[0].id}/snapshot"
    assert submit(client, action, action, as_of="2026-12-05").status_code == 422
    assert submit(client, action, action, as_of="2026-12-03").status_code == 200


def test_a_valuation_of_zero_is_a_figure(client, stored):
    pension = stored.wealth_accounts[0]
    submit(client, f"/wealth/{pension.id}/snapshot", f"/wealth/{pension.id}/snapshot", current="0")
    assert calc.wealth_total(reload()) == 0


# --- deletes ------------------------------------------------------------------


def test_every_delete_is_behind_a_yes_delete_step(client, stored):
    # Only an archived one offers its delete.
    stored.wealth_accounts[0].archived = stored.renewals[0].archived = True
    store.save(stored)
    seen = 0
    pages = ["/payday", *(f"/pots/{p.id}/ledger" for p in stored.pots)]
    for account in stored.wealth_accounts:
        pages += [f"/wealth/{account.id}/history", f"/wealth/{account.id}"]
    pages += [f"/monthly/{stored.income[0].id}", f"/renewals/{stored.renewals[0].id}"]
    for page in pages:
        for found in forms(client.get(page).text):
            for action, toggles in found.actions.items():
                if not action.endswith("/delete"):
                    continue
                seen += 1
                assert toggles and "delete" in toggles[-1].lower(), (page, action)
                assert "Yes, delete" in found.text, (page, action)
                # Not in the same toggle as a Save.
                assert toggles[-1].strip() != "Edit account"
    assert seen >= 3 + 3 + 1 + 4 + 2


# --- archiving ----------------------------------------------------------------


@pytest.mark.parametrize(("name", "why"), [("Holidays", "still holds £1,275"), ("Car", "£100")])
def test_a_pot_with_a_balance_cannot_be_archived(client, stored, name, why):
    path = f"/pots/{pot(stored, name)}"
    response = submit(client, f"{path}/edit", f"{path}/edit", archived="1", monthly="77")
    assert response.status_code == 422
    assert why in response.text
    fields = form(response.text, f"{path}/edit").fields
    assert (fields["archived"], fields["monthly"]) == ("1", "77")
    assert reload() == stored


def test_an_empty_pot_can_be_archived(client, stored):
    path = f"/pots/{pot(stored, 'Car')}"
    submit(client, f"{path}/entry", f"{path}/entry", amount="100", kind="deposit")
    submit(client, f"{path}/edit", f"{path}/edit", archived="1")
    assert next(p for p in reload().pots if p.name == "Car").archived


def test_a_pot_archived_with_money_before_still_counts_everywhere(client, stored):
    stored.pots[0].archived = True  # Holidays, 1,275
    store.save(stored)
    page = client.get("/pots").text
    total = "£7,475"  # 1,275 - 100 + 6,300
    assert total in page
    # A tile for it, so the tiles add up to the total.
    assert 'class="label">Holidays</div>' in page
    assert total in client.get("/").text
    assert "across 3" in visible(page)
    # It can still be edited while it stays archived.
    path = f"/pots/{stored.pots[0].id}"
    submit(client, f"{path}/edit", f"{path}/edit", name="Old holidays")
    assert reload().pots[0].name == "Old holidays"


def test_an_empty_archived_pot_is_counted_nowhere(client, stored):
    stored.pots.append(Pot(name="Old", archived=True))
    store.save(stored)
    assert "£7,475 across 3 " in visible(client.get("/pots").text)
    stored.renewals, stored.wealth_accounts, stored.wealth_snapshots = [], [], []
    stored.pot_entries.append(
        PotEntry(pot_id=stored.pots[1].id, on=date(2026, 9, 3), amount_pence=10_000)
    )
    email = digest.compose(stored, date(2026, 9, 20))
    assert "across 3 pot(s)" in email.text
    assert "Nothing needs attention" in email.text and "3 pot(s)" in email.html
    assert "4 pot(s)" not in email.text + email.html


# --- refused input comes back on its form -------------------------------------


def line(document: Document, name: str) -> str:
    return next(x.id for x in document.outgoings if x.name == name)


REFUSED = [
    ("/pots/add", "/pots/add", {"name": "   ", "monthly": "5"}, "A pot needs a name."),
    ("/pots/add", "/pots/add", {"name": "", "monthly": "5"}, "A pot needs a name."),
    ("/pots/add", "/pots/add", {"name": "X", "monthly": "-5"}, "negative"),
    ("/pots/{pot}/edit", "/pots/{pot}/edit", {"name": "  "}, "A pot needs a name."),
    ("/pots/{pot}/edit", "/pots/{pot}/edit", {"monthly": ""}, "Type an amount"),
    (
        "/pots/{pot}/entry",
        "/pots/{pot}/entry",
        {"amount": "0", "note": "x"},
        "zero records nothing",
    ),
    ("/pots/{pot}/entry", "/pots/{pot}/entry", {"amount": "", "note": "x"}, "Type an amount"),
    ("/pots/{pot}/entry", "/pots/{pot}/entry", {"amount": "-", "note": "x"}, "a number"),
    ("/pots/{pot}/entry", "/pots/{pot}/entry", {"amount": "5", "on": "0026-12-01"}, "year"),
    ("/pots/{pot}/entry", "/pots/{pot}/entry", {"amount": "5", "on": "2062-12-01"}, "year"),
    ("/pots/{pot}/entry", "/pots/{pot}/entry", {"amount": "5", "on": ""}, "Pick a date"),
    ("/pots/{pot}/entry", "/pots/{pot}/entry", {"amount": "5", "on": "soon"}, "a date"),
    ("/monthly/add", "/monthly/add", {"name": " ", "amount": "5"}, "A line needs a name."),
    ("/monthly/add", "/monthly/add", {"name": "Gym", "amount": ""}, "Type an amount"),
    ("/monthly/add", "/monthly/add", {"name": "Gym", "amount": "-5"}, "negative"),
    ("/monthly/{line}", "/monthly/{line}/edit", {"name": " "}, "A line needs a name."),
    ("/monthly/{line}", "/monthly/{line}/edit", {"amount": ""}, "Type an amount"),
    ("/monthly/{line}", "/monthly/{line}/edit", {"amount": "-5"}, "negative"),
    ("/renewals/add", "/renewals/add", {"kind": " ", "company": "x"}, "A renewal needs a name."),
    ("/renewals/add", "/renewals/add", {"kind": "x", "expires_on": "0026-01-01"}, "year"),
    ("/renewals/{renewal}", "/renewals/{renewal}", {"kind": " "}, "A renewal needs a name."),
    ("/renewals/{renewal}", "/renewals/{renewal}", {"notice_days": "soon"}, "whole number"),
    ("/wealth/add", "/wealth/accounts/add", {"company": " "}, "An account needs a name."),
    (
        "/wealth/{account}/edit",
        "/wealth/accounts/{account}",
        {"company": " "},
        "An account needs a name.",
    ),
    (
        "/wealth/{account}/edit",
        "/wealth/accounts/{account}",
        {"target_retirement_year": "48"},
        "2000",
    ),
    (
        "/wealth/{account}/edit",
        "/wealth/accounts/{account}",
        {"assumed_growth_rate": "nan"},
        "percentage",
    ),
    (
        "/wealth/{account}/edit",
        "/wealth/accounts/{account}",
        {"assumed_growth_rate": "500"},
        "percentage",
    ),
    ("/wealth/{account}/snapshot", "/wealth/{account}/snapshot", {"as_of": "2062-01-01"}, "year"),
    ("/payday", "/payday/run", {"amount_{pot}": "-5"}, "negative"),
    ("/payday", "/payday/run", {"on": "0026-12-01"}, "year"),
    ("/payday", "/payday/transfers", {"transfer_{transfer}": "-5"}, "negative"),
    ("/payday", "/payday/transfers/add", {"label": "X", "amount": "-5"}, "negative"),
    ("/payday", "/payday/transfers/add", {"label": " ", "note": "x"}, "A transfer needs a name."),
]


@pytest.mark.parametrize(("url", "action", "typed", "why"), REFUSED)
def test_a_refused_form_comes_back_with_why_and_what_was_typed(
    client, stored, url, action, typed, why
):
    ids = {
        "pot": pot(stored, "Car"),
        "line": line(stored, "Mortgage"),
        "renewal": stored.renewals[0].id,
        "account": stored.wealth_accounts[0].id,
        "transfer": fixed(stored).id,
    }
    action = action.format(**ids)
    typed = {name.format(**ids): value for name, value in typed.items()}
    response = submit(client, url.format(**ids), action, **typed)
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")
    refused = form(response.text, action)
    assert why in refused.text
    assert typed.items() <= refused.fields.items()
    # Open, if it was behind a toggle: a closed one hides the reason.
    before_why = response.text[: response.text.index(why)]
    opened = before_why.count("<details") - before_why.count("</details>")
    if opened:
        assert re.search(r"<details[^>]* open[^>]*>(?!.*<details)", before_why, re.S)
    assert reload() == stored


def test_a_line_with_a_negative_amount_cannot_move_to_money_out(client, stored):
    """Money in may be negative (a clawback); money out may not."""
    salary = stored.income[0]
    path = f"/monthly/{salary.id}"
    submit(client, path, f"{path}/edit", amount="-5")
    assert reload().income[0].amount_pence == -500
    response = submit(client, path, f"{path}/edit", side="outgoing")
    assert response.status_code == 422
    assert reload().income[0].amount_pence == -500


def test_an_unticked_box_stays_unticked_on_a_refused_form(client, stored):
    path = f"/pots/{pot(stored, 'Car')}"
    response = submit(client, f"{path}/edit", f"{path}/edit", name=" ", counts=None, purpose="debt")
    fields = form(response.text, f"{path}/edit").fields
    assert "counts" not in fields and fields["purpose"] == "debt"


def test_a_form_whose_subject_has_gone_says_so_with_a_way_back(client, stored):
    response = client.post(
        "/pots/nopot/entry", data={"amount": "1", "on": "2026-12-01"}, headers=HTML
    )
    assert response.status_code == 404
    assert "That pot no longer exists." in response.text
    assert 'class="btn" href="/pots"' in response.text


def test_a_lost_race_keeps_what_was_typed(client, stored, monkeypatch):
    def conflicts(_change):
        raise store.ConflictError("the document changed")

    page = client.get("/pots/add").text
    monkeypatch.setattr(store, "update", conflicts)
    response = submit(client, page, "/pots/add", name="Boat", monthly="5")
    assert response.status_code == 409
    refused = form(response.text, "/pots/add")
    assert refused.fields["name"] == "Boat" and "was not saved" in refused.text


def test_a_form_missing_a_field_says_so(client, stored):
    response = client.post("/monthly/add", data={"name": "Gym"}, headers=HTML)
    assert response.status_code == 422
    assert "wasn't complete" in visible(response.text)


# --- addresses that aren't pages ----------------------------------------------


def test_an_unknown_address_is_a_page_with_a_way_back(client, monkeypatch):
    monkeypatch.setenv("IMAGE_TAG", "v1.2.3")
    response = client.get("/nope", headers=HTML)
    assert response.status_code == 404
    assert "v1.2.3" in response.text
    # The button is the one link back, with no second one above it.
    assert 'class="btn" href="/"' in response.text and 'class="back"' not in response.text


def test_an_address_that_isnt_there_in_a_section_also_offers_home(client):
    response = client.get("/pots/a/b", headers=HTML)
    assert response.status_code == 404
    assert 'class="btn" href="/pots"' in response.text
    assert 'class="back" href="/"' in response.text


def test_an_unknown_address_signed_out_shows_neither_back_link_nor_release(anonymous, monkeypatch):
    monkeypatch.setenv("IMAGE_TAG", "v1.2.3")
    response = anonymous.get("/nope", headers=HTML)
    assert response.status_code == 404
    assert 'class="back"' not in response.text and "v1.2.3" not in response.text


def test_a_forms_own_address_opened_by_hand_goes_to_its_page(client, stored):
    """What a browser asks for when a refused form's page is reopened."""
    for path, page in (("/payday/run", "/payday"), ("/wealth/accounts/add", "/wealth")):
        response = client.get(path, headers=HTML, follow_redirects=False)
        assert (response.status_code, response.headers["location"]) == (303, page)


def test_a_head_request_is_not_redirected_to_itself(client):
    """FastAPI answers HEAD from 0.170; before that, 405."""
    response = client.head("/payday", headers=HTML, follow_redirects=False)
    assert response.status_code in (200, 405)


def test_what_is_not_a_browser_still_gets_json(client):
    assert client.get("/nope").json() == {"detail": "Not Found"}
    assert client.get("/healthz", headers=HTML).json()["status"] == "ok"
    assert client.get("/logout", headers=HTML).status_code == 405


def test_signed_out_is_still_sent_to_sign_in(anonymous):
    response = anonymous.get("/pots", headers=HTML)
    assert (response.status_code, response.headers["location"]) == (303, "/login")


# --- a document that already holds odd values ---------------------------------


def test_odd_values_already_stored_still_load_and_show(client, stored):
    """The forms refuse them; nothing stops a stored one being read."""
    stored.pots[0].name = ""
    stored.outgoings[0].amount_pence = -5
    stored.wealth_accounts[0].target_retirement_year = 48
    stored.pot_entries.append(
        PotEntry(pot_id=stored.pots[0].id, on=date(26, 12, 1), amount_pence=1)
    )
    stored.wealth_snapshots.append(
        WealthSnapshot(account_id=stored.wealth_accounts[0].id, as_of=date(2062, 1, 1))
    )
    store.save(stored)
    for path in ("/", "/pots", "/monthly", "/wealth", "/payday", "/insights"):
        assert client.get(path).status_code == 200, path
    # An unnamed pot keeps a link to open and name it from.
    page = client.get("/pots").text
    link = re.search(
        rf'<a class="tile[^"]*" href="/pots/{stored.pots[0].id}">\s*<div class="label">(.*?)</div>',
        page,
        re.S,
    )
    assert link and link.group(1).strip() == "Unnamed pot"


# --- found on the way ---------------------------------------------------------


def test_the_last_of_two_valuations_on_one_day_is_the_one_that_counts(stored):
    """A mistyped valuation is corrected by recording it again. Ids are random,
    so ordering by them made it a coin toss which of the two was shown."""
    account = stored.wealth_accounts[0].id
    for snapshot_id, pence in (("ffffffff", 100), ("00000000", 200)):
        stored.wealth_snapshots.append(
            WealthSnapshot(
                id=snapshot_id, account_id=account, as_of=date(2026, 12, 3), current_pence=pence
            )
        )
    latest = stored.latest_snapshot(account)
    assert latest is not None and latest.current_pence == 200


def test_a_growth_rate_shows_as_it_was_typed(client, stored):
    """0.07 * 100 is 7.000000000000001, which the box's own step refuses, so
    the account couldn't be saved again."""
    path = f"/wealth/accounts/{stored.wealth_accounts[0].id}"
    edit = f"/wealth/{stored.wealth_accounts[0].id}/edit"
    submit(client, edit, path, assumed_growth_rate="7")
    assert form(client.get(edit).text, path).fields["assumed_growth_rate"] == "7"


def test_a_figure_missing_from_the_latest_valuation_is_the_last_known(client, stored):
    """One cleared before that was refused took the account out of the totals."""
    pension, army = stored.wealth_accounts[:2]
    for account in (pension, army):
        stored.wealth_snapshots.append(
            WealthSnapshot(account_id=account.id, as_of=date(2026, 12, 1))
        )
    store.save(stored)
    assert calc.wealth_total(stored) == 2_367_900
    assert calc.projection_total(stored) == 2_000_000
    page = client.get(f"/wealth/{pension.id}").text
    # The account's own page says it too, and from when.
    assert "£23,679 from 29 Apr 26" in visible(page)
    new = client.get(f"/wealth/{pension.id}/snapshot").text
    assert form(new, f"/wealth/{pension.id}/snapshot").fields["current"] == "23679.00"


def test_the_trend_ends_on_a_same_day_correction(stored):
    account = stored.wealth_accounts[0].id
    for pence in (99_999_900, 2_400_000):
        stored.wealth_snapshots.append(
            WealthSnapshot(account_id=account, as_of=date(2026, 12, 3), current_pence=pence)
        )
    history = stored.snapshots_for(account)
    assert calc.valued_readings(history)[-1] == (date(2026, 12, 3), 2_400_000)
