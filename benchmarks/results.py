"""The headline results shown on the app's Home page: `python -m benchmarks.results`.

Recomputes them from the data snapshots and writes reports/results.json, recording each
snapshot's SHA-256 so the app can tell when the data has changed since the report was made.

- auctions: how many auctions' published prices the exact engine reproduces to six decimals
- demand: the pooled and per-tenor bid-schedule semi-elasticities (% demand per bp)
"""

import json
from datetime import date
from pathlib import Path

from bondengine.curves.fred import MarketSnapshot, latest_snapshot
from bondengine.demand.data import load_auctions, snapshot_paths
from bondengine.demand.model import build_dataset, estimate_all
from bondengine.snapshots import sha256

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports" / "results.json"
SNAPSHOTS = ROOT / "data" / "snapshots"


def compute() -> dict:
    auction_path = snapshot_paths()[-1]
    market_path = latest_snapshot(SNAPSHOTS)
    df = build_dataset(load_auctions(auction_path), MarketSnapshot.load(market_path))
    results = estimate_all(df)
    pooled, tenors = results.schedules[0], results.schedules[1:]
    return {
        "snapshots": {p.name: sha256(p) for p in (auction_path, market_path)},
        "auctions": {
            "count": len(df),
            "reproduced": int((df["engine_price"] == df["published_price"]).sum()),
            "first": df["auction_date"].min().isoformat(),
            "last": df["auction_date"].max().isoformat(),
        },
        "demand": {
            "pooled_pct_per_bp": pooled.semi_elasticity.value,
            "by_tenor_pct_per_bp": {s.sample: s.semi_elasticity.value for s in tenors},
        },
    }


def main() -> None:
    report = {"date": date.today().isoformat()} | compute()
    REPORT.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {REPORT}")


if __name__ == "__main__":
    main()
