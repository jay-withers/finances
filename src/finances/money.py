"""Money, as integer pence: exact, unlike float, and unlike `Decimal` it can't mix silently."""

from __future__ import annotations

from decimal import Decimal

__all__ = ["format_money", "format_pounds", "parse_money"]


def parse_money(value: str | int | float | Decimal | None) -> int:
    """Pence from anything a form field or a spreadsheet cell might hold.

    Blank, None and whitespace are 0. A float goes through `str()`, so 38.97
    becomes 3897, not 3896.
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        # bool is an int, so this comes first or True would read as £1.
        raise ValueError(f"not an amount: {value!r}")
    if isinstance(value, int):
        return value * 100

    if isinstance(value, float):
        # str() first: Decimal(38.97) is the binary approximation.
        text = str(value)
    elif isinstance(value, Decimal):
        text = str(value)
    else:
        text = value.strip().replace(",", "").replace("£", "").replace(" ", "")
        if text in {"", "-", "."}:
            return 0

    try:
        return int((Decimal(text) * 100).quantize(Decimal("1")))
    # ArithmeticError: "1e999999999" raises decimal.Overflow, not InvalidOperation.
    except (ArithmeticError, ValueError) as exc:
        raise ValueError(f"not an amount: {value!r}") from exc


def format_money(pence: int) -> str:
    """`"£1,234.56"`, or `"£450"` when the amount is whole pounds."""
    sign = "-" if pence < 0 else ""
    pounds, remainder = divmod(abs(pence), 100)
    if remainder:
        return f"{sign}£{pounds:,}.{remainder:02d}"
    return f"{sign}£{pounds:,}"


def format_pounds(pence: int) -> str:
    """`"1234.56"`: the bare number for a form's `value` attribute."""
    sign = "-" if pence < 0 else ""
    pounds, remainder = divmod(abs(pence), 100)
    return f"{sign}{pounds}.{remainder:02d}"
