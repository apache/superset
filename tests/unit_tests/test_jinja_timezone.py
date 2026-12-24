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
"""``get_time_filter`` covers the same window as the chart's own time filter."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from flask import current_app
from freezegun import freeze_time

from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.jinja_context import ExtraCache
from superset.models.core import Database

pytestmark = pytest.mark.usefixtures("app_context", "dataset_timezone_flag")

FORMAT = "%Y-%m-%d %H:%M"


def _table(zone: str | None, offset: int = 0) -> SqlaTable:
    return SqlaTable(
        table_name="events",
        columns=[
            TableColumn(column_name="ts", is_dttm=True, type="TIMESTAMP"),
            TableColumn(column_name="day", is_dttm=True, type="DATE"),
        ],
        main_dttm_col="ts",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        extra=None if zone is None else '{"timezone": "%s"}' % zone,
        offset=offset,
    )


def _bounds(
    table: SqlaTable | None,
    time_range: str = "today : tomorrow",
    column: str | None = None,
) -> tuple[str | None, str | None]:
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    with current_app.test_request_context(json={"queries": []}):
        time_filter = ExtraCache(database=database, table=table).get_time_filter(
            column=column, default=time_range, strftime=FORMAT
        )
    return time_filter.from_expr, time_filter.to_expr


# 10:00 on the 4th in Auckland, 15:00 on the 3rd in Los Angeles.
@freeze_time("2024-09-03 22:00:00")
@pytest.mark.parametrize(
    ("zone", "expected"),
    [
        ("Pacific/Auckland", ("2024-09-03 12:00", "2024-09-04 12:00")),
        ("America/Los_Angeles", ("2024-09-03 07:00", "2024-09-04 07:00")),
        ("UTC", ("2024-09-03 00:00", "2024-09-04 00:00")),
        (None, ("2024-09-03 00:00", "2024-09-04 00:00")),
    ],
)
def test_today_is_the_local_day_in_the_stored_frame(
    zone: str | None, expected: tuple[str, str]
) -> None:
    # No column: the bounds are for the dataset's own temporal column.
    assert _bounds(_table(zone)) == expected
    assert _bounds(_table(zone), column="ts") == expected


def test_a_25_hour_day_keeps_its_length() -> None:
    assert _bounds(_table("America/New_York"), "2026-11-01 : 2026-11-02") == (
        "2026-11-01 04:00",
        "2026-11-02 05:00",
    )


@freeze_time("2024-09-03 22:00:00")
def test_without_a_resolved_zone_the_bounds_stay_naive(
    dataset_timezone_flag: Callable[[bool], None],
) -> None:
    dataset_timezone_flag(False)
    for table in (None, _table(None, offset=3), _table("Pacific/Auckland")):
        assert _bounds(table) == ("2024-09-03 00:00", "2024-09-04 00:00")


@pytest.mark.parametrize("zone", ["Asia/Tokyo", "UTC"])
def test_a_zone_aware_bound_names_utc_like_the_filter_of_the_chart(zone: str) -> None:
    """PostgreSQL would read a plain literal in the time zone of the session."""
    table = _table(zone)
    table.database = Database(database_name="pg", sqlalchemy_uri="postgresql://h/db")
    table.columns[0].type = "TIMESTAMPTZ"
    with current_app.test_request_context(json={"queries": []}):
        time_filter = ExtraCache(database=table.database, table=table).get_time_filter(
            default="2024-06-15 : 2024-06-16", target_type="TIMESTAMPTZ"
        )
    hour = "2024-06-14 15" if zone == "Asia/Tokyo" else "2024-06-15 00"
    assert time_filter.from_expr == f"TIMESTAMPTZ '{hour}:00:00.000000+00'"

    query = QueryObject(
        datasource=table,
        columns=["ts"],
        metrics=[],
        filters=[{"col": "ts", "op": "==", "val": 1718409600000}],
        is_timeseries=False,
    )
    assert f"ts = TIMESTAMPTZ '{hour}:00:00.000000+00'" in table.get_query_str(
        query.to_dict()
    )
