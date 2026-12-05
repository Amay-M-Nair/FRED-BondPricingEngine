"""Shared layout for every page: page config, the sidebar controls and chart colours.

Pages only call bondengine functions and render the results; no pricing
logic lives in the app.
"""

from datetime import date

import streamlit as st

import bondengine
from bondengine.curves.fred import MarketSnapshot, snapshot_paths
from bondengine.snapshots import read_manifest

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


def pricing_error(err: Exception) -> None:
    """Show an engine error, with what to change when it is about the dates."""
    text = str(err)
    hint = ""
    if "settlement" in text and ("before interest starts" in text or "on or after maturity" in text
                                 or "must be on or after" in text):
        hint = ("  \nThe bond is not alive on the settlement date: change the valuation date in "
                "the sidebar, or the bond's dates.")
    st.error(text[:1].upper() + text[1:] + hint)


def series_colors() -> tuple[str, ...]:
    dark = getattr(getattr(st.context, "theme", None), "type", "light") == "dark"
    return SERIES_DARK if dark else SERIES_LIGHT


@st.cache_resource(show_spinner=False)
def load_market(name: str) -> MarketSnapshot:
    """A FRED snapshot by file name (hash-checked on load), shared across sessions."""
    return MarketSnapshot.load(next(p for p in snapshot_paths() if p.name == name))


@st.cache_data(show_spinner=False)
def fetched_on(name: str) -> date:
    """The day a snapshot was downloaded (from the manifest): all of it was known by then."""
    path = next(p for p in snapshot_paths() if p.name == name)
    return date.fromisoformat(read_manifest(path.parent)[name]["fetched"])


def market() -> MarketSnapshot:
    """The FRED snapshot chosen in the sidebar."""
    names = [p.name for p in snapshot_paths()]
    return load_market(st.session_state.get("fred_snapshot") or names[-1])


def sidebar() -> date:
    """Render the shared sidebar and return the valuation date chosen there.

    The date is limited to the days the chosen FRED snapshot covers: before them there is no
    curve, and after them every result would silently use the snapshot's last quotes.
    """
    names = [p.name for p in snapshot_paths()]
    if st.session_state.get("_keep_fred_snapshot") not in names:
        st.session_state["_keep_fred_snapshot"] = names[-1]
    if st.session_state.get("fred_snapshot") not in names:
        st.session_state["fred_snapshot"] = st.session_state["_keep_fred_snapshot"]
    snap = market()
    first, last = snap.first_date, max(snap.last_date, fetched_on(snap.name))
    stored = st.session_state.get("valuation_date", min(DEFAULT_VALUATION_DATE, last))
    with st.sidebar:
        st.markdown("### Bond Pricing Engine")
        st.caption(f"bondengine v{bondengine.__version__}")
        valuation_date = st.date_input(
            "Valuation date", value=min(max(stored, first), last), min_value=first,
            max_value=last, format="YYYY-MM-DD",
            help=f"Every result is computed as of this date, using only data published by then. "
                 f"The market data snapshot covers {first:%d %b %Y} to {last:%d %b %Y}. The "
                 "engine never reads the system clock.",
        )
        st.session_state["valuation_date"] = valuation_date
        st.divider()
        st.selectbox("Market data snapshot", names, key="fred_snapshot",
                     help="FRED Treasury par yields and SOFR, saved to a dated file whose "
                          "SHA-256 is checked on every load.")
        st.session_state["_keep_fred_snapshot"] = st.session_state["fred_snapshot"]
        st.caption(f"Quotes {snap.first_date:%d %b %Y} to {snap.last_date:%d %b %Y} · SHA-256 "
                   f"`{snap.sha256[:12]}…`")
    return valuation_date
