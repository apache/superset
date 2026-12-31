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

from datetime import datetime
from decimal import Decimal

import pytest
from numpy import inf, nan
from numpy.testing import assert_array_equal
from pandas import DataFrame, NA, Series
from pandas.testing import assert_frame_equal

from superset.common.query_object import QueryObject
from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import DTTM_ALIAS, PostProcessingContributionOrientation
from superset.utils.pandas_postprocessing import contribution


@pytest.mark.parametrize(
    "dtype,maximum",
    [
        ("int64", 2**63 - 1),
        ("uint64", 2**64 - 1),
        ("Int64", 2**63 - 1),
        ("UInt64", 2**64 - 1),
    ],
)
@pytest.mark.parametrize(
    "orientation",
    [
        PostProcessingContributionOrientation.COLUMN,
        PostProcessingContributionOrientation.ROW,
    ],
)
@pytest.mark.parametrize("via_query", [False, True])
def test_contribution_large_integer_totals_do_not_overflow(
    dtype: str,
    maximum: int,
    orientation: PostProcessingContributionOrientation,
    via_query: bool,
) -> None:
    df = DataFrame({"a": Series([maximum, 1], dtype=dtype)})
    if orientation == PostProcessingContributionOrientation.ROW:
        df["b"] = Series([1, maximum], dtype=dtype)
    original = df.copy()
    result = (
        QueryObject(
            post_processing=[
                {
                    "operation": "contribution",
                    "options": {"orientation": orientation.value},
                }
            ]
        ).exec_post_processing(df)
        if via_query
        else contribution(df, orientation=orientation)
    )
    assert result["a"].tolist() == pytest.approx([1.0, 1 / (maximum + 1)], abs=0)
    if orientation == PostProcessingContributionOrientation.ROW:
        assert result["b"].tolist() == pytest.approx([1 / (maximum + 1), 1.0], abs=0)
    assert_frame_equal(df, original)


df_template = DataFrame(
    {
        DTTM_ALIAS: [
            datetime(2020, 7, 16, 14, 49),
            datetime(2020, 7, 16, 14, 50),
            datetime(2020, 7, 16, 14, 51),
        ],
        "a": [1, 3, nan],
        "b": [1, 9, nan],
        "c": [nan, nan, nan],
    }
)


def test_non_numeric_columns():
    with pytest.raises(InvalidPostProcessingError, match="not numeric"):
        contribution(df_template.copy(), columns=[DTTM_ALIAS])


def test_rename_should_have_same_length():
    with pytest.raises(InvalidPostProcessingError, match="same length"):
        contribution(df_template.copy(), columns=["a"], rename_columns=["aa", "bb"])


def test_cell_contribution_across_row():
    processed_df = contribution(
        df_template.copy(),
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df.columns.tolist() == [DTTM_ALIAS, "a", "b", "c"]
    assert_array_equal(processed_df["a"].tolist(), [0.5, 0.25, nan])
    assert_array_equal(processed_df["b"].tolist(), [0.5, 0.75, nan])
    assert_array_equal(processed_df["c"].tolist(), [nan, nan, nan])


def test_cell_contribution_across_column_without_temporal_column():
    df = df_template.copy()
    df.pop(DTTM_ALIAS)
    processed_df = contribution(
        df, orientation=PostProcessingContributionOrientation.COLUMN
    )
    assert processed_df.columns.tolist() == ["a", "b", "c"]
    assert_array_equal(processed_df["a"].tolist(), [0.25, 0.75, 0])
    assert_array_equal(processed_df["b"].tolist(), [0.1, 0.9, 0])
    assert_array_equal(processed_df["c"].tolist(), [nan, nan, nan])


def test_contribution_on_selected_columns():
    df = df_template.copy()
    df.pop(DTTM_ALIAS)
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
        columns=["a"],
        rename_columns=["pct_a"],
    )
    assert processed_df.columns.tolist() == ["a", "b", "c", "pct_a"]
    assert_array_equal(processed_df["a"].tolist(), [1, 3, nan])
    assert_array_equal(processed_df["b"].tolist(), [1, 9, nan])
    assert_array_equal(processed_df["c"].tolist(), [nan, nan, nan])
    assert processed_df["pct_a"].tolist() == [0.25, 0.75, 0]


def test_contribution_with_time_shift_columns():
    df = DataFrame(
        {
            DTTM_ALIAS: [
                datetime(2020, 7, 16, 14, 49),
                datetime(2020, 7, 16, 14, 50),
            ],
            "a": [3, 6],
            "b": [3, 3],
            "c": [6, 3],
            "a__1 week ago": [2, 2],
            "b__1 week ago": [1, 1],
            "c__1 week ago": [1, 1],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        time_shifts=["1 week ago"],
    )
    assert processed_df.columns.tolist() == [
        DTTM_ALIAS,
        "a",
        "b",
        "c",
        "a__1 week ago",
        "b__1 week ago",
        "c__1 week ago",
    ]
    assert_array_equal(processed_df["a"].tolist(), [0.25, 0.5])
    assert_array_equal(processed_df["b"].tolist(), [0.25, 0.25])
    assert_array_equal(processed_df["c"].tolist(), [0.50, 0.25])
    assert_array_equal(processed_df["a__1 week ago"].tolist(), [0.5, 0.5])
    assert_array_equal(processed_df["b__1 week ago"].tolist(), [0.25, 0.25])
    assert_array_equal(processed_df["c__1 week ago"].tolist(), [0.25, 0.25])


def test_contribution_with_numeric_prefix_time_shifts():
    """Time shifts like '2 weeks ago' and '22 weeks ago' share a numeric suffix;
    columns must be grouped by their exact offset, not by suffix matching."""
    df = DataFrame(
        {
            DTTM_ALIAS: [
                datetime(2020, 7, 16, 14, 49),
                datetime(2020, 7, 16, 14, 50),
            ],
            "a": [3, 6],
            "b": [6, 3],
            "a__2 weeks ago": [1, 1],
            "b__2 weeks ago": [1, 1],
            "a__22 weeks ago": [2, 4],
            "b__22 weeks ago": [4, 2],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        time_shifts=["2 weeks ago", "22 weeks ago"],
    )
    # Non-time-shift columns: a=3,b=6 -> a=1/3, b=2/3; a=6,b=3 -> a=2/3, b=1/3
    assert_array_equal(processed_df["a"].tolist(), [1 / 3, 2 / 3])
    assert_array_equal(processed_df["b"].tolist(), [2 / 3, 1 / 3])
    # "2 weeks ago" group: a=1,b=1 -> 0.5,0.5 each row
    assert_array_equal(processed_df["a__2 weeks ago"].tolist(), [0.5, 0.5])
    assert_array_equal(processed_df["b__2 weeks ago"].tolist(), [0.5, 0.5])
    # "22 weeks ago" group: a=2,b=4 -> 1/3,2/3; a=4,b=2 -> 2/3,1/3
    assert_array_equal(processed_df["a__22 weeks ago"].tolist(), [1 / 3, 2 / 3])
    assert_array_equal(processed_df["b__22 weeks ago"].tolist(), [2 / 3, 1 / 3])


def test_contribution_leaves_string_columns_untouched():
    """A non-numeric column alongside the metrics must not break the division.

    `select_dtypes(include=["number", Decimal])` resolved `Decimal` to plain
    `object`, so every string column was treated as a metric and the
    contribution arithmetic raised `TypeError: unsupported operand type(s)
    for /: 'str' and 'str'` -- surfacing as a 500 rather than a chart.
    """
    df = DataFrame({"label": ["x", "y"], "a": [1.0, 3.0]})
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
    )
    assert processed_df.columns.tolist() == ["label", "a"]
    assert processed_df["label"].tolist() == ["x", "y"]
    assert processed_df["a"].tolist() == [0.25, 0.75]


def test_contribution_across_row_leaves_string_columns_untouched():
    df = DataFrame({"label": ["x", "y"], "a": [1.0, 3.0], "b": [3.0, 1.0]})
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["label"].tolist() == ["x", "y"]
    assert processed_df["a"].tolist() == [0.25, 0.75]
    assert processed_df["b"].tolist() == [0.75, 0.25]


def test_contribution_rejects_selected_string_column():
    """Selecting a string column is a validation error, not a crash.

    The "not numeric" guard was unreachable for string columns, because they
    were themselves being collected as numeric.
    """
    df = DataFrame({"label": ["x", "y"], "a": [1.0, 3.0]})
    with pytest.raises(InvalidPostProcessingError, match="not numeric"):
        contribution(df, columns=["label"])


def test_contribution_on_decimal_columns():
    """`Decimal` metrics (e.g. a psycopg2 NUMERIC column) still contribute.

    They are held in an object-dtype column, so they have to be recognised by
    value rather than by dtype.
    """
    df = DataFrame(
        {
            "label": ["x", "y"],
            "a": [Decimal("1"), Decimal("3")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
    )
    assert processed_df["label"].tolist() == ["x", "y"]
    assert processed_df["a"].tolist() == [0.25, 0.75]


def test_contribution_ignores_columns_of_unsupported_objects():
    """Object columns that are neither numeric nor Decimal are passed through."""
    df = DataFrame({"payload": [{"k": 1}, {"k": 2}], "a": [1.0, 3.0]})
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
    )
    assert processed_df["payload"].tolist() == [{"k": 1}, {"k": 2}]
    assert processed_df["a"].tolist() == [0.25, 0.75]


def test_contribution_keeps_all_null_object_columns():
    """An all-null object column carries no values, so filling it with zeros
    and dividing is harmless; keep it in the calculation as before."""
    df = DataFrame({"a": [1.0, 3.0], "empty": [None, None]})
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
    )
    assert processed_df.columns.tolist() == ["a", "empty"]
    assert processed_df["a"].tolist() == [0.25, 0.75]
    assert_array_equal(processed_df["empty"].tolist(), [nan, nan])


def test_contribution_on_decimal_columns_with_nulls():
    """A Decimal metric with nulls mixed in is still recognised as Decimal.

    `infer_dtype(..., skipna=True)` ignores the nulls when inferring the
    column's value type, matching a nullable NUMERIC column as returned by
    a driver like psycopg2.
    """
    df = DataFrame(
        {
            "label": ["x", "y", "z"],
            "a": [Decimal("1"), None, Decimal("3")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
    )
    assert processed_df["label"].tolist() == ["x", "y", "z"]
    assert processed_df["a"].tolist() == [0.25, 0.0, 0.75]


def test_contribution_row_selects_pivoted_columns_by_metric_label():
    """A bare metric label selects every pivoted `(metric, dimension)` column,
    leaving the other metrics (e.g. a hidden sort-only one) out of the row total."""
    df = DataFrame(
        {
            ("count", "X"): [1, 2],
            ("count", "Y"): [3, 2],
            ("sales", "X"): [100, 100],
            ("sales", "Y"): [100, 100],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        columns=["count"],
    )
    assert processed_df[("count", "X")].tolist() == [0.25, 0.5]
    assert processed_df[("count", "Y")].tolist() == [0.75, 0.5]
    assert processed_df[("sales", "X")].tolist() == [100, 100]


def test_contribution_over_a_window_requires_its_totals():
    """A rule that declares a row-limit window never divides by its own rows."""
    df = DataFrame({"a": [1, 3]})

    with pytest.raises(InvalidPostProcessingError, match="row limit"):
        contribution(df, columns=["a"], window_row_limit=10)


def test_contribution_over_a_window_divides_by_its_totals():
    df = DataFrame({"a": [1, 3]})

    result = contribution(
        df,
        columns=["a"],
        rename_columns=["%a"],
        contribution_totals={"a": 8},
        window_row_limit=10,
    )

    assert result["%a"].tolist() == [0.125, 0.375]


def test_contribution_over_a_window_refuses_a_column_without_a_total():
    """The window left the column out of its totals: it is not divided by
    nothing, it is refused."""
    df = DataFrame({"a": [1, 3], "b": [2, 2]})

    with pytest.raises(InvalidPostProcessingError, match="b is not numeric"):
        contribution(
            df,
            columns=["a", "b"],
            contribution_totals={"a": 8},
            window_row_limit=10,
        )


def test_contribution_across_row_on_decimal_columns() -> None:
    df = DataFrame(
        {
            "label": ["normal", "zero", "cancel", "null_none", "null_na"],
            "a": Series(
                [Decimal("1"), Decimal("0"), Decimal("1"), None, NA],
                dtype=object,
            ),
            "b": Series(
                [Decimal("3"), Decimal("0"), Decimal("-1"), Decimal("2"), Decimal("2")],
                dtype=object,
            ),
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["label"].tolist() == [
        "normal",
        "zero",
        "cancel",
        "null_none",
        "null_na",
    ]
    assert processed_df["a"].dtype == "float64"
    assert processed_df["b"].dtype == "float64"
    assert_array_equal(processed_df["a"].tolist(), [0.25, nan, inf, nan, nan])
    assert_array_equal(processed_df["b"].tolist(), [0.75, nan, -inf, 1.0, 1.0])


def test_contribution_across_row_on_mixed_decimal_and_float_columns() -> None:
    df = DataFrame(
        {
            "label": ["x", "y", "z"],
            "a": [Decimal("1"), Decimal("3"), Decimal("0")],
            "b": [3.0, 1.0, 0.0],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["label"].tolist() == ["x", "y", "z"]
    assert processed_df["a"].dtype == "float64"
    assert processed_df["b"].dtype == "float64"
    assert_array_equal(processed_df["a"].tolist(), [0.25, 0.75, nan])
    assert_array_equal(processed_df["b"].tolist(), [0.75, 0.25, nan])

    renamed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        columns=["a", "b"],
        rename_columns=["%a", "%b"],
    )
    assert renamed_df["a"].tolist() == [Decimal("1"), Decimal("3"), Decimal("0")]
    assert_array_equal(renamed_df["%a"].tolist(), [0.25, 0.75, nan])
    assert_array_equal(renamed_df["%b"].tolist(), [0.75, 0.25, nan])
