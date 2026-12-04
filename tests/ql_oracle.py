"""QuantLib, used only as an independent oracle in tests: conversions to and from its types."""

from datetime import date

import pytest

ql = pytest.importorskip("QuantLib")

from bondengine.conventions import BusinessDayConvention as B  # noqa: E402
from bondengine.conventions import DayCount  # noqa: E402

CALENDARS = {
    "US Government Bond": ql.UnitedStates(ql.UnitedStates.GovernmentBond),
    "NYSE": ql.UnitedStates(ql.UnitedStates.NYSE),
    "Weekends only": ql.WeekendsOnly(),
}

CONVENTIONS = {
    B.FOLLOWING: ql.Following,
    B.MODIFIED_FOLLOWING: ql.ModifiedFollowing,
    B.PRECEDING: ql.Preceding,
    B.UNADJUSTED: ql.Unadjusted,
}

# Day counts that need no extra arguments in QuantLib.
SIMPLE_DAY_COUNTS = {
    DayCount.THIRTY_360_BOND_BASIS: ql.Thirty360(ql.Thirty360.BondBasis),
    DayCount.THIRTY_E_360: ql.Thirty360(ql.Thirty360.European),
    DayCount.ACT_360: ql.Actual360(),
    DayCount.ACT_365_FIXED: ql.Actual365Fixed(),
    DayCount.ACT_ACT_ISDA: ql.ActualActual(ql.ActualActual.ISDA),
}


def qd(d: date) -> "ql.Date":
    return ql.Date(d.day, d.month, d.year)


def pd(d: "ql.Date") -> date:
    return date(d.year(), d.month(), d.dayOfMonth())
