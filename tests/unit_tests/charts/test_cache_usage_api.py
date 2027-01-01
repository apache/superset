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
"""Chart cache usage endpoint: permissions, not found, caching, unavailable."""

from typing import Any

from pytest_mock import MockerFixture

from superset.exceptions import SupersetSecurityException
from superset.utils.log import StdOutEventLogger

URL = "/api/v1/chart/1/cache_usage/"
USAGE = {
    "loads": 2,
    "cache_hits": 1,
    "cache_misses": 1,
    "hit_rate": 0.5,
    "median_query_ms": 900,
    "p90_query_ms": 900,
    "sampled": False,
}


def test_cache_usage(mocker: MockerFixture, client: Any, full_api_access: None) -> None:
    """An editor of the chart gets the usage summary."""
    mocker.patch("superset.charts.api.ChartDAO.find_by_id", return_value=object())
    mocker.patch("superset.charts.api.security_manager.raise_for_editorship")
    usage = mocker.patch(
        "superset.charts.api.LogDAO.get_chart_cache_usage", return_value=USAGE
    )

    cache = mocker.patch("superset.charts.api.cache_manager").cache
    cache.get.return_value = None

    response = client.get(URL)

    assert response.status_code == 200
    assert response.json == {"result": USAGE}
    usage.assert_called_once_with(1)
    cache.set.assert_called_once_with("chart_cache_usage_1", USAGE, timeout=600)


def test_cache_usage_cached(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """A summary computed in the last 10 minutes is returned without a new scan."""
    mocker.patch("superset.charts.api.ChartDAO.find_by_id", return_value=object())
    mocker.patch("superset.charts.api.security_manager.raise_for_editorship")
    usage = mocker.patch("superset.charts.api.LogDAO.get_chart_cache_usage")
    cache = mocker.patch("superset.charts.api.cache_manager").cache
    cache.get.return_value = USAGE

    response = client.get(URL)

    assert response.json == {"result": USAGE}
    cache.get.assert_called_once_with("chart_cache_usage_1")
    usage.assert_not_called()


def test_cache_usage_without_db_event_logger(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """Without the database event logger there is nothing to read."""
    mocker.patch("superset.charts.api.ChartDAO.find_by_id", return_value=object())
    mocker.patch("superset.charts.api.security_manager.raise_for_editorship")
    mocker.patch("superset.charts.api.event_logger", StdOutEventLogger())
    usage = mocker.patch("superset.charts.api.LogDAO.get_chart_cache_usage")

    response = client.get(URL)

    assert response.status_code == 200
    assert response.json == {
        "result": None,
        "message": "Event logging to the database is disabled",
    }
    usage.assert_not_called()


def test_cache_usage_not_owner(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """A user who cannot edit the chart gets 403."""
    mocker.patch("superset.charts.api.ChartDAO.find_by_id", return_value=object())
    mocker.patch(
        "superset.charts.api.security_manager.raise_for_editorship",
        side_effect=SupersetSecurityException(mocker.MagicMock()),
    )
    usage = mocker.patch("superset.charts.api.LogDAO.get_chart_cache_usage")

    assert client.get(URL).status_code == 403
    usage.assert_not_called()


def test_cache_usage_not_found(
    mocker: MockerFixture, client: Any, full_api_access: None
) -> None:
    """An unknown or hidden chart gets 404."""
    mocker.patch("superset.charts.api.ChartDAO.find_by_id", return_value=None)

    assert client.get(URL).status_code == 404
