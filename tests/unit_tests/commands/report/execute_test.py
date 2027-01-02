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

import io
import json  # noqa: TID251
import pickle
import time
from datetime import datetime, timedelta
from typing import Any
from unittest import mock
from unittest.mock import MagicMock, Mock, patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode
from uuid import UUID, uuid4

import pytest
import rison
from celery.exceptions import SoftTimeLimitExceeded
from PIL import Image, ImageDraw
from pytest_mock import MockerFixture

from superset.app import SupersetApp
from superset.commands.exceptions import UpdateFailedError
from superset.commands.report.exceptions import (
    ReportScheduleAlertGracePeriodError,
    ReportScheduleClientErrorsException,
    ReportScheduleCsvFailedError,
    ReportScheduleDashboardReferenceMissingError,
    ReportScheduleExecuteUnexpectedError,
    ReportScheduleExecutorAccessDeniedError,
    ReportScheduleExecutorNotFoundError,
    ReportSchedulePreviousWorkingError,
    ReportScheduleScreenshotFailedError,
    ReportScheduleScreenshotTimeout,
    ReportScheduleStateNotFoundError,
    ReportScheduleSystemErrorsException,
    ReportScheduleUnexpectedError,
    ReportScheduleWorkingTimeoutError,
    ReportScheduleXlsxFailedError,
)
from superset.commands.report.execute import (
    _should_build_execution_context,
    AsyncExecuteReportScheduleCommand,
    BaseReportState,
    log_report_delivery_phase,
    persist_owned_report_execution_terminal_error,
    ReportNotTriggeredErrorState,
    ReportScheduleStateMachine,
    ReportSuccessState,
    ReportWorkingState,
)
from superset.commands.report.execution_claim import normalize_window
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.unpaged_queries import _without_window_row_limit
from superset.daos.report import (
    REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
)
from superset.dashboards.permalink.types import DashboardPermalinkState
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorsException, SupersetException
from superset.reports.models import (
    ReportDataFormat,
    ReportRecipients,
    ReportRecipientType,
    ReportSchedule,
    ReportScheduleType,
    ReportSourceFormat,
    ReportState,
)
from superset.reports.notifications.base import BaseNotification, NotificationContent
from superset.reports.notifications.email import EmailNotification
from superset.reports.notifications.exceptions import (
    NotificationError,
    NotificationParamException,
    SlackV1NotificationError,
)
from superset.reports.notifications.slack import SlackNotification
from superset.reports.notifications.slack_channel_resolver import _match_slack_channel
from superset.reports.notifications.slack_mixin import SlackMixin
from superset.subjects.types import SubjectType
from superset.tasks.utils import naive_utcnow
from superset.utils.core import get_user, HeaderDataType, override_user
from superset.utils.report_execution import (
    ReportArtifactKind,
    ReportExecutionBudgetExceededError,
    ReportExecutionContext,
    ReportExecutionDeadline,
)
from superset.utils.screenshots import ChartScreenshot
from superset.utils.slack import (
    SlackChannel,
    SlackChannelListingClientError,
    SlackV2ProbeClientError,
    SlackV2ProbeError,
)
from tests.integration_tests.conftest import with_feature_flags


@pytest.mark.parametrize("final", [False, True])
def test_rendered_retry_messages_do_not_include_diagnostics(mocker, final):
    content = NotificationContent(
        name="Report",
        header_data={},
        url="https://example.com",
        text="private smtp diagnostic: confidential@example.com",
        retry_attempt=None if final else 1,
        retry_max_attempts=3,
    )
    email = EmailNotification(mocker.Mock(spec=ReportRecipients), content)
    for body in (email._get_content().body, SlackMixin()._get_body(content)):
        assert "confidential@example.com" not in body
        assert "private smtp" not in body
        assert "report owner" in body


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
def test_exhausting_retry_sends_only_final_notice(mocker, schedule_type):
    state = _make_state_instance(mocker, BaseReportState, schedule_type=schedule_type)
    state._report_schedule.retry_on_failure = True
    state._report_schedule.retry_attempt = 3
    state._report_schedule.send_failed_reports = True
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    retry_notice = mocker.patch.object(state, "send_retry_notification")
    final_notice = mocker.patch.object(state, "send_final_failure_report")
    retry = mocker.patch.object(state, "_schedule_retry")
    assert not state._handle_retry_or_error("failure", RuntimeError("failure"))
    retry_notice.assert_not_called()
    final_notice.assert_called_once_with("failure")
    retry.assert_not_called()


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
@pytest.mark.parametrize("send_failed_reports", [False, True])
def test_last_retry_preserves_opted_in_recipient_notice(
    mocker,
    schedule_type,
    send_failed_reports,
):
    state = _make_state_instance(
        mocker,
        ReportNotTriggeredErrorState,
        schedule_type=schedule_type,
        last_state=ReportState.RETRYING,
    )
    schedule = state._report_schedule
    schedule.retry_on_failure = True
    schedule.retry_attempt = schedule.retry_max_attempts = 1
    schedule.retry_notify_owners = False
    schedule.retry_notify_recipients = True
    schedule.send_failed_reports = send_failed_reports
    schedule.recipients = [mocker.Mock(spec=ReportRecipients)]
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.report.execute.AlertCommand.run", return_value=(True, None)
    )
    mocker.patch.object(state, "_is_retry_window_stale", return_value=False)
    mocker.patch.object(state, "send", side_effect=RuntimeError("capture failed"))
    mocker.patch.object(state, "update_report_schedule_and_log")
    mocker.patch.object(state, "is_in_error_grace_period", return_value=True)
    mocker.patch.object(state, "_get_log_data", return_value={})
    mocker.patch.object(state, "_get_url", return_value="https://example.com")
    send = mocker.patch.object(state, "_send")
    final_notice = mocker.patch.object(state, "send_final_failure_report")
    retry = mocker.patch.object(state, "_schedule_retry")

    with pytest.raises(RuntimeError, match="capture failed"):
        state.next()

    if send_failed_reports:
        final_notice.assert_called_once_with("capture failed")
        send.assert_not_called()
    else:
        final_notice.assert_not_called()
        send.assert_called_once()
        content, recipients = send.call_args.args
        assert recipients == schedule.recipients
        assert content.retry_attempt == content.retry_max_attempts == 1
    retry.assert_not_called()
    assert schedule.retry_attempt == 0


@pytest.mark.parametrize("age,expired", [(10, False), (4000, True)])
def test_working_claim_timeout_does_not_require_its_log(mocker, age, expired):
    state = _make_state_instance(
        mocker, ReportWorkingState, schedule_type=ReportScheduleType.REPORT
    )
    state._report_schedule.execution_owner = str(state._execution_id)
    state._report_schedule.last_eval_dttm = naive_utcnow() - timedelta(seconds=age)
    previous_log = mocker.Mock(end_dttm=naive_utcnow() - timedelta(days=1))
    mocker.patch(
        "superset.commands.report.execute.ReportScheduleDAO.find_last_entered_working_log",
        return_value=previous_log,
    )
    assert state.is_on_working_timeout() is expired


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
def test_rejected_capture_enters_whole_execution_retry(
    mocker: MockerFixture,
    schedule_type: ReportScheduleType,
) -> None:
    state = _make_notification_state(mocker, schedule_type=schedule_type)
    state._report_schedule.retry_on_failure = True
    state._report_schedule.retry_max_attempts = 3
    state._report_schedule.retry_attempt = 0
    state._report_schedule.retry_scheduled_dttm = None
    state._report_schedule.send_failed_reports = False
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    mocker.patch.object(state, "_is_retry_window_stale", return_value=False)
    update_log = mocker.patch.object(state, "update_report_schedule_and_log")
    schedule_retry = mocker.patch.object(state, "_schedule_retry")

    error = ReportScheduleScreenshotFailedError("blank capture rejected")

    assert state._handle_retry_or_error(str(error), error) is True
    assert state._report_schedule.retry_attempt == 1
    update_log.assert_called_once_with(
        ReportState.RETRYING,
        error_message=str(error),
    )
    schedule_retry.assert_called_once_with(60)


@pytest.mark.parametrize(
    "state_cls", [ReportNotTriggeredErrorState, ReportSuccessState]
)
@pytest.mark.parametrize("failure_phase", ["capture", "query"])
def test_alert_pre_delivery_failure_schedules_retry(
    mocker: MockerFixture, state_cls: type, failure_phase: str
) -> None:
    """Initial and previously successful alerts retry pre-delivery failures."""
    state = _make_state_instance(mocker, state_cls)
    state._report_schedule.retry_on_failure = True
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    mocker.patch.object(state, "is_in_grace_period", return_value=False)
    update = mocker.patch.object(state, "update_report_schedule_and_log")
    mocker.patch.object(state, "is_in_error_grace_period", return_value=True)
    query = mocker.patch(
        "superset.commands.report.execute.AlertCommand"
    ).return_value.run
    query.return_value = (True, "triggered")
    send = mocker.patch.object(state, "send")
    error = ReportScheduleScreenshotFailedError("invalid capture")
    if failure_phase == "capture":
        send.side_effect = error
    else:
        query.side_effect = error
    retry = mocker.patch.object(state, "_schedule_retry")
    notify = mocker.patch.object(state, "send_error")

    state.next()

    retry.assert_called_once_with(60)
    assert state._report_schedule.retry_attempt == 1
    update.assert_called_with(ReportState.RETRYING, error_message=str(error))
    notify.assert_not_called()
    if failure_phase == "query":
        send.assert_not_called()


@pytest.mark.parametrize("triggered", [False, True])
def test_alert_retry_reevaluates_condition_and_clears_retry_state(
    mocker: MockerFixture, triggered: bool
) -> None:
    """A recovered alert sends only if its freshly evaluated condition still fires."""
    state = _make_state_instance(
        mocker, ReportNotTriggeredErrorState, last_state=ReportState.RETRYING
    )
    state._report_schedule.retry_on_failure = True
    state._report_schedule.retry_attempt = 1
    state._report_schedule.retry_scheduled_dttm = state._scheduled_dttm
    query = mocker.patch(
        "superset.commands.report.execute.AlertCommand"
    ).return_value.run
    query.return_value = (triggered, "condition cleared")
    send = mocker.patch.object(state, "send")
    update = mocker.patch.object(state, "update_report_schedule_and_log")

    state.next()

    query.assert_called_once()
    assert send.call_count == int(triggered)
    assert state._report_schedule.retry_attempt == 0
    assert state._report_schedule.retry_scheduled_dttm is None
    assert update.call_args.args[0] == (
        ReportState.SUCCESS if triggered else ReportState.NOOP
    )


@pytest.mark.parametrize("enabled,opted_in", [(False, True), (True, False)])
def test_alert_retry_requires_flag_and_schedule_opt_in(
    mocker: MockerFixture, enabled: bool, opted_in: bool
) -> None:
    """Enabling alert support must not opt existing schedules in implicitly."""
    state = _make_state_instance(mocker, BaseReportState)
    state._report_schedule.retry_on_failure = opted_in
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=enabled,
    )
    retry = mocker.patch.object(state, "_schedule_retry")
    assert not state._handle_retry_or_error("failure", RuntimeError("failure"))
    retry.assert_not_called()


def test_whole_execution_retry_preserves_report_task_timeouts(
    mocker: MockerFixture,
) -> None:
    state = _make_notification_state(mocker)
    state._report_schedule.id = 11
    state._report_schedule.working_timeout = 540
    state._scheduled_dttm = datetime(2026, 9, 15, 0, 0)
    execute_task = mocker.patch("superset.tasks.scheduler.execute")
    timeout_options = mocker.patch(
        "superset.commands.report.execute.get_report_task_timeout_options",
        return_value={"soft_time_limit": 540, "time_limit": 570},
    )

    state._schedule_retry(60)

    timeout_options.assert_called_once()
    execute_task.apply_async.assert_called_once_with(
        (11, "2026-09-15T00:00:00", str(state._execution_id)),
        countdown=60,
        soft_time_limit=540,
        time_limit=570,
    )


@pytest.mark.parametrize("last_state", [ReportState.SUCCESS, ReportState.RETRYING])
@pytest.mark.parametrize("enabled", [False, True])
def test_old_retry_is_discarded_before_state_machine(
    mocker: MockerFixture,
    last_state: ReportState,
    enabled: bool,
) -> None:
    """An expired retry must not execute after a newer window starts or succeeds."""
    command = AsyncExecuteReportScheduleCommand(
        str(uuid4()),
        11,
        datetime(2026, 9, 15),
        is_retry=True,
    )
    model = mocker.Mock(spec=ReportSchedule)
    model.retry_on_failure = True
    model.last_state = last_state
    model.retry_scheduled_dttm = datetime(2026, 9, 16 if enabled else 15)
    mocker.patch.object(command, "_load_model", return_value=model)
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=enabled,
    )
    machine = mocker.patch(
        "superset.commands.report.execute.ReportScheduleStateMachine"
    )
    command.run()
    machine.assert_not_called()


@pytest.mark.parametrize("content_user_present", [False, True])
def test_attachment_free_alert_skips_permalink_precommit(
    mocker: MockerFixture, app_context: None, content_user_present: bool
) -> None:
    """An alert query must not depend on its optional dashboard permalink."""
    from superset.commands.report.execution_claim import ExecutionClaim

    command = AsyncExecuteReportScheduleCommand(str(uuid4()), 11, naive_utcnow())
    schedule = ReportSchedule(
        id=11,
        name="query-only alert",
        type=ReportScheduleType.ALERT,
        report_format=ReportDataFormat.NONE,
        dashboard_id=7,
        last_state=ReportState.NOOP,
    )
    mocker.patch.object(command, "_load_model", return_value=schedule)
    mocker.patch(
        "superset.commands.report.execute._should_build_execution_context",
        return_value=False,
    )
    mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(mocker.Mock() if content_user_present else None, "executor"),
    )
    permalink = mocker.patch.object(BaseReportState, "get_dashboard_urls")
    claim = mocker.patch(
        "superset.commands.report.execute.claim_execution",
        return_value=ExecutionClaim(ReportState.NOOP),
    )
    machine = mocker.patch(
        "superset.commands.report.execute.ReportScheduleStateMachine"
    )

    command.run()

    permalink.assert_not_called()
    claim.assert_called_once()
    machine.return_value.run.assert_called_once()


def test_report_execution_runs_with_its_report_id(
    mocker: MockerFixture, app_context: None
) -> None:
    from flask import g

    from superset.commands.report.execution_claim import ExecutionClaim

    command = AsyncExecuteReportScheduleCommand(str(uuid4()), 11, naive_utcnow())
    schedule = ReportSchedule(
        id=11,
        name="alert",
        type=ReportScheduleType.ALERT,
        report_format=ReportDataFormat.NONE,
        last_state=ReportState.NOOP,
    )
    mocker.patch.object(command, "_load_model", return_value=schedule)
    mocker.patch(
        "superset.commands.report.execute._should_build_execution_context",
        return_value=False,
    )
    mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(mocker.Mock(), "executor"),
    )
    mocker.patch(
        "superset.commands.report.execute.claim_execution",
        return_value=ExecutionClaim(ReportState.NOOP),
    )
    machine = mocker.patch(
        "superset.commands.report.execute.ReportScheduleStateMachine"
    )
    seen: list[dict[str, int] | None] = []
    machine.return_value.run.side_effect = lambda: seen.append(
        g.get("query_log_context")
    )

    command.run()

    assert seen == [{"report_id": 11}]
    assert g.get("query_log_context") is None


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
def test_partial_delivery_does_not_retry_whole_execution(
    mocker: MockerFixture, schedule_type: ReportScheduleType
) -> None:
    """Even a retry-enabled schedule must not replay a successful recipient."""
    state = _make_state_instance(mocker, BaseReportState)
    state._report_schedule.type = schedule_type
    state._report_schedule.retry_on_failure = True
    state._report_schedule.retry_attempt = 1
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    retry = mocker.patch.object(state, "_schedule_retry")
    email, slack = mocker.Mock(), mocker.Mock()
    slack.send.side_effect = NotificationError("Slack failed")
    mocker.patch(
        "superset.commands.report.execute.create_notification",
        side_effect=[email, slack],
    )
    mocker.patch.dict(
        "superset.commands.report.execute.app.config",
        {
            "ALERT_REPORTS_NOTIFICATION_DRY_RUN": False,
        },
    )
    with pytest.raises(ReportScheduleSystemErrorsException):
        state._send(
            NotificationContent(
                name="report", header_data=state._get_log_data(), text="content"
            ),
            [mocker.Mock(spec=ReportRecipients), mocker.Mock(spec=ReportRecipients)],
        )
    email.send.assert_called_once()
    slack.send.assert_called_once()
    assert not state._handle_retry_or_error("SMTP recipient refused", RuntimeError())
    retry.assert_not_called()
    assert state._report_schedule.retry_attempt == 0


@pytest.mark.parametrize("final", [True, False])
def test_retry_recipient_notifications_redact_provider_errors(
    mocker: MockerFixture,
    final: bool,
) -> None:
    """Provider diagnostics must not disclose one recipient to another."""
    state = _make_state_instance(mocker, BaseReportState)
    state._report_schedule.retry_notify_recipients = True
    state._report_schedule.recipients = [mocker.Mock(spec=ReportRecipients)]
    mocker.patch.object(state, "_get_log_data", return_value={})
    mocker.patch.object(state, "_get_url", return_value="https://example.com")
    send = mocker.patch.object(state, "_send")
    if final:
        state.send_final_failure_report("confidential diagnostic")
    else:
        state.send_retry_notification(1, 3, "confidential diagnostic")
    assert "confidential" not in send.call_args.args[0].text
    assert "diagnostic" not in send.call_args.args[0].text


@pytest.mark.parametrize("final", [True, False])
def test_failure_notices_skip_sftp_recipients(
    mocker: MockerFixture, final: bool
) -> None:
    state = _make_state_instance(mocker, BaseReportState)
    state._report_schedule.retry_notify_owners = False
    state._report_schedule.retry_notify_recipients = True
    email = ReportRecipients(type=ReportRecipientType.EMAIL)
    sftp = ReportRecipients(type=ReportRecipientType.SFTP)
    state._report_schedule.recipients = [email, sftp]
    mocker.patch.object(state, "_validate_recipients_policy")
    mocker.patch.object(state, "_get_log_data", return_value={})
    mocker.patch.object(state, "_get_url", return_value="https://example.com")
    send = mocker.patch.object(state, "_send")
    if final:
        state.send_final_failure_report("failed")
    else:
        state.send_retry_notification(1, 3, "failed")
    assert send.call_args.args[1] == [email]


def test_fenced_worker_cannot_start_delivery(mocker: MockerFixture) -> None:
    """A worker which loses ownership cannot send even a valid artifact."""
    from dataclasses import replace

    state = _make_notification_state(mocker)
    state._report_execution_context = replace(
        _active_report_context(), execution_claimed=True
    )
    query = mocker.patch(
        "superset.commands.report.execute.db.session.query"
    ).return_value.filter.return_value
    query.update.return_value = 0
    send = mocker.patch.object(state, "_send_notification")
    content = NotificationContent(
        name="report",
        header_data=state._get_log_data(),
        screenshots=[_valid_png()],
    )
    with pytest.raises(ReportSchedulePreviousWorkingError):
        state._send(content, [mocker.Mock(spec=ReportRecipients)])
    send.assert_not_called()


def test_delivery_releases_ownership_lock_before_transport(
    mocker: MockerFixture,
) -> None:
    """The CAS transaction must finish before each recipient's network I/O."""
    from dataclasses import replace

    state = _make_notification_state(mocker)
    state._report_execution_context = replace(
        _active_report_context(), execution_claimed=True
    )
    session = mocker.patch("superset.commands.report.execute.db.session")
    session.query.return_value.filter.return_value.update.return_value = 1
    events = []
    session.commit.side_effect = lambda: events.append("commit")
    mocker.patch.object(
        state, "_send_notification", side_effect=lambda *_: events.append("send")
    )
    content = NotificationContent(
        name="report", text="failure", header_data=state._get_log_data()
    )
    state._send(content, [mocker.Mock(spec=ReportRecipients) for _ in range(2)])
    assert events == ["commit", "send", "commit", "send"]
    session.query.return_value.filter.return_value.with_for_update.assert_not_called()


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
@pytest.mark.parametrize("lost_owner", [False, True])
def test_claimed_execution_fallback_without_working_log(
    mocker: MockerFixture, schedule_type: ReportScheduleType, lost_owner: bool
) -> None:
    """A rolled-back log cannot leave a durable owned claim in WORKING."""
    from dataclasses import replace

    context = replace(_active_report_context(), execution_claimed=True)
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.type = schedule_type
    schedule.execution_window = naive_utcnow()
    session = mocker.patch("superset.commands.report.execute.db.session")
    session.query.return_value.filter_by.return_value.one_or_none.return_value = (
        schedule
    )
    session.query.return_value.filter.return_value.update.return_value = (
        0 if lost_owner else 1
    )
    state = mocker.patch(
        "superset.commands.report.execute.BaseReportState"
    ).return_value
    state.is_in_error_grace_period.return_value = False
    assert persist_owned_report_execution_terminal_error(
        11, context.execution_id, "failure", "RuntimeError", context
    ) is (not lost_owner)
    if lost_owner:
        state.create_log.assert_not_called()
        state.send_error.assert_not_called()
    else:
        assert state.create_log.call_args_list[0] == mocker.call(
            "failure", log_state=ReportState.ERROR
        )
        state.send_error.assert_called_once()


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("escaped"),
        SoftTimeLimitExceeded(),
        ReportScheduleStateNotFoundError(),
    ],
)
def test_command_terminalizes_claimed_alert_and_report_on_escape(
    mocker: MockerFixture, schedule_type: ReportScheduleType, error: Exception
) -> None:
    """Both schedule types must reach the fallback after committing a claim."""
    from superset.commands.report.execution_claim import ExecutionClaim

    command = AsyncExecuteReportScheduleCommand(str(uuid4()), 11, naive_utcnow())
    schedule = ReportSchedule(
        id=11,
        name="fallback",
        type=schedule_type,
        crontab="* * * * *",
        last_state=ReportState.NOOP,
        working_timeout=600,
    )
    mocker.patch.object(command, "_load_model", return_value=schedule)
    mocker.patch(
        "superset.commands.report.execute.get_executor", return_value=(None, "admin")
    )
    mocker.patch(
        "superset.commands.report.execute.security_manager.find_user", return_value=None
    )
    mocker.patch(
        "superset.commands.report.execute.claim_execution",
        return_value=ExecutionClaim(ReportState.NOOP),
    )
    mocker.patch(
        "superset.commands.report.execute.ReportScheduleStateMachine"
    ).return_value.run.side_effect = error
    persist = mocker.patch(
        "superset.commands.report.execute.persist_owned_report_execution_terminal_error"
    )
    expected_error = (
        ReportScheduleUnexpectedError
        if isinstance(error, RuntimeError)
        else type(error)
    )
    with pytest.raises(expected_error):
        command.run()
    persist.assert_called_once()
    assert persist.call_args.args[4].execution_claimed


def test_match_slack_channel_rejects_ambiguous_casefolded_names() -> None:
    channels: list[SlackChannel] = [
        {"id": "C1", "name": "Private-Channel", "is_private": True},
        {"id": "C2", "name": "private-channel", "is_private": True},
    ]

    with pytest.raises(NotificationParamException, match="ambiguous"):
        _match_slack_channel("PRIVATE-CHANNEL", channels)


def _valid_png() -> bytes:
    """Use decodable content so delivery tests exercise the intended boundary."""
    output = io.BytesIO()
    image = Image.new("RGB", (100, 100), "white")
    ImageDraw.Draw(image).rectangle((20, 20, 80, 80), fill="navy")
    image.save(output, format="PNG")
    return output.getvalue()


@pytest.mark.parametrize("pdf", [False, True])
def test_delivery_requires_validated_artifact_bytes(mocker, pdf):
    state = _make_state_instance(mocker, BaseReportState)
    state._report_execution_context = ReportExecutionContext(
        execution_id=uuid4(),
        report_schedule_id=1,
        deadline=ReportExecutionDeadline(total_seconds=540),
    )
    output = io.BytesIO()
    Image.new("RGB", (800, 1000), "white").save(output, format="PNG")
    content = NotificationContent(
        name="Report",
        header_data={},
        pdf=b"unvalidated PDF" if pdf else None,
        screenshots=None if pdf else [output.getvalue()],
    )
    notify = mocker.patch("superset.commands.report.execute.create_notification")
    with pytest.raises(ReportScheduleScreenshotFailedError):
        state._send(content, [mocker.Mock(spec=ReportRecipients)])
    assert state._report_execution_context.capture_was_rejected
    notify.assert_not_called()


def test_pdf_assembly_validates_sources_and_binds_exact_output(
    mocker: MockerFixture,
) -> None:
    """Only the PDF assembled from validated screenshots is accepted for delivery."""
    state = _make_notification_state(mocker, report_format=ReportDataFormat.PDF)
    context = _active_report_context()
    state._report_execution_context = context
    mocker.patch.object(state, "_get_screenshots", return_value=[_valid_png()])
    pdf = state._get_pdf()
    assert pdf.startswith(b"%PDF")
    assert context.artifact_was_validated(pdf, ReportArtifactKind.PDF)
    content = NotificationContent(
        name="report", header_data=state._get_log_data(), pdf=pdf
    )
    state._assert_rendered_delivery_allowed(content)
    content.pdf = pdf + b"altered"
    with pytest.raises(ReportScheduleScreenshotFailedError):
        state._assert_rendered_delivery_allowed(content)
    assert "unvalidated_pdf" in context.capture_rejection_reasons


def test_pdf_assembly_rejects_invalid_source_before_conversion(
    mocker: MockerFixture,
) -> None:
    """A caller returning undecodable screenshot bytes cannot obtain PDF approval."""
    from superset.utils.screenshot_utils import ScreenshotBlankCaptureError

    state = _make_notification_state(mocker, report_format=ReportDataFormat.PDF)
    state._report_execution_context = _active_report_context()
    mocker.patch.object(state, "_get_screenshots", return_value=[b"invalid"])
    convert = mocker.patch(
        "superset.commands.report.execute.build_pdf_from_screenshots"
    )
    with pytest.raises(ScreenshotBlankCaptureError):
        state._get_pdf()
    convert.assert_not_called()
    assert state._report_execution_context.capture_was_rejected


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
@pytest.mark.parametrize("pdf", [False, True])
@pytest.mark.parametrize("direct", [False, True])
def test_rendered_delivery_without_context_is_blocked(
    mocker: MockerFixture, schedule_type: ReportScheduleType, pdf: bool, direct: bool
) -> None:
    """Both delivery entry points require context for alert/report attachments."""
    state = _make_notification_state(mocker, schedule_type=schedule_type)
    state._report_execution_context = None
    content = NotificationContent(
        name="report",
        header_data=_make_notification_header(),
        pdf=b"%PDF" if pdf else None,
        screenshots=None if pdf else [_valid_png()],
    )
    notify = mocker.patch("superset.commands.report.execute.create_notification")
    recipient = mocker.Mock(spec=ReportRecipients)
    if direct:
        with pytest.raises(ReportScheduleScreenshotFailedError):
            state._send_notification(content, recipient)
    else:
        with pytest.raises(ReportScheduleScreenshotFailedError):
            state._send(content, [recipient])
    notify.assert_not_called()


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
@pytest.mark.parametrize("color", ["white", "#1b1b2e", "gray", "lightblue"])
def test_uniform_attachment_is_not_delivered(
    mocker: MockerFixture, schedule_type: ReportScheduleType, color: str
) -> None:
    """Theme-independent rejection applies equally to alerts and reports."""
    state = _make_notification_state(mocker, schedule_type=schedule_type)
    state._report_execution_context = _active_report_context()
    output = io.BytesIO()
    Image.new("RGB", (800, 1000), color).save(output, format="PNG")
    notify = mocker.patch("superset.commands.report.execute.create_notification")
    with pytest.raises(ReportScheduleScreenshotFailedError):
        state._send(
            NotificationContent(
                name="report",
                header_data=_make_notification_header(),
                screenshots=[output.getvalue()],
            ),
            [mocker.Mock(spec=ReportRecipients)],
        )
    notify.assert_not_called()
    assert state._report_execution_context.capture_was_rejected


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
@pytest.mark.parametrize(
    "report_format",
    [ReportDataFormat.CSV, ReportDataFormat.XLSX, ReportDataFormat.TEXT],
)
def test_data_export_ignores_blank_query_context_image(
    mocker: MockerFixture,
    schedule_type: ReportScheduleType,
    report_format: ReportDataFormat,
) -> None:
    """Run the real bootstrap/data path without validating discarded image bytes."""
    import pandas as pd

    from superset.utils.screenshot_utils import validate_report_screenshot

    schedule = create_report_schedule(mocker)
    schedule.type = schedule_type
    schedule.report_format = report_format
    schedule.chart.query_context = None
    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._report_execution_context = _active_report_context()
    mocker.patch(
        "superset.commands.report.execute.resolve_executor_user",
        return_value=(mocker.Mock(), "executor"),
    )
    mocker.patch("superset.commands.report.execute.db.session.refresh")
    mocker.patch.object(state, "_get_url", return_value="https://example.com/chart")
    mocker.patch.object(state, "_get_chart_data_request_payload", return_value={})
    mocker.patch(
        "superset.commands.report.execute.get_url_path",
        return_value="/api/v1/chart/data",
    )
    mocker.patch("superset.commands.report.execute.machine_auth_provider_factory")
    output = io.BytesIO()
    Image.new("RGB", (800, 1000), "white").save(output, format="PNG")
    blank = output.getvalue()

    def capture(**kwargs: Any) -> bytes:
        capture_context = kwargs["report_execution_context"]
        if schedule_type == ReportScheduleType.ALERT:
            assert capture_context is None
        else:
            assert capture_context.deadline is state._report_execution_context.deadline
            assert capture_context.validate_for_delivery is False
        assert state._report_execution_context.validate_for_delivery is True
        schedule.chart.query_context = "{}"
        return blank

    capture_mock = mocker.patch(
        "superset.commands.report.execute.ChartScreenshot"
    ).return_value.get_screenshot
    capture_mock.side_effect = capture
    validate = mocker.patch(
        "superset.commands.report.execute.validate_report_screenshot",
        wraps=validate_report_screenshot,
    )
    if report_format == ReportDataFormat.TEXT:
        expected = pd.DataFrame({"value": [42]})
        mocker.patch.object(state, "_post_chart_data", return_value=b"chart data")
        mocker.patch(
            "superset.commands.report.execute.chart_data_to_dataframe",
            return_value=expected,
        )
        assert state._get_embedded_data() is expected
    else:
        mocker.patch.object(state, "_post_chart_data", return_value=b"exported data")
        result_format = (
            ChartDataResultFormat.XLSX
            if report_format == ReportDataFormat.XLSX
            else ChartDataResultFormat.CSV
        )
        assert state._get_data(result_format) == b"exported data"
    capture_mock.assert_called_once()
    validate.assert_not_called()
    assert not state._report_execution_context.capture_was_rejected
    assert not state._report_execution_context.artifact_was_validated(
        blank,
        ReportArtifactKind.SCREENSHOT,
    )
    # Discarded bootstrap bytes do not gain permission for rendered delivery.
    with pytest.raises(ReportScheduleScreenshotFailedError):
        state._assert_rendered_delivery_allowed(
            NotificationContent(
                name="report",
                header_data=_make_notification_header(),
                screenshots=[blank],
            )
        )


@pytest.mark.parametrize("pdf", [False, True])
def test_repeated_delivery_checks_analyze_identical_image_once(
    mocker: MockerFixture, pdf: bool
) -> None:
    """Hash checks retain per-recipient protection without repeated pixel scans."""
    from superset.utils import screenshot_utils

    state = _make_notification_state(mocker)
    context = _active_report_context()
    state._report_execution_context = context
    image = _valid_png()
    metrics = mocker.spy(screenshot_utils, "get_screenshot_blankness_metrics")
    state._validate_screenshot(image)
    mocker.patch.object(state, "_get_screenshots", return_value=[image])
    content = NotificationContent(
        name="report",
        header_data=_make_notification_header(),
        pdf=state._get_pdf() if pdf else None,
        screenshots=None if pdf else [image],
    )
    for _ in range(3):
        state._assert_rendered_delivery_allowed(content)
    metrics.assert_called_once()
    context.reject_capture("later_stage_failed")
    with pytest.raises(ReportScheduleScreenshotFailedError):
        state._assert_rendered_delivery_allowed(content)


def test_changed_png_is_revalidated_between_recipients(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """Caching cannot authorize substituted image bytes for a later recipient."""
    from superset.utils import screenshot_utils

    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    state = _make_notification_state(mocker)
    state._report_execution_context = _active_report_context()
    content = NotificationContent(
        name="report",
        header_data=_make_notification_header(),
        screenshots=[_valid_png()],
    )
    output = io.BytesIO()
    Image.new("RGB", (800, 1000), "white").save(output, format="PNG")
    metrics = mocker.spy(screenshot_utils, "get_screenshot_blankness_metrics")
    notification = mocker.patch("superset.commands.report.execute.create_notification")

    def substitute() -> None:
        content.screenshots = [output.getvalue()]

    notification.return_value.send.side_effect = substitute
    with pytest.raises(ReportScheduleSystemErrorsException, match="perceptually blank"):
        state._send(content, [mocker.Mock(spec=ReportRecipients) for _ in range(2)])
    notification.assert_called_once()
    notification.return_value.send.assert_called_once()
    assert metrics.call_count == 2
    assert state._report_execution_context.capture_was_rejected


def test_validation_cache_does_not_clear_prior_rejection() -> None:
    """Even an approved image cannot clear rejection recorded by another stage."""
    from superset.utils.screenshot_utils import (
        ScreenshotBlankCaptureError,
        validate_report_screenshot,
    )

    context = _active_report_context()
    image = _valid_png()
    validate_report_screenshot(image, context)
    context.reject_capture("another_tile_failed")
    with pytest.raises(ScreenshotBlankCaptureError, match="already rejected"):
        validate_report_screenshot(image, context)


def _make_mock_editors(mocker: MockerFixture, user_ids: list[int]) -> list[Mock]:
    """Create mock editor subjects with user-type attributes."""
    editors = []
    for uid in user_ids:
        editor = mocker.Mock()
        editor.type = SubjectType.USER
        mock_user = mocker.Mock()
        mock_user.id = uid
        mock_user.email = f"user{uid}@example.com"
        editor.user = mock_user
        editors.append(editor)
    return editors


def _make_notification_header() -> HeaderDataType:
    """Build the minimum complete report header used by notification tests."""
    return {
        "notification_format": "TEXT",
        "notification_type": "Report",
        "editors": [],
        "notification_source": None,
        "chart_id": None,
        "dashboard_id": None,
        "slack_channels": None,
        "execution_id": "execution_id_example",
    }


def test_log_data_with_chart(mocker: MockerFixture) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = True
    mock_report_schedule.chart_id = 123
    mock_report_schedule.dashboard_id = None
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: HeaderDataType = class_instance._get_log_data()

    expected_result: HeaderDataType = {
        "notification_type": "report_type",
        "notification_source": ReportSourceFormat.CHART,
        "notification_format": "report_format",
        "chart_id": 123,
        "dashboard_id": None,
        "editors": [1, 2],
        "slack_channels": None,
        "execution_id": "execution_id_example",
    }

    assert result == expected_result


def test_log_data_with_dashboard(mocker: MockerFixture) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: HeaderDataType = class_instance._get_log_data()

    expected_result: HeaderDataType = {
        "notification_type": "report_type",
        "notification_source": ReportSourceFormat.DASHBOARD,
        "notification_format": "report_format",
        "chart_id": None,
        "dashboard_id": 123,
        "editors": [1, 2],
        "slack_channels": None,
        "execution_id": "execution_id_example",
    }

    assert result == expected_result


def test_log_data_with_email_recipients(mocker: MockerFixture) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    mock_report_schedule.recipients = [
        mocker.Mock(type=ReportRecipientType.EMAIL, recipient_config_json="email_1"),
        mocker.Mock(type=ReportRecipientType.EMAIL, recipient_config_json="email_2"),
    ]

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: HeaderDataType = class_instance._get_log_data()

    expected_result: HeaderDataType = {
        "notification_type": "report_type",
        "notification_source": ReportSourceFormat.DASHBOARD,
        "notification_format": "report_format",
        "chart_id": None,
        "dashboard_id": 123,
        "editors": [1, 2],
        "slack_channels": [],
        "execution_id": "execution_id_example",
    }

    assert result == expected_result


def test_log_data_with_slack_recipients(mocker: MockerFixture) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    mock_report_schedule.recipients = [
        mocker.Mock(type=ReportRecipientType.SLACK, recipient_config_json="channel_1"),
        mocker.Mock(type=ReportRecipientType.SLACK, recipient_config_json="channel_2"),
    ]

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: HeaderDataType = class_instance._get_log_data()

    expected_result: HeaderDataType = {
        "notification_type": "report_type",
        "notification_source": ReportSourceFormat.DASHBOARD,
        "notification_format": "report_format",
        "chart_id": None,
        "dashboard_id": 123,
        "editors": [1, 2],
        "slack_channels": ["channel_1", "channel_2"],
        "execution_id": "execution_id_example",
    }

    assert result == expected_result


def test_log_data_no_editors(mocker: MockerFixture) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = []
    mock_report_schedule.recipients = [
        mocker.Mock(type=ReportRecipientType.SLACK, recipient_config_json="channel_1"),
        mocker.Mock(type=ReportRecipientType.SLACK, recipient_config_json="channel_2"),
    ]

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: HeaderDataType = class_instance._get_log_data()

    expected_result: HeaderDataType = {
        "notification_type": "report_type",
        "notification_source": ReportSourceFormat.DASHBOARD,
        "notification_format": "report_format",
        "chart_id": None,
        "dashboard_id": 123,
        "editors": [],
        "slack_channels": ["channel_1", "channel_2"],
        "execution_id": "execution_id_example",
    }

    assert result == expected_result


def test_log_data_with_missing_values(mocker: MockerFixture) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = None
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = None
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = [
        mocker.Mock(type=ReportRecipientType.SLACK, recipient_config_json="channel_1"),
        mocker.Mock(
            type=ReportRecipientType.SLACKV2, recipient_config_json="channel_2"
        ),
    ]

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: HeaderDataType = class_instance._get_log_data()

    expected_result: HeaderDataType = {
        "notification_type": "report_type",
        "notification_source": ReportSourceFormat.DASHBOARD,
        "notification_format": "report_format",
        "chart_id": None,
        "dashboard_id": None,
        "editors": [1, 2],
        "slack_channels": ["channel_1", "channel_2"],
        "execution_id": "execution_id_example",
    }

    assert result == expected_result


@pytest.mark.parametrize(
    "anchors, permalink_side_effect, expected_paths",
    [
        # Test user select multiple tabs to export in a dashboard report
        (
            ["mock_tab_anchor_1", "mock_tab_anchor_2"],
            ["url1", "url2"],
            [
                "dashboard/p/url1/?force=false",
                "dashboard/p/url2/?force=false",
            ],
        ),
        # Test user select one tab to export in a dashboard report
        (
            "mock_tab_anchor_1",
            ["url1"],
            ["dashboard/p/url1/?force=false"],
        ),
        # Test JSON scalar string anchor falls back to single tab
        (
            json.dumps("mock_tab_anchor_1"),
            ["url1"],
            ["dashboard/p/url1/?force=false"],
        ),
        # Regression: a non-string anchor (extra is an untyped marshmallow
        # Dict, so anchor may be any JSON value) makes json.loads raise a raw
        # TypeError, not JSONDecodeError. It must be caught and fall back to a
        # single-tab permalink rather than crashing the report job (#44404
        # follow-up).
        (
            42,
            ["url1"],
            ["dashboard/p/url1/?force=false"],
        ),
    ],
)
@patch(
    "superset.commands.dashboard.permalink.create.CreateDashboardPermalinkCommand.run"
)
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_with_multiple_tabs(
    mock_run, mocker: MockerFixture, anchors, permalink_side_effect, expected_paths, app
) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = False
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": json.dumps(anchors) if isinstance(anchors, list) else anchors,
            "dataMask": None,
            "activeTabs": None,
            "urlParams": None,
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore
        "()",
        [],
    )

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule
    mock_run.side_effect = permalink_side_effect

    result: list[str] = class_instance.get_dashboard_urls()

    # Build expected URIs using the app's configured WEBDRIVER_BASEURL
    # Use urljoin to handle proper URL joining (handles double slashes)
    import urllib.parse

    base_url = app.config.get("WEBDRIVER_BASEURL", "http://0.0.0.0:8080/")
    expected_uris = [urllib.parse.urljoin(base_url, path) for path in expected_paths]
    assert result == expected_uris


@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_dashboard_urls_with_exporting_dashboard_only(
    mocker: MockerFixture,
) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = False
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": "",
            "dataMask": None,
            "activeTabs": None,
            "urlParams": None,
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore
        "()",
        [],
    )
    mock_dashboard = mocker.MagicMock()
    mock_dashboard.uuid = UUID("12345678-1234-1234-1234-123456789abc")
    mock_report_schedule.dashboard = mock_dashboard

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: list[str] = class_instance.get_dashboard_urls()

    assert len(result) == 1
    assert "/dashboard/p/" not in result[0]
    assert "12345678-1234-1234-1234-123456789abc" in result[0]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_dashboard_urls_empty_dashboard_state_skips_permalink(
    mock_permalink_cls,
    mocker: MockerFixture,
) -> None:
    """When both ALERT_REPORT_TABS and ALERT_REPORTS_FILTER are enabled but the
    report has no tab or filter configured, get_dashboard_urls() must return
    a plain dashboard URL and must not create a permalink.  A permalink with
    nothing to encode causes a server-side redirect that fails the Playwright
    screenshot (domcontentloaded timeout)."""
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.force_screenshot = False
    mock_report_schedule.extra = {"dashboard": {}}
    mock_report_schedule.get_native_filters_params.return_value = ("()", [])  # type: ignore

    mock_dashboard = mocker.MagicMock()
    mock_dashboard.uuid = UUID("12345678-1234-1234-1234-123456789abc")
    mock_report_schedule.dashboard = mock_dashboard

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: list[str] = class_instance.get_dashboard_urls()

    mock_permalink_cls.assert_not_called()
    assert len(result) == 1
    assert "/dashboard/p/" not in result[0]
    assert "12345678-1234-1234-1234-123456789abc" in result[0]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_url_params_only_creates_permalink(
    mock_permalink_cls,
    mocker: MockerFixture,
) -> None:
    """When the dashboard state carries no anchor and no native filters but
    does carry meaningful urlParams (e.g. standalone=true), get_dashboard_urls()
    must still build a permalink so that state survives in the screenshot,
    rather than falling through to the plain dashboard URL."""
    mock_permalink_cls.return_value.run.return_value = "key1"
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.force_screenshot = False
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": "",
            "dataMask": None,
            "activeTabs": None,
            "urlParams": [["standalone", "true"]],
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = ("()", [])  # type: ignore

    mock_dashboard = mocker.MagicMock()
    mock_dashboard.uuid = UUID("12345678-1234-1234-1234-123456789abc")
    mock_report_schedule.dashboard = mock_dashboard

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: list[str] = class_instance.get_dashboard_urls()

    mock_permalink_cls.assert_called_once()
    state = mock_permalink_cls.call_args.kwargs["state"]
    assert ["standalone", "true"] in state["urlParams"]
    assert len(result) == 1
    assert "/dashboard/p/" in result[0]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_with_filters_and_tabs(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = False
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    native_filter_rison = "(NATIVE_FILTER-1:(filterType:filter_select))"
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": json.dumps(["TAB-1", "TAB-2"]),
            "dataMask": {"NATIVE_FILTER-1": {"filterState": {"value": ["Sales"]}}},
            "activeTabs": ["TAB-1", "TAB-2"],
            "urlParams": None,
            "nativeFilters": [  # type: ignore[typeddict-unknown-key]
                {
                    "nativeFilterId": "NATIVE_FILTER-1",
                    "filterType": "filter_select",
                    "columnName": "department",
                    "filterValues": ["Sales"],
                }
            ],
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore[attr-defined]
        native_filter_rison,
        [],
    )
    mock_permalink_cls.return_value.run.side_effect = ["key1", "key2"]

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: list[str] = class_instance.get_dashboard_urls()

    import urllib.parse

    base_url = app.config.get("WEBDRIVER_BASEURL", "http://0.0.0.0:8080/")
    assert result == [
        urllib.parse.urljoin(base_url, "dashboard/p/key1/?force=false"),
        urllib.parse.urljoin(base_url, "dashboard/p/key2/?force=false"),
    ]
    mock_report_schedule.get_native_filters_params.assert_called_once()  # type: ignore[attr-defined]
    assert mock_permalink_cls.call_count == 2
    for call in mock_permalink_cls.call_args_list:
        state = call.kwargs["state"]
        assert state["urlParams"] == [["native_filters", native_filter_rison]]
    assert mock_permalink_cls.call_args_list[0].kwargs["state"]["anchor"] == "TAB-1"
    assert mock_permalink_cls.call_args_list[1].kwargs["state"]["anchor"] == "TAB-2"


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_with_filters_and_tabs_preserves_existing_url_params(
    mock_permalink_cls,
    mocker: MockerFixture,
) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    native_filter_rison = "(NATIVE_FILTER-1:(filterType:filter_select))"
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": json.dumps(["TAB-1", "TAB-2"]),
            "dataMask": {"NATIVE_FILTER-1": {"filterState": {"value": ["Sales"]}}},
            "activeTabs": ["TAB-1", "TAB-2"],
            "urlParams": [("standalone", "true"), ("show_filters", "0")],
            "nativeFilters": [  # type: ignore[typeddict-unknown-key]
                {
                    "nativeFilterId": "NATIVE_FILTER-1",
                    "filterType": "filter_select",
                    "columnName": "department",
                    "filterValues": ["Sales"],
                }
            ],
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore[attr-defined]
        native_filter_rison,
        [],
    )
    mock_permalink_cls.return_value.run.side_effect = ["key1", "key2"]

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    class_instance.get_dashboard_urls()

    for call in mock_permalink_cls.call_args_list:
        state = call.kwargs["state"]
        assert state["urlParams"] == [
            ["standalone", "true"],
            ["show_filters", "0"],
            ["native_filters", native_filter_rison],
        ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_with_filters_and_tabs_deduplicates_stale_native_filters(
    mock_permalink_cls,
    mocker: MockerFixture,
) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    native_filter_rison = "(NATIVE_FILTER-1:(new:value))"
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": json.dumps(["TAB-1", "TAB-2"]),
            "dataMask": {},
            "activeTabs": ["TAB-1", "TAB-2"],
            "urlParams": [
                ("standalone", "true"),
                ("native_filters", "(old:stale_value)"),
            ],
            "nativeFilters": [],  # type: ignore[typeddict-unknown-key]
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore[attr-defined]
        native_filter_rison,
        [],
    )
    mock_permalink_cls.return_value.run.side_effect = ["key1", "key2"]

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    class_instance.get_dashboard_urls()

    for call in mock_permalink_cls.call_args_list:
        state = call.kwargs["state"]
        assert state["urlParams"] == [
            ["standalone", "true"],
            ["native_filters", native_filter_rison],
        ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_with_filters_no_tabs(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = False
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    native_filter_rison = "(NATIVE_FILTER-1:(filterType:filter_select))"
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": "",
            "dataMask": {"NATIVE_FILTER-1": {"filterState": {"value": ["Sales"]}}},
            "activeTabs": None,
            "urlParams": None,
            "nativeFilters": [  # type: ignore[typeddict-unknown-key]
                {
                    "nativeFilterId": "NATIVE_FILTER-1",
                    "filterType": "filter_select",
                    "columnName": "department",
                    "filterValues": ["Sales"],
                }
            ],
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore[attr-defined]
        native_filter_rison,
        [],
    )
    mock_permalink_cls.return_value.run.return_value = "key1"

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    result: list[str] = class_instance.get_dashboard_urls()

    import urllib.parse

    base_url = app.config.get("WEBDRIVER_BASEURL", "http://0.0.0.0:8080/")
    assert result == [
        urllib.parse.urljoin(base_url, "dashboard/p/key1/?force=false"),
    ]
    mock_report_schedule.get_native_filters_params.assert_called_once()  # type: ignore[attr-defined]
    assert mock_permalink_cls.call_count == 1
    state = mock_permalink_cls.call_args_list[0].kwargs["state"]
    assert state["urlParams"] == [["native_filters", native_filter_rison]]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_preserves_existing_url_params(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    """Existing urlParams (e.g. standalone) must survive native_filters merge."""
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    native_filter_rison = "(NATIVE_FILTER-1:(filterType:filter_select))"
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": "",
            "dataMask": {},
            "activeTabs": None,
            "urlParams": [("standalone", "true"), ("show_filters", "0")],
            "nativeFilters": [  # type: ignore[typeddict-unknown-key]
                {
                    "nativeFilterId": "NATIVE_FILTER-1",
                    "filterType": "filter_select",
                    "columnName": "dept",
                    "filterValues": ["Sales"],
                }
            ],
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore[attr-defined]
        native_filter_rison,
        [],
    )
    mock_permalink_cls.return_value.run.return_value = "key1"

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    class_instance.get_dashboard_urls()

    state = mock_permalink_cls.call_args_list[0].kwargs["state"]
    assert state["urlParams"] == [
        ["standalone", "true"],
        ["show_filters", "0"],
        ["native_filters", native_filter_rison],
    ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_deduplicates_stale_native_filters(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    """A stale native_filters entry in urlParams is replaced, not duplicated."""
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    native_filter_rison = "(NATIVE_FILTER-1:(new:value))"
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": "",
            "dataMask": {},
            "activeTabs": None,
            "urlParams": [
                ("standalone", "true"),
                ("native_filters", "(old:stale_value)"),
            ],
            "nativeFilters": [],  # type: ignore[typeddict-unknown-key]
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore[attr-defined]
        native_filter_rison,
        [],
    )
    mock_permalink_cls.return_value.run.return_value = "key1"

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    class_instance.get_dashboard_urls()

    state = mock_permalink_cls.call_args_list[0].kwargs["state"]
    assert state["urlParams"] == [
        ["standalone", "true"],
        ["native_filters", native_filter_rison],
    ]


@patch(
    "superset.commands.dashboard.permalink.create.CreateDashboardPermalinkCommand.run"
)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_tab_urls(
    mock_run,
    mocker: MockerFixture,
    app,
) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = False

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule
    mock_run.side_effect = ["uri1", "uri2"]
    tab_anchors = ["1", "2"]
    result: list[str] = class_instance._get_tabs_urls(tab_anchors)
    import urllib.parse

    base_url = app.config.get("WEBDRIVER_BASEURL", "http://0.0.0.0:8080/")
    assert result == [
        urllib.parse.urljoin(base_url, "dashboard/p/uri1/?force=false"),
        urllib.parse.urljoin(base_url, "dashboard/p/uri2/?force=false"),
    ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_multitab_preserves_url_params(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    """Multi-tab fan-out must preserve dashboard_state.urlParams (e.g. standalone)
    and replace any pre-existing native_filters entry with the report's value —
    matching the single-tab branch's merge semantics."""
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = _make_mock_editors(mocker, [1, 2])
    mock_report_schedule.recipients = []
    native_filter_rison = "(NATIVE_FILTER-1:(filterType:filter_select))"
    # Use list-of-lists (not tuples) — extra_json deserializes urlParams from
    # JSON arrays. Includes a stale native_filters entry to exercise the
    # dedup-then-append step in the merge.
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": json.dumps(["TAB-1", "TAB-2"]),
            "urlParams": [
                ["standalone", "true"],
                ["native_filters", "(STALE_FILTER:(filterType:filter_select))"],
                ["show_filters", "0"],
            ],
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore[attr-defined]
        native_filter_rison,
        [],
    )
    mock_permalink_cls.return_value.run.side_effect = ["key1", "key2"]

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    class_instance.get_dashboard_urls()

    assert mock_permalink_cls.call_count == 2
    for idx, expected_anchor in enumerate(["TAB-1", "TAB-2"]):
        state = mock_permalink_cls.call_args_list[idx].kwargs["state"]
        # Stale native_filters is replaced (not duplicated); other params
        # survive in their original order; report's native_filters appended.
        assert state["urlParams"] == [
            ["standalone", "true"],
            ["show_filters", "0"],
            ["native_filters", native_filter_rison],
        ]
        # Each per-tab permalink targets exactly that tab.
        assert state["anchor"] == expected_anchor


@patch(
    "superset.commands.dashboard.permalink.create.CreateDashboardPermalinkCommand.run"
)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_tab_url(
    mock_run,
    mocker: MockerFixture,
    app,
) -> None:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = False

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule
    mock_run.return_value = "uri"
    dashboard_state = DashboardPermalinkState(
        anchor="1",
        dataMask=None,
        activeTabs=None,
        urlParams=None,
    )
    result: str = class_instance._get_tab_url(dashboard_state)
    import urllib.parse

    base_url = app.config.get("WEBDRIVER_BASEURL", "http://0.0.0.0:8080/")
    assert result == urllib.parse.urljoin(base_url, "dashboard/p/uri/?force=false")


@patch(
    "superset.commands.dashboard.permalink.create.CreateDashboardPermalinkCommand.run"
)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_tab_url_propagates_force_screenshot(
    mock_run,
    mocker: MockerFixture,
    app,
) -> None:
    """``_get_tab_url`` must propagate ``force_screenshot`` the same way
    ``_get_url`` already does for chart and plain-dashboard reports, so
    "Ignore cache when generating report" also bypasses cache on the
    dashboard-tab permalink path (#38672)."""
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = True

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule
    mock_run.return_value = "uri"
    dashboard_state = DashboardPermalinkState(
        anchor="1",
        dataMask=None,
        activeTabs=None,
        urlParams=None,
    )
    result: str = class_instance._get_tab_url(dashboard_state)
    import urllib.parse

    base_url = app.config.get("WEBDRIVER_BASEURL", "http://0.0.0.0:8080/")
    assert result == urllib.parse.urljoin(base_url, "dashboard/p/uri/?force=true")


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@pytest.mark.usefixtures("resolvable_executor")
def test_get_tab_url_strips_stale_force_urlparam(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    """A stale ``force`` entry already stored in ``urlParams`` (e.g. carried
    over from a previously-saved dashboard state) must not shadow the
    report's own ``force`` query param: ``Superset.dashboard_permalink``
    appends stored ``urlParams`` before its own query string, and
    ``request.args.get`` reads the first match, so a leftover
    ``force=false`` would silently defeat ``force_screenshot=True``."""
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = True

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule
    mock_permalink_cls.return_value.run.return_value = "uri"
    dashboard_state = DashboardPermalinkState(
        anchor="1",
        dataMask=None,
        activeTabs=None,
        urlParams=[["force", "false"], ["standalone", "true"]],
    )
    result: str = class_instance._get_tab_url(dashboard_state)

    # The stale "force" entry is dropped from the state passed to the
    # permalink command; other params are preserved.
    persisted_state = mock_permalink_cls.call_args.kwargs["state"]
    assert persisted_state["urlParams"] == [["standalone", "true"]]

    import urllib.parse

    base_url = app.config.get("WEBDRIVER_BASEURL", "http://0.0.0.0:8080/")
    assert result == urllib.parse.urljoin(base_url, "dashboard/p/uri/?force=true")


@patch("superset.commands.report.execute.db.session")
@patch(
    "superset.commands.dashboard.permalink.create.CreateDashboardPermalinkCommand.run"
)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_tab_url_commits_permalink_before_returning(
    mock_run,
    mock_session,
    mocker: MockerFixture,
    app,
) -> None:
    """Regression test for #40996.

    The report-generation flow runs inside an outer ``@transaction`` block,
    so ``CreateDashboardPermalinkCommand``'s inner ``@transaction`` decorator
    skips its own commit and leaves the permalink row flushed but uncommitted.
    Playwright then opens the permalink on a separate database connection and
    404s. ``_get_tab_url`` must therefore commit explicitly **after** the
    permalink command returns so the row is visible across connections.
    """
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.dashboard_id = 123

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule
    mock_run.return_value = "uri"
    dashboard_state = DashboardPermalinkState(
        anchor="1",
        dataMask=None,
        activeTabs=None,
        urlParams=None,
    )

    class_instance._get_tab_url(dashboard_state)

    mock_run.assert_called_once()
    mock_session.commit.assert_called_once()


@patch(
    "superset.commands.dashboard.permalink.create.CreateDashboardPermalinkCommand.run"
)
@with_feature_flags(ALERT_REPORT_TABS=False)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_native_filters_without_tabs(
    mock_run,
    mocker: MockerFixture,
    app,
) -> None:
    """Native filters should be applied even when ALERT_REPORT_TABS is disabled."""
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = False
    extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "NATIVE_FILTER-abc",
                    "filterType": "filter_select",
                    "columnName": "col1",
                    "filterValues": ["val1"],
                }
            ]
        }
    }
    mock_report_schedule.extra = extra  # type: ignore[assignment]
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore
        "(NATIVE_FILTER-abc:!(val1))",
        [],
    )

    mock_dashboard = mocker.MagicMock()
    mock_dashboard.uuid = UUID("12345678-1234-1234-1234-123456789abc")
    mock_report_schedule.dashboard = mock_dashboard

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule
    mock_run.return_value = "permalink_key"

    result: list[str] = class_instance.get_dashboard_urls()

    assert len(result) == 1
    assert "permalink_key" in result[0]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=False)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_dashboard_urls_flag_off_preserves_url_params(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    """The post-``if``-block fall-through in ``get_dashboard_urls`` must
    honor any urlParams set in ``extra.dashboard`` (e.g. via API) — same
    merge semantics as the protected branch.

    Reachability: only when ``dashboard_state`` is falsy OR
    ``ALERT_REPORT_TABS=False``. The flag-on / no-anchor case lands in
    the single-tab merge at L290-306, not here.
    """
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    native_filter_rison = "(NATIVE_FILTER-abc:!(val1))"
    mock_report_schedule.extra = {
        "dashboard": {
            "urlParams": [
                ["standalone", "true"],
                ["native_filters", "(STALE_FILTER:!(stale))"],
                ["show_filters", "0"],
            ],
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore[attr-defined]
        native_filter_rison,
        [],
    )

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule
    mock_permalink_cls.return_value.run.return_value = "permalink_key"

    class_instance.get_dashboard_urls()

    state = mock_permalink_cls.call_args_list[0].kwargs["state"]
    # Stale native_filters replaced; existing params survive in order;
    # report's native_filters appended.
    assert state["urlParams"] == [
        ["standalone", "true"],
        ["show_filters", "0"],
        ["native_filters", native_filter_rison],
    ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@pytest.mark.parametrize("tabs_enabled", [True, False])
def test_get_dashboard_urls_native_filters_needing_quotes_round_trip(
    mock_permalink_cls,
    tabs_enabled: bool,
    mocker: MockerFixture,
    app,
) -> None:
    """Filters whose rison needs quoting must reach the permalink state raw, so
    the redirect's single URL-encoding is decoded exactly once by the browser."""
    report_schedule = ReportSchedule()
    report_schedule.chart = None
    report_schedule.chart_id = None
    report_schedule.dashboard_id = 123
    report_schedule.dashboard = mocker.MagicMock(
        uuid=UUID("12345678-1234-1234-1234-123456789abc")
    )
    native_filters: list[dict[str, Any]] = [
        {
            "nativeFilterId": "NATIVE_FILTER-text",
            "filterType": "filter_select",
            "columnName": "region",
            "filterValues": ["North America", "O'Brien", "a,b"],
        },
        {
            "nativeFilterId": "NATIVE_FILTER-range",
            "filterType": "filter_range",
            "columnName": "num",
            "filterValues": [3000, 5000],
        },
        {
            "nativeFilterId": "NATIVE_FILTER-time",
            "filterType": "filter_time",
            "columnName": "ds",
            "filterValues": ["2004-01-01 : 2005-01-01"],
        },
    ]
    extra: dict[str, Any] = {"dashboard": {"nativeFilters": native_filters}}
    report_schedule.extra = extra  # type: ignore[assignment]
    mock_permalink_cls.return_value.run.return_value = "permalink_key"

    state_obj = BaseReportState(report_schedule, "January 1, 2021", "execution_id")
    with (
        app.test_request_context(),
        mock.patch("superset.commands.report.execute.db"),
        mock.patch.object(
            BaseReportState, "_raise_for_executor_dashboard_access", return_value=None
        ),
    ):
        from superset.extensions import feature_flag_manager  # noqa: PLC0415

        with mock.patch.object(
            feature_flag_manager,
            "is_feature_enabled",
            side_effect=lambda flag: tabs_enabled and flag == "ALERT_REPORT_TABS",
        ):
            urls = state_obj.get_dashboard_urls()

    assert len(urls) == 1
    assert state_obj._execution_warnings == []
    url_params: list[list[str]] = mock_permalink_cls.call_args_list[0].kwargs["state"][
        "urlParams"
    ]
    (key, value) = next(p for p in url_params if p[0] == "native_filters")
    assert key == "native_filters"
    assert "%27" not in value
    query = urlencode([(key, value)])
    decoded: dict[str, Any] = rison.loads(parse_qs(query)[key][0])
    assert set(decoded) == {f["nativeFilterId"] for f in native_filters}
    assert decoded["NATIVE_FILTER-text"]["filterState"]["value"] == [
        "North America",
        "O'Brien",
        "a,b",
    ]
    assert decoded["NATIVE_FILTER-time"]["filterState"]["value"] == (
        "2004-01-01 : 2005-01-01"
    )


def create_report_schedule(
    mocker: MockerFixture,
    custom_width: int | None = None,
    custom_height: int | None = None,
) -> ReportSchedule:
    """Helper function to create a ReportSchedule instance with specified dimensions."""
    schedule = ReportSchedule()
    schedule.type = ReportScheduleType.REPORT
    schedule.name = "Test Report"
    schedule.description = "Test Description"
    schedule.chart = mocker.MagicMock()
    schedule.chart.id = 1
    schedule.dashboard = None
    schedule.database = None
    schedule.custom_width = custom_width
    schedule.custom_height = custom_height
    return schedule


@pytest.mark.parametrize("row_limit", [500000, "250000"])
@pytest.mark.parametrize(
    "result_format", [ChartDataResultFormat.CSV, ChartDataResultFormat.XLSX]
)
def test_get_chart_data_request_payload_prepares_server_paginated_export(
    mocker: MockerFixture,
    row_limit: int | str,
    result_format: ChartDataResultFormat,
) -> None:
    """Server-paginated exports should use the configured row limit."""
    report_state: BaseReportState = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_schedule.force_screenshot = True
    report_state._report_schedule.chart.query_context = json.dumps(
        {
            "queries": [
                {"row_limit": 25, "row_offset": 25},
                {"is_rowcount": True, "row_limit": 1000, "row_offset": 0},
                {"row_limit": 0, "row_offset": 0, "metrics": ["count"]},
            ],
            "form_data": {
                "server_pagination": True,
                "server_page_length": 25,
                "row_limit": row_limit,
            },
            "result_format": "json",
            "result_type": "full",
        }
    )

    payload: dict[str, Any] = report_state._get_chart_data_request_payload(
        result_format
    )

    assert payload["result_format"] == result_format.value
    assert payload["result_type"] == ChartDataResultType.POST_PROCESSED.value
    assert payload["force"] is True
    assert payload["queries"][0]["row_limit"] == row_limit
    assert payload["queries"][0]["row_offset"] == 0
    assert len(payload["queries"]) == 2
    assert all(not query.get("is_rowcount") for query in payload["queries"])
    assert payload["queries"][1]["metrics"] == ["count"]
    assert payload["form_data"]["result_format"] == result_format.value
    assert (
        payload["form_data"]["result_type"] == ChartDataResultType.POST_PROCESSED.value
    )
    assert payload["form_data"]["force"] is True


def test_report_replay_strips_the_window_only_from_contribution() -> None:
    """Only ``contribution`` declares a row-limit window; an operator-registered
    operation with an option of the same name keeps it."""
    custom = {"operation": "custom_op", "options": {"window_row_limit": 5}}
    page = {
        "operation": "contribution",
        "options": {"columns": ["count"], "window_row_limit": 1000},
    }

    assert _without_window_row_limit([custom, page]) == [
        custom,
        {"operation": "contribution", "options": {"columns": ["count"]}},
    ]


@pytest.mark.parametrize(
    "result_format", [ChartDataResultFormat.CSV, ChartDataResultFormat.JSON]
)
def test_server_paginated_report_drops_the_window_totals(
    mocker: MockerFixture, result_format: ChartDataResultFormat
) -> None:
    """A report replays a paged chart as one query over the whole window, so the
    page's declared window and its totals query go: the export is the same single
    query, with the same percentages, it was before paged charts sent them."""
    report_state: BaseReportState = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    contribution: dict[str, Any] = {
        "operation": "contribution",
        "options": {"columns": ["count"], "rename_columns": ["%count"]},
    }
    page_contribution: dict[str, Any] = {
        **contribution,
        "options": {**contribution["options"], "window_row_limit": 1000},
    }
    report_state._report_schedule.chart.query_context = json.dumps(
        {
            "queries": [
                {
                    "row_limit": 25,
                    "row_offset": 25,
                    "post_processing": [page_contribution],
                },
                {"is_rowcount": True, "row_limit": 1000, "row_offset": 0},
                {"is_window_totals": True, "row_limit": 1000, "row_offset": 0},
            ],
            "form_data": {
                "server_pagination": True,
                "server_page_length": 25,
                "row_limit": 1000,
            },
            "result_format": "json",
            "result_type": "full",
        }
    )

    payload: dict[str, Any] = report_state._get_chart_data_request_payload(
        result_format
    )

    assert len(payload["queries"]) == 1
    assert payload["queries"][0]["post_processing"] == [contribution]


def test_get_chart_data_request_payload_preserves_non_paginated_queries(
    mocker: MockerFixture,
) -> None:
    """Non-server-paginated exports should keep saved query limits intact."""
    report_state = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_schedule.force_screenshot = False
    report_state._report_schedule.chart.query_context = json.dumps(
        {
            "queries": [{"row_limit": 500, "row_offset": 50}],
            "form_data": {
                "server_pagination": False,
                "row_limit": 1000,
            },
            "result_format": "json",
            "result_type": "full",
        }
    )

    payload = report_state._get_chart_data_request_payload(ChartDataResultFormat.CSV)

    assert payload["queries"] == [{"row_limit": 500, "row_offset": 50}]
    assert payload["result_format"] == ChartDataResultFormat.CSV.value
    assert payload["result_type"] == ChartDataResultType.POST_PROCESSED.value
    assert payload["form_data"]["result_format"] == ChartDataResultFormat.CSV.value
    assert (
        payload["form_data"]["result_type"] == ChartDataResultType.POST_PROCESSED.value
    )
    assert payload["form_data"]["force"] is False


@pytest.mark.parametrize(
    "query_context",
    [
        None,
        "{invalid-json",
        json.dumps(["not", "a", "dict"]),
    ],
)
def test_get_chart_data_request_payload_rejects_invalid_query_context(
    mocker: MockerFixture,
    query_context: str | None,
) -> None:
    """Invalid saved query contexts should fail before sending the request."""
    report_state = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_schedule.chart.query_context = query_context

    with pytest.raises(
        ReportScheduleExecuteUnexpectedError,
        match="Chart has no valid query context saved.",
    ):
        report_state._get_chart_data_request_payload(ChartDataResultFormat.CSV)


@pytest.mark.parametrize("auth_cookies", [None, {}])
def test_post_chart_data_rejects_missing_auth_cookies(
    auth_cookies: dict[str, str] | None,
) -> None:
    """Missing report executor auth should fail with an explicit error."""
    with pytest.raises(
        URLError,
        match="Missing authentication cookies for chart data request",
    ):
        BaseReportState._post_chart_data(
            chart_url="http://superset.example/api/v1/chart/data",
            auth_cookies=auth_cookies,
            request_payload={},
        )


def test_get_csv_data_posts_prepared_chart_data_payload(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """CSV report data should POST the prepared export query context."""
    report_state = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_schedule.force_screenshot = False
    report_state._report_schedule.chart_id = 1
    report_state._report_schedule.chart.query_context = json.dumps(
        {
            "datasource": {"id": 1, "type": "table"},
            "queries": [
                {
                    "row_limit": 25,
                    "row_offset": 25,
                },
                {
                    "is_rowcount": True,
                    "row_limit": 1000,
                    "row_offset": 0,
                },
                {
                    "row_limit": 0,
                    "row_offset": 0,
                    "metrics": ["count"],
                },
            ],
            "form_data": {
                "server_pagination": True,
                "server_page_length": 25,
                "row_limit": 1000,
            },
            "result_format": "json",
            "result_type": "full",
        }
    )
    get_url_path = mocker.patch(
        "superset.commands.report.execute.get_url_path",
        return_value="/api/v1/chart/data",
    )
    mocker.patch(
        "superset.commands.report.execute.get_executor",
        return_value=(None, "report_executor"),
    )
    user = mocker.MagicMock(username="report_executor")
    mocker.patch(
        "superset.commands.report.execute.security_manager.find_user",
        return_value=user,
    )
    auth_cookies = {"session": "cookie"}
    auth_provider = mocker.patch(
        "superset.commands.report.execute.machine_auth_provider_factory"
    )
    auth_provider.instance.get_auth_cookies.return_value = auth_cookies
    post_chart_data = mocker.patch.object(
        report_state,
        "_post_chart_data",
        return_value=b"csv-data",
    )

    assert report_state._get_data(ChartDataResultFormat.CSV) == b"csv-data"

    get_url_path.assert_called_once_with(
        "ChartDataRestApi.data", form_data='{"slice_id": 1}'
    )
    post_chart_data.assert_called_once()
    assert post_chart_data.call_args.kwargs["chart_url"] == "/api/v1/chart/data"
    assert post_chart_data.call_args.kwargs["auth_cookies"] == auth_cookies
    assert (
        post_chart_data.call_args.kwargs["timeout"]
        == app.config["ALERT_REPORTS_CSV_REQUEST_TIMEOUT"]
    )
    request_payload = post_chart_data.call_args.kwargs["request_payload"]
    assert request_payload["result_format"] == ChartDataResultFormat.CSV.value
    assert request_payload["result_type"] == ChartDataResultType.POST_PROCESSED.value
    assert request_payload["queries"][0]["row_limit"] == 1000
    assert request_payload["queries"][0]["row_offset"] == 0
    assert len(request_payload["queries"]) == 2
    assert all(not query.get("is_rowcount") for query in request_payload["queries"])
    assert request_payload["queries"][1]["metrics"] == ["count"]
    assert (
        request_payload["form_data"]["result_type"]
        == ChartDataResultType.POST_PROCESSED.value
    )


def test_get_csv_data_keeps_screenshot_fallback_without_query_context(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """Missing query context should keep the screenshot fallback path."""
    report_state = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_schedule.chart.query_context = None
    mocker.patch(
        "superset.commands.report.execute.get_executor",
        return_value=(None, "report_executor"),
    )
    user = mocker.MagicMock(username="report_executor")
    mocker.patch(
        "superset.commands.report.execute.security_manager.find_user",
        return_value=user,
    )
    auth_cookies = {"session": "cookie"}
    auth_provider = mocker.patch(
        "superset.commands.report.execute.machine_auth_provider_factory"
    )
    auth_provider.instance.get_auth_cookies.return_value = auth_cookies
    update_query_context = mocker.patch.object(report_state, "_update_query_context")
    refresh = mocker.patch("superset.commands.report.execute.db.session.refresh")
    get_url = mocker.patch.object(
        report_state,
        "_get_url",
        return_value="http://superset.example/api/v1/chart/1/data/",
    )
    get_chart_csv_data = mocker.patch(
        "superset.commands.report.execute.get_chart_csv_data",
        return_value=b"csv-data",
    )
    post_chart_data = mocker.patch.object(report_state, "_post_chart_data")

    assert report_state._get_data(ChartDataResultFormat.CSV) == b"csv-data"

    update_query_context.assert_called_once()
    refresh.assert_called_once_with(report_state._report_schedule.chart)
    get_url.assert_called_once_with(result_format=ChartDataResultFormat.CSV)
    get_chart_csv_data.assert_called_once_with(
        chart_url="http://superset.example/api/v1/chart/1/data/",
        auth_cookies=auth_cookies,
        timeout=app.config["ALERT_REPORTS_CSV_REQUEST_TIMEOUT"],
    )
    post_chart_data.assert_not_called()


def test_get_url_for_xlsx_report(mocker: MockerFixture) -> None:
    """XLSX reports should request post-processed chart data."""
    report_schedule = create_report_schedule(mocker)
    report_schedule.chart_id = 1
    report_schedule.force_screenshot = False
    report_state = BaseReportState(
        report_schedule, "January 1, 2021", "execution_id_example"
    )
    get_url_path = mocker.patch(
        "superset.commands.report.execute.get_url_path",
        return_value="/api/v1/chart/1/data/xlsx",
    )

    url = report_state._get_url(result_format=ChartDataResultFormat.XLSX)

    assert url == "/api/v1/chart/1/data/xlsx"
    get_url_path.assert_called_once_with(
        "ChartDataRestApi.get_data",
        pk=1,
        format=ChartDataResultFormat.XLSX.value,
        type=ChartDataResultType.POST_PROCESSED.value,
        force="false",
    )


def test_get_url_for_xlsx_report_sends_download_reason(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """With REQUIRE_DOWNLOAD_REASON on, scheduled exports carry a reason."""
    mocker.patch.dict(app.config, {"REQUIRE_DOWNLOAD_REASON": True})
    report_schedule = create_report_schedule(mocker)
    report_schedule.chart_id = 1
    report_schedule.id = 7
    report_schedule.force_screenshot = False
    report_state = BaseReportState(
        report_schedule, "January 1, 2021", "execution_id_example"
    )
    get_url_path = mocker.patch(
        "superset.commands.report.execute.get_url_path",
        return_value="/api/v1/chart/1/data/xlsx",
    )

    report_state._get_url(result_format=ChartDataResultFormat.XLSX)

    get_url_path.assert_called_once_with(
        "ChartDataRestApi.get_data",
        pk=1,
        format=ChartDataResultFormat.XLSX.value,
        type=ChartDataResultType.POST_PROCESSED.value,
        force="false",
        download_reason="Scheduled report: Test Report (id=7)",
    )


def test_get_chart_data_rejects_non_table_format(mocker: MockerFixture) -> None:
    """Chart data retrieval should reject formats it cannot download."""
    report_state = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    get_url = mocker.patch.object(report_state, "_get_url")

    with pytest.raises(
        ReportScheduleExecuteUnexpectedError,
        match="Unsupported chart data result format: json",
    ):
        report_state._get_data(ChartDataResultFormat.JSON)

    get_url.assert_not_called()


def _mock_xlsx_chart_data_dependencies(
    mocker: MockerFixture,
    report_state: BaseReportState,
) -> tuple[MagicMock, dict[str, str]]:
    """Mock external services used by the chart data download path."""
    report_state._report_schedule.chart.query_context = None
    mocker.patch.object(report_state, "_update_query_context")
    mocker.patch("superset.commands.report.execute.db.session.refresh")
    get_url = mocker.patch.object(
        report_state,
        "_get_url",
        return_value="/api/v1/chart/1/data/xlsx",
    )
    mocker.patch(
        "superset.commands.report.execute.get_executor",
        return_value=(None, "report_executor"),
    )
    user = mocker.MagicMock(username="report_executor")
    mocker.patch(
        "superset.commands.report.execute.security_manager.find_user",
        return_value=user,
    )
    auth_cookies = {"session": "cookie"}
    auth_provider = mocker.patch(
        "superset.commands.report.execute.machine_auth_provider_factory"
    )
    auth_provider.instance.get_auth_cookies.return_value = auth_cookies
    return get_url, auth_cookies


def test_get_data_xlsx_fetches_chart_data(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """XLSX report data should be fetched through the chart data endpoint."""
    report_state = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    get_url, auth_cookies = _mock_xlsx_chart_data_dependencies(mocker, report_state)
    get_chart_csv_data = mocker.patch(
        "superset.commands.report.execute.get_chart_csv_data",
        return_value=b"xlsx-data",
    )

    assert report_state._get_data(ChartDataResultFormat.XLSX) == b"xlsx-data"
    get_url.assert_called_once_with(result_format=ChartDataResultFormat.XLSX)
    get_chart_csv_data.assert_called_once_with(
        chart_url="/api/v1/chart/1/data/xlsx",
        auth_cookies=auth_cookies,
        timeout=app.config["ALERT_REPORTS_CSV_REQUEST_TIMEOUT"],
    )


@pytest.mark.parametrize(
    ("side_effect", "expected_exception", "expected_message"),
    [
        (
            RuntimeError("export failed"),
            ReportScheduleXlsxFailedError,
            "Failed generating excel export failed",
        ),
    ],
)
def test_get_data_xlsx_maps_errors(
    app: SupersetApp,
    mocker: MockerFixture,
    side_effect: Exception,
    expected_exception: type[Exception],
    expected_message: str,
) -> None:
    """XLSX generation errors should use XLSX-specific report exceptions."""
    report_state = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    _mock_xlsx_chart_data_dependencies(mocker, report_state)
    mocker.patch(
        "superset.commands.report.execute.get_chart_csv_data",
        side_effect=side_effect,
    )

    with pytest.raises(expected_exception, match=expected_message) as exc_info:
        report_state._get_data(ChartDataResultFormat.XLSX)

    assert exc_info.value.__cause__ is side_effect


def test_get_data_xlsx_rejects_empty_result(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """An empty XLSX response should fail report generation."""
    report_state = BaseReportState(
        create_report_schedule(mocker),
        "January 1, 2021",
        "execution_id_example",
    )
    _mock_xlsx_chart_data_dependencies(mocker, report_state)
    mocker.patch(
        "superset.commands.report.execute.get_chart_csv_data",
        return_value=None,
    )

    with pytest.raises(
        ReportScheduleXlsxFailedError,
        match="Report Schedule execution failed when generating an Excel file",
    ) as exc_info:
        report_state._get_data(ChartDataResultFormat.XLSX)

    assert exc_info.value.__cause__ is None


def test_notification_content_contains_xlsx(mocker: MockerFixture) -> None:
    """XLSX chart reports should populate the XLSX notification field."""
    report_schedule = create_report_schedule(mocker)
    report_schedule.report_format = ReportDataFormat.XLSX
    report_schedule.force_screenshot = False
    report_schedule.email_subject = None
    report_schedule.owners = []
    report_schedule.recipients = []
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    mocker.patch.object(report_state, "_get_url", return_value="/chart/1")
    mocker.patch.object(report_state, "_get_log_data", return_value={})
    get_data = mocker.patch.object(
        report_state,
        "_get_data",
        return_value=b"xlsx-data",
    )

    content = report_state._get_notification_content()

    assert content.xlsx == b"xlsx-data"
    assert content.csv is None
    get_data.assert_called_once_with(ChartDataResultFormat.XLSX)


@pytest.mark.parametrize(
    "test_id,custom_width,max_width,window_width,expected_width",
    [
        # Test when custom width exceeds max width
        ("exceeds_max", 2000, 1600, 800, 1600),
        # Test when custom width is less than max width
        ("under_max", 1200, 1600, 800, 1200),
        # Test when custom width is None (should use window width)
        ("no_custom", None, 1600, 800, 800),
        # Test when custom width equals max width
        ("equals_max", 1600, 1600, 800, 1600),
    ],
)
def test_screenshot_width_calculation(
    app: SupersetApp,
    mocker: MockerFixture,
    test_id: str,
    custom_width: int | None,
    max_width: int,
    window_width: int,
    expected_width: int,
) -> None:
    """
    Test that screenshot width is correctly calculated.

    The width should be:
    - Limited by max_width when custom_width exceeds it
    - Equal to custom_width when it's less than max_width
    - Equal to window_width when custom_width is None
    """
    from superset.commands.report.execute import BaseReportState

    # Mock configuration
    app.config.update(
        {
            "ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH": max_width,
            "WEBDRIVER_WINDOW": {
                "slice": (window_width, 600),
                "dashboard": (window_width, 600),
            },
            "ALERT_REPORTS_EXECUTORS": {},
        }
    )

    # Create report schedule with specified custom width
    report_schedule = create_report_schedule(mocker, custom_width=custom_width)

    # Initialize BaseReportState
    report_state = BaseReportState(
        report_schedule=report_schedule,
        scheduled_dttm=datetime.now(),
        execution_id=UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524"),
    )

    report_state._report_execution_context = _active_report_context()

    # Mock security manager and screenshot
    with (
        patch(
            "superset.commands.report.execute.security_manager", new_callable=MagicMock
        ) as mock_security_manager,
        patch(
            "superset.utils.screenshots.ChartScreenshot.get_screenshot"
        ) as mock_get_screenshot,
    ):
        # Mock user
        mock_user = mocker.MagicMock()
        mock_security_manager.find_user.return_value = mock_user
        mock_get_screenshot.return_value = _valid_png()

        # Mock get_executor to avoid database lookups
        with patch(
            "superset.commands.report.execute.get_executor"
        ) as mock_get_executor:
            mock_get_executor.return_value = ("executor", "username")

            # Capture the ChartScreenshot instantiation
            with patch(
                "superset.commands.report.execute.ChartScreenshot",
                wraps=ChartScreenshot,
            ) as mock_chart_screenshot:
                # Call the method that triggers screenshot creation
                report_state._get_screenshots()

                # Verify ChartScreenshot was created with correct window_size
                mock_chart_screenshot.assert_called_once()
                _, kwargs = mock_chart_screenshot.call_args
                assert kwargs["window_size"][0] == expected_width, (
                    f"Test {test_id}: Expected width {expected_width}, "
                    f"but got {kwargs['window_size'][0]}"
                )


def _executor_report_state(mocker: MockerFixture) -> BaseReportState:
    report_schedule = create_report_schedule(mocker)
    # _get_data/_get_embedded_data build a chart-data URL from chart_id
    # before resolving the executor; give it a concrete value so URL building
    # succeeds and the executor resolution is actually reached.
    report_schedule.chart_id = 1
    report_schedule.force_screenshot = False
    return BaseReportState(
        report_schedule=report_schedule,
        scheduled_dttm=datetime.now(),
        execution_id=UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524"),
    )


@pytest.mark.parametrize(
    ("method_name", "method_args"),
    [
        ("_get_screenshots", ()),
        ("_get_data", (ChartDataResultFormat.CSV,)),
        ("_get_embedded_data", ()),
    ],
)
def test_get_content_raises_when_executor_user_missing(
    app: SupersetApp,
    mocker: MockerFixture,
    method_name: str,
    method_args: tuple[Any, ...],
) -> None:
    """
    When the configured executor user cannot be resolved
    (``security_manager.find_user`` returns ``None``), each content path raises a
    dedicated ``ReportScheduleExecutorNotFoundError`` naming the username at the
    resolution boundary, rather than passing ``None`` further into the
    webdriver/auth flow.
    """
    app.config.update(
        {
            "ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH": 1600,
            "WEBDRIVER_WINDOW": {"slice": (800, 600), "dashboard": (800, 600)},
            "ALERT_REPORTS_EXECUTORS": {},
        }
    )
    report_state = _executor_report_state(mocker)

    with (
        patch("superset.commands.report.execute.security_manager") as mock_sm,
        patch("superset.commands.report.execute.get_executor") as mock_get_executor,
        patch("superset.commands.report.execute.machine_auth_provider_factory"),
    ):
        mock_get_executor.return_value = ("executor", "ghost_user")
        mock_sm.find_user = mocker.MagicMock(return_value=None)

        with pytest.raises(ReportScheduleExecutorNotFoundError, match="ghost_user"):
            getattr(report_state, method_name)(*method_args)


def test_get_data_xlsx_propagates_celery_soft_time_limit(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """Celery soft timeout must reach the state cleanup handler unchanged."""
    from celery.exceptions import SoftTimeLimitExceeded

    app.config.update({"ALERT_REPORTS_CSV_REQUEST_TIMEOUT": 60})
    report_state = _executor_report_state(mocker)
    # Non-None query context so _get_data skips the screenshot fallback and
    # reaches the _post_chart_data call this test drives to time out.
    report_state._report_schedule.chart.query_context = '{"mock": "qc"}'

    mocker.patch(
        "superset.commands.report.execute.resolve_executor_user",
        return_value=(mocker.MagicMock(), "executor"),
    )
    mocker.patch("superset.commands.report.execute.machine_auth_provider_factory")
    mocker.patch.object(
        report_state,
        "_post_chart_data",
        side_effect=SoftTimeLimitExceeded(),
    )

    with pytest.raises(SoftTimeLimitExceeded):
        report_state._get_data(ChartDataResultFormat.XLSX)


@pytest.mark.parametrize(
    ("schedule_type", "expected_exception"),
    [
        (ReportScheduleType.REPORT, SoftTimeLimitExceeded),
        (ReportScheduleType.ALERT, ReportScheduleScreenshotTimeout),
    ],
)
def test_screenshot_soft_timeout_distinguishes_reports_from_alert_attachments(
    app: SupersetApp,
    mocker: MockerFixture,
    schedule_type: ReportScheduleType,
    expected_exception: type[Exception],
) -> None:
    """Only reports reserve hard-limit grace for terminal cleanup."""
    app.config.update(
        {
            "ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH": 1600,
            "WEBDRIVER_WINDOW": {"slice": (800, 600), "dashboard": (800, 600)},
        }
    )
    schedule = create_report_schedule(mocker)
    schedule.type = schedule_type
    schedule.chart.digest = "chart-digest"
    state = BaseReportState(schedule, datetime.now(), uuid4())
    mocker.patch(
        "superset.commands.report.execute.resolve_executor_user",
        return_value=(mocker.MagicMock(), "executor"),
    )
    mocker.patch.object(state, "_get_url", return_value="/chart/1")
    screenshot = mocker.patch(
        "superset.commands.report.execute.ChartScreenshot"
    ).return_value
    screenshot.get_screenshot.side_effect = SoftTimeLimitExceeded()

    with pytest.raises(expected_exception):
        state._get_screenshots()


@pytest.mark.parametrize("has_chart", [True, False])
def test_blank_capture_prevents_pdf_generation_and_delivery(
    app: SupersetApp, mocker: MockerFixture, has_chart: bool
) -> None:
    """A rejected capture must abort the PDF before any recipient delivery."""
    from superset.utils.screenshot_utils import ScreenshotBlankCaptureError

    state = _make_notification_state(
        mocker, report_format=ReportDataFormat.PDF, has_chart=has_chart
    )
    state._report_schedule.custom_width = None
    state._report_schedule.custom_height = None
    mocker.patch(
        "superset.commands.report.execute.resolve_executor_user",
        return_value=(mocker.Mock(), "executor"),
    )
    mocker.patch.object(state, "get_dashboard_urls", return_value=["/dashboard/1"])
    screenshot_class = "ChartScreenshot" if has_chart else "DashboardScreenshot"
    screenshot = mocker.patch(
        f"superset.commands.report.execute.{screenshot_class}"
    ).return_value
    capture_error = ScreenshotBlankCaptureError("blank capture after 3 attempts")
    screenshot.get_screenshot.side_effect = capture_error
    build_pdf = mocker.patch(
        "superset.commands.report.execute.build_pdf_from_screenshots"
    )
    deliver = mocker.patch.object(state, "_send")

    with pytest.raises(ReportScheduleScreenshotFailedError) as exc:
        state.send()

    assert exc.value.__cause__ is capture_error
    screenshot.get_screenshot.assert_called_once()
    build_pdf.assert_not_called()
    deliver.assert_not_called()


def test_executor_not_found_error_message_without_username() -> None:
    """
    When no username is available, explain that no executor was resolved.
    """
    message = str(ReportScheduleExecutorNotFoundError().message)

    assert message == "Scheduled task executor not found"


def test_executor_not_found_error_status_is_server_error() -> None:
    """
    The executor-not-found error is a 5xx so ``get_logger_from_status`` marks the
    Celery task ``FAILURE`` (a missing executor is a server-side misconfiguration
    that ops task-state alerting must still see), not a 4xx that would log a
    ``WARNING`` and leave the task non-``FAILURE``.
    """
    assert ReportScheduleExecutorNotFoundError().status == 500


def test_resolve_executor_user_returns_user_and_username(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """
    Happy path: when the executor user exists, the helper returns the
    ``(user, username)`` tuple unchanged — locking the no-behavior-change exit
    criterion for the three call sites.
    """
    from superset.commands.report.execute import resolve_executor_user

    app.config.update({"ALERT_REPORTS_EXECUTORS": {}})
    report_schedule = create_report_schedule(mocker)
    mock_user = mocker.MagicMock()

    with (
        patch("superset.commands.report.execute.security_manager") as mock_sm,
        patch("superset.commands.report.execute.get_executor") as mock_get_executor,
    ):
        mock_get_executor.return_value = ("executor", "real_user")
        mock_sm.find_user = mocker.MagicMock(return_value=mock_user)

        user, username = resolve_executor_user(report_schedule)

    assert user is mock_user
    assert username == "real_user"


def test_update_recipient_to_slack_v2(mocker: MockerFixture):
    """
    Test converting a Slack recipient to Slack v2 format.
    """
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [
                {
                    "id": "abc124f",
                    "name": "channel-1",
                    "is_member": True,
                    "is_private": False,
                },
                {
                    "id": "blah_!channel_2",
                    "name": "Straße",
                    "is_member": True,
                    "is_private": False,
                },
            ],
            False,
        ),
    )
    mock_report_schedule = ReportSchedule(
        recipients=[
            ReportRecipients(
                type=ReportRecipientType.SLACK,
                recipient_config_json=json.dumps({"target": "Channel-1, STRASSE"}),
            ),
        ],
    )

    mock_cmmd: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    mock_cmmd.update_report_schedule_slack_v2()

    assert (
        mock_cmmd._report_schedule.recipients[0].recipient_config_json
        == '{"target": "abc124f,blah_!channel_2"}'
    )
    assert mock_cmmd._report_schedule.recipients[0].type == ReportRecipientType.SLACKV2


def test_update_recipient_to_slack_v2_missing_channels(mocker: MockerFixture):
    """
    Test converting a Slack recipient to Slack v2 format raises an error
    in case it can't find all channels.
    """
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [
                {
                    "id": "blah_!channel_2",
                    "name": "Channel 2",
                    "is_member": True,
                    "is_private": False,
                },
            ],
            False,
        ),
    )
    mock_report_schedule = ReportSchedule(
        name="Test Report",
        recipients=[
            ReportRecipients(
                type=ReportRecipientType.SLACK,
                recipient_config_json=json.dumps({"target": "Channel 1, Channel 2"}),
            ),
        ],
    )

    mock_cmmd: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    with pytest.raises(NotificationParamException):
        mock_cmmd.update_report_schedule_slack_v2()


def test_update_recipient_to_slack_v2_preserves_permanent_listing_failure(
    mocker: MockerFixture,
) -> None:
    """Permanent listing failures remain client errors during migration."""
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        side_effect=SlackChannelListingClientError("invalid_auth"),
    )
    state = BaseReportState(
        ReportSchedule(
            recipients=[
                ReportRecipients(
                    type=ReportRecipientType.SLACK,
                    recipient_config_json=json.dumps({"target": "private-channel"}),
                )
            ]
        ),
        "January 1, 2021",
        "execution_id_example",
    )

    with pytest.raises(NotificationParamException, match="invalid_auth"):
        state.update_report_schedule_slack_v2()


def test_update_recipient_to_slack_v2_refreshes_stale_channel_cache(
    mocker: MockerFixture,
) -> None:
    """A cache miss gets one fresh lookup before the upgrade falls back."""
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=([], True),
    )
    refreshed_channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.refresh_cached_slack_channels_with_search",
        return_value=[
            {"id": "C2", "name": "second", "is_private": True},
            {"id": "C1", "name": "channel-1", "is_private": False},
        ],
    )
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps({"target": "Channel-1,C2"}),
    )
    state = BaseReportState(
        ReportSchedule(recipients=[recipient]),
        "January 1, 2021",
        "execution_id_example",
    )

    state.update_report_schedule_slack_v2()

    channel_search.assert_called_once_with(
        search_string="Channel-1,C2",
        types=mocker.ANY,
        exact_match=True,
    )
    refreshed_channel_search.assert_called_once_with(
        search_string="Channel-1,C2",
        types=mocker.ANY,
        exact_match=True,
    )
    assert recipient.type == ReportRecipientType.SLACKV2
    assert recipient.recipient_config_json == '{"target": "C1,C2"}'


def test_update_recipient_to_slack_v2_skips_refresh_after_live_cache_miss(
    mocker: MockerFixture,
) -> None:
    """A live lookup is not repeated when no cached channel list existed."""
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=([], False),
    )
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps({"target": "private-channel"}),
    )
    state = BaseReportState(
        ReportSchedule(recipients=[recipient]),
        "January 1, 2021",
        "execution_id_example",
    )

    with pytest.raises(NotificationParamException, match="private-channel"):
        state.update_report_schedule_slack_v2()

    channel_search.assert_called_once_with(
        search_string="private-channel",
        types=mocker.ANY,
        exact_match=True,
    )


def test_update_recipient_to_slack_v2_prefers_exact_id_over_name_collision(
    mocker: MockerFixture,
) -> None:
    """A canonical Slack ID cannot be shadowed by another channel's name."""
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [
                {"id": "C012AB3CD", "name": "reports", "is_private": True},
                {"id": "C999ZZ9ZZ", "name": "c012ab3cd", "is_private": False},
            ],
            False,
        ),
    )
    id_recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps({"target": "C012AB3CD"}),
    )
    name_recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps({"target": "c012ab3cd"}),
    )
    state = BaseReportState(
        ReportSchedule(recipients=[id_recipient, name_recipient]),
        "January 1, 2021",
        "execution_id_example",
    )

    state.update_report_schedule_slack_v2()

    assert id_recipient.recipient_config_json == '{"target": "C012AB3CD"}'
    assert name_recipient.recipient_config_json == '{"target": "C999ZZ9ZZ"}'


def test_update_recipient_to_slack_v2_reports_only_unresolved_channels(
    mocker: MockerFixture,
) -> None:
    """Diagnostics use the same case-insensitive name-or-id match as resolution."""
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [
                {"id": "C123", "name": "private-channel", "is_private": True},
                {"id": "C999", "name": "other", "is_private": False},
            ],
            False,
        ),
    )
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps(
            {"target": "PRIVATE-CHANNEL,c999,missing-channel"}
        ),
    )
    state = BaseReportState(
        ReportSchedule(recipients=[recipient]),
        "January 1, 2021",
        "execution_id_example",
    )

    with pytest.raises(NotificationParamException) as exc_info:
        state.update_report_schedule_slack_v2()

    assert "missing-channel" in str(exc_info.value)
    assert "PRIVATE-CHANNEL" not in str(exc_info.value)
    assert "c999" not in str(exc_info.value)


def test_update_recipient_to_slack_v2_multiple_recipients(
    mocker: MockerFixture,
) -> None:
    """All recipients share one live listing, including metastore cache misses."""

    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [
                {"id": "C1", "name": "channel-1", "is_private": False},
                {"id": "C2", "name": "channel-2", "is_private": False},
            ],
            False,
        ),
    )
    mock_report_schedule = ReportSchedule(
        recipients=[
            ReportRecipients(
                type=ReportRecipientType.SLACK,
                recipient_config_json=json.dumps({"target": "channel-1"}),
            ),
            ReportRecipients(
                type=ReportRecipientType.SLACK,
                recipient_config_json=json.dumps({"target": "channel-2"}),
            ),
        ],
    )

    mock_cmmd: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    mock_cmmd.update_report_schedule_slack_v2()

    recipients = mock_cmmd._report_schedule.recipients
    assert [r.type for r in recipients] == [
        ReportRecipientType.SLACKV2,
        ReportRecipientType.SLACKV2,
    ]
    assert recipients[0].recipient_config_json == '{"target": "C1"}'
    assert recipients[1].recipient_config_json == '{"target": "C2"}'
    channel_search.assert_called_once_with(
        search_string="channel-1,channel-2",
        types=mocker.ANY,
        exact_match=True,
    )


def test_update_recipient_to_slack_v2_multiple_recipients_share_stale_refresh(
    mocker: MockerFixture,
) -> None:
    """All recipients share one initial cache read and one stale-cache refresh."""
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=([], True),
    )
    refreshed_channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.refresh_cached_slack_channels_with_search",
        return_value=[
            {"id": "C1", "name": "channel-1", "is_private": False},
            {"id": "C2", "name": "channel-2", "is_private": True},
        ],
    )
    recipients = [
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=json.dumps({"target": channel}),
        )
        for channel in ("channel-1", "channel-2")
    ]
    state = BaseReportState(
        ReportSchedule(recipients=recipients),
        "January 1, 2021",
        "execution_id_example",
    )

    state.update_report_schedule_slack_v2()

    channel_search.assert_called_once_with(
        search_string="channel-1,channel-2",
        types=mocker.ANY,
        exact_match=True,
    )
    refreshed_channel_search.assert_called_once_with(
        search_string="channel-1,channel-2",
        types=mocker.ANY,
        exact_match=True,
    )
    assert [recipient.recipient_config_json for recipient in recipients] == [
        '{"target": "C1"}',
        '{"target": "C2"}',
    ]


def test_update_recipient_to_slack_v2_partial_failure_is_atomic(
    mocker: MockerFixture,
) -> None:
    """Regression: when one of several Slack recipients fails to resolve, no
    recipient may be left partially upgraded.

    The first recipient resolves cleanly and the second references a missing
    channel. The upgrade must raise and leave *both* recipients untouched:
    previously the already-resolved first recipient kept its mutated
    ``type``/``recipient_config_json``, which a later error-log commit could
    persist as a half-upgraded schedule.
    """

    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [{"id": "C1", "name": "channel-1", "is_private": False}],
            False,
        ),
    )
    first_config = json.dumps({"target": "channel-1"})
    second_config = json.dumps({"target": "missing-channel"})
    mock_report_schedule = ReportSchedule(
        recipients=[
            ReportRecipients(
                type=ReportRecipientType.SLACK,
                recipient_config_json=first_config,
            ),
            ReportRecipients(
                type=ReportRecipientType.SLACK,
                recipient_config_json=second_config,
            ),
        ],
    )

    mock_cmmd: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    with pytest.raises(NotificationParamException):
        mock_cmmd.update_report_schedule_slack_v2()

    recipients = mock_cmmd._report_schedule.recipients
    # Neither recipient may be mutated: types stay SLACK and configs stay as the
    # original channel-name targets (not resolved ids).
    assert [r.type for r in recipients] == [
        ReportRecipientType.SLACK,
        ReportRecipientType.SLACK,
    ]
    assert recipients[0].recipient_config_json == first_config
    assert recipients[1].recipient_config_json == second_config
    channel_search.assert_called_once_with(
        search_string="channel-1,missing-channel",
        types=mocker.ANY,
        exact_match=True,
    )


def test_update_recipient_to_slack_v2_pre_iteration_failure(
    mocker: MockerFixture,
) -> None:
    """
    A failure raised while accessing/iterating the recipients surfaces as
    ``UpdateFailedError``, not a ``NameError`` that masks the real error.
    """

    class _ExplodingRecipients:
        def __iter__(self):
            raise RuntimeError("recipients exploded")

    mock_report_schedule = mocker.MagicMock()
    mock_report_schedule.recipients = _ExplodingRecipients()

    mock_cmmd = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )

    with pytest.raises(UpdateFailedError):
        mock_cmmd.update_report_schedule_slack_v2()


def test_update_recipient_to_slack_v2_no_slack_recipients_is_noop(
    mocker: MockerFixture,
) -> None:
    """
    With no SLACK recipients there is nothing to migrate: the method returns
    without raising and leaves the non-Slack recipients untouched.
    """
    mock_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
    )
    mock_report_schedule = ReportSchedule(
        recipients=[
            ReportRecipients(
                type=ReportRecipientType.EMAIL,
                recipient_config_json=json.dumps({"target": "user@example.com"}),
            ),
        ],
    )

    mock_cmmd: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    mock_cmmd.update_report_schedule_slack_v2()

    assert mock_cmmd._report_schedule.recipients[0].type == ReportRecipientType.EMAIL
    assert (
        mock_cmmd._report_schedule.recipients[0].recipient_config_json
        == '{"target": "user@example.com"}'
    )
    mock_search.assert_not_called()


@pytest.mark.parametrize(
    "recipient_config_json",
    [
        "{not-json",
        json.dumps({"target": ["private-channel"]}),
    ],
    ids=["malformed-json", "non-string-target"],
)
def test_update_recipient_to_slack_v2_rejects_invalid_config_without_traceback(
    mocker: MockerFixture,
    recipient_config_json: str,
) -> None:
    """Operator-fixable recipient configuration logs no exception traceback."""
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=recipient_config_json,
    )
    state = BaseReportState(
        ReportSchedule(recipients=[recipient]),
        "January 1, 2021",
        "execution_id_example",
    )
    logger = mocker.patch("superset.commands.report.slack_upgrade.logger")

    with pytest.raises(NotificationParamException):
        state.update_report_schedule_slack_v2()

    logger.warning.assert_called_once()
    logger.exception.assert_not_called()
    assert recipient.type == ReportRecipientType.SLACK
    assert recipient.recipient_config_json == recipient_config_json


def test_update_recipient_to_slack_v2_deduplicates_channels(
    mocker: MockerFixture,
) -> None:
    """Repeated channel names resolve once and persist one channel id."""
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [
                {
                    "id": "C1",
                    "name": "private-channel",
                    "is_private": True,
                }
            ],
            False,
        ),
    )
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps(
            {"target": "private-channel, private-channel"}
        ),
    )
    state = BaseReportState(
        ReportSchedule(recipients=[recipient]),
        "January 1, 2021",
        "execution_id_example",
    )

    state.update_report_schedule_slack_v2()

    channel_search.assert_called_once_with(
        search_string="private-channel",
        types=mocker.ANY,
        exact_match=True,
    )
    assert recipient.type == ReportRecipientType.SLACKV2
    assert recipient.recipient_config_json == '{"target": "C1"}'


@pytest.mark.parametrize("probe_result", [True, False])
def test_send_falls_back_to_slack_v1_when_private_channels_upgrade_fails(
    app: SupersetApp,
    mocker: MockerFixture,
    probe_result: bool,
) -> None:
    """A failed probe or migration must record fallback for every recipient row."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    original_configs = [
        json.dumps({"target": "private-a"}),
        json.dumps({"target": "private-b"}),
    ]
    recipients = [
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=config,
        )
        for config in original_configs
    ]
    report_schedule = ReportSchedule(
        name="Private channel report",
        recipients=recipients,
    )
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    notification_content = NotificationContent(
        name="Private channel report",
        header_data={
            "notification_format": "TEXT",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": ["private-a", "private-b"],
            "execution_id": "execution_id_example",
        },
        description="Text-only report",
        url="https://superset.example/report",
    )
    v2_probe = mocker.patch(
        "superset.reports.notifications.slack.should_use_v2_api",
        return_value=probe_result,
    )
    mocker.patch(
        "superset.reports.notifications.slack.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=([], False),
    )
    slack_client = mocker.patch("superset.reports.notifications.slack.get_slack_client")
    stats_logger = mocker.Mock()
    mocker.patch.dict(app.config, {"STATS_LOGGER": stats_logger})
    mocker.patch("superset.reports.notifications.slack.g", logs_context={})

    report_state._send(notification_content, report_schedule.recipients)

    assert v2_probe.call_count == 1
    channel_search.assert_called_once_with(
        search_string="private-a,private-b",
        types=mocker.ANY,
        exact_match=True,
    )
    stats_logger.incr.assert_called_once_with("reports.slack.v1_fallback")
    assert len(report_state._execution_warnings) == 1
    assert "deprecated Slack v1" in report_state._execution_warnings[0]
    assert "private-a" in report_state._execution_warnings[0]
    assert slack_client.return_value.chat_postMessage.call_count == 2
    assert [
        call.kwargs["channel"]
        for call in slack_client.return_value.chat_postMessage.call_args_list
    ] == ["private-a", "private-b"]
    assert [recipient.type for recipient in recipients] == [
        ReportRecipientType.SLACK,
        ReportRecipientType.SLACK,
    ]
    assert [recipient.recipient_config_json for recipient in recipients] == (
        original_configs
    )


def test_failed_upgraded_delivery_restores_slack_v1_recipients(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """A failed v2 delivery must not persist the execution's recipient upgrade."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    original_configs = [
        json.dumps({"target": "private-a"}),
        json.dumps({"target": "private-b"}),
    ]
    recipients = [
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=config,
        )
        for config in original_configs
    ]
    state = BaseReportState(
        ReportSchedule(name="Private channel report", recipients=recipients),
        "January 1, 2021",
        "execution_id_example",
    )
    content = NotificationContent(
        name="Private channel report",
        header_data=_make_notification_header(),
    )
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [
                {"id": "C1", "name": "private-a", "is_private": True},
                {"id": "C2", "name": "private-b", "is_private": True},
            ],
            False,
        ),
    )
    legacy = mocker.Mock(spec=SlackNotification)
    legacy.send.side_effect = SlackV1NotificationError
    failed_upgrade = mocker.Mock(spec=BaseNotification)
    failed_upgrade.send.side_effect = NotificationParamException("v2 send failed")
    later_upgrade = mocker.Mock(spec=BaseNotification)
    create_notification_mock = mocker.patch(
        "superset.commands.report.execute.create_notification",
        side_effect=[legacy, failed_upgrade, later_upgrade],
    )

    with pytest.raises(ReportScheduleClientErrorsException, match="v2 send failed"):
        state._send(content, recipients)

    assert create_notification_mock.call_count == 3
    channel_search.assert_called_once()
    later_upgrade.send.assert_called_once_with()
    assert [recipient.type for recipient in recipients] == [
        ReportRecipientType.SLACK,
        ReportRecipientType.SLACK,
    ]
    assert [recipient.recipient_config_json for recipient in recipients] == (
        original_configs
    )


def test_unexpected_upgraded_delivery_failure_restores_slack_v1_recipient(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """Unexpected transport failures must not leak a pending recipient upgrade."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    original_config = json.dumps({"target": "private-channel"})
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=original_config,
    )
    state = BaseReportState(
        ReportSchedule(name="Private channel report", recipients=[recipient]),
        "January 1, 2021",
        "execution_id_example",
    )
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=(
            [{"id": "C1", "name": "private-channel", "is_private": True}],
            False,
        ),
    )
    legacy = mocker.Mock(spec=SlackNotification)
    legacy.send.side_effect = SlackV1NotificationError
    failed_upgrade = mocker.Mock(spec=BaseNotification)
    failed_upgrade.send.side_effect = RuntimeError("unexpected v2 failure")
    mocker.patch(
        "superset.commands.report.execute.create_notification",
        side_effect=[legacy, failed_upgrade],
    )

    with pytest.raises(RuntimeError, match="unexpected v2 failure"):
        state._send(
            NotificationContent(
                name="Private channel report",
                header_data=_make_notification_header(),
            ),
            [recipient],
        )

    assert recipient.type == ReportRecipientType.SLACK
    assert recipient.recipient_config_json == original_config


def test_send_records_system_upgrade_failure_when_text_fallback_succeeds(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """Delivery continuity retains an observable system-failure signal."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    stats_logger = mocker.Mock()
    mocker.patch.dict(app.config, {"STATS_LOGGER": stats_logger})
    recipients = [
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=json.dumps({"target": channel}),
        )
        for channel in ("private-a", "private-b")
    ]
    report_schedule = ReportSchedule(
        id=42,
        name="Private channel report",
        recipients=recipients,
    )
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    notification_content = NotificationContent(
        name="Private channel report",
        header_data={
            "notification_format": "TEXT",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": ["private-channel"],
            "execution_id": "execution_id_example",
        },
        description="Text-only report",
        url="https://superset.example/report",
    )
    mocker.patch(
        "superset.reports.notifications.slack.should_use_v2_api",
        return_value=True,
    )
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        side_effect=SupersetException("Slack channel listing unavailable"),
    )
    slack_client = mocker.patch("superset.reports.notifications.slack.get_slack_client")
    logger = mocker.patch("superset.commands.report.slack_upgrade.logger")
    mocker.patch("superset.reports.notifications.slack.g", logs_context={})

    report_state._send(notification_content, recipients)

    assert [
        slack_call.kwargs["channel"]
        for slack_call in slack_client.return_value.chat_postMessage.call_args_list
    ] == ["private-a", "private-b"]
    assert stats_logger.incr.call_args_list == [
        mock.call("reports.slack.v1_fallback"),
        mock.call("reports.slack.v1_fallback.system_error"),
    ]
    logger.error.assert_called_once()
    assert logger.error.call_args.kwargs["extra"] == {
        "execution_id": "execution_id_example",
        "report_schedule_id": 42,
    }


def test_failed_slack_v1_fallback_does_not_record_delivery(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    stats_logger = mocker.Mock()
    mocker.patch.dict(app.config, {"STATS_LOGGER": stats_logger})
    report_schedule = ReportSchedule(id=42, name="Private channel report")
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    notification = mocker.Mock()
    notification.send_legacy_text.side_effect = NotificationParamException(
        "Slack delivery failed"
    )
    content = mocker.Mock()
    content.has_attachments = False

    with pytest.raises(NotificationParamException, match="Slack delivery failed"):
        report_state._slack_v1_upgrade.send_fallback(
            notification,
            content,
            UpdateFailedError("Slack upgrade failed"),
        )

    assert report_state._execution_warnings == []
    stats_logger.incr.assert_not_called()


def test_later_successful_fallback_records_delivery_after_first_failure(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """Observability is recorded after the first successful fallback recipient."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    stats_logger = mocker.Mock()
    mocker.patch.dict(app.config, {"STATS_LOGGER": stats_logger})
    recipients = [
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=json.dumps({"target": channel}),
        )
        for channel in ("private-a", "private-b")
    ]
    state = BaseReportState(
        ReportSchedule(id=42, name="Private channel report", recipients=recipients),
        "January 1, 2021",
        "execution_id_example",
    )
    content = NotificationContent(
        name="Private channel report",
        header_data={
            "notification_format": "TEXT",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": ["private-a", "private-b"],
            "execution_id": "execution_id_example",
        },
        description="Text-only report",
        url="https://superset.example/report",
    )
    notifications = [mocker.Mock(spec=SlackNotification) for _ in recipients]
    notifications[0].send.side_effect = SlackV1NotificationError
    notifications[0].send_legacy_text.side_effect = NotificationParamException(
        "first delivery failed"
    )
    mocker.patch(
        "superset.commands.report.execute.create_notification",
        side_effect=notifications,
    )
    mocker.patch.object(
        state._slack_v1_upgrade,
        "update_recipients",
        side_effect=UpdateFailedError("Slack upgrade failed"),
    )

    with pytest.raises(ReportScheduleClientErrorsException):
        state._send(content, recipients)

    notifications[1].send_legacy_text.assert_called_once_with()
    stats_logger.incr.assert_has_calls(
        [
            mock.call("reports.slack.v1_fallback"),
            mock.call("reports.slack.v1_fallback.system_error"),
        ]
    )
    assert len(state._execution_warnings) == 1


def test_failed_slack_upgrade_fallback_does_not_affect_other_recipient_types(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """Only the legacy Slack recipient uses fallback in a mixed schedule."""
    from superset.reports.notifications.slack import SlackNotification

    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    stats_logger = mocker.Mock()
    mocker.patch.dict(app.config, {"STATS_LOGGER": stats_logger})
    recipients = [
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=json.dumps({"target": "private-channel"}),
        ),
        ReportRecipients(
            type=ReportRecipientType.SLACKV2,
            recipient_config_json=json.dumps({"target": "C123"}),
        ),
        ReportRecipients(
            type=ReportRecipientType.EMAIL,
            recipient_config_json=json.dumps({"target": "user@example.com"}),
        ),
    ]
    report_schedule = ReportSchedule(
        name="Mixed recipient report",
        recipients=recipients,
    )
    state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    content = NotificationContent(
        name="Mixed recipient report",
        header_data={
            "notification_format": "TEXT",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": ["private-channel"],
            "execution_id": "execution_id_example",
        },
        description="Text-only report",
        url="https://superset.example/report",
    )
    legacy_notification = SlackNotification(recipients[0], content)
    v2_notification = mocker.Mock()
    email_notification = mocker.Mock()
    mocker.patch(
        "superset.commands.report.execute.create_notification",
        side_effect=[legacy_notification, v2_notification, email_notification],
    )
    mocker.patch(
        "superset.reports.notifications.slack.should_use_v2_api",
        return_value=True,
    )
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=([], False),
    )
    slack_client = mocker.patch("superset.reports.notifications.slack.get_slack_client")
    mocker.patch("superset.reports.notifications.slack.g", logs_context={})

    state._send(content, recipients)

    assert channel_search.call_count == 1
    slack_client.return_value.chat_postMessage.assert_called_once_with(
        channel="private-channel",
        text=mocker.ANY,
    )
    v2_notification.send.assert_called_once_with()
    email_notification.send.assert_called_once_with()
    stats_logger.incr.assert_called_once_with("reports.slack.v1_fallback")


def test_send_malformed_slack_recipient_does_not_suppress_later_recipient(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """A malformed recipient is aggregated while later recipients still send."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    recipients = [
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=json.dumps({}),
        ),
        ReportRecipients(
            type=ReportRecipientType.SLACK,
            recipient_config_json=json.dumps({"target": "private-b"}),
        ),
    ]
    report_schedule = ReportSchedule(
        name="Private channel report",
        recipients=recipients,
    )
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    notification_content = NotificationContent(
        name="Private channel report",
        header_data={
            "notification_format": "TEXT",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": ["private-b"],
            "execution_id": "execution_id_example",
        },
        description="Text-only report",
        url="https://superset.example/report",
    )
    v2_probe = mocker.patch(
        "superset.reports.notifications.slack.should_use_v2_api",
        return_value=True,
    )
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
    )
    slack_client = mocker.patch("superset.reports.notifications.slack.get_slack_client")
    mocker.patch("superset.reports.notifications.slack.g", logs_context={})

    with pytest.raises(ReportScheduleClientErrorsException) as exc_info:
        report_state._send(notification_content, recipients)

    assert exc_info.value.errors[0].message == "No recipients saved in the report"
    slack_client.return_value.chat_postMessage.assert_called_once_with(
        channel="private-b",
        text=mocker.ANY,
    )
    assert v2_probe.call_count == 1
    channel_search.assert_not_called()
    assert [recipient.type for recipient in recipients] == [
        ReportRecipientType.SLACK,
        ReportRecipientType.SLACK,
    ]


@pytest.mark.parametrize(
    "attachment",
    [
        {"screenshots": [_valid_png()]},
        {"xlsx": b"xlsx_content"},
    ],
    ids=["screenshot", "xlsx"],
)
def test_send_preserves_transient_upgrade_failure_for_file_reports(
    app: SupersetApp,
    mocker: MockerFixture,
    attachment: dict[str, Any],
) -> None:
    """A transient v2 migration failure remains a system error for files."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps({"target": "private-channel"}),
    )
    report_schedule = ReportSchedule(
        name="Private channel report",
        recipients=[recipient],
    )
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_execution_context = _active_report_context()
    notification_content = NotificationContent(
        name="Private channel report",
        header_data={
            "notification_format": "PNG",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": ["private-channel"],
            "execution_id": "execution_id_example",
        },
        description="File-bearing report",
        url="https://superset.example/report",
        **attachment,
    )
    mocker.patch(
        "superset.reports.notifications.slack.should_use_v2_api",
        return_value=True,
    )
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        side_effect=SupersetException("Slack channel listing unavailable"),
    )
    slack_client = mocker.patch("superset.reports.notifications.slack.get_slack_client")
    mocker.patch("superset.reports.notifications.slack.g", logs_context={})
    statsd_mock = mocker.patch(
        "superset.extensions.stats_logger_manager.instance.gauge"
    )

    with pytest.raises(ReportScheduleSystemErrorsException) as exc_info:
        report_state._send(notification_content, [recipient])

    error_message = exc_info.value.errors[0].message
    assert "Slack v1 file uploads are no longer supported" in error_message
    assert "channels:read" in error_message
    assert "groups:read" in error_message
    assert "Slack channel listing unavailable" in error_message
    slack_client.assert_not_called()
    statsd_mock.assert_called_once_with("reports.slack.send.error", 1)
    assert recipient.type == ReportRecipientType.SLACK
    assert recipient.recipient_config_json == '{"target": "private-channel"}'


@pytest.mark.parametrize(
    "probe_error,expected_exception",
    [
        (
            SlackV2ProbeError(
                "Slack v2 availability probe failed: service_unavailable"
            ),
            ReportScheduleSystemErrorsException,
        ),
        (
            SlackV2ProbeClientError("Slack v2 availability probe failed: invalid_auth"),
            ReportScheduleClientErrorsException,
        ),
    ],
    ids=["system", "client"],
)
def test_send_classifies_probe_failure_for_file_reports(
    app: SupersetApp,
    mocker: MockerFixture,
    probe_error: SlackV2ProbeError,
    expected_exception: type[Exception],
) -> None:
    """Slack capability probe failures retain system/client classification."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps({"target": "private-channel"}),
    )
    report_schedule = ReportSchedule(
        name="Private channel report",
        recipients=[recipient],
    )
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_execution_context = _active_report_context()
    notification_content = NotificationContent(
        name="Private channel report",
        header_data={
            "notification_format": "PNG",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": ["private-channel"],
            "execution_id": "execution_id_example",
        },
        screenshots=[_valid_png()],
        description="File-bearing report",
        url="https://superset.example/report",
    )
    mocker.patch(
        "superset.reports.notifications.slack.should_use_v2_api",
        side_effect=probe_error,
    )
    slack_client = mocker.patch("superset.reports.notifications.slack.get_slack_client")
    mocker.patch("superset.reports.notifications.slack.g", logs_context={})

    with pytest.raises(expected_exception) as exc_info:
        report_state._send(notification_content, [recipient])

    assert str(probe_error) in exc_info.value.errors[0].message
    slack_client.assert_not_called()


def test_send_classifies_malformed_file_recipient_as_client_error(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """Malformed file recipients retain actionable client classification."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps({}),
    )
    report_schedule = ReportSchedule(
        name="Private channel report",
        recipients=[recipient],
    )
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_execution_context = _active_report_context()
    notification_content = NotificationContent(
        name="Private channel report",
        header_data={
            "notification_format": "PNG",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": [],
            "execution_id": "execution_id_example",
        },
        screenshots=[_valid_png()],
        description="File-bearing report",
        url="https://superset.example/report",
    )
    mocker.patch(
        "superset.reports.notifications.slack.should_use_v2_api",
        return_value=True,
    )
    channel_search = mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
    )
    slack_client = mocker.patch("superset.reports.notifications.slack.get_slack_client")
    mocker.patch("superset.reports.notifications.slack.g", logs_context={})

    with pytest.raises(ReportScheduleClientErrorsException) as exc_info:
        report_state._send(notification_content, [recipient])

    assert "No recipients saved in the report" in exc_info.value.errors[0].message
    slack_client.assert_not_called()
    channel_search.assert_not_called()
    assert recipient.type == ReportRecipientType.SLACK
    assert recipient.recipient_config_json == "{}"


def test_send_does_not_fall_back_to_slack_v1_for_file_uploads(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """A failed v2 migration must not retry a retired v1 file upload."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACK,
        recipient_config_json=json.dumps({"target": "private-channel"}),
    )
    report_schedule = ReportSchedule(
        name="Private channel report",
        recipients=[recipient],
    )
    report_state = BaseReportState(
        report_schedule,
        "January 1, 2021",
        "execution_id_example",
    )
    report_state._report_execution_context = _active_report_context()
    notification_content = NotificationContent(
        name="Private channel report",
        header_data={
            "notification_format": "PNG",
            "notification_type": "Report",
            "editors": [],
            "notification_source": None,
            "chart_id": None,
            "dashboard_id": None,
            "slack_channels": ["private-channel"],
            "execution_id": "execution_id_example",
        },
        screenshots=[_valid_png()],
        description="File-bearing report",
        url="https://superset.example/report",
    )
    mocker.patch(
        "superset.reports.notifications.slack.should_use_v2_api",
        return_value=True,
    )
    mocker.patch(
        "superset.reports.notifications.slack_channel_resolver.get_channels_with_search_and_cache_status",
        return_value=([], False),
    )
    slack_client = mocker.patch("superset.reports.notifications.slack.get_slack_client")
    mocker.patch("superset.reports.notifications.slack.g", logs_context={})

    with pytest.raises(ReportScheduleClientErrorsException) as exc_info:
        report_state._send(notification_content, report_schedule.recipients)

    error_message = str(exc_info.value.errors[0].message)
    assert "Slack v1 file uploads are no longer supported" in error_message
    assert "`channels:read` and `groups:read`" in error_message
    assert "Could not find the following channels: private-channel" in error_message
    slack_client.return_value.files_upload.assert_not_called()
    slack_client.return_value.chat_postMessage.assert_not_called()
    assert recipient.type == ReportRecipientType.SLACK
    assert recipient.recipient_config_json == '{"target": "private-channel"}'


# ---------------------------------------------------------------------------
# Tier 1: _update_query_context + create_log
# ---------------------------------------------------------------------------


def test_update_query_context_wraps_screenshot_failure(mocker: MockerFixture) -> None:
    """_update_query_context wraps ScreenshotFailedError as CsvFailedError."""
    schedule = mocker.Mock(spec=ReportSchedule)
    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._report_schedule = schedule
    mocker.patch.object(
        state,
        "_get_screenshots",
        side_effect=ReportScheduleScreenshotFailedError("boom"),
    )
    with pytest.raises(ReportScheduleCsvFailedError, match="query context"):
        state._update_query_context()


def test_update_query_context_wraps_screenshot_failure_xlsx(
    mocker: MockerFixture,
) -> None:
    """_update_query_context surfaces the caller's error class (XLSX, not CSV)."""
    schedule = mocker.Mock(spec=ReportSchedule)
    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._report_schedule = schedule
    mocker.patch.object(
        state,
        "_get_screenshots",
        side_effect=ReportScheduleScreenshotFailedError("boom"),
    )
    with pytest.raises(ReportScheduleXlsxFailedError, match="query context"):
        state._update_query_context(ReportScheduleXlsxFailedError)


def test_update_query_context_wraps_screenshot_timeout(mocker: MockerFixture) -> None:
    """_update_query_context wraps ScreenshotTimeout as CsvFailedError."""
    schedule = mocker.Mock(spec=ReportSchedule)
    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._report_schedule = schedule
    mocker.patch.object(
        state,
        "_get_screenshots",
        side_effect=ReportScheduleScreenshotTimeout(),
    )
    with pytest.raises(ReportScheduleCsvFailedError, match="query context"):
        state._update_query_context()


def test_create_log_stale_data_raises_unexpected_error(mocker: MockerFixture) -> None:
    """StaleDataError during create_log should rollback and raise UnexpectedError."""
    from sqlalchemy.orm.exc import StaleDataError

    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_value = None
    schedule.last_value_row_json = None
    schedule.last_state = ReportState.WORKING

    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._report_schedule = schedule

    mock_db = mocker.patch("superset.commands.report.execute.db")
    mock_db.session.commit.side_effect = StaleDataError("stale")
    # Prevent SQLAlchemy from inspecting the mock schedule during log creation
    mocker.patch(
        "superset.commands.report.execute.ReportExecutionLog",
        return_value=mocker.Mock(),
    )

    with pytest.raises(ReportScheduleUnexpectedError):
        state.create_log()
    mock_db.session.rollback.assert_called_once()


# ---------------------------------------------------------------------------
# Tier 2: _get_notification_content branches
# ---------------------------------------------------------------------------


def _make_notification_state(
    mocker: MockerFixture,
    *,
    report_format: ReportDataFormat = ReportDataFormat.PNG,
    schedule_type: ReportScheduleType = ReportScheduleType.REPORT,
    has_chart: bool = True,
    email_subject: str | None = None,
    chart_name: str = "My Chart",
    dashboard_title: str = "My Dashboard",
) -> BaseReportState:
    """Build a BaseReportState with a mock schedule for notification tests."""
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.type = schedule_type
    schedule.report_format = report_format
    schedule.name = "Test Schedule"
    schedule.description = "desc"
    schedule.email_subject = email_subject
    schedule.force_screenshot = False
    schedule.working_timeout = None
    schedule.recipients = []
    schedule.editors = []
    schedule.missing_dashboard_references.return_value = []

    if has_chart:
        schedule.chart = mocker.Mock()
        schedule.chart.slice_name = chart_name
        schedule.dashboard = None
    else:
        schedule.chart = None
        schedule.dashboard = mocker.Mock()
        schedule.dashboard.dashboard_title = dashboard_title
        schedule.dashboard.uuid = "dash-uuid"
        schedule.dashboard.id = 1

    schedule.extra = {}

    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._report_schedule = schedule

    # Stub helpers that _get_notification_content calls
    mocker.patch.object(state, "_get_log_data", return_value={})
    mocker.patch.object(state, "_get_url", return_value="http://example.com")

    return state


def _active_report_context() -> ReportExecutionContext:
    return ReportExecutionContext(
        execution_id=UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524"),
        report_schedule_id=11,
        deadline=ReportExecutionDeadline(
            total_seconds=900,
            started_at=0,
            _clock=lambda: 0,
        ),
    )


@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_png_screenshot(
    mock_ff, mocker: MockerFixture
) -> None:
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(mocker, report_format=ReportDataFormat.PNG)
    mocker.patch.object(state, "_get_screenshots", return_value=[b"img1", b"img2"])

    content = state._get_notification_content()
    assert content.screenshots == [b"img1", b"img2"]
    assert content.text is None


def test_slack_retry_deadline_flows_from_report_state_to_transport(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """One absolute execution deadline reaches every Slack v2 destination."""
    app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"] = False
    state = _make_notification_state(mocker, report_format=ReportDataFormat.PNG)
    state._report_execution_context = _active_report_context()
    mocker.patch.object(state, "_get_screenshots", return_value=[_valid_png()])
    deadline_factory = mocker.patch(
        "superset.commands.report.execute.get_slack_send_retry_deadline",
        return_value=123.0,
    )
    mocker.patch("superset.reports.notifications.slackv2.get_slack_client")
    send_to_channels = mocker.patch(
        "superset.reports.notifications.slackv2.send_to_slack_channels"
    )
    recipient = ReportRecipients(
        type=ReportRecipientType.SLACKV2,
        recipient_config_json='{"target": "C1"}',
    )

    content = state._get_notification_content()
    state._send_notification(content, recipient)

    assert content.slack_retry_deadline == 123.0
    deadline_factory.assert_called_once_with(None)
    assert send_to_channels.call_args.kwargs["retry_deadline"] == 123.0


@pytest.mark.parametrize(
    ("schedule_type", "report_format", "content"),
    [
        (
            ReportScheduleType.REPORT,
            ReportDataFormat.PNG,
            NotificationContent(
                name="report",
                header_data=_make_notification_header(),
                screenshots=[b"png"],
            ),
        ),
        (
            ReportScheduleType.REPORT,
            ReportDataFormat.PDF,
            NotificationContent(
                name="report", header_data=_make_notification_header(), pdf=b"%PDF"
            ),
        ),
        (
            ReportScheduleType.ALERT,
            ReportDataFormat.PNG,
            NotificationContent(
                name="alert",
                header_data=_make_notification_header(),
                screenshots=[b"png"],
            ),
        ),
        (
            ReportScheduleType.ALERT,
            ReportDataFormat.PDF,
            NotificationContent(
                name="alert", header_data=_make_notification_header(), pdf=b"%PDF"
            ),
        ),
    ],
)
def test_rejected_capture_blocks_every_rendered_delivery_path(
    mocker: MockerFixture,
    schedule_type: ReportScheduleType,
    report_format: ReportDataFormat,
    content: NotificationContent,
) -> None:
    state = _make_notification_state(
        mocker,
        report_format=report_format,
        schedule_type=schedule_type,
    )
    report_context = _active_report_context()
    report_context.reject_capture("blank_combined")
    state._report_execution_context = report_context
    recipient = mocker.Mock(spec=ReportRecipients)
    send_notification = mocker.patch.object(state, "_send_notification")

    with pytest.raises(
        ReportScheduleScreenshotFailedError,
        match="capture validation did not produce an accepted artifact",
    ):
        state._send(content, [recipient])

    send_notification.assert_not_called()


def test_rejected_capture_does_not_block_text_failure_notification(
    mocker: MockerFixture,
) -> None:
    state = _make_notification_state(mocker, report_format=ReportDataFormat.PDF)
    report_context = _active_report_context()
    report_context.reject_capture("blank_combined")
    state._report_execution_context = report_context
    recipient = mocker.Mock(spec=ReportRecipients)
    send_notification = mocker.patch.object(state, "_send_notification")
    content = NotificationContent(
        name="failed report",
        header_data=_make_notification_header(),
        text="The report capture failed",
    )

    state._send(content, [recipient])

    send_notification.assert_called_once_with(content, recipient)


@pytest.mark.parametrize(
    "content",
    [
        NotificationContent(
            name="report",
            header_data=_make_notification_header(),
            screenshots=[b"png"],
        ),
        NotificationContent(
            name="report", header_data=_make_notification_header(), pdf=b"%PDF"
        ),
    ],
    ids=["png", "pdf"],
)
def test_rendered_delivery_without_capture_context_fails_closed(
    mocker: MockerFixture,
    content: NotificationContent,
) -> None:
    state = _make_notification_state(mocker)
    recipient = mocker.Mock(spec=ReportRecipients)
    send_notification = mocker.patch.object(state, "_send_notification")

    with pytest.raises(
        ReportScheduleScreenshotFailedError,
        match="capture validation did not produce an accepted artifact",
    ):
        state._send(content, [recipient])

    send_notification.assert_not_called()


@pytest.mark.parametrize("recipient_type", list(ReportRecipientType))
def test_notification_dry_run_omits_recipient_configuration(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    recipient_type: ReportRecipientType,
) -> None:
    """Dry-run diagnostics must not expose webhook URLs or other destinations."""
    state = _make_notification_state(mocker)
    state._report_schedule.name = "test alert"
    recipient = ReportRecipients(
        type=recipient_type,
        recipient_config_json=json.dumps(
            {"target": "https://hooks.example.com/private-marker?key=query-marker"}
        ),
    )
    notification = mocker.patch(
        "superset.commands.report.execute.create_notification"
    ).return_value
    mocker.patch.dict(
        "superset.commands.report.execute.app.config",
        {"ALERT_REPORTS_NOTIFICATION_DRY_RUN": True},
    )
    content = NotificationContent(
        name="report", header_data=_make_notification_header()
    )

    with caplog.at_level("INFO"):
        state._send_notification(content, recipient)

    assert (
        f"Would send {recipient_type} notification for alert test alert. "
        "ALERT_REPORTS_NOTIFICATION_DRY_RUN is enabled, "
        "set it to False to send notifications."
    ) in [record.getMessage() for record in caplog.records]
    assert "private-marker" not in caplog.text
    assert "query-marker" not in caplog.text
    assert "hooks.example.com" not in caplog.text
    notification.send.assert_not_called()


def test_direct_notification_send_cannot_bypass_capture_rejection(
    mocker: MockerFixture,
) -> None:
    state = _make_notification_state(mocker)
    report_context = _active_report_context()
    report_context.reject_capture("blank_tile:1/2")
    state._report_execution_context = report_context
    recipient = mocker.Mock(spec=ReportRecipients)
    create_notification = mocker.patch(
        "superset.commands.report.execute.create_notification"
    )
    content = NotificationContent(
        name="report", header_data=_make_notification_header(), pdf=b"%PDF"
    )

    with pytest.raises(ReportScheduleScreenshotFailedError):
        state._send_notification(content, recipient)

    create_notification.assert_not_called()


def test_slack_retry_deadline_clamps_elapsed_working_timeout(
    mocker: MockerFixture,
) -> None:
    """An exhausted report timeout produces an already-expired Slack deadline."""
    state = _make_notification_state(mocker)
    state._report_schedule.working_timeout = 10
    state._start_dttm = naive_utcnow() - timedelta(seconds=11)
    mocker.patch("superset.commands.report.execute.time.monotonic", return_value=50.0)
    deadline_factory = mocker.patch(
        "superset.commands.report.execute.get_slack_send_retry_deadline",
        side_effect=lambda deadline: deadline,
    )

    assert state._get_slack_retry_deadline() == 50.0
    deadline_factory.assert_called_once_with(50.0)


@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_png_empty_returns_error(
    mock_ff, mocker: MockerFixture
) -> None:
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(mocker, report_format=ReportDataFormat.PNG)
    mocker.patch.object(state, "_get_screenshots", return_value=[])

    content = state._get_notification_content()
    assert content.text == "Unexpected missing screenshot"


@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_csv_format(mock_ff, mocker: MockerFixture) -> None:
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(
        mocker, report_format=ReportDataFormat.CSV, has_chart=True
    )
    mocker.patch.object(state, "_get_data", return_value=b"col1,col2\n1,2")

    content = state._get_notification_content()
    assert content.csv == b"col1,col2\n1,2"
    assert content.xlsx is None
    assert content.scheduled_dttm == state._scheduled_dttm


@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_xlsx_format(
    mock_ff: MagicMock, mocker: MockerFixture
) -> None:
    """XLSX-format reports populate ``NotificationContent.xlsx`` (not ``csv``)."""
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(
        mocker, report_format=ReportDataFormat.XLSX, has_chart=True
    )
    mocker.patch.object(state, "_get_data", return_value=b"xlsx_bytes")

    content = state._get_notification_content()
    assert content.xlsx == b"xlsx_bytes"
    assert content.csv is None


@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_xlsx_rejects_dashboard(
    mock_ff, mocker: MockerFixture
) -> None:
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(
        mocker, report_format=ReportDataFormat.XLSX, has_chart=False
    )

    with pytest.raises(
        ReportScheduleXlsxFailedError,
        match="XLSX reports are only supported for chart schedules",
    ):
        state._get_notification_content()


@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_text_format(mock_ff, mocker: MockerFixture) -> None:
    import pandas as pd

    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(
        mocker, report_format=ReportDataFormat.TEXT, has_chart=True
    )
    df = pd.DataFrame({"a": [1]})
    mocker.patch.object(state, "_get_embedded_data", return_value=df)

    content = state._get_notification_content()
    assert content.embedded_data is not None
    assert list(content.embedded_data.columns) == ["a"]


@patch("superset.commands.report.execute.feature_flag_manager")
def test_text_alert_skips_embedded_table_with_attachments_disabled(
    mock_ff, mocker: MockerFixture
) -> None:
    """A condition-only alert does not fetch chart data for an inline TEXT table."""
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(
        mocker,
        report_format=ReportDataFormat.TEXT,
        schedule_type=ReportScheduleType.ALERT,
    )
    mocker.patch(
        "superset.commands.report.execute.ReportConfigDAO.get_effective_value",
        return_value=False,
    )
    get_embedded_data = mocker.patch.object(state, "_get_embedded_data")
    resolve_executor = mocker.patch(
        "superset.commands.report.execute.resolve_executor_user"
    )

    content = state._get_notification_content()

    get_embedded_data.assert_not_called()
    resolve_executor.assert_not_called()
    assert content.embedded_data is None


@pytest.mark.parametrize(
    "email_subject,has_chart,expected_name",
    [
        ("Custom Subject", True, "Custom Subject"),
        (None, True, "Test Schedule: My Chart"),
        (None, False, "Test Schedule: My Dashboard"),
    ],
    ids=["email_subject", "chart_name", "dashboard_name"],
)
@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_name(
    mock_ff,
    mocker: MockerFixture,
    email_subject: str | None,
    has_chart: bool,
    expected_name: str,
) -> None:
    """Notification name comes from email_subject, chart, or dashboard."""
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(
        mocker,
        report_format=ReportDataFormat.PNG,
        email_subject=email_subject,
        has_chart=has_chart,
    )
    mocker.patch.object(state, "_get_screenshots", return_value=[_valid_png()])

    content = state._get_notification_content()
    assert content.name == expected_name


# ---------------------------------------------------------------------------
# Tier 3: State machine top-level branches
# ---------------------------------------------------------------------------


def _make_state_instance(
    mocker: MockerFixture,
    cls: type,
    *,
    schedule_type: ReportScheduleType = ReportScheduleType.ALERT,
    last_state: ReportState = ReportState.NOOP,
    grace_period: int = 3600,
    working_timeout: int = 3600,
) -> BaseReportState:
    """Create a state-machine state instance with a mocked schedule."""
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.type = schedule_type
    schedule.last_state = last_state
    schedule.grace_period = grace_period
    schedule.working_timeout = working_timeout
    schedule.missing_dashboard_references.return_value = []
    schedule.last_eval_dttm = naive_utcnow()
    schedule.name = "Test"
    schedule.editors = []
    schedule.recipients = []
    schedule.force_screenshot = False
    schedule.extra = {}
    schedule.retry_on_failure = False
    schedule.retry_max_attempts = 3
    schedule.retry_attempt = 0
    schedule.retry_scheduled_dttm = None
    schedule.execution_owner = None
    schedule.send_failed_reports = False
    schedule.retry_notify_owners = True
    schedule.retry_notify_recipients = False

    instance = cls(schedule, naive_utcnow(), uuid4())
    instance._report_schedule = schedule
    return instance


def _make_stuck_working_state(
    mocker: MockerFixture,
    *,
    with_context: bool = True,
    previous_window: datetime | None = None,
    owner: str | None = None,
    reset_log: Any = None,
) -> tuple[ReportWorkingState, MagicMock, Mock, MagicMock]:
    """A WORKING schedule whose execution is past its working timeout."""
    state = _make_state_instance(
        mocker,
        ReportWorkingState,
        schedule_type=ReportScheduleType.REPORT,
        last_state=ReportState.WORKING,
    )
    assert isinstance(state, ReportWorkingState)
    schedule = state._report_schedule
    schedule.id = 11
    schedule.execution_owner = owner
    schedule.execution_window = previous_window
    if with_context:
        state._report_execution_context = ReportExecutionContext(
            execution_id=state._execution_id,
            report_schedule_id=11,
            deadline=ReportExecutionDeadline(
                total_seconds=3600, started_at=time.monotonic()
            ),
        )
    mocker.patch.object(state, "is_on_working_timeout", return_value=True)
    query = mocker.patch("superset.commands.report.execute.db.session.query")
    query.return_value.filter.return_value.update.return_value = 1
    stuck_log = mocker.Mock(
        end_dttm=naive_utcnow() - timedelta(hours=2),
        uuid=uuid4(),
    )
    mocker.patch(
        "superset.commands.report.execute.ReportScheduleDAO.find_last_entered_working_log",
        return_value=stuck_log,
    )
    find_reset = mocker.patch(
        "superset.commands.report.execute.ReportScheduleDAO.find_stuck_reset_log",
        return_value=reset_log,
    )
    return state, query.return_value.filter.return_value.update, stuck_log, find_reset


def test_working_state_timeout_resets_to_noop_and_retries(
    mocker: MockerFixture,
) -> None:
    """A stuck execution is taken over, logged as a NOOP reset and retried."""
    state, cas_update, stuck_log, find_reset = _make_stuck_working_state(
        mocker, previous_window=naive_utcnow() - timedelta(days=1)
    )
    create_log = mocker.patch.object(state, "create_log")
    update_and_log = mocker.patch.object(state, "update_report_schedule_and_log")
    notify = mocker.patch.object(state, "_notify_working_timeout")
    retry_cls = mocker.patch(
        "superset.commands.report.execute.ReportNotTriggeredErrorState"
    )

    state.next()

    find_reset.assert_called_once_with(state._report_schedule, stuck_log.uuid)
    # Ownership moves to this invocation in the same compare-and-set that
    # releases the stuck execution, so no other worker can claim in between.
    assert cas_update.call_args.args[0] == {
        ReportSchedule.execution_owner: str(state._execution_id),
        ReportSchedule.execution_window: normalize_window(state._scheduled_dttm),
        ReportSchedule.last_eval_dttm: mock.ANY,
    }
    create_log.assert_called_once_with(
        REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
        include_execution_warnings=False,
        log_state=ReportState.NOOP,
        reuse_working_log=False,
    )
    update_and_log.assert_not_called()
    notify.assert_not_called()
    retry_cls.assert_called_once()
    retry_context = retry_cls.call_args.args[3]
    assert retry_context.execution_claimed is True
    assert retry_cls.call_args.args[2] == state._execution_id
    retry_cls.return_value.next.assert_called_once_with()
    assert state.took_over_stuck_execution is True


def test_working_state_takeover_flag_waits_for_reset_commit(
    mocker: MockerFixture,
) -> None:
    """
    The takeover only counts once the NOOP reset commits it. If that commit
    fails the UPDATE rolls back, so a same-id copy may own the live retry and
    the boundary must not treat this run as its owner.
    """
    state, _, _, _ = _make_stuck_working_state(
        mocker, previous_window=naive_utcnow() - timedelta(days=1)
    )
    mocker.patch.object(
        state,
        "create_log",
        side_effect=ReportScheduleUnexpectedError("commit failed"),
    )
    retry_cls = mocker.patch(
        "superset.commands.report.execute.ReportNotTriggeredErrorState"
    )

    with pytest.raises(ReportScheduleUnexpectedError):
        state.next()

    assert state.took_over_stuck_execution is False
    retry_cls.assert_not_called()


def test_working_state_timeout_retry_after_reset_succeeds(
    mocker: MockerFixture,
) -> None:
    """The immediate retry runs the normal execution and ends in SUCCESS."""
    state, _, _, _ = _make_stuck_working_state(mocker)
    schedule = state._report_schedule
    create_log = mocker.patch.object(BaseReportState, "create_log")

    def record_state(
        new_state: ReportState, error_message: str | None = None, **kwargs: Any
    ) -> None:
        schedule.last_state = new_state

    update_and_log = mocker.patch.object(
        BaseReportState, "update_report_schedule_and_log", side_effect=record_state
    )
    send = mocker.patch.object(ReportNotTriggeredErrorState, "send")

    state.next()

    create_log.assert_called_once_with(
        REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
        include_execution_warnings=False,
        log_state=ReportState.NOOP,
        reuse_working_log=False,
    )
    send.assert_called_once_with()
    assert [call.args[0] for call in update_and_log.call_args_list] == [
        ReportState.WORKING,
        ReportState.SUCCESS,
    ]
    assert update_and_log.call_args.kwargs["error_message"] is None
    assert schedule.last_state == ReportState.SUCCESS


def test_working_state_timeout_after_failed_retry_falls_back_to_error(
    mocker: MockerFixture,
) -> None:
    """A stuck execution that was itself a reset retry is not retried again."""
    stuck_owner = uuid4()
    state, cas_update, _, find_reset = _make_stuck_working_state(
        mocker,
        owner=str(stuck_owner),
        reset_log=mocker.Mock(),
    )
    update_and_log = mocker.patch.object(state, "update_report_schedule_and_log")
    notify = mocker.patch.object(state, "_notify_working_timeout")
    retry_cls = mocker.patch(
        "superset.commands.report.execute.ReportNotTriggeredErrorState"
    )

    with pytest.raises(ReportScheduleWorkingTimeoutError):
        state.next()

    # The owner claim identifies the stuck execution even without its log.
    find_reset.assert_called_once_with(state._report_schedule, stuck_owner)
    assert cas_update.call_args.args[0] == {ReportSchedule.execution_owner: None}
    update_and_log.assert_called_once_with(
        ReportState.ERROR,
        error_message=str(ReportScheduleWorkingTimeoutError()),
    )
    notify.assert_called_once_with(str(ReportScheduleWorkingTimeoutError()))
    retry_cls.assert_not_called()


def test_working_state_timeout_same_window_falls_back_to_error(
    mocker: MockerFixture,
) -> None:
    """A redelivery of the stuck execution's own window is never re-executed."""
    state, cas_update, _, find_reset = _make_stuck_working_state(mocker)
    state._report_schedule.execution_window = normalize_window(state._scheduled_dttm)
    update_and_log = mocker.patch.object(state, "update_report_schedule_and_log")
    notify = mocker.patch.object(state, "_notify_working_timeout")
    retry_cls = mocker.patch(
        "superset.commands.report.execute.ReportNotTriggeredErrorState"
    )

    with pytest.raises(ReportScheduleWorkingTimeoutError):
        state.next()

    find_reset.assert_not_called()
    assert cas_update.call_args.args[0] == {ReportSchedule.execution_owner: None}
    update_and_log.assert_called_once_with(
        ReportState.ERROR,
        error_message=str(ReportScheduleWorkingTimeoutError()),
    )
    notify.assert_called_once()
    retry_cls.assert_not_called()


def test_working_state_timeout_same_execution_id_falls_back_to_error(
    mocker: MockerFixture,
) -> None:
    """A redelivery carrying the stuck execution's own id is never re-executed."""
    state, cas_update, _, find_reset = _make_stuck_working_state(mocker)
    state._report_schedule.execution_owner = str(state._execution_id)
    update_and_log = mocker.patch.object(state, "update_report_schedule_and_log")
    notify = mocker.patch.object(state, "_notify_working_timeout")
    retry_cls = mocker.patch(
        "superset.commands.report.execute.ReportNotTriggeredErrorState"
    )

    with pytest.raises(ReportScheduleWorkingTimeoutError):
        state.next()

    # The id match short-circuits before the stuck-reset log lookup.
    find_reset.assert_not_called()
    assert cas_update.call_args.args[0] == {ReportSchedule.execution_owner: None}
    update_and_log.assert_called_once_with(
        ReportState.ERROR,
        error_message=str(ReportScheduleWorkingTimeoutError()),
    )
    notify.assert_called_once()
    retry_cls.assert_not_called()


def test_working_state_timeout_lost_takeover_does_not_retry(
    mocker: MockerFixture,
) -> None:
    """Another worker winning the compare-and-set leaves the retry to it."""
    state, cas_update, _, _ = _make_stuck_working_state(mocker)
    cas_update.return_value = 0
    create_log = mocker.patch.object(state, "create_log")
    retry_cls = mocker.patch(
        "superset.commands.report.execute.ReportNotTriggeredErrorState"
    )

    with pytest.raises(ReportSchedulePreviousWorkingError):
        state.next()

    create_log.assert_not_called()
    retry_cls.assert_not_called()


@pytest.mark.parametrize("in_grace_period", [False, True])
def test_working_timeout_notification_respects_error_grace_period(
    mocker: MockerFixture, in_grace_period: bool
) -> None:
    """Owners hear about a working timeout at most once per grace period."""
    state = _make_state_instance(mocker, ReportWorkingState)
    assert isinstance(state, ReportWorkingState)
    mocker.patch.object(state, "is_in_error_grace_period", return_value=in_grace_period)
    send_error = mocker.patch.object(state, "send_error")
    create_log = mocker.patch.object(state, "create_log")

    state._notify_working_timeout("timed out")

    if in_grace_period:
        send_error.assert_not_called()
        create_log.assert_not_called()
    else:
        assert send_error.call_args.args[1] == "timed out"
        create_log.assert_called_once_with(
            REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
            log_state=ReportState.ERROR,
            reuse_working_log=False,
        )


def test_working_timeout_notification_failure_is_swallowed(
    mocker: MockerFixture,
) -> None:
    """A failed notification must not mask the working timeout itself."""
    state = _make_state_instance(mocker, ReportWorkingState)
    assert isinstance(state, ReportWorkingState)
    mocker.patch.object(state, "is_in_error_grace_period", return_value=False)
    mocker.patch.object(state, "send_error", side_effect=RuntimeError("smtp down"))
    create_log = mocker.patch.object(state, "create_log")
    mock_db = mocker.patch("superset.commands.report.execute.db")

    state._notify_working_timeout("timed out")

    mock_db.session.rollback.assert_called_once_with()
    create_log.assert_not_called()


def test_working_state_still_working_raises_previous_working(
    mocker: MockerFixture,
) -> None:
    """Working state not yet timed out should raise PreviousWorkingError."""
    state = _make_state_instance(mocker, ReportWorkingState)
    mocker.patch.object(state, "is_on_working_timeout", return_value=False)
    mocker.patch.object(state, "create_log")

    with pytest.raises(ReportSchedulePreviousWorkingError):
        state.next()

    state.create_log.assert_called_once_with(  # type: ignore[attr-defined]
        error_message=str(ReportSchedulePreviousWorkingError()),
        log_state=ReportState.ERROR,
        reuse_working_log=False,
    )


def test_working_timeout_replay_delegates_single_terminal_update(
    mocker: MockerFixture,
) -> None:
    state = _make_state_instance(
        mocker,
        ReportWorkingState,
        schedule_type=ReportScheduleType.REPORT,
        last_state=ReportState.WORKING,
    )
    mocker.patch.object(state, "is_on_working_timeout", return_value=True)
    mocker.patch(
        "superset.commands.report.execute.db.session.query"
    ).return_value.filter.return_value.update.return_value = 1
    working_log = mocker.Mock()
    working_log.uuid = state._execution_id
    working_log.state = ReportState.WORKING
    working_log.end_dttm = naive_utcnow() - timedelta(minutes=20)
    mocker.patch(
        "superset.commands.report.execute.ReportScheduleDAO.find_last_entered_working_log",
        return_value=working_log,
    )
    mocker.patch.object(state, "_notify_working_timeout")
    update = mocker.patch.object(state, "update_report_schedule_and_log")

    with pytest.raises(ReportScheduleWorkingTimeoutError):
        state.next()

    update.assert_called_once_with(
        ReportState.ERROR,
        error_message=str(ReportScheduleWorkingTimeoutError()),
    )
    assert working_log.state == ReportState.WORKING


def test_stale_recovery_delegates_terminal_update_without_delivery(
    mocker: MockerFixture,
) -> None:
    """Recovery unblocks the schedule without racing the old worker's audit row."""
    state = _make_state_instance(
        mocker,
        ReportWorkingState,
        schedule_type=ReportScheduleType.REPORT,
        last_state=ReportState.WORKING,
    )
    mocker.patch.object(state, "is_on_working_timeout", return_value=True)
    mocker.patch(
        "superset.commands.report.execute.db.session.query"
    ).return_value.filter.return_value.update.return_value = 1
    working_log = mocker.Mock()
    working_log.uuid = uuid4()
    working_log.state = ReportState.WORKING
    working_log.error_message = None
    working_log.end_dttm = naive_utcnow() - timedelta(minutes=20)
    mocker.patch(
        "superset.commands.report.execute.ReportScheduleDAO.find_last_entered_working_log",
        return_value=working_log,
    )
    recovered_next = mocker.patch.object(ReportNotTriggeredErrorState, "next")
    mocker.patch.object(state, "_notify_working_timeout")
    update = mocker.patch.object(state, "update_report_schedule_and_log")

    with pytest.raises(ReportScheduleWorkingTimeoutError):
        state.next()

    update.assert_called_once_with(
        ReportState.ERROR,
        error_message=str(ReportScheduleWorkingTimeoutError()),
    )
    assert working_log.state == ReportState.WORKING
    assert working_log.error_message is None
    recovered_next.assert_not_called()


def test_report_working_state_recovery_is_bounded_by_execution_budget(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """A lost report worker is unblocked once the effective budget elapses.

    The effective budget is min(global budget, working_timeout); with a
    deployment-tightened 900s budget, a schedule whose working_timeout is
    still the one-hour default stops blocking after 15 minutes, not 60.
    """
    state = _make_state_instance(
        mocker,
        ReportWorkingState,
        schedule_type=ReportScheduleType.REPORT,
        last_state=ReportState.WORKING,
        working_timeout=3600,
    )
    working_log = mocker.Mock()
    working_log.end_dttm = naive_utcnow() - timedelta(minutes=20)
    mocker.patch(
        "superset.commands.report.execute.ReportScheduleDAO.find_last_entered_working_log",
        return_value=working_log,
    )

    app.config["ALERT_REPORTS_EXECUTION_BUDGET_SECONDS"] = 900
    try:
        assert state.is_on_working_timeout()
    finally:
        app.config["ALERT_REPORTS_EXECUTION_BUDGET_SECONDS"] = 3600


def test_soft_timeout_transitions_report_out_of_working(
    mocker: MockerFixture,
) -> None:
    state = _make_state_instance(
        mocker,
        ReportNotTriggeredErrorState,
        schedule_type=ReportScheduleType.REPORT,
    )
    mocker.patch.object(state, "send", side_effect=SoftTimeLimitExceeded())
    mock_update = mocker.patch.object(state, "update_report_schedule_and_log")
    send_error = mocker.patch.object(state, "send_error")

    with pytest.raises(SoftTimeLimitExceeded):
        state.next()

    assert mock_update.call_args_list[0] == mocker.call(ReportState.WORKING)
    assert mock_update.call_args_list[1] == mocker.call(
        ReportState.ERROR,
        error_message="celery_soft_timeout",
    )
    send_error.assert_not_called()


def test_budget_timeout_transitions_report_without_error_delivery(
    mocker: MockerFixture,
) -> None:
    state = _make_state_instance(
        mocker,
        ReportNotTriggeredErrorState,
        schedule_type=ReportScheduleType.REPORT,
    )
    timeout = ReportExecutionBudgetExceededError(
        "chart_readiness",
        elapsed_seconds=690,
        remaining_seconds=210,
    )
    mocker.patch.object(state, "send", side_effect=timeout)
    mock_update = mocker.patch.object(state, "update_report_schedule_and_log")
    send_error = mocker.patch.object(state, "send_error")

    with pytest.raises(ReportExecutionBudgetExceededError):
        state.next()

    assert mock_update.call_args_list == [
        mocker.call(ReportState.WORKING),
        mocker.call(
            ReportState.ERROR,
            error_message="report_execution_budget_exhausted:chart_readiness",
        ),
    ]
    send_error.assert_not_called()


def test_success_state_grace_period_returns_without_sending(
    mocker: MockerFixture,
) -> None:
    """Alert in grace period should set GRACE state and not send."""
    state = _make_state_instance(
        mocker,
        ReportSuccessState,
        schedule_type=ReportScheduleType.ALERT,
    )
    mocker.patch.object(state, "is_in_grace_period", return_value=True)
    mocker.patch.object(state, "update_report_schedule_and_log")
    mock_send = mocker.patch.object(state, "send")

    state.next()

    mock_send.assert_not_called()
    state.update_report_schedule_and_log.assert_called_once_with(  # type: ignore[attr-defined]
        ReportState.GRACE,
        error_message=str(ReportScheduleAlertGracePeriodError()),
    )


def test_not_triggered_error_state_send_failure_logs_error_and_reraises(
    mocker: MockerFixture,
) -> None:
    """When send() fails in NOOP/ERROR state, error should be logged and re-raised."""
    state = _make_state_instance(
        mocker,
        ReportNotTriggeredErrorState,
        schedule_type=ReportScheduleType.REPORT,
    )
    send_error = RuntimeError("send failed")
    mocker.patch.object(state, "send", side_effect=send_error)
    mocker.patch.object(state, "update_report_schedule_and_log")
    mocker.patch.object(state, "is_in_error_grace_period", return_value=True)

    with pytest.raises(RuntimeError, match="send failed"):
        state.next()

    # Should have logged WORKING, then ERROR
    calls = state.update_report_schedule_and_log.call_args_list  # type: ignore[attr-defined]
    assert calls[0].args[0] == ReportState.WORKING
    assert calls[1].args[0] == ReportState.ERROR
    error_msg = calls[1].kwargs.get("error_message") or (
        calls[1].args[1] if len(calls[1].args) > 1 else ""
    )
    assert "send failed" in error_msg


def test_not_triggered_error_state_success_clears_retry_state(
    mocker: MockerFixture,
) -> None:
    """A successful retry clears its persisted retry-window state."""
    state = _make_state_instance(
        mocker,
        ReportNotTriggeredErrorState,
        schedule_type=ReportScheduleType.REPORT,
    )
    state._report_schedule.retry_attempt = 2
    state._report_schedule.retry_scheduled_dttm = naive_utcnow()
    mocker.patch.object(state, "send")
    mock_update = mocker.patch.object(state, "update_report_schedule_and_log")

    state.next()

    assert state._report_schedule.retry_attempt == 0
    assert state._report_schedule.retry_scheduled_dttm is None
    assert mock_update.call_args_list == [
        mocker.call(ReportState.WORKING),
        mocker.call(ReportState.SUCCESS, error_message=None),
    ]


# ---------------------------------------------------------------------------
# Phase 1 remaining gaps
# ---------------------------------------------------------------------------


def test_get_dashboard_urls_no_state_fallback(
    mocker: MockerFixture, app: SupersetApp
) -> None:
    """No dashboard state in extra -> standard dashboard URL, not permalink."""
    mock_report_schedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.force_screenshot = False
    mock_report_schedule.extra = {}  # no dashboard state
    mock_report_schedule.dashboard = mocker.Mock()
    mock_report_schedule.dashboard.uuid = "dash-uuid-123"
    mock_report_schedule.dashboard.id = 42
    mock_report_schedule.recipients = []
    mock_report_schedule.get_native_filters_params.return_value = ("", [])

    state = BaseReportState(mock_report_schedule, "Jan 1", "exec_id")
    state._report_schedule = mock_report_schedule

    result = state.get_dashboard_urls()

    assert len(result) == 1
    assert "dashboard/" in result[0]
    assert "dashboard/p/" not in result[0]  # not a permalink


def test_success_state_alert_command_error_sends_error_and_reraises(
    mocker: MockerFixture,
) -> None:
    """AlertCommand exception -> send_error + ERROR state with marker."""
    state = _make_state_instance(
        mocker, ReportSuccessState, schedule_type=ReportScheduleType.ALERT
    )
    mocker.patch.object(state, "is_in_grace_period", return_value=False)
    mocker.patch.object(state, "update_report_schedule_and_log")
    mocker.patch.object(state, "send_error")
    mocker.patch(
        "superset.commands.report.execute.AlertCommand"
    ).return_value.run.side_effect = RuntimeError("alert boom")

    with pytest.raises(RuntimeError, match="alert boom"):
        state.next()

    state.send_error.assert_called_once()  # type: ignore[attr-defined]
    calls = state.update_report_schedule_and_log.call_args_list  # type: ignore[attr-defined]
    # First call: WORKING, second call: ERROR with marker
    assert calls[0].args[0] == ReportState.WORKING
    assert calls[1].args[0] == ReportState.ERROR
    assert (
        calls[1].kwargs.get("error_message")
        == REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER
    )


def test_success_state_send_error_logs_and_reraises(
    mocker: MockerFixture,
) -> None:
    """send() exception for REPORT type -> ERROR state + re-raise."""
    state = _make_state_instance(
        mocker, ReportSuccessState, schedule_type=ReportScheduleType.REPORT
    )
    mocker.patch.object(state, "send", side_effect=RuntimeError("send boom"))
    mocker.patch.object(state, "is_in_error_grace_period", return_value=False)
    mocker.patch.object(state, "create_log")
    mocker.patch.object(state, "send_error")
    mocker.patch.object(state, "update_report_schedule_and_log")

    with pytest.raises(RuntimeError, match="send boom"):
        state.next()

    calls = state.update_report_schedule_and_log.call_args_list  # type: ignore[attr-defined]
    assert calls[-1].args[0] == ReportState.ERROR


@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_pdf_format(mock_ff, mocker: MockerFixture) -> None:
    """PDF report format branch produces pdf content."""
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(mocker, report_format=ReportDataFormat.PDF)
    mocker.patch.object(state, "_get_pdf", return_value=b"%PDF-fake")

    content = state._get_notification_content()
    assert content.pdf == b"%PDF-fake"
    assert content.text is None


# ---------------------------------------------------------------------------
# Phase 1 gap closure: state machine, feature flag, create_log, success path
# ---------------------------------------------------------------------------


def test_state_machine_unknown_state_raises_not_found(
    mocker: MockerFixture,
) -> None:
    """State machine raises StateNotFoundError when last_state matches no class."""
    schedule = mocker.Mock(spec=ReportSchedule)
    # Use a string that isn't in any state class's current_states
    schedule.last_state = "NONEXISTENT_STATE"

    sm = ReportScheduleStateMachine(uuid4(), schedule, naive_utcnow())
    with pytest.raises(ReportScheduleStateNotFoundError):
        sm.run()


@patch("superset.commands.report.execute.feature_flag_manager")
def test_get_notification_content_alert_no_flag_skips_attachment(
    mock_ff, mocker: MockerFixture
) -> None:
    """Alert with ALERTS_ATTACH_REPORTS=False skips screenshot/pdf/csv attachment."""
    mock_ff.is_feature_enabled.return_value = False
    state = _make_notification_state(
        mocker,
        report_format=ReportDataFormat.PNG,
        schedule_type=ReportScheduleType.ALERT,
        has_chart=True,
    )
    mock_screenshots = mocker.patch.object(state, "_get_screenshots")
    mocker.patch(
        "superset.commands.report.execute.ReportConfigDAO.get_effective_value",
        return_value=False,
    )

    content = state._get_notification_content()

    # _get_screenshots should NOT be called — the attachment block is skipped
    mock_screenshots.assert_not_called()
    assert content.screenshots == []
    assert content.text is None


@pytest.mark.parametrize("schedule_type", list(ReportScheduleType))
@pytest.mark.parametrize("report_format", list(ReportDataFormat))
@pytest.mark.parametrize("attach_flag", [False, True])
def test_should_build_execution_context(
    mocker: MockerFixture,
    schedule_type: ReportScheduleType,
    report_format: ReportDataFormat,
    attach_flag: bool,
) -> None:
    """Ownership fencing covers alerts even when they do not attach images."""
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=attach_flag,
    )
    model = mocker.Mock(spec=ReportSchedule)
    model.type = schedule_type
    model.report_format = report_format
    assert _should_build_execution_context(model) is True
    from superset.commands.report.execute import _uses_report_capture_contract

    assert _uses_report_capture_contract(model) is (
        schedule_type == ReportScheduleType.REPORT
        or (
            attach_flag
            and report_format in (ReportDataFormat.PNG, ReportDataFormat.PDF)
        )
    )


@pytest.mark.parametrize("working_timeout", [7200, None])
@pytest.mark.parametrize("kill", [False, True])
def test_alert_deadline_preserves_schedule_timeout(
    app: SupersetApp, working_timeout: int | None, kill: bool
) -> None:
    """Long-running alerts are not capped by the report-only global budget."""
    from superset.commands.report.execute import _execution_budget_seconds

    app.config["ALERT_REPORTS_EXECUTION_BUDGET_SECONDS"] = 3600
    app.config["ALERT_REPORTS_WORKING_TIME_OUT_KILL"] = kill
    app.config["ALERT_REPORTS_WORKING_SOFT_TIME_OUT_LAG"] = 10
    model = ReportSchedule(
        type=ReportScheduleType.ALERT, working_timeout=working_timeout
    )
    assert _execution_budget_seconds(model) == (
        7210 if kill and working_timeout else float("inf")
    )


@pytest.mark.parametrize("kill,working_timeout", [(False, 7200), (True, None)])
@pytest.mark.parametrize(
    "route", ["csv_get", "csv_post", "xlsx_get", "xlsx_post", "text"]
)
def test_unlimited_alert_data_transport(
    app: SupersetApp,
    mocker: MockerFixture,
    kill: bool,
    working_timeout: int | None,
    route: str,
) -> None:
    """Exercise real urllib/socket requests for unlimited alert export settings."""
    from dataclasses import replace
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from superset.commands.report.execute import _execution_budget_seconds

    payload = json.dumps(
        {
            "result": [
                {
                    "data": [{"value": 42}],
                    "coltypes": [0],
                    "colnames": ["value"],
                    "indexnames": [0],
                }
            ]
        }
    ).encode()
    requests: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            """Serve a valid embedded-data payload over a real socket."""
            requests.append(self.command)
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:  # noqa: N802
            """Consume the export request before returning its bytes."""
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.do_GET()

        def log_message(self, format: str, *args: Any) -> None:
            """Keep test server access logs quiet."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        app.config["ALERT_REPORTS_WORKING_TIME_OUT_KILL"] = kill
        app.config["ALERT_REPORTS_CSV_REQUEST_TIMEOUT"] = None
        state = BaseReportState(create_report_schedule(mocker), naive_utcnow(), uuid4())
        state._report_schedule.type = ReportScheduleType.ALERT
        state._report_schedule.working_timeout = working_timeout
        url_mock, _ = _mock_xlsx_chart_data_dependencies(mocker, state)
        url = f"http://127.0.0.1:{server.server_port}/data"
        url_mock.return_value = url
        mocker.patch("superset.commands.report.execute.get_url_path", return_value=url)
        mocker.patch.object(state, "_get_chart_data_request_payload", return_value={})
        if route.endswith("post") or route == "text":
            state._report_schedule.chart.query_context = "{}"
        state._report_execution_context = replace(
            _active_report_context(),
            deadline=ReportExecutionDeadline(
                total_seconds=_execution_budget_seconds(state._report_schedule)
            ),
        )
        if route == "text":
            assert state._get_embedded_data().iloc[0, 0] == 42
        else:
            result_format = (
                ChartDataResultFormat.XLSX
                if route.startswith("xlsx")
                else ChartDataResultFormat.CSV
            )
            assert state._get_data(result_format) == payload
        assert requests == [
            "POST" if route.endswith("post") or route == "text" else "GET"
        ]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize(
    "budget,requested,expected",
    [(float("inf"), None, None), (float("inf"), 5, 5), (10, None, 10), (10, 5, 5)],
)
def test_phase_timeout_preserves_finite_limits(
    mocker: MockerFixture,
    budget: float,
    requested: float | None,
    expected: float | None,
) -> None:
    """Only unbounded transport waits become None; finite caps stay enforced."""
    from dataclasses import replace

    state = _make_state_instance(mocker, BaseReportState)
    state._report_execution_context = replace(
        _active_report_context(),
        deadline=ReportExecutionDeadline(
            total_seconds=budget, started_at=0, _clock=lambda: 0
        ),
    )
    assert (
        state._phase_timeout("data_generation", requested_seconds=requested) == expected
    )


def test_send_error_restricts_diagnostics_to_editors(mocker: MockerFixture) -> None:
    """Configured recipients must not receive the diagnostic editor-only notice."""
    state = _make_state_instance(mocker, BaseReportState)
    state._report_schedule.editors = _make_mock_editors(mocker, [1])
    state._report_schedule.recipients = [mocker.Mock(spec=ReportRecipients)]
    mocker.patch.object(
        state, "_get_log_data", return_value=_make_notification_header()
    )
    mocker.patch.object(state, "_get_url", return_value="https://example.com")
    send = mocker.patch.object(state, "_send")
    state.send_error("failure", "useful diagnostic")
    content, recipients = send.call_args.args
    assert content.is_editor_error
    assert content.text == "useful diagnostic"
    assert [
        json.loads(recipient.recipient_config_json)["target"]
        for recipient in recipients
    ] == ["user1@example.com"]


@pytest.mark.parametrize(
    "report_format",
    [
        ReportDataFormat.CSV,
        ReportDataFormat.XLSX,
        ReportDataFormat.TEXT,
        ReportDataFormat.PNG,
    ],
)
@pytest.mark.parametrize("unlimited", [False, True])
def test_alert_bootstrap_retains_original_capture_contract(
    mocker: MockerFixture, report_format: ReportDataFormat, unlimited: bool
) -> None:
    """Ownership context must not enable strict capture for data-only alerts."""
    from dataclasses import replace
    from math import isfinite

    state = BaseReportState(create_report_schedule(mocker), naive_utcnow(), uuid4())
    state._report_schedule.type = ReportScheduleType.ALERT
    state._report_schedule.report_format = report_format
    state._report_execution_context = _active_report_context()
    if unlimited:
        state._report_execution_context = replace(
            state._report_execution_context,
            deadline=ReportExecutionDeadline(total_seconds=float("inf")),
        )
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.report.execute.resolve_executor_user",
        return_value=(mocker.Mock(), "executor"),
    )
    mocker.patch.object(state, "_get_url", return_value="https://example.com/chart")
    screenshot = mocker.patch(
        "superset.commands.report.execute.ChartScreenshot"
    ).return_value.get_screenshot
    for_delivery = report_format == ReportDataFormat.PNG
    image = _valid_png() if for_delivery else b"discarded capture"
    screenshot.return_value = image
    assert state._get_screenshots(for_delivery=for_delivery) == [image]
    capture_context = screenshot.call_args.kwargs["report_execution_context"]
    if report_format == ReportDataFormat.PNG:
        assert capture_context is not None
        assert isfinite(capture_context.deadline.total_seconds)
        assert (
            capture_context.deadline.total_seconds
            <= state._report_execution_context.deadline.total_seconds
        )
        capture_context.reject_capture("test rejection")
        assert state._report_execution_context.capture_was_rejected
    else:
        assert capture_context is None


@pytest.mark.parametrize("global_enabled,opt_in", [(False, True), (True, False)])
def test_disabled_retry_command_calls_fenced_cancellation(
    mocker: MockerFixture, global_enabled: bool, opt_in: bool
) -> None:
    """The task boundary releases a matching disabled retry before returning."""
    window = datetime(2026, 9, 15)
    command = AsyncExecuteReportScheduleCommand(
        str(uuid4()), 11, window, is_retry=True, expected_owner="owner"
    )
    schedule = ReportSchedule(
        id=11,
        retry_on_failure=opt_in,
        last_state=ReportState.RETRYING,
        retry_scheduled_dttm=window,
    )
    mocker.patch.object(command, "_load_model", return_value=schedule)
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=global_enabled,
    )
    cancel = mocker.patch(
        "superset.commands.report.execute.cancel_disabled_retry", return_value=True
    )
    machine = mocker.patch(
        "superset.commands.report.execute.ReportScheduleStateMachine"
    )
    command.run()
    cancel.assert_called_once_with(
        mocker.ANY, 11, window, "owner", retries_enabled=global_enabled
    )
    machine.assert_not_called()


def test_working_timeout_handles_missing_log_timestamp(mocker: MockerFixture) -> None:
    """A legacy in-flight log may not have an end timestamp."""
    state = _make_state_instance(mocker, BaseReportState)
    state._report_schedule.execution_owner = None
    state._report_schedule.last_eval_dttm = naive_utcnow()
    log = mocker.Mock(end_dttm=None)
    mocker.patch(
        "superset.commands.report.execute.ReportScheduleDAO.find_last_entered_working_log",
        return_value=log,
    )
    assert state.is_on_working_timeout() is False


def test_create_log_success_commits(mocker: MockerFixture) -> None:
    """Successful create_log creates a log entry and commits."""
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_value = "42"
    schedule.last_value_row_json = '{"col": 42}'
    schedule.last_state = ReportState.SUCCESS

    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._report_schedule = schedule

    mock_db = mocker.patch("superset.commands.report.execute.db")
    # No in-flight WORKING "trigger" row exists for this execution, so create_log
    # inserts a fresh row rather than promoting an existing one.
    mock_db.session.query.return_value.filter.return_value.first.return_value = None
    mock_log_cls = mocker.patch(
        "superset.commands.report.execute.ReportExecutionLog",
        return_value=mocker.Mock(),
    )

    state.create_log(error_message=None)

    mock_log_cls.assert_called_once()
    mock_db.session.add.assert_called_once()
    mock_db.session.commit.assert_called_once()
    mock_db.session.rollback.assert_not_called()


def test_create_log_includes_execution_warnings_with_error(
    mocker: MockerFixture,
) -> None:
    """A recipient failure does not hide warnings from successful recipients."""
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_value = None
    schedule.last_value_row_json = None
    schedule.last_state = ReportState.ERROR

    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._execution_warnings.append("Slack v1 fallback is deprecated")

    mock_db = mocker.patch("superset.commands.report.execute.db")
    working_log = mocker.Mock()
    mock_db.session.query.return_value.filter.return_value.first.return_value = (
        working_log
    )

    state.create_log(error_message="Email delivery failed")

    assert working_log.error_message == (
        "Slack v1 fallback is deprecated;Email delivery failed"
    )


def test_create_log_preserves_error_notification_marker(
    mocker: MockerFixture,
) -> None:
    """Execution warnings do not alter the grace-period lookup marker."""
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_value = None
    schedule.last_value_row_json = None
    schedule.last_state = ReportState.ERROR

    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._execution_warnings.append("Slack v1 fallback is deprecated")

    mock_db = mocker.patch("superset.commands.report.execute.db")
    mock_db.session.query.return_value.filter.return_value.first.return_value = None
    marker_log = mocker.Mock()
    mocker.patch(
        "superset.commands.report.execute.ReportExecutionLog",
        return_value=marker_log,
    )

    state.create_log(error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER)

    assert marker_log.error_message == REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER
    mock_db.session.add.assert_called_once_with(marker_log)


def test_create_log_excludes_warnings_from_secondary_error(
    mocker: MockerFixture,
) -> None:
    """A failed error notification does not duplicate the primary warning."""
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_value = None
    schedule.last_value_row_json = None
    schedule.last_state = ReportState.ERROR

    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._execution_warnings.append("Slack v1 fallback is deprecated")

    mock_db = mocker.patch("superset.commands.report.execute.db")
    mock_db.session.query.return_value.filter.return_value.first.return_value = None
    notification_failure_log = mocker.Mock()
    mocker.patch(
        "superset.commands.report.execute.ReportExecutionLog",
        return_value=notification_failure_log,
    )

    state.create_log(
        error_message="Error notification failed",
        include_execution_warnings=False,
    )

    assert notification_failure_log.error_message == "Error notification failed"
    mock_db.session.add.assert_called_once_with(notification_failure_log)


def test_create_log_promotes_same_execution_working_row_without_duplicate(
    mocker: MockerFixture,
) -> None:
    execution_id = UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524")
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_state = ReportState.ERROR
    schedule.last_value = None
    schedule.last_value_row_json = None
    working_log = mocker.Mock()

    mock_db = mocker.patch("superset.commands.report.execute.db")
    mock_db.session.query.return_value.filter.return_value.first.return_value = (
        working_log
    )
    log_cls = mocker.patch("superset.commands.report.execute.ReportExecutionLog")
    state = BaseReportState(
        schedule,
        naive_utcnow(),
        execution_id,
    )

    state.create_log(error_message="working timeout")

    assert working_log.state == ReportState.ERROR
    assert working_log.error_message == "working timeout"
    log_cls.assert_not_called()
    mock_db.session.add.assert_not_called()
    mock_db.session.commit.assert_called_once()


def test_terminal_persistence_retry_promotes_owned_working_execution(
    mocker: MockerFixture,
) -> None:
    execution_id = UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524")
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_state = ReportState.WORKING
    schedule.dashboard_id = 805
    schedule.chart_id = None
    working_log = mocker.Mock()
    working_log.uuid = execution_id
    working_log.report_schedule = schedule

    mock_db = mocker.patch("superset.commands.report.execute.db")
    filtered_query = mock_db.session.query.return_value.filter.return_value
    filtered_query.first.return_value = working_log
    filtered_query.order_by.return_value.first.return_value = working_log

    assert persist_owned_report_execution_terminal_error(
        11,
        execution_id,
        "Failed taking a screenshot readiness allocation expired",
        "ReportScheduleScreenshotFailedError",
    )

    assert working_log.state == ReportState.ERROR
    assert (
        working_log.error_message
        == "Failed taking a screenshot readiness allocation expired"
    )
    filtered_query.update.assert_called_once()
    assert (
        filtered_query.update.call_args.args[0][ReportSchedule.last_state]
        == ReportState.ERROR
    )
    mock_db.session.commit.assert_called_once()


def test_alert_log_context_fallback_is_self_identifying(
    mocker: MockerFixture,
) -> None:
    """Alerts run without a ReportExecutionContext by design; their fallback
    log context must still identify the capture kind and schedule so alert
    log lines are distinguishable from report captures."""
    execution_id = UUID("a92a71bd-91ed-41f4-a297-cb9c8da52450")
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.type = ReportScheduleType.ALERT
    schedule.id = 11
    schedule.dashboard_id = None
    schedule.chart_id = 19495

    state = BaseReportState(schedule, naive_utcnow(), execution_id)

    context = state._log_context
    assert "capture_kind=alert" in context
    assert f"execution_id={execution_id}" in context
    assert "report_schedule_id=11" in context
    assert "chart_id=19495" in context


def test_terminal_persistence_retry_survives_database_failure(
    mocker: MockerFixture,
) -> None:
    """The last-resort retry must swallow its own DB failure: roll back, log,
    and return False so the report's original exception is never masked."""
    execution_id = UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524")
    mock_db = mocker.patch("superset.commands.report.execute.db")
    mock_logger = mocker.patch("superset.commands.report.execute.logger")
    mock_db.session.query.side_effect = Exception("database connection lost")

    assert not persist_owned_report_execution_terminal_error(
        11,
        execution_id,
        "boom",
        "ReportScheduleWorkingTimeoutError",
    )

    # One pre-emptive rollback on entry, one in the exception handler.
    assert mock_db.session.rollback.call_count == 2
    mock_db.session.commit.assert_not_called()
    assert any(
        "terminal_persistence_retry_failed" in call.args[0]
        for call in mock_logger.exception.call_args_list
    )


def _exhausted_report_context(execution_id: UUID) -> ReportExecutionContext:
    return ReportExecutionContext(
        execution_id=execution_id,
        report_schedule_id=11,
        deadline=ReportExecutionDeadline(
            total_seconds=0.01,
            started_at=time.monotonic() - 10,
        ),
    )


def test_delivery_phase_gate_noops_without_report_context(
    mocker: MockerFixture,
) -> None:
    mock_logger = mocker.patch("superset.commands.report.execute.logger")

    log_report_delivery_phase(None, None, "start", enforce_budget=True)

    mock_logger.info.assert_not_called()


def test_delivery_phase_gate_raises_when_budget_exhausted(
    mocker: MockerFixture,
) -> None:
    execution_id = UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524")

    with pytest.raises(ReportExecutionBudgetExceededError):
        log_report_delivery_phase(
            _exhausted_report_context(execution_id),
            None,
            "start",
            enforce_budget=True,
        )


def test_delivery_phase_logging_without_enforcement_does_not_raise(
    mocker: MockerFixture,
) -> None:
    """enforce_budget=False is the post-send log call: it must record the
    phase even when the budget is exhausted, not raise mid-notification."""
    execution_id = UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524")
    mock_logger = mocker.patch("superset.commands.report.execute.logger")

    log_report_delivery_phase(
        _exhausted_report_context(execution_id),
        None,
        "sent",
        enforce_budget=False,
    )

    assert any(
        call.args and call.args[0].startswith("report_delivery_")
        for call in mock_logger.info.call_args_list
    )


def test_terminal_persistence_retry_does_not_overwrite_newer_execution(
    mocker: MockerFixture,
) -> None:
    execution_id = UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524")
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_state = ReportState.WORKING
    schedule.dashboard_id = 805
    schedule.chart_id = None
    working_log = mocker.Mock()
    working_log.uuid = execution_id
    working_log.report_schedule = schedule
    newer_working_log = mocker.Mock()
    newer_working_log.uuid = uuid4()

    mock_db = mocker.patch("superset.commands.report.execute.db")
    filtered_query = mock_db.session.query.return_value.filter.return_value
    filtered_query.first.return_value = working_log
    filtered_query.order_by.return_value.first.return_value = newer_working_log

    assert persist_owned_report_execution_terminal_error(
        11,
        execution_id,
        "Failed taking a screenshot readiness allocation expired",
        "ReportScheduleScreenshotFailedError",
    )

    assert working_log.state == ReportState.ERROR
    assert schedule.last_state == ReportState.WORKING
    mock_db.session.commit.assert_called_once()


def test_success_state_report_sends_and_logs_success(
    mocker: MockerFixture,
) -> None:
    """REPORT type success path: send() + update state to SUCCESS."""
    state = _make_state_instance(
        mocker,
        ReportSuccessState,
        schedule_type=ReportScheduleType.REPORT,
    )
    state._report_schedule.retry_attempt = 2
    state._report_schedule.retry_scheduled_dttm = naive_utcnow()
    mock_send = mocker.patch.object(state, "send")
    mock_update = mocker.patch.object(state, "update_report_schedule_and_log")

    state.next()

    mock_send.assert_called_once()
    assert state._report_schedule.retry_attempt == 0
    assert state._report_schedule.retry_scheduled_dttm is None
    # WORKING is set before send() (concurrency guard against duplicate sends),
    # then SUCCESS after.
    assert mock_update.call_args_list == [
        mocker.call(ReportState.WORKING),
        mocker.call(ReportState.SUCCESS, error_message=None),
    ]


def test_delivery_budget_exhaustion_does_not_send_notification(
    mocker: MockerFixture,
) -> None:
    state = _make_state_instance(
        mocker,
        BaseReportState,
        schedule_type=ReportScheduleType.REPORT,
    )
    deadline = ReportExecutionDeadline(
        total_seconds=900,
        started_at=0,
        _clock=lambda: 880,
    )
    state._report_execution_context = ReportExecutionContext(
        execution_id=state._execution_id,
        report_schedule_id=11,
        dashboard_id=805,
        expected_chart_count=52,
        deadline=deadline,
        cleanup_reserve_seconds=30,
    )
    recipient = mocker.Mock(spec=ReportRecipients)
    notification = mocker.patch(
        "superset.commands.report.execute.create_notification"
    ).return_value

    with pytest.raises(ReportExecutionBudgetExceededError):
        state._send(
            NotificationContent(
                name="report", header_data=state._get_log_data(), text="text"
            ),
            [recipient],
        )

    notification.send.assert_not_called()


def test_incomplete_capture_never_reaches_delivery(mocker: MockerFixture) -> None:
    state = _make_state_instance(
        mocker,
        BaseReportState,
        schedule_type=ReportScheduleType.REPORT,
    )
    mocker.patch.object(
        state,
        "_get_notification_content",
        side_effect=ReportScheduleScreenshotFailedError("not ready"),
    )
    send_notification = mocker.patch.object(state, "_send")

    with pytest.raises(ReportScheduleScreenshotFailedError):
        state.send()

    send_notification.assert_not_called()


def test_success_state_error_logged_when_send_error_raises(
    mocker: MockerFixture,
) -> None:
    """If send_error() itself raises, the schedule must still transition to
    ERROR (not stay stuck in WORKING)."""
    state = _make_state_instance(
        mocker, ReportSuccessState, schedule_type=ReportScheduleType.ALERT
    )
    mocker.patch.object(state, "is_in_grace_period", return_value=False)
    mock_update = mocker.patch.object(state, "update_report_schedule_and_log")
    mocker.patch.object(
        state, "send_error", side_effect=RuntimeError("notification boom")
    )
    mocker.patch(
        "superset.commands.report.execute.AlertCommand"
    ).return_value.run.side_effect = RuntimeError("alert boom")

    # The original alert error propagates...
    with pytest.raises(RuntimeError, match="alert boom"):
        state.next()

    # ...but ERROR was still logged despite send_error() failing.
    states = [call.args[0] for call in mock_update.call_args_list]
    assert ReportState.ERROR in states


@pytest.mark.parametrize(
    "schedule_type",
    [ReportScheduleType.REPORT, ReportScheduleType.ALERT],
)
def test_success_state_send_failure_notifies_owner(
    mocker: MockerFixture,
    schedule_type: ReportScheduleType,
) -> None:
    """A delivery failure from the Success/Grace path must notify the owner,
    mirroring the first-run (ReportNotTriggeredErrorState) path — otherwise a
    previously-successful schedule fails silently (e.g. once a screenshot
    capture starts failing closed)."""
    state = _make_state_instance(
        mocker, ReportSuccessState, schedule_type=schedule_type
    )
    # No retries configured (the default), so _handle_retry_or_error returns
    # False immediately without sending anything.
    mocker.patch.object(state, "is_in_grace_period", return_value=False)
    mocker.patch.object(state, "is_in_error_grace_period", return_value=False)
    mock_update = mocker.patch.object(state, "update_report_schedule_and_log")
    mocker.patch.object(state, "create_log")
    mock_send_error = mocker.patch.object(state, "send_error")
    if schedule_type == ReportScheduleType.ALERT:
        mocker.patch(
            "superset.commands.report.execute.AlertCommand"
        ).return_value.run.return_value = (True, "triggered")
    mocker.patch.object(
        state,
        "send",
        side_effect=ReportScheduleScreenshotFailedError("blank screenshot"),
    )

    with pytest.raises(ReportScheduleScreenshotFailedError, match="blank screenshot"):
        state.next()

    mock_send_error.assert_called_once()
    # The owner-notification path must also persist a terminal ERROR state,
    # not leave the schedule stuck in WORKING (mirrors how the grace-period
    # sibling test asserts the recorded terminal state).
    assert mock_update.call_args_list[-1].args[0] == ReportState.ERROR


@pytest.mark.parametrize(
    "state_cls", [ReportNotTriggeredErrorState, ReportSuccessState]
)
@pytest.mark.parametrize(
    "error_cls",
    [ReportScheduleClientErrorsException, ReportScheduleSystemErrorsException],
)
def test_delivery_failure_is_readable_in_the_log_and_the_notification(
    mocker: MockerFixture,
    state_cls: type[BaseReportState],
    error_cls: type[SupersetErrorsException],
) -> None:
    error = error_cls(
        errors=[
            SupersetError(
                message=message,
                error_type=SupersetErrorType.REPORT_NOTIFICATION_ERROR,
                level=ErrorLevel.ERROR,
            )
            for message in ("smtp down", "channel not found")
        ]
    )
    state = _make_state_instance(
        mocker, state_cls, schedule_type=ReportScheduleType.REPORT
    )
    mocker.patch.object(state, "is_in_error_grace_period", return_value=False)
    mocker.patch.object(state, "create_log")
    mocker.patch.object(state, "send", side_effect=error)
    update = mocker.patch.object(state, "update_report_schedule_and_log")
    send_error = mocker.patch.object(state, "send_error")

    with pytest.raises(error_cls):
        state.next()

    update.assert_called_with(
        ReportState.ERROR, error_message="smtp down;channel not found"
    )
    send_error.assert_called_once_with(
        "Error occurred for Report: Test", "smtp down;channel not found"
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (NotificationError("smtp down"), "smtp down"),
        (NotificationError(), "NotificationError"),
        (
            ReportScheduleWorkingTimeoutError(),
            "Report Schedule reached a working timeout.",
        ),
    ],
)
def test_send_collects_error_messages_as_text(
    mocker: MockerFixture, error: SupersetException, expected: str
) -> None:
    state = _make_state_instance(mocker, ReportSuccessState)
    mocker.patch.object(state, "_send_notification", side_effect=error)

    with pytest.raises(SupersetErrorsException) as exc_info:
        state._send(
            NotificationContent(name="Test", header_data=mocker.Mock()),
            [mocker.Mock(spec=ReportRecipients)],
        )

    assert [type(item.message) for item in exc_info.value.errors] == [str]
    assert str(exc_info.value) == expected


@pytest.mark.parametrize(
    "error_cls",
    [ReportScheduleClientErrorsException, ReportScheduleSystemErrorsException],
)
def test_delivery_errors_can_be_pickled(
    error_cls: type[SupersetErrorsException],
) -> None:
    error = error_cls(
        errors=[
            SupersetError(
                message="smtp down",
                error_type=SupersetErrorType.REPORT_NOTIFICATION_ERROR,
                level=ErrorLevel.ERROR,
            )
        ]
    )

    copy = pickle.loads(pickle.dumps(error))  # noqa: S301

    assert type(copy) is error_cls
    assert copy.errors == error.errors
    assert copy.status == error.status
    assert str(copy) == "smtp down"


def test_success_state_send_failure_skips_notification_in_error_grace(
    mocker: MockerFixture,
) -> None:
    """When inside the error grace period, the Success/Grace path logs ERROR
    but suppresses the (throttled) error notification."""
    state = _make_state_instance(
        mocker, ReportSuccessState, schedule_type=ReportScheduleType.REPORT
    )
    mocker.patch.object(state, "is_in_error_grace_period", return_value=True)
    mock_update = mocker.patch.object(state, "update_report_schedule_and_log")
    mock_send_error = mocker.patch.object(state, "send_error")
    mocker.patch.object(
        state,
        "send",
        side_effect=ReportScheduleScreenshotFailedError("blank screenshot"),
    )

    with pytest.raises(ReportScheduleScreenshotFailedError):
        state.next()

    mock_send_error.assert_not_called()
    states = [call.args[0] for call in mock_update.call_args_list]
    assert ReportState.ERROR in states


@pytest.mark.parametrize(
    ("failure_kind", "expected_message"),
    [
        ("superset_errors", "smtp down;retry failed"),
        ("generic", "smtp down"),
    ],
)
def test_success_state_send_error_failure_overwrites_marker(
    mocker: MockerFixture,
    failure_kind: str,
    expected_message: str,
) -> None:
    """When the Success/Grace path's own error notification fails, the
    notification audit entry records the real failure message instead of the
    success marker, without replacing the terminal execution outcome. This mirrors
    the first-run (ReportNotTriggeredErrorState) path. A SupersetErrorsException
    contributes its joined error messages; any other exception contributes its
    ``str()``."""
    from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
    from superset.exceptions import SupersetErrorsException

    if failure_kind == "superset_errors":
        send_error_exc: Exception = SupersetErrorsException(
            [
                SupersetError(
                    message="smtp down",
                    error_type=SupersetErrorType.REPORT_NOTIFICATION_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                SupersetError(
                    message="retry failed",
                    error_type=SupersetErrorType.REPORT_NOTIFICATION_ERROR,
                    level=ErrorLevel.ERROR,
                ),
            ]
        )
    else:
        send_error_exc = RuntimeError("smtp down")

    state = _make_state_instance(
        mocker, ReportSuccessState, schedule_type=ReportScheduleType.REPORT
    )
    mocker.patch.object(state, "is_in_error_grace_period", return_value=False)
    mock_update = mocker.patch.object(state, "update_report_schedule_and_log")
    mock_log = mocker.patch.object(state, "create_log")
    mock_send_error = mocker.patch.object(
        state, "send_error", side_effect=send_error_exc
    )
    mocker.patch.object(
        state,
        "send",
        side_effect=ReportScheduleScreenshotFailedError("blank screenshot"),
    )

    with pytest.raises(ReportScheduleScreenshotFailedError, match="blank screenshot"):
        state.next()

    mock_send_error.assert_called_once()
    # Notification bookkeeping preserves the original execution failure.
    assert mock_update.call_args_list[-1].kwargs["error_message"] == "blank screenshot"
    mock_log.assert_called_once_with(expected_message, include_execution_warnings=False)


def test_get_url_for_csv_uses_post_processed_type(
    app: SupersetApp,
    mocker: MockerFixture,
) -> None:
    """Regression for #25538: when an alert/report generates a CSV for a
    chart, the URL must request type=POST_PROCESSED so the chart's saved
    filters (including time-range filters) are applied. The original report
    described a chart with a "last 30 days" filter that returned only 14
    rows in the UI, but the alert CSV came back with 219 rows (the entire
    unfiltered table).

    POST_PROCESSED is the marker that propagates the chart's query_context
    -- including its time filter -- through to the CSV renderer. A
    regression that switched to FULL or RAW would replicate the original
    bug.
    """
    from datetime import datetime
    from uuid import UUID

    from superset.commands.report.execute import BaseReportState
    from superset.common.chart_data import ChartDataResultFormat

    app.config.update({"ALERT_REPORTS_EXECUTORS": {}})

    report_schedule = create_report_schedule(mocker)
    report_schedule.force_screenshot = False
    report_schedule.chart_id = report_schedule.chart.id

    state = BaseReportState(
        report_schedule=report_schedule,
        scheduled_dttm=datetime.now(),
        execution_id=UUID("084e7ee6-5557-4ecd-9632-b7f39c9ec524"),
    )

    url = state._get_url(result_format=ChartDataResultFormat.CSV)

    assert "format=csv" in url.lower(), f"expected csv format in URL: {url}"
    assert "type=post_processed" in url.lower(), (
        f"CSV report URL must use type=post_processed so chart filters "
        f"(incl. time filters) are applied; got: {url}; see issue #25538"
    )


def test_get_url_raises_when_target_chart_soft_deleted(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """A dangling chart reference must fail loudly, not fall through.

    Soft delete removed the FK-level guarantee that a report's target chart
    exists: ``ReportSchedule.chart`` is a visibility-filtered relationship,
    so a chart soft-deleted after the report was created loads as ``None``
    while ``chart_id`` is still set. Pre-guard, ``_get_url`` silently fell
    through to the dashboard branch (``dashboard`` also ``None``) and failed
    opaquely; it must instead raise the dedicated, actionable error inside
    the state-machine envelope.
    """
    from superset.commands.report.exceptions import (
        ReportScheduleTargetChartDeletedError,
    )

    report_schedule = mocker.MagicMock()
    report_schedule.chart_id = 42
    report_schedule.chart = None
    report_schedule.dashboard_id = None
    report_schedule.dashboard = None

    state = BaseReportState(report_schedule, naive_utcnow(), uuid4())
    with pytest.raises(ReportScheduleTargetChartDeletedError):
        state._get_url()


def test_get_url_raises_when_target_dashboard_soft_deleted(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """Symmetric twin of the chart-target guard: a dashboard report whose
    visibility-filtered ``dashboard`` relationship loads ``None`` while
    ``dashboard_id`` is set must raise the dedicated error, not fall into
    ``dashboard.id`` on ``None`` (an opaque ``AttributeError``)."""
    from superset.commands.report.exceptions import (
        ReportScheduleTargetDashboardDeletedError,
    )

    report_schedule = mocker.MagicMock()
    report_schedule.chart_id = None
    report_schedule.chart = None
    report_schedule.dashboard_id = 7
    report_schedule.dashboard = None

    state = BaseReportState(report_schedule, naive_utcnow(), uuid4())
    with pytest.raises(ReportScheduleTargetDashboardDeletedError):
        state._get_url()


def test_get_url_uses_valid_chart_with_stale_dashboard_reference(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """A stale non-target dashboard must not block a valid chart report."""
    report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    report_schedule.chart_id = 42
    report_schedule.chart = mocker.sentinel.chart
    report_schedule.dashboard_id = 7
    report_schedule.dashboard = None
    report_schedule.force_screenshot = False
    get_url_path = mocker.patch(
        "superset.commands.report.execute.get_url_path",
        return_value="/chart",
    )

    state = BaseReportState(report_schedule, naive_utcnow(), uuid4())

    assert state._get_url() == "/chart"
    get_url_path.assert_called_once_with(
        "ExploreView.root",
        user_friendly=False,
        form_data=json.dumps({"slice_id": 42}),
        force="false",
    )


def test_get_dashboard_urls_raises_when_target_dashboard_soft_deleted(
    mocker: MockerFixture,
    app_context: None,
) -> None:
    """``get_dashboard_urls`` is entered directly from the async command's
    permalink pre-commit (bypassing ``_get_url``), so it needs — and has —
    the same deleted-target guard."""
    from superset.commands.report.exceptions import (
        ReportScheduleTargetDashboardDeletedError,
    )

    report_schedule = mocker.MagicMock()
    report_schedule.dashboard_id = 7
    report_schedule.dashboard = None

    state = BaseReportState(report_schedule, naive_utcnow(), uuid4())
    with pytest.raises(ReportScheduleTargetDashboardDeletedError):
        state.get_dashboard_urls()


def test_get_url_raises_unexpected_error_when_target_is_missing(
    mocker: MockerFixture,
    app: SupersetApp,
) -> None:
    """A malformed schedule without either target raises a useful error."""
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.id = 42
    mock_report_schedule.name = "orphan_report"
    mock_report_schedule.chart = None
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard = None
    mock_report_schedule.dashboard_id = None
    mock_report_schedule.force_screenshot = False

    class_instance: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    class_instance._report_schedule = mock_report_schedule

    with pytest.raises(ReportScheduleUnexpectedError) as excinfo:
        class_instance._get_url()

    message: str = str(excinfo.value)
    assert "Report schedule 42" in message
    assert "orphan_report" in message
    assert "chart_id=None" in message
    assert "dashboard_id=None" in message


@pytest.mark.parametrize(
    "state_class", [ReportNotTriggeredErrorState, ReportSuccessState]
)
@pytest.mark.parametrize("notification_fails", [False, True])
def test_report_failure_has_one_terminal_outcome(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    state_class: type[BaseReportState],
    notification_fails: bool,
) -> None:
    """Keep notification bookkeeping separate from the execution's terminal log."""
    state = _make_state_instance(
        mocker, state_class, schedule_type=ReportScheduleType.REPORT
    )
    mocker.patch.object(
        state, "send", side_effect=ReportScheduleCsvFailedError("export failed")
    )
    mocker.patch.object(state, "is_in_error_grace_period", return_value=False)
    mock_log = mocker.patch.object(state, "create_log")
    send_error = mocker.patch.object(
        state,
        "send_error",
        side_effect=RuntimeError("notification failed") if notification_fails else None,
    )
    caplog.set_level("INFO", logger="superset.commands.report.execute")
    with pytest.raises(ReportScheduleCsvFailedError, match="export failed"):
        state.next()
    terminals = [
        record.message
        for record in caplog.records
        if "report_execution_terminal" in record.message
    ]
    assert len(terminals) == 1
    assert "export failed" in terminals[0]
    assert state._report_schedule.last_state == ReportState.ERROR
    send_error.assert_called_once()
    assert mock_log.call_args.args[0] == (
        "notification failed"
        if notification_fails
        else REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER
    )
    assert mock_log.call_args.kwargs == {"include_execution_warnings": False}


@pytest.mark.parametrize("post", [False, True])
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    "result_format", [ChartDataResultFormat.CSV, ChartDataResultFormat.XLSX]
)
def test_chart_data_normalizes_transport_timeouts(
    app: SupersetApp,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    post: bool,
    wrapped: bool,
    result_format: ChartDataResultFormat,
) -> None:
    """Both export paths normalize direct and urllib-wrapped socket timeouts."""
    from superset.commands.report.exceptions import (
        ReportScheduleCsvTimeout,
        ReportScheduleXlsxTimeout,
    )

    state = BaseReportState(create_report_schedule(mocker), naive_utcnow(), uuid4())
    _mock_xlsx_chart_data_dependencies(mocker, state)
    if post:
        state._report_schedule.chart.query_context = "{}"
    error = TimeoutError("SECRET timeout reason")
    fetch = mocker.patch(
        "superset.commands.report.execute.BaseReportState._post_chart_data"
        if post
        else "superset.commands.report.execute.get_chart_csv_data",
        side_effect=URLError(error) if wrapped else error,
    )
    expected = (
        ReportScheduleCsvTimeout
        if result_format == ChartDataResultFormat.CSV
        else ReportScheduleXlsxTimeout
    )
    with pytest.raises(expected) as exc:
        state._get_data(result_format)
    fetch.assert_called_once()
    assert "SECRET" not in caplog.text + str(exc.value)


@pytest.mark.parametrize("post", [False, True])
def test_chart_data_http_failure_does_not_expose_request(
    app: SupersetApp,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    post: bool,
) -> None:
    """Transport failure diagnostics never include cookies or export payloads."""
    import traceback
    from email.message import Message
    from io import BytesIO
    from urllib.error import HTTPError

    state = BaseReportState(create_report_schedule(mocker), naive_utcnow(), uuid4())
    get_url, cookies = _mock_xlsx_chart_data_dependencies(mocker, state)
    cookies["session"] = "COOKIE_SECRET"
    get_url.return_value = (
        "https://localhost/api/v1/chart/1/data?form_data=QUERY_SECRET"
    )
    if post:
        state._report_schedule.chart.query_context = (
            '{"queries":[{"sql":"PAYLOAD_SECRET"}]}'
        )
    mocker.patch.dict(app.config, {"ALERT_REPORTS_CSV_REQUEST_RETRY": True})
    opener = mocker.patch("urllib.request.build_opener").return_value
    opener.open.side_effect = HTTPError(
        "https://localhost/chart?form_data=QUERY_SECRET",
        400,
        "REASON_SECRET",
        Message(),
        BytesIO(b'{"message":"BODY_SECRET"}'),
    )
    with pytest.raises(ReportScheduleCsvFailedError, match="status=400") as exc:
        state._get_data(ChartDataResultFormat.CSV)
    opener.open.assert_called_once()
    assert "SECRET" not in caplog.text + str(exc.value)
    assert "SECRET" not in "".join(traceback.format_exception(exc.value))


@pytest.mark.parametrize(
    "row_limit, expected_limit",
    [
        (100, 100),
        (0, 150),
        (None, 150),
        (500000, 150),
        ("15", 15),
        ("250000", 150),
        ("0", 150),
        ("15.0", 15),
        ("-5", 150),
        (-5, 150),
        ("invalid", 150),
        ("NaN", 150),
        ("Infinity", 150),
        ("", 150),
    ],
)
@pytest.mark.parametrize("server_pagination", [True, False])
@pytest.mark.parametrize(
    ("stored_form_data", "params"),
    [
        ("current", "current"),
        ("missing", "current"),
        ("stale", "current"),
        ("current", None),
        ("current", "{}"),
        ("current", "[]"),
        ("current", "invalid"),
    ],
)
def test_embedded_data_uses_export_pagination(
    app: SupersetApp,
    mocker: MockerFixture,
    row_limit: int | str | None,
    expected_limit: int,
    server_pagination: bool,
    stored_form_data: str,
    params: str | None,
) -> None:
    """Embedded tables request all configured rows, not the saved page."""
    from urllib.parse import parse_qs
    from urllib.request import Request

    import pandas as pd

    mocker.patch.dict(app.config, {"SQL_MAX_ROW": 150})
    schedule: ReportSchedule = create_report_schedule(mocker)
    schedule.force_screenshot = True
    schedule.chart.query_context = json.dumps(
        {
            "datasource": {"id": 1, "type": "table"},
            "queries": [
                {"row_limit": 20, "row_offset": 20},
                {"is_rowcount": True},
            ],
            "form_data": {
                "viz_type": "table",
                "server_pagination": server_pagination,
                "row_limit": row_limit,
            },
        }
    )
    context: dict[str, Any] = json.loads(schedule.chart.query_context)
    schedule.chart.params = json.dumps(context["form_data"])
    if params != "current":
        schedule.chart.params = params
    if stored_form_data == "missing":
        context.pop("form_data")
    elif stored_form_data == "stale":
        context["form_data"] = {"viz_type": "pie", "server_pagination": False}
    schedule.chart.query_context = json.dumps(context)
    saved_context: str = schedule.chart.query_context
    state: BaseReportState = BaseReportState(schedule, naive_utcnow(), uuid4())
    mocker.patch.object(
        state, "_get_url", return_value="https://example.com/chart/1/data"
    )
    mocker.patch(
        "superset.commands.report.execute.get_url_path",
        return_value="https://example.com/api/v1/chart/data",
    )
    mocker.patch(
        "superset.commands.report.execute.resolve_executor_user",
        return_value=(mocker.Mock(), "executor"),
    )
    provider: MagicMock = mocker.patch(
        "superset.commands.report.execute.machine_auth_provider_factory"
    )
    provider.instance.get_auth_cookies.return_value = {"session": "executor-cookie"}
    requested: list[Request | str] = []

    def serve(request: Request | str, timeout: float | None) -> MagicMock:
        """Model the chart endpoint returning the requested limit and offset."""
        requested.append(request)
        query: dict[str, Any] = {"row_limit": 20, "row_offset": 20}
        if isinstance(request, Request):
            assert isinstance(request.data, bytes)
            payload: dict[str, Any] = json.loads(
                parse_qs(request.data.decode())["form_data"][0]
            )
            query = payload["queries"][0]
        count: int = query["row_limit"] or 50
        offset: int = query["row_offset"]
        response: MagicMock = mocker.MagicMock()
        response.getcode.return_value = 200
        response.read.return_value = json.dumps(
            {
                "result": [
                    {
                        "data": [{"value": i} for i in range(offset, offset + count)],
                        "coltypes": [0],
                        "colnames": ["value"],
                        "indexnames": list(range(count)),
                    }
                ]
            }
        ).encode()
        assert timeout == app.config["ALERT_REPORTS_CSV_REQUEST_TIMEOUT"]
        return response

    mocker.patch("urllib.request.build_opener").return_value.open.side_effect = serve
    frame: pd.DataFrame = state._get_embedded_data()
    assert len(frame) == (expected_limit if server_pagination else 20)
    assert frame.iloc[0, 0] == (0 if server_pagination else 20)
    assert len(requested) == 1
    request: Request | str = requested[0]
    assert isinstance(request, Request)
    assert request.get_method() == "POST"
    assert request.get_header("Cookie") == "session=executor-cookie"
    assert isinstance(request.data, bytes)
    payload: dict[str, Any] = json.loads(
        parse_qs(request.data.decode())["form_data"][0]
    )
    assert payload["queries"] == (
        [{"row_limit": expected_limit, "row_offset": 0}]
        if server_pagination
        else [{"row_limit": 20, "row_offset": 20}, {"is_rowcount": True}]
    )
    assert payload["form_data"]["viz_type"] == "table"
    assert payload["form_data"]["server_pagination"] is server_pagination
    assert payload["result_format"] == "json"
    assert payload["result_type"] == "post_processed"
    assert payload["force"] is True
    assert payload["datasource"] == {"id": 1, "type": "table"}
    assert schedule.chart.query_context == saved_context


def test_embedded_data_keeps_get_fallback_without_saved_context(
    mocker: MockerFixture,
) -> None:
    """A chart still missing context after bootstrap keeps the legacy GET path."""
    import pandas as pd

    state: BaseReportState = BaseReportState(
        create_report_schedule(mocker), naive_utcnow(), uuid4()
    )
    _mock_xlsx_chart_data_dependencies(mocker, state)
    expected: pd.DataFrame = pd.DataFrame({"value": [42]})
    get_frame: MagicMock = mocker.patch(
        "superset.commands.report.execute.get_chart_dataframe", return_value=expected
    )
    post: MagicMock = mocker.patch.object(state, "_post_chart_data")
    assert state._get_embedded_data() is expected
    get_frame.assert_called_once()
    post.assert_not_called()


@pytest.mark.parametrize(
    ("schedule_type", "custom_height", "expected"),
    [
        (ReportScheduleType.REPORT, None, True),
        (ReportScheduleType.ALERT, None, True),
        (ReportScheduleType.REPORT, 900, False),
    ],
)
def test_dashboard_capture_is_trimmed_unless_the_schedule_pins_a_height(
    mocker: MockerFixture,
    schedule_type: ReportScheduleType,
    custom_height: int | None,
    expected: bool,
) -> None:
    """Reports and alerts end a dashboard capture at its content, but a schedule
    that pins a height gets exactly that height."""
    state = _make_notification_state(
        mocker,
        report_format=ReportDataFormat.PNG,
        schedule_type=schedule_type,
        has_chart=False,
    )
    state._report_schedule.custom_width = None
    state._report_schedule.custom_height = custom_height
    state._report_execution_context = _active_report_context()
    mocker.patch(
        "superset.commands.report.execute.resolve_executor_user",
        return_value=(mocker.Mock(), "executor"),
    )
    mocker.patch.object(state, "get_dashboard_urls", return_value=["/dashboard/1"])
    screenshot_class = mocker.patch(
        "superset.commands.report.execute.DashboardScreenshot"
    )
    screenshot_class.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    screenshot_class.assert_called_once()
    assert screenshot_class.call_args.kwargs.get("trim_to_content") is expected, (
        "DashboardScreenshot is missing the trim_to_content opt-in "
        f"(expected {expected})"
    )


REALISTIC_NATIVE_FILTERS: list[dict[str, Any]] = [
    {
        "nativeFilterId": "NATIVE_FILTER-text",
        "filterType": "filter_select",
        "columnName": "region",
        "filterValues": ["North America", "Smith, Jones & Co", 'O\'Brien "Ltd"'],
    },
    {
        "nativeFilterId": "NATIVE_FILTER-range",
        "filterType": "filter_range",
        "columnName": "revenue",
        "filterValues": [100, 2500],
    },
    {
        "nativeFilterId": "NATIVE_FILTER-time",
        "filterType": "filter_time",
        "columnName": "",
        "filterValues": ["2024-01-01 : 2024-06-30"],
    },
]


def _dashboard_cta_state(
    mocker: MockerFixture,
    dashboard_extra: dict[str, Any] | None,
    report_type: ReportScheduleType = ReportScheduleType.REPORT,
) -> BaseReportState:
    """Build a state around a real ReportSchedule so native filters are real."""
    schedule = ReportSchedule()
    schedule.type = report_type
    schedule.name = "CTA report"
    schedule.chart = None
    schedule.chart_id = None
    schedule.dashboard_id = 123
    schedule.dashboard = mocker.MagicMock()
    schedule.dashboard.id = 123
    schedule.dashboard.uuid = UUID("11111111-1111-1111-1111-111111111111")
    schedule.force_screenshot = False
    schedule.report_format = ReportDataFormat.PNG
    schedule.include_cta = True
    schedule.extra = (
        {"dashboard": dashboard_extra} if dashboard_extra else {}  # type: ignore[typeddict-item]
    )
    return BaseReportState(schedule, datetime(2021, 1, 1), uuid4())


def _expected_native_filters(state: BaseReportState) -> str:
    params, _ = state._report_schedule.get_native_filters_params()
    return params


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_url_user_friendly_includes_native_filters(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.return_value = "key1"
    state = _dashboard_cta_state(
        mocker,
        {"anchor": "TAB-1", "nativeFilters": REALISTIC_NATIVE_FILTERS},
    )

    url = state._get_url(user_friendly=True)

    assert "dashboard/p/key1/" in url
    permalink_state = mock_permalink_cls.call_args.kwargs["state"]
    assert permalink_state["anchor"] == "TAB-1"
    assert permalink_state["urlParams"] == [
        ["native_filters", _expected_native_filters(state)]
    ]
    assert permalink_state["urlParams"][0][1] != "()"


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_url_user_friendly_json_list_anchor_uses_first_tab(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.side_effect = ["key1", "key2"]
    state = _dashboard_cta_state(
        mocker,
        {
            "anchor": json.dumps(["TAB-1", "TAB-2"]),
            "nativeFilters": REALISTIC_NATIVE_FILTERS,
        },
    )

    url = state._get_url(user_friendly=True)

    assert "dashboard/p/key1/" in url
    first_state = mock_permalink_cls.call_args_list[0].kwargs["state"]
    assert first_state["anchor"] == "TAB-1"
    assert first_state["urlParams"] == [
        ["native_filters", _expected_native_filters(state)]
    ]


@pytest.fixture(name="resolvable_executor")
def _resolvable_executor(mocker: MockerFixture) -> None:
    """Resolve a valid executor so permalink-building tests need no user context."""
    mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(MagicMock(is_active=True, username="alice"), "alice"),
    )


def _make_tabbed_filter_schedule(mocker: MockerFixture) -> Any:
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.chart = False
    schedule.chart_id = None
    schedule.dashboard_id = 123
    schedule.dashboard.uuid = UUID("12345678-1234-5678-1234-567812345678")
    schedule.force_screenshot = False
    schedule.type = "report_type"
    schedule.report_format = "report_format"
    schedule.editors = _make_mock_editors(mocker, [1, 2])
    schedule.recipients = []
    schedule.extra = {
        "dashboard": {
            "anchor": json.dumps(["TAB-1", "TAB-2"]),
            "dataMask": {
                "NATIVE_FILTER-1": {
                    "filterState": {"value": ["North America", 'Sales, "EMEA"']}
                },
                "NATIVE_FILTER-2": {"filterState": {"value": [10, 500]}},
                "NATIVE_FILTER-3": {"filterState": {"value": "Last quarter"}},
            },
            "activeTabs": ["TAB-1", "TAB-2"],
            "urlParams": None,
        }
    }
    schedule.get_native_filters_params.return_value = (
        "(NATIVE_FILTER-1:(filterType:filter_select))",
        [],
    )
    return schedule


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_url_user_friendly_bare_anchor(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.return_value = "key1"
    state = _dashboard_cta_state(
        mocker,
        {"anchor": "TAB-9", "nativeFilters": REALISTIC_NATIVE_FILTERS},
    )

    state._get_url(user_friendly=True)

    permalink_state = mock_permalink_cls.call_args.kwargs["state"]
    assert permalink_state["anchor"] == "TAB-9"
    assert permalink_state["urlParams"][-1][0] == "native_filters"


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_url_user_friendly_filters_without_anchor(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.return_value = "key1"
    state = _dashboard_cta_state(
        mocker, {"anchor": "", "nativeFilters": REALISTIC_NATIVE_FILTERS}
    )

    url = state._get_url(user_friendly=True)

    assert "dashboard/p/key1/" in url
    permalink_state = mock_permalink_cls.call_args.kwargs["state"]
    assert permalink_state["urlParams"] == [
        ["native_filters", _expected_native_filters(state)]
    ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_url_user_friendly_preserves_url_params(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.return_value = "key1"
    state = _dashboard_cta_state(
        mocker,
        {
            "anchor": "TAB-1",
            "urlParams": [["standalone", "true"]],
            "nativeFilters": REALISTIC_NATIVE_FILTERS,
        },
    )

    state._get_url(user_friendly=True)

    permalink_state = mock_permalink_cls.call_args.kwargs["state"]
    assert permalink_state["urlParams"] == [
        ["standalone", "true"],
        ["native_filters", _expected_native_filters(state)],
    ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=False)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_url_user_friendly_flag_off_includes_native_filters(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.return_value = "key1"
    state = _dashboard_cta_state(
        mocker, {"anchor": "TAB-1", "nativeFilters": REALISTIC_NATIVE_FILTERS}
    )

    url = state._get_url(user_friendly=True)

    assert "dashboard/p/key1/" in url
    permalink_state = mock_permalink_cls.call_args.kwargs["state"]
    assert permalink_state["urlParams"] == [
        ["native_filters", _expected_native_filters(state)]
    ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_url_user_friendly_empty_state_returns_plain_url(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    state = _dashboard_cta_state(mocker, None)

    url = state._get_url(user_friendly=True)

    assert "/dashboard/11111111-1111-1111-1111-111111111111" in url
    mock_permalink_cls.assert_not_called()


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_url_attachment_free_alert_keeps_bare_dashboard_link(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    state = _dashboard_cta_state(
        mocker,
        {"anchor": "TAB-1", "nativeFilters": REALISTIC_NATIVE_FILTERS},
        report_type=ReportScheduleType.ALERT,
    )
    state._report_schedule.report_format = ReportDataFormat.NONE

    url = state._get_url(user_friendly=True)

    assert "/dashboard/11111111-1111-1111-1111-111111111111" in url
    mock_permalink_cls.assert_not_called()


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_dashboard_urls_missing_executor_raises_not_found(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    """A tab/filter report with no executor fails cleanly, not with AttributeError."""
    schedule = _make_tabbed_filter_schedule(mocker)
    mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(None, None),
    )
    state = BaseReportState(schedule, "January 1, 2021", "execution_id_example")

    with override_user(None):
        with pytest.raises(ReportScheduleExecutorNotFoundError):
            state.get_dashboard_urls()
    mock_permalink_cls.assert_not_called()


@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_dashboard_urls_missing_executor_without_tabs_or_filters_unchanged(
    mocker: MockerFixture,
    app,
) -> None:
    schedule = _make_tabbed_filter_schedule(mocker)
    schedule.extra = {}
    schedule.get_native_filters_params.return_value = (None, [])
    schedule.dashboard.id = 123
    mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(None, None),
    )
    state = BaseReportState(schedule, "January 1, 2021", "execution_id_example")

    with override_user(None):
        urls = state.get_dashboard_urls()
    assert len(urls) == 1
    assert "dashboard" in urls[0]


@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_failure_notification_url_missing_executor_falls_back_to_plain(
    mocker: MockerFixture,
    app,
) -> None:
    schedule = _make_tabbed_filter_schedule(mocker)
    mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(None, None),
    )
    state = BaseReportState(schedule, "January 1, 2021", "execution_id_example")
    plain = mocker.patch.object(
        state, "_get_plain_dashboard_url", return_value="http://plain/dashboard/1/"
    )

    with override_user(None):
        assert state._get_failure_notification_url() == "http://plain/dashboard/1/"
    plain.assert_called_once_with(user_friendly=True)


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_notification_content_url_is_filtered_permalink(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.return_value = "key1"
    state = _dashboard_cta_state(
        mocker, {"anchor": "TAB-1", "nativeFilters": REALISTIC_NATIVE_FILTERS}
    )
    state._report_schedule.report_format = ReportDataFormat.TEXT
    state._report_schedule.type = ReportScheduleType.REPORT
    mocker.patch.object(state, "_attachments_enabled", return_value=False)
    mocker.patch.object(state, "_get_log_data", return_value={})
    mocker.patch.object(state, "_get_screenshots", return_value=[])

    content = state._get_notification_content()

    assert content.url is not None
    assert "dashboard/p/key1/" in content.url
    permalink_state = mock_permalink_cls.call_args.kwargs["state"]
    assert permalink_state["urlParams"] == [
        ["native_filters", _expected_native_filters(state)]
    ]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_url_and_get_dashboard_urls_do_not_duplicate_warnings(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.return_value = "key1"
    state = _dashboard_cta_state(
        mocker,
        {
            "anchor": "TAB-1",
            "nativeFilters": [
                *REALISTIC_NATIVE_FILTERS,
                {"nativeFilterId": "NATIVE_FILTER-bad"},
            ],
        },
    )

    state._get_url(user_friendly=True)
    state.get_dashboard_urls()

    assert len(state._execution_warnings) == 1
    assert "NATIVE_FILTER-bad" in state._execution_warnings[0]


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_failure_notification_url_falls_back_when_dashboard_inaccessible(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    state = _dashboard_cta_state(mocker, None)
    state._report_schedule.report_format = ReportDataFormat.PNG
    mocker.patch.object(
        state,
        "_raise_for_executor_dashboard_access",
        side_effect=ReportScheduleExecutorAccessDeniedError(
            "dashboard", "someone", "denied"
        ),
    )

    url = state._get_failure_notification_url()

    assert "/dashboard/11111111-1111-1111-1111-111111111111" in url
    mock_permalink_cls.assert_not_called()


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_url_user_friendly_empty_anchor_list_falls_back_to_plain_url(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    state = _dashboard_cta_state(
        mocker,
        {"anchor": "[]", "nativeFilters": REALISTIC_NATIVE_FILTERS},
    )

    url = state._get_url(user_friendly=True)
    failure_url = state._get_failure_notification_url()

    assert "/dashboard/11111111-1111-1111-1111-111111111111" in url
    assert "/dashboard/11111111-1111-1111-1111-111111111111" in failure_url
    mock_permalink_cls.assert_not_called()


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
@pytest.mark.usefixtures("resolvable_executor")
def test_get_url_user_friendly_permalink_uses_user_friendly_host(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    mock_permalink_cls.return_value.run.return_value = "key1"
    mocker.patch.dict(
        app.config,
        {
            "WEBDRIVER_BASEURL": "http://internal:8088/",
            "WEBDRIVER_BASEURL_USER_FRIENDLY": "https://superset.example.com/",
        },
    )
    state = _dashboard_cta_state(
        mocker, {"anchor": "TAB-1", "nativeFilters": REALISTIC_NATIVE_FILTERS}
    )

    assert state._get_url(user_friendly=True).startswith(
        "https://superset.example.com/dashboard/p/key1/"
    )


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=False)
def test_failure_notification_url_falls_back_when_permalink_fails(
    mock_permalink_cls, mocker: MockerFixture, app
) -> None:
    from superset.dashboards.permalink.exceptions import (
        DashboardPermalinkCreateFailedError,
    )

    mock_permalink_cls.return_value.run.side_effect = (
        DashboardPermalinkCreateFailedError()
    )
    state = _dashboard_cta_state(mocker, {"nativeFilters": REALISTIC_NATIVE_FILTERS})

    url = state._get_failure_notification_url()

    assert "/dashboard/11111111-1111-1111-1111-111111111111" in url


@patch("superset.commands.report.execute.CreateDashboardPermalinkCommand")
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_failure_notification_url_valid_executor_without_g_user(
    mock_permalink_cls,
    mocker: MockerFixture,
    app,
) -> None:
    """
    The terminal-error fallback sends the failure outside ``override_user``;
    a valid executor must not make that path crash on a missing ``g.user``.
    """
    schedule = _make_tabbed_filter_schedule(mocker)
    executor = mocker.Mock(is_active=True, is_anonymous=False, username="alice")
    mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(executor, "alice"),
    )
    mocker.patch("superset.commands.report.execute.security_manager")
    mocker.patch(
        "superset.commands.report.execute.is_excluded_by_extra_access",
        return_value=False,
    )
    mock_permalink_cls.return_value.run.return_value = "key1"
    state = BaseReportState(schedule, "January 1, 2021", "execution_id_example")

    seen_users: list[Any] = []

    def _run() -> str:
        seen_users.append(get_user())
        return "key1"

    mock_permalink_cls.return_value.run.side_effect = _run

    with override_user(None):
        url = state._get_failure_notification_url()
    assert "dashboard/p/key1" in url
    assert seen_users
    assert all(u is executor for u in seen_users)


@with_feature_flags(ALERT_REPORT_TABS=True)
def test_raise_for_executor_dashboard_access_anonymous_returns_early(
    mocker: MockerFixture,
    app,
) -> None:
    schedule = _make_tabbed_filter_schedule(mocker)
    resolver = mocker.patch("superset.commands.report.execute.get_executor_user")
    raise_for_access = mocker.patch(
        "superset.commands.report.execute.security_manager.raise_for_access"
    )
    state = BaseReportState(schedule, "January 1, 2021", "execution_id_example")

    with override_user(mocker.Mock(is_anonymous=True)):
        state._raise_for_executor_dashboard_access()
    resolver.assert_not_called()
    raise_for_access.assert_not_called()


def test_missing_executor_error_is_not_retried(mocker: MockerFixture) -> None:
    state = _make_state_instance(mocker, BaseReportState)
    state._report_schedule.retry_on_failure = True
    state._report_schedule.retry_attempt = 0
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    retry = mocker.patch.object(state, "_schedule_retry")
    assert not state._handle_retry_or_error(
        "executor not found", ReportScheduleExecutorNotFoundError()
    )
    retry.assert_not_called()


def _make_missing_executor_schedule(mocker: MockerFixture, target: str) -> Any:
    """
    Build a report whose executor cannot be resolved.

    ``target`` is one of ``tab``, ``filters``, ``plain`` (dashboard reports) or
    ``chart``.
    """
    schedule = _make_tabbed_filter_schedule(mocker)
    schedule.id = 1
    schedule.name = "Missing executor"
    schedule.type = ReportScheduleType.REPORT
    schedule.report_format = ReportDataFormat.PNG
    schedule.last_state = ReportState.NOOP
    schedule.grace_period = 3600
    schedule.working_timeout = 3600
    schedule.missing_dashboard_references.return_value = []
    schedule.last_eval_dttm = naive_utcnow()
    schedule.include_cta = True
    schedule.retry_on_failure = True
    schedule.retry_max_attempts = 3
    schedule.retry_attempt = 0
    schedule.retry_scheduled_dttm = None
    schedule.execution_owner = None
    schedule.get_native_filters_params.return_value = (None, [])
    editor = mocker.Mock(type=SubjectType.USER)
    editor.user.email = "owner@example.com"
    schedule.editors = [editor]
    if target == "tab":
        schedule.extra["dashboard"]["dataMask"] = {}
    elif target == "filters":
        schedule.extra["dashboard"]["anchor"] = None
        schedule.get_native_filters_params.return_value = (
            "(NATIVE_FILTER-1:(filterType:filter_select))",
            [],
        )
    elif target == "plain":
        schedule.extra = {}
    elif target == "chart":
        schedule.extra = {}
        schedule.chart = mocker.Mock()
        schedule.chart_id = 7
        schedule.dashboard = None
        schedule.dashboard_id = None
    return schedule


@pytest.mark.parametrize(
    "target, expects_plain_dashboard",
    [
        ("tab", True),
        ("filters", True),
        ("plain", True),
        ("chart", False),
    ],
)
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_missing_executor_state_machine_sends_one_error_email(
    target: str,
    expects_plain_dashboard: bool,
    mocker: MockerFixture,
    app,
) -> None:
    """
    A report without a valid executor fails cleanly: one ERROR log row, one
    failure notification linking the target, and no retry.
    """
    schedule = _make_missing_executor_schedule(mocker, target)
    mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(None, None),
    )
    permalink = mocker.patch(
        "superset.commands.report.execute.CreateDashboardPermalinkCommand"
    )
    state = ReportNotTriggeredErrorState(schedule, naive_utcnow(), uuid4(), None)
    mocker.patch.object(state, "_validate_recipients_policy")
    mocker.patch.object(state, "is_in_error_grace_period", return_value=False)
    mocker.patch.object(state, "create_log")
    log_update = mocker.patch.object(state, "update_report_schedule_and_log")
    retry = mocker.patch.object(state, "_schedule_retry")
    send = mocker.patch.object(state, "_send")

    with override_user(None):
        with pytest.raises(ReportScheduleExecutorNotFoundError):
            state.next()

    assert log_update.call_args_list[-1].args[0] == ReportState.ERROR
    retry.assert_not_called()
    permalink.return_value.run.assert_not_called()
    send.assert_called_once()
    content = send.call_args.args[0]
    assert content.is_editor_error
    if expects_plain_dashboard:
        expected = (
            "dashboard/12345678-1234-5678-1234-567812345678/"
            if target != "chart"
            else ""
        )
        assert expected in content.url
        assert "/dashboard/p/" not in content.url
    else:
        assert "explore" in content.url


@pytest.mark.parametrize("target", ["chart", "plain"])
@with_feature_flags(ALERT_REPORT_TABS=True)
def test_get_failure_notification_url_missing_executor_non_stateful_unchanged(
    target: str,
    mocker: MockerFixture,
    app,
) -> None:
    """Chart and plain dashboard reports never need an executor for their link."""
    schedule = _make_missing_executor_schedule(mocker, target)
    resolver = mocker.patch(
        "superset.commands.report.execute.get_executor_user",
        return_value=(None, None),
    )
    state = BaseReportState(schedule, "January 1, 2021", "execution_id_example")
    expected = state._get_url(user_friendly=True)

    with override_user(None):
        assert state._get_failure_notification_url() == expected
    if target == "chart":
        assert "explore" in expected
        resolver.assert_not_called()


@pytest.mark.parametrize("datasource_type", ["semantic_view", "table"])
def test_report_preserves_saved_semantic_chart_type_for_validation(
    mocker: MockerFixture, datasource_type: str
) -> None:
    """Old report contexts still identify the semantic visualization being exported."""
    report_state: BaseReportState = BaseReportState(
        create_report_schedule(mocker), "January 1, 2021", "test-execution"
    )
    report_state._report_schedule.chart.datasource_type = datasource_type
    report_state._report_schedule.chart.viz_type = "histogram_v2"
    report_state._report_schedule.chart.query_context = json.dumps({"queries": [{}]})
    payload: dict[str, Any] = report_state._get_chart_data_request_payload(
        ChartDataResultFormat.CSV
    )
    if datasource_type == "semantic_view":
        assert payload["form_data"]["viz_type"] == "histogram_v2"
    else:
        assert "form_data" not in payload


def _multi_tab_position() -> dict[str, Any]:
    """Root tabs: Sales (charts), Notes (markdown only), Regions (charts)."""

    def node(
        node_id: str, node_type: str, children: list[str], parents: list[str]
    ) -> dict[str, Any]:
        return {
            "id": node_id,
            "type": node_type,
            "children": children,
            "parents": parents,
            "meta": (
                {"text": node_id}
                if node_type == "TAB"
                else {"chartId": int(node_id.rsplit("-", 1)[1])}
                if node_type == "CHART"
                else {}
            ),
        }

    root = ["ROOT_ID", "TABS-root"]
    nodes = [
        node("ROOT_ID", "ROOT", ["TABS-root"], []),
        node(
            "TABS-root", "TABS", ["TAB-sales", "TAB-notes", "TAB-regions"], ["ROOT_ID"]
        ),
        node("TAB-sales", "TAB", ["ROW-s"], root),
        node("ROW-s", "ROW", ["CHART-1"], [*root, "TAB-sales"]),
        node("CHART-1", "CHART", [], [*root, "TAB-sales", "ROW-s"]),
        node("TAB-notes", "TAB", ["ROW-n"], root),
        node("ROW-n", "ROW", ["MARKDOWN-1"], [*root, "TAB-notes"]),
        node("MARKDOWN-1", "MARKDOWN", [], [*root, "TAB-notes", "ROW-n"]),
        node("TAB-regions", "TAB", ["ROW-r"], root),
        node("ROW-r", "ROW", ["CHART-2"], [*root, "TAB-regions"]),
        node("CHART-2", "CHART", [], [*root, "TAB-regions", "ROW-r"]),
    ]
    position = {item["id"]: item for item in nodes}
    position["TAB-notes"]["meta"]["text"] = "Notes"
    return position


def _dashboard_capture_state(
    mocker: MockerFixture,
    app: SupersetApp,
    *,
    anchor: str | None,
    active_tabs: list[str] | None = None,
    position: Any = None,
    urls: list[str] | None = None,
    slice_ids: list[int] | None = None,
) -> tuple[BaseReportState, MagicMock]:
    """Build a dashboard report state; return it with the DashboardScreenshot mock."""
    from superset.models.dashboard import Dashboard

    app.config.update(
        {
            "ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH": 1600,
            "WEBDRIVER_WINDOW": {"slice": (800, 600), "dashboard": (800, 600)},
        }
    )
    schedule = create_report_schedule(mocker)
    schedule.chart = None
    dashboard_state: dict[str, Any] = {}
    if anchor is not None:
        dashboard_state["anchor"] = anchor
    if active_tabs is not None:
        dashboard_state["activeTabs"] = active_tabs
    schedule.extra_json = json.dumps({"dashboard": dashboard_state})
    layout = _multi_tab_position() if position is None else position
    real_dashboard = Dashboard(position_json=json.dumps(layout))
    dashboard = MagicMock()
    dashboard.digest = "dashboard-digest"
    dashboard.tabs = real_dashboard.tabs
    dashboard.slices = [MagicMock(id=slice_id) for slice_id in (slice_ids or [1, 2])]
    if position == "malformed":
        type(dashboard).position = mocker.PropertyMock(
            side_effect=json.JSONDecodeError("bad", "{", 0)
        )
    else:
        dashboard.position = real_dashboard.position
    schedule.dashboard = dashboard
    state = BaseReportState(schedule, datetime.now(), uuid4())
    state._report_execution_context = _active_report_context()
    mocker.patch(
        "superset.commands.report.execute.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )
    mocker.patch(
        "superset.commands.report.execute.resolve_executor_user",
        return_value=(mocker.MagicMock(), "executor"),
    )
    mocker.patch.object(
        state,
        "get_dashboard_urls",
        return_value=urls or ["/superset/dashboard/p/abc/"],
    )
    screenshots = mocker.patch("superset.commands.report.execute.DashboardScreenshot")
    return state, screenshots


def _captured_suffixes(screenshots: MagicMock) -> list[str | None]:
    return [
        call.kwargs["report_execution_context"].empty_tab_pane_suffix
        for call in screenshots.return_value.get_screenshot.call_args_list
    ]


def test_single_empty_tab_anchor_marks_capture_context(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    state, screenshots = _dashboard_capture_state(mocker, app, anchor="TAB-notes")
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert _captured_suffixes(screenshots) == ["1"]


def test_single_tab_with_charts_leaves_context_unmarked(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    state, screenshots = _dashboard_capture_state(mocker, app, anchor="TAB-regions")
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert _captured_suffixes(screenshots) == [None]


def test_orphan_dashboard_slice_leaves_context_unmarked(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """A chart attached to the dashboard but missing from the layout is rendered
    by the frontend in the first root tab, so no tab is treated as chart-free."""
    position = _multi_tab_position()
    position["ROW-s"]["children"] = ["MARKDOWN-2"]
    position["MARKDOWN-2"] = {
        **position["MARKDOWN-1"],
        "id": "MARKDOWN-2",
        "parents": position["CHART-1"]["parents"],
    }
    del position["CHART-1"]
    state, screenshots = _dashboard_capture_state(
        mocker, app, anchor="TAB-sales", position=position, slice_ids=[2, 99]
    )
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert _captured_suffixes(screenshots) == [None]


def test_detached_chart_in_tab_leaves_context_unmarked(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """A detached CHART node whose stored parents name the selected tab is
    reattached there by the frontend, so the tab is not chart-free."""
    position = _multi_tab_position()
    position["CHART-3"] = {
        **position["CHART-2"],
        "id": "CHART-3",
        "meta": {"chartId": 3},
        "parents": ["ROOT_ID", "TABS-root", "TAB-notes", "ROW-gone"],
    }
    state, screenshots = _dashboard_capture_state(
        mocker, app, anchor="TAB-notes", position=position, slice_ids=[1, 2, 3]
    )
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert _captured_suffixes(screenshots) == [None]


def test_unhashable_layout_chart_id_leaves_context_unmarked(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    position = _multi_tab_position()
    position["CHART-1"]["meta"] = {"chartId": [1]}
    state, screenshots = _dashboard_capture_state(
        mocker, app, anchor="TAB-notes", position=position
    )
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert _captured_suffixes(screenshots) == [None]


def test_unreadable_dashboard_slices_leave_context_unmarked(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    state, screenshots = _dashboard_capture_state(mocker, app, anchor="TAB-notes")
    type(state._report_schedule.dashboard).slices = mocker.PropertyMock(
        side_effect=RuntimeError("detached")
    )
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert _captured_suffixes(screenshots) == [None]


def test_all_tabs_anchor_list_maps_suffix_per_url(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    """A text-only middle tab is flagged; the other tabs are still captured."""
    state, screenshots = _dashboard_capture_state(
        mocker,
        app,
        anchor=json.dumps(["TAB-sales", "TAB-notes", "TAB-regions"]),
        urls=["/p/1", "/p/2", "/p/3"],
    )
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    images = state._get_screenshots()

    assert len(images) == 3
    assert _captured_suffixes(screenshots) == [None, "1", None]
    contexts = [
        call.kwargs["report_execution_context"]
        for call in screenshots.return_value.get_screenshot.call_args_list
    ]
    assert len({id(c._capture_rejection_reasons) for c in contexts}) == 1


def test_first_root_tab_without_charts_uses_grid_id_suffix(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    position = _multi_tab_position()
    position["ROW-s"]["children"] = ["MARKDOWN-2"]
    position["MARKDOWN-2"] = {
        **position["MARKDOWN-1"],
        "id": "MARKDOWN-2",
        "parents": position["CHART-1"]["parents"],
    }
    del position["CHART-1"]
    state, screenshots = _dashboard_capture_state(
        mocker, app, anchor="TAB-sales", position=position, slice_ids=[2]
    )
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert _captured_suffixes(screenshots) == ["GRID_ID"]


@pytest.mark.parametrize(
    ("anchor", "active_tabs", "urls"),
    [
        ("TAB-notes", ["TAB-notes"], None),
        (json.dumps(["TAB-sales", "TAB-notes"]), None, ["/p/1"]),
        (json.dumps(["TAB-notes"]), None, ["/p/1", "/p/2"]),
        (None, None, None),
    ],
)
def test_untrusted_anchor_state_leaves_context_unmarked(
    app: SupersetApp,
    mocker: MockerFixture,
    anchor: str | None,
    active_tabs: list[str] | None,
    urls: list[str] | None,
) -> None:
    state, screenshots = _dashboard_capture_state(
        mocker, app, anchor=anchor, active_tabs=active_tabs, urls=urls
    )
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert set(_captured_suffixes(screenshots)) == {None}


def test_malformed_position_leaves_context_unmarked(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    state, screenshots = _dashboard_capture_state(
        mocker, app, anchor="TAB-notes", position="malformed"
    )
    screenshots.return_value.get_screenshot.return_value = _valid_png()

    state._get_screenshots()

    assert _captured_suffixes(screenshots) == [None]


def test_render_timeout_on_empty_tab_reports_friendly_error(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    from superset.utils.webdriver import PlaywrightTimeout

    state, screenshots = _dashboard_capture_state(mocker, app, anchor="TAB-notes")
    screenshots.return_value.get_screenshot.side_effect = PlaywrightTimeout(
        "Page.wait_for_function: Timeout 26000ms exceeded."
    )

    with pytest.raises(ReportScheduleScreenshotFailedError) as exc_info:
        state._get_screenshots()

    message = str(exc_info.value)
    assert 'dashboard tab "Notes"' in message
    assert "wait_for_function" not in message
    assert "Playwright" not in message


def test_timeout_without_empty_tab_keeps_playwright_detail(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    from superset.utils.webdriver import PlaywrightTimeout

    state, screenshots = _dashboard_capture_state(mocker, app, anchor="TAB-regions")
    screenshots.return_value.get_screenshot.side_effect = PlaywrightTimeout(
        "Page.wait_for_function: Timeout 26000ms exceeded."
    )

    with pytest.raises(ReportScheduleScreenshotFailedError) as exc_info:
        state._get_screenshots()

    assert "Failed taking a screenshot" in str(exc_info.value)
    assert "wait_for_function" in str(exc_info.value)


def test_never_mounted_timeout_reports_friendly_error(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    from superset.utils.screenshot_utils import ChartHoldersNeverMountedError

    state, screenshots = _dashboard_capture_state(mocker, app, anchor="TAB-regions")
    screenshots.return_value.get_screenshot.side_effect = ChartHoldersNeverMountedError(
        "No chart holder mounted within 60s"
    )

    with pytest.raises(ReportScheduleScreenshotFailedError) as exc_info:
        state._get_screenshots()

    assert "Timed out waiting for dashboard tab" in str(exc_info.value)
    assert "Failed taking a screenshot" not in str(exc_info.value)


def test_crashed_dashboard_reports_friendly_error(
    app: SupersetApp, mocker: MockerFixture
) -> None:
    from superset.utils.screenshot_utils import DashboardRenderCrashedError

    state, screenshots = _dashboard_capture_state(mocker, app, anchor="TAB-regions")
    screenshots.return_value.get_screenshot.side_effect = DashboardRenderCrashedError(
        "Dashboard render crashed"
    )

    with pytest.raises(ReportScheduleScreenshotFailedError) as exc_info:
        state._get_screenshots()

    assert "unexpected error" in str(exc_info.value)
    assert "Failed taking a screenshot" not in str(exc_info.value)


# --- A run that cannot honor a referenced filter/tab must not report Success ---


def _reference_report_state(
    mocker: MockerFixture, missing: list[str]
) -> BaseReportState:
    mock_report_schedule: ReportSchedule = mocker.Mock(spec=ReportSchedule)
    mock_report_schedule.chart = False
    mock_report_schedule.chart_id = None
    mock_report_schedule.dashboard_id = 123
    mock_report_schedule.force_screenshot = False
    mock_report_schedule.type = "report_type"
    mock_report_schedule.report_format = "report_format"
    mock_report_schedule.editors = []
    mock_report_schedule.recipients = []
    mock_report_schedule.extra = {
        "dashboard": {
            "anchor": None,
            "dataMask": None,
            "activeTabs": None,
            "urlParams": None,
        }
    }
    mock_report_schedule.get_native_filters_params.return_value = (  # type: ignore
        "()",
        [],
    )
    mock_report_schedule.missing_dashboard_references.return_value = missing  # type: ignore
    state: BaseReportState = BaseReportState(
        mock_report_schedule, "January 1, 2021", "execution_id_example"
    )
    state._report_schedule = mock_report_schedule
    return state


def test_send_refuses_a_report_whose_filter_was_deleted(
    mocker: MockerFixture,
) -> None:
    """Delivery must stop rather than send the unfiltered dashboard."""
    state = _reference_report_state(mocker, ["native filter NATIVE_FILTER-deleted"])
    mocker.patch.object(BaseReportState, "_validate_recipients_policy")
    content = mocker.patch.object(BaseReportState, "_get_notification_content")
    send = mocker.patch.object(BaseReportState, "_send")

    with pytest.raises(ReportScheduleDashboardReferenceMissingError) as exc_info:
        state.send()

    assert "NATIVE_FILTER-deleted" in str(exc_info.value)
    # Nothing is rendered or delivered.
    content.assert_not_called()
    send.assert_not_called()


def test_send_ignores_stored_dashboard_filters_when_a_chart_is_delivered(
    mocker: MockerFixture,
) -> None:
    """A report moved to a chart can keep its old dashboard and ``extra``, but
    delivery renders the chart, so a deleted filter there changes nothing."""
    state = _reference_report_state(mocker, ["native filter NATIVE_FILTER-deleted"])
    state._report_schedule.chart = mocker.Mock()
    mocker.patch.object(BaseReportState, "_validate_recipients_policy")
    mocker.patch.object(BaseReportState, "_get_notification_content")
    send = mocker.patch.object(BaseReportState, "_send")

    state.send()

    send.assert_called_once()


def test_attachment_free_alert_is_not_refused_for_stale_references(
    mocker: MockerFixture,
) -> None:
    """An attachment-free alert links to the plain dashboard and never applies
    its stored filter ids, so they must not block delivery."""
    state = _reference_report_state(mocker, ["native filter NATIVE_FILTER-deleted"])
    state._report_schedule.type = ReportScheduleType.ALERT
    state._report_schedule.report_format = ReportDataFormat.NONE
    mocker.patch.object(BaseReportState, "_validate_recipients_policy")
    mocker.patch.object(BaseReportState, "_get_notification_content")
    send = mocker.patch.object(BaseReportState, "_send")

    state.send()

    send.assert_called_once()
    state._report_schedule.missing_dashboard_references.assert_not_called()  # type: ignore[attr-defined]


@with_feature_flags(ALERT_REPORT_TABS=True)
def test_send_does_not_refuse_over_a_deleted_tab(
    mocker: MockerFixture,
) -> None:
    """A deleted tab is not asked about, even with ``ALERT_REPORT_TABS`` on.

    A deleted filter changes the numbers that are sent, which is what makes a
    silent success wrong. A deleted tab only changes which part of the layout
    is shown, and chart selection already falls back to the tabs the page
    renders, so refusing over one would stop a report that still delivers the
    right figures.
    """
    state = _reference_report_state(mocker, [])
    mocker.patch.object(BaseReportState, "_validate_recipients_policy")
    mocker.patch.object(BaseReportState, "_get_notification_content")
    send = mocker.patch.object(BaseReportState, "_send")

    state.send()

    state._report_schedule.missing_dashboard_references.assert_called_once_with(  # type: ignore[attr-defined]
        include_tabs=False
    )
    send.assert_called_once()


def test_send_proceeds_when_all_references_are_live(
    mocker: MockerFixture,
) -> None:
    state = _reference_report_state(mocker, [])
    mocker.patch.object(BaseReportState, "_validate_recipients_policy")
    mocker.patch.object(BaseReportState, "_get_notification_content")
    send = mocker.patch.object(BaseReportState, "_send")

    state.send()

    send.assert_called_once()


def test_missing_reference_error_is_not_retried(mocker: MockerFixture) -> None:
    """A deleted filter will not come back on a retry, so don't schedule one."""
    state = _reference_report_state(mocker, [])
    reset = mocker.patch.object(BaseReportState, "_reset_retry_counter")

    scheduled = state._handle_retry_or_error(
        "missing references",
        ReportScheduleDashboardReferenceMissingError(["native filter X"]),
    )

    assert scheduled is False
    reset.assert_called_once()


def test_success_log_records_each_execution_warning_once(
    mocker: MockerFixture,
) -> None:
    """``create_log`` already prepends the warnings.

    Passing them again as ``error_message`` wrote every warning into the log
    row twice, which is what made the execution log show the same filter
    warning repeated.
    """
    schedule = mocker.Mock(spec=ReportSchedule)
    schedule.last_value = None
    schedule.last_value_row_json = None
    schedule.last_state = ReportState.SUCCESS

    state = BaseReportState(schedule, naive_utcnow(), uuid4())
    state._report_schedule = schedule
    state._execution_warnings.append("Skipping malformed native filter")
    mocker.patch.object(BaseReportState, "update_report_schedule")
    mocker.patch.object(BaseReportState, "_budget_values", return_value=(0.0, None))

    mock_db = mocker.patch("superset.commands.report.execute.db")
    working_log = mocker.Mock()
    mock_db.session.query.return_value.filter.return_value.first.return_value = (
        working_log
    )

    state._record_success()

    assert working_log.error_message == "Skipping malformed native filter"
