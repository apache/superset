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
from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast, TYPE_CHECKING

from flask import g
from flask_appbuilder.models.sqla.interface import SQLAInterface
from marshmallow import ValidationError
from sqlalchemy import inspect as sa_inspect, or_, select, Table
from sqlalchemy.engine import CursorResult, Row
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import lazyload, Query, selectinload
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm.state import InstanceState

from superset import security_manager
from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardForbiddenError,
    DashboardLayoutInvalidError,
    DashboardNotFoundError,
    DashboardUpdateFailedError,
)
from superset.connectors.sqla.models import SqlaTable
from superset.daos.base import BaseDAO, ColumnOperator, ColumnOperatorEnum
from superset.dashboards.filter_scope import (
    derive_metadata_scopes,
    remap_selected_layers,
)
from superset.dashboards.filters import DashboardAccessFilter
from superset.dashboards.layout import repair_position
from superset.exceptions import SupersetSecurityException
from superset.extensions import db
from superset.models.core import FavStar, FavStarClassName
from superset.models.dashboard import (
    Dashboard,
    dashboard_slices,
    id_or_slug_filter,
    is_uuid,
)
from superset.models.embedded_dashboard import EmbeddedDashboard
from superset.models.helpers import skip_visibility_filter
from superset.models.slice import Slice
from superset.time_range_limits.policy import TIME_RANGE_LIMITS_KEY
from superset.utils import json
from superset.utils.core import (
    ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE,
    DatasourceType,
    get_annotation_layer_lists,
    get_user_id,
)
from superset.utils.dashboard_filter_scopes_converter import copy_filter_scopes
from superset.utils.filters import is_excluded_by_extra_access

if TYPE_CHECKING:
    from superset.connectors.sqla.models import BaseDatasource
    from superset.semantic_layers.models import SemanticView

logger = logging.getLogger(__name__)

# Custom filterable fields for dashboards
DASHBOARD_CUSTOM_FIELDS = {
    "tags": ["eq", "in", "like"],
    "published": ["eq"],
    "editor": ["eq", "in"],
    "favorite": ["eq"],
}

# Keys ``DashboardDAO.set_dash_metadata`` recomputes or overrides itself,
# rather than passing straight through from the incoming payload: either
# because they're structurally transformed (positions, filter_scopes,
# default_filters), cleared when absent (color_namespace), kept at their
# stored value when absent and given a default only when never set (the
# metadata_defaults fields), or always derived and never sent by the
# frontend (shared_label_colors, map_label_colors, color_scheme_domain).
# Excluded from the generic merge so that dedicated handling stays
# authoritative for them.
_SET_DASH_METADATA_SPECIAL_KEYS = {
    "positions",
    "filter_scopes",
    "default_filters",
    "color_namespace",
    "expanded_slices",
    "refresh_frequency",
    "color_scheme",
    "label_colors",
    "cross_filters_enabled",
    "shared_label_colors",
    "map_label_colors",
    "color_scheme_domain",
}


# User-facing text persisted into a dangling tile's ``position_json`` slot.
# A plain literal, not ``gettext``: see ``_repair_dangling_chart_nodes``.
MISSING_CHART_PLACEHOLDER: str = "This chart no longer exists."
ARCHIVED_CHART_COPY_PLACEHOLDER: str = "This archived chart was not copied."


def _layout_chart_id(node: Any) -> int | None:
    """Return the integer ``chartId`` of a ``CHART`` layout node, else ``None``.

    Mirrors the frontend ``layoutChartId`` — only ``type == "CHART"`` nodes
    carry a chart reference; everything else (rows, tabs, markdown, headers)
    returns ``None``.

    Defensive against malformed persisted layout JSON, which is only validated
    as parseable: a non-dict ``meta`` (e.g. ``"meta": "x"``) or a non-numeric
    ``chartId`` (e.g. ``"chartId": [1]``) yields ``None`` so the node is ignored
    rather than raising on a write path. ``chartId == 0`` is returned as a real
    reference — no ``Slice`` has id 0, so it resolves as absent and is repaired,
    matching the frontend, which also recognizes 0.

    Numeric *forms* of an id are coerced rather than dropped: legacy, imported,
    or JSON-round-tripped layouts can carry ``123.0`` (float) or ``"123"``
    (digit string), which the pre-reconcile code passed straight into
    ``Slice.id.in_(...)``. Returning ``None`` for those would silently unlink a
    real chart on the next save (excluded from the membership rebuild) AND
    skip its repair (no id to resolve) — a permanent orphan tile. An integral
    float or a digit string is therefore read as its ``int``; a fractional
    float, a non-digit string, or a ``bool`` is still ``None``.
    """
    if not isinstance(node, dict) or node.get("type") != "CHART":
        return None
    meta: Any = node.get("meta")
    if not isinstance(meta, dict):
        return None
    chart_id: Any = meta.get("chartId")
    # ``bool`` is an ``int`` subclass; exclude it so a stray ``true`` is not
    # misread as chartId 1.
    if isinstance(chart_id, bool):
        return None
    if isinstance(chart_id, int):
        return chart_id
    if isinstance(chart_id, float) and chart_id.is_integer():
        return int(chart_id)
    if isinstance(chart_id, str) and chart_id.strip().isdecimal():
        return int(chart_id.strip())
    return None


def _is_empty_chart_slot(node: object) -> bool:
    """Recognize legacy copy slots with object metadata but no chart reference."""
    return (
        isinstance(node, dict)
        and node.get("type") == "CHART"
        and isinstance(node.get("meta"), dict)
        and node["meta"].get("chartId") is None
    )


def _chart_slot_placeholder(node: dict[str, Any], message: str) -> dict[str, Any]:
    """Preserve slot geometry and tree placement without retaining a chart link."""
    meta: dict[str, Any] = node.get("meta") or {}
    return {
        **node,
        "type": "MARKDOWN",
        "meta": {
            "width": meta.get("width"),
            "height": meta.get("height"),
            "code": message,
        },
    }


def _replace_archived_copy_slots(positions: object, archived_ids: set[int]) -> None:
    """Replace archived member slots only in the copy-with-charts layout."""
    key: str
    node: Any
    if isinstance(positions, dict):
        for key, node in positions.items():
            if _layout_chart_id(node) in archived_ids:
                positions[key] = _chart_slot_placeholder(
                    node, ARCHIVED_CHART_COPY_PLACEHOLDER
                )


def _repair_dangling_chart_nodes(
    positions: dict[str, Any],
    valid_chart_ids: set[int],
    dashboard_id: int | None = None,
) -> int:
    """Normalize chart IDs and repair topology before replacing dangling tiles.

    Swap every ``CHART`` layout node whose ``chartId`` is absent from
    *valid_chart_ids* for a markdown placeholder, in place, and return how
    many were repaired. Empty legacy copy slots (null/missing chart IDs) are
    repaired too (logging a diagnostic when any were, since this mutates
    persisted, shared layout data).

    ``position_json`` is a plain column with no coordination against
    ``dashboard_slices``: a chart hard-deleted while it was a live member
    leaves a layout node referencing an id that no longer resolves to any
    ``Slice`` row, and a restore-with-skips reproduces the same divergence.
    Left alone, such a slot silently accumulates
    ``meta.uuid = None`` on every save.

    The repair mirrors the frontend ``swapUnreachableChartSlots`` (#41551):
    keep the node's id, children, and geometry, and replace only ``type`` and
    ``meta`` so the slot renders the same "chart no longer exists" placeholder
    the client already shows at render time — persisting it rather than
    re-deriving it every load. *valid_chart_ids* must be resolved with the
    soft-delete visibility filter bypassed, so a soft-deleted (recoverable)
    member is never treated as dangling.

    The placeholder text is a plain literal, not ``gettext``: ``position_json``
    is persisted, shared data rendered verbatim to every viewer, so translating
    it to the saving user's request locale would bake one language into content
    shown to everyone. Per-viewer localization stays the frontend's job (its
    ``MissingChart`` render path), which is request-scoped.
    """
    repaired: int = 0
    key: str
    node: Any
    for key, node in positions.items():
        chart_id: int | None = _layout_chart_id(node)
        if chart_id is not None:
            # Persist canonical IDs for topology deduplication and filter scopes.
            node["meta"]["chartId"] = chart_id
        elif _is_empty_chart_slot(node):
            # Empty copy slots have no chart identity to deduplicate. Preserve
            # their content through the layout repair's markdown rescue.
            positions[key] = _chart_slot_placeholder(node, MISSING_CHART_PLACEHOLDER)
            repaired += 1

    # Deduplicate detached CHART references before replacing missing charts with
    # markdown, which the topology repair preserves independently of identity.
    repaired_positions: dict[str, Any] = repair_position(positions, dashboard_id)
    if repaired_positions is not positions:
        positions.clear()
        positions.update(repaired_positions)

    for key, node in positions.items():
        chart_id = _layout_chart_id(node)
        if chart_id is not None and chart_id not in valid_chart_ids:
            positions[key] = _chart_slot_placeholder(node, MISSING_CHART_PLACEHOLDER)
            repaired += 1
    if repaired:
        logger.info(
            "Repaired %d dangling chart tile(s) in dashboard %s position_json",
            repaired,
            dashboard_id,
        )
    return repaired


def _reject_malformed_chart_nodes(positions: dict[str, Any]) -> None:
    """Fail closed on a ``CHART`` layout node whose ``chartId`` cannot be
    resolved, naming the offending slot(s).

    Used only on the path that rebuilds ``dashboard.slices`` wholesale from
    the layout: there, skipping such a node would silently detach the chart
    it references. Null/missing IDs in object metadata are empty legacy copy
    slots instead: the repair step converts them to geometry-preserving markdown.
    (The pre-reconcile code failed non-null malformed IDs too, with a 500
    from the bad ``IN`` value; this is the same fail-closed outcome as a clear
    422.) The repair path leaves malformed nodes untouched instead — it never
    rebuilds membership, so ignoring is safe there.
    """
    malformed: list[str] = [
        key
        for key, node in positions.items()
        if isinstance(node, dict)
        and node.get("type") == "CHART"
        and _layout_chart_id(node) is None
        and not _is_empty_chart_slot(node)
    ]
    if malformed:
        raise DashboardLayoutInvalidError(
            exceptions=[
                ValidationError(
                    "position_json CHART node(s) without a usable chartId: "
                    + ", ".join(sorted(malformed)),
                    field_name="json_metadata",
                )
            ]
        )


def _existing_chart_ids(chart_ids: set[int]) -> set[int]:
    """Return chart IDs that exist, including soft-deleted ones.

    Subset of *chart_ids* that resolve to an actual ``Slice`` row,
    including soft-deleted ones.

    The soft-delete visibility filter is bypassed on purpose: a soft-deleted
    chart is still a recoverable dashboard member (its ``dashboard_slices``
    junction row survives), so its layout slot must be preserved, not
    repaired away.
    """
    ids: set[int] = {cid for cid in chart_ids if cid}
    if not ids:
        return set()
    with skip_visibility_filter(db.session, Slice):
        rows: list[Row[tuple[int]]] = (
            db.session.query(Slice.id).filter(Slice.id.in_(ids)).all()
        )
    return {row[0] for row in rows}


def _member_chart_ids(dashboard_id: int | None) -> set[int]:
    """IDs of *dashboard_id*'s member charts, archived ones included.

    Read from ``dashboard_slices`` rather than ``Dashboard.slices``, whose load
    hides archived members.
    """
    if dashboard_id is None:
        return set()
    return set(
        db.session.scalars(
            select(dashboard_slices.c.slice_id).where(
                dashboard_slices.c.dashboard_id == dashboard_id
            )
        )
    )


def _unreadable_new_chart_ids(
    charts: list[Slice], allowed_chart_ids: set[int]
) -> set[int]:
    """IDs of the *charts* a layout would newly link that the caller cannot read.

    A chart already allowed (an existing member, or a copy's source member)
    is accepted as is, so a save never drops a chart it does not add.
    Dashboard membership feeds the datasource grant for dashboard viewers, so
    a layout must not be a way to attach a chart the caller has no access to.
    """
    candidates: list[Slice] = [
        chart for chart in charts if chart.id not in allowed_chart_ids
    ]
    if candidates and not security_manager.is_admin():
        # The access check reads each chart's editors and viewers; load them
        # in two queries rather than two lazy loads per chart.
        db.session.query(Slice).options(
            lazyload("*"),
            selectinload(Slice.editors),
            selectinload(Slice.viewers),
        ).filter(Slice.id.in_([chart.id for chart in candidates])).all()
    return {
        chart.id for chart in candidates if not security_manager.can_access_chart(chart)
    }


def _raise_for_unreadable_copy_charts(charts: list[Slice]) -> None:
    """Refuse a copy that carries a source chart the caller cannot read.

    The source's charts are known to whoever can edit it, so unlike a stale
    tile in a saved layout they are refused rather than hidden.
    """
    if denied := sorted(_unreadable_new_chart_ids(charts, set())):
        raise DashboardLayoutInvalidError(
            exceptions=[
                ValidationError(
                    "The layout references charts that are not available: "
                    + ", ".join(str(chart_id) for chart_id in denied),
                    field_name="json_metadata",
                )
            ]
        )


def _native_filter_targets(configuration: Any) -> set[tuple[int, str]]:
    """The ``(datasource id, type)`` pairs a native-filter configuration targets."""
    targets: set[tuple[int, str]] = set()
    if not isinstance(configuration, list):
        return targets
    for fltr in configuration:
        if not isinstance(fltr, dict):
            continue
        for target in fltr.get("targets") or []:
            if not isinstance(target, dict):
                continue
            try:
                datasource_id = int(target["datasetId"])
            except (KeyError, TypeError, ValueError):
                continue
            targets.add((datasource_id, str(target.get("datasourceType") or "table")))
    return targets


def _raise_for_unreadable_new_filter_targets(
    configuration: Any, previous_configuration: Any
) -> None:
    """Refuse native filters that newly target a datasource the caller can't read.

    The ``VIEWER_PROMISCUOUS_MODE`` grant lets a dashboard's viewers query its
    filter targets, so, as with charts in the layout, a filter must not be a way
    to attach a datasource the caller has no access to. Targets the dashboard
    already had are accepted as is, so a save never fails over a filter it
    doesn't change; a target that doesn't resolve to a datasource holds no data
    and is skipped.
    """
    # pylint: disable=import-outside-toplevel
    from superset.daos.datasource import DatasourceDAO
    from superset.daos.exceptions import (
        DatasourceNotFound,
        DatasourceTypeNotSupportedError,
        DatasourceValueIsIncorrect,
    )
    from superset.semantic_layers.access import SemanticLayersDisabledError

    new_targets = _native_filter_targets(configuration) - _native_filter_targets(
        previous_configuration
    )
    if not new_targets or security_manager.is_admin():
        return
    denied: list[int] = []
    for datasource_id, datasource_type in sorted(new_targets):
        try:
            datasource = DatasourceDAO.get_datasource(datasource_type, datasource_id)
        except (
            DatasourceNotFound,
            DatasourceTypeNotSupportedError,
            DatasourceValueIsIncorrect,
            SemanticLayersDisabledError,
        ):
            continue
        if not security_manager.can_access_datasource(datasource):
            denied.append(datasource_id)
    if denied:
        raise DashboardLayoutInvalidError(
            exceptions=[
                ValidationError(
                    "The native filters reference datasets that are not "
                    "available: " + ", ".join(str(i) for i in denied),
                    field_name="native_filter_configuration",
                )
            ]
        )


def _raise_for_unreadable_copy_content(
    original_dash: Dashboard, data: dict[str, Any], metadata: dict[str, Any]
) -> None:
    """Refuse a copy that carries a source chart or native-filter target the
    caller cannot read.

    The copy (and any cloned charts) is the caller's, so it would keep them
    after the caller loses access to the source: whatever it carries over takes
    access in its own right. A copy that duplicates charts checks its sources
    where it picks them; any other copy carries the source's charts, or with a
    layout its live charts the layout places.
    """
    if not data.get("replace_metadata", False):
        _raise_for_unreadable_new_filter_targets(
            original_dash.params_dict.get("native_filter_configuration"), None
        )
    if data.get("duplicate_slices"):
        return
    positions: object = metadata.get("positions")
    if positions is None:
        _raise_for_unreadable_copy_charts(list(original_dash.slices))
    elif isinstance(positions, dict):
        chart_id: int | None
        layout_ids: set[int] = {
            chart_id
            for node in positions.values()
            if (chart_id := _layout_chart_id(node)) is not None
        }
        _raise_for_unreadable_copy_charts(
            [
                slc
                for slc in original_dash.slices
                if slc.id in layout_ids and slc.deleted_at is None
            ]
        )


def reconcile_position_json(
    positions: object,
    dashboard_id: int | None = None,
    *,
    hide_unreadable: bool = False,
) -> int:
    """Repair dangling ``CHART`` nodes in a raw ``position_json`` layout.

    Collects the layout's chart ids, resolves which still exist (soft-deleted
    included), and swaps the rest for placeholders via
    :func:`_repair_dangling_chart_nodes`. Used by the raw ``position_json``
    PUT path, which — unlike ``set_dash_metadata`` — has no ``uuid_map`` to
    reuse. Returns the number of nodes repaired.

    With *hide_unreadable*, a chart that is not a member of *dashboard_id*
    and that the caller cannot read is repaired like an absent one, so a
    saved layout does not reveal that the chart exists.
    """
    # ``position_json`` is validated as *parseable JSON*, not as an object, so
    # a payload like ``"[]"`` or ``"null"`` reaches here as a non-dict. Leave it
    # untouched (the caller re-serializes it unchanged) rather than raising.
    if not isinstance(positions, dict):
        return 0
    chart_id: int | None
    chart_ids: set[int] = {
        chart_id
        for node in positions.values()
        if (chart_id := _layout_chart_id(node)) is not None
    }
    valid_chart_ids: set[int] = _existing_chart_ids(chart_ids)
    if hide_unreadable and valid_chart_ids:
        with skip_visibility_filter(db.session, Slice):
            valid_chart_ids -= _unreadable_new_chart_ids(
                db.session.query(Slice).filter(Slice.id.in_(valid_chart_ids)).all(),
                _member_chart_ids(dashboard_id),
            )
    return _repair_dangling_chart_nodes(positions, valid_chart_ids, dashboard_id)


def _remap_copy_chart_ids(values: list[Any], key_map: dict[str, int]) -> list[int]:
    """Drop omitted chart references and use clone IDs when applicable."""
    new_id: int | None
    return [
        new_id for value in values if (new_id := key_map.get(str(value))) is not None
    ]


def _prune_copy_layers(values: list[Any], retained_keys: set[str]) -> list[Any]:
    """Prune chart layer references without discarding opaque layer selectors."""
    layers: list[Any] = []
    value: Any
    match: re.Match[str] | None
    for value in values:
        match = (
            re.match(r"^chart-(\d+)(.*)$", value) if isinstance(value, str) else None
        )
        if match is None or match[1] in retained_keys:
            layers.append(value)
    return layers


def _remap_copy_scope(config: Any, key_map: dict[str, int]) -> None:
    """Preserve scope structure while pruning its chart references."""
    if not isinstance(config, dict):
        return
    scope: Any = config.get("scope")
    if isinstance(scope, dict) and isinstance(scope.get("excluded"), list):
        scope["excluded"] = _remap_copy_chart_ids(scope["excluded"], key_map)
    if isinstance(scope, dict):
        selected_layers: Any = scope.get("selectedLayers")
        if isinstance(selected_layers, list):
            scope["selectedLayers"] = _prune_copy_layers(selected_layers, set(key_map))
        elif isinstance(selected_layers, dict):
            scope["selectedLayers"] = {
                key: selected_layers[key]
                for key in _prune_copy_layers(list(selected_layers), set(key_map))
            }
    if isinstance(config.get("chartsInScope"), list):
        config["chartsInScope"] = _remap_copy_chart_ids(
            config["chartsInScope"], key_map
        )


def _copy_limits(params: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    """Keep inherited limits unless the body explicitly replaces them."""
    if TIME_RANGE_LIMITS_KEY not in metadata:
        return params
    if (limits := metadata.get(TIME_RANGE_LIMITS_KEY)) is not None:
        params[TIME_RANGE_LIMITS_KEY] = limits
    else:
        params.pop(TIME_RANGE_LIMITS_KEY, None)
    return params


def _copy_chart_metadata(
    metadata: dict[str, Any], chart_id_map: dict[int, int]
) -> dict[str, Any]:
    """Keep chart-specific copy settings only for charts retained in the copy."""
    original_key_map: dict[str, int] = {
        str(old): new for old, new in chart_id_map.items()
    }
    copied_key_map: dict[str, int] = {str(new): new for new in chart_id_map.values()}
    # set_dash_metadata has already remapped filter scopes and chart configuration.
    # Expanded charts and refresh exemptions still reference the original IDs.
    key_map: dict[str, int]
    key: str
    values: Any
    for key in ("expanded_slices", "chart_configuration"):
        key_map = original_key_map if key == "expanded_slices" else copied_key_map
        values = metadata.get(key)
        if isinstance(values, dict):
            metadata[key] = {
                str(key_map[str(old)]): value
                for old, value in values.items()
                if str(old) in key_map
            }
    values = metadata.get("timed_refresh_immune_slices")
    if isinstance(values, list):
        metadata["timed_refresh_immune_slices"] = _remap_copy_chart_ids(
            values, original_key_map
        )
    values = metadata.get("chart_configuration")
    if isinstance(values, dict):
        chart_key: str
        config: Any
        for chart_key, config in values.items():
            if isinstance(config, dict):
                config["id"] = int(chart_key)
                _remap_copy_scope(config.get("crossFilters"), copied_key_map)
    _remap_copy_scope(metadata.get("global_chart_configuration"), copied_key_map)
    for key in ("native_filter_configuration", "chart_customization_config"):
        values = metadata.get(key)
        if isinstance(values, list):
            for config in values:
                _remap_copy_scope(config, copied_key_map)
    return metadata


def _install_membership_baseline(dashboard: Dashboard) -> None:
    """Install *dashboard*'s stored chart membership, archived charts
    included, as the committed state of ``dashboard.slices``.

    Call inside ``skip_visibility_filter``. Only a persistent dashboard has
    stored membership. Pending changes to the collection must be flushed
    first: the baseline query autoflushes them, and a caller running under
    ``no_autoflush`` flushes explicitly (as ``UpdateDashboardCommand`` does).
    A change still pending is kept, by leaving the collection alone, because
    installing the baseline would drop it.
    """
    state: InstanceState[Dashboard] = sa_inspect(dashboard)
    if not state.persistent:
        return
    baseline: list[Slice] = (
        db.session.query(Slice)
        .join(dashboard_slices, dashboard_slices.c.slice_id == Slice.id)
        .filter(dashboard_slices.c.dashboard_id == dashboard.id)
        .all()
    )
    if state.attrs.slices.history.has_changes():
        logger.warning(
            "dashboard id=%s has unflushed chart-list changes; saving it with "
            "an archived chart may fail",
            dashboard.id,
        )
        return
    set_committed_value(dashboard, "slices", baseline)


def _rebind_cloned_chart_identity(new_slice: Slice) -> None:
    """Point a cloned chart's stored JSON at its own id.

    ``params`` and the ``query_context``'s embedded ``form_data`` carry the
    source chart's ``slice_id``; left as-is, the clone would resolve the
    source chart at read time (its cache timeout and guest-token access)
    instead of itself. Malformed stored JSON is left untouched rather than
    failing the whole dashboard copy for one chart's bad payload.
    """
    if new_slice.params:
        try:
            params = json.loads(new_slice.params)
        except (ValueError, TypeError):
            params = None
        if isinstance(params, dict) and "slice_id" in params:
            params["slice_id"] = new_slice.id
            new_slice.params = json.dumps(params)
    if new_slice.query_context:
        # Local import: the builder module pulls in the chart command
        # graph, which this DAO must not import at module load.
        from superset.commands.chart.query_context_builder import (
            bind_slice_id_to_stored_context,
        )

        new_slice.query_context = bind_slice_id_to_stored_context(
            new_slice.query_context, new_slice.id
        )


def _remap_annotation_container(
    container: dict[str, Any],
    old_to_new_slice_ids: dict[int, int],
    *,
    is_query_context: bool,
) -> bool:
    """Remap annotation source ids in one stored params/query-context dict."""
    changed = False
    layer_lists = (
        get_annotation_layer_lists(None, container)
        if is_query_context
        else get_annotation_layer_lists(container, None)
    )
    for layers in layer_lists:
        for layer in layers:
            if not isinstance(layer, dict):
                continue
            source_type = layer.get("sourceType")
            value = layer.get("value")
            if (
                isinstance(source_type, str)
                and source_type in ANNOTATION_SOURCE_TYPES_WITH_CHART_REFERENCE
                and isinstance(value, int)
                and not isinstance(value, bool)
                and value in old_to_new_slice_ids
            ):
                layer["value"] = old_to_new_slice_ids[value]
                changed = True
    return changed


def _remap_cloned_annotation_sources(
    clones: list[Slice], old_to_new_slice_ids: dict[int, int]
) -> None:
    """Point a cloned chart's annotation layers at the cloned sources.

    ``table``/``line`` annotation layers name their source chart by id in
    the host chart's stored JSON. When that source was cloned with the
    dashboard, the layer has to read from the clone: left pointing at the
    original, the copied dashboard's annotations change (or break) when
    the original chart is edited or deleted, which is exactly what
    duplicating the charts is meant to prevent. A source that was not
    cloned stays a shared reference, and layers that do not reference a
    chart are untouched. Malformed stored JSON is left as-is, matching
    ``_rebind_cloned_chart_identity``.
    """

    for new_slice in clones:
        for field in ("params", "query_context"):
            stored = getattr(new_slice, field)
            if not stored:
                continue
            try:
                parsed = json.loads(stored)
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, dict) and _remap_annotation_container(
                parsed,
                old_to_new_slice_ids,
                is_query_context=field == "query_context",
            ):
                setattr(new_slice, field, json.dumps(parsed))


class DashboardDAO(BaseDAO[Dashboard]):
    base_filter = DashboardAccessFilter
    # Column used by MCP tools for title-based identifier fallback, so a
    # slug-like identifier can resolve to a dashboard even when its slug
    # field is empty.
    title_column = "dashboard_title"

    @staticmethod
    def unreadable_new_chart_ids(
        charts: list[Slice], allowed_chart_ids: set[int]
    ) -> set[int]:
        """IDs of the *charts* that would be newly linked to a dashboard and
        that the caller cannot read; ids in *allowed_chart_ids* are accepted
        without a check. Shared by dashboard saves and version restores."""
        return _unreadable_new_chart_ids(charts, allowed_chart_ids)

    @classmethod
    def apply_column_operators(
        cls,
        query: Query,
        column_operators: list[ColumnOperator] | None = None,
    ) -> Query:
        """Override to handle editor and favorite filters via subqueries.

        - editor: filters dashboards by editor user ID via dashboard_editors M2M table
        - favorite: filters dashboards by whether the current user has favorited them
        """
        if not column_operators:
            return query

        remaining_operators: list[ColumnOperator] = []
        for c in column_operators:
            if not isinstance(c, ColumnOperator):
                c = ColumnOperator.model_validate(c)
            if c.col == "editor":
                from superset.subjects.models import dashboard_editors, Subject

                operator_enum = ColumnOperatorEnum(c.opr)
                subq = (
                    select(dashboard_editors.c.dashboard_id)
                    .join(
                        Subject.__table__,
                        Subject.__table__.c.id == dashboard_editors.c.subject_id,
                    )
                    .where(
                        Subject.__table__.c.type == 1,
                        operator_enum.apply(Subject.__table__.c.user_id, c.value),
                    )
                )
                query = query.filter(
                    Dashboard.id.in_(subq)  # type: ignore[attr-defined,unused-ignore]
                )
            elif c.col == "created_by_fk_or_editor":
                if c.opr != "eq":
                    raise ValueError(
                        f"created_by_fk_or_editor only supports 'eq'; got '{c.opr}'"
                    )
                from superset.subjects.models import dashboard_editors, Subject

                editor_subq = (
                    select(dashboard_editors.c.dashboard_id)
                    .join(
                        Subject.__table__,
                        Subject.__table__.c.id == dashboard_editors.c.subject_id,
                    )
                    .where(
                        Subject.__table__.c.type == 1,
                        Subject.__table__.c.user_id == c.value,
                    )
                )
                query = query.filter(
                    or_(
                        Dashboard.created_by_fk == c.value,  # type: ignore[attr-defined,unused-ignore]
                        Dashboard.id.in_(editor_subq),  # type: ignore[attr-defined,unused-ignore]
                    )
                )
            elif c.col == "favorite":
                user_id = get_user_id()
                fav_subq = select(FavStar.obj_id).where(
                    FavStar.class_name == FavStarClassName.DASHBOARD,
                    FavStar.user_id == user_id,
                )
                if c.value is True or c.value == 1:
                    query = query.filter(
                        Dashboard.id.in_(fav_subq)  # type: ignore[attr-defined,unused-ignore]
                    )
                else:
                    query = query.filter(
                        ~Dashboard.id.in_(fav_subq)  # type: ignore[attr-defined,unused-ignore]
                    )
            else:
                remaining_operators.append(c)

        if remaining_operators:
            query = super().apply_column_operators(query, remaining_operators)
        return query

    @classmethod
    def get_filterable_columns_and_operators(cls) -> dict[str, list[str]]:
        filterable = super().get_filterable_columns_and_operators()
        # Add custom fields for dashboards
        filterable.update(DASHBOARD_CUSTOM_FIELDS)
        return filterable

    @classmethod
    def get_by_id_or_slug(cls, id_or_slug: int | str) -> Dashboard:
        """Return an accessible dashboard, distinguishing missing from denied access."""
        if is_uuid(id_or_slug):
            # just get dashboard if it's uuid
            dashboard = Dashboard.get(id_or_slug)
            # This branch skips ``base_filter``, so an
            # ``EXTRA_ACCESS_QUERY_EXCLUSIONS`` entry -- which reaches the id
            # branch below through it -- would otherwise leave the same
            # dashboard absent by id and readable by uuid.
            if dashboard and is_excluded_by_extra_access("dashboards", dashboard.id):
                raise DashboardNotFoundError()
        else:
            query = (
                db.session.query(Dashboard)
                .filter(id_or_slug_filter(id_or_slug))
                .outerjoin(Dashboard.editors)
            )
            # Apply dashboard base filters
            query = cls.base_filter("id", SQLAInterface(Dashboard, db.session)).apply(
                query, None
            )
            dashboard = query.one_or_none()
            # A dashboard hidden by access filters is denied rather than missing,
            # unless an ``EXTRA_ACCESS_QUERY_EXCLUSIONS`` hook withholds it or the
            # caller is an embedded guest: those stay indistinguishable from
            # missing, so guest tokens cannot probe other dashboards by ID/slug.
            if dashboard is None:
                existing = Dashboard.get(id_or_slug)
                if (
                    existing is not None
                    and not security_manager.is_guest_user()
                    and not is_excluded_by_extra_access("dashboards", existing.id)
                ):
                    raise DashboardAccessDeniedError()
        if not dashboard:
            raise DashboardNotFoundError()

        # make sure we still have basic access check from security manager
        try:
            dashboard.raise_for_access()
        except SupersetSecurityException as ex:
            raise DashboardAccessDeniedError() from ex

        return dashboard

    @staticmethod
    def prefetch_chart_access(dashboard: Dashboard) -> None:
        """
        Load the editors and viewers of a dashboard's charts up front.

        The per-chart access check reads both on every slice, so without this
        they are two lazy loads per chart rather than two queries in total.
        """
        if security_manager.is_admin():
            # is_editor and is_viewer both answer True for an admin before they
            # read either relationship, so there is nothing to prefetch and the
            # access check stays at zero queries.
            return

        db.session.query(Slice).options(
            # The rows are already in the session, we only want the two
            # relationships, so don't re-fire the model's own eager loads.
            lazyload("*"),
            selectinload(Slice.editors),
            selectinload(Slice.viewers),
        ).filter(
            # Select the ids through the association table instead of binding
            # one parameter per chart -- a dashboard with enough charts would
            # otherwise run past SQLite's 999-variable floor.
            Slice.id.in_(
                select(dashboard_slices.c.slice_id).where(
                    dashboard_slices.c.dashboard_id == dashboard.id
                )
            )
        ).all()

    @staticmethod
    def prefetch_dataset_metadata(dashboard: Dashboard) -> list[SqlaTable]:
        """
        Load the columns, metrics and editors of a dashboard's datasets up front.

        The datasets payload reads all three on every member dataset, so without
        this they are three lazy loads per dataset rather than four queries in
        total.

        Hold the returned list until the payloads are built. The session's
        identity map is weak, and when the dashboard's charts are not loaded yet
        nothing else references these datasets, so they could be discarded along
        with the relationships loaded here.

        :param dashboard: The dashboard
        :returns: The dashboard's table-backed datasets
        """
        return (
            db.session.query(SqlaTable)
            .options(
                # SqlaTable has no eager relationships of its own; this keeps
                # the editors' joined user/role/group loads from firing, as the
                # payload reads only each editor's id, label and type.
                lazyload("*"),
                selectinload(SqlaTable.columns),
                selectinload(SqlaTable.metrics),
                selectinload(SqlaTable.editors),
            )
            .filter(
                # Select the ids through the association table instead of
                # binding one parameter per dataset, for the same reason as
                # prefetch_chart_access.
                SqlaTable.id.in_(  # type: ignore[attr-defined,unused-ignore]
                    select(Slice.datasource_id)
                    .join(dashboard_slices, dashboard_slices.c.slice_id == Slice.id)
                    .where(
                        dashboard_slices.c.dashboard_id == dashboard.id,
                        Slice.datasource_type == DatasourceType.TABLE,
                    )
                )
            )
            .all()
        )

    @staticmethod
    def validate_layout_chart_nodes(positions: dict[str, Any]) -> None:
        """Refuse *positions* if a ``CHART`` node has an unusable ``chartId``.

        ``set_dash_metadata`` runs the same check; this lets a command refuse
        the layout before any of its own side effects.
        """
        _reject_malformed_chart_nodes(positions)

    @staticmethod
    def get_datasets_for_dashboard(
        id_or_slug: str,
        *,
        can_access_datasource: Callable[[BaseDatasource | SemanticView], bool]
        | None = None,
    ) -> list[tuple[Any, dict[str, Any]]]:
        """Load datasets, sharing the endpoint's datasource authorization check."""
        dashboard = DashboardDAO.get_by_id_or_slug(id_or_slug)
        # Kept alive until the payloads are built, see prefetch_dataset_metadata.
        _datasets = DashboardDAO.prefetch_dataset_metadata(dashboard)
        return dashboard.datasets_trimmed_for_slices(
            can_access_datasource=can_access_datasource
        )

    @staticmethod
    def get_tabs_for_dashboard(id_or_slug: str) -> dict[str, Any]:
        dashboard = DashboardDAO.get_by_id_or_slug(id_or_slug)
        return dashboard.tabs

    @staticmethod
    def get_charts_for_dashboard(id_or_slug: str) -> list[Slice]:
        dashboard = DashboardDAO.get_by_id_or_slug(id_or_slug)
        # Materialise the chart collection before prefetching, and return this
        # same list. The prefetch loads editors/viewers onto these instances;
        # without a strong reference the weak identity map can discard them, so
        # a later read of dashboard.slices would reload the charts with those
        # relationships unloaded again and pay the per-chart queries we avoid.
        charts = dashboard.slices
        # The caller narrows each chart by access, which reads these.
        DashboardDAO.prefetch_chart_access(dashboard)
        return charts

    @staticmethod
    def get_dashboard_changed_on(id_or_slug_or_dashboard: str | Dashboard) -> datetime:
        """
        Get latest changed datetime for a dashboard.

        :param id_or_slug_or_dashboard: A dashboard or the ID or slug of the dashboard.
        :returns: The datetime the dashboard was last changed.
        """

        dashboard: Dashboard = (
            DashboardDAO.get_by_id_or_slug(id_or_slug_or_dashboard)
            if isinstance(id_or_slug_or_dashboard, str)
            else id_or_slug_or_dashboard
        )
        # drop microseconds in datetime to match with last_modified header
        return dashboard.changed_on.replace(microsecond=0)

    @staticmethod
    def get_dashboard_and_slices_changed_on(  # pylint: disable=invalid-name
        id_or_slug_or_dashboard: str | Dashboard,
    ) -> datetime:
        """
        Get latest changed datetime for a dashboard. The change could be a dashboard
        metadata change, or a change to one of its dependent slices.

        :param id_or_slug_or_dashboard: A dashboard or the ID or slug of the dashboard.
        :returns: The datetime the dashboard was last changed.
        """

        dashboard = (
            DashboardDAO.get_by_id_or_slug(id_or_slug_or_dashboard)
            if isinstance(id_or_slug_or_dashboard, str)
            else id_or_slug_or_dashboard
        )
        dashboard_changed_on = DashboardDAO.get_dashboard_changed_on(dashboard)
        slices = dashboard.slices
        slices_changed_on = max(
            [slc.changed_on for slc in slices]
            + ([datetime.fromtimestamp(0)] if len(slices) == 0 else [])
        )
        # drop microseconds in datetime to match with last_modified header
        return max(dashboard_changed_on, slices_changed_on).replace(microsecond=0)

    @staticmethod
    def get_dashboard_and_datasets_changed_on(  # pylint: disable=invalid-name
        id_or_slug_or_dashboard: str | Dashboard,
    ) -> datetime:
        """
        Get latest changed datetime for a dashboard. The change could be a dashboard
        metadata change, a change to one of its dependent datasets.

        :param id_or_slug_or_dashboard: A dashboard or the ID or slug of the dashboard.
        :returns: The datetime the dashboard was last changed.
        """

        dashboard = (
            DashboardDAO.get_by_id_or_slug(id_or_slug_or_dashboard)
            if isinstance(id_or_slug_or_dashboard, str)
            else id_or_slug_or_dashboard
        )
        dashboard_changed_on = DashboardDAO.get_dashboard_changed_on(dashboard)
        datasources = dashboard.datasources
        datasources_changed_on = max(
            [datasource.changed_on for datasource in datasources]
            + ([datetime.fromtimestamp(0)] if len(datasources) == 0 else [])
        )
        # drop microseconds in datetime to match with last_modified header
        return max(dashboard_changed_on, datasources_changed_on).replace(microsecond=0)

    @staticmethod
    def validate_slug_uniqueness(slug: str | None) -> bool:
        # The ``SoftDeleteMixin`` listener auto-appends ``deleted_at IS NULL``
        # to this query, so soft-deleted rows are correctly ignored on
        # PostgreSQL and MySQL 8.0+ where slug uniqueness is enforced by a
        # partial index (``ix_dashboards_active_slug``). On SQLite, MariaDB,
        # and MySQL <8.0 the database retains a full unique constraint on
        # ``slug``; a soft-deleted row will still block insertion of a new
        # row with the same slug at flush time, even though this check
        # passes. The fallback constraint is documented in UPDATING.md and
        # in the 9e1f3b8c4d2a migration.
        #
        # Use ``slug is None`` (not ``not slug``) so an empty-string slug still
        # runs the uniqueness check, matching ``validate_update_slug_uniqueness``
        # below — otherwise two active dashboards could both carry ``slug=""``
        # at the application layer (colliding only at flush via the partial index).
        if slug is None:
            return True
        dashboard_query = db.session.query(Dashboard).filter(Dashboard.slug == slug)
        return not db.session.query(dashboard_query.exists()).scalar()

    @staticmethod
    def validate_update_slug_uniqueness(dashboard_id: int, slug: str | None) -> bool:
        # See ``validate_slug_uniqueness`` for the same dialect-gap note:
        # the partial-index dialects (Postgres / MySQL 8.0+) match this
        # application-level check; the full-constraint dialects can still
        # surface an IntegrityError when the colliding row is soft-deleted.
        if slug is not None:
            dashboard_query = db.session.query(Dashboard).filter(
                Dashboard.slug == slug, Dashboard.id != dashboard_id
            )
            return not db.session.query(dashboard_query.exists()).scalar()
        return True

    @staticmethod
    def validate_native_filter_targets(
        dashboard: Dashboard, configuration: Any
    ) -> None:
        """Refuse *configuration* if it newly targets a datasource the caller
        cannot read.

        ``set_dash_metadata`` runs the same check; this lets a command refuse
        the filters before any of its own side effects.

        Stored metadata that is malformed JSON or not an object holds no
        previous targets, so every target in *configuration* is validated.
        """
        metadata: object
        try:
            metadata = dashboard.params_dict
        except json.JSONDecodeError:
            metadata = None
        _raise_for_unreadable_new_filter_targets(
            configuration,
            metadata.get("native_filter_configuration")
            if isinstance(metadata, dict)
            else None,
        )

    @staticmethod
    def lock_metadata(dashboard: Dashboard) -> None:
        """Lock a saved dashboard and refresh the state used by metadata merges.

        A Core no-op UPDATE also acquires a write lock on SQLite. Pin audit
        defaults so taking the lock creates neither an edit nor a version.
        Pending values belong to this transaction (including copy/create
        seeding and repeated merges) and must not be discarded by refresh.
        See docs/decisions/dashboard-metadata-merge-locking.md for the invariant.
        """
        state: InstanceState[Dashboard] | None = sa_inspect(dashboard, raiseerr=False)
        if state is None or not state.persistent:
            return
        table: Table = Dashboard.__table__
        values: dict[Any, Any] = {
            column: column for column in table.c if column.onupdate is not None
        }
        values[table.c.json_metadata] = table.c.json_metadata
        with db.session.no_autoflush:
            result: CursorResult = cast(
                CursorResult,
                db.session.execute(
                    table.update()
                    .where(
                        table.c.uuid == dashboard.uuid,
                        table.c.deleted_at.is_(None),
                        table.c.id == dashboard.id,
                    )
                    .values(values)
                ),
            )
            if result.rowcount != 1:
                raise DashboardNotFoundError()
            refresh: list[str] = [
                name
                for name in ("json_metadata", "changed_on", "is_managed_externally")
                if not state.attrs[name].history.has_changes()
            ]
            if refresh:
                # A locking read sees committed state under MySQL REPEATABLE READ.
                db.session.refresh(
                    dashboard,
                    attribute_names=refresh,
                    with_for_update={"key_share": True},
                )

    @staticmethod
    def set_dash_metadata(  # noqa: C901
        dashboard: Dashboard,
        data: dict[Any, Any],
        old_to_new_slice_ids: dict[int, int] | None = None,
        allowed_chart_ids: set[int] | None = None,
    ) -> None:
        """Merge *data* into *dashboard*'s metadata, rebuilding its chart
        membership from ``data["positions"]`` when present.

        A chart the layout adds is linked only if the caller can read it, it
        is already a member, or it is in *allowed_chart_ids*. A copy passes
        only the charts it cloned, so a copy that does not duplicate charts
        passes none; ``copy_dashboard`` refuses a source chart the caller
        cannot read before this call. Any other chart's tile becomes the
        missing-chart placeholder.
        """
        DashboardDAO.lock_metadata(dashboard)
        new_filter_scopes = {}
        md = dashboard.params_dict

        # Merge every incoming metadata key that isn't given dedicated
        # handling below straight through (e.g. show_chart_timestamps,
        # stagger_refresh, timed_refresh_immune_slices). Without this, only
        # the fixed subset of keys this function special-cases would ever
        # reach ``dashboard.json_metadata`` -- any other field edited via
        # the Advanced JSON editor would silently revert to its stored
        # value on save (sadpandajoe, #42142).
        if "native_filter_configuration" in data:
            _raise_for_unreadable_new_filter_targets(
                data["native_filter_configuration"],
                md.get("native_filter_configuration"),
            )
        md.update(
            {k: v for k, v in data.items() if k not in _SET_DASH_METADATA_SPECIAL_KEYS}
        )

        if (positions := data.get("positions")) is not None:
            # A CHART node with a non-null malformed ``chartId`` is not merely
            # "ignored" here: the membership rebuild below is wholesale, so
            # skipping the node would silently detach the chart it references.
            # Fail closed with a clear 422 instead (the pre-reconcile code
            # failed the save too, but with a 500 from the bad ``IN`` value).
            _reject_malformed_chart_nodes(positions)
            # find slices in the position data
            chart_id: int | None
            slice_ids = [
                chart_id
                for value in positions.values()
                if (chart_id := _layout_chart_id(value)) is not None
            ]

            # Bypass the soft-delete visibility filter when resolving the
            # incoming chart ids: a dashboard's ``position_json`` may still
            # reference a chart that is currently soft-deleted, and this
            # assignment REBUILDS ``dashboard.slices`` wholesale. With the
            # filter active, the hidden member would be silently dropped —
            # deleting its ``dashboard_slices`` junction row (breaking the
            # documented restore-reattach contract) and writing
            # ``uuid: None`` into its position slot via ``uuid_map`` below.
            #
            # The bypass must also cover the ASSIGNMENT: assigning to
            # ``dashboard.slices`` makes the unit of work diff the new
            # collection against the existing one. A baseline missing the
            # trashed member makes the diff treat it as net-new and INSERT a
            # ``dashboard_slices`` row that still exists (soft delete never
            # removes junction rows), an IntegrityError on the composite
            # primary key on every save of a dashboard containing a trashed
            # chart. Lazy-loading the baseline inside the bypass is not
            # enough: a dashboard loaded through a query carries the
            # visibility filter into its own lazy loads. Read the baseline
            # from the association table instead and install it as the
            # committed state.
            with skip_visibility_filter(db.session, Slice):
                current_slices = (
                    db.session.query(Slice).filter(Slice.id.in_(slice_ids)).all()
                )
                _install_membership_baseline(dashboard)
                # The rows stored before this save: the baseline install writes
                # nothing, and this Core select does not autoflush.
                member_ids: set[int] = _member_chart_ids(dashboard.id)
                # A chart the caller cannot read is left unlinked, and the
                # repair below turns its tile into the missing-chart
                # placeholder exactly as for a chart that does not exist, so
                # the save does not reveal that the chart exists.
                unreadable_ids: set[int] = _unreadable_new_chart_ids(
                    current_slices, member_ids | (allowed_chart_ids or set())
                )
                current_slices = [
                    chart for chart in current_slices if chart.id not in unreadable_ids
                ]
                # Preserve archived membership even when no layout slot represents it.
                layout_ids: set[int] = {chart.id for chart in current_slices}
                kept_archived: list[Slice] = [
                    chart
                    for chart in dashboard.slices
                    if chart.deleted_at is not None
                    and chart.id not in layout_ids
                    and chart.id in member_ids
                ]
                dashboard.slices = current_slices + kept_archived

            # add UUID to positions
            uuid_map = {slice.id: str(slice.uuid) for slice in current_slices}
            # Repair layout nodes referencing a chart that no longer resolves
            # to any Slice row (hard-deleted / never existed). ``uuid_map`` is
            # built from ``current_slices``, resolved above with the soft-delete
            # filter bypassed, so a soft-deleted member stays valid and is
            # preserved; only genuinely-absent references become placeholders.
            # Done before the loop below so a repaired (now MARKDOWN) node is
            # skipped there instead of getting ``meta.uuid = None``.
            _repair_dangling_chart_nodes(positions, set(uuid_map), dashboard.id)
            for obj in positions.values():
                if (chart_id := _layout_chart_id(obj)) is not None:
                    obj["meta"]["uuid"] = uuid_map.get(chart_id)

            # remove leading and trailing white spaces in the dumped json
            dashboard.position_json = json.dumps(
                positions, indent=None, separators=(",", ":"), sort_keys=True
            )

            if "filter_scopes" in data:
                # replace filter_id and immune ids from old slice id to new slice id:
                # and remove slice ids that are not in dash anymore
                slc_id_dict: dict[int, int] = {}
                if old_to_new_slice_ids:
                    slc_id_dict = {
                        old: new
                        for old, new in old_to_new_slice_ids.items()
                        if new in slice_ids
                    }
                else:
                    slc_id_dict = {sid: sid for sid in slice_ids}
                new_filter_scopes = copy_filter_scopes(
                    old_to_new_slc_id_dict=slc_id_dict,
                    old_filter_scopes=json.loads(data["filter_scopes"] or "{}")
                    if isinstance(data["filter_scopes"], str)
                    else data["filter_scopes"],
                )

            try:
                default_filters_data = json.loads(data.get("default_filters", "{}"))
            except (json.JSONDecodeError, TypeError):
                default_filters_data = {}
            if not isinstance(default_filters_data, dict):
                default_filters_data = {}
            # ``default_filters`` is keyed by chart id. On a copy that
            # duplicates charts the incoming keys still name the source
            # charts while ``slice_ids`` holds the clones, so remap each
            # key before pruning -- filtering source ids against clone
            # ids empties the mapping (or, when a source id happens to
            # equal a clone id, attaches a filter to the wrong chart).
            # A key with no clone was left out of the copy and is dropped,
            # as is a malformed key, rather than failing the save.
            applicable_filters: dict[str, Any] = {}
            for key, value in default_filters_data.items():
                try:
                    chart_id = int(key)
                except (TypeError, ValueError):
                    continue
                if old_to_new_slice_ids:
                    if chart_id not in old_to_new_slice_ids:
                        continue
                    chart_id = old_to_new_slice_ids[chart_id]
                if chart_id in slice_ids:
                    applicable_filters[str(chart_id)] = value
            md["default_filters"] = json.dumps(applicable_filters)

            # positions have its own column, no need to store it in metadata
            md.pop("positions", None)

        if new_filter_scopes:
            md["filter_scopes"] = new_filter_scopes
        else:
            md.pop("filter_scopes", None)

        md.setdefault("timed_refresh_immune_slices", [])

        if data.get("color_namespace") is None:
            md.pop("color_namespace", None)
        else:
            md["color_namespace"] = data.get("color_namespace")

        # Only overwrite these metadata fields when the caller explicitly sends
        # them. Previously each used ``data.get(key, default)``, which reset a
        # value to its default whenever it was absent from the payload -- e.g. a
        # ``refresh_frequency`` set directly in the Advanced JSON editor got
        # wiped on save. ``setdefault`` still seeds a default for brand-new
        # dashboards that have never had the key, keeping the shape stable
        # without clobbering existing values (#42116).
        metadata_defaults: dict[str, Any] = {
            "expanded_slices": {},
            "expand_all_slices": False,
            "refresh_frequency": 0,
            "color_scheme": "",
            "label_colors": {},
            "cross_filters_enabled": True,
        }
        for key, default_value in metadata_defaults.items():
            if key in data:
                md[key] = data[key]
            else:
                md.setdefault(key, default_value)

        # These are derived from ``color_scheme``/``label_colors`` on the
        # frontend (see ``applyDashboardLabelsColorOnLoad``) and are always
        # omitted from the Properties modal's payload, so they must keep
        # resetting to their default when absent rather than being preserved
        # -- otherwise a color scheme change made through that modal leaves
        # stale label-to-color mappings in place instead of triggering
        # recomputation on next load.
        md["shared_label_colors"] = data.get("shared_label_colors", [])
        md["map_label_colors"] = data.get("map_label_colors", {})
        md["color_scheme_domain"] = data.get("color_scheme_domain", [])

        if old_to_new_slice_ids:
            DashboardDAO._remap_filter_scopes(md, old_to_new_slice_ids)

        dashboard.json_metadata = json.dumps(md)

    @staticmethod
    def favorited_ids(dashboards: list[Dashboard]) -> list[FavStar]:
        ids = [dash.id for dash in dashboards]
        return [
            star.obj_id
            for star in db.session.query(FavStar.obj_id)
            .filter(
                FavStar.class_name == FavStarClassName.DASHBOARD,
                FavStar.obj_id.in_(ids),
                FavStar.user_id == get_user_id(),
            )
            .all()
        ]

    @staticmethod
    def _remap_slice_id_list(
        slice_ids: list[Any],
        old_to_new_slice_ids: dict[int, int],
    ) -> list[Any]:
        remapped: list[Any] = []
        for cid in slice_ids:
            try:
                int_id = int(cid)
                remapped.append(old_to_new_slice_ids.get(int_id, cid))
            except (ValueError, TypeError):
                remapped.append(cid)
        return remapped

    @staticmethod
    def _remap_filter_scope(
        container: dict[str, Any] | Any,
        old_to_new_slice_ids: dict[int, int],
    ) -> None:
        """Remap scope.excluded, selectedLayers, chartsInScope and chartId."""
        if not isinstance(container, dict):
            return

        if container.get("type") in ("DIVIDER", "CHART_CUSTOMIZATION_DIVIDER") or str(
            container.get("id", "")
        ).startswith(
            ("NATIVE_FILTER_DIVIDER", "DIVIDER", "CHART_CUSTOMIZATION_DIVIDER")
        ):
            return

        scope = container.get("scope")
        if isinstance(scope, dict):
            if isinstance(scope.get("excluded"), list):
                scope["excluded"] = DashboardDAO._remap_slice_id_list(
                    scope["excluded"], old_to_new_slice_ids
                )
            # ``_copy_chart_metadata`` prunes the keys of charts left out of the copy.
            remap_selected_layers(
                container, old_to_new_slice_ids, keep_unknown=True, any_suffix=True
            )

        if isinstance(container.get("chartsInScope"), list):
            container["chartsInScope"] = DashboardDAO._remap_slice_id_list(
                container["chartsInScope"], old_to_new_slice_ids
            )

        if (raw_chart_id := container.get("chartId")) is not None and not isinstance(
            raw_chart_id, bool
        ):
            try:
                int_chart_id = int(raw_chart_id)
                container["chartId"] = old_to_new_slice_ids.get(
                    int_chart_id, raw_chart_id
                )
            except (ValueError, TypeError):
                pass

    @classmethod
    def _remap_chart_configuration(
        cls,
        chart_configuration: dict[str, Any],
        old_to_new_slice_ids: dict[int, int],
    ) -> dict[str, Any]:
        new_chart_configuration: dict[str, Any] = {}
        for old_key, chart_config in chart_configuration.items():
            try:
                int_key = int(old_key)
                new_key = str(old_to_new_slice_ids.get(int_key, int_key))
            except (ValueError, TypeError):
                new_key = str(old_key)

            if isinstance(chart_config, dict):
                if isinstance(chart_config.get("id"), int):
                    chart_config["id"] = old_to_new_slice_ids.get(
                        chart_config["id"], chart_config["id"]
                    )
                cls._remap_filter_scope(
                    chart_config.get("crossFilters"), old_to_new_slice_ids
                )
            new_chart_configuration[new_key] = chart_config
        return new_chart_configuration

    @classmethod
    def _remap_filter_scopes(
        cls,
        metadata: dict[str, Any],
        old_to_new_slice_ids: dict[int, int],
    ) -> None:
        """Remap filter scopes and cross-filter references in dashboard metadata."""
        if not isinstance(metadata, dict) or not old_to_new_slice_ids:
            return

        for key in ("native_filter_configuration", "chart_customization_config"):
            if isinstance(metadata.get(key), list):
                for item in metadata[key]:
                    cls._remap_filter_scope(item, old_to_new_slice_ids)

        if isinstance(metadata.get("global_chart_configuration"), dict):
            cls._remap_filter_scope(
                metadata["global_chart_configuration"], old_to_new_slice_ids
            )

        if isinstance(metadata.get("chart_configuration"), dict):
            metadata["chart_configuration"] = cls._remap_chart_configuration(
                metadata["chart_configuration"], old_to_new_slice_ids
            )

    @classmethod
    def copy_dashboard(
        cls, original_dash: Dashboard, data: dict[str, Any]
    ) -> Dashboard:
        if not security_manager.is_editor(original_dash):
            raise DashboardForbiddenError()
        metadata = json.loads(data["json_metadata"])
        _raise_for_unreadable_copy_content(original_dash, data, metadata)

        dash = Dashboard()
        # The copied dashboard and every chart cloned below share one creator,
        # so both lookups are resolved here rather than inside the loop, where
        # they would cost two extra queries for each chart in the dashboard.
        creator_editors: list[Any] = []
        creator_viewers: list[Any] = []
        if getattr(g, "user", None):
            from superset.subjects.utils import (
                get_default_viewers_for_new_asset,
                get_user_subject,
            )

            user_subject = get_user_subject(g.user.id)
            creator_editors = [user_subject] if user_subject else []
            creator_viewers = get_default_viewers_for_new_asset(g.user.id)
        dash.editors = creator_editors
        dash.viewers = creator_viewers
        dash.dashboard_title = data["dashboard_title"]
        dash.css = data.get("css")
        # A version fork must not mix in the source's live values.
        if not data.get("replace_metadata", False):
            dash.description = data.get("description", original_dash.description)
            dash.theme_id = data.get("theme_id", original_dash.theme_id)

        old_to_new_slice_ids: dict[int, int] = {}
        if data.get("duplicate_slices"):
            # Copy-with-charts deliberately does not share archived originals.
            # Query their IDs independently of the relationship's load state:
            # a fresh collection hides them; an already-loaded one may not.
            with skip_visibility_filter(db.session, Slice):
                archived_ids: set[int] = set(
                    db.session.scalars(
                        select(Slice.id)
                        .join(Slice.dashboards)
                        .where(
                            Dashboard.id == original_dash.id,
                            Slice.deleted_at.is_not(None),
                        )
                    )
                )
            _replace_archived_copy_slots(metadata.get("positions"), archived_ids)
            # Reconcile before cloning (reviewer finding in #44028):
            # a chart hard-deleted while a member has no clone, so remapping
            # its layout ID would write None and fail strict save validation.
            # The old IDs still identify the original rows here, and no clone
            # IDs exist to confuse the existence lookup. Repairing first uses
            # the raw-layout markdown placeholder while preserving geometry;
            # the remap below skips that slot because it has no chartId. A chart
            # outside the source that the caller cannot read gets the same
            # placeholder, so the copy does not reveal that the chart exists.
            reconcile_position_json(
                metadata.get("positions"), original_dash.id, hide_unreadable=True
            )
            chart_id: int | None
            layout_chart_ids: set[int] = {
                chart_id
                for node in metadata["positions"].values()
                if (chart_id := _layout_chart_id(node)) is not None
            }
            sources: list[Slice] = [
                slc
                for slc in original_dash.slices
                if slc.id not in archived_ids and slc.id in layout_chart_ids
            ]
            _raise_for_unreadable_copy_charts(sources)
            # Duplicating slices as well, mapping old ids to new ones
            clones: list[Slice] = []
            for slc in sources:
                new_slice = slc.clone()
                # ``Slice.clone()`` carries over no subjects, so both
                # collections start empty on the new chart.
                new_slice.editors = list(creator_editors)
                new_slice.viewers = list(creator_viewers)
                db.session.add(new_slice)
                db.session.flush()
                _rebind_cloned_chart_identity(new_slice)
                new_slice.dashboards.append(dash)
                old_to_new_slice_ids[slc.id] = new_slice.id
                clones.append(new_slice)

            # Annotation layers reference other charts by id, and a host
            # chart can be cloned before its annotation source is, so the
            # remap runs only once every clone id is known.
            _remap_cloned_annotation_sources(clones, old_to_new_slice_ids)
            # update chartId of layout entities
            slot: str
            value: Any
            for slot, value in metadata["positions"].items():
                old_id: int | None = _layout_chart_id(value)
                if old_id is not None:
                    new_id: int | None = old_to_new_slice_ids.get(old_id)
                    if new_id is None:
                        raise DashboardLayoutInvalidError(
                            exceptions=[
                                ValidationError(
                                    f"Cannot copy CHART slot {slot}: its chart is "
                                    "outside the dashboard's membership.",
                                    field_name="json_metadata",
                                )
                            ]
                        )
                    value["meta"]["chartId"] = new_id
        elif metadata.get("positions") is None:
            # With a layout, set_dash_metadata links exactly the layout's charts.
            # Linking the source's charts first and then dropping some makes the
            # flush delete dashboard_slices rows that were never inserted.
            dash.slices = original_dash.slices

        # Version forks opt into complete metadata to avoid inheriting settings
        # absent from the selected version. Other copies keep source seeding.
        dash.params = (
            "{}" if data.get("replace_metadata", False) else original_dash.params
        )
        cls.set_dash_metadata(
            dash,
            metadata,
            old_to_new_slice_ids,
            # Clones are new charts the caller edits, whose sources were checked
            # above, as were a layout copy's source charts.
            allowed_chart_ids=set(old_to_new_slice_ids.values()),
        )
        copied_ids: set[int] = {chart.id for chart in dash.slices}
        chart_id_map: dict[int, int] = (
            {old: new for old, new in old_to_new_slice_ids.items() if new in copied_ids}
            if data.get("duplicate_slices")
            else {chart_id: chart_id for chart_id in copied_ids}
        )
        dash.json_metadata = json.dumps(
            _copy_limits(_copy_chart_metadata(dash.params_dict, chart_id_map), metadata)
        )
        db.session.add(dash)
        # Flush so the returned dashboard always has a real, persisted
        # identity (dash.id populated) regardless of what the caller does
        # next. Without this, whether `dash` ends up with a usable id was an
        # accident of whatever query the caller happened to run afterward
        # (autoflush would catch it) - the duplicate_slices=True path leaked
        # this: it flushes internally per-cloned-slice already, and simple
        # test/caller code that queries the DB again incidentally
        # autoflushes too, masking that the plain-copy path never did.
        db.session.flush()
        return dash

    @classmethod
    def get_native_filter_configuration(
        cls, id: str
    ) -> dict[str, list[dict[str, Any]]]:
        dashboard = cls.get_by_id_or_slug(id)
        metadata = derive_metadata_scopes(
            dashboard, json.loads(dashboard.json_metadata or "{}")
        )
        native_filter_configuration = metadata.get("native_filter_configuration") or []

        tab_filters = defaultdict(list)
        for filter in native_filter_configuration:
            if tabs_in_scope := filter.get("tabsInScope", []):
                for tab_key in tabs_in_scope:
                    tab_filters[tab_key].append(filter)
            tab_filters["all"].append(filter)

        return tab_filters

    @classmethod
    def update_native_filters_config(
        cls,
        dashboard: Dashboard | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if not dashboard:
            raise DashboardUpdateFailedError("Dashboard not found")

        if attributes:
            try:
                _parsed = json.loads(dashboard.json_metadata or "{}")
            except (json.JSONDecodeError, TypeError):
                _parsed = {}
            metadata = _parsed if isinstance(_parsed, dict) else {}
            native_filter_configuration = (
                metadata.get("native_filter_configuration") or []
            )
            reordered_filter_ids: list[int] = attributes.get("reordered", [])
            deleted_ids = set(attributes.get("deleted", []))
            modified_map = {f.get("id"): f for f in attributes.get("modified", [])}
            updated_configuration = []

            # Modify / Delete existing filters
            for conf in native_filter_configuration:
                conf_id = conf.get("id")
                if conf_id in deleted_ids:
                    continue
                updated_configuration.append(modified_map.get(conf_id, conf))

            # Append new filters
            for new_filter in attributes.get("modified", []):
                new_filter_id = new_filter.get("id")
                if new_filter_id not in [f.get("id") for f in updated_configuration]:
                    updated_configuration.append(new_filter)

                    if (
                        reordered_filter_ids
                        and new_filter_id not in reordered_filter_ids
                    ):
                        reordered_filter_ids.append(new_filter_id)

            # Reorder filters
            if reordered_filter_ids:
                filter_map = {
                    filter_config["id"]: filter_config
                    for filter_config in updated_configuration
                }

                updated_configuration = [
                    filter_map[filter_id]
                    for filter_id in reordered_filter_ids
                    if filter_id in filter_map
                ]

            _raise_for_unreadable_new_filter_targets(
                updated_configuration, native_filter_configuration
            )
            metadata["native_filter_configuration"] = updated_configuration
            dashboard.json_metadata = json.dumps(metadata)

            # The client rebuilds its in-scope state from this response, so hand
            # back derived scopes rather than the stored caches, which are stale
            # for every filter the caller did not touch.
            updated_configuration = derive_metadata_scopes(dashboard, metadata)[
                "native_filter_configuration"
            ]

        return updated_configuration

    @classmethod
    def update_chart_customizations_config(
        cls,
        dashboard: Dashboard,
        attributes: dict[str, Any],
    ) -> list[dict[str, Any]]:
        metadata = json.loads(dashboard.json_metadata or "{}")
        updated_configuration = []

        if attributes:
            chart_customization_config = metadata.get("chart_customization_config", [])
            reordered_customization_ids: list[str] = attributes.get("reordered", [])

            for conf in chart_customization_config:
                deleted_customization = next(
                    (c for c in attributes.get("deleted", []) if c == conf.get("id")),
                    None,
                )
                if deleted_customization:
                    continue

                modified_customization = next(
                    (
                        c
                        for c in attributes.get("modified", [])
                        if c.get("id") == conf.get("id")
                    ),
                    None,
                )
                if modified_customization:
                    updated_configuration.append(modified_customization)
                else:
                    updated_configuration.append(conf)

            for new_customization in attributes.get("modified", []):
                new_customization_id = new_customization.get("id")
                if new_customization_id not in [
                    c.get("id") for c in updated_configuration
                ]:
                    updated_configuration.append(new_customization)

                    if (
                        reordered_customization_ids
                        and new_customization_id not in reordered_customization_ids
                    ):
                        reordered_customization_ids.append(new_customization_id)

            if reordered_customization_ids:
                customization_map = {
                    customization_config["id"]: customization_config
                    for customization_config in updated_configuration
                }

                updated_configuration = [
                    customization_map[customization_id]
                    for customization_id in reordered_customization_ids
                    if customization_id in customization_map
                ]

            metadata["chart_customization_config"] = updated_configuration
            dashboard.json_metadata = json.dumps(metadata)

        return updated_configuration

    @classmethod
    def update_colors_config(
        cls, dashboard: Dashboard, attributes: dict[str, Any]
    ) -> None:
        """Merge color keys while retaining the row lock until the caller commits."""
        cls.lock_metadata(dashboard)
        cls.merge_colors_config(dashboard, attributes)

    @staticmethod
    def merge_colors_config(dashboard: Dashboard, attributes: dict[str, Any]) -> None:
        """Merge color keys after the caller has locked and validated the dashboard."""
        metadata: dict[str, Any] = json.loads(dashboard.json_metadata or "{}")

        for key in [
            "color_scheme_domain",
            "color_scheme",
            "shared_label_colors",
            "map_label_colors",
            "label_colors",
        ]:
            if key in attributes:
                metadata[key] = attributes[key]

        dashboard.json_metadata = json.dumps(metadata)

    @staticmethod
    def update_time_range_limits(
        dashboard: Dashboard, policy: dict[str, Any] | None
    ) -> None:
        metadata = dashboard.params_dict
        if not isinstance(metadata, dict):
            metadata = {}
        if policy is None:
            metadata.pop(TIME_RANGE_LIMITS_KEY, None)
        else:
            metadata[TIME_RANGE_LIMITS_KEY] = policy
        dashboard.json_metadata = json.dumps(metadata)

    @staticmethod
    def add_favorite(dashboard: Dashboard) -> None:
        """
        Mark the dashboard as a favorite of the current user.

        The unique constraint on ``(user_id, class_name, obj_id)`` decides
        whether the dashboard is already a favorite, so concurrent requests cannot
        add a duplicate. The insert runs in a SAVEPOINT, so a duplicate only
        rolls back the savepoint and leaves the session usable.

        Without a user id there is nothing to attach the favorite to, and the
        constraint cannot catch duplicates (NULLs never collide), so nothing
        is stored.
        """
        if (user_id := get_user_id()) is None:
            return
        # Flush unrelated pending changes outside the SAVEPOINT so the
        # ``except IntegrityError`` below only sees this favorite's own insert.
        db.session.flush()
        try:
            with db.session.begin_nested():
                db.session.add(
                    FavStar(
                        class_name=FavStarClassName.DASHBOARD,
                        obj_id=dashboard.id,
                        user_id=user_id,
                        dttm=datetime.now(),
                    )
                )
        except IntegrityError:
            # Already a favorite.
            pass

    @staticmethod
    def remove_favorite(dashboard: Dashboard) -> None:
        # Delete every matching row instead of expecting exactly one, so
        # duplicate rows left from before the unique constraint cannot make
        # this raise.
        db.session.query(FavStar).filter(
            FavStar.class_name == FavStarClassName.DASHBOARD,
            FavStar.obj_id == dashboard.id,
            FavStar.user_id == get_user_id(),
        ).delete(synchronize_session="fetch")


class EmbeddedDashboardDAO(BaseDAO[EmbeddedDashboard]):
    # There isn't really a regular scenario where we would rather get Embedded by id
    id_column_name = "uuid"

    @staticmethod
    def upsert_for_dashboard(
        dashboard: Dashboard, allowed_domains: list[str]
    ) -> EmbeddedDashboard:
        """
        Sets up a dashboard to be embeddable.
        Upsert is used to preserve the embedded_dashboard uuid across updates.

        This does not use ``BaseDAO.upsert``: the config is found through
        ``dashboard.embedded`` rather than by a row lookup, and it is saved by the
        dashboard's cascade, so it also works for a dashboard that is not in the
        session yet.
        """
        embedded: EmbeddedDashboard = (
            dashboard.embedded[0] if dashboard.embedded else EmbeddedDashboard()
        )
        embedded.allow_domain_list = ",".join(allowed_domains)
        dashboard.embedded = [embedded]
        return embedded

    @classmethod
    def create(
        cls,
        item: EmbeddedDashboardDAO | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> Any:
        """
        Use EmbeddedDashboardDAO.upsert_for_dashboard() instead.
        At least, until we are ok with more than one embedded item per dashboard.
        """
        raise NotImplementedError(
            "Use EmbeddedDashboardDAO.upsert_for_dashboard() instead."
        )
