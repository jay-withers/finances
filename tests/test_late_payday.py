"""A payday recorded late: whose month it is, and until when it is asked for."""

from __future__ import annotations

from datetime import date

import pytest
from test_forms import form, pot, reload, submit, visible

from finances import calc, store
from finances.model import Document, PaydayRun

NEW_YEAR = date(2027, 1, 2)


@pytest.fixture
def clock(monkeypatch):
    """Sets the day the pages think it is."""

    def on(day: date) -> None:
        monkeypatch.setattr("finances.api.routes._today", lambda: day)

    on(NEW_YEAR)
    return on


@pytest.fixture
def behind(stored: Document, clock) -> Document:
    """November's payday was recorded, December's wasn't."""
    stored.payday_runs.append(PaydayRun(month="2026-11", run_on=date(2026, 11, 28)))
    store.save(stored, store.load()[1])
    return stored


def asked_for(document: Document, today: date) -> list[str]:
    items = calc.attention(document, today).items
    return [i.title for i in items if i.href == "/payday"]


@pytest.mark.parametrize(
    ("today", "asked"),
    [
        (date(2026, 12, 27), []),
        (date(2026, 12, 28), ["Payday not yet run for December 2026"]),
        (date(2027, 1, 1), ["Payday not yet run for December 2026"]),
        (date(2027, 1, 27), ["Payday not yet run for December 2026"]),
        (date(2027, 1, 28), ["Payday not yet run for January 2027"]),
    ],
)
def test_a_missed_payday_is_asked_for_until_the_next_one(behind, today, asked):
    assert asked_for(behind, today) == asked


def test_a_month_before_the_first_recorded_payday_is_not_asked_for(stored):
    assert asked_for(stored, NEW_YEAR) == []
    stored.payday_runs.append(PaydayRun(month="2027-01", run_on=NEW_YEAR))
    assert asked_for(stored, NEW_YEAR) == []


# --- recording it -------------------------------------------------------------


def runs(document: Document) -> dict[str, tuple[date, int]]:
    """Each month recorded: when, and what it put in the pots."""
    return {
        r.month: (r.run_on, sum(calc.run_amounts(document, r).values()))
        for r in document.payday_runs
    }


def test_a_payday_done_late_is_the_missed_months_and_the_next_is_kept_beside_it(
    client, behind, clock
):
    submit(client, "/payday", "/payday/run", **{f"amount_{pot(behind, 'Car')}": "60"})
    after = reload()
    assert runs(after)["2026-12"] == (NEW_YEAR, 51_000)
    assert asked_for(after, date(2027, 1, 27)) == []
    assert asked_for(after, date(2027, 1, 28)) == ["Payday not yet run for January 2027"]

    clock(date(2027, 1, 28))
    submit(client, "/payday", "/payday/run")
    assert runs(reload()) == {
        "2026-11": (date(2026, 11, 28), 0),
        "2026-12": (NEW_YEAR, 51_000),
        "2027-01": (date(2027, 1, 28), 50_000),
    }


def test_the_page_says_it_is_recording_the_missed_month(client, behind):
    page = visible(client.get("/payday").text)
    assert "Payday · December 2026" in page
    assert "December's payday wasn't recorded" in page
    assert "Record December's payday" in page


CHOOSE = "Open January's instead"


def link(html: str, words: str) -> str:
    found = [a.split('"')[0] for a in html.split('<a class="btn ghost" href="') if words in a]
    assert len(found) == 1, f"{len(found)} links say {words}"
    return found[0].replace("&amp;", "&")


def test_this_month_can_be_recorded_instead_and_the_missed_one_after(client, behind):
    page = client.get(link(client.get("/payday").text, CHOOSE)).text
    assert "Payday · January 2027" in visible(page)
    submit(client, page, "/payday/run")
    assert runs(reload())["2027-01"] == (NEW_YEAR, 50_000)
    assert "2026-12" not in runs(reload())

    submit(client, "/payday", "/payday/run")
    assert runs(reload())["2026-12"] == runs(reload())["2027-01"] == (NEW_YEAR, 50_000)


@pytest.mark.parametrize("action", ["/payday/transfers", "/payday/run"])
def test_a_page_sent_back_keeps_the_month_it_was_for(client, behind, action):
    """Saved with a top-up typed, or refused for a blank date."""
    first = client.get("/payday").text
    pages = {"December": first, "January": client.get(link(first, CHOOSE)).text}
    for month, page in pages.items():
        typed = {f"amount_{pot(behind, 'Car')}": "60"} | ({"on": ""} if "run" in action else {})
        back = submit(client, page, action, **typed).text
        assert f"Payday · {month}" in visible(back)
        submit(client, back, "/payday/run", on="2027-01-02")
    assert runs(reload())["2026-12"] == runs(reload())["2027-01"] == (NEW_YEAR, 51_000)


def test_saving_the_transfers_on_this_months_page_comes_back_to_it(client, behind):
    page = client.get(link(client.get("/payday").text, CHOOSE)).text
    back = submit(client, page, "/payday/transfers").text
    assert "Payday · January 2027" in visible(back)


def test_a_late_paydays_date_in_another_month_asks_first(client, behind):
    response = submit(client, "/payday", "/payday/run", on="2026-10-28")
    assert response.status_code == 409
    assert "Record it as October's?" in visible(response.text)
    assert reload() == behind
    submit(client, response.text, "/payday/run")
    assert list(runs(reload())) == ["2026-11", "2026-10"]


@pytest.mark.parametrize("on", ["2027-01-02", "2027-01-05", "2026-12-29"])
def test_a_late_payday_is_corrected_without_touching_the_next(client, behind, on):
    submit(client, "/payday", "/payday/run")
    submit(client, "/payday", "/payday/run")  # January's, on the same day
    page = client.get("/payday?on=2026-12-28").text
    assert "Payday already run for December" in visible(page)
    assert form(page, "/payday/run").fields["on"] == "2027-01-02"
    submit(client, page, "/payday/run", on=on, **{f"amount_{pot(behind, 'Car')}": "60"})
    after = runs(reload())
    assert after["2026-12"] == (date.fromisoformat(on), 51_000)
    assert after["2027-01"] == (NEW_YEAR, 50_000)


def test_a_late_payday_tapped_twice_is_recorded_once(client, behind):
    page = client.get("/payday").text
    for _ in range(2):
        assert submit(client, page, "/payday/run").status_code == 200
    assert list(runs(reload())) == ["2026-11", "2026-12"]


def test_the_home_tile_names_the_missed_month(client, behind):
    tile = client.get("/").text.split('href="/payday"')[1].split("</a>")[0]
    assert "Not yet run" in tile and "for December" in tile


# --- the month the page names is the one that counts --------------------------


def asked(response, *months: str) -> None:
    """Refused with a question that names both months, and nothing stored."""
    assert response.status_code == 409
    question = visible(response.text).split("Not recorded yet:")[1][:200]
    assert all(month in question for month in months), question


@pytest.mark.parametrize("on", ["2027-01-02", "2027-01-27"])
@pytest.mark.parametrize("address", ["/payday", "/payday?on=2026-12-28"])
def test_a_december_page_given_an_early_january_date_is_decembers(
    client, behind, clock, address, on
):
    clock(date(2026, 12, 31))
    html = client.get(address).text
    clock(date.fromisoformat(on))
    submit(client, html, "/payday/run", on=on)
    assert runs(reload())["2026-12"][0] == date.fromisoformat(on)
    assert "2027-01" not in runs(reload())


@pytest.mark.parametrize("on", ["2027-01-28", "2027-02-01", "2026-11-28"])
def test_any_other_month_asks_first_and_then_records_the_one_asked_about(client, behind, on):
    stored = reload()
    response = submit(client, "/payday", "/payday/run", on=on)
    asked(response, "December", f"{date.fromisoformat(on):%B}")
    assert reload() == stored
    submit(client, response.text, "/payday/run")
    assert runs(reload())[on[:7]][0] == date.fromisoformat(on)
    assert "2026-12" not in runs(reload())


def test_a_january_page_given_a_december_date_asks_first(client, behind):
    page = client.get("/payday?on=2027-01-02").text
    asked(submit(client, page, "/payday/run", on="2026-12-30"), "January", "December")
    assert reload() == behind


def test_a_recorded_month_given_the_next_ones_date_asks_first(client, behind, clock):
    clock(date(2026, 12, 29))
    submit(client, "/payday", "/payday/run")
    before = reload()
    page = client.get("/payday").text
    asked(submit(client, page, "/payday/run", on="2027-01-02"), "December", "January")
    assert reload() == before


def test_saving_the_transfers_never_changes_the_month_named(client, behind):
    typed = {f"amount_{pot(behind, 'Car')}": "60"}
    page = submit(client, "/payday", "/payday/transfers", on="2026-11-30", **typed).text
    assert "Payday · December 2026" in visible(page)
    submit(client, page, "/payday/run", on="2027-01-02")
    assert runs(reload())["2026-12"] == (NEW_YEAR, 51_000)


@pytest.mark.parametrize("month", ["", "soon", "2026-13", "0000-01"])
def test_a_page_that_names_no_month_goes_by_its_date(client, behind, month):
    submit(client, "/payday", "/payday/run", month=month)
    assert "2027-01" in runs(reload())


# --- naming the month ---------------------------------------------------------


def said(html: str) -> str:
    return visible(html.split('role="status"')[1].split("</p>")[0].partition(">")[2]).strip()


def test_the_button_and_the_confirmation_name_the_month(client, behind, clock):
    clock(date(2027, 1, 28))
    page = client.get("/payday").text
    assert "Record January's payday" in visible(page)
    answer = submit(client, page, "/payday/run").text
    assert said(answer).startswith("January's payday recorded")


def test_a_late_paydays_confirmation_leads_to_removing_it(client, behind):
    answer = submit(client, "/payday", "/payday/run").text
    assert said(answer).startswith("December's payday recorded")
    page = client.get(answer.split('role="status"')[1].split('href="')[1].split('"')[0]).text
    assert "Yes, delete December's payday" in visible(page)
    # Shown once.
    assert 'role="status"' not in client.get("/pots").text


def test_a_refusal_names_the_month(client, behind):
    bills = next(t for t in behind.transfers if t.amount_pence)
    page = submit(client, "/payday", "/payday/run", **{f"transfer_{bills.id}": "-5"}).text
    assert "December's payday not recorded. Bills account can't be negative." in visible(page)


def test_opening_the_other_month_says_what_is_typed_stays_behind(client, behind):
    page = visible(client.get("/payday").text)
    assert "Open January's instead" in page
    assert "without anything typed on this one" in page


@pytest.mark.parametrize("cookie", ["payday.0.2026-13", "payday.0.<b>", "payday.0.", "payday"])
def test_a_confirmation_cookie_that_is_not_ours_says_nothing(client, behind, cookie):
    client.cookies.set("notice", cookie)
    page = client.get("/pots")
    assert page.status_code == 200
    assert 'role="status"' not in page.text


# --- someone else recorded it first, and other years --------------------------


@pytest.mark.parametrize("on", ["2027-01-02", "2027-01-28", "2026-11-30"])
def test_a_month_recorded_since_the_page_was_opened_is_shown_whatever_the_date(client, behind, on):
    page = client.get("/payday").text
    submit(client, page, "/payday/run", on="2026-12-30")
    before = reload()
    refused = submit(client, page, "/payday/run", on=on)
    asked(refused, "December 2026 already has a payday. Check its figures below first.")
    assert "Payday already run for December" in visible(refused.text)
    assert reload() == before


def test_a_month_offered_that_has_a_payday_is_shown_not_offered(client, behind):
    refused = submit(client, "/payday", "/payday/run", on="2026-11-30")
    asked(refused, "December", "November already has a payday. Check its figures below first.")
    assert "Payday already run for November" in visible(refused.text)


def test_a_wrong_year_is_asked_about_and_recorded_by_name(client, behind):
    page = client.get("/payday?on=2027-01-02").text
    response = submit(client, page, "/payday/run", on="2026-01-05")
    asked(response, "for January 2027,", "looks like the wrong", "Record it as January 2026's?")
    assert "Record January 2026's payday" in visible(response.text)
    answer = submit(client, response.text, "/payday/run").text
    assert said(answer).startswith("January 2026's payday recorded")


def test_months_in_different_years_are_named_with_them(client, behind):
    response = submit(client, "/payday", "/payday/run", on="2027-01-28")
    asked(response, "for December 2026,", "Record it as January 2027's?")
    assert "looks like the wrong" not in visible(response.text)
    assert "Record January 2027's payday" in visible(response.text)
    back = submit(client, response.text, "/payday/run", on="").text
    assert "Record January 2027's payday" in visible(back)
    answer = submit(client, back, "/payday/run", on="2027-01-28").text
    assert said(answer).startswith("January 2027's payday recorded")


def test_moving_a_payday_names_both_months_on_the_button(client, behind):
    page = submit(client, "/payday?on=2026-11-28", "/payday/run", on="2026-10-28").text
    assert "Move November's payday to October" in visible(page)
    page = submit(client, page, "/payday/run", on="2027-01-28").text
    assert "Move November 2026's payday to January 2027" in visible(page)
