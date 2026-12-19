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

# pylint: disable=redefined-outer-name

from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.extensions import feature_flag_manager

DASHBOARD_ID = 7
CHART_STATES = {
    "42": {
        "vizType": "ag-grid-table",
        "state": {"sortModel": [{"colId": "game", "sort": "desc"}]},
        "lastModified": 1,
    }
}
BASE_PAYLOAD: dict[str, Any] = {
    "dataMask": {},
    "activeTabs": ["TAB-1"],
    "anchor": "CHART-42",
    "urlParams": [],
}


@pytest.fixture
def permalink_command(mocker: MockerFixture, full_api_access: None) -> MagicMock:
    flags = {"THUMBNAILS": True, "ENABLE_DASHBOARD_SCREENSHOT_ENDPOINTS": True}
    mocker.patch.object(
        feature_flag_manager,
        "get_feature_flags",
        side_effect=lambda: {**(feature_flag_manager._feature_flags or {}), **flags},
    )
    mocker.patch(
        "flask_appbuilder.models.sqla.interface.SQLAInterface.get"
    ).return_value = MagicMock(id=DASHBOARD_ID, digest="digest")
    mocker.patch(
        "superset.dashboards.api.is_semantic_image_unavailable", return_value=False
    )
    mocker.patch("superset.dashboards.api.DistributedLock")
    screenshot_cls = "superset.dashboards.api.DashboardScreenshot"
    mocker.patch(
        f"{screenshot_cls}.get_current_api_generation_cache_key", return_value=None
    )
    mocker.patch(
        f"{screenshot_cls}.get_next_api_generation_cache_key", return_value="next-key"
    )
    mocker.patch(f"{screenshot_cls}.store_cache_payload")
    mocker.patch(
        f"{screenshot_cls}.set_current_api_generation_cache_key", return_value=True
    )
    mocker.patch("superset.dashboards.api.cache_dashboard_screenshot")
    command = mocker.patch("superset.dashboards.api.CreateDashboardPermalinkCommand")
    command.return_value.run.return_value = "permalink-key"
    return command


def test_screenshot_permalink_carries_chart_states(
    client: Any, permalink_command: MagicMock
) -> None:
    response = client.post(
        f"/api/v1/dashboard/{DASHBOARD_ID}/cache_dashboard_screenshot/",
        json={**BASE_PAYLOAD, "chartStates": CHART_STATES},
    )

    assert response.status_code == 202, response.json
    state = permalink_command.call_args.kwargs["state"]
    assert state["chartStates"] == CHART_STATES
    assert state["activeTabs"] == ["TAB-1"]


def test_screenshot_permalink_state_without_chart_states_is_unchanged(
    client: Any, permalink_command: MagicMock
) -> None:
    response = client.post(
        f"/api/v1/dashboard/{DASHBOARD_ID}/cache_dashboard_screenshot/",
        json=BASE_PAYLOAD,
    )

    assert response.status_code == 202, response.json
    assert permalink_command.call_args.kwargs["state"] == BASE_PAYLOAD
