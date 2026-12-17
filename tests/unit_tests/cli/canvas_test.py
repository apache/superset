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

from unittest.mock import MagicMock

from click.testing import CliRunner
from pytest_mock import MockerFixture

from superset.canvas.conversion import Issue
from superset.cli import canvas
from superset.commands.dashboard.exceptions import DashboardNotFoundError


def test_from_dashboard_converts_as_the_named_user_and_prints_the_report(
    mocker: MockerFixture, app_context: None
) -> None:
    user = MagicMock()
    mocker.patch("superset.cli.canvas.security_manager.find_user", return_value=user)
    override = mocker.patch("superset.cli.canvas.override_user")
    converted = MagicMock(
        canvas=MagicMock(id=42, url="/canvas/sales/"),
        report=[Issue("unsupported_filter", "left out", "NATIVE_FILTER-1")],
    )
    command = mocker.patch(
        "superset.commands.canvas.convert_dashboard.ConvertDashboardToCanvasCommand"
    )
    command.return_value.run.return_value = converted

    result = CliRunner().invoke(
        canvas.canvas,
        ["from-dashboard", "sales", "--title", "Sales v2", "--username", "alice"],
    )

    assert result.exit_code == 0, result.output
    assert command.call_args.args == ("sales", "Sales v2", None)
    override.assert_called_once_with(user=user)
    assert "Created canvas 42 (/canvas/sales/)" in result.output
    assert "unsupported_filter [NATIVE_FILTER-1]: left out" in result.output


def test_from_dashboard_refuses_an_unknown_user(
    mocker: MockerFixture, app_context: None
) -> None:
    mocker.patch("superset.cli.canvas.security_manager.find_user", return_value=None)

    result = CliRunner().invoke(canvas.canvas, ["from-dashboard", "7", "-u", "nobody"])

    assert result.exit_code != 0
    assert "User 'nobody' not found" in result.output


def test_from_dashboard_reports_a_missing_dashboard(
    mocker: MockerFixture, app_context: None
) -> None:
    mocker.patch(
        "superset.cli.canvas.security_manager.find_user", return_value=MagicMock()
    )
    mocker.patch("superset.cli.canvas.override_user")
    command = mocker.patch(
        "superset.commands.canvas.convert_dashboard.ConvertDashboardToCanvasCommand"
    )
    command.return_value.run.side_effect = DashboardNotFoundError()

    result = CliRunner().invoke(canvas.canvas, ["from-dashboard", "nope"])

    assert result.exit_code == 1
    assert "Dashboard 'nope' not found" in result.output
