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

from pandas import concat, DataFrame, to_numeric

from superset.constants import PandasAxis
from superset.utils.pandas_postprocessing.utils import (
    _append_columns,
    _with_axis_names,
    is_unsigned_dtype,
    signed_numeric_series,
    validate_column_args,
)


@validate_column_args("columns")
def diff(
    df: DataFrame,
    columns: dict[str, str],
    periods: int = 1,
    axis: PandasAxis = PandasAxis.ROW,
) -> DataFrame:
    """
    Calculate row-by-row or column-by-column difference for select columns.

    Unsigned values go through the shared signed conversion (see
    ``signed_numeric_series``) to prevent wrapping, then are converted back
    to numeric columns for subsequent post-processing. Large differences can
    round to float64, as on the signed path.

    :param df: DataFrame on which the diff will be based.
    :param columns: columns on which to perform diff, mapping source column to
           target column. For instance, `{'y': 'y'}` will replace the column `y` with
           the diff value in `y`, while `{'y': 'y2'}` will add a column `y2` based
           on diff values calculated from `y`, leaving the original column `y`
           unchanged.
    :param periods: periods to shift for calculating difference.
    :param axis: 0 for row, 1 for column. default 0.
    :return: DataFrame with diffed columns
    :raises InvalidPostProcessingError: If the request in incorrect
    """
    df_diff = df[columns.keys()]
    unsigned_mask = [is_unsigned_dtype(dtype) for dtype in df_diff.dtypes]
    if any(unsigned_mask):
        df_diff = _with_axis_names(
            concat(
                [
                    signed_numeric_series(df_diff.iloc[:, idx])
                    if is_unsigned
                    else df_diff.iloc[:, idx]
                    for idx, is_unsigned in enumerate(unsigned_mask)
                ],
                axis=1,
            ),
            df_diff,
        )
    df_diff = df_diff.diff(periods=periods, axis=axis)
    if any(unsigned_mask):
        # Later steps such as contribution and resample skip object columns,
        # and expect float64 here, so unsigned-origin object/Int64 results
        # are coerced back exactly as before the shared conversion existed.
        # No infer_objects(): it can infer uint64 for a column mixing huge
        # positive and negative Python integers and wrap the negatives.
        changed = False
        coerced_cols = []
        for idx, is_unsigned in enumerate(unsigned_mask):
            series = df_diff.iloc[:, idx]
            if is_unsigned and (series.dtype == object or str(series.dtype) == "Int64"):
                coerced_cols.append(to_numeric(series).astype("float64"))
                changed = True
            else:
                coerced_cols.append(series)
        if changed:
            df_diff = _with_axis_names(concat(coerced_cols, axis=1), df_diff)
    return _with_axis_names(_append_columns(df, df_diff, columns), df)
