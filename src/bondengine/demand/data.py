"""US Treasury auction results: who bid how much, and at what yield.

Source: fiscaldata.treasury.gov ("Treasury Securities Auctions Data", free, no key), which
publishes every auction with the amounts offered, tendered and accepted, the bid-to-cover
ratio, the bidder groups, and the high (stop-out) yield and price.

`build_snapshot` downloads the fixed-coupon nominal notes and bonds (no bills, FRNs or TIPS),
keeps the fields used here as the exact strings published, writes a dated JSON file to
`data/snapshots/` and records its SHA-256 in the manifest. `load_auctions` checks the hash and
parses the records; tests and the app never touch the network.

Amounts are in dollars. Yields are decimals (0.04125 = 4.125%). Treasury's totals include
amounts the Federal Reserve rolls over for its own account (SOMA), which are not bids: demand
here is measured net of them, as in Treasury's bid-to-cover ratio,
(tendered - SOMA) / (accepted - SOMA).
"""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..numeric import CONTEXT
from ..snapshots import register, verify

API = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/"
       "auctions_query")
ROOT = Path(__file__).resolve().parents[3]
SNAPSHOTS = ROOT / "data" / "snapshots"
SNAPSHOT_PREFIX = "fiscaldata_auctions_"

FIELDS = ("cusip", "security_type", "security_term", "original_security_term", "reopening",
          "auction_date", "issue_date", "maturity_date", "dated_date", "original_dated_date",
          "int_rate", "high_yield", "low_yield", "avg_med_yield", "high_price", "price_per100",
          "accrued_int_per100", "accrued_int_per1000", "adj_accrued_int_per1000",
          "offering_amt", "total_tendered", "total_accepted", "comp_tendered", "comp_accepted",
          "noncomp_accepted", "bid_to_cover_ratio", "direct_bidder_accepted",
          "indirect_bidder_accepted", "primary_dealer_accepted", "soma_accepted",
          "fima_noncomp_accepted", "first_int_period", "int_payment_frequency",
          "floating_rate", "inflation_index_security")

TENORS = ("2-Year", "3-Year", "5-Year", "7-Year", "10-Year", "20-Year", "30-Year")
TENOR_YEARS = {t: int(t.split("-")[0]) for t in TENORS}


class AuctionDataError(ValueError):
    pass


@dataclass(frozen=True)
class Auction:
    cusip: str
    tenor: str  # original term, e.g. "10-Year" (a reopening keeps its original term)
    reopening: bool
    auction_date: date
    issue_date: date
    maturity_date: date
    dated_date: date
    coupon: Decimal  # decimal
    high_yield: Decimal  # decimal: the clearing (stop-out) yield
    median_yield: Decimal  # half the accepted competitive amount was bid at or below this
    low_yield: Decimal  # the lowest accepted competitive bid
    high_price: Decimal  # clean, per 100
    accrued: Decimal | None  # accrued interest per 100 paid at issue, if published
    offering: Decimal  # dollars
    tendered: Decimal  # total tendered, dollars (includes the Federal Reserve's SOMA)
    accepted: Decimal  # total accepted, dollars (includes SOMA)
    soma: Decimal  # accepted for the Federal Reserve's own account (rollovers, not bids)
    competitive_tendered: Decimal
    competitive_accepted: Decimal
    bid_to_cover: Decimal
    direct: Decimal  # competitive amounts accepted by bidder group
    indirect: Decimal
    dealers: Decimal

    @property
    def public_tendered(self) -> Decimal:
        """Bids from the public: total tendered less the Federal Reserve's SOMA amount."""
        return self.tendered - self.soma

    @property
    def public_accepted(self) -> Decimal:
        return self.accepted - self.soma

    @property
    def years_to_maturity(self) -> float:
        return (self.maturity_date - self.issue_date).days / 365.25


def _number(text: str) -> Decimal | None:
    return None if text in ("", "null", None) else CONTEXT.create_decimal(text)


def is_usable(record: dict) -> bool:
    """A completed auction of a fixed-coupon nominal note or bond of a standard tenor."""
    return (record.get("security_type") in ("Note", "Bond")
            and record.get("floating_rate") == "No"
            and record.get("inflation_index_security") == "No"
            and (record.get("original_security_term") or record.get("security_term")) in TENORS
            and _number(record.get("high_yield")) is not None
            and _number(record.get("total_tendered")) is not None)


def _accrued(record: dict) -> Decimal | None:
    """Published accrued interest per 100: fiscaldata reports it per 100 or per 1,000
    depending on the record, and not at all for many new issues."""
    per100 = _number(record.get("accrued_int_per100"))
    if per100 is not None:
        return per100
    for key in ("accrued_int_per1000", "adj_accrued_int_per1000"):
        per1000 = _number(record.get(key))
        if per1000 is not None:
            return CONTEXT.divide(per1000, Decimal(10))
    return None


def auction_from_record(record: dict) -> Auction:
    def day(key: str) -> date:
        return date.fromisoformat(record[key])

    def num(key: str) -> Decimal:
        value = _number(record.get(key))
        if value is None:
            raise AuctionDataError(f"{record.get('cusip')} {record.get('auction_date')}: "
                                   f"no {key}")
        return value

    hundred = Decimal(100)
    return Auction(
        cusip=record["cusip"],
        tenor=record.get("original_security_term") or record["security_term"],
        reopening=record.get("reopening") == "Yes",
        auction_date=day("auction_date"),
        issue_date=day("issue_date"),
        maturity_date=day("maturity_date"),
        dated_date=date.fromisoformat(record.get("original_dated_date")
                                      if record.get("original_dated_date") not in ("", "null")
                                      else record["dated_date"]),
        coupon=CONTEXT.divide(num("int_rate"), hundred),
        high_yield=CONTEXT.divide(num("high_yield"), hundred),
        median_yield=CONTEXT.divide(num("avg_med_yield"), hundred),
        low_yield=CONTEXT.divide(num("low_yield"), hundred),
        high_price=num("high_price") if _number(record.get("high_price")) is not None
        else num("price_per100"),
        accrued=_accrued(record),
        offering=num("offering_amt"),
        tendered=num("total_tendered"),
        accepted=num("total_accepted"),
        soma=_number(record.get("soma_accepted")) or Decimal(0),
        competitive_tendered=num("comp_tendered"),
        competitive_accepted=num("comp_accepted"),
        bid_to_cover=num("bid_to_cover_ratio"),
        direct=_number(record.get("direct_bidder_accepted")) or Decimal(0),
        indirect=_number(record.get("indirect_bidder_accepted")) or Decimal(0),
        dealers=_number(record.get("primary_dealer_accepted")) or Decimal(0),
    )


def snapshot_paths(directory: str | Path = SNAPSHOTS) -> list[Path]:
    return sorted(Path(directory).glob(f"{SNAPSHOT_PREFIX}*.json"))


def load_auctions(path: str | Path | None = None) -> list[Auction]:
    """Every usable auction in a snapshot (hash-checked), oldest first."""
    if path is None:
        paths = snapshot_paths()
        if not paths:
            raise AuctionDataError(f"no auction snapshot in {SNAPSHOTS}")
        path = paths[-1]
    verify(path)
    records = json.loads(Path(path).read_text(encoding="utf-8"))["records"]
    auctions = [auction_from_record(r) for r in records if is_usable(r)]
    return sorted(auctions, key=lambda a: (a.auction_date, a.tenor, a.cusip))


# ---------------------------------------------------------------------------------------------
# Download (only when building a snapshot)


def fetch_records(start: date, end: date, *, page_size: int = 1000, timeout: float = 120
                  ) -> list[dict]:
    """Every note and bond auction from `start` to `end`, all pages."""
    import requests

    out, page = [], 1
    while True:
        response = requests.get(API, timeout=timeout, params={
            "filter": f"security_type:in:(Note,Bond),auction_date:gte:{start},"
                      f"auction_date:lte:{end}",
            "sort": "auction_date,cusip", "page[size]": page_size, "page[number]": page})
        response.raise_for_status()
        body = response.json()
        out += body["data"]
        if page >= body["meta"]["total-pages"]:
            return out
        page += 1


def build_snapshot(path: str | Path, start: date, end: date, fetched: date) -> int:
    """Download, keep the usable auctions' FIELDS, write JSON and register its hash."""
    records = [{k: r.get(k, "") for k in FIELDS} for r in fetch_records(start, end)]
    keep = sorted((r for r in records if is_usable(r)),
                  key=lambda r: (r["auction_date"], r["cusip"]))
    body = {"source": API, "fetched": fetched.isoformat(), "start": start.isoformat(),
            "end": end.isoformat(), "count": len(keep), "records": keep}
    path = Path(path)
    path.write_text(json.dumps(body, indent=1) + "\n", encoding="utf-8", newline="\n")
    register(path, API, fetched, f"fiscaldata.treasury.gov fixed-coupon note and bond "
                                 f"auctions with demand, {start} to {end} ({len(keep)} records)")
    return len(keep)


if __name__ == "__main__":  # python -m bondengine.demand.data 2012-01-01 2026-12-04
    import sys

    first, last = (date.fromisoformat(a) for a in sys.argv[1:3])
    target = SNAPSHOTS / f"{SNAPSHOT_PREFIX}{last}.json"
    print(f"wrote {build_snapshot(target, first, last, date.today())} auctions to {target}")
