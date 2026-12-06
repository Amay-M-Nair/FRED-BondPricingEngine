"""Reference pricer: real Treasury auctions, QuantLib, hand-worked cases and properties."""

import itertools
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st
from ql_oracle import qd, ql

from bondengine.cashflows import build_cashflows
from bondengine.conventions import BusinessDayConvention, DayCount, Frequency
from bondengine.conventions.dates import add_months
from bondengine.instruments import InstrumentType, TermSheet, termsheet_from_dict
from bondengine.instruments.treasury import auction_from_record, load_snapshot
from bondengine.numeric import CONTEXT, to_decimal
from bondengine.pricing.reference import (
    PricingError,
    YieldConvention,
    price_from_yield,
    settlement_date,
    yield_from_price,
)
from bondengine.risk.sensitivity import sensitivities
from bondengine.schedule import StubType

SNAPSHOT = (Path(__file__).resolve().parents[1] / "data" / "snapshots"
            / "treasurydirect_auctions_2026-12-04.json")
YC = YieldConvention
D = Decimal


def fixed(**changes) -> TermSheet:
    base = dict(id="T", type="fixed", coupon_rate="5%", dated_date="2024-11-15",
                maturity_date="2027-05-15", day_count="ACT/ACT ICMA",
                calendar="US Government Bond", payment_adjustment="Unadjusted")
    return termsheet_from_dict({**base, **changes})


# --------------------------------------------------------------------------------------------
# Real US Treasury auctions (TreasuryDirect)


def test_treasury_auctions_reproduce_published_prices_and_yields():
    """Every fixed-coupon note and bond auction in the snapshot (500, 2012-2026).

    At the published high yield, our dirty price minus Treasury's accrued interest, rounded to six
    decimals, is the published price; our accrued interest agrees with Treasury's to its
    rounding (five decimals per $1,000); and solving back from the published price gives the
    published yield to its three decimals.
    """
    records = load_snapshot(SNAPSHOT)
    assert len(records) == 500
    reopenings, problems = 0, []
    six, three = D("0.000001"), D("0.001")
    for record in records:
        a = auction_from_record(record)
        reopenings += a.reopening
        bp = price_from_yield(a.termsheet, a.settlement, a.high_yield, YC.TREASURY)
        if (bp.dirty - a.accrued_per_100).quantize(six, ROUND_HALF_UP) != a.high_price:
            problems.append(("price", record["cusip"], record["issueDate"], bp.dirty))
        if abs(bp.accrued - a.accrued_per_100) > D("0.0000005"):
            problems.append(("accrued", record["cusip"], record["issueDate"], bp.accrued))
        dirty = a.high_price + a.accrued_per_100
        solved = yield_from_price(a.termsheet, a.settlement, dirty - bp.accrued, YC.TREASURY)
        if (solved.yield_ * 100).quantize(three, ROUND_HALF_UP) != a.high_yield * 100:
            problems.append(("yield", record["cusip"], record["issueDate"], solved.yield_))
    assert problems == []
    assert reopenings > 200  # reopenings settle mid-period: accrued interest and a partial period


def test_treasury_convention_differs_from_street_only_mid_period():
    record = next(r for r in load_snapshot(SNAPSHOT) if r["reopening"] == "Yes")
    a = auction_from_record(record)
    treasury = price_from_yield(a.termsheet, a.settlement, a.high_yield, YC.TREASURY)
    street = price_from_yield(a.termsheet, a.settlement, a.high_yield, YC.STREET)
    assert street.clean > treasury.clean  # compounding the partial period discounts less
    on_coupon = a.termsheet.dated_date
    t = price_from_yield(a.termsheet, on_coupon, a.high_yield, YC.TREASURY)
    s = price_from_yield(a.termsheet, on_coupon, a.high_yield, YC.STREET)
    assert t.dirty == s.dirty


# --------------------------------------------------------------------------------------------
# Hand-worked cases


def test_par_bond_on_a_coupon_date():
    # Yield = coupon rate on a coupon date: price is exactly 100 (to 34 digits).
    ts = fixed(maturity_date="2034-11-15")
    for conv in (YC.STREET, YC.TREASURY, YC.COMPOUNDED):
        bp = price_from_yield(ts, date(2026, 11, 15), "0.05", conv)
        assert abs(bp.clean - 100) < D("1e-30") and bp.accrued == 0


def test_mid_period_price_by_formula():
    # 5% semiannual, settle 8 Dec 2026: 23 of the 181 days since 15 Nov have accrued.
    ts = fixed(maturity_date="2034-11-15")
    bp = price_from_yield(ts, date(2026, 12, 8), "0.04", YC.STREET)
    assert bp.accrued == to_decimal(Fraction(5 * 23, 2 * 181))
    w = Fraction(181 - 23, 181)
    n = 16  # coupons from May 2027 to Nov 2034
    v = Decimal("1.02")
    expected = sum(Decimal("2.5") / v ** (to_decimal(w) + k) for k in range(n)) \
        + Decimal(100) / v ** (to_decimal(w) + n - 1)
    assert abs(bp.dirty - expected) < D("1e-25")


def test_street_final_period_uses_simple_interest():
    ts = fixed()  # matures 15 May 2027
    settle = date(2027, 2, 15)
    w = Fraction((date(2027, 5, 15) - settle).days, (date(2027, 5, 15) - date(2026, 11, 15)).days)
    street = price_from_yield(ts, settle, "0.04", YC.STREET)
    assert street.dirty == to_decimal(Fraction(1025, 10) / (1 + w * Fraction(4, 200)))
    compounded = price_from_yield(ts, settle, "0.04", YC.COMPOUNDED)
    assert compounded.dirty != street.dirty


def test_true_yield_times_payments_to_their_actual_dates():
    # 15 Nov 2026 is a Sunday: with Following, the coupon is paid on Monday 16 Nov.
    ts = fixed(maturity_date="2034-11-15", payment_adjustment="Following")
    street = price_from_yield(ts, date(2026, 6, 1), "0.04", YC.STREET)
    true = price_from_yield(ts, date(2026, 6, 1), "0.04", YC.TRUE)
    assert true.dirty < street.dirty  # later payments are worth less
    delayed = [f for f in true.flows if f.payment_date != f.scheduled_date]
    assert delayed and all(f.periods > g.periods for f, g in zip(true.flows, street.flows)
                           if f.payment_date != f.scheduled_date)


def test_zero_coupon_bond():
    ts = termsheet_from_dict(dict(id="Z", type="zero", dated_date="2025-05-15",
                                  maturity_date="2035-05-15", calendar="US Government Bond",
                                  payment_adjustment="Unadjusted"))
    bp = price_from_yield(ts, date(2025, 5, 15), "0.04", YC.STREET)
    assert abs(bp.clean - CONTEXT.divide(D(100), CONTEXT.power(D("1.02"), 20))) < D("1e-30")
    s = sensitivities(bp)
    assert abs(s.analytic.macaulay_duration - 10) < D("1e-28")  # a zero's duration is its life


def test_ex_coupon_accrued_is_negative():
    ts = fixed(maturity_date="2034-11-15", ex_coupon_days=7, calendar="Weekends only")
    table = build_cashflows(ts)
    flow = next(f for f in table if f.accrual_end == date(2027, 5, 15))
    inside = flow.ex_coupon_date + timedelta(days=1)
    bp = price_from_yield(ts, inside, "0.05", YC.STREET)
    assert bp.setup.ex_coupon and bp.accrued < 0
    days_left = (date(2027, 5, 15) - inside).days
    assert bp.accrued == to_decimal(-Fraction(5 * days_left, 2 * 181))
    assert bp.flows[0].coupon == 0  # the next coupon goes to the seller


def test_amortizing_bond_prices_per_100_outstanding():
    ts = termsheet_from_dict(dict(id="A", type="amortizing", coupon_rate="5%",
                                  dated_date="2025-07-01", maturity_date="2029-07-01",
                                  frequency="annual", day_count="30/360",
                                  calendar="US Government Bond", payment_adjustment="Unadjusted",
                                  amortization=[{"date": "2027-07-01", "amount": 50}]))
    # After the sinking payment, 50 is outstanding; at a 5% yield on a coupon date, par.
    bp = price_from_yield(ts, date(2027, 7, 1), "0.05", YC.COMPOUNDED)
    assert bp.setup.outstanding == 50 and abs(bp.clean - 100) < D("1e-30")


def test_frn_at_its_spread_prices_at_par_on_a_reset_date():
    ts = termsheet_from_dict(dict(id="F", type="frn", dated_date="2025-01-30",
                                  maturity_date="2028-01-30", frequency="quarterly",
                                  day_count="ACT/360", calendar="US Government Bond",
                                  accrual_adjustment="Modified Following",
                                  payment_adjustment="Modified Following",
                                  floating={"index": "SOFR", "spread_bp": 45}))
    settle = build_cashflows(ts).flows[3].accrual_start
    bp = price_from_yield(ts, settle, "0.0045", YC.DISCOUNT_MARGIN, index_rate=D("0.043"))
    assert abs(bp.clean - 100) < D("1e-28")
    cheap = price_from_yield(ts, settle, "0.0060", YC.DISCOUNT_MARGIN, index_rate=D("0.043"))
    assert cheap.clean < 100
    back = yield_from_price(ts, settle, cheap.clean, YC.DISCOUNT_MARGIN, index_rate=D("0.043"))
    assert abs(back.yield_ - D("0.006")) < D("1e-26")
    s = sensitivities(cheap)
    assert s.analytic.macaulay_duration is None and s.analytic.modified_duration > 0


def test_settlement_date_uses_calendar_and_settlement_days():
    ts = fixed()
    assert settlement_date(ts, date(2026, 11, 25)) == date(2026, 11, 27)  # skips Thanksgiving


@pytest.mark.parametrize("settle, message", [
    (date(2024, 1, 1), "before interest starts"),
    (date(2027, 5, 15), "on or after maturity"),
])
def test_settlement_outside_the_bond_life(settle, message):
    with pytest.raises(PricingError, match=message):
        price_from_yield(fixed(), settle, "0.04")


def test_wrong_convention_or_missing_index():
    with pytest.raises(PricingError, match="floating-rate notes only"):
        price_from_yield(fixed(), date(2025, 1, 2), "0.01", YC.DISCOUNT_MARGIN)
    frn = termsheet_from_dict(dict(id="F", type="frn", dated_date="2025-01-30",
                                   maturity_date="2028-01-30", frequency="quarterly",
                                   day_count="ACT/360", floating={"spread_bp": 45}))
    with pytest.raises(PricingError, match="index rate"):
        price_from_yield(frn, date(2025, 3, 3), "0.0045", YC.DISCOUNT_MARGIN)


def test_unreachable_price():
    with pytest.raises(PricingError, match="too low"):
        yield_from_price(fixed(), date(2025, 1, 2), "-5")


def test_deterministic_to_the_last_digit():
    ts = fixed(maturity_date="2054-11-15")
    a = price_from_yield(ts, date(2026, 12, 8), "0.0471", YC.STREET)
    b = price_from_yield(ts, date(2026, 12, 8), "0.0471", YC.STREET)
    assert (str(a.dirty), str(a.clean)) == (str(b.dirty), str(b.clean))
    assert str(sensitivities(a).analytic) == str(sensitivities(b).analytic)


# --------------------------------------------------------------------------------------------
# Randomised bonds

CONVENTIONS = [YC.STREET, YC.TREASURY, YC.TRUE, YC.COMPOUNDED]


@st.composite
def fixed_bonds(draw, day_counts=(DayCount.ACT_ACT_ICMA, DayCount.THIRTY_360_BOND_BASIS)):
    effective = draw(st.dates(min_value=date(1995, 1, 1), max_value=date(2050, 12, 28)))
    effective = effective.replace(day=min(effective.day, 28))
    frequency = draw(st.sampled_from([Frequency.ANNUAL, Frequency.SEMIANNUAL,
                                      Frequency.QUARTERLY]))
    maturity = add_months(effective, draw(st.integers(1, 60)) * frequency.months)
    maturity += timedelta(days=draw(st.sampled_from([0]) | st.integers(-60, 60)))
    maturity = maturity.replace(day=min(maturity.day, 28))
    assume(maturity > effective + timedelta(days=20))
    ts = TermSheet(
        id="H", type=InstrumentType.FIXED, dated_date=effective, maturity_date=maturity,
        coupon_rate=D(draw(st.integers(0, 1200))) / 10000, frequency=frequency,
        day_count=draw(st.sampled_from(list(day_counts))), calendar="US Government Bond",
        payment_adjustment=BusinessDayConvention.UNADJUSTED,
        stub=draw(st.sampled_from(list(StubType))),
        ex_coupon_days=draw(st.sampled_from([0, 0, 0, 5])),
    )
    table = build_cashflows(ts)
    u = table.schedule.unadjusted
    assume(all((b - a).days >= 7 for a, b in itertools.pairwise(u)))
    days = (maturity - effective).days
    settle = effective + timedelta(days=draw(st.integers(0, days - 1)))
    y = D(draw(st.integers(-100, 1500))) / 10000
    return ts, settle, y


@given(case=fixed_bonds(), conv=st.sampled_from(CONVENTIONS))
def test_yield_round_trip(case, conv):
    ts, settle, y = case
    bp = price_from_yield(ts, settle, y, conv)
    back = yield_from_price(ts, settle, bp.clean, conv)
    assert abs(back.yield_ - y) < D("1e-24")


@given(case=fixed_bonds(), conv=st.sampled_from(CONVENTIONS))
def test_price_falls_as_yield_rises(case, conv):
    ts, settle, y = case
    assume(any(f.amount > 0 for f in price_from_yield(ts, settle, y, conv).flows))
    low = price_from_yield(ts, settle, y, conv).dirty
    high = price_from_yield(ts, settle, y + D("0.0001"), conv).dirty
    assert high < low


@given(case=fixed_bonds(), conv=st.sampled_from(CONVENTIONS))
def test_analytic_and_finite_difference_sensitivities_agree(case, conv):
    ts, settle, y = case
    bp = price_from_yield(ts, settle, y, conv)
    assume(bp.dirty > D("0.01"))
    s = sensitivities(bp)
    a, f = s.analytic, s.finite_difference
    for name in ("modified_duration", "dv01", "price_elasticity"):
        x, z = getattr(a, name), getattr(f, name)
        assert abs(x - z) <= D("1e-12") * max(D(1), abs(x)), name
    assert abs(a.convexity - f.convexity) <= D("1e-7") * max(D(1), abs(a.convexity))


@given(case=fixed_bonds(day_counts=(DayCount.ACT_ACT_ICMA,)))
def test_elasticity_is_minus_macaulay_duration_in_periods(case):
    ts, settle, y = case
    bp = price_from_yield(ts, settle, y, YC.COMPOUNDED)
    s = sensitivities(bp).analytic
    periods = s.macaulay_duration * bp.setup.frequency
    assert abs(s.price_elasticity + periods) < D("1e-25") * max(D(1), periods)


# --------------------------------------------------------------------------------------------
# QuantLib


def _ql_bond(ts: TermSheet, settle: date):
    table = build_cashflows(ts)
    u = table.schedule.unadjusted
    first = qd(u[1]) if ts.stub is StubType.LONG_FRONT and len(u) > 2 else ql.Date()
    next_to_last = qd(u[-2]) if ts.stub is StubType.LONG_BACK and len(u) > 2 else ql.Date()
    rule = ql.DateGeneration.Backward if ts.stub.backward else ql.DateGeneration.Forward
    schedule = ql.Schedule(qd(ts.dated_date), qd(ts.maturity_date),
                           ql.Period(ts.frequency.months, ql.Months), ql.NullCalendar(),
                           ql.Unadjusted, ql.Unadjusted, rule, False, first, next_to_last)
    dc = (ql.ActualActual(ql.ActualActual.ISMA, schedule)
          if ts.day_count is DayCount.ACT_ACT_ICMA else ql.Thirty360(ql.Thirty360.BondBasis))
    ex = ql.Period(ts.ex_coupon_days, ql.Days) if ts.ex_coupon_days else ql.Period()
    cal = ql.UnitedStates(ql.UnitedStates.GovernmentBond)
    bond = ql.FixedRateBond(0, 100.0, schedule, [float(ts.coupon_rate)], dc, ql.Unadjusted,
                            100.0, qd(ts.dated_date), cal, ex, cal)
    ql.Settings.instance().evaluationDate = qd(settle)
    return bond, dc, {1: ql.Annual, 2: ql.Semiannual, 4: ql.Quarterly}[int(ts.frequency)]


@given(case=fixed_bonds(day_counts=(DayCount.ACT_ACT_ICMA,)))
def test_compounded_price_and_risk_match_quantlib(case):
    ts, settle, y = case
    table = build_cashflows(ts)
    u = table.schedule.unadjusted
    # QuantLib's schedule-based ACT/ACT ICMA needs a regular grid to infer notional periods.
    assume(all(table.schedule.is_regular))
    bond, dc, freq = _ql_bond(ts, settle)
    rate = ql.InterestRate(float(y), dc, ql.Compounded, freq)
    bp = price_from_yield(ts, settle, y, YC.COMPOUNDED)
    assume(bp.dirty > 1)
    assert float(bp.accrued) == pytest.approx(bond.accruedAmount(qd(settle)), abs=1e-11)
    assert float(bp.clean) == pytest.approx(
        ql.BondFunctions.cleanPrice(bond, rate, qd(settle)), rel=1e-11, abs=1e-11)
    s = sensitivities(bp).analytic
    assert float(s.macaulay_duration) == pytest.approx(
        ql.BondFunctions.duration(bond, rate, ql.Duration.Macaulay, qd(settle)), rel=1e-9)
    assert float(s.modified_duration) == pytest.approx(
        ql.BondFunctions.duration(bond, rate, ql.Duration.Modified, qd(settle)), rel=1e-9)
    assert float(s.convexity) == pytest.approx(
        ql.BondFunctions.convexity(bond, rate, qd(settle)), rel=1e-8)
    assert len(u) >= 2
