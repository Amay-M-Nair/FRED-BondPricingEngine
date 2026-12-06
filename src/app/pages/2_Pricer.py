"""Pricer: price <-> yield, accrued interest, and price sensitivities for the chosen bond."""

import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from picker import choose_bond
from ui import market, pricing_error, setup_page, sidebar

from bondengine.curves.fred import MarketDataError
from bondengine.instruments import InstrumentType
from bondengine.numeric import CONTEXT
from bondengine.pricing.reference import (
    PricingError,
    YieldConvention,
    price,
    settlement_date,
    setup,
    solve_yield,
)
from bondengine.risk.sensitivity import sensitivities

YIELD_RANGE = (-10.0, 100.0)  # % a year: outside it the input is almost surely a typo
PRICE_RANGE = (1.0, 500.0)  # clean, per 100

setup_page("Pricer", icon=":material/calculate:")
valuation_date = sidebar()

st.title("Pricer")
st.caption(
    "Exact Decimal pricing (34 significant digits): clean and dirty price, accrued interest, "
    "yield, and the price's sensitivity to the yield, each computed analytically and checked "
    "by finite differences."
)

choice = choose_bond(valuation_date)
ts = choice.termsheet
floating = ts.type is InstrumentType.FRN
st.subheader(ts.description or ts.id)

# ---------------------------------------------------------------------------------------------
# Inputs

trade = valuation_date
default_settle = settlement_date(ts, trade)
c1, c2, c3 = st.columns(3)
override = c1.toggle("Set settlement date", key="px_override",
                     help=f"Default: trade date + {ts.settlement_days} business day(s) on the "
                          f"{ts.calendar} calendar.")
# A settlement date must fall within the bond's life (from the trade date and the dated date,
# before maturity): the input offers only those days.
earliest = max(trade, ts.dated_date)
latest = ts.maturity_date - timedelta(days=1)
settle = default_settle
if override and earliest > latest:
    c1.caption("No settlement date is possible: the bond matures before it could settle.")
elif override:
    settle = c1.date_input("Settlement date", value=min(max(default_settle, earliest), latest),
                           min_value=earliest, max_value=latest, key=f"px_settle_{ts.id}",
                           help=f"From {earliest:%d %b %Y} to {latest:%d %b %Y}.")
c1.caption(f"Trade date {trade:%d %b %Y} → settles {settle:%d %b %Y}")

if floating:
    conventions = [YieldConvention.DISCOUNT_MARGIN]
else:
    conventions = [YieldConvention.STREET, YieldConvention.TREASURY, YieldConvention.TRUE,
                   YieldConvention.COMPOUNDED]
convention = c2.selectbox("Yield convention", conventions, format_func=lambda c: c.value,
                          key=f"px_conv_{floating}")
c2.caption(convention.description)
mode = c3.segmented_control("Solve for", ["Price", "Yield"], default="Price",
                            key="px_mode") or "Price"

index_rate = None
if floating:
    try:
        sofr_day, sofr = market().sofr(valuation_date)
        sofr_default, sofr_note = float(sofr * 100), (
            f"Default: the SOFR fixing of {sofr_day:%d %b %Y} from FRED "
            f"({market().name}).")
    except MarketDataError:
        sofr_day, sofr_default, sofr_note = None, None, "SOFR is published from 3 April 2018."
    index_pct = st.number_input(
        "Assumed SOFR (% a year)", value=sofr_default, step=0.01, format="%.4f",
        min_value=-5.0, max_value=50.0,
        key=f"px_index_{sofr_day}",
        help="Projected flat for every future period. " + sofr_note)
    st.caption(sofr_note)
    if index_pct is None:
        st.info("Enter the SOFR level to project the floating coupons with.")
        st.stop()
    index_rate = Decimal(str(index_pct)) / 100

auction = choice.auction
if floating:
    default_yield = float(ts.floating.spread_bp) / 100
elif auction is not None:
    default_yield = float(auction.high_yield * 100)
else:
    default_yield = float(ts.coupon_rate * 100)
default_price = float(auction.high_price) if auction is not None else 100.0

label = "Discount margin (%)" if floating else "Yield (% a year)"
if mode == "Price":
    y_pct = st.number_input(label, value=default_yield, step=0.01, format="%.4f",
                            min_value=YIELD_RANGE[0], max_value=YIELD_RANGE[1],
                            key=f"px_y_{ts.id}_{convention}",
                            help=f"From {YIELD_RANGE[0]:g}% to {YIELD_RANGE[1]:g}%.")
    if auction is not None and not floating:
        st.caption(f"Default: the last auction's high yield ({auction.auction_date:%d %b %Y}).")
else:
    clean_in = st.number_input("Clean price (per 100)", value=default_price, step=0.03125,
                               format="%.6f", min_value=PRICE_RANGE[0],
                               max_value=PRICE_RANGE[1], key=f"px_p_{ts.id}",
                               help="Per 100 of face, without accrued interest; from "
                                    f"{PRICE_RANGE[0]:g} to {PRICE_RANGE[1]:g}.")

try:
    s = setup(ts, settle, convention, index_rate=index_rate)
    if mode == "Price":
        y = Decimal(str(y_pct)) / 100
    else:
        y = solve_yield(s, CONTEXT.add(Decimal(str(clean_in)), s.accrued))
    bp = price(s, y)
    sens = sensitivities(bp)
except PricingError as err:
    pricing_error(err)
    st.stop()
if mode == "Yield" and not YIELD_RANGE[0] / 100 <= y <= YIELD_RANGE[1] / 100:
    st.warning(f"A clean price of {clean_in:,.6f} implies a yield of {float(y) * 100:,.2f}%: "
               "check that it is a clean price per 100 of face.")

# ---------------------------------------------------------------------------------------------
# Results


def fmt(x: Decimal | None, digits: int = 6) -> str:
    return "—" if x is None else f"{x:,.{digits}f}"


a, fd = sens.analytic, sens.finite_difference
r1 = st.columns(3)
r1[0].metric("Clean price", fmt(bp.clean))
r1[1].metric("Dirty price", fmt(bp.dirty))
r1[2].metric("Accrued interest", fmt(bp.accrued),
             help=f"{s.accrued_days} days" + (" · ex-coupon: negative" if s.ex_coupon else ""))
r2 = st.columns(3)
r2[0].metric("Discount margin" if floating else "Yield", f"{bp.yield_ * 100:.6f}%")
r2[1].metric("Spread duration" if floating else "Modified duration",
             fmt(a.modified_duration, 4))
r2[2].metric("Convexity", fmt(a.convexity, 4))
r3 = st.columns(3)
r3[0].metric("Macaulay duration (years)", fmt(a.macaulay_duration, 4))
r3[1].metric("DV01 (per 100)", fmt(a.dv01, 6))
if s.ex_coupon:
    st.info("Settlement is in the ex-coupon period: the next coupon goes to the seller, so "
            "accrued interest is negative.")
if not floating:
    st.markdown(
        f"**Price elasticity** with respect to (1 + y/{s.frequency}): "
        f"**{fmt(a.price_elasticity, 4)}**"
        f": a 1% rise in (1 + y/{s.frequency}) changes the price by about "
        f"{fmt(a.price_elasticity, 2)}%. Under compounding this is minus the Macaulay duration "
        f"in coupon periods ({fmt(a.macaulay_duration * s.frequency, 4)})."
    )

tab_curve, tab_check, tab_flows = st.tabs(
    ["Price–yield curve", "Analytic vs finite difference", "Discounted cash flows"])

with tab_curve:
    low = max(bp.yield_ - Decimal("0.03"), Decimal("-0.02"))
    grid = [low + Decimal(i) * (bp.yield_ + Decimal("0.03") - low) / 60 for i in range(61)]
    exact = [float(s.dirty_price(g)) for g in grid]
    p0, d, cx = bp.dirty, a.modified_duration, a.convexity
    dur = [float(p0 * (1 - d * (g - bp.yield_))) for g in grid]
    both = [float(p0 * (1 - d * (g - bp.yield_) + cx * (g - bp.yield_) ** 2 / 2)) for g in grid]
    xs = [float(g * 100) for g in grid]
    dark = getattr(getattr(st.context, "theme", None), "type", "light") == "dark"
    colors = ("#338ced", "#e76624", "#00a888") if dark else ("#257de0", "#f47230", "#00b894")
    fig = go.Figure()
    fig.add_scatter(x=xs, y=exact, name="Exact price", line=dict(color=colors[0], width=2),
                    hovertemplate="%{x:.2f}%: %{y:.4f}<extra>Exact</extra>")
    fig.add_scatter(x=xs, y=dur, name="Duration only", line=dict(color=colors[1], width=2,
                                                                 dash="dash"),
                    hovertemplate="%{x:.2f}%: %{y:.4f}<extra>Duration</extra>")
    fig.add_scatter(x=xs, y=both, name="Duration + convexity",
                    line=dict(color=colors[2], width=2, dash="dot"),
                    hovertemplate="%{x:.2f}%: %{y:.4f}<extra>Duration + convexity</extra>")
    fig.add_scatter(x=[float(bp.yield_ * 100)], y=[float(bp.dirty)], mode="markers",
                    name="Current", marker=dict(size=9, color=colors[0],
                                                line=dict(width=2, color="white")),
                    showlegend=False, hovertemplate="%{x:.4f}%: %{y:.6f}<extra>Current</extra>")
    fig.update_layout(height=380, margin=dict(t=30, b=10, l=10, r=10), hovermode="x unified",
                      xaxis_title=("Discount margin" if floating else "Yield") + " (%)",
                      yaxis_title="Dirty price (per 100)",
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0))
    st.plotly_chart(fig, width="stretch")
    st.caption("The tangent line (duration) understates the price away from the current yield; "
               "adding convexity closes most of the gap.")

with tab_check:
    rows = []
    for name, attr, digits in (("Modified duration", "modified_duration", 12),
                               ("Convexity", "convexity", 10), ("DV01", "dv01", 14),
                               ("Price elasticity", "price_elasticity", 12)):
        x, z = getattr(a, attr), getattr(fd, attr)
        if x is None:
            continue
        rows.append({"Measure": name, "Analytic": f"{x:.{digits}f}",
                     "Finite difference": f"{z:.{digits}f}",
                     "Relative difference": f"{float(abs(x - z) / max(abs(x), Decimal(1))):.1e}"})
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.caption(f"Finite differences reprice the bond at the yield ± {sens.step:.0e} with the same "
               "34-digit arithmetic.")

with tab_flows:
    st.dataframe(pd.DataFrame([{
        "Payment": f.payment_date, "Scheduled": f.scheduled_date,
        "Periods (t)": float(f.periods), "Coupon": float(f.coupon),
        "Principal": float(f.principal), "Discount factor": float(f.discount_factor),
        "PV (per 100)": float(f.present_value)} for f in bp.flows]),
        hide_index=True, width="stretch", column_config={
            "Periods (t)": st.column_config.NumberColumn(format="%.6f"),
            "Coupon": st.column_config.NumberColumn(format="%.6f"),
            "Principal": st.column_config.NumberColumn(format="%.2f"),
            "Discount factor": st.column_config.NumberColumn(format="%.10f"),
            "PV (per 100)": st.column_config.NumberColumn(format="%.6f"),
        })
    st.caption(f"Sum of present values = dirty price {fmt(bp.dirty, 10)}.")
