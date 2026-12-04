"""Home page: what the engine is, how far along each phase is, and convention coverage."""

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
