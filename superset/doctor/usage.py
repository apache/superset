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
Cache usage findings from recent chart data events in the ``logs`` table.

Reads the newest ``ChartDataRestApi.data`` rows, capped by a row limit and a
time window, and lists charts with a low cache hit rate, misses that repeat a
query the cache should still hold, slow misses, many distinct query payloads,
or more forced refreshes than their cache timeout warrants. Charts are ranked
by the engine time their avoidable misses cost. It only reads; it adds no
index and writes nothing.

Engine time is ``query_ms``: the time Superset spent fetching data, measured
in the web process, not the time the warehouse spent on the query.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from flask import current_app
from sqlalchemy.orm import joinedload

from superset import db
from superset.connectors.sqla.models import SqlaTable
from superset.extensions import event_logger
from superset.models.core import Log
from superset.models.slice import Slice
from superset.utils import json
from superset.utils.dates import naive_utcnow
from superset.utils.log import DBEventLogger

OK, INFO, WARN = "ok", "info", "warn"
AREA = "usage"
ACTION = "ChartDataRestApi.data"
# Result types that return metadata or SQL text, not data, so they never miss.
NON_DATA_RESULT_TYPES = {"query", "columns", "timegrains"}

MIN_REQUESTS = 20  # requests a chart needs before its hit rate is judged
LOW_HIT_RATE = 0.5
MIN_MISSES = 5  # timed or avoidable misses needed to report on them
SLOW_P90_MS = 5000
SPLIT_RATIO = 0.5  # distinct query payloads per request
MIN_FORCES = 10
FORCE_FACTOR = 3  # forced refreshes per cache expiry in the window


@dataclass(frozen=True)
class Finding:
    """Mirrors ``superset.doctor.checks.Result`` so it can join the registry."""

    status: str
    message: str
    fix: str = ""
    check: str = ""
    area: str = AREA


@dataclass
class _Chart:
    hits: int = 0
    forced: int = 0
    # One (seconds since the same payload was last requested, query_ms) per
    # miss; async submissions have no query_ms.
    misses_seen: list[tuple[float | None, float | None]] = field(default_factory=list)
    dashboards: set[int] = field(default_factory=set)
    users: set[int] = field(default_factory=set)
    payloads: set[int] = field(default_factory=set)
    with_payload: int = 0

    @property
    def miss_ms(self) -> list[float]:
        return [ms for _, ms in self.misses_seen if ms is not None]

    @property
    def misses(self) -> int:
        return len(self.miss_ms)

    @property
    def async_submitted(self) -> int:
        return len(self.misses_seen) - self.misses

    @property
    def _replays(self) -> int:
        # With async queries each submitted request is re-issued and read from
        # the cache once its tasks finish: drop that read so it is not a hit.
        return min(self.hits, self.async_submitted)

    @property
    def requests(self) -> int:
        return self.hits + len(self.misses_seen) - self._replays

    @property
    def effective_hits(self) -> int:
        return self.hits - self._replays

    @property
    def hit_rate(self) -> float:
        return self.effective_hits / self.requests if self.requests else 0.0


def _read_rows(since: datetime, limit: int) -> list[Any]:
    # ponytail: no index on action/dttm; walking the primary key backwards stops
    # at ``limit``, but a window with few chart data rows scans further.
    return (
        db.session.query(
            Log.id, Log.dttm, Log.slice_id, Log.dashboard_id, Log.user_id, Log.json
        )
        .filter(Log.action == ACTION, Log.dttm >= since)
        .order_by(Log.id.desc())
        .limit(limit)
        .all()
    )


def _chart_info(chart_ids: list[int]) -> dict[int, tuple[str, int | None]]:
    """Name and effective cache timeout of each chart."""
    config = current_app.config
    default = (config.get("DATA_CACHE_CONFIG") or {}).get(
        "CACHE_DEFAULT_TIMEOUT"
    ) or config.get("CACHE_DEFAULT_TIMEOUT")
    info = {}
    for chart in (
        db.session.query(Slice)
        .options(joinedload(Slice.table).joinedload(SqlaTable.database))
        .filter(Slice.id.in_(chart_ids))
    ):
        timeout = chart.cache_timeout
        if timeout is None and chart.datasource is not None:
            timeout = chart.datasource.cache_timeout
        info[chart.id] = (chart.slice_name, default if timeout is None else timeout)
    return info


def _parse(raw: str | None) -> dict[str, Any] | None:
    try:
        record = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _is_forced(value: Any) -> bool:
    return value is True or str(value).lower() in {"true", "1"}


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def _seconds(ms: float) -> str:
    return f"{ms / 1000:,.1f} s"


def _aggregate(rows: list[Any]) -> tuple[dict[int, _Chart], dict[str, int]]:
    charts: dict[int, _Chart] = {}
    skipped = {"no_details": 0, "no_chart": 0, "not_data": 0}
    last_seen: dict[tuple[int, int], datetime] = {}
    for row in reversed(rows):  # oldest first, to measure gaps between repeats
        record = _parse(row.json)
        if record is None or not (
            record.get("async_submitted") or isinstance(record.get("query_ms"), list)
        ):
            # Logged before the cache fields existed, or a failed request.
            skipped["no_details"] += 1
            continue
        if record.get("result_type") in NON_DATA_RESULT_TYPES:
            skipped["not_data"] += 1
            continue
        if row.slice_id is None:
            skipped["no_chart"] += 1
            continue
        chart = charts.setdefault(row.slice_id, _Chart())
        # ponytail: the query payload stands in for the cache key, which also
        # covers per-user macros, RLS and impersonation that the log lacks.
        queries = record.get("queries")
        payload = hash(json.dumps(queries, sort_keys=True))
        previous = last_seen.get((row.slice_id, payload))
        gap = (row.dttm - previous).total_seconds() if previous else None
        last_seen[(row.slice_id, payload)] = row.dttm
        if record.get("async_submitted"):
            chart.misses_seen.append((gap, None))
        elif ran := [ms for ms in record["query_ms"] if isinstance(ms, (int, float))]:
            chart.misses_seen.append((gap, float(sum(ran))))
        else:
            chart.hits += 1
        chart.forced += _is_forced(record.get("force"))
        if row.dashboard_id is not None:
            chart.dashboards.add(row.dashboard_id)
        if row.user_id is not None:
            chart.users.add(row.user_id)
        if isinstance(queries, list):
            chart.with_payload += 1
            chart.payloads.add(payload)
    return charts, skipped


def _cost(chart: _Chart, timeout: int | None) -> dict[str, Any]:
    """
    Engine time spent on misses, saved by hits (estimated as hits times the
    chart's median timed miss) and lost to avoidable misses: misses that repeat
    a payload requested within the cache timeout, so the entry should still
    have been cached. Async misses have no ``query_ms`` and are priced at the
    median timed miss.
    """
    p50 = _percentile(chart.miss_ms, 0.5) if chart.miss_ms else None
    # A timeout of None or 0 never expires, and -1 disables the cache: every
    # repeat could have been served from the cache.
    avoidable = [
        ms
        for gap, ms in chart.misses_seen
        if gap is not None and (not timeout or timeout < 0 or gap <= timeout)
    ]
    timed = [ms for ms in avoidable if ms is not None]
    return {
        "timed_misses": chart.misses,
        "median_miss_ms": p50,
        "spent_ms": sum(chart.miss_ms),
        "saved_ms": None if p50 is None else chart.effective_hits * p50,
        "avoidable_misses": len(avoidable),
        "avoidable_ms": sum(timed) + (len(avoidable) - len(timed)) * (p50 or 0.0),
        "target_hit_rate": (chart.effective_hits + len(avoidable)) / chart.requests
        if chart.requests
        else 0.0,
    }


def _chart_findings(  # noqa: C901
    chart_id: int,
    chart: _Chart,
    name: str,
    timeout: int | None,
    cost: dict[str, Any],
    covered: timedelta,
) -> list[Finding]:
    dashboards = ", ".join(str(d) for d in sorted(chart.dashboards)) or "none"
    label = f'Chart {chart_id} "{name}" (dashboards: {dashboards})'
    warm = (
        "warm it with the cache-warmup task (top_n_dashboards or dashboard_tags "
        "strategy in superset/tasks/cache.py)"
    )
    if cost["saved_ms"] is None:
        engine = "No timed misses to estimate the engine time the cache saved."
    else:
        engine = (
            f"Hits saved about {_seconds(cost['saved_ms'])} of engine time "
            f"(estimate: {chart.effective_hits} hits x median miss "
            f"{cost['median_miss_ms']:.0f} ms from {chart.misses} timed misses); "
            f"misses spent {_seconds(cost['spent_ms'])}."
        )
    findings = []

    if cost["avoidable_misses"] >= MIN_MISSES:
        priced = " (async misses priced at the median)" if chart.async_submitted else ""
        findings.append(
            Finding(
                WARN,
                f"{label}: {cost['avoidable_misses']} misses repeat a query "
                f"requested within the cache timeout ({timeout or 'none'} s), "
                f"costing about {_seconds(cost['avoidable_ms'])} of engine "
                f"time{priced}; the hit rate would rise from "
                f"{chart.hit_rate:.0%} to {cost['target_hit_rate']:.0%}.",
                "The cached entry should still have been there: check for forced "
                "refreshes, evictions in the cache backend (memory limit, or "
                "CACHE_THRESHOLD for SimpleCache and FileSystemCache) and per-user "
                "cache keys (Jinja user macros, row level security, "
                "impersonation). The same query payload stands in for the same "
                "cache key, so per-user keys can make some of these unavoidable.",
                "usage_avoidable_misses",
            )
        )

    if chart.requests >= MIN_REQUESTS and chart.hit_rate < LOW_HIT_RATE:
        if chart.forced * 2 >= len(chart.misses_seen):
            fix = "Most misses are forced refreshes; see the forced refresh finding."
        elif len(chart.users) >= 5 and chart.with_payload and len(chart.payloads) <= 2:
            fix = (
                "Users send the same queries but still miss, so the cache key is "
                "likely per user: a Jinja macro such as {{ current_username() }} "
                "or {{ current_user_id() }} in the dataset SQL, row level security "
                "or impersonation. Remove the per-user macro if the data is the "
                "same for everyone."
            )
        else:
            fix = (
                "Raise the chart or dataset cache_timeout above the usual gap "
                f"between views, or {warm}."
            )
        findings.append(
            Finding(
                WARN,
                f"{label}: cache hit rate {chart.hit_rate:.0%} over "
                f"{chart.requests} requests ({chart.effective_hits} hits, "
                f"{chart.misses} misses, {chart.async_submitted} async submitted, "
                f"{chart.forced} forced). {engine}",
                fix,
                "usage_hit_rate",
            )
        )

    if chart.misses >= MIN_MISSES:
        p90 = _percentile(chart.miss_ms, 0.9)
        if p90 >= SLOW_P90_MS:
            findings.append(
                Finding(
                    WARN,
                    f"{label}: misses take p50 {cost['median_miss_ms']:.0f} ms, "
                    f"p90 {p90:.0f} ms over {chart.misses} misses (Superset fetch "
                    f"time, not warehouse time); {chart.async_submitted} async "
                    "requests excluded, as they have no query_ms.",
                    f"Raise cache_timeout and {warm} so viewers do not wait on the "
                    "query; if the query itself is slow, filter or pre-aggregate "
                    "the dataset.",
                    "usage_slow_misses",
                )
            )

    if (
        chart.with_payload >= MIN_REQUESTS
        and len(chart.payloads) >= SPLIT_RATIO * chart.with_payload
    ):
        findings.append(
            Finding(
                INFO,
                f"{label}: {len(chart.payloads)} distinct query payloads in "
                f"{chart.with_payload} requests, so the cache is split across "
                "many entries.",
                "Each distinct set of filters is cached separately. Look for "
                "filters with many values or relative time ranges that change "
                "per request, and give the dashboard default filters that "
                "viewers share.",
                "usage_cache_split",
            )
        )

    if chart.forced >= MIN_FORCES and (timeout is None or timeout >= 0):
        # A timeout of 0 or None never expires: forcing is the only refresh.
        expiries = covered.total_seconds() / timeout if timeout else 0.0
        if chart.forced > FORCE_FACTOR * max(expiries, 1.0):
            findings.append(
                Finding(
                    WARN,
                    f"{label}: {chart.forced} forced refreshes in "
                    f"{covered.total_seconds() / 86400:.1f} days, while a cache "
                    f"timeout of {timeout or 'none'} s expires about "
                    f"{expiries:.0f} times in that window.",
                    "Find what passes force=true (a report, a script or users "
                    "clicking Force refresh) and stop it, or set cache_timeout to "
                    "how often the data changes so normal reads stay fresh.",
                    "usage_forced_refresh",
                )
            )
    return findings


def _totals(charts: dict[int, _Chart], costs: dict[int, dict[str, Any]]) -> Any:
    requests = sum(chart.requests for chart in charts.values())
    hits = sum(chart.effective_hits for chart in charts.values())
    avoidable = sum(cost["avoidable_misses"] for cost in costs.values())
    saved = [
        cost["saved_ms"] for cost in costs.values() if cost["saved_ms"] is not None
    ]
    return {
        "charts": len(charts),
        "requests": requests,
        "hits": hits,
        "misses": sum(chart.misses for chart in charts.values()),
        "async_submitted": sum(chart.async_submitted for chart in charts.values()),
        "hit_rate": round(hits / requests, 3) if requests else 0.0,
        "timed_misses": sum(cost["timed_misses"] for cost in costs.values()),
        "spent_ms": round(sum(cost["spent_ms"] for cost in costs.values()), 1),
        "saved_ms": round(sum(saved), 1),
        "saved_ms_charts": len(saved),
        "avoidable_misses": avoidable,
        "avoidable_ms": round(sum(cost["avoidable_ms"] for cost in costs.values()), 1),
        "target_hit_rate": round((hits + avoidable) / requests, 3) if requests else 0.0,
    }


def _analyze(days: int, limit: int) -> tuple[list[Finding], dict[str, Any]]:  # noqa: C901
    if days < 1 or limit < 1:
        raise ValueError("days and limit must be at least 1")
    now = naive_utcnow()
    since = now - timedelta(days=days)
    findings = []
    if not isinstance(event_logger, DBEventLogger):
        findings.append(
            Finding(
                INFO,
                f"EVENT_LOGGER is {type(event_logger).__name__}, not "
                "DBEventLogger, so chart data events may not reach the logs "
                "table and these findings may be incomplete.",
                "Analyze the ChartDataRestApi.data events in your logger's sink.",
                "usage_event_logger",
            )
        )
    rows = _read_rows(since, limit)
    truncated = len(rows) >= limit
    start = rows[-1].dttm if truncated else since
    covered = now - start
    summary: dict[str, Any] = {
        "window": {
            "days": days,
            "limit": limit,
            "since": since.isoformat(),
            "until": now.isoformat(),
            "covered_from": start.isoformat(),
            "truncated": truncated,
        },
        "rows": len(rows),
        "skipped": {},
        "totals": {},
        "charts": [],
    }
    if not rows:
        findings.append(
            Finding(
                INFO,
                f"No {ACTION} events in the logs table in the last {days} days: "
                "it is empty, pruned, or no charts were viewed.",
                f"Keep at least {days} days of logs to analyze cache usage.",
                "usage_coverage",
            )
        )
        summary["findings"] = [asdict(f) for f in findings]
        return findings, summary

    charts, skipped = _aggregate(rows)
    capped = f", capped at the newest {limit} rows" if truncated else ""
    findings.append(
        Finding(
            INFO,
            f"Read {len(rows)} {ACTION} events from {start:%Y-%m-%d %H:%M} to "
            f"{now:%Y-%m-%d %H:%M} UTC ({covered.total_seconds() / 86400:.1f} of "
            f"{days} days{capped}). Skipped {skipped['no_details']} without cache "
            f"details, {skipped['no_chart']} without a saved chart and "
            f"{skipped['not_data']} non-data requests. "
            f"{sum(c.async_submitted for c in charts.values())} async submitted "
            "requests count as misses and have no query_ms.",
            "Raise the row limit to cover the whole window." if truncated else "",
            "usage_coverage",
        )
    )

    # ponytail: one query for every chart seen, bounded by the row limit.
    info = _chart_info(list(charts)) if charts else {}
    timeouts = {chart_id: info.get(chart_id, ("", None))[1] for chart_id in charts}
    costs = {
        chart_id: _cost(chart, timeouts[chart_id]) for chart_id, chart in charts.items()
    }
    totals = _totals(charts, costs)
    if charts:
        findings.append(
            Finding(
                INFO,
                f"Over {covered.total_seconds() / 86400:.1f} days, cache hits "
                f"saved about {_seconds(totals['saved_ms'])} of engine time "
                f"(estimate: each chart's hits x its median miss, from "
                f"{totals['timed_misses']} timed misses on "
                f"{totals['saved_ms_charts']} charts) and misses spent "
                f"{_seconds(totals['spent_ms'])}. {totals['avoidable_misses']} "
                f"avoidable misses cost about {_seconds(totals['avoidable_ms'])}; "
                f"without them the hit rate would be {totals['target_hit_rate']:.0%} "
                f"instead of {totals['hit_rate']:.0%}. Engine time is Superset "
                "fetch time, not warehouse time.",
                check="usage_cost",
            )
        )

    # Rank by the engine time avoidable misses cost, not by miss count.
    ranked = sorted(
        charts,
        key=lambda chart_id: (
            costs[chart_id]["avoidable_ms"],
            charts[chart_id].requests,
        ),
        reverse=True,
    )
    attention = []
    candidates = 0
    for chart_id in ranked:
        chart, cost, timeout = charts[chart_id], costs[chart_id], timeouts[chart_id]
        name = info[chart_id][0] if chart_id in info else "(deleted)"
        chart_findings = []
        if (
            chart.requests >= MIN_REQUESTS
            or chart.misses >= MIN_MISSES
            or chart.forced >= MIN_FORCES
            or cost["avoidable_misses"] >= MIN_MISSES
        ):
            candidates += 1
            chart_findings = _chart_findings(
                chart_id, chart, name, timeout, cost, covered
            )
        attention.extend(chart_findings)
        summary["charts"].append(
            {
                "chart_id": chart_id,
                "name": name,
                "dashboards": sorted(chart.dashboards),
                "requests": chart.requests,
                "hits": chart.effective_hits,
                "misses": chart.misses,
                "async_submitted": chart.async_submitted,
                "forced": chart.forced,
                "hit_rate": round(chart.hit_rate, 3),
                "miss_p90_ms": _percentile(chart.miss_ms, 0.9)
                if chart.miss_ms
                else None,
                "distinct_payloads": len(chart.payloads),
                "users": len(chart.users),
                "cache_timeout": timeout,
                **{
                    key: round(value, 3 if key == "target_hit_rate" else 1)
                    if isinstance(value, float)
                    else value
                    for key, value in cost.items()
                },
                "checks": [f.check for f in chart_findings],
            }
        )
    if not attention:
        attention.append(
            Finding(
                OK,
                f"No chart needs attention among {candidates} charts with "
                "enough requests.",
                check="usage_hit_rate",
            )
        )
    findings.extend(attention)
    summary.update(
        skipped=skipped, totals=totals, findings=[asdict(f) for f in findings]
    )
    return findings, summary


def collect_usage_findings(days: int = 7, limit: int = 50000) -> list[Finding]:
    """Charts and dashboards whose cache use needs attention, costliest first."""
    return _analyze(days, limit)[0]


def usage_summary(days: int = 7, limit: int = 50000) -> dict[str, Any]:
    """JSON-serialisable window, totals, per-chart numbers and findings."""
    return _analyze(days, limit)[1]
