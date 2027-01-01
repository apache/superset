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
from collections.abc import Callable
from typing import Any, Optional, Union

import numpy as np
from flask_babel import gettext as _
from pandas import DataFrame, isna, Series, to_numeric
from pandas.api.types import (
    is_datetime64_any_dtype,
    is_numeric_dtype,
    is_timedelta64_dtype,
)

from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import PostProcessingBoxplotWhiskerType
from superset.utils.pandas_postprocessing.aggregate import aggregate
from superset.utils.pandas_postprocessing.density import (
    DENSITY_BANDWIDTH_DEFAULT,
    make_density_operators,
    validate_density_settings,
)


def boxplot(  # noqa: C901
    df: DataFrame,
    groupby: list[str],
    metrics: list[str],
    whisker_type: PostProcessingBoxplotWhiskerType,
    percentiles: Optional[
        Union[list[Union[int, float]], tuple[Union[int, float], Union[int, float]]]
    ] = None,
    density_points: Optional[int] = None,
    density_bandwidth: float = DENSITY_BANDWIDTH_DEFAULT,
) -> DataFrame:
    """
    Calculate boxplot statistics. For each metric, the operation creates eight
    new columns with the column name suffixed with the following values:

    - `__mean`: the mean
    - `__median`: the median
    - `__max`: the maximum value excluding outliers (see whisker type)
    - `__min`: the minimum value excluding outliers (see whisker type)
    - `__q1`: the median
    - `__q1`: the first quartile (25th percentile)
    - `__q3`: the third quartile (75th percentile)
    - `__count`: count of observations
    - `__outliers`: the values that fall outside the minimum/maximum value
                    (see whisker type)

    With density enabled, each metric also has a `__density` column containing
    [value, density] pairs spanning its finite observations, including outliers.

    :param df: DataFrame containing all-numeric data (temporal column ignored)
    :param groupby: The categories to group by (x-axis)
    :param metrics: The metrics for which to calculate the distribution
    :param whisker_type: The confidence level type
    :param density_points: Curve points (20-500); None disables density
    :param density_bandwidth: Automatic bandwidth multiplier (0.1-5)
    :return: DataFrame with boxplot statistics per groupby
    """

    if density_points is not None:
        validate_density_settings(density_points, density_bandwidth)

    def quartile1(series: Series) -> float:
        return np.nanpercentile(series, 25, method="midpoint")

    def quartile3(series: Series) -> float:
        return np.nanpercentile(series, 75, method="midpoint")

    if whisker_type == PostProcessingBoxplotWhiskerType.TUKEY:

        def whisker_high(series: Series) -> float:
            q3 = quartile3(series)
            upper_outer_lim = q3 + 1.5 * (q3 - quartile1(series))
            high = series[series <= upper_outer_lim].max()
            # A whisker must never fall inside the box. With a zero IQR
            # the fences collapse to one value no observation equals, and
            # this one-sided selection lands below q3 (its mirror above
            # q1), so the whiskers cross. Clamp to the quartile, as
            # matplotlib's boxplot_stats does.
            return q3 if not isna(high) and high < q3 else high

        def whisker_low(series: Series) -> float:
            q1 = quartile1(series)
            lower_outer_lim = q1 - 1.5 * (quartile3(series) - q1)
            low = series[series >= lower_outer_lim].min()
            return q1 if not isna(low) and low > q1 else low

    elif whisker_type == PostProcessingBoxplotWhiskerType.PERCENTILE:
        if (
            not isinstance(percentiles, (list, tuple))
            or len(percentiles) != 2
            or not isinstance(percentiles[0], (int, float))
            or not isinstance(percentiles[1], (int, float))
            or isinstance(percentiles[0], bool)
            or isinstance(percentiles[1], bool)
            or not 0 <= percentiles[0] <= 100
            or not 0 <= percentiles[1] <= 100
            or percentiles[0] >= percentiles[1]
        ):
            raise InvalidPostProcessingError(
                _(
                    "percentiles must be a list or tuple with two numeric values "
                    "between 0 and 100, of which the first is lower than the "
                    "second value"
                )
            )
        low, high = percentiles[0], percentiles[1]

        def whisker_high(series: Series) -> float:
            return np.nanpercentile(series, high)

        def whisker_low(series: Series) -> float:
            return np.nanpercentile(series, low)

    elif whisker_type == PostProcessingBoxplotWhiskerType.MINMAX:
        whisker_high = np.max
        whisker_low = np.min

    else:
        # ``whisker_type`` arrives through the post-processing ``options``
        # dict, which is not schema-validated. Falling through to min/max
        # here would silently draw different whiskers than the ones asked
        # for, so an unknown value is a bad request, as in the other
        # post-processing operations.
        raise InvalidPostProcessingError(
            _(
                "Invalid whisker_type: %(whisker_type)s. "
                "Valid values are: %(valid_values)s",
                whisker_type=whisker_type,
                valid_values=", ".join(
                    member.value for member in PostProcessingBoxplotWhiskerType
                ),
            )
        )

    def count(series: Series) -> int:
        # Series.count leaves NULL values out, unlike np.ma.count on a plain
        # array, so a group whose metric is NULL contributes no observations.
        return int(series.count())

    def outliers(series: Series) -> set[float]:
        above = series[series > whisker_high(series)]
        below = series[series < whisker_low(series)]
        return above.tolist() + below.tolist()

    # "mean"/"median" are passed as strings rather than np.mean/np.median: the
    # callables trigger a pandas FutureWarning in GroupBy.agg (see
    # _PANDAS_STRING_AGGREGATORS in pandas_postprocessing/utils.py) and the
    # string form resolves to the exact same aggregation. Under MINMAX,
    # whisker_high/whisker_low are themselves plain np.max/np.min, so the same
    # substitution applies there; under TUKEY/PERCENTILE they're closures and
    # aren't eligible for the string shortcut.
    is_minmax = whisker_type == PostProcessingBoxplotWhiskerType.MINMAX
    operators: dict[str, Union[str, Callable[[Any], Any]]] = {
        "mean": "mean",
        "median": "median",
        "max": "max" if is_minmax else whisker_high,
        "min": "min" if is_minmax else whisker_low,
        "q1": quartile1,
        "q3": quartile3,
        "count": count,
        "outliers": outliers,
    }
    if density_points is not None:
        operators.update(make_density_operators(density_points, density_bandwidth))
    aggregates: dict[str, dict[str, Union[str, Callable[..., Any]]]] = {
        f"{metric}__{operator_name}": {"column": metric, "operator": operator}
        for operator_name, operator in operators.items()
        for metric in metrics
    }

    # nanpercentile needs numeric values, otherwise the isnan function
    # that's used in the underlying function will fail. Non-numeric columns
    # include both legacy object dtype and pandas 3.0's default StringDtype.
    for column in metrics:
        if density_points is not None and (
            is_datetime64_any_dtype(df[column].dtype)
            or is_timedelta64_dtype(df[column].dtype)
        ):
            raise InvalidPostProcessingError(_("Density requires numeric values"))
        if not is_numeric_dtype(df[column]):
            df[column] = to_numeric(df[column], errors="coerce")

    return aggregate(df, groupby=groupby, aggregates=aggregates)
