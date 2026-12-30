"""What a form posts: reading it, refusing it, and giving it back.

Checks live here rather than in `model.py`, so a document stored before a
check existed still loads.
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta

from fastapi import Request, status

from ..money import format_money, parse_money


class InvalidInput(Exception):
    """A form value that would record something wrong, answered with `status_code`.

    `part` says which part of a long form the message belongs beside."""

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
    """Every field posted."""
    return {name: str(value) for name, value in (await request.form()).items()}


# --- reading one value --------------------------------------------------------


def amount(raw: str) -> int:
    """`parse_money`, refusing a typo or a blank, which it reads as 0."""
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
        raise InvalidInput("That date is too far ahead.")
    if value.year < FIRST_YEAR or value > latest:
        raise InvalidInput(f"Check the year: {value:%-d %b} {value.year:04d} can't be right.")
    return value


def owed(raw: str) -> int | None:
    """A debt's total. Blank is None."""
    if not raw.strip():
        return None
    value = amount(raw)
    if value <= 0:
        raise InvalidInput("The total owed is more than 0, or empty if you don't know it.")
    return value


def optional_day(raw: str) -> date | None:
    """A date that may be years ahead. Blank is None."""
    return day(raw, date(LAST_YEAR, 12, 31)) if raw.strip() else None


def recorded_day(raw: str, today: date) -> date:
    """The date of something that happened, up to a year ahead for early bookings."""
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
    """A percentage like `"5"` as the ratio `calc` expects; None when blank."""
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
    part: str = ""

    def value(self, field_name: str, stored: object = "") -> object:
        if self.posted is None or self._left_alone(field_name):
            return stored
        return self.posted.get(field_name, "")

    def ticked(self, field_name: str, stored: bool = False) -> bool:
        if self.posted is None or self._left_alone(field_name):
            return stored
        return field_name in self.posted

    def _left_alone(self, field_name: str) -> bool:
        """On an edit page, what wasn't typed is shown as it is stored now."""
        posted = self.posted or {}
        was = opened_with(posted).get(field_name)
        if was is None:
            return False
        return not on_page(posted, field_name) or _same(field_name, posted.get(field_name, ""), was)

    def had(self, field_name: str) -> bool:
        """Whether a refused page had the box, so it is shown again with what was typed."""
        return self.posted is not None and on_page(self.posted, field_name)


def form_at(request: Request, action: str) -> FormState:
    """The state of the form posting to `action`. A template global."""
    refusal: Refusal | None = getattr(request.state, "refusal", None)
    if refusal is None or refusal.action != action:
        return FormState()
    return FormState(refusal.message, refusal.posted, refusal.part)


# --- saving an edit page someone else may have changed under --------------------

_LABELS = {
    "name": "Name",
    "monthly": "Monthly amount",
    "purpose": "What it's for",
    "amount": "Amount a month",
    "category": "Category",
    "owed": "Total owed",
    "ends_on": "End date",
    "left_now": "Left now",
    "paid_off": "Paid off",
    "pot_id": "Savings pot",
    "kind": "What",
    "company": "Company",
    "expires_on": "Expires",
    "notice_days": "Days of warning",
    "comment": "Note",
    "line_id": "Money-out line",
    "notes": "Notes",
    "target_retirement_year": "Target retirement year",
    "assumed_growth_rate": "Assumed growth %",
}
_AMOUNTS = {"monthly", "amount", "owed", "left_now"}
_DAYS = {"ends_on", "expires_on"}
# An unticked box posts nothing.
_TICKS = {"counts", "archived", "active", "rolling", "still_contributing", "paid_off"}


def opened_with(posted: Mapping[str, str]) -> dict[str, str]:
    """The boxes as the page was opened with them; nothing from a page without them."""
    try:
        boxes = json.loads(posted.get("loaded", "{}"))
    except ValueError:
        return {}
    return {k: str(v) for k, v in boxes.items()} if isinstance(boxes, dict) else {}


def _same(field_name: str, one: str, other: str) -> bool:
    one, other = one.strip(), other.strip()
    if field_name in _AMOUNTS and one and other:
        try:
            return parse_money(one) == parse_money(other)
        except ValueError:
            return False
    return one == other


def _shown(field_name: str, value: str) -> str:
    if not value:
        return "empty"
    if field_name in _AMOUNTS:
        return format_money(parse_money(value))
    if field_name in _DAYS:
        return f"{date.fromisoformat(value):%-d %b %Y}"
    return value


def described(field_name: str, value: str) -> str:
    return f"{_LABELS[field_name]} {_shown(field_name, value)}"


def on_page(posted: Mapping[str, str], field_name: str) -> bool:
    """Whether the page posted had a box: without it, nobody can have emptied it."""
    if field_name == "paid_off":
        return "has_paid_off" in posted
    return field_name in _TICKS or field_name in posted


def holding(posted: Mapping[str, str], field_names: Collection[str]) -> set[str]:
    """Those of the boxes posted with something in them, so not emptied or unticked."""
    return {k for k in field_names if posted.get(k, "").strip()}


def labels(field_names: Collection[str]) -> str:
    return ", ".join(label for k, label in _LABELS.items() if k in field_names)


def changed(posted: Mapping[str, str], boxes: Mapping[str, str]) -> set[str]:
    """The boxes someone changed on an edit page before posting it."""
    return {
        k
        for k, was in opened_with(posted).items()
        if k in boxes and on_page(posted, k) and not _same(k, posted.get(k, ""), was)
    }


def merged(
    posted: Mapping[str, str],
    boxes: Mapping[str, str],
    names: Mapping[str, str] | None = None,
    *,
    unusable: Collection[str] = (),
    why: str = "",
    cleared: Collection[str] = (),
) -> dict[str, str]:
    """What an edit page posted, with every box left alone as it is stored now (`boxes`).

    So a page opened before someone else's save keeps that. A box both changed is
    refused, saying what it is now: by its name in `names`, where it holds an id.

    `unusable` are typed boxes the save would drop, refused however often it is pressed,
    with `why`. `cleared` are boxes the save empties, a clash if someone else filled them.
    """
    was = opened_with(posted)
    if not was:
        return dict(posted)
    typed = changed(posted, boxes)
    clashes = [
        k
        for k in boxes
        if not _same(k, boxes[k], was.get(k, ""))
        and (not _same(k, boxes[k], posted.get(k, "")) if k in typed else k in cleared and boxes[k])
    ]
    # Said together: the page shown again counts as having seen every change.
    reasons = [why] if unusable else []
    if clashes:
        now = [
            f"{_LABELS[k]} is now {(names or {}).get(k) or _shown(k, boxes[k])}" for k in clashes
        ]
        told = f"this was changed after you opened it. {', '.join(now)}."
        if set(clashes) - set(unusable):
            told += " Save again to use what you typed instead."
        reasons = [told, *(r[:1].upper() + r[1:] for r in reasons)]
    if reasons:
        raise InvalidInput(f"Not saved: {' '.join(reasons)}", status.HTTP_409_CONFLICT)
    result = dict(posted)
    for field_name in (was.keys() & boxes.keys()) - typed:
        if field_name in posted or (field_name in _TICKS and boxes[field_name]):
            result[field_name] = boxes[field_name]
        if field_name in _TICKS and not boxes[field_name]:
            result.pop(field_name, None)
    return result


# --- the payday page's one form -----------------------------------------------


@dataclass(frozen=True)
class PaydayPost:
    """What the payday page posted, all of it from one form.

    The page carries the values it was opened with (`loaded`), and only what
    differs from them counts as typed, so a stale tab can't undo another's
    changes.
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
        """Whether a money-in line was switched on or off, or None if left alone.
        Each row posts an `income_<id>` marker, as an unticked box posts nothing."""
        if f"income_{line_id}" not in self.posted:
            return None
        on = f"funds_{line_id}" in self.posted
        return None if self.loaded.get(f"funds_{line_id}") == ("1" if on else "") else on

    def top_ups(self) -> PaydayPost:
        """Only the payday itself: the date, the month, the amounts and the run shown."""
        kept = ("on", "month", "years", "seen")
        return PaydayPost(
            {k: v for k, v in self.posted.items() if k in kept or _is_top_up(k)},
            self.loaded,
        )

    @property
    def has_top_ups(self) -> bool:
        """Whether a payday was typed that no button has recorded."""
        return any(self.typed(k) is not None for k in self.posted if k == "on" or _is_top_up(k))

    @property
    def adds_transfer(self) -> bool:
        return any(self.posted.get(k, "").strip() for k in ("label", "amount", "note"))


def _is_top_up(field_name: str) -> bool:
    return field_name.startswith("amount_")
