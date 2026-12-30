"""An add form sent twice, by a double tap or a resend after a lost reply."""

from __future__ import annotations

import re
from datetime import date

import pytest
from test_forms import submit, visible

from finances import store
from finances.model import Document

ADDS = {
    "spend": ("/pots/{pot}/entry", "/pots/{pot}/entry", {"amount": "20", "note": "Tyres"}),
    "pot": ("/pots/add", "/pots/add", {"name": "Boat", "monthly": "20"}),
    "money out": ("/monthly/add", "/monthly/add", {"name": "Gym", "amount": "20"}),
    "money in": (
        "/monthly/add",
        "/monthly/add",
        {"name": "Bonus", "amount": "20", "kind": "income"},
    ),
    "debt": (
        "/monthly/add",
        "/monthly/add",
        {"name": "Sofa", "amount": "20", "category": "debt"},
    ),
    "renewal": ("/renewals/add", "/renewals/add", {"kind": "Gym", "expires_on": "2027-05-01"}),
    "account": ("/wealth/add", "/wealth/accounts/add", {"company": "A Fund"}),
    "valuation": (
        "/wealth/{account}/snapshot",
        "/wealth/{account}/snapshot",
        {"current": "20", "as_of": "2026-09-19"},
    ),
}
CHANGES = {"company": "B Fund", "name": "Other", "kind": "Other", "current": "30", "amount": "30"}


@pytest.fixture(autouse=True)
def _today(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: date(2026, 9, 20))


@pytest.fixture(params=ADDS)
def add(request, stored: Document) -> tuple[str, str, dict[str, str]]:
    """A page, where its form posts, and what is typed in it."""
    page, action, typed = ADDS[request.param]
    ids = {"pot": stored.pots[0].id, "account": stored.wealth_accounts[0].id}
    return page.format(**ids), action.format(**ids), typed


def stored_things() -> int:
    document, _generation = store.load()
    lists = [v for v in document.model_dump().values() if isinstance(v, list)]
    return sum(len(v) for v in lists)


def test_a_form_sent_twice_is_stored_once_and_answered_the_same(client, add):
    path, action, typed = add
    before, page = stored_things(), client.get(path).text
    first, second = (submit(client, page, action, **typed) for _ in range(2))
    assert stored_things() == before + 1
    assert first.status_code == second.status_code == 200
    assert (first.url, visible(first.text)) == (second.url, visible(second.text))


def test_the_same_from_two_page_loads_counts_twice(client, add):
    path, action, typed = add
    before = stored_things()
    pages = [client.get(path).text for _ in range(2)]
    for page in pages:
        submit(client, page, action, **typed)
    assert stored_things() == before + 2


def test_a_form_changed_and_sent_again_is_another_one_counted_once(client, add):
    """The browser's Back button returns the form with the id it was sent under."""
    path, action, typed = add
    before, page = stored_things(), client.get(path).text
    submit(client, page, action, **typed)
    field = "amount" if "amount" in typed else next(iter(typed))
    for _ in range(2):
        submit(client, page, action, **{**typed, field: CHANGES[field]})
    assert stored_things() == before + 2


@pytest.mark.parametrize("once", [None, "", "stale", "0" * 5000, "é☀"])
def test_a_missing_or_odd_id_loses_nothing(client, add, once):
    path, action, typed = add
    before, page = stored_things(), client.get(path).text
    for _ in range(2):
        assert submit(client, page, action, **{**typed, "once": once}).status_code == 200
    assert stored_things() == before + 2


def test_a_debt_sent_twice_opens_its_page_both_times(client):
    page = client.get("/monthly/add").text
    typed = {"name": "Sofa", "amount": "20", "category": "debt"}
    urls = [submit(client, page, "/monthly/add", **typed).url.path for _ in range(2)]
    assert urls[0] == urls[1]
    assert re.fullmatch(r"/monthly/[0-9a-f]{8}", urls[0])


def test_a_valuation_sent_twice_keeps_the_growth_worked_out_first(client, stored):
    path = f"/wealth/{stored.wealth_accounts[0].id}/snapshot"
    page = client.get(path).text
    growth = []
    for _ in range(2):
        submit(client, page, path, current="30000", as_of="2026-09-19")
        growth.append(store.load()[0].wealth_snapshots[-1].year_growth)
    assert growth[0] is not None and growth[0] == growth[1]
