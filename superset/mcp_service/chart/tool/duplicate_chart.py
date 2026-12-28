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

"""Create a standalone chart from saved native state, with optional overrides."""

import logging
from copy import deepcopy
from typing import Annotated, Any

from fastmcp import Context
from pydantic import Field
from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.chart.create import CreateChartCommand
from superset.commands.chart.query_context_builder import build_query_context_config
from superset.commands.chart.update import ChartUpdateBasis
from superset.commands.exceptions import CommandException
from superset.commands.explore.form_data.parameters import CommandParameters
from superset.exceptions import OAuth2Error, OAuth2RedirectError
from superset.mcp_service.auth import check_chart_data_access
from superset.mcp_service.chart.chart_helpers import (
    _query_semantic_selection_version,
    canonicalize_operation_form_data,
    find_chart_by_identifier,
)
from superset.mcp_service.chart.compile import _compile_chart
from superset.mcp_service.chart.datasource_resolver import (
    resolve_semantic_view,
    view_not_found_error,
)
from superset.mcp_service.chart.duplicate_snapshot import (
    DuplicatePreview,
    load_duplicate_snapshot,
)
from superset.mcp_service.chart.metric_patch import replace_native_metrics
from superset.mcp_service.chart.preview_utils import (
    generate_preview_from_form_data,
    SUPPORTED_FORM_DATA_PREVIEW_FORMATS,
)
from superset.mcp_service.chart.registry import get_registry, plugin_for_viz_type
from superset.mcp_service.chart.response_preflight import (
    finalize_generate_chart_response,
)
from superset.mcp_service.chart.schemas import (
    ChartError,
    ChartInfo,
    ChartNameMixin,
    DuplicateChartRequest,
    GenerateChartResponse,
    UpdateChartRequest,
)
from superset.mcp_service.chart.tool.update_chart import (
    _build_preview_form_data,
    _chart_datasource_type,
    _check_reselection_target,
    _prepare_semantic_reselection,
    _resolve_and_normalize_update_config,
    _validate_metric_patch_against_target,
    _validate_update_against_target,
)
from superset.mcp_service.commands.create_form_data import MCPCreateFormDataCommand
from superset.mcp_service.common.error_schemas import ChartGenerationError
from superset.mcp_service.utils.oauth2_utils import (
    build_oauth2_redirect_message,
    OAUTH2_CONFIG_ERROR_MESSAGE,
)
from superset.mcp_service.utils.tool_errors import MCPValidationError, safe_error
from superset.mcp_service.utils.url_utils import get_superset_base_url
from superset.semantic_layers.access import SemanticLayersDisabledError
from superset.utils import json
from superset.utils.core import DatasourceType

logger = logging.getLogger(__name__)


def _error(
    error_type: str, message: str, details: str | None = None
) -> GenerateChartResponse:
    """Return the existing structured chart-tool error contract."""
    return finalize_generate_chart_response(
        GenerateChartResponse(
            success=False,
            error=ChartGenerationError(
                error_type=error_type, message=message, details=details or message
            ),
        )
    )


@tool(
    tags=["mutate"],
    class_permission_name="Chart",
    annotations=ToolAnnotations(
        title="Duplicate chart",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def duplicate_chart(  # noqa: C901
    request: Annotated[
        DuplicateChartRequest,
        Field(
            description=(
                'Wrap as {"request": {...}}. Copy saved chart settings without editing '
                "the source. Preview by default; save_chart=true creates a standalone "
                "copy. Read get_chart_info first. Display the returned URL."
            )
        ),
    ],
    ctx: Context,
) -> GenerateChartResponse:
    """Copy a saved chart, preserving native settings omitted from optional config.

    Use the source UUID or numeric ID. Config merges like update_chart, without
    rebinding the datasource.

    IMPORTANT: Pure metric swaps use replace_metrics, without config. Specify A/B for
    ambiguous Mixed selectors. Swap plus style/date/structural changes requires
    full config, including x and complete y/y_secondary arrays for Mixed.
    Dataset metrics require saved_metric=true. Copies are standalone.

    Preview creates no chart. Save the exact preview with identifier,
    form_data_key and save_chart=true; optional chart_name changes model metadata
    only. Do not repeat config or replace_metrics with a key. A key with
    save_chart=false replays the preview. Expired keys require a fresh preview.
    Source changes produce a warning, not a different saved configuration.
    URL is the full Mixed preview; non-URL outputs may show Query A only.
    Direct and key saves preserve description/cache_timeout; Explore Save does not.
    """
    chart_id: int | None = None
    chart_uuid: str | None = None
    datasource_id: int | None = None
    chart_type: str | None = None
    try:
        source = find_chart_by_identifier(request.identifier)
        if source is None:
            return _error(
                "NotFound",
                f"No chart found with identifier: {str(request.identifier)[:200]}. "
                "Use list_charts to get valid chart IDs.",
            )
        basis = ChartUpdateBasis.from_chart(source)
        snapshot_params: str | None = None
        provenance: dict[str, Any] | None = None
        if request.form_data_key is not None:
            # Source visibility uses the existing lookup; data access is checked
            # independently of the cache's snapshot datasource.
            source_access = check_chart_data_access(source)
            if not source_access.is_valid:
                return _error(
                    "DatasetNotAccessible",
                    source_access.error or "Source is not accessible",
                )
            snapshot = load_duplicate_snapshot(request.form_data_key, source)
            snapshot_params = snapshot.params
            candidate = deepcopy(snapshot.candidate)
            datasource_id, source_type = (
                snapshot.datasource_id,
                snapshot.datasource_type,
            )
            target, chart_type = snapshot.target, snapshot.chart_type
            name = request.chart_name or snapshot.metadata.name
            description, cache_timeout = (
                snapshot.metadata.description,
                snapshot.metadata.cache_timeout,
            )
            warnings = [*snapshot.metadata.warnings, *request.sanitization_warnings]
            if snapshot.metadata.basis != basis:
                warnings.append(
                    "The source chart changed after this preview. "
                    + (
                        "Saved the previewed configuration; "
                        "newer source changes were not included."
                        if request.save_chart
                        else "This preview uses the earlier source configuration."
                    )
                )
            if request.save_chart:
                validation = _validate_metric_patch_against_target(
                    None,
                    candidate,
                    source,
                    datasource_id,
                    source_type,
                    run_compile_check=False,
                )
                if validation is not None:
                    return finalize_generate_chart_response(validation)
        else:
            source_type = _chart_datasource_type(source)
            if source_type not in (
                DatasourceType.TABLE.value,
                DatasourceType.SEMANTIC_VIEW.value,
            ):
                raise MCPValidationError(
                    f"Unsupported chart datasource type: {source_type}"
                )

            target = None
            if source_type == DatasourceType.SEMANTIC_VIEW.value:
                target = resolve_semantic_view(source.datasource_id)
                if target is None:
                    return _error(
                        "DatasetNotAccessible",
                        view_not_found_error(source.datasource_id).message,
                    )
            else:
                access = check_chart_data_access(source)
                if not access.is_valid:
                    return _error(
                        "DatasetNotAccessible",
                        access.error or "Chart's dataset is not accessible",
                    )

            try:
                original = json.loads(source.params)
                if not isinstance(original, dict) or not original:
                    raise ValueError("Saved chart state is not an object")
            except (ValueError, TypeError):
                return _error(
                    "ValidationError",
                    "Cannot copy saved chart state",
                    "Open the source in Explore and save valid chart settings "
                    "before retrying.",
                )
            candidate = deepcopy(original)
            candidate["viz_type"] = source.viz_type
            candidate = canonicalize_operation_form_data(
                candidate,
                datasource_id=source.datasource_id,
                datasource_type=source_type,
                chart_id=source.id,
            )

            # Creation requires an enabled plugin even when the source can still be
            # edited in place. Owner lookup alone intentionally includes disabled types.
            owner = plugin_for_viz_type(source.viz_type)
            chart_type = (
                request.config.chart_type
                if request.config is not None
                else (owner.chart_type if owner else None)
            )
            if chart_type is None or get_registry().get(chart_type) is None:
                raise MCPValidationError(
                    f"Chart type {chart_type or source.viz_type!r} is not available "
                    "for chart creation. Use an enabled MCP chart type."
                )

            warnings = list(request.sanitization_warnings)
            name = request.chart_name or ""
            if not name:
                normalized_name = ChartNameMixin(
                    chart_name=f"Copy of {source.slice_name or 'chart'}"[:250]
                )
                name = normalized_name.chart_name or "Copy of chart"
                warnings.extend(normalized_name.sanitization_warnings)
            datasource_id = source.datasource_id
            if datasource_id is None:
                return _error(
                    "DatasetNotAccessible", "Chart's dataset is not accessible"
                )
            description, cache_timeout = source.description, source.cache_timeout
            if request.config is not None or request.replace_metrics is not None:
                internal = UpdateChartRequest(
                    identifier=request.identifier,
                    config=request.config,
                    replace_metrics=request.replace_metrics,
                )
                resolved = _resolve_and_normalize_update_config(
                    internal, source, None, source_type, False, target
                )
                if isinstance(resolved, GenerateChartResponse):
                    return finalize_generate_chart_response(resolved)
                internal, parsed_config, validation_config = resolved
                if internal.replace_metrics is not None:
                    _, patch_warnings = replace_native_metrics(
                        candidate, internal.replace_metrics
                    )
                    warnings.extend(patch_warnings)
                temporal_columns = (
                    {
                        column.column_name
                        for column in target.explorable.columns
                        if column.is_dttm
                    }
                    if target is not None
                    else None
                )
                prepared = _prepare_semantic_reselection(
                    internal, source, parsed_config, target, temporal_columns, False
                )
                if isinstance(prepared, GenerateChartResponse):
                    return finalize_generate_chart_response(prepared)
                certified = (
                    json.loads(prepared["params"]) if prepared is not None else None
                )
                candidate = (
                    deepcopy(certified)
                    if certified is not None
                    else _build_preview_form_data(
                        internal, source, parsed_config, temporal_columns
                    )
                )
                if isinstance(candidate, GenerateChartResponse):
                    return finalize_generate_chart_response(candidate)
                validator = (
                    _validate_metric_patch_against_target
                    if internal.replace_metrics is not None
                    else _validate_update_against_target
                )
                validation = validator(
                    validation_config,
                    candidate,
                    source,
                    None,
                    source_type,
                    run_compile_check=False,
                )
                if validation is not None:
                    return finalize_generate_chart_response(validation)
                if certified is not None and target is not None:
                    validation = _check_reselection_target(target, certified, candidate)
                    if validation is not None:
                        return finalize_generate_chart_response(validation)

            if (
                request.config is None
                and source_type == DatasourceType.TABLE.value
                and owner is not None
            ):
                from superset.daos.dataset import DatasetDAO
                from superset.mcp_service.chart.validation.dataset_validator import (
                    build_dataset_context_from_orm,
                )

                # Normalize exact and metric-patched copies before saving or caching.
                # Snapshot consumption must never repair the reviewed settings.
                normalized = owner.normalize_saved_form_data(
                    candidate,
                    lambda: build_dataset_context_from_orm(
                        DatasetDAO.find_by_id(datasource_id)
                    ),
                )
                if normalized is not None:
                    candidate = normalized

            # Identity/name rewriting must follow the semantic proof recheck.
            candidate = canonicalize_operation_form_data(
                deepcopy(candidate),
                datasource_id=datasource_id,
                datasource_type=source_type,
                chart_id=None,
            )
            for key in ("dashboardId", "dashboard_id", "dashboards"):
                candidate.pop(key, None)
            candidate["slice_name"] = name
        if request.form_data_key is None or request.save_chart:
            compiled = _compile_chart(
                candidate, datasource_id, datasource_type=source_type
            )
            if not compiled.success:
                return finalize_generate_chart_response(
                    GenerateChartResponse(
                        success=False,
                        error=compiled.error_obj
                        or ChartGenerationError(
                            error_type="compile_error",
                            message="Chart query failed to execute. "
                            "The chart was not saved.",
                            details=compiled.error or "Query validation failed",
                            error_code=compiled.error_code,
                        ),
                    )
                )
            warnings.extend(compiled.warnings)

        if request.form_data_key is None and not request.save_chart:
            provenance = DuplicatePreview(
                kind="duplicate-chart-v1",
                source_id=source.id,
                source_uuid=str(source.uuid) if source.uuid else None,
                basis=basis,
                name=name,
                description=description,
                cache_timeout=cache_timeout,
                warnings=warnings,
            ).model_dump(mode="json")

        context: dict[str, Any] | None = None
        if request.save_chart:
            context = build_query_context_config(
                deepcopy(candidate), candidate["viz_type"], datasource_id, source_type
            )
            if context is not None and target is not None:
                version = _query_semantic_selection_version(candidate, None)
                if version == "unverified-external-selections" or (
                    isinstance(
                        target.explorable.implementation.selection_identity_version, str
                    )
                    and version is None
                ):
                    context = None
                elif version is not None:
                    for query in context["queries"]:
                        query.setdefault("extras", {})["semantic_selection_version"] = (
                            version
                        )
            if context is None:
                warnings.append(
                    "Saved query context could not be derived. Re-save in Explore "
                    "before using saved-data, report or CSV paths that require it."
                )
            created = CreateChartCommand(
                {
                    "slice_name": name,
                    "viz_type": candidate["viz_type"],
                    "datasource_id": datasource_id,
                    "datasource_type": source_type,
                    "params": snapshot_params
                    if snapshot_params is not None
                    else json.dumps(candidate),
                    "query_context": json.dumps(context)
                    if context is not None
                    else None,
                    "description": description,
                    "cache_timeout": cache_timeout,
                },
                bind_query_context=True,
            ).run()
            # Snapshot identity before awaits or optional rendering.
            # Read the allocated identity without refreshing an expired ORM row.
            state = inspect(created, raiseerr=False)
            identity = state.identity if state is not None else None
            chart_id = identity[0] if isinstance(identity, tuple) else created.id
            chart_uuid = str(created.uuid) if created.uuid else None
            candidate = canonicalize_operation_form_data(
                candidate,
                datasource_id=datasource_id,
                datasource_type=source_type,
                chart_id=chart_id,
            )

        base_url = get_superset_base_url()
        form_data_key: str | None = request.form_data_key
        try:
            if request.form_data_key is None or request.save_chart:
                form_data_key = MCPCreateFormDataCommand(
                    CommandParameters(
                        datasource_type=DatasourceType(source_type),
                        datasource_id=datasource_id,
                        chart_id=chart_id or 0,
                        tab_id=None,
                        form_data=json.dumps(candidate),
                    ),
                    duplicate_preview=provenance,
                ).run()
            if not form_data_key:
                raise ValueError("Form data cache did not return a key")
        except Exception:  # pylint: disable=broad-except
            # Cache backends may raise driver-specific errors after commit.
            if chart_id is None:
                raise
            logger.warning(
                "Copy %s saved but optional form-data caching failed",
                chart_id,
                exc_info=True,
            )
            warnings.append(
                "Chart saved, but preview caching failed. Use the saved chart URL."
            )
        explore_url = (
            f"{base_url}/explore/?slice_id={chart_id}"
            if chart_id is not None
            else f"{base_url}/explore/?form_data_key={form_data_key}"
        )
        response = GenerateChartResponse(
            chart=ChartInfo(
                id=chart_id,
                uuid=chart_uuid,
                slice_name=name,
                viz_type=candidate["viz_type"],
                datasource_id=datasource_id,
                datasource_type=source_type,
                url=explore_url,
                is_unsaved_state=chart_id is None,
                description=description,
                cache_timeout=cache_timeout,
            ),
            form_data=candidate,
            form_data_key=form_data_key,
            explore_url=explore_url,
            warnings=list(dict.fromkeys(warnings)),
        )
        if chart_id is not None:
            response.api_endpoints["export"] = (
                f"{base_url}/api/v1/chart/{chart_id}/export/"
            )
            if context is not None:
                response.api_endpoints["data"] = (
                    f"{base_url}/api/v1/chart/{chart_id}/data/"
                )
        if request.generate_preview:
            for preview_format in request.preview_formats:
                try:
                    if chart_id is not None:
                        from superset.mcp_service.chart.tool.get_chart_preview import (
                            _get_chart_preview_internal,
                            GetChartPreviewRequest,
                        )

                        preview = await _get_chart_preview_internal(
                            GetChartPreviewRequest(
                                identifier=str(chart_id), format=preview_format
                            ),
                            ctx,
                        )
                        if isinstance(preview, ChartError):
                            response.preview_errors[preview_format] = preview
                        elif hasattr(preview, "content"):
                            response.previews[preview_format] = preview.content
                    elif preview_format in SUPPORTED_FORM_DATA_PREVIEW_FORMATS:
                        content = generate_preview_from_form_data(
                            form_data=candidate,
                            dataset_id=datasource_id,
                            preview_format=preview_format,
                            datasource_type=source_type,
                        )
                        if isinstance(content, ChartError):
                            response.preview_errors[preview_format] = content
                        else:
                            response.previews[preview_format] = content
                except (
                    CommandException,
                    SQLAlchemyError,
                    ValueError,
                    KeyError,
                    TypeError,
                    AttributeError,
                    OAuth2Error,
                    OAuth2RedirectError,
                ) as ex:
                    response.preview_errors[preview_format] = ChartError(
                        error=safe_error(ex).message, error_type="PreviewError"
                    )
        return finalize_generate_chart_response(response)
    except Exception as ex:  # pylint: disable=broad-except
        # No post-commit enrichment failure may turn a completed write into a
        # failed mutation. A minimal response also avoids retrying the failing
        # URL/cache/serialization machinery while preserving the new identity.
        if chart_id is not None:
            logger.warning(
                "Chart %s saved but response enrichment failed", chart_id, exc_info=True
            )
            return GenerateChartResponse(
                chart=ChartInfo(
                    id=chart_id, uuid=chart_uuid, url=f"/explore/?slice_id={chart_id}"
                ),
                explore_url=f"/explore/?slice_id={chart_id}",
                warnings=[
                    "Chart saved, but optional response content could not be "
                    "returned. Do not retry the write; retrieve the chart by ID."
                ],
            )
        if isinstance(ex, SemanticLayersDisabledError):
            return _error(
                "SemanticLayersDisabledError", SemanticLayersDisabledError.message
            )
        if isinstance(ex, OAuth2RedirectError):
            return _error(
                "OAUTH2_REDIRECT",
                build_oauth2_redirect_message(ex),
                "OAuth2 authentication required",
            )
        if isinstance(ex, OAuth2Error):
            return _error(
                "OAUTH2_REDIRECT_ERROR",
                OAUTH2_CONFIG_ERROR_MESSAGE,
                "OAuth2 configuration or provider error",
            )
        if not isinstance(
            ex,
            (
                CommandException,
                SQLAlchemyError,
                KeyError,
                ValueError,
                TypeError,
                AttributeError,
            ),
        ):
            raise
        from superset import db

        try:
            db.session.rollback()  # pylint: disable=consider-using-transaction
        except SQLAlchemyError:
            logger.warning(
                "Database rollback failed during copy error handling", exc_info=True
            )
        logger.warning("Chart duplication failed", exc_info=True)
        from superset.mcp_service.utils.error_builder import ChartErrorBuilder

        return finalize_generate_chart_response(
            GenerateChartResponse(
                success=False,
                error=ChartErrorBuilder.build_error(
                    error_type="chart_generation_error",
                    template_key="generation_failed",
                    template_vars={
                        "reason": safe_error(ex).message,
                        "dataset_id": str(datasource_id),
                        "chart_type": str(chart_type),
                    },
                    error_code="CHART_GENERATION_FAILED",
                ),
            )
        )
