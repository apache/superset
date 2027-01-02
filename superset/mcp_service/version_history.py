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

"""Shared flow for the MCP version-history tools.

``list_chart_versions``, ``list_dashboard_versions``,
``list_dataset_versions``, ``list_canvas_versions``,
``restore_chart_version``, ``restore_dashboard_version``,
``restore_dataset_version`` and ``restore_canvas_version`` are thin adapters
over this module. It adds no versioning logic: history comes from
``VersionDAO.list_versions`` and restores run the existing
``Restore*VersionCommand``, the same calls the ``/versions/`` REST endpoints
make. What lives here is the MCP contract around them:

* gating, in order: the ``VERSION_HISTORY`` feature flag (read per call, so a
  per-workspace flag resolver gives the per-workspace answer), then embedded
  guests;
* the visibility rule: an object outside the caller's RBAC scope is
  ``NotFound``; a visible object the caller cannot edit is ``Forbidden``, and
  no name is disclosed before editorship passes (history is edit-gated, as in
  the REST API);
* a compact, paged summary of the history for a language model;
* the mapping from restore exceptions to stable ``error_type`` values.

Transaction ownership stays with the restore command (``@transaction``); the
code here only rolls back after its own failed reads.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, NamedTuple, TYPE_CHECKING
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from superset import is_feature_enabled
from superset.mcp_service.common.version_schemas import (
    RestoreVersionResponse,
    VersionChange,
    VersionListResponse,
    VersionRef,
    VersionSummary,
)
from superset.mcp_service.constants import DEFAULT_MAX_RESPONSE_BYTES
from superset.mcp_service.utils.response_size_utils import get_response_size_bytes
from superset.mcp_service.utils.tool_errors import internal_error_response
from superset.utils import json

if TYPE_CHECKING:
    from superset.versioning.api_helpers import EntityVersionInfo
    from superset.versioning.restore import RestoreResult

logger: logging.Logger = logging.getLogger(__name__)

# Leave 10 KB of the response guard for object identity and paging fields.
ENVELOPE_RESERVE_BYTES: int = 10_000
MAX_VERSION_PAGE_BYTES: int = DEFAULT_MAX_RESPONSE_BYTES - ENVELOPE_RESERVE_BYTES
MAX_PAGE_SIZE: int = 50
MAX_CHANGES_PER_VERSION: int = 10
MAX_VALUE_CHARS: int = 200
_ELLIPSIS: str = "…"
_META_KIND: str = "__meta__"
_MAX_ECHOED_IDENTIFIER_CHARS: int = 200


@dataclass(frozen=True)
class VersionedObject:
    """What differs between the chart, dashboard, dataset and canvas tools."""

    noun: str
    model_cls: type[Any]
    dao: type[Any]
    command_cls: type[Any]
    name_attr: str
    tracks_membership: bool = False

    @property
    def list_tool(self) -> str:
        return f"list_{self.noun}_versions"


def chart_versions() -> VersionedObject:
    """Chart wiring, imported lazily to stay out of the model import cycle."""
    # pylint: disable=import-outside-toplevel
    from superset.commands.chart.restore_version import RestoreChartVersionCommand
    from superset.daos.chart import ChartDAO
    from superset.models.slice import Slice

    return VersionedObject(
        noun="chart",
        model_cls=Slice,
        dao=ChartDAO,
        command_cls=RestoreChartVersionCommand,
        name_attr="slice_name",
    )


def dashboard_versions() -> VersionedObject:
    """Dashboard wiring; a dashboard restore also changes chart membership."""
    # pylint: disable=import-outside-toplevel
    from superset.commands.dashboard.restore_version import (
        RestoreDashboardVersionCommand,
    )
    from superset.daos.dashboard import DashboardDAO
    from superset.models.dashboard import Dashboard

    return VersionedObject(
        noun="dashboard",
        model_cls=Dashboard,
        dao=DashboardDAO,
        command_cls=RestoreDashboardVersionCommand,
        name_attr="dashboard_title",
        tracks_membership=True,
    )


def dataset_versions() -> VersionedObject:
    """Dataset wiring; a restore also reverts its columns and metrics."""
    # pylint: disable=import-outside-toplevel
    from superset.commands.dataset.restore_version import (
        RestoreDatasetVersionCommand,
    )
    from superset.connectors.sqla.models import SqlaTable
    from superset.daos.dataset import DatasetDAO

    return VersionedObject(
        noun="dataset",
        model_cls=SqlaTable,
        dao=DatasetDAO,
        command_cls=RestoreDatasetVersionCommand,
        name_attr="table_name",
    )


def canvas_versions() -> VersionedObject:
    """Canvas wiring; a restore also reverts its definition and placements."""
    # pylint: disable=import-outside-toplevel
    from superset.commands.canvas.restore_version import (
        RestoreCanvasVersionCommand,
    )
    from superset.daos.canvas import CanvasDAO
    from superset.models.canvas import Canvas

    return VersionedObject(
        noun="canvas",
        model_cls=Canvas,
        dao=CanvasDAO,
        command_cls=RestoreCanvasVersionCommand,
        name_attr="title",
    )


@dataclass(frozen=True)
class Refusal:
    """A failed call: no state changed, and ``error`` is safe to show."""

    error_type: str
    error: str
    permission_denied: bool = False
    retryable: bool = False

    def fields(self) -> dict[str, Any]:
        return {
            "success": False,
            "error": self.error,
            "error_type": self.error_type,
            "permission_denied": self.permission_denied,
        }

    def list_response(self) -> VersionListResponse:
        return VersionListResponse(**self.fields())

    def restore_response(self, **identity: Any) -> RestoreVersionResponse:
        return RestoreVersionResponse(
            **self.fields(), **identity, retryable=self.retryable
        )


def _rollback() -> None:
    from superset import db

    try:
        db.session.rollback()  # pylint: disable=consider-using-transaction
    except SQLAlchemyError:
        logger.warning("Database rollback failed in an MCP version tool")


# ---------------------------------------------------------------------------
# Gating and lookup
# ---------------------------------------------------------------------------


def version_history_gate() -> Refusal | None:
    """Refuse when version history is off for this request, or for guests.

    Both checks run before any lookup, so neither reveals whether an object
    exists.
    """
    if not is_feature_enabled("VERSION_HISTORY"):
        return Refusal(
            "VersionHistoryDisabled",
            "Version history is not enabled on this workspace.",
        )
    from superset import security_manager

    if security_manager.is_guest_user():
        return Refusal(
            "GuestNotAllowed",
            "Version history is not available to embedded guest users.",
        )
    return None


def resolve_editable(obj: VersionedObject, identifier: int | str) -> Refusal | Any:
    """Return the live object the caller may edit, or a :class:`Refusal`.

    The lookup applies the normal RBAC base filter and hides soft-deleted
    rows: anything the caller cannot see is ``NotFound``, worded the same as
    a missing id. A visible object the caller cannot edit is ``Forbidden``.
    """
    from superset import security_manager

    display_id: str = str(identifier)[:_MAX_ECHOED_IDENTIFIER_CHARS]
    try:
        entity: Any = obj.dao.find_by_id_or_uuid(str(identifier))
        if entity is None:
            return Refusal(
                "NotFound", f"No {obj.noun} found with identifier: {display_id}."
            )
        if not security_manager.is_editor(entity):
            return Refusal(
                "Forbidden",
                f"Only editors of {obj.noun} id={entity.id} can see or restore "
                "its versions. Ask the user to grant edit access; do not retry.",
                permission_denied=True,
            )
    except SQLAlchemyError:
        _rollback()
        logger.exception("%s lookup failed in an MCP version tool", obj.noun)
        return Refusal(
            "LookupFailed",
            f"{obj.noun.capitalize()} lookup failed due to a database error.",
        )
    return entity


def _gate_and_resolve(obj: VersionedObject, identifier: int | str) -> Refusal | Any:
    refusal: Refusal | None
    if refusal := version_history_gate():
        return refusal
    return resolve_editable(obj, identifier)


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


class VersionPage(NamedTuple):
    versions: list[VersionSummary]
    total_count: int
    has_more: bool
    page: int
    page_size: int
    truncated: bool
    next_offset: int | None


def _compact(value: Any) -> str | None:
    if value is None:
        return None
    text: str = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if len(text) > MAX_VALUE_CHARS:
        return text[: MAX_VALUE_CHARS - len(_ELLIPSIS)] + _ELLIPSIS
    return text


def _display_name(changed_by: dict[str, Any] | None) -> str | None:
    if not changed_by:
        return None
    first: str = changed_by.get("first_name") or ""
    last: str = changed_by.get("last_name") or ""
    return f"{first} {last}".strip() or None


def _restored_from(record: dict[str, Any]) -> VersionRef | None:
    payload: object = record.get("to_value")
    if not isinstance(payload, dict):
        return None
    version_uuid: object = payload.get("version_uuid")
    version_number: object = payload.get("version_number")
    if version_uuid is None or not isinstance(version_number, int):
        return None
    return VersionRef(version_uuid=str(version_uuid), version_number=version_number)


def _path(path: Any) -> list[str | int]:
    if not isinstance(path, list):
        return [] if path is None else [str(path)]
    return [part if isinstance(part, (str, int)) else str(part) for part in path]


def _change(record: dict[str, Any], redact_data_model: bool) -> VersionChange:
    """Render one change record.

    Change values and nested paths can name datasets, columns, metrics and
    filter values. For a caller who may not view data-model metadata (the
    rule the other chart and dashboard tools apply), keep only the kind and
    operation, failing closed for every change. The path goes too: even its
    first segment can be user-written (a dashboard layout component id).
    """
    path: list[str | int] = _path(record.get("path"))
    return VersionChange(
        kind=record.get("kind") or "field",
        operation=record.get("operation") or "edit",
        path=[] if redact_data_model else path,
        from_value=None if redact_data_model else _compact(record.get("from_value")),
        to_value=None if redact_data_model else _compact(record.get("to_value")),
    )


def _summarise(
    row: dict[str, Any],
    previous_uuid: str | None,
    is_current: bool,
    redact_data_model: bool,
) -> VersionSummary:
    restored_from: VersionRef | None = None
    field_changes: list[dict[str, Any]] = []
    for record in row.get("changes") or []:
        if record.get("kind") == _META_KIND:
            # The action headline announces the save; it changes no field.
            restored_from = restored_from or _restored_from(record)
            continue
        field_changes.append(record)
    return VersionSummary(
        version_uuid=str(row["version_uuid"]),
        version_number=row["version_number"],
        is_current=is_current,
        operation_type=row["operation_type"],
        issued_at=row.get("issued_at"),
        changed_by=_display_name(row.get("changed_by")),
        restored_from=restored_from,
        previous_version_uuid=previous_uuid,
        changes=[
            _change(record, redact_data_model)
            for record in field_changes[:MAX_CHANGES_PER_VERSION]
        ],
        changes_omitted=max(0, len(field_changes) - MAX_CHANGES_PER_VERSION),
    )


def _page_byte_budget() -> int:
    """The configured response guard limit, less the envelope reserve."""
    from flask import current_app

    config: Any = current_app.config.get("MCP_RESPONSE_SIZE_CONFIG")
    if not isinstance(config, dict):
        config = {}
    max_bytes: int
    try:
        max_bytes = int(config.get("max_bytes", DEFAULT_MAX_RESPONSE_BYTES))
    except (TypeError, ValueError):
        max_bytes = DEFAULT_MAX_RESPONSE_BYTES
    return max(0, max_bytes - ENVELOPE_RESERVE_BYTES)


def summarise_versions(
    rows: list[dict[str, Any]],
    page: int,
    page_size: int,
    *,
    redact_data_model: bool = False,
    offset: int | None = None,
    max_page_bytes: int = MAX_VERSION_PAGE_BYTES,
) -> VersionPage:
    """Page ``VersionDAO.list_versions`` rows (oldest first) newest first.

    ``previous_version_uuid`` is taken from the full list, so it is right at
    page boundaries. Only the requested page is summarised. With
    ``redact_data_model`` each change keeps its kind and operation only
    (see :func:`_change`). A page larger than ``max_page_bytes`` resumes at
    ``next_offset``, not the next fixed-size page. Only an individually
    oversized first version loses change details, counted in
    ``changes_omitted``.
    """
    page = max(1, page)
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    total: int = len(rows)
    start: int = max(0, offset) if offset is not None else (page - 1) * page_size
    newest_first: range = range(
        total - 1 - start, max(-1, total - 1 - start - page_size), -1
    )
    versions: list[VersionSummary] = []
    used_bytes: int = 2  # JSON list brackets.
    truncated: bool = False
    for index in newest_first:
        version: VersionSummary = _summarise(
            rows[index],
            str(rows[index - 1]["version_uuid"]) if index > 0 else None,
            is_current=index == total - 1,
            redact_data_model=redact_data_model,
        )
        size: int = get_response_size_bytes(version)
        if versions and used_bytes + 2 + size > max_page_bytes:
            truncated = True
            break
        # Always make progress, even when one version's paths are very large.
        while used_bytes + size > max_page_bytes and version.changes:
            version.changes.pop()
            version.changes_omitted += 1
            truncated = True
            size = get_response_size_bytes(version)
        used_bytes += size + (2 if versions else 0)
        versions.append(version)
    end: int = start + len(versions)
    return VersionPage(
        versions=versions,
        total_count=total,
        has_more=end < total,
        page=page,
        page_size=page_size,
        truncated=truncated,
        next_offset=end if end < total else None,
    )


def list_object_versions(
    obj: VersionedObject,
    identifier: int | str,
    page: int,
    page_size: int,
    *,
    offset: int | None = None,
) -> VersionListResponse:
    """List one page of an object's versions for an editor."""
    from superset.daos.version import VersionDAO

    resolved: Refusal | Any = _gate_and_resolve(obj, identifier)
    if isinstance(resolved, Refusal):
        return resolved.list_response()
    entity: Any = resolved

    try:
        rows: list[dict[str, Any]] | None = VersionDAO.list_versions(
            obj.model_cls, entity.uuid, entity=entity
        )
    except SQLAlchemyError:
        _rollback()
        logger.exception("Version list failed for %s id=%s", obj.noun, entity.id)
        return VersionListResponse(
            success=False,
            error="Reading the version history failed due to a database error.",
            error_type="LookupFailed",
        )
    from superset.mcp_service.privacy import user_can_view_data_model_metadata

    redact: bool = not user_can_view_data_model_metadata()
    # ``None`` only means "no entity", and the entity is passed in.
    result: VersionPage = summarise_versions(
        rows or [],
        page,
        page_size,
        redact_data_model=redact,
        offset=offset,
        max_page_bytes=_page_byte_budget(),
    )
    message: str | None = None
    if redact:
        message = (
            "Change values and field details are hidden because your role "
            "cannot view dataset details."
        )
    if result.truncated and result.next_offset is not None:
        continuation: str = (
            "Response shortened to fit the byte budget; "
            f"continue with offset={result.next_offset}, not page+1."
        )
        message = f"{message} {continuation}" if message else continuation
    if result.total_count == 0:
        message = (
            f"This {obj.noun} has no saved versions yet; versions appear after "
            "its next save."
        )
    return VersionListResponse(
        success=True,
        object_id=entity.id,
        object_uuid=str(entity.uuid),
        object_name=getattr(entity, obj.name_attr),
        total_count=result.total_count,
        page=result.page,
        page_size=result.page_size,
        has_more=result.has_more,
        returned_count=len(result.versions),
        truncated=result.truncated,
        next_offset=result.next_offset,
        versions=result.versions,
        message=message,
    )


# ---------------------------------------------------------------------------
# Restoring
# ---------------------------------------------------------------------------


def _chart_ids_on(dashboard_id: int) -> set[int]:
    from superset import db
    from superset.models.dashboard import dashboard_slices

    return set(
        db.session.execute(
            sa.select(dashboard_slices.c.slice_id).where(
                dashboard_slices.c.dashboard_id == dashboard_id
            )
        ).scalars()
    )


def _membership_message(
    removed: list[int], reattached: list[int], skipped: list[int]
) -> str:
    text: str = f" {len(removed)} chart(s) removed, {len(reattached)} re-attached"
    if skipped:
        text += (
            f"; {len(skipped)} chart(s) from that version no longer exist or are "
            "not available to you and were not re-attached"
        )
    return text + "."


def _validation_refusal(obj: VersionedObject, ex: Exception) -> Refusal | None:
    """Map a restore refused by validation to a refusal with its messages.

    Covers restored time range limits a write refuses and the command's
    ``invalid_exc``: a check the object's update also runs refused the
    version's content. The field-keyed messages are user-facing.
    """
    # pylint: disable=import-outside-toplevel
    from superset.commands.exceptions import (
        CommandInvalidError,
        TimeRangeLimitsRestoreError,
    )

    invalid_exc = getattr(obj.command_cls, "invalid_exc", None)
    invalid: tuple[type[CommandInvalidError], ...] = (
        TimeRangeLimitsRestoreError,
        *((invalid_exc,) if isinstance(invalid_exc, type) else ()),
    )
    if not isinstance(ex, invalid):
        return None
    error_type: str = (
        "TimeRangeLimitsInvalid"
        if isinstance(ex, TimeRangeLimitsRestoreError)
        else "RestoreRefused"
    )
    return Refusal(
        error_type,
        "; ".join(
            f"{field}: {' '.join(str(message) for message in messages)}"
            for field, messages in ex.normalized_messages().items()
        ),
    )


def _restore_refusal(obj: VersionedObject, ex: Exception) -> Refusal | None:
    """Map a restore command failure to a refusal; ``None`` means unexpected.

    Mirrors ``restore_version_endpoint``'s mapping for the REST API.
    """
    # pylint: disable=import-outside-toplevel
    from superset.canvas.definition.versions import DefinitionVersionError
    from superset.commands.canvas.exceptions import DefinitionInvalidError
    from superset.time_range_limits.policy import TimeRangeLimitsUnavailableError
    from superset.versioning.restore import (
        ChartPurgedDuringRestoreError,
        MissingDatasourceError,
        PrunedChildHistoryError,
        RecycledChildIdentityError,
    )

    if isinstance(ex, obj.command_cls.not_found_exc):
        # Pre-checks passed, so the object or version went away meanwhile
        # (deleted, pruned) or change capture was switched off.
        return Refusal(
            "VersionNotFound",
            f"The {obj.noun} or that version is no longer available. Call "
            f"{obj.list_tool} again.",
        )
    if isinstance(ex, obj.command_cls.forbidden_exc):
        return Refusal(
            "Forbidden",
            f"This {obj.noun} cannot be restored by you: you are not an editor, "
            "or it is managed outside Superset. Do not retry.",
            permission_denied=True,
        )
    conflict_exc = getattr(obj.command_cls, "conflict_exc", None)
    if isinstance(conflict_exc, type) and isinstance(ex, conflict_exc):
        # The reverted identity was claimed by another row since the
        # snapshot; the domain message is user-facing. Log it, as the
        # REST endpoint does, so a false refusal is visible in the field.
        logger.warning("Refused %s version restore: %s", obj.noun, ex)
        return Refusal("RestoreConflict", str(ex))
    if isinstance(ex, DefinitionInvalidError):
        issues: str = "; ".join(f"{issue.path}: {issue.message}" for issue in ex.issues)
        return Refusal(
            "RestoreRefused",
            f"That version's definition is no longer valid: {issues or ex}",
        )
    if isinstance(ex, DefinitionVersionError):
        # A canvas version saved under a definition version this Superset
        # cannot read; the message names the versions, as get_canvas shows.
        return Refusal("RestoreRefused", str(ex))
    if refusal := _validation_refusal(obj, ex):
        return refusal
    if isinstance(ex, TimeRangeLimitsUnavailableError):
        return Refusal("TimeRangeLimitsUnavailable", ex.error.message, retryable=True)
    refused: tuple[type[Exception], ...] = (
        MissingDatasourceError,
        PrunedChildHistoryError,
        RecycledChildIdentityError,
    )
    if not isinstance(ex, (*refused, ChartPurgedDuringRestoreError)):
        return None
    # The restore engine writes these messages for users (the REST API
    # returns them too); they carry no database or driver text.
    user_message: str = str(ex)
    if isinstance(ex, ChartPurgedDuringRestoreError):
        return Refusal("RetryableConflict", user_message, retryable=True)
    return Refusal("RestoreRefused", user_message)


class _RestorePlan(NamedTuple):
    target_uuid: UUID
    target_number: int
    name_before: str | None
    members_before: set[int]


def _plan_restore(
    obj: VersionedObject, entity: Any, version_uuid: str
) -> _RestorePlan | Refusal:
    """Run the pre-restore checks the command would otherwise blur together.

    The command answers "capture off", "unknown version" and "not found" with
    one exception; checking first gives the caller a specific reason, and
    refuses a no-op restore of the live version before anything is written.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.daos.version import VersionDAO
    from superset.versioning.utils import capture_enabled

    noun: str = obj.noun
    try:
        target_uuid: UUID | None = UUID(str(version_uuid))
    except ValueError:
        target_uuid = None
    try:
        if not capture_enabled(db.session()):
            return Refusal(
                "CaptureDisabled",
                "Version history is read-only while change capture is off; "
                "versions cannot be restored right now.",
            )
        target: tuple[int, int] | None = (
            VersionDAO.resolve_version(
                obj.model_cls, entity.uuid, target_uuid, entity=entity
            )
            if target_uuid is not None
            else None
        )
        if target is None or target_uuid is None:
            echoed: str = str(version_uuid)[:_MAX_ECHOED_IDENTIFIER_CHARS]
            return Refusal(
                "VersionNotFound",
                f"Version {echoed} was not found for {noun} id={entity.id}. "
                f"Use a version_uuid from {obj.list_tool}.",
            )
        target_number: int
        target_transaction: int
        target_number, target_transaction = target
        live_transaction: int | None = VersionDAO.current_live_transaction_id(
            obj.model_cls, entity.id, entity.uuid
        )
        name_before: str | None = getattr(entity, obj.name_attr)
        if live_transaction == target_transaction:
            return Refusal(
                "AlreadyCurrent",
                f"Version {target_number} is already the current version of "
                f"{noun} '{name_before}'; nothing was changed.",
            )
        members_before: set[int] = (
            _chart_ids_on(entity.id) if obj.tracks_membership else set()
        )
    except SQLAlchemyError:
        _rollback()
        logger.exception("Pre-restore read failed for %s id=%s", noun, entity.id)
        return Refusal(
            "LookupFailed",
            f"Reading the {noun}'s versions failed due to a database error.",
        )
    return _RestorePlan(target_uuid, target_number, name_before, members_before)


def _describe_committed_restore(
    obj: VersionedObject,
    response: RestoreVersionResponse,
    plan: _RestorePlan,
    result: Any,
) -> RestoreVersionResponse:
    """Add the name, new version and membership changes to a committed restore.

    The restore has committed, so every read here, including the name on the
    expired entity, only adds detail: a failure must not report the restore
    as failed, or an agent would retry and restore twice. These reads run
    after the command released its lock, so a save that lands in between can
    show up in ``new_version`` or the chart-id lists.
    """
    # pylint: disable=import-outside-toplevel
    from superset.versioning.api_helpers import current_entity_version_info

    entity_id: int | None = response.object_id
    response.object_name = plan.name_before
    try:
        # The canvas restore result carries no entity, so re-read the row
        # for the restored name; the caller was already verified an editor.
        entity: Any = getattr(result, "entity", None)
        if entity is None and entity_id is not None:
            from superset import db

            entity = db.session.get(obj.model_cls, entity_id)
        response.object_name = (
            getattr(entity, obj.name_attr, None) if entity is not None else None
        ) or plan.name_before
        info: EntityVersionInfo = current_entity_version_info(
            obj.model_cls, entity_id, UUID(str(response.object_uuid))
        )
        if info.version_uuid is not None and info.version is not None:
            response.new_version = VersionRef(
                version_uuid=info.version_uuid, version_number=info.version
            )
        if obj.tracks_membership and entity_id is not None:
            members_after: set[int] = _chart_ids_on(entity_id)
            response.removed_chart_ids = sorted(plan.members_before - members_after)
            response.reattached_chart_ids = sorted(members_after - plan.members_before)
            response.skipped_chart_ids = sorted(result.skipped_slice_ids)
        detail: str = ""
        skipped_placements: Any = getattr(result, "skipped_placements", None)
        if skipped_placements is not None:
            response.skipped_placements = list(skipped_placements)
            if response.skipped_placements:
                detail = (
                    f" {len(response.skipped_placements)} placement(s) from "
                    "that version were left out because their widgets no "
                    "longer exist or cannot be placed by you; they are "
                    "listed in skipped_placements."
                )
        if response.skipped_chart_ids is not None:
            detail = _membership_message(
                response.removed_chart_ids or [],
                response.reattached_chart_ids or [],
                response.skipped_chart_ids,
            )
    except Exception:  # pylint: disable=broad-except
        _rollback()
        logger.exception("Post-restore read failed for %s id=%s", obj.noun, entity_id)
        detail = " The restore was saved, but its details could not be read."
    response.message = (
        f"Restored {obj.noun} '{response.object_name}' to version "
        f"{plan.target_number}.{detail}"
    )
    return response


def restore_object_version(
    obj: VersionedObject, identifier: int | str, version_uuid: str
) -> RestoreVersionResponse:
    """Restore an object to one of its versions as a new, recorded version."""
    # pylint: disable=import-outside-toplevel
    from superset.extensions import event_logger

    resolved: Refusal | Any = _gate_and_resolve(obj, identifier)
    if isinstance(resolved, Refusal):
        return resolved.restore_response()
    entity: Any = resolved
    identity: dict[str, Any] = {
        "object_id": entity.id,
        "object_uuid": str(entity.uuid),
    }

    plan: _RestorePlan | Refusal = _plan_restore(obj, entity, version_uuid)
    if isinstance(plan, Refusal):
        return plan.restore_response(**identity)
    restored_to: VersionRef = VersionRef(
        version_uuid=str(plan.target_uuid), version_number=plan.target_number
    )

    # The try/except sits inside log_context so failed attempts are logged
    # too: the context manager does not log when an exception escapes it.
    # best_effort: the log is written after the restore commits, and a logging
    # failure must not turn a saved restore into an error.
    with event_logger.log_context(
        action=f"mcp.restore_{obj.noun}_version", best_effort=True
    ):
        try:
            result: RestoreResult = obj.command_cls(entity.uuid, plan.target_uuid).run()
        except Exception as ex:  # pylint: disable=broad-except
            refusal: Refusal | None
            if refusal := _restore_refusal(obj, ex):
                return refusal.restore_response(**identity, restored_to=restored_to)
            _rollback()
            return internal_error_response(
                RestoreVersionResponse,
                f"Restoring the {obj.noun} version failed",
                ex,
                success=False,
                error_type="InternalError",
                restored_to=restored_to,
                **identity,
            )

    response: RestoreVersionResponse = RestoreVersionResponse(
        success=True, **identity, restored_to=restored_to
    )
    return _describe_committed_restore(obj, response, plan, result)
