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
from decimal import DivisionByZero, InvalidOperation, localcontext
from typing import Optional

import numpy as np
import pandas as pd
from flask_babel import gettext as _
from pandas import DataFrame, Series, to_numeric
from pandas.api.types import is_object_dtype

from superset.constants import PandasPostprocessingCompare
from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import TIME_COMPARISON
from superset.utils.pandas_postprocessing.utils import (
    _with_axis_names,
    is_numeric_dtype,
    is_unsigned_dtype,
    signed_numeric_series,
    validate_column_args,
)


def _signed_frame(frame: DataFrame) -> DataFrame:
    """Convert unsigned columns so subtraction cannot wrap (see utils)."""
    if not any(is_unsigned_dtype(dtype) for dtype in frame.dtypes):
        return frame
    return _with_axis_names(
        pd.concat(
            [
                signed_numeric_series(frame.iloc[:, idx])
                if is_unsigned_dtype(frame.iloc[:, idx].dtype)
                else frame.iloc[:, idx]
                for idx in range(len(frame.columns))
            ],
            axis=1,
        ),
        frame,
    )


def _to_float_frame(frame: DataFrame) -> DataFrame:
    """Convert every column to float64, mapping missing values to NaN."""
    return _with_axis_names(
        pd.concat(
            [
                to_numeric(frame.iloc[:, idx]).astype("float64")
                for idx in range(len(frame.columns))
            ],
            axis=1,
        ),
        frame,
    )


def _numeric_result_series(series: Series) -> Series:
    """
    Bring a difference column back to a numeric dtype.

    Later post-processing steps skip object columns, so exact Python-integer
    results are converted: ``Int64`` when a ``pd.NA`` is present and every
    value fits (keeping the missing marker instead of turning it into NaN),
    otherwise float64, which can round above 2**53 as on the signed path.
    """
    if is_numeric_dtype(series.dtype):
        return series
    # Range-check explicitly instead of infer_objects(), which would happily
    # infer uint64 for a column mixing huge positive and negative Python
    # integers and wrap the negative values.
    present = series.dropna()
    has_missing = len(present) < len(series)
    if present.empty or (
        present.min() >= np.iinfo(np.int64).min
        and present.max() <= np.iinfo(np.int64).max
    ):
        return series.astype("Int64" if has_missing else "int64")
    if (
        not has_missing
        and present.min() >= 0
        and present.max() <= np.iinfo(np.uint64).max
    ):
        return series.astype("uint64")
    return to_numeric(series).astype("float64")


def _compare_frames(
    s_df: DataFrame,
    c_df: DataFrame,
    compare_type: PandasPostprocessingCompare,
    precision: Optional[int],
) -> DataFrame:
    """Compare one source/compare column pair, without unsigned wrapping."""
    # Subtracting in an unsigned dtype wraps a decline around the top of the
    # range instead of going negative, so convert unsigned columns through
    # the shared signed conversion first, as diff() does. Ratio needs no
    # subtraction and division already promotes, so it is left untouched.
    promote_unsigned = compare_type != PandasPostprocessingCompare.RAT and any(
        is_unsigned_dtype(dtype) for frame in (s_df, c_df) for dtype in frame.dtypes
    )
    had_object_columns = any(
        is_object_dtype(dtype) for frame in (s_df, c_df) for dtype in frame.dtypes
    )
    if promote_unsigned:
        s_df = _signed_frame(s_df)
        c_df = _signed_frame(c_df)
    if compare_type == PandasPostprocessingCompare.DIFF:
        diff_df = s_df - c_df
        if promote_unsigned and not had_object_columns:
            # Keep the result numeric for later post-processing steps, which
            # skip object columns. Object inputs (for example Decimal
            # metrics) keep their exact arithmetic instead.
            diff_df = _with_axis_names(
                pd.concat(
                    [
                        _numeric_result_series(diff_df.iloc[:, idx])
                        for idx in range(len(diff_df.columns))
                    ],
                    axis=1,
                ),
                s_df,
            )
        return _with_axis_names(diff_df, s_df)
    # Match float zero-division results while preserving Decimal arithmetic.
    with localcontext() as context:
        context.traps[DivisionByZero] = False
        context.traps[InvalidOperation] = False
        if compare_type == PandasPostprocessingCompare.PCT:
            base = c_df.map(abs, na_action="ignore")
            if promote_unsigned:
                # Divide as floats, as the signed path does: promoted Python
                # integers raise on a zero base instead of giving inf/NaN,
                # and pd.NA must become NaN. The subtraction stays exact;
                # only the percentage (a rounded float) is converted.
                diff_df = _to_float_frame(s_df - c_df) / _to_float_frame(base)
            else:
                diff_df = ((s_df - c_df) / base).astype(float)
            return _with_axis_names(diff_df.round(precision), s_df)
        # compare_type == "ratio"
        return _with_axis_names((s_df / c_df).astype(float).round(precision), s_df)


@validate_column_args("source_columns", "compare_columns")
def compare(  # pylint: disable=too-many-arguments
    df: DataFrame,
    source_columns: list[str],
    compare_columns: list[str],
    compare_type: PandasPostprocessingCompare,
    drop_original_columns: Optional[bool] = False,
    precision: Optional[int] = 4,
) -> DataFrame:
    """
    Calculate column-by-column changing for select columns.

    :param df: DataFrame on which the compare will be based.
    :param source_columns: Main query columns
    :param compare_columns: Columns being compared
    :param compare_type: Type of compare. Choice of `absolute`, `percentage` or `ratio`
    :param drop_original_columns: Whether to remove the source columns and
           compare columns.
    :param precision: Round a change rate to a variable number of decimal places.
    :return: DataFrame with compared columns.
    :raises InvalidPostProcessingError: If the request in incorrect.
    """
    if len(source_columns) != len(compare_columns):
        raise InvalidPostProcessingError(
            _("`compare_columns` must have the same length as `source_columns`.")
        )
    if compare_type not in tuple(PandasPostprocessingCompare):
        raise InvalidPostProcessingError(
            _("`compare_type` must be `difference`, `percentage` or `ratio`")
        )
    if len(source_columns) == 0:
        return df

    for s_col, c_col in zip(source_columns, compare_columns, strict=False):
        s_df = df.loc[:, [s_col]]
        s_df.rename(columns={s_col: "__intermediate"}, inplace=True)
        c_df = df.loc[:, [c_col]]
        c_df.rename(columns={c_col: "__intermediate"}, inplace=True)
        diff_df = _compare_frames(s_df, c_df, compare_type, precision)

        diff_df.rename(
            columns={
                "__intermediate": TIME_COMPARISON.join([compare_type, s_col, c_col])
            },
            inplace=True,
        )
        # Concatenating drops MultiIndex level names; keep the caller's.
        df = _with_axis_names(pd.concat([df, diff_df], axis=1), df)

    if drop_original_columns:
        level = (
            0
            if isinstance(df.columns, pd.MultiIndex) and df.columns.nlevels > 1
            else None
        )
        df = df.drop(source_columns + compare_columns, axis=1, level=level)
    return df
