"""The read-only tools behind /mcp: what the app stores and its pages show, for Claude."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Annotated, Any

from appkit.mcp import paged, record, to_json
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from . import calc, store
from .model import (
    Document,
    EntryKind,
    Line,
    PaydayRun,
    Pot,
    PotEntry,
    Renewal,
    Transfer,
    WealthAccount,
    WealthSnapshot,
)
from .money import format_money
from .settings import settings

TOKEN_SECRET = "MCP-TOKEN"  # noqa: S105 - a name, not a value

INSTRUCTIONS = (
    "Read-only access to one household's finances: its money in and out each month, savings "
    "pots and every movement in them, the payday routine, debts, renewals and pensions. "
    "Amounts are whole pence (12345 is £123.45) and dates are YYYY-MM-DD."
)

Days = Annotated[int, Field(ge=1, le=31, description="How many days back to list money moved.")]
Limit = Annotated[int, Field(ge=1, le=200, description="How many to return from each list.")]
Offset = Annotated[int, Field(ge=0, description="How many to skip, to get later pages.")]
Since = Annotated[date | None, Field(description="Earliest date to include, YYYY-MM-DD.")]
Until = Annotated[date | None, Field(description="Latest date to include, YYYY-MM-DD.")]

# What is sent, by name: a new field or record type fails the tests until it is listed.
SENT: dict[type, tuple[str, ...]] = {
    Line: (
        "id",
        "name",
        "amount_pence",
        "active",
        "note",
        "owed_pence",
        "ends_on",
        "pot_id",
        "paid_off",
        "left_pence",
        "left_on",
    ),
    Transfer: ("id", "label", "amount_pence", "note", "tracks_pots"),
    Pot: (
        "id",
        "name",
        "monthly_pence",
        "counts_toward_payday",
        "archived",
        "owed_pence",
        "ends_on",
        "paid_off",
    ),
    PotEntry: ("id", "pot_id", "on", "amount_pence", "kind", "note", "transfer_id"),
    PaydayRun: ("id", "month", "run_on", "entry_ids"),
    Renewal: (
        "id",
        "kind",
        "company",
        "expires_on",
        "rolling",
        "notice_days",
        "comment",
        "line_id",
        "archived",
    ),
    WealthAccount: (
        "id",
        "company",
        "notes",
        "still_contributing",
        "target_retirement_year",
        "assumed_growth_rate",
        "editable",
        "archived",
    ),
    WealthSnapshot: (
        "id",
        "account_id",
        "as_of",
        "current_pence",
        "yearly_projection_pence",
        "year_growth",
    ),
}


def finances_summary(days: Days = 7) -> str:
    """Start here: what needs attention, this month's payday, the monthly plan, savings,
    debt, the next renewal, pensions, and the money moved in the last few days.

    A short overview, as the app's home page gives it; the other tools have the detail.
    """
    doc = _doc()
    today = _today()
    lines = [f"Today is {today}.", "", "Needs attention:"]
    noted = calc.attention(doc, today).items
    lines += [f"- {i.title}: {i.detail}" if i.detail else f"- {i.title}" for i in noted]
    lines += [] if noted else ["- nothing"]

    totals = calc.summary(doc)
    balances = calc.pot_balances(doc, today)
    held = calc.held_pots(doc, today)
    overdrawn = sum(1 for p in held if not p.archived and balances[p.id] < 0)
    total = format_money(calc.pots_total(doc, today))
    savings = f"Savings: {total} across {calc.plural(len(held), 'pot')}"
    if coming := calc.coming_text(calc.all_still_to_come(doc, today)):
        savings += f", {coming}"
    saved = sum(flow.net for flow in calc.monthly_flows(doc, today))
    lines += [
        "",
        f"Payday for {today:%B %Y}: {_payday_state(doc, today)}.",
        f"Each month: {format_money(totals.income)} in, {format_money(totals.outgoings)} out, "
        f"{format_money(totals.savings_and_spends)} to savings and transfers, "
        f"{format_money(totals.spare)} spare.",
        f"{savings}, {overdrawn} overdrawn." if overdrawn else f"{savings}.",
        f"Debt: {_debt_state(doc, totals, today)}.",
        f"Next renewal: {_next_renewal(doc, today)}.",
        f"Pensions: {_pensions_state(doc, today)}.",
        f"Saved over the last 12 months, less what was spent: {format_money(saved)}.",
        "",
        f"Money moved in the last {calc.plural(days, 'day')}:",
    ]
    moved = calc.recent_movements(doc, today, days)
    lines += [f"- {m.on}: {m.label} {format_money(m.amount_pence)}" for m in moved]
    lines += [] if moved else ["- nothing"]
    return "\n".join(lines)


def money_in_and_out(limit: Limit = 100, offset: Offset = 0) -> str:
    """Every recurring line of money in and money out, inactive ones too, and the month's totals.

    Money out comes by category as In / Out lists it, with by_category each one's monthly
    total; category_guessed means the line's name chose it. funds_payday says whether a line
    of money in pays for the payday transfers. counted says whether a line is in the totals: not
    an inactive one, nor one marked paid_off. A debt line can carry what is owed, its end
    date, the pot saving to clear it and a typed "left now" (left_pence, as of left_on).
    """
    doc = _doc()
    groups = calc.outgoings_by_category(doc)
    income = [{**record(line, SENT), "funds_payday": line.funds_payday} for line in doc.income]
    outgoings = [
        {
            **record(line, SENT),
            "category": group.label,
            "category_guessed": line.group is None,
            "counted": line.counted,
        }
        for group in groups
        for line in group.lines
    ]
    return to_json(
        paged(
            limit,
            offset,
            {"income": income, "outgoings": outgoings},
            SENT,
            **_plan(calc.summary(doc)),
            by_category={group.label: group.amount_pence for group in groups},
        )
    )


def where_the_income_goes(limit: Limit = 20, offset: Offset = 0) -> str:
    """Where the monthly income goes, as Insights splits it: each part's monthly amount and
    whole-percent share of the income, largest first, and what makes it up.

    "Spends & left over" takes the payday transfers that aren't the pots, and what is left.
    There are no parts when nothing comes in or the plan spends more than comes in
    (spare_pence below zero).
    """
    doc = _doc()
    totals = calc.summary(doc)
    parts = [
        {
            "part": share.label,
            "amount_pence": share.amount_pence,
            "percent": share.percent,
            "made_of": [
                {"name": item.label, "amount_pence": item.amount_pence}
                for item in calc.plan_breakdown(doc, share.part)
            ],
        }
        for share in calc.income_split(totals)
        if share.part is not None
    ]
    return to_json(paged(limit, offset, {"parts": parts}, SENT, **_plan(totals)))


def payday(limit: Limit = 100, offset: Offset = 0) -> str:
    """The payday routine, and every payday recorded, newest first.

    What each transfer step moves: the pots' top-ups for the one that tracks the pots, and
    null for one that takes what is left, which is remainder_pence (the money in that funds
    payday, less every step with an amount). Both go by this month's payday once it is
    recorded, and until then by pots_top_up_pence, the usual top-ups. Each payday recorded
    says what it put in each pot.
    """
    doc = _doc()
    today = _today()
    names = _pot_names(doc)
    month = calc.current_month(today)
    current = doc.payday_run_for(month)
    # As on the page, a payday with nothing left in it goes by the usual amounts.
    paid = calc.run_amounts(doc, current) if current else {}
    moved = sum(paid.values()) if paid else None
    transfers = [
        {**record(transfer, SENT), "moves_pence": calc.transfer_amount(doc, transfer.id, moved)}
        for transfer in doc.transfers
    ]
    runs = []
    for run in sorted(doc.payday_runs, key=lambda r: r.month, reverse=True):
        amounts = calc.run_amounts(doc, run)
        top_ups = [
            {"pot_id": pot_id, "pot_name": names.get(pot_id), "amount_pence": pence}
            for pot_id, pence in amounts.items()
        ]
        runs.append({**record(run, SENT), "top_ups": top_ups, "total_pence": sum(amounts.values())})
    return to_json(
        paged(
            limit,
            offset,
            {"transfers": transfers, "payday_runs": runs},
            SENT,
            payday_income_pence=calc.payday_income(doc),
            pots_top_up_pence=calc.pots_monthly_total(doc),
            remainder_pence=calc.payday_remainder(doc, moved),
            this_month={
                "month": month,
                "payday": calc.household_payday(today),
                "run_on": current.run_on if current else None,
            },
        )
    )


def savings_pots(limit: Limit = 100, offset: Offset = 0) -> str:
    """Every savings pot with its balance, fullest first and archived ones last.

    purpose is bills, savings, spends or debt; a debt pot can carry what it must clear and by
    when. topped_up says whether payday puts monthly_pence in it: counts_toward_payday,
    unless it is archived or its debt is paid off. trend is a live
    pot's average month over the last twelve full months (fewer for a newer pot), with how
    many months it lasts at that rate if shrinking and a verdict: overdrawn, empty, running
    down, new, growing or steady. An entry dated ahead is left out of balance_pence until its
    day: still_to_come_pence is what those will put in and still_to_go_out_pence (negative)
    what they will take out. The totals leave out moves between pots.
    """
    doc = _doc()
    today = _today()
    coming = calc.still_to_come(doc, today)
    everywhere = calc.all_still_to_come(doc, today)
    topped_up = calc.payday_pots(doc)
    balances = calc.pot_balances(doc, today)
    trends = {health.pot.id: health for health in calc.pot_health(doc, today)}
    pots = sorted(doc.pots, key=lambda p: (p.archived, -balances[p.id], p.name))
    listed = [
        {
            **record(pot, SENT),
            "purpose": pot.purpose,
            "topped_up": pot in topped_up,
            "balance_pence": balances[pot.id],
            "still_to_come_pence": coming.get(pot.id, calc.Coming()).paid_in,
            "still_to_go_out_pence": coming.get(pot.id, calc.Coming()).paid_out,
            "trend": _trend(trends.get(pot.id)),
        }
        for pot in pots
    ]
    return to_json(
        paged(
            limit,
            offset,
            {"pots": listed},
            SENT,
            total_pence=calc.pots_total(doc, today),
            still_to_come_pence=everywhere.paid_in,
            still_to_go_out_pence=everywhere.paid_out,
            monthly_top_up_pence=calc.pots_monthly_total(doc),
        )
    )


def pot_entries(
    pot: Annotated[str | None, Field(description="Only this pot's, by its id or name.")] = None,
    kind: Annotated[EntryKind | None, Field(description="Only entries of this kind.")] = None,
    since: Since = None,
    until: Until = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> str:
    """Every movement in and out of the savings pots, newest first: each pot's ledger.

    kind is spend (negative), deposit, payday (a payday's top-up), opening (a balance brought
    in when the pot was set up) or adjustment (a correction). An entry with a transfer_id is
    one side of a move between two pots, and other_pot_name names the other pot. net_pence
    adds up every entry that matches, not only this page, and any still_to_come: dated ahead,
    so in no balance yet.
    """
    doc = _doc()
    today = _today()
    names = _pot_names(doc)
    wanted = None if pot is None else _pots_called(doc, pot)
    newest = sorted(doc.pot_entries, key=lambda e: (e.on, e.id), reverse=True)
    matching = [
        entry
        for entry in newest
        if (wanted is None or entry.pot_id in wanted)
        and (kind is None or entry.kind == kind)
        and _within(entry.on, since, until)
    ]
    partners = calc.transfer_partners(doc)
    listed = []
    for entry in matching:
        other = partners.get(entry.id)
        listed.append(
            {
                **record(entry, SENT),
                "pot_name": names.get(entry.pot_id),
                "still_to_come": not calc.counts(entry, today),
                "other_pot_name": names.get(other.pot_id) if other else None,
            }
        )
    net = sum(entry.amount_pence for entry in matching)
    return to_json(paged(limit, offset, {"pot_entries": listed}, SENT, net_pence=net))


def savings_by_month(limit: Limit = 24, offset: Offset = 0) -> str:
    """Every pot together, month by month, newest first, as Savings' By month shows it.

    paid_in and paid_out are money saved and spent (paid_out is negative). Opening balances
    (imported), corrections (adjusted) and moves between pots (transferred) are kept apart, as
    none is money saved or spent. closing is every pot's balance at the month's end.
    Entries dated ahead are in a month of their own marked still_to_come, whose closing takes
    them in too.
    """
    months = [
        {
            "month": f"{month.month:%Y-%m}",
            "still_to_come": month.to_come,
            "paid_in_pence": month.paid_in,
            "paid_out_pence": month.paid_out,
            "imported_pence": month.imported,
            "adjusted_pence": month.adjusted,
            "transferred_pence": month.transferred,
            "closing_pence": month.closing,
        }
        for month in calc.pots_ledger_months(_doc(), _today())
    ]
    return to_json(paged(limit, offset, {"months": months}, SENT))


def debts(limit: Limit = 100, offset: Offset = 0) -> str:
    """Every debt once, as the Debt page lists it: each Debt & credit money-out line (inactive
    ones too, with the pot saving to clear it if one is linked), then each debt pot of its own.

    owed_pence is the total owed, left_pence what is left to pay (with a pot, what the pot
    still has to find) and paid_pence what has been paid or saved, each null when it can't be
    worked out. left_now_pence is what a line with a pot and a typed figure still owes today,
    and left_to_pay_pence what is left to pay on it. counted is false for a switched-off line
    and one paid off with no total, which the Debt page's totals leave out:
    left_to_pay_total_pence and paid_total_pence are those totals over every debt, not only
    this page, null when none is known. monthly_pence is the monthly debt figure, and
    in_debt_pots_pence what the debt pots hold.
    """
    doc = _doc()
    today = _today()
    balances = calc.pot_balances(doc, today)
    found = calc.debts(doc, today)
    listed = [
        {
            "line": debt.line,
            "pot": None
            if debt.pot is None
            else {**record(debt.pot, SENT), "balance_pence": balances[debt.pot.id]},
            "owed_pence": debt.owed,
            "ends_on": debt.ends_on,
            "left_pence": debt.left,
            "paid_pence": debt.paid,
            "left_now_pence": debt.left_now,
            "left_to_pay_pence": debt.headline_left,
            "paid_off": debt.paid_off,
            "counted": debt.counted,
        }
        for debt in found
    ]
    totals = calc.debt_totals(found)
    return to_json(
        paged(
            limit,
            offset,
            {"debts": listed},
            SENT,
            left_to_pay_total_pence=totals.left,
            paid_total_pence=totals.paid,
            monthly_pence=calc.summary(doc).parts["debt"],
            in_debt_pots_pence=sum(balances[p.id] for p in calc.debt_pots(doc, today)),
        )
    )


def renewals(limit: Limit = 100, offset: Offset = 0) -> str:
    """Everything tracked for renewal, soonest first, then rolling ones, then archived ones.

    archived is true for one no longer tracked, which is never due, and null otherwise.

    kind is its name. days_until is negative once it has expired, and null for a rolling
    one, which never does. due means it is inside its notice window: notice_days before it
    expires, else default_notice_days. line is the money-out line that pays for it.
    """
    doc = _doc()
    today = _today()
    listed = [
        {
            **record(renewal, SENT),
            "days_until": calc.days_until(renewal, today),
            "due": calc.is_due(renewal, today),
            "line": calc.renewal_line(doc, renewal),
        }
        for renewal in calc.renewals_in_order(doc)
    ]
    return to_json(
        paged(
            limit,
            offset,
            {"renewals": listed},
            SENT,
            default_notice_days=settings().default_notice_days,
        )
    )


def pensions(
    since: Since = None, until: Until = None, limit: Limit = 100, offset: Offset = 0
) -> str:
    """Pensions and investments, each with its latest figures, then every valuation, newest
    first; since and until pick the valuations listed.

    A pot's value is current_pence and a defined-benefit scheme's yearly_projection_pence.
    change runs from the first valuation to the last. estimated_at_retirement_pence is the
    app's rough lump sum at target_retirement_year. year_growth is worked out against the
    valuation closest to a year before; a first one has only what was typed. It and
    assumed_growth_rate are ratios (0.05 is 5%). out_of_date means the last valuation is over
    stale_after_days old.
    archived is true for an account no longer kept up, and null otherwise: archived ones come
    last, are never out_of_date and are left out of the totals.
    """
    doc = _doc()
    today = _today()
    accounts = [_account(doc, account, today) for account in calc.accounts_in_order(doc)]
    companies = {account.id: account.company for account in doc.wealth_accounts}
    histories = {s.account_id: doc.snapshots_for(s.account_id) for s in doc.wealth_snapshots}
    snapshots = [
        {
            **record(snapshot, SENT),
            "company": companies.get(snapshot.account_id),
            "year_growth": calc.year_growth(histories[snapshot.account_id], snapshot),
        }
        for snapshot in sorted(doc.wealth_snapshots[::-1], key=lambda s: s.as_of, reverse=True)
        if _within(snapshot.as_of, since, until)
    ]
    return to_json(
        paged(
            limit,
            offset,
            {"wealth_accounts": accounts, "wealth_snapshots": snapshots},
            SENT,
            valued_total_pence=calc.wealth_total(doc),
            yearly_projection_total_pence=calc.projection_total(doc),
            retirement_estimate_total_pence=calc.retirement_estimate_total(doc, today),
            stale_after_days=settings().wealth_stale_days,
        )
    )


TOOLS = (
    finances_summary,
    money_in_and_out,
    where_the_income_goes,
    payday,
    savings_pots,
    pot_entries,
    savings_by_month,
    debts,
    renewals,
    pensions,
)


def _doc() -> Document:
    doc, _generation = store.load()
    return doc


def _today() -> date:
    return datetime.now(UTC).date()


def _within(on: date, since: date | None, until: date | None) -> bool:
    return (since is None or on >= since) and (until is None or on <= until)


def _plan(totals: calc.Summary) -> dict[str, int]:
    """The month's totals, as In / Out shows them."""
    return {
        "income_pence": totals.income,
        "outgoings_pence": totals.outgoings,
        "savings_and_transfers_pence": totals.savings_and_spends,
        "spare_pence": totals.spare,
    }


def _pot_names(doc: Document) -> dict[str, str]:
    return {pot.id: pot.name for pot in doc.pots}


def _pots_called(doc: Document, pot: str) -> set[str]:
    """The ids of the pots `pot` names, by id or by name in any case."""
    wanted = pot.strip()
    named = wanted.casefold()
    found = {p.id for p in doc.pots if wanted == p.id or p.name.strip().casefold() == named}
    if not found:
        raise ToolError("No pot has that id or name. savings_pots lists them.")
    return found


def _trend(health: calc.PotHealth | None) -> dict[str, Any] | None:
    if health is None:
        return None
    return {
        "average_in_pence": health.average_in,
        "average_out_pence": health.average_out,
        "months_of_history": health.months_of_history,
        "months_left": health.months_left,
        "verdict": health.verdict,
    }


def _account(doc: Document, account: WealthAccount, today: date) -> dict[str, Any]:
    """One account's own fields and its latest figures, as its page shows them."""
    history = doc.snapshots_for(account.id)
    valued = calc.last_valued(history)
    projected = calc.last_projected(history)
    change = calc.valuation_change(history)
    return {
        **record(account, SENT),
        "value_pence": valued.current_pence if valued else None,
        "valued_on": valued.as_of if valued else None,
        "yearly_projection_pence": projected.yearly_projection_pence if projected else None,
        "projected_on": projected.as_of if projected else None,
        "change": None
        if change is None
        else {
            "amount_pence": change.amount_pence,
            "fraction": change.fraction,
            "since": change.since,
        },
        "estimated_at_retirement_pence": calc.projected_retirement_value(account, history, today),
        "last_updated": history[0].as_of if history else None,
        "out_of_date": calc.is_stale(account, history[0] if history else None, today),
    }


def _payday_state(doc: Document, today: date) -> str:
    """This month's payday, as the home page's tile says it."""
    pots = calc.payday_pots(doc)
    run = doc.payday_run_for(calc.current_month(today))
    if not pots:
        return "no pots to top up"
    if run is not None:
        return f"run on {run.run_on}"
    top_up = format_money(calc.pots_monthly_total(doc))
    return (
        f"not yet run, due {calc.household_payday(today)}; "
        f"{top_up} tops up {calc.plural(len(pots), 'pot')}"
    )


def _debt_state(doc: Document, totals: calc.Summary, today: date) -> str:
    monthly = totals.parts["debt"]
    if monthly:
        return f"{format_money(monthly)} a month"
    return "no monthly payments" if calc.debts(doc, today) else "nothing tracked"


def _next_renewal(doc: Document, today: date) -> str:
    ahead = calc.next_renewal(doc, today)
    if ahead is None:
        return "none coming up"
    renewal, days = ahead
    who = f" ({renewal.company})" if renewal.company else ""
    return f"{renewal.kind}{who} on {renewal.expires_on}, in {calc.plural(days, 'day')}"


def _pensions_state(doc: Document, today: date) -> str:
    accounts = calc.live_accounts(doc)
    if not accounts:
        return "none yet"
    figures = [f"{format_money(calc.wealth_total(doc))} valued"]
    if projection := calc.projection_total(doc):
        figures.append(f"{format_money(projection)} a year projected")
    if estimate := calc.retirement_estimate_total(doc, today):
        figures.append(f"{format_money(estimate)} estimated at retirement")
    return f"{', '.join(figures)}, across {calc.plural(len(accounts), 'account')}"
