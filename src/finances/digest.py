"""The weekly reminder digest, built from the same calculations the app shows.

Logs a line on every run, even a quiet one: the platform can't see a
schedule that silently never fired.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

from . import calc, store
from .mailer import MailResult, send
from .model import Document
from .money import format_money

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Digest:
    subject: str
    text: str
    html: str
    item_count: int


@dataclass(frozen=True)
class IncomePart:
    """One part of where the income goes, with the biggest thing in it."""

    share: calc.IncomeShare
    largest: calc.PlanItem | None


def _income_parts(doc: Document, totals: calc.Summary) -> list[IncomePart]:
    return [
        IncomePart(s, calc.largest_in(doc, s.part) if s.part else None)
        for s in calc.income_split(totals)
    ]


def _income_note(totals: calc.Summary) -> str:
    """What the section says when there is no split to show."""
    if totals.income <= 0:
        return "No income recorded."
    return f"The plan spends {format_money(-totals.spare)} a month more than comes in."


# The Insights bar's colours, in `calc.BAR_PARTS`' order; the rest wear the grey.
_PART_COLOURS = {"debt": "#d6578f", "spends": "#4f9e4a", "savings": "#4a90d9", "housing": "#c96a2c"}
_REST_COLOUR = "#7a7a88"


def _colour(part: str | None) -> str:
    return _PART_COLOURS.get(part or "", _REST_COLOUR)


def _line_list(group: calc.CategoryGroup) -> str:
    """A category's lines on one line: "Mortgage £933, Council Tax £200"."""
    return ", ".join(f"{x.name} {format_money(x.amount_pence)}" for x in group.lines)


def _pots_hold(doc: Document, today: date) -> str:
    coming = calc.coming_text(sum(calc.still_to_come(doc, today).values()))
    return format_money(calc.pots_total(doc, today)) + (f" ({coming})" if coming else "")


def _app_page(app_url: str, page: str) -> str:
    return f"{app_url.rstrip('/')}/{page}"


def _today_url(app_url: str) -> str:
    """The app's Today page, which lists exactly this email's attention items."""
    return _app_page(app_url, "today")


def compose(doc: Document, today: date, app_url: str = "") -> Digest:
    """Build the email. Pure — takes a document, returns text."""
    state = calc.attention(doc, today)
    totals = calc.summary(doc)
    recent = calc.recent_movements(doc, today)
    income = _income_parts(doc, totals)
    groups = calc.outgoings_by_category(doc, counted_only=True)

    if state.items:
        subject = f"Finances — {len(state.items)} thing(s) need attention"
    else:
        subject = "Finances — nothing due"

    lines = [f"As of {today:%A %-d %B %Y}.", ""]
    if state.items:
        lines.append("Needs attention")
        lines.append("---------------")
        for item in state.items:
            marker = "!" if item.urgent else "-"
            detail = f" ({item.detail})" if item.detail else ""
            lines.append(f" {marker} {item.title}{detail}")
    else:
        # Said, so an empty digest is distinguishable from a broken one.
        lines.append("Nothing needs attention.")
        lines.append(
            f"Checked {len(calc.live_renewals(doc))} renewal(s), "
            f"{len(calc.held_pots(doc, today))} pot(s) "
            f"and {len(calc.live_accounts(doc))} wealth account(s)."
        )
    lines.append("")

    lines.append("Last 7 days")
    lines.append("-----------")
    if recent:
        for move in recent:
            lines.append(f"  {move.on:%-d %b}  {move.label}  {format_money(move.amount_pence)}")
    else:
        lines.append("  No money moved.")
    lines.append("")

    lines.append("This month")
    lines.append("----------")
    lines.append(f"  In        {format_money(totals.income)}")
    lines.append(f"  Out       {format_money(totals.outgoings)}")
    lines.append(f"  Savings   {format_money(totals.savings_and_spends)}")
    lines.append(f"  Spare     {format_money(totals.spare)}")
    lines.append("")
    held = len(calc.held_pots(doc, today))
    lines.append(f"Pots hold {_pots_hold(doc, today)} across {held} pot(s).")
    lines.append("")

    lines.append("Where the income goes")
    lines.append("---------------------")
    if income:
        for part in income:
            share = part.share
            lines.append(
                f"  {share.label:<24} {format_money(share.amount_pence):>10}  {share.percent:>3}%"
            )
            if part.largest is not None:
                lines.append(
                    f"    largest: {part.largest.label} {format_money(part.largest.amount_pence)}"
                )
    else:
        lines.append(f"  {_income_note(totals)}")
    if app_url and income:
        lines.append(f"  {_app_page(app_url, 'insights')}")
    lines.append("")

    lines.append("Money out by category")
    lines.append("---------------------")
    for group in groups:
        lines.append(f"  {group.label:<24} {format_money(group.amount_pence):>10}")
        lines.append(f"    {_line_list(group)}")
    if not groups:
        lines.append("  No money out recorded.")
    if app_url and groups:
        lines.append(f"  {_app_page(app_url, 'monthly')}")
    if app_url:
        lines.append("")
        lines.append(_today_url(app_url))

    text = "\n".join(lines)
    return Digest(
        subject=subject,
        text=text,
        html=_html(state, totals, recent, income, groups, doc, today, app_url),
        item_count=len(state.items),
    )


def _html(
    state: calc.Attention,
    totals: calc.Summary,
    recent: list[calc.Movement],
    income: list[IncomePart],
    groups: list[calc.CategoryGroup],
    doc: Document,
    today: date,
    app_url: str,
) -> str:
    """The same content as HTML: inline styles and tables, which every mail client renders."""
    from html import escape

    rows = []
    for item in state.items:
        colour = "#b3261e" if item.urgent else "#7a5b00"
        detail = f'<span style="color:#666">{escape(item.detail)}</span>' if item.detail else ""
        rows.append(
            f'<tr><td style="padding:6px 0;border-bottom:1px solid #eee">'
            f'<strong style="color:{colour}">{escape(item.title)}</strong><br>{detail}'
            f"</td></tr>"
        )

    if rows:
        body = f'<table style="width:100%;border-collapse:collapse">{"".join(rows)}</table>'
    else:
        body = (
            '<p style="color:#2e7d32">Nothing needs attention. Checked '
            f"{len(calc.live_renewals(doc))} renewal(s), "
            f"{len(calc.held_pots(doc, today))} pot(s) and "
            f"{len(calc.live_accounts(doc))} wealth account(s).</p>"
        )

    summary_rows = "".join(
        f'<tr><td style="padding:2px 12px 2px 0;color:#666">{label}</td>'
        f'<td style="padding:2px 0;text-align:right"><strong>{value}</strong></td></tr>'
        for label, value in (
            ("In", format_money(totals.income)),
            ("Out", format_money(totals.outgoings)),
            ("Savings", format_money(totals.savings_and_spends)),
            ("Spare", format_money(totals.spare)),
            ("Pots hold", _pots_hold(doc, today)),
        )
    )

    recent_rows = (
        "".join(
            f'<tr><td style="padding:2px 12px 2px 0;color:#666">{move.on:%-d %b}</td>'
            f'<td style="padding:2px 12px 2px 0">{escape(move.label)}</td>'
            f'<td style="padding:2px 0;text-align:right;'
            f'color:{"#b3261e" if move.amount_pence < 0 else "#1a1a1a"}">'
            f"{format_money(move.amount_pence)}</td></tr>"
            for move in recent
        )
        or '<tr><td style="color:#666">No money moved.</td></tr>'
    )

    # Table cells, the one layout every mail client draws.
    if income:
        # A part rounding to 0% has no cell, and the last takes the rounding,
        # so the widths always make 100%.
        drawn = [
            s for s in calc.income_bar([p.share for p in income], totals.income) if s.percent > 0
        ]
        widths = [s.percent for s in drawn]
        widths[-1] = 100 - sum(widths[:-1])
        bar = "".join(
            f'<td style="width:{width}%;height:12px;padding:0;'
            f'background:{_colour(s.part)}" title="{escape(s.label)}"></td>'
            for s, width in zip(drawn, widths, strict=True)
        )
        income_rows = "".join(
            f'<tr><td style="padding:2px 12px 2px 0">'
            f'<span style="display:inline-block;width:10px;height:10px;border-radius:3px;'
            f'margin-right:6px;background:{_colour(p.share.part)}"></span>'
            f"{escape(p.share.label)}</td>"
            f'<td style="padding:2px 12px 2px 0;text-align:right">'
            f"<strong>{format_money(p.share.amount_pence)}</strong></td>"
            f'<td style="padding:2px 12px 2px 0;text-align:right;color:#666">'
            f"{p.share.percent}%</td>"
            f'<td style="padding:2px 0;color:#666">'
            + (
                f"largest: {escape(p.largest.label)} {format_money(p.largest.amount_pence)}"
                if p.largest is not None
                else ""
            )
            + "</td></tr>"
            for p in income
        )
        income_html = (
            '<table style="width:100%;border-collapse:separate;border-spacing:2px 0;'
            f'margin:4px 0 8px"><tr>{bar}</tr></table>'
            f'<table style="border-collapse:collapse">{income_rows}</table>'
        )
    else:
        income_html = f'<p style="color:#666">{escape(_income_note(totals))}</p>'
    insights_link = (
        f'<p style="font-size:13px"><a href="{escape(_app_page(app_url, "insights"))}" '
        'style="color:#1a73e8">See it on Insights</a></p>'
        if app_url and income
        else ""
    )
    income_heading = "Where the income goes" + (
        f": {format_money(totals.income)} a month" if income else ""
    )

    category_rows = "".join(
        f'<tr><td style="padding:8px 12px 0 0"><strong>{escape(g.label)}</strong></td>'
        f'<td style="padding:8px 0 0;text-align:right"><strong>'
        f"{format_money(g.amount_pence)}</strong></td></tr>"
        f'<tr><td colspan="2" style="padding:0 0 2px;color:#666;font-size:13px">'
        f"{escape(_line_list(g))}</td></tr>"
        for g in groups
    )
    category_html = (
        f'<table style="width:100%;border-collapse:collapse">{category_rows}</table>'
        if groups
        else '<p style="color:#666">No money out recorded.</p>'
    )
    category_heading = "Money out by category" + (
        f": {format_money(totals.outgoings)} a month" if groups else ""
    )
    monthly_link = (
        f'<p style="font-size:13px"><a href="{escape(_app_page(app_url, "monthly"))}" '
        'style="color:#1a73e8">See it on In / Out</a></p>'
        if app_url and groups
        else ""
    )

    link = (
        f'<p><a href="{escape(_today_url(app_url))}" style="color:#1a73e8">Open the app</a></p>'
        if app_url
        else ""
    )

    return (
        '<div style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;'
        'font-size:15px;line-height:1.5;color:#1a1a1a;max-width:520px">'
        f'<p style="color:#666">As of {today:%A %-d %B %Y}.</p>'
        f"{body}"
        f'<h3 style="margin-top:24px;font-size:15px">Last 7 days</h3>'
        f'<table style="border-collapse:collapse">{recent_rows}</table>'
        f'<h3 style="margin-top:24px;font-size:15px">This month</h3>'
        f'<table style="border-collapse:collapse">{summary_rows}</table>'
        f'<h3 style="margin-top:24px;font-size:15px">{income_heading}</h3>'
        f"{income_html}"
        f"{insights_link}"
        f'<h3 style="margin-top:24px;font-size:15px">{category_heading}</h3>'
        f"{category_html}"
        f"{monthly_link}"
        f"{link}"
        "</div>"
    )


def run(today: date | None = None, dry_run: bool = False, app_url: str = "") -> MailResult:
    """Read the document, compose, send. A `failed` send is not itself a failure."""
    today = today or date.today()
    doc, _generation = store.load()
    digest = compose(doc, today, app_url=app_url)

    if dry_run:
        print(digest.subject)
        print()
        print(digest.text)
        return MailResult(status="skipped")

    result = send(digest.subject, digest.html, digest.text)

    # The line that proves the schedule fired.
    logger.info(
        "digest run for %s: %d item(s) needing attention, email %s",
        today.isoformat(),
        digest.item_count,
        result.status,
    )
    return result
