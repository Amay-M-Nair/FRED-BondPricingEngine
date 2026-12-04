# Bond Pricing Engine — Project Plan

## Context
A portfolio project: a **deterministic, high-precision, high-throughput bond pricing engine** that handles market data, real term-sheet conventions, day-count fractions, cash-flow schedules, and price elasticity. Decisions:

- **Elasticity = both**: price–yield sensitivity (Macaulay duration is exactly the elasticity of price w.r.t. 1+y; plus modified duration, DV01, convexity, key-rate durations) **and** an empirical demand-elasticity model.
- **Stack**: Python. A `Decimal` reference engine for exactness + a vectorised NumPy batch engine for throughput, cross-checked against each other.
- **Market data**: FRED API (key in `.env`, never committed).
- **Repo**: its own GitHub repo, `main` branch, work pushed phase by phase.

Repo `FRED-BondPricingEngine`, package `bondengine`.

## Design principles
- **Deterministic**: valuation date is always an explicit input (never `today()`); fixed `Decimal` context (prec 34, ROUND_HALF_EVEN); market data read from dated snapshots with a SHA-256 manifest; a test asserts identical inputs → bit-identical outputs.
- **Two engines, one truth**: `Decimal` reference path is the oracle; float64 batch path must agree to ≤1e-10 in price and ≤1e-8 in yield.
- **External oracle**: QuantLib as a *dev-only* test dependency to cross-check day counts, schedules, accrued, prices and yields.
- **Real conventions**, not toy ones: stubs, end-of-month rule, business-day adjustment, ex-coupon periods, street vs. true yield.

## Package layout
```
bondengine/
  conventions/  calendars.py (US gov/SIFMA, NYSE, weekends-only), adjust.py (Following, ModFollowing, Preceding, Unadjusted),
                daycount.py (30/360 Bond Basis, 30E/360, 30E/360 ISDA, ACT/360, ACT/365F, ACT/ACT ICMA, ACT/ACT ISDA, ACT/365L)
  instruments/  termsheet.py (dataclasses + validation; load from YAML), fixed.py, zero.py, frn.py (SOFR compounded in arrears), amortizing.py
  schedule.py   backward/forward generation, short/long front/back stubs, first-coupon & penultimate dates, EOM rule
  cashflows.py  accrual periods → dated cash-flow table
  pricing/      reference.py (Decimal): clean/dirty/accrued, price↔yield (Newton + bisection fallback), street/true yield
                spreads.py: G-, I-, Z-spread
  curves/       fred.py (fetch + cache + snapshot manifest), bootstrap.py (par → zero/discount), interp.py (linear-zero,
                log-linear DF, monotone cubic), nss.py (Nelson–Siegel–Svensson fit), curve pricing
  risk/         sensitivity.py: Macaulay/modified/effective duration, convexity, DV01, key-rate durations, price elasticity
  batch/        vectorised.py: padded (n_bonds × max_flows) cash-flow tensors, vectorised price/yield/risk
  demand/       data.py (Treasury auction results), model.py (log-log demand elasticity)
  cli.py        price a term sheet / a portfolio file from the command line
tests/          unit, QuantLib cross-checks, hypothesis property tests, golden snapshot tests
benchmarks/     throughput scripts (results saved to reports/)
data/           snapshots/ (small committed fixtures), raw/ (gitignored)
app/            Streamlit dashboard (final phase)
docs/           design notes, conventions reference, results
```

## Streamlit frontend (grows with every phase)
Multipage app in `app/` (`streamlit run app/Home.py`): a shared theme (`.streamlit/config.toml`, light/dark-safe palette), a shared sidebar with valuation date + data-snapshot picker, and one page per phase. The UI only calls `bondengine` functions; no pricing logic lives in the app.

| Phase | Page added |
|---|---|
| 0 | Home: project overview, phase status, conventions coverage |
| 1 | Term Sheet & Cash Flows: build/upload a YAML term sheet, see the schedule, accrual fractions and cash-flow table/timeline |
| 2 | Pricer: price ↔ yield, clean/dirty/accrued, duration/convexity/DV01 and price-yield curve |
| 3 | Market Data & Curves: FRED snapshot, par/zero/forward curves, interpolation & NSS comparison, spreads, key-rate durations |
| 4 | Portfolio & Performance: upload a portfolio CSV, batch-price it, benchmark charts |
| 5 | Demand Elasticity: auction data explorer, fitted elasticity by tenor with CIs |
| 6 | Polish: README screenshots, consistent layout pass |

## Phases (each pushed to GitHub when done)

**Phase 0 — Setup.** `git init` in the folder, venv (Python 3.11), `pyproject.toml`, `.gitignore`, `.env.example` (`FRED_API_KEY=`), README skeleton, pytest config. Push to GitHub.

**Phase 1 — Conventions & cash flows.** Calendars, business-day adjustment, all day counts, schedule generation with stubs/EOM, term-sheet model + YAML loader, cash-flow tables. Tests: every day count and schedule rule vs QuantLib over randomised dates (hypothesis), plus hand-worked ISDA examples.

**Phase 2 — Reference pricing & sensitivities.** `Decimal` engine: accrued interest, clean/dirty price from yield, yield from price, ex-coupon handling, zero and FRN pricing. Duration/convexity/DV01 analytically and by finite difference (must agree); Macaulay duration reported as price elasticity. Validate on real US Treasury term sheets (CUSIP, coupon, maturity) against published prices/yields and against QuantLib.

**Phase 3 — Market data & curves.** FRED client for Treasury CMT series (DGS1MO…DGS30) and SOFR; on-disk cache + dated snapshot with hash manifest so tests never hit the network. Bootstrap par → zero curve, interpolation choices, NSS fit. Curve-based pricing, Z-/G-/I-spreads, key-rate durations, effective duration under parallel/twist bumps.

**Phase 4 — High-throughput batch engine.** NumPy-vectorised pricing, yield solving (vectorised Newton with safeguarded fallback) and risk over padded cash-flow tensors. Agreement tests vs the reference engine on 10k+ randomised bonds. Benchmarks (bonds/sec for price-from-yield, yield-from-price, curve pricing, full risk) at 1k/100k/1M bonds, results committed to `reports/benchmarks.md`.

**Phase 5 — Demand elasticity.** Data: US Treasury auction results (fiscaldata.treasury.gov, free, no key: amount tendered/accepted, bid-to-cover, high yield) joined to FRED secondary-market yields. Model: log-log regression of demand (tendered amount / bid-to-cover) on auction price relative to secondary market, with controls (tenor, size, rate level, volatility), robust SEs, by-tenor estimates. Report the elasticity with confidence intervals and an honest endogeneity caveat (same rigour style as Sharpee).

**Phase 6 — Interface & write-up.** CLI (`bondengine price termsheet.yaml --date 2026-12-04`), Streamlit dashboard (term-sheet pricer, cash-flow table, curve viewer, risk/elasticity charts, benchmark results), README with architecture, conventions coverage table, accuracy and throughput results.

## Dependencies
Runtime: numpy, pandas, scipy, requests, pyyaml, python-dotenv. Dev: pytest, hypothesis, QuantLib (oracle only), pytest-benchmark. App: streamlit, plotly.

## Verification
- `pytest` green at every phase; QuantLib cross-checks for day counts, schedules, accrued, price/yield.
- Reference vs batch agreement tests (price ≤1e-10, yield ≤1e-8) on randomised portfolios.
- Determinism test: two runs on the same snapshot produce byte-identical output files.
- Real-bond check: priced Treasuries match published prices to the quoted precision.
- Benchmarks run via `python -m benchmarks.run`, results recorded in `reports/`.
- End-to-end: CLI prices a sample term-sheet file; dashboard launches and renders all pages.
