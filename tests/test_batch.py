"""Phase 4: the vectorised batch engine against the exact Decimal reference engine.

The agreement tests price random books with both engines. By default they use 2,000 bonds;
set BONDENGINE_AGREEMENT=10000 (or more) for the full check from the project plan.
"""

import os
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.batch import vectorised as V
from bondengine.batch.build import add_months, build_tensor, random_book, remaining_coupons
from bondengine.batch.portfolio import (
    TEMPLATE,
    analyse_book,
    book_key_rates,
    decode_text,
    parse_portfolio_csv,
    read_portfolio_csv,
    treasury_book,
)
from bondengine.batch.tensor import from_setups
from bondengine.conventions.dates import add_months as reference_add_months
from bondengine.curves.bootstrap import bootstrap
from bondengine.curves.fred import MarketSnapshot, latest_snapshot
from bondengine.curves.interp import Interpolation
from bondengine.instruments import termsheet_from_dict
from bondengine.instruments.treasury import load_snapshot
from bondengine.pricing.reference import PricingError, YieldConvention, price, setup
from bondengine.pricing.reference import yield_from_price
from bondengine.pricing.spreads import curve_bond, z_spread
from bondengine.risk.keyrate import curve_risk
from bondengine.risk.sensitivity import sensitivities
from test_pricing import fixed_bonds

SNAPSHOTS = Path(__file__).resolve().parents[1] / "data" / "snapshots"
TREASURY = SNAPSHOTS / "treasurydirect_auctions_2026-12-04.json"
SETTLE = date(2026, 12, 7)
YC = YieldConvention
CONVENTIONS = [YC.STREET, YC.TREASURY, YC.TRUE, YC.COMPOUNDED]
AGREEMENT = int(os.environ.get("BONDENGINE_AGREEMENT", "2000"))
D = Decimal


@pytest.fixture(scope="module")
def quotes():
    return MarketSnapshot.load(latest_snapshot(SNAPSHOTS)).curve(date(2026, 12, 4))


@pytest.fixture(scope="module")
def curve(quotes):
    return bootstrap(quotes, Interpolation.MONOTONE_CUBIC).curve


def random_yields(n: int, seed: int) -> np.ndarray:
    """Yields from -1% to 12%, rounded to 0.01 bp so they are exact decimals."""
    return np.round(np.random.default_rng(seed).uniform(-0.01, 0.12, n), 6)


# --------------------------------------------------------------------------------------------
# Building tensors


def test_vectorised_add_months_matches_the_reference():
    rng = np.random.default_rng(1)
    days = np.datetime64("1990-01-01") + rng.integers(0, 40000, 20000) * np.timedelta64(1, "D")
    months = rng.integers(-400, 400, 20000)
    eom = rng.random(20000) < 0.5
    got = add_months(days, months, eom)
    expected = [reference_add_months(d.astype(date), int(m), bool(e))
                for d, m, e in zip(days, months, eom)]
    assert [g.astype(date) for g in got] == expected


@pytest.mark.parametrize("convention", CONVENTIONS)
def test_fast_builder_matches_reference_setups(convention):
    book = random_book(400, SETTLE, seed=7)
    fast = build_tensor(book, SETTLE, convention)
    exact = from_setups([setup(book.termsheet(i), SETTLE, convention) for i in range(len(book))])
    assert fast.amounts.shape == exact.amounts.shape
    np.testing.assert_array_equal(fast.count, exact.count)
    np.testing.assert_array_equal(fast.days, exact.days)
    np.testing.assert_array_equal(fast.count, remaining_coupons(book, SETTLE))
    for name in ("accrued", "amounts", "periods"):
        np.testing.assert_allclose(getattr(fast, name), getattr(exact, name), rtol=0, atol=1e-12)
    if convention is not YC.TREASURY:  # on a coupon date Treasury's (1 + y/f)^-1 may be
        np.testing.assert_allclose(fast.exponent, exact.exponent, rtol=0, atol=1e-12)  # either
        np.testing.assert_allclose(fast.simple, exact.simple, rtol=0, atol=1e-15)


def test_tensors_are_column_major_and_padded_with_zeros():
    T = build_tensor(random_book(50, SETTLE, seed=2), SETTLE)
    assert T.amounts.flags.f_contiguous and T.exponent.flags.f_contiguous
    for i in range(len(T)):
        assert (T.amounts[i, T.count[i]:] == 0).all()
        assert (T.amounts[i, :T.count[i]] > 0).sum() >= 1


def test_builder_refuses_bonds_it_cannot_price():
    book = random_book(3, SETTLE, seed=1)
    with pytest.raises(PricingError, match="maturity"):
        build_tensor(book, date(2100, 1, 1))
    with pytest.raises(PricingError, match="dated date"):
        build_tensor(book, date(2000, 1, 3))
    with pytest.raises(PricingError, match="floating"):
        frn = termsheet_from_dict(dict(id="F", type="frn", dated_date="2025-01-31",
                                       maturity_date="2028-01-31", frequency="quarterly",
                                       day_count="ACT/360", floating={"spread_bp": 20}))
        from_setups([setup(frn, SETTLE, index_rate=D("0.04"))])


# --------------------------------------------------------------------------------------------
# Agreement with the reference engine


@pytest.mark.parametrize("convention", CONVENTIONS)
def test_batch_prices_and_yields_agree_with_the_reference(convention):
    """Random fixed-rate books: prices within 1e-10 per 100, yields within 1e-8 (plan targets);
    in practice both agree to about 1e-13."""
    n = AGREEMENT // len(CONVENTIONS)
    book = random_book(n, SETTLE, seed=100 + CONVENTIONS.index(convention))
    T = build_tensor(book, SETTLE, convention)
    y = random_yields(n, seed=CONVENTIONS.index(convention))
    batch = V.risk(T, y)
    worst_price = worst_accrued = 0.0
    for i in range(n):
        ref = price(setup(book.termsheet(i), SETTLE, convention), D(repr(float(y[i]))))
        worst_price = max(worst_price, abs(float(ref.dirty) - batch.dirty[i]))
        worst_accrued = max(worst_accrued, abs(float(ref.accrued) - batch.accrued[i]))
    assert worst_price < 1e-11
    assert worst_accrued < 1e-12
    solved = V.solve_yield(T, batch.clean)
    assert np.max(np.abs(solved - y)) < 1e-12


@pytest.mark.parametrize("convention", CONVENTIONS)
def test_batch_risk_agrees_with_the_reference(convention):
    book = random_book(120, SETTLE, seed=200 + CONVENTIONS.index(convention))
    T = build_tensor(book, SETTLE, convention)
    y = random_yields(len(book), seed=9)
    batch = V.risk(T, y)
    for i in range(len(book)):
        ref = price(setup(book.termsheet(i), SETTLE, convention), D(repr(float(y[i]))))
        a = sensitivities(ref).analytic
        for name in ("modified_duration", "macaulay_duration", "convexity", "dv01",
                     "price_elasticity"):
            assert getattr(batch, name)[i] == pytest.approx(float(getattr(a, name)), rel=1e-11,
                                                            abs=1e-13), (name, i)


def test_batch_yields_match_the_reference_solver():
    book = random_book(60, SETTLE, seed=31)
    clean = np.round(np.random.default_rng(3).uniform(70, 130, 60), 4)
    for convention in CONVENTIONS:
        solved = V.solve_yield(build_tensor(book, SETTLE, convention), clean)
        for i in range(len(book)):
            try:
                ref = yield_from_price(book.termsheet(i), SETTLE, repr(float(clean[i])),
                                       convention)
            except PricingError:
                assert np.isnan(solved[i])
                continue
            assert solved[i] == pytest.approx(float(ref.yield_), abs=1e-13)


@given(fixed_bonds(), st.sampled_from(CONVENTIONS))
def test_from_setups_covers_every_fixed_rate_convention(case, convention):
    """Stubs (long and short, front and back), 30/360, ex-coupon periods: whatever the
    reference engine prices, the batch kernels price the same from its setup."""
    ts, settle, y = case
    s = setup(ts, settle, convention)
    T = from_setups([s])
    ref = price(s, y)
    r = V.risk(T, np.array([float(y)]))
    assert r.dirty[0] == pytest.approx(float(ref.dirty), rel=1e-13, abs=1e-12)
    assert V.solve_yield(T, r.clean)[0] == pytest.approx(float(y), abs=1e-12)


@pytest.mark.parametrize("kind", ["zero", "amortizing"])
def test_from_setups_zero_and_amortizing(kind):
    data = dict(id="Z", type=kind, dated_date="2024-02-15", maturity_date="2034-02-15",
                day_count="ACT/ACT ICMA", calendar="US Government Bond")
    if kind == "zero":
        data["frequency"] = "once"
    else:
        data |= dict(coupon_rate="5%", amortization=[
            {"date": "2028-02-15", "amount": 25}, {"date": "2031-02-15", "amount": 25}])
    ts = termsheet_from_dict(data)
    for convention in CONVENTIONS:
        s = setup(ts, SETTLE, convention)
        r = V.risk(from_setups([s]), np.array([0.0437]))
        assert r.dirty[0] == pytest.approx(float(price(s, D("0.0437")).dirty), abs=1e-12)


def test_yield_solver_edge_cases():
    book = random_book(5, SETTLE, seed=4)
    T = build_tensor(book, SETTLE)
    assert np.isnan(V.solve_yield(T, np.full(5, -50.0))).all()  # no yield gives this price
    one_day = termsheet_from_dict(dict(id="S", type="fixed", coupon_rate="3%",
                                       dated_date="2026-06-08", maturity_date="2026-12-08"))
    T = from_setups([setup(one_day, SETTLE)])
    for y in (-0.5, -3.0, 0.0, 2.0):  # simple interest only: yields below -f are possible
        clean = V.risk(T, np.array([y])).clean
        assert V.solve_yield(T, clean)[0] == pytest.approx(y, abs=1e-12)


# --------------------------------------------------------------------------------------------
# Curves and books


def test_batch_curve_prices_and_z_spreads_match_the_scalar_engine(curve):
    records = load_snapshot(TREASURY)
    book = treasury_book(records, SETTLE)
    T = build_tensor(book, SETTLE)
    model = V.dirty_on_curve(T, curve)
    clean = np.round(model - T.accrued + np.linspace(-3, 3, len(book)), 3)
    z = V.z_spread(T, curve, clean)
    for i in range(0, len(book), 7):
        bond = curve_bond(book.termsheet(i), SETTLE)
        assert model[i] == pytest.approx(bond.dirty(curve), abs=1e-11)
        try:
            expected = z_spread(bond, curve, clean[i])
        except PricingError:  # e.g. 3 points cheap on a bond maturing in days: no spread does it
            assert np.isnan(z[i])
            continue
        assert z[i] == pytest.approx(expected, abs=1e-13)


def test_treasury_book_is_every_outstanding_note_and_bond():
    book = treasury_book(load_snapshot(TREASURY), SETTLE)
    assert 250 < len(book) < 400
    assert len(set(book.ids)) == len(book)
    assert (book.maturity > np.datetime64(SETTLE)).all()
    assert (book.dated <= np.datetime64(SETTLE)).all()


def test_book_key_rates_match_per_bond_curve_risk(quotes, curve):
    book = treasury_book(load_snapshot(TREASURY), SETTLE).take(np.arange(0, 290, 29))
    result = analyse_book(book, SETTLE, curve=curve)
    kr = book_key_rates(book, SETTLE, quotes, Interpolation.MONOTONE_CUBIC, result.z_spread)
    for i in range(len(book)):
        single = curve_risk(curve_bond(book.termsheet(i), SETTLE), quotes,
                            Interpolation.MONOTONE_CUBIC, float(result.z_spread[i]))
        np.testing.assert_allclose(kr.durations[i], [k.duration for k in single.key_rates],
                                   rtol=1e-9, atol=1e-11)
    mv = result.market_value
    np.testing.assert_allclose(kr.portfolio, mv @ kr.durations / mv.sum())


def test_analyse_book_price_sources(curve):
    book, clean, yields = read_portfolio_csv(TEMPLATE)
    r = analyse_book(book, SETTLE, clean=clean, yields=yields, curve=curve)
    assert list(r.source) == ["price", "yield", "curve"]
    assert r.clean[0] == pytest.approx(97.84375, abs=1e-10)
    assert r.yield_[1] == pytest.approx(0.0535, abs=1e-15)
    assert r.z_spread[2] == pytest.approx(0, abs=1e-12)  # priced on the curve
    assert r.curve_clean[2] == pytest.approx(r.clean[2], abs=1e-10)
    with pytest.raises(PricingError, match="no price or yield"):
        analyse_book(book, SETTLE, clean=clean, yields=yields)
    s = r.summary()
    assert s["dv01"] == pytest.approx(float(np.dot(r.face / 100, r.dv01)))
    assert s["market_value"] == pytest.approx(float(np.dot(r.face, r.dirty) / 100))


def test_portfolio_csv_reads_excel_files():
    """Excel's 'CSV UTF-8' adds a byte-order mark; European Excel writes semicolons and
    decimal commas; older Excel and Notepad save in Windows-1252."""
    text = "id;coupon_pct;maturity;clean_price\nA;4,25;2030-01-15;99,5\n"
    for data in (text.encode("utf-8-sig"), text.encode("cp1252")):
        p = parse_portfolio_csv(decode_text(data), SETTLE)
        assert p.skipped == () and list(p.book.ids) == ["A"]
        assert p.book.coupon[0] == 0.0425 and p.clean[0] == 99.5
    assert decode_text("id,£".encode("cp1252")) == "id,£"
    tabs = parse_portfolio_csv("id\tcoupon_pct\tmaturity\nB\t5\t2031-01-01\n")
    assert list(tabs.book.ids) == ["B"]


@pytest.mark.parametrize("row, reason", [
    ("X,4,2030-01-01,0,,", "face 0 is outside"),
    ("X,-1,2030-01-01,,,", "coupon_pct -1 is outside"),
    ("X,400,2030-01-01,,,", "coupon_pct 400 is outside"),
    ("X,4,2030-01-01,,0,", "clean_price 0 is outside"),
    ("X,4,2030-01-01,,,900", "yield_pct 900 is outside"),
    ("X,4,2030-02-30,,,", "not a date"),
    ("X,four,2030-01-01,,,", "not a number"),
    ("X,4,2020-01-01,,,", "matured"),
    ("A,4,2031-01-01,,,", "id repeats line 2"),
])
def test_bad_rows_are_left_out_and_the_rest_priced(row, reason, curve):
    text = f"id,coupon_pct,maturity,face,clean_price,yield_pct\nA,4,2030-01-01,,,\n{row}\n"
    p = parse_portfolio_csv(text, SETTLE)
    assert list(p.book.ids) == ["A"]
    assert len(p.skipped) == 1 and reason in p.skipped[0] and p.skipped[0].startswith("line 3")
    r = analyse_book(p.book, SETTLE, clean=p.clean, yields=p.yields, curve=curve)
    assert np.isfinite(r.yield_).all()


def test_bond_not_yet_accruing_is_left_out():
    p = parse_portfolio_csv("id,coupon_pct,maturity,dated_date\nN,4,2036-01-01,2027-01-01\n",
                            SETTLE)
    assert len(p.book) == 0 and "starts accruing on 2027-01-01" in p.skipped[0]


def test_portfolio_csv_errors_are_all_reported():
    with pytest.raises(ValueError) as err:
        read_portfolio_csv("id,coupon_pct,maturity,colour\nA,x,2030-01-01,red\n")
    assert "unknown column 'colour'" in str(err.value)
    with pytest.raises(ValueError) as err:
        read_portfolio_csv("id,coupon_pct,maturity\nA,x,2030-01-01\nB,4,2030-02-30\n")
    assert "line 2" in str(err.value) and "line 3" in str(err.value)


# --------------------------------------------------------------------------------------------
# Determinism


def test_results_do_not_depend_on_chunking_or_order(curve):
    book = random_book(3000, SETTLE, seed=42)
    a = analyse_book(book, SETTLE, curve=curve, size=3000)
    b = analyse_book(book, SETTLE, curve=curve, size=97)
    shuffle = np.random.default_rng(0).permutation(len(book))
    c = analyse_book(book.take(shuffle), SETTLE, curve=curve, size=500)
    for name in ("clean", "dirty", "yield_", "modified_duration", "convexity", "dv01",
                 "macaulay_duration", "z_spread", "curve_clean"):
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name), err_msg=name)
        np.testing.assert_array_equal(getattr(a, name)[shuffle], getattr(c, name), err_msg=name)


def test_random_books_are_reproducible():
    a, b = random_book(1000, SETTLE, seed=5), random_book(1000, SETTLE, seed=5)
    for name in ("ids", "coupon", "maturity", "dated", "frequency", "end_of_month", "face"):
        np.testing.assert_array_equal(getattr(a, name), getattr(b, name))
    assert not np.array_equal(random_book(1000, SETTLE, seed=6).coupon, a.coupon)


def test_settlement_on_a_coupon_date():
    ts = termsheet_from_dict(dict(id="C", type="fixed", coupon_rate="4%", dated_date="2025-12-07",
                                  maturity_date="2030-12-07"))
    for convention in CONVENTIONS:
        s = setup(ts, SETTLE, convention)
        assert s.accrued == 0
        r = V.risk(from_setups([s]), np.array([0.04]))
        if convention is not YC.TRUE:  # True yields move payments off weekends
            assert r.dirty[0] == pytest.approx(100, abs=1e-12)
        assert r.dirty[0] == pytest.approx(float(price(s, D("0.04")).dirty), abs=1e-12)
