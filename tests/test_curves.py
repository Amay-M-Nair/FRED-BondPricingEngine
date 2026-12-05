"""Phase 3: FRED snapshots, bootstrapped and NSS curves, spreads and curve risk."""

import shutil
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st
from scipy.interpolate import PchipInterpolator

from bondengine.curves.bootstrap import bootstrap, par_instruments
from bondengine.curves.fred import (
    CMT_TENORS,
    CurveQuotes,
    MarketDataError,
    MarketSnapshot,
    Tenor,
    latest_snapshot,
)
from bondengine.curves.interp import InterpolatedCurve, Interpolation, hermite, pchip_slopes
from bondengine.curves.nss import NSSCurve, fit_nss
from bondengine.instruments import termsheet_from_dict
from bondengine.instruments.treasury import auction_from_record, load_snapshot
from bondengine.pricing.reference import PricingError, price_from_yield, settlement_date
from bondengine.pricing.spreads import curve_bond, spreads, z_spread
from bondengine.risk.keyrate import curve_risk, twist_bumps
from bondengine.snapshots import SnapshotError, register, verify
from ql_oracle import qd, ql

SNAPSHOTS = Path(__file__).resolve().parents[1] / "data" / "snapshots"
TREASURY = SNAPSHOTS / "treasurydirect_auctions_2026-12-04.json"
D = Decimal
METHODS = list(Interpolation)


@pytest.fixture(scope="module")
def snap() -> MarketSnapshot:
    return MarketSnapshot.load(latest_snapshot(SNAPSHOTS))


@pytest.fixture(scope="module")
def quotes(snap) -> CurveQuotes:
    return snap.curve(date(2026, 12, 4))


def latest_treasury(term: str):
    records = [r for r in load_snapshot(TREASURY) if r["originalSecurityTerm"] == term]
    return auction_from_record(max(records, key=lambda r: r["issueDate"]))


# --------------------------------------------------------------------------------------------
# Snapshots and the manifest


def test_every_snapshot_matches_its_manifest_hash():
    for path in (latest_snapshot(SNAPSHOTS), TREASURY):
        assert len(verify(path)) == 64


def test_a_changed_or_unlisted_snapshot_is_refused(tmp_path):
    copy = tmp_path / "fred_h15_2026-12-04.csv"
    shutil.copy(latest_snapshot(SNAPSHOTS), copy)
    with pytest.raises(SnapshotError, match="not listed"):
        MarketSnapshot.load(copy)
    register(copy, "test", date(2026, 12, 4), "copy")
    assert MarketSnapshot.load(copy).sha256 == verify(copy)
    copy.write_bytes(copy.read_bytes().replace(b"4.29", b"4.30", 1))
    with pytest.raises(SnapshotError, match="does not match"):
        MarketSnapshot.load(copy)


def test_snapshot_contents(snap):
    assert snap.first_date == date(2012, 1, 3)
    assert snap.last_date == date(2026, 12, 3)
    assert set(snap.values) == {t.series for t in CMT_TENORS} | {"SOFR"}
    assert snap.history("SOFR")[0][0] == date(2018, 4, 3)  # SOFR's first publication


def test_curve_uses_latest_quotes_on_or_before_the_date(snap, quotes):
    # 2026-12-03 has SOFR but no CMT yields yet; the curve falls back to 2 December.
    assert quotes.as_of == date(2026, 12, 2)
    assert [t.label for t in quotes.tenors] == [t.label for t in CMT_TENORS]
    assert quotes.par_yields[CMT_TENORS.index(next(t for t in CMT_TENORS
                                                   if t.label == "10Y"))] == D("0.0507")
    assert snap.curve(date(2026, 7, 4)).as_of == date(2026, 7, 2)  # holiday + weekend
    assert snap.sofr(date(2026, 12, 4)) == (date(2026, 12, 3), D("0.0393"))
    with pytest.raises(MarketDataError):
        snap.curve(date(2011, 12, 30))
    with pytest.raises(MarketDataError):
        snap.sofr(date(2018, 4, 2))


def test_shifted_and_interpolated_quotes(quotes):
    up = quotes.shifted(D("0.0001"))
    assert all(b - a == D("0.0001") for a, b in zip(quotes.par_yields, up.par_yields))
    one = quotes.shifted({"5Y": D("0.0010")})
    assert [b - a for a, b in zip(quotes.par_yields, one.par_yields)].count(D(0)) == 10
    assert quotes.interpolated(6.0) == pytest.approx((0.0491 + 0.0498) / 2, abs=1e-15)
    assert quotes.interpolated(0.01) == quotes.rates[0]
    assert quotes.interpolated(40.0) == quotes.rates[-1]


# --------------------------------------------------------------------------------------------
# Bootstrap


@pytest.mark.parametrize("method", METHODS)
def test_bootstrap_reprices_every_quote_at_par(snap, method):
    """On 120 dates spread over 2012-2026, every CMT quote reprices to within 1e-15."""
    days = snap.dates[:: len(snap.dates) // 120]
    for day in days:
        quotes = snap.curve(day)
        result = bootstrap(quotes, method)
        assert result.max_repricing_error <= 1e-15, (day, method)
        np.testing.assert_allclose(result.curve.par_yield(quotes.times), quotes.rates,
                                   rtol=0, atol=2e-15)


def test_bills_are_simple_interest_and_the_short_end_is_exact(quotes):
    curve = bootstrap(quotes, Interpolation.LINEAR_ZERO).curve
    for tenor, y in zip(quotes.tenors[:3], quotes.rates[:3]):  # 1M, 3M, 6M
        assert curve.discount(tenor.t) == pytest.approx(1 / (1 + y * tenor.t), rel=1e-15)


def test_local_methods_agree_at_nodes_and_differ_between(quotes):
    curves = {m: bootstrap(quotes, m).curve for m in METHODS}
    # up to 6M every instrument is a single payment: the node zero rates are identical
    for m in METHODS:
        np.testing.assert_allclose(curves[m].zero_rates[:3],
                                   curves[Interpolation.LINEAR_ZERO].zero_rates[:3], atol=1e-15)
    between = curves[Interpolation.LINEAR_ZERO].zero_rate(15.0)
    assert between != pytest.approx(curves[Interpolation.LOG_LINEAR_DISCOUNT].zero_rate(15.0),
                                    abs=1e-6)


def test_monotone_cubic_warm_start_gives_the_same_curve(quotes):
    cold = bootstrap(quotes, Interpolation.MONOTONE_CUBIC)
    warm = bootstrap(quotes.shifted(D(0)), Interpolation.MONOTONE_CUBIC, initial=cold.curve)
    np.testing.assert_allclose(warm.curve.zero_rates, cold.curve.zero_rates, atol=1e-14)
    assert warm.iterations == 1


# --------------------------------------------------------------------------------------------
# Interpolation


def test_curves_pass_through_their_nodes():
    times, rates = (0.25, 1.0, 2.0, 5.0, 10.0, 30.0), (0.04, 0.042, 0.039, 0.041, 0.045, 0.047)
    for m in METHODS:
        curve = InterpolatedCurve(times, rates, m)
        np.testing.assert_allclose(curve.zero_rate(times), rates, rtol=1e-13)
        assert curve.zero_rate(0.1) == pytest.approx(0.04, rel=1e-12)  # flat before the first


def test_log_linear_discount_has_flat_forwards_between_nodes():
    curve = InterpolatedCurve((1.0, 2.0, 5.0), (0.03, 0.035, 0.04),
                              Interpolation.LOG_LINEAR_DISCOUNT)
    forwards = curve.forward_rate(np.linspace(2.01, 4.99, 50))
    expected = (0.04 * 5 - 0.035 * 2) / 3
    np.testing.assert_allclose(forwards, expected, rtol=1e-9)
    beyond = curve.forward_rate(np.array([6.0, 20.0]))  # the last forward continues flat
    np.testing.assert_allclose(beyond, expected, rtol=1e-9)


@given(st.lists(st.tuples(st.integers(1, 480), st.floats(-0.02, 0.15)), min_size=2,
                max_size=14, unique_by=lambda p: p[0]))
@pytest.mark.filterwarnings("ignore:overflow:RuntimeWarning")  # inside SciPy, for steep data
def test_monotone_cubic_matches_scipy_pchip(points):
    points.sort()
    x = np.array([p[0] / 12 for p in points])
    y = np.array([p[1] for p in points])
    t = np.linspace(x[0], x[-1], 101)
    np.testing.assert_allclose(hermite(x, y, pchip_slopes(x, y), t), PchipInterpolator(x, y)(t),
                               rtol=0, atol=1e-13)


def test_monotone_cubic_does_not_overshoot():
    times, rates = (1.0, 2.0, 3.0, 5.0, 10.0), (0.05, 0.03, 0.0299, 0.04, 0.0401)
    grid = np.linspace(1.0, 10.0, 2000)
    r = InterpolatedCurve(times, rates, Interpolation.MONOTONE_CUBIC).zero_rate(grid)
    for (a, ra), (b, rb) in zip(zip(times, rates), zip(times[1:], rates[1:])):
        inside = r[(grid >= a) & (grid <= b)]
        assert inside.min() >= min(ra, rb) - 1e-15 and inside.max() <= max(ra, rb) + 1e-15


def _ql_dates(settle: date, days: list[int]):
    return [qd(settle + timedelta(days=d)) for d in days]


def test_linear_zero_and_log_linear_discount_match_quantlib():
    settle = date(2026, 12, 7)
    days = [30, 91, 182, 365, 730, 1826, 3652, 7305, 10957, 14610]
    times = tuple(d / 365 for d in days)
    rates = (0.0428, 0.0431, 0.0447, 0.0467, 0.0481, 0.0486, 0.0504, 0.0557, 0.0543, 0.055)
    ours_lz = InterpolatedCurve(times, rates, Interpolation.LINEAR_ZERO)
    ours_ld = InterpolatedCurve(times, rates, Interpolation.LOG_LINEAR_DISCOUNT)
    dc = ql.Actual365Fixed()
    ql.Settings.instance().evaluationDate = qd(settle)
    zero = ql.ZeroCurve([qd(settle)] + _ql_dates(settle, days), [rates[0], *rates], dc,
                        ql.NullCalendar(), ql.Linear(), ql.Continuous)
    discount = ql.DiscountCurve([qd(settle)] + _ql_dates(settle, days),
                                [1.0, *ours_ld.discount(np.array(times))], dc)
    discount.enableExtrapolation()
    for d in range(1, 14610, 37):
        t = d / 365
        assert ours_lz.discount(t) == pytest.approx(zero.discount(t), rel=1e-14)
        assert ours_ld.discount(t) == pytest.approx(discount.discount(t), rel=1e-14)
    for d in (15000, 18000):  # beyond the last node: flat forward, as QuantLib extrapolates
        assert ours_ld.discount(d / 365) == pytest.approx(discount.discount(d / 365), rel=1e-13)


# --------------------------------------------------------------------------------------------
# Nelson-Siegel-Svensson


def test_nss_recovers_a_known_curve():
    truth = NSSCurve(0.045, -0.01, 0.02, -0.015, 1.5, 9.0)
    quoted = truth.par_yield([t.t for t in CMT_TENORS])
    quotes = CurveQuotes(date(2026, 1, 2), CMT_TENORS, tuple(D(repr(float(y))) for y in quoted))
    fit = fit_nss(quotes)
    assert fit.max_abs_bp < 1e-4
    grid = np.linspace(0.1, 30, 300)
    np.testing.assert_allclose(fit.curve.zero_rate(grid), truth.zero_rate(grid), atol=1e-7)


def test_nss_fits_real_curves_closely(snap):
    for day in (date(2012, 6, 1), date(2020, 4, 1), date(2023, 7, 3), date(2026, 12, 4)):
        fit = fit_nss(snap.curve(day))
        assert fit.rmse_bp < 6, day
        assert fit.max_abs_bp < 12, day
        c = fit.curve  # plausible parameters: a non-negative level, humps kept apart
        assert 0 <= c.beta0 <= 0.15 and max(abs(c.beta1), abs(c.beta2), abs(c.beta3)) <= 0.15
        assert c.tau1 <= 5 <= c.tau2


def test_nss_zero_rate_limits():
    c = NSSCurve(0.05, -0.02, 0.01, 0.005, 2.0, 10.0)
    assert c.continuous_zero(1e-12) == pytest.approx(0.03, abs=1e-10)  # b0 + b1 at t -> 0
    assert c.continuous_zero(1e6) == pytest.approx(0.05, abs=1e-5)  # b0 at t -> infinity


# --------------------------------------------------------------------------------------------
# Spreads


def fixed(**changes):
    base = dict(id="T", type="fixed", coupon_rate="4.5%", dated_date="2025-11-15",
                maturity_date="2035-11-15", day_count="ACT/ACT ICMA",
                calendar="US Government Bond", payment_adjustment="Unadjusted",
                end_of_month=True)
    return termsheet_from_dict({**base, **changes})


@pytest.mark.parametrize("method", METHODS)
def test_z_spread_is_zero_at_the_curve_price(quotes, method):
    curve = bootstrap(quotes, method).curve
    bond = curve_bond(fixed(), date(2026, 12, 7))
    assert z_spread(bond, curve, bond.clean(curve)) == pytest.approx(0, abs=1e-12)
    rich = z_spread(bond, curve, bond.clean(curve) + 1)
    cheap = z_spread(bond, curve, bond.clean(curve) - 1)
    assert rich < 0 < cheap


@given(coupon=st.integers(0, 80), years=st.integers(1, 30), offset=st.integers(0, 3000),
       spread_bp=st.integers(-100, 400))
def test_z_spread_matches_quantlib(coupon, years, offset, spread_bp):
    settle = date(2026, 12, 7)
    dated = date(2026, 11, 15) - timedelta(days=offset)
    maturity = date(dated.year + years, dated.month, 15)
    if maturity <= settle + timedelta(days=40):
        return
    ts = fixed(coupon_rate=f"{coupon / 8}%", dated_date=dated, maturity_date=maturity,
               end_of_month=False)
    days = [30, 91, 182, 365, 730, 1826, 3652, 7305, 10957, 16000]
    rates = (0.0428, 0.0431, 0.0447, 0.0467, 0.0481, 0.0486, 0.0504, 0.0557, 0.0543, 0.055)
    curve = InterpolatedCurve(tuple(d / 365 for d in days), rates, Interpolation.LINEAR_ZERO)
    bond = curve_bond(ts, settle)
    clean = bond.clean(curve, spread_bp / 1e4)

    dc = ql.Actual365Fixed()
    ql.Settings.instance().evaluationDate = qd(settle)
    zero = ql.ZeroCurve([qd(settle)] + _ql_dates(settle, days), [rates[0], *rates], dc,
                        ql.NullCalendar(), ql.Linear(), ql.Continuous)
    schedule = ql.Schedule(qd(dated), qd(maturity), ql.Period(6, ql.Months), ql.NullCalendar(),
                           ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward, False)
    qbond = ql.FixedRateBond(0, 100.0, schedule, [coupon / 800],
                             ql.ActualActual(ql.ActualActual.ISMA, schedule))
    assert ql.BondFunctions.accruedAmount(qbond, qd(settle)) == pytest.approx(bond.accrued,
                                                                              abs=1e-12)
    ql_z = ql.BondFunctions.zSpread(qbond, ql.BondPrice(clean, ql.BondPrice.Clean), zero, dc, ql.Continuous, ql.NoFrequency,
                                    qd(settle), 1e-14)
    assert ql_z == pytest.approx(spread_bp / 1e4, abs=1e-10)
    assert z_spread(bond, curve, clean) == pytest.approx(spread_bp / 1e4, abs=1e-12)


def test_g_and_i_spreads(quotes):
    curve = bootstrap(quotes, Interpolation.LINEAR_ZERO).curve
    settle = date(2026, 12, 7)
    bond = curve_bond(fixed(), settle)
    swaps = CurveQuotes(quotes.as_of, (Tenor("", "5Y", Fraction(5)), Tenor("", "10Y", Fraction(10))),
                        (D("0.0450"), D("0.0470")))
    s = spreads(bond, curve, quotes, 98.5, swaps)
    reference = price_from_yield(fixed(), settle, D(repr(s.yield_)))
    assert float(reference.clean) == pytest.approx(98.5, abs=1e-9)
    years = (date(2035, 11, 15) - settle).days / 365
    assert s.years == pytest.approx(years)
    assert s.benchmark_yield == pytest.approx(quotes.interpolated(years))
    assert s.g_spread == pytest.approx(s.yield_ - s.benchmark_yield)
    assert s.swap_rate == pytest.approx(0.045 + 0.002 * (years - 5) / 5)
    assert s.i_spread == pytest.approx(s.yield_ - s.swap_rate)
    assert spreads(bond, curve, quotes, 98.5).i_spread is None


def test_frn_is_not_curve_priced():
    frn = termsheet_from_dict(dict(id="F", type="frn", dated_date="2025-01-31",
                                   maturity_date="2027-01-31", frequency="quarterly",
                                   day_count="ACT/360", floating={"spread_bp": 20}))
    with pytest.raises(PricingError, match="discount margin"):
        curve_bond(frn, date(2026, 12, 7))


def test_ex_coupon_flow_is_dropped_on_the_curve(quotes):
    ts = fixed(ex_coupon_days=7, maturity_date="2030-12-15", dated_date="2025-12-15")
    curve = bootstrap(quotes, Interpolation.LINEAR_ZERO).curve
    before = curve_bond(ts, date(2026, 11, 30))  # ex-coupon from 4 December
    during = curve_bond(ts, date(2026, 12, 10))
    assert during.amounts[0] == 0 < before.amounts[0]
    assert during.accrued < 0 < before.accrued


# --------------------------------------------------------------------------------------------
# Key rates and effective duration


@pytest.mark.parametrize("method", METHODS)
def test_key_rate_durations_add_up_to_effective_duration(quotes, method):
    bond = curve_bond(latest_treasury("10-Year").termsheet, date(2026, 12, 7))
    risk = curve_risk(bond, quotes, method, shift=D("0.0001"))
    # Exact to first order for a local interpolation. The monotone cubic's slope limiter is not
    # differentiable where the quotes have a local extremum (the 20Y hump), so there the sum is
    # only close.
    tolerance = 2e-6 if method.local else 2e-4
    assert risk.key_rate_total == pytest.approx(risk.effective_duration, rel=tolerance)
    by_label = {k.label: k.duration for k in risk.key_rates}
    assert by_label["10Y"] > 0.95 * risk.effective_duration  # an on-the-run 10Y is all 10Y risk
    assert risk.effective_convexity > 0


def test_effective_duration_is_close_to_modified_duration(quotes):
    a = latest_treasury("30-Year")
    settle = date(2026, 12, 7)
    bond = curve_bond(a.termsheet, settle)
    curve = bootstrap(quotes, Interpolation.LINEAR_ZERO).curve
    risk = curve_risk(bond, quotes, Interpolation.LINEAR_ZERO)
    from bondengine.risk.sensitivity import sensitivities

    y = D(repr(spreads(bond, curve, quotes, bond.clean(curve)).yield_))
    modified = float(sensitivities(price_from_yield(a.termsheet, settle, y)).analytic
                     .modified_duration)
    assert risk.effective_duration == pytest.approx(modified, rel=0.01)


def test_twist_sign_depends_on_maturity(quotes):
    short = curve_bond(latest_treasury("2-Year").termsheet, date(2026, 12, 7))
    long = curve_bond(latest_treasury("30-Year").termsheet, date(2026, 12, 7))
    assert curve_risk(short, quotes, Interpolation.LINEAR_ZERO).twist_duration < 0
    assert curve_risk(long, quotes, Interpolation.LINEAR_ZERO).twist_duration > 0


def test_twist_bumps(quotes):
    bumps = twist_bumps(quotes, D("0.0010"))
    assert bumps["1M"] == bumps["2Y"] == D("-0.0005")
    assert bumps["10Y"] == bumps["30Y"] == D("0.0005")
    assert bumps["5Y"] == D("-0.0005") + D("0.0010") * 3 / 8
    with pytest.raises(ValueError):
        twist_bumps(quotes, D("0.001"), "10Y", "2Y")


# --------------------------------------------------------------------------------------------
# Determinism


def _run(snapshot_path: Path) -> bytes:
    snap = MarketSnapshot.load(snapshot_path)
    quotes = snap.curve(date(2026, 12, 4))
    bond = curve_bond(latest_treasury("10-Year").termsheet, date(2026, 12, 7))
    lines = []
    for m in METHODS:
        curve = bootstrap(quotes, m).curve
        lines += [repr(r) for r in curve.zero_rates]
        risk = curve_risk(bond, quotes, m)
        lines += [repr(k.duration) for k in risk.key_rates] + [repr(risk.effective_duration)]
    lines += [repr(p) for p in fit_nss(quotes).curve.params]
    return "\n".join(lines).encode()


def test_curves_and_risk_are_byte_identical_across_runs():
    path = latest_snapshot(SNAPSHOTS)
    assert _run(path) == _run(path)


def test_settlement_helper_still_used_for_curve_bonds():
    ts = latest_treasury("5-Year").termsheet
    assert curve_bond(ts, settlement_date(ts, date(2026, 12, 4))).settlement == date(2026, 12, 7)
