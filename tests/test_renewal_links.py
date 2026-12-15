"""A renewal linked to the money-out line that pays for it."""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import date

import pytest
from appkit import integrity as kit
from test_forms import submit

from finances import calc, digest, integrity, store
from finances.model import Document, Line, Renewal

TODAY = date(2026, 9, 20)


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)


def _text(fragment: str) -> str:
    return " ".join(html_lib.unescape(re.sub(r"<[^>]*>", " ", fragment)).split())


@pytest.fixture
def linked() -> tuple[Line, Renewal]:
    """A due renewal linked to a £12.50 line, saved."""
    line = Line(name="Car insurance", amount_pence=1_250)
    renewal = Renewal(
        kind="Car cover", company="An Insurer", expires_on=date(2026, 10, 1), line_id=line.id
    )
    store.save(Document(outgoings=[line], renewals=[renewal]))
    return line, renewal


def _renewal(renewal_id: str) -> Renewal:
    return next(r for r in store.load()[0].renewals if r.id == renewal_id)


def _post(client, renewal: Renewal, **fields: str):
    data = {"kind": renewal.kind, "expires_on": "2026-10-01", **fields}
    return client.post(f"/renewals/{renewal.id}", data=data, headers={"accept": "text/html"})


def _store(line: Line, renewal: Renewal) -> None:
    store.save(Document(outgoings=[line], renewals=[renewal]), store.load()[1])


# --- 7. linking and unlinking ---------------------------------------------------


def test_the_renewal_page_offers_the_money_out_lines(client, linked):
    line, renewal = linked
    page = client.get(f"/renewals/{renewal.id}").text
    assert re.search(rf'<option value="{line.id}"\s+selected', page)
    assert 'name="line_id"' in client.get("/renewals/add").text


def test_editing_a_renewal_links_keeps_and_unlinks_it(client, linked):
    line, renewal = linked
    renewal.line_id = None
    _store(line, renewal)
    _post(client, renewal, line_id=line.id)
    assert _renewal(renewal.id).line_id == line.id
    _post(client, renewal)
    assert _renewal(renewal.id).line_id == line.id
    _post(client, renewal, line_id="")
    assert _renewal(renewal.id).line_id is None


def test_a_new_renewal_can_be_linked(client, linked):
    line, _ = linked
    soon = {"expires_on": "2027-01-01"}
    client.post("/renewals/add", data={"kind": "Breakdown", "line_id": line.id, **soon})
    client.post("/renewals/add", data={"kind": "Passport", "line_id": "", **soon})
    added = {r.kind: r.line_id for r in store.load()[0].renewals}
    assert (added["Breakdown"], added["Passport"]) == (line.id, None)


@pytest.mark.parametrize("path", ["/renewals/add", "edit"])
def test_linking_to_a_line_that_is_not_money_out_is_refused(client, linked, path):
    _, renewal = linked
    url = f"/renewals/{renewal.id}" if path == "edit" else path
    response = client.post(
        url,
        data={"kind": "Typed name", "line_id": "ffffffff", "expires_on": "2027-01-01"},
        headers={"accept": "text/html"},
    )
    assert response.status_code == 422
    assert "money-out line" in response.text
    assert 'value="Typed name"' in response.text
    assert [r.kind for r in store.load()[0].renewals] == ["Car cover"]


def test_an_unlinked_renewal_is_stored_so_an_older_release_reads_it():
    line = Line(name="Car insurance")
    doc = Document(outgoings=[line], renewals=[Renewal(kind="Car cover")])

    def previous_release(document: Document) -> str:
        data = json.loads(document.to_json())
        for item in data["renewals"]:
            item.pop("line_id", None)
        return json.dumps(data)

    assert json.loads(doc.to_json())["renewals"][0]["line_id"] is None
    assert kit.roundtrip(doc.to_json().encode(), integrity.parse, previous_release) == []


# --- 8. shown on the renewal ----------------------------------------------------


def test_a_linked_renewal_shows_the_line_and_its_monthly_amount(client, linked):
    line, renewal = linked
    for url in ("/renewals", f"/renewals/{renewal.id}"):
        page = client.get(url).text
        assert f'href="/monthly/{line.id}?from=renewals"' in page, url
        assert "Money out: Car insurance · £12.50 a month" in _text(page), url
        assert "inactive" not in _text(page), url


def test_a_link_to_an_inactive_line_stays_and_says_so(client, linked):
    line, renewal = linked
    line.active = False
    _store(line, renewal)
    for url in ("/renewals", f"/renewals/{renewal.id}"):
        assert "Car insurance · £12.50 a month · inactive" in _text(client.get(url).text), url
    _post(client, renewal, line_id=line.id)
    assert _renewal(renewal.id).line_id == line.id


def test_a_link_to_a_line_that_is_gone_is_ignored(client, linked):
    line, renewal = linked
    client.post(f"/monthly/{line.id}/delete")
    for url in ("/renewals", f"/renewals/{renewal.id}", "/today"):
        response = client.get(url)
        assert response.status_code == 200
        assert "a month" not in _text(response.text), url


def test_a_link_survives_a_save_while_its_line_is_money_in(client, linked):
    line, renewal = linked
    store.save(Document(income=[line], renewals=[renewal]), store.load()[1])
    url = f"/renewals/{renewal.id}"
    page = client.get(url).text
    assert "Car insurance (not counting now)" in _text(page)
    assert "a month" not in _text(page)
    assert submit(client, url, url, comment="rang them").status_code == 200
    assert _renewal(renewal.id).line_id == line.id
    assert submit(client, url, url, line_id="").status_code == 200
    assert _renewal(renewal.id).line_id is None


# --- 9. shown on the line -------------------------------------------------------


def test_a_lines_page_lists_its_renewals_with_their_dates(client, linked):
    line, renewal = linked
    rolling = Renewal(kind="Breakdown", rolling=True, line_id=line.id)
    other = Renewal(kind="Passport", expires_on=date(2027, 1, 1))
    store.save(Document(outgoings=[line], renewals=[renewal, rolling, other]), store.load()[1])
    page = client.get(f"/monthly/{line.id}").text
    assert f'href="/renewals/{renewal.id}"' in page
    assert f'href="/renewals/{rolling.id}"' in page
    assert f'href="/renewals/{other.id}"' not in page
    text = _text(page)
    assert "Car cover An Insurer 1 Oct 26" in text
    assert "Breakdown rolling" in text


def test_a_line_without_renewals_lists_none(client, stored):
    assert "Renewals" not in client.get(f"/monthly/{stored.outgoings[0].id}").text


# --- 10. Today and the digest ---------------------------------------------------


def test_a_due_linked_renewal_says_what_it_costs_a_month(client, linked):
    document = store.load()[0]
    detail = "An Insurer — in 11 days · £12.50 a month"
    (item,) = calc.attention(document, TODAY).items
    assert item.detail == detail
    assert detail in _text(client.get("/today").text)
    composed = digest.compose(document, TODAY)
    assert detail in composed.text
    assert detail in composed.html


def test_a_due_renewal_on_an_inactive_line_says_it_is_inactive(linked):
    line, renewal = linked
    line.active = False
    (item,) = calc.attention(Document(outgoings=[line], renewals=[renewal]), TODAY).items
    assert item.detail.endswith("£12.50 a month, inactive")


def test_linking_changes_no_total(linked):
    linked_doc = store.load()[0]
    bare = linked_doc.model_copy(deep=True)
    bare.renewals[0].line_id = None
    assert calc.summary(linked_doc) == calc.summary(bare)
