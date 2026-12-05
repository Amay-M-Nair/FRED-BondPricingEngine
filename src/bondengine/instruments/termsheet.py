"""Term sheets: the contractual description of a bond, loaded from YAML and validated.

Example (YAML):

    id: UST-4.25-2034
    type: fixed
    coupon_rate: 4.25%
    dated_date: 2024-11-15
    maturity_date: 2034-11-15
    frequency: semiannual
    day_count: ACT/ACT ICMA
    calendar: US Government Bond
    end_of_month: true

Rates are given as a percentage string ("4.25%") or as a plain decimal number (0.0425).
Unknown keys are rejected, so a typo cannot silently fall back to a default.
"""

from dataclasses import MISSING, dataclass, field, fields
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from ..conventions.adjust import BusinessDayConvention, parse_convention
from ..conventions.calendars import get_calendar
from ..conventions.daycount import DayCount, parse_day_count
from ..conventions.frequency import Frequency, parse_frequency
from ..numeric import CONTEXT
from ..schedule import StubType, parse_stub


class TermSheetError(ValueError):
    """A term sheet that is incomplete or inconsistent. `problems` lists every issue found."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("invalid term sheet:\n- " + "\n- ".join(problems))


class InstrumentType(StrEnum):
    FIXED = "fixed"
    ZERO = "zero"
    FRN = "frn"
    AMORTIZING = "amortizing"

    @property
    def label(self) -> str:
        return {
            InstrumentType.FIXED: "Fixed-rate bond",
            InstrumentType.ZERO: "Zero-coupon bond",
            InstrumentType.FRN: "Floating-rate note",
            InstrumentType.AMORTIZING: "Amortizing (sinking-fund) bond",
        }[self]


@dataclass(frozen=True)
class FloatingSpec:
    """How a floating-rate note's coupon is set: index + spread, compounded in arrears."""

    index: str = "SOFR"
    spread_bp: Decimal = Decimal(0)


@dataclass(frozen=True)
class Amortization:
    """A scheduled repayment of principal, in currency units, on a coupon date."""

    date: date
    amount: Decimal


@dataclass(frozen=True)
class TermSheet:
    id: str
    type: InstrumentType
    dated_date: date  # interest starts accruing here
    maturity_date: date
    coupon_rate: Decimal = Decimal(0)  # annual rate as a decimal: 0.0425 = 4.25%
    frequency: Frequency = Frequency.SEMIANNUAL
    day_count: DayCount = DayCount.ACT_ACT_ICMA
    calendar: str = "US Government Bond"
    accrual_adjustment: BusinessDayConvention = BusinessDayConvention.UNADJUSTED
    payment_adjustment: BusinessDayConvention = BusinessDayConvention.FOLLOWING
    end_of_month: bool = False
    stub: StubType = StubType.SHORT_FRONT
    first_coupon_date: date | None = None
    penultimate_coupon_date: date | None = None
    face_value: Decimal = Decimal(100)
    redemption: Decimal = Decimal(100)  # % of outstanding principal repaid at maturity
    ex_coupon_days: int = 0  # business days before payment that the bond trades ex-coupon
    settlement_days: int = 1  # business days from trade date to settlement
    currency: str = "USD"
    description: str = ""
    floating: FloatingSpec | None = None
    amortization: tuple[Amortization, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        problems = _validate(self)
        if problems:
            raise TermSheetError(problems)

    @property
    def is_floating(self) -> bool:
        return self.type is InstrumentType.FRN

    def to_dict(self) -> dict[str, Any]:
        """Plain dict that round-trips through `termsheet_from_dict` and YAML."""
        out: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if f.default is not MISSING or f.default_factory is not MISSING:
                default = f.default if f.default is not MISSING else f.default_factory()
                if value is None or value == default:
                    continue
            out[f.name] = _plain(f.name, value)
        return out

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.to_dict(), sort_keys=False, allow_unicode=True)


def _plain(name: str, value: Any) -> Any:
    if name == "coupon_rate":
        return f"{_strip(CONTEXT.multiply(value, Decimal(100)))}%"
    if isinstance(value, Decimal):
        return _strip(value)
    if isinstance(value, Frequency):
        return value.name.lower()
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, FloatingSpec):
        return {"index": value.index, "spread_bp": _strip(value.spread_bp)}
    if isinstance(value, tuple):
        return [{"date": a.date, "amount": _strip(a.amount)} for a in value]
    return value


def _strip(d: Decimal) -> str:
    """Decimal as a plain string without trailing zeros: Decimal('4.2500') -> '4.25'."""
    return f"{d.normalize(CONTEXT):f}"


def _validate(ts: TermSheet) -> list[str]:
    p: list[str] = []
    if not ts.id:
        p.append("id is required")
    if ts.maturity_date <= ts.dated_date:
        p.append(f"maturity_date {ts.maturity_date} must be after dated_date {ts.dated_date}")
    try:
        get_calendar(ts.calendar)
    except ValueError as e:
        p.append(str(e))
    if ts.face_value <= 0:
        p.append("face_value must be positive")
    if ts.redemption <= 0:
        p.append("redemption must be positive (a percentage of principal, usually 100)")
    if ts.ex_coupon_days < 0:
        p.append("ex_coupon_days cannot be negative")
    if ts.settlement_days < 0:
        p.append("settlement_days cannot be negative")
    if not Decimal(0) <= ts.coupon_rate < Decimal(1):
        p.append(f"coupon_rate {ts.coupon_rate} must be between 0 and 1 (e.g. 0.0425 or '4.25%')")

    if ts.type is InstrumentType.ZERO:
        if ts.coupon_rate != 0:
            p.append("a zero-coupon bond cannot have a coupon_rate")
        if ts.frequency is not Frequency.ONCE:
            p.append("a zero-coupon bond has frequency 'once'")
        if ts.first_coupon_date or ts.penultimate_coupon_date:
            p.append("a zero-coupon bond has no coupon dates")
    elif ts.frequency is Frequency.ONCE:
        p.append(f"a {ts.type.value} bond needs a coupon frequency (annual, semiannual, ...)")

    if ts.type is InstrumentType.FRN:
        if ts.floating is None:
            p.append("a floating-rate note needs a 'floating' section (index, spread_bp)")
        if ts.coupon_rate != 0:
            p.append("a floating-rate note's coupon comes from 'floating'; remove coupon_rate")
    elif ts.floating is not None:
        p.append("only a floating-rate note (type: frn) can have a 'floating' section")

    if ts.type is InstrumentType.AMORTIZING:
        if not ts.amortization:
            p.append("an amortizing bond needs an 'amortization' list of {date, amount}")
        dates = [a.date for a in ts.amortization]
        if dates != sorted(set(dates)):
            p.append("amortization dates must be strictly increasing")
        for a in ts.amortization:
            if not ts.dated_date < a.date < ts.maturity_date:
                p.append(f"amortization date {a.date} must be between dated_date and maturity")
            if a.amount <= 0:
                p.append(f"amortization amount on {a.date} must be positive")
        if sum((a.amount for a in ts.amortization), Decimal(0)) >= ts.face_value:
            p.append("amortization amounts must add up to less than face_value (the rest is "
                     "repaid at maturity)")
    elif ts.amortization:
        p.append("only an amortizing bond (type: amortizing) can have an 'amortization' list")

    if ts.first_coupon_date is not None and not (
            ts.dated_date < ts.first_coupon_date <= ts.maturity_date):
        p.append("first_coupon_date must be after dated_date and on or before maturity_date")
    if ts.penultimate_coupon_date is not None:
        lower = ts.first_coupon_date or ts.dated_date
        if not lower < ts.penultimate_coupon_date < ts.maturity_date:
            p.append("penultimate_coupon_date must be after the first coupon date (or dated "
                     "date) and before maturity_date")
    return p


# ---------------------------------------------------------------------------------------------
# Loading

_FIELD_NAMES = {f.name for f in fields(TermSheet)}
_ALIASES = {"maturity": "maturity_date", "coupon": "coupon_rate", "dated": "dated_date",
            "first_coupon": "first_coupon_date", "penultimate_coupon": "penultimate_coupon_date",
            "name": "id"}


def parse_rate(value: Any, what: str = "rate") -> Decimal:
    """'4.25%' -> 0.0425; 0.0425 -> 0.0425. Floats are read via their shortest repr."""
    if isinstance(value, bool):
        raise ValueError(f"{what}: expected a number, got {value!r}")
    text = str(value).strip().replace("_", "")
    percent = text.endswith("%")
    if percent:
        text = text[:-1].strip()
    try:
        number = CONTEXT.create_decimal(text)
    except InvalidOperation:
        raise ValueError(f"{what}: cannot read {value!r} as a number") from None
    return CONTEXT.divide(number, Decimal(100)) if percent else number


def _decimal(value: Any, what: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{what}: expected a number, got {value!r}")
    try:
        return CONTEXT.create_decimal(str(value).strip().replace("_", "").replace(",", ""))
    except InvalidOperation:
        raise ValueError(f"{what}: cannot read {value!r} as a number") from None


def _date(value: Any, what: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError(f"{what}: expected a date like 2034-11-15, got {value!r}") from None


def _int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not str(value).strip().lstrip("-").isdigit():
        raise ValueError(f"{what}: expected a whole number, got {value!r}")
    return int(value)


def _bool(value: Any, what: str) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "y", "1"):
        return True
    if text in ("false", "no", "n", "0"):
        return False
    raise ValueError(f"{what}: expected true or false, got {value!r}")


def termsheet_from_dict(data: dict[str, Any]) -> TermSheet:
    """Build and validate a term sheet from a plain dict (e.g. parsed YAML)."""
    if not isinstance(data, dict):
        raise TermSheetError(["a term sheet must be a mapping of keys to values"])
    raw = {_ALIASES.get(str(k).strip(), str(k).strip()): v for k, v in data.items()}
    problems: list[str] = []
    unknown = sorted(set(raw) - _FIELD_NAMES)
    if unknown:
        problems.append(f"unknown keys: {', '.join(unknown)}")
    for required in ("id", "type", "dated_date", "maturity_date"):
        if raw.get(required) in (None, ""):
            problems.append(f"{required} is required")
    if problems:
        raise TermSheetError(problems)

    kwargs: dict[str, Any] = {}

    def convert(name: str, fn, *args) -> None:
        if name in raw and raw[name] is not None:
            try:
                kwargs[name] = fn(raw[name], *args)
            except ValueError as e:
                problems.append(f"{name}: {e}" if not str(e).startswith(name) else str(e))

    kwargs["id"] = str(raw["id"]).strip()
    convert("type", lambda v: InstrumentType(str(v).strip().lower()))
    convert("dated_date", _date, "dated_date")
    convert("maturity_date", _date, "maturity_date")
    convert("first_coupon_date", _date, "first_coupon_date")
    convert("penultimate_coupon_date", _date, "penultimate_coupon_date")
    convert("coupon_rate", parse_rate, "coupon_rate")
    convert("frequency", parse_frequency)
    convert("day_count", parse_day_count)
    convert("calendar", lambda v: get_calendar(v).name)
    convert("accrual_adjustment", parse_convention)
    convert("payment_adjustment", parse_convention)
    convert("end_of_month", _bool, "end_of_month")
    convert("stub", parse_stub)
    convert("face_value", _decimal, "face_value")
    convert("redemption", _decimal, "redemption")
    convert("ex_coupon_days", _int, "ex_coupon_days")
    convert("settlement_days", _int, "settlement_days")
    for text_field in ("currency", "description"):
        if raw.get(text_field) is not None:
            kwargs[text_field] = str(raw[text_field]).strip()

    if kwargs.get("type") is InstrumentType.ZERO and "frequency" not in raw:
        kwargs["frequency"] = Frequency.ONCE

    if raw.get("floating") is not None:
        fl = raw["floating"]
        if not isinstance(fl, dict):
            problems.append("floating: expected a mapping with index and spread_bp")
        else:
            extra = sorted(set(fl) - {"index", "spread_bp"})
            if extra:
                problems.append(f"floating: unknown keys: {', '.join(extra)}")
            try:
                kwargs["floating"] = FloatingSpec(
                    index=str(fl.get("index", "SOFR")).strip(),
                    spread_bp=_decimal(fl.get("spread_bp", 0), "floating.spread_bp"),
                )
            except ValueError as e:
                problems.append(str(e))

    if raw.get("amortization") is not None:
        items = raw["amortization"]
        if not isinstance(items, list):
            problems.append("amortization: expected a list of {date, amount}")
        else:
            out = []
            for i, item in enumerate(items):
                if not isinstance(item, dict) or set(item) != {"date", "amount"}:
                    problems.append(f"amortization[{i}]: expected exactly 'date' and 'amount'")
                    continue
                try:
                    out.append(Amortization(_date(item["date"], f"amortization[{i}].date"),
                                            _decimal(item["amount"], f"amortization[{i}].amount")))
                except ValueError as e:
                    problems.append(str(e))
            kwargs["amortization"] = tuple(out)

    if problems:
        raise TermSheetError(problems)
    return TermSheet(**kwargs)


def _yaml_problem(e: yaml.YAMLError) -> str:
    """The parser's complaint and where it is, without its internals."""
    mark = getattr(e, "problem_mark", None)
    problem = getattr(e, "problem", None)
    if mark is None or problem is None:
        return str(e).replace(' in "<unicode string>",', "")
    where = f"line {mark.line + 1}, column {mark.column + 1}"
    context = getattr(e, "context", None)
    return f"{problem} at {where}" + (f" ({context})" if context else "")


def parse_termsheet(text: str) -> TermSheet:
    """Parse a term sheet from YAML text."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise TermSheetError([f"not valid YAML: {_yaml_problem(e)}"]) from None
    return termsheet_from_dict(data)


def load_termsheet(path: str | Path) -> TermSheet:
    """Load a term sheet from a YAML file."""
    return parse_termsheet(Path(path).read_text(encoding="utf-8"))
