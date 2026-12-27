"""Archiving a renewal or a pension account, and deleting one for good once it is archived."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest
from test_mcp import TOKEN, answer, records

from finances import calc, digest, integrity, store
from finances.model import Document, Renewal, WealthAccount

HTML = {"accept": "text/html"}


def reload() -> Document:
    document, _generation = store.load()
    return document


def page(client, path: str) -> str:
    response = client.get(path)
    assert response.status_code == 200, path
    return response.text


def tile(html: str, title: str) -> str | None:
    """The words on the tile called `title`."""
    for body in re.findall(r'<a class="tile[^>]*>(.*?)</a>', html, re.S):
        if f'<div class="label">{title}</div>' in body:
            return re.sub(r"<[^>]+>|\s+", " ", body)
    return None


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch, today):
    monkeypatch.setattr("finances.api.routes._today", lambda: today)
    monkeypatch.setattr("finances.mcp._today", lambda: today)
    monkeypatch.setenv("MCP_TOKEN", TOKEN)


@pytest.fixture
def renewal(stored, today) -> Renewal:
    """The document's soonest renewal, due in three days."""
    found = stored.renewals[0]
    found.expires_on = today + timedelta(days=3)
    store.save(stored, store.load()[1])
    return found


@pytest.fixture
def pension(stored) -> WealthAccount:
    """The one account that can be edited, valued long enough ago to be out of date."""
    found = stored.wealth_accounts[0]
    found.target_retirement_year = 2040
    found.assumed_growth_rate = 0.05
    store.save(stored, store.load()[1])
    return found


# --- the stored flag ----------------------------------------------------------


@pytest.mark.parametrize("kind", ["renewals", "wealth_accounts"])
def test_a_document_from_before_archiving_loads_as_live(doc, kind):
    raw = json.loads(doc.to_json())
    for item in raw[kind]:
        item.pop("archived", None)
    assert Document.from_json(json.dumps(raw)) == doc


@pytest.mark.parametrize("kind", ["renewals", "wealth_accounts"])
def test_nothing_archived_stores_nothing_an_older_release_would_drop(doc, kind):
    """Its selfcheck lets it drop an empty value, but not a `false`."""
    assert all(item["archived"] is None for item in json.loads(doc.to_json())[kind])
    raw = json.loads(doc.to_json())
    raw[kind][0]["archived"] = False
    assert Document.from_json(json.dumps(raw)) == doc


# --- renewals -----------------------------------------------------------------


def test_a_live_renewal_offers_archive_and_no_delete(client, renewal):
    html = page(client, f"/renewals/{renewal.id}")
    form = re.search(rf'<form[^>]*action="/renewals/{renewal.id}/archive".*?</form>', html, re.S)
    assert form and "Archive</button>" in form[0]
    assert "<details" not in html
    assert "/delete" not in html and "/restore" not in html


def test_archiving_a_renewal_removes_nothing_and_restoring_puts_it_back(client, renewal):
    before = reload()
    archived = client.post(f"/renewals/{renewal.id}/archive")
    assert archived.url.path == "/renewals"
    assert "Archived" in archived.text

    after = reload()
    assert after.renewals[0].archived is True
    after.renewals[0].archived = None
    assert after == before

    restored = client.post(f"/renewals/{renewal.id}/restore")
    assert restored.url.path == "/renewals"
    assert "Restored" in restored.text
    assert reload() == before


def test_an_archived_renewal_is_off_every_page_and_count(client, renewal, stored, today):
    line = stored.outgoings[0]
    client.post(
        f"/renewals/{renewal.id}",
        data={"kind": "Zebra", "expires_on": renewal.expires_on, "line_id": line.id},
    )
    pages = ("/", "/today", "/renewals", f"/monthly/{line.id}")
    assert all("Zebra" in page(client, path) for path in pages)

    client.post(f"/renewals/{renewal.id}/archive")

    assert not any("Zebra" in page(client, path) for path in pages)
    assert "2 tracked" in page(client, "/renewals")
    document = reload()
    following = calc.next_renewal(document, today)
    assert following and following[0].kind == "Mortgage"
    assert calc.due_renewals(document, today) == []
    assert not calc.is_due(document.renewals[0], today)
    assert calc.attention(document, today).quiet_renewals == 2
    assert "Zebra" not in digest.compose(document, today).text


def test_the_all_clear_counts_only_what_is_live(client, stored, today):
    stored.pots, stored.pot_entries = [], []
    stored.renewals[0].archived = True
    stored.wealth_accounts[0].archived = True
    store.save(stored, store.load()[1])

    checked = re.sub(r"\s+", " ", page(client, "/today"))
    assert "2 renewals, 0 savings pots and 2 pension accounts checked" in checked
    email = digest.compose(stored, today)
    for body in (email.text, email.html):
        said = re.sub(r"\s+", " ", body)
        assert "Checked 2 renewal(s), 0 pot(s) and 2 wealth account(s)." in said


def test_archived_renewals_have_a_tile_and_a_page_only_when_there_are_some(client, renewal):
    assert tile(page(client, "/renewals"), "Archived") is None
    assert "Nothing archived." in page(client, "/renewals/archived")

    client.post(f"/renewals/{renewal.id}/archive")

    html = page(client, "/renewals")
    assert "1 renewal" in (tile(html, "Archived") or "")
    assert 'href="/renewals/archived"' in html
    listed = page(client, "/renewals/archived")
    assert f'href="/renewals/{renewal.id}"' in listed
    assert "Mortgage" not in listed and "Nothing archived." not in listed


def test_an_archived_renewal_offers_restore_and_a_delete_behind_a_confirm(client, renewal):
    client.post(f"/renewals/{renewal.id}/archive")
    html = page(client, f"/renewals/{renewal.id}")
    assert "This renewal is archived" in html
    assert "Car MOT &middot; archived</span>" in html
    assert f'action="/renewals/{renewal.id}/restore"' in html
    assert f'action="/renewals/{renewal.id}/archive"' not in html
    details = html[html.index("<details") : html.index("</details>")]
    assert "<summary>Delete for good</summary>" in details
    assert f'action="/renewals/{renewal.id}/delete"' in details

    response = client.post(f"/renewals/{renewal.id}/delete")
    assert response.url.path == "/renewals"
    assert renewal.id not in [r.id for r in reload().renewals]


def test_a_live_renewal_is_not_deleted_by_a_page_left_open(client, renewal):
    before = reload()
    response = client.post(f"/renewals/{renewal.id}/delete", headers=HTML)
    assert response.status_code == 422
    assert "Archive it first, then delete it." in response.text
    assert reload() == before


@pytest.mark.parametrize("action", ["archive", "restore"])
def test_a_renewal_deleted_since_cannot_be_archived_or_restored(client, stored, action):
    response = client.post(f"/renewals/nosuchid/{action}")
    assert response.status_code == 404
    assert response.json() == {"detail": "That renewal no longer exists."}


# --- pension accounts ---------------------------------------------------------


def test_a_live_account_offers_archive_and_no_delete(client, pension):
    html = page(client, f"/wealth/{pension.id}/edit")
    action = f"/wealth/accounts/{pension.id}/archive"
    form = re.search(rf'<form[^>]*action="{action}".*?</form>', html, re.S)
    assert form and "Archive</button>" in form[0]
    assert "<details" not in html and "/delete" not in html
    assert "/restore" not in page(client, f"/wealth/{pension.id}")


def test_archiving_an_account_keeps_its_valuations_and_restoring_puts_it_back(client, pension):
    before = reload()
    archived = client.post(f"/wealth/accounts/{pension.id}/archive")
    assert archived.url.path == "/wealth"
    assert "Archived" in archived.text

    after = reload()
    assert after.wealth_accounts[0].archived is True
    after.wealth_accounts[0].archived = None
    assert after == before

    restored = client.post(f"/wealth/accounts/{pension.id}/restore")
    assert restored.url.path == "/wealth"
    assert "Restored" in restored.text
    assert reload() == before


def test_an_archived_account_is_out_of_every_total_count_and_nudge(client, pension, today):
    live = reload()
    assert calc.wealth_total(live) and calc.retirement_estimate_total(live, today)
    assert calc.stale_wealth(live, today)

    client.post(f"/wealth/accounts/{pension.id}/archive")

    document = reload()
    assert calc.wealth_total(document) == 0
    assert calc.retirement_estimate_total(document, today) == 0
    assert calc.projection_total(document) == 2_000_000
    assert calc.stale_wealth(document, today) is None
    assert "Pension figures" not in page(client, "/today")
    home = tile(page(client, "/"), "Pensions") or ""
    assert "£0 " in home and "2 accounts" in home and "out of date" not in home
    listing = page(client, "/wealth")
    assert "A Pension" not in listing
    assert "2 accounts" in (tile(listing, "New account") or "")
    assert '<span class="neg">' not in page(client, f"/wealth/{pension.id}")


def test_an_archived_schemes_projection_is_out_of_the_yearly_total(doc):
    doc.wealth_accounts[1].archived = True
    assert calc.projection_total(doc) == 1_150_000


def test_an_archived_accounts_past_valuations_stay_in_the_activity(client, pension, today):
    doc = reload()
    doc.snapshots_for(pension.id)[0].as_of = today - timedelta(days=2)
    store.save(doc, store.load()[1])
    before = calc.recent_movements(doc, today)
    assert any("A Pension" in m.label for m in before)

    client.post(f"/wealth/accounts/{pension.id}/archive")

    assert calc.recent_movements(reload(), today) == before
    assert "A Pension" in page(client, "/today")


def test_archived_accounts_have_a_tile_and_a_page_only_when_there_are_some(client, pension):
    assert tile(page(client, "/wealth"), "Archived") is None
    assert "Nothing archived." in page(client, "/wealth/archived")

    client.post(f"/wealth/accounts/{pension.id}/archive")

    html = page(client, "/wealth")
    assert "1 account" in (tile(html, "Archived") or "")
    assert 'href="/wealth/archived"' in html
    listed = page(client, "/wealth/archived")
    assert f'href="/wealth/{pension.id}"' in listed
    assert "£23,679" in listed
    assert "Army" not in listed and "Nothing archived." not in listed


def test_an_archived_account_offers_restore_and_a_delete_behind_a_confirm(client, pension):
    client.post(f"/wealth/accounts/{pension.id}/archive")
    html = page(client, f"/wealth/{pension.id}")
    assert "This account is archived" in html
    assert f'action="/wealth/accounts/{pension.id}/restore"' in html
    details = html[html.index("<details") : html.index("</details>")]
    assert "<summary>Delete for good</summary>" in details
    assert f'action="/wealth/accounts/{pension.id}/delete"' in details
    assert "A Pension and its valuations" in details
    assert "/archive" not in page(client, f"/wealth/{pension.id}/edit")

    response = client.post(f"/wealth/accounts/{pension.id}/delete")
    assert response.url.path == "/wealth"
    document = reload()
    assert document.account(pension.id) is None
    assert document.snapshots_for(pension.id) == []
    assert integrity.check(document) == []


def test_a_live_account_is_not_deleted_by_a_page_left_open(client, pension):
    before = reload()
    response = client.post(f"/wealth/accounts/{pension.id}/delete", headers=HTML)
    assert response.status_code == 422
    assert "Archive it first, then delete it." in response.text
    assert reload() == before


def test_an_archived_account_takes_no_new_valuation(client, pension):
    client.post(f"/wealth/accounts/{pension.id}/archive")
    assert tile(page(client, f"/wealth/{pension.id}"), "New valuation") is None
    form = client.get(f"/wealth/{pension.id}/snapshot", follow_redirects=False)
    assert form.headers["location"] == f"/wealth/{pension.id}"

    before = reload()
    response = client.post(
        f"/wealth/{pension.id}/snapshot",
        data={"as_of": "2026-09-20", "current": "25000"},
        headers=HTML,
    )
    assert response.status_code == 422
    assert "A Pension is archived. Restore it to add a valuation." in response.text
    assert reload() == before


@pytest.mark.parametrize("action", ["archive", "restore", "delete"])
def test_the_army_and_state_pensions_are_neither_archived_nor_deleted(client, stored, action):
    army = stored.wealth_accounts[1]
    response = client.post(f"/wealth/accounts/{army.id}/{action}", headers=HTML)
    assert response.status_code == 422
    assert "can&#39;t be archived or deleted" in response.text
    assert reload() == stored
    html = page(client, f"/wealth/{army.id}")
    assert not any(f"/{a}" in html for a in ("archive", "restore", "delete"))


@pytest.mark.parametrize("action", ["archive", "restore", "delete"])
def test_an_account_deleted_since_says_so(client, stored, action):
    response = client.post(f"/wealth/accounts/nosuchid/{action}")
    assert response.status_code == 404
    assert response.json() == {"detail": "That account no longer exists."}


# --- /mcp ---------------------------------------------------------------------


def test_mcp_lists_archived_renewals_last_and_never_due(client, renewal):
    assert records(client, "renewals")["renewals"][0]["due"] is True
    client.post(f"/renewals/{renewal.id}/archive")

    listed = records(client, "renewals")["renewals"]
    assert [r["kind"] for r in listed] == ["Mortgage", "SIM", "Car MOT"]
    assert [r["archived"] for r in listed] == [None, None, True]
    assert listed[-1]["due"] is False
    assert "Car MOT" not in answer(client, "finances_summary")


def test_mcp_lists_archived_accounts_last_and_out_of_the_totals(client, pension):
    assert records(client, "pensions")["wealth_accounts"][0]["out_of_date"] is True
    client.post(f"/wealth/accounts/{pension.id}/archive")

    page = records(client, "pensions")
    listed = page["wealth_accounts"]
    assert [a["company"] for a in listed] == ["Army", "State", "A Pension"]
    assert [a["archived"] for a in listed] == [None, None, True]
    assert listed[-1]["out_of_date"] is False
    assert page["valued_total_pence"] == page["retirement_estimate_total_pence"] == 0
    assert page["yearly_projection_total_pence"] == 2_000_000
    assert "A Pension" in {s["company"] for s in page["wealth_snapshots"]}
    assert "across 2 accounts" in answer(client, "finances_summary")


def test_mcp_says_there_are_no_pensions_when_all_are_archived(client, stored):
    for account in stored.wealth_accounts:
        account.archived = True
    store.save(stored, store.load()[1])
    assert "Pensions: none yet." in answer(client, "finances_summary")


def test_archived_renewals_are_listed_soonest_first(client, stored):
    for renewal, day in zip(stored.renewals, (date(2027, 3, 1), date(2027, 1, 1)), strict=False):
        renewal.archived = True
        renewal.expires_on = day
    store.save(stored, store.load()[1])
    listed = page(client, "/renewals/archived")
    assert listed.index("Mortgage") < listed.index("Car MOT")
