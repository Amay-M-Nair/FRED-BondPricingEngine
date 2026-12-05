"""Vectorised kernels over a `BondTensor`: prices, yields, risk, curve prices, Z-spreads.

Each kernel works on whole arrays of bonds at once (NumPy, float64) and must agree with the
exact `Decimal` reference engine: prices to 1e-10 per 100 and yields to 1e-8 (the tests check
it on thousands of random bonds).

For one bond with yield y, coupon frequency f and simple factor s (see `tensor`), write
g = ln(1 + y/f), u = 1 + s y and x_j = exp(-e_j g), so DF_j = x_j / u. With the row sums

    S0 = sum a x,   S1 = sum a x e,   S2 = sum a x e^2,

the price and its derivatives are

    P   = S0 / u
    P'  = -S1 / ((f + y) u) - s S0 / u^2
    P'' = (S1 + S2) / ((f + y)^2 u) + 2 s S1 / ((f + y) u^2) + 2 s^2 S0 / u^3

so a full price-and-risk pass costs one exponential per cash flow.

**Determinism.** Row sums run left to right in a fixed order (one column at a time, over
column-major arrays, which is as fast as NumPy's own sum), so trailing zero padding cannot
change a result: a bond gets bit-identical numbers whatever chunk it is priced in and however
wide that chunk's padding is.

**Yield solving** is Newton's method on all bonds at once, each kept inside its own bracket
[lo, hi] (price(lo) >= target >= price(hi)); a bond whose Newton step leaves its bracket takes a
bisection step instead. Bonds drop out of the working set as they converge: Newton converges
quadratically, so once a Newton step is below 1e-9 the next would be about 1e-18 and the bond
stops there.

**Curves.** Payment times are whole days from settlement, so a curve's discount factors are
computed once per distinct day (a table at most a few thousand long) and looked up.
"""

from dataclasses import dataclass

import numpy as np

from ..curves.interp import DAYS_PER_YEAR, Curve
from .tensor import BondTensor

BASIS_POINT = 1e-4
MAX_ITERATIONS = 200
NEWTON_FINAL = 1e-9  # a Newton step this small (relative) is the last one needed
Z_BOUNDS = (-0.5, 1.0)


def rowsum(x: np.ndarray) -> np.ndarray:
    """Row sums in a fixed sequential order (padding-independent; see the module docstring)."""
    total = x[:, 0].copy()
    for j in range(1, x.shape[1]):
        total += x[:, j]
    return total


def _growth(T: BondTensor, y: np.ndarray, rows) -> np.ndarray:
    """g = ln(1 + y/f) per bond; 0 where y <= -f (only simple-interest bonds go there)."""
    f = T.frequency[rows]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(y > -f, np.log1p(y / f), 0.0)


def _x(T: BondTensor, g: np.ndarray, rows) -> np.ndarray:
    with np.errstate(over="ignore"):
        return np.exp(T.exponent[rows] * -g[:, None])


def _pv(T: BondTensor, x: np.ndarray, rows) -> np.ndarray:
    with np.errstate(invalid="ignore", over="ignore"):
        return T.amounts[rows] * x  # inf x 0 (an empty coupon at an extreme yield) is NaN


def dirty_price(T: BondTensor, y, rows=slice(None)) -> np.ndarray:
    y = np.asarray(y, dtype=float)
    u = 1.0 + T.simple[rows] * y
    with np.errstate(over="ignore", invalid="ignore"):
        return rowsum(_pv(T, _x(T, _growth(T, y, rows), rows), rows)) / u


def _price_and_slope(T: BondTensor, y: np.ndarray, rows) -> tuple[np.ndarray, np.ndarray]:
    s, f = T.simple[rows], T.frequency[rows]
    u = 1.0 + s * y
    pv = _pv(T, _x(T, _growth(T, y, rows), rows), rows)
    s0 = rowsum(pv)
    s1 = rowsum(pv * T.exponent[rows])
    return s0 / u, -s1 / ((f + y) * u) - s * s0 / (u * u)


@dataclass(frozen=True)
class Risk:
    """Per-bond results (arrays of length n). Prices per 100 of outstanding principal."""

    yield_: np.ndarray
    dirty: np.ndarray
    clean: np.ndarray
    accrued: np.ndarray
    modified_duration: np.ndarray
    macaulay_duration: np.ndarray  # years
    convexity: np.ndarray
    dv01: np.ndarray  # price change per 100 for a 1 bp fall in yield
    price_elasticity: np.ndarray  # d ln P / d ln(1 + y/f) = -f (1 + y/f) D


def risk(T: BondTensor, y) -> Risk:
    y = np.asarray(y, dtype=float)
    rows = slice(None)
    s, f = T.simple, T.frequency
    u = 1.0 + s * y
    pv = _pv(T, _x(T, _growth(T, y, rows), rows), rows)
    s0 = rowsum(pv)
    pe = pv * T.exponent
    s1 = rowsum(pe)
    s2 = rowsum(pe * T.exponent)
    st = rowsum(pv * T.periods)
    fy = f + y
    p = s0 / u
    d1 = -s1 / (fy * u) - s * s0 / (u * u)
    d2 = (s1 + s2) / (fy * fy * u) + 2 * s * s1 / (fy * u * u) + 2 * s * s * s0 / (u * u * u)
    modified = -d1 / p
    return Risk(
        yield_=y,
        dirty=p,
        clean=p - T.accrued,
        accrued=T.accrued,
        modified_duration=modified,
        macaulay_duration=st / (u * f * p),
        convexity=d2 / p,
        dv01=-d1 * BASIS_POINT,
        price_elasticity=-f * (1.0 + y / f) * modified,
    )


def lowest_yield(T: BondTensor) -> np.ndarray:
    """Per bond, a yield just above where a discount base reaches zero (as the reference)."""
    with np.errstate(divide="ignore"):
        simple_limit = np.where(T.simple > 0, -1.0 / np.where(T.simple > 0, T.simple, 1.0),
                                -np.inf)
    compound_limit = np.where((T.exponent != 0).any(axis=1), -T.frequency, -np.inf)
    bound = np.maximum(np.maximum(simple_limit, compound_limit), -1000.0)
    margin = np.abs(bound) * 1e-9
    return bound + np.where(margin > 0, margin, 1e-9)


def _newton(n: int, lo: np.ndarray, hi: np.ndarray, start: np.ndarray, feasible: np.ndarray,
            value_and_slope, tolerance) -> np.ndarray:
    """Safeguarded Newton on n decreasing functions at once (root of value_and_slope)."""
    x = np.where((start > lo) & (start < hi), start, 0.5 * (lo + hi))
    active = np.flatnonzero(feasible)
    for _ in range(MAX_ITERATIONS):
        if active.size == 0:
            break
        xa = x[active]
        # while most bonds are still iterating, compute on whole arrays (no row gather)
        rows = slice(None) if active.size == n else active
        value, slope = value_and_slope(xa if active.size < n else x, rows)
        above = ~(value <= 0)  # positive (or an overflowed NaN): the root lies higher
        lo[active] = np.where(above, xa, lo[active])
        hi[active] = np.where(above, hi[active], xa)
        with np.errstate(divide="ignore", invalid="ignore"):
            newton = xa - value / slope
        inside = (newton > lo[active]) & (newton < hi[active])
        step = np.where(inside, newton, 0.5 * (lo[active] + hi[active]))
        moved = np.abs(step - xa)
        # Newton converges quadratically: after a Newton step under 1e-9 the error is ~1e-18,
        # so that step is the last one. Bisection steps must shrink to the floor instead.
        done = ((value == 0) | (moved <= tolerance(xa))
                | (inside & (moved <= NEWTON_FINAL * np.maximum(1.0, np.abs(xa)))))
        x[active] = np.where(value == 0, xa, step)
        active = active[~done]
    x[~feasible] = np.nan
    return x


def solve_yield(T: BondTensor, clean) -> np.ndarray:
    """Yields (decimals) at which each bond's clean price per 100 is `clean`; NaN if none."""
    n = len(T)
    target = np.asarray(clean, dtype=float) + T.accrued
    lo = lowest_yield(T)
    hi = np.full(n, 0.5)
    for _ in range(12):  # grow hi until it brackets the target (up to 0.5 x 2^11 = 1024)
        high = dirty_price(T, hi) > target
        if not high.any():
            break
        hi = np.where(high, hi * 2.0, hi)
    # The price tends to infinity at the lowest yield, so only the upper end can fail.
    feasible = ~high

    def value_and_slope(y, rows):
        p, slope = _price_and_slope(T, y, rows)
        return p - target[rows], slope

    return _newton(n, lo, hi, np.full(n, 0.05), feasible, value_and_slope,
                   lambda y: 4e-16 * np.maximum(1.0, np.abs(y)))


# ---------------------------------------------------------------------------------------------
# Curves


def curve_discount(T: BondTensor, curve: Curve) -> np.ndarray:
    """Discount factors on `curve` for every flow, via a table of one value per day."""
    table = curve.discount(np.arange(int(T.days.max()) + 1) / DAYS_PER_YEAR)
    return table[T.days]


def dirty_on_curve(T: BondTensor, curve: Curve, z=0.0, *, df: np.ndarray | None = None
                   ) -> np.ndarray:
    """Dirty prices per 100 on a curve, with a continuously compounded spread z per bond."""
    df = curve_discount(T, curve) if df is None else df
    z = np.broadcast_to(np.asarray(z, dtype=float), (len(T),))
    if not z.any():
        return rowsum(T.amounts * df)
    return rowsum(T.amounts * df * np.exp(-z[:, None] * T.years))


def z_spread(T: BondTensor, curve: Curve, clean, *, df: np.ndarray | None = None
             ) -> np.ndarray:
    """Z-spreads (continuously compounded) that reprice each bond at `clean`; NaN if none."""
    n = len(T)
    df = curve_discount(T, curve) if df is None else df
    pv0 = T.amounts * df
    years = T.years
    target = np.asarray(clean, dtype=float) + T.accrued
    lo, hi = np.full(n, Z_BOUNDS[0]), np.full(n, Z_BOUNDS[1])
    feasible = ((dirty_on_curve(T, curve, lo, df=df) >= target)
                & (dirty_on_curve(T, curve, hi, df=df) <= target))

    def value_and_slope(z, rows):
        pv = pv0[rows] * np.exp(-z[:, None] * years[rows])
        return rowsum(pv) - target[rows], -rowsum(pv * years[rows])

    return _newton(n, lo, hi, np.zeros(n), feasible, value_and_slope,
                   lambda z: np.full_like(z, 1e-16))
