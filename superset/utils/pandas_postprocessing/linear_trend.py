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
from typing import Optional

import numpy as np
import pandas as pd
from flask_babel import gettext as _
from pandas import DataFrame, Series

from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import DTTM_ALIAS

TREND_SUFFIX = "__linear_trend"

# Columns added by the `prophet` operation: a forecast gets no trend line.
FORECAST_SUFFIXES = ("__yhat", "__yhat_lower", "__yhat_upper")

TEMPORAL_KINDS = {"date", "datetime", "datetime64"}
NUMERIC_KINDS = {"integer", "floating", "mixed-integer-float", "decimal"}


def _x_positions(x_values: Series) -> Series:
    """Return the position of each row on a date/time or numeric x-axis."""
    kind = pd.api.types.infer_dtype(x_values, skipna=True)
    if kind in TEMPORAL_KINDS:
        dates = pd.to_datetime(x_values, errors="coerce", utc=True)
        return (dates - dates.min()) / pd.Timedelta(seconds=1)
    if kind in NUMERIC_KINDS:
        return pd.to_numeric(x_values).astype(float)
    if x_values.isna().all():
        return Series(np.nan, index=x_values.index)
    raise InvalidPostProcessingError(
        _("A trend line needs a date, time or numeric x-axis")
    )


def _fit_line(x_positions: Series, values: Series) -> Optional[Series]:
    """
    Fit a least-squares line, returned from the first to the last observed value.

    Rows outside that range are null, so the line never predicts values. Returns
    `None` when there are no two observed values at different positions.
    """
    observed = np.isfinite(x_positions) & np.isfinite(values)
    x_observed = x_positions[observed]
    if x_observed.nunique() < 2:
        return None
    x_mean = x_observed.mean()
    y_mean = values[observed].mean()
    x_centered = x_observed - x_mean
    slope = (x_centered * (values[observed] - y_mean)).sum() / (x_centered**2).sum()
    line = y_mean + slope * (x_positions - x_mean)
    return line.where(x_positions.between(x_observed.min(), x_observed.max()))


def linear_trend(df: DataFrame, index: Optional[str] = None) -> DataFrame:
    """
    Add a straight trend line (least-squares fit) to each numeric series.

    The line of a series is added as a new column with the series name suffixed
    with `__linear_trend`. Missing values are skipped by the fit. Series with fewer than
    two values, text columns and forecast columns get no trend line.

    :param df: DataFrame with the x-axis as a column and one column per series
    :param index: the name of the column containing the x-axis data
    :return: DataFrame with the trend line columns added at the end
    """
    index = index or DTTM_ALIAS
    if index not in df.columns:
        raise InvalidPostProcessingError(_("DataFrame must include the x-axis column"))

    x_positions = _x_positions(df[index])
    trends: dict[str, Series] = {}
    for column in df.columns:
        if column == index or str(column).endswith(FORECAST_SUFFIXES):
            continue
        values = pd.to_numeric(df[column], errors="coerce").astype(float)
        if (values.isna() & df[column].notna()).any():
            continue
        line = _fit_line(x_positions, values)
        if line is not None:
            trends[f"{column}{TREND_SUFFIX}"] = line
    return df.assign(**trends)
