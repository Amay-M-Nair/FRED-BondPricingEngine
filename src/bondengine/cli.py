"""Command-line interface: `bondengine <command> ...` (or `python -m bondengine`).

    bondengine price examples/ust_10y.yaml --date 2026-12-04 --yield 4.85%
    bondengine price examples/ust_10y.yaml --date 2026-12-04 --price 99-16+
    bondengine cashflows examples/corporate_30360.yaml --format csv
    bondengine curve --date 2026-12-04 --method monotone-cubic
    bondengine spread examples/ust_10y.yaml --date 2026-12-04 --price 98.5
    bondengine portfolio examples/portfolio.csv --date 2026-12-04 --out results.csv
    bondengine demand
    bondengine snapshots
    bondengine demo

Every result depends only on the inputs and the dated, hash-checked data snapshots: the
valuation date is always given (`--date`), nothing reads the clock, and two runs with the same
arguments print byte-identical output. Text output is for reading; `--format json` (and `csv`
where it fits) is for other programs, with exact decimals as strings.

Exit status: 0 on success, 2 for invalid input (an error message goes to stderr).
"""

import argparse
import csv
import io
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import __version__
from .instruments.termsheet import InstrumentType, TermSheetError, load_termsheet, parse_rate

FORMATS = ("text", "json")


class CliError(Exception):
    """Invalid input: reported on stderr with exit status 2."""


# ---------------------------------------------------------------------------------------------
# Parsing and formatting helpers


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid date {text!r}: use YYYY-MM-DD") from None


def _rate(text: str) -> Decimal:
    try:
        return parse_rate(text)
    except (TermSheetError, ValueError) as err:
        raise argparse.ArgumentTypeError(str(err)) from None


def parse_price(text: str) -> Decimal:
    """A price per 100: decimal (99.53125) or US Treasury 32nds (99-17, 99-17+, 99-172)."""
    text = text.strip()
    if "-" in text[1:]:
        whole, frac = text.split("-", 1)
        plus = frac.endswith("+")
        frac = frac.rstrip("+")
        if not whole.isdigit() or not frac.isdigit() or len(frac) not in (2, 3):
            raise argparse.ArgumentTypeError(f"invalid price {text!r}")
        thirty_seconds = Decimal(frac[:2]) + (Decimal("0.5") if plus else 0)
        if len(frac) == 3:  # third digit: eighths of a 32nd
            thirty_seconds += Decimal(frac[2]) / 8
        if thirty_seconds >= 32:
            raise argparse.ArgumentTypeError(f"invalid price {text!r}: 32nds must be below 32")
        return Decimal(whole) + thirty_seconds / 32
    try:
        return Decimal(text)
    except ArithmeticError:
        raise argparse.ArgumentTypeError(f"invalid price {text!r}") from None


def _method(text: str):
    from .curves.interp import Interpolation

    key = text.strip().lower().replace("_", "-").replace(" ", "-")
    for m in Interpolation:
        if m.value.lower().replace(" ", "-") == key:
            return m
    raise argparse.ArgumentTypeError(
        f"unknown interpolation {text!r}; use one of: "
        + ", ".join(m.value.lower().replace(" ", "-") for m in Interpolation))


def _convention(text: str):
    from .pricing.reference import YieldConvention

    for c in YieldConvention:
        if c.value.lower() == text.strip().lower():
            return c
    raise argparse.ArgumentTypeError(
        f"unknown yield convention {text!r}; use street, treasury, true or compounded")


def dec(x: Decimal, places: int) -> str:
    """A Decimal rounded half-even to `places` (deterministic, no float on the way)."""
    return f"{x.quantize(Decimal(1).scaleb(-places)):f}"


def num(x: float, places: int) -> str:
    return f"{x:.{places}f}"


def table(headers: list[str], rows: list[list[str]], left: int = 1) -> str:
    """Plain-text table: the first `left` columns left-aligned, the rest right-aligned."""
    widths = [max(len(str(v)) for v in col) for col in zip(headers, *rows)]

    def line(values):
        return "  ".join(str(v).ljust(w) if i < left else str(v).rjust(w)
                         for i, (v, w) in enumerate(zip(values, widths))).rstrip()

    return "\n".join([line(headers), line(["-" * w for w in widths])] + [line(r) for r in rows])


def fields(pairs: list[tuple[str, str]]) -> str:
    width = max(len(k) for k, _ in pairs)
    return "\n".join(f"{k.ljust(width)}  {v}" for k, v in pairs)


def as_json(data) -> str:
    def default(o):
        if isinstance(o, (Decimal, date)):
            return str(o)
        raise TypeError(f"not serialisable: {type(o).__name__}")

    return json.dumps(data, indent=2, sort_keys=True, default=default)


def _market(name: str | None):
    from .curves.fred import MarketSnapshot, latest_snapshot, snapshot_paths

    if name is None:
        return MarketSnapshot.load(latest_snapshot())
    for p in snapshot_paths():
        if p.name == name:
            return MarketSnapshot.load(p)
    path = Path(name)
    if path.is_file():  # an outside file, e.g. data supplied for an evaluation
        snap = MarketSnapshot.load(path, registered=False)
        print(f"bondengine: warning: {path.name} is not a registered snapshot; using it as "
              f"given (SHA-256 {snap.sha256[:16]}..., quotes {snap.first_date} to "
              f"{snap.last_date})", file=sys.stderr)
        return snap
    raise CliError(f"no FRED snapshot named {name!r} and no such file; see "
                   "`bondengine snapshots`")


def _known_until(snap) -> date:
    """The last valuation date the snapshot's data serves: the day a registered snapshot was
    downloaded, or for an outside file up to four days after its last row (a weekend and a
    holiday without new quotes)."""
    from datetime import timedelta

    from .curves.fred import SNAPSHOTS
    from .snapshots import read_manifest

    entry = read_manifest(SNAPSHOTS).get(snap.name)
    if entry is not None and entry["sha256"] == snap.sha256:
        return max(snap.last_date, date.fromisoformat(entry["fetched"]))
    return snap.last_date + timedelta(days=4)


def _market_on(snapshot: str | None, day: date):
    """The market data for a valuation date, refusing a date after the data ends: the latest
    quotes would otherwise be used silently, however stale."""
    snap = _market(snapshot)
    limit = _known_until(snap)
    if day > limit:
        raise CliError(f"--date {day} is after the market data in {snap.name} (quotes to "
                       f"{snap.last_date}), so results would use stale quotes. Use a date up "
                       f"to {limit}, or newer data with --snapshot FILE")
    return snap


# ---------------------------------------------------------------------------------------------
# Commands


def cmd_price(args) -> str:
    from .pricing.reference import YieldConvention, price, settlement_date, setup, solve_yield
    from .risk.sensitivity import sensitivities

    ts = load_termsheet(args.termsheet)
    settle = args.settle or settlement_date(ts, args.date)
    floating = ts.type is InstrumentType.FRN
    index = None
    if floating:
        convention = YieldConvention.DISCOUNT_MARGIN
        if args.sofr is not None:
            index, index_note = args.sofr, "given"
        else:
            fixing_day, index = _market_on(args.snapshot, args.date).sofr(args.date)
            index_note = f"FRED fixing of {fixing_day}"
    else:
        convention = args.convention
    s = setup(ts, settle, convention, index_rate=index)
    if args.price is not None:
        y = solve_yield(s, s.accrued + args.price)
    else:
        y = args.yield_
    bp = price(s, y)
    a = sensitivities(bp).analytic
    out = {
        "id": ts.id, "description": ts.description, "trade_date": args.date,
        "settlement": settle, "convention": convention.value,
        ("discount_margin" if floating else "yield"): bp.yield_,
        "clean": bp.clean, "dirty": bp.dirty, "accrued": bp.accrued,
        "accrued_days": s.accrued_days, "ex_coupon": s.ex_coupon,
        "modified_duration": a.modified_duration, "convexity": a.convexity, "dv01": a.dv01,
        "macaulay_duration": a.macaulay_duration, "price_elasticity": a.price_elasticity,
    }
    if floating:
        out["index_rate"] = index
        out["index_source"] = index_note
    if args.format == "json":
        return as_json(out)
    rate_label = "Discount margin" if floating else f"Yield ({convention.value})"
    rows = [
        ("Bond", f"{ts.id}" + (f"  {ts.description}" if ts.description else "")),
        ("Trade date", str(args.date)), ("Settlement", str(settle)),
        (rate_label, f"{dec(bp.yield_ * 100, 10)}%"),
        ("Clean price", dec(bp.clean, 10)), ("Dirty price", dec(bp.dirty, 10)),
        ("Accrued interest", f"{dec(bp.accrued, 10)}  ({s.accrued_days} days"
                             + (", ex-coupon" if s.ex_coupon else "") + ")"),
        ("Modified duration", dec(a.modified_duration, 10)),
        ("Convexity", dec(a.convexity, 10)), ("DV01 (per 100)", dec(a.dv01, 12)),
    ]
    if not floating:
        rows += [("Macaulay duration (y)", dec(a.macaulay_duration, 10)),
                 ("Price elasticity", dec(a.price_elasticity, 10))]
    else:
        rows.insert(4, ("Index (SOFR)", f"{dec(index * 100, 4)}%  ({index_note})"))
    return fields(rows)


def cmd_cashflows(args) -> str:
    from .cashflows import build_cashflows

    table_ = build_cashflows(load_termsheet(args.termsheet))
    if args.format == "csv":
        return table_.to_csv().rstrip("\n")
    rows = table_.rows()
    if args.format == "json":
        return as_json([{k: (str(v) if v is not None else None) for k, v in r.items()}
                        for r in rows])
    return table(
        ["#", "Accrual start", "Accrual end", "Payment", "Year fraction", "Coupon", "Principal"],
        [[str(r["period"]), str(r["accrual_start"]), str(r["accrual_end"]),
          str(r["payment_date"]), f"{float(r['year_fraction']):.10f}",
          "floating" if r["coupon"] is None else dec(r["coupon"], 10), dec(r["principal"], 6)]
         for r in rows], left=4)


def cmd_curve(args) -> str:
    import numpy as np

    from .curves.bootstrap import bootstrap
    from .curves.nss import fit_nss

    quotes = _market_on(args.snapshot, args.date).curve(args.date)
    result = bootstrap(quotes, args.method)
    curve = result.curve
    t = np.array(quotes.times)
    zero_c, zero_s = curve.zero_rate(t), curve.zero_rate(t, 2)
    df, fwd = curve.discount(t), curve.forward_rate(np.minimum(t, t[-1] - 1e-3))
    fit = fit_nss(quotes)
    nodes = [{"tenor": tn.label, "series": tn.series, "years": tn.t, "par": float(y),
              "zero_continuous": float(zc), "zero_semiannual": float(zs),
              "discount_factor": float(d), "forward": float(f), "nss_residual_bp": float(r)}
             for tn, y, zc, zs, d, f, r in zip(quotes.tenors, quotes.par_yields, zero_c, zero_s,
                                               df, fwd, fit.residuals_bp)]
    meta = {"quotes_date": quotes.as_of, "method": args.method.value,
            "max_repricing_error": result.max_repricing_error,
            "nss": dict(zip(("beta0", "beta1", "beta2", "beta3", "tau1", "tau2"),
                            fit.curve.params)) | {"rmse_bp": fit.rmse_bp}}
    if args.format == "json":
        return as_json(meta | {"nodes": nodes})
    if args.format == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(nodes[0]), lineterminator="\n")
        w.writeheader()
        w.writerows({k: (repr(v) if isinstance(v, float) else v) for k, v in n.items()}
                    for n in nodes)
        return buf.getvalue().rstrip("\n")
    head = (f"FRED H.15 quotes of {quotes.as_of} (latest on or before {args.date}); "
            f"{args.method.value.lower()} bootstrap, every quote repriced within "
            f"{result.max_repricing_error:.0e}\n")
    body = table(["Tenor", "Par %", "Zero % (cont.)", "Zero % (s.a.)", "Discount factor",
                  "Forward %", "NSS miss bp"],
                 [[n["tenor"], num(n["par"] * 100, 2), num(n["zero_continuous"] * 100, 6),
                   num(n["zero_semiannual"] * 100, 6), num(n["discount_factor"], 10),
                   num(n["forward"] * 100, 6), num(n["nss_residual_bp"], 3)] for n in nodes])
    p = fit.curve
    tail = (f"\nNelson-Siegel-Svensson: b0 {p.beta0 * 100:.4f}%, b1 {p.beta1 * 100:.4f}%, "
            f"b2 {p.beta2 * 100:.4f}%, b3 {p.beta3 * 100:.4f}%, tau1 {p.tau1:.4f}, "
            f"tau2 {p.tau2:.4f}; RMSE {fit.rmse_bp:.3f} bp")
    return head + body + tail


def _swaps(text: str | None, as_of: date):
    if not text:
        return None
    from fractions import Fraction

    from .curves.fred import CurveQuotes, Tenor

    tenors, rates = [], []
    for item in text.split(","):
        label, _, value = item.partition("=")
        label = label.strip().upper()
        if not label.endswith(("Y", "M")) or not label[:-1].isdigit() or not value:
            raise CliError(f"invalid swap quote {item!r}: use e.g. 5Y=4.10,10Y=4.30")
        years = Fraction(int(label[:-1]), 12 if label.endswith("M") else 1)
        tenors.append(Tenor("", label, years))
        rates.append(parse_rate(value.strip() if value.strip().endswith("%")
                                else value.strip() + "%"))
    pairs = sorted(zip(tenors, rates), key=lambda p: p[0].years)
    return CurveQuotes(as_of, tuple(p[0] for p in pairs), tuple(p[1] for p in pairs))


def cmd_spread(args) -> str:
    from .curves.bootstrap import bootstrap
    from .pricing.reference import settlement_date
    from .pricing.spreads import curve_bond, spreads
    from .risk.keyrate import curve_risk

    ts = load_termsheet(args.termsheet)
    quotes = _market_on(args.snapshot, args.date).curve(args.date)
    settle = settlement_date(ts, args.date)
    bond = curve_bond(ts, settle)
    curve = bootstrap(quotes, args.method).curve
    s = spreads(bond, curve, quotes, float(args.price), _swaps(args.swaps, quotes.as_of))
    risk = curve_risk(bond, quotes, args.method, s.z_spread)
    out = {"id": ts.id, "settlement": settle, "quotes_date": quotes.as_of,
           "method": args.method.value, "clean_price": args.price,
           "curve_clean": s.model_clean, "yield": s.yield_, "z_spread": s.z_spread,
           "g_spread": s.g_spread, "benchmark_yield": s.benchmark_yield,
           "i_spread": s.i_spread, "swap_rate": s.swap_rate,
           "effective_duration": risk.effective_duration,
           "effective_convexity": risk.effective_convexity,
           "twist_duration": risk.twist_duration,
           "key_rate_durations": {k.label: k.duration for k in risk.key_rates}}
    if args.format == "json":
        return as_json(out)

    def bp(x):
        return "-" if x is None else f"{x * 1e4:.4f} bp"

    head = fields([
        ("Bond", ts.id + (f"  {ts.description}" if ts.description else "")),
        ("Settlement", str(settle)),
        ("Curve", f"FRED quotes of {quotes.as_of}, {args.method.value.lower()}"),
        ("Market clean price", str(args.price)),
        ("Curve clean price", num(s.model_clean, 8)),
        ("Yield (street)", f"{s.yield_ * 100:.8f}%"),
        ("Z-spread", bp(s.z_spread)),
        ("G-spread", f"{bp(s.g_spread)}  (Treasury {s.benchmark_yield * 100:.4f}% at "
                     f"{s.years:.3f} years)"),
        ("I-spread", bp(s.i_spread) if s.i_spread is not None
         else "- (give swap rates with --swaps)"),
        ("Effective duration", num(risk.effective_duration, 6)),
        ("Effective convexity", num(risk.effective_convexity, 4)),
        ("Twist duration 2Y-10Y", num(risk.twist_duration, 6)),
    ])
    krd = table(["Key rate", "Duration", "KR01 (per 100)"],
                [[k.label, num(k.duration, 6), num(k.kr01, 8)] for k in risk.key_rates])
    return head + "\n\n" + krd


def cmd_portfolio(args) -> str:
    import numpy as np

    from .batch.build import FixedRateBook
    from .batch.portfolio import analyse_book, book_key_rates, decode_text, parse_portfolio_csv
    from .conventions import get_calendar
    from .curves.bootstrap import bootstrap

    try:
        data = Path(args.file).read_bytes()
    except FileNotFoundError:
        raise
    except OSError as err:
        raise CliError(f"cannot read {args.file}: {err.strerror}") from None
    quotes = _market_on(args.snapshot, args.date).curve(args.date)
    settle = get_calendar(FixedRateBook.calendar).advance(args.date, 1)
    parsed = parse_portfolio_csv(decode_text(data), settle)
    for message in parsed.skipped:
        print(f"bondengine portfolio: warning: skipped {message}", file=sys.stderr)
    if len(parsed.book) == 0:
        raise CliError(f"{args.file}: no bond left to price")
    book, clean, yields = parsed.book, parsed.clean, parsed.yields
    curve = bootstrap(quotes, args.method).curve
    result = analyse_book(book, settle, clean=clean, yields=yields, curve=curve)
    summary = result.summary()
    if args.out:
        frame = result.frame()
        frame.to_csv(args.out, index=False, lineterminator="\n", float_format="%.12g")
    kr = (book_key_rates(book, settle, quotes, args.method, result.z_spread)
          if args.key_rates else None)
    if args.format == "json":
        out = {"settlement": settle, "quotes_date": quotes.as_of, "summary": summary}
        if kr is not None:
            out["key_rate_durations"] = dict(zip(kr.labels, kr.portfolio.tolist()))
        return as_json(out)
    text = fields([
        ("Bonds", f"{summary['bonds']:,}"), ("Settlement", str(settle)),
        ("Curve", f"FRED quotes of {quotes.as_of}, {args.method.value.lower()}"),
        ("Face", f"{summary['face']:,.2f}"), ("Market value", f"{summary['market_value']:,.2f}"),
        ("Yield (MV-weighted)", f"{summary['yield'] * 100:.6f}%"),
        ("Modified duration", num(summary["modified_duration"], 6)),
        ("Convexity", num(summary["convexity"], 4)),
        ("DV01", f"{summary['dv01']:,.2f}"),
        ("Z-spread (MV-weighted)", "-" if np.isnan(summary["z_spread"])
         else f"{summary['z_spread'] * 1e4:.4f} bp"),
    ])
    if kr is not None:
        text += "\n\n" + table(["Key rate", "Duration", "KR01"],
                               [[label, num(d, 6), f"{k:,.2f}"]
                                for label, d, k in zip(kr.labels, kr.portfolio, kr.kr01)])
    if args.out:
        text += f"\n\nPer-bond results written to {args.out}"
    return text


def cmd_demand(args) -> str:
    import numpy as np

    from .demand.data import load_auctions
    from .demand.model import build_dataset, estimate_all

    df = build_dataset(load_auctions(), _market(args.snapshot))
    results = estimate_all(df)
    rows = [{"sample": s.sample, "auctions": s.n,
             "pct_demand_per_bp": s.semi_elasticity.value,
             "pct_demand_per_bp_ci": [s.semi_elasticity.low, s.semi_elasticity.high],
             "price_elasticity": -s.elasticity.value,
             "price_elasticity_ci": [-s.elasticity.high, -s.elasticity.low]}
            for s in results.schedules]
    drivers = {name: dict(zip(("coef", "se", "ci_low", "ci_high", "p"),
                              results.drivers.get(name)))
               for name in ("volatility_bp", "log_offering", "market_yield_pct", "reopening")}
    if args.format == "json":
        return as_json({"bid_schedule": rows, "drivers": drivers})
    head = (f"{len(df):,} Treasury note and bond auctions, {df['auction_date'].min()} to "
            f"{df['auction_date'].max()}: slope of each auction's bid schedule between its "
            "median and high yields (geometric means, 95% CI)\n")
    body = table(["Sample", "Auctions", "% demand per bp", "95% CI", "Price elasticity",
                  "95% CI"],
                 [[r["sample"], str(r["auctions"]), num(r["pct_demand_per_bp"], 2),
                   f"{r['pct_demand_per_bp_ci'][0]:.2f} to {r['pct_demand_per_bp_ci'][1]:.2f}",
                   num(r["price_elasticity"], 1),
                   f"{r['price_elasticity_ci'][0]:.1f} to {r['price_elasticity_ci'][1]:.1f}"]
                  for r in rows])
    labels = {"volatility_bp": ("Volatility +1 bp a day", 1.0),
              "log_offering": ("Auction 10% larger", float(np.log(1.1))),
              "market_yield_pct": ("Rates +1 percentage point", 1.0),
              "reopening": ("Reopening (vs new issue)", 1.0)}
    eff = table(["Change", "Effect on % per bp", "95% CI", "p"],
                [[labels[k][0], f"{(np.exp(v['coef'] * labels[k][1]) - 1) * 100:+.1f}%",
                  f"{(np.exp(v['ci_low'] * labels[k][1]) - 1) * 100:+.1f}% to "
                  f"{(np.exp(v['ci_high'] * labels[k][1]) - 1) * 100:+.1f}%", f"{v['p']:.4f}"]
                 for k, v in drivers.items()])
    return head + body + "\n\nWhat moves it (tenor and year effects, robust errors)\n" + eff


def cmd_snapshots(args) -> str:
    from .snapshots import SnapshotError, read_manifest, sha256

    directory = Path(__file__).resolve().parents[2] / "data" / "snapshots"
    files = read_manifest(directory)
    rows, bad = [], 0
    for name, entry in files.items():
        path = directory / name
        if not path.exists():
            status, bad = "missing", bad + 1
        elif sha256(path) != entry["sha256"]:
            status, bad = "HASH MISMATCH", bad + 1
        else:
            status = "ok"
        rows.append([name, entry["fetched"], f"{entry['bytes']:,}", entry["sha256"][:16],
                     status])
    if args.format == "json":
        return as_json({name: entry | {"status": row[-1]}
                        for (name, entry), row in zip(files.items(), rows)})
    text = table(["Snapshot", "Fetched", "Bytes", "SHA-256", "Status"], rows, left=2)
    if bad:
        raise SnapshotError(text + f"\n\n{bad} snapshot(s) failed verification")
    return text


# ---------------------------------------------------------------------------------------------


def cmd_demo(args) -> int:
    from .demo import run

    if args.bonds < 1:
        raise CliError("--bonds must be at least 1")
    _market_on(None, args.date)  # the demo uses the latest registered snapshot
    return run(args.date, args.bonds, args.seed, Path(args.out))


def build_parser() -> argparse.ArgumentParser:
    from .pricing.reference import YieldConvention
    from .curves.interp import Interpolation

    parser = argparse.ArgumentParser(
        prog="bondengine", description="Deterministic, high-precision bond pricing engine.")
    parser.add_argument("--version", action="version", version=f"bondengine {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    def add(name: str, help_: str, formats=FORMATS):
        p = sub.add_parser(name, help=help_, description=help_)
        p.add_argument("--format", choices=formats, default="text")
        return p

    def market(p):
        p.add_argument("--snapshot", metavar="NAME_OR_FILE",
                       help="a registered FRED snapshot's name (default: the latest), or the "
                            "path of any CSV in the same format (date, DGS1MO..DGS30, SOFR "
                            "in percent)")

    def method(p):
        p.add_argument("--method", type=_method, default=Interpolation.MONOTONE_CUBIC,
                       help="curve interpolation: linear-zero, log-linear-discount or "
                            "monotone-cubic (default)")

    p = add("price", "Price, yield, accrued interest and risk of a term sheet.")
    p.add_argument("termsheet", help="YAML term sheet")
    p.add_argument("--date", type=_date, required=True, help="trade date, YYYY-MM-DD")
    p.add_argument("--settle", type=_date, help="settlement date (default: trade date plus "
                                                "the term sheet's settlement days)")
    given = p.add_mutually_exclusive_group(required=True)
    given.add_argument("--yield", dest="yield_", type=_rate, metavar="RATE",
                       help="yield (or an FRN's discount margin), e.g. 4.25%% or 0.0425")
    given.add_argument("--price", type=parse_price,
                       help="clean price per 100, e.g. 99.53125 or 99-17 in 32nds")
    p.add_argument("--convention", type=_convention, default=YieldConvention.STREET,
                   help="street (default), treasury, true or compounded")
    p.add_argument("--sofr", type=_rate, help="FRN index level (default: FRED's SOFR)")
    market(p)
    p.set_defaults(run=cmd_price)

    p = add("cashflows", "The cash-flow schedule of a term sheet.", FORMATS + ("csv",))
    p.add_argument("termsheet", help="YAML term sheet")
    p.set_defaults(run=cmd_cashflows)

    p = add("curve", "Bootstrapped Treasury curve and NSS fit from FRED.", FORMATS + ("csv",))
    p.add_argument("--date", type=_date, required=True, help="valuation date, YYYY-MM-DD")
    method(p)
    market(p)
    p.set_defaults(run=cmd_curve)

    p = add("spread", "Z-, G- and I-spreads and key-rate durations of a bond at a price.")
    p.add_argument("termsheet", help="YAML term sheet")
    p.add_argument("--date", type=_date, required=True, help="trade date, YYYY-MM-DD")
    p.add_argument("--price", type=parse_price, required=True, help="market clean price")
    p.add_argument("--swaps", help="swap rates for the I-spread, e.g. 2Y=4.0,5Y=4.1,10Y=4.3")
    method(p)
    market(p)
    p.set_defaults(run=cmd_spread)

    p = add("portfolio", "Batch-price a portfolio CSV on the FRED curve.")
    p.add_argument("file", help="portfolio CSV (see examples/portfolio.csv)")
    p.add_argument("--date", type=_date, required=True, help="trade date, YYYY-MM-DD")
    p.add_argument("--out", help="write per-bond results to this CSV")
    p.add_argument("--key-rates", action="store_true", help="portfolio key-rate durations")
    method(p)
    market(p)
    p.set_defaults(run=cmd_portfolio)

    p = add("demand", "Price elasticity of demand at Treasury auctions.")
    market(p)
    p.set_defaults(run=cmd_demand)

    p = add("snapshots", "List the data snapshots and verify their SHA-256 hashes.")
    p.set_defaults(run=cmd_snapshots)

    p = sub.add_parser("demo", help="End-to-end run on the sample data, checking invariants.",
                       description="Price the examples, curves, a portfolio, a random book and "
                                   "the auction data, checking the engine's invariants; exit "
                                   "status 1 if any check fails.")
    p.add_argument("--date", type=_date, default=date(2026, 12, 4),
                   help="valuation date (default 2026-12-04)")
    p.add_argument("--bonds", type=int, default=100_000, help="random book size (default 100,000)")
    p.add_argument("--seed", type=int, default=2026, help="random book seed (default 2026)")
    p.add_argument("--out", default="out", help="directory for the report (default out)")
    p.set_defaults(run=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    from .curves.fred import MarketDataError
    from .pricing.reference import PricingError
    from .snapshots import SnapshotError

    args = build_parser().parse_args(argv)
    try:
        output = args.run(args)
    except (CliError, TermSheetError, PricingError, MarketDataError, SnapshotError,
            ValueError) as err:
        print(f"bondengine {args.command}: error: {err}", file=sys.stderr)
        return 2
    except FileNotFoundError as err:
        print(f"bondengine {args.command}: error: {err.filename}: no such file", file=sys.stderr)
        return 2
    if isinstance(output, int):  # demo prints as it goes and returns its exit status
        return output
    sys.stdout.write(output + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
