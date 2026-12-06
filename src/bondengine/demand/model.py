"""Price elasticity of demand at US Treasury auctions.

Two kinds of evidence, from 1,100+ fixed-coupon note and bond auctions since 2012
(`demand.data`), each priced exactly with the engine (Treasury yield convention, settling on
the issue date):

**1. The bid schedule inside each auction (primary).** Treasury publishes, for every auction,
the high (clearing) yield and the median yield of the accepted competitive bids: half the
accepted amount Q was bid at or below the median yield, all of it at or below the high yield.
Those are two points on the auction's own demand schedule, so between them

    elasticity = d ln Q / d ln P = ln(1/2) / (ln P(median) - ln P(high))

which is negative (more is bid for as the price falls). The yield form, ln 2 / (high - median
in bp), is the percentage of extra demand per basis point of yield, comparable across
maturities (a price elasticity is mechanically larger for short bonds, whose prices barely move).
Results are summarised by tenor as geometric means with t confidence intervals. The drivers of
demand's sensitivity are estimated on the yield form (so they describe bidders, not the
mechanical duration effect): ln(semi-elasticity) on volatility, size, rate level and reopening,
with tenor and year fixed effects and HC1 robust errors.

Caveats: this is the slope of the *submitted* schedule between two points, measured on
accepted bids only (bids above the high yield are not located); in a uniform-price auction
bidders shade their bids strategically, so the schedule is not bidders' true valuations; and
yields are published to 0.1 bp, small against typical high-median gaps of 3-7 bp.

**2. Auction prices against the market (secondary).** Each auction is joined to the FRED
Treasury curve of the business day *before* the auction (H.15 yields are end-of-day, so the
auction-day curve already reflects the result). The market yield is the par curve interpolated
at the security's maturity; the auction's relative price is ln(P(high yield) / P(market yield)).

- *Naive*: log amount tendered on log relative price (with log size and controls). Not a demand
  curve: sizes are fixed in advance, so prices move mostly because demand moved, and strong
  demand raises both bids and price. The coefficient is biased towards positive
  (simultaneity).
- *Supply shift*: log relative price on log offering size. Treasury sets sizes from financing
  needs and announces them in advance, so size changes move the auction along the demand curve;
  the elasticity is 1/slope, with the interval found by inverting the slope's (unbounded if it
  includes zero).

Both are limited by the market proxy: the previous day's close is about 20 hours before the
1 pm auction, and the standard deviation of high-minus-market yield is about one day's yield
volatility, much larger than true auction concessions (1-2 bp). The page reports this alongside
the estimates.
"""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

import numpy as np
from scipy import stats

from ..conventions import BusinessDayConvention, DayCount, Frequency
from ..curves.fred import MarketDataError, MarketSnapshot
from ..instruments.termsheet import InstrumentType, TermSheet
from ..pricing.reference import YieldConvention, price_from_yield
from .data import TENORS, Auction

VOLATILITY_DAYS = 20
LN2 = float(np.log(2))
CMT_SERIES = {"2-Year": "DGS2", "3-Year": "DGS3", "5-Year": "DGS5", "7-Year": "DGS7",
              "10-Year": "DGS10", "20-Year": "DGS20", "30-Year": "DGS30"}
ALL = "All tenors"


def termsheet(a: Auction) -> TermSheet:
    """The auctioned security on Treasury conventions (as `instruments.treasury`)."""
    return TermSheet(
        id=a.cusip, type=InstrumentType.FIXED, dated_date=a.dated_date,
        maturity_date=a.maturity_date, coupon_rate=a.coupon, frequency=Frequency.SEMIANNUAL,
        day_count=DayCount.ACT_ACT_ICMA, calendar="US Government Bond",
        accrual_adjustment=BusinessDayConvention.UNADJUSTED,
        payment_adjustment=BusinessDayConvention.FOLLOWING, end_of_month=True,
        settlement_days=1)


# ---------------------------------------------------------------------------------------------
# Dataset


def build_dataset(auctions: list[Auction], market: MarketSnapshot):
    """One row per auction: demand, supply, prices, elasticities and controls (pandas)."""
    import pandas as pd

    history = {s: dict(market.history(s)) for s in set(CMT_SERIES.values())}
    days = {s: sorted(h) for s, h in history.items()}
    rows = []
    for a in auctions:
        try:
            quotes = market.curve(a.auction_date - timedelta(days=1))
        except MarketDataError:
            continue
        years = a.years_to_maturity
        market_yield = Decimal(repr(quotes.interpolated(years)))
        ts = termsheet(a)

        def dirty(y: Decimal, ts=ts, a=a) -> Decimal:
            return price_from_yield(ts, a.issue_date, y, YieldConvention.TREASURY).dirty

        at_high = price_from_yield(ts, a.issue_date, a.high_yield, YieldConvention.TREASURY)
        p_high, p_median, p_market = at_high.dirty, dirty(a.median_yield), dirty(market_yield)
        accrued = at_high.accrued if a.accrued is None else a.accrued
        series = CMT_SERIES[a.tenor]
        before = [d for d in days[series] if d < a.auction_date][-(VOLATILITY_DAYS + 1):]
        changes = np.diff([float(history[series][d]) for d in before]) * 100  # bp
        gap_bp = float(a.high_yield - a.median_yield) * 1e4
        price_gap = float((p_median / p_high).ln())
        rows.append({
            "cusip": a.cusip, "tenor": a.tenor, "auction_date": a.auction_date,
            "year": a.auction_date.year, "reopening": a.reopening, "years": years,
            "curve_date": quotes.as_of,
            "high_yield": float(a.high_yield), "median_yield": float(a.median_yield),
            "market_yield": float(market_yield),
            "market_yield_pct": float(market_yield) * 100,
            "high_minus_median_bp": gap_bp,
            "concession_bp": float(a.high_yield - market_yield) * 1e4,
            # clean price at the high yield, less Treasury's published accrued where there is one
            "engine_price": float(round(p_high - accrued, 6)),
            "published_price": float(a.high_price),
            "elasticity": -LN2 / price_gap,
            "semi_elasticity_pct_per_bp": 100 * LN2 / gap_bp,
            "log_relative_price": float((p_high / p_market).ln()),
            "offering_bn": float(a.offering) / 1e9,
            "tendered_bn": float(a.public_tendered) / 1e9,  # net of the Fed's SOMA rollovers
            "bid_to_cover": float(a.bid_to_cover),
            "indirect_share": float(a.indirect / a.competitive_accepted),
            "dealer_share": float(a.dealers / a.competitive_accepted),
            "log_offering": float(a.offering.ln()), "log_tendered": float(a.public_tendered.ln()),
            "volatility_bp": float(np.std(changes, ddof=1)) if len(changes) > 2 else np.nan,
        })
    df = pd.DataFrame(rows)
    df["log_abs_elasticity"] = np.log(-df["elasticity"])
    df["log_semi_elasticity"] = np.log(df["semi_elasticity_pct_per_bp"])
    return df


# ---------------------------------------------------------------------------------------------
# Regression


@dataclass(frozen=True)
class OLSResult:
    names: tuple[str, ...]
    coef: np.ndarray
    se: np.ndarray  # HC1 robust
    n: int
    k: int
    r2: float
    level: float = 0.95

    @property
    def t(self) -> np.ndarray:
        return self.coef / self.se

    @property
    def p(self) -> np.ndarray:
        return 2 * stats.t.sf(np.abs(self.t), self.n - self.k)

    @property
    def ci(self) -> np.ndarray:
        q = stats.t.ppf(0.5 + self.level / 2, self.n - self.k)
        return np.column_stack([self.coef - q * self.se, self.coef + q * self.se])

    def get(self, name: str) -> tuple[float, float, float, float, float]:
        """(coefficient, standard error, CI low, CI high, p-value) of one regressor."""
        i = self.names.index(name)
        return (float(self.coef[i]), float(self.se[i]), float(self.ci[i, 0]),
                float(self.ci[i, 1]), float(self.p[i]))


def ols(y, X, names, level: float = 0.95) -> OLSResult:
    """Least squares with HC1 (heteroskedasticity-robust, small-sample scaled) errors."""
    y, X = np.asarray(y, dtype=float), np.asarray(X, dtype=float)
    n, k = X.shape
    if n <= k:
        raise ValueError(f"{n} observations cannot identify {k} coefficients")
    q, r = np.linalg.qr(X)
    coef = np.linalg.solve(r, q.T @ y)
    resid = y - X @ coef
    bread = np.linalg.inv(r.T @ r)  # (X'X)^-1
    meat = (X * (resid ** 2)[:, None]).T @ X
    cov = bread @ meat @ bread * n / (n - k)
    r2 = 1 - float(resid @ resid) / float(((y - y.mean()) ** 2).sum())
    return OLSResult(tuple(names), coef, np.sqrt(np.diag(cov)), n, k, r2, level)


def design(df, regressors: list[str], *, tenor_effects: bool, year_effects: bool = True):
    """Matrix [1, regressors, tenor dummies, year dummies] (first category dropped)."""
    columns, names = [np.ones(len(df))], ["const"]
    for name in regressors:
        columns.append(df[name].astype(float).to_numpy())
        names.append(name)
    for field, on in (("tenor", tenor_effects), ("year", year_effects)):
        if not on:
            continue
        levels = sorted(df[field].unique(),
                        key=lambda v: TENORS.index(v) if field == "tenor" else v)
        for level in levels[1:]:
            columns.append((df[field] == level).to_numpy(dtype=float))
            names.append(f"{field}={level}")
    X = np.column_stack(columns)
    keep = [i for i in range(X.shape[1]) if i == 0 or np.ptp(X[:, i]) > 0]
    return X[:, keep], tuple(names[i] for i in keep)


CONTROLS = ["market_yield", "volatility_bp", "reopening"]


def _sample(df, sample: str):
    data = df if sample == ALL else df[df["tenor"] == sample]
    return data.dropna(subset=["volatility_bp"])


def _controls(data) -> list[str]:
    return CONTROLS if data["reopening"].nunique() > 1 else CONTROLS[:-1]


# ---------------------------------------------------------------------------------------------
# 1. Bid schedules


@dataclass(frozen=True)
class GeometricMean:
    value: float
    low: float
    high: float


def geometric_mean(x, level: float = 0.95) -> GeometricMean:
    """exp(mean ln x), with a t interval on the log scale (x > 0)."""
    logs = np.log(np.asarray(x, dtype=float))
    n = len(logs)
    m, s = logs.mean(), logs.std(ddof=1)
    q = stats.t.ppf(0.5 + level / 2, n - 1) * s / np.sqrt(n)
    return GeometricMean(float(np.exp(m)), float(np.exp(m - q)), float(np.exp(m + q)))


@dataclass(frozen=True)
class BidSchedule:
    sample: str
    n: int
    elasticity: GeometricMean  # of |elasticity|; the elasticity itself is negative
    median_elasticity: float  # of |elasticity|
    semi_elasticity: GeometricMean  # % more demand per bp of yield
    high_minus_median_bp: float  # median gap


def bid_schedule(df, sample: str = ALL) -> BidSchedule:
    data = _sample(df, sample)
    magnitude = -data["elasticity"]
    return BidSchedule(sample, len(data), geometric_mean(magnitude), float(magnitude.median()),
                       geometric_mean(data["semi_elasticity_pct_per_bp"]),
                       float(data["high_minus_median_bp"].median()))


DRIVERS = ["volatility_bp", "log_offering", "market_yield_pct", "reopening"]


def drivers(df) -> OLSResult:
    """ln(semi-elasticity) on volatility (bp), ln size, rate level (%) and reopening, with
    tenor and year effects. A coefficient c: one unit more multiplies demand's sensitivity to
    yield by exp(c) (for ln size: 10% larger multiplies it by 1.1^c)."""
    data = _sample(df, ALL)
    X, names = design(data, DRIVERS, tenor_effects=True)
    return ols(data["log_semi_elasticity"], X, names)


# ---------------------------------------------------------------------------------------------
# 2. Against the market


@dataclass(frozen=True)
class MarketEstimate:
    sample: str
    n: int
    supply: OLSResult  # log relative price on log offering (+ controls)
    naive: OLSResult  # log tendered on log relative price (+ log offering, controls)
    elasticity: float  # 1 / slope
    elasticity_ci: tuple[float, float]  # infinite ends if the slope's interval includes 0
    concession_sd_bp: float  # spread of auction-minus-market yields
    volatility_bp: float  # median daily yield volatility, for comparison

    @property
    def price_slope(self) -> tuple[float, float, float, float, float]:
        return self.supply.get("log_offering")

    @property
    def naive_slope(self) -> tuple[float, float, float, float, float]:
        return self.naive.get("log_relative_price")


def _invert(lo: float, hi: float) -> tuple[float, float]:
    """Interval for 1/b from an interval for b (unbounded if it contains 0)."""
    if lo <= 0 <= hi:
        return (-np.inf, np.inf)
    a, b = sorted((1 / lo, 1 / hi))
    return (a, b)


def market_estimate(df, sample: str = ALL) -> MarketEstimate:
    data = _sample(df, sample)
    pooled = sample == ALL
    controls = _controls(data)
    X, names = design(data, ["log_offering", *controls], tenor_effects=pooled)
    supply = ols(data["log_relative_price"], X, names)
    Xn, names_n = design(data, ["log_relative_price", "log_offering", *controls],
                         tenor_effects=pooled)
    naive = ols(data["log_tendered"], Xn, names_n)
    b, _, lo, hi, _ = supply.get("log_offering")
    return MarketEstimate(sample, len(data), supply, naive, 1 / b, _invert(lo, hi),
                          float(data["concession_bp"].std(ddof=1)),
                          float(data["volatility_bp"].median()))


# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Results:
    schedules: tuple[BidSchedule, ...]  # pooled first, then by tenor
    drivers: OLSResult
    market: tuple[MarketEstimate, ...]


def estimate_all(df, min_auctions: int = 40) -> Results:
    samples = [ALL] + [t for t in TENORS if (df["tenor"] == t).sum() >= min_auctions]
    return Results(tuple(bid_schedule(df, s) for s in samples), drivers(df),
                   tuple(market_estimate(df, s) for s in samples))
