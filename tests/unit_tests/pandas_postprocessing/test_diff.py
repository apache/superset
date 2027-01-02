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
import pandas as pd
import pytest

from superset.common.query_object import QueryObject
from superset.exceptions import InvalidPostProcessingError
from superset.utils.pandas_postprocessing import diff
from tests.unit_tests.fixtures.dataframes import timeseries_df, timeseries_df2
from tests.unit_tests.pandas_postprocessing.utils import series_to_list


@pytest.mark.parametrize("dtype", ["uint8", "uint16", "uint32", "uint64"])
@pytest.mark.parametrize("periods", [1, -1])
@pytest.mark.parametrize("via_query", [False, True])
def test_diff_unsigned_decreases_do_not_wrap(
    dtype: str, periods: int, via_query: bool
) -> None:
    df = pd.DataFrame({"v": pd.Series([1, 0], dtype=dtype)})
    original = df.copy()
    result = (
        QueryObject(
            post_processing=[
                {
                    "operation": "diff",
                    "options": {"columns": {"v": "delta"}, "periods": periods},
                }
            ]
        ).exec_post_processing(df)
        if via_query
        else diff(df, columns={"v": "delta"}, periods=periods)
    )
    assert result["delta"].iloc[1 if periods == 1 else 0] == (-1 if periods == 1 else 1)
    assert result["delta"].dtype == "float64"
    pd.testing.assert_frame_equal(df, original)


@pytest.mark.parametrize("dtype", ["uint64", "UInt64"])
def test_diff_uint64_large_differences_are_numeric(dtype: str) -> None:
    df = pd.DataFrame({"v": pd.Series([2**64 - 1, 0], dtype=dtype)})
    result = diff(df, columns={"v": "delta"})
    assert result["delta"].dtype == "float64"
    assert result["delta"].iloc[1] == float(-(2**64 - 1))


@pytest.mark.parametrize(
    "dtype,values",
    [
        ("uint64", [2**64 - 1, 0, 1]),
        ("UInt64", [2**64 - 1, 0, None]),
    ],
)
def test_diff_unsigned_can_chain_contribution(
    dtype: str, values: list[int | None]
) -> None:
    df = pd.DataFrame({"v": pd.Series(values, dtype=dtype)})
    original = df.copy()
    result = QueryObject(
        post_processing=[
            {"operation": "diff", "options": {"columns": {"v": "delta"}}},
            {
                "operation": "contribution",
                "options": {"columns": ["delta"], "orientation": "column"},
            },
        ]
    ).exec_post_processing(df)

    assert pd.api.types.is_numeric_dtype(result["delta"])
    assert result["delta"].iloc[1] == 1.0
    pd.testing.assert_frame_equal(df, original)


def test_diff_nullable_unsigned_can_chain_resample() -> None:
    df = pd.DataFrame(
        {"v": pd.array([5, 4, 1, None], dtype="UInt64")},
        index=pd.to_datetime(["2024-01-01", "2024-01-03", "2024-01-05", "2024-01-07"]),
    )
    result = QueryObject(
        post_processing=[
            {"operation": "diff", "options": {"columns": {"v": "v"}}},
            {"operation": "resample", "options": {"rule": "1D", "method": "linear"}},
        ]
    ).exec_post_processing(df)

    assert pd.api.types.is_numeric_dtype(result["v"])
    assert result.loc["2024-01-04", "v"] == -2.0


def test_diff_duplicate_unsigned_column_labels() -> None:
    df = pd.DataFrame([[2**64 - 1, 1], [0, 0]], columns=["v", "v"], dtype="uint64")
    result = diff(df, columns={"v": "delta"})
    delta = result["delta"]
    assert isinstance(delta, pd.DataFrame)
    assert all(dtype == "float64" for dtype in delta.dtypes)
    assert delta.iloc[1, 0] == float(-(2**64 - 1))
    assert delta.iloc[1, 1] == -1.0


def test_diff_unsigned_columns_do_not_wrap() -> None:
    df = pd.DataFrame(
        {"a": pd.Series([1], dtype="uint8"), "b": pd.Series([0], dtype="uint8")}
    )
    result = diff(df, columns={"a": "da", "b": "db"}, axis=1)
    assert result["db"].iloc[0] == -1


def test_diff():
    # overwrite column
    post_df = diff(df=timeseries_df, columns={"y": "y"})
    assert post_df.columns.tolist() == ["label", "y"]
    assert series_to_list(post_df["y"]) == [None, 1.0, 1.0, 1.0]

    # add column
    post_df = diff(df=timeseries_df, columns={"y": "y1"})
    assert post_df.columns.tolist() == ["label", "y", "y1"]
    assert series_to_list(post_df["y"]) == [1.0, 2.0, 3.0, 4.0]
    assert series_to_list(post_df["y1"]) == [None, 1.0, 1.0, 1.0]

    # look ahead
    post_df = diff(df=timeseries_df, columns={"y": "y1"}, periods=-1)
    assert series_to_list(post_df["y1"]) == [-1.0, -1.0, -1.0, None]

    # invalid column reference
    with pytest.raises(InvalidPostProcessingError):
        diff(
            df=timeseries_df,
            columns={"abc": "abc"},
        )

    # diff by columns
    post_df = diff(df=timeseries_df2, columns={"y": "y", "z": "z"}, axis=1)
    assert post_df.columns.tolist() == ["label", "y", "z"]
    assert series_to_list(post_df["z"]) == [0.0, 2.0, 8.0, 6.0]


def test_diff_unsigned_preserves_multi_index_names() -> None:
    """Named two-level index and column levels survive an unsigned diff."""
    df = pd.DataFrame(
        {("v", "UK"): pd.array([3, 1], dtype="uint64")},
        index=pd.MultiIndex.from_tuples(
            [("UK", 1), ("UK", 2)], names=["region", "day"]
        ),
    )
    df.columns.names = ["metric", "country"]

    result = diff(df, columns={"v": "delta"})

    assert result.index.names == ["region", "day"]
    assert result.columns.names == ["metric", "country"]
    assert result[("delta", "UK")].iloc[1] == -2.0
