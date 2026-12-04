"""Phase 0 smoke tests: the package imports and the app's Home page runs without errors."""

from datetime import date
from pathlib import Path

import pytest

import bondengine

APP = Path(__file__).resolve().parents[1] / "app"


def test_version():
    assert bondengine.__version__ == "0.0.1"


def test_home_page_runs():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "Home.py")).run(timeout=30)
    assert not at.exception
    assert at.title[0].value == "Bond Pricing Engine"


def _page():
    from streamlit.testing.v1 import AppTest

    return AppTest.from_file(str(APP / "pages" / "1_Term_Sheet_and_Cash_Flows.py"))


def test_home_shows_phase_1_done():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "Home.py")).run(timeout=30)
    assert at.metric[0].value == "2 / 7"
    assert at.metric[1].value == "8 / 8"


@pytest.mark.parametrize("kind", ["Fixed-rate bond", "Zero-coupon bond", "Floating-rate note"])
def test_term_sheet_page_form_builder(kind):
    at = _page().run(timeout=60)
    assert not at.exception and not at.error
    at.selectbox[0].select(kind)
    at.button[0].click().run(timeout=60)
    assert not at.exception
    assert not at.error


def test_term_sheet_page_reports_invalid_input():
    at = _page().run(timeout=60)
    maturity = next(d for d in at.date_input if d.label == "Maturity date")
    maturity.set_value(date(2020, 1, 1))  # before the dated date
    at.button[0].click().run(timeout=60)
    assert at.error and "must be after dated_date" in at.error[0].value
