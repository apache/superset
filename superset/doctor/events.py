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
Chart data requests read from the event log, for checks that measure caching.

Each ``ChartDataRestApi.data`` row of the ``logs`` table holds, in its JSON, how
the request was served: ``query_ms`` and ``cache_age_s`` per query,
``async_submitted`` when it was queued for a worker, and ``async_read_back``
when the client reads an async result back. ``parse_event()`` reduces a row to
a ``ChartDataEvent``; ``iter_events()`` reads rows in a bounded id range.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterator, NamedTuple

from sqlalchemy import func

from superset.doctor.checks import threshold
from superset.extensions import db
from superset.utils import json

ACTION = "ChartDataRestApi.data"
# Newest log ids read; the logs table has no index on action or dttm. Default
# of DOCTOR_THRESHOLDS["scan_cap"].
SCAN_CAP = 200_000


class ChartDataEvent(NamedTuple):
    id: int
    dttm: datetime | None
    slice_id: int | None
    dashboard_id: int | None
    # Hash of the query payload, standing in for the cache key, which also
    # depends on per-user macros, RLS and impersonation that the log lacks.
    # Comparable within one process only; None when the row has no payload.
    payload: int | None
    # True for a hit and False for a miss. None when the row cannot tell: an
    # async read-back, which is neither, or a row without cache fields.
    is_cached: bool | None
    forced: bool
    async_submitted: bool
    async_read_back: bool
    # Superset's wall-clock time fetching from the datasource for the queries
    # that ran, not warehouse time. None for hits and async submissions.
    query_ms: float | None
    # Seconds since the oldest cached result served was written, for hits.
    cache_age_s: float | None
    # Who made the request; None when the row has no user.
    user_id: int | None = None
    # False for result types and formats that return metadata or text, not data.
    is_data: bool = True
    # False when the row has no cache fields: it predates them, or it failed.
    has_details: bool = True


# Result types that return metadata or SQL text, not data, so they never miss.
NON_DATA_RESULT_TYPES = {"query", "columns", "timegrains"}


def _is_true(value: Any) -> bool:
    # Query args such as force and async_read_back are logged as strings.
    return value is True or str(value).lower() in {"true", "1"}


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _record(raw: str | None) -> dict[str, Any]:
    try:
        record = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def _logged_is_cached(value: Any) -> bool | None:
    """Rows from before query_ms was logged have only ``is_cached``."""
    values = value if isinstance(value, list) else [value]
    if not values or not all(isinstance(v, bool) for v in values):
        return None
    return all(values)


def parse_event(row: Any) -> ChartDataEvent:
    """
    Reduce a ``ChartDataRestApi.data`` log row (``id``, ``dttm``, ``slice_id``,
    ``dashboard_id`` and ``json``, and optionally ``user_id``) to a ``ChartDataEvent``.

    A row marked ``async_read_back`` reads back a result an async task cached,
    so it is neither a hit nor a miss. A ``202`` row marked ``async_submitted``
    is a miss whose time is unknown, since the queries run in a worker.
    """
    record = _record(row.json)
    source = record.get("queries")
    if source is None:
        source = record.get("form_data")
    read_back = _is_true(record.get("async_read_back"))
    submitted = _is_true(record.get("async_submitted"))
    times = record.get("query_ms")
    is_cached: bool | None
    ms = age = None
    if read_back:
        is_cached = None
    elif submitted:
        is_cached = False
    elif isinstance(times, list):
        ran = [value for value in times if _number(value)]
        is_cached = not ran
        if ran:
            ms = float(sum(ran))
        elif ages := [v for v in record.get("cache_age_s") or [] if _number(v)]:
            age = float(max(ages))
    else:
        is_cached = _logged_is_cached(record.get("is_cached"))
    return ChartDataEvent(
        id=row.id,
        dttm=row.dttm,
        slice_id=row.slice_id,
        dashboard_id=row.dashboard_id,
        payload=None if source is None else hash(json.dumps(source, sort_keys=True)),
        is_cached=is_cached,
        forced=_is_true(record.get("force")),
        async_submitted=submitted,
        async_read_back=read_back,
        query_ms=ms,
        cache_age_s=age,
        user_id=getattr(row, "user_id", None),
        is_data=record.get("result_type") not in NON_DATA_RESULT_TYPES
        and str(record.get("result_format") or "json").lower() == "json",
        has_details=submitted or isinstance(times, list),
    )


def scan_range() -> range:
    """
    Log ids to read: the newest ``DOCTOR_THRESHOLDS["scan_cap"]`` ids, so
    ``id > max_id - scan_cap``. Empty when the logs table is.
    """
    # Imported here: the CLI imports the checks before the app is set up.
    from superset.models.core import Log

    max_id = db.session.query(func.max(Log.id)).scalar()
    if max_id is None:
        return range(0)
    cap = threshold("scan_cap", SCAN_CAP)
    return range(max(max_id - cap, 0) + 1, max_id + 1)


def iter_events(
    ids: range | None = None,
    since: datetime | None = None,
    limit: int | None = None,
) -> Iterator[ChartDataEvent]:
    """
    Chart data events with ids in ``ids`` (``scan_range()`` by default) and, if
    given, ``dttm >= since``, newest first, at most ``limit`` of them. Pass
    ``ids`` to report the range that was read; a pruned logs table or a custom
    EVENT_LOGGER leaves it empty.
    """
    from superset.models.core import Log

    ids = scan_range() if ids is None else ids
    if not ids:
        return
    query = db.session.query(
        Log.id, Log.dttm, Log.slice_id, Log.dashboard_id, Log.user_id, Log.json
    ).filter(Log.action == ACTION, Log.id >= ids.start, Log.id < ids.stop)
    if since is not None:
        query = query.filter(Log.dttm >= since)
    query = query.order_by(Log.id.desc())
    if limit is not None:
        query = query.limit(limit)
    for row in query.yield_per(1000):
        yield parse_event(row)
