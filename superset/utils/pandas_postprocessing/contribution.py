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

from decimal import Decimal
from typing import Any

import numpy as np
from flask_babel import gettext as _
from pandas import DataFrame, MultiIndex, Series
from pandas.api.types import (
    infer_dtype,
    is_bool_dtype,
    is_integer_dtype,
    is_numeric_dtype,
)

from superset.exceptions import InvalidPostProcessingError
from superset.utils.core import PostProcessingContributionOrientation, TIME_COMPARISON
from superset.utils.pandas_postprocessing.utils import validate_column_args

# Inferred value types of an object-dtype column that the contribution
# arithmetic can consume. `decimal` covers columns holding `decimal.Decimal`
# (how drivers such as psycopg2 return NUMERIC/DECIMAL metrics); `empty`
# covers an all-null column, which contributes nothing but is harmless once
# the nulls are filled with zeros.
_ARITHMETIC_OBJECT_DTYPES = frozenset({"decimal", "empty"})


def _select_arithmetic_columns(df: DataFrame) -> DataFrame:
    """
    Select the columns whose values the contribution arithmetic can divide.

    Numeric dtypes qualify directly. `decimal.Decimal` values -- how drivers
    such as psycopg2 hand back NUMERIC/DECIMAL metrics -- live in an
    object-dtype column, which ``select_dtypes`` cannot address: handing it
    ``Decimal`` resolves to plain ``object`` and so selects every string,
    dict and list column as well, leaving the division below to raise
    ``TypeError`` on any result set that carries a non-numeric column. The
    inferred value type separates Decimal columns from those, so the
    remaining object columns are classified that way instead.

    :param df: DataFrame to select columns from.
    :return: Subset of `df` holding only the columns safe to divide.
    """

    # Booleans are excluded because ``is_numeric_dtype`` accepts them while
    # ``select_dtypes(include=["number"])`` does not, and dividing them was
    # never part of the calculation. Columns are addressed by position rather
    # than by label so that duplicate labels stay distinguishable.
    def is_arithmetic(position: int, dtype: Any) -> bool:
        if is_numeric_dtype(dtype) and not is_bool_dtype(dtype):
            return True
        return infer_dtype(df.iloc[:, position], skipna=True) in (
            _ARITHMETIC_OBJECT_DTYPES
        )

    return df.iloc[
        :, [is_arithmetic(position, dtype) for position, dtype in enumerate(df.dtypes)]
    ]


def _coerce_object_columns_numeric(df: DataFrame) -> DataFrame:
    """Cast the "decimal"/"empty" object columns ``_select_arithmetic_columns``
    lets through to a numeric dtype.

    They don't get silently upcast to one by ``fillna()`` the way pandas <3
    used to; left as object, a 0/0 cell divides as plain Python ints (or
    ``Decimal`` values) and raises ``ZeroDivisionError`` or
    ``decimal.InvalidOperation`` instead of producing float ``nan``.
    """
    object_cols = df.select_dtypes(include="object").columns
    if len(object_cols):
        # Replace pd.NA/None with NaN before casting because ROW mode does not
        # fillna(0) and astype(float) raises TypeError on pandas.NA.
        df[object_cols] = (
            df[object_cols].where(df[object_cols].notna(), float("nan")).astype(float)
        )
    return df


def _align_total(total: Any, column: Series) -> Any:
    """
    Match a supplied contribution total to the column it divides.

    Totals come from a separate query and can stay ``Decimal`` while the
    column was converted to a numeric dtype; ``float`` and ``Decimal`` don't
    divide, so such a total is converted to ``float``.

    :param total: Total for the column, as supplied by the totals query.
    :param column: Column the total divides.
    :return: The total, converted to ``float`` when needed.
    """
    if isinstance(total, Decimal) and is_numeric_dtype(column.dtype):
        return float(total)
    return total


def _resolve_columns(columns: list[str], numeric_columns: list[Any]) -> list[Any]:
    """
    Resolve the requested columns against the numeric columns of the frame.

    After a pivot with dimensions the columns are tuples whose first element is
    the metric, so a bare metric label selects every pivoted column of that
    metric.

    :param columns: Requested column labels.
    :param numeric_columns: Numeric columns available in the frame.
    :return: The matching columns of the frame.
    """
    resolved: list[Any] = []
    for col in columns:
        matches: list[Any]
        if col in numeric_columns:
            matches = [col]
        else:
            matches = [
                numeric_col
                for numeric_col in numeric_columns
                if isinstance(numeric_col, tuple) and numeric_col[0] == col
            ]
        if not matches:
            raise InvalidPostProcessingError(
                _(
                    'Column "%(column)s" is not numeric or does not '
                    "exists in the query results.",
                    column=col,
                )
            )
        resolved.extend(matches)
    return resolved


@validate_column_args("columns")
def contribution(
    df: DataFrame,
    orientation: (
        PostProcessingContributionOrientation | None
    ) = PostProcessingContributionOrientation.COLUMN,
    columns: list[str] | None = None,
    time_shifts: list[str] | None = None,
    rename_columns: list[str] | None = None,
    contribution_totals: dict[str, float] | None = None,
    window_row_limit: int | None = None,
) -> DataFrame:
    """
    Calculate cell contribution to row/column total for numeric columns.
    Non-numeric columns will be kept untouched.

    If `columns` are specified, only calculate contributions on selected columns.

    Contribution for time shift columns will be calculated separately.

    :param df: DataFrame containing all-numeric data (temporal column ignored)
    :param columns: Columns to calculate values from.
    :param time_shifts: The applied time shifts.
    :param rename_columns: The new labels for the calculated contribution columns.
                           The original columns will not be removed.
    :param orientation: calculate by dividing cell with row/column total
    :param contribution_totals: Column totals to divide by instead of the sums
                                of ``df``.
    :param window_row_limit: Set when ``df`` is one page of a result limited to
                             this many rows: the shares are of that whole
                             window, so ``contribution_totals`` (the window's
                             sums) are required. Part of the cache key.
    :return: DataFrame with contributions.
    """
    if window_row_limit is not None and contribution_totals is None:
        # Dividing by the page's own rows would give shares of the page.
        raise InvalidPostProcessingError(
            _(
                "Percentages over the row limit need the totals of the first "
                "%(row_limit)s rows, and none were computed.",
                row_limit=window_row_limit,
            )
        )
    contribution_df = df.copy()
    # Coerce object columns on a copy before COLUMN fills NaNs with 0, so ROW
    # reuses the same coerced numeric frame while keeping NaN cells (and
    # modifying the selection does not warn under pandas 2 or copy-on-write).
    numeric_df = _coerce_object_columns_numeric(
        _select_arithmetic_columns(contribution_df).copy()
    )
    # verify column selections
    if columns:
        columns = _resolve_columns(columns, numeric_df.columns.tolist())
    actual_columns = columns or numeric_df.columns

    rename_columns = rename_columns or actual_columns
    if len(rename_columns) != len(actual_columns):
        raise InvalidPostProcessingError(
            _(
                "`rename_columns` must have the same length as `columns` + `time_shift_columns`."  # noqa: E501
            )
        )
    # limit to selected columns
    numeric_df_view = numeric_df[actual_columns]

    if orientation == PostProcessingContributionOrientation.COLUMN:
        # Filled out of place: `numeric_df_view` is a slice of `numeric_df`.
        numeric_df_view = numeric_df_view.fillna(0)
        if contribution_totals or window_row_limit is not None:
            for i, col in enumerate(numeric_df_view.columns):
                total = (contribution_totals or {}).get(col)
                rename_col = rename_columns[i]
                if total is None and window_row_limit is not None:
                    # The window's totals left the column out as not numeric.
                    raise InvalidPostProcessingError(
                        _(
                            "Cannot compute percentages over the row limit: "
                            "%(column)s is not numeric.",
                            column=col,
                        )
                    )
                if total is None or total == 0:
                    contribution_df[rename_col] = 0
                else:
                    contribution_df[rename_col] = numeric_df_view[col] / _align_total(
                        total, numeric_df_view[col]
                    )
        else:
            # Sum integers exactly before converting totals for division.
            values = numeric_df_view.values
            totals = values.sum(
                axis=0,
                keepdims=True,
                dtype=object if np.issubdtype(values.dtype, np.integer) else None,
            ).astype(np.result_type(values.dtype, np.float64))
            numeric_df_view = numeric_df_view / totals
            contribution_df[rename_columns] = numeric_df_view
        return contribution_df

    result = get_column_groups(numeric_df_view, time_shifts, rename_columns)
    calculate_row_contribution(
        contribution_df,
        result["non_time_shift"][0],
        result["non_time_shift"][1],
        values_df=numeric_df_view,
    )
    for time_shift in result["time_shifts"].items():
        calculate_row_contribution(
            contribution_df,
            time_shift[1][0],
            time_shift[1][1],
            values_df=numeric_df_view,
        )
    return contribution_df


def get_column_groups(
    df: DataFrame, time_shifts: list[str] | None, rename_columns: list[str]
) -> dict[str, Any]:
    """
    Group columns based on whether they have a time shift.

    :param df: DataFrame to group columns from
    :param time_shifts: List of time shifts to group by
    :param rename_columns: List of new column names
    :return: Dictionary with two keys: 'non_time_shift' and 'time_shifts'. 'non_time_shift'
    maps to a tuple of original and renamed columns without a time shift. 'time_shifts' maps
    to a dictionary where each key is a time shift and each value is a tuple of original and
    renamed columns with that time shift.
    """  # noqa: E501
    result: dict[str, Any] = {
        "non_time_shift": ([], []),  # take the form of ([A, B, C], [X, Y, Z])
        "time_shifts": {},  # take the form of {A: ([X], [Y]), B: ([Z], [W])}
    }
    for i, col in enumerate(df.columns):
        col_0 = col[0] if isinstance(df.columns, MultiIndex) else col
        time_shift = None
        if time_shifts and isinstance(col_0, str):
            for ts in time_shifts:
                if col_0.endswith(TIME_COMPARISON + ts):
                    time_shift = ts
                    break
        if time_shift is not None:
            if time_shift not in result["time_shifts"]:
                result["time_shifts"][time_shift] = ([], [])
            result["time_shifts"][time_shift][0].append(col)
            result["time_shifts"][time_shift][1].append(rename_columns[i])
        else:
            result["non_time_shift"][0].append(col)
            result["non_time_shift"][1].append(rename_columns[i])
    return result


def calculate_row_contribution(
    df: DataFrame,
    columns: list[str],
    rename_columns: list[str],
    values_df: DataFrame | None = None,
) -> None:
    """
    Calculate the contribution of each column to the row total and update the DataFrame.

    This function calculates the contribution of each selected column to the total of the row,
    and updates the DataFrame with these contribution percentages in place of the original values.

    :param df: The DataFrame to calculate contributions for.
    :param columns: A list of column names to calculate contributions for.
    :param rename_columns: A list of new column names for the contribution columns.
    :param values_df: Optional coerced DataFrame used to read values without mutating ``df``.
    """  # noqa: E501
    source = (
        values_df.loc[:, columns]
        if values_df is not None
        else _coerce_object_columns_numeric(df.loc[:, columns].copy())
    )

    # calculate the row sum considering only the selected columns
    row_sum_except_selected = (
        source.astype(object).sum(axis=1).astype(float)
        if all(is_integer_dtype(dtype) for dtype in source.dtypes)
        else source.sum(axis=1)
    )

    # update the dataframe cells with the row contribution percentage
    df[rename_columns] = source.div(row_sum_except_selected, axis=0)
