"""FRED market data: US Treasury constant-maturity (CMT) par yields and SOFR.

The H.15 release publishes, for every business day, the par yield of a notional Treasury at
each of 11 constant maturities from 1 month to 30 years (FRED series DGS1MO ... DGS30), on a
bond-equivalent (semiannual) basis. With SOFR, these are the market inputs for the curves.

The engine never calls FRED while pricing. `build_snapshot` downloads the series once (raw
responses are cached in `data/cache/fred/`, which is not committed), writes them to a dated CSV
in `data/snapshots/` and records its SHA-256 in the manifest. `MarketSnapshot.load` verifies the
hash and reads the CSV, so tests and the app never touch the network.

The API key is read from the environment or from `.env` (`FRED_API_KEY`); it is only ever sent
to FRED, and never written to a snapshot, cache file or log.
"""

import csv
import io
import json
import os
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from ..numeric import CONTEXT
from ..snapshots import register, verify

API = "https://api.stlouisfed.org/fred"
ROOT = Path(__file__).resolve().parents[2]
SNAPSHOTS = ROOT / "data" / "snapshots"
CACHE = ROOT / "data" / "cache" / "fred"
SNAPSHOT_PREFIX = "fred_h15_"


@dataclass(frozen=True)
class Tenor:
    series: str  # FRED series id
    label: str
    years: Fraction

    @property
    def t(self) -> float:
        return float(self.years)


CMT_TENORS: tuple[Tenor, ...] = (
    Tenor("DGS1MO", "1M", Fraction(1, 12)),
    Tenor("DGS3MO", "3M", Fraction(1, 4)),
    Tenor("DGS6MO", "6M", Fraction(1, 2)),
    Tenor("DGS1", "1Y", Fraction(1)),
    Tenor("DGS2", "2Y", Fraction(2)),
    Tenor("DGS3", "3Y", Fraction(3)),
    Tenor("DGS5", "5Y", Fraction(5)),
    Tenor("DGS7", "7Y", Fraction(7)),
    Tenor("DGS10", "10Y", Fraction(10)),
    Tenor("DGS20", "20Y", Fraction(20)),
    Tenor("DGS30", "30Y", Fraction(30)),
)
SOFR = "SOFR"
SERIES: tuple[str, ...] = tuple(t.series for t in CMT_TENORS) + (SOFR,)
TENOR_BY_SERIES = {t.series: t for t in CMT_TENORS}


class MarketDataError(ValueError):
    """No usable quotes (e.g. a valuation date before the snapshot starts)."""


# ---------------------------------------------------------------------------------------------
# Quotes on one date


@dataclass(frozen=True)
class CurveQuotes:
    """Treasury par yields observed on one date (decimals: 0.0412 = 4.12%)."""

    as_of: date
    tenors: tuple[Tenor, ...]
    par_yields: tuple[Decimal, ...]

    def __post_init__(self) -> None:
        if len(self.tenors) != len(self.par_yields) or len(self.tenors) < 2:
            raise MarketDataError("a curve needs at least two tenors, each with one yield")
        if any(a.years >= b.years for a, b in zip(self.tenors, self.tenors[1:])):
            raise MarketDataError("tenors must be strictly increasing")

    @property
    def times(self) -> tuple[float, ...]:
        return tuple(t.t for t in self.tenors)

    @property
    def rates(self) -> tuple[float, ...]:
        return tuple(float(y) for y in self.par_yields)

    def shifted(self, bumps: dict[str, Decimal] | Decimal) -> "CurveQuotes":
        """Quotes with each par yield moved by a bump (a decimal), keyed by tenor label."""
        if isinstance(bumps, Decimal):
            bumps = {t.label: bumps for t in self.tenors}
        return CurveQuotes(self.as_of, self.tenors,
                           tuple(CONTEXT.add(y, bumps.get(t.label, Decimal(0)))
                                 for t, y in zip(self.tenors, self.par_yields)))

    def interpolated(self, years: float) -> float:
        """Par yield at `years`, linear between quoted tenors and flat beyond them."""
        ts, ys = self.times, self.rates
        if years <= ts[0]:
            return ys[0]
        for (t0, y0), (t1, y1) in zip(zip(ts, ys), zip(ts[1:], ys[1:])):
            if years <= t1:
                return y0 + (y1 - y0) * (years - t0) / (t1 - t0)
        return ys[-1]


# ---------------------------------------------------------------------------------------------
# Snapshot


@dataclass(frozen=True)
class MarketSnapshot:
    """Daily FRED observations, as exact decimals (None where FRED has no value)."""

    name: str
    sha256: str
    dates: tuple[date, ...]
    values: dict[str, tuple[Decimal | None, ...]]  # series -> one value per date (percent)

    @classmethod
    def load(cls, path: str | Path) -> "MarketSnapshot":
        path = Path(path)
        digest = verify(path)
        rows = list(csv.reader(io.StringIO(path.read_text(encoding="utf-8"))))
        header, body = rows[0], rows[1:]
        if header[0] != "date":
            raise MarketDataError(f"{path.name}: expected a 'date' column first")
        dates = tuple(date.fromisoformat(r[0]) for r in body)
        values = {s: tuple(CONTEXT.create_decimal(r[i]) if r[i] else None for r in body)
                  for i, s in enumerate(header) if i > 0}
        return cls(path.name, digest, dates, values)

    @property
    def first_date(self) -> date:
        return self.dates[0]

    @property
    def last_date(self) -> date:
        return self.dates[-1]

    def _latest_index(self, series: str, on: date) -> int:
        column = self.values[series]
        for i in range(len(self.dates) - 1, -1, -1):
            if self.dates[i] <= on and column[i] is not None:
                return i
        raise MarketDataError(f"{self.name} has no {series} quote on or before {on}")

    def curve(self, on: date) -> CurveQuotes:
        """The par curve of the latest day on or before `on` with a 10-year quote.

        Every tenor quoted that day is used; a tenor FRED did not publish that day is left out.
        """
        i = self._latest_index("DGS10", on)
        tenors, yields = [], []
        for tenor in CMT_TENORS:
            value = self.values.get(tenor.series, ())[i] if tenor.series in self.values else None
            if value is not None:
                tenors.append(tenor)
                yields.append(CONTEXT.divide(value, Decimal(100)))
        return CurveQuotes(self.dates[i], tuple(tenors), tuple(yields))

    def sofr(self, on: date) -> tuple[date, Decimal]:
        """(observation date, SOFR as a decimal) for the latest fixing on or before `on`."""
        i = self._latest_index(SOFR, on)
        return self.dates[i], CONTEXT.divide(self.values[SOFR][i], Decimal(100))

    def history(self, series: str) -> tuple[tuple[date, Decimal], ...]:
        """Every published value of a series, in percent."""
        return tuple((d, v) for d, v in zip(self.dates, self.values[series]) if v is not None)


def snapshot_paths(directory: str | Path = SNAPSHOTS) -> list[Path]:
    """FRED snapshots in `directory`, oldest first."""
    return sorted(Path(directory).glob(f"{SNAPSHOT_PREFIX}*.csv"))


def latest_snapshot(directory: str | Path = SNAPSHOTS) -> Path:
    paths = snapshot_paths(directory)
    if not paths:
        raise MarketDataError(f"no FRED snapshot in {directory}")
    return paths[-1]


# ---------------------------------------------------------------------------------------------
# Download (only when building a snapshot)


def api_key() -> str:
    key = os.environ.get("FRED_API_KEY")
    if not key:
        from dotenv import dotenv_values

        key = dotenv_values(ROOT / ".env").get("FRED_API_KEY")
    if not key:
        raise MarketDataError("set FRED_API_KEY in the environment or in .env")
    return key


def fetch_observations(series: str, start: date, end: date, *, key: str,
                       cache_dir: Path | None = CACHE, timeout: float = 60) -> list[list[str]]:
    """[[date, value], ...] from FRED, value '' where FRED has none. Cached on disk."""
    cache = cache_dir / f"{series}_{start}_{end}.json" if cache_dir else None
    if cache is not None and cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    import requests

    response = requests.get(f"{API}/series/observations", timeout=timeout, params={
        "series_id": series, "api_key": key, "file_type": "json",
        "observation_start": start.isoformat(), "observation_end": end.isoformat()})
    if not response.ok:  # the URL holds the key: report the status only
        raise MarketDataError(f"FRED returned HTTP {response.status_code} for {series}")
    rows = [[o["date"], "" if o["value"] == "." else o["value"]]
            for o in response.json()["observations"]]
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(rows), encoding="utf-8")
    return rows


def build_snapshot(path: str | Path, start: date, end: date, fetched: date, *,
                   key: str | None = None, cache_dir: Path | None = CACHE) -> int:
    """Download every series and write one CSV row per date with any value; return the rows."""
    key = key or api_key()
    by_date: dict[str, dict[str, str]] = {}
    for series in SERIES:
        for day, value in fetch_observations(series, start, end, key=key, cache_dir=cache_dir):
            if value:
                by_date.setdefault(day, {})[series] = value
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("date",) + SERIES)
    for day in sorted(by_date):
        writer.writerow((day,) + tuple(by_date[day].get(s, "") for s in SERIES))
    path = Path(path)
    path.write_bytes(out.getvalue().encode("utf-8"))
    register(path, f"{API}/series/observations ({', '.join(SERIES)})", fetched,
             f"FRED daily Treasury CMT par yields and SOFR, {start} to {end}, in percent")
    return len(by_date)


if __name__ == "__main__":  # python -m bondengine.curves.fred 2012-01-01 2026-12-04
    import sys

    first, last = (date.fromisoformat(a) for a in sys.argv[1:3])
    target = SNAPSHOTS / f"{SNAPSHOT_PREFIX}{last}.csv"
    print(f"wrote {build_snapshot(target, first, last, date.today())} rows to {target}")
