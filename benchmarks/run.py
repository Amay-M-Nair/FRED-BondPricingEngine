"""Throughput and latency benchmarks: `python -m benchmarks.run [sizes...]`.

For each book size (default 1,000, 100,000 and 1,000,000 random fixed-rate bonds) the book is
processed in sorted chunks, as `analyse_book` does, and each operation is timed separately:

- build: generate the cash-flow tensors from the book's terms
- price: dirty and clean price from a yield
- risk: price, modified and Macaulay duration, convexity, DV01 and elasticity together
- yield: yield from a clean price (safeguarded Newton)
- curve: dirty price on the bootstrapped FRED Treasury curve
- z-spread: Z-spread from a clean price (safeguarded Newton)
- end to end: `analyse_book` (build, curve price, yield, risk, Z-spread)

Statistics: one warm-up run is discarded, then each size is timed `REPEATS` times. The report
gives the median throughput with the minimum, maximum and coefficient of variation across the
repeats, and a 95% interval for the median (the order statistics that cover it with at least
95% probability, distribution-free). Throughput over a whole book hides how evenly the work is
spread, so the report also gives latency percentiles:

- per chunk: microseconds per bond for each 5,000-bond chunk (price, risk, yield, curve and
  Z-spread), p50 / p95 / p99 over all chunks of all repeats;
- per request: one bond priced alone, end to end (term sheet to price and full risk), by the
  batch engine and by the exact Decimal engine, p50 / p95 / p99 over many requests.

Results go to reports/benchmarks.json and reports/benchmarks.md.
"""

import json
import os
import platform
import statistics
import sys
import time
from datetime import date
from math import comb
from pathlib import Path

import numpy as np

from bondengine.batch import vectorised as V
from bondengine.batch.build import build_tensor, random_book
from bondengine.batch.portfolio import CHUNK, analyse_book, chunks
from bondengine.curves.bootstrap import bootstrap
from bondengine.curves.fred import MarketSnapshot, latest_snapshot
from bondengine.curves.interp import Interpolation
from bondengine.pricing.reference import price_from_yield, yield_from_price
from bondengine.risk.sensitivity import sensitivities

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
VALUATION = date(2026, 12, 4)
SETTLE = date(2026, 12, 7)
SIZES = (1_000, 100_000, 1_000_000)
REPEATS = 5
REQUESTS = 2_000  # single-bond requests timed for the batch engine
REFERENCE_BONDS = 200  # bonds timed for the exact engine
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


def run_once(n: int, curve) -> dict:
    book = random_book(n, SETTLE, seed=2026)
    seconds = dict.fromkeys(OPERATIONS, 0.0)
    cells, per_chunk = 0, []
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
        chunk_time = 0.0
        r, dt = _timed(lambda: V.dirty_price(T, y))
        seconds["price"] += dt
        r, dt = _timed(lambda: V.risk(T, y))
        seconds["risk"] += dt
        chunk_time += dt
        _, dt = _timed(lambda: V.solve_yield(T, r.clean))
        seconds["yield"] += dt
        chunk_time += dt
        _, dt = _timed(lambda: V.dirty_on_curve(T, curve))
        seconds["curve"] += dt
        chunk_time += dt
        _, dt = _timed(lambda: V.z_spread(T, curve, r.clean))
        seconds["z-spread"] += dt
        chunk_time += dt
        per_chunk.append(chunk_time / len(T) * 1e6)
    _, seconds["end to end"] = _timed(lambda: analyse_book(book, SETTLE, curve=curve))
    return {"seconds": seconds, "cells_per_bond": cells / n, "chunk_us_per_bond": per_chunk}


def median_interval(values: list[float], level: float = 0.95) -> tuple[float, float]:
    """Distribution-free interval for the median: the widest order statistics (k-th smallest
    and k-th largest) still covering it with probability >= level. With 5 runs the best
    available coverage is 94% (minimum to maximum)."""
    x, n = sorted(values), len(values)
    best = (x[0], x[-1])
    for k in range(1, n // 2):
        coverage = 1 - 2 * sum(comb(n, i) for i in range(k)) / 2 ** n
        if coverage >= level:
            best = (x[k - 1], x[n - k])
    return best


def summarise(n: int, runs: list[dict]) -> dict:
    out = {"repeats": len(runs), "bonds_per_second": {}, "spread": {}, "seconds": {}}
    for op in OPERATIONS:
        rates = [n / r["seconds"][op] for r in runs]
        low, high = median_interval(rates)
        out["bonds_per_second"][op] = statistics.median(rates)
        out["seconds"][op] = statistics.median(r["seconds"][op] for r in runs)
        out["spread"][op] = {"min": min(rates), "max": max(rates),
                             "cv": statistics.stdev(rates) / statistics.mean(rates),
                             "median_interval": [low, high]}
    chunk = np.concatenate([r["chunk_us_per_bond"] for r in runs])
    out["chunk_us_per_bond"] = {f"p{q}": float(np.percentile(chunk, q)) for q in (50, 95, 99)}
    out["cells_per_bond"] = runs[0]["cells_per_bond"]
    return out


def request_latency(curve) -> dict[str, dict[str, float]]:
    """One bond at a time, term sheet to price and full risk: what a single quote costs."""
    book = random_book(REQUESTS, SETTLE, seed=7)
    y = np.random.default_rng(3).uniform(0.0, 0.08, REQUESTS)
    batch = []
    for i in range(REQUESTS):
        start = time.perf_counter()
        T = build_tensor(book.take([i]), SETTLE)
        V.risk(T, y[i:i + 1])
        batch.append((time.perf_counter() - start) * 1e6)
    exact = []
    for i in range(REFERENCE_BONDS):
        ts = book.termsheet(i)
        start = time.perf_counter()
        sensitivities(price_from_yield(ts, SETTLE, repr(float(y[i]))))
        exact.append((time.perf_counter() - start) * 1e6)
    return {name: {f"p{q}": float(np.percentile(v, q)) for q in (50, 95, 99)}
            for name, v in (("batch", batch), ("exact", exact))}


def reference_rates(n: int = REFERENCE_BONDS) -> dict[str, float]:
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
        try:  # Linux
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
        return platform.processor() or platform.machine()


def machine() -> dict[str, str]:
    return {
        "platform": platform.platform(),
        "processor": cpu_name(),
        "cpus": str(os.cpu_count()),
        "python": platform.python_version(),
        "numpy": np.__version__,
    }


def main(sizes=SIZES, repeats: int = REPEATS) -> dict:
    quotes = MarketSnapshot.load(latest_snapshot()).curve(VALUATION)
    curve = bootstrap(quotes, Interpolation.MONOTONE_CUBIC).curve
    results = {}
    for n in sizes:
        run_once(min(n, 100_000), curve)  # warm-up: caches, allocator, CPU clock
        runs = [run_once(n, curve) for _ in range(repeats)]
        results[str(n)] = summarise(n, runs)
        s = results[str(n)]
        print(f"{n:>9,} bonds: " + ", ".join(
            f"{op} {s['bonds_per_second'][op]:,.0f}/s (cv {s['spread'][op]['cv']:.0%})"
            for op in OPERATIONS), flush=True)
    reference = reference_rates()
    latency = request_latency(curve)
    print(f"reference: price {reference['price']:,.0f}/s, yield {reference['yield']:,.0f}/s; "
          f"request latency p50 batch {latency['batch']['p50']:.0f} us, exact "
          f"{latency['exact']['p50']:.0f} us")
    report = {"date": date.today().isoformat(), "machine": machine(), "chunk": CHUNK,
              "repeats": repeats, "sizes": results, "reference_bonds_per_second": reference,
              "request_latency_us": latency}
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "benchmarks.json").write_text(json.dumps(report, indent=1) + "\n",
                                             encoding="utf-8", newline="\n")
    (REPORTS / "benchmarks.md").write_text(markdown(report), encoding="utf-8", newline="\n")
    return report


def markdown(report: dict) -> str:
    sizes = list(report["sizes"])
    m = report["machine"]
    ref = report["reference_bonds_per_second"]
    lat = report["request_latency_us"]
    largest = sizes[-1]
    big = report["sizes"][largest]
    lines = [
        "# Batch engine benchmarks",
        "",
        f"Run on {report['date']} with `python -m benchmarks.run`: {m['processor']}, "
        f"{m['cpus']} logical CPUs, {m['platform']}, Python {m['python']}, NumPy {m['numpy']}. "
        "Single process; NumPy's element-wise functions run on one core.",
        "",
        "Random books of fixed-rate bonds (mostly semiannual, up to 30 years; "
        "`batch.build.random_book`, seed 2026), processed in chunks of "
        f"{report['chunk']:,} bonds sorted by number of cash flows. After one discarded warm-up "
        f"run, each size is timed {report['repeats']} times.",
        "",
        "## Throughput",
        "",
        "Median bonds per second (higher is better), with the coefficient of variation across "
        "the repeats.",
        "",
        "| Operation | " + " | ".join(f"{int(s):,} bonds" for s in sizes) + " |",
        "|---|" + "---:|" * len(sizes),
    ]
    for op in OPERATIONS:
        cells = [f"{report['sizes'][s]['bonds_per_second'][op]:,.0f} "
                 f"(cv {report['sizes'][s]['spread'][op]['cv']:.1%})" for s in sizes]
        lines.append(f"| {LABELS[op]} | " + " | ".join(cells) + " |")
    lines += [
        "",
        f"At {int(largest):,} bonds, the range over the repeats and the interval for the median "
        "(distribution-free; with five runs it is the minimum to the maximum, 94% coverage):",
        "",
        "| Operation | Median | Minimum | Maximum | Median seconds |",
        "|---|---:|---:|---:|---:|",
    ]
    for op in OPERATIONS:
        sp = big["spread"][op]
        lines.append(f"| {LABELS[op]} | {big['bonds_per_second'][op]:,.0f} | {sp['min']:,.0f} | "
                     f"{sp['max']:,.0f} | {big['seconds'][op]:.2f} |")
    lines += [
        "",
        "Padded tensor cells per bond (flows plus padding): " + ", ".join(
            f"{report['sizes'][s]['cells_per_bond']:.1f} ({int(s):,})" for s in sizes) + ".",
        "",
        "## Latency",
        "",
        "| Measure | p50 | p95 | p99 |",
        "|---|---:|---:|---:|",
    ]
    for s in sizes:
        c = report["sizes"][s]["chunk_us_per_bond"]
        lines.append(f"| Per bond, per chunk of up to 5,000, {int(s):,}-bond book (µs) | "
                     f"{c['p50']:.2f} | {c['p95']:.2f} | {c['p99']:.2f} |")
    lines += [
        f"| One bond priced alone with full risk, batch engine (µs) | {lat['batch']['p50']:,.0f} "
        f"| {lat['batch']['p95']:,.0f} | {lat['batch']['p99']:,.0f} |",
        f"| One bond priced alone with full risk, exact Decimal engine (µs) | "
        f"{lat['exact']['p50']:,.0f} | {lat['exact']['p95']:,.0f} | {lat['exact']['p99']:,.0f} |",
        "",
        "The chunk figures cover price, risk, yield, curve price and Z-spread (not tensor "
        "building). Chunks are sorted by number of cash flows, so the slow tail is the chunks "
        "of 30-year bonds (60 flows each) and the median is the short bonds. A lone bond costs "
        "far more per bond than one in a chunk: the work is vectorised, so batching requests "
        "is what gives the throughput above.",
        "",
        "## Against the exact engine",
        "",
        f"The `Decimal` reference engine (34 digits) prices {ref['price']:,.0f} bonds a second "
        f"from a yield and solves {ref['yield']:,.0f} yields a second on the same kind of "
        f"bonds. At {int(largest):,} bonds the batch engine is "
        f"{big['bonds_per_second']['price'] / ref['price']:,.0f}x faster pricing and "
        f"{big['bonds_per_second']['yield'] / ref['yield']:,.0f}x faster solving yields, and "
        "agrees with it to about 1e-13 in price and 1e-15 in yield (`tests/test_batch.py`).",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    main(tuple(int(a) for a in sys.argv[1:]) or SIZES)
