"""What a person does with finances, in a real browser."""

from __future__ import annotations

import re
import uuid
from urllib.parse import urlparse

import pytest
from appkit import testing
from playwright.sync_api import Page, expect

from .conftest import PASSCODE

# Every screen on Home, with the seeded document behind it. A page that
# renders but trips the CSP, or throws in its script, fails the autouse
# console check.
PAGES = [
    "/",
    "/today",
    "/payday",
    "/pots",
    "/pots/months",
    "/pots/add",
    "/pots/archived",
    "/monthly",
    "/monthly/in",
    "/monthly/out",
    "/monthly/add",
    "/renewals",
    "/renewals/add",
    "/renewals/archived",
    "/debt",
    "/wealth",
    "/wealth/add",
    "/wealth/archived",
    "/insights",
    "/insights/income",
    "/insights/balance",
    "/insights/trends",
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


@pytest.mark.parametrize("width", [320, 1280])
def test_the_google_button_signs_someone_in(page: Page, google_url: str, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(f"{google_url}/login")
    button = page.get_by_role("link", name="Sign in with Google")
    google, passcode = button.bounding_box(), page.get_by_label("Passcode").bounding_box()
    assert google and passcode
    assert google["y"] + google["height"] < passcode["y"]
    assert google["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
    button.click()
    expect(page.locator(".tiles.home")).to_be_visible()
    assert page.url == f"{google_url}/"


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders_cleanly(signed_in: Page, path: str) -> None:
    response = signed_in.goto(path)
    assert response is not None
    assert response.status == 200, path
    # goto follows redirects: a screen that bounced elsewhere would pass on
    # the page it landed on.
    assert urlparse(signed_in.url).path == path


# One of each page below a section: the first link on a section's page into it.
# Where each section lists its pages, and the links into them.
LISTINGS = {
    "/pots": ("/pots", "/pots/"),
    "/monthly": ("/monthly/out", "/monthly/"),
    "/renewals": ("/renewals", "/renewals/"),
    "/wealth": ("/wealth", "/wealth/"),
    "/renewals/archived": ("/renewals/archived", "/renewals/"),
    "/wealth/archived": ("/wealth/archived", "/wealth/"),
}
BELOW = [
    *(f"{section}/*" for section in LISTINGS),
    *(f"/pots/*{sub}" for sub in ("/entry", "/transfer", "/ledger", "/edit")),
    *(f"/wealth/*{sub}" for sub in ("/snapshot", "/history", "/edit")),
]


def _open_first(page: Page, path: str) -> None:
    """Opens the first page below a section, then the sub-page the path ends in."""
    section, _, sub = path.partition("/*")
    listing, prefix = LISTINGS[section]
    page.goto(listing)
    links = page.locator(f'a[href^="{prefix}"]')
    hrefs = [h for h in links.evaluate_all("(a) => a.map((x) => x.getAttribute('href'))")]
    own = [
        h
        for h in hrefs
        if h.count("/") == prefix.count("/")
        and not h.endswith(("/add", "/months", "/archived", "/in", "/out"))
    ]
    assert own, path
    page.goto(own[0] + sub)


@pytest.mark.parametrize("path", [*PAGES, *BELOW])
def test_every_box_has_a_name_and_every_tap_target_is_big_enough(
    signed_in: Page, path: str
) -> None:
    page = signed_in
    if "/*" in path:
        _open_first(page, path)
    else:
        page.goto(path)
    # Open every toggle, or what is inside has no size.
    page.evaluate("document.querySelectorAll('details').forEach((d) => { d.open = true; })")

    unnamed = page.evaluate(
        """() => [...document.querySelectorAll("input:not([type=hidden]), select")]
          .filter((box) => !box.labels.length && !box.getAttribute("aria-label"))
          .map((box) => box.outerHTML)"""
    )
    assert unnamed == []

    # What a finger can hit: the height over which the middle of a link, a
    # toggle, a button or a checkbox is what a tap would press.
    small = page.evaluate(
        """() => [...document.querySelectorAll(
          "td a, .back, summary, button:not(.first), input[type=checkbox]"
        )].map((target) => {
          target.scrollIntoView({ block: "center" });
          const box = target.getBoundingClientRect();
          const x = box.left + Math.min(box.width / 2, 10), y = box.top + box.height / 2;
          const hits = (at) => {
            const hit = document.elementFromPoint(x, at);
            const label = hit && hit.closest("label");
            return hit === target || target.contains(hit) || (label && label.control === target);
          };
          let top = y, bottom = y;
          while (hits(top - 1)) top -= 1;
          while (hits(bottom + 1)) bottom += 1;
          return [target.outerHTML, bottom - top];
        }).filter(([, height]) => height < 38)"""
    )
    assert small == []


def test_the_payday_total_follows_what_is_typed(signed_in: Page) -> None:
    page = signed_in
    page.goto("/payday")
    total = page.locator("#top-up-total")
    boxes = page.locator('input[name^="amount_"]')
    for i in range(boxes.count()):
        boxes.nth(i).fill("")
    expect(total).to_have_text("£0")
    page.get_by_label("Holidays", exact=True).fill("1800.10")
    page.get_by_label("Christmas", exact=True).fill("0.20")
    expect(total).to_have_text("£1,800.30")
    page.get_by_label("Christmas", exact=True).fill("199.90")
    expect(total).to_have_text("£2,000")
    page.get_by_label("Christmas", exact=True).fill("-5")
    expect(total).to_have_text("—")


def test_the_payday_transfers_follow_the_boxes(signed_in: Page) -> None:
    """The money in is added up live. What is left is calc.py's to say, so it
    asks for a save rather than keep a figure the boxes have moved on from."""
    page = signed_in
    page.goto("/payday")
    money_in, left = page.locator("#money-in-total"), page.locator("#remainder")
    was_in, was_left = money_in.inner_text(), left.inner_text()
    salary = page.get_by_role("checkbox", name="Second salary funds payday")
    salary.uncheck()
    expect(money_in).to_have_text("£3,200")
    expect(left).to_have_text("save to update")
    salary.check()
    expect(money_in).to_have_text(was_in)
    expect(left).to_have_text(was_left)
    bills = page.get_by_label("Bills account amount")
    bills.fill("1330")  # as "1330.00"
    expect(left).to_have_text(was_left)
    bills.fill("1")
    expect(left).to_have_text("save to update")
    bills.fill("-1")
    expect(left).to_have_text("—")
    bills.fill("")  # the remainder, not nothing
    expect(left).to_have_text("save to update")


def test_the_payday_transfers_follow_the_top_ups(signed_in: Page) -> None:
    page = signed_in
    page.goto("/payday")
    pots, left = page.locator("#transfers .top-ups"), page.locator("#remainder")
    was_pots, was_left = pots.inner_text(), left.inner_text()
    holidays = page.get_by_label("Holidays", exact=True)
    usual = holidays.input_value()
    holidays.fill("1800.10")
    expect(pots).to_have_text(page.locator("#top-up-total").inner_text())
    expect(pots).not_to_have_text(was_pots)
    expect(left).to_have_text("save to update")
    holidays.fill(str(int(float(usual))))
    expect(pots).to_have_text(was_pots)
    expect(left).to_have_text(was_left)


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
    page.goto("/monthly/out")
    link = page.locator('a[href^="/monthly/"]:not([href$="/add"])').first
    href = link.get_attribute("href")
    link.click()
    page.wait_for_load_state("load")
    assert urlparse(page.url).path == href
    assert page.locator(f'form[action="{href}/edit"]').is_visible()


def test_a_renewal_opens_in_edit_mode_from_its_name(signed_in: Page) -> None:
    page = signed_in
    page.goto("/renewals")
    link = page.locator('a[href^="/renewals/"]:not([href$="/add"])').first
    href = link.get_attribute("href")
    link.click()
    page.wait_for_load_state("load")
    assert urlparse(page.url).path == href
    assert page.locator(f'form[action="{href}"]').is_visible()


def test_a_recorded_payday_shows_as_already_run(signed_in: Page) -> None:
    page = signed_in
    page.goto("/payday")
    page.get_by_role("button", name=re.compile("Record .*payday")).click()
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
    page.goto("/pots/add")
    form = page.locator('form[action="/pots/add"]')
    form.locator('input[name="name"]').fill(name)
    form.locator('input[name="monthly"]').fill("25")
    form.locator('[type="submit"]').click()
    page.wait_for_load_state("load")

    page.goto("/pots")
    expect(page.get_by_text(name)).to_be_visible()


def _add_renewal(page: Page, kind: str) -> str:
    """Adds a renewal through the list's form and returns its page's path."""
    page.goto("/renewals/add")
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
    expect(page.locator('form[action^="/renewals/"]')).to_have_count(0)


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
    form.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_load_state("load")

    assert urlparse(page.url).path == "/renewals"
    expect(page.get_by_role("link", name=renamed, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name=kind, exact=True)).to_have_count(0)


def test_a_renewal_is_archived_then_deleted_for_good(signed_in: Page) -> None:
    page = signed_in
    kind = f"Insurance {uuid.uuid4().hex[:6]}"
    href = _add_renewal(page, kind)

    page.goto(href)
    page.locator('input[name="comment"]').fill("Sold")
    page.get_by_role("button", name="Archive", exact=True).click()
    page.wait_for_load_state("load")
    assert urlparse(page.url).path == "/renewals"
    expect(page.get_by_text(kind)).to_have_count(0)

    page.locator('a.tile[href="/renewals/archived"]').click()
    page.get_by_role("link", name=kind, exact=True).click()
    comment = page.locator('input[name="comment"]')
    expect(comment).to_have_value("Sold")
    comment.fill("Sold in May")
    comment.press("Enter")  # saves, and doesn't restore it
    page.wait_for_load_state("load")
    expect(page.get_by_text(kind)).to_have_count(0)

    page.goto(href)
    expect(page.locator('input[name="comment"]')).to_have_value("Sold in May")
    page.get_by_text("Delete for good").click()  # behind a toggle
    page.locator(f'form[action="{href}/delete"] [type="submit"]').click()
    page.wait_for_load_state("load")

    assert urlparse(page.url).path == "/renewals"
    expect(page.get_by_text(kind)).to_have_count(0)
