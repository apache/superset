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
from zoneinfo import ZoneInfo

from flask import current_app
from flask_babel import gettext as _
from marshmallow import ValidationError

from superset.common.query_object import QueryObject
from superset.constants import NO_TIME_RANGE
from superset.exceptions import QueryObjectValidationError
from superset.extensions import feature_flag_manager
from superset.superset_typing import Column
from superset.utils.core import (
    FilterOperator,
    get_x_axis_label,
)
from superset.utils.date_parser import (
    get_comparable_bounds,
    get_past_or_future,
    get_since_until,
    is_parseable_human_timedelta,
    previous_period_phrase,
    reference_now,
    shift_range,
)
from superset.utils.temporal_semantics import parse_dataset_zone, TemporalSemantics


def get_zone_from_datasource(datasource: object | None) -> ZoneInfo | None:
    """
    The zone relative dates must be evaluated in for ``datasource``, if any.

    Reads ``datasource.temporal_semantics`` -- the single resolved answer -- and
    never re-derives the zone, the deployment default or the feature flag. It is
    ``None`` when the datasource is absent, has no ``temporal_semantics`` (a
    semantic view, a SQL Lab query), or the feature flag is off. Its
    ``get_dataset_now`` is the clock then.
    """
    semantics = getattr(datasource, "temporal_semantics", None)
    return semantics.zone if isinstance(semantics, TemporalSemantics) else None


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
    return parse_dataset_zone(get_timezone() if callable(get_timezone) else None)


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
    datasource: object | None = None,
    zone: ZoneInfo | None = None,
    *,
    time_range_normalizer: Callable[[datetime, datetime], tuple[datetime, datetime]]
    | None = None,
) -> tuple[datetime | None, datetime | None]:
    """
    Evaluate ``time_range`` to concrete bounds.

    :param datasource: when given, "today" and "now" are read on its clock: in the
        zone of its ``temporal_semantics``, else at its ``get_dataset_now``
    :param zone: an already-resolved zone; wins over ``datasource``.

    With neither a zone nor a datasource that has one, the server's clock is used.
    """
    if zone is None:
        zone = get_zone_from_datasource(datasource)
    with reference_now(get_dataset_now(datasource)):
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
            zone=zone,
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
    zone: ZoneInfo | None = None,
) -> str:
    """
    Get the time offset for custom or inherit.

    :param offset: The offset string.
    :param outer_from_dttm: The outer from datetime.
    :param outer_to_dttm: The outer to datetime.
    :param zone: The zone of the dataset, to measure the range in.
    :returns: The time offset.
    """
    if offset == "inherit" and zone is not None:
        return previous_period_phrase(outer_from_dttm, outer_to_dttm, zone)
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
    offset: str, since: datetime, until: datetime, zone: ZoneInfo | None = None
) -> tuple[datetime | None, datetime | None]:
    """
    Return the range a time comparison offset compares ``since``/``until`` with.

    Handles a relative offset (``"1 year ago"``), a custom date (``"2025-01-01"``),
    ``"inherit"`` and, behind ``DATE_RANGE_TIMESHIFTS_ENABLED``, a date range
    (``"2025-01-01 : 2025-03-31"``).

    :param zone: the zone of the dataset. Hours are elapsed time in it.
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
        offset = get_offset_custom_or_inherit(offset, since, until, zone)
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
    if zone is not None:
        return shift_range(since, until, offset, zone)
    return get_past_or_future(offset, since), get_past_or_future(offset, until)


# pylint: disable=invalid-name
def get_since_until_from_temporal_filter(
    time_range: str,
    column: str,
    time_shift: str | None = None,
    extras: dict[str, Any] | None = None,
    datasource: object | None = None,
    zone: ZoneInfo | None = None,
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
    :param datasource: the filtered datasource, for its resolved zone.
    :param zone: an already-resolved zone; wins over ``datasource``.
    :param time_range_normalizer: Destination column's SQL time semantics.
    :return: The parsed bounds
    :raises QueryObjectValidationError: If the range is unusable
    """
    try:
        return get_since_until_from_time_range(
            time_range=time_range,
            time_shift=time_shift,
            extras=extras,
            datasource=datasource,
            zone=zone,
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


def get_compared_filter_range(
    time_range: str, column: str, offset: str, datasource: object | None
) -> tuple[datetime | None, datetime | None]:
    """
    The range a relative time comparison compares one temporal filter with.

    In a zone it is shifted as ``get_time_offset_range`` shifts the range of the
    query, so that the comparison does not depend on the type of the axis.

    :raises QueryObjectValidationError: If the range or the offset is unusable
    """
    zone = get_zone_from_datasource(datasource)
    since, until = get_since_until_from_temporal_filter(
        time_range=time_range,
        column=column,
        time_shift=None if zone else offset,
        datasource=datasource,
    )
    if zone is None:
        return since, until
    try:
        return shift_range(since, until, offset, zone)
    except ValueError as ex:
        raise QueryObjectValidationError(str(ex)) from ex


def get_since_until_from_query_object(
    query_object: QueryObject,
) -> tuple[datetime | None, datetime | None]:
    """Resolve the explicit range or the temporal filter used by the main query."""
    time_range = query_object.time_range
    selected = (
        get_time_range_filter(query_object.filter, query_object.columns)
        if time_range is None
        else None
    )
    if selected is not None:
        time_range = cast(str, selected["val"])

    return get_since_until_from_time_range(
        time_range=time_range,
        time_shift=query_object.time_shift,
        extras=query_object.extras,
        datasource=query_object.datasource,
        time_range_normalizer=get_time_range_normalizer(
            query_object.datasource,
            query_object.granularity,
            filter_column=selected.get("col") if selected is not None else None,
        ),
    )
