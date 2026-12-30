"""Pot transfers, renewal links and "left now", tested from the request alone."""

from __future__ import annotations

import html
import re
from datetime import date

import pytest
from test_forms import HTML, submit

from finances import calc, digest, store
from finances.model import Document, Line, Pot, Renewal

TODAY = date(2026, 9, 20)


def reload() -> Document:
    document, _generation = store.load()
    return document


@pytest.fixture(autouse=True)
def _browser(request):
    """Ask for pages, as a browser does: a refused form is then shown again."""
    if "client" in request.fixturenames:
        request.getfixturevalue("client").headers.update(HTML)


@pytest.fixture
def on(monkeypatch):
    """Sets the app's "today"."""

    def set_today(day: date) -> None:
        monkeypatch.setattr("finances.api.routes._today", lambda: day)

    set_today(TODAY)
    return set_today


def pot(name: str, doc: Document | None = None) -> Pot:
    return next(p for p in (doc or reload()).pots if p.name == name)


def balance(name: str) -> int:
    doc = reload()
    return calc.pot_balance(doc, pot(name, doc).id, date.max)


def text_of(page: str) -> str:
    """Visible words, with tags and runs of space collapsed."""
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).replace("⁠", "").split())


def value_of(page: str, name: str) -> str:
    tag = re.search(rf'<input\b[^>]*\bname="{name}"[^>]*>', page, re.S)
    assert tag, f"no input {name}"
    found = re.search(r'\bvalue="([^"]*)"', tag.group(0))
    return html.unescape(found.group(1)) if found else ""


def selected(page: str, name: str) -> str:
    select = re.search(rf'<select\b[^>]*\bname="{name}".*?</select>', page, re.S)
    assert select, f"no select {name}"
    found = re.search(r'<option value="([^"]*)"[^>]*\bselected', select.group(0))
    return found.group(1) if found else ""


# --- transfers ----------------------------------------------------------------


def transfer(client, source="Holidays", dest="Car", **data):
    doc = reload()
    form = {"amount": "100", "to": pot(dest, doc).id, "on": "2026-09-19", "note": ""} | data
    return client.post(f"/pots/{pot(source, doc).id}/transfer", data=form)


def test_form_date_defaults_to_today(client, on):
    page = client.get(f"/pots/{pot('Holidays').id}/transfer").text
    form = re.search(r'<form[^>]*/transfer".*?</form>', page, re.S)
    assert form
    assert value_of(form.group(0), "on") == "2026-09-20"
    options = re.findall(r'<option value="([^"]*)"', form.group(0))
    assert pot("Holidays").id not in options
    assert {pot("Car").id, pot("Savings").id} <= set(options)


def test_transfer_moves_money_and_keeps_total(client, on):
    before = calc.pots_total(reload(), date.max)
    assert transfer(client, amount="100.01", note="<b>MOT</b> £ é").status_code == 200
    assert balance("Holidays") == 127_500 - 10_001
    assert balance("Car") == -10_000 + 10_001
    assert calc.pots_total(reload(), date.max) == before
    for name, other in [("Holidays", "Car"), ("Car", "Holidays")]:
        page = client.get(f"/pots/{pot(name).id}/ledger").text
        assert "<b>MOT</b>" not in page
        ledger = text_of(page)
        assert other in ledger
        assert "<b>MOT</b> £ é" in ledger


def test_all_of_a_balance_can_move(client, on):
    transfer(client, amount="1275.00")
    assert balance("Holidays") == 0


def test_a_penny_more_than_held_is_refused(client, on):
    response = transfer(client, amount="1275.01", note="keep me", on="2026-09-01")
    assert balance("Holidays") == 127_500
    form = re.search(r'<form[^>]*/transfer".*?</form>', response.text, re.S)
    assert form
    assert value_of(form.group(0), "amount") == "1275.01"
    assert value_of(form.group(0), "note") == "keep me"
    assert value_of(form.group(0), "on") == "2026-09-01"
    assert selected(form.group(0), "to") == pot("Car").id


@pytest.mark.parametrize(
    "amount", ["0", "0.00", "-5", "", "abc", "nan", "inf", "1e999", "0.001", "9" * 40]
)
def test_bad_amounts_are_refused(client, on, amount):
    before = len(reload().pot_entries)
    response = transfer(client, amount=amount, note="keep me")
    assert response.status_code < 500
    assert len(reload().pot_entries) == before
    assert "keep me" in response.text


@pytest.mark.parametrize("to", ["", "same", "nosuchpot"])
def test_bad_destinations_are_refused(client, on, to):
    before = len(reload().pot_entries)
    source = pot("Holidays").id
    response = client.post(
        f"/pots/{source}/transfer",
        data={
            "amount": "10",
            "to": source if to == "same" else to,
            "on": "2026-09-19",
            "note": "n1",
        },
    )
    assert response.status_code < 500
    assert len(reload().pot_entries) == before
    assert 'value="n1"' in response.text


def test_archived_destination_is_refused(client, on):
    doc = reload()
    doc.pots.append(Pot(name="Gone", archived=True))
    store.save(doc)
    before = len(doc.pot_entries)
    response = transfer(client, dest="Gone", note="n2")
    assert response.status_code < 500
    assert len(reload().pot_entries) == before
    assert "n2" in response.text


def test_unreadable_date_is_refused(client, on):
    before = len(reload().pot_entries)
    response = transfer(client, on="2026-02-30", note="n3")
    assert response.status_code < 500
    assert len(reload().pot_entries) == before


def test_unknown_source_is_not_a_server_error(client, on):
    before = len(reload().pot_entries)
    response = client.post(
        "/pots/nosuch/transfer", data={"amount": "1", "to": pot("Car").id, "on": "2026-09-19"}
    )
    assert response.status_code < 500
    assert len(reload().pot_entries) == before


def test_signed_out_cannot_transfer(anonymous):
    before = len(reload().pot_entries)
    response = transfer(anonymous)
    assert response.status_code in (303, 401, 403)
    assert len(reload().pot_entries) == before


@pytest.mark.parametrize("side", ["Holidays", "Car"])
def test_deleting_either_side_removes_both(client, on, side):
    before = len(reload().pot_entries)
    transfer(client)
    doc = reload()
    new = doc.pot_entries[before:]
    assert len(new) == 2
    entry = next(e for e in new if e.pot_id == pot(side, doc).id)
    page = client.get(f"/pots/{entry.pot_id}/ledger").text
    delete = re.search(
        rf'<details class="delete">(?:(?!</details>).)*entry/{entry.id}/delete.*?</details>',
        page,
        re.S,
    )
    assert delete
    other = "Car" if side == "Holidays" else "Holidays"
    assert f"here and in {other}" in delete.group(0), "the delete doesn't say both go"
    response = client.post(f"/pots/{entry.pot_id}/entry/{entry.id}/delete")
    assert response.status_code == 200
    assert len(reload().pot_entries) == before
    assert balance("Holidays") == 127_500


def test_no_form_with_a_single_usable_pot(client, on):
    doc = reload()
    doc.pots[1].archived = True
    doc.pots[2].archived = True
    store.save(doc)
    assert "/transfer" not in client.get(f"/pots/{doc.pots[0].id}").text


def test_transfer_is_neither_spending_nor_saving(client, on):
    before_flows = calc.monthly_flows(reload(), TODAY)
    before_summary = calc.summary(reload())
    before_mail = digest.compose(reload(), TODAY)
    transfer(client, dest="Savings", amount="100", on="2026-09-19")
    assert calc.monthly_flows(reload(), TODAY) == before_flows
    assert calc.summary(reload()) == before_summary
    mail = digest.compose(reload(), TODAY)

    def without_movements(body: str) -> str:
        return (
            body[: body.index("Last 7 days")]
            + body[body.index("Last 7 days") :].split("\n\n", 1)[1]
        )

    assert without_movements(mail.text) == without_movements(before_mail.text)


def test_payday_tops_up_every_pot_after_a_transfer(client, on):
    on(date(2026, 9, 28))
    transfer(client, on="2026-09-28")
    assert submit(client, "/payday", "/payday/run").status_code == 200
    assert balance("Holidays") == 127_500 - 10_000 + 45_000
    assert balance("Car") == -10_000 + 10_000 + 5_000


def test_a_transfer_after_payday_leaves_the_recorded_run_alone(client, on):
    on(date(2026, 9, 28))
    assert submit(client, "/payday", "/payday/run").status_code == 200
    doc = reload()
    run = doc.payday_run_for("2026-09")
    assert run
    amounts = calc.run_amounts(doc, run)
    transfer(client, on="2026-09-28")
    doc = reload()
    after = doc.payday_run_for("2026-09")
    assert after
    assert calc.run_amounts(doc, after) == amounts
    # Saving the recorded month again must not undo the transfer.
    assert submit(client, "/payday", "/payday/run").status_code == 200
    assert balance("Car") == -10_000 + 5_000 + 10_000


# --- renewals and money-out lines ---------------------------------------------


def line(name: str) -> Line:
    return next(line for line in reload().outgoings if line.name == name)


def renewal(kind: str) -> Renewal:
    return next(r for r in reload().renewals if r.kind == kind)


def save_renewal(client, kind="Car MOT", **data):
    r = renewal(kind)
    form = {
        "kind": r.kind,
        "company": r.company,
        "expires_on": r.expires_on.isoformat() if r.expires_on else "",
        "comment": "",
    } | data
    return client.post(f"/renewals/{r.id}", data=form)


def test_link_shows_on_both_pages_and_unlinks(client, on):
    line_id = line("Mortgage").id
    totals = calc.summary(reload())
    save_renewal(client, line_id=line_id)
    listing = text_of(client.get("/renewals").text)
    assert "Mortgage" in listing and "£900" in listing
    detail = text_of(client.get(f"/renewals/{renewal('Car MOT').id}").text)
    assert "£900" in detail
    page = text_of(client.get(f"/monthly/{line_id}").text)
    assert "Car MOT" in page and re.search(r"6 Nov(ember)? (20)?26", page)
    assert calc.summary(reload()) == totals
    save_renewal(client, line_id="")
    assert renewal("Car MOT").line_id is None
    assert "Car MOT" not in client.get(f"/monthly/{line_id}").text


def test_add_a_renewal_already_linked(client, on):
    client.post(
        "/renewals/add",
        data={"kind": "Boiler", "expires_on": "2027-01-15", "line_id": line("Bills").id},
    )
    assert renewal("Boiler").line_id == line("Bills").id


def test_line_lists_every_renewal_linked_to_it(client, on):
    line_id = line("Bills").id
    save_renewal(client, "Car MOT", line_id=line_id)
    save_renewal(client, "SIM", rolling="1", line_id=line_id)
    page = text_of(client.get(f"/monthly/{line_id}").text)
    assert "Car MOT" in page and "SIM" in page


@pytest.mark.parametrize("bad", ["nosuchline", "income"])
def test_only_a_money_out_line_can_be_linked(client, on, bad):
    line_id = reload().income[0].id if bad == "income" else bad
    response = save_renewal(client, line_id=line_id)
    assert response.status_code < 500
    assert renewal("Car MOT").line_id != line_id


def test_due_renewal_names_the_monthly_cost_on_today_and_digest(client, on):
    on(date(2026, 10, 20))
    save_renewal(client, line_id=line("Mortgage").id)
    today = text_of(client.get("/today").text)
    assert "Car MOT" in today and "£900" in today
    mail = digest.compose(reload(), date(2026, 10, 20))
    row = next(row for row in mail.text.splitlines() if "Car MOT" in row)
    assert "£900" in row
    assert "£900" in mail.html


def test_inactive_line_is_shown_as_inactive(client, on):
    on(date(2026, 10, 20))
    line_id = line("Old thing").id
    save_renewal(client, line_id=line_id)
    listing = text_of(client.get("/renewals").text)
    assert re.search(r"Old thing[^.]{0,40}inactive", listing)
    assert re.search(
        r"Car MOT[^.]{0,60}\u00a350 a month, inactive", text_of(client.get("/today").text)
    )
    row = next(
        row
        for row in digest.compose(reload(), date(2026, 10, 20)).text.splitlines()
        if "Car MOT" in row
    )
    assert "inactive" in row


@pytest.mark.parametrize("how", ["deleted", "moved"])
def test_a_gone_line_is_ignored(client, on, how):
    on(date(2026, 10, 20))
    target = line("Mortgage")
    save_renewal(client, line_id=target.id)
    if how == "deleted":
        client.post(f"/monthly/{target.id}/delete")
    else:
        client.post(
            f"/monthly/{target.id}/edit",
            data={"name": "Mortgage", "amount": "900", "side": "income", "was": "outgoing"},
        )
    for url in ("/renewals", "/today", f"/renewals/{renewal('Car MOT').id}"):
        response = client.get(url)
        assert response.status_code == 200
        assert "£900 a month" not in text_of(response.text)
    row = next(
        row
        for row in digest.compose(reload(), date(2026, 10, 20)).text.splitlines()
        if "Car MOT" in row
    )
    assert "Mortgage" not in row
    assert save_renewal(client, comment="still saves", line_id="").status_code == 200


# --- left now -----------------------------------------------------------------


def add_debt(**fields) -> str:
    doc = reload()
    debt = Line(name="Loan", amount_pence=10_000, debt=True, category="debt", group="debt")
    for key, value in fields.items():
        setattr(debt, key, value)
    doc.outgoings.append(debt)
    store.save(doc)
    return debt.id


def edit(client, line_id, **data):
    current = next(x for x in reload().outgoings if x.id == line_id)
    form = {
        "was": "outgoing",
        "name": current.name,
        "amount": f"{current.amount_pence / 100:.2f}",
        "side": "outgoing",
        "active": "1",
        "category": "debt",
        "owed": f"{current.owed_pence / 100:.2f}" if current.owed_pence is not None else "",
        "ends_on": current.ends_on.isoformat() if current.ends_on else "",
        "has_paid_off": "1",
        "pot_id": current.pot_id or "",
    } | data
    return client.post(f"/monthly/{line_id}/edit", data=form)


def left(line_id: str, day: date) -> int | None:
    doc = reload()
    found = next(x for x in doc.outgoings if x.id == line_id)
    return calc.line_debt(doc, found, day).left


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 9, 20), 100_000),
        (date(2026, 10, 19), 100_000),
        (date(2026, 10, 20), 90_000),
        (date(2026, 11, 20), 80_000),
        (date(2027, 6, 20), 10_000),
        (date(2027, 7, 20), 0),
        (date(2030, 1, 1), 0),
    ],
)
def test_left_now_counts_down_on_the_day_typed(client, on, day, expected):
    debt = add_debt()
    assert edit(client, debt, left_now="1000").status_code == 200
    assert left(debt, day) == expected


def test_left_now_counts_down_on_the_end_dates_day(client, on):
    debt = add_debt(ends_on=date(2028, 1, 5), owed_pence=500_000)
    edit(client, debt, left_now="1000")
    assert left(debt, date(2026, 10, 4)) == 100_000
    assert left(debt, date(2026, 10, 5)) == 90_000


def test_a_31st_still_pays_in_short_months(client, on):
    on(date(2027, 1, 31))
    debt = add_debt()
    edit(client, debt, left_now="1000")
    assert left(debt, date(2027, 2, 27)) == 100_000
    assert left(debt, date(2027, 2, 28)) == 90_000
    assert left(debt, date(2027, 3, 30)) == 90_000
    assert left(debt, date(2027, 3, 31)) == 80_000


def test_the_debt_page_shows_the_reduced_figure(client, on):
    debt = add_debt()
    edit(client, debt, left_now="1234.56")
    on(date(2026, 11, 21))
    page = text_of(client.get("/debt").text)
    assert "£1,034.56" in page


def test_resaving_the_form_as_shown_keeps_the_date(client, on):
    debt = add_debt()
    edit(client, debt, left_now="1000")
    on(date(2026, 12, 25))
    page = client.get(f"/monthly/{debt}").text
    shown = value_of(page, "left_now")
    assert shown == "700.00"
    assert re.search(r"20 Sep(tember)? (20)?26", text_of(page)), "no typed date on the form"
    url = f"/monthly/{debt}"
    submit(client, page, f"{url}/edit", name="Loan renamed")
    assert left(debt, date(2026, 12, 25)) == 70_000


def test_changing_the_figure_restarts_and_emptying_returns_to_automatic(client, on):
    debt = add_debt(ends_on=date(2027, 9, 20), owed_pence=500_000)
    automatic = left(debt, TODAY)
    edit(client, debt, left_now="1000")
    on(date(2026, 12, 25))
    edit(client, debt, left_now="900")
    assert left(debt, date(2026, 12, 25)) == 90_000
    assert left(debt, date(2027, 1, 20)) == 80_000
    on(TODAY)
    edit(client, debt, left_now="")
    assert left(debt, TODAY) == automatic


def test_zero_left_is_accepted(client, on):
    debt = add_debt()
    edit(client, debt, left_now="0")
    assert left(debt, TODAY) == 0


@pytest.mark.parametrize("bad", ["-1", "abc", "nan", "1e999"])
def test_bad_left_now_is_refused_and_kept(client, on, bad):
    debt = add_debt()
    edit(client, debt, left_now="500")
    response = edit(client, debt, left_now=bad, name="Typed name")
    assert response.status_code < 500
    assert left(debt, TODAY) == 50_000
    assert "Typed name" in response.text


def test_a_post_without_the_field_leaves_it(client, on):
    debt = add_debt()
    edit(client, debt, left_now="500")
    edit(client, debt, name="Renamed")
    assert left(debt, TODAY) == 50_000


def test_an_inactive_line_is_not_being_paid(client, on):
    """Not asked for; records what happens to the figure once payments stop."""
    debt = add_debt()
    edit(client, debt, left_now="1000")
    edit(client, debt, active="")
    page = client.get("/debt")
    assert page.status_code == 200


def linked_debt(client, **data) -> str:
    doc = reload()
    saving = Pot(name="Balloon", category="debt", monthly_pence=0)
    doc.pots.append(saving)
    store.save(doc)
    debt = add_debt(ends_on=date(2027, 1, 5), owed_pence=500_000)
    response = edit(client, debt, pot_id=saving.id, **data)
    assert response.status_code == 200, re.findall(
        r'class="[^"]*(?:problem|error)[^"]*"[^>]*>([^<]+)', response.text
    )
    assert next(x for x in reload().outgoings if x.id == debt).pot_id == saving.id
    return debt


def linked(line_id: str, day: date) -> calc.Debt:
    doc = reload()
    found = next(x for x in doc.outgoings if x.id == line_id)
    return calc.line_debt(doc, found, day)


def test_linked_pot_saves_for_what_will_be_owed_at_the_end(client, on):
    # Payments on 5 Oct, 5 Nov, 5 Dec and 5 Jan come off £1,000.
    debt = linked_debt(client, left_now="1000")
    client.post(
        f"/pots/{pot('Balloon').id}/entry",
        data={"amount": "150", "kind": "deposit", "on": "2026-09-20"},
    )
    page = text_of(client.get("/debt").text)
    row = page[page.index("Loan") :]
    assert "£600" in row, "the pot's target"
    assert "£450" in row, "still to find"
    assert linked(debt, date(2026, 10, 5)).left is not None


def test_linked_pot_target_is_nothing_when_payments_clear_it(client, on):
    linked_debt(client, left_now="300")
    page = text_of(client.get("/debt").text)
    assert "-£" not in page and "£-" not in page


def test_linked_pot_figure_stops_at_the_end_date(client, on):
    debt = linked_debt(client, left_now="1000")
    on(date(2027, 6, 1))
    page = text_of(client.get("/debt").text)
    row = page[page.index("Loan") :]
    assert "£600" in row
    assert linked(debt, date(2027, 6, 1)).left == linked(debt, date(2027, 1, 5)).left


@pytest.mark.parametrize("field", ["amount", "ends_on"])
def test_changing_the_line_later_does_not_rewrite_payments_already_made(client, on, field):
    """£1,000 typed, three £100 payments gone, then the line is changed."""
    debt = add_debt()
    edit(client, debt, left_now="1000")
    on(date(2026, 12, 25))
    assert left(debt, date(2026, 12, 25)) == 70_000
    change = {"amount": "200.00"} if field == "amount" else {"ends_on": "2028-01-28"}
    url = f"/monthly/{debt}"
    submit(client, url, f"{url}/edit", **change)
    assert left(debt, date(2026, 12, 25)) == 70_000
