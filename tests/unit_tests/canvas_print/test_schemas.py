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
"""Regression tests for PDF job request geometry."""

import pytest
from marshmallow import ValidationError

from superset.canvas_print.schemas import page_area, PrintSettingsSchema


def settings() -> dict:
    """A4 portrait with independent margins in millimetres."""
    return {
        "paper": "A4",
        "orientation": "portrait",
        "marginsMm": {"top": 10, "right": 10, "bottom": 10, "left": 10},
    }


def test_requires_all_margin_sides() -> None:
    payload = settings()
    del payload["marginsMm"]["right"]
    with pytest.raises(ValidationError, match="right"):
        PrintSettingsSchema().load(payload)


def test_rejects_overflowing_custom_paper_size() -> None:
    payload = settings()
    payload["paper"] = {"widthMm": 1e308, "heightMm": 297}
    with pytest.raises(ValidationError, match="finite printable area"):
        PrintSettingsSchema().load(payload)


def test_rejects_margins_with_no_content_width() -> None:
    payload = settings()
    payload["marginsMm"]["left"] = 200
    with pytest.raises(ValidationError, match="finite printable area"):
        PrintSettingsSchema().load(payload)


def test_landscape_swaps_paper_dimensions_before_applying_margins() -> None:
    payload = settings()
    payload["orientation"] = "landscape"
    assert page_area(PrintSettingsSchema().load(payload))["contentWidthPx"] == 1046
