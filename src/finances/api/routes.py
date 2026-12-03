"""Every page the application serves.

Server-rendered Jinja2. **A `POST` that records something redirects rather than
renders**, so a reload does not offer to submit it again — which on a ledger
means a duplicate deposit rather than a harmless no-op. Two things render: a
refused form, which recorded nothing, and a payday-page save with top-ups still
to record, where submitting again saves the same settings.

Writes go through `store.update()`, which reads, applies the change and writes
under an `If-Match` on the ETag. The callables passed to it must be pure: on a
conflict they are re-run against the newer document, so anything generating an
id or reading the clock must do so inside the callable, from the document it is
handed.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import pathlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from appkit import csrf
from appkit import manifest as app_manifest
from fastapi import APIRouter, Form, Request, Response, status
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
# The release this revision runs, beside the app's name on every signed-in
# page: IMAGE_TAG, trimmed, read per render rather than at import. Empty when
# unset or blank (a local run), which renders nothing where /healthz would
# say "unknown".
templates.env.globals["app_version"] = lambda: os.environ.get("IMAGE_TAG", "").strip()
# Used by every template for money, so that one decision about formatting
# applies everywhere rather than being re-made per template.
templates.env.globals["category_labels"] = CATEGORY_LABELS
templates.env.globals["form_at"] = forms.form_at
templates.env.filters["money"] = format_money
templates.env.filters["pounds"] = format_pounds

public = APIRouter()
router = APIRouter()


class ConflictResponse(Exception):
    """Raised when a write lost its race twice. Handled in main.create_app."""


def signed_in(request: Request) -> bool:
    """For the error page, which is shown outside the gate too."""
    return not settings().require_passcode or deps.valid(request.cookies.get(deps.COOKIE_NAME))


# What a payday transfer's name and note may run to. The form says the same
# (`maxlength` in payday.html), so only a crafted post meets these.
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


# The category select's "not chosen" option. Not an empty value: FastAPI reads
# an empty form field as a missing one, which means "keep what is stored".
GUESS = "guess"


def _old_page_category(purpose: str, debt: str) -> Category | None:
    """What a page from before categories meant, from the purpose select or
    the debt tick box it posts instead of a category: debt and savings name a
    category, bills and spends don't (None keeps what is stored)."""
    if purpose == "debt" or (debt and not purpose):
        return "debt"
    return "savings" if purpose == "savings" else None


def _category(raw: str) -> Category | None:
    """A money-out line's category, from its form. `GUESS` (or nothing, on
    the add form) leaves it to the guess from the name (`Line.spent_on`)."""
    if raw in ("", GUESS):
        return None
    for category in CATEGORIES:
        if raw == category:
            return category
    raise InvalidInput("Pick a category from the list.")


def _today() -> date:
    return datetime.now(UTC).date()


# What `new_id` makes.
_ID = re.compile(r"[0-9a-f]{8}")

# A `YYYY-MM` month key, as the ledger's month blocks are named.
_MONTH = re.compile(r"\d{4}-\d{2}")


def _back(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)


def _apply(change: Any) -> None:
    """Run a document mutation, turning a lost race into a handled error."""
    try:
        store.update(change)
    except store.ConflictError as exc:
        raise ConflictResponse(str(exc)) from exc


@dataclass(frozen=True)
class Sparkline:
    """A valuation trend as SVG coordinates: a `<polyline>`'s points, and the
    same line closed at the baseline for an `<polygon>` area fill under it."""

    line: str
    area: str


def _sparkline(
    snapshots: list[WealthSnapshot], width: float = 160, height: float = 40, pad: float = 4
) -> Sparkline | None:
    """A valuation trend, oldest to newest.

    None with fewer than two valued readings: a single point has no trend to
    draw, and `snapshots_for` includes rows recorded for the projection alone,
    with no current figure at all.
    """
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
    """Why the login form was refused. No cookie at all means the browser won't
    keep it (cookies blocked, or plain http on a host other than localhost,
    where a `Secure` cookie is dropped), and "try again" would fail the same way."""
    if request.cookies.get(csrf.COOKIE_NAME):
        return "That form had expired. Try again."
    return "Signing in needs cookies, over https or on localhost."


@public.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_form(request: Request) -> Any:
    return templates.TemplateResponse(request, "login.html", {"error": ""})


@public.post("/login", include_in_schema=False)
def login(
    request: Request, passcode: str = Form(default=""), csrf_token: str = Form(default="")
) -> Any:
    # Before the passcode, so a forged post can't even try one. The re-render
    # carries a fresh token, so a retry works (appkit.csrf: two tabs, one cookie).
    if not csrf.valid(request, csrf_token):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": _csrf_refusal(request)},
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if not deps.check_passcode(passcode):
        # No detail about *why*. "Wrong passcode" and "no passcode configured"
        # are the same message to whoever is typing.
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "That is not it."},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    response = _back("/")
    response.set_cookie(
        deps.COOKIE_NAME,
        deps.issue(),
        max_age=settings().cookie_max_age_seconds,
        httponly=True,
        samesite="lax",
        # The platform terminates TLS and there is no plain-HTTP route in, so
        # this costs nothing and stops the cookie leaking if that ever changes.
        secure=True,
    )
    return response


@router.post("/logout", include_in_schema=False)
def logout() -> Any:
    response = _back("/login")
    response.delete_cookie(deps.COOKIE_NAME)
    return response


# The favicon, drawn here rather than served from a file: one SVG covers every
# size a browser tab asks for. The home-screen icons are the PNGs below.
ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
    '<rect width="512" height="512" rx="112" fill="#101014"/>'
    '<text x="256" y="256" text-anchor="middle" dominant-baseline="central"'
    ' fill="#7dd3a0" font-size="300" font-weight="600"'
    ' font-family="system-ui,-apple-system,Segoe UI,Helvetica,Arial,sans-serif">'
    "\u00a3</text></svg>"
)

# A week: the icon changes about never, and the phone re-requests it on every
# cold start of an app opened twice a month.
ICON_HEADERS = {"Cache-Control": "public, max-age=604800"}


def _icon_response() -> Response:
    return Response(content=ICON_SVG, media_type="image/svg+xml", headers=ICON_HEADERS)


@public.get("/icon.svg", include_in_schema=False)
def icon() -> Response:
    """The app icon: favicon, home-screen tile and manifest icon, all one file.

    Public, like the manifest: an icon behind the passcode gate would resolve to
    a redirect to /login on the one page that most needs it, which is the login
    page itself.
    """
    return _icon_response()


@public.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    """Browsers ask for this by name regardless of what the document links to.

    Served rather than left to 404 because it was the only 404 a normal page
    load produced, which makes it the thing anyone reads the logs for. The bytes
    are the SVG above, and the content type rather than the extension is what
    every browser goes on.
    """
    return _icon_response()


# The Android home-screen icons, rendered from the same design by
# scripts/render-icons.py and committed. PNG because Android Chrome builds the
# installed app from a raster icon. The maskable one is full-bleed with the
# glyph inside the middle 80%, because the launcher crops it to its own shape.
# Read once at import: three small files, served on every cold start.
ICON_DIR = PACKAGE_DIR / "icons"
# appkit names the icons, which the manifest and the route below share.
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
    """What lets the phone install this to the home screen, built by appkit:
    opened on the home page, with `id` pinned to `/`.

    `display: standalone` is the point of it — opened from the home screen there
    is no browser chrome, which on a phone is a whole row of pot balances.
    """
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
    """One area on the home screen: where it goes, and the one figure or
    sentence that says whether it needs opening."""

    title: str
    href: str
    value: str
    detail: str = ""
    # "" for nothing to see, "warn" for something to do, "urgent" for
    # something overdue. Drives the tile's edge colour, beside its words.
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
            f"{calc.plural(len(recent), 'movement')} in the last 7 days",
        )

    month = calc.current_month(today)
    payday = calc.household_payday(today)
    run = doc.payday_run_for(month)
    if not calc.payday_pots(doc):
        payday_tile = Tile("Payday", "/payday", "No pots to top up")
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

    balances = calc.pot_balances(doc)
    held = calc.held_pots(doc)
    overdrawn = [p for p in held if not p.archived and balances[p.id] < 0]
    savings_tile = Tile(
        "Savings",
        "/pots",
        format_money(calc.pots_total(doc)),
        f"{calc.plural(len(overdrawn), 'pot')} overdrawn"
        if overdrawn
        else f"across {calc.plural(len(held), 'pot')}",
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

    # A due renewal (expired ones included) is named first, so the tile's
    # colour and its words are about the same thing.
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
        # Red from two weeks out, as the attention panel has it.
        renewal_tile = Tile(
            "Renewals", "/renewals", renewal.kind, when, "urgent" if days <= 14 else "warn"
        )
    elif upcoming is not None:
        renewal, days = upcoming
        renewal_tile = Tile("Renewals", "/renewals", renewal.kind, f"in {calc.plural(days, 'day')}")
    else:
        renewal_tile = Tile(
            "Renewals", "/renewals", calc.plural(len(doc.renewals), "renewal"), "none coming up"
        )

    stale = calc.stale_wealth(doc, today) is not None
    wealth_tile = Tile(
        "Pensions",
        "/wealth",
        format_money(calc.wealth_total(doc)) if doc.wealth_accounts else "None yet",
        "figures out of date" if stale else calc.plural(len(doc.wealth_accounts), "account"),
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
        wealth_tile,
        insights_tile,
    ]


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request) -> Any:
    """Home: a tile for each area, each saying whether it needs opening."""
    doc, _etag = store.load()
    today = _today()
    return templates.TemplateResponse(
        request, "home.html", {"today": today, "tiles": _tiles(doc, today)}
    )


@router.get("/today", response_class=HTMLResponse, include_in_schema=False)
def today_page(request: Request) -> Any:
    """What needs attention, and what moved this week."""
    doc, _etag = store.load()
    today = _today()
    return templates.TemplateResponse(
        request,
        "today.html",
        {
            "doc": doc,
            "pots": len(calc.held_pots(doc)),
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


def _top_up_total(rows: list[TopUp]) -> int | None:
    """What the boxes add up to, or None while one can't be recorded."""
    try:
        return sum(forms.amount_out(r.value, r.pot.name) for r in rows if r.value.strip())
    except InvalidInput:
        return None


def _seen(run: PaydayRun | None) -> str:
    """Which payday's figures a page was showing. A correction writes every
    entry again and one can be deleted but never changed, so the count and the
    last one say whether they are still the figures."""
    return ".".join([run.id, str(len(run.entry_ids)), *run.entry_ids[-1:]]) if run else ""


def _opened(doc: Document, post: PaydayPost) -> PaydayRun | None:
    """The payday the page was showing, whichever month it is in now: a
    correction or a move keeps its id."""
    run_id = post.posted.get("seen", "").partition(".")[0]
    return next((r for r in doc.payday_runs if r.id == run_id), None)


@router.get("/payday", response_class=HTMLResponse, include_in_schema=False)
def payday_form(request: Request, on: str = "") -> Any:
    """The payday page, for `on`'s month or this one. After a refusal, or a save
    that left a payday typed but not recorded, `request.state.payday` is what
    was typed, shown again."""
    doc, _etag = store.load()
    today = _today()
    post: PaydayPost = getattr(request.state, "payday", None) or PaydayPost({})

    # The payday being corrected: the one in the month typed, else the one the
    # page was showing, whose date is then being moved out of its month.
    opened = _opened(doc, post)
    if on:
        month = calc.current_month(forms.recorded_day(on, today))
    else:
        try:
            month = calc.current_month(forms.recorded_day(post.posted.get("on", ""), today))
        except InvalidInput:
            month = opened.month if opened else calc.current_month(today)
    existing = doc.payday_run_for(month)
    run = existing or opened
    recorded = calc.run_amounts(doc, run) if run else {}

    # What each box holds before anything is typed. The page carries these too
    # (`PaydayPost.loaded`).
    loaded = {"on": (run.run_on if run else today).isoformat()}
    # A run's own pots as well as today's: replacing it deletes every one of
    # its entries, so one left off the form would be lost.
    pots = calc.payday_pots(doc)
    pots += [p for p in doc.pots if p.id in recorded and p not in pots]
    for pot in pots:
        # A pot the run skipped is blank. A run with nothing in it opens on the
        # usual amounts: it was either all zeros or had its entries deleted from
        # the pots' pages, and nothing stored says which.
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
        # Nothing new to show, so the payday's boxes stay exactly as they were.
        # Otherwise only what was typed stays, over the run's own figures.
        boxes |= post.top_ups().posted
    if existing is None:
        # Never the date the payday the page was showing has been moved to.
        boxes["on"] = post.posted.get("on", on or loaded["on"])
    balances = calc.pot_balances(doc)
    rows = []
    for pot in pots:
        name = f"amount_{pot.id}"
        changed = run is not None and boxes[name] != loaded[name]
        was = format_money(recorded[pot.id]) if pot.id in recorded else "nothing"
        rows.append(TopUp(pot, balances[pot.id], boxes[name], was if changed else ""))

    # The money in and what is left, as the boxes say: what saving them would
    # make of a copy. Nothing is said to be left while they can't be saved.
    planned = doc.model_copy(deep=True)
    remainder: int | None
    try:
        _save_settings(planned, post)
        remainder = calc.payday_remainder(planned)
    except InvalidInput:
        remainder = None
    transfers = [(t, calc.transfer_amount(planned, t.id)) for t in doc.transfers]
    return templates.TemplateResponse(
        request,
        "payday.html",
        {
            "doc": doc,
            "today": today,
            "refusal": getattr(request.state, "refusal", None),
            "unrecorded": post.has_top_ups,
            "boxes": boxes,
            "loaded": json.dumps(loaded),
            "rows": rows,
            "existing": existing,
            "recorded": recorded,
            "moving": None if existing else run,
            "seen": _seen(run),
            "top_up_total": _top_up_total(rows),
            "income": [(line, line.funds_payday) for line in planned.income if line.active],
            "payday_income": calc.payday_income(planned),
            "transfers": transfers,
            "new_transfer": new_id(),
            "remainder": remainder,
            # Only the last remainder step is what is left; showing it on
            # each of two would claim it twice.
            "remainder_id": next(
                (t.id for t, amount in reversed(transfers) if amount is None), None
            ),
        },
    )


def _save_settings(doc: Document, post: PaydayPost) -> None:
    """Everything on the payday page but the payday: the money-in switches, the
    transfers, and one being added. Every button there saves these.

    A blank label is refused; a blank note clears it, since a note is optional.
    The `tracks_pots` transfer has no amount to save (it is derived from the pots),
    and a blank amount is the remainder. A line or transfer not on the form
    keeps what is stored.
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

    # The boxes for adding one. Filled in and not added is still typed.
    if any(post.posted.get(k, "").strip() for k in ("label", "amount", "note")):
        with forms.part("add"):
            _add_transfer(doc, post.posted)


def _transfer_amount(raw: str, label: str) -> int | None:
    """Blank is the remainder."""
    return forms.amount_out(raw, label) if raw.strip() else None


def _add_transfer(doc: Document, posted: Mapping[str, str]) -> None:
    label = forms.name(posted.get("label", ""), "A transfer")
    added = Transfer(
        label=_text(label, "name", TRANSFER_LABEL_MAX),
        amount_pence=_transfer_amount(posted.get("amount", ""), label),
        note=_text(posted.get("note", ""), "note", TRANSFER_NOTE_MAX),
    )
    # The page chose the id, so a reload that submits it again adds nothing.
    # The browser's Back button can bring the same id back for a different
    # transfer, which then keeps its own.
    key = posted.get("new_transfer", "")
    if _ID.fullmatch(key):
        twin = next((t for t in doc.transfers if t.id == key), None)
        if twin == added.model_copy(update={"id": key}):
            return
        if twin is None:
            added.id = key
    doc.transfers.append(added)


def _settings_saved(request: Request, post: PaydayPost) -> Any:
    """Back to the payday page, with any top-ups typed but not recorded still
    in their boxes. They aren't put in the URL: it would be logged."""
    if not post.has_top_ups:
        return _back("/payday")
    request.state.payday = post.top_ups()
    return payday_form(request)


def _run_to_replace(
    doc: Document, post: PaydayPost, existing: PaydayRun | None, on: date
) -> PaydayRun | None:
    """The recorded payday this one replaces, or None for a new one.

    Replaced rather than appended, because re-running is how a mistake gets
    corrected, and two runs for one month would double every balance while
    looking like history. `existing` is the one in the new date's month.

    Asks, by refusing, rather than replace figures the page wasn't showing, or
    guess what a recorded payday's date moved to another month means.
    """
    run = existing or _opened(doc, post)
    if run is None:
        return None
    if existing is None and post.posted.get("as") != "move":
        raise InvalidInput(
            f"Not recorded yet: {on:%B %Y} is another month. Move the payday recorded on"
            f" {run.run_on:%-d %b}, or record a separate one?",
            status.HTTP_409_CONFLICT,
        )
    if post.posted.get("seen") != _seen(run):
        raise InvalidInput(
            f"Not recorded yet: {run.run_on:%B %Y} already has a payday. Check its figures"
            " below first.",
            status.HTTP_409_CONFLICT,
        )
    return run


@router.post("/payday/run", include_in_schema=False)
async def payday_run(request: Request) -> Any:
    """Top up every pot, in one write.

    The amounts come back from the form rather than being read from the pots
    again, so an unusual month — skipping Holidays, or putting in double — is
    recorded as what actually happened rather than as the default.
    """
    post = PaydayPost.read(await forms.posted(request))
    on = forms.recorded_day(post.posted.get("on", ""), _today())
    month = calc.current_month(on)

    def change(doc: Document) -> Document:
        try:
            _save_settings(doc, post)
        except InvalidInput as exc:
            # Said beside the transfers, where it would read as only theirs.
            message = f"Payday not recorded. {exc}"
            raise InvalidInput(message, exc.status_code, exc.part) from exc
        amounts: dict[str, int] = {}
        blank = True
        for pot in doc.pots:
            raw = post.posted.get(f"amount_{pot.id}", "").strip()
            if not raw:
                continue  # cleared: this pot sits this month out
            blank = False
            # A payday only ever puts money in; a negative one would shrink
            # the pot while the ledger called it a contribution.
            amount = forms.amount_out(raw, f"{pot.name}'s top-up")
            if amount:
                amounts[pot.id] = amount
        if blank:
            raise InvalidInput("Every box is blank. Type 0 in one if nothing was put in.")

        existing = doc.payday_run_for(month)
        if (
            existing is not None
            # Not a correction of another month's, which would look saved.
            and _opened(doc, post) in (None, existing)
            and existing.run_on == on
            and calc.run_amounts(doc, existing) == amounts
        ):
            return doc  # a double tap
        run = _run_to_replace(doc, post, existing, on)

        # A pot archived or switched off since the page was opened keeps what
        # the run gave it and gets no more. Refused, not left out of what was
        # just shown being paid in.
        recorded = calc.run_amounts(doc, run) if run else {}
        topped_up = calc.payday_pots(doc)
        for pot in doc.pots:
            most = recorded.get(pot.id, 0)
            if pot not in topped_up and amounts.get(pot.id, 0) > most:
                keeps = f"it can keep the {format_money(most)} recorded" if most else "leave it out"
                raise InvalidInput(
                    f"Payday not recorded. {pot.name} isn't topped up on payday any more: {keeps}."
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
    return _back("/pots")


@router.post("/payday/income", include_in_schema=False)
@router.post("/payday/transfers", include_in_schema=False)
async def payday_settings_save(request: Request) -> Any:
    """Save the money-in switches and the transfers, in one write."""
    post = PaydayPost.read(await forms.posted(request))

    def change(doc: Document) -> Document:
        _save_settings(doc, post)
        return doc

    _apply(change)
    return _settings_saved(request, post)


@router.post("/payday/transfers/add", include_in_schema=False)
async def payday_transfer_add(request: Request) -> Any:
    post = PaydayPost.read(await forms.posted(request))
    with forms.part("add"):
        forms.name(post.posted.get("label", ""), "A transfer")

    def change(doc: Document) -> Document:
        _save_settings(doc, post)
        return doc

    _apply(change)
    return _settings_saved(request, post)


@router.post("/payday/transfers/{transfer_id}/delete", include_in_schema=False)
async def payday_transfer_delete(request: Request, transfer_id: str) -> Any:
    post = PaydayPost.read(await forms.posted(request))

    def change(doc: Document) -> Document:
        doc.transfers = [t for t in doc.transfers if t.id != transfer_id]
        _save_settings(doc, post)
        return doc

    _apply(change)
    return _settings_saved(request, post)


# --- pots ---------------------------------------------------------------------


@router.get("/pots", response_class=HTMLResponse, include_in_schema=False)
def pots_page(request: Request) -> Any:
    doc, _etag = store.load()
    today = _today()
    balances = calc.pot_balances(doc)
    held = sorted(calc.held_pots(doc), key=lambda p: balances[p.id], reverse=True)
    return templates.TemplateResponse(
        request,
        "pots.html",
        {
            "doc": doc,
            "today": today,
            "held_pots": held,
            "empty_pots": [p for p in doc.pots if p not in held],
            "balances": balances,
            "pots_total": calc.pots_total(doc),
            "monthly_total": calc.pots_monthly_total(doc),
            "months": calc.pots_ledger_months(doc),
            "pot_names": {p.id: p.name for p in doc.pots},
        },
    )


@router.get("/pots/{pot_id}", response_class=HTMLResponse, include_in_schema=False)
def pot_page(request: Request, pot_id: str, month: str = "") -> Any:
    """A pot and its ledger by month. `month=YYYY-MM` opens that month instead
    of the newest, which is how a delete brings you back where you were. A
    month with nothing left in it falls back to the newest.
    """
    doc, _etag = store.load()
    pot = doc.pot(pot_id)
    if pot is None:
        return _back("/pots")
    months = calc.ledger_months(doc.entries_for(pot_id))
    keys = {m.month.strftime("%Y-%m") for m in months}
    return templates.TemplateResponse(
        request,
        "pot.html",
        {
            "doc": doc,
            "pot": pot,
            "today": _today(),
            "balance": calc.pot_balance(doc, pot_id),
            "months": months,
            "open_month": month if month in keys else "",
        },
    )


@router.post("/pots/add", include_in_schema=False)
def pot_add(
    name: str = Form(default=""),
    monthly: str = Form(default=""),
    purpose: str = Form(default="savings"),
) -> Any:
    chosen = _purpose(purpose)
    title = forms.name(name, "A pot")
    # Blank is a pot that isn't topped up monthly, as the form says.
    pence = forms.amount_out(monthly, "A monthly amount") if monthly.strip() else 0

    def change(doc: Document) -> Document:
        pot = Pot(name=title, monthly_pence=pence)
        pot.set_purpose(chosen)
        doc.pots.append(pot)
        return doc

    _apply(change)
    return _back("/pots")


@router.post("/pots/{pot_id}/edit", include_in_schema=False)
def pot_edit(
    pot_id: str,
    name: str = Form(default=""),
    monthly: str = Form(default=""),
    counts: str = Form(default=""),
    archived: str = Form(default=""),
    purpose: str = Form(default=""),
) -> Any:
    # Left out by a page loaded before the field existed: keep what is stored.
    chosen = _purpose(purpose) if purpose else None
    title = forms.name(name, "A pot")
    pence = forms.amount_out(monthly, "A monthly amount")

    def change(doc: Document) -> Document:
        pot = doc.pot(pot_id)
        if pot is None:
            raise InvalidInput("That pot no longer exists.", status.HTTP_404_NOT_FOUND)
        balance = calc.pot_balance(doc, pot_id)
        if archived and not pot.archived and balance:
            why = (
                f"still holds {format_money(balance)}. Empty it"
                if balance > 0
                else f"is overdrawn by {format_money(-balance)}. Put that back"
            )
            raise InvalidInput(f"{title} {why} first, then archive it.")
        pot.name = title
        pot.monthly_pence = pence
        pot.counts_toward_payday = bool(counts)
        pot.archived = bool(archived)
        if chosen is not None:
            pot.set_purpose(chosen)
        return doc

    _apply(change)
    return _back(f"/pots/{pot_id}")


@router.post("/pots/{pot_id}/entry", include_in_schema=False)
def pot_entry(
    pot_id: str,
    amount: str = Form(default=""),
    kind: str = Form(default="deposit"),
    on: str = Form(default=""),
    note: str = Form(default=""),
) -> Any:
    """Record a deposit or a spend.

    A spend is stored as a negative amount whatever sign was typed, so "100"
    and "-100" in the spend box both mean the same thing. Getting that wrong
    silently doubles a pot instead of halving it.
    """
    value = abs(forms.amount(amount))
    if value == 0:
        raise InvalidInput("An amount of zero records nothing.")
    signed = -value if kind == "spend" else value
    when = forms.recorded_day(on, _today())

    def change(doc: Document) -> Document:
        if doc.pot(pot_id) is None:
            # Was a silent no-op: the form redirected back as if it had saved.
            raise InvalidInput("That pot no longer exists.", status.HTTP_404_NOT_FOUND)
        doc.pot_entries.append(
            PotEntry(
                pot_id=pot_id,
                on=when,
                amount_pence=signed,
                kind="spend" if kind == "spend" else "deposit",
                note=note.strip(),
            )
        )
        return doc

    _apply(change)
    return _back(f"/pots/{pot_id}")


@router.post("/pots/{pot_id}/entry/{entry_id}/delete", include_in_schema=False)
def pot_entry_delete(pot_id: str, entry_id: str, month: str = Form(default="")) -> Any:
    def change(doc: Document) -> Document:
        doc.pot_entries = [e for e in doc.pot_entries if e.id != entry_id]
        # Any payday run that created it stops claiming it, so re-running that
        # month does not try to remove an entry that is already gone.
        for run in doc.payday_runs:
            if entry_id in run.entry_ids:
                run.entry_ids = [i for i in run.entry_ids if i != entry_id]
        return doc

    _apply(change)
    # Checked, since it lands in the Location header.
    reopen = f"?month={month}" if _MONTH.fullmatch(month) else ""
    return _back(f"/pots/{pot_id}{reopen}")


# --- insights -----------------------------------------------------------------


@dataclass(frozen=True)
class Share:
    """One part of "where the income goes", with its colour."""

    label: str
    amount_pence: int
    percent: int  # of income, whole percent, for the bar's width and label
    css: str  # the part's colour class
    part: str | None  # its breakdown page under /insights/; None for the fold


# The bar's colours, by part (`calc.BAR_PARTS`, validated in that order with
# the grey last). Every other part wears the grey: the list under the bar
# names each, so the swatch only has to say "not one of the four".
_SHARE_CSS = {"debt": "c-debt", "spends": "c-spends", "savings": "c-save", "housing": "c-out"}
_REST_CSS = "c-rest"


def _shares(split: list[calc.IncomeShare]) -> list[Share]:
    return [
        Share(s.label, s.amount_pence, s.percent, _SHARE_CSS.get(s.part or "", _REST_CSS), s.part)
        for s in split
    ]


@router.get("/insights", response_class=HTMLResponse, include_in_schema=False)
def insights_page(request: Request) -> Any:
    doc, _etag = store.load()
    today = _today()
    flows = calc.monthly_flows(doc, today)
    summary = calc.summary(doc)
    split = calc.income_split(summary)
    return templates.TemplateResponse(
        request,
        "insights.html",
        {
            "doc": doc,
            "today": today,
            "flows": flows,
            "balance_chart": charts.balance_chart(flows),
            "health": calc.pot_health(doc, today),
            "summary": summary,
            "split": _shares(split),
            "bar": _shares(calc.income_bar(split, summary.income)),
            "W": charts.WIDTH,
            "H": charts.HEIGHT,
            "LEFT": charts.LEFT,
            "RIGHT": charts.RIGHT,
        },
    )


@router.get("/insights/{part}", response_class=HTMLResponse, include_in_schema=False)
def insights_part_page(request: Request, part: str) -> Any:
    """What makes up one part of "where the income goes", read only."""
    if part not in calc.PLAN_PARTS:
        return _back("/insights")
    doc, _etag = store.load()
    items = calc.plan_breakdown(doc, part)
    return templates.TemplateResponse(
        request,
        "breakdown.html",
        {
            "doc": doc,
            "today": _today(),
            "title": calc.PART_LABELS[part],
            "part": part,
            "items": items,
            "total": sum(i.amount_pence for i in items),
        },
    )


# --- the monthly picture ------------------------------------------------------


@router.get("/monthly", response_class=HTMLResponse, include_in_schema=False)
def monthly_page(request: Request) -> Any:
    doc, _etag = store.load()
    return templates.TemplateResponse(
        request,
        "monthly.html",
        {
            "doc": doc,
            "today": _today(),
            "summary": calc.summary(doc),
            "groups": calc.outgoings_by_category(doc),
        },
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
    doc, _etag = store.load()
    found = _find_line(doc, line_id)
    if found is None:
        return _back("/monthly")
    line, side = found
    return templates.TemplateResponse(
        request, "line.html", {"doc": doc, "today": _today(), "line": line, "side": side}
    )


@router.post("/monthly/{line_id}/edit", include_in_schema=False)
def line_edit(
    line_id: str,
    name: str = Form(default=""),
    amount: str = Form(default=""),
    side: str = Form(...),
    was: str = Form(default=""),
    active: str = Form(default=""),
    category: str | None = Form(default=None),
    purpose: str = Form(default=""),
    debt: str = Form(default=""),
) -> Any:
    """Save a line. `was` is the side the page was rendered with: the line
    moves only when the select was changed from it, so a page opened before
    someone else moved the line doesn't move it back."""
    if side not in ("income", "outgoing"):
        raise InvalidInput("A line is either money in or money out.")
    # None: a page from before the select posts no category, so keep it,
    # unless its purpose names one. `GUESS` clears a chosen one.
    old = _old_page_category(purpose, debt) if category is None else None
    group = _category(category) if category is not None else old
    title = forms.name(name, "A line")
    pence = forms.amount(amount)

    def change(doc: Document) -> Document:
        found = _find_line(doc, line_id)
        if found is None:
            raise InvalidInput("That line no longer exists.", status.HTTP_404_NOT_FOUND)
        line, current = found
        line.name = title
        line.amount_pence = pence
        line.active = bool(active)
        # Only money out has a category (and the purpose kept beside it); a
        # line moved to income loses them rather than carrying what it can't
        # show.
        moving = side != (was or current)
        target = side if moving else current
        if target == "income":
            line.category, line.debt, line.group = None, False, None
        else:
            forms.amount_out(amount, "Money out")
            # Money in only: on money out nothing shows or clears it, a stored
            # one blocks a rollback, and the line would come back switched off.
            line.set_funds_payday(True)
            if category is not None or old is not None:
                line.set_group(group)
        if target != current:
            if current == "income":
                doc.income = [x for x in doc.income if x.id != line_id]
                doc.outgoings.append(line)
            else:
                doc.outgoings = [x for x in doc.outgoings if x.id != line_id]
                doc.income.append(line)
        return doc

    _apply(change)
    return _back("/monthly")


@router.post("/monthly/add", include_in_schema=False)
def monthly_add(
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
    # Money in may be negative (a deduction); money out that is would add to
    # what is spare.
    pence = forms.amount(amount) if kind == "income" else forms.amount_out(amount, "Money out")

    def change(doc: Document) -> Document:
        line = Line(name=title, amount_pence=pence)
        if kind == "income":
            doc.income.append(line)
        else:
            line.set_group(group)
            doc.outgoings.append(line)
        return doc

    _apply(change)
    return _back("/monthly")


@router.post("/monthly/{line_id}/delete", include_in_schema=False)
def monthly_delete(line_id: str) -> Any:
    def change(doc: Document) -> Document:
        doc.income = [line for line in doc.income if line.id != line_id]
        doc.outgoings = [line for line in doc.outgoings if line.id != line_id]
        return doc

    _apply(change)
    return _back("/monthly")


# --- renewals -----------------------------------------------------------------


@router.get("/renewals", response_class=HTMLResponse, include_in_schema=False)
def renewals_page(request: Request) -> Any:
    doc, _etag = store.load()
    today = _today()
    renewals = calc.renewals_by_date(doc, today)
    return templates.TemplateResponse(
        request,
        "renewals.html",
        {
            "doc": doc,
            "today": today,
            "renewals": [(r, calc.days_until(r, today), calc.is_due(r, today)) for r in renewals],
        },
    )


def _expiry(raw: str, rolling: str) -> date | None:
    """Optional, and never kept on a rolling renewal. Years ahead is normal."""
    if rolling or not raw.strip():
        return None
    return forms.day(raw, date(forms.LAST_YEAR, 12, 31))


@router.post("/renewals/add", include_in_schema=False)
def renewal_add(
    kind: str = Form(default=""),
    company: str = Form(default=""),
    expires_on: str = Form(default=""),
    rolling: str = Form(default=""),
    comment: str = Form(default=""),
) -> Any:
    # The name is the only way into a renewal's page, so an unnamed one could
    # never be opened again.
    title = forms.name(kind, "A renewal")
    expires = _expiry(expires_on, rolling)

    def change(doc: Document) -> Document:
        doc.renewals.append(
            Renewal(
                kind=title,
                company=company.strip(),
                expires_on=expires,
                rolling=bool(rolling),
                comment=comment.strip(),
            )
        )
        return doc

    _apply(change)
    return _back("/renewals")


def _find_renewal(doc: Document, renewal_id: str) -> Renewal | None:
    return next((r for r in doc.renewals if r.id == renewal_id), None)


@router.get("/renewals/{renewal_id}", response_class=HTMLResponse, include_in_schema=False)
def renewal_page(request: Request, renewal_id: str) -> Any:
    """One renewal, open for editing: its name in the list links here, as a
    line's does on In / Out."""
    doc, _etag = store.load()
    renewal = _find_renewal(doc, renewal_id)
    if renewal is None:
        return _back("/renewals")
    return templates.TemplateResponse(
        request, "renewal.html", {"doc": doc, "today": _today(), "renewal": renewal}
    )


@router.post("/renewals/{renewal_id}", include_in_schema=False)
def renewal_edit(
    renewal_id: str,
    kind: str = Form(default=""),
    company: str = Form(default=""),
    expires_on: str = Form(default=""),
    rolling: str = Form(default=""),
    notice_days: str = Form(default=""),
    comment: str = Form(default=""),
) -> Any:
    title = forms.name(kind, "A renewal")
    expires = _expiry(expires_on, rolling)
    notice = forms.whole(notice_days, "The days of warning", 0, 3650)

    def change(doc: Document) -> Document:
        renewal = _find_renewal(doc, renewal_id)
        if renewal is None:
            raise InvalidInput("That renewal no longer exists.", status.HTTP_404_NOT_FOUND)
        renewal.kind = title
        renewal.company = company.strip()
        renewal.rolling = bool(rolling)
        renewal.expires_on = expires
        renewal.notice_days = notice
        renewal.comment = comment.strip()
        return doc

    _apply(change)
    return _back("/renewals")


@router.post("/renewals/{renewal_id}/delete", include_in_schema=False)
def renewal_delete(renewal_id: str) -> Any:
    def change(doc: Document) -> Document:
        renewal = _find_renewal(doc, renewal_id)
        if renewal is None:
            raise InvalidInput("That renewal no longer exists.", status.HTTP_404_NOT_FOUND)
        doc.renewals.remove(renewal)
        return doc

    _apply(change)
    return _back("/renewals")


# --- wealth -------------------------------------------------------------------


@router.get("/wealth", response_class=HTMLResponse, include_in_schema=False)
def wealth_page(request: Request) -> Any:
    doc, _etag = store.load()
    today = _today()
    accounts: list[dict[str, Any]] = []
    for account in doc.wealth_accounts:
        history = doc.snapshots_for(account.id)
        latest = doc.latest_snapshot(account.id)
        age = (today - latest.as_of).days if latest else None
        valued = calc.last_valued(history)
        estimate = calc.projected_retirement_value(account, valued, today)
        accounts.append(
            {
                "account": account,
                "latest": latest,
                "valued": valued,
                "projected": calc.last_projected(history),
                "age": age,
                "history": history,
                "sparkline": _sparkline(history),
                "estimate": estimate,
                "change": calc.valuation_change(history),
            }
        )
    # Still-contributing first: the one pension actually growing by choice
    # rather than by market luck is the one worth seeing without scrolling.
    accounts.sort(key=lambda row: not row["account"].still_contributing)
    return templates.TemplateResponse(
        request,
        "wealth.html",
        {
            "doc": doc,
            "today": today,
            "accounts": accounts,
            "total": calc.wealth_total(doc),
            "projection": calc.projection_total(doc),
            "retirement_estimate": calc.retirement_estimate_total(doc, today),
            "stale_after": settings().wealth_stale_days,
        },
    )


@router.post("/wealth/accounts/add", include_in_schema=False)
def wealth_account_add(
    company: str = Form(default=""),
    notes: str = Form(default=""),
    still_contributing: str = Form(default=""),
) -> Any:
    title = forms.name(company, "An account")

    def change(doc: Document) -> Document:
        doc.wealth_accounts.append(
            WealthAccount(
                company=title,
                notes=notes.strip(),
                still_contributing=bool(still_contributing),
            )
        )
        return doc

    _apply(change)
    return _back("/wealth")


@router.post("/wealth/accounts/{account_id}", include_in_schema=False)
def wealth_account_edit(
    account_id: str,
    company: str = Form(default=""),
    notes: str = Form(default=""),
    still_contributing: str = Form(default=""),
    target_retirement_year: str = Form(default=""),
    assumed_growth_rate: str = Form(default=""),
) -> Any:
    title = forms.name(company, "An account")
    year = forms.whole(
        target_retirement_year, "A retirement year", forms.FIRST_YEAR, forms.LAST_YEAR
    )
    growth = forms.rate(assumed_growth_rate)

    def change(doc: Document) -> Document:
        account = doc.account(account_id)
        if account is None or not account.editable:
            return doc
        account.company = title
        account.notes = notes.strip()
        account.still_contributing = bool(still_contributing)
        account.target_retirement_year = year
        account.assumed_growth_rate = growth
        return doc

    _apply(change)
    return _back("/wealth")


@router.post("/wealth/{account_id}/snapshot", include_in_schema=False)
def wealth_snapshot_add(
    account_id: str,
    as_of: str = Form(default=""),
    current: str = Form(default=""),
    projection: str = Form(default=""),
) -> Any:
    """Record this quarter's valuation.

    Appended, never overwritten: the whole reason for the quarterly ritual is
    the trend, and the spreadsheet threw away every previous reading.

    Year growth is no longer typed in: it is worked out from this figure
    against the account's history, inside `change` so a retry after a lost
    write compares against the same history the first attempt did.

    Every figure the account has must be in a newer one: the totals fall back on
    the last known, so a box left blank would pass an old figure off as today's.
    """
    # A day's leeway: the clock is UTC, an hour behind the household in summer.
    when = forms.day(as_of, _today() + timedelta(days=1))
    current_pence = forms.amount_out(current, "A valuation") if current.strip() else None
    projection_pence = forms.amount_out(projection, "A projection") if projection.strip() else None
    if current_pence is None and projection_pence is None:
        raise InvalidInput("Type a figure, or 0 if it is worth nothing.")

    def change(doc: Document) -> Document:
        if doc.account(account_id) is None:
            # Was a silent no-op that redirected back as if it had saved.
            raise InvalidInput("That account no longer exists.", status.HTTP_404_NOT_FOUND)
        history = doc.snapshots_for(account_id)
        newest = not history or history[0].as_of <= when
        for what, figure, before in (
            ("current figure", current_pence, calc.last_valued(history)),
            ("yearly projection", projection_pence, calc.last_projected(history)),
        ):
            if newest and figure is None and before is not None:
                raise InvalidInput(f"The last valuation had a {what}. Type one, or 0.")
        doc.wealth_snapshots.append(
            WealthSnapshot(
                account_id=account_id,
                as_of=when,
                current_pence=current_pence,
                yearly_projection_pence=projection_pence,
                year_growth=(
                    calc.annualised_growth(history, current_pence, when)
                    if current_pence is not None
                    else None
                ),
            )
        )
        return doc

    _apply(change)
    return _back("/wealth")


@router.post("/wealth/{account_id}/snapshot/{snapshot_id}/delete", include_in_schema=False)
def wealth_snapshot_delete(account_id: str, snapshot_id: str) -> Any:
    """Correct a mistyped valuation.

    Matched on both ids rather than just the snapshot's, so a stale form from
    a since-deleted account cannot delete a reading that has since been
    reassigned. Deliberately does not recompute any later snapshot's stored
    `year_growth` — those were worked out against whatever the previous
    reading was at the time, same as the rest of this app's figures.
    """

    def change(doc: Document) -> Document:
        doc.wealth_snapshots = [
            s
            for s in doc.wealth_snapshots
            if not (s.id == snapshot_id and s.account_id == account_id)
        ]
        return doc

    _apply(change)
    return _back("/wealth")


@router.post("/wealth/accounts/{account_id}/delete", include_in_schema=False)
def wealth_account_delete(account_id: str) -> Any:
    def change(doc: Document) -> Document:
        account = doc.account(account_id)
        if account is None or not account.editable:
            return doc
        doc.wealth_accounts = [a for a in doc.wealth_accounts if a.id != account_id]
        # Its snapshots go with it: an orphaned snapshot is invisible in the UI
        # but still counted by nothing, which is worse than being gone.
        doc.wealth_snapshots = [s for s in doc.wealth_snapshots if s.account_id != account_id]
        return doc

    _apply(change)
    return _back("/wealth")


# --- refusals -----------------------------------------------------------------

# The page each form is on, so a refused one can be shown there again. A form
# not listed (a delete has nothing typed to keep) gets the message on its own.
_FORM_PAGES: dict[Callable[..., Any], Callable[..., Any]] = {
    payday_run: payday_form,
    payday_settings_save: payday_form,
    payday_transfer_add: payday_form,
    payday_transfer_delete: payday_form,
    pot_add: pots_page,
    pot_edit: pot_page,
    pot_entry: pot_page,
    monthly_add: monthly_page,
    line_edit: line_page,
    renewal_add: renewals_page,
    renewal_edit: renewal_page,
    wealth_account_add: wealth_page,
    wealth_account_edit: wealth_page,
    wealth_snapshot_add: wealth_page,
}

# The pages themselves, by the first part of every address under them.
SECTIONS = {
    "payday": "Payday",
    "pots": "Savings",
    "monthly": "In / Out",
    "renewals": "Renewals",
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
    """The page a refused form was on, with `message` beside the form and what
    was typed still in it."""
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
