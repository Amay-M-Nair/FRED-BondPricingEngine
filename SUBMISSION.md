**Submission Header:** Problem 1 – High-Precision Bond Pricing Engine
**Candidate Name:** Amay M Nair
**Institution & Roll Identifier:** Vellore Institute of Technology, AP | 23BCE8060
**GitHub Repository Link:** https://github.com/Amay-M-Nair/FRED-BondPricingEngine
**Target Commit Hash:** `35feeca25a02d2d55870da798b4924debb4c3aa7`

## 1. Problem Definition

Price bonds deterministically (same inputs, same bytes), exactly (no float drift) and fast (millions of bonds), from real term-sheet conventions and market data, and measure how auction demand responds to price.

## 2. Solution Approach with Use Case

1. Describe a bond in a YAML term sheet, or pick one of the 350 real Treasuries outstanding on a date.
2. The engine builds the schedule (stubs, end-of-month, business days) and cash flows.
3. Price ↔ yield in four conventions, with duration, convexity, DV01 and elasticity.
4. FRED par yields are bootstrapped into a curve, giving Z-, G- and I-spreads and key-rate durations.
5. Batch-price a CSV book of any size; estimate demand elasticity from 1,144 Treasury auctions.

**Trade-off:** two engines. A 34-digit `Decimal` engine is the reference; a NumPy engine is 21,000× faster and must agree to 1e-13.

## 3. User Interface

A CLI (`bondengine price|curve|spread|portfolio|demand|demo`, JSON output) and a six-page Streamlit app sharing one valuation date and data snapshot. Bad input gives a message, never a crash.

## 4. System Architecture & Technical Approach

- **Conventions:** eight day counts, holiday calendars, four business-day rules, ex-coupon periods. Year fractions are exact `Fraction`s.
- **Pricing:** discount factors are products of (1 + c + b·y)^−e terms covering Street, Treasury (31 CFR 356), True and Compounded yields. Yields are solved by safeguarded Newton.
- **Curves:** node-by-node bootstrap (linear zero, log-linear discount) or a global Newton solve (monotone cubic). NSS is fitted within plausibility bounds.
- **Batch:** padded cash-flow tensors in 5,000-bond chunks sorted by flow count, and vectorised Newton. Fixed-order sums make results independent of chunking.
- **Demand:** bid-schedule elasticity −ln2 / ln(P_median/P_high), and an OLS of its drivers with HC1 errors.
- **Data:** dated snapshots, SHA-256 checked on load; nothing reads the clock or network.
- **Quality:** CI runs the container demo, Ruff lint and tests.

## 5. Invariants, Concurrency & Edge Conditions

| Invariant | Test |
|---|---|
| All 1,144 published auction prices reproduced to 6 decimals | `test_demand.py` |
| Batch = exact engine (≤1e-10/100), any chunking or order | `test_batch.py` |
| Bootstrap reprices every quote (≤1e-15) | `test_curves.py` |
| Byte-identical output across processes | `test_cli.py` |
| No data from after the valuation date | `test_universe.py` |

Edge cases tested:
- Month-ends, short and long stubs, ex-coupon (negative accrued), settlement on a coupon date.
- Yields below −f, prices no yield reaches, matured or unissued bonds.
- Malformed YAML; Excel CSVs (byte-order mark, semicolons, decimal commas), out-of-range values, duplicate IDs.

QuantLib is an independent oracle in Hypothesis property tests (317 tests). Concurrent app sessions share only immutable cached results.

## 6. Empirical Benchmarks

i7-12650H laptop, Python 3.11.9, NumPy 2.4.6, one process, random books (seed 2026). After a warm-up, 5 timed runs: median and min–max (a 94% distribution-free interval).

| 1,000,000 bonds | Bonds/s | Range |
|---|---:|---:|
| Price from yield | 1,183,728 | 1.14–1.25M |
| Price + full risk | 664,555 | 635–741k |
| Yield from price | 120,578 | 110–124k |
| End to end (build, curve, yield, risk, Z) | 49,573 | 47–53k |

Per bond inside a chunk: 14 µs p50, 171 µs p99. A lone bond: 1.4 ms p50 (batch) vs 18 ms (exact engine, 56 bonds/s). Batching is 21,000× faster at 1e-13 agreement (`reports/benchmarks.md`).

## 7. Trade-Offs & Scalability Limits

- **Memory for speed:** padded tensors (about 48 cells per bond; sorting keeps padding low).
- **Exactness vs speed:** `Decimal` only where 34 digits matter (reference, audits).
- **At 10×** (10M bonds):
  - The bottleneck is single-core NumPy: tensor building and the yield and Z-spread solves.
  - Chunks are independent, so the remedy is a process pool over chunks (linear in cores), then Numba kernels.
  - Results stream to Parquet instead of memory.
  - The Decimal reference is used for sampling only.

## 8. AI Assistance Audit Log

**Tools:** Claude Code (Anthropic, Claude Opus 5.5) wrote most code, tests and documentation under my direction and review.

**Flawed output 1: look-ahead and silently truncated data.**
- *Flaw:* the AI-built Treasury picker took each security's latest auction regardless of the valuation date. It relied on TreasuryDirect's API, which silently caps results at 250 records.
- *Symptoms:* on 2018 dates the default bond was a 2026 issue, so pricing failed. The "all outstanding Treasuries" book held 24 bonds instead of about 310.
- *Fix:* merged fiscaldata auction history from 1979. A bond is listed only once issued, and only with auctions held by the valuation date (`instruments/universe.py`, `test_nothing_from_after_the_valuation_date`).

**Flawed output 2: implausible NSS fit.**
- *Flaw:* the AI's unconstrained fit gave a −1.3% long-run rate offset by a 20% hump term, while still fitting within 3 bp.
- *Fix:* bounds that keep β0 ≥ 0 and the humps' decay times apart. Fit error rose 0.2 bp; the parameters are tested on real dates.

**Flawed output 3: wrong performance claim.** The AI quoted 20 s for a 1M-bond book; the app took 63 s, rebuilding the full table and CSV on every click. Now lazy: 20 s, then 0.1 s per click.
