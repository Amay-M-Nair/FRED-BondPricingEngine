"""Padded cash-flow tensors: many bonds as (n_bonds x max_flows) float64 arrays.

Every non-floating bond the reference pricer handles discounts each cash flow with

    DF(y) = (1 + s y)^-1 x (1 + y/f)^-e        (the first factor only when s > 0)

where e is a compounding exponent in coupon periods and s the coefficient of a simple-interest
factor. Street (simple interest in the final period), Treasury (simple for the partial period,
compounded after), True and Compounded yields are all of this form, so one tensor layout and one
set of kernels serves them all. In each of them s is the same for every flow of a bond (w/f for
Treasury yields, t/f for a bond in its final period, otherwise 0), so it is stored once per bond
and the simple factor comes outside the sum: the kernels need one exponential per cash flow.

A row holds one bond's remaining flows, left-aligned; the rest of the row is padding with zero
amount (it contributes exactly nothing). Arrays are column-major (Fortran order). Amounts are per 100 of outstanding principal, like
the reference prices.

Tensors come from two places: `from_setups`, which copies the reference engine's exact setups
(any convention the reference supports, for fixed-rate, zero-coupon and amortizing bonds), and
`build.build_tensor`, which generates them directly with NumPy for whole books of fixed-rate
bullets, millions at a time.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction

import numpy as np

from ..curves.interp import DAYS_PER_YEAR
from ..numeric import CONTEXT, to_decimal
from ..pricing.reference import PricingError, PricingSetup, YieldConvention


@dataclass(frozen=True)
class BondTensor:
    ids: np.ndarray  # (n,) identifiers
    settlement: date
    convention: YieldConvention
    frequency: np.ndarray  # (n,) compounding periods a year
    accrued: np.ndarray  # (n,) per 100
    amounts: np.ndarray  # (n, m) coupon + principal per 100; 0 in padding
    simple: np.ndarray  # (n,) s: simple-interest coefficient of each bond (0 = none)
    exponent: np.ndarray  # (n, m) e: compounding exponent in periods
    periods: np.ndarray  # (n, m) t: time from settlement in coupon periods (Macaulay)
    days: np.ndarray  # (n, m) int32: payment date - settlement in days (curve pricing)
    count: np.ndarray  # (n,) number of real flows in each row

    def __len__(self) -> int:
        return len(self.ids)

    @property
    def width(self) -> int:
        return self.amounts.shape[1]

    @property
    def years(self) -> np.ndarray:
        """Payment times in years from settlement, ACT/365F."""
        return self.days / DAYS_PER_YEAR

    @property
    def nbytes(self) -> int:
        return sum(a.nbytes for a in (self.amounts, self.exponent, self.periods, self.days))


def from_setups(setups: list[PricingSetup]) -> BondTensor:
    """Pack the reference engine's setups (one convention, settlement may differ) into a tensor.

    Floating-rate notes are refused: their discount factors chain period by period.
    """
    if not setups:
        raise ValueError("no bonds to pack")
    conventions = {s.convention for s in setups}
    if len(conventions) != 1:
        raise ValueError("a tensor holds one yield convention")
    n, m = len(setups), max(len(s.flows) for s in setups)
    amounts, exponent, periods = (np.zeros((n, m)) for _ in range(3))
    days = np.zeros((n, m), dtype=np.int32)
    frequency, accrued, simple = np.zeros(n), np.zeros(n), np.zeros(n)
    count = np.zeros(n, dtype=np.int64)
    for i, s in enumerate(setups):
        if s.index_rate is not None:
            raise PricingError(f"{s.termsheet.id}: floating-rate notes are not batch-priced")
        compound_b = to_decimal(Fraction(1, s.frequency))
        frequency[i], accrued[i], count[i] = s.frequency, float(s.accrued), len(s.flows)
        row_simple = None
        for j, flow in enumerate(s.flows):
            e, b_simple = Decimal(0), Decimal(0)
            for term in flow.terms:
                if term.c != 0:
                    raise PricingError(f"{s.termsheet.id}: unsupported discount term {term}")
                if term.b == compound_b:
                    e += term.e
                elif term.e == 1 and b_simple == 0:
                    b_simple = term.b
                else:
                    raise PricingError(f"{s.termsheet.id}: unsupported discount term {term}")
            if row_simple is None:
                row_simple = b_simple
            elif b_simple != row_simple:
                raise PricingError(f"{s.termsheet.id}: simple-interest factor differs by flow")
            amounts[i, j] = float(CONTEXT.multiply(flow.amount, s.scale))
            exponent[i, j] = float(e)
            periods[i, j] = float(flow.periods)
            days[i, j] = (flow.payment_date - s.settlement).days
        simple[i] = float(row_simple or 0)
    settlements = {s.settlement for s in setups}
    F = np.asfortranarray  # column-major: row sums go column by column (see `vectorised`)
    return BondTensor(np.array([s.termsheet.id for s in setups]),
                      settlements.pop() if len(settlements) == 1 else None,
                      conventions.pop(), frequency, accrued, F(amounts), simple, F(exponent),
                      F(periods), F(days), count)
