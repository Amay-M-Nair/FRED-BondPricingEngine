"""Nelson-Siegel-Svensson (NSS) curve fitted to Treasury par yields.

The NSS zero rate (continuously compounded) is a level, a slope and two humps:

    r(t) = b0 + b1 g(t/tau1) + b2 (g(t/tau1) - exp(-t/tau1)) + b3 (g(t/tau2) - exp(-t/tau2)),
    g(x) = (1 - exp(-x)) / x

It is the form the Federal Reserve uses for its published Treasury curves (Gurkaynak, Sack and
Wright, 2007). Unlike the bootstrap it does not pass through every quote: six parameters smooth
eleven quotes, which shows how much of the bootstrapped curve's shape is noise.

The fit minimises the squared differences, in basis points, between the par yields the NSS curve
implies (same notional par bonds as the bootstrap) and the quoted par yields, within bounds that
keep the parameters plausible (`LOWER`, `UPPER`). It starts from a fixed grid of (tau1, tau2)
pairs, each with betas from a linear fit, and keeps the best result, so it is deterministic.

b0 is the zero rate's limit far beyond 30 years, where there are no quotes, so it is only loosely
pinned down: the curve within the quoted maturities is what the fit determines.
"""

from dataclasses import dataclass

import numpy as np
from scipy.optimize import least_squares

from .fred import CurveQuotes
from .interp import Curve, coupon_times

TAU1_STARTS = (0.5, 1.0, 2.0, 4.0)
TAU2_STARTS = (5.0, 10.0, 20.0)
# Bounds that keep the parameters meaningful: a non-negative long-run level, betas within 15
# percentage points, and the two humps' decay times apart (tau1 up to 5 years, tau2 from 5 to
# 30), since two humps of similar width are collinear and trade off against each other.
LOWER = (0.0, -0.15, -0.15, -0.15, 0.05, 5.0)
UPPER = (0.15, 0.15, 0.15, 0.15, 5.0, 30.0)


def _loadings(t: np.ndarray, tau1: float, tau2: float) -> np.ndarray:
    t = np.maximum(np.asarray(t, dtype=float), 1e-10)
    x1, x2 = t / tau1, t / tau2
    g1, g2 = -np.expm1(-x1) / x1, -np.expm1(-x2) / x2
    return np.stack([np.ones_like(t), g1, g1 - np.exp(-x1), g2 - np.exp(-x2)], axis=-1)


@dataclass(frozen=True)
class NSSCurve(Curve):
    beta0: float
    beta1: float
    beta2: float
    beta3: float
    tau1: float
    tau2: float

    @property
    def params(self) -> tuple[float, ...]:
        return (self.beta0, self.beta1, self.beta2, self.beta3, self.tau1, self.tau2)

    def continuous_zero(self, t) -> np.ndarray:
        betas = np.array(self.params[:4])
        return _loadings(t, self.tau1, self.tau2) @ betas

    def discount(self, t) -> np.ndarray:
        t = np.asarray(t, dtype=float)
        return np.exp(-self.continuous_zero(t) * t)


class ParYields:
    """Par yields at fixed maturities for any curve, with the coupon grid computed once."""

    def __init__(self, maturities, frequency: int = 2):
        grids = [coupon_times(float(m), frequency) for m in maturities]
        self.times = np.concatenate([g[0] for g in grids])
        self.accruals = np.concatenate([g[1] for g in grids]) / frequency
        sizes = np.array([len(g[0]) for g in grids])
        self.starts = np.concatenate([[0], np.cumsum(sizes)[:-1]])
        self.ends = self.starts + sizes - 1

    def __call__(self, curve: Curve) -> np.ndarray:
        df = curve.discount(self.times)
        annuity = np.add.reduceat(self.accruals * df, self.starts)
        return (1.0 - df[self.ends]) / annuity


@dataclass(frozen=True)
class NSSFit:
    curve: NSSCurve
    quotes: CurveQuotes
    residuals_bp: tuple[float, ...]  # fitted minus quoted par yield, per tenor

    @property
    def rmse_bp(self) -> float:
        return float(np.sqrt(np.mean(np.square(self.residuals_bp))))

    @property
    def max_abs_bp(self) -> float:
        return float(np.max(np.abs(self.residuals_bp)))


def fit_nss(quotes: CurveQuotes) -> NSSFit:
    quoted = np.asarray(quotes.rates)
    times = np.asarray(quotes.times)

    par = ParYields(times)

    def residuals(p: np.ndarray) -> np.ndarray:
        return (par(NSSCurve(*p)) - quoted) * 1e4

    lower, upper = np.array(LOWER), np.array(UPPER)
    best = None
    zero_guess = 2.0 * np.log1p(quoted / 2.0)
    for tau1 in TAU1_STARTS:
        for tau2 in TAU2_STARTS:
            betas, *_ = np.linalg.lstsq(_loadings(times, tau1, tau2), zero_guess, rcond=None)
            start = np.clip(np.concatenate([betas, [tau1, tau2]]), lower + 1e-9, upper - 1e-9)
            result = least_squares(residuals, start, bounds=(lower, upper), method="trf",
                                   x_scale="jac", xtol=1e-12, ftol=1e-12, gtol=1e-12,
                                   max_nfev=1000)
            if best is None or result.cost < best.cost - 1e-12:
                best = result
    curve = NSSCurve(*(float(x) for x in best.x))
    return NSSFit(curve, quotes, tuple(float(r) for r in residuals(best.x)))
