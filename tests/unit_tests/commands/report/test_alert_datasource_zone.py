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
"""An alert covers the same rows as the chart it watches."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pandas as pd
import pytest
from freezegun import freeze_time
from pytest_mock import MockerFixture

from superset.commands.report import alert
from superset.commands.report.alert import AlertCommand
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.models.core import Database

SQL = (
    "SELECT 1 WHERE ts >= '{{ get_time_filter(column='ts', default='Last day', "
    "strftime='%Y-%m-%d %H:%M:%S').from_expr }}'"
)


def _rendered(mocker: MockerFixture, chart: Any, database_id: int = 1) -> str:
    """The SQL an alert sends to its database."""
    database = Database(database_name="db", sqlalchemy_uri="sqlite://")
    get_df = mocker.patch.object(Database, "get_df", return_value=pd.DataFrame())
    mocker.patch.object(
        Database, "apply_limit_to_sql", side_effect=lambda sql, *_, **__: sql
    )
    mocker.patch(
        "superset.commands.report.alert.get_dynamic_executor", return_value=MagicMock()
    )
    mocker.patch("superset.commands.report.alert.security_manager", new=MagicMock())
    mocker.patch("superset.commands.report.alert.override_user", new=MagicMock())
    schedule = MagicMock(
        chart=chart, database=database, database_id=database_id, sql=SQL
    )
    AlertCommand(report_schedule=schedule, execution_id=uuid4())._execute_query()
    return get_df.call_args.kwargs.get("sql") or get_df.call_args.args[0]


# Already the 2nd in Auckland (UTC+13), still the 1st in UTC.
@freeze_time("2026-11-01 12:00:00")
@pytest.mark.usefixtures("app_context", "dataset_timezone_flag")
def test_an_alert_reads_today_on_the_clock_of_its_chart(mocker: MockerFixture) -> None:
    table = SqlaTable(
        table_name="events",
        columns=[TableColumn(column_name="ts", is_dttm=True, type="TIMESTAMP")],
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        database_id=1,
        extra='{"timezone": "Pacific/Auckland"}',
    )
    # Midnight on the 1st in Auckland, in the UTC frame the column is stored in.
    assert _rendered(mocker, SimpleNamespace(datasource=table)).endswith(
        "2026-10-31 11:00:00'"
    )
    # The alert reads another database than its chart.
    assert _rendered(mocker, SimpleNamespace(datasource=table), 2).endswith(
        "2026-10-31 00:00:00'"
    )
    # No chart, or a chart whose datasource has no time zone support.
    for chart in (None, SimpleNamespace(datasource=SimpleNamespace())):
        assert _rendered(mocker, chart).endswith("2026-10-31 00:00:00'")


@pytest.mark.usefixtures("app_context")
@pytest.mark.parametrize("flag", [True, False])
def test_an_alert_keeps_its_own_schema(
    mocker: MockerFixture, dataset_timezone_flag: Callable[[bool], None], flag: bool
) -> None:
    """The dataset supplies a time zone, not the place unqualified names are read."""
    dataset_timezone_flag(flag)
    processor = mocker.spy(alert.jinja_context, "get_template_processor")
    table = SqlaTable(
        table_name="events",
        schema="other",
        columns=[],
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        database_id=1,
        extra='{"timezone": "Pacific/Auckland"}',
    )
    _rendered(mocker, SimpleNamespace(datasource=table))
    assert processor.call_args.args[1] is (table if flag else None)
    assert processor.spy_return._schema is None
