"""The rules a finances document must keep, checked wherever it is read or written.

A problem names a list and an id, never an amount, name or note (these reach
Log Analytics), and not an index, which an unrelated delete would shift.
Stored zero amounts are allowed; the routes refuse new ones.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from .model import Document

__all__ = ["check", "dump", "parse"]

_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")


def parse(raw: bytes) -> Document:
    """The plain parse appkit round-trips. Never the backup's checking wrapper."""
    return Document.from_json(raw.decode("utf-8"))


def dump(document: Document) -> str:
    return document.to_json()


def check(doc: Document) -> list[str]:
    """One line per broken rule; empty when the document is consistent."""
    problems: list[str] = []

    for name, ids in (
        ("income", (x.id for x in doc.income)),
        ("outgoings", (x.id for x in doc.outgoings)),
        ("transfers", (x.id for x in doc.transfers)),
        ("pots", (x.id for x in doc.pots)),
        ("pot_entries", (x.id for x in doc.pot_entries)),
        ("payday_runs", (x.id for x in doc.payday_runs)),
        ("renewals", (x.id for x in doc.renewals)),
        ("wealth_accounts", (x.id for x in doc.wealth_accounts)),
        ("wealth_snapshots", (x.id for x in doc.wealth_snapshots)),
    ):
        problems += _duplicates(name, ids)

    pots = {p.id for p in doc.pots}
    for entry in doc.pot_entries:
        where = f"pot_entries (id {entry.id})"
        if entry.pot_id not in pots:
            problems.append(f"{where}: points at no pot")
        if entry.kind == "spend" and entry.amount_pence > 0:
            problems.append(f"{where}: a spend stored as money in")
        if entry.kind in ("deposit", "payday") and entry.amount_pence < 0:
            problems.append(f"{where}: a {entry.kind} stored as money out")

    entries = {e.id for e in doc.pot_entries}
    months: Counter[str] = Counter()
    for run in doc.payday_runs:
        where = f"payday_runs (id {run.id})"
        if not _MONTH.fullmatch(run.month):
            problems.append(f"{where}: month is not YYYY-MM")
        else:
            months[run.month] += 1
        missing = [e for e in run.entry_ids if e not in entries]
        if missing:
            problems.append(f"{where}: names {len(missing)} entry id(s) that no longer exist")
    for month, count in sorted(months.items()):
        if count > 1:
            problems.append(f"payday_runs: {count} runs for one month ({month})")

    accounts = {a.id for a in doc.wealth_accounts}
    for snapshot in doc.wealth_snapshots:
        if snapshot.account_id not in accounts:
            problems.append(f"wealth_snapshots (id {snapshot.id}): points at no account")

    return problems


def _duplicates(name: str, ids: Iterable[str]) -> list[str]:
    counts = Counter(ids)
    return [f"{name}: id {i} is used {n} times" for i, n in sorted(counts.items()) if n > 1]
