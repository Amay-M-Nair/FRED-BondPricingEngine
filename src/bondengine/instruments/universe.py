"""Every fixed-coupon US Treasury note and bond, as known on any date since 2012.

Three hash-checked snapshots together cover every auction that matters for a valuation date from
2012 on:

- `fiscaldata_securities_*.json`: auctions from 1979 to 2011 of securities that were still
  outstanding on 1 January 2012 (fiscaldata.treasury.gov);
- `fiscaldata_auctions_*.json`: every auction since 2012, the demand-analysis snapshot;
- `treasurydirect_auctions_*.json`: TreasuryDirect's most recent auctions, which fill in the
  weeks fiscaldata has not published yet.

Records are merged into TreasuryDirect's field names, one per auction (CUSIP and issue date),
so `termsheet_from_record` and `auction_from_record` read them all. On a given day only what was
known then is used: a security counts as outstanding once it has been issued and until it
matures, and its "last auction" is the last one held on or before that day.
"""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..snapshots import register, verify
from .treasury import TreasuryAuction, auction_from_record, load_snapshot

ROOT = Path(__file__).resolve().parents[3]
SNAPSHOTS = ROOT / "data" / "snapshots"
HISTORY_PREFIX = "fiscaldata_securities_"
AUCTIONS_PREFIX = "fiscaldata_auctions_"
TREASURYDIRECT_PREFIX = "treasurydirect_auctions_"
HISTORY_START, HISTORY_END = date(1979, 1, 1), date(2011, 12, 31)

# fiscaldata fields kept in the history snapshot (exact published strings).
HISTORY_FIELDS = (
    "cusip", "security_type", "security_term", "original_security_term", "reopening",
    "auction_date", "issue_date", "maturity_date", "dated_date", "original_dated_date",
    "int_rate", "high_yield", "high_price", "price_per100", "accrued_int_per100",
    "accrued_int_per1000", "adj_accrued_int_per1000", "first_int_period",
    "first_int_payment_date", "int_payment_frequency", "floating_rate",
    "inflation_index_security", "callable")


def _text(value) -> str:
    return "" if value in (None, "null") else str(value)


def from_fiscaldata(r: dict) -> dict:
    """A fiscaldata auction record in TreasuryDirect's field names."""
    if _text(r.get("accrued_int_per100")):
        accrued, per = r["accrued_int_per100"], "100"
    elif _text(r.get("accrued_int_per1000")) or _text(r.get("adj_accrued_int_per1000")):
        accrued, per = _text(r.get("accrued_int_per1000")) or r["adj_accrued_int_per1000"], "1000"
    else:
        accrued, per = "", ""
    return {
        "cusip": r["cusip"], "type": r["security_type"], "securityTerm": r["security_term"],
        "originalSecurityTerm": _text(r.get("original_security_term")),
        "reopening": r.get("reopening", "No"), "interestRate": r["int_rate"],
        "datedDate": _text(r.get("dated_date")),
        "originalDatedDate": _text(r.get("original_dated_date")),
        "issueDate": r["issue_date"], "maturityDate": r["maturity_date"],
        "competitiveAuctionCloseDate": r["auction_date"],
        "firstInterestPaymentLength": _text(r.get("first_int_period")) or "Normal",
        "frequencyOfInterestPayments": r.get("int_payment_frequency", ""),
        "highYield": r["high_yield"],
        "highPrice": _text(r.get("high_price")) or _text(r.get("price_per100")),
        "accruedInterest": accrued, "accruedInterestPerAmount": per,
        "floatingRate": r.get("floating_rate", "No"),
        "inflationProtected": r.get("inflation_index_security", "No"),
        "callable": _text(r.get("callable")) or "No",
    }


def _latest(directory: Path, prefix: str) -> Path | None:
    paths = sorted(directory.glob(f"{prefix}*.json"))
    return paths[-1] if paths else None


def _records(path: Path) -> list[dict]:
    verify(path)
    return json.loads(path.read_text(encoding="utf-8"))["records"]


def load_universe(directory: str | Path = SNAPSHOTS) -> list[dict]:
    """Every fixed-coupon note and bond auction in the snapshots, TreasuryDirect field names,
    oldest issue first. Where two snapshots have the same auction, TreasuryDirect's is kept."""
    directory = Path(directory)
    merged: dict[tuple[str, str], dict] = {}
    for prefix in (HISTORY_PREFIX, AUCTIONS_PREFIX):
        if (path := _latest(directory, prefix)) is not None:
            for r in _records(path):
                merged[(r["cusip"], r["issue_date"][:10])] = from_fiscaldata(r)
    if (path := _latest(directory, TREASURYDIRECT_PREFIX)) is not None:
        for r in load_snapshot(path):
            merged[(r["cusip"], r["issueDate"][:10])] = r
    usable = [r for r in merged.values()
              if r["type"] in ("Note", "Bond") and r.get("floatingRate") == "No"
              and r.get("inflationProtected") == "No" and r.get("callable", "No") == "No"
              and r.get("frequencyOfInterestPayments") == "Semi-Annual"]
    return sorted(usable, key=lambda r: (r["issueDate"][:10], r["cusip"]))


@dataclass(frozen=True)
class Outstanding:
    """A security outstanding on a day: its last auction known then, and how many there were."""

    record: dict
    first_issue: date
    auctions: int

    @property
    def auction(self) -> TreasuryAuction:
        return auction_from_record(self.record)


def outstanding(records: list[dict], settlement: date, known_on: date | None = None
                ) -> dict[str, Outstanding]:
    """CUSIP -> the securities already issued on `settlement` that mature after it.

    Only auctions held on or before `known_on` (default: the settlement date) are used, so
    nothing from after the valuation date leaks in. Securities whose terms the engine does not
    map (odd first coupons, none of them outstanding since 2012) are left out.
    """
    known_on = known_on or settlement
    out: dict[str, Outstanding] = {}
    first: dict[str, date] = {}
    for r in records:
        issued = date.fromisoformat(r["issueDate"][:10])
        if issued > settlement or date.fromisoformat(r["competitiveAuctionCloseDate"][:10]) \
                > known_on:
            continue
        if date.fromisoformat(r["maturityDate"][:10]) <= settlement:
            continue
        cusip = r["cusip"]
        first[cusip] = min(first.get(cusip, issued), issued)
        count = out[cusip].auctions + 1 if cusip in out else 1
        out[cusip] = Outstanding(r, first[cusip], count)
    usable = {}
    for cusip, o in out.items():
        try:
            o.auction  # noqa: B018 - checks the record maps to a term sheet
        except ValueError:
            continue
        usable[cusip] = o
    return usable


# ---------------------------------------------------------------------------------------------
# Download (only when building the history snapshot)


def build_history_snapshot(path: str | Path, fetched: date, start: date = HISTORY_START,
                           end: date = HISTORY_END) -> int:
    """Auctions from `start` to `end` of fixed-coupon notes and bonds maturing after `end`."""
    from ..demand.data import fetch_records

    return write_history_snapshot(path, fetch_records(start, end), fetched, start, end)


def write_history_snapshot(path: str | Path, records: list[dict], fetched: date,
                           start: date = HISTORY_START, end: date = HISTORY_END) -> int:
    """Keep the downloaded `records` that matter, write JSON and register its hash."""
    from ..demand.data import API

    keep = {}
    for r in records:
        if (r.get("floating_rate") == "No" and r.get("inflation_index_security") == "No"
                and r.get("maturity_date", "") > end.isoformat()):
            keep[(r["cusip"], r["issue_date"])] = {k: r.get(k, "") for k in HISTORY_FIELDS}
    rows = sorted(keep.values(), key=lambda r: (r["issue_date"], r["cusip"]))
    body = {"source": API, "fetched": fetched.isoformat(), "start": start.isoformat(),
            "end": end.isoformat(), "count": len(rows), "records": rows}
    path = Path(path)
    path.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8", newline="\n")
    register(path, API, fetched,
             f"fiscaldata.treasury.gov fixed-coupon note and bond auctions, {start} to {end}, "
             f"of securities outstanding after {end} ({len(rows)} records)")
    return len(rows)


if __name__ == "__main__":  # python -m bondengine.instruments.universe
    target = SNAPSHOTS / f"{HISTORY_PREFIX}{HISTORY_END}.json"
    print(f"wrote {build_history_snapshot(target, date.today())} records to {target}")
