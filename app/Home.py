"""Home page: what the engine is, how far along each phase is, and convention coverage."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd
import streamlit as st

from roadmap import BUSINESS_DAY_RULES, DAY_COUNTS, PHASES
from ui import setup_page, sidebar

setup_page("Home")
sidebar()

st.title("Bond Pricing Engine")
st.markdown(
    "A **deterministic, high-precision, high-throughput** bond pricing engine: real term-sheet "
    "conventions, day-count fractions, cash-flow schedules, FRED market data, price sensitivities "
    "and demand elasticity."
)

done = sum(p.status == "done" for p in PHASES)
c1, c2, c3, c4 = st.columns(4)
c1.metric("Phases complete", f"{done} / {len(PHASES)}")
c2.metric("Day counts", f"{sum(DAY_COUNTS.values())} / {len(DAY_COUNTS)}")
c3.metric("Business-day rules", f"{sum(BUSINESS_DAY_RULES.values())} / {len(BUSINESS_DAY_RULES)}")
c4.metric("Market data", "FRED")

st.subheader("Results")
REPORT = Path(__file__).resolve().parents[1] / "reports" / "benchmarks.json"
throughput = "Run `python -m benchmarks.run` to measure."
if REPORT.exists():
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    largest = max(report["sizes"], key=int)
    rates = report["sizes"][largest]["bonds_per_second"]
    throughput = (f"{int(largest):,} bonds: {rates['price']:,.0f} prices, "
                  f"{rates['risk']:,.0f} full risk and {rates['yield']:,.0f} yields a second, "
                  f"one process ({report['machine']['processor']})")
st.table(pd.DataFrame({
    "What": ["Real Treasuries", "Independent oracle", "Curves", "Fast vs exact engine",
             "Throughput", "Demand elasticity", "Determinism"],
    "Result": [
        "Published prices of all 1,144 note and bond auctions since 2012 reproduced to all six "
        "decimals",
        "Calendars (every day 1980 to 2100), day counts, schedules, prices, durations, "
        "convexity and Z-spreads match QuantLib on random inputs",
        "Every FRED quote repriced within 1e-15 by the bootstrap, for three interpolations",
        "Batch prices within about 1e-13 per 100 and yields within 1e-12 of the 34-digit "
        "engine, on 10,000 random bonds",
        throughput,
        "15.5% more demand per basis point of yield at Treasury auctions (2-year 21%, 30-year "
        "12%), with 95% confidence intervals",
        "Hashed data snapshots, an explicit valuation date, and byte-identical output from "
        "repeated runs",
    ]}).set_index("What"))
st.caption("Each result is checked by the test suite (`pytest`) or recorded in "
           "`reports/benchmarks.md`.")

st.subheader("Roadmap")
roadmap = pd.DataFrame(
    {
        "Phase": [f"{p.number} · {p.name}" for p in PHASES],
        "Engine work": [p.engine for p in PHASES],
        "App page": [p.page for p in PHASES],
        "Status": [p.status.capitalize() for p in PHASES],
    }
).set_index("Phase")
st.table(roadmap)

st.subheader("Design principles")
left, right = st.columns(2)
with left:
    st.markdown(
        "- **Deterministic**: explicit valuation date, fixed decimal context, hashed data snapshots.\n"
        "- **Two engines, one truth**: an exact `Decimal` engine is the reference; the fast NumPy "
        "engine must agree with it."
    )
with right:
    st.markdown(
        "- **External oracle**: QuantLib cross-checks day counts, schedules, prices and yields.\n"
        "- **Real conventions**: stubs, month-end rule, business-day adjustment, ex-coupon periods."
    )

st.subheader("Convention coverage")
cov_left, cov_right = st.columns(2)


def coverage_table(items: dict[str, bool], label: str) -> pd.DataFrame:
    return pd.DataFrame(
        {label: list(items), "Supported": ["Yes" if v else "Planned" for v in items.values()]}
    )


cov_left.table(coverage_table(DAY_COUNTS, "Day count").set_index("Day count"))
cov_right.table(coverage_table(BUSINESS_DAY_RULES, "Business-day rule").set_index("Business-day rule"))
