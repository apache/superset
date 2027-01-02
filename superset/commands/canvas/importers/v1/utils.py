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
"""Import one canvas or saved widget from an export bundle config.

Identity is the UUID: re-importing a bundle updates the canvas it came
from instead of duplicating it. Sharing is not imported -- a new canvas or
widget belongs to the importer, and an overwrite keeps the sharing already
stored -- matching how dashboard and theme imports treat editors.
"""

from __future__ import annotations

import copy
from typing import Any
from uuid import UUID

from flask import current_app
from marshmallow import ValidationError

from superset import db, security_manager
from superset.canvas.definition.ops import (
    newly_unreadable,
    unsupported_bindings,
    with_selection_versions,
)
from superset.canvas.definition.registry import get_widget_resolver, get_widget_types
from superset.canvas.definition.schemas import canonical_widget_id
from superset.canvas.definition.validation import (
    DefinitionValidationError,
    normalize_definition,
)
from superset.canvas.definition.versions import (
    check_definition_version,
    DefinitionVersionError,
)
from superset.commands.canvas.exceptions import CanvasImportError
from superset.commands.canvas.export import placed_widget_uuids
from superset.commands.canvas.references import (
    REFERENCE_KEYS,
    reference_mappings,
    rewrite_uuids_to_ids,
    UUID_KEYS,
)
from superset.commands.utils import populate_subjects
from superset.commands.widget.utils import validate_props
from superset.connectors.sqla.models import SqlaTable
from superset.daos.canvas import CanvasDAO
from superset.daos.widget import WidgetDAO
from superset.models.canvas import Canvas
from superset.models.core import Theme
from superset.models.slice import Slice
from superset.semantic_layers.models import SemanticView
from superset.utils import json
from superset.utils.core import get_user
from superset.widgets.format_validation import control_value_errors
from superset.widgets.models import Widget

_MODELS_BY_KIND: dict[str, Any] = {
    "chart": Slice,
    "dataset": SqlaTable,
    "semantic_view": SemanticView,
}


def _ids_by_kind(value: Any, *, definition: bool = False) -> dict[str, dict[str, int]]:
    """Local id of every asset ``value`` references by UUID, by kind."""
    wanted: dict[str, set[str]] = {kind: set() for kind in _MODELS_BY_KIND}
    for mapping in reference_mappings(value, definition=definition):
        for uuid_key, (_, kind) in UUID_KEYS.items():
            if mapping.get(uuid_key) is not None:
                # A malformed UUID names nothing here; it stays a
                # placeholder instead of failing the lookup (and with
                # it the whole import), as in ``_existing_widget_ids``.
                try:
                    wanted[kind].add(str(UUID(str(mapping[uuid_key]))))
                except ValueError:
                    continue
    ids: dict[str, dict[str, int]] = {}
    for kind, model in _MODELS_BY_KIND.items():
        ids[kind] = (
            {
                str(uuid): row_id
                for row_id, uuid in db.session.query(model.id, model.uuid)
                .filter(model.uuid.in_(wanted[kind]))
                .all()
            }
            if wanted[kind]
            else {}
        )
    return ids


def _existing_widget_ids(widget_ids: list[str]) -> set[str]:
    """Canonical ids of ``widget_ids`` that exist here, readable or not."""
    uuids: list[UUID] = []
    for widget_id in widget_ids:
        try:
            uuids.append(UUID(widget_id))
        except ValueError:
            continue
    if not uuids:
        return set()
    return {
        str(uuid)
        for (uuid,) in db.session.query(Widget.uuid)
        .filter(Widget.__table__.c.uuid.in_(uuids))
        .all()
    }


def _resolve_references(
    value: Any,
    owner: str,
    warnings: list[str] | None = None,
    *,
    definition: bool = False,
) -> list[str]:
    """Rewrite UUID references in ``value`` to local ids.

    References that cannot be resolved become placeholders (see
    ``superset.commands.canvas.references``) and are appended to
    ``warnings`` when given; the unresolved warnings are also returned,
    so the caller can leave placeholder props exactly as stored.
    """
    unresolved = rewrite_uuids_to_ids(
        value, _ids_by_kind(value, definition=definition), definition=definition
    )
    if warnings is not None:
        warnings.extend(f"{owner}: {warning}" for warning in sorted(set(unresolved)))
    return unresolved


def _has_reference_key(props: Any, keys: Any, *, count_null: bool = True) -> bool:
    # A null UUID key is the placeholder marker for a reference export
    # could not rewrite, so it counts; a null numeric id names no
    # asset at all (a serializer writes the unset source that way),
    # so the numeric-id check passes ``count_null=False`` -- counting
    # it would mark a sourceless binding as a placeholder and excuse
    # the props check that refuses it.
    return any(
        key in mapping and (count_null or mapping.get(key) is not None)
        for mapping in reference_mappings(props)
        for key in keys
    )


# Props keys naming a chart/dataset/semantic view, by local id or by UUID,
# and the asset kind each key references.
_REFERENCE_PROP_KINDS: dict[str, str] = {
    **{key: kind for key, (_, kind) in REFERENCE_KEYS.items()},
    **{key: kind for key, (_, kind) in UUID_KEYS.items()},
}
# The controls schema's complaints about a source that is not there: the
# one-source validator on a binding or filter, and the time-range
# filter's source-and-column-together check. Neither names the missing
# reference key itself -- they land on the binding, the props, or the
# column -- so they are recognised by message, and excused only when
# the source they complain about is the unresolved one.
_MISSING_SOURCE_MESSAGES = (
    "Set exactly one of datasetId or semanticViewId",
    "takes a dataset or semantic view and a column together",
)


def _unresolved_kinds(props: Any) -> set[str]:
    """Asset kinds ``props`` still references by UUID after resolving.

    A UUID reference that resolved was rewritten to the local id, so a
    UUID key still present -- a kept UUID, a null placeholder marker, a
    malformed value -- is exactly a reference that could not be
    resolved here.
    """
    return {
        kind
        for mapping in reference_mappings(props)
        for key, kind in _REFERENCE_PROP_KINDS.items()
        if key in UUID_KEYS and key in mapping
    }


def _source_absent(props: Any, loc: list[Any]) -> bool:
    """Whether the mapping at ``loc`` in ``props`` names no source id.

    A placeholder stored before null markers existed simply has no
    ``datasetId``/``semanticViewId`` where its binding sits; that
    absence is the unresolved reference, even though no UUID key
    remains to say so.
    """
    node = props
    for part in loc:
        if not isinstance(node, dict):
            return False
        node = node.get(part)
    if not isinstance(node, dict):
        return False
    if node.get("datasetId") or node.get("semanticViewId"):
        return False
    # Both UUIDs present is a dual-source binding, not a placeholder:
    # each reference is unresolved on its own, but together they name
    # two sources, which must refuse like naming both ids does.
    return not ("datasetUuid" in node and "semanticViewUuid" in node)


def _excused_error(
    loc: list[Any], message: str, unresolved: set[str], props: Any
) -> bool:
    """Whether a props error is only about an unresolved reference.

    A placeholder keeps the reference that could not be resolved, so
    the controls schema's complaint about that very reference must not
    refuse the import -- but only that reference's: a ``chartId`` that
    resolved to a chart the importer cannot read still refuses, even
    when some other reference in the same props is a placeholder, and
    every unrelated props error still refuses too.
    """
    last = str(loc[-1]) if loc else ""
    if _REFERENCE_PROP_KINDS.get(last) in unresolved:
        return True
    if last in REFERENCE_KEYS and message.startswith("Field required"):
        # The id is absent altogether: a placeholder, not a reference
        # to an asset the importer may not read.
        return True
    if any(text in message for text in _MISSING_SOURCE_MESSAGES):
        # Excused only where the binding/filter itself names no source
        # id -- the placeholder forms all leave it out, while a
        # binding naming both sources is genuinely invalid however
        # many other references are unresolved.
        return _source_absent(props, loc if last == "dataBinding" else loc[:-1])
    return False


def _non_reference_exceptions(
    exceptions: list[ValidationError],
    unresolved: set[str],
    props: Any,
) -> list[ValidationError]:
    """``exceptions`` with unresolved-reference errors dropped.

    Only the errors ``_excused_error`` attributes to a reference in
    ``unresolved`` are dropped, message by message; the rest of the
    props schema still applies to a placeholder widget.
    """
    kept: list[ValidationError] = []
    for ex in exceptions:
        messages = ex.messages
        if isinstance(messages, dict):
            filtered: dict[str, list[str]] = {}
            for pointer, msgs in messages.items():
                parts = str(pointer).split("/")[2:]  # drop "" and "props"
                remaining = [
                    msg
                    for msg in msgs
                    if not _excused_error(parts, str(msg), unresolved, props)
                ]
                if remaining:
                    filtered[str(pointer)] = remaining
            if filtered:
                kept.append(ValidationError(filtered))
        else:
            kept.append(ex)
    return kept


def _placed_placeholder_nodes(definition: dict[str, Any]) -> set[str]:
    """Placements of saved widgets whose props are a placeholder.

    A saved widget imported with an unresolved chart/dataset reference
    keeps placeholder props (a kept ``chartUuid``, or no ``chartId`` at
    all); placing it must not refuse the canvas over the very reference
    that could not be resolved. A placement counts as a placeholder
    only when every props error names a reference key, so genuinely
    invalid props still refuse the import.
    """
    nodes = definition.get("nodes") or {}
    placed = {
        node_id: node["widgetId"]
        for node_id, node in nodes.items()
        if isinstance(node, dict) and isinstance(node.get("widgetId"), str)
    }
    if not placed:
        return set()
    stored = get_widget_resolver().widgets(set(placed.values()))
    widget_types = get_widget_types()
    placeholders: set[str] = set()
    for node_id, widget_id in placed.items():
        entity = stored.get(widget_id)
        widget = widget_types.get(entity.widget_type) if entity else None
        if entity is None or widget is None:
            continue
        if _names_both_sources(entity.props):
            # A dual-source binding is invalid, not a placeholder:
            # leaving it out of the placeholders lets the definition
            # check refuse the placement.
            continue
        errors = control_value_errors(widget, entity.props, None)
        unresolved = _unresolved_kinds(entity.props)
        if all(
            _excused_error(error["loc"], error["message"], unresolved, entity.props)
            for error in errors
        ) and (errors or unresolved):
            placeholders.add(node_id)
    return placeholders


def _check_placeholder_props(
    definition: dict[str, Any], placeholder_nodes: set[str], owner: str
) -> None:
    """Refuse placeholder placements whose other props are invalid.

    Placeholder placements are excluded from the definition's props
    check, because the controls schema requires the reference that
    could not be resolved. Only that missing-reference error is
    excused: an inline placement whose remaining props are invalid
    (a bad ``chartType``, a script formatter) refuses the import, as
    it would without the unresolved reference. Placements of saved
    widgets are covered by ``_placed_placeholder_nodes`` and by the
    widget import itself; an unknown widget type stays a placeholder,
    as it does on any canvas write.
    """
    widget_types = get_widget_types()
    nodes = definition.get("nodes") or {}
    for node_id in sorted(placeholder_nodes):
        node = nodes.get(node_id)
        if not isinstance(node, dict) or not isinstance(node.get("props"), dict):
            continue
        widget = widget_types.get(node.get("widgetType") or "")
        if widget is None:
            continue
        # The placeholder excuses the unresolved reference, not an
        # unsupported schema version: a placement written at a version
        # this environment cannot upgrade must refuse, as it would
        # without the placeholder. An older supported version keeps
        # its props as stored, like the placeholder itself.
        version = _normalised_schema_version(node.get("schemaVersion"), owner)
        if version < 1 or version > widget.schema_version:
            raise CanvasImportError(
                f"Cannot import {owner}: /nodes/{node_id}/schemaVersion: "
                f"{version} is not supported for widget "
                f"{node.get('widgetType')!r} (current version "
                f"{widget.schema_version})"
            )
        node["schemaVersion"] = version
        if version != widget.schema_version:
            continue
        unresolved = _unresolved_kinds(node["props"])
        errors = [
            error
            for error in control_value_errors(widget, node["props"], None)
            if not _excused_error(
                error["loc"], error["message"], unresolved, node["props"]
            )
        ]
        if errors:
            issues = "; ".join(
                f"/nodes/{node_id}/props/"
                + "/".join(str(part) for part in error["loc"])
                + f": {error['message']}"
                for error in errors
            )
            raise CanvasImportError(f"Cannot import {owner}: {issues}")


def _check_resolved_charts(props: Any, owner: str) -> None:
    """Refuse props naming a resolved chart the importer cannot read.

    A ``chartUuid`` that resolves here becomes a numeric ``chartId``;
    importing it must not carry a chart the importer has no access to,
    however many other references in the same props are placeholders.
    The controls schema checks this too, but only when the rest of
    the props validate -- an unresolved ``datasetUuid`` beside it is
    an unknown field there, and that error short-circuits the chart
    check before the placeholder excuse ever sees it.
    """
    # pylint: disable=import-outside-toplevel
    from superset.widgets.builtin import readable_chart

    for mapping in reference_mappings(props):
        chart_id = mapping.get("chartId")
        if (
            isinstance(chart_id, int)
            and not isinstance(chart_id, bool)
            and readable_chart(chart_id) is None
        ):
            raise CanvasImportError(
                f"Cannot import {owner}: unknown chart, or no access to it"
            )


def _names_both_sources(props: Any) -> bool:
    """Whether a binding in ``props`` names a dataset and a semantic view.

    Either form counts, resolved or not: a dataset UUID that resolved
    beside a semantic-view UUID that did not is still two sources,
    and so is a numeric id beside the other source's UUID.
    """
    # A null id (``semanticViewId: None`` beside a real ``datasetId``,
    # as a serializer writes the unset source) names no source; a UUID
    # key counts even when null, as that null is the placeholder marker
    # for a reference export could not rewrite.
    return any(
        (mapping.get("datasetId") is not None or "datasetUuid" in mapping)
        and (mapping.get("semanticViewId") is not None or "semanticViewUuid" in mapping)
        for mapping in reference_mappings(props)
    )


def _check_bindings(props: dict[str, Any], owner: str) -> dict[str, Any]:
    """Refuse props binding a source the importer cannot read.

    The same checks canvas creation applies to inline props, so an imported
    widget cannot bind a dataset or semantic view its importer has no
    access to.
    """
    if _names_both_sources(props):
        raise CanvasImportError(
            f"Cannot import {owner}: a binding cannot name both a "
            "dataset and a semantic view; set exactly one source"
        )
    try:
        unreadable = newly_unreadable(props, None)
    except ValueError as ex:
        raise CanvasImportError(f"Cannot import {owner}: {ex}") from ex
    if unreadable:
        sources = ", ".join(sorted(source.label for source in unreadable))
        raise CanvasImportError(
            f"Cannot import {owner}: unknown source, or no access to it: {sources}"
        )
    if unsupported := unsupported_bindings(props):
        raise CanvasImportError(
            f"Cannot import {owner}: " + "; ".join(sorted(unsupported.values()))
        )
    return with_selection_versions(props)


def _may_overwrite(existing: Any, resource: str) -> bool:
    """Whether the caller may replace ``existing`` through import."""
    if not security_manager.can_access("can_write", resource):
        return False
    if get_user() is None:
        # Background / example-loader paths established trust at the
        # command level, as in the dashboard importer.
        return True
    return security_manager.is_admin() or security_manager.is_editor(existing)


def _populate_subjects_checked(properties: dict[str, Any], owner: str) -> None:
    """Populate editors/viewers, refusing when they cannot be set.

    Sharing itself is not imported: ``properties`` carries no editors
    or viewers from the bundle, so this only defaults the editors to
    the importer and applies the importer's own default viewers, as
    creating the asset would. ``populate_subjects`` reports a failure
    (viewers disabled, say) through its exceptions list instead of
    raising; importing anyway would land sharing that silently
    differs from what was asked for, so refuse instead.
    """
    exceptions: list[ValidationError] = []
    populate_subjects(properties, exceptions)
    if exceptions:
        raise CanvasImportError(
            f"Cannot import {owner}: "
            + "; ".join(str(ex.messages) for ex in exceptions)
        )


def _normalised_schema_version(value: Any, owner: str) -> int:
    """``value`` as a schema version int, refusing a non-integral one.

    YAML ``1.0`` is version 1; ``1.5`` names no version and must not
    be truncated into one.
    """
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int) or isinstance(value, bool):
        raise CanvasImportError(
            f"Cannot import {owner}: schema version {value!r} is not an integer"
        )
    return value


def import_widget(
    config: dict[str, Any],
    overwrite: bool = False,
    warnings: list[str] | None = None,
) -> Widget:
    """Import a saved widget, updating the row with its UUID on overwrite."""
    existing = db.session.query(Widget).filter_by(uuid=config["uuid"]).one_or_none()
    if existing and not overwrite:
        return existing
    if existing:
        # Hold the widget row for the import transaction before
        # deciding whether it may be overwritten, as a canvas
        # overwrite does: checking first and locking later would let
        # a concurrent save (or a sharing change) land between the
        # check and the write, and both writes claim one revision.
        existing = WidgetDAO.lock(existing.id)
    if existing and not _may_overwrite(existing, "Widget"):
        # A saved widget travels as a canvas's dependency, like the
        # charts and datasets a bundle carries: a canvas editor may
        # place a widget they can only view, and re-importing that
        # canvas must not fail over a widget they cannot edit. Reuse
        # the stored widget unchanged -- the canvas placement check
        # still refuses a widget the importer cannot read at all.
        if warnings is not None:
            warnings.append(
                f"widget '{config['name']}': already exists and the "
                "importer cannot edit it; kept as stored"
            )
        return existing
    if not existing and not security_manager.can_access("can_write", "Widget"):
        raise CanvasImportError(
            "Widget import requires can_write permission on Widget."
        )
    if existing and existing.widget_type != config["widget_type"]:
        # A saved widget's type never changes through the widget API,
        # and overwrite import must not change it either: every canvas
        # placing the widget by id would then hold the new type (an
        # echarts node inside a filter bar, say) with no check on
        # those canvases. The view-only case above already kept the
        # stored widget; an editor importing a different type under
        # the same UUID is refused instead of silently retyping it.
        raise CanvasImportError(
            f"Cannot import widget '{config['name']}': it already exists "
            f"with type {existing.widget_type!r}, and import cannot "
            f"change a saved widget's type to {config['widget_type']!r}"
        )

    properties: dict[str, Any] = {
        "widget_type": config["widget_type"],
        "schema_version": _normalised_schema_version(
            config["schema_version"], f"widget '{config['name']}'"
        ),
        "name": config["name"],
        "description": config.get("description"),
        "props": copy.deepcopy(config.get("props") or {}),
    }
    unresolved = _resolve_references(
        properties["props"], f"widget '{config['name']}'", warnings
    )
    _check_resolved_charts(properties["props"], f"widget '{config['name']}'")
    properties["props"] = _check_bindings(
        properties["props"], f"widget '{config['name']}'"
    )
    exceptions: list[ValidationError] = []
    # A widget whose chart/dataset reference is a placeholder keeps its
    # props exactly as stored, like an unresolved placement on a canvas:
    # the controls schema requires the very id that could not be
    # resolved. So validate a copy and excuse only the errors naming
    # that reference -- every other props error still refuses the
    # import, and the placeholder's props are not normalised away.
    checked = {**properties, "props": copy.deepcopy(properties["props"])}
    # The stored widget supplies the previous props; its type is the
    # imported type, as a type change is refused above.
    validate_props(checked, exceptions, existing)
    if unresolved:
        exceptions = _non_reference_exceptions(
            exceptions, _unresolved_kinds(properties["props"]), properties["props"]
        )
    elif not exceptions:
        properties["props"] = checked["props"]
        properties["schema_version"] = checked["schema_version"]
    if exceptions:
        raise CanvasImportError(
            f"Cannot import widget '{config['name']}': "
            + "; ".join(str(ex.messages) for ex in exceptions)
        )

    if existing:
        for key, value in properties.items():
            setattr(existing, key, value)
        existing.revision += 1
        db.session.flush()
        return existing

    widget = Widget(uuid=config["uuid"], revision=1, **properties)
    _populate_subjects_checked(properties, f"widget '{config['name']}'")
    widget.editors = properties.get("editors") or []
    widget.viewers = properties.get("viewers") or []
    db.session.add(widget)
    db.session.flush()
    return widget


# ruff: noqa: C901
def import_canvas(
    config: dict[str, Any],
    overwrite: bool = False,
    warnings: list[str] | None = None,
    changed_canvas_ids: list[int] | None = None,
) -> Canvas:
    """Import a canvas, updating the row with its UUID on overwrite.

    An overwritten canvas's id is appended to ``changed_canvas_ids``
    when given, so the caller can notify open pages once the import
    transaction has committed -- never from inside it, where a later
    failure would roll the canvas back after the notification sent
    viewers to refetch the old version.
    """
    existing = db.session.query(Canvas).filter_by(uuid=config["uuid"]).one_or_none()
    if existing and not overwrite:
        return existing
    if existing:
        # Hold the canvas row for the import transaction, as a draft
        # commit or a version restore does, and only then decide
        # whether it may be overwritten: without the lock a concurrent
        # save can land between the check (and the revision read) and
        # the overwrite below, and both writes claim the same
        # revision.
        existing = CanvasDAO.lock(existing.id)
    if existing and not _may_overwrite(existing, "Canvas"):
        raise CanvasImportError(
            "A canvas already exists and user doesn't have permissions to overwrite it"
        )
    if not existing and not security_manager.can_access("can_write", "Canvas"):
        raise CanvasImportError(
            "Canvas import requires can_write permission on Canvas."
        )

    slug = config.get("slug")
    if slug and CanvasDAO.slug_in_use(slug, existing.id if existing else None):
        raise CanvasImportError(
            f"Cannot import canvas '{config['title']}': slug '{slug}' is "
            "already used by another canvas"
        )

    definition = copy.deepcopy(config["definition"])
    # YAML ``1.0`` is schema version 1, on every placement.
    for node in (definition.get("nodes") or {}).values():
        if isinstance(node, dict) and isinstance(node.get("schemaVersion"), float):
            node["schemaVersion"] = _normalised_schema_version(
                node["schemaVersion"], f"canvas '{config['title']}'"
            )
    if config.get("definition_version") != definition.get("version"):
        raise CanvasImportError(
            f"Cannot import canvas '{config['title']}': definition_version "
            f"{config.get('definition_version')} does not match the "
            f"definition's version {definition.get('version')}"
        )
    try:
        check_definition_version(definition)
    except DefinitionVersionError as ex:
        raise CanvasImportError(
            f"Cannot import canvas '{config['title']}': {ex}"
        ) from ex
    # Placements carrying a numeric reference export could not rewrite
    # become placeholders too; note them before resolving drops the id.
    placeholder_nodes = {
        node_id
        for node_id, node in (definition.get("nodes") or {}).items()
        if isinstance(node, dict)
        and _has_reference_key(node.get("props"), REFERENCE_KEYS, count_null=False)
    }
    _resolve_references(
        definition, f"canvas '{config['title']}'", warnings, definition=True
    )
    placeholder_nodes.update(
        node_id
        for node_id, node in (definition.get("nodes") or {}).items()
        if isinstance(node, dict) and _has_reference_key(node.get("props"), UUID_KEYS)
    )
    # A placement may only name a saved widget the importer can read, as
    # canvas creation requires; the bundle's own widgets are imported
    # before its canvases. A widget that no longer exists here (deleted
    # before export, or not in the bundle) becomes a placeholder with a
    # warning, like a deleted chart -- the placement stays and renders
    # as a placeholder instead of refusing the whole bundle. A widget
    # that exists but the importer cannot read still refuses: keeping
    # the placement would let the canvas render a widget its importer
    # had no access to.
    if placed := placed_widget_uuids(definition):
        allowed = get_widget_resolver().placeable(set(placed))
        missing = [
            widget_id
            for widget_id in placed
            if widget_id not in allowed
            and canonical_widget_id(widget_id) not in allowed
        ]
        if missing:
            existing_ids = _existing_widget_ids(missing)
            if denied := [
                widget_id
                for widget_id in missing
                if canonical_widget_id(widget_id) in existing_ids
            ]:
                raise CanvasImportError(
                    f"Cannot import canvas '{config['title']}': unknown "
                    f"widget, or no access to it: {', '.join(sorted(denied))}"
                )
            for widget_id in sorted(missing):
                if warnings is not None:
                    warnings.append(
                        f"canvas '{config['title']}': widget {widget_id} "
                        "referenced by the canvas does not exist in this "
                        "environment and is not in the bundle; kept as a "
                        "placeholder"
                    )
            placeholder_nodes.update(
                node_id
                for node_id, node in (definition.get("nodes") or {}).items()
                if isinstance(node, dict) and node.get("widgetId") in missing
            )
    placeholder_nodes.update(_placed_placeholder_nodes(definition))
    for node in (definition.get("nodes") or {}).values():
        if isinstance(node, dict) and isinstance(node.get("props"), dict):
            _check_resolved_charts(node["props"], f"canvas '{config['title']}'")
    _check_placeholder_props(
        definition, placeholder_nodes, f"canvas '{config['title']}'"
    )
    for node in (definition.get("nodes") or {}).values():
        if isinstance(node, dict) and isinstance(node.get("props"), dict):
            node["props"] = _check_bindings(
                node["props"], f"canvas '{config['title']}'"
            )
    try:
        # Placeholder placements keep their props exactly as stored, as
        # unresolved placements do on any canvas write; every other
        # placement's props are checked as written.
        definition = normalize_definition(
            definition,
            props_nodes={
                node_id
                for node_id in (definition.get("nodes") or {})
                if node_id not in placeholder_nodes
            },
        )
    except DefinitionValidationError as ex:
        issues = "; ".join(f"{issue.path}: {issue.message}" for issue in ex.issues)
        raise CanvasImportError(
            f"Cannot import canvas '{config['title']}': {issues}"
        ) from ex

    theme_id = None
    if theme_uuid := config.get("theme_uuid"):
        theme = db.session.query(Theme).filter_by(uuid=theme_uuid).one_or_none()
        if theme is None:
            # A sparse bundle may omit the theme file, and the theme
            # may not exist here either. Land the canvas without it
            # and warn, as dashboard import does, rather than refusing
            # the whole bundle over its styling. A bundle that carries
            # the theme file has it imported before its canvases, so
            # this only fires when the file was left out.
            if warnings is not None:
                warnings.append(
                    f"canvas '{config['title']}': theme {theme_uuid} "
                    "does not exist in this environment and is not in "
                    "the bundle; imported without a theme"
                )
        else:
            theme_id = theme.id

    properties: dict[str, Any] = {
        "title": config["title"],
        "description": config.get("description"),
        "definition": json.dumps(definition),
        "definition_version": definition["version"],
        "slug": slug,
        "css": config.get("css"),
        "theme_id": theme_id,
        "certified_by": config.get("certified_by"),
        "certification_details": config.get("certification_details"),
        "is_managed_externally": bool(config.get("is_managed_externally")),
        "external_url": config.get("external_url"),
    }

    if existing:
        for key, value in properties.items():
            setattr(existing, key, value)
        # The definition was replaced wholesale; the operation log no
        # longer describes how to reach it from an older revision.
        existing.revision += 1
        CanvasDAO.prune(existing.id, keep_after_revision=existing.revision)
        db.session.flush()
        # Open pages keep showing the old version until they hear the
        # canvas changed, as after a draft commit or a version restore;
        # the caller publishes that once this import has committed.
        if changed_canvas_ids is not None:
            changed_canvas_ids.append(existing.id)
        return existing

    canvas = Canvas(uuid=config["uuid"], revision=1, **properties)
    _populate_subjects_checked(properties, f"canvas '{config['title']}'")
    canvas.editors = properties.get("editors") or []
    canvas.viewers = properties.get("viewers") or []
    db.session.add(canvas)
    db.session.flush()
    if after_create := current_app.config.get("AFTER_ASSET_CREATE"):
        after_create(canvas, "canvas")
    return canvas
