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

"""Delete annotation layer FastMCP tool."""

import logging

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.annotation_layer.delete import DeleteAnnotationLayerCommand
from superset.commands.annotation_layer.exceptions import (
    AnnotationLayerDeleteFailedError,
    AnnotationLayerDeleteIntegrityError,
    AnnotationLayerNotFoundError,
)
from superset.extensions import event_logger
from superset.mcp_service.annotation_layer.schemas import (
    DeleteAnnotationLayerRequest,
    DeleteAnnotationLayerResponse,
)
from superset.mcp_service.utils.tool_errors import report_tool_error

logger = logging.getLogger(__name__)


@tool(
    tags=["mutate"],
    class_permission_name="Annotation",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Delete annotation layer",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def delete_annotation_layer(
    request: DeleteAnnotationLayerRequest,
    ctx: Context,
) -> DeleteAnnotationLayerResponse:
    """Delete an annotation layer by ID (requires write access).

    Destructive and permanent. A layer that still has annotations
    cannot be deleted; delete its annotations first with
    delete_layer_annotation.

    Example:
    ```json
    {"id": 1}
    ```
    """
    await ctx.info("Deleting annotation layer: id=%s" % (request.id,))

    try:
        with event_logger.log_context(action="mcp.delete_annotation_layer"):
            DeleteAnnotationLayerCommand([request.id]).run()

        await ctx.info("Annotation layer deleted: id=%s" % (request.id,))
        return DeleteAnnotationLayerResponse(
            success=True,
            deleted_id=request.id,
            message=f"Annotation layer {request.id} deleted successfully",
        )
    except AnnotationLayerNotFoundError:
        await ctx.warning("Annotation layer not found: id=%s" % (request.id,))
        return DeleteAnnotationLayerResponse(
            success=False,
            error=f"Annotation layer with id '{request.id}' not found",
            error_type="not_found",
        )
    except AnnotationLayerDeleteIntegrityError:
        await ctx.warning("Annotation layer has annotations: id=%s" % (request.id,))
        return DeleteAnnotationLayerResponse(
            success=False,
            error=(
                "Annotation layer has associated annotations. "
                "Delete its annotations first."
            ),
            error_type="ValidationError",
        )
    except AnnotationLayerDeleteFailedError:
        logger.exception("Failed to delete annotation layer")
        await ctx.error("Failed to delete annotation layer")
        return DeleteAnnotationLayerResponse(
            success=False,
            error="Annotation layer could not be deleted.",
            error_type="DeleteFailedError",
        )
    except Exception as e:
        await report_tool_error(
            ctx, "Failed to delete annotation layer", e, id=request.id
        )
        raise
