"""Every screen on a phone: reachable from Home, a way back, nothing sideways."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from urllib.parse import urlparse

import pytest
from appkit import testing
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, Page, expect

from finances import store
from finances.model import Document, PotEntry

from .conftest import PASSCODE

PHONE = {"width": 390, "height": 844}
OPEN_TOGGLES = "document.querySelectorAll('details').forEach((d) => { d.open = true; })"
WIDTH = "document.documentElement.scrollWidth"


def _too_wide(page: Page, path: str) -> list[str]:
    """How the page is wider than a phone, as it opens and with every toggle open."""
    problems = []
    for state in ("as opened", "toggles open"):
        if state == "toggles open":
            page.evaluate(OPEN_TOGGLES)
        if (width := page.evaluate(WIDTH)) > PHONE["width"]:
            problems.append(f"{path} is {width}px wide, {state}")
    return problems


def _parent(path: str) -> str:
    """The page a back link goes to: a line returns to its list, a breakdown to the plan."""
    section, _, rest = path.removeprefix("/").partition("/")
    if section == "insights" and rest not in {"income", "balance", "trends"}:
        return "/insights/income" if rest else "/"
    if section == "monthly" and rest and rest not in {"in", "out", "add"}:
        return "/monthly/*"
    return path.rpartition("/")[0] or "/"


def test_every_page_is_reached_from_home_has_a_way_back_and_fits(signed_in: Page) -> None:
    page = signed_in
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    queue, seen, problems = ["/"], set(), []
    while queue:
        path = queue.pop(0)
        if path in seen:
            continue
        seen.add(path)
        response = page.goto(path)
        assert response is not None and response.status == 200, path
        problems += _too_wide(page, path)
        links = page.evaluate(
            "[...document.querySelectorAll('a[href^=\"/\"]')].map((a) => a.getAttribute('href'))"
        )
        queue += [urlparse(link).path for link in links]
        if path != "/":
            parent = _parent(path)
            back = page.locator(
                'body > a[href^="/monthly/"]:is([href$="/in"], [href$="/out"])'
                if parent == "/monthly/*"
                else f'body > a[href="{parent}"]'
            )
            if back.count() != 1 or not back.is_visible():
                problems.append(f"{path} has no one link back to {parent}")
    sections = {"/today", "/payday", "/pots", "/monthly", "/renewals", "/wealth", "/insights"}
    assert seen >= sections
    assert problems == []


@pytest.fixture
def five_figures(doc: Document) -> Document:
    """A pot with an ordinary name and a five-figure balance, being run down."""
    pot = doc.pots[2]
    pot.name = "Emergency savings account"
    today = date.today()
    doc.pot_entries = [
        PotEntry(pot_id=pot.id, on=today - timedelta(400), amount_pence=1_834_567, kind="opening"),
        *(
            PotEntry(
                pot_id=pot.id, on=today - timedelta(30 * n), amount_pence=-41_234, kind="spend"
            )
            for n in range(1, 13)
        ),
        PotEntry(pot_id=pot.id, on=today, amount_pence=1_234_567, kind="deposit"),
    ]
    return doc


@pytest.mark.parametrize("section", ["/insights/trends", "/pots/{pot}", "/pots/{pot}/ledger"])
def test_five_figure_amounts_still_fit_a_phone(
    page: Page, five_figures: Document, client: TestClient, section: str
) -> None:
    store.save(five_figures, store.load()[1])
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    response = client.get(section.format(pot=five_figures.pots[2].id))
    assert "Emergency savings account" in response.text
    # Without its scripts, which the response's own policy would allow.
    page.set_content(
        response.text.replace("<script", "<template").replace("</script", "</template")
    )
    assert _too_wide(page, section) == []
    # Nor by breaking an amount in two, which a browser does after a minus.
    broken = page.evaluate(
        """() => {
          const found = [], walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
          while (walk.nextNode()) {
            for (const amount of walk.currentNode.data.matchAll(/-?\\u2060?£[\\d,.]+/g)) {
              const range = document.createRange();
              range.setStart(walk.currentNode, amount.index);
              range.setEnd(walk.currentNode, amount.index + amount[0].length);
              const lines = new Set([...range.getClientRects()].map((r) => Math.round(r.top)));
              if (lines.size > 1) found.push(amount[0]);
            }
          }
          return found;
        }"""
    )
    assert broken == []


LONG = "Pneumonoultramicroscopicsilicovolcanoc"  # 38 letters, nowhere to break
NARROW = 360


def test_long_names_fit_and_leave_the_version_beside_the_name(
    page: Page, doc: Document, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMAGE_TAG", "v10.20.30")
    doc.pots[0].name = doc.outgoings[0].name = doc.renewals[0].kind = LONG
    doc.transfers[1].label = LONG
    doc.transfers[2].label = "The joint account that the mortgage and the bills are all paid from"
    doc.pots[1].name = "Everything we put by for the car, its tax and its tyres"
    store.save(doc, store.load()[1])
    page.set_viewport_size({"width": NARROW, "height": 800})
    for path in (
        "/payday",
        "/pots",
        "/monthly",
        "/renewals",
        "/monthly/in",
        "/monthly/out",
        "/insights",
        "/insights/income",
        "/insights/trends",
        f"/pots/{doc.pots[0].id}",
        f"/pots/{doc.pots[1].id}",
        f"/pots/{doc.pots[0].id}/ledger",
        f"/pots/{doc.pots[1].id}/transfer",
        f"/monthly/{doc.outgoings[0].id}",
        f"/renewals/{doc.renewals[0].id}",
    ):
        html = client.get(path).text
        page.set_content(html.replace("<script", "<template").replace("</script", "</template"))
        page.evaluate(OPEN_TOGGLES)
        assert page.evaluate(WIDTH) <= NARROW, path
        assert page.locator("h1").evaluate("(h) => h.getClientRects()[0].height") < 40, path


def test_a_full_debt_page_fits_a_phone(page: Page, doc: Document, client: TestClient) -> None:
    """Long names and six-figure debts, a pot linked to one and not to another."""
    linked, unlinked = doc.pots[0], doc.pots[1]
    linked.name, unlinked.name = LONG, "Everything we put by for the car loan"
    for pot in (linked, unlinked):
        pot.set_purpose("debt")
    unlinked.owed_pence = 12_345_678
    line = doc.outgoings[0]
    line.name, line.amount_pence = LONG, 1_234_567
    line.set_group("debt")
    line.owed_pence, line.ends_on = 98_765_432, date.today() + timedelta(days=400)
    line.pot_id = linked.id
    store.save(doc, store.load()[1])
    page.set_viewport_size({"width": NARROW, "height": 800})
    html = client.get("/debt").text
    assert "To clear at end" in html
    page.set_content(html.replace("<script", "<template").replace("</script", "</template"))
    assert page.evaluate(WIDTH) <= NARROW


def test_confirming_a_delete_keeps_the_ledger_inside_the_page(
    page: Page, doc: Document, client: TestClient
) -> None:
    pot, other = doc.pots[0], doc.pots[1]
    other.name = "Christmas"
    doc.pot_entries += [
        PotEntry(
            pot_id=side.id,
            on=date.today(),
            amount_pence=signed,
            kind="adjustment",
            note="for the accommodation",
            transfer_id="0123abcd",
        )
        for side, signed in ((pot, -123_456), (other, 123_456))
    ]
    store.save(doc, store.load()[1])
    page.set_viewport_size({"width": NARROW, "height": 800})
    html = client.get(f"/pots/{pot.id}/ledger").text
    page.set_content(html.replace("<script", "<template").replace("</script", "</template"))
    page.evaluate(OPEN_TOGGLES)
    assert page.evaluate(WIDTH) <= NARROW


def test_every_choice_in_a_select_fits_its_box(signed_in: Page) -> None:
    """A browser cuts a select's text off without a sign that there is more."""
    page = signed_in
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    page.goto("/pots")
    page.goto((page.locator('a[href^="/pots/"]').first.get_attribute("href") or "") + "/entry")
    cut = page.locator("select#kind").evaluate(
        """(box) => {
          const pen = document.createElement("canvas").getContext("2d");
          pen.font = getComputedStyle(box).font;
          const room = box.clientWidth - 45;  // its padding and arrow
          return [...box.options].map((o) => o.text).filter((t) => pen.measureText(t).width > room);
        }"""
    )
    assert cut == []


def test_the_guessed_category_fits_its_box(page: Page, doc: Document, client: TestClient) -> None:
    line = doc.outgoings[0]
    line.name = "ISA savings"  # the longest category label
    store.save(doc, store.load()[1])
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    html = client.get(f"/monthly/{line.id}").text
    page.set_content(html.replace("<script", "<template").replace("</script", "</template"))
    over = page.locator("select#category").evaluate(
        """(box) => {
          const pen = document.createElement("canvas").getContext("2d");
          pen.font = getComputedStyle(box).font;
          return pen.measureText(box.selectedOptions[0].text).width - (box.clientWidth - 45);
        }"""
    )
    assert over <= 0


@pytest.fixture(params=[True, False], ids=["javascript", "no javascript"])
def either_way(browser: Browser, base_url: str, request: pytest.FixtureRequest) -> Iterator[Page]:
    context = browser.new_context(
        base_url=base_url,
        java_script_enabled=request.param,
        viewport=PHONE,  # type: ignore[arg-type]
    )
    page = context.new_page()
    testing.log_in(page, PASSCODE)
    yield page
    context.close()


def test_a_refused_payday_shows_the_total_of_its_boxes(either_way: Page) -> None:
    page = either_way
    page.goto("/payday")
    boxes = page.locator('input[name^="amount_"]')
    for i in range(boxes.count()):
        boxes.nth(i).fill("")
    boxes.nth(0).fill("1234.10")
    boxes.nth(1).fill("0.20")
    page.locator("#on").fill("")
    page.locator('button[formaction="/payday/run"]').click()
    expect(page.get_by_role("alert")).to_be_visible()
    expect(boxes.nth(0)).to_have_value("1234.10")
    expect(page.locator("#top-up-total")).to_have_text("£1,234.30")


TILE_PAGES = ["/", "/pots", "/monthly", "/renewals", "/wealth", "/insights"]


def _first_pot_path(page: Page) -> str:
    page.goto("/pots")
    return page.locator('a[href^="/pots/"]').first.get_attribute("href") or ""


def test_no_tile_breaks_a_word_in_its_value_at_390(signed_in: Page) -> None:
    page = signed_in
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    pot = _first_pot_path(page)
    for path in [*TILE_PAGES, pot]:
        page.goto(path)
        cut = page.evaluate(
            """() => [...document.querySelectorAll(".tile .value")]
              .filter((v) => v.scrollWidth > v.clientWidth).map((v) => v.textContent.trim())"""
        )
        assert cut == [], path


def test_headline_figures_stay_in_their_column_at_320(signed_in: Page) -> None:
    page = signed_in
    page.set_viewport_size({"width": 320, "height": 800})
    pot = _first_pot_path(page)
    for path in ["/pots", "/monthly", "/wealth", pot]:
        page.goto(path)
        over = page.evaluate(
            """() => [...document.querySelectorAll(".figure .value")]
              .filter((v) => v.scrollWidth > v.clientWidth).map((v) => v.textContent.trim())"""
        )
        assert over == [], path
        assert page.evaluate(WIDTH) <= 320, path


def test_two_column_form_labels_and_boxes_line_up_at_390(signed_in: Page) -> None:
    page = signed_in
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    pot = _first_pot_path(page)
    for path in ["/renewals/add", "/monthly/add", "/pots/add", f"{pot}/entry", f"{pot}/edit"]:
        page.goto(path)
        crooked = page.evaluate(
            """() => [...document.querySelectorAll(".row")].flatMap((row) => {
              const fields = [...row.children].filter((c) => c.classList.contains("field"));
              if (fields.length < 2) return [];
              const edge = (sel, side) => fields.map((f) => {
                const el = f.querySelector(sel);
                return el ? Math.round(el.getBoundingClientRect()[side]) : null;
              }).filter((n) => n !== null);
              const same = (list) => new Set(list).size <= 1;
              return same(edge("label", "bottom")) && same(edge("input, select", "top"))
                ? [] : [row.outerHTML.slice(0, 120)];
            })"""
        )
        assert crooked == [], path


def test_no_box_sticks_out_of_its_field_at_390(
    page: Page, doc: Document, client: TestClient
) -> None:
    line, pot = doc.outgoings[0], doc.pots[0]
    line.set_group("debt")
    line.owed_pence, line.ends_on = 500_000, date.today() + timedelta(days=400)
    pot.set_purpose("debt")
    store.save(doc, store.load()[1])
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    for path in (
        f"/monthly/{line.id}",
        f"/pots/{pot.id}/transfer",
        f"/pots/{pot.id}/entry",
        f"/pots/{pot.id}/edit",
        f"/renewals/{doc.renewals[0].id}",
        "/payday",
    ):
        html = client.get(path).text
        page.set_content(html.replace("<script", "<template").replace("</script", "</template"))
        out = page.evaluate(
            """() => [...document.querySelectorAll(".row > .field")].flatMap((field) => {
              const edge = field.getBoundingClientRect().right;
              const card = field.closest(".row").getBoundingClientRect().right;
              return [...field.querySelectorAll("input, select")]
                .map((box) => [box.id, box.getBoundingClientRect().right - Math.min(edge, card)])
                .filter(([, over]) => over > 0.5);
            })"""
        )
        assert out == [], path


def test_a_pension_delete_is_one_line_at_390(page: Page, doc: Document, client: TestClient) -> None:
    account = doc.wealth_accounts[0]
    for snapshot in doc.snapshots_for(account.id):
        snapshot.as_of = date(2026, 9, 23)
        snapshot.current_pence, snapshot.yearly_projection_pence = 123_456_78, 8_500_00
    store.save(doc, store.load()[1])
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    html = client.get(f"/wealth/{account.id}/history").text
    page.set_content(html.replace("<script", "<template").replace("</script", "</template"))
    page.evaluate(OPEN_TOGGLES)
    button = page.get_by_role("button", name="Yes, delete 23 Sep 26")
    lines = button.first.evaluate(
        "(b) => { const r = document.createRange(); r.selectNodeContents(b);"
        " return r.getClientRects().length; }"
    )
    assert lines == 1
    assert page.evaluate(WIDTH) <= PHONE["width"]


def test_money_booked_both_ways_fits_every_page_at_390(
    page: Page, doc: Document, client: TestClient
) -> None:
    pot, line = doc.pots[0], doc.outgoings[0]
    for days, pence in ((5, 1_234_56), (9, -3_000_00)):
        on = date.today() + timedelta(days=days)
        doc.pot_entries.append(
            PotEntry(
                pot_id=pot.id, on=on, amount_pence=pence, kind="spend" if pence < 0 else "deposit"
            )
        )
    pot.set_purpose("debt")
    line.set_group("debt")
    page.set_viewport_size(PHONE)  # type: ignore[arg-type]
    paths = ["/", "/pots", f"/pots/{pot.id}", "/payday", "/debt"]
    wide = []
    for link in (None, pot.id):  # on Debt a pot is a row of its own, or in its line's
        line.pot_id = link
        store.save(doc, store.load()[1])
        for path in [*paths, "/insights/trends", "/insights/balance"]:
            html = client.get(path).text
            assert "£1,234.56 still to come, £3,000 still to go out" in html, path
            html = html.replace("<script", "<template").replace("</script", "</template")
            page.set_content(html)
            if (width := page.evaluate(WIDTH)) > PHONE["width"]:
                wide.append((path, width))
    assert wide == []
