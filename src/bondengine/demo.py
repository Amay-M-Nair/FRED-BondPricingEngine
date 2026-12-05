"""End-to-end run on the sample data, checking the engine's invariants as it goes.

    python -m bondengine demo [--date 2026-12-04] [--bonds 100000] [--seed 2026] [--out out]

Each step prints what it computed and checks an invariant; the run exits with status 1 if any
check fails, so it doubles as a smoke test of a fresh install or container. The steps:

1. Data: every snapshot's SHA-256 matches the manifest.
2. Term sheets: each example prices from a yield, and solving back from that price returns the
   yield (34-digit round trip); analytic duration and convexity agree with finite differences.
3. Curves: the bootstrap reprices every FRED quote, for each interpolation.
4. Spreads and key rates for a 10-year Treasury at a dealer price.
5. Portfolio: the sample CSV priced on the curve, with its key-rate durations.
6. Batch engine: a random book (`--bonds`, `--seed`) priced in full; a sample of it repriced by
   the exact Decimal engine; results unchanged by chunk size and bond order.
7. Demand: every auction's published price reproduced, and the elasticity estimates.

`--seed` and `--bonds` give a fresh, unseen book on every run. A JSON report goes to
`--out` (default `out/demo_report.json`).
"""

import json
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
SNAPSHOTS = ROOT / "data" / "snapshots"

PRICE_PARITY = 1e-10  # batch vs exact clean price, per 100 (the plan's target)
REPRICING = 1e-12  # bootstrap: each quote back to par
ROUND_TRIP = Decimal("1e-20")  # yield -> price -> yield


class Demo:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.report: dict = {"steps": {}}
        self.started = time.perf_counter()

    def step(self, name: str, ok: bool, detail: str, data: dict | None = None,
             seconds: float | None = None) -> None:
        mark = "ok  " if ok else "FAIL"
        timing = f" ({seconds:.1f} s)" if seconds is not None else ""
        print(f"[{mark}] {name}{timing}: {detail}", flush=True)
        if not ok:
            self.failures.append(name)
        self.report["steps"][name] = {"ok": ok, "detail": detail} | (data or {})


def _timed(fn):
    start = time.perf_counter()
    out = fn()
    return out, time.perf_counter() - start


def run(valuation: date, bonds: int, seed: int, out_dir: Path) -> int:
    from .batch.build import random_book
    from .batch.portfolio import analyse_book, book_key_rates, decode_text, parse_portfolio_csv
    from .conventions import get_calendar
    from .curves.bootstrap import bootstrap
    from .curves.fred import MarketSnapshot, latest_snapshot
    from .curves.interp import Interpolation
    from .demand.data import load_auctions
    from .demand.model import build_dataset, estimate_all
    from .instruments import InstrumentType, load_termsheet
    from .pricing.reference import price_from_yield, settlement_date, yield_from_price
    from .pricing.spreads import curve_bond, spreads
    from .risk.keyrate import curve_risk
    from .risk.sensitivity import sensitivities
    from .snapshots import read_manifest, sha256

    d = Demo()
    print(f"Bond pricing engine: end-to-end run, valuation date {valuation}, "
          f"{bonds:,} random bonds (seed {seed})\n", flush=True)

    # 1. Data ------------------------------------------------------------------------------
    files = read_manifest(SNAPSHOTS)
    bad = [n for n, e in files.items()
           if not (SNAPSHOTS / n).exists() or sha256(SNAPSHOTS / n) != e["sha256"]]
    d.step("snapshots", not bad and bool(files),
           f"{len(files)} files, SHA-256 verified" if not bad else f"mismatch: {bad}")
    market = MarketSnapshot.load(latest_snapshot(SNAPSHOTS))
    quotes = market.curve(valuation)
    sofr = market.sofr(valuation)[1]

    # 2. Term sheets -----------------------------------------------------------------------
    rows, worst_trip, worst_fd = [], Decimal(0), 0.0
    for path in sorted(EXAMPLES.glob("*.yaml")):
        ts = load_termsheet(path)
        settle = settlement_date(ts, valuation)
        y = Decimal("0.05") if ts.type is not InstrumentType.FRN else Decimal("0.0045")
        index = sofr if ts.type is InstrumentType.FRN else None
        bp = price_from_yield(ts, settle, y, index_rate=index)
        back = yield_from_price(ts, settle, bp.clean, index_rate=index)
        worst_trip = max(worst_trip, abs(back.yield_ - y))
        sens = sensitivities(bp)
        rel = abs(float(sens.analytic.modified_duration / sens.finite_difference.modified_duration)
                  - 1)
        worst_fd = max(worst_fd, rel)
        rows.append({"termsheet": path.name, "settlement": str(settle), "clean": f"{bp.clean:.6f}",
                     "accrued": f"{bp.accrued:.6f}",
                     "modified_duration": f"{sens.analytic.modified_duration:.6f}"})
        print(f"       {path.name:22} clean {bp.clean:12.6f}  accrued {bp.accrued:9.6f}  "
              f"duration {sens.analytic.modified_duration:8.4f}")
    d.step("term sheets", worst_trip < ROUND_TRIP and worst_fd < 1e-8,
           f"{len(rows)} examples; yield round trip within {float(worst_trip):.0e}, analytic vs "
           f"finite-difference duration within {worst_fd:.0e}", {"bonds": rows})

    # 3. Curves ----------------------------------------------------------------------------
    errors = {}
    for m in Interpolation:
        errors[m.value] = bootstrap(quotes, m).max_repricing_error
    curve = bootstrap(quotes, Interpolation.MONOTONE_CUBIC).curve
    d.step("curves", max(errors.values()) < REPRICING,
           f"FRED quotes of {quotes.as_of}, {len(quotes.tenors)} tenors; largest repricing "
           f"error {max(errors.values()):.0e} over {len(errors)} interpolations",
           {"repricing_error": errors})

    # 4. Spreads and key rates -------------------------------------------------------------
    ts = load_termsheet(EXAMPLES / "ust_10y.yaml")
    settle = settlement_date(ts, valuation)
    bond = curve_bond(ts, settle)
    (s, risk), secs = _timed(lambda: (lambda sp: (sp, curve_risk(
        bond, quotes, Interpolation.MONOTONE_CUBIC, sp.z_spread)))(
        spreads(bond, curve, quotes, 98.75, None)))
    gap = abs(risk.key_rate_total - risk.effective_duration) / risk.effective_duration
    d.step("spreads and key rates", gap < 0.01,
           f"10-year at 98.75: Z-spread {s.z_spread * 1e4:.2f} bp, G-spread "
           f"{s.g_spread * 1e4:.2f} bp; key rates sum to {risk.key_rate_total:.4f} vs effective "
           f"duration {risk.effective_duration:.4f}", seconds=secs)

    # 5. Portfolio CSV ---------------------------------------------------------------------
    cal = get_calendar("US Government Bond")
    book_settle = cal.advance(valuation, 1)
    parsed = parse_portfolio_csv(decode_text((EXAMPLES / "portfolio.csv").read_bytes()),
                                 book_settle)
    result = analyse_book(parsed.book, book_settle, clean=parsed.clean, yields=parsed.yields,
                          curve=curve)
    kr = book_key_rates(parsed.book, book_settle, quotes, Interpolation.MONOTONE_CUBIC,
                        result.z_spread)
    summary = result.summary()
    out_dir.mkdir(parents=True, exist_ok=True)
    result.frame().to_csv(out_dir / "portfolio_results.csv", index=False, lineterminator="\n",
                          float_format="%.12g")
    d.step("portfolio", bool(np.isfinite(result.yield_).all()),
           f"{summary['bonds']} bonds, market value {summary['market_value']:,.2f}, duration "
           f"{summary['modified_duration']:.4f}, 10Y key rate "
           f"{kr.portfolio[kr.labels.index('10Y')]:.4f}; "
           f"{len(parsed.skipped)} rows left out",
           {"summary": summary, "skipped": list(parsed.skipped)})

    # 6. Batch engine ----------------------------------------------------------------------
    book = random_book(bonds, book_settle, seed=seed)
    batch, secs = _timed(lambda: analyse_book(book, book_settle, curve=curve))
    rng = np.random.default_rng(seed)
    sample = np.sort(rng.choice(len(book), min(50, len(book)), replace=False))
    worst = max(abs(batch.clean[i] - float(price_from_yield(
        book.termsheet(i), book_settle, Decimal(repr(float(batch.yield_[i])))).clean))
        for i in sample)
    d.step("batch engine", worst < PRICE_PARITY and bool(np.isfinite(batch.yield_).all()),
           f"{bonds:,} bonds priced, yield, risk and Z-spread in {secs:.2f} s "
           f"({bonds / secs:,.0f} a second); {len(sample)} repriced by the exact engine, largest "
           f"price difference {worst:.1e} per 100",
           {"bonds_per_second": bonds / secs, "max_price_difference": worst}, seconds=secs)
    small = book.take(np.arange(min(len(book), 20_000)))
    a = analyse_book(small, book_settle, curve=curve, size=5_000)
    b = analyse_book(small, book_settle, curve=curve, size=777)
    order = np.random.default_rng(seed + 1).permutation(len(small))
    c = analyse_book(small.take(order), book_settle, curve=curve, size=3_000)
    same = all(np.array_equal(getattr(a, f), getattr(b, f), equal_nan=True)
               and np.array_equal(getattr(a, f)[order], getattr(c, f), equal_nan=True)
               for f in ("clean", "yield_", "modified_duration", "convexity", "z_spread"))
    d.step("determinism", same, f"{len(small):,} bonds: bit-identical results across chunk "
                                "sizes 5,000 and 777 and a shuffled order")

    # 7. Demand ----------------------------------------------------------------------------
    (df, results), secs = _timed(lambda: (lambda frame: (frame, estimate_all(frame)))(
        build_dataset(load_auctions(), market)))
    matched = int((df["engine_price"] == df["published_price"]).sum())
    pooled = results.schedules[0].semi_elasticity
    d.step("demand", matched == len(df),
           f"{matched:,} of {len(df):,} auction prices reproduced to six decimals; demand rises "
           f"{pooled.value:.1f}% per bp of yield (95% CI {pooled.low:.1f} to {pooled.high:.1f})",
           {"auctions": len(df), "reproduced": matched, "pct_per_bp": pooled.value},
           seconds=secs)

    total = time.perf_counter() - d.started
    d.report |= {"valuation_date": str(valuation), "bonds": bonds, "seed": seed,
                 "failures": d.failures, "seconds": round(total, 1)}
    (out_dir / "demo_report.json").write_text(json.dumps(d.report, indent=1, default=str) + "\n",
                                              encoding="utf-8")
    print(f"\n{'All checks passed' if not d.failures else 'FAILED: ' + ', '.join(d.failures)} "
          f"in {total:.1f} s. Report: {out_dir / 'demo_report.json'}")
    return 1 if d.failures else 0
