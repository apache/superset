# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
# pylint: disable=unused-argument, import-outside-toplevel
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pandas import Timestamp
from pandas._libs.tslibs import NaT

from superset.dataframe import df_to_records
from superset.db_engine_specs import BaseEngineSpec
from superset.result_set import SupersetResultSet
from superset.superset_typing import DbapiDescription
from superset.utils import json as superset_json


class HostileDecimal(Decimal):
    """Decimal subclass whose numeric hooks must not run during projection."""

    def is_finite(self) -> bool:
        raise AssertionError("hostile Decimal is_finite hook executed")

    def __eq__(self, other: object) -> bool:
        raise AssertionError("hostile Decimal equality hook executed")

    def __float__(self) -> float:
        raise AssertionError("hostile Decimal float hook executed")


@pytest.mark.parametrize("dtype", ["Float32", "object"])
def test_df_to_records_boxes_numpy_float(dtype: str) -> None:
    """Finite NumPy floats serialize as native JSON numbers."""
    frame = pd.DataFrame({"value": pd.Series([np.float32(1.5), None], dtype=dtype)})

    records = df_to_records(frame)

    assert type(records[0]["value"]) is float
    assert records[1]["value"] is None
    assert superset_json.loads(superset_json.dumps(records, ignore_nan=False)) == [
        {"value": 1.5},
        {"value": None},
    ]


@pytest.mark.parametrize("dtype", ["Int64", "object"])
@pytest.mark.parametrize("convert_big_integers", [True, False])
def test_df_to_records_boxes_numpy_integer(
    dtype: str, convert_big_integers: bool
) -> None:
    """Nullable and object integers retain the browser-safe integer contract."""
    big = 2**53 + 1
    frame = pd.DataFrame(
        {
            "value": pd.Series(
                [np.int64(7), np.int64(big), np.int64(-big), pd.NA], dtype=dtype
            )
        }
    )

    records = df_to_records(frame, convert_big_integers=convert_big_integers)

    assert type(records[0]["value"]) is int
    expected = [
        {"value": 7},
        {"value": str(big) if convert_big_integers else big},
        {"value": str(-big) if convert_big_integers else -big},
        {"value": None},
    ]
    assert records == expected
    assert (
        superset_json.loads(superset_json.dumps(records, ignore_nan=False)) == expected
    )


@pytest.mark.parametrize(
    "value, expected",
    [
        (np.bool_(True), True),
        (np.uint64(2**63), str(2**63)),
        (np.float16(1.5), 1.5),
        (np.str_("value"), "value"),
        (np.bytes_(b"value"), b"value"),
    ],
)
def test_df_to_records_boxes_native_numpy_scalars(value: Any, expected: Any) -> None:
    """Trusted scalar boxing restores native types for object columns."""
    records = df_to_records(pd.DataFrame({"value": pd.Series([value], dtype=object)}))

    assert type(records[0]["value"]) is type(expected)
    assert records[0]["value"] == expected


def test_df_to_records_does_not_box_numpy_subclasses() -> None:
    """Only exact NumPy types may execute scalar conversion methods."""

    class HostileFloat(np.float32):
        def item(self, *args: Any) -> Any:
            raise AssertionError("hostile item hook executed")

        def __float__(self) -> float:
            raise AssertionError("hostile float hook executed")

        def __eq__(self, other: object) -> bool:
            raise AssertionError("hostile equality hook executed")

    value = HostileFloat(1.5)
    records = df_to_records(pd.DataFrame({"value": pd.Series([value], dtype=object)}))

    assert records[0]["value"] is value


def test_df_to_records_preserves_finite_longdouble_and_nulls_nonfinite() -> None:
    """Long-double classification must not narrow through Python float."""
    finite = np.longdouble("1e400")
    frame = pd.DataFrame(
        {
            "value": pd.Series(
                [
                    finite,
                    np.longdouble("inf"),
                    np.longdouble("-inf"),
                    np.longdouble("nan"),
                ],
                dtype=object,
            )
        }
    )

    records = df_to_records(frame)

    assert records[0]["value"] is finite
    assert [record["value"] for record in records[1:]] == [None, None, None]


def test_df_to_records_does_not_compare_object_column_values() -> None:
    """Materialization must not run equality hooks before envelope validation."""

    class HostileEquality:
        def __eq__(self, other: object) -> bool:
            raise AssertionError("hostile equality hook executed")

    class AcceptedEnum(Enum):
        VALUE = "accepted"

        def __eq__(self, other: object) -> bool:
            raise AssertionError("enum equality hook executed")

    hostile = HostileEquality()
    accepted = AcceptedEnum.VALUE
    frame = pd.DataFrame({"value": pd.Series([hostile, accepted], dtype=object)})

    records = df_to_records(frame)

    assert records[0]["value"] is hostile
    assert records[1]["value"] is accepted


def test_df_to_records_normalizes_only_exact_nonfinite_decimals() -> None:
    """Exact non-finite Decimal cells become null without subclass hooks."""
    finite = Decimal("0.10000000000000000001")
    hostile = HostileDecimal("NaN")
    values = [
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        finite,
        hostile,
    ]
    frame = pd.DataFrame({"value": pd.Series(values, dtype=object)})

    records = df_to_records(frame, convert_decimals=True)

    assert [records[index]["value"] for index in range(4)] == [None] * 4
    # SQL Lab quotes finite decimals so the browser keeps every digit.
    assert records[4]["value"] == str(finite)
    assert records[5]["value"] is hostile
    strict_json = superset_json.dumps(records[:5], ignore_nan=False)
    assert superset_json.loads(strict_json) == [
        {"value": None},
        {"value": None},
        {"value": None},
        {"value": None},
        {"value": "0.10000000000000000001"},
    ]


@pytest.mark.parametrize(
    "value, expected",
    [
        (np.timedelta64("NaT"), None),
        (np.timedelta64(123456789, "ns"), pd.Timedelta(123456789, unit="ns")),
        (np.datetime64("NaT"), None),
        (np.datetime64("2026-01-01"), pd.Timestamp("2026-01-01")),
    ],
)
def test_df_to_records_boxes_numpy_temporals(value: Any, expected: Any) -> None:
    """Object-column temporal scalars retain pandas' JSON-compatible boxing."""
    frame = pd.DataFrame({"value": pd.Series([value], dtype=object)})

    result = df_to_records(frame)[0]["value"]

    assert type(result) is type(expected)
    assert result == expected


def test_df_to_records() -> None:
    data = [("a1", "b1", "c1"), ("a2", "b2", "c2")]
    cursor_descr: DbapiDescription = [
        (column, "string", None, None, None, None, False) for column in ("a", "b", "c")
    ]
    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    assert df_to_records(df) == [
        {"a": "a1", "b": "b1", "c": "c1"},
        {"a": "a2", "b": "b2", "c": "c2"},
    ]


def test_df_to_records_reads_column_labels_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The column labels are read once per call, however many rows there are.

    Iterating the column ``Index`` converts every label, so reading it again
    for each row makes the conversion cost grow with the row count.
    """
    label_reads: list[int] = []
    original_iter = pd.Index.__iter__

    def counting_iter(self: pd.Index) -> Any:
        if list(self.array) == ["a", "b"]:
            label_reads.append(1)
        return original_iter(self)

    monkeypatch.setattr(pd.Index, "__iter__", counting_iter)

    def reads_for(rows: int) -> int:
        label_reads.clear()
        records = df_to_records(pd.DataFrame({"a": range(rows), "b": ["x"] * rows}))
        assert len(records) == rows
        return len(label_reads)

    few, many = reads_for(2), reads_for(50)
    assert few > 0
    assert many == few, (
        f"column labels were read {few} times for 2 rows and {many} for 50"
    )


def test_df_to_records_NaT_type() -> None:  # noqa: N802
    data = [(NaT,), (Timestamp("2023-01-06 20:50:31.749000+0000", tz="UTC"),)]
    cursor_descr: DbapiDescription = [
        ("date", "timestamp with time zone", None, None, None, None, False)
    ]
    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    assert df_to_records(df) == [
        {"date": None},
        {"date": "2023-01-06 20:50:31.749000+00:00"},
    ]


def test_df_to_records_mixed_emoji_type() -> None:
    data = [
        ("What's up?", "This is a string text", 1),
        ("What's up?", "This is a string with an 😍 added", 2),
        ("What's up?", NaT, 3),
        ("What's up?", "Last emoji 😁", 4),
    ]

    cursor_descr: DbapiDescription = [
        ("question", "varchar", None, None, None, None, False),
        ("response", "varchar", None, None, None, None, False),
        ("count", "integer", None, None, None, None, False),
    ]

    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    assert df_to_records(df) == [
        {"question": "What's up?", "response": "This is a string text", "count": 1},
        {
            "question": "What's up?",
            "response": "This is a string with an 😍 added",
            "count": 2,
        },
        {
            "question": "What's up?",
            "response": None,
            "count": 3,
        },
        {
            "question": "What's up?",
            "response": "Last emoji 😁",
            "count": 4,
        },
    ]


def test_df_to_records_mixed_accent_type() -> None:
    data = [
        ("What's up?", "This is a string text", 1),
        ("What's up?", "This is a string with áccent", 2),
        ("What's up?", NaT, 3),
        ("What's up?", "móre áccent", 4),
    ]

    cursor_descr: DbapiDescription = [
        ("question", "varchar", None, None, None, None, False),
        ("response", "varchar", None, None, None, None, False),
        ("count", "integer", None, None, None, None, False),
    ]

    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    assert df_to_records(df) == [
        {"question": "What's up?", "response": "This is a string text", "count": 1},
        {
            "question": "What's up?",
            "response": "This is a string with áccent",
            "count": 2,
        },
        {
            "question": "What's up?",
            "response": None,
            "count": 3,
        },
        {
            "question": "What's up?",
            "response": "móre áccent",
            "count": 4,
        },
    ]


def test_js_max_int() -> None:
    data = [(1, 1239162456494753670, "c1"), (2, 100, "c2")]
    cursor_descr: DbapiDescription = [
        ("a", "int", None, None, None, None, False),
        ("b", "int", None, None, None, None, False),
        ("c", "string", None, None, None, None, False),
    ]
    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    assert df_to_records(df) == [
        {"a": 1, "b": "1239162456494753670", "c": "c1"},
        {"a": 2, "b": 100, "c": "c2"},
    ]


@pytest.mark.parametrize(
    "input_, expected",
    [
        pytest.param(
            [
                (datetime.strptime("1677-09-22 00:12:43", "%Y-%m-%d %H:%M:%S"), 1),
                (datetime.strptime("2262-04-11 23:47:17", "%Y-%m-%d %H:%M:%S"), 2),
            ],
            [
                {
                    "a": datetime.strptime("1677-09-22 00:12:43", "%Y-%m-%d %H:%M:%S"),
                    "b": 1,
                },
                {
                    "a": datetime.strptime("2262-04-11 23:47:17", "%Y-%m-%d %H:%M:%S"),
                    "b": 2,
                },
            ],
            id="timestamp conversion fail",
        ),
        pytest.param(
            [
                (datetime.strptime("1677-09-22 00:12:44", "%Y-%m-%d %H:%M:%S"), 1),
                (datetime.strptime("2262-04-11 23:47:16", "%Y-%m-%d %H:%M:%S"), 2),
            ],
            [
                {"a": Timestamp("1677-09-22 00:12:44"), "b": 1},
                {"a": Timestamp("2262-04-11 23:47:16"), "b": 2},
            ],
            id="timestamp conversion success",
        ),
    ],
)
def test_max_pandas_timestamp(input_, expected) -> None:
    cursor_descr: DbapiDescription = [
        ("a", "datetime", None, None, None, None, False),
        ("b", "int", None, None, None, None, False),
    ]
    results = SupersetResultSet(input_, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    assert df_to_records(df) == expected


def test_df_to_records_with_nan_from_division_by_zero() -> None:
    """Test that NaN values from division by zero are converted to None."""
    # Simulate Athena query: select 0.00 / 0.00 as test
    data = [(np.nan,), (5.0,), (np.nan,)]
    cursor_descr: DbapiDescription = [("test", "double", None, None, None, None, False)]
    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    assert df_to_records(df) == [
        {"test": None},
        {"test": 5.0},
        {"test": None},
    ]


def test_df_to_records_with_mixed_nan_and_valid_values() -> None:
    """Test that NaN values are properly handled alongside valid numeric data."""

    # Simulate a query with multiple columns containing NaN values
    data = [
        ("row1", 10.5, np.nan, 100),
        ("row2", np.nan, 20.3, 200),
        ("row3", 30.7, 40.2, np.nan),
        ("row4", np.nan, np.nan, np.nan),
    ]
    cursor_descr: DbapiDescription = [
        ("name", "varchar", None, None, None, None, False),
        ("value1", "double", None, None, None, None, False),
        ("value2", "double", None, None, None, None, False),
        ("value3", "int", None, None, None, None, False),
    ]
    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    assert df_to_records(df) == [
        {"name": "row1", "value1": 10.5, "value2": None, "value3": 100},
        {"name": "row2", "value1": None, "value2": 20.3, "value3": 200},
        {"name": "row3", "value1": 30.7, "value2": 40.2, "value3": None},
        {"name": "row4", "value1": None, "value2": None, "value3": None},
    ]


def test_df_to_records_with_inf_and_nan() -> None:
    """Test that both NaN and infinity values are handled correctly."""
    # Test various edge cases: NaN, positive infinity, negative infinity
    data = [
        (np.nan, "division by zero"),
        (np.inf, "positive infinity"),
        (-np.inf, "negative infinity"),
        (0.0, "zero"),
        (42.5, "normal value"),
    ]
    cursor_descr: DbapiDescription = [
        ("result", "double", None, None, None, None, False),
        ("description", "varchar", None, None, None, None, False),
    ]
    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    records = df_to_records(df)

    # NaN should be converted to None
    assert records[0]["result"] is None
    assert records[0]["description"] == "division by zero"

    # Infinity is not a valid strict-JSON number and follows the producer's
    # missing-value contract.
    assert records[1]["result"] is None
    assert records[2]["result"] is None

    # Normal values should remain unchanged
    assert records[3]["result"] == 0.0
    assert records[4]["result"] == 42.5


def test_df_to_records_avoids_object_equality_during_nonfinite_cleanup() -> None:
    class AcceptedEnum(Enum):
        VALUE = "accepted"

    class HostileEquality:
        def __eq__(self, _other: object) -> bool:
            raise AssertionError("object equality must not run during projection")

    hostile = HostileEquality()
    enum_value = AcceptedEnum.VALUE
    frame = pd.DataFrame(
        {
            "hostile": pd.Series([hostile], dtype=object),
            "enum": pd.Series([enum_value], dtype=object),
            "infinite": [np.inf],
            "missing": pd.Series([pd.NA], dtype=object),
        }
    )

    records = df_to_records(frame, convert_big_integers=False)

    assert records[0]["hostile"] is hostile
    assert records[0]["enum"] is enum_value
    assert records[0]["infinite"] is None
    assert records[0]["missing"] is None


def test_df_to_records_normalizes_decimals_without_integer_conversion() -> None:
    """Exact non-finite Decimal cells become null without subclass hooks."""

    class HostileDecimal(Decimal):
        def is_finite(self) -> bool:
            raise AssertionError("hostile Decimal is_finite hook executed")

        def __eq__(self, _other: object) -> bool:
            raise AssertionError("hostile Decimal equality hook executed")

        def __float__(self) -> float:
            raise AssertionError("hostile Decimal float hook executed")

    finite = Decimal("0.10000000000000000001")
    hostile = HostileDecimal("NaN")
    values = [
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        finite,
        hostile,
    ]
    frame = pd.DataFrame({"value": pd.Series(values, dtype=object)})

    records = df_to_records(frame, convert_big_integers=False)

    assert [records[index]["value"] for index in range(4)] == [None] * 4
    assert records[4]["value"] is finite
    assert records[5]["value"] is hostile
    strict_json = superset_json.dumps(records[:5], ignore_nan=False)
    assert superset_json.loads(strict_json) == [
        {"value": None},
        {"value": None},
        {"value": None},
        {"value": None},
        {"value": 0.1},
    ]


def test_df_to_records_nan_json_serialization() -> None:
    """
    Test that NaN values are properly converted to None for JSON serialization.

    Without the pd.isna() check, np.nan values would be passed through to JSON
    serialization, which either produces non-spec-compliant output or requires
    special handling with ignore_nan flags throughout the codebase.

    This test validates that our fix converts NaN to None for proper JSON
    serialization.
    """
    # Simulate Athena query: SELECT 0.00 / 0.00 as test
    data = [(np.nan,), (5.0,), (np.nan,)]
    cursor_descr: DbapiDescription = [("test", "double", None, None, None, None, False)]
    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    # Get records with our fix
    records = df_to_records(df)

    # Verify NaN values are converted to None
    assert records == [
        {"test": None},  # NaN converted to None
        {"test": 5.0},
        {"test": None},  # NaN converted to None
    ]

    # This should succeed with valid, spec-compliant JSON
    json_output = superset_json.dumps(records)
    parsed = superset_json.loads(json_output)

    # Verify JSON serialization works correctly
    assert parsed == records

    # Demonstrate what happens WITHOUT the fix
    # (simulate the old behavior by directly using to_dict)
    records_without_fix = df.to_dict(orient="records")

    # Verify the records contain actual NaN values (not None)
    assert np.isnan(records_without_fix[0]["test"])
    assert records_without_fix[1]["test"] == 5.0
    assert np.isnan(records_without_fix[2]["test"])

    # Demonstrate the actual bug: without the fix, ignore_nan=False raises ValueError
    # This is the error users would see without our fix
    with pytest.raises(
        ValueError, match="Out of range float values are not JSON compliant"
    ):
        superset_json.dumps(records_without_fix, ignore_nan=False)

    # With ignore_nan=True, it works by converting NaN to null
    # But this requires the flag to be set everywhere - our fix eliminates this need
    json_with_ignore = superset_json.dumps(records_without_fix, ignore_nan=True)
    parsed_with_ignore = superset_json.loads(json_with_ignore)
    # The output is the same, but our fix doesn't require the ignore_nan flag
    assert parsed_with_ignore[0]["test"] is None


def test_df_to_records_with_json_serialization_like_sql_lab() -> None:
    """
    Test that mimics the actual SQL Lab serialization flow.
    This shows how the fix prevents errors in the real usage path.
    """
    # Simulate query with NaN results
    data = [
        ("user1", 100.0, np.nan),
        ("user2", np.nan, 50.0),
        ("user3", 75.0, 25.0),
    ]
    cursor_descr: DbapiDescription = [
        ("name", "varchar", None, None, None, None, False),
        ("value1", "double", None, None, None, None, False),
        ("value2", "double", None, None, None, None, False),
    ]
    results = SupersetResultSet(data, cursor_descr, BaseEngineSpec)
    df = results.to_pandas_df()

    # Mimic sql_lab.py:360 - this is where df_to_records is used
    records = df_to_records(df) or []

    # Mimic sql_lab.py:332 - JSON serialization with Superset's custom json.dumps
    # This should work without errors
    json_str = superset_json.dumps(
        records, default=superset_json.json_iso_dttm_ser, ignore_nan=True
    )

    # Verify it's valid JSON and NaN values are properly handled as null
    parsed = superset_json.loads(json_str)
    assert parsed[0]["value2"] is None  # NaN became null
    assert parsed[1]["value1"] is None  # NaN became null
    assert parsed[0]["value1"] == 100.0

    # Also verify it works without ignore_nan flag (since we convert NaN to None)
    json_str_no_flag = superset_json.dumps(
        records, default=superset_json.json_iso_dttm_ser, ignore_nan=False
    )
    parsed_no_flag = superset_json.loads(json_str_no_flag)
    assert parsed_no_flag == parsed  # Same result


@pytest.mark.parametrize(
    "value",
    [
        "12345678901234567890.123456789012345678",
        "-12345678901234567890.123456789012345678",
        "0.000000000000000001",
        "10.50",
        "0.00",
        "1E+30",
        "0.000000000000000000",
        "-0.000000100000000000",
    ],
)
def test_decimal_records_keep_all_digits(value: str) -> None:
    """Decimals become exact strings that survive a JSON round trip unchanged."""
    decimal_value: Decimal = Decimal(value)
    frame = pd.DataFrame({"value": [decimal_value, None]})
    records = df_to_records(frame, convert_decimals=True)
    assert records == [{"value": format(decimal_value, "f")}, {"value": None}]
    # Both the HTTP JSON and JSON cache must quote decimals for JavaScript.
    assert superset_json.loads(superset_json.dumps(records)) == records
    # SQL Lab conversion must not modify DataFrames used for chart arithmetic.
    assert frame.iloc[0, 0] == decimal_value
    assert isinstance(frame.iloc[0, 0], Decimal)


def test_nested_decimal_records() -> None:
    """Decimals nested inside dicts, lists and tuples also become exact strings."""
    value = Decimal("12345678901234567890.123456789012345678")
    frame = pd.DataFrame({"value": [{"a": [value, None]}, (value,)]})
    assert df_to_records(frame, convert_decimals=True) == [
        {"value": {"a": [str(value), None]}},
        {"value": (str(value),)},
    ]


def test_nested_big_integer_records() -> None:
    """Big integers nested in array/JSON cells become strings like top-level ones.

    A bare JSON number above ``JS_MAX_INTEGER`` is rounded by the browser's
    ``JSON.parse``, so an ``ARRAY<BIGINT>`` or JSONB id must be quoted exactly
    as the same value in a plain column already is.
    """
    big = 2**53 + 1
    frame = pd.DataFrame(
        {
            "ids": pd.Series([[big, -big, 7]], dtype=object),
            "meta": pd.Series([{"id": big, "vals": (big,)}], dtype=object),
            "top": [big],
        }
    )

    records = df_to_records(frame, convert_decimals=True)

    assert records == [
        {
            "ids": [str(big), str(-big), 7],
            "meta": {"id": str(big), "vals": (str(big),)},
            "top": str(big),
        }
    ]
    # The quoted digits survive the JSON round trip unchanged.
    assert superset_json.loads(superset_json.dumps(records)) == [
        {
            "ids": [str(big), str(-big), 7],
            "meta": {"id": str(big), "vals": [str(big)]},
            "top": str(big),
        }
    ]
    # Conversion copies containers instead of mutating the query result.
    assert frame.iloc[0, 0] == [big, -big, 7]


def test_ndarray_cell_big_integers_become_strings() -> None:
    """Exact ``numpy.ndarray`` cells get the same leaf rules as list cells.

    Some drivers hand array columns back as ndarrays; left as-is, the JSON
    encoder emits their big integers as bare numbers that JavaScript rounds.
    """
    big = 2**53 + 1
    frame = pd.DataFrame(
        {
            "ids": pd.Series([np.array([big, -big, 7], dtype=np.int64)], dtype=object),
            "unsigned": pd.Series(
                [np.array([2**64 - 1], dtype=np.uint64)], dtype=object
            ),
            "grid": pd.Series(
                [np.array([[big, 1], [2, 3]], dtype=np.int64)], dtype=object
            ),
            "wrapped": pd.Series(
                [{"ids": np.array([big], dtype=np.int64)}], dtype=object
            ),
            "floats": pd.Series([np.array([1.5, np.inf, np.nan])], dtype=object),
            "empty": pd.Series([np.array([], dtype=np.int64)], dtype=object),
        }
    )

    records = df_to_records(frame)

    assert records == [
        {
            "ids": [str(big), str(-big), 7],
            "unsigned": [str(2**64 - 1)],
            "grid": [[str(big), 1], [2, 3]],
            "wrapped": {"ids": [str(big)]},
            "floats": [1.5, None, None],
            "empty": [],
        }
    ]
    assert superset_json.loads(superset_json.dumps(records)) == records
    # The source array is copied, not mutated.
    assert frame.iloc[0, 0].tolist() == [big, -big, 7]
    # Opting out of big-integer conversion keeps ndarray values numeric.
    assert df_to_records(frame, convert_big_integers=False)[0]["ids"] == [
        big,
        -big,
        7,
    ]


def test_nested_big_integer_conversion_can_be_disabled() -> None:
    """``convert_big_integers=False`` keeps nested integers numeric too."""
    big = 2**53 + 1
    frame = pd.DataFrame({"value": pd.Series([{"a": [big]}], dtype=object)})

    assert df_to_records(frame, convert_big_integers=False) == [{"value": {"a": [big]}}]


def test_nested_nonfinite_and_numpy_values() -> None:
    """Nested leaves get the same missing/non-finite and NumPy handling."""
    big = 2**53 + 1
    frame = pd.DataFrame(
        {
            "value": pd.Series(
                [[float("inf"), float("nan"), pd.NA, np.int64(big), np.bool_(True)]],
                dtype=object,
            )
        }
    )

    assert df_to_records(frame) == [{"value": [None, None, None, str(big), True]}]


def test_nested_conversion_does_not_run_container_subclass_hooks() -> None:
    """Only exact dict/list/tuple containers are walked, never subclasses."""

    class HostileList(list):  # type: ignore[type-arg]
        def __iter__(self):
            raise AssertionError("hostile list __iter__ hook executed")

    class HostileDict(dict):  # type: ignore[type-arg]
        def items(self):
            raise AssertionError("hostile dict items hook executed")

    big = 2**53 + 1
    hostile_list = HostileList([big])
    hostile_dict = HostileDict(id=big)
    frame = pd.DataFrame(
        {
            "list": pd.Series([hostile_list], dtype=object),
            "dict": pd.Series([hostile_dict], dtype=object),
        }
    )

    records = df_to_records(frame, convert_decimals=True)

    assert records[0]["list"] is hostile_list
    assert records[0]["dict"] is hostile_dict


def test_decimal_conversion_does_not_change_other_numbers() -> None:
    """Ints, floats and bools pass through, and chart JSON still emits numbers."""
    frame = pd.DataFrame({"i": [2], "f": [0.5], "b": [True]})
    assert df_to_records(frame, convert_decimals=True) == [
        {"i": 2, "f": 0.5, "b": True}
    ]
    # Do not change the shared chart JSON serializer to emit decimal strings.
    assert superset_json.loads(superset_json.dumps({"x": Decimal("10.50")})) == {
        "x": 10.5
    }


def test_decimal_conversion_is_disabled_by_default_for_chart_records() -> None:
    """Chart records keep Decimal objects so the chart encoder emits numbers."""
    value = Decimal("10.50")
    frame = pd.DataFrame({"value": [value, {"a": [value]}]})
    records = df_to_records(frame)
    assert records == [{"value": value}, {"value": {"a": [value]}}]
    assert type(records[0]["value"]) is Decimal
    assert superset_json.loads(superset_json.dumps(records)) == [
        {"value": 10.5},
        {"value": {"a": [10.5]}},
    ]


def test_high_scale_negative_decimal_csv() -> None:
    """Small negative decimals export in fixed notation without formula escaping."""
    from superset.utils.csv import df_to_escaped_csv

    records = df_to_records(
        pd.DataFrame({"value": [Decimal("-0.000000100000000000")]}),
        convert_decimals=True,
    )
    assert records == [{"value": "-0.000000100000000000"}]
    assert (
        df_to_escaped_csv(pd.DataFrame(records), index=False, lineterminator="\n")
        == "value\n-0.000000100000000000\n"
    )


def test_df_to_records_converts_typed_columns() -> None:
    """Numeric, boolean, string and datetime columns convert like single cells."""
    big = 2**53 + 1
    frame = pd.DataFrame(
        {
            "int": pd.Series([1, big], dtype="int64"),
            "uint": pd.Series([2, 3], dtype="uint8"),
            "float": pd.Series([1.5, np.nan], dtype="float32"),
            "inf": [np.inf, -np.inf],
            "bool": [True, False],
            "string": pd.Series(["a", None], dtype="string"),
            "datetime": pd.to_datetime(["2026-01-01", None]),
        }
    )

    records = df_to_records(frame)

    assert records == [
        {
            "int": 1,
            "uint": 2,
            "float": 1.5,
            "inf": None,
            "bool": True,
            "string": "a",
            "datetime": pd.Timestamp("2026-01-01"),
        },
        {
            "int": str(big),
            "uint": 3,
            "float": None,
            "inf": None,
            "bool": False,
            "string": None,
            "datetime": None,
        },
    ]
    assert [type(value) for value in records[0].values()] == [
        int,
        int,
        float,
        type(None),
        bool,
        str,
        pd.Timestamp,
    ]
    assert df_to_records(frame, convert_big_integers=False)[1]["int"] == big


def test_df_to_records_rows_without_columns() -> None:
    """Each row becomes an empty record when the DataFrame has no columns."""
    assert df_to_records(pd.DataFrame(index=range(3))) == [{}, {}, {}]


def test_structured_ndarray_cell_records() -> None:
    """Structured ndarray cells become lists of tuples with converted fields."""
    big = 2**53 + 1
    records = np.array([(big, "a"), (7, "b")], dtype=[("id", "i8"), ("name", "U1")])
    frame = pd.DataFrame({"items": pd.Series([records], dtype=object)})

    assert superset_json.loads(superset_json.dumps(df_to_records(frame))) == [
        {"items": [[str(big), "a"], [7, "b"]]}
    ]
