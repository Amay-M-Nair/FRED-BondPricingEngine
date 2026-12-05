"""Phase 6: the command-line interface, end to end, and byte-identical output."""

import json
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from bondengine.cashflows import build_cashflows
from bondengine.cli import main, parse_price
from bondengine.instruments import load_termsheet
from bondengine.pricing.reference import YieldConvention, price_from_yield, settlement_date

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
DATE = "2026-12-04"


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def run_process(*argv: str) -> bytes:
    """A fresh Python process: what a user gets from the command line."""
    done = subprocess.run([sys.executable, "-m", "bondengine", *argv], cwd=ROOT,
                          capture_output=True, check=True)
    return done.stdout


# --------------------------------------------------------------------------------------------
# Prices


@pytest.mark.parametrize("text, expected", [
    ("99.53125", "99.53125"), ("99-17", "99.53125"), ("99-16+", "99.515625"),
    ("99-162", "99.5078125"), ("100-00", "100"), ("101-316", "101.9921875")])
def test_prices_in_decimals_and_32nds(text, expected):
    assert parse_price(text) == Decimal(expected)


@pytest.mark.parametrize("text", ["99-32", "99-1", "abc", "99-xy"])
def test_invalid_prices(text):
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        parse_price(text)


def test_price_json_is_the_exact_reference_result(capsys):
    code, out, _ = run(capsys, "price", str(EXAMPLES / "ust_10y.yaml"), "--date", DATE,
                       "--yield", "4.85%", "--convention", "treasury", "--format", "json")
    assert code == 0
    data = json.loads(out)
    ts = load_termsheet(EXAMPLES / "ust_10y.yaml")
    ref = price_from_yield(ts, settlement_date(ts, date(2026, 12, 4)), Decimal("0.0485"),
                           YieldConvention.TREASURY)
    assert data["settlement"] == "2026-12-07"
    assert Decimal(data["clean"]) == ref.clean  # all 34 digits
    assert Decimal(data["accrued"]) == ref.accrued
    assert data["convention"] == "Treasury"


def test_price_from_a_32nds_quote_solves_the_yield(capsys):
    code, out, _ = run(capsys, "price", str(EXAMPLES / "ust_10y.yaml"), "--date", DATE,
                       "--price", "98-24+", "--format", "json")
    assert code == 0
    data = json.loads(out)
    assert Decimal(data["clean"]) == pytest.approx(Decimal("98.765625"), abs=Decimal("1e-25"))
    assert 0.0515 < float(data["yield"]) < 0.0517


def test_frn_takes_sofr_from_fred_or_the_command_line(capsys):
    args = ["price", str(EXAMPLES / "frn_sofr.yaml"), "--date", DATE, "--yield", "0.45%",
            "--format", "json"]
    _, out, _ = run(capsys, *args)
    data = json.loads(out)
    assert data["index_rate"] == "0.0393" and "2026-12-03" in data["index_source"]
    assert Decimal(data["clean"]) == pytest.approx(Decimal(100), abs=Decimal("0.02"))
    _, out, _ = run(capsys, *args, "--sofr", "5%")
    assert json.loads(out)["index_rate"] == "0.05"


@pytest.mark.parametrize("example", ["ust_10y", "corporate_30360", "zero_coupon",
                                     "amortizing", "frn_sofr"])
def test_every_example_prices_and_lists_its_cash_flows(capsys, example):
    path = str(EXAMPLES / f"{example}.yaml")
    code, out, err = run(capsys, "price", path, "--date", DATE, "--yield", "5%")
    assert code == 0 and "Clean price" in out and not err
    code, out, _ = run(capsys, "cashflows", path, "--format", "csv")
    assert code == 0
    assert out == build_cashflows(load_termsheet(path)).to_csv()


# --------------------------------------------------------------------------------------------
# Market data commands


def test_curve_reprices_the_quotes(capsys):
    code, out, _ = run(capsys, "curve", "--date", DATE, "--method", "linear-zero",
                       "--format", "json")
    data = json.loads(out)
    assert code == 0 and data["quotes_date"] == "2026-12-02"
    assert data["method"] == "Linear zero" and data["max_repricing_error"] <= 1e-15
    assert [n["tenor"] for n in data["nodes"]][0] == "1M" and len(data["nodes"]) == 11


def test_spread_and_key_rates(capsys):
    code, out, _ = run(capsys, "spread", str(EXAMPLES / "ust_10y.yaml"), "--date", DATE,
                       "--price", "98.75", "--swaps", "2Y=4.1,10Y=4.6", "--format", "json")
    data = json.loads(out)
    assert code == 0
    assert 0.0005 < data["z_spread"] < 0.0015
    assert data["i_spread"] == pytest.approx(data["yield"] - data["swap_rate"])
    krd = data["key_rate_durations"]
    assert krd["10Y"] > 0.95 * sum(krd.values())


def test_portfolio_summary_and_results_file(capsys, tmp_path):
    out_file = tmp_path / "results.csv"
    code, out, _ = run(capsys, "portfolio", str(EXAMPLES / "portfolio.csv"), "--date", DATE,
                       "--out", str(out_file), "--key-rates")
    assert code == 0 and "Market value" in out and "10Y" in out
    lines = out_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 9 and lines[0].startswith("ids,face,flows,source")


def test_portfolio_skips_bad_rows_with_a_warning(capsys, tmp_path):
    book = tmp_path / "book.csv"
    book.write_bytes("﻿id,coupon_pct,maturity,clean_price\nA,4,2030-01-15,99\n"
                     "B,4,2020-01-15,99\nC,4,2031-01-15,0\n".encode("utf-8"))
    code, out, err = run(capsys, "portfolio", str(book), "--date", DATE)
    assert code == 0 and "Bonds" in out
    assert "skipped line 3 (B): matured" in err and "skipped line 4 (C)" in err
    book.write_text("id,coupon_pct,maturity\nB,4,2020-01-15\n", encoding="utf-8")
    code, out, err = run(capsys, "portfolio", str(book), "--date", DATE)
    assert code == 2 and "no bond left to price" in err


def test_demo_runs_end_to_end_and_checks_every_invariant(capsys, tmp_path):
    """The one-command run (`docker run` calls it) on a small fresh random book."""
    code, out, _ = run(capsys, "demo", "--bonds", "3000", "--seed", "11", "--out",
                       str(tmp_path))
    assert code == 0 and "All checks passed" in out and "[FAIL]" not in out
    report = json.loads((tmp_path / "demo_report.json").read_text(encoding="utf-8"))
    assert report["failures"] == [] and len(report["steps"]) == 8
    assert report["steps"]["demand"]["reproduced"] == 1144
    assert (tmp_path / "portfolio_results.csv").exists()


QUOTES = ("date,DGS1MO,DGS3MO,DGS6MO,DGS1,DGS2,DGS3,DGS5,DGS7,DGS10,DGS20,DGS30,SOFR\n"
          "2027-03-01,3.90,3.95,4.00,4.00,4.05,4.10,4.20,4.30,4.45,4.80,4.75,3.85\n")


def test_outside_market_data_file(capsys, tmp_path):
    """Data the engine has never seen: priced as given, with its hash on stderr."""
    quotes = tmp_path / "quotes.csv"
    quotes.write_bytes(("﻿" + QUOTES).encode("utf-8"))  # as Excel saves it
    code, out, err = run(capsys, "curve", "--date", "2027-03-03", "--snapshot", str(quotes),
                         "--format", "json")
    assert code == 0 and "not a registered snapshot" in err and "SHA-256" in err
    data = json.loads(out)
    assert data["quotes_date"] == "2027-03-01" and data["max_repricing_error"] <= 1e-15
    code, out, _ = run(capsys, "spread", str(EXAMPLES / "ust_10y.yaml"), "--date", "2027-03-02",
                       "--price", "99", "--snapshot", str(quotes), "--format", "json")
    assert code == 0 and json.loads(out)["z_spread"] > 0


@pytest.mark.parametrize("content, message", [
    ("date,DGS2\n2027-03-01,4.0\n", "DGS10"),
    ("date,DGS10,DGS99\n2027-03-01,4.0,4.1\n", "unknown series"),
    ("date,DGS10\n2027-03-01,abc\n", "line 2"),
    ("date,DGS10\n2027-03-02,4.0\n2027-03-01,4.1\n", "ascending"),
    ("date,DGS10\n03/01/2027,4.0\n", "not a date"),
])
def test_invalid_market_data_files_are_refused(capsys, tmp_path, content, message):
    bad = tmp_path / "bad.csv"
    bad.write_text(content, encoding="utf-8")
    code, out, err = run(capsys, "curve", "--date", "2027-03-03", "--snapshot", str(bad))
    assert code == 2 and out == "" and message in err


@pytest.mark.parametrize("argv", [
    ["curve", "--date", "2027-01-05"],
    ["spread", str(EXAMPLES / "ust_10y.yaml"), "--date", "2027-01-05", "--price", "99"],
    ["portfolio", str(EXAMPLES / "portfolio.csv"), "--date", "2027-01-05"],
    ["price", str(EXAMPLES / "frn_sofr.yaml"), "--date", "2027-01-05", "--yield", "0.45%"],
    ["demo", "--date", "2027-01-05"],
])
def test_dates_after_the_market_data_are_refused(capsys, argv):
    """Otherwise the latest quotes would be used silently, however stale."""
    code, out, err = run(capsys, *argv)
    assert code == 2 and out == "" and "after the market data" in err


def test_pricing_from_a_yield_needs_no_market_data_so_any_date_works(capsys):
    code, _, _ = run(capsys, "price", str(EXAMPLES / "ust_10y.yaml"), "--date", "2030-01-02",
                     "--yield", "4%")
    assert code == 0


def test_demand_table(capsys):
    code, out, _ = run(capsys, "demand", "--format", "json")
    data = json.loads(out)
    assert code == 0
    assert data["bid_schedule"][0]["sample"] == "All tenors"
    assert data["drivers"]["volatility_bp"]["coef"] < 0


def test_snapshots_are_listed_and_verified(capsys):
    code, out, _ = run(capsys, "snapshots")
    assert code == 0
    assert out.count(" ok") == 4


# --------------------------------------------------------------------------------------------
# Errors and determinism


@pytest.mark.parametrize("argv, message", [
    (["price", "missing.yaml", "--date", DATE, "--yield", "4%"], "no such file"),
    (["price", str(EXAMPLES / "ust_10y.yaml"), "--date", "2040-01-02", "--yield", "4%"],
     "on or after maturity"),
    (["curve", "--date", "2005-01-03"], "no DGS10 quote"),
    (["spread", str(EXAMPLES / "frn_sofr.yaml"), "--date", DATE, "--price", "100"],
     "discount margin"),
    (["spread", str(EXAMPLES / "ust_10y.yaml"), "--date", DATE, "--price", "99",
      "--swaps", "ten=4"], "invalid swap quote"),
])
def test_errors_exit_2_with_a_message(capsys, argv, message):
    code, out, err = run(capsys, *argv)
    assert code == 2 and out == ""
    assert message in err


def test_argument_errors_exit_2(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["price", str(EXAMPLES / "ust_10y.yaml"), "--date", DATE])  # no yield or price
    assert stop.value.code == 2


def test_two_runs_give_byte_identical_output(tmp_path):
    """The project's determinism requirement, end to end in separate processes."""
    commands = [
        ["price", "examples/corporate_30360.yaml", "--date", DATE, "--price", "101-08",
         "--format", "json"],
        ["curve", "--date", DATE, "--format", "csv"],
        ["spread", "examples/ust_10y.yaml", "--date", DATE, "--price", "98.5"],
    ]
    for argv in commands:
        assert run_process(*argv) == run_process(*argv), argv
    files = []
    for i in range(2):
        out = tmp_path / f"run{i}.csv"
        run_process("portfolio", "examples/portfolio.csv", "--date", DATE, "--out", str(out))
        files.append(out.read_bytes())
    assert files[0] == files[1]
