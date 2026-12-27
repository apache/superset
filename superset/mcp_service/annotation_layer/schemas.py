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

"""Pydantic schemas for annotation layer and annotation responses."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from superset.daos.base import ColumnOperator, ColumnOperatorEnum
from superset.mcp_service.common.pagination_schemas import (
    PaginatedListRequest,
    PaginatedResponse,
)
from superset.mcp_service.utils.schema_utils import OmittedMeansUnchanged
from superset.utils import json as json_utils

DEFAULT_LAYER_COLUMNS = ["id", "name", "descr"]
DEFAULT_ANNOTATION_COLUMNS = ["id", "short_descr", "start_dttm", "end_dttm", "layer_id"]


class AnnotationLayerFilter(ColumnOperator):
    """Filter object for annotation layer listing."""

    col: Literal["name"] = Field(
        ...,
        description="Column to filter on. Supported: 'name'.",
    )
    opr: ColumnOperatorEnum = Field(..., description="Filter operator.")
    value: str | int | float | bool | list[str | int | float | bool] = Field(
        ..., description="Value to filter by."
    )


class AnnotationFilter(ColumnOperator):
    """Filter object for annotation listing."""

    col: Literal["short_descr"] = Field(
        ...,
        description="Column to filter on. Supported: 'short_descr'.",
    )
    opr: ColumnOperatorEnum = Field(..., description="Filter operator.")
    value: str | int | float | bool | list[str | int | float | bool] = Field(
        ..., description="Value to filter by."
    )


class AnnotationLayerInfo(BaseModel):
    id: int | None = Field(None, description="Annotation layer ID")
    name: str | None = Field(None, description="Annotation layer name")
    descr: str | None = Field(None, description="Annotation layer description")
    changed_on: str | datetime | None = Field(
        None, description="Last modification timestamp"
    )
    created_on: str | datetime | None = Field(None, description="Creation timestamp")
    model_config = ConfigDict(from_attributes=True, ser_json_timedelta="iso8601")


class AnnotationLayerList(PaginatedResponse[AnnotationLayerFilter]):
    annotation_layers: list[AnnotationLayerInfo]


class ListAnnotationLayersRequest(PaginatedListRequest[AnnotationLayerFilter]):
    """Request schema for list_annotation_layers."""


class GetAnnotationLayerInfoRequest(BaseModel):
    """Request schema for get_annotation_layer_info."""

    id: Annotated[int, Field(description="Annotation layer ID.")]


class AnnotationInfo(BaseModel):
    id: int | None = Field(None, description="Annotation ID")
    short_descr: str | None = Field(None, description="Short description")
    long_descr: str | None = Field(None, description="Long description")
    start_dttm: str | datetime | None = Field(None, description="Start datetime")
    end_dttm: str | datetime | None = Field(None, description="End datetime")
    json_metadata: str | None = Field(None, description="JSON metadata")
    layer_id: int | None = Field(None, description="Parent annotation layer ID")
    model_config = ConfigDict(from_attributes=True, ser_json_timedelta="iso8601")


class AnnotationList(PaginatedResponse[ColumnOperator]):
    # Parametrized by ColumnOperator (not AnnotationFilter) because
    # list_layer_annotations prepends a "layer_id" scoping filter to
    # filters_applied, and "layer_id" is outside AnnotationFilter's col
    # Literal (which only allows "short_descr").
    annotations: list[AnnotationInfo]
    # layer_id defaults to 0; the tool sets it after ModelListCore constructs this
    # object. ModelListCore does not know about this domain-specific field.
    layer_id: int = 0


class ListLayerAnnotationsRequest(PaginatedListRequest[AnnotationFilter]):
    """Request schema for list_layer_annotations."""

    layer_id: Annotated[
        int, Field(description="Annotation layer ID to list annotations for.")
    ]


class GetLayerAnnotationInfoRequest(BaseModel):
    """Request schema for get_layer_annotation_info."""

    layer_id: Annotated[int, Field(description="Annotation layer ID.")]
    annotation_id: Annotated[int, Field(description="Annotation ID.")]


def _validate_json_metadata(value: str | None) -> str | None:
    """Mirror the REST annotation schemas: json_metadata must be valid JSON."""
    if value is not None:
        try:
            json_utils.validate_json(value)
        except json_utils.JSONDecodeError as ex:
            raise ValueError("JSON not valid") from ex
    return value


class CreateAnnotationLayerRequest(BaseModel):
    """Request schema for create_annotation_layer."""

    name: Annotated[
        str,
        Field(
            description="Annotation layer name. Must be unique.",
            min_length=1,
            max_length=250,
        ),
    ]
    descr: Annotated[
        str | None,
        Field(description="Annotation layer description.", default=None),
    ]


class UpdateAnnotationLayerRequest(OmittedMeansUnchanged):
    """Request schema for update_annotation_layer (partial update)."""

    id: Annotated[int, Field(description="Annotation layer ID.")]
    name: Annotated[
        str | None,
        Field(
            description="New annotation layer name. Must be unique. "
            "Omit to leave unchanged.",
            default=None,
            min_length=1,
            max_length=250,
        ),
    ]
    descr: Annotated[
        str | None,
        Field(
            description="New annotation layer description. Omit to leave "
            "unchanged; pass null to clear it.",
            default=None,
        ),
    ]


class DeleteAnnotationLayerRequest(BaseModel):
    """Request schema for delete_annotation_layer."""

    id: Annotated[int, Field(description="Annotation layer ID.")]


class CreateLayerAnnotationRequest(BaseModel):
    """Request schema for create_layer_annotation."""

    layer_id: Annotated[int, Field(description="Annotation layer ID.")]
    short_descr: Annotated[
        str,
        Field(
            description="Short description. Must be unique within the layer.",
            min_length=1,
            max_length=500,
        ),
    ]
    long_descr: Annotated[
        str | None,
        Field(description="Long description.", default=None),
    ]
    start_dttm: Annotated[
        datetime,
        Field(description="Annotation start datetime (ISO 8601)."),
    ]
    end_dttm: Annotated[
        datetime,
        Field(description="Annotation end datetime (ISO 8601)."),
    ]
    json_metadata: Annotated[
        str | None,
        Field(
            description="JSON metadata as a JSON string.",
            default=None,
        ),
    ]

    @field_validator("json_metadata")
    @classmethod
    def validate_json_metadata(cls, value: str | None) -> str | None:
        return _validate_json_metadata(value)


class UpdateLayerAnnotationRequest(OmittedMeansUnchanged):
    """Request schema for update_layer_annotation (partial update)."""

    layer_id: Annotated[int, Field(description="Annotation layer ID.")]
    annotation_id: Annotated[int, Field(description="Annotation ID.")]
    short_descr: Annotated[
        str | None,
        Field(
            description="New short description. Must be unique within the "
            "layer. Omit to leave unchanged.",
            default=None,
            min_length=1,
            max_length=500,
        ),
    ]
    long_descr: Annotated[
        str | None,
        Field(
            description="New long description. Omit to leave unchanged; "
            "pass null to clear it.",
            default=None,
        ),
    ]
    start_dttm: Annotated[
        datetime | None,
        Field(
            description="New start datetime (ISO 8601). Omit to leave unchanged.",
            default=None,
        ),
    ]
    end_dttm: Annotated[
        datetime | None,
        Field(
            description="New end datetime (ISO 8601). Omit to leave unchanged.",
            default=None,
        ),
    ]
    json_metadata: Annotated[
        str | None,
        Field(
            description="New JSON metadata as a JSON string. Omit to leave "
            "unchanged; pass null to clear it.",
            default=None,
        ),
    ]

    @field_validator("json_metadata")
    @classmethod
    def validate_json_metadata(cls, value: str | None) -> str | None:
        return _validate_json_metadata(value)


class DeleteLayerAnnotationRequest(BaseModel):
    """Request schema for delete_layer_annotation."""

    layer_id: Annotated[int, Field(description="Annotation layer ID.")]
    annotation_id: Annotated[int, Field(description="Annotation ID.")]


class DeleteAnnotationLayerResponse(BaseModel):
    """Response schema for delete_annotation_layer."""

    success: bool = Field(..., description="Whether the layer was deleted")
    deleted_id: int | None = Field(None, description="ID of the deleted layer")
    message: str | None = Field(None, description="Human-readable success message")
    error: str | None = Field(None, description="Error message if deletion failed")
    error_type: str | None = Field(None, description="Type of error if it failed")


class DeleteLayerAnnotationResponse(BaseModel):
    """Response schema for delete_layer_annotation."""

    success: bool = Field(..., description="Whether the annotation was deleted")
    deleted_id: int | None = Field(None, description="ID of the deleted annotation")
    layer_id: int | None = Field(None, description="Parent annotation layer ID")
    message: str | None = Field(None, description="Human-readable success message")
    error: str | None = Field(None, description="Error message if deletion failed")
    error_type: str | None = Field(None, description="Type of error if it failed")


class AnnotationLayerError(BaseModel):
    error: str = Field(..., description="Error message")
    error_type: str = Field(..., description="Type of error")
    timestamp: str | datetime | None = Field(None, description="Error timestamp")
    model_config = ConfigDict(ser_json_timedelta="iso8601")

    @classmethod
    def create(cls, error: str, error_type: str) -> "AnnotationLayerError":
        from datetime import timezone

        return cls(
            error=error,
            error_type=error_type,
            timestamp=datetime.now(timezone.utc),
        )


def _serialize_annotation_json_metadata(raw: Any) -> str | None:
    """Preserve stored JSON text while normalizing non-string model values."""
    if raw is None:
        return None
    if isinstance(raw, str):
        canonical = raw
    else:
        try:
            canonical = json_utils.dumps(raw)
        except (ValueError, TypeError):
            canonical = str(raw)
    return canonical


def serialize_annotation_layer(obj: Any) -> AnnotationLayerInfo | None:
    if not obj:
        return None
    return AnnotationLayerInfo(
        id=getattr(obj, "id", None),
        name=getattr(obj, "name", None),
        descr=getattr(obj, "descr", None),
        changed_on=getattr(obj, "changed_on", None),
        created_on=getattr(obj, "created_on", None),
    )


def serialize_annotation(obj: Any) -> AnnotationInfo | None:
    if not obj:
        return None
    return AnnotationInfo(
        id=getattr(obj, "id", None),
        short_descr=getattr(obj, "short_descr", None),
        long_descr=getattr(obj, "long_descr", None),
        start_dttm=getattr(obj, "start_dttm", None),
        end_dttm=getattr(obj, "end_dttm", None),
        json_metadata=_serialize_annotation_json_metadata(
            getattr(obj, "json_metadata", None)
        ),
        layer_id=getattr(obj, "layer_id", None),
    )
