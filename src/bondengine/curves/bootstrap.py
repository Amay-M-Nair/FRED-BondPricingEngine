"""Bootstrap a zero curve from Treasury par yields.

Each CMT quote is the coupon of a notional Treasury issued at par: semiannual coupons counted
back from maturity, and a single payment with simple interest when the maturity is six months
or less (bills, on a bond-equivalent basis). The curve has one node per quote, at its maturity,
and the bootstrap finds each node's zero rate so that its instrument prices at exactly par:

    c/2 x sum(accrual_i x DF(t_i)) + DF(T) = 1

Coupon dates between nodes are discounted with the chosen interpolation, so the interpolation is
part of the curve, not something applied afterwards.

- A **local** interpolation (linear zero, log-linear discount): an instrument depends only on
  the nodes up to its own maturity, so the nodes are solved one at a time in maturity order,
  each with Brent's method, and one pass is exact.
- The **monotone cubic** links each segment to the next node too, so all nodes are solved
  together: Newton's method on the vector of repricing errors (finite-difference Jacobian),
  starting from the linear-zero curve, until every instrument reprices within 1e-15.
"""

from dataclasses import dataclass

import numpy as np
from scipy.optimize import brentq

from .fred import CurveQuotes
from .interp import InterpolatedCurve, Interpolation, coupon_times

FREQUENCY = 2
TOLERANCE = 1e-15  # largest |price - 1| accepted from the global (Newton) solve
MAX_ITERATIONS = 50
JACOBIAN_STEP = 1e-7
RATE_BOUNDS = (-0.5, 2.0)  # continuously compounded zero rates searched


class BootstrapError(ValueError):
    pass


@dataclass(frozen=True)
class ParInstrument:
    maturity: float
    coupon: float  # par yield, decimal
    times: np.ndarray
    weights: np.ndarray  # cash flow per 1 of face at each time

    def price(self, curve) -> float:
        return float(np.dot(self.weights, curve.discount(self.times)))


def par_instruments(quotes: CurveQuotes) -> list[ParInstrument]:
    out = []
    for maturity, coupon in zip(quotes.times, quotes.rates):
        times, accruals = coupon_times(maturity, FREQUENCY)
        weights = coupon / FREQUENCY * accruals
        weights[-1] += 1.0
        out.append(ParInstrument(maturity, coupon, times, weights))
    return out


class _Basket:
    """All instruments' cash flows in one array, to price them all with one discount call."""

    def __init__(self, instruments: list[ParInstrument]):
        self.times = np.concatenate([i.times for i in instruments])
        self.weights = np.concatenate([i.weights for i in instruments])
        sizes = [len(i.times) for i in instruments]
        self.starts = np.concatenate([[0], np.cumsum(sizes)[:-1]])

    def errors(self, curve) -> np.ndarray:
        return np.add.reduceat(self.weights * curve.discount(self.times), self.starts) - 1.0


@dataclass(frozen=True)
class BootstrapResult:
    curve: InterpolatedCurve
    quotes: CurveQuotes
    iterations: int  # Newton iterations (1 for a node-by-node bootstrap)
    max_repricing_error: float  # largest |price - 1| over the input instruments


def bootstrap(quotes: CurveQuotes, method: Interpolation = Interpolation.LINEAR_ZERO, *,
              initial: InterpolatedCurve | None = None) -> BootstrapResult:
    """Zero curve that reprices every quoted par instrument at par.

    `initial` (a curve on the same nodes) is a starting point for the global solve, e.g. the
    unbumped curve when computing key-rate durations. Node-by-node bootstraps ignore it.
    """
    instruments = par_instruments(quotes)
    times = tuple(quotes.times)
    if method.local:
        rates = _node_by_node(quotes, instruments, method)
        iterations = 1
    else:
        if initial is not None and tuple(initial.times) == times:
            start = list(initial.zero_rates)
        else:
            start = _node_by_node(quotes, instruments, Interpolation.LINEAR_ZERO)
        rates, iterations = _newton(times, start, _Basket(instruments), method)
    curve = InterpolatedCurve(times, tuple(rates), method)
    worst = max(abs(i.price(curve) - 1.0) for i in instruments)
    return BootstrapResult(curve, quotes, iterations, worst)


def _node_by_node(quotes: CurveQuotes, instruments: list[ParInstrument],
                  method: Interpolation) -> list[float]:
    times = tuple(quotes.times)
    rates = [FREQUENCY * float(np.log1p(y / FREQUENCY)) for y in quotes.rates]
    for k, instrument in enumerate(instruments):
        def error(r: float, k: int = k, instrument: ParInstrument = instrument) -> float:
            trial = rates.copy()
            trial[k] = r
            return instrument.price(InterpolatedCurve(times, tuple(trial), method)) - 1.0

        lo, hi = RATE_BOUNDS
        if error(lo) * error(hi) > 0:
            raise BootstrapError(f"no zero rate reprices the {quotes.tenors[k].label} quote")
        rates[k] = brentq(error, lo, hi, xtol=1e-16, rtol=4 * np.finfo(float).eps, maxiter=200)
    return rates


def _newton(times: tuple[float, ...], start: list[float], basket: _Basket,
            method: Interpolation) -> tuple[list[float], int]:
    x = np.array(start, dtype=float)
    n = len(x)
    for iteration in range(1, MAX_ITERATIONS + 1):
        f = basket.errors(InterpolatedCurve(times, tuple(x), method))
        if np.max(np.abs(f)) <= TOLERANCE:
            return [float(v) for v in x], iteration
        jacobian = np.empty((n, n))
        for j in range(n):
            bumped = x.copy()
            bumped[j] += JACOBIAN_STEP
            fj = basket.errors(InterpolatedCurve(times, tuple(bumped), method))
            jacobian[:, j] = (fj - f) / JACOBIAN_STEP
        x = x - np.linalg.solve(jacobian, f)
    raise BootstrapError(f"bootstrap did not converge in {MAX_ITERATIONS} iterations")
