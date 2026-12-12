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
A chart's effective data cache timeout and its recent chart data requests,
read from the ``logs`` table.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from superset.utils import json

CHART_DATA_ACTION = "ChartDataRestApi.data"
# Newest log ids scanned. The logs table has no index on action or slice_id,
# so the id range bounds the scan the way superset/doctor/usage.py does.
SCAN_CAP = 200_000


def effective_cache_timeout(
    chart: Any, datasource: Any, config: dict[str, Any]
) -> tuple[int, str]:
    """The data cache timeout a saved chart's queries get, and where it comes
    from, following ``QueryContextProcessor.get_cache_timeout``.

    ``dataset`` covers the datasource's own fallback chain: a SQL dataset's
    ``cache_timeout`` falls back to its database's.
    """
    if chart.cache_timeout is not None:
        return chart.cache_timeout, "chart"
    if (dataset_timeout := getattr(datasource, "cache_timeout", None)) is not None:
        return dataset_timeout, "dataset"
    data_timeout = config["DATA_CACHE_CONFIG"].get("CACHE_DEFAULT_TIMEOUT")
    if data_timeout is not None:
        return data_timeout, "DATA_CACHE_CONFIG"
    return config["CACHE_DEFAULT_TIMEOUT"], "CACHE_DEFAULT_TIMEOUT"


def _numbers(value: Any) -> list[float]:
    values = value if isinstance(value, list) else [value]
    return [
        v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)
    ]


def _nearest_rank(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(quantile * len(ordered)))]


def summarize_chart_requests(
    rows: list[tuple[datetime, str | None]],
    window_days: int,
    max_rows: int,
    id_capped: bool = False,
) -> dict[str, Any]:
    """Aggregate ``ChartDataRestApi.data`` event log rows, read defensively:
    rows without the chart data event fields only count as requests."""
    with_details = async_submitted = read_backs = cached = executed = 0
    query_ms: list[float] = []
    row_counts: list[float] = []
    for _, raw in rows:
        try:
            record = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        if record.get("async_read_back") is True:
            # The sync read of an async result (apache/superset PR #47176):
            # not a request, so it is neither a hit nor a miss. Rows from
            # before that PR are unmarked, so async hit rates are approximate.
            read_backs += 1
            continue
        if record.get("async_submitted") is True:
            # A 202 is a miss whose time is unknown.
            async_submitted += 1
            executed += 1
        if "query_ms" in record or "cache_age_s" in record:
            with_details += 1
        cached += len(_numbers(record.get("cache_age_s")))
        ms = _numbers(record.get("query_ms"))
        executed += len(ms)
        query_ms.extend(ms)
        row_counts.extend(_numbers(record.get("row_count")))
    dttms = [dttm for dttm, _ in rows if dttm is not None]
    served = cached + executed
    return {
        # Engine time a higher cache hit rate could save comes first.
        "cache_miss_query_ms_total": round(sum(query_ms), 2) if query_ms else None,
        "cache_hit_rate": round(cached / served, 4) if served else None,
        "window_days": window_days,
        "row_cap": max_rows,
        "requests": len(rows) - read_backs,
        "capped": len(rows) >= max_rows,
        "id_capped": id_capped,
        "covered_from": min(dttms).isoformat() if dttms else None,
        "covered_to": max(dttms).isoformat() if dttms else None,
        "requests_with_query_details": with_details,
        "async_submitted_requests": async_submitted,
        "read_back_requests": read_backs,
        "cached_queries": cached,
        "executed_queries": executed,
        "query_ms_p50": _nearest_rank(query_ms, 0.5),
        "query_ms_p95": _nearest_rank(query_ms, 0.95),
        "query_ms_max": max(query_ms) if query_ms else None,
        "max_row_count": int(max(row_counts)) if row_counts else None,
    }


def chart_request_stats(
    chart_id: int, window_days: int, max_rows: int
) -> dict[str, Any]:
    """Recent chart data requests of a chart from the ``logs`` table, newest
    first, limited to ``window_days``, ``max_rows`` and the newest
    ``SCAN_CAP`` log ids."""
    # pylint: disable=import-outside-toplevel
    from sqlalchemy import func

    from superset import db
    from superset.models.core import Log
    from superset.utils.dates import naive_utcnow

    max_id = db.session.query(func.max(Log.id)).scalar()
    if max_id is None:
        return summarize_chart_requests([], window_days, max_rows)
    # logs has no index on action or slice_id. The id range caps the scan, so
    # a busy logs table covers fewer than window_days (id_capped says so).
    first_id = max(max_id - SCAN_CAP, 0) + 1
    since = naive_utcnow() - timedelta(days=window_days)
    rows = (
        db.session.query(Log.dttm, Log.json)
        .filter(
            Log.id >= first_id,
            Log.slice_id == chart_id,
            Log.action == CHART_DATA_ACTION,
            Log.dttm >= since,
        )
        .order_by(Log.id.desc())
        .limit(max_rows)
        .all()
    )
    return summarize_chart_requests(
        [(dttm, raw) for dttm, raw in rows], window_days, max_rows, first_id > 1
    )
