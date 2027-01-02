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
from __future__ import annotations

import numpy as np
from flask_babel import gettext as _
from pandas import concat, DataFrame, Series, to_numeric

from superset.exceptions import InvalidPostProcessingError

# Upper bound on the number of histogram bins. ``bins`` arrives through the
# post-processing ``options`` dict, which is not schema-validated, so the cap
# must be enforced here: numpy allocates a bin-edge array proportional to
# ``bins`` (e.g. bins=2e9 attempts a ~16 GB allocation in a single request).
MAX_HISTOGRAM_BINS = 1000

# Name of the output column that holds the source column of each row when more
# than one column is requested. Keep in sync with COLUMN_FIELD_NAME in
# superset-frontend/plugins/plugin-chart-echarts/src/Histogram/transformProps.ts
COLUMN_FIELD_NAME = "__column__"


def _histogram_for_column(  # pylint: disable=too-many-arguments
    df: DataFrame,
    column: str,
    groupby: list[str],
    bin_edges: np.ndarray,
    bin_edges_str: list[str],
    cumulative: bool,
    normalize: bool,
) -> DataFrame:
    """Compute the (optionally grouped) histogram of a single column."""

    def hist_values(series: Series) -> np.ndarray:
        # we might have NaN values as the result of grouping so we need to drop them
        return np.histogram(series.dropna(), bins=bin_edges)[0]

    if len(groupby) == 0:
        # without grouping
        hist_dict = dict(zip(bin_edges_str, hist_values(df[column]), strict=False))
        histogram_df = DataFrame(hist_dict, index=[0])
    else:
        # with grouping
        histogram_df = (
            df.groupby(groupby, dropna=False)[column]
            .apply(lambda x: Series(hist_values(x)))
            .unstack(fill_value=0)
        )
        histogram_df.columns = bin_edges_str

    # normalize by the total count of data points before accumulating, so that a
    # cumulative histogram shows the share of data points up to each bin. Each
    # column is normalized by its own total, so a column reads as its own
    # distribution and adding or removing a column does not shift the others.
    if normalize:
        total = histogram_df.values.sum()
        if total:
            histogram_df = histogram_df / total

    if cumulative:
        histogram_df = histogram_df.cumsum(axis=1)

    return histogram_df.reset_index()


# pylint: disable=too-many-arguments,too-many-locals
def histogram(
    df: DataFrame,
    column: str | list[str],
    groupby: list[str] | None,
    bins: int = 5,
    cumulative: bool = False,
    normalize: bool = False,
) -> DataFrame:
    """
    Generate a histogram DataFrame from a given DataFrame.

    Parameters:
    df (DataFrame): The input DataFrame.
    column (str | list[str]): The numeric column(s) of the DataFrame to calculate
        the histogram on. When multiple columns are supplied, a shared set of bins
        (computed from the combined range of all selected columns) is used so that
        every column's distribution can be plotted as its own series on the same
        chart, e.g. to compare `avg`, `p90`, `p99` and `max` side by side.
    groupby (list[str]): The columns to group by. If empty, no grouping is performed.
    bins (int): The number of bins to use for the histogram. Default is 5.
    cumulative (bool): Whether to calculate a cumulative histogram. Default is False.
    normalize (bool): Whether to normalize the histogram. Default is False.

    Returns:
    DataFrame: A DataFrame where each row corresponds to a group (or the entire
               DataFrame if no grouping is performed) and, when multiple columns are
               requested, to a selected column; each remaining column corresponds to
               a histogram bin. The values are the counts in each bin. When multiple
               columns are requested, the source column of each row is stored in the
               ``__column__`` field.
    """  # noqa: E501

    if (
        not isinstance(bins, int)
        or isinstance(bins, bool)
        or not 1 <= bins <= MAX_HISTOGRAM_BINS
    ):
        raise InvalidPostProcessingError(
            _(
                "`bins` must be an integer between 1 and %(max)s",
                max=MAX_HISTOGRAM_BINS,
            )
        )

    if groupby is None:
        groupby = []
    columns = column if isinstance(column, list) else [column]
    is_multi_column = len(columns) > 1

    # Convert to numeric, coercing errors to NaN. Null values are kept in the
    # frame so that a group whose values are all null still appears in the result
    # with zero counts; only non-null values that fail to parse as numbers are an
    # error. Each column is validated on its own so that nulls in one column can't
    # mask conversion errors in another.
    df = df.copy()
    valid_values: list[Series] = []
    for col in columns:
        numeric = to_numeric(df[col], errors="coerce")
        if (df[col].notna() & numeric.isna()).any():
            raise ValueError(f"Column '{col}' contains non-numeric values")
        df[col] = numeric
        valid_values.append(numeric.dropna())

    # Bin edges are computed from the non-null values of every selected column
    # combined, so the columns can be compared on a shared x-axis. When there are
    # none, there is nothing to bin.
    non_empty_values = [values for values in valid_values if not values.empty]
    if not non_empty_values:
        return df.iloc[0:0]

    bin_edges = np.histogram_bin_edges(concat(non_empty_values), bins=bins)

    # convert the bin edges to strings
    bin_edges_str = [
        f"{bin_edges[i]} - {bin_edges[i + 1]}" for i in range(len(bin_edges) - 1)
    ]

    column_frames = []
    for col in columns:
        column_df = _histogram_for_column(
            df, col, groupby, bin_edges, bin_edges_str, cumulative, normalize
        )
        if is_multi_column:
            column_df[COLUMN_FIELD_NAME] = col
        column_frames.append(column_df)

    histogram_df = (
        concat(column_frames, ignore_index=True)
        if is_multi_column
        else column_frames[0]
    )

    # reorder the columns to have the groupby (and column, if present) first
    leading_columns = groupby + ([COLUMN_FIELD_NAME] if is_multi_column else [])
    return histogram_df.loc[:, leading_columns + bin_edges_str]
