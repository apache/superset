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

"""MCP tool: get_compatible_dimensions

Returns dimensions compatible with the current metric/dimension selection.
"""

import logging

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations
from superset_core.semantic_layers.types import Dimension

from superset.extensions import event_logger
from superset.mcp_service.privacy import (
    DATA_MODEL_METADATA_ERROR_TYPE,
    requires_data_model_metadata_access,
    user_can_view_data_model_metadata,
)
from superset.mcp_service.semantic_layer.compatibility_errors import (
    compatibility_error_response,
)
from superset.mcp_service.semantic_layer.schemas import (
    CompatibleDimensionsResponse,
    DimensionInfo,
    GetCompatibleDimensionsRequest,
    SemanticLayerError,
)
from superset.mcp_service.utils.query_utils import (
    validate_names,
    validate_selection_names,
)
from superset.semantic_layers.access import (
    is_semantic_layers_enabled,
    SemanticLayersDisabledError,
)
from superset.semantic_layers.dimension_resolution import (
    dimension_support,
)

logger = logging.getLogger(__name__)


@tool(
    tags=["data", "semantic"],
    class_permission_name="Dataset",
    annotations=ToolAnnotations(
        title="Get compatible dimensions",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
@requires_data_model_metadata_access
async def get_compatible_dimensions(
    request: GetCompatibleDimensionsRequest,
    ctx: Context,
) -> CompatibleDimensionsResponse | SemanticLayerError:
    """Return dimensions compatible with the current metric/dimension selection.

    Used to drive progressive disclosure in query builders: after the user
    selects one or more metrics (and optionally some dimensions), this tool
    returns the dimensions that can validly be added without breaking the
    underlying query.

    Provide exactly one of ``dataset_id`` (built-in) or ``view_id`` (external).

    For built-in datasets, returns all groupby-enabled columns from the dataset.
    SQL datasets have no semantic compatibility constraints between metrics and
    dimensions, so all groupby columns are returned for any valid selection.
    Unknown names in ``selected_metrics`` or ``selected_dimensions`` are
    rejected with a ValidationError.

    For external semantic views, delegates to the view's
    ``get_compatible_dimensions`` implementation after rejecting unknown
    selected metric and dimension names with a ValidationError.

    Example:
    ```json
    {
        "selected_metrics": ["revenue"],
        "selected_dimensions": [],
        "view_id": 5
    }
    ```
    """
    await ctx.info(
        "Getting compatible dimensions: dataset_id=%s, view_id=%s, "
        "metrics=%s, dims=%s"
        % (
            request.dataset_id,
            request.view_id,
            request.selected_metrics,
            request.selected_dimensions,
        )
    )

    if request.view_id is not None and not is_semantic_layers_enabled():
        return SemanticLayerError.create(
            error=SemanticLayersDisabledError.message,
            error_type="SemanticLayersDisabledError",
        )

    if not user_can_view_data_model_metadata():
        return SemanticLayerError.create(
            error="You don't have permission to access dataset details for your role.",
            error_type=DATA_MODEL_METADATA_ERROR_TYPE,
        )

    if (request.dataset_id is None) == (request.view_id is None):
        return SemanticLayerError.create(
            error=(
                "Provide either dataset_id (built-in) or view_id (external)."
                if request.dataset_id is None
                else "Provide only one of dataset_id or view_id, not both."
            ),
            error_type="ValidationError",
        )

    return await _resolve_compatible_dimensions(request, ctx)


async def _resolve_compatible_dimensions(
    request: GetCompatibleDimensionsRequest,
    ctx: Context,
) -> CompatibleDimensionsResponse | SemanticLayerError:
    """Resolve members after the tool validates availability and source selection."""
    try:
        # ------------------------------------------------------------------
        # Built-in dataset path
        # ------------------------------------------------------------------
        if request.dataset_id is not None:
            if request.dimension_grains:
                return SemanticLayerError.create(
                    error="dimension_grains is only supported for semantic views.",
                    error_type="ValidationError",
                )
            from sqlalchemy.orm import subqueryload

            from superset.connectors.sqla.models import SqlaTable
            from superset.daos.dataset import DatasetDAO

            dataset_id: int = request.dataset_id
            with event_logger.log_context(
                action="mcp.get_compatible_dimensions.builtin"
            ):
                dataset: SqlaTable | None = DatasetDAO.find_by_id(
                    dataset_id,
                    query_options=[
                        subqueryload(SqlaTable.columns),
                        subqueryload(SqlaTable.metrics),
                    ],
                )

            if dataset is None:
                return SemanticLayerError.create(
                    error=f"No dataset found with id: {request.dataset_id}.",
                    error_type="NotFound",
                )

            valid_metrics = {m.metric_name for m in dataset.metrics}
            valid_columns = {c.column_name for c in dataset.columns}
            validation_errors = validate_names(
                request.selected_metrics,
                valid_metrics,
                "metric",
                list_valid_on_miss=True,
                full_list_hint="call list_metrics for the full list",
            )
            validation_errors.extend(
                validate_names(request.selected_dimensions, valid_columns, "dimension")
            )
            if validation_errors:
                return SemanticLayerError.create(
                    error="; ".join(validation_errors),
                    error_type="ValidationError",
                )

            # For built-in datasets all groupby columns are always compatible;
            # there's no per-metric compatibility constraint at the SQL level.
            dims: list[DimensionInfo] = [
                DimensionInfo(
                    name=col.column_name,
                    verbose_name=col.verbose_name or None,
                    description=col.description or None,
                    type=col.type or None,
                    is_dttm=bool(col.is_dttm),
                    groupby=bool(col.groupby),
                    filterable=bool(col.filterable),
                    source="builtin",
                )
                for col in dataset.columns
                if col.groupby
            ]

            await ctx.info("Compatible dimensions (builtin): count=%d" % len(dims))
            return CompatibleDimensionsResponse(
                compatible_dimensions=dims,
                source="builtin",
            )

        # ------------------------------------------------------------------
        # External semantic view path
        # ------------------------------------------------------------------
        from superset.daos.semantic_layer import SemanticViewDAO
        from superset.exceptions import SupersetSecurityException
        from superset.semantic_layers.models import ColumnMetadata, SemanticView

        view_id: int = request.view_id  # type: ignore[assignment]
        with event_logger.log_context(action="mcp.get_compatible_dimensions.external"):
            view: SemanticView | None = SemanticViewDAO.find_by_id(view_id)

        if view is None:
            return SemanticLayerError.create(
                error=f"No semantic view found with id: {view_id}.",
                error_type="NotFound",
            )

        try:
            view.raise_for_access()
        except SupersetSecurityException as ex:
            return SemanticLayerError.create(
                error=str(ex.error.message),
                error_type="AccessDenied",
            )

        selection_errors: list[str] = validate_selection_names(
            request.selected_metrics,
            request.selected_dimensions,
            {m.metric_name for m in view.metrics},
            {col.column_name for col in view.columns},
        )
        if selection_errors:
            return SemanticLayerError.create(
                error="; ".join(selection_errors), error_type="ValidationError"
            )

        compatible: dict[str, Dimension] = {
            dimension.name: dimension
            for dimension in view.get_compatible_dimension_metadata(
                request.selected_metrics,
                request.selected_dimensions,
                **(
                    {"dimension_grains": request.dimension_grains}
                    if request.dimension_grains
                    else {}
                ),
            )
        }

        # Enrich with full column metadata
        catalog: dict[str, Dimension] = {d.name: d for d in view._unique_dimensions}
        all_cols: dict[str, ColumnMetadata] = {
            col.column_name: col for col in view.columns
        }
        dims = [
            DimensionInfo(
                name=name,
                verbose_name=all_cols[name].verbose_name if name in all_cols else None,
                description=all_cols[name].description if name in all_cols else None,
                type=all_cols[name].type if name in all_cols else None,
                is_dttm=all_cols[name].is_dttm if name in all_cols else False,
                groupby=all_cols[name].groupby if name in all_cols else True,
                filterable=all_cols[name].filterable if name in all_cols else True,
                source="external",
                **dimension_support(compatible[name], catalog.get(name)),
            )
            for name in sorted(compatible)
        ]

        await ctx.info(
            "Compatible dimensions (external view id=%d): count=%d"
            % (view.id, len(dims))
        )
        return CompatibleDimensionsResponse(
            compatible_dimensions=dims,
            source="external",
        )

    except Exception as exc:  # noqa: BLE001
        return await compatibility_error_response(exc, ctx, "dimensions")
