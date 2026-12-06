"""Phase 0 smoke tests: the package imports and the app's Home page runs without errors."""

from datetime import date
from pathlib import Path

import pytest

import bondengine
from bondengine.instruments import InstrumentType
from bondengine.pricing.reference import YieldConvention

APP = Path(__file__).resolve().parents[1] / "src" / "app"


def test_version():
    assert bondengine.__version__ == "1.0.0"


def test_home_page_runs():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "Home.py")).run(timeout=30)
    assert not at.exception
    assert at.title[0].value == "Bond Pricing Engine"


def _page(name: str = "1_Term_Sheet_and_Cash_Flows.py"):
    from streamlit.testing.v1 import AppTest

    return AppTest.from_file(str(APP / "pages" / name), default_timeout=120)


def _ok(at):
    assert not at.exception, at.exception
    assert not at.error, [e.value for e in at.error]


def test_home_links_to_every_page():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "Home.py")).run(timeout=30)
    _ok(at)
    links = {link.proto.page for link in at.get("page_link")}
    pages = {p.stem.split("_", 1)[1] for p in (APP / "pages").glob("*.py")}  # URL names
    assert links == pages  # one card per page, and no link to a page that does not exist
    assert not at.metric  # an introduction, not a progress report


def test_term_sheet_page_defaults_to_a_real_treasury():
    at = _page().run()
    _ok(at)
    assert "Treasury" in at.subheader[0].value


@pytest.mark.parametrize("kind", [InstrumentType.FIXED, InstrumentType.ZERO, InstrumentType.FRN])
def test_term_sheet_page_form_builder(kind):
    at = _page().run()
    at.segmented_control(key="pick_source").set_value("Form").run()
    at.segmented_control(key="f_kind").set_value(kind).run()
    at.button[0].click().run()
    _ok(at)
    keys = {n.key for n in at.number_input}
    assert ("f_coupon" in keys) == (kind is InstrumentType.FIXED)  # fields follow the type
    assert ("f_spread" in keys) == (kind is InstrumentType.FRN)


def test_term_sheet_page_reports_invalid_input():
    at = _page().run()
    at.segmented_control(key="pick_source").set_value("Form").run()
    at.date_input(key="f_maturity").set_value(date(2020, 1, 1))  # before the dated date
    at.button[0].click().run()
    assert at.error and "must be after dated_date" in at.error[0].value


def test_pricer_prices_a_treasury_both_ways():
    at = _page("2_Pricer.py").run()
    _ok(at)
    clean = at.metric[0].value
    at.segmented_control(key="px_mode").set_value("Yield").run()
    _ok(at)
    assert at.metric[0].value  # a clean price is shown after solving for the yield
    assert clean


@pytest.mark.parametrize("convention", ["Treasury", "True", "Compounded"])
def test_pricer_conventions(convention):
    at = _page("2_Pricer.py").run()
    at.selectbox(key="px_conv_False").set_value(YieldConvention(convention)).run()
    _ok(at)


def _frn(at):
    at.segmented_control(key="pick_source").set_value("Form").run()
    at.segmented_control(key="f_kind").set_value(InstrumentType.FRN).run()
    at.button[0].click().run()


def test_pricer_settlement_date_stays_within_the_bond_life():
    at = _page("2_Pricer.py").run()
    at.toggle(key="px_override").set_value(True).run()
    _ok(at)
    box = next(d for d in at.date_input if d.key and d.key.startswith("px_settle_"))
    assert box.min == date(2026, 12, 4)  # the trade date
    assert box.max < date(2036, 11, 15)  # before maturity
    box.set_value(box.max).run()
    _ok(at)  # the last day before maturity still prices


def test_pricer_frn_takes_sofr_from_fred():
    at = _page("2_Pricer.py").run()
    _frn(at)
    _ok(at)
    assert at.number_input(key="px_index_2026-12-03").value == 3.93
    assert at.metric[3].label == "Discount margin"


def test_pricer_frn_before_sofr_needs_an_index_level():
    at = _page("2_Pricer.py")
    at.session_state["valuation_date"] = date(2017, 6, 1)
    at.run()
    _frn(at)
    assert not at.exception
    assert at.info and "SOFR" in at.info[0].value  # no fixing to default to: asks for a level


def test_market_page_curves_and_bond_tab():
    at = _page("3_Market_Data_and_Curves.py").run()
    _ok(at)
    assert at.title[0].value == "Market Data & Curves"
    assert at.metric[1].value == "5.07%"  # 10Y on 2 December 2026, the latest before 4 December
    assert "2 Dec 2026" in at.info[0].value
    labels = [m.label for m in at.metric]
    assert "Z-spread" in labels and "Effective duration" in labels
    z = at.metric[labels.index("Z-spread")].value
    assert z in ("0.00 bp", "-0.00 bp")  # the default market price is the curve price


@pytest.mark.parametrize("method", ["Linear zero", "Log-linear discount"])
def test_market_page_interpolation_choices(method):
    at = _page("3_Market_Data_and_Curves.py").run()
    at.segmented_control(key="mc_method").set_value(method).run()
    _ok(at)


def test_valuation_date_is_kept_within_the_snapshot():
    at = _page("3_Market_Data_and_Curves.py")
    at.session_state["valuation_date"] = date(2011, 6, 1)
    at.run()
    _ok(at)
    assert at.date_input[0].value == date(2012, 1, 3)  # the snapshot's first day
    assert at.date_input[0].max == date(2026, 12, 4)  # the day it was downloaded


def test_market_page_keeps_the_typed_price_when_the_method_changes():
    at = _page("3_Market_Data_and_Curves.py").run()
    box = next(n for n in at.number_input if n.label.startswith("Market clean price"))
    box.set_value(97.0).run()
    at.segmented_control(key="mc_method").set_value("Linear zero").run()
    _ok(at)
    box = next(n for n in at.number_input if n.label.startswith("Market clean price"))
    assert box.value == 97.0
    labels = [m.label for m in at.metric]
    assert float(at.metric[labels.index("Z-spread")].value.split()[0]) > 20


@pytest.mark.parametrize("page", ["1_Term_Sheet_and_Cash_Flows.py", "2_Pricer.py",
                                  "3_Market_Data_and_Curves.py"])
def test_past_valuation_dates_pick_a_treasury_alive_then(page):
    at = _page(page)
    at.session_state["valuation_date"] = date(2018, 6, 4)
    at.run()
    _ok(at)
    assert any("Treasuries outstanding on 04 Jun 2018" in c.value for c in at.caption)


def test_portfolio_page_prices_the_outstanding_treasuries():
    at = _page("4_Portfolio_and_Performance.py").run()
    _ok(at)
    assert int(at.metric[0].value) > 250  # every outstanding note and bond
    labels = [m.label for m in at.metric]
    z = at.metric[labels.index("Z-spread (MV-weighted)")].value
    assert z.endswith("bp")  # over the curve they were priced on


def test_portfolio_page_random_book_and_agreement_check():
    at = _page("4_Portfolio_and_Performance.py").run()
    at.segmented_control(key="pf_source").set_value("Random book").run()
    at.select_slider(key="pf_size").set_value(1_000).run()
    _ok(at)
    assert at.metric[0].value == "1,000"
    at.select_slider(key="pf_sample").set_value(25).run()
    at.button(key="pf_check").click().run()
    _ok(at)
    labels = [m.label for m in at.metric]
    worst = at.metric[labels.index("Largest price difference")].value
    assert float(worst) < 1e-10


def test_portfolio_page_upload_prompt():
    at = _page("4_Portfolio_and_Performance.py").run()
    at.segmented_control(key="pf_source").set_value("Upload CSV").run()
    assert not at.exception
    assert at.info and "Upload a portfolio CSV" in at.info[0].value


def test_demand_page_runs_and_explores_a_tenor():
    at = _page("5_Demand_Elasticity.py").run()
    _ok(at)
    assert at.title[0].value == "Demand Elasticity"
    assert at.metric[0].value == "1,144"
    assert at.metric[1].value.endswith("%")
    at.session_state["valuation_date"] = date(2016, 6, 30)
    at.run()
    _ok(at)
    assert int(at.metric[0].value.replace(",", "")) < 400  # only auctions held by then
    at.selectbox(key="de_tenor").set_value("20-Year").run()  # none before May 2020
    _ok(at)
    assert any("20-Year" in i.value for i in at.info)
    assert any("Supply shift" in m.value for m in at.markdown)  # later tabs still render
    at.selectbox(key="de_tenor").set_value("2-Year").run()
    _ok(at)
