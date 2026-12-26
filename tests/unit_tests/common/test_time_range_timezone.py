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
"""Relative time ranges are read on the clock of the dataset."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.common.utils.time_range_utils import (
    get_since_until_from_time_range,
    get_zone_from_datasource,
)
from superset.utils.temporal_semantics import resolve_temporal_semantics
from tests.fixtures.time_range_policy import policy as limits_policy

pytestmark = pytest.mark.usefixtures("app_context", "server_clock_is_utc")


def _datasource(zone: str | None, flag: bool = True) -> Any:
    semantics = resolve_temporal_semantics(
        dataset_zone_name=zone, deployment_default=None, feature_enabled=flag
    )
    return SimpleNamespace(temporal_semantics=semantics)


NO_ZONE = [
    None,
    object(),
    MagicMock(),
    _datasource(None),
    _datasource("Asia/Kolkata", flag=False),
]


def test_zone_from_datasource() -> None:
    assert get_zone_from_datasource(_datasource("Asia/Kolkata")) == ZoneInfo(
        "Asia/Kolkata"
    )
    assert [get_zone_from_datasource(datasource) for datasource in NO_ZONE] == [
        None
    ] * len(NO_ZONE)


# 07:30 on the 15th in Kolkata, 22:00 on the 14th in New York.
@freeze_time("2024-06-15 02:00:00")
def test_today_is_the_day_of_the_dataset() -> None:
    def today(**kwargs: object) -> datetime | None:
        return get_since_until_from_time_range("today : tomorrow", **kwargs)[0]  # type: ignore[arg-type]

    new_york = ZoneInfo("America/New_York")
    kolkata = _datasource("Asia/Kolkata")
    assert today(datasource=kolkata) == datetime(2024, 6, 15)
    assert today(datasource=_datasource("America/New_York")) == datetime(2024, 6, 14)
    assert today(datasource=kolkata, zone=new_york) == datetime(2024, 6, 14)
    for datasource in NO_ZONE:
        assert today(datasource=datasource) == datetime(2024, 6, 15)


@freeze_time("2024-06-15 02:00:00")
def test_limits_and_tree_exports_use_the_same_day(mocker: MockerFixture) -> None:
    """A range read on the dataset's clock is judged against the same clock."""
    from superset.charts.data import tree_export
    from superset.mcp_service.dashboard_scope import intersect_time_ranges
    from superset.time_range_limits.policy import datasource_now, datasource_timezone

    mocker.patch.dict("os.environ", {"TZ": "UTC"})
    now = datetime.now()
    kolkata = _datasource("Asia/Kolkata")
    assert datasource_now(kolkata, now) == datetime(2024, 6, 15, 7, 30)
    assert datasource_timezone(kolkata, now) == "Asia/Kolkata"
    assert datasource_now(None, now) == now
    assert datasource_timezone(None, now) == "UTC"

    new_york = _datasource("America/New_York")
    assert intersect_time_ranges(
        "today : tomorrow", "today : now", dataset=new_york
    ) == ("2024-06-14T00:00:00 : 2024-06-14T22:00:00")

    # The fold compares raw UTC values, so its bounds are converted to UTC.
    new_york.columns = []
    new_york.adjust_time_bounds = lambda since, until, column: (
        since + timedelta(hours=4),
        until + timedelta(hours=4),
    )
    assert tree_export._bounds({}, ["today : tomorrow"], new_york) == [
        ["2024-06-14T04:00:00", "2024-06-15T04:00:00"]
    ]
    assert tree_export._bounds({}, ["today : tomorrow"]) == [
        ["2024-06-15T00:00:00", "2024-06-16T00:00:00"]
    ]


@freeze_time("2024-06-15 02:00:00")
def test_a_look_forward_limit_ends_with_the_day_of_the_dataset(
    mocker: MockerFixture,
) -> None:
    from superset.time_range_limits import enforcement, policy
    from superset.time_range_limits.policy import TimeRangeLimitError

    limits = policy.parse_time_range_limits(limits_policy(None, None, (1, "PT1H")))
    mocker.patch.object(policy, "load_global", return_value=limits)
    kolkata = _datasource("Asia/Kolkata")
    kolkata.id, kolkata.type = 1, "table"
    range_ = (datetime(2024, 6, 15), datetime(2024, 6, 15, 7, 30), None)
    enforcement._check_limits(kolkata, None, datetime.now(), [([range_], False)])
    server = SimpleNamespace(id=1, type="table")
    with pytest.raises(TimeRangeLimitError):
        enforcement._check_limits(server, None, datetime.now(), [([range_], False)])
