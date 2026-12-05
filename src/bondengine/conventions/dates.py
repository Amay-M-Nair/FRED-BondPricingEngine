"""Small date helpers: month arithmetic, month ends and leap years."""

import calendar as _calendar
from datetime import date


def is_leap(year: int) -> bool:
    return _calendar.isleap(year)


def days_in_month(year: int, month: int) -> int:
    return _calendar.monthrange(year, month)[1]


def end_of_month(d: date) -> date:
    """Last calendar day of `d`'s month."""
    return d.replace(day=days_in_month(d.year, d.month))


def is_end_of_month(d: date) -> bool:
    """True if `d` is the last calendar day of its month."""
    return d.day == days_in_month(d.year, d.month)


def is_last_of_february(d: date) -> bool:
    return d.month == 2 and is_end_of_month(d)


def add_months(d: date, months: int, end_of_month_rule: bool = False) -> date:
    """Move `d` by a whole number of months.

    The day is kept where possible and clamped to the month's length otherwise
    (31 Aug + 6 months = 28 or 29 Feb). With `end_of_month_rule`, a date on the last day of its
    month always lands on the last day of the target month (28 Feb + 6 months = 31 Aug).
    """
    total = d.year * 12 + (d.month - 1) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    last = days_in_month(year, month)
    if end_of_month_rule and is_end_of_month(d):
        return date(year, month, last)
    return date(year, month, min(d.day, last))
