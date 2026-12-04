"""Cash-flow tables: from a term sheet to dated coupon and principal payments.

Each row is one accrual period: when interest accrues (accrual start and end), when it is paid
(the payment date, after business-day adjustment), the day-count fraction, the outstanding
principal, and the coupon and principal amounts.

Amounts are exact: coupon = outstanding x rate x year fraction, with the year fraction an exact
`Fraction`, converted once to a 34-digit `Decimal`. A regular semiannual coupon on 100 face at
4.25% is exactly 2.125.

Floating-rate notes get their accrual periods and principal here; their coupon amounts depend on
SOFR fixings and are left empty until market data is added (Phase 3).
"""

import csv
import io
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

from .conventions.adjust import adjust
from .conventions.calendars import get_calendar
from .conventions.dates import add_months
from .conventions.daycount import DayCount, day_count_days, icma_fraction, year_fraction
from .conventions.frequency import Frequency
from .instruments.termsheet import InstrumentType, TermSheet
from .numeric import CONTEXT, to_decimal, to_fraction
from .schedule import Schedule, generate_schedule


@dataclass(frozen=True)
class CashFlow:
    period: int  # 1-based
    accrual_start: date
    accrual_end: date
    payment_date: date
    ex_coupon_date: date | None
    regular: bool
    accrual_days: int  # days as the day count counts them (30/360 counts 30-day months)
    year_fraction: Fraction
    notional: Decimal  # principal outstanding during the period
    coupon_rate: Decimal | None  # None for a floating coupon not yet fixed
    coupon: Decimal | None
    principal: Decimal

    @property
    def total(self) -> Decimal | None:
        return None if self.coupon is None else CONTEXT.add(self.coupon, self.principal)


@dataclass(frozen=True)
class CashFlowTable:
    termsheet: TermSheet
    schedule: Schedule
    flows: tuple[CashFlow, ...]

    def __len__(self) -> int:
        return len(self.flows)

    def __iter__(self):
        return iter(self.flows)

    @property
    def total_coupons(self) -> Decimal | None:
        if any(f.coupon is None for f in self.flows):
            return None
        return _sum(f.coupon for f in self.flows)  # type: ignore[misc]

    @property
    def total_principal(self) -> Decimal:
        return _sum(f.principal for f in self.flows)

    def remaining(self, valuation_date: date) -> tuple[CashFlow, ...]:
        """Flows paid after `valuation_date`."""
        return tuple(f for f in self.flows if f.payment_date > valuation_date)

    def current_period(self, d: date) -> CashFlow | None:
        """The period whose accrual interval [start, end) contains `d`, if any."""
        for f in self.flows:
            if f.accrual_start <= d < f.accrual_end:
                return f
        return None

    COLUMNS = ("period", "accrual_start", "accrual_end", "payment_date", "ex_coupon_date",
               "regular", "accrual_days", "year_fraction", "notional", "coupon_rate", "coupon",
               "principal", "total")

    def rows(self) -> list[dict]:
        """One dict per flow, with exact values (Fraction, Decimal)."""
        return [{
            "period": f.period,
            "accrual_start": f.accrual_start,
            "accrual_end": f.accrual_end,
            "payment_date": f.payment_date,
            "ex_coupon_date": f.ex_coupon_date,
            "regular": f.regular,
            "accrual_days": f.accrual_days,
            "year_fraction": f.year_fraction,
            "notional": f.notional,
            "coupon_rate": f.coupon_rate,
            "coupon": f.coupon,
            "principal": f.principal,
            "total": f.total,
        } for f in self.flows]

    def to_csv(self) -> str:
        """Exact, deterministic CSV: year fractions as 'p/q', amounts as full decimals."""
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(self.COLUMNS)
        for row in self.rows():
            writer.writerow(["" if row[c] is None else _text(row[c]) for c in self.COLUMNS])
        return buf.getvalue()

    def to_frame(self):
        """pandas DataFrame for display and charts (numbers as floats)."""
        import pandas as pd

        rows = []
        for row in self.rows():
            rows.append({k: (float(v) if isinstance(v, (Decimal, Fraction)) else v)
                         for k, v in row.items()})
        return pd.DataFrame(rows, columns=list(self.COLUMNS))


def _text(value) -> str:
    if isinstance(value, Fraction):
        return f"{value.numerator}/{value.denominator}"
    if isinstance(value, Decimal):
        return f"{value:f}"
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _sum(values) -> Decimal:
    total = Decimal(0)
    for v in values:
        total = CONTEXT.add(total, v)
    return total


def build_schedule(ts: TermSheet) -> Schedule:
    """The accrual schedule described by a term sheet."""
    return generate_schedule(
        ts.dated_date,
        ts.maturity_date,
        ts.frequency,
        calendar=get_calendar(ts.calendar),
        convention=ts.accrual_adjustment,
        termination_convention=ts.accrual_adjustment,
        stub=ts.stub,
        end_of_month=ts.end_of_month,
        first_date=ts.first_coupon_date,
        next_to_last_date=ts.penultimate_coupon_date,
    )


def accrual_fraction(ts: TermSheet, schedule: Schedule, i: int, start: date | None = None,
                     end: date | None = None) -> Fraction:
    """Year fraction for (part of) accrual period i under the term sheet's day count.

    By default the whole period; pass `start`/`end` for a part of it (e.g. accrued interest up
    to a settlement date).
    """
    period = schedule.periods[i]
    start = period.adjusted_start if start is None else start
    end = period.adjusted_end if end is None else end
    dc = ts.day_count
    if dc is DayCount.ACT_ACT_ICMA:
        if ts.frequency is Frequency.ONCE:
            return icma_fraction(start, end, _annual_grid(period.adjusted_start,
                                                          period.adjusted_end), Frequency.ANNUAL)
        if period.regular:
            return year_fraction(dc, start, end, ref_start=period.adjusted_start,
                                 ref_end=period.adjusted_end, frequency=ts.frequency)
        return icma_fraction(start, end, schedule.notional_dates(i), ts.frequency)
    return year_fraction(dc, start, end, ref_start=period.adjusted_start,
                         ref_end=period.adjusted_end, frequency=ts.frequency,
                         termination=schedule.adjusted[-1])


def _annual_grid(start: date, end: date) -> tuple[date, ...]:
    """Yearly notional dates back from `end` to on or before `start` (zero-coupon ICMA)."""
    dates, n = [end], 0
    while dates[-1] > start:
        n += 1
        dates.append(add_months(end, -12 * n))
    return tuple(reversed(dates))


def build_cashflows(ts: TermSheet) -> CashFlowTable:
    """Generate the full cash-flow table for a term sheet."""
    schedule = build_schedule(ts)
    calendar = get_calendar(ts.calendar)
    amortization = {a.date: a.amount for a in ts.amortization}
    schedule_dates = set(schedule.unadjusted[1:-1])
    missing = sorted(d for d in amortization if d not in schedule_dates)
    if missing:
        raise ValueError("amortization dates must be coupon dates; not in the schedule: "
                         + ", ".join(str(d) for d in missing))

    rate = None if ts.is_floating else ts.coupon_rate
    outstanding = ts.face_value
    flows = []
    last = len(schedule) - 1
    for i, period in enumerate(schedule.periods):
        fraction = accrual_fraction(ts, schedule, i)
        if ts.type is InstrumentType.ZERO:
            coupon: Decimal | None = Decimal(0)
        elif rate is None:
            coupon = None
        else:
            coupon = to_decimal(to_fraction(outstanding) * to_fraction(rate) * fraction)
        if i == last:
            principal = CONTEXT.divide(CONTEXT.multiply(outstanding, ts.redemption), Decimal(100))
        else:
            principal = amortization.get(period.end, Decimal(0))
        payment = adjust(period.adjusted_end, ts.payment_adjustment, calendar)
        ex_date = calendar.advance(payment, -ts.ex_coupon_days) if ts.ex_coupon_days else None
        flows.append(CashFlow(
            period=i + 1,
            accrual_start=period.adjusted_start,
            accrual_end=period.adjusted_end,
            payment_date=payment,
            ex_coupon_date=ex_date,
            regular=period.regular,
            accrual_days=day_count_days(ts.day_count, period.adjusted_start,
                                        period.adjusted_end, termination=schedule.adjusted[-1]),
            year_fraction=fraction,
            notional=outstanding,
            coupon_rate=rate,
            coupon=coupon,
            principal=principal,
        ))
        outstanding = CONTEXT.subtract(outstanding, principal) if i < last else Decimal(0)
    return CashFlowTable(ts, schedule, tuple(flows))
