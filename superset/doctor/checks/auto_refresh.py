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
"""Check of dashboard auto refresh against the cache of their charts."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from flask import current_app
from flask_babel import gettext as _, lazy_gettext as _l
from flask_caching.backends import NullCache

from superset.doctor.checks import (
    _cache_backend,
    _plural,
    Check,
    INFO,
    OK,
    register_check,
    Result,
    threshold,
    WARN,
)
from superset.extensions import db

# What flask-caching uses when no CACHE_DEFAULT_TIMEOUT is given.
FLASK_CACHING_DEFAULT_TIMEOUT = 300
# In force mode every auto refresh bypasses the cache, so the database load grows
# with the number of open viewers. Superset offers 10 and 30 second intervals, so
# shorter ones are reported as info, not as a warning. Default of
# DOCTOR_THRESHOLDS["force_refresh_min_seconds"].
FORCE_REFRESH_MIN_SECONDS = 60


def _refresh_filters() -> list[Any]:
    """
    SQL that keeps dashboards that may auto-refresh. Saved dashboards store
    ``"refresh_frequency": 0`` when it is off, so those spellings are left out;
    any other spelling is settled in Python.
    """
    from superset.models.dashboard import Dashboard

    column = Dashboard.json_metadata
    return [
        column.like("%refresh_frequency%"),
        *(
            column.notlike(f'%"refresh_frequency":{space}0{end}%')
            for space in ("", " ")
            for end in (",", "}")
        ),
    ]


def _refreshing_dashboards() -> list[tuple[int, str, int]]:
    from superset.models.dashboard import Dashboard
    from superset.utils import json

    dashboards = []
    for dashboard_id, title, metadata in (
        db.session.query(
            Dashboard.id, Dashboard.dashboard_title, Dashboard.json_metadata
        )
        .filter(*_refresh_filters())
        .yield_per(500)
    ):
        try:
            frequency = int(json.loads(metadata).get("refresh_frequency") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if frequency > 0:
            dashboards.append((dashboard_id, title, frequency))
    return dashboards


def _effective_timeouts() -> dict[int, list[tuple[int, str, int]]]:
    """
    Chart cache timeouts per auto-refreshing dashboard: chart, then dataset (and
    its database) or semantic view, then DATA_CACHE_CONFIG, then
    CACHE_DEFAULT_TIMEOUT, the same order ``QueryContextProcessor`` resolves for
    a saved chart.
    """
    from sqlalchemy import and_, func

    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database
    from superset.models.dashboard import Dashboard, dashboard_slices
    from superset.models.slice import Slice
    from superset.semantic_layers.models import SemanticView

    default = current_app.config["DATA_CACHE_CONFIG"].get("CACHE_DEFAULT_TIMEOUT")
    if default is None:
        default = current_app.config["CACHE_DEFAULT_TIMEOUT"]
    if default is None:
        # None is not "never expires": flask-caching hands it to the backend,
        # which applies its own default (300 seconds unless set otherwise).
        default = FLASK_CACHING_DEFAULT_TIMEOUT
    rows = (
        db.session.query(
            dashboard_slices.c.dashboard_id,
            Slice.id,
            Slice.slice_name,
            func.coalesce(
                Slice.cache_timeout,
                SqlaTable._cache_timeout,  # noqa: SLF001
                Database.cache_timeout,
                SemanticView.cache_timeout,
            ),
        )
        .join(Dashboard, Dashboard.id == dashboard_slices.c.dashboard_id)
        .join(Slice, Slice.id == dashboard_slices.c.slice_id)
        .outerjoin(
            SqlaTable,
            and_(Slice.datasource_type == "table", Slice.datasource_id == SqlaTable.id),
        )
        .outerjoin(Database, SqlaTable.database)
        .outerjoin(
            SemanticView,
            and_(
                Slice.datasource_type == "semantic_view",
                Slice.datasource_id == SemanticView.id,
            ),
        )
        .filter(*_refresh_filters())
        .yield_per(500)
    )
    timeouts: dict[int, list[tuple[int, str, int]]] = defaultdict(list)
    for dashboard_id, chart_id, name, timeout in rows:
        timeouts[dashboard_id].append(
            (chart_id, name, default if timeout is None else timeout)
        )
    return timeouts


def check_auto_refresh() -> list[Result]:
    dashboards = _refreshing_dashboards()
    if current_app.config.get("DASHBOARD_AUTO_REFRESH_MODE") != "fetch":
        minimum = threshold("force_refresh_min_seconds", FORCE_REFRESH_MIN_SECONDS)
        fast = [d for d in dashboards if d[2] < minimum]
        if not fast:
            return [
                Result(
                    OK,
                    _(
                        "No dashboard auto-refreshes more often than every "
                        "%(seconds)s seconds in force mode.",
                        seconds=minimum,
                    ),
                )
            ]
        return [
            Result(
                INFO,
                _(
                    "%(count)s with auto refresh under %(seconds)s seconds in "
                    "force mode. Each refresh bypasses the cache for every open "
                    "viewer.",
                    count=_plural(len(fast), "dashboard"),
                    seconds=minimum,
                ),
                _(
                    "Raise refresh_frequency to %(seconds)s seconds or more, or "
                    'set DASHBOARD_AUTO_REFRESH_MODE = "fetch".',
                    seconds=minimum,
                ),
                tuple(f"dashboard {i}: {title} (every {s}s)" for i, title, s in fast),
            )
        ]

    if isinstance(_cache_backend("DATA_CACHE_CONFIG"), NullCache):
        return [Result(OK, _("Fetch mode with NullCache: refreshes always query."))]
    timeouts = _effective_timeouts() if dashboards else {}
    flagged, details = 0, []
    for dashboard_id, title, frequency in dashboards:
        # 0 never expires; -1 bypasses the cache, so those refreshes do query.
        stale = [
            f"dashboard {dashboard_id}: {title} (every {frequency}s), "
            f"chart {chart_id}: {name} (cache_timeout {timeout})"
            for chart_id, name, timeout in timeouts.get(dashboard_id, [])
            if timeout == 0 or timeout > frequency
        ]
        flagged += bool(stale)
        details += stale
    if not flagged:
        return [Result(OK, _("No dashboard refreshes faster than its charts' cache."))]
    return [
        Result(
            WARN,
            _(
                "%(count)s with auto refresh shorter than the cache timeout of "
                "their charts. Refreshes redraw the cached result until it "
                "expires.",
                count=_plural(flagged, "dashboard"),
            ),
            _(
                "Lower those charts' cache timeout to the refresh interval, or "
                "refresh less often."
            ),
            tuple(details),
        )
    ]


register_check(
    Check(
        "auto-refresh",
        _l("Auto refresh"),
        check_auto_refresh,
        needs=frozenset({"metadata_db"}),
    )
)
