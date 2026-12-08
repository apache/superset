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
Apply, undo and measure a suggested per-object cache setting.

A change goes through the object's normal update command, so ownership checks,
version history and the activity feed apply as for an edit in the UI. Undo is a
version restore to the version just before the change. Nothing is stored here:
the caller keeps the record ``apply_suggestion`` returns and passes it back to
``undo``.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.dataset.restore_version import RestoreDatasetVersionCommand
from superset.commands.dataset.update import UpdateDatasetCommand
from superset.connectors.sqla.models import SqlaTable
from superset.daos.chart import ChartDAO
from superset.daos.dataset import DatasetDAO
from superset.extensions import db, event_logger
from superset.models.core import Log
from superset.models.slice import Slice
from superset.utils import json
from superset.utils.dates import naive_utcnow
from superset.utils.log import DBEventLogger
from superset.versioning.queries import current_live_version_uuid, list_versions
from superset.versioning.utils import capture_enabled

# object type -> (model, DAO, update command, restore-version command)
OBJECTS: dict[str, tuple[Any, Any, Any, Any]] = {
    "chart": (Slice, ChartDAO, UpdateChartCommand, RestoreChartVersionCommand),
    "dataset": (
        SqlaTable,
        DatasetDAO,
        UpdateDatasetCommand,
        RestoreDatasetVersionCommand,
    ),
}
FIELDS = {"cache_timeout"}

CHART_DATA_ACTION = "ChartDataRestApi.data"
# Rows read per window; a window that reaches it is reported as truncated.
ROW_LIMIT = 50_000
# Queries with a known hit or miss needed in each window to compare them.
MIN_SAMPLES = 30


class ActionError(Exception):
    """The suggestion or record is invalid."""


class ActionNotFoundError(ActionError):
    """The object does not exist or the user cannot see it."""


class StaleError(ActionError):
    """The object changed since the suggestion or the apply."""


@dataclass(frozen=True)
class Suggestion:
    object_type: str
    object_id: int
    field: str
    current: Any
    proposed: Any
    reason: str = ""
    finding_id: str = ""


@dataclass(frozen=True)
class AppliedChange:
    suggestion: Suggestion
    object_uuid: str
    # The version the change created, and the one before it that undo restores.
    applied_version_uuid: str
    restore_version_uuid: str
    applied_at: str


def _target(object_type: str, field: str) -> tuple[Any, Any, Any, Any]:
    if object_type not in OBJECTS:
        raise ActionError(f"Unsupported object type: {object_type}")
    if field not in FIELDS:
        raise ActionError(f"Unsupported field: {field}")
    return OBJECTS[object_type]


def _find(dao: Any, object_type: str, object_id: int) -> Any:
    # The DAO applies the user's base filter, so objects they cannot see are
    # reported as missing.
    if (obj := dao.find_by_id(object_id)) is None:
        raise ActionNotFoundError(f"{object_type} {object_id} not found")
    return obj


def _validate_timeout(value: Any) -> None:
    # Same values the chart and dataset PUT endpoints accept: None falls back to
    # the dataset, database or default timeout, -1 disables caching.
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < -1
    ):
        raise ActionError("cache_timeout must be null or an integer >= -1")


def apply_suggestion(suggestion: Suggestion) -> AppliedChange:
    """Apply a suggestion through the object's update command."""
    model, dao, update_command, _ = _target(suggestion.object_type, suggestion.field)
    _validate_timeout(suggestion.proposed)
    if not capture_enabled(db.session()):
        raise ActionError(
            "Version history capture is off, so the change could not be undone. "
            "Not applied."
        )
    obj = _find(dao, suggestion.object_type, suggestion.object_id)
    if getattr(obj, suggestion.field) != suggestion.current:
        raise StaleError(
            f"{suggestion.field} is now {getattr(obj, suggestion.field)!r}, not "
            f"{suggestion.current!r} as when the suggestion was made. Not applied."
        )
    if suggestion.proposed == suggestion.current:
        raise ActionError("The proposed value is the current value; nothing to do.")
    obj_id, obj_uuid = obj.id, obj.uuid
    before = current_live_version_uuid(model, obj_id, obj_uuid)
    # ponytail: the check above and the update are not one locked read, so an
    # edit in between is overwritten; the version history still has it.
    update_command(suggestion.object_id, {suggestion.field: suggestion.proposed}).run()
    after = current_live_version_uuid(model, obj_id, obj_uuid)

    restore = before
    if before is None:
        # The first edit under version history also writes a baseline version,
        # which sorts first, so it is the one before the new version.
        versions = list_versions(model, obj_uuid, entity=obj) or []
        restore = versions[-2]["version_uuid"] if len(versions) >= 2 else None
    if after is None or after == before or restore is None:
        raise ActionError(
            "Applied, but no new version was recorded, so it cannot be undone "
            "from here. Use the object's version history."
        )
    return AppliedChange(
        suggestion=suggestion,
        object_uuid=str(obj_uuid),
        applied_version_uuid=str(after),
        restore_version_uuid=str(restore),
        applied_at=naive_utcnow().isoformat(),
    )


def undo(record: AppliedChange) -> Any:
    """
    Restore the version from before an applied change and return the restored
    value. Refused if the object was edited after the change, because the
    restore reverts the whole object (for a dataset also its columns and
    metrics) and would drop that edit.
    """
    suggestion = record.suggestion
    model, dao, _, restore_command = _target(suggestion.object_type, suggestion.field)
    obj = _find(dao, suggestion.object_type, suggestion.object_id)
    if str(obj.uuid) != record.object_uuid:
        raise ActionNotFoundError(
            f"{suggestion.object_type} {suggestion.object_id} not found"
        )
    live = current_live_version_uuid(model, obj.id, obj.uuid)
    if str(live) != record.applied_version_uuid:
        raise StaleError(
            f"{suggestion.object_type} {suggestion.object_id} changed after the "
            "change was applied. Not undone; restore a version from its history."
        )
    restore_command(obj.uuid, UUID(record.restore_version_uuid)).run()
    return getattr(_find(dao, suggestion.object_type, obj.id), suggestion.field)


def _query_outcomes(record: dict[str, Any]) -> tuple[int, int, int, list[float]]:
    """(hits, misses, unknown, miss query_ms) of one chart data event."""
    if record.get("async_submitted"):
        # The queries ran in a worker: at least one missed, time not recorded.
        return 0, 1, 0, []
    cached = record.get("is_cached")
    query_ms = record.get("query_ms")
    if isinstance(query_ms, list):
        # Per-query fields: a query that ran has query_ms, even when is_cached
        # is true because a loaded cache entry was discarded.
        ages = record.get("cache_age_s")
        ages = ages if isinstance(ages, list) else []
        flags = cached if isinstance(cached, list) else []
        hits = misses = unknown = 0
        times: list[float] = []
        for i, ms in enumerate(query_ms):
            if isinstance(ms, (int, float)):
                misses += 1
                times.append(float(ms))
            elif (i < len(ages) and ages[i] is not None) or (
                i < len(flags) and flags[i] is True
            ):
                hits += 1
            else:
                unknown += 1
        return hits, misses, unknown, times
    if isinstance(cached, list):
        # Older rows: is_cached only, null for a query that ran.
        hits = sum(1 for flag in cached if flag is True)
        return hits, len(cached) - hits, 0, []
    if cached is True:
        return 1, 0, 0, []
    return 0, 0, 1, []


def _window(slice_ids: list[int], start: datetime, end: datetime) -> dict[str, Any]:
    rows = (
        db.session.query(Log.dttm, Log.json)
        .filter(
            Log.action == CHART_DATA_ACTION,
            Log.slice_id.in_(slice_ids),
            Log.dttm >= start,
            Log.dttm < end,
        )
        .order_by(Log.dttm.desc())
        .limit(ROW_LIMIT)
        .all()
        if slice_ids
        else []
    )
    hits = misses = unknown = 0
    times: list[float] = []
    for row in rows:
        try:
            record = json.loads(row.json or "{}")
        except (TypeError, ValueError):
            record = {}
        outcome = _query_outcomes(record if isinstance(record, dict) else {})
        hits += outcome[0]
        misses += outcome[1]
        unknown += outcome[2]
        times += outcome[3]
    known = hits + misses
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        # The span the rows found actually cover.
        "covered_start": rows[-1].dttm.isoformat() if rows else None,
        "covered_end": rows[0].dttm.isoformat() if rows else None,
        "truncated": len(rows) >= ROW_LIMIT,
        "requests": len(rows),
        "hits": hits,
        "misses": misses,
        "unknown": unknown,
        "hit_rate": round(hits / known, 4) if known else None,
        "miss_query_ms_p50": round(statistics.median(times), 2) if times else None,
        "miss_query_ms_samples": len(times),
    }


def measure(
    object_type: str,
    object_id: int,
    since: datetime,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Compare chart data requests for an object after ``since`` with a window of
    the same length and the same hours of the week before it, from the event
    log. Read-only.
    """
    _, dao, _, _ = _target(object_type, "cache_timeout")
    obj = _find(dao, object_type, object_id)
    if since.tzinfo is not None:
        since = since.astimezone(timezone.utc).replace(tzinfo=None)
    now = now or naive_utcnow()
    notes = [
        "query_ms is the time Superset spent fetching data, not warehouse time.",
    ]
    if not isinstance(event_logger, DBEventLogger):
        notes.append(
            "A custom EVENT_LOGGER is in use; the logs table may not have chart "
            "data events."
        )
    if object_type == "chart":
        slice_ids = [obj.id]
    else:
        slice_ids = [
            chart_id
            for (chart_id,) in db.session.query(Slice.id).filter(
                Slice.datasource_id == obj.id, Slice.datasource_type == "table"
            )
        ]
        notes.append(
            f"Counts requests of the dataset's {len(slice_ids)} saved charts; "
            "unsaved Explore requests are not counted."
        )
    result: dict[str, Any] = {
        "object_type": object_type,
        "object_id": object_id,
        "min_samples": MIN_SAMPLES,
        "notes": notes,
    }
    if since >= now:
        return {**result, "status": "not_enough_data", "reason": "since is not past"}

    # Shift the before window back by whole weeks, so both cover the same hours
    # of the week (weekday and hour) and do not overlap.
    length = now - since
    shift = timedelta(weeks=math.ceil(length / timedelta(weeks=1)))
    before = _window(slice_ids, since - shift, now - shift)
    after = _window(slice_ids, since, now)
    result.update(before=before, after=after)

    if before["truncated"] or after["truncated"]:
        reason = f"A window has more than {ROW_LIMIT} requests; use a shorter one."
    elif not before["requests"] and not after["requests"]:
        reason = "No chart data events; the logs table may be empty or pruned."
    elif min(w["hits"] + w["misses"] for w in (before, after)) < MIN_SAMPLES:
        reason = f"Fewer than {MIN_SAMPLES} queries with a known hit or miss."
    else:
        before_ms, after_ms = before["miss_query_ms_p50"], after["miss_query_ms_p50"]
        return {
            **result,
            "status": "ok",
            "change": {
                "hit_rate": round(after["hit_rate"] - before["hit_rate"], 4),
                "miss_query_ms_p50": None
                if before_ms is None or after_ms is None
                else round(after_ms - before_ms, 2),
                "requests": after["requests"] - before["requests"],
                # The counts behind the change, so it is never read without them.
                "samples": {
                    "before": before["hits"] + before["misses"],
                    "after": after["hits"] + after["misses"],
                },
            },
        }
    return {**result, "status": "not_enough_data", "reason": reason}
