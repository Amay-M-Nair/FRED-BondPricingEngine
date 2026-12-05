# FRED Bond Pricing Engine

A deterministic, high-precision, high-throughput bond pricing engine in Python, with a Streamlit UI.

It handles market data from FRED, real term-sheet conventions, day-count fractions, cash-flow
schedules, price sensitivities (duration, convexity, DV01, price elasticity) and an empirical model of
demand elasticity from US Treasury auctions.

## Status

Built in phases; see [docs/project_plan.md](docs/project_plan.md).

| Phase | Scope | Status |
|---|---|---|
| 0 | Setup, test harness, Streamlit shell | Done |
| 1 | Conventions & cash flows | Done |
| 2 | Exact pricing & sensitivities | Done |
| 3 | Market data (FRED) & curves | Done |
| 4 | High-throughput batch engine | Done |
| 5 | Demand elasticity | Done |
| 6 | CLI, results, polish | Planned |

## Requirements coverage

Where each part of the brief is built, and where to check it in the app. Paths are filled in as each
phase lands; "Status" is updated with it.

| Requirement | Phase | Code | Where to review it in the app | Status |
|---|---|---|---|---|
| Deterministic | All | Explicit valuation date ([app/ui.py](app/ui.py)), exact `Fraction` year fractions and a fixed 34-digit `Decimal` context ([bondengine/numeric.py](bondengine/numeric.py)); market data only from dated snapshots whose SHA-256 is checked on every load ([bondengine/snapshots.py](bondengine/snapshots.py), [data/snapshots/manifest.json](data/snapshots/manifest.json)); fixed, start-free curve algorithms | Sidebar valuation date and snapshot (with its hash); byte-identical-output tests for prices, curves and risk; batch results bit-identical whatever the chunking or order of the book | In progress |
| High-throughput | 4 | [batch/vectorised.py](bondengine/batch/vectorised.py) (kernels), [batch/build.py](bondengine/batch/build.py) (NumPy cash-flow generation), [batch/portfolio.py](bondengine/batch/portfolio.py) (chunked books, key rates); [benchmarks/run.py](benchmarks/run.py) → [reports/benchmarks.md](reports/benchmarks.md) | Portfolio & Performance: price a book (Treasuries, up to 1M random bonds, or a CSV), portfolio key rates, live check against the exact engine, benchmark charts | Done |
| Bond pricing | 2, 4 | [pricing/reference.py](bondengine/pricing/reference.py) (exact `Decimal`, reproduces all 500 TreasuryDirect auction prices in the snapshot); [pricing/spreads.py](bondengine/pricing/spreads.py) (curve pricing, Z-, G- and I-spreads; Z-spread checked against QuantLib); [batch/](bondengine/batch/) (agrees with the exact engine to about 1e-13 in price) | Pricer: price ↔ yield, clean/dirty/accrued, four yield conventions; Market Data & Curves: bond spreads; Portfolio & Performance: whole books | Done |
| Market data | 3 | [curves/fred.py](bondengine/curves/fred.py) (FRED Treasury CMT and SOFR, cached, hashed snapshot), [bootstrap.py](bondengine/curves/bootstrap.py), [interp.py](bondengine/curves/interp.py), [nss.py](bondengine/curves/nss.py) | Market Data & Curves: quotes, par/zero/forward curves, interpolation vs NSS, history; Pricer: FRN index from SOFR | Done |
| Complex term-sheet conventions | 1 | [instruments/termsheet.py](bondengine/instruments/termsheet.py), [conventions/calendars.py](bondengine/conventions/calendars.py), [conventions/adjust.py](bondengine/conventions/adjust.py) | Term Sheet & Cash Flows: build one with the form, or upload and edit YAML | Done |
| Day-count fractions | 1 | [conventions/daycount.py](bondengine/conventions/daycount.py) (8 methods, exact fractions, checked against QuantLib) | Term Sheet & Cash Flows: Day-count comparison tab; Home: coverage table | Done |
| Cash-flow schedules | 1 | [schedule.py](bondengine/schedule.py), [cashflows.py](bondengine/cashflows.py) (checked against QuantLib `Schedule` and `FixedRateBond`) | Term Sheet & Cash Flows: cash-flow table and chart, Schedule & adjustments tab | Done |
| Price elasticity (price sensitivity) | 2, 3 | [risk/sensitivity.py](bondengine/risk/sensitivity.py): price elasticity w.r.t. (1+y/f) (= −Macaulay duration in periods), modified duration, convexity, DV01, analytic and finite-difference; [risk/keyrate.py](bondengine/risk/keyrate.py): key-rate durations, effective duration and convexity, twist duration | Pricer: risk measures, analytic vs finite difference, price-yield curve; Market Data & Curves: key-rate durations | Done |
| Price elasticity of demand (market demand) | 5 | [demand/data.py](bondengine/demand/data.py) (1,144 auctions from fiscaldata.treasury.gov, hashed snapshot), [demand/model.py](bondengine/demand/model.py) (bid-schedule elasticities, drivers, market-based estimates, robust OLS) | Demand Elasticity: elasticity by tenor with 95% confidence intervals, what moves it, auction explorer, market-based estimates and caveats | Done |

## Design

- **Deterministic**: the valuation date is always an explicit input; fixed `Decimal` context; market
  data comes from dated, hashed snapshots.
- **Two engines, one truth**: an exact `Decimal` reference engine, and a vectorised NumPy engine for
  throughput that is tested against it.
- **External oracle**: QuantLib (test-only) cross-checks conventions, prices and yields.

## What's built so far

**Phase 1: conventions and cash flows**

- **Calendars**: US Government Bond (SIFMA), NYSE and weekends-only. They match QuantLib on every
  day from 1980 to 2100.
- **Business-day rules**: Following, Modified Following, Preceding and Unadjusted.
- **Day counts**: 30/360 Bond Basis, 30E/360, 30E/360 ISDA, ACT/360, ACT/365F, ACT/365L,
  ACT/ACT ICMA (with stub periods split into notional coupon periods) and ACT/ACT ISDA. Every
  fraction is exact.
- **Schedules**: generated backward or forward, with short or long stubs at either end, explicit
  first and penultimate coupon dates, and the end-of-month rule.
- **Term sheets**: YAML with validation that reports every problem at once. Supported types are
  fixed, zero-coupon, amortizing and SOFR floating-rate notes.
- **Cash-flow tables**: exact amounts, payment and ex-coupon dates, and exact CSV export.

**Phase 2: exact pricing and sensitivities**

- **Pricer** ([pricing/reference.py](bondengine/pricing/reference.py)): accrued interest
  (negative during an ex-coupon period), clean and dirty price from yield, and yield from price.
  Yield is solved by Newton's method kept inside a bracket, with bisection as fallback. All
  arithmetic is 34-digit `Decimal`.
- **Yield conventions**:
  - *Street*: compounded, with simple interest in the final period.
  - *Treasury*: simple interest for the partial period, the US Treasury auction formula.
  - *True*: actual payment dates.
  - *Compounded*: ICMA.
- **Instruments**: fixed-rate, zero-coupon (semiannual compounding), amortizing (priced per 100
  outstanding), and floating-rate notes by discount margin over an assumed flat SOFR.
- **Sensitivities** ([risk/sensitivity.py](bondengine/risk/sensitivity.py)): modified and
  Macaulay duration, convexity, DV01 and price elasticity. Each is computed analytically and by
  finite differences.
- **Real Treasuries** ([instruments/treasury.py](bondengine/instruments/treasury.py)): 500
  note and bond auctions from TreasuryDirect, 2012 to 2026, more than 200 of them reopenings. The
  snapshot is [data/snapshots/](data/snapshots/). At each published high yield the pricer
  reproduces the published price to all six decimals, accrued interest to Treasury's rounding,
  and the yield back from the price.

**Phase 3: market data and curves**

- **FRED snapshot** ([curves/fred.py](bondengine/curves/fred.py)): the 11 Treasury
  constant-maturity par yields (1 month to 30 years) and SOFR, daily from 2012 to 2026, in one
  dated CSV. Its SHA-256, and the TreasuryDirect snapshot's, are in
  [data/snapshots/manifest.json](data/snapshots/manifest.json), and every loader refuses a file
  that does not match. Raw API responses are cached locally; the API key is read from `.env`
  and never written anywhere. A valuation date uses the latest quotes on or before it.
- **Bootstrap** ([curves/bootstrap.py](bondengine/curves/bootstrap.py)): each quote is a
  notional par Treasury (semiannual coupons; simple interest up to six months). The zero curve
  reprices every quote to within 1e-15 of par, tested on 120 dates from 2012 to 2026.
- **Interpolation** ([curves/interp.py](bondengine/curves/interp.py)): linear zero,
  log-linear discount (flat forwards) and monotone cubic (PCHIP). The first two match
  QuantLib's `ZeroCurve` and `DiscountCurve` to 1e-14, and the cubic matches SciPy's PCHIP.
  The interpolation is part of the bootstrap: node by node for the local methods, a global
  Newton solve for the cubic.
- **Nelson–Siegel–Svensson** ([curves/nss.py](bondengine/curves/nss.py)): fitted to the par
  quotes from a fixed grid of starts, so it is deterministic. It recovers a known curve to
  1e-4 bp and fits real curves to a few basis points RMSE.
- **Spreads** ([pricing/spreads.py](bondengine/pricing/spreads.py)): curve price, Z-spread
  (matches QuantLib's `zSpread` on random bonds), G-spread over the interpolated Treasury par
  yield, and I-spread over swap rates you enter (FRED publishes none).
- **Curve risk** ([risk/keyrate.py](bondengine/risk/keyrate.py)): key-rate durations (each
  quote bumped 1 bp, curve rebootstrapped, Z-spread held), effective duration and convexity,
  and a 2s10s twist duration. For the local interpolations the key-rate durations add up to
  the effective duration.

The curve layer uses float64, not `Decimal`: its inputs are quoted to 0.01%, twelve orders of
magnitude coarser than float64 precision. Its algorithms take no random starts, so results are
still identical run to run.

**Phase 4: high-throughput batch engine**

- **Tensors** ([batch/tensor.py](bondengine/batch/tensor.py)): a book is a padded
  (bonds x flows) array of cash flows, each discounted by (1 + s y)^-1 (1 + y/f)^-e. That one
  form covers Street, Treasury, True and Compounded yields, and fixed-rate, zero-coupon and
  amortizing bonds. The simple-interest factor s is the same for every flow of a bond, so a
  full price-and-risk pass needs one exponential per cash flow.
- **Two builders**: `from_setups` copies the exact engine's setups, so it covers anything
  that engine prices, including stubs, 30/360 and ex-coupon periods.
  [build.py](bondengine/batch/build.py) generates tensors directly with NumPy date arithmetic
  for fixed-rate bullets on ACT/ACT ICMA, with the end-of-month rule, short first coupons and
  business-day payment rolls. That is how a million bonds are built in seconds. The tests
  check the two builders agree.
- **Kernels** ([batch/vectorised.py](bondengine/batch/vectorised.py)): price, full risk
  (modified and Macaulay duration, convexity, DV01, elasticity), yield from price, price on a
  curve, and Z-spread. Yields and Z-spreads use Newton's method on every bond at once, each
  kept inside its own bracket with bisection as a fallback. Curve discount factors come from a
  table with one entry per day.
- **Books** ([batch/portfolio.py](bondengine/batch/portfolio.py)): bonds are processed in
  chunks sorted by number of flows, which keeps padding low and memory bounded. Each bond is
  priced from its clean price, its yield, or the curve. The module also gives market-value
  summaries, portfolio key-rate durations (22 bumped curves shared by the whole book), a CSV
  reader, and a book of every outstanding Treasury.
- **Agreement with the exact engine** ([tests/test_batch.py](tests/test_batch.py)), on random
  books in all four conventions (the plan's targets were 1e-10 and 1e-8):
  - prices to about 1e-13 per 100
  - yields to 1e-15
  - durations, convexity, DV01 and elasticity to 1e-11 relative
  - curve prices and Z-spreads to 1e-11 and 1e-13
- **Determinism**: every row is summed left to right in a fixed order, so a bond's numbers are
  bit-identical whatever chunk size or ordering the book is priced with.
- **Throughput** ([reports/benchmarks.md](reports/benchmarks.md)), on a laptop i7-12650H with
  one process and 1,000,000 random bonds:

  | Operation | Bonds per second |
  |---|---|
  | Price from yield | 1.1 million |
  | Price + full risk | 660,000 |
  | Price on curve | 1.6 million |
  | Yield from price | 120,000 |
  | Z-spread | 100,000 |
  | End to end (build, curve price, yield, risk, Z-spread) | 52,000 |

  The exact `Decimal` engine managed 55 prices and 11 yields a second in the same run.

**Phase 5: price elasticity of demand at Treasury auctions**

- **Data** ([demand/data.py](bondengine/demand/data.py)): every completed auction of a
  fixed-coupon nominal note or bond since 2012, 1,144 in all (2- to 30-year, new issues and
  reopenings), from fiscaldata.treasury.gov in a hash-checked snapshot. Each record has the
  amounts offered, bid and accepted, the bidder groups, and the high, median and low yields.
  Demand is measured net of the Federal Reserve's own rollovers (SOMA), as in Treasury's
  bid-to-cover ratio, which the data reproduces exactly.
- **Engine check:** the pricer reproduces the published price of all 1,144 auctions to all
  six decimals.
- **Bid-schedule elasticity** ([demand/model.py](bondengine/demand/model.py)), the primary
  estimate:
  - Half of each auction's accepted amount was bid at or below the median yield, and all of
    it at or below the high yield. That gives two points on the auction's own demand
    schedule, so its slope comes from published results with no market proxy.
  - In yield terms, demand grows by about 21% per basis point for 2-year notes, falling to
    about 12% for 30-year bonds (pooled: 15.5%).
  - As a price elasticity (d ln Q / d ln P) that is about −1,090 for 2-year notes and −66
    for 30-year bonds (pooled −262), each with a 95% confidence interval. The gap is mostly
    mechanical: a basis point moves a short note's price much less.
- **What moves it** (robust regression with tenor and year effects):

  | Change | Demand's sensitivity to yield |
  |---|---|
  | +1 bp of daily volatility | −4.4% |
  | 10% larger auction | −2.6% |
  | +1 percentage point of rates | −5.1% |
  | Reopening (vs new issue) | +6.5% |

  These are associations, not causes.
- **Against the market**, the plan's original design: auction prices relative to the FRED
  curve of the previous day.
  - The naive regression has a positive slope: simultaneity, because strong demand raises
    both bids and price.
  - The supply-shift estimate is not distinguishable from zero for most tenors.
  - The reason is shown on the page: the auction-minus-market gap varies about as much as a
    day's yield move (4.4 bp against 4.3 bp), which swamps true auction concessions. A clean
    test would need intraday when-issued yields, which are not free.

Tests compare the engine with QuantLib on random inputs (calendars, adjustment, day counts,
schedules, whole fixed-rate bonds, and prices, durations and convexity), plus hand-worked
ISDA examples and byte-identical-output checks.
Where the engine deliberately differs from QuantLib, the docstring in
[schedule.py](bondengine/schedule.py) and the tests explain why.

## Setup

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev,app]"
copy .env.example .env   # then add your FRED API key
```

To rebuild the market data snapshots (needs `FRED_API_KEY` in `.env`):

```powershell
.venv\Scripts\python -m bondengine.curves.fred 2012-01-01 2026-12-04
.venv\Scripts\python -m bondengine.instruments.treasury data\snapshots\treasurydirect_auctions_2026-12-04.json
.venv\Scripts\python -m bondengine.demand.data 2012-01-01 2026-12-04
```

## Run

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\python -m pytest --hypothesis-profile=thorough   # 5,000 random cases per property
$env:BONDENGINE_AGREEMENT = "10000"; .venv\Scripts\python -m pytest tests/test_batch.py   # batch vs exact on 10,000 bonds
.venv\Scripts\python -m benchmarks.run   # writes reports/benchmarks.md (1k, 100k, 1M bonds)
.venv\Scripts\python -m streamlit run app/Home.py
```
