"""Taking a recorded payday back out."""

from __future__ import annotations

from datetime import date

import pytest
from test_forms import form, pot, reload, submit, visible

from finances import calc, integrity, store
from finances.model import Document, PaydayRun, PotEntry

TODAY = date(2026, 12, 29)


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


@pytest.fixture
def lived_in(client, stored: Document) -> Document:
    """November's payday, a December spend and a transfer, and no December payday yet."""
    paid = PotEntry(
        pot_id=pot(stored, "Car"), on=date(2026, 11, 28), amount_pence=5_000, kind="payday"
    )
    stored.pot_entries.append(paid)
    stored.payday_runs.append(
        PaydayRun(month="2026-11", run_on=date(2026, 11, 28), entry_ids=[paid.id])
    )
    store.save(stored)
    holidays, car = pot(stored, "Holidays"), pot(stored, "Car")
    client.post(f"/pots/{holidays}/entry", data={"amount": "9", "on": "2026-12-28"})
    client.post(f"/pots/{holidays}/transfer", data={"amount": "7", "to": car, "on": "2026-12-28"})
    return reload()


def remove(client, page: str = "/payday", month: str = "2026-12", **typed: str):
    run = reload().payday_run_for(month)
    assert run is not None
    return submit(client, page, f"/payday/runs/{run.id}/delete", **typed)


def asked_for(document: Document) -> list[str]:
    return [i.title for i in calc.attention(document, TODAY).items if i.href == "/payday"]


def test_removing_a_payday_takes_out_only_what_it_recorded(client, lived_in):
    submit(client, "/payday", "/payday/run")
    assert calc.pots_total(reload(), date.max) == calc.pots_total(lived_in, date.max) + 50_000
    assert asked_for(reload()) == []

    response = remove(client)
    assert response.status_code == 200 and "December's payday removed" in visible(response.text)
    assert reload() == lived_in
    assert asked_for(reload()) == ["Payday not yet run for December 2026"]

    submit(client, "/payday", "/payday/run")
    assert calc.pots_total(reload(), date.max) == calc.pots_total(lived_in, date.max) + 50_000


def test_the_other_months_payday_can_be_opened_and_removed(client, lived_in):
    submit(client, "/payday", "/payday/run")
    page = client.get("/payday").text
    tile = page.split('<a class="tile " href="')[1]
    assert "November" in visible(tile) and "£50 on 28 Nov" in visible(tile)
    november = client.get(tile.split('"')[0]).text
    assert "Payday already run for November" in visible(november)

    back = remove(client, november, "2026-11")
    assert [r.month for r in reload().payday_runs] == ["2026-12"]
    assert calc.pots_total(reload(), date.max) == calc.pots_total(lived_in, date.max) + 45_000
    # It comes back to November, ready to be recorded again.
    assert form(back.text, "/payday/run").fields["on"] == "2026-11-28"


def test_a_late_payday_removed_is_asked_for_again(client, lived_in, monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2027, 1, 2))
    submit(client, "/payday", "/payday/run")
    remove(client, "/payday?on=2026-12-28")
    assert reload() == lived_in
    assert "December's payday wasn't recorded" in visible(client.get("/payday").text)


def test_a_payday_changed_since_the_page_was_opened_asks_first(client, lived_in):
    """One pot's top-up was deleted in the ledger: the rest still goes, once it is seen."""
    submit(client, "/payday", "/payday/run")
    page = client.get("/payday").text
    paid = reload()
    run = paid.payday_run_for("2026-12")
    assert run is not None
    entry = next(e for e in paid.pot_entries if e.id == run.entry_ids[0])
    client.post(f"/pots/{entry.pot_id}/entry/{entry.id}/delete")

    refused = remove(client, page)
    assert refused.status_code == 409 and "Not removed" in visible(refused.text)
    assert reload().payday_run_for("2026-12") is not None
    remove(client, refused.text)
    assert reload() == lived_in


def test_removing_twice_removes_once(client, lived_in):
    submit(client, "/payday", "/payday/run")
    page = client.get("/payday").text
    action = next(a for a in form(page, "/payday/run").actions if "/runs/" in a)
    answers = [submit(client, page, action) for _ in range(2)]
    assert [a.status_code for a in answers] == [200, 200]
    assert answers[0].url == answers[1].url
    assert reload() == lived_in


def test_a_payday_recorded_as_nothing_can_be_removed(client, lived_in):
    zeros = {f"amount_{pot(lived_in, name)}": "0" for name in ("Holidays", "Car")}
    submit(client, "/payday", "/payday/run", **zeros)
    remove(client)
    assert reload() == lived_in
    assert integrity.check(reload()) == []


def test_removing_a_payday_takes_two_taps(client, lived_in):
    submit(client, "/payday", "/payday/run")
    actions = form(client.get("/payday").text, "/payday/run").actions
    (toggles,) = [t for a, t in actions.items() if "/runs/" in a]
    assert [t.strip() for t in toggles] == ["Remove this payday"]


def test_what_was_typed_elsewhere_is_kept_when_a_payday_is_removed(client, lived_in):
    submit(client, "/payday", "/payday/run")
    holidays = f"amount_{pot(lived_in, 'Holidays')}"
    bills = next(t for t in lived_in.transfers if t.amount_pence)
    response = remove(client, **{holidays: "600", f"transfer_{bills.id}": "1200"})
    assert form(response.text, "/payday/run").fields[holidays] == "600"
    assert "Remove this payday" not in response.text
    kept = "December's payday removed. The top-ups you typed are still here, not recorded."
    assert kept in visible(response.text)
    after = reload()
    assert after.payday_run_for("2026-12") is None
    assert next(t for t in after.transfers if t.id == bills.id).amount_pence == 120_000
