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

import math
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import (
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    localcontext,
    MAX_EMAX,
    MAX_PREC,
    MIN_EMIN,
    Overflow,
)
from typing import Any

import numpy as np
from flask_babel import gettext as _
from pandas import DataFrame, isna, MultiIndex, Series
from pandas.api.types import (
    infer_dtype,
    is_bool_dtype,
    is_numeric_dtype,
    is_object_dtype,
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


_DEC_ZERO = Decimal("0")
_DEC_NAN = Decimal("NaN")
_REDUCTION_DIGIT_GAP = 64
_BOUNDARY_PIVOT = MAX_EMAX // 2


@contextmanager
def _decimal_arithmetic_context() -> Iterator[Context]:
    """Run ``Decimal`` arithmetic with float-like zero-division semantics and
    the full supported ``Decimal`` exponent range so values outside float64
    bounds divide before converting to ``float64``.
    """
    with localcontext() as context:
        context.traps[DivisionByZero] = False
        context.traps[InvalidOperation] = False
        context.traps[Overflow] = True
        context.Emax = MAX_EMAX
        context.Emin = MIN_EMIN
        yield context


def _is_decimal_series(series: Series) -> bool:
    """Return whether an object-dtype Series holds any ``Decimal`` values."""
    return is_object_dtype(series.dtype) and any(
        isinstance(value, Decimal) for value in series
    )


def _has_decimal_values(df: DataFrame) -> bool:
    """Return whether any column in ``df`` holds ``Decimal`` objects."""
    return any(_is_decimal_series(df.iloc[:, pos]) for pos in range(df.shape[1]))


def _to_decimal(value: object) -> Decimal:
    """Convert numeric and missing scalars to ``Decimal`` for division."""
    # Check Decimal before pd.isna() because pandas raises InvalidOperation on sNaN.
    if isinstance(value, Decimal):
        return _DEC_NAN if value.is_nan() else value
    if value is None:
        return _DEC_NAN
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    if isna(value):
        return _DEC_NAN
    if isinstance(value, np.integer):
        return Decimal(int(value))
    if isinstance(value, np.floating):
        return Decimal(str(float(value)))
    return Decimal(str(value))


def _decimal_span(value: Decimal) -> tuple[int, int]:
    """Return inclusive base-10 digit bounds ``(lo, hi)`` of a finite Decimal."""
    exponent = value.as_tuple().exponent
    lo = exponent if isinstance(exponent, int) else 0
    return lo, value.adjusted()


def _sum_finite_decimals(
    finite: list[Decimal], ctx: Context, base_prec: int
) -> tuple[Decimal, list[Decimal]]:
    """Sum finite nonzero ``Decimal`` values in descending magnitude order.

    Sorting by ``adjusted()`` cancels opposing same-scale terms regardless of
    column order and keeps local addition precision proportional only to
    overlapping terms, stopping once remaining magnitudes sit more than 64+
    digits (plus list-length headroom) below the nonzero running total and
    returning any skipped tail terms for floating-point tie resolution.
    """
    ordered = sorted(finite, key=Decimal.adjusted, reverse=True)
    acc = ordered[0]
    acc_lo, acc_hi = _decimal_span(acc)
    cutoff_gap = _REDUCTION_DIGIT_GAP + max(16, len(str(len(ordered))))
    for idx, value in enumerate(ordered[1:], start=1):
        v_lo, v_hi = _decimal_span(value)
        if not acc.is_zero() and acc_hi - v_hi > cutoff_gap:
            return acc, ordered[idx:]
        if acc.is_zero():
            acc = value
            acc_lo, acc_hi = v_lo, v_hi
            continue
        ctx.prec = min(
            MAX_PREC,
            max(base_prec, max(acc_hi, v_hi) - min(acc_lo, v_lo) + 3),
        )
        acc = acc + value
        if acc.is_zero():
            acc_lo, acc_hi = 0, 0
        else:
            acc_lo, acc_hi = _decimal_span(acc)
    return acc, []


def _exact_mul_decimals(a: Decimal, b: Decimal, ctx: Context) -> Decimal:
    """Multiply two finite ``Decimal`` scalars without significand rounding."""
    ctx.prec = min(MAX_PREC, len(a.as_tuple().digits) + len(b.as_tuple().digits) + 2)
    return a * b


def _exact_sub_decimals(a: Decimal, b: Decimal, ctx: Context) -> Decimal:
    """Subtract two finite ``Decimal`` scalars without significand rounding."""
    if a.is_zero():
        return -b
    if b.is_zero():
        return a
    a_lo, a_hi = _decimal_span(a)
    b_lo, b_hi = _decimal_span(b)
    ctx.prec = min(MAX_PREC, max(28, max(a_hi, b_hi) - min(a_lo, b_lo) + 3))
    return a - b


def _midpoint_candidate(
    q_dec: Decimal,
    q_f: float,
    value: Decimal,
    acc: Decimal,
    ctx: Context,
) -> tuple[Decimal, float] | None:
    """Return ``(mid, neighbor)`` if ``value / acc`` sits near a float64 tie."""
    if not (value.is_finite() and acc.is_finite() and math.isfinite(q_f)):
        return None
    if value.is_zero() or acc.is_zero():
        return None
    q_f_dec = Decimal.from_float(q_f)
    if q_dec == q_f_dec and q_f != 0.0:
        return None
    if q_f == 0.0:
        sign_pos = (value > 0) == (acc > 0)
        neighbor = math.nextafter(0.0, 1.0 if sign_pos else -1.0)
    else:
        neighbor = math.nextafter(q_f, -math.inf if q_dec < q_f_dec else math.inf)
    if not math.isfinite(neighbor):
        return None
    neighbor_dec = Decimal.from_float(neighbor)
    ctx.prec = min(
        MAX_PREC,
        max(
            80,
            len(q_f_dec.as_tuple().digits) + len(neighbor_dec.as_tuple().digits) + 80,
        ),
    )
    mid = (q_f_dec + neighbor_dec) * Decimal("0.5")
    if q_dec.is_zero() or abs(q_dec.adjusted() - mid.adjusted()) > 2:
        return None
    if abs(q_dec - mid) > abs(mid) * Decimal("1e-50"):
        return None
    return mid, neighbor


def _reduce_residual_with_tail(
    res: Decimal,
    mid: Decimal,
    cur_tail: list[Decimal],
    ctx: Context,
    base_prec: int,
) -> Decimal:
    """Accumulate same-scale ``cur_tail`` terms against ``res = value - mid * acc``."""
    while cur_tail:
        rem, cur_tail = _sum_finite_decimals(cur_tail, ctx, base_prec)
        if rem.is_zero():
            break
        term_lo = mid.adjusted() + rem.adjusted()
        if not res.is_zero() and res.adjusted() - (term_lo + 1) > 2:
            break
        if res.is_zero() or term_lo - res.adjusted() > 2:
            if rem.adjusted() < MIN_EMIN + 2000:
                return Decimal("-1") if (mid > 0) == (rem > 0) else Decimal("1")
            return -_exact_mul_decimals(mid, rem, ctx)
        res = _exact_sub_decimals(res, _exact_mul_decimals(mid, rem, ctx), ctx)
    return res


def _refine_share_with_tail(
    value: Decimal,
    acc: Decimal,
    tail: list[Decimal],
    q_dec: Decimal,
    ctx: Context,
    base_prec: int,
    fallback_tail: list[Decimal] | None = None,
    fallback_shift: int = 0,
) -> float:
    """Resolve IEEE-754 half-ULP ties when ``_sum_finite_decimals`` skipped a tail."""
    q_f = float(q_dec)
    candidate = _midpoint_candidate(q_dec, q_f, value, acc, ctx)
    if candidate is None:
        return q_f
    mid, neighbor = candidate
    initial_res = _exact_sub_decimals(value, _exact_mul_decimals(mid, acc, ctx), ctx)
    res = _reduce_residual_with_tail(initial_res, mid, tail, ctx, base_prec)
    if fallback_tail and (res.is_zero() or res.adjusted() + fallback_shift <= MAX_EMAX):
        unscaled_res = (
            res.scaleb(fallback_shift) if not res.is_zero() and fallback_shift else res
        )
        res = _reduce_residual_with_tail(
            unscaled_res, mid, fallback_tail, ctx, base_prec
        )
    if res.is_zero():
        return q_f
    gt_mid = (res > 0) == (acc > 0)
    pick_neighbor = gt_mid if neighbor > q_f else not gt_mid
    return neighbor if pick_neighbor else q_f


def _divide_decimal_values(
    values: list[Decimal],
    total: Decimal,
    ctx: Context,
    divide_prec: int,
    base_prec: int = 28,
    tail: list[Decimal] | None = None,
    fallback_tail: list[Decimal] | None = None,
    fallback_shift: int = 0,
) -> list[float]:
    """Divide ``values`` by ``total`` using ``divide_prec`` digits before float cast."""
    if total.is_nan():
        return [float("nan")] * len(values)
    ctx.prec = divide_prec
    ctx.traps[Overflow] = False
    try:
        if not tail and not fallback_tail:
            return [float(value / total) for value in values]
        quotients = [value / total for value in values]
        tail_list = tail or []
        return [
            _refine_share_with_tail(
                value,
                total,
                tail_list,
                q_dec,
                ctx,
                base_prec,
                fallback_tail,
                fallback_shift,
            )
            for value, q_dec in zip(values, quotients, strict=True)
        ]
    finally:
        ctx.traps[Overflow] = True
        ctx.prec = divide_prec


def _decimal_shares_on_boundary_overflow(
    values: list[Decimal],
    finite: list[Decimal],
    ctx: Context,
    base_prec: int,
    divide_prec: int,
) -> list[float]:
    """Recover shares when finite summation near ``MAX_EMAX`` overflows.

    Only high-magnitude terms (``adjusted() >= MAX_EMAX // 2``) are scaled
    down, leaving tiny values (including ``1e{MIN_EMIN}``) untouched so they
    never underflow below ``Etiny`` if large terms cancel out.
    """
    high = [v for v in finite if v.adjusted() >= _BOUNDARY_PIVOT]
    rest = [v for v in finite if v.adjusted() < _BOUNDARY_PIVOT]
    shift = max(_REDUCTION_DIGIT_GAP, len(str(len(high))) + 16)
    high_shifted, high_tail = _sum_finite_decimals(
        [v.scaleb(-shift) for v in high], ctx, base_prec
    )
    if high_shifted.is_zero() or high_shifted.adjusted() + shift <= MAX_EMAX:
        tail_restored = [v.scaleb(shift) for v in high_tail]
        remaining = (
            [*tail_restored, *rest]
            if high_shifted.is_zero()
            else [high_shifted.scaleb(shift), *tail_restored, *rest]
        )
        total, tail = (
            _sum_finite_decimals(remaining, ctx, base_prec)
            if remaining
            else (_DEC_ZERO, [])
        )
        return _divide_decimal_values(
            values, total, ctx, divide_prec, base_prec=base_prec, tail=tail
        )

    high_indices = [
        idx
        for idx, value in enumerate(values)
        if not value.is_nan() and value.adjusted() >= _BOUNDARY_PIVOT
    ]
    high_scaled = [values[idx].scaleb(-shift) for idx in high_indices]
    high_shares = _divide_decimal_values(
        high_scaled,
        high_shifted,
        ctx,
        divide_prec,
        base_prec=base_prec,
        tail=high_tail,
        fallback_tail=rest,
        fallback_shift=shift,
    )
    shares = [
        float("nan")
        if value.is_nan()
        else (-0.0 if value.is_signed() != high_shifted.is_signed() else 0.0)
        for value in values
    ]
    for idx, share in zip(high_indices, high_shares, strict=True):
        shares[idx] = share
    return shares


def _decimal_shares(
    values: list[Decimal],
    ctx: Context,
    base_prec: int,
    total: Decimal | None = None,
) -> list[float]:
    """Compute ``float64`` contribution shares from ``Decimal`` values."""
    divide_prec = max(base_prec, _REDUCTION_DIGIT_GAP)
    if total is not None:
        return _divide_decimal_values(values, total, ctx, divide_prec)

    special: Decimal | None = None
    finite: list[Decimal] = []
    for value in values:
        if value.is_nan():
            continue
        if value.is_infinite():
            special = value if special is None else special + value
            if special.is_nan():
                return [float("nan")] * len(values)
        elif not value.is_zero():
            finite.append(value)

    if special is not None:
        return _divide_decimal_values(values, special, ctx, divide_prec)
    if not finite:
        return _divide_decimal_values(values, _DEC_ZERO, ctx, divide_prec)

    try:
        computed_total, tail = _sum_finite_decimals(finite, ctx, base_prec)
    except Overflow:
        return _decimal_shares_on_boundary_overflow(
            values, finite, ctx, base_prec, divide_prec
        )
    return _divide_decimal_values(
        values, computed_total, ctx, divide_prec, base_prec=base_prec, tail=tail
    )


def _coerce_object_columns_numeric(df: DataFrame) -> DataFrame:
    """Cast non-``Decimal`` object columns (such as all-null ``"empty"``
    columns) to ``float64``.

    Under pandas 3, ``fillna(0)`` on an all-null object column produces plain
    Python ``0`` ints that raise ``ZeroDivisionError`` on ``0 / 0`` instead of
    ``nan``. Columns carrying ``Decimal`` values stay as ``Decimal`` objects
    until division so exponents outside IEEE-754 float64 bounds do not overflow
    or underflow before the contribution share is computed.
    """
    non_decimal_object_cols = list(
        dict.fromkeys(
            col
            for pos, col in enumerate(df.columns)
            if is_object_dtype(df.dtypes.iloc[pos])
            and not _is_decimal_series(df.iloc[:, pos])
        )
    )
    if non_decimal_object_cols:
        # Normalize pd.NA / None to np.nan first because astype(float) raises
        # TypeError on pandas.NA when row-mode inputs have not been fillna(0)'d.
        selected = df[non_decimal_object_cols]
        df[non_decimal_object_cols] = selected.where(selected.notna(), np.nan).astype(
            float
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
    if window_row_limit is not None and not contribution_totals:
        # Dividing by the page's own rows would give shares of the page.
        raise InvalidPostProcessingError(
            _(
                "Percentages over the row limit need the totals of the first "
                "%(row_limit)s rows, and none were computed.",
                row_limit=window_row_limit,
            )
        )
    contribution_df = df.copy()
    arithmetic_df = _select_arithmetic_columns(contribution_df)
    # verify column selections
    if columns:
        columns = _resolve_columns(columns, arithmetic_df.columns.tolist())
    actual_columns = columns or arithmetic_df.columns

    rename_columns = rename_columns or actual_columns
    if len(rename_columns) != len(actual_columns):
        raise InvalidPostProcessingError(
            _(
                "`rename_columns` must have the same length as `columns` + `time_shift_columns`."  # noqa: E501
            )
        )
    # limit to selected columns
    selected_df_view = arithmetic_df[actual_columns]

    if orientation == PostProcessingContributionOrientation.COLUMN:
        _calculate_column_contribution(
            contribution_df, selected_df_view, rename_columns, contribution_totals
        )
        return contribution_df

    result = get_column_groups(selected_df_view, time_shifts, rename_columns)
    calculate_row_contribution(
        contribution_df, result["non_time_shift"][0], result["non_time_shift"][1]
    )
    for time_shift in result["time_shifts"].items():
        calculate_row_contribution(contribution_df, time_shift[1][0], time_shift[1][1])
    return contribution_df


def _divide_decimal_series(series: Series, total: Any = None) -> Series:
    """Divide a Decimal-bearing Series by ``total`` (or its own sum) in ``Decimal``
    arithmetic and return ``float64`` shares.
    """
    dec_values = list(map(_to_decimal, series.tolist()))
    with _decimal_arithmetic_context() as context:
        base_prec = max(context.prec, 28)
        divisor = _to_decimal(total) if total is not None else None
        shares = _decimal_shares(dec_values, context, base_prec, total=divisor)
        return Series(shares, index=series.index, dtype=float)


def _calculate_column_contribution(
    contribution_df: DataFrame,
    selected_df_view: DataFrame,
    rename_columns: Any,
    contribution_totals: dict[str, float] | None,
) -> None:
    """Compute column-wise contributions and assign them into ``contribution_df``."""
    # Filled out of place: the selection is a slice of `contribution_df`, and
    # an in-place fill on a slice warns under pandas 2 and is dropped outright
    # under copy-on-write.
    with _decimal_arithmetic_context():
        numeric_df_view = _coerce_object_columns_numeric(selected_df_view.fillna(0))

    if contribution_totals:
        for i, col in enumerate(numeric_df_view.columns):
            total = contribution_totals.get(col)
            rename_col = rename_columns[i]
            col_series = numeric_df_view.iloc[:, i]
            if total is None or total == 0:
                contribution_df[rename_col] = 0
            elif _is_decimal_series(col_series):
                contribution_df[rename_col] = _divide_decimal_series(col_series, total)
            else:
                contribution_df[rename_col] = col_series / _align_total(
                    total, col_series
                )
        return

    decimal_positions: list[int] = []
    numeric_positions: list[int] = []
    for i in range(numeric_df_view.shape[1]):
        if _is_decimal_series(numeric_df_view.iloc[:, i]):
            decimal_positions.append(i)
        else:
            numeric_positions.append(i)
    for i in decimal_positions:
        contribution_df[rename_columns[i]] = _divide_decimal_series(
            numeric_df_view.iloc[:, i]
        )
    if numeric_positions:
        sub = numeric_df_view.iloc[:, numeric_positions]
        sub_rename = [rename_columns[i] for i in numeric_positions]
        contribution_df[sub_rename] = sub / sub.values.sum(axis=0, keepdims=True)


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
    df: DataFrame, columns: list[str], rename_columns: list[str]
) -> None:
    """
    Calculate the contribution of each column to the row total and update the DataFrame.

    This function calculates the contribution of each selected column to the total of the row,
    and updates the DataFrame with these contribution percentages in place of the original values.

    :param df: The DataFrame to calculate contributions for.
    :param columns: A list of column names to calculate contributions for.
    :param rename_columns: A list of new column names for the contribution columns.
    """  # noqa: E501
    selected = df.loc[:, columns].copy()
    if _has_decimal_values(selected):
        dec_columns = [
            list(map(_to_decimal, selected.iloc[:, pos].tolist()))
            for pos in range(selected.shape[1])
        ]
        with _decimal_arithmetic_context() as context:
            base_prec = max(context.prec, 28)
            share_rows = [
                _decimal_shares(list(row), context, base_prec)
                for row in zip(*dec_columns, strict=True)
            ]
        df[rename_columns] = np.asarray(share_rows, dtype=np.float64)
        return

    values = _coerce_object_columns_numeric(selected)

    # calculate the row sum considering only the selected columns
    row_sum_except_selected = values.sum(axis=1)

    # update the dataframe cells with the row contribution percentage
    df[rename_columns] = values.div(row_sum_except_selected, axis=0)
