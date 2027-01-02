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

import pandas as pd
from flask_babel import gettext as _
from pandas import DataFrame, to_numeric
from pandas.api.types import is_object_dtype, is_unsigned_integer_dtype

from superset.constants import PandasPostprocessingCompare
from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import TIME_COMPARISON
from superset.utils.pandas_postprocessing.utils import validate_column_args


def _promote_unsigned(frame: DataFrame) -> DataFrame:
    """Cast unsigned columns to object so subtraction cannot wrap."""
    if not any(is_unsigned_integer_dtype(dtype) for dtype in frame.dtypes):
        return frame
    return pd.concat(
        [
            frame.iloc[:, idx].astype(object)
            if is_unsigned_integer_dtype(frame.iloc[:, idx].dtype)
            else frame.iloc[:, idx]
            for idx in range(len(frame.columns))
        ],
        axis=1,
    )


def _to_float_frame(frame: DataFrame) -> DataFrame:
    """Convert every column to float64, mapping missing values to NaN."""
    return pd.concat(
        [
            to_numeric(frame.iloc[:, idx]).astype("float64")
            for idx in range(len(frame.columns))
        ],
        axis=1,
    )


def _compare_frames(
    s_df: DataFrame,
    c_df: DataFrame,
    compare_type: PandasPostprocessingCompare,
    precision: Optional[int],
) -> DataFrame:
    """Compare one source/compare column pair, without unsigned wrapping."""
    # Subtracting in an unsigned dtype wraps a decline around the top of the
    # range instead of going negative, so promote unsigned columns to Python
    # integers first, as diff() does. Ratio needs no subtraction and division
    # already promotes, so it is left untouched.
    promote_unsigned = compare_type != PandasPostprocessingCompare.RAT and any(
        is_unsigned_integer_dtype(dtype)
        for frame in (s_df, c_df)
        for dtype in frame.dtypes
    )
    had_object_columns = any(
        is_object_dtype(dtype) for frame in (s_df, c_df) for dtype in frame.dtypes
    )
    if promote_unsigned:
        s_df = _promote_unsigned(s_df)
        c_df = _promote_unsigned(c_df)
    if compare_type == PandasPostprocessingCompare.DIFF:
        diff_df = s_df - c_df
        if promote_unsigned and not had_object_columns:
            # Keep the result numeric for later post-processing steps, which
            # skip object columns. Object inputs (for example Decimal
            # metrics) keep their exact arithmetic instead.
            diff_df = diff_df.infer_objects()
            diff_df = pd.concat(
                [
                    to_numeric(diff_df.iloc[:, idx]).astype("float64")
                    if is_object_dtype(diff_df.iloc[:, idx].dtype)
                    else diff_df.iloc[:, idx]
                    for idx in range(len(diff_df.columns))
                ],
                axis=1,
            )
        return diff_df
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
            return diff_df.round(precision)
        # compare_type == "ratio"
        return (s_df / c_df).astype(float).round(precision)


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
        df = pd.concat([df, diff_df], axis=1)

    if drop_original_columns:
        level = (
            0
            if isinstance(df.columns, pd.MultiIndex) and df.columns.nlevels > 1
            else None
        )
        df = df.drop(source_columns + compare_columns, axis=1, level=level)
    return df
