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

"""Delete layer annotation FastMCP tool."""

import logging

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.annotation_layer.annotation.delete import (
    DeleteAnnotationCommand,
)
from superset.commands.annotation_layer.annotation.exceptions import (
    AnnotationDeleteFailedError,
    AnnotationNotFoundError,
)
from superset.extensions import event_logger
from superset.mcp_service.annotation_layer.schemas import (
    DeleteLayerAnnotationRequest,
    DeleteLayerAnnotationResponse,
)
from superset.mcp_service.utils.tool_errors import report_tool_error

logger = logging.getLogger(__name__)


@tool(
    tags=["mutate"],
    class_permission_name="Annotation",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Delete layer annotation",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def delete_layer_annotation(
    request: DeleteLayerAnnotationRequest,
    ctx: Context,
) -> DeleteLayerAnnotationResponse:
    """Delete an annotation from a layer (requires write access).

    Destructive and permanent. The annotation must belong to the
    given layer.

    Example:
    ```json
    {"layer_id": 1, "annotation_id": 42}
    ```
    """
    await ctx.info(
        "Deleting annotation: layer_id=%s, annotation_id=%s"
        % (request.layer_id, request.annotation_id)
    )

    try:
        with event_logger.log_context(action="mcp.delete_layer_annotation"):
            DeleteAnnotationCommand(
                [request.annotation_id], layer_id=request.layer_id
            ).run()

        await ctx.info(
            "Annotation deleted: layer_id=%s, annotation_id=%s"
            % (request.layer_id, request.annotation_id)
        )
        return DeleteLayerAnnotationResponse(
            success=True,
            deleted_id=request.annotation_id,
            layer_id=request.layer_id,
            message=(
                f"Annotation {request.annotation_id} deleted successfully "
                f"from layer {request.layer_id}"
            ),
        )
    except AnnotationNotFoundError:
        await ctx.warning(
            "Annotation not found: layer_id=%s, annotation_id=%s"
            % (request.layer_id, request.annotation_id)
        )
        return DeleteLayerAnnotationResponse(
            success=False,
            layer_id=request.layer_id,
            error=(
                f"Annotation '{request.annotation_id}' not found in layer "
                f"'{request.layer_id}'"
            ),
            error_type="not_found",
        )
    except AnnotationDeleteFailedError:
        logger.exception("Failed to delete annotation")
        await ctx.error("Failed to delete annotation")
        return DeleteLayerAnnotationResponse(
            success=False,
            layer_id=request.layer_id,
            error="Annotation could not be deleted.",
            error_type="DeleteFailedError",
        )
    except Exception as e:
        await report_tool_error(
            ctx,
            "Failed to delete annotation",
            e,
            layer_id=request.layer_id,
            annotation_id=request.annotation_id,
        )
        raise
