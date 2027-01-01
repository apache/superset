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

from superset.exceptions import InvalidPostProcessingError
from superset.utils import pandas_postprocessing as pp
from superset.utils.pandas_postprocessing.utils import FLAT_COLUMN_SEPARATOR
from tests.unit_tests.fixtures.dataframes import (
    multiple_metrics_df,
    single_metric_df,
    timeseries_df,
)
from tests.unit_tests.pandas_postprocessing.utils import series_to_list


def test_rolling_should_not_side_effect():
    _timeseries_df = timeseries_df.copy()
    pp.rolling(
        df=timeseries_df,
        columns={"y": "y"},
        rolling_type="sum",
        window=2,
        min_periods=0,
    )
    assert _timeseries_df.equals(timeseries_df)


def test_rolling():
    # sum rolling type
    post_df = pp.rolling(
        df=timeseries_df,
        columns={"y": "y"},
        rolling_type="sum",
        window=2,
        min_periods=0,
    )

    assert post_df.columns.tolist() == ["label", "y"]
    assert series_to_list(post_df["y"]) == [1.0, 3.0, 5.0, 7.0]

    # mean rolling type with alias
    post_df = pp.rolling(
        df=timeseries_df,
        rolling_type="mean",
        columns={"y": "y_mean"},
        window=10,
        min_periods=0,
    )
    assert post_df.columns.tolist() == ["label", "y", "y_mean"]
    assert series_to_list(post_df["y_mean"]) == [1.0, 1.5, 2.0, 2.5]

    # count rolling type
    post_df = pp.rolling(
        df=timeseries_df,
        rolling_type="count",
        columns={"y": "y"},
        window=10,
        min_periods=0,
    )
    assert post_df.columns.tolist() == ["label", "y"]
    assert series_to_list(post_df["y"]) == [1.0, 2.0, 3.0, 4.0]

    # quantile rolling type
    post_df = pp.rolling(
        df=timeseries_df,
        columns={"y": "q1"},
        rolling_type="quantile",
        rolling_type_options={"quantile": 0.25},
        window=10,
        min_periods=0,
    )
    assert post_df.columns.tolist() == ["label", "y", "q1"]
    assert series_to_list(post_df["q1"]) == [1.0, 1.25, 1.5, 1.75]

    # incorrect rolling type
    with pytest.raises(InvalidPostProcessingError):
        pp.rolling(
            df=timeseries_df,
            columns={"y": "y"},
            rolling_type="abc",
            window=2,
        )

    # incorrect rolling type options
    with pytest.raises(InvalidPostProcessingError):
        pp.rolling(
            df=timeseries_df,
            columns={"y": "y"},
            rolling_type="quantile",
            rolling_type_options={"abc": 123},
            window=2,
        )


def test_rolling_rejects_window_over_max():
    """
    ``window`` comes from the unvalidated post-processing options dict; the
    documented schema range (1-10000) is enforced at the point ``window`` is
    consumed, since a huge integer window combined with ``win_type`` makes
    scipy allocate a weights array proportional to it.
    """
    with pytest.raises(InvalidPostProcessingError, match="must not exceed"):
        pp.rolling(
            df=timeseries_df,
            columns={"y": "y"},
            rolling_type="sum",
            window=10001,
            min_periods=0,
        )


@pytest.mark.parametrize("rolling_type", ["corr", "cov"])
@pytest.mark.parametrize(
    "columns",
    [{"a": "a2", "b": "b2"}, {"a": "a", "b": "b"}],
)
def test_rolling_rejects_pairwise_types(rolling_type, columns):
    """
    ``corr``/``cov`` are pairwise: pandas returns a frame indexed by
    (row, column) pairs rather than one value per row and column. Appending
    that frame column-wise unioned the indexes, so a 3-row result came back
    with 9 rows (the originals plus one per pair, mostly null), and the
    in-place mapping silently replaced every value with null. The
    source-to-target mapping cannot express a pairwise result, so these
    types are rejected like any other unsupported rolling type.
    """
    df = pd.DataFrame({"a": [1.0, 2.0, 3.0], "b": [2.0, 4.0, 5.0]})
    with pytest.raises(
        InvalidPostProcessingError, match=f"Invalid rolling_type: {rolling_type}"
    ):
        pp.rolling(df=df, columns=columns, rolling_type=rolling_type, window=2)


def test_rolling_min_periods_trims_correctly():
    pivot_df = pp.pivot(
        df=single_metric_df,
        index=["dttm"],
        columns=["country"],
        aggregates={"sum_metric": {"operator": "sum"}},
    )
    rolling_df = pp.rolling(
        df=pivot_df,
        rolling_type="sum",
        window=2,
        min_periods=2,
        columns={"sum_metric": "sum_metric"},
    )
    assert len(rolling_df) == 1


def test_rolling_center_min_periods_trims_both_ends():
    """
    With ``center=True`` the incomplete-window rows sit at both ends of the
    series, so trimming must not drop valid leading rows or keep incomplete
    trailing ones.
    """
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="mean",
        columns={"x": "x_roll"},
        window=3,
        center=True,
        min_periods=3,
    )
    # pandas yields valid centered means for rows 1..4 only
    assert rolling_df.index.tolist() == [1, 2, 3, 4]
    assert series_to_list(rolling_df["x_roll"]) == [2.0, 3.0, 4.0, 5.0]


def test_rolling_center_min_periods_keeps_valid_leading_row():
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="mean",
        columns={"x": "x_roll"},
        window=3,
        center=True,
        min_periods=2,
    )
    # the first row's centered window holds two observations, so it is
    # complete and must be kept
    assert rolling_df.index.tolist() == [0, 1, 2, 3, 4, 5]
    assert series_to_list(rolling_df["x_roll"]) == [1.5, 2.0, 3.0, 4.0, 5.0, 5.5]


def test_rolling_center_min_periods_single_complete_row():
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="mean",
        columns={"x": "x_roll"},
        window=3,
        center=True,
        min_periods=3,
    )
    assert rolling_df.index.tolist() == [1]
    assert series_to_list(rolling_df["x_roll"]) == [2.0]


def test_rolling_min_periods_trims_rows_short_of_observations():
    """
    ``min_periods`` counts observations, so a leading gap in the data makes
    more leading rows incomplete than ``min_periods - 1``.
    """
    df = pd.DataFrame({"x": [float("nan"), 1.0, 2.0, 3.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="mean",
        columns={"x": "x_roll"},
        window=2,
        min_periods=2,
    )
    assert rolling_df.index.tolist() == [2, 3]
    assert series_to_list(rolling_df["x_roll"]) == [1.5, 2.5]


def test_rolling_min_periods_no_complete_row_returns_empty():
    """
    When no window reaches ``min_periods`` observations (here the series
    starts with a gap, so every window is short), trimming returns an
    empty frame instead of keeping an incomplete trailing row.
    """
    df = pd.DataFrame({"x": [float("nan"), 1.0, 2.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="mean",
        columns={"x": "x_roll"},
        window=3,
        min_periods=3,
    )
    assert rolling_df.empty
    assert rolling_df.index.tolist() == []
    assert list(rolling_df.columns) == ["x", "x_roll"]


def test_rolling_center_min_periods_no_complete_row_returns_empty():
    """
    Centered windows can also leave every row incomplete: with a gap in
    the middle, no centered window holds ``min_periods`` observations.
    """
    df = pd.DataFrame({"x": [1.0, float("nan"), 3.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="mean",
        columns={"x": "x_roll"},
        window=3,
        center=True,
        min_periods=3,
    )
    assert rolling_df.empty
    assert rolling_df.index.tolist() == []
    assert list(rolling_df.columns) == ["x", "x_roll"]


def test_rolling_count_min_periods_counts_rows_including_nulls():
    """
    ``rolling_type="count"`` applies ``min_periods`` to every row in the
    window, nulls included, so trimming must count rows rather than
    non-null observations for it.
    """
    df = pd.DataFrame({"x": [1.0, 2.0, float("nan"), 4.0, 5.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="count",
        columns={"x": "x_roll"},
        window=3,
        min_periods=3,
    )
    assert rolling_df.index.tolist() == [2, 3, 4]
    assert series_to_list(rolling_df["x_roll"]) == [2.0, 2.0, 2.0]


def test_rolling_win_type_min_periods_trims_incomplete_windows():
    """
    Weighted windows (``win_type``) have no ``count()``, so trimming must
    count observations on a plain window with the same bounds instead of
    failing.
    """
    pytest.importorskip("scipy")
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0, 5.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="mean",
        columns={"x": "x_roll"},
        window=3,
        win_type="triang",
        min_periods=3,
    )
    assert rolling_df.index.tolist() == [2, 3, 4]
    assert series_to_list(rolling_df["x_roll"]) == [2.0, 3.0, 4.0]

    centered_df = pp.rolling(
        df=df,
        rolling_type="mean",
        columns={"x": "x_roll"},
        window=3,
        win_type="triang",
        center=True,
        min_periods=3,
    )
    assert centered_df.index.tolist() == [1, 2, 3]
    assert series_to_list(centered_df["x_roll"]) == [2.0, 3.0, 4.0]


def test_rolling_after_pivot_with_single_metric():
    pivot_df = pp.pivot(
        df=single_metric_df,
        index=["dttm"],
        columns=["country"],
        aggregates={"sum_metric": {"operator": "sum"}},
    )
    """
                   sum_metric
    country            UK US
    dttm
    2019-01-01          5  6
    2019-01-02          7  8
    """
    rolling_df = pp.rolling(
        df=pivot_df,
        columns={"sum_metric": "sum_metric"},
        rolling_type="sum",
        window=2,
        min_periods=0,
    )
    """
               sum_metric
    country            UK    US
    dttm
    2019-01-01          5     6
    2019-01-02         12    14
    """
    flat_df = pp.flatten(rolling_df)
    """
            dttm  sum_metric, UK  sum_metric, US
    0 2019-01-01               5               6
    1 2019-01-02              12              14
    """
    assert flat_df.equals(
        pd.DataFrame(
            data={
                "dttm": pd.to_datetime(["2019-01-01", "2019-01-02"]),
                FLAT_COLUMN_SEPARATOR.join(["sum_metric", "UK"]): [5, 12],
                FLAT_COLUMN_SEPARATOR.join(["sum_metric", "US"]): [6, 14],
            }
        )
    )


def test_rolling_after_pivot_with_multiple_metrics():
    pivot_df = pp.pivot(
        df=multiple_metrics_df,
        index=["dttm"],
        columns=["country"],
        aggregates={
            "sum_metric": {"operator": "sum"},
            "count_metric": {"operator": "sum"},
        },
    )
    """
               count_metric    sum_metric
    country              UK US         UK US
    dttm
    2019-01-01            1  2          5  6
    2019-01-02            3  4          7  8
    """
    rolling_df = pp.rolling(
        df=pivot_df,
        columns={
            "count_metric": "count_metric",
            "sum_metric": "sum_metric",
        },
        rolling_type="sum",
        window=2,
        min_periods=0,
    )
    """
               count_metric      sum_metric
    country              UK   US         UK    US
    dttm
    2019-01-01            1    2          5     6
    2019-01-02            4    6         12    14
    """
    flat_df = pp.flatten(rolling_df)
    """
            dttm  count_metric, UK  count_metric, US  sum_metric, UK  sum_metric, US
    0 2019-01-01                 1                 2               5               6
    1 2019-01-02                 4                 6              12              14
    """
    assert flat_df.equals(
        pd.DataFrame(
            data={
                "dttm": pd.to_datetime(["2019-01-01", "2019-01-02"]),
                FLAT_COLUMN_SEPARATOR.join(["count_metric", "UK"]): [1, 4],
                FLAT_COLUMN_SEPARATOR.join(["count_metric", "US"]): [2, 6],
                FLAT_COLUMN_SEPARATOR.join(["sum_metric", "UK"]): [5, 12],
                FLAT_COLUMN_SEPARATOR.join(["sum_metric", "US"]): [6, 14],
            }
        )
    )


def test_rolling_sum_window_without_observations_is_null():
    """
    A sum over a window holding no observations is null, not 0: the series
    measured nothing there (SQL SUM over only NULLs is NULL, and the
    aggregate operator already blanks such groups). ``min_periods=0`` is
    what the frontend sends when Min Periods is left blank, so a series
    that starts later than the others must not show invented zeros before
    its first value. A real 0 observation still sums to 0.
    """
    df = pd.DataFrame(
        {
            "a": [1.0, 2.0, 3.0, 4.0],
            "b": [float("nan"), float("nan"), 10.0, 20.0],
            "c": [0.0, float("nan"), float("nan"), 5.0],
        }
    )
    rolling_df = pp.rolling(
        df=df,
        rolling_type="sum",
        columns={"a": "a", "b": "b", "c": "c"},
        window=2,
        min_periods=0,
    )
    assert series_to_list(rolling_df["a"]) == [1.0, 3.0, 5.0, 7.0]
    assert series_to_list(rolling_df["b"]) == [None, None, 10.0, 30.0]
    # c's first window holds a real 0; the window over rows 1-2 holds
    # nothing and is null, not another 0.
    assert series_to_list(rolling_df["c"]) == [0.0, 0.0, None, 5.0]


def test_rolling_sum_single_row_window_keeps_gaps_null():
    df = pd.DataFrame({"x": [5.0, float("nan"), 7.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="sum",
        columns={"x": "x_roll"},
        window=1,
        min_periods=0,
    )
    assert series_to_list(rolling_df["x_roll"]) == [5.0, None, 7.0]
    # The source column is untouched when rolling into a new column.
    assert series_to_list(rolling_df["x"]) == [5.0, None, 7.0]


def test_rolling_sum_centered_window_without_observations_is_null():
    df = pd.DataFrame({"x": [float("nan"), float("nan"), 10.0, 20.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="sum",
        columns={"x": "x"},
        window=3,
        center=True,
        min_periods=0,
    )
    # The first centred window covers rows 0-1 only: no observations.
    assert series_to_list(rolling_df["x"]) == [None, 10.0, 30.0, 30.0]


def test_rolling_count_window_without_observations_stays_zero():
    """
    Only sum collapses to its identity element. Count genuinely measures
    zero observations in an empty window, so it stays 0.
    """
    df = pd.DataFrame({"x": [float("nan"), float("nan"), 10.0]})
    rolling_df = pp.rolling(
        df=df,
        rolling_type="count",
        columns={"x": "x"},
        window=2,
        min_periods=0,
    )
    assert series_to_list(rolling_df["x"]) == [0.0, 0.0, 1.0]
