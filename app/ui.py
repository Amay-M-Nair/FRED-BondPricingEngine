"""Shared layout for every page: page config, the sidebar controls and chart colours.

Pages only call bondengine functions and render the results; no pricing
logic lives in the app.
"""

from datetime import date

import streamlit as st

import bondengine
from bondengine.curves.fred import MarketSnapshot, snapshot_paths

DEFAULT_VALUATION_DATE = date(2026, 12, 4)

# Categorical series colours (validated palette), in fixed order: blue, orange, aqua, yellow.
SERIES_LIGHT = ("#257de0", "#f47230", "#00b894", "#f2a600")
SERIES_DARK = ("#338ced", "#e76624", "#00a888", "#d28e05")


METRIC_CSS = """<style>
/* Metric values scale with the window, so long numbers (prices to six decimals, dates) fit
   three to a row on a laptop screen instead of being cut off. */
[data-testid="stMetricValue"] { font-size: clamp(1.4rem, 2.4vw, 2.25rem); }
</style>"""


def setup_page(title: str, icon: str = ":material/account_balance:") -> None:
    st.set_page_config(page_title=f"{title} · Bond Pricing Engine", page_icon=icon, layout="wide")
    st.html(METRIC_CSS)


def series_colors() -> tuple[str, ...]:
    dark = getattr(getattr(st.context, "theme", None), "type", "light") == "dark"
    return SERIES_DARK if dark else SERIES_LIGHT


@st.cache_resource(show_spinner=False)
def load_market(name: str) -> MarketSnapshot:
    """A FRED snapshot by file name (hash-checked on load), shared across sessions."""
    return MarketSnapshot.load(next(p for p in snapshot_paths() if p.name == name))


def market() -> MarketSnapshot:
    """The FRED snapshot chosen in the sidebar."""
    names = [p.name for p in snapshot_paths()]
    return load_market(st.session_state.get("fred_snapshot") or names[-1])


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
        names = [p.name for p in snapshot_paths()]
        if st.session_state.get("_keep_fred_snapshot") not in names:
            st.session_state["_keep_fred_snapshot"] = names[-1]
        if "fred_snapshot" not in st.session_state:
            st.session_state["fred_snapshot"] = st.session_state["_keep_fred_snapshot"]
        st.selectbox("Market data snapshot", names, key="fred_snapshot",
                     help="FRED Treasury par yields and SOFR, saved to a dated file whose "
                          "SHA-256 is checked on every load.")
        st.session_state["_keep_fred_snapshot"] = st.session_state["fred_snapshot"]
        snap = market()
        st.caption(f"{snap.first_date:%d %b %Y} to {snap.last_date:%d %b %Y} · "
                   f"SHA-256 `{snap.sha256[:12]}…`")
    return valuation_date
