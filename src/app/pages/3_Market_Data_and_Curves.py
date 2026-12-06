"""Market Data & Curves: FRED Treasury quotes, bootstrapped and NSS curves, spreads, key rates."""

import sys
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from picker import choose_bond
from ui import load_market, market, pricing_error, series_colors, setup_page, sidebar

from bondengine.curves.bootstrap import BootstrapResult, bootstrap
from bondengine.curves.fred import SOFR, CurveQuotes, MarketDataError, Tenor
from bondengine.curves.interp import Interpolation
from bondengine.curves.nss import NSSFit, ParYields, fit_nss
from bondengine.instruments import InstrumentType, TermSheet
from bondengine.pricing.reference import PricingError, settlement_date
from bondengine.pricing.spreads import curve_bond, spreads
from bondengine.risk.keyrate import curve_risk

setup_page("Market Data & Curves", icon=":material/show_chart:")
valuation_date = sidebar()
snap = market()

st.title("Market Data & Curves")
st.caption(
    "US Treasury par yields from FRED (H.15 constant maturities, 1 month to 30 years), "
    "bootstrapped into a zero curve that reprices every quote at par, and smoothed with a "
    "Nelson–Siegel–Svensson fit. Then a bond's spreads over the curve and its key-rate risk."
)

try:
    quotes = snap.curve(valuation_date)
except MarketDataError as err:
    st.warning(f"{err}. Pick a valuation date from {snap.first_date:%d %b %Y}.")
    st.stop()


@st.cache_resource(show_spinner=False)
def curve_for(name: str, day: date, method: str) -> BootstrapResult:
    return bootstrap(load_market(name).curve(day), Interpolation(method))


@st.cache_resource(show_spinner=False)
def nss_for(name: str, day: date) -> NSSFit:
    return fit_nss(load_market(name).curve(day))


@st.cache_resource(show_spinner=False, max_entries=64)
def risk_for(name: str, day: date, method_value: str, ts_yaml: str, settle: date, z: float,
             _ts: TermSheet):
    """Key-rate and effective risk: 26 rebootstraps, so computed once per input, not per
    rerun (the term sheet's YAML identifies the bond in the cache)."""
    return curve_risk(curve_bond(_ts, settle), load_market(name).curve(day),
                      Interpolation(method_value), z)


def pct(x: float | Decimal | None, digits: int = 3) -> str:
    return "—" if x is None else f"{float(x) * 100:.{digits}f}%"


def bp(x: float | None, digits: int = 1) -> str:
    return "—" if x is None else f"{x * 1e4:,.{digits}f} bp"


def layout(fig: go.Figure, y_title: str, x_title: str = "Maturity (years)",
           height: int = 400) -> go.Figure:
    fig.update_layout(height=height, margin=dict(t=30, b=10, l=10, r=10),
                      hovermode="x unified", xaxis_title=x_title, yaxis_title=y_title,
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0))
    return fig


colors = series_colors()
by_label = dict(zip((t.label for t in quotes.tenors), quotes.par_yields))
if quotes.as_of != valuation_date:
    st.info(f"No H.15 quotes for {valuation_date:%a %d %b %Y}: using the latest before it, "
            f"**{quotes.as_of:%a %d %b %Y}**.")

method = Interpolation(st.segmented_control(
    "Interpolation", list(Interpolation), default=Interpolation.MONOTONE_CUBIC,
    format_func=lambda m: m.value, key="mc_method") or Interpolation.MONOTONE_CUBIC)
st.caption(method.description)
result = curve_for(snap.name, quotes.as_of, method.value)
curve = result.curve

m = st.columns(5)
for col, label in zip(m, ("2Y", "10Y", "30Y")):
    col.metric(f"{label} par yield", pct(by_label.get(label), 2))
if "2Y" in by_label and "10Y" in by_label:
    m[3].metric("2s10s slope (bp)", f"{float(by_label['10Y'] - by_label['2Y']) * 1e4:+.0f}")
try:
    sofr_day, sofr = snap.sofr(valuation_date)
    m[4].metric("SOFR", pct(sofr, 2), help=f"Fixing of {sofr_day:%d %b %Y}")
except MarketDataError:
    m[4].metric("SOFR", "—", help="SOFR is published from 3 April 2018.")

tab_curves, tab_methods, tab_history, tab_bond = st.tabs(
    ["Curves", "Interpolation & NSS", "History", "Bond spreads & key rates"])
grid = np.linspace(1 / 12, 29.99, 359)  # forwards at exactly 30Y straddle the last node
x = grid.tolist()

# ---------------------------------------------------------------------------------------------
with tab_curves:
    log_axis = st.toggle("Log maturity axis", key="mc_log",
                         help="Spreads out the short end, where five of the eleven quotes are.")
    fig = go.Figure()
    fig.add_scatter(x=x, y=(ParYields(grid)(curve) * 100).tolist(), name="Par yield",
                    line=dict(color=colors[0], width=2),
                    hovertemplate="%{y:.3f}%<extra>Par</extra>")
    fig.add_scatter(x=x, y=(curve.zero_rate(grid, 2) * 100).tolist(), name="Zero rate",
                    line=dict(color=colors[1], width=2),
                    hovertemplate="%{y:.3f}%<extra>Zero</extra>")
    fig.add_scatter(x=x, y=(curve.forward_rate(grid) * 100).tolist(),
                    name="Instantaneous forward", line=dict(color=colors[2], width=2),
                    hovertemplate="%{y:.3f}%<extra>Forward</extra>")
    fig.add_scatter(x=list(quotes.times), y=[float(y) * 100 for y in quotes.par_yields],
                    mode="markers", name="FRED quote",
                    marker=dict(size=9, color=colors[0], line=dict(width=2, color="white")),
                    customdata=[t.label for t in quotes.tenors],
                    hovertemplate="%{customdata}: %{y:.2f}%<extra>Quote</extra>")
    layout(fig, "Rate (%)")
    if log_axis:
        fig.update_xaxes(type="log")
    st.plotly_chart(fig, width="stretch")
    st.caption(f"Quotes of {quotes.as_of:%d %b %Y}. Par and zero rates are semiannual "
               "(bond-equivalent); the forward is continuously compounded. "
               f"Bootstrap: every quote reprices to within {result.max_repricing_error:.0e} "
               f"of par ({result.iterations} Newton iteration"
               f"{'s' if result.iterations != 1 else ''}).")
    times = np.array(quotes.times)
    st.dataframe(pd.DataFrame({
        "Tenor": [t.label for t in quotes.tenors],
        "FRED series": [t.series for t in quotes.tenors],
        "Par yield (%)": [float(y) * 100 for y in quotes.par_yields],
        "Zero, semiannual (%)": curve.zero_rate(times, 2) * 100,
        "Zero, continuous (%)": curve.zero_rate(times) * 100,
        "Discount factor": curve.discount(times),
    }), hide_index=True, width="stretch", column_config={
        "Par yield (%)": st.column_config.NumberColumn(format="%.2f"),
        "Zero, semiannual (%)": st.column_config.NumberColumn(format="%.4f"),
        "Zero, continuous (%)": st.column_config.NumberColumn(format="%.4f"),
        "Discount factor": st.column_config.NumberColumn(format="%.8f"),
    })

# ---------------------------------------------------------------------------------------------
with tab_methods:
    kind = st.segmented_control("Rate", ["Forward", "Zero"], default="Forward",
                                key="mc_kind") or "Forward"
    fit = nss_for(snap.name, quotes.as_of)
    fig = go.Figure()
    curves = [(m.value, curve_for(snap.name, quotes.as_of, m.value).curve)
              for m in Interpolation] + [("Nelson–Siegel–Svensson", fit.curve)]
    for (name, c), color in zip(curves, colors):
        y = c.forward_rate(grid) if kind == "Forward" else c.zero_rate(grid, 2)
        fig.add_scatter(x=x, y=(y * 100).tolist(), name=name,
                        line=dict(color=color, width=2,
                                  dash="dash" if name.startswith("Nelson") else "solid"),
                        hovertemplate="%{y:.3f}%<extra>" + name + "</extra>")
    layout(fig, f"{kind} rate (%)")
    st.plotly_chart(fig, width="stretch")
    st.caption("All three bootstrapped curves reprice every quote exactly, yet their forwards "
               "differ between the nodes: the interpolation is a modelling choice. NSS does not "
               "pass through the quotes; it trades a few basis points of fit for a smooth "
               "curve with six parameters.")

    left, right = st.columns([2, 3])
    with left:
        st.markdown("**NSS fit**")
        c = fit.curve
        short, long_ = c.continuous_zero(1 / 12), c.continuous_zero(30.0)
        st.dataframe(pd.DataFrame({
            "Parameter": ["Zero rate at 1 month", "Zero rate at 30 years",
                          "β0 (limit beyond 30 years)", "β1 (slope)", "β2 (hump 1)",
                          "β3 (hump 2)", "τ1 (years)", "τ2 (years)"],
            "Value": [f"{short * 100:.4f}%", f"{long_ * 100:.4f}%", f"{c.beta0 * 100:.4f}%",
                      f"{c.beta1 * 100:.4f}%", f"{c.beta2 * 100:.4f}%",
                      f"{c.beta3 * 100:.4f}%", f"{c.tau1:.4f}", f"{c.tau2:.4f}"]}),
            hide_index=True, width="stretch")
        st.caption(f"RMSE {fit.rmse_bp:.2f} bp, largest miss {fit.max_abs_bp:.2f} bp; zero "
                   "rates continuously compounded. Read the fitted curve, not the parameters "
                   "one by one: β0 is where the curve heads far beyond the last quote, which "
                   "no quote pins down, and the humps trade off against it. The fit keeps β0 "
                   "between 0 and 15%, the other betas within ±15%, and the humps' decay "
                   "times apart (τ1 ≤ 5 ≤ τ2 ≤ 30 years).")
    with right:
        labels = [t.label for t in quotes.tenors]
        bars = go.Figure(go.Bar(x=labels, y=list(fit.residuals_bp), marker_color=colors[0],
                                hovertemplate="%{x}: %{y:+.2f} bp<extra></extra>"))
        bars.update_layout(height=280, margin=dict(t=30, b=10, l=10, r=10),
                           title=dict(text="NSS fitted minus quoted par yield", font_size=14),
                           yaxis_title="bp", bargap=0.35)
        bars.update_traces(marker_cornerradius=4)
        st.plotly_chart(bars, width="stretch")

# ---------------------------------------------------------------------------------------------
with tab_history:
    st.caption(f"Daily history in {snap.name}. The dotted line marks the curve date.")
    shown = {"SOFR": SOFR, "2Y": "DGS2", "10Y": "DGS10", "30Y": "DGS30"}
    pick = st.columns(len(shown))
    fig = go.Figure()
    for (label, series), color, col in zip(shown.items(), colors, pick):
        if col.checkbox(label, value=label != "SOFR", key=f"mc_hist_{label}"):
            history = snap.history(series)
            fig.add_scatter(x=[d for d, _ in history], y=[float(v) for _, v in history],
                            name=label, line=dict(color=color, width=2),
                            hovertemplate="%{y:.2f}%<extra>" + label + "</extra>")
    fig.add_vline(x=quotes.as_of, line=dict(width=1, dash="dot", color="gray"))
    st.plotly_chart(layout(fig, "Yield (%)", x_title="", height=360), width="stretch")
    two, ten = dict(snap.history("DGS2")), dict(snap.history("DGS10"))
    days = [d for d in ten if d in two]
    slope = go.Figure(go.Scatter(x=days, y=[float(ten[d] - two[d]) * 100 for d in days],
                                 line=dict(color=colors[0], width=2),
                                 hovertemplate="%{y:+.0f} bp<extra></extra>"))
    slope.add_hline(y=0, line=dict(width=1, color="gray"))
    slope.update_layout(height=260, margin=dict(t=30, b=10, l=10, r=10), hovermode="x",
                        title=dict(text="2s10s slope (10Y minus 2Y)", font_size=14),
                        yaxis_title="bp")
    st.plotly_chart(slope, width="stretch")

# ---------------------------------------------------------------------------------------------
with tab_bond:
    choice = choose_bond(valuation_date)
    ts = choice.termsheet
    st.subheader(ts.description or ts.id)
    if ts.type is InstrumentType.FRN:
        st.info("Floating-rate notes are priced by discount margin: see the Pricer page, which "
                "projects the coupons with SOFR from this snapshot.")
        st.stop()
    settle = settlement_date(ts, valuation_date)
    try:
        bond = curve_bond(ts, settle)
    except PricingError as err:
        pricing_error(err)
        st.stop()
    model_clean = round(bond.clean(curve), 6)

    # The price you type is kept when the interpolation changes; until you type one, it
    # follows the curve's own price (so the Z-spread starts at zero for every method).
    price_key = f"mc_px_{ts.id}_{settle}_{quotes.as_of}"
    if st.session_state.get(price_key) in (None, st.session_state.get(f"{price_key}_curve")):
        st.session_state[price_key] = model_clean
    st.session_state[f"{price_key}_curve"] = model_clean
    c1, c2 = st.columns([1, 2])
    clean = c1.number_input("Market clean price (per 100)", step=0.03125, format="%.6f",
                            min_value=1.0, max_value=500.0, key=price_key)
    c1.caption(f"Settles {settle:%d %b %Y}. The default is the curve's own price, so the "
               "Z-spread starts at zero: enter a dealer quote to see the bond's spread. It is "
               "kept if you change the interpolation.")
    with c2.expander("Swap rates for the I-spread (FRED has none)"):
        swap_tenors = ["1Y", "2Y", "3Y", "5Y", "7Y", "10Y", "20Y", "30Y"]
        edited = st.data_editor(
            pd.DataFrame({"Tenor": swap_tenors, "Swap rate (%)": [None] * len(swap_tenors)}),
            hide_index=True, disabled=["Tenor"], key="mc_swaps", width="stretch",
            column_config={"Swap rate (%)": st.column_config.NumberColumn(format="%.4f")})
        filled = edited.dropna()
        swaps = None
        if len(filled) >= 2:
            years = {label: Fraction(int(label[:-1])) for label in swap_tenors}
            swaps = CurveQuotes(quotes.as_of,
                                tuple(Tenor("", r.Tenor, years[r.Tenor])
                                      for r in filled.itertuples()),
                                tuple(Decimal(str(v)) / 100 for v in filled["Swap rate (%)"]))
        st.caption("Enter at least two rates; they are interpolated linearly at the bond's "
                   "maturity.")

    try:
        s = spreads(bond, curve, quotes, clean, swaps)
        with st.spinner("Rebootstrapping the curve for each key rate…"):
            risk = risk_for(snap.name, quotes.as_of, method.value, ts.to_yaml(), settle,
                            float(s.z_spread), ts)
    except (PricingError, ValueError) as err:
        pricing_error(err)
        st.stop()

    r1 = st.columns(3)
    r1[0].metric("Curve price (clean)", f"{s.model_clean:.6f}",
                 help="Discounted on the curve with no spread.")
    r1[1].metric("Yield (street)", pct(s.yield_, 4))
    r1[2].metric("Z-spread", bp(s.z_spread, 2), help="Constant spread over the zero curve "
                 "(continuously compounded) that reprices the bond.")
    r2 = st.columns(3)
    r2[0].metric("G-spread", bp(s.g_spread, 2), help=f"Yield minus the Treasury par yield "
                 f"interpolated at {s.years:.2f} years ({pct(s.benchmark_yield, 4)}).")
    r2[1].metric("I-spread", bp(s.i_spread, 2),
                 help="Yield minus the interpolated swap rate" +
                      (f" ({pct(s.swap_rate, 4)})." if s.swap_rate is not None
                       else ": enter swap rates above."))
    r2[2].metric(f"Twist duration ({risk.twist_pivots[0]}–{risk.twist_pivots[1]})",
                 f"{risk.twist_duration:+.4f}",
                 help=f"Minus the % price change per unit of steepening (short end down, long end "
                      f"up, {risk.twist * 1e4:.0f} bp in all). Positive: the bond loses when "
                      "the curve steepens.")
    r3 = st.columns(3)
    r3[0].metric("Effective duration", f"{risk.effective_duration:.4f}",
                 help=f"Every quote shifted ±{risk.shift * 1e4:.0f} bp, curve rebootstrapped, "
                      "Z-spread held.")
    r3[1].metric("Effective convexity", f"{risk.effective_convexity:.3f}")
    r3[2].metric("Sum of key-rate durations", f"{risk.key_rate_total:.4f}")

    krd = go.Figure(go.Bar(
        x=[k.label for k in risk.key_rates], y=[k.duration for k in risk.key_rates],
        marker_color=colors[0], marker_cornerradius=4,
        customdata=[k.kr01 for k in risk.key_rates],
        hovertemplate="%{x}: %{y:.4f}<br>KR01 %{customdata:.6f} per 100<extra></extra>"))
    krd.update_layout(height=320, margin=dict(t=30, b=10, l=10, r=10), bargap=0.35,
                      title=dict(text="Key-rate durations (1 bp bump of each quote)",
                                 font_size=14), yaxis_title="Duration")
    st.plotly_chart(krd, width="stretch")
    st.caption("Each FRED quote is bumped ±1 bp on its own and the curve rebootstrapped with "
               f"the {method.value.lower()} interpolation; the bond is repriced at its "
               "Z-spread. For a local interpolation the key-rate durations add up to the "
               "effective duration.")
