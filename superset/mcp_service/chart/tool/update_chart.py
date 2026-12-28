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
MCP tool: update_chart
"""

import logging
import time
from copy import deepcopy
from typing import Annotated, Any

from fastmcp import Context
from pydantic import Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset import security_manager
from superset.commands.chart.update import ChartUpdateBasis
from superset.commands.exceptions import CommandException
from superset.common.form_data_query_context import is_raw_query_mode
from superset.exceptions import (
    OAuth2Error,
    OAuth2RedirectError,
    SupersetSecurityException,
)
from superset.extensions import event_logger
from superset.mcp_service.chart.chart_helpers import (
    canonicalize_operation_form_data,
    extract_form_data_key_from_url,
    find_chart_by_identifier,
)
from superset.mcp_service.chart.chart_utils import (
    analyze_chart_capabilities,
    analyze_chart_semantics,
    DatasetValidationResult,
    generate_chart_name,
    map_config_to_form_data,
    merge_form_data_for_update,
    merge_gantt_ui_config,
    merge_interactive_pivot_ui_config,
    merge_table_column_config,
    validate_chart_dataset,
)
from superset.mcp_service.chart.compile import (
    _compile_chart,
    CompileResult,
    validate_and_compile,
)
from superset.mcp_service.chart.datasource_resolver import (
    build_context_from_explorable,
    ChartDatasource,
    normalize_semantic_gantt_form_data,
    resolve_semantic_view,
    validate_semantic_view_config,
    validate_semantic_view_form_data,
    view_not_found_error,
)
from superset.mcp_service.chart.metric_patch import replace_native_metrics
from superset.mcp_service.chart.plugin import ChartTypePlugin
from superset.mcp_service.chart.registry import get_registry, plugin_for_viz_type
from superset.mcp_service.chart.response_preflight import (
    finalize_generate_chart_response,
)
from superset.mcp_service.chart.schemas import (
    AccessibilityMetadata,
    ChartConfig,
    ChartError,
    ColumnRef,
    GenerateChartResponse,
    PerformanceMetadata,
    TableChartConfig,
    UpdateChartRequest,
)
from superset.mcp_service.chart.semantic_reselection import (
    has_dormant_table_grain,
    prove_table_reselection,
)
from superset.mcp_service.chart.validation.dataset_validator import (
    GanttSemanticNormalizationError,
)
from superset.mcp_service.common.error_schemas import (
    ChartGenerationError,
    DatasetContext,
)
from superset.mcp_service.utils.oauth2_utils import (
    build_oauth2_redirect_message,
    OAUTH2_CONFIG_ERROR_MESSAGE,
)
from superset.mcp_service.utils.tool_errors import (
    log_tool_exception,
    MCPValidationError,
    safe_error,
    tool_error_message,
)
from superset.mcp_service.utils.url_utils import get_superset_base_url
from superset.models.slice import Slice
from superset.semantic_layers.access import SemanticLayersDisabledError
from superset.time_range_limits.telemetry import limit_path
from superset.utils import json
from superset.utils.core import DatasourceType

logger = logging.getLogger(__name__)


def _finalize_response(payload: object) -> GenerateChartResponse:
    """Validate and preflight every public update response."""
    return finalize_generate_chart_response(
        GenerateChartResponse.model_validate(payload)
    )


def _get_existing_form_data(chart: Any) -> dict[str, Any]:
    """Return saved form data with the authoritative chart visualization type."""
    parsed: dict[str, Any] = {}
    if getattr(chart, "params", None):
        try:
            value = json.loads(chart.params)
        except (ValueError, TypeError):
            value = None
        if isinstance(value, dict):
            parsed = value
        else:
            logger.warning(
                "Failed to parse existing chart.params for chart %s", chart.id
            )
    if isinstance(viz_type := getattr(chart, "viz_type", None), str):
        parsed["viz_type"] = viz_type
    return parsed


def _validation_error_response(message: str, details: str) -> GenerateChartResponse:
    return GenerateChartResponse.model_validate(
        {
            "chart": None,
            "error": {
                "error_type": "ValidationError",
                "message": message,
                "details": details,
            },
            "success": False,
            "schema_version": "2.0",
            "api_version": "v1",
        }
    )


def _missing_config_or_name_error() -> GenerateChartResponse:
    return _validation_error_response(
        message=(
            "Either 'config', 'replace_metrics', 'add_columns', 'chart_name', "
            "or 'dataset_id' must be "
            "provided."
        ),
        details=(
            "Use config for visualization changes, replace_metrics for pure metric "
            "swaps, add_columns to append table "
            "columns without replacing existing columns, chart_name for renaming, "
            "or dataset_id to rebind the chart to a different dataset."
        ),
    )


def _wrapped_form_data_for_response(
    new_form_data: dict[str, Any] | None,
) -> dict[str, Any]:
    """Return form data without changing SQL metric strings."""
    payload = dict(new_form_data) if new_form_data is not None else {}
    return payload


def _entry_key(entry: Any) -> str:
    """Stable identity for a form_data column or metric entry.

    Metric lists mix saved-metric names with adhoc metric dicts, so entries
    are not reliably hashable. Serializing gives every shape a comparable
    key without dropping the unhashable ones.
    """
    return json.dumps(entry, sort_keys=True, default=str)


def _extend_without_duplicates(existing: list[Any], additions: Any) -> list[Any]:
    """Append entries that are not already present, preserving order.

    Column and metric order drives the rendered table layout, so appending
    keeps first-occurrence position rather than rebuilding from a set.
    """
    merged = list(existing)
    seen = {_entry_key(entry) for entry in merged}
    for entry in additions:
        key = _entry_key(entry)
        if key in seen:
            continue
        seen.add(key)
        merged.append(entry)
    return merged


def _append_table_columns(
    existing_form_data: dict[str, Any],
    columns: list[ColumnRef],
) -> dict[str, Any] | GenerateChartResponse:
    """Append table columns/metrics without replacing the saved column lists."""
    saved_plugin = plugin_for_viz_type(existing_form_data.get("viz_type"))
    if saved_plugin is None or not saved_plugin.supports_column_append:
        return _validation_error_response(
            message="'add_columns' is only supported for table charts.",
            details=(
                "Use 'config' to change a non-table chart; omitted settings keep "
                "their saved values."
            ),
        )

    merged = dict(existing_form_data)
    metric_columns = [column for column in columns if column.is_metric]
    dimension_columns = [column for column in columns if not column.is_metric]
    if is_raw_query_mode(existing_form_data):
        if metric_columns:
            return _validation_error_response(
                message="Cannot add metrics to a table in raw query mode.",
                details=(
                    "Raw tables accept only unaggregated columns in 'add_columns'. "
                    "Use 'config' with query_mode='aggregate' and the complete table "
                    "configuration to convert the chart before adding metrics."
                ),
            )
        merged["all_columns"] = _extend_without_duplicates(
            list(existing_form_data.get("all_columns") or []),
            (column.name for column in columns if column.name is not None),
        )
        return merged

    # map_config_to_form_data() infers query_mode from the columns handed to
    # it, so a dimension-only patch compiles to a raw table whose groupby is
    # empty. Route each kind by is_metric instead, to keep an aggregate chart
    # aggregate no matter which mix of columns is appended.
    metric_patch = (
        map_config_to_form_data(
            TableChartConfig(columns=metric_columns), include_disabled=True
        )
        if metric_columns
        else {}
    )
    merged["groupby"] = _extend_without_duplicates(
        list(existing_form_data.get("groupby") or []),
        (column.name for column in dimension_columns if column.name is not None),
    )
    merged["metrics"] = _extend_without_duplicates(
        list(existing_form_data.get("metrics") or []),
        metric_patch.get("metrics") or [],
    )
    return merged


def _merge_replacement_config(
    existing_form_data: dict[str, Any],
    new_form_data: dict[str, Any],
    parsed_config: Any,
    *,
    dataset_rebind: bool = False,
) -> dict[str, Any]:
    """Merge a replacement config through the plugin-aware update merge.

    An explicit empty filter list clears saved filters; plugins that generate
    their own time binding (Gantt) keep it through that clear.
    """
    return merge_form_data_for_update(
        existing_form_data,
        new_form_data,
        parsed_config,
        dataset_rebind=dataset_rebind,
    )


def _chart_datasource_type(chart: Slice) -> str:
    """Return the persisted source family without inferring it from the ID."""
    value: object = getattr(chart, "datasource_type", DatasourceType.TABLE.value)
    if not isinstance(value, str):
        return DatasourceType.TABLE.value
    if value not in (
        DatasourceType.TABLE.value,
        DatasourceType.SEMANTIC_VIEW.value,
        DatasourceType.QUERY.value,
        DatasourceType.SAVEDQUERY.value,
    ):
        raise MCPValidationError(f"Unsupported chart datasource type: {value}")
    return value


def _rebind_target(
    request: UpdateChartRequest, chart: Slice
) -> tuple[int | None, str, bool]:
    """Compare replacement identity using both family and resolved ID."""
    current_type: str = _chart_datasource_type(chart)
    target_id: int
    target_type: str
    if request.view_id is not None:
        # The entrypoint resolves UUIDs before building payloads or previews.
        if not isinstance(request.view_id, int):
            raise ValueError("Resolve the semantic view before building chart output")
        target_id, target_type = request.view_id, DatasourceType.SEMANTIC_VIEW.value
    elif request.dataset_id is not None:
        target_id, target_type = request.dataset_id, DatasourceType.TABLE.value
    else:
        return None, current_type, False
    return (
        target_id,
        target_type,
        (
            target_id != getattr(chart, "datasource_id", None)
            or target_type != current_type
        ),
    )


def _map_replacement_config(
    existing_form_data: dict[str, Any],
    parsed_config: Any,
    effective_dataset_id: int | None,
    temporal_columns: set[str] | None = None,
) -> dict[str, Any]:
    """Map a replacement config, allowing a disabled type only in place.

    Disabled chart types remain editable when the saved chart already uses
    them, but a different chart may not be converted into one.
    """
    saved_plugin: ChartTypePlugin | None = plugin_for_viz_type(
        existing_form_data.get("viz_type")
    )
    mapping_config = (
        saved_plugin.prepare_update_mapping(parsed_config)
        if saved_plugin is not None
        and saved_plugin.chart_type == parsed_config.chart_type
        else parsed_config
    )
    new_form_data: dict[str, Any] = map_config_to_form_data(
        mapping_config,
        dataset_id=effective_dataset_id,
        include_disabled=(
            saved_plugin is not None
            and saved_plugin.chart_type == parsed_config.chart_type
        ),
        temporal_columns=temporal_columns,
    )
    new_form_data.pop("_mcp_warnings", None)
    return new_form_data


def _source_rebind_payload(
    chart: Slice, rebind_id: int, rebind_type: str
) -> dict[str, Any]:
    """Keep stored params and compiled query aligned with every source rebind."""
    payload: dict[str, Any] = {
        "datasource_id": rebind_id,
        "datasource_type": rebind_type,
    }
    form_data: dict[str, Any] = _get_existing_form_data(chart)
    form_data = canonicalize_operation_form_data(
        form_data,
        datasource_id=rebind_id,
        datasource_type=rebind_type,
        chart_id=chart.id,
    )
    payload.update(params=json.dumps(form_data), query_context=None)
    return payload


def _is_dataset_rebind(request: UpdateChartRequest, chart: Any) -> bool:
    """Return whether a request changes the chart to a table datasource."""
    return request.dataset_id is not None and _rebind_target(request, chart)[2]


def _add_columns_rebind_error() -> GenerateChartResponse:
    """Require a complete replacement config when changing table datasets."""
    return _validation_error_response(
        message="Cannot combine 'add_columns' with a dataset rebind.",
        details=(
            "Dataset-bound roles from the previous dataset cannot be reused. "
            "Provide 'config' with the complete table configuration for the "
            "target dataset."
        ),
    )


def _dataset_rebind_config_error(chart: Any) -> GenerateChartResponse:
    """Require complete target roles rather than returning an empty query."""
    plugin = plugin_for_viz_type(getattr(chart, "viz_type", None))
    display_name = plugin.display_name if plugin is not None else "Chart"
    roles = plugin.dataset_rebind_roles if plugin is not None else "roles"
    return _validation_error_response(
        message=(
            f"{display_name} dataset rebind requires a complete {display_name} config."
        ),
        details=(
            f"Provide the chart type and complete {roles} valid on the target "
            "dataset. This prevents stale metric, groupby, and filter roles "
            "from the previous dataset from being retained."
        ),
    )


def _build_update_payload(  # noqa: C901
    request: UpdateChartRequest,
    chart: Any,
    parsed_config: Any = None,
    temporal_columns: set[str] | None = None,
) -> dict[str, Any] | GenerateChartResponse:
    """Build the update payload for a chart update.

    Returns a dict payload on success, or a GenerateChartResponse error
    when neither config nor chart_name nor dataset_id is provided.
    ``parsed_config`` is the pre-parsed chart config from the caller.
    """
    rebind_id: int | None
    rebind_type: str
    is_rebind: bool
    rebind_id, rebind_type, is_rebind = _rebind_target(request, chart)
    effective_dataset_id: int | None = (
        rebind_id
        if rebind_id is not None
        else (chart.datasource_id if chart.datasource_id else None)
    )

    if parsed_config is not None:
        existing_form_data = _get_existing_form_data(chart)
        new_form_data = _map_replacement_config(
            existing_form_data,
            parsed_config,
            effective_dataset_id if rebind_type == DatasourceType.TABLE.value else None,
            temporal_columns=temporal_columns,
        )
        dataset_rebind = is_rebind
        if not dataset_rebind:
            merge_table_column_config(existing_form_data, new_form_data)
            merge_interactive_pivot_ui_config(existing_form_data, new_form_data)
            merge_gantt_ui_config(existing_form_data, new_form_data)
        # Apply the same bounded registry used by preview updates. Cross-viz
        # changes cannot inherit source query roles; same-viz Sunburst updates
        # additionally preserve explicitly omitted native presentation state.
        new_form_data = _merge_replacement_config(
            existing_form_data,
            new_form_data,
            parsed_config,
            dataset_rebind=dataset_rebind,
        )
        new_form_data = canonicalize_operation_form_data(
            new_form_data,
            datasource_id=effective_dataset_id,
            datasource_type=rebind_type,
            chart_id=chart.id,
        )

        chart_name = (
            request.chart_name
            if request.chart_name
            else chart.slice_name or generate_chart_name(parsed_config)
        )

        payload: dict[str, Any] = {
            "slice_name": chart_name,
            "viz_type": new_form_data["viz_type"],
            "params": json.dumps(new_form_data),
            # Clear stale query_context so get_chart_data uses the updated params.
            "query_context": None,
        }
        if rebind_id is not None:
            payload["datasource_id"] = rebind_id
            payload["datasource_type"] = rebind_type
        return payload

    if request.replace_metrics is not None:
        if is_rebind:
            raise MCPValidationError(
                "Cannot combine replace_metrics with a datasource rebind; "
                "use full config"
            )
        patched, _ = replace_native_metrics(
            _get_existing_form_data(chart), request.replace_metrics
        )
        patched = canonicalize_operation_form_data(
            patched,
            datasource_id=effective_dataset_id,
            datasource_type=rebind_type,
            chart_id=chart.id,
        )
        return {
            "slice_name": request.chart_name or chart.slice_name,
            "viz_type": patched["viz_type"],
            "params": json.dumps(patched),
            "query_context": None,
        }

    if request.add_columns is not None:
        if _is_dataset_rebind(request, chart):
            return _add_columns_rebind_error()
        try:
            existing_form_data = json.loads(chart.params) if chart.params else {}
        except (ValueError, TypeError):
            existing_form_data = {}
        patched = _append_table_columns(existing_form_data, request.add_columns)
        if isinstance(patched, GenerateChartResponse):
            return patched
        patched = canonicalize_operation_form_data(
            patched,
            datasource_id=effective_dataset_id,
            datasource_type=rebind_type,
            chart_id=chart.id,
        )
        chart_name = request.chart_name or chart.slice_name
        additive_payload: dict[str, Any] = {
            "slice_name": chart_name,
            "viz_type": patched["viz_type"],
            "params": json.dumps(patched),
            "query_context": None,
        }
        if rebind_id is not None:
            additive_payload["datasource_id"] = rebind_id
            additive_payload["datasource_type"] = rebind_type
        return additive_payload

    # Table rebinds require complete config; semantic rebinds validate saved roles.
    if rebind_id is not None:
        if _is_dataset_rebind(request, chart):
            return _dataset_rebind_config_error(chart)
        payload = (
            {"datasource_id": rebind_id, "datasource_type": rebind_type}
            if request.dataset_id is not None
            else _source_rebind_payload(chart, rebind_id, rebind_type)
        )
        if request.chart_name:
            payload["slice_name"] = request.chart_name
        return payload

    # Name-only update: keep existing visualization, just rename
    if not request.chart_name:
        return _missing_config_or_name_error()
    return {"slice_name": request.chart_name}


def _build_preview_form_data(  # noqa: C901
    request: UpdateChartRequest,
    chart: Any,
    parsed_config: Any = None,
    temporal_columns: set[str] | None = None,
) -> dict[str, Any] | GenerateChartResponse:
    """Merge the existing chart's form_data with the requested changes.

    Used by the preview-first flow so the user can review edits in Explore
    before clicking Save. Returns the merged form_data dict on success, or a
    GenerateChartResponse error when neither config nor chart_name is given.
    ``parsed_config`` is the pre-parsed chart config from the caller.
    """
    existing_form_data = _get_existing_form_data(chart)

    rebind_id: int | None
    rebind_type: str
    is_rebind: bool
    rebind_id, rebind_type, is_rebind = _rebind_target(request, chart)
    effective_dataset_id: int | None = (
        rebind_id
        if rebind_id is not None
        else (chart.datasource_id if chart.datasource_id else None)
    )

    if parsed_config is not None:
        new_form_data = _map_replacement_config(
            existing_form_data,
            parsed_config,
            effective_dataset_id if rebind_type == DatasourceType.TABLE.value else None,
            temporal_columns=temporal_columns,
        )
        dataset_rebind = is_rebind
        if not dataset_rebind:
            merge_table_column_config(existing_form_data, new_form_data)
            merge_interactive_pivot_ui_config(existing_form_data, new_form_data)
            merge_gantt_ui_config(existing_form_data, new_form_data)
        # In the preview, an explicit filters list, including [], replaces saved
        # filters. An omitted filters field preserves them through the shallow merge.
        merged = _merge_replacement_config(
            existing_form_data,
            new_form_data,
            parsed_config,
            dataset_rebind=dataset_rebind,
        )
    elif request.replace_metrics is not None:
        if is_rebind:
            raise MCPValidationError(
                "Cannot combine replace_metrics with a datasource rebind; "
                "use full config"
            )
        merged, _ = replace_native_metrics(existing_form_data, request.replace_metrics)
    elif request.add_columns is not None:
        if _is_dataset_rebind(request, chart):
            return _add_columns_rebind_error()
        patched = _append_table_columns(existing_form_data, request.add_columns)
        if isinstance(patched, GenerateChartResponse):
            return patched
        merged = patched
    else:
        if not request.chart_name and rebind_id is None:
            return _missing_config_or_name_error()
        if _is_dataset_rebind(request, chart):
            return _dataset_rebind_config_error(chart)
        merged = dict(existing_form_data)

    if request.chart_name:
        merged["slice_name"] = request.chart_name
    elif chart.slice_name:
        merged["slice_name"] = chart.slice_name

    merged["slice_id"] = chart.id
    if effective_dataset_id:
        merged["datasource"] = f"{effective_dataset_id}__{rebind_type}"

    merged = canonicalize_operation_form_data(
        merged,
        datasource_id=effective_dataset_id,
        datasource_type=rebind_type,
        chart_id=chart.id,
    )

    return merged


def _validate_update_against_dataset(  # noqa: C901
    parsed_config: Any,
    form_data: dict[str, Any],
    chart: Any,
    dataset_id: int | None = None,
    run_compile_check: bool = True,
) -> GenerateChartResponse | None:
    """Run Tier 1 (schema) + Tier 2 (compile) validation against the chart's
    dataset. Returns ``None`` on success, or a :class:`GenerateChartResponse`
    error envelope on failure that callers should return as-is.

    When ``dataset_id`` is provided, validates against that dataset instead of
    the chart's existing datasource (used when rebinding to a new dataset).
    Pass ``run_compile_check=False`` to skip the Tier 2 live-query check (used
    for dataset-only rebinds where no new chart config is provided).
    """
    from superset.daos.dataset import DatasetDAO
    from superset.mcp_service.auth import has_dataset_access

    if dataset_id is not None:
        dataset = DatasetDAO.find_by_id(dataset_id)
        # A rebind names a caller-supplied dataset, so enforce the data-level
        # check the sibling tools run. Without it a column error could carry
        # the target's table, schema, database and column names on a security
        # manager whose datasource filter is broader than its access check.
        if dataset is not None and not has_dataset_access(dataset):
            dataset = None
    else:
        dataset = getattr(chart, "datasource", None)
        if dataset is None and getattr(chart, "datasource_id", None) is not None:
            dataset = DatasetDAO.find_by_id(chart.datasource_id)
    if dataset is None:
        missing_id = (
            dataset_id
            if dataset_id is not None
            else getattr(chart, "datasource_id", None)
        )
        return GenerateChartResponse.model_validate(
            {
                "chart": None,
                "error": {
                    "error_type": "DatasetNotAccessible",
                    "message": "Dataset is not accessible",
                    "details": (f"Dataset {missing_id} is missing or inaccessible."),
                },
                "success": False,
                "schema_version": "2.0",
                "api_version": "v1",
            }
        )

    canonical_form_data = canonicalize_operation_form_data(
        form_data,
        datasource_id=dataset.id,
        datasource_type=getattr(dataset, "type", "table"),
        chart_id=getattr(chart, "id", None),
    )
    form_data.clear()
    form_data.update(canonical_form_data)

    saved_state_plugin = plugin_for_viz_type(form_data.get("viz_type"))
    if saved_state_plugin is not None:
        from superset.mcp_service.chart.validation.dataset_validator import (
            build_dataset_context_from_orm,
        )

        normalized_form_data = saved_state_plugin.normalize_saved_form_data(
            form_data, lambda: build_dataset_context_from_orm(dataset)
        )
        if normalized_form_data is not None:
            form_data.clear()
            form_data.update(normalized_form_data)

    temporal_form_data = (
        _map_replacement_config(form_data, parsed_config, dataset.id)
        if parsed_config is not None
        else {}
    )
    try:
        merged_plugin = plugin_for_viz_type(form_data.get("viz_type"))
        merged_config = (
            merged_plugin.validate_merged_form_data(
                form_data, dataset.id, update_config=parsed_config
            )
            if merged_plugin is not None
            else None
        )
    except GanttSemanticNormalizationError as ex:
        return _validation_error_response(
            message="Gantt chart column roles are invalid",
            details=str(ex),
        )
    except ValueError as ex:
        return _validation_error_response(
            message="Chart configuration is invalid",
            details=str(ex),
        )
    if merged_config is not None:
        # Validation must describe the state that will actually be queried or
        # persisted, including any omitted series/subcategory values restored
        # from the saved chart.
        parsed_config = merged_config

    compile_result = validate_and_compile(
        parsed_config,
        form_data,
        dataset,
        run_compile_check=run_compile_check,
        temporal_form_data=temporal_form_data,
    )
    if compile_result.success:
        return None

    logger.warning(
        "update_chart validation failed for chart %s: %s",
        getattr(chart, "id", None),
        compile_result.error,
    )
    if compile_result.error_obj is not None:
        error_payload = compile_result.error_obj.model_dump()
    else:
        error_payload = {
            "error_type": "validation_error",
            "message": "Chart update validation failed",
            "details": compile_result.error or "",
            "error_code": compile_result.error_code,
            "suggestions": [],
        }
    return GenerateChartResponse.model_validate(
        {
            "chart": None,
            "error": error_payload,
            "success": False,
            "schema_version": "2.0",
            "api_version": "v1",
        }
    )


def _resolve_and_normalize_update_config(  # noqa: C901
    request: UpdateChartRequest,
    chart: Slice,
    rebind_id: int | None,
    rebind_type: str,
    is_rebind: bool,
    semantic_target: ChartDatasource | None = None,
) -> (
    tuple[UpdateChartRequest, ChartConfig | None, ChartConfig | None]
    | GenerateChartResponse
):
    """Resolve partial updates and normalize columns against the authorized target."""
    # config is already a typed ChartConfig | None (validated by Pydantic)
    try:
        config_plugin = (
            get_registry().get(request.config.chart_type, include_disabled=True)
            if request.config is not None
            else None
        )
        parsed_config = (
            config_plugin.resolve_update_config(
                request.config,
                _get_existing_form_data(chart),
                dataset_rebind=is_rebind,
            )
            if config_plugin is not None
            else request.config
        )
    except ValueError as ex:
        return _validation_error_response(
            f"Invalid {config_plugin.display_name if config_plugin else 'chart'} "
            "update configuration",
            str(ex),
        )
    validation_config = parsed_config
    if request.add_columns is not None:
        validation_config = TableChartConfig(columns=request.add_columns)

    # Normalize column case to match dataset canonical names
    # (mirrors generate_chart pipeline layer 4)
    # When rebinding to a new dataset, normalize against the target dataset —
    # not the chart's current datasource — so canonical names are resolved
    # against the schema that will actually be used after the update.
    # Semantic views use their authorized context, never a table lookup by ID.
    effective_norm_dataset_id: int | None = (
        rebind_id if rebind_id is not None else getattr(chart, "datasource_id", None)
    )
    norm_context: DatasetContext | None = None
    if (
        rebind_type == DatasourceType.SEMANTIC_VIEW.value
        and semantic_target is not None
        and (validation_config is not None or request.replace_metrics is not None)
    ):
        effective_norm_dataset_id = semantic_target.id
        if validation_config is not None:
            valid, error, norm_context = validate_semantic_view_config(
                validation_config, semantic_target, validate_temporal_values=False
            )
            if not valid:
                return GenerateChartResponse(success=False, error=error)
        else:
            norm_context = build_context_from_explorable(semantic_target)
    elif rebind_type != DatasourceType.TABLE.value:
        effective_norm_dataset_id = None
    if validation_config is not None and effective_norm_dataset_id is not None:
        from superset.mcp_service.chart.validation.dataset_validator import (
            DatasetValidator,
            NORMALIZATION_EXCEPTIONS,
        )

        try:
            validation_config = DatasetValidator.normalize_column_names(
                validation_config,
                effective_norm_dataset_id,
                dataset_context=norm_context,
            )
            if parsed_config is not None:
                parsed_config = validation_config
            else:
                request = request.model_copy(
                    update={"add_columns": validation_config.columns}
                )
        except GanttSemanticNormalizationError as ex:
            return _validation_error_response(
                message="Gantt chart column roles are invalid",
                details=str(ex),
            )
        except ValidationError as ex:
            return GenerateChartResponse(
                success=False, error=DatasetValidator.normalization_error(ex)
            )
        except NORMALIZATION_EXCEPTIONS as e:
            logger.warning("Column normalization failed for chart %s: %s", chart.id, e)

    if request.replace_metrics is not None and effective_norm_dataset_id is not None:
        from superset.mcp_service.chart.validation.dataset_validator import (
            DatasetValidator,
        )

        refs, error = DatasetValidator.normalize_metric_references(
            [entry.new for entry in request.replace_metrics],
            effective_norm_dataset_id,
            dataset_context=norm_context,
        )
        if error is not None:
            return GenerateChartResponse(success=False, error=error)
        request = request.model_copy(
            update={
                "replace_metrics": [
                    entry.model_copy(update={"new": ref})
                    for entry, ref in zip(request.replace_metrics, refs, strict=True)
                ]
            }
        )

    return request, parsed_config, validation_config


def _prepare_semantic_reselection(
    request: UpdateChartRequest,
    chart: Slice,
    parsed_config: ChartConfig | None,
    target: ChartDatasource | None,
    temporal_columns: set[str] | None,
    is_rebind: bool,
) -> dict[str, Any] | GenerateChartResponse | None:
    """Build one proven candidate when a semantic update needs certification."""
    if target is None or (
        request.config is None and request.replace_metrics is None and not is_rebind
    ):
        return None
    version: str | None = target.explorable.implementation.selection_identity_version
    if not isinstance(version, str):
        return None
    try:
        saved_state: Any = json.loads(chart.params) if chart.params else {}
        if not isinstance(saved_state, dict):
            raise ValueError("Saved chart state is not an object")
    except (ValueError, TypeError):
        return _validation_error_response(
            "Cannot verify saved selections",
            "Open the chart in Explore and reselect its fields before retrying.",
        )
    existing: dict[str, Any] = _get_existing_form_data(chart)
    if not is_rebind and existing.get("semantic_selection_version") == version:
        return None
    payload: dict[str, Any] | GenerateChartResponse = _build_update_payload(
        request, chart, parsed_config, temporal_columns=temporal_columns
    )
    if isinstance(payload, GenerateChartResponse):
        return payload
    candidate: dict[str, Any] = json.loads(payload.get("params", chart.params))
    # Omit only proven dormant duration metadata before certification. The
    # semantic query mapper otherwise requires a time axis for this extra.
    if has_dormant_table_grain(candidate, temporal_columns):
        candidate.pop("time_grain_sqla")
    category: str | None = prove_table_reselection(
        request.config,
        parsed_config,
        existing,
        candidate,
        temporal_columns=temporal_columns,
    )
    if category is not None:
        return _validation_error_response(
            "Complete semantic reselection is required",
            f"Cannot verify {category}; reselect them in Explore and save the chart. "
            "The chart was not updated.",
        )
    candidate["semantic_selection_version"] = version
    payload["params"] = json.dumps(candidate)
    return payload


def _check_reselection_target(
    target: ChartDatasource, certified: dict[str, Any], candidate: dict[str, Any]
) -> GenerateChartResponse | None:
    """Refuse publication if the authorized target contract changed."""
    refreshed: ChartDatasource | None = resolve_semantic_view(target.id)
    if (
        candidate != certified
        or refreshed is None
        or refreshed.form_data_datasource != target.form_data_datasource
        or refreshed.explorable.implementation.selection_identity_version
        != certified["semantic_selection_version"]
    ):
        return _validation_error_response(
            "Semantic target changed",
            "Reload the chart and reselect its fields in Explore before retrying.",
        )
    return None


def _validate_update_against_semantic_view(
    parsed_config: ChartConfig | None,
    view_id: int,
    form_data: dict[str, Any],
    run_compile_check: bool = True,
) -> GenerateChartResponse | None:
    """Validate selected and retained query roles against an authorized view."""
    target: ChartDatasource | None = resolve_semantic_view(view_id)
    if target is None:
        return GenerateChartResponse.model_validate(
            {
                "chart": None,
                "error": view_not_found_error(view_id).model_dump(),
                "success": False,
                "schema_version": "2.0",
                "api_version": "v1",
            }
        )
    temporal_form_data = (
        _map_replacement_config(form_data, parsed_config, target.id)
        if parsed_config is not None
        else {}
    )
    plugin: ChartTypePlugin | None = plugin_for_viz_type(form_data.get("viz_type"))
    try:
        # Config updates can inherit omitted roles; source-only rebinds retain
        # native saved shapes validated by validate_semantic_view_form_data.
        merged_config: ChartConfig | None = (
            plugin.validate_merged_form_data(
                form_data,
                target.id,
                dataset_context=lambda: build_context_from_explorable(target),
                update_config=parsed_config,
            )
            if plugin is not None and parsed_config is not None
            else None
        )
    except ValueError as ex:
        return _validation_error_response(
            message="Chart configuration is invalid", details=str(ex)
        )
    if merged_config is not None:
        parsed_config = merged_config
    error: ChartGenerationError | None = None
    if parsed_config is not None:
        is_valid: bool
        context: DatasetContext
        is_valid, error, context = validate_semantic_view_config(
            parsed_config, target, validate_temporal_values=False
        )
    if error is None:
        error = validate_semantic_view_form_data(
            form_data, target, temporal_form_data=temporal_form_data
        )
    if error is None and run_compile_check:
        compiled: CompileResult = _compile_chart(
            form_data, target.id, datasource_type=target.datasource_type.value
        )
        if not compiled.success:
            error = compiled.error_obj or ChartGenerationError(
                error_type="compile_error",
                message="The semantic chart query failed. The chart was not updated.",
                details=compiled.error or "Query validation failed",
                error_code=compiled.error_code,
            )
    if error is None:
        return None
    logger.warning(
        "update_chart validation failed against semantic view %s: %s",
        view_id,
        error.model_dump() if error else None,
    )
    return GenerateChartResponse.model_validate(
        {
            "chart": None,
            "error": error.model_dump() if error else None,
            "success": False,
            "schema_version": "2.0",
            "api_version": "v1",
        }
    )


def _validate_metric_patch_against_target(
    validation_config: ChartConfig | None,
    form_data: dict[str, Any],
    chart: Slice,
    target_id: int | None,
    target_type: str,
    run_compile_check: bool = True,
) -> GenerateChartResponse | None:
    """Validate new refs and every retained native role without remapping the patch."""
    error = _validate_update_against_target(
        validation_config,
        deepcopy(form_data),
        chart,
        target_id,
        target_type,
        run_compile_check=False,
    )
    if error is not None:
        return error
    if target_type == DatasourceType.TABLE.value:
        from superset.daos.dataset import DatasetDAO
        from superset.mcp_service.chart.compile import _native_reference_error
        from superset.mcp_service.chart.validation.dataset_validator import (
            build_dataset_context_from_orm,
        )

        dataset = DatasetDAO.find_by_id(target_id or chart.datasource_id)
        context = build_dataset_context_from_orm(dataset)
        if dataset is not None and context is not None:
            native_error = _native_reference_error(
                form_data, context, dataset.id, strict_all_form_refs=False
            )
            if native_error is not None:
                return GenerateChartResponse(success=False, error=native_error)
    if run_compile_check:
        compiled = _compile_chart(
            deepcopy(form_data),
            target_id or chart.datasource_id,
            datasource_type=target_type,
        )
        if not compiled.success:
            return GenerateChartResponse(
                success=False,
                error=compiled.error_obj
                or ChartGenerationError(
                    error_type="compile_error",
                    message="Chart metric replacement failed",
                    details=compiled.error or "Query validation failed",
                ),
            )
    return None


def _validate_update_against_target(
    parsed_config: ChartConfig | None,
    form_data: dict[str, Any],
    chart: Slice,
    target_id: int | None,
    target_type: str,
    run_compile_check: bool = True,
) -> GenerateChartResponse | None:
    """Validate the explicit replacement or the chart's retained source."""
    if target_type == DatasourceType.SEMANTIC_VIEW.value:
        view_id: int = target_id if target_id is not None else chart.datasource_id
        return _validate_update_against_semantic_view(
            parsed_config,
            view_id,
            form_data or _get_existing_form_data(chart),
            run_compile_check=run_compile_check,
        )
    if target_type != DatasourceType.TABLE.value:
        raise MCPValidationError(f"Unsupported chart datasource type: {target_type}")
    if _chart_datasource_type(chart) == DatasourceType.SEMANTIC_VIEW.value:
        target_access: DatasetValidationResult = validate_chart_dataset(
            target_id, check_access=True
        )
        if not target_access.is_valid:
            return GenerateChartResponse(
                success=False,
                error=ChartGenerationError(
                    error_type="DatasetNotAccessible",
                    message="Target dataset is not accessible",
                    details="The replacement dataset is missing or inaccessible.",
                ),
            )
        # Retained semantic names must resolve against the replacement table,
        # including a source-only rebind with no typed configuration.
        run_compile_check = True
    return _validate_update_against_dataset(
        parsed_config,
        form_data,
        chart,
        dataset_id=target_id,
        run_compile_check=run_compile_check,
    )


def _create_preview_url(
    chart: Any,
    form_data: dict[str, Any],
    datasource_id: int | None = None,
    datasource_type: str = "table",
) -> tuple[str, str | None, list[str]]:
    """Cache form_data and return (explore_url, form_data_key, warnings).

    The URL includes both ``slice_id`` and ``form_data_key`` so that when the
    user clicks Save in Explore, the edits overwrite the original chart.

    When ``datasource_id`` is provided, uses that datasource for the form_data
    cache instead of the chart's existing datasource (used when rebinding to a
    new dataset).
    """
    from superset.commands.explore.form_data.parameters import CommandParameters
    from superset.mcp_service.commands.create_form_data import MCPCreateFormDataCommand

    base_url = get_superset_base_url()

    effective_datasource_id = (
        datasource_id if datasource_id is not None else chart.datasource_id
    )

    if not effective_datasource_id:
        warning = (
            "Chart has no datasource; the preview URL shows the saved chart "
            "state, not the pending changes. Open the URL and apply the "
            "changes manually."
        )
        logger.warning(
            "Chart %s has no datasource_id; preview URL cannot embed "
            "form_data — user will see saved state.",
            chart.id,
        )
        return f"{base_url}/explore/?slice_id={chart.id}", None, [warning]

    form_data = canonicalize_operation_form_data(
        form_data,
        datasource_id=effective_datasource_id,
        datasource_type=datasource_type,
        chart_id=chart.id,
    )
    cmd_params = CommandParameters(
        datasource_type=DatasourceType(datasource_type),
        datasource_id=effective_datasource_id,
        chart_id=chart.id,
        tab_id=None,
        form_data=json.dumps(form_data),
    )
    form_data_key = MCPCreateFormDataCommand(cmd_params).run()
    explore_url = (
        f"{base_url}/explore/?form_data_key={form_data_key}&slice_id={chart.id}"
    )
    return explore_url, form_data_key, []


@tool(
    tags=["mutate"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(
        title="Update chart",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
@limit_path("mcp")
async def update_chart(  # noqa: C901
    request: Annotated[
        UpdateChartRequest,
        Field(
            description=(
                'Wrap as {"request": {...}}. '
                "generate_preview=True previews; False persists immediately. "
                "MUST display explore URL. identifier: ID/UUID, NOT chart name. "
                "Omit config to rename only; add_columns appends table columns; "
                "replace_metrics performs pure metric swaps without other edits."
            )
        ),
    ],
    ctx: Context,
) -> GenerateChartResponse:
    """Update existing chart with new configuration.

    IMPORTANT BEHAVIOR:
    - By default (generate_preview=True), a preview explore URL is returned
      so the user can review changes and click Save to overwrite the original
      chart (if they have permission).
    - Set generate_preview=False to persist the update immediately.
    - LLM clients MUST display the returned explore URL to users.
    - Use numeric ID or UUID string to identify the chart (NOT chart name).
    - config is optional — omit it to rename a chart without changing its visualization
    - To append table columns without restating the existing list, use add_columns
    - On a chart of the same type, leaving out xy 'kind', table 'viz_type' or
      big_number 'show_trendline' keeps the saved value instead of the default
    - To rebind the chart, pass dataset_id (table dataset) OR view_id (semantic
      view), never both. Charts on a semantic view may only use the view's saved
      metrics and dimensions (no ad-hoc expressions).

    config takes the same chart configuration as generate_chart; call
    get_chart_type_schema(chart_type) for a chart type's fields and examples.

    Example usage (preview, default):
    ```json
    {
        "identifier": 123,
        "config": {
            "chart_type": "xy",
            "x": {"name": "date"},
            "y": [{"name": "sales", "aggregate": "SUM"}],
            "kind": "line"
        }
    }
    ```

    Rename only (no config required):
    ```json
    {
        "identifier": 123,
        "chart_name": "Q1 Revenue"
    }
    ```

    Sunburst updates preserve omitted saved presentation and filter settings;
    pass filters=[] explicitly to clear filters.

    Add a table column while preserving existing columns and metrics.
    add_columns combines with chart_name to append and rename in one call.
    Columns already on the chart are ignored, so repeating a column is safe:
    ```json
    {
        "identifier": 123,
        "chart_name": "Go-Live Tracker",
        "add_columns": [{"name": "go_live_date", "aggregate": "MIN"}]
    }
    ```

    For a custom SQL metric (ratios, conditional aggregations, unit
    conversions), pass 'sql_expression' with a required 'label' instead of
    'name'+'aggregate'.

    Returns:
    - Updated chart info, form_data (reflects what was saved), and metadata
    - Preview URL and explore URL for further editing
    """
    start_time = time.time()

    try:
        with event_logger.log_context(action="mcp.update_chart.chart_lookup"):
            chart = find_chart_by_identifier(request.identifier)

        if not chart:
            display_id = str(request.identifier)[:200]
            not_found_msg = (
                f"No chart found with identifier: {display_id}."
                " Use list_charts to get valid chart IDs."
            )
            return _finalize_response(
                {
                    "chart": None,
                    "error": {
                        "error_type": "NotFound",
                        "message": not_found_msg,
                        "details": not_found_msg,
                    },
                    "success": False,
                    "schema_version": "2.0",
                    "api_version": "v1",
                }
            )

        semantic_target: ChartDatasource | None = None
        if request.view_id is not None:
            semantic_target = resolve_semantic_view(request.view_id)
            if semantic_target is None:
                return GenerateChartResponse(
                    success=False, error=view_not_found_error(request.view_id)
                )
            request = request.model_copy(update={"view_id": semantic_target.id})
        rebind_id: int | None
        rebind_type: str
        is_rebind: bool
        rebind_id, rebind_type, is_rebind = _rebind_target(request, chart)
        saved_plugin: ChartTypePlugin | None = plugin_for_viz_type(
            getattr(chart, "viz_type", None)
        )
        if (
            is_rebind
            and request.config is None
            and saved_plugin is not None
            and saved_plugin.requires_config_for_dataset_rebind
        ):
            return _dataset_rebind_config_error(chart)
        if _is_dataset_rebind(request, chart) and request.config is None:
            if request.add_columns is not None:
                return _add_columns_rebind_error()
            return _dataset_rebind_config_error(chart)

        # Validate dataset access before allowing update.
        # check_chart_data_access is the centralized data-level
        # permission check that complements the class-level RBAC
        # enforced by mcp_auth_hook.
        from superset.mcp_service.auth import check_chart_data_access

        validation_result: DatasetValidationResult | None
        if _chart_datasource_type(chart) == DatasourceType.SEMANTIC_VIEW.value:
            # Views share the id space with datasets: never look the id up
            # through DatasetDAO.
            existing_target: ChartDatasource | None = resolve_semantic_view(
                chart.datasource_id
            )
            if existing_target is None:
                error_msg: str = view_not_found_error(chart.datasource_id).message
                return GenerateChartResponse.model_validate(
                    {
                        "chart": None,
                        "error": {
                            "error_type": "DatasetNotAccessible",
                            "message": error_msg,
                            "details": error_msg,
                        },
                        "success": False,
                        "schema_version": "2.0",
                        "api_version": "v1",
                    }
                )
            if rebind_type == DatasourceType.SEMANTIC_VIEW.value:
                semantic_target = semantic_target or existing_target
            validation_result = None
        elif _chart_datasource_type(chart) in (
            DatasourceType.QUERY.value,
            DatasourceType.SAVEDQUERY.value,
        ):
            # Query-backed title updates retain chart authorization without
            # interpreting the query's numeric ID as a table dataset ID.
            try:
                security_manager.raise_for_access(chart=chart)
            except SupersetSecurityException:
                validation_result = DatasetValidationResult(
                    False, chart.datasource_id, None, [], "Chart is not accessible"
                )
            else:
                validation_result = None
        else:
            validation_result = check_chart_data_access(chart)
        if validation_result is not None and not validation_result.is_valid:
            error_msg = validation_result.error or "Chart's dataset is not accessible"
            return _finalize_response(
                {
                    "chart": None,
                    "error": {
                        "error_type": "DatasetNotAccessible",
                        "message": error_msg,
                        "details": error_msg,
                    },
                    "success": False,
                    "schema_version": "2.0",
                    "api_version": "v1",
                }
            )

        temporal_columns: set[str] | None = (
            {
                column.column_name
                for column in semantic_target.explorable.columns
                if column.is_dttm
            }
            if rebind_type == DatasourceType.SEMANTIC_VIEW.value
            and semantic_target is not None
            and request.config is not None
            else None
        )

        updated_chart: Any = None
        explore_url: str
        form_data_key: str | None = None
        warnings: list[str] = []
        saved = False
        new_form_data: dict[str, Any] | None = None

        resolved = _resolve_and_normalize_update_config(
            request, chart, rebind_id, rebind_type, is_rebind, semantic_target
        )
        if isinstance(resolved, GenerateChartResponse):
            return _finalize_response(resolved)
        request, parsed_config, validation_config = resolved
        if request.replace_metrics is not None:
            if is_rebind:
                raise MCPValidationError(
                    "Cannot combine replace_metrics with a datasource rebind; "
                    "use full config"
                )
            _, warnings = replace_native_metrics(
                _get_existing_form_data(chart), request.replace_metrics
            )

        prepared_payload: dict[str, Any] | GenerateChartResponse | None = (
            _prepare_semantic_reselection(
                request,
                chart,
                parsed_config,
                semantic_target,
                temporal_columns,
                is_rebind,
            )
        )
        if isinstance(prepared_payload, GenerateChartResponse):
            return _finalize_response(prepared_payload)
        certified_form_data: dict[str, Any] | None = (
            json.loads(prepared_payload["params"])
            if prepared_payload is not None
            else None
        )
        expected_basis: ChartUpdateBasis | None = (
            ChartUpdateBasis.from_chart(chart)
            if prepared_payload is not None and not request.generate_preview
            else None
        )

        if not request.generate_preview:
            from superset.commands.chart.update import UpdateChartCommand

            payload_or_error: dict[str, Any] | GenerateChartResponse = (
                prepared_payload
                if prepared_payload is not None
                else _build_update_payload(
                    request, chart, parsed_config, temporal_columns=temporal_columns
                )
            )
            if isinstance(payload_or_error, GenerateChartResponse):
                return _finalize_response(payload_or_error)

            # Extract form_data — present only for config updates, None for renames.
            if "params" in payload_or_error:
                new_form_data = json.loads(payload_or_error["params"])

            # Validate before persisting — catches bad column refs and runtime
            # SQL errors so we don't commit a chart that can't be queried.
            # Renames (no parsed_config and no dataset_id) skip validation since
            # form_data is untouched and no rebind is requested.
            if (
                validation_config is not None or request.replace_metrics is not None
            ) and new_form_data is not None:
                with event_logger.log_context(action="mcp.update_chart.validation"):
                    validator = (
                        _validate_metric_patch_against_target
                        if request.replace_metrics is not None
                        else _validate_update_against_target
                    )
                    validation_error = validator(
                        validation_config,
                        new_form_data,
                        chart,
                        rebind_id,
                        rebind_type,
                    )
                if validation_error is not None:
                    return _finalize_response(validation_error)
                # Validation canonicalizes preserved native Sunburst references.
                payload_or_error["params"] = json.dumps(new_form_data)
            elif rebind_id is not None:
                # Dataset-only updates still validate and compile the actual final
                # state. For a true rebind this is the scrubbed target state; for an
                # idempotent same-dataset update it is the preserved saved state.
                final_form_data = (
                    new_form_data
                    if new_form_data is not None
                    else _build_preview_form_data(request, chart, parsed_config)
                )
                if isinstance(final_form_data, GenerateChartResponse):
                    return _finalize_response(final_form_data)
                with event_logger.log_context(action="mcp.update_chart.validation"):
                    validation_error = _validate_update_against_target(
                        None,
                        final_form_data,
                        chart,
                        rebind_id,
                        rebind_type,
                        run_compile_check=rebind_type
                        != DatasourceType.SEMANTIC_VIEW.value,
                    )
                if validation_error is not None:
                    return _finalize_response(validation_error)
                if "params" in payload_or_error:
                    payload_or_error["params"] = json.dumps(final_form_data)

            if (
                rebind_id is not None
                and rebind_type == DatasourceType.SEMANTIC_VIEW.value
                and parsed_config is None
                and new_form_data is not None
            ):
                new_form_data = normalize_semantic_gantt_form_data(new_form_data)
                payload_or_error["params"] = json.dumps(new_form_data)

            with event_logger.log_context(action="mcp.update_chart.db_write"):
                if certified_form_data is not None and semantic_target is not None:
                    assert new_form_data is not None
                    target_error: GenerateChartResponse | None = (
                        _check_reselection_target(
                            semantic_target, certified_form_data, new_form_data
                        )
                    )
                    if target_error is not None:
                        return _finalize_response(target_error)
                command: UpdateChartCommand = (
                    UpdateChartCommand(
                        chart.id, payload_or_error, expected_basis=expected_basis
                    )
                    if expected_basis is not None
                    else UpdateChartCommand(chart.id, payload_or_error)
                )
                updated_chart = command.run()
            saved = True
            explore_url = (
                f"{get_superset_base_url()}/explore/?slice_id={updated_chart.id}"
            )
        else:
            preview_or_error: dict[str, Any] | GenerateChartResponse = (
                json.loads(prepared_payload["params"])
                if prepared_payload is not None
                else _build_preview_form_data(
                    request, chart, parsed_config, temporal_columns=temporal_columns
                )
            )
            if isinstance(preview_or_error, GenerateChartResponse):
                return _finalize_response(preview_or_error)

            # Validate before caching the form_data — same rationale as above.
            if validation_config is not None or request.replace_metrics is not None:
                with event_logger.log_context(action="mcp.update_chart.validation"):
                    validator = (
                        _validate_metric_patch_against_target
                        if request.replace_metrics is not None
                        else _validate_update_against_target
                    )
                    validation_error = validator(
                        validation_config,
                        preview_or_error,
                        chart,
                        rebind_id,
                        rebind_type,
                    )
                if validation_error is not None:
                    return _finalize_response(validation_error)
            elif rebind_id is not None:
                # Compile the exact state that will be cached, including preserved
                # same-dataset roles or the scrubbed state for a true rebind.
                with event_logger.log_context(action="mcp.update_chart.validation"):
                    validation_error = _validate_update_against_target(
                        None,
                        preview_or_error,
                        chart,
                        rebind_id,
                        rebind_type,
                        run_compile_check=rebind_type
                        != DatasourceType.SEMANTIC_VIEW.value,
                    )
                if validation_error is not None:
                    return _finalize_response(validation_error)

            if (
                rebind_id is not None
                and rebind_type == DatasourceType.SEMANTIC_VIEW.value
                and parsed_config is None
            ):
                preview_or_error = normalize_semantic_gantt_form_data(preview_or_error)
                new_form_data = preview_or_error

            with event_logger.log_context(action="mcp.update_chart.preview_link"):
                if certified_form_data is not None and semantic_target is not None:
                    target_error = _check_reselection_target(
                        semantic_target, certified_form_data, preview_or_error
                    )
                    if target_error is not None:
                        return _finalize_response(target_error)
                # Save payloads keep the name outside params; previews cache it inside.
                if prepared_payload is not None and "slice_name" in prepared_payload:
                    preview_or_error["slice_name"] = prepared_payload["slice_name"]
                explore_url, form_data_key, cache_warnings = _create_preview_url(
                    chart,
                    preview_or_error,
                    datasource_id=rebind_id,
                    datasource_type=rebind_type,
                )
                warnings.extend(cache_warnings)
            new_form_data = preview_or_error

        chart_for_analysis = updated_chart if saved else chart
        viz_type_for_analysis = (
            getattr(chart_for_analysis, "viz_type", None)
            if saved
            else (new_form_data or {}).get("viz_type")
        )
        capabilities = analyze_chart_capabilities(viz_type_for_analysis, parsed_config)
        semantics = analyze_chart_semantics(viz_type_for_analysis, parsed_config)

        execution_time = int((time.time() - start_time) * 1000)
        performance = PerformanceMetadata(
            query_duration_ms=execution_time,
            cache_status="miss",
            optimization_suggestions=[],
        )

        chart_name = (
            updated_chart.slice_name
            if saved and updated_chart and hasattr(updated_chart, "slice_name")
            else (
                request.chart_name
                or (chart.slice_name if hasattr(chart, "slice_name") else None)
                or (
                    generate_chart_name(parsed_config)
                    if parsed_config
                    else "Updated chart"
                )
            )
        )
        accessibility = AccessibilityMetadata(
            color_blind_safe=True,
            alt_text=(
                f"Updated chart showing {chart_name}"
                if saved
                else f"Updated chart preview showing {chart_name}"
            ),
            high_contrast_available=False,
        )

        # Generate previews for saved charts only. Unsaved previews rely on
        # the explore URL for interactive viewing.
        previews: dict[str, Any] = {}
        preview_errors: dict[str, ChartError] = {}
        if saved and updated_chart and request.preview_formats:
            try:
                with event_logger.log_context(action="mcp.update_chart.preview"):
                    from superset.mcp_service.chart.tool.get_chart_preview import (
                        _get_chart_preview_internal,
                        GetChartPreviewRequest,
                    )

                    for format_type in request.preview_formats:
                        preview_request = GetChartPreviewRequest(
                            identifier=str(updated_chart.id),
                            format=format_type,
                        )
                        preview_result = await _get_chart_preview_internal(
                            preview_request, ctx
                        )

                        if isinstance(preview_result, ChartError):
                            preview_errors[format_type] = preview_result
                        elif hasattr(preview_result, "content"):
                            previews[format_type] = preview_result.content

            except (
                OAuth2RedirectError,
                OAuth2Error,
                CommandException,
                SQLAlchemyError,
                KeyError,
                ValueError,
                TypeError,
                AttributeError,
            ) as e:
                logger.warning("Preview generation failed: %s", e)

        # Fallback: extract form_data_key from explore_url if not set
        if form_data_key is None:
            form_data_key = extract_form_data_key_from_url(explore_url)

        chart_id = updated_chart.id if saved and updated_chart else chart.id
        chart_uuid = (
            str(updated_chart.uuid)
            if saved and updated_chart and updated_chart.uuid
            else (str(chart.uuid) if chart.uuid else None)
        )
        viz_type = (
            updated_chart.viz_type
            if saved and updated_chart
            else (new_form_data or {}).get("viz_type", chart.viz_type)
        )

        result = {
            "chart": {
                "id": chart_id,
                "slice_name": chart_name,
                "viz_type": viz_type,
                "url": explore_url,
                "uuid": chart_uuid,
                "form_data_key": form_data_key,
                "is_unsaved_state": not saved,
            },
            "error": None,
            "warnings": request.sanitization_warnings + warnings,
            "form_data": _wrapped_form_data_for_response(new_form_data),
            "previews": previews,
            "preview_errors": preview_errors,
            "capabilities": capabilities.model_dump() if capabilities else None,
            "semantics": semantics.model_dump() if semantics else None,
            "explore_url": explore_url,
            "form_data_key": form_data_key,
            "api_endpoints": {
                "data": f"{get_superset_base_url()}/api/v1/chart/{chart_id}/data/",
                "export": (
                    f"{get_superset_base_url()}/api/v1/chart/{chart_id}/export/"
                ),
            },
            "performance": performance.model_dump() if performance else None,
            "accessibility": accessibility.model_dump() if accessibility else None,
            "success": True,
            "schema_version": "2.0",
            "api_version": "v1",
        }
        return _finalize_response(result)

    except GanttSemanticNormalizationError as ex:
        return _validation_error_response(
            message="Gantt chart column roles are invalid",
            details=str(ex),
        )
    except SemanticLayersDisabledError:
        return _finalize_response(
            {
                "success": False,
                "error": {
                    "error_type": "SemanticLayersDisabledError",
                    "message": SemanticLayersDisabledError.message,
                    "details": SemanticLayersDisabledError.message,
                },
            }
        )
    except OAuth2RedirectError as ex:
        await ctx.warning(
            "Chart update requires OAuth authentication: identifier=%s"
            % request.identifier
        )
        return _finalize_response(
            {
                "chart": None,
                "success": False,
                "error": {
                    "error_type": "OAUTH2_REDIRECT",
                    "message": build_oauth2_redirect_message(ex),
                    "details": "OAuth2 authentication required",
                },
            }
        )
    except OAuth2Error:
        await ctx.error("OAuth2 configuration error: chart_id=%s" % request.identifier)
        return _finalize_response(
            {
                "chart": None,
                "success": False,
                "error": {
                    "error_type": "OAUTH2_REDIRECT_ERROR",
                    "message": OAUTH2_CONFIG_ERROR_MESSAGE,
                    "details": "OAuth2 configuration or provider error",
                },
            }
        )
    except (
        CommandException,
        SQLAlchemyError,
        ValueError,
        KeyError,
        AttributeError,
    ) as e:
        from superset import db

        try:
            db.session.rollback()  # pylint: disable=consider-using-transaction
        except SQLAlchemyError:
            logger.warning(
                "Database rollback failed during error handling", exc_info=True
            )
        execution_time = int((time.time() - start_time) * 1000)
        log_tool_exception("Chart update failed", e, identifier=request.identifier)
        client_error = safe_error(e)
        return _finalize_response(
            {
                "chart": None,
                "error": {
                    "error_type": client_error.code,
                    "message": tool_error_message("Chart update failed", e),
                    "details": client_error.message,
                },
                "performance": {
                    "query_duration_ms": execution_time,
                    "cache_status": "error",
                    "optimization_suggestions": [],
                },
                "success": False,
                "schema_version": "2.0",
                "api_version": "v1",
            }
        )
