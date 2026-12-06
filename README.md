# FRED Bond Pricing Engine

A deterministic, high-precision, high-throughput bond pricing engine in Python, with a
command-line interface and a Streamlit app.

It prices bonds from real term-sheet conventions (calendars, business-day rules, eight day
counts, stubs, ex-coupon periods), builds Treasury curves from FRED market data, measures price
sensitivity (duration, convexity, DV01, key rates, price elasticity), prices a million bonds in
seconds, and estimates the price elasticity of demand at US Treasury auctions.

![Market Data & Curves page](docs/screenshots/04_market_data.png)

## Run it: one command

```bash
docker build -t yubi-bond-engine . && docker run --rm yubi-bond-engine
```

(or `make run`). It builds a pinned container and runs `python -m bondengine demo`, end to end
on the sample data in [examples/](examples/) and the committed data snapshots, in about 15
seconds after the build. Each step checks an invariant, and the run exits with status 1 if any
fails:

| Step | What it computes | Invariant checked |
|---|---|---|
| Data | Every snapshot's SHA-256 | Matches [manifest.json](data/snapshots/manifest.json) |
| Term sheets | Five example bonds: price, accrued, yield, duration | Yield → price → yield round trip within 1e-20; analytic = finite-difference duration |
| Curves | FRED Treasury curve, three interpolations | Every quote reprices to par within 1e-12 |
| Spreads | Z- and G-spread, key rates of a 10-year at 98.75 | Key rates add up to the effective duration |
| Portfolio | [examples/portfolio.csv](examples/portfolio.csv) on the curve | Every yield finite; bad rows listed |
| Batch engine | A random book of 100,000 bonds | 50 bonds repriced by the exact engine within 1e-10; results identical across chunk sizes and order |
| Demand | 1,144 Treasury auctions | Every published price reproduced to six decimals |

`--bonds`, `--seed` and `--date` change the inputs, e.g. `docker run --rm yubi-bond-engine
python -m bondengine demo --bonds 1000000 --seed 7`. The report goes to `out/demo_report.json`.

| Also in the container | Command |
|---|---|
| Full test suite (317 tests, about 3–4 minutes) | `docker run --rm yubi-bond-engine python -m pytest` |
| Linter ([Ruff](https://docs.astral.sh/ruff/), rules in `pyproject.toml`) | `docker run --rm yubi-bond-engine ruff check .` |
| Command line | `docker run --rm yubi-bond-engine python -m bondengine --help` |
| The app, on http://localhost:8501 | `docker run --rm -p 8501:8501 yubi-bond-engine python -m streamlit run src/app/Home.py --server.address 0.0.0.0` |

Every dependency is pinned: [requirements.lock](requirements.lock) lists the exact version of
all 48 packages (installed with `--no-deps`, so nothing else can enter), `pyproject.toml` pins
its direct dependencies, and the base image is pinned by digest. Without Docker, on Python 3.11:
`python -m pip install --no-deps -r requirements.lock`, then `python -m bondengine demo`.

## Results

| What | Result | Checked by |
|---|---|---|
| Real Treasuries | The published prices of all 1,144 note and bond auctions since 2012 are reproduced to all six decimals. | [tests/test_demand.py](tests/test_demand.py), [tests/test_pricing.py](tests/test_pricing.py) |
| Independent oracle | Calendars (every day 1980 to 2100), day counts, schedules, prices, durations, convexity, curves and Z-spreads match QuantLib on random inputs. | `tests/test_*.py` (QuantLib is a test-only dependency) |
| Curves | The bootstrap reprices every FRED quote to within 1e-15, on 120 dates from 2012 to 2026, for three interpolations. | [tests/test_curves.py](tests/test_curves.py) |
| Fast vs exact engine | Batch prices agree with the 34-digit `Decimal` engine to about 1e-13 per 100 and yields to 1e-12, on 10,000 random bonds. The plan's targets were 1e-10 and 1e-8. | [tests/test_batch.py](tests/test_batch.py) |
| Throughput | At 1,000,000 bonds on one laptop core (median of 5 runs, coefficient of variation 4–6%): 1.18 million prices, 665,000 full risk and 121,000 yields a second, about 21,000 times the exact engine. A bond inside a chunk costs 14 µs (p50) to 171 µs (p99) for price, risk, yield and Z-spread. | [reports/benchmarks.md](reports/benchmarks.md) |
| Demand elasticity | Demand at Treasury auctions grows about 15.5% per basis point of yield: 21% for 2-year notes, 12% for 30-year bonds, with 95% confidence intervals. | [tests/test_demand.py](tests/test_demand.py) |
| Determinism | Output is byte-identical across runs and processes. Data comes from hash-checked snapshots, and the valuation date is always an input. | [tests/test_cli.py](tests/test_cli.py) |

## Quick start

On Windows without Docker:

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install --no-deps -r requirements.lock
.venv\Scripts\python -m pip install --no-deps -e .
.venv\Scripts\bondengine price examples/ust_10y.yaml --date 2026-12-04 --price 98-24+
```

```text
Bond                   91282CRX1  5% 10-Year Treasury Note due 15 Nov 2036
Trade date             2026-12-04
Settlement             2026-12-07
Yield (Street)         5.1598695820%
Clean price            98.7656250000
Dirty price            99.0694924033
Accrued interest       0.3038674033  (22 days)
Modified duration      7.7147349609
Convexity              72.3874770817
DV01 (per 100)         0.076429487660
Macaulay duration (y)  7.9137700922
Price elasticity       -15.8275401844
```

The data snapshots are in the repository, so nothing needs a network connection or an API key.
A FRED key (in `.env`, copied from `.env.example`) is needed only to rebuild a snapshot.

To start the app:

```powershell
.venv\Scripts\python -m streamlit run src/app/Home.py
```

## Command line

`bondengine <command>` (or `python -m bondengine`). Every command takes `--format json` for
other programs, with exact decimals as strings. Invalid input exits with status 2 and a message.

| Command | What it does |
|---|---|
| `price TERMSHEET --date D (--yield Y \| --price P)` | Price from yield, or yield from price (decimal or 32nds such as `99-16+`). Prints accrued interest, durations, convexity, DV01 and elasticity. `--convention` picks street, treasury, true or compounded. An FRN takes SOFR from FRED unless `--sofr` is given. |
| `cashflows TERMSHEET [--format csv]` | The schedule with exact year fractions and amounts. |
| `curve --date D [--method M]` | The bootstrapped Treasury curve (par, zero, discount and forward at each tenor) and the NSS fit. |
| `spread TERMSHEET --date D --price P [--swaps 2Y=4.1,10Y=4.6]` | Z-, G- and I-spreads, effective duration and convexity, twist and key-rate durations. |
| `portfolio FILE.csv --date D [--out results.csv] [--key-rates]` | Batch-price a portfolio on the curve: per-bond results and portfolio totals. |
| `demand` | Elasticity of demand at Treasury auctions, by tenor, and what moves it. |
| `snapshots` | List the data snapshots and verify their SHA-256 hashes. |
| `demo [--date D] [--bonds N] [--seed S]` | The end-to-end run with invariant checks (what `docker run` does). |

**Your own market data.** `--snapshot` takes a registered snapshot's name or the path of any
CSV in the same format: a `date` column (YYYY-MM-DD, ascending), then any of `DGS1MO`, `DGS3MO`,
`DGS6MO`, `DGS1`, `DGS2`, `DGS3`, `DGS5`, `DGS7`, `DGS10` (required), `DGS20`, `DGS30` and `SOFR`,
in percent; blank or `.` marks a missing value. The file is checked line by line, and its
SHA-256 is printed so the run can be traced. A valuation date after the data ends is refused
(for an outside file, more than four days after its last row), rather than silently priced on
stale quotes. For example:

```bash
bondengine spread examples/ust_10y.yaml --date 2027-03-02 --price 99 --snapshot my_quotes.csv
```

[examples/](examples/) has term sheets for the Treasury note above, a 30/360 corporate bond
with a short first coupon, a zero-coupon STRIP, a SOFR floating-rate note and a sinking-fund
bond, plus a portfolio CSV.

## The app

| Page | What you can do |
|---|---|
| **Home** | What the engine does, and a card for each page with what to try first. |
| **Term Sheet & Cash Flows** | Pick a real Treasury, build a bond with a form, or upload YAML. See the schedule, the business-day adjustments, a day-count comparison and the exact cash flows. |
| **Pricer** | Price ↔ yield in four yield conventions, with risk measures computed analytically and checked by finite differences, and the price-yield curve. |
| **Market Data & Curves** | FRED quotes, the par, zero and forward curves, the three interpolations against NSS, and history. A bond's spreads and key-rate durations. |
| **Portfolio & Performance** | Price every outstanding Treasury, a random book of up to 1M bonds, or your CSV. See portfolio key rates, a live check against the exact engine, and the benchmarks. |
| **Demand Elasticity** | Elasticity of auction demand by tenor, what moves it, an auction explorer, the market-based estimates and the caveats. |

The sidebar sets the valuation date and the market data snapshot for every page. The date is
limited to the days the snapshot covers, and every page uses only data published by then: the
Treasury list holds the securities outstanding on that day, with their last auction before it,
and the demand estimates use the auctions held by then. The app follows the system's light or
dark setting.

| | |
|---|---|
| ![Home](docs/screenshots/01_home.png) | ![Term sheet](docs/screenshots/02_term_sheet.png) |
| ![Pricer](docs/screenshots/03_pricer.png) | ![Portfolio](docs/screenshots/05_portfolio.png) |
| ![Demand](docs/screenshots/06_demand.png) | ![Market data](docs/screenshots/04_market_data.png) |

## Architecture

```mermaid
flowchart LR
    subgraph data [data/snapshots, SHA-256 manifest]
        TD[TreasuryDirect + fiscaldata auctions, 1979 on]
        FRED[FRED H.15 + SOFR]
        FD[fiscaldata auctions]
    end
    TS[Term sheet YAML] --> SCH[Schedule + cash flows<br/>conventions/, schedule.py, cashflows.py]
    SCH --> REF[Exact Decimal pricer<br/>pricing/reference.py]
    REF --> RISK[Sensitivities<br/>risk/sensitivity.py]
    FRED --> CURVE[Bootstrap, interpolation, NSS<br/>curves/]
    CURVE --> SPR[Curve pricing, spreads, key rates<br/>pricing/spreads.py, risk/keyrate.py]
    REF --> SPR
    REF -- setups --> BATCH[Batch tensors + kernels<br/>batch/]
    CURVE --> BATCH
    TD --> REF
    FD --> DEM[Auction demand model<br/>demand/]
    FRED --> DEM
    REF --> DEM
    REF & SPR & BATCH & DEM --> UI[CLI and Streamlit app]
```

```
src/bondengine/
  conventions/   calendars (US Government Bond, NYSE, weekends), business-day rules, 8 day counts
  instruments/   term sheets (YAML, validation), Treasury auction records, universe.py
  schedule.py    coupon schedules: backward/forward, short/long stubs, end-of-month rule
  cashflows.py   exact cash-flow tables
  pricing/       reference.py (exact Decimal price <-> yield), spreads.py (curve price, Z/G/I)
  risk/          sensitivity.py (duration, convexity, DV01, elasticity), keyrate.py
  curves/        fred.py (snapshots), bootstrap.py, interp.py, nss.py
  batch/         tensor.py, build.py, vectorised.py, portfolio.py
  demand/        data.py (auction snapshot), model.py (elasticities, regressions)
  snapshots.py   SHA-256 manifest
  cli.py         command-line interface; demo.py, the end-to-end run
src/app/         Streamlit pages (they only call bondengine)
data/snapshots/  hash-checked market and auction data
examples/        sample term sheets and a portfolio CSV
benchmarks/      throughput benchmarks -> reports/
tests/           unit, edge-case and invariant tests: QuantLib cross-checks, property-based
                 (hypothesis), golden data
```

**Design principles**

- **Deterministic**:
  - The valuation date is always an input; nothing reads the clock.
  - Money is computed in 34-digit `Decimal` with fixed rounding.
  - Market data comes only from dated snapshots whose hashes are checked on load.
- **Two engines, one truth**: the exact engine is the reference, and the NumPy batch engine is
  tested against it bond by bond.
- **External oracle**: QuantLib cross-checks conventions, prices and curves in the tests, and is
  never used by the engine.
- **Real conventions**, not toy ones. Where the engine deliberately differs from QuantLib, the
  code and tests say why.

## Requirements coverage

| Requirement | Code | Where to see it |
|---|---|---|
| Deterministic | [numeric.py](src/bondengine/numeric.py) (fixed `Decimal` context, exact `Fraction` year fractions), [snapshots.py](src/bondengine/snapshots.py) and [manifest.json](data/snapshots/manifest.json), explicit dates throughout; batch sums in a fixed order | Sidebar date and snapshot hash; `bondengine snapshots`; byte-identical CLI test |
| High-throughput | [batch/](src/bondengine/batch/), [benchmarks/run.py](benchmarks/run.py) → [reports/benchmarks.md](reports/benchmarks.md) | Portfolio & Performance; `bondengine portfolio` |
| Bond pricing | [pricing/reference.py](src/bondengine/pricing/reference.py), [pricing/spreads.py](src/bondengine/pricing/spreads.py), [batch/vectorised.py](src/bondengine/batch/vectorised.py) | Pricer; `bondengine price` |
| Market data | [curves/](src/bondengine/curves/) (FRED Treasury CMT and SOFR; bootstrap; three interpolations; NSS) | Market Data & Curves; `bondengine curve` |
| Complex term-sheet conventions | [instruments/termsheet.py](src/bondengine/instruments/termsheet.py), [conventions/](src/bondengine/conventions/), [schedule.py](src/bondengine/schedule.py) | Term Sheet & Cash Flows; [examples/](examples/) |
| Day-count fractions | [conventions/daycount.py](src/bondengine/conventions/daycount.py) (8 methods, exact) | Term Sheet & Cash Flows: day-count comparison |
| Cash-flow schedules | [schedule.py](src/bondengine/schedule.py), [cashflows.py](src/bondengine/cashflows.py) | Term Sheet & Cash Flows; `bondengine cashflows` |
| Price elasticity (price sensitivity) | [risk/sensitivity.py](src/bondengine/risk/sensitivity.py) (elasticity w.r.t. 1 + y/f, which is minus the Macaulay duration in periods), [risk/keyrate.py](src/bondengine/risk/keyrate.py) | Pricer; Market Data & Curves |
| Price elasticity of demand | [demand/](src/bondengine/demand/) | Demand Elasticity; `bondengine demand` |

## How it works

### Conventions and cash flows

- **Calendars**: US Government Bond (SIFMA), NYSE and weekends-only. They match QuantLib on
  every day from 1980 to 2100.
- **Business-day rules**: Following, Modified Following, Preceding and Unadjusted.
- **Day counts**: 30/360 Bond Basis, 30E/360, 30E/360 ISDA, ACT/360, ACT/365F, ACT/365L,
  ACT/ACT ICMA (with stub periods split into notional periods) and ACT/ACT ISDA. Every fraction
  is exact.
- **Schedules**: generated backward or forward, with short or long stubs at either end,
  explicit first and penultimate coupon dates, and the end-of-month rule.
- **Term sheets**: YAML, validated with every problem reported at once. Supported types are
  fixed-rate, zero-coupon, amortizing and SOFR floating-rate notes.

### Exact pricing and sensitivities

- **Arithmetic**: all 34-digit `Decimal`.
- **Prices**: accrued interest (negative in an ex-coupon period), clean and dirty price from
  yield, and yield from price. The yield solver is Newton's method kept inside a bracket.
- **Yield conventions**:
  - *Street*: simple interest in the final period.
  - *Treasury*: the auction formula, 31 CFR 356.
  - *True*: actual payment dates.
  - *Compounded*: ICMA.
- **Instruments**: zero-coupon bonds compound semiannually; floating-rate notes are priced by
  discount margin.
- **Sensitivities**: modified and Macaulay duration, convexity, DV01 and price elasticity, each
  computed analytically and checked by finite differences.

### Market data and curves

- **Data**: the 11 FRED Treasury constant-maturity par yields (1 month to 30 years) and SOFR,
  daily from 2012. A valuation date uses the latest quotes on or before it.
- **Bootstrap**: each quote is a notional par Treasury. The zero curve reprices every quote.
- **Interpolation**: linear zero and log-linear discount (both matching QuantLib), and monotone
  cubic (PCHIP, solved globally by Newton's method).
- **Nelson–Siegel–Svensson**: fitted from a fixed grid of starts, so it is deterministic,
  within bounds that keep the parameters plausible (a non-negative long-run level, betas within
  ±15 points, and the two humps' decay times apart so they do not trade off).
- **Spreads and risk**:
  - Z-spread (matching QuantLib).
  - G-spread over the Treasury curve.
  - I-spread over swap rates you enter; FRED has none.
  - Key-rate durations, from 1 bp bumps of each quote with the curve rebootstrapped.
  - Effective duration and convexity, and a 2s10s twist.
- **Precision**: the curve layer is float64. Its inputs are quoted to 0.01%, and its algorithms
  have no random starts.

### High-throughput batch engine

- **One discount form**: every non-floating bond is a padded row of cash flows, each discounted
  by (1 + s y)^-1 (1 + y/f)^-e. That form covers all four yield conventions, so a full
  price-and-risk pass needs one exponential per cash flow.
- **Building tensors**: either copied from the exact engine (anything it prices) or generated
  directly with NumPy date arithmetic for fixed-rate bullets, millions at a time. The tests
  check the two agree.
- **Solvers**: yields and Z-spreads use Newton's method on every bond at once, each with its own
  bracket.
- **Curves**: discount factors come from a table with one entry per day.
- **Chunking**: books are processed in chunks sorted by number of cash flows. Row sums run in a
  fixed order, so a bond's results are bit-identical however the book is chunked or ordered.

### Demand elasticity at Treasury auctions

- **Data**: 1,144 completed note and bond auctions since 2012 from fiscaldata.treasury.gov.
  Demand is net of the Federal Reserve's own rollovers (SOMA), as in Treasury's bid-to-cover.
- **The main estimate**: half of each auction's accepted amount was bid at or below its median
  yield, and all of it at or below its high yield. Those two points on the auction's own demand
  schedule give its elasticity with no market proxy: ln(1/2) / (ln P(median) − ln P(high)).

| Tenor | % more demand per bp of yield | Price elasticity |
|---|---|---|
| 2-year | 21.3 (19.7 to 23.1) | −1,093 |
| 5-year | 14.7 (14.0 to 15.4) | −323 |
| 10-year | 14.4 (13.6 to 15.2) | −167 |
| 30-year | 12.7 (12.1 to 13.4) | −66 |
| All | 15.5 (15.1 to 15.9) | −262 |

- **What moves it**: demand is less sensitive to yield in volatile markets (−4.4% per bp of
  daily volatility), for larger auctions (−2.6% per 10% larger) and at higher rates (−5.1% per
  percentage point). It is more sensitive for reopenings (+6.5%). These come from a regression
  with tenor and year effects and robust errors, and are associations, not causes.
- **Against the market**: the plan's original design compares auction prices with the FRED
  curve of the previous day.
  - The naive regression has a positive slope: simultaneity.
  - A supply-shift estimate is not distinguishable from zero.
  - The app shows why: the auction-minus-market gap varies about as much as a day's yield move,
    which swamps auction concessions of a basis point or two. A clean test needs intraday
    when-issued yields, which are not free.

## Data

| Snapshot | Source | Contents |
|---|---|---|
| `fred_h15_2026-12-04.csv` | FRED (St. Louis Fed) | Daily Treasury CMT yields (1M to 30Y) and SOFR, 2012 to 2026 |
| `fiscaldata_auctions_2026-12-04.json` | fiscaldata.treasury.gov | Every fixed-coupon note and bond auction since 2012 (1,144) with demand |
| `treasurydirect_auctions_2026-12-04.json` | TreasuryDirect | The latest 250 note auctions (from July 2021) and 250 bond auctions (from October 2012), the API's per-request limit; the price-yield validation set, and the auctions fiscaldata has not published yet |
| `fiscaldata_securities_2011-12-31.json` | fiscaldata.treasury.gov | Auctions from 1979 to 2011 of the 351 notes and bonds still outstanding in 2012 |

The Treasury picker and the "Treasuries outstanding" book merge the three auction files
([instruments/universe.py](src/bondengine/instruments/universe.py)), so every fixed-coupon note and
bond outstanding on any date since 2012 is there: about 260 in 2012, 310 in 2018 and 350 in 2026.

Each file's SHA-256 is in [data/snapshots/manifest.json](data/snapshots/manifest.json), and a
file that does not match is refused. To rebuild them (FRED needs `FRED_API_KEY` in `.env`):

```powershell
.venv\Scripts\python -m bondengine.curves.fred 2012-01-01 2026-12-04
.venv\Scripts\python -m bondengine.instruments.treasury data\snapshots\treasurydirect_auctions_2026-12-04.json
.venv\Scripts\python -m bondengine.demand.data 2012-01-01 2026-12-04
.venv\Scripts\python -m bondengine.instruments.universe
.venv\Scripts\python -m benchmarks.results   # headline results (reports/results.json), from the snapshots
```

## Tests and benchmarks

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\ruff check .   # linter: pyflakes, pycodestyle, bugbear, import order and more
.venv\Scripts\python -m pytest --hypothesis-profile=thorough   # 5,000 random cases per property
$env:BONDENGINE_AGREEMENT = "10000"; .venv\Scripts\python -m pytest tests/test_batch.py   # batch vs exact on 10,000 bonds
.venv\Scripts\python -m benchmarks.run   # writes reports/benchmarks.md (1k, 100k, 1M bonds)
```

## Limitations

- **Batch engine scope**:
  - The fast NumPy builder covers fixed-rate bullets on ACT/ACT ICMA. Other bonds go through
    the exact engine's setups (about 5 ms a bond).
  - Floating-rate notes are priced only by the exact engine.
- **Floating-rate notes**: coupons are projected at a flat SOFR level, not from a forward curve.
- **I-spread**: needs swap rates you enter, because FRED publishes none.
- **Demand estimates**: the bid-schedule slope uses accepted bids only, and bidders shade their
  bids in a uniform-price auction. The market-based estimates are limited by the free data, as
  explained above.
- **Portfolio CSV**: rows with a value out of range (a coupon above 50%, a price of 0, a face
  of 0 or less), a repeated id, or a bond not alive at settlement are left out and listed; the
  rest are priced. The app and the CLI both read UTF-8 (with or without a byte-order mark) and
  Windows-1252 files, separated by commas, semicolons (with decimal commas) or tabs.
- **Benchmarks**: from a laptop, whose speed varies with temperature and power state. The
  report gives the machine and date.
