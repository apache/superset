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
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from flask import current_app
from flask_babel import gettext as _

from superset import is_feature_enabled
from superset.commands.chart.restore_version import RestoreChartVersionCommand
from superset.commands.chart.update import UpdateChartCommand
from superset.daos.chart import ChartDAO
from superset.doctor.checks import threshold
from superset.doctor.events import _record, ACTION, parse_event, SCAN_CAP, scan_range
from superset.extensions import db, event_logger
from superset.models.core import Log
from superset.models.slice import Slice
from superset.utils.dates import naive_utcnow
from superset.utils.log import DBEventLogger
from superset.versioning.queries import current_live_version_uuid, list_versions
from superset.versioning.utils import capture_enabled

# object type -> (model, DAO, update command, restore-version command). Charts
# only for now; datasets are a later step.
OBJECTS: dict[str, tuple[Any, Any, Any, Any]] = {
    "chart": (Slice, ChartDAO, UpdateChartCommand, RestoreChartVersionCommand),
}
FIELDS = {"cache_timeout"}

# Rows read per window; a window that reaches it is reported as truncated.
ROW_LIMIT = 50_000
# Longest span from ``since`` to now measured.
MAX_WINDOW = timedelta(days=30)
# Default of DOCTOR_THRESHOLDS["measure_min_samples"]: requests with a known
# hit or miss needed in each window to compare them.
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
    # Set when the change was saved but something about it needs a look.
    warning: str = ""
    # The newest event log id when the change was applied; measure reads the
    # window before the change from here back.
    log_id: int = 0
    # The value the object had in effect (own or inherited) when it was
    # applied, None when not known. Only for showing the change.
    effective: int | None = None
    # Set by ``recent`` when the object was edited after the change, so it
    # can no longer be undone.
    stale: bool = False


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


def _shown(value: Any) -> str:
    return _("not set") if value is None else str(value)


def _validate_timeout(value: Any) -> None:
    # Same values the chart PUT endpoint accepts: None falls back to
    # the dataset, database or default timeout, -1 disables caching.
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < -1
    ):
        raise ActionError(_("cache_timeout must be null or an integer >= -1"))


def _require_version_history() -> None:
    # Undo restores through the restore command, which skips the flag that
    # gates the version endpoints, so apply and undo both check it here.
    if not is_feature_enabled("VERSION_HISTORY"):
        raise ActionError(
            _(
                "The VERSION_HISTORY feature flag is off, so changes cannot be "
                "applied or undone."
            )
        )


def apply_suggestion(
    suggestion: Suggestion, expected: Any = NOT_GIVEN, effective: int | None = None
) -> AppliedChange:
    """
    Apply a suggestion through the object's update command. ``expected`` is
    the value the check saw when it ran; if given, the change is refused when
    the stored value is no longer that value. ``effective`` is recorded as is.
    """
    model, dao, update_command, _restore = _target(
        suggestion.object_type, suggestion.field
    )
    _validate_timeout(suggestion.proposed)
    _require_version_history()
    if not capture_enabled(db.session()):
        raise ActionError(
            _(
                "Version history capture is off, so the change could not be "
                "undone. Not applied."
            )
        )
    obj = _find(dao, suggestion.object_type, suggestion.object_id)
    # The object's own column, None when it has no value of its own and
    # inherits one. ``expected`` and ``current`` are own values too, so None
    # matches only an object that still has no value of its own.
    own = getattr(obj, suggestion.field)
    if expected is not NOT_GIVEN and own != expected:
        raise StaleError(
            _(
                "%(field)s changed since the check ran: its own value is now "
                "%(now)s, the check saw %(was)s. Not applied; run the checks "
                "again.",
                field=suggestion.field,
                now=_shown(own),
                was=_shown(expected),
            )
        )
    if own != suggestion.current:
        raise StaleError(
            _(
                "%(field)s is now %(now)s; it was %(was)s when the suggestion "
                "was made. Not applied.",
                field=suggestion.field,
                now=_shown(own),
                was=_shown(suggestion.current),
            )
        )
    if suggestion.proposed == suggestion.current:
        raise ActionError(_("The proposed value is the current value; nothing to do."))
    obj_id, obj_uuid = obj.id, obj.uuid
    log_id = max(scan_range().stop - 1, 0)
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
        # The change is saved, so it is reported as applied, with no versions
        # to undo it from here.
        return AppliedChange(
            suggestion=suggestion,
            object_uuid=str(obj_uuid),
            applied_version_uuid="",
            restore_version_uuid="",
            applied_at=naive_utcnow().isoformat(),
            warning=_(
                "Applied, but no new version was recorded, so it cannot be "
                "undone from here. Use the object's version history."
            ),
            log_id=log_id,
            effective=effective,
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
        warning=_(
            "Another edit was saved while this change was applied, so it was "
            "applied on top of that edit. Undo keeps that edit; check the "
            "object's version history."
        )
        if concurrent
        else "",
        log_id=log_id,
        effective=effective,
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


def undo(record: AppliedChange) -> dict[str, Any]:
    """
    Restore the version from before an applied change and return the restored
    ``value`` and an empty ``warning``. Refused if the record does not match
    the object's version history, or if the object was edited after the change
    (also when that happens while the undo runs), because the restore reverts
    the whole object and would drop that edit.
    """
    _require_version_history()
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
    # Lock the row in the transaction the restore then runs in, and read the
    # version again, so an edit that landed since the check above is refused
    # instead of being reverted by the restore.
    _lock(model, obj)
    if str(current_live_version_uuid(model, obj.id, obj.uuid)) != (
        record.applied_version_uuid
    ):
        raise StaleError(
            _(
                "%(t)s %(i)s was edited while the undo ran. Not undone; "
                "restore a version from its history.",
                t=suggestion.object_type,
                i=suggestion.object_id,
            )
        )
    restore_command(obj.uuid, UUID(record.restore_version_uuid)).run()
    return {
        "value": getattr(_find(dao, suggestion.object_type, obj.id), suggestion.field),
        "warning": "",
    }


def _lock(model: Any, obj: Any) -> None:
    # Commit first so the version read after the lock sees edits committed
    # while the checks ran, then hold the row lock until the restore commits.
    # The explicit commit is required: @transaction would release the lock
    # before the restore runs.
    db.session.commit()  # pylint: disable=consider-using-transaction
    db.session.query(model.id).filter(model.id == obj.id).with_for_update().one()


def _undoable(change: AppliedChange) -> bool | None:
    """
    Whether undo would accept ``change``: it matches the object's version
    history and is still the live version. False when the object was edited or
    restored since, so the finding can offer Apply again; None when the record
    does not match the object at all.
    """
    suggestion = change.suggestion
    try:
        model, dao, _update, _restore = _target(
            suggestion.object_type, suggestion.field
        )
        obj = _find(dao, suggestion.object_type, suggestion.object_id)
        _check_pair(model, obj, change)
    except ActionError:
        return None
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
    no longer matches is left out, and one whose change is no longer the live
    version because the object was edited or restored since is listed with
    ``stale`` true and cannot be undone. Reads at most
    ``RECENT_LIMIT`` apply and undo rows of the last 30 days inside the newest
    ``scan_cap`` log ids, as the event scan does, since ``action`` is not
    indexed. ``capped`` is true when older log ids were left unread.
    """
    now = now or naive_utcnow()
    ids = scan_range()
    capped = ids.start > 1
    rows = (
        db.session.query(Log.action, Log.json)
        .filter(
            Log.id >= ids.start,
            Log.id < ids.stop,
            Log.dttm >= now - RECENT_WINDOW,
            Log.action.in_((APPLY_ACTION, UNDO_ACTION)),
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
        undoable = _undoable(change)
        if undoable is not None:
            changes.append(asdict(replace(change, stale=not undoable)))
    return {"changes": changes, "notes": notes, "capped": capped}


def _window(
    slice_ids: list[int], start: datetime, end: datetime, ids: range, cut: bool
) -> dict[str, Any]:
    """
    Chart data events of ``slice_ids`` in ``[start, end)`` among log ``ids``.
    ``cut`` is whether the scan cap shortened ``ids``, so a window whose rows do
    not reach back to ``start`` may be partly missing.
    """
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
        elif event.is_cached is None or not event.is_data:
            # Metadata and text results read no data, so they never miss.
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
        "scan_capped": cut and (not rows or rows[-1].dttm > start),
        "requests": len(rows) - read_backs,
        "read_backs": read_backs,
        "hits": hits,
        "misses": misses,
        "unknown": unknown,
        "hit_rate": round(hits / known, 4) if known else None,
        "miss_query_ms_p50": round(statistics.median(times), 2) if times else None,
        "miss_query_ms_samples": len(times),
    }


def _max_age(timeout: Any) -> tuple[int | None, list[str]]:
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
    return max_age_s, [
        _(
            "Data served from the cache is at most %(s)s seconds old, by "
            "construction of cache_timeout %(t)s.",
            s=max_age_s,
            t=timeout,
        )
    ]


def _hit_rate_change(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """
    The hit rate difference after minus before, in percentage points, with a
    95% interval from the normal approximation for two proportions. There is
    evidence of a change only when the interval leaves out 0.
    """
    n1, n2 = before["hits"] + before["misses"], after["hits"] + after["misses"]
    p1, p2 = before["hits"] / n1, after["hits"] / n2
    diff = p2 - p1
    margin = 1.96 * math.sqrt(p1 * (1 - p1) / n1 + p2 * (1 - p2) / n2)
    return {
        "before": round(p1, 4),
        "after": round(p2, 4),
        "points": round(100 * diff, 1),
        "points_ci95": [
            round(100 * (diff - margin), 1),
            round(100 * (diff + margin), 1),
        ],
        "evidence": diff - margin > 0 or diff + margin < 0,
    }


def measure(
    object_type: str,
    object_id: int,
    since: datetime,
    log_id: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """
    Compare a chart's data events after ``since`` with the window of the same
    length directly before it, from the event log. ``log_id`` is the newest log
    id when the change was applied: the before window is read from it back and
    the after window from it on, each over at most ``scan_cap`` ids, so both
    are found on a busy instance. Read-only.
    """
    _model, dao, _update, _restore = _target(object_type, "cache_timeout")
    obj = _find(dao, object_type, object_id)
    if since.tzinfo is not None:
        since = since.astimezone(timezone.utc).replace(tzinfo=None)
    now = now or naive_utcnow()
    # At least 1, so a window with no known hit or miss is never compared.
    min_samples = max(1, threshold("measure_min_samples", MIN_SAMPLES))
    notes = [
        _("query_ms is the time Superset spent fetching data, not warehouse time."),
        _(
            "Before and after are adjacent windows of the same length, so a "
            "difference in time of day or day of week between them can show as a "
            "change."
        ),
    ]
    if not isinstance(event_logger, DBEventLogger):
        notes.append(
            _(
                "A custom EVENT_LOGGER is in use; the logs table may not have "
                "chart data events."
            )
        )
    max_age_s, age_notes = _max_age(obj.cache_timeout)
    notes += age_notes
    result: dict[str, Any] = {
        "object_type": object_type,
        "object_id": object_id,
        "cache_timeout": obj.cache_timeout,
        "max_age_s": max_age_s,
        "min_samples": min_samples,
        "notes": notes,
    }
    if now - since > MAX_WINDOW:
        raise ActionError(_("since is more than %(d)s days ago.", d=MAX_WINDOW.days))
    if since >= now:
        return {**result, "status": "not_enough_data", "reason": _("since is not past")}

    cap = threshold("scan_cap", SCAN_CAP)
    newest = scan_range()
    # Clamped to the ids that exist, since the caller sends it.
    anchor = min(max(log_id, 0), newest.stop - 1 if newest else 0)
    before = _window(
        [obj.id],
        since - (now - since),
        since,
        range(max(anchor - cap, 0) + 1, anchor + 1),
        cut=anchor > cap,
    )
    after = _window(
        [obj.id],
        since,
        now,
        range(max(newest.start, anchor + 1), newest.stop),
        cut=newest.start > anchor + 1,
    )
    result.update(before=before, after=after)

    if before["truncated"] or after["truncated"]:
        reason = _(
            "A window has more than %(n)s log rows; use a shorter one.", n=ROW_LIMIT
        )
    elif before["scan_capped"] or after["scan_capped"]:
        reason = _(
            "Only %(n)s log ids are read on each side of the change, and a "
            "window reaches past them; use a shorter one.",
            n=cap,
        )
    elif not before["requests"] and not after["requests"]:
        reason = _("No chart data events; the logs table may be empty or pruned.")
    elif min(w["hits"] + w["misses"] for w in (before, after)) < min_samples:
        reason = _("Fewer than %(n)s requests with a known hit or miss.", n=min_samples)
    else:
        before_ms, after_ms = before["miss_query_ms_p50"], after["miss_query_ms_p50"]
        return {
            **result,
            "status": "ok",
            "change": {
                "hit_rate": _hit_rate_change(before, after),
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
