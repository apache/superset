# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""Tests for the duplicate_canvas MCP tool."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from marshmallow import ValidationError

from superset.app import SupersetApp
from superset.commands.canvas.exceptions import (
    CanvasForbiddenError,
    CanvasInvalidError,
    CanvasNotFoundError,
)
from superset.mcp_service.canvas.schemas import CanvasWriteResponse
from superset.mcp_service.canvas.tool.duplicate_canvas import _duplicate_canvas_impl

COMMAND = "superset.mcp_service.canvas.tool.duplicate_canvas.DuplicateCanvasCommand"
BASE_URL = "https://workspace.example/prefix"


@pytest.fixture(autouse=True)
def workspace_url(app: SupersetApp) -> None:
    app.config["WEBDRIVER_BASEURL_USER_FRIENDLY"] = f"{BASE_URL}/"


def test_duplicates_and_returns_the_new_canvas() -> None:
    canvas = MagicMock(id=42, url="/canvas/42/", revision=1)
    with patch(COMMAND) as command:
        command.return_value.run.return_value = canvas
        result = _duplicate_canvas_impl(7, "Sales copy")

    assert command.call_args.args == (7, "Sales copy")
    assert result == {"id": 42, "url": f"{BASE_URL}/canvas/42/", "revision": 1}
    response = CanvasWriteResponse.model_validate(result).model_dump()
    assert response["id"] == 42
    assert "error" not in response


def test_a_missing_or_unreadable_canvas_reads_the_same() -> None:
    with patch(COMMAND) as command:
        command.return_value.run.side_effect = CanvasNotFoundError()
        result = _duplicate_canvas_impl(7, None)

    assert result == {
        "error": "Canvas 7 not found, or no access to it",
        "error_type": "CanvasNotFoundError",
    }


def test_an_empty_title_is_refused_before_duplicating() -> None:
    with patch(COMMAND) as command:
        result = _duplicate_canvas_impl(7, "")

    command.assert_not_called()
    assert result == {
        "error": "Invalid canvas",
        "error_type": "ValidationError",
        "errors": {"title": ["Length must be between 1 and 500."]},
    }


def test_a_duplicate_the_canvas_refuses_names_the_issues() -> None:
    with patch(COMMAND) as command:
        command.return_value.run.side_effect = CanvasInvalidError(
            exceptions=[
                ValidationError(
                    {"/nodes/a/widgetId": ["unknown widget, or no access to it"]},
                    field_name="definition",
                )
            ]
        )
        result = _duplicate_canvas_impl(7, None)

    assert result == {
        "error": "Invalid canvas",
        "error_type": "ValidationError",
        "errors": {
            "definition": {"/nodes/a/widgetId": ["unknown widget, or no access to it"]}
        },
    }


def test_a_viewer_is_refused() -> None:
    """Duplicating is editors-only, so a viewer gets a refusal, not a copy."""
    with patch(COMMAND) as command:
        command.return_value.run.side_effect = CanvasForbiddenError()
        result = _duplicate_canvas_impl(7, None)

    assert result == {
        "error": "Only the canvas' editors can duplicate it",
        "error_type": "CanvasForbiddenError",
    }
