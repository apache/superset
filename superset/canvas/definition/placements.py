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
The widget behind each placement, stored props upgrades and placement ids.

A placement resolves when its widget is registered and, for a structural
widget stored on the placement, its props are at the widget's schema version.
Anything else (a deleted widget, an uninstalled extension, props saved by a
newer widget or whose migration fails) is an unresolved placeholder, kept
exactly as stored.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Container
from typing import Any

from superset_core.canvas import StoredWidget, WidgetResolver
from superset_core.widgets import PropsVersionError, Widget

from superset.canvas.definition.grid import SpanLimits
from superset.canvas.definition.registry import WidgetTypes
from superset.canvas.definition.schemas import NODE_ID_MAX_LENGTH, RESERVED_IDS


def placement_types(
    nodes: dict[str, Any],
    widget_types: WidgetTypes,
    resolver: WidgetResolver,
) -> dict[str, type[Widget]]:
    """``{placement id: widget}`` for every placement that resolves."""
    entities = resolver.widgets(
        {node["widgetId"] for node in nodes.values() if node.get("widgetId")}
    )
    resolved: dict[str, type[Widget]] = {}
    for node_id, node in nodes.items():
        if node.get("widgetId"):
            entity = entities.get(node["widgetId"])
            widget = widget_types.get(entity.widget_type) if entity else None
            # Saved by a newer version of the widget than the one installed.
            if (
                entity is not None
                and widget is not None
                and entity.schema_version > widget.schema_version
            ):
                widget = None
        else:
            widget = widget_types.get(node.get("widgetType") or "")
            if widget is not None and node.get("schemaVersion") != (
                widget.schema_version
            ):
                widget = None
        if widget is not None:
            resolved[node_id] = widget
    return resolved


def row_limits(
    widget: type[Widget],
    parent: type[Widget] | None,
    parent_props: dict[str, Any] | None,
) -> SpanLimits:
    """
    The row spans ``widget`` allows in ``parent``. Its limits count the
    canvas's rows, so none apply in a container that stacks its children one
    to a row of its own height, as a vertical filter bar does.
    """
    if parent is not None and parent.stacks_children(parent_props):
        return SpanLimits()
    return SpanLimits(widget.ui.min_row_span, widget.ui.max_row_span)


def upgrade_entities(
    widgets: dict[str, StoredWidget], widget_types: WidgetTypes
) -> dict[str, StoredWidget]:
    """
    Widget entities with props saved by an older widget version brought to
    the current one, as read; the stored rows change only when next saved.
    """
    upgraded = dict(widgets)
    for widget_id, entity in widgets.items():
        widget = widget_types.get(entity.widget_type)
        if widget is None or entity.schema_version >= widget.schema_version:
            continue
        try:
            props = widget.upgrade_props(entity.props, entity.schema_version)
        except PropsVersionError:
            continue
        upgraded[widget_id] = dataclasses.replace(
            entity, props=props, schema_version=widget.schema_version
        )
    return upgraded


def upgrade_inline_props(
    definition: dict[str, Any], widget_types: WidgetTypes
) -> dict[str, Any]:
    """
    Bring props stored on placements to their widget's schema version, in place.

    Props a widget can't upgrade are left as stored, so the placement stays
    an unresolved placeholder until the widget can read them.
    """
    for node in definition.get("nodes", {}).values():
        widget = widget_types.get(node.get("widgetType") or "")
        version = node.get("schemaVersion")
        if widget is None or not isinstance(version, int):
            continue
        if version == widget.schema_version:
            continue
        try:
            node["props"] = widget.upgrade_props(node.get("props") or {}, version)
        except PropsVersionError:
            continue
        node["schemaVersion"] = widget.schema_version
    return definition


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:NODE_ID_MAX_LENGTH].rstrip("-") or "widget"


def new_placement_id(base: str, taken: Container[str]) -> str:
    """A readable id from ``base``, e.g. ``revenue-trend`` or ``revenue-trend-2``."""
    slug = slugify(base)
    if slug not in taken and slug not in RESERVED_IDS:
        return slug
    counter = 2
    while True:
        suffix = f"-{counter}"
        candidate = slug[: NODE_ID_MAX_LENGTH - len(suffix)].rstrip("-") + suffix
        if candidate not in taken:
            return candidate
        counter += 1
