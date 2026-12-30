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

"""Evidence a query result carries about itself.

Shared by the MCP data tools so each reports, from the engine's own payload:

- whether rows were cut at the row limit (``truncated`` true/false/null),
  using a one-row probe past the limit;
- which requested filters the engine applied, rejected or left unresolved.

Nothing here is derived from the request alone: a status is either read from
the query engine's report or is ``unresolved``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, cast, Literal

from superset.mcp_service.common.evidence_schemas import (
    FILTER_APPLIED,
    FILTER_REJECTED,
    FILTER_UNRESOLVED,
    FilterStatus,
)

TEMPLATE_CONSUMED_REASON = (
    "consumed by the dataset's Jinja template; the engine does not report "
    "how the template used it"
)
NON_DATETIME_TIME_COLUMN_REASON = (
    "the time column is not marked as a datetime column, so the engine compares "
    "the range bounds as the column's stored type and cannot confirm the rows "
    "were constrained"
)
NOT_REPORTED_REASON = "the query engine did not report this filter as applied"
NO_TIME_BOUNDS_REASON = "the engine reported no time bounds for this range"

# The engine reports extra time-range filters under this pseudo column.
TIME_RANGE_PSEUDO_COLUMN = "__time_range"

_SEVERITY = {FILTER_APPLIED: 0, FILTER_UNRESOLVED: 1, FILTER_REJECTED: 2}

FilterState = Literal["applied", "rejected", "unresolved"]


@dataclass(frozen=True)
class RequestedFilter:
    """One filter a caller asked for, in the shape every tool can produce."""

    col: str
    op: str
    val: Any = None


# --------------------------------------------------------------------------
# Row truncation
# --------------------------------------------------------------------------


def probe_limits(requested: int) -> tuple[int, int]:
    """Return ``(probe_limit, row_limit)`` for a requested row limit.

    The query asks for one row more than requested: getting it back proves the
    result was cut at ``row_limit``. The server row cap
    (``apply_max_row_limit``) or the response validator's per-query cap can
    absorb the probe row or lower the limit; then ``probe_limit <= row_limit``
    and completeness of a full page is unknown.
    """
    from superset.mcp_service.chart.query_result import (
        MAX_QUERY_RESULT_ROWS_PER_QUERY,
    )
    from superset.utils.core import apply_max_row_limit

    probe_limit = min(
        apply_max_row_limit(requested + 1), MAX_QUERY_RESULT_ROWS_PER_QUERY
    )
    return probe_limit, min(requested, probe_limit)


def drop_probe_rows(query_result: Any, row_limit: int) -> bool:
    """Trim rows past ``row_limit`` from one query payload, in place.

    Returns True when any row past the limit came back. The probe row is never
    returned, so its content must not fail the result.
    """
    if type(query_result) is not dict:
        return False
    rows = dict.get(query_result, "data")
    if type(rows) is not list or len(rows) <= row_limit:
        return False
    dict.__setitem__(query_result, "data", rows[:row_limit])
    return True


def drop_probe_row(result: Any, row_limit: int) -> bool:
    """Trim the first query of a command envelope; see :func:`drop_probe_rows`."""
    if type(result) is not dict:
        return False
    queries = dict.get(result, "queries")
    if type(queries) is not list or not queries:
        return False
    return drop_probe_rows(queries[0], row_limit)


def resolve_truncation(
    more_rows_matched: bool, probe_limit: int, row_limit: int, returned: int
) -> bool | None:
    """``True`` when rows were cut, ``False`` when complete, ``None`` if unknown."""
    if more_rows_matched:
        return True
    if probe_limit <= row_limit and returned >= row_limit:
        return None
    return False


def capped_limit_warnings(requested: int, row_limit: int) -> list[str]:
    """Warn when the server cap lowered the caller's row limit."""
    if row_limit >= requested:
        return []
    return [
        f"row_limit {requested} was capped to {row_limit} by the server's "
        "maximum row limit."
    ]


def truncation_warning(truncated: bool | None, row_limit: int) -> str | None:
    """The caller-facing warning for an incomplete or possibly incomplete page."""
    if truncated:
        return (
            f"More rows matched than row_limit={row_limit}; only the first "
            f"{row_limit} are returned. Raise the limit or add filters to see "
            "the rest."
        )
    if truncated is None:
        return (
            f"The result has exactly row_limit={row_limit} rows and the server "
            "or response-validation row cap prevented checking for more, so it "
            "may be incomplete."
        )
    return None


def combine_truncation(values: Iterable[bool | None]) -> bool | None:
    """Truncation of several queries: any cut is a cut, any unknown is unknown."""
    seen = list(values)
    if any(value is True for value in seen):
        return True
    if any(value is None for value in seen):
        return None
    return False


# --------------------------------------------------------------------------
# Filter status
# --------------------------------------------------------------------------


def string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


@dataclass(frozen=True)
class EngineFilterReport:
    """The filter columns one query's engine payload reports."""

    applied: frozenset[str]
    rejected: dict[str, str]
    template: frozenset[str]
    has_time_bounds: bool

    @classmethod
    def from_query_result(cls, query_result: Any) -> "EngineFilterReport":
        payload = query_result if isinstance(query_result, dict) else {}
        applied = frozenset(
            entry["column"]
            for entry in payload.get("applied_filters") or []
            if isinstance(entry, dict) and isinstance(entry.get("column"), str)
        )
        rejected = {
            entry["column"]: str(entry.get("reason") or "rejected")
            for entry in payload.get("rejected_filters") or []
            if isinstance(entry, dict) and isinstance(entry.get("column"), str)
        }
        for column in string_list(payload.get("rejected_filter_columns")):
            rejected.setdefault(column, "not_in_datasource")
        return cls(
            applied=applied,
            rejected=rejected,
            template=frozenset(string_list(payload.get("applied_template_filters"))),
            has_time_bounds=payload.get("from_dttm") is not None
            or payload.get("to_dttm") is not None,
        )


def time_range_status(
    column: str | None,
    report: EngineFilterReport,
    *,
    column_report_suffices: bool = False,
    datetime_columns: set[str] | None = None,
) -> tuple[FilterState, str | None]:
    """Status of the primary time range applied on ``column``.

    The query context removes that range from the filters and applies it as the
    engine's primary time bounds, so it never appears in the engine's filter
    report by column. An extra (dashboard) time range is reported under
    ``__time_range`` instead.
    """
    if TIME_RANGE_PSEUDO_COLUMN in report.rejected:
        return FILTER_REJECTED, report.rejected[TIME_RANGE_PSEUDO_COLUMN]
    if column is None:
        return FILTER_REJECTED, (
            "No effective time column is configured, so the engine does not "
            "apply the time range"
        )
    if column in report.template:
        return FILTER_UNRESOLVED, TEMPLATE_CONSUMED_REASON
    if datetime_columns is not None and column not in datetime_columns:
        return FILTER_UNRESOLVED, NON_DATETIME_TIME_COLUMN_REASON
    if not report.has_time_bounds:
        # A semantic view's one-sided range is rewritten to >= / < filters on
        # the column, which the engine reports by column instead of as bounds.
        if column_report_suffices and column in report.applied:
            return FILTER_APPLIED, None
        return FILTER_UNRESOLVED, NO_TIME_BOUNDS_REASON
    return FILTER_APPLIED, None


def column_filter_status(
    column: str, report: EngineFilterReport
) -> tuple[FilterState, str | None]:
    """Status of an ordinary column filter from one engine report."""
    if column in report.rejected:
        return FILTER_REJECTED, report.rejected[column]
    if column in report.template:
        return FILTER_UNRESOLVED, TEMPLATE_CONSUMED_REASON
    if column not in report.applied:
        return FILTER_UNRESOLVED, NOT_REPORTED_REASON
    return FILTER_APPLIED, None


def _is_no_time_range(value: Any) -> bool:
    from superset.utils.date_parser import is_no_time_range

    return isinstance(value, str) and is_no_time_range(value)


def filter_statuses(
    filters: Sequence[Any],
    query_results: Sequence[Any],
    *,
    time_column: str | None = None,
    effective_time_column: str | None = None,
    column_report_suffices: bool = False,
    datetime_columns: set[str] | None = None,
) -> list[FilterStatus]:
    """Classify each requested filter from the engines' own filter reports.

    ``filters`` are objects with ``col``, ``op`` and ``val`` attributes. A
    TEMPORAL_RANGE on ``time_column`` is the primary time range and is checked
    against the engine's time bounds on ``effective_time_column``. With several
    queries (multi-query charts) a filter is only as applied as the worst query
    reports it.
    """
    reports = [EngineFilterReport.from_query_result(q) for q in query_results] or [
        EngineFilterReport(frozenset(), {}, frozenset(), False)
    ]
    statuses: list[FilterStatus] = []
    for filter_ in filters:
        col, op, val = filter_.col, filter_.op, getattr(filter_, "val", None)
        worst: tuple[FilterState, str | None] = (FILTER_APPLIED, None)
        for report in reports:
            if op == "TEMPORAL_RANGE" and (
                col == time_column or col == TIME_RANGE_PSEUDO_COLUMN
            ):
                # "No filter" is unbounded: there is no predicate to confirm.
                if _is_no_time_range(val):
                    current: tuple[FilterState, str | None] = (FILTER_APPLIED, None)
                else:
                    current = time_range_status(
                        effective_time_column
                        if col == time_column
                        else effective_time_column or time_column,
                        report,
                        column_report_suffices=column_report_suffices,
                        datetime_columns=datetime_columns,
                    )
            else:
                current = column_filter_status(col, report)
                if (
                    current[0] == FILTER_APPLIED
                    and op == "TEMPORAL_RANGE"
                    and datetime_columns is not None
                    and col not in datetime_columns
                    and not _is_no_time_range(val)
                ):
                    current = FILTER_UNRESOLVED, NON_DATETIME_TIME_COLUMN_REASON
            if _SEVERITY[current[0]] > _SEVERITY[worst[0]]:
                worst = current
        statuses.append(
            FilterStatus(
                col=col,
                op=op,
                status=cast(FilterState, worst[0]),
                reason=worst[1],
            )
        )
    return statuses


def describe_unapplied(statuses: Sequence[FilterStatus]) -> list[str]:
    return [
        f"Filter {status.col} {status.op} was {status.status}: {status.reason}."
        for status in statuses
        if status.status != FILTER_APPLIED
    ]


def strict_filter_error(statuses: Sequence[FilterStatus]) -> str | None:
    """The refusal text for ``strict_filters``, or None when all are applied."""
    unapplied = describe_unapplied(statuses)
    if not unapplied:
        return None
    return (
        "No rows returned because strict_filters is set and the query engine "
        "did not confirm every filter. " + " ".join(unapplied)
    )


def extra_form_data_filters(
    extra_form_data: dict[str, Any] | None,
) -> list[RequestedFilter]:
    """The filters a chart request asked for through ``extra_form_data``.

    Simple filters and SIMPLE adhoc filters name a column. A SQL adhoc filter
    names none, so it is reported under ``sql`` and can only be unresolved. An
    extra ``time_range`` is the engine's ``__time_range`` filter.
    """
    if not extra_form_data:
        return []
    requested: list[RequestedFilter] = []
    for filter_ in extra_form_data.get("filters") or []:
        if isinstance(filter_, dict) and isinstance(filter_.get("col"), str):
            requested.append(
                RequestedFilter(
                    filter_["col"], str(filter_.get("op") or ""), filter_.get("val")
                )
            )
    for filter_ in extra_form_data.get("adhoc_filters") or []:
        if not isinstance(filter_, dict):
            continue
        if filter_.get("expressionType") == "SIMPLE" and isinstance(
            filter_.get("subject"), str
        ):
            requested.append(
                RequestedFilter(
                    filter_["subject"],
                    str(filter_.get("operator") or ""),
                    filter_.get("comparator"),
                )
            )
        elif filter_.get("expressionType") == "SQL":
            requested.append(
                RequestedFilter("sql", "SQL", filter_.get("sqlExpression"))
            )
    if time_range := extra_form_data.get("time_range"):
        requested.append(
            RequestedFilter(TIME_RANGE_PSEUDO_COLUMN, "TEMPORAL_RANGE", time_range)
        )
    requested.extend(
        RequestedFilter(column, "==", extra_form_data[key])
        for key, column in (
            ("time_grain_sqla", "__time_grain"),
            ("granularity_sqla", "__time_col"),
        )
        if extra_form_data.get(key)
    )
    return requested


def chart_filter_statuses(
    extra_form_data: dict[str, Any] | None, query_results: Sequence[Any]
) -> list[FilterStatus]:
    """Filter status of a chart request's ``extra_form_data`` filters.

    An extra time range is applied when no engine rejected ``__time_range`` and
    every query reported time bounds.
    """
    requested = extra_form_data_filters(extra_form_data)
    if not requested:
        return []
    statuses = filter_statuses(
        requested,
        query_results,
        time_column=TIME_RANGE_PSEUDO_COLUMN,
        effective_time_column=TIME_RANGE_PSEUDO_COLUMN,
    )
    # A SQL adhoc filter names no column the engine can report.
    return [
        status.model_copy(
            update={
                "status": FILTER_UNRESOLVED,
                "reason": "a SQL filter has no column the engine reports on",
            }
        )
        if status.op == "SQL"
        else status
        for status in statuses
    ]


# --------------------------------------------------------------------------
# Time bounds
# --------------------------------------------------------------------------


def server_timezone_name() -> str:
    """Name of the timezone the server clock resolves relative ranges in."""
    from datetime import datetime

    return datetime.now().astimezone().tzname() or "UTC"


def _as_datetime(value: Any) -> Any:
    from datetime import datetime

    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value if isinstance(value, datetime) else None


def time_bounds_timezone(
    from_dttm: Any, to_dttm: Any, *, semantic_view: bool = False
) -> tuple[str | None, bool | None]:
    """Return ``(timezone, naive)`` describing a result's primary time bounds.

    Aware bounds name their own zone. Naive bounds carry no offset: Superset
    resolves relative ranges on the server clock (named here) and compares
    the bounds with column values as wall-clock literals, with no conversion.
    Semantic views can attach a dimension zone and apply provider-specific
    conversions, so the engine bounds alone cannot establish either field.
    """
    if semantic_view:
        return None, None
    bounds = [_as_datetime(value) for value in (from_dttm, to_dttm)]
    present = [value for value in bounds if value is not None]
    if not present:
        return None, None
    for value in present:
        if value.utcoffset() is not None:
            return value.tzname() or str(value.utcoffset()), False
    return server_timezone_name(), True


def exclusive_end_warning(time_range: str | None) -> str | None:
    """Warn when an explicit range ends on the last day of a month.

    ``'<start> : <end>'`` excludes its end, so ``'2026-03-01 : 2026-03-31'``
    drops March 31. A report period written that way almost always meant to
    include the end day.
    """
    import re
    from datetime import date, timedelta

    if not time_range or " : " not in time_range:
        return None
    end = time_range.split(" : ", 1)[1].strip()
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})(?:[T ]00:00(?::00)?)?", end)
    if match is None:
        return None
    try:
        end_day = date(*(int(part) for part in match.groups()))
    except ValueError:
        return None
    if end_day == date.max or (end_day + timedelta(days=1)).day != 1:
        return None
    day_after = (end_day + timedelta(days=1)).isoformat()
    return (
        f"time_range '{time_range}' excludes its end, so rows on "
        f"{end_day.isoformat()} are not included. For a period through "
        f"{end_day.isoformat()}, pass start_date/end_date (end_date is "
        f"inclusive) or end the range at {day_after}."
    )
