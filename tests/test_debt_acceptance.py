"""Debts' total, end date and linked pot, black box: submit forms, read pages."""

from __future__ import annotations

import html as htmllib
import re
from datetime import date, timedelta

import pytest
from test_debt_to_money_in import drop

from finances import digest, store
from finances.model import Document, Line, Pot, PotEntry
from finances.settings import settings

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


def _set_today(monkeypatch, on: date) -> None:
    monkeypatch.setattr("finances.api.routes._today", lambda: on)


def reload() -> Document:
    return store.load()[0]


def add_line(name="IKEA kitchen", pence=10_000, group="debt", **extra) -> str:
    document = reload()
    line = Line(name=name, amount_pence=pence, **extra)
    line.set_group(group)
    document.outgoings.append(line)
    store.save(document, store.load()[1])
    return line.id


def add_pot(name="Kitchen pot", saved=0, purpose="debt", monthly=0, **extra) -> str:
    document, generation = store.load()
    pot = Pot(name=name, monthly_pence=monthly, **extra)
    pot.set_purpose(purpose)
    document.pots.append(pot)
    if saved:
        document.pot_entries.append(
            PotEntry(pot_id=pot.id, on=date(2026, 8, 31), amount_pence=saved, kind="opening")
        )
    store.save(document, generation)
    return pot.id


def line(line_id: str) -> Line:
    return next(x for x in reload().outgoings if x.id == line_id)


def pot(pot_id: str) -> Pot:
    return next(x for x in reload().pots if x.id == pot_id)


def line_form(line_id: str, **changes) -> dict[str, str]:
    """What a page from before totals posts: none of the new fields."""
    stored = line(line_id)
    data = {
        "was": "outgoing",
        "name": stored.name,
        "amount": f"{stored.amount_pence / 100:.2f}",
        "side": "outgoing",
        "active": "1",
        "category": stored.group or "guess",
    }
    return data | changes


def pot_form(pot_id: str, **changes) -> dict[str, str]:
    stored = pot(pot_id)
    return {"name": stored.name, "monthly": "0", "counts": "1", "purpose": "debt"} | changes


def save_line(client, line_id: str, **changes):
    return client.post(f"/monthly/{line_id}/edit", data=line_form(line_id, **changes))


def save_pot(client, pot_id: str, **changes):
    return client.post(f"/pots/{pot_id}/edit", data=pot_form(pot_id, **changes))


def text(markup: str) -> str:
    markup = re.sub(r"<(style|script)[^>]*>.*?</\1>", " ", markup, flags=re.S)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def figures(client) -> dict[str, str]:
    page = client.get("/debt").text
    found = re.findall(
        r'<div class="label">([^<]+)</div>\s*<div class="value[^"]*">(.*?)</div>', page, flags=re.S
    )
    return {text(label): text(value) for label, value in found}


def rows(client, name: str) -> list[str]:
    """The text of every /debt table row naming `name`."""
    page = client.get("/debt").text
    return [text(r) for r in re.findall(r"<tr.*?</tr>", page, flags=re.S) if name in text(r)]


def row(client, name: str) -> str:
    found = rows(client, name)
    assert len(found) == 1, f"{name}: {found}"
    return found[0]


def _digest_attention() -> str:
    return digest.compose(reload(), TODAY).text.split("Last 7 days")[0]


def warnings(client, name: str) -> tuple[bool, bool]:
    """Whether Today and the digest name `name`."""
    return name in text(client.get("/today").text), name in _digest_attention()


def debt_tile(client) -> str:
    page = client.get("/").text
    start = page.index('<div class="label">Debt</div>')
    opening = page.rindex("<a ", 0, start)
    return page[opening : page.index("</a>", start)]


# --- criterion 1: setting, keeping and clearing --------------------------------


def test_a_line_takes_a_total_and_end_date(client):
    line_id = add_line()
    save_line(client, line_id, owed="1234.56", ends_on="2027-03-15")
    assert (line(line_id).owed_pence, line(line_id).ends_on) == (123_456, date(2027, 3, 15))
    page = client.get(f"/monthly/{line_id}").text
    assert 'value="1234.56"' in page and 'value="2027-03-15"' in page


def test_a_post_without_the_fields_keeps_them_and_emptied_clears(client):
    line_id = add_line()
    pot_id = add_pot()
    save_line(client, line_id, owed="1000", ends_on="2027-03-15")
    save_line(client, line_id, name="Kitchen")
    assert (line(line_id).owed_pence, line(line_id).ends_on) == (100_000, date(2027, 3, 15))
    save_line(client, line_id, owed="", ends_on="")
    assert (line(line_id).owed_pence, line(line_id).ends_on) == (None, None)

    save_pot(client, pot_id, owed="500", ends_on="2027-01-01")
    save_pot(client, pot_id, name="Renamed")
    assert (pot(pot_id).owed_pence, pot(pot_id).ends_on) == (50_000, date(2027, 1, 1))
    save_pot(client, pot_id, owed="", ends_on="")
    assert (pot(pot_id).owed_pence, pot(pot_id).ends_on) == (None, None)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("owed", "abc"),
        ("owed", "-5"),
        ("owed", "1e30"),
        ("owed", "nan"),
        ("ends_on", "2027-02-30"),
        ("ends_on", "soon"),
    ],
)
def test_bad_values_are_refused_and_nothing_is_saved(client, field, value):
    line_id = add_line()
    pot_id = add_pot()
    before = reload().model_dump()
    for response in (
        save_line(client, line_id, **{field: value}),
        save_pot(client, pot_id, **{field: value}),
    ):
        assert response.status_code < 500, response.text
    assert reload().model_dump() == before


def test_saving_terms_needs_a_passcode(anonymous):
    line_id = add_line()
    response = anonymous.post(f"/monthly/{line_id}/edit", data=line_form(line_id, owed="5"))
    assert response.status_code == 303
    assert line(line_id).owed_pence is None


# --- criterion 2: a debt paid monthly -----------------------------------------


@pytest.mark.parametrize(
    ("today", "ends_on", "payments"),
    [
        (date(2026, 9, 20), "2027-03-15", 6),
        # today's own payment has been made
        (date(2026, 9, 20), "2027-03-20", 6),
        (date(2026, 9, 19), "2027-03-20", 7),
        (date(2026, 9, 20), "2026-09-21", 1),
        (date(2026, 9, 20), "2026-09-20", 0),
        (date(2026, 9, 20), "2026-09-19", 0),
        (date(2026, 9, 20), "2020-01-01", 0),
        # the 31st, through short months
        (date(2026, 9, 30), "2027-01-31", 4),
        (date(2027, 2, 27), "2027-03-31", 2),
        (date(2027, 2, 28), "2027-03-31", 1),
        (date(2028, 2, 28), "2028-03-31", 2),
        (date(2026, 12, 28), "2027-02-28", 2),
    ],
)
def test_left_is_the_payments_still_to_come(client, monkeypatch, today, ends_on, payments):
    _set_today(monkeypatch, today)
    line_id = add_line()
    save_line(client, line_id, owed="5000", ends_on=ends_on)
    shown = row(client, "IKEA kitchen")
    assert f"Left £{payments * 100:,} " in shown, shown
    assert f"Paid £{5000 - payments * 100:,} " in shown, shown


def test_left_never_exceeds_the_total(client):
    line_id = add_line()
    save_line(client, line_id, owed="100.50", ends_on="2030-01-01")
    shown = row(client, "IKEA kitchen")
    assert "Left £100.50 " in shown and "Paid £0 " in shown, shown


def test_a_debt_with_no_monthly_amount_is_not_shown_as_paid_off(client):
    """No amount a month means left can't be worked out; a dash, not "all paid"."""
    line_id = add_line(pence=0)
    save_line(client, line_id, amount="", owed="5000", ends_on="2027-03-15")
    shown = row(client, "IKEA kitchen")
    assert "Paid £5,000" not in shown, shown


# --- criteria 3 and 4: pots, and missing figures ------------------------------


@pytest.mark.parametrize(("saved", "left"), [(0, "£1,000"), (30_000, "£700"), (150_000, "£0")])
def test_a_debt_pot_with_a_total_is_total_less_balance(client, saved, left):
    pot_id = add_pot(saved=saved)
    save_pot(client, pot_id, owed="1000")
    shown = row(client, "Kitchen pot")
    assert f"Left {left} " in shown, shown
    assert f"£{saved // 100:,}" in shown, shown


@pytest.mark.parametrize("fields", [{}, {"owed": "1000"}, {"ends_on": "2027-03-15"}])
def test_missing_figures_show_a_dash_for_paid(client, fields):
    line_id = add_line()
    save_line(client, line_id, **fields)
    shown = row(client, "IKEA kitchen")
    assert "Paid —" in shown, shown
    if "ends_on" not in fields:
        assert "Left —" in shown and "Ends —" in shown, shown
    assert figures(client)["Paid or saved"] == "—"


def test_the_monthly_figure_is_unchanged_by_terms_and_links(client):
    line_id = add_line()
    pot_id = add_pot(monthly=2_500)
    before = figures(client)["Monthly"]
    monthly_page = text(client.get("/monthly").text).split("Add a line")[0]
    save_line(client, line_id, owed="100", ends_on="2020-01-01")
    save_line(client, line_id, pot_id=pot_id)
    assert figures(client)["Monthly"] == before == "£125"
    assert text(client.get("/monthly").text).split("Add a line")[0] == monthly_page


# --- criterion 5: totals ------------------------------------------------------


def test_totals_cover_only_what_can_be_worked_out(client):
    known = add_line("Known")
    save_line(client, known, owed="1000", ends_on="2027-03-15")
    partial = add_line("No end date")
    save_line(client, partial, owed="9000")
    add_line("Nothing")
    saving = add_pot("Saving pot", saved=20_000)
    save_pot(client, saving, owed="500")
    add_pot("Bare pot", saved=7_000)

    shown = figures(client)
    assert shown["Left to pay"] == "£900"  # 600 + 300
    assert shown["Paid or saved"] == "£600"  # 400 + 200
    assert "cover 2 of 5 debts" in text(client.get("/debt").text)


# --- criteria 6 and 10: warnings ----------------------------------------------


def _ends_in(days: int) -> str:
    return (TODAY + timedelta(days=days)).isoformat()


@pytest.mark.parametrize(
    ("offset", "due"),
    [(-400, True), (-1, True), (0, True), ("window", True), ("window+1", False)],
)
def test_a_short_pot_warns_inside_the_notice_window(client, offset, due):
    window = settings().default_notice_days
    days = {"window": window, "window+1": window + 1}.get(offset, offset)
    pot_id = add_pot(saved=99_999)
    quiet_tile = debt_tile(client)
    save_pot(client, pot_id, owed="1000", ends_on=_ends_in(days))
    assert warnings(client, "Kitchen pot") == (due, due)
    assert (debt_tile(client) != quiet_tile) is due, text(debt_tile(client))


@pytest.mark.parametrize(
    ("saved", "owed", "ends_on"),
    [(100_000, "1000", 1), (0, "", 1), (0, "1000", None)],
)
def test_no_warning_when_covered_or_not_known(client, saved, owed, ends_on):
    pot_id = add_pot(saved=saved)
    save_pot(client, pot_id, owed=owed, ends_on="" if ends_on is None else _ends_in(ends_on))
    assert warnings(client, "Kitchen pot") == (False, False)


@pytest.mark.parametrize("change", [{"purpose": "savings"}, {"archived": "1"}])
def test_a_pot_no_longer_debt_stops_warning(client, change):
    pot_id = add_pot()
    save_pot(client, pot_id, owed="1000", ends_on=_ends_in(1))
    save_pot(client, pot_id, **change)
    assert warnings(client, "Kitchen pot") == (False, False)


@pytest.mark.parametrize("days", [0, 1])
def test_a_monthly_debt_never_warns_before_its_end_date_has_passed(client, days):
    line_id = add_line()
    save_line(client, line_id, owed="1000", ends_on=_ends_in(days))
    assert warnings(client, "IKEA kitchen") == (False, False)


# --- criterion 7 ---------------------------------------------------------------


def test_renewals_says_debts_are_under_debt(client):
    page = client.get("/renewals").text
    assert "tracked under Debt" in text(page) and 'href="/debt"' in page


# --- criteria 8, 9 and 10: linking --------------------------------------------


def _linked(client, saved=30_000, owed="1000", ends_on="2027-03-15", **line_extra):
    line_id = add_line(**line_extra)
    pot_id = add_pot(saved=saved)
    save_line(client, line_id, owed=owed, ends_on=ends_on, pot_id=pot_id)
    return line_id, pot_id


def test_link_keep_and_unlink(client):
    line_id, pot_id = _linked(client)
    assert line(line_id).pot_id == pot_id
    save_line(client, line_id, name="Kitchen")
    assert line(line_id).pot_id == pot_id
    save_line(client, line_id, pot_id="")
    assert line(line_id).pot_id is None
    assert row(client, "Kitchen pot")


def test_only_one_line_per_pot(client):
    first, pot_id = _linked(client)
    second = add_line("Sofa")
    response = save_line(client, second, pot_id=pot_id)
    assert response.status_code < 500
    assert (line(first).pot_id, line(second).pot_id) == (pot_id, None)
    assert f'value="{pot_id}"' not in client.get(f"/monthly/{second}").text


@pytest.mark.parametrize("bad", ["nope", "ünï", "savings-pot"])
def test_only_a_debt_pot_can_be_linked(client, bad):
    line_id = add_line()
    savings = add_pot("Holiday", purpose="savings")
    response = save_line(client, line_id, pot_id=savings if bad == "savings-pot" else bad)
    assert response.status_code < 500
    assert line(line_id).pot_id is None


def test_a_linked_debt_is_one_entry_and_counted_once(client):
    line_id, pot_id = _linked(client)
    save_pot(client, pot_id, owed="7777", ends_on=_ends_in(1))  # the line's terms win
    assert rows(client, "IKEA kitchen") == rows(client, "Kitchen pot")
    shown = figures(client)
    assert (shown["Left to pay"], shown["Paid or saved"]) == ("£700", "£300")
    entry = row(client, "IKEA kitchen")
    for expected in ("£1,000", "£300", "£700"):
        assert expected in entry, entry
    assert "15 Mar 27" in entry and "£600" not in entry, entry
    assert "covers" not in text(client.get("/debt").text)
    assert line(line_id).owed_pence == 100_000


def test_the_linked_warning_uses_the_lines_terms_and_fires_once(client):
    _linked(client, ends_on=_ends_in(5))
    today = text(client.get("/today").text)
    mail = _digest_attention()
    assert "£700" in mail and "£700" in today
    assert today.count("£700") == 1


def test_the_pot_page_says_it_is_linked(client):
    _, pot_id = _linked(client)
    assert "IKEA kitchen" in text(client.get(f"/pots/{pot_id}").text)


@pytest.mark.parametrize(
    "change", [{"category": "other"}, {"side": "income"}], ids=["category", "side"]
)
def test_a_line_that_stops_being_debt_leaves_the_pot_standing_alone(client, change):
    line_id, _pot_id = _linked(client, ends_on=_ends_in(1))
    if "side" in change:
        change = change | {"drop": drop(save_line(client, line_id, **change))}
    assert save_line(client, line_id, **change).status_code == 200
    assert not rows(client, "IKEA kitchen")
    assert row(client, "Kitchen pot")
    assert warnings(client, "IKEA kitchen") == (False, False)


@pytest.mark.parametrize("change", [{"purpose": "savings"}, {"archived": "1", "monthly": "0"}])
def test_a_link_to_a_pot_that_no_longer_counts_is_ignored(client, change):
    saved = 0 if "archived" in change else 30_000
    line_id, pot_id = _linked(client, saved=saved, ends_on=_ends_in(1))
    save_pot(client, pot_id, **change)
    assert pot(pot_id).archived or pot(pot_id).category != "debt"
    shown = row(client, "IKEA kitchen")
    assert "Kitchen pot" not in shown, shown
    assert warnings(client, "IKEA kitchen") == (False, False)
    # and the line can still be saved
    assert save_line(client, line_id, name="Kitchen").status_code == 200
    assert line(line_id).name == "Kitchen"


def test_deleting_a_linked_line_leaves_the_pot(client):
    line_id, _ = _linked(client)
    client.post(f"/monthly/{line_id}/delete")
    assert row(client, "Kitchen pot")


def test_an_inactive_linked_line_does_not_hide_the_pot(client):
    line_id, _pot_id = _linked(client, ends_on=_ends_in(1))
    data = line_form(line_id)
    del data["active"]
    client.post(f"/monthly/{line_id}/edit", data=data)
    assert not line(line_id).active
    assert row(client, "Kitchen pot")


def test_a_hostile_name_is_escaped_everywhere(client):
    name = "<b>Küche 💸 & co</b>"
    _, pot_id = _linked(client, name=name, ends_on=_ends_in(1))
    for url in ("/debt", "/today", f"/pots/{pot_id}", "/"):
        assert "<b>Küche" not in client.get(url).text, url
    assert "<b>Küche" not in digest.compose(reload(), TODAY).html


def test_a_refused_form_keeps_what_was_typed(client):
    client.headers["accept"] = "text/html"
    line_id = add_line()
    pot_id = add_pot()
    for response in (
        save_line(client, line_id, owed="-5", ends_on="2027-03-15"),
        save_pot(client, pot_id, owed="-5", ends_on="2027-03-15"),
    ):
        assert 'value="-5"' in response.text and 'value="2027-03-15"' in response.text
        assert "The total owed is more than 0" in text(response.text)


def test_warnings_come_soonest_first(client):
    for name, days in (("Later pot", 20), ("Overdue pot", -3), ("Sooner pot", 2)):
        save_pot(client, add_pot(name), owed="10", ends_on=_ends_in(days))
    mail = _digest_attention()
    assert mail.index("Overdue pot") < mail.index("Sooner pot") < mail.index("Later pot")
    assert "Overdue pot" in debt_tile(client)


def test_an_overdrawn_pot_counts_as_nothing_saved(client):
    pot_id = add_pot(saved=-10_000)
    save_pot(client, pot_id, owed="1000")
    shown = row(client, "Kitchen pot")
    assert "Left £1,000 " in shown, shown
