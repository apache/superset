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
from typing import Any, Optional

import pandas as pd
from flask_babel import gettext as _
from pandas import DataFrame, Series

from superset.constants import (
    NULL_STRING,
    PandasAxis,
    SHOW_VALUES_AS_PERCENT_MODES,
    ShowValuesAs,
)
from superset.exceptions import InvalidPostProcessingError
from superset.utils.pandas_postprocessing.utils import (
    _get_aggregate_funcs,
    validate_column_args,
)

# Aggregate operator names that produce additive results across groups —
# the sum of the per-cell values equals the row/column/grand rollup the
# database would compute over the underlying rows. ``show_values_as``
# percent transforms divide each cell by that sum, so they are only
# meaningful when the sum IS the rollup. For non-additive operators
# (mean, median, min, max, etc.) the "percent of row" the exports would
# show is not the "percent of row" the chart's DB rollup would show,
# and the two disagree. See sadpandajoe's finding on #42976.
_ADDITIVE_OPERATORS = frozenset({"sum", "nansum", "count", "count_nonzero"})


def _div_preserving_nan(numerator: DataFrame, denominator: Any, axis: int) -> DataFrame:
    """Divide ``numerator`` by ``denominator``, preserving NaN numerators.

    A genuine SQL NULL numerator must stay NaN (rendered blank) rather than
    become ``0.0`` — matches the client-side #42810 semantics guarding
    against measured "0.0%" values for values that should stay blank.
    """
    result = numerator.div(denominator, axis=axis)
    return result.mask(numerator.isna(), other=float("nan"))


def _apply_percent_transform_to_group(g: DataFrame, mode: str) -> DataFrame:
    """Apply a percent-of-{row,col,total} transform to a single-metric block.

    Called both for the whole DataFrame when it holds one metric, and
    per-metric-group for MultiIndex / flat-multi-metric pivots. A zero or
    NaN denominator produces NaN cells rather than ``Infinity``/``NaN``
    from division-by-zero, matching the client's ``if (acc === null)
    return null`` guard in ``fractionOf``.
    """
    if mode == ShowValuesAs.PERCENT_OF_ROW:
        row_totals = g.sum(axis=PandasAxis.COLUMN, skipna=True).replace(0, float("nan"))
        return _div_preserving_nan(g, row_totals, axis=PandasAxis.ROW)
    if mode == ShowValuesAs.PERCENT_OF_COLUMN:
        col_totals = g.sum(axis=PandasAxis.ROW, skipna=True).replace(0, float("nan"))
        return _div_preserving_nan(g, col_totals, axis=PandasAxis.COLUMN)
    # percent_total
    grand = g.sum(skipna=True).sum(skipna=True)
    if pd.isna(grand) or grand == 0:
        return g * float("nan")
    return _div_preserving_nan(g, grand, axis=PandasAxis.ROW)


def _apply_show_values_as(df: DataFrame, mode: str) -> DataFrame:
    """Divide each metric cell by the appropriate rollup total.

    Mirrors the client-side ``fractionOf`` semantic in
    ``plugin-chart-pivot-table/src/react-pivottable/utilities.ts:739``:

    - ``percent_row``:   cell / row-total     (sum across the columns axis)
    - ``percent_col``:   cell / column-total  (sum across the rows axis)
    - ``percent_total``: cell / grand-total   (sum of the metric block)

    Per-metric isolation — the totals are computed *within each metric* so
    one metric's numerator is never divided by another metric's total,
    matching the client's ``metricAxis`` handling. This applies to both
    shapes ``pivot_table`` can produce:

    - **MultiIndex columns** (level 0 = metric): iterate the level-0
      groups explicitly. Explicit iteration avoids the deprecated
      ``df.groupby(level=0, axis=1)`` pattern (removed in pandas 3.x).
    - **Flat columns with >1 column** (multi-metric pivot with no
      ``columns`` groupby — each column IS a metric): treat each column
      as its own single-column metric block.
    - **Flat columns with 1 column** (single-metric pivot with no
      ``columns`` groupby): the whole block is one metric.

    NULL preservation is *structural* only: cells that ``pivot_table``
    left as ``NaN`` because the (row, column) group had no input rows
    at all stay ``NaN`` in the output. Cells whose input rows all held
    SQL NULL values have already collapsed to ``0.0`` inside
    ``pivot_table`` (pandas ``sum([NaN]) == 0``), so they render as
    ``0%``, not blank — reconstructing "blank vs measured zero" from an
    aggregated value is not possible at this layer.
    """
    if df.empty:
        # Empty pivots can carry an empty ``MultiIndex`` with zero level-0
        # groups; iterating and concatenating produces
        # ``ValueError: No objects to concatenate``. Nothing to transform.
        return df

    is_multi_metric_wide = isinstance(df.columns, pd.MultiIndex)
    is_flat_multi_metric = not is_multi_metric_wide and df.shape[1] > 1

    if is_multi_metric_wide:
        # Iterate level-0 groups explicitly (pandas-3-safe).
        metrics = df.columns.get_level_values(0).unique()
        parts = []
        for metric in metrics:
            block = df.xs(metric, axis=PandasAxis.COLUMN, level=0, drop_level=False)
            parts.append(_apply_percent_transform_to_group(block, mode))
        # ``concat`` along columns preserves the MultiIndex; reorder to
        # match the original column layout deterministically.
        combined = pd.concat(parts, axis=PandasAxis.COLUMN)
        return combined[df.columns]

    if is_flat_multi_metric:
        # Each flat column is its own metric — process independently.
        parts = []
        for col in df.columns:
            block = df[[col]]
            parts.append(_apply_percent_transform_to_group(block, mode))
        return pd.concat(parts, axis=PandasAxis.COLUMN)[df.columns]

    # Flat single-metric block — the whole DataFrame is one metric.
    return _apply_percent_transform_to_group(df, mode)


def _restore_dropped_metric_columns(
    df: DataFrame,
    expected_metrics: list[str],
    orig_columns: Optional[DataFrame],
) -> DataFrame:
    """Re-add metric columns that pivot_table dropped due to all-NaN values.

    When drop_missing_columns=True, pandas pivot_table silently removes columns
    whose entries are all NaN. This breaks downstream post-processing steps
    (rename, rolling) that use validate_column_args to assert the columns exist.
    Restoring the columns as all-NaN preserves the expected schema while still
    allowing sparse category combinations to be dropped — only metric-level
    absences are restored.

    Note: this intentionally changes the visible output of drop_missing_columns=True
    for all-NaN metrics: they are kept as empty series rather than dropped. This is
    necessary for chart-rendering post-processing to maintain schema stability.

    :param df: Post-pivot DataFrame (may have MultiIndex or flat columns).
    :param expected_metrics: Metric column names that should exist at level 0.
    :param orig_columns: Pre-pivot slice of the groupby column(s), used to
           lazily compute (metric, *col_vals) restoration keys for only the
           metrics that were entirely absent after pivoting. None for flat pivots.
    """
    if orig_columns is not None:
        # MultiIndex case. Only compute keys for metrics that were entirely
        # dropped — skips metrics still present, avoiding O(n_rows × n_metrics)
        # upfront work when no all-NaN drop occurred.
        existing_metrics = (
            set(df.columns.get_level_values(0)) if len(df.columns) > 0 else set()
        )
        missing = {m for m in expected_metrics if m not in existing_metrics}
        if missing:
            # Dict preserves data-insertion order and deduplicates, so restored
            # columns appear in deterministic order.
            keys_dict: dict[tuple[Any, ...], None] = {}
            for row in orig_columns.itertuples():
                for metric in missing:
                    keys_dict[(metric, *row[1:])] = None
            for key in keys_dict:
                df[key] = float("nan")
    else:
        # Flat case (no groupby columns): restore simple metric columns.
        for metric in expected_metrics:
            if metric not in df.columns:
                df[metric] = float("nan")
    return df


def _escape_literal_fill_value(s: Series, fill_value: str) -> Series:
    """Escape a genuine dimension value that equals the NULL fill label.

    If the dimension contains both missing values and a stored value equal
    to ``fill_value`` (for example the string ``"<NULL>"`` next to real
    NULLs), filling the missing values with ``fill_value`` would merge two
    distinct groups into one and silently aggregate them together. The
    literal value is therefore escaped with quotes (``"'<NULL>'"``) before
    filling, so the missing-value group keeps the ``fill_value`` label that
    the rest of Superset treats as the NULL sentinel. The quoting is
    repeated until the escaped label does not collide with any existing
    value (or, for categoricals, any existing category), so the escape
    itself can never merge the literal group with another group.

    Only an observed literal value can collide with the filled NULL group;
    an unobserved categorical category equal to ``fill_value`` has no rows
    to merge, so it must not trigger the escape (renaming it would
    materialize a spurious escaped group). The escaped label still has to
    avoid every category, observed or not.
    """
    if not s.isna().any():
        return s
    observed_labels = {value for value in s.dropna().unique() if isinstance(value, str)}
    if fill_value not in observed_labels:
        return s
    existing_labels = set(observed_labels)
    if isinstance(s.dtype, pd.CategoricalDtype):
        existing_labels.update(
            category for category in s.cat.categories if isinstance(category, str)
        )
    escaped = f"'{fill_value}'"
    while escaped in existing_labels:
        escaped = f"'{escaped}'"
    if isinstance(s.dtype, pd.CategoricalDtype):
        # Rename the literal category; the fill in _fill_dimension_column
        # then re-adds fill_value as its own category for the missing values.
        return s.cat.rename_categories({fill_value: escaped})
    return s.replace(fill_value, escaped)


def _fill_dimension_column(df: DataFrame, col: str, fill_value: str) -> None:
    """Fill missing values in a groupby dimension column before pivoting.

    Handles categorical dtypes (adding fill_value to categories), datetime
    dtypes (casting to object with fill_value for NaT, preserving Timestamp
    for non-null values), and nullable extension dtypes (casting to object
    so a string fill value is valid) to prevent dtype errors and preserve
    NULL/NaN/NaT keys through pivot_table(). A genuine value equal to
    ``fill_value`` is escaped first (see ``_escape_literal_fill_value``) so
    it is never merged with the missing-value group.
    """
    s = _escape_literal_fill_value(df[col], fill_value)
    df[col] = s
    if isinstance(s.dtype, pd.CategoricalDtype):
        if s.isna().any():
            # Only add the category when there is a NULL to fill: adding it
            # unconditionally leaves pivot_table()'s default observed=False
            # to materialize an unobserved "<NULL>" group/column even for
            # dimensions that never had a missing value.
            if fill_value not in s.cat.categories:
                s = s.cat.add_categories([fill_value])
            df[col] = s.fillna(value=fill_value)
    elif pd.api.types.is_datetime64_any_dtype(s.dtype) or (
        getattr(s.dtype, "kind", None) == "M"
    ):
        if s.isna().any():
            # astype(object) rather than astype(str): it boxes each value
            # without stringifying, so non-null entries stay real Timestamp
            # objects and only the NaT positions become the fill sentinel.
            df[col] = s.astype(object).where(~s.isna(), other=fill_value)
    else:
        if s.isna().any():
            # Nullable extension dtypes (Int64, Float64, boolean, ...) back
            # onto a masked array that can only hold values of their own
            # type, so filling with a string sentinel raises TypeError.
            # Casting to object first (already the case for plain numpy
            # dtypes) makes the column able to hold the string fill value.
            if pd.api.types.is_extension_array_dtype(s.dtype) and not isinstance(
                s.dtype, pd.StringDtype
            ):
                s = s.astype(object)
            df[col] = s.fillna(value=fill_value)


def _add_marginal_totals(
    df: DataFrame,
    source: DataFrame,
    index: list[str],
    columns: Optional[list[str]],
    aggregates: list[tuple[str, str, Any]],
    margins_name: str,
) -> DataFrame:
    """Append margin row/column totals computed from the original input.

    ``aggregates`` holds one ``(values column, metric name, aggfunc)``
    triple per metric. Totals are aggregated per metric over the input
    rows, so a NULL in one metric cannot remove a row from another
    metric's totals. Delegating this to ``pivot_table(margins=True)``
    cannot guarantee that: with ``dropna=True`` pandas excludes every
    input row holding a NaN in any metric from the margin calculation,
    and forcing ``dropna=False`` instead expands sparse multi-level
    groupings into the Cartesian product of their levels. Computing the
    margins separately leaves the detail pivot exactly as it would be
    without margins.

    The margin column is kept even when it is all-NaN: the caller asked
    for totals, and dropping it would leave a margin row with no
    matching column. ``metric_fill_value`` is not applied to margins,
    matching ``pivot_table``.
    """
    if df.empty:
        return df

    aggfunc = {values_column: func for values_column, _, func in aggregates}
    metric_of = {values_column: metric for values_column, metric, _ in aggregates}
    row_totals = (
        source.groupby(index, dropna=False, observed=False)
        .agg(aggfunc)
        .rename(columns=metric_of)
        .reindex(df.index)
    )
    grand_totals = {
        metric: source[values_column].agg(func)
        for values_column, metric, func in aggregates
    }

    margin_column: dict[str, tuple[Any, ...]] = {}
    if columns:
        column_totals = (
            source.groupby(columns, dropna=False, observed=False)
            .agg(aggfunc)
            .rename(columns=metric_of)
        )
        # Insert each metric's margin column after its last detail
        # column, where pivot_table places it.
        ordered_columns: list[Any] = []
        for position, column in enumerate(df.columns):
            ordered_columns.append(column)
            metric = column[0]
            next_metric = (
                df.columns[position + 1][0] if position + 1 < len(df.columns) else None
            )
            if next_metric != metric:
                margin_column[metric] = (
                    metric,
                    margins_name,
                    *[""] * (len(columns) - 1),
                )
                ordered_columns.append(margin_column[metric])
        for _values_column, metric, _aggfunc in aggregates:
            if metric not in margin_column:
                margin_column[metric] = (
                    metric,
                    margins_name,
                    *[""] * (len(columns) - 1),
                )
                ordered_columns.append(margin_column[metric])
        for metric, column in margin_column.items():
            df[column] = row_totals[metric]
        df = df[ordered_columns]
    else:
        column_totals = None

    margin_values: dict[Any, Any] = {}
    if columns and column_totals is not None:
        for _values_column, metric, _aggfunc in aggregates:
            detail_columns = [
                column
                for column in df.columns
                if column[0] == metric and column != margin_column[metric]
            ]
            keys = [
                column[1] if len(columns) == 1 else column[1:]
                for column in detail_columns
            ]
            totals = column_totals.reindex(keys)[metric].tolist()
            margin_values.update(zip(detail_columns, totals, strict=False))
            margin_values[margin_column[metric]] = grand_totals[metric]
    else:
        margin_values = {column: grand_totals[column] for column in df.columns}
    margin_row = [margin_values[column] for column in df.columns]
    margin_key: Any = (
        (margins_name, *[""] * (len(index) - 1)) if len(index) > 1 else margins_name
    )
    margin_frame = DataFrame([margin_row], columns=df.columns)
    margin_frame.index = (
        pd.MultiIndex.from_tuples([margin_key], names=df.index.names)
        if isinstance(df.index, pd.MultiIndex)
        else pd.Index([margin_key], name=df.index.name)
    )
    return pd.concat([df, margin_frame])


@validate_column_args("index", "columns")
def pivot(  # pylint: disable=too-many-arguments  # noqa: C901
    df: DataFrame,
    index: list[str],
    aggregates: dict[str, dict[str, Any]],
    columns: Optional[list[str]] = None,
    metric_fill_value: Optional[Any] = None,
    column_fill_value: Optional[str] = NULL_STRING,
    drop_missing_columns: Optional[bool] = True,
    combine_value_with_metric: bool = False,
    marginal_distributions: Optional[bool] = None,
    marginal_distribution_name: Optional[str] = None,
    show_values_as: Optional[str] = None,
) -> DataFrame:
    """
    Perform a pivot operation on a DataFrame.

    :param df: Object on which pivot operation will be performed
    :param index: Columns to group by on the table index (=rows)
    :param columns: Columns to group by on the table columns
    :param metric_fill_value: Value to replace missing values with
    :param column_fill_value: Value to replace missing pivot columns with. By default
           replaces missing values with "<NULL>". Set to `None` to remove columns
           with missing values.
    :param drop_missing_columns: Do not include columns whose entries are all missing.
           Note: metric columns entirely absent after pivoting (the whole metric is
           all-NaN) are restored as empty series so that downstream post-processing
           (rename, rolling) can reference them. Sparse category combinations where
           only some (metric, category) pairs are all-NaN may still be dropped.
    :param combine_value_with_metric: Display metrics side by side within each column,
           as opposed to each column being displayed side by side for each metric.
    :param aggregates: A mapping from aggregate column name to the aggregate
           config.
    :param marginal_distributions: Add totals for row/column. Default to False
    :param marginal_distribution_name: Name of row/column with marginal distribution.
           Default to 'All'.
    :param show_values_as: Optional post-pivot transform that expresses each
           metric cell as a fraction of the row / column / grand total.
           One of ``"percent_row"``, ``"percent_col"``, ``"percent_total"`` or
           ``None`` / ``"actual"`` (no-op, default). Mirrors the pivot chart's
           client-side ``fractionOf`` semantic so server-side rendering paths
           (CSV / XLSX exports, scheduled reports) can reproduce the browser
           output. See #42809.
    :return: A pivot table
    :raises InvalidPostProcessingError: If the request in incorrect
    """
    if not index:
        raise InvalidPostProcessingError(
            _("Pivot operation requires at least one index")
        )
    if not aggregates:
        raise InvalidPostProcessingError(
            _("Pivot operation must include at least one aggregate")
        )

    # Fail fast on ``show_values_as`` misconfiguration *before* running the
    # (potentially expensive) ``pivot_table`` call: an unknown mode should
    # not silently perform a full pivot only to raise at the end, and the
    # ``marginal_distributions`` combination should reject before pandas
    # gets a chance to raise its own margins-related errors. ``None`` /
    # ``""`` / ``"actual"`` are the no-op sentinels — anything else must
    # be a known percent mode.
    percent_mode: Optional[str] = None
    if show_values_as not in (None, "", ShowValuesAs.ACTUAL):
        if show_values_as not in SHOW_VALUES_AS_PERCENT_MODES:
            raise InvalidPostProcessingError(
                _(
                    "Unsupported show_values_as value: %(mode)s. "
                    "Expected one of: percent_row, percent_col, percent_total, actual.",
                    mode=show_values_as,
                )
            )
        if marginal_distributions:
            # The pivot would carry an "All" margin row and/or column;
            # summing across the axis would double-count by including the
            # margin as part of its own denominator. Combining ``margins``
            # with ``show_values_as`` needs a first-class design (probably
            # computing percentages on the non-margin subset and then
            # re-inserting the margin totals as-is), which is out of scope
            # here. Reject explicitly rather than silently returning wrong
            # numbers.
            raise InvalidPostProcessingError(
                _(
                    "show_values_as is not yet supported when "
                    "marginal_distributions is enabled."
                )
            )
        # ``show_values_as`` divides each cell by the sum of its axis, so
        # it is only meaningful when that sum equals the rollup the DB
        # would compute. For non-additive aggregates (mean, median, min,
        # max, distinct count, …) the summed per-cell values are not the
        # row/column/grand rollup, and the exports would disagree with
        # the chart. Reject up front rather than emit numbers that mix
        # with the DB rollup incorrectly.
        non_additive = [
            name
            for name, cfg in aggregates.items()
            if not isinstance(cfg.get("operator"), str)
            or cfg["operator"] not in _ADDITIVE_OPERATORS
        ]
        if non_additive:
            raise InvalidPostProcessingError(
                _(
                    "show_values_as is only supported for additive aggregates "
                    "(sum, count); got non-additive operator(s) for: "
                    "%(metrics)s.",
                    metrics=", ".join(non_additive),
                )
            )
        percent_mode = show_values_as

    if columns and column_fill_value is not None:
        for col in columns:
            _fill_dimension_column(df, col, column_fill_value)

    # Fill NULL/NaN/NaT values in the index columns with NULL_STRING so that
    # NULL grouping keys survive as a real "<NULL>" row in the pivot output.
    # Mirrors the column fill above; pivot_table() drops NaN index rows
    # regardless of the dropna= setting (dropna only governs the column axis).
    for col in index:
        _fill_dimension_column(df, col, NULL_STRING)

    aggregate_funcs = _get_aggregate_funcs(df, aggregates)

    # ``pivot_table`` keys its aggfunc by the values column, so an aggregate
    # whose output name differs from its source column -- including a second
    # aggregate over a column another aggregate already reads, e.g.
    # ``total_sales``/``avg_sales`` both over ``sales`` -- needs a column of
    # its own to pivot on. Keying by source column instead collapsed such
    # aggregates into one output column carrying only the last operator.
    # Materialise a copy of the source column for those aggregates, under
    # the aggregate name when it is free and under a temporary name --
    # renamed back below -- when it is taken by an input column or a
    # grouping dimension. Aggregates already named after their source
    # column pivot on it directly.
    aggfunc: dict[str, Any] = {}
    rename_map: dict[str, str] = {}
    reserved = set(df.columns) | set(index) | set(columns or [])
    copied = False
    for position, (name, named_agg) in enumerate(aggregate_funcs.items()):
        if name == named_agg.column:
            aggfunc[name] = named_agg.aggfunc
            continue
        if name not in reserved:
            values_column = name
        else:
            values_column = f"__superset_pivot_aggregate_{position}__"
            while values_column in reserved or values_column in aggregates:
                values_column += "_"
            rename_map[values_column] = name
        reserved.add(values_column)
        if not copied:
            # Copy before adding columns so the caller's frame does not gain
            # the materialised aggregate columns. A shallow copy is enough
            # since only columns are added, and it avoids duplicating the
            # whole frame on wide results.
            df = df.copy(deep=False)
            copied = True
        df[values_column] = df[named_agg.column]
        aggfunc[values_column] = named_agg.aggfunc
    metric_names = list(aggregate_funcs)

    # For drop_missing_columns=False: pre-compute all (metric, *col_vals) tuples
    # to filter Cartesian-product columns after pivoting.
    # For drop_missing_columns=True: save a slice of the groupby column data so
    # that _restore_dropped_metric_columns can build keys lazily — only for metrics
    # that were actually dropped, avoiding O(n_rows × n_metrics) upfront work in
    # the common case where no metric is entirely all-NaN.
    # https://github.com/apache/superset/issues/15956
    # https://github.com/pandas-dev/pandas/issues/18030
    # The chart-data schema documents ``All`` as the default margin name,
    # but pandas rejects ``margins_name=None`` instead of defaulting it.
    margins_name = (
        marginal_distribution_name if marginal_distribution_name is not None else "All"
    )
    pivot_key_set: set[tuple[Any, ...]] = set()
    if not drop_missing_columns and columns:
        # Only the distinct combinations matter, so don't visit every row.
        for row in df[columns].drop_duplicates().itertuples():
            for metric in metric_names:
                pivot_key_set.add((metric, *row[1:]))
    orig_columns_df = df[columns] if columns else None
    source_df = df

    # The detail pivot never asks pandas for margins: its margin
    # calculation drops input rows holding a NaN in any metric when
    # ``dropna=True``, shrinking the other metrics' totals, while
    # ``dropna=False`` expands sparse multi-level groupings into their
    # Cartesian product. Totals are appended from the input below
    # instead, so the detail grouping is unchanged by enabling margins.
    df = df.pivot_table(
        values=list(aggfunc),
        index=index,
        columns=columns,
        aggfunc=aggfunc,
        fill_value=metric_fill_value,
        dropna=drop_missing_columns,
        margins=False,
    )

    if rename_map:
        # Restore the aggregate names before the schema-repair and percent
        # steps below, which key off metric names.
        if isinstance(df.columns, pd.MultiIndex):
            df = df.rename(columns=rename_map, level=0)
        else:
            df = df.rename(columns=rename_map)

    if drop_missing_columns:
        df = _restore_dropped_metric_columns(df, metric_names, orig_columns_df)
    elif pivot_key_set and not df.empty:
        df = df.drop(df.columns.difference(pivot_key_set), axis=PandasAxis.COLUMN)

    if marginal_distributions and not df.empty:
        # pivot_table refuses a margin name that already occurs in a
        # grouping dimension; keep that guard so a genuine category is
        # never silently overwritten by, or merged into, the totals.
        for dimension in [*index, *(columns or [])]:
            if source_df[dimension].eq(margins_name).any():
                raise ValueError(f'Conflicting name "{margins_name}" in margins')
        if not drop_missing_columns:
            # ``dropna=False`` expands the row axis into the Cartesian
            # product of the index levels, just as it does the columns
            # filtered above. Keep only the index combinations present
            # in the input so enabling margins does not invent rows.
            observed = source_df[index].drop_duplicates()
            observed_keys = (
                list(observed.itertuples(index=False, name=None))
                if len(index) > 1
                else observed[index[0]].tolist()
            )
            df = df[df.index.isin(observed_keys)]
        margin_source = source_df
        if columns and drop_missing_columns:
            # Rows whose column grouping is missing (only possible when
            # ``column_fill_value=None``) contribute no detail column
            # under ``dropna=True``, so they stay out of the totals too.
            margin_source = source_df.dropna(subset=columns)
        df = _add_marginal_totals(
            df,
            margin_source,
            index,
            columns,
            [
                (values_column, metric, aggfunc[values_column])
                for values_column, metric in zip(aggfunc, metric_names, strict=True)
            ],
            margins_name,
        )

    # Apply the ``show_values_as`` percent transform BEFORE the
    # ``combine_value_with_metric`` reshape, not after. The reshape below
    # swaps the column ``MultiIndex`` level order from ``(metric, category)``
    # to ``(category, metric)``; if the percent transform runs against the
    # post-reshape shape, its per-metric iteration
    # (``df.columns.get_level_values(0).unique()``) walks categories thinking
    # they are metrics, mixing metrics and producing wrong percentages. See
    # sadpandajoe's finding on #42976. Running percent first keeps the
    # per-metric-isolation invariant intact; the reshape then runs on the
    # already-normalized values without changing them further.
    if percent_mode is not None:
        df = _apply_show_values_as(df, percent_mode)

    if combine_value_with_metric:
        # stack() no longer introduces rows of NA values to drop (pandas >=2.1's
        # "future" stack implementation, the only one since pandas 3.0), so the
        # restored all-NaN metric rows are preserved without a dropna= argument.
        df = df.stack(level=0).unstack()

    return df
