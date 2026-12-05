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

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from functools import partial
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
    get_x_axis_label,
)
from superset.utils.date_parser import get_since_until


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


def get_time_range_from_filters(
    time_range: str | None,
    filters: Sequence[Mapping[str, object]] | None,
    columns: list[Column] | None,
) -> str:
    """Select the original range expression without evaluating relative dates."""
    if time_range is not None:
        return time_range
    selected = get_time_range_filter(filters, columns)
    return cast(str, selected["val"]) if selected is not None else NO_TIME_RANGE


def get_time_range_filter(
    filters: Sequence[Mapping[str, object]] | None,
    columns: list[Column] | None,
) -> Mapping[str, object] | None:
    """Return the filter whose range supplies the query bounds."""
    temporal_filters = [
        filter_
        for filter_ in filters or []
        if filter_.get("op") == FilterOperator.TEMPORAL_RANGE
        and isinstance(filter_.get("val"), str)
    ]
    if not temporal_filters:
        return None
    x_axis_label = get_x_axis_label(columns)
    return next(
        (filter_ for filter_ in temporal_filters if filter_.get("col") == x_axis_label),
        temporal_filters[0],
    )


def get_since_until_from_time_range(
    time_range: str | None = None,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
    *,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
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
        time_range_normalizer=time_range_normalizer,
    )


# pylint: disable=invalid-name
def get_since_until_from_temporal_filter(
    time_range: str,
    column: str,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
    *,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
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
    :return: The parsed bounds
    :raises QueryObjectValidationError: If the range is unusable
    """
    try:
        return get_since_until_from_time_range(
            time_range=time_range,
            time_shift=time_shift,
            extras=extras,
            time_range_normalizer=time_range_normalizer,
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
            time_range_normalizer=get_time_range_normalizer(
                query_object.datasource, query_object.granularity
            ),
        )

    time_range = None
    filter_column = None
    for flt in query_object.filter:
        if flt.get("op") == FilterOperator.TEMPORAL_RANGE and isinstance(
            flt.get("val"), str
        ):
            time_range = cast(str, flt.get("val"))
            filter_column = flt.get("col")

    return get_since_until_from_time_range(
        time_range=time_range,
        time_shift=query_object.time_shift,
        extras=query_object.extras,
        time_range_normalizer=get_time_range_normalizer(
            query_object.datasource,
            query_object.granularity,
            filter_column=filter_column,
        ),
    )
