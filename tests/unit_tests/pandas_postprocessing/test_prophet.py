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
from importlib import import_module
from importlib.util import find_spec
from unittest.mock import patch

import pandas as pd
import pytest

from superset.charts.schemas import get_max_prophet_periods
from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import DTTM_ALIAS
from superset.utils.pandas_postprocessing import prophet
from tests.unit_tests.fixtures.dataframes import prophet_df

prophet_module = import_module("superset.utils.pandas_postprocessing.prophet")


def test_prophet_valid():
    df = prophet(df=prophet_df, time_grain="P1M", periods=3, confidence_interval=0.9)
    columns = {column for column in df.columns}  # noqa: C416
    assert columns == {
        DTTM_ALIAS,
        "a__yhat",
        "a__yhat_upper",
        "a__yhat_lower",
        "a",
        "b__yhat",
        "b__yhat_upper",
        "b__yhat_lower",
        "b",
    }
    assert df[DTTM_ALIAS].iloc[0].to_pydatetime() == datetime(2018, 12, 31)
    assert df[DTTM_ALIAS].iloc[-1].to_pydatetime() == datetime(2022, 3, 31)
    assert len(df) == 7

    df = prophet(df=prophet_df, time_grain="P1M", periods=5, confidence_interval=0.9)
    assert df[DTTM_ALIAS].iloc[0].to_pydatetime() == datetime(2018, 12, 31)
    assert df[DTTM_ALIAS].iloc[-1].to_pydatetime() == datetime(2022, 5, 31)
    assert len(df) == 9

    df = prophet(
        df=pd.DataFrame(
            {
                "__timestamp": [datetime(2022, 1, 2), datetime(2022, 1, 9)],
                "x": [1, 1],
            }
        ),
        time_grain="P1W",
        periods=1,
        confidence_interval=0.9,
    )

    assert df[DTTM_ALIAS].iloc[-1].to_pydatetime() == datetime(2022, 1, 16)
    assert len(df) == 3

    df = prophet(
        df=pd.DataFrame(
            {
                "__timestamp": [datetime(2022, 1, 2), datetime(2022, 1, 9)],
                "x": [1, 1],
            }
        ),
        time_grain="1969-12-28T00:00:00Z/P1W",
        periods=1,
        confidence_interval=0.9,
    )

    assert df[DTTM_ALIAS].iloc[-1].to_pydatetime() == datetime(2022, 1, 16)
    assert len(df) == 3

    df = prophet(
        df=pd.DataFrame(
            {
                "__timestamp": [datetime(2022, 1, 3), datetime(2022, 1, 10)],
                "x": [1, 1],
            }
        ),
        time_grain="1969-12-29T00:00:00Z/P1W",
        periods=1,
        confidence_interval=0.9,
    )

    assert df[DTTM_ALIAS].iloc[-1].to_pydatetime() == datetime(2022, 1, 17)
    assert len(df) == 3

    df = prophet(
        df=pd.DataFrame(
            {
                "__timestamp": [datetime(2022, 1, 8), datetime(2022, 1, 15)],
                "x": [1, 1],
            }
        ),
        time_grain="P1W/1970-01-03T00:00:00Z",
        periods=1,
        confidence_interval=0.9,
    )

    assert df[DTTM_ALIAS].iloc[-1].to_pydatetime() == datetime(2022, 1, 22)
    assert len(df) == 3


def test_prophet_valid_zero_periods():
    df = prophet(df=prophet_df, time_grain="P1M", periods=0, confidence_interval=0.9)
    columns = {column for column in df.columns}  # noqa: C416
    assert columns == {
        DTTM_ALIAS,
        "a__yhat",
        "a__yhat_upper",
        "a__yhat_lower",
        "a",
        "b__yhat",
        "b__yhat_upper",
        "b__yhat_lower",
        "b",
    }
    assert df[DTTM_ALIAS].iloc[0].to_pydatetime() == datetime(2018, 12, 31)
    assert df[DTTM_ALIAS].iloc[-1].to_pydatetime() == datetime(2021, 12, 31)
    assert len(df) == 4


def test_prophet_import():
    dynamic_module = find_spec("prophet")
    if dynamic_module is None:
        with pytest.raises(InvalidPostProcessingError):
            prophet(df=prophet_df, time_grain="P1M", periods=3, confidence_interval=0.9)


def test_prophet_missing_temporal_column():
    df = prophet_df.drop(DTTM_ALIAS, axis=1)

    with pytest.raises(InvalidPostProcessingError):
        prophet(
            df=df,
            time_grain="P1M",
            periods=3,
            confidence_interval=0.9,
        )


def test_prophet_incorrect_confidence_interval():
    with pytest.raises(InvalidPostProcessingError):
        prophet(
            df=prophet_df,
            time_grain="P1M",
            periods=3,
            confidence_interval=0.0,
        )

    with pytest.raises(InvalidPostProcessingError):
        prophet(
            df=prophet_df,
            time_grain="P1M",
            periods=3,
            confidence_interval=1.0,
        )


def test_prophet_incorrect_periods():
    with pytest.raises(InvalidPostProcessingError):
        prophet(
            df=prophet_df,
            time_grain="P1M",
            periods=-1,
            confidence_interval=0.8,
        )


def test_prophet_periods_exceeding_max_raises():
    """
    ``periods`` comes from the unvalidated post-processing options dict; the
    schema-declared upper bound (``MAX_PROPHET_PERIODS``, configurable, default
    10000) is documentation-only unless enforced at the point ``periods`` is
    consumed, since every forecast period adds a future row per series.
    """
    assert get_max_prophet_periods() == 10000
    with pytest.raises(InvalidPostProcessingError, match="must not exceed"):
        prophet(
            df=prophet_df,
            time_grain="P1M",
            periods=10001,
            confidence_interval=0.8,
        )


def test_prophet_incorrect_time_grain():
    with pytest.raises(InvalidPostProcessingError):
        prophet(
            df=prophet_df,
            time_grain="yearly",
            periods=10,
            confidence_interval=0.8,
        )


def test_prophet_missing_time_grain_raises_readable_error():
    """
    Regression: when the ``prophet`` post-processing operation is
    dispatched with an options dict that lacks ``time_grain`` (e.g. a saved or
    dashboard chart whose Time Grain was cleared, so the frontend drops the
    ``undefined`` key during ``JSON.stringify``), the call must raise a readable
    ``InvalidPostProcessingError`` rather than a raw ``TypeError`` about a
    missing positional argument. This mirrors the real dispatch in
    ``QueryObject.exec_post_processing`` which invokes the operation with
    ``**options`` and no ``time_grain`` key.
    """
    options = {
        "periods": 3,
        "confidence_interval": 0.9,
        "index": DTTM_ALIAS,
    }
    with pytest.raises(InvalidPostProcessingError, match="Time grain missing"):
        prophet(prophet_df, **options)


def test_prophet_explicit_none_time_grain_raises_readable_error():
    """
    Passing ``time_grain=None`` explicitly (the resolved value when no grain is
    determinable) must also surface the graceful "Time grain missing" error.
    """
    with pytest.raises(InvalidPostProcessingError, match="Time grain missing"):
        prophet(
            df=prophet_df,
            time_grain=None,
            periods=3,
            confidence_interval=0.9,
        )


def test_prophet_insufficient_data():
    single_row_df = pd.DataFrame(
        {
            DTTM_ALIAS: [datetime(2022, 1, 1)],
            "sales": [100.0],
        }
    )
    with pytest.raises(InvalidPostProcessingError, match="at least 2 data points"):
        prophet(
            df=single_row_df,
            time_grain="P1D",
            periods=3,
            confidence_interval=0.9,
        )


def test_prophet_fit_error():
    if find_spec("prophet") is None:
        pytest.skip("prophet not installed")

    with patch.object(prophet_module, "_prophet_fit_and_predict") as mock_fit:
        mock_fit.side_effect = InvalidPostProcessingError(
            "Unable to generate forecast: Dataframe has fewer than 2 non-NaN rows."
        )
        with pytest.raises(
            InvalidPostProcessingError, match="Unable to generate forecast"
        ):
            prophet(
                df=prophet_df,
                time_grain="P1D",
                periods=3,
                confidence_interval=0.9,
            )


def test_prophet_uncertainty_lower_bound_can_be_negative_for_negative_series():
    """
    Regression for #21734: when the input series contains negative values,
    the forecast's lower confidence bound (``__yhat_lower``) must be allowed
    to go below zero. The original bug claimed Superset clipped the lower
    bound at 0, hiding the natural shape of the uncertainty interval for
    series like temperatures or signed deltas.

    Superset's wrapper passes through Prophet's output unchanged (no
    clipping in ``superset/utils/pandas_postprocessing/prophet.py``); this
    test pins that contract end-to-end. If a future refactor introduces
    a ``max(0, lower)`` clamp, this test fails immediately.
    """
    if find_spec("prophet") is None:
        pytest.skip("prophet not installed")

    # All-negative monthly series — any reasonable forecast must predict
    # negative values (and therefore negative uncertainty bounds) too.
    negative_df = pd.DataFrame(
        {
            DTTM_ALIAS: [datetime(2020, m, 1) for m in range(1, 13)]
            + [datetime(2021, m, 1) for m in range(1, 13)],
            "temperature": [
                -5.0,
                -7.0,
                -3.0,
                1.0,
                8.0,
                14.0,
                17.0,
                16.0,
                11.0,
                5.0,
                -1.0,
                -4.0,
                -6.0,
                -8.0,
                -2.0,
                2.0,
                9.0,
                15.0,
                18.0,
                17.0,
                12.0,
                6.0,
                0.0,
                -3.0,
            ],
        }
    )

    result = prophet(
        df=negative_df,
        time_grain="P1M",
        periods=3,
        confidence_interval=0.9,
    )

    assert "temperature__yhat_lower" in result.columns
    # Restrict to the forecast horizon (the last `periods` rows). The full
    # output also contains historical fitted points, which can be negative
    # for in-sample data even if a future-only clamp were introduced — so
    # asserting on the whole frame would let a future-only clamp slip past.
    forecast_periods = 3
    forecast_lower = result["temperature__yhat_lower"].iloc[-forecast_periods:]
    assert (forecast_lower < 0).any(), (
        "Forecast (future) lower bound was non-negative everywhere despite "
        "a series with negative actuals — suggests an unexpected clamp at "
        "zero was reintroduced (regression of #21734)."
    )


def test_prophet_does_not_clamp_yhat_below_zero_for_negative_actuals():
    """
    Companion to the lower-bound test above: the central forecast
    (``__yhat``) must also be allowed to go negative.
    A bug that clamps the central forecast at zero would force the lower
    bound non-negative as a side effect, masking the wider issue.
    """
    if find_spec("prophet") is None:
        pytest.skip("prophet not installed")

    negative_df = pd.DataFrame(
        {
            DTTM_ALIAS: [datetime(2020, m, 1) for m in range(1, 13)],
            "balance": [
                -100.0,
                -110.0,
                -95.0,
                -120.0,
                -130.0,
                -125.0,
                -140.0,
                -135.0,
                -150.0,
                -145.0,
                -160.0,
                -155.0,
            ],
        }
    )

    result = prophet(
        df=negative_df,
        time_grain="P1M",
        periods=2,
        confidence_interval=0.8,
    )

    # Restrict to the forecast horizon — see lower-bound test above for the
    # rationale. A future-only clamp on `__yhat` could leave historical
    # in-sample fitted points negative and pass an unrestricted assertion.
    forecast_periods = 2
    forecast_yhat = result["balance__yhat"].iloc[-forecast_periods:]
    assert (forecast_yhat < 0).any()


def test_prophet_every_time_grain_is_mapped():
    """No `TimeGrain` may be missing from `PROPHET_TIME_GRAIN_MAP`.

    Engine specs offer these grains in the Time Grain control, and the
    `ChartDataProphetOptionsSchema.time_grain` field advertises them in the
    OpenAPI spec, so an unmapped grain surfaces as "Unsupported time grain"
    on a value the UI and the API both present as valid.
    """
    from superset.constants import TimeGrain
    from superset.utils.pandas_postprocessing.utils import PROPHET_TIME_GRAIN_MAP

    unmapped = [
        grain.name for grain in TimeGrain if grain not in PROPHET_TIME_GRAIN_MAP
    ]
    assert not unmapped, f"TimeGrain values missing a pandas frequency: {unmapped}"


@pytest.mark.parametrize(
    "time_grain",
    ["PT5S", "PT30S", "PT0.5H", "PT6H", "P0.25Y"],
)
def test_prophet_previously_unmapped_time_grains(time_grain):
    """These five grains raised "Unsupported time grain" despite being offered
    by engine specs such as Postgres, SQLite, Presto and Druid."""
    df = prophet(
        df=prophet_df, time_grain=time_grain, periods=3, confidence_interval=0.9
    )
    assert {"a__yhat", "a__yhat_upper", "a__yhat_lower"} <= set(df.columns)


def test_prophet_alias_time_grains_match_their_canonical_form():
    """`HALF_HOUR`/`QUARTER_YEAR` are alternate ISO-8601 spellings of
    `THIRTY_MINUTES`/`QUARTER` and must resolve to the same frequency."""
    from superset.constants import TimeGrain
    from superset.utils.pandas_postprocessing.utils import PROPHET_TIME_GRAIN_MAP

    assert (
        PROPHET_TIME_GRAIN_MAP[TimeGrain.HALF_HOUR]
        == PROPHET_TIME_GRAIN_MAP[TimeGrain.THIRTY_MINUTES]
    )
    assert (
        PROPHET_TIME_GRAIN_MAP[TimeGrain.QUARTER_YEAR]
        == PROPHET_TIME_GRAIN_MAP[TimeGrain.QUARTER]
    )


@pytest.mark.parametrize(
    ("time_grain", "history", "expected_forecast"),
    [
        # Superset buckets these grains at the start of the period, so the
        # forecast must continue at the start of the following periods rather
        # than at a period end that falls inside the last bucket of history.
        (
            "P1M",
            [datetime(2022, 1, 1), datetime(2022, 2, 1), datetime(2022, 3, 1)],
            [datetime(2022, 4, 1), datetime(2022, 5, 1)],
        ),
        (
            "P3M",
            [datetime(2021, 7, 1), datetime(2021, 10, 1), datetime(2022, 1, 1)],
            [datetime(2022, 4, 1), datetime(2022, 7, 1)],
        ),
        (
            "P0.25Y",
            [datetime(2021, 7, 1), datetime(2021, 10, 1), datetime(2022, 1, 1)],
            [datetime(2022, 4, 1), datetime(2022, 7, 1)],
        ),
        (
            "P1Y",
            [datetime(2019, 1, 1), datetime(2020, 1, 1), datetime(2021, 1, 1)],
            [datetime(2022, 1, 1), datetime(2023, 1, 1)],
        ),
        # P1W is truncated to Monday by some engines and to Sunday by others;
        # the forecast keeps whatever weekday the history is aligned to.
        (
            "P1W",
            [datetime(2022, 1, 3), datetime(2022, 1, 10), datetime(2022, 1, 17)],
            [datetime(2022, 1, 24), datetime(2022, 1, 31)],
        ),
        (
            "P1W",
            [datetime(2022, 1, 2), datetime(2022, 1, 9), datetime(2022, 1, 16)],
            [datetime(2022, 1, 23), datetime(2022, 1, 30)],
        ),
    ],
)
def test_prophet_forecast_continues_at_period_start(
    time_grain: str,
    history: list[datetime],
    expected_forecast: list[datetime],
) -> None:
    df = prophet(
        df=pd.DataFrame({DTTM_ALIAS: history, "x": [1.0, 2.0, 3.0]}),
        time_grain=time_grain,
        periods=len(expected_forecast),
        confidence_interval=0.9,
    )

    dates = [ts.to_pydatetime() for ts in df[DTTM_ALIAS]]
    assert dates == history + expected_forecast


@pytest.mark.parametrize(
    ("time_grain", "history", "expected_forecast"),
    [
        # Month buckets labelled in a dataset timezone west of UTC: each March 1
        # UTC bucket is shown as the evening of the last day of February.
        (
            "P1M",
            [
                datetime(2021, 12, 31, 19),
                datetime(2022, 1, 31, 19),
                datetime(2022, 2, 28, 19),
            ],
            [datetime(2022, 3, 31, 19), datetime(2022, 4, 30, 19)],
        ),
        # History in the first half of a period keeps its day of the month
        # rather than snapping to the next period start.
        (
            "P1M",
            [datetime(2022, 1, 15), datetime(2022, 2, 15), datetime(2022, 3, 15)],
            [datetime(2022, 4, 15), datetime(2022, 5, 15)],
        ),
        # History later in the month, but more than a day before the next
        # period start, keeps its day of the month too.
        (
            "P1M",
            [datetime(2026, 1, 20), datetime(2026, 2, 20), datetime(2026, 3, 20)],
            [datetime(2026, 4, 20), datetime(2026, 5, 20), datetime(2026, 6, 20)],
        ),
        # A day of the month that a shorter month lacks lands on that month's
        # last day, and the later months go back to the history's day.
        (
            "P1M",
            [datetime(2021, 11, 30), datetime(2021, 12, 30), datetime(2022, 1, 30)],
            [datetime(2022, 2, 28), datetime(2022, 3, 30), datetime(2022, 4, 30)],
        ),
        # Quarters keep the day of the month as well, whatever the quarter's
        # length in days.
        (
            "P3M",
            [datetime(2025, 8, 15), datetime(2025, 11, 15), datetime(2026, 2, 15)],
            [datetime(2026, 5, 15), datetime(2026, 8, 15)],
        ),
        # Month-end labels ending in a 30-day month stay on the month end,
        # which a history ending on the 31st cannot tell apart.
        (
            "P1M",
            [datetime(2022, 4, 30), datetime(2022, 5, 31), datetime(2022, 6, 30)],
            [datetime(2022, 7, 31), datetime(2022, 8, 31)],
        ),
        # Years keep the day of the month too: a leap day lands on February 28
        # in common years and comes back in the next leap year.
        (
            "P1Y",
            [datetime(2022, 2, 28), datetime(2023, 2, 28), datetime(2024, 2, 29)],
            [
                datetime(2025, 2, 28),
                datetime(2026, 2, 28),
                datetime(2027, 2, 28),
                datetime(2028, 2, 29),
            ],
        ),
        # Month-end buckets labelled in a dataset timezone west of UTC: each
        # UTC month end is shown as the evening before it, more than a day
        # ahead of the next month start.
        (
            "P1M",
            [
                datetime(2022, 4, 29, 19),
                datetime(2022, 5, 30, 19),
                datetime(2022, 6, 29, 19),
            ],
            [datetime(2022, 7, 30, 19), datetime(2022, 8, 30, 19)],
        ),
        # Month buckets resampled to month end before the forecast.
        (
            "P1M",
            [datetime(2022, 1, 31), datetime(2022, 2, 28), datetime(2022, 3, 31)],
            [datetime(2022, 4, 30), datetime(2022, 5, 31)],
        ),
        (
            "P1Y",
            [datetime(2019, 12, 31), datetime(2020, 12, 31), datetime(2021, 12, 31)],
            [datetime(2022, 12, 31), datetime(2023, 12, 31)],
        ),
        # Monday-starting weeks labelled in a timezone west of UTC.
        (
            "1969-12-29T00:00:00Z/P1W",
            [
                datetime(2022, 1, 2, 19),
                datetime(2022, 1, 9, 19),
                datetime(2022, 1, 16, 19),
            ],
            [datetime(2022, 1, 23, 19), datetime(2022, 1, 30, 19)],
        ),
    ],
)
def test_prophet_forecast_keeps_the_history_position_in_its_period(
    time_grain: str,
    history: list[datetime],
    expected_forecast: list[datetime],
) -> None:
    """Forecast points keep the history's place in its period: its offset from
    the period boundary when labelled just ahead of one, otherwise its day of
    the month (or weekday and time), so the first one never lands inside the
    last period of history."""
    df = prophet(
        df=pd.DataFrame({DTTM_ALIAS: history, "x": [1.0, 2.0, 3.0]}),
        time_grain=time_grain,
        periods=len(expected_forecast),
        confidence_interval=0.9,
    )

    dates = [ts.to_pydatetime() for ts in df[DTTM_ALIAS]]
    assert dates == history + expected_forecast


def test_prophet_forecast_keeps_offset_for_timezone_aware_history() -> None:
    """Month buckets truncated in Tokyo time arrive as UTC timestamps on the
    afternoon before each first of the month."""
    history = pd.to_datetime(["2022-01-01", "2022-02-01", "2022-03-01"]).tz_localize(
        "Asia/Tokyo"
    )
    df = prophet(
        df=pd.DataFrame({DTTM_ALIAS: history, "x": [1.0, 2.0, 3.0]}),
        time_grain="P1M",
        periods=2,
        confidence_interval=0.9,
    )

    assert [ts.to_pydatetime() for ts in df[DTTM_ALIAS].iloc[3:]] == [
        datetime(2022, 3, 31, 15),
        datetime(2022, 4, 30, 15),
    ]


def test_prophet_series_with_null_gap_is_forecast():
    """A numeric series with a NULL gap must not be dropped.

    The column filter used to require every value to be non-null, so one
    missing point silently removed the whole series from the output (and
    emptied the result when it was the only series). Prophet itself fits
    around missing ``y`` values.
    """
    if find_spec("prophet") is None:
        pytest.skip("prophet not installed")

    df = pd.DataFrame(
        {
            DTTM_ALIAS: [datetime(2022, month, 1) for month in range(1, 13)],
            "sales": [
                10.0,
                12.0,
                None,
                15.0,
                14.0,
                18.0,
                20.0,
                19.0,
                22.0,
                25.0,
                24.0,
                28.0,
            ],
            "label": ["x"] * 12,
        }
    )
    result = prophet(df=df, time_grain="P1M", periods=2, confidence_interval=0.9)

    assert {"sales", "sales__yhat", "sales__yhat_lower", "sales__yhat_upper"} <= set(
        result.columns
    )
    # The non-numeric dimension column is still skipped.
    assert not any(column.startswith("label") for column in result.columns)
    # Historical rows plus the forecast horizon, gap row retained.
    assert len(result) == 14
    assert pd.isna(result["sales"].iloc[2])


def test_prophet_no_numeric_series_raises():
    """With no forecastable series, raise instead of returning an empty frame."""
    df = pd.DataFrame(
        {
            DTTM_ALIAS: [datetime(2022, 1, 1), datetime(2022, 2, 1)],
            "label": ["a", "b"],
        }
    )
    with pytest.raises(InvalidPostProcessingError, match="at least one numeric"):
        prophet(df=df, time_grain="P1M", periods=2, confidence_interval=0.9)


def test_prophet_skips_series_with_single_value():
    """A series with one observed value is skipped, not forecast.

    Prophet needs at least two non-NaN rows and raises otherwise, which
    would abort the forecast for every other series in the frame.
    """
    if find_spec("prophet") is None:
        pytest.skip("prophet not installed")

    df = pd.DataFrame(
        {
            DTTM_ALIAS: [datetime(2022, month, 1) for month in range(1, 13)],
            "sales": [float(month) for month in range(12)],
            "sparse": [None] * 11 + [5.0],
        }
    )
    result = prophet(df=df, time_grain="P1M", periods=2, confidence_interval=0.9)

    assert "sales__yhat" in result.columns
    assert "sparse__yhat" not in result.columns


def test_prophet_only_single_value_series_raises():
    """When the only series has one observed value, raise the usual error."""
    df = pd.DataFrame(
        {
            DTTM_ALIAS: [datetime(2022, month, 1) for month in range(1, 13)],
            "sparse": [None] * 11 + [5.0],
        }
    )
    with pytest.raises(InvalidPostProcessingError, match="at least one numeric"):
        prophet(df=df, time_grain="P1M", periods=2, confidence_interval=0.9)
