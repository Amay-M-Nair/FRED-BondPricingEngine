"""Day-count conventions: the fraction of a year between two dates.

Every fraction is returned as an exact `Fraction`, so 30/360 gives exactly 1/2 for six months
and ACT/ACT ICMA gives exactly 1/frequency for a regular coupon period.

Conventions (as defined in the 2006 ISDA Definitions, section 4.16, and ICMA Rule 251):

- **30/360 Bond Basis**: months of 30 days. A 31st start becomes the 30th; a 31st end becomes
  the 30th only if the start is the 30th or 31st.
- **30E/360** (Eurobond basis): any 31st becomes the 30th.
- **30E/360 ISDA**: any 31st, or the last day of February, becomes the 30th; except that the
  last day of February is kept when it is the bond's maturity date.
- **ACT/360**, **ACT/365F**: actual days over 360 or 365.
- **ACT/365L**: actual days over 365, or 366 if the coupon period ends in a leap year. For annual
  coupons: 366 if the period contains 29 February.
- **ACT/ACT ISDA**: days in leap years over 366 plus days in other years over 365.
- **ACT/ACT ICMA**: actual days over (frequency x actual days in the coupon period). A period
  that is not a full coupon period (a stub) is split into notional coupon periods; see
  `icma_fraction`.
"""

import itertools
from collections.abc import Sequence
from datetime import date
from enum import StrEnum
from fractions import Fraction

from .dates import is_last_of_february, is_leap
from .frequency import Frequency


class DayCount(StrEnum):
    THIRTY_360_BOND_BASIS = "30/360 Bond Basis"
    THIRTY_E_360 = "30E/360"
    THIRTY_E_360_ISDA = "30E/360 ISDA"
    ACT_360 = "ACT/360"
    ACT_365_FIXED = "ACT/365F"
    ACT_365_LEAP = "ACT/365L"
    ACT_ACT_ICMA = "ACT/ACT ICMA"
    ACT_ACT_ISDA = "ACT/ACT ISDA"

    @property
    def is_thirty_360(self) -> bool:
        return self in (DayCount.THIRTY_360_BOND_BASIS, DayCount.THIRTY_E_360,
                        DayCount.THIRTY_E_360_ISDA)

    @property
    def description(self) -> str:
        return _DESCRIPTIONS[self]


_DESCRIPTIONS = {
    DayCount.THIRTY_360_BOND_BASIS: "30-day months; 31st end → 30th only if start is 30th/31st. "
                                    "US corporate and agency bonds.",
    DayCount.THIRTY_E_360: "30-day months; every 31st → 30th. Eurobonds.",
    DayCount.THIRTY_E_360_ISDA: "30E/360, and the last day of February → 30th unless it is the "
                                "maturity date. German bonds, some swaps.",
    DayCount.ACT_360: "Actual days / 360. Money markets, SOFR and other floating-rate notes.",
    DayCount.ACT_365_FIXED: "Actual days / 365. Sterling and Canadian money markets.",
    DayCount.ACT_365_LEAP: "Actual days / 365, or 366 if the period ends in a leap year "
                           "(annual: if it contains 29 Feb).",
    DayCount.ACT_ACT_ICMA: "Actual days / (frequency × days in the coupon period). US Treasuries, "
                           "most government bonds.",
    DayCount.ACT_ACT_ISDA: "Days in leap years / 366 + days in other years / 365. Swaps.",
}


def _thirty_360_days(y1: int, m1: int, d1: int, y2: int, m2: int, d2: int) -> int:
    return 360 * (y2 - y1) + 30 * (m2 - m1) + (d2 - d1)


def day_count_days(dc: DayCount, start: date, end: date, *,
                   termination: date | None = None) -> int:
    """The number of days the convention counts between `start` and `end` (the numerator).

    `termination` (the bond's maturity date) is used only by 30E/360 ISDA.
    """
    _check_order(start, end)
    if not dc.is_thirty_360:
        return (end - start).days
    d1, d2 = start.day, end.day
    if dc is DayCount.THIRTY_360_BOND_BASIS:
        if d1 == 31:
            d1 = 30
        if d2 == 31 and d1 >= 30:
            d2 = 30
    elif dc is DayCount.THIRTY_E_360:
        d1, d2 = min(d1, 30), min(d2, 30)
    else:  # 30E/360 ISDA
        if d1 == 31 or is_last_of_february(start):
            d1 = 30
        if d2 == 31 or (is_last_of_february(end) and end != termination):
            d2 = 30
    return _thirty_360_days(start.year, start.month, d1, end.year, end.month, d2)


def year_fraction(dc: DayCount, start: date, end: date, *,
                  ref_start: date | None = None, ref_end: date | None = None,
                  frequency: Frequency | None = None,
                  termination: date | None = None) -> Fraction:
    """Exact year fraction from `start` to `end` (start <= end).

    - ACT/ACT ICMA needs the coupon period (`ref_start`, `ref_end`) that contains [start, end],
      and the `frequency`. For a stub period use `icma_fraction` with its notional periods.
    - ACT/365L uses the coupon period (`ref_start`, `ref_end`, default: start, end) and the
      `frequency` (only annual changes the rule).
    - 30E/360 ISDA uses `termination`, the bond's maturity date.
    """
    _check_order(start, end)
    if start == end:
        return Fraction(0)
    if dc.is_thirty_360:
        return Fraction(day_count_days(dc, start, end, termination=termination), 360)
    days = (end - start).days
    if dc is DayCount.ACT_360:
        return Fraction(days, 360)
    if dc is DayCount.ACT_365_FIXED:
        return Fraction(days, 365)
    if dc is DayCount.ACT_365_LEAP:
        return Fraction(days, _act_365l_denominator(ref_start or start, ref_end or end, frequency))
    if dc is DayCount.ACT_ACT_ISDA:
        return _act_act_isda(start, end)
    if dc is DayCount.ACT_ACT_ICMA:
        if ref_start is None or ref_end is None or frequency is None:
            raise ValueError("ACT/ACT ICMA needs the coupon period (ref_start, ref_end) and the "
                             "frequency")
        if not ref_start <= start <= end <= ref_end:
            raise ValueError(f"[{start}, {end}] is not inside the coupon period "
                             f"[{ref_start}, {ref_end}]; use icma_fraction for a stub")
        return _icma_regular(start, end, ref_start, ref_end, frequency)
    raise ValueError(f"unknown day count {dc!r}")


def icma_fraction(start: date, end: date, notional_dates: Sequence[date],
                  frequency: Frequency) -> Fraction:
    """ACT/ACT ICMA year fraction for [start, end], which may span several coupon periods.

    `notional_dates` are the (possibly notional) coupon dates around the period, in increasing
    order, with notional_dates[0] <= start and end <= notional_dates[-1]. Each piece of
    [start, end] inside a notional period [q0, q1] counts as days / (frequency x days(q0, q1)).
    This is how ICMA Rule 251 handles short and long stubs.
    """
    _check_order(start, end)
    q = list(notional_dates)
    if len(q) < 2 or any(a >= b for a, b in itertools.pairwise(q)):
        raise ValueError("notional_dates must be at least two strictly increasing dates")
    if not (q[0] <= start and end <= q[-1]):
        raise ValueError(f"[{start}, {end}] is not covered by the notional dates "
                         f"[{q[0]}, {q[-1]}]")
    total = Fraction(0)
    for q0, q1 in itertools.pairwise(q):
        a, b = max(start, q0), min(end, q1)
        if a < b:
            total += _icma_regular(a, b, q0, q1, frequency)
    return total


def _icma_regular(start: date, end: date, ref_start: date, ref_end: date,
                  frequency: Frequency) -> Fraction:
    if frequency is Frequency.ONCE:
        raise ValueError("ACT/ACT ICMA needs a coupon frequency")
    return Fraction((end - start).days, int(frequency) * (ref_end - ref_start).days)


def _act_act_isda(start: date, end: date) -> Fraction:
    def basis(year: int) -> int:
        return 366 if is_leap(year) else 365

    if start.year == end.year:
        return Fraction((end - start).days, basis(start.year))
    first = Fraction((date(start.year + 1, 1, 1) - start).days, basis(start.year))
    last = Fraction((end - date(end.year, 1, 1)).days, basis(end.year))
    return first + (end.year - start.year - 1) + last


def _act_365l_denominator(period_start: date, period_end: date,
                          frequency: Frequency | None) -> int:
    if frequency is Frequency.ANNUAL:
        for year in range(period_start.year, period_end.year + 1):
            if is_leap(year) and period_start < date(year, 2, 29) <= period_end:
                return 366
        return 365
    return 366 if is_leap(period_end.year) else 365


def _check_order(start: date, end: date) -> None:
    if start > end:
        raise ValueError(f"start {start} is after end {end}")


_ALIASES = {
    "30/360bondbasis": DayCount.THIRTY_360_BOND_BASIS,
    "30/360": DayCount.THIRTY_360_BOND_BASIS,
    "360/360": DayCount.THIRTY_360_BOND_BASIS,
    "bondbasis": DayCount.THIRTY_360_BOND_BASIS,
    "30e/360": DayCount.THIRTY_E_360,
    "eurobondbasis": DayCount.THIRTY_E_360,
    "30/360icma": DayCount.THIRTY_E_360,
    "30e/360isda": DayCount.THIRTY_E_360_ISDA,
    "german": DayCount.THIRTY_E_360_ISDA,
    "act/360": DayCount.ACT_360,
    "a/360": DayCount.ACT_360,
    "act/365f": DayCount.ACT_365_FIXED,
    "act/365fixed": DayCount.ACT_365_FIXED,
    "a/365f": DayCount.ACT_365_FIXED,
    "act/365l": DayCount.ACT_365_LEAP,
    "act/365leap": DayCount.ACT_365_LEAP,
    "ismayear": DayCount.ACT_365_LEAP,
    "act/acticma": DayCount.ACT_ACT_ICMA,
    "act/actisma": DayCount.ACT_ACT_ICMA,
    "act/actbond": DayCount.ACT_ACT_ICMA,
    "act/actisda": DayCount.ACT_ACT_ISDA,
    "act/acthistorical": DayCount.ACT_ACT_ISDA,
}


def parse_day_count(value: "str | DayCount") -> DayCount:
    """Read a day count from a name such as 'ACT/ACT ICMA', 'Actual/360' or '30E/360'."""
    if isinstance(value, DayCount):
        return value
    key = str(value).lower().replace("actual", "act").replace(" ", "").replace("_", "")
    key = key.replace("(", "").replace(")", "")
    if key not in _ALIASES:
        raise ValueError(f"unknown day count {value!r}; use one of: "
                         f"{', '.join(d.value for d in DayCount)}")
    return _ALIASES[key]


__all__ = ["DayCount", "day_count_days", "icma_fraction", "parse_day_count", "year_fraction"]
