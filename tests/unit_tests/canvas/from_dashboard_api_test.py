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
"""The route that creates a canvas from a dashboard."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.canvas.conversion import Issue
from superset.commands.canvas.convert_dashboard import ConvertedDashboard
from superset.commands.canvas.exceptions import DefinitionInvalidError
from superset.commands.dashboard.exceptions import (
    DashboardAccessDeniedError,
    DashboardNotFoundError,
)

pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)

URL = "/api/v1/canvas/from_dashboard/sales"
COMMAND = "superset.canvas.api.ConvertDashboardToCanvasCommand"


def test_from_dashboard_returns_the_canvas_and_the_report(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    canvas = MagicMock(id=42, uuid="0f5d1e7a-5b4c-4a7e-9d2c-3b6f1a2c4d5e")
    command = mocker.patch(COMMAND)
    command.return_value.run.return_value = ConvertedDashboard(
        canvas,
        [Issue("unsupported_filter", "left out", "NATIVE_FILTER-1")],
        [Issue("duplicate_title", "same name")],
    )

    response = client.post(URL, json={"title": "Sales v2", "slug": "sales-v2"})

    assert response.status_code == 201, response.json
    assert response.json == {
        "id": 42,
        "uuid": "0f5d1e7a-5b4c-4a7e-9d2c-3b6f1a2c4d5e",
        "report": [
            {
                "code": "unsupported_filter",
                "message": "left out",
                "source": "NATIVE_FILTER-1",
            }
        ],
        "notices": [{"code": "duplicate_title", "message": "same name"}],
    }
    assert command.call_args.args == ("sales", "Sales v2", "sales-v2")


def test_from_dashboard_takes_an_empty_body(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    command = mocker.patch(COMMAND)
    command.return_value.run.return_value = ConvertedDashboard(
        MagicMock(id=1, uuid="u"), []
    )

    response = client.post(URL)

    assert response.status_code == 201, response.json
    assert command.call_args.args == ("sales", None, None)


def test_from_dashboard_refuses_a_bad_slug(
    client: Any, full_api_access: None, mocker: MockerFixture
) -> None:
    command = mocker.patch(COMMAND)

    response = client.post(URL, json={"slug": "123"})

    assert response.status_code == 400
    assert "slug" in response.json["message"]
    command.assert_not_called()


@pytest.mark.parametrize(
    "error, status",
    [
        (DashboardNotFoundError(), 404),
        (DashboardAccessDeniedError(), 403),
        (DefinitionInvalidError("bad"), 422),
    ],
)
def test_from_dashboard_maps_errors(
    client: Any,
    full_api_access: None,
    mocker: MockerFixture,
    error: Exception,
    status: int,
) -> None:
    command = mocker.patch(COMMAND)
    command.return_value.run.side_effect = error

    response = client.post(URL, json={})

    assert response.status_code == status
