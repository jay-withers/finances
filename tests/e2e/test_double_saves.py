"""An add form sent twice in a real browser: by a second tap, and by the Back button."""

from __future__ import annotations

import uuid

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
