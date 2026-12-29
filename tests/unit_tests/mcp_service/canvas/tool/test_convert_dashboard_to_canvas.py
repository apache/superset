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
"""Tests for the convert_dashboard_to_canvas MCP tool."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from superset.app import SupersetApp
from superset.canvas.conversion import Issue
from superset.commands.canvas.convert_dashboard import ConvertedDashboard
from superset.commands.canvas.exceptions import DefinitionInvalidError
from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
)
from superset.mcp_service.canvas.schemas import ConvertDashboardResponse
from superset.mcp_service.canvas.tool.convert_dashboard_to_canvas import (
    _convert_dashboard_to_canvas_impl,
)

COMMAND = (
    "superset.mcp_service.canvas.tool.convert_dashboard_to_canvas."
    "ConvertDashboardToCanvasCommand"
)
BASE_URL = "https://workspace.example/prefix"


@pytest.fixture(autouse=True)
def workspace_url(app: SupersetApp) -> None:
    app.config["WEBDRIVER_BASEURL_USER_FRIENDLY"] = f"{BASE_URL}/"


def test_converts_and_returns_the_report() -> None:
    canvas = MagicMock(id=42, url="/canvas/sales/", revision=2)
    with patch(COMMAND) as command:
        command.return_value.run.return_value = ConvertedDashboard(
            canvas, [Issue("unsupported_filter", "left out", "NATIVE_FILTER-1")]
        )
        result = _convert_dashboard_to_canvas_impl("sales", "Sales v2", "sales-v2")

    assert command.call_args.args == ("sales", "Sales v2", "sales-v2")
    assert result == {
        "id": 42,
        "url": f"{BASE_URL}/canvas/sales/",
        "revision": 2,
        "report": [
            {
                "code": "unsupported_filter",
                "message": "left out",
                "source": "NATIVE_FILTER-1",
            }
        ],
        "notices": [],
    }
    # The response model keeps every field the tool returns.
    response = ConvertDashboardResponse.model_validate(result).model_dump()
    assert response["report"][0]["source"] == "NATIVE_FILTER-1"
    assert "error" not in response


def test_an_empty_report_is_kept_as_an_empty_list() -> None:
    canvas = MagicMock(id=1, url="/canvas/1/", revision=1)
    with patch(COMMAND) as command:
        command.return_value.run.return_value = ConvertedDashboard(canvas, [])
        result = _convert_dashboard_to_canvas_impl(7, None, None)

    assert command.call_args.args == (7, None, None)
    assert ConvertDashboardResponse.model_validate(result).model_dump()["report"] == []


@pytest.mark.parametrize(
    "error", [DashboardNotFoundError(), DashboardAccessDeniedError()]
)
def test_a_missing_or_forbidden_dashboard_reads_the_same(error: Exception) -> None:
    with patch(COMMAND) as command:
        command.return_value.run.side_effect = error
        result = _convert_dashboard_to_canvas_impl(7, None, None)

    assert result == {
        "error": "Dashboard 7 not found, or no access to it",
        "error_type": "DashboardNotFoundError",
    }


def test_an_invalid_slug_is_refused_before_converting() -> None:
    with patch(COMMAND) as command:
        result = _convert_dashboard_to_canvas_impl(7, None, "123")

    command.assert_not_called()
    assert result["error_type"] == "ValidationError"
    assert "slug" in result["errors"]


def test_a_conversion_the_canvas_refuses_names_the_issues() -> None:
    from superset.canvas.definition.validation import Issue as ValidationIssue

    with patch(COMMAND) as command:
        command.return_value.run.side_effect = DefinitionInvalidError(
            "bad", [ValidationIssue("/nodes/x/layout", "overflows")]
        )
        result = _convert_dashboard_to_canvas_impl(7, None, None)

    assert result == {
        "error": "bad",
        "error_type": "ValidationError",
        "errors": [{"path": "/nodes/x/layout", "message": "overflows"}],
    }
