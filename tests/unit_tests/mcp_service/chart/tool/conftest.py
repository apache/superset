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
"""Shared fixtures for chart tool tests."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import patch

import pytest

from superset.mcp_service.chart import png_capture


@pytest.fixture
def png_preview_enabled(app: Any, app_context: None) -> Iterator[Any]:
    """Enable PNG previews on a test host that can capture, with clean limits."""
    png_capture.reset_state_for_tests()
    with (
        patch.dict(
            app.config,
            {
                "MCP_PNG_PREVIEW_ENABLED": True,
                "WEBDRIVER_BASEURL": "http://localhost:8088/",
            },
        ),
        patch("superset.utils.webdriver.PLAYWRIGHT_AVAILABLE", True),
    ):
        yield app
    png_capture.reset_state_for_tests()
