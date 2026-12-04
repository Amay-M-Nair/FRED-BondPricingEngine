"""Phase 0 smoke tests: the package imports and the app's Home page runs without errors."""

from datetime import date
from pathlib import Path

import pytest

from bondengine.instruments import InstrumentType
from bondengine.pricing.reference import YieldConvention

import bondengine

APP = Path(__file__).resolve().parents[1] / "app"


def test_version():
    assert bondengine.__version__ == "0.0.1"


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


def test_home_shows_phases_done():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "Home.py")).run(timeout=30)
    assert at.metric[0].value == "3 / 7"
    assert at.metric[1].value == "8 / 8"


def test_term_sheet_page_defaults_to_a_real_treasury():
    at = _page().run()
    _ok(at)
    assert "Treasury" in at.subheader[0].value


@pytest.mark.parametrize("kind", [InstrumentType.FIXED, InstrumentType.ZERO, InstrumentType.FRN])
def test_term_sheet_page_form_builder(kind):
    at = _page().run()
    at.segmented_control(key="pick_source").set_value("Form").run()
    at.selectbox(key="f_kind").set_value(kind)
    at.button[0].click().run()
    _ok(at)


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


def test_pricer_frn_needs_an_index_level():
    at = _page("2_Pricer.py").run()
    at.segmented_control(key="pick_source").set_value("Form").run()
    at.selectbox(key="f_kind").set_value(InstrumentType.FRN)
    at.button[0].click().run()
    assert at.info and "SOFR" in at.info[0].value
    at.number_input(key="px_index").set_value(4.3).run()
    _ok(at)
