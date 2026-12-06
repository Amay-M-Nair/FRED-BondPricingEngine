"""Holiday calendars: which days are business days.

Three calendars are supported:

- **US Government Bond**: the US Treasury market, following SIFMA's recommended closes.
- **NYSE**: the New York Stock Exchange.
- **Weekends only**: every weekday is a business day.

The US rules are written from the observance rules (fixed dates moved off weekends, "third
Monday in January" and so on) plus the one-off closures, and are cross-checked day by day
against QuantLib from 1980 to 2100 in the tests.
"""

from abc import ABC, abstractmethod
from datetime import date, timedelta
from functools import lru_cache
from typing import ClassVar

MON, TUE, WED, THU, FRI, SAT, SUN = range(7)


def easter_sunday(year: int) -> date:
    """Western (Gregorian) Easter Sunday, by the anonymous Gregorian algorithm."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    L = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * L) // 451
    month, day = divmod(h + L - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(d: date, month: int, day: int) -> bool:
    """A fixed-date holiday moved to Friday if it falls on Saturday, Monday if on Sunday."""
    w = d.weekday()
    return d.month == month and (
        d.day == day or (d.day == day + 1 and w == MON) or (d.day == day - 1 and w == FRI)
    )


def _new_years_day(d: date) -> bool:
    # Moved to Monday if on Sunday; not moved back to Friday 31 December if on Saturday.
    return d.month == 1 and (d.day == 1 or (d.day == 2 and d.weekday() == MON))


def _mlk_day(d: date, first_year: int) -> bool:
    return d.year >= first_year and d.month == 1 and 15 <= d.day <= 21 and d.weekday() == MON


def _washingtons_birthday(d: date) -> bool:
    if d.year >= 1971:
        return d.month == 2 and 15 <= d.day <= 21 and d.weekday() == MON
    return _observed(d, 2, 22)


def _good_friday(d: date) -> bool:
    return d == easter_sunday(d.year) - timedelta(days=2)


def _memorial_day(d: date) -> bool:
    if d.year >= 1971:
        return d.month == 5 and d.day >= 25 and d.weekday() == MON
    return _observed(d, 5, 30)


def _juneteenth(d: date) -> bool:
    return d.year >= 2022 and _observed(d, 6, 19)


def _independence_day(d: date) -> bool:
    return _observed(d, 7, 4)


def _labor_day(d: date) -> bool:
    return d.month == 9 and d.day <= 7 and d.weekday() == MON


def _columbus_day(d: date) -> bool:
    return d.year >= 1971 and d.month == 10 and 8 <= d.day <= 14 and d.weekday() == MON


def _veterans_day_no_saturday(d: date) -> bool:
    # Moved to Monday if on Sunday; the bond market stays open on the Friday before.
    if d.year <= 1970 or d.year >= 1978:
        return d.month == 11 and (d.day == 11 or (d.day == 12 and d.weekday() == MON))
    return d.month == 10 and 22 <= d.day <= 28 and d.weekday() == MON


def _thanksgiving(d: date) -> bool:
    return d.month == 11 and 22 <= d.day <= 28 and d.weekday() == THU


def _christmas(d: date) -> bool:
    return _observed(d, 12, 25)


class Calendar(ABC):
    """A business-day calendar. Weekends (Saturday, Sunday) are never business days."""

    name: str

    @abstractmethod
    def holiday_name(self, d: date) -> str | None:
        """The holiday's name if `d` is a weekday holiday, else None. Ignores weekends."""

    def is_weekend(self, d: date) -> bool:
        return d.weekday() >= SAT

    def is_holiday(self, d: date) -> bool:
        """True if `d` is a weekday on which the market is closed."""
        return d in _holiday_set(self, d.year)

    def is_business_day(self, d: date) -> bool:
        return not self.is_weekend(d) and not self.is_holiday(d)

    def holidays(self, start: date, end: date) -> list[tuple[date, str]]:
        """Weekday holidays in [start, end], with their names."""
        out = []
        for year in range(start.year, end.year + 1):
            for d, name in _holiday_list(self, year):
                if start <= d <= end:
                    out.append((d, name))
        return out

    def next_business_day(self, d: date) -> date:
        """The first business day strictly after `d`."""
        d += timedelta(days=1)
        while not self.is_business_day(d):
            d += timedelta(days=1)
        return d

    def previous_business_day(self, d: date) -> date:
        """The last business day strictly before `d`."""
        d -= timedelta(days=1)
        while not self.is_business_day(d):
            d -= timedelta(days=1)
        return d

    def advance(self, d: date, business_days: int) -> date:
        """Move `d` by a number of business days (negative moves back).

        With 0, a non-business day is moved forward to the next business day.
        """
        if business_days == 0:
            return d if self.is_business_day(d) else self.next_business_day(d)
        step = self.next_business_day if business_days > 0 else self.previous_business_day
        for _ in range(abs(business_days)):
            d = step(d)
        return d

    def __repr__(self) -> str:
        return f"<Calendar {self.name}>"

    # Calendars are stateless singletons: equal if they have the same name.
    def __eq__(self, other: object) -> bool:
        return isinstance(other, Calendar) and other.name == self.name

    def __hash__(self) -> int:
        return hash(self.name)


@lru_cache(maxsize=512)
def _holiday_list(calendar: Calendar, year: int) -> tuple[tuple[date, str], ...]:
    d, out = date(year, 1, 1), []
    while d.year == year:
        if d.weekday() < SAT:
            name = calendar.holiday_name(d)
            if name:
                out.append((d, name))
        d += timedelta(days=1)
    return tuple(out)


@lru_cache(maxsize=512)
def _holiday_set(calendar: Calendar, year: int) -> frozenset[date]:
    return frozenset(d for d, _ in _holiday_list(calendar, year))


class WeekendsOnly(Calendar):
    name = "Weekends only"

    def holiday_name(self, d: date) -> str | None:
        return None


class USGovernmentBond(Calendar):
    """US Treasury market, following SIFMA's recommended full-day closes."""

    name = "US Government Bond"


    _SPECIAL: ClassVar[dict[date, str]] = {
        date(2004, 6, 11): "Funeral of President Reagan",
        date(2012, 10, 30): "Hurricane Sandy",
        date(2018, 12, 5): "Funeral of President G. H. W. Bush",
    }

    def holiday_name(self, d: date) -> str | None:
        if _new_years_day(d):
            return "New Year's Day"
        if _mlk_day(d, first_year=1983):
            return "Martin Luther King Jr. Day"
        if _washingtons_birthday(d):
            return "Washington's Birthday"
        # Since 1996, when Good Friday is the first Friday of the month (the day the monthly
        # jobs report is published), SIFMA recommends an early close instead of a full close.
        if _good_friday(d) and not (d.year >= 1996 and d.day <= 7):
            return "Good Friday"
        if _memorial_day(d):
            return "Memorial Day"
        if _juneteenth(d):
            return "Juneteenth"
        if _independence_day(d):
            return "Independence Day"
        if _labor_day(d):
            return "Labor Day"
        if _columbus_day(d):
            return "Columbus Day"
        if _veterans_day_no_saturday(d):
            return "Veterans Day"
        if _thanksgiving(d):
            return "Thanksgiving Day"
        if _christmas(d):
            return "Christmas Day"
        return self._SPECIAL.get(d)


class NYSE(Calendar):
    """New York Stock Exchange."""

    name = "NYSE"

    _SPECIAL: ClassVar[dict[date, str]] = {
        date(1980, 11, 4): "Presidential election",
        date(1985, 9, 27): "Hurricane Gloria",
        date(1994, 4, 27): "Funeral of President Nixon",
        date(2001, 9, 11): "September 11 attacks",
        date(2001, 9, 12): "September 11 attacks",
        date(2001, 9, 13): "September 11 attacks",
        date(2001, 9, 14): "September 11 attacks",
        date(2004, 6, 11): "Funeral of President Reagan",
        date(2007, 1, 2): "Funeral of President Ford",
        date(2012, 10, 29): "Hurricane Sandy",
        date(2012, 10, 30): "Hurricane Sandy",
        date(2018, 12, 5): "Funeral of President G. H. W. Bush",
        date(2025, 1, 9): "Funeral of President Carter",
    }

    def holiday_name(self, d: date) -> str | None:
        if _new_years_day(d):
            return "New Year's Day"
        if _mlk_day(d, first_year=1998):
            return "Martin Luther King Jr. Day"
        if _washingtons_birthday(d):
            return "Washington's Birthday"
        if _good_friday(d):
            return "Good Friday"
        if _memorial_day(d):
            return "Memorial Day"
        if _juneteenth(d):
            return "Juneteenth"
        if _independence_day(d):
            return "Independence Day"
        if _labor_day(d):
            return "Labor Day"
        if _thanksgiving(d):
            return "Thanksgiving Day"
        if _christmas(d):
            return "Christmas Day"
        return self._SPECIAL.get(d)


CALENDARS: dict[str, Calendar] = {c.name: c for c in (USGovernmentBond(), NYSE(), WeekendsOnly())}

_ALIASES = {
    "usgovernmentbond": "US Government Bond",
    "usgovernmentbonds": "US Government Bond",
    "usgovbond": "US Government Bond",
    "usgov": "US Government Bond",
    "sifma": "US Government Bond",
    "ustreasury": "US Government Bond",
    "nyse": "NYSE",
    "newyorkstockexchange": "NYSE",
    "weekendsonly": "Weekends only",
    "weekends": "Weekends only",
}


def get_calendar(name: "str | Calendar") -> Calendar:
    """Look up a calendar by name, e.g. 'US Government Bond', 'SIFMA', 'NYSE', 'Weekends only'."""
    if isinstance(name, Calendar):
        return name
    key = "".join(ch for ch in str(name).lower() if ch.isalnum())
    if key not in _ALIASES:
        raise ValueError(f"unknown calendar {name!r}; use one of: {', '.join(CALENDARS)}")
    return CALENDARS[_ALIASES[key]]
