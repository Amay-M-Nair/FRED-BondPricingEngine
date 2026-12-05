"""Price sensitivities to the yield: duration, convexity, DV01 and price elasticity.

All measures use the dirty price P(y) per 100. Each is computed twice: analytically from the
derivatives of the discount factors, and by central finite differences that reprice the bond at
y +/- h. The two must agree; the tests check it.

- **Modified duration** D = -(1/P) dP/dy: the % price change per unit change in yield.
- **Macaulay duration**: the present-value-weighted average time to the cash flows, in years
  (fixed-rate and zero-coupon bonds).
- **Price elasticity** e = d ln P / d ln(1 + y/f) = -f (1 + y/f) D. With compounding throughout,
  e is exactly minus the Macaulay duration in coupon periods: Macaulay duration is the
  elasticity of price with respect to (1 + y/f).
- **Convexity** C = (1/P) d2P/dy2.
- **DV01** = -dP/dy x 0.0001: the price change (per 100) for a one basis point fall in yield.

For a floating-rate note the "yield" is the discount margin, so D is the spread duration and
DV01 the price change for one basis point of discount margin; Macaulay duration is not shown.
"""

from dataclasses import dataclass
from decimal import Decimal

from ..instruments.termsheet import InstrumentType
from ..numeric import CONTEXT
from ..pricing.reference import BondPrice, first_derivative, second_derivative

BASIS_POINT = Decimal("0.0001")
FINITE_DIFFERENCE_STEP = Decimal("1e-8")


@dataclass(frozen=True)
class Measures:
    modified_duration: Decimal
    convexity: Decimal
    dv01: Decimal
    price_elasticity: Decimal | None
    macaulay_duration: Decimal | None


@dataclass(frozen=True)
class Sensitivities:
    analytic: Measures
    finite_difference: Measures
    step: Decimal  # yield bump used for the finite differences


def sensitivities(bp: BondPrice, step: Decimal = FINITE_DIFFERENCE_STEP) -> Sensitivities:
    s, y, p = bp.setup, bp.yield_, bp.dirty
    d1 = first_derivative(s, y)
    d2 = second_derivative(s, y)
    up = s.dirty_price(CONTEXT.add(y, step))
    down = s.dirty_price(CONTEXT.subtract(y, step))
    fd1 = CONTEXT.divide(CONTEXT.subtract(up, down), CONTEXT.multiply(Decimal(2), step))
    fd2 = CONTEXT.divide(CONTEXT.add(CONTEXT.subtract(up, CONTEXT.multiply(Decimal(2), p)), down),
                         CONTEXT.multiply(step, step))
    return Sensitivities(_measures(bp, d1, d2), _measures(bp, fd1, fd2), step)


def _measures(bp: BondPrice, d1: Decimal, d2: Decimal) -> Measures:
    s, y, p = bp.setup, bp.yield_, bp.dirty
    modified = CONTEXT.divide(CONTEXT.minus(d1), p)
    floating = bp.termsheet.type is InstrumentType.FRN
    f = Decimal(s.frequency)
    growth = CONTEXT.add(Decimal(1), CONTEXT.divide(y, f))
    elasticity = None if floating else CONTEXT.multiply(
        CONTEXT.multiply(CONTEXT.minus(f), growth), modified)
    macaulay = None if floating else _macaulay(bp)
    return Measures(
        modified_duration=modified,
        convexity=CONTEXT.divide(d2, p),
        dv01=CONTEXT.multiply(CONTEXT.minus(d1), BASIS_POINT),
        price_elasticity=elasticity,
        macaulay_duration=macaulay,
    )


def _macaulay(bp: BondPrice) -> Decimal:
    """Present-value-weighted average time to payment, in years (t / f per flow)."""
    f = Decimal(bp.setup.frequency)
    weighted = Decimal(0)
    for flow in bp.flows:
        years = CONTEXT.divide(flow.periods, f)
        weighted = CONTEXT.add(weighted, CONTEXT.multiply(years, flow.present_value))
    return CONTEXT.divide(weighted, bp.dirty)
