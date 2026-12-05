"""Pricing on a curve, and a bond's spread over the Treasury curve: Z-, G- and I-spread.

**Cash flows** come from the reference pricer (`setup`), so ex-coupon periods, amortization and
stubs are handled exactly as in the Pricer. Each flow is discounted from its actual
(business-day adjusted) payment date, at t = days from settlement / 365 years, on a curve
anchored at the settlement date.

- **Model price**: the dirty price on the curve, sum of amount x DF(t).
- **Z-spread** (zero-volatility spread): the constant z, continuously compounded, that makes
  sum of amount x DF(t) x exp(-z t) equal the market dirty price. It uses the whole curve.
- **G-spread**: the bond's yield (street convention) minus the Treasury par yield interpolated
  linearly at the bond's maturity. Both are semiannual bond-equivalent yields.
- **I-spread**: the bond's yield minus the swap rate interpolated linearly at its maturity. FRED
  publishes no swap rates, so the swap quotes are an input; the spread is a plain difference
  of the two quoted rates.

Floating-rate notes are priced by discount margin instead (see `reference.price_frn`).
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import numpy as np
from scipy.optimize import brentq

from ..curves.fred import CurveQuotes
from ..curves.interp import Curve, year_fraction
from ..instruments.termsheet import InstrumentType, TermSheet
from ..numeric import CONTEXT, to_decimal
from .reference import PricingError, PricingSetup, YieldConvention, setup, solve_yield

Z_SPREAD_BOUNDS = (-0.5, 1.0)


@dataclass(frozen=True)
class CurveBond:
    """A bond's remaining cash flows (per 100 outstanding) and their times on a curve."""

    termsheet: TermSheet
    settlement: date
    payment_dates: tuple[date, ...]
    amounts: np.ndarray  # per 100 outstanding
    times: np.ndarray  # years from settlement, ACT/365F
    accrued: float  # per 100
    reference: PricingSetup  # street-convention setup, for the yield

    @property
    def years_to_maturity(self) -> float:
        return float(year_fraction((self.termsheet.maturity_date - self.settlement).days))

    def dirty(self, curve: Curve, z: float = 0.0) -> float:
        df = curve.discount(self.times) * np.exp(-z * self.times)
        return float(np.dot(self.amounts, df))

    def clean(self, curve: Curve, z: float = 0.0) -> float:
        return self.dirty(curve, z) - self.accrued


def curve_bond(ts: TermSheet, settlement: date) -> CurveBond:
    if ts.type is InstrumentType.FRN:
        raise PricingError("curve pricing covers fixed-rate, zero-coupon and amortizing bonds; "
                           "price a floating-rate note by discount margin")
    s = setup(ts, settlement, YieldConvention.STREET)
    amounts = np.array([float(CONTEXT.multiply(f.amount, s.scale)) for f in s.flows])
    days = np.array([(f.payment_date - settlement).days for f in s.flows])
    return CurveBond(ts, settlement, tuple(f.payment_date for f in s.flows), amounts,
                     year_fraction(days), float(s.accrued), s)


def z_spread(bond: CurveBond, curve: Curve, clean_price: float) -> float:
    """Continuously compounded spread over the curve that reprices the bond at `clean_price`."""
    target = clean_price + bond.accrued
    lo, hi = Z_SPREAD_BOUNDS
    f = lambda z: bond.dirty(curve, z) - target  # noqa: E731
    if f(lo) * f(hi) > 0:
        raise PricingError(f"no Z-spread between {lo:.0%} and {hi:.0%} gives a clean price of "
                           f"{clean_price}")
    return brentq(f, lo, hi, xtol=1e-14, rtol=4 * np.finfo(float).eps, maxiter=200)


def street_yield(bond: CurveBond, clean_price: float | Decimal | str) -> float:
    s = bond.reference
    target = CONTEXT.add(to_decimal(str(clean_price)), s.accrued)
    return float(solve_yield(s, target))


@dataclass(frozen=True)
class Spreads:
    clean_price: float  # market, per 100
    model_clean: float  # on the curve, Z = 0
    model_dirty: float
    yield_: float  # street yield at the market price
    z_spread: float
    benchmark_yield: float  # Treasury par yield at the bond's maturity
    g_spread: float
    swap_rate: float | None
    i_spread: float | None
    years: float


def spreads(bond: CurveBond, curve: Curve, quotes: CurveQuotes, clean_price: float,
            swaps: CurveQuotes | None = None) -> Spreads:
    y = street_yield(bond, clean_price)
    years = bond.years_to_maturity
    benchmark = quotes.interpolated(years)
    swap = swaps.interpolated(years) if swaps is not None else None
    return Spreads(
        clean_price=clean_price,
        model_clean=bond.clean(curve),
        model_dirty=bond.dirty(curve),
        yield_=y,
        z_spread=z_spread(bond, curve, clean_price),
        benchmark_yield=benchmark,
        g_spread=y - benchmark,
        swap_rate=swap,
        i_spread=None if swap is None else y - swap,
        years=years,
    )
