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
from pandas import DataFrame, Series, to_numeric

from superset.exceptions import InvalidPostProcessingError

# Upper bound on the number of histogram bins. ``bins`` arrives through the
# post-processing ``options`` dict, which is not schema-validated, so the cap
# must be enforced here: numpy allocates a bin-edge array proportional to
# ``bins`` (e.g. bins=2e9 attempts a ~16 GB allocation in a single request).
MAX_HISTOGRAM_BINS = 1000


# pylint: disable=too-many-arguments
def histogram(
    df: DataFrame,
    column: str,
    groupby: list[str] | None,
    bins: int = 5,
    cumulative: bool = False,
    normalize: bool = False,
) -> DataFrame:
    """
    Generate a histogram DataFrame from a given DataFrame.

    Parameters:
    df (DataFrame): The input DataFrame.
    column (str): The column of the DataFrame to calculate the histogram on.
    groupby (list[str]): The columns to group by. If empty, no grouping is performed.
    bins (int): The number of bins to use for the histogram. Default is 5.
    cumulative (bool): Whether to calculate a cumulative histogram. Default is False.
    normalize (bool): Whether to normalize the histogram. Default is False.

    Returns:
    DataFrame: A DataFrame where each row corresponds to a group (or the entire DataFrame if no grouping is performed),
               and each column corresponds to a histogram bin. The values are the counts in each bin.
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

    # Convert to numeric, coercing errors to NaN. Null values are kept in
    # the frame so that a group whose values are all null still appears in
    # the result with zero counts; only non-null values that fail to parse
    # as numbers are an error.
    df = df.copy()
    numeric = to_numeric(df[column], errors="coerce")
    if (df[column].notna() & numeric.isna()).any():
        raise ValueError(f"Column '{column}' contains non-numeric values")
    # Infinities cannot be binned: numpy rejects a non-finite bin range, so a
    # single inf (e.g. from a ratio that divided by zero) would fail the whole
    # chart. Treat them like nulls instead, keeping their rows so a group with
    # only infinite values still appears with zero counts.
    df[column] = numeric.where(np.isfinite(numeric))

    # Bin edges are computed from the non-null values only. When there are
    # none, there is nothing to bin.
    valid = df[column].dropna()
    if valid.empty:
        return df.iloc[0:0]

    bin_edges = np.histogram_bin_edges(valid, bins=bins)

    # convert the bin edges to strings
    bin_edges_str = [
        f"{bin_edges[i]} - {bin_edges[i + 1]}" for i in range(len(bin_edges) - 1)
    ]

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
    # cumulative histogram shows the share of data points up to each bin
    if normalize:
        histogram_df = histogram_df / histogram_df.values.sum()

    if cumulative:
        histogram_df = histogram_df.cumsum(axis=1)

    # reorder the columns to have the groupby columns first
    histogram_df = histogram_df.reset_index().loc[:, groupby + bin_edges_str]

    return histogram_df
