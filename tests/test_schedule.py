"""Coupon schedules: randomised comparison with QuantLib's Schedule, plus structural properties."""

import itertools
from datetime import date, timedelta

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st
from ql_oracle import CALENDARS as QL_CALENDARS
from ql_oracle import CONVENTIONS, pd, qd, ql

from bondengine.conventions import CALENDARS, BusinessDayConvention, Frequency, get_calendar
from bondengine.conventions.dates import add_months, end_of_month, is_end_of_month
from bondengine.schedule import StubType, generate_schedule, parse_stub

GOV = get_calendar("US Government Bond")
U = BusinessDayConvention.UNADJUSTED
COUPON_FREQUENCIES = [Frequency.ANNUAL, Frequency.SEMIANNUAL, Frequency.QUARTERLY,
                      Frequency.MONTHLY]


@st.composite
def schedule_inputs(draw, explicit_dates: bool = True):
    effective = draw(st.dates(min_value=date(1985, 1, 1), max_value=date(2060, 12, 31)))
    frequency = draw(st.sampled_from(COUPON_FREQUENCIES))
    periods = draw(st.integers(1, 60))
    maturity = add_months(effective, periods * frequency.months)
    maturity += timedelta(days=draw(st.sampled_from([0, 0, 0]) | st.integers(-80, 80)))
    if draw(st.integers(0, 4)) == 0:
        maturity = end_of_month(maturity)
    assume(maturity > effective + timedelta(days=10))
    stub = draw(st.sampled_from(list(StubType)))
    first = next_to_last = None
    span = (maturity - effective).days
    if explicit_dates and draw(st.integers(0, 3)) == 0:
        offset = draw(st.integers(10, max(11, int(span * 0.6))))
        if stub.backward:
            first = effective + timedelta(days=offset)
        else:
            next_to_last = maturity - timedelta(days=offset)
    return dict(
        effective=effective, maturity=maturity, frequency=frequency, stub=stub,
        calendar=draw(st.sampled_from(list(CALENDARS))),
        convention=draw(st.sampled_from(list(BusinessDayConvention))),
        termination_convention=draw(st.sampled_from(list(BusinessDayConvention))),
        end_of_month=draw(st.booleans()), first_date=first, next_to_last_date=next_to_last,
    )


def _generate(inputs):
    kw = dict(inputs)
    kw["calendar"] = CALENDARS[kw["calendar"]]
    effective, maturity, frequency = kw.pop("effective"), kw.pop("maturity"), kw.pop("frequency")
    return generate_schedule(effective, maturity, frequency, **kw)


@given(inputs=schedule_inputs())
def test_matches_quantlib(inputs):
    stub = inputs["stub"]
    assume(not stub.long)  # QuantLib has no long-stub option; tested separately below
    first, ntl = inputs["first_date"], inputs["next_to_last_date"]
    try:
        mine = _generate(inputs)
    except ValueError:
        assume(False)
    # QuantLib merges dates that coincide after business-day adjustment; skip tiny stubs.
    assume(all((b - a).days >= 7 for a, b in zip(mine.unadjusted, mine.unadjusted[1:])))
    ql_cal = QL_CALENDARS[inputs["calendar"]]
    if inputs["end_of_month"]:
        # QuantLib counts a holiday as month-end if the next business day is next month.
        anchor = mine.anchor
        ql_eom = ql_cal.adjust(qd(anchor + timedelta(days=1)), ql.Following).month() != \
            anchor.month
        assume(ql_eom == is_end_of_month(anchor))
        # QuantLib moves an explicit first/penultimate date to month-end; we keep it as given.
        assume(not (mine.end_of_month and ((first and not is_end_of_month(first))
                                           or (ntl and not is_end_of_month(ntl)))))
    theirs = ql.Schedule(
        qd(inputs["effective"]), qd(inputs["maturity"]),
        ql.Period(inputs["frequency"].months, ql.Months), ql_cal,
        CONVENTIONS[inputs["convention"]], CONVENTIONS[inputs["termination_convention"]],
        ql.DateGeneration.Backward if stub.backward else ql.DateGeneration.Forward,
        inputs["end_of_month"],
        qd(first) if first else ql.Date(), qd(ntl) if ntl else ql.Date(),
    )
    ql_dates = [pd(d) for d in theirs.dates()]
    assert list(mine.adjusted) == ql_dates
    ql_regular = [theirs.isRegular(i) for i in range(1, len(ql_dates))]
    if ntl is not None:
        # QuantLib marks the period after an explicit penultimate date irregular even when it
        # is exactly one coupon long; we mark it regular.
        ql_regular, mine_regular = ql_regular[:-1], list(mine.is_regular[:-1])
    else:
        mine_regular = list(mine.is_regular)
    assert mine_regular == ql_regular


@given(inputs=schedule_inputs())
def test_structure(inputs):
    try:
        s = _generate(inputs)
    except ValueError:
        assume(False)
    stub, f = inputs["stub"], inputs["frequency"]
    u = s.unadjusted
    assert u[0] == inputs["effective"] and u[-1] == inputs["maturity"]
    assert all(a < b for a, b in itertools.pairwise(u))
    assert len(s.is_regular) == len(u) - 1
    for p in s.periods:
        if p.regular:
            assert add_months(p.start, f.months, True) >= p.end >= add_months(p.start, f.months)
    if inputs["first_date"] is None and inputs["next_to_last_date"] is None:
        irregular = [i for i, r in enumerate(s.is_regular) if not r]
        assert len(irregular) <= 1
        if irregular:  # the stub is at the end chosen by the stub type
            assert irregular[0] == (0 if stub.backward else len(s) - 1)
    if inputs["first_date"] is not None:
        assert u[1] == inputs["first_date"]
    if inputs["next_to_last_date"] is not None:
        assert u[-2] == inputs["next_to_last_date"]


@given(inputs=schedule_inputs(explicit_dates=False))
def test_long_stub_is_short_stub_merged(inputs):
    short_type = StubType.SHORT_FRONT if inputs["stub"].backward else StubType.SHORT_BACK
    long_type = StubType.LONG_FRONT if inputs["stub"].backward else StubType.LONG_BACK
    short = _generate({**inputs, "stub": short_type})
    long = _generate({**inputs, "stub": long_type})
    has_stub = not (short.is_regular[0] if short_type.backward else short.is_regular[-1])
    if not has_stub or len(short) == 1:
        assert long.unadjusted == short.unadjusted
        return
    i = 1 if short_type.backward else len(short.unadjusted) - 2
    assert long.unadjusted == short.unadjusted[:i] + short.unadjusted[i + 1:]
    assert not (long.is_regular[0] if long_type.backward else long.is_regular[-1])


@given(inputs=schedule_inputs())
def test_notional_dates_cover_each_period(inputs):
    try:
        s = _generate(inputs)
    except ValueError:
        assume(False)
    for p in s.periods:
        q = s.notional_dates(p.index)
        assert q[0] <= p.start and p.end <= q[-1]
        assert all(a < b for a, b in itertools.pairwise(q))
        if p.regular:
            assert q == (p.start, p.end)


# --------------------------------------------------------------------------------------------
# Worked examples


def test_treasury_end_of_month_rule():
    # A note dated 28 Feb 2025 maturing 28 Feb 2027 pays on 31 Aug and the last day of Feb.
    s = generate_schedule(date(2025, 2, 28), date(2027, 2, 28), Frequency.SEMIANNUAL,
                          calendar=GOV, end_of_month=True)
    assert s.unadjusted == (date(2025, 2, 28), date(2025, 8, 31), date(2026, 2, 28),
                            date(2026, 8, 31), date(2027, 2, 28))
    assert all(s.is_regular)
    # Without the rule the 28th is kept every month.
    s = generate_schedule(date(2025, 2, 28), date(2027, 2, 28), Frequency.SEMIANNUAL,
                          calendar=GOV, end_of_month=False)
    assert s.unadjusted[1] == date(2025, 8, 28)


def test_31st_is_kept_through_february():
    # Dates are anchor ± n periods, so 31 Aug does not drift to the 28th after February.
    s = generate_schedule(date(2024, 8, 31), date(2026, 8, 31), Frequency.SEMIANNUAL,
                          calendar=GOV)
    assert s.unadjusted == (date(2024, 8, 31), date(2025, 2, 28), date(2025, 8, 31),
                            date(2026, 2, 28), date(2026, 8, 31))


def test_stub_types():
    kw = dict(calendar=GOV)
    eff, mat = date(2025, 3, 10), date(2027, 6, 15)
    sf = generate_schedule(eff, mat, Frequency.SEMIANNUAL, stub=StubType.SHORT_FRONT, **kw)
    assert sf.unadjusted[:3] == (eff, date(2025, 6, 15), date(2025, 12, 15))
    assert sf.stub_description == "short front"
    lf = generate_schedule(eff, mat, Frequency.SEMIANNUAL, stub=StubType.LONG_FRONT, **kw)
    assert lf.unadjusted[:2] == (eff, date(2025, 12, 15))
    assert lf.stub_description == "long front"
    sb = generate_schedule(eff, mat, Frequency.SEMIANNUAL, stub=StubType.SHORT_BACK, **kw)
    assert sb.unadjusted[-3:] == (date(2026, 9, 10), date(2027, 3, 10), mat)
    assert sb.stub_description == "short back"
    lb = generate_schedule(eff, mat, Frequency.SEMIANNUAL, stub=StubType.LONG_BACK, **kw)
    assert lb.unadjusted[-2:] == (date(2026, 9, 10), mat)
    assert lb.stub_description == "long back"


def test_notional_dates_for_a_long_front_stub():
    s = generate_schedule(date(2025, 3, 10), date(2027, 6, 15), Frequency.SEMIANNUAL,
                          calendar=GOV, stub=StubType.LONG_FRONT)
    assert s.notional_dates(0) == (date(2024, 12, 15), date(2025, 6, 15), date(2025, 12, 15))


def test_explicit_first_and_penultimate_dates():
    s = generate_schedule(date(2025, 1, 20), date(2030, 6, 1), Frequency.ANNUAL, calendar=GOV,
                          first_date=date(2025, 6, 1), next_to_last_date=date(2029, 6, 1))
    assert s.unadjusted[1] == date(2025, 6, 1) and s.unadjusted[-2] == date(2029, 6, 1)
    assert s.is_regular == (False, True, True, True, True, True)


def test_zero_coupon_schedule_is_one_period():
    s = generate_schedule(date(2025, 5, 15), date(2035, 5, 15), Frequency.ONCE, calendar=GOV)
    assert s.unadjusted == (date(2025, 5, 15), date(2035, 5, 15))


def test_invalid_inputs():
    with pytest.raises(ValueError, match="must be after"):
        generate_schedule(date(2030, 1, 1), date(2025, 1, 1), Frequency.ANNUAL, calendar=GOV)
    with pytest.raises(ValueError, match="first coupon date"):
        generate_schedule(date(2025, 1, 1), date(2030, 1, 1), Frequency.ANNUAL, calendar=GOV,
                          first_date=date(2024, 6, 1))
    assert parse_stub("Long-Front") is StubType.LONG_FRONT
    with pytest.raises(ValueError):
        parse_stub("middle")
