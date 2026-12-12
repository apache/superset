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

from typing import Any
from unittest.mock import MagicMock, PropertyMock

from pytest_mock import MockerFixture

from superset.commands.explore.get import GetExploreCommand
from superset.commands.explore.parameters import CommandParameters
from superset.connectors.sqla.models import SqlaTable, TableColumn


def test_explore_returns_the_chart_time_scope(mocker: MockerFixture) -> None:
    """Explore gets the chart's own time scope to apply a dashboard time range."""
    dataset: SqlaTable = SqlaTable(
        id=42,
        table_name="orders",
        main_dttm_col="ds",
        columns=[
            TableColumn(column_name="ds", is_dttm=True),
            TableColumn(column_name="created_at", is_dttm=True),
        ],
    )
    mocker.patch.object(
        SqlaTable, "data", new_callable=PropertyMock, return_value={"name": "orders"}
    )
    mocker.patch(
        "superset.commands.explore.get.get_form_data",
        return_value=({"x_axis": "created_at"}, None),
    )
    mocker.patch(
        "superset.commands.explore.get.get_datasource_info",
        side_effect=lambda id, kind, form: (id, kind),
    )
    mocker.patch(
        "superset.commands.explore.get.utils.convert_legacy_filters_into_adhoc"
    )
    mocker.patch("superset.commands.explore.get.utils.merge_extra_filters")
    mocker.patch("superset.commands.explore.get.utils.merge_request_params")
    mocker.patch("superset.commands.explore.get.request", new=MagicMock())
    mocker.patch(
        "superset.commands.explore.get.sanitize_datasource_data",
        side_effect=lambda data: data,
    )
    mocker.patch(
        "superset.commands.explore.get.security_manager"
    ).can_access.return_value = True
    mocker.patch(
        "superset.commands.explore.get.DatasourceDAO.get_datasource",
        return_value=dataset,
    )
    mocker.patch(
        "superset.commands.explore.get.DatasetDAO.get_rls_filters_for_dataset",
        return_value=[],
    )

    result: dict[str, Any] | None = GetExploreCommand(
        CommandParameters(None, None, 42, "table", None)
    ).run()

    assert result is not None
    assert result["time_scope"] == {
        "known": True,
        "columns": ["created_at", "ds"],
        "time_column": None,
        "axis_time_column": "created_at",
    }
