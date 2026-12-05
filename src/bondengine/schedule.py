"""Coupon schedule generation.

A schedule is the list of coupon dates from the dated date (when interest starts) to maturity.
Regular dates sit a whole number of coupon periods from an *anchor* date:

- **Backward** generation (front stubs) anchors on maturity, or on the penultimate coupon date
  if one is given, and steps back. Whatever is left at the start is a *front stub*.
- **Forward** generation (back stubs) anchors on the dated date, or on the first coupon date if
  one is given, and steps forward. Whatever is left at the end is a *back stub*.

A **short** stub is the leftover piece on its own; a **long** stub merges it with the next
regular period. An explicit first or penultimate coupon date defines the stub exactly.

Dates are generated as `anchor ± n x tenor` (not by repeated stepping), so 31 August stays the
31st in August even after passing through February. With the **end-of-month rule**, if the anchor
is the last day of its month every regular date is the last day of its month (28 Feb -> 31 Aug).

Business-day adjustment is applied after generation: the first date with `convention`, the
last with `termination_convention`, and the others with `convention`.

Checked against QuantLib's `Schedule`, which differs in two cases on purpose:

- QuantLib moves an explicit first or penultimate coupon date to month-end when the
  end-of-month rule is on (it can then produce the same date twice); here an explicit date is
  kept as given.
- QuantLib counts a holiday as "end of month" if the next business day is in the next month;
  here the end-of-month rule looks at calendar month-ends only.
"""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from .conventions.adjust import BusinessDayConvention, adjust
from .conventions.calendars import Calendar
from .conventions.dates import add_months, is_end_of_month
from .conventions.frequency import Frequency


class StubType(StrEnum):
    SHORT_FRONT = "short front"
    LONG_FRONT = "long front"
    SHORT_BACK = "short back"
    LONG_BACK = "long back"

    @property
    def backward(self) -> bool:
        """Front stubs come from backward generation, back stubs from forward generation."""
        return self in (StubType.SHORT_FRONT, StubType.LONG_FRONT)

    @property
    def long(self) -> bool:
        return self in (StubType.LONG_FRONT, StubType.LONG_BACK)


def parse_stub(value: "str | StubType") -> StubType:
    if isinstance(value, StubType):
        return value
    key = " ".join(str(value).lower().replace("_", " ").replace("-", " ").split())
    try:
        return StubType(key)
    except ValueError:
        raise ValueError(f"unknown stub type {value!r}; use one of: "
                         f"{', '.join(s.value for s in StubType)}") from None


@dataclass(frozen=True)
class Period:
    """One accrual period of a schedule."""

    index: int  # 0-based
    start: date  # unadjusted
    end: date  # unadjusted
    adjusted_start: date
    adjusted_end: date
    regular: bool


@dataclass(frozen=True)
class Schedule:
    unadjusted: tuple[date, ...]
    adjusted: tuple[date, ...]
    is_regular: tuple[bool, ...]  # one per period
    frequency: Frequency
    calendar: Calendar
    convention: BusinessDayConvention
    termination_convention: BusinessDayConvention
    anchor: date  # regular dates are anchor ± n periods
    backward: bool
    end_of_month: bool  # True if the end-of-month rule is in force for this schedule

    def __len__(self) -> int:
        """Number of periods."""
        return len(self.unadjusted) - 1

    @property
    def periods(self) -> tuple[Period, ...]:
        return tuple(
            Period(i, self.unadjusted[i], self.unadjusted[i + 1], self.adjusted[i],
                   self.adjusted[i + 1], self.is_regular[i])
            for i in range(len(self))
        )

    @property
    def stub_description(self) -> str:
        """'none', or which ends have stubs and whether they are short or long."""
        if self.frequency is Frequency.ONCE:
            return "none"
        parts = []
        for i, side in ((0, "front"), (len(self) - 1, "back")):
            if not self.is_regular[i] and not (side == "back" and len(self) == 1):
                kind = "long" if self._period_months(i) > self.frequency.months else "short"
                parts.append(f"{kind} {side}")
        return ", ".join(parts) or "none"

    def _period_months(self, i: int) -> float:
        start, end = self.unadjusted[i], self.unadjusted[i + 1]
        return (end - start).days / 30.4375

    def roll(self, n: int, base: date | None = None) -> date:
        """The date n regular periods from `base` (default: the anchor), n may be negative."""
        base = self.anchor if base is None else base
        return add_months(base, n * self.frequency.months,
                          self.end_of_month and is_end_of_month(base))

    def notional_dates(self, i: int) -> tuple[date, ...]:
        """Regular (possibly notional) coupon dates spanning period i, for ACT/ACT ICMA.

        A regular period is its own notional period. For a stub, notional coupon dates are
        extended past the stub on the regular grid: back from the period's end for a front stub,
        forward from its start for a back stub.
        """
        start, end = self.unadjusted[i], self.unadjusted[i + 1]
        if self.frequency is Frequency.ONCE or self.is_regular[i]:
            return (start, end)
        front = i < len(self) - 1 or (i == 0 and self.backward)
        if front:
            base, n = self._grid_index(end)
            dates = [end]
            while dates[-1] > start:
                n -= 1
                dates.append(self.roll(n, base))
            return tuple(reversed(dates))
        base, n = self._grid_index(start)
        dates = [start]
        while dates[-1] < end:
            n += 1
            dates.append(self.roll(n, base))
        return tuple(dates)

    def _grid_index(self, d: date) -> tuple[date, int]:
        """(base, n) with roll(n, base) == d: the anchor's grid if d lies on it, else d itself."""
        months = self.frequency.months
        n0 = round(((d.year - self.anchor.year) * 12 + d.month - self.anchor.month) / months)
        for n in (n0 - 1, n0, n0 + 1):
            if self.roll(n) == d:
                return self.anchor, n
        return d, 0


def generate_schedule(
    effective: date,
    maturity: date,
    frequency: Frequency,
    *,
    calendar: Calendar,
    convention: BusinessDayConvention = BusinessDayConvention.UNADJUSTED,
    termination_convention: BusinessDayConvention | None = None,
    stub: StubType = StubType.SHORT_FRONT,
    end_of_month: bool = False,
    first_date: date | None = None,
    next_to_last_date: date | None = None,
) -> Schedule:
    """Generate a coupon schedule from `effective` (dated date) to `maturity`.

    `first_date` and `next_to_last_date` are the optional first and penultimate coupon dates;
    they fix the stubs exactly. `stub` chooses the generation direction (front stubs: backward,
    back stubs: forward) and whether a leftover stub is kept short or merged into a long one.
    """
    if maturity <= effective:
        raise ValueError(f"maturity {maturity} must be after the effective date {effective}")
    if first_date is not None and not effective < first_date <= maturity:
        raise ValueError(f"first coupon date {first_date} must be after {effective} and on or "
                         f"before maturity {maturity}")
    if next_to_last_date is not None:
        lower = first_date or effective
        if not lower < next_to_last_date < maturity:
            raise ValueError(f"penultimate coupon date {next_to_last_date} must be after {lower} "
                             f"and before maturity {maturity}")
    if termination_convention is None:
        termination_convention = convention

    if frequency is Frequency.ONCE:
        dates, regular = [effective, maturity], [True]
        return _finish(dates, regular, frequency, calendar, convention, termination_convention,
                       anchor=maturity, backward=True, eom=False)

    months = frequency.months
    backward = stub.backward
    if backward:
        anchor = next_to_last_date or maturity
    else:
        anchor = first_date or effective
    eom = end_of_month and is_end_of_month(anchor)

    def roll(n: int, base: date = anchor) -> date:
        return add_months(base, n * months, eom and is_end_of_month(base))

    if backward:
        dates, regular = [maturity], []
        if next_to_last_date is not None:
            dates.append(next_to_last_date)
            regular.append(add_months(maturity, -months, end_of_month and is_end_of_month(
                maturity)) == next_to_last_date)
        exit_date = first_date or effective
        n = 1
        while (t := roll(-n)) >= exit_date:
            dates.append(t)
            regular.append(True)
            n += 1
        if first_date is not None and dates[-1] != first_date:
            dates.append(first_date)
            regular.append(False)
        if dates[-1] != effective:
            # Off the grid, so a stub; unless it runs exactly one period back from an explicit
            # first coupon date.
            regular.append(first_date is not None and add_months(
                first_date, -months, end_of_month and is_end_of_month(first_date)) == effective)
            dates.append(effective)
        dates.reverse()
        regular.reverse()
        if stub.long and first_date is None and not regular[0] and len(dates) > 2:
            del dates[1]
            del regular[0]
            regular[0] = False
    else:
        dates, regular = [effective], []
        if first_date is not None:
            dates.append(first_date)
            regular.append(add_months(effective, months, end_of_month and is_end_of_month(
                effective)) == first_date)
        exit_date = next_to_last_date or maturity
        n = 1
        while (t := roll(n)) <= exit_date:
            dates.append(t)
            regular.append(True)
            n += 1
        if next_to_last_date is not None and dates[-1] != next_to_last_date:
            dates.append(next_to_last_date)
            regular.append(False)
        if dates[-1] != maturity:
            regular.append(next_to_last_date is not None and add_months(
                next_to_last_date, months, end_of_month and is_end_of_month(next_to_last_date)
            ) == maturity)
            dates.append(maturity)
        if stub.long and next_to_last_date is None and not regular[-1] and len(dates) > 2:
            del dates[-2]
            del regular[-1]
            regular[-1] = False

    return _finish(dates, regular, frequency, calendar, convention, termination_convention,
                   anchor=anchor, backward=backward, eom=eom)


def _finish(dates: list[date], regular: list[bool], frequency: Frequency, calendar: Calendar,
            convention: BusinessDayConvention, termination_convention: BusinessDayConvention,
            *, anchor: date, backward: bool, eom: bool) -> Schedule:
    adjusted = [adjust(dates[0], convention, calendar)]
    adjusted += [adjust(d, convention, calendar) for d in dates[1:-1]]
    adjusted.append(adjust(dates[-1], termination_convention, calendar))
    return Schedule(
        unadjusted=tuple(dates),
        adjusted=tuple(adjusted),
        is_regular=tuple(regular),
        frequency=frequency,
        calendar=calendar,
        convention=convention,
        termination_convention=termination_convention,
        anchor=anchor,
        backward=backward,
        end_of_month=eom,
    )
