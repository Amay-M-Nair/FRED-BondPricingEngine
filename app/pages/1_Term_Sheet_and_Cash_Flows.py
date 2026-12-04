"""Term Sheet & Cash Flows: load, edit or build a term sheet and see its schedule and cash flows."""

import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from bondengine.cashflows import accrual_fraction, build_cashflows
from bondengine.conventions import (
    CALENDARS,
    BusinessDayConvention,
    DayCount,
    Frequency,
    day_count_days,
    get_calendar,
)
from bondengine.instruments import InstrumentType, TermSheetError, parse_termsheet
from bondengine.instruments import termsheet_from_dict
from bondengine.schedule import StubType
from ui import setup_page, sidebar

setup_page("Term Sheet & Cash Flows", icon=":material/receipt_long:")
valuation_date = sidebar()

st.title("Term Sheet & Cash Flows")
st.caption(
    "Build a term sheet with the form, or upload and edit a YAML one. The engine "
    "generates the coupon schedule, applies the calendar and business-day rules, and computes "
    "each period's day-count fraction and cash flow exactly."
)


# ---------------------------------------------------------------------------------------------
# Choose the term sheet


source = st.segmented_control("Source", ["Form", "Upload YAML"], default="Form",
                              key="ts_source") or "Form"
yaml_text: str | None = None
form_data: dict | None = None

if source == "Upload YAML":
    uploaded = st.file_uploader("Term sheet (.yaml)", type=["yaml", "yml"])
    if uploaded is None:
        st.info("Upload a YAML term sheet. To see the format, build one with the form and "
                "download it.")
        st.stop()
    yaml_text = uploaded.getvalue().decode("utf-8")
else:
    with st.form("termsheet_form"):
        c1, c2, c3 = st.columns(3)
        kind = c1.selectbox("Type", list(InstrumentType), format_func=lambda t: t.label)
        ident = c2.text_input("Identifier", "MY-BOND")
        currency = c3.text_input("Currency", "USD")
        c1, c2, c3 = st.columns(3)
        dated = c1.date_input("Dated date", date(2025, 3, 10), min_value=date(1950, 1, 1),
                              max_value=date(2150, 12, 31))
        maturity = c2.date_input("Maturity date", date(2032, 6, 15), min_value=date(1950, 1, 1),
                                 max_value=date(2150, 12, 31))
        face = c3.number_input("Face value", min_value=1.0, value=100.0, step=100.0)
        c1, c2, c3 = st.columns(3)
        coupon_pct = c1.number_input("Coupon (% a year)", min_value=0.0, max_value=99.0,
                                     value=5.0, step=0.125, format="%.4f")
        coupon_freqs = [f for f in Frequency if f is not Frequency.ONCE]
        frequency = c2.selectbox("Frequency", coupon_freqs, index=1, format_func=lambda f: f.label)
        day_count = c3.selectbox("Day count", list(DayCount), format_func=lambda d: d.value)
        c1, c2, c3 = st.columns(3)
        calendar = c1.selectbox("Calendar", list(CALENDARS))
        accrual_adj = c2.selectbox("Accrual date adjustment", list(BusinessDayConvention),
                                   index=3, format_func=lambda c: c.value)
        payment_adj = c3.selectbox("Payment date adjustment", list(BusinessDayConvention),
                                   format_func=lambda c: c.value)
        c1, c2, c3 = st.columns(3)
        stub = c1.selectbox("Stub", list(StubType), format_func=lambda s: s.value.capitalize())
        eom = c2.toggle("End-of-month rule", value=False,
                        help="If the anchor date is a month-end, every coupon date is a month-end.")
        ex_days = c3.number_input("Ex-coupon business days", min_value=0, max_value=30, value=0)
        c1, c2, c3 = st.columns(3)
        use_first = c1.toggle("Explicit first coupon date")
        first = c1.date_input("First coupon date", date(2025, 12, 15), disabled=not use_first)
        use_pen = c2.toggle("Explicit penultimate coupon date")
        pen = c2.date_input("Penultimate coupon date", date(2031, 12, 15), disabled=not use_pen)
        spread = c3.number_input("FRN spread over SOFR (bp)", value=45.0, step=5.0,
                                 help="Used only for floating-rate notes.")
        st.form_submit_button("Build term sheet", type="primary")
    form_data = {
        "id": ident, "type": kind.value, "currency": currency, "dated_date": dated,
        "maturity_date": maturity, "face_value": str(face), "day_count": day_count.value,
        "calendar": calendar, "accrual_adjustment": accrual_adj.value,
        "payment_adjustment": payment_adj.value, "end_of_month": eom, "stub": stub.value,
        "ex_coupon_days": int(ex_days),
    }
    if kind is InstrumentType.ZERO:
        form_data["frequency"] = "once"
    else:
        form_data["frequency"] = frequency.name.lower()
        if use_first:
            form_data["first_coupon_date"] = first
        if use_pen:
            form_data["penultimate_coupon_date"] = pen
    if kind in (InstrumentType.FIXED, InstrumentType.AMORTIZING):
        form_data["coupon_rate"] = f"{coupon_pct}%"
    if kind is InstrumentType.FRN:
        form_data["floating"] = {"index": "SOFR", "spread_bp": spread}
    if kind is InstrumentType.AMORTIZING:
        st.info("Amortizing bonds need a repayment list (`amortization: [{date, amount}, ...]`); "
                "upload a YAML term sheet instead.")
        st.stop()

if yaml_text is not None:
    with st.expander("Term sheet YAML (editable)", expanded=True):
        yaml_text = st.text_area("YAML", yaml_text, height=360, label_visibility="collapsed",
                                 key=f"yaml_{uploaded.name}")

try:
    ts = parse_termsheet(yaml_text) if yaml_text is not None else termsheet_from_dict(form_data)
    table = build_cashflows(ts)
except TermSheetError as err:
    st.error("The term sheet has problems:\n\n" + "\n".join(f"- {p}" for p in err.problems))
    st.stop()
except ValueError as err:
    st.error(str(err))
    st.stop()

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
