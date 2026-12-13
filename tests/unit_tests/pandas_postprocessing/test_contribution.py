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

import math
from datetime import datetime
from decimal import Decimal, localcontext, MAX_EMAX, MIN_EMIN, Overflow
from fractions import Fraction

import pytest
from numpy import inf, nan, signbit
from numpy.testing import assert_array_equal
from pandas import DataFrame, MultiIndex, NA, Series

from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import DTTM_ALIAS, PostProcessingContributionOrientation
from superset.utils.pandas_postprocessing import contribution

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


def test_contribution_across_row_on_decimal_columns() -> None:
    df = DataFrame(
        {
            "label": ["x", "y"],
            "a": [Decimal("1"), Decimal("3")],
            "b": [Decimal("3"), Decimal("1")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["label"].tolist() == ["x", "y"]
    assert processed_df["a"].dtype == "float64"
    assert processed_df["b"].dtype == "float64"
    assert_array_equal(processed_df["a"].tolist(), [0.25, 0.75])
    assert_array_equal(processed_df["b"].tolist(), [0.75, 0.25])


def test_contribution_across_row_on_decimal_zero_sum_rows() -> None:
    df = DataFrame(
        {
            "label": ["x", "y"],
            "a": [Decimal("0"), Decimal("1")],
            "b": [Decimal("0"), Decimal("3")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["a"].dtype == "float64"
    assert processed_df["b"].dtype == "float64"
    assert_array_equal(processed_df["a"].tolist(), [nan, 0.25])
    assert_array_equal(processed_df["b"].tolist(), [nan, 0.75])


def test_contribution_across_row_on_decimal_canceling_zero_sum() -> None:
    df = DataFrame(
        {
            "label": ["x", "y"],
            "a": [Decimal("1"), Decimal("1")],
            "b": [Decimal("-1"), Decimal("3")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["a"].dtype == "float64"
    assert processed_df["b"].dtype == "float64"
    assert_array_equal(processed_df["a"].tolist(), [inf, 0.25])
    assert_array_equal(processed_df["b"].tolist(), [-inf, 0.75])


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
    assert processed_df["a"].dtype == "float64"
    assert processed_df["b"].dtype == "float64"
    assert_array_equal(processed_df["a"].tolist(), [0.25, 0.75, nan])
    assert_array_equal(processed_df["b"].tolist(), [0.75, 0.25, nan])


def test_contribution_across_row_on_decimal_columns_preserves_nulls() -> None:
    """ROW orientation must keep missing cells as NaN rather than zero-filling."""
    df = DataFrame(
        {
            "label": ["w", "x", "y", "z"],
            "a": Series([Decimal("1"), None, Decimal("0"), NA], dtype=object),
            "b": Series([Decimal("3"), Decimal("2"), None, Decimal("1")], dtype=object),
            "empty": Series([None, None, None, None], dtype=object),
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["label"].tolist() == ["w", "x", "y", "z"]
    assert_array_equal(processed_df["a"].tolist(), [0.25, nan, nan, nan])
    assert_array_equal(processed_df["b"].tolist(), [0.75, 1.0, nan, 1.0])
    assert_array_equal(processed_df["empty"].tolist(), [nan, nan, nan, nan])


def test_contribution_across_row_on_decimal_with_rename_columns() -> None:
    df = DataFrame(
        {
            "label": ["x", "y"],
            "a": [Decimal("0"), Decimal("1")],
            "b": [Decimal("0"), Decimal("3")],
            "extra": [Decimal("10"), Decimal("20")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        columns=["a", "b"],
        rename_columns=["%a", "%b"],
    )
    assert processed_df["a"].tolist() == [Decimal("0"), Decimal("1")]
    assert processed_df["b"].tolist() == [Decimal("0"), Decimal("3")]
    assert processed_df["extra"].tolist() == [Decimal("10"), Decimal("20")]
    assert all(isinstance(val, Decimal) for val in processed_df["a"])
    assert_array_equal(processed_df["%a"].tolist(), [nan, 0.25])
    assert_array_equal(processed_df["%b"].tolist(), [nan, 0.75])


def test_contribution_across_row_on_pivoted_decimal_columns() -> None:
    columns = MultiIndex.from_tuples(
        [("count", "X"), ("count", "Y"), ("sales", "X"), ("sales", "Y")]
    )
    df = DataFrame(
        [
            [Decimal("0"), Decimal("0"), Decimal("100"), Decimal("200")],
            [Decimal("1"), Decimal("3"), Decimal("100"), Decimal("200")],
        ],
        columns=columns,
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        columns=["count"],
    )
    assert_array_equal(processed_df[("count", "X")].tolist(), [nan, 0.25])
    assert_array_equal(processed_df[("count", "Y")].tolist(), [nan, 0.75])
    assert processed_df[("sales", "X")].tolist() == [Decimal("100"), Decimal("100")]
    assert processed_df[("sales", "Y")].tolist() == [Decimal("200"), Decimal("200")]


def test_contribution_across_row_on_decimal_with_time_shifts() -> None:
    df = DataFrame(
        {
            DTTM_ALIAS: [
                datetime(2020, 7, 16, 14, 49),
                datetime(2020, 7, 16, 14, 50),
                datetime(2020, 7, 16, 14, 51),
            ],
            "a": [Decimal("0"), Decimal("1"), Decimal("3")],
            "b": [Decimal("0"), Decimal("3"), Decimal("1")],
            "a__1 week ago": Series([Decimal("1"), Decimal("0"), None], dtype=object),
            "b__1 week ago": [3.0, 0.0, 2.0],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        time_shifts=["1 week ago"],
    )
    assert_array_equal(processed_df["a"].tolist(), [nan, 0.25, 0.75])
    assert_array_equal(processed_df["b"].tolist(), [nan, 0.75, 0.25])
    assert_array_equal(processed_df["a__1 week ago"].tolist(), [0.25, nan, nan])
    assert_array_equal(processed_df["b__1 week ago"].tolist(), [0.75, nan, 1.0])


def test_contribution_across_row_on_pivoted_decimal_with_time_shifts() -> None:
    columns = MultiIndex.from_tuples(
        [
            ("count", "X"),
            ("count", "Y"),
            ("count__1 week ago", "X"),
            ("count__1 week ago", "Y"),
        ]
    )
    df = DataFrame(
        [
            [Decimal("0"), Decimal("0"), Decimal("1"), Decimal("3")],
            [Decimal("1"), Decimal("3"), Decimal("0"), Decimal("0")],
        ],
        columns=columns,
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        time_shifts=["1 week ago"],
    )
    assert_array_equal(processed_df[("count", "X")].tolist(), [nan, 0.25])
    assert_array_equal(processed_df[("count", "Y")].tolist(), [nan, 0.75])
    assert_array_equal(processed_df[("count__1 week ago", "X")].tolist(), [0.25, nan])
    assert_array_equal(processed_df[("count__1 week ago", "Y")].tolist(), [0.75, nan])


def test_contribution_across_row_on_large_decimal_columns() -> None:
    """Decimals above float64 max (~1.8e308) must divide before float cast."""
    df = DataFrame(
        {
            "label": ["x", "y"],
            "a": [Decimal("1e500"), Decimal("5e999999")],
            "b": [Decimal("1e500"), Decimal("5e999999")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["label"].tolist() == ["x", "y"]
    assert processed_df["a"].dtype == "float64"
    assert processed_df["b"].dtype == "float64"
    assert_array_equal(processed_df["a"].tolist(), [0.5, 0.5])
    assert_array_equal(processed_df["b"].tolist(), [0.5, 0.5])


def test_contribution_across_row_on_tiny_decimal_columns() -> None:
    """Decimals below float64 subnormal min (~5e-324) must divide before float cast."""
    df = DataFrame(
        {
            "label": ["x", "y"],
            "a": [Decimal("1e-500"), Decimal("3e-500")],
            "b": [Decimal("1e-500"), Decimal("1e-500")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert processed_df["a"].dtype == "float64"
    assert processed_df["b"].dtype == "float64"
    assert_array_equal(processed_df["a"].tolist(), [0.5, 0.75])
    assert_array_equal(processed_df["b"].tolist(), [0.5, 0.25])


def test_contribution_across_row_on_mixed_extreme_and_ordinary_values() -> None:
    df = DataFrame(
        {
            "label": ["dec_pair", "dec_tiny", "dec_and_float", "tiny_and_float"],
            "a": [
                Decimal("1e500"),
                Decimal("1e-500"),
                Decimal("1e500"),
                Decimal("1e-500"),
            ],
            "b": [Decimal("1"), Decimal("1"), Decimal("0"), Decimal("0")],
            "c": [0.0, 0.0, 1.0, 1.0],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert_array_equal(processed_df["a"].tolist(), [1.0, 0.0, 1.0, 0.0])
    assert_array_equal(processed_df["b"].tolist(), [0.0, 1.0, 0.0, 0.0])
    assert_array_equal(processed_df["c"].tolist(), [0.0, 0.0, 0.0, 1.0])


def test_contribution_across_column_on_extreme_decimal_columns() -> None:
    df = DataFrame(
        {
            "label": ["x", "y", "z"],
            "a": [Decimal("1e500"), None, Decimal("1e500")],
            "b": [Decimal("1e-500"), Decimal("3e-500"), Decimal("0")],
            "c": [Decimal("1e500"), Decimal("1"), Decimal("0")],
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.COLUMN,
    )
    assert_array_equal(processed_df["a"].tolist(), [0.5, 0.0, 0.5])
    assert_array_equal(processed_df["b"].tolist(), [0.25, 0.75, 0.0])
    assert_array_equal(processed_df["c"].tolist(), [1.0, 0.0, 0.0])

    totals_df = contribution(
        DataFrame({"a": [Decimal("1e500"), Decimal("1e500")]}),
        orientation=PostProcessingContributionOrientation.COLUMN,
        columns=["a"],
        rename_columns=["%a"],
        contribution_totals={"a": Decimal("4e500")},
    )
    assert_array_equal(totals_df["%a"].tolist(), [0.25, 0.25])
    assert totals_df["a"].tolist() == [Decimal("1e500"), Decimal("1e500")]


def test_contribution_across_row_on_extreme_decimal_nulls_and_rename() -> None:
    df = DataFrame(
        {
            "label": ["large", "zero", "nulls", "snan"],
            "a": Series(
                [Decimal("1e500"), Decimal("0"), Decimal("1e-500"), Decimal("sNaN")],
                dtype=object,
            ),
            "b": Series(
                [Decimal("1e500"), Decimal("0"), NA, Decimal("2")],
                dtype=object,
            ),
            "c": Series([None, None, None, None], dtype=object),
        }
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        columns=["a", "b", "c"],
        rename_columns=["%a", "%b", "%c"],
    )
    assert processed_df["a"].iloc[0] == Decimal("1e500")
    assert_array_equal(processed_df["%a"].tolist(), [0.5, nan, 1.0, nan])
    assert_array_equal(processed_df["%b"].tolist(), [0.5, nan, nan, 1.0])
    assert_array_equal(processed_df["%c"].tolist(), [nan, nan, nan, nan])


def test_contribution_across_row_on_pivoted_and_time_shifted_extreme_decimals() -> None:
    columns = MultiIndex.from_tuples(
        [
            ("count", "X"),
            ("count", "Y"),
            ("count__1 week ago", "X"),
            ("count__1 week ago", "Y"),
        ]
    )
    df = DataFrame(
        [
            [Decimal("1e500"), Decimal("1e500"), Decimal("1e-500"), Decimal("3e-500")],
            [Decimal("0"), Decimal("0"), Decimal("1e500"), Decimal("1")],
        ],
        columns=columns,
    )
    processed_df = contribution(
        df,
        orientation=PostProcessingContributionOrientation.ROW,
        time_shifts=["1 week ago"],
    )
    assert_array_equal(processed_df[("count", "X")].tolist(), [0.5, nan])
    assert_array_equal(processed_df[("count", "Y")].tolist(), [0.5, nan])
    assert_array_equal(processed_df[("count__1 week ago", "X")].tolist(), [0.25, 1.0])
    assert_array_equal(processed_df[("count__1 week ago", "Y")].tolist(), [0.75, 0.0])


def test_contribution_across_row_on_beyond_million_exponent_decimals() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        big_one = Decimal("1e1000100")
        big_three = Decimal("3e1000100")
        tiny_one = Decimal("1e-1000200")
        tiny_three = Decimal("3e-1000200")

    # Outside the elevated localcontext, default Decimal context still has Emax=999999.
    df = DataFrame(
        {
            "a": [big_one, tiny_one, big_one, tiny_one, big_one],
            "b": [big_one, tiny_one, big_three, tiny_three, Decimal("1")],
        }
    )
    processed_df = contribution(
        df, orientation=PostProcessingContributionOrientation.ROW
    )
    assert_array_equal(processed_df["a"].tolist(), [0.5, 0.5, 0.25, 0.25, 1.0])
    assert_array_equal(processed_df["b"].tolist(), [0.5, 0.5, 0.75, 0.75, 0.0])


def test_contribution_at_decimal_emax_and_emin_boundaries() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        five_max = Decimal(f"5e{MAX_EMAX}")
        neg_five_max = Decimal(f"-5e{MAX_EMAX}")
        one_min = Decimal(f"1e{MIN_EMIN}")

    df = DataFrame(
        {
            "a": [five_max, one_min, five_max, five_max],
            "b": [five_max, one_min, neg_five_max, five_max],
            "c": [Decimal("0"), Decimal("0"), one_min, one_min],
        }
    )
    # Also ensure outer Overflow trap disabled does not defeat boundary scaling.
    with localcontext() as caller_ctx:
        caller_ctx.traps[Overflow] = False
        processed_df = contribution(
            df, orientation=PostProcessingContributionOrientation.ROW
        )
    assert_array_equal(processed_df["a"].tolist(), [0.5, 0.5, inf, 0.5])
    assert_array_equal(processed_df["b"].tolist(), [0.5, 0.5, -inf, 0.5])
    assert_array_equal(processed_df["c"].tolist(), [0.0, 0.0, 1.0, 0.0])


def test_contribution_across_column_on_beyond_million_exponent_decimals() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        big_one = Decimal("1e1000100")
        big_two = Decimal("2e1000100")
        tiny_one = Decimal("1e-1000200")
        tiny_three = Decimal("3e-1000200")
        five_max = Decimal(f"5e{MAX_EMAX}")

    df = DataFrame(
        {
            "big": [big_one, big_one],
            "tiny": [tiny_one, tiny_three],
            "max_col": [five_max, five_max],
        }
    )
    processed_df = contribution(
        df, orientation=PostProcessingContributionOrientation.COLUMN
    )
    assert_array_equal(processed_df["big"].tolist(), [0.5, 0.5])
    assert_array_equal(processed_df["tiny"].tolist(), [0.25, 0.75])
    assert_array_equal(processed_df["max_col"].tolist(), [0.5, 0.5])

    totals_df = contribution(
        DataFrame({"big": [big_one, big_one]}),
        orientation=PostProcessingContributionOrientation.COLUMN,
        columns=["big"],
        rename_columns=["%big"],
        contribution_totals={"big": big_two},
    )
    assert_array_equal(totals_df["%big"].tolist(), [0.5, 0.5])


def test_contribution_across_row_cancellation_independent_of_column_order() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        huge = Decimal("1e1000100")
        neg_huge = Decimal("-1e1000100")
        tiny_one = Decimal("1e-1000200")
        tiny_three = Decimal("3e-1000200")

    order1_df = contribution(
        DataFrame(
            [
                [Decimal("1e500"), Decimal("1"), Decimal("-1e500")],
                [huge, Decimal("1"), neg_huge],
            ],
            columns=["a", "b", "c"],
        ),
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert_array_equal(order1_df["a"].tolist(), [inf, inf])
    assert_array_equal(order1_df["b"].tolist(), [1.0, 1.0])
    assert_array_equal(order1_df["c"].tolist(), [-inf, -inf])

    order2_df = contribution(
        DataFrame(
            [
                [Decimal("1e500"), Decimal("-1e500"), Decimal("1")],
                [huge, neg_huge, Decimal("1")],
            ],
            columns=["a", "b", "c"],
        ),
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert_array_equal(order2_df["a"].tolist(), [inf, inf])
    assert_array_equal(order2_df["b"].tolist(), [-inf, -inf])
    assert_array_equal(order2_df["c"].tolist(), [1.0, 1.0])

    # Verify finite share calculation on surviving columns in both column orders,
    # bridging carries, and high-precision multi-digit Decimals.
    wide1 = contribution(
        DataFrame(
            [
                [Decimal("1e500"), Decimal("1"), Decimal("-1e500"), Decimal("3")],
                [huge, tiny_one, neg_huge, tiny_three],
                [Decimal(10**500 + 1), Decimal("-1e500"), Decimal("1"), Decimal("2")],
            ],
            columns=["w", "x", "y", "z"],
        ),
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert_array_equal(wide1["w"].tolist(), [inf, inf, inf])
    assert_array_equal(wide1["x"].tolist(), [0.25, 0.25, -inf])
    assert_array_equal(wide1["y"].tolist(), [-inf, -inf, 0.25])
    assert_array_equal(wide1["z"].tolist(), [0.75, 0.75, 0.5])

    wide2 = contribution(
        DataFrame(
            [
                [Decimal("1e500"), Decimal("-1e500"), Decimal("1"), Decimal("3")],
                [huge, neg_huge, tiny_one, tiny_three],
                [Decimal("-1e500"), Decimal(10**500 + 1), Decimal("1"), Decimal("2")],
            ],
            columns=["w", "y", "x", "z"],
        ),
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert_array_equal(wide2["w"].tolist(), [inf, inf, -inf])
    assert_array_equal(wide2["y"].tolist(), [-inf, -inf, inf])
    assert_array_equal(wide2["x"].tolist(), [0.25, 0.25, 0.25])
    assert_array_equal(wide2["z"].tolist(), [0.75, 0.75, 0.5])

    carry_df = contribution(
        DataFrame(
            [
                [
                    Decimal("2000"),
                    Decimal("99"),
                    Decimal("1"),
                    Decimal("-2100"),
                    Decimal("5"),
                ],
                [
                    Decimal("2e1000"),
                    Decimal("9.9e998"),
                    Decimal("1e997"),
                    Decimal("-2.1e1000"),
                    Decimal("5"),
                ],
            ],
            columns=["a", "b", "c", "d", "e"],
        ),
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert_array_equal(carry_df.iloc[0].tolist(), [400.0, 19.8, 0.2, -420.0, 1.0])
    assert_array_equal(carry_df.iloc[1].tolist(), [inf, inf, inf, -inf, 1.0])


def test_contribution_across_column_cancellation_across_row_orders() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        huge = Decimal("1e1000100")
        neg_huge = Decimal("-1e1000100")

    df = DataFrame(
        {
            "order1": [Decimal("1e500"), Decimal("1"), Decimal("-1e500"), Decimal("3")],
            "order2": [Decimal("1e500"), Decimal("-1e500"), Decimal("1"), Decimal("3")],
            "huge1": [huge, Decimal("1"), neg_huge, Decimal("3")],
            "huge2": [huge, neg_huge, Decimal("1"), Decimal("3")],
        }
    )
    processed_df = contribution(
        df, orientation=PostProcessingContributionOrientation.COLUMN
    )
    assert_array_equal(processed_df["order1"].tolist(), [inf, 0.25, -inf, 0.75])
    assert_array_equal(processed_df["order2"].tolist(), [inf, -inf, 0.25, 0.75])
    assert_array_equal(processed_df["huge1"].tolist(), [inf, 0.25, -inf, 0.75])
    assert_array_equal(processed_df["huge2"].tolist(), [inf, -inf, 0.25, 0.75])


def test_contribution_across_row_28_col_overflow_recovery_preserves_tiny_values() -> (
    None
):
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        five_max = Decimal(f"5e{MAX_EMAX}")
        neg_five_max = Decimal(f"-5e{MAX_EMAX}")
        one_min = Decimal(f"1e{MIN_EMIN}")

    base_row = [five_max, five_max, neg_five_max, neg_five_max, one_min] + [
        Decimal("0")
    ] * 23
    expected_base = [inf, inf, -inf, -inf, 1.0] + [0.0] * 23

    # Permutations across 28 columns: positives first, zeros first, interleaved,
    # and tiny first.
    permutations = [
        list(range(28)),
        list(range(5, 28)) + [4, 0, 1, 2, 3],
        [0, 5, 2, 4, 1] + list(range(6, 28)) + [3],
        [4, 0, 1, 2, 3] + list(range(5, 28)),
    ]
    rows = [[base_row[i] for i in perm] for perm in permutations]
    expected_rows = [[expected_base[i] for i in perm] for perm in permutations]

    for row, want in zip(rows, expected_rows, strict=True):
        df = DataFrame([row], columns=[f"c{idx}" for idx in range(28)])
        processed = contribution(
            df, orientation=PostProcessingContributionOrientation.ROW
        )
        actual = processed.iloc[0].tolist()
        assert_array_equal(actual, want)
        assert not any(signbit(val) for val in actual if val == 0.0)

    # Same 28-element cancellation scenario in COLUMN orientation.
    col_df = DataFrame({"col": base_row})
    processed_col = contribution(
        col_df, orientation=PostProcessingContributionOrientation.COLUMN
    )
    assert_array_equal(processed_col["col"].tolist(), expected_base)


def test_contribution_overflow_fallback_mixed_and_negative_values() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        five_max = Decimal(f"5e{MAX_EMAX}")
        six_max = Decimal(f"6e{MAX_EMAX}")
        neg_five_max = Decimal(f"-5e{MAX_EMAX}")
        one_min = Decimal(f"1e{MIN_EMIN}")
        neg_one_min = Decimal(f"-1e{MIN_EMIN}")
        neg_three_min = Decimal(f"-3e{MIN_EMIN}")

    # Negative tiny survivor (28 cols) and mixed-sign tiny survivors (28 cols).
    neg_tiny_row = [five_max, five_max, neg_five_max, neg_five_max, neg_one_min] + [
        Decimal("0")
    ] * 23
    mixed_tiny_row = [
        five_max,
        five_max,
        neg_five_max,
        neg_five_max,
        one_min,
        neg_three_min,
    ] + [Decimal("0")] * 22

    # Partial cancellation staying within MAX_EMAX and permanent overflows (+/-).
    partial_high_row = [six_max, six_max, neg_five_max, neg_five_max, neg_one_min] + [
        Decimal("0")
    ] * 23
    pos_perm_row = [five_max, five_max, five_max, neg_one_min, Decimal("-0")] + [
        Decimal("0")
    ] * 23
    neg_perm_row = [
        neg_five_max,
        neg_five_max,
        neg_five_max,
        neg_one_min,
        one_min,
        Decimal("-0"),
    ] + [Decimal("0")] * 22

    df = DataFrame(
        [neg_tiny_row, mixed_tiny_row, partial_high_row, pos_perm_row, neg_perm_row],
        columns=[f"c{idx}" for idx in range(28)],
    )
    out = contribution(df, orientation=PostProcessingContributionOrientation.ROW)

    assert_array_equal(out.iloc[0].tolist(), [-inf, -inf, inf, inf, 1.0] + [0.0] * 23)
    assert_array_equal(
        out.iloc[1].tolist(), [-inf, -inf, inf, inf, -0.5, 1.5] + [0.0] * 22
    )
    assert_array_equal(out.iloc[2].tolist(), [3.0, 3.0, -2.5, -2.5, 0.0] + [0.0] * 23)
    assert out.iloc[3, 0] == pytest.approx(1 / 3, rel=1e-15)
    assert out.iloc[3, 3] == 0.0
    assert signbit(out.iloc[3, 3])
    assert out.iloc[3, 4] == 0.0
    assert signbit(out.iloc[3, 4])
    assert out.iloc[3, 5] == 0.0
    assert not signbit(out.iloc[3, 5])

    assert out.iloc[4, 0] == pytest.approx(1 / 3, rel=1e-15)
    assert out.iloc[4, 3] == 0.0
    assert not signbit(out.iloc[4, 3])
    assert out.iloc[4, 4] == 0.0
    assert signbit(out.iloc[4, 4])
    assert out.iloc[4, 5] == 0.0
    assert not signbit(out.iloc[4, 5])

    # Infinity present alongside overflowing finite boundary terms.
    inf_df = DataFrame(
        [[five_max, five_max, Decimal("Infinity"), one_min]],
        columns=["a", "b", "c", "d"],
    )
    out_inf = contribution(
        inf_df, orientation=PostProcessingContributionOrientation.ROW
    )
    assert_array_equal(out_inf.iloc[0].tolist(), [0.0, 0.0, nan, 0.0])


def test_contribution_wide_digit_span_float64_precision() -> None:
    # Verify exact float64 accuracy when subdominant terms sit within float64 precision
    # (~16 digits), near the reduction gap, and under cancellation across 65+ digits.
    df = DataFrame(
        [
            [Decimal("1e100"), Decimal("1e85"), Decimal("1e35"), Decimal("-1e35")],
            [Decimal("1e100"), Decimal("-1e100"), Decimal("1e35"), Decimal("3e35")],
            [Decimal("1e100"), Decimal("1e85"), Decimal("1e10"), Decimal("1e5")],
        ],
        columns=["a", "b", "c", "d"],
    )
    out = contribution(df, orientation=PostProcessingContributionOrientation.ROW)
    expected_a0 = 1.0 / (1.0 + 1e-15)
    expected_b0 = 1e-15 / (1.0 + 1e-15)
    assert out.loc[0, "a"] == pytest.approx(expected_a0, rel=1e-15)
    assert out.loc[0, "b"] == pytest.approx(expected_b0, rel=1e-15)
    assert out.loc[1, "a"] == 2.5e64
    assert out.loc[1, "b"] == -2.5e64
    assert out.loc[1, "c"] == 0.25
    assert out.loc[1, "d"] == 0.75
    assert out.loc[2, "a"] == pytest.approx(expected_a0, rel=1e-15)
    assert out.loc[2, "b"] == pytest.approx(expected_b0, rel=1e-15)
    assert out.loc[2, "c"] == pytest.approx(1e-90 / (1.0 + 1e-15), rel=1e-15)
    assert out.loc[2, "d"] == pytest.approx(1e-95 / (1.0 + 1e-15), rel=1e-15)


def test_contribution_halfway_tie_breaking_with_tiny_tail() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN
        tiny_million = Decimal("1e-1000200")

    a = Decimal(2**54 - 1)
    b = Decimal(2**54 + 1)
    c = Decimal("1e-100")

    row_df = DataFrame(
        [
            [a, b, c, Decimal("0")],
            [a, b, -c, Decimal("0")],
            [a, b, c, -c],
            [a, b, tiny_million, Decimal("0")],
            [Decimal(-(2**54 - 1)), Decimal(3 * 2**54 - 1), c, Decimal("0")],
            [Decimal(-(2**54 - 1)), Decimal(3 * 2**54 - 1), -c, Decimal("0")],
            [Decimal(2**53 + 1), Decimal(2**53 - 1), -c, Decimal("0")],
        ],
        columns=["a", "b", "c", "d"],
    )
    out_row = contribution(
        row_df, orientation=PostProcessingContributionOrientation.ROW
    )
    assert out_row.loc[0, "a"] == 0.49999999999999994
    assert out_row.loc[1, "a"] == 0.5
    assert out_row.loc[2, "a"] == 0.5
    assert out_row.loc[3, "a"] == 0.49999999999999994
    assert out_row.loc[4, "a"] == -0.49999999999999994
    assert out_row.loc[5, "a"] == -0.5
    assert out_row.loc[6, "a"] == 0.5000000000000001

    col_df = DataFrame({"col": [a, b, c]})
    out_col = contribution(
        col_df, orientation=PostProcessingContributionOrientation.COLUMN
    )
    assert out_col.loc[0, "col"] == 0.49999999999999994
    assert out_col.loc[1, "col"] == 0.5


def test_contribution_directional_tail_tie_refinement() -> None:
    with localcontext() as ctx:
        ctx.prec = 400
        mid = (
            Decimal("0.5") + Decimal.from_float(math.nextafter(0.5, -math.inf))
        ) * Decimal("0.5")
        low_float = math.nextafter(0.5, -math.inf)

        # Positive residual (+1e-110) overridden by larger tail (+1e-100).
        a_pos_small = mid + Decimal("1e-110")
        b_pos_small = Decimal(1) - a_pos_small
        c_100 = Decimal("1e-100")

        # Negative residual (-1e-110), negative tie share, and larger/smaller tails.
        a_neg_small = mid - Decimal("1e-110")
        b_neg_small = Decimal(1) - a_neg_small

        a_pos_big = mid + Decimal("1e-100")
        b_pos_big = Decimal(1) - a_pos_big

        a_neg_big = mid - Decimal("1e-100")
        b_neg_big = Decimal(1) - a_neg_big

        a_neg_share = -(mid + Decimal("1e-110"))
        b_neg_share = Decimal(1) - a_neg_share

        # Exact same-scale cancellation resolved by a deeper tail term.
        a_cancel_res = mid + mid * Decimal("1e-100")
        b_cancel_res = Decimal(1) - a_cancel_res

        # Deeper residual overridden by surviving tail after multiple cancellations.
        a_pos_tiny = mid + Decimal("1e-350")
        b_pos_tiny = Decimal(1) - a_pos_tiny

    rows: list[tuple[list[Decimal], float]] = [
        ([a_pos_small, b_pos_small, c_100], low_float),
        ([a_pos_small, b_pos_small, -c_100], 0.5),
        ([a_neg_small, b_neg_small, -c_100], 0.5),
        ([a_neg_small, b_neg_small, c_100], low_float),
        ([a_neg_share, b_neg_share, c_100], -low_float),
        ([a_neg_share, b_neg_share, -c_100], -0.5),
        ([a_pos_big, b_pos_big, Decimal("1e-200")], 0.5),
        ([a_neg_big, b_neg_big, Decimal("-1e-200")], low_float),
        ([a_cancel_res, b_cancel_res, c_100, Decimal("1e-200")], low_float),
        ([a_cancel_res, b_cancel_res, c_100, Decimal("-1e-200")], 0.5),
        ([a_pos_small, b_pos_small, c_100, -c_100], 0.5),
        (
            [a_pos_small, b_pos_small, c_100, -c_100, Decimal("1e-200")],
            0.5,
        ),
        (
            [
                a_pos_tiny,
                b_pos_tiny,
                c_100,
                Decimal("1e-200"),
                -c_100,
                Decimal("-1e-200"),
                Decimal("1e-300"),
            ],
            low_float,
        ),
    ]

    for row, expected_a in rows:
        exact_a = float(Fraction(row[0]) / sum(Fraction(val) for val in row))
        assert exact_a == expected_a
        df = DataFrame([row], columns=[f"c{idx}" for idx in range(len(row))])
        out = contribution(df, orientation=PostProcessingContributionOrientation.ROW)
        assert out.loc[0, "c0"] == exact_a

    # Also test a huge separation where residual (1e-100000) is dwarfed by 1e-100 tail.
    with localcontext() as ctx:
        ctx.prec = 100020
        a_ultra = mid + Decimal("1e-100000")
        b_ultra = Decimal(1) - a_ultra
    out_ultra = contribution(
        DataFrame([[a_ultra, b_ultra, c_100]], columns=["a", "b", "c"]),
        orientation=PostProcessingContributionOrientation.ROW,
    )
    assert out_ultra.loc[0, "a"] == low_float


def test_contribution_boundary_overflow_tail_midpoint_oracle() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN

        # Path 2 (permanent overflow > MAX_EMAX):
        # Sum of 5 leading high terms = 2^57 * 10^(MAX_EMAX - 16) > 10^MAX_EMAX.
        # Exact ratio without tail = (2^54 - 1) / 2^57 = 0.125 - 2^-57 (exact tie).
        s2 = MAX_EMAX - 16
        a2 = Decimal(2**54 - 1).scaleb(s2)
        b2 = Decimal(2**54 + 1).scaleb(s2)
        k2 = Decimal(2**55).scaleb(s2)
        c2_hi = Decimal(f"1e{MAX_EMAX - 110}")
        offset2 = MAX_EMAX - 110

        path2_pos = [a2, b2, k2, k2, k2, c2_hi]
        path2_neg = [a2, b2, k2, k2, k2, -c2_hi]

        # Path 2 where high_tail cancels/is empty and unscaled rest breaks the tie.
        path2_rest_pos = [a2, b2, k2, k2, k2, c2_hi, -c2_hi, Decimal("1e-100")]
        path2_rest_neg = [a2, b2, k2, k2, k2, Decimal("-1e-100")]
        path2_min_pos = [a2, b2, k2, k2, k2, Decimal(f"1e{MIN_EMIN}")]

        # Path 1 (transient overflow, restored sum <= MAX_EMAX):
        # Canceling +/-9eMAX triggers overflow; remaining sum = 2^55 * 10^(MAX-20).
        # Ratio a1 / total_restored = 0.5 - 2^-55 (exact tie), with tail at MAX - 120.
        s1 = MAX_EMAX - 20
        p1 = Decimal(f"9e{MAX_EMAX}")
        a1 = Decimal(2**54 - 1).scaleb(s1)
        b1 = Decimal(2**54 + 1).scaleb(s1)
        c1_hi = Decimal(f"1e{MAX_EMAX - 120}")
        offset1 = MAX_EMAX - 120

        path1_pos = [p1, p1, -p1, -p1, a1, b1, c1_hi]
        path1_neg = [p1, p1, -p1, -p1, a1, b1, -c1_hi]

    # Exact Fraction oracles by factoring common 10^offset power from homogeneous terms.
    for row, idx_a, offset, want_a in [
        (path2_pos, 0, offset2, math.nextafter(0.125, -math.inf)),
        (path2_neg, 0, offset2, 0.125),
        (path1_pos, 4, offset1, math.nextafter(0.5, -math.inf)),
        (path1_neg, 4, offset1, 0.5),
    ]:
        with localcontext() as ctx:
            ctx.Emax = MAX_EMAX
            ctx.Emin = MIN_EMIN
            scaled_fracs = [Fraction(v.scaleb(-offset)) for v in row]
        oracle_a = float(scaled_fracs[idx_a] / sum(scaled_fracs))
        assert oracle_a == want_a

        df = DataFrame([row], columns=[f"c{i}" for i in range(len(row))])
        out = contribution(df, orientation=PostProcessingContributionOrientation.ROW)
        assert out.iloc[0, idx_a] == oracle_a

    # Also verify COLUMN mode on Path 2 positive and negative high_tail.
    out_col2 = contribution(
        DataFrame({"pos": path2_pos, "neg": path2_neg}),
        orientation=PostProcessingContributionOrientation.COLUMN,
    )
    assert out_col2.loc[0, "pos"] == math.nextafter(0.125, -math.inf)
    assert out_col2.loc[0, "neg"] == 0.125

    # Verify Path 2 fallback when tie is broken only by unscaled rest (< MAX_EMAX // 2).
    for row, want_a in [
        (path2_rest_pos, math.nextafter(0.125, -math.inf)),
        (path2_rest_neg, 0.125),
        (path2_min_pos, math.nextafter(0.125, -math.inf)),
        ([a2, b2, k2, k2, k2, -Decimal(f"1e{MIN_EMIN}")], 0.125),
    ]:
        df = DataFrame([row], columns=[f"c{i}" for i in range(len(row))])
        out = contribution(df, orientation=PostProcessingContributionOrientation.ROW)
        assert out.iloc[0, 0] == want_a
        assert out.iloc[0, -1] == 0.0


def test_contribution_boundary_overflow_nonzero_residual_reversed_by_rest() -> None:
    with localcontext() as ctx:
        ctx.Emax = MAX_EMAX
        ctx.Emin = MIN_EMIN

        s2 = MAX_EMAX - 16
        a2 = Decimal(2**54 - 1).scaleb(s2)
        b2 = Decimal(2**54 + 1).scaleb(s2)
        k2 = Decimal(2**55).scaleb(s2)

        # High-tier tail terms >= _BOUNDARY_PIVOT whose cancellation leaves a nonzero
        # residual smaller than unscaled rest elements (< _BOUNDARY_PIVOT).
        pivot = MAX_EMAX // 2
        h_one_plus = Decimal("1." + "0" * 19 + "1").scaleb(pivot)
        neg_h_one_plus = -h_one_plus
        h_neg_one = -Decimal("1").scaleb(pivot)
        h_pos_one = -h_neg_one
        h_cancel_lead = Decimal("1.001").scaleb(pivot)

        r_neg_large = Decimal(f"-1e{pivot - 1}")
        r_pos_large = Decimal(f"1e{pivot - 1}")
        r_cancel = Decimal(f"-1e{pivot - 3}")
        r_tie_pos = Decimal(f"1e{pivot - 100}")
        r_tie_neg = Decimal(f"-1e{pivot - 100}")
        one_min = Decimal(f"1e{MIN_EMIN}")
        neg_one_min = -one_min

        lead_frac = Fraction(a2.scaleb(-s2)) / sum(
            Fraction(v.scaleb(-s2)) for v in [a2, b2, k2, k2, k2]
        )

    low_float = math.nextafter(0.125, -math.inf)
    assert lead_frac == Fraction(1, 8) - Fraction(1, 2**57)

    cases: list[tuple[list[Decimal], list[Decimal], float]] = [
        # Positive high_tail residual (+1e(pivot-20)) overridden by -1e(pivot-1).
        (
            [a2, b2, k2, k2, k2, h_one_plus, h_neg_one, r_neg_large],
            [h_one_plus, h_neg_one, r_neg_large],
            0.125,
        ),
        # Negative high_tail residual (-1e(pivot-20)) overridden by +1e(pivot-1).
        (
            [a2, b2, k2, k2, k2, neg_h_one_plus, h_pos_one, r_pos_large],
            [neg_h_one_plus, h_pos_one, r_pos_large],
            low_float,
        ),
        # Inter-tier cancellation between high_tail (+1e(P-3)) and rest (-1e(P-3)).
        (
            [a2, b2, k2, k2, k2, h_cancel_lead, h_neg_one, r_cancel],
            [h_cancel_lead, h_neg_one, r_cancel],
            0.125,
        ),
        # Inter-tier cancellation resolved by deeper positive/negative rest survivor.
        (
            [a2, b2, k2, k2, k2, h_cancel_lead, h_neg_one, r_cancel, r_tie_pos],
            [h_cancel_lead, h_neg_one, r_cancel, r_tie_pos],
            low_float,
        ),
        (
            [a2, b2, k2, k2, k2, h_cancel_lead, h_neg_one, r_cancel, r_tie_neg],
            [h_cancel_lead, h_neg_one, r_cancel, r_tie_neg],
            0.125,
        ),
        # Nonzero high_tail residual (+1e(P-20)) kept over -1e(MIN_EMIN) in rest.
        (
            [a2, b2, k2, k2, k2, h_one_plus, h_neg_one, neg_one_min],
            [h_one_plus, h_neg_one],
            low_float,
        ),
    ]

    tail_offset = pivot - 100
    for row, oracle_tail, expected_a in cases:
        with localcontext() as ctx:
            ctx.Emax = MAX_EMAX
            ctx.Emin = MIN_EMIN
            delta_frac = sum(Fraction(t.scaleb(-tail_offset)) for t in oracle_tail)
        # Midpoint lead_frac rounds down iff total perturbation delta_frac > 0.
        assert (low_float if delta_frac > 0 else 0.125) == expected_a
        df = DataFrame([row], columns=[f"c{idx}" for idx in range(len(row))])
        out = contribution(df, orientation=PostProcessingContributionOrientation.ROW)
        assert out.iloc[0, 0] == expected_a
        assert out.iloc[0, -1] == 0.0

    # Also test COLUMN orientation for both reversal directions.
    col_out = contribution(
        DataFrame(
            {
                "dir1": [a2, b2, k2, k2, k2, h_one_plus, h_neg_one, r_neg_large],
                "dir2": [a2, b2, k2, k2, k2, neg_h_one_plus, h_pos_one, r_pos_large],
            }
        ),
        orientation=PostProcessingContributionOrientation.COLUMN,
    )
    assert col_out.loc[0, "dir1"] == 0.125
    assert col_out.loc[0, "dir2"] == low_float
