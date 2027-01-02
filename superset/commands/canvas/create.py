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
"""Create a canvas."""

from __future__ import annotations

from functools import partial
from typing import Any

from flask import current_app
from marshmallow import ValidationError

from superset.canvas.definition.ops import (
    newly_unreadable,
    unsupported_bindings,
    with_selection_versions,
)
from superset.canvas.definition.registry import (
    get_widget_resolver,
    UNAVAILABLE_TYPE,
    unavailable_widgets,
)
from superset.canvas.definition.schemas import canonical_widget_id, empty_definition
from superset.canvas.definition.validation import (
    DefinitionValidationError,
    normalize_definition,
)
from superset.canvas.definition.versions import (
    check_definition_version,
    DefinitionVersionError,
)
from superset.commands.base import BaseCommand, CreateMixin
from superset.commands.canvas.exceptions import (
    CanvasCreateFailedError,
    CanvasInvalidError,
)
from superset.commands.canvas.utils import validate_metadata
from superset.commands.utils import populate_subjects
from superset.daos.canvas import CanvasDAO
from superset.models.canvas import Canvas
from superset.utils import json
from superset.utils.decorators import on_error, transaction


class CreateCanvasCommand(CreateMixin, BaseCommand):
    def __init__(self, data: dict[str, Any]) -> None:
        self._properties = data.copy()

    @transaction(on_error=partial(on_error, reraise=CanvasCreateFailedError))
    def run(self) -> Canvas:
        canvas = CanvasDAO.create(attributes=self._validated_properties())
        # Same post-create hook charts and dashboards fire, so a deployment
        # that registers new assets somewhere (folders, say) sees canvases too.
        if after_create := current_app.config.get("AFTER_ASSET_CREATE"):
            after_create(canvas, "canvas")
        return canvas

    def validate(self) -> None:
        self._validated_properties()

    def _validated_properties(self) -> dict[str, Any]:
        """Prepare the create payload on a copy of the submitted properties.

        ``populate_subjects`` and the definition rewrite land on the copy.
        ``self._properties`` stays the payload the command was constructed with.
        """
        properties = dict(self._properties)
        exceptions: list[ValidationError] = []
        # Defaults the editors to the requesting user, and resolves viewers.
        populate_subjects(properties, exceptions)
        validate_metadata(properties, exceptions)
        self._validate_definition(properties, exceptions)
        if exceptions:
            raise CanvasInvalidError(exceptions=exceptions)
        return properties

    def _validate_definition(
        self, properties: dict[str, Any], exceptions: list[ValidationError]
    ) -> None:
        raw = properties.pop("definition", None) or empty_definition()
        # Before validating, whose errors name what a widget is: one the
        # caller cannot read must look the same as one that does not exist.
        if hidden := self._hidden_widgets(raw):
            exceptions.append(
                ValidationError(
                    {
                        f"/nodes/{node_id}/widgetId": [
                            "unknown widget, or no access to it"
                        ]
                        for node_id, widget_id in hidden.items()
                    },
                    field_name="definition",
                )
            )
            return
        if unavailable := self._unavailable_widgets(raw):
            exceptions.append(
                ValidationError(
                    {
                        f"/nodes/{node_id}/widgetId": [UNAVAILABLE_TYPE]
                        for node_id in unavailable
                    },
                    field_name="definition",
                )
            )
            return
        try:
            definition = normalize_definition(check_definition_version(raw))
        except DefinitionVersionError as ex:
            exceptions.append(
                ValidationError({"/version": [str(ex)]}, field_name="definition")
            )
            return
        except DefinitionValidationError as ex:
            exceptions.append(
                ValidationError(
                    {issue.path: [issue.message] for issue in ex.issues},
                    field_name="definition",
                )
            )
            return
        if denied := self._checked_bindings(definition):
            exceptions.append(ValidationError(denied, field_name="definition"))
            return
        properties["definition"] = json.dumps(definition)
        properties["definition_version"] = definition["version"]
        properties["revision"] = 1

    @staticmethod
    def _checked_bindings(definition: dict[str, Any]) -> dict[str, list[str]]:
        """
        Inline props binding a source the caller can't read, or a semantic
        view whose provider isn't installed, by props path. Stamps the
        selection versions of the props it accepts, as ``add`` does.
        """
        denied: dict[str, list[str]] = {}
        for node_id, node in definition["nodes"].items():
            props = node.get("props")
            if not isinstance(props, dict):
                continue
            try:
                unreadable = newly_unreadable(props, None)
            except ValueError as ex:
                denied[f"/nodes/{node_id}/props"] = [str(ex)]
                continue
            for source, path in unreadable.items():
                pointer = "/".join(("", "nodes", node_id, "props", *path))
                denied[pointer] = [f"unknown {source.label}, or no access to it"]
            if unreadable:
                continue
            if unsupported := unsupported_bindings(props):
                for path, message in unsupported.items():
                    pointer = "/".join(("", "nodes", node_id, "props", *path))
                    denied[pointer] = [message]
                continue
            node["props"] = with_selection_versions(props)
        return denied

    @staticmethod
    def _placed_widgets(raw: Any) -> dict[str, str]:
        """The saved widgets ``raw`` places, by node id."""
        nodes = raw.get("nodes") if isinstance(raw, dict) else None
        if not isinstance(nodes, dict):
            return {}
        return {
            str(node_id): node["widgetId"]
            for node_id, node in nodes.items()
            if isinstance(node, dict) and isinstance(node.get("widgetId"), str)
        }

    @classmethod
    def _unavailable_widgets(cls, raw: Any) -> list[str]:
        """Placements in ``raw`` of saved widgets whose type the request can't use."""
        placed = {
            node_id: canonical_widget_id(widget_id)
            for node_id, widget_id in cls._placed_widgets(raw).items()
        }
        unavailable = unavailable_widgets(get_widget_resolver(), set(placed.values()))
        return [
            node_id for node_id, widget_id in placed.items() if widget_id in unavailable
        ]

    @classmethod
    def _hidden_widgets(cls, raw: Any) -> dict[str, str]:
        """Placements in ``raw`` of widgets the caller may not place, by node id."""
        placed = cls._placed_widgets(raw)
        if not placed:
            return {}
        allowed = get_widget_resolver().placeable(set(placed.values()))
        return {
            node_id: widget_id
            for node_id, widget_id in placed.items()
            if widget_id not in allowed
            and canonical_widget_id(widget_id) not in allowed
        }
