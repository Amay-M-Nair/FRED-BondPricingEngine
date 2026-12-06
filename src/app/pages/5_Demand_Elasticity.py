"""Demand Elasticity: how much demand at US Treasury auctions responds to price."""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from ui import load_market, market, series_colors, setup_page, sidebar

from bondengine.demand.data import TENORS, load_auctions, snapshot_paths
from bondengine.demand.model import ALL, Results, build_dataset, estimate_all

MIN_AUCTIONS = 60  # fewer cannot support the regressions (tenor and year effects)

setup_page("Demand Elasticity", icon=":material/trending_down:")
valuation_date = sidebar()
snap = market()
colors = series_colors()

st.title("Demand Elasticity")
st.caption(
    "How strongly demand at US Treasury auctions responds to price, from every fixed-coupon "
    "note and bond auction from 2012 to the valuation date (fiscaldata.treasury.gov), priced "
    "exactly by the engine and joined to the FRED Treasury curve."
)


@st.cache_resource(show_spinner=False)
def dataset(auction_file: str, market_name: str) -> pd.DataFrame:
    path = next(p for p in snapshot_paths() if p.name == auction_file)
    return build_dataset(load_auctions(path), load_market(market_name))


@st.cache_resource(show_spinner=False, max_entries=8)
def analysis(auction_file: str, market_name: str, cutoff: date
             ) -> tuple[pd.DataFrame, Results | None]:
    """The auctions held by `cutoff` and the estimates from them (None if too few)."""
    df = dataset(auction_file, market_name)
    df = df[df["auction_date"] <= cutoff]
    return df, (estimate_all(df) if len(df) >= MIN_AUCTIONS else None)


auction_file = snapshot_paths()[-1].name
with st.spinner("Pricing 1,100+ auctions at their high, median and market yields…"):
    df, results = analysis(auction_file, snap.name, valuation_date)
if results is None:
    st.warning(f"Only {len(df)} auctions were held by {valuation_date:%d %b %Y}; the estimates "
               f"need at least {MIN_AUCTIONS}. Pick a valuation date from 2013 on.")
    st.stop()
if df["auction_date"].max() < valuation_date.replace(year=valuation_date.year - 1):
    st.info(f"The auction snapshot ends {df['auction_date'].max():%d %b %Y}.")

pooled = results.schedules[0]
m = st.columns(3)
m[0].metric("Auctions", f"{len(df):,}",
            help=f"{df['auction_date'].min():%b %Y} to {df['auction_date'].max():%b %Y}, "
                 f"from {auction_file}")
m[1].metric("Demand per bp of yield", f"{pooled.semi_elasticity.value:.1f}%",
            help="Geometric mean over all auctions: the percentage more demand in an "
                 "auction's bid schedule for each basis point of yield.")
m[2].metric("Price elasticity", f"−{pooled.elasticity.value:,.0f}",
            help="Geometric mean of d ln Q / d ln P over all auctions. It is large because "
                 "Treasury prices move little per basis point: see by tenor.")

tab_tenor, tab_drivers, tab_explore, tab_market, tab_method = st.tabs(
    ["By tenor", "What moves it", "Auction explorer", "Against the market", "Method & caveats"])

# ---------------------------------------------------------------------------------------------
with tab_tenor:
    st.markdown(
        "Each auction publishes two points on its own demand schedule: half the accepted "
        "amount was bid at or below the **median yield**, all of it at or below the **high "
        "(clearing) yield**. Between them, demand grows by ln 2 as the yield rises from "
        "median to high, which gives a slope for every auction.")
    schedules = [s for s in results.schedules if s.sample != ALL]
    labels = [s.sample.replace("-Year", "Y") for s in schedules]

    def whiskers(values, lows, highs, title, y_title, fmt):
        fig = go.Figure(go.Scatter(
            x=labels, y=values, mode="markers",
            marker=dict(size=10, color=colors[0], line=dict(width=2, color="white")),
            error_y=dict(type="data", symmetric=False, array=np.subtract(highs, values),
                         arrayminus=np.subtract(values, lows), color=colors[0], thickness=2,
                         width=6),
            customdata=np.column_stack([lows, highs]),
            hovertemplate="%{x}: %{y:" + fmt + "}<br>95% CI %{customdata[0]:" + fmt +
                          "} to %{customdata[1]:" + fmt + "}<extra></extra>"))
        fig.update_layout(height=320, margin=dict(t=40, b=10, l=10, r=10), yaxis_title=y_title,
                          title=dict(text=title, font_size=14), xaxis_title="Tenor")
        return fig

    left, right = st.columns(2)
    left.plotly_chart(whiskers(
        [s.semi_elasticity.value for s in schedules], [s.semi_elasticity.low for s in schedules],
        [s.semi_elasticity.high for s in schedules],
        "Demand per basis point of yield", "% more demand per bp", ".1f"), width="stretch")
    right.plotly_chart(whiskers(
        [s.elasticity.value for s in schedules], [s.elasticity.low for s in schedules],
        [s.elasticity.high for s in schedules],
        "Price elasticity of demand (magnitude)", "|d ln Q / d ln P|", ",.0f"), width="stretch")
    if schedules:
        most = max(schedules, key=lambda s: s.semi_elasticity.value)
        least = min(schedules, key=lambda s: s.semi_elasticity.value)
        st.caption(
            f"Geometric means with 95% confidence intervals, over tenors with at least 40 "
            f"auctions by the valuation date. In yield terms demand is most sensitive for "
            f"{most.sample.lower()} securities ({most.semi_elasticity.value:.0f}% more per basis "
            f"point) and least for {least.sample.lower()} ones "
            f"({least.semi_elasticity.value:.0f}%). In price terms the elasticity falls steeply "
            "with maturity: a basis point moves a short note's price far less than a long "
            "bond's, so the same demand response is a much larger elasticity per unit of "
            "price.")
    else:
        st.caption("No tenor has 40 auctions by the valuation date yet: see the pooled "
                   "estimate in the table.")
    st.dataframe(pd.DataFrame({
        "Sample": [s.sample for s in results.schedules],
        "Auctions": [s.n for s in results.schedules],
        "Median high − median yield (bp)": [s.high_minus_median_bp for s in results.schedules],
        "% demand per bp": [s.semi_elasticity.value for s in results.schedules],
        "95% CI (per bp)": [f"{s.semi_elasticity.low:.1f} to {s.semi_elasticity.high:.1f}"
                            for s in results.schedules],
        "Price elasticity": [-s.elasticity.value for s in results.schedules],
        "95% CI (price)": [f"−{s.elasticity.high:,.0f} to −{s.elasticity.low:,.0f}"
                           for s in results.schedules],
    }), hide_index=True, width="stretch", column_config={
        "Median high − median yield (bp)": st.column_config.NumberColumn(format="%.1f"),
        "% demand per bp": st.column_config.NumberColumn(format="%.1f"),
        "Price elasticity": st.column_config.NumberColumn(format="%.0f")})

# ---------------------------------------------------------------------------------------------
with tab_drivers:
    st.markdown(
        "A regression of each auction's sensitivity (ln of % demand per bp) on market "
        "conditions, with tenor and year fixed effects and robust (HC1) standard errors. Each "
        "row is the % change in demand's sensitivity to yield for the change shown.")
    d = results.drivers
    rows = [("Volatility +1 bp a day", "volatility_bp", 1.0),
            ("Auction 10% larger", "log_offering", float(np.log(1.1))),
            ("Rates +1 percentage point", "market_yield_pct", 1.0),
            ("Reopening (vs new issue)", "reopening", 1.0)]
    effects = []
    for label, name, scale in rows:
        c, _, lo, hi, p = d.get(name)
        effects.append({"Change": label, "Effect (%)": (np.exp(c * scale) - 1) * 100,
                        "Low": (np.exp(lo * scale) - 1) * 100,
                        "High": (np.exp(hi * scale) - 1) * 100, "p-value": p})
    eff = pd.DataFrame(effects)
    fig = go.Figure(go.Scatter(
        x=eff["Effect (%)"], y=eff["Change"], mode="markers",
        marker=dict(size=10, color=colors[0], line=dict(width=2, color="white")),
        error_x=dict(type="data", symmetric=False, array=eff["High"] - eff["Effect (%)"],
                     arrayminus=eff["Effect (%)"] - eff["Low"], color=colors[0], thickness=2,
                     width=6),
        hovertemplate="%{y}: %{x:+.1f}%<extra></extra>"))
    fig.add_vline(x=0, line=dict(width=1, color="gray"))
    fig.update_layout(height=300, margin=dict(t=20, b=10, l=10, r=10),
                      xaxis_title="Change in demand's sensitivity to yield (%), 95% CI",
                      yaxis=dict(autorange="reversed"))
    st.plotly_chart(fig, width="stretch")
    st.dataframe(eff, hide_index=True, width="stretch", column_config={
        "Effect (%)": st.column_config.NumberColumn(format="%+.1f"),
        "Low": st.column_config.NumberColumn("95% CI low", format="%+.1f"),
        "High": st.column_config.NumberColumn("95% CI high", format="%+.1f"),
        "p-value": st.column_config.NumberColumn(format="%.4f")})
    st.caption(f"{d.n:,} auctions, R² {d.r2:.2f} (mostly from the tenor effects). These are "
               "associations, not causes: volatile markets, large auctions and high rates "
               "tend to come together, and the year effects absorb only slow trends.")

# ---------------------------------------------------------------------------------------------
with tab_explore:
    tenor = st.selectbox("Tenor", TENORS, index=TENORS.index("10-Year"), key="de_tenor")
    sub = df[df["tenor"] == tenor].sort_values("auction_date")
    if sub.empty:
        st.info(f"No {tenor} auctions were held between 2012 and {valuation_date:%d %b %Y}"
                + (" (Treasury brought the 20-year bond back in May 2020)."
                   if tenor == "20-Year" else ".") + " Pick a later valuation date.")
    else:
        for column, title, y_title, fmt in (
                ("semi_elasticity_pct_per_bp",
                 "Demand per basis point of yield, auction by auction",
                 "% per bp", ".1f"),
                ("bid_to_cover", "Bid-to-cover ratio (public bids)", "Ratio", ".2f")):
            fig = go.Figure(go.Scatter(
                x=sub["auction_date"], y=sub[column], mode="markers",
                marker=dict(size=8, color=colors[0], line=dict(width=1, color="white"),
                            symbol=np.where(sub["reopening"], "circle-open", "circle")),
                customdata=sub[["cusip"]].assign(r=np.where(sub["reopening"], "reopening",
                                                            "new issue")).to_numpy(),
                hovertemplate="%{x|%d %b %Y}: %{y:" + fmt + "}<br>%{customdata[0]} "
                              "(%{customdata[1]})<extra></extra>"))
            fig.update_layout(height=260, margin=dict(t=40, b=10, l=10, r=10), yaxis_title=y_title,
                              title=dict(text=f"{tenor}: {title}", font_size=14))
            st.plotly_chart(fig, width="stretch")
        st.caption("Filled: new issues; open: reopenings. Bid-to-cover is Treasury's: public bids "
                   "over the amount sold to the public (the Federal Reserve's rollovers excluded).")
        st.dataframe(pd.DataFrame({
            "Auction": sub["auction_date"], "CUSIP": sub["cusip"], "Reopening": sub["reopening"],
            "Offered ($bn)": sub["offering_bn"], "Bid ($bn)": sub["tendered_bn"],
            "Bid-to-cover": sub["bid_to_cover"], "High yield (%)": sub["high_yield"] * 100,
            "Median yield (%)": sub["median_yield"] * 100,
            "Price elasticity": sub["elasticity"], "% per bp": sub["semi_elasticity_pct_per_bp"],
            "Indirect share (%)": sub["indirect_share"] * 100,
            "Volatility (bp/day)": sub["volatility_bp"]}).iloc[::-1],
            hide_index=True, width="stretch", height=360, column_config={
                "Offered ($bn)": st.column_config.NumberColumn(format="%.1f"),
                "Bid ($bn)": st.column_config.NumberColumn(format="%.1f"),
                "Bid-to-cover": st.column_config.NumberColumn(format="%.2f"),
                "High yield (%)": st.column_config.NumberColumn(format="%.3f"),
                "Median yield (%)": st.column_config.NumberColumn(format="%.3f"),
                "Price elasticity": st.column_config.NumberColumn(format="%.0f"),
                "% per bp": st.column_config.NumberColumn(format="%.1f"),
                "Indirect share (%)": st.column_config.NumberColumn(format="%.1f"),
                "Volatility (bp/day)": st.column_config.NumberColumn(format="%.1f")})

# ---------------------------------------------------------------------------------------------
with tab_market:
    st.markdown(
        "The plan's second approach compares each auction's price with the market. The market "
        "yield is the FRED curve of the day before, interpolated at the security's maturity.")
    rows = []
    for e in results.market:
        b, _, b_lo, b_hi, b_p = e.price_slope
        c, _, c_lo, c_hi, c_p = e.naive_slope
        lo, hi = e.elasticity_ci
        rows.append({
            "Sample": e.sample, "Auctions": e.n,
            "Price change per +1% size (%)": b * 100,
            "95% CI": f"{b_lo * 100:+.3f} to {b_hi * 100:+.3f}", "p": b_p,
            "Elasticity (1/slope)": "unbounded (CI includes 0)" if not np.isfinite(lo)
            else f"{e.elasticity:,.0f} ({lo:,.0f} to {hi:,.0f})",
            "Naive slope": c, "Naive 95% CI": f"{c_lo:+.1f} to {c_hi:+.1f}",
            "Auction − market SD (bp)": e.concession_sd_bp,
            "Daily volatility (bp)": e.volatility_bp})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", column_config={
        "Price change per +1% size (%)": st.column_config.NumberColumn(format="%+.4f"),
        "p": st.column_config.NumberColumn(format="%.3f"),
        "Naive slope": st.column_config.NumberColumn(format="%+.1f"),
        "Auction − market SD (bp)": st.column_config.NumberColumn(format="%.1f"),
        "Daily volatility (bp)": st.column_config.NumberColumn(format="%.1f")})
    pooled_market = results.market[0]
    clear = [e for e in results.market if not e.price_slope[2] <= 0 <= e.price_slope[3]]
    if not clear:
        verdict = "The slope is not distinguishable from zero in any sample."
    else:
        signs = ", ".join(f"{e.sample.lower()}: {'expected' if e.price_slope[0] < 0 else 'wrong'}"
                          " sign" for e in clear)
        verdict = (f"The slope is distinguishable from zero in {len(clear)} of "
                   f"{len(results.market)} samples ({signs}).")
    st.markdown(
        f"""
- **Supply shift**: larger auctions should clear at lower prices relative to the market,
  tracing out the demand curve (Treasury sets sizes in advance). {verdict}
- **Naive**: regressing demand on relative price gives a *positive* slope (pooled
  {pooled_market.naive_slope[0]:+.1f}): when demand is strong, bids and price rise together.
  That is simultaneity, not an upward-sloping demand curve.
- **Why both are weak**: the yield gap between auction and previous close varies by
  {pooled_market.concession_sd_bp:.1f} bp, about one day's yield move
  ({pooled_market.volatility_bp:.1f} bp). The market moves between the close and the 1 pm
  auction swamp the auction's own concession of a basis point or two. A clean comparison needs
  intraday when-issued yields, which are not free.
""")

# ---------------------------------------------------------------------------------------------
with tab_method:
    st.markdown(
        f"""
**Data.** {len(df):,} completed auctions of fixed-coupon nominal Treasury notes and bonds
(2, 3, 5, 7, 10, 20 and 30 years; new issues and reopenings) from fiscaldata.treasury.gov,
saved to a dated, hash-checked snapshot. Bills, floating-rate notes and TIPS are excluded.
Demand is net of the Federal Reserve's own rollovers (SOMA), as in Treasury's bid-to-cover.
The engine reproduces every auction's published price to all six decimals.

**Bid-schedule elasticity.** With Q the accepted competitive amount, half of Q was bid at or
below the median yield and all of it at or below the high yield, so

  elasticity = ln(1/2) / (ln P(median) − ln P(high)),  % per bp = 100 × ln 2 / (high − median, bp)

with prices from the exact pricer (Treasury auction formula, settling on the issue date).
Summaries are geometric means with t intervals.

**Caveats.**
- This is the slope of the *submitted* bid schedule between two of its points, measured on
  accepted bids only. Bids above the high yield are not located.
- In a uniform-price auction bidders shade their bids strategically, so the schedule is not a
  measure of their true valuations.
- Yields are published to 0.1 bp, against typical high-median gaps of 3–7 bp.
- The drivers regression shows associations, not causes.
- The market-based estimates (previous tab) are limited by the market proxy, as explained
  there.
""")
