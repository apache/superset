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

import logging
from collections.abc import Iterable, Iterator
from datetime import datetime
from typing import Any

from marshmallow import ValidationError

from superset import db, security_manager
from superset.commands.exceptions import (
    CommandInvalidError,
    ForbiddenError,
    ImportFailedError,
)
from superset.commands.importers.v1.utils import (
    apply_extra_import_fields,
    find_existing_for_import,
)
from superset.daos.dashboard import DashboardDAO
from superset.dashboards.filter_scope import remap_selected_layers
from superset.models.dashboard import Dashboard
from superset.subjects.models import Subject
from superset.time_range_limits.adjustments import (
    limit_adjustments,
    TimeRangeAdjustment,
    TimeRangeDefaultsInvalidError,
)
from superset.time_range_limits.policy import (
    clamp_imported_dashboard_limits,
    limits_errors,
    stored_limits,
    TIME_RANGE_LIMITS_KEY,
)
from superset.time_range_limits.save_check import fit_copy_filter_defaults
from superset.utils import json
from superset.utils.core import get_user

logger = logging.getLogger(__name__)


JSON_KEYS = {"position": "position_json", "metadata": "json_metadata"}


def _iter_chart_metas(position: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield the ``meta`` dict of every ``CHART`` node that carries a string UUID.

    Nodes with a missing ``type``, a missing or non-dict ``meta``, or a ``uuid``
    that is not a string are skipped, so a malformed ``position`` entry does not
    abort the whole import. The exporter is similarly defensive; see
    ``superset.commands.dashboard.export._stabilize_chart_ids``.
    """
    for child in position.values():
        if not isinstance(child, dict) or child.get("type") != "CHART":
            continue
        meta = child.get("meta")
        if isinstance(meta, dict) and isinstance(meta.get("uuid"), str):
            yield meta


def _log_malformed_chart_nodes(position: dict[str, Any]) -> None:
    """Log each ``CHART`` node that ``_iter_chart_metas`` skips as malformed.

    A node with no ``uuid``, or a ``None`` one, is not reported: Superset
    writes those shapes itself, for a chart added in the editor or one that no
    longer resolves.
    """
    for key, child in position.items():
        if not isinstance(child, dict) or child.get("type") != "CHART":
            continue
        meta = child.get("meta")
        if isinstance(meta, dict) and (
            meta.get("uuid") is None or isinstance(meta["uuid"], str)
        ):
            continue
        logger.warning(
            "Skipping position entry %s: CHART node without a dict meta "
            "holding a string uuid",
            key,
        )


def find_chart_uuids(position: dict[str, Any]) -> set[str]:
    return {meta["uuid"] for meta in _iter_chart_metas(position)}


def find_native_filter_datasets(metadata: dict[str, Any]) -> set[str]:
    uuids: set[str] = set()
    for native_filter in metadata.get("native_filter_configuration") or []:
        targets = native_filter.get("targets") or []
        for target in targets:
            dataset_uuid = target.get("datasetUuid")
            if dataset_uuid:
                uuids.add(dataset_uuid)
    for customization in metadata.get("chart_customization_config") or []:
        for target in customization.get("targets") or []:
            dataset_uuid = target.get("datasetUuid")
            if dataset_uuid:
                uuids.add(dataset_uuid)
    return uuids


def _component_theme_metas(position: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the ``meta`` dicts of layout components carrying a theme ref."""
    return [
        child["meta"]
        for child in position.values()
        if isinstance(child, dict)
        and isinstance(child.get("meta"), dict)
        and ("themeId" in child["meta"] or "themeUuid" in child["meta"])
    ]


def find_component_theme_ids(position: dict[str, Any]) -> set[int]:
    """Collect the theme IDs assigned to individual dashboard components."""
    return {
        meta["themeId"]
        for meta in _component_theme_metas(position)
        if isinstance(meta.get("themeId"), int)
        and not isinstance(meta.get("themeId"), bool)
    }


def find_component_theme_uuids(position: dict[str, Any]) -> set[str]:
    """Collect the theme UUIDs referenced by individual dashboard components."""
    return {
        str(meta["themeUuid"])
        for meta in _component_theme_metas(position)
        if meta.get("themeUuid")
    }


def update_component_theme_refs(
    position: dict[str, Any], theme_ids: dict[str, int] | None = None
) -> None:
    """
    Remap per-component theme references in an imported dashboard layout.

    Exports store ``meta.themeUuid`` next to the source environment's
    ``meta.themeId``. The integer ID is only meaningful in the source
    environment, so it is replaced with the ID of the theme carrying that UUID
    in this environment (imported in the same bundle or already present), or
    cleared when no such theme exists so the component inherits its parent's
    theme instead of picking up an unrelated one.
    """
    from superset.models.core import Theme

    theme_ids = theme_ids or {}
    for meta in _component_theme_metas(position):
        theme_uuid = meta.pop("themeUuid", None)
        new_id: int | None = None
        if theme_uuid:
            new_id = theme_ids.get(str(theme_uuid))
            if new_id is None:
                theme = db.session.query(Theme).filter_by(uuid=str(theme_uuid)).first()
                new_id = theme.id if theme else None
        meta["themeId"] = new_id


def _is_usable_chart_id(chart_id: Any) -> bool:
    """
    Whether a position ``chartId`` can serve as a key in the old => new ID map.
    Integral floats (``101.0``) count, since they equal and hash like the int;
    booleans don't.
    """
    if isinstance(chart_id, bool):
        return False
    if isinstance(chart_id, float):
        return chart_id.is_integer()
    return isinstance(chart_id, (int, str))


def _uuid_to_id_map(chart_metas: Iterable[dict[str, Any]]) -> dict[str, int]:
    return {
        meta["uuid"]: meta["chartId"]
        for meta in chart_metas
        if _is_usable_chart_id(meta.get("chartId"))
    }


def build_uuid_to_id_map(position: dict[str, Any]) -> dict[str, int]:
    return _uuid_to_id_map(_iter_chart_metas(position))


def _resolve_target_dataset_id(
    target: dict[str, Any],
    dataset_info: dict[str, dict[str, Any]],
    target_label: str,
) -> None:
    """Resolve a filter or control target's datasetUuid to its destination ID."""
    dataset_uuid = target.pop("datasetUuid", None)
    if not dataset_uuid:
        return
    if info := dataset_info.get(dataset_uuid):
        target["datasetId"] = info["datasource_id"]
    else:
        # UUID present but unresolvable — remove stale integer ID
        # so the filter/control fails visibly rather than binding to
        # whatever dataset happens to own that ID in this environment
        target.pop("datasetId", None)
        logger.warning(
            "%s references unknown dataset UUID %s; datasetId will not be restored",
            target_label,
            dataset_uuid,
        )


def update_id_refs(  # pylint: disable=too-many-locals  # noqa: C901
    config: dict[str, Any],
    chart_ids: dict[str, int],
    dataset_info: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Update dashboard metadata to use new IDs"""
    fixed = config.copy()

    # The chart metas are collected once and shared by every pass below, and
    # malformed nodes are reported once per import.
    _log_malformed_chart_nodes(fixed["position"])
    chart_metas = list(_iter_chart_metas(fixed["position"]))

    # build map old_id => new_id and uuid => new_id
    old_ids = _uuid_to_id_map(chart_metas)
    id_map = {
        old_id: chart_ids[uuid] for uuid, old_id in old_ids.items() if uuid in chart_ids
    }
    # Built from the position metas rather than ``old_ids``, so a chart whose
    # ``chartId`` can't key ``id_map`` still resolves by UUID.
    uuid_to_new_id = {
        meta["uuid"]: chart_ids[meta["uuid"]]
        for meta in chart_metas
        if meta["uuid"] in chart_ids
    }

    # fix metadata
    metadata = fixed.get("metadata", {})
    if "timed_refresh_immune_slices" in metadata:
        metadata["timed_refresh_immune_slices"] = [
            new_id
            for old_id in metadata["timed_refresh_immune_slices"]
            if (new_id := _remap_legacy_chart_id(old_id, id_map)) is not None
        ]

    if "filter_scopes" in metadata:
        # in filter_scopes the key is the chart ID as a string; we need to update
        # them to be the new ID as a string:
        metadata["filter_scopes"] = {
            str(new_id): columns
            for old_id, columns in metadata["filter_scopes"].items()
            if (new_id := _remap_legacy_chart_id(old_id, id_map)) is not None
        }

        # now update columns to use new IDs:
        for columns in metadata["filter_scopes"].values():
            for attributes in columns.values():
                attributes["immune"] = [
                    new_id
                    for old_id in attributes["immune"]
                    if (new_id := _remap_legacy_chart_id(old_id, id_map)) is not None
                ]

    if "expanded_slices" in metadata:
        metadata["expanded_slices"] = {
            str(new_id): value
            for old_id, value in metadata["expanded_slices"].items()
            if (new_id := _remap_legacy_chart_id(old_id, id_map)) is not None
        }

    if "default_filters" in metadata:
        default_filters = json.loads(metadata["default_filters"])
        metadata["default_filters"] = json.dumps(
            {
                str(new_id): value
                for old_id, value in default_filters.items()
                if (new_id := _remap_legacy_chart_id(old_id, id_map)) is not None
            }
        )

    # fix position
    for meta in chart_metas:
        if meta["uuid"] in chart_ids:
            meta["chartId"] = chart_ids[meta["uuid"]]

    # fix native filter references
    for native_filter in (
        fixed.get("metadata", {}).get("native_filter_configuration") or []
    ):
        for target in native_filter.get("targets") or []:
            _resolve_target_dataset_id(target, dataset_info, "Native filter target")

        scope_excluded = native_filter.get("scope", {}).get("excluded", [])
        if scope_excluded:
            native_filter["scope"]["excluded"] = _remap_chart_ids(
                scope_excluded, id_map, uuid_to_new_id
            )
        remap_selected_layers(native_filter, id_map)

        charts_in_scope = native_filter.get("chartsInScope", [])
        if charts_in_scope:
            native_filter["chartsInScope"] = _remap_chart_ids(
                charts_in_scope, id_map, uuid_to_new_id
            )

    # fix display control references
    for customization in (
        fixed.get("metadata", {}).get("chart_customization_config") or []
    ):
        for target in customization.get("targets") or []:
            _resolve_target_dataset_id(target, dataset_info, "Display control target")

        _update_cross_filter_scope(customization, id_map, uuid_to_new_id)

    fixed = update_cross_filter_scoping(fixed, id_map, uuid_to_new_id)
    return fixed


def _remap_legacy_chart_id(old_id: Any, id_map: dict[int, int]) -> int | None:
    """Map one legacy integer chart ID to its new ID, or ``None``.

    The legacy metadata fields can hold a string rather than an int, or a key
    that is not a chart ID at all, and can name a chart that is not in the
    bundle: nothing prunes them when a chart is deleted or leaves a dashboard,
    and a chart in the layout is skipped at import when its dataset is
    unresolvable. Returning ``None`` lets the caller drop an unresolvable
    reference rather than fail the whole import. The exporter coerces the same
    fields the same way; see
    ``superset.commands.dashboard.export._stabilize_chart_ids``.
    """
    try:
        return id_map.get(int(old_id))
    except (TypeError, ValueError):
        return None


def _remap_chart_ids(
    id_list: list[Any],
    id_map: dict[int, int],
    uuid_to_new_id: dict[str, int] | None = None,
) -> list[int]:
    """Remap old chart IDs (int or UUID string) to new integer IDs.

    Handles both the standard import format (integer IDs) and the example-export
    format (UUID strings produced by export_example.remap_chart_configuration).

    Each item is looked up in ``id_map`` as it is first, so an ID stored as an
    integral float (``101.0``), or as a string that matches a string position
    ``chartId``, resolves like the int does. A string that is not an old ID
    falls back to the UUID map. Anything else, including a boolean or an
    unhashable item, is dropped.
    """
    result = []
    for item in id_list:
        # True and False hash and compare equal to 1 and 0, so they would
        # otherwise be read as those chart IDs
        if isinstance(item, bool):
            continue
        try:
            new_id = id_map.get(item)
        except TypeError:
            continue
        if new_id is None and isinstance(item, str) and uuid_to_new_id:
            new_id = uuid_to_new_id.get(item)
        if new_id is not None:
            result.append(new_id)
    return result


def _update_cross_filter_scope(
    cross_filter_config: Any,
    id_map: dict[int, int],
    uuid_to_new_id: dict[str, int] | None = None,
) -> None:
    """Update the chart ids held in the scope of a cross-filter configuration.

    Display controls hold their scope in the same fields, so they share this.

    Imported dashboard metadata is loosely validated, so malformed payloads may
    supply ``null`` or non-dict values where a cross-filter config is expected.
    Skip anything that isn't a dict rather than raising ``AttributeError``.
    """
    if not isinstance(cross_filter_config, dict):
        return

    scope = cross_filter_config.get("scope", {})
    if isinstance(scope, dict):
        if excluded := scope.get("excluded", []):
            scope["excluded"] = _remap_chart_ids(excluded, id_map, uuid_to_new_id)
    remap_selected_layers(cross_filter_config, id_map)

    if charts_in_scope := cross_filter_config.get("chartsInScope", []):
        cross_filter_config["chartsInScope"] = _remap_chart_ids(
            charts_in_scope, id_map, uuid_to_new_id
        )


def update_cross_filter_scoping(
    config: dict[str, Any],
    id_map: dict[int, int],
    uuid_to_new_id: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Fix cross filter references by remapping chart IDs.

    Handles both the standard import format (integer-keyed chart_configuration)
    and the example-export format (UUID-keyed, produced by export_example).
    """
    fixed = config.copy()
    metadata = fixed.get("metadata", {})

    # Update global_chart_configuration
    global_config = metadata.get("global_chart_configuration", {})
    _update_cross_filter_scope(global_config, id_map, uuid_to_new_id)

    # Update chart_configuration entries
    if "chart_configuration" not in metadata:
        return fixed

    new_chart_configuration: dict[str, Any] = {}
    for old_id_str, chart_config in metadata["chart_configuration"].items():
        try:
            old_id_int = int(old_id_str)
            new_id = id_map.get(old_id_int)
            if new_id is None:
                continue
        except (TypeError, ValueError):
            # UUID-keyed entry (e.g. from export_example): resolve via chart UUIDs
            new_id = uuid_to_new_id.get(old_id_str) if uuid_to_new_id else None
            if new_id is None:
                # Unknown key — preserve unchanged rather than silently drop
                new_chart_configuration[old_id_str] = chart_config
                continue

        if isinstance(chart_config, dict):
            chart_config["id"] = new_id
            if cross_filters := chart_config.get("crossFilters", {}):
                _update_cross_filter_scope(cross_filters, id_map, uuid_to_new_id)

        new_chart_configuration[str(new_id)] = chart_config

    metadata["chart_configuration"] = new_chart_configuration
    return fixed


def _stored_metadata(text: str | None) -> dict[str, Any]:
    """A stored ``json_metadata``, ``{}`` when it isn't a readable JSON object."""
    try:
        metadata = json.loads(text or "{}")
    except (TypeError, ValueError, RecursionError):
        return {}
    return metadata if isinstance(metadata, dict) else {}


def import_dashboard(  # noqa: C901
    config: dict[str, Any],
    overwrite: bool = False,
    ignore_permissions: bool = False,
    default_viewers: list[Subject] | None = None,
) -> tuple[Dashboard, list[TimeRangeAdjustment]]:
    """Import a dashboard from a config dict, handling existing matches.

    Return the dashboard and the inherited limits it clamped.

    Permission model for an existing UUID match:

    +--------------+---------------+---------------------+-----------------+
    | Existing row | overwrite arg | Caller has perms?   | Outcome         |
    +==============+===============+=====================+=================+
    | alive        | False         | (n/a)               | return existing |
    +--------------+---------------+---------------------+-----------------+
    | alive        | True          | can_write + editor  | UPDATE in place |
    +--------------+---------------+---------------------+-----------------+
    | alive        | True          | can_write,          | raise           |
    |              |               | not editor/admin    |                 |
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | can_write + editor  | restore + UPDATE|
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | can_write,          | raise           |
    |              |               | not editor/admin    |                 |
    +--------------+---------------+---------------------+-----------------+
    | soft-deleted | False or True | not can_write       | raise (Case B)  |
    +--------------+---------------+---------------------+-----------------+

    "editor" in the matrix above means the caller is an editor of the dashboard
    OR is an admin (the editorship check is bypassed for admins). The
    mutation path also requires ``security_manager.can_access_dashboard
    (existing)`` to pass — a per-row RBAC check distinct from the
    ``can_write`` model-level grant.

    Re-importing a soft-deleted UUID is implicitly a restore-with-update:
    the user is bringing the dashboard back by uploading it again. We apply
    the same editorship check as the explicit overwrite path so non-editors
    cannot resurrect via re-import, and we raise rather than silently
    returning a soft-deleted row to callers without write permission.
    """
    can_write = ignore_permissions or security_manager.can_access(
        "can_write",
        "Dashboard",
    )
    # `user` is None for background / example-loader paths (no Flask request
    # user). Combined with ``can_write=True`` (typically from
    # ``ignore_permissions=True``), the editorship checks in the restore /
    # overwrite branches below are intentionally skipped because the caller has
    # already established trust at the command level.
    user = get_user()
    existing = find_existing_for_import(Dashboard, config["uuid"])
    if not existing and (incoming_slug := config.get("slug")) is not None:
        # ``Dashboard.import_from_dict`` matches an existing row on any of the
        # model's unique constraints, which include ``slug`` as well as
        # ``uuid``. A config carrying a fresh UUID but a slug that already
        # belongs to an active dashboard would therefore be matched-and-updated
        # by slug, without passing through the permission gate below (which only
        # ran on a UUID match). Resolve that slug collision to the existing
        # dashboard here so the same overwrite gate applies; align the UUID so
        # the subsequent import updates that row deterministically.
        existing = (
            db.session.query(Dashboard)
            .filter(
                Dashboard.slug == incoming_slug,
                Dashboard.deleted_at.is_(None),
            )
            .one_or_none()
        )
        if existing:
            config["uuid"] = str(existing.uuid)
    if existing:
        if existing.deleted_at is not None:
            # RESTORE path — re-importing a soft-deleted UUID is an implicit
            # restore-with-update, a distinct operation from overwriting an
            # alive row, so it is handled in its own branch.
            if not can_write:
                # Case B: don't silently return a soft-deleted row to a caller
                # without write permission — that would let a dependent import
                # (e.g. a dashboard zip referencing this dashboard) reattach to
                # a deleted dashboard.
                raise ForbiddenError(
                    "Dashboard was deleted and re-import requires can_write "
                    "permission to restore it"
                )
            # ``user`` is None on background / example-loader paths (no Flask
            # request user); combined with ``can_write`` (typically from
            # ``ignore_permissions=True``) the editorship check is intentionally
            # skipped because the caller already established trust.
            if user and (
                not security_manager.can_access_dashboard(existing)
                or (
                    not security_manager.is_editor(existing)
                    and not security_manager.is_admin()
                )
            ):
                raise ForbiddenError(
                    "A dashboard already exists and user doesn't have "
                    "permissions to restore it"
                )
            # Restore in place (clear ``deleted_at``) rather than
            # hard-delete-and-replace: a hard delete would cascade through
            # dashboard_slices junctions and editor / viewer / tag
            # associations, breaking the relationships the import would then
            # need to reconstruct.
            #
            # How the restore lands as an UPDATE: clearing
            # ``existing.deleted_at`` marks the in-session row dirty and the
            # explicit flush emits the ``deleted_at = NULL`` UPDATE before
            # ``Dashboard.import_from_dict`` (below) does its own query-by-uuid
            # lookup. Without the flush we would rely on autoflush ahead of
            # that internal query — correct under default session config but a
            # hidden contract; the explicit flush makes it robust. The lookup
            # then finds the now-live row (the listener filters
            # ``deleted_at IS NULL``) and ``import_from_dict`` applies the
            # config as field updates on the existing object, preserving the PK.
            # Same active-slug-twin check as the explicit restore
            # (``RestoreDashboardCommand``): the common re-import carries the
            # pre-deletion slug, which another active dashboard may have
            # claimed during the soft-deleted window. Check the *effective*
            # post-restore slug BEFORE mutating the row: the validation query
            # triggers the session's autoflush, so if the row were already
            # marked restored, the flush would emit the ``deleted_at = NULL``
            # UPDATE mid-validation and hit the partial unique index as an
            # opaque IntegrityError-wrapped import failure on exactly the
            # dialects (Postgres / MySQL 8.0.13+) this readable error exists
            # for. Checking first also leaves the row untouched on failure.
            effective_slug = config.get("slug", existing.slug)
            if effective_slug is not None and not (
                DashboardDAO.validate_update_slug_uniqueness(
                    existing.id, effective_slug
                )
            ):
                raise ImportFailedError(
                    f"Dashboard cannot be restored via re-import because its "
                    f"slug {effective_slug!r} is now used by another active "
                    f"dashboard. Upload a YAML with a different slug, or "
                    f"rename the active dashboard, and retry."
                )
            existing.restore()
            # Apply the incoming slug to the existing row before flushing. On
            # the partial-index dialects (Postgres / MySQL 8.0.13+) the
            # active-slug constraint sees the row's post-flush state. If the old
            # slug was claimed by another active dashboard while this one was
            # soft-deleted, the operator resolves it by uploading a YAML with a
            # different (safe) slug — the flush below must reflect that change,
            # or the implicit-restore path fails on the stale DB slug even
            # though the upload was supposed to fix it.
            if "slug" in config:
                existing.slug = config["slug"]
            db.session.flush()
            config["id"] = existing.id
        else:
            # OVERWRITE path — existing alive row. Without ``overwrite`` or
            # write permission, return it unchanged (the pre-soft-delete
            # overwrite-without-permission behaviour).
            if not overwrite or not can_write:
                return existing, []
            if user and (
                not security_manager.can_access_dashboard(existing)
                or (
                    not security_manager.is_editor(existing)
                    and not security_manager.is_admin()
                )
            ):
                raise ForbiddenError(
                    "A dashboard already exists and user doesn't have "
                    "permissions to overwrite it"
                )
            config["id"] = existing.id
    elif not can_write:
        raise ForbiddenError(
            "Dashboard doesn't exist and user doesn't "
            "have permission to create dashboards"
        )

    # TODO (betodealmeida): move this logic to import_from_dict
    config = config.copy()

    # removed in https://github.com/apache/superset/pull/23228
    if "metadata" in config and "show_native_filters" in config["metadata"]:
        del config["metadata"]["show_native_filters"]

    adjustments: list[TimeRangeAdjustment] = []
    if existing:
        stored = stored_limits(existing.json_metadata)
        metadata = config.get("metadata")
        metadata = (
            _stored_metadata(existing.json_metadata)
            if metadata is None
            else metadata.copy()
        )
        raw = metadata.get(TIME_RANGE_LIMITS_KEY)
        try:
            clamped = clamp_imported_dashboard_limits(metadata, stored)
        except ValidationError as ex:
            errors = limits_errors(TIME_RANGE_LIMITS_KEY, ex.normalized_messages())
            raise CommandInvalidError(
                exceptions=[ValidationError({"metadata": errors})]
            ) from ex
        if clamped:
            config["metadata"] = metadata
            adjustments = limit_adjustments(
                config.get("dashboard_title") or existing.dashboard_title or "",
                raw,
                metadata[TIME_RANGE_LIMITS_KEY],
                str(config["uuid"]),
            )

    # Note: theme_id handling moved to higher level import logic

    for key, new_name in JSON_KEYS.items():
        if config.get(key) is not None:
            value = config.pop(key)
            try:
                config[new_name] = json.dumps(value)
            except TypeError:
                logger.info("Unable to encode `%s` field: %s", key, value)

    extra = config.pop("extra", None)
    dashboard = Dashboard.import_from_dict(config, recursive=False)
    if dashboard.id is None:
        db.session.flush()

    if not existing and user:
        from superset.subjects.utils import (
            get_default_viewers_for_new_asset,
            get_user_subject,
        )

        subj = get_user_subject(user.id)
        if subj and subj not in dashboard.editors:
            dashboard.editors.append(subj)
        # Resolved once by bulk importers and passed in; recomputed here only
        # for direct callers that omit it (one membership query per asset).
        viewers = (
            default_viewers
            if default_viewers is not None
            else get_default_viewers_for_new_asset(user.id)
        )
        for viewer in viewers:
            if viewer not in dashboard.viewers:
                dashboard.viewers.append(viewer)

    apply_extra_import_fields(dashboard, "dashboard", extra)

    return dashboard, adjustments


def fit_imported_dashboard_defaults(
    dashboard: Dashboard,
    filter_keys: dict[str, str] | None = None,
) -> list[TimeRangeAdjustment]:
    """
    Fit a clamped dashboard's defaults after its chart membership is set, and
    return the defaults it changed. ``filter_keys`` maps the ids of filters
    migrated from filter boxes to identities that stay the same across
    attempts.
    """
    changes: list[TimeRangeAdjustment] = []
    if errors := fit_copy_filter_defaults(
        dashboard, datetime.now(), changes, filter_keys=filter_keys
    ):
        raise TimeRangeDefaultsInvalidError(exceptions=[ValidationError(errors)])
    return changes
