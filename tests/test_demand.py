"""Phase 5: Treasury auction demand data and the demand-elasticity model."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest

from bondengine.curves.fred import MarketSnapshot, latest_snapshot
from bondengine.demand.data import TENORS, is_usable, load_auctions, snapshot_paths
from bondengine.demand.model import (
    ALL,
    LN2,
    _invert,
    build_dataset,
    estimate_all,
    geometric_mean,
    ols,
    termsheet,
)
from bondengine.pricing.reference import YieldConvention, price_from_yield
from bondengine.risk.sensitivity import sensitivities
from bondengine.snapshots import verify

SNAPSHOTS = Path(__file__).resolve().parents[1] / "data" / "snapshots"


@pytest.fixture(scope="module")
def auctions():
    return load_auctions(snapshot_paths(SNAPSHOTS)[-1])


@pytest.fixture(scope="module")
def df(auctions):
    return build_dataset(auctions, MarketSnapshot.load(latest_snapshot(SNAPSHOTS)))


@pytest.fixture(scope="module")
def results(df):
    return estimate_all(df)


# --------------------------------------------------------------------------------------------
# Data


def test_snapshot_is_hashed_and_complete(auctions):
    assert len(verify(snapshot_paths(SNAPSHOTS)[-1])) == 64
    assert len(auctions) == 1144
    assert auctions[0].auction_date == date(2012, 1, 10)
    assert {a.tenor for a in auctions} == set(TENORS)
    per_year = {y: sum(a.auction_date.year == y for a in auctions) for y in range(2013, 2020)}
    assert set(per_year.values()) == {72} or min(per_year.values()) >= 72  # 6 tenors x 12


def test_only_completed_fixed_coupon_nominal_auctions_are_kept():
    base = {"security_type": "Note", "floating_rate": "No", "inflation_index_security": "No",
            "original_security_term": "5-Year", "high_yield": "4.1", "total_tendered": "1"}
    assert is_usable(base)
    assert not is_usable(base | {"floating_rate": "Yes"})
    assert not is_usable(base | {"inflation_index_security": "Yes"})
    assert not is_usable(base | {"security_type": "Bill"})
    assert not is_usable(base | {"high_yield": "null"})  # announced, not yet auctioned
    assert not is_usable(base | {"original_security_term": "6-Year"})


def test_demand_fields_are_consistent(auctions):
    for a in auctions:
        assert a.median_yield <= a.high_yield
        assert a.low_yield <= a.median_yield
        assert a.tendered >= a.accepted > a.soma >= 0
        # Treasury's bid-to-cover (2 decimals) excludes the Fed's SOMA amounts on both sides
        assert float(a.bid_to_cover) == pytest.approx(
            float(a.public_tendered / a.public_accepted), abs=0.0051)


def test_engine_reproduces_every_published_auction_price(df):
    """All 1,144 auctions: the clean price at the high yield (less Treasury's published
    accrued interest where there is one) matches the published price to all six decimals."""
    assert (df["engine_price"] == df["published_price"]).all()


def test_market_yield_comes_from_the_day_before(df):
    assert (df["curve_date"] < df["auction_date"]).all()
    assert ((df["auction_date"] - df["curve_date"]).apply(lambda d: d.days) <= 5).all()


def test_dataset_is_deterministic(auctions, df):
    again = build_dataset(auctions[:50], MarketSnapshot.load(latest_snapshot(SNAPSHOTS)))
    assert again.equals(df.iloc[:50].reset_index(drop=True))


# --------------------------------------------------------------------------------------------
# Statistics


def test_ols_matches_closed_form_and_hc1():
    rng = np.random.default_rng(0)
    n = 400
    x = rng.normal(size=n)
    y = 1.5 - 2.0 * x + rng.normal(size=n) * (1 + np.abs(x))  # heteroskedastic
    X = np.column_stack([np.ones(n), x])
    r = ols(y, X, ("const", "x"))
    beta = np.linalg.inv(X.T @ X) @ X.T @ y
    e = y - X @ beta
    bread = np.linalg.inv(X.T @ X)
    hc1 = bread @ (X.T * e ** 2) @ X @ bread * n / (n - 2)
    np.testing.assert_allclose(r.coef, beta, rtol=1e-12)
    np.testing.assert_allclose(r.se, np.sqrt(np.diag(hc1)), rtol=1e-10)
    c, se, lo, hi, p = r.get("x")
    assert lo < -2.0 < hi and p < 1e-10


def test_ols_intervals_cover_the_truth():
    rng = np.random.default_rng(1)
    hits = 0
    for _ in range(400):
        x = rng.normal(size=120)
        y = 0.3 * x + rng.normal(size=120) * (0.5 + x ** 2)
        _, _, lo, hi, _ = ols(y, np.column_stack([np.ones(120), x]), ("c", "x")).get("x")
        hits += lo <= 0.3 <= hi
    assert 0.90 <= hits / 400 <= 0.98  # nominal 95%


def test_geometric_mean_and_interval_inversion():
    g = geometric_mean([1.0, 10.0, 100.0])
    assert g.value == pytest.approx(10.0)
    assert g.low < 10 < g.high
    assert _invert(0.5, 2.0) == (0.5, 2.0)
    assert _invert(-4.0, -2.0) == (-0.5, -0.25)
    assert _invert(-1.0, 1.0) == (-np.inf, np.inf)


def test_bid_schedule_elasticity_is_minus_ln2_over_the_price_gap(auctions, df):
    a = auctions[100]
    row = df[df["cusip"] == a.cusip].iloc[0]
    ts = termsheet(a)
    high = price_from_yield(ts, a.issue_date, a.high_yield, YieldConvention.TREASURY)
    median = price_from_yield(ts, a.issue_date, a.median_yield, YieldConvention.TREASURY)
    expected = -LN2 / float((median.dirty / high.dirty).ln())
    assert row["elasticity"] == pytest.approx(expected, rel=1e-12)
    # to first order the price gap is modified duration x yield gap
    duration = float(sensitivities(high).analytic.modified_duration)
    gap = float(a.high_yield - a.median_yield)
    assert row["elasticity"] == pytest.approx(-LN2 / (duration * gap), rel=0.01)
    assert row["semi_elasticity_pct_per_bp"] == pytest.approx(100 * LN2 / (gap * 1e4))


# --------------------------------------------------------------------------------------------
# Findings (fixed snapshot, so these document the results)


def test_price_elasticity_falls_with_maturity(results):
    by_tenor = {s.sample: s for s in results.schedules if s.sample != ALL}
    magnitudes = [by_tenor[t].elasticity.value for t in TENORS]
    assert magnitudes == sorted(magnitudes, reverse=True)  # longer bonds: prices move more
    for s in results.schedules:
        assert s.elasticity.low < s.elasticity.value < s.elasticity.high
        assert 5 < s.semi_elasticity.value < 40  # percent more demand per bp


def test_demand_is_less_sensitive_when_markets_are_volatile(results):
    c, _, lo, hi, p = results.drivers.get("volatility_bp")
    assert hi < 0 and p < 0.001


def test_market_proxy_is_as_noisy_as_a_days_move(results):
    """Why the market-based estimates are weak: auction-minus-previous-close yields vary about
    as much as yields move in a day, swamping true auction concessions."""
    pooled = results.market[0]
    assert pooled.sample == ALL
    assert 0.5 < pooled.concession_sd_bp / pooled.volatility_bp < 2
    assert pooled.naive_slope[0] > 0  # simultaneity: demand and price rise together


def test_estimates_are_deterministic(df):
    a, b = estimate_all(df), estimate_all(df)
    assert [s.elasticity for s in a.schedules] == [s.elasticity for s in b.schedules]
    np.testing.assert_array_equal(a.drivers.coef, b.drivers.coef)
