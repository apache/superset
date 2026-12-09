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
version restore to the version just before the change. No table is added: the
caller passes the record ``apply_suggestion`` returns back to ``undo``, and the
API adds it to the apply's event log row, from which ``recent`` lists it again.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from flask import current_app
from flask_babel import gettext as _

from superset import is_feature_enabled
from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.dataset.restore_version import RestoreDatasetVersionCommand
from superset.commands.dataset.update import UpdateDatasetCommand
from superset.connectors.sqla.models import SqlaTable
from superset.daos.chart import ChartDAO
from superset.daos.dataset import DatasetDAO
from superset.doctor.events import _record, ACTION, parse_event, scan_range
from superset.extensions import db, event_logger
from superset.models.core import Log
from superset.models.slice import Slice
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

# Rows read per window; a window that reaches it is reported as truncated.
ROW_LIMIT = 50_000
# Longest span from ``since`` to now, and most charts of a dataset, measured.
MAX_WINDOW = timedelta(days=30)
MAX_CHARTS = 500
# Requests with a known hit or miss needed in each window to compare them.
MIN_SAMPLES = 30
# Event log actions of the apply and undo endpoints, read by ``recent``.
APPLY_ACTION = "DoctorActionsRestApi.apply"
UNDO_ACTION = "DoctorActionsRestApi.undo"
RECENT_WINDOW = timedelta(days=30)
RECENT_LIMIT = 100
# Default of ``apply_suggestion``'s ``expected``: None is a value (not set).
NOT_GIVEN: Any = object()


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
    # True when another edit was saved between the check and the update.
    concurrent_edit: bool = False
    message: str = ""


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


def apply_suggestion(
    suggestion: Suggestion, expected: Any = NOT_GIVEN
) -> AppliedChange:
    """
    Apply a suggestion through the object's update command. ``expected`` is
    the value the check saw when it ran; if given, the change is refused when
    the stored value is no longer that value.
    """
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
    if expected is not NOT_GIVEN and getattr(obj, suggestion.field) != expected:
        raise StaleError(
            _(
                "%(field)s changed since the check ran: now %(now)r, was "
                "%(was)r. Not applied; run the checks again.",
                field=suggestion.field,
                now=getattr(obj, suggestion.field),
                was=expected,
            )
        )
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
    # The check above and the update are not one locked read, so an edit in
    # between can land first. It is found below from the version history.
    update_command(suggestion.object_id, {suggestion.field: suggestion.proposed}).run()
    after = current_live_version_uuid(model, obj_id, obj_uuid)

    ids = [
        str(v["version_uuid"]) for v in list_versions(model, obj_uuid, entity=obj) or []
    ]
    at = ids.index(str(after)) if str(after) in ids else 0
    if after is None or after == before or at == 0:
        raise ActionError(
            _(
                "Applied, but no new version was recorded, so it cannot be "
                "undone from here. Use the object's version history."
            )
        )
    # Undo restores the version directly before the change. That is the one
    # read before the update, or, on the first edit under version history,
    # the baseline the update wrote first. Anything else is an edit that
    # landed in between.
    concurrent = ids[at - 1] != str(before) if before is not None else at != 1
    return AppliedChange(
        suggestion=suggestion,
        object_uuid=str(obj_uuid),
        applied_version_uuid=str(after),
        restore_version_uuid=ids[at - 1],
        applied_at=naive_utcnow().isoformat(),
        concurrent_edit=concurrent,
        message=_(
            "Another edit was saved while this change was applied, so it was "
            "applied on top of that edit. Undo keeps that edit; check the "
            "object's version history."
        )
        if concurrent
        else "",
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


def _undoable(change: AppliedChange) -> bool:
    """
    Whether undo would accept ``change``: it matches the object's version
    history and is still the live version. A change edited or restored since
    is not, so the finding can offer Apply again.
    """
    suggestion = change.suggestion
    try:
        model, dao, _update, _restore = _target(
            suggestion.object_type, suggestion.field
        )
        obj = _find(dao, suggestion.object_type, suggestion.object_id)
        _check_pair(model, obj, change)
    except ActionError:
        return False
    return str(obj.uuid) == change.object_uuid and (
        str(current_live_version_uuid(model, obj.id, obj.uuid))
        == change.applied_version_uuid
    )


def recent(now: datetime | None = None) -> dict[str, Any]:
    """
    Changes applied from the Doctor page in the last 30 days and not undone
    from it, newest first, one per object and field. Rebuilt from the records
    the apply and undo endpoints add to their event log rows, and each checked
    against the object's version history as undo checks it, so a record that
    no longer matches, or whose change is no longer the live version because
    the object was edited or restored since, is left out. Reads at most
    ``RECENT_LIMIT`` rows among the newest log ids.
    """
    now = now or naive_utcnow()
    ids = scan_range()
    rows = (
        db.session.query(Log.action, Log.json)
        .filter(
            Log.action.in_((APPLY_ACTION, UNDO_ACTION)),
            Log.dttm >= now - RECENT_WINDOW,
            Log.id >= ids.start,
            Log.id < ids.stop,
        )
        .order_by(Log.id.desc())
        .limit(RECENT_LIMIT)
        .all()
        if ids
        else []
    )
    notes: list[str] = []
    if len(rows) >= RECENT_LIMIT:
        notes.append(f"Only the newest {RECENT_LIMIT} apply and undo events were read.")
    if not isinstance(event_logger, DBEventLogger):
        notes.append(
            "A custom EVENT_LOGGER is in use; changes it did not write to the "
            "logs table are not listed."
        )
    undone: set[str] = set()
    seen: set[tuple[str, int, str]] = set()
    changes: list[dict[str, Any]] = []
    # Newest first, so an undo is read before the apply it undid.
    for action, raw in rows:
        payload = _record(raw)
        if action == UNDO_ACTION:
            undone.add(str(payload.get("undone")))
            continue
        try:
            data = payload["applied"]
            change = AppliedChange(
                **{**data, "suggestion": Suggestion(**data["suggestion"])}
            )
        except (KeyError, TypeError):
            continue  # a refused apply, or a row from before records were logged
        suggestion = change.suggestion
        key = (suggestion.object_type, suggestion.object_id, suggestion.field)
        # Only the newest apply per object and field can still be undone.
        if key in seen:
            continue
        seen.add(key)
        if change.applied_version_uuid in undone:
            continue
        if _undoable(change):
            changes.append(asdict(change))
    return {"changes": changes, "notes": notes}


def _window(
    slice_ids: list[int], start: datetime, end: datetime, ids: range
) -> dict[str, Any]:
    rows = (
        db.session.query(Log.id, Log.dttm, Log.slice_id, Log.dashboard_id, Log.json)
        .filter(
            Log.action == ACTION,
            Log.slice_id.in_(slice_ids),
            Log.dttm >= start,
            Log.dttm < end,
            Log.id >= ids.start,
            Log.id < ids.stop,
        )
        .order_by(Log.dttm.desc())
        .limit(ROW_LIMIT)
        .all()
        if slice_ids and ids
        else []
    )
    hits = misses = unknown = read_backs = 0
    times: list[float] = []
    for event in map(parse_event, rows):
        if event.async_read_back:
            # Reads back a result an async task cached: neither a hit nor a miss.
            read_backs += 1
        elif event.is_cached is None:
            unknown += 1
        elif event.is_cached:
            hits += 1
        else:
            misses += 1
            # None for an async submission: the queries ran in a worker.
            if event.query_ms is not None:
                times.append(event.query_ms)
    known = hits + misses
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        # The span the rows found actually cover.
        "covered_start": rows[-1].dttm.isoformat() if rows else None,
        "covered_end": rows[0].dttm.isoformat() if rows else None,
        "truncated": len(rows) >= ROW_LIMIT,
        # Only the newest log ids are read, so an older window may be partly
        # missing.
        "scan_capped": ids.start > 1 and (not rows or rows[-1].dttm > start),
        "requests": len(rows) - read_backs,
        "read_backs": read_backs,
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


def _max_age(object_type: str, timeout: Any) -> tuple[int | None, list[str]]:
    """
    The most seconds old data served from the cache can be under a
    cache_timeout, since a cached result expires after it, and a note saying
    so. An async query's timeout is raised to GLOBAL_ASYNC_QUERIES_MIN_CACHE_TTL.
    None falls back to another timeout, and 0 or -1 set no bound of their own.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        return None, []
    max_age_s = timeout
    if is_feature_enabled("GLOBAL_ASYNC_QUERIES"):
        max_age_s = max(
            timeout, current_app.config.get("GLOBAL_ASYNC_QUERIES_MIN_CACHE_TTL", 0)
        )
    note = (
        f"Data served from the cache is at most {max_age_s} seconds old, by "
        f"construction of cache_timeout {timeout}."
    )
    if object_type == "dataset":
        note += " Charts with their own cache_timeout use theirs."
    return max_age_s, [note]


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
            f"Counts chart data requests of the dataset's {len(slice_ids)} saved "
            "charts; unsaved Explore queries are not counted."
        )
    max_age_s, age_notes = _max_age(object_type, obj.cache_timeout)
    notes += age_notes
    result: dict[str, Any] = {
        "object_type": object_type,
        "object_id": object_id,
        "cache_timeout": obj.cache_timeout,
        "max_age_s": max_age_s,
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
    ids = scan_range()
    before = _window(slice_ids, since - shift, now - shift, ids)
    after = _window(slice_ids, since, now, ids)
    result.update(before=before, after=after)

    if before["truncated"] or after["truncated"]:
        reason = f"A window has more than {ROW_LIMIT} log rows; use a shorter one."
    elif before["scan_capped"] or after["scan_capped"]:
        reason = (
            f"Only the newest {len(ids)} log ids are read, and a window starts "
            "before them; use a shorter one."
        )
    elif not before["requests"] and not after["requests"]:
        reason = "No chart data events; the logs table may be empty or pruned."
    elif min(w["hits"] + w["misses"] for w in (before, after)) < MIN_SAMPLES:
        reason = f"Fewer than {MIN_SAMPLES} requests with a known hit or miss."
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
