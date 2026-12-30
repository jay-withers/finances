"""Real money on a phone: taps while the reply is held back, and Back past a save."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from appkit import testing
from playwright.sync_api import APIResponse, Browser, Page, Route, expect

from .conftest import PASSCODE


@pytest.fixture
def phone(browser: Browser, base_url: str) -> Iterator[Page]:
    context = browser.new_context(
        base_url=base_url, viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    page = context.new_page()
    testing.log_in(page, PASSCODE)
    yield page
    context.close()


@pytest.fixture
def stored(server_env: dict[str, str]) -> Any:
    return lambda: json.loads(Path(server_env["LOCAL_STATE_PATH"]).read_text())


def _held_double_tap(page: Page, path: str, button: str) -> list[int]:
    """Tap twice, 1.5s apart, with the first tap's reply never arriving."""
    held: list[int] = []

    def hold_the_first(route: Route) -> None:
        if held:
            route.continue_()
        else:
            held.append(route.fetch(max_redirects=0).status)

    page.route(path, hold_the_first)
    page.evaluate(
        """(text) => {
          const button = [...document.querySelectorAll("button")]
            .find((b) => b.textContent.includes(text));
          button.click();
          setTimeout(() => button.click(), 1500);
        }""",
        button,
    )
    expect(page.get_by_role("status").first).to_contain_text("payday")
    page.unroute(path)
    return held


def test_a_payday_and_its_removal_tapped_twice_happen_once(phone: Page, stored: Any) -> None:
    phone.goto("/payday")
    if phone.get_by_text("Remove this payday").count():
        phone.get_by_text("Remove this payday").click()
        phone.get_by_role("button", name="s payday").last.click()
        expect(phone.get_by_role("status").first).to_contain_text("payday removed")
        phone.goto("/payday")
    before = stored()
    assert _held_double_tap(phone, "**/payday/run", "ecord ") == [303]
    after = stored()
    assert len(after["payday_runs"]) == len(before["payday_runs"]) + 1
    ids = [i for run in after["payday_runs"] for i in run["entry_ids"]]
    assert sorted(ids) == sorted(e["id"] for e in after["pot_entries"] if e["id"] in ids)
    added = [e for e in after["pot_entries"] if e not in before["pot_entries"]]
    assert sorted(e["id"] for e in added) == sorted(after["payday_runs"][-1]["entry_ids"])

    month = after["payday_runs"][-1]["month"]
    phone.goto(f"/payday?on={month}-28")
    phone.get_by_text("Remove this payday").click()
    assert _held_double_tap(phone, "**/payday/runs/*/delete", "Yes, delete") == [303]
    assert stored() == before


def test_the_same_again_counts_from_an_older_page_reached_by_back(phone: Page, stored: Any) -> None:
    """Two saves from two pages, then Back to the first. A phone keeps each page as it
    was sent, which full Chromium does too; the one under test asks again, so this
    answers with the page it had."""
    page, note = phone, f"Coffee {uuid.uuid4().hex[:6]}"
    page.goto("/pots")
    pot = page.locator('a[href^="/pots/"]').first.get_attribute("href")
    loads: list[APIResponse] = []
    going_back = False

    def keep(route: Route) -> None:
        if route.request.method != "GET":
            route.continue_()
        elif going_back:
            route.fulfill(response=loads[0])
        else:
            loads.append(route.fetch())
            route.fulfill(response=loads[-1])

    def record() -> None:
        page.get_by_label("Amount").fill("20")
        page.get_by_label("What for").fill(note)
        page.get_by_role("button", name="Record").click()
        expect(page.get_by_role("status")).to_have_text("Recorded £20")

    page.route("**/entry", keep)
    for _ in range(2):
        page.goto(f"{pot}/entry")
        record()
    going_back = True
    for _ in range(3):
        page.go_back()
    record()
    assert sum(e["note"] == note for e in stored()["pot_entries"]) == 3
