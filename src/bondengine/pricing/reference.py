"""Reference pricer: exact `Decimal` prices, yields and accrued interest.

Everything is computed in the engine's fixed 34-digit context, so results are reproducible to
the last digit and serve as the oracle for the fast batch engine (Phase 4).

**Accrued interest** = outstanding principal x coupon rate x day-count fraction from the start of
the current coupon period to settlement. If settlement falls in the ex-coupon period, the buyer
does not receive the next coupon and accrued interest is negative (minus the interest from
settlement to the coupon date).

**Time** is measured in coupon periods from settlement. A regular period counts as exactly 1;
a stub counts as frequency x its day-count fraction. The first cash flow is w periods away,
where w is the part of the current period still to run.

**Yield conventions**, all compounded at the coupon frequency f:

- ``Street``: discount factor (1 + y/f)^-t using scheduled coupon dates. In the final coupon
  period the price uses simple interest, 1 / (1 + t y/f) (the SIA street convention for US
  Treasuries).
- ``Treasury``: simple interest for the w periods to the next coupon, then compounding over the
  whole periods after it: 1 / ((1 + w y/f) (1 + y/f)^(t - w)). This is the formula the US
  Treasury uses to price auctions (31 CFR 356, Appendix B); it reproduces TreasuryDirect's
  published auction prices.
- ``True``: as street, but each payment is timed to its actual, business-day adjusted, date.
- ``Compounded``: (1 + y/f)^-t throughout, final period included (ICMA; QuantLib's
  ``Compounded``).

Zero-coupon bonds compound semiannually over notional coupon periods counted back from
maturity (the US convention for STRIPS). Floating-rate notes are priced by discount margin: see
`price_frn`.

Prices are quoted per 100 of the principal outstanding at settlement.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction

from ..cashflows import CashFlowTable, accrual_fraction, build_cashflows
from ..conventions import day_count_days, get_calendar
from ..conventions.dates import add_months, is_end_of_month
from ..instruments.termsheet import InstrumentType, TermSheet
from ..numeric import CONTEXT, to_decimal

ZERO, ONE, HUNDRED = Decimal(0), Decimal(1), Decimal(100)
ZERO_COUPON_FREQUENCY = 2  # US convention: zero-coupon yields are semiannual


class YieldConvention(StrEnum):
    STREET = "Street"
    TREASURY = "Treasury"
    TRUE = "True"
    COMPOUNDED = "Compounded"
    DISCOUNT_MARGIN = "Discount margin"  # floating-rate notes only

    @property
    def description(self) -> str:
        return {
            YieldConvention.STREET: "Compounded over scheduled coupon dates; simple interest in "
                                    "the final coupon period (SIA street convention).",
            YieldConvention.TREASURY: "Simple interest for the part of the current period still "
                                      "to run, compounded over whole periods after it (US "
                                      "Treasury auction formula, 31 CFR 356 Appendix B).",
            YieldConvention.TRUE: "Street, but each payment timed to its actual business-day "
                                  "adjusted date.",
            YieldConvention.COMPOUNDED: "Compounded throughout, including the final period "
                                        "(ICMA).",
            YieldConvention.DISCOUNT_MARGIN: "Spread over the index used to discount projected "
                                             "floating coupons.",
        }[self]


class PricingError(ValueError):
    """Inputs the pricer cannot price (settlement outside the bond's life, no solution, ...)."""


@dataclass(frozen=True)
class DiscountTerm:
    """One factor (1 + c + b*y)^-e of a discount factor, as a function of the yield y."""

    c: Decimal
    b: Decimal
    e: Decimal

    def value(self, y: Decimal) -> Decimal:
        base = CONTEXT.add(ONE, CONTEXT.add(self.c, CONTEXT.multiply(self.b, y)))
        if base <= 0:
            raise PricingError(f"a yield of {float(y) * 100:.4f}% is too low for this bond: its "
                               "discount factors would not be positive")
        if self.e == ONE:
            return CONTEXT.divide(ONE, base)
        return CONTEXT.power(base, CONTEXT.minus(self.e))


@dataclass(frozen=True)
class Flow:
    """A future cash flow and how it is discounted."""

    scheduled_date: date
    payment_date: date
    coupon: Decimal  # currency units
    principal: Decimal
    periods: Decimal  # time from settlement in coupon periods (t)
    terms: tuple[DiscountTerm, ...]

    @property
    def amount(self) -> Decimal:
        return CONTEXT.add(self.coupon, self.principal)

    def discount_factor(self, y: Decimal) -> Decimal:
        df = ONE
        for term in self.terms:
            df = CONTEXT.multiply(df, term.value(y))
        return df


@dataclass(frozen=True)
class PricingSetup:
    """Everything about a bond at a settlement date that does not depend on the yield."""

    termsheet: TermSheet
    settlement: date
    convention: YieldConvention
    frequency: int  # compounding periods per year
    flows: tuple[Flow, ...]
    scale: Decimal  # 100 / outstanding principal: converts currency to per-100 prices
    accrued: Decimal  # per 100
    accrued_days: int
    ex_coupon: bool
    outstanding: Decimal
    index_rate: Decimal | None = None  # FRNs: assumed flat index level

    def dirty_price(self, y: Decimal) -> Decimal:
        total = ZERO
        for f in self.flows:
            total = CONTEXT.add(total, CONTEXT.multiply(f.amount, f.discount_factor(y)))
        return CONTEXT.multiply(total, self.scale)


@dataclass(frozen=True)
class PricedFlow:
    scheduled_date: date
    payment_date: date
    coupon: Decimal
    principal: Decimal
    periods: Decimal
    discount_factor: Decimal
    present_value: Decimal  # per 100

    @property
    def amount(self) -> Decimal:
        return CONTEXT.add(self.coupon, self.principal)


@dataclass(frozen=True)
class BondPrice:
    setup: PricingSetup
    yield_: Decimal  # or the discount margin, for an FRN
    dirty: Decimal
    clean: Decimal
    flows: tuple[PricedFlow, ...]

    @property
    def termsheet(self) -> TermSheet:
        return self.setup.termsheet

    @property
    def settlement(self) -> date:
        return self.setup.settlement

    @property
    def accrued(self) -> Decimal:
        return self.setup.accrued

    @property
    def convention(self) -> YieldConvention:
        return self.setup.convention


# ---------------------------------------------------------------------------------------------
# Public API


def settlement_date(ts: TermSheet, trade_date: date) -> date:
    """Trade date plus the term sheet's settlement days, on the bond's calendar."""
    return get_calendar(ts.calendar).advance(trade_date, ts.settlement_days)


def setup(ts: TermSheet, settlement: date, convention: YieldConvention = YieldConvention.STREET,
          *, index_rate: Decimal | None = None) -> PricingSetup:
    """Prepare a bond for pricing at `settlement` (the work that does not depend on the yield)."""
    if ts.type is InstrumentType.FRN:
        if index_rate is None:
            raise PricingError("a floating-rate note needs an assumed index rate (e.g. SOFR)")
        return _frn_setup(ts, settlement, index_rate)
    if convention is YieldConvention.DISCOUNT_MARGIN:
        raise PricingError("discount margin applies to floating-rate notes only")
    if ts.type is InstrumentType.ZERO:
        return _zero_setup(ts, settlement, convention)
    return _coupon_setup(ts, settlement, convention)


def price_from_yield(ts: TermSheet, settlement: date, yield_: Decimal | str,
                     convention: YieldConvention = YieldConvention.STREET, *,
                     index_rate: Decimal | None = None) -> BondPrice:
    """Clean and dirty price per 100 at an annual yield (a decimal: 0.0425 = 4.25%).

    For a floating-rate note `yield_` is the discount margin (a decimal) and `index_rate` the
    assumed index level.
    """
    return price(setup(ts, settlement, convention, index_rate=index_rate), to_decimal(yield_))


def price(s: PricingSetup, y: Decimal) -> BondPrice:
    flows = []
    dirty = ZERO
    for f in s.flows:
        df = f.discount_factor(y)
        pv = CONTEXT.multiply(CONTEXT.multiply(f.amount, df), s.scale)
        dirty = CONTEXT.add(dirty, pv)
        flows.append(PricedFlow(f.scheduled_date, f.payment_date, f.coupon, f.principal,
                                f.periods, df, pv))
    return BondPrice(s, y, dirty, CONTEXT.subtract(dirty, s.accrued), tuple(flows))


def yield_from_price(ts: TermSheet, settlement: date, clean_price: Decimal | str,
                     convention: YieldConvention = YieldConvention.STREET, *,
                     index_rate: Decimal | None = None) -> BondPrice:
    """The yield (or FRN discount margin) at which the clean price per 100 is `clean_price`."""
    s = setup(ts, settlement, convention, index_rate=index_rate)
    target = CONTEXT.add(to_decimal(clean_price), s.accrued)
    return price(s, solve_yield(s, target))


def solve_yield(s: PricingSetup, target_dirty: Decimal) -> Decimal:
    """Newton's method on the dirty price, kept inside a bracket and falling back to bisection.

    The dirty price falls as the yield rises, so a bracket [lo, hi] with price(lo) >= target >=
    price(hi) always contains the answer; any Newton step that leaves it is replaced by bisection.
    """
    if not s.flows:
        raise PricingError("no cash flows remain after settlement")
    lo = _lowest_yield(s)
    hi = Decimal("0.5")
    while s.dirty_price(hi) > target_dirty:
        hi = CONTEXT.multiply(hi, Decimal(2))
        if hi > Decimal(1000):
            raise PricingError(f"a dirty price of {float(target_dirty):,.6f} is too low: no "
                               "yield up to 100,000% reaches it")
    if s.dirty_price(lo) < target_dirty:
        raise PricingError(f"a dirty price of {float(target_dirty):,.6f} is above any price "
                           f"this bond can have (at most {float(s.dirty_price(lo)):,.6f}, at "
                           "the lowest yield its discounting allows)")

    tolerance = Decimal("1e-28")
    y = _initial_guess(s, lo, hi)
    for _ in range(200):
        value = CONTEXT.subtract(s.dirty_price(y), target_dirty)
        if value == 0:
            return y
        if value > 0:
            lo = y
        else:
            hi = y
        slope = first_derivative(s, y)
        step_ok = slope != 0
        if step_ok:
            candidate = CONTEXT.subtract(y, CONTEXT.divide(value, slope))
            step_ok = lo < candidate < hi
        if not step_ok:
            candidate = CONTEXT.divide(CONTEXT.add(lo, hi), Decimal(2))
        if CONTEXT.abs(CONTEXT.subtract(candidate, y)) < tolerance:
            return candidate
        y = candidate
    raise PricingError("yield solver did not converge")


def first_derivative(s: PricingSetup, y: Decimal) -> Decimal:
    """dP/dy of the dirty price per 100."""
    total = ZERO
    for f in s.flows:
        df = f.discount_factor(y)
        l1, _ = _log_derivatives(f, y)
        total = CONTEXT.add(total, CONTEXT.multiply(CONTEXT.multiply(f.amount, df), l1))
    return CONTEXT.multiply(total, s.scale)


def second_derivative(s: PricingSetup, y: Decimal) -> Decimal:
    """d2P/dy2 of the dirty price per 100."""
    total = ZERO
    for f in s.flows:
        df = f.discount_factor(y)
        l1, l2 = _log_derivatives(f, y)
        curvature = CONTEXT.add(CONTEXT.multiply(l1, l1), l2)
        total = CONTEXT.add(total, CONTEXT.multiply(CONTEXT.multiply(f.amount, df), curvature))
    return CONTEXT.multiply(total, s.scale)


def _log_derivatives(f: Flow, y: Decimal) -> tuple[Decimal, Decimal]:
    """First and second derivative of ln(discount factor) with respect to y.

    With DF = prod (1 + c + b y)^-e:  d lnDF/dy = -sum e b/u,  d2 lnDF/dy2 = sum e b^2/u^2.
    """
    l1 = l2 = ZERO
    for t in f.terms:
        u = CONTEXT.add(ONE, CONTEXT.add(t.c, CONTEXT.multiply(t.b, y)))
        ratio = CONTEXT.divide(t.b, u)
        l1 = CONTEXT.subtract(l1, CONTEXT.multiply(t.e, ratio))
        l2 = CONTEXT.add(l2, CONTEXT.multiply(t.e, CONTEXT.multiply(ratio, ratio)))
    return l1, l2


def _lowest_yield(s: PricingSetup) -> Decimal:
    """A yield just above the point where some discount base 1 + c + b*y reaches zero."""
    bound = Decimal(-1000)
    for f in s.flows:
        for t in f.terms:
            if t.b > 0:
                limit = CONTEXT.divide(CONTEXT.subtract(CONTEXT.minus(ONE), t.c), t.b)
                bound = max(bound, limit)
    margin = CONTEXT.multiply(CONTEXT.abs(bound), Decimal("1e-9")) or Decimal("1e-9")
    return CONTEXT.add(bound, margin)


def _initial_guess(s: PricingSetup, lo: Decimal, hi: Decimal) -> Decimal:
    ts = s.termsheet
    guess = (CONTEXT.divide(ts.floating.spread_bp, Decimal(10000)) if ts.floating
             else ts.coupon_rate)
    if not lo < guess < hi:
        guess = CONTEXT.divide(CONTEXT.add(lo, hi), Decimal(2))
    return guess


# ---------------------------------------------------------------------------------------------
# Setups


def _current_period(table: CashFlowTable, settlement: date) -> int:
    flows = table.flows
    if settlement < flows[0].accrual_start:
        raise PricingError(f"settlement {settlement} is before interest starts accruing "
                           f"({flows[0].accrual_start})")
    for i, f in enumerate(flows):
        if f.accrual_start <= settlement < f.accrual_end:
            return i
    raise PricingError(f"settlement {settlement} is on or after maturity "
                       f"({flows[-1].accrual_end})")


def _compound(periods: Fraction, f: int) -> DiscountTerm:
    return DiscountTerm(ZERO, to_decimal(Fraction(1, f)), to_decimal(periods))


def _simple(periods: Fraction, f: int) -> DiscountTerm:
    return DiscountTerm(ZERO, to_decimal(periods / f), ONE)


def _coupon_setup(ts: TermSheet, settlement: date, convention: YieldConvention) -> PricingSetup:
    table = build_cashflows(ts)
    schedule = table.schedule
    k = _current_period(table, settlement)
    current = table.flows[k]
    f = int(ts.frequency)
    rate = Fraction(ts.coupon_rate)
    notional = Fraction(current.notional)

    def length(i: int) -> Fraction:  # period length in coupon periods
        flow = table.flows[i]
        return Fraction(1) if flow.regular else f * flow.year_fraction

    accrued_fraction = accrual_fraction(ts, schedule, k, end=settlement)
    ex_coupon = current.ex_coupon_date is not None and settlement >= current.ex_coupon_date
    if ex_coupon:
        accrued = -notional * rate * accrual_fraction(ts, schedule, k, start=settlement)
        accrued_days = -day_count_days(ts.day_count, settlement, current.accrual_end,
                                       termination=schedule.adjusted[-1])
    else:
        accrued = notional * rate * accrued_fraction
        accrued_days = day_count_days(ts.day_count, current.accrual_start, settlement,
                                      termination=schedule.adjusted[-1])

    w = length(k) * (1 - accrued_fraction / current.year_fraction)
    last = len(table.flows) - 1
    simple_final = k == last and convention is not YieldConvention.COMPOUNDED
    flows, periods = [], w
    for i in range(k, last + 1):
        flow = table.flows[i]
        if i > k:
            periods += length(i)
        t = periods
        if convention is YieldConvention.TRUE:
            shift = (flow.payment_date - flow.accrual_end).days
            t += length(i) * Fraction(shift, (flow.accrual_end - flow.accrual_start).days)
        coupon = ZERO if (i == k and ex_coupon) else flow.coupon
        if simple_final:
            terms = (_simple(t, f),)
        elif convention is YieldConvention.TREASURY:
            terms = (_simple(w, f), _compound(t - w, f)) if t > w else (_simple(t, f),)
        else:
            terms = (_compound(t, f),)
        flows.append(Flow(flow.accrual_end, flow.payment_date, coupon, flow.principal,
                          to_decimal(t), terms))
    return PricingSetup(ts, settlement, convention, f, tuple(flows),
                        CONTEXT.divide(HUNDRED, current.notional),
                        to_decimal(accrued * 100 / notional), accrued_days, ex_coupon,
                        current.notional)


def _zero_setup(ts: TermSheet, settlement: date, convention: YieldConvention) -> PricingSetup:
    if not ts.dated_date <= settlement < ts.maturity_date:
        raise PricingError(f"settlement {settlement} must be on or after {ts.dated_date} and "
                           f"before maturity {ts.maturity_date}")
    f = ZERO_COUPON_FREQUENCY
    months = 12 // f
    eom = ts.end_of_month and is_end_of_month(ts.maturity_date)
    n, nxt = 0, ts.maturity_date
    while (prev := add_months(ts.maturity_date, -(n + 1) * months, eom)) > settlement:
        n += 1
        nxt = prev
    # prev <= settlement < nxt; n whole notional periods from nxt to maturity
    t = Fraction((nxt - settlement).days, (nxt - prev).days) + n
    table = build_cashflows(ts)
    flow = table.flows[-1]
    if convention is YieldConvention.TRUE:
        final_start = add_months(ts.maturity_date, -months, eom)
        t += Fraction((flow.payment_date - ts.maturity_date).days,
                      (ts.maturity_date - final_start).days)
    w = Fraction((nxt - settlement).days, (nxt - prev).days)
    if n == 0 and convention is not YieldConvention.COMPOUNDED:
        terms = (_simple(t, f),)
    elif convention is YieldConvention.TREASURY:
        terms = (_simple(w, f), _compound(t - w, f))
    else:
        terms = (_compound(t, f),)
    zero_flow = Flow(ts.maturity_date, flow.payment_date, ZERO, flow.principal, to_decimal(t),
                     terms)
    return PricingSetup(ts, settlement, convention, f, (zero_flow,),
                        CONTEXT.divide(HUNDRED, ts.face_value), ZERO, 0, False, ts.face_value)


def _frn_setup(ts: TermSheet, settlement: date, index_rate: Decimal) -> PricingSetup:
    """Discount-margin pricing of a floating-rate note with a flat projected index.

    Every remaining coupon is projected at index + spread for its full period. Each flow is
    discounted period by period with simple interest at index + discount margin:
    DF_j = prod_{i<=j} 1 / (1 + (index + DM) a_i), where a_i is the day-count fraction of period
    i (from settlement for the current one). Accrued interest assumes the same index level.
    """
    table = build_cashflows(ts)
    schedule = table.schedule
    k = _current_period(table, settlement)
    current = table.flows[k]
    index = Fraction(to_decimal(index_rate))
    coupon_rate = index + Fraction(ts.floating.spread_bp) / 10000
    accrued_fraction = accrual_fraction(ts, schedule, k, end=settlement)
    accrued = Fraction(current.notional) * coupon_rate * accrued_fraction
    flows, terms, elapsed = [], [], Fraction(0)
    for i in range(k, len(table.flows)):
        flow = table.flows[i]
        a = accrual_fraction(ts, schedule, i, start=settlement) if i == k else flow.year_fraction
        elapsed += a
        terms.append(DiscountTerm(to_decimal(index * a), to_decimal(a), ONE))
        coupon = to_decimal(Fraction(flow.notional) * coupon_rate * flow.year_fraction)
        flows.append(Flow(flow.accrual_end, flow.payment_date, coupon, flow.principal,
                          to_decimal(elapsed * int(ts.frequency)), tuple(terms)))
    return PricingSetup(ts, settlement, YieldConvention.DISCOUNT_MARGIN, int(ts.frequency),
                        tuple(flows), CONTEXT.divide(HUNDRED, current.notional),
                        to_decimal(accrued * 100 / Fraction(current.notional)),
                        day_count_days(ts.day_count, current.accrual_start, settlement), False,
                        current.notional, index_rate=to_decimal(index_rate))


__all__ = [
    "BondPrice",
    "PricedFlow",
    "PricingError",
    "PricingSetup",
    "YieldConvention",
    "first_derivative",
    "price",
    "price_from_yield",
    "second_derivative",
    "settlement_date",
    "setup",
    "solve_yield",
    "yield_from_price",
]
