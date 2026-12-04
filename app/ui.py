"""Shared layout for every page: page config and the sidebar controls.

Pages only call bondengine functions and render the results; no pricing
logic lives in the app.
"""

from datetime import date

import streamlit as st

import bondengine

DEFAULT_VALUATION_DATE = date(2026, 12, 4)


def setup_page(title: str, icon: str = ":material/account_balance:") -> None:
    st.set_page_config(page_title=f"{title} · Bond Pricing Engine", page_icon=icon, layout="wide")


def sidebar() -> date:
    """Render the shared sidebar and return the valuation date chosen there."""
    with st.sidebar:
        st.markdown("### Bond Pricing Engine")
        st.caption(f"bondengine v{bondengine.__version__}")
        valuation_date = st.date_input(
            "Valuation date",
            value=st.session_state.get("valuation_date", DEFAULT_VALUATION_DATE),
            help="Every result is computed as of this date. The engine never reads the system clock.",
        )
        st.session_state["valuation_date"] = valuation_date
        st.divider()
        st.caption("Market data: FRED (from Phase 3)")
    return valuation_date
