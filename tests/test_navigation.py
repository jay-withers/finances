"""Getting around: Home's tiles are the way in, and every other page has one
link back towards it."""

from __future__ import annotations

import re

import pytest

from finances.api import routes

SECTIONS = ["/today", *(f"/{section}" for section in routes.SECTIONS)]


def back_link(html: str) -> tuple[str, str] | None:
    """Where the link back goes, and what it says."""
    found = re.findall(r'<a class="back" href="([^"]*)">(.*?)</a>', html, re.S)
    assert len(found) <= 1, found
    if not found:
        return None
    href, inner = found[0]
    return href, re.sub(r"<[^>]+>", "", inner).replace("&larr;", "").strip()


def test_every_section_is_a_tile_on_home(client):
    html = client.get("/").text
    assert re.findall(r'<a class="tile[^"]*" href="([^"]*)"', html) == SECTIONS
    assert back_link(html) is None


@pytest.mark.parametrize("path", SECTIONS)
def test_a_section_goes_back_to_home_and_names_itself(client, path):
    html = client.get(path).text
    assert "<nav" not in html
    assert back_link(html) == ("/", "Home")
    # With no menu to light up, the header is what says which page this is.
    name = routes.SECTIONS.get(path[1:], "Today")
    subtitle = re.search(r'<span class="sub">(.*?)</span>', html, re.S)
    assert subtitle and subtitle[1].startswith(name)
    assert f"<title>{name} &middot; finances</title>" in html


def test_a_page_below_a_section_goes_back_to_it(client, stored):
    below = {
        f"/pots/{stored.pots[0].id}": ("/pots", "Savings"),
        f"/monthly/{stored.outgoings[0].id}": ("/monthly/out", "Money out"),
        f"/renewals/{stored.renewals[0].id}": ("/renewals", "Renewals"),
        "/insights/housing": ("/insights/income", "Where it goes"),
    }
    assert {path: back_link(client.get(path).text) for path in below} == below


def test_the_sign_in_page_has_no_way_back(anonymous):
    assert back_link(anonymous.get("/login").text) is None
