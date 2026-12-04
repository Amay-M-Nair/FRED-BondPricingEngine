"""Holiday calendars and business-day adjustment, checked against QuantLib day by day."""

from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.conventions import CALENDARS, BusinessDayConvention, adjust, get_calendar
from bondengine.conventions.adjust import parse_convention
from bondengine.conventions.calendars import easter_sunday
from ql_oracle import CALENDARS as QL_CALENDARS
from ql_oracle import CONVENTIONS, pd, qd, ql

GOV = get_calendar("US Government Bond")
NYSE = get_calendar("NYSE")


@pytest.mark.parametrize("name", list(CALENDARS))
def test_every_day_1980_to_2100_matches_quantlib(name):
    mine, theirs = CALENDARS[name], QL_CALENDARS[name]
    d, mismatches = date(1980, 1, 1), []
    while d <= date(2100, 12, 31):
        if mine.is_business_day(d) != theirs.isBusinessDay(qd(d)):
            mismatches.append(d)
        d += timedelta(days=1)
    assert mismatches == []


@pytest.mark.parametrize("easter", [
    date(2000, 4, 23), date(2024, 3, 31), date(2025, 4, 20), date(2026, 4, 5),
    date(2038, 4, 25),  # latest possible date
    date(2285, 3, 22),  # earliest possible date
])
def test_easter_known_dates(easter):
    assert easter_sunday(easter.year) == easter


@pytest.mark.parametrize("d, name", [
    (date(2026, 1, 1), "New Year's Day"),
    (date(2026, 1, 19), "Martin Luther King Jr. Day"),
    (date(2026, 2, 16), "Washington's Birthday"),
    (date(2026, 5, 25), "Memorial Day"),
    (date(2026, 6, 19), "Juneteenth"),
    (date(2026, 7, 3), "Independence Day"),  # 4 July 2026 is a Saturday
    (date(2026, 9, 7), "Labor Day"),
    (date(2026, 10, 12), "Columbus Day"),
    (date(2026, 11, 11), "Veterans Day"),
    (date(2026, 11, 26), "Thanksgiving Day"),
    (date(2026, 12, 25), "Christmas Day"),
    (date(2024, 3, 29), "Good Friday"),
])
def test_us_government_bond_holidays(d, name):
    assert GOV.holiday_name(d) == name
    assert not GOV.is_business_day(d)


def test_bond_market_open_when_stock_market_is_not_and_vice_versa():
    assert NYSE.is_business_day(date(2026, 10, 12))  # Columbus Day: stocks open, bonds closed
    assert not GOV.is_business_day(date(2026, 10, 12))
    # Good Friday 2026 is the first Friday of April (jobs report): bond market open early-close.
    assert GOV.is_business_day(date(2026, 4, 3))
    assert not NYSE.is_business_day(date(2026, 4, 3))


def test_new_year_on_saturday_is_not_moved_back():
    # 1 January 2028 is a Saturday; Friday 31 December 2027 stays a business day.
    assert GOV.is_business_day(date(2027, 12, 31))


def test_business_day_helpers():
    assert GOV.next_business_day(date(2026, 11, 25)) == date(2026, 11, 27)
    assert GOV.previous_business_day(date(2026, 11, 27)) == date(2026, 11, 25)
    assert GOV.advance(date(2026, 12, 24), 1) == date(2026, 12, 28)
    assert GOV.advance(date(2026, 12, 28), -1) == date(2026, 12, 24)
    assert GOV.advance(date(2026, 12, 25), 0) == date(2026, 12, 28)


def test_holiday_listing():
    names = [n for _, n in GOV.holidays(date(2026, 1, 1), date(2026, 12, 31))]
    assert len(names) == 11 and names[0] == "New Year's Day" and names[-1] == "Christmas Day"


dates = st.dates(min_value=date(1985, 1, 1), max_value=date(2095, 12, 31))


@given(d=dates, cal=st.sampled_from(list(CALENDARS)),
       conv=st.sampled_from(list(BusinessDayConvention)))
def test_adjust_matches_quantlib(d, cal, conv):
    expected = pd(QL_CALENDARS[cal].adjust(qd(d), CONVENTIONS[conv]))
    assert adjust(d, conv, CALENDARS[cal]) == expected


@given(d=dates, cal=st.sampled_from(list(CALENDARS)), n=st.integers(-30, 30))
def test_advance_business_days_matches_quantlib(d, cal, n):
    expected = pd(QL_CALENDARS[cal].advance(qd(d), n, ql.Days))
    assert CALENDARS[cal].advance(d, n) == expected


def test_modified_following_stays_in_month():
    # Saturday 31 January 2026: Following goes to 2 Feb, Modified Following back to 30 Jan.
    sat = date(2026, 1, 31)
    assert adjust(sat, BusinessDayConvention.FOLLOWING, GOV) == date(2026, 2, 2)
    assert adjust(sat, BusinessDayConvention.MODIFIED_FOLLOWING, GOV) == date(2026, 1, 30)
    assert adjust(sat, BusinessDayConvention.PRECEDING, GOV) == date(2026, 1, 30)
    assert adjust(sat, BusinessDayConvention.UNADJUSTED, GOV) == sat


def test_parsing_names():
    assert get_calendar("SIFMA") is CALENDARS["US Government Bond"]
    assert get_calendar("nyse") is CALENDARS["NYSE"]
    assert parse_convention("MF") is BusinessDayConvention.MODIFIED_FOLLOWING
    with pytest.raises(ValueError, match="unknown calendar"):
        get_calendar("TARGET")
