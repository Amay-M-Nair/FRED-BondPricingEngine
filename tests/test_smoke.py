"""Phase 0 smoke tests: the package imports and the app's Home page runs without errors."""

from pathlib import Path

import bondengine

APP = Path(__file__).resolve().parents[1] / "app"


def test_version():
    assert bondengine.__version__ == "0.0.1"


def test_home_page_runs():
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "Home.py")).run(timeout=30)
    assert not at.exception
    assert at.title[0].value == "Bond Pricing Engine"
