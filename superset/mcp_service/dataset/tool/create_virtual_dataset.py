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

import logging
from typing import Annotated, Any

from fastmcp import Context
from pydantic import Field
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.exceptions import SupersetGenericDBErrorException
from superset.extensions import event_logger
from superset.mcp_service.dataset.schemas import (
    CreateVirtualDatasetRequest,
    CreateVirtualDatasetResponse,
)
from superset.mcp_service.utils.tool_errors import report_tool_error, safe_error

logger = logging.getLogger(__name__)


def _build_update_props(
    request: CreateVirtualDatasetRequest, dataset: Any
) -> dict[str, Any]:
    update_props: dict[str, Any] = {}
    if request.metrics:
        # Merge existing metrics with new ones
        existing_metrics = [
            {"id": m.id, "metric_name": m.metric_name} for m in dataset.metrics
        ]
        update_props["metrics"] = existing_metrics + [
            m.model_dump(exclude_none=True) for m in request.metrics
        ]
    if request.calculated_columns:
        # Merge existing columns with new ones
        existing_cols = [
            {"id": c.id, "column_name": c.column_name} for c in dataset.columns
        ]
        update_props["columns"] = existing_cols + [
            c.model_dump(exclude_none=True) for c in request.calculated_columns
        ]
    return update_props


def _cleanup_failed_dataset(dataset_id: int) -> None:
    from superset.commands.dataset.delete import DeleteDatasetCommand

    try:
        DeleteDatasetCommand([dataset_id]).run()
    except Exception as cleanup_exc:
        logger.error(
            "Failed to clean up dataset %s after update error: %s",
            dataset_id,
            cleanup_exc,
        )


def _update_virtual_dataset(dataset_id: int, update_props: dict[str, Any]) -> Any:
    from superset.commands.dataset.exceptions import (
        DatasetInvalidError,
        DatasetUpdateFailedError,
    )
    from superset.commands.dataset.update import UpdateDatasetCommand

    try:
        return UpdateDatasetCommand(dataset_id, update_props).run()
    except Exception as exc:
        _cleanup_failed_dataset(dataset_id)
        if not isinstance(exc, (DatasetInvalidError, DatasetUpdateFailedError)):
            raise DatasetUpdateFailedError() from exc
        raise


async def _set_currency_column(
    ctx: Context, dataset: Any, column: str
) -> tuple[Any, str | None]:
    """Set the currency column of a new dataset; return the dataset and a warning."""
    from superset.commands.dataset.update import UpdateDatasetCommand

    if column not in {col.column_name for col in dataset.columns}:
        reason = f"'{column}' is not a column of the dataset"
    else:
        dataset_id = dataset.id
        try:
            with event_logger.log_context(
                action="mcp.create_virtual_dataset.set_currency_column"
            ):
                return (
                    UpdateDatasetCommand(
                        dataset_id, {"currency_code_column": column}
                    ).run(),
                    None,
                )
        except Exception as ex:
            await report_tool_error(
                ctx,
                "Setting currency_code_column failed",
                ex,
                level="warning",
                dataset_id=dataset_id,
            )
            reason = safe_error(ex).message.rstrip(".")
    return dataset, (
        f"currency_code_column was not set: {reason}. Set it with update_dataset."
    )


@tool(
    tags=["mutate"],
    class_permission_name="Dataset",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Create virtual dataset from SQL",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def create_virtual_dataset(  # noqa: C901
    request: Annotated[
        CreateVirtualDatasetRequest,
        Field(
            description=(
                'Wrap as {"request": {...}}. '
                "Provide SQL and a dataset name. Use returned id as dataset_id in "
                "generate_chart or generate_explore_link; "
                "pick chart columns from returned columns."
            )
        ),
    ],
    ctx: Context,
) -> CreateVirtualDatasetResponse:
    """Save a SQL query as a virtual dataset so it can be charted.

    Use this tool when a user wants to visualize data from a SQL query
    (e.g., a JOIN or complex aggregation) that doesn't map to a single
    physical table.

    Workflow:
    1. Call this tool with the SQL query and a dataset name
    2. Use the returned ``id`` as the ``dataset_id`` in generate_chart or
       generate_explore_link
    3. Use the returned ``columns`` list to pick columns for the chart config
    """
    await ctx.info(
        f"Creating virtual dataset: database_id={request.database_id}, "
        f"dataset_name={request.dataset_name!r}"
    )

    try:
        from superset.commands.dataset.create import CreateDatasetCommand
        from superset.commands.dataset.exceptions import (
            DatasetCreateFailedError,
            DatasetInvalidError,
            DatasetSoftDeletedTwinExistsError,
            DatasetUpdateFailedError,
        )
        from superset.mcp_service.utils.url_utils import get_superset_base_url

        # Create the virtual dataset — CreateDatasetCommand enforces access control
        # and validates that the database exists (raises DatasetInvalidError otherwise)
        with event_logger.log_context(action="mcp.create_virtual_dataset.create"):
            properties: dict[str, Any] = {
                "database": request.database_id,
                "table_name": request.dataset_name,
                "sql": request.sql,
            }
            if request.schema_name is not None:
                properties["schema"] = request.schema_name
            if request.catalog is not None:
                properties["catalog"] = request.catalog
            if request.description is not None:
                properties["description"] = request.description

            dataset = CreateDatasetCommand(properties).run()

            update_props = _build_update_props(request, dataset)
            if update_props:
                with event_logger.log_context(
                    action="mcp.create_virtual_dataset.update"
                ):
                    dataset = _update_virtual_dataset(dataset.id, update_props)

            warnings: list[str] = []
            if (currency_column := request.currency_code_column) is not None:
                # Only warn if this fails. Deleting the dataset could leave it in
                # the trash, where it blocks a retry under the same name.
                dataset, warning = await _set_currency_column(
                    ctx, dataset, currency_column
                )
                if warning:
                    warnings.append(warning)

        # Build response
        columns = [col.column_name for col in dataset.columns]
        dataset_url = (
            f"{get_superset_base_url()}"
            f"/explore/?datasource_type=table&datasource_id={dataset.id}"
        )

        await ctx.info(
            f"Virtual dataset created: id={dataset.id}, "
            f"dataset_name={dataset.table_name!r}, columns={columns}"
        )

        return CreateVirtualDatasetResponse(
            id=dataset.id,
            dataset_name=dataset.table_name,
            sql=request.sql,
            database_id=request.database_id,
            columns=columns,
            url=dataset_url,
            warnings=warnings,
        )

    except DatasetSoftDeletedTwinExistsError as exc:
        # Raised directly by validate() (not wrapped in DatasetInvalidError):
        # a soft-deleted dataset still occupies this physical table. Return the
        # actionable restore-or-rename message instead of an unexpected error.
        await ctx.warning(f"Virtual dataset blocked by soft-deleted twin: {exc}")
        return CreateVirtualDatasetResponse(
            id=None,
            dataset_name=request.dataset_name,
            sql=request.sql,
            database_id=request.database_id,
            columns=[],
            url=None,
            error=str(exc),
        )
    except DatasetInvalidError as exc:
        messages = exc.normalized_messages()
        await ctx.warning(f"Virtual dataset validation failed: {messages}")
        return CreateVirtualDatasetResponse(
            id=None,
            dataset_name=request.dataset_name,
            sql=request.sql,
            database_id=request.database_id,
            columns=[],
            url=None,
            error=str(messages),
        )
    except DatasetCreateFailedError as exc:
        message = await report_tool_error(
            ctx,
            "Failed to create dataset",
            exc,
            database_id=request.database_id,
        )
        return CreateVirtualDatasetResponse(
            id=None,
            dataset_name=request.dataset_name,
            sql=request.sql,
            database_id=request.database_id,
            columns=[],
            url=None,
            error=message,
        )
    except DatasetUpdateFailedError as exc:
        message = await report_tool_error(
            ctx,
            "Failed to update dataset metadata (creation rolled back)",
            exc,
            database_id=request.database_id,
        )
        return CreateVirtualDatasetResponse(
            id=None,
            dataset_name=request.dataset_name,
            sql=request.sql,
            database_id=request.database_id,
            columns=[],
            url=None,
            error=message,
        )
    except SupersetGenericDBErrorException as exc:
        # Defensive backstop for direct raises (see
        # test_create_virtual_dataset_sql_error_is_actionable).
        message = await report_tool_error(
            ctx,
            "Dataset SQL could not be executed",
            exc,
            level="warning",
            database_id=request.database_id,
        )
        return CreateVirtualDatasetResponse(
            id=None,
            dataset_name=request.dataset_name,
            sql=request.sql,
            database_id=request.database_id,
            columns=[],
            url=None,
            error=message,
        )
    except Exception as exc:
        await report_tool_error(
            ctx,
            "Unexpected error creating virtual dataset",
            exc,
            database_id=request.database_id,
        )
        raise
