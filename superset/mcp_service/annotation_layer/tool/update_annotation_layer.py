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

"""Update annotation layer FastMCP tool."""

import logging
from datetime import datetime, timezone
from typing import Any

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.annotation_layer.exceptions import (
    AnnotationLayerInvalidError,
    AnnotationLayerNotFoundError,
    AnnotationLayerUpdateFailedError,
)
from superset.commands.annotation_layer.update import UpdateAnnotationLayerCommand
from superset.extensions import event_logger
from superset.mcp_service.annotation_layer.schemas import (
    AnnotationLayerError,
    AnnotationLayerInfo,
    serialize_annotation_layer,
    UpdateAnnotationLayerRequest,
)
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    report_tool_error,
)

logger = logging.getLogger(__name__)

_UPDATABLE_FIELDS = ("name", "descr")


@tool(
    tags=["mutate"],
    class_permission_name="Annotation",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Update annotation layer",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def update_annotation_layer(
    request: UpdateAnnotationLayerRequest,
    ctx: Context,
) -> AnnotationLayerInfo | AnnotationLayerError:
    """Update an annotation layer's name and/or description (write access).

    Partial update: only fields present in the request are changed.
    Pass descr as null to clear the description.

    Example:
    ```json
    {"id": 1, "descr": "Updated description"}
    ```
    """
    await ctx.info("Updating annotation layer: id=%s" % (request.id,))

    properties: dict[str, Any] = {
        field: getattr(request, field)
        for field in _UPDATABLE_FIELDS
        if field in request.model_fields_set
    }
    if not properties:
        return AnnotationLayerError.create(
            error="At least one of name or descr must be provided.",
            error_type="ValidationError",
        )
    if "name" in properties and properties["name"] is None:
        return AnnotationLayerError.create(
            error="name cannot be null.",
            error_type="ValidationError",
        )

    try:
        with event_logger.log_context(action="mcp.update_annotation_layer"):
            layer = UpdateAnnotationLayerCommand(request.id, properties).run()

        result = serialize_annotation_layer(layer)
        await ctx.info(
            "Annotation layer updated: id=%s, name=%s" % (result.id, result.name)
        )
        return result
    except AnnotationLayerNotFoundError:
        await ctx.warning("Annotation layer not found: id=%s" % (request.id,))
        return AnnotationLayerError.create(
            error=f"Annotation layer with id '{request.id}' not found",
            error_type="not_found",
        )
    except AnnotationLayerInvalidError as ex:
        await ctx.warning("Annotation layer validation failed: %s" % (ex,))
        return AnnotationLayerError.create(
            error=str(ex.normalized_messages()),
            error_type="ValidationError",
        )
    except AnnotationLayerUpdateFailedError:
        logger.exception("Failed to update annotation layer")
        await ctx.error("Failed to update annotation layer")
        return AnnotationLayerError.create(
            error="Annotation layer could not be updated.",
            error_type="UpdateFailedError",
        )
    except Exception as e:
        await report_tool_error(
            ctx, "Failed to update annotation layer", e, id=request.id
        )
        return internal_error_response(
            AnnotationLayerError,
            "Failed to update annotation layer",
            e,
            log=False,
            error_type="InternalError",
            timestamp=datetime.now(timezone.utc),
        )
