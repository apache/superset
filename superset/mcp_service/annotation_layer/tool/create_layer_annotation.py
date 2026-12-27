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

"""Create layer annotation FastMCP tool."""

import logging
from datetime import datetime, timezone

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.annotation_layer.annotation.create import (
    CreateAnnotationCommand,
)
from superset.commands.annotation_layer.annotation.exceptions import (
    AnnotationCreateFailedError,
    AnnotationInvalidError,
)
from superset.commands.annotation_layer.exceptions import (
    AnnotationLayerNotFoundError,
)
from superset.extensions import event_logger
from superset.mcp_service.annotation_layer.schemas import (
    AnnotationInfo,
    AnnotationLayerError,
    CreateLayerAnnotationRequest,
    serialize_annotation,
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
        title="Create layer annotation",
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def create_layer_annotation(
    request: CreateLayerAnnotationRequest,
    ctx: Context,
) -> AnnotationInfo | AnnotationLayerError:
    """Create an annotation in an annotation layer (requires write access).

    short_descr must be unique within the layer and end_dttm must not be
    before start_dttm. Datetimes are ISO 8601; json_metadata is a JSON
    string.

    Example:
    ```json
    {"layer_id": 1, "short_descr": "Deploy v2",
     "start_dttm": "2026-01-01T00:00:00", "end_dttm": "2026-01-02T00:00:00"}
    ```
    """
    await ctx.info(
        "Creating annotation: layer_id=%s, short_descr=%s"
        % (request.layer_id, request.short_descr)
    )

    try:
        with event_logger.log_context(action="mcp.create_layer_annotation"):
            annotation = CreateAnnotationCommand(
                {
                    "layer": request.layer_id,
                    "short_descr": request.short_descr,
                    "long_descr": request.long_descr,
                    "start_dttm": request.start_dttm,
                    "end_dttm": request.end_dttm,
                    "json_metadata": request.json_metadata,
                }
            ).run()

        result = serialize_annotation(annotation)
        await ctx.info(
            "Annotation created: id=%s, layer_id=%s" % (result.id, result.layer_id)
        )
        return result
    except AnnotationLayerNotFoundError:
        await ctx.warning("Annotation layer not found: id=%s" % (request.layer_id,))
        return AnnotationLayerError.create(
            error=f"Annotation layer with id '{request.layer_id}' not found",
            error_type="not_found",
        )
    except AnnotationInvalidError as ex:
        await ctx.warning("Annotation validation failed: %s" % (ex,))
        return AnnotationLayerError.create(
            error=str(ex.normalized_messages()),
            error_type="ValidationError",
        )
    except AnnotationCreateFailedError:
        logger.exception("Failed to create annotation")
        await ctx.error("Failed to create annotation")
        return AnnotationLayerError.create(
            error="Annotation could not be created.",
            error_type="CreateFailedError",
        )
    except Exception as e:
        await report_tool_error(
            ctx, "Failed to create annotation", e, layer_id=request.layer_id
        )
        return internal_error_response(
            AnnotationLayerError,
            "Failed to create annotation",
            e,
            log=False,
            error_type="InternalError",
            timestamp=datetime.now(timezone.utc),
        )
