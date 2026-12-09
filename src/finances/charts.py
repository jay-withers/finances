"""Chart geometry for the insights page, drawn as inline SVG by the templates.

Server-side, with no charting library or CDN script (and so no CSP exception).
Coordinates are floats; the money they label stays integer pence.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from .calc import MonthFlow
from .money import format_money

Format = Callable[[int], str]

# The SVG stretches to the card and labels are HTML placed over it, so text
# stays the page's size at any width.
WIDTH = 640
HEIGHT = 200
LEFT = 60  # a gutter for the tick labels, so they never sit on a mark
RIGHT = 4
TOP = 10  # half a tick label, which is centred on its gridline
BOTTOM = 4


def compact(pence: int) -> str:
    """An axis label: `£0`, `£750`, `£1.5k`, `£12k`, `£1.2m`. Whole pounds only."""
    sign = "-" if pence < 0 else ""
    pounds = abs(pence) // 100
    if pounds < 1_000:
        return f"{sign}£{pounds}"
    # 999,500 would round to "1000k", so it is already a million.
    size, suffix = (1_000_000, "m") if pounds >= 999_500 else (1_000, "k")
    whole, fraction = divmod((pounds * 10 + size // 2) // size, 10)
    if whole >= 100 or not fraction:
        return f"{sign}£{(pounds + size // 2) // size}{suffix}"
    return f"{sign}£{whole}.{fraction}{suffix}"


def nice_ticks(low: int, high: int, count: int = 4) -> list[int]:
    """Round tick values in pence spanning `low`..`high`, zero included, in 1/2/2.5/5 steps."""
    low, high = min(low, 0), max(high, 0)
    if low == high:
        high = 10_000  # an empty chart still gets an axis: £0 to £100
    magnitude = 100  # £1
    while True:
        # No £2.50 steps: the labels are whole pounds, so they'd read £2, £5, £7.
        for multiple in (10, 20, 50) if magnitude == 100 else (10, 20, 25, 50):
            step = magnitude * multiple // 10
            first = (low // step) * step
            last = -(-high // step) * step
            if (last - first) // step <= count:
                return list(range(first, last + 1, step))
        magnitude *= 10


@dataclass(frozen=True)
class Tick:
    y: float
    label: str

    @property
    def percent(self) -> float:
        """Its height as a percentage of the chart's, for the HTML label."""
        return round(self.y * 100 / HEIGHT, 2)


@dataclass(frozen=True)
class Slot:
    """One month's column of the chart: where it sits, and what hovering says."""

    month: date
    x: float  # centre
    left: float  # the hover target spans the whole slot
    width: float
    label: str  # the month, shown under every other slot on a phone-width chart
    # where it sits, as a percentage of the chart's width, for the HTML labels
    percent: float
    show_label: bool
    tip: str


@dataclass(frozen=True)
class Point:
    x: float
    y: float

    @property
    def left(self) -> float:
        return round(self.x * 100 / WIDTH, 2)

    @property
    def top(self) -> float:
        return round(self.y * 100 / HEIGHT, 2)


@dataclass(frozen=True)
class Chart:
    ticks: list[Tick]
    slots: list[Slot]
    baseline: float  # y of £0
    line: str = ""  # an SVG path
    area: str = ""  # the wash under the line, closed to the baseline
    points: tuple[Point, ...] = ()


def _scale(ticks: list[int]) -> Callable[[int], float]:
    low, high = ticks[0], ticks[-1]
    plot = HEIGHT - TOP - BOTTOM

    def y(pence: int) -> float:
        return round(TOP + (high - pence) * plot / (high - low), 2)

    return y


def _slots(flows: list[MonthFlow], tips: list[str]) -> list[Slot]:
    width = (WIDTH - LEFT - RIGHT) / max(len(flows), 1)
    # Twelve labels don't fit a phone: every other one, and always the newest.
    newest = len(flows) - 1
    return [
        Slot(
            month=flow.month,
            x=round(LEFT + width * (i + 0.5), 2),
            left=round(LEFT + width * i, 2),
            width=round(width, 2),
            label=flow.month.strftime("%b"),
            percent=round((LEFT + width * (i + 0.5)) * 100 / WIDTH, 2),
            show_label=(newest - i) % 2 == 0,
            tip=tip,
        )
        for i, (flow, tip) in enumerate(zip(flows, tips, strict=True))
    ]


def balance_chart(flows: list[MonthFlow], fmt: Format = format_money) -> Chart:
    """Every pot's balance at each month's end, as one line."""
    values = [f.closing for f in flows]
    ticks = nice_ticks(min(values, default=0), max(values, default=0))
    y = _scale(ticks)
    slots = _slots(flows, [f"{f.month:%B %Y}: {fmt(f.closing)}" for f in flows])
    points = tuple(Point(s.x, y(v)) for s, v in zip(slots, values, strict=True))
    line = " ".join(f"{'M' if i == 0 else 'L'}{p.x},{p.y}" for i, p in enumerate(points))
    # Down to £0, or the lowest tick when the balance went below zero.
    base = y(ticks[0])
    area = f"{line} L{points[-1].x},{base} L{points[0].x},{base} Z" if points else ""
    return Chart(
        ticks=[Tick(y(t), compact(t)) for t in ticks],
        slots=slots,
        baseline=y(0),
        line=line,
        area=area,
        points=points,
    )
