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
          "Term Sheet & Cash Flows", "planned"),
    Phase(2, "Exact pricing & sensitivities",
          "Decimal engine: price <-> yield, accrued, duration, convexity, DV01, elasticity",
          "Pricer", "planned"),
    Phase(3, "Market data & curves",
          "FRED snapshots, bootstrapped zero curve, NSS fit, spreads, key-rate durations",
          "Market Data & Curves", "planned"),
    Phase(4, "High-throughput batch engine",
          "Vectorised NumPy pricing and risk, checked against the exact engine",
          "Portfolio & Performance", "planned"),
    Phase(5, "Demand elasticity",
          "Treasury auction demand vs. price, by tenor, with confidence intervals",
          "Demand Elasticity", "planned"),
    Phase(6, "Polish", "CLI, README results, layout pass", "All pages", "planned"),
)

# Conventions the engine will support; flipped to True as each one is implemented and tested.
DAY_COUNTS: dict[str, bool] = {
    "30/360 Bond Basis": False,
    "30E/360": False,
    "30E/360 ISDA": False,
    "ACT/360": False,
    "ACT/365F": False,
    "ACT/365L": False,
    "ACT/ACT ICMA": False,
    "ACT/ACT ISDA": False,
}

BUSINESS_DAY_RULES: dict[str, bool] = {
    "Following": False,
    "Modified Following": False,
    "Preceding": False,
    "Unadjusted": False,
}
