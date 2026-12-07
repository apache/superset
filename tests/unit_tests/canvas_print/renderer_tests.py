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
Real-Chromium checks for Canvas PDF printing.

A static page stands in for ``CanvasPrintView`` (same ``@page`` rule, root class
and ``data-print-status`` contract) so ``_print_page`` is exercised end to end
without the frontend build or an app server. Skipped when Playwright's Chromium
is not installed.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from typing import Any

import pytest

from superset.canvas_print.renderer import _print_page
from superset.commands.canvas_print.exceptions import CanvasPdfRenderError
from superset.utils import webdriver

pytestmark = pytest.mark.skipif(
    not webdriver.PLAYWRIGHT_AVAILABLE, reason="Playwright Chromium not installed"
)

MM_PX = 96 / 25.4
AREA = {
    "pageWidthPx": 210 * MM_PX,
    "pageHeightPx": 297 * MM_PX,
    "marginsPx": {"top": 38, "right": 38, "bottom": 38, "left": 38},
}


def _fixture_html(final_status: str, paragraphs: int) -> str:
    body = "".join(
        f"<p>Canvas print paragraph {index}</p>" for index in range(paragraphs)
    )
    return f"""<!doctype html>
<html><head><style>
  @page {{ size: {AREA["pageWidthPx"]}px {AREA["pageHeightPx"]}px; margin: 38px; }}
  html, body {{ margin: 0; }}
  .canvas-print-document {{ padding: 0; font: 14px sans-serif; }}
</style></head>
<body>
  <main class="canvas-print-document" data-print-status="loading">{body}</main>
  <script>
    setTimeout(() => {{
      document.querySelector('.canvas-print-document')
        .setAttribute('data-print-status', '{final_status}');
    }}, 100);
  </script>
</body></html>"""


@pytest.fixture
def page() -> Iterator[Any]:
    with webdriver.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            yield browser.new_page()
        finally:
            browser.close()


def test_ready_page_prints_vector_multipage_pdf(page: Any, app_context: None) -> None:
    page.emulate_media(media="print")
    page.set_content(_fixture_html("ready", paragraphs=150))

    pdf = _print_page(page, AREA, time.monotonic() + 30)

    assert pdf.startswith(b"%PDF-")
    assert len(re.findall(rb"/Type\s*/Page\b", pdf)) > 1
    # Text is drawn with fonts (selectable), not embedded as a raster image.
    assert b"/Font" in pdf


def test_failed_page_raises(page: Any, app_context: None) -> None:
    page.set_content(_fixture_html("failed", paragraphs=1))

    with pytest.raises(CanvasPdfRenderError):
        _print_page(page, AREA, time.monotonic() + 30)
