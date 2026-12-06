"""Price and risk a whole book: chunked, sorted by width, results returned in book order.

A book is split into chunks of bonds with similar numbers of remaining flows (sorted by that
count), so each chunk's tensor is only as wide as its longest bond and memory stays bounded
however large the book. The kernels are row-independent and sum in a fixed order, so a bond's
results do not depend on the chunking.

Each bond is priced from, in order of preference, its market clean price, its yield, or (if
neither is given) the curve: its price on the bootstrapped Treasury curve with no spread.
"""

import csv
import io
from collections.abc import Iterator
from dataclasses import dataclass, fields
from datetime import date

import numpy as np

from ..conventions import parse_frequency
from ..curves.bootstrap import bootstrap
from ..curves.fred import CurveQuotes
from ..curves.interp import Curve, Interpolation
from ..instruments.universe import outstanding
from ..pricing.reference import PricingError, YieldConvention
from ..risk.keyrate import BASIS_POINT
from . import vectorised as V
from .build import FixedRateBook, build_tensor, remaining_coupons
from .tensor import BondTensor

CHUNK = 5_000  # bonds per chunk: small enough that padding stays low (sorted by width)


def chunks(book: FixedRateBook, settlement: date,
           convention: YieldConvention = YieldConvention.STREET, size: int = CHUNK
           ) -> Iterator[tuple[np.ndarray, BondTensor]]:
    """(positions in the book, tensor) for chunks of bonds sorted by number of flows."""
    order = np.argsort(remaining_coupons(book, settlement), kind="stable")
    for start in range(0, len(book), size):
        index = order[start:start + size]
        yield index, build_tensor(book.take(index), settlement, convention)


@dataclass(frozen=True)
class BookResult:
    """Per-bond results in book order. Prices per 100; DV01 per 100 of face."""

    ids: np.ndarray
    face: np.ndarray
    flows: np.ndarray
    source: np.ndarray  # "price", "yield" or "curve": where each bond's price came from
    clean: np.ndarray
    dirty: np.ndarray
    accrued: np.ndarray
    yield_: np.ndarray
    modified_duration: np.ndarray
    macaulay_duration: np.ndarray
    convexity: np.ndarray
    dv01: np.ndarray
    price_elasticity: np.ndarray
    curve_clean: np.ndarray  # NaN without a curve
    z_spread: np.ndarray  # NaN without a curve

    @property
    def market_value(self) -> np.ndarray:
        return self.face * self.dirty / 100.0

    def summary(self) -> dict[str, float]:
        mv = self.market_value
        total = float(mv.sum())
        weight = mv / total

        def avg(x: np.ndarray) -> float:
            return float(np.dot(weight, x))

        return {
            "bonds": len(self.ids),
            "face": float(self.face.sum()),
            "market_value": total,
            "yield": avg(self.yield_),
            "modified_duration": avg(self.modified_duration),
            "macaulay_duration": avg(self.macaulay_duration),
            "convexity": avg(self.convexity),
            "dv01": float(np.dot(self.face / 100.0, self.dv01)),
            "z_spread": avg(np.nan_to_num(self.z_spread)) if np.isfinite(self.z_spread).all()
            else float("nan"),
        }

    def frame(self):
        import pandas as pd

        return pd.DataFrame({f.name: getattr(self, f.name) for f in fields(self)}
                            | {"market_value": self.market_value})


def analyse_book(book: FixedRateBook, settlement: date,
                 convention: YieldConvention = YieldConvention.STREET, *,
                 clean: np.ndarray | None = None, yields: np.ndarray | None = None,
                 curve: Curve | None = None, size: int = CHUNK) -> BookResult:
    n = len(book)
    clean = np.full(n, np.nan) if clean is None else np.asarray(clean, dtype=float)
    yields = np.full(n, np.nan) if yields is None else np.asarray(yields, dtype=float)
    unpriced = np.isnan(clean) & np.isnan(yields)
    if unpriced.any() and curve is None:
        raise PricingError(f"{int(unpriced.sum())} bonds have no price or yield, and no curve "
                           "was given to price them")
    names = ("flows", "clean", "dirty", "accrued", "yield_", "modified_duration",
             "macaulay_duration", "convexity", "dv01", "price_elasticity", "curve_clean",
             "z_spread")
    out = {name: np.full(n, np.nan) for name in names}
    source = np.where(~np.isnan(clean), "price", np.where(~np.isnan(yields), "yield", "curve"))
    for index, T in chunks(book, settlement, convention, size):
        c, y = clean[index].copy(), yields[index].copy()
        if curve is not None:
            curve_clean = V.dirty_on_curve(T, curve) - T.accrued
            out["curve_clean"][index] = curve_clean
            c = np.where(np.isnan(c) & np.isnan(y), curve_clean, c)
        need_yield = ~np.isnan(c)
        if need_yield.any():
            y = np.where(need_yield, V.solve_yield(T, np.where(need_yield, c, 100.0)), y)
        r = V.risk(T, y)
        for name in names[1:-2]:
            out[name][index] = getattr(r, name)
        out["flows"][index] = T.count
        if curve is not None:
            out["z_spread"][index] = V.z_spread(T, curve, r.clean)
    return BookResult(book.ids, book.face, out.pop("flows").astype(np.int64), source, **out)


@dataclass(frozen=True)
class BookKeyRates:
    labels: tuple[str, ...]
    durations: np.ndarray  # (n_bonds, n_tenors)
    portfolio: np.ndarray  # (n_tenors,) market-value-weighted key-rate durations
    kr01: np.ndarray  # (n_tenors,) currency change for +1 bp in each quote, whole book


def book_key_rates(book: FixedRateBook, settlement: date, quotes: CurveQuotes,
                   method: Interpolation, z_spread: np.ndarray, *, size: int = CHUNK,
                   bump=BASIS_POINT) -> BookKeyRates:
    """Key-rate durations of every bond (1 bp bumps of each quote, Z-spread held), at once.

    The 2 x (tenors) bumped curves are bootstrapped once and shared by the whole book.
    """
    base = bootstrap(quotes, method).curve
    bumped = [(bootstrap(quotes.shifted({t.label: bump}), method, initial=base).curve,
               bootstrap(quotes.shifted({t.label: -bump}), method, initial=base).curve)
              for t in quotes.tenors]
    n, k, h = len(book), len(quotes.tenors), float(bump)
    durations = np.zeros((n, k))
    dirty = np.zeros(n)
    change = np.zeros((n, k))
    z = np.nan_to_num(np.asarray(z_spread, dtype=float))
    for index, T in chunks(book, settlement, YieldConvention.STREET, size):
        p = V.dirty_on_curve(T, base, z[index])
        dirty[index] = p
        for j, (up, down) in enumerate(bumped):
            delta = V.dirty_on_curve(T, up, z[index]) - V.dirty_on_curve(T, down, z[index])
            durations[index, j] = -delta / (2 * p * h)
            change[index, j] = delta / 2
    mv = book.face * dirty / 100.0
    return BookKeyRates(tuple(t.label for t in quotes.tenors), durations,
                        mv @ durations / mv.sum(), (book.face / 100.0) @ change)


# ---------------------------------------------------------------------------------------------
# Books from data


def treasury_book(records: list[dict], settlement: date, face: float = 1_000_000.0,
                  known_on: date | None = None) -> FixedRateBook:
    """Every fixed-coupon Treasury in the auction records issued by settlement and maturing
    after it, using only auctions held by `known_on` (default: settlement)."""
    sheets = sorted((o.auction.termsheet for o in outstanding(records, settlement, known_on)
                     .values()), key=lambda ts: (ts.maturity_date, ts.id))
    n = len(sheets)
    return FixedRateBook(
        ids=np.array([ts.id for ts in sheets]),
        coupon=np.array([float(ts.coupon_rate) for ts in sheets]),
        maturity=np.array([ts.maturity_date for ts in sheets], dtype="datetime64[D]"),
        dated=np.array([ts.dated_date for ts in sheets], dtype="datetime64[D]"),
        frequency=np.array([int(ts.frequency) for ts in sheets]),
        end_of_month=np.array([ts.end_of_month for ts in sheets]),
        face=np.full(n, face),
    )


CSV_COLUMNS = ("id", "coupon_pct", "maturity", "dated_date", "frequency", "end_of_month", "face",
               "clean_price", "yield_pct")
TEMPLATE = """id,coupon_pct,maturity,dated_date,frequency,end_of_month,face,clean_price,yield_pct
UST-4.25-2034,4.25,2034-11-15,2024-11-15,semiannual,true,5000000,97.84375,
CORP-5.10-2031,5.10,2031-03-01,2024-03-01,semiannual,false,2000000,,5.35
UST-3.875-2030,3.875,2030-04-30,2023-04-30,semiannual,true,3000000,,
"""


# Plausible ranges: values outside them are typing mistakes (a price of 0, a 400% coupon),
# which would otherwise "solve" to absurd yields.
COUPON_RANGE = (0.0, 50.0)  # % a year
PRICE_RANGE = (0.0, 500.0)  # clean, per 100; the lower end is excluded
YIELD_RANGE = (-10.0, 100.0)  # % a year
FACE_MAX = 1e13
TRUE, FALSE = ("true", "yes", "y", "1"), ("false", "no", "n", "0")


def decode_text(data: bytes) -> str:
    """Text of an uploaded file: UTF-8 (with or without the byte-order mark Excel writes),
    else Windows-1252, the other encoding Excel and Notepad save CSVs in."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


@dataclass(frozen=True)
class PortfolioFile:
    """The bonds read from a portfolio CSV, and the rows left out (one message each)."""

    book: FixedRateBook
    clean: np.ndarray  # NaN where not given
    yields: np.ndarray  # decimals; NaN where not given
    skipped: tuple[str, ...]


def _dialect(text: str) -> str:
    """The delimiter: comma, or the semicolon or tab some Excel versions write."""
    header = text.split("\n", 1)[0]
    return max((",", ";", "\t"), key=header.count)


def _number(text: str, what: str, low: float, high: float, *, open_low: bool = False,
            decimal_comma: bool = False) -> float:
    try:
        x = float(text.replace(",", ".") if decimal_comma else text)
    except ValueError:
        raise ValueError(f"{what} {text!r} is not a number") from None
    if not np.isfinite(x) or x > high or (x <= low if open_low else x < low):
        raise ValueError(f"{what} {text} is outside {'(' if open_low else '['}{low:g}, {high:g}]")
    return x


def _day(text: str, what: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{what} {text!r} is not a date (use YYYY-MM-DD)") from None


def parse_portfolio_csv(text: str, settlement: date | None = None) -> PortfolioFile:
    """Read a portfolio CSV, keeping every valid bond and listing the rows left out.

    Required columns: id, coupon_pct, maturity. Optional: dated_date (blank = on the coupon
    grid), frequency (default semiannual), end_of_month (default true), face (default 100),
    clean_price, yield_pct. A wrong or missing column fails the whole file; a bad row (a value
    that is not a number or date, or out of range, a repeated id, or, given `settlement`, a
    bond that has matured or has not started accruing by then) is left out with a message.
    """
    text = text.lstrip("\ufeff").strip()
    delimiter = _dialect(text)
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    comma = delimiter == ";"  # semicolon files come from locales that write 4,25 for 4.25
    header = [h.strip().lower() for h in (reader.fieldnames or [])]
    problems = [f"unknown column {h!r}" for h in header if h not in CSV_COLUMNS]
    problems += [f"missing column {c!r}" for c in ("id", "coupon_pct", "maturity")
                 if c not in header]
    if problems:
        raise ValueError("invalid portfolio file:\n- " + "\n- ".join(problems)
                         + f"\nExpected columns: {', '.join(CSV_COLUMNS)}")
    cols: dict[str, list] = {c: [] for c in CSV_COLUMNS}
    skipped: list[str] = []
    seen: dict[str, int] = {}
    for line, raw in enumerate(reader, start=2):
        row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}
        if not any(row.values()):
            continue  # a blank line
        bond = row["id"] or f"ROW{line}"
        try:
            if bond in seen:
                raise ValueError(f"id repeats line {seen[bond]}")
            coupon = _number(row["coupon_pct"], "coupon_pct", *COUPON_RANGE,
                             decimal_comma=comma) / 100
            maturity = _day(row["maturity"], "maturity")
            dated = _day(row["dated_date"], "dated_date") if row.get("dated_date") else None
            if dated is not None and dated >= maturity:
                raise ValueError(f"dated_date {dated} is not before maturity {maturity}")
            frequency = parse_frequency(row.get("frequency") or "semiannual")
            if int(frequency) < 1:
                raise ValueError("frequency 'once' is not supported: use a coupon of 0 with a "
                                 "regular frequency")
            eom = (row.get("end_of_month") or "true").lower()
            if eom not in TRUE + FALSE:
                raise ValueError(f"end_of_month {row['end_of_month']!r} is not true or false")
            face = _number(row.get("face") or "100", "face", 0.0, FACE_MAX, open_low=True,
                           decimal_comma=comma)
            price = (_number(row["clean_price"], "clean_price", *PRICE_RANGE, open_low=True,
                             decimal_comma=comma)
                     if row.get("clean_price") else np.nan)
            y = (_number(row["yield_pct"], "yield_pct", *YIELD_RANGE, decimal_comma=comma) / 100
                 if row.get("yield_pct") else np.nan)
            if settlement is not None and maturity <= settlement:
                raise ValueError(f"matured on {maturity}, on or before settlement {settlement}")
            if settlement is not None and dated is not None and dated > settlement:
                raise ValueError(f"starts accruing on {dated}, after settlement {settlement}")
        except (ValueError, KeyError) as err:
            skipped.append(f"line {line} ({bond}): {err}")
            continue
        seen[bond] = line
        cols["id"].append(bond)
        cols["coupon_pct"].append(coupon)
        cols["maturity"].append(np.datetime64(maturity, "D"))
        cols["dated_date"].append(np.datetime64(dated, "D") if dated else np.datetime64("NaT"))
        cols["frequency"].append(int(frequency))
        cols["end_of_month"].append(eom in TRUE)
        cols["face"].append(face)
        cols["clean_price"].append(price)
        cols["yield_pct"].append(y)
    book = FixedRateBook(np.array(cols["id"], dtype=str), np.array(cols["coupon_pct"], float),
                         np.array(cols["maturity"], dtype="datetime64[D]"),
                         np.array(cols["dated_date"], dtype="datetime64[D]"),
                         np.array(cols["frequency"], dtype=int),
                         np.array(cols["end_of_month"], dtype=bool),
                         np.array(cols["face"], float))
    return PortfolioFile(book, np.array(cols["clean_price"], float),
                         np.array(cols["yield_pct"], float), tuple(skipped))


def read_portfolio_csv(text: str, settlement: date | None = None
                       ) -> tuple[FixedRateBook, np.ndarray, np.ndarray]:
    """(book, clean prices, yields as decimals) from a CSV; blank prices/yields are NaN.

    Strict: any bad row fails the file, with every problem listed. `parse_portfolio_csv`
    keeps the good rows instead.
    """
    parsed = parse_portfolio_csv(text, settlement)
    if parsed.skipped:
        raise ValueError("invalid portfolio file:\n- " + "\n- ".join(parsed.skipped))
    if len(parsed.book) == 0:
        raise ValueError("the portfolio file has no rows")
    return parsed.book, parsed.clean, parsed.yields
