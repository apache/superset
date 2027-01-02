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
"""``/api/v1/time_range/`` must honor the relative start/end config."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
import rison
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.app import SupersetApp
from superset.daos.exceptions import DatasourceNotFound


def _until(client: Any, time_range: str) -> datetime:
    response = client.get(f"/api/v1/time_range/?q={rison.dumps(time_range)}")
    assert response.status_code == 200
    return datetime.fromisoformat(response.json["result"][0]["until"])


@pytest.mark.usefixtures("full_api_access")
def test_time_range_defaults_to_today(app: SupersetApp, client: Any) -> None:
    app.config["DEFAULT_RELATIVE_END_TIME"] = "today"
    today = datetime.combine(datetime.now().date(), datetime.min.time())

    assert _until(client, "Last month") == today


@pytest.mark.usefixtures("full_api_access")
def test_time_range_honors_relative_end_config(app: SupersetApp, client: Any) -> None:
    app.config["DEFAULT_RELATIVE_END_TIME"] = "tomorrow"
    tomorrow = datetime.combine(datetime.now().date(), datetime.min.time()) + timedelta(
        days=1
    )

    assert _until(client, "Last month") == tomorrow


@pytest.mark.usefixtures("full_api_access")
def test_time_range_accepts_mixed_naive_and_aware_bounds(client: Any) -> None:
    """
    A custom range with one offset-aware and one offset-naive bound resolves,
    each bound keeping the offset it was written with.
    """
    response = client.get(
        f"/api/v1/time_range/?q={rison.dumps('2024-01-01T00:00:00Z : 2024-01-02')}"
    )
    assert response.status_code == 200
    assert response.json["result"][0]["since"] == "2024-01-01T00:00:00+00:00"
    assert response.json["result"][0]["until"] == "2024-01-02T00:00:00"


@pytest.mark.usefixtures("full_api_access")
def test_time_range_rejects_a_reversed_mixed_range(client: Any) -> None:
    """Mixed bounds are ordered by wall clock, so a reversed one is a 400."""
    response = client.get(
        f"/api/v1/time_range/?q={rison.dumps('2024-01-02T00:00:00Z : 2024-01-01')}"
    )
    assert response.status_code == 400


def _dataset(timezone: str | None) -> MagicMock:
    datasource = MagicMock()
    datasource.get_dataset_timezone.return_value = timezone
    return datasource


@pytest.mark.usefixtures("full_api_access")
@freeze_time("2026-12-22T12:00:00Z")
def test_time_range_uses_the_dataset_clock(client: Any, mocker: MockerFixture) -> None:
    """
    At 12:00 UTC on Dec 22 it is already Dec 23 in Kiritimati, so Current day
    is that local day rather than the server's.
    """
    mocker.patch(
        "superset.views.api.load_optional_datasource",
        return_value=_dataset("Pacific/Kiritimati"),
    )
    response = client.get(
        "/api/v1/time_range/"
        f"?q={rison.dumps('Current day')}&datasource_id=1&datasource_type=table"
    )
    assert response.status_code == 200
    assert response.json["result"][0]["since"] == "2026-12-23T00:00:00"
    assert response.json["result"][0]["until"] == "2026-12-24T00:00:00"


@pytest.mark.usefixtures("full_api_access")
@freeze_time("2026-12-22T12:00:00Z")
def test_time_range_without_a_datasource_keeps_the_server_clock(
    client: Any,
) -> None:
    response = client.get(f"/api/v1/time_range/?q={rison.dumps('Current day')}")
    assert response.status_code == 200
    since = datetime.fromisoformat(response.json["result"][0]["since"])
    assert since == datetime.combine(datetime.now().date(), datetime.min.time())


@pytest.mark.usefixtures("full_api_access")
def test_time_range_missing_datasource_is_a_404(
    client: Any, mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.views.api.load_optional_datasource",
        side_effect=DatasourceNotFound(),
    )
    response = client.get(
        "/api/v1/time_range/"
        f"?q={rison.dumps('Current day')}&datasource_id=99&datasource_type=table"
    )
    assert response.status_code == 404


@pytest.mark.usefixtures("full_api_access")
@pytest.mark.parametrize(
    ("minutes", "since", "offsets"),
    [
        (45, "2026-11-01T01:45:00", {"-05:00"}),
        (60, "2026-11-01T01:30:00", {"-05:00"}),
        # 00:30 happens once, so only the end has an offset.
        (120, "2026-11-01T00:30:00", {None}),
    ],
)
@freeze_time("2026-11-01T07:30:00Z")
def test_time_range_tells_the_passes_of_a_repeated_hour_apart(
    client: Any,
    mocker: MockerFixture,
    minutes: int,
    since: str,
    offsets: set[str | None],
) -> None:
    """At the second 01:30, the end reads the same as a start one hour before."""
    mocker.patch(
        "superset.views.api.load_optional_datasource",
        return_value=_dataset("America/Chicago"),
    )
    time_range = f"DATEADD(DATETIME('now'), -{minutes}, minute) : now"
    response = client.get(
        "/api/v1/time_range/"
        f"?q={rison.dumps(time_range)}&datasource_id=1&datasource_type=table"
    )

    assert response.status_code == 200, response.json
    (result,) = response.json["result"]
    assert result["since"] == since
    assert {result.get("since_offset")} == offsets
    assert result["until"] == "2026-11-01T01:30:00"
    assert result["until_offset"] == "-06:00"


@pytest.mark.usefixtures("full_api_access")
@pytest.mark.parametrize(
    ("now", "since", "until"),
    [
        ("2026-11-01T07:30:00Z", "2026-10-31T00:30:00", "2026-10-31T01:30:00"),
        ("2026-03-08T08:30:00Z", "2026-03-07T02:30:00", "2026-03-07T03:30:00"),
    ],
)
def test_time_range_compares_the_last_hour_of_a_dst_change_with_an_hour(
    client: Any, mocker: MockerFixture, now: str, since: str, until: str
) -> None:
    """The label of the comparison names the hour its query reads."""
    mocker.patch(
        "superset.views.api.load_optional_datasource",
        return_value=_dataset("America/Chicago"),
    )
    time_range = {
        "timeRange": "DATEADD(DATETIME('now'), -60, minute) : now",
        "shift": "1 day ago",
    }
    with freeze_time(now):
        response = client.get(
            "/api/v1/time_range/"
            f"?q={rison.dumps([time_range])}&datasource_id=1&datasource_type=table"
        )

    assert response.status_code == 200, response.json
    (result,) = response.json["result"]
    assert (result["since"], result["until"]) == (since, until)
    assert not {"since_offset", "until_offset"} & set(result)


@pytest.mark.usefixtures("full_api_access")
def test_time_range_gives_no_offset_for_a_time_that_happens_once(
    client: Any, mocker: MockerFixture
) -> None:
    mocker.patch(
        "superset.views.api.load_optional_datasource",
        return_value=_dataset("America/Chicago"),
    )
    response = client.get(
        "/api/v1/time_range/"
        f"?q={rison.dumps('Last day')}&datasource_id=1&datasource_type=table"
    )
    assert response.status_code == 200
    assert not {"since_offset", "until_offset"} & set(response.json["result"][0])
