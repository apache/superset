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
Request validation for Dashboard v2 (Canvas) PDF export.

Mirrors the print contract in
``superset-frontend/src/core/dashboard/printing/types.ts``. Only what the backend
relies on is checked: contract versions, the root node, and the page geometry
that sizes the rendering browser. Widget configuration and filter values are
passed through to the print view; data access is enforced when the rendering
browser queries the chart-data API as the requesting user.
"""

from __future__ import annotations

from typing import Any

from marshmallow import (
    fields,
    INCLUDE,
    Schema,
    validate,
    validates_schema,
    ValidationError,
)

# Must match PRINT_CONTRACT_VERSION in printing/types.ts.
PRINT_CONTRACT_VERSION = 1
# Upper bound on page dimensions; 1500 mm at 96 px/in is about 5670 px.
MAX_PAGE_PX = 6000

_version = validate.Equal(PRINT_CONTRACT_VERSION)
_non_negative = validate.Range(min=0)
_positive = validate.Range(min=0, min_inclusive=False)


class CanvasSnapshotSchema(Schema):
    """``CanvasSnapshot``: widget configurations and captured filter values."""

    class Meta:  # pylint: disable=too-few-public-methods
        unknown = INCLUDE

    version = fields.Integer(required=True, validate=_version)
    rootId = fields.String(required=True)  # noqa: N815
    nodes = fields.Dict(keys=fields.String(), values=fields.Dict(), required=True)
    filters = fields.List(fields.Dict(), required=True)

    @validates_schema
    def validate_root(self, data: dict[str, Any], **kwargs: Any) -> None:
        if data["rootId"] not in data["nodes"]:
            raise ValidationError("rootId is not a node.", "rootId")


class PrintableAreaSchema(Schema):
    """Resolved page size and margins, in CSS px."""

    pageWidthPx = fields.Float(  # noqa: N815
        required=True, validate=validate.Range(1, MAX_PAGE_PX)
    )
    pageHeightPx = fields.Float(  # noqa: N815
        required=True, validate=validate.Range(1, MAX_PAGE_PX)
    )
    marginsPx = fields.Dict(  # noqa: N815
        keys=fields.String(),
        values=fields.Float(validate=_non_negative),
        required=True,
    )
    contentWidthPx = fields.Float(required=True, validate=_positive)  # noqa: N815
    contentHeightPx = fields.Float(required=True, validate=_positive)  # noqa: N815


class PrintLayoutSchema(Schema):
    """``PrintLayout`` produced by ``transformPrintLayout``."""

    class Meta:  # pylint: disable=too-few-public-methods
        unknown = INCLUDE

    version = fields.Integer(required=True, validate=_version)
    area = fields.Nested(PrintableAreaSchema, required=True)
    gapPx = fields.Float(required=True, validate=_non_negative)  # noqa: N815
    rows = fields.List(fields.Dict(), required=True)


class CanvasPdfRequestSchema(Schema):
    """Body of ``POST /api/v1/canvas_print/pdf``."""

    snapshot = fields.Nested(CanvasSnapshotSchema, required=True)
    layout = fields.Nested(PrintLayoutSchema, required=True)
    title = fields.String(allow_none=True, validate=validate.Length(max=255))
