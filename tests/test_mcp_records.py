"""Every stored record is retrievable through `/mcp`, a page at a time, and no secret is."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date, timedelta
from itertools import count
from types import NoneType
from typing import Any, Literal, get_args, get_origin

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from test_mcp import INITIALIZE, TODAY, TOKEN, TOOLS, answer, call, records, rpc

from finances import store
from finances.api.main import create_app
from finances.mcp import SENT
from finances.model import (
    Category,
    Document,
    Line,
    PaydayRun,
    Pot,
    PotEntry,
    Purpose,
    Renewal,
    Transfer,
    WealthAccount,
    WealthSnapshot,
)

# Stored fields deliberately not sent, as (class, field name).
WITHHELD: set[tuple[type, str]] = {
    # The document's format number, not the household's data.
    (Document, "schema_version"),
    # A line's purpose from before categories, kept for a rollback to read; its category
    # is sent instead, and `group` as that category and whether it was guessed.
    (Line, "category"),
    (Line, "debt"),
    (Line, "group"),
    # Sent as `funds_payday`, on money in.
    (Line, "skips_payday"),
    # How a pot's purpose is stored; sent as `purpose`.
    (Pot, "category"),
    (Pot, "debt"),
    (Pot, "bills"),
}

# Each tool that returns records as JSON, and the lists it pages.
PAGED = {
    "money_in_and_out": ("income", "outgoings"),
    "where_the_income_goes": ("parts",),
    "payday": ("transfers", "payday_runs"),
    "savings_pots": ("pots",),
    "pot_entries": ("pot_entries",),
    "savings_by_month": ("months",),
    "debts": ("debts",),
    "renewals": ("renewals",),
    "pensions": ("wealth_accounts", "wealth_snapshots"),
}
DATED = {"pot_entries": ("pot_entries", "on"), "pensions": ("wealth_snapshots", "as_of")}


@pytest.fixture(autouse=True)
def token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_TOKEN", TOKEN)
    monkeypatch.setattr("finances.mcp._today", lambda: TODAY)


@pytest.fixture
def server() -> Iterator[TestClient]:
    with TestClient(create_app(), base_url="https://testserver") as app:
        yield app


def _is_record(kind: Any) -> bool:
    return get_origin(kind) is None and isinstance(kind, type) and issubclass(kind, BaseModel)


def filled(kind: Any, numbers: Iterator[int]) -> Any:
    """A `kind` with a value of its own in every field, however deep."""
    if _is_record(kind):
        fields = kind.model_fields.items()
        return kind(**{name: filled(field.annotation, numbers) for name, field in fields})
    args = get_args(kind)
    if get_origin(kind) is Literal:
        return args[0]
    if NoneType in args:
        return filled(next(a for a in args if a is not NoneType), numbers)
    if get_origin(kind) is list:
        return [filled(args[0], numbers)]
    if kind is bool:
        return True
    n = next(numbers)
    if kind is date:
        return date(2001, 1, 1) + timedelta(days=n)
    return {str: f"value{n}", int: 1000 + n, float: 1000.5 + n}[kind]


def plain(value: Any) -> Any:
    """A stored value as JSON types, without what is withheld."""
    if isinstance(value, BaseModel):
        kind = type(value)
        return {
            name: plain(getattr(value, name))
            for name in kind.model_fields
            if (kind, name) not in WITHHELD
        }
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    return value


def covers(sent: Any, stored: Any) -> bool:
    if isinstance(stored, dict):
        return isinstance(sent, dict) and all(
            k in sent and covers(sent[k], v) for k, v in stored.items()
        )
    if isinstance(stored, list):
        return (
            isinstance(sent, list) and len(sent) == len(stored) and all(map(covers, sent, stored))
        )
    return type(sent) is type(stored) and sent == stored


def record_types(kind: Any) -> set[type[BaseModel]]:
    """Every model type stored within `kind`, `kind` included."""
    if _is_record(kind):
        found = {kind}
        for field in kind.model_fields.values():
            found |= record_types(field.annotation)
        return found
    return {t for arg in get_args(kind) for t in record_types(arg)}


def test_every_field_of_every_stored_record_can_be_fetched(server, monkeypatch):
    document = filled(Document, count())
    monkeypatch.setattr(store, "load", lambda: (document, None))

    answers = [records(server, tool) for tool in PAGED]

    for name in Document.model_fields:
        if (Document, name) in WITHHELD:
            continue
        stored = plain(getattr(document, name))
        assert any(name in a and covers(a[name], stored) for a in answers), name


def test_every_stored_field_is_sent_or_withheld_by_name():
    """A new field or record type fails here until it is listed in SENT or WITHHELD."""
    stored = record_types(Document) - {Document}
    assert stored == set(SENT)
    for kind in stored:
        withheld = {name for held, name in WITHHELD if held is kind}
        assert set(kind.model_fields) == set(SENT[kind]) | withheld, kind.__name__
        assert not set(SENT[kind]) & withheld, kind.__name__


def _months(n: int) -> list[date]:
    """`n` days a month or more apart, newest first, so no two share a month."""
    return [TODAY - timedelta(days=31 * k) for k in range(n)]


def _pot(name: str, purpose: Purpose) -> Pot:
    pot = Pot(name=name, monthly_pence=10_000)
    pot.set_purpose(purpose)
    return pot


def _out(name: str, group: Category) -> Line:
    line = Line(name=name, amount_pence=5_000)
    line.set_group(group)
    return line


def big() -> Document:
    """Five of every list a tool sends: five parts of the income and five debts among them."""
    days = _months(5)
    purposes: tuple[Purpose, ...] = ("savings", "savings", "spends", "debt", "debt")
    pots = [_pot(f"Pot {n}", purpose) for n, purpose in enumerate(purposes)]
    groups: tuple[Category, ...] = ("housing", "utilities", "debt", "debt", "debt")
    accounts = [WealthAccount(company=f"Account {n}") for n in range(5)]
    return Document(
        income=[Line(name=f"In {n}", amount_pence=100_000) for n in range(5)],
        outgoings=[_out(f"Out {n}", group) for n, group in enumerate(groups)],
        transfers=[
            Transfer(label="Pots", tracks_pots=True),
            *(Transfer(label=f"Fixed {n}", amount_pence=50_000) for n in range(3)),
            Transfer(label="Rest"),
        ],
        pots=pots,
        pot_entries=[
            PotEntry(pot_id=pot.id, on=day, amount_pence=1_000)
            for pot, day in zip(pots, days, strict=True)
        ],
        payday_runs=[PaydayRun(month=f"{day:%Y-%m}", run_on=day) for day in days],
        renewals=[
            Renewal(kind=f"Renewal {n}", expires_on=TODAY + timedelta(days=n)) for n in range(5)
        ],
        wealth_accounts=accounts,
        wealth_snapshots=[
            WealthSnapshot(account_id=account.id, as_of=day, current_pence=100_000)
            for account, day in zip(accounts, days, strict=True)
        ],
    )


def many(n: int) -> Document:
    """`n` of every list that can run long, each dated record in a month of its own."""
    days = _months(n)
    pots = [_pot(f"Pot {k}", "debt") for k in range(n)]
    account = WealthAccount(company="Account")
    return Document(
        income=[Line(name=f"In {k}", amount_pence=100_000) for k in range(n)],
        outgoings=[Line(name=f"Out {k}", amount_pence=100) for k in range(n)],
        transfers=[Transfer(label=f"Step {k}", amount_pence=100) for k in range(n)],
        pots=pots,
        pot_entries=[PotEntry(pot_id=pots[0].id, on=day, amount_pence=100) for day in days],
        payday_runs=[PaydayRun(month=f"{day:%Y-%m}", run_on=day) for day in days],
        renewals=[Renewal(kind=f"Renewal {k}", rolling=True) for k in range(n)],
        wealth_accounts=[account, *(WealthAccount(company=f"Account {k}") for k in range(n))],
        wealth_snapshots=[
            WealthSnapshot(account_id=account.id, as_of=day, current_pence=100) for day in days
        ],
    )


@pytest.fixture
def five() -> Document:
    document = big()
    store.save(document)
    return document


@pytest.mark.parametrize("tool", sorted(PAGED))
def test_a_cut_answer_says_so_and_how_to_get_the_rest(server, five, tool):
    pages = [records(server, tool, limit=2, offset=offset) for offset in (0, 2, 4)]
    for name in PAGED[tool]:
        assert [len(page[name]) for page in pages] == [2, 2, 1], name
        assert all(page["total"][name] == 5 for page in pages)
        assert len({json.dumps(r) for page in pages for r in page[name]}) == 5
        for page, offset in zip(pages[:2], (2, 4), strict=True):
            assert any(
                note.startswith(f"{name}:") and f"offset={offset}" in note for note in page["cut"]
            )
    assert "cut" not in pages[2]
    assert "cut" not in records(server, tool)


@pytest.mark.parametrize("tool", sorted(set(PAGED) - {"where_the_income_goes"}))
def test_a_long_history_is_cut_without_being_asked(server, tool):
    """The split of the income has a part per category at most, so it never runs long."""
    store.save(many(150))
    page = records(server, tool)
    for name in PAGED[tool]:
        assert len(page[name]) <= 100 < page["total"][name], name
        assert any(note.startswith(f"{name}:") for note in page["cut"])


@pytest.mark.parametrize("tool", sorted(PAGED))
@pytest.mark.parametrize("arguments", [{"limit": 0}, {"limit": 10**9}, {"offset": -1}])
def test_a_silly_page_is_a_clear_error(server, tool, arguments):
    failed, text = call(server, tool, **arguments)
    assert failed
    assert next(iter(arguments)) in text


@pytest.mark.parametrize("offset", [5, 6, 10**30])
@pytest.mark.parametrize("tool", sorted(PAGED))
def test_a_page_past_the_end_is_empty_and_still_counts(server, five, tool, offset):
    page = records(server, tool, offset=offset)
    assert "cut" not in page
    for name in PAGED[tool]:
        assert page[name] == []
        assert page["total"][name] == 5


@pytest.mark.parametrize("tool", sorted(DATED))
def test_a_date_window_holds_only_its_days(server, five, tool):
    name, field = DATED[tool]
    days = [(TODAY - timedelta(days=31 * n)).isoformat() for n in (1, 2, 3)]
    page = records(server, tool, since=days[-1], until=days[0])
    assert [r[field] for r in page[name]] == days
    assert page["total"][name] == 3


@pytest.mark.parametrize("tool", sorted(DATED))
def test_a_one_day_window_holds_that_day(server, five, tool):
    name, field = DATED[tool]
    day = (TODAY - timedelta(days=62)).isoformat()
    assert [r[field] for r in records(server, tool, since=day, until=day)[name]] == [day]


@pytest.mark.parametrize("tool", sorted(DATED))
@pytest.mark.parametrize("name", ["since", "until"])
def test_a_date_that_is_not_one_is_a_clear_error(server, tool, name):
    failed, text = call(server, tool, **{name: "last tuesday"})
    assert failed
    assert name in text


def test_a_cut_note_says_to_keep_the_filters(server, five):
    page = records(server, "pot_entries", since=(TODAY - timedelta(days=200)).isoformat(), limit=1)
    assert all("with the same arguments and offset=1" in note for note in page["cut"])


def test_no_secret_is_ever_sent(server, stored, monkeypatch, passcode):
    secrets = {
        "RESEND_API_KEY": "zz-resend-key",
        "R2_ACCESS_KEY_ID": "zz-r2-id",
        "R2_SECRET_ACCESS_KEY": "zz-r2-secret",
        "BACKUP_AGE_DRILL_KEY": "zz-drill-key",
        "COOKIE_SECRET": "zz-cookie-secret",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    said = [answer(server, tool) for tool in sorted(TOOLS)]
    said += [rpc(server, "initialize", INITIALIZE).text, rpc(server, "tools/list").text]
    for text in said:
        for secret in (*secrets.values(), TOKEN, passcode):
            assert secret not in text
