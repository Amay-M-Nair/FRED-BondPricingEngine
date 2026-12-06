"""Portfolio & Performance: batch-price a whole book, its risk and key rates, and the benchmarks."""

import json
import sys
import time
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from picker import SNAPSHOTS
from ui import load_market, market, series_colors, setup_page, sidebar

from bondengine.batch.build import FixedRateBook, random_book
from bondengine.batch.portfolio import (
    TEMPLATE,
    BookResult,
    analyse_book,
    book_key_rates,
    decode_text,
    parse_portfolio_csv,
    treasury_book,
)
from bondengine.conventions import get_calendar
from bondengine.curves.bootstrap import bootstrap
from bondengine.curves.fred import MarketDataError
from bondengine.curves.interp import Interpolation
from bondengine.instruments.universe import load_universe
from bondengine.pricing.reference import PricingError, price_from_yield
from bondengine.risk.sensitivity import sensitivities

REPORT = Path(__file__).resolve().parents[3] / "reports" / "benchmarks.json"
SOURCES = ["Treasuries outstanding", "Random book", "Upload CSV"]
SIZES = [1_000, 10_000, 100_000, 1_000_000]
TABLE_ROWS = 1_000
KEY_RATES_AUTO = 100_000  # larger books compute key rates on request
DOWNLOAD_MAX = 100_000  # results CSV offered up to this many bonds
THROUGHPUT_MIN = 10_000  # below this, fixed overheads dominate the time per bond

setup_page("Portfolio & Performance", icon=":material/speed:")
valuation_date = sidebar()
snap = market()
colors = series_colors()

st.title("Portfolio & Performance")
st.caption(
    "The batch engine prices whole books at once: NumPy kernels over padded cash-flow tensors, "
    "checked bond by bond against the exact Decimal engine. Every bond gets a yield, duration, "
    "convexity, DV01 and a Z-spread over the FRED Treasury curve."
)

try:
    quotes = snap.curve(valuation_date)
except MarketDataError as err:
    st.warning(f"{err}. Pick a valuation date from {snap.first_date:%d %b %Y}.")
    st.stop()
settle = get_calendar("US Government Bond").advance(valuation_date, 1)

c1, c2 = st.columns([3, 2])
source = c1.segmented_control("Book", SOURCES, default=SOURCES[0], key="pf_source") or SOURCES[0]
method = Interpolation(c2.selectbox("Curve interpolation", list(Interpolation),
                                    index=list(Interpolation).index(Interpolation.MONOTONE_CUBIC),
                                    format_func=lambda m: m.value, key="pf_method"))


@dataclass(frozen=True)
class Run:
    book: FixedRateBook
    result: BookResult | None  # None if no bond could be priced
    seconds: float  # the analysis alone (curve price, yield, risk, Z-spread)
    skipped: tuple[str, ...]  # rows of an uploaded file that were left out, with reasons


# A million-bond book and its results take about 250 MB: keep only the two latest runs.
@st.cache_resource(show_spinner=False, max_entries=2)
def run(kind: str, param, name: str, day: date, valuation: date, settlement: date,
        method_value: str) -> Run:
    """Build the book, then analyse it."""
    skipped: tuple[str, ...] = ()
    clean = yields = None
    if kind == "treasury":
        book = treasury_book(load_universe(SNAPSHOTS), settlement, known_on=valuation)
    elif kind == "random":
        book = random_book(param[0], settlement, seed=param[1])
    else:
        parsed = parse_portfolio_csv(param, settlement)
        book, clean, yields, skipped = parsed.book, parsed.clean, parsed.yields, parsed.skipped
    if len(book) == 0:
        return Run(book, None, 0.0, skipped)
    curve = bootstrap(load_market(name).curve(day), Interpolation(method_value)).curve
    start = time.perf_counter()
    result = analyse_book(book, settlement, clean=clean, yields=yields, curve=curve)
    return Run(book, result, time.perf_counter() - start, skipped)


@st.cache_resource(show_spinner=False, max_entries=2)
def key_rates(kind: str, param, name: str, day: date, valuation: date, settlement: date,
              method_value: str):
    r = run(kind, param, name, day, valuation, settlement, method_value)
    return book_key_rates(r.book, settlement, load_market(name).curve(day),
                          Interpolation(method_value), r.result.z_spread)


def results_csv(r: Run) -> str:
    frame = r.result.frame()
    frame.insert(1, "maturity", r.book.maturity)
    frame.insert(2, "coupon_pct", r.book.coupon * 100)
    return frame.to_csv(index=False)


if source == SOURCES[0]:
    kind, param = "treasury", None
    st.caption("Every fixed-coupon Treasury note and bond outstanding on the settlement date "
               "(auction records from 1979 on, using only auctions held by the valuation "
               "date), $1 million face each, priced on the curve.")
elif source == SOURCES[1]:
    r1, r2 = st.columns([3, 1])
    size = r1.select_slider("Bonds", SIZES, value=100_000, format_func=lambda n: f"{n:,}",
                            key="pf_size")
    seed = r2.number_input("Seed", min_value=0, value=2026, step=1, key="pf_seed")
    kind, param = "random", (int(size), int(seed))
    st.caption("Random fixed-rate bonds (`random_book`): mostly semiannual, some annual, "
               "quarterly and monthly; up to 30 years; some with short first coupons and the "
               "end-of-month rule. Priced on the curve.")
else:
    up, tmpl = st.columns([3, 1])
    uploaded = up.file_uploader("Portfolio (.csv)", type=["csv"], key="pf_upload")
    tmpl.download_button("Template CSV", TEMPLATE, file_name="portfolio_template.csv",
                         mime="text/csv")
    st.caption("Columns: id, coupon_pct, maturity (required); dated_date, frequency, "
               "end_of_month, face, clean_price, yield_pct (optional). Comma-, semicolon- or "
               "tab-separated; dates as YYYY-MM-DD. Each bond is priced from its clean price, "
               "else its yield, else the curve. Rows with problems are left out and listed.")
    if uploaded is None:
        st.info("Upload a portfolio CSV, or start from the template.")
        st.stop()
    kind, param = "csv", decode_text(uploaded.getvalue())

try:
    with st.spinner("Pricing the book…"):
        current = run(kind, param, snap.name, quotes.as_of, valuation_date, settle, method.value)
except (PricingError, ValueError) as err:
    st.error(str(err).replace("\n", "  \n"))
    st.stop()
book, result, seconds = current.book, current.result, current.seconds
if current.skipped:
    with st.expander(f"{len(current.skipped)} row{'s' if len(current.skipped) > 1 else ''} "
                     f"left out of the file", icon=":material/warning:",
                     expanded=result is None):
        st.markdown("\n".join(f"- {m}" for m in current.skipped))
if result is None:
    st.error("No bond in the file could be priced.")
    st.stop()

summary = result.summary()
n = summary["bonds"]
st.caption(f"Settlement {settle:%d %b %Y}; curve from FRED quotes of {quotes.as_of:%d %b %Y} "
           f"({method.value.lower()}).")


def money(x: float) -> str:
    for size, unit in ((1e9, "bn"), (1e6, "m"), (1e3, "k")):
        if abs(x) >= size:
            return f"${x / size:,.1f}{unit}"
    return f"${x:,.0f}"


m = st.columns(3)
m[0].metric("Bonds", f"{n:,}")
m[1].metric("Market value", money(summary["market_value"]),
            help=f"Face {money(summary['face'])}")
m[2].metric("Priced in", f"{seconds:.2f} s", help="Curve price, yield, risk and Z-spread of "
            "every bond, including building the cash-flow tensors, on this machine, this run.")
m = st.columns(3)
m[0].metric("Yield (MV-weighted)", f"{summary['yield'] * 100:.3f}%")
m[1].metric("Modified duration", f"{summary['modified_duration']:.3f}")
m[2].metric("Convexity", f"{summary['convexity']:.2f}")
m = st.columns(3)
m[0].metric("DV01", money(summary["dv01"]), help=f"${summary['dv01']:,.0f}: the change in market "
            "value for a 1 bp fall in every bond's yield.")
z = summary["z_spread"]
m[1].metric("Z-spread (MV-weighted)", "—" if np.isnan(z) else f"{round(z * 1e4, 1) + 0.0:.1f} bp")
if n >= THROUGHPUT_MIN:
    m[2].metric("Throughput", f"{n / seconds:,.0f}/s", help="Bonds priced a second, end to end.")
else:
    m[2].metric("Throughput", "—", help=f"Shown for books of {THROUGHPUT_MIN:,} bonds or more: "
                "for a small book, fixed costs dominate the time per bond. See the Performance "
                "tab, or try the random book.")
odd = ~np.isfinite(result.yield_) | (result.yield_ < -0.1) | (result.yield_ > 1.0)
if odd.any():
    st.warning(f"{int(odd.sum())} bond{'s have' if odd.sum() > 1 else ' has'} a yield outside "
               f"−10% to 100% (e.g. {', '.join(book.ids[odd][:3])}): check their prices.")

tab_holdings, tab_keyrates, tab_check, tab_perf = st.tabs(
    ["Holdings", "Key rates", "Agreement with the exact engine", "Performance"])

# ---------------------------------------------------------------------------------------------
with tab_holdings:
    k = slice(0, TABLE_ROWS)  # only the rows shown are copied, however large the book
    table = pd.DataFrame({
        "ID": book.ids[k], "Maturity": pd.to_datetime(book.maturity[k]).date,
        "Coupon (%)": book.coupon[k] * 100, "Face": result.face[k],
        "Priced from": result.source[k], "Clean": result.clean[k], "Accrued": result.accrued[k],
        "Yield (%)": result.yield_[k] * 100, "Mod. duration": result.modified_duration[k],
        "Convexity": result.convexity[k], "DV01 (per 100)": result.dv01[k],
        "Z-spread (bp)": result.z_spread[k] * 1e4, "Flows": result.flows[k]})
    st.dataframe(table, hide_index=True, width="stretch", height=420, column_config={
        "Coupon (%)": st.column_config.NumberColumn(format="%.3f"),
        "Face": st.column_config.NumberColumn(format="localized"),
        "Clean": st.column_config.NumberColumn(format="%.6f"),
        "Accrued": st.column_config.NumberColumn(format="%.6f"),
        "Yield (%)": st.column_config.NumberColumn(format="%.4f"),
        "Mod. duration": st.column_config.NumberColumn(format="%.4f"),
        "Convexity": st.column_config.NumberColumn(format="%.3f"),
        "DV01 (per 100)": st.column_config.NumberColumn(format="%.6f"),
        "Z-spread (bp)": st.column_config.NumberColumn(format="%.2f"),
    })
    if n > TABLE_ROWS:
        st.caption(f"First {TABLE_ROWS:,} of {n:,} bonds.")
    if n <= DOWNLOAD_MAX:
        st.download_button("Download results (CSV)", lambda: results_csv(current),
                           file_name="portfolio_results.csv", mime="text/csv",
                           on_click="ignore")
    else:
        st.caption(f"Download is offered for books up to {DOWNLOAD_MAX:,} bonds.")

# ---------------------------------------------------------------------------------------------
with tab_keyrates:
    st.caption("Each FRED quote bumped ±1 bp on its own, the curve rebootstrapped, and every "
               "bond repriced at its own Z-spread: the 22 bumped curves are shared by the whole "
               "book.")
    if n > KEY_RATES_AUTO and not st.toggle(f"Compute key rates for all {n:,} bonds",
                                            key="pf_kr"):
        st.info("Key rates for a large book take 22 curve repricings of every bond.")
    else:
        with st.spinner("Repricing the book on 22 bumped curves…"):
            kr = key_rates(kind, param, snap.name, quotes.as_of, valuation_date, settle,
                           method.value)
        fig = go.Figure(go.Bar(
            x=list(kr.labels), y=kr.portfolio.tolist(), marker_color=colors[0],
            marker_cornerradius=4, customdata=kr.kr01.tolist(),
            hovertemplate="%{x}: %{y:.4f}<br>KR01 $%{customdata:,.0f}<extra></extra>"))
        fig.update_layout(height=340, margin=dict(t=30, b=10, l=10, r=10), bargap=0.35,
                          title=dict(text="Portfolio key-rate durations (market-value weighted)",
                                     font_size=14), yaxis_title="Duration")
        st.plotly_chart(fig, width="stretch")
        st.dataframe(pd.DataFrame({"Tenor": kr.labels, "Key-rate duration": kr.portfolio,
                                   "KR01 ($, +1 bp)": kr.kr01}),
                     hide_index=True, width="stretch", column_config={
                         "Key-rate duration": st.column_config.NumberColumn(format="%.4f"),
                         "KR01 ($, +1 bp)": st.column_config.NumberColumn(format="%.0f")})
        st.caption(f"Sum of key-rate durations {kr.portfolio.sum():.4f}; KR01 is the change in "
                   "the book's market value when that one quote rises 1 bp.")

# ---------------------------------------------------------------------------------------------
with tab_check:
    st.caption("Reprice a random sample of the book with the exact Decimal engine (34 digits) "
               "at the yields the batch engine found, and compare.")
    sample_size = st.select_slider("Sample", [25, 100, 250], value=100, key="pf_sample")
    if st.button("Check against the exact engine", key="pf_check"):
        has_terms = np.flatnonzero(~np.isnat(book.dated))
        if has_terms.size == 0:
            st.warning("The book has no dated dates, which the exact engine needs.")
        else:
            rng = np.random.default_rng(0)
            pick = np.sort(rng.choice(has_terms, min(sample_size, has_terms.size), replace=False))
            rows = []
            with st.spinner("Pricing with the Decimal engine…"):
                for i in pick:
                    ref = price_from_yield(book.termsheet(i), settle,
                                           Decimal(repr(float(result.yield_[i]))))
                    a = sensitivities(ref).analytic
                    rows.append({
                        "ID": book.ids[i],
                        "Clean, batch": result.clean[i], "Clean, exact": float(ref.clean),
                        "Price diff": abs(result.clean[i] - float(ref.clean)),
                        "Duration diff (rel.)": abs(result.modified_duration[i]
                                                    / float(a.modified_duration) - 1),
                        "Convexity diff (rel.)": abs(result.convexity[i] / float(a.convexity) - 1),
                    })
            check = pd.DataFrame(rows)
            k = st.columns(3)
            k[0].metric("Largest price difference", f"{check['Price diff'].max():.1e}",
                        help="Per 100 of face. The plan's target is 1e-10.")
            k[1].metric("Largest duration difference", f"{check['Duration diff (rel.)'].max():.1e}")
            k[2].metric("Largest convexity difference",
                        f"{check['Convexity diff (rel.)'].max():.1e}")
            st.dataframe(check, hide_index=True, width="stretch", column_config={
                "Clean, batch": st.column_config.NumberColumn(format="%.12f"),
                "Clean, exact": st.column_config.NumberColumn(format="%.12f"),
                "Price diff": st.column_config.NumberColumn(format="%.1e"),
                "Duration diff (rel.)": st.column_config.NumberColumn(format="%.1e"),
                "Convexity diff (rel.)": st.column_config.NumberColumn(format="%.1e")})

# ---------------------------------------------------------------------------------------------
with tab_perf:
    if not REPORT.exists():
        st.info("No benchmark report yet: run `python -m benchmarks.run`.")
    else:
        report = json.loads(REPORT.read_text(encoding="utf-8"))
        sizes = list(report["sizes"])
        ops = ["price", "risk", "curve", "yield", "z-spread", "build", "end to end"]
        labels = {"price": "Price", "risk": "Price + risk", "curve": "Curve price",
                  "yield": "Yield", "z-spread": "Z-spread", "build": "Build tensors",
                  "end to end": "End to end"}
        fig = go.Figure()
        for s, color in zip(sizes, colors):
            rates = report["sizes"][s]["bonds_per_second"]
            fig.add_bar(x=[labels[o] for o in ops], y=[rates[o] for o in ops],
                        name=f"{int(s):,} bonds", marker_color=color, marker_cornerradius=4,
                        hovertemplate="%{x}: %{y:,.0f} bonds/s<extra>" + f"{int(s):,}" +
                                      " bonds</extra>")
        ref = report["reference_bonds_per_second"]
        fig.add_bar(x=[labels["price"], labels["yield"]], y=[ref["price"], ref["yield"]],
                    name="Exact Decimal engine", marker_color=colors[3], marker_cornerradius=4,
                    hovertemplate="%{x}: %{y:,.0f} bonds/s<extra>Decimal engine</extra>")
        fig.update_layout(height=400, margin=dict(t=30, b=10, l=10, r=10), barmode="group",
                          bargap=0.25, bargroupgap=0.08, yaxis_type="log", yaxis_dtick=1,
                          yaxis_title="Bonds per second (log scale)",
                          legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0))
        st.plotly_chart(fig, width="stretch")
        mach = report["machine"]
        st.caption(f"From `reports/benchmarks.json`, run {report['date']} on {mach['processor']} "
                   f"({mach['cpus']} logical CPUs), Python {mach['python']}, NumPy "
                   f"{mach['numpy']}; one process. Laptop CPUs vary run to run with "
                   "temperature and power state.")
        st.dataframe(pd.DataFrame(
            {"Operation": [labels[o] for o in ops]} |
            {f"{int(s):,} bonds": [round(report["sizes"][s]["bonds_per_second"][o]) for o in ops]
             for s in sizes}), hide_index=True, width="stretch",
            column_config={f"{int(s):,} bonds": st.column_config.NumberColumn(format="localized")
                           for s in sizes})
