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
A broker outage while enqueueing a thumbnail task must yield a typed 503 and a
WARNING log rather than an unhandled 500.
"""

# pylint: disable=redefined-outer-name

import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
from kombu.exceptions import OperationalError as KombuOperationalError
from pytest_mock import MockerFixture

from superset.extensions import feature_flag_manager
from superset.tasks.thumbnails import THUMBNAIL_QUEUE_UNAVAILABLE_MESSAGE

DASHBOARD_ID = 7


@pytest.fixture
def thumbnail_task(mocker: MockerFixture, full_api_access: None) -> MagicMock:
    mocker.patch.object(
        feature_flag_manager,
        "get_feature_flags",
        side_effect=lambda: {
            **(feature_flag_manager._feature_flags or {}),
            "THUMBNAILS": True,
        },
    )
    mocker.patch(
        "flask_appbuilder.models.sqla.interface.SQLAInterface.get"
    ).return_value = MagicMock(id=DASHBOARD_ID, digest="digest")
    mocker.patch(
        "superset.dashboards.api.is_semantic_image_unavailable", return_value=False
    )
    mocker.patch(
        "superset.dashboards.api.get_url_path", return_value="http://localhost/x"
    )
    screenshot_cls = "superset.dashboards.api.DashboardScreenshot"
    mocker.patch(f"{screenshot_cls}.get_cache_key", return_value="key")
    mocker.patch(f"{screenshot_cls}.get_from_cache_key", return_value=None)
    task = mocker.patch("superset.dashboards.api.cache_dashboard_thumbnail")
    task.delay.side_effect = KombuOperationalError("Timeout connecting to server")
    return task


def test_thumbnail_returns_503_when_broker_unreachable(
    client: Any, thumbnail_task: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="superset.dashboards.api"):
        response = client.get(f"/api/v1/dashboard/{DASHBOARD_ID}/thumbnail/digest/")

    assert response.status_code == 503
    assert response.json == {"message": THUMBNAIL_QUEUE_UNAVAILABLE_MESSAGE}
    thumbnail_task.delay.assert_called_once()
    records = [r for r in caplog.records if "Could not enqueue" in r.getMessage()]
    assert records
    assert all(r.levelno == logging.WARNING for r in records)
