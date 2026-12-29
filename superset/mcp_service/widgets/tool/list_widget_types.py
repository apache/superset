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

"""MCP tool: list_widget_types"""

from __future__ import annotations

import logging
from typing import Any

from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.mcp_service.widgets.schemas import ListWidgetTypesResponse
from superset.mcp_service.widgets.utils import canvas_definition_version, registry
from superset.widgets.validation import savable_as_widget

logger = logging.getLogger(__name__)


def _canvas_facts(cls: Any) -> dict[str, Any]:
    """The non-default parts of a widget type's canvas behavior, kept short
    since every type is listed at once."""
    behavior, ui = cls.behavior, cls.ui
    facts: dict[str, Any] = {
        "container": behavior.container,
        "createdElsewhere": behavior.created_elsewhere,
        "acceptedChildren": sorted(behavior.accepted_children)
        if behavior.accepted_children is not None
        else None,
        "allowedParents": sorted(behavior.allowed_parents)
        if behavior.allowed_parents is not None
        else None,
        "filter": behavior.filter,
        "filterable": behavior.filterable,
        "emitsFilters": behavior.emits_filters,
        "gridColumns": behavior.grid_columns,
        "defaultSize": list(ui.default_size) if ui.default_size else None,
    }
    return {key: value for key, value in facts.items() if value}


def _required_props(cls: Any) -> list[str] | None:
    schema = cls.controls_class.model_json_schema(by_alias=True)
    return schema.get("required") or None


def _list_widget_types_impl(canvas: bool = True) -> list[dict[str, Any]]:
    """Pure logic: the registered schema-driven widget types, whether each
    can be saved as a widget whatever the flags, and how each takes part
    in a canvas unless ``canvas`` is off."""
    return [
        {
            "id": cls.widget_type,
            "name": cls.name,
            "description": cls.description,
            "schema_version": cls.schema_version,
            "requiredProps": _required_props(cls),
            "structural": cls.behavior.structural,
            "savable_as_widget": savable_as_widget(cls),
            "canvas": (_canvas_facts(cls) or None) if canvas else None,
        }
        for cls in registry.values()
    ]


@tool(
    tags=["discovery"],
    class_permission_name="Widget",
    annotations=ToolAnnotations(
        title="List dashboard widget types",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
def list_widget_types() -> ListWidgetTypesResponse:
    """List the Dashboard V2 widget types that have a schema-driven control
    panel.

    ``definition_version`` identifies the current Canvas document format, and
    is unset without Canvas; each type's ``schema_version`` identifies its
    current props schema. These are authoring versions, not a list of older
    props the server can migrate.

    This is the entry point for progressive disclosure: pick a type's ``id``,
    then call ``get_widget_control_schema`` for its minimum-viable control schema
    (call it again with ``paths`` to drill into optional/nested branches).
    Returns each type's id, human name, description, the props it can't do
    without (``requiredProps``), whether it is ``structural`` and whether it
    is ``savable_as_widget``, and, under ``canvas`` (unset without Canvas), how
    it nests and filters: containers list ``acceptedChildren`` and, when
    they lay children out on a grid, its ``gridColumns``; a type that must sit
    inside another lists ``allowedParents``, filters are ``filter``, widgets
    that filters narrow are ``filterable``, and ``defaultSize`` is
    ``[columns, rows]`` in the parent's grid. ``structural`` types (containers,
    text) live in the canvas, so the widget API can't save one: only types
    marked ``savable_as_widget`` can be saved as a widget. Adding any other type
    to a canvas creates a saved widget, except a ``createdElsewhere`` type,
    whose own tools create it: add an existing one by its widgetId.
    """
    definition_version = canvas_definition_version()
    return ListWidgetTypesResponse.model_validate(
        {
            "definition_version": definition_version,
            "widget_types": _list_widget_types_impl(
                canvas=definition_version is not None
            ),
        }
    )
