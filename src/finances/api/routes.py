"""Every page. A POST that records something redirects, so a reload can't repeat it.

`store.update()` may re-run its callable on a conflict, so anything making an
id or reading the clock must do so inside it.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import pathlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

from appkit import csrf
from appkit import manifest as app_manifest
from appkit.googlesignin import CALLBACK_PATH, Refusal
from fastapi import APIRouter, Depends, Form, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import calc, charts, store
from ..model import (
    CATEGORIES,
    CATEGORY_LABELS,
    PURPOSES,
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
    new_id,
)
from ..money import format_money, format_pounds
from ..settings import settings
from . import deps, forms
from .forms import InvalidInput, PaydayPost

logger = logging.getLogger(__name__)

PACKAGE_DIR = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE_DIR = PACKAGE_DIR / "templates"

templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
templates.env.globals["csrf_token"] = csrf.token
templates.env.globals["app_version"] = lambda: os.environ.get("IMAGE_TAG", "").strip()
templates.env.globals["category_labels"] = CATEGORY_LABELS
templates.env.globals["form_at"] = forms.form_at


def _unbroken(text: str) -> str:
    """A word joiner, or a browser breaks a line between an amount and its minus."""
    return text.replace("-£", "-\u2060£")


def _money(pence: int) -> str:
    return _unbroken(format_money(pence))


_PAYDAY_NOTE = re.compile(r"Payday (\d{4})-(0[1-9]|1[0-2])")

_ENTRY_KINDS = {
    "spend": "Spent",
    "deposit": "Added",
    "payday": "Payday",
    "opening": "Opening balance",
    "adjustment": "Correction",
}


def _month_name(month: str, year: bool = False) -> str:
    """`"December"`, or `"December 2026"`, from a payday run's `"2026-12"`."""
    return f"{date.fromisoformat(f'{month}-01'):{'%B %Y' if year else '%B'}}"


def _months_apart(a: str, b: str) -> int:
    first, second = (int(m[:4]) * 12 + int(m[5:7]) for m in (a, b))
    return abs(first - second)


def _known_month(raw: str) -> str:
    """A month sent by a browser, rebuilt from its numbers, or "" when it isn't one."""
    try:
        return calc.current_month(date.fromisoformat(f"{raw}-01"))
    except ValueError:
        return ""


def _entry_note(entry: PotEntry) -> str:
    """A ledger entry's note, with a payday's month in words."""
    if entry.kind == "payday" and (found := _PAYDAY_NOTE.fullmatch(entry.note)):
        return f"Payday {date(int(found[1]), int(found[2]), 1):%B}"
    return entry.note


templates.env.filters["money"] = _money
templates.env.filters["unbroken"] = _unbroken
templates.env.filters["pluralize_pot"] = lambda n: calc.plural(n, "pot")
templates.env.filters["entry_note"] = _entry_note
templates.env.filters["month_name"] = _month_name
templates.env.filters["coming"] = calc.coming_text
templates.env.globals["entry_kinds"] = _ENTRY_KINDS
templates.env.filters["pounds"] = format_pounds

public = APIRouter()
router = APIRouter()


class ConflictResponse(Exception):
    """Raised when a write lost its race twice. Handled in main.create_app."""


def signed_in(request: Request) -> bool:
    """For the error page, which is shown outside the gate too."""
    return not settings().require_passcode or deps.valid(request.cookies.get(deps.COOKIE_NAME))


# The form's `maxlength` says the same, so only a crafted post meets these.
TRANSFER_LABEL_MAX = 80
TRANSFER_NOTE_MAX = 200


def _text(raw: object, what: str, limit: int) -> str:
    """A form's free text, trimmed, refused when longer than `limit`."""
    text = str(raw).strip()
    if len(text) > limit:
        raise InvalidInput(f"A {what} can be at most {limit} characters.")
    return text


def _purpose(raw: str) -> Purpose:
    """A pot's purpose, from its form."""
    for purpose in PURPOSES:
        if raw == purpose:
            return purpose
    raise InvalidInput("Pick bills, savings, spends or debt.")


# Not empty: FastAPI reads an empty field as missing, which keeps what is stored.
GUESS = "guess"


def _old_page_category(purpose: str, debt: str) -> Category | None:
    """An old page's purpose or debt box as a category; None keeps what is stored."""
    if purpose == "debt" or (debt and not purpose):
        return "debt"
    return "savings" if purpose == "savings" else None


def _category(raw: str) -> Category | None:
    """A money-out line's category; `GUESS` leaves it to the guess from the name."""
    if raw in ("", GUESS):
        return None
    for category in CATEGORIES:
        if raw == category:
            return category
    raise InvalidInput("Pick a category from the list.")


def _today() -> date:
    return datetime.now(UTC).date()


_ID = re.compile(r"[0-9a-f]{8}")

_MONTH = re.compile(r"\d{4}-\d{2}")


# Where else a page can be opened from: `?from=` names one.
ORIGINS = {
    "debt": ("/debt", "Debt"),
    "renewals": ("/renewals", "Renewals"),
    "insights": ("/insights", "Insights"),
    "trends": ("/insights/trends", "Pot trends"),
    "today": ("/today", "Today"),
}


def _origin(request: Request) -> str:
    """The known origin asked for, or "". Ours, never the text sent: it goes in redirects."""
    asked = request.query_params.get("from", "")
    return next((known for known in ORIGINS if known == asked), "")


def _from(request: Request) -> str:
    """The query that keeps the way back through a page and its sub-pages."""
    origin = _origin(request)
    return f"?from={origin}" if origin else ""


def _way_back(request: Request, path: str, label: str) -> tuple[str, str]:
    return ORIGINS.get(_origin(request), (path, label))


NOTICE_COOKIE = "notice"

_NOTICES = {
    "saved": "Saved",
    "added": "Added",
    "deleted": "Deleted",
    "archived": "Archived",
    "restored": "Restored",
    "again": "Already recorded, nothing added",
    "again_transfer": "Saved. That transfer was already added, nothing added",
    "payday": "{month}'s payday recorded",
    "removed": "{month}'s payday removed",
    "valued": "Valuation recorded",
    "recorded": "Recorded {amount}",
    "moved": "Moved {amount} to {pot}",
    "nowhere": "There is no other pot to move money to",
}


_WITH_YEAR = "-year"  # after a month in the cookie: say its year too


def notice_cookie_flags(request: Request) -> dict[str, Any]:
    """Set and delete must agree, or a browser keeps the cookie it was told to drop."""
    return {
        "httponly": True,
        "samesite": "lax",
        "secure": request.url.hostname not in ("localhost", "127.0.0.1"),
    }


class Once:
    """An add form's one-time id, and whether what it sent was new.

    Its page's script sets `again` on a second tap, the one resend that needs no
    explaining: the first tap's answer was never seen.
    """

    def __init__(self, once: str = Form(default=""), again: str = Form(default="")) -> None:
        # Rebuilt from its number, since it goes in a cookie.
        self.page = f"{int(once, 16):08x}" if _ID.fullmatch(once) else ""
        self.again = bool(again)
        self.added = True

    @property
    def repeated(self) -> bool:
        return not self.added and not self.again


AddedOnce = Annotated[Once, Depends(Once)]


def _done(
    request: Request, path: str, code: str, pence: int = 0, what: str = "", once: Once | None = None
) -> RedirectResponse:
    """A save's redirect. What to say goes in a cookie, so no link can say it.

    `what` is the pot's id or the month it was about."""
    page = once.page if once else ""
    if once and once.repeated and code in ("added", "recorded", "moved", "valued"):
        code = "again"
    response = _back(path)
    response.set_cookie(
        NOTICE_COOKIE,
        f"{code}.{pence}.{what}.{page}",
        max_age=60,
        **notice_cookie_flags(request),
    )
    return response


@dataclass(frozen=True)
class Notice:
    """The confirmation of a save, and the one-time id of the page it was made on."""

    text: str
    href: str = ""  # the payday it recorded
    once: str = ""


def _notice(request: Request, doc: Document | None = None) -> Notice | None:
    """The confirmation of the save that led here. A template global."""
    parts = request.cookies.get(NOTICE_COOKIE, "").split(".")
    code, pence, what, once = (parts + [""] * 4)[:4]
    text = _NOTICES.get(code, "")
    if not text or not pence.isdecimal():
        return None
    month = _known_month(what.removesuffix(_WITH_YEAR))
    if "{month}" in text and not month:
        return None
    pot = doc.pot(what) if doc else None
    request.state.notice_shown = True
    return Notice(
        text.format(
            amount=_money(int(pence)),
            pot=(pot and pot.name) or "another pot",
            month=month and _month_name(month, what.endswith(_WITH_YEAR)),
        ),
        href=f"/payday?on={month}-28" if code == "payday" else "",
        once=once if _ID.fullmatch(once) else "",
    )


templates.env.globals["notice"] = _notice


_NOT_ARCHIVED = "isn't archived. Archive it first, then delete it."


def _back(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)


def _apply(change: Any) -> None:
    """Run a document mutation, turning a lost race into a handled error."""
    try:
        store.update(change)
    except store.ConflictError as exc:
        raise ConflictResponse(str(exc)) from exc


def _page_id(request: Request) -> str:
    """An add form's one-time id. A refused one keeps its own: it may have been
    stored before, with the answer lost. A template global."""
    refusal: forms.Refusal | None = getattr(request.state, "refusal", None)
    sent = refusal.posted.get("once", "") if refusal else ""
    return sent if _ID.fullmatch(sent) else new_id()


templates.env.globals["page_id"] = _page_id


def _sent_id(page: str, typed: str) -> str:
    """The id to store what was `typed` under, made from it and the id its `page` was given.

    Sending it again gives the same id, while a change, as after the browser's Back,
    gives another. A page without an id gets a new one every time.
    """
    if not page:
        return new_id()
    return hashlib.sha256((page + typed).encode()).hexdigest()[:8]


def _add_once[T: (Pot, PotEntry, Line, Transfer, Renewal, WealthAccount, WealthSnapshot)](
    things: list[T], thing: T, once: Once
) -> bool:
    """Append `thing` unless its page already added the same; whether it did."""
    thing.id = _sent_id(once.page, thing.model_dump_json(exclude={"id"}))
    once.added = all(t.id != thing.id for t in things)
    if once.added:
        things.append(thing)
    return once.added


@dataclass(frozen=True)
class Sparkline:
    """A valuation trend as SVG points, and the same line closed for an area fill."""

    line: str
    area: str


def _sparkline(
    snapshots: list[WealthSnapshot], width: float = 160, height: float = 40, pad: float = 4
) -> Sparkline | None:
    """A valuation trend, oldest to newest; None with fewer than two valued readings."""
    values = [pence for _, pence in calc.valued_readings(snapshots)]
    if len(values) < 2:
        return None
    low, high = min(values), max(values)
    span = high - low or 1  # a flat line: centred rather than a division by zero
    plot_height = height - 2 * pad
    step = width / (len(values) - 1)
    line = " ".join(
        f"{i * step:.1f},{height - pad - (v - low) / span * plot_height:.1f}"
        for i, v in enumerate(values)
    )
    area = f"0,{height:.1f} {line} {width:.1f},{height:.1f}"
    return Sparkline(line=line, area=area)


# --- login --------------------------------------------------------------------


def _csrf_refusal(request: Request) -> str:
    """Why the login form was refused. No cookie at all means the browser won't keep one."""
    if request.cookies.get(csrf.COOKIE_NAME):
        return "That form had expired. Try again."
    return "Signing in needs cookies, over https or on localhost."


REFUSALS = {
    Refusal.CANCELLED: "Signing in with Google was cancelled.",
    Refusal.EXPIRED: "That sign-in expired. Try again.",
    Refusal.NOT_ALLOWED: "That Google account isn't allowed here.",
    Refusal.FAILED: "Signing in with Google didn't work. Try again, or use the passcode.",
}


def _login_page(request: Request, error: str = "", code: int = 200) -> HTMLResponse:
    # Absolute: the run.app address answers too, but the callback comes back to this one
    # and needs the cookie the start sets.
    google_url = f"{settings().public_url}/login/google" if deps.google.available() else ""
    return templates.TemplateResponse(
        request, "login.html", {"error": error, "google_url": google_url}, status_code=code
    )


@public.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_form(request: Request) -> Any:
    return _login_page(request)


@public.post("/login", include_in_schema=False)
def login(
    request: Request, passcode: str = Form(default=""), csrf_token: str = Form(default="")
) -> Any:
    # Before the passcode, so a forged post can't even try one.
    if not csrf.valid(request, csrf_token):
        return _login_page(request, _csrf_refusal(request), status.HTTP_403_FORBIDDEN)
    if not deps.check_passcode(passcode):
        # Wrong and unconfigured passcodes get the same message.
        return _login_page(request, "That passcode isn't right.", status.HTTP_401_UNAUTHORIZED)

    response = _back("/")
    response.set_cookie(
        deps.COOKIE_NAME,
        deps.issue(),
        max_age=settings().cookie_max_age_seconds,
        httponly=True,
        samesite="lax",
        # Free behind TLS termination, and stops a leak if plain HTTP ever appears.
        secure=True,
    )
    return response


@public.get("/login/google", include_in_schema=False)
def google_start() -> Any:
    return deps.google.start()


@public.get(CALLBACK_PATH, include_in_schema=False)
def google_callback(request: Request) -> Any:
    return deps.google.finish(
        request,
        to="/",
        refused=lambda why: _login_page(request, REFUSALS[why], status.HTTP_403_FORBIDDEN),
    )


@router.post("/logout", include_in_schema=False)
def logout() -> Any:
    response = _back("/login")
    response.delete_cookie(deps.COOKIE_NAME)
    return response


# The favicon: one SVG covers every size. The home-screen icons are PNGs.
ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
    '<rect width="512" height="512" rx="112" fill="#101014"/>'
    '<text x="256" y="256" text-anchor="middle" dominant-baseline="central"'
    ' fill="#7dd3a0" font-size="300" font-weight="600"'
    ' font-family="system-ui,-apple-system,Segoe UI,Helvetica,Arial,sans-serif">'
    "\u00a3</text></svg>"
)

ICON_HEADERS = {"Cache-Control": "public, max-age=604800"}


def _icon_response() -> Response:
    return Response(content=ICON_SVG, media_type="image/svg+xml", headers=ICON_HEADERS)


@public.get("/icon.svg", include_in_schema=False)
def icon() -> Response:
    """The app icon. Public, or the login page itself would get a redirect."""
    return _icon_response()


@public.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    """Browsers ask for this by name; served so it isn't the one 404 in the logs."""
    return _icon_response()


# PNG: Android Chrome builds the installed app from a raster icon.
ICON_DIR = PACKAGE_DIR / "icons"
PNG_BYTES = {name: (ICON_DIR / name).read_bytes() for name, _, _ in app_manifest.PNG_ICONS}


@public.get("/icons/{name}", include_in_schema=False)
def png_icon(name: str) -> Response:
    """A home-screen icon. Public, for the same reason as /icon.svg."""
    content = PNG_BYTES.get(name)
    if content is None:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    return Response(content=content, media_type="image/png", headers=ICON_HEADERS)


@public.get("/manifest.json", include_in_schema=False)
def manifest() -> JSONResponse:
    """The manifest that lets the phone install this to the home screen."""
    return JSONResponse(
        app_manifest.build(
            name="finances",
            short_name="money",
            colour="#101014",
            icons=app_manifest.png_icons("/icons"),
        )
    )


# --- home and today -----------------------------------------------------------


@dataclass(frozen=True)
class Tile:
    """A way into a page, and the one figure that says whether it needs opening."""

    title: str
    href: str
    value: str
    detail: str = ""
    # "", "warn" or "urgent": the tile's edge colour, beside its words.
    state: str = ""


def _tiles(doc: Document, today: date) -> list[Tile]:
    attention = calc.attention(doc, today)
    recent = calc.recent_movements(doc, today)
    if attention.items:
        first = attention.items[0]
        today_tile = Tile(
            "Today",
            "/today",
            f"{calc.plural(len(attention.items), 'thing')} to look at",
            first.title
            if len(attention.items) == 1
            else f"{first.title}, and {len(attention.items) - 1} more",
            "urgent" if any(i.urgent for i in attention.items) else "warn",
        )
    else:
        today_tile = Tile(
            "Today",
            "/today",
            "All clear",
            f"{calc.plural(len(recent), 'movement')} in the last 7 days"
            if recent
            else "Nothing moved in the last 7 days",
        )

    month = calc.current_month(today)
    payday = calc.household_payday(today)
    run = doc.payday_run_for(month)
    waiting = calc.payday_waiting(doc, today)
    if not calc.payday_pots(doc):
        payday_tile = Tile("Payday", "/payday", "No pots to top up")
    elif waiting is not None and waiting < today.replace(day=1):
        payday_tile = Tile(
            "Payday",
            "/payday",
            "Not yet run",
            f"{format_money(calc.pots_monthly_total(doc))} to top up for {waiting:%B}",
            "urgent",
        )
    elif run is not None:
        payday_tile = Tile("Payday", "/payday", f"Done for {today:%B}", f"run {run.run_on:%-d %b}")
    elif today < payday:
        payday_tile = Tile(
            "Payday",
            "/payday",
            f"Due {payday:%-d %b}",
            f"{format_money(calc.pots_monthly_total(doc))} to top up",
        )
    else:
        late = (today - payday).days >= 1
        payday_tile = Tile(
            "Payday",
            "/payday",
            "Not yet run",
            f"{format_money(calc.pots_monthly_total(doc))} to top up",
            "urgent" if late else "warn",
        )

    balances = calc.pot_balances(doc, today)
    held = calc.held_pots(doc, today)
    overdrawn = [p for p in held if not p.archived and balances[p.id] < 0]
    state = (
        f"{calc.plural(len(overdrawn), 'pot')} overdrawn"
        if overdrawn
        else f"across {calc.plural(len(held), 'pot')}"
    )
    if coming := calc.coming_text(calc.all_still_to_come(doc, today)):
        state += f" \u00b7 {coming}"
    savings_tile = Tile(
        "Savings",
        "/pots",
        format_money(calc.pots_total(doc, today)),
        state,
        "urgent" if overdrawn else "",
    )

    summary = calc.summary(doc)
    money_tile = Tile(
        "In / Out",
        "/monthly",
        format_money(summary.spare),
        "spare a month" if summary.spare >= 0 else "a month more out than in",
        "urgent" if summary.spare < 0 else "",
    )

    # A due renewal is named first, so the tile's colour and words agree.
    due = calc.due_renewals(doc, today)
    upcoming = calc.next_renewal(doc, today)
    if due:
        renewal = due[0]
        days = calc.days_until(renewal, today) or 0
        when = (
            f"expired {calc.plural(-days, 'day')} ago"
            if days < 0
            else "today"
            if days == 0
            else f"in {calc.plural(days, 'day')}"
        )
        renewal_tile = Tile(
            "Renewals", "/renewals", renewal.kind, when, "urgent" if days <= 14 else "warn"
        )
    elif upcoming is not None:
        renewal, days = upcoming
        renewal_tile = Tile("Renewals", "/renewals", renewal.kind, f"in {calc.plural(days, 'day')}")
    else:
        renewal_tile = Tile(
            "Renewals",
            "/renewals",
            calc.plural(len(calc.live_renewals(doc)), "renewal"),
            "none coming up",
        )

    # A warning is named first, as on the Renewals tile.
    short = next((i for i in attention.items if i.debt), None)
    debt_monthly = summary.parts["debt"]
    if short is not None:
        debt_tile = Tile(
            "Debt", "/debt", short.title, short.detail, "urgent" if short.urgent else "warn"
        )
    else:
        debt_tile = Tile(
            "Debt",
            "/debt",
            format_money(debt_monthly),
            "a month"
            if debt_monthly
            else "no monthly payments"
            if calc.debts(doc, today)
            else "nothing tracked yet",
        )

    stale = calc.stale_wealth(doc, today) is not None
    accounts = calc.live_accounts(doc)
    wealth_tile = Tile(
        "Pensions",
        "/wealth",
        format_money(calc.wealth_total(doc)) if accounts else "None yet",
        "figures out of date" if stale else calc.plural(len(accounts), "account"),
        "warn" if stale else "",
    )

    flows = calc.monthly_flows(doc, today)
    saved = sum(f.net for f in flows)
    insights_tile = Tile(
        "Insights",
        "/insights",
        format_money(saved),
        "saved over 12 months" if saved >= 0 else "more spent than saved, 12 months",
    )

    return [
        today_tile,
        payday_tile,
        savings_tile,
        money_tile,
        renewal_tile,
        debt_tile,
        wealth_tile,
        insights_tile,
    ]


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request) -> Any:
    """Home: a tile for each area, each saying whether it needs opening."""
    doc, _generation = store.load()
    today = _today()
    return templates.TemplateResponse(
        request, "home.html", {"today": today, "tiles": _tiles(doc, today)}
    )


@router.get("/today", response_class=HTMLResponse, include_in_schema=False)
def today_page(request: Request) -> Any:
    """What needs attention, and what moved this week."""
    doc, _generation = store.load()
    today = _today()
    return templates.TemplateResponse(
        request,
        "today.html",
        {
            "doc": doc,
            "pots": len(calc.held_pots(doc, today)),
            "renewals": len(calc.live_renewals(doc)),
            "accounts": len(calc.live_accounts(doc)),
            "today": today,
            "attention": calc.attention(doc, today),
            "recent": calc.recent_movements(doc, today),
        },
    )


# --- payday -------------------------------------------------------------------


@dataclass(frozen=True)
class TopUp:
    """One pot's row on the payday form."""

    pot: Pot
    balance: int
    value: str
    # What the run being replaced recorded, when the box no longer says it.
    recorded: str = ""
    coming: calc.Coming | None = None


def _top_up_total(rows: list[TopUp]) -> int | None:
    """What the boxes add up to, or None while one can't be recorded."""
    try:
        return sum(forms.amount_out(r.value, r.pot.name) for r in rows if r.value.strip())
    except InvalidInput:
        return None


def _seen(run: PaydayRun | None) -> str:
    """Which payday's figures a page was showing: its id, entry count and last entry."""
    return ".".join([run.id, str(len(run.entry_ids)), *run.entry_ids[-1:]]) if run else ""


def _opened(doc: Document, post: PaydayPost) -> PaydayRun | None:
    """The payday the page was showing, wherever it is now: a correction keeps its id."""
    run_id = post.posted.get("seen", "").partition(".")[0]
    return next((r for r in doc.payday_runs if r.id == run_id), None)


def _opening_month(doc: Document, today: date) -> str:
    """The month the payday page opens on: one that was missed, else this one."""
    return calc.current_month(calc.payday_waiting(doc, today) or today)


def _payday_address(request: Request, doc: Document, month: str, today: date) -> str:
    """The payday page opened on `month`."""
    if month == _opening_month(doc, today):
        return f"/payday{_from(request)}"
    on = today.isoformat() if month == calc.current_month(today) else f"{month}-28"
    return f"/payday?on={on}{_from(request).replace('?', '&')}"


def _paid_month(doc: Document, post: PaydayPost, on: date) -> str | None:
    """The month a payday dated `on` is for, or None when the person has to say.

    The one the page named counts. A date early in the month after it is that
    payday done late, unless its month was already done on time.
    """
    own = calc.current_month(on)
    named = _known_month(post.posted.get("month", ""))
    if named in ("", own):
        return own
    follows = calc.current_month(calc.month_starts(on, 2)[0]) == named
    if follows and on < calc.household_payday(on):
        run = doc.payday_run_for(named)
        if _opened(doc, post) in (None, run) and (
            run is None or calc.current_month(run.run_on) == own
        ):
            return named
    return None


def _names_year(post: PaydayPost, month: str) -> bool:
    """Whether to say a month's year: once its page has, or when it is far from now."""
    far = _months_apart(month, calc.current_month(_today())) > 10
    return far or bool(post.posted.get("years"))


def _already_paid(run: PaydayRun) -> InvalidInput:
    return InvalidInput(
        f"Not recorded yet: {_month_name(run.month, year=True)} already has a payday."
        " Check its figures below first.",
        status.HTTP_409_CONFLICT,
    )


WHICH_MONTH = "month"  # the refusal that asks, whose page is headed with the date's month


def _ask_which_month(doc: Document, post: PaydayPost, on: date) -> InvalidInput:
    own, page_month = calc.current_month(on), _known_month(post.posted["month"])
    run = doc.payday_run_for(page_month)
    if run is not None and _opened(doc, post) is not run:
        return _already_paid(run)
    years = own[:4] != page_month[:4]
    named, dated = (_month_name(m, years) for m in (page_month, own))
    if doc.payday_run_for(own):
        choice = f"{dated} already has a payday. Check its figures below first."
    elif _opened(doc, post):
        choice = f"Move the payday recorded to {dated}, or record a separate one?"
    else:
        choice = f"Record it as {dated}'s?"
    wrong = " That looks like the wrong year or month." * (_months_apart(own, page_month) > 2)
    return InvalidInput(
        f"Not recorded yet: this page was for {named}, but {on:%-d %b %Y} is another month."
        f"{wrong} {choice}",
        status.HTTP_409_CONFLICT,
        WHICH_MONTH,
    )


def _shown_month(doc: Document, post: PaydayPost, today: date, *, asking: bool = False) -> str:
    """The month to head the page with: the one it was posted with, the date's when
    `asking` about that, or the one a page just opened starts on."""
    named = _known_month(post.posted.get("month", ""))
    if named and not asking:
        return named
    try:
        return calc.current_month(forms.recorded_day(post.posted.get("on", ""), today))
    except InvalidInput:
        if opened := _opened(doc, post):
            return opened.month
        return calc.current_month(today) if post.posted else _opening_month(doc, today)


@router.get("/payday", response_class=HTMLResponse, include_in_schema=False)
def payday_form(request: Request, on: str = "") -> Any:
    """The payday page, for `on`'s month, a missed one or this one, showing anything
    typed but not saved."""
    doc, _generation = store.load()
    today = _today()
    refusal: forms.Refusal | None = getattr(request.state, "refusal", None)
    asking = refusal is not None and refusal.part == WHICH_MONTH
    post: PaydayPost = getattr(request.state, "payday", None) or PaydayPost({})

    # The payday being corrected: in the month typed, else the one the page showed.
    opened = _opened(doc, post)
    if on:
        month = calc.current_month(forms.recorded_day(on, today))
    else:
        month = _shown_month(doc, post, today, asking=asking)
    existing = doc.payday_run_for(month)
    run = existing or opened
    recorded = calc.run_amounts(doc, run) if run else {}
    # The month being asked about, or moved from.
    leaving = _known_month(post.posted.get("month", "")) if asking else ""
    years = _names_year(post, month) or any(
        m and m[:4] != month[:4] for m in (leaving, run.month if run else "")
    )

    loaded = {"on": (run.run_on if run else today).isoformat()}
    # A run's own pots too: replacing it deletes every one of its entries.
    pots = calc.payday_pots(doc)
    pots += [p for p in doc.pots if p.id in recorded and p not in pots]
    for pot in pots:
        # A run with nothing in it opens on the usual amounts: nothing says why it's empty.
        usual = recorded.get(pot.id) if recorded else pot.monthly_pence
        loaded[f"amount_{pot.id}"] = "" if usual is None else format_pounds(usual)
    for line in doc.income:
        loaded[f"funds_{line.id}"] = "1" if line.funds_payday else ""
    for transfer in doc.transfers:
        loaded[f"label_{transfer.id}"] = transfer.label
        loaded[f"note_{transfer.id}"] = transfer.note
        loaded[f"transfer_{transfer.id}"] = (
            "" if transfer.amount_pence is None else format_pounds(transfer.amount_pence)
        )

    boxes = loaded | {k: v for k in post.posted if (v := post.typed(k)) is not None}
    if run is None or post.posted.get("seen") == _seen(run):
        # Unchanged, so its boxes stay; otherwise only what was typed stays.
        boxes |= post.top_ups().posted
    if existing is None:
        boxes["on"] = post.posted.get("on", on or loaded["on"])
    # While last month's payday is missed, its page and this month's lead to each other.
    this_month, opening = calc.current_month(today), _opening_month(doc, today)
    other = {this_month: opening, opening: this_month}.get(month, month)
    earlier = max(
        (r for r in doc.payday_runs if r.month < month), key=lambda r: r.month, default=None
    )
    tiles = []
    if earlier:
        total = sum(calc.run_amounts(doc, earlier).values())
        tiles.append(
            Tile(
                "Earlier payday",
                _payday_address(request, doc, earlier.month, today),
                _month_name(earlier.month),
                f"{format_money(total)} on {earlier.run_on:%-d %b}",
            )
        )
    balances, coming = calc.pot_balances(doc, today), calc.still_to_come(doc, today)
    rows = []
    for pot in pots:
        name = f"amount_{pot.id}"
        changed = run is not None and boxes[name] != loaded[name]
        was = format_money(recorded[pot.id]) if pot.id in recorded else "nothing"
        said = was if changed else ""
        rows.append(TopUp(pot, balances[pot.id], boxes[name], said, coming.get(pot.id)))

    # As the boxes say; the pots' figure and what is left are None while they can't be saved.
    top_ups = _top_up_total(rows)
    planned = doc.model_copy(deep=True)
    remainder: int | None
    try:
        _save_settings(planned, post, _once_of(post))
        remainder = None if top_ups is None else calc.payday_remainder(planned, top_ups)
    except InvalidInput:
        remainder = None
    transfers = [
        (t, top_ups if t.tracks_pots else calc.transfer_amount(planned, t.id))
        for t in doc.transfers
    ]
    return templates.TemplateResponse(
        request,
        "payday.html",
        {
            "doc": doc,
            "month": month,
            "years": years,
            "missed": opening if other != month else "",
            "other": other,
            "tiles": tiles,
            "other_href": _payday_address(request, doc, other, today),
            "way_back": _way_back(request, "/", "Home"),
            "query": _from(request),
            "refusal": refusal,
            "asking": asking,
            "kept": getattr(request.state, "kept", None),
            "boxes": boxes,
            "loaded": json.dumps(loaded),
            "rows": rows,
            "existing": existing,
            "recorded": recorded,
            "moving": None if existing else run,
            "seen": _seen(run),
            "top_up_total": top_ups,
            "income": [(line, line.funds_payday) for line in planned.income if line.active],
            "payday_income": calc.payday_income(planned),
            "transfers": transfers,
            "remainder": remainder,
            # Only the last remainder step, or it would be claimed twice.
            "remainder_id": next(
                (t.id for t, amount in reversed(transfers) if amount is None and not t.tracks_pots),
                None,
            ),
        },
    )


def _save_settings(doc: Document, post: PaydayPost, once: Once) -> None:
    """Everything on the payday page but the payday itself, which every button saves.

    A blank label is refused, a blank note clears it, and a blank amount is
    the remainder.
    """
    for line in doc.income:
        on = post.switched(line.id)
        if on is not None:
            line.set_funds_payday(on)

    with forms.part("transfers"):
        for transfer in doc.transfers:
            label = post.typed(f"label_{transfer.id}")
            if label is not None:
                named = forms.name(label, "A transfer")
                transfer.label = _text(named, "name", TRANSFER_LABEL_MAX)
            note = post.typed(f"note_{transfer.id}")
            if note is not None:
                transfer.note = _text(note, "note", TRANSFER_NOTE_MAX)
            raw = post.typed(f"transfer_{transfer.id}")
            if raw is not None and not transfer.tracks_pots:
                transfer.amount_pence = _transfer_amount(raw, transfer.label)

    if post.adds_transfer:
        with forms.part("add"):
            _add_transfer(doc, post.posted, once)


def _once_of(post: PaydayPost) -> Once:
    """The add form's id, which only a post that adds a transfer has used."""
    if not post.adds_transfer:
        return Once("", "")
    return Once(post.posted.get("once", ""), post.posted.get("again", ""))


def _transfer_amount(raw: str, label: str) -> int | None:
    """Blank is the remainder."""
    return forms.amount_out(raw, label) if raw.strip() else None


def _add_transfer(doc: Document, posted: Mapping[str, str], once: Once) -> None:
    label = forms.name(posted.get("label", ""), "A transfer")
    added = Transfer(
        label=_text(label, "name", TRANSFER_LABEL_MAX),
        amount_pence=_transfer_amount(posted.get("amount", ""), label),
        note=_text(posted.get("note", ""), "note", TRANSFER_NOTE_MAX),
    )
    _add_once(doc.transfers, added, once)


def _save_page(
    request: Request,
    post: PaydayPost,
    change: Callable[[Document], None] = lambda doc: None,
    code: str = "saved",
) -> Any:
    """Make a change with everything else on the payday page, and go back to it, with
    unrecorded top-ups still in their boxes (not the URL)."""
    once = _once_of(post)

    def save(doc: Document) -> Document:
        change(doc)
        _save_settings(doc, post, once)
        return doc

    _apply(save)
    if code == "saved" and once.repeated:
        code = "again_transfer"
    doc, _generation = store.load()
    today = _today()
    month = _shown_month(doc, post, today)
    years = _names_year(post, month)
    if not post.has_top_ups:
        about = month + _WITH_YEAR * years
        return _done(request, _payday_address(request, doc, month, today), code, 0, about, once)
    request.state.payday = post.top_ups()
    text = _NOTICES[code].format(month=_month_name(month, years))
    request.state.kept = Notice(
        f"{text}. The top-ups you typed are still here, not recorded.", once=once.page
    )
    return payday_form(request)


def _run_to_replace(
    doc: Document, post: PaydayPost, existing: PaydayRun | None, on: date
) -> PaydayRun | None:
    """The recorded payday this one replaces, or None for a new one.

    Replaced rather than appended, or two runs in a month would double every
    balance. Refuses rather than guess when the page showed other figures.
    """
    run = existing or _opened(doc, post)
    if run is None:
        return None
    if existing is None and post.posted.get("as") != "move":
        raise InvalidInput(
            f"Not recorded yet: these are {_month_name(run.month, on.year != int(run.month[:4]))}'s"
            f" figures. Move that payday"
            f" to {on:%-d %b %Y}, or record a separate one?",
            status.HTTP_409_CONFLICT,
        )
    if post.posted.get("seen") != _seen(run):
        raise _already_paid(run)
    return run


@router.post("/payday/run", include_in_schema=False)
async def payday_run(request: Request) -> Any:
    """Top up every pot, in one write, with the amounts the form posted."""
    post = PaydayPost.read(await forms.posted(request))
    on = forms.recorded_day(post.posted.get("on", ""), _today())
    month, once = "", _once_of(post)

    def change(doc: Document) -> Document:
        nonlocal month
        paid_month = _paid_month(doc, post, on)
        if paid_month is None:
            raise _ask_which_month(doc, post, on)
        month = paid_month
        spoken = _month_name(month, _names_year(post, month))
        try:
            _save_settings(doc, post, once)
        except InvalidInput as exc:
            message = f"{spoken}'s payday not recorded. {exc}"
            raise InvalidInput(message, exc.status_code, exc.part) from exc
        amounts: dict[str, int] = {}
        blank = True
        for pot in doc.pots:
            raw = post.posted.get(f"amount_{pot.id}", "").strip()
            if not raw:
                continue  # cleared: this pot sits this month out
            blank = False
            # A negative top-up would shrink the pot while called a contribution.
            amount = forms.amount_out(raw, f"{pot.name}'s top-up")
            if amount:
                amounts[pot.id] = amount
        if blank:
            raise InvalidInput("Every box is blank. Type 0 in one if nothing was put in.")

        existing = doc.payday_run_for(month)
        if (
            existing is not None
            and _opened(doc, post) in (None, existing)
            and existing.run_on == on
            and calc.run_amounts(doc, existing) == amounts
        ):
            return doc  # a double tap
        run = _run_to_replace(doc, post, existing, on)

        # A pot archived since the page was opened is refused, not silently left out.
        recorded = calc.run_amounts(doc, run) if run else {}
        topped_up = calc.payday_pots(doc)
        for pot in doc.pots:
            most = recorded.get(pot.id, 0)
            if pot not in topped_up and amounts.get(pot.id, 0) > most:
                keeps = f"it can keep the {format_money(most)} recorded" if most else "leave it out"
                raise InvalidInput(
                    f"{spoken}'s payday not recorded. {pot.name} isn't topped up"
                    f" on payday any more: {keeps}."
                )

        if run is None:
            run = PaydayRun(month=month, run_on=on)
            doc.payday_runs.append(run)
        replaced = set(run.entry_ids)
        entries = [
            PotEntry(
                pot_id=pot_id,
                on=on,
                amount_pence=amount,
                kind="payday",
                note=f"Payday {month}",
            )
            for pot_id, amount in amounts.items()
        ]
        doc.pot_entries = [e for e in doc.pot_entries if e.id not in replaced] + entries
        run.month, run.run_on, run.entry_ids = month, on, [e.id for e in entries]
        return doc

    _apply(change)
    logger.info("payday run recorded for %s", month)
    about = month + _WITH_YEAR * _names_year(post, month)
    return _done(request, _way_back(request, "/pots", "")[0], "payday", 0, about, once)


@router.post("/payday/runs/{run_id}/delete", include_in_schema=False)
async def payday_remove(request: Request, run_id: str) -> Any:
    """Take a payday back out: the run and the entries it still names, nothing else."""
    post = PaydayPost.read(await forms.posted(request))

    def take_out(doc: Document) -> None:
        run = next((r for r in doc.payday_runs if r.id == run_id), None)
        if run is None:
            return  # a second tap
        if post.posted.get("seen") != _seen(run):
            raise InvalidInput(
                "Not removed: this payday was changed after the page was opened. Check its"
                " figures below first.",
                status.HTTP_409_CONFLICT,
            )
        doc.pot_entries = [e for e in doc.pot_entries if e.id not in run.entry_ids]
        doc.payday_runs.remove(run)

    return _save_page(request, post, take_out, "removed")


@router.post("/payday/income", include_in_schema=False)
@router.post("/payday/transfers", include_in_schema=False)
async def payday_settings_save(request: Request) -> Any:
    """Save the money-in switches and the transfers, in one write."""
    post = PaydayPost.read(await forms.posted(request))
    return _save_page(request, post)


@router.post("/payday/transfers/add", include_in_schema=False)
async def payday_transfer_add(request: Request) -> Any:
    post = PaydayPost.read(await forms.posted(request))
    with forms.part("add"):
        forms.name(post.posted.get("label", ""), "A transfer")
    return _save_page(request, post)


@router.post("/payday/transfers/{transfer_id}/delete", include_in_schema=False)
async def payday_transfer_delete(request: Request, transfer_id: str) -> Any:
    post = PaydayPost.read(await forms.posted(request))

    def remove(doc: Document) -> None:
        doc.transfers = [t for t in doc.transfers if t.id != transfer_id]

    return _save_page(request, post, remove)


# --- pots ---------------------------------------------------------------------


def _transfer_names(doc: Document) -> dict[str, str]:
    """The other pot's name, for each side of a transfer."""
    names = {p.id: p.name or "Unnamed pot" for p in doc.pots}
    return {
        entry_id: names.get(other.pot_id, "Deleted pot")
        for entry_id, other in calc.transfer_partners(doc).items()
    }


def _pot_name(pot: Pot) -> str:
    return pot.name or "Unnamed pot"


def _savings_tile(pot: Pot, balance: int, coming: calc.Coming | None, topped_up: bool) -> Tile:
    details = [f"{format_money(pot.monthly_pence)} a month" if topped_up else "not topped up"]
    if coming:
        details.insert(0, calc.coming_text(coming))
    if balance < 0:
        details.append("overdrawn")
    if pot.archived:
        details.append("archived")
    if pot.purpose != "savings":
        details.append(pot.purpose)
    return Tile(
        _pot_name(pot),
        f"/pots/{pot.id}",
        format_money(balance),
        " \u00b7 ".join(details),
        "urgent" if balance < 0 and not pot.archived else "",
    )


@router.get("/pots", response_class=HTMLResponse, include_in_schema=False)
def pots_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    coming = calc.still_to_come(doc, today)
    balances = calc.pot_balances(doc, today)
    topped_up = calc.payday_pots(doc)
    held = sorted(calc.held_pots(doc, today), key=lambda p: balances[p.id], reverse=True)
    tiles = [_savings_tile(p, balances[p.id], coming.get(p.id), p in topped_up) for p in held]
    if months := [m for m in calc.pots_ledger_months(doc, today) if not m.to_come]:
        newest = months[0]
        tiles.append(
            Tile(
                "By month",
                "/pots/months",
                format_money(newest.net),
                f"net in {newest.month:%B %Y}",
            )
        )
    tiles.append(
        Tile(
            "New pot",
            "/pots/add",
            "+ Add a pot",
            calc.plural(len(held), "pot") if held else "None yet",
        )
    )
    if empty := len(doc.pots) - len(held):
        tiles.append(Tile("Archived", "/pots/archived", calc.plural(empty, "pot"), "empty"))
    return templates.TemplateResponse(
        request,
        "pots.html",
        {
            "doc": doc,
            "tiles": tiles,
            "held": len(held),
            "pots_total": calc.pots_total(doc, today),
            "coming": calc.all_still_to_come(doc, today),
            "monthly_total": calc.pots_monthly_total(doc),
        },
    )


_SAVINGS = ("/pots", "Savings")


@dataclass(frozen=True)
class ArchivedRow:
    """One archived thing: its name, its page and a figure to know it by."""

    name: str
    href: str
    value: str
    detail: str = ""


def _archived_view(
    request: Request, doc: Document, section: tuple[str, str], rows: list[ArchivedRow]
) -> Any:
    """A section's archived page, which leads back to the section."""
    return templates.TemplateResponse(
        request, "archived.html", {"doc": doc, "way_back": section, "rows": rows}
    )


@router.get("/pots/months", response_class=HTMLResponse, include_in_schema=False)
def pots_months_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    return templates.TemplateResponse(
        request,
        "pots_months.html",
        {
            "doc": doc,
            "way_back": _SAVINGS,
            "months": calc.pots_ledger_months(doc, today),
            "pot_names": {p.id: p.name for p in doc.pots},
            "transfers": _transfer_names(doc),
        },
    )


@router.get("/pots/add", response_class=HTMLResponse, include_in_schema=False)
def pot_add_page(request: Request) -> Any:
    doc, _generation = store.load()
    return templates.TemplateResponse(request, "pots_add.html", {"doc": doc, "way_back": _SAVINGS})


@router.get("/pots/archived", response_class=HTMLResponse, include_in_schema=False)
def pots_archived_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    held = calc.held_pots(doc, today)
    balances = calc.pot_balances(doc, today)
    rows = [
        ArchivedRow(_pot_name(p), f"/pots/{p.id}", format_money(balances[p.id]))
        for p in doc.pots
        if p not in held
    ]
    return _archived_view(request, doc, _SAVINGS, rows)


def _destinations(doc: Document, pot: Pot) -> list[Pot]:
    return [p for p in doc.pots if p.id != pot.id and not p.archived]


def _not_free(pot: Pot, movable: calc.Movable, value: int, when: date) -> str:
    """Why a transfer is more than the pot can spare."""
    today = _today()
    holds = "holds" if when == today else "will hold" if when > today else "held"
    by = "" if when == today else f" on {when:%-d %b %Y}"
    start = f"{pot.name} {holds} {format_money(movable.held)}{by}"
    entry = movable.shorted(value)
    if entry is None or movable.held <= movable.free:
        return f"{start}, less than that."
    note = f" ({entry.note})" if entry.note else ""
    leaves = "is booked to leave" if entry.on > today else "left"
    free = f"{format_money(movable.free)} is" if movable.free else "Nothing is"
    return (
        f"{start}, but {format_money(-entry.amount_pence)}{note} {leaves} on"
        f" {entry.on:%-d %b %Y}. {free} free to move."
    )


def _pot_tiles(doc: Document, pot: Pot, today: date, query: str) -> list[Tile]:
    base = f"/pots/{pot.id}"
    balance = calc.pot_balance(doc, pot.id, today)
    entries = doc.entries_for(pot.id)
    tiles = []
    if not pot.archived:
        this = next(
            (
                m
                for m in calc.ledger_months(entries, today)
                if m.month == today.replace(day=1) and not m.to_come
            ),
            None,
        )
        state = f"nothing yet in {today:%B}"
        if this and this.paid_out:
            state = f"{format_money(-this.paid_out)} spent in {today:%B}"
        elif this and this.paid_in:
            state = f"{format_money(this.paid_in)} added in {today:%B}"
        tiles.append(Tile("Record", f"{base}/entry{query}", "Spend or add", state))
    if _destinations(doc, pot) and (not pot.archived or balance > 0):
        free = calc.movable(doc, pot.id, today).free
        state = f"{format_money(free)} to move" if free else "nothing to move"
        tiles.append(Tile("Transfer", f"{base}/transfer{query}", "Move money", state))
    value, detail = "Nothing yet", ""
    if entries:
        last = next((e for e in entries if calc.counts(e, today)), entries[0])
        value = format_money(last.amount_pence)
        what = "Transfer" if last.transfer_id else _entry_note(last) or _ENTRY_KINDS[last.kind]
        detail = f"{last.on:%-d %b} \u00b7 {what}"
    tiles.append(Tile("Ledger", f"{base}/ledger{query}", value, detail))
    tiles.append(
        Tile(
            "Edit pot",
            f"{base}/edit{query}",
            "Change details",
            " \u00b7 ".join(
                [
                    f"{format_money(pot.monthly_pence)} a month"
                    if pot in calc.payday_pots(doc)
                    else "not topped up",
                    "archived" if pot.archived else pot.purpose,
                ]
            ),
        )
    )
    return tiles


def _pot_view(request: Request, pot_id: str, template: str, **context: Any) -> Any:
    """A pot's page or one of its sub-pages, which lead back to the pot."""
    doc, _generation = store.load()
    pot = doc.pot(pot_id)
    if pot is None:
        return _back("/pots")
    query = _from(request)
    today = _today()
    links = calc.linked_pots(doc, today)
    return templates.TemplateResponse(
        request,
        template,
        {
            "doc": doc,
            "pot": pot,
            "today": today,
            "way_back": (f"/pots/{pot.id}{query}", _pot_name(pot)),
            "query": query,
            "balance": calc.pot_balance(doc, pot.id, today),
            "coming": calc.still_to_come(doc, today).get(pot.id),
            "is_debt": calc.pot_part(pot) == "debt",
            "topped_up": pot in calc.payday_pots(doc),
            "linked_line": next((x for x in doc.outgoings if links.get(x.id) == pot), None),
            "tiles": _pot_tiles(doc, pot, today, query),
            **context,
        },
    )


@router.get("/pots/{pot_id}", response_class=HTMLResponse, include_in_schema=False)
def pot_page(request: Request, pot_id: str) -> Any:
    """A pot: its figures, and a tile for each thing to do with it."""
    return _pot_view(request, pot_id, "pot.html", way_back=_way_back(request, "/pots", "Savings"))


@router.get("/pots/{pot_id}/entry", response_class=HTMLResponse, include_in_schema=False)
def pot_record_page(request: Request, pot_id: str) -> Any:
    return _pot_view(request, pot_id, "pot_record.html")


@router.get("/pots/{pot_id}/transfer", response_class=HTMLResponse, include_in_schema=False)
def pot_transfer_page(request: Request, pot_id: str) -> Any:
    doc, _generation = store.load()
    pot = doc.pot(pot_id)
    destinations = _destinations(doc, pot) if pot else []
    if pot is None:
        return _back("/pots")
    if not destinations:
        return _done(request, f"/pots/{pot.id}{_from(request)}", "nowhere")
    return _pot_view(request, pot_id, "pot_transfer.html", destinations=destinations)


@router.get("/pots/{pot_id}/ledger", response_class=HTMLResponse, include_in_schema=False)
def pot_ledger_page(request: Request, pot_id: str, month: str = "") -> Any:
    """A pot's ledger by month; `month=YYYY-MM` opens that month instead."""
    doc, _generation = store.load()
    months = calc.ledger_months(doc.entries_for(pot_id), _today())
    keys = {m.month.strftime("%Y-%m") for m in months}
    return _pot_view(
        request,
        pot_id,
        "pot_ledger.html",
        months=months,
        open_month=month if month in keys else "",
        transfers=_transfer_names(doc),
    )


@router.get("/pots/{pot_id}/edit", response_class=HTMLResponse, include_in_schema=False)
def pot_edit_page(request: Request, pot_id: str) -> Any:
    doc, _generation = store.load()
    pot = doc.pot(pot_id)
    boxes = _pot_boxes(pot) if pot else {}
    return _pot_view(request, pot_id, "pot_edit.html", boxes=boxes)


def _pounds_or_blank(pence: int | None) -> str:
    return "" if pence is None else format_pounds(pence)


def _tick(on: object) -> str:
    return "1" if on else ""


def _debt_boxes(item: Line | Pot) -> dict[str, str]:
    return {
        "owed": _pounds_or_blank(item.owed_pence),
        "ends_on": item.ends_on.isoformat() if item.ends_on else "",
        "paid_off": _tick(item.paid_off),
    }


def _pot_boxes(pot: Pot) -> dict[str, str]:
    """A pot's edit page, as stored now. What was typed is told from it (`forms.merged`)."""
    return {
        "name": pot.name,
        "monthly": format_pounds(pot.monthly_pence),
        "counts": _tick(pot.counts_toward_payday),
        "archived": _tick(pot.archived),
        "purpose": pot.purpose,
        **_debt_boxes(pot),
    }


@router.post("/pots/add", include_in_schema=False)
def pot_add(
    request: Request,
    once: AddedOnce,
    name: str = Form(default=""),
    monthly: str = Form(default=""),
    purpose: str = Form(default="savings"),
) -> Any:
    chosen = _purpose(purpose)
    title = forms.name(name, "A pot")
    pence = forms.amount_out(monthly, "A monthly amount") if monthly.strip() else 0

    def change(doc: Document) -> Document:
        pot = Pot(name=title, monthly_pence=pence)
        pot.set_purpose(chosen)
        _add_once(doc.pots, pot, once)
        return doc

    _apply(change)
    return _done(request, "/pots", "added", once=once)


def _debt_terms(posted: Mapping[str, str]) -> dict[str, int | date | None]:
    """The debt fields posted; one absent from the page keeps what is stored."""
    terms: dict[str, int | date | None] = {}
    # An unticked box posts nothing, so the page says it had one.
    if "has_paid_off" in posted:
        terms["paid_off"] = True if "paid_off" in posted else None
    if "owed" in posted:
        terms["owed_pence"] = forms.owed(posted["owed"])
    if "ends_on" in posted:
        terms["ends_on"] = forms.optional_day(posted["ends_on"])
    return terms


# The whole form: `Form` reads an emptied box as a missing one.
Posted = Annotated[dict[str, str], Depends(forms.posted)]


# Only on a debt's page.
_DEBT_ONLY = {"owed", "ends_on", "left_now", "pot_id"}


def _unusable_on_pot(
    doc: Document, pot: Pot, posted: Mapping[str, str], touched: set[str], today: date
) -> tuple[set[str], str]:
    """The debt boxes typed that saving would leave stored but unused, and why."""
    typed = forms.holding(posted, touched & {*_DEBT_ONLY, "paid_off"})
    links = calc.linked_pots(doc, today)
    line = next((x for x in doc.outgoings if links.get(x.id) == pot), None)
    after = pot.model_copy()
    if "name" in touched:
        after.name = posted["name"].strip()
    if "purpose" in touched:
        after.set_purpose(_purpose(posted["purpose"]))
    if calc.pot_part(after) != "debt":
        return typed, (
            f"{_pot_name(pot)} isn't a debt pot. Choose Debt to save {forms.labels(typed)}, or"
            " put that back as it was."
        )
    if line:
        return typed, (
            f"{_pot_name(pot)} is linked to {line.name or 'a money-out line'} now, whose own"
            f" figures are used. Change {forms.labels(typed)} there."
        )
    return set(), ""


@router.post("/pots/{pot_id}/edit", include_in_schema=False)
def pot_edit(request: Request, pot_id: str, posted: Posted) -> Any:
    stored = ""

    def change(doc: Document) -> Document:
        nonlocal stored
        pot = doc.pot(pot_id)
        if pot is None:
            raise InvalidInput("That pot no longer exists.", status.HTTP_404_NOT_FOUND)
        today = _today()
        boxes = _pot_boxes(pot)
        unusable, why = _unusable_on_pot(doc, pot, posted, forms.changed(posted, boxes), today)
        typed = forms.merged(posted, boxes, unusable=unusable, why=why)
        # Absent from a page older than the field: keep what is stored.
        chosen = _purpose(typed["purpose"]) if typed.get("purpose") else None
        title = forms.name(typed.get("name", ""), "A pot")
        pence = forms.amount_out(typed.get("monthly", ""), "A monthly amount")
        terms = _debt_terms(typed)
        archived = bool(typed.get("archived"))
        balance = calc.pot_balance(doc, pot_id, today)
        if archived and not pot.archived and balance:
            why = (
                f"still holds {format_money(balance)}. Empty it"
                if balance > 0
                else f"is overdrawn by {format_money(-balance)}. Put that back"
            )
            raise InvalidInput(f"{title} {why} first, then archive it.")
        if archived and not pot.archived and pot_id in calc.still_to_come(doc, today):
            raise InvalidInput(
                f"{title} has entries still to come. Delete them from its ledger first, or"
                " archive it after their dates."
            )
        pot.name = title
        pot.monthly_pence = pence
        pot.counts_toward_payday = bool(typed.get("counts"))
        pot.archived = archived
        for field, value in terms.items():
            setattr(pot, field, value)
        if chosen is not None:
            pot.set_purpose(chosen)
        stored = pot.id
        return doc

    _apply(change)
    return _done(request, _way_back(request, f"/pots/{stored}", "")[0], "saved")


@router.post("/pots/{pot_id}/entry", include_in_schema=False)
def pot_entry(
    request: Request,
    pot_id: str,
    once: AddedOnce,
    amount: str = Form(default=""),
    kind: str = Form(default="deposit"),
    on: str = Form(default=""),
    note: str = Form(default=""),
) -> Any:
    """Record a deposit or a spend. A spend is stored negative whatever sign was typed."""
    value = abs(forms.amount(amount))
    if value == 0:
        raise InvalidInput("An amount of zero records nothing.")
    signed = -value if kind == "spend" else value
    when = forms.recorded_day(on, _today())
    stored = ""

    def change(doc: Document) -> Document:
        nonlocal stored
        pot = doc.pot(pot_id)
        if pot is None:
            raise InvalidInput("That pot no longer exists.", status.HTTP_404_NOT_FOUND)
        stored = pot.id
        entry = PotEntry(
            pot_id=pot.id,
            on=when,
            amount_pence=signed,
            kind="spend" if kind == "spend" else "deposit",
            note=note.strip(),
        )
        _add_once(doc.pot_entries, entry, once)
        return doc

    _apply(change)
    return _done(request, f"/pots/{stored}{_from(request)}", "recorded", value, once=once)


@router.post("/pots/{pot_id}/transfer", include_in_schema=False)
def pot_transfer(
    request: Request,
    pot_id: str,
    once: AddedOnce,
    to: str = Form(default=""),
    amount: str = Form(default=""),
    on: str = Form(default=""),
    note: str = Form(default=""),
) -> Any:
    """Move money between two pots, as one entry in each."""
    value = forms.amount_out(amount, "A transfer")
    if value == 0:
        raise InvalidInput("An amount of zero moves nothing.")
    when = forms.recorded_day(on, _today())
    if not to:
        raise InvalidInput("Pick a pot to move it to.")
    if to == pot_id:
        raise InvalidInput("Pick a different pot to move it to.")
    note = note.strip()
    stored = used = ""

    def change(doc: Document) -> Document:
        nonlocal stored, used
        used = _sent_id(once.page, json.dumps([pot_id, to, value, when.isoformat(), note]))
        sent = [e for e in doc.pot_entries if e.transfer_id == used and e.amount_pence < 0]
        once.added = not sent
        if sent:
            stored = sent[0].pot_id
            return doc
        source, target = doc.pot(pot_id), doc.pot(to)
        if source is None:
            raise InvalidInput("That pot no longer exists.", status.HTTP_404_NOT_FOUND)
        if target is None:
            raise InvalidInput("The pot to move it to no longer exists.")
        if target.archived:
            raise InvalidInput(f"{target.name} is archived.")
        # Dated ahead, it can move what will be there by then.
        movable = calc.movable(doc, pot_id, when)
        if value > movable.free:
            raise InvalidInput(_not_free(source, movable, value, when))
        doc.pot_entries += [
            PotEntry(
                pot_id=pot.id,
                on=when,
                amount_pence=signed,
                kind="adjustment",
                note=note,
                transfer_id=used,
            )
            for pot, signed in ((source, -value), (target, value))
        ]
        stored = source.id
        return doc

    _apply(change)
    # The cookie carries what was saved, read back from the document, never what came in.
    held, _generation = store.load()
    credit = next(
        (e for e in held.pot_entries if e.transfer_id == used and e.amount_pence > 0), None
    )
    where = f"/pots/{stored}{_from(request)}"
    if credit is None:
        return _done(request, where, "saved", once=once)
    return _done(request, where, "moved", credit.amount_pence, credit.pot_id, once)


@router.post("/pots/{pot_id}/entry/{entry_id}/delete", include_in_schema=False)
def pot_entry_delete(
    request: Request, pot_id: str, entry_id: str, month: str = Form(default="")
) -> Any:
    stored: list[str] = []

    def change(doc: Document) -> Document:
        stored[:] = [p.id for p in doc.pots if p.id == pot_id]
        # A transfer goes from both pots, or money appears from nowhere.
        other = calc.transfer_partners(doc).get(entry_id)
        gone = {entry_id, other.id if other else entry_id}
        doc.pot_entries = [e for e in doc.pot_entries if e.id not in gone]
        # So re-running that payday doesn't remove an entry that's gone.
        for run in doc.payday_runs:
            if entry_id in run.entry_ids:
                run.entry_ids = [i for i in run.entry_ids if i != entry_id]
        return doc

    _apply(change)
    if not stored:
        return _back("/pots")
    # Rebuilt from stored and parsed values, since it lands in the Location header.
    reopen = ""
    if _MONTH.fullmatch(month):
        year, number = (int(part) for part in month.split("-"))
        reopen = f"?month={year:04d}-{number:02d}"
    if origin := _origin(request):
        reopen += f"{'&' if reopen else '?'}from={origin}"
    return _done(request, f"/pots/{stored[0]}/ledger{reopen}", "deleted")


# --- insights -----------------------------------------------------------------


@dataclass(frozen=True)
class Share:
    """One part of "where the income goes", with its colour."""

    label: str
    amount_pence: int
    percent: int  # of income, whole percent, for the bar's width and label
    css: str  # the part's colour class
    part: str | None  # its breakdown page under /insights/; None for the fold


# The bar's colours, by part; every other part wears the grey.
_SHARE_CSS = {"debt": "c-debt", "spends": "c-spends", "savings": "c-save", "housing": "c-out"}
_REST_CSS = "c-rest"


def _shares(split: list[calc.IncomeShare]) -> list[Share]:
    return [
        Share(s.label, s.amount_pence, s.percent, _SHARE_CSS.get(s.part or "", _REST_CSS), s.part)
        for s in split
    ]


_INSIGHTS = ("/insights", "Insights")

# A pot's verdicts that are worth opening the trends for.
_WATCH = ("overdrawn", "empty", "running down")


@router.get("/insights", response_class=HTMLResponse, include_in_schema=False)
def insights_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    summary = calc.summary(doc)
    split = calc.income_split(summary)
    trends = calc.pot_health(doc, today)
    watch = sum(h.verdict in _WATCH for h in trends)
    tiles = [
        Tile(
            "Where it goes",
            "/insights/income",
            f"{format_money(summary.income)} a month",
            f"most on {split[0].label}"
            if split
            else "more planned than comes in"
            if summary.spare < 0
            else "",
        ),
        Tile(
            "Savings balance",
            "/insights/balance",
            format_money(calc.monthly_flows(doc, today)[-1].closing),
            "every pot, month by month",
        ),
        Tile(
            "Pot trends",
            "/insights/trends",
            f"{watch} to watch" if watch else "All steady" if trends else "No pots",
            calc.plural(len(trends), "pot"),
            "warn" if watch else "",
        ),
    ]
    return templates.TemplateResponse(request, "insights.html", {"doc": doc, "tiles": tiles})


@router.get("/insights/income", response_class=HTMLResponse, include_in_schema=False)
def insights_income_page(request: Request) -> Any:
    doc, _generation = store.load()
    summary = calc.summary(doc)
    split = calc.income_split(summary)
    return templates.TemplateResponse(
        request,
        "insights_income.html",
        {
            "doc": doc,
            "way_back": _INSIGHTS,
            "summary": summary,
            "split": _shares(split),
            "bar": _shares(calc.income_bar(split, summary.income)),
        },
    )


@router.get("/insights/balance", response_class=HTMLResponse, include_in_schema=False)
def insights_balance_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    flows = calc.monthly_flows(doc, today)
    return templates.TemplateResponse(
        request,
        "insights_balance.html",
        {
            "doc": doc,
            "way_back": _INSIGHTS,
            "flows": flows,
            "coming": calc.all_still_to_come(doc, today),
            "balance_chart": charts.balance_chart(flows),
            "W": charts.WIDTH,
            "H": charts.HEIGHT,
            "LEFT": charts.LEFT,
            "RIGHT": charts.RIGHT,
        },
    )


@router.get("/insights/trends", response_class=HTMLResponse, include_in_schema=False)
def insights_trends_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    return templates.TemplateResponse(
        request,
        "insights_trends.html",
        {
            "doc": doc,
            "way_back": _INSIGHTS,
            "health": calc.pot_health(doc, today),
            "coming": calc.still_to_come(doc, today),
        },
    )


@router.get("/insights/{part}", response_class=HTMLResponse, include_in_schema=False)
def insights_part_page(request: Request, part: str) -> Any:
    """What makes up one part of "where the income goes", read only."""
    if part not in calc.PLAN_PARTS:
        return _back("/insights")
    doc, _generation = store.load()
    items = calc.plan_breakdown(doc, part)
    return templates.TemplateResponse(
        request,
        "breakdown.html",
        {
            "doc": doc,
            "way_back": ("/insights/income", "Where it goes"),
            "title": calc.PART_LABELS[part],
            "part": part,
            "items": items,
            "total": sum(i.amount_pence for i in items),
        },
    )


# --- the monthly picture ------------------------------------------------------


_IN_OUT = ("/monthly", "In / Out")

# Each side's sub-page and its heading.
_SIDES = {"income": ("/monthly/in", "Money in"), "outgoing": ("/monthly/out", "Money out")}


@router.get("/monthly", response_class=HTMLResponse, include_in_schema=False)
def monthly_page(request: Request) -> Any:
    doc, _generation = store.load()
    summary = calc.summary(doc)
    counts = {"income": len(doc.income), "outgoing": len(doc.outgoings)}
    totals = {"income": summary.income, "outgoing": summary.outgoings}
    tiles = [
        Tile(title, path, format_money(totals[side]), calc.plural(counts[side], "line"))
        for side, (path, title) in _SIDES.items()
    ]
    tiles.append(
        Tile("New line", "/monthly/add", "+ Add a line", calc.plural(sum(counts.values()), "line"))
    )
    return templates.TemplateResponse(
        request, "monthly.html", {"doc": doc, "summary": summary, "tiles": tiles}
    )


def _lines_page(request: Request, side: str) -> Any:
    doc, _generation = store.load()
    summary = calc.summary(doc)
    return templates.TemplateResponse(
        request,
        "monthly_lines.html",
        {
            "doc": doc,
            "way_back": _IN_OUT,
            "title": _SIDES[side][1],
            "side": side,
            "total": summary.income if side == "income" else summary.outgoings,
            "groups": calc.outgoings_by_category(doc) if side == "outgoing" else [],
            "side_kind": side,
        },
    )


@router.get("/monthly/in", response_class=HTMLResponse, include_in_schema=False)
def money_in_page(request: Request) -> Any:
    return _lines_page(request, "income")


@router.get("/monthly/out", response_class=HTMLResponse, include_in_schema=False)
def money_out_page(request: Request) -> Any:
    return _lines_page(request, "outgoing")


@router.get("/monthly/add", response_class=HTMLResponse, include_in_schema=False)
def monthly_add_page(request: Request, kind: str = "") -> Any:
    """`kind=income` opens it on Money in, as the empty Money in page does."""
    doc, _generation = store.load()
    return templates.TemplateResponse(
        request,
        "monthly_add.html",
        {"doc": doc, "way_back": _IN_OUT, "start": "income" if kind == "income" else "outgoing"},
    )


def _find_line(doc: Document, line_id: str) -> tuple[Line, str] | None:
    """A line and the side it is on, "income" or "outgoing"."""
    for side, lines in (("income", doc.income), ("outgoing", doc.outgoings)):
        for line in lines:
            if line.id == line_id:
                return line, side
    return None


@router.get("/monthly/{line_id}", response_class=HTMLResponse, include_in_schema=False)
def line_page(request: Request, line_id: str) -> Any:
    """One line, open for editing: the list links here, as the pots list does."""
    doc, _generation = store.load()
    found = _find_line(doc, line_id)
    if found is None:
        return _back("/monthly")
    line, side = found
    taken = {x.pot_id for x in doc.outgoings if x.id != line.id and calc.holds_pot(x)}
    today = _today()
    pots = calc.debt_pots(doc, today)
    linked = doc.pot(line.pot_id) if line.pot_id else None
    automatic = line.model_copy(update={"left_pence": None, "left_on": None})
    return templates.TemplateResponse(
        request,
        "line.html",
        {
            "doc": doc,
            "today": today,
            "way_back": _way_back(request, *_SIDES[side]),
            "line": line,
            "boxes": _line_boxes(doc, line, side, today),
            "debt": calc.line_debt(doc, line, today),
            "automatic_left": calc.line_debt(doc, automatic, today).left,
            "side": side,
            "is_debt": side == "outgoing" and line.spent_on == "debt",
            "renewals": [
                r for r in calc.live_renewals(doc) if side == "outgoing" and r.line_id == line.id
            ],
            "linkable": [p for p in pots if p.id not in taken],
            # Still offered, or saving the page would drop the link.
            "not_counting": linked if linked not in pots else None,
            "linked": linked,
            "restarts": calc.top_up_restarted(doc, line),
            "query": _from(request),
        },
    )


def _line_boxes(doc: Document, line: Line, side: str, today: date) -> dict[str, str]:
    """A line's page, as stored now, whichever of them it shows."""
    standing = calc.standing_left(doc, line, today)
    return {
        "name": line.name,
        "amount": format_pounds(line.amount_pence),
        "side": side,
        "active": _tick(line.active),
        "category": line.group or GUESS,
        **_debt_boxes(line),
        "left_now": "" if standing is None else format_pounds(standing[0]),
        "pot_id": line.pot_id or "",
    }


# What only money out has.
_OUT_ONLY = {"category", "owed", "ends_on", "paid_off", "left_now", "pot_id"}


def _optional_amount(raw: str) -> int | None:
    """What's left, as typed. Blank is None."""
    return forms.amount_out(raw, "What's left") if raw.strip() else None


def _box_names(doc: Document, line: Line) -> dict[str, str]:
    """What the boxes that hold an id or a code say."""
    pot = doc.pot(line.pot_id) if line.pot_id else None
    return {
        "category": CATEGORY_LABELS[line.group] if line.group else "Auto",
        "pot_id": _pot_name(pot) if pot else "None",
    }


def _ask_before_dropping(
    doc: Document, line: Line, boxes: Mapping[str, str], typed: Mapping[str, str]
) -> None:
    """Money in has no debt details, so moving a line there says which it deletes.

    The question itself is the answer its button sends, so a yes covers only what it named.
    """
    kept = {k: typed.get(k, boxes[k]) for k in ("owed", "ends_on", "left_now")}
    details = [forms.described(k, v) for k, v in kept.items() if v.strip()]
    if pot := doc.pot(typed.get("pot_id", boxes["pot_id"])):
        details.append(f"Savings pot {_pot_name(pot)}")
    if "paid_off" in typed or (boxes["paid_off"] and "has_paid_off" not in typed):
        details.append("Paid off")
    category = _category(typed.get("category", boxes["category"]))
    if not details and category in (None, line.group):
        return
    if category:
        details.insert(0, f"{CATEGORY_LABELS[category]} category")
    question = (
        f"Not saved yet: moving {line.name} to Money in deletes its details ({', '.join(details)})."
        " Press “Move it and delete them”, or choose Money out and save to keep them."
    )
    if typed.get("drop") != question:
        raise InvalidInput(question, status.HTTP_409_CONFLICT, "drop")


def _unusable_on_line(
    line: Line, current: str, posted: Mapping[str, str], touched: set[str]
) -> tuple[set[str], str]:
    """The boxes typed that the line, as it is now or as this save leaves it, has no place
    for, and why."""
    side = posted.get("side") if "side" in touched else current
    if side == "income":
        if current == "outgoing":
            return set(), ""  # `_ask_before_dropping` names them
        return forms.holding(posted, touched & _OUT_ONLY), (
            f"{line.name or 'this line'} is Money in now, which has none of the debt or"
            " category boxes. Open it again to change it."
        )
    after = line.model_copy()
    if "name" in touched:
        after.name = posted["name"].strip()
    if "category" in touched:
        after.set_group(_category(posted["category"]))
    if after.spent_on == "debt":
        return set(), ""
    typed = forms.holding(posted, touched & _DEBT_ONLY)
    return typed, (
        f"{after.name or 'this line'} is under {CATEGORY_LABELS[after.spent_on]}, which has no"
        f" debt details. Choose {CATEGORY_LABELS['debt']} to save {forms.labels(typed)}, or put"
        " that back as it was."
    )


def _countdown_terms(line: Line) -> tuple[object, ...]:
    """What a typed "left now" is counted down by."""
    return line.amount_pence, line.ends_on, calc.holds_pot(line), bool(line.paid_off), line.pot_id


def _link_pot(doc: Document, line: Line, pot_id: str | None, today: date) -> None:
    """Link `line` to a debt pot no other debt line holds, or unlink it."""
    if pot_id and pot_id != line.pot_id:
        if pot_id not in {p.id for p in calc.debt_pots(doc, today)}:
            raise InvalidInput("That pot isn't a debt pot.")
        for other in doc.outgoings:
            if other.id == line.id or other.pot_id != pot_id:
                continue
            if calc.holds_pot(other):
                raise InvalidInput(
                    f"That pot is already linked to {other.name}. Unlink it there first."
                )
            other.pot_id = None
    line.pot_id = pot_id


@router.post("/monthly/{line_id}/edit", include_in_schema=False)
def line_edit(
    request: Request,
    line_id: str,
    posted: Posted,
    side: str = Form(...),
) -> Any:
    """Save a line. A page without `loaded` says which side it was opened on (`was`) and what
    Left now showed (`left_now_was`), so a stale one can't undo those."""
    if side not in ("income", "outgoing"):
        raise InvalidInput("A line is either money in or money out.")
    became_debt = False
    stored = goes_to = ""

    def change(doc: Document) -> Document:
        nonlocal became_debt, stored, goes_to
        found = _find_line(doc, line_id)
        if found is None:
            raise InvalidInput("That line no longer exists.", status.HTTP_404_NOT_FOUND)
        line, current = found
        today = _today()
        boxes = _line_boxes(doc, line, current, today)
        unusable, why = _unusable_on_line(line, current, posted, forms.changed(posted, boxes))
        typed = forms.merged(posted, boxes, _box_names(doc, line), unusable=unusable, why=why)
        side = typed["side"]
        # None: a pre-category page; keep it unless its purpose names one.
        category = typed.get("category")
        old = (
            _old_page_category(typed.get("purpose", ""), typed.get("debt", ""))
            if category is None
            else None
        )
        group = _category(category) if category is not None else old
        amount = typed.get("amount", "")
        title = forms.name(typed.get("name", ""), "A line")
        pence = forms.amount(amount)
        terms = _debt_terms(typed)
        left_now = _optional_amount(typed.get("left_now", ""))
        was_shown = typed.get("left_now_was")
        shown = None if was_shown is None else _optional_amount(was_shown)
        standing = calc.standing_left(doc, line, today)
        terms_before = _countdown_terms(line)
        day_before = line.ends_on.day if line.ends_on else None
        was_debt = current == "outgoing" and line.spent_on == "debt"
        line.name = title
        line.amount_pence = pence
        line.active = bool(typed.get("active"))
        # Only money out has a category; a line moved to income loses it.
        moving = side != (typed.get("was") or current)
        target = side if moving else current
        if target == "income" and current == "outgoing":
            _ask_before_dropping(doc, line, boxes, typed)
        if target == "income":
            line.category, line.debt, line.group = None, False, None
            line.owed_pence = line.ends_on = line.pot_id = line.paid_off = None
            line.left_pence = line.left_on = None
        else:
            forms.amount_out(amount, "Money out")
            # Money in only: on money out nothing shows or clears it.
            line.set_funds_payday(True)
            if category is not None or old is not None:
                line.set_group(group)
            for field, value in terms.items():
                setattr(line, field, value)
            if "pot_id" in typed and (line.spent_on == "debt" or not typed["pot_id"]):
                _link_pot(doc, line, typed["pot_id"] or None, today)
            box = shown if was_shown is not None else standing[0] if standing else None
            if "left_now" in typed and left_now != box:
                line.left_pence = left_now
                line.left_on = None if left_now is None else today
            elif standing and _countdown_terms(line) != terms_before:
                line.left_pence, line.left_on = standing
                # A new payment day mustn't reach back to days already gone.
                if line.ends_on and line.ends_on.day != (day_before or standing[1].day):
                    line.left_on = today
        if target != current:
            if current == "income":
                doc.income = [x for x in doc.income if x.id != line_id]
                doc.outgoings.append(line)
            else:
                doc.outgoings = [x for x in doc.outgoings if x.id != line_id]
                doc.income.append(line)
        became_debt = target == "outgoing" and line.spent_on == "debt" and not was_debt
        stored, goes_to = line.id, target
        return doc

    _apply(change)
    if became_debt:
        # Its debt fields are only on the page it now has.
        return _done(request, f"/monthly/{stored}{_from(request)}", "saved")
    return _done(request, _way_back(request, *_SIDES[goes_to])[0], "saved")


@router.post("/monthly/add", include_in_schema=False)
def monthly_add(
    request: Request,
    once: AddedOnce,
    kind: str = Form(...),
    name: str = Form(default=""),
    amount: str = Form(default=""),
    category: str = Form(default=""),
    purpose: str = Form(default=""),
    debt: str = Form(default=""),
) -> Any:
    if kind == "income":
        group = None
    elif category:
        group = _category(category)
    else:
        group = _old_page_category(purpose, debt)
    title = forms.name(name, "A line")
    # Money in may be negative (a deduction); money out may not.
    pence = forms.amount(amount) if kind == "income" else forms.amount_out(amount, "Money out")

    opens = _SIDES["income" if kind == "income" else "outgoing"][0]
    added = ""

    def change(doc: Document) -> Document:
        nonlocal added
        line = Line(name=title, amount_pence=pence)
        if kind == "income":
            _add_once(doc.income, line, once)
        else:
            line.set_group(group)
            _add_once(doc.outgoings, line, once)
        added = line.id
        return doc

    _apply(change)
    # A debt has more to fill in. The address is read back from the document, never what came in.
    held, _generation = store.load()
    line = next((x for x in held.outgoings if x.id == added), None)
    if line is not None and line.spent_on == "debt":
        opens = f"/monthly/{line.id}"
    return _done(request, opens, "added", once=once)


@router.post("/monthly/{line_id}/delete", include_in_schema=False)
def monthly_delete(request: Request, line_id: str) -> Any:
    side = "outgoing"

    def change(doc: Document) -> Document:
        nonlocal side
        found = _find_line(doc, line_id)
        side = found[1] if found else side
        doc.income = [line for line in doc.income if line.id != line_id]
        doc.outgoings = [line for line in doc.outgoings if line.id != line_id]
        return doc

    _apply(change)
    return _done(request, _way_back(request, *_SIDES[side])[0], "deleted")


# --- renewals -----------------------------------------------------------------


_RENEWALS = ("/renewals", "Renewals")


def _renewal_name(renewal: Renewal) -> str:
    return renewal.kind or "Unnamed renewal"


@router.get("/renewals", response_class=HTMLResponse, include_in_schema=False)
def renewals_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    renewals = calc.live_renewals(doc)
    ahead = calc.next_renewal(doc, today)
    tiles = [
        Tile(
            "New renewal",
            "/renewals/add",
            "+ Add a renewal",
            f"{len(renewals)} tracked, next in {calc.plural(ahead[1], 'day')}"
            if ahead
            else f"{len(renewals)} tracked",
        )
    ]
    if archived := len(calc.archived_renewals(doc)):
        tiles.append(Tile("Archived", "/renewals/archived", calc.plural(archived, "renewal")))
    return templates.TemplateResponse(
        request,
        "renewals.html",
        {
            "doc": doc,
            "tiles": tiles,
            "today": today,
            "renewals": [
                (r, calc.days_until(r, today), calc.is_due(r, today), calc.renewal_line(doc, r))
                for r in renewals
            ],
        },
    )


@router.get("/renewals/add", response_class=HTMLResponse, include_in_schema=False)
def renewal_add_page(request: Request) -> Any:
    doc, _generation = store.load()
    return templates.TemplateResponse(
        request, "renewal_add.html", {"doc": doc, "way_back": _RENEWALS}
    )


@router.get("/renewals/archived", response_class=HTMLResponse, include_in_schema=False)
def renewals_archived_page(request: Request) -> Any:
    doc, _generation = store.load()
    rows = [
        ArchivedRow(
            _renewal_name(r),
            f"/renewals/{r.id}",
            "rolling" if r.rolling else f"{r.expires_on:%-d %b %y}" if r.expires_on else "no date",
            r.company,
        )
        for r in calc.archived_renewals(doc)
    ]
    return _archived_view(request, doc, _RENEWALS, rows)


_NEEDS_DATE = "Pick a date, or tick Rolling."
_ROLLING_DATE = "a rolling renewal has no end date: untick Rolling to use the date, or empty it."


def _expiry(raw: str, rolling: str, *, needed: bool = True) -> date | None:
    """Needed unless rolling, and never kept on one. Years ahead is normal."""
    if rolling:
        return None
    if not raw.strip():
        if needed:
            raise InvalidInput(_NEEDS_DATE)
        return None
    return forms.day(raw, date(forms.LAST_YEAR, 12, 31))


def _renewal_link(doc: Document, chosen: str, stored: str | None = None) -> str | None:
    """The line a renewal's form picked; "" unlinks."""
    if chosen and chosen != stored and chosen not in {x.id for x in doc.outgoings}:
        raise InvalidInput("That money-out line no longer exists.")
    return chosen or None


@router.post("/renewals/add", include_in_schema=False)
def renewal_add(
    request: Request,
    posted: Posted,
    once: AddedOnce,
    kind: str = Form(default=""),
    company: str = Form(default=""),
    expires_on: str = Form(default=""),
    rolling: str = Form(default=""),
    comment: str = Form(default=""),
) -> Any:
    # Its name is the only way into its page.
    title = forms.name(kind, "A renewal")
    if rolling and expires_on.strip():
        raise InvalidInput(f"Not saved: {_ROLLING_DATE}")
    expires = _expiry(expires_on, rolling)

    def change(doc: Document) -> Document:
        renewal = Renewal(
            kind=title,
            company=company.strip(),
            expires_on=expires,
            rolling=bool(rolling),
            comment=comment.strip(),
            line_id=_renewal_link(doc, posted.get("line_id", "")),
        )
        _add_once(doc.renewals, renewal, once)
        return doc

    _apply(change)
    return _done(request, "/renewals", "added", once=once)


def _find_renewal(doc: Document, renewal_id: str) -> Renewal | None:
    return next((r for r in doc.renewals if r.id == renewal_id), None)


def _renewal_to_change(doc: Document, renewal_id: str) -> Renewal:
    renewal = _find_renewal(doc, renewal_id)
    if renewal is None:
        raise InvalidInput("That renewal no longer exists.", status.HTTP_404_NOT_FOUND)
    return renewal


def _renewal_boxes(renewal: Renewal) -> dict[str, str]:
    return {
        "kind": renewal.kind,
        "company": renewal.company,
        "expires_on": renewal.expires_on.isoformat() if renewal.expires_on else "",
        "notice_days": "" if renewal.notice_days is None else str(renewal.notice_days),
        "rolling": _tick(renewal.rolling),
        "comment": renewal.comment,
        "line_id": renewal.line_id or "",
    }


@router.get("/renewals/{renewal_id}", response_class=HTMLResponse, include_in_schema=False)
def renewal_page(request: Request, renewal_id: str) -> Any:
    """One renewal, open for editing."""
    doc, _generation = store.load()
    renewal = _find_renewal(doc, renewal_id)
    if renewal is None:
        return _back("/renewals")
    return templates.TemplateResponse(
        request,
        "renewal.html",
        {
            "doc": doc,
            "way_back": _way_back(request, *_RENEWALS),
            "query": _from(request),
            "renewal": renewal,
            "boxes": _renewal_boxes(renewal),
            "name": _renewal_name(renewal),
            "linked_line": calc.renewal_line(doc, renewal),
            # Still offered, or saving the page would drop the link.
            "not_counting": next((x for x in doc.income if x.id == renewal.line_id), None),
        },
    )


@router.post("/renewals/{renewal_id}", include_in_schema=False)
def renewal_edit(
    request: Request,
    renewal_id: str,
    posted: Posted,
    archive: str = Form(default=""),
    restore: str = Form(default=""),
) -> Any:
    """Save a renewal; its Archive and Restore buttons save what was typed too."""

    def change(doc: Document) -> Document:
        renewal = _renewal_to_change(doc, renewal_id)
        line = next((x for x in doc.income + doc.outgoings if x.id == renewal.line_id), None)
        boxes = _renewal_boxes(renewal)
        touched = forms.changed(posted, boxes)
        rolls = "rolling" in posted if "rolling" in touched else renewal.rolling
        dated = "expires_on" in touched and posted["expires_on"].strip()
        typed = forms.merged(
            posted,
            boxes,
            {"line_id": (line.name or "Unnamed line") if line else "None"},
            unusable={"expires_on"} if rolls and dated else (),
            why=_ROLLING_DATE,
            cleared={"expires_on"} if rolls else (),
        )
        rolling = typed.get("rolling", "")
        title = forms.name(typed.get("kind", ""), "A renewal")
        expires = _expiry(typed.get("expires_on", ""), rolling, needed=False)
        notice = forms.whole(typed.get("notice_days", ""), "The days of warning", 0, 3650)
        if expires is None and not rolling and renewal.expires_on is not None:
            raise InvalidInput(_NEEDS_DATE)
        renewal.kind = title
        renewal.company = typed.get("company", "").strip()
        renewal.rolling = bool(rolling)
        renewal.expires_on = expires
        renewal.notice_days = notice
        renewal.comment = typed.get("comment", "").strip()
        if "line_id" in typed:
            renewal.line_id = _renewal_link(doc, typed["line_id"], renewal.line_id)
        if archive:
            renewal.archived = True
        elif restore:
            renewal.archived = None
        return doc

    _apply(change)
    said = "archived" if archive else "restored" if restore else "saved"
    return _done(request, _way_back(request, *_RENEWALS)[0], said)


@router.post("/renewals/{renewal_id}/delete", include_in_schema=False)
def renewal_delete(request: Request, renewal_id: str) -> Any:
    def change(doc: Document) -> Document:
        renewal = _renewal_to_change(doc, renewal_id)
        if not renewal.archived:
            raise InvalidInput(f"{_renewal_name(renewal)} {_NOT_ARCHIVED}")
        doc.renewals.remove(renewal)
        return doc

    _apply(change)
    return _done(request, _way_back(request, *_RENEWALS)[0], "deleted")


# --- debt ---------------------------------------------------------------------


@router.get("/debt", response_class=HTMLResponse, include_in_schema=False)
def debt_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    balances = calc.pot_balances(doc, today)
    debts = calc.debts(doc, today)
    pots = calc.debt_pots(doc, today)
    # The same rows as /insights/debt, so every pound of the headline has one.
    monthly = {item.href: item.amount_pence for item in calc.plan_breakdown(doc, "debt")}
    line_monthly = {
        d.line.id: monthly.get(f"/monthly/{d.line.id}", 0)
        for d in debts
        if d.line and d.line.active
    }
    pot_monthly = {p.id: monthly[f"/pots/{p.id}"] for p in pots if f"/pots/{p.id}" in monthly}
    line_debts = [d for d in debts if d.line]
    pot_debts = [d for d in debts if not d.line]
    tracking = any(t.tracks_pots for t in doc.transfers)
    totals = calc.debt_totals(debts)
    return templates.TemplateResponse(
        request,
        "debt.html",
        {
            "doc": doc,
            "today": today,
            "balances": balances,
            "coming": calc.still_to_come(doc, today),
            "line_debts": line_debts,
            "pot_debts": pot_debts,
            "has_pots": bool(pots),
            "line_monthly": line_monthly,
            "pot_monthly": pot_monthly,
            "monthly_total": sum(monthly.values()),
            # A linked pot's top-up is listed in its line's row.
            "lines_total": sum(line_monthly.values())
            + sum(pot_monthly.get(d.pot.id, 0) for d in line_debts if d.pot),
            "pots_monthly_total": sum(pot_monthly.get(d.pot.id, 0) for d in pot_debts if d.pot),
            "listed_balance": sum(balances[d.pot.id] for d in pot_debts if d.pot),
            "pot_balance": sum(balances[p.id] for p in pots),
            "left_total": totals.left,
            "paid_total": totals.paid,
            "left_known": totals.left_known,
            "paid_known": totals.paid_known,
            "countable": totals.counted,
            "payday_note": any(
                not tracking or p.archived or not p.counts_toward_payday for p in pots
            ),
        },
    )


# --- wealth -------------------------------------------------------------------


_PENSIONS = ("/wealth", "Pensions")
_NO_ACCOUNT = "That account no longer exists."


def _account_row(doc: Document, account: WealthAccount, today: date) -> dict[str, Any]:
    history = doc.snapshots_for(account.id)
    latest = doc.latest_snapshot(account.id)
    valued = calc.last_valued(history)
    return {
        "account": account,
        "latest": latest,
        "valued": valued,
        "projected": calc.last_projected(history),
        "age": (today - latest.as_of).days if latest else None,
        "stale": calc.is_stale(account, latest, today),
        "history": history,
        "sparkline": _sparkline(history),
        "estimate": calc.projected_retirement_value(account, history, today),
        "growth": calc.year_growth(history, valued) if valued else None,
        "change": calc.valuation_change(history),
    }


def _account_name(account: WealthAccount) -> str:
    return account.company or "Unnamed account"


def _age(row: dict[str, Any]) -> str:
    return "never valued" if row["age"] is None else f"{calc.plural(row['age'], 'day')} ago"


def _account_value(row: dict[str, Any]) -> str:
    if valued := row["valued"]:
        return format_money(valued.current_pence)
    if projected := row["projected"]:
        return f"{format_money(projected.yearly_projection_pence)} a year"
    return "No figure"


def _account_tile(row: dict[str, Any]) -> Tile:
    account = row["account"]
    details = [_age(row)]
    if row["stale"]:
        details.append("out of date")
    if account.still_contributing:
        details.append("contributing")
    return Tile(
        _account_name(account),
        f"/wealth/{account.id}",
        _account_value(row),
        " \u00b7 ".join(details),
        "warn" if row["stale"] else "",
    )


@router.get("/wealth", response_class=HTMLResponse, include_in_schema=False)
def wealth_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    accounts = calc.live_accounts(doc)
    tiles = [_account_tile(_account_row(doc, a, today)) for a in accounts]
    count = calc.plural(len(accounts), "account") if accounts else "None yet"
    tiles.append(Tile("New account", "/wealth/add", "+ Add an account", count))
    if archived := len(calc.archived_accounts(doc)):
        tiles.append(Tile("Archived", "/wealth/archived", calc.plural(archived, "account")))
    return templates.TemplateResponse(
        request,
        "wealth.html",
        {
            "doc": doc,
            "tiles": tiles,
            "total": calc.wealth_total(doc),
            "projection": calc.projection_total(doc),
            "retirement_estimate": calc.retirement_estimate_total(doc, today),
        },
    )


@router.get("/wealth/add", response_class=HTMLResponse, include_in_schema=False)
def wealth_add_page(request: Request) -> Any:
    doc, _generation = store.load()
    return templates.TemplateResponse(
        request, "wealth_add.html", {"doc": doc, "way_back": _PENSIONS}
    )


@router.get("/wealth/archived", response_class=HTMLResponse, include_in_schema=False)
def wealth_archived_page(request: Request) -> Any:
    doc, _generation = store.load()
    today = _today()
    rows = [
        ArchivedRow(
            _account_name(a), f"/wealth/{a.id}", _account_value(_account_row(doc, a, today))
        )
        for a in calc.archived_accounts(doc)
    ]
    return _archived_view(request, doc, _PENSIONS, rows)


def _account_boxes(account: WealthAccount) -> dict[str, str]:
    rate = account.assumed_growth_rate
    return {
        "company": account.company,
        "target_retirement_year": str(account.target_retirement_year or ""),
        "assumed_growth_rate": "" if rate is None else f"{rate * 100:.10g}",
        "notes": account.notes,
        "still_contributing": _tick(account.still_contributing),
    }


def _account_view(request: Request, account_id: str, template: str) -> Any:
    """An account's page or one of its sub-pages, which lead back to it."""
    doc, _generation = store.load()
    account = doc.account(account_id)
    if account is None:
        return _back("/wealth")
    today = _today()
    row = _account_row(doc, account, today)
    query = _from(request)
    base = f"/wealth/{account.id}"
    if template == "wealth_account.html":
        way_back = _way_back(request, *_PENSIONS)
    else:
        way_back = (f"{base}{query}", _account_name(account))
    history = row["history"]
    tiles = []
    if not account.archived:
        tiles.append(
            Tile(
                "New valuation",
                f"{base}/snapshot{query}",
                "Add a valuation",
                _age(row) if row["age"] is None else f"valued {_age(row)}",
            )
        )
    tiles.append(
        Tile(
            "History",
            f"{base}/history{query}",
            calc.plural(len(history), "valuation"),
            f"since {history[-1].as_of:%b %Y}" if history else "",
        )
    )
    if account.editable:
        state = "contributing" if account.still_contributing else "not contributing"
        detail = f"{state} \u00b7 {account.notes}" if account.notes else state
        tiles.append(Tile("Edit account", f"{base}/edit{query}", "Change details", detail))
    return templates.TemplateResponse(
        request,
        template,
        {
            "doc": doc,
            "today": today,
            "way_back": way_back,
            "query": query,
            "name": _account_name(account),
            "row": row,
            "account": account,
            "boxes": _account_boxes(account),
            "tiles": tiles,
        },
    )


@router.get("/wealth/{account_id}", response_class=HTMLResponse, include_in_schema=False)
def wealth_account_page(request: Request, account_id: str) -> Any:
    return _account_view(request, account_id, "wealth_account.html")


@router.get("/wealth/{account_id}/snapshot", response_class=HTMLResponse, include_in_schema=False)
def wealth_snapshot_page(request: Request, account_id: str) -> Any:
    doc, _generation = store.load()
    account = doc.account(account_id)
    if account is not None and account.archived:
        return _back(f"/wealth/{account.id}")
    return _account_view(request, account_id, "wealth_snapshot.html")


@router.get("/wealth/{account_id}/history", response_class=HTMLResponse, include_in_schema=False)
def wealth_history_page(request: Request, account_id: str) -> Any:
    return _account_view(request, account_id, "wealth_history.html")


@router.get("/wealth/{account_id}/edit", response_class=HTMLResponse, include_in_schema=False)
def wealth_edit_page(request: Request, account_id: str) -> Any:
    doc, _generation = store.load()
    account = doc.account(account_id)
    if account is None or not account.editable:
        return _back("/wealth")
    return _account_view(request, account_id, "wealth_edit.html")


@router.post("/wealth/accounts/add", include_in_schema=False)
def wealth_account_add(
    request: Request,
    once: AddedOnce,
    company: str = Form(default=""),
    notes: str = Form(default=""),
    still_contributing: str = Form(default=""),
) -> Any:
    title = forms.name(company, "An account")

    def change(doc: Document) -> Document:
        account = WealthAccount(
            company=title,
            notes=notes.strip(),
            still_contributing=bool(still_contributing),
        )
        _add_once(doc.wealth_accounts, account, once)
        return doc

    _apply(change)
    return _done(request, "/wealth", "added", once=once)


@router.post("/wealth/accounts/{account_id}", include_in_schema=False)
def wealth_account_edit(
    request: Request,
    account_id: str,
    posted: Posted,
    archive: str = Form(default=""),
) -> Any:
    """Save an account; its Archive button saves what was typed too."""
    stored = ""

    def change(doc: Document) -> Document:
        nonlocal stored
        account = _account_to_change(doc, account_id) if archive else doc.account(account_id)
        if account is None or not account.editable:
            return doc
        stored = account.id
        typed = forms.merged(posted, _account_boxes(account))
        title = forms.name(typed.get("company", ""), "An account")
        year = forms.whole(
            typed.get("target_retirement_year", ""),
            "A retirement year",
            forms.FIRST_YEAR,
            forms.LAST_YEAR,
        )
        growth = forms.rate(typed.get("assumed_growth_rate", ""))
        account.company = title
        account.notes = typed.get("notes", "").strip()
        account.still_contributing = bool(typed.get("still_contributing"))
        account.target_retirement_year = year
        account.assumed_growth_rate = growth
        if archive:
            account.archived = True
        return doc

    _apply(change)
    if not stored:
        return _back("/wealth")
    if archive:
        return _done(request, _way_back(request, *_PENSIONS)[0], "archived")
    return _done(request, _way_back(request, f"/wealth/{stored}", "")[0], "saved")


@router.post("/wealth/{account_id}/snapshot", include_in_schema=False)
def wealth_snapshot_add(
    request: Request,
    account_id: str,
    once: AddedOnce,
    as_of: str = Form(default=""),
    current: str = Form(default=""),
    projection: str = Form(default=""),
) -> Any:
    """Record this quarter's valuation, appended, never overwritten.

    Every figure the account has must be given, or the totals
    would pass an old one off as today's.
    """
    # A day's leeway: the clock is UTC, an hour behind the household in summer.
    when = forms.day(as_of, _today() + timedelta(days=1))
    current_pence = forms.amount_out(current, "A valuation") if current.strip() else None
    projection_pence = forms.amount_out(projection, "A projection") if projection.strip() else None
    if current_pence is None and projection_pence is None:
        raise InvalidInput("Type a figure, or 0 if it is worth nothing.")

    stored = ""

    def change(doc: Document) -> Document:
        nonlocal stored
        account = doc.account(account_id)
        if account is None:
            raise InvalidInput(_NO_ACCOUNT, status.HTTP_404_NOT_FOUND)
        if account.archived:
            raise InvalidInput(
                f"{_account_name(account)} is archived. Restore it to add a valuation."
            )
        stored = account.id
        history = doc.snapshots_for(account_id)
        newest = not history or history[0].as_of <= when
        for what, figure, before in (
            ("current figure", current_pence, calc.last_valued(history)),
            ("yearly projection", projection_pence, calc.last_projected(history)),
        ):
            if newest and figure is None and before is not None:
                raise InvalidInput(f"The last valuation had a {what}. Type one, or 0.")
        snapshot = WealthSnapshot(
            account_id=account_id,
            as_of=when,
            current_pence=current_pence,
            yearly_projection_pence=projection_pence,
        )
        _add_once(doc.wealth_snapshots, snapshot, once)
        return doc

    _apply(change)
    return _done(request, f"/wealth/{stored}{_from(request)}", "valued", once=once)


@router.post("/wealth/{account_id}/snapshot/{snapshot_id}/delete", include_in_schema=False)
def wealth_snapshot_delete(request: Request, account_id: str, snapshot_id: str) -> Any:
    """Correct a mistyped valuation, matched on both ids so a stale form can't hit another.

    Growth stored on any with an earlier one goes too: it may be left from an old mistake,
    and with the earlier one gone `calc.year_growth` would take it for the spreadsheet's.
    """

    stored = ""

    def change(doc: Document) -> Document:
        nonlocal stored
        account = doc.account(account_id)
        stored = account.id if account else ""
        history = doc.snapshots_for(account_id)
        if any(s.id == snapshot_id for s in history):
            for s in history:
                if not calc.is_first(history, s):
                    s.year_growth = None
        doc.wealth_snapshots = [
            s
            for s in doc.wealth_snapshots
            if not (s.id == snapshot_id and s.account_id == account_id)
        ]
        return doc

    _apply(change)
    if not stored:
        return _back("/wealth")
    return _done(request, f"/wealth/{stored}/history{_from(request)}", "deleted")


def _account_to_change(doc: Document, account_id: str) -> WealthAccount:
    """The account to archive, restore or delete: never the Army or State pension."""
    account = doc.account(account_id)
    if account is None:
        raise InvalidInput(_NO_ACCOUNT, status.HTTP_404_NOT_FOUND)
    if not account.editable:
        raise InvalidInput(f"{_account_name(account)} can't be archived or deleted.")
    return account


@router.post("/wealth/accounts/{account_id}/restore", include_in_schema=False)
def wealth_account_restore(request: Request, account_id: str) -> Any:
    def change(doc: Document) -> Document:
        _account_to_change(doc, account_id).archived = None
        return doc

    _apply(change)
    return _done(request, _way_back(request, *_PENSIONS)[0], "restored")


@router.post("/wealth/accounts/{account_id}/delete", include_in_schema=False)
def wealth_account_delete(request: Request, account_id: str) -> Any:
    def change(doc: Document) -> Document:
        account = _account_to_change(doc, account_id)
        if not account.archived:
            raise InvalidInput(f"{_account_name(account)} {_NOT_ARCHIVED}")
        doc.wealth_accounts = [a for a in doc.wealth_accounts if a.id != account_id]
        # Its snapshots go with it: nothing would show or count them.
        doc.wealth_snapshots = [s for s in doc.wealth_snapshots if s.account_id != account_id]
        return doc

    _apply(change)
    return _done(request, _way_back(request, *_PENSIONS)[0], "deleted")


# --- refusals -----------------------------------------------------------------

# The page each form is on, so a refused one can be shown there again.
_FORM_PAGES: dict[Callable[..., Any], Callable[..., Any]] = {
    payday_run: payday_form,
    payday_settings_save: payday_form,
    payday_transfer_add: payday_form,
    payday_transfer_delete: payday_form,
    payday_remove: payday_form,
    pot_add: pot_add_page,
    pot_edit: pot_edit_page,
    pot_entry: pot_record_page,
    pot_transfer: pot_transfer_page,
    monthly_add: monthly_add_page,
    line_edit: line_page,
    renewal_add: renewal_add_page,
    renewal_edit: renewal_page,
    wealth_account_add: wealth_add_page,
    wealth_account_edit: wealth_edit_page,
    wealth_snapshot_add: wealth_snapshot_page,
}

# The pages themselves, by the first part of every address under them.
SECTIONS = {
    "payday": "Payday",
    "pots": "Savings",
    "monthly": "In / Out",
    "renewals": "Renewals",
    "debt": "Debt",
    "wealth": "Pensions",
    "insights": "Insights",
}


def message_page(request: Request, message: str, status_code: int) -> Response:
    """A message with a way back, for anything with no form to show it on."""
    section = request.url.path.split("/")[1]
    label = SECTIONS.get(section)
    return templates.TemplateResponse(
        request,
        "message.html",
        {
            "message": message,
            "signed_in": signed_in(request),
            "back": f"/{section}" if label else "/",
            "label": label or "Home",
        },
        status_code=status_code,
    )


def refused_page(
    request: Request, posted: Mapping[str, str], message: str, status_code: int, part: str = ""
) -> Response:
    """The page a refused form was on, with `message` beside it and what was typed kept."""
    page = _FORM_PAGES.get(request.scope.get("endpoint", None))
    if page is None or status_code == status.HTTP_404_NOT_FOUND:
        return message_page(request, message, status_code)
    request.state.refusal = forms.Refusal(request.url.path, message, part, posted)
    if page is payday_form:
        request.state.payday = PaydayPost.read(posted)
    ids = {k: v for k, v in request.path_params.items() if k in inspect.signature(page).parameters}
    response: Response = page(request, **ids)
    if response.status_code != status.HTTP_200_OK:
        # What the form was for has gone since, so its page redirects.
        return message_page(request, message, status_code)
    response.status_code = status_code
    return response
