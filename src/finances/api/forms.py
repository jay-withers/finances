"""What a form posts: reading it, refusing it, and giving it back.

**A value that would record something wrong is refused, never guessed at.** The
checks live here, at the form, and not in `model.py`: a document stored before
a check existed must still load.

A refusal raises `InvalidInput`. A browser gets the page the form was on, with
the reason beside the form and everything typed still in it
(`routes.refused_page`), which is what `form_at` is for in a template. Nothing
here needs JavaScript.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta

from fastapi import Request, status

from ..money import parse_money


class InvalidInput(Exception):
    """A form value that would record something wrong. Handled in
    main.create_app, which answers with `status_code` and the message, so
    whoever typed it sees it was not recorded.

    `part` says which part of a long form (the payday page's) the message
    belongs beside."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_422_UNPROCESSABLE_CONTENT,
        part: str = "",
    ):
        super().__init__(message)
        self.status_code = status_code
        self.part = part


@contextmanager
def part(name: str) -> Iterator[None]:
    """Say which part of the form anything refused inside belongs to."""
    try:
        yield
    except InvalidInput as exc:
        exc.part = name
        raise


async def posted(request: Request) -> dict[str, str]:
    """Every field posted. Starlette keeps it, so it can be read again after
    the route has."""
    return {name: str(value) for name, value in (await request.form()).items()}


# --- reading one value --------------------------------------------------------


def amount(raw: str) -> int:
    """`parse_money`, refusing a typo. Blank is refused too: `parse_money`
    reads it as 0, which here would wipe the figure that was in the box."""
    if not raw.strip():
        raise InvalidInput("Type an amount, or 0 for nothing.")
    try:
        if not any(c.isdigit() for c in raw):  # "-" and "." are 0 to parse_money
            raise ValueError(raw)
        return parse_money(raw)
    except ValueError as exc:
        raise InvalidInput("That amount isn't a number.") from exc


def amount_out(raw: str, what: str) -> int:
    """An amount that only ever moves one way, so it can't be negative."""
    value = amount(raw)
    if value < 0:
        raise InvalidInput(f"{what} can't be negative.")
    return value


def name(raw: str, what: str) -> str:
    """A name, trimmed. `required` in the page lets spaces through."""
    text = raw.strip()
    if not text:
        raise InvalidInput(f"{what} needs a name.")
    return text


# The oldest date any form takes: a year typed as 26 arrives as 0026.
FIRST_YEAR = 2000
LAST_YEAR = 2100


def day(raw: str, latest: date) -> date:
    """A date, refused when missing, unreadable or in an unlikely year."""
    if not raw.strip():
        raise InvalidInput("Pick a date.")
    try:
        value = date.fromisoformat(raw)
    except ValueError as exc:
        raise InvalidInput("That isn't a date.") from exc
    if value > latest and value.year == latest.year:
        raise InvalidInput(f"That date can't be after {latest:%-d %b %Y}.")
    if value.year < FIRST_YEAR or value > latest:
        raise InvalidInput(f"Check the year: {value:%-d %b} {value.year:04d} can't be right.")
    return value


def recorded_day(raw: str, today: date) -> date:
    """The date of something that happened. Up to a year ahead, so a payday
    or a booking can be put in early."""
    return day(raw, today + timedelta(days=365))


def whole(raw: str, what: str, low: int, high: int) -> int | None:
    """An optional whole number. Blank is None."""
    if not raw.strip():
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise InvalidInput(f"{what} is a whole number.") from exc
    if not low <= value <= high:
        raise InvalidInput(f"{what} is between {low} and {high}.")
    return value


def rate(raw: str) -> float | None:
    """A percentage like `"5"` or `"-2.5"` as the ratio `calc` expects. Blank
    is None, an optional override left off."""
    if not raw.strip():
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not abs(value) <= 100:  # so nan is refused too
        raise InvalidInput("Assumed growth is a percentage, such as 5.")
    return value / 100


# --- giving a refused form back -----------------------------------------------


@dataclass(frozen=True)
class Refusal:
    """A post that was refused, for the page being shown again."""

    action: str
    message: str
    part: str
    posted: Mapping[str, str]


@dataclass(frozen=True)
class FormState:
    """One form on a page: as stored, or as it was typed when it was refused."""

    error: str = ""
    posted: Mapping[str, str] | None = None

    def value(self, field_name: str, stored: object = "") -> object:
        return stored if self.posted is None else self.posted.get(field_name, "")

    def ticked(self, field_name: str, stored: bool = False) -> bool:
        return stored if self.posted is None else field_name in self.posted


def form_at(request: Request, action: str) -> FormState:
    """The state of the form posting to `action`. A template global."""
    refusal: Refusal | None = getattr(request.state, "refusal", None)
    if refusal is None or refusal.action != action:
        return FormState()
    return FormState(refusal.message, refusal.posted)


# --- the payday page's one form -----------------------------------------------


@dataclass(frozen=True)
class PaydayPost:
    """What the payday page posted. It is one form, so that no button can drop
    what was typed beside another: every button posts all of it.

    That makes a page left open dangerous, since it would put back everything
    another tab had changed. So the page carries the values it was opened with
    (`loaded`), and only what differs from them counts as typed. A post without
    it is taken at its word.
    """

    posted: Mapping[str, str]
    loaded: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def read(cls, posted: Mapping[str, str]) -> PaydayPost:
        try:
            loaded = json.loads(posted.get("loaded", "{}"))
        except ValueError:
            loaded = {}
        return cls(posted, loaded if isinstance(loaded, dict) else {})

    def typed(self, field_name: str) -> str | None:
        """What was typed in a box, or None if it was left as it was."""
        value = self.posted.get(field_name)
        return None if value == self.loaded.get(field_name) else value

    def switched(self, line_id: str) -> bool | None:
        """Whether a money-in line was switched on or off, or None if it was
        left alone. An unticked box posts nothing, so each row also posts an
        `income_<id>` marker to say it was on the form."""
        if f"income_{line_id}" not in self.posted:
            return None
        on = f"funds_{line_id}" in self.posted
        return None if self.loaded.get(f"funds_{line_id}") == ("1" if on else "") else on

    def top_ups(self) -> PaydayPost:
        """Only the payday itself: the date, the amounts and the run shown."""
        return PaydayPost(
            {k: v for k, v in self.posted.items() if k in ("on", "seen") or _is_top_up(k)},
            self.loaded,
        )

    @property
    def has_top_ups(self) -> bool:
        """Whether a payday was typed that no button has recorded."""
        return any(self.typed(k) is not None for k in self.posted if k == "on" or _is_top_up(k))


def _is_top_up(field_name: str) -> bool:
    return field_name.startswith("amount_")
