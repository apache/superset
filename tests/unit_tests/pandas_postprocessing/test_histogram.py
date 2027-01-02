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
import pytest
from pandas import DataFrame

from superset.exceptions import InvalidPostProcessingError
from superset.utils.pandas_postprocessing import histogram

data = DataFrame(
    {
        "group": ["A", "A", "B", "B", "A", "A", "B", "B", "A", "A"],
        "a": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
        "b": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
    }
)

bins = 5


def test_histogram_no_groupby():
    data_with_no_groupings = DataFrame(
        {"a": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10], "b": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]}
    )
    result = histogram(data_with_no_groupings, "a", [], bins)
    assert result.shape == (1, bins)
    assert result.columns.tolist() == [
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    assert result.values.tolist() == [[2, 2, 2, 2, 2]]


def test_histogram_with_groupby():
    result = histogram(data, "a", ["group"], bins)
    assert result.shape == (2, bins + 1)
    assert result.columns.tolist() == [
        "group",
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    assert result.values.tolist() == [["A", 2, 0, 2, 0, 2], ["B", 0, 2, 0, 2, 0]]


def test_histogram_preserves_null_groupby_values():
    df = DataFrame(
        {
            "group": ["A", None, "A", None],
            "value": [1, 2, 3, 4],
        }
    )

    result = histogram(df, "value", ["group"], bins=2)

    assert result.shape == (2, 3)
    assert result.loc[result["group"] == "A"].iloc[0, 1:].tolist() == [1, 1]
    assert result.loc[result["group"].isna()].iloc[0, 1:].tolist() == [1, 1]


def test_histogram_keeps_group_with_all_null_values():
    df = DataFrame(
        {
            "group": ["A", "A", "B", "B"],
            "value": [1.0, 2.0, None, None],
        }
    )

    result = histogram(df, "value", ["group"], bins=2)

    assert result["group"].tolist() == ["A", "B"]
    assert result.values.tolist() == [["A", 1, 1], ["B", 0, 0]]


def test_histogram_keeps_group_with_all_null_values_normalized():
    df = DataFrame(
        {
            "group": ["A", "A", "B", "B"],
            "value": [1.0, 2.0, None, None],
        }
    )

    result = histogram(df, "value", ["group"], bins=2, normalize=True)

    assert result["group"].tolist() == ["A", "B"]
    assert result.iloc[0, 1:].tolist() == pytest.approx([0.5, 0.5])
    assert result.iloc[1, 1:].tolist() == pytest.approx([0.0, 0.0])


def test_histogram_with_groupby_and_normalize():
    result = histogram(data, "a", ["group"], bins, normalize=True)
    assert result.shape == (2, bins + 1)
    assert result.columns.tolist() == [
        "group",
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    assert result.values.tolist() == [
        ["A", 0.2, 0.0, 0.2, 0.0, 0.2],
        ["B", 0.0, 0.2, 0.0, 0.2, 0.0],
    ]


def test_histogram_with_groupby_and_cumulative():
    result = histogram(data, "a", ["group"], bins, cumulative=True)
    assert result.shape == (2, bins + 1)
    assert result.columns.tolist() == [
        "group",
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    assert result.values.tolist() == [["A", 2, 2, 4, 4, 6], ["B", 0, 2, 2, 4, 4]]


def test_histogram_with_groupby_and_cumulative_and_normalize():
    result = histogram(data, "a", ["group"], bins, cumulative=True, normalize=True)
    assert result.shape == (2, bins + 1)
    assert result.columns.tolist() == [
        "group",
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    # each bin holds the share of all data points that are in the group and up to
    # that bin
    assert result["group"].tolist() == ["A", "B"]
    assert result.iloc[0, 1:].tolist() == pytest.approx([0.2, 0.2, 0.4, 0.4, 0.6])
    assert result.iloc[1, 1:].tolist() == pytest.approx([0.0, 0.2, 0.2, 0.4, 0.4])


def test_histogram_cumulative_and_normalize_ends_at_one():
    data_with_no_groupings = DataFrame({"a": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]})
    result = histogram(
        data_with_no_groupings, "a", [], bins, cumulative=True, normalize=True
    )
    assert result.shape == (1, bins)
    assert result.values.tolist()[0] == pytest.approx([0.2, 0.4, 0.6, 0.8, 1.0])


def test_histogram_with_non_numeric_column():
    try:
        histogram(data, "group", None, bins)
    except ValueError as e:
        assert str(e) == "Column 'group' contains non-numeric values"  # noqa: PT017


def test_histogram_with_some_non_numeric_values():
    data_with_non_numeric = DataFrame(
        {
            "group": ["A", "A", "B", "B", "A", "A", "B", "B", "A", "A"],
            "a": [1, 2, 3, 4, 5, 6, 7, 8, 9, "10"],
            "b": [1, 2, 3, 4, 5, 6, 7, 8, 9, "10"],
        }
    )
    try:
        histogram(data_with_non_numeric, "a", ["group"], bins)
    except ValueError as e:
        assert str(e) == "Column 'group' contains non-numeric values"  # noqa: PT017


def test_histogram_with_groupby_and_some_null_values():
    data_with_groupby_and_some_nulls = DataFrame(
        {
            "group": ["A", "A", "B", "B", "A", "A", "B", "B", "A", "A"],
            "a": [1, 2, 3, 4, 5, None, 7, 8, 9, 10],
            "b": [1, 2, 3, 4, 5, None, 7, 8, 9, 10],
        }
    )

    result = histogram(data_with_groupby_and_some_nulls, "a", ["group"], bins)
    assert result.shape == (2, bins + 1)
    assert result.columns.tolist() == [
        "group",
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    assert result.values.tolist() == [["A", 2, 0, 1, 0, 2], ["B", 0, 2, 0, 2, 0]]


def test_histogram_with_no_groupby_and_some_null_values():
    data_with_no_groupby_and_some_nulls = DataFrame(
        {
            "a": [1, 2, 3, 4, 5, None, 7, 8, 9, 10],
            "b": [1, 2, 3, 4, 5, None, 7, 8, 9, 10],
        }
    )

    result = histogram(data_with_no_groupby_and_some_nulls, "a", [], bins)
    assert result.shape == (1, bins)
    assert result.columns.tolist() == [
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    assert result.values.tolist() == [[2, 2, 1, 2, 2]]


def test_histogram_with_groupby_and_all_null_values():
    data_with_groupby_and_all_nulls = DataFrame(
        {
            "group": ["A", "A", "B", "B", "A", "A", "B", "B", "A", "A"],
            "a": [None, None, None, None, None, None, None, None, None, None],
            "b": [None, None, None, None, None, None, None, None, None, None],
        }
    )

    result = histogram(data_with_groupby_and_all_nulls, "a", ["group"], bins)
    assert result.empty


def test_histogram_with_no_groupby_and_all_null_values():
    data_with_no_groupby_and_all_nulls = DataFrame(
        {
            "a": [None, None, None, None, None, None, None, None, None, None],
            "b": [None, None, None, None, None, None, None, None, None, None],
        }
    )

    result = histogram(data_with_no_groupby_and_all_nulls, "a", [], bins)
    assert result.empty


def test_histogram_rejects_unbounded_bins():
    """
    ``bins`` comes from the unvalidated post-processing options dict; an
    unbounded value would make numpy allocate a bin-edge array of that size
    (bins=2e9 attempts ~16 GB). Non-integer values such as "auto" are also
    rejected, since data-driven bin estimation is likewise unbounded.
    """
    for bad_bins in (0, -1, 2_000_000_000, "auto", None):
        with pytest.raises(InvalidPostProcessingError):
            histogram(data, "a", [], bad_bins)


def test_histogram_rejects_bool_bins():
    """
    ``bool`` is a subclass of ``int`` in Python, so ``isinstance(bins, int)``
    alone accepts ``True``/``False``. Both must still be rejected since
    neither is a valid bin count.
    """
    for bad_bins in (True, False):
        with pytest.raises(InvalidPostProcessingError):
            histogram(data, "a", [], bad_bins)


def test_histogram_multi_column_no_groupby():
    # "a" and "b" share identical values, so with a shared set of bins they
    # should each produce the same per-bin counts, distinguished by "__column__"
    result = histogram(data, ["a", "b"], [], bins)
    assert result.shape == (2, bins + 1)
    assert result.columns.tolist() == [
        "__column__",
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    assert result.values.tolist() == [
        ["a", 2, 2, 2, 2, 2],
        ["b", 2, 2, 2, 2, 2],
    ]


def test_histogram_multi_column_with_groupby():
    result = histogram(data, ["a", "b"], ["group"], bins)
    assert result.shape == (4, bins + 2)
    assert result.columns.tolist() == [
        "group",
        "__column__",
        "1.0 - 2.8",
        "2.8 - 4.6",
        "4.6 - 6.4",
        "6.4 - 8.2",
        "8.2 - 10.0",
    ]
    assert result.values.tolist() == [
        ["A", "a", 2, 0, 2, 0, 2],
        ["B", "a", 0, 2, 0, 2, 0],
        ["A", "b", 2, 0, 2, 0, 2],
        ["B", "b", 0, 2, 0, 2, 0],
    ]


def test_histogram_multi_column_no_groupby_and_normalize():
    # each column is normalized independently, so every column's row sums to 1.0
    # regardless of how many columns are selected
    result = histogram(data, ["a", "b"], [], bins, normalize=True)
    assert result.shape == (2, bins + 1)
    assert result.values.tolist() == [
        ["a", 0.2, 0.2, 0.2, 0.2, 0.2],
        ["b", 0.2, 0.2, 0.2, 0.2, 0.2],
    ]


def test_histogram_multi_column_with_groupby_and_normalize():
    # each column is normalized against its own total across groups, matching the
    # single-column grouped behaviour (groups collectively sum to 1.0 per column)
    result = histogram(data, ["a", "b"], ["group"], bins, normalize=True)
    assert result.shape == (4, bins + 2)
    assert result.values.tolist() == [
        ["A", "a", 0.2, 0.0, 0.2, 0.0, 0.2],
        ["B", "a", 0.0, 0.2, 0.0, 0.2, 0.0],
        ["A", "b", 0.2, 0.0, 0.2, 0.0, 0.2],
        ["B", "b", 0.0, 0.2, 0.0, 0.2, 0.0],
    ]


def test_histogram_multi_column_normalize_is_independent_of_column_count():
    # adding a column must not change another column's normalized values
    two_columns = histogram(data, ["a", "b"], [], bins, normalize=True)
    three_columns = histogram(
        data.assign(c=data["a"]), ["a", "b", "c"], [], bins, normalize=True
    )
    a_two = two_columns[two_columns["__column__"] == "a"].iloc[0].drop("__column__")
    a_three = (
        three_columns[three_columns["__column__"] == "a"].iloc[0].drop("__column__")
    )
    assert a_two.tolist() == a_three.tolist()


def test_histogram_multi_column_shares_bin_edges():
    # "a" ranges 1-10, "b" ranges 10-100: with shared bins, the smaller
    # column's values should all fall into the first bin(s)
    data_with_different_ranges = DataFrame(
        {
            "a": [1, 2, 3, 4, 5],
            "b": [20, 40, 60, 80, 100],
        }
    )
    result = histogram(data_with_different_ranges, ["a", "b"], [], 5)
    assert result.shape == (2, 6)
    columns = result.columns.tolist()
    assert columns[0] == "__column__"
    a_row = result[result["__column__"] == "a"].iloc[0]
    b_row = result[result["__column__"] == "b"].iloc[0]
    # all of "a"'s values land in the first (lowest) shared bin, since "a"
    # is clustered at the low end of the combined a+b range
    assert a_row.drop("__column__").sum() == 5
    assert a_row.drop("__column__").tolist()[0] == 5
    # "b"'s values are spread across the shared bins, not clustered in one
    assert b_row.drop("__column__").sum() == 5
    assert b_row.drop("__column__").tolist() != [5, 0, 0, 0, 0]


def test_histogram_single_column_as_list_matches_scalar():
    # passing a single-element list should be equivalent to passing a string,
    # and should not add the "__column__" identifier field
    result_list = histogram(data, ["a"], ["group"], bins)
    result_scalar = histogram(data, "a", ["group"], bins)
    assert result_list.columns.tolist() == result_scalar.columns.tolist()
    assert result_list.values.tolist() == result_scalar.values.tolist()


def test_histogram_multi_column_cumulative_and_normalize():
    # normalize first, then accumulate, per column: every column ends at 1.0
    result = histogram(data, ["a", "b"], [], bins, cumulative=True, normalize=True)
    assert result["__column__"].tolist() == ["a", "b"]
    for _, row in result.drop(columns="__column__").iterrows():
        assert row.tolist() == pytest.approx([0.2, 0.4, 0.6, 0.8, 1.0])


def test_histogram_multi_column_with_one_all_null_column():
    # an all-null column still yields a (zero-count) row on the shared bins
    frame = data.assign(b=None)
    result = histogram(frame, ["a", "b"], [], bins)
    assert result.values.tolist() == [
        ["a", 2, 2, 2, 2, 2],
        ["b", 0, 0, 0, 0, 0],
    ]


def test_histogram_multi_column_rejects_non_numeric_values():
    frame = data.assign(b=["x"] * 10)
    with pytest.raises(ValueError, match="Column 'b' contains non-numeric values"):
        histogram(frame, ["a", "b"], [], bins)
