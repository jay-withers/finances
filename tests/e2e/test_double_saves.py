"""An add form sent twice in a real browser: by a second tap, and by the Back button."""

from __future__ import annotations

import re
import uuid

import pytest
from playwright.sync_api import APIResponse, Page, Route, expect


def _fill(page: Page) -> str:
    """Fills in the first pot's Record form. The note to find its entries by."""
    note = f"Tyres {uuid.uuid4().hex[:6]}"
    page.goto("/pots")
    pot = page.locator('a[href^="/pots/"]').first.get_attribute("href")
    page.goto(f"{pot}/entry")
    page.get_by_label("Amount").fill("20")
    page.get_by_label("What for").fill(note)
    return note


def _record(page: Page) -> None:
    page.get_by_role("button", name="Record").click()
    expect(page.get_by_role("status")).to_have_text("Recorded £20")


def _recorded(page: Page, note: str) -> int:
    page.goto("/pots/months")
    return page.get_by_text(note).count()


def test_a_second_tap_while_the_reply_is_held_back_stores_one_entry(signed_in: Page) -> None:
    page, note = signed_in, _fill(signed_in)
    stored: list[int] = []

    def hold_the_first(route: Route) -> None:
        if stored:
            route.continue_()
        else:
            stored.append(route.fetch(max_redirects=0).status)

    page.route("**/entry", hold_the_first)
    page.evaluate(
        """() => {
          const button = document.querySelector("form button");
          button.click();
          setTimeout(() => button.click(), 1500);
        }"""
    )
    expect(page.get_by_role("status")).to_have_text("Recorded £20")
    assert stored == [303]
    assert _recorded(page, note) == 1


def test_going_back_after_a_save_and_recording_the_same_again_counts(signed_in: Page) -> None:
    """A phone brings the page back as it was, id and all. Chromium under test doesn't
    keep pages, so this answers with the first one again."""
    page = signed_in
    kept: list[APIResponse] = []

    def keep(route: Route) -> None:
        if route.request.method == "GET":
            kept[:] = kept or [route.fetch()]
            route.fulfill(response=kept[0])
        else:
            route.continue_()

    page.route("**/entry", keep)
    note = _fill(page)
    _record(page)
    page.go_back()
    page.get_by_label("Amount").fill("20")
    page.get_by_label("What for").fill(note)
    _record(page)
    assert _recorded(page, note) == 2


def test_another_saves_confirmation_never_stands_for_one_that_was_lost(signed_in: Page) -> None:
    """The entry was stored but its reply lost; a pot is added; then Back, and the entry again."""
    page = signed_in
    kept: list[APIResponse] = []
    lost: list[int] = []

    def lose_the_first(route: Route) -> None:
        if route.request.method == "GET":
            kept[:] = kept or [route.fetch()]
            route.fulfill(response=kept[0])
        elif lost:
            route.continue_()
        else:
            lost.append(route.fetch(max_redirects=0).status)
            page.context.clear_cookies(name="notice")  # lost with the reply
            route.fulfill(status=204)  # the page stays as it was

    page.route("**/entry", lose_the_first)
    note = _fill(page)
    entry = page.url
    page.get_by_role("button", name="Record").click()
    page.goto("/pots/add")
    page.get_by_label("Name").fill(f"Pot {uuid.uuid4().hex[:6]}")
    page.get_by_role("button", name="Add").click()
    expect(page.get_by_role("status")).to_have_text("Added")

    page.goto(entry)
    page.get_by_label("Amount").fill("20")
    page.get_by_label("What for").fill(note)
    page.get_by_role("button", name="Record").click()
    expect(page.get_by_role("status")).to_have_text("Already recorded, nothing added")
    assert lost == [303]
    assert _recorded(page, note) == 1


def test_the_same_payday_transfer_added_again_after_going_back_counts(signed_in: Page) -> None:
    page, label = signed_in, f"Joint {uuid.uuid4().hex[:6]}"
    kept: list[APIResponse] = []

    def keep(route: Route) -> None:
        kept[:] = kept or [route.fetch()]
        route.fulfill(response=kept[0])

    for i in range(2):
        page.route("**/payday", keep)
        page.goto("/payday")
        page.unroute("**/payday")
        page.get_by_text("Add a transfer", exact=True).click()
        page.get_by_label("Where to").fill(label)
        page.get_by_role("button", name="Add", exact=True).click()
        expect(page.locator("p.saved")).to_have_text("Saved")
        expect(page.get_by_label(f"{label} name")).to_have_count(i + 1)


@pytest.mark.parametrize("button", ["Save transfers", "Save money in", "Record .*payday"])
def test_another_button_on_a_page_brought_back_adds_no_transfer(
    signed_in: Page, button: str
) -> None:
    """A phone brings the page back with what was typed, which Chromium under test doesn't."""
    page, label = signed_in, f"Joint {uuid.uuid4().hex[:6]}"
    kept: list[APIResponse] = []

    def keep(route: Route) -> None:
        kept[:] = kept or [route.fetch()]
        route.fulfill(response=kept[0])

    page.route("**/payday", keep)
    page.goto("/payday")
    sent = page.locator('[name="once"]').input_value()
    page.get_by_text("Add a transfer", exact=True).click()
    page.get_by_label("Where to").fill(label)
    page.get_by_label("Amount", exact=True).fill("5")
    page.get_by_label("Note", exact=True).fill("from Back")
    page.unroute("**/payday")
    page.get_by_role("button", name="Add", exact=True).click()
    expect(page.locator("p.saved")).to_have_text("Saved")

    page.route("**/payday", keep)
    page.goto("/payday")
    page.unroute("**/payday")
    typed = {"Where to": label, "Amount": "5", "Note": "from Back"}
    page.get_by_text("Add a transfer", exact=True).click()
    for box, value in typed.items():
        page.get_by_label(box, exact=True).fill(value)
    page.evaluate(
        """(sent) => {
          document.querySelector('[name="once"]').value = sent;
          dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
        }""",
        sent,
    )
    page.get_by_role("button", name=re.compile(button)).click()
    expect(page.locator("p.saved")).to_be_visible()
    page.goto("/payday")
    expect(page.get_by_label(f"{label} name")).to_have_count(1)
    if button.startswith("Record"):  # The other tests share this app.
        page.get_by_text("Remove this payday").click()
        page.get_by_role("button", name=re.compile("Yes, delete .*payday")).click()
        expect(page.locator("p.saved")).to_contain_text("payday removed")
