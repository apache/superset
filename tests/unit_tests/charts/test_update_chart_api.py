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
"""ChartRestApi.put error mapping."""

from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.commands.chart.exceptions import (
    ChartQueryContextBasisChangedError,
    ChartUpdateFailedError,
)


@pytest.mark.parametrize(
    ("error", "reason", "logged_at"),
    [
        (
            ChartQueryContextBasisChangedError(),
            "query_context_basis_changed",
            "info",
        ),
        (ChartUpdateFailedError(), None, "error"),
    ],
    ids=["basis-changed", "update-failed"],
)
def test_put_chart_logs_only_real_failures_as_errors(
    mocker: MockerFixture,
    client: Any,
    full_api_access: None,
    error: ChartUpdateFailedError,
    reason: str | None,
    logged_at: str,
) -> None:
    """A refused background query-context save is expected, so it isn't an error."""
    mocker.patch("superset.charts.api.UpdateChartCommand.run", side_effect=error)
    logger = mocker.patch("superset.charts.api.logger")

    response = client.put(
        "/api/v1/chart/1",
        json={"query_context": None, "query_context_generation": True},
    )

    assert response.status_code == 422
    assert response.json["message"] == str(error)
    assert response.json.get("reason") == reason
    assert [call[0] for call in logger.method_calls] == [logged_at]
