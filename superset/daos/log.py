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
import math
import statistics
from datetime import datetime, timedelta
from typing import Any

import humanize
from sqlalchemy import and_, or_
from sqlalchemy.sql import functions as func

from superset import db
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.daos.base import BaseDAO
from superset.models.core import Log
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.utils import json
from superset.utils.core import get_user_id
from superset.utils.dates import datetime_to_epoch, naive_utcnow
from superset.utils.i18n import (
    is_asset_translation_enabled,
    translate,
    translate_many,
)

# Upper bound on the log rows read for one chart's cache usage summary.
CHART_CACHE_USAGE_MAX_ROWS = 10_000


class LogDAO(BaseDAO[Log]):
    @staticmethod
    def get_recent_activity(
        actions: list[str],
        distinct: bool,
        page: int,
        page_size: int,
    ) -> list[dict[str, Any]]:
        user_id = get_user_id()
        has_subject_title = or_(
            and_(
                Dashboard.dashboard_title is not None,
                Dashboard.dashboard_title != "",
            ),
            and_(Slice.slice_name is not None, Slice.slice_name != ""),
        )

        if distinct:
            one_year_ago = datetime.today() - timedelta(days=365)
            subqry = (
                db.session.query(
                    Log.dashboard_id,
                    Log.slice_id,
                    Log.action,
                    func.max(Log.dttm).label("dttm"),
                )
                .group_by(Log.dashboard_id, Log.slice_id, Log.action)
                .filter(
                    and_(
                        Log.action == "log",
                        Log.user_id == user_id,
                        or_(
                            *{
                                Log.json.contains(f'"event_name": "{action}"')
                                for action in actions
                            },
                        ),
                        # limit to one year of data to improve performance
                        Log.dttm > one_year_ago,
                        or_(Log.dashboard_id.isnot(None), Log.slice_id.isnot(None)),
                    )
                )
                .subquery()
            )
            qry = (
                db.session.query(
                    subqry,
                    Dashboard.slug.label("dashboard_slug"),
                    Dashboard.dashboard_title,
                    Slice.slice_name,
                )
                .outerjoin(Dashboard, Dashboard.id == subqry.c.dashboard_id)
                .outerjoin(
                    Slice,
                    Slice.id == subqry.c.slice_id,
                )
                .filter(has_subject_title)
                .order_by(subqry.c.dttm.desc())
                .limit(page_size)
                .offset(page * page_size)
            )
        else:
            qry = (
                db.session.query(
                    Log.dttm,
                    Log.action,
                    Log.dashboard_id,
                    Log.slice_id,
                    Dashboard.slug.label("dashboard_slug"),
                    Dashboard.dashboard_title,
                    Slice.slice_name,
                )
                .outerjoin(Dashboard, Dashboard.id == Log.dashboard_id)
                .outerjoin(Slice, Slice.id == Log.slice_id)
                .filter(has_subject_title)
                .filter(
                    Log.action == "log",
                    Log.user_id == user_id,
                    or_(
                        *{
                            Log.json.contains(f'"event_name": "{action}"')
                            for action in actions
                        },
                    ),
                )
                .order_by(Log.dttm.desc())
                .limit(page_size)
                .offset(page * page_size)
            )

        logs = qry.all()

        # Resolve the whole page's titles up front so the per-entry lookups
        # below read from the request memo rather than calling the translation
        # hook once per row. Gated so a disabled deployment does not pay for the
        # extra passes over the page.
        if is_asset_translation_enabled():
            translate_many(
                (log.dashboard_title for log in logs if log.dashboard_id),
                model_name="Dashboard",
                field_name="dashboard_title",
            )
            translate_many(
                (
                    log.slice_name
                    for log in logs
                    if not log.dashboard_id and log.slice_id
                ),
                model_name="Slice",
                field_name="slice_name",
            )

        payload = []
        for log in logs:
            item_url = None
            item_title = None
            item_type = None
            if log.dashboard_id:
                item_type = "dashboard"
                item_url = Dashboard.get_url(log.dashboard_id, log.dashboard_slug)
                item_title = translate(
                    log.dashboard_title,
                    model_name="Dashboard",
                    field_name="dashboard_title",
                )
            elif log.slice_id:
                item_type = "slice"
                item_url = Slice.build_explore_url(log.slice_id)
                item_title = (
                    translate(
                        log.slice_name,
                        model_name="Slice",
                        field_name="slice_name",
                    )
                    or "<empty>"
                )

            payload.append(
                {
                    "action": log.action,
                    "item_type": item_type,
                    "item_url": item_url,
                    "item_title": item_title,
                    "time": datetime_to_epoch(log.dttm),
                    "time_delta_humanized": humanize.naturaltime(
                        naive_utcnow() - log.dttm
                    ),
                }
            )
        return payload

    @staticmethod
    def get_chart_cache_usage(chart_id: int, days: int = 7) -> dict[str, Any]:
        """
        Summarize recent renders of one chart from the ``logs`` table.

        Reads the newest ``CHART_CACHE_USAGE_MAX_ROWS`` ``ChartDataRestApi.data``
        rows the ``DBEventLogger`` wrote for the chart and classifies each one from
        the top-level keys of its JSON record:

        - Requests for anything but a full JSON result (samples, drill detail,
          "view query", exports, ...) are skipped. JSON POST bodies carry
          ``result_type``/``result_format``, GET requests ``type``/``format``.
          CSV/XLSX downloads from the UI are form posts whose rows have no
          ``slice_id``, so they are not attributed to the chart at all.
        - ``is_cached`` is a list with one value per query on the synchronous
          path and a scalar when the async path answers from the cache. A render
          is a hit when every query was served from the cache, otherwise a miss
          (including ``null``, ``false`` and a missing value, e.g. an error).
        - With ``GLOBAL_ASYNC_QUERIES`` a miss is answered with a 202 (a row
          the API marks ``async_submitted``) and the client then repeats the
          request without ``async_mode`` to read the warmed cache, which is
          logged as a hit. Each 202 is counted as a miss and cancels one hit that
          was sent without ``async_mode``, so one render counts once. This is a
          heuristic: a task that fails or is cancelled leaves no repeat request.
          An ``async_mode`` row with neither key is a request that failed before
          the job was queued, or a 202 logged before the marker existed. It is
          an ordinary miss and cancels nothing, so such an old 202 and its
          repeat request count as two loads until they leave the window.

        Query time is the median and p90 ``duration_ms`` of the misses, which is
        the time a render waits when the cache is cold. 202 rows only measure
        submitting the job, so they have no query time.

        :param chart_id: the chart (slice) id
        :param days: how many days back to look
        :returns: loads, cache hits and misses, hit rate, median and p90 query
            time in milliseconds (``None`` when unknown) and whether the row cap
            was reached (``sampled``)
        """
        # No index covers (slice_id, dttm), so this scans ``logs``; the
        # API caches the result and the row cap bounds the Python side.
        rows = (
            db.session.query(Log.json, Log.duration_ms)
            .filter(
                Log.slice_id == chart_id,
                Log.action == "ChartDataRestApi.data",
                Log.dttm >= naive_utcnow() - timedelta(days=days),
            )
            .order_by(Log.dttm.desc())
            .limit(CHART_CACHE_USAGE_MAX_ROWS)
            .all()
        )
        renders = hit_rows = repeat_candidates = queued = 0
        miss_durations: list[int] = []
        for record_json, duration_ms in rows:
            try:
                record = json.loads(record_json or "{}")
            except (TypeError, ValueError):
                continue
            if (
                not isinstance(record, dict)
                or any(
                    record.get(key) not in (None, ChartDataResultType.FULL)
                    for key in ("result_type", "type")
                )
                or any(
                    record.get(key) not in (None, ChartDataResultFormat.JSON)
                    for key in ("result_format", "format")
                )
            ):
                continue
            renders += 1
            # The 202 path logs this as a real bool (a query arg is a string): a
            # request that sets ``async_mode`` and fails before queueing must not
            # cancel a hit.
            if record.get("async_submitted") is True:
                queued += 1
                continue
            is_cached = record.get("is_cached")
            values = is_cached if isinstance(is_cached, list) else [is_cached]
            if values and all(value is True for value in values):
                hit_rows += 1
                repeat_candidates += not record.get("async_mode")
            elif duration_ms is not None:
                miss_durations.append(duration_ms)

        repeats = min(queued, repeat_candidates)
        loads = renders - repeats
        cache_hits = hit_rows - repeats
        miss_durations.sort()
        count = len(miss_durations)
        return {
            "loads": loads,
            "cache_hits": cache_hits,
            "cache_misses": loads - cache_hits,
            "hit_rate": cache_hits / loads if loads else None,
            "median_query_ms": statistics.median_low(miss_durations) if count else None,
            # nearest-rank percentile
            "p90_query_ms": miss_durations[math.ceil(0.9 * count) - 1]
            if count
            else None,
            "sampled": len(rows) == CHART_CACHE_USAGE_MAX_ROWS,
        }
