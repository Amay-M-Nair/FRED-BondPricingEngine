"""Choosing the bond to work on, shared by every page.

Three sources: a real US Treasury note or bond (from the auction snapshots, as known on the
valuation date), the form builder, or an uploaded YAML term sheet. The choice is remembered when you switch pages.
"""

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import streamlit as st

from bondengine.batch.portfolio import decode_text
from bondengine.cashflows import build_cashflows
from bondengine.conventions import CALENDARS, BusinessDayConvention, DayCount, Frequency
from bondengine.instruments import InstrumentType, TermSheet, TermSheetError, parse_termsheet
from bondengine.instruments import termsheet_from_dict
from bondengine.instruments.treasury import TreasuryAuction
from bondengine.instruments.universe import Outstanding, load_universe, outstanding
from bondengine.schedule import StubType

SNAPSHOTS = Path(__file__).resolve().parents[1] / "data" / "snapshots"
SOURCES = ["US Treasury", "Form", "Upload YAML"]


@dataclass(frozen=True)
class Choice:
    termsheet: TermSheet
    auction: TreasuryAuction | None  # its last auction by the valuation date, for a Treasury


def _keep(key: str, default) -> None:
    """Give a widget its value from earlier in the session (on any page), else `default`."""
    if key not in st.session_state:
        st.session_state[key] = st.session_state.get(f"_keep_{key}", default)


def _remember(*keys: str) -> None:
    for key in keys:
        if key in st.session_state:
            st.session_state[f"_keep_{key}"] = st.session_state[key]


@st.cache_resource(show_spinner=False)
def treasury_universe() -> list[dict]:
    """Every fixed-coupon note and bond auction in the (hash-checked) snapshots."""
    return load_universe(SNAPSHOTS)


@st.cache_resource(show_spinner=False, max_entries=16)
def outstanding_on(day: date) -> dict[str, Outstanding]:
    return outstanding(treasury_universe(), day)


def _treasury_choice(valuation_date: date) -> Choice:
    latest = outstanding_on(valuation_date)
    if not latest:
        st.warning("No Treasury note or bond in the snapshots is outstanding on the valuation "
                   "date.")
        st.stop()
    cusips = sorted(latest, key=lambda c: (latest[c].record["maturityDate"], c))
    labels = {c: f"{latest[c].auction.termsheet.description} · {c}" for c in cusips}
    newest_10y = max((c for c in cusips if latest[c].record["originalSecurityTerm"] == "10-Year"),
                     key=lambda c: latest[c].first_issue, default=cusips[-1])
    _keep("pick_cusip", newest_10y)
    if st.session_state["pick_cusip"] not in labels:
        st.session_state["pick_cusip"] = newest_10y
    cusip = st.selectbox("Treasury note or bond", cusips, key="pick_cusip",
                         format_func=lambda c: labels[c],
                         help="Notes and bonds already issued and not yet matured on the "
                              "valuation date.")
    o = latest[cusip]
    auction = o.auction
    st.caption(
        f"{len(latest)} Treasuries outstanding on {valuation_date:%d %b %Y}. Terms from the "
        f"auction records; its last auction by then was on "
        f"{auction.auction_date:%d %b %Y}, at a high yield of {auction.high_yield * 100:.3f}% "
        f"and a price of {auction.high_price}"
        + (f" ({o.auctions} auctions by then)." if o.auctions > 1 else ".")
    )
    return Choice(auction.termsheet, auction)


def _form_choice() -> Choice:
    defaults = {
        "f_kind": InstrumentType.FIXED, "f_id": "MY-BOND", "f_currency": "USD",
        "f_dated": date(2025, 3, 10), "f_maturity": date(2032, 6, 15), "f_face": 100.0,
        "f_coupon": 5.0, "f_frequency": Frequency.SEMIANNUAL, "f_day_count": DayCount.ACT_ACT_ICMA,
        "f_calendar": "US Government Bond", "f_accrual": BusinessDayConvention.UNADJUSTED,
        "f_payment": BusinessDayConvention.FOLLOWING, "f_stub": StubType.SHORT_FRONT,
        "f_eom": False, "f_ex": 0, "f_use_first": False, "f_first": date(2025, 12, 15),
        "f_use_pen": False, "f_pen": date(2031, 12, 15), "f_spread": 45.0,
    }
    for key, value in defaults.items():
        _keep(key, value)
    wide = dict(min_value=date(1950, 1, 1), max_value=date(2150, 12, 31))
    # Amortizing bonds need a repayment list, which the YAML upload takes.
    kinds = [t for t in InstrumentType if t is not InstrumentType.AMORTIZING]
    if st.session_state["f_kind"] not in kinds:
        st.session_state["f_kind"] = InstrumentType.FIXED
    # Outside the form, so the fields below follow the type at once.
    st.segmented_control("Type", kinds, format_func=lambda t: t.label, key="f_kind",
                         help="For an amortizing bond, upload a YAML term sheet with its "
                              "repayment schedule.")
    kind = st.session_state["f_kind"] or InstrumentType.FIXED
    coupons = kind is not InstrumentType.ZERO
    with st.form("termsheet_form"):
        c1, c2 = st.columns(2)
        c1.text_input("Identifier", key="f_id")
        c2.text_input("Currency", key="f_currency")
        c1, c2, c3 = st.columns(3)
        c1.date_input("Dated date", key="f_dated", **wide)
        c2.date_input("Maturity date", key="f_maturity", **wide)
        c3.number_input("Face value", min_value=1.0, step=100.0, key="f_face")
        c1, c2, c3 = st.columns(3)
        if kind is InstrumentType.FIXED:
            c1.number_input("Coupon (% a year)", min_value=0.0, max_value=50.0, step=0.125,
                            format="%.4f", key="f_coupon")
        elif kind is InstrumentType.FRN:
            c1.number_input("Spread over SOFR (bp)", min_value=-500.0, max_value=5000.0,
                            step=5.0, key="f_spread")
        else:
            c1.caption("A zero-coupon bond pays its face value at maturity only.")
        if coupons:
            c2.selectbox("Frequency", [f for f in Frequency if f is not Frequency.ONCE],
                         format_func=lambda f: f.label, key="f_frequency")
        c3.selectbox("Day count", list(DayCount), format_func=lambda d: d.value,
                     key="f_day_count")
        c1, c2, c3 = st.columns(3)
        c1.selectbox("Calendar", list(CALENDARS), key="f_calendar")
        c2.selectbox("Accrual date adjustment", list(BusinessDayConvention),
                     format_func=lambda c: c.value, key="f_accrual")
        c3.selectbox("Payment date adjustment", list(BusinessDayConvention),
                     format_func=lambda c: c.value, key="f_payment")
        c1, c2, c3 = st.columns(3)
        c1.selectbox("Stub", list(StubType), format_func=lambda s: s.value.capitalize(),
                     key="f_stub")
        c2.toggle("End-of-month rule", key="f_eom",
                  help="If the anchor date is a month-end, every coupon date is a month-end.")
        c3.number_input("Ex-coupon business days", min_value=0, max_value=30, key="f_ex")
        if coupons:
            c1, c2 = st.columns(2)
            c1.toggle("Explicit first coupon date", key="f_use_first")
            c1.date_input("First coupon date", key="f_first", **wide)
            c2.toggle("Explicit penultimate coupon date", key="f_use_pen")
            c2.date_input("Penultimate coupon date", key="f_pen", **wide)
        st.form_submit_button("Build term sheet", type="primary")
    _remember(*defaults)
    v = st.session_state
    data = {
        "id": v["f_id"], "type": kind.value, "currency": v["f_currency"],
        "dated_date": v["f_dated"], "maturity_date": v["f_maturity"],
        "face_value": str(v["f_face"]), "day_count": v["f_day_count"].value,
        "calendar": v["f_calendar"], "accrual_adjustment": v["f_accrual"].value,
        "payment_adjustment": v["f_payment"].value, "end_of_month": v["f_eom"],
        "stub": v["f_stub"].value, "ex_coupon_days": int(v["f_ex"]),
    }
    if kind is InstrumentType.ZERO:
        data["frequency"] = "once"
    else:
        data["frequency"] = v["f_frequency"].name.lower()
        if v["f_use_first"]:
            data["first_coupon_date"] = v["f_first"]
        if v["f_use_pen"]:
            data["penultimate_coupon_date"] = v["f_pen"]
    if kind is InstrumentType.FIXED:
        data["coupon_rate"] = f"{v['f_coupon']}%"
    if kind is InstrumentType.FRN:
        data["floating"] = {"index": "SOFR", "spread_bp": v["f_spread"]}
    return Choice(_checked(lambda: termsheet_from_dict(data)), None)


def _upload_choice() -> Choice:
    uploaded = st.file_uploader("Term sheet (.yaml)", type=["yaml", "yml"])
    if uploaded is not None:
        text = decode_text(uploaded.getvalue())
        if st.session_state.get("_keep_yaml_name") != uploaded.name:
            st.session_state["_keep_yaml_name"] = uploaded.name
            st.session_state["_keep_yaml_text"] = text
            st.session_state.pop("yaml_text", None)
    if "_keep_yaml_text" not in st.session_state:
        st.info("Upload a YAML term sheet. To see the format, pick a Treasury or build a bond "
                "with the form, then download its term sheet.")
        st.stop()
    _keep("yaml_text", st.session_state["_keep_yaml_text"])
    with st.expander(f"Term sheet YAML: {st.session_state['_keep_yaml_name']} (editable)",
                     expanded=True):
        st.text_area("YAML", height=320, label_visibility="collapsed", key="yaml_text")
    _remember("yaml_text")
    return Choice(_checked(lambda: parse_termsheet(st.session_state["yaml_text"])), None)


def _checked(build) -> TermSheet:
    try:
        ts = build()
        build_cashflows(ts)  # surfaces schedule problems (e.g. amortization dates) here
        return ts
    except TermSheetError as err:
        st.error("The term sheet has problems:\n\n" + "\n".join(f"- {p}" for p in err.problems))
    except ValueError as err:
        st.error(str(err))
    st.stop()


def choose_bond(valuation_date: date) -> Choice:
    """Render the bond picker and return the chosen term sheet."""
    _keep("pick_source", SOURCES[0])
    source = st.segmented_control("Bond", SOURCES, key="pick_source") or SOURCES[0]
    _remember("pick_source")
    if source == "US Treasury":
        return _treasury_choice(valuation_date)
    if source == "Form":
        return _form_choice()
    return _upload_choice()
