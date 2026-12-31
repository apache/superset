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
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional
from unittest.mock import ANY, call, Mock, patch
from uuid import UUID, uuid4

import pytest
from flask.ctx import AppContext
from flask_appbuilder.security.sqla.models import User
from freezegun import freeze_time
from slack_sdk.errors import (
    BotUserAccessError,
    SlackApiError,
    SlackClientConfigurationError,
    SlackClientError,
    SlackClientNotConnectedError,
    SlackObjectFormationError,
    SlackRequestError,
    SlackTokenRotationError,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.sql import func, text

try:
    # Flask-SQLAlchemy 3.x (required by SQLAlchemy 2.0)
    from flask_sqlalchemy.query import Query as BaseQuery
except ImportError:  # pragma: no cover
    # Flask-SQLAlchemy 2.x
    from flask_sqlalchemy import BaseQuery

from superset import db, security_manager
from superset.commands.chart.update import UpdateChartCommand
from superset.commands.report.exceptions import (
    AlertQueryError,
    AlertQueryInvalidTypeError,
    AlertQueryMultipleColumnsError,
    AlertQueryMultipleRowsError,
    ReportScheduleClientErrorsException,
    ReportScheduleCsvFailedError,
    ReportScheduleExecutorAccessDeniedError,
    ReportScheduleNotFoundError,
    ReportSchedulePreviousWorkingError,
    ReportScheduleScreenshotFailedError,
    ReportScheduleScreenshotTimeout,
    ReportScheduleSystemErrorsException,
    ReportScheduleUnexpectedError,
    ReportScheduleWorkingTimeoutError,
)
from superset.commands.report.execute import (
    AsyncExecuteReportScheduleCommand,
    BaseReportState,
)
from superset.commands.report.log_prune import AsyncPruneReportScheduleLogCommand
from superset.daos.report import (
    REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
    ReportScheduleDAO,
)
from superset.daos.user import UserDAO
from superset.exceptions import SupersetException
from superset.key_value.models import KeyValueEntry
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.reports.models import (
    ReportDataFormat,
    ReportExecutionLog,
    ReportRecipients,
    ReportRecipientType,
    ReportSchedule,
    ReportScheduleType,
    ReportScheduleValidatorType,
    ReportState,
)
from superset.reports.notifications.base import NotificationContent
from superset.reports.notifications.exceptions import (
    NotificationError,
    NotificationParamException,
)
from superset.subjects.utils import (
    get_or_create_group_subject,
    get_or_create_role_subject,
    get_or_create_user_subject,
)
from superset.tasks.types import ExecutorType
from superset.tasks.utils import get_executor, naive_utcnow
from superset.utils import json
from superset.utils.core import override_user
from superset.utils.database import get_example_database
from superset.utils.report_execution import ReportExecutionContext
from superset.utils.webdriver import PlaywrightTimeout
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)
from tests.integration_tests.fixtures.tabbed_dashboard import (
    tabbed_dashboard,  # noqa: F401
)
from tests.integration_tests.fixtures.world_bank_dashboard import (
    load_world_bank_dashboard_with_slices_module_scope,  # noqa: F401
    load_world_bank_data,  # noqa: F401
)
from tests.integration_tests.reports.utils import (
    _subjects_for_users,
    cleanup_report_schedule,
    create_report_notification,
    CSV_FILE,
    DEFAULT_OWNER_EMAIL,
    reset_key_values,
    SCREENSHOT_FILE,
    TEST_ID,
    XLSX_FILE,
)
from tests.integration_tests.test_app import app

pytestmark = pytest.mark.usefixtures(
    "load_world_bank_dashboard_with_slices_module_scope"
)


def _configure_v2_upload_client(client: Mock) -> Mock:
    """Configure a Slack SDK-shaped three-phase file upload mock."""
    client.timeout = 30
    client.proxy = None
    client.ssl = None
    client.files_getUploadURLExternal.return_value = {
        "file_id": "F1",
        "upload_url": "https://files.slack.com/upload/F1",
    }
    client.files_completeUploadExternal.return_value = {"files": [{"id": "F1"}]}
    return client


@pytest.fixture(autouse=True)
def slack_raw_upload_mock(mocker):
    """Keep report integration tests off Slack's issued upload URL."""
    return mocker.patch(
        "superset.reports.notifications.slackv2._upload_file_data",
        return_value=(200, "ok"),
    )


def get_target_from_report_schedule(report_schedule: ReportSchedule) -> list[str]:
    return [
        json.loads(recipient.recipient_config_json)["target"]
        for recipient in report_schedule.recipients
    ]


def get_cctarget_from_report_schedule(report_schedule: ReportSchedule) -> list[str]:
    return [
        json.loads(recipient.recipient_config_json).get("ccTarget", "")
        for recipient in report_schedule.recipients
    ]


def get_bcctarget_from_report_schedule(report_schedule: ReportSchedule) -> list[str]:
    return [
        json.loads(recipient.recipient_config_json).get("bccTarget", "")
        for recipient in report_schedule.recipients
    ]


def get_error_logs_query(report_schedule: ReportSchedule) -> BaseQuery:
    return (
        db.session.query(ReportExecutionLog)
        .filter(
            ReportExecutionLog.report_schedule == report_schedule,
            ReportExecutionLog.state == ReportState.ERROR,
        )
        .order_by(ReportExecutionLog.end_dttm.desc())
    )


def get_notification_error_sent_count(report_schedule: ReportSchedule) -> int:
    logs = get_error_logs_query(report_schedule).all()
    notification_sent_logs = [
        log.error_message
        for log in logs
        if log.error_message == "Notification sent with error"
    ]
    return len(notification_sent_logs)


def assert_log(state: str, error_message: Optional[str] = None):
    db.session.commit()
    logs = db.session.query(ReportExecutionLog).all()

    if state == ReportState.WORKING:
        # A refused invocation gets its own terminal ERROR audit row while the
        # active owner's seeded row and schedule remain WORKING.
        assert len(logs) == 2
    elif state == ReportState.ERROR:
        # On error we also send a notification, which is recorded as a separate
        # error-notification marker row.
        assert len(logs) == 2
    else:
        # A single execution yields a single log row: the terminal result replaces
        # the WORKING "trigger" row rather than adding a second row (issue #29857).
        assert len(logs) == 1
    log_states = [log.state for log in logs]
    assert state in log_states
    # Previously a standalone WORKING "trigger" row always contributed a ``None``
    # error_message, so the default ``None`` match was trivially satisfied and never
    # verified the terminal row. With the result now written onto that single row,
    # only assert an explicitly expected message.
    if error_message is not None:
        assert error_message in [log.error_message for log in logs]

    for log in logs:
        if log.state == ReportState.WORKING:
            assert log.value is None
            assert log.value_row_json is None


def assert_refused_execution_history(report_schedule: ReportSchedule) -> None:
    """Assert a refusal is terminal without adding another active WORKING row."""

    logs = (
        db.session.query(ReportExecutionLog)
        .filter(ReportExecutionLog.report_schedule == report_schedule)
        .all()
    )
    active_logs = [
        log
        for log in logs
        if log.state == ReportState.WORKING and log.error_message is None
    ]
    refused_logs = [
        log
        for log in logs
        if log.state == ReportState.ERROR
        and log.error_message == str(ReportSchedulePreviousWorkingError())
    ]
    assert len(active_logs) == 1
    assert len(refused_logs) == 1
    refused_log = refused_logs[0]
    assert refused_log.start_dttm is not None
    assert refused_log.end_dttm is not None
    assert refused_log.end_dttm >= refused_log.start_dttm


@contextmanager
def create_test_table_context(database: Database):
    with database.get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(
                text("""
                CREATE TABLE IF NOT EXISTS test_table AS
                SELECT 1 as first, 2 as second
                """)
            )
            conn.execute(text("INSERT INTO test_table (first, second) VALUES (1, 2)"))
            conn.execute(text("INSERT INTO test_table (first, second) VALUES (3, 4)"))

    yield db.session
    with database.get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE test_table"))


@pytest.fixture
def create_report_email_chart():
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com", chart=chart
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_chart_with_cc_and_bcc():
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        ccTarget="cc@email.com",
        bccTarget="bcc@email.com",
        chart=chart,
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_chart_alpha_owner(get_user):
    alpha = get_user("alpha")
    editors = _subjects_for_users([alpha])
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com", chart=chart, editors=editors
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_chart_force_screenshot():
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com", chart=chart, force_screenshot=True
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_chart_with_csv():
    chart = db.session.query(Slice).first()
    chart.query_context = '{"mock": "query_context"}'
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        report_format=ReportDataFormat.CSV,
    )
    yield report_schedule
    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_chart_with_xlsx() -> Iterator[ReportSchedule]:
    """Email report schedule on a chart with the XLSX (Excel) attachment format."""
    chart = db.session.query(Slice).first()
    chart.query_context = '{"mock": "query_context"}'
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        report_format=ReportDataFormat.XLSX,
    )
    yield report_schedule
    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_chart_with_text():
    chart = db.session.query(Slice).first()
    chart.query_context = '{"mock": "query_context"}'
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        report_format=ReportDataFormat.TEXT,
    )
    yield report_schedule
    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_chart_with_csv_no_query_context():
    chart = db.session.query(Slice).first()
    chart.query_context = None
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        report_format=ReportDataFormat.CSV,
        name="report_csv_no_query_context",
    )
    yield report_schedule
    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_csv_no_query_context_executor_not_chart_editor(get_user):
    """A CSV report on a chart with no stored query context, whose executor
    edits the report but is deliberately not an editor of the chart."""
    alpha = get_user("alpha")
    admin = get_user("admin")
    chart = db.session.query(Slice).first()
    original_query_context = chart.query_context
    original_editors = list(chart.editors)
    chart.query_context = None
    # Only admin may edit the chart, so the report's executor is not a chart editor.
    chart.editors = _subjects_for_users([admin])
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        report_format=ReportDataFormat.CSV,
        name="report_csv_no_query_context_executor_not_chart_editor",
        editors=_subjects_for_users([alpha]),
    )
    yield report_schedule

    # Shared chart row: restore what this fixture changed (cleanup commits).
    chart.query_context = original_query_context
    chart.editors = original_editors
    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_dashboard():
    dashboard = db.session.query(Dashboard).first()
    report_schedule = create_report_notification(
        email_target="target@email.com", dashboard=dashboard
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_email_dashboard_force_screenshot():
    dashboard = db.session.query(Dashboard).first()
    report_schedule = create_report_notification(
        email_target="target@email.com", dashboard=dashboard, force_screenshot=True
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_slack_chart():
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        slack_channel="slack_channel", chart=chart
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_slack_chartv2():
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        slack_channel="slack_channel_id",
        chart=chart,
        name="report_slack_chartv2",
        use_slack_v2=True,
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_slack_chart_with_csv():
    chart = db.session.query(Slice).first()
    chart.query_context = '{"mock": "query_context"}'
    report_schedule = create_report_notification(
        slack_channel="slack_channel",
        chart=chart,
        report_format=ReportDataFormat.CSV,
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_slack_chart_with_xlsx() -> Iterator[ReportSchedule]:
    """Slack report schedule on a chart with the XLSX (Excel) attachment format."""
    chart = db.session.query(Slice).first()
    chart.query_context = '{"mock": "query_context"}'
    report_schedule = create_report_notification(
        slack_channel="slack_channel",
        chart=chart,
        report_format=ReportDataFormat.XLSX,
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_slack_chart_with_text():
    chart = db.session.query(Slice).first()
    chart.query_context = '{"mock": "query_context"}'
    report_schedule = create_report_notification(
        slack_channel="slack_channel",
        chart=chart,
        report_format=ReportDataFormat.TEXT,
    )
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_report_slack_chart_working():
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        slack_channel="slack_channel", chart=chart
    )
    report_schedule.last_state = ReportState.WORKING
    report_schedule.last_eval_dttm = datetime(2020, 1, 1, 0, 0)
    report_schedule.last_value = None
    report_schedule.last_value_row_json = None
    db.session.commit()
    log = ReportExecutionLog(
        scheduled_dttm=report_schedule.last_eval_dttm,
        start_dttm=report_schedule.last_eval_dttm,
        end_dttm=report_schedule.last_eval_dttm,
        value=report_schedule.last_value,
        value_row_json=report_schedule.last_value_row_json,
        state=ReportState.WORKING,
        report_schedule=report_schedule,
        uuid=uuid4(),
    )
    db.session.add(log)
    db.session.commit()

    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture
def create_alert_slack_chart_success():
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        slack_channel="slack_channel",
        chart=chart,
        report_type=ReportScheduleType.ALERT,
    )
    report_schedule.last_state = ReportState.SUCCESS
    report_schedule.last_eval_dttm = datetime(2020, 1, 1, 0, 0)

    log = ReportExecutionLog(
        report_schedule=report_schedule,
        state=ReportState.SUCCESS,
        start_dttm=report_schedule.last_eval_dttm,
        end_dttm=report_schedule.last_eval_dttm,
        scheduled_dttm=report_schedule.last_eval_dttm,
    )
    db.session.add(log)
    db.session.commit()
    yield report_schedule

    cleanup_report_schedule(report_schedule)


@pytest.fixture(
    params=[
        "alert1",
    ]
)
def create_alert_slack_chart_grace(request):
    param_config = {
        "alert1": {
            "sql": "SELECT count(*) from test_table",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<", "threshold": 10}',
        },
    }
    chart = db.session.query(Slice).first()
    example_database = get_example_database()
    with create_test_table_context(example_database):
        report_schedule = create_report_notification(
            slack_channel="slack_channel",
            chart=chart,
            report_type=ReportScheduleType.ALERT,
            database=example_database,
            sql=param_config[request.param]["sql"],
            validator_type=param_config[request.param]["validator_type"],
            validator_config_json=param_config[request.param]["validator_config_json"],
        )
        report_schedule.last_state = ReportState.GRACE
        report_schedule.last_eval_dttm = datetime(2020, 1, 1, 0, 0)

        log = ReportExecutionLog(
            report_schedule=report_schedule,
            state=ReportState.SUCCESS,
            start_dttm=report_schedule.last_eval_dttm,
            end_dttm=report_schedule.last_eval_dttm,
            scheduled_dttm=report_schedule.last_eval_dttm,
        )
        db.session.add(log)
        db.session.commit()
        yield report_schedule

        cleanup_report_schedule(report_schedule)


@pytest.fixture(
    params=[
        "alert1",
        "alert2",
        "alert3",
        "alert4",
        "alert5",
        "alert6",
        "alert7",
        "alert8",
    ]
)
def create_alert_email_chart(request):
    param_config = {
        "alert1": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": ">", "threshold": 9}',
        },
        "alert2": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": ">=", "threshold": 10}',
        },
        "alert3": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<", "threshold": 11}',
        },
        "alert4": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<=", "threshold": 10}',
        },
        "alert5": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "!=", "threshold": 11}',
        },
        "alert6": {
            "sql": "SELECT 'something' as metric",
            "validator_type": ReportScheduleValidatorType.NOT_NULL,
            "validator_config_json": "{}",
        },
        "alert7": {
            "sql": "SELECT {{ 5 + 5 }} as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "!=", "threshold": 11}',
        },
        "alert8": {
            "sql": "SELECT 55 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": ">", "threshold": 54.999}',
        },
    }
    chart = db.session.query(Slice).first()
    example_database = get_example_database()
    with create_test_table_context(example_database):
        report_schedule = create_report_notification(
            email_target="target@email.com",
            chart=chart,
            report_type=ReportScheduleType.ALERT,
            database=example_database,
            sql=param_config[request.param]["sql"],
            validator_type=param_config[request.param]["validator_type"],
            validator_config_json=param_config[request.param]["validator_config_json"],
            force_screenshot=True,
        )
        yield report_schedule

        cleanup_report_schedule(report_schedule)


@pytest.fixture(
    params=[
        "alert1",
        "alert2",
        "alert3",
        "alert4",
        "alert5",
        "alert6",
        "alert7",
        "alert8",
        "alert9",
    ]
)
def create_no_alert_email_chart(request):
    param_config = {
        "alert1": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<", "threshold": 10}',
        },
        "alert2": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": ">=", "threshold": 11}',
        },
        "alert3": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<", "threshold": 10}',
        },
        "alert4": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<=", "threshold": 9}',
        },
        "alert5": {
            "sql": "SELECT 10 as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "!=", "threshold": 10}',
        },
        "alert6": {
            "sql": "SELECT first from test_table where 1=0",
            "validator_type": ReportScheduleValidatorType.NOT_NULL,
            "validator_config_json": "{}",
        },
        "alert7": {
            "sql": "SELECT first from test_table where 1=0",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": ">", "threshold": 0}',
        },
        "alert8": {
            "sql": "SELECT Null as metric",
            "validator_type": ReportScheduleValidatorType.NOT_NULL,
            "validator_config_json": "{}",
        },
        "alert9": {
            "sql": "SELECT Null as metric",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": ">", "threshold": 0}',
        },
    }
    chart = db.session.query(Slice).first()
    example_database = get_example_database()
    with create_test_table_context(example_database):
        report_schedule = create_report_notification(
            email_target="target@email.com",
            chart=chart,
            report_type=ReportScheduleType.ALERT,
            database=example_database,
            sql=param_config[request.param]["sql"],
            validator_type=param_config[request.param]["validator_type"],
            validator_config_json=param_config[request.param]["validator_config_json"],
        )
        yield report_schedule

        cleanup_report_schedule(report_schedule)


@pytest.fixture(params=["alert1", "alert2"])
def create_mul_alert_email_chart(request):
    param_config = {
        "alert1": {
            "sql": "SELECT first, second from test_table",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<", "threshold": 10}',
        },
        "alert2": {
            "sql": "SELECT first from test_table",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<", "threshold": 10}',
        },
    }
    chart = db.session.query(Slice).first()
    example_database = get_example_database()
    with create_test_table_context(example_database):
        report_schedule = create_report_notification(
            email_target="target@email.com",
            chart=chart,
            report_type=ReportScheduleType.ALERT,
            database=example_database,
            sql=param_config[request.param]["sql"],
            validator_type=param_config[request.param]["validator_type"],
            validator_config_json=param_config[request.param]["validator_config_json"],
        )
        yield report_schedule

        cleanup_report_schedule(report_schedule)


@pytest.fixture(params=["alert1", "alert2"])
def create_invalid_sql_alert_email_chart(request, app_context: AppContext):
    param_config = {
        "alert1": {
            "sql": "SELECT 'string' ",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<", "threshold": 10}',
        },
        "alert2": {
            "sql": "SELECT first from foo_table",
            "validator_type": ReportScheduleValidatorType.OPERATOR,
            "validator_config_json": '{"op": "<", "threshold": 10}',
        },
    }
    chart = db.session.query(Slice).first()
    example_database = get_example_database()
    with create_test_table_context(example_database):
        report_schedule = create_report_notification(
            email_target="target@email.com",
            chart=chart,
            report_type=ReportScheduleType.ALERT,
            database=example_database,
            sql=param_config[request.param]["sql"],
            validator_type=param_config[request.param]["validator_type"],
            validator_config_json=param_config[request.param]["validator_config_json"],
            grace_period=60 * 60,
        )
        yield report_schedule

        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices",
    "create_report_email_chart_with_cc_and_bcc",
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_email_chart_report_schedule_with_cc_bcc(
    screenshot_mock,
    email_mock,
    create_report_email_chart_with_cc_and_bcc,
):
    """
    ExecuteReport Command: Test chart email report schedule with screenshot and email cc, bcc options
    """  # noqa: E501
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart_with_cc_and_bcc.id, naive_utcnow()
        ).run()

        notification_targets = get_target_from_report_schedule(
            create_report_email_chart_with_cc_and_bcc
        )

        notification_cctargets = get_cctarget_from_report_schedule(
            create_report_email_chart_with_cc_and_bcc
        )

        notification_bcctargets = get_bcctarget_from_report_schedule(
            create_report_email_chart_with_cc_and_bcc
        )

        # assert that the link sent is correct
        assert (
            '<a href="http://0.0.0.0:8080/explore/?form_data=%7B%22slice_id%22:+'
            f"{create_report_email_chart_with_cc_and_bcc.chart.id}"
            '%7D&force=false">Explore in Superset</a>' in email_mock.call_args[0][2]
        )
        # Assert the email smtp address
        if notification_targets:
            assert email_mock.call_args[0][0] == notification_targets[0]

        # Assert the cc recipients if provided
        if notification_cctargets:
            expected_cc_targets = [target.strip() for target in notification_cctargets]
            assert (
                email_mock.call_args[1].get("cc", "").split(",") == expected_cc_targets
            )

        if notification_bcctargets:
            expected_bcc_targets = [
                target.strip() for target in notification_bcctargets
            ]
            assert (
                email_mock.call_args[1].get("bcc", "").split(",")
                == expected_bcc_targets
            )

        # Assert the email inline screenshot
        smtp_images = email_mock.call_args[1]["images"]
        assert smtp_images[list(smtp_images.keys())[0]] == SCREENSHOT_FILE
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_email_chart_report_schedule(
    screenshot_mock,
    email_mock,
    create_report_email_chart,
):
    """
    ExecuteReport Command: Test chart email report schedule with screenshot
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart.id, naive_utcnow()
        ).run()

        notification_targets = get_target_from_report_schedule(
            create_report_email_chart
        )
        # assert that the link sent is correct
        assert (
            '<a href="http://0.0.0.0:8080/explore/?form_data=%7B%22slice_id%22:+'
            f"{create_report_email_chart.chart.id}"
            '%7D&force=false">Explore in Superset</a>' in email_mock.call_args[0][2]
        )
        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the email inline screenshot
        smtp_images = email_mock.call_args[1]["images"]
        assert smtp_images[list(smtp_images.keys())[0]] == SCREENSHOT_FILE
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_email_chart_report_schedule_single_log_per_execution(
    screenshot_mock,
    email_mock,
    create_report_email_chart,
):
    """
    ExecuteReport Command: a single execution should produce a single log row.

    Regression for #29857: the Alerts & Reports execution log shows duplicated
    entries for a single execution. Each execution transitions through the
    WORKING state and then a terminal state (SUCCESS/ERROR), and every
    transition writes a ReportExecutionLog row sharing the same execution
    ``uuid``. As a result one execution surfaces as two rows in the log view
    (the "trigger" row and the "result" row). This test asserts that one
    execution -- identified by its execution uuid -- yields exactly one log row.
    """
    screenshot_mock.return_value = SCREENSHOT_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart.id, naive_utcnow()
        ).run()

        db.session.commit()
        logs = (
            db.session.query(ReportExecutionLog)
            .filter(ReportExecutionLog.uuid == UUID(TEST_ID))
            .all()
        )
        # A single execution (one uuid) must map to a single log entry, not one
        # row per intermediate state transition.
        assert len(logs) == 1


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart_alpha_owner"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_email_chart_report_schedule_alpha_owner(
    screenshot_mock,
    email_mock,
    create_report_email_chart_alpha_owner,
):
    """
    ExecuteReport Command: Test chart email report schedule with screenshot
    executed as the chart editor
    """
    config_key = "ALERT_REPORTS_EXECUTORS"
    original_config_value = app.config[config_key]
    app.config[config_key] = [ExecutorType.EDITOR]

    # setup screenshot mock
    username = ""

    def _screenshot_side_effect(
        user: User,
        log_context: Optional[str] = None,
        report_execution_context: ReportExecutionContext | None = None,
    ) -> Optional[bytes]:
        nonlocal username
        username = user.username

        return SCREENSHOT_FILE

    screenshot_mock.side_effect = _screenshot_side_effect

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            create_report_email_chart_alpha_owner.id,
            naive_utcnow(),
        ).run()

        notification_targets = get_target_from_report_schedule(
            create_report_email_chart_alpha_owner
        )
        # assert that the screenshot is executed as the chart owner
        assert username == "alpha"

        # assert that the link sent is correct
        assert (
            '<a href="http://0.0.0.0:8080/explore/?form_data=%7B%22slice_id%22:+'
            f"{create_report_email_chart_alpha_owner.chart.id}"
            '%7D&force=false">Explore in Superset</a>' in email_mock.call_args[0][2]
        )
        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the email inline screenshot
        smtp_images = email_mock.call_args[1]["images"]
        assert smtp_images[list(smtp_images.keys())[0]] == SCREENSHOT_FILE
        assert_log(ReportState.SUCCESS)

    app.config[config_key] = original_config_value


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices",
    "create_report_email_chart_force_screenshot",
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_email_chart_report_schedule_force_screenshot(
    screenshot_mock,
    email_mock,
    create_report_email_chart_force_screenshot,
):
    """
    ExecuteReport Command: Test chart email report schedule with screenshot

    In this test ``force_screenshot`` is true, and the screenshot URL should
    reflect that.
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            create_report_email_chart_force_screenshot.id,
            naive_utcnow(),
        ).run()

        notification_targets = get_target_from_report_schedule(
            create_report_email_chart_force_screenshot
        )
        # assert that the link sent is correct
        assert (
            '<a href="http://0.0.0.0:8080/explore/?form_data=%7B%22slice_id%22:+'
            f"{create_report_email_chart_force_screenshot.chart.id}"
            '%7D&force=true">Explore in Superset</a>' in email_mock.call_args[0][2]
        )
        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the email inline screenshot
        smtp_images = email_mock.call_args[1]["images"]
        assert smtp_images[list(smtp_images.keys())[0]] == SCREENSHOT_FILE
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_alert_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_email_chart_alert_schedule(
    screenshot_mock,
    email_mock,
    create_alert_email_chart,
):
    """
    ExecuteReport Command: Test chart email alert schedule with screenshot
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_alert_email_chart.id, naive_utcnow()
        ).run()

        notification_targets = get_target_from_report_schedule(create_alert_email_chart)
        # assert that the link sent is correct
        assert (
            '<a href="http://0.0.0.0:8080/explore/?form_data=%7B%22slice_id%22:+'
            f"{create_alert_email_chart.chart.id}"
            '%7D&force=true">Explore in Superset</a>' in email_mock.call_args[0][2]
        )
        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the email inline screenshot
        smtp_images = email_mock.call_args[1]["images"]
        assert smtp_images[list(smtp_images.keys())[0]] == SCREENSHOT_FILE
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_email_chart_report_dry_run(
    screenshot_mock,
    email_mock,
    create_report_email_chart,
):
    """
    ExecuteReport Command: Test chart email report schedule dry run
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = True
    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart.id, naive_utcnow()
        ).run()

        email_mock.assert_not_called()
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices",
    "create_report_email_chart_with_csv",
)
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.csv.get_chart_csv_data")
def test_email_chart_report_schedule_with_csv(
    csv_mock,
    email_mock,
    mock_open,
    mock_urlopen,
    create_report_email_chart_with_csv,
):
    """
    ExecuteReport Command: Test chart email report schedule with CSV
    """
    # setup csv mock
    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.return_value = 200
    response.read.return_value = CSV_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart_with_csv.id, naive_utcnow()
        ).run()

        notification_targets = get_target_from_report_schedule(
            create_report_email_chart_with_csv
        )
        # assert that the link sent is correct
        assert (
            '<a href="http://0.0.0.0:8080/explore/?form_data=%7B%22slice_id%22:+'
            f"{create_report_email_chart_with_csv.chart.id}%7D&"
            'force=false">Explore in Superset</a>' in email_mock.call_args[0][2]
        )
        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the email csv file
        smtp_images = email_mock.call_args[1]["data"]
        assert smtp_images[list(smtp_images.keys())[0]] == CSV_FILE
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices",
    "create_report_email_chart_with_xlsx",
)
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.csv.get_chart_csv_data")
def test_email_chart_report_schedule_with_xlsx(
    xlsx_mock: Mock,
    email_mock: Mock,
    mock_open: Mock,
    mock_urlopen: Mock,
    create_report_email_chart_with_xlsx: ReportSchedule,
) -> None:
    """
    ExecuteReport Command: Test chart email report schedule with Excel
    """
    # setup xlsx mock
    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.return_value = 200
    response.read.return_value = XLSX_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart_with_xlsx.id, naive_utcnow()
        ).run()

        notification_targets = get_target_from_report_schedule(
            create_report_email_chart_with_xlsx
        )
        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the Excel attachment is sent with an .xlsx filename
        attachments = email_mock.call_args[1]["data"]
        attachment_name = list(attachments.keys())[0]
        assert attachment_name.endswith(".xlsx")
        assert attachments[attachment_name] == XLSX_FILE
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices",
    "create_report_email_chart_with_csv_no_query_context",
)
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.csv.get_chart_csv_data")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_email_chart_report_schedule_with_csv_no_query_context(
    screenshot_mock,
    csv_mock,
    email_mock,
    mock_open,
    mock_urlopen,
    create_report_email_chart_with_csv_no_query_context,
):
    """
    ExecuteReport Command: Test chart email report schedule with CSV (no query context)
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    # setup csv mock
    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.return_value = 200
    response.read.return_value = CSV_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            create_report_email_chart_with_csv_no_query_context.id,
            naive_utcnow(),
        ).run()

        # verify that when query context is null we request a screenshot
        screenshot_mock.assert_called_once()


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_csv_report_query_context_backfill_allows_non_chart_editor_executor(
    create_report_csv_no_query_context_executor_not_chart_editor,
):
    """
    A report executor that is not a chart editor can still backfill the chart's
    stored query context, which the CSV path depends on.

    Driven directly rather than through ``AsyncExecuteReportScheduleCommand``:
    the full report path mocks out the screenshot, which is the only thing that
    issues the query-context-only ``PUT``, so it would pass either way.
    """
    report_schedule = create_report_csv_no_query_context_executor_not_chart_editor
    chart = report_schedule.chart

    # The executor ALERT_REPORTS_EXECUTORS resolves to for this report.
    _, username = get_executor(executors=[ExecutorType.EDITOR], model=report_schedule)
    assert username == "alpha"

    query_context = json.dumps({"mock": "query_context"})
    with override_user(security_manager.find_user(username)):
        # The executor is not an editor of the chart, which is what makes this
        # the regression-prone case.
        assert not security_manager.is_editor(chart)
        UpdateChartCommand(
            chart.id,
            {"query_context_generation": True, "query_context": query_context},
        ).run()

    db.session.refresh(chart)
    assert chart.query_context == query_context


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices",
    "create_report_email_chart_with_text",
)
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.csv.get_chart_dataframe")
def test_email_chart_report_schedule_with_text(
    dataframe_mock,
    email_mock,
    mock_open,
    mock_urlopen,
    create_report_email_chart_with_text,
):
    """
    ExecuteReport Command: Test chart email report schedule with text
    """
    # setup dataframe mock
    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.return_value = 200

    # test without date type.
    response.read.return_value = json.dumps(
        {
            "result": [
                {
                    "data": {
                        "t1": {0: "c11", 1: "c21"},
                        "t2": {0: "c12", 1: "c22"},
                        "t3__sum": {0: "c13", 1: "c23"},
                    },
                    "colnames": [("t1",), ("t2",), ("t3__sum",)],
                    "indexnames": [(0,), (1,)],
                    "coltypes": [1, 1],
                },
            ],
        }
    ).encode("utf-8")

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart_with_text.id, naive_utcnow()
        ).run()

        # assert that the data is embedded correctly
        table_html = """<table border="1" class="dataframe">
  <thead>
    <tr>
      <th></th>
      <th>t1</th>
      <th>t2</th>
      <th>t3__sum</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <th>0</th>
      <td>c11</td>
      <td>c12</td>
      <td>c13</td>
    </tr>
    <tr>
      <th>1</th>
      <td>c21</td>
      <td>c22</td>
      <td>c23</td>
    </tr>
  </tbody>
</table>"""
        assert table_html in email_mock.call_args[0][2]

        assert_log(ReportState.SUCCESS)

    # Redelivering the completed window must not send a second email.
    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            str(uuid4()), create_report_email_chart_with_text.id, naive_utcnow()
        ).run()
        email_mock.assert_called_once()
        assert_log(ReportState.SUCCESS)

    # Test date columns in a new scheduled window.
    dt = datetime(2022, 1, 1).replace(tzinfo=timezone.utc)
    ts = datetime.timestamp(dt) * 1000
    response.read.return_value = json.dumps(
        {
            "result": [
                {
                    "data": {
                        "t1": {0: "c11", 1: "c21"},
                        "t2__date": {0: ts, 1: ts},
                        "t3__sum": {0: "c13", 1: "c23"},
                    },
                    "colnames": [("t1",), ("t2__date",), ("t3__sum",)],
                    "indexnames": [(0,), (1,)],
                    "coltypes": [1, 2],
                },
            ],
        }
    ).encode("utf-8")

    with freeze_time("2020-01-01T00:01:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart_with_text.id, naive_utcnow()
        ).run()

        # assert that the data is embedded correctly
        table_html = """<table border="1" class="dataframe">
  <thead>
    <tr>
      <th></th>
      <th>t1</th>
      <th>t2__date</th>
      <th>t3__sum</th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <th>0</th>
      <td>c11</td>
      <td>2022-01-01</td>
      <td>c13</td>
    </tr>
    <tr>
      <th>1</th>
      <td>c21</td>
      <td>2022-01-01</td>
      <td>c23</td>
    </tr>
  </tbody>
</table>"""

        assert table_html in email_mock.call_args[0][2]


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_dashboard"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.DashboardScreenshot.get_screenshot")
def test_email_dashboard_report_schedule(
    screenshot_mock, email_mock, create_report_email_dashboard
):
    """
    ExecuteReport Command: Test dashboard email report schedule
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        with patch(
            "superset.extensions.stats_logger_manager.instance.gauge"
        ) as statsd_mock:
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_report_email_dashboard.id, naive_utcnow()
            ).run()

            notification_targets = get_target_from_report_schedule(
                create_report_email_dashboard
            )
            # Assert the email smtp address
            assert email_mock.call_args[0][0] == notification_targets[0]
            # Assert the email inline screenshot
            smtp_images = email_mock.call_args[1]["images"]
            assert smtp_images[list(smtp_images.keys())[0]] == SCREENSHOT_FILE
            assert_log(ReportState.SUCCESS)
            statsd_mock.assert_called_once_with("reports.email.send.ok", 1)


@patch("superset.utils.screenshots.DashboardScreenshot.get_screenshot")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags", ALERT_REPORT_TABS=True
)
def test_email_dashboard_report_schedule_with_tab_anchor(
    _email_mock,  # noqa: PT019
    _screenshot_mock,  # noqa: PT019
    tabbed_dashboard,  # noqa: F811
):
    """
    ExecuteReport Command: Test dashboard email report schedule with tab metadata
    """
    _screenshot_mock.return_value = SCREENSHOT_FILE
    with freeze_time("2020-01-01T00:00:00Z"):
        with patch(
            "superset.extensions.stats_logger_manager.instance.gauge"
        ) as statsd_mock:
            # The anchor below only exists on the tabbed dashboard fixture, so
            # take it by name: an unordered positional lookup returns whichever
            # dashboard the test database happens to hold second.
            report_schedule = create_report_notification(
                email_target="target@email.com",
                dashboard=tabbed_dashboard,
                extra={
                    "dashboard": {
                        "anchor": "TAB-L2AB",
                        "activeTabs": None,
                        "dataMask": None,
                        "urlParams": [["native_filters", "()"]],
                    }
                },
            )
            try:
                AsyncExecuteReportScheduleCommand(
                    TEST_ID, report_schedule.id, naive_utcnow()
                ).run()

                assert_log(ReportState.SUCCESS)
                statsd_mock.assert_called_once_with("reports.email.send.ok", 1)

                pl = (
                    db.session.query(KeyValueEntry)
                    .order_by(KeyValueEntry.id.desc())
                    .first()
                )

                value = json.loads(pl.value)
                # test that report schedule extra json matches permalink state
                assert report_schedule.extra["dashboard"] == value["state"]
            finally:
                # A failed assert must still clean up, or the leaked schedule
                # breaks the name-uniqueness of every later test in this file.
                cleanup_report_schedule(report_schedule)
                reset_key_values()


@pytest.mark.parametrize(
    "dashboard_state",
    [
        # Builds a tab permalink before the execution is claimed.
        {
            "anchor": "TAB-L2AB",
            "activeTabs": None,
            "dataMask": None,
            "urlParams": [["native_filters", "()"]],
        },
        # Plain dashboard URL, which the executor would load as a 404 page.
        None,
    ],
)
@patch("superset.utils.screenshots.DashboardScreenshot.get_screenshot")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    ALERT_REPORT_TABS=True,
    ALERT_REPORT_DYNAMIC_EXECUTOR=False,
)
def test_dashboard_report_executor_without_access_is_logged(
    email_mock,
    screenshot_mock,
    dashboard_state,
    tabbed_dashboard,  # noqa: F811
):
    """
    ExecuteReport Command: an executor that cannot access the dashboard must
    be logged, move the schedule to ERROR and notify its editors, carrying the
    executor and the security manager's specific reason, whether or not the
    report renders a stateful permalink.
    """
    from flask import g

    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetSecurityException
    from superset.tasks.types import FixedExecutor

    specific_reason = "Dashboard is in a folder the executor cannot read."
    original_raise_for_access = security_manager.raise_for_access

    def raise_for_access(**kwargs: object) -> None:
        user = getattr(g, "user", None)
        if (
            kwargs.get("dashboard") is not None
            and getattr(user, "username", None) == "gamma"
        ):
            raise SupersetSecurityException(
                SupersetError(
                    error_type=SupersetErrorType.DASHBOARD_SECURITY_ACCESS_ERROR,
                    message=specific_reason,
                    level=ErrorLevel.WARNING,
                )
            )
        return original_raise_for_access(**kwargs)

    # The parametrized anchor only exists on the tabbed dashboard fixture, so
    # take it by name rather than by an unordered positional lookup.
    report_schedule = create_report_notification(
        email_target="target@email.com",
        dashboard=tabbed_dashboard,
        extra={"dashboard": dashboard_state} if dashboard_state else None,
    )
    try:
        with (
            freeze_time("2020-01-01T00:00:00Z"),
            patch.dict(
                app.config, {"ALERT_REPORTS_EXECUTORS": [FixedExecutor("gamma")]}
            ),
            patch.object(security_manager, "raise_for_access", raise_for_access),
        ):
            with pytest.raises(ReportScheduleExecutorAccessDeniedError):
                AsyncExecuteReportScheduleCommand(
                    TEST_ID, report_schedule.id, naive_utcnow()
                ).run()

        screenshot_mock.assert_not_called()
        db.session.refresh(report_schedule)
        assert report_schedule.last_state == ReportState.ERROR
        error_log = next(
            log
            for log in get_error_logs_query(report_schedule)
            if log.error_message != REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER
        )
        assert '"gamma"' in error_log.error_message
        assert specific_reason in error_log.error_message
        # The editors' failure notification is still delivered.
        email_mock.assert_called_once()
        assert specific_reason in email_mock.call_args[0][2]
    finally:
        cleanup_report_schedule(report_schedule)
        reset_key_values()


@patch("superset.utils.screenshots.DashboardScreenshot.get_screenshot")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags", ALERT_REPORT_TABS=False
)
def test_email_dashboard_report_schedule_disabled_tabs(
    _email_mock,  # noqa: PT019
    _screenshot_mock,  # noqa: PT019
    tabbed_dashboard,  # noqa: F811
):
    """
    ExecuteReport Command: Test dashboard email report schedule with tab metadata
    """
    _screenshot_mock.return_value = SCREENSHOT_FILE
    with freeze_time("2020-01-01T00:00:00Z"):
        with patch(
            "superset.extensions.stats_logger_manager.instance.gauge"
        ) as statsd_mock:
            # The anchor below only exists on the tabbed dashboard fixture, so
            # take it by name: an unordered positional lookup returns whichever
            # dashboard the test database happens to hold second.
            report_schedule = create_report_notification(
                email_target="target@email.com",
                dashboard=tabbed_dashboard,
                extra={
                    "dashboard": {
                        "anchor": "TAB-L2AB",
                        "activeTabs": None,
                        "dataMask": None,
                        "urlParams": [["native_filters", "()"]],
                    }
                },
            )
            try:
                AsyncExecuteReportScheduleCommand(
                    TEST_ID, report_schedule.id, naive_utcnow()
                ).run()

                assert_log(ReportState.SUCCESS)
                statsd_mock.assert_called_once_with("reports.email.send.ok", 1)

                permalinks = db.session.query(KeyValueEntry).all()

                # test that report schedule extra json matches permalink state
                assert len(permalinks) == 0
            finally:
                # A failed assert must still clean up, or the leaked schedule
                # breaks the name-uniqueness of every later test in this file.
                cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices",
    "create_report_email_dashboard_force_screenshot",
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.DashboardScreenshot.get_screenshot")
def test_email_dashboard_report_schedule_force_screenshot(
    screenshot_mock, email_mock, create_report_email_dashboard_force_screenshot
):
    """
    ExecuteReport Command: Test dashboard email report schedule
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            create_report_email_dashboard_force_screenshot.id,
            naive_utcnow(),
        ).run()

        notification_targets = get_target_from_report_schedule(
            create_report_email_dashboard_force_screenshot
        )

        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the email inline screenshot
        smtp_images = email_mock.call_args[1]["images"]
        assert smtp_images[list(smtp_images.keys())[0]] == SCREENSHOT_FILE
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures("create_report_slack_chart")
@patch(
    "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status"
)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=True)
@patch("superset.reports.notifications.slackv2.get_slack_client")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_slack_chart_report_schedule_converts_to_v2(
    screenshot_mock,
    slack_client_mock,
    slack_should_use_v2_api_mock,
    get_channels_with_search_mock,
    create_report_slack_chart,
    slack_raw_upload_mock,
):
    """
    ExecuteReport Command: Test chart slack report schedule
    while converting the recipients list to SlackV2.
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE
    slack_client = _configure_v2_upload_client(slack_client_mock.return_value)
    channel_id = "slack_channel_id"
    get_channels_with_search_mock.return_value = (
        [
            {
                "id": channel_id,
                "name": "slack_channel",
                "is_member": True,
                "is_private": False,
            },
        ],
        False,
    )

    with freeze_time("2020-01-01T00:00:00Z"):
        with patch(
            "superset.extensions.stats_logger_manager.instance.gauge"
        ) as statsd_mock:
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_report_slack_chart.id, naive_utcnow()
            ).run()

            assert (
                slack_client.files_completeUploadExternal.call_args[1]["channel_id"]
                == channel_id
            )
            assert slack_raw_upload_mock.call_args.kwargs["data"] == SCREENSHOT_FILE

            # Assert that the report recipients were updated
            assert create_report_slack_chart.recipients[
                0
            ].recipient_config_json == json.dumps({"target": channel_id})
            assert (
                create_report_slack_chart.recipients[0].type
                == ReportRecipientType.SLACKV2
            )

            assert_log(ReportState.SUCCESS)
            statsd_mock.assert_called_once_with("reports.slack.send.ok", 1)


@patch(
    "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status"
)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=True)
@patch("superset.reports.notifications.slackv2.get_slack_client")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_slack_chart_report_schedule_converts_to_v2_channel_with_hash(
    screenshot_mock,
    slack_client_mock,
    slack_should_use_v2_api_mock,
    get_channels_with_search_mock,
    slack_raw_upload_mock,
):
    """
    ExecuteReport Command: Test converting a Slack report to v2 when
    the channel name includes the leading hash (supported in v1).
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE
    slack_client = _configure_v2_upload_client(slack_client_mock.return_value)
    channel_id = "slack_channel_id"
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        slack_channel="#slack_channel", chart=chart
    )
    get_channels_with_search_mock.return_value = (
        [
            {
                "id": channel_id,
                "name": "slack_channel",
                "is_member": True,
                "is_private": False,
            },
        ],
        False,
    )

    with freeze_time("2020-01-01T00:00:00Z"):
        with patch(
            "superset.extensions.stats_logger_manager.instance.gauge"
        ) as statsd_mock:
            AsyncExecuteReportScheduleCommand(
                TEST_ID, report_schedule.id, naive_utcnow()
            ).run()

            assert (
                slack_client.files_completeUploadExternal.call_args[1]["channel_id"]
                == channel_id
            )
            assert slack_raw_upload_mock.call_args.kwargs["data"] == SCREENSHOT_FILE

            # Assert that the report recipients were updated
            assert report_schedule.recipients[0].recipient_config_json == json.dumps(
                {"target": channel_id}
            )
            assert report_schedule.recipients[0].type == ReportRecipientType.SLACKV2

            assert_log(ReportState.SUCCESS)
            statsd_mock.assert_called_once_with("reports.slack.send.ok", 1)

    cleanup_report_schedule(report_schedule)


@patch(
    "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status"
)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=True)
@patch("superset.reports.notifications.slackv2.get_slack_client")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_slack_chart_report_schedule_failed_v2_conversion_rejects_v1_file_upload(
    screenshot_mock,
    slack_client_mock,
    slack_should_use_v2_api_mock,
    get_channels_with_search_mock,
):
    """A failed Slack v2 conversion rejects unsupported Slack v1 file uploads."""
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE
    channel_id = "slack_channel_id"
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        slack_channel="#slack_channel,my_member_ID", chart=chart
    )
    get_channels_with_search_mock.return_value = (
        [
            {
                "id": channel_id,
                "name": "slack_channel",
                "is_member": True,
                "is_private": False,
            },
        ],
        False,
    )

    try:
        with (
            patch(
                "superset.extensions.stats_logger_manager.instance.gauge"
            ) as statsd_mock,
            pytest.raises(ReportScheduleClientErrorsException),
        ):
            AsyncExecuteReportScheduleCommand(
                TEST_ID, report_schedule.id, naive_utcnow()
            ).run()

        expected_message = (
            "Slack v1 file uploads are no longer supported because Slack retired "
            "`files.upload`. Enable `ALERT_REPORT_SLACK_V2` and grant the Slack bot "
            "both the `channels:read` and `groups:read` scopes so the recipient can "
            "be upgraded to Slack v2. Slack v2 upgrade failed: Failed to update "
            "slack recipients to v2: Could not find the following channels: "
            "my_member_ID"
        )
        assert_log(ReportState.ERROR, error_message=expected_message)

        # Keep the previous configuration for manual correction.
        assert report_schedule.recipients[0].recipient_config_json == json.dumps(
            {"target": "#slack_channel,my_member_ID"}
        )
        assert report_schedule.recipients[0].type == ReportRecipientType.SLACK
        slack_client_mock.assert_not_called()
        assert (
            statsd_mock.call_args_list.count(call("reports.slack.send.warning", 1)) == 1
        )
    finally:
        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures("create_report_slack_chartv2")
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=True)
@patch("superset.reports.notifications.slackv2.get_slack_client")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_slack_chart_report_schedule_v2(
    screenshot_mock,
    slack_client_mock,
    slack_should_use_v2_api_mock,
    create_report_slack_chartv2,
    slack_raw_upload_mock,
):
    """
    ExecuteReport Command: Test chart slack report schedule using Slack v2.
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE
    slack_client = _configure_v2_upload_client(slack_client_mock.return_value)

    with freeze_time("2020-01-01T00:00:00Z"):
        with patch(
            "superset.extensions.stats_logger_manager.instance.gauge"
        ) as statsd_mock:
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_report_slack_chartv2.id, naive_utcnow()
            ).run()

            assert (
                slack_client.files_completeUploadExternal.call_args[1]["channel_id"]
                == "slack_channel_id"
            )
            assert slack_raw_upload_mock.call_args.kwargs["data"] == SCREENSHOT_FILE

            assert_log(ReportState.SUCCESS)
            assert statsd_mock.call_args_list[0] == call("reports.slack.send.ok", 1)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_slack_chart"
)
@patch("superset.utils.slack.get_slack_client")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_slack_chart_report_schedule_with_errors(
    screenshot_mock,
    web_client_mock,
    create_report_slack_chart,
):
    """
    ExecuteReport Command: Test that all slack errors will
    properly log something
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    slack_errors = [
        BotUserAccessError(),
        SlackRequestError(),
        SlackClientConfigurationError(),
        SlackObjectFormationError(),
        SlackTokenRotationError(api_error="foo"),
        SlackClientNotConnectedError(),
        SlackClientError(),
        SlackApiError(message="foo", response="bar"),
    ]

    scheduled_dttm = naive_utcnow()
    for idx, er in enumerate(slack_errors):
        web_client_mock.side_effect = [SlackApiError(None, None), er]

        with pytest.raises(ReportScheduleClientErrorsException):
            AsyncExecuteReportScheduleCommand(
                str(uuid4()),
                create_report_slack_chart.id,
                scheduled_dttm + timedelta(minutes=idx),
            ).run()

        db.session.commit()

    # Assert errors are being logged

    # Only one notification log is sent because it's in grace period
    # for the rest of the reports
    notification_logs_count = get_notification_error_sent_count(
        create_report_slack_chart
    )
    error_logs = get_error_logs_query(create_report_slack_chart)

    # check that we have two logs for each error
    assert error_logs.count() == (len(slack_errors) + notification_logs_count) * 2

    # check that each error has a message
    assert len([log.error_message for log in error_logs]) == error_logs.count()


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_slack_chart_with_csv"
)
@with_feature_flags(ALERT_REPORT_SLACK_V2=False)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=False)
@patch("superset.reports.notifications.slack.get_slack_client")
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.utils.csv.get_chart_csv_data")
def test_slack_chart_report_schedule_with_csv(
    csv_mock,
    mock_open,
    mock_urlopen,
    slack_client_mock_class,
    slack_should_use_v2_api_mock,
    create_report_slack_chart_with_csv,
):
    """A v1 CSV report fails before calling Slack's retired upload API."""
    # setup csv mock
    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.return_value = 200
    response.read.return_value = CSV_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises(ReportScheduleClientErrorsException):
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_report_slack_chart_with_csv.id, naive_utcnow()
            ).run()

        expected_message = (
            "Slack v1 file uploads are no longer supported because Slack retired "
            "`files.upload`. Enable `ALERT_REPORT_SLACK_V2` and grant the Slack bot "
            "both the `channels:read` and `groups:read` scopes so the recipient can "
            "be upgraded to Slack v2."
        )
        assert_log(ReportState.ERROR, error_message=expected_message)
        slack_client_mock_class.assert_not_called()


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_slack_chart_with_xlsx"
)
@with_feature_flags(ALERT_REPORT_SLACK_V2=False)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=False)
@patch("superset.reports.notifications.slack.get_slack_client")
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.utils.csv.get_chart_csv_data")
def test_slack_chart_report_schedule_with_xlsx(
    xlsx_mock: Mock,
    mock_open: Mock,
    mock_urlopen: Mock,
    slack_client_mock_class: Mock,
    slack_should_use_v2_api_mock: Mock,
    create_report_slack_chart_with_xlsx: ReportSchedule,
) -> None:
    """A v1 XLSX report fails before calling Slack's retired upload API."""
    # setup xlsx mock
    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.return_value = 200
    response.read.return_value = XLSX_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises(ReportScheduleClientErrorsException):
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_report_slack_chart_with_xlsx.id, naive_utcnow()
            ).run()

        expected_message = (
            "Slack v1 file uploads are no longer supported because Slack retired "
            "`files.upload`. Enable `ALERT_REPORT_SLACK_V2` and grant the Slack bot "
            "both the `channels:read` and `groups:read` scopes so the recipient can "
            "be upgraded to Slack v2."
        )
        assert_log(ReportState.ERROR, error_message=expected_message)
        slack_client_mock_class.assert_not_called()


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_slack_chart_with_text"
)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=False)
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.reports.notifications.slack.get_slack_client")
@patch("superset.utils.csv.get_chart_dataframe")
def test_slack_chart_report_schedule_with_text(
    dataframe_mock,
    slack_client_mock_class,
    mock_open,
    mock_urlopen,
    slack_should_use_v2_api_mock,
    create_report_slack_chart_with_text,
):
    """
    ExecuteReport Command: Test chart slack report schedule with text
    """
    # setup dataframe mock
    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.return_value = 200
    response.read.return_value = json.dumps(
        {
            "result": [
                {
                    "data": {
                        "t1": {0: "c11", 1: "c21"},
                        "t2": {0: "c12", 1: "c22"},
                        "t3__sum": {0: "c13", 1: "c23"},
                    },
                    "colnames": [("t1",), ("t2",), ("t3__sum",)],
                    "indexnames": [(0,), (1,)],
                    "coltypes": [1, 1, 0],
                },
            ],
        }
    ).encode("utf-8")

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_slack_chart_with_text.id, naive_utcnow()
        ).run()

        table_markdown = """|    | t1   | t2   | t3__sum   |
|---:|:-----|:-----|:----------|
|  0 | c11  | c12  | c13       |
|  1 | c21  | c22  | c23       |"""
        assert (
            table_markdown
            in slack_client_mock_class.return_value.chat_postMessage.call_args[1][
                "text"
            ]
        )
        assert (
            f"<http://0.0.0.0:8080/explore/?form_data=%7B%22slice_id%22:+{create_report_slack_chart_with_text.chart.id}%7D&force=false|Explore in Superset>"  # noqa: E501
            in slack_client_mock_class.return_value.chat_postMessage.call_args[1][
                "text"
            ]
        )

        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_slack_chart_with_text"
)
@patch(
    "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
    return_value=([], False),
)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=True)
@patch("superset.reports.notifications.slack.get_slack_client")
@patch("superset.commands.report.execute.urllib.request.OpenerDirector.open")
def test_slack_text_fallback_persists_success_for_multiple_recipient_rows(
    chart_data_request_mock: Mock,
    slack_client_mock: Mock,
    slack_should_use_v2_api_mock: Mock,
    get_channels_with_search_mock: Mock,
    create_report_slack_chart_with_text: ReportSchedule,
) -> None:
    """Failed migration sends every text recipient and persists v1 success."""
    chart_data_request_mock.return_value.getcode.return_value = 200
    chart_data_request_mock.return_value.read.return_value = json.dumps(
        {
            "result": [
                {
                    "data": [{"value": 1}],
                    "colnames": ["value"],
                    "coltypes": [0],
                    "indexnames": [0],
                }
            ]
        }
    ).encode("utf-8")
    original_configs = [
        json.dumps({"target": "private-a"}),
        json.dumps({"target": "private-b"}),
    ]
    create_report_slack_chart_with_text.recipients[
        0
    ].recipient_config_json = original_configs[0]
    create_report_slack_chart_with_text.recipients.append(
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=original_configs[1],
        )
    )
    db.session.commit()
    report_schedule_id = create_report_slack_chart_with_text.id

    with patch(
        "superset.extensions.stats_logger_manager.instance.gauge"
    ) as statsd_mock:
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            report_schedule_id,
            naive_utcnow(),
        ).run()

    db.session.expire_all()
    persisted_schedule = db.session.get(ReportSchedule, report_schedule_id)
    assert persisted_schedule is not None
    assert persisted_schedule.last_state == ReportState.SUCCESS
    assert all(
        recipient.type == ReportRecipientType.SLACK
        for recipient in persisted_schedule.recipients
    )
    assert {
        recipient.recipient_config_json for recipient in persisted_schedule.recipients
    } == set(original_configs)
    assert {
        slack_call.kwargs["channel"]
        for slack_call in slack_client_mock.return_value.chat_postMessage.call_args_list
    } == {"private-a", "private-b"}
    assert slack_client_mock.return_value.chat_postMessage.call_count == 2
    assert statsd_mock.call_args_list == [
        call("reports.slack.send.ok", 1),
        call("reports.slack.send.ok", 1),
    ]
    assert slack_should_use_v2_api_mock.call_count == 1
    get_channels_with_search_mock.assert_called_once_with(
        search_string=ANY,
        types=ANY,
        exact_match=True,
    )
    success_logs = (
        db.session.query(ReportExecutionLog)
        .filter(
            ReportExecutionLog.report_schedule_id == report_schedule_id,
            ReportExecutionLog.state == ReportState.SUCCESS,
        )
        .all()
    )
    assert len(success_logs) == 1
    assert "deprecated Slack v1" in success_logs[0].error_message


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_slack_chart_with_text"
)
@patch(
    "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
    return_value=([], False),
)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=True)
@patch("superset.reports.notifications.slack.get_slack_client")
@patch("superset.commands.report.execute.urllib.request.OpenerDirector.open")
@patch("superset.reports.notifications.email.send_email_smtp")
@pytest.mark.parametrize(
    "error_notification_fails",
    [False, True],
    ids=["notification-succeeds", "notification-fails"],
)
def test_slack_text_fallback_persists_later_recipient_ambiguous_failure(
    email_mock: Mock,
    chart_data_request_mock: Mock,
    slack_client_mock: Mock,
    slack_should_use_v2_api_mock: Mock,
    get_channels_with_search_mock: Mock,
    create_report_slack_chart_with_text: ReportSchedule,
    error_notification_fails: bool,
) -> None:
    """Mixed-outcome errors persist the fallback warning exactly once."""
    chart_data_request_mock.return_value.getcode.return_value = 200
    chart_data_request_mock.return_value.read.return_value = json.dumps(
        {
            "result": [
                {
                    "data": [{"value": 1}],
                    "colnames": ["value"],
                    "coltypes": [0],
                    "indexnames": [0],
                }
            ]
        }
    ).encode("utf-8")
    original_configs = [
        json.dumps({"target": "private-a"}),
        json.dumps({"target": "private-b"}),
    ]
    create_report_slack_chart_with_text.recipients[
        0
    ].recipient_config_json = original_configs[0]
    create_report_slack_chart_with_text.recipients.append(
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=original_configs[1],
        )
    )
    db.session.commit()
    report_schedule_id = create_report_slack_chart_with_text.id

    successful_channels: list[str] = []

    def chat_side_effect(channel, text):
        if not successful_channels:
            successful_channels.append(channel)
            return {"ok": True}
        if channel != successful_channels[0]:
            raise SlackApiError(
                message="service unavailable",
                response={"ok": False, "error": "service_unavailable"},
            )
        return {"ok": True}

    slack_client_mock.return_value.chat_postMessage.side_effect = chat_side_effect
    if error_notification_fails:
        email_mock.side_effect = RuntimeError("SMTP unavailable")

    with (
        patch("time.sleep"),
        pytest.raises(ReportScheduleSystemErrorsException),
    ):
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            report_schedule_id,
            naive_utcnow(),
        ).run()

    db.session.expire_all()
    persisted_schedule = db.session.get(ReportSchedule, report_schedule_id)
    assert persisted_schedule is not None
    assert persisted_schedule.last_state == ReportState.ERROR
    assert all(
        recipient.type == ReportRecipientType.SLACK
        for recipient in persisted_schedule.recipients
    )
    assert {
        recipient.recipient_config_json for recipient in persisted_schedule.recipients
    } == set(original_configs)
    call_channels = [
        slack_call.kwargs["channel"]
        for slack_call in slack_client_mock.return_value.chat_postMessage.call_args_list
    ]
    successful_channel = call_channels[0]
    failed_channel = ({"private-a", "private-b"} - {successful_channel}).pop()
    assert call_channels == [successful_channel, failed_channel]
    execution_logs = (
        db.session.query(ReportExecutionLog)
        .filter(ReportExecutionLog.report_schedule_id == report_schedule_id)
        .all()
    )
    log_states = {log.state for log in execution_logs}
    assert log_states == {ReportState.ERROR}
    error_messages = [
        log.error_message or ""
        for log in execution_logs
        if log.state == ReportState.ERROR
    ]
    warning_messages = [
        message for message in error_messages if "deprecated Slack v1" in message
    ]
    assert len(warning_messages) == 1
    assert warning_messages[0].count("deprecated Slack v1") == 1
    assert "service unavailable" in warning_messages[0]
    last_error_notification = ReportScheduleDAO.find_last_error_notification(
        persisted_schedule
    )
    if error_notification_fails:
        assert any("SMTP unavailable" in message for message in error_messages)
        assert last_error_notification is None
    else:
        assert last_error_notification is not None
    assert slack_should_use_v2_api_mock.call_count == 1
    assert get_channels_with_search_mock.call_count == 1
    email_mock.assert_called_once()


@pytest.mark.usefixtures("create_report_slack_chart")
def test_report_schedule_not_found(create_report_slack_chart):
    """
    ExecuteReport Command: Test report schedule not found
    """
    max_id = db.session.query(func.max(ReportSchedule.id)).scalar()
    with pytest.raises(ReportScheduleNotFoundError):
        AsyncExecuteReportScheduleCommand(TEST_ID, max_id + 1, naive_utcnow()).run()


@pytest.mark.usefixtures("create_report_slack_chart_working")
def test_report_schedule_working(create_report_slack_chart_working):
    """
    ExecuteReport Command: Test report schedule still working
    """
    # setup screenshot mock
    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises(ReportSchedulePreviousWorkingError):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_report_slack_chart_working.id,
                naive_utcnow(),
            ).run()

        assert_log(
            ReportState.WORKING,
            error_message=ReportSchedulePreviousWorkingError.message,
        )
        assert_refused_execution_history(create_report_slack_chart_working)
        assert create_report_slack_chart_working.last_state == ReportState.WORKING


@pytest.mark.usefixtures("create_report_slack_chart_working")
def test_report_schedule_same_execution_replay_stays_working(
    create_report_slack_chart_working,
):
    """A fresh replay must not terminalize the active execution it duplicates."""

    active_log = (
        db.session.query(ReportExecutionLog)
        .filter(
            ReportExecutionLog.report_schedule == create_report_slack_chart_working,
            ReportExecutionLog.state == ReportState.WORKING,
            ReportExecutionLog.error_message.is_(None),
        )
        .one()
    )

    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises(ReportSchedulePreviousWorkingError):
            AsyncExecuteReportScheduleCommand(
                str(active_log.uuid),
                create_report_slack_chart_working.id,
                naive_utcnow(),
            ).run()

    db.session.refresh(active_log)
    db.session.refresh(create_report_slack_chart_working)
    assert active_log.state == ReportState.WORKING
    assert active_log.error_message is None
    assert_refused_execution_history(create_report_slack_chart_working)
    assert create_report_slack_chart_working.last_state == ReportState.WORKING


@pytest.mark.usefixtures("create_report_slack_chart_working")
def test_same_execution_replay_write_failure_does_not_claim_active_row(
    create_report_slack_chart_working,
    monkeypatch,
):
    """A failed refusal write must not make a replay own the active row."""

    active_log = (
        db.session.query(ReportExecutionLog)
        .filter(
            ReportExecutionLog.report_schedule == create_report_slack_chart_working,
            ReportExecutionLog.state == ReportState.WORKING,
            ReportExecutionLog.error_message.is_(None),
        )
        .one()
    )

    def fail_refusal_write(
        state: BaseReportState,
        error_message: Optional[str] = None,
        *,
        log_state: ReportState | None = None,
        reuse_working_log: bool = True,
    ) -> None:
        raise OperationalError(
            "INSERT report_execution_log",
            {},
            RuntimeError("connection lost while refusing replay"),
        )

    monkeypatch.setattr(
        BaseReportState,
        "create_log",
        fail_refusal_write,
    )

    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises(ReportScheduleUnexpectedError):
            AsyncExecuteReportScheduleCommand(
                str(active_log.uuid),
                create_report_slack_chart_working.id,
                naive_utcnow(),
            ).run()

    db.session.refresh(active_log)
    db.session.refresh(create_report_slack_chart_working)
    assert active_log.state == ReportState.WORKING
    assert active_log.error_message is None
    assert create_report_slack_chart_working.last_state == ReportState.WORKING


@pytest.mark.usefixtures("create_report_slack_chart_working")
@patch(
    "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status"
)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=True)
@patch("superset.reports.notifications.slackv2.get_slack_client")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_report_schedule_working_timeout(
    screenshot_mock,
    slack_client_mock,
    slack_should_use_v2_api_mock,
    get_channels_with_search_mock,
    create_report_slack_chart_working,
    slack_raw_upload_mock,
):
    """
    ExecuteReport Command: a report stuck in WORKING past its timeout is reset
    and retried immediately, and the retry delivers.
    """
    screenshot_mock.return_value = SCREENSHOT_FILE
    _configure_v2_upload_client(slack_client_mock.return_value)
    get_channels_with_search_mock.return_value = (
        [
            {
                "id": "slack_channel_id",
                "name": "slack_channel",
                "is_member": True,
                "is_private": False,
            },
        ],
        False,
    )
    stuck_log = db.session.query(ReportExecutionLog).one()
    current_time = create_report_slack_chart_working.last_eval_dttm + timedelta(
        seconds=create_report_slack_chart_working.working_timeout + 1
    )
    with freeze_time(current_time):
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            create_report_slack_chart_working.id,
            naive_utcnow(),
        ).run()

    db.session.commit()
    logs = db.session.query(ReportExecutionLog).order_by(ReportExecutionLog.id).all()
    # The stuck execution's row is left as it was, followed by this
    # invocation's reset row and the retry's terminal row.
    assert [(log.uuid, log.state, log.error_message) for log in logs] == [
        (stuck_log.uuid, ReportState.WORKING, None),
        (UUID(TEST_ID), ReportState.NOOP, REPORT_SCHEDULE_STUCK_RESET_MESSAGE),
        (UUID(TEST_ID), ReportState.SUCCESS, None),
    ]
    assert slack_raw_upload_mock.call_args.kwargs["data"] == SCREENSHOT_FILE
    assert create_report_slack_chart_working.last_state == ReportState.SUCCESS
    assert create_report_slack_chart_working.execution_owner == TEST_ID


@pytest.mark.usefixtures("create_report_slack_chart_working")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_report_schedule_working_timeout_after_reset_retry(
    screenshot_mock,
    email_mock,
    create_report_slack_chart_working,
):
    """
    ExecuteReport Command: when the stuck execution was itself a reset retry,
    recovery stops retrying and falls back to ERROR.
    """
    stuck_log = db.session.query(ReportExecutionLog).one()
    db.session.add(
        ReportExecutionLog(
            scheduled_dttm=stuck_log.scheduled_dttm,
            start_dttm=stuck_log.start_dttm,
            end_dttm=stuck_log.end_dttm - timedelta(seconds=1),
            state=ReportState.NOOP,
            error_message=REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
            report_schedule=create_report_slack_chart_working,
            uuid=stuck_log.uuid,
        )
    )
    db.session.commit()
    current_time = create_report_slack_chart_working.last_eval_dttm + timedelta(
        seconds=create_report_slack_chart_working.working_timeout + 1
    )
    with freeze_time(current_time):
        with pytest.raises(ReportScheduleWorkingTimeoutError):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_report_slack_chart_working.id,
                naive_utcnow(),
            ).run()

    db.session.commit()
    logs = (
        db.session.query(ReportExecutionLog)
        .filter(ReportExecutionLog.uuid == UUID(TEST_ID))
        .order_by(ReportExecutionLog.id)
        .all()
    )
    assert [(log.state, log.error_message) for log in logs][0] == (
        ReportState.ERROR,
        ReportScheduleWorkingTimeoutError.message,
    )
    assert all(log.state == ReportState.ERROR for log in logs)
    # The fallback never re-executes the report.
    screenshot_mock.assert_not_called()
    assert create_report_slack_chart_working.last_state == ReportState.ERROR
    assert create_report_slack_chart_working.execution_owner is None


@pytest.mark.usefixtures("create_report_slack_chart_working")
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=False)
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_report_schedule_working_timeout_takes_over_owned_execution(
    screenshot_mock,
    slack_should_use_v2_api_mock,
    create_report_slack_chart_working,
    monkeypatch,
):
    """
    ExecuteReport Command: a stuck execution that holds an owner claim and a
    window is taken over by a newer window, and a retry that dies after the
    takeover is terminalized at the command boundary.
    """
    original_update = BaseReportState.update_report_schedule_and_log

    def fail_error_transition(
        state: BaseReportState,
        report_state: ReportState,
        error_message: Optional[str] = None,
    ) -> None:
        # The retry's own handler cannot persist its Error state, so only the
        # command-boundary write can terminalize the schedule.
        if report_state == ReportState.ERROR:
            raise OperationalError(
                "UPDATE report_schedule",
                {},
                RuntimeError("connection lost before terminal commit"),
            )
        original_update(state, report_state, error_message)

    monkeypatch.setattr(
        BaseReportState,
        "update_report_schedule_and_log",
        fail_error_transition,
    )
    screenshot_mock.side_effect = Exception("screenshot failed")
    stuck_log = db.session.query(ReportExecutionLog).one()
    create_report_slack_chart_working.execution_owner = str(stuck_log.uuid)
    create_report_slack_chart_working.execution_window = datetime(2020, 1, 1, 0, 0)
    db.session.commit()
    current_time = create_report_slack_chart_working.last_eval_dttm + timedelta(
        seconds=create_report_slack_chart_working.working_timeout + 1
    )
    with freeze_time(current_time):
        with pytest.raises(Exception):  # noqa: B017, PT011
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_report_slack_chart_working.id,
                naive_utcnow(),
            ).run()

    db.session.commit()
    db.session.refresh(create_report_slack_chart_working)
    logs = (
        db.session.query(ReportExecutionLog)
        .filter(ReportExecutionLog.uuid == UUID(TEST_ID))
        .all()
    )
    assert any(
        log.state == ReportState.NOOP
        and log.error_message == REPORT_SCHEDULE_STUCK_RESET_MESSAGE
        for log in logs
    )
    assert create_report_slack_chart_working.last_state == ReportState.ERROR


@pytest.mark.usefixtures("create_report_slack_chart_working")
def test_prune_keeps_latest_stuck_reset_marker(create_report_slack_chart_working):
    """
    Log pruning never deletes the newest stuck-reset marker, even when it is
    older than the retention window.
    """
    old = datetime(2019, 1, 1, 0, 0)
    for offset in (0, 1):
        db.session.add(
            ReportExecutionLog(
                scheduled_dttm=old,
                start_dttm=old,
                end_dttm=old + timedelta(days=offset),
                state=ReportState.NOOP,
                error_message=REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
                report_schedule=create_report_slack_chart_working,
                uuid=uuid4(),
            )
        )
    db.session.commit()
    latest_marker = (
        db.session.query(ReportExecutionLog)
        .filter(ReportExecutionLog.error_message == REPORT_SCHEDULE_STUCK_RESET_MESSAGE)
        .order_by(ReportExecutionLog.id.desc())
        .first()
    )

    ReportScheduleDAO.bulk_delete_logs(
        create_report_slack_chart_working, datetime(2021, 1, 1)
    )
    db.session.commit()

    remaining = db.session.query(ReportExecutionLog).all()
    assert [log.id for log in remaining] == [latest_marker.id]


@pytest.mark.usefixtures("create_alert_slack_chart_success")
def test_report_schedule_success_grace(create_alert_slack_chart_success):
    """
    ExecuteReport Command: Test report schedule on success to grace
    """
    # set current time to within the grace period
    current_time = create_alert_slack_chart_success.last_eval_dttm + timedelta(
        seconds=create_alert_slack_chart_success.grace_period - 10
    )

    with freeze_time(current_time):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_alert_slack_chart_success.id, naive_utcnow()
        ).run()

    db.session.commit()
    assert create_alert_slack_chart_success.last_state == ReportState.GRACE


@pytest.mark.usefixtures("create_alert_slack_chart_grace")
@patch(
    "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status"
)
@patch("superset.reports.notifications.slack.should_use_v2_api", return_value=True)
@patch("superset.reports.notifications.slackv2.get_slack_client")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_report_schedule_success_grace_end(
    screenshot_mock,
    slack_client_mock,
    slack_should_use_v2_api_mock,
    get_channels_with_search_mock,
    create_alert_slack_chart_grace,
    slack_raw_upload_mock,
):
    """A Slack alert leaving grace upgrades to v2 and sends successfully."""

    screenshot_mock.return_value = SCREENSHOT_FILE
    slack_client = _configure_v2_upload_client(slack_client_mock.return_value)

    # set current time to after the grace period
    current_time = create_alert_slack_chart_grace.last_eval_dttm + timedelta(
        seconds=create_alert_slack_chart_grace.grace_period + 1
    )

    notification_targets = get_target_from_report_schedule(
        create_alert_slack_chart_grace
    )

    channel_name = notification_targets[0]
    channel_id = "channel_id"

    get_channels_with_search_mock.return_value = (
        [
            {
                "id": channel_id,
                "name": channel_name,
                "is_member": True,
                "is_private": True,
            }
        ],
        False,
    )

    with freeze_time(current_time):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_alert_slack_chart_grace.id, naive_utcnow()
        ).run()

    db.session.commit()
    assert create_alert_slack_chart_grace.last_state == ReportState.SUCCESS
    recipient = create_alert_slack_chart_grace.recipients[0]
    assert recipient.type == ReportRecipientType.SLACKV2
    assert json.loads(recipient.recipient_config_json) == {"target": channel_id}
    slack_should_use_v2_api_mock.assert_called_once_with(raise_on_error=True)
    completion_call = slack_client.files_completeUploadExternal.call_args
    assert completion_call.kwargs["channel_id"] == channel_id
    assert slack_raw_upload_mock.call_args.kwargs["data"] == SCREENSHOT_FILE


@pytest.mark.usefixtures("create_alert_email_chart")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_alert_limit_is_applied(
    screenshot_mock,
    email_mock,
    create_alert_email_chart,
):
    """
    ExecuteReport Command: Test that all alerts apply a SQL limit to stmts
    """
    screenshot_mock.return_value = SCREENSHOT_FILE

    with patch.object(
        create_alert_email_chart.database.db_engine_spec, "execute", return_value=None
    ) as execute_mock:
        with patch.object(
            create_alert_email_chart.database.db_engine_spec,
            "fetch_data",
            return_value=[],
        ):  # noqa: F841
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_alert_email_chart.id, naive_utcnow()
            ).run()
            assert "LIMIT 2" in execute_mock.call_args[0][1]


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_dashboard"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.DashboardScreenshot.get_screenshot")
def test_email_dashboard_report_fails(
    screenshot_mock, email_mock, create_report_email_dashboard
):
    """
    ExecuteReport Command: Test dashboard email report schedule notification fails
    """
    # setup screenshot mock
    from smtplib import SMTPException

    screenshot_mock.return_value = SCREENSHOT_FILE
    email_mock.side_effect = SMTPException("Could not connect to SMTP XPTO")

    with pytest.raises(ReportScheduleSystemErrorsException):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_dashboard.id, naive_utcnow()
        ).run()

    assert_log(ReportState.ERROR, error_message="Could not connect to SMTP XPTO")


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_dashboard"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.DashboardScreenshot.get_screenshot")
def test_email_dashboard_report_fails_uncaught_exception(
    screenshot_mock, email_mock, create_report_email_dashboard
):
    """
    ExecuteReport Command: Test dashboard email report schedule notification fails
    and logs with uncaught exception
    """
    # setup screenshot mock
    from smtplib import SMTPException  # noqa: F401

    screenshot_mock.return_value = SCREENSHOT_FILE
    email_mock.side_effect = Exception("Uncaught exception")
    app.config["EMAIL_REPORTS_CTA"] = "Call to action"

    with pytest.raises(Exception):  # noqa: B017, PT011
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_dashboard.id, naive_utcnow()
        ).run()

    assert_log(ReportState.ERROR, error_message="Uncaught exception")
    assert (
        '<a href="http://0.0.0.0:8080/dashboard/'
        f"{create_report_email_dashboard.dashboard.uuid}/"
        '?force=false">Call to action</a>' in email_mock.call_args[0][2]
    )


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_alert_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    ALERTS_ATTACH_REPORTS=True,
)
def test_slack_chart_alert(
    screenshot_mock,
    email_mock,
    create_alert_email_chart,
):
    """
    ExecuteReport Command: Test chart slack alert
    """
    # setup screenshot mock
    screenshot_mock.return_value = SCREENSHOT_FILE

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_alert_email_chart.id, naive_utcnow()
        ).run()

        notification_targets = get_target_from_report_schedule(create_alert_email_chart)
        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the email inline screenshot
        smtp_images = email_mock.call_args[1]["images"]
        assert smtp_images[list(smtp_images.keys())[0]] == SCREENSHOT_FILE
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_alert_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    ALERTS_ATTACH_REPORTS=False,
)
def test_slack_chart_alert_no_attachment(email_mock, create_alert_email_chart):
    """
    ExecuteReport Command: Test chart slack alert
    """
    # setup screenshot mock

    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_alert_email_chart.id, naive_utcnow()
        ).run()

        notification_targets = get_target_from_report_schedule(create_alert_email_chart)
        # Assert the email smtp address
        assert email_mock.call_args[0][0] == notification_targets[0]
        # Assert the there is no attached image
        assert email_mock.call_args[1]["images"] == {}
        assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices",
    "create_report_slack_chart",
)
@patch(
    "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status"
)
@patch("superset.utils.slack.WebClient")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_slack_token_callable_chart_report(
    screenshot_mock,
    slack_client_mock_class,
    get_channels_with_search_mock,
    create_report_slack_chart,
):
    """
    ExecuteReport Command: Test chart slack alert (slack token callable)
    """
    notification_targets = get_target_from_report_schedule(create_report_slack_chart)

    channel_name = notification_targets[0]
    channel_id = "channel_id"
    slack_client_mock_class.return_value = Mock()
    _configure_v2_upload_client(slack_client_mock_class.return_value)
    # should_use_v2_api() probes via conversations_list(); a non-erroring return
    # is enough — it doesn't read the response body. The v2 upgrade then resolves
    # channel names through get_channels_with_search, which we mock directly.
    slack_client_mock_class.return_value.conversations_list.return_value = {
        "channels": [{"id": channel_id, "name": channel_name}]
    }
    get_channels_with_search_mock.return_value = (
        [
            {
                "id": channel_id,
                "name": channel_name,
                "is_member": True,
                "is_private": False,
            }
        ],
        False,
    )

    slack_token_mock = Mock(return_value="cool_code")
    with patch.dict("flask.current_app.config", {"SLACK_API_TOKEN": slack_token_mock}):
        # setup screenshot mock
        screenshot_mock.return_value = SCREENSHOT_FILE

        with freeze_time("2020-01-01T00:00:00Z"):
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_report_slack_chart.id, naive_utcnow()
            ).run()
            slack_token_mock.assert_called()
            assert slack_client_mock_class.call_args_list == [
                call(
                    token="cool_code",  # noqa: S106
                    proxy=None,
                    timeout=30,
                    retry_handlers=None,
                ),
                call(
                    token="cool_code",  # noqa: S106
                    proxy=None,
                    timeout=30,
                    retry_handlers=[],
                ),
            ]
            assert_log(ReportState.SUCCESS)


@pytest.mark.usefixtures("app_context")
def test_email_chart_no_alert(create_no_alert_email_chart):
    """
    ExecuteReport Command: Test chart email no alert
    """
    with freeze_time("2020-01-01T00:00:00Z"):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_no_alert_email_chart.id, naive_utcnow()
        ).run()
    assert_log(ReportState.NOOP)


@pytest.mark.usefixtures("app_context")
def test_email_mul_alert(create_mul_alert_email_chart):
    """
    ExecuteReport Command: Test chart email multiple rows
    """
    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises(
            (AlertQueryMultipleRowsError, AlertQueryMultipleColumnsError)
        ):
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_mul_alert_email_chart.id, naive_utcnow()
            ).run()


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_alert_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
def test_soft_timeout_alert(email_mock, create_alert_email_chart):
    """
    ExecuteReport Command: Test soft timeout on alert queries
    """
    from celery.exceptions import SoftTimeLimitExceeded

    from superset.commands.report.exceptions import AlertQueryTimeout

    with patch.object(
        create_alert_email_chart.database.db_engine_spec, "execute", return_value=None
    ) as execute_mock:
        execute_mock.side_effect = SoftTimeLimitExceeded()
        with pytest.raises(AlertQueryTimeout):
            AsyncExecuteReportScheduleCommand(
                TEST_ID, create_alert_email_chart.id, naive_utcnow()
            ).run()

    get_target_from_report_schedule(create_alert_email_chart)  # noqa: F841
    # Assert the email smtp address, asserts a notification was sent with the error
    assert email_mock.call_args[0][0] == DEFAULT_OWNER_EMAIL

    assert_log(
        ReportState.ERROR, error_message="A timeout occurred while executing the query."
    )


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_alert_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    ALERTS_ATTACH_REPORTS=True,
)
def test_soft_timeout_screenshot(screenshot_mock, email_mock, create_alert_email_chart):
    """
    ExecuteReport Command: Test soft timeout on screenshot
    """
    from celery.exceptions import SoftTimeLimitExceeded

    screenshot_mock.side_effect = SoftTimeLimitExceeded()
    with pytest.raises(ReportScheduleScreenshotTimeout):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_alert_email_chart.id, naive_utcnow()
        ).run()

    # Assert the email smtp address, asserts a notification was sent with the error
    assert email_mock.call_args[0][0] == DEFAULT_OWNER_EMAIL

    assert_log(
        ReportState.ERROR, error_message="A timeout occurred while taking a screenshot."
    )


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart_with_csv"
)
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.csv.get_chart_csv_data")
def test_soft_timeout_csv(
    csv_mock,
    email_mock,
    mock_open,
    mock_urlopen,
    create_report_email_chart_with_csv,
):
    """
    ExecuteReport Command: Test fail on generating csv
    """
    from celery.exceptions import SoftTimeLimitExceeded

    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.side_effect = SoftTimeLimitExceeded()

    with pytest.raises(SoftTimeLimitExceeded):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart_with_csv.id, naive_utcnow()
        ).run()

    # Reports preserve the hard-limit grace for terminal persistence instead
    # of attempting an error notification after Celery's soft deadline.
    email_mock.assert_not_called()

    logs = get_error_logs_query(create_report_email_chart_with_csv).all()
    assert len(logs) == 1
    assert logs[0].error_message == "celery_soft_timeout"


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart_with_csv"
)
@patch("superset.utils.csv.urllib.request.urlopen")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.csv.get_chart_csv_data")
def test_generate_no_csv(
    csv_mock,
    email_mock,
    mock_open,
    mock_urlopen,
    create_report_email_chart_with_csv,
):
    """
    ExecuteReport Command: Test fail on generating csv
    """
    response = Mock()
    mock_open.return_value = response
    mock_urlopen.return_value = response
    mock_urlopen.return_value.getcode.return_value = 200
    response.read.return_value = None

    with pytest.raises(ReportScheduleCsvFailedError):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart_with_csv.id, naive_utcnow()
        ).run()

    get_target_from_report_schedule(create_report_email_chart_with_csv)  # noqa: F841
    # Assert the email smtp address, asserts a notification was sent with the error
    assert email_mock.call_args[0][0] == DEFAULT_OWNER_EMAIL

    assert_log(
        ReportState.ERROR,
        error_message="Report Schedule execution failed when generating a csv.",
    )


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_fail_screenshot(screenshot_mock, email_mock, create_report_email_chart):
    """
    ExecuteReport Command: Test soft timeout on screenshot
    """
    from celery.exceptions import SoftTimeLimitExceeded  # noqa: F401

    from superset.commands.report.exceptions import AlertQueryTimeout  # noqa: F401

    screenshot_mock.side_effect = Exception("Unexpected error")
    with pytest.raises(ReportScheduleScreenshotFailedError):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart.id, naive_utcnow()
        ).run()

    get_target_from_report_schedule(create_report_email_chart)  # noqa: F841
    # Assert the email smtp address, asserts a notification was sent with the error
    assert email_mock.call_args[0][0] == DEFAULT_OWNER_EMAIL

    assert_log(
        ReportState.ERROR, error_message="Failed taking a screenshot Unexpected error"
    )


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_readiness_timeout_retries_terminal_persistence_and_allows_next_schedule(
    screenshot_mock,
    email_mock,
    create_report_email_chart,
    caplog,
    monkeypatch,
):
    """A failed first terminal write must not leave a timed-out report WORKING."""

    original_update = BaseReportState.update_report_schedule_and_log
    terminal_write_failed = False

    def fail_first_terminal_write(
        state: BaseReportState,
        report_state: ReportState,
        error_message: Optional[str] = None,
    ) -> None:
        nonlocal terminal_write_failed
        if report_state == ReportState.ERROR and not terminal_write_failed:
            terminal_write_failed = True
            raise OperationalError(
                "UPDATE report_execution_log",
                {},
                RuntimeError("connection lost before terminal commit"),
            )
        original_update(state, report_state, error_message)

    monkeypatch.setattr(
        BaseReportState,
        "update_report_schedule_and_log",
        fail_first_terminal_write,
    )
    caplog.set_level(logging.INFO, logger="superset.commands.report.execute")
    screenshot_mock.side_effect = PlaywrightTimeout(
        "readiness allocation expired with 12/52 holders ready"
    )
    create_report_email_chart.last_state = ReportState.SUCCESS
    db.session.commit()
    scheduled_dttm = naive_utcnow()

    with pytest.raises(ReportScheduleScreenshotFailedError):
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            create_report_email_chart.id,
            scheduled_dttm,
        ).run()

    assert terminal_write_failed
    db.session.refresh(create_report_email_chart)
    timed_out_log = (
        db.session.query(ReportExecutionLog)
        .filter(
            ReportExecutionLog.uuid == UUID(TEST_ID),
            ReportExecutionLog.error_message
            != REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
        )
        .one()
    )
    assert timed_out_log.state == ReportState.ERROR
    assert "readiness allocation expired" in timed_out_log.error_message
    assert timed_out_log.start_dttm is not None
    assert timed_out_log.end_dttm is not None
    # MySQL's metadata schema can store these values with one-second precision.
    assert timed_out_log.end_dttm >= timed_out_log.start_dttm
    assert create_report_email_chart.last_state == ReportState.ERROR
    email_mock.assert_called_once()
    assert any(
        "report_execution_terminal" in record.message
        and TEST_ID in record.message
        and "terminal_reason=ReportScheduleScreenshotFailedError" in record.message
        for record in caplog.records
    )

    next_execution_id = str(uuid4())
    screenshot_mock.side_effect = None
    screenshot_mock.return_value = SCREENSHOT_FILE

    AsyncExecuteReportScheduleCommand(
        next_execution_id,
        create_report_email_chart.id,
        scheduled_dttm + timedelta(minutes=1),
    ).run()

    db.session.refresh(create_report_email_chart)
    next_log = (
        db.session.query(ReportExecutionLog)
        .filter(ReportExecutionLog.uuid == UUID(next_execution_id))
        .one()
    )
    assert next_log.state == ReportState.SUCCESS
    assert create_report_email_chart.last_state == ReportState.SUCCESS


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_chart_with_csv"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.csv.urllib.request.OpenerDirector.open")
def test_fail_csv(
    mock_open: Mock,
    email_mock: Mock,
    create_report_email_chart_with_csv: ReportSchedule,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """
    ExecuteReport Command: Test error on csv
    """

    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    caplog.set_level(logging.INFO, logger="superset.commands.report.execute")
    mock_open.side_effect = HTTPError(
        "http://localhost/api/v1/chart/data",
        500,
        "Internal Server Error",
        Message(),
        BytesIO(b'{"message":"error details"}'),
    )

    with pytest.raises(ReportScheduleCsvFailedError):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_report_email_chart_with_csv.id, naive_utcnow()
        ).run()

    get_target_from_report_schedule(create_report_email_chart_with_csv)
    # Assert the email smtp address, asserts a notification was sent with the error
    assert email_mock.call_args[0][0] == DEFAULT_OWNER_EMAIL

    assert_log(
        ReportState.ERROR,
        error_message="Chart data request failed: category=http status=500",
    )

    terminals = [
        record.message
        for record in caplog.records
        if "report_execution_terminal" in record.message
    ]
    assert len(terminals) == 1
    assert "category=http status=500" in terminals[0]


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_alert_email_chart"
)
@patch("superset.reports.notifications.email.send_email_smtp")
@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    ALERTS_ATTACH_REPORTS=False,
)
def test_email_disable_screenshot(email_mock, create_alert_email_chart):
    """
    ExecuteReport Command: Test soft timeout on screenshot
    """

    AsyncExecuteReportScheduleCommand(
        TEST_ID, create_alert_email_chart.id, naive_utcnow()
    ).run()

    notification_targets = get_target_from_report_schedule(create_alert_email_chart)
    # Assert the email smtp address, asserts a notification was sent with the error
    assert email_mock.call_args[0][0] == notification_targets[0]
    # Assert the there is no attached image
    assert email_mock.call_args[1]["images"] == {}

    assert_log(ReportState.SUCCESS)


@patch("superset.reports.notifications.email.send_email_smtp")
def test_invalid_sql_alert(email_mock, create_invalid_sql_alert_email_chart):
    """
    ExecuteReport Command: Test alert with invalid SQL statements
    """
    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises((AlertQueryError, AlertQueryInvalidTypeError)):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_invalid_sql_alert_email_chart.id,
                naive_utcnow(),
            ).run()

        # Assert the email smtp address, asserts a notification was sent with the error
        assert email_mock.call_args[0][0] == DEFAULT_OWNER_EMAIL
        assert_log(ReportState.ERROR)


@patch("superset.reports.notifications.email.send_email_smtp")
def test_grace_period_error(email_mock, create_invalid_sql_alert_email_chart):
    """
    ExecuteReport Command: Test alert grace period on error
    """
    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises((AlertQueryError, AlertQueryInvalidTypeError)):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_invalid_sql_alert_email_chart.id,
                naive_utcnow(),
            ).run()

        # Assert the email smtp address, asserts a notification was sent with the error
        assert email_mock.call_args[0][0] == DEFAULT_OWNER_EMAIL
        assert (
            get_notification_error_sent_count(create_invalid_sql_alert_email_chart) == 1
        )

    with freeze_time("2020-01-01T00:30:00Z"):
        with pytest.raises((AlertQueryError, AlertQueryInvalidTypeError)):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_invalid_sql_alert_email_chart.id,
                naive_utcnow(),
            ).run()
        db.session.commit()
        assert (
            get_notification_error_sent_count(create_invalid_sql_alert_email_chart) == 1
        )

    # Grace period ends, assert a notification was sent
    with freeze_time("2020-01-01T01:30:00Z"):
        with pytest.raises((AlertQueryError, AlertQueryInvalidTypeError)):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_invalid_sql_alert_email_chart.id,
                naive_utcnow(),
            ).run()
        db.session.commit()
        assert (
            get_notification_error_sent_count(create_invalid_sql_alert_email_chart) == 2
        )


@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_grace_period_error_flap(
    screenshot_mock,
    email_mock,
    create_invalid_sql_alert_email_chart,
):
    """
    ExecuteReport Command: Test alert grace period on error
    """
    screenshot_mock.return_value = SCREENSHOT_FILE
    with freeze_time("2020-01-01T00:00:00Z"):
        with pytest.raises((AlertQueryError, AlertQueryInvalidTypeError)):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_invalid_sql_alert_email_chart.id,
                naive_utcnow(),
            ).run()
        db.session.commit()
        # Assert we have 1 notification sent on the log
        assert (
            get_notification_error_sent_count(create_invalid_sql_alert_email_chart) == 1
        )

    with freeze_time("2020-01-01T00:30:00Z"):
        with pytest.raises((AlertQueryError, AlertQueryInvalidTypeError)):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_invalid_sql_alert_email_chart.id,
                naive_utcnow(),
            ).run()
        db.session.commit()
        assert (
            get_notification_error_sent_count(create_invalid_sql_alert_email_chart) == 1
        )

    # Change report_schedule to valid
    create_invalid_sql_alert_email_chart.sql = "SELECT 1 AS metric"
    create_invalid_sql_alert_email_chart.grace_period = 0
    db.session.commit()

    with freeze_time("2020-01-01T00:31:00Z"):
        # One success
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_invalid_sql_alert_email_chart.id, naive_utcnow()
        ).run()
        # Grace period ends
        AsyncExecuteReportScheduleCommand(
            TEST_ID, create_invalid_sql_alert_email_chart.id, naive_utcnow()
        ).run()

        db.session.commit()

    create_invalid_sql_alert_email_chart.sql = "SELECT 'first'"
    create_invalid_sql_alert_email_chart.grace_period = 10
    db.session.commit()

    # assert that after a success, when back to error we send the error notification
    # again
    with freeze_time("2020-01-01T00:32:00Z"):
        with pytest.raises((AlertQueryError, AlertQueryInvalidTypeError)):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                create_invalid_sql_alert_email_chart.id,
                naive_utcnow(),
            ).run()
        db.session.commit()
        assert (
            get_notification_error_sent_count(create_invalid_sql_alert_email_chart) == 2
        )


@pytest.mark.usefixtures(
    "load_birth_names_dashboard_with_slices", "create_report_email_dashboard"
)
@patch("superset.daos.report.ReportScheduleDAO.bulk_delete_logs")
def test_prune_log_soft_time_out(bulk_delete_logs, create_report_email_dashboard):
    from celery.exceptions import SoftTimeLimitExceeded

    bulk_delete_logs.side_effect = SoftTimeLimitExceeded()
    with pytest.raises(SoftTimeLimitExceeded) as excinfo:
        AsyncPruneReportScheduleLogCommand().run()
    assert str(excinfo.value) == "SoftTimeLimitExceeded()"


@patch("superset.commands.report.execute.logger")
@patch("superset.commands.report.execute.create_notification")
def test__send_with_client_errors(notification_mock, logger_mock):
    notification_content = NotificationContent(name="I am some content", header_data={})
    recipients = ["test@foo.com"]
    report_state = BaseReportState(ReportSchedule(), naive_utcnow(), uuid4())
    notification_mock.return_value.send.side_effect = NotificationParamException()
    with pytest.raises(ReportScheduleClientErrorsException) as excinfo:
        report_state._send(notification_content, recipients)

    assert excinfo.errisinstance(SupersetException)
    logger_mock.warning.assert_called_with(
        "SupersetError(message='NotificationParamException', error_type=<SupersetErrorType.REPORT_NOTIFICATION_ERROR: 'REPORT_NOTIFICATION_ERROR'>, level=<ErrorLevel.WARNING: 'warning'>, extra=None)"  # noqa: E501
    )


@patch("superset.commands.report.execute.logger")
@patch("superset.commands.report.execute.create_notification")
def test__send_with_multiple_errors(notification_mock, logger_mock):
    notification_content = NotificationContent(name="I am some content", header_data={})
    recipients = ["test@foo.com", "test2@bar.com"]
    report_state = BaseReportState(ReportSchedule(), naive_utcnow(), uuid4())
    notification_mock.return_value.send.side_effect = [
        NotificationParamException(),
        NotificationError(),
    ]
    # it raises the error with a 500 status if present
    with pytest.raises(ReportScheduleSystemErrorsException) as excinfo:
        report_state._send(notification_content, recipients)

    assert excinfo.errisinstance(SupersetException)
    # it logs both errors as warnings
    logger_mock.warning.assert_has_calls(
        [
            call(
                "SupersetError(message='NotificationParamException', error_type=<SupersetErrorType.REPORT_NOTIFICATION_ERROR: 'REPORT_NOTIFICATION_ERROR'>, level=<ErrorLevel.WARNING: 'warning'>, extra=None)"  # noqa: E501
            ),
            call(
                "SupersetError(message='NotificationError', error_type=<SupersetErrorType.REPORT_NOTIFICATION_ERROR: 'REPORT_NOTIFICATION_ERROR'>, level=<ErrorLevel.ERROR: 'error'>, extra=None)"  # noqa: E501
            ),
        ]
    )


@patch("superset.commands.report.execute.logger")
@patch("superset.commands.report.execute.create_notification")
def test__send_with_server_errors(notification_mock, logger_mock):
    notification_content = NotificationContent(name="I am some content", header_data={})
    recipients = ["test@foo.com"]
    report_state = BaseReportState(ReportSchedule(), naive_utcnow(), uuid4())
    notification_mock.return_value.send.side_effect = NotificationError()
    with pytest.raises(ReportScheduleSystemErrorsException) as excinfo:
        report_state._send(notification_content, recipients)

    assert excinfo.errisinstance(SupersetException)
    # it logs the error
    logger_mock.warning.assert_called_with(
        "SupersetError(message='NotificationError', error_type=<SupersetErrorType.REPORT_NOTIFICATION_ERROR: 'REPORT_NOTIFICATION_ERROR'>, level=<ErrorLevel.ERROR: 'error'>, extra=None)"  # noqa: E501
    )


# ---------------------------------------------------------------------------
# Retry tests
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@with_feature_flags(ALERT_REPORTS_RETRY=True)
@patch("superset.commands.report.execute.ReportNotTriggeredErrorState._schedule_retry")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_retry_on_failure_schedules_retry(
    screenshot_mock: Mock,
    email_mock: Mock,
    schedule_retry_mock: Mock,
) -> None:
    """
    ExecuteReport Command: when retry_on_failure is enabled and the report fails,
    the state transitions to RETRYING and a retry task is enqueued with the
    correct exponential-backoff delay.
    """
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        retry_on_failure=True,
        retry_max_attempts=3,
        retry_notify_owners=False,
        retry_notify_recipients=False,
    )
    try:
        screenshot_mock.side_effect = Exception("screenshot failed")

        # Should NOT re-raise (retry path exits cleanly)
        AsyncExecuteReportScheduleCommand(
            TEST_ID, report_schedule.id, naive_utcnow()
        ).run()

        db.session.refresh(report_schedule)
        assert report_schedule.last_state == ReportState.RETRYING
        assert report_schedule.retry_attempt == 1
        # Verify delay: base=60, attempt=1 → min(60 * 2^1, 3600) = 120
        # Verify delay: base=60, attempt-1=0 → min(60 * 2^0, 3600) = 60
        schedule_retry_mock.assert_called_once_with(60)
        # No error email should be sent on the first failure (notification is
        # sent after a *retry* fails, not after the original failure)
        email_mock.assert_not_called()
    finally:
        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@with_feature_flags(ALERT_REPORTS_RETRY=True)
@patch("superset.commands.report.execute.ReportNotTriggeredErrorState._schedule_retry")
@patch("superset.commands.report.execute.BaseReportState.send_retry_notification")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
@pytest.mark.parametrize("send_failed_reports", [False, True])
def test_retry_exhausted_transitions_to_error(
    screenshot_mock: Mock,
    retry_notification_mock: Mock,
    schedule_retry_mock: Mock,
    send_failed_reports: bool,
) -> None:
    """
    ExecuteReport Command: when all retries are exhausted the state transitions
    to ERROR and exactly one recipient failure notice is selected.
    """
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        retry_on_failure=True,
        retry_max_attempts=2,
        retry_notify_owners=False,
        retry_notify_recipients=True,
        send_failed_reports=send_failed_reports,
    )
    # Pre-set retry_attempt to the max so the next execution exhausts retries.
    # Use the same timestamp for both so _is_retry_window_stale() returns False.
    # Truncate microseconds — MySQL DATETIME columns drop them, causing
    # _is_retry_window_stale() to see a mismatch after DB round-trip.
    scheduled_dttm = datetime.now(tz=timezone.utc).replace(tzinfo=None, microsecond=0)
    report_schedule.retry_attempt = 2
    report_schedule.retry_scheduled_dttm = scheduled_dttm
    report_schedule.last_state = ReportState.RETRYING
    previous_owner = str(uuid4())
    report_schedule.execution_owner = previous_owner
    db.session.commit()

    try:
        screenshot_mock.side_effect = Exception("screenshot failed")

        with (
            patch(
                "superset.commands.report.execute.BaseReportState.send_final_failure_report"
            ) as final_failure_mock,
            pytest.raises(Exception, match="screenshot failed"),
        ):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                report_schedule.id,
                scheduled_dttm,
                is_retry=True,
                expected_owner=previous_owner,
            ).run()

        db.session.refresh(report_schedule)
        assert report_schedule.last_state == ReportState.ERROR
        # Counter is reset after exhaustion
        assert report_schedule.retry_attempt == 0
        # No further retry should have been scheduled
        schedule_retry_mock.assert_not_called()
        error_message = "Failed taking a screenshot screenshot failed"
        if send_failed_reports:
            retry_notification_mock.assert_not_called()
            final_failure_mock.assert_called_once_with(error_message)
        else:
            retry_notification_mock.assert_called_once_with(2, 2, error_message)
            final_failure_mock.assert_not_called()
    finally:
        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@with_feature_flags(ALERT_REPORTS_RETRY=True)
@patch("superset.commands.report.execute.ReportNotTriggeredErrorState._schedule_retry")
@patch("superset.commands.report.execute.BaseReportState.send_final_failure_report")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_send_failed_reports_sends_to_recipients(
    screenshot_mock: Mock,
    final_failure_mock: Mock,
    schedule_retry_mock: Mock,
) -> None:
    """
    ExecuteReport Command: when send_failed_reports is True and all retries are
    exhausted, send_final_failure_report is called with the error message.
    """
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        retry_on_failure=True,
        retry_max_attempts=1,
        send_failed_reports=True,
        retry_notify_owners=False,
        retry_notify_recipients=False,
    )
    scheduled_dttm = datetime.now(tz=timezone.utc).replace(tzinfo=None, microsecond=0)
    report_schedule.retry_attempt = 1
    report_schedule.retry_scheduled_dttm = scheduled_dttm
    report_schedule.last_state = ReportState.RETRYING
    previous_owner = str(uuid4())
    report_schedule.execution_owner = previous_owner
    db.session.commit()

    try:
        screenshot_mock.side_effect = Exception("screenshot failed")

        with pytest.raises(Exception, match="screenshot failed"):
            AsyncExecuteReportScheduleCommand(
                TEST_ID,
                report_schedule.id,
                scheduled_dttm,
                is_retry=True,
                expected_owner=previous_owner,
            ).run()

        # send_final_failure_report should have been called
        final_failure_mock.assert_called_once_with(ANY)
        schedule_retry_mock.assert_not_called()
    finally:
        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@with_feature_flags(ALERT_REPORTS_RETRY=True)
@patch("superset.commands.report.execute.ReportNotTriggeredErrorState._schedule_retry")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_retrying_state_schedules_another_retry(
    screenshot_mock: Mock,
    schedule_retry_mock: Mock,
) -> None:
    """
    ExecuteReport Command: a schedule with last_state=RETRYING is routed to
    ReportNotTriggeredErrorState, which increments the counter and schedules
    another retry with the correct delay.
    """
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        retry_on_failure=True,
        retry_max_attempts=3,
        retry_notify_owners=False,
        retry_notify_recipients=False,
    )
    scheduled_dttm = datetime.now(tz=timezone.utc).replace(tzinfo=None, microsecond=0)
    report_schedule.last_state = ReportState.RETRYING
    report_schedule.retry_attempt = 1
    report_schedule.retry_scheduled_dttm = scheduled_dttm
    previous_owner = str(uuid4())
    report_schedule.execution_owner = previous_owner
    db.session.commit()

    try:
        screenshot_mock.side_effect = Exception("still failing")

        # Should not raise — still within retry budget
        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            report_schedule.id,
            scheduled_dttm,
            is_retry=True,
            expected_owner=previous_owner,
        ).run()

        db.session.refresh(report_schedule)
        assert report_schedule.last_state == ReportState.RETRYING
        assert report_schedule.retry_attempt == 2
        # Verify delay: base=60, attempt=2 → min(60 * 2^2, 3600) = 240
        # Verify delay: base=60, attempt-1=1 → min(60 * 2^1, 3600) = 120
        schedule_retry_mock.assert_called_once_with(120)
    finally:
        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@with_feature_flags(ALERT_REPORTS_RETRY=True)
@patch("superset.commands.report.execute.ReportNotTriggeredErrorState._schedule_retry")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_retry_disabled_preserves_default_error_path(
    screenshot_mock: Mock,
    email_mock: Mock,
    schedule_retry_mock: Mock,
) -> None:
    """
    ExecuteReport Command: when retry_on_failure is False (default), the
    existing error behavior is unchanged — no RETRYING state, no retry
    scheduled, the exception is re-raised normally.
    """
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        retry_on_failure=False,
    )
    try:
        screenshot_mock.side_effect = Exception("screenshot failed")

        with pytest.raises(Exception, match="screenshot failed"):
            AsyncExecuteReportScheduleCommand(
                TEST_ID, report_schedule.id, naive_utcnow()
            ).run()

        db.session.refresh(report_schedule)
        assert report_schedule.last_state == ReportState.ERROR
        assert report_schedule.retry_attempt == 0
        schedule_retry_mock.assert_not_called()
    finally:
        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@with_feature_flags(ALERT_REPORTS_RETRY=True)
@patch("superset.commands.report.execute.ReportNotTriggeredErrorState._schedule_retry")
@patch("superset.commands.report.execute.BaseReportState.send_retry_notification")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_retry_notify_owners_sends_notification(
    screenshot_mock: Mock,
    retry_notification_mock: Mock,
    schedule_retry_mock: Mock,
) -> None:
    """
    ExecuteReport Command: when retry_notify_owners is True (default) and a
    retry attempt fails, send_retry_notification is called.
    """
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        retry_on_failure=True,
        retry_max_attempts=3,
        retry_notify_owners=True,
        retry_notify_recipients=False,
    )
    # Set up as a retry attempt (current_attempt=1) so the notification fires
    scheduled_dttm = datetime.now(tz=timezone.utc).replace(tzinfo=None, microsecond=0)
    report_schedule.last_state = ReportState.RETRYING
    report_schedule.retry_attempt = 1
    report_schedule.retry_scheduled_dttm = scheduled_dttm
    previous_owner = str(uuid4())
    report_schedule.execution_owner = previous_owner
    db.session.commit()

    try:
        screenshot_mock.side_effect = Exception("screenshot failed")

        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            report_schedule.id,
            scheduled_dttm,
            is_retry=True,
            expected_owner=previous_owner,
        ).run()

        # Notification sent for the failed retry (attempt 1 of 3)
        retry_notification_mock.assert_called_once_with(1, 3, ANY)
    finally:
        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@with_feature_flags(ALERT_REPORTS_RETRY=True)
@patch("superset.commands.report.execute.ReportNotTriggeredErrorState._schedule_retry")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_new_crontab_window_skipped_while_retrying(
    screenshot_mock: Mock,
    schedule_retry_mock: Mock,
) -> None:
    """
    ExecuteReport Command: when a new crontab window fires while retries from
    a previous window are still in-flight, the execution is skipped — the
    retry chain is left undisturbed.
    """
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        retry_on_failure=True,
        retry_max_attempts=3,
        retry_notify_owners=False,
        retry_notify_recipients=False,
    )
    # Simulate: previous window set retry_attempt=2 with an old anchor
    # last_eval_dttm must be recent so the guard's timeout considers the
    # retry chain still alive (not stale/crashed).
    old_anchor = datetime(2020, 1, 1, 0, 0, 0)
    report_schedule.retry_attempt = 2
    report_schedule.retry_scheduled_dttm = old_anchor
    report_schedule.last_state = ReportState.RETRYING
    report_schedule.last_eval_dttm = datetime.now(tz=timezone.utc).replace(tzinfo=None)
    db.session.commit()

    try:
        screenshot_mock.side_effect = Exception("screenshot failed")
        # Pass a *different* scheduled_dttm (new crontab window)
        new_dttm = datetime.now(tz=timezone.utc).replace(tzinfo=None)

        AsyncExecuteReportScheduleCommand(TEST_ID, report_schedule.id, new_dttm).run()

        db.session.refresh(report_schedule)
        # Execution was skipped — state and counter are unchanged
        assert report_schedule.retry_attempt == 2
        assert report_schedule.last_state == ReportState.RETRYING
        schedule_retry_mock.assert_not_called()
        screenshot_mock.assert_not_called()
    finally:
        cleanup_report_schedule(report_schedule)


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@with_feature_flags(ALERT_REPORTS_RETRY=True)
@patch("superset.commands.report.execute.ReportNotTriggeredErrorState._schedule_retry")
@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_success_after_retry_clears_retry_state(
    screenshot_mock: Mock,
    email_mock: Mock,
    schedule_retry_mock: Mock,
) -> None:
    """
    ExecuteReport Command: when a retry attempt succeeds, the retry counter
    and scheduled_dttm are reset.
    """
    chart = db.session.query(Slice).first()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=chart,
        retry_on_failure=True,
        retry_max_attempts=3,
        retry_notify_owners=False,
        retry_notify_recipients=False,
    )
    scheduled_dttm = datetime.now(tz=timezone.utc).replace(tzinfo=None, microsecond=0)
    report_schedule.last_state = ReportState.RETRYING
    report_schedule.retry_attempt = 2
    report_schedule.retry_scheduled_dttm = scheduled_dttm
    previous_owner = str(uuid4())
    report_schedule.execution_owner = previous_owner
    db.session.commit()

    try:
        # Screenshot succeeds this time
        screenshot_mock.return_value = SCREENSHOT_FILE

        AsyncExecuteReportScheduleCommand(
            TEST_ID,
            report_schedule.id,
            scheduled_dttm,
            is_retry=True,
            expected_owner=previous_owner,
        ).run()

        db.session.refresh(report_schedule)
        assert report_schedule.last_state == ReportState.SUCCESS
        assert report_schedule.retry_attempt == 0
        assert report_schedule.retry_scheduled_dttm is None
        schedule_retry_mock.assert_not_called()
    finally:
        cleanup_report_schedule(report_schedule)


def test_is_retry_window_stale_naive_vs_aware() -> None:
    """
    _is_retry_window_stale: the comparison must work correctly when
    retry_scheduled_dttm (DB column, always naive) is compared against
    _scheduled_dttm which may be tz-aware in production.
    """
    now_naive = datetime(2026, 7, 30, 14, 0, 0)
    now_aware = datetime(2026, 7, 30, 14, 0, 0, tzinfo=timezone.utc)
    different_aware = datetime(2026, 7, 30, 15, 0, 0, tzinfo=timezone.utc)

    report_schedule = ReportSchedule(
        type=ReportScheduleType.REPORT,
        name="stale_test",
        crontab="0 * * * *",
    )
    # Simulate DB round-trip: anchor is always naive
    report_schedule.retry_scheduled_dttm = now_naive

    # Same time but tz-aware — should NOT be stale
    state = BaseReportState(report_schedule, now_aware, uuid4())
    assert not state._is_retry_window_stale()

    # Same time, both naive — should NOT be stale
    state = BaseReportState(report_schedule, now_naive, uuid4())
    assert not state._is_retry_window_stale()

    # Different time, tz-aware — should be stale
    state = BaseReportState(report_schedule, different_aware, uuid4())
    assert state._is_retry_window_stale()

    # No anchor set — should NOT be stale
    report_schedule.retry_scheduled_dttm = None
    state = BaseReportState(report_schedule, now_aware, uuid4())
    assert not state._is_retry_window_stale()


def test_get_retry_delay_exponential_backoff() -> None:
    """
    _get_retry_delay: verify exponential backoff with cap.
    base=60, cap=3600 → delay = min(60 * 2^attempt, 3600)
    """
    report_schedule = ReportSchedule(
        type=ReportScheduleType.REPORT,
        name="delay_test",
        crontab="0 9 * * *",
    )
    state = BaseReportState(report_schedule, naive_utcnow(), uuid4())
    assert state._get_retry_delay(0) == 60  # 60 * 2^0 = 60
    assert state._get_retry_delay(1) == 120  # 60 * 2^1 = 120
    assert state._get_retry_delay(2) == 240  # 60 * 2^2 = 240
    assert state._get_retry_delay(3) == 480  # 60 * 2^3 = 480
    assert state._get_retry_delay(5) == 1920  # 60 * 2^5 = 1920
    assert state._get_retry_delay(6) == 3600  # 60 * 2^6 = 3840 → capped at 3600
    assert state._get_retry_delay(10) == 3600  # still capped


@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
@pytest.mark.parametrize("report_format", [ReportDataFormat.CSV, ReportDataFormat.XLSX])
@pytest.mark.parametrize("post", [False, True])
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("retry", [False, True])
def test_scheduler_tabular_transport_timeout_records_failure(
    create_report_email_chart_with_csv: ReportSchedule,
    report_format: ReportDataFormat,
    post: bool,
    wrapped: bool,
    retry: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Socket timeouts remain task failures with one ERROR outcome and notification."""
    import socket
    from urllib.error import URLError

    from superset.commands.report.exceptions import (
        ReportScheduleCsvTimeout,
        ReportScheduleXlsxTimeout,
    )
    from superset.tasks.scheduler import execute

    schedule = create_report_email_chart_with_csv
    schedule.report_format = report_format
    schedule.chart.query_context = "{}" if post else None
    db.session.commit()
    timeout = socket.timeout("TRANSPORT_SECRET")
    error = URLError(timeout) if wrapped else timeout
    expected = (
        ReportScheduleCsvTimeout
        if report_format == ReportDataFormat.CSV
        else ReportScheduleXlsxTimeout
    )()
    caplog.set_level(logging.INFO)
    with (
        patch.dict(app.config, {"ALERT_REPORTS_CSV_REQUEST_RETRY": retry}),
        patch.object(BaseReportState, "_update_query_context"),
        patch(
            "superset.utils.csv.urllib.request.OpenerDirector.open", side_effect=error
        ) as fetch,
        patch("superset.commands.report.chart_data.time.sleep"),
        patch("superset.reports.notifications.email.send_email_smtp") as email,
        patch.object(execute, "update_state") as update_state,
    ):
        execute.push_request(id=TEST_ID)
        try:
            execute.run(schedule.id)
        finally:
            execute.pop_request()

    assert fetch.call_count == (2 if retry else 1)
    assert isinstance(fetch.call_args.args[0], str) is not post
    update_state.assert_called_once_with(state="FAILURE")
    errors = [
        record
        for record in caplog.records
        if record.name == "superset.tasks.scheduler" and record.levelno >= logging.ERROR
    ]
    assert len(errors) == 1
    assert errors[0].exc_info is not None
    assert isinstance(errors[0].exc_info[1], type(expected))
    assert "TRANSPORT_SECRET" not in caplog.text
    db.session.refresh(schedule)
    assert schedule.last_state == ReportState.ERROR
    assert_log(ReportState.ERROR, error_message=str(expected))
    assert (
        sum("report_execution_terminal" in record.message for record in caplog.records)
        == 1
    )
    email.assert_called_once()


@pytest.fixture(params=["group", "role"])
def report_edited_by_a_team(
    request: pytest.FixtureRequest,
    load_birth_names_dashboard_with_slices: None,  # noqa: F811
) -> Iterator[tuple[ReportSchedule, dict[str, User]]]:
    """A report whose only editor is a group or a role with three members."""
    people: dict[str, User] = {}
    for name in ("creator", "modifier", "bystander"):
        person = security_manager.add_user(
            f"team_{name}",
            name,
            "Test",
            f"{name}@team.org",
            security_manager.find_role("Gamma"),
            password="general",  # noqa: S106
        )
        assert person
        people[name] = person
    if request.param == "group":
        team = security_manager.add_group(
            "report_team", "Report team", "", users=list(people.values())
        )
        subject = get_or_create_group_subject(team.id)
    else:
        team = security_manager.add_role("report_team")
        for person in people.values():
            person.roles.append(team)
        subject = get_or_create_role_subject(team.id)
    assert subject
    db.session.commit()
    report_schedule = create_report_notification(
        email_target="target@email.com",
        chart=db.session.query(Slice).first(),
        editors=[subject],
    )
    report_schedule.created_by_fk = people["creator"].id
    report_schedule.changed_by_fk = people["modifier"].id
    db.session.commit()

    yield report_schedule, people

    db.session.rollback()
    cleanup_report_schedule(report_schedule)
    db.session.delete(subject)
    for person in people.values():
        person.roles = []
        person.groups = []
    db.session.flush()
    db.session.delete(team)
    UserDAO.delete(list(people.values()))
    db.session.commit()


def _failure_notice_targets(email_mock: Mock) -> list[str]:
    return sorted(sent.args[0] for sent in email_mock.call_args_list)


@patch("superset.reports.notifications.email.send_email_smtp")
@patch("superset.utils.screenshots.ChartScreenshot.get_screenshot")
def test_failed_report_notifies_authors_in_editor_team(
    screenshot_mock: Mock,
    email_mock: Mock,
    report_edited_by_a_team: tuple[ReportSchedule, dict[str, User]],
) -> None:
    """The authors hear about a failure, the other members of the team don't."""
    report_schedule, _ = report_edited_by_a_team
    screenshot_mock.side_effect = Exception("screenshot failed")

    with pytest.raises(ReportScheduleScreenshotFailedError):
        AsyncExecuteReportScheduleCommand(
            TEST_ID, report_schedule.id, naive_utcnow()
        ).run()

    assert _failure_notice_targets(email_mock) == [
        "creator@team.org",
        "modifier@team.org",
    ]


@patch("superset.reports.notifications.email.send_email_smtp")
def test_failure_notice_skips_authors_who_left_editor_team(
    email_mock: Mock,
    report_edited_by_a_team: tuple[ReportSchedule, dict[str, User]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failure details are for editors, so a former member no longer gets them."""
    report_schedule, people = report_edited_by_a_team
    people["creator"].groups = []
    people["creator"].roles = [security_manager.find_role("Gamma")]
    people["modifier"].active = False
    db.session.commit()

    BaseReportState(report_schedule, naive_utcnow(), uuid4()).send_error(
        "report", "boom"
    )

    email_mock.assert_not_called()
    assert (
        "No active editor to notify about the failure of report schedule "
        f"{report_schedule.id}"
    ) in caplog.text


@patch("superset.reports.notifications.email.send_email_smtp")
def test_failure_notice_skips_inactive_direct_editor_beside_editor_team(
    email_mock: Mock,
    report_edited_by_a_team: tuple[ReportSchedule, dict[str, User]],
) -> None:
    """A deactivated user gets nothing, even when they are an editor themselves."""
    report_schedule, people = report_edited_by_a_team
    for name in ("modifier", "bystander"):
        report_schedule.editors.append(get_or_create_user_subject(people[name].id))
    people["modifier"].active = False
    db.session.commit()

    BaseReportState(report_schedule, naive_utcnow(), uuid4()).send_error(
        "report", "boom"
    )

    assert _failure_notice_targets(email_mock) == [
        "bystander@team.org",
        "creator@team.org",
    ]


@patch("superset.reports.notifications.email.send_email_smtp")
def test_retry_notice_reaches_authors_in_editor_team(
    email_mock: Mock,
    report_edited_by_a_team: tuple[ReportSchedule, dict[str, User]],
) -> None:
    """Someone who is an editor both directly and through the team gets one email."""
    report_schedule, people = report_edited_by_a_team
    report_schedule.editors.append(get_or_create_user_subject(people["creator"].id))
    db.session.commit()

    BaseReportState(report_schedule, naive_utcnow(), uuid4()).send_retry_notification(
        1, 3, "boom"
    )

    assert _failure_notice_targets(email_mock) == [
        "creator@team.org",
        "modifier@team.org",
    ]
