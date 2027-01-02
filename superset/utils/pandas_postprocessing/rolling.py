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
from typing import Any, Optional, Union

import numpy as np
from flask_babel import gettext as _
from pandas import DataFrame

from superset.exceptions import InvalidPostProcessingError
from superset.utils.pandas_postprocessing.utils import (
    _append_columns,
    ALLOWLIST_ROLLING_FUNCTIONS,
    validate_column_args,
)

# Upper bound on integer window sizes, matching the documented schema range
# (1-10000). ``window`` arrives through the post-processing ``options`` dict,
# which is not schema-validated; a huge integer window combined with
# ``win_type`` makes scipy allocate a weights array proportional to it.
MAX_ROLLING_WINDOW = 10_000


def _translate_rolling_type_options(
    rolling_type: str, rolling_type_options: dict[str, Any]
) -> dict[str, Any]:
    """Translate our public ``rolling_type_options`` API for the pandas call.

    pandas renamed ``Rolling.quantile``'s ``quantile`` parameter to ``q``;
    ``quantile`` stays the option key in our own public API/schema and is
    translated here rather than changing what callers send us.
    """
    if rolling_type == "quantile" and "quantile" in rolling_type_options:
        call_options = {**rolling_type_options, "q": rolling_type_options["quantile"]}
        del call_options["quantile"]
        return call_options
    return rolling_type_options


@validate_column_args("columns")
def rolling(  # pylint: disable=too-many-arguments
    df: DataFrame,
    rolling_type: str,
    columns: dict[str, str],
    window: Optional[int] = None,
    rolling_type_options: Optional[dict[str, Any]] = None,
    center: bool = False,
    win_type: Optional[str] = None,
    min_periods: Optional[int] = None,
) -> DataFrame:
    """
    Apply a rolling window on the dataset. See the Pandas docs for further details:
    https://pandas.pydata.org/pandas-docs/stable/reference/api/pandas.DataFrame.rolling.html

    :param df: DataFrame on which the rolling period will be based.
    :param columns: columns on which to perform rolling, mapping source column to
           target column. For instance, `{'y': 'y'}` will replace the column `y` with
           the rolling value in `y`, while `{'y': 'y2'}` will add a column `y2` based
           on rolling values calculated from `y`, leaving the original column `y`
           unchanged.
    :param rolling_type: Type of rolling window. Any numpy function will work.
    :param window: Size of the window.
    :param rolling_type_options: Optional options to pass to rolling method. Needed
           for e.g. quantile operation.
    :param center: Should the label be at the center of the window.
    :param win_type: Type of window function.
    :param min_periods: The minimum amount of periods required for a row to be included
                        in the result set.
    :return: DataFrame with the rolling columns
    :raises InvalidPostProcessingError: If the request in incorrect
    """
    rolling_type_options = rolling_type_options or {}
    df_rolling = df.loc[:, columns.keys()]

    kwargs: dict[str, Union[str, int]] = {}
    if window is None:
        raise InvalidPostProcessingError(_("Undefined window for rolling operation"))
    if window == 0:
        raise InvalidPostProcessingError(_("Window must be > 0"))
    # Offset-string windows (e.g. "2D") are bounded by the data span and are
    # left to pandas to validate; only integer windows are capped.
    if isinstance(window, int) and window > MAX_ROLLING_WINDOW:
        raise InvalidPostProcessingError(
            _(
                "Window must not exceed %(max)s",
                max=MAX_ROLLING_WINDOW,
            )
        )

    kwargs["window"] = window
    for key, value in (
        ("min_periods", min_periods),
        ("center", center),
        ("win_type", win_type),
    ):
        if value is not None:
            kwargs[key] = value

    rolling_obj = df_rolling.rolling(**kwargs)
    if rolling_type not in ALLOWLIST_ROLLING_FUNCTIONS or not hasattr(
        rolling_obj, rolling_type
    ):
        raise InvalidPostProcessingError(
            _("Invalid rolling_type: %(type)s", type=rolling_type)
        )
    call_options = _translate_rolling_type_options(rolling_type, rolling_type_options)
    try:
        df_rolling = getattr(rolling_obj, rolling_type)(**call_options)
    except TypeError as ex:
        raise InvalidPostProcessingError(
            _(
                "Invalid options for %(rolling_type)s: %(options)s",
                rolling_type=rolling_type,
                options=rolling_type_options,
            )
        ) from ex

    if rolling_type == "sum":
        df_rolling = _blank_empty_sum_windows(df, df_rolling, columns, window, center)

    df_rolling = _append_columns(df, df_rolling, columns)

    if min_periods:
        # Count observations on a plain window (weighted ones have no count()).
        # Rolling count() applies min_periods to every row, nulls included.
        observed = df.loc[:, columns.keys()].notna() | (rolling_type == "count")
        counts = observed.rolling(
            window=window, min_periods=0, center=bool(center)
        ).sum()
        df_rolling = _trim_incomplete_windows(df_rolling, counts, min_periods)
    return df_rolling


def _blank_empty_sum_windows(
    df: DataFrame,
    df_rolling: DataFrame,
    columns: dict[str, str],
    window: Optional[int],
    center: bool,
) -> DataFrame:
    """
    Blank rolling sums whose window holds no observations.

    pandas collapses such a window to the identity element, 0.0, when
    min_periods allows it (the frontend sends min_periods=0 when Min
    Periods is left blank). The window measured nothing there, so the
    sum stays null: SQL SUM over only NULLs is NULL, and aggregate()
    blanks such groups the same way. Other rolling types already return
    null for an empty window, and count genuinely measures zero
    observations there, so only sum needs this.

    Observations are counted on a plain window with the same bounds,
    since weighted windows have no count().

    :param df: The input frame the rolling sums were computed from.
    :param df_rolling: The rolling sums, one column per source column.
    :param columns: Source-to-target column mapping of the operation.
    :param window: Size of the window.
    :param center: Whether the window label sits at its centre.
    :return: ``df_rolling`` with empty-window sums blanked to null.
    """
    observed_counts = (
        df.loc[:, columns.keys()]
        .notna()
        .rolling(window=window, min_periods=0, center=bool(center))
        .sum()
    )
    if observed_counts.empty or not (observed_counts == 0).any().any():
        # A gap-free series is left exactly as pandas returned it.
        return df_rolling
    return df_rolling.where(observed_counts > 0)


def _trim_incomplete_windows(
    df_rolling: DataFrame, counts: DataFrame, min_periods: int
) -> DataFrame:
    """
    Drop the leading and trailing rows whose rolling window is incomplete.

    A row is incomplete when every rolling column holds fewer than
    ``min_periods`` observations in its window. Only the incomplete prefix
    and suffix are trimmed: incomplete rows in the middle of the series
    (for example around gaps in the data) are kept, so the result stays a
    contiguous slice of the input.

    Trimming by observation count rather than by position keeps this
    correct for centered windows, whose incomplete rows sit at both ends,
    and for series whose edge rows are short of observations because the
    data itself starts or ends with gaps.

    :param df_rolling: DataFrame with the rolling columns appended.
    :param counts: Per-column observation counts for each window.
    :param min_periods: Minimum observations for a window to be complete.
    :return: ``df_rolling`` without its incomplete edge rows.
    """
    complete = (counts.max(axis=1) >= min_periods).to_numpy()
    complete_positions = np.flatnonzero(complete)
    if complete_positions.size == 0:
        return df_rolling.iloc[0:0]
    return df_rolling.iloc[complete_positions[0] : complete_positions[-1] + 1]
