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
import copy
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pandas as pd
from pytest_mock import MockerFixture

from superset.commands.report.alert import AlertCommand
from superset.commands.report.create import CreateReportScheduleCommand
from superset.commands.report.delete import DeleteReportScheduleCommand
from superset.commands.report.execute import AsyncExecuteReportScheduleCommand
from superset.commands.report.execute_now import ExecuteReportScheduleNowCommand
from superset.commands.report.update import UpdateReportScheduleCommand
from superset.commands.report.update_config import UpdateReportConfigCommand
from superset.reports.models import ReportScheduleType, ReportScheduleValidatorType


def _assert_unchanged(
    command: Any, bindings: dict[str, Any], contents: dict[str, Any]
) -> None:
    """Attribute bindings and dict payloads are the ones ``__init__`` set."""
    assert command.__dict__.keys() == bindings.keys()
    for key, value in bindings.items():
        assert command.__dict__[key] is value
    for key, value in contents.items():
        assert command.__dict__[key] == value


def _capture(command: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    bindings = dict(command.__dict__)
    contents = {
        key: copy.deepcopy(value)
        for key, value in bindings.items()
        if isinstance(value, dict)
    }
    return bindings, contents


def test_create_validate_returns_normalized_payload_without_mutating_command(
    mocker: MockerFixture,
) -> None:
    database = Mock()
    mocker.patch(
        "superset.commands.report.create.DatabaseDAO.find_by_id",
        return_value=database,
    )
    mocker.patch(
        "superset.commands.report.create.ReportScheduleDAO.validate_update_uniqueness",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.report.create.ReportScheduleDAO"
        ".validate_unique_creation_method",
        return_value=True,
    )
    mocker.patch.object(CreateReportScheduleCommand, "_populate_recipients")
    mocker.patch.object(CreateReportScheduleCommand, "validate_report_frequency")
    mocker.patch.object(CreateReportScheduleCommand, "validate_chart_dashboard")
    mocker.patch.object(CreateReportScheduleCommand, "_validate_report_extra")
    mocker.patch.object(CreateReportScheduleCommand, "validate_alert_query")
    mocker.patch.object(CreateReportScheduleCommand, "_validate_executors")
    mocker.patch("superset.commands.report.create.populate_subjects")

    submitted = {
        "type": ReportScheduleType.ALERT,
        "name": "Threshold",
        "crontab": "0 9 * * *",
        "creation_method": "alerts_reports",
        "database": 7,
        "sql": "SELECT 1",
        "validator_config_json": {"op": ">", "threshold": 1},
    }
    command = CreateReportScheduleCommand(submitted)
    bindings, contents = _capture(command)

    properties = command._validated_properties()
    command.validate()

    _assert_unchanged(command, bindings, contents)
    assert properties["database"] is database
    assert properties["validator_config_json"] == '{"op": ">", "threshold": 1}'
    assert command._properties["database"] == 7
    assert command._properties["validator_config_json"] == {"op": ">", "threshold": 1}


def test_update_validate_returns_model_and_payload_without_mutating_command(
    mocker: MockerFixture,
) -> None:
    model = Mock()
    model.type = ReportScheduleType.REPORT
    model.database_id = None
    model.creation_method = "alerts_reports"
    model.name = "Daily"
    model.crontab = "0 9 * * *"
    model.last_state = "noop"
    model.editors = []
    model.recipients = []
    model.chart_id = None
    model.dashboard_id = None
    model.extra_json = None
    model.report_format = "PNG"
    model.run_as = None
    model.run_as_type = None
    model.run_alert_query_as = None
    model.run_alert_query_as_type = None
    model.retry_on_failure = False
    model.send_failed_reports = False
    mocker.patch(
        "superset.commands.report.update.ReportScheduleDAO.find_by_id",
        return_value=model,
    )
    mocker.patch(
        "superset.commands.report.update.ReportScheduleDAO.validate_update_uniqueness",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.report.update.security_manager.raise_for_editorship"
    )
    mocker.patch.object(UpdateReportScheduleCommand, "validate_chart_dashboard")
    mocker.patch.object(UpdateReportScheduleCommand, "validate_report_frequency")
    mocker.patch.object(UpdateReportScheduleCommand, "_validate_report_extra")
    mocker.patch.object(UpdateReportScheduleCommand, "_validate_executors")
    mocker.patch("superset.commands.report.update.compute_subjects")
    mocker.patch(
        "superset.commands.report.update.is_feature_enabled", return_value=False
    )

    command = UpdateReportScheduleCommand(1, {"name": "Renamed", "active": True})
    bindings, contents = _capture(command)

    loaded, properties = command._validated_model_and_properties()
    command.validate()

    _assert_unchanged(command, bindings, contents)
    assert loaded is model
    assert properties["name"] == "Renamed"
    assert command._model is None
    assert command._properties == {"name": "Renamed", "active": True}


def test_delete_and_execute_validate_do_not_store_loaded_models(
    mocker: MockerFixture,
) -> None:
    schedule = Mock()
    mocker.patch(
        "superset.commands.report.delete.ReportScheduleDAO.find_by_ids",
        return_value=[schedule],
    )
    mocker.patch(
        "superset.commands.report.delete.security_manager.raise_for_editorship"
    )
    mocker.patch(
        "superset.commands.report.execute_now.ReportScheduleDAO.find_by_id",
        return_value=schedule,
    )
    mocker.patch(
        "superset.commands.report.execute_now.security_manager.raise_for_editorship"
    )
    query = Mock()
    query.filter_by.return_value.one_or_none.return_value = schedule
    mocker.patch(
        "superset.commands.report.execute.db.session.query", return_value=query
    )

    delete_command = DeleteReportScheduleCommand([1])
    execute_now = ExecuteReportScheduleNowCommand(1)
    async_execute = AsyncExecuteReportScheduleCommand(str(uuid4()), 1, schedule)
    captured = {
        delete_command: _capture(delete_command),
        execute_now: _capture(execute_now),
        async_execute: _capture(async_execute),
    }

    delete_command.validate()
    execute_now.validate()
    async_execute.validate()
    assert async_execute._load_model() is schedule

    for command, (bindings, contents) in captured.items():
        _assert_unchanged(command, bindings, contents)
    assert "_models" not in delete_command.__dict__
    assert "_model" not in execute_now.__dict__
    assert "_model" not in async_execute.__dict__


def test_update_config_and_alert_validate_do_not_store_results(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.report.update_config.ReportScheduleDAO"
        ".find_with_email_recipients",
        return_value=[],
    )
    mocker.patch(
        "superset.commands.report.update_config.ReportScheduleDAO.find_by_type",
        return_value=[],
    )
    mocker.patch(
        "superset.commands.report.update_config.ReportConfigDAO.get_effective_value",
        return_value=None,
    )
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [1]}),
    )

    config_command = UpdateReportConfigCommand({"alerts_attach_reports": False})
    schedule = Mock()
    schedule.validator_type = ReportScheduleValidatorType.OPERATOR
    schedule.validator_config_json = '{"op": ">", "threshold": 0}'
    schedule.id = 1
    alert_command = AlertCommand(schedule, uuid4())
    captured = {
        config_command: _capture(config_command),
        alert_command: _capture(alert_command),
    }

    config_command.validate()
    alert_command.validate()

    for command, (bindings, contents) in captured.items():
        _assert_unchanged(command, bindings, contents)
    assert "_impacted" not in config_command.__dict__
    assert "_result" not in alert_command.__dict__


def test_create_run_persists_the_validated_payload(
    mocker: MockerFixture, app_context: None
) -> None:
    """``run`` hands the DAO the payload the validator normalized, not the input."""
    from flask import g

    normalized = {
        "name": "Threshold",
        "type": ReportScheduleType.ALERT,
        "database": Mock(),
    }
    mocker.patch.object(
        CreateReportScheduleCommand,
        "_validated_properties",
        return_value=normalized,
    )
    create = mocker.patch("superset.commands.report.create.ReportScheduleDAO.create")
    g.in_transaction = True
    try:
        CreateReportScheduleCommand({"name": "Threshold", "database": 7}).run()
    finally:
        g.in_transaction = False
    create.assert_called_once_with(attributes=normalized)


def test_update_run_persists_the_validated_model_and_payload(
    mocker: MockerFixture, app_context: None
) -> None:
    """``run`` hands the DAO the schedule and payload the validator returned."""
    from flask import g

    model = Mock()
    normalized = {"name": "Renamed", "database": Mock()}
    mocker.patch.object(
        UpdateReportScheduleCommand,
        "_validated_model_and_properties",
        return_value=(model, normalized),
    )
    update = mocker.patch("superset.commands.report.update.ReportScheduleDAO.update")
    g.in_transaction = True
    try:
        UpdateReportScheduleCommand(1, {"name": "Renamed", "database": 7}).run()
    finally:
        g.in_transaction = False
    update.assert_called_once_with(model, normalized)
