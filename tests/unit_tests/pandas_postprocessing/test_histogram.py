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


def test_histogram_ignores_infinite_values_with_groupby():
    """
    A single infinite value used to fail the whole histogram with numpy's
    "autodetected range ... is not finite". Infinities are skipped like
    nulls, and a group holding only infinite values keeps zero counts.
    """
    frame = DataFrame(
        {
            "group": ["A", "A", "A", "B", "C"],
            "a": [1.0, 2.0, 3.0, float("inf"), float("-inf")],
        }
    )

    result = histogram(frame, "a", ["group"], 2)

    assert result.columns.tolist() == ["group", "1.0 - 2.0", "2.0 - 3.0"]
    assert result.values.tolist() == [["A", 1, 2], ["B", 0, 0], ["C", 0, 0]]


def test_histogram_ignores_infinite_values_without_groupby():
    frame = DataFrame({"a": [float("-inf"), 1.0, 2.0, 3.0, float("inf")]})

    result = histogram(frame, "a", [], 2)

    assert result.columns.tolist() == ["1.0 - 2.0", "2.0 - 3.0"]
    assert result.values.tolist() == [[1, 2]]


def test_histogram_with_only_infinite_values():
    frame = DataFrame({"a": [float("inf"), float("-inf")]})

    assert histogram(frame, "a", [], bins).empty
    assert histogram(frame.assign(group=["A", "B"]), "a", ["group"], bins).empty


def test_histogram_normalize_and_cumulative_ignore_infinities():
    frame = DataFrame({"a": [1.0, 2.0, 3.0, float("inf")]})

    result = histogram(frame, "a", [], 2, cumulative=True, normalize=True)

    # Only the three finite values count towards the total.
    assert result.values.tolist() == [[1 / 3, 1.0]]
