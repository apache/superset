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
from collections import Counter
from collections.abc import Callable, Sequence
from functools import partial, wraps
from typing import Any

import numpy as np
import pandas as pd
from flask_babel import gettext as _
from pandas import DataFrame, NamedAgg, Series
from pandas.api.types import is_numeric_dtype, is_unsigned_integer_dtype

from superset.constants import TimeGrain
from superset.exceptions import InvalidPostProcessingError

NUMPY_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "average": np.average,
    "argmin": np.argmin,
    "argmax": np.argmax,
    "count": np.ma.count,
    "count_nonzero": np.count_nonzero,
    "cumsum": np.cumsum,
    "cumprod": np.cumprod,
    "max": np.max,
    "mean": np.mean,
    "median": np.median,
    "nansum": np.nansum,
    "nanmin": np.nanmin,
    "nanmax": np.nanmax,
    "nanmean": np.nanmean,
    "nanmedian": np.nanmedian,
    "nanpercentile": np.nanpercentile,
    "min": np.min,
    "percentile": np.percentile,
    "prod": np.prod,
    "product": np.prod,
    "std": np.std,
    "sum": np.sum,
    "var": np.var,
}

# Operators that pandas GroupBy.agg accepts as string names. Passing the string
# avoids a FutureWarning raised when pandas receives a numpy callable it internally
# maps to its own method (e.g. np.mean → SeriesGroupBy.mean). Only operators whose
# pandas and numpy results agree belong here: "std" and "var" are excluded because
# pandas defaults to ddof=1 (sample statistics, NaN for a single observation) while
# np.std/np.var default to ddof=0, and "count" is excluded because pandas excludes
# NaN where np.ma.count includes it.
_PANDAS_STRING_AGGREGATORS: frozenset[str] = frozenset(
    {"max", "mean", "median", "min", "prod", "sum"}
)

# Reverse lookup from the numpy callables above to their pandas string name, so a
# bare callable operator (e.g. np.median) can be swapped for the string form before
# reaching GroupBy.agg and avoid the same FutureWarning.
_STRING_AGGREGATOR_BY_CALLABLE: dict[Callable[..., Any], str] = {
    func: name
    for name, func in NUMPY_FUNCTIONS.items()
    if name in _PANDAS_STRING_AGGREGATORS
}

# The rolling types `rolling` accepts. Every entry reduces each column
# independently to one value per row, which is what the source-to-target
# column mapping can express. The pairwise reductions pandas also offers
# (`corr`, `cov`) return a frame indexed by (row, column) pairs instead, so
# they cannot be appended column-wise and are not accepted.
ALLOWLIST_ROLLING_FUNCTIONS = (
    "count",
    "kurt",
    "max",
    "mean",
    "median",
    "min",
    "std",
    "skew",
    "sum",
    "var",
    "quantile",
)

ALLOWLIST_CUMULATIVE_FUNCTIONS = (
    "cummax",
    "cummin",
    "cumprod",
    "cumsum",
)

# Month, quarter and year buckets are truncated to the start of the period, so
# forecasts use start-anchored frequencies. History labelled just ahead of the
# next period start keeps its offset from each following period start; any other
# history steps whole calendar months and keeps its day of the month (see
# `prophet._future_dates`). P1W is truncated to Monday by some engines and to
# Sunday by others, so it steps a fixed seven days from whatever weekday the
# history is aligned to.
PROPHET_TIME_GRAIN_MAP: dict[str, str] = {
    TimeGrain.SECOND: "s",
    TimeGrain.FIVE_SECONDS: "5s",
    TimeGrain.THIRTY_SECONDS: "30s",
    TimeGrain.MINUTE: "min",
    TimeGrain.FIVE_MINUTES: "5min",
    TimeGrain.TEN_MINUTES: "10min",
    TimeGrain.FIFTEEN_MINUTES: "15min",
    TimeGrain.THIRTY_MINUTES: "30min",
    # An alternate ISO-8601 spelling of THIRTY_MINUTES that a number of engine
    # specs expose instead; the two denote the same interval.
    TimeGrain.HALF_HOUR: "30min",
    TimeGrain.HOUR: "h",
    TimeGrain.SIX_HOURS: "6h",
    TimeGrain.DAY: "D",
    TimeGrain.WEEK: "7D",
    TimeGrain.MONTH: "MS",
    TimeGrain.QUARTER: "QS",
    # An alternate ISO-8601 spelling of QUARTER, as with HALF_HOUR above.
    TimeGrain.QUARTER_YEAR: "QS",
    TimeGrain.YEAR: "YS",
    TimeGrain.WEEK_STARTING_SUNDAY: "W-SUN",
    TimeGrain.WEEK_STARTING_MONDAY: "W-MON",
    TimeGrain.WEEK_ENDING_SATURDAY: "W-SAT",
    TimeGrain.WEEK_ENDING_SUNDAY: "W-SUN",
}

RESAMPLE_METHOD = ("asfreq", "bfill", "ffill", "linear", "median", "mean", "sum")

FLAT_COLUMN_SEPARATOR = ", "


def _is_multi_index_on_columns(df: DataFrame) -> bool:
    return isinstance(df.columns, pd.MultiIndex)


def is_unsigned_dtype(dtype: Any) -> bool:
    """Whether a dtype (or array-like) holds unsigned integers."""
    return is_unsigned_integer_dtype(dtype)


def signed_numeric_series(series: Series) -> Series:
    """
    Return an unsigned series in a dtype that can hold negative results.

    Subtracting in an unsigned dtype wraps a decline around the top of the
    range instead of going negative, so ``compare`` and ``diff`` both convert
    through here and cannot drift apart. Values that fit in a signed 64-bit
    integer become ``int64`` (``Int64`` for nullable dtypes, keeping
    ``pd.NA``); larger values become Python integers, which stay exact above
    ``np.iinfo(np.int64).max`` where a plain ``astype("Int64")`` would wrap.
    Non-unsigned series are returned unchanged.
    """
    if not is_numeric_dtype(series.dtype) or not is_unsigned_dtype(series.dtype):
        return series
    present = series.dropna()
    if present.empty or present.max() <= np.iinfo(np.int64).max:
        return series.astype("int64" if isinstance(series.dtype, np.dtype) else "Int64")
    return series.astype(object)


def _with_axis_names(result: DataFrame, source: DataFrame) -> DataFrame:
    """
    Restore the index/column level names of ``source`` onto ``result``.

    Rebuilding a frame column by column (``pd.concat`` of series) keeps the
    labels but drops MultiIndex level names, turning e.g. ``["region",
    "day"]`` into ``[None, None]``.
    """
    if result.index.nlevels == source.index.nlevels:
        result.index.names = source.index.names
    if result.columns.nlevels == source.columns.nlevels:
        result.columns.names = source.columns.names
    return result


def scalar_to_sequence(val: Any) -> Sequence[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return [val]
    return val


def validate_column_args(*argnames: str) -> Callable[..., Any]:
    def wrapper(func: Callable[..., Any]) -> Callable[..., Any]:
        # `wraps` keeps `func` reachable through `__wrapped__`, so that
        # `inspect.signature` reports the parameters of the decorated operation
        # rather than the `(df, **options)` of this wrapper.
        @wraps(func)
        def wrapped(df: DataFrame, **options: Any) -> Any:
            if _is_multi_index_on_columns(df):
                # MultiIndex column validate first level
                columns = df.columns.get_level_values(0)
            else:
                columns = df.columns.tolist()
            for name in argnames:
                if name in options and not all(
                    elem in columns for elem in scalar_to_sequence(options.get(name))
                ):
                    raise InvalidPostProcessingError(
                        _("Referenced columns not available in DataFrame.")
                    )
            return func(df, **options)

        return wrapped

    return wrapper


def _get_aggregate_funcs(
    df: DataFrame,
    aggregates: dict[str, dict[str, Any]],
) -> dict[str, NamedAgg]:
    """
    Converts a set of aggregate config objects into functions that pandas can use as
    aggregators. Currently only numpy aggregators are supported.

    :param df: DataFrame on which to perform aggregate operation.
    :param aggregates: Mapping from column name to aggregate config.
    :return: Mapping from metric name to function that takes a single input argument.
    """
    agg_funcs: dict[str, NamedAgg] = {}
    for name, agg_obj in aggregates.items():
        column = agg_obj.get("column", name)
        if column not in df:
            raise InvalidPostProcessingError(
                _(
                    "Column referenced by aggregate is undefined: %(column)s",
                    column=column,
                )
            )
        if "operator" not in agg_obj:
            raise InvalidPostProcessingError(
                _(
                    "Operator undefined for aggregator: %(name)s",
                    name=name,
                )
            )
        operator = agg_obj["operator"]
        if callable(operator):
            # A bare numpy callable (e.g. np.median) that pandas maps to its own
            # GroupBy method triggers a FutureWarning; use the string name instead.
            aggfunc: str | Callable[..., Any] = _STRING_AGGREGATOR_BY_CALLABLE.get(
                operator, operator
            )
        else:
            func = NUMPY_FUNCTIONS.get(operator)
            if not func:
                raise InvalidPostProcessingError(
                    _(
                        "Invalid numpy function: %(operator)s",
                        operator=operator,
                    )
                )
            options = agg_obj.get("options", {})
            if not options and operator in _PANDAS_STRING_AGGREGATORS:
                aggfunc = operator
            else:
                aggfunc = partial(func, **options)
        agg_funcs[name] = NamedAgg(column=column, aggfunc=aggfunc)

    return agg_funcs


def _append_columns(
    base_df: DataFrame, append_df: DataFrame, columns: dict[str, str]
) -> DataFrame:
    """
    Function for adding columns from one DataFrame to another DataFrame. Calls the
    assign method, which overwrites the original column in `base_df` if the column
    already exists, and appends the column if the name is not defined.

    A mapping may do both at once, so the two halves are handled separately.
    An entry is appended only when its target names a column the result does not
    already have, which means the target differs from the source *and* is not
    already in `base_df`. Everything else is written in place. Treating a mixed
    mapping as a whole would append the column that was meant to be overwritten,
    leaving a duplicate label behind.

    Both parts of that condition are needed. `{'y': 'z'}` against a frame that
    already has a `z` renames onto an existing label, so appending it duplicates
    `z`. `{'latitude': 'latitude'}` names a target that is not in `base_df` at
    all, which `geodetic_parse` does whenever the caller keeps the default
    column name, and that must keep being written in place: appending it would
    concatenate, and `pd.concat` unions the index rather than aligning to
    `base_df`, so an `append_df` that does not share `base_df`'s index would
    change the row count.

    Note that! this is a memory-intensive operation.

    :param base_df: DataFrame which to use as the base
    :param append_df: DataFrame from which to select data.
    :param columns: columns on which to append, mapping source column to
           target column. For instance, `{'y': 'y'}` will replace the values in
           column `y` in `base_df` with the values in `y` in `append_df`,
           while `{'y': 'y2'}` will add a column `y2` to `base_df` based
           on values in column `y` in `append_df`, leaving the original column `y`
           in `base_df` unchanged.
    :return: new DataFrame with combined data from `base_df` and `append_df`
    """
    if not columns:
        # Nothing to combine, but still hand back a new DataFrame so that a
        # caller which mutates the result does not reach `base_df`.
        return base_df.copy()

    # Two sources cannot both be written to one target. Rejecting that up front
    # keeps the in-place write below from being handed a duplicate label, which
    # pandas refuses, and keeps the append half from quietly returning a frame
    # that carries the target label twice.
    duplicate_targets = sorted(
        {target for target, count in Counter(columns.values()).items() if count > 1}
    )
    if duplicate_targets:
        raise InvalidPostProcessingError(
            _(
                "Columns mapped to the same target: %(columns)s",
                columns=", ".join(duplicate_targets),
            )
        )

    appended = {
        key: value
        for key, value in columns.items()
        if value != key and value not in base_df.columns
    }
    overwritten = {key: value for key, value in columns.items() if key not in appended}

    _base_df = base_df
    if overwritten:
        # make sure to return a new DataFrame instead of changing the `base_df`.
        _base_df = base_df.copy()
        # One column at a time, keyed by target rather than by source, because
        # the source name may differ from the target and it is the target that
        # says which column to write. The label is list-wrapped so that a
        # pivoted MultiIndex label's sub-columns resolve correctly, and the
        # write is guarded because pandas 3 raises instead of widening the base
        # column's dtype when the new values do not fit it, NaN into an int64
        # column being the common case -- that falls back to plain column
        # replacement, which allows the dtype to change.
        for source, target in overwritten.items():
            try:
                _base_df.loc[:, [target]] = append_df[[source]].rename(
                    columns={source: target}
                )
            except TypeError:
                _base_df[target] = append_df[source]
    if not appended:
        return _base_df
    # Select before renaming: `append_df` may carry columns the mapping does not
    # ask for, and those must not reach the result.
    appended_df = append_df.loc[:, appended.keys()].rename(columns=appended)
    return pd.concat([_base_df, appended_df], axis="columns")


def escape_separator(plain_str: str, sep: str = FLAT_COLUMN_SEPARATOR) -> str:
    char = sep.strip()
    return plain_str.replace(char, "\\" + char)


def unescape_separator(escaped_str: str, sep: str = FLAT_COLUMN_SEPARATOR) -> str:
    char = sep.strip()
    return escaped_str.replace("\\" + char, char)
