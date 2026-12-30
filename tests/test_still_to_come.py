"""An entry dated ahead is left out of every balance until its own day, and shown beside it."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from test_lost_figures import open_page, pot_id, reload
from test_stale_edits import save

from finances import digest, mcp
from finances.model import PotEntry

TODAY = date(2026, 9, 20)
LATER = date(2026, 9, 25)  # the same month, which Insights once counted at once
COMING = "£500 still to come"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    def on(day: date) -> None:
        monkeypatch.setattr("finances.api.routes._today", lambda: day)
        monkeypatch.setattr(mcp, "_today", lambda: day)

    on(TODAY)
    return on


@pytest.fixture
def ahead(client):
    """Holidays holds £1,275, with £500 more on the 25th."""
    coming(500_00)
    return client


def coming(pence: int, name: str = "Holidays", on: date = LATER) -> None:
    save(
        lambda d: d.pot_entries.append(
            PotEntry(
                pot_id=pot_id(name),
                on=on,
                amount_pence=pence,
                kind="spend" if pence < 0 else "deposit",
            )
        )
    )


def test_every_page_gives_todays_balance_with_the_rest_beside_it(ahead):
    pot = f"/pots/{pot_id('Holidays')}"
    for path in ("/", "/pots", "/insights/balance"):
        text = open_page(ahead, path).text
        assert "£7,475" in text and "£7,975" not in text, path
        assert COMING in text, path
    for path in (pot, "/payday", "/insights/trends"):
        text = open_page(ahead, path).text
        assert "£1,275" in text and "£1,775" not in text, path
        assert COMING in text, path


def test_it_counts_from_its_own_day(ahead, clock):
    clock(LATER - timedelta(days=1))
    assert "£7,475" in open_page(ahead, "/pots").text
    clock(LATER)
    for path in ("/", "/pots", "/insights/balance"):
        text = open_page(ahead, path).text
        assert "£7,975" in text and "still to come" not in text, path


def test_the_email_and_mcp_say_the_same(ahead):
    email = digest.compose(reload(), TODAY)
    for text in (email.text, email.html, mcp.finances_summary()):
        assert "£7,475" in text and COMING in text
    pots = json.loads(mcp.savings_pots())
    [holidays] = [p for p in pots["pots"] if p["name"] == "Holidays"]
    assert (holidays["balance_pence"], holidays["still_to_come_pence"]) == (127_500, 50_000)
    assert (pots["total_pence"], pots["still_to_come_pence"]) == (747_500, 50_000)
    listed = json.loads(mcp.pot_entries(pot="Holidays"))["pot_entries"]
    assert [e["still_to_come"] for e in listed][:2] == [True, False]
    months = json.loads(mcp.savings_by_month())["months"]
    assert [(m["month"], m["still_to_come"], m["closing_pence"]) for m in months[:2]] == [
        ("2026-09", True, 797_500),
        ("2026-09", False, 747_500),
    ]


BOTH = "£500 still to come, £3,000 still to go out"


def test_money_in_and_out_are_shown_apart_everywhere(ahead):
    coming(-3_000_00)
    pot = f"/pots/{pot_id('Holidays')}"
    for path in ("/", "/pots", pot, "/payday", "/insights/balance", "/insights/trends"):
        assert BOTH in open_page(ahead, path).text, path
    email = digest.compose(reload(), TODAY)
    for text in (email.text, email.html, mcp.finances_summary()):
        assert BOTH in text
    pots = json.loads(mcp.savings_pots())
    for figures in (pots, next(p for p in pots["pots"] if p["name"] == "Holidays")):
        ahead_of_it = (figures["still_to_come_pence"], figures["still_to_go_out_pence"])
        assert ahead_of_it == (50_000, -300_000)


def test_equal_amounts_in_and_out_are_still_shown(ahead):
    coming(-500_00)
    assert "£500 still to come, £500 still to go out" in open_page(ahead, "/pots").text


def test_a_booked_transfer_is_on_each_pot_but_not_in_the_total(client):
    assert not transfer(client, "100", LATER).refused
    assert "£100 still to go out" in open_page(client, f"/pots/{pot_id('Holidays')}").text
    assert "£100 still to come" in open_page(client, f"/pots/{pot_id('Car')}").text
    assert "still to" not in open_page(client, "/").text
    pots = json.loads(mcp.savings_pots())
    assert (pots["still_to_come_pence"], pots["still_to_go_out_pence"]) == (0, 0)


def test_the_ledger_keeps_it_apart_and_can_delete_it(ahead):
    path = f"/pots/{pot_id('Holidays')}/ledger"
    page = open_page(ahead, path)
    assert "September 2026 · still to come" in page.text
    entry = reload().pot_entries[-1].id
    page.press(f"/pots/{pot_id('Holidays')}/entry/{entry}/delete")
    assert entry not in [e.id for e in reload().pot_entries]


def test_a_spend_dated_ahead_does_not_make_a_pot_overdrawn_yet(client, clock):
    coming(-1_300_00)
    assert "Holidays is overdrawn" not in open_page(client, "/today").text
    assert "£1,300 still to go out" in open_page(client, "/pots").text
    clock(LATER)
    assert "Holidays is overdrawn" in open_page(client, "/today").text


def transfer(client, amount: str, on: date):
    path = f"/pots/{pot_id('Holidays')}/transfer"
    return open_page(client, path).press(path, amount=amount, to=pot_id("Car"), on=on.isoformat())


def test_a_transfer_today_cant_use_money_still_to_come(ahead):
    refused = transfer(ahead, "1500", TODAY)
    assert refused.refused and "Holidays holds £1,275, less than that." in refused.text


def test_a_transfer_dated_ahead_can_use_what_will_be_there(ahead):
    refused = transfer(ahead, "1800", LATER)
    assert "Holidays will hold £1,775 on 25 Sep 2026, less than that." in refused.text
    assert not transfer(ahead, "1500", LATER).refused
    assert "£7,475" in open_page(ahead, "/pots").text


def test_a_pot_with_entries_to_come_cant_be_archived(client):
    path = f"/pots/{pot_id('Holidays')}/edit"
    coming(-1_275_00, on=TODAY)
    coming(500_00)
    refused = open_page(client, path).press(path, tick=("archived",))
    assert refused.refused and "still to come" in refused.text
    assert not reload().pots[0].archived


def test_an_archived_pot_with_money_to_come_is_still_listed(client):
    coming(-1_275_00, on=TODAY)
    coming(500_00)
    save(lambda d: setattr(d.pots[0], "archived", True))
    assert "Holidays" in open_page(client, "/pots").text


def test_a_debt_pot_counts_only_what_it_holds_today(client):
    def owe(document) -> None:
        document.pots[0].set_purpose("debt")
        document.pots[0].owed_pence = 2_000_00

    save(owe)
    coming(500_00)
    text = open_page(client, "/debt").text
    assert "Left £725" in text and COMING in text
    [debt] = [d for d in json.loads(mcp.debts())["debts"] if d["pot"]]
    assert debt["left_pence"] == 72_500


def test_nothing_is_stored_by_looking(ahead):
    before = reload()
    for path in ("/", "/pots", "/pots/months", "/insights/balance", "/debt"):
        open_page(ahead, path)
    assert reload() == before


def to_move(client) -> str:
    text = open_page(client, f"/pots/{pot_id('Holidays')}").text
    return text[text.index("Move money") :][:30]


def test_a_transfer_today_cant_use_money_booked_to_leave(client):
    coming(-500_00)
    assert "£775 to move" in to_move(client)
    refused = transfer(client, "800", TODAY)
    assert refused.refused
    assert (
        "Holidays holds £1,275, but £500 is booked to leave on 25 Sep 2026."
        " £775 is free to move." in refused.text
    )
    assert not transfer(client, "775", TODAY).refused
    assert "nothing to move" in to_move(client)


def test_the_lowest_day_ahead_is_what_is_free_not_the_last(client):
    coming(-500_00)
    coming(2_000_00, on=date(2026, 10, 1))
    coming(-100_00, on=date(2026, 9, 28))
    assert "£675 to move" in to_move(client)
    refused = transfer(client, "700", TODAY)
    assert "£100 is booked to leave on 28 Sep 2026. £675 is free to move." in refused.text


def test_a_transfer_dated_ahead_leaves_what_is_booked_after_it(client):
    coming(-500_00, on=date(2026, 10, 5))
    refused = transfer(client, "800", LATER)
    assert (
        "Holidays will hold £1,275 on 25 Sep 2026, but £500 is booked to leave on 5 Oct 2026."
        in refused.text
    )


def test_a_booked_spend_is_named_by_its_note(client):
    coming(-500_00)
    save(lambda d: setattr(d.pot_entries[-1], "note", "Flights"))
    refused = transfer(client, "800", TODAY)
    assert "but £500 (Flights) is booked to leave on 25 Sep 2026." in refused.text


def test_a_pot_already_short_can_still_be_given_money(client):
    coming(-1_300_00)
    assert "nothing to move" in to_move(client)
    refused = transfer(client, "10", TODAY)
    assert refused.refused and "Nothing is free to move." in refused.text
    path = f"/pots/{pot_id('Savings')}/transfer"
    given = open_page(client, path).press(
        path, amount="25", to=pot_id("Holidays"), on=TODAY.isoformat()
    )
    assert not given.refused, given.text


def test_a_transfer_dated_back_cant_use_money_that_came_later(client):
    """Or the ledger would show the pot overdrawn in between."""
    coming(600_00, on=date(2026, 9, 15))
    refused = transfer(client, "1500", date(2026, 9, 10))
    assert "Holidays held £1,275 on 10 Sep 2026, less than that." in refused.text
    assert not transfer(client, "1500", TODAY).refused
