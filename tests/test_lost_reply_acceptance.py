"""A save that landed though its reply was lost: payday, corrections and an overtaking writer."""

from __future__ import annotations

from datetime import date

import pytest
import requests
from test_double_saves import ADDS
from test_forms import submit, visible
from test_store_faults import (  # noqa: F401
    CHANGES,
    MORE_ADDS,
    Google,
    _no_waiting,
    _today,
    app,
    google,
    lost_reply,
    someone_else_adds,
    things,
)

from finances.model import Document, PaydayRun, PotEntry, WealthAccount


def overtaken(google: Google) -> None:  # noqa: F811
    """The upload lands, its reply is lost, and someone else saves before the retry."""
    google.write()
    someone_else_adds("Theirs")(google)
    raise requests.ConnectionError("connection reset")


# Accepted: see the storage section of CLAUDE.md.
OVERTAKEN = pytest.mark.xfail(reason="our own write can't be told from theirs", strict=True)


def _prepared(google: Google, doc: Document) -> dict[str, str]:  # noqa: F811
    """`doc` with a payday recorded for August, and an archived renewal and account."""
    top_up = PotEntry(
        pot_id=doc.pots[0].id, on=date(2026, 8, 28), amount_pence=45_000, kind="payday"
    )
    run = PaydayRun(month="2026-08", run_on=date(2026, 8, 28), entry_ids=[top_up.id])
    doc.pot_entries.append(top_up)
    doc.payday_runs.append(run)
    doc.renewals[1].archived = True
    doc.wealth_accounts.append(WealthAccount(company="Closed", archived=True))
    google.text = doc.to_json()
    return {
        "pot": doc.pots[0].id,
        "car": doc.pots[1].id,
        "entry": doc.pot_entries[2].id,
        "line": doc.outgoings[0].id,
        "renewal": doc.renewals[0].id,
        "old": doc.renewals[1].id,
        "account": doc.wealth_accounts[0].id,
        "closed": doc.wealth_accounts[-1].id,
        "snapshot": doc.wealth_snapshots[0].id,
        "run": run.id,
        "transfer": doc.transfers[1].id,
    }


PAYDAY = {
    "record payday": ("/payday?on=2026-09-28", "/payday/run", "September's payday recorded"),
    "remove payday": (
        "/payday?on=2026-08-28",
        "/payday/runs/{run}/delete",
        "August's payday removed",
    ),
    "delete a transfer": ("/payday", "/payday/transfers/{transfer}/delete", "Saved"),
    "delete an entry": ("/pots/{car}/ledger", "/pots/{car}/entry/{entry}/delete", "Deleted"),
    "delete a valuation": (
        "/wealth/{account}/history",
        "/wealth/{account}/snapshot/{snapshot}/delete",
        "Deleted",
    ),
    "restore an account": ("/wealth/{closed}", "/wealth/accounts/{closed}/restore", "Restored"),
}


@pytest.mark.parametrize("fault", [lost_reply, overtaken])
@pytest.mark.parametrize("what", PAYDAY)
def test_payday_and_corrections_with_a_lost_reply(app, google, doc, what, fault):  # noqa: F811
    ids = _prepared(google, doc)
    page, action, says = PAYDAY[what]
    google.faults = [fault]
    answer = submit(app, page.format(**ids), action.format(**ids))
    assert answer.status_code == 200, visible(answer.text)[:400]
    assert says in visible(answer.text)
    after = google.document
    if what == "record payday":
        run = after.payday_run_for("2026-09")
        assert run is not None
        assert len(after.payday_runs) == 2
        topped = [e for e in after.pot_entries if e.kind == "payday" and e.on.month == 9]
        assert sorted(e.id for e in topped) == sorted(run.entry_ids)
        assert sum(e.amount_pence for e in topped) == 50_000
    else:
        assert after.to_json() != doc.to_json()


@OVERTAKEN
@pytest.mark.parametrize("what", [*ADDS, *MORE_ADDS])
def test_an_add_overtaken_after_its_lost_reply(app, google, doc, what):  # noqa: F811
    """The person tapped once, so the page confirms the add, never "nothing added"."""
    ids = _prepared(google, doc)
    page, action, typed = {**ADDS, **MORE_ADDS}[what]
    typed = {name: value.format(**ids) for name, value in typed.items()}
    google.faults = [overtaken]
    answer = submit(app, page.format(**ids), action.format(**ids), **typed)
    assert answer.status_code == 200, visible(answer.text)[:400]
    # theirs, plus this one (a move is an entry in each pot)
    assert things(google.document) == things(doc) + 1 + (2 if what == "move" else 1)
    assert "nothing added" not in visible(answer.text)


@pytest.mark.parametrize(
    "what",
    [
        pytest.param(what, marks=OVERTAKEN)
        if what in ("delete a renewal", "delete an account")
        else what
        for what in CHANGES
    ],
)
def test_a_change_overtaken_after_its_lost_reply(app, google, doc, what):  # noqa: F811
    ids = _prepared(google, doc)
    page, action, button, typed, says = CHANGES[what]
    google.faults = [overtaken]
    answer = submit(app, page.format(**ids), action.format(**ids), button, **typed)
    assert "Theirs" in [p.name for p in google.document.pots]
    assert answer.status_code == 200, visible(answer.text)[:400]
    assert says in visible(answer.text)


def test_the_first_ever_save_survives_a_lost_reply(app, google):  # noqa: F811
    page = app.get("/pots/add").text
    google.text, google.generation = "{}", 0
    google.read_faults = [lambda google: 404]  # then the listing, which finds the bucket
    google.faults = [lost_reply]
    answer = submit(app, page, "/pots/add", name="Boat")
    assert answer.status_code == 200 and "Added" in visible(answer.text)
    assert [p.name for p in google.document.pots] == ["Boat"]


def test_someone_else_making_the_same_edit_first_is_not_an_error(app, google, doc):  # noqa: F811
    def same(google: Google) -> None:
        document = google.document
        document.pots[0].name = "New"
        google.store(document.to_json())

    google.faults = [same]
    pot = doc.pots[0].id
    answer = submit(app, f"/pots/{pot}/edit", f"/pots/{pot}/edit", name="New")
    assert answer.status_code == 200 and "Saved" in visible(answer.text)
    assert google.document.pots[0].name == "New"


def test_names_outside_ascii_survive_a_lost_reply(app, google):  # noqa: F811
    google.faults = [lost_reply]
    answer = submit(app, "/pots/add", "/pots/add", name="Été ☀ £")
    assert "Added" in visible(answer.text)
    assert [p.name for p in google.document.pots].count("Été ☀ £") == 1


def test_two_taps_landing_together_are_one_add(app, google):  # noqa: F811
    """The other tap's identical save wins the race."""
    google.faults = [lambda google: google.store(google.uploading)]
    answer = submit(app, "/pots/add", "/pots/add", name="Boat")
    assert "Added" in visible(answer.text)
    assert [p.name for p in google.document.pots].count("Boat") == 1
