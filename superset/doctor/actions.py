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

from flask_babel import gettext as _
from sqlalchemy import func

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
# Newest log ids scanned; the logs table has no index on action or time.
SCAN_CAP = 200_000
# Longest span from ``since`` to now, and most charts of a dataset, measured.
MAX_WINDOW = timedelta(days=30)
MAX_CHARTS = 500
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
        raise ActionError(_("Unsupported object type: %(t)s", t=object_type))
    if field not in FIELDS:
        raise ActionError(_("Unsupported field: %(f)s", f=field))
    return OBJECTS[object_type]


def _find(dao: Any, object_type: str, object_id: int) -> Any:
    # The DAO applies the user's base filter, so objects they cannot see are
    # reported as missing.
    if (obj := dao.find_by_id(object_id)) is None:
        raise ActionNotFoundError(
            _("%(t)s %(i)s not found", t=object_type, i=object_id)
        )
    return obj


def _validate_timeout(value: Any) -> None:
    # Same values the chart and dataset PUT endpoints accept: None falls back to
    # the dataset, database or default timeout, -1 disables caching.
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < -1
    ):
        raise ActionError(_("cache_timeout must be null or an integer >= -1"))


def apply_suggestion(suggestion: Suggestion) -> AppliedChange:
    """Apply a suggestion through the object's update command."""
    model, dao, update_command, _restore = _target(
        suggestion.object_type, suggestion.field
    )
    _validate_timeout(suggestion.proposed)
    if not capture_enabled(db.session()):
        raise ActionError(
            _(
                "Version history capture is off, so the change could not be "
                "undone. Not applied."
            )
        )
    obj = _find(dao, suggestion.object_type, suggestion.object_id)
    if getattr(obj, suggestion.field) != suggestion.current:
        raise StaleError(
            _(
                "%(field)s is now %(now)r, not %(was)r as when the suggestion "
                "was made. Not applied.",
                field=suggestion.field,
                now=getattr(obj, suggestion.field),
                was=suggestion.current,
            )
        )
    if suggestion.proposed == suggestion.current:
        raise ActionError(_("The proposed value is the current value; nothing to do."))
    obj_id, obj_uuid = obj.id, obj.uuid
    before = current_live_version_uuid(model, obj_id, obj_uuid)
    # The check above and the update are not one locked read, so an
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
            _(
                "Applied, but no new version was recorded, so it cannot be "
                "undone from here. Use the object's version history."
            )
        )
    return AppliedChange(
        suggestion=suggestion,
        object_uuid=str(obj_uuid),
        applied_version_uuid=str(after),
        restore_version_uuid=str(restore),
        applied_at=naive_utcnow().isoformat(),
    )


def _check_pair(model: Any, obj: Any, record: AppliedChange) -> None:
    """
    Refuse a record whose versions are not the apply's: the restore version
    must directly precede the applied one, and the applied one must have
    changed only the suggested field. The record comes from the caller, so a
    forged one could otherwise restore any older version.
    """
    field = record.suggestion.field
    versions = list_versions(model, obj.uuid, entity=obj) or []
    ids = [str(v["version_uuid"]) for v in versions]
    if record.applied_version_uuid not in ids:
        raise ActionError(_("The record does not match the object's versions."))
    at = ids.index(record.applied_version_uuid)
    changes = versions[at].get("changes") or []
    if (
        at == 0
        or ids[at - 1] != record.restore_version_uuid
        or not changes
        or any(not c.get("path") or c["path"][0] != field for c in changes)
    ):
        raise ActionError(
            _(
                "The record is not the version before a change to %(field)s "
                "alone. Not undone; restore a version from the object's history.",
                field=field,
            )
        )


def undo(record: AppliedChange) -> Any:
    """
    Restore the version from before an applied change and return the restored
    value. Refused if the record does not match the object's version history,
    or if the object was edited after the change, because the restore reverts
    the whole object (for a dataset also its columns and metrics) and would
    drop that edit.
    """
    suggestion = record.suggestion
    model, dao, _update, restore_command = _target(
        suggestion.object_type, suggestion.field
    )
    obj = _find(dao, suggestion.object_type, suggestion.object_id)
    if str(obj.uuid) != record.object_uuid:
        raise ActionNotFoundError(
            _("%(t)s %(i)s not found", t=suggestion.object_type, i=suggestion.object_id)
        )
    _check_pair(model, obj, record)
    if str(current_live_version_uuid(model, obj.id, obj.uuid)) != (
        record.applied_version_uuid
    ):
        raise StaleError(
            _(
                "%(t)s %(i)s changed after the change was applied. Not undone; "
                "restore a version from its history.",
                t=suggestion.object_type,
                i=suggestion.object_id,
            )
        )
    restore_command(obj.uuid, UUID(record.restore_version_uuid)).run()
    # The restore command takes no expected version, so an edit that lands
    # between the check above and the restore's row lock cannot be refused. The
    # restore's own version must sit directly after the applied one; if not,
    # an edit was reverted along with the change, and the caller is told.
    ids = [
        str(v["version_uuid"]) for v in list_versions(model, obj.uuid, entity=obj) or []
    ]
    new = str(current_live_version_uuid(model, obj.id, obj.uuid))
    if (
        new not in ids
        or ids.index(new) == 0
        or (ids[ids.index(new) - 1] != record.applied_version_uuid)
    ):
        raise StaleError(
            _(
                "Restored, but the object was edited while the undo ran and that "
                "edit was reverted too. Check its version history."
            )
        )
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


def _window(
    slice_ids: list[int], start: datetime, end: datetime, first_id: int
) -> dict[str, Any]:
    rows = (
        db.session.query(Log.dttm, Log.json)
        .filter(
            Log.action == CHART_DATA_ACTION,
            Log.slice_id.in_(slice_ids),
            Log.dttm >= start,
            Log.dttm < end,
            Log.id >= first_id,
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
        # Only the newest SCAN_CAP log ids are read, so an older window may be
        # partly missing.
        "scan_capped": first_id > 1 and (not rows or rows[-1].dttm > start),
        "requests": len(rows),
        "hits": hits,
        "misses": misses,
        "unknown": unknown,
        "hit_rate": round(hits / known, 4) if known else None,
        "miss_query_ms_p50": round(statistics.median(times), 2) if times else None,
        "miss_query_ms_samples": len(times),
    }


def _dataset_chart_ids(dataset: Any) -> list[int]:
    ids = [
        chart_id
        for (chart_id,) in db.session.query(Slice.id)
        .filter(Slice.datasource_id == dataset.id, Slice.datasource_type == "table")
        .limit(MAX_CHARTS + 1)
    ]
    if len(ids) > MAX_CHARTS:
        raise ActionError(
            _(
                "The dataset has more than %(n)s saved charts; measure one of "
                "its charts instead.",
                n=MAX_CHARTS,
            )
        )
    return ids


def measure(
    object_type: str,
    object_id: int,
    since: datetime,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Compare chart data events for an object after ``since`` with a window of
    the same length and the same hours of the week before it, from the event
    log. Read-only.
    """
    _model, dao, _update, _restore = _target(object_type, "cache_timeout")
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
    slice_ids = [obj.id] if object_type == "chart" else _dataset_chart_ids(obj)
    if object_type == "dataset":
        notes.append(
            f"Counts chart data queries of the dataset's {len(slice_ids)} saved "
            "charts; unsaved Explore queries are not counted."
        )
    result: dict[str, Any] = {
        "object_type": object_type,
        "object_id": object_id,
        "min_samples": MIN_SAMPLES,
        "notes": notes,
    }
    if now - since > MAX_WINDOW:
        raise ActionError(_("since is more than %(d)s days ago.", d=MAX_WINDOW.days))
    if since >= now:
        return {**result, "status": "not_enough_data", "reason": "since is not past"}

    # Shift the before window back by whole weeks, so both cover the same hours
    # of the week (weekday and hour) and do not overlap.
    length = now - since
    shift = timedelta(weeks=math.ceil(length / timedelta(weeks=1)))
    max_id = db.session.query(func.max(Log.id)).scalar() or 0
    first_id = max(max_id - SCAN_CAP, 0) + 1
    before = _window(slice_ids, since - shift, now - shift, first_id)
    after = _window(slice_ids, since, now, first_id)
    result.update(before=before, after=after)

    if before["truncated"] or after["truncated"]:
        reason = f"A window has more than {ROW_LIMIT} log rows; use a shorter one."
    elif before["scan_capped"] or after["scan_capped"]:
        reason = (
            f"Only the newest {SCAN_CAP} log ids are read, and a window starts "
            "before them; use a shorter one."
        )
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
