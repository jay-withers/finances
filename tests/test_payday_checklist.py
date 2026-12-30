"""The payday transfers' pot step and what is left, in a month with unusual top-ups."""

from __future__ import annotations

import re
from datetime import date

import pytest
from test_forms import pot, reload, submit, visible

from finances import calc


@pytest.fixture(autouse=True)
def _clock(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 9, 28))


def checklist(html: str) -> tuple[str, str]:
    """What the pot top-ups step moves, and what is left over."""
    text = visible(html[html.index('id="transfers"') :]).replace("\u2060", "")
    found = re.search(r"Pot top-ups (\S+).*? Left over (\S+)", text)
    assert found, text
    return found[1], found[2]


def test_a_recorded_paydays_checklist_shows_what_was_recorded(client, stored):
    assert checklist(client.get("/payday").text) == ("£500", "£3,400")
    submit(client, "/payday", "/payday/run", **{f"amount_{pot(stored, 'Holidays')}": "600"})
    assert checklist(client.get("/payday").text) == ("£650", "£3,250")
    # The usual month is as it was.
    assert calc.summary(reload()) == calc.summary(stored)


def test_a_refused_or_saved_page_adds_up_the_boxes(client, stored):
    holidays = f"amount_{pot(stored, 'Holidays')}"
    refused = submit(client, "/payday", "/payday/run", on="", **{holidays: "600"})
    assert refused.status_code == 422
    assert checklist(refused.text) == ("£650", "£3,250")
    saved = submit(client, "/payday", "/payday/transfers", **{holidays: "700"})
    assert checklist(saved.text) == ("£750", "£3,150")


def test_neither_figure_is_given_while_a_top_up_cant_be_recorded(client, stored):
    refused = submit(client, "/payday", "/payday/run", **{f"amount_{pot(stored, 'Car')}": "-5"})
    assert checklist(refused.text) == ("—", "—")
