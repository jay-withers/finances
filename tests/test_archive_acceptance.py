"""Archiving renewals and pension accounts, tested from the request alone."""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

import pytest
from test_acceptance_pots_renewals_left import text_of
from test_forms import HTML, form, forms
from test_mcp import TOKEN, answer, records

from finances import calc, digest, store
from finances.model import Document, Renewal, WealthAccount, WealthSnapshot

TODAY = date(2026, 9, 20)


def reload() -> Document:
    return store.load()[0]


def raw() -> str:
    return Path(os.environ["LOCAL_STATE_PATH"]).read_text()


def renewal(kind: str = "Car MOT") -> Renewal:
    return next(r for r in reload().renewals if r.kind == kind)


def account(company: str = "A Pension") -> WealthAccount:
    return next(a for a in reload().wealth_accounts if a.company == company)


@pytest.fixture(autouse=True)
def _setup(request, monkeypatch):
    monkeypatch.setattr("finances.api.routes._today", lambda: TODAY)
    monkeypatch.setattr("finances.mcp._today", lambda: TODAY)
    monkeypatch.setenv("MCP_TOKEN", TOKEN)
    if "client" in request.fixturenames:
        request.getfixturevalue("client").headers.update(HTML)


def press(client, page: str, action: str, verb: str, fallback: dict[str, str]):
    """Press `verb` on the edit form, sending its fields as a browser does, or `fallback`
    where the page has no such form."""
    html = client.get(page).text
    shown = any(action in f.actions for f in forms(html))
    fields = form(html, action).fields if shown else fallback
    return client.post(action, data={**fields, verb: "1"})


def change(client, verb: str, kind: str = "Car MOT"):
    path = f"/renewals/{renewal(kind).id}"
    if verb == "delete":
        return client.post(f"{path}/delete")
    return press(client, path, path, verb, {"kind": kind})


def change_account(client, verb: str, company: str = "A Pension"):
    found = account(company).id
    path = f"/wealth/accounts/{found}"
    if verb != "archive":
        return client.post(f"{path}/{verb}")
    return press(client, f"/wealth/{found}/edit", path, verb, {"company": company})


def totals() -> tuple[int, int, int]:
    doc = reload()
    return (
        calc.wealth_total(doc),
        calc.projection_total(doc),
        calc.retirement_estimate_total(doc, TODAY),
    )


def tile(page: str, href: str) -> str | None:
    found = re.search(rf'<a class="tile[^"]*" href="{re.escape(href)}">.*?</a>', page, re.S)
    return text_of(found.group(0)) if found else None


def actions(page: str) -> set[str]:
    """What the page's forms and named buttons do."""
    paths = re.findall(r'(?:form)?action="([^"]+)"', page)
    named = re.findall(r'<button[^>]*\bname="([^"]+)"', page)
    return {a.rsplit("/", 1)[-1] for a in paths} | set(named)


def posting(base: str, verb: str) -> tuple[str, dict[str, str]]:
    """The address and fields that ask for `verb`, for a post with no page behind it."""
    if verb == "delete" or (verb == "restore" and base.startswith("/wealth/")):
        return f"{base}/{verb}", {}
    return base, {"kind": "Any", "rolling": "1", "company": "Any", verb: "1"}


def link(kind: str = "Car MOT", line: str = "Bills") -> str:
    """Link a renewal to the money-out line that pays for it."""
    doc = reload()
    target = next(x for x in doc.outgoings if x.name == line)
    next(r for r in doc.renewals if r.kind == kind).line_id = target.id
    store.save(doc, store.load()[1])
    return target.id


# --- renewals -----------------------------------------------------------------


def test_a_live_renewal_offers_archive_and_no_delete(client):
    page = client.get(f"/renewals/{renewal().id}").text
    assert "archive" in actions(page)
    assert not {"delete", "restore"} & actions(page)
    assert "delete" not in text_of(page).lower()
    assert "<details" not in page  # one tap, not two


def test_archiving_a_renewal_and_restoring_it_loses_nothing(client):
    link()
    before = reload().model_dump()
    assert change(client, "archive").status_code == 200
    assert [r.id for r in reload().renewals] == [r["id"] for r in before["renewals"]]
    page = client.get(f"/renewals/{renewal().id}").text
    assert "archived" in text_of(page).lower()
    assert {"restore", "delete"} <= actions(page)
    assert "archive" not in actions(page)
    assert "Delete for good" in page
    assert re.search(r'<details.*?/delete".*?</details>', page, re.S)
    change(client, "restore")
    assert reload().model_dump() == before
    assert "Car MOT" in text_of(client.get("/renewals").text)


def test_an_archived_renewal_is_nowhere_it_could_look_live(client):
    line_id = link()
    quiet = calc.attention(reload(), TODAY).quiet_renewals
    pages = ["/", "/today", "/renewals", f"/monthly/{line_id}", "/monthly", "/monthly/out"]
    assert "Car MOT" in client.get("/today").text
    assert "Car MOT" in client.get(f"/monthly/{line_id}").text
    change(client, "archive")
    client.get("/")  # the confirmation shows once
    for url in pages:
        assert "Car MOT" not in client.get(url).text, url
    tiles = client.get("/renewals").text
    assert "2 tracked" in (tile(tiles, "/renewals/add") or "")
    found = calc.attention(reload(), TODAY)
    assert found.quiet_renewals == quiet
    assert not [i for i in found.items if "MOT" in i.title]
    composed = digest.compose(reload(), TODAY)
    for body in (composed.text, composed.html, composed.subject):
        assert "Car MOT" not in body


def test_a_quiet_week_counts_only_what_is_live(client):
    store.save(
        Document(
            renewals=[Renewal(kind="Far", expires_on=date(2029, 1, 1)), Renewal(kind="Old")],
            wealth_accounts=[WealthAccount(company="Kept"), WealthAccount(company="Moved")],
        ),
        store.load()[1],
    )
    change(client, "archive", "Old")
    change_account(client, "archive", "Moved")
    composed = digest.compose(reload(), TODAY)
    for body in (composed.text, composed.html):
        assert "1 renewal(s)" in body
        assert "1 wealth account(s)" in body
    page = text_of(client.get("/today").text)
    assert "1 renewal, 0 savings pots and 1 pension account checked" in page


def test_an_archived_quiet_renewal_leaves_the_quiet_count(client):
    before = calc.attention(reload(), TODAY).quiet_renewals
    change(client, "archive", "Mortgage")
    assert calc.attention(reload(), TODAY).quiet_renewals == before - 1


def test_an_overdue_archived_renewal_is_not_due(client):
    doc = reload()
    doc.renewals[0].expires_on = date(2026, 9, 1)
    store.save(doc, store.load()[1])
    change(client, "archive")
    client.get("/")
    assert "MOT" not in client.get("/").text
    assert "MOT" not in client.get("/today").text
    archived = client.get("/renewals/archived").text
    assert "Car MOT" in archived
    assert "ago" not in text_of(archived)


def test_home_with_every_renewal_archived(client):
    for kind in ("Car MOT", "Mortgage", "SIM"):
        change(client, "archive", kind)
    client.get("/")
    shown = tile(client.get("/").text, "/renewals") or ""
    assert not re.search("MOT|Mortgage|SIM", shown)
    assert "in 47" not in shown
    page = client.get("/renewals")
    assert page.status_code == 200
    assert "3 renewals" in (tile(page.text, "/renewals/archived") or "")


def test_the_archived_renewals_page(client):
    assert tile(client.get("/renewals").text, "/renewals/archived") is None
    assert "Nothing archived." in client.get("/renewals/archived").text
    change(client, "archive", "SIM")
    change(client, "archive")
    assert tile(client.get("/renewals").text, "/renewals/archived")
    page = client.get("/renewals/archived").text
    assert "Nothing archived" not in page
    for kind in ("SIM", "Car MOT"):
        assert f'href="/renewals/{renewal(kind).id}"' in page
    assert renewal("Mortgage").id not in page
    for kind in ("SIM", "Car MOT"):
        change(client, "delete", kind)
    assert tile(client.get("/renewals").text, "/renewals/archived") is None


def test_a_live_renewal_cannot_be_deleted(client):
    before = raw()
    response = change(client, "delete")
    assert response.status_code == 422
    assert "archive" in text_of(response.text).lower()
    assert raw() == before


def test_a_restored_renewal_cannot_be_deleted_by_a_stale_tab(client):
    change(client, "archive")
    change(client, "restore")
    before = raw()
    assert change(client, "delete").status_code == 422
    assert raw() == before


def test_deleting_an_archived_renewal_removes_only_it(client):
    line_id = link()
    change(client, "archive")
    gone = renewal().id
    before = reload().model_dump()
    assert change(client, "delete").status_code == 200
    before["renewals"] = [r for r in before["renewals"] if r["id"] != gone]
    assert reload().model_dump() == before
    assert client.get(f"/monthly/{line_id}").status_code == 200
    assert gone not in raw()


def test_editing_an_archived_renewal_leaves_it_archived(client):
    change(client, "archive")
    client.post(
        f"/renewals/{renewal().id}",
        data={"kind": "Car MOT", "expires_on": "2026-09-22", "comment": "sold <b>it</b>"},
    )
    assert renewal().comment == "sold <b>it</b>"
    assert "Car MOT" not in client.get("/renewals").text
    assert "Car MOT" in client.get("/renewals/archived").text


def test_the_paying_line_can_still_be_deleted(client):
    line_id = link()
    change(client, "archive")
    page = client.get(f"/monthly/{line_id}").text
    assert "MOT" not in page
    assert client.post(f"/monthly/{line_id}/delete").status_code == 200
    change(client, "restore")
    assert client.get(f"/renewals/{renewal().id}").status_code == 200
    assert client.get("/today").status_code == 200


@pytest.mark.parametrize("base", ["/renewals/nosuchid", "/wealth/accounts/nosuchid"])
@pytest.mark.parametrize("verb", ["archive", "restore", "delete"])
def test_unknown_ids_are_not_found(client, base, verb):
    before = raw()
    url, data = posting(base, verb)
    assert client.post(url, data=data).status_code == 404
    assert raw() == before


@pytest.mark.parametrize("verb", ["archive", "restore"])
def test_repeating_a_change_is_harmless(client, verb):
    change(client, "archive")
    change_account(client, "archive")
    if verb == "restore":
        change(client, "restore")
        change_account(client, "restore")
    before = reload().model_dump()
    assert change(client, verb).status_code == 200
    assert change_account(client, verb).status_code == 200
    assert reload().model_dump() == before


@pytest.mark.parametrize("verb", ["archive", "restore", "delete"])
def test_signed_out_changes_nothing(anonymous, verb):
    before = raw()
    for base in (f"/renewals/{renewal().id}", f"/wealth/accounts/{account().id}"):
        url, data = posting(base, verb)
        assert anonymous.post(url, data=data).status_code in (303, 401)
    for url in ("/renewals/archived", "/wealth/archived"):
        response = anonymous.get(url)
        assert response.status_code in (303, 401)
        assert "Nothing archived" not in response.text
    assert raw() == before


def test_names_are_escaped_on_the_archived_pages(client):
    doc = reload()
    doc.renewals[0].kind = doc.wealth_accounts[0].company = "<i>é & £</i>"
    store.save(doc, store.load()[1])
    change(client, "archive", "<i>é & £</i>")
    change_account(client, "archive", "<i>é & £</i>")
    urls = [
        "/renewals/archived",
        f"/renewals/{doc.renewals[0].id}",
        "/wealth/archived",
        f"/wealth/{doc.wealth_accounts[0].id}",
    ]
    for url in urls:
        page = client.get(url).text
        assert "<i>" not in page, url
        assert "<i>é & £</i>" in text_of(page) or "&lt;i&gt;" in page, url


# --- pension accounts ---------------------------------------------------------


def test_a_live_account_offers_archive_and_no_delete(client):
    pages = "".join(client.get(f"/wealth/{account().id}{p}").text for p in ("", "/edit"))
    assert "archive" in actions(pages)
    assert not {"delete", "restore"} & actions(pages)


def test_archiving_an_account_and_restoring_it_loses_nothing(client):
    before = reload().model_dump()
    assert change_account(client, "archive").status_code == 200
    assert reload().model_dump()["wealth_snapshots"] == before["wealth_snapshots"]
    page = client.get(f"/wealth/{account().id}").text
    assert "archived" in text_of(page).lower()
    assert {"restore", "delete"} <= actions(page)
    assert re.search(r"<details.*?Delete for good.*?/delete\".*?</details>", page, re.S)
    assert "archive" not in actions(page + client.get(f"/wealth/{account().id}/edit").text)
    change_account(client, "restore")
    assert reload().model_dump() == before


def test_an_archived_account_is_out_of_the_current_figures(client):
    assert "£23,679" in client.get("/wealth").text
    assert "£23,679" in (tile(client.get("/").text, "/wealth") or "")
    before = totals()
    change_account(client, "archive")
    client.get("/")
    page = client.get("/wealth").text
    assert "A Pension" not in page
    assert "£23,679" not in page
    assert "2 accounts" in (tile(page, "/wealth/add") or "")
    assert "1 account" in (tile(page, "/wealth/archived") or "")
    assert "£23,679" not in client.get("/").text
    after = totals()
    assert before != after
    for url in ("/", "/today"):
        assert "out of date" not in client.get(url).text, url
        assert "A Pension" not in client.get(url).text, url
    composed = digest.compose(reload(), TODAY)
    for body in (composed.text, composed.html):
        assert "A Pension" not in body
        assert "23,679" not in body
        assert "out of date" not in body


def test_every_account_archived(client):
    doc = reload()
    doc.wealth_accounts = doc.wealth_accounts[:1]
    doc.wealth_snapshots = doc.wealth_snapshots[:1]
    store.save(doc, store.load()[1])
    change_account(client, "archive")
    client.get("/")
    for url in ("/", "/today", "/wealth", "/wealth/archived", "/insights"):
        page = client.get(url)
        assert page.status_code == 200, url
        assert "out of date" not in page.text, url
        assert "£23,679" not in page.text or url == "/wealth/archived"


def test_past_valuations_stay_in_the_activity(client):
    form = {"as_of": "2026-09-18", "current": "24000"}
    client.post(f"/wealth/{account().id}/snapshot", data=form)
    assert "A Pension" in client.get("/today").text
    change_account(client, "archive")
    client.get("/")
    assert "A Pension" in client.get("/today").text
    assert "A Pension" in digest.compose(reload(), TODAY).text


def test_an_archived_account_takes_no_new_valuation(client):
    change_account(client, "archive")
    url = f"/wealth/{account().id}"
    page = client.get(url).text
    assert tile(page, f"{url}/snapshot") is None
    assert "New valuation" not in page
    before = raw()
    response = client.post(f"{url}/snapshot", data={"as_of": "2026-09-19", "current": "1"})
    assert response.status_code == 422
    assert "archived" in text_of(response.text).lower()
    assert raw() == before
    assert 'name="as_of"' not in client.get(f"{url}/snapshot").text
    # Its history can still be read.
    assert "£23,679" in client.get(f"{url}/history").text


def test_a_live_account_cannot_be_deleted(client):
    before = raw()
    response = change_account(client, "delete")
    assert response.status_code == 422
    assert "archive" in text_of(response.text).lower()
    assert raw() == before


def test_deleting_an_archived_account_takes_its_valuations_only(client):
    change_account(client, "archive")
    gone = account().id
    before = reload().model_dump()
    assert change_account(client, "delete").status_code == 200
    before["wealth_accounts"] = [a for a in before["wealth_accounts"] if a["id"] != gone]
    before["wealth_snapshots"] = [s for s in before["wealth_snapshots"] if s["account_id"] != gone]
    assert reload().model_dump() == before
    assert gone not in raw()


@pytest.mark.parametrize("company", ["Army", "State"])
def test_a_state_pension_is_neither_archived_nor_deleted(client, company):
    before = raw()
    pages = "".join(client.get(f"/wealth/{account(company).id}{p}").text for p in ("", "/edit"))
    assert not {"archive", "restore", "delete"} & actions(pages)
    for verb in ("archive", "delete", "restore"):
        assert 400 <= change_account(client, verb, company).status_code < 500, verb
    assert raw() == before


def test_editing_an_archived_account_leaves_it_archived(client):
    change_account(client, "archive")
    client.post(f"/wealth/accounts/{account().id}", data={"company": "A Pension", "notes": "moved"})
    assert account().notes == "moved"
    client.get("/")
    assert "A Pension" not in client.get("/wealth").text
    assert "A Pension" in client.get("/wealth/archived").text


# --- the stored document ------------------------------------------------------


def test_nothing_archived_stores_nothing_new(client):
    """An older release reading this document has no value to drop."""

    def stored(value: object) -> list[object]:
        if isinstance(value, dict):
            return [v for k, v in value.items() if k == "archived"] + [
                x for v in value.values() for x in stored(v)
            ]
        return [x for v in value for x in stored(v)] if isinstance(value, list) else []

    def outside_pots() -> list[object]:
        return stored({k: v for k, v in json.loads(raw()).items() if k != "pots"})

    assert [v for v in outside_pots() if v is not None] == []
    change(client, "archive")
    change_account(client, "archive")
    assert [v for v in outside_pots() if v is not None] == [True, True]
    change(client, "restore")
    change_account(client, "restore")
    assert [v for v in outside_pots() if v is not None] == []


def test_a_document_from_before_loads_as_live(client):
    data = json.loads(raw())
    for key in ("renewals", "wealth_accounts"):
        for item in data[key]:
            item.pop("archived", None)
    before = json.dumps(data)
    Path(os.environ["LOCAL_STATE_PATH"]).write_text(before)
    assert "3 tracked" in client.get("/renewals").text
    assert "3 accounts" in client.get("/wealth").text
    assert tile(client.get("/renewals").text, "/renewals/archived") is None
    assert tile(client.get("/wealth").text, "/wealth/archived") is None


# --- /mcp ---------------------------------------------------------------------


def test_mcp_says_what_is_archived_and_leaves_it_out(client):
    whole = records(client, "renewals")
    pensions = records(client, "pensions")
    assert whole["renewals"][0]["kind"] == "Car MOT"
    change(client, "archive")
    change_account(client, "archive")

    listed = records(client, "renewals")["renewals"]
    assert [r["kind"] for r in listed][-1] == "Car MOT"
    assert listed[-1]["archived"] is True
    assert not any(r.get("archived") for r in listed[:-1])
    assert not any(v for k, v in listed[-1].items() if "due" in k or "overdue" in k)

    after = records(client, "pensions")
    accounts = after["wealth_accounts"]
    assert [a["company"] for a in accounts][-1] == "A Pension"
    assert accounts[-1]["archived"] is True
    assert after["wealth_snapshots"] == pensions["wealth_snapshots"]
    totals = {k: v for k, v in after.items() if not isinstance(v, list)}
    assert "2367900" not in json.dumps(totals)

    summary = answer(client, "finances_summary")
    for word in ("Car MOT", "A Pension", "23,679", "2367900", "out of date"):
        assert word not in summary, word


def test_mcp_with_everything_archived(client):
    for kind in ("Car MOT", "Mortgage", "SIM"):
        change(client, "archive", kind)
    change_account(client, "archive")
    assert all(r["archived"] for r in records(client, "renewals")["renewals"])
    summary = answer(client, "finances_summary")
    assert not re.search("Car MOT|SIM|A Bank", summary)
    records(client, "pensions")


def test_archiving_takes_an_account_out_of_all_three_totals(client):
    doc = reload()
    other = WealthAccount(company="Kept", target_retirement_year=2046)
    doc.wealth_accounts.append(other)
    doc.wealth_snapshots.append(
        WealthSnapshot(account_id=other.id, as_of=date(2026, 9, 1), current_pence=100_000)
    )
    store.save(doc, store.load()[1])
    alone = totals()
    doc = reload()
    extra = WealthAccount(company="Gone", target_retirement_year=2046, assumed_growth_rate=0.05)
    doc.wealth_accounts.append(extra)
    doc.wealth_snapshots.append(
        WealthSnapshot(
            account_id=extra.id,
            as_of=date(2026, 9, 1),
            current_pence=5_000_000,
            yearly_projection_pence=300_000,
        )
    )
    store.save(doc, store.load()[1])
    assert totals() != alone
    change_account(client, "archive", "Gone")
    assert totals() == alone
