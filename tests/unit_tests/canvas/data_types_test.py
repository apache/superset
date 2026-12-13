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
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture


@pytest.fixture
def chart_data(mocker: MockerFixture) -> MagicMock:
    """The chart data pipeline, with the loaded query object's row limit."""
    schema = mocker.patch("superset.charts.schemas.ChartDataQueryContextSchema")
    schema.return_value.load.return_value.queries = [SimpleNamespace(row_limit=5)]
    return mocker.patch(
        "superset.commands.chart.data.get_data_command.ChartDataCommand"
    )


def answer(chart_data: MagicMock, result: dict[str, Any]) -> None:
    chart_data.return_value.run.return_value = {"queries": [result]}


def test_a_binding_reports_each_columns_type(chart_data: MagicMock) -> None:
    from superset.canvas.data import run_binding

    answer(
        chart_data,
        {
            "data": [{"ds": 1706659200000, "count": 3}],
            "colnames": ["ds", "count"],
            "coltypes": [2, 0],
        },
    )

    data = run_binding({"datasetId": 1, "metrics": ["count"]})

    assert data.coltypes == {"ds": 2, "count": 0}


@pytest.mark.parametrize(
    "counts, truncated",
    [
        ({"rowcount": 4, "sql_rowcount": 4}, False),
        ({"rowcount": 5, "sql_rowcount": 5}, True),
        # Explore's rule counts the rows the SQL returned when it has them.
        ({"rowcount": 2, "sql_rowcount": 5}, True),
        ({"rowcount": 5}, True),
        ({}, False),
    ],
)
def test_truncated_follows_explores_row_limit_reached_rule(
    chart_data: MagicMock, counts: dict[str, int], truncated: bool
) -> None:
    """Held against the loaded query object's limit, not the binding's."""
    from superset.canvas.data import run_binding

    answer(chart_data, {"data": [], **counts})

    assert run_binding({"datasetId": 1, "rowLimit": 50}).truncated is truncated
