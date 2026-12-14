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

Reads the newest ``ChartDataRestApi.data`` rows, capped by a row limit, a time
window and a scan cap on log ids, and lists charts with a low cache hit rate,
misses that repeat a query the cache should still hold, slow misses, many
distinct query payloads, or more forced refreshes than their cache timeout
warrants. Charts are ranked by the engine time their avoidable misses cost. It
only reads; it adds no index and writes nothing.

Engine time is ``query_ms``: the time Superset spent fetching data, measured
in the web process, not the time the warehouse spent on the query.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

from flask import current_app
from flask_babel import gettext as _, lazy_gettext as _l, ngettext
from sqlalchemy import and_

from superset import db
from superset.doctor import events
from superset.doctor.checks import Check, register_check, Result, threshold
from superset.extensions import event_logger
from superset.utils.dates import naive_utcnow
from superset.utils.log import DBEventLogger

OK, INFO, WARN = "ok", "info", "warn"

# Defaults of the DOCTOR_THRESHOLDS keys min_requests, low_hit_rate, min_misses,
# min_p90_misses, slow_p90_ms, split_ratio, min_forces, force_factor,
# min_expired_misses, max_timeout_factor and max_suggested_timeout. The log
# scan cap is events.SCAN_CAP.
MIN_REQUESTS = 20  # requests a chart needs before its hit rate is judged
LOW_HIT_RATE = 0.5
MIN_MISSES = 5  # timed or avoidable misses needed to report on them
MIN_P90_MISSES = 10  # timed misses needed for a p90
SLOW_P90_MS = 5000
SPLIT_RATIO = 0.5  # distinct query payloads per request
MIN_FORCES = 10
FORCE_FACTOR = 3  # forced refreshes per cache expiry in the window
MAX_SUGGESTED_TIMEOUT = 3600  # seconds; a longer cache timeout is not suggested
MIN_EXPIRED_MISSES = 5  # expired repeats needed before a timeout is suggested
MAX_TIMEOUT_FACTOR = 4  # a suggestion is at most this times the current timeout
TOP_CHARTS = 20  # charts reported, costliest first; names are loaded for these only
MAX_DASHBOARDS = 5  # dashboards listed per chart
ID_CHUNK = 500  # ids per IN clause


class _Event(NamedTuple):
    """One parsed log row, small enough to keep tens of thousands of."""

    id: int
    dttm: datetime
    slice_id: int | None
    dashboard_id: int | None
    user_id: int | None
    # hit, miss, async, read_back or a skip reason: no_details, not_data, no_chart
    kind: str
    ms: float | None
    forced: bool
    payload: int | None


@dataclass
class _Chart:
    hits: int = 0
    legacy_hits: int = 0  # hits older than the first marked read back
    legacy_async: int = 0  # async submissions older than the first marked read back
    forced: int = 0
    hit_times: list[datetime] = field(default_factory=list)
    forced_times: list[datetime] = field(default_factory=list)
    # When each miss in misses_seen was logged.
    miss_times: list[datetime] = field(default_factory=list)
    # One (seconds since the same payload was last written, query_ms, async) per
    # miss; async submissions have no query_ms, forced misses no gap.
    misses_seen: list[tuple[float | None, float | None, bool]] = field(
        default_factory=list
    )
    dashboards: set[int] = field(default_factory=set)
    users: set[int] = field(default_factory=set)
    payloads: set[int] = field(default_factory=set)
    with_payload: int = 0

    @property
    def miss_ms(self) -> list[float]:
        return [ms for _, ms, _ in self.misses_seen if ms is not None]

    @property
    def misses(self) -> int:
        return len(self.miss_ms)

    @property
    def async_submitted(self) -> int:
        return len(self.misses_seen) - self.misses

    @property
    def _replays(self) -> int:
        # Async requests logged before read backs were marked are re-issued and
        # read from the cache: drop that read so it is not a hit.
        return min(self.legacy_hits, self.legacy_async)

    @property
    def requests(self) -> int:
        return self.hits + len(self.misses_seen) - self._replays

    @property
    def effective_hits(self) -> int:
        return self.hits - self._replays

    @property
    def hit_rate(self) -> float:
        return self.effective_hits / self.requests if self.requests else 0.0


def _event(row: Any) -> _Event:
    """Reduce a log row to the few fields the analysis needs."""
    return _usage_event(events.parse_event(row))


def _usage_event(event: events.ChartDataEvent) -> _Event:
    if not event.has_details:
        kind = "no_details"  # logged before the cache fields existed, or failed
    elif not event.is_data:
        kind = "not_data"
    elif event.slice_id is None:
        kind = "no_chart"
    elif event.async_read_back:
        kind = "read_back"
    elif event.async_submitted:
        kind = "async"
    else:
        kind = "hit" if event.is_cached else "miss"
    return _Event(
        event.id,
        event.dttm,  # type: ignore[arg-type]
        event.slice_id,
        event.dashboard_id,
        event.user_id,
        kind,
        event.query_ms,
        event.forced,
        event.payload,
    )


def _read_events(since: datetime, limit: int) -> tuple[list[_Event], int, int]:
    """Newest-first events, and the first and last log id that were scanned."""
    ids = events.scan_range()
    if not ids:
        return [], 0, 0
    found = events.iter_events(ids, since, limit)
    return [_usage_event(event) for event in found], ids.start, ids.stop - 1


def _clean(name: str | None) -> str:
    return "".join(c for c in name or "" if c.isprintable())[:80]


class _Timeout(NamedTuple):
    """A chart's cache timeout: its own column, the one in effect, last change."""

    own: int | None  # the chart's cache_timeout column; None when it inherits
    effective: int | None  # chart, dataset, database, then the cache default
    changed_on: datetime | None


def _chart_timeouts(chart_ids: list[int]) -> dict[int, _Timeout]:
    """Own and effective cache timeout of each chart.

    The effective timeout resolves the stored cache timeout in chart, then
    dataset, then database, then the cache default order. Core's full runtime
    resolution has further layers (custom and native-filter timeouts) that do
    not apply to a stored suggestion, so this is not identical to it.
    """
    # Imported here: the CLI imports this module before the app is set up.
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.slice import Slice

    config = current_app.config
    default = (config.get("DATA_CACHE_CONFIG") or {}).get("CACHE_DEFAULT_TIMEOUT")
    if default is None:
        default = config.get("CACHE_DEFAULT_TIMEOUT")
    timeouts: dict[int, _Timeout] = {}
    for start in range(0, len(chart_ids), ID_CHUNK):
        for (
            chart_id,
            own,
            changed_on,
            table_timeout,
            database_timeout,
            table_changed,
            database_changed,
        ) in (
            db.session.query(
                Slice.id,
                Slice.cache_timeout,
                Slice.changed_on,
                # SqlaTable.cache_timeout is a property; the column is private
                SqlaTable._cache_timeout,  # noqa: SLF001
                Database.cache_timeout,
                SqlaTable.changed_on,
                Database.changed_on,
            )
            .outerjoin(
                SqlaTable,
                and_(
                    Slice.datasource_id == SqlaTable.id,
                    Slice.datasource_type == "table",
                ),
            )
            .outerjoin(Database, SqlaTable.database_id == Database.id)
            .filter(Slice.id.in_(chart_ids[start : start + ID_CHUNK]))
        ):
            effective = next(
                (t for t in (own, table_timeout, database_timeout) if t is not None),
                default,
            )
            # A chart that inherits its timeout also changes when the dataset or
            # database that supplies it changes, so the scope window starts at the
            # latest of those changes. A chart with its own timeout ignores them.
            if own is None:
                source_changed = (
                    table_changed
                    if table_timeout is not None
                    else (database_changed if database_timeout is not None else None)
                )
                if source_changed is not None and (
                    changed_on is None or source_changed > changed_on
                ):
                    changed_on = source_changed
            timeouts[chart_id] = _Timeout(own, effective, _to_log_clock(changed_on))
    return timeouts


def _names(
    chart_ids: list[int], dashboard_ids: list[int]
) -> tuple[dict[int, str], dict[int, str]]:
    """Chart names and dashboard titles, for the reported charts only."""
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    charts = dict(
        db.session.query(Slice.id, Slice.slice_name).filter(Slice.id.in_(chart_ids))
    )
    dashboards = dict(
        db.session.query(Dashboard.id, Dashboard.dashboard_title).filter(
            Dashboard.id.in_(dashboard_ids)
        )
    )
    return (
        {key: _clean(name) for key, name in charts.items()},
        {key: _clean(title) for key, title in dashboards.items()},
    )


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def _seconds(ms: float) -> str:
    return f"{ms / 1000:,.1f} s"


def _aggregate(events: list[_Event]) -> tuple[dict[int, _Chart], dict[str, int]]:
    charts: dict[int, _Chart] = {}
    skipped = {"no_details": 0, "no_chart": 0, "not_data": 0, "read_backs": 0}
    # Rows older than the first read back marked by #47176 have no marker and
    # fall back to the older heuristic (see _Chart._replays).
    first_marked = min((e.id for e in events if e.kind == "read_back"), default=None)
    last_write: dict[tuple[int, int], datetime] = {}
    for event in reversed(events):  # oldest first, to measure gaps between writes
        if event.kind in skipped:
            skipped[event.kind] += 1
            continue
        if event.kind == "read_back":
            skipped["read_backs"] += 1
            continue
        chart = charts.setdefault(event.slice_id, _Chart())  # type: ignore[arg-type]
        legacy = first_marked is None or event.id < first_marked
        key = (event.slice_id, event.payload)
        if event.kind == "hit":
            chart.hits += 1
            chart.hit_times.append(event.dttm)
            chart.legacy_hits += legacy  # hits do not extend the cache timeout
        else:
            written = last_write.get(key)  # type: ignore[arg-type]
            gap = (
                None
                if event.forced or written is None
                else (event.dttm - written).total_seconds()
            )
            last_write[key] = event.dttm  # type: ignore[index]
            is_async = event.kind == "async"
            chart.legacy_async += is_async and legacy
            chart.misses_seen.append((gap, event.ms, is_async))
            chart.miss_times.append(event.dttm)
        chart.forced += event.forced
        if event.forced:
            chart.forced_times.append(event.dttm)
        if event.dashboard_id is not None:
            chart.dashboards.add(event.dashboard_id)
        if event.user_id is not None:
            chart.users.add(event.user_id)
        if event.payload is not None:
            chart.with_payload += 1
            chart.payloads.add(event.payload)
    return charts, skipped


def _to_log_clock(changed_on: datetime | None) -> datetime | None:
    """
    ``changed_on`` is written with local time (``datetime.now``) while
    ``Log.dttm`` uses naive UTC, so convert it to the log clock before comparing.
    ``astimezone()`` applies the offset in force at that instant, so a change made
    across a DST boundary is converted correctly. Residual assumption: the
    server's local zone is the one the row was written in (it is not changed).
    """
    if changed_on is None:
        return None
    return changed_on.astimezone(timezone.utc).replace(tzinfo=None)


def _since_change(
    chart: _Chart, since: datetime | None
) -> tuple[list[tuple[float | None, float | None, bool]], int]:
    """
    The misses and hits to classify: those logged after ``since`` (the chart's
    last change, on the log clock), or all of them without it. A timeout that
    changed does not apply to older events, so avoidable and expired misses and
    the hit rate estimate all use this one cut.
    """
    if since is None:
        return chart.misses_seen, chart.effective_hits
    misses = [
        miss
        for miss, logged in zip(chart.misses_seen, chart.miss_times, strict=True)
        if logged > since
    ]
    # Older async replays are not netted out of the hits after a change.
    return misses, sum(1 for logged in chart.hit_times if logged > since)


def _expired_gaps(
    chart: _Chart, timeout: int | None, since: datetime | None = None
) -> list[float]:
    """
    Gaps since the last write of a repeated query that exceed the timeout, for
    misses logged after ``since`` (the chart's last change) when it is given.
    """
    if not timeout or timeout < 0:
        return []
    misses, _hits = _since_change(chart, since)
    return [gap for gap, _ms, _async in misses if gap and gap > timeout]


def _suggested_timeout(
    chart: _Chart, timeout: int | None, since: datetime | None = None
) -> int | None:
    """
    A cache timeout, in seconds, that would have served most repeats of a query
    the chart missed after its cached result expired: the 75th percentile of
    those gaps, rounded up, raised by at most ``max_timeout_factor`` times the
    current timeout per step and never above ``max_suggested_timeout``. Only
    misses logged after ``since``, the chart's last change, count. ``None``
    with fewer than ``min_expired_misses`` expired misses, when the cap leaves
    no increase, or when the cache never expires or is disabled.
    """
    gaps = _expired_gaps(chart, timeout, since)
    # At least 1, so a percentile is never taken of no gaps.
    minimum = max(1, threshold("min_expired_misses", MIN_EXPIRED_MISSES))
    if not timeout or len(gaps) < minimum:
        return None
    cap = min(
        timeout * threshold("max_timeout_factor", MAX_TIMEOUT_FACTOR),
        threshold("max_suggested_timeout", MAX_SUGGESTED_TIMEOUT),
    )
    needed = min(math.ceil(_percentile(gaps, 0.75)), cap)
    return needed if needed > timeout else None


def _cost(
    chart: _Chart,
    timeout: int | None,
    min_ttl: int = 0,
    changed_on: datetime | None = None,
) -> dict[str, Any]:
    """
    Engine time spent on misses, saved by hits (estimated as hits times the
    chart's median timed miss) and lost to avoidable misses: misses that repeat
    a payload last written to the cache within the cache timeout, so the entry
    should still have been cached. Hits do not extend the timeout, forced
    misses are not counted, and a timeout of -1 disables the cache. Async
    misses have no ``query_ms`` and are priced at the median timed miss. Only
    events logged after ``changed_on``, the chart's last change, are classified.
    """
    p50 = _percentile(chart.miss_ms, 0.5) if chart.miss_ms else None
    disabled = timeout is not None and timeout < 0
    avoidable: list[float | None] = []
    scoped, scoped_hits = _since_change(chart, changed_on)
    requests = chart.requests if changed_on is None else scoped_hits + len(scoped)
    scoped_async = sum(1 for _gap, _ms, is_async in scoped if is_async)
    scoped_forced = (
        chart.forced
        if changed_on is None
        else sum(1 for logged in chart.forced_times if logged > changed_on)
    )
    for gap, ms, is_async in [] if disabled else scoped:
        # A timeout of None or 0 never expires. Async results live at least
        # GLOBAL_ASYNC_QUERIES_MIN_CACHE_TTL.
        ttl = max(timeout, min_ttl) if timeout and is_async else timeout
        if gap is not None and (not ttl or gap <= ttl):
            avoidable.append(ms)
    timed = [ms for ms in avoidable if ms is not None]
    unpriced = 0 if p50 is not None else len(avoidable) - len(timed)
    return {
        "timed_misses": chart.misses,
        "median_miss_ms": p50,
        "spent_ms": sum(chart.miss_ms),
        "saved_ms": chart.effective_hits * p50
        if p50 is not None and chart.misses >= threshold("min_misses", MIN_MISSES)
        else None,
        "cache_disabled": disabled,
        "avoidable_misses": len(avoidable),
        "avoidable_ms": sum(timed) + (len(avoidable) - len(timed)) * (p50 or 0.0),
        "unpriced_async": unpriced,
        "scoped_hit_rate": scoped_hits / requests if requests else 0.0,
        "scoped_requests": requests,
        "scoped_hits": scoped_hits,
        "scoped_misses": len(scoped) - scoped_async,
        "scoped_async": scoped_async,
        "scoped_forced": scoped_forced,
        "target_hit_rate": (scoped_hits + len(avoidable)) / requests
        if requests
        else 0.0,
        "suggested_timeout": _suggested_timeout(chart, timeout, changed_on),
    }


def _chart_findings(  # noqa: C901
    chart_id: int,
    chart: _Chart,
    name: str,
    info: _Timeout,
    cost: dict[str, Any],
    covered: timedelta,
    titles: dict[int, str],
) -> list[Result]:
    timeout = info.effective
    min_requests = threshold("min_requests", MIN_REQUESTS)
    min_misses = threshold("min_misses", MIN_MISSES)
    listed = sorted(chart.dashboards)[:MAX_DASHBOARDS]
    dashboards = ", ".join(
        f"{d} ({titles[d]})" if d in titles else str(d) for d in listed
    )
    if len(chart.dashboards) > MAX_DASHBOARDS:
        dashboards = _(
            "%(dashboards)s, and %(count)s more",
            dashboards=dashboards,
            count=len(chart.dashboards) - MAX_DASHBOARDS,
        )
    details = (
        _("chart: %(name)s", name=name),
        _("dashboards: %(dashboards)s", dashboards=dashboards or _("none")),
    )
    label = (
        _("Chart %(id)s", id=chart_id)
        if name == "(deleted)"
        else _("%(name)s (chart %(id)s)", name=name, id=chart_id)
    )
    seconds = timeout or _("none")
    warm = _(
        "warm it with the cache-warmup task (top_n_dashboards or dashboard_tags "
        "strategy in superset/tasks/cache.py)"
    )
    if cost["saved_ms"] is None:
        engine = _(
            "Too few timed misses (%(count)s, need %(need)s) to estimate the "
            "engine time the cache saved.",
            count=chart.misses,
            need=min_misses,
        )
    else:
        engine = _(
            "Hits saved about %(saved)s of engine time (estimate: %(hits)s hits x "
            "median miss %(median)s ms from %(misses)s timed misses); misses "
            "spent %(spent)s.",
            saved=_seconds(cost["saved_ms"]),
            hits=chart.effective_hits,
            median=f"{cost['median_miss_ms']:.0f}",
            misses=chart.misses,
            spent=_seconds(cost["spent_ms"]),
        )
    findings = []
    classified = ""
    if info.changed_on is not None and cost["scoped_requests"] < chart.requests:
        classified = " " + ngettext(
            "Only the %(count)s request since the chart last changed at "
            "%(time)s UTC is classified.",
            "Only the %(count)s requests since the chart last changed at "
            "%(time)s UTC are classified.",
            cost["scoped_requests"],
            count=cost["scoped_requests"],
            time=f"{info.changed_on:%Y-%m-%d %H:%M}",
        )

    if cost["cache_disabled"] and len(chart.misses_seen) >= min_misses:
        findings.append(
            Result(
                WARN,
                ngettext(
                    "%(chart)s: caching is disabled (cache timeout %(timeout)s) "
                    "and the chart missed %(count)s time.",
                    "%(chart)s: caching is disabled (cache timeout %(timeout)s) "
                    "and the chart missed %(count)s times.",
                    len(chart.misses_seen),
                    chart=label,
                    timeout=timeout,
                    count=len(chart.misses_seen),
                ),
                _(
                    "Set cache_timeout on the chart or its dataset to a positive "
                    "number of seconds."
                ),
                details,
                check="usage_cache_disabled",
            )
        )

    if cost["avoidable_misses"] >= min_misses:
        message = ngettext(
            "%(chart)s: %(count)s miss repeats a query last written to the "
            "cache within its timeout (%(timeout)s s), costing about %(cost)s "
            "of engine time. The hit rate would rise from %(rate)s to "
            "%(target)s.",
            "%(chart)s: %(count)s misses repeat a query last written to the "
            "cache within its timeout (%(timeout)s s), costing about %(cost)s "
            "of engine time. The hit rate would rise from %(rate)s to "
            "%(target)s.",
            cost["avoidable_misses"],
            chart=label,
            count=cost["avoidable_misses"],
            timeout=seconds,
            cost=_seconds(cost["avoidable_ms"]),
            rate=f"{cost['scoped_hit_rate']:.0%}",
            target=f"{cost['target_hit_rate']:.0%}",
        )
        message += classified
        if chart.async_submitted:
            message += " " + _("Async misses are priced at the median.")
        if cost["unpriced_async"]:
            message += " " + ngettext(
                "%(count)s async miss is unpriced.",
                "%(count)s async misses are unpriced.",
                cost["unpriced_async"],
                count=cost["unpriced_async"],
            )
        findings.append(
            Result(
                WARN,
                message,
                _(
                    "The cached entry should still have been there: check for "
                    "evictions in the cache backend (memory limit, or "
                    "CACHE_THRESHOLD for SimpleCache and FileSystemCache) and "
                    "per-user cache keys (Jinja user macros, row level security, "
                    "impersonation). The same query payload stands in for the "
                    "same cache key, so per-user keys can make some of these "
                    "unavoidable."
                ),
                details,
                check="usage_avoidable_misses",
            )
        )

    if (suggested := cost["suggested_timeout"]) is not None:
        gaps = _expired_gaps(chart, timeout, info.changed_on)
        served = sum(1 for gap in gaps if gap <= suggested)
        message = ngettext(
            "%(chart)s: %(total)s miss repeats a query whose cached result "
            "had expired (cache timeout %(timeout)s s). A cache timeout of "
            "%(suggested)s s would have served %(served)s of them, with data "
            "up to %(suggested)s s old.",
            "%(chart)s: %(total)s misses repeat a query whose cached result "
            "had expired (cache timeout %(timeout)s s). A cache timeout of "
            "%(suggested)s s would have served %(served)s of them, with data "
            "up to %(suggested)s s old.",
            len(gaps),
            chart=label,
            total=len(gaps),
            served=served,
            timeout=seconds,
            suggested=suggested,
        )
        if math.ceil(_percentile(gaps, 0.75)) > suggested:
            hard_cap = threshold("max_suggested_timeout", MAX_SUGGESTED_TIMEOUT)
            message += " " + (
                _(
                    "The suggestion is capped at %(cap)s s (max_suggested_timeout).",
                    cap=hard_cap,
                )
                if suggested == hard_cap
                else _(
                    "The suggestion is capped at %(factor)sx the current "
                    "timeout; run again after it settles.",
                    factor=threshold("max_timeout_factor", MAX_TIMEOUT_FACTOR),
                )
            )
        message += classified
        if info.own is None:
            message += " " + _(
                "The chart inherits %(timeout)s s from its dataset, database or "
                "the cache default; applying this sets a chart-level value.",
                timeout=seconds,
            )
        findings.append(
            Result(
                INFO,
                message,
                _(
                    "If data up to %(suggested)s s old is fine for this chart, "
                    "raise its cache_timeout to %(suggested)s s. Otherwise keep "
                    "it and warm the cache instead.",
                    suggested=suggested,
                ),
                details,
                check="usage_expired_misses",
                action={
                    "object_type": "chart",
                    "object_id": chart_id,
                    "field": "cache_timeout",
                    "value": suggested,
                    "current": info.own,
                    "effective": timeout,
                },
            )
        )

    # Like the avoidable and expired findings, judge only the requests since the
    # chart last changed: earlier ones ran under a timeout no longer in force.
    if cost["scoped_requests"] >= min_requests and cost["scoped_hit_rate"] < threshold(
        "low_hit_rate", LOW_HIT_RATE
    ):
        if cost["scoped_forced"] * 2 >= cost["scoped_misses"] + cost["scoped_async"]:
            fix = _("Most misses are forced refreshes; see the forced refresh finding.")
        elif len(chart.users) >= 5 and chart.with_payload and len(chart.payloads) <= 2:
            fix = _(
                "Users send the same queries but still miss, so the cache key is "
                "likely per user: a Jinja macro such as {{ current_username() }} "
                "or {{ current_user_id() }} in the dataset SQL, row level security "
                "or impersonation. Remove the per-user macro if the data is the "
                "same for everyone."
            )
        else:
            fix = _(
                "Raise the chart or dataset cache_timeout above the usual gap "
                "between views, or %(warm)s.",
                warm=warm,
            )
        findings.append(
            Result(
                WARN,
                _(
                    "%(chart)s: cache hit rate %(rate)s over %(requests)s requests "
                    "(%(hits)s hits, %(misses)s misses, %(async)s async submitted, "
                    "%(forced)s forced).",
                    chart=label,
                    rate=f"{cost['scoped_hit_rate']:.0%}",
                    requests=cost["scoped_requests"],
                    hits=cost["scoped_hits"],
                    misses=cost["scoped_misses"],
                    forced=cost["scoped_forced"],
                    **{"async": cost["scoped_async"]},
                )
                + " "
                + engine
                + classified,
                fix,
                details,
                check="usage_hit_rate",
            )
        )

    if chart.misses >= threshold("min_p90_misses", MIN_P90_MISSES):
        p90 = _percentile(chart.miss_ms, 0.9)
        if p90 >= threshold("slow_p90_ms", SLOW_P90_MS):
            findings.append(
                Result(
                    WARN,
                    _(
                        "%(chart)s: misses take p50 %(p50)s ms, p90 %(p90)s ms "
                        "over %(count)s misses (Superset fetch time, not "
                        "warehouse time); %(async)s async requests excluded, as "
                        "they have no query_ms.",
                        chart=label,
                        p50=f"{cost['median_miss_ms']:.0f}",
                        p90=f"{p90:.0f}",
                        count=chart.misses,
                        **{"async": chart.async_submitted},
                    ),
                    _(
                        "Raise cache_timeout and %(warm)s so viewers do not wait "
                        "on the query; if the query itself is slow, filter or "
                        "pre-aggregate the dataset.",
                        warm=warm,
                    ),
                    details,
                    check="usage_slow_misses",
                )
            )

    if (
        chart.with_payload >= min_requests
        and len(chart.payloads)
        >= threshold("split_ratio", SPLIT_RATIO) * chart.with_payload
    ):
        findings.append(
            Result(
                INFO,
                ngettext(
                    "%(chart)s: %(payloads)s distinct query payload in "
                    "%(requests)s requests, so the cache is split across many "
                    "entries.",
                    "%(chart)s: %(payloads)s distinct query payloads in "
                    "%(requests)s requests, so the cache is split across many "
                    "entries.",
                    len(chart.payloads),
                    chart=label,
                    payloads=len(chart.payloads),
                    requests=chart.with_payload,
                ),
                _(
                    "Each distinct set of filters is cached separately. Look for "
                    "filters with many values or relative time ranges that change "
                    "per request, and give the dashboard default filters that "
                    "viewers share."
                ),
                details,
                check="usage_cache_split",
            )
        )

    if chart.forced >= threshold("min_forces", MIN_FORCES) and (
        timeout is None or timeout >= 0
    ):
        # A timeout of 0 or None never expires: forcing is the only refresh.
        expiries = covered.total_seconds() / timeout if timeout else 0.0
        if chart.forced > threshold("force_factor", FORCE_FACTOR) * max(expiries, 1.0):
            findings.append(
                Result(
                    WARN,
                    ngettext(
                        "%(chart)s: %(forced)s forced refresh in %(days)s days, "
                        "while a cache timeout of %(timeout)s s expires about "
                        "%(expiries)s times in that window.",
                        "%(chart)s: %(forced)s forced refreshes in %(days)s days, "
                        "while a cache timeout of %(timeout)s s expires about "
                        "%(expiries)s times in that window.",
                        chart.forced,
                        chart=label,
                        forced=chart.forced,
                        days=f"{covered.total_seconds() / 86400:.1f}",
                        timeout=seconds,
                        expiries=f"{expiries:.0f}",
                    ),
                    _(
                        "Find what passes force=true (a report, a script or users "
                        "clicking Force refresh) and stop it, or set cache_timeout "
                        "to how often the data changes so normal reads stay fresh."
                    ),
                    details,
                    check="usage_forced_refresh",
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
        "unpriced_async": sum(cost["unpriced_async"] for cost in costs.values()),
        "target_hit_rate": round((hits + avoidable) / requests, 3) if requests else 0.0,
    }


def analyze_usage(  # noqa: C901
    days: int = 7, limit: int = 50000
) -> tuple[list[Result], dict[str, Any]]:
    """Scan the logs once; return the findings and the JSON-serialisable summary."""
    if days < 1 or limit < 1:
        raise ValueError("days and limit must be at least 1")
    now = naive_utcnow()
    since = now - timedelta(days=days)
    findings = []
    if not isinstance(event_logger, DBEventLogger):
        findings.append(
            Result(
                INFO,
                _(
                    "EVENT_LOGGER is %(logger)s, not DBEventLogger, so chart data "
                    "events may not reach the logs table and these findings may "
                    "be incomplete.",
                    logger=type(event_logger).__name__,
                ),
                _(
                    "Analyze the %(action)s events in your logger's sink.",
                    action=events.ACTION,
                ),
                check="usage_event_logger",
            )
        )
    rows, first_id, last_id = _read_events(since, limit)
    id_capped = first_id > 1 and (not rows or rows[-1].dttm > since)
    truncated = len(rows) >= limit or id_capped
    start = rows[-1].dttm if truncated and rows else since
    covered = now - start
    scan_cap = threshold("scan_cap", events.SCAN_CAP)
    scanned = _("log ids %(first)s-%(last)s", first=first_id, last=last_id)
    summary: dict[str, Any] = {
        "window": {
            "days": days,
            "limit": limit,
            "since": since.isoformat(),
            "until": now.isoformat(),
            "covered_from": start.isoformat(),
            "truncated": truncated,
            "scanned_ids": [first_id, last_id],
            "scan_cap": scan_cap,
        },
        "rows": len(rows),
        "skipped": {},
        "totals": {},
        "charts": [],
    }
    if not rows:
        findings.append(
            Result(
                INFO,
                _(
                    "No %(action)s events in the logs table in the last %(days)s "
                    "days (%(scanned)s): it is empty, pruned, no charts were "
                    "viewed, or they are older than the newest %(cap)s log ids.",
                    action=events.ACTION,
                    days=days,
                    scanned=scanned,
                    cap=scan_cap,
                )
                if id_capped
                else _(
                    "No %(action)s events in the logs table in the last %(days)s "
                    "days (%(scanned)s): it is empty, pruned, or no charts were "
                    "viewed.",
                    action=events.ACTION,
                    days=days,
                    scanned=scanned,
                ),
                _(
                    "Keep at least %(days)s days of logs to analyze cache usage.",
                    days=days,
                ),
                check="usage_coverage",
            )
        )
        summary["findings"] = [asdict(f) for f in findings]
        return findings, summary

    charts, skipped = _aggregate(rows)
    message = ngettext(
        "Read %(count)s %(action)s event from %(start)s to %(end)s UTC "
        "(%(covered)s of %(days)s days; %(scanned)s).",
        "Read %(count)s %(action)s events from %(start)s to %(end)s UTC "
        "(%(covered)s of %(days)s days; %(scanned)s).",
        len(rows),
        count=len(rows),
        action=events.ACTION,
        start=f"{start:%Y-%m-%d %H:%M}",
        end=f"{now:%Y-%m-%d %H:%M}",
        covered=f"{covered.total_seconds() / 86400:.1f}",
        days=days,
        scanned=scanned,
    )
    if len(rows) >= limit:
        message += " " + _(
            "The read is capped at the newest %(limit)s rows.", limit=limit
        )
    elif id_capped:
        message += " " + _(
            "The read is capped at the newest %(cap)s log ids.", cap=scan_cap
        )
    message += " " + _(
        "Skipped %(no_details)s without cache details, %(no_chart)s without a "
        "saved chart and %(not_data)s non-data requests.",
        no_details=skipped["no_details"],
        no_chart=skipped["no_chart"],
        not_data=skipped["not_data"],
    )
    message += " " + ngettext(
        "%(count)s async read back is neither a hit nor a request.",
        "%(count)s async read backs are neither hits nor requests.",
        skipped["read_backs"],
        count=skipped["read_backs"],
    )
    submitted = sum(c.async_submitted for c in charts.values())
    message += " " + ngettext(
        "%(count)s async submitted request counts as a miss and has no query_ms.",
        "%(count)s async submitted requests count as misses and have no query_ms.",
        submitted,
        count=submitted,
    )
    findings.append(
        Result(
            INFO,
            message,
            _("Raise the row limit to cover the whole window.") if truncated else "",
            check="usage_coverage",
        )
    )

    # Timeouts are a few columns per chart, in chunks; names only for the top ones.
    found = _chart_timeouts(list(charts)) if charts else {}
    timeouts = {
        chart_id: found.get(chart_id, _Timeout(None, None, None)) for chart_id in charts
    }
    min_ttl = current_app.config.get("GLOBAL_ASYNC_QUERIES_MIN_CACHE_TTL") or 0
    costs = {
        chart_id: _cost(
            chart, timeouts[chart_id].effective, min_ttl, timeouts[chart_id].changed_on
        )
        for chart_id, chart in charts.items()
    }
    totals = _totals(charts, costs)
    if charts:
        message = _(
            "Over %(days)s days and all %(requests)s requests in the window, cache "
            "hits saved about %(saved)s of engine time (estimate: each chart's "
            "hits x its median miss; timed misses: %(timed)s, on %(charts)s "
            "charts) and misses spent %(spent)s.",
            days=f"{covered.total_seconds() / 86400:.1f}",
            requests=totals["requests"],
            saved=_seconds(totals["saved_ms"]),
            timed=totals["timed_misses"],
            charts=totals["saved_ms_charts"],
            spent=_seconds(totals["spent_ms"]),
        )
        if totals["avoidable_misses"]:
            message += " " + ngettext(
                "%(count)s avoidable miss costs about %(cost)s.",
                "%(count)s avoidable misses cost about %(cost)s.",
                totals["avoidable_misses"],
                count=totals["avoidable_misses"],
                cost=_seconds(totals["avoidable_ms"]),
            )
            target = f"{totals['target_hit_rate']:.0%}"
            rate = f"{totals['hit_rate']:.0%}"
            if target != rate:
                message += " " + _(
                    "Without them the hit rate would be %(target)s instead of "
                    "%(rate)s.",
                    target=target,
                    rate=rate,
                )
        if totals["unpriced_async"]:
            message += " " + ngettext(
                "%(count)s async miss is unpriced.",
                "%(count)s async misses are unpriced.",
                totals["unpriced_async"],
                count=totals["unpriced_async"],
            )
        message += " " + _("Engine time is Superset fetch time, not warehouse time.")
        findings.append(
            Result(
                INFO,
                message,
                check="usage_cost",
            )
        )

    # Rank by the engine time avoidable misses cost, not by miss count.
    ranked = sorted(
        charts,
        key=lambda chart_id: (
            costs[chart_id]["avoidable_ms"],
            costs[chart_id]["avoidable_misses"],
            charts[chart_id].requests,
        ),
        reverse=True,
    )
    top = ranked[:TOP_CHARTS]
    names, titles = (
        _names(top, sorted({d for c in top for d in charts[c].dashboards}))
        if top
        else ({}, {})
    )
    attention = []
    candidates = 0
    for chart_id in top:
        chart, cost, info = charts[chart_id], costs[chart_id], timeouts[chart_id]
        name = names.get(chart_id, "(deleted)")
        chart_findings = []
        if (
            chart.requests >= threshold("min_requests", MIN_REQUESTS)
            or chart.misses >= threshold("min_misses", MIN_MISSES)
            or chart.forced >= threshold("min_forces", MIN_FORCES)
            or cost["avoidable_misses"] >= threshold("min_misses", MIN_MISSES)
        ):
            candidates += 1
            chart_findings = _chart_findings(
                chart_id, chart, name, info, cost, covered, titles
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
                if chart.misses >= threshold("min_p90_misses", MIN_P90_MISSES)
                else None,
                "distinct_payloads": len(chart.payloads),
                "users": len(chart.users),
                "cache_timeout": info.effective,
                "own_cache_timeout": info.own,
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
            Result(
                OK,
                _(
                    "No chart needs attention among %(candidates)s of the "
                    "%(top)s costliest charts with enough requests.",
                    candidates=candidates,
                    top=len(top),
                ),
                check="usage_hit_rate",
            )
        )
    findings.extend(attention)
    summary.update(
        skipped=skipped, totals=totals, findings=[asdict(f) for f in findings]
    )
    return findings, summary


def collect_usage_findings(days: int = 7, limit: int = 50000) -> list[Result]:
    """Charts and dashboards whose cache use needs attention, costliest first."""
    return analyze_usage(days, limit)[0]


def usage_summary(days: int = 7, limit: int = 50000) -> dict[str, Any]:
    """JSON-serialisable window, totals, per-chart numbers and findings."""
    return analyze_usage(days, limit)[1]


def check_usage() -> list[Result]:
    """The doctor check: findings from the last 7 days, newest 50,000 rows."""
    return analyze_usage()[0]


register_check(
    Check(
        "usage",
        _l("Usage"),
        check_usage,
        needs=frozenset({"metadata_db"}),
    )
)
