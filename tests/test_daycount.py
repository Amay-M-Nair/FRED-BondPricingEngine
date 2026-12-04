"""Day-count fractions: hand-worked examples and randomised checks against QuantLib."""

from datetime import date, timedelta
from fractions import Fraction

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from bondengine.conventions import DayCount, Frequency, day_count_days, parse_day_count
from bondengine.conventions import icma_fraction, year_fraction
from bondengine.conventions.dates import add_months
from ql_oracle import SIMPLE_DAY_COUNTS, qd, ql

D = date
BB, E, EI = DayCount.THIRTY_360_BOND_BASIS, DayCount.THIRTY_E_360, DayCount.THIRTY_E_360_ISDA

# --------------------------------------------------------------------------------------------
# Hand-worked examples (the standard month-end cases from the 2006 ISDA Definitions, 4.16)


@pytest.mark.parametrize("dc, start, end, days", [
    (BB, D(2007, 1, 31), D(2007, 2, 28), 28),
    (BB, D(2007, 1, 31), D(2007, 3, 31), 60),  # both 31sts become 30
    (BB, D(2007, 2, 28), D(2007, 3, 31), 33),  # end 31st kept: start is not the 30th/31st
    (BB, D(2006, 8, 31), D(2007, 2, 28), 178),
    (BB, D(2007, 2, 26), D(2008, 2, 29), 363),
    (E, D(2007, 2, 28), D(2007, 3, 31), 32),  # every 31st becomes 30
    (E, D(2006, 8, 31), D(2007, 2, 28), 178),
    (E, D(2007, 1, 31), D(2007, 2, 28), 28),
])
def test_thirty_360_examples(dc, start, end, days):
    assert day_count_days(dc, start, end) == days
    assert year_fraction(dc, start, end) == Fraction(days, 360)


@pytest.mark.parametrize("start, end, days", [
    (D(2007, 2, 28), D(2007, 3, 31), 30),  # last of February and the 31st both become 30
    (D(2006, 8, 31), D(2007, 2, 28), 180),  # 28 Feb is the last of February, not maturity
    (D(2007, 8, 31), D(2008, 2, 29), 179),  # 29 Feb 2008 is the maturity date: kept
    (D(2007, 2, 26), D(2008, 2, 29), 363),
])
def test_thirty_e_360_isda_examples(start, end, days):
    assert day_count_days(EI, start, end, termination=D(2008, 2, 29)) == days


def test_act_act_isda_vs_icma_example():
    # ISDA's comparison example: the period 1 Nov 2003 to 1 May 2004, semiannual coupons.
    start, end = D(2003, 11, 1), D(2004, 5, 1)
    isda = year_fraction(DayCount.ACT_ACT_ISDA, start, end)
    assert isda == Fraction(61, 365) + Fraction(121, 366)
    assert float(isda) == pytest.approx(0.497724380567)
    icma = year_fraction(DayCount.ACT_ACT_ICMA, start, end, ref_start=start, ref_end=end,
                         frequency=Frequency.SEMIANNUAL)
    assert icma == Fraction(1, 2)


def test_icma_short_first_coupon():
    # Annual bond, dated 1 Feb 1999, first coupon 1 Jul 1999: the notional period is
    # 1 Jul 1998 - 1 Jul 1999 (365 days), so the stub is 150/365 of a year.
    f = icma_fraction(D(1999, 2, 1), D(1999, 7, 1), [D(1998, 7, 1), D(1999, 7, 1)],
                      Frequency.ANNUAL)
    assert f == Fraction(150, 365)


def test_icma_long_first_coupon():
    # Semiannual, dated 10 Mar 2025, first coupon 15 Dec 2025. Notional periods:
    # 15 Dec 2024 - 15 Jun 2025 (182 days) and 15 Jun 2025 - 15 Dec 2025 (183 days).
    f = icma_fraction(D(2025, 3, 10), D(2025, 12, 15),
                      [D(2024, 12, 15), D(2025, 6, 15), D(2025, 12, 15)], Frequency.SEMIANNUAL)
    assert f == Fraction(97, 2 * 182) + Fraction(1, 2)


@pytest.mark.parametrize("start, end, frequency, expected", [
    (D(2027, 8, 15), D(2028, 2, 15), Frequency.SEMIANNUAL, Fraction(184, 366)),  # ends in leap yr
    (D(2028, 8, 15), D(2029, 2, 15), Frequency.SEMIANNUAL, Fraction(184, 365)),
    (D(2027, 3, 1), D(2028, 3, 1), Frequency.ANNUAL, Fraction(366, 366)),  # contains 29 Feb
    (D(2028, 3, 1), D(2029, 3, 1), Frequency.ANNUAL, Fraction(365, 365)),
    (D(2027, 1, 15), D(2028, 1, 15), Frequency.ANNUAL, Fraction(365, 365)),  # leap yr, no 29 Feb
])
def test_act_365l_examples(start, end, frequency, expected):
    assert year_fraction(DayCount.ACT_365_LEAP, start, end, frequency=frequency) == expected


def test_act_365l_uses_the_coupon_period_end_for_accrued_interest():
    # Accrued interest from 15 Aug 2027 to 1 Oct 2027 in a period ending 15 Feb 2028 (leap).
    f = year_fraction(DayCount.ACT_365_LEAP, D(2027, 8, 15), D(2027, 10, 1),
                      ref_start=D(2027, 8, 15), ref_end=D(2028, 2, 15),
                      frequency=Frequency.SEMIANNUAL)
    assert f == Fraction(47, 366)


def test_errors():
    with pytest.raises(ValueError, match="after end"):
        year_fraction(DayCount.ACT_360, D(2026, 2, 1), D(2026, 1, 1))
    with pytest.raises(ValueError, match="coupon period"):
        year_fraction(DayCount.ACT_ACT_ICMA, D(2026, 1, 1), D(2026, 2, 1))
    with pytest.raises(ValueError, match="icma_fraction"):
        year_fraction(DayCount.ACT_ACT_ICMA, D(2026, 1, 1), D(2026, 9, 1),
                      ref_start=D(2026, 1, 1), ref_end=D(2026, 7, 1),
                      frequency=Frequency.SEMIANNUAL)


@pytest.mark.parametrize("name, dc", [
    ("30/360", BB), ("30E/360", E), ("30E/360 ISDA", EI), ("Actual/360", DayCount.ACT_360),
    ("act/365 fixed", DayCount.ACT_365_FIXED), ("ACT/365L", DayCount.ACT_365_LEAP),
    ("Actual/Actual (ICMA)", DayCount.ACT_ACT_ICMA), ("ACT/ACT ISDA", DayCount.ACT_ACT_ISDA),
])
def test_parse_names(name, dc):
    assert parse_day_count(name) is dc


def test_ambiguous_names_are_refused():
    for name in ("ACT/ACT", "30/360 US", "ACT/365"):
        with pytest.raises(ValueError):
            parse_day_count(name)


# --------------------------------------------------------------------------------------------
# Randomised checks against QuantLib

dates = st.dates(min_value=D(1950, 1, 1), max_value=D(2150, 12, 31))
month_ends = dates.map(lambda d: add_months(d, 0, True).replace(
    day=28 if d.month == 2 and d.day % 2 else add_months(d, 0, True).day))


@st.composite
def date_pairs(draw):
    """start <= end, often on the month-end days where conventions differ."""
    start = draw(st.one_of(dates, month_ends, dates.map(lambda d: d.replace(day=30)
                                                        if d.month != 2 else d)))
    gap = draw(st.one_of(st.integers(0, 40), st.integers(0, 12_000)))
    end = start + timedelta(days=gap)
    if draw(st.booleans()):
        end = add_months(end, 0, True) if end.month != 2 else end.replace(
            day=28 + (end.year % 4 == 0 and (end.year % 100 != 0 or end.year % 400 == 0)))
    assume(end >= start and end <= D(2190, 12, 31))
    return start, end


@given(pair=date_pairs(), dc=st.sampled_from(list(SIMPLE_DAY_COUNTS)))
def test_simple_day_counts_match_quantlib(pair, dc):
    start, end = pair
    ql_dc = SIMPLE_DAY_COUNTS[dc]
    assert float(year_fraction(dc, start, end)) == pytest.approx(
        ql_dc.yearFraction(qd(start), qd(end)), abs=1e-14)
    if dc.is_thirty_360:
        assert day_count_days(dc, start, end) == ql_dc.dayCount(qd(start), qd(end))


@given(pair=date_pairs(), termination_is_end=st.booleans())
def test_thirty_e_360_isda_matches_quantlib(pair, termination_is_end):
    start, end = pair
    assume(start < end)  # QuantLib returns -2 days for a zero-length period ending on 28 Feb
    termination = end if termination_is_end else end + timedelta(days=365)
    ql_dc = ql.Thirty360(ql.Thirty360.German, qd(termination))
    assert day_count_days(EI, start, end, termination=termination) == ql_dc.dayCount(
        qd(start), qd(end))


frequencies = st.sampled_from([Frequency.ANNUAL, Frequency.SEMIANNUAL, Frequency.QUARTERLY,
                               Frequency.MONTHLY])


@given(ref_start=st.dates(min_value=D(1960, 1, 1), max_value=D(2140, 1, 1)), f=frequencies,
       a=st.floats(0, 1), b=st.floats(0, 1))
def test_icma_regular_period_matches_quantlib(ref_start, f, a, b):
    ref_end = add_months(ref_start, f.months)
    span = (ref_end - ref_start).days
    start = ref_start + timedelta(days=int(min(a, b) * span))
    end = ref_start + timedelta(days=int(max(a, b) * span))
    mine = year_fraction(DayCount.ACT_ACT_ICMA, start, end, ref_start=ref_start, ref_end=ref_end,
                         frequency=f)
    theirs = ql.ActualActual(ql.ActualActual.ISMA).yearFraction(
        qd(start), qd(end), qd(ref_start), qd(ref_end))
    assert float(mine) == pytest.approx(theirs, abs=1e-14)


@given(coupon_date=st.dates(min_value=D(1960, 1, 1), max_value=D(2140, 1, 1)), f=frequencies,
       stub_days=st.integers(1, 700), front=st.booleans())
def test_icma_stubs_match_quantlib(coupon_date, f, stub_days, front):
    """Short and long stubs: notional periods rolled from the regular coupon date."""
    coupon_date = coupon_date.replace(day=min(coupon_date.day, 28))  # no month-end ambiguity
    tenor = f.months
    assume(stub_days < 2 * 365 * tenor / 12)  # at most a long stub (under two periods)
    isma = ql.ActualActual(ql.ActualActual.ISMA)
    if front:  # stub ends on the regular date `coupon_date`
        start, end = coupon_date - timedelta(days=stub_days), coupon_date
        notional, n = [end], 0
        while notional[-1] > start:
            n += 1
            notional.append(add_months(end, -n * tenor))
        notional.reverse()
        theirs = isma.yearFraction(qd(start), qd(end), qd(add_months(end, -tenor)), qd(end))
    else:  # stub starts on the regular date
        start, end = coupon_date, coupon_date + timedelta(days=stub_days)
        notional, n = [start], 0
        while notional[-1] < end:
            n += 1
            notional.append(add_months(start, n * tenor))
        theirs = isma.yearFraction(qd(start), qd(end), qd(start), qd(add_months(start, tenor)))
    mine = icma_fraction(start, end, notional, f)
    assert float(mine) == pytest.approx(theirs, abs=1e-13)


# --------------------------------------------------------------------------------------------
# Properties


@given(a=dates, gaps=st.tuples(st.integers(0, 4000), st.integers(0, 4000)),
       dc=st.sampled_from([DayCount.ACT_360, DayCount.ACT_365_FIXED, DayCount.ACT_ACT_ISDA]))
def test_actual_day_counts_add_up_exactly(a, gaps, dc):
    b = a + timedelta(days=gaps[0])
    c = b + timedelta(days=gaps[1])
    assume(c <= D(2190, 1, 1))
    assert year_fraction(dc, a, c) == year_fraction(dc, a, b) + year_fraction(dc, b, c)


@given(start=dates, months=st.integers(0, 600))
def test_thirty_360_whole_months_are_exact(start, months):
    # Day 27 at most: 30E/360 ISDA rightly counts 28 February (month-end) as the 30th.
    start = start.replace(day=min(start.day, 27))
    end = add_months(start, months)
    for dc in (BB, E, EI):
        assert year_fraction(dc, start, end, termination=D(2999, 1, 1)) == Fraction(months, 12)


@given(start=dates, f=frequencies, periods=st.integers(1, 40))
def test_icma_regular_coupons_are_exactly_one_over_frequency(start, f, periods):
    grid = [add_months(start, k * f.months) for k in range(periods + 1)]
    assert icma_fraction(grid[0], grid[-1], grid, f) == Fraction(periods, int(f))
