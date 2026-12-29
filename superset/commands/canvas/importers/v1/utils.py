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

from flask import current_app
from marshmallow import ValidationError

from superset import db, security_manager
from superset.canvas.definition.ops import (
    newly_unreadable,
    unsupported_bindings,
    with_selection_versions,
)
from superset.canvas.definition.registry import get_widget_resolver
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
    rewrite_uuids_to_ids,
    UUID_KEYS,
    walk_mappings,
)
from superset.commands.utils import populate_subjects
from superset.commands.widget.utils import validate_props
from superset.connectors.sqla.models import SqlaTable
from superset.daos.canvas import CanvasDAO
from superset.models.canvas import Canvas
from superset.models.core import Theme
from superset.models.slice import Slice
from superset.semantic_layers.models import SemanticView
from superset.utils import json
from superset.utils.core import get_user
from superset.widgets.models import Widget

_MODELS_BY_KIND: dict[str, Any] = {
    "chart": Slice,
    "dataset": SqlaTable,
    "semantic_view": SemanticView,
}


def _ids_by_kind(value: Any) -> dict[str, dict[str, int]]:
    """Local id of every asset ``value`` references by UUID, by kind."""
    wanted: dict[str, set[str]] = {kind: set() for kind in _MODELS_BY_KIND}
    for mapping in walk_mappings(value):
        for uuid_key, (_, kind) in UUID_KEYS.items():
            if mapping.get(uuid_key) is not None:
                wanted[kind].add(str(mapping[uuid_key]))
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


def _resolve_references(value: Any, owner: str) -> None:
    """Rewrite UUID references in ``value`` to local ids, or refuse."""
    if errors := rewrite_uuids_to_ids(value, _ids_by_kind(value)):
        raise CanvasImportError(
            f"Cannot import {owner}: " + "; ".join(sorted(set(errors)))
        )


def _check_bindings(props: dict[str, Any], owner: str) -> dict[str, Any]:
    """Refuse props binding a source the importer cannot read.

    The same checks canvas creation applies to inline props, so an imported
    widget cannot bind a dataset or semantic view its importer has no
    access to.
    """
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


def import_widget(config: dict[str, Any], overwrite: bool = False) -> Widget:
    """Import a saved widget, updating the row with its UUID on overwrite."""
    existing = db.session.query(Widget).filter_by(uuid=config["uuid"]).one_or_none()
    if existing and not overwrite:
        return existing
    if existing and not _may_overwrite(existing, "Widget"):
        raise CanvasImportError(
            "A widget already exists and user doesn't have permissions to overwrite it"
        )
    if not existing and not security_manager.can_access("can_write", "Widget"):
        raise CanvasImportError(
            "Widget import requires can_write permission on Widget."
        )

    properties: dict[str, Any] = {
        "widget_type": config["widget_type"],
        "schema_version": config["schema_version"],
        "name": config["name"],
        "description": config.get("description"),
        "props": copy.deepcopy(config.get("props") or {}),
    }
    _resolve_references(properties["props"], f"widget '{config['name']}'")
    properties["props"] = _check_bindings(
        properties["props"], f"widget '{config['name']}'"
    )
    exceptions: list[ValidationError] = []
    validate_props(properties, exceptions, existing)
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
    populate_subjects(properties, exceptions)
    widget.editors = properties.get("editors") or []
    db.session.add(widget)
    db.session.flush()
    return widget


# ruff: noqa: C901
def import_canvas(config: dict[str, Any], overwrite: bool = False) -> Canvas:
    """Import a canvas, updating the row with its UUID on overwrite."""
    existing = db.session.query(Canvas).filter_by(uuid=config["uuid"]).one_or_none()
    if existing and not overwrite:
        return existing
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
    _resolve_references(definition, f"canvas '{config['title']}'")
    # A placement may only name a saved widget that exists here and that
    # the importer can read, as canvas creation requires; the bundle's own
    # widgets are imported before its canvases.
    placed = placed_widget_uuids(definition)
    if placed:
        allowed = get_widget_resolver().placeable(set(placed))
        if missing := [widget_id for widget_id in placed if widget_id not in allowed]:
            raise CanvasImportError(
                f"Cannot import canvas '{config['title']}': unknown widget, "
                f"or no access to it: {', '.join(sorted(missing))}"
            )
    for node in (definition.get("nodes") or {}).values():
        if isinstance(node, dict) and isinstance(node.get("props"), dict):
            node["props"] = _check_bindings(
                node["props"], f"canvas '{config['title']}'"
            )
    try:
        definition = normalize_definition(definition)
    except DefinitionValidationError as ex:
        issues = "; ".join(f"{issue.path}: {issue.message}" for issue in ex.issues)
        raise CanvasImportError(
            f"Cannot import canvas '{config['title']}': {issues}"
        ) from ex

    theme_id = None
    if theme_uuid := config.get("theme_uuid"):
        theme = db.session.query(Theme).filter_by(uuid=theme_uuid).one_or_none()
        if theme is None:
            raise CanvasImportError(
                f"Cannot import canvas '{config['title']}': theme "
                f"{theme_uuid} does not exist in this environment and is "
                "not in the bundle"
            )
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
        return existing

    canvas = Canvas(uuid=config["uuid"], revision=1, **properties)
    exceptions: list[ValidationError] = []
    populate_subjects(properties, exceptions)
    canvas.editors = properties.get("editors") or []
    db.session.add(canvas)
    db.session.flush()
    if after_create := current_app.config.get("AFTER_ASSET_CREATE"):
        after_create(canvas, "canvas")
    return canvas
