"""Yield curves: discount factors, zero, forward and par rates, and how nodes are joined.

Time is in years from the curve's anchor date (ACT/365F when a payment date is converted).
Zero rates are continuously compounded unless stated: DF(t) = exp(-r(t) t).

The curve layer works in float64, unlike the `Decimal` pricer. Its inputs are market quotes to
0.01% (one basis point), so float64's 1e-16 relative precision is twelve orders of magnitude
finer than the data. Every algorithm is fixed (no random starts), so results are still
reproducible bit for bit.

Interpolation between nodes (each is a standard choice with a different trade-off):

- **Linear zero**: zero rates linear in t. Simple and local; forwards jump at the nodes.
- **Log-linear discount** (flat forwards): ln DF linear in t, so the instantaneous forward is
  constant between nodes. Local, and forwards stay positive when zero rates rise.
- **Monotone cubic**: a monotone piecewise cubic (PCHIP, Fritsch-Carlson) through the zero
  rates. Smooth zero curve, continuous forwards, and no overshoot between nodes; but each
  segment depends on the neighbouring nodes, so bootstrapping it needs iteration.

Before the first node the zero rate is flat. After the last node, linear zero and monotone
cubic keep the zero rate flat; log-linear discount keeps the last segment's forward flat.
"""

from dataclasses import dataclass
from enum import StrEnum

import numpy as np

DAYS_PER_YEAR = 365  # ACT/365F year fractions for payment dates
FORWARD_STEP = 1e-4  # years, for instantaneous forwards by central difference


def year_fraction(days: int | np.ndarray) -> float | np.ndarray:
    return np.asarray(days, dtype=float) / DAYS_PER_YEAR


class Interpolation(StrEnum):
    LINEAR_ZERO = "Linear zero"
    LOG_LINEAR_DISCOUNT = "Log-linear discount"
    MONOTONE_CUBIC = "Monotone cubic"

    @property
    def description(self) -> str:
        return {
            Interpolation.LINEAR_ZERO: "Zero rates linear between nodes; forwards jump at nodes.",
            Interpolation.LOG_LINEAR_DISCOUNT: "Log discount factors linear: flat forward "
                                               "rates between nodes.",
            Interpolation.MONOTONE_CUBIC: "Monotone cubic (PCHIP) through the zero rates: "
                                          "smooth, with no overshoot between nodes.",
        }[self]

    @property
    def local(self) -> bool:
        """True if a segment depends only on its two end nodes."""
        return self is not Interpolation.MONOTONE_CUBIC


class Curve:
    """A discount curve. Subclasses implement `discount`; the rest is derived from it."""

    def discount(self, t) -> np.ndarray:
        raise NotImplementedError

    def zero_rate(self, t, frequency: int | None = None) -> np.ndarray:
        """Zero rate to t: continuously compounded, or compounded `frequency` times a year."""
        t = np.maximum(np.asarray(t, dtype=float), 1e-10)
        df = self.discount(t)
        if frequency is None:
            return -np.log(df) / t
        return frequency * (df ** (-1.0 / (frequency * t)) - 1.0)

    def forward_rate(self, t) -> np.ndarray:
        """Instantaneous forward rate at t (continuously compounded)."""
        t = np.asarray(t, dtype=float)
        lo = np.maximum(t - FORWARD_STEP, 0.0)
        hi = t + FORWARD_STEP
        return (np.log(self.discount(lo)) - np.log(self.discount(hi))) / (hi - lo)

    def par_yield(self, maturity, frequency: int = 2) -> np.ndarray:
        """Coupon rate that prices a bond maturing at `maturity` years at par."""
        out = []
        for m in np.atleast_1d(np.asarray(maturity, dtype=float)):
            times, accruals = coupon_times(m, frequency)
            df = self.discount(times)
            annuity = float(np.dot(accruals, df)) / frequency
            out.append((1.0 - df[-1]) / annuity)
        return np.asarray(out)


def coupon_times(maturity: float, frequency: int = 2) -> tuple[np.ndarray, np.ndarray]:
    """Coupon times of a notional par bond issued today, and each period's accrual in periods.

    Coupons fall every 1/f years counted back from maturity; the first period is a short stub
    if the maturity is not a whole number of periods. A bond with at most one period is a single
    payment at maturity (simple interest: the bill convention on a bond-equivalent basis).
    """
    step = 1.0 / frequency
    n = int(np.ceil(maturity * frequency - 1e-9))
    times = maturity - step * np.arange(n - 1, -1, -1)
    accruals = np.ones(n)
    accruals[0] = times[0] * frequency
    return times, accruals


@dataclass(frozen=True)
class InterpolatedCurve(Curve):
    """Continuously compounded zero rates at nodes, joined by an interpolation method."""

    times: tuple[float, ...]
    zero_rates: tuple[float, ...]
    method: Interpolation

    def __post_init__(self) -> None:
        if len(self.times) != len(self.zero_rates) or len(self.times) < 2:
            raise ValueError("a curve needs at least two nodes")
        if any(a >= b for a, b in zip(self.times, self.times[1:])) or self.times[0] <= 0:
            raise ValueError("node times must be positive and strictly increasing")
        t, r = np.asarray(self.times), np.asarray(self.zero_rates)
        object.__setattr__(self, "_t", t)
        object.__setattr__(self, "_r", r)
        object.__setattr__(self, "_slopes", pchip_slopes(t, r)
                           if self.method is Interpolation.MONOTONE_CUBIC else None)

    def discount(self, t) -> np.ndarray:
        t = np.asarray(t, dtype=float)
        nodes, rates = self._t, self._r
        if self.method is Interpolation.LOG_LINEAR_DISCOUNT:
            knots = np.concatenate(([0.0], nodes))
            logs = np.concatenate(([0.0], -rates * nodes))
            log_df = np.interp(t, knots, logs)
            last_forward = (logs[-2] - logs[-1]) / (knots[-1] - knots[-2])
            beyond = t > nodes[-1]
            if np.any(beyond):
                log_df = np.where(beyond, logs[-1] - last_forward * (t - nodes[-1]), log_df)
            return np.exp(log_df)
        if self.method is Interpolation.LINEAR_ZERO:
            r = np.interp(t, nodes, rates)  # flat outside the nodes
        else:
            r = hermite(nodes, rates, self._slopes, np.clip(t, nodes[0], nodes[-1]))
        return np.exp(-r * t)

    @property
    def nodes(self) -> list[tuple[float, float]]:
        return list(zip(self.times, self.zero_rates))


def pchip_slopes(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Node slopes of the monotone piecewise cubic (Fritsch-Carlson, as in SciPy's PCHIP).

    Interior slopes are a weighted harmonic mean of the neighbouring secants, or zero where the
    secants change sign (a local extremum stays at the node: no overshoot). End slopes use the
    three-point formula, limited to keep the end segments monotone.
    """
    h = np.diff(x)
    m = np.diff(y) / h
    if len(x) == 2:
        return np.array([m[0], m[0]])
    d = np.zeros_like(y)
    w1 = 2 * h[1:] + h[:-1]
    w2 = h[1:] + 2 * h[:-1]
    same = (np.sign(m[:-1]) * np.sign(m[1:])) > 0
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        harmonic = (w1 + w2) / (w1 / m[:-1] + w2 / m[1:])
    d[1:-1] = np.where(same, harmonic, 0.0)
    d[0] = _end_slope(h[0], h[1], m[0], m[1])
    d[-1] = _end_slope(h[-1], h[-2], m[-1], m[-2])
    return d


def _end_slope(h0: float, h1: float, m0: float, m1: float) -> float:
    d = ((2 * h0 + h1) * m0 - h0 * m1) / (h0 + h1)
    if np.sign(d) != np.sign(m0):
        return 0.0
    if np.sign(m0) != np.sign(m1) and abs(d) > abs(3 * m0):
        return 3 * m0
    return d


def hermite(x: np.ndarray, y: np.ndarray, d: np.ndarray, t: np.ndarray) -> np.ndarray:
    """Cubic Hermite interpolation through (x, y) with slopes d, at t within [x0, xn]."""
    i = np.clip(np.searchsorted(x, t, side="right") - 1, 0, len(x) - 2)
    h = x[i + 1] - x[i]
    s = (t - x[i]) / h
    s2, s3 = s * s, s * s * s
    return ((2 * s3 - 3 * s2 + 1) * y[i] + (s3 - 2 * s2 + s) * h * d[i]
            + (-2 * s3 + 3 * s2) * y[i + 1] + (s3 - s2) * h * d[i + 1])
