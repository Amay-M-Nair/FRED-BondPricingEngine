"""Term sheets: YAML loading, validation messages and round trips."""

from datetime import date
from decimal import Decimal

import pytest

from bondengine.conventions import BusinessDayConvention, DayCount, Frequency
from bondengine.instruments import (
    InstrumentType,
    TermSheetError,
    load_termsheet,
    parse_rate,
    parse_termsheet,
    termsheet_from_dict,
)
from bondengine.schedule import StubType

MINIMAL = {"id": "T", "type": "fixed", "coupon_rate": "4.25%", "dated_date": "2024-11-15",
           "maturity_date": "2034-11-15"}

YAML = """
id: T
type: fixed
coupon_rate: 4.25%
dated_date: 2024-11-15
maturity_date: 2034-11-15
frequency: semiannual
day_count: ACT/ACT ICMA
calendar: US Government Bond
payment_adjustment: Following
end_of_month: true
"""

ROUND_TRIP = [
    MINIMAL,
    {"id": "Z", "type": "zero", "dated_date": "2025-05-15", "maturity_date": "2035-05-15"},
    {"id": "A", "type": "amortizing", "coupon_rate": "5%", "dated_date": "2025-07-01",
     "maturity_date": "2033-07-01", "frequency": "annual",
     "amortization": [{"date": "2030-07-01", "amount": 25}]},
    {"id": "F", "type": "frn", "dated_date": "2025-01-30", "maturity_date": "2028-01-30",
     "frequency": "quarterly", "day_count": "ACT/360",
     "floating": {"index": "SOFR", "spread_bp": 45}},
    {**MINIMAL, "face_value": 1000, "stub": "long front", "first_coupon_date": "2025-06-01",
     "ex_coupon_days": 7, "currency": "GBP", "description": "test"},
]


@pytest.mark.parametrize("data", ROUND_TRIP, ids=lambda d: d["id"] + d["type"])
def test_round_trip_through_yaml(data):
    ts = termsheet_from_dict(data)
    assert parse_termsheet(ts.to_yaml()) == ts


def test_load_from_file(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text(YAML, encoding="utf-8")
    assert load_termsheet(path) == parse_termsheet(YAML)


def test_fields_are_parsed():
    ts = parse_termsheet(YAML)
    assert ts.type is InstrumentType.FIXED
    assert ts.coupon_rate == Decimal("0.0425")
    assert ts.dated_date == date(2024, 11, 15) and ts.maturity_date == date(2034, 11, 15)
    assert ts.frequency is Frequency.SEMIANNUAL
    assert ts.day_count is DayCount.ACT_ACT_ICMA
    assert ts.calendar == "US Government Bond"
    assert ts.payment_adjustment is BusinessDayConvention.FOLLOWING
    assert ts.end_of_month is True


def test_defaults():
    ts = termsheet_from_dict(MINIMAL)
    assert ts.frequency is Frequency.SEMIANNUAL
    assert ts.stub is StubType.SHORT_FRONT
    assert ts.face_value == 100 and ts.redemption == 100
    assert ts.accrual_adjustment is BusinessDayConvention.UNADJUSTED


@pytest.mark.parametrize("text, expected", [
    ("4.25%", "0.0425"), ("4.25 %", "0.0425"), (0.0425, "0.0425"), ("0.0425", "0.0425"),
    ("0%", "0"), (0.1, "0.1"),
])
def test_rates(text, expected):
    assert parse_rate(text) == Decimal(expected)


def test_zero_coupon_defaults_to_one_payment():
    ts = termsheet_from_dict({"id": "Z", "type": "zero", "dated_date": "2025-01-01",
                              "maturity_date": "2030-01-01"})
    assert ts.frequency is Frequency.ONCE


@pytest.mark.parametrize("changes, message", [
    ({"maturity_date": "2020-01-01"}, "must be after dated_date"),
    ({"coupon_rate": "125%"}, "between 0 and 1"),
    ({"coupon_rate": "abc"}, "cannot read"),
    ({"frequency": "fortnightly"}, "unknown frequency"),
    ({"day_count": "ACT/ACT"}, "unknown day count"),
    ({"calendar": "TARGET"}, "unknown calendar"),
    ({"stub": "middle"}, "unknown stub"),
    ({"cupon_rate": "4%"}, "unknown keys: cupon_rate"),
    ({"type": "perpetual"}, "type"),
    ({"dated_date": "15/11/2024"}, "expected a date"),
    ({"first_coupon_date": "2020-01-01"}, "first_coupon_date"),
    ({"type": "zero"}, "zero-coupon bond cannot have a coupon_rate"),
    ({"type": "frn"}, "needs a 'floating' section"),
    ({"type": "amortizing"}, "needs an 'amortization' list"),
    ({"face_value": "-5"}, "face_value must be positive"),
    ({"end_of_month": "maybe"}, "true or false"),
])
def test_validation_messages(changes, message):
    with pytest.raises(TermSheetError, match=message):
        termsheet_from_dict({**MINIMAL, **changes})


def test_all_problems_are_reported_together():
    with pytest.raises(TermSheetError) as err:
        termsheet_from_dict({**MINIMAL, "face_value": "-1", "redemption": "0",
                             "maturity_date": "2020-01-01"})
    assert len(err.value.problems) == 3


def test_missing_required_keys():
    with pytest.raises(TermSheetError, match="maturity_date is required"):
        termsheet_from_dict({"id": "T", "type": "fixed", "dated_date": "2024-11-15"})


def test_amortization_must_leave_principal_for_maturity():
    with pytest.raises(TermSheetError, match="less than face_value"):
        termsheet_from_dict({**MINIMAL, "type": "amortizing", "amortization": [
            {"date": "2030-11-15", "amount": 60}, {"date": "2031-11-15", "amount": 40}]})


def test_not_yaml():
    with pytest.raises(TermSheetError, match="not valid YAML") as err:
        parse_termsheet("id: [unclosed")
    assert "at line 1, column 14" in str(err.value) and "<unicode string>" not in str(err.value)
    with pytest.raises(TermSheetError, match="mapping"):
        parse_termsheet("- just\n- a list")
