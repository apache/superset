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

"""Server-authored duplicate preview provenance in the ordinary Explore cache."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError

from superset.commands.chart.update import ChartUpdateBasis
from superset.commands.explore.form_data.get import GetFormDataCommand
from superset.commands.explore.form_data.parameters import CommandParameters
from superset.commands.explore.form_data.state import TemporaryExploreState
from superset.daos.dataset import DatasetDAO
from superset.mcp_service.auth import has_dataset_access
from superset.mcp_service.chart.datasource_resolver import (
    ChartDatasource,
    resolve_semantic_view,
)
from superset.mcp_service.chart.registry import get_registry, plugin_for_viz_type
from superset.mcp_service.chart.validation.dataset_validator import (
    build_dataset_context_from_orm,
)
from superset.mcp_service.utils.tool_errors import MCPValidationError
from superset.models.slice import Slice
from superset.utils import json

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable
    from superset.mcp_service.chart.plugin import ChartTypePlugin


class DuplicatePreview(BaseModel):
    """Minimal frozen metadata; never part of native form_data or public input."""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["duplicate-chart-v1"]
    source_id: int
    source_uuid: str | None
    basis: ChartUpdateBasis
    name: str
    description: str | None
    cache_timeout: int | None
    warnings: list[str]


class MCPGetFormDataStateCommand(GetFormDataCommand):
    """Expose an authorized envelope without imposing cache-owner restrictions."""

    def get_state(self) -> TemporaryExploreState | None:
        """Use the ordinary read check and TTL refresh in one lookup."""
        return self._get_state()


@dataclass
class DuplicateSnapshot:
    """Validated handoff state and its authorized snapshot datasource."""

    params: str
    candidate: dict[str, Any]
    metadata: DuplicatePreview
    datasource_id: int
    datasource_type: str
    chart_type: str
    target: ChartDatasource | None


def load_duplicate_snapshot(key: str, source: Slice) -> DuplicateSnapshot:
    """Resolve a marked snapshot; never fall back to current source configuration."""
    guidance: str = (
        "Invalid or expired duplicate preview. Make a fresh duplicate preview."
    )
    try:
        state: TemporaryExploreState | None = MCPGetFormDataStateCommand(
            CommandParameters(key=key)
        ).get_state()
        if not state or not state.get("duplicate_preview"):
            raise MCPValidationError(guidance)
        # JSON validation accepts the serialized dataclass while strict field
        # validation rejects malformed server envelopes without coercing values.
        metadata: DuplicatePreview = DuplicatePreview.model_validate_json(
            json.dumps(state["duplicate_preview"])
        )
        params: str = state["form_data"]
        candidate: dict[str, Any] = json.loads(params)
        datasource_id: int = state["datasource_id"]
        datasource_type: str = (
            state["datasource_type"].value
            if hasattr(state["datasource_type"], "value")
            else state["datasource_type"]
        )
        if (
            metadata.source_id != source.id
            or metadata.source_uuid != (str(source.uuid) if source.uuid else None)
            or not isinstance(candidate, dict)
            or candidate.get("datasource") != f"{datasource_id}__{datasource_type}"
            or candidate.get("slice_id")
            or state.get("chart_id")
            or any(
                candidate.get(key)
                for key in ("dashboards", "dashboardId", "dashboard_id")
            )
        ):
            raise MCPValidationError(guidance)
    except (ValueError, TypeError, KeyError, ValidationError) as ex:
        raise MCPValidationError(guidance) from ex
    plugin: ChartTypePlugin | None = plugin_for_viz_type(candidate.get("viz_type"))
    if plugin is None or get_registry().get(plugin.chart_type) is None:
        raise MCPValidationError(
            "Snapshot chart type is not enabled for creation. "
            "Make a fresh duplicate preview using an enabled type."
        )
    target: ChartDatasource | None = None
    if datasource_type == "semantic_view":
        target = resolve_semantic_view(datasource_id)
        if target is None:
            raise MCPValidationError(
                "Snapshot datasource is not accessible. Make a fresh duplicate preview."
            )
    elif datasource_type == "table":
        dataset: SqlaTable | None = DatasetDAO.find_by_id(datasource_id)
        if dataset is None or not has_dataset_access(dataset):
            raise MCPValidationError(
                "Snapshot datasource is not accessible. Make a fresh duplicate preview."
            )
        normalized: dict[str, Any] | None = plugin.normalize_saved_form_data(
            deepcopy(candidate), lambda: build_dataset_context_from_orm(dataset)
        )
        if normalized is not None and normalized != candidate:
            raise MCPValidationError(
                "Snapshot selections need normalization. "
                "Make a fresh duplicate preview; "
                "the cached settings were not changed."
            )
    else:
        raise MCPValidationError(
            "Unsupported snapshot datasource type. Make a fresh duplicate preview."
        )
    return DuplicateSnapshot(
        params,
        candidate,
        metadata,
        datasource_id,
        datasource_type,
        plugin.chart_type,
        target,
    )
