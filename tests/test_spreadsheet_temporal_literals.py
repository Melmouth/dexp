"""JSON-native date values remain explicit and preserve timezone comparisons."""

from datetime import date, datetime, timezone

import pytest

from harness.spreadsheets import SpreadsheetError, validate_plan
from harness.spreadsheets.contracts import needs_plan
from harness.spreadsheets.tabular import TabularError, apply_operations


def literal(kind, value):
    return {"typed_value": {"type": kind, "value": value}}


@pytest.mark.parametrize(
    "kind,values,start,end",
    [
        (
            "date",
            [[date(2026, 5, 31)], [date(2026, 6, 1)], [date(2026, 6, 30)], [date(2026, 7, 1)]],
            "2026-06-01",
            "2026-07-01",
        ),
        (
            "datetime",
            [
                [datetime(2026, 5, 31)],
                [datetime(2026, 6, 1)],
                [datetime(2026, 6, 30, 23, 59)],
                [datetime(2026, 7, 1)],
            ],
            "2026-06-01T00:00:00",
            "2026-07-01T00:00:00",
        ),
        (
            "datetime",
            [[datetime(2026, 6, 1, tzinfo=timezone.utc)], [datetime(2026, 7, 1, tzinfo=timezone.utc)]],
            "2026-06-01T00:00:00Z",
            "2026-07-01T00:00:00Z",
        ),
    ],
)
def test_typed_values_filter_real_date_and_datetime_cells(kind, values, start, end):
    plan = [
        {
            "op": "filter_rows",
            "predicate": {
                "and": [
                    {"column": "d", "operator": "gte", "value": literal(kind, start)},
                    {"column": "d", "operator": "lt", "value": literal(kind, end)},
                ]
            },
        }
    ]
    validate_plan(plan)
    assert needs_plan(plan)
    actual = apply_operations(["d"], values, plan)
    assert actual.rows == values[1:3] if kind == "date" or len(values) == 4 else actual.rows == values[:1]


def test_untyped_date_strings_remain_strings_and_do_not_coerce_existing_cells():
    with pytest.raises(TabularError) as error:
        apply_operations(
            ["d"],
            [[date(2026, 6, 1)]],
            [{"op": "filter_rows", "predicate": {"column": "d", "operator": "gte", "value": "2026-06-01"}}],
        )
    assert error.value.code == "incompatible_types"


def test_timezone_mismatch_and_invalid_calendar_fail_before_a_result():
    for actual in ["2026-02-30", '__import__("os")', "20260601"]:
        with pytest.raises(TabularError):
            apply_operations(
                ["d"],
                [[date(2026, 6, 1)]],
                [
                    {
                        "op": "filter_rows",
                        "predicate": {"column": "d", "operator": "gte", "value": literal("date", actual)},
                    }
                ],
            )
    with pytest.raises(TabularError) as error:
        apply_operations(
            ["d"],
            [[datetime(2026, 6, 1)]],
            [
                {
                    "op": "filter_rows",
                    "predicate": {
                        "column": "d",
                        "operator": "gte",
                        "value": literal("datetime", "2026-06-01T00:00:00Z"),
                    },
                }
            ],
        )
    assert error.value.code == "incompatible_types"


def test_temporal_literal_schema_is_closed():
    with pytest.raises(SpreadsheetError):
        validate_plan(
            [
                {
                    "op": "filter_rows",
                    "predicate": {
                        "column": "d",
                        "operator": "gte",
                        "value": {"typed_value": {"type": "date", "value": "2026-06-01", "code": "run"}},
                    },
                }
            ]
        )
