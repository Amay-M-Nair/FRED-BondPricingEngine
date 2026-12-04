"""Business-day conventions: where a date that falls on a holiday or weekend moves to."""

from datetime import date
from enum import StrEnum

from .calendars import Calendar


class BusinessDayConvention(StrEnum):
    FOLLOWING = "Following"
    MODIFIED_FOLLOWING = "Modified Following"
    PRECEDING = "Preceding"
    UNADJUSTED = "Unadjusted"

    @property
    def description(self) -> str:
        return {
            BusinessDayConvention.FOLLOWING: "Next business day.",
            BusinessDayConvention.MODIFIED_FOLLOWING:
                "Next business day, unless that is in the next month; then the previous one.",
            BusinessDayConvention.PRECEDING: "Previous business day.",
            BusinessDayConvention.UNADJUSTED: "Not moved.",
        }[self]


def adjust(d: date, convention: BusinessDayConvention, calendar: Calendar) -> date:
    """Move `d` to a business day according to `convention`."""
    if convention is BusinessDayConvention.UNADJUSTED or calendar.is_business_day(d):
        return d
    if convention is BusinessDayConvention.FOLLOWING:
        return calendar.next_business_day(d)
    if convention is BusinessDayConvention.PRECEDING:
        return calendar.previous_business_day(d)
    if convention is BusinessDayConvention.MODIFIED_FOLLOWING:
        following = calendar.next_business_day(d)
        return following if following.month == d.month else calendar.previous_business_day(d)
    raise ValueError(f"unknown business-day convention {convention!r}")


_ALIASES = {
    "following": BusinessDayConvention.FOLLOWING,
    "f": BusinessDayConvention.FOLLOWING,
    "modifiedfollowing": BusinessDayConvention.MODIFIED_FOLLOWING,
    "modfollowing": BusinessDayConvention.MODIFIED_FOLLOWING,
    "mf": BusinessDayConvention.MODIFIED_FOLLOWING,
    "preceding": BusinessDayConvention.PRECEDING,
    "p": BusinessDayConvention.PRECEDING,
    "unadjusted": BusinessDayConvention.UNADJUSTED,
    "none": BusinessDayConvention.UNADJUSTED,
}


def parse_convention(value: "str | BusinessDayConvention") -> BusinessDayConvention:
    """Read a convention from a name such as 'Modified Following' or 'MF'."""
    if isinstance(value, BusinessDayConvention):
        return value
    key = "".join(ch for ch in str(value).lower() if ch.isalnum())
    if key not in _ALIASES:
        raise ValueError(f"unknown business-day convention {value!r}; use one of: "
                         f"{', '.join(c.value for c in BusinessDayConvention)}")
    return _ALIASES[key]
