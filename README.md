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
| 3 | Market data (FRED) & curves | Planned |
| 4 | High-throughput batch engine | Planned |
| 5 | Demand elasticity | Planned |
| 6 | CLI, results, polish | Planned |

## Requirements coverage

Where each part of the brief is built, and where to check it in the app. Paths are filled in as each
phase lands; "Status" is updated with it.

| Requirement | Phase | Code | Where to review it in the app | Status |
|---|---|---|---|---|
| Deterministic | All | Explicit valuation date ([app/ui.py](app/ui.py)), exact `Fraction` year fractions and a fixed 34-digit `Decimal` context ([bondengine/numeric.py](bondengine/numeric.py)); hashed data snapshots from Phase 3 | Sidebar valuation date; byte-identical-output test | In progress |
| High-throughput | 4 | `bondengine/batch/vectorised.py` | Portfolio & Performance: batch pricing, benchmarks up to 1M bonds | Planned |
| Bond pricing | 2, 4 | [pricing/reference.py](bondengine/pricing/reference.py) (exact `Decimal`, reproduces all 500 TreasuryDirect auction prices in the snapshot); batch engine and `pricing/spreads.py` to come | Pricer: price ↔ yield, clean/dirty/accrued, four yield conventions | In progress |
| Market data | 3 | `bondengine/curves/fred.py`, `bootstrap.py`, `interp.py`, `nss.py` | Market Data & Curves: FRED snapshot, zero/forward curves, spreads | Planned |
| Complex term-sheet conventions | 1 | [instruments/termsheet.py](bondengine/instruments/termsheet.py), [conventions/calendars.py](bondengine/conventions/calendars.py), [conventions/adjust.py](bondengine/conventions/adjust.py) | Term Sheet & Cash Flows: build one with the form, or upload and edit YAML | Done |
| Day-count fractions | 1 | [conventions/daycount.py](bondengine/conventions/daycount.py) (8 methods, exact fractions, checked against QuantLib) | Term Sheet & Cash Flows: Day-count comparison tab; Home: coverage table | Done |
| Cash-flow schedules | 1 | [schedule.py](bondengine/schedule.py), [cashflows.py](bondengine/cashflows.py) (checked against QuantLib `Schedule` and `FixedRateBond`) | Term Sheet & Cash Flows: cash-flow table and chart, Schedule & adjustments tab | Done |
| Price elasticity (price sensitivity) | 2, 3 | [risk/sensitivity.py](bondengine/risk/sensitivity.py): price elasticity w.r.t. (1+y/f) (= −Macaulay duration in periods), modified duration, convexity, DV01, analytic and finite-difference; key-rate durations in Phase 3 | Pricer: risk measures, analytic vs finite difference, price-yield curve | In progress |
| Price elasticity of demand (market demand) | 5 | `bondengine/demand/data.py`, `demand/model.py`: Treasury auction demand vs. price | Demand Elasticity: elasticity by maturity with confidence intervals | Planned |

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

## Run

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\python -m pytest --hypothesis-profile=thorough   # 5,000 random cases per property
.venv\Scripts\python -m streamlit run app/Home.py
```
