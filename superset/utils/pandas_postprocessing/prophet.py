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
import logging
from typing import Optional, Union

import pandas as pd
from flask_babel import gettext as _
from pandas import DataFrame
from pandas.tseries.frequencies import to_offset
from pandas.tseries.offsets import MonthBegin, QuarterBegin, YearBegin

from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import DTTM_ALIAS
from superset.utils.decorators import suppress_logging
from superset.utils.pandas_postprocessing.utils import PROPHET_TIME_GRAIN_MAP


def _prophet_parse_seasonality(
    input_value: Optional[Union[bool, int]],
) -> Union[bool, str, int]:
    if input_value is None:
        return "auto"
    if isinstance(input_value, bool):
        return input_value
    try:
        return int(input_value)
    except ValueError:
        return input_value


def _future_dates(last: pd.Timestamp, periods: int, freq: str) -> pd.DatetimeIndex:
    """
    Return the ``periods`` dates that follow ``last`` at ``freq``.

    Calendar frequencies are anchored to period boundaries, but history is not
    always dated exactly on one: buckets can be labelled in a timezone other than
    the one they were truncated in, or resampled to the period end. History dated
    within a day and a half before the next period boundary is treated as
    labelled just ahead of that boundary, so the dates keep that offset from
    each following boundary (the evening before, or the last day of, each
    period). Any other history keeps its place within its own period: month,
    quarter and year grains keep the day of the month (a day that a shorter
    month lacks lands on its last day), and week grains keep the weekday and
    time. Either way the first forecast point lands in the next period rather
    than inside the last period of history.
    """
    offset = to_offset(freq)
    day = last.normalize()
    after = offset.rollforward(day)
    # A day and a half covers a period-end label shown west of UTC (the evening
    # before the last day) without catching any history dated on a whole day
    # two or more days ahead of the boundary.
    if after - last <= pd.Timedelta(days=1, hours=12):
        dates = pd.date_range(after, periods=periods + 1, freq=offset)[1:]
        return dates + (last - after)
    before = after - offset
    if isinstance(offset, (MonthBegin, QuarterBegin, YearBegin)):
        # Step whole calendar months, which keeps the day of the month and
        # moves a day a shorter month lacks (the 30th in February) to its end.
        # Each date is offset from `last` rather than from the previous date,
        # since chaining would carry a clamp (Feb 28) into the following months.
        months = (after.year - before.year) * 12 + after.month - before.month
        return pd.DatetimeIndex(
            [last + pd.DateOffset(months=months * k) for k in range(1, periods + 1)]
        )
    dates = pd.date_range(before, periods=periods + 1, freq=offset)[1:]
    return dates + (last - before)


def _prophet_fit_and_predict(  # pylint: disable=too-many-arguments
    df: DataFrame,
    confidence_interval: float,
    yearly_seasonality: Union[bool, str, int],
    weekly_seasonality: Union[bool, str, int],
    daily_seasonality: Union[bool, str, int],
    periods: int,
    freq: str,
) -> DataFrame:
    """
    Fit a prophet model and return a DataFrame with predicted results.
    """
    try:
        # `prophet` complains about `plotly` not being installed
        with suppress_logging("prophet.plot"):
            # pylint: disable=import-outside-toplevel
            from prophet import Prophet

        prophet_logger = logging.getLogger("prophet.plot")
        prophet_logger.setLevel(logging.CRITICAL)
        prophet_logger.setLevel(logging.NOTSET)
    except ModuleNotFoundError as ex:
        raise InvalidPostProcessingError(_("`prophet` package not installed")) from ex
    model = Prophet(
        interval_width=confidence_interval,
        yearly_seasonality=yearly_seasonality,
        weekly_seasonality=weekly_seasonality,
        daily_seasonality=daily_seasonality,
    )
    if df["ds"].dt.tz:
        df["ds"] = df["ds"].dt.tz_convert(None)
    try:
        model.fit(df)
        history = pd.Series(model.history_dates)
        future = DataFrame(
            {
                "ds": pd.concat(
                    [
                        history,
                        pd.Series(_future_dates(history.iloc[-1], periods, freq)),
                    ],
                    ignore_index=True,
                )
            }
        )
        forecast = model.predict(future)[["ds", "yhat", "yhat_lower", "yhat_upper"]]
    except Exception as ex:  # noqa: BLE001
        raise InvalidPostProcessingError(
            _(
                "Unable to generate forecast: %(error)s",
                error=str(ex),
            )
        ) from ex
    return forecast.join(df.set_index("ds"), on="ds").set_index(["ds"])


def prophet(  # pylint: disable=too-many-arguments  # noqa: C901
    df: DataFrame,
    periods: int,
    confidence_interval: float,
    time_grain: Optional[str] = None,
    yearly_seasonality: Optional[Union[bool, int]] = None,
    weekly_seasonality: Optional[Union[bool, int]] = None,
    daily_seasonality: Optional[Union[bool, int]] = None,
    index: Optional[str] = None,
) -> DataFrame:
    """
    Add forecasts to each series in a timeseries dataframe, along with confidence
    intervals for the prediction. For each series, the operation creates three
    new columns with the column name suffixed with the following values:

    - `__yhat`: the forecast for the given date
    - `__yhat_lower`: the lower bound of the forecast for the given date
    - `__yhat_upper`: the upper bound of the forecast for the given date


    :param df: DataFrame containing all-numeric data (temporal column ignored)
    :param time_grain: Time grain used to specify time period increments in prediction
    :param periods: Time periods (in units of `time_grain`) to predict into the future
    :param confidence_interval: Width of predicted confidence interval
    :param yearly_seasonality: Should yearly seasonality be applied.
           An integer value will specify Fourier order of seasonality.
    :param weekly_seasonality: Should weekly seasonality be applied.
           An integer value will specify Fourier order of seasonality, `None` will
           automatically detect seasonality.
    :param daily_seasonality: Should daily seasonality be applied.
           An integer value will specify Fourier order of seasonality, `None` will
           automatically detect seasonality.
    :param index: the name of the column containing the x-axis data
    :return: DataFrame with contributions, with temporal column at beginning if present
    """
    index = index or DTTM_ALIAS
    # validate inputs
    if not time_grain:
        raise InvalidPostProcessingError(_("Time grain missing"))
    if time_grain not in PROPHET_TIME_GRAIN_MAP:
        raise InvalidPostProcessingError(
            _(
                "Unsupported time grain: %(time_grain)s",
                time_grain=time_grain,
            )
        )
    freq = PROPHET_TIME_GRAIN_MAP[time_grain]
    # check type at runtime due to marshmallow schema not being able to handle
    # union types
    if not isinstance(periods, int) or periods < 0:
        raise InvalidPostProcessingError(_("Periods must be a whole number"))
    # The schema-declared upper bound is documentation-only for the raw
    # post-processing ``options`` dict, so enforce it here: every forecast
    # period adds a future row per series, making unbounded values an
    # allocation amplifier. Imported locally to avoid a circular import
    # (charts.schemas imports this package at module load).
    # pylint: disable=import-outside-toplevel
    from superset.charts.schemas import get_max_prophet_periods

    if periods > (max_periods := get_max_prophet_periods()):
        raise InvalidPostProcessingError(
            _(
                "Periods must not exceed %(max)s",
                max=max_periods,
            )
        )
    if not confidence_interval or confidence_interval <= 0 or confidence_interval >= 1:
        raise InvalidPostProcessingError(
            _("Confidence interval must be between 0 and 1 (exclusive)")
        )
    if index not in df.columns:
        raise InvalidPostProcessingError(_("DataFrame must include temporal column"))
    if len(df.columns) < 2:
        raise InvalidPostProcessingError(_("DataFrame include at least one series"))
    if len(df) < 2:
        raise InvalidPostProcessingError(_("Forecast requires at least 2 data points"))

    # A series is forecastable when every present value is numeric; NULL
    # gaps are fine, since Prophet fits around missing ``y`` values.
    # Requiring all values to be non-null silently dropped any series with
    # a single missing point. At least two observed values are still
    # required: Prophet rejects a frame with fewer than two non-NaN rows,
    # and that rejection would abort the forecast for every other series.
    # Non-numeric (dimension) columns are skipped: their present values
    # coerce to NaN.
    series: list[tuple[str, pd.Series]] = []
    for column in df.columns:
        if column == index:
            continue
        numeric = pd.to_numeric(df[column], errors="coerce")
        if (
            numeric.notna().sum() >= 2
            and not (numeric.isna() & df[column].notna()).any()
        ):
            series.append((column, numeric))
    if not series:
        raise InvalidPostProcessingError(
            _("DataFrame must include at least one numeric series")
        )

    target_df = DataFrame()

    for column, numeric in series:
        fit_df = _prophet_fit_and_predict(
            df=DataFrame({"ds": df[index], "y": numeric}),
            confidence_interval=confidence_interval,
            yearly_seasonality=_prophet_parse_seasonality(yearly_seasonality),
            weekly_seasonality=_prophet_parse_seasonality(weekly_seasonality),
            daily_seasonality=_prophet_parse_seasonality(daily_seasonality),
            periods=periods,
            freq=freq,
        )
        new_columns = [
            f"{column}__yhat",
            f"{column}__yhat_lower",
            f"{column}__yhat_upper",
            f"{column}",
        ]
        fit_df.columns = new_columns
        if target_df.empty:
            target_df = fit_df
        else:
            for new_column in new_columns:
                target_df = target_df.assign(**{new_column: fit_df[new_column]})
    target_df.reset_index(level=0, inplace=True)
    return target_df.rename(columns={"ds": index})
