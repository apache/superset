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
"""Validation of identities, captured interaction values and physical page settings."""

from __future__ import annotations

import math
from typing import Any

from marshmallow import fields, Schema, validate, validates_schema, ValidationError

PAPERS = {
    "A4": (210, 297),
    "A3": (297, 420),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
    "Tabloid": (279.4, 431.8),
}
MAX_PAGE_PX = 6000


class MarginsSchema(Schema):
    """All four margins must be supplied, finite and nonnegative."""

    top = fields.Float(required=True, validate=validate.Range(min=0))
    right = fields.Float(required=True, validate=validate.Range(min=0))
    bottom = fields.Float(required=True, validate=validate.Range(min=0))
    left = fields.Float(required=True, validate=validate.Range(min=0))


class PrintSettingsSchema(Schema):
    """Page settings in millimetres; derived geometry is never trusted."""

    paper = fields.Raw(required=True)
    orientation = fields.String(
        required=True, validate=validate.OneOf(["portrait", "landscape"])
    )
    marginsMm = fields.Nested(MarginsSchema, required=True)  # noqa: N815
    gapPx = fields.Float(load_default=16, validate=validate.Range(min=0, max=100))  # noqa: N815
    sourceRowUnitPx = fields.Float(  # noqa: N815
        load_default=32, validate=validate.Range(min=1, max=1000)
    )
    containerInsetPx = fields.Float(  # noqa: N815
        load_default=16, validate=validate.Range(min=0, max=100)
    )

    @validates_schema
    def validate_geometry(self, data: dict[str, Any], **kwargs: Any) -> None:
        """Reject overflow and margins that leave no usable content box."""
        page_area(data)


class CanvasPdfRequestSchema(Schema):
    """A published Canvas revision and its runtime filter values."""

    canvasId = fields.Integer(required=True, validate=validate.Range(min=1))  # noqa: N815
    revision = fields.Integer(required=True, validate=validate.Range(min=0))
    snapshotId = fields.UUID(load_default=None, allow_none=True)  # noqa: N815
    values = fields.Dict(keys=fields.String(), values=fields.Dict(), load_default=dict)
    settings = fields.Nested(PrintSettingsSchema, required=True)


def page_area(settings: dict[str, Any]) -> dict[str, Any]:
    """Resolve and validate page geometry using CSS pixels at 96 px/in."""
    paper = settings["paper"]
    if isinstance(paper, str) and paper in PAPERS:
        width, height = PAPERS[paper]
    elif isinstance(paper, dict) and set(paper) == {"widthMm", "heightMm"}:
        width, height = paper["widthMm"], paper["heightMm"]
    else:
        raise ValidationError("Unknown or malformed paper size.", "paper")
    try:
        dimensions = [float(width), float(height)]
        if settings["orientation"] == "landscape":
            dimensions.reverse()
        width_px, height_px = [value / 25.4 * 96 for value in dimensions]
        margins = {
            side: float(settings["marginsMm"][side]) / 25.4 * 96
            for side in ("top", "right", "bottom", "left")
        }
        if not all(math.isfinite(v) for v in [width_px, height_px, *margins.values()]):
            raise ValueError
        if not (0 < width_px <= MAX_PAGE_PX and 0 < height_px <= MAX_PAGE_PX) or any(
            v < 0 for v in margins.values()
        ):
            raise ValueError
        content_width = math.floor(width_px - margins["left"] - margins["right"] + 1e-6)
        content_height = math.floor(
            height_px - margins["top"] - margins["bottom"] + 1e-6
        )
        if min(content_width, content_height) < 1:
            raise ValueError
    except (TypeError, ValueError, KeyError, OverflowError) as ex:
        raise ValidationError(
            "Page dimensions and margins must leave a finite printable area."
        ) from ex
    return {
        "pageWidthPx": width_px,
        "pageHeightPx": height_px,
        "marginsPx": margins,
        "contentWidthPx": content_width,
        "contentHeightPx": content_height,
    }
