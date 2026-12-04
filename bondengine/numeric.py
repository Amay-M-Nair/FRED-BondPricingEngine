"""Exact arithmetic settings shared by the whole engine.

Year fractions are kept as exact `Fraction`s; money amounts are `Decimal`s computed in one fixed
context (34 significant digits, round-half-even), so results never depend on global state.
"""

from decimal import ROUND_HALF_EVEN, Context, Decimal
from fractions import Fraction

CONTEXT = Context(prec=34, rounding=ROUND_HALF_EVEN)


def to_decimal(value: Fraction | Decimal | int | str) -> Decimal:
    """Convert to a `Decimal` in the engine's context. Floats are refused: they are not exact."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"expected an exact number (str, int, Decimal or Fraction), got {value!r}")
    if isinstance(value, Fraction):
        return CONTEXT.divide(Decimal(value.numerator), Decimal(value.denominator))
    return CONTEXT.create_decimal(value)


def to_fraction(value: Decimal | int | str | Fraction) -> Fraction:
    """Convert an exact number to a `Fraction` without rounding."""
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(f"expected an exact number (str, int, Decimal or Fraction), got {value!r}")
    return Fraction(value)
