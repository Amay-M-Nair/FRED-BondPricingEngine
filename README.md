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
| 1 | Conventions & cash flows | Planned |
| 2 | Exact pricing & sensitivities | Planned |
| 3 | Market data (FRED) & curves | Planned |
| 4 | High-throughput batch engine | Planned |
| 5 | Demand elasticity | Planned |
| 6 | CLI, results, polish | Planned |

## Requirements coverage

Where each part of the brief is built, and where to check it in the app. Paths are filled in as each
phase lands; "Status" is updated with it.

| Requirement | Phase | Code | Where to review it in the app | Status |
|---|---|---|---|---|
| Deterministic | All | Explicit valuation date ([app/ui.py](app/ui.py)), fixed `Decimal` context, hashed data snapshots | Sidebar valuation date; byte-identical-output test | In progress |
| High-throughput | 4 | `bondengine/batch/vectorised.py` | Portfolio & Performance: batch pricing, benchmarks up to 1M bonds | Planned |
| Bond pricing | 2, 4 | `bondengine/pricing/reference.py`, `pricing/spreads.py` | Pricer: price ↔ yield, clean/dirty/accrued | Planned |
| Market data | 3 | `bondengine/curves/fred.py`, `bootstrap.py`, `interp.py`, `nss.py` | Market Data & Curves: FRED snapshot, zero/forward curves, spreads | Planned |
| Complex term-sheet conventions | 1 | `bondengine/instruments/termsheet.py`, `conventions/calendars.py`, `conventions/adjust.py` | Term Sheet & Cash Flows: build or upload a term sheet | Planned |
| Day-count fractions | 1 | `bondengine/conventions/daycount.py` (8 methods, checked against QuantLib) | Term Sheet & Cash Flows: accrual fractions; Home: coverage table | Planned |
| Cash-flow schedules | 1 | `bondengine/schedule.py`, `cashflows.py` | Term Sheet & Cash Flows: schedule, cash-flow table and timeline | Planned |
| Price elasticity (price sensitivity) | 2 | `bondengine/risk/sensitivity.py`: Macaulay duration (elasticity of price w.r.t. 1+y), convexity, DV01, key-rate durations | Pricer: risk measures, price-yield curve | Planned |
| Price elasticity of demand (market demand) | 5 | `bondengine/demand/data.py`, `demand/model.py`: Treasury auction demand vs. price | Demand Elasticity: elasticity by maturity with confidence intervals | Planned |

## Design

- **Deterministic**: the valuation date is always an explicit input; fixed `Decimal` context; market
  data comes from dated, hashed snapshots.
- **Two engines, one truth**: an exact `Decimal` reference engine, and a vectorised NumPy engine for
  throughput that is tested against it.
- **External oracle**: QuantLib (test-only) cross-checks conventions, prices and yields.

## Setup

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev,app]"
copy .env.example .env   # then add your FRED API key
```

## Run

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\python -m streamlit run app/Home.py
```
