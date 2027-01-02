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

from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache, partial
from types import SimpleNamespace
from typing import Any, cast, TYPE_CHECKING
from zoneinfo import ZoneInfo

from flask import current_app
from flask_babel import gettext as _
from marshmallow import ValidationError

from superset.common.query_object import QueryObject
from superset.constants import MCP_DASHBOARD_TIME_FILTER_SUBJECT, NO_TIME_RANGE
from superset.exceptions import QueryObjectValidationError
from superset.extensions import feature_flag_manager
from superset.superset_typing import Column
from superset.utils.core import (
    FilterOperator,
    get_base_axis_columns,
    get_x_axis_label,
    is_adhoc_column,
)
from superset.utils.date_parser import (
    get_comparable_bounds,
    get_past_or_future,
    get_since_until,
    is_no_time_range,
    is_parseable_human_timedelta,
    reference_now,
)
from superset.utils.dates import get_zone

if TYPE_CHECKING:
    from superset.sql.parse import ExpressionReferences


def get_time_range_normalizer(
    datasource: Any,
    time_column: str | None = None,
    *,
    filter_column: object = None,
) -> Callable[[datetime, datetime], tuple[datetime, datetime]] | None:
    """Bind inherited comparisons to the destination column's SQL semantics."""
    normalize = getattr(datasource, "_inherit_time_bounds", None)
    if not callable(normalize):
        return None
    columns = getattr(datasource, "columns", ())
    if not isinstance(columns, (list, tuple)):
        return None
    if time_column is None:
        if isinstance(filter_column, Mapping):
            filter_column = filter_column.get("sqlExpression")
        if isinstance(filter_column, str):
            time_column = filter_column
    time_col = next((col for col in columns if col.column_name == time_column), None)
    return partial(normalize, time_col=time_col)


def get_dataset_now(datasource: Any) -> datetime | None:
    """
    The current wall-clock time in the dataset's timezone, or ``None`` to use
    the server clock when the dataset has no timezone or it does not resolve.

    Time filters read naive bounds as wall time in the dataset timezone, so
    "today" and "now" have to be read on that same clock.

    Arithmetic on the result happens on naive wall time, which is exact for days
    and longer but not for a sub-day range such as "Last hour" across a DST
    change: the repeated hour loses its ``fold`` and the skipped hour does not
    exist.
    """
    zone = get_dataset_zone(datasource)
    return datetime.now(zone).replace(tzinfo=None) if zone is not None else None


def get_dataset_zone(datasource: Any) -> ZoneInfo | None:
    """The dataset's timezone, or ``None`` when it has none or it does not resolve."""
    get_timezone = getattr(datasource, "get_dataset_timezone", None)
    return get_zone(get_timezone() if callable(get_timezone) else None)


def get_time_range_from_filters(  # pylint: disable=too-many-arguments
    time_range: str | None,
    filters: Sequence[Mapping[str, object]] | None,
    columns: list[Column] | None,
    x_axis: object = None,
    column_types: Mapping[str, bool] | None = None,
    declined: object = None,
) -> str:
    """Select the original range expression without evaluating relative dates.

    See ``get_time_range_filter`` for the filter whose range it is.
    """
    if time_range is not None:
        return time_range
    selected = get_time_range_filter(filters, columns, x_axis, column_types, declined)
    return cast(str, selected["val"]) if selected is not None else NO_TIME_RANGE


def get_time_range_filter(
    filters: Sequence[Mapping[str, object]] | None,
    columns: list[Column] | None,
    x_axis: object = None,
    column_types: Mapping[str, bool] | None = None,
    declined: object = None,
) -> Mapping[str, object] | None:
    """Return the filter whose range supplies the query bounds, if any.

    An x-axis whose datetime column is known (see ``get_usable_axis_column``)
    takes the range of a filter on it, by its label, its form data identifiers
    or that column, and has no range without one. Otherwise the filter on the
    x-axis label is used, else the first temporal range.
    """
    temporal_filters = [
        filter_
        for filter_ in filters or []
        if filter_.get("op") == FilterOperator.TEMPORAL_RANGE
        and isinstance(filter_.get("val"), str)
    ]
    if not temporal_filters:
        return None
    base_axes: list[Column] = get_base_axis_columns(columns)
    axis_column: str | None = (
        get_usable_axis_column(
            x_axis,
            column_types or {},
            declined,
            # Without a time range nothing is rewritten yet: extra filters are
            # the dashboard's, not the chart's own.
            {
                c
                for f in temporal_filters
                if not f.get("isExtra")
                for c in get_column_identifiers(f.get("col"))
            },
        )
        if base_axes
        else None
    )
    x_axis_label: str | None = get_x_axis_label(columns)
    if axis_column is None:
        return next(
            (f for f in temporal_filters if f.get("col") == x_axis_label),
            temporal_filters[0],
        )
    # The label and the form data x-axis, not the base axis expression, which a
    # Time Column override swaps in place.
    for identifier in (
        *(name for name in (x_axis_label,) if name),
        *get_column_identifiers(x_axis),
        axis_column,
    ):
        for filter_ in temporal_filters:
            if identifier in get_column_identifiers(filter_.get("col")):
                return filter_
    return None


def get_column_identifiers(column: object) -> tuple[str, ...]:
    """Return the names a column is referenced by: its label, then expression."""
    if isinstance(column, str):
        return (column,)
    if is_adhoc_column(column):  # type: ignore[arg-type]
        return tuple(
            value
            for key in ("label", "sqlExpression")
            if isinstance(value := cast(Mapping[str, object], column).get(key), str)
            and value
        )
    return ()


def get_recorded_time_range_targets(query_object: QueryObject) -> frozenset[str] | None:
    """The filters the query context factory applied the time range to, if any.

    None when it recorded none, or when the range bounds nothing (no target and
    no granularity): a time comparison then treats the filters as before.
    """
    # getattr: tests pass MagicMock and spec mocks, which lack these attributes.
    targets: object = getattr(query_object, "time_range_targets", None)
    if isinstance(targets, frozenset) and (
        targets or getattr(query_object, "granularity", None)
    ):
        return targets
    return None


def is_compared_filter(query_object: QueryObject, flt: Mapping[str, Any]) -> bool:
    """Whether a filter holds the range a time comparison replaces.

    That is a filter the query context factory applied the query's time range to
    (``time_range_targets``). Without recorded targets, or when the range bounds
    nothing, every filter is compared. The time comparison query
    (``ExploreMixin._offset_query_object``) and the time range limits check
    (``time_range_limits.enforcement``) both read it, so they shift the same
    filters.
    """
    targets: frozenset[str] | None = get_recorded_time_range_targets(query_object)
    return targets is None or bool(
        targets.intersection(get_column_identifiers(flt.get("col")))
    )


class ColumnTypes(dict[str, bool]):
    """Whether each column of a datasource is a datetime column.

    ``engine`` is the engine of the datasource's database, whose SQL dialect a
    Custom SQL x-axis is read with; None for a datasource without a database,
    read with sqlglot's generic dialect. ``qualifiers`` are the names that may
    qualify the datasource's columns in its query: its table, or the alias of a
    virtual dataset's query.
    """

    def __init__(
        self,
        types: Mapping[str, bool],
        engine: str | None = None,
        qualifiers: frozenset[str] = frozenset(),
    ):
        super().__init__(types)
        self.engine: str | None = engine
        self.qualifiers: frozenset[str] = qualifiers


def get_column_types(datasource: object) -> ColumnTypes:
    """Map a datasource's column names to whether each is a datetime column."""
    # pylint: disable=import-outside-toplevel
    from superset.models.helpers import VIRTUAL_TABLE_ALIAS

    columns: object = getattr(datasource, "columns", None)
    engine: object = getattr(
        getattr(getattr(datasource, "database", None), "db_engine_spec", None),
        "engine",
        None,
    )
    sql: object = getattr(datasource, "sql", None)
    table_name: object = getattr(datasource, "table_name", None)
    qualifiers: frozenset[str] = (
        frozenset({VIRTUAL_TABLE_ALIAS})
        if isinstance(sql, str) and sql.strip()
        else frozenset({table_name})
        if isinstance(table_name, str) and table_name
        else frozenset()
    )
    return ColumnTypes(
        {
            column["column_name"]
            if isinstance(column, dict)
            else column.column_name: bool(
                column.get("is_dttm")
                if isinstance(column, dict)
                else getattr(column, "is_dttm", False)
            )
            for column in (columns if isinstance(columns, (list, tuple)) else [])
        },
        engine if isinstance(engine, str) else None,
        qualifiers,
    )


# Default of a datasource attribute a caller may have read already: on a
# semantic view each read asks the provider for its dimensions.
FROM_DATASOURCE: Any = object()


def get_query_column_types(
    query_object: object, datasource: object = None
) -> Mapping[str, bool]:
    """Return a query's column types, read once when the query was created.

    Those its query object factory read (``QueryObject.column_types``), else
    the datasource's (``datasource``, or the query's own).
    """
    recorded: object = getattr(query_object, "column_types", None)
    if isinstance(recorded, Mapping):
        return recorded
    return get_column_types(
        datasource
        if datasource is not None
        else getattr(query_object, "datasource", None)
    )


# A Custom SQL x-axis longer than this is not parsed: its columns are a doubt.
_MAX_EXPRESSION_LENGTH = 10_000
# Text that makes the columns an expression reads uncertain: Jinja, rendered
# later, including its comments. SQL comments are found by the parse.
_DOUBTFUL_SQL: tuple[str, ...] = ("{{", "{%", "{#")


@lru_cache(maxsize=1024)
def _expression_references(expression: str, engine: str) -> ExpressionReferences | None:
    """Return the names an expression references, parsed once per engine."""
    # pylint: disable=import-outside-toplevel
    from superset.sql.parse import SQLStatement

    return SQLStatement.get_expression_column_references(expression, engine)


def resolve_axis_column(axis: object, column_types: Mapping[str, bool]) -> str | None:
    """Return the one datetime column an x-axis is or reads, or None on any doubt.

    A physical x-axis is its own column. A Custom SQL x-axis is parsed with the
    SQL dialect of the database (the ``engine`` of ``ColumnTypes``), and reads
    the dataset columns it references: quoted names exactly, unquoted names
    ignoring case. An expression that does not parse or is not a single
    expression, Jinja, comments, an unknown quoted name, an unquoted name
    matching several columns, a column qualified by another table (perhaps a
    field of a struct column), a datetime column named where the parse reads no
    column (a unit such as ``ds`` in ``TIMESTAMPDIFF(DAY, created_at, ds)``,
    which a database may read as a column), or a second datetime column all
    mean no axis column.
    """
    if isinstance(axis, str):
        return axis if column_types.get(axis) else None
    if not is_adhoc_column(axis):  # type: ignore[arg-type]
        return None
    expression: object = cast(Mapping[str, object], axis).get("sqlExpression")
    if not isinstance(expression, str):
        return None
    if expression in column_types:
        return expression if column_types[expression] else None
    if len(expression) > _MAX_EXPRESSION_LENGTH or any(
        token in expression for token in _DOUBTFUL_SQL
    ):
        return None
    engine: object = getattr(column_types, "engine", None)
    references: ExpressionReferences | None = _expression_references(
        expression, engine if isinstance(engine, str) else "base"
    )
    found: set[str] | None = (
        None if references is None else _datetime_columns(references, column_types)
    )
    return next(iter(found)) if found and len(found) == 1 else None


def _datetime_columns(
    references: ExpressionReferences, column_types: Mapping[str, bool]
) -> set[str] | None:
    """Return the datetime columns references read, or None on any doubt.

    A quoted name names the column spelled exactly so, an unquoted one the
    column spelled so ignoring case; a quoted name that is no column, an
    unquoted one matching several, a column qualified by a name other than the
    dataset's (``ColumnTypes.qualifiers``), or a datetime column among the names
    the parse reads as no column is a doubt.
    """
    by_fold: dict[str, list[str]] = {}
    for column_name in column_types:
        by_fold.setdefault(column_name.casefold(), []).append(column_name)
    qualifiers: set[str] = {
        name.casefold() for name in getattr(column_types, "qualifiers", ())
    }
    # Only a hidden datetime column can make a second datetime column read.
    if any(
        column_types.get(name, False)
        if quoted
        else any(column_types[column] for column in by_fold.get(name.casefold(), []))
        for name, quoted in references.other_names
    ):
        return None
    found: set[str] = set()
    for name, quoted, qualifier in references.columns:
        names: list[str] | None = (
            ([name] if name in column_types else None)
            if quoted
            else by_fold.get(name.casefold(), [])
        )
        if (
            names is None
            or len(names) > 1
            or (qualifier and qualifier.casefold() not in qualifiers)
        ):
            return None
        if names and column_types[names[0]]:
            found.add(names[0])
    return found


def get_own_filter_columns(
    filters: Iterable[tuple[object, bool]], extra_form_data: object
) -> set[str]:
    """Return the columns of a chart's own ``TEMPORAL_RANGE`` filters.

    Those are its filters but the ones a dashboard appends: for each temporal
    filter of ``extra_form_data`` (a cross-filter), one extra filter on the
    same column is not the chart's own. ``extra_form_data`` is an input the
    time range rewrite never changes, so the columns are the same when a query
    is rebuilt from its rewritten filters, which the rewrite may mark extra.

    :param filters: the column and the ``isExtra`` flag of each of the chart's
        ``TEMPORAL_RANGE`` filters
    :param extra_form_data: the dashboard's extra form data, if any
    """
    appended: Counter[tuple[str, ...]] = Counter()
    if isinstance(extra_form_data, Mapping):
        for key, column_key, operator_key in (
            ("filters", "col", "op"),
            ("adhoc_filters", "subject", "operator"),
        ):
            entries: object = extra_form_data.get(key)
            for entry in entries if isinstance(entries, list) else []:
                if (
                    isinstance(entry, Mapping)
                    and entry.get(operator_key) == FilterOperator.TEMPORAL_RANGE
                ):
                    appended[get_column_identifiers(entry.get(column_key))] += 1
    columns: set[str] = set()
    for column, is_extra in filters:
        identifiers: tuple[str, ...] = get_column_identifiers(column)
        if is_extra and appended[identifiers] > 0:
            appended[identifiers] -= 1
        else:
            columns.update(identifiers)
    return columns


def get_usable_axis_column(
    axis: object,
    column_types: Mapping[str, bool],
    declined: object = None,
    filter_columns: Collection[str] = (),
) -> str | None:
    """Return the x-axis datetime column, unless its author declined its filter.

    ``declined`` is the ``x_axis_time_filter_declined`` form data value: the
    x-axis for which the author answered No when Explore offered to add it to
    the filters list. The answer no longer matters once the chart has a
    ``TEMPORAL_RANGE`` filter of its own on the x-axis, among
    ``filter_columns`` (see ``get_own_filter_columns``).
    """
    axis_column: str | None = resolve_axis_column(axis, column_types)
    axis_names: tuple[str, ...] = (
        (axis_column, *get_column_identifiers(axis)) if axis_column else ()
    )
    if (
        declined is not None
        and declined in axis_names
        and not set(axis_names).intersection(filter_columns)
    ):
        return None
    return axis_column


def always_bounds_main_time_column(
    time_column: object,
    main_dttm_col: object,
    datetime_columns: Collection[str],
    always: object,
) -> bool:
    """Whether a query bounding ``time_column`` also bounds the main column.

    On a dataset that always filters its main datetime column, a query whose
    time column (granularity) is another column bounds the main datetime
    column with the same range, as ``ExploreMixin.get_sqla_query`` does.
    """
    return bool(
        always
        and time_column
        and isinstance(main_dttm_col, str)
        and main_dttm_col in datetime_columns
        and main_dttm_col != time_column
    )


def infers_main_time_column(
    x_axis: object,
    column_types: Mapping[str, bool],
    main_dttm_col: object,
    declined: object = None,
    filter_columns: Collection[str] = (),
) -> bool:
    """Whether a query takes the main datetime column as its time column.

    That is a Custom SQL x-axis whose datetime column is not known (it cannot
    be read with certainty, or its filter was declined), or is the main
    datetime column itself: with a time range and no granularity, the query
    context factory infers the dataset's main datetime column as granularity
    and bounds it. An x-axis reading another datetime column is bounded on
    that column instead.

    :param filter_columns: the columns of the chart's own ``TEMPORAL_RANGE``
        filters (see ``get_own_filter_columns``)
    """
    return bool(
        is_adhoc_column(x_axis)  # type: ignore[arg-type]
        and isinstance(main_dttm_col, str)
        and column_types.get(main_dttm_col)
        and get_usable_axis_column(x_axis, column_types, declined, filter_columns)
        in (None, main_dttm_col)
    )


@dataclass(frozen=True)
class TimeScope:
    """The time columns of a chart: where a time range lands (#39681).

    ``columns`` is None when the chart has no known time column, in which case
    every ``TEMPORAL_RANGE`` filter takes the range, as before.
    """

    columns: frozenset[str] | None
    axis_column: str | None = None
    axis_identifiers: tuple[str, ...] = ()
    main_column: str | None = None
    insert_axis: bool = False
    insert_main: bool = False


def get_time_scope(  # pylint: disable=too-many-arguments
    x_axis: object,
    declined: object,
    time_column: str | None,
    column_types: Mapping[str, bool],
    main_dttm_col: str | None,
    always_filter_main_dttm: bool,
    cross_filter_columns: Collection[str] = (),
    filter_columns: Collection[str] = (),
) -> TimeScope:
    """Return a chart's time scope from inputs a time range rewrite never changes.

    The time columns are the explicit Time Column, the x-axis (and the datetime
    column it is or reads, unless its author declined its filter), the
    dataset's main datetime column and the cross-filtered columns. They are
    known only with a Time Column or an x-axis datetime column.
    """
    axis_column: str | None = get_usable_axis_column(
        x_axis, column_types, declined, filter_columns
    )
    main_column: str | None = (
        main_dttm_col if main_dttm_col and column_types.get(main_dttm_col) else None
    )
    if time_column is None and axis_column is None:
        return TimeScope(None, main_column=main_column)
    axis_identifiers: tuple[str, ...] = get_column_identifiers(x_axis)
    columns: set[str] = {
        *axis_identifiers,
        *cross_filter_columns,
        *(c for c in (time_column, axis_column, main_column) if c),
    }
    insert_axis: bool = time_column is None and axis_column is not None
    return TimeScope(
        frozenset(columns),
        axis_column,
        axis_identifiers,
        main_column,
        insert_axis=insert_axis,
        insert_main=insert_axis
        and always_filter_main_dttm
        and main_column is not None
        and main_column != axis_column,
    )


def select_time_range_filters(
    identifiers: Sequence[tuple[str, ...]], scope: TimeScope, time_range: str
) -> tuple[list[int], list[str]]:
    """Select which ``TEMPORAL_RANGE`` filters take a time range, by column only.

    :param identifiers: the column identifiers of each ``TEMPORAL_RANGE`` filter
    :returns: the indices of the filters that take the range, and the columns
        that get a new filter: a temporal x-axis without a filter of its own,
        then the main datetime column on "Always filter main datetime column"
        datasets
    """
    if scope.columns is None:
        return list(range(len(identifiers))), []
    columns: frozenset[str] = scope.columns
    targets: list[int] = [
        index for index, names in enumerate(identifiers) if columns.intersection(names)
    ]
    if is_no_time_range(time_range):
        return targets, []
    present: set[str] = {name for names in identifiers for name in names}
    inserts: list[str] = []
    if (
        scope.insert_axis
        and scope.axis_column is not None
        and not present.intersection({scope.axis_column, *scope.axis_identifiers})
    ):
        inserts.append(scope.axis_column)
    if scope.insert_main and scope.main_column and scope.main_column not in present:
        inserts.append(scope.main_column)
    return targets, inserts


def get_chart_time_scope(  # pylint: disable=too-many-arguments
    form_data: Mapping[str, object],
    time_range: str | None,
    time_column: str | None,
    datasource: object,
    time_filter_subject: object = None,
    filter_columns: Collection[str] = (),
    *,
    column_types: Mapping[str, bool] | None = None,
    main_dttm_col: object = FROM_DATASOURCE,
) -> TimeScope:
    """Return the time scope of a chart from its form data and datasource.

    :param form_data: the chart's form data: its ``x_axis``, the
        ``x_axis_time_filter_declined`` answer and the ``extra_form_data``
        whose temporal filters carrying ``time_range`` are cross-filters
    :param time_column: the chart's explicit Time Column, if any
    :param time_filter_subject: a column the chart declares as its time filter
        subject (MCP generated charts); a Time Column if it is a datetime column
    :param filter_columns: the columns of the chart's ``TEMPORAL_RANGE`` filters
    :param column_types: the datasource's column types, when already read
    :param main_dttm_col: the datasource's main datetime column, when already
        read (on a semantic view each read asks the provider)
    """
    if column_types is None:
        column_types = get_column_types(datasource)
    if main_dttm_col is FROM_DATASOURCE:
        main_dttm_col = getattr(datasource, "main_dttm_col", None)
    extra: object = form_data.get("extra_form_data")
    filters: object = extra.get("filters") if isinstance(extra, Mapping) else None
    if time_column is None and isinstance(time_filter_subject, str):
        time_column = (
            time_filter_subject if column_types.get(time_filter_subject) else None
        )
    return get_time_scope(
        form_data.get("x_axis"),
        form_data.get("x_axis_time_filter_declined"),
        time_column,
        column_types,
        cast(str | None, main_dttm_col),
        bool(getattr(datasource, "always_filter_main_dttm", False)),
        {
            identifier
            for filter_ in (filters if isinstance(filters, list) else [])
            if isinstance(filter_, Mapping)
            and filter_.get("op") == FilterOperator.TEMPORAL_RANGE
            and filter_.get("val") == time_range
            for identifier in get_column_identifiers(filter_.get("col"))
        },
        filter_columns,
    )


def get_time_scope_source(
    datasource: object, form_data: Mapping[str, Any]
) -> object | None:
    """Return what a chart's time columns are read from, for Explore.

    A SQL dataset is read directly. A semantic view's columns come from its
    provider, so they are read from its datasource data (``datasource.data``),
    and only when the dashboard context in ``form_data`` needs them: a time
    range or Time Column override, and a time filter for it to land on.
    Otherwise, or on a provider fault, they are unknown (None), and a dashboard
    time range lands on every time filter, as before.
    """
    # pylint: disable=import-outside-toplevel
    from sqlalchemy.exc import SQLAlchemyError

    from superset.exceptions import SupersetException
    from superset.utils.core import DatasourceType

    if getattr(datasource, "type", None) != DatasourceType.SEMANTIC_VIEW:
        return datasource
    extra_form_data: object = form_data.get("extra_form_data")
    adhoc_filters: object = form_data.get("adhoc_filters")
    if not (
        isinstance(extra_form_data, Mapping)
        and (
            extra_form_data.get("time_range") is not None
            or extra_form_data.get("granularity_sqla") is not None
        )
        and isinstance(adhoc_filters, list)
        and any(
            isinstance(filter_, Mapping)
            and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE
            for filter_ in adhoc_filters
        )
    ):
        return None
    try:
        data: Mapping[str, Any] = cast(Any, datasource).data
    except (SupersetException, SQLAlchemyError):
        return None
    return datasource_data_time_columns(data)


def datasource_data_time_columns(data: Mapping[str, Any]) -> SimpleNamespace:
    """Return the time columns of a datasource as its serialized data has them."""
    return SimpleNamespace(
        columns=data.get("columns") or [],
        main_dttm_col=data.get("main_dttm_col"),
        always_filter_main_dttm=bool(data.get("always_filter_main_dttm")),
    )


def get_explore_time_scope(
    form_data: Mapping[str, object], datasource: object
) -> dict[str, Any]:
    """Return a chart's own time scope, for Explore opened from a dashboard.

    Only the dashboard knows its Time Column override and cross-filters, which
    Explore adds to this scope, as the query context factory does.

    :returns: ``known``, whether the chart's time columns are known without a
        dashboard Time Column; ``columns``, the x-axis identifiers, the x-axis
        datetime column and the main datetime column; ``time_column``, the
        chart's own Time Column; ``axis_time_column``, the x-axis column whose
        time filter a Time Column override replaces (``get_time_column_filter``);
        for a Mixed Timeseries chart, ``secondary``, the same for query B, whose
        own filters are ``adhoc_filters_b``
    """
    scope: dict[str, Any] = _explore_query_time_scope(form_data, datasource)
    if form_data.get("viz_type") == "mixed_timeseries":
        # pylint: disable=import-outside-toplevel
        from superset.common.form_data_query_context import (
            retain_mixed_timeseries_secondary_form_data,
        )

        scope["secondary"] = _explore_query_time_scope(
            retain_mixed_timeseries_secondary_form_data(form_data), datasource
        )
    return scope


def _explore_query_time_scope(
    form_data: Mapping[str, object], datasource: object
) -> dict[str, Any]:
    """Return the time scope of the query a chart's form data builds."""
    column_types: dict[str, bool] = get_column_types(datasource)
    adhoc_filters: object = form_data.get("adhoc_filters")
    filter_columns: set[str] = {
        identifier
        for filter_ in (adhoc_filters if isinstance(adhoc_filters, list) else [])
        if isinstance(filter_, Mapping)
        and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE
        and filter_.get("expressionType") == "SIMPLE"
        # Explore appends the dashboard's filters as extra: not the chart's own.
        and not filter_.get("isExtra")
        for identifier in get_column_identifiers(filter_.get("subject"))
    }
    subject: object = form_data.get(MCP_DASHBOARD_TIME_FILTER_SUBJECT)
    time_column: str | None = next(
        (
            column
            for column in (
                form_data.get("granularity"),
                form_data.get("granularity_sqla"),
                subject
                if isinstance(subject, str) and column_types.get(subject)
                else None,
            )
            if isinstance(column, str) and column
        ),
        None,
    )
    x_axis: object = form_data.get("x_axis")
    scope = get_chart_time_scope(
        form_data, None, time_column, datasource, filter_columns=filter_columns
    )
    axis_column: str | None = get_usable_axis_column(
        x_axis,
        column_types,
        form_data.get("x_axis_time_filter_declined"),
        filter_columns,
    )
    axis_expression: object = (
        cast(Mapping[str, object], x_axis).get("sqlExpression")
        if isinstance(x_axis, Mapping)
        else x_axis
    )
    return {
        "known": scope.columns is not None,
        "columns": list(
            dict.fromkeys(
                [
                    *get_column_identifiers(x_axis),
                    *(c for c in (axis_column, scope.main_column) if c),
                ]
            )
        ),
        "time_column": time_column,
        "axis_time_column": axis_expression
        if isinstance(axis_expression, str) and column_types.get(axis_expression)
        else None,
    }


def get_time_column_filter(
    x_axis: object,
    time_column: str,
    datetime_columns: Collection[str],
    filter_columns: Sequence[object],
) -> object:
    """Return the column of the time filter a Time Column replaces, if any.

    That is a temporal x-axis, else the Time Column itself if a filter is on
    it, else the first temporal filter's column.

    :param filter_columns: the columns of the chart's ``TEMPORAL_RANGE`` filters
    """
    expression: object = (
        cast(Mapping[str, object], x_axis).get("sqlExpression")
        if isinstance(x_axis, Mapping)
        else x_axis
    )
    if isinstance(expression, str) and expression in datetime_columns:
        return expression
    if not filter_columns:
        return None
    return next(
        (
            column
            for column in filter_columns
            if time_column in get_column_identifiers(column)
        ),
        filter_columns[0],
    )


def get_since_until_from_time_range(
    time_range: str | None = None,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
    *,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    with reference_now(now):
        return get_since_until(
            relative_start=(extras or {}).get(
                "relative_start", current_app.config["DEFAULT_RELATIVE_START_TIME"]
            ),
            relative_end=(extras or {}).get(
                "relative_end", current_app.config["DEFAULT_RELATIVE_END_TIME"]
            ),
            time_range=time_range,
            time_shift=time_shift,
            instant_time_comparison_range=(extras or {}).get(
                "instant_time_comparison_range"
            ),
            time_range_normalizer=time_range_normalizer,
        )


def is_valid_date(date_string: str) -> bool:
    try:
        datetime.strptime(date_string, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def is_valid_date_range(date_range: str) -> bool:
    try:
        start_date, end_date = date_range.split(":")
        datetime.strptime(start_date.strip(), "%Y-%m-%d")
        datetime.strptime(end_date.strip(), "%Y-%m-%d")
        return True
    except ValueError:
        return False


def get_offset_custom_or_inherit(
    offset: str,
    outer_from_dttm: datetime,
    outer_to_dttm: datetime,
) -> str:
    """
    Get the time offset for custom or inherit.

    :param offset: The offset string.
    :param outer_from_dttm: The outer from datetime.
    :param outer_to_dttm: The outer to datetime.
    :returns: The time offset.
    """
    if offset == "inherit":
        # Shift back by the full length of the range, so the comparison
        # covers the period immediately preceding it. The duration is
        # expressed in seconds rather than days because ``timedelta.days``
        # truncates: a 12-hour range would yield "0 days ago" and compare
        # the range against itself, and a 36-hour range would shift by a
        # single day and overlap it. Whole-day ranges resolve to the same
        # instant either way.
        from_comparison, to_comparison = get_comparable_bounds(
            outer_from_dttm, outer_to_dttm
        )
        duration = to_comparison - from_comparison
        return f"{int(duration.total_seconds())} seconds ago"
    if is_valid_date(offset):
        offset_date = datetime.strptime(offset, "%Y-%m-%d")
        from_comparison, date_comparison = get_comparable_bounds(
            outer_from_dttm, offset_date
        )
        return f"{(from_comparison - date_comparison).days} days ago"
    return ""


def get_time_offset_range(
    offset: str, since: datetime, until: datetime
) -> tuple[datetime | None, datetime | None]:
    """
    Return the range a time comparison offset compares ``since``/``until`` with.

    Handles a relative offset (``"1 year ago"``), a custom date (``"2025-01-01"``),
    ``"inherit"`` and, behind ``DATE_RANGE_TIMESHIFTS_ENABLED``, a date range
    (``"2025-01-01 : 2025-03-31"``).

    :raises QueryObjectValidationError: if the offset is a date range and
        ``DATE_RANGE_TIMESHIFTS_ENABLED`` is off, if the date range is invalid,
        or if a relative offset cannot be parsed.
    """
    if is_valid_date_range(offset):
        if not feature_flag_manager.is_feature_enabled("DATE_RANGE_TIMESHIFTS_ENABLED"):
            raise QueryObjectValidationError(
                "Date range timeshifts are not enabled. "
                "Please contact your administrator to enable the "
                "DATE_RANGE_TIMESHIFTS_ENABLED feature flag."
            )
        try:
            return get_since_until_from_time_range(time_range=offset)
        except ValueError as ex:
            raise QueryObjectValidationError(str(ex)) from ex

    if is_valid_date(offset) or offset == "inherit":
        offset = get_offset_custom_or_inherit(offset, since, until)
    elif not is_parseable_human_timedelta(offset):
        # get_past_or_future silently returns the source time for offsets it
        # cannot parse; querying with an unshifted window would present the
        # current period's data as the comparison series. The parse flag (not
        # a zero delta) is the unparseability signal, so legitimate zero-shift
        # offsets like "0 days ago" pass through.
        raise QueryObjectValidationError(
            _(
                "Unable to interpret the time offset: "
                "%(offset)s. Use a relative time such as "
                '"1 month ago".',
                offset=offset,
            )
        )
    return get_past_or_future(offset, since), get_past_or_future(offset, until)


# pylint: disable=invalid-name
def get_since_until_from_temporal_filter(
    time_range: str,
    column: str,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
    *,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Parse one temporal filter's range, reporting a bad range as a bad request.

    ``get_time_range_from_filters`` picks a single temporal filter, and only
    that one is parsed while the query context is built, where
    ``ChartDataRestApi`` answers 400 for a range it cannot parse. Every temporal
    filter is parsed again when the SQL is built, and that runs outside the
    handlers that answer 400, so a bad range in any other filter would reach
    ``app.errorhandler(Exception)`` and answer 500.

    :param time_range: The range expression, as the filter carries it.
    :param column: The filtered column, to say which filter is at fault.
    :param time_shift: An offset to apply to the parsed range.
    :param extras: Query extras holding the relative-date anchors.
    :param time_range_normalizer: Destination column's SQL time semantics.
    :param now: Wall-clock time to resolve relative dates against.
    :return: The parsed bounds
    :raises QueryObjectValidationError: If the range is unusable
    """
    try:
        return get_since_until_from_time_range(
            time_range=time_range,
            time_shift=time_shift,
            extras=extras,
            time_range_normalizer=time_range_normalizer,
            now=now,
        )
    except (ValidationError, ValueError) as ex:
        # ``TimeRangeParseFailError`` and ``TimeRangeAmbiguousError`` are
        # marshmallow ``ValidationError``s, which only the query-context
        # handlers answer 400 for; the rest arrive as a bare ``ValueError``.
        raise QueryObjectValidationError(
            _(
                "Invalid time range for %(column)s: %(message)s",
                column=column,
                message=str(ex),
            )
        ) from ex


def get_since_until_from_query_object(
    query_object: QueryObject,
    *,
    follow_axis: bool = False,
) -> tuple[datetime | None, datetime | None]:
    """Resolve the explicit range or the temporal filter used by the main query.

    Without a time range, the filter is selected as on master (the x-axis
    label's, else the first): the time comparison rewrites that filter, so a
    comparison without a recorded range follows master.

    :param follow_axis: select the filter as the main query's bounds do, with
        the x-axis known (``get_time_range_from_filters``): a temporal x-axis
        without a filter of its own then has no bounds, rather than another
        column's range
    """
    time_range = query_object.time_range
    selected = (
        get_time_range_filter(
            query_object.filter,
            query_object.columns,
            *(
                (
                    query_object.x_axis,
                    get_query_column_types(query_object),
                    query_object.x_axis_time_filter_declined,
                )
                if follow_axis
                else ()
            ),
        )
        if time_range is None
        else None
    )
    if selected is not None:
        time_range = cast(str, selected["val"])

    return get_since_until_from_time_range(
        time_range=time_range,
        time_shift=query_object.time_shift,
        extras=query_object.extras,
        time_range_normalizer=get_time_range_normalizer(
            query_object.datasource,
            query_object.granularity,
            filter_column=selected.get("col") if selected is not None else None,
        ),
        now=get_dataset_now(query_object.datasource),
    )
