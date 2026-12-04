"""Curve risk: key-rate durations, and effective duration and convexity under curve shifts.

Each measure moves the **quoted par yields**, rebootstraps the curve with the same
interpolation, and reprices the bond at its unchanged Z-spread (central differences):

- **Key-rate duration** at tenor k: only quote k moves, by +/- 1 bp.
  KRD_k = -(P(+) - P(-)) / (2 P bump). Bumping one par quote and rebootstrapping moves the zero
  curve mostly around that tenor, so the KRDs split the bond's rate risk along the curve.
- **Effective duration and convexity**: every quote moves by the same amount (a parallel shift).
  For a local interpolation the key-rate durations add up to the effective duration (to first
  order). The monotone cubic's slope limiter is not differentiable where the quotes have a
  local extremum (a hump at 20Y, say), so there the sum is close but not exact (about 1e-4).
- **Twist duration**: a steepener that lowers the short end by half the twist and raises the
  long end by half, moving linearly between a short and a long pivot tenor (2Y and 10Y by
  default) and flat beyond them. It is minus the percentage price change per unit of
  steepening: positive for a bond that loses when the curve steepens.

KR01 is the price change per 100 for a 1 bp rise in that one quote (like DV01).
"""

from dataclasses import dataclass
from decimal import Decimal

from ..curves.bootstrap import bootstrap
from ..curves.fred import CurveQuotes
from ..curves.interp import InterpolatedCurve, Interpolation
from ..pricing.spreads import CurveBond

BASIS_POINT = Decimal("0.0001")
EFFECTIVE_SHIFT = Decimal("0.0010")  # 10 bp parallel shift for effective duration/convexity
TWIST = Decimal("0.0010")  # 10 bp steepening


@dataclass(frozen=True)
class KeyRate:
    label: str
    years: float
    duration: float
    kr01: float  # price change per 100 for +1 bp in this quote


@dataclass(frozen=True)
class CurveRisk:
    dirty: float
    z_spread: float
    key_rates: tuple[KeyRate, ...]
    effective_duration: float
    effective_convexity: float
    twist_duration: float
    shift: float  # parallel shift used, decimal
    twist: float  # steepening used, decimal
    twist_pivots: tuple[str, str]

    @property
    def key_rate_total(self) -> float:
        return sum(k.duration for k in self.key_rates)


def twist_bumps(quotes: CurveQuotes, amount: Decimal, short: str = "2Y",
                long: str = "10Y") -> dict[str, Decimal]:
    """Per-tenor bumps of a steepener of size `amount` pivoting between `short` and `long`."""
    years = {t.label: t.years for t in quotes.tenors}
    if short not in years or long not in years or years[short] >= years[long]:
        raise ValueError(f"twist pivots {short} and {long} must be quoted tenors, short first")
    a, b = years[short], years[long]
    half = amount / 2
    out = {}
    for t in quotes.tenors:
        w = min(max((t.years - a) / (b - a), 0), 1)  # 0 at or before short, 1 at or after long
        out[t.label] = -half + amount * Decimal(w.numerator) / Decimal(w.denominator)
    return out


def _price(bond: CurveBond, quotes: CurveQuotes, method: Interpolation, z: float,
           base: InterpolatedCurve) -> float:
    return bond.dirty(bootstrap(quotes, method, initial=base).curve, z)


def curve_risk(bond: CurveBond, quotes: CurveQuotes, method: Interpolation, z: float = 0.0, *,
               bump: Decimal = BASIS_POINT, shift: Decimal = EFFECTIVE_SHIFT,
               twist: Decimal = TWIST, pivots: tuple[str, str] = ("2Y", "10Y")) -> CurveRisk:
    base = bootstrap(quotes, method).curve
    p = bond.dirty(base, z)
    h = float(bump)

    key_rates = []
    for tenor in quotes.tenors:
        up = _price(bond, quotes.shifted({tenor.label: bump}), method, z, base)
        down = _price(bond, quotes.shifted({tenor.label: -bump}), method, z, base)
        key_rates.append(KeyRate(tenor.label, tenor.t, -(up - down) / (2 * p * h),
                                 (up - down) / 2))

    up = _price(bond, quotes.shifted(shift), method, z, base)
    down = _price(bond, quotes.shifted(-shift), method, z, base)
    s = float(shift)
    duration = -(up - down) / (2 * p * s)
    convexity = (up + down - 2 * p) / (p * s * s)

    bumps = twist_bumps(quotes, twist, *pivots)
    steep = _price(bond, quotes.shifted(bumps), method, z, base)
    flat = _price(bond, quotes.shifted({k: -v for k, v in bumps.items()}), method, z, base)
    twist_duration = -(steep - flat) / (2 * p * float(twist))

    return CurveRisk(p, z, tuple(key_rates), duration, convexity, twist_duration, s,
                     float(twist), pivots)
