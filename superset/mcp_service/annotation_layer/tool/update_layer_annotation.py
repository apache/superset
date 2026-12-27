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

"""Update layer annotation FastMCP tool."""

import logging
from datetime import datetime, timezone
from typing import Any

from fastmcp import Context
from superset_core.mcp.decorators import tool, ToolAnnotations

from superset.commands.annotation_layer.annotation.exceptions import (
    AnnotationInvalidError,
    AnnotationNotFoundError,
    AnnotationUpdateFailedError,
)
from superset.commands.annotation_layer.annotation.update import (
    UpdateAnnotationCommand,
)
from superset.commands.annotation_layer.exceptions import (
    AnnotationLayerNotFoundError,
)
from superset.extensions import event_logger
from superset.mcp_service.annotation_layer.schemas import (
    AnnotationInfo,
    AnnotationLayerError,
    serialize_annotation,
    UpdateLayerAnnotationRequest,
)
from superset.mcp_service.utils.tool_errors import (
    internal_error_response,
    report_tool_error,
)

logger = logging.getLogger(__name__)

_UPDATABLE_FIELDS = (
    "short_descr",
    "long_descr",
    "start_dttm",
    "end_dttm",
    "json_metadata",
)
# Fields the REST update schema does not allow to be null.
_NON_NULLABLE_FIELDS = ("short_descr", "start_dttm", "end_dttm")


@tool(
    tags=["mutate"],
    class_permission_name="Annotation",
    method_permission_name="write",
    annotations=ToolAnnotations(
        title="Update layer annotation",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def update_layer_annotation(
    request: UpdateLayerAnnotationRequest,
    ctx: Context,
) -> AnnotationInfo | AnnotationLayerError:
    """Update an annotation in a layer (requires write access).

    Partial update: only fields present in the request are changed.
    Pass long_descr or json_metadata as null to clear them. The
    annotation must belong to the given layer.

    Example:
    ```json
    {"layer_id": 1, "annotation_id": 42, "long_descr": "Updated details"}
    ```
    """
    await ctx.info(
        "Updating annotation: layer_id=%s, annotation_id=%s"
        % (request.layer_id, request.annotation_id)
    )

    properties: dict[str, Any] = {
        field: getattr(request, field)
        for field in _UPDATABLE_FIELDS
        if field in request.model_fields_set
    }
    if not properties:
        return AnnotationLayerError.create(
            error=(
                "At least one of short_descr, long_descr, start_dttm, "
                "end_dttm or json_metadata must be provided."
            ),
            error_type="ValidationError",
        )
    for field in _NON_NULLABLE_FIELDS:
        if field in properties and properties[field] is None:
            return AnnotationLayerError.create(
                error=f"{field} cannot be null.",
                error_type="ValidationError",
            )
    # Mirror the REST update, which scopes validation to the layer in
    # the path so short_descr uniqueness is checked within that layer.
    properties["layer"] = request.layer_id

    try:
        with event_logger.log_context(action="mcp.update_layer_annotation"):
            annotation = UpdateAnnotationCommand(
                request.annotation_id, properties, layer_id=request.layer_id
            ).run()

        result = serialize_annotation(annotation)
        await ctx.info(
            "Annotation updated: id=%s, layer_id=%s" % (result.id, result.layer_id)
        )
        return result
    except (AnnotationNotFoundError, AnnotationLayerNotFoundError):
        await ctx.warning(
            "Annotation not found: layer_id=%s, annotation_id=%s"
            % (request.layer_id, request.annotation_id)
        )
        return AnnotationLayerError.create(
            error=(
                f"Annotation '{request.annotation_id}' not found in layer "
                f"'{request.layer_id}'"
            ),
            error_type="not_found",
        )
    except AnnotationInvalidError as ex:
        await ctx.warning("Annotation validation failed: %s" % (ex,))
        return AnnotationLayerError.create(
            error=str(ex.normalized_messages()),
            error_type="ValidationError",
        )
    except AnnotationUpdateFailedError:
        logger.exception("Failed to update annotation")
        await ctx.error("Failed to update annotation")
        return AnnotationLayerError.create(
            error="Annotation could not be updated.",
            error_type="UpdateFailedError",
        )
    except Exception as e:
        await report_tool_error(
            ctx,
            "Failed to update annotation",
            e,
            layer_id=request.layer_id,
            annotation_id=request.annotation_id,
        )
        return internal_error_response(
            AnnotationLayerError,
            "Failed to update annotation",
            e,
            log=False,
            error_type="InternalError",
            timestamp=datetime.now(timezone.utc),
        )
