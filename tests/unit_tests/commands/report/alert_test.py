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

from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest
from jinja2.exceptions import TemplateError
from pytest_mock import MockerFixture

from superset.commands.report.alert import AlertCommand
from superset.commands.report.exceptions import (
    AlertQueryError,
    AlertValidatorConfigError,
    ReportScheduleExecutorNotFoundError,
)
from superset.reports.models import ReportScheduleValidatorType, ReportState


def test_empty_query_result_with_operator_validator_returns_false_with_message(
    mocker: MockerFixture,
) -> None:
    """Test that empty results with operator validator returns (False, message)"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame(),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = '{"op": "<", "threshold": 0.75}'
    report_schedule_mock.id = 1
    report_schedule_mock.sql = "SELECT value FROM metrics WHERE value < 0.75"

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False
    assert command._result is None
    assert message == "Query returned no rows (empty result set)"


@pytest.mark.parametrize(
    "operator,threshold",
    [
        ("<", 0.75),
        ("<=", 100),
        (">", 50),
        (">=", 0),
        ("==", 42),
        ("!=", 0),
    ],
)
def test_empty_result_prevents_false_alerts_for_all_operators(
    mocker: MockerFixture,
    operator: str,
    threshold: float,
) -> None:
    """Test that empty results return (False, message) for any operator type"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame(),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = (
        f'{{"op": "{operator}", "threshold": {threshold}}}'
    )
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False, (
        f"Alert with operator '{operator}' should not trigger on empty results"
    )
    assert message == "Query returned no rows (empty result set)"


def test_empty_result_flow_sets_noop_state(mocker: MockerFixture) -> None:
    """Test that empty results lead to NOOP state with info message"""
    from superset.commands.report.execute import ReportNotTriggeredErrorState

    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame(),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.type = "Alert"
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = '{"op": "<", "threshold": 0.75}'
    report_schedule_mock.id = 1
    report_schedule_mock.last_state = ReportState.NOOP

    state = ReportNotTriggeredErrorState(
        report_schedule=report_schedule_mock,
        scheduled_dttm=mocker.Mock(),
        execution_id=uuid4(),
    )

    send_mock = mocker.patch.object(state, "send")
    update_mock = mocker.patch.object(state, "update_report_schedule_and_log")

    state.next()

    update_mock.assert_any_call(
        ReportState.NOOP, error_message="Query returned no rows (empty result set)"
    )
    send_mock.assert_not_called()


def test_malformed_config_raises_error_with_valid_result(
    mocker: MockerFixture,
) -> None:
    """Test that malformed config is detected when result is valid"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [0.5]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = "invalid json"
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    with pytest.raises(AlertValidatorConfigError):
        command.run()


def test_query_returning_null_value_returns_false_with_message(
    mocker: MockerFixture,
) -> None:
    """Test that query returning NULL value returns (False, message)"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [None]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = '{"op": "<", "threshold": 0.75}'
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False
    assert command._result is None, "Query returning NULL should set result to None"
    assert message == "Query returned NULL value"


def test_query_returning_zero_value_sets_result_to_zero(
    mocker: MockerFixture,
) -> None:
    """Test that query returning 0 value sets result to 0.0 (not None)"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [0]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = '{"op": "<", "threshold": 0.75}'
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert command._result == 0.0, "Query returning 0 should set result to 0.0"
    assert triggered is True, "0 < 0.75 should trigger alert"
    assert message is None
    assert report_schedule_mock.last_value == 0.0


def test_query_returning_nan_value_returns_false_with_message(
    mocker: MockerFixture,
) -> None:
    """Test that query returning NaN value returns (False, message)"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [np.nan]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = '{"op": ">", "threshold": 5}'
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False
    assert command._result is None, "Query returning NaN should set result to None"
    assert message == "Query returned NULL value"


@pytest.mark.parametrize(
    "value,expected_result,operator,threshold,should_trigger",
    [
        (0, 0.0, "<", 0.75, True),
        (0.5, 0.5, "<", 0.75, True),
        (1.0, 1.0, "<", 0.75, False),
        (0, 0.0, ">=", 0, True),
    ],
)
def test_value_handling_with_valid_numbers(
    mocker: MockerFixture,
    value: float,
    expected_result: float,
    operator: str,
    threshold: float,
    should_trigger: bool,
) -> None:
    """Test proper handling of valid numeric values including 0"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [value]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = (
        f'{{"op": "{operator}", "threshold": {threshold}}}'
    )
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()
    assert command._result == expected_result, (
        f"Value {value} should result in {expected_result}, got {command._result}"
    )
    assert triggered is should_trigger, (
        f"Value {value} with {operator} {threshold} should "
        f"{'trigger' if should_trigger else 'not trigger'} alert"
    )
    assert report_schedule_mock.last_value == expected_result
    if should_trigger:
        assert message is None
    else:
        assert message is None  # Non-trigger due to threshold, not NULL


@pytest.mark.parametrize(
    "value,expected_message",
    [
        (None, "Query returned NULL value"),
        (np.nan, "Query returned NULL value"),
    ],
)
def test_value_handling_with_null_and_nan(
    mocker: MockerFixture,
    value: float | None,
    expected_message: str,
) -> None:
    """Test that NULL and NaN values return (False, message)"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [value]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = '{"op": "<", "threshold": 0.75}'
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False
    assert message == expected_message
    assert command._result is None


@pytest.mark.parametrize(
    "previous_values,expected",
    [
        ([12.0, 11.0], True),
        ([12.0, 9.0], False),
        ([12.0], False),
        ([12.0, None], False),
    ],
)
def test_operator_validator_requires_consecutive_matching_results(
    mocker: MockerFixture,
    previous_values: list[float | None],
    expected: bool,
) -> None:
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [13]}),
    )
    find_results = mocker.patch(
        "superset.commands.report.alert.ReportScheduleDAO.find_recent_alert_results",
        return_value=[SimpleNamespace(value=value) for value in previous_values],
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.OPERATOR
    report_schedule_mock.validator_config_json = (
        '{"op": ">", "threshold": 10, "consecutive_checks": 3}'
    )
    report_schedule_mock.id = 1

    triggered, message = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    ).run()

    assert triggered is expected
    assert message is None
    find_results.assert_called_once_with(report_schedule_mock, limit=2)


@pytest.mark.parametrize(
    "current_value,previous_values,direction,operator,threshold,expected",
    [
        (120.0, [100.0], "increase", ">=", 20, True),
        (115.0, [100.0], "increase", ">=", 20, False),
        (75.0, [100.0], "decrease", ">=", 20, True),
        (90.0, [100.0], "decrease", ">=", 20, False),
        (-60.0, [-100.0], "increase", ">=", 40, True),
        (129.0, [100.0], "increase", ">=", 29, True),
        (129.0, [100.0], "increase", "<", 29, False),
        (105.0, [100.0], "increase", "<", 10, True),
        (50.0, [100.0], "increase", "<", 10, False),
        (150.0, [100.0], "decrease", "<", 10, False),
        (95.0, [100.0], "decrease", "<", 10, True),
        (100.0, [100.0], "increase", "<", 10, False),
        (100.0, [100.0], "decrease", "<", 10, False),
    ],
)
def test_percent_change_validator_compares_single_run(
    mocker: MockerFixture,
    current_value: float,
    previous_values: list[float],
    direction: str,
    operator: str,
    threshold: float,
    expected: bool,
) -> None:
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [current_value]}),
    )
    find_results = mocker.patch(
        "superset.commands.report.alert.ReportScheduleDAO.find_recent_alert_results",
        return_value=[SimpleNamespace(value=value) for value in previous_values],
    )

    report_schedule_mock = mocker.Mock(
        validator_type=ReportScheduleValidatorType.OPERATOR,
        validator_config_json=(
            f'{{"op": "{operator}", "threshold": '
            f'{threshold}, "mode": "percent_change", '
            f'"direction": "{direction}", "consecutive_checks": 1'
            "}"
        ),
        id=1,
    )

    result = AlertCommand(report_schedule_mock, uuid4()).run()

    assert result == (expected, None)
    find_results.assert_called_once_with(report_schedule_mock, limit=1)


@pytest.mark.parametrize(
    "current_value,previous_values,operator,threshold,expected",
    [
        (72.0, [85.0, 100.0], ">", 10, True),
        (72.0, [95.0, 100.0], ">", 10, False),
        (85.0, [100.0, 70.0], "<", 20, False),
    ],
)
def test_percent_change_validator_requires_consecutive_matching_changes(
    mocker: MockerFixture,
    current_value: float,
    previous_values: list[float],
    operator: str,
    threshold: float,
    expected: bool,
) -> None:
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [current_value]}),
    )
    find_results = mocker.patch(
        "superset.commands.report.alert.ReportScheduleDAO.find_recent_alert_results",
        return_value=[SimpleNamespace(value=value) for value in previous_values],
    )

    report_schedule_mock = mocker.Mock(
        validator_type=ReportScheduleValidatorType.OPERATOR,
        validator_config_json=(
            f'{{"op": "{operator}", "threshold": {threshold}, '
            '"mode": "percent_change", '
            '"direction": "decrease", "consecutive_checks": 2}'
        ),
        id=1,
    )

    result = AlertCommand(report_schedule_mock, uuid4()).run()

    assert result == (expected, None)
    find_results.assert_called_once_with(report_schedule_mock, limit=2)


@pytest.mark.parametrize(
    "consecutive_checks,previous_values,expected_message",
    [
        (1, [], "Not enough previous runs for percent change comparison"),
        (2, [85.0], "Not enough previous runs for percent change comparison"),
        (1, [None], "Not enough previous runs for percent change comparison"),
        (1, [0.0], "Percent change undefined: previous value is 0"),
    ],
)
def test_percent_change_validator_handles_insufficient_and_zero_history(
    mocker: MockerFixture,
    consecutive_checks: int,
    previous_values: list[float | None],
    expected_message: str,
) -> None:
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [120.0]}),
    )
    find_results = mocker.patch(
        "superset.commands.report.alert.ReportScheduleDAO.find_recent_alert_results",
        return_value=[SimpleNamespace(value=value) for value in previous_values],
    )

    report_schedule_mock = mocker.Mock(
        validator_type=ReportScheduleValidatorType.OPERATOR,
        validator_config_json=(
            '{"op": ">=", "threshold": 20, "mode": "percent_change", '
            f'"direction": "increase", "consecutive_checks": {consecutive_checks}'
            "}"
        ),
        id=1,
    )

    result = AlertCommand(report_schedule_mock, uuid4()).run()

    assert result == (False, expected_message)
    find_results.assert_called_once_with(report_schedule_mock, limit=consecutive_checks)


def test_percent_change_validator_skips_history_for_null_current_value(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [None]}),
    )
    find_results = mocker.patch(
        "superset.commands.report.alert.ReportScheduleDAO.find_recent_alert_results"
    )

    report_schedule_mock = mocker.Mock(
        validator_type=ReportScheduleValidatorType.OPERATOR,
        validator_config_json=(
            '{"op": ">=", "threshold": 20, "mode": "percent_change", '
            '"direction": "increase", "consecutive_checks": 1}'
        ),
        id=1,
    )

    result = AlertCommand(report_schedule_mock, uuid4()).run()

    assert result == (False, None)
    find_results.assert_not_called()


def test_operator_validator_does_not_query_history_for_single_check(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [13]}),
    )
    find_results = mocker.patch(
        "superset.commands.report.alert.ReportScheduleDAO.find_recent_alert_results"
    )
    report_schedule_mock = mocker.Mock(
        validator_type=ReportScheduleValidatorType.OPERATOR,
        validator_config_json='{"op": ">", "threshold": 10}',
        id=1,
    )

    triggered, _ = AlertCommand(report_schedule_mock, uuid4()).run()

    assert triggered is True
    find_results.assert_not_called()


def test_operator_validator_does_not_query_history_when_current_check_fails(
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [9]}),
    )
    find_results = mocker.patch(
        "superset.commands.report.alert.ReportScheduleDAO.find_recent_alert_results"
    )
    report_schedule_mock = mocker.Mock(
        validator_type=ReportScheduleValidatorType.OPERATOR,
        validator_config_json=('{"op": ">", "threshold": 10, "consecutive_checks": 3}'),
        id=1,
    )

    triggered, _ = AlertCommand(report_schedule_mock, uuid4()).run()

    assert triggered is False
    find_results.assert_not_called()


def test_not_null_validator_with_valid_value_triggers_alert(
    mocker: MockerFixture,
) -> None:
    """Test NOT_NULL validator triggers with valid non-null value"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [42]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.NOT_NULL
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is True, "NOT_NULL with valid value should trigger alert"
    assert command._result == 42
    assert message is None
    assert report_schedule_mock.last_value_row_json == "42"


def test_not_null_validator_with_null_value_does_not_trigger(
    mocker: MockerFixture,
) -> None:
    """Test NOT_NULL validator normalizes NULL to None and doesn't trigger"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [None]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.NOT_NULL
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False, "NOT_NULL with NULL value should not trigger"
    assert command._result is None
    assert message == "Query returned NULL value"


def test_not_null_validator_with_nan_value_does_not_trigger(
    mocker: MockerFixture,
) -> None:
    """Test NOT_NULL validator normalizes NaN to None and doesn't trigger"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [np.nan]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.NOT_NULL
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False, "NOT_NULL with NaN value should not trigger"
    assert command._result is None
    assert message == "Query returned NULL value"


def test_not_null_validator_with_zero_value_does_not_trigger(
    mocker: MockerFixture,
) -> None:
    """Test NOT_NULL validator with 0 value does not trigger (0 is falsy)"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame({"value": [0]}),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.NOT_NULL
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False, "NOT_NULL with 0 value should not trigger"
    assert command._result == 0


def test_not_null_validator_with_empty_result_does_not_trigger(
    mocker: MockerFixture,
) -> None:
    """Test NOT_NULL validator with empty result does not trigger"""
    mocker.patch(
        "superset.commands.report.alert.retry_call",
        side_effect=lambda func, *args, **kwargs: func(*args, **kwargs),
    )
    mocker.patch(
        "superset.commands.report.alert.AlertCommand._execute_query",
        return_value=pd.DataFrame(),
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.validator_type = ReportScheduleValidatorType.NOT_NULL
    report_schedule_mock.id = 1

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    triggered, message = command.run()

    assert triggered is False, "NOT_NULL with empty result should not trigger"
    assert command._result is None


def test_execute_query_raises_when_executor_user_missing(
    mocker: MockerFixture,
) -> None:
    """
    When the configured executor user cannot be resolved
    (``security_manager.find_user`` returns ``None``), the alert-query path
    raises a dedicated ``ReportScheduleExecutorNotFoundError`` naming the
    username, rather than swallowing it into an opaque ``AlertQueryError`` (or
    surfacing a NoneType/AttributeError from the downstream auth flow).
    """
    template_processor_mock = mocker.Mock()
    template_processor_mock.process_template.return_value = "SELECT value FROM metrics"
    mocker.patch(
        "superset.commands.report.alert.jinja_context.get_template_processor",
        return_value=template_processor_mock,
    )
    mocker.patch(
        "superset.commands.report.alert.get_executor",
        return_value=("executor", "ghost_user"),
    )
    mocker.patch(
        "superset.commands.report.alert.security_manager.find_user",
        return_value=None,
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.id = 1
    report_schedule_mock.run_as_type = None
    report_schedule_mock.run_alert_query_as_type = None
    report_schedule_mock.sql = "SELECT value FROM metrics"
    report_schedule_mock.database.backend = "sqlite"
    report_schedule_mock.database.allow_dml = False

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    with pytest.raises(ReportScheduleExecutorNotFoundError, match="ghost_user"):
        command._execute_query()


def test_execute_query_wraps_template_rendering_error(
    mocker: MockerFixture,
) -> None:
    """
    A Jinja rendering error raised while templating the alert's SQL (e.g. an
    undefined variable in the alert query) must surface as the documented
    ``AlertQueryError``, not propagate as a raw ``jinja2.exceptions.TemplateError``.
    """
    template_processor_mock = mocker.Mock()
    template_processor_mock.process_template.side_effect = TemplateError(
        "'foo' is undefined"
    )
    mocker.patch(
        "superset.commands.report.alert.jinja_context.get_template_processor",
        return_value=template_processor_mock,
    )
    mocker.patch(
        "superset.commands.report.alert.get_executor",
        return_value=("fixed_user", "template_user"),
    )
    executor_user = mocker.Mock(is_active=True)
    mocker.patch(
        "superset.commands.report.alert.security_manager.find_user",
        return_value=executor_user,
    )

    report_schedule_mock = mocker.Mock()
    report_schedule_mock.id = 1
    report_schedule_mock.run_as_type = None
    report_schedule_mock.run_alert_query_as_type = None
    report_schedule_mock.editors = []
    report_schedule_mock.sql = "SELECT {{ foo }} FROM metrics"

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    with pytest.raises(AlertQueryError) as exc:
        command._execute_query()

    assert isinstance(exc.value.__cause__, TemplateError)
    template_processor_mock.process_template.assert_called_once_with(
        "SELECT {{ foo }} FROM metrics"
    )


@pytest.mark.parametrize("allow_dml", [False, True])
@pytest.mark.parametrize(
    "sql, rejected_head",
    [
        ("PUT file:///tmp/data.csv @my_stage", "PUT"),
        ("SELECT value FROM metrics", None),
    ],
)
def test_validate_rendered_sql_client_file_transfer_gate(
    mocker: MockerFixture,
    allow_dml: bool,
    sql: str,
    rejected_head: str | None,
) -> None:
    """
    A client-side file-transfer command in an alert query is rejected whether
    or not the database allows DML: it does file I/O on the host running the
    query rather than reading or writing table data, so `allow_dml` does not
    govern it. An ordinary read-only query is left alone either way.
    """
    report_schedule_mock = mocker.Mock()
    report_schedule_mock.database.backend = "snowflake"
    report_schedule_mock.database.allow_dml = allow_dml

    command = AlertCommand(
        report_schedule=report_schedule_mock,
        execution_id=uuid4(),
    )

    if rejected_head is None:
        command._validate_rendered_sql(sql)
        return

    with pytest.raises(AlertQueryError, match=rejected_head):
        command._validate_rendered_sql(sql)
