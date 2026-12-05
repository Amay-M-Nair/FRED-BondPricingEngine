"""The Treasury universe: every note and bond outstanding on a date, with no look-ahead."""

import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import numpy as np
import pytest

from bondengine.batch.portfolio import treasury_book
from bondengine.instruments.treasury import auction_from_record, load_snapshot
from bondengine.instruments.universe import (
    HISTORY_PREFIX,
    from_fiscaldata,
    load_universe,
    outstanding,
)
from bondengine.pricing.reference import YieldConvention, price_from_yield
from bondengine.snapshots import verify

SNAPSHOTS = Path(__file__).resolve().parents[1] / "data" / "snapshots"
TREASURY = SNAPSHOTS / "treasurydirect_auctions_2026-12-04.json"
FISCAL = SNAPSHOTS / "fiscaldata_auctions_2026-12-04.json"


@pytest.fixture(scope="module")
def universe():
    return load_universe(SNAPSHOTS)


def test_every_record_is_a_fixed_coupon_semiannual_note_or_bond(universe):
    keys = [(r["cusip"], r["issueDate"][:10]) for r in universe]
    assert len(keys) == len(set(keys))  # one record per auction
    assert {r["type"] for r in universe} == {"Note", "Bond"}
    assert all(r["frequencyOfInterestPayments"] == "Semi-Annual" for r in universe)
    assert universe[0]["issueDate"] < "1990" and universe[-1]["issueDate"][:10] == "2026-11-30"


@pytest.mark.parametrize("day, low, high", [
    (date(2012, 1, 3), 240, 320), (date(2013, 3, 1), 240, 320), (date(2018, 6, 4), 270, 360),
    (date(2026, 12, 7), 300, 400)])
def test_hundreds_of_securities_outstanding_on_any_date(universe, day, low, high):
    """TreasuryDirect alone covers only notes issued since mid-2021: three were left in 2013."""
    assert low < len(outstanding(universe, day)) < high


def test_nothing_from_after_the_valuation_date(universe):
    day = date(2018, 6, 4)
    for cusip, o in outstanding(universe, day).items():
        a = o.auction
        assert a.auction_date <= day and o.first_issue <= day
        assert a.termsheet.maturity_date > day
    # A security first auctioned later is not there, though it is in the data
    first: dict[str, str] = {}
    for r in universe:
        first.setdefault(r["cusip"], r["competitiveAuctionCloseDate"][:10])
    later = next(c for c, d in first.items() if d > "2018-06-04")
    assert later not in outstanding(universe, day)


def test_last_auction_is_the_last_one_known_then(universe):
    reopened = {}
    for r in universe:
        reopened.setdefault(r["cusip"], []).append(r)
    cusip, records = next((c, rs) for c, rs in reopened.items() if len(rs) >= 3)
    second = date.fromisoformat(records[1]["issueDate"][:10])
    o = outstanding(universe, second)[cusip]
    assert o.auctions == 2 and o.record is records[1]


def test_treasury_book_uses_the_universe(universe):
    book = treasury_book(universe, date(2013, 3, 1))
    assert len(book) > 240 and len(set(book.ids)) == len(book)
    assert (book.dated <= np.datetime64("2013-03-01")).all()


def test_fiscaldata_records_map_to_the_same_terms_as_treasurydirect():
    fiscal = {(r["cusip"], r["issue_date"]): r
              for r in json.loads(FISCAL.read_text(encoding="utf-8"))["records"]}
    both = 0
    for td in load_snapshot(TREASURY):
        r = fiscal.get((td["cusip"], td["issueDate"][:10]))
        if r is None:
            continue
        a, b = auction_from_record(td), auction_from_record(from_fiscaldata(r))
        assert a.termsheet == b.termsheet
        assert (a.high_yield, a.high_price, a.settlement) == (b.high_yield, b.high_price,
                                                              b.settlement)
        both += 1
    assert both > 450


def test_history_snapshot_reproduces_published_prices_to_their_rounding():
    """1979-2011 auctions of securities still outstanding in 2012. Older results were
    published to three decimals, newer to six: the engine matches each to its rounding."""
    path = sorted(SNAPSHOTS.glob(f"{HISTORY_PREFIX}*.json"))[-1]
    verify(path)
    checked = 0
    for raw in json.loads(path.read_text(encoding="utf-8"))["records"]:
        r = from_fiscaldata(raw)
        if r["callable"] != "No" or not r["highPrice"]:
            continue
        a = auction_from_record(r)
        bp = price_from_yield(a.termsheet, a.settlement, a.high_yield, YieldConvention.TREASURY)
        decimals = len(r["highPrice"].partition(".")[2])
        places = Decimal(1).scaleb(-decimals)
        assert (bp.dirty - a.accrued_per_100).quantize(places, ROUND_HALF_UP) == a.high_price, r
        checked += 1
    assert checked > 300
