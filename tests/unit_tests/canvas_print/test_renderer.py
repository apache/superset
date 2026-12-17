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
"""Render deadlines bound Chromium readiness and PDF generation."""

from unittest.mock import MagicMock, patch

import pytest

from superset.canvas_print.renderer import _print_page
from superset.commands.canvas_print.exceptions import (
    CanvasPdfRenderError,
    CanvasPdfTimeoutError,
)

AREA = {
    "pageWidthPx": 794,
    "pageHeightPx": 1123,
    "marginsPx": {side: 36 for side in ("top", "right", "bottom", "left")},
}


def test_failed_widget_never_produces_partial_pdf() -> None:
    page = MagicMock()
    page.wait_for_function.return_value.json_value.return_value = "failed"
    with patch("superset.canvas_print.renderer.time.monotonic", return_value=0):
        with pytest.raises(CanvasPdfRenderError):
            _print_page(page, AREA, 10)
    page.pdf.assert_not_called()


def test_late_pdf_is_rejected_even_if_chromium_returns_valid_bytes() -> None:
    page = MagicMock()
    page.wait_for_function.return_value.json_value.return_value = "ready"
    page.pdf.return_value = b"%PDF-1.7"
    with patch(
        "superset.canvas_print.renderer.time.monotonic", side_effect=[0, 1, 2, 11]
    ):
        with pytest.raises(CanvasPdfTimeoutError):
            _print_page(page, AREA, 10)
    page.pdf.assert_called_once()
