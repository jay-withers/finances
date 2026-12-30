"""A pension's growth is worked out from its valuations, never read from what was stored."""

from __future__ import annotations

import json
from datetime import date

import pytest
from test_lost_figures import _fixed_today, open_page, reload  # noqa: F401
from test_stale_edits import save

from finances import calc, mcp
from finances.model import WealthAccount, WealthSnapshot
from finances.money import format_money


@pytest.fixture
def fund(client):
    """£10,500 mistyped as £1,000, then £11,000 a year on with the growth stored then."""

    def add(document) -> None:
        document.wealth_accounts.append(
            WealthAccount(id="aaaaaaaa", company="Fund", target_retirement_year=2036)
        )
        for i, (on, pence, growth) in enumerate(
            (
                (date(2025, 9, 19), 100_000, None),
                (date(2026, 9, 19), 1_100_000, 10.0),
            )
        ):
            document.wealth_snapshots.append(
                WealthSnapshot(
                    id=f"{i:08x}",
                    account_id="aaaaaaaa",
                    as_of=on,
                    current_pence=pence,
                    year_growth=growth,
                )
            )

    save(add)
    return client


def delete(client, snapshot: str) -> None:
    client.post(f"/wealth/aaaaaaaa/snapshot/{snapshot}/delete")


def growth() -> float | None:
    history = reload().snapshots_for("aaaaaaaa")
    return calc.year_growth(history, history[0])


def test_correcting_a_valuation_corrects_the_growth_and_everything_from_it(fund):
    delete(fund, "00000000")
    fund.post("/wealth/aaaaaaaa/snapshot", data={"as_of": "2025-09-19", "current": "10500"})
    assert growth() == pytest.approx(0.0477, abs=0.0001)
    pot = round(1_100_000 * (1 + (growth() or 0)) ** 10)
    shown = format_money(pot)
    account = open_page(fund, "/wealth/aaaaaaaa").text
    assert "Year growth 4.77%" in account and shown in account
    assert shown in open_page(fund, "/wealth").text
    page = json.loads(mcp.pensions())
    assert page["retirement_estimate_total_pence"] == pot
    newest = next(s for s in page["wealth_snapshots"] if s["id"] == "00000001")
    assert newest["year_growth"] == pytest.approx(growth())


def test_opening_the_pages_leaves_an_old_stored_growth_alone(fund):
    before = reload()
    open_page(fund, "/wealth/aaaaaaaa")
    mcp.pensions()
    assert reload() == before
    assert before.wealth_snapshots[-1].year_growth == 10.0


def test_a_new_valuation_stores_no_growth(fund):
    fund.post("/wealth/aaaaaaaa/snapshot", data={"as_of": "2026-09-20", "current": "11000"})
    assert reload().wealth_snapshots[-1].year_growth is None
    assert growth() is not None


def test_a_first_valuations_growth_typed_in_the_spreadsheet_is_used(fund):
    def typed(document) -> None:
        document.wealth_snapshots = [
            s for s in document.wealth_snapshots if s.account_id != "aaaaaaaa"
        ] + [
            WealthSnapshot(
                account_id="aaaaaaaa",
                as_of=date(2026, 9, 1),
                current_pence=1_000_000,
                year_growth=0.07,
            )
        ]

    save(typed)
    assert growth() == 0.07
    assert "Year growth 7.00%" in open_page(fund, "/wealth/aaaaaaaa").text


def test_growth_the_app_once_stored_goes_with_the_valuation_it_came_from(fund):
    """Left alone it would pass for one typed in the spreadsheet."""

    def as_the_app_stored_it(document) -> None:
        history = document.snapshots_for("aaaaaaaa")
        history[0].year_growth = calc.annualised_growth(history, 1_100_000, history[0].as_of)

    save(as_the_app_stored_it)
    delete(fund, "00000000")
    assert growth() is None
    assert "Year growth" not in open_page(fund, "/wealth/aaaaaaaa").text


def test_any_growth_stored_beside_an_earlier_valuation_goes_on_a_delete(fund):
    """It may be left from an old mistake, so none is shown rather than a wrong one."""
    save(lambda d: setattr(d.wealth_snapshots[-1], "year_growth", 0.07))
    delete(fund, "00000000")
    assert growth() is None
    assert "Year growth" not in open_page(fund, "/wealth/aaaaaaaa").text


def test_deleting_a_valuation_keeps_the_first_ones_typed_growth(fund):
    save(lambda d: setattr(d.wealth_snapshots[-2], "year_growth", 0.07))
    delete(fund, "00000001")
    assert growth() == 0.07


def test_a_delete_that_finds_nothing_clears_nothing(fund):
    before = reload()
    delete(fund, "99999999")
    assert reload() == before


def test_a_stored_growth_is_never_used_with_an_earlier_valuation(fund):
    """Even when none can be worked out: too big a jump in a day."""
    save(lambda d: d.wealth_snapshots[-2].__dict__.update(as_of=date(2026, 9, 18), current_pence=1))
    assert growth() is None
