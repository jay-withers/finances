"""Moving money between savings pots."""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import date

import pytest
from appkit import integrity as kit
from test_forms import submit

from finances import calc, digest, integrity, store
from finances.model import Document, PaydayRun, Pot, PotEntry

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


def _text(fragment: str) -> str:
    text = html_lib.unescape(re.sub(r"<[^>]*>", " ", fragment))
    return " ".join(text.replace("\u2060", "").split())


def _pot(document: Document, name: str) -> Pot:
    return next(p for p in document.pots if p.name == name)


def _balance(name: str) -> int:
    document = store.load()[0]
    return calc.pot_balance(document, _pot(document, name).id, date.max)


def _transfer(client, stored: Document, source: str, dest: str, **fields: str):
    data = {"to": _pot(stored, dest).id, "amount": "100", "on": "2026-09-10", "note": "", **fields}
    return client.post(
        f"/pots/{_pot(stored, source).id}/transfer", data=data, headers={"accept": "text/html"}
    )


def _sides() -> list[PotEntry]:
    return [e for e in store.load()[0].pot_entries if e.transfer_id]


# --- 1. making one --------------------------------------------------------------


def test_a_pot_offers_a_transfer_to_the_other_pots_dated_today(client, stored):
    holidays, car = _pot(stored, "Holidays"), _pot(stored, "Car")
    page = client.get(f"/pots/{holidays.id}/transfer").text
    form = page.split(f'action="/pots/{holidays.id}/transfer"')[1].split("</form>")[0]
    assert f'value="{car.id}"' in form
    assert f'value="{holidays.id}"' not in form
    assert f'value="{TODAY.isoformat()}"' in form
    assert 'name="note"' in form


def test_a_transfer_moves_the_amount_and_leaves_the_total_alone(client, stored):
    total = calc.pots_total(stored, date.max)
    response = _transfer(client, stored, "Holidays", "Car", amount="100.50", note=" tyres ")
    assert response.status_code == 200
    assert _balance("Holidays") == 127_500 - 10_050
    assert _balance("Car") == -10_000 + 10_050
    assert calc.pots_total(store.load()[0], date.max) == total
    assert [(e.on, e.note) for e in _sides()] == [(date(2026, 9, 10), "tyres")] * 2


def test_the_whole_balance_can_be_transferred(client, stored):
    _transfer(client, stored, "Holidays", "Car", amount="1275")
    assert _balance("Holidays") == 0


def test_an_archived_pot_still_holding_money_can_be_emptied_by_transfer(client, stored):
    _pot(stored, "Holidays").archived = True
    store.save(stored, store.load()[1])
    _transfer(client, stored, "Holidays", "Car", amount="1275")
    assert _balance("Holidays") == 0


def test_a_transfer_stores_no_new_entry_kind_and_nothing_on_other_entries(client, stored):
    """An older release has to load the document, and drop only what is set."""
    raw = store.load()[0].to_json()

    def previous_release(document: Document) -> str:
        data = json.loads(document.to_json())
        for entry in data["pot_entries"]:
            entry.pop("transfer_id", None)
        return json.dumps(data)

    parse = integrity.parse
    assert kit.roundtrip(raw.encode(), parse, previous_release) == []
    _transfer(client, stored, "Holidays", "Car")
    assert {e.kind for e in _sides()} == {"adjustment"}
    assert integrity.check(store.load()[0]) == []


def _submit_twice(client, stored: Document, **second: str) -> None:
    """One page's form, sent twice, as a double tap or a resubmit does."""
    holidays, car = _pot(stored, "Holidays"), _pot(stored, "Car")
    url = f"/pots/{holidays.id}"
    page = client.get(f"{url}/transfer").text
    action = f"{url}/transfer"
    for changes in ({}, second):
        typed = {"amount": "1275", "to": car.id, **changes}
        assert submit(client, page, action, **typed).status_code == 200


def test_a_transfer_submitted_twice_moves_the_money_once(client, stored):
    _submit_twice(client, stored)
    assert len(_sides()) == 2
    assert _balance("Holidays") == 0


def test_a_different_transfer_from_the_same_page_is_still_made(client, stored):
    holidays, car = _pot(stored, "Holidays"), _pot(stored, "Car")
    url = f"/pots/{holidays.id}"
    page = client.get(f"{url}/transfer").text
    for amount in ("100", "200"):
        submit(client, page, f"{url}/transfer", amount=amount, to=car.id)
    assert len(_sides()) == 4
    assert _balance("Holidays") == 127_500 - 30_000


# --- 2. the ledger --------------------------------------------------------------


def test_each_pots_ledger_names_the_other_pot(client, stored):
    _transfer(client, stored, "Holidays", "Car", note="tyres")
    out = _text(client.get(f"/pots/{_pot(stored, 'Holidays').id}/ledger").text)
    into = _text(client.get(f"/pots/{_pot(stored, 'Car').id}/ledger").text)
    assert "To Car tyres -£100" in out
    assert "From Holidays tyres £100" in into
    by_month = _text(client.get("/pots/months").text)
    assert "Holidays To Car · tyres" in by_month
    assert "Car From Holidays · tyres" in by_month


def test_a_months_totals_call_a_transfer_neither_in_out_nor_corrected(client, stored):
    _transfer(client, stored, "Holidays", "Car")
    document = store.load()[0]
    month = calc.ledger_months(document.entries_for(_pot(document, "Holidays").id), date.max)[0]
    assert (month.paid_in, month.paid_out, month.adjusted) == (0, 0, 0)
    assert month.transferred == -10_000
    assert month.closing == 117_500
    page = _text(client.get(f"/pots/{_pot(stored, 'Holidays').id}/ledger").text)
    assert "transferred -£100" in page


# --- 3. deleting ----------------------------------------------------------------


@pytest.mark.parametrize("side", ["Holidays", "Car"])
def test_deleting_either_side_removes_both(client, stored, side):
    _transfer(client, stored, "Holidays", "Car")
    pot = _pot(stored, side)
    entry = next(e for e in _sides() if e.pot_id == pot.id)
    client.post(f"/pots/{pot.id}/entry/{entry.id}/delete")
    assert _sides() == []
    assert (_balance("Holidays"), _balance("Car")) == (127_500, -10_000)


def test_the_delete_step_says_both_sides_go(client, stored):
    _transfer(client, stored, "Holidays", "Car")
    page = _text(client.get(f"/pots/{_pot(stored, 'Holidays').id}/ledger").text)
    assert "Yes, delete -£100 here and in Car" in page


# --- 4. refusals ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"amount": "0"}, "zero"),
        ({"amount": ""}, "Type an amount"),
        ({"amount": "lots"}, "isn't a number"),
        ({"amount": "-5"}, "can't be negative"),
        ({"amount": "1275.01"}, "Holidays held £1,275 on 10 Sep 2026"),
        ({"to": ""}, "Pick a pot"),
        ({"to": "ffffffff"}, "no longer exists"),
        ({"on": "0026-01-01"}, "Check the year"),
    ],
)
def test_a_bad_transfer_is_refused_and_what_was_typed_is_kept(client, stored, fields, reason):
    typed = {"note": "keep me", **fields}
    response = _transfer(client, stored, "Holidays", "Car", **typed)
    assert response.status_code == 422
    assert reason in html_lib.unescape(response.text)
    assert 'value="keep me"' in response.text
    assert _sides() == []


def test_a_transfer_to_the_same_pot_is_refused(client, stored):
    holidays = _pot(stored, "Holidays")
    response = _transfer(client, stored, "Holidays", "Car", to=holidays.id)
    assert response.status_code == 422
    assert "different pot" in response.text
    assert _sides() == []


def test_a_transfer_to_an_archived_pot_is_refused(client, stored):
    stored.pots.append(Pot(name="Closed", archived=True))
    store.save(stored, store.load()[1])
    response = _transfer(client, stored, "Holidays", "Closed")
    assert response.status_code == 422
    assert "Closed is archived" in response.text
    assert _sides() == []


def test_a_refused_transfer_keeps_the_destination_picked(client, stored):
    car = _pot(stored, "Car")
    response = _transfer(client, stored, "Holidays", "Car", amount="0")
    assert re.search(rf'value="{car.id}"\s+selected', response.text)


def test_a_transfer_from_a_pot_that_is_gone_says_so(client, stored):
    response = client.post(
        "/pots/ffffffff/transfer",
        data={"to": _pot(stored, "Car").id, "amount": "1", "on": "2026-09-10"},
    )
    assert response.status_code == 404


# --- 5. nowhere to send it ------------------------------------------------------


@pytest.mark.parametrize("others", [[], [Pot(name="Closed", archived=True)]])
def test_there_is_no_transfer_form_without_a_second_pot(client, others):
    only = Pot(name="Only")
    store.save(Document(pots=[only, *others]), store.load()[1])
    page = client.get(f"/pots/{only.id}").text
    assert "/transfer" not in page


# --- 6. it is not spending or saving --------------------------------------------


def test_a_transfer_is_not_counted_as_money_in_or_out(client, stored):
    before_flows = calc.monthly_flows(stored, TODAY)
    before_health = {h.pot.id: h.average_net for h in calc.pot_health(stored, date(2026, 10, 5))}
    _transfer(client, stored, "Holidays", "Car")
    after = store.load()[0]
    assert len(_sides()) == 2
    assert calc.monthly_flows(after, TODAY) == before_flows
    assert {h.pot.id: h.average_net for h in calc.pot_health(after, date(2026, 10, 5))} == (
        before_health
    )


def test_a_transfer_is_one_recent_movement_naming_both_pots(client, stored):
    _transfer(client, stored, "Holidays", "Car", on="2026-09-19", note="tyres")
    document = store.load()[0]
    (move,) = [m for m in calc.recent_movements(document, TODAY) if "Transfer" in m.label]
    assert move.label == "Transfer · Holidays to Car · tyres"
    assert move.amount_pence == 10_000
    assert move.href == f"/pots/{_pot(document, 'Holidays').id}"
    assert "Transfer · Holidays to Car" in digest.compose(document, TODAY).text


def test_a_transfer_leaves_a_payday_run_alone(client, stored):
    holidays = _pot(stored, "Holidays")
    entry = PotEntry(pot_id=holidays.id, on=date(2026, 9, 5), amount_pence=500, kind="payday")
    stored.pot_entries.append(entry)
    stored.payday_runs.append(PaydayRun(month="2026-09", run_on=entry.on, entry_ids=[entry.id]))
    store.save(stored, store.load()[1])
    _transfer(client, stored, "Holidays", "Car")
    document = store.load()[0]
    assert len(_sides()) == 2
    assert calc.run_amounts(document, document.payday_runs[0]) == {holidays.id: 500}


def test_a_changed_transfer_from_the_same_page_is_made_once_when_tapped_twice(client, stored):
    """The browser's Back button returns the form with the id it was sent under."""
    holidays, car = _pot(stored, "Holidays"), _pot(stored, "Car")
    url = f"/pots/{holidays.id}"
    page = client.get(f"{url}/transfer").text
    for amount in ("100", "200", "200"):
        submit(client, page, f"{url}/transfer", amount=amount, to=car.id)
    assert _balance("Holidays") == 127_500 - 30_000
