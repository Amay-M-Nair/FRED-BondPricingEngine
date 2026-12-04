"""Throughput benchmarks for the batch engine: `python -m benchmarks.run [sizes...]`.

For each book size (default 1,000, 100,000 and 1,000,000 random fixed-rate bonds) the book is
processed in sorted chunks, as `analyse_book` does, and each operation is timed separately:

- build: generate the cash-flow tensors from the book's terms
- price: dirty and clean price from a yield
- risk: price, modified and Macaulay duration, convexity, DV01 and elasticity together
- yield: yield from a clean price (safeguarded Newton)
- curve: dirty price on the bootstrapped FRED Treasury curve
- z-spread: Z-spread from a clean price (safeguarded Newton)
- end to end: `analyse_book` (build, curve price, yield, risk, Z-spread)

The exact Decimal reference engine is timed on 200 bonds for comparison. Small books are run
three times and the best kept; the largest once. Results go to reports/benchmarks.json and
reports/benchmarks.md.
"""

import json
import os
import platform
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np

from bondengine.batch import vectorised as V
from bondengine.batch.build import random_book
from bondengine.batch.portfolio import CHUNK, analyse_book, chunks
from bondengine.curves.bootstrap import bootstrap
from bondengine.curves.fred import MarketSnapshot, latest_snapshot
from bondengine.curves.interp import Interpolation
from bondengine.pricing.reference import price_from_yield, yield_from_price

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
VALUATION = date(2026, 12, 4)
SETTLE = date(2026, 12, 7)
SIZES = (1_000, 100_000, 1_000_000)
OPERATIONS = ("build", "price", "risk", "yield", "curve", "z-spread", "end to end")
LABELS = {
    "build": "Build cash-flow tensors",
    "price": "Price from yield",
    "risk": "Price + full risk",
    "yield": "Yield from price",
    "curve": "Price on curve",
    "z-spread": "Z-spread from price",
    "end to end": "End to end (analyse_book)",
}


def _timed(fn):
    start = time.perf_counter()
    out = fn()
    return out, time.perf_counter() - start


def run_once(n: int, curve) -> dict[str, float]:
    book = random_book(n, SETTLE, seed=2026)
    seconds = dict.fromkeys(OPERATIONS, 0.0)
    cells = 0
    rng = np.random.default_rng(1)
    iterator = iter(chunks(book, SETTLE))
    while True:
        part, dt = _timed(lambda: next(iterator, None))
        if part is None:
            break
        seconds["build"] += dt
        _, T = part
        cells += T.amounts.size
        y = rng.uniform(0.0, 0.08, len(T))
        r, dt = _timed(lambda: V.dirty_price(T, y))
        seconds["price"] += dt
        r, dt = _timed(lambda: V.risk(T, y))
        seconds["risk"] += dt
        _, dt = _timed(lambda: V.solve_yield(T, r.clean))
        seconds["yield"] += dt
        _, dt = _timed(lambda: V.dirty_on_curve(T, curve))
        seconds["curve"] += dt
        _, dt = _timed(lambda: V.z_spread(T, curve, r.clean))
        seconds["z-spread"] += dt
    _, seconds["end to end"] = _timed(lambda: analyse_book(book, SETTLE, curve=curve))
    seconds["_cells_per_bond"] = cells / n
    return seconds


def reference_rates(n: int = 200) -> dict[str, float]:
    book = random_book(n, SETTLE, seed=2026)
    sheets = [book.termsheet(i) for i in range(n)]
    _, dt_price = _timed(lambda: [price_from_yield(ts, SETTLE, "0.045") for ts in sheets])
    sample = sheets[: n // 4]
    _, dt_yield = _timed(lambda: [yield_from_price(ts, SETTLE, "98.5") for ts in sample])
    return {"price": n / dt_price, "yield": len(sample) / dt_yield}


def cpu_name() -> str:
    try:  # Windows keeps the marketing name in the registry
        import winreg

        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                             r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
        return winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    except (ImportError, OSError):
        return platform.processor() or platform.machine()


def machine() -> dict[str, str]:
    return {
        "platform": platform.platform(),
        "processor": cpu_name(),
        "cpus": str(os.cpu_count()),
        "python": platform.python_version(),
        "numpy": np.__version__,
    }


def main(sizes=SIZES) -> dict:
    quotes = MarketSnapshot.load(latest_snapshot()).curve(VALUATION)
    curve = bootstrap(quotes, Interpolation.MONOTONE_CUBIC).curve
    results = {}
    for n in sizes:
        repeats = 3 if n <= 100_000 else 1
        runs = [run_once(n, curve) for _ in range(repeats)]
        best = {op: min(r[op] for r in runs) for op in OPERATIONS}
        results[str(n)] = {"seconds": best, "bonds_per_second": {op: n / best[op]
                                                                  for op in OPERATIONS},
                           "cells_per_bond": runs[0]["_cells_per_bond"]}
        print(f"{n:>9,} bonds: " + ", ".join(f"{op} {n / best[op]:,.0f}/s" for op in OPERATIONS),
              flush=True)
    reference = reference_rates()
    print(f"reference: price {reference['price']:,.0f}/s, yield {reference['yield']:,.0f}/s")
    report = {"date": date.today().isoformat(), "machine": machine(), "chunk": CHUNK,
              "sizes": results, "reference_bonds_per_second": reference}
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "benchmarks.json").write_text(json.dumps(report, indent=1) + "\n",
                                             encoding="utf-8", newline="\n")
    (REPORTS / "benchmarks.md").write_text(markdown(report), encoding="utf-8", newline="\n")
    return report


def markdown(report: dict) -> str:
    sizes = list(report["sizes"])
    m = report["machine"]
    ref = report["reference_bonds_per_second"]
    lines = [
        "# Batch engine benchmarks",
        "",
        f"Run on {report['date']} with `python -m benchmarks.run`: {m['processor']}, "
        f"{m['cpus']} logical CPUs, {m['platform']}, Python {m['python']}, NumPy {m['numpy']}. "
        "Single process; NumPy's element-wise functions run on one core. A laptop CPU's speed "
        "varies run to run with temperature and power state: the Decimal engine measured below "
        "ran at about 140 prices a second earlier the same day.",
        "",
        "Random books of fixed-rate bonds (mostly semiannual, up to 30 years; "
        "`batch.build.random_book`, seed 2026), processed in chunks of "
        f"{report['chunk']:,} bonds sorted by number of cash flows. Throughput in bonds per "
        "second (higher is better); small books are the best of three runs.",
        "",
        "| Operation | " + " | ".join(f"{int(s):,} bonds" for s in sizes) + " |",
        "|---|" + "---:|" * len(sizes),
    ]
    for op in OPERATIONS:
        cells = [f"{report['sizes'][s]['bonds_per_second'][op]:,.0f}" for s in sizes]
        lines.append(f"| {LABELS[op]} | " + " | ".join(cells) + " |")
    largest = sizes[-1]
    seconds = report["sizes"][largest]["seconds"]
    lines += [
        "",
        f"Time for {int(largest):,} bonds: " + ", ".join(
            f"{LABELS[op].lower()} {seconds[op]:.2f} s" for op in OPERATIONS) + ".",
        "",
        "Padded tensor cells per bond (flows plus padding): " + ", ".join(
            f"{report['sizes'][s]['cells_per_bond']:.1f} ({int(s):,})" for s in sizes) + ".",
        "",
        "## Against the exact engine",
        "",
        f"The `Decimal` reference engine (34 digits) prices {ref['price']:,.0f} bonds a second "
        f"from a yield and solves {ref['yield']:,.0f} yields a second on the same kind of "
        f"bonds. At {int(largest):,} bonds the batch engine is "
        f"{report['sizes'][largest]['bonds_per_second']['price'] / ref['price']:,.0f}x faster "
        f"pricing and "
        f"{report['sizes'][largest]['bonds_per_second']['yield'] / ref['yield']:,.0f}x faster "
        "solving yields, and agrees with it to about 1e-13 in price and 1e-15 in yield "
        "(`tests/test_batch.py`).",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    main(tuple(int(a) for a in sys.argv[1:]) or SIZES)
