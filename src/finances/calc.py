"""Everything derived. Nothing here is stored, so nothing here can disagree.

The spreadsheet kept answers in cells, and they drifted apart. Every function
takes the document and returns a value; none mutate.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from .model import (
    CATEGORIES,
    CATEGORY_LABELS,
    Category,
    Document,
    Line,
    PaydayRun,
    Pot,
    PotEntry,
    Renewal,
    WealthAccount,
    WealthSnapshot,
    suggest_category,
)
from .money import format_money
from .settings import settings


def current_month(today: date) -> str:
    """`"2026-09"` — the key a PaydayRun is recorded under."""
    return f"{today.year:04d}-{today.month:02d}"


# --- pots ---------------------------------------------------------------------


def counts(entry: PotEntry, today: date) -> bool:
    """Whether an entry is in the balances: from its own day on. Until then it is only
    shown beside them, as still to come."""
    return entry.on <= today


def pot_balance(doc: Document, pot_id: str, today: date) -> int:
    """What a pot is worth: the sum of its signed ledger up to `today`."""
    return sum(e.amount_pence for e in doc.pot_entries if e.pot_id == pot_id and counts(e, today))


@dataclass(frozen=True)
class Movable:
    """What can leave a pot on a day without shorting an entry from then on."""

    held: int  # at the end of that day
    free: int  # the lowest balance from then on, never below 0
    days: list[tuple[int, PotEntry]]  # each later day money leaves: its balance, largest entry out

    def shorted(self, pence: int) -> PotEntry | None:
        """The first entry out there wouldn't be enough left for if `pence` went."""
        return next((entry for balance, entry in self.days if balance < pence), None)


def movable(doc: Document, pot_id: str, on: date) -> Movable:
    held = balance = lowest = pot_balance(doc, pot_id, on)
    later: dict[date, list[PotEntry]] = {}
    for entry in doc.pot_entries:
        if entry.pot_id == pot_id and entry.on > on:
            later.setdefault(entry.on, []).append(entry)
    days = []
    for day in sorted(later):
        balance += sum(e.amount_pence for e in later[day])
        lowest = min(lowest, balance)
        largest = min(later[day], key=lambda e: e.amount_pence)
        if largest.amount_pence < 0:
            days.append((balance, largest))
    return Movable(held, max(0, lowest), days)


@dataclass(frozen=True)
class Coming:
    """What entries dated ahead add up to, each way: one netted figure would hide both."""

    paid_in: int = 0
    paid_out: int = 0  # zero or negative

    def __bool__(self) -> bool:
        return bool(self.paid_in or self.paid_out)


def _coming(entries: list[PotEntry]) -> Coming:
    amounts = [e.amount_pence for e in entries]
    return Coming(sum(a for a in amounts if a > 0), sum(a for a in amounts if a < 0))


def _ahead(doc: Document, today: date) -> list[PotEntry]:
    known = {p.id for p in doc.pots}
    return [e for e in doc.pot_entries if e.pot_id in known and not counts(e, today)]


def still_to_come(doc: Document, today: date) -> dict[str, Coming]:
    """What is dated ahead in each pot that has any."""
    by_pot: dict[str, list[PotEntry]] = {}
    for entry in _ahead(doc, today):
        by_pot.setdefault(entry.pot_id, []).append(entry)
    return {pot_id: _coming(entries) for pot_id, entries in by_pot.items()}


def all_still_to_come(doc: Document, today: date) -> Coming:
    """What is dated ahead for the savings as a whole, which a transfer doesn't change."""
    transferred = transfer_partners(doc)
    return _coming([e for e in _ahead(doc, today) if e.id not in transferred])


def coming_text(coming: Coming) -> str:
    """`"£500 still to come, £3,000 still to go out"`, without a side that has nothing."""
    sides = ((coming.paid_in, "come"), (-coming.paid_out, "go out"))
    return ", ".join(f"{format_money(pence)} still to {way}" for pence, way in sides if pence)


def pot_balances(doc: Document, today: date) -> dict[str, int]:
    """Every pot's balance, keyed by id."""
    balances = {p.id: 0 for p in doc.pots}
    for entry in doc.pot_entries:
        if entry.pot_id in balances and counts(entry, today):
            balances[entry.pot_id] += entry.amount_pence
    return balances


def transfer_partners(doc: Document) -> dict[str, PotEntry]:
    """The other side of each transfer's two entries, by entry id."""
    sides: dict[str, list[PotEntry]] = {}
    for entry in doc.pot_entries:
        if entry.transfer_id:
            sides.setdefault(entry.transfer_id, []).append(entry)
    partners: dict[str, PotEntry] = {}
    for pair in sides.values():
        if len(pair) == 2:
            first, second = pair
            partners[first.id], partners[second.id] = second, first
    return partners


def held_pots(doc: Document, today: date) -> list[Pot]:
    """The pots that hold the savings: every live one, and any archived with money in it
    or on its way."""
    held, coming = pot_balances(doc, today), still_to_come(doc, today)
    return [p for p in doc.pots if not p.archived or held[p.id] or p.id in coming]


def pots_total(doc: Document, today: date) -> int:
    """The combined balance of every pot, archived ones too."""
    return sum(pot_balances(doc, today).values())


def run_amounts(doc: Document, run: PaydayRun) -> dict[str, int]:
    """What a payday run put in each pot, by pot id."""
    amounts: dict[str, int] = {}
    for entry in doc.pot_entries:
        if entry.id in run.entry_ids:
            amounts[entry.pot_id] = amounts.get(entry.pot_id, 0) + entry.amount_pence
    return amounts


def payday_pots(doc: Document) -> list[Pot]:
    """The pots a payday run tops up, in display order; not the general savings pot, nor
    one whose debt is paid off."""
    live = [p for p in doc.pots if not p.archived]
    links = _links(doc, [p for p in live if pot_part(p) == "debt"])
    cleared = {pot.id: bool(line.paid_off) for line, pot in links}
    return [
        p
        for p in live
        if p.counts_toward_payday
        and not cleared.get(p.id, bool(p.paid_off) and pot_part(p) == "debt")
    ]


def top_up_restarted(doc: Document, line: Line) -> Pot | None:
    """The pot payday would top up again if a paid-off line were deleted."""
    if not line.paid_off or not line.pot_id:
        return None
    without = doc.model_copy(update={"outgoings": [x for x in doc.outgoings if x.id != line.id]})
    stopped = {p.id for p in payday_pots(without)} - {p.id for p in payday_pots(doc)}
    return next((p for p in doc.pots if p.id in stopped and p.monthly_pence), None)


def pots_monthly_total(doc: Document) -> int:
    """What one payday run costs. The figure the spreadsheet had as 925."""
    return sum(p.monthly_pence for p in payday_pots(doc))


@dataclass(frozen=True)
class LedgerMonth:
    """One calendar month of a ledger, with its totals.

    Imports, corrections and transfers are kept apart from `paid_in`/`paid_out`:
    none is money saved or spent that month.
    """

    month: date  # the 1st of the month
    entries: list[PotEntry]  # newest first
    paid_in: int
    paid_out: int  # zero or negative
    imported: int
    adjusted: int
    transferred: int
    closing: int
    # Entries dated ahead, kept apart even from the rest of their own month.
    to_come: bool = False

    @property
    def net(self) -> int:
        """What moved that month: `paid_in + paid_out`."""
        return self.paid_in + self.paid_out


def ledger_months(entries: list[PotEntry], today: date) -> list[LedgerMonth]:
    """`entries` grouped by calendar month, newest month first, those to come apart."""
    by_month: dict[tuple[date, bool], list[PotEntry]] = {}
    for entry in sorted(entries, key=lambda e: (e.on, e.id)):
        key = (entry.on.replace(day=1), not counts(entry, today))
        by_month.setdefault(key, []).append(entry)

    months: list[LedgerMonth] = []
    balance = 0
    for (month, to_come), items in sorted(by_month.items(), key=lambda pair: pair[0]):
        moved = [e.amount_pence for e in items if e.kind not in ("opening", "adjustment")]
        balance += sum(e.amount_pence for e in items)
        months.append(
            LedgerMonth(
                month=month,
                entries=items[::-1],
                paid_in=sum(a for a in moved if a > 0),
                paid_out=sum(a for a in moved if a < 0),
                imported=sum(e.amount_pence for e in items if e.kind == "opening"),
                adjusted=sum(
                    e.amount_pence for e in items if e.kind == "adjustment" and not e.transfer_id
                ),
                transferred=sum(e.amount_pence for e in items if e.transfer_id),
                closing=balance,
                to_come=to_come,
            )
        )
    return months[::-1]


def pots_ledger_months(doc: Document, today: date) -> list[LedgerMonth]:
    """Every pot's ledger, archived pots included, merged and grouped by month."""
    known = {p.id for p in doc.pots}
    return ledger_months([e for e in doc.pot_entries if e.pot_id in known], today)


def household_payday(today: date) -> date:
    """The date both incomes have landed for `today`'s month: the 28th."""
    return date(today.year, today.month, 28)


def payday_waiting(doc: Document, today: date) -> date | None:
    """The 1st of the month whose payday is due and not recorded, if there is one.

    Last month's until this month's payday lands, so a missed one is asked for
    for a month and then dropped.
    """
    # With every pot archived or excluded there is nothing to run.
    if not payday_pots(doc):
        return None
    month = today.replace(day=1)
    if today < household_payday(today):
        month = month_starts(today, 2)[0]
        # Nothing was missed by someone who hadn't recorded a payday in the year before.
        used = {current_month(m) for m in month_starts(today, 14)[:-2]}
        if not any(r.month in used for r in doc.payday_runs):
            return None
    return month if doc.payday_run_for(current_month(month)) is None else None


# --- the monthly picture ------------------------------------------------------


@dataclass(frozen=True)
class Movement:
    """One line of the recent-activity list: a single entry, or a whole payday collapsed."""

    on: date
    label: str
    amount_pence: int
    href: str


def recent_movements(doc: Document, today: date, days: int = 7) -> list[Movement]:
    """Money moved over the last `days` days by its own date, newest first.

    Pot entries, payday runs and pension valuation changes; imports aren't movement.
    """
    since = today - timedelta(days=days - 1)
    names = {p.id: p.name for p in doc.pots}
    moves: list[Movement] = []
    paydays: dict[date, list[PotEntry]] = {}
    partners = transfer_partners(doc)

    for entry in doc.pot_entries:
        if entry.kind == "opening" or not since <= entry.on <= today:
            continue
        if entry.kind == "payday":
            paydays.setdefault(entry.on, []).append(entry)
            continue
        pot = names.get(entry.pot_id, "Deleted pot")
        amount = entry.amount_pence
        if other := partners.get(entry.id):
            if amount > 0:  # one line per transfer, from the side it left
                continue
            pot = f"Transfer \u00b7 {pot} to {names.get(other.pot_id, 'Deleted pot')}"
            amount = -amount
        label = f"{pot} \u00b7 {entry.note}" if entry.note else pot
        moves.append(Movement(entry.on, label, amount, f"/pots/{entry.pot_id}"))

    for on, entries in paydays.items():
        count = len(entries)
        label = f"Payday \u00b7 {count} pot{'' if count == 1 else 's'}"
        moves.append(Movement(on, label, sum(e.amount_pence for e in entries), "/payday"))

    # A run where every pot sat out leaves no entries but still happened.
    for run in doc.payday_runs:
        if not run.entry_ids and since <= run.run_on <= today:
            moves.append(Movement(run.run_on, "Payday \u00b7 nothing moved", 0, "/payday"))

    for account in doc.wealth_accounts:
        history = doc.snapshots_for(account.id)  # newest first
        href = f"/wealth/{account.id}"
        for i, snap in enumerate(history):
            if snap.current_pence is None or not since <= snap.as_of <= today:
                continue
            earlier_pence = next(
                (s.current_pence for s in history[i + 1 :] if s.current_pence is not None), None
            )
            if earlier_pence is None:
                label = f"{account.company} \u00b7 first valuation"
                moves.append(Movement(snap.as_of, label, snap.current_pence, href))
            else:
                label = f"{account.company} \u00b7 valuation"
                change = snap.current_pence - earlier_pence
                moves.append(Movement(snap.as_of, label, change, href))

    return sorted(moves, key=lambda m: m.on, reverse=True)


# A part of "where the income goes": a money-out category, or `spends`.
Part = Category | Literal["spends"]
PLAN_PARTS: tuple[Part, ...] = (*CATEGORIES, "spends")
PART_LABELS: dict[Part, str] = {c: CATEGORY_LABELS[c] for c in CATEGORIES}
PART_LABELS["spends"] = "Spends & left over"


@dataclass(frozen=True)
class Summary:
    """The `Outgoings` sheet, recomputed."""

    income: int
    outgoings: int
    savings_and_spends: int
    spare: int
    # The same income by where it goes; the parts always sum to `income`, and
    # `spends` takes what's left (negative when the plan overspends).
    parts: dict[Part, int]


def pot_part(pot: Pot) -> Part:
    """Where a pot's top-up goes in "where the income goes"; a bills pot goes by its name."""
    if pot.purpose == "bills":
        return suggest_category(pot.name) or "other"
    return pot.purpose


def transfer_amount(doc: Document, transfer_id: str, top_ups: int | None = None) -> int | None:
    """What one payday transfer moves, or None for the remainder step.

    `top_ups` is what goes in the pots in a month that isn't the usual one.
    """
    transfer = next((t for t in doc.transfers if t.id == transfer_id), None)
    if transfer is None:
        return None
    if transfer.tracks_pots:
        return pots_monthly_total(doc) if top_ups is None else top_ups
    return transfer.amount_pence


def transfers_total(doc: Document, top_ups: int | None = None) -> int:
    """What the payday transfers with an amount move; remainder steps aren't counted."""
    amounts = (transfer_amount(doc, t.id, top_ups) for t in doc.transfers)
    return sum(a for a in amounts if a is not None)


def payday_income(doc: Document) -> int:
    """The money in that funds the payday transfers: active lines switched on for payday."""
    return sum(line.amount_pence for line in doc.income if line.active and line.funds_payday)


def payday_remainder(doc: Document, top_ups: int | None = None) -> int:
    """What the last remainder step moves: payday income less every transfer with an amount.

    Not `summary().spare`: a source switched off for payday doesn't land where
    the transfers start.
    """
    return payday_income(doc) - transfers_total(doc, top_ups)


def summary(doc: Document) -> Summary:
    """Money in, money out, what is committed, and what is left, from every active income line."""
    income = sum(line.amount_pence for line in doc.income if line.active)
    active_out = [line for line in doc.outgoings if line.counted]
    outgoings = sum(line.amount_pence for line in active_out)
    parts: dict[Part, int] = dict.fromkeys(PLAN_PARTS, 0)
    for line in active_out:
        parts[line.spent_on] += line.amount_pence

    # The pots count once per transfer that tracks them.
    tracking = sum(1 for t in doc.transfers if t.tracks_pots)
    pots = 0
    for pot in payday_pots(doc):
        parts[pot_part(pot)] += pot.monthly_pence * tracking
        pots += pot.monthly_pence * tracking

    committed = transfers_total(doc)
    spare = income - outgoings - committed
    parts["spends"] += committed - pots + spare

    return Summary(
        income=income,
        outgoings=outgoings,
        savings_and_spends=committed,
        spare=spare,
        parts=parts,
    )


@dataclass(frozen=True)
class PlanItem:
    """One line, pot or transfer in a part of the monthly plan."""

    label: str
    amount_pence: int
    href: str  # where it is edited


# The item standing for what is left over, in the spends breakdown, and for
# what the plan spends beyond income when nothing is.
LEFT_OVER = "Left over"
OVERSPENT = "Planned beyond income"


def plan_breakdown(doc: Document, part: str) -> list[PlanItem]:
    """What makes up one part of `summary`'s `parts`, largest first; always sums to it."""
    if part not in PLAN_PARTS:
        raise ValueError(f"no such part of the plan: {part}")
    tracking = sum(1 for t in doc.transfers if t.tracks_pots)
    items = [
        PlanItem(x.name, x.amount_pence, f"/monthly/{x.id}")
        for x in doc.outgoings
        if x.counted and x.spent_on == part
    ]
    items += [
        PlanItem(p.name, p.monthly_pence * tracking, f"/pots/{p.id}")
        for p in payday_pots(doc)
        if pot_part(p) == part
    ]
    if part == "spends":
        items += [
            PlanItem(t.label, t.amount_pence, "/payday")
            for t in doc.transfers
            if not t.tracks_pots and t.amount_pence is not None
        ]
        spare = summary(doc).spare
        items.append(PlanItem(LEFT_OVER if spare >= 0 else OVERSPENT, spare, "/monthly"))
    return sorted((i for i in items if i.amount_pence), key=lambda i: (-i.amount_pence, i.label))


@dataclass(frozen=True)
class IncomeShare:
    """One part of "where the income goes": the Insights bar and the digest."""

    label: str
    amount_pence: int
    percent: int  # of income, whole percent
    # Its breakdown page under /insights/; None for the folded "everything else".
    part: Part | None


def _percent(amount: int, income: int) -> int:
    return (amount * 100 + income // 2) // income


def income_split(totals: Summary) -> list[IncomeShare]:
    """Every part with something in it as a share of income, largest first.

    Empty with no income or when the plan overspends: a whole can't hold more
    than itself.
    """
    if totals.income <= 0 or totals.spare < 0:
        return []
    shares = [
        IncomeShare(PART_LABELS[part], amount, _percent(amount, totals.income), part)
        for part, amount in totals.parts.items()
        if amount > 0
    ]
    return sorted(
        shares,
        key=lambda s: (s.part == "other", -s.amount_pence, PLAN_PARTS.index(s.part or "other")),
    )


# The parts the bar colours, in order: more than four hues can't stay apart
# for colour-blind readers, so the rest fold into the grey.
BAR_PARTS: tuple[Part, ...] = ("debt", "spends", "savings", "housing")
EVERYTHING_ELSE = "Everything else"


def income_bar(split: list[IncomeShare], income: int) -> list[IncomeShare]:
    """`income_split` as the bar draws it: `BAR_PARTS` in order, then the rest folded."""
    shares = sorted(
        (s for s in split if s.part in BAR_PARTS),
        key=lambda s: BAR_PARTS.index(s.part or "other"),
    )
    rest = [s for s in split if s.part not in BAR_PARTS]
    if rest:
        amount = sum(s.amount_pence for s in rest)
        shares.append(IncomeShare(EVERYTHING_ELSE, amount, _percent(amount, income), None))
    return shares


def largest_in(doc: Document, part: str) -> PlanItem | None:
    """The biggest thing in one part of the plan, for the digest; never "left over"."""
    for item in plan_breakdown(doc, part):
        if item.label not in (LEFT_OVER, OVERSPENT):
            return item
    return None


@dataclass(frozen=True)
class CategoryGroup:
    """One heading of money out: In / Out's groups and the digest's breakdown."""

    category: Category
    label: str
    amount_pence: int
    # Every line, inactive ones too, largest first.
    lines: list[Line]


def outgoings_by_category(doc: Document, *, counted_only: bool = False) -> list[CategoryGroup]:
    """Money out grouped by category, biggest first, "Other" then all-inactive ones last.
    Sums to `summary(doc).outgoings`."""
    groups: dict[Category, list[Line]] = {c: [] for c in CATEGORIES}
    for line in doc.outgoings:
        if line.counted or not counted_only:
            groups[line.spent_on].append(line)
    result = [
        CategoryGroup(
            category,
            CATEGORY_LABELS[category],
            sum(x.amount_pence for x in lines if x.counted),
            sorted(lines, key=lambda x: (not x.counted, -x.amount_pence, x.name)),
        )
        for category, lines in groups.items()
        if lines
    ]
    return sorted(
        result,
        key=lambda g: (
            not any(x.counted for x in g.lines),
            g.category == "other",
            -g.amount_pence,
            CATEGORIES.index(g.category),
        ),
    )


# --- debt ---------------------------------------------------------------------


def debt_pots(doc: Document, today: date) -> list[Pot]:
    """The held pots that count as debt."""
    return [p for p in held_pots(doc, today) if pot_part(p) == "debt"]


def holds_pot(line: Line) -> bool:
    """Whether a line's pot link counts, and so keeps the pot from other lines."""
    return line.active and line.spent_on == "debt"


def _links(doc: Document, pots: list[Pot]) -> list[tuple[Line, Pot]]:
    """Each debt line with the pot of `pots` it is linked to; a pot goes to its first line.

    One no line holds stays with a paid-off line that did, or its top-up would start again.
    """
    free = {p.id: p for p in pots}
    lines = [x for x in doc.outgoings if holds_pot(x)]
    lines += [x for x in doc.outgoings if x.paid_off and not holds_pot(x)]
    return [(line, free.pop(line.pot_id)) for line in lines if line.pot_id in free]


def linked_pots(doc: Document, today: date) -> dict[str, Pot]:
    """The pot saving to clear each linked debt line, by line id.

    A link from an inactive or non-debt line that isn't paid off, or to a pot not
    listed as debt, is ignored.
    """
    return {line.id: pot for line, pot in _links(doc, debt_pots(doc, today))}


def payments_between(day: int, after: date, until: date) -> int:
    """Monthly payments after `after` up to and including `until`, made on `day`
    of the month (or a shorter month's last)."""

    def made(on: date) -> int:
        due = min(day, monthrange(on.year, on.month)[1])
        return on.year * 12 + on.month - (on.day < due)

    return max(0, made(until) - made(after))


def payments_after(ends_on: date, today: date) -> int:
    """Monthly payments still to come, the last one on `ends_on`."""
    return payments_between(ends_on.day, today, ends_on)


def typed_left(line: Line, until: date) -> int | None:
    """The typed "left now" less the payments since, up to `until`; None when not typed."""
    if line.left_pence is None or line.left_on is None:
        return None
    day = (line.ends_on or line.left_on).day
    payments = payments_between(day, line.left_on, until)
    return max(0, line.left_pence - payments * max(0, line.amount_pence))


def _last_payment(day: int, on: date) -> date:
    """The latest payment date up to `on`."""
    month = on
    if on.day < min(day, monthrange(on.year, on.month)[1]):
        month = on.replace(day=1) - timedelta(days=1)
    return month.replace(day=min(day, monthrange(month.year, month.month)[1]))


def standing_left(doc: Document, line: Line, today: date) -> tuple[int, date] | None:
    """The typed figure as it stands today, and the date it can count on from
    without changing any payment already made. None when not typed."""
    if line.left_pence is None or line.left_on is None:
        return None
    # Months it isn't being paid are never deducted.
    if not holds_pot(line) or line.paid_off:
        return line.left_pence, today
    until = today
    if line.ends_on and line.ends_on < today and line.id in linked_pots(doc, today):
        until = line.ends_on  # its payments stopped there
    day = (line.ends_on or line.left_on).day
    since = today if until < today else max(line.left_on, _last_payment(day, today))
    return typed_left(line, until) or 0, since


@dataclass(frozen=True)
class Debt:
    """One debt: a payment line, a debt pot, or a line with the pot that clears it."""

    line: Line | None
    pot: Pot | None
    owed: int | None
    ends_on: date | None
    # Each None when it can't be worked out.
    left: int | None = None
    paid: int | None = None
    # A linked line with a typed figure: still owed today, while `owed` is what
    # will be on the end date and `left` what the pot has still to find.
    left_now: int | None = None

    @property
    def headline_left(self) -> int | None:
        """What Debt's "Left to pay" counts for it."""
        if self.left_now is None:
            return self.left
        return max(0, self.left_now - (self.paid or 0))

    @property
    def paid_off(self) -> bool:
        terms = self.line or self.pot
        return terms is not None and bool(terms.paid_off)

    @property
    def counted(self) -> bool:
        """Whether Debt's totals count it: not a switched-off line, nor one paid off with
        no total, which needs none to have nothing left."""
        return (not self.line or self.line.active) and not (self.paid_off and self.owed is None)


@dataclass(frozen=True)
class DebtTotals:
    """Debt's "Left to pay" and "Paid or saved", each None when no debt's is known."""

    left: int | None
    paid: int | None
    left_known: int
    paid_known: int
    counted: int


def debt_totals(debts: list[Debt]) -> DebtTotals:
    counted = [d for d in debts if d.counted]
    lefts = [d.headline_left for d in counted if d.headline_left is not None]
    paids = [d.paid for d in counted if d.paid is not None]
    return DebtTotals(
        left=sum(lefts) if lefts else None,
        paid=sum(paids) if paids else None,
        left_known=len(lefts),
        paid_known=len(paids),
        counted=len(counted),
    )


def _saved_for(line: Line | None, pot: Pot, saved: int, today: date) -> Debt:
    """A debt cleared from a pot: the line's total and end date when linked, else the pot's."""
    terms = line or pot
    owed, ends_on = terms.owed_pence, terms.ends_on
    if terms.paid_off:
        return Debt(line, pot, owed, ends_on, left=0, paid=owed)
    saved = max(0, saved)
    # Payments stop at the end date, when the rest falls to the pot.
    if line and (now := typed_left(line, min(today, ends_on or today))) is not None:
        target = typed_left(line, ends_on) if ends_on else None
        left = None if target is None else max(0, target - saved)
        return Debt(line, pot, target, ends_on, left=left, paid=saved, left_now=now)
    if owed is None:
        return Debt(line, pot, owed, ends_on)
    return Debt(line, pot, owed, ends_on, left=max(0, owed - saved), paid=saved)


def _paid_monthly(line: Line, today: date) -> Debt:
    owed, ends_on = line.owed_pence, line.ends_on
    unknown = Debt(line, None, owed, ends_on)
    if line.active and line.paid_off:
        return Debt(line, None, owed, ends_on, left=0, paid=owed)
    if line.active and (typed := typed_left(line, today)) is not None:
        paid = None if owed is None else max(0, owed - typed)
        return Debt(line, None, owed, ends_on, left=typed, paid=paid)
    if not line.active or owed is None or ends_on is None:
        return unknown
    payments = payments_after(ends_on, today)
    if payments and line.amount_pence <= 0:
        return unknown
    left = min(owed, payments * line.amount_pence)
    return Debt(line, None, owed, ends_on, left=left, paid=owed - left)


def line_debt(doc: Document, line: Line, today: date) -> Debt:
    """One debt line, with the pot clearing it if one is linked."""
    pot = linked_pots(doc, today).get(line.id)
    if pot:
        return _saved_for(line, pot, pot_balance(doc, pot.id, today), today)
    return _paid_monthly(line, today)


def debts(doc: Document, today: date) -> list[Debt]:
    """Every debt once: lines (inactive too) in In / Out's order, any paid off from another
    category whose pot is still linked, then unlinked pots."""
    balances = pot_balances(doc, today)
    links = linked_pots(doc, today)
    lines = next((g.lines for g in outgoings_by_category(doc) if g.category == "debt"), [])
    lines = lines + [x for x in doc.outgoings if x.id in links and x.spent_on != "debt"]
    found = []
    for line in lines:
        pot = links.get(line.id)
        found.append(
            _saved_for(line, pot, balances[pot.id], today) if pot else _paid_monthly(line, today)
        )
    linked = {p.id for p in links.values()}
    found += [
        _saved_for(None, p, balances[p.id], today)
        for p in debt_pots(doc, today)
        if p.id not in linked
    ]
    return found


# --- renewals -----------------------------------------------------------------


def days_until(renewal: Renewal, today: date) -> int | None:
    """Days until a renewal expires. None for a rolling contract, which never does."""
    if renewal.rolling or renewal.expires_on is None:
        return None
    return (renewal.expires_on - today).days


def notice_days(renewal: Renewal) -> int:
    """How far ahead this renewal wants warning."""
    if renewal.notice_days is not None:
        return renewal.notice_days
    return settings().default_notice_days


def is_due(renewal: Renewal, today: date) -> bool:
    """Whether a live renewal is inside its notice window — including overdue."""
    days = days_until(renewal, today)
    return not renewal.archived and days is not None and days <= notice_days(renewal)


def renewals_in_order(doc: Document) -> list[Renewal]:
    """Every renewal, soonest first with rolling ones after, then archived ones the same way."""
    return sorted(
        doc.renewals,
        key=lambda r: (
            bool(r.archived),
            r.rolling or r.expires_on is None,
            r.expires_on or date.max,
            r.kind,
        ),
    )


def live_renewals(doc: Document) -> list[Renewal]:
    """The renewals still tracked, soonest first, with rolling ones last."""
    return [r for r in renewals_in_order(doc) if not r.archived]


def archived_renewals(doc: Document) -> list[Renewal]:
    return [r for r in renewals_in_order(doc) if r.archived]


def next_renewal(doc: Document, today: date) -> tuple[Renewal, int] | None:
    """The soonest renewal still ahead (today counts), with its days to go."""
    for renewal in live_renewals(doc):
        days = days_until(renewal, today)
        if days is not None and days >= 0:
            return renewal, days
    return None


def renewal_line(doc: Document, renewal: Renewal) -> Line | None:
    """The money-out line a renewal is linked to, if it is still there."""
    return next((x for x in doc.outgoings if x.id == renewal.line_id), None)


def due_renewals(doc: Document, today: date) -> list[Renewal]:
    return [r for r in live_renewals(doc) if is_due(r, today)]


# --- wealth -------------------------------------------------------------------


def accounts_in_order(doc: Document) -> list[WealthAccount]:
    """Every account, those still contributed to first and archived ones last."""
    return sorted(doc.wealth_accounts, key=lambda a: (bool(a.archived), not a.still_contributing))


def live_accounts(doc: Document) -> list[WealthAccount]:
    """The accounts the totals, counts and nudges cover."""
    return [a for a in accounts_in_order(doc) if not a.archived]


def archived_accounts(doc: Document) -> list[WealthAccount]:
    return [a for a in accounts_in_order(doc) if a.archived]


def last_valued(history: list[WealthSnapshot]) -> WealthSnapshot | None:
    """The newest valuation with a current figure (`history` is newest first)."""
    return next((s for s in history if s.current_pence is not None), None)


def last_projected(history: list[WealthSnapshot]) -> WealthSnapshot | None:
    """`last_valued`, for the yearly projection."""
    return next((s for s in history if s.yearly_projection_pence is not None), None)


def wealth_total(doc: Document) -> int:
    """The household's current valuation: the last known one of each account, if any."""
    total = 0
    for account in live_accounts(doc):
        snapshot = last_valued(doc.snapshots_for(account.id))
        if snapshot and snapshot.current_pence is not None:
            total += snapshot.current_pence
    return total


def projection_total(doc: Document) -> int:
    """Combined yearly projection from defined-benefit schemes; never a pot's estimated value."""
    total = 0
    for account in live_accounts(doc):
        snapshot = last_projected(doc.snapshots_for(account.id))
        if snapshot and snapshot.yearly_projection_pence is not None:
            total += snapshot.yearly_projection_pence
    return total


@dataclass(frozen=True)
class ValuationChange:
    """How much an account has moved between its earliest and latest valuation."""

    amount_pence: int
    fraction: float
    since: date


def valued_readings(snapshots: list[WealthSnapshot]) -> list[tuple[date, int]]:
    """(as_of, current_pence) for the snapshots with a current figure, oldest first.

    Reversed before the stable sort, so two on one day keep their recorded order.
    """
    return sorted(
        ((s.as_of, s.current_pence) for s in snapshots[::-1] if s.current_pence is not None),
        key=lambda pair: pair[0],
    )


def valuation_change(snapshots: list[WealthSnapshot]) -> ValuationChange | None:
    """The change over the full tracked history; None without two readings or a positive start."""
    valued = valued_readings(snapshots)
    if len(valued) < 2:
        return None
    (since, first_pence), (_, last_pence) = valued[0], valued[-1]
    if first_pence <= 0:
        return None
    delta = last_pence - first_pence
    return ValuationChange(amount_pence=delta, fraction=delta / first_pence, since=since)


def _valued_before(history: list[WealthSnapshot], on: date) -> list[tuple[date, int]]:
    """The valuations a later one's growth can be worked out from."""
    return [
        (s.as_of, s.current_pence)
        for s in history
        if s.current_pence is not None and s.current_pence > 0 and s.as_of < on
    ]


def annualised_growth(
    history: list[WealthSnapshot], current_pence: int, as_of: date
) -> float | None:
    """The annualised growth a new valuation implies, as a ratio (0.29 is 29%).

    Against the reading closest to a year before `as_of`, so a noisy quarter
    isn't raised to the fourth power. None with nothing earlier to compare, a
    negative valuation, or a jump that overflows a float when annualised.
    """
    if current_pence < 0:
        return None
    valued = _valued_before(history, as_of)
    if not valued:
        return None
    target = as_of - timedelta(days=365)
    previous_on, previous_pence = min(valued, key=lambda pair: abs((pair[0] - target).days))
    days = (as_of - previous_on).days
    years = days / 365.25
    try:
        return (current_pence / previous_pence) ** (1 / years) - 1
    except OverflowError:
        return None


def year_growth(history: list[WealthSnapshot], snapshot: WealthSnapshot) -> float | None:
    """A valuation's growth, worked out from the ones before it.

    With nothing before it, the figure stored with it: the spreadsheet's, typed by hand.
    """
    if snapshot.current_pence is None or is_first(history, snapshot):
        return snapshot.year_growth
    return annualised_growth(history, snapshot.current_pence, snapshot.as_of)


def is_first(history: list[WealthSnapshot], snapshot: WealthSnapshot) -> bool:
    """Whether a valuation has none before it to work its growth out from."""
    return not _valued_before(history, snapshot.as_of)


def projected_retirement_value(
    account: WealthAccount, history: list[WealthSnapshot], today: date
) -> int | None:
    """A rough pot value at retirement for a defined-contribution pension.

    A lump sum, so never added to `yearly_projection_pence`. Compounds the
    latest valuation at the household's assumed rate, else the last observed
    one, clamped to `retirement_growth_cap`: a noisy rate over decades is wrong,
    not rough. None without a target year, a figure or a rate.
    """
    if account.target_retirement_year is None:
        return None
    latest = last_valued(history)
    if latest is None or latest.current_pence is None:
        return None
    rate = (
        account.assumed_growth_rate
        if account.assumed_growth_rate is not None
        else year_growth(history, latest)
    )
    if rate is None:
        return None
    years = account.target_retirement_year - today.year
    if years <= 0:
        return None
    cap = settings().retirement_growth_cap
    rate = max(-cap, min(cap, rate))
    return round(latest.current_pence * (1 + rate) ** years)


def retirement_estimate_total(doc: Document, today: date) -> int:
    """Combined `projected_retirement_value`, kept apart from `projection_total`."""
    total = 0
    for account in live_accounts(doc):
        estimate = projected_retirement_value(account, doc.snapshots_for(account.id), today)
        if estimate is not None:
            total += estimate
    return total


def oldest_wealth_snapshot(doc: Document) -> tuple[WealthAccount, WealthSnapshot] | None:
    """The account whose newest figure is the most out of date; never-valued ones aren't."""
    dated = []
    for account in live_accounts(doc):
        snapshot = doc.latest_snapshot(account.id)
        if snapshot is not None:
            dated.append((account, snapshot))
    if not dated:
        return None
    return min(dated, key=lambda pair: pair[1].as_of)


def is_stale(account: WealthAccount, latest: WealthSnapshot | None, today: date) -> bool:
    """Whether a live account's newest valuation is older than `wealth_stale_days`."""
    if account.archived or latest is None:
        return False
    return (today - latest.as_of).days > settings().wealth_stale_days


def stale_wealth(doc: Document, today: date) -> tuple[WealthAccount, WealthSnapshot, int] | None:
    """The most out-of-date valuation and its age in days, if older than `wealth_stale_days`."""
    oldest = oldest_wealth_snapshot(doc)
    if oldest is None:
        return None
    account, snapshot = oldest
    if not is_stale(account, snapshot, today):
        return None
    return account, snapshot, (today - snapshot.as_of).days


def plural(count: int, noun: str) -> str:
    """`"1 day"`, `"2 days"`."""
    return f"{count} {noun}{'' if count == 1 else 's'}"


# --- what needs attention -----------------------------------------------------


@dataclass(frozen=True)
class Item:
    """One thing on the Today page's attention panel; `urgent` drives colour only."""

    title: str
    detail: str = ""
    href: str = "/today"
    urgent: bool = False
    # A debt warning, which Home's Debt tile repeats.
    debt: bool = False


@dataclass(frozen=True)
class Attention:
    items: list[Item] = field(default_factory=list)
    # Renewals not yet due, as a count, so an empty panel doesn't look broken.
    quiet_renewals: int = 0


def _debt_warnings(doc: Document, today: date) -> list[Item]:
    """Debts being saved for that are short and due, and any past its end date that isn't
    marked paid off, soonest first."""
    monthly = {item.href: item.amount_pence for item in plan_breakdown(doc, "debt")}
    due = []
    ended: list[tuple[int, Item]] = []
    for debt in debts(doc, today):
        terms = debt.line or debt.pot
        if terms is None or debt.ends_on is None or debt.paid_off:
            continue
        days = (debt.ends_on - today).days
        # The page with the Paid off tick.
        tick = f"/monthly/{debt.line.id}" if debt.line else f"/pots/{terms.id}/edit"
        # A debt only paid monthly clears itself.
        if debt.pot is not None and debt.left:
            if days <= settings().default_notice_days:
                wanted = "left to pay" if debt.left_now is None else "still to find"
                href = tick if days < 0 or debt.line else f"/pots/{terms.id}"
                due.append((days, terms.name, debt.left, wanted, href))
        elif days < 0 and (debt.line is None or debt.line.active):
            counting = sum(
                monthly.get(href, 0)
                for href in (
                    f"/monthly/{debt.line.id}" if debt.line else "",
                    f"/pots/{debt.pot.id}" if debt.pot else "",
                )
            )
            detail = f"ended {debt.ends_on:%-d %b %Y}"
            if counting:
                detail += f", {format_money(counting)} a month still counted"
            title = f"Is {terms.name} paid off?"
            ended.append((days, Item(title=title, detail=detail, href=tick, debt=True)))
    items = []
    for days, name, left, wanted, href in sorted(due):
        if days < 0:
            when = f"was due {plural(-days, 'day')} ago. Tick Paid off if it is"
        elif days == 0:
            when = "due today"
        else:
            when = f"due in {plural(days, 'day')}"
        items.append(
            Item(
                title=name,
                detail=f"{format_money(left)} {wanted} — {when}",
                href=href,
                urgent=days <= 14,
                debt=True,
            )
        )
    return items + [item for _, item in sorted(ended, key=lambda pair: pair[0])]


def attention(doc: Document, today: date) -> Attention:
    """What needs attention, by how soon: payday, renewals then debts by date,
    the quarterly wealth nudge, then anything structurally wrong."""
    items: list[Item] = []

    if (waiting := payday_waiting(doc, today)) is not None:
        items.append(
            Item(
                title=f"Payday not yet run for {waiting:%B %Y}",
                detail=f"{plural(len(payday_pots(doc)), 'pot')} to top up",
                href="/payday",
                # A day's grace: the run can't happen before the 28th.
                urgent=today > household_payday(waiting),
            )
        )

    for renewal in due_renewals(doc, today):
        days = days_until(renewal, today)
        # S101: type narrowing only; is_due() is false for a renewal with no date.
        assert days is not None  # noqa: S101
        if days < 0:
            detail = f"expired {plural(-days, 'day')} ago"
        elif days == 0:
            detail = "expires today"
        else:
            detail = f"in {plural(days, 'day')}"
        if renewal.company:
            detail = f"{renewal.company} — {detail}"
        if line := renewal_line(doc, renewal):
            detail = f"{detail} \u00b7 {format_money(line.amount_pence)} a month"
            if line.paid_off or not line.active:
                detail += ", paid off" if line.paid_off else ", inactive"
        href = f"/renewals/{renewal.id}"
        items.append(Item(title=renewal.kind, detail=detail, href=href, urgent=days <= 14))

    items += _debt_warnings(doc, today)

    stale = stale_wealth(doc, today)
    if stale is not None:
        account, snapshot, age = stale
        items.append(
            Item(
                title="Pension figures are out of date",
                detail=f"{account.company} last updated {snapshot.as_of:%-d %b %Y}"
                f" — {age} days ago",
                href=f"/wealth/{account.id}",
            )
        )

    balances = pot_balances(doc, today)
    for pot in doc.pots:
        if not pot.archived and balances[pot.id] < 0:
            items.append(
                Item(
                    title=f"{pot.name} is overdrawn",
                    detail=f"balance {format_money(balances[pot.id])}",
                    href=f"/pots/{pot.id}",
                    urgent=True,
                )
            )

    quiet = len([r for r in live_renewals(doc) if not is_due(r, today)])
    return Attention(items=items, quiet_renewals=quiet)


# --- insights -----------------------------------------------------------------
#
# Read off the pot ledgers with the ledger's rules: imports and corrections
# aren't money that moved, and archived pots stay in the history.


def month_starts(today: date, count: int) -> list[date]:
    """The 1st of each of the last `count` months, oldest first, ending with today's."""
    year, month = today.year, today.month
    starts: list[date] = []
    for _ in range(count):
        starts.append(date(year, month, 1))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return starts[::-1]


@dataclass(frozen=True)
class MonthFlow:
    """One month of the insights charts. Empty months are zeros, not gaps."""

    month: date
    paid_in: int
    paid_out: int  # zero or negative
    closing: int  # every pot's balance at the month's end

    @property
    def net(self) -> int:
        return self.paid_in + self.paid_out


def monthly_flows(doc: Document, today: date, months: int = 12) -> list[MonthFlow]:
    """The last `months` months of every pot together, oldest first, empty months included."""
    starts = month_starts(today, months)
    known = {p.id for p in doc.pots}
    by_month = {m.month: m for m in pots_ledger_months(doc, today) if not m.to_come}
    balance = sum(e.amount_pence for e in doc.pot_entries if e.pot_id in known and e.on < starts[0])
    flows: list[MonthFlow] = []
    for start in starts:
        ledger = by_month.get(start)
        if ledger is not None:
            balance = ledger.closing
        flows.append(
            MonthFlow(
                month=start,
                paid_in=ledger.paid_in if ledger else 0,
                paid_out=ledger.paid_out if ledger else 0,
                closing=balance,
            )
        )
    return flows


def average(total: int, count: int) -> int:
    """`total / count` to the nearest penny, half away from zero, without a float."""
    magnitude = (abs(total) * 2 + count) // (count * 2)
    return magnitude if total >= 0 else -magnitude


@dataclass(frozen=True)
class PotHealth:
    """How one pot is doing, averaged over the last full months."""

    pot: Pot
    balance: int
    average_in: int
    average_out: int  # zero or negative
    # Whole months until a shrinking pot empties at the average rate; else None.
    months_left: int | None
    # The full months the averages cover: fewer for a pot younger than the window.
    months_of_history: int = 0

    @property
    def average_net(self) -> int:
        return self.average_in + self.average_out

    @property
    def verdict(self) -> str:
        """`overdrawn`, `empty`, `running down`, `new`, `growing` or `steady`."""
        if self.balance < 0:
            return "overdrawn"
        if self.balance == 0 and self.average_net < 0:
            return "empty"
        if self.months_left is not None:
            return "running down"
        if self.months_of_history == 0:
            return "new"
        return "growing" if self.average_net > 0 else "steady"


def pot_health(doc: Document, today: date, months: int = 12) -> list[PotHealth]:
    """Every live pot's average month over the `months` full months before today's, worst first.

    A year, as pot spending is lumpy. A pot younger than the window is averaged
    over the months it has existed.
    """
    current = date(today.year, today.month, 1)
    balances = pot_balances(doc, today)
    results: list[PotHealth] = []
    for pot in doc.pots:
        if pot.archived:
            continue
        entries = [e for e in doc.pot_entries if e.pot_id == pot.id]
        born = min((e.on for e in entries), default=today)
        age = (current.year - born.year) * 12 + current.month - born.month
        history = max(0, min(months, age))
        first = month_starts(today, history + 1)[0]
        moved = [
            e.amount_pence
            for e in entries
            if first <= e.on < current and e.kind not in ("opening", "adjustment")
        ]
        average_in = average(sum(a for a in moved if a > 0), history) if history else 0
        average_out = average(sum(a for a in moved if a < 0), history) if history else 0
        net, balance = average_in + average_out, balances[pot.id]
        months_left = -(balance // net) if net < 0 and balance > 0 else None
        results.append(PotHealth(pot, balance, average_in, average_out, months_left, history))

    def urgency(health: PotHealth) -> tuple[int, int, str]:
        if health.balance < 0:
            return (0, health.balance, health.pot.name)
        if health.verdict == "empty":
            return (0, 0, health.pot.name)
        if health.months_left is not None:
            return (1, health.months_left, health.pot.name)
        return (2, -health.balance, health.pot.name)

    return sorted(results, key=urgency)
