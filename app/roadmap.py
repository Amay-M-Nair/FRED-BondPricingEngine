"""Project roadmap shown on the Home page. Update a phase's status as it lands."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Phase:
    number: int
    name: str
    engine: str
    page: str
    status: str  # "done", "in progress" or "planned"


PHASES: tuple[Phase, ...] = (
    Phase(0, "Setup", "Repo, environment, test harness, app shell", "Home", "done"),
    Phase(1, "Conventions & cash flows",
          "Calendars, business-day rules, day counts, schedules with stubs, term sheets",
          "Term Sheet & Cash Flows", "done"),
    Phase(2, "Exact pricing & sensitivities",
          "Decimal engine: price <-> yield, accrued, duration, convexity, DV01, elasticity",
          "Pricer", "done"),
    Phase(3, "Market data & curves",
          "FRED snapshots, bootstrapped zero curve, NSS fit, spreads, key-rate durations",
          "Market Data & Curves", "done"),
    Phase(4, "High-throughput batch engine",
          "Vectorised NumPy pricing and risk, checked against the exact engine",
          "Portfolio & Performance", "done"),
    Phase(5, "Demand elasticity",
          "Treasury auction demand vs. price, by tenor, with confidence intervals",
          "Demand Elasticity", "done"),
    Phase(6, "Interface & write-up", "CLI, examples, README results, layout pass",
          "All pages", "done"),
)

# Conventions the engine supports; True once implemented and tested against QuantLib.
DAY_COUNTS: dict[str, bool] = {
    "30/360 Bond Basis": True,
    "30E/360": True,
    "30E/360 ISDA": True,
    "ACT/360": True,
    "ACT/365F": True,
    "ACT/365L": True,
    "ACT/ACT ICMA": True,
    "ACT/ACT ISDA": True,
}

BUSINESS_DAY_RULES: dict[str, bool] = {
    "Following": True,
    "Modified Following": True,
    "Preceding": True,
    "Unadjusted": True,
}
