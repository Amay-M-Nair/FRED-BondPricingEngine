"""US Treasury notes and bonds from TreasuryDirect auction results.

TreasuryDirect publishes every auction: CUSIP, coupon, dated/issue/maturity dates, the high
(stop-out) yield and the price per 100 at that yield, plus accrued interest for reopenings. Those
are official price-yield pairs, computed with the formulas in 31 CFR Part 356, Appendix B, so
they are used to validate the pricer.

Tests never touch the network: they read a dated snapshot written by `save_snapshot`, whose
SHA-256 is recorded in the snapshot manifest and checked on every load.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from ..conventions import BusinessDayConvention, DayCount, Frequency
from ..numeric import CONTEXT
from ..snapshots import register, verify
from .termsheet import InstrumentType, TermSheet

API = "https://www.treasurydirect.gov/TA_WS/securities/auctioned"

# The fields kept in a snapshot (values stay as the exact strings TreasuryDirect publishes).
FIELDS = ("cusip", "type", "securityTerm", "originalSecurityTerm", "reopening",
          "interestRate", "datedDate", "originalDatedDate", "issueDate", "maturityDate",
          "competitiveAuctionCloseDate", "firstInterestPaymentLength",
          "frequencyOfInterestPayments", "highYield", "highPrice", "accruedInterest",
          "accruedInterestPerAmount", "floatingRate", "inflationProtected")


@dataclass(frozen=True)
class TreasuryAuction:
    """One auction: the security and the published price-yield pair at issue."""

    termsheet: TermSheet
    auction_date: date
    settlement: date  # the issue date: auction awards settle then
    reopening: bool
    high_yield: Decimal  # annual decimal yield, e.g. 0.04708
    high_price: Decimal  # clean price per 100
    accrued_per_100: Decimal  # accrued interest paid at issue, per 100


def _day(text: str) -> date:
    return datetime.fromisoformat(text).date()


def is_fixed_coupon(record: dict) -> bool:
    """Fixed-coupon nominal notes and bonds (not FRNs, not TIPS)."""
    return (record.get("type") in ("Note", "Bond") and record.get("floatingRate") == "No"
            and record.get("inflationProtected") == "No")


def termsheet_from_record(record: dict) -> TermSheet:
    """The term sheet of a Treasury note or bond, from its TreasuryDirect record.

    Treasury conventions: semiannual ACT/ACT ICMA coupons; coupon dates on the maturity date's
    day of month, or on month-ends if it matures at a month-end; unadjusted accrual dates;
    payments on the next business day; settlement T+1.
    """
    if not is_fixed_coupon(record):
        raise ValueError(f"{record.get('cusip')}: only fixed-coupon notes and bonds are supported")
    if record.get("frequencyOfInterestPayments") != "Semi-Annual":
        raise ValueError(f"{record['cusip']}: expected semiannual coupons")
    if record.get("firstInterestPaymentLength", "Normal") != "Normal":
        raise ValueError(f"{record['cusip']}: odd first coupons are not mapped yet")
    rate = CONTEXT.create_decimal(record["interestRate"])
    maturity = _day(record["maturityDate"])
    dated = _day(record.get("originalDatedDate") or record["datedDate"])
    term = record.get("originalSecurityTerm") or record["securityTerm"]
    return TermSheet(
        id=record["cusip"],
        type=InstrumentType.FIXED,
        description=f"{rate.normalize():f}% {term} Treasury {record['type']} due "
                    f"{maturity:%d %b %Y}",
        dated_date=dated,
        maturity_date=maturity,
        coupon_rate=CONTEXT.divide(rate, Decimal(100)),
        frequency=Frequency.SEMIANNUAL,
        day_count=DayCount.ACT_ACT_ICMA,
        calendar="US Government Bond",
        accrual_adjustment=BusinessDayConvention.UNADJUSTED,
        payment_adjustment=BusinessDayConvention.FOLLOWING,
        end_of_month=True,
        settlement_days=1,
        currency="USD",
    )


def auction_from_record(record: dict) -> TreasuryAuction:
    per = CONTEXT.create_decimal(record.get("accruedInterestPerAmount") or "1000")
    accrued = CONTEXT.create_decimal(record.get("accruedInterest") or "0")
    return TreasuryAuction(
        termsheet=termsheet_from_record(record),
        auction_date=_day(record["competitiveAuctionCloseDate"]),
        settlement=_day(record["issueDate"]),
        reopening=record.get("reopening") == "Yes",
        high_yield=CONTEXT.divide(CONTEXT.create_decimal(record["highYield"]), Decimal(100)),
        high_price=CONTEXT.create_decimal(record["highPrice"]),
        accrued_per_100=CONTEXT.divide(CONTEXT.multiply(accrued, Decimal(100)), per),
    )


def fetch_records(security_type: str, days: int = 7000, timeout: float = 120) -> list[dict]:
    """Download auction records ('Note' or 'Bond') from TreasuryDirect (at most 250 per call)."""
    import requests

    response = requests.get(API, params={"format": "json", "type": security_type, "days": days},
                            timeout=timeout)
    response.raise_for_status()
    return response.json()


def save_snapshot(path: str | Path, records: list[dict], fetched: date) -> int:
    """Write the fixed-coupon records, trimmed to FIELDS and de-duplicated, to a JSON file."""
    keep: dict[tuple[str, str], dict] = {}
    for r in records:
        if is_fixed_coupon(r):
            keep[(r["cusip"], r["issueDate"])] = {k: r.get(k, "") for k in FIELDS}
    rows = sorted(keep.values(), key=lambda r: (r["issueDate"], r["cusip"]))
    data = {"source": API, "fetched": fetched.isoformat(), "count": len(rows), "records": rows}
    Path(path).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
    register(path, API, fetched,
             f"TreasuryDirect fixed-coupon note and bond auctions ({len(rows)} records)")
    return len(rows)


def load_snapshot(path: str | Path) -> list[dict]:
    """The records of a snapshot, after checking its hash against the manifest."""
    verify(path)
    return json.loads(Path(path).read_text(encoding="utf-8"))["records"]


if __name__ == "__main__":  # python -m bondengine.instruments.treasury data/snapshots/x.json
    import sys

    out = Path(sys.argv[1])
    records = fetch_records("Note") + fetch_records("Bond")
    print(f"wrote {save_snapshot(out, records, date.today())} records to {out}")
