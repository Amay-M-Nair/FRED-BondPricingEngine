"""Home page: what the engine does, and a way into each of the app's pages."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st
from ui import setup_page, sidebar

setup_page("Home")
sidebar()

# (page file, title, icon, what it does, what to try first)
PAGES = (
    ("pages/1_Term_Sheet_and_Cash_Flows.py", "Term Sheet & Cash Flows", ":material/receipt_long:",
     "Pick a real US Treasury, build a bond in a form, or upload a YAML term sheet. See its "
     "coupon schedule, stubs, business-day adjustments and day-count fractions.",
     "Start here: the bond you choose is used by the other pages."),
    ("pages/2_Pricer.py", "Pricer", ":material/calculate:",
     "Price from yield or yield from price, with accrued interest, duration, convexity and "
     "price elasticity, under Street, Treasury, True or Compounded yield conventions.",
     "Switch between price and yield and watch the other one solve."),
    ("pages/3_Market_Data_and_Curves.py", "Market Data & Curves", ":material/show_chart:",
     "Treasury par yields from FRED, bootstrapped zero curves under three interpolations, an "
     "NSS fit, and the bond's Z-, G- and I-spreads and key-rate durations.",
     "Type a market price to see the spread it implies."),
    ("pages/4_Portfolio_and_Performance.py", "Portfolio & Performance", ":material/speed:",
     "Batch-price a whole book: the outstanding Treasuries, a random book of up to a million "
     "bonds, or your own CSV, with portfolio risk and key rates.",
     "Check the fast engine against the exact one on a sample."),
    ("pages/5_Demand_Elasticity.py", "Demand Elasticity", ":material/trending_down:",
     "How strongly demand at US Treasury auctions responds to price, by tenor, and what "
     "drives it, estimated from the published auction results.",
     "Explore one tenor's auctions over time."),
)

st.title("Bond Pricing Engine")
st.markdown(
    "Prices bonds **exactly** and **fast**. A 34-digit decimal engine follows real term-sheet "
    "conventions (day counts, holiday calendars, stubs, ex-coupon periods). A vectorised engine "
    "prices whole portfolios and agrees with it. Curves are built from FRED Treasury data."
)
st.info("Choose the **valuation date** and the **FRED data snapshot** in the sidebar. Every page "
        "uses them, and nothing from after the valuation date is used.",
        icon=":material/event:")

st.subheader("Where to go")
for row in (PAGES[:3], PAGES[3:]):
    for col, (path, title, icon, does, first) in zip(st.columns(3), row):
        with col.container(border=True):
            st.markdown(f"##### {icon} {title}")
            st.markdown(does)
            st.caption(first)
            st.page_link(path, label="Open", icon=":material/arrow_forward:")

st.subheader("Also available")
st.markdown(
    "- **Command line**: `python -m bondengine --help` (price, curve, spread, portfolio, demand "
    "and an end-to-end `demo`), with JSON output.\n"
    "- **One command**: `docker build -t yubi-bond-engine . && docker run --rm yubi-bond-engine` "
    "runs the checked demo."
)
