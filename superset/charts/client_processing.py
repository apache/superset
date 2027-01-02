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
"""
Functions to reproduce the client post-processing of data on charts.

Some text-based charts (pivot tables and t-test table) perform post-processing of the
data in JavaScript. When sending the data to users in reports we want to show the same
data they would see on Explore.

In order to do that, we reproduce the post-processing in Python for these chart types.
"""

import logging
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from csv import QUOTE_NONE
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import partial
from io import BytesIO, StringIO
from types import SimpleNamespace
from typing import Any, cast, Optional, TYPE_CHECKING, Union

import numpy as np
import pandas as pd
from flask import current_app
from flask_babel import gettext as __

from superset.charts.query_mode import is_tree_query_mode
from superset.common.chart_data import ChartDataResultFormat
from superset.common.grouping_sets import GROUPING_MARKER_SUFFIX
from superset.constants import SHOW_VALUES_AS_PERCENT_MODES, ShowValuesAs
from superset.exceptions import QueryObjectValidationError
from superset.extensions import event_logger
from superset.utils import csv, excel
from superset.utils.core import (
    extract_dataframe_dtypes,
    GenericDataType,
    get_column_names,
    get_metric_name,
    get_metric_names,
)
from superset.utils.number_format import (
    AUTO_CURRENCY,
    format_number_with_config,
    resolve_auto_currency,
    SMART_NUMBER,
)

if TYPE_CHECKING:
    from superset.connectors.sqla.models import BaseDatasource
    from superset.models.sql_lab import Query


logger = logging.getLogger(__name__)

# Default d3 format the Table plugin applies to percent metrics, mirroring
# ``number-format/NumberFormats.ts::PERCENT_3_POINT`` as used in the frontend's
# ``transformProps`` formatter selection.
PERCENT_3_POINT = ",.3%"

# The pivot renderer formats a fraction with ``usFmtPct``
# (``react-pivottable/utilities.ts``), which is one decimal place -- not the
# Table plugin's three.
PERCENT_1_POINT = ",.1%"

# The Excel equivalent, applied as a cell format so the value stays numeric.
EXCEL_PERCENT_FORMAT = "0.0%"

# ``VizType.TableAgGrid``. The AG Grid table plugin reuses the Table plugin's
# column meta and formatter selection, so it shares this post-processor.
AG_GRID_TABLE = "ag-grid-table"

# ``strftime`` copies a directive it does not recognize into its output
# verbatim, so a d3-only one would reach the report as literal text: ``%L`` and
# ``%q`` stay ``%L`` and ``%q`` rather than becoming milliseconds and a quarter.
# These are the directives that carry the same meaning in d3-time-format and in
# ``strftime``. Left out are:
#
# * the ones that name a weekday, a month or a period (``%a``, ``%A``, ``%b``,
#   ``%B``, ``%p``). The browser reads those names from the d3 locale
#   definition, which ``D3_TIME_FORMAT`` overrides key by key, while
#   ``strftime`` reads them from the worker's ``LC_TIME``. The two agree only
#   when nothing is configured and the worker runs in English.
# * the locale-composite ones (``%c``, ``%x``, ``%X``), whose output follows
#   the server's locale rather than the chart's.
# * ``%f``. d3 derives it from ``getUTCMilliseconds() * 1000``, so the browser's
#   microseconds always end in ``000``, while a warehouse column with sub-second
#   precision reaches ``strftime`` with the real value.
# * the platform-dependent or d3-only ones (``%e``, ``%g``, ``%L``, ``%q``,
#   ``%Q``, ``%s``, ``%Z``, ``%z``).
SHARED_TIME_DIRECTIVES = frozenset("dGHIjmMSuUVwWyY%")

# ``time-format/TimeFormats.ts::LOCAL_PREFIX``. The browser's registry removes
# this marker from the format and formats in the viewer's own time zone instead
# of UTC, which the server has no way to reproduce: its own zone is not the
# viewer's. A format carrying it is left to the browser.
LOCAL_TIME_PREFIX = "local!"


def get_column_key(label: tuple[str, ...], metrics: list[str]) -> tuple[Any, ...]:
    """
    Sort columns when combining metrics.

    MultiIndex labels have the metric name as the last element in the
    tuple. We want to sort these according to the list of passed metrics.
    """
    parts: list[Any] = list(label)
    metric = parts[-1]
    parts[-1] = metrics.index(metric)
    return tuple(parts)


# How a metric's rollup total is derived from its cells, mirroring
# `additiveReducerFor` in the pivot plugin's `plugin/utilities.ts`: SUM and
# COUNT add up, MIN takes the lowest, MAX the highest. Everything else (saved
# metrics, adhoc SQL, AVG, ...) is non-additive and has no correct answer at
# this layer, so it falls back to summing the cells.
_ROLLUP_REDUCERS: dict[str, str] = {"MIN": "min", "MAX": "max"}
DEFAULT_ROLLUP_REDUCER = "sum"

# The ``pivot_v2_aggfunc_map`` entry that applies each of those reducers.
_REDUCER_AGGREGATIONS: dict[str, str] = {
    "sum": "Sum",
    "min": "Minimum",
    "max": "Maximum",
}

# A date as a CSV export spells it. ISO text sorts in the order of the dates it
# names, so a text column that only looks like this still gets the right MIN/MAX.
_ISO_DATE = r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}.*)?"


def split_grouping_sets_levels(
    df: pd.DataFrame,
) -> tuple[pd.DataFrame, dict[frozenset[str], pd.DataFrame]]:
    """
    Separate a GROUPING SETS result into its leaf frame and rollup levels.

    A pivot chart with non-additive metrics asks for every rollup level in one
    frame, tagging each row with a ``GROUPING()`` marker per groupby column
    (see ``common/grouping_sets.py``): ``0`` where the column is grouped at that
    row's level, ``1`` where it has been rolled up. The rollup rows must not be
    pivoted as ordinary rows -- their collapsed dimensions are NULL, so they
    would add phantom rows and columns and inflate every denominator.

    They are not discardable either: for a non-additive metric the database
    rollup is the only correct total, and re-deriving one from the leaf cells
    gives a different number (the mean of means, say, rather than the mean).
    The chart divides by these values, so the export has to as well.

    :return: the leaf frame, and each rollup level keyed by its grouped columns
    """
    markers = [
        column
        for column in df.columns
        if isinstance(column, str) and column.endswith(GROUPING_MARKER_SUFFIX)
    ]
    if not markers:
        return df, {}

    grouped_of = {marker: marker[: -len(GROUPING_MARKER_SUFFIX)] for marker in markers}
    levels: dict[frozenset[str], pd.DataFrame] = {}
    leaf = df
    for keys, rows_at_level in df.groupby(markers, sort=False):
        # `groupby` yields a scalar key for a single column and a tuple beyond.
        marker_values = keys if isinstance(keys, tuple) else (keys,)
        grouped = frozenset(
            grouped_of[marker]
            for marker, rolled_up in zip(markers, marker_values, strict=True)
            if not rolled_up
        )
        level = rows_at_level.drop(columns=markers).reset_index(drop=True)
        levels[grouped] = level
        if len(grouped) == len(markers):
            leaf = level
    return leaf, levels


def get_metric_rollup_reducers(metrics: list[Any]) -> dict[str, str]:
    """Map each metric's label to the reducer that rolls its cells up."""
    reducers: dict[str, str] = {}
    for metric in metrics:
        reducer = DEFAULT_ROLLUP_REDUCER
        if isinstance(metric, dict) and metric.get("expressionType") == "SIMPLE":
            reducer = _ROLLUP_REDUCERS.get(
                metric.get("aggregate") or "", DEFAULT_ROLLUP_REDUCER
            )
        reducers[get_metric_name(metric)] = reducer
    return reducers


def _collapsed_metric(present: list[Any] | set[Any]) -> Any:
    """
    The metric a rollup spanning `present` stands for, or `None` when `present`
    spans more than one distinct metric.

    A total that collapses the metric axis has no single meaningful value once
    it mixes distinct metrics -- e.g. a "Total" cell combining `MAX(sales)`
    with `MEDIAN(msrp)`. The browser change in #44657 blanks that case instead
    of picking one arbitrarily (see ``metricAxis`` handling in
    ``react-pivottable/utilities.ts``); mirror it here so exported/scheduled
    values agree with what the chart shows.
    """
    distinct = present if isinstance(present, set) else set(present)
    return next(iter(distinct)) if len(distinct) == 1 else None


def _broadcast(total: pd.Series, block: pd.DataFrame, axis: int) -> pd.DataFrame:
    """Spread a per-row (`axis` 0) or per-column (`axis` 1) total over `block`."""
    if axis == 0:
        spread = pd.concat([total] * len(block.columns), axis=1)
        spread.columns = block.columns
        return spread
    return pd.DataFrame(
        np.tile(total.reindex(block.columns).to_numpy(), (len(block.index), 1)),
        index=block.index,
        columns=block.columns,
    )


def _metric_of_column(column: Any, metric_level: int) -> Any:
    """The metric a pivoted column belongs to."""
    return column[metric_level] if isinstance(column, tuple) else column


def _rollup_metric(column: Any, metric_level: int, metrics: set[str]) -> Any:
    """The metric to read from a rollup record for a cell in ``column``.

    A column carrying a total label instead of a metric name collapses the metric
    axis; see ``_collapsed_metric``.
    """
    name = _metric_of_column(column, metric_level)
    return name if name in metrics else _collapsed_metric(metrics)


def _reduce(
    data: Union[pd.DataFrame, pd.Series],
    reducer: str,
    axis: Optional[int] = None,
) -> Any:
    """Apply a rollup reducer (``sum``/``min``/``max``), skipping empty cells.

    A rollup with no non-null observations stays blank:
    ``sum`` otherwise defaults an all-NaN input to 0, treating missing values
    as a measured zero.
    """
    method = getattr(data, reducer)
    kwargs = {"min_count": 1} if reducer == "sum" else {}
    return method(axis=axis, **kwargs) if axis is not None else method(**kwargs)


def _rollup_index(
    rollup_levels: dict[frozenset[str], pd.DataFrame],
) -> Callable[[list[str]], dict[tuple[str, ...], dict[str, Any]]]:
    """
    Index each rollup level by its grouped dimension values, on first use.

    Reshaping a level costs a `fillna` and a `to_dict` over the whole frame, so
    it is done once per level rather than once per cell -- the difference
    between linear and quadratic on a large pivot.
    """
    cache: dict[tuple[str, ...], dict[tuple[str, ...], dict[str, Any]]] = {}

    def keyed(dimensions: list[str]) -> dict[tuple[str, ...], dict[str, Any]]:
        cache_key = tuple(dimensions)
        if cache_key not in cache:
            level = rollup_levels.get(frozenset(dimensions))
            cache[cache_key] = (
                {}
                if level is None
                else {
                    tuple(str(record[dimension]) for dimension in dimensions): record
                    for record in level.fillna("SUPERSET_PANDAS_NAN").to_dict("records")
                }
            )
        return cache[cache_key]

    return keyed


def _rollup_key(
    label: Any, depth: int, metric_level: int, is_column: bool
) -> tuple[str, ...]:
    """The grouped dimension values a pivoted row or column label carries."""
    parts = list(label) if isinstance(label, tuple) else [label]
    if is_column:
        # The column label interleaves the metric with the dimension values.
        parts = [part for index, part in enumerate(parts) if index != metric_level]
    return tuple(str(part) for part in parts[:depth])


def _apply_rollup_totals(  # pylint: disable=too-many-arguments,too-many-locals
    df: pd.DataFrame,
    rows: list[str],
    columns: list[str],
    metrics: list[str],
    rollup_levels: dict[frozenset[str], pd.DataFrame],
    metric_level: int,
    row_prefix_depth: dict[Any, int],
    column_prefix_depth: dict[Any, int],
) -> pd.DataFrame:
    """
    Replace inserted totals with the values the database computed.

    A total grouping ``i`` row and ``j`` column dimensions is exactly the rollup
    level over ``rows[:i] + columns[:j]``, which ``buildGroupbyCombinations``
    requests whenever the chart displays that total. Reading it keeps the export
    equal to the chart for a non-additive metric, where reducing the leaf cells
    gives a different number.

    A total the chart did not request keeps its leaf-derived value, so a missing
    level degrades to the previous behaviour. A total the database returned as
    NULL is kept as NULL, which is not the same thing -- the chart renders that
    cell blank.
    """
    keyed = _rollup_index(rollup_levels)
    metric_names = set(metrics)

    def lookup(row: Any, column: Any) -> tuple[bool, Any]:
        row_depth = row_prefix_depth.get(row, len(rows))
        column_depth = column_prefix_depth.get(column, len(columns))
        grouped = rows[:row_depth] + columns[:column_depth]
        key = _rollup_key(row, row_depth, metric_level, is_column=False) + _rollup_key(
            column, column_depth, metric_level, is_column=True
        )
        record = keyed(grouped).get(key)
        if record is None:
            return False, None
        return True, record.get(_rollup_metric(column, metric_level, metric_names))

    # Index positionally: a tuple label on a MultiIndex is ambiguous to `.loc`.
    for column_position, column in enumerate(df.columns):
        for row_position, row in enumerate(df.index):
            if row not in row_prefix_depth and column not in column_prefix_depth:
                continue  # a leaf cell, already carrying its own value
            found, value = lookup(row, column)
            if not found:
                continue
            try:
                df.iloc[row_position, column_position] = value
            except (TypeError, ValueError):
                # The leaf-derived totals are numbers, but this one is text, a date,
                # the placeholder of an empty total or an integer too large for the
                # column. pandas 3 no longer widens the column for it.
                as_objects = df.iloc[:, column_position].astype(object)
                df.isetitem(column_position, as_objects)
                df.iloc[row_position, column_position] = value
    return df


def _rollup_denominators(  # pylint: disable=too-many-arguments,too-many-locals
    df: pd.DataFrame,
    mode: str,
    rows: list[str],
    columns: list[str],
    metrics: list[str],
    rollup_levels: dict[frozenset[str], pd.DataFrame],
    metric_level: int,
    row_prefix_depth: dict[Any, int],
    column_prefix_depth: dict[Any, int],
    metrics_on_rows: bool,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Each cell's denominator, taken from the database-computed rollup levels.

    A percent mode makes the chart request the level its denominator needs: for
    "% of row" the cell's own row with the columns collapsed, for "% of column"
    the reverse, for "% of total" both (see ``buildGroupbyCombinations``). A
    subtotal divides by its own prefix, not by the grand total -- an "EU"
    subtotal row divides by the ``{region}`` rollup.

    The metrics layout decides which frame axis carries the displayed rows, so
    "% of row" groups the column dimensions when metrics sit on rows.

    :return: the denominators, and a mask of the cells the database resolved.
        A resolved cell holding NULL stays NULL, where an unresolved one lets
        the caller fall back to a leaf-derived total.
    """
    keyed = _rollup_index(rollup_levels)
    metric_names = set(metrics)

    def denominator(row: Any, column: Any) -> tuple[bool, Any]:
        if mode == ShowValuesAs.PERCENT_OF_TOTAL:
            grouped: list[str] = []
            key: tuple[str, ...] = ()
        else:
            # The displayed row axis is the frame index, unless the metrics
            # layout moved it to the columns.
            along_index = (mode == ShowValuesAs.PERCENT_OF_ROW) != metrics_on_rows
            if along_index:
                depth = row_prefix_depth.get(row, len(rows))
                grouped = rows[:depth]
                key = _rollup_key(row, depth, metric_level, is_column=False)
            else:
                depth = column_prefix_depth.get(column, len(columns))
                grouped = columns[:depth]
                key = _rollup_key(column, depth, metric_level, is_column=True)
        record = keyed(grouped).get(key)
        if record is None:
            return False, None
        return True, record.get(_rollup_metric(column, metric_level, metric_names))

    resolved = [[denominator(row, column) for column in df.columns] for row in df.index]
    values = pd.DataFrame(
        [[value for _, value in row] for row in resolved],
        index=df.index,
        columns=df.columns,
    )
    found = pd.DataFrame(
        [[hit for hit, _ in row] for row in resolved],
        index=df.index,
        columns=df.columns,
    )
    return values.apply(pd.to_numeric, errors="coerce").astype(float), found


def _apply_show_values_as(  # pylint: disable=too-many-arguments
    df: pd.DataFrame,
    mode: str,
    axis: dict[str, int],
    metrics: list[str],
    combine_metrics: bool,
    inserted_rows: list[Any],
    inserted_columns: list[Any],
    reducers: dict[str, str],
    denominators: Optional[tuple[pd.DataFrame, pd.DataFrame]] = None,
) -> pd.DataFrame:
    """
    Express each cell as a fraction of its row, column, or grand total.

    Mirrors the client's ``fractionOf`` aggregator in
    ``plugin-chart-pivot-table/src/react-pivottable/utilities.ts``. Two details
    it inherits from there:

    - Denominators are summed over leaf cells only. Totals and subtotals
      inserted into the frame are numerators like any other cell -- a "% of
      row" grand total row reads ``column total / grand total``, not the sum of
      the fractions above it.
    - A total is rolled up within a single metric, so a cell is never divided by
      a total that mixes in another metric, and each metric uses its own
      reducer -- a MIN/MAX metric divides by the row's minimum/maximum rather
      than its sum. A total that combines distinct metrics stays blank; see
      ``_collapsed_metric``.

    A zero denominator yields NaN (blank) rather than infinity, matching
    ``pandas_postprocessing.pivot``'s ``show_values_as``.
    """
    numeric = df.apply(pd.to_numeric, errors="coerce").astype(float)
    is_multi_index = isinstance(df.columns, pd.MultiIndex)
    # `combine_metrics` has already moved the metric to the lowest column level.
    metric_level = df.columns.nlevels - 1 if combine_metrics and is_multi_index else 0
    metric_names = set(metrics)
    metric_of_column = [
        key if key in metric_names else None
        for key in df.columns.get_level_values(metric_level)
    ]
    leaf_rows = ~df.index.isin(inserted_rows)
    leaf_columns = ~df.columns.isin(inserted_columns)

    derived = pd.DataFrame(np.nan, index=numeric.index, columns=numeric.columns)
    for metric in dict.fromkeys(metric_of_column):
        selection = np.array([column == metric for column in metric_of_column])
        # Mixed-metric numerators are blank, so the fallback cross-metric
        # denominator cannot produce a displayed value.
        denominator_selection = (
            selection if metric is not None else np.ones(len(selection), dtype=bool)
        )
        # Derive the reducer from the columns forming the denominator, not from
        # the numerator's own label: a total column carries a total label, but
        # must still divide by a rollup of the metric it totals.
        denominator_metric = _collapsed_metric(
            [
                column_metric
                for column_metric, keep in zip(
                    metric_of_column, denominator_selection, strict=True
                )
                if keep and column_metric is not None
            ]
        )
        reducer = reducers.get(str(denominator_metric), DEFAULT_ROLLUP_REDUCER)
        if denominator_metric is not None:
            denominator_selection = denominator_selection & np.array(
                [column == denominator_metric for column in metric_of_column]
            )
        block = numeric.loc[:, selection]
        if mode == ShowValuesAs.PERCENT_OF_TOTAL:
            leaf = numeric.loc[leaf_rows, leaf_columns & denominator_selection]
            # Reduce through pandas, not numpy: a sparse pivot leaves NaN in
            # cells whose group had no rows, and numpy would propagate that to
            # the grand total, blanking every cell.
            grand_total = _reduce(_reduce(leaf, reducer, axis=0), reducer)
            group_denominator = pd.DataFrame(
                np.nan if pd.isna(grand_total) else grand_total,
                index=block.index,
                columns=block.columns,
            )
        else:
            summed, divided = (
                (axis["rows"], axis["columns"])
                if mode == ShowValuesAs.PERCENT_OF_COLUMN
                else (axis["columns"], axis["rows"])
            )
            # The metric lives on the column axis, so only a rollup taken along
            # that axis has to stay within one metric.
            leaf = (
                numeric.loc[:, leaf_columns & denominator_selection]
                if summed == 1
                else numeric.loc[leaf_rows, :]
            )
            total = _reduce(leaf, reducer, axis=summed)
            group_denominator = _broadcast(total, block, divided)
        derived.loc[:, selection] = group_denominator

    denominator = derived
    if denominators is not None:
        # Database-computed rollups win wherever the chart requested the level.
        # Mask on whether the level resolved, not on whether the value is null:
        # a rollup the database returned as NULL leaves the cell blank, as the
        # chart does, while an unrequested level falls back to the leaf total.
        values, found = denominators
        denominator = derived.mask(found, values)
    return numeric / denominator.replace(0, np.nan)


def _holds_text_or_objects(dtype: Any) -> bool:
    """
    Whether a metric column can hold non-numeric literals.

    pandas 3 stores a column of plain strings with the dedicated ``str`` dtype
    instead of ``object``, so an object-only check misses an all-text metric
    column and its values get concatenated instead of summed.
    """
    return pd.api.types.is_object_dtype(dtype) or isinstance(dtype, pd.StringDtype)


def _holds_dates(series: pd.Series) -> bool:
    """Whether every value of a metric column is a date, NULLs aside."""
    if not _holds_text_or_objects(series.dtype):
        return pd.api.types.is_datetime64_any_dtype(series.dtype)
    values = series.dropna()
    kind = pd.api.types.infer_dtype(values)
    if kind == "string":
        # A CSV has no types, so its dates are read back as text
        return bool(values.str.fullmatch(_ISO_DATE).all())
    return kind in ("date", "datetime", "datetime64")


# The aggregations that pick one of the values, so dates can have them too
_DATE_AGGREGATIONS = ("Minimum", "Maximum", "First", "Last")


def _summarize_dates(aggfunc: str, data: pd.DataFrame, axis: int) -> pd.Series:
    """
    Pick one of the dates along ``axis``, in the form its cell has.

    The result stays blank for an aggregation that doesn't pick a value: a sum of
    dates is not one. A database rollup still fills that total where there is one.
    """
    labels = data.columns if axis == 0 else data.index
    if aggfunc not in _DATE_AGGREGATIONS:
        return pd.Series(None, index=labels, dtype=object)

    lowest = aggfunc in ("Minimum", "First")
    missing = np.iinfo(np.int64).max if lowest else np.iinfo(np.int64).min
    order = np.full(data.shape, missing, dtype=np.int64)
    for position in range(data.shape[1]):
        dates = pd.to_datetime(
            data.iloc[:, position], format="ISO8601", errors="coerce", utc=True
        ).dt.as_unit("us")
        present = dates.notna().to_numpy()
        order[present, position] = dates[present].astype("int64")
    if aggfunc in ("First", "Last"):
        # The place in the table counts, not the date
        places = np.indices(order.shape)[axis]
        order = np.where(order == missing, missing, places)

    picked = order.argmin(axis=axis) if lowest else order.argmax(axis=axis)
    cells = np.take_along_axis(
        data.to_numpy(dtype=object), np.expand_dims(picked, axis), axis
    ).squeeze(axis)
    cells[(order == missing).all(axis=axis)] = None
    return pd.Series(cells, index=labels, dtype=object)


def _date_cell(series: pd.Series, aggfunc: str) -> Any:
    """Reduce the dates of one cell, which is a single one unless labels collide."""
    if len(series) == 1:
        return series.iloc[0]
    picked = _summarize_dates(aggfunc, series.to_frame(), axis=0).iloc[0]
    # ``pivot_table`` drops a row whose cells are all missing, so mark a blank one
    return "SUPERSET_PANDAS_NAN" if pd.isna(picked) else picked


def _date_text(value: Any) -> Any:
    """Spell a date the way the chart's UTC timestamps read, and leave the rest."""
    if value is pd.NaT:
        return ""
    if isinstance(value, datetime) and value.tzinfo:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return str(value) if isinstance(value, date) else value


def _numeric_guarded(
    reducer: Callable[[pd.Series], Any],
) -> Callable[[pd.Series], Any]:
    """Wrap a numeric pivot reducer to tolerate a mixed-type metric column.

    A metric cell can hold a non-numeric literal (e.g. a stray "NULL" string
    from the source data) beside real numbers. A single-value group needs no
    reduction and keeps that literal, the same as any other pass-through
    value. A multi-value group that mixes types cannot be reduced
    arithmetically -- pandas' object-dtype sum/min/max/etc. combines values
    pairwise with +/</>, and raises as soon as a ``str`` meets a number
    (``TypeError: can only concatenate str ... to str``). Coerce those groups
    to numeric first, turning anything that doesn't parse into NaN, so the
    aggregation behaves the way it would for an all-numeric column.
    """

    def reduce(series: pd.Series) -> Any:
        if len(series) > 1 and _holds_text_or_objects(series.dtype):
            series = pd.to_numeric(series, errors="coerce")
        return reducer(series)

    return reduce


def _group_spans(index: pd.MultiIndex) -> dict[tuple[Any, ...], tuple[int, int]]:
    """Map every label prefix of a MultiIndex to its `(start, stop)` positions.

    Computed in one pass so that locating a group never needs a prefix lookup
    on an index that has since had totals inserted, which is no longer
    lexsorted and logs a PerformanceWarning per lookup. The empty prefix spans
    the whole index; groups are contiguous because pivoting sorts by group.
    """
    spans: dict[tuple[Any, ...], list[int]] = {}
    for position, label in enumerate(index):
        for level in range(index.nlevels):
            span = spans.setdefault(label[:level], [position, position])
            span[1] = position + 1
    return {prefix: (start, stop) for prefix, (start, stop) in spans.items()}


def pivot_df(  # pylint: disable=too-many-locals, too-many-arguments, too-many-statements, too-many-branches  # noqa: C901
    df: pd.DataFrame,
    rows: list[str],
    columns: list[str],
    metrics: list[str],
    aggfunc: str = "Sum",
    transpose_pivot: bool = False,
    combine_metrics: bool = False,
    show_rows_total: bool = False,
    show_columns_total: bool = False,
    apply_metrics_on_rows: bool = False,
    metric_name_aggfunc: Optional[str] = None,
    show_values_as: Optional[str] = None,
    metric_rollup_reducers: Optional[dict[str, str]] = None,
    rollup_levels: Optional[dict[frozenset[str], pd.DataFrame]] = None,
    use_metric_reducers: bool = False,
) -> pd.DataFrame:
    """
    Pivot a frame and insert its totals.

    ``use_metric_reducers`` totals each metric with its own reducer, as the chart
    does until a result aggregation is chosen, instead of with ``aggfunc``.
    """
    percent_mode = (
        show_values_as if show_values_as in SHOW_VALUES_AS_PERCENT_MODES else None
    )
    reducers = metric_rollup_reducers or {}
    if percent_mode:
        # The chart ignores `aggregateFunction` post-SIP-216: cells arrive
        # pre-aggregated from the database and totals are per-metric rollups of
        # them. Match that here so the totals and the percent denominators
        # cannot disagree -- otherwise a total stops dividing by itself and the
        # Total row/column reads something other than 100%.
        aggfunc = "Sum"
    if (
        use_metric_reducers
        and not percent_mode
        and any(reducers.get(metric) in ("min", "max") for metric in metrics)
    ):
        # No single aggregation describes these totals, so name them as the chart does
        metric_name = __("Total")
    else:
        metric_name = __("Total (%(aggfunc)s)", aggfunc=metric_name_aggfunc or aggfunc)

    def aggregation_of(metric: Any) -> str:
        """The aggregation that reduces the values of a metric."""
        if not use_metric_reducers or aggfunc == CURRENCY_CONTEXT_AGGREGATION:
            return aggfunc
        return _REDUCER_AGGREGATIONS[reducers.get(metric, DEFAULT_ROLLUP_REDUCER)]

    # Labels of the total/subtotal rows and columns inserted below, so the
    # `showValuesAs` denominators can be summed over leaf cells only.
    inserted_rows: list[Any] = []
    inserted_columns: list[Any] = []
    # How many dimensions of its own axis each inserted total still groups; 0
    # collapses the axis entirely. Together with the other axis they name the
    # rollup level holding that total's database-computed value.
    row_prefix_depth: dict[Any, int] = {}
    column_prefix_depth: dict[Any, int] = {}

    if transpose_pivot:
        rows, columns = columns, rows

    # to apply the metrics on the rows we pivot the dataframe, apply the
    # metrics to the columns, and pivot the dataframe back before
    # returning it
    if apply_metrics_on_rows:
        rows, columns = columns, rows
        # The frame is transposed on the way out, which flips the axis each
        # total was inserted on. Swap the toggles too, so `rowTotals` still
        # means the right-hand Total column of the rendered table, whether or
        # not there are column dimensions to group by.
        show_rows_total, show_columns_total = show_columns_total, show_rows_total
        axis = {"columns": 0, "rows": 1}
    else:
        axis = {"columns": 1, "rows": 0}

    # These all reduce numbers. Counting and listing work on dates as they are,
    # and "First" and "Last" do in cells, but not in totals.
    reduces_numbers = (
        aggfunc not in _SERIES_ONLY_SUMMARY_REDUCERS
        and aggfunc != CURRENCY_CONTEXT_AGGREGATION
    )
    date_metrics = (
        {
            metric
            for metric in metrics
            if metric in df.columns and _holds_dates(df[metric])
        }
        if (reduces_numbers or aggfunc in _DATE_AGGREGATIONS)
        and " as Fraction of " not in aggfunc
        else set()
    )

    # pivoting with null values will create an empty df
    df = df.fillna("SUPERSET_PANDAS_NAN")

    # pivot data; we'll compute totals and subtotals later
    if rows or columns:
        pivot_aggfunc: Any = pivot_v2_aggfunc_map[aggfunc]
        if reduces_numbers:
            # Count/List Unique Values/First/Last and the currency-context
            # pass all want the raw values, not a numeric reduction; guard
            # only the aggfuncs that actually combine cells arithmetically,
            # and only the metric columns that could hold a stray
            # non-numeric literal in the first place.
            pivot_aggfunc = {}
            for metric in metrics:
                reduce_cell = pivot_v2_aggfunc_map[aggregation_of(metric)]
                if metric in date_metrics:
                    reduce_cell = partial(_date_cell, aggfunc=aggregation_of(metric))
                elif _holds_text_or_objects(df[metric].dtype):
                    reduce_cell = _numeric_guarded(reduce_cell)
                pivot_aggfunc[metric] = reduce_cell
        df = df.pivot_table(
            index=rows,
            columns=columns,
            values=metrics,
            aggfunc=pivot_aggfunc,
            margins=False,
        )
    else:
        # if there's no rows nor columns we have a single value; update
        # the index with the metric name so it shows up in the table
        df.index = pd.Index([*df.index[:-1], metric_name], name="metric")

    # if no rows were passed the metrics will be in the rows, so we
    # need to move them back to columns
    if columns and not rows:
        df = df.stack()
        if not isinstance(df, pd.DataFrame):
            df = df.to_frame()
        df = df.T
        df = df[metrics]
        df.index = pd.Index([*df.index[:-1], metric_name], name="metric")

    # combining metrics changes the column hierarchy, moving the metric
    # from the top to the bottom, eg:
    #
    # ('SUM(col)', 'age', 'name') => ('age', 'name', 'SUM(col)')
    if combine_metrics and isinstance(df.columns, pd.MultiIndex):
        # move metrics to the lowest level
        new_order = [*range(1, df.columns.nlevels), 0]
        df = df.reorder_levels(new_order, axis=1)

        # sort columns, combining metrics for each group
        decorated_columns = [(col, i) for i, col in enumerate(df.columns)]
        grouped_columns = sorted(
            decorated_columns, key=lambda t: get_column_key(t[0], metrics)
        )
        indexes = [i for col, i in grouped_columns]
        df = df[df.columns[indexes]]
    elif rows:
        # if metrics were not combined we sort the dataframe by the list
        # of metrics defined by the user
        df = df[metrics]

    # Compute fractions, if needed. `showValuesAs` supersedes the pre-SIP-216
    # "... as Fraction of ..." aggregate functions, and is applied after the
    # totals below so each total divides by its own rollup, as the chart does.
    if not percent_mode:
        if aggfunc.endswith(" as Fraction of Total"):
            # The grand total is a single number, so there are no per-column
            # dtypes to cast to; dividing already gives fractions
            total = df.sum().sum()
            df = df / total
        elif aggfunc.endswith(" as Fraction of Columns"):
            total = df.sum(axis=axis["rows"])
            df = df.astype(total.dtypes).div(total, axis=axis["columns"])
        elif aggfunc.endswith(" as Fraction of Rows"):
            total = df.sum(axis=axis["columns"])
            df = df.astype(total.dtypes).div(total, axis=axis["rows"])

    # convert to a MultiIndex to simplify logic
    if not isinstance(df.index, pd.MultiIndex):
        df.index = pd.MultiIndex.from_tuples([(str(i),) for i in df.index])
    if not isinstance(df.columns, pd.MultiIndex):
        df.columns = pd.MultiIndex.from_tuples([(str(i),) for i in df.columns])

    # Rollups follow each metric's own reducer under a percent mode, so a total
    # still divides by itself: a MAX metric's row total is the row's maximum,
    # and dividing that maximum by itself reads 100%.
    totals_metric_level = df.columns.nlevels - 1 if combine_metrics else 0
    # Single-metric totals retain their reducer. Mixed-metric totals are
    # blanked before reduction; the fallback cannot make them meaningful.
    cross_metric_reducer = (
        reducers.get(metrics[0], DEFAULT_ROLLUP_REDUCER)
        if len(set(metrics)) == 1
        else DEFAULT_ROLLUP_REDUCER
    )

    metric_names = set(metrics)

    def collapse(block: pd.DataFrame) -> tuple[Optional[pd.DataFrame], str]:
        """Narrow a total's source columns to one metric, and pick its reducer.

        Returns `(None, reducer)` when `block` spans more than one distinct
        metric: such a total has no single meaningful value, so the caller
        blanks it instead of summing across metrics that share no unit
        (matches the browser change proposed in #44657).
        """
        present = [
            _metric_of_column(column, totals_metric_level) for column in block.columns
        ]
        known = [metric for metric in present if metric in metric_names]
        if not known:
            return block, cross_metric_reducer
        metric = _collapsed_metric(known)
        if metric is None:
            return None, DEFAULT_ROLLUP_REDUCER
        keep = [column == metric for column in present]
        return block.loc[:, keep], reducers.get(str(metric), DEFAULT_ROLLUP_REDUCER)

    def shown_metric(column: Any) -> Any:
        """The metric a column shows, which a total of a lone metric does too."""
        metric = _metric_of_column(column, totals_metric_level)
        return metric if metric in metric_names else _collapsed_metric(metric_names)

    def group_columns(labels: pd.Index) -> dict[tuple[str, bool], list[int]]:
        """Group column positions by aggregation and by whether they hold dates."""
        grouped: dict[tuple[str, bool], list[int]] = {}
        for position, column in enumerate(labels):
            metric = shown_metric(column)
            key = (aggregation_of(metric), metric in date_metrics)
            grouped.setdefault(key, []).append(position)
        return grouped

    def summarize(
        block: pd.DataFrame, grouped: dict[tuple[str, bool], list[int]], axis: int
    ) -> pd.Series:
        """Total a block along ``axis``, each column as its metric needs."""
        totals = []
        for (aggregation, holds_dates), group in grouped.items():
            values = block if len(grouped) == 1 else block.iloc[:, group]
            if holds_dates:
                totals.append(_summarize_dates(aggregation, values, axis))
                continue
            if aggfunc != CURRENCY_CONTEXT_AGGREGATION:
                # A metric column can hold non-numeric values (a literal "NULL",
                # say), which a reduction cannot add to a number.
                values = values.apply(pd.to_numeric, errors="coerce")
            totals.append(summarize_frame(aggregation, values, axis=axis))
        if len(totals) == 1:
            return totals[0]
        # Only a total row spans several groups: put its cells back in order
        return pd.concat(totals).iloc[np.argsort(sum(grouped.values(), []))]

    mixed_metric_totals: list[Any] = []
    if show_rows_total:
        # add subtotal for each group and overall total; we start from the
        # overall group, and iterate deeper into subgroups
        groups = df.columns
        if not apply_metrics_on_rows:
            for col in df.columns:
                # we need to replace the temporary placeholder with either a string
                # or np.nan, depending on the column type so that they can sum correctly
                # Assigning the result back is required: under copy-on-write,
                # an inplace replace on df[col] only updates a copy.
                missing = (
                    np.nan
                    if pd.api.types.is_numeric_dtype(df[col])
                    or shown_metric(col) in date_metrics
                    else "nan"
                )
                df[col] = df[col].replace("SUPERSET_PANDAS_NAN", missing)
        else:
            # when we applied metrics on rows, we switched the columns and rows
            # so checking column type doesn't apply. Replace everything with np.nan
            df.replace("SUPERSET_PANDAS_NAN", np.nan, inplace=True)
        # Every group's columns are located on the leaf columns before anything
        # is inserted: the columns lose their lexsort order as soon as a total
        # is added, and a prefix lookup on such an index logs a
        # PerformanceWarning per subgroup. A subtotal only ever reads the leaf
        # columns of its own group, so all levels are computed from the leaf
        # frame and spliced in together, which also keeps the frame from
        # fragmenting when many subtotals are added.
        group_spans = _group_spans(groups)

        subtotals: dict[tuple[Any, ...], pd.Series] = {}
        positions: list[tuple[int, int, tuple[Any, ...]]] = []
        for subgroup, (start, stop) in group_spans.items():
            level = len(subgroup)
            block = df.iloc[:, start:stop]
            if percent_mode:
                block = block.apply(pd.to_numeric, errors="coerce")
            source, reducer = collapse(block)
            mixed_metrics = source is None and aggfunc != CURRENCY_CONTEXT_AGGREGATION
            if mixed_metrics:
                subtotal = pd.Series(np.nan, index=block.index)
            elif percent_mode:
                subtotal = _reduce(source, reducer, axis=1)
            else:
                subtotal = summarize(block, group_columns(block.columns), axis=1)
            depth = groups.nlevels - level - 1
            total = metric_name if level == 0 else __("Subtotal")
            subtotal_name = tuple([*subgroup, total, *([""] * depth)])  # noqa: C409
            subtotals[subtotal_name] = subtotal
            # A deeper subtotal sits before the shallower one closing at the
            # same column, so ties sort by descending level.
            positions.append((stop, -level, subtotal_name))
            inserted_columns.append(subtotal_name)
            if mixed_metrics:
                mixed_metric_totals.append(subtotal_name)
            column_prefix_depth[subtotal_name] = (
                level if combine_metrics else max(0, level - 1)
            )

        if subtotals:
            # Place values by position: Index.insert can coerce the empty
            # padding of a temporal label to NaT, which label lookup would miss.
            width = df.shape[1]
            column_order = df.columns
            take = list(range(width))
            known = set(column_order)
            order = sorted(
                enumerate(positions), key=lambda item: item[1][:2], reverse=True
            )
            for offset, (position, _level, name) in order:
                if name in known:
                    raise ValueError(f"cannot insert {name}, already exists")
                column_order = column_order.insert(position, name)
                take.insert(position, width + offset)
            subtotal_frame = pd.DataFrame(subtotals, index=df.index)
            df = pd.concat([df, subtotal_frame], axis=1, ignore_index=True)
            df = df.iloc[:, take]
            df.columns = column_order

    if rows and show_columns_total:
        # add subtotal for each group and overall total. Every group's rows are
        # located on the leaf index before anything is inserted: the index
        # loses its lexsort order as soon as a total row is added, and a prefix
        # lookup on such an index logs a PerformanceWarning per subgroup. A
        # subtotal only ever reads the leaf rows of its own group, so all
        # levels are computed from the leaf frame and spliced in together.
        groups = df.index
        leaf_values = df.drop(columns=mixed_metric_totals)
        group_spans = _group_spans(groups)
        column_groups = group_columns(leaf_values.columns)

        pending: list[tuple[int, int, pd.DataFrame]] = []
        for subgroup, (start, stop) in group_spans.items():
            level = len(subgroup)
            subtotal_values = leaf_values.iloc[start:stop, :]
            if percent_mode:
                subtotal = subtotal_values.apply(pd.to_numeric, errors="coerce").apply(
                    lambda series: _reduce(series, collapse(series.to_frame())[1])
                )
            else:
                subtotal = summarize(subtotal_values, column_groups, axis=0)
            depth = groups.nlevels - level - 1
            total = metric_name if level == 0 else __("Subtotal")
            subtotal.name = tuple([*subgroup, total, *([""] * depth)])  # noqa: C409
            subtotal_row = subtotal.to_frame().T
            if date_metrics:
                # A row of dates and numbers is generic: give each column its type back
                subtotal_row = subtotal_row.infer_objects()
            # A deeper subtotal sits before the shallower one closing at the
            # same row, so sort ties by descending level.
            pending.append(
                (
                    stop,
                    -level,
                    subtotal_row.reindex(columns=df.columns),
                )
            )
            inserted_rows.append(subtotal.name)
            row_prefix_depth[subtotal.name] = level

        pending.sort(key=lambda item: item[:2])
        height = df.shape[0]
        take = list(range(height))
        for offset, (stop, _level, _frame) in reversed(list(enumerate(pending))):
            take.insert(stop, height + offset)
        df = pd.concat([df, *(frame for _stop, _level, frame in pending)])
        df = df.iloc[take, :]

    # A non-additive metric's totals come from the database rollups the chart
    # computed, in Actual Values mode as in the percent modes: reducing the
    # already-aggregated leaf cells again (mean of means, distinct-count of
    # counts, ...) is not the same number, and it is the number the browser
    # shows. A total the database did not compute keeps its leaf-derived
    # value. The currency-context pass holds sets of currency codes rather
    # than metric values, so it keeps its leaf-derived unions.
    if rollup_levels and aggfunc != CURRENCY_CONTEXT_AGGREGATION:
        df = _apply_rollup_totals(
            df,
            rows,
            columns,
            metrics,
            rollup_levels,
            totals_metric_level,
            row_prefix_depth,
            column_prefix_depth,
        )

    if percent_mode:
        df = _apply_show_values_as(
            df,
            percent_mode,
            axis,
            metrics,
            combine_metrics,
            inserted_rows,
            inserted_columns,
            reducers,
            _rollup_denominators(
                df,
                percent_mode,
                rows,
                columns,
                metrics,
                rollup_levels or {},
                totals_metric_level,
                row_prefix_depth,
                column_prefix_depth,
                apply_metrics_on_rows,
            )
            if rollup_levels
            else None,
        )

    # Replace placeholders before transposing, while column dtypes are intact.
    df.replace("SUPERSET_PANDAS_NAN", np.nan, inplace=True)
    if apply_metrics_on_rows:
        # Mixed blank columns must not coerce integer cells through float64
        # during transposition (which would round integers above 2**53).
        df = df.astype(object).T if mixed_metric_totals else df.T

    df.rename(
        index={"SUPERSET_PANDAS_NAN": np.nan},
        columns={"SUPERSET_PANDAS_NAN": np.nan},
        inplace=True,
    )

    return df


def list_unique_values(series: pd.Series) -> str:
    """
    List unique values in a series.
    """
    return ", ".join({str(v) for v in pd.Series.unique(series)})


def union_currency_context(
    values: Union[pd.Series, pd.DataFrame], axis: int = 0
) -> Union[tuple[str, ...], pd.Series]:
    """Union the currency sets contributing to a Pivot Table cell or total."""
    if isinstance(values, pd.DataFrame):
        contexts = (
            [union_currency_context(values[column]) for column in values.columns]
            if axis == 0
            else [union_currency_context(values.loc[index]) for index in values.index]
        )
        index = values.columns if axis == 0 else values.index
        return pd.Series(contexts, index=index, dtype=object)

    currencies: dict[str, None] = {}
    for value in values:
        if isinstance(value, (list, set, frozenset, tuple)):
            currencies.update((str(currency), None) for currency in value)
    return tuple(currencies)


CURRENCY_CONTEXT_AGGREGATION = "__currency_context__"

# The frontend's plain Count aggregator is the only Pivot Table aggregator
# without ``getCurrencies()``. Fraction wrappers inherit that absence, so these
# modes use the query-wide detected fallback instead of per-cell context.
PIVOT_AGGREGATIONS_WITHOUT_CURRENCY_CONTEXT = frozenset(
    {
        "Count",
        "Count as Fraction of Total",
        "Count as Fraction of Rows",
        "Count as Fraction of Columns",
    }
)


def _sample_dispersion(
    data: Union[pd.DataFrame, pd.Series],
    method: str,
    axis: Optional[int] = None,
) -> Any:
    """
    Sample variance/standard deviation that is 0 for a single observation.

    Accepts a Series (cell aggregation) or a DataFrame reduced along ``axis``
    (row/column summaries), mirroring how the other reducers are invoked.
    """
    if isinstance(data, pd.DataFrame):
        axis = 0 if axis is None else axis
        result = getattr(data, method)(axis=axis)
        # A scope with zero or one non-null observations has a defined spread
        # of 0 (as for a single-cell aggregation, or an empty one); count
        # observations per scope so sparse pivots, where physical columns
        # outnumber observations, agree. `<= 1` (not `== 1`) also covers the
        # zero-observation case, which `getattr(data, method)` otherwise
        # leaves as NaN instead of 0, unlike the Series branch below.
        return result.mask(data.count(axis=axis) <= 1, 0)
    # Count non-null observations, not physical rows, as in the DataFrame
    # branch above: a cell holding one value plus NULLs (for example an
    # AVG over an empty group next to a real one) is a single observation,
    # so its spread is 0. Counting rows instead lets pandas return NaN
    # for that cell, and the pivot then drops the whole row as all-NaN.
    return getattr(data, method)() if data.count() > 1 else 0


def sample_variance(
    data: Union[pd.DataFrame, pd.Series], axis: Optional[int] = None
) -> Any:
    """Sample variance (ddof=1), 0 for fewer than two observations."""
    return _sample_dispersion(data, "var", axis)


def sample_standard_deviation(
    data: Union[pd.DataFrame, pd.Series], axis: Optional[int] = None
) -> Any:
    """Sample standard deviation (ddof=1), 0 for fewer than two observations."""
    return _sample_dispersion(data, "std", axis)


def _first_value(series: pd.Series) -> Any:
    """First element of a series, NaN when empty."""
    return series.iloc[0] if len(series) else np.nan


def _last_value(series: pd.Series) -> Any:
    """Last element of a series, NaN when empty."""
    return series.iloc[-1] if len(series) else np.nan


# Series-only reducers need an explicit per-row/column application when
# summarizing a DataFrame along an axis, since they take no ``axis`` argument.
_SERIES_ONLY_SUMMARY_REDUCERS: dict[str, Callable[[pd.Series], Any]] = {
    "Count": pd.Series.count,
    "Count Unique Values": pd.Series.nunique,
    "List Unique Values": list_unique_values,
    "First": _first_value,
    "Last": _last_value,
    "Count as Fraction of Total": pd.Series.count,
    "Count as Fraction of Rows": pd.Series.count,
    "Count as Fraction of Columns": pd.Series.count,
}


def summarize_frame(aggfunc: str, data: pd.DataFrame, axis: int) -> pd.Series:
    """Reduce a DataFrame along ``axis`` with the named pivot aggregation."""
    reducer = _SERIES_ONLY_SUMMARY_REDUCERS.get(aggfunc)
    if reducer is None:
        return pivot_v2_aggfunc_map[aggfunc](data, axis=axis)
    if data.shape[1 - axis] == 0:
        return pd.Series(dtype=object)
    return data.apply(reducer, axis=axis)


pivot_v2_aggfunc_map = {
    "Count": pd.Series.count,
    "Count Unique Values": pd.Series.nunique,
    "List Unique Values": list_unique_values,
    "Sum": pd.Series.sum,
    "Average": pd.Series.mean,
    "Median": pd.Series.median,
    "Sample Variance": sample_variance,
    "Sample Standard Deviation": sample_standard_deviation,
    "Minimum": pd.Series.min,
    "Maximum": pd.Series.max,
    "First": lambda series: series[:1],
    "Last": lambda series: series[-1:],
    "Sum as Fraction of Total": pd.Series.sum,
    "Sum as Fraction of Rows": pd.Series.sum,
    "Sum as Fraction of Columns": pd.Series.sum,
    "Count as Fraction of Total": pd.Series.count,
    "Count as Fraction of Rows": pd.Series.count,
    "Count as Fraction of Columns": pd.Series.count,
    CURRENCY_CONTEXT_AGGREGATION: union_currency_context,
}


def is_small_number(value: Any) -> bool:
    """
    Whether a cell takes the small-number format, as the browser decides it.

    ``formatColumnValue`` in ``plugin-chart-table`` switches formatter when
    ``Math.abs(value) < 1``, which only applies to numbers; booleans are not
    numbers there.

    The type check is not only about matching that: the percent metric branch
    is the one caller that does not test ``is_numeric_dtype`` first, so a
    percent metric column carrying a null or a text value reaches here, and
    ``float`` would raise on both. NaN and infinity need no check of their own,
    since ``abs`` leaves them outside the comparison just as ``Math.abs`` does.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return False
    return abs(float(value)) < 1


def configured_small_number_format(config: dict[str, Any]) -> Optional[str]:
    """
    The small-number format a column config sets, or ``None``.

    A cleared Select leaves a blank string behind, which the browser treats
    as unset.
    """
    return (config.get("d3SmallNumberFormat") or "").strip() or None


def is_strftime_expressible(d3_time_format: str) -> bool:
    """Whether ``strftime`` renders a d3 time format the way the browser does."""
    if LOCAL_TIME_PREFIX in d3_time_format:
        # ``TimeFormatterRegistry.get`` strips the marker before building the
        # formatter, so leaving it in would render it as literal text.
        return False
    directives = re.findall(r"%(.)", d3_time_format)
    if not directives:
        # Nothing for ``strftime`` to substitute, so it hands the string back
        # unchanged and every cell would read the format itself. This is also
        # what rejects the aliases the time format controls offer, which the
        # browser resolves to a formatter that picks a representation per value
        # rather than to a format string: ``smart_date`` ("Adaptive
        # formatting", ``SMART_DATE_ID`` in ``superset-ui-core/time-format``)
        # among them.
        return False
    if "%" in re.sub(r"%.", "", d3_time_format):
        # A ``%`` no directive consumed, as the trailing one in ``%Y%``. d3
        # drops it (``2021``) and ``strftime`` copies it (``2021%``), so the
        # two disagree even where every directive is shared. ``%%`` is not
        # this case: both read it as one escaped ``%``.
        return False
    return all(directive in SHARED_TIME_DIRECTIVES for directive in directives)


def format_time_column(df: pd.DataFrame, column: Any, d3_time_format: str) -> None:
    """Format a temporal column in place with an explicit d3 time format.

    The caller gates this on ``is_strftime_expressible``, so every directive in
    ``d3_time_format`` means the same thing here as it does in the browser, and
    strips the format first, because ``TimeFormatterRegistry.get`` trims before
    it builds the formatter. ``str.strip`` is not character-for-character
    ``String.prototype.trim``: a leading ``U+FEFF`` is trimmed in the browser
    and kept here, and ``U+001C``-``U+001F`` and ``U+0085`` the other way
    round. None of them is a directive, so a format carrying one renders apart
    from the chart by that character alone.

    A null is left as it is. Without the ``pd.notna`` guard it would not come
    out as the string ``"NaT"``: ``pd.NaT.strftime`` raises ``ValueError:
    NaTType does not support strftime``, so a single missing timestamp would
    fail the whole report.

    An aware value is read in UTC. ``createD3TimeFormatter`` builds the
    formatter with ``utcFormat`` unless the format asks for local time, which
    ``is_strftime_expressible`` rejects, whereas ``strftime`` would use the
    value's own offset and put a different instant in the report.
    """
    values = df[column]
    if isinstance(values.dtype, pd.DatetimeTZDtype):
        values = values.dt.tz_convert("UTC")
    df[column] = values.apply(
        lambda value: value.strftime(d3_time_format) if pd.notna(value) else value
    )


def format_column(
    df: pd.DataFrame,
    column: Any,
    d3_format: Optional[str],
    currency: dict[str, Any],
    detected_currency: Optional[str] = None,
    currency_context: Optional[pd.Series] = None,
    fallback_to_detected: bool = True,
    small_d3_format: Optional[str] = None,
    small_currency: Optional[dict[str, Any]] = None,
) -> None:
    """
    Format a column in place when a number or currency format is configured.

    ``detected_currency`` represents the query-wide single currency. When a
    parallel ``currency_context`` series is present, AUTO uses each row/cell's
    contributing currencies first. Mixed context renders a neutral number;
    empty context optionally falls back to query-wide detection.

    ``small_d3_format`` is the column's small-number format. The choice is per
    cell rather than per column, matching ``formatColumnValue``: a value below
    one in absolute value takes that format with the column config's own
    currency, exactly what ``getSmallNumberFormatter`` builds, and every other
    value keeps the column's normal format. An AUTO currency resolves against
    the row's context on both paths, since the browser passes the row data to
    either formatter.

    ``small_currency`` is the column config's ``currencyFormat`` as it stands,
    an absent one included, because the browser decides whether to build a
    currency formatter on the object rather than on its symbol.
    """
    if small_d3_format and small_currency is not None:
        # ``getSmallNumberFormatter`` builds a ``CurrencyFormatter`` from any
        # ``currencyFormat`` object, and that constructor strips ``$`` from the
        # format before the symbol is looked at, so a config whose currency was
        # cleared still drops the ``$``. Stripping it away entirely leaves an
        # empty format, which the browser's registry answers with its default
        # key. Without a ``currencyFormat`` object at all the browser builds a
        # plain number formatter, which honors the ``$``.
        small_d3_format = small_d3_format.replace("$", "") or SMART_NUMBER

    if d3_format or currency.get("symbol") or small_d3_format:
        if currency_context is None:
            resolved_currency = resolve_auto_currency(currency, detected_currency)
            format_value = partial(
                format_number_with_config, d3_format, resolved_currency
            )
            if small_d3_format:
                format_small = partial(
                    format_number_with_config, small_d3_format, small_currency or {}
                )
                df[column] = df[column].apply(
                    lambda value: (
                        format_small(value)
                        if is_small_number(value)
                        else format_value(value)
                    )
                )
                return
            df[column] = df[column].apply(format_value)
            return

        contexts = currency_context.reindex(df.index)

        def format_with_context(value: Any, context: Any) -> Any:
            if small_d3_format and is_small_number(value):
                # ``formatValue`` hands the row's data to the small-number
                # formatter too, so an AUTO currency there resolves against
                # that row's contributing currencies. That formatter never
                # sees the query-wide detection, hence no fallback to it.
                return format_number_with_config(
                    small_d3_format,
                    resolve_auto_currency(
                        small_currency or {},
                        None,
                        context,
                        fallback_to_detected=False,
                    ),
                    value,
                )
            return format_number_with_config(
                d3_format,
                resolve_auto_currency(
                    currency,
                    detected_currency,
                    context,
                    fallback_to_detected,
                ),
                value,
            )

        df[column] = [
            format_with_context(value, context)
            for value, context in zip(df[column], contexts, strict=True)
        ]


# Set by ``apply_client_processing`` so that its helpers share one build of
# ``datasource.data``, keyed by ``id(datasource)``. The datasource is kept in
# the value so the id cannot be reused while the memo is alive.
_datasource_data_memo: ContextVar[dict[int, tuple[Any, Any]] | None] = ContextVar(
    "_datasource_data_memo", default=None
)


@contextmanager
def _memoize_datasource_data() -> Iterator[None]:
    """Build each datasource's ``data`` payload at most once inside the block."""
    token = _datasource_data_memo.set({})
    try:
        yield
    finally:
        _datasource_data_memo.reset(token)


def _get_datasource_data(datasource: Union["BaseDatasource", "Query"]) -> Any:
    """Return ``datasource.data``, reusing an earlier build when memoized.

    ``data`` serializes every column and metric (and the database) on each
    access, so it is reused within one ``apply_client_processing`` call rather
    than rebuilt by every helper that reads a key from it.
    """
    memo = _datasource_data_memo.get()
    if memo is None:
        return datasource.data
    key = id(datasource)
    if key not in memo:
        memo[key] = (datasource, datasource.data)
    return memo[key][1]


def get_datasource_column_formats(
    datasource: Optional[Union["BaseDatasource", "Query"]],
) -> tuple[dict[str, str | None], dict[str, str]]:
    """Return saved metric formats and verbose labels from a datasource."""
    if not datasource:
        return {}, {}

    datasource_data = _get_datasource_data(datasource)
    return (
        datasource_data.get("column_formats") or {},
        datasource_data.get("verbose_map") or {},
    )


def get_datasource_currency_formats(
    datasource: Optional[Union["BaseDatasource", "Query"]],
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Return saved metric currencies and verbose labels from a datasource.

    The frontend derives ``datasource.currencyFormats`` from each metric's
    ``currency`` property in ``hydrateExplore.ts``. Report processing receives
    the raw datasource payload, so it performs the same derivation here.
    """
    from superset.utils.excel_display import metric_currency_formats

    if not datasource:
        return {}, {}

    datasource_data = _get_datasource_data(datasource)
    return (
        metric_currency_formats(datasource_data),
        datasource_data.get("verbose_map") or {},
    )


def get_datasource_currency_column(
    datasource: Optional[Union["BaseDatasource", "Query"]],
    df: pd.DataFrame,
) -> Optional[str]:
    """Return the currency-code column name as represented in ``df``."""
    if not datasource:
        return None

    datasource_data = _get_datasource_data(datasource)
    currency_column = datasource_data.get("currency_code_column")
    if not isinstance(currency_column, str):
        return None
    if currency_column in df.columns:
        return currency_column

    verbose_column = (datasource_data.get("verbose_map") or {}).get(
        currency_column, currency_column
    )
    return verbose_column if verbose_column in df.columns else None


def currency_context_value(value: Any) -> tuple[str, ...]:
    """Convert a truthy row currency value to frontend-compatible context."""
    try:
        if value is None or pd.isna(value) or not value:
            return ()
    except (TypeError, ValueError):
        return ()
    return (str(value),)


def build_pivot_currency_context(
    df: pd.DataFrame,
    currency_column: str,
    metrics: list[str],
    pivot_options: dict[str, Any],
) -> pd.DataFrame:
    """
    Pivot contributing currency sets through the same layout as metric values.

    This mirrors the frontend Pivot Table aggregators' ``currencySet``: every
    output cell, subtotal, and total carries the union of currencies from its
    contributing records while numeric aggregation remains unchanged.
    """
    currency_source = df.copy()
    row_context = currency_source[currency_column].map(currency_context_value)
    for metric in metrics:
        currency_source[metric] = row_context

    currency_pivot_options = {
        **pivot_options,
        "aggfunc": CURRENCY_CONTEXT_AGGREGATION,
        "metric_name_aggfunc": pivot_options["aggfunc"],
        # Cells here hold currency-code sets, not numbers, so a percent
        # transform would coerce them away.
        "show_values_as": None,
    }
    return pivot_df(currency_source, **currency_pivot_options)


def get_pivot_currency_format(form_data: dict[str, Any]) -> dict[str, Any]:
    """Return Pivot Table currency config from transformed or stored form data."""
    currency_format = form_data.get("currencyFormat") or form_data.get(
        "currency_format"
    )
    return currency_format if isinstance(currency_format, dict) else {}


def has_auto_currency_format(
    form_data: dict[str, Any],
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
) -> bool:
    """Return whether the Pivot Table has a global or per-metric AUTO format."""
    currency_formats = [
        get_pivot_currency_format(form_data),
        *merge_currency_formats(form_data, datasource).values(),
    ]
    return any(
        isinstance(currency, dict) and currency.get("symbol") == AUTO_CURRENCY
        for currency in currency_formats
    )


def merge_column_formats(
    form_data: dict[str, Any],
    datasource: Optional[Union["BaseDatasource", "Query"]],
) -> dict[str, str | None]:
    """Merge saved formats with truthy chart overrides using verbose labels."""
    saved_formats, verbose_map = get_datasource_column_formats(datasource)
    column_formats = {
        verbose_map.get(metric, metric): d3_format
        for metric, d3_format in saved_formats.items()
    }
    column_formats.update(
        {
            verbose_map.get(metric, metric): d3_format
            for metric, d3_format in (form_data.get("columnFormats") or {}).items()
            if d3_format
        }
    )
    return column_formats


def merge_currency_formats(
    form_data: dict[str, Any],
    datasource: Optional[Union["BaseDatasource", "Query"]],
) -> dict[str, dict[str, Any]]:
    """Merge saved metric currencies with chart overrides by verbose label."""
    saved_formats, verbose_map = get_datasource_currency_formats(datasource)
    currency_formats = {
        verbose_map.get(metric, metric): currency
        for metric, currency in saved_formats.items()
    }
    currency_formats.update(
        {
            verbose_map.get(metric, metric): currency
            for metric, currency in (form_data.get("currencyFormats") or {}).items()
            if isinstance(currency, dict) and currency.get("symbol")
        }
    )
    return currency_formats


def effective_show_values_as(form_data: dict[str, Any]) -> Optional[str]:
    """Return the ``showValuesAs`` percent mode the live chart actually renders.

    A result aggregation (any ``aggregateFunction`` recognized by
    ``RESULT_AGGREGATIONS`` on the frontend -- mirrored here by
    ``pivot_v2_aggfunc_map``'s keys) takes over the cell/summary computation
    on the frontend and hides the "Show values as" control in Explore (see
    ``aggregateFunction``'s ``visibility`` in controlPanel.tsx and
    ``resultFactory ?? fractionType`` in utilities.ts, where the result
    aggregation always wins). Hiding the control doesn't reset its stored
    value, so a percent choice made before switching to e.g. "Average" stays
    persisted; every export/report path has to ignore it the same way the
    chart does -- both when pivoting the data and when picking a cell format
    -- rather than apply a percent transform (or a percent number format)
    the live chart no longer shows.

    An unrecognized ``aggregateFunction`` (absent, the "Metric" sentinel, a
    stale pre-SIP-216 value this map doesn't know, or any other garbage) is
    *not* an active result aggregation to the frontend's own
    ``getResultAggregation`` lookup, which falls back to the metric
    definition -- and the stored percent mode -- for anything it doesn't
    recognize. Checking membership here instead of excluding only ``None``
    and ``"Metric"`` keeps this in sync with that fallback, rather than
    wrongly suppressing a percent mode the chart is still showing.
    """
    show_values_as = form_data.get("showValuesAs")
    if show_values_as not in SHOW_VALUES_AS_PERCENT_MODES:
        return None
    if form_data.get("aggregateFunction") in pivot_v2_aggfunc_map:
        return None
    return show_values_as


def pivot_table_v2(
    df: pd.DataFrame,
    form_data: dict[str, Any],
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
    apply_number_format: bool = True,
    detected_currency: Optional[str] = None,
) -> pd.DataFrame:
    """
    Pivot table v2.
    """
    verbose_map = (
        _get_datasource_data(datasource)["verbose_map"] if datasource else None
    )

    def frame_label(raw_name: str) -> str:
        """Return the name ``raw_name`` has in ``df``.

        Every result column is renamed through ``verbose_map`` before it gets
        here (by ``apply_client_processing`` for JSON, by
        ``QueryContextProcessor.get_data`` for CSV/XLSX), an adhoc metric's or
        column's own label included. Callers pass raw (unmapped) names so each
        is mapped exactly once, the way the frame was.
        """
        return verbose_map.get(raw_name, raw_name) if verbose_map else raw_name

    requested_metrics = form_data.get("metrics")
    # No metrics key and ``null`` always crash below, as does an empty list
    # once rows are grouped. An empty list with no row grouping still renders
    # (an empty pivot), so it is left alone.
    if requested_metrics is None or (
        not requested_metrics and form_data.get("groupbyRows")
    ):
        raise QueryObjectValidationError(__("A pivot table needs at least one metric"))

    metrics = [frame_label(name) for name in get_metric_names(requested_metrics)]
    # A non-additive metric makes the chart query every rollup level at once:
    # the leaf rows describe the table, the rest are its database-computed
    # totals.
    df, rollup_levels = split_grouping_sets_levels(df)
    percent_mode = effective_show_values_as(form_data)
    aggregate_function_raw = form_data.get("aggregateFunction")
    # "Metric" (the new result-aggregation control's default, meaning "use the
    # metric's own definition, no second aggregation pass") isn't a key in
    # pivot_v2_aggfunc_map -- it never needed to be, since this backend path
    # has no result-aggregation support yet (see #45215). Treat it, and any
    # other value this map doesn't recognize, the same way an absent field
    # always has been: fall back to "Sum".
    aggregate_function = aggregate_function_raw
    if aggregate_function not in pivot_v2_aggfunc_map:
        aggregate_function = "Sum"
    pivot_options: dict[str, Any] = {
        "rows": [
            frame_label(name) for name in get_column_names(form_data.get("groupbyRows"))
        ],
        "columns": [
            frame_label(name)
            for name in get_column_names(form_data.get("groupbyColumns"))
        ],
        "metrics": metrics,
        "aggfunc": aggregate_function,
        "transpose_pivot": bool(form_data.get("transposePivot")),
        "combine_metrics": bool(form_data.get("combineMetric")),
        "show_rows_total": bool(form_data.get("rowTotals")),
        "show_columns_total": bool(form_data.get("colTotals")),
        "apply_metrics_on_rows": form_data.get("metricsLayout") == "ROWS",
        "show_values_as": percent_mode,
        # Without a result aggregation the chart totals each metric by its own
        # definition: the total of a MAX metric is the highest cell, not their sum.
        "use_metric_reducers": aggregate_function_raw not in pivot_v2_aggfunc_map,
        "metric_rollup_reducers": {
            frame_label(name): reducer
            for name, reducer in get_metric_rollup_reducers(requested_metrics).items()
        },
        # The GROUPING() markers keep the raw labels (``verbose_map`` never
        # renames them), so key each level by the frame names its rows use.
        "rollup_levels": {
            frozenset(frame_label(name) for name in grouped): level
            for grouped, level in rollup_levels.items()
        },
    }

    # A row/column/metric label the request names but the query result does
    # not carry is a stale or malformed chart request: reject it up front so
    # it reads as a validation error, while a KeyError raised further down by
    # the pivot itself stays a server error that reaches the error logs.
    # Without rows or columns the frame is not pivoted, so nothing is looked up.
    dimensions = [*pivot_options["rows"], *pivot_options["columns"]]
    requested = [*dimensions, *metrics] if dimensions else []
    if missing := [
        label for label in dict.fromkeys(requested) if label not in df.columns
    ]:
        raise QueryObjectValidationError(
            __(
                "Invalid column or metric name: %(column)s",
                column=", ".join(str(label) for label in missing),
            )
        )

    pivoted = pivot_df(df, **pivot_options)
    if apply_number_format:
        if percent_mode:
            # A ratio has no currency and ignores per-metric value formats, the
            # same way the client skips `formattedAggregators` while a fraction
            # is active.
            return apply_pivot_number_formats(
                pivoted,
                form_data,
                detected_currency,
                datasource,
                force_number_format=PERCENT_1_POINT,
            )
        currency_context = None
        if (
            pivot_options["aggfunc"] not in PIVOT_AGGREGATIONS_WITHOUT_CURRENCY_CONTEXT
            and has_auto_currency_format(form_data, datasource)
            and (currency_column := get_datasource_currency_column(datasource, df))
        ):
            currency_context = build_pivot_currency_context(
                df,
                currency_column,
                metrics,
                pivot_options,
            )
        return apply_pivot_number_formats(
            pivoted,
            form_data,
            detected_currency,
            datasource,
            currency_context,
        )
    return pivoted


def apply_pivot_number_formats(
    df: pd.DataFrame,
    form_data: dict[str, Any],
    detected_currency: Optional[str] = None,
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
    currency_context: Optional[pd.DataFrame] = None,
    force_number_format: Optional[str] = None,
) -> pd.DataFrame:
    """
    Apply `valueFormat`/`columnFormats` and currency config to pivot values.

    The metric name is the first column level, or the last when `combineMetric`
    moves it there; in the ROWS metrics layout it is on the index instead.
    Per-metric overrides fall back to the global value format.

    `force_number_format` applies one d3 format to every metric and drops the
    currency config, for values whose configured format no longer applies.
    """
    value_format = form_data.get("valueFormat")
    column_formats = merge_column_formats(form_data, datasource)
    currency_format = get_pivot_currency_format(form_data)
    currency_formats = merge_currency_formats(form_data, datasource)
    if force_number_format:
        value_format = force_number_format
        column_formats = {}
        currency_format = {}
        currency_formats = {}
        currency_context = None
    metric_level = -1 if form_data.get("combineMetric") else 0
    metrics_on_rows = form_data.get("metricsLayout") == "ROWS"

    if metrics_on_rows:
        df = df.T
        if currency_context is not None:
            currency_context = currency_context.T

    for column in df.columns:
        metric = column[metric_level] if isinstance(column, tuple) else column
        column_currency_context = (
            currency_context[column]
            if currency_context is not None and column in currency_context.columns
            else None
        )
        column_number_format = column_formats.get(metric) or value_format
        column_currency = currency_formats.get(metric) or currency_format
        if not column_number_format and not column_currency.get("symbol"):
            # The frontend Pivot Table formatter falls back to SMART_NUMBER when
            # neither a value format nor a currency is configured
            # (``getNumberFormatter``'s default key), so unconfigured metric
            # cells must not be left raw.
            column_number_format = SMART_NUMBER
        if not pd.api.types.is_numeric_dtype(df[column]):
            # The types of the payload are per column, and dates share theirs with
            # blank totals or, when metrics are on the rows, with numbers.
            df[column] = df[column].map(_date_text)
        format_column(
            df,
            column,
            column_number_format,
            column_currency,
            detected_currency,
            column_currency_context,
        )

    return df.T if metrics_on_rows else df


def time_comparison_shifts(form_data: dict[str, Any]) -> list[Any]:
    """The saved time shifts, as ``ensureIsArray`` reads them."""
    shifts = form_data.get("time_compare")
    if shifts is None:
        return []
    if isinstance(shifts, (list, tuple)):
        return list(shifts)
    return [shifts]


def is_using_time_comparison(form_data: dict[str, Any]) -> bool:
    """
    Whether the Table plugins derive time-comparison columns.

    Mirrors ``isUsingTimeComparison`` in
    ``plugin-chart-table/src/transformProps.ts``, which the AG Grid plugin
    repeats verbatim. Both conditions after the shift are read straight off the
    form data: ``transformProps`` does not infer ``query_mode`` the way
    ``buildQuery`` does, and ``comparison_type``'s ``values`` default lives in
    the control rather than in the chart code, so a chart that saved neither
    derives nothing in the browser either.
    """
    return bool(
        time_comparison_shifts(form_data)
        and form_data.get("query_mode") == "aggregate"
        and form_data.get("comparison_type") == "values"
    )


def comparison_suffix(form_data: dict[str, Any]) -> Optional[str]:
    """
    The offset whose columns the derivation reads, or ``None`` for no shift.

    Mirrors ``timeOffsets[0]``: the shifts naming a period come first in the
    order they were saved, a ``custom`` shift contributes its start date and an
    ``inherit`` shift the literal ``inherit``, and only the first entry is read.
    """
    shifts = time_comparison_shifts(form_data)
    offsets: list[Any] = [
        shift for shift in shifts if shift not in ("custom", "inherit")
    ]
    if "custom" in shifts:
        offsets.append(form_data.get("start_date_offset"))
    if "inherit" in shifts:
        offsets.append("inherit")
    if not offsets:
        return None
    # The offset is interpolated into a template string before
    # ``String.prototype.includes`` ever sees it, so a ``custom`` shift saved
    # without a start date is compared as the text ``undefined`` rather than
    # suppressing the derivation. It matches no column, every comparison value
    # reads as zero, and that is what the browser shows.
    return "undefined" if offsets[0] is None else str(offsets[0])


def comparison_value(value: Any) -> Any:
    """
    A comparison operand with the browser's ``|| 0`` applied.

    Every read in ``processComparisonDataRecords`` is ``|| 0``, so a null, a
    missing column and a NaN are all zero before any branch inspects the
    operand. ``bool(float("nan"))`` is ``True`` in Python while ``NaN`` is
    falsy in JavaScript, which is why the coercion cannot be left to ``or``.
    """
    return 0 if value is None or pd.isna(value) else value


def percent_difference(original: Any, comparison: Any) -> float:
    """
    ``calculateDifferences``' percent difference, which is a ratio not a percent.

    A zero operand short-circuits to a whole step in the direction of the
    change rather than dividing, and the denominator is an absolute value, so
    the ratio always has the sign of ``original - comparison``: a positive
    metric against a negative comparison grows the ratio instead of flipping
    its sign, and a loss measured against zero is a decrease.
    """
    if not original and not comparison:
        return 0
    if not original or not comparison:
        return 1 if original - comparison > 0 else -1
    return (original - comparison) / abs(comparison)


def holds_only_numbers(series: pd.Series) -> bool:
    """
    Whether every value is a number or null, as ``isNumeric`` decides it.

    ``transformProps`` treats a column as a metric only when ``typeof`` says
    each of its values is a number, nulls apart, so a metric returning strings
    is presented as a plain column instead. ``is_numeric_dtype`` answers a
    different question and disagrees in both directions: it is true of a
    boolean column, which ``typeof`` calls a boolean, and false of an all-null
    object column, which has no value to disqualify it.
    """
    for value in series:
        if value is None:
            continue
        # A list or an array is ruled out before ``pd.isna`` is asked about it,
        # because the answer comes back elementwise and more than one element
        # has no single truth value. ``typeof`` calls such a cell an object,
        # which is not a number either way.
        if pd.api.types.is_list_like(value):
            return False
        if pd.isna(value):
            continue
        if isinstance(value, bool) or isinstance(value, np.bool_):
            return False
        if not isinstance(value, (int, float, Decimal, np.integer, np.floating)):
            return False
    return True


def comparison_column_config(
    label: str,
    parent: str,
    column_config: dict[str, Any],
) -> dict[str, Any]:
    """
    The per-column overrides saved against a derived column.

    Mirrors ``getComparisonColConfig``. The Main column is looked up three ways
    because its label is translated: a config saved while the browser ran in
    another locale is keyed by that locale's word, and the untranslated ``Main``
    is tried as well.
    """
    keys = [f"{label} {parent}"]
    if label in ("Main", __("Main")):
        keys += [f"Main {parent}", f"{__('Main')} {parent}"]
    for key in keys:
        if column_config.get(key):
            return column_config[key]
    return {}


def comparison_column_format(
    label: str,
    name: Any,
    column_config: dict[str, Any],
    parent_config: dict[str, Any],
    parent_saved_format: Optional[str],
    parent_saved_currency: dict[str, Any],
    parent_is_percent_metric: bool,
) -> tuple[Optional[str], dict[str, Any]]:
    """
    The number format and currency a derived column is rendered with.

    Mirrors ``getComparisonColFormatter``, which resolves each of the four
    separately: a format or currency saved against one of them applies to that
    one alone, and the others fall back to the parent metric's own formatter.

    A format configured anywhere above the ``%`` column is applied to it as it
    stands, because that column holds a ratio rather than a percentage, and
    only its default scales one. The fallback to the parent reaches the
    parent's ``column_config`` but not its saved datasource format, so the two
    ways of formatting a metric do not agree on what the percent column shows.
    """
    own_config = comparison_column_config(label, name, column_config)
    own_currency = own_config.get("currencyFormat") or {}
    number_format = own_config.get("d3NumberFormat") or parent_config.get(
        "d3NumberFormat"
    )

    if label == "%":
        return number_format or PERCENT_3_POINT, {}

    if number_format or own_currency.get("symbol"):
        return (
            number_format or parent_saved_format,
            own_config.get("currencyFormat") or parent_saved_currency,
        )

    parent_format = parent_config.get("d3NumberFormat") or parent_saved_format
    if parent_is_percent_metric:
        # A percent metric's formatter carries no currency, and everything
        # derived from it inherits that.
        return parent_format or PERCENT_3_POINT, {}

    parent_currency = (
        parent_config["currencyFormat"]
        if (parent_config.get("currencyFormat") or {}).get("symbol")
        else parent_saved_currency
    )
    if not parent_format and not parent_currency.get("symbol"):
        # Only a metric gets a default formatter, and SMART_NUMBER is what
        # ``getNumberFormatter`` answers an unset format with.
        parent_format = SMART_NUMBER
    return parent_format, parent_currency


def derive_comparison_columns(
    df: pd.DataFrame,
    suffix: str,
    metric_labels: set[str],
    percent_metric_labels: set[str],
    raw_by_label: dict[Any, Any],
    numeric_coltypes: set[Any],
) -> tuple[pd.DataFrame, dict[Any, tuple[str, Any, Any]]]:
    """
    Replace each comparison metric with the four columns the chart shows.

    Mirrors ``processComparisonColumns`` and ``processComparisonDataRecords``
    taken together, which agree on what survives:

    * a column whose name contains the offset is dropped. That is a substring
      test rather than a suffix one, and it is applied to dimensions as well,
      so a column whose own name happens to contain the offset's text goes
      with the offset's columns.
    * a metric or percent metric the offset does not name, holding numbers, is
      replaced in place by ``Main``, ``#``, ``△`` and ``%``.
    * a metric whose values are not numbers is not treated as a metric at all
      and survives as a plain column, while a percent metric that is not
      numeric is dropped, having no such branch to fall into.
    * everything else keeps the position it arrived in.

    Columns belonging to a second or later shift are left exactly as they came,
    because only the first offset is ever read.

    The returned mapping says, for each derived column, which of the four it is
    and which column it came from, since both decide how it is formatted.
    """
    main = __("Main")
    order: list[Any] = []
    columns: dict[Any, Any] = {}
    derived: dict[Any, tuple[str, Any, Any]] = {}

    for column in df.columns:
        name = raw_by_label.get(column, column)
        if suffix in str(name):
            continue

        is_metric = column in metric_labels and holds_only_numbers(df[column])
        is_percent_metric = column in percent_metric_labels

        if (is_metric or is_percent_metric) and column in numeric_coltypes:
            original = df[column].map(comparison_value)
            # A percent metric is emitted under a ``%``-prefixed label and its
            # offset column carries that prefix too, so appending the offset to
            # the name already in the frame finds either kind.
            companion = f"{name}__{suffix}"
            # An offset column holding anything but numbers cannot be
            # subtracted from the metric, so it is read as absent, which is
            # the zero the browser's ``|| 0`` already gives a comparison value
            # that is not there. The two columns are one metric over two
            # windows, so a query cannot really return them with different
            # types, but the arithmetic below raises rather than coerces the
            # way JavaScript would, and a report must not fail over it.
            comparison = (
                df[companion].map(comparison_value)
                if companion in df.columns and holds_only_numbers(df[companion])
                else pd.Series(0, index=df.index)
            )
            ratios = pd.Series(
                [
                    percent_difference(left, right)
                    for left, right in zip(original, comparison, strict=True)
                ],
                index=df.index,
            )
            for label, series in (
                (main, original),
                ("#", comparison),
                ("△", original - comparison),
                ("%", ratios),
            ):
                derived_name = f"{label} {column}"
                order.append(derived_name)
                columns[derived_name] = series
                derived[derived_name] = (label, name, column)
            continue

        if not is_metric and not is_percent_metric:
            order.append(column)
            columns[column] = df[column]

    return pd.DataFrame(columns, columns=order, index=df.index), derived


def table(
    df: pd.DataFrame,
    form_data: dict[str, Any],
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
    apply_number_format: bool = True,
    detected_currency: Optional[str] = None,
) -> pd.DataFrame:
    """
    Table.
    """
    if not apply_number_format:
        return df

    saved_formats, verbose_map = get_datasource_column_formats(datasource)
    saved_currency_formats, _ = get_datasource_currency_formats(datasource)
    currency_column = get_datasource_currency_column(datasource, df)
    row_currency_context = (
        df[currency_column].map(currency_context_value) if currency_column else None
    )
    column_config = form_data.get("column_config") or {}
    # ``ColumnConfigControl`` offers the small-number format for both table
    # plugins, and both paint it for cells below one, so a report applies it
    # the same way rather than leaving the format alone.

    def label_of(name: str) -> str:
        """Return the column label as it appears in ``df`` (verbose-renamed)."""
        return name if name in df.columns else verbose_map.get(name, name)

    # Index the per-column overrides by the label present in ``df`` so numeric
    # and metric columns can be looked up while iterating the frame.
    number_format_by_label = {
        label_of(name): fmt for name, fmt in saved_formats.items()
    }
    currency_by_label = {
        label_of(name): currency for name, currency in saved_currency_formats.items()
    }
    config_by_label = {label_of(name): config for name, config in column_config.items()}
    metric_labels = {
        label_of(name) for name in get_metric_names(form_data.get("metrics"))
    }
    # Percent metric columns are emitted with a leading ``%`` and are not
    # verbose-renamed, so match them by that prefixed label.
    percent_metric_labels = {
        f"%{name}"
        for name in get_metric_names(form_data.get("percent_metrics"))
        if f"%{name}" in df.columns
    }

    # The chart does not render a comparison query's metric and offset columns.
    # It replaces each metric with the four columns the derivation produces, so
    # a report that leaves the frame as the query returned it shows neither the
    # same columns nor the same numbers.
    derived_columns: dict[Any, tuple[str, Any, Any]] = {}
    if is_using_time_comparison(form_data) and (suffix := comparison_suffix(form_data)):
        # The derivation reads the offset off the column names, which are the
        # query's own labels, while the frame has been renamed to the verbose
        # ones. Only a rename that happened is inverted: a verbose label that
        # is also some other column's query label is left alone, the same
        # hazard ``apply_client_processing`` avoids when it renames.
        raw_by_label = {
            label: name
            for name, label in verbose_map.items()
            if label in df.columns and name not in df.columns
        }
        # ``isNumeric`` on a column is the generic type the backend sent with
        # the results, and ``query_actions`` builds that from
        # ``extract_dataframe_dtypes``, so asking the same function the same
        # question answers it the way the browser was answered. It reads the
        # datasource's own column and metric types for a column it can name,
        # which is why it is asked about the query's labels rather than the
        # verbose ones the frame carries.
        numeric_coltypes = {
            column
            for column, coltype in zip(
                df.columns,
                extract_dataframe_dtypes(
                    df.set_axis(
                        [raw_by_label.get(column, column) for column in df.columns],
                        axis=1,
                    ),
                    datasource,
                ),
                strict=True,
            )
            if coltype == GenericDataType.NUMERIC
        }
        df, derived_columns = derive_comparison_columns(
            df,
            suffix,
            metric_labels,
            percent_metric_labels,
            raw_by_label,
            numeric_coltypes,
        )

    # Mirror the Table plugin's per-column formatter selection in
    # ``plugin-chart-table/src/transformProps.ts``: percent metrics default to
    # PERCENT_3_POINT, every (numeric) metric gets a formatter that defaults to
    # SMART_NUMBER, and other numeric columns are only formatted when an explicit
    # format or currency is configured. Dimension and non-numeric columns are
    # left untouched, matching the browser.
    for column in df.columns:
        if column in derived_columns:
            label, name, parent = derived_columns[column]
            # ``processComparisonColumns`` gives each derived column only the
            # config saved against it, and ``formatColumnValue`` builds the
            # small-number formatter from that config. A small-number format
            # on the parent metric does not reach the four.
            own_config = comparison_column_config(label, name, column_config)
            format_column(
                df,
                column,
                *comparison_column_format(
                    label,
                    name,
                    column_config,
                    config_by_label.get(parent) or {},
                    number_format_by_label.get(parent),
                    currency_by_label.get(parent) or {},
                    parent in percent_metric_labels,
                ),
                detected_currency,
                row_currency_context,
                fallback_to_detected=False,
                small_d3_format=configured_small_number_format(own_config),
                small_currency=own_config.get("currencyFormat"),
            )
            continue

        config = config_by_label.get(column) or {}

        # Mirror the Table plugin's first formatter branch
        # (``if (isTime || config.d3TimeFormat)`` in ``transformProps.ts``):
        # an explicit per-column ``d3TimeFormat`` formats a temporal column and
        # takes precedence over number formatting. Scoped to a datetime column
        # carrying a format every directive of which ``strftime`` reads the same
        # way. A column of another dtype has no ``strftime`` to call, and the
        # bare ``isTime`` fallback, the ``tableTimestampFormat`` default,
        # adaptive granularity and string temporal columns are left to a
        # follow-up: they need a full server-side d3-time-format port rather
        # than ``strftime``.
        # ``TimeFormatterRegistry.get`` trims the format before building the
        # formatter while d3 itself does not, so ``utcFormat(" %Y ")`` returns
        # ``" 2024 "`` and without the strip the report keeps padding the chart
        # dropped. One that is only whitespace strips to empty and falls
        # through unformatted, like one whose directives cannot be reproduced.
        time_format = (config.get("d3TimeFormat") or "").strip()
        if (
            time_format
            and is_strftime_expressible(time_format)
            and pd.api.types.is_datetime64_any_dtype(df[column])
        ):
            format_time_column(df, column, time_format)
            continue

        configured_currency = config.get("currencyFormat") or {}
        # The small-number formatter is built from this object whether or not a
        # symbol survived in it, so an absent one has to stay distinguishable
        # from a cleared one.
        small_currency = config.get("currencyFormat")
        number_format = config.get("d3NumberFormat") or number_format_by_label.get(
            column
        )
        currency = (
            configured_currency
            if configured_currency.get("symbol")
            else currency_by_label.get(column) or {}
        )
        # The small-number format has no dataset-level counterpart, and the
        # browser pairs it with the column config's own currency rather than
        # the resolved one, so both come straight from ``config``.
        small_number_format = configured_small_number_format(config)

        is_number = pd.api.types.is_numeric_dtype(df[column])

        if column in percent_metric_labels:
            # A percent metric's own formatter never carries a currency, but
            # ``getSmallNumberFormatter`` still builds one from the column
            # config, so the small-number cells need the row's context too.
            format_column(
                df,
                column,
                number_format or PERCENT_3_POINT,
                {},
                currency_context=row_currency_context,
                small_d3_format=small_number_format,
                small_currency=small_currency,
            )
        elif (column in metric_labels and is_number) or (
            is_number
            and (number_format or currency.get("symbol") or small_number_format)
        ):
            # Only a metric falls back to SMART_NUMBER, the way
            # ``transformProps`` only builds a default formatter for one. A
            # plain numeric column configured with just a small-number format
            # keeps its other cells unformatted, as the browser does.
            if (
                column in metric_labels
                and not number_format
                and not currency.get("symbol")
            ):
                number_format = SMART_NUMBER
            format_column(
                df,
                column,
                number_format,
                currency,
                detected_currency,
                row_currency_context,
                fallback_to_detected=False,
                small_d3_format=small_number_format,
                small_currency=small_currency,
            )

    return df


post_processors = {
    "pivot_table_v2": pivot_table_v2,
    "table": table,
    # The AG Grid table plugin picks each column's formatter with the Table
    # plugin's ``transformProps`` logic and the same ``column_config`` keys:
    # ``d3NumberFormat``, then the saved format, then the currency, then
    # PERCENT_3_POINT or SMART_NUMBER. That selection is what the two plugins
    # share, so a report on one is formatted by the same post-processor. The
    # cells themselves are painted by the AG Grid ``valueFormatter``, which
    # calls the column's own formatter; ``formatColumnValue`` only labels
    # drill-to-detail. The query-building side pairs the two viz types the same
    # way.
    AG_GRID_TABLE: table,
}


def _write_excel_explore_export(
    df: pd.DataFrame,
    form_data: dict[str, Any],
    viz_type: Optional[str],
    include_index: bool,
    number_format: Optional[str],
    export_kwargs: Mapping[str, Any],
    verbose_map: Optional[Mapping[str, Any]] = None,
    datasource_data: Optional[Mapping[str, Any]] = None,
) -> bytes:
    """Write an Explore XLSX with formats, bars, and small-frame custom rules."""
    from superset.utils.excel_conditional import write_explore_xlsx
    from superset.utils.excel_display import attach_datasource_formats

    merged = attach_datasource_formats(form_data, datasource_data)
    if viz_type:
        merged["viz_type"] = viz_type
    return write_explore_xlsx(
        df,
        merged,
        include_index=include_index,
        number_format=number_format,
        export_kwargs=export_kwargs,
        verbose_map=verbose_map,
    )


def _is_default_index_column(series: pd.Series) -> bool:
    return series.tolist() == list(range(len(series)))


def csv_read_options(csv_export_config: dict[str, Any]) -> dict[str, Any]:
    """
    The ``read_csv`` quoting options that parse a CSV written under ``CSV_EXPORT``.

    ``QueryContextProcessor.get_data`` writes the CSV with every ``CSV_EXPORT``
    key. A configured quote character has to be read with the same character, or
    a quoted cell holding the separator splits. ``QUOTE_NONE`` quotes nothing,
    and ``df_to_escaped_csv`` escapes the separator instead, so the reader quotes
    nothing either and takes the configured ``escapechar``, or a backslash, as an
    escape.
    """
    if csv_export_config.get("quoting") == QUOTE_NONE:
        return {
            "quoting": QUOTE_NONE,
            "escapechar": csv_export_config.get("escapechar") or "\\",
        }
    return {"quotechar": csv_export_config.get("quotechar", '"')}


def _read_excel_for_client_processing(
    data: bytes,
    form_data: dict[str, Any],
    verbose_map: Optional[dict[str, str]] = None,
) -> pd.DataFrame:
    df = pd.read_excel(BytesIO(data))
    if len(df.columns) == 0:
        return df

    first_column = df.columns[0]
    expected_columns: set[str] = {
        *get_column_names(form_data.get("columns")),
        *get_column_names(form_data.get("all_columns")),
        *get_column_names(form_data.get("groupby")),
        *get_column_names(form_data.get("groupbyRows")),
        *get_column_names(form_data.get("groupbyColumns")),
        *get_metric_names(form_data.get("metrics")),
        *(f"%{name}" for name in get_metric_names(form_data.get("percent_metrics"))),
    }
    # Query exports can already carry display labels rather than selection names.
    if verbose_map:
        expected_columns |= {
            verbose_map.get(column, column) for column in expected_columns
        }

    header = str(first_column)
    # The writer puts a quote before a label that looks like a formula.
    if header in expected_columns or header.removeprefix("'") in expected_columns:
        return df

    if _is_default_index_column(df.iloc[:, 0]):
        return df.iloc[:, 1:].reset_index(drop=True)

    return df.set_index(first_column)


def payload_coltypes(
    df: pd.DataFrame,
    datasource: Optional[Union["BaseDatasource", "Query"]],
) -> list[GenericDataType]:
    """The payload's column types, reporting a text-rendered column as text.

    ``extract_dataframe_dtypes`` lets the dataset's ``is_dttm`` flag decide the
    type, so a temporal column a post-processor has rendered as text is still
    reported as ``TEMPORAL``. ``chart_data_to_dataframe`` casts every
    ``TEMPORAL`` column back to ``datetime64[ms]`` to build the notification
    table, which would re-parse those strings and lose the configured format,
    and would read ``02/01/2024`` month-first while reading ``15/01/2024``
    day-first.

    Only a column whose values really are strings is reported differently. The
    XLSX path hands these types to ``apply_column_types`` to get date cells out
    of a frame whose dates are still dates, and that frame is untouched here.

    Nulls are dropped before the values are read. ``format_time_column`` leaves
    them in place, and ``infer_dtype`` counts a ``NaT`` as a value of its own
    type rather than one ``skipna`` drops, so it calls a formatted column
    holding one ``"mixed"``. A column of nothing but nulls reads as neither
    text nor mixed and keeps whatever type the dataset gives it.

    The index is positional because ``extract_dataframe_dtypes`` walks the
    frame the same way, so the two line up even where a label repeats.
    """
    coltypes = extract_dataframe_dtypes(df, datasource)
    return [
        GenericDataType.STRING
        if coltype == GenericDataType.TEMPORAL
        and pd.api.types.infer_dtype(df.iloc[:, index].dropna(), skipna=False)
        == "string"
        else coltype
        for index, coltype in enumerate(coltypes)
    ]


def _pivot_by_query_name(
    df: pd.DataFrame,
    form_data: dict[str, Any],
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
    apply_number_format: bool = True,
    detected_currency: Optional[str] = None,
) -> pd.DataFrame:
    """
    Pivot a frame whose columns have the names of the query, then label the result.

    ``pivot_table_v2`` finds each field by its display label. Two fields can share
    a label, while the names in a query are unique.
    """
    data = _get_datasource_data(datasource) if datasource else {"verbose_map": {}}
    labels = data["verbose_map"]
    unlabelled = cast(
        "BaseDatasource", SimpleNamespace(data={**data, "verbose_map": {}})
    )
    pivoted = pivot_table_v2(
        df, form_data, unlabelled, apply_number_format, detected_currency
    )

    metric_axis = "index" if form_data.get("metricsLayout") == "ROWS" else "columns"
    metric_level = -1 if form_data.get("combineMetric") else 0
    pivoted = pivoted.rename(labels, axis=metric_axis, level=metric_level)
    # The names of the row fields are the header of an exported index.
    pivoted.index.names = [labels.get(name, name) for name in pivoted.index.names]
    return pivoted


def _unique_json_keys(labels: list[Any]) -> list[Any]:
    """
    Number the labels that repeat, since a JSON object keeps one value per key.

    The labels as displayed are in the ``colnames`` and ``indexnames`` of the query.
    """
    keys: list[Any] = []
    used: set[str] = set()
    for label in labels:
        key, count = label, 1
        while str(key) in used:
            count += 1
            key = f"{label} ({count})"
        used.add(str(key))
        keys.append(key)
    return keys


@event_logger.log_this
def apply_client_processing(
    result: dict[Any, Any],
    form_data: Optional[dict[str, Any]] = None,
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
) -> dict[Any, Any]:
    with _memoize_datasource_data():
        return _apply_client_processing(result, form_data, datasource)


def _apply_client_processing(  # noqa: C901
    result: dict[Any, Any],
    form_data: Optional[dict[str, Any]] = None,
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
) -> dict[Any, Any]:
    form_data = form_data or {}

    viz_type = form_data.get("viz_type")
    if is_tree_query_mode(form_data):
        return result
    if viz_type not in post_processors:
        return result

    post_processor = post_processors[viz_type]

    for query in result["queries"]:
        if query["result_format"] not in (rf.value for rf in ChartDataResultFormat):
            raise Exception(  # pylint: disable=broad-exception-raised
                f"Result format {query['result_format']} not supported"
            )

        if (
            viz_type == AG_GRID_TABLE
            and query["result_format"] != ChartDataResultFormat.JSON
        ):
            # Only a JSON result is rewritten for this viz type, so for CSV and
            # XLSX everything below is work whose output nothing reads.
            # ``query["data"]`` goes back out as it came in, and the
            # ``colnames``/``coltypes``/``rowcount`` the parse would set have no
            # reader for these formats: ``apply_column_types`` is in the XLSX
            # branch this viz type never reaches, and the notification table
            # fetches its own JSON result rather than reading them off an
            # attachment.
            #
            # Parsing anyway can only lose. A round trip through ``read_csv``
            # and the writer below is not exact for every ``CSV_EXPORT``, and a
            # large workbook also spends seconds in ``read_excel`` for a frame
            # that is thrown away.
            continue

        data = query["data"]

        csv_export_config = current_app.config.get("CSV_EXPORT", {})

        if query["result_format"] == ChartDataResultFormat.CSV and isinstance(
            data, bytes
        ):
            # QueryContextProcessor.get_data encodes CSV `data` to bytes using
            # the configured CSV_EXPORT encoding (default utf-8), matching
            # the encoding SQL Lab's own CSV export uses -- decode with that
            # same encoding rather than assuming `data` is already a `str`.
            # Decode before the empty-data check below so whitespace-only
            # payloads (e.g. a columnless frame serialized as a bare
            # newline) are caught rather than reaching `pd.read_csv` and
            # raising `EmptyDataError`.
            data = data.decode(csv_export_config.get("encoding", "utf-8"))

        if isinstance(data, str):
            data = data.strip()

        if not data:
            # do not try to process empty data
            continue

        sep = csv_export_config.get("sep", ",")
        decimal = csv_export_config.get("decimal", ".")

        if query["result_format"] == ChartDataResultFormat.JSON:
            df = pd.DataFrame.from_dict(data)
        elif query["result_format"] == ChartDataResultFormat.CSV:
            # Use custom NA values configuration for
            # reports to avoid unwanted conversions
            # This allows users to control which values should be treated as null/NA
            na_values = current_app.config["REPORTS_CSV_NA_NAMES"]
            df = pd.read_csv(
                StringIO(data),
                keep_default_na=na_values is None,
                na_values=na_values,
                sep=sep,
                decimal=decimal,
                **csv_read_options(csv_export_config),
            )
        elif query["result_format"] == ChartDataResultFormat.XLSX:
            df = _read_excel_for_client_processing(
                data,
                form_data,
                _get_datasource_data(datasource)["verbose_map"] if datasource else None,
            )

        if len(df.index) == 0:
            # An export with headers but no rows is passed through unprocessed:
            # the pivot post-processor assumes at least one row (pivoting drops
            # the metric columns of an empty frame and then fails to select them).
            continue

        # Serialized exports already carry labels from QueryContextProcessor.get_data.
        # Remapping those labels can mistake them for another column's raw name.
        if datasource and query["result_format"] == ChartDataResultFormat.JSON:
            df.rename(
                columns=_get_datasource_data(datasource)["verbose_map"], inplace=True
            )

        process = post_processor
        names = query.get("colnames") or []
        if viz_type == "pivot_table_v2" and len(names) == len(df.columns):
            # A file does not keep every label as it is: the writer escapes one that
            # looks like a formula, and pandas numbers repeated ones when reading.
            # The columns still are in the order of the query.
            labels = (
                _get_datasource_data(datasource)["verbose_map"] if datasource else {}
            )
            df.columns = pd.Index([labels.get(name, name) for name in names])
            if not df.columns.is_unique:
                df.columns = names
                process = _pivot_by_query_name

        apply_number_format = query["result_format"] == ChartDataResultFormat.JSON
        processed_df = process(
            df,
            form_data,
            datasource,
            apply_number_format,
            query.get("detected_currency"),
        )

        query["colnames"] = list(processed_df.columns)
        query["indexnames"] = list(processed_df.index)
        query["coltypes"] = payload_coltypes(processed_df, datasource)
        query["rowcount"] = len(processed_df.index)

        # Check if the DataFrame has a default RangeIndex, which should not be shown
        show_default_index = not isinstance(processed_df.index, pd.RangeIndex)

        # Flatten hierarchical columns since they are represented as
        # `Tuple[str]`. Otherwise encoding to JSON later will fail because
        # maps cannot have tuples as their keys in JSON.
        processed_df.columns = [
            (
                " ".join(str(name) for name in column).strip()
                if isinstance(column, tuple)
                else column
            )
            for column in processed_df.columns
        ]

        if query["result_format"] == ChartDataResultFormat.JSON:
            # JSON object keys must be strings, so a hierarchical (multi-level)
            # row index has to be flattened into a single string per row.
            processed_df.index = [
                (
                    " ".join(str(name) for name in index).strip()
                    if isinstance(index, tuple)
                    else index
                )
                for index in processed_df.index
            ]
        elif (
            isinstance(processed_df.index, pd.MultiIndex)
            and processed_df.index.nlevels > 1
        ):
            # For tabular formats (CSV/XLSX) keep each "Rows" field as its own
            # column instead of collapsing them into a single joined string.
            # Previously, when a pivot table had multiple "Rows" fields, they
            # were merged into a single column on export; pandas natively
            # writes a MultiIndex as one column per level when serializing to
            # CSV/Excel. See: https://github.com/apache/superset/issues/32369
            processed_df.index.names = [
                name if name is not None else "" for name in processed_df.index.names
            ]
        else:
            processed_df.index = pd.Index(
                [
                    (
                        " ".join(str(name) for name in index).strip()
                        if isinstance(index, tuple)
                        else index
                    )
                    for index in processed_df.index
                ],
                name=processed_df.index.name,
            )

        if query["result_format"] == ChartDataResultFormat.JSON:
            processed_df.columns = _unique_json_keys(list(processed_df.columns))
            processed_df.index = _unique_json_keys(list(processed_df.index))
            query["data"] = processed_df.to_dict()
        elif query["result_format"] == ChartDataResultFormat.CSV:
            # Route through the formula-escaping CSV writer, consistent with the
            # other CSV export paths (viz, query context, SQL Lab export), while
            # applying CSV_EXPORT config for consistent CSV formatting.
            query["data"] = csv.df_to_escaped_csv(
                processed_df,
                index=show_default_index,
                **current_app.config["CSV_EXPORT"],
            )
        elif query["result_format"] == ChartDataResultFormat.XLSX:
            excel.apply_column_types(processed_df, query["coltypes"])
            include_index = show_default_index
            ds_data = (
                _get_datasource_data(datasource) if datasource is not None else None
            )
            if not isinstance(ds_data, dict):
                ds_data = None
            query["data"] = _write_excel_explore_export(
                processed_df,
                form_data,
                viz_type,
                include_index,
                # A percent mode leaves every cell a fraction. Excel can render
                # those as percentages without turning them into text, so the
                # workbook reads like the chart and still calculates.
                number_format=(
                    EXCEL_PERCENT_FORMAT
                    if viz_type == "pivot_table_v2"
                    and effective_show_values_as(form_data) is not None
                    else None
                ),
                export_kwargs={
                    **current_app.config["EXCEL_EXPORT"],
                    "index": include_index,
                },
                verbose_map=ds_data.get("verbose_map") if ds_data else None,
                datasource_data=ds_data,
            )

    return result
