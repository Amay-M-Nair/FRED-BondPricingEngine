"""Term Sheet & Cash Flows: load, edit or build a term sheet and see its schedule and cash flows."""

import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from picker import choose_bond
from ui import setup_page, sidebar

from bondengine.cashflows import accrual_fraction, build_cashflows
from bondengine.conventions import DayCount, Frequency, day_count_days, get_calendar
from bondengine.instruments import InstrumentType

setup_page("Term Sheet & Cash Flows", icon=":material/receipt_long:")
valuation_date = sidebar()

st.title("Term Sheet & Cash Flows")
st.caption(
    "Pick a US Treasury, build a bond with the form, or upload a YAML term sheet. The engine "
    "generates the coupon schedule, applies the calendar and business-day rules, and computes "
    "each period's day-count fraction and cash flow exactly."
)


choice = choose_bond(valuation_date)
ts = choice.termsheet
table = build_cashflows(ts)
schedule = table.schedule
cal = get_calendar(ts.calendar)

# ---------------------------------------------------------------------------------------------
# Summary

st.subheader(ts.description or ts.id)
st.caption(f"{ts.type.label} · {ts.id} · {ts.currency} · valuation date {valuation_date:%d %b %Y}")

remaining = table.remaining(valuation_date)
coupon_text = ("SOFR + " + f"{ts.floating.spread_bp.normalize():f} bp") if ts.is_floating \
    else f"{(ts.coupon_rate * 100).normalize():f}%"
m1, m2, m3 = st.columns(3)
m1.metric("Coupon", coupon_text if ts.type is not InstrumentType.ZERO else "None")
m2.metric("Frequency", ts.frequency.label.split(" ")[0])
m3.metric("Stub", schedule.stub_description.capitalize())
m4, m5, m6 = st.columns(3)
m4.metric("Periods", len(table))
m5.metric("Payments left", len(remaining))
m6.metric("Next payment", f"{remaining[0].payment_date:%d %b %Y}" if remaining else "Matured")

if not ts.end_of_month:
    eom_text = "off"
elif schedule.end_of_month:
    eom_text = "on (coupon dates are month-ends)"
else:
    eom_text = "on, but no effect: the anchor date is not a month-end"
c1, c2 = st.columns(2)
c1.markdown(
    f"**Day count:** {ts.day_count.value}  \n{ts.day_count.description}\n\n"
    f"**Calendar:** {cal.name}"
)
c2.markdown(
    f"**Accrual dates:** {ts.accrual_adjustment.value} · **Payment dates:** "
    f"{ts.payment_adjustment.value}  \n{ts.payment_adjustment.description}\n\n"
    f"**End-of-month rule:** {eom_text}"
    + (f" · **Ex-coupon:** {ts.ex_coupon_days} business days" if ts.ex_coupon_days else "")
)
st.download_button("Download term sheet (YAML)", ts.to_yaml(), file_name=f"{ts.id}.yaml",
                   mime="text/yaml", icon=":material/download:")

tab_flows, tab_schedule, tab_daycount = st.tabs(
    ["Cash flows", "Schedule & adjustments", "Day-count comparison"])

# ---------------------------------------------------------------------------------------------
# Cash flows

with tab_flows:
    df = table.to_frame()
    df["status"] = ["Paid" if f.payment_date <= valuation_date else "Due" for f in table]
    df["fraction"] = [f"{f.year_fraction.numerator}/{f.year_fraction.denominator}"
                      if f.year_fraction.denominator != 1 else str(f.year_fraction.numerator)
                      for f in table]

    dark = getattr(getattr(st.context, "theme", None), "type", "light") == "dark"
    coupon_color, principal_color = ("#338ced", "#e76624") if dark else ("#257de0", "#f47230")
    show_principal = st.toggle(
        "Include principal repayments in the chart",
        value=ts.type in (InstrumentType.ZERO, InstrumentType.AMORTIZING),
        help="At maturity the principal dwarfs a single coupon, so it is off by default for "
             "bullet bonds.")
    fig = go.Figure()
    if df["coupon"].notna().any():
        fig.add_bar(x=df["payment_date"], y=df["coupon"], name="Coupon",
                    marker_color=coupon_color,
                    hovertemplate="%{x|%d %b %Y}<br>Coupon %{y:,.6f}<extra></extra>")
    if show_principal:
        fig.add_bar(x=df["payment_date"], y=df["principal"], name="Principal",
                    marker_color=principal_color,
                    hovertemplate="%{x|%d %b %Y}<br>Principal %{y:,.2f}<extra></extra>")
    fig.add_vline(x=pd.Timestamp(valuation_date).value / 1e6, line_width=1, line_dash="dot",
                  line_color="#888888")
    fig.add_annotation(x=pd.Timestamp(valuation_date).value / 1e6, y=1, yref="paper",
                       text="Valuation date", showarrow=False, xanchor="left", yanchor="bottom",
                       font=dict(size=11))
    fig.update_layout(barmode="stack", bargap=0.35, height=360, margin=dict(t=30, b=10, l=10, r=10),
                      legend=dict(orientation="h", yanchor="bottom", y=1.04, x=0,
                                  traceorder="normal"),
                      yaxis_title=f"Amount ({ts.currency})", hovermode="closest")
    if ts.is_floating:
        st.info("Coupon amounts of a floating-rate note depend on SOFR fixings, which come with "
                "market data in Phase 3. The periods, fractions and principal are shown now.")
    st.plotly_chart(fig, width="stretch")

    columns = ["period", "status", "accrual_start", "accrual_end", "payment_date",
               "ex_coupon_date", "regular", "accrual_days", "fraction", "year_fraction",
               "notional", "coupon", "principal", "total"]
    if not ts.ex_coupon_days:
        columns.remove("ex_coupon_date")
    st.dataframe(
        df[columns],
        hide_index=True,
        width="stretch",
        column_config={
            "period": st.column_config.NumberColumn("#", width="small"),
            "status": st.column_config.TextColumn("Status", width="small"),
            "accrual_start": st.column_config.DateColumn("Accrual start", format="YYYY-MM-DD"),
            "accrual_end": st.column_config.DateColumn("Accrual end", format="YYYY-MM-DD"),
            "payment_date": st.column_config.DateColumn("Payment", format="YYYY-MM-DD"),
            "ex_coupon_date": st.column_config.DateColumn("Ex-coupon", format="YYYY-MM-DD"),
            "regular": st.column_config.CheckboxColumn("Regular"),
            "accrual_days": st.column_config.NumberColumn("Days"),
            "fraction": st.column_config.TextColumn("Year fraction (exact)"),
            "year_fraction": st.column_config.NumberColumn("Year fraction", format="%.10f"),
            "notional": st.column_config.NumberColumn("Outstanding", format="%.2f"),
            "coupon": st.column_config.NumberColumn("Coupon", format="%.6f"),
            "principal": st.column_config.NumberColumn("Principal", format="%.2f"),
            "total": st.column_config.NumberColumn("Total", format="%.6f"),
        },
    )
    c1, c2 = st.columns(2)
    c1.metric("Total coupons", "—" if table.total_coupons is None
              else f"{float(table.total_coupons):,.6f}")
    c2.metric("Total principal", f"{float(table.total_principal):,.2f}")
    st.download_button("Download exact cash flows (CSV)", table.to_csv(),
                       file_name=f"{ts.id}_cashflows.csv", mime="text/csv",
                       icon=":material/download:",
                       help="Year fractions as exact ratios, amounts to 34 significant digits.")

# ---------------------------------------------------------------------------------------------
# Schedule and adjustments

with tab_schedule:
    direction = "backward from maturity" if schedule.backward else "forward from the dated date"
    if ts.frequency is Frequency.ONCE:
        st.markdown("A single period from the dated date to maturity.")
    else:
        st.markdown(f"Generated **{direction}**, anchored on **{schedule.anchor:%d %b %Y}**: "
                    f"regular coupon dates are the anchor ± whole periods of "
                    f"{ts.frequency.months} months.")
    period_days = 365.25 / max(int(ts.frequency), 1)
    rows = []
    for p, f in zip(schedule.periods, table):
        moved = f.payment_date != p.end
        reason = ""
        if moved:
            reason = cal.holiday_name(p.end) or ("weekend" if cal.is_weekend(p.end) else "")
        notional = schedule.notional_dates(p.index) if not p.regular and \
            ts.frequency is not Frequency.ONCE else ()
        rows.append({
            "#": p.index + 1,
            "Start (unadjusted)": p.start,
            "End (unadjusted)": p.end,
            "Payment": f.payment_date,
            "Moved because": f"{p.end:%a} — {reason}" if moved else "",
            "Kind": "Regular" if p.regular else (
                "Long stub" if (p.end - p.start).days > period_days else "Short stub"),
            "Notional ICMA periods": " → ".join(f"{d:%Y-%m-%d}" for d in notional),
        })
    schedule_df = pd.DataFrame(rows)
    if ts.day_count is not DayCount.ACT_ACT_ICMA:
        schedule_df = schedule_df.drop(columns="Notional ICMA periods")
    st.dataframe(schedule_df, hide_index=True, width="stretch")
    moved_count = sum(1 for r in rows if r["Moved because"])
    st.caption(f"{moved_count} of {len(rows)} payment dates were moved off a weekend or holiday "
               f"by the {ts.payment_adjustment.value} rule.")
    year = max(ts.dated_date.year, valuation_date.year)
    holidays = cal.holidays(date(year, 1, 1), date(year, 12, 31))
    with st.expander(f"{cal.name} holidays in {year}"):
        if holidays:
            st.dataframe(pd.DataFrame([{"Date": d, "Day": f"{d:%A}", "Holiday": n}
                                       for d, n in holidays]), hide_index=True)
        else:
            st.write("No holidays: only weekends are closed.")

# ---------------------------------------------------------------------------------------------
# Day-count comparison

with tab_daycount:
    st.markdown("The same accrual period under every supported day count. Fractions are exact.")
    labels = [f"{f.period}: {f.accrual_start:%d %b %Y} → {f.accrual_end:%d %b %Y}"
              + ("" if f.regular else " (stub)") for f in table]
    current = table.current_period(valuation_date)
    default = current.period - 1 if current else 0
    pick = st.selectbox("Period", range(len(labels)), index=default,
                        format_func=lambda i: labels[i])
    flow = table.flows[pick]
    out = []
    for dc in DayCount:
        variant = replace(ts, day_count=dc)
        fraction = accrual_fraction(variant, schedule, pick)
        coupon = None if flow.coupon_rate is None else \
            float(flow.notional) * float(flow.coupon_rate) * float(fraction)
        out.append({
            "Day count": dc.value,
            "Days counted": day_count_days(dc, flow.accrual_start, flow.accrual_end,
                                           termination=schedule.adjusted[-1]),
            "Year fraction (exact)": f"{fraction.numerator}/{fraction.denominator}",
            "Year fraction": float(fraction),
            "Coupon": coupon,
            "In use": "✓" if dc is ts.day_count else "",
        })
    st.dataframe(pd.DataFrame(out), hide_index=True, width="stretch", column_config={
        "Year fraction": st.column_config.NumberColumn(format="%.10f"),
        "Coupon": st.column_config.NumberColumn(format="%.6f"),
    })
    st.caption("ACT/ACT ICMA counts a regular period as exactly 1/frequency; a stub is split "
               "into notional coupon periods (see the Schedule tab).")
