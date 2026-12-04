"""Build cash-flow tensors for whole books of fixed-rate bullet bonds with NumPy.

`from_setups` goes bond by bond through the exact `Decimal` engine (about 5 ms a bond). This
module computes the same tensors with array arithmetic on dates, for millions of bonds, for the
conventions of US Treasury notes and bonds and of most fixed-rate bullets:

- ACT/ACT ICMA, coupon frequency 1, 2, 4 or 12 a year, 100 redemption, no ex-coupon period;
- coupon dates generated backward from maturity (`maturity - k periods`, end-of-month rule
  optional), unadjusted for accrual, with a short front stub if the dated date is off the grid;
- payment dates rolled on a business-day calendar (Following by default), which only matters
  for True yields and curve pricing.

Everything else (other day counts, long stubs, amortization, ex-coupon, zero-coupon bonds) goes
through `from_setups`. The tests check the two builders produce the same tensors.

For each bond, with prev <= settlement < next the current coupon period (`E` days long) and
`start` = max(prev, dated date):

    accrued      = 100 c/f x days(start, settlement) / E
    first coupon = 100 c/f x days(start, next) / E
    w            = days(settlement, next) / E          (the part of the period still to run)
    t_j          = w + j                                (j = 0 .. n-1)
"""

from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache

import numpy as np

from ..conventions import BusinessDayConvention, DayCount, Frequency, get_calendar
from ..instruments.termsheet import InstrumentType, TermSheet
from ..pricing.reference import PricingError, YieldConvention
from .tensor import BondTensor

ROLLS = {
    BusinessDayConvention.FOLLOWING: "following",
    BusinessDayConvention.MODIFIED_FOLLOWING: "modifiedfollowing",
    BusinessDayConvention.PRECEDING: "preceding",
}
DAY = np.timedelta64(1, "D")


@dataclass(frozen=True)
class FixedRateBook:
    """Columnar description of many fixed-rate bullet bonds (one row per bond)."""

    ids: np.ndarray  # str
    coupon: np.ndarray  # annual rate, decimal
    maturity: np.ndarray  # datetime64[D]
    dated: np.ndarray  # datetime64[D]; NaT = issued on the regular grid before settlement
    frequency: np.ndarray  # int: 1, 2, 4 or 12
    end_of_month: np.ndarray  # bool: end-of-month rule (applies if maturity is a month end)
    face: np.ndarray = field(default=None)  # holding size (currency); defaults to 100
    calendar: str = "US Government Bond"
    payment_adjustment: BusinessDayConvention = BusinessDayConvention.FOLLOWING

    def __post_init__(self) -> None:
        n = len(self.ids)
        for name in ("coupon", "maturity", "dated", "frequency", "end_of_month"):
            if len(getattr(self, name)) != n:
                raise ValueError(f"column {name} has {len(getattr(self, name))} rows, not {n}")
        if self.face is None:
            object.__setattr__(self, "face", np.full(n, 100.0))
        bad = ~np.isin(self.frequency, (1, 2, 4, 12))
        if bad.any():
            raise ValueError(f"unsupported coupon frequency for {self.ids[bad][:5].tolist()}")

    def __len__(self) -> int:
        return len(self.ids)

    def take(self, index) -> "FixedRateBook":
        return FixedRateBook(self.ids[index], self.coupon[index], self.maturity[index],
                             self.dated[index], self.frequency[index], self.end_of_month[index],
                             self.face[index], self.calendar, self.payment_adjustment)

    def termsheet(self, i: int) -> TermSheet:
        """Bond i as a term sheet for the reference engine (needs a dated date)."""
        if np.isnat(self.dated[i]):
            raise ValueError(f"{self.ids[i]}: a term sheet needs a dated date")
        return TermSheet(
            id=str(self.ids[i]), type=InstrumentType.FIXED,
            dated_date=self.dated[i].astype(date), maturity_date=self.maturity[i].astype(date),
            coupon_rate=_exact(self.coupon[i]),
            frequency=Frequency(int(self.frequency[i])), day_count=DayCount.ACT_ACT_ICMA,
            calendar=self.calendar, accrual_adjustment=BusinessDayConvention.UNADJUSTED,
            payment_adjustment=self.payment_adjustment,
            end_of_month=bool(self.end_of_month[i]))


def _exact(rate: float):
    from decimal import Decimal

    return Decimal(repr(float(rate)))


# ---------------------------------------------------------------------------------------------
# Date arithmetic on arrays


def add_months(dates: np.ndarray, months: np.ndarray, eom: np.ndarray) -> np.ndarray:
    """`conventions.dates.add_months`, element-wise on datetime64[D] arrays (broadcasting).

    The day is kept and clamped to the target month's length; with `eom` set, a date on the
    last day of its month goes to the last day of the target month. Integer arithmetic on
    month numbers with lookup tables of month starts and lengths.
    """
    day_number = dates.astype("datetime64[D]").astype(np.int64)
    month = dates.astype("datetime64[M]").astype(np.int64)
    target = month + np.asarray(months, dtype=np.int64)
    lo = int(min(month.min(), target.min()))
    hi = int(max(month.max(), target.max()))
    starts = np.arange(lo, hi + 2).astype("datetime64[M]").astype("datetime64[D]").astype(np.int64)
    lengths = np.diff(starts)
    day = day_number - starts[month - lo]
    last = lengths[month - lo] - 1
    target_last = lengths[target - lo] - 1
    offset = np.where(eom & (day == last), target_last, np.minimum(day, target_last))
    return (starts[target - lo] + offset).astype("datetime64[D]")


def _is_month_end(dates: np.ndarray) -> np.ndarray:
    return (dates + DAY).astype("datetime64[M]") != dates.astype("datetime64[M]")


@lru_cache(maxsize=32)
def _roll_table(calendar: str, roll: str, first_year: int, last_year: int) -> np.ndarray:
    """Every calendar day from 1 Jan `first_year` to 31 Dec `last_year`, rolled to a business
    day. Cached: a whole book (all its chunks) shares one table."""
    cal = get_calendar(calendar)
    start, end = date(first_year, 1, 1), date(last_year, 12, 31)
    holidays = np.array([d for d, _ in cal.holidays(date(first_year - 1, 12, 1),
                                                     date(last_year + 1, 1, 31))],
                        dtype="datetime64[D]")
    days = np.arange(np.datetime64(start, "D"), np.datetime64(end, "D") + DAY)
    return np.busday_offset(days, 0, roll=roll, holidays=holidays)


def _roll(dates: np.ndarray, calendar: str, convention: BusinessDayConvention) -> np.ndarray:
    """Business-day adjustment of an array of dates, through the cached day table."""
    roll = ROLLS.get(convention)
    if roll is None:
        return dates
    first = int(dates.min().astype("datetime64[Y]").astype(np.int64)) + 1970
    last = int(dates.max().astype("datetime64[Y]").astype(np.int64)) + 1970
    first, last = first - first % 10, last - last % 10 + 9  # decades: few distinct tables
    table = _roll_table(calendar, roll, first, last)
    return table[(dates - np.datetime64(date(first, 1, 1), "D")).astype(np.int64)]


# ---------------------------------------------------------------------------------------------
# Tensor


def remaining_coupons(book: FixedRateBook, settlement: date) -> np.ndarray:
    """Per bond, the number k of coupon dates after settlement: date(k) <= settlement < date(k-1),
    where date(k) is k periods back from maturity. It is also the bond's row width."""
    settle = np.datetime64(settlement, "D")
    maturity = book.maturity.astype("datetime64[D]")
    step = 12 // book.frequency.astype(np.int64)
    eom = book.end_of_month & _is_month_end(maturity)

    def coupon_date(k: np.ndarray) -> np.ndarray:
        return add_months(maturity, -k * step, eom)

    months = (maturity.astype("datetime64[M]") - settle.astype("datetime64[M]")).astype(np.int64)
    k = np.maximum(months // step, 1)
    while (moved := coupon_date(k) > settle).any():
        k = k + moved
    while (moved := (k > 1) & (coupon_date(k - 1) <= settle)).any():
        k = k - moved
    return k


def build_tensor(book: FixedRateBook, settlement: date,
                 convention: YieldConvention = YieldConvention.STREET) -> BondTensor:
    if convention is YieldConvention.DISCOUNT_MARGIN:
        raise PricingError("discount margin applies to floating-rate notes only")
    settle = np.datetime64(settlement, "D")
    maturity = book.maturity.astype("datetime64[D]")
    dated = book.dated.astype("datetime64[D]")
    if (maturity <= settle).any():
        raise PricingError(f"settlement {settlement} is on or after maturity for "
                           f"{book.ids[maturity <= settle][:5].tolist()}")
    has_dated = ~np.isnat(dated)
    early = has_dated & (dated > settle)
    if early.any():
        raise PricingError(f"settlement {settlement} is before the dated date for "
                           f"{book.ids[early][:5].tolist()}")

    f = book.frequency.astype(np.int64)
    step = 12 // f
    eom = book.end_of_month & _is_month_end(maturity)
    k = remaining_coupons(book, settlement)
    prev = add_months(maturity, -k * step, eom)
    nxt = add_months(maturity, -(k - 1) * step, eom)
    start = np.where(has_dated & (dated > prev), dated, prev)

    period = (nxt - prev).astype(np.int64)
    coupon = 100.0 * book.coupon / f
    accrued = coupon * (settle - start).astype(np.int64) / period
    first = coupon * (nxt - start).astype(np.int64) / period
    w = (nxt - settle).astype(np.int64) / period

    n, m = len(book), int(k.max())
    j = np.arange(m)[None, :]
    valid = j < k[:, None]
    amounts = np.where(valid, coupon[:, None], 0.0)
    amounts[:, 0] = first
    rows = np.arange(n)
    amounts[rows, k - 1] += 100.0

    back = np.where(valid, k[:, None] - 1 - j, 0)  # flow j is paid `back` periods before maturity
    scheduled = add_months(maturity[:, None], -back * step[:, None], eom[:, None])
    payment = _roll(scheduled, book.calendar, book.payment_adjustment)
    days = np.where(valid, (payment - settle).astype(np.int64), 0).astype(np.int32)

    t = np.where(valid, w[:, None] + j, 0.0)
    if convention is YieldConvention.TRUE:
        earlier = add_months(maturity[:, None], -(back + 1) * step[:, None], eom[:, None])
        notional = (scheduled - earlier).astype(np.int64)
        t = np.where(valid, t + (payment - scheduled).astype(np.int64) / notional, 0.0)

    if convention is YieldConvention.TREASURY:
        simple = w / f
        exponent = np.where(valid, t - w[:, None], 0.0)
    else:
        simple = np.zeros(n)
        exponent = t.copy()
    if convention is not YieldConvention.COMPOUNDED:  # final coupon period: simple interest
        last = k == 1
        simple[last] = t[last, 0] / f[last]
        exponent[last, 0] = 0.0
    F = np.asfortranarray
    return BondTensor(book.ids, settlement, convention, f.astype(float), accrued, F(amounts),
                      simple, F(exponent), F(t), F(days), k)


def random_book(n: int, settlement: date, *, seed: int = 0) -> FixedRateBook:
    """A reproducible book of n random fixed-rate bonds outstanding at `settlement`.

    Mostly semiannual (like Treasuries), some annual, quarterly and monthly; maturities up to 30
    years, a fifth at month ends with the end-of-month rule; coupons on a 1/8% grid; dated
    dates on the coupon grid or, for a third of the bonds, an off-grid date giving a short first
    coupon.
    """
    rng = np.random.default_rng(seed)
    settle = np.datetime64(settlement, "D")
    frequency = rng.choice([1, 2, 4, 12], size=n, p=[0.1, 0.7, 0.1, 0.1])
    maturity = settle + rng.integers(20, 30 * 366, size=n) * DAY
    month_end = rng.random(n) < 0.2
    maturity = np.where(month_end, (maturity.astype("datetime64[M]") + 1).astype(
        "datetime64[D]") - DAY, maturity)
    eom = month_end & (rng.random(n) < 0.8)
    coupon = rng.integers(0, 65, size=n) / 800.0
    step = 12 // frequency
    # issued 1 to 20 periods before the current one; a third with an off-grid (stub) date
    months_to_maturity = (maturity.astype("datetime64[M]") - settle.astype("datetime64[M]")
                          ).astype(np.int64)
    periods_back = months_to_maturity // step + 1 + rng.integers(1, 20, size=n)
    on_grid = add_months(maturity, -periods_back * step, eom & _is_month_end(maturity))
    stub_days = rng.integers(1, 28, size=n)
    stub = rng.random(n) < 0.33
    dated = np.where(stub, on_grid + stub_days * DAY, on_grid)
    dated = np.minimum(dated, settle)
    ids = np.array([f"BOND{i:07d}" for i in range(n)])
    face = rng.integers(1, 101, size=n) * 10_000.0
    return FixedRateBook(ids, coupon, maturity, dated, frequency, eom, face)
