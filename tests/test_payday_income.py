"""The payday page's money-in toggles, tested from the request alone.

"finances payday transfers to allow toggle on/off for money in sources, which
then the totals are taken away by the transfers with the remainder being whats
in the final transfer"

The `doc` fixture: Salary 4,000 and Other 1,000 active, Cancelled 500 inactive;
transfers Savings (tracks the pots: Holidays 450 + Car 50 = 500), Bills account
1,100 and Current (no amount, the final step). So with everything on the final
transfer is 5,000 - 500 - 1,100 = 3,400.
"""

from __future__ import annotations

import html as htmllib
import re

from finances import calc, integrity, store
from finances.model import Document, Line, Pot, Transfer

# --- helpers: read the page as a person would -----------------------------------


def _load() -> Document:
    document, _etag = store.load()
    return document


def _line(doc: Document, name: str) -> Line:
    return next(line for line in doc.income if line.name == name)


def _money_in_form(page: str) -> str:
    start = page.index('id="money-in"')
    return page[start : page.index('id="transfers"', start)]


def _transfers_form(page: str) -> str:
    start = page.index('id="transfers"')
    return page[start : page.index("</form>", start)]


def _rows(section: str) -> list[str]:
    return re.findall(r"<tr>.*?</tr>", section, flags=re.S)


def _visible(fragment: str) -> str:
    return htmllib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment)))


def _toggle_row(page: str, line_id: str) -> str:
    rows = [r for r in _rows(_money_in_form(page)) if f'name="funds_{line_id}"' in r]
    assert len(rows) == 1, rows
    return rows[0]


def _checkbox(row: str) -> str:
    match = re.search(r'<input type="checkbox"[^>]*>', row, flags=re.S)
    assert match, row
    return match.group(0)


def _is_on(page: str, line_id: str) -> bool:
    return " checked" in _checkbox(_toggle_row(page, line_id))


def _final_row(page: str, doc: Document) -> str:
    final = [t for t in doc.transfers if t.amount_pence is None and not t.tracks_pots][-1]
    rows = [r for r in _rows(_transfers_form(page)) if f'name="label_{final.id}"' in r]
    assert len(rows) == 1, rows
    return rows[0]


def _final_amount(client, doc: Document) -> str:
    """The figure shown on the final transfer, e.g. "£3,400" or "-£600"."""
    row = _final_row(client.get("/payday").text, doc)
    cell = re.findall(r'<td class="num".*?</td>', row, flags=re.S)
    assert cell, row
    return _visible(cell[0]).strip()


def _save_toggles(client, doc: Document, on: set[str]) -> None:
    """Submit the money-in form as a browser would: a marker for every row
    shown, and a box only for the ticked ones."""
    data: dict[str, str] = {}
    for line in doc.income:
        if line.active:
            data[f"income_{line.id}"] = "1"
            if line.name in on:
                data[f"funds_{line.id}"] = "1"
    response = client.post("/payday/income", data=data)
    assert response.status_code == 200, response.status_code


# --- listing --------------------------------------------------------------------


def test_every_active_source_is_listed_with_a_toggle_that_starts_on(client, stored):
    page = client.get("/payday").text
    section = _money_in_form(page)
    assert _is_on(page, _line(stored, "Salary").id)
    assert _is_on(page, _line(stored, "Other").id)
    assert "Salary" in _visible(section) and "Other" in _visible(section)
    # An inactive source isn't money that arrives, so it isn't offered.
    assert "Cancelled" not in _visible(section)
    assert f"funds_{_line(stored, 'Cancelled').id}" not in section


def test_the_toggle_has_an_accessible_name(client, stored):
    page = client.get("/payday").text
    box = _checkbox(_toggle_row(page, _line(stored, "Salary").id))
    assert "aria-label=" in box and "Salary" in box


def test_a_source_name_with_markup_and_unicode_is_escaped(client):
    document = Document(
        income=[Line(name='Café <b>"Pay"</b> & tips', amount_pence=100_000)],
        transfers=[Transfer(label="Lloyds")],
    )
    store.save(document)
    page = client.get("/payday").text
    row = _toggle_row(page, document.income[0].id)
    assert "<b>" not in row
    assert 'Café <b>"Pay"</b> & tips' in htmllib.unescape(row)
    assert _final_amount(client, document) == "£1,000"


# --- the final transfer is switched-on money in less every amount ----------------


def test_with_everything_on_the_final_transfer_is_income_less_every_amount(client, stored):
    assert _final_amount(client, stored) == "£3,400"


def test_switching_a_source_off_takes_its_amount_out_of_the_final_transfer(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    assert _final_amount(client, stored) == "£2,400"


def test_switching_it_back_on_restores_the_final_transfer(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    _save_toggles(client, stored, on={"Salary", "Other"})
    assert _final_amount(client, stored) == "£3,400"
    assert _line(_load(), "Other").funds_payday


def test_the_switch_is_remembered_on_the_next_visit(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    page = client.get("/payday").text
    assert _is_on(page, _line(stored, "Salary").id)
    assert not _is_on(page, _line(stored, "Other").id)
    assert not _line(_load(), "Other").funds_payday


def test_everything_off_shows_a_negative_final_transfer_in_red(client, stored):
    _save_toggles(client, stored, on=set())
    page = client.get("/payday").text
    assert _final_amount(client, stored) == "-£1,600"
    assert 'class="neg"' in _final_row(page, stored)


def test_a_positive_final_transfer_is_not_red(client, stored):
    page = client.get("/payday").text
    assert 'class="neg"' not in _final_row(page, stored)


def test_the_savings_pot_transfer_is_taken_off(client, stored):
    """Raising a pot's monthly amount raises the pot-tracking transfer, which
    comes off the final transfer even with a source switched off."""
    _save_toggles(client, stored, on={"Salary"})
    holidays = next(p for p in stored.pots if p.name == "Holidays")
    client.post(
        f"/pots/{holidays.id}/edit", data={"name": "Holidays", "monthly": "650", "counts": "1"}
    )
    assert _final_amount(client, stored) == "£2,200"


def test_an_inactive_source_never_counts_even_if_posted_on(client, stored):
    cancelled = _line(stored, "Cancelled")
    client.post(
        "/payday/income",
        data={f"income_{cancelled.id}": "1", f"funds_{cancelled.id}": "1"},
    )
    assert _final_amount(client, stored) == "£3,400"


def test_pence_are_kept_exactly(client):
    document = Document(
        income=[
            Line(name="Pay", amount_pence=123_456),
            Line(name="Side", amount_pence=1),
        ],
        transfers=[Transfer(label="Bills", amount_pence=100_000), Transfer(label="Lloyds")],
    )
    store.save(document)
    assert _final_amount(client, document) == "£234.57"
    _save_toggles(client, document, on={"Pay"})
    assert _final_amount(client, document) == "£234.56"


def test_only_the_last_blank_transfer_gets_the_remainder(client, stored):
    client.post("/payday/transfers/add", data={"label": "Joint", "amount": ""})
    _save_toggles(client, stored, on={"Salary"})
    document = _load()
    page = client.get("/payday").text
    blanks = [t for t in document.transfers if t.amount_pence is None and not t.tracks_pots]
    assert len(blanks) == 2
    first = next(r for r in _rows(_transfers_form(page)) if f'name="label_{blanks[0].id}"' in r)
    assert "£2,400" not in _visible(first)
    assert _final_amount(client, document) == "£2,400"


def test_a_transfer_added_with_an_amount_comes_off(client, stored):
    client.post("/payday/transfers/add", data={"label": "Pocket money", "amount": "200"})
    # Added after the blank step, so the blank one is still the final remainder.
    assert _final_amount(client, _load()) == "£3,200"


def test_no_blank_transfer_still_renders_and_saves(client):
    document = Document(
        income=[Line(name="Pay", amount_pence=100_000)],
        transfers=[Transfer(label="Bills", amount_pence=50_000)],
    )
    store.save(document)
    assert client.get("/payday").status_code == 200
    _save_toggles(client, document, on=set())
    assert not _load().income[0].funds_payday


def test_the_switched_on_total_is_shown(client, stored):
    _save_toggles(client, stored, on={"Other"})
    section = _money_in_form(client.get("/payday").text)
    assert "£1,000" in _visible(section)


# --- the switch survives other edits ---------------------------------------------


def test_editing_a_switched_off_source_on_in_out_keeps_it_off(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    other = _line(stored, "Other")
    client.post(
        f"/monthly/{other.id}/edit",
        data={"name": "Other", "amount": "1200", "side": "income", "was": "income", "active": "1"},
    )
    assert not _line(_load(), "Other").funds_payday
    assert _final_amount(client, stored) == "£2,400"


def test_a_switched_off_source_made_inactive_and_active_again_stays_off(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    other = _line(stored, "Other")
    base = {"name": "Other", "amount": "1000", "side": "income", "was": "income"}
    client.post(f"/monthly/{other.id}/edit", data=base)
    client.post(f"/monthly/{other.id}/edit", data={**base, "active": "1"})
    assert not _line(_load(), "Other").funds_payday
    assert _final_amount(client, stored) == "£2,400"


def test_a_new_source_starts_switched_on(client, stored):
    client.post("/monthly/add", data={"kind": "income", "name": "Bonus", "amount": "300"})
    document = _load()
    assert _line(document, "Bonus").funds_payday
    assert _is_on(client.get("/payday").text, _line(document, "Bonus").id)
    assert _final_amount(client, document) == "£3,700"


def test_saving_transfers_does_not_touch_the_switches(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    client.post("/payday/transfers", data={f"label_{stored.transfers[1].id}": "Bills"})
    assert not _line(_load(), "Other").funds_payday


def test_recording_a_payday_run_does_not_touch_the_switches(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    holidays = next(p for p in stored.pots if p.name == "Holidays")
    client.post("/payday/run", data={"on": "2026-09-25", f"amount_{holidays.id}": "450"})
    assert not _line(_load(), "Other").funds_payday


# --- odd posts ------------------------------------------------------------------


def test_an_empty_post_changes_nothing(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    response = client.post("/payday/income", data={})
    assert response.status_code == 200
    document = _load()
    assert _line(document, "Salary").funds_payday
    assert not _line(document, "Other").funds_payday


def test_a_box_without_its_marker_changes_nothing(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    other = _line(stored, "Other")
    client.post("/payday/income", data={f"funds_{other.id}": "1"})
    assert not _line(_load(), "Other").funds_payday


def test_an_unknown_id_is_ignored(client, stored):
    response = client.post("/payday/income", data={"income_nope": "1", "funds_nope": "1"})
    assert response.status_code == 200
    assert _final_amount(client, stored) == "£3,400"


def test_saving_the_same_switches_twice_is_idempotent(client, stored):
    _save_toggles(client, stored, on={"Salary"})
    first = _load().model_dump()
    _save_toggles(client, stored, on={"Salary"})
    assert _load().model_dump() == first


def test_an_outgoing_id_posted_as_money_in_is_ignored(client, stored):
    mortgage = stored.outgoings[0]
    client.post("/payday/income", data={f"income_{mortgage.id}": "1"})
    assert _load().outgoings[0].skips_payday is None


def test_the_saved_document_still_passes_integrity(client, stored):
    _save_toggles(client, stored, on=set())
    assert integrity.check(_load()) == []


# --- what must not change --------------------------------------------------------


def test_the_monthly_spare_ignores_the_switches(client, stored):
    before = calc.summary(_load()).spare
    monthly_before = _visible(client.get("/monthly").text)
    _save_toggles(client, stored, on=set())
    assert calc.summary(_load()).spare == before
    assert _visible(client.get("/monthly").text) == monthly_before


# --- the gate ---------------------------------------------------------------------


def test_switching_needs_a_session(anonymous, stored):
    other = _line(stored, "Other")
    response = anonymous.post("/payday/income", data={f"income_{other.id}": "1"})
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert _line(_load(), "Other").funds_payday


def test_a_cross_site_switch_is_refused(client, stored):
    other = _line(stored, "Other")
    response = client.post(
        "/payday/income",
        data={f"income_{other.id}": "1"},
        headers={"Sec-Fetch-Site": "cross-site"},
        follow_redirects=False,
    )
    assert response.status_code == 403
    assert _line(_load(), "Other").funds_payday


def test_an_unused_pot_does_not_count(client, stored):
    """The general savings pot (not counted toward payday) never comes off."""
    document = _load()
    document.pots.append(Pot(name="Archived", monthly_pence=99_900, archived=True))
    store.save(document)
    assert _final_amount(client, document) == "£3,400"


# --- a refused page shows what its boxes say --------------------------------------


def _refused(client, doc: Document, **changes: str) -> str:
    """The page a payday with no date comes back on, with "Other" switched off."""
    data = {f"income_{x.id}": "1" for x in doc.income if x.active}
    data |= {f"funds_{_line(doc, 'Salary').id}": "1"} | changes
    response = client.post("/payday/run", data=data, headers={"accept": "text/html"})
    assert response.status_code == 422
    assert _load() == doc
    return response.text


def test_a_refused_page_adds_up_what_is_switched_on_and_left(client, stored):
    bills = next(t for t in stored.transfers if t.label == "Bills account")
    page = _refused(client, stored, **{f"transfer_{bills.id}": "1000.50"})
    assert "Switched on £4,000" in _visible(_money_in_form(page))
    # 4,000 switched on, less 500 to the pots and the 1,000.50 typed.
    assert "£2,499.50" in _visible(_final_row(page, stored))


def test_nothing_is_said_to_be_left_while_a_transfer_cant_be_saved(client, stored):
    bills = next(t for t in stored.transfers if t.label == "Bills account")
    page = _refused(client, stored, **{f"transfer_{bills.id}": "-5"})
    assert "Switched on £4,000" in _visible(_money_in_form(page))
    assert "£" not in _visible(_final_row(page, stored))
    assert "—" in _visible(_final_row(page, stored))


def test_names_stored_blank_still_say_something(client, stored):
    """From before a name was required."""
    stored.income[0].name = stored.outgoings[0].name = stored.pots[0].name = ""
    store.save(stored, store.load()[1])
    payday = client.get("/payday").text
    assert "Unnamed line" in _visible(_money_in_form(payday))
    assert 'aria-label="Unnamed line funds payday"' in payday
    assert "Unnamed pot" in _visible(client.get("/insights").text)
    assert "Unnamed line" in _visible(client.get("/insights/other").text)
    assert '<div class="label">Unnamed pot' in client.get(f"/pots/{stored.pots[0].id}").text
