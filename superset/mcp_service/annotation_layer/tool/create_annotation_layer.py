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

"""Create annotation layer FastMCP tool."""

import logging
from datetime import datetime, timezone

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.annotation_layer.create import CreateAnnotationLayerCommand
from superset.commands.annotation_layer.exceptions import (
    AnnotationLayerCreateFailedError,
    AnnotationLayerInvalidError,
)
from superset.extensions import event_logger
from superset.mcp_service.annotation_layer.schemas import (
    AnnotationLayerError,
    AnnotationLayerInfo,
    CreateAnnotationLayerRequest,
    serialize_annotation_layer,
)
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    report_tool_error,
)

logger = logging.getLogger(__name__)


@tool(
    tags=["mutate"],
    class_permission_name="Annotation",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Create annotation layer",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def create_annotation_layer(
    request: CreateAnnotationLayerRequest,
    ctx: Context,
) -> AnnotationLayerInfo | AnnotationLayerError:
    """Create an annotation layer (requires write access).

    The name must be unique. Use list_annotation_layers to discover
    existing layers and create_layer_annotation to add annotations.

    Example:
    ```json
    {"name": "Release events", "descr": "Deploys and incidents"}
    ```
    """
    await ctx.info("Creating annotation layer: name=%s" % (request.name,))

    try:
        with event_logger.log_context(action="mcp.create_annotation_layer"):
            layer = CreateAnnotationLayerCommand(
                {"name": request.name, "descr": request.descr}
            ).run()

        result = serialize_annotation_layer(layer)
        await ctx.info(
            "Annotation layer created: id=%s, name=%s" % (result.id, result.name)
        )
        return result
    except AnnotationLayerInvalidError as ex:
        await ctx.warning("Annotation layer validation failed: %s" % (ex,))
        return AnnotationLayerError.create(
            error=str(ex.normalized_messages()),
            error_type="ValidationError",
        )
    except AnnotationLayerCreateFailedError:
        logger.exception("Failed to create annotation layer")
        await ctx.error("Failed to create annotation layer")
        return AnnotationLayerError.create(
            error="Annotation layer could not be created.",
            error_type="CreateFailedError",
        )
    except Exception as e:
        await report_tool_error(ctx, "Failed to create annotation layer", e)
        return internal_error_response(
            AnnotationLayerError,
            "Failed to create annotation layer",
            e,
            log=False,
            error_type="InternalError",
            timestamp=datetime.now(timezone.utc),
        )
