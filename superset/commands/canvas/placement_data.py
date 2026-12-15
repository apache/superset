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

from typing import Any
from uuid import UUID

from superset.canvas.data import PlacementData, run_binding, RuntimeFilter
from superset.canvas.definition.registry import get_widget_resolver
from superset.canvas.query_errors import canvas_query_error, CanvasQueryFailedError
from superset.canvas.versions import version_snapshot
from superset.commands.base import BaseCommand
from superset.commands.canvas.draft import load_draft
from superset.commands.canvas.exceptions import (
    CanvasDraftNotFoundError,
    CanvasNotFoundError,
    CanvasPlacementNotFoundError,
    CanvasPlacementUnboundError,
)
from superset.daos.canvas import CanvasDAO
from superset.widgets.sandbox import sandbox_enabled, SANDBOX_TYPE


class GetPlacementDataCommand(BaseCommand):
    """
    Run a placement's query as the caller. The query comes from the stored
    definition, the caller's draft of the canvas, or a version of it; the
    caller only adds runtime filters. Reading needs access to the canvas and
    to the binding's dataset, which the chart data pipeline checks.
    """

    def __init__(
        self,
        id_or_uuid: str,
        placement_id: str,
        runtime_filters: list[RuntimeFilter],
        draft_token: str | None = None,
        version_uuid: UUID | None = None,
        binding_name: str | None = None,
        widget_id: str | None = None,
    ) -> None:
        self._id_or_uuid = id_or_uuid
        self._placement_id = placement_id
        self._runtime_filters = runtime_filters
        self._draft_token = draft_token
        self._version_uuid = version_uuid
        self._binding_name = binding_name
        self._widget_id = widget_id
        self._binding: dict[str, Any] = {}

    def run(self) -> PlacementData:
        self.validate()
        try:
            return run_binding(self._binding, self._runtime_filters)
        except Exception as ex:  # pylint: disable=broad-except
            raise CanvasQueryFailedError(canvas_query_error(ex)) from ex

    def validate(self) -> None:
        canvas = CanvasDAO.find_by_id_or_uuid(self._id_or_uuid)
        if canvas is None:
            raise CanvasNotFoundError()
        resolver = get_widget_resolver()
        if self._draft_token:
            draft = load_draft(self._draft_token)
            if draft.canvas_id != canvas.id:
                raise CanvasDraftNotFoundError()
            definition = draft.definition
            resolver = draft.resolver()
        elif self._version_uuid:
            definition = version_snapshot(canvas, self._version_uuid)["definition"]
        else:
            definition = CanvasDAO.load(canvas)
        node = definition["nodes"].get(self._placement_id)
        if node is None:
            raise CanvasPlacementNotFoundError()
        props = node.get("props") or {}
        widget = None
        if widget_id := node.get("widgetId"):
            widget = resolver.widgets({widget_id}).get(widget_id)
            props = widget.props if widget is not None else {}
        if self._binding_name is not None:
            if (
                widget is None
                or widget_id != self._widget_id
                or widget.widget_type != SANDBOX_TYPE
                or not sandbox_enabled()
            ):
                raise CanvasPlacementUnboundError()
            binding = props.get("bindings", {}).get(self._binding_name)
        else:
            binding = props.get("dataBinding")
        if not isinstance(binding, dict) or not isinstance(
            binding.get("datasetId"), int
        ):
            raise CanvasPlacementUnboundError()
        self._binding = binding
