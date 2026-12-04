"""Coupon frequency: how many coupons a bond pays per year."""

from enum import IntEnum


class Frequency(IntEnum):
    ONCE = 0  # a single payment at maturity (zero-coupon)
    ANNUAL = 1
    SEMIANNUAL = 2
    QUARTERLY = 4
    MONTHLY = 12

    @property
    def months(self) -> int:
        """Length of one regular period in months."""
        if self is Frequency.ONCE:
            raise ValueError("a zero-coupon bond has no regular coupon period")
        return 12 // self.value

    @property
    def label(self) -> str:
        return {
            Frequency.ONCE: "Once (zero coupon)",
            Frequency.ANNUAL: "Annual",
            Frequency.SEMIANNUAL: "Semiannual",
            Frequency.QUARTERLY: "Quarterly",
            Frequency.MONTHLY: "Monthly",
        }[self]


_ALIASES = {
    "once": Frequency.ONCE,
    "zero": Frequency.ONCE,
    "none": Frequency.ONCE,
    "annual": Frequency.ANNUAL,
    "annually": Frequency.ANNUAL,
    "yearly": Frequency.ANNUAL,
    "semiannual": Frequency.SEMIANNUAL,
    "semiannually": Frequency.SEMIANNUAL,
    "quarterly": Frequency.QUARTERLY,
    "monthly": Frequency.MONTHLY,
}


def parse_frequency(value: "str | int | Frequency") -> Frequency:
    """Read a frequency from a name ('semiannual') or a number of payments per year (2)."""
    if isinstance(value, Frequency):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        try:
            return Frequency(value)
        except ValueError:
            raise ValueError(f"unsupported frequency {value}; use 0, 1, 2, 4 or 12") from None
    key = str(value).strip().lower().replace("-", "").replace(" ", "").replace("_", "")
    if key.isdigit():
        return parse_frequency(int(key))
    if key not in _ALIASES:
        raise ValueError(f"unknown frequency {value!r}; use one of: once, annual, semiannual, "
                         "quarterly, monthly")
    return _ALIASES[key]
