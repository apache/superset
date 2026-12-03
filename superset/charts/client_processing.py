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
import math
import re
from collections.abc import Callable
from csv import QUOTE_NONE
from decimal import Decimal
from functools import partial
from io import BytesIO, StringIO
from typing import Any, Optional, TYPE_CHECKING, Union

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
from superset.utils.currency import (
    detect_currency_from_df,
    has_auto_currency_in_column_config,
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
# The viz types whose metrics take the Table plugin's formatter selection.
TABLE_VIZ_TYPES = frozenset({"table", AG_GRID_TABLE})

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


def get_metric_rollup_reducers(
    metrics: list[Any], verbose_map: Optional[dict[str, Any]] = None
) -> dict[str, str]:
    """Map each metric's label to the reducer that rolls its cells up."""
    reducers: dict[str, str] = {}
    for metric in metrics:
        reducer = DEFAULT_ROLLUP_REDUCER
        if isinstance(metric, dict) and metric.get("expressionType") == "SIMPLE":
            reducer = _ROLLUP_REDUCERS.get(
                metric.get("aggregate") or "", DEFAULT_ROLLUP_REDUCER
            )
        reducers[get_metric_name(metric, verbose_map)] = reducer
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
            if found:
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
) -> pd.DataFrame:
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
    metric_name = __("Total (%(aggfunc)s)", aggfunc=metric_name_aggfunc or aggfunc)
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

    # pivoting with null values will create an empty df
    df = df.fillna("SUPERSET_PANDAS_NAN")

    # pivot data; we'll compute totals and subtotals later
    if rows or columns:
        df = df.pivot_table(
            index=rows,
            columns=columns,
            values=metrics,
            aggfunc=pivot_v2_aggfunc_map[aggfunc],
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
            total = df.sum().sum()
            df = df.astype(total.dtypes) / total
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
                missing = np.nan if pd.api.types.is_numeric_dtype(df[col]) else "nan"
                df[col] = df[col].replace("SUPERSET_PANDAS_NAN", missing)
        else:
            # when we applied metrics on rows, we switched the columns and rows
            # so checking column type doesn't apply. Replace everything with np.nan
            df.replace("SUPERSET_PANDAS_NAN", np.nan, inplace=True)
        for level in range(df.columns.nlevels):
            subgroups = {group[:level] for group in groups}
            subtotals: dict[tuple[Any, ...], pd.Series] = {}
            positions: list[tuple[int, tuple[Any, ...]]] = []
            for subgroup in subgroups:
                slice_ = df.columns.get_loc(subgroup)
                block = df.iloc[:, slice_]
                if aggfunc != CURRENCY_CONTEXT_AGGREGATION:
                    # A metric column can hold non-numeric values (a literal
                    # "NULL", say), which a reduction across columns cannot add
                    # to a number. The row totals below already coerce; do the
                    # same here so a total means the same thing on both axes.
                    block = block.apply(pd.to_numeric, errors="coerce")
                source, reducer = collapse(block)
                mixed_metrics = (
                    source is None and aggfunc != CURRENCY_CONTEXT_AGGREGATION
                )
                if mixed_metrics:
                    subtotal = pd.Series(np.nan, index=block.index)
                elif percent_mode:
                    subtotal = _reduce(source, reducer, axis=1)
                else:
                    subtotal = summarize_frame(aggfunc, block, axis=1)
                depth = df.columns.nlevels - len(subgroup) - 1
                total = metric_name if level == 0 else __("Subtotal")
                subtotal_name = tuple([*subgroup, total, *([""] * depth)])  # noqa: C409
                subtotals[subtotal_name] = subtotal
                positions.append((int(slice_.stop), subtotal_name))
                inserted_columns.append(subtotal_name)
                if mixed_metrics:
                    mixed_metric_totals.append(subtotal_name)
                column_prefix_depth[subtotal_name] = (
                    level if combine_metrics else max(0, level - 1)
                )

            if not subtotals:
                continue
            # Batch each level so adding many subtotals does not fragment the
            # frame. Deeper levels still see the preceding levels' totals.
            # Preserve level ordering: rebuilding from tuples can make this
            # unsorted and trigger lexsort PerformanceWarnings on prefix lookup.
            # Place values by position: Index.insert can coerce the empty
            # padding of a temporal label to NaT, which label lookup would miss.
            width = df.shape[1]
            column_order = df.columns
            take = list(range(width))
            for offset, (position, name) in sorted(
                enumerate(positions), key=lambda item: item[1][0], reverse=True
            ):
                if name in df.columns:
                    raise ValueError(f"cannot insert {name}, already exists")
                column_order = column_order.insert(position, name)
                take.insert(position, width + offset)
            subtotal_frame = pd.DataFrame(subtotals, index=df.index)
            df = pd.concat([df, subtotal_frame], axis=1, ignore_index=True)
            df = df.iloc[:, take]
            df.columns = column_order

    if rows and show_columns_total:
        # add subtotal for each group and overall total; we start from the
        # overall group, and iterate deeper into subgroups
        groups = df.index
        for level in range(df.index.nlevels):
            subgroups = {group[:level] for group in groups}
            for subgroup in subgroups:
                try:
                    slice_ = df.index.get_loc(subgroup)
                except Exception:  # pylint: disable=broad-except
                    logger.exception(
                        "Error getting location for subgroup %s from %s",
                        subgroup,
                        groups,
                    )
                    raise

                # These labels were inserted above; no columns are removed
                # before this point. Keep strict lookup to catch broken invariants.
                subtotal_values = df.iloc[slice_, :].drop(columns=mixed_metric_totals)
                if aggfunc != CURRENCY_CONTEXT_AGGREGATION:
                    subtotal_values = subtotal_values.apply(
                        pd.to_numeric, errors="coerce"
                    )
                if percent_mode:
                    subtotal = subtotal_values.apply(
                        lambda series: _reduce(series, collapse(series.to_frame())[1])
                    )
                else:
                    subtotal = summarize_frame(aggfunc, subtotal_values, axis=0)
                depth = groups.nlevels - len(subgroup) - 1
                total = metric_name if level == 0 else __("Subtotal")
                subtotal.name = tuple([*subgroup, total, *([""] * depth)])  # noqa: C409
                # insert row after subgroup
                df = pd.concat(
                    [
                        df[: slice_.stop],
                        subtotal.to_frame().T.reindex(columns=df.columns),
                        df[slice_.stop :],
                    ]
                )
                inserted_rows.append(subtotal.name)
                row_prefix_depth[subtotal.name] = level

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
    return getattr(data, method)() if len(data) > 1 else 0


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
    col_pos: int,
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

    The column is addressed by position (``col_pos``), not by label: two metrics
    can share a verbose name, so ``get_data`` may rename distinct columns to the
    same label. A label lookup (``df[label]``) would then return a two-column
    frame and either skip the format silently or raise on ``zip(strict=True)``,
    aborting the whole export; positional access formats each column exactly once.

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
        series = df.iloc[:, col_pos]
        if currency_context is None:
            resolved_currency = resolve_auto_currency(currency, detected_currency)
            format_value = partial(
                format_number_with_config, d3_format, resolved_currency
            )
            if small_d3_format:
                format_small = partial(
                    format_number_with_config, small_d3_format, small_currency or {}
                )
                df.isetitem(
                    col_pos,
                    series.apply(
                        lambda value: (
                            format_small(value)
                            if is_small_number(value)
                            else format_value(value)
                        )
                    ),
                )
                return
            df.isetitem(col_pos, series.apply(format_value))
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

        df.isetitem(
            col_pos,
            [
                format_with_context(value, context)
                for value, context in zip(series, contexts, strict=True)
            ],
        )


def get_datasource_column_formats(
    datasource: Optional[Union["BaseDatasource", "Query"]],
) -> tuple[dict[str, str | None], dict[str, str]]:
    """Return saved metric formats and verbose labels from a datasource."""
    if not datasource:
        return {}, {}

    datasource_data = datasource.data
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
    if not datasource:
        return {}, {}

    datasource_data = datasource.data
    stored_currency_formats = datasource_data.get("currency_formats")
    currency_formats: dict[str, dict[str, Any]] = (
        {
            metric: currency
            for metric, currency in stored_currency_formats.items()
            if isinstance(metric, str) and isinstance(currency, dict)
        }
        if isinstance(stored_currency_formats, dict)
        else {}
    )
    currency_formats.update(
        {
            metric["metric_name"]: metric["currency"]
            for metric in datasource_data.get("metrics") or []
            if isinstance(metric, dict)
            and isinstance(metric.get("metric_name"), str)
            and isinstance(metric.get("currency"), dict)
            and metric["currency"].get("symbol")
        }
    )
    return currency_formats, datasource_data.get("verbose_map") or {}


def get_datasource_currency_column(
    datasource: Optional[Union["BaseDatasource", "Query"]],
    df: pd.DataFrame,
) -> Optional[str]:
    """Return the currency-code column name as represented in ``df``."""
    if not datasource:
        return None

    datasource_data = datasource.data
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


def _fallback_export_value(
    value: Any, decimal: str = ".", single_precision: bool = False
) -> Any:
    """Render a finite numeric cell as exact fixed-point text.

    An unconfigured numeric column must never serialize as a raw float
    (``1e-07``) or lose precision to float64 re-inference, so finite ``float``
    and ``int`` cells become exact text here while every other value --
    ``Decimal`` (handled by ``csv.format_decimal``), ``None``, ``NaN``,
    infinity and non-numeric cells -- passes through unchanged.

    ``decimal`` is the CSV writer's decimal separator (``CSV_EXPORT``), which
    ``to_csv`` would have applied to the number this text replaces.
    ``single_precision`` marks a ``float32`` column: ``.map`` hands its cells
    over widened to float64, so the shortest float32 repr is taken instead,
    which is what ``to_csv`` writes for it (``19.8``, not
    ``19.799999237060547``).
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isfinite(value):
        # Route through ``Decimal(str())`` so the exact value the user sees is
        # emitted as fixed-point text rather than a float repr or scientific
        # notation, matching the Decimal branch below.
        text = str(np.float32(value)) if single_precision else str(value)
        return format(Decimal(text), "f").replace(".", decimal)
    if isinstance(value, int):
        # Keep large integers exact: ``.map`` would otherwise re-infer an object
        # column of ints with nulls as float64 and round them.
        return str(value)
    formatted = csv.format_decimal(value)
    if isinstance(value, Decimal) and isinstance(formatted, str):
        return formatted.replace(".", decimal)
    return formatted


def apply_unformatted_numeric_fallback(
    df: pd.DataFrame, formatted_positions: set[int], decimal: str = "."
) -> None:
    """Render the numeric columns a post-processor left as numbers as text.

    A download writes an unconfigured numeric column through
    ``_fallback_export_value`` (``0.0000001``, not ``1e-07``), so a report of the
    same chart does too. Columns in ``formatted_positions`` were already
    rendered; each column rendered here is added to it, so the CSV writer reads
    its negatives (``-19,75``) as signs rather than formulas.

    A report only sees the values the intermediate CSV kept: an integer column
    holding a null is read back as floats, so it writes ``5.0`` where the
    download writes ``5``, and a ``Decimal`` column is read back as floats, so
    it writes ``12.5`` (rounded past float precision) where the download
    writes ``12.50``.
    """
    for col_pos in range(df.shape[1]):
        series = df.iloc[:, col_pos]
        if (
            col_pos in formatted_positions
            or not pd.api.types.is_numeric_dtype(series.dtype)
            or pd.api.types.is_bool_dtype(series.dtype)
        ):
            continue
        df.isetitem(
            col_pos,
            series.map(
                partial(
                    _fallback_export_value,
                    decimal=decimal,
                    single_precision=series.dtype == np.float32,
                )
            ),
        )
        formatted_positions.add(col_pos)


def _index_by_label(
    by_name: dict[str, Any], label_of: Callable[[str], str]
) -> dict[str, Any]:
    """Index per-column export settings by the label a column carries in ``df``.

    Two metrics renamed to one verbose label would otherwise overwrite each
    other here, so a label reached from names carrying different settings is
    left out: it cannot say which column it means, and those columns resolve
    through their source names instead (see ``_lookup_setting``).
    """
    indexed: dict[str, Any] = {}
    ambiguous: set[str] = set()
    for name, value in by_name.items():
        label = label_of(name)
        if label in indexed and indexed[label] != value:
            ambiguous.add(label)
        indexed[label] = value
    return {label: value for label, value in indexed.items() if label not in ambiguous}


def _source_names(
    df: pd.DataFrame, source_columns: Optional[list[str]]
) -> list[Optional[str]]:
    """Return the pre-rename name of each column, or ``None`` when unknown."""
    if source_columns is None or len(source_columns) != len(df.columns):
        return [None] * len(df.columns)
    return list(source_columns)


def _lookup_setting(
    by_name: dict[str, Any],
    by_label: dict[str, Any],
    source_name: Optional[str],
    label: Any,
) -> Any:
    """Resolve a per-column setting by source name, or by label without one.

    The source name is unique per position even when two metrics share a
    verbose label, so it is what keeps their formats apart; a label lookup
    there could hand one metric its sibling's setting.
    """
    if source_name is not None:
        return by_name.get(source_name)
    return by_label.get(label)


def apply_export_number_formats(
    df: pd.DataFrame,
    coltypes: list[GenericDataType],
    form_data: dict[str, Any],
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
    source_columns: Optional[list[str]] = None,
    keep_unformatted_numeric: bool = False,
    formatted_positions: Optional[set[int]] = None,
    decimal: str = ".",
    detected_currency: Optional[str] = None,
) -> pd.DataFrame:
    """Format numeric columns as display text for a chart-data export.

    Each numeric column (by ``coltypes``, aligned with ``df.columns``) is
    resolved to its configured d3 format, currency and small-number format the
    same way the live Table plugin does -- ``column_config`` overrides first,
    then the datasource's saved per-metric formats -- and handed to
    ``format_column``. Percent metric columns default to ``PERCENT_3_POINT`` and
    a numeric column with nothing configured takes the fixed-point fallback so
    its cells are never serialized as raw floats. Non-numeric columns, nulls,
    NaN and infinity are left to the existing helpers and pass through
    unchanged. The passed frame is mutated in place and returned; the helper
    runs no query and performs no I/O.

    ``source_columns``, when given, holds the column names as the query returned
    them (before the verbose rename), aligned with ``df.columns``. Formats are
    then resolved per position from that name, so two metrics that share a
    verbose name still get their own format. Without it, lookups fall back to
    the label in ``df``.

    ``keep_unformatted_numeric`` skips the fixed-point fallback, so a numeric
    column with nothing configured keeps its numbers (the XLSX writer then
    stores real numeric cells Excel can sum and chart). The position of every
    column rendered to text is added to ``formatted_positions`` when a set is
    passed. ``decimal`` is the CSV decimal separator the fallback text uses.

    A metric of a Table or AG Grid table with nothing configured defaults to
    ``SMART_NUMBER`` in CSV, as ``table()`` formats it for a report and as the
    chart shows it, so a download and a report of one chart agree. With
    ``keep_unformatted_numeric`` it stays a number, so Excel can still sum it.

    ``detected_currency`` is the query-wide currency ``_detect_currency`` found.
    It backs an AUTO currency when the frame has no currency-code column to
    detect one from, as ``table()`` uses it for a report.
    """
    saved_formats, verbose_map = get_datasource_column_formats(datasource)
    saved_currency_formats, _ = get_datasource_currency_formats(datasource)
    column_config = form_data.get("column_config") or {}

    def label_of(name: str) -> str:
        """Return the column label as it appears in ``df`` (verbose-renamed)."""
        return name if name in df.columns else verbose_map.get(name, name)

    # Index the per-column overrides by the label present in ``df`` so the
    # lookups line up with the (possibly verbose-renamed) frame columns.
    number_format_by_label = _index_by_label(saved_formats, label_of)
    currency_by_label = _index_by_label(saved_currency_formats, label_of)
    config_by_label = _index_by_label(column_config, label_of)
    source_names = _source_names(df, source_columns)
    positions = formatted_positions if formatted_positions is not None else set()

    # Percent metric columns are emitted with a leading ``%`` and are not
    # verbose-renamed, so match them by that prefixed label; they default to
    # PERCENT_3_POINT the way the Table plugin's percent formatter does.
    percent_metric_labels = {
        f"%{name}"
        for name in get_metric_names(form_data.get("percent_metrics"))
        if f"%{name}" in df.columns
    }

    # The AG Grid table paints its cells through ``valueFormatter``, which never
    # builds the small-number formatter, so an export leaves that format alone
    # for it -- mirroring ``table()``'s own ``applies_small_number_format``.
    applies_small_number_format = form_data.get("viz_type") != AG_GRID_TABLE

    # The Table plugins give every metric a formatter that defaults to
    # SMART_NUMBER (``transformProps``), which ``table()`` mirrors for reports.
    # Other viz types have no such default and keep the fixed-point fallback.
    metric_names = (
        set(get_metric_names(form_data.get("metrics")))
        if form_data.get("viz_type") in TABLE_VIZ_TYPES
        else set()
    )
    metric_labels = {label_of(name) for name in metric_names}

    # Resolve an AUTO currency the way ``table()`` does: a per-row currency
    # context drawn from the datasource's currency-code column drives each
    # cell's symbol, with the query-wide single currency as the fallback.
    # Without these an AUTO currency would export no symbol while the live
    # chart shows one (e.g. ``1,234.50`` instead of ``$1,234.50``).
    currency_column = get_datasource_currency_column(datasource, df)
    row_currency_context = (
        df[currency_column].map(currency_context_value) if currency_column else None
    )
    # The query-wide single currency backs an AUTO format whose per-row context
    # is empty. It is detected from the frame already in hand (no extra query is
    # issued here), and only when an AUTO currency is configured, mirroring
    # ``_detect_currency``'s own gating. Without the currency column in the
    # frame, the currency the query detected is used instead.
    top_level_currency = form_data.get("currency_format") or {}
    top_level_auto = (
        isinstance(top_level_currency, dict)
        and top_level_currency.get("symbol") == AUTO_CURRENCY
    )
    auto_currency_configured = top_level_auto or has_auto_currency_in_column_config(
        form_data
    )
    if auto_currency_configured and currency_column:
        detected_currency = detect_currency_from_df(df, currency_column)
    elif not auto_currency_configured:
        detected_currency = None

    # Read by position so a numeric column is never confused with another
    # column that happens to share its label.
    for col_pos, (column, coltype) in enumerate(zip(df.columns, coltypes, strict=True)):
        if coltype != GenericDataType.NUMERIC:
            continue

        config = (
            _lookup_setting(
                column_config, config_by_label, source_names[col_pos], column
            )
            or {}
        )
        configured_currency = config.get("currencyFormat") or {}
        # The small-number formatter is built from this object whether or not a
        # symbol survived in it, so an absent one has to stay distinguishable
        # from a cleared one.
        small_currency = config.get("currencyFormat")
        number_format = config.get("d3NumberFormat") or _lookup_setting(
            saved_formats, number_format_by_label, source_names[col_pos], column
        )
        currency = (
            configured_currency
            if configured_currency.get("symbol")
            else _lookup_setting(
                saved_currency_formats,
                currency_by_label,
                source_names[col_pos],
                column,
            )
            or {}
        )
        # A cleared Select leaves a blank string behind, which the browser
        # treats as unset; the AG Grid table ignores the small-number format.
        small_number_format = (
            (config.get("d3SmallNumberFormat") or "").strip() or None
            if applies_small_number_format
            else None
        )

        is_metric = source_names[col_pos] in metric_names or column in metric_labels

        if column in percent_metric_labels:
            # A percent metric defaults to PERCENT_3_POINT and its own formatter
            # never carries a currency, matching the Table plugin.
            format_column(
                df,
                col_pos,
                number_format or PERCENT_3_POINT,
                {},
                currency_context=row_currency_context,
                small_d3_format=small_number_format,
                small_currency=small_currency,
            )
        elif (
            number_format
            or currency.get("symbol")
            or small_number_format
            or (is_metric and not keep_unformatted_numeric)
        ):
            if is_metric and not number_format and not currency.get("symbol"):
                # Only a Table metric falls back to SMART_NUMBER, as
                # ``table()`` does.
                number_format = SMART_NUMBER
            format_column(
                df,
                col_pos,
                number_format,
                currency,
                detected_currency,
                row_currency_context,
                fallback_to_detected=False,
                small_d3_format=small_number_format,
                small_currency=small_currency,
            )
        elif keep_unformatted_numeric:
            continue
        else:
            # Nothing configured: keep exact fixed-point text rather than a raw
            # float. Non-finite and non-numeric cells pass through untouched.
            series = df.iloc[:, col_pos]
            df.isetitem(
                col_pos,
                series.map(
                    partial(
                        _fallback_export_value,
                        decimal=decimal,
                        single_precision=series.dtype == np.float32,
                    )
                ),
            )

        positions.add(col_pos)

    return df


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
    formatted_positions: Optional[set[int]] = None,
    keep_unformatted_numeric: bool = False,
) -> pd.DataFrame:
    """
    Pivot table v2.

    Every cell of the pivoted body is a metric value, so with number formatting
    on, every column position is added to ``formatted_positions`` when a set is
    passed. A position kept numeric holds no text, so the writers treat it the
    same either way.

    ``keep_unformatted_numeric`` keeps a metric with nothing configured as
    numbers instead of the ``SMART_NUMBER`` default, as ``table()`` does.
    """
    verbose_map = datasource.data["verbose_map"] if datasource else None
    metrics = get_metric_names(form_data["metrics"], verbose_map)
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
        "rows": get_column_names(form_data.get("groupbyRows"), verbose_map),
        "columns": get_column_names(form_data.get("groupbyColumns"), verbose_map),
        "metrics": metrics,
        "aggfunc": aggregate_function,
        "transpose_pivot": bool(form_data.get("transposePivot")),
        "combine_metrics": bool(form_data.get("combineMetric")),
        "show_rows_total": bool(form_data.get("rowTotals")),
        "show_columns_total": bool(form_data.get("colTotals")),
        "apply_metrics_on_rows": form_data.get("metricsLayout") == "ROWS",
        "show_values_as": percent_mode,
        "metric_rollup_reducers": get_metric_rollup_reducers(
            form_data["metrics"], verbose_map
        ),
        "rollup_levels": rollup_levels,
    }

    pivoted = pivot_df(df, **pivot_options)
    if apply_number_format:
        if formatted_positions is not None:
            formatted_positions.update(range(len(pivoted.columns)))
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
            keep_unformatted_numeric=keep_unformatted_numeric,
        )
    return pivoted


def apply_pivot_number_formats(
    df: pd.DataFrame,
    form_data: dict[str, Any],
    detected_currency: Optional[str] = None,
    datasource: Optional[Union["BaseDatasource", "Query"]] = None,
    currency_context: Optional[pd.DataFrame] = None,
    force_number_format: Optional[str] = None,
    keep_unformatted_numeric: bool = False,
) -> pd.DataFrame:
    """
    Apply `valueFormat`/`columnFormats` and currency config to pivot values.

    The metric name is the first column level, or the last when `combineMetric`
    moves it there; in the ROWS metrics layout it is on the index instead.
    Per-metric overrides fall back to the global value format.

    `force_number_format` applies one d3 format to every metric and drops the
    currency config, for values whose configured format no longer applies.

    `keep_unformatted_numeric` leaves a metric with no value format and no
    currency as numbers instead of applying the ``SMART_NUMBER`` default.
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

    for col_pos, column in enumerate(df.columns):
        metric = column[metric_level] if isinstance(column, tuple) else column
        column_currency_context = (
            currency_context[column]
            if currency_context is not None and column in currency_context.columns
            else None
        )
        column_number_format = column_formats.get(metric) or value_format
        column_currency = currency_formats.get(metric) or currency_format
        if not column_number_format and not column_currency.get("symbol"):
            if keep_unformatted_numeric:
                continue
            # The frontend Pivot Table formatter falls back to SMART_NUMBER when
            # neither a value format nor a currency is configured
            # (``getNumberFormatter``'s default key), so unconfigured metric
            # cells must not be left raw.
            column_number_format = SMART_NUMBER
        format_column(
            df,
            col_pos,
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

    A zero operand short-circuits to a whole step in one direction rather than
    dividing, and the denominator is an absolute value, so a positive metric
    against a negative comparison grows the ratio instead of flipping its sign.
    """
    if not original and not comparison:
        return 0
    if not original or not comparison:
        return 1 if original else -1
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
    formatted_positions: Optional[set[int]] = None,
    source_columns: Optional[list[str]] = None,
    keep_unformatted_numeric: bool = False,
) -> pd.DataFrame:
    """
    Table.

    The position of every column rendered from numbers to text is added to
    ``formatted_positions`` when a set is passed, so the export writers can tell
    a formatted negative from a formula.

    ``source_columns``, when given, holds each column's name as the query
    returned it, aligned with ``df.columns``. Formats are then resolved per
    position from that name, so two metrics that share a verbose label keep
    their own formats, as ``apply_export_number_formats`` does for a download.

    ``keep_unformatted_numeric`` keeps a metric with nothing configured as
    numbers instead of the ``SMART_NUMBER`` default, as the download does for
    XLSX and for a CSV with ``float_format`` set.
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
    number_format_by_label = _index_by_label(saved_formats, label_of)
    currency_by_label = _index_by_label(saved_currency_formats, label_of)
    config_by_label = _index_by_label(column_config, label_of)
    metric_names = set(get_metric_names(form_data.get("metrics")))
    metric_labels = {label_of(name) for name in metric_names}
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
    positions = formatted_positions if formatted_positions is not None else set()
    # Derived comparison columns change the frame's shape, so the query's names
    # no longer line up with it; ``_source_names`` then falls back to labels.
    source_names = _source_names(df, source_columns)
    for col_pos, column in enumerate(df.columns):
        source_name = source_names[col_pos]
        if column in derived_columns:
            label, name, parent = derived_columns[column]
            positions.add(col_pos)
            # ``processComparisonColumns`` gives each derived column only the
            # config saved against it, and ``formatColumnValue`` builds the
            # small-number formatter from that config. A small-number format
            # on the parent metric does not reach the four.
            own_config = comparison_column_config(label, name, column_config)
            format_column(
                df,
                col_pos,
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

        config = (
            _lookup_setting(column_config, config_by_label, source_name, column) or {}
        )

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
        number_format = config.get("d3NumberFormat") or _lookup_setting(
            saved_formats, number_format_by_label, source_name, column
        )
        currency = (
            configured_currency
            if configured_currency.get("symbol")
            else _lookup_setting(
                saved_currency_formats, currency_by_label, source_name, column
            )
            or {}
        )
        # The small-number format has no dataset-level counterpart, and the
        # browser pairs it with the column config's own currency rather than
        # the resolved one, so both come straight from ``config``.
        small_number_format = configured_small_number_format(config)

        is_number = pd.api.types.is_numeric_dtype(df.iloc[:, col_pos])
        is_metric = source_name in metric_names or column in metric_labels

        if column in percent_metric_labels:
            # A percent metric's own formatter never carries a currency, but
            # ``getSmallNumberFormatter`` still builds one from the column
            # config, so the small-number cells need the row's context too.
            positions.add(col_pos)
            format_column(
                df,
                col_pos,
                number_format or PERCENT_3_POINT,
                {},
                currency_context=row_currency_context,
                small_d3_format=small_number_format,
                small_currency=small_currency,
            )
        elif (is_metric and is_number and not keep_unformatted_numeric) or (
            is_number
            and (number_format or currency.get("symbol") or small_number_format)
        ):
            # Only a metric falls back to SMART_NUMBER, the way
            # ``transformProps`` only builds a default formatter for one. A
            # plain numeric column configured with just a small-number format
            # keeps its other cells unformatted, as the browser does.
            if is_metric and not number_format and not currency.get("symbol"):
                number_format = SMART_NUMBER
            positions.add(col_pos)
            format_column(
                df,
                col_pos,
                number_format,
                currency,
                detected_currency,
                row_currency_context,
                fallback_to_detected=False,
                small_d3_format=small_number_format,
                small_currency=small_currency,
            )

    return df


post_processors: dict[str, Callable[..., pd.DataFrame]] = {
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

    if str(first_column) in expected_columns:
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


@event_logger.log_this
def apply_client_processing(  # noqa: C901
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
                data, form_data, datasource.data["verbose_map"] if datasource else None
            )

        if len(df.index) == 0:
            # An export with headers but no rows is passed through unprocessed:
            # the pivot post-processor assumes at least one row (pivoting drops
            # the metric columns of an empty frame and then fails to select them).
            continue

        # The query's own column names, before the JSON rename below.
        query_columns = [str(column) for column in df.columns]

        # Serialized exports already carry labels from QueryContextProcessor.get_data.
        # Remapping those labels can mistake them for another column's raw name.
        if datasource and query["result_format"] == ChartDataResultFormat.JSON:
            df.rename(columns=datasource.data["verbose_map"], inplace=True)

        # With EXPORT_FORMATTED_NUMBERS the tabular export formats are formatted
        # here, after the pivot/table post-processing arithmetic has run on the
        # raw numbers, so the formatter never sees (and cannot coerce to NaN)
        # the intermediate values the way pre-serialization formatting would.
        from superset import is_feature_enabled  # noqa: PLC0415

        apply_number_format = query["result_format"] == ChartDataResultFormat.JSON or (
            is_feature_enabled("EXPORT_FORMATTED_NUMBERS")
            and query["result_format"] in ChartDataResultFormat.table_like()
        )
        # Positions of the columns the post-processor rendered from numbers to
        # text, so the CSV and XLSX writers below leave their formatted
        # negatives (``-1,234.50``) unquoted, as ``get_data`` does.
        formatted_positions: set[int] = set()
        # Verbose labels, which two metrics can share, are what the frame
        # carries; the query's own column names tell them apart for ``table()``.
        # A serialized export has lost them, so they come from ``colnames``.
        source_kwargs: dict[str, Any] = {}
        is_serialized = query["result_format"] != ChartDataResultFormat.JSON
        if post_processor is table:
            if not is_serialized:
                source_kwargs["source_columns"] = query_columns
            elif query.get("colnames"):
                source_kwargs["source_columns"] = [
                    str(name) for name in query["colnames"]
                ]
        if is_serialized:
            # As on the download, a metric with nothing configured stays a
            # number in XLSX, and in CSV when ``to_csv`` applies ``float_format``.
            source_kwargs["keep_unformatted_numeric"] = (
                query["result_format"] == ChartDataResultFormat.XLSX
                or "float_format" in csv_export_config
            )
        try:
            processed_df = post_processor(
                df,
                form_data,
                datasource,
                apply_number_format,
                query.get("detected_currency"),
                formatted_positions=formatted_positions,
                **source_kwargs,
            )
        except KeyError as ex:
            # A requested row/column/metric label (e.g. a pivot table groupby
            # or metric alias) that isn't actually a column of the query
            # result is a malformed/stale chart request, not a server bug --
            # surface it as a validation error (400) instead of letting it
            # escape as an unhandled 500.
            raise QueryObjectValidationError(
                __("Invalid column or metric name: %(column)s", column=str(ex))
            ) from ex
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
            query["data"] = processed_df.to_dict()
        elif query["result_format"] == ChartDataResultFormat.CSV:
            # ``to_csv`` applies a configured ``float_format`` to numbers it
            # writes itself, so those are left to it, as on the download path.
            if apply_number_format and "float_format" not in csv_export_config:
                apply_unformatted_numeric_fallback(
                    processed_df, formatted_positions, decimal
                )
            formatted_kwargs = (
                {"formatted_numeric_positions": formatted_positions}
                if formatted_positions
                else {}
            )
            # Route through the formula-escaping CSV writer, consistent with the
            # other CSV export paths (viz, query context, SQL Lab export), while
            # applying CSV_EXPORT config for consistent CSV formatting.
            query["data"] = csv.df_to_escaped_csv(
                processed_df,
                index=show_default_index,
                **formatted_kwargs,
                **current_app.config["CSV_EXPORT"],
            )
        elif query["result_format"] == ChartDataResultFormat.XLSX:
            formatted_kwargs = (
                {"formatted_numeric_positions": formatted_positions}
                if formatted_positions
                else {}
            )
            excel.apply_column_types(processed_df, query["coltypes"])
            query["data"] = excel.df_to_excel(
                processed_df,
                # A percent mode leaves every cell a fraction. Excel can render
                # those as percentages without turning them into text, so the
                # workbook reads like the chart and still calculates.
                number_format=(
                    EXCEL_PERCENT_FORMAT
                    if viz_type == "pivot_table_v2"
                    and effective_show_values_as(form_data) is not None
                    else None
                ),
                **{
                    **current_app.config["EXCEL_EXPORT"],
                    **formatted_kwargs,
                    "index": show_default_index,
                },
            )

    return result
