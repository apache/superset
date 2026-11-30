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
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast

from flask import current_app
from flask_babel import gettext as _
from marshmallow import ValidationError

from superset.common.query_object import QueryObject
from superset.constants import NO_TIME_RANGE
from superset.exceptions import QueryObjectValidationError
from superset.superset_typing import Column
from superset.utils.core import (
    FilterOperator,
    get_base_axis_columns,
    get_x_axis_label,
    is_adhoc_column,
)
from superset.utils.date_parser import get_since_until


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
    takes the range of a filter on it, by label, expression or that column,
    and has no range without one. Otherwise the filter on the x-axis label is
    used, else the first temporal range.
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
        get_usable_axis_column(x_axis, column_types or {}, declined)
        if base_axes
        else None
    )
    if axis_column is None:
        x_axis_label: str | None = get_x_axis_label(columns)
        return cast(
            str,
            next(
                (f for f in temporal_filters if f.get("col") == x_axis_label),
                temporal_filters[0],
            ).get("val"),
        )
    for identifier in (
        *get_column_identifiers(base_axes[0]),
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


# Quoted names are length-bounded so an unterminated opener cannot make the scan
# rescan the rest of the expression from every opener (quadratic backtracking).
_SQL_IDENTIFIER = re.compile(
    r'"([^"]{1,255})"|`([^`]{1,255})`|\[([^\[\]]{1,255})\]|([A-Za-z_]\w{0,254})'
)
# A string literal, with doubled quotes as escapes; bounded like the names.
_STRING_LITERAL = re.compile(r"'(?:[^']|''){0,4096}'")
# Text that makes the columns an expression reads uncertain.
_DOUBTFUL_SQL: tuple[str, ...] = ("{{", "{%", "--", "/*")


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


def _read_datetime_columns(
    expression: str, column_types: Mapping[str, bool]
) -> set[str] | None:
    """Return the datetime columns an expression names, or None on any doubt."""
    by_fold: dict[str, list[str]] = {}
    for column_name in column_types:
        by_fold.setdefault(column_name.casefold(), []).append(column_name)
    found: set[str] = set()
    for match in _SQL_IDENTIFIER.finditer(expression):
        *quoted_names, bare = match.groups()
        quoted: str | None = next((name for name in quoted_names if name), None)
        if quoted is not None and quoted not in column_types:
            return None
        names: list[str] = [quoted] if quoted else by_fold.get(bare.casefold(), [])
        if len(names) > 1:
            return None
        if names and column_types[names[0]]:
            found.add(names[0])
    return found


def get_usable_axis_column(
    axis: object, column_types: Mapping[str, bool], declined: object = None
) -> str | None:
    """Return the x-axis datetime column, unless its author declined its filter.

    ``declined`` is the ``x_axis_time_filter_declined`` form data value: the
    x-axis for which the author answered No when Explore offered to add it to
    the filters list.
    """
    axis_column: str | None = resolve_axis_column(axis, column_types)
    if (
        axis_column is not None
        and declined is not None
        and (declined in (axis_column, *get_column_identifiers(axis)))
    ):
        return None
    return axis_column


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
