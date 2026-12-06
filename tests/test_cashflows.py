"""Cash-flow tables: worked examples, QuantLib bond cross-checks and determinism."""

import itertools
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st
from ql_oracle import CALENDARS as QL_CALENDARS
from ql_oracle import CONVENTIONS, pd, qd, ql

from bondengine.cashflows import accrual_fraction, build_cashflows
from bondengine.conventions import CALENDARS, BusinessDayConvention, DayCount, Frequency
from bondengine.conventions.dates import add_months
from bondengine.instruments import Amortization, InstrumentType, TermSheet, termsheet_from_dict
from bondengine.schedule import StubType

# Test inputs: one bond per convention being exercised. They are not real securities.
CASES = {
    "semiannual_icma": dict(type="fixed", coupon_rate="4.25%", dated_date="2024-11-15",
                            maturity_date="2034-11-15", day_count="ACT/ACT ICMA",
                            calendar="US Government Bond", end_of_month=True),
    "month_end": dict(type="fixed", coupon_rate="4.125%", dated_date="2025-02-28",
                      maturity_date="2027-02-28", day_count="ACT/ACT ICMA",
                      calendar="US Government Bond", end_of_month=True),
    "long_first_30_360": dict(type="fixed", coupon_rate="5.10%", face_value=1000,
                              dated_date="2025-03-10", maturity_date="2032-06-15",
                              day_count="30/360 Bond Basis", calendar="NYSE",
                              stub="long front"),
    "short_first_30e_360": dict(type="fixed", coupon_rate="3%", dated_date="2025-06-04",
                                first_coupon_date="2025-09-20", maturity_date="2031-09-20",
                                frequency="annual", day_count="30E/360",
                                calendar="Weekends only"),
    "ex_coupon": dict(type="fixed", coupon_rate="4.5%", dated_date="2025-03-07",
                      maturity_date="2035-03-07", day_count="ACT/ACT ICMA",
                      calendar="Weekends only", ex_coupon_days=7),
    "zero": dict(type="zero", dated_date="2025-05-15", maturity_date="2035-05-15",
                 day_count="ACT/ACT ICMA", calendar="US Government Bond"),
    "amortizing": dict(type="amortizing", coupon_rate="5%", dated_date="2025-07-01",
                       maturity_date="2033-07-01", frequency="annual",
                       day_count="30/360 Bond Basis", calendar="US Government Bond",
                       amortization=[{"date": f"{y}-07-01", "amount": 10}
                                     for y in (2029, 2030, 2031, 2032)]),
    "frn": dict(type="frn", dated_date="2025-01-30", maturity_date="2028-01-30",
                frequency="quarterly", day_count="ACT/360", calendar="US Government Bond",
                accrual_adjustment="Modified Following", payment_adjustment="Modified Following",
                floating={"index": "SOFR", "spread_bp": 45}),
}


def termsheet(name: str) -> TermSheet:
    return termsheet_from_dict({"id": name, **CASES[name]})


def flows(name: str):
    return build_cashflows(termsheet(name))


# --------------------------------------------------------------------------------------------
# Worked examples


def test_regular_semiannual_coupons_are_exact():
    t = flows("semiannual_icma")
    assert len(t) == 20
    assert all(f.coupon == Decimal("2.125") for f in t)  # 4.25% / 2 on 100
    assert all(f.year_fraction == Fraction(1, 2) for f in t)
    assert t.total_coupons == Decimal("42.5") and t.total_principal == 100
    # 15 Nov 2025 is a Saturday: paid Monday 17 Nov; accrual dates are not moved.
    f = t.flows[1]
    assert (f.accrual_end, f.payment_date) == (date(2025, 11, 15), date(2025, 11, 17))


def test_month_end_bond_pays_after_labor_day():
    t = flows("month_end")
    f = t.flows[0]
    assert f.accrual_end == date(2025, 8, 31)  # end-of-month rule
    assert f.payment_date == date(2025, 9, 2)  # 31 Aug Sunday, 1 Sep Labor Day
    assert f.accrual_days == 184 and f.coupon == Decimal("2.0625")


def test_long_first_coupon_30_360():
    t = flows("long_first_30_360")
    first = t.flows[0]
    assert (first.accrual_start, first.accrual_end) == (date(2025, 3, 10), date(2025, 12, 15))
    assert not first.regular
    assert first.accrual_days == 275  # 30/360: 9 months and 5 days
    assert first.year_fraction == Fraction(275, 360)
    assert first.coupon == Decimal("38.95833333333333333333333333333333")  # 34 digits
    assert all(f.coupon == Decimal("25.5") for f in t.flows[1:])


def test_short_first_coupon_30e_360():
    t = flows("short_first_30e_360")
    assert t.flows[0].year_fraction == Fraction(106, 360)  # 4 Jun -> 20 Sep, 30E/360
    assert t.flows[0].payment_date == date(2025, 9, 22)  # 20 Sep 2025 is a Saturday


def test_ex_coupon_dates():
    t = flows("ex_coupon")
    f = t.flows[0]
    assert f.payment_date == date(2025, 9, 8)
    assert f.ex_coupon_date == date(2025, 8, 28)  # 7 business days before payment


def test_amortizing_bond_pays_coupons_on_outstanding_principal():
    t = flows("amortizing")
    assert [f.notional for f in t] == [100, 100, 100, 100, 90, 80, 70, 60]
    assert [f.principal for f in t] == [0, 0, 0, 10, 10, 10, 10, 60]
    assert [f.coupon for f in t] == [5, 5, 5, 5, Decimal("4.5"), 4, Decimal("3.5"), 3]
    assert t.total_principal == 100


def test_zero_coupon_bond():
    t = flows("zero")
    assert len(t) == 1
    (f,) = t.flows
    assert f.coupon == 0 and f.principal == 100
    assert f.year_fraction == 10  # ten whole years under ACT/ACT ICMA


def test_frn_has_periods_but_no_fixed_coupons():
    t = flows("frn")
    assert len(t) == 12
    assert all(f.coupon is None and f.coupon_rate is None for f in t)
    assert t.total_coupons is None
    # Accrual dates are adjusted (Modified Following): 30 Oct 2027 is a Saturday, and the
    # following Monday is in November, so the date moves back to Friday 29 Oct.
    assert t.flows[10].accrual_end == date(2027, 10, 29)
    assert t.flows[1].year_fraction == Fraction(91, 360)


def test_accrued_fraction_inside_a_period():
    ts = termsheet("semiannual_icma")
    t = build_cashflows(ts)
    # 15 Nov 2024 -> 15 Jan 2025: 61 of the 181 days in the period.
    assert accrual_fraction(ts, t.schedule, 0, end=date(2025, 1, 15)) == Fraction(61, 2 * 181)


def test_remaining_and_current_period():
    t = flows("semiannual_icma")
    valuation = date(2026, 12, 4)
    assert len(t.remaining(valuation)) == 16
    current = t.current_period(valuation)
    assert (current.accrual_start, current.accrual_end) == (date(2026, 11, 15),
                                                            date(2027, 5, 15))


def test_amortization_dates_must_be_coupon_dates():
    ts = TermSheet(id="A", type=InstrumentType.AMORTIZING, dated_date=date(2025, 1, 1),
                   maturity_date=date(2030, 1, 1), coupon_rate=Decimal("0.05"),
                   frequency=Frequency.ANNUAL,
                   amortization=(Amortization(date(2027, 6, 1), Decimal(10)),))
    with pytest.raises(ValueError, match="must be coupon dates"):
        build_cashflows(ts)


# --------------------------------------------------------------------------------------------
# QuantLib FixedRateBond cross-check

QL_DAY_COUNTS = {
    DayCount.THIRTY_360_BOND_BASIS: lambda maturity: ql.Thirty360(ql.Thirty360.BondBasis),
    DayCount.THIRTY_E_360: lambda maturity: ql.Thirty360(ql.Thirty360.European),
    DayCount.THIRTY_E_360_ISDA: lambda maturity: ql.Thirty360(ql.Thirty360.German, qd(maturity)),
    DayCount.ACT_360: lambda maturity: ql.Actual360(),
    DayCount.ACT_365_FIXED: lambda maturity: ql.Actual365Fixed(),
    DayCount.ACT_ACT_ISDA: lambda maturity: ql.ActualActual(ql.ActualActual.ISDA),
    DayCount.ACT_ACT_ICMA: lambda maturity: ql.ActualActual(ql.ActualActual.ISMA),
}


@st.composite
def fixed_bonds(draw):
    # Days up to 28 only: QuantLib rolls notional ICMA periods without the end-of-month rule.
    effective = draw(st.dates(min_value=date(1990, 1, 1), max_value=date(2060, 12, 28)))
    effective = effective.replace(day=min(effective.day, 28))
    frequency = draw(st.sampled_from([Frequency.ANNUAL, Frequency.SEMIANNUAL,
                                      Frequency.QUARTERLY, Frequency.MONTHLY]))
    maturity = add_months(effective, draw(st.integers(1, 60)) * frequency.months)
    maturity += timedelta(days=draw(st.sampled_from([0]) | st.integers(-60, 60)))
    maturity = maturity.replace(day=min(maturity.day, 28))
    assume(maturity > effective + timedelta(days=10))
    return TermSheet(
        id="QL", type=InstrumentType.FIXED, dated_date=effective, maturity_date=maturity,
        coupon_rate=Decimal(draw(st.integers(0, 1500))) / 10000, frequency=frequency,
        day_count=draw(st.sampled_from(list(QL_DAY_COUNTS))),
        calendar=draw(st.sampled_from(list(CALENDARS))),
        payment_adjustment=draw(st.sampled_from(list(BusinessDayConvention))),
        stub=draw(st.sampled_from(list(StubType))),
        face_value=Decimal(draw(st.sampled_from([100, 1000, 1_000_000]))),
        ex_coupon_days=draw(st.sampled_from([0, 0, 3, 7])),
    )


@given(ts=fixed_bonds())
def test_fixed_bonds_match_quantlib(ts):
    table = build_cashflows(ts)
    u = table.schedule.unadjusted
    assume(all((b - a).days >= 7 for a, b in itertools.pairwise(u)))
    # Single-period bonds: QuantLib always rolls the ICMA notional period back from maturity,
    # even for forward generation (where we roll forward from the dated date); and a long stub
    # covering the whole bond cannot be expressed with QuantLib's first/penultimate dates.
    assume(len(u) > 2 or (ts.stub.backward and not ts.stub.long))
    first = qd(u[1]) if ts.stub is StubType.LONG_FRONT else ql.Date()
    next_to_last = qd(u[-2]) if ts.stub is StubType.LONG_BACK else ql.Date()
    rule = ql.DateGeneration.Backward if ts.stub.backward else ql.DateGeneration.Forward
    schedule = ql.Schedule(qd(ts.dated_date), qd(ts.maturity_date),
                           ql.Period(ts.frequency.months, ql.Months), ql.NullCalendar(),
                           ql.Unadjusted, ql.Unadjusted, rule, False, first, next_to_last)
    assert [pd(d) for d in schedule.dates()] == list(u)
    calendar = QL_CALENDARS[ts.calendar]
    ex_period = ql.Period(ts.ex_coupon_days, ql.Days) if ts.ex_coupon_days else ql.Period()
    bond = ql.FixedRateBond(0, float(ts.face_value), schedule, [float(ts.coupon_rate)],
                            QL_DAY_COUNTS[ts.day_count](ts.maturity_date),
                            CONVENTIONS[ts.payment_adjustment], 100.0, qd(ts.dated_date),
                            calendar, ex_period, calendar)
    coupons = [ql.as_coupon(c) for c in bond.cashflows()[:-1]]
    assert len(coupons) == len(table)
    for theirs, mine in zip(coupons, table):
        assert pd(theirs.date()) == mine.payment_date
        # QuantLib computes in floating point (via 1 + r*t - 1); ours is exact.
        assert float(mine.coupon) == pytest.approx(theirs.amount(), rel=1e-9, abs=1e-12)
        if ts.ex_coupon_days:
            assert pd(theirs.exCouponDate()) == mine.ex_coupon_date
    redemption = bond.cashflows()[-1]
    assert pd(redemption.date()) == table.flows[-1].payment_date
    assert float(table.flows[-1].principal) == pytest.approx(redemption.amount())


# --------------------------------------------------------------------------------------------
# Determinism


def test_same_inputs_give_byte_identical_output():
    first = [flows(name).to_csv() for name in CASES]
    second = [flows(name).to_csv() for name in CASES]
    assert first == second


def test_csv_is_exact():
    lines = flows("long_first_30_360").to_csv().splitlines()
    assert lines[1] == ("1,2025-03-10,2025-12-15,2025-12-15,,False,275,55/72,1000,0.051,"
                        "38.95833333333333333333333333333333,0,"
                        "38.95833333333333333333333333333333")


def test_to_frame():
    df = flows("semiannual_icma").to_frame()
    assert list(df.columns)[:4] == ["period", "accrual_start", "accrual_end", "payment_date"]
    assert df["coupon"].sum() == pytest.approx(42.5)
