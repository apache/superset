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

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from flask import current_app
from flask_babel import gettext as _
from marshmallow import ValidationError

from superset.common.query_object import QueryObject
from superset.constants import MCP_DASHBOARD_TIME_FILTER_SUBJECT, NO_TIME_RANGE
from superset.exceptions import QueryObjectValidationError
from superset.superset_typing import Column
from superset.utils.core import (
    FilterOperator,
    get_base_axis_columns,
    get_x_axis_label,
    is_adhoc_column,
)
from superset.utils.date_parser import get_since_until, is_no_time_range


def get_time_range_from_filters(
    time_range: str | None,
    filters: Sequence[Mapping[str, object]] | None,
    columns: list[Column] | None,
    x_axis: object = None,
    column_types: Mapping[str, bool] | None = None,
    declined: object = None,
) -> str:
    """Select the original range expression without evaluating relative dates.

    An x-axis whose datetime column is known (see ``get_usable_axis_column``)
    takes the range of a filter on it, by its label, its form data identifiers
    or that column, and has no range without one. Otherwise the filter on the
    x-axis label is used, else the first temporal range.
    """
    if time_range is not None:
        return time_range
    temporal_filters: list[Mapping[str, object]] = [
        filter_
        for filter_ in filters or []
        if filter_.get("op") == FilterOperator.TEMPORAL_RANGE
        and isinstance(filter_.get("val"), str)
    ]
    if not temporal_filters:
        return NO_TIME_RANGE
    base_axes: list[Column] = get_base_axis_columns(columns)
    axis_column: str | None = (
        get_usable_axis_column(
            x_axis,
            column_types or {},
            declined,
            {c for f in temporal_filters for c in get_column_identifiers(f.get("col"))},
        )
        if base_axes
        else None
    )
    x_axis_label: str | None = get_x_axis_label(columns)
    if axis_column is None:
        return cast(
            str,
            next(
                (f for f in temporal_filters if f.get("col") == x_axis_label),
                temporal_filters[0],
            ).get("val"),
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
                return cast(str, filter_.get("val"))
    return NO_TIME_RANGE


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


def get_column_types(datasource: object) -> dict[str, bool]:
    """Map a datasource's column names to whether each is a datetime column."""
    columns: object = getattr(datasource, "columns", None)
    return {
        column["column_name"] if isinstance(column, dict) else column.column_name: bool(
            column.get("is_dttm")
            if isinstance(column, dict)
            else getattr(column, "is_dttm", False)
        )
        for column in (columns if isinstance(columns, (list, tuple)) else [])
    }


# The tokens of a Custom SQL expression the axis reader understands. Quoted
# names and identifiers are length-bounded, so no opener makes the scan rescan
# the rest of the expression (no quadratic backtracking); text matching none of
# them makes the columns the expression reads uncertain.
_SQL_TOKEN = re.compile(
    r"(?P<space>\s+)"
    r'|"(?P<double>[^"]{1,255})"'
    r"|`(?P<backtick>[^`]{1,255})`"
    r"|\[(?P<bracket>[^\[\]]{1,255})\]"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]{0,254})(?![A-Za-z0-9_])"
    r"|(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?![A-Za-z0-9_])"
    r"|(?P<punctuation>[(),.+\-*/%<>=!|&:;^~])"
)
# A string literal, with doubled quotes as escapes; bounded like the names.
_STRING_LITERAL = re.compile(r"'(?:[^']|''){0,4096}'")
# Text that makes the columns an expression reads uncertain.
_DOUBTFUL_SQL: tuple[str, ...] = ("{{", "{%", "--", "/*")
# Date-part, interval-unit, time zone, type and literal-prefix keywords
# (INTERVAL 1 DAY, DATE_TRUNC(x, MONTH), AT TIME ZONE, DATE '2020-01-01'): a
# column with such a name makes the columns an expression reads uncertain.
_TEMPORAL_KEYWORDS: frozenset[str] = frozenset(
    {
        "century",
        "date",
        "datetime",
        "day",
        "dayofweek",
        "dayofyear",
        "decade",
        "dow",
        "doy",
        "epoch",
        "hour",
        "interval",
        "isodow",
        "isoyear",
        "microsecond",
        "millennium",
        "millisecond",
        "minute",
        "month",
        "nanosecond",
        "quarter",
        "second",
        "time",
        "timestamp",
        "timestamptz",
        "timezone",
        "week",
        "year",
        "zone",
    }
)


def resolve_axis_column(axis: object, column_types: Mapping[str, bool]) -> str | None:
    """Return the one datetime column an x-axis is or reads, or None on any doubt.

    A physical x-axis is its own column. A Custom SQL x-axis reads the dataset
    columns named in its expression outside string literals: quoted names
    exactly, unquoted names ignoring case. Jinja, comments, an unterminated
    literal, an unknown quoted name, an unquoted name matching several columns,
    or a second datetime column all mean no axis column.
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
    if any(token in expression for token in _DOUBTFUL_SQL):
        return None
    expression = _STRING_LITERAL.sub(" ", expression)
    if "'" in expression:
        return None
    found: set[str] | None = _read_datetime_columns(expression, column_types)
    return next(iter(found)) if found and len(found) == 1 else None


def _tokenize(expression: str) -> list[tuple[str, str]] | None:
    """Split an expression into (kind, text) tokens, or None if it has others."""
    tokens: list[tuple[str, str]] = []
    position: int = 0
    while position < len(expression):
        match = _SQL_TOKEN.match(expression, position)
        if match is None:
            return None
        kind: str = cast(str, match.lastgroup)
        if kind != "space":
            tokens.append((kind, cast(str, match.group(kind))))
        position = match.end()
    return tokens


def _names_no_column(tokens: list[tuple[str, str]], index: int) -> bool:
    """Whether the name at ``index`` is a function, type or keyword."""
    before: str = tokens[index - 1][1].casefold() if index else ""
    after: str = tokens[index + 1][1].casefold() if index + 1 < len(tokens) else ""
    return after in ("(", "from") or before == "as"


def _read_datetime_columns(
    expression: str, column_types: Mapping[str, bool]
) -> set[str] | None:
    """Return the datetime columns an expression names, or None on any doubt.

    An unquoted name before ``(``, after ``AS`` or before ``FROM`` is a
    function, type or keyword (``DATE(x)``, ``CAST(x AS date)``,
    ``EXTRACT(year FROM x)``), not a column, and so is a date-part, type or
    literal keyword (``INTERVAL 1 DAY``, ``DATE '2020-01-01'``); when it also
    names a column, which one the expression reads is uncertain.
    """
    tokens: list[tuple[str, str]] | None = _tokenize(expression)
    if tokens is None:
        return None
    by_fold: dict[str, list[str]] = {}
    for column_name in column_types:
        by_fold.setdefault(column_name.casefold(), []).append(column_name)
    found: set[str] = set()
    for index in range(len(tokens)):
        names: list[str] | None = _token_columns(tokens, index, column_types, by_fold)
        if names is None or len(names) > 1:
            return None
        if names and column_types[names[0]]:
            found.add(names[0])
    return found


def _token_columns(
    tokens: list[tuple[str, str]],
    index: int,
    column_types: Mapping[str, bool],
    by_fold: Mapping[str, list[str]],
) -> list[str] | None:
    """Return the columns a token may name, or None when that is uncertain."""
    kind, text = tokens[index]
    if kind in ("punctuation", "number"):
        return []
    if kind != "name":  # a quoted name names exactly one column
        return [text] if text in column_types else None
    if text.casefold() in ("as", "from"):
        return []
    names: list[str] = by_fold.get(text.casefold(), [])
    if _names_no_column(tokens, index) or text.casefold() in _TEMPORAL_KEYWORDS:
        return None if names else []
    return names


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
    ``TEMPORAL_RANGE`` filter on the x-axis, among ``filter_columns``.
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


def get_chart_time_scope(
    form_data: Mapping[str, object],
    time_range: str | None,
    time_column: str | None,
    datasource: object,
    time_filter_subject: object = None,
    filter_columns: Collection[str] = (),
) -> TimeScope:
    """Return the time scope of a chart from its form data and datasource.

    :param form_data: the chart's form data: its ``x_axis``, the
        ``x_axis_time_filter_declined`` answer and the ``extra_form_data``
        whose temporal filters carrying ``time_range`` are cross-filters
    :param time_column: the chart's explicit Time Column, if any
    :param time_filter_subject: a column the chart declares as its time filter
        subject (MCP generated charts); a Time Column if it is a datetime column
    :param filter_columns: the columns of the chart's ``TEMPORAL_RANGE`` filters
    """
    column_types: dict[str, bool] = get_column_types(datasource)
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
        cast(str | None, getattr(datasource, "main_dttm_col", None)),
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
        time filter a Time Column override replaces (``get_time_column_filter``)
    """
    column_types: dict[str, bool] = get_column_types(datasource)
    adhoc_filters: object = form_data.get("adhoc_filters")
    filter_columns: set[str] = {
        identifier
        for filter_ in (adhoc_filters if isinstance(adhoc_filters, list) else [])
        if isinstance(filter_, Mapping)
        and filter_.get("operator") == FilterOperator.TEMPORAL_RANGE
        and filter_.get("expressionType") == "SIMPLE"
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
    return time_column if time_column in filter_columns else filter_columns[0]


def get_since_until_from_time_range(
    time_range: str | None = None,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
) -> tuple[datetime | None, datetime | None]:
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
    )


# pylint: disable=invalid-name
def get_since_until_from_temporal_filter(
    time_range: str,
    column: str,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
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
    :return: The parsed bounds
    :raises QueryObjectValidationError: If the range is unusable
    """
    try:
        return get_since_until_from_time_range(
            time_range=time_range,
            time_shift=time_shift,
            extras=extras,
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
) -> tuple[datetime | None, datetime | None]:
    """
    this function will return since and until by tuple if
    1) the time_range is in the query object.
    2) the x-axis column is in the columns field
       and its corresponding `temporal_range` filter is in the adhoc filters.
    :param query_object: a valid query object
    :return: since and until by tuple
    """
    if query_object.time_range:
        return get_since_until_from_time_range(
            time_range=query_object.time_range,
            time_shift=query_object.time_shift,
            extras=query_object.extras,
        )

    time_range = None
    for flt in query_object.filter:
        if flt.get("op") == FilterOperator.TEMPORAL_RANGE and isinstance(
            flt.get("val"), str
        ):
            time_range = cast(str, flt.get("val"))

    return get_since_until_from_time_range(
        time_range=time_range,
        time_shift=query_object.time_shift,
        extras=query_object.extras,
    )
