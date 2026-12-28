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
Get dataset info FastMCP tool

This module contains the FastMCP tool for getting detailed information
about a specific dataset.
"""

import logging
from datetime import datetime, timezone
from typing import cast

from fastmcp import Context
from sqlalchemy.orm import joinedload, subqueryload
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.extensions import event_logger
from superset.mcp_service.dataset.dataset_utils import SQL_DATASET_SOURCE_GUIDANCE
from superset.mcp_service.dataset.schemas import (
    DatasetColumnPage,
    DatasetError,
    DatasetInfo,
    DatasetMetricPage,
    DatasetSummaryResponse,
    GetDatasetInfoRequest,
    serialize_dataset_object,
)
from superset.mcp_service.mcp_core import ModelGetInfoCore
from superset.mcp_service.privacy import (
    DATA_MODEL_METADATA_ERROR_TYPE,
    requires_data_model_metadata_access,
    user_can_view_data_model_metadata,
)
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    report_tool_error,
)

logger = logging.getLogger(__name__)


@tool(
    tags=["discovery"],
    class_permission_name="Dataset",
    annotations=ToolAnnotations(
        title="Get dataset info",
        readOnlyHint=True,
        destructiveHint=False,
        openWorldHint=False,
    ),
)
@requires_data_model_metadata_access
async def get_dataset_info(
    request: GetDatasetInfoRequest, ctx: Context
) -> (
    DatasetInfo
    | DatasetError
    | DatasetSummaryResponse
    | DatasetColumnPage
    | DatasetMetricPage
):
    """Get metadata by ID or UUID for SQL datasets only.

    For semantic views, start with list_semantic_views, then list_metrics scoped
    to the selected view and get_table for queries.

    Returns columns, metrics, and schema details. For progressive discovery, pass
    ``discovery={"section": "summary"}`` first, then request ``columns`` or
    ``metrics`` with optional search/page/page_size (default 25, maximum 100).
    Follow next_page with the same source/search/page_size. Discovery never loads
    all member relationships or returns SQL expressions. It cannot be combined
    with select_columns/column_fields. Omit discovery for the legacy response.

    IMPORTANT FOR LLM CLIENTS:
    - Use numeric ID (e.g., 123) or UUID string (e.g., "a1b2c3d4-...")
    - DO NOT use schema.table_name format (e.g., "public.customers")
    - To find a dataset ID, use the list_datasets tool first

    IMPORTANT - Saved Metrics vs Columns:
    The response includes both 'columns' (raw database columns) and 'metrics'
    (pre-defined saved metrics). When building chart configs, use saved_metric=true
    for metrics — do not treat them as columns. See instructions for details.

    The select_columns parameter controls which top-level fields are returned.
    Default fields: 'id', 'table_name', 'schema', 'database_name', 'database_id',
    'uuid', 'is_virtual', 'description', 'main_dttm_col',
    'currency_code_column', 'sql', 'url', 'columns', 'metrics'.
    Additional fields available on request: 'certified_by', 'certification_details',
    'changed_on', 'changed_on_humanized', 'created_on', 'created_on_humanized',
    'tags', 'schema_perm', 'offset', 'cache_timeout', 'params', 'template_params',
    'extra', 'is_favorite'.

    Example usage:
    ```json
    {
        "identifier": 123
    }
    ```

    Or with UUID:
    ```json
    {
        "identifier": "a1b2c3d4-5678-90ab-cdef-1234567890ab"
    }
    ```

    Or to fetch only columns metadata:
    ```json
    {
        "identifier": 123,
        "select_columns": ["columns"]
    }
    ```
    """
    await ctx.info(
        "Retrieving dataset information: identifier=%s" % (request.identifier,)
    )
    await ctx.debug(
        "Metadata cache settings: use_cache=%s refresh_metadata=%s force_refresh=%s"
        % (
            request.use_cache,
            request.refresh_metadata,
            request.force_refresh,
        )
    )

    # The decorator hides this tool from search; this check enforces direct calls.
    if not user_can_view_data_model_metadata():
        await ctx.warning("Dataset metadata lookup blocked by privacy controls")
        return DatasetError.create(
            error="You don't have permission to access dataset details for your role.",
            error_type=DATA_MODEL_METADATA_ERROR_TYPE,
        )

    if request.discovery is not None:
        from superset.mcp_service.dataset.discovery import discover_dataset

        try:
            with event_logger.log_context(action="mcp.get_dataset_info.discovery"):
                return discover_dataset(request)
        except Exception:
            logger.exception("Progressive dataset metadata lookup failed")
            return DatasetError.create(
                "Unable to retrieve dataset metadata.", "InternalError"
            )

    try:
        from superset.connectors.sqla.models import SqlaTable
        from superset.daos.dataset import DatasetDAO

        # Eager load columns, metrics, and database to avoid N+1 queries.
        # Without this, serialize_dataset_object triggers lazy loads for each
        # relationship, which can time out on datasets with many columns.
        eager_options = [
            subqueryload(SqlaTable.columns),
            subqueryload(SqlaTable.metrics),
            joinedload(SqlaTable.database),
        ]

        with event_logger.log_context(action="mcp.get_dataset_info.lookup"):
            tool = ModelGetInfoCore(
                dao_class=DatasetDAO,
                output_schema=DatasetInfo,
                error_schema=DatasetError,
                serializer=serialize_dataset_object,
                supports_slug=False,  # Datasets don't have slugs
                logger=logger,
                query_options=eager_options,
            )

            result = tool.run_tool(request.identifier)

        if isinstance(result, DatasetInfo):
            # Counted from the full dataset, before field selection or the
            # response size guard can cut either list.
            result.total_column_count = len(result.columns)
            result.total_metric_count = len(result.metrics)
            await ctx.info(
                "Dataset information retrieved successfully: "
                "dataset_id=%s, table_name=%s, columns_count=%s, metrics_count=%s"
                % (
                    result.id,
                    result.table_name,
                    len(result.columns) if result.columns else 0,
                    len(result.metrics) if result.metrics else 0,
                )
            )
            await ctx.debug(
                "Filtering response: select_columns=%s, column_fields=%s"
                % (request.select_columns, request.column_fields)
            )
            with event_logger.log_context(action="mcp.get_dataset_info.serialization"):
                return cast(
                    DatasetInfo,
                    result.model_dump(
                        mode="json",
                        by_alias=True,
                        context={
                            "select_columns": request.select_columns,
                            "column_fields": request.column_fields,
                        },
                    ),
                )
        else:
            if isinstance(result, DatasetError) and result.error_type == "not_found":
                result.error = f"{result.error}. {SQL_DATASET_SOURCE_GUIDANCE}"
            await ctx.warning(
                "Dataset retrieval failed: error_type=%s, error=%s"
                % (result.error_type, result.error)
            )

        return result

    except Exception as e:
        await report_tool_error(
            ctx, "Failed to get dataset info", e, identifier=request.identifier
        )
        return internal_error_response(
            DatasetError,
            "Failed to get dataset info",
            e,
            log=False,
            error_type="InternalError",
            timestamp=datetime.now(timezone.utc),
        )
