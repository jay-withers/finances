"""What a person does with finances, in a real browser."""

from __future__ import annotations

import uuid
from urllib.parse import urlparse

import pytest
from appkit import testing
from playwright.sync_api import Page, expect

from .conftest import PASSCODE

# Every screen in the nav, with the seeded document behind it. A page that
# renders but trips the CSP, or throws in its script, fails the autouse
# console check.
PAGES = [
    "/",
    "/today",
    "/payday",
    "/pots",
    "/monthly",
    "/renewals",
    "/wealth",
    "/insights",
    "/insights/debt",
    "/insights/spends",
]


def test_a_page_without_a_session_goes_to_login(page: Page) -> None:
    page.goto("/pots")
    assert urlparse(page.url).path == "/login"


def test_the_wrong_passcode_is_refused_and_the_right_one_lets_you_in(
    page: Page, console_errors: list[str]
) -> None:
    page.goto("/login")
    page.fill('input[name="passcode"]', "not-it")
    # The refusal is a 401, which Chromium logs as a failed resource load.
    # Waited for, so it lands before the clear below rather than after it.
    with page.expect_console_message(lambda message: "401" in message.text):
        page.click('form[action="/login"] [type="submit"]')
    assert urlparse(page.url).path == "/login"
    assert all(
        error.startswith("Failed to load resource") and "401" in error for error in console_errors
    ), console_errors
    console_errors.clear()

    testing.log_in(page, PASSCODE)
    assert urlparse(page.url).path != "/login"


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders_cleanly(signed_in: Page, path: str) -> None:
    response = signed_in.goto(path)
    assert response is not None
    assert response.status == 200, path
    # goto follows redirects: a screen that bounced elsewhere would pass on
    # the page it landed on.
    assert urlparse(signed_in.url).path == path


def test_a_pot_opens_from_the_pots_list(signed_in: Page) -> None:
    page = signed_in
    page.goto("/pots")
    link = page.locator('a[href^="/pots/"]').first
    href = link.get_attribute("href")
    link.click()
    page.wait_for_load_state("load")
    assert urlparse(page.url).path == href


def test_a_line_opens_in_edit_mode_from_in_out(signed_in: Page) -> None:
    page = signed_in
    page.goto("/monthly")
    link = page.locator('a[href^="/monthly/"]').first
    href = link.get_attribute("href")
    link.click()
    page.wait_for_load_state("load")
    assert urlparse(page.url).path == href
    assert page.locator(f'form[action="{href}/edit"]').is_visible()


def test_a_renewal_opens_in_edit_mode_from_its_name(signed_in: Page) -> None:
    page = signed_in
    page.goto("/renewals")
    link = page.locator('a[href^="/renewals/"]').first
    href = link.get_attribute("href")
    link.click()
    page.wait_for_load_state("load")
    assert urlparse(page.url).path == href
    assert page.locator(f'form[action="{href}"]').is_visible()


def test_a_recorded_payday_shows_as_already_run(signed_in: Page) -> None:
    page = signed_in
    page.goto("/payday")
    page.get_by_role("button", name="Record payday").click()
    page.wait_for_url("**/pots*")

    page.goto("/payday")
    expect(page.get_by_text("Payday already run for")).to_be_visible()


def test_a_bad_amount_in_a_closed_section_never_stops_a_button(
    signed_in: Page, console_errors: list[str]
) -> None:
    """A browser blocks a form over a box it can't show the fault in, so the
    button did nothing at all."""
    page = signed_in
    page.goto("/payday")
    section = page.get_by_text("Add a transfer", exact=True)
    section.click()
    page.locator('input[name="amount"]').press_sequentially("1.234e")
    section.click()
    with page.expect_console_message(lambda message: "422" in message.text):
        page.get_by_role("button", name="Save transfers").click()
    expect(page.get_by_role("alert")).to_be_visible()
    expect(page.locator('input[name="amount"]')).to_have_value("1.234e")
    console_errors.clear()


def test_a_new_pot_is_listed_after_a_reload(signed_in: Page) -> None:
    page = signed_in
    name = f"Holiday {uuid.uuid4().hex[:6]}"
    page.goto("/pots")
    page.get_by_text("Add a pot").click()  # the form sits in a closed <details>
    form = page.locator('form[action="/pots/add"]')
    form.locator('input[name="name"]').fill(name)
    form.locator('input[name="monthly"]').fill("25")
    form.locator('[type="submit"]').click()
    page.wait_for_load_state("load")

    page.goto("/pots")
    expect(page.get_by_text(name)).to_be_visible()


def _add_renewal(page: Page, kind: str) -> str:
    """Adds a renewal through the list's form and returns its page's path."""
    page.goto("/renewals")
    page.get_by_text("Add a renewal").click()  # the form sits in a closed <details>
    form = page.locator('form[action="/renewals/add"]')
    form.locator('input[name="kind"]').fill(kind)
    form.locator('input[name="expires_on"]').fill("2030-01-15")
    form.locator('[type="submit"]').click()
    page.wait_for_load_state("load")
    href = page.get_by_role("link", name=kind, exact=True).get_attribute("href")
    assert href is not None
    return href


def test_the_renewals_list_has_no_edit_everything_toggle(signed_in: Page) -> None:
    page = signed_in
    page.goto("/renewals")
    expect(page.locator("summary", has_text="Edit")).to_have_count(0)
    expect(page.locator('form[action^="/renewals/"]:not([action="/renewals/add"])')).to_have_count(
        0
    )


def test_a_renewal_is_edited_and_saved_from_its_name(signed_in: Page) -> None:
    page = signed_in
    kind = f"Boiler {uuid.uuid4().hex[:6]}"
    renamed = f"{kind} service"
    href = _add_renewal(page, kind)

    page.goto("/renewals")
    page.get_by_role("link", name=kind, exact=True).click()
    page.wait_for_load_state("load")
    assert urlparse(page.url).path == href
    form = page.locator(f'form[action="{href}"]')
    expect(form.locator('input[name="kind"]')).to_have_value(kind)
    form.locator('input[name="kind"]').fill(renamed)
    form.locator('input[name="company"]').fill("A Gas Co")
    form.locator('[type="submit"]').click()
    page.wait_for_load_state("load")

    assert urlparse(page.url).path == "/renewals"
    expect(page.get_by_role("link", name=renamed, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=kind, exact=True)).to_have_count(0)


def test_a_renewal_is_deleted_from_its_page(signed_in: Page) -> None:
    page = signed_in
    kind = f"Insurance {uuid.uuid4().hex[:6]}"
    href = _add_renewal(page, kind)

    page.goto(href)
    page.get_by_text("Delete this renewal").click()  # behind a toggle
    page.locator(f'form[action="{href}/delete"] [type="submit"]').click()
    page.wait_for_load_state("load")

    assert urlparse(page.url).path == "/renewals"
    expect(page.get_by_text(kind)).to_have_count(0)
