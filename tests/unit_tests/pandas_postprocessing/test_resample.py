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
import importlib
import time
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from pandas import to_datetime

from superset.common.query_object import QueryObject
from superset.exceptions import InvalidPostProcessingError
from superset.utils import pandas_postprocessing as pp
from superset.utils.pandas_postprocessing.resample import (
    MAX_RESAMPLE_ROWS,
    normalize_resample_rule,
)
from tests.unit_tests.fixtures.dataframes import (
    categories_df,
    timeseries_df,
    timeseries_with_gap_df,
)


@pytest.mark.parametrize(
    "rule,start,end",
    [
        ("1ME", "2024-01-31", "2024-03-31"),
        ("1QE", "2023-03-31", "2023-09-30"),
        ("1YE", "2022-12-31", "2024-12-31"),
    ],
)
def test_resample_linear_null_timestamp_keeps_even_spacing(
    rule: str, start: str, end: str
) -> None:
    df = pd.DataFrame({"v": [0.0, 60.0, 9.0]}, index=pd.to_datetime([start, end, None]))
    result = pp.resample(df, rule=rule, method="linear")
    assert result["v"].dropna().tolist() == [0.0, 30.0, 60.0]


@pytest.mark.parametrize("off_grid", [False, True])
@pytest.mark.parametrize("via_query", [False, True])
def test_resample_linear_null_timestamp_is_not_an_anchor(
    off_grid: bool, via_query: bool
) -> None:
    dates = ["2024-03-01", "2024-03-15", None] if off_grid else ["2024-03-01", None]
    values = [60.0, 70.0, 90.0] if off_grid else [60.0, 90.0]
    df = pd.DataFrame({"v": values}, index=pd.to_datetime(dates))
    original = df.copy()
    result = (
        QueryObject(
            from_dttm=datetime(2024, 1, 1),
            to_dttm=datetime(2024, 4, 1),
            post_processing=[
                {
                    "operation": "resample",
                    "options": {
                        "rule": "1MS",
                        "method": "linear",
                        "fill_time_range": True,
                    },
                }
            ],
        ).exec_post_processing(df)
        if via_query
        else pp.resample(
            df,
            rule="1MS",
            method="linear",
            time_range_start="2024-01-01",
            time_range_end="2024-04-01",
        )
    )
    assert result.loc[["2024-01-01", "2024-02-01"], "v"].isna().all()
    assert result.loc["2024-03-01", "v"] == 60.0
    assert result.loc[result.index.isna(), "v"].tolist() == [90.0]
    pd.testing.assert_frame_equal(df, original)


def test_resample_linear_off_grid_duration_does_not_raise() -> None:
    df = pd.DataFrame(
        {"v": pd.to_timedelta([10, 30], unit="s"), "n": [1.0, 3.0]},
        index=pd.to_datetime(["2024-01-01 12:00", "2024-01-03 12:00"]),
    )
    result = pp.resample(df, rule="1D", method="linear")
    assert result["v"].isna().all()
    assert result.loc["2024-01-02", "n"] == 1.5


@pytest.mark.parametrize("with_bounds", [False, True])
@pytest.mark.parametrize("via_query", [False, True])
def test_resample_linear_preserves_off_grid_observations(
    with_bounds: bool, via_query: bool
) -> None:
    df = pd.DataFrame(
        {"v": [1.0, 3.0], "label": ["a", "b"]},
        index=pd.to_datetime(["2024-01-01 12:00", "2024-01-03 12:00"]),
    )
    original = df.copy()
    bounds = (
        {"time_range_start": "2024-01-01", "time_range_end": "2024-01-05"}
        if with_bounds
        else {}
    )
    result = (
        QueryObject(
            post_processing=[
                {
                    "operation": "resample",
                    "options": {"rule": "1D", "method": "linear", **bounds},
                }
            ]
        ).exec_post_processing(df)
        if via_query
        else pp.resample(
            df,
            rule="1D",
            method="linear",
            time_range_start=bounds.get("time_range_start"),
            time_range_end=bounds.get("time_range_end"),
        )
    )
    assert pd.isna(result.loc["2024-01-01", "v"])
    assert result.loc["2024-01-02", "v"] == 1.5
    assert result.loc["2024-01-03", "v"] == 2.5
    if with_bounds:
        assert pd.isna(result.loc["2024-01-04", "v"])
    assert result["label"].isna().all()
    pd.testing.assert_frame_equal(df, original)


@pytest.mark.parametrize(
    "rule,start,end",
    [
        ("1MS", "2024-01-01", "2024-03-01"),
        ("1QS", "2023-01-01", "2023-07-01"),
        ("1YS", "2023-01-01", "2025-01-01"),
    ],
)
def test_resample_linear_spaces_on_grid_periods_evenly(
    rule: str, start: str, end: str
) -> None:
    df = pd.DataFrame({"v": [0.0, 60.0]}, index=pd.to_datetime([start, end]))
    result = pp.resample(df, rule=rule, method="linear")
    assert result["v"].tolist() == [0.0, 30.0, 60.0]


@pytest.mark.parametrize(
    "other_dates,expected_other",
    [
        (["2024-01-15", "2024-02-15"], 17.0),
        (["2024-02-01"], 31.0),
    ],
)
def test_resample_linear_interpolates_each_series_on_its_own(
    other_dates: list[str], expected_other: float
) -> None:
    series_a = pd.Series([0.0, 60.0], index=to_datetime(["2024-01-01", "2024-03-01"]))
    series_b = pd.Series([0.0, 31.0][-len(other_dates) :], to_datetime(other_dates))
    df = pd.DataFrame({"a": series_a, "b": series_b}).sort_index()

    result = pp.resample(df, rule="1MS", method="linear")

    assert result.loc["2024-02-01", "a"] == 30.0
    assert result.loc["2024-02-01", "b"] == expected_other


@pytest.mark.parametrize(
    "dates,expected",
    [
        (["2024-01-01", "2024-03-01"], [0.0, 30.0, 60.0]),
        (["2024-01-01", "2024-02-15", "2024-03-01"], [0.0, 31.0, 60.0]),
    ],
)
def test_resample_linear_keeps_null_timestamp_row(
    dates: list[str], expected: list[float]
) -> None:
    values = [0.0, 45.0, 60.0] if len(dates) == 3 else [0.0, 60.0]
    df = pd.DataFrame({"v": [*values, 9.0]}, index=pd.to_datetime([*dates, None]))

    result = pp.resample(df, rule="1MS", method="linear")

    assert result.loc[result.index.notna(), "v"].tolist() == expected
    assert result.loc[result.index.isna(), "v"].tolist() == [9.0]


def test_resample_should_not_side_effect():
    _timeseries_df = timeseries_df.copy()
    pp.resample(df=_timeseries_df, rule="1D", method="ffill")
    assert _timeseries_df.equals(timeseries_df)


def test_resample():
    post_df = pp.resample(df=timeseries_df, rule="1D", method="ffill")
    """
               label    y
    2019-01-01     x  1.0
    2019-01-02     y  2.0
    2019-01-03     y  2.0
    2019-01-04     y  2.0
    2019-01-05     z  3.0
    2019-01-06     z  3.0
    2019-01-07     q  4.0
    """
    assert post_df.equals(
        pd.DataFrame(
            index=pd.to_datetime(
                [
                    "2019-01-01",
                    "2019-01-02",
                    "2019-01-03",
                    "2019-01-04",
                    "2019-01-05",
                    "2019-01-06",
                    "2019-01-07",
                ]
            ),
            data={
                "label": ["x", "y", "y", "y", "z", "z", "q"],
                "y": [1.0, 2.0, 2.0, 2.0, 3.0, 3.0, 4.0],
            },
        )
    )


def test_resample_ffill_with_gaps():
    post_df = pp.resample(df=timeseries_with_gap_df, rule="1D", method="ffill")
    assert post_df.equals(
        pd.DataFrame(
            index=pd.to_datetime(
                [
                    "2019-01-01",
                    "2019-01-02",
                    "2019-01-03",
                    "2019-01-04",
                    "2019-01-05",
                    "2019-01-06",
                    "2019-01-07",
                ]
            ),
            data={
                "label": ["x", "y", "y", "y", "z", "z", "q"],
                "y": [1.0, 2.0, 2.0, 2.0, 2.0, 2.0, 4.0],
            },
        )
    )


def test_resample_zero_fill():
    post_df = pp.resample(df=timeseries_df, rule="1D", method="asfreq", fill_value=0)
    assert post_df.equals(
        pd.DataFrame(
            index=pd.to_datetime(
                [
                    "2019-01-01",
                    "2019-01-02",
                    "2019-01-03",
                    "2019-01-04",
                    "2019-01-05",
                    "2019-01-06",
                    "2019-01-07",
                ]
            ),
            data={
                "label": ["x", "y", None, None, "z", None, "q"],
                "y": [1.0, 2.0, 0, 0, 3.0, 0, 4.0],
            },
        )
    )


def test_resample_zero_fill_with_gaps():
    post_df = pp.resample(
        df=timeseries_with_gap_df, rule="1D", method="asfreq", fill_value=0
    )
    assert post_df.equals(
        pd.DataFrame(
            index=pd.to_datetime(
                [
                    "2019-01-01",
                    "2019-01-02",
                    "2019-01-03",
                    "2019-01-04",
                    "2019-01-05",
                    "2019-01-06",
                    "2019-01-07",
                ]
            ),
            data={
                "label": ["x", "y", None, None, "z", None, "q"],
                "y": [1.0, 2.0, 0, 0, 0, 0, 4.0],
            },
        )
    )


def test_resample_after_pivot():
    df = pd.DataFrame(
        data={
            "__timestamp": pd.to_datetime(
                [
                    "2022-01-13",
                    "2022-01-13",
                    "2022-01-13",
                    "2022-01-11",
                    "2022-01-11",
                    "2022-01-11",
                ]
            ),
            "city": ["Chicago", "LA", "NY", "Chicago", "LA", "NY"],
            "val": [6.0, 5.0, 4.0, 3.0, 2.0, 1.0],
        }
    )
    pivot_df = pp.pivot(
        df=df,
        index=["__timestamp"],
        columns=["city"],
        aggregates={
            "val": {"operator": "sum"},
        },
    )
    """
                    val
    city        Chicago   LA   NY
    __timestamp
    2022-01-11      3.0  2.0  1.0
    2022-01-13      6.0  5.0  4.0
    """
    resample_df = pp.resample(
        df=pivot_df,
        rule="1D",
        method="asfreq",
        fill_value=0,
    )
    """
                    val
    city        Chicago   LA   NY
    __timestamp
    2022-01-11      3.0  2.0  1.0
    2022-01-12      0.0  0.0  0.0
    2022-01-13      6.0  5.0  4.0
    """
    flat_df = pp.flatten(resample_df)
    """
      __timestamp  val, Chicago  val, LA  val, NY
    0  2022-01-11           3.0      2.0      1.0
    1  2022-01-12           0.0      0.0      0.0
    2  2022-01-13           6.0      5.0      4.0
    """
    assert flat_df.equals(
        pd.DataFrame(
            data={
                "__timestamp": pd.to_datetime(
                    ["2022-01-11", "2022-01-12", "2022-01-13"]
                ),
                "val, Chicago": [3.0, 0, 6.0],
                "val, LA": [2.0, 0, 5.0],
                "val, NY": [1.0, 0, 4.0],
            }
        )
    )


def test_resample_rejects_projection_over_row_limit():
    """
    ``rule`` comes from the unvalidated post-processing options dict. Without
    a projected-row-count cap, upsampling a multi-day span to a fine-grained
    fixed frequency (e.g. nanoseconds) would attempt to allocate an
    astronomically large DataFrame from a single request.
    """
    with pytest.raises(InvalidPostProcessingError, match="exceeding the limit"):
        pp.resample(df=timeseries_df, rule="1ns", method="ffill")


def test_resample_rejects_projection_at_alignment_boundary():
    """
    pandas snaps the first resample bin to the nearest frequency multiple at
    or before the observed span, which can add one bin beyond a naive
    span/step projection. A span/step whose naive estimate lands exactly at
    ``MAX_RESAMPLE_ROWS`` must still be rejected once that alignment margin
    is taken into account, rather than silently allowed through.
    """
    span_seconds = MAX_RESAMPLE_ROWS - 1  # naive span/step + 1 == MAX_RESAMPLE_ROWS
    df = pd.DataFrame(
        index=to_datetime("2019-01-01") + pd.to_timedelta([0, span_seconds], unit="s"),
        data={"y": [1.0, 2.0]},
    )
    with pytest.raises(InvalidPostProcessingError, match="exceeding the limit"):
        pp.resample(df=df, rule="1s", method="ffill")


def test_resample_allows_legitimate_upsampling_within_limit():
    """A week upsampled to 1-second granularity (604,800 rows) stays allowed."""
    df = pd.DataFrame(
        index=to_datetime(["2019-01-01", "2019-01-08"]),
        data={"y": [1.0, 2.0]},
    )
    post_df = pp.resample(df=df, rule="1s", method="ffill")
    assert len(post_df) == 604801


def test_estimate_projected_rows_calendar_month_start_is_cheap():
    """
    Calendar freqs must be counted via Period arithmetic (or a day-span bound),
    never by materializing ``pd.date_range`` for the whole span.
    """
    import importlib

    resample_mod = importlib.import_module(
        "superset.utils.pandas_postprocessing.resample"
    )
    estimated = resample_mod._estimate_projected_rows(
        pd.Timestamp("2010-01-01"),
        pd.Timestamp("2020-01-01"),
        "MS",
    )
    assert estimated == 121


def test_estimate_projected_rows_handles_multiplied_calendar_freqs():
    """``2MS`` / ``2W`` must use offset.n, not fall through to a day-span bound."""
    import importlib

    resample_mod = importlib.import_module(
        "superset.utils.pandas_postprocessing.resample"
    )
    start = pd.Timestamp("2010-01-01")
    end = pd.Timestamp("2020-01-01")
    assert resample_mod._estimate_projected_rows(start, end, "2MS") == 61
    assert resample_mod._estimate_projected_rows(start, end, "2W-SUN") == 262


def test_estimate_projected_rows_calendar_freqs_do_not_call_date_range(monkeypatch):
    import importlib

    resample_mod = importlib.import_module(
        "superset.utils.pandas_postprocessing.resample"
    )

    def _boom(*_args, **_kwargs):
        raise AssertionError("date_range must not be used to estimate calendar bins")

    monkeypatch.setattr(resample_mod.pd, "date_range", _boom)
    for rule in ("MS", "QE", "YE", "W-SUN"):
        assert (
            resample_mod._estimate_projected_rows(
                pd.Timestamp("2010-01-01"),
                pd.Timestamp("2020-01-01"),
                rule,
            )
            > 0
        )


def test_resample_rejects_calendar_frequency_over_row_limit(monkeypatch):
    """
    Calendar frequencies (month/quarter/year) have no fixed Timedelta. Master's
    Timedelta-only check skipped them; Period arithmetic still enforces the cap.
    """
    # Patch via the function globals: the package ``__init__`` rebinds
    # ``pandas_postprocessing.resample`` to the function, so module attribute
    # paths are unreliable under pytest monkeypatch.
    monkeypatch.setitem(pp.resample.__globals__, "MAX_RESAMPLE_ROWS", 10)
    df = pd.DataFrame(
        index=to_datetime(["2010-01-01", "2020-01-01"]),
        data={"y": [1.0, 2.0]},
    )
    with pytest.raises(InvalidPostProcessingError, match="exceeding the limit"):
        pp.resample(df=df, rule="MS", method="ffill")


def test_resample_pads_to_time_range():
    post_df = pp.resample(
        df=timeseries_df,
        rule="1D",
        method="asfreq",
        fill_value=0,
        time_range_start=datetime(2018, 12, 30),
        time_range_end=datetime(2019, 1, 10),
    )
    assert post_df.index.equals(
        pd.date_range("2018-12-30", "2019-01-09", freq="1D"),
    )
    assert post_df["y"].tolist() == [0, 0, 1.0, 2.0, 0, 0, 3.0, 0, 4.0, 0, 0]


def test_resample_pads_a_single_data_point_to_the_whole_period():
    """
    A single data point should still produce a bucket for every period of the
    queried time range, rather than collapsing into one wide bucket.
    """
    post_df = pp.resample(
        df=pd.DataFrame(index=to_datetime(["2026-07-01 09:00:00"]), data={"y": [5.0]}),
        rule="1h",
        method="asfreq",
        fill_value=0,
        time_range_start="2026-07-01 00:00:00",
        time_range_end="2026-07-02 00:00:00",
    )
    assert len(post_df) == 24
    assert post_df.index[0] == pd.Timestamp("2026-07-01 00:00:00")
    assert post_df.index[-1] == pd.Timestamp("2026-07-01 23:00:00")
    assert post_df["y"].sum() == 5.0


def test_resample_time_range_end_is_exclusive():
    """
    The upper bound of a Superset time range is exclusive, so a boundary that
    falls exactly on a bucket edge should not add a trailing bucket.
    """
    post_df = pp.resample(
        df=timeseries_df,
        rule="1D",
        method="asfreq",
        fill_value=0,
        time_range_start=datetime(2019, 1, 1),
        time_range_end=datetime(2019, 1, 8),
    )
    assert post_df.index[-1] == pd.Timestamp("2019-01-07")


def test_resample_does_not_shrink_to_time_range():
    """
    Boundaries only pad the result; data outside of them is left untouched.
    """
    post_df = pp.resample(
        df=timeseries_df,
        rule="1D",
        method="asfreq",
        fill_value=0,
        time_range_start=datetime(2019, 1, 3),
        time_range_end=datetime(2019, 1, 5),
    )
    assert post_df.index[0] == pd.Timestamp("2019-01-01")
    assert post_df.index[-1] == pd.Timestamp("2019-01-07")


def test_resample_pads_timezone_aware_index_with_naive_bounds():
    df = timeseries_df.tz_localize("UTC")
    post_df = pp.resample(
        df=df,
        rule="1D",
        method="asfreq",
        fill_value=0,
        time_range_start=datetime(2018, 12, 31),
        time_range_end=datetime(2019, 1, 9),
    )
    assert post_df.index[0] == pd.Timestamp("2018-12-31", tz="UTC")
    assert post_df.index[-1] == pd.Timestamp("2019-01-08", tz="UTC")


def test_resample_pads_with_bounds_in_a_different_timezone():
    """
    Boundaries are converted to the timezone of the index; mixing timezones
    would otherwise produce an object index that cannot be resampled.
    """
    post_df = pp.resample(
        df=timeseries_df.tz_localize("UTC"),
        rule="1D",
        method="asfreq",
        fill_value=0,
        time_range_start=pd.Timestamp("2018-12-30 19:00", tz="America/New_York"),
    )
    assert isinstance(post_df.index, pd.DatetimeIndex)
    assert post_df.index[0] == pd.Timestamp("2018-12-31", tz="UTC")


def test_resample_pads_naive_index_with_aware_bounds():
    post_df = pp.resample(
        df=timeseries_df,
        rule="1D",
        method="asfreq",
        fill_value=0,
        time_range_start=pd.Timestamp("2018-12-30", tz="UTC"),
    )
    assert isinstance(post_df.index, pd.DatetimeIndex)
    assert post_df.index[0] == pd.Timestamp("2018-12-30")


def test_resample_pads_a_frame_with_duplicate_timestamps():
    """
    Charts pivot before resampling, but the API may be called with a frame that
    repeats timestamps; padding must not break the aggregation.
    """
    df = pd.DataFrame(
        index=to_datetime(["2019-01-02", "2019-01-02"]),
        data={"y": [1.0, 2.0]},
    )
    post_df = pp.resample(
        df=df,
        rule="1D",
        method="sum",
        time_range_start=datetime(2018, 12, 31),
        time_range_end=datetime(2019, 1, 4),
    )
    assert post_df.index.equals(pd.date_range("2018-12-31", "2019-01-03", freq="1D"))
    assert post_df["y"].tolist() == [0.0, 0.0, 3.0, 0.0]


def test_resample_pads_every_series_of_a_pivoted_frame():
    df = pd.DataFrame(
        data={
            "__timestamp": to_datetime(["2019-01-02", "2019-01-04"]),
            "country": ["FR", "DE"],
            "val": [1.0, 2.0],
        }
    )
    pivot_df = pp.pivot(
        df=df,
        index=["__timestamp"],
        columns=["country"],
        aggregates={"val": {"operator": "sum"}},
    )
    post_df = pp.resample(
        df=pivot_df,
        rule="1D",
        method="asfreq",
        fill_value=0,
        time_range_start=datetime(2019, 1, 1),
        time_range_end=datetime(2019, 1, 6),
    )
    assert not post_df.isna().any().any()
    assert pp.flatten(post_df).to_dict(orient="list") == {
        "__timestamp": list(pd.date_range("2019-01-01", "2019-01-05", freq="1D")),
        "val, DE": [0.0, 0.0, 0.0, 2.0, 0.0],
        "val, FR": [0.0, 1.0, 0.0, 0.0, 0.0],
    }


def test_resample_without_time_range_is_unchanged():
    assert pp.resample(df=timeseries_df, rule="1D", method="ffill").equals(
        pp.resample(
            df=timeseries_df,
            rule="1D",
            method="ffill",
            time_range_start=None,
            time_range_end=None,
        )
    )


def test_resample_expands_empty_frame_across_time_range():
    """
    An empty result set with a DatetimeIndex should still produce zero-filled
    buckets for every period of the queried time range.
    """
    empty_df = pd.DataFrame(
        {"y": pd.Series(dtype="float64")},
        index=pd.DatetimeIndex([], name="__timestamp"),
    )
    post_df = pp.resample(
        df=empty_df,
        rule="1D",
        method="asfreq",
        fill_value=0,
        time_range_start=datetime(2019, 1, 1),
        time_range_end=datetime(2019, 1, 5),
    )
    assert post_df.index.equals(pd.date_range("2019-01-01", "2019-01-04", freq="1D"))
    assert post_df.index.name == "__timestamp"
    assert post_df["y"].tolist() == [0.0, 0.0, 0.0, 0.0]


def test_resample_empty_frame_without_time_range_stays_empty():
    empty_df = pd.DataFrame(
        {"y": pd.Series(dtype="float64")},
        index=pd.DatetimeIndex([]),
    )
    post_df = pp.resample(df=empty_df, rule="1D", method="asfreq", fill_value=0)
    assert post_df.empty
    assert isinstance(post_df.index, pd.DatetimeIndex)


def test_resample_should_raise_ex():
    with pytest.raises(InvalidPostProcessingError):
        pp.resample(
            df=categories_df,
            rule="1D",
            method="asfreq",
        )

    with pytest.raises(InvalidPostProcessingError):
        pp.resample(
            df=timeseries_df,
            rule="1D",
            method="foobar",
        )

    with pytest.raises(InvalidPostProcessingError):
        pp.resample(
            df=timeseries_df,
            rule="1D",
            method="asfreq",
            time_range_start="not a date",
        )


def test_resample_linear():
    df = pd.DataFrame(
        index=to_datetime(["2019-01-01", "2019-01-05", "2019-01-08"]),
        data={"label": ["a", "e", "j"], "y": [1.0, 5.0, 8.0]},
    )
    post_df = pp.resample(df=df, rule="1D", method="linear")
    """
               label    y
    2019-01-01     a  1.0
    2019-01-02   NaN  2.0
    2019-01-03   NaN  3.0
    2019-01-04   NaN  4.0
    2019-01-05     e  5.0
    2019-01-06   NaN  6.0
    2019-01-07   NaN  7.0
    2019-01-08     j  8.0
    """
    assert post_df.equals(
        pd.DataFrame(
            index=pd.to_datetime(
                [
                    "2019-01-01",
                    "2019-01-02",
                    "2019-01-03",
                    "2019-01-04",
                    "2019-01-05",
                    "2019-01-06",
                    "2019-01-07",
                    "2019-01-08",
                ]
            ),
            data={
                "label": ["a", np.nan, np.nan, np.nan, "e", np.nan, np.nan, "j"],
                "y": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0],
            },
        )
    )


def test_resample_linear_does_not_extrapolate_beyond_series_ends():
    # "early" stops reporting after Jan 2 and "late" only starts on Jan 4.
    # Linear interpolation should fill gaps between known points, not extend
    # a series past its last (or before its first) value -- that flat
    # extension is what the separate "ffill" method is for.
    df = pd.DataFrame(
        index=pd.to_datetime(
            ["2019-01-01", "2019-01-02", "2019-01-03", "2019-01-04", "2019-01-05"]
        ),
        data={
            "early": [10.0, 20.0, np.nan, np.nan, np.nan],
            "gap": [10.0, np.nan, 30.0, np.nan, 50.0],
            "late": [np.nan, np.nan, np.nan, 40.0, 50.0],
        },
    )
    post_df = pp.resample(df=df, rule="1D", method="linear")
    assert post_df.equals(
        pd.DataFrame(
            index=df.index,
            data={
                "early": [10.0, 20.0, np.nan, np.nan, np.nan],
                "gap": [10.0, 20.0, 30.0, 40.0, 50.0],
                "late": [np.nan, np.nan, np.nan, 40.0, 50.0],
            },
        )
    )


# a handful of points spread over a few hours / a few years, so minute, hour,
# month, quarter and year bins all stay well under MAX_RESAMPLE_ROWS
_intraday_df = pd.DataFrame(
    index=pd.to_datetime(
        ["2019-01-01 00:00", "2019-01-01 00:05", "2019-01-01 01:30", "2019-01-01 03:10"]
    ),
    data={"y": [1.0, 2.0, 3.0, 4.0]},
)
_multiyear_df = pd.DataFrame(
    index=pd.to_datetime(["2019-01-15", "2019-03-31", "2020-06-01", "2021-12-31"]),
    data={"y": [1.0, 2.0, 3.0, 4.0]},
)


@pytest.mark.parametrize(
    "legacy_rule, modern_rule, df",
    [
        # every legacy choice offered by the shared Resample control
        ("1T", "1min", _intraday_df),
        ("1H", "1h", _intraday_df),
        ("1M", "1ME", _multiyear_df),
        ("1AS", "1YS", _multiyear_df),
        ("1A", "1YE", _multiyear_df),
        # other aliases pandas 3 dropped
        ("1S", "1s", _intraday_df),
        ("1Y", "1YE", _multiyear_df),
        ("1Q", "1QE", _multiyear_df),
        ("1BM", "1BME", _multiyear_df),
        # multipliers
        ("15T", "15min", _intraday_df),
        ("2H", "2h", _intraday_df),
        ("3M", "3ME", _multiyear_df),
        # anchored
        ("2A-DEC", "2YE-DEC", _multiyear_df),
        ("Q-JAN", "QE-JAN", _multiyear_df),
        ("AS-JUL", "YS-JUL", _multiyear_df),
        # compound rules
        ("1H30T", "1h30min", _intraday_df),
        ("1T30S", "1min30s", _intraday_df),
        # decimal multipliers
        ("1.5H", "1.5h", _intraday_df),
        ("1.5T", "1.5min", _intraday_df),
        # lowercase and mixed-case units, which pandas 2 also accepted
        ("15t", "15min", _intraday_df),
        ("1h30t", "1h30min", _intraday_df),
        ("1m", "1ME", _multiyear_df),
        ("1q", "1QE", _multiyear_df),
        ("1as", "1YS", _multiyear_df),
        ("q-jan", "QE-JAN", _multiyear_df),
    ],
)
def test_resample_accepts_legacy_rules(
    legacy_rule: str, modern_rule: str, df: pd.DataFrame
) -> None:
    """Legacy pandas aliases resample exactly like their pandas 3 names."""
    post_df = pp.resample(df=df, rule=legacy_rule, method="sum")
    expected = df.resample(modern_rule).sum()
    assert not post_df.empty
    pd.testing.assert_frame_equal(post_df, expected)


@pytest.mark.parametrize(
    "rule, df",
    # control choices that were never deprecated, plus modern aliases whose
    # unit contains a legacy alias ("MS", "ME") and must not be rewritten
    [
        ("1D", _multiyear_df),
        ("7D", _multiyear_df),
        ("1MS", _multiyear_df),
        ("1ME", _multiyear_df),
        ("1YS", _multiyear_df),
        ("1YE-DEC", _multiyear_df),
        ("1QE", _multiyear_df),
        ("1W", _multiyear_df),
        ("1min", _intraday_df),
        ("1h", _intraday_df),
        ("1s", _intraday_df),
        ("1h30min", _intraday_df),
        ("1.5h", _intraday_df),
        ("15min", _intraday_df),
    ],
)
def test_resample_keeps_modern_rules(rule: str, df: pd.DataFrame) -> None:
    post_df = pp.resample(df=df, rule=rule, method="sum")
    pd.testing.assert_frame_equal(post_df, df.resample(rule).sum())


@pytest.mark.parametrize(
    "rule, expected",
    [
        ("1T", "1min"),
        ("1H", "1h"),
        ("1M", "1ME"),
        ("1AS", "1YS"),
        ("1A", "1YE"),
        ("2A-DEC", "2YE-DEC"),
        ("SM-15", "SME-15"),
        ("1MS", "1MS"),
        ("1ME", "1ME"),
        ("1min", "1min"),
        ("1D2h", "1D2h"),
        ("1H30T", "1h30min"),
        ("2H15S", "2h15s"),
        ("1.5H", "1.5h"),
        ("15t", "15min"),
        ("2h", "2h"),
        ("1h30min", "1h30min"),
        ("1.5h", "1.5h"),
        # pandas 2 read "m" as month end; pandas 3 points to "ME" for it too
        ("1m", "1ME"),
        # but "Ms" was milliseconds, not month start
        ("1Ms", "1ms"),
        ("1qs", "1QS"),
        ("Q-jan", "QE-JAN"),
        # invalid either way, so left for pandas to report as written
        ("1.5M", "1.5M"),
        ("1H-30T", "1H-30T"),
    ],
)
def test_normalize_resample_rule(rule: str, expected: str) -> None:
    assert normalize_resample_rule(rule) == expected


@pytest.mark.parametrize(
    "rule",
    [
        " " * 50_000,
        "1" * 50_000,
        "1H" + "1" * 50_000,
        " " * 50_000 + "1",
    ],
)
def test_normalize_resample_rule_long_rule_is_linear(
    rule: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pandas' own parsing is skipped so only the term parsing here is timed; a
    # parse that backtracks takes tens of seconds on rules this long
    module = importlib.import_module("superset.utils.pandas_postprocessing.resample")
    monkeypatch.setattr(module, "_is_valid_rule", lambda rule: False)
    start = time.perf_counter()
    assert normalize_resample_rule(rule) == rule
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize(
    "rule, start, end, expected_dates",
    [
        # Legacy aliases offered directly in the Resample control panel
        ("1M", "2024-01-01", "2024-02-01", ["2024-01-31"]),
        (
            "1M",
            "2024-01-01",
            "2025-01-01",
            pd.date_range("2024-01-01", "2024-12-31", freq="ME")
            .strftime("%Y-%m-%d")
            .tolist(),
        ),
        (
            "1Q",
            "2024-01-01",
            "2025-01-01",
            ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31"],
        ),
        ("1A", "2024-01-01", "2025-01-01", ["2024-12-31"]),
        ("1Y", "2024-01-01", "2025-01-01", ["2024-12-31"]),
        # Modern right-closed rules, including anchored and multiplied variants
        ("1ME", "2024-01-01", "2024-02-01", ["2024-01-31"]),
        (
            "1QE",
            "2024-01-01",
            "2025-01-01",
            ["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31"],
        ),
        ("1QE-MAR", "2024-01-01", "2024-04-01", ["2024-03-31"]),
        ("1YE", "2024-01-01", "2025-01-01", ["2024-12-31"]),
        ("1YE-JUN", "2024-01-01", "2025-07-01", ["2024-06-30", "2025-06-30"]),
        ("1W", "2024-01-01", "2024-01-08", ["2024-01-07"]),
        ("1W-SUN", "2024-01-01", "2024-01-08", ["2024-01-07"]),
        ("1W-MON", "2024-01-02", "2024-01-09", ["2024-01-08"]),
        ("1W-FRI", "2024-01-01", "2024-01-06", ["2024-01-05"]),
        ("2ME", "2024-01-01", "2024-04-01", ["2024-01-31", "2024-03-31"]),
        # Business period-end rules on weekday and weekend period endings
        ("1BME", "2024-01-01", "2024-02-01", ["2024-01-31"]),
        ("1BME", "2024-06-01", "2024-07-01", ["2024-06-28"]),
        ("1BME", "2025-01-01", "2025-02-02", ["2025-01-31", "2025-02-28"]),
        ("1BQE", "2024-04-01", "2024-07-01", ["2024-06-28"]),
        ("1BYE", "2023-01-01", "2024-01-01", ["2023-12-29"]),
        # Mid-period / non-midnight upper bounds still include the final partial period
        ("1ME", "2024-01-01", "2024-02-15", ["2024-01-31", "2024-02-29"]),
        ("1ME", "2024-01-01", "2024-02-01 00:00:01", ["2024-01-31", "2024-02-29"]),
        ("1BME", "2024-06-01", "2024-07-02", ["2024-06-28", "2024-07-31"]),
        # Left-closed rules stay unchanged
        ("1MS", "2024-01-01", "2024-02-01", ["2024-01-01"]),
        (
            "1QS",
            "2024-01-01",
            "2025-01-01",
            ["2024-01-01", "2024-04-01", "2024-07-01", "2024-10-01"],
        ),
        ("1YS", "2024-01-01", "2025-01-01", ["2024-01-01"]),
    ],
)
def test_resample_time_range_end_no_extra_bucket_for_right_closed_rules(
    rule: str,
    start: str,
    end: str,
    expected_dates: list[str],
) -> None:
    """
    Exclusive ``time_range_end`` must not spill past the midnight bin edge of
    right-closed end-anchored rules (``ME``, ``QE``, ``YE``, ``W``, ``BME``,
    ``BQE``, ``BYE``) into a phantom trailing period.
    """
    df = pd.DataFrame({"y": [10.0]}, index=pd.DatetimeIndex([start]))
    post_df = pp.resample(
        df=df,
        rule=rule,
        method="sum",
        time_range_start=start,
        time_range_end=end,
    )
    assert post_df.index.strftime("%Y-%m-%d").tolist() == expected_dates


@pytest.mark.parametrize(
    "method, fill_value, expected_values",
    [
        ("sum", None, [10.0]),
        ("ffill", None, [10.0]),
        ("asfreq", 0, [0.0]),
    ],
)
def test_resample_right_closed_end_boundary_all_fill_methods(
    method: str,
    fill_value: int | None,
    expected_values: list[float],
) -> None:
    df = pd.DataFrame({"y": [10.0]}, index=pd.DatetimeIndex(["2024-01-01"]))
    post_df = pp.resample(
        df=df,
        rule="1M",
        method=method,
        fill_value=fill_value,
        time_range_start="2024-01-01",
        time_range_end="2024-02-01",
    )
    assert post_df.index.strftime("%Y-%m-%d").tolist() == ["2024-01-31"]
    assert post_df["y"].tolist() == expected_values


@pytest.mark.parametrize("unit", ["s", "ms", "us", "ns"])
def test_resample_right_closed_end_boundary_across_resolutions(unit: str) -> None:
    df = pd.DataFrame(
        {"y": [10.0]},
        index=pd.DatetimeIndex(["2024-01-01"], dtype=f"datetime64[{unit}]"),
    )
    post_df = pp.resample(
        df=df,
        rule="1ME",
        method="sum",
        time_range_start="2024-01-01",
        time_range_end="2024-02-01",
    )
    assert post_df.index.strftime("%Y-%m-%d").tolist() == ["2024-01-31"]


@pytest.mark.parametrize("tz", ["UTC", "America/New_York"])
def test_resample_right_closed_end_boundary_tz_aware(tz: str) -> None:
    df = pd.DataFrame(
        {"y": [10.0]},
        index=pd.DatetimeIndex(["2024-06-03"], tz=tz),
    )
    post_df = pp.resample(
        df=df,
        rule="1BME",
        method="sum",
        time_range_start="2024-06-01",
        time_range_end="2024-07-01",
    )
    assert post_df.index.strftime("%Y-%m-%d").tolist() == ["2024-06-28"]
    assert str(post_df.index.tz) == tz


@pytest.mark.parametrize(
    "rule, start, end, expected_dates",
    [
        ("1ME", "2024-01-01", "2024-02-01", ["2024-01-31"]),
        ("1ME", "2024-01-31", "2024-02-01", ["2024-01-31"]),
        ("1BME", "2024-06-01", "2024-07-01", ["2024-06-28"]),
    ],
)
def test_resample_empty_frame_right_closed_end_boundary(
    rule: str,
    start: str,
    end: str,
    expected_dates: list[str],
) -> None:
    empty_df = pd.DataFrame(
        {"y": pd.Series(dtype="float64")},
        index=pd.DatetimeIndex([], name="__timestamp"),
    )
    post_df = pp.resample(
        df=empty_df,
        rule=rule,
        method="asfreq",
        fill_value=0,
        time_range_start=start,
        time_range_end=end,
    )
    assert post_df.index.strftime("%Y-%m-%d").tolist() == expected_dates


def test_pad_to_time_range_does_not_add_end_anchor_before_start() -> None:
    module = importlib.import_module("superset.utils.pandas_postprocessing.resample")
    empty_df = pd.DataFrame(
        {"y": pd.Series(dtype="float64")},
        index=pd.DatetimeIndex([], name="__timestamp"),
    )
    padded = module._pad_to_time_range(
        empty_df,
        pd.Timestamp("2024-06-29"),
        pd.Timestamp("2024-07-01"),
        "1BME",
    )
    assert padded.index.tolist() == [pd.Timestamp("2024-06-29")]


def test_resample_ffill_misaligned_fixed_step_and_multiple_rows() -> None:
    df = pd.DataFrame(
        {"y": [10.0, 20.0]},
        index=pd.DatetimeIndex(["2024-01-01", "2024-01-15"]),
    )
    monthly = pp.resample(
        df=df,
        rule="1M",
        method="ffill",
        time_range_start="2024-01-01",
        time_range_end="2024-02-01",
    )
    assert monthly.index.strftime("%Y-%m-%d").tolist() == ["2024-01-31"]
    assert monthly["y"].tolist() == [20.0]

    misaligned = pd.DataFrame({"y": [10.0]}, index=pd.DatetimeIndex(["2024-01-03"]))
    weekly = pp.resample(
        df=misaligned,
        rule="7D",
        method="ffill",
        time_range_start="2024-01-01",
        time_range_end="2024-01-16",
    )
    assert weekly.index.strftime("%Y-%m-%d").tolist() == [
        "2024-01-01",
        "2024-01-08",
        "2024-01-15",
    ]
    assert pd.isna(weekly["y"].iloc[0])
    assert weekly["y"].iloc[1:].tolist() == [10.0, 10.0]


def test_resample_invalid_rule_with_time_range_end_raises() -> None:
    df = pd.DataFrame({"y": [10.0]}, index=pd.DatetimeIndex(["2024-01-01"]))
    with pytest.raises(InvalidPostProcessingError, match="Invalid resample rule"):
        pp.resample(
            df=df,
            rule="not_a_rule",
            method="sum",
            time_range_start="2024-01-01",
            time_range_end="2024-02-01",
        )


@pytest.mark.parametrize(
    "dtype", ["Int64", "UInt64", "int64[pyarrow]", "uint64[pyarrow]"]
)
@pytest.mark.parametrize(
    "dates",
    [
        ["2024-01-01", "2024-01-03", "2024-01-05", "2024-01-07"],
        ["2024-01-01", "2024-01-02 12:00", "2024-01-05", "2024-01-07"],
    ],
    ids=["on_grid", "off_grid"],
)
@pytest.mark.parametrize(
    "columns",
    [["y"], ["y", "z"], pd.MultiIndex.from_tuples([("m", "y"), ("m", "z")])],
    ids=["one_column", "two_columns", "pivoted"],
)
def test_resample_linear_nullable_integers_match_float(
    dtype: str, dates: list[str], columns: list[str] | pd.MultiIndex
) -> None:
    values: list[list[int | None]] = [[5, 1], [4, 2], [None, 4], [2, 8]]
    df = pd.DataFrame(
        [row[: len(columns)] for row in values],
        index=to_datetime(dates, format="ISO8601"),
        columns=columns,
    ).astype(dtype)
    original = df.copy()

    result = pp.resample(df=df, rule="1D", method="linear")

    expected = pp.resample(df=df.astype("float64"), rule="1D", method="linear")
    assert (result.dtypes == "Float64").all()
    pd.testing.assert_frame_equal(result.astype("float64"), expected)
    pd.testing.assert_frame_equal(df, original)


def test_resample_linear_keeps_gapless_numpy_integers_exact() -> None:
    df = pd.DataFrame(
        {"y": [2**53 + 1, 2**53 + 3]},
        index=to_datetime(["2024-01-01", "2024-01-02"]),
    )

    result = pp.resample(df=df, rule="1D", method="linear")

    assert result["y"].tolist() == [2**53 + 1, 2**53 + 3]


@pytest.mark.parametrize("labels", [[None, "b"], [pd.NA, "b"]])
def test_resample_linear_nullable_integers_with_unusual_labels(
    labels: list[object],
) -> None:
    df = pd.DataFrame(
        {0: pd.array([1, 4], dtype="Int64"), 1: pd.array([2, 8], dtype="Int64")},
        index=to_datetime(["2024-01-01", "2024-01-03"]),
    )
    df.columns = pd.Index(labels, dtype=object)

    result = pp.resample(df=df, rule="1D", method="linear")

    assert result.iloc[1].tolist() == [2.5, 5.0]


def test_resample_linear_repeated_label_keeps_datetime_column() -> None:
    dates = to_datetime(["2024-01-01", "2024-01-03"])
    df = pd.DataFrame({0: pd.array([1, 4], dtype="Int64"), 1: dates}, index=dates)
    df.columns = ["y", "y"]

    result = pp.resample(df=df, rule="1D", method="linear")

    assert result.iloc[1, 0] == 2.5
    assert result.dtypes.iloc[1].kind == "M"


def test_resample_sum_all_null_bin_stays_null() -> None:
    """
    A bin whose rows are all NULL sums to null, not 0: SQL SUM over only
    NULLs is NULL. A bin with no rows at all keeps resample's zero-fill,
    and a measured zero stays zero.
    """
    df = pd.DataFrame(
        {"y": [np.nan, np.nan, np.nan, 10.0, 0.0]},
        index=to_datetime(
            ["2024-01-01", "2024-01-01", "2024-01-03", "2024-01-03", "2024-01-04"]
        ),
    )

    result = pp.resample(df=df, rule="1D", method="sum")

    values = result["y"].tolist()
    assert pd.isna(values[0])  # rows exist, every value NULL
    assert values[1] == 0.0  # gap bin: no rows, zero-filled as before
    assert values[2] == 10.0  # NULL alongside a value still sums the value
    assert values[3] == 0.0  # measured zero


def test_resample_sum_all_null_bin_is_per_column() -> None:
    """One series being all-NULL in a bin must not blank its neighbour."""
    df = pd.DataFrame(
        {"y": [np.nan, 2.0], "z": [3.0, np.nan]},
        index=to_datetime(["2024-01-01", "2024-01-02"]),
    )

    result = pp.resample(df=df, rule="1D", method="sum")

    assert pd.isna(result["y"].iloc[0])
    assert result["z"].iloc[0] == 3.0
    assert result["y"].iloc[1] == 2.0
    assert pd.isna(result["z"].iloc[1])


def test_resample_sum_all_null_bin_with_time_range_padding() -> None:
    """
    Padding anchors are synthetic rows, so padded bins keep their zero-fill
    while a real all-NULL bin inside the range stays null.
    """
    df = pd.DataFrame(
        {"y": [np.nan, 5.0]},
        index=to_datetime(["2024-01-02", "2024-01-04"]),
    )

    result = pp.resample(
        df=df,
        rule="1D",
        method="sum",
        time_range_start=datetime(2024, 1, 1),
        time_range_end=datetime(2024, 1, 6),
    )

    values = result["y"].tolist()
    assert values[0] == 0.0  # padded bin before the data
    assert pd.isna(values[1])  # real rows, all NULL
    assert values[2] == 0.0  # gap bin
    assert values[3] == 5.0
    assert values[4] == 0.0  # padded bin after the data


def test_resample_sum_all_null_bin_nullable_integer() -> None:
    """Nullable integer columns blank to <NA>, keeping their dtype."""
    df = pd.DataFrame(
        {"y": pd.array([None, 0, 3], dtype="Int64")},
        index=to_datetime(["2024-01-01", "2024-01-02", "2024-01-03"]),
    )

    result = pp.resample(df=df, rule="1D", method="sum")

    assert str(result["y"].dtype) == "Int64"
    assert pd.isna(result["y"].iloc[0])
    assert result["y"].iloc[1] == 0
    assert result["y"].iloc[2] == 3
