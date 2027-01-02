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
import time
import urllib.parse
import urllib.request
from collections.abc import Sequence
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, cast, NamedTuple, Optional, TYPE_CHECKING, Union
from urllib.error import URLError
from uuid import UUID

import pandas as pd
import rison
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app as app
from flask_babel import gettext as _
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from superset import db, security_manager
from superset.commands.base import BaseCommand
from superset.commands.dashboard.exceptions import DashboardAccessDeniedError
from superset.commands.dashboard.permalink.create import CreateDashboardPermalinkCommand
from superset.commands.exceptions import CommandException, UpdateFailedError
from superset.commands.report.alert import AlertCommand
from superset.commands.report.chart_data import (
    ChartDataRequestError,
    request_chart_data,
)
from superset.commands.report.exceptions import (
    ReportScheduleAlertGracePeriodError,
    ReportScheduleClientErrorsException,
    ReportScheduleCsvFailedError,
    ReportScheduleCsvTimeout,
    ReportScheduleDashboardReferenceMissingError,
    ReportScheduleDataFrameFailedError,
    ReportScheduleDataFrameTimeout,
    ReportScheduleExecuteUnexpectedError,
    ReportScheduleExecutorAccessDeniedError,
    ReportScheduleExecutorNotFoundError,
    ReportScheduleNotFoundError,
    ReportSchedulePreviousWorkingError,
    ReportScheduleRecipientsNotAllowedError,
    ReportScheduleScreenshotFailedError,
    ReportScheduleScreenshotTimeout,
    ReportScheduleStateNotFoundError,
    ReportScheduleSystemErrorsException,
    ReportScheduleTargetChartDeletedError,
    ReportScheduleTargetDashboardDeletedError,
    ReportScheduleTimeRangeLimitError,
    ReportScheduleTimeRangeLimitsUnavailableError,
    ReportScheduleUnexpectedError,
    ReportScheduleWorkingTimeoutError,
    ReportScheduleXlsxFailedError,
    ReportScheduleXlsxTimeout,
)
from superset.commands.report.execution_claim import (
    cancel_disabled_retry,
    claim_execution,
    ExecutionClaim,
    get_claim_conflict_sqlstate,
    normalize_window,
)
from superset.commands.report.slack_upgrade import SlackV1UpgradeCoordinator
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.unpaged_queries import unpage_queries
from superset.daos.report import (
    REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
    ReportConfigDAO,
    ReportScheduleDAO,
)
from superset.dashboards.permalink.types import DashboardPermalinkState
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetErrorsException,
    SupersetException,
    SupersetSecurityException,
)
from superset.extensions import feature_flag_manager, machine_auth_provider_factory
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.reports.models import (
    ReportConfigKey,
    ReportDataFormat,
    ReportExecutionLog,
    ReportRecipients,
    ReportRecipientType,
    ReportSchedule,
    ReportScheduleType,
    ReportSourceFormat,
    ReportState,
)
from superset.reports.notifications import create_notification
from superset.reports.notifications.base import NotificationContent
from superset.reports.notifications.exceptions import (
    NotificationError,
    NotificationParamException,
)
from superset.reports.notifications.slack import SlackNotification
from superset.reports.notifications.slack_transport import (
    get_slack_send_retry_deadline,
)
from superset.reports.utils import get_dynamic_executor, get_email_addresses
from superset.semantic_layers.chart_types import (
    pin_saved_chart_type,
    saved_chart_form_data,
    semantic_chart_refusal,
)
from superset.subjects.types import SubjectType
from superset.subjects.utils import get_user_subject_ids
from superset.tasks.exceptions import ExecutorNotFoundError
from superset.tasks.utils import get_executor
from superset.time_range_limits.enforcement import (
    chart_dashboard,
    check_chart_date_ranges,
    data_mask_is_readable,
    has_temporal_column,
    limits_unavailable_error,
    report_dashboard_charts,
    report_time_data_mask,
    Target,
    time_filter_ids_in_scope,
)
from superset.time_range_limits.policy import (
    FEATURE_FLAG as TIME_RANGE_LIMITS_FLAG,
    get_effective_time_range_limits,
    TimeRangeLimitError,
    TimeRangeLimitsInvalidError,
    TimeRangeLimitsUnavailableError,
)
from superset.time_range_limits.telemetry import (
    limit_path,
    limit_scope,
    record_report_unchecked,
)
from superset.utils import json
from superset.utils.core import (
    apply_max_row_limit,
    DatasourceType,
    get_user,
    HeaderDataType,
    override_query_log_context,
    override_user,
)
from superset.utils.csv import (
    chart_data_to_dataframe,
    get_chart_csv_data,
    get_chart_dataframe,
)
from superset.utils.dashboard_layout import selected_tab_chart_count
from superset.utils.dates import naive_utcnow
from superset.utils.decorators import (
    logs_context,
    transaction,
)
from superset.utils.download_reason import is_download_reason_required
from superset.utils.file import sanitize_title
from superset.utils.filters import is_excluded_by_extra_access
from superset.utils.pdf import build_pdf_from_screenshots
from superset.utils.report_execution import (
    get_report_task_timeout_options,
    ReportArtifactKind,
    ReportExecutionBudgetExceededError,
    ReportExecutionContext,
    ReportExecutionDeadline,
    resolve_report_execution_budget_seconds,
)
from superset.utils.screenshot_utils import (
    ChartHoldersNeverMountedError,
    DashboardRenderCrashedError,
    validate_report_screenshot,
)
from superset.utils.screenshots import ChartScreenshot, DashboardScreenshot
from superset.utils.urls import get_url_path
from superset.utils.webdriver import PlaywrightTimeout

if TYPE_CHECKING:
    from flask_appbuilder.security.sqla.models import User

    from superset.explorables.base import Explorable

logger = logging.getLogger(__name__)

# The ``urlParams`` keys the report pre-check models: ``native_filters`` is read,
# ``show_filters`` only shows the filter bar, ``force`` never reaches the page
# (``_get_tab_url`` strips it), and ``standalone`` is checked with ``activeTabs``.
_MODELLED_URL_PARAMS = frozenset({"native_filters", "show_filters", "force"})
_MODELLED_STATE_KEYS = frozenset(
    {
        "anchor",
        "hash",
        "urlParams",
        "dataMask",
        "activeTabs",
        "chartStates",
        "nativeFilters",
    }
)


class _ReportPage(NamedTuple):
    """What the dashboard page of a report renders with: the tab ``anchors`` (a
    page per anchor), its ``activeTabs`` and its native filter data mask."""

    anchors: Optional[list[str]]
    active_tabs: Optional[list[str]]
    data_mask: dict[str, Any]


def get_executor_user(model: ReportSchedule) -> tuple["User | None", str | None]:
    """
    Resolve the executor user for a report schedule, tolerating a missing user.

    The per-schedule "Run As" choice (SIP-209) takes precedence when the
    ``ALERT_REPORT_DYNAMIC_EXECUTOR`` feature flag is enabled and the schedule
    has one; an unset choice uses ``ALERT_REPORTS_EXECUTORS``. An
    inactive "Run As" user, or a deleted/disabled legacy executor, yields
    ``None`` so callers decide how to surface it.

    :returns: the ``(user, username)`` pair.
    """
    try:
        user = get_dynamic_executor(model)
    except ReportScheduleExecutorNotFoundError:
        # Keep missing-user failures inside the state machine's error envelope.
        return None, None
    if user is not None:
        return (user if user.is_active else None), user.username
    try:
        _, username = get_executor(
            executors=app.config["ALERT_REPORTS_EXECUTORS"],
            model=model,
        )
    except ExecutorNotFoundError:
        return None, None
    user = security_manager.find_user(username)
    return (user if user is not None and user.is_active else None), username


def resolve_executor_user(model: ReportSchedule) -> tuple["User", str]:
    """
    Resolve the executor user for a report schedule.

    Determines the executor via ``get_executor_user``. A deleted/disabled
    user or a misconfigured ``ALERT_REPORTS_EXECUTORS`` yields ``None``; rather
    than passing ``None`` into the webdriver/auth flow (which fails with an
    opaque NoneType error), raise a dedicated, actionable error.

    :returns: the ``(user, username)`` pair — the username is returned alongside
        the user because several call sites log it after resolution.
    :raises ReportScheduleExecutorNotFoundError: if the executor user is missing.
    """
    user, username = get_executor_user(model)
    if user is None:
        raise ReportScheduleExecutorNotFoundError(username or "")
    return user, username or user.username


def _get_embedded_row_limit(row_limit: int | str) -> int:
    """Parse a saved numeric limit and cap it for an embedded report table."""
    try:
        parsed_limit: int = max(int(float(row_limit)), 0)
    except (TypeError, ValueError, OverflowError):
        parsed_limit = 0
    return apply_max_row_limit(parsed_limit)


def alerts_attach_reports_enabled() -> bool:
    """
    Whether alerts deliver their attachment (screenshot/PDF/CSV/XLSX).

    Reads the "Enable attachments for alerts" setting from the Alerts & Reports
    configuration, falling back to the ``ALERTS_ATTACH_REPORTS`` feature flag
    when it was never saved.
    """
    return bool(
        ReportConfigDAO.get_effective_value(ReportConfigKey.ALERTS_ATTACH_REPORTS)
    )


def _should_build_execution_context(model: ReportSchedule) -> bool:
    """Give every scheduled report and alert a shared deadline and ownership context."""
    return model.type in (ReportScheduleType.REPORT, ReportScheduleType.ALERT)


def _uses_report_capture_contract(model: ReportSchedule) -> bool:
    """Keep ownership separate from the existing rendered-alert capture policy."""
    return model.type == ReportScheduleType.REPORT or (
        model.report_format in (ReportDataFormat.PNG, ReportDataFormat.PDF)
        and alerts_attach_reports_enabled()
    )


def _execution_budget_seconds(model: ReportSchedule) -> float:
    """Preserve alert Celery limits rather than applying the global report budget."""
    if model.type == ReportScheduleType.REPORT:
        return resolve_report_execution_budget_seconds(
            app.config, working_timeout=model.working_timeout
        )
    return float(
        get_report_task_timeout_options(
            is_report=False, working_timeout=model.working_timeout, config=app.config
        ).get("soft_time_limit", float("inf"))
    )


def _capture_execution_context(
    model: ReportSchedule, context: ReportExecutionContext | None
) -> ReportExecutionContext | None:
    """Keep data-only alerts lenient and bound rendered alerts' browser phase."""
    if not _uses_report_capture_contract(model):
        return None
    if context and model.type == ReportScheduleType.ALERT:
        # An unlimited alert must never pass infinity to Playwright. Browser
        # work has its own budget without counting time spent on the alert query.
        return context.with_deadline(
            ReportExecutionDeadline(
                total_seconds=min(
                    context.deadline.available_seconds("screenshot_capture"),
                    resolve_report_execution_budget_seconds(app.config),
                )
            )
        )
    return context


def log_report_delivery_phase(
    report_context: ReportExecutionContext | None,
    recipient_type: ReportRecipientType | None,
    phase: str,
    *,
    enforce_budget: bool,
) -> None:
    """Enforce and log a notification phase when executing a report."""

    if report_context is None:
        return
    deadline = report_context.deadline
    if enforce_budget:
        deadline.timeout_seconds(
            "notification_delivery",
            reserve_seconds=report_context.cleanup_reserve_seconds,
        )
    logger.info(
        "report_delivery_%s %s recipient_type=%s elapsed_seconds=%.2f "
        "remaining_seconds=%.2f",
        phase,
        report_context.log_context,
        recipient_type,
        deadline.elapsed_seconds,
        deadline.remaining_seconds,
    )


def persist_owned_report_execution_terminal_error(
    report_schedule_id: int,
    execution_id: UUID,
    error_message: str,
    terminal_reason: str,
    report_context: ReportExecutionContext | None = None,
) -> bool:
    """
    Terminalize this command's WORKING row from its application-owned boundary.

    Report states normally persist their terminal result before re-raising. If
    that first write loses its transaction or database connection, the command
    boundary is the last safe in-process retry: it still has Flask application
    context and knows the execution UUID it owns. A compare against the latest
    active WORKING row prevents an old worker from changing the schedule state
    after a newer execution has started.
    """

    try:
        # The state-machine transaction has already rolled back on its way to
        # this boundary. Roll back again so a failed terminal flush cannot leave
        # the scoped session unusable for the retry.
        db.session.rollback()  # pylint: disable=consider-using-transaction
        if report_context is not None and report_context.execution_claimed:
            schedule = (
                db.session.query(ReportSchedule)
                .filter_by(id=report_schedule_id)
                .one_or_none()
            )
            if schedule is None:
                return False
            matched = (
                db.session.query(ReportSchedule)
                .filter(
                    ReportSchedule.id == report_schedule_id,
                    ReportSchedule.execution_owner == str(execution_id),
                    ReportSchedule.last_state == ReportState.WORKING,
                )
                .update(
                    {
                        ReportSchedule.last_state: ReportState.ERROR,
                        ReportSchedule.last_eval_dttm: naive_utcnow(),
                    },
                    synchronize_session="fetch",
                )
            )
            if matched != 1:
                db.session.rollback()  # pylint: disable=consider-using-transaction
                return False
            # The claim is durable even if the WORKING log was rolled back.
            # create_log promotes that log when present and creates it otherwise.
            state = BaseReportState(
                schedule,
                schedule.execution_window,
                execution_id,
                report_context,
            )
            state.create_log(error_message, log_state=ReportState.ERROR)
            logger.error(
                "report_execution_terminal %s state=Error terminal_reason=%s",
                report_context.log_context,
                terminal_reason,
            )
            # Persist first; notification failure must not undo terminalization.
            # Timeout cleanup must not start another network operation.
            if terminal_reason not in (
                SoftTimeLimitExceeded.__name__,
                ReportExecutionBudgetExceededError.__name__,
            ):
                try:
                    if not state.is_in_error_grace_period():
                        state.send_error(
                            f"Error occurred for {schedule.type}: {schedule.name}",
                            error_message,
                        )
                        state.create_log(
                            REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
                            log_state=ReportState.ERROR,
                        )
                except Exception:  # noqa: BLE001
                    db.session.rollback()  # pylint: disable=consider-using-transaction
                    logger.exception("Failed fallback error notification")
            return True
        working_log = (
            db.session.query(ReportExecutionLog)
            .filter(
                ReportExecutionLog.report_schedule_id == report_schedule_id,
                ReportExecutionLog.uuid == execution_id,
                ReportExecutionLog.state == ReportState.WORKING,
                ReportExecutionLog.error_message.is_(None),
            )
            .first()
        )
        if working_log is None:
            return False

        latest_working_log = (
            db.session.query(ReportExecutionLog)
            .filter(
                ReportExecutionLog.report_schedule_id == report_schedule_id,
                ReportExecutionLog.state == ReportState.WORKING,
                ReportExecutionLog.error_message.is_(None),
            )
            .order_by(ReportExecutionLog.end_dttm.desc())
            .first()
        )
        report_schedule = working_log.report_schedule
        owns_schedule_state = (
            report_schedule.last_state == ReportState.WORKING
            and latest_working_log is not None
            and latest_working_log.uuid == execution_id
            and (
                report_context is None
                or not report_context.execution_claimed
                or report_schedule.execution_owner == str(execution_id)
            )
        )
        ended_at = naive_utcnow()
        working_log.state = ReportState.ERROR
        working_log.error_message = error_message
        working_log.end_dttm = ended_at
        if owns_schedule_state:
            with db.session.no_autoflush:
                owns_schedule_state = (
                    db.session.query(ReportSchedule)
                    .filter(
                        ReportSchedule.id == report_schedule_id,
                        ReportSchedule.last_state == ReportState.WORKING,
                        ReportSchedule.execution_owner
                        == report_schedule.execution_owner,
                        ReportSchedule.last_eval_dttm == report_schedule.last_eval_dttm,
                    )
                    .update(
                        {
                            ReportSchedule.last_state: ReportState.ERROR,
                            ReportSchedule.last_eval_dttm: ended_at,
                        },
                        synchronize_session=False,
                    )
                    == 1
                )

        db.session.commit()  # pylint: disable=consider-using-transaction
        log_context = (
            report_context.log_context
            if report_context is not None
            else (
                f"capture_kind=report execution_id={execution_id} "
                f"report_schedule_id={report_schedule_id} "
                f"dashboard_id={report_schedule.dashboard_id} "
                f"chart_id={report_schedule.chart_id}"
            )
        )
        elapsed_seconds = (
            f"{report_context.deadline.elapsed_seconds:.2f}"
            if report_context is not None
            else "unknown"
        )
        remaining_seconds = (
            f"{report_context.deadline.remaining_seconds:.2f}"
            if report_context is not None
            else "unknown"
        )
        logger.info(
            "report_execution_terminal %s state=%s terminal_reason=%s "
            "elapsed_seconds=%s remaining_seconds=%s",
            log_context,
            ReportState.ERROR.value,
            terminal_reason,
            elapsed_seconds,
            remaining_seconds,
        )
        return True
    except Exception:  # noqa: BLE001  # never mask the report's original exception
        db.session.rollback()  # pylint: disable=consider-using-transaction
        logger.exception(
            "Failed terminal persistence retry for report execution "
            "capture_kind=report execution_id=%s report_schedule_id=%s "
            "terminal_reason=terminal_persistence_retry_failed",
            execution_id,
            report_schedule_id,
        )
        return False


class BaseReportState:
    current_states: list[ReportState] = []
    initial: bool = False

    @logs_context()
    def __init__(
        self,
        report_schedule: ReportSchedule,
        scheduled_dttm: datetime,
        execution_id: UUID,
        report_execution_context: ReportExecutionContext | None = None,
    ) -> None:
        self._report_schedule = report_schedule
        self._scheduled_dttm = scheduled_dttm
        self._start_dttm: datetime = naive_utcnow()
        self._execution_id = execution_id
        self._report_execution_context = report_execution_context
        self._delivery_started = False
        # Set only by a working-timeout recovery whose own takeover UPDATE
        # matched the stuck row, i.e. this instance now owns the execution.
        self.took_over_stuck_execution = False
        self._execution_warnings: list[str] = []
        self._slack_v1_upgrade = SlackV1UpgradeCoordinator(
            report_schedule,
            execution_id,
            self._execution_warnings,
        )

    def _attachments_enabled(self) -> bool:
        """Return whether this schedule should generate attachment content."""
        return self._report_schedule.type == ReportScheduleType.REPORT or (
            self._report_schedule.report_format != ReportDataFormat.NONE
            and alerts_attach_reports_enabled()
        )

    def _get_slack_retry_deadline(self) -> float:
        """Return the monotonic deadline for Slack delivery in this execution."""
        report_deadline = None
        if self._report_schedule.working_timeout is not None:
            elapsed = (naive_utcnow() - self._start_dttm).total_seconds()
            remaining = max(
                float(self._report_schedule.working_timeout) - elapsed,
                0,
            )
            report_deadline = time.monotonic() + remaining
        return get_slack_send_retry_deadline(report_deadline)

    @property
    def _log_context(self) -> str:
        if self._report_execution_context:
            return self._report_execution_context.log_context
        # Alerts (and any capture without an execution context) get a
        # self-identifying fallback so their log lines are distinguishable
        # from report captures and traceable to the schedule.
        return (
            f"capture_kind={str(self._report_schedule.type).lower()} "
            f"execution_id={self._execution_id} "
            f"report_schedule_id={self._report_schedule.id} "
            f"dashboard_id={self._report_schedule.dashboard_id} "
            f"chart_id={self._report_schedule.chart_id}"
        )

    def _budget_values(self) -> tuple[float | None, float | None]:
        if not self._report_execution_context:
            return None, None
        deadline = self._report_execution_context.deadline
        return deadline.elapsed_seconds, deadline.remaining_seconds

    def _phase_timeout(
        self,
        phase: str,
        *,
        requested_seconds: float | None = None,
        reserve_seconds: float = 0.0,
    ) -> float | None:
        if not self._report_execution_context:
            return requested_seconds
        timeout = self._report_execution_context.deadline.timeout_seconds(
            phase,
            requested_seconds=requested_seconds,
            reserve_seconds=reserve_seconds,
        )
        # Socket transports represent an unbounded wait as None, not infinity.
        return None if timeout == float("inf") else timeout

    def update_report_schedule_and_log(
        self,
        state: ReportState,
        error_message: Optional[str] = None,
        *,
        include_execution_warnings: bool = True,
    ) -> None:
        """
        Update the report schedule state et al. and reflect the change in the execution
        log.
        """
        self.update_report_schedule(state)
        self.create_log(
            error_message,
            include_execution_warnings=include_execution_warnings,
        )
        if state != ReportState.WORKING:
            elapsed, remaining = self._budget_values()
            logger.info(
                "report_execution_terminal %s state=%s terminal_reason=%s "
                "elapsed_seconds=%s remaining_seconds=%s",
                self._log_context,
                state.value,
                error_message or state.value,
                f"{elapsed:.2f}" if elapsed is not None else None,
                f"{remaining:.2f}" if remaining is not None else None,
            )

    def update_report_schedule(self, state: ReportState) -> None:
        """
        Update the report schedule state et al.

        When the report state is WORKING we must ensure that the values from the last
        execution run are cleared to ensure that they are not propagated to the
        execution log.
        """

        context = self._report_execution_context
        if context is not None and context.execution_claimed:
            with db.session.no_autoflush:
                matched = (
                    db.session.query(ReportSchedule)
                    .filter(
                        ReportSchedule.id == self._report_schedule.id,
                        ReportSchedule.execution_owner == str(self._execution_id),
                    )
                    .update(
                        {
                            ReportSchedule.last_state: state,
                            ReportSchedule.last_eval_dttm: naive_utcnow(),
                        },
                        synchronize_session=False,
                    )
                )
            if matched != 1:
                db.session.rollback()  # pylint: disable=consider-using-transaction
                raise ReportSchedulePreviousWorkingError()

        if state == ReportState.WORKING:
            self._report_schedule.last_value = None
            self._report_schedule.last_value_row_json = None

        self._report_schedule.last_state = state
        self._report_schedule.last_eval_dttm = naive_utcnow()

    def update_report_schedule_slack_v2(self) -> None:
        """Update every Slack v1 recipient atomically to Slack v2."""
        self._slack_v1_upgrade.update_recipients()

    def create_log(
        self,
        error_message: Optional[str] = None,
        *,
        include_execution_warnings: bool = True,
        log_state: ReportState | None = None,
        reuse_working_log: bool = True,
    ) -> None:
        """
        Creates a Report execution log, uses the current computed last_value for Alerts

        A single execution transitions through the WORKING state before reaching a
        terminal state (SUCCESS/ERROR/NOOP/GRACE). To avoid duplicated rows in the
        execution-log view (see issue #29857), the terminal result is written onto
        the WORKING "trigger" row created earlier in the same execution rather than
        inserting a second row. The WORKING row is only used as a placeholder while
        the execution is in flight (``find_last_entered_working_log`` relies on it
        for working-timeout detection), so promoting it in place keeps one row per
        execution ``uuid`` without losing that behavior. The intentional
        error-notification marker row is a terminal-to-terminal transition, so it is
        still recorded as a distinct row. A refused duplicate also needs a distinct
        terminal audit row without changing the active owner's schedule state;
        ``log_state`` and ``reuse_working_log`` support that case.
        """
        from sqlalchemy.orm.exc import StaleDataError

        log_message: Optional[str]
        if error_message == REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER:
            log_message = error_message
        else:
            messages = [*self._execution_warnings] if include_execution_warnings else []
            if error_message:
                messages.append(error_message)
            log_message = ";".join(messages) if messages else None

        try:
            # Reuse the in-flight WORKING trigger row for this execution, if any,
            # so a single execution surfaces as a single log entry.
            effective_state = log_state or self._report_schedule.last_state
            log = (
                db.session.query(ReportExecutionLog)
                .filter(
                    ReportExecutionLog.uuid == self._execution_id,
                    ReportExecutionLog.state == ReportState.WORKING,
                    ReportExecutionLog.error_message.is_(None),
                )
                .first()
                if reuse_working_log and effective_state != ReportState.WORKING
                else None
            )
            if log is None:
                log = ReportExecutionLog(
                    scheduled_dttm=self._scheduled_dttm,
                    start_dttm=self._start_dttm,
                    report_schedule=self._report_schedule,
                    uuid=self._execution_id,
                )
                db.session.add(log)
            log.end_dttm = naive_utcnow()
            log.value = self._report_schedule.last_value
            log.value_row_json = self._report_schedule.last_value_row_json
            log.state = effective_state
            log.error_message = log_message
            db.session.commit()  # pylint: disable=consider-using-transaction
        except StaleDataError as ex:
            # Report schedule was modified or deleted by another process
            db.session.rollback()  # pylint: disable=consider-using-transaction
            logger.warning(
                "Report schedule (execution %s) was modified or deleted "
                "during execution. This can occur when a report is deleted "
                "while running.",
                self._execution_id,
            )
            raise ReportScheduleUnexpectedError(
                "Report schedule was modified or deleted by another process "
                "during execution"
            ) from ex

    def _download_reason_params(self) -> dict[str, Any]:
        """Extra URL params for scheduled CSV/XLSX exports.

        Reports fetch chart data through the same export endpoints as users, so
        when ``REQUIRE_DOWNLOAD_REASON`` is on they must supply a reason too;
        this also makes report-driven downloads identifiable in the Action Log.
        Empty when the setting is off so the generated URLs are unchanged.
        """
        if not is_download_reason_required():
            return {}
        return {
            "download_reason": (
                f"Scheduled report: {self._report_schedule.name} "
                f"(id={self._report_schedule.id})"
            )
        }

    def _get_force_param(self) -> str:
        """
        Serialize ``force_screenshot`` for use as a ``force`` URL query
        parameter, so cache-bypass intent survives every URL this report
        can render (chart, dashboard, and dashboard-tab permalink).
        """
        return "true" if self._report_schedule.force_screenshot else "false"

    def _get_url(
        self,
        user_friendly: bool = False,
        result_format: Optional[ChartDataResultFormat] = None,
        **kwargs: Any,
    ) -> str:
        """
        Get the url for this report schedule: chart or dashboard
        """
        attachment_free_alert = (
            self._report_schedule.type == ReportScheduleType.ALERT
            and not self._attachments_enabled()
        )
        chart = self._report_schedule.chart
        dashboard = self._report_schedule.dashboard

        # Soft delete removed the FK-level guarantee that a report's target
        # chart exists: ``chart`` is a visibility-filtered relationship, so a
        # chart soft-deleted after this report was created (or attached via a
        # validate/commit race with DeleteChartCommand) loads as ``None``
        # while ``chart_id`` is still set. Without this guard the branch
        # below silently falls through to the dashboard path and fails
        # opaquely; raising here surfaces a clear, actionable error inside
        # the state-machine envelope (ERROR log row + notification dispatch).
        # Every content path (_get_screenshots, _get_csv_data,
        # _get_embedded_data, _get_notification_content) funnels through this
        # method, so this is the single choke point.
        if chart is None and dashboard is None:
            if user_friendly and attachment_free_alert:
                return ""
            if self._report_schedule.chart_id is not None:
                raise ReportScheduleTargetChartDeletedError()
            # Symmetric guard for dashboard targets. Dashboard soft delete lands
            # in the sibling rollout; until then this cannot fire (a dashboard
            # with dependent reports cannot be deleted), which makes it inert
            # rather than wrong — and it keeps the report-target error vocabulary
            # parallel across entities from day one.
            if self._report_schedule.dashboard_id is not None:
                raise ReportScheduleTargetDashboardDeletedError()
            # Defensive fallback for a malformed report with no target IDs.
            # Missing relationships with a target ID are handled by the
            # dedicated deleted-target errors above.
            raise ReportScheduleUnexpectedError(
                f"Report schedule {self._report_schedule.id} "
                f"({self._report_schedule.name!r}) has no resolvable target "
                f"(chart_id={self._report_schedule.chart_id}, "
                f"dashboard_id={self._report_schedule.dashboard_id}); "
                "the report has neither a chart nor a dashboard."
            )

        force = self._get_force_param()
        if chart:
            if result_format in {
                ChartDataResultFormat.CSV,
                ChartDataResultFormat.XLSX,
                ChartDataResultFormat.JSON,
                ChartDataResultFormat.XLSX,
            }:
                url_kwargs: dict[str, Any] = {
                    "pk": self._report_schedule.chart_id,
                    "format": result_format.value,
                    "type": ChartDataResultType.POST_PROCESSED.value,
                    "force": force,
                }
                if result_format in ChartDataResultFormat.table_like():
                    url_kwargs.update(self._download_reason_params())
                return get_url_path("ChartDataRestApi.get_data", **url_kwargs)
            return get_url_path(
                "ExploreView.root",
                user_friendly=user_friendly,
                form_data=json.dumps({"slice_id": self._report_schedule.chart_id}),
                force=force,
                **kwargs,
            )
        # Reuse the screenshot URL builder so the link carries the same
        # stateful permalink (tab, urlParams and the report's native filters)
        # as the attachment. A multi-tab report links to its first tab.
        if not (user_friendly and attachment_free_alert):
            urls = self.get_dashboard_urls(user_friendly=user_friendly, **kwargs)
            if urls:
                return urls[0]
            # An empty tab list (anchor "[]") yields no tab URLs. That is a
            # degenerate configuration with no tab to scope filters to, so
            # link to the plain dashboard rather than failing the notification.

        return self._get_plain_dashboard_url(user_friendly=user_friendly, **kwargs)

    def _get_plain_dashboard_url(
        self, user_friendly: bool = False, **kwargs: Any
    ) -> str:
        """Return the dashboard URL without any stored permalink state."""
        dashboard = self._report_schedule.dashboard
        dashboard_id_or_slug = (
            dashboard.uuid if dashboard.uuid is not None else dashboard.id
        )
        return get_url_path(
            "Superset.dashboard",
            user_friendly=user_friendly,
            dashboard_id_or_slug=dashboard_id_or_slug,
            force=self._get_force_param(),
            **kwargs,
        )

    def _get_failure_notification_url(self) -> str:
        """
        Return the link for a failure notification.

        The stateful link is a permalink created as the executor. When the
        executor cannot access the dashboard, that is the very failure being
        reported, so link to the dashboard itself rather than letting the
        notification fail too.
        """
        try:
            if get_user() is None and self._report_schedule.dashboard is not None:
                # Terminal-error handling can run outside the executor's user
                # context; build the stateful link as the resolved executor.
                # Chart reports never need a user for their link and have no
                # dashboard to fall back to, so they use ``_get_url`` directly.
                executor, _ = resolve_executor_user(self._report_schedule)
                with override_user(executor):
                    return self._get_url(user_friendly=True)
            return self._get_url(user_friendly=True)
        except (
            ReportScheduleExecutorAccessDeniedError,
            ReportScheduleExecutorNotFoundError,
        ):
            return self._get_plain_dashboard_url(user_friendly=True)
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # pylint: disable=broad-except
            # Building the stateful link can fail for the very reason the
            # report failed (e.g. the permalink store or the saved native
            # filters). The editors still need to hear about the failure.
            if self._report_schedule.dashboard is None:
                raise
            logger.warning(
                "Falling back to the plain dashboard link for the failure "
                "notification of report schedule %s",
                self._report_schedule.id,
                exc_info=True,
            )
            return self._get_plain_dashboard_url(user_friendly=True)

    def _raise_for_executor_dashboard_access(
        self, require_executor: bool = False
    ) -> None:
        """
        Fail with an actionable error when the executor cannot see the dashboard.

        Without this, a plain dashboard URL renders the not-found page for the
        executor and surfaces only as a generic screenshot failure.
        """
        user = get_user()
        if getattr(user, "is_anonymous", False):
            return
        if user is None:
            # No user context. When a permalink is about to be created, surface
            # an unresolved executor as the same actionable error the screenshot
            # step raises, instead of failing on a missing ``g.user``. A
            # resolvable executor is applied by callers that wrap in
            # ``override_user``.
            if require_executor:
                resolve_executor_user(self._report_schedule)
            return
        dashboard = self._report_schedule.dashboard
        try:
            security_manager.raise_for_access(dashboard=dashboard)
        except SupersetSecurityException as ex:
            raise ReportScheduleExecutorAccessDeniedError(
                "dashboard",
                user.username,
                ex.error.message,
                draft=dashboard.published is False,
            ) from ex
        # ``raise_for_access`` does not consult ``EXTRA_ACCESS_QUERY_EXCLUSIONS``
        # but the permalink command's dashboard lookup does, and answers with a
        # not-found error that nothing before the claim handles.
        if is_excluded_by_extra_access("dashboards", dashboard.id):
            raise ReportScheduleExecutorAccessDeniedError(
                "dashboard",
                user.username,
                "the dashboard is withheld from this user",
            )

    def _validate_dashboard_references(self) -> None:
        """
        Refuse to deliver a report that refers to a deleted filter.

        A filter removed from the dashboard after the report was saved cannot
        be honored. Delivering anyway would send the unfiltered dashboard and
        record the run as a success, so the recipients would have no way to
        tell the numbers were wrong.

        Only ids delivery actually applies are worth refusing over. An
        attachment-free alert links to the plain dashboard and never applies
        its stored ids, so refusing on an id that is never applied would stop
        a report that had been delivering correctly. A report moved to a chart
        keeps the dashboard and the stored ids it was saved with, and those
        reach nothing it renders, so they are not asked about either.

        Tab anchors are left out. A deleted filter changes the numbers that
        are sent, which is what makes a silent success wrong; a deleted tab
        only changes which part of the layout is shown, and chart selection
        already falls back to the tabs the page renders.
        """
        if self._report_schedule.chart or not self._attachments_enabled():
            return
        if missing := self._report_schedule.missing_dashboard_references(
            include_tabs=False
        ):
            raise ReportScheduleDashboardReferenceMissingError(missing)

    def _record_success(self) -> None:
        """
        Record a successful execution.

        Any execution warnings are attached by :meth:`create_log`, so they must
        not also be passed as the error message — doing so wrote every warning
        into the log row twice.
        """
        self.update_report_schedule_and_log(ReportState.SUCCESS, error_message=None)

    def _add_execution_warnings(self, warnings: list[str]) -> None:
        """Record warnings, skipping any already recorded for this execution."""
        self._execution_warnings.extend(
            w for w in dict.fromkeys(warnings) if w not in self._execution_warnings
        )

    def get_dashboard_urls(
        self, user_friendly: bool = False, **kwargs: Any
    ) -> list[str]:
        """
        Retrieve the URL for the dashboard tabs, or return the dashboard URL if no tabs are available.
        """  # noqa: E501
        # Called directly from AsyncExecuteReportScheduleCommand.run (permalink
        # pre-commit) without passing through _get_url, so it needs the same
        # deleted-target guard.
        if (
            self._report_schedule.dashboard_id is not None
            and self._report_schedule.dashboard is None
        ):
            raise ReportScheduleTargetDashboardDeletedError()
        self._raise_for_executor_dashboard_access()
        force = self._get_force_param()

        if (
            dashboard_state := self._report_schedule.extra.get("dashboard")
        ) and feature_flag_manager.is_feature_enabled("ALERT_REPORT_TABS"):
            native_filter_params, filter_warnings = (
                self._report_schedule.get_native_filters_params()
            )
            self._add_execution_warnings(filter_warnings)
            if anchor := dashboard_state.get("anchor"):
                try:
                    anchor_list = json.loads(anchor)
                    if not isinstance(anchor_list, list):
                        raise json.JSONDecodeError(
                            "Anchor value is not a list", anchor, 0
                        )
                    urls = self._get_tabs_urls(
                        anchor_list,
                        dashboard_state=dashboard_state,
                        native_filter_params=native_filter_params,
                        user_friendly=user_friendly,
                    )
                    return urls
                except (TypeError, json.JSONDecodeError):
                    logger.debug("Anchor value is not a list, Fall back to single tab")

            # Skip the permalink when there is nothing meaningful to encode —
            # an empty dashboard_state falls through to the plain URL below.
            # A non-empty anchor means a single tab was selected (it failed
            # JSON list parsing above) and still needs a permalink. Non-filter
            # state such as urlParams (e.g. standalone=true) must also be
            # preserved via a permalink.
            if (
                anchor
                or dashboard_state.get("urlParams")
                or (native_filter_params and native_filter_params != "()")
            ):
                state: DashboardPermalinkState = {**dashboard_state}
                state["urlParams"] = self._merge_native_filters_into_url_params(
                    state.get("urlParams"), native_filter_params
                )
                return [
                    self._get_tab_url(
                        state,
                        user_friendly=user_friendly,
                    )
                ]

        native_filter_params, filter_warnings = (
            self._report_schedule.get_native_filters_params()
        )
        self._add_execution_warnings(filter_warnings)
        if native_filter_params and native_filter_params != "()":
            # Preserve any urlParams from extra.dashboard (e.g. standalone=true)
            # set via API even when ALERT_REPORT_TABS is off — same merge
            # semantics as the protected branch above.
            fallback_state = self._report_schedule.extra.get("dashboard") or {}
            return [
                self._get_tab_url(
                    {
                        "urlParams": self._merge_native_filters_into_url_params(
                            fallback_state.get("urlParams"),
                            native_filter_params,
                        )
                    },
                    user_friendly=user_friendly,
                )
            ]

        dashboard = self._report_schedule.dashboard
        dashboard_id_or_slug = (
            dashboard.uuid if dashboard and dashboard.uuid else dashboard.id
        )

        return [
            get_url_path(
                "Superset.dashboard",
                user_friendly=user_friendly,
                dashboard_id_or_slug=dashboard_id_or_slug,
                force=force,
                **kwargs,
            )
        ]

    def _get_tab_url(
        self, dashboard_state: DashboardPermalinkState, user_friendly: bool = False
    ) -> str:
        """
        Get one tab url
        """
        # Content generation and failure notifications reach this method
        # without passing through ``get_dashboard_urls``, so the executor
        # check lives here to turn an exclusion (which the permalink command
        # reports as not-found) into the access-denied error callers handle.
        self._raise_for_executor_dashboard_access(require_executor=True)
        force = self._get_force_param()
        # ``Superset.dashboard_permalink`` redirects by appending this
        # state's ``urlParams`` *before* its own query string (which is
        # where the ``force`` we pass below lands). A stale ``force`` entry
        # already stored in ``urlParams`` would therefore be read first by
        # ``request.args.get("force")`` and shadow the one below, so strip
        # it here to keep ``force_screenshot`` authoritative.
        if url_params := dashboard_state.get("urlParams"):
            filtered_params = [p for p in url_params if p[0] != "force"]
            if len(filtered_params) != len(url_params):
                dashboard_state = {**dashboard_state, "urlParams": filtered_params}
        try:
            permalink_key = CreateDashboardPermalinkCommand(
                dashboard_id=str(self._report_schedule.dashboard.uuid),
                state=dashboard_state,
            ).run()
        except DashboardAccessDeniedError as ex:
            # The DAO deliberately returns a generic message, since its other
            # callers answer the denied requester. The report's own log and
            # its editors' notification may carry the specific reason.
            cause = ex.__cause__
            reason = (
                cause.error.message
                if isinstance(cause, SupersetSecurityException)
                else str(ex.message)
            )
            user = get_user()
            raise ReportScheduleExecutorAccessDeniedError(
                "dashboard", getattr(user, "username", "") or "", reason
            ) from ex

        # The report-generation flow runs inside an outer ``@transaction``
        # block (``ReportScheduleStateMachine.run``). Because of that,
        # ``CreateDashboardPermalinkCommand``'s inner ``@transaction``
        # decorator detects the active transaction and skips its own
        # commit — the new row is flushed to the session but not yet
        # visible to other database connections. Playwright then opens
        # the permalink URL on a separate connection to render the
        # report, which 404s because the row isn't committed. Commit
        # explicitly here so the permalink is visible before navigation
        # (#40996).
        db.session.commit()  # pylint: disable=consider-using-transaction

        return get_url_path(
            "Superset.dashboard_permalink",
            key=permalink_key,
            force=force,
            user_friendly=user_friendly,
        )

    @staticmethod
    def _merge_native_filters_into_url_params(
        existing: Optional[Sequence[Sequence[str]]],
        native_filter_params: Optional[str],
    ) -> list[Sequence[str]]:
        """
        Merge the report's ``native_filters`` into a permalink's existing
        ``urlParams``, deduping any prior ``native_filters`` entry so the
        report's value wins. All other params (e.g. ``standalone=true``)
        survive in their original order.
        """
        merged: list[Sequence[str]] = [
            list(p) for p in (existing or []) if p[0] != "native_filters"
        ]
        merged.append(["native_filters", native_filter_params or ""])
        return merged

    def _get_tabs_urls(
        self,
        tab_anchors: list[str],
        dashboard_state: Optional[DashboardPermalinkState] = None,
        native_filter_params: Optional[str] = None,
        user_friendly: bool = False,
    ) -> list[str]:
        """
        Get multiple tabs urls.

        Each per-tab permalink merges the report's ``native_filters`` into
        the original ``dashboard_state.urlParams`` (deduping any prior
        ``native_filters`` entry), so params like ``standalone=true`` are
        preserved — matching the precedence rules of the single-tab branch
        in :meth:`get_dashboard_urls`.
        """
        base_state: DashboardPermalinkState = dashboard_state or {}
        merged_params = self._merge_native_filters_into_url_params(
            base_state.get("urlParams"), native_filter_params
        )
        return [
            self._get_tab_url(
                {
                    "anchor": tab_anchor,
                    "dataMask": None,
                    "activeTabs": None,
                    "urlParams": merged_params,
                },
                user_friendly=user_friendly,
            )
            for tab_anchor in tab_anchors
        ]

    def _assert_execution_owned(self) -> None:
        """Do not deliver after recovery or a successor has fenced this worker."""
        context = self._report_execution_context
        if context is None or not context.execution_claimed:
            return
        # This no-op UPDATE needs matched-row counts, not changed-row counts.
        # SQLAlchemy's MySQL dialect enables CLIENT_FOUND_ROWS for this contract.
        with db.session.no_autoflush:
            owned = (
                db.session.query(ReportSchedule)
                .filter(
                    ReportSchedule.id == self._report_schedule.id,
                    ReportSchedule.execution_owner == str(self._execution_id),
                )
                .update(
                    {ReportSchedule.execution_owner: str(self._execution_id)},
                    synchronize_session=False,
                )
            )
        if owned != 1:
            db.session.rollback()  # pylint: disable=consider-using-transaction
            raise ReportSchedulePreviousWorkingError()
        # A CAS UPDATE also locks the row. Release it before network I/O,
        # including any pending state changes protected by this ownership check.
        db.session.commit()  # pylint: disable=consider-using-transaction

    def _get_screenshots(  # noqa: C901
        self, *, for_delivery: bool = True
    ) -> list[bytes]:
        """
        Get chart or dashboard screenshots
        :raises: ReportScheduleScreenshotFailedError
        """
        start_time: datetime = naive_utcnow()

        user, _ = resolve_executor_user(self._report_schedule)

        capture_context = _capture_execution_context(
            self._report_schedule, self._report_execution_context
        )

        max_width = app.config["ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH"]
        tab_anchors: list[str | None] = []
        empty_tab_suffixes: list[str | None] = []

        if self._report_schedule.chart:
            url = self._get_url()

            window_width, window_height = app.config["WEBDRIVER_WINDOW"]["slice"]
            width = min(max_width, self._report_schedule.custom_width or window_width)
            height = self._report_schedule.custom_height or window_height
            window_size = (width, height)

            screenshots: list[Union[ChartScreenshot, DashboardScreenshot]] = [
                ChartScreenshot(
                    url,
                    self._report_schedule.chart.digest,
                    window_size=window_size,
                    thumb_size=app.config["WEBDRIVER_WINDOW"]["slice"],
                )
            ]
        else:
            urls = self.get_dashboard_urls()
            tab_anchors = self._dashboard_tab_anchors(len(urls))
            empty_tab_suffixes = self._empty_tab_pane_suffixes(tab_anchors)
            window_width, window_height = app.config["WEBDRIVER_WINDOW"]["dashboard"]
            width = min(max_width, self._report_schedule.custom_width or window_width)
            height = self._report_schedule.custom_height or window_height
            window_size = (width, height)

            screenshots = [
                DashboardScreenshot(
                    url,
                    self._report_schedule.dashboard.digest,
                    window_size=window_size,
                    thumb_size=app.config["WEBDRIVER_WINDOW"]["dashboard"],
                    # A schedule that pins a height gets exactly that height.
                    trim_to_content=not self._report_schedule.custom_height,
                )
                for url in urls
            ]
        screenshot_index = 0

        def _suffix_at(index: int) -> str | None:
            return (
                empty_tab_suffixes[index] if index < len(empty_tab_suffixes) else None
            )

        try:
            imges = []
            for screenshot_index, screenshot in enumerate(screenshots):
                tab_context = capture_context
                tab_suffix = _suffix_at(screenshot_index)
                if tab_context is not None and tab_suffix:
                    tab_context = tab_context.with_empty_tab_pane(tab_suffix)
                imge = screenshot.get_screenshot(
                    user=user,
                    log_context=self._log_context,
                    report_execution_context=(
                        tab_context
                        if for_delivery or tab_context is None
                        else replace(
                            tab_context,
                            validate_for_delivery=False,
                        )
                    ),
                )
                if imge is None:
                    raise ReportScheduleScreenshotFailedError(
                        "Screenshot failed; aborting to avoid sending a partial report"
                    )
                if for_delivery:
                    self._validate_screenshot(imge)
                imges.append(imge)
            elapsed_seconds: float = (naive_utcnow() - start_time).total_seconds()
            logger.info(
                "report_capture_complete %s elapsed_seconds=%.2f "
                "remaining_seconds=%s screenshot_count=%s",
                self._log_context,
                elapsed_seconds,
                (
                    f"{self._report_execution_context.deadline.remaining_seconds:.2f}"
                    if self._report_execution_context
                    else None
                ),
                len(imges),
            )
        except SoftTimeLimitExceeded as ex:
            self._reject_capture("capture_interrupted")
            elapsed_seconds = (naive_utcnow() - start_time).total_seconds()
            logger.warning(
                "report_capture_terminal %s elapsed_seconds=%.2f "
                "remaining_seconds=%s terminal_reason=celery_soft_timeout",
                self._log_context,
                elapsed_seconds,
                (
                    f"{self._report_execution_context.deadline.remaining_seconds:.2f}"
                    if self._report_execution_context
                    else None
                ),
            )
            if self._report_schedule.type == ReportScheduleType.REPORT:
                raise
            # Alerts that attach a screenshot retain their established
            # format-specific timeout and error-notification behavior. Report
            # executions propagate the Celery signal to terminal cleanup.
            raise ReportScheduleScreenshotTimeout() from ex
        except ReportExecutionBudgetExceededError:
            self._reject_capture("capture_budget_exceeded")
            raise
        except Exception as ex:
            self._reject_capture("capture_failed")
            elapsed_seconds = (naive_utcnow() - start_time).total_seconds()
            logger.error(
                "report_capture_terminal %s elapsed_seconds=%.2f "
                "remaining_seconds=%s terminal_reason=%s",
                self._log_context,
                elapsed_seconds,
                (
                    f"{self._report_execution_context.deadline.remaining_seconds:.2f}"
                    if self._report_execution_context
                    else None
                ),
                type(ex).__name__,
            )
            if isinstance(ex, PlaywrightTimeout) and (
                isinstance(ex, ChartHoldersNeverMountedError)
                or _suffix_at(screenshot_index)
            ):
                raise ReportScheduleScreenshotFailedError(
                    self._render_timeout_message(
                        tab_anchors[screenshot_index]
                        if screenshot_index < len(tab_anchors)
                        else None,
                        crashed=isinstance(ex, DashboardRenderCrashedError),
                    )
                ) from ex
            raise ReportScheduleScreenshotFailedError(
                f"Failed taking a screenshot {str(ex)}"
            ) from ex
        if not imges:
            raise ReportScheduleScreenshotFailedError()
        return imges

    def _dashboard_tab_anchors(self, url_count: int) -> list[str | None]:
        """Return the tab anchor behind each dashboard URL, or ``None`` per URL.

        Anchors are only trusted when they map one-to-one onto the URLs and the
        report does not also pin ``activeTabs``, which would change which panes
        are active.
        """
        unknown: list[str | None] = [None] * url_count
        dashboard_state = self._report_schedule.extra.get("dashboard")
        if (
            not dashboard_state
            or not feature_flag_manager.is_feature_enabled("ALERT_REPORT_TABS")
            or dashboard_state.get("activeTabs")
        ):
            return unknown
        anchor = dashboard_state.get("anchor")
        if not anchor or not isinstance(anchor, str):
            return unknown
        try:
            anchor_list = json.loads(anchor)
        except json.JSONDecodeError:
            anchor_list = None
        if not isinstance(anchor_list, list):
            return [anchor] if url_count == 1 else unknown
        if len(anchor_list) != url_count or not all(
            isinstance(item, str) for item in anchor_list
        ):
            return unknown
        return list(anchor_list)

    def _empty_tab_pane_suffixes(self, anchors: list[str | None]) -> list[str | None]:
        """Return, per anchor, the pane key of a selected tab that holds no charts."""
        suffixes: list[str | None] = [None] * len(anchors)
        if not any(anchors):
            return suffixes
        try:
            position = self._report_schedule.dashboard.position
        except Exception:  # noqa: BLE001
            logger.warning(
                "Unable to read the dashboard layout for report %s; "
                "tab emptiness is not inferred",
                self._report_schedule.id,
                exc_info=True,
            )
            return suffixes
        try:
            attached_chart_ids = [
                chart.id for chart in self._report_schedule.dashboard.slices
            ]
        except Exception:  # noqa: BLE001
            logger.warning(
                "Unable to read the charts of the dashboard for report %s; "
                "tab emptiness is not inferred",
                self._report_schedule.id,
                exc_info=True,
            )
            return suffixes
        for index, anchor in enumerate(anchors):
            tab_info = selected_tab_chart_count(position, anchor, attached_chart_ids)
            if tab_info is not None and tab_info[0] == 0:
                suffixes[index] = tab_info[1]
        return suffixes

    def _render_timeout_message(self, anchor: str | None, crashed: bool = False) -> str:
        """Describe a bounded render failure without Playwright internals."""
        title: str | None = None
        if anchor:
            try:
                title = self._report_schedule.dashboard.tabs["all_tabs"].get(anchor)
            except Exception:  # noqa: BLE001
                title = None
        target = f'dashboard tab "{title}"' if title else "the dashboard"
        if crashed:
            return (
                f"Failed to render {target}: the page reported an unexpected "
                "error. Check that the dashboard loads in Superset and try again."
            )
        return (
            f"Timed out waiting for {target} to finish rendering. "
            "Check that the content loads in the dashboard and try again."
        )

    def _reject_capture(self, reason: str) -> None:
        """Keep capture failures sticky even if an intermediate caller catches them."""
        if self._report_execution_context is not None:
            self._report_execution_context.reject_capture(reason)

    def _validate_screenshot(self, screenshot: bytes | None) -> None:
        """Require a valid screenshot from any selected driver."""
        if self._report_execution_context is None:
            raise ReportScheduleScreenshotFailedError("Missing capture context")
        if screenshot is None:
            self._reject_capture("missing_image")
            raise ReportScheduleScreenshotFailedError(
                "Screenshot failed; aborting to avoid sending a partial report"
            )
        validate_report_screenshot(screenshot, self._report_execution_context)

    def _get_pdf(self) -> bytes:
        """
        Get chart or dashboard pdf
        :raises: ReportSchedulePdfFailedError
        """
        screenshots = self._get_screenshots()
        reserve_seconds = (
            self._report_execution_context.post_capture_reserve_seconds
            if self._report_execution_context
            else 0.0
        )
        self._phase_timeout(
            "pdf_generation",
            reserve_seconds=reserve_seconds,
        )
        for screenshot in screenshots:
            self._validate_screenshot(screenshot)
        pdf = build_pdf_from_screenshots(screenshots)
        if self._report_execution_context is not None:
            self._report_execution_context.approve_artifact(
                pdf,
                ReportArtifactKind.PDF,
            )
        self._phase_timeout(
            "pdf_generation",
            reserve_seconds=reserve_seconds,
        )

        return pdf

    def _raise_for_semantic_chart_refusal(
        self, failed_error: type[CommandException]
    ) -> None:
        """Refuse an unsupported semantic chart before requesting its data.

        The chart data API redacts its 400 message for report requests, so
        checking here is what lets the owner see why the report failed.
        """
        if refusal := semantic_chart_refusal(
            self._report_schedule.chart.datasource_type,
            self._report_schedule.chart.viz_type,
            form_data=saved_chart_form_data(self._report_schedule.chart),
        ):
            raise failed_error(refusal)

    def _include_semantic_chart_type(self, query_context: dict[str, Any]) -> None:
        """Identify refused charts without activating supported export processors."""
        pin_saved_chart_type(
            query_context,
            self._report_schedule.chart.datasource_type,
            self._report_schedule.chart.viz_type,
        )

    def _get_chart_data_request_payload(
        self,
        result_format: ChartDataResultFormat,
        *,
        form_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Build the POST payload used for chart data exports.

        :param result_format: Desired table-like chart data format.
        :param form_data: Optional current chart settings for embedded-table parity.
        :return: Query context updated with export result format/type and pagination.
        :raises ReportScheduleExecuteUnexpectedError: If the chart query context is
            missing or invalid.
        """
        try:
            query_context = json.loads(self._report_schedule.chart.query_context)
        except (TypeError, json.JSONDecodeError) as ex:
            raise ReportScheduleExecuteUnexpectedError(
                "Chart has no valid query context saved."
            ) from ex

        if not isinstance(query_context, dict):
            raise ReportScheduleExecuteUnexpectedError(
                "Chart has no valid query context saved."
            )

        if form_data is not None:
            query_context["form_data"] = dict(form_data)

        self._include_semantic_chart_type(query_context)

        result_type = ChartDataResultType.POST_PROCESSED.value
        force = bool(self._report_schedule.force_screenshot)
        query_context["result_format"] = result_format.value
        query_context["result_type"] = result_type
        query_context["force"] = force

        form_data = query_context.get("form_data")
        if isinstance(form_data, dict):
            form_data["result_format"] = result_format.value
            form_data["result_type"] = result_type
            form_data["force"] = force

            if form_data.get("server_pagination"):
                row_limit: int | str = form_data.get("row_limit") or 0
                row_limit = (
                    _get_embedded_row_limit(row_limit)
                    if result_format == ChartDataResultFormat.JSON
                    else row_limit
                )
                queries = query_context.get("queries")
                if isinstance(queries, list):
                    query_context["queries"] = unpage_queries(queries, row_limit)

        return query_context

    def _get_chart_data_url(self, **extra_params: Any) -> str:
        return get_url_path(
            "ChartDataRestApi.data",
            form_data=json.dumps({"slice_id": self._report_schedule.chart_id}),
            **extra_params,
        )

    @staticmethod
    def _post_chart_data(
        chart_url: str,
        auth_cookies: Optional[dict[str, str]],
        request_payload: dict[str, Any],
        timeout: Optional[float] = None,
    ) -> Optional[bytes]:
        """
        POST a chart data request using report executor authentication.

        :param chart_url: HTTP(S) chart data endpoint URL.
        :param auth_cookies: Authentication cookies to attach to the request.
        :param request_payload: Prepared chart data request payload.
        :param timeout: Optional request timeout in seconds.
        :return: Response body bytes, or None when response content is missing.
        :raises URLError: If the URL scheme is unsupported or the response fails.
        """
        if not auth_cookies:
            raise URLError("Missing authentication cookies for chart data request")

        cookie_str = ";".join([f"{key}={val}" for key, val in auth_cookies.items()])
        request_body = urllib.parse.urlencode(
            {"form_data": json.dumps(request_payload)}
        ).encode("utf-8")
        parsed_url = urllib.parse.urlparse(chart_url)
        if parsed_url.scheme not in {"http", "https"}:
            raise URLError(f"Unsupported chart data URL scheme: {parsed_url.scheme}")

        request = urllib.request.Request(  # noqa: S310
            chart_url,
            data=request_body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": cookie_str,
            },
            method="POST",
        )
        with closing(
            urllib.request.build_opener().open(request, timeout=timeout)  # noqa: S310
        ) as response:
            content = response.read()
            if response.getcode() != 200:
                raise URLError(response.getcode())
        return content or None

    def _get_data(self, result_format: ChartDataResultFormat) -> bytes:  # noqa: C901
        """
        Fetch tabular chart data (CSV or Excel) as raw bytes.

        Both formats are produced by the chart data export endpoint, so the
        bytes are fetched the same way and only differ by ``result_format``.
        This reuses the export path's post-processing and index handling,
        keeping report output consistent with a chart's manual export.
        """
        if result_format not in ChartDataResultFormat.table_like():
            raise ReportScheduleExecuteUnexpectedError(
                f"Unsupported chart data result format: {result_format}"
            )

        timeout_error: type[CommandException]
        failed_error: type[CommandException]
        if result_format == ChartDataResultFormat.XLSX:
            label, timeout_error, failed_error = (
                "Excel",
                ReportScheduleXlsxTimeout,
                ReportScheduleXlsxFailedError,
            )
        else:
            label, timeout_error, failed_error = (
                "CSV",
                ReportScheduleCsvTimeout,
                ReportScheduleCsvFailedError,
            )

        self._raise_for_semantic_chart_refusal(failed_error)

        start_time: datetime = naive_utcnow()
        user, username = resolve_executor_user(self._report_schedule)
        auth_cookies = machine_auth_provider_factory.instance.get_auth_cookies(user)

        if self._report_schedule.chart.query_context is None:
            logger.warning("No query context found, taking a screenshot to generate it")
            self._update_query_context(failed_error)
            db.session.refresh(self._report_schedule.chart)

        def get_timeout() -> float | None:
            """Cap every request by the available data-generation budget."""
            return self._phase_timeout(
                "data_generation",
                requested_seconds=app.config["ALERT_REPORTS_CSV_REQUEST_TIMEOUT"],
                reserve_seconds=(
                    self._report_execution_context.post_capture_reserve_seconds
                    if self._report_execution_context
                    else 0.0
                ),
            )

        try:
            if self._report_schedule.chart.query_context is None:
                url = self._get_url(result_format=result_format)
                endpoint = "/api/v1/chart/{id}/data/"

                def fetch(timeout: float | None) -> bytes | None:
                    """Fetch the legacy export without exposing its URL in logs."""
                    return get_chart_csv_data(
                        chart_url=url, auth_cookies=auth_cookies, timeout=timeout
                    )
            else:
                request_payload = self._get_chart_data_request_payload(result_format)
                url = self._get_chart_data_url(**self._download_reason_params())
                endpoint = "/api/v1/chart/data"

                def fetch(timeout: float | None) -> bytes | None:
                    """Use the saved query context's existing POST export path."""
                    return self._post_chart_data(
                        chart_url=url,
                        auth_cookies=auth_cookies,
                        request_payload=request_payload,
                        timeout=timeout,
                    )

            data = request_chart_data(
                fetch,
                get_timeout,
                retry=app.config["ALERT_REPORTS_CSV_REQUEST_RETRY"],
                endpoint=endpoint,
                log_context=self._log_context,
            )
            elapsed_seconds: float = (naive_utcnow() - start_time).total_seconds()
            logger.info(
                "%s data generation from %s as user %s took %.2fs - execution_id: %s",
                label,
                endpoint,
                username,
                elapsed_seconds,
                self._execution_id,
            )
        except SoftTimeLimitExceeded as ex:
            elapsed_seconds = (naive_utcnow() - start_time).total_seconds()
            logger.warning(
                "%s generation timeout after %.2fs - execution_id: %s",
                label,
                elapsed_seconds,
                self._execution_id,
            )
            if self._report_schedule.type == ReportScheduleType.REPORT:
                raise
            raise timeout_error() from ex
        except ChartDataRequestError as ex:
            if ex.category == "timeout":
                raise timeout_error() from ex
            raise failed_error(str(ex)) from ex
        except ReportExecutionBudgetExceededError:
            raise
        except Exception as ex:
            elapsed_seconds = (naive_utcnow() - start_time).total_seconds()
            logger.exception(
                "%s generation failed after %.2fs - execution_id: %s",
                label,
                elapsed_seconds,
                self._execution_id,
            )
            raise failed_error(f"Failed generating {label.lower()} {str(ex)}") from ex
        if not data:
            raise failed_error()
        return data

    def _get_embedded_data(self) -> pd.DataFrame:
        """
        Return data as a Pandas dataframe, to embed in notifications as a table.
        """
        self._raise_for_semantic_chart_refusal(ReportScheduleDataFrameFailedError)

        start_time: datetime = naive_utcnow()

        url: str
        user, username = resolve_executor_user(self._report_schedule)
        auth_cookies = machine_auth_provider_factory.instance.get_auth_cookies(user)

        if self._report_schedule.chart.query_context is None:
            logger.warning("No query context found, taking a screenshot to generate it")
            self._update_query_context()
            db.session.refresh(self._report_schedule.chart)

        try:
            timeout: float | None = self._phase_timeout(
                "dataframe_generation",
                requested_seconds=app.config["ALERT_REPORTS_CSV_REQUEST_TIMEOUT"],
                reserve_seconds=(
                    self._report_execution_context.post_capture_reserve_seconds
                    if self._report_execution_context
                    else 0.0
                ),
            )
            dataframe: pd.DataFrame | None
            if self._report_schedule.chart.query_context is None:
                url = self._get_url(result_format=ChartDataResultFormat.JSON)
                dataframe = get_chart_dataframe(url, auth_cookies, timeout=timeout)
            else:
                # Match the GET endpoint's current chart settings for client processing.
                form_data: dict[str, Any]
                try:
                    form_data = json.loads(self._report_schedule.chart.params)
                except (TypeError, json.JSONDecodeError):
                    form_data = {}
                if not isinstance(form_data, dict):
                    form_data = {}
                request_payload: dict[str, Any] = self._get_chart_data_request_payload(
                    ChartDataResultFormat.JSON, form_data=form_data or None
                )
                url = self._get_chart_data_url()
                dataframe = chart_data_to_dataframe(
                    self._post_chart_data(
                        chart_url=url,
                        auth_cookies=auth_cookies,
                        request_payload=request_payload,
                        timeout=timeout,
                    )
                )
            elapsed_seconds: float = (naive_utcnow() - start_time).total_seconds()
            logger.info(
                "DataFrame generation from %s as user %s took %.2fs - execution_id: %s",
                url,
                username,
                elapsed_seconds,
                self._execution_id,
            )
        except SoftTimeLimitExceeded as ex:
            elapsed_seconds = (naive_utcnow() - start_time).total_seconds()
            logger.warning(
                "DataFrame generation timeout after %.2fs - execution_id: %s",
                elapsed_seconds,
                self._execution_id,
            )
            if self._report_schedule.type == ReportScheduleType.REPORT:
                raise
            raise ReportScheduleDataFrameTimeout() from ex
        except ReportExecutionBudgetExceededError:
            raise
        except Exception as ex:
            elapsed_seconds = (naive_utcnow() - start_time).total_seconds()
            logger.error(
                "DataFrame generation failed after %.2fs - execution_id: %s",
                elapsed_seconds,
                self._execution_id,
            )
            raise ReportScheduleDataFrameFailedError(
                f"Failed generating dataframe {str(ex)}"
            ) from ex
        if dataframe is None:
            raise ReportScheduleCsvFailedError()
        return dataframe

    def _update_query_context(
        self,
        failed_error: type[CommandException] = ReportScheduleCsvFailedError,
    ) -> None:
        """
        Update chart query context.

        To load data from the endpoint the chart must have been saved
        with its query context. For charts without saved query context we
        get a screenshot to force the chart to produce and save the query
        context. ``failed_error`` lets the caller surface a format-specific
        failure (e.g. Excel vs CSV) when the screenshot fallback fails.
        """
        try:
            # These bytes only trigger query-context persistence, not delivery.
            # Keep the existing browser contract without the final-image gate.
            self._get_screenshots(for_delivery=False)
        except (
            ReportScheduleScreenshotFailedError,
            ReportScheduleScreenshotTimeout,
        ) as ex:
            raise failed_error(
                "Unable to fetch data because the chart has no query context "
                "saved, and an error occurred when fetching it via a screenshot. "
                "Please try loading the chart and saving it again."
            ) from ex

    def _get_log_data(self) -> HeaderDataType:
        chart_id = None
        dashboard_id = None
        report_source = None
        slack_channels = None
        if self._report_schedule.chart:
            report_source = ReportSourceFormat.CHART
            chart_id = self._report_schedule.chart_id
        else:
            report_source = ReportSourceFormat.DASHBOARD
            dashboard_id = self._report_schedule.dashboard_id

        if self._report_schedule.recipients:
            slack_channels = [
                recipient.recipient_config_json
                for recipient in self._report_schedule.recipients
                if recipient.type
                in [ReportRecipientType.SLACK, ReportRecipientType.SLACKV2]
            ]

        log_data: HeaderDataType = {
            "notification_type": self._report_schedule.type,
            "notification_source": report_source,
            "notification_format": self._report_schedule.report_format,
            "chart_id": chart_id,
            "dashboard_id": dashboard_id,
            "editors": [
                s.user.id
                for s in self._report_schedule.editors
                if s.type == SubjectType.USER and s.user
            ],
            "slack_channels": slack_channels,
            "execution_id": str(self._execution_id),
        }
        return log_data

    def _get_notification_content(self) -> NotificationContent:  # noqa: C901
        """
        Gets a notification content, this is composed by a title and a screenshot

        :raises: ReportScheduleScreenshotFailedError
        """
        csv_data: bytes | None = None
        xlsx_data: bytes | None = None
        screenshot_data = []
        pdf_data = None
        embedded_data = None
        error_text = None
        header_data = self._get_log_data()
        url = self._get_url(user_friendly=True)
        # NULL (rows predating the include_cta column) is treated as True
        include_cta = self._report_schedule.include_cta is not False and bool(url)

        if self._attachments_enabled():
            if self._report_schedule.report_format == ReportDataFormat.PNG:
                screenshot_data = self._get_screenshots()
                if not screenshot_data:
                    error_text = "Unexpected missing screenshot"
            elif self._report_schedule.report_format == ReportDataFormat.PDF:
                pdf_data = self._get_pdf()
                if not pdf_data:
                    error_text = "Unexpected missing pdf"
            elif (
                self._report_schedule.chart
                and self._report_schedule.report_format in ReportDataFormat.tabular()
            ):
                if self._report_schedule.report_format == ReportDataFormat.XLSX:
                    xlsx_data = self._get_data(ChartDataResultFormat.XLSX)
                    if not xlsx_data:
                        error_text = "Unexpected missing Excel file"
                else:
                    csv_data = self._get_data(ChartDataResultFormat.CSV)
                    if not csv_data:
                        error_text = "Unexpected missing csv file"
            elif self._report_schedule.report_format == ReportDataFormat.XLSX:
                raise ReportScheduleXlsxFailedError(
                    "XLSX reports are only supported for chart schedules"
                )
            if error_text:
                return NotificationContent(
                    name=sanitize_title(self._report_schedule.name),
                    text=error_text,
                    header_data=header_data,
                    url=url,
                    slack_retry_deadline=self._get_slack_retry_deadline(),
                    include_cta=include_cta,
                )

        if (
            self._attachments_enabled()
            and self._report_schedule.chart
            and self._report_schedule.report_format == ReportDataFormat.TEXT
        ):
            embedded_data = self._get_embedded_data()

        if self._report_schedule.email_subject:
            name = sanitize_title(self._report_schedule.email_subject)
        else:
            if self._report_schedule.chart:
                name = sanitize_title(
                    f"{self._report_schedule.name}: "
                    f"{self._report_schedule.chart.slice_name}"
                )
            elif self._report_schedule.dashboard:
                name = sanitize_title(
                    f"{self._report_schedule.name}: "
                    f"{self._report_schedule.dashboard.dashboard_title}"
                )
            else:
                name = sanitize_title(self._report_schedule.name)

        return NotificationContent(
            name=name,
            url=url,
            screenshots=screenshot_data,
            pdf=pdf_data,
            description=self._report_schedule.description,
            csv=csv_data,
            xlsx=xlsx_data,
            embedded_data=embedded_data,
            header_data=header_data,
            slack_retry_deadline=self._get_slack_retry_deadline(),
            include_cta=include_cta,
        )

    def _send_notification(
        self,
        notification_content: NotificationContent,
        recipient: ReportRecipients,
    ) -> None:
        """Send one notification, upgrading Slack v1 recipients when required."""
        self._assert_rendered_delivery_allowed(notification_content)
        if self._report_execution_context is not None:
            context = self._report_execution_context
            notification_content.delivery_deadline = (
                context.deadline.started_at
                + context.deadline.total_seconds
                - context.cleanup_reserve_seconds
            )
        notification = create_notification(recipient, notification_content)
        if app.config["ALERT_REPORTS_NOTIFICATION_DRY_RUN"]:
            logger.info(
                "Would send %s notification for alert %s. "
                "ALERT_REPORTS_NOTIFICATION_DRY_RUN is enabled, "
                "set it to False to send notifications.",
                recipient.type,
                self._report_schedule.name,
            )
            return

        if isinstance(notification, SlackNotification):
            self._slack_v1_upgrade.send(
                notification,
                notification_content,
                create_upgraded_notification=lambda: create_notification(
                    recipient,
                    notification_content,
                ),
            )
            return

        notification.send()

    def _assert_rendered_delivery_allowed(
        self,
        notification_content: NotificationContent,
    ) -> None:
        """Enforce fail-closed capture provenance before rendered delivery."""

        if not (notification_content.pdf or notification_content.screenshots):
            return

        report_context = getattr(self, "_report_execution_context", None)
        rejection_reasons = (
            report_context.capture_rejection_reasons
            if report_context is not None
            else ("missing_capture_context",)
        )
        if report_context is not None and not report_context.capture_was_rejected:
            try:
                for screenshot in notification_content.screenshots or []:
                    validate_report_screenshot(screenshot, report_context)
                if (
                    notification_content.pdf
                    and not report_context.artifact_was_validated(
                        notification_content.pdf,
                        ReportArtifactKind.PDF,
                    )
                ):
                    report_context.reject_capture("unvalidated_pdf")
                if not report_context.capture_was_rejected:
                    return
            except (SoftTimeLimitExceeded, ReportExecutionBudgetExceededError):
                raise
            except Exception as ex:
                report_context.reject_capture("delivery_validation_failed")
                raise ReportScheduleScreenshotFailedError(str(ex)) from ex
            rejection_reasons = report_context.capture_rejection_reasons

        logger.error(
            "report_delivery_blocked %s terminal_reason=capture_rejected "
            "rejection_reasons=%s",
            report_context.log_context
            if report_context is not None
            else self._log_context,
            ",".join(rejection_reasons),
        )
        raise ReportScheduleScreenshotFailedError(
            "Rendered report delivery blocked because capture validation "
            "did not produce an accepted artifact"
        )

    def _send(
        self,
        notification_content: NotificationContent,
        recipients: list[ReportRecipients],
    ) -> None:
        """
        Sends a notification to all recipients

        :raises: CommandException
        """
        notification_errors: list[SupersetError] = []
        upgraded_delivery_failed = False
        self._slack_v1_upgrade.reset()
        report_context = getattr(self, "_report_execution_context", None)
        self._assert_rendered_delivery_allowed(notification_content)
        for recipient in recipients:
            self._assert_execution_owned()
            try:
                log_report_delivery_phase(
                    report_context,
                    getattr(recipient, "type", None),
                    "start",
                    enforce_budget=True,
                )
                # Delivery outcomes may be ambiguous; do not replay the whole
                # execution after a notification may have been accepted.
                self._delivery_started = True
                self._send_notification(notification_content, recipient)
                log_report_delivery_phase(
                    report_context,
                    getattr(recipient, "type", None),
                    "complete",
                    enforce_budget=False,
                )
            except (
                UpdateFailedError,
                NotificationParamException,
                NotificationError,
                SupersetException,
            ) as ex:
                upgraded_delivery_failed = (
                    upgraded_delivery_failed
                    or self._slack_v1_upgrade.is_upgraded_recipient(recipient)
                )
                # collect errors but keep processing them
                notification_errors.append(
                    SupersetError(
                        message=str(ex.message) or type(ex).__name__,
                        error_type=SupersetErrorType.REPORT_NOTIFICATION_ERROR,
                        level=(
                            ErrorLevel.ERROR if ex.status >= 500 else ErrorLevel.WARNING
                        ),
                    )
                )
            except Exception:
                if self._slack_v1_upgrade.is_upgraded_recipient(recipient):
                    self._slack_v1_upgrade.restore_upgraded_recipients()
                raise
        if upgraded_delivery_failed:
            self._slack_v1_upgrade.restore_upgraded_recipients()
        if notification_errors:
            # log all errors but raise based on the most severe
            for error in notification_errors:
                logger.warning(str(error))

            if any(error.level == ErrorLevel.ERROR for error in notification_errors):
                raise ReportScheduleSystemErrorsException(errors=notification_errors)
            if any(error.level == ErrorLevel.WARNING for error in notification_errors):
                raise ReportScheduleClientErrorsException(errors=notification_errors)

    def _validate_recipients_policy(
        self, recipients: list[ReportRecipients] | None = None
    ) -> None:
        """
        Refuse to deliver when the recipients no longer comply with the global
        recipient policy (allowed domains / existing users only). Checked before
        any content is generated so no data is rendered for a blocked delivery.

        :raises ReportScheduleRecipientsNotAllowedError: on a policy violation
        """
        allowed_domains = ReportConfigDAO.get_effective_value(
            ReportConfigKey.ALLOWED_EMAIL_DOMAINS
        )
        limit_to_users = ReportConfigDAO.get_effective_value(
            ReportConfigKey.LIMIT_RECIPIENTS_TO_USERS
        )
        if not allowed_domains and not limit_to_users:
            return
        disallowed = ReportConfigDAO.find_disallowed_addresses(
            get_email_addresses(
                self._report_schedule.recipients if recipients is None else recipients
            ),
            allowed_domains=allowed_domains,
            limit_to_users=limit_to_users,
        )
        if disallowed:
            raise ReportScheduleRecipientsNotAllowedError(disallowed)

    @staticmethod
    def _anchor_list(anchor: Any) -> Optional[list[Any]]:
        """The anchors when ``get_dashboard_urls`` renders one page per item."""
        if not anchor:
            return None
        try:
            anchor_list = json.loads(anchor)
        except (json.JSONDecodeError, TypeError):
            return None
        return anchor_list if isinstance(anchor_list, list) else None

    @staticmethod
    def _page_data_mask(
        native_filters: str, permalink_data_mask: Any
    ) -> dict[str, Any]:
        """
        The data mask the page renders with. The permalink redirect URL-encodes
        the report's ``native_filters`` and the page decodes it once, so the page
        reads it as built; when it rison-decodes to an object, that object is the
        data mask, else the permalink's stored ``dataMask`` is (none: the
        dashboard defaults).

        :raises ValueError: when ``native_filters`` doesn't decode here, since the
            page's rison.js accepts text this decoder rejects and may render it,
            or the stored ``dataMask`` the page uses isn't an object
        """
        try:
            data_mask = rison.loads(native_filters)
        except Exception as ex:  # pylint: disable=broad-except
            raise ValueError(
                "native_filters may decode on the page but not here"
            ) from ex
        if isinstance(data_mask, dict):
            return data_mask
        if permalink_data_mask is None:
            return {}
        if not isinstance(permalink_data_mask, dict):
            raise ValueError("dataMask is not a dict")
        return permalink_data_mask

    def _permalink_page(
        self,
        url_params: Any,
        native_filters: str,
        anchors: Optional[list[str]],
        active_tabs: Any = None,
        permalink_data_mask: Any = None,
        chart_states: Any = None,
    ) -> _ReportPage:
        """
        The page of a permalink ``get_dashboard_urls`` builds from the stored
        ``url_params``, with the report's ``native_filters`` merged in.

        :raises ValueError: when the stored state can't be read, or the page reads
            a stored key the pre-check doesn't model
        """
        if not isinstance(active_tabs, list) or not all(
            isinstance(tab, str) for tab in active_tabs
        ):
            active_tabs = None
        if chart_states:
            raise ValueError("The report state has chartStates")
        url_params = url_params or []
        if not isinstance(url_params, list) or not all(
            isinstance(entry, (list, tuple)) and len(entry) == 2 for entry in url_params
        ):
            raise ValueError("urlParams is not a list of pairs")
        for key, _value in url_params:
            if key in _MODELLED_URL_PARAMS or (key == "standalone" and not active_tabs):
                continue
            raise ValueError(f"urlParams has {key}, which the check doesn't model")
        return _ReportPage(
            anchors,
            active_tabs,
            self._page_data_mask(native_filters, permalink_data_mask),
        )

    def _report_page(self) -> _ReportPage:
        """
        What the report's dashboard page renders with, following the URLs
        ``get_dashboard_urls`` builds: the stored state reaches the page only
        through a permalink, and the report's own ``native_filters`` replaces a
        stored one.

        :raises ValueError: when the stored state can't be read, or the page reads
            a stored key the pre-check doesn't model
        """
        native_filters, _warnings = self._report_schedule.get_native_filters_params()
        has_native_filters = bool(native_filters) and native_filters != "()"
        dashboard_state = self._report_schedule.extra.get("dashboard")
        if dashboard_state and feature_flag_manager.is_feature_enabled(
            "ALERT_REPORT_TABS"
        ):
            if not isinstance(dashboard_state, dict):
                raise ValueError("The report state is not a dict")
            anchor = dashboard_state.get("anchor")
            if (anchor_list := self._anchor_list(anchor)) is not None:
                return self._permalink_page(
                    dashboard_state.get("urlParams"),
                    native_filters,
                    [item if isinstance(item, str) else "" for item in anchor_list],
                )
            if anchor or dashboard_state.get("urlParams") or has_native_filters:
                if unmodelled := set(dashboard_state) - _MODELLED_STATE_KEYS:
                    raise ValueError(
                        f"The report state has {sorted(unmodelled)}, "
                        "which the check doesn't model"
                    )
                # The tab as the permalink redirect picks its fragment.
                tab = dashboard_state.get(
                    "anchor", cast(Optional[str], dashboard_state.get("hash"))
                )
                return self._permalink_page(
                    dashboard_state.get("urlParams"),
                    native_filters,
                    [tab] if tab else None,
                    active_tabs=dashboard_state.get("activeTabs"),
                    permalink_data_mask=dashboard_state.get("dataMask"),
                    chart_states=dashboard_state.get("chartStates"),
                )
        if has_native_filters:
            fallback_state = self._report_schedule.extra.get("dashboard") or {}
            if not isinstance(fallback_state, dict):
                raise ValueError("The report state is not a dict")
            return self._permalink_page(
                fallback_state.get("urlParams"), native_filters, None
            )
        return _ReportPage(None, None, {})

    @staticmethod
    def _chart_name(chart: Slice) -> str:
        return chart.slice_name or f"Chart {chart.id}"

    def _chart_error(self, chart: Slice, error: SupersetError) -> SupersetError:
        return SupersetError(
            message=f"{self._chart_name(chart)}: {error.message}",
            error_type=error.error_type,
            level=error.level,
            extra={**(error.extra or {}), "chart_id": chart.id},
        )

    def _unchecked_error(self, chart: Slice) -> SupersetError:
        record_report_unchecked(chart.id, self._report_schedule.dashboard_id)
        message = _("Time range limits could not be checked for this chart.")
        return SupersetError(
            message=f"{self._chart_name(chart)}: {message}",
            error_type=SupersetErrorType.TIME_RANGE_LIMIT_ERROR,
            level=ErrorLevel.ERROR,
            extra={"reason_code": "POLICY_UNAVAILABLE", "chart_id": chart.id},
        )

    @staticmethod
    def _limits_could_apply(chart: Slice, dashboard: Optional[Dashboard]) -> bool:
        datasource = cast("Explorable", chart.resolved_datasource)
        try:
            temporal = datasource is not None and has_temporal_column(datasource)
        except Exception:  # pylint: disable=broad-except
            temporal = True
        if not temporal:
            return False
        with limit_scope(
            dataset_id=chart.datasource_id
            if chart.datasource_type == DatasourceType.TABLE
            else None,
            chart_id=chart.id,
            dashboard_id=dashboard.id if dashboard else None,
        ):
            try:
                limits = get_effective_time_range_limits(
                    datasource, datetime.now(), dashboard
                )
            except TimeRangeLimitsInvalidError as ex:
                unavailable = limits_unavailable_error(datasource, dashboard)
                raise ReportScheduleTimeRangeLimitsUnavailableError(
                    [unavailable.error]
                ) from ex
        return limits is not None

    @staticmethod
    def _saved_dashboard(chart: Slice) -> Optional[Dashboard]:
        """
        The dashboard the check applies to a chart report: the one saved in the
        chart's query context, by the check's own rule for the executor.
        """
        if (datasource := chart.resolved_datasource) is None:
            return None
        try:
            context = json.loads(chart.query_context or "{}")
        except (TypeError, json.JSONDecodeError):
            return None
        form_data = context.get("form_data") if isinstance(context, dict) else None
        if not isinstance(form_data, dict):
            return None
        explorable = cast("Explorable", datasource)
        try:
            return chart_dashboard(
                explorable, Target(explorable, form_data, None, chart.id)
            )
        except TimeRangeLimitsUnavailableError as ex:
            raise ReportScheduleTimeRangeLimitsUnavailableError([ex.error]) from ex

    def _check_chart_date_ranges(
        self,
        chart: Slice,
        errors: list[SupersetError],
        dashboard: Optional[Dashboard] = None,
        data_mask: Optional[dict[str, Any]] = None,
    ) -> None:
        try:
            check_chart_date_ranges(chart, dashboard=dashboard, data_mask=data_mask)
        except TimeRangeLimitError as ex:
            errors.append(
                ex.error if dashboard is None else self._chart_error(chart, ex.error)
            )
        except TimeRangeLimitsUnavailableError as ex:
            raise ReportScheduleTimeRangeLimitsUnavailableError([ex.error]) from ex
        except Exception as ex:  # pylint: disable=broad-except
            lookup = (
                dashboard if dashboard is not None else self._saved_dashboard(chart)
            )
            if self._limits_could_apply(chart, lookup):
                logger.warning(
                    "Time range limits could not be checked for chart %s of "
                    "report schedule %s: %s - execution_id: %s",
                    chart.id,
                    self._report_schedule.id,
                    ex,
                    self._execution_id,
                )
                errors.append(self._unchecked_error(chart))

    def _check_dashboard_date_ranges(
        self, dashboard: Dashboard, errors: list[SupersetError]
    ) -> None:
        try:
            page = self._report_page()
            if not data_mask_is_readable(dashboard, page.data_mask):
                raise ValueError("The data mask can't be read")
            charts = report_dashboard_charts(dashboard, page.anchors, page.active_tabs)
        except Exception as ex:  # pylint: disable=broad-except
            logger.warning(
                "Time range limits could not be checked for dashboard %s of "
                "report schedule %s: %s - execution_id: %s",
                dashboard.id,
                self._report_schedule.id,
                ex,
                self._execution_id,
            )
            errors.extend(
                self._unchecked_error(chart)
                for chart in dashboard.slices
                if self._limits_could_apply(chart, dashboard)
            )
            return
        for chart in charts:
            self._check_chart_date_ranges(chart, errors, dashboard, page.data_mask)
        self._check_stored_date_ranges(dashboard, charts, errors)

    def _check_stored_date_ranges(
        self, dashboard: Dashboard, charts: list[Slice], errors: list[SupersetError]
    ) -> None:
        """
        Check each of ``charts`` that a time filter value stored on the report
        applies to, with the stored values and the dashboard defaults of its
        other filters. A chart that has already failed is skipped.
        """
        state = self._report_schedule.extra.get("dashboard")
        stored = report_time_data_mask(
            state.get("nativeFilters") if isinstance(state, dict) else None
        )
        if not stored:
            return
        failed = {(error.extra or {}).get("chart_id") for error in errors}
        for chart in charts:
            if chart.id not in failed and stored.keys() & time_filter_ids_in_scope(
                dashboard, chart.id
            ):
                self._check_chart_date_ranges(chart, errors, dashboard, stored)

    def _check_date_ranges(self) -> None:
        """
        Check the report's time ranges against the time range limits before
        anything renders or queries: the saved chart, or each chart the dashboard
        report shows, with the native filters its page renders. A dashboard
        report is also checked with the time filter values stored on it, whether
        or not its page applies them. A chart that can't be checked fails while a
        limit could apply. An alert is checked the same way once it triggers,
        when its notification attaches the chart or dashboard.

        The report's missing target, missing executor and the executor's
        dashboard access fail first, with their own errors.

        :raises: ReportScheduleTimeRangeLimitError,
            ReportScheduleTimeRangeLimitsUnavailableError
        """
        if (
            not feature_flag_manager.is_feature_enabled(TIME_RANGE_LIMITS_FLAG)
            or not self._attachments_enabled()
        ):
            return
        chart = self._report_schedule.chart
        dashboard = None if chart else self._report_schedule.dashboard
        if chart is None and dashboard is None:
            return
        resolve_executor_user(self._report_schedule)
        if dashboard is not None:
            self._raise_for_executor_dashboard_access()
        errors: list[SupersetError] = []
        with limit_path("report"):
            if dashboard is not None:
                self._check_dashboard_date_ranges(dashboard, errors)
            elif chart is not None:
                self._check_chart_date_ranges(chart, errors)
        if errors:
            raise ReportScheduleTimeRangeLimitError(errors)

    def send(self) -> None:
        """
        Creates the notification content and sends them to all recipients

        :raises: CommandException
        """
        self._validate_recipients_policy()
        self._validate_dashboard_references()
        self._check_date_ranges()
        notification_content = self._get_notification_content()
        self._send(notification_content, self._report_schedule.recipients)

    def _get_editor_recipients(self) -> list[ReportRecipients]:
        """
        Email recipients for notices meant for the schedule's editors.

        A group or role editor can have any number of members, so it doesn't fan out
        to all of them: only the schedule's creator and last modifier are notified,
        as long as they still belong to it. Deactivated users are always skipped.
        """
        editors = self._report_schedule.editors
        users = {
            s.user.id: s.user
            for s in editors
            if s.type == SubjectType.USER and s.user and s.user.is_active
        }
        shared_editor_ids = {s.id for s in editors if s.type != SubjectType.USER}
        if shared_editor_ids:
            for user in (
                self._report_schedule.created_by,
                self._report_schedule.changed_by,
            ):
                if (
                    user
                    and user.is_active
                    and shared_editor_ids.intersection(get_user_subject_ids(user.id))
                ):
                    users.setdefault(user.id, user)
        return [
            ReportRecipients(
                type=ReportRecipientType.EMAIL,
                recipient_config_json=json.dumps({"target": user.email}),
            )
            for user in users.values()
        ]

    def send_error(self, name: str, message: str) -> None:
        """
        Creates and sends a notification for an error, to all recipients

        :raises: CommandException
        """
        header_data = self._get_log_data()
        url = self._get_failure_notification_url()
        logger.info(
            "header_data in notifications for alerts and reports %s, taskid, %s",
            header_data,
            self._execution_id,
        )
        notification_content = NotificationContent(
            name=sanitize_title(name),
            text=message,
            is_editor_error=True,
            header_data=header_data,
            url=url,
            # NULL (rows predating the include_cta column) is treated as True
            include_cta=self._report_schedule.include_cta is not False and bool(url),
        )

        editor_recipients = self._get_editor_recipients()
        if not editor_recipients:
            logger.warning(
                "No active editor to notify about the failure of report schedule %s",
                self._report_schedule.id,
            )
        self._send(notification_content, editor_recipients)

    def is_in_grace_period(self) -> bool:
        """
        Checks if an alert is in it's grace period
        """
        last_success = ReportScheduleDAO.find_last_success_log(self._report_schedule)
        return (
            last_success is not None
            and self._report_schedule.grace_period
            and naive_utcnow() - timedelta(seconds=self._report_schedule.grace_period)
            < last_success.end_dttm
        )

    def is_in_error_grace_period(self) -> bool:
        """
        Checks if an alert/report on error is in it's notification grace period
        """
        last_success = ReportScheduleDAO.find_last_error_notification(
            self._report_schedule
        )
        if not last_success:
            return False
        return (
            last_success is not None
            and self._report_schedule.grace_period
            and naive_utcnow() - timedelta(seconds=self._report_schedule.grace_period)
            < last_success.end_dttm
        )

    def _get_retry_delay(self, attempt: int) -> int:
        """Exponential backoff: base * 2^attempt, capped at a configurable max."""
        base: int = app.config.get("ALERT_REPORTS_RETRY_BASE_DELAY_SECONDS", 60)
        cap: int = app.config.get("ALERT_REPORTS_RETRY_MAX_DELAY_SECONDS", 3600)
        return min(base * (2**attempt), cap)

    @staticmethod
    def _normalize_dttm(dt: Optional[datetime]) -> Optional[datetime]:
        """Strip timezone info and microseconds so naive/aware datetimes can
        be compared safely.  MySQL DateTime columns truncate microseconds,
        so without this the round-tripped anchor would differ from the
        in-memory value."""
        return normalize_window(dt)

    def _is_retry_window_stale(self) -> bool:
        """
        Return True if a new crontab window fired while the previous one was
        still retrying.  When stale the retry counter must be reset so the new
        window gets a fresh retry budget.

        Both sides are normalized to naive datetimes because
        retry_scheduled_dttm is a plain DateTime column (no timezone), while
        _scheduled_dttm may be tz-aware depending on the Celery broker.
        """
        anchor = self._normalize_dttm(self._report_schedule.retry_scheduled_dttm)
        current = self._normalize_dttm(self._scheduled_dttm)
        return anchor is not None and anchor != current

    def _increment_retry(self) -> int:
        """Increment retry_attempt, set the window anchor, and return the new count."""
        self._report_schedule.retry_attempt += 1
        # Store as naive — the column is a plain DateTime.
        self._report_schedule.retry_scheduled_dttm = self._normalize_dttm(
            self._scheduled_dttm
        )
        return self._report_schedule.retry_attempt

    def _reset_retry_counter(self) -> None:
        """Reset retry state after a terminal outcome."""
        self._report_schedule.retry_attempt = 0
        self._report_schedule.retry_scheduled_dttm = None

    def _schedule_retry(self, delay_seconds: int) -> None:
        """Re-queue the execute task with the given countdown (seconds)."""
        # Lazy import to avoid a circular dependency between execute.py and scheduler.py
        from superset.tasks.scheduler import execute as execute_task  # noqa: PLC0415

        # Pass the original crontab-trigger timestamp so the retry task
        # shares the same window identity.  This lets _is_retry_window_stale()
        # detect when a *new* crontab window fires while retries are in-flight.
        execute_task.apply_async(
            (
                self._report_schedule.id,
                self._scheduled_dttm.isoformat(),
                str(self._execution_id),
            ),
            countdown=delay_seconds,
            **get_report_task_timeout_options(
                is_report=self._report_schedule.type == ReportScheduleType.REPORT,
                working_timeout=self._report_schedule.working_timeout,
                config=app.config,
            ),
        )

    def send_retry_notification(
        self, attempt: int, max_attempts: int, error_message: str
    ) -> None:
        """
        Send a per-retry-attempt failure notification to the owners and/or recipients
        selected via the retry_notify_owners / retry_notify_recipients flags.
        """
        recipients: list[ReportRecipients] = []

        if self._report_schedule.retry_notify_owners:
            recipients.extend(self._get_editor_recipients())

        if self._report_schedule.retry_notify_recipients:
            try:
                self._validate_recipients_policy()
            except Exception:  # pylint: disable=broad-except
                # Policy lookup failure must not turn into unrestricted delivery.
                # Editor operational notifications remain independent of this policy.
                logger.warning(
                    "Skipping retry recipients: recipient policy unavailable "
                    "or violated",
                    exc_info=True,
                )
            else:
                recipients.extend(self._report_schedule.recipients)

        if not recipients:
            return

        header_data = self._get_log_data()
        url = self._get_failure_notification_url()
        notification_content = NotificationContent(
            name=sanitize_title(self._report_schedule.name),
            text="Report execution failed. Contact the report owner for details.",
            header_data=header_data,
            url=url,
            retry_attempt=attempt,
            retry_max_attempts=max_attempts,
            include_cta=self._report_schedule.include_cta is not False and bool(url),
        )
        self._send(notification_content, recipients)

    def send_final_failure_report(self, error_message: str) -> None:
        """
        Send the failed report notification to allowed configured recipients after
        all retry attempts have been exhausted and send_failed_reports is enabled.
        """
        self._validate_recipients_policy()
        header_data = self._get_log_data()
        url = self._get_failure_notification_url()
        max_attempts: int = self._report_schedule.retry_max_attempts
        notification_content = NotificationContent(
            name=sanitize_title(self._report_schedule.name),
            text=(
                "Report execution failed after retries. "
                "Contact the report owner for details."
            ),
            header_data=header_data,
            url=url,
            retry_max_attempts=max_attempts,
            include_cta=self._report_schedule.include_cta is not False and bool(url),
        )
        self._send(notification_content, self._report_schedule.recipients)

    def _handle_retry_or_error(  # noqa: C901
        self, error_message: str, original_exception: Exception
    ) -> bool:
        """
        Shared retry-or-error logic.  Returns True if a retry was scheduled
        (caller should ``return`` without re-raising), or False if the caller
        should fall through to its own error handling path.
        """
        if isinstance(
            original_exception,
            (
                ReportScheduleExecutorAccessDeniedError,
                ReportScheduleExecutorNotFoundError,
                ReportScheduleRecipientsNotAllowedError,
                # A deleted filter will not reappear on a retry.
                ReportScheduleDashboardReferenceMissingError,
                ReportScheduleTimeRangeLimitError,
            ),
        ):
            self._reset_retry_counter()
            return False

        if not feature_flag_manager.is_feature_enabled("ALERT_REPORTS_RETRY"):
            return False

        retry_on_failure: bool = self._report_schedule.retry_on_failure
        if not retry_on_failure:
            return False

        if self._delivery_started:
            self._reset_retry_counter()
            return False

        max_attempts: int = self._report_schedule.retry_max_attempts

        # If a new crontab window has fired since the first failure, reset the
        # retry counter so this window gets a fresh budget.
        if self._is_retry_window_stale():
            self._reset_retry_counter()

        current_attempt = self._report_schedule.retry_attempt

        # If this execution was itself a retry (current_attempt > 0),
        # send the retry-failure notification *after* the attempt ran so
        # the email reflects what happened, not what is about to be
        # scheduled.  ("You will receive an update after each retry.")
        # Suppress the last per-attempt notice only when a final notice replaces it.
        if current_attempt > 0 and (
            current_attempt < max_attempts
            or not self._report_schedule.send_failed_reports
        ):
            try:
                self.send_retry_notification(
                    current_attempt, max_attempts, error_message
                )
            except Exception:  # pylint: disable=broad-except
                logger.warning(
                    "Failed to send retry notification for report schedule "
                    "(execution %s)",
                    self._execution_id,
                    exc_info=True,
                )

        if current_attempt < max_attempts:
            # Schedule another attempt and exit cleanly (don't re-raise).
            self._increment_retry()
            try:
                self.update_report_schedule_and_log(
                    ReportState.RETRYING, error_message=error_message
                )
            except ReportScheduleUnexpectedError as logging_ex:
                logger.warning(
                    "Failed to log RETRYING state for report schedule "
                    "(execution %s) due to database issue",
                    self._execution_id,
                    exc_info=True,
                )
                raise original_exception from logging_ex
            self._schedule_retry(
                self._get_retry_delay(self._report_schedule.retry_attempt - 1)
            )
            return True  # retry scheduled — caller should return

        # All retries exhausted — reset counter and send final failure.
        self._reset_retry_counter()
        if self._report_schedule.send_failed_reports:
            try:
                self.send_final_failure_report(error_message)
            except Exception:  # pylint: disable=broad-except
                logger.warning(
                    "Failed to send final failure report for report schedule "
                    "(execution %s)",
                    self._execution_id,
                    exc_info=True,
                )
        return False  # exhausted — caller should handle error normally

    def is_on_working_timeout(self) -> bool:
        """
        Checks if an alert is in a working timeout
        """
        last_working = ReportScheduleDAO.find_last_entered_working_log(
            self._report_schedule
        )
        if not last_working and not self._report_schedule.execution_owner:
            return False
        # A worker can die between committing its claim and creating the log.
        # In that gap, a previous execution's old log must not expire this claim.
        entered_at = self._report_schedule.last_eval_dttm
        if not self._report_schedule.execution_owner and last_working:
            entered_at = last_working.end_dttm
        working_timeout = self._report_schedule.working_timeout
        if self._report_schedule.type == ReportScheduleType.REPORT:
            # Same effective budget the execution enforces (global budget
            # capped by the schedule's working_timeout, floored at the phase
            # reserves), so stale detection and enforcement share one number.
            working_timeout = int(
                resolve_report_execution_budget_seconds(
                    app.config,
                    working_timeout=working_timeout,
                )
            )
        return (
            working_timeout is not None
            and entered_at is not None
            and naive_utcnow() - timedelta(seconds=working_timeout) > entered_at
        )

    def next(self) -> None:
        raise NotImplementedError()


class ReportNotTriggeredErrorState(BaseReportState):
    """
    Handle Not triggered and Error state
    next final states:
    - Not Triggered
    - Success
    - Error
    """

    current_states = [ReportState.NOOP, ReportState.ERROR, ReportState.RETRYING]
    initial = True

    def next(self) -> None:  # noqa: C901
        # If retries from a previous crontab window are still in-flight and
        # this is a new crontab trigger, skip — let the active retry chain
        # finish.  If the report hasn't been touched in longer than the max
        # retry delay, consider the retry chain dead and let the new window
        # proceed (e.g., apply_async failed after committing RETRYING).
        if (
            feature_flag_manager.is_feature_enabled("ALERT_REPORTS_RETRY")
            and self._report_schedule.last_state == ReportState.RETRYING
            and self._is_retry_window_stale()
        ):
            max_delay: int = app.config.get(
                "ALERT_REPORTS_RETRY_MAX_DELAY_SECONDS", 3600
            )
            last_touched = self._report_schedule.last_eval_dttm
            now = naive_utcnow()
            if last_touched and (now - last_touched).total_seconds() < max_delay:
                logger.info(
                    "Skipping crontab execution for report %s — retries "
                    "from a previous window are still in-flight "
                    "(execution %s)",
                    self._report_schedule.id,
                    self._execution_id,
                )
                return

        self.update_report_schedule_and_log(ReportState.WORKING)
        try:
            # If it's an alert check if the alert is triggered
            if self._report_schedule.type == ReportScheduleType.ALERT:
                triggered, message = AlertCommand(
                    self._report_schedule, self._execution_id
                ).run()
                if not triggered:
                    self._reset_retry_counter()
                    self.update_report_schedule_and_log(
                        ReportState.NOOP, error_message=message
                    )
                    return
            self.send()
            # Clear any retry state from previous failed attempts in this window.
            # Always reset on success regardless of feature flag — prevents
            # stale counters from being reused if the flag is later re-enabled.
            self._reset_retry_counter()
            self._record_success()
        except SoftTimeLimitExceeded:
            # Persist the terminal state inside the cleanup grace period rather
            # than spending it on an error notification. The task-level handler
            # then reports the Celery task failure without performing DB work.
            self.update_report_schedule_and_log(
                ReportState.ERROR,
                error_message="celery_soft_timeout",
            )
            raise
        except ReportExecutionBudgetExceededError as ex:
            self.update_report_schedule_and_log(
                ReportState.ERROR,
                error_message=f"report_execution_budget_exhausted:{ex.phase}",
            )
            raise
        except (SupersetErrorsException, Exception) as first_ex:
            error_message = str(first_ex)
            if isinstance(first_ex, SupersetErrorsException):
                error_message = ";".join([error.message for error in first_ex.errors])

            if self._handle_retry_or_error(error_message, first_ex):
                return  # retry scheduled — exit cleanly

            try:
                self.update_report_schedule_and_log(
                    ReportState.ERROR, error_message=error_message
                )
            except (ReportScheduleUnexpectedError, SQLAlchemyError) as logging_ex:
                # Logging failed (likely StaleDataError), but we still want to
                # raise the original error so the root cause remains visible
                db.session.rollback()  # pylint: disable=consider-using-transaction
                logger.warning(
                    "Failed to log error for report schedule (execution %s) "
                    "due to database issue",
                    self._execution_id,
                    exc_info=True,
                )
                # Re-raise the original exception, not the logging failure
                raise first_ex from logging_ex

            # TODO (dpgaspar) convert this logic to a new state eg: ERROR_ON_GRACE
            if not self.is_in_error_grace_period():
                second_error_message = REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER
                try:
                    self.send_error(
                        f"Error occurred for {self._report_schedule.type}:"
                        f" {self._report_schedule.name}",
                        str(first_ex),
                    )

                except SupersetErrorsException as second_ex:
                    second_error_message = ";".join(
                        [error.message for error in second_ex.errors]
                    )
                except ReportScheduleUnexpectedError:
                    # send_error failed due to logging issue, log and continue
                    # to raise the original error
                    logger.warning(
                        "Failed to send error notification due to database issue",
                        exc_info=True,
                    )
                except Exception as second_ex:  # pylint: disable=broad-except
                    second_error_message = str(second_ex)
                finally:
                    try:
                        # Notification bookkeeping is not another execution outcome.
                        self.create_log(
                            second_error_message,
                            include_execution_warnings=False,
                        )
                    except ReportScheduleUnexpectedError:
                        # Logging failed again, log it but don't let it hide first_ex
                        logger.warning(
                            "Failed to log final error state due to database issue",
                            exc_info=True,
                        )
            raise


class ReportWorkingState(BaseReportState):
    """
    Handle Working state.

    When a report is found in WORKING state, one of three things happened:

    1. The report is genuinely still running (``working_timeout`` has not
       elapsed).
       → Record a refused-duplicate audit row and raise
         ``ReportSchedulePreviousWorkingError`` so this tick is skipped.

    2. The worker died (OOM, pod eviction, etc.) and the execution is stuck
       past its ``working_timeout``.
       → Take over the stuck execution's ownership in one compare-and-set,
         write a **NOOP** log row carrying
         ``REPORT_SCHEDULE_STUCK_RESET_MESSAGE`` and re-execute immediately
         via ``ReportNotTriggeredErrorState``, so the schedule delivers on
         this tick instead of skipping it. Taking over ownership fences the
         old worker out of delivery should it still be alive.

    3. As in 2, but an immediate retry is not safe or has already been tried:
       the stuck execution was itself such a retry (its id has a stuck-reset
       log row), this invocation is not for a newer schedule window than the
       stuck one, or it has no execution context to claim ownership with.
       → Set **ERROR**, notify the owners (subject to the error grace period)
         and raise ``ReportScheduleWorkingTimeoutError``.

    Rule 3 bounds recovery to a single immediate retry per stuck execution:
    a report whose worker is killed every time alternates between one retry
    and one ERROR, so owners are told about it rather than the schedule
    resetting itself silently forever.

    next states:
    - WORKING → immediate retry (stuck execution, first time)
    - ERROR (stuck execution, retry not allowed)
    - WORKING (genuinely still running)
    """

    current_states = [ReportState.WORKING]

    def _stuck_execution_id(
        self, last_working: ReportExecutionLog | None
    ) -> UUID | None:
        """Identify the stuck execution, preferring the schedule's owner claim."""
        if owner := self._report_schedule.execution_owner:
            try:
                return UUID(str(owner))
            except ValueError:
                return None
        return last_working.uuid if last_working else None

    def _stuck_retry_context(
        self, last_working: ReportExecutionLog | None
    ) -> ReportExecutionContext | None:
        """
        Return the claimed context for an immediate retry of a stuck execution,
        or None when the recovery must fall back to ERROR instead.
        """
        if self._report_execution_context is None:
            return None
        window = normalize_window(self._scheduled_dttm)
        previous_window = normalize_window(self._report_schedule.execution_window)
        if window is None or (
            previous_window is not None and window <= previous_window
        ):
            return None
        stuck_execution_id = self._stuck_execution_id(last_working)
        if stuck_execution_id == self._execution_id or (
            stuck_execution_id is not None
            and ReportScheduleDAO.find_stuck_reset_log(
                self._report_schedule, stuck_execution_id
            )
        ):
            return None
        return replace(self._report_execution_context, execution_claimed=True)

    def _notify_working_timeout(self, error_message: str) -> None:
        """Tell the owners about a working timeout without masking it."""
        try:
            if self.is_in_error_grace_period():
                return
            self.send_error(
                f"Error occurred for {self._report_schedule.type}:"
                f" {self._report_schedule.name}",
                error_message,
            )
            self.create_log(
                REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
                log_state=ReportState.ERROR,
                reuse_working_log=False,
            )
        except Exception:  # noqa: BLE001  # pylint: disable=broad-except
            db.session.rollback()  # pylint: disable=consider-using-transaction
            logger.warning(
                "Failed to send working timeout notification - execution_id: %s",
                self._execution_id,
                exc_info=True,
            )

    def next(self) -> None:
        if self.is_on_working_timeout():
            last_working = ReportScheduleDAO.find_last_entered_working_log(
                self._report_schedule
            )
            retry_context = self._stuck_retry_context(last_working)
            takeover: dict[Any, Any] = {ReportSchedule.execution_owner: None}
            if retry_context is not None:
                takeover = {
                    ReportSchedule.execution_owner: str(self._execution_id),
                    ReportSchedule.execution_window: normalize_window(
                        self._scheduled_dttm
                    ),
                    ReportSchedule.last_eval_dttm: naive_utcnow(),
                }
            try:
                with db.session.no_autoflush:
                    recovered = (
                        db.session.query(ReportSchedule)
                        .filter(
                            ReportSchedule.id == self._report_schedule.id,
                            ReportSchedule.last_state == ReportState.WORKING,
                            ReportSchedule.execution_owner
                            == self._report_schedule.execution_owner,
                            ReportSchedule.last_eval_dttm
                            == self._report_schedule.last_eval_dttm,
                        )
                        .update(takeover, synchronize_session=False)
                    )
            except DBAPIError as ex:
                if get_claim_conflict_sqlstate(ex) is None:
                    raise
                # A repeatable-read transaction can raise instead of missing the row.
                db.session.rollback()  # pylint: disable=consider-using-transaction
                raise ReportSchedulePreviousWorkingError() from ex
            if recovered != 1:
                db.session.rollback()  # pylint: disable=consider-using-transaction
                raise ReportSchedulePreviousWorkingError()
            elapsed_seconds = (
                (naive_utcnow() - last_working.end_dttm).total_seconds()
                if last_working and last_working.end_dttm
                else None
            )
            if retry_context is not None:
                logger.warning(
                    "Working state timeout after %.2fs, resetting and retrying "
                    "immediately - execution_id: %s",
                    elapsed_seconds if elapsed_seconds else 0,
                    self._execution_id,
                )
                # The schedule stays WORKING, now owned by this invocation, so
                # no other worker can claim it between the reset and the retry.
                # The NOOP row records the reset and marks this execution id as
                # a recovery retry for the next working-timeout check.
                self._report_execution_context = retry_context
                self.create_log(
                    REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
                    include_execution_warnings=False,
                    log_state=ReportState.NOOP,
                    reuse_working_log=False,
                )
                # create_log commits the takeover UPDATE. Until it does, a
                # same-id copy may still own the retry, so the flag waits.
                self.took_over_stuck_execution = True
                ReportNotTriggeredErrorState(
                    self._report_schedule,
                    self._scheduled_dttm,
                    self._execution_id,
                    retry_context,
                ).next()
                return
            logger.error(
                "Working state timeout after %.2fs - execution_id: %s",
                elapsed_seconds if elapsed_seconds else 0,
                self._execution_id,
            )
            exception_timeout = ReportScheduleWorkingTimeoutError()
            # Keep recovery owned by this invocation. If it reuses the original
            # execution id, create_log promotes that exact WORKING row. A distinct
            # invocation must not mutate the old audit row: Celery hard limits do
            # not preempt every worker pool, so the original worker may still be
            # alive. The recovery ERROR still unblocks the schedule without risking
            # a lost update or uncertain duplicate delivery.
            self.update_report_schedule_and_log(
                ReportState.ERROR,
                error_message=str(exception_timeout),
            )
            self._notify_working_timeout(str(exception_timeout))
            raise exception_timeout
        logger.warning(
            "Report still in working state, refusing to re-compute - execution_id: %s",
            self._execution_id,
        )
        exception_working = ReportSchedulePreviousWorkingError()
        # This invocation is terminal even though the active owner's schedule
        # must remain WORKING. Record a distinct ERROR audit row rather than
        # accumulating another WORKING row or unblocking the active schedule.
        self.create_log(
            error_message=str(exception_working),
            log_state=ReportState.ERROR,
            reuse_working_log=False,
        )
        elapsed, remaining = self._budget_values()
        logger.info(
            "report_execution_terminal %s state=%s terminal_reason=%s "
            "elapsed_seconds=%s remaining_seconds=%s",
            self._log_context,
            ReportState.ERROR.value,
            type(exception_working).__name__,
            f"{elapsed:.2f}" if elapsed is not None else None,
            f"{remaining:.2f}" if remaining is not None else None,
        )
        raise exception_working


class ReportSuccessState(BaseReportState):
    """
    Handle Success, Grace state
    next states:
    - Grace
    - Not triggered
    - Success
    """

    current_states = [ReportState.SUCCESS, ReportState.GRACE]

    def next(self) -> None:  # noqa: C901
        if self._report_schedule.type == ReportScheduleType.ALERT:
            if self.is_in_grace_period():
                self.update_report_schedule_and_log(
                    ReportState.GRACE,
                    error_message=str(ReportScheduleAlertGracePeriodError()),
                )
                return
            self.update_report_schedule_and_log(ReportState.WORKING)
            try:
                triggered, message = AlertCommand(
                    self._report_schedule, self._execution_id
                ).run()
                if not triggered:
                    self._reset_retry_counter()
                    self.update_report_schedule_and_log(
                        ReportState.NOOP, error_message=message
                    )
                    return
            except Exception as ex:
                if self._handle_retry_or_error(str(ex), ex):
                    return
                # Ensure the schedule always transitions out of WORKING to
                # ERROR, even if sending the error notification itself fails —
                # otherwise the schedule is stuck in WORKING until the working
                # timeout. Mirrors ReportNotTriggeredErrorState.next().
                # Only record the marker when the notification was actually
                # delivered; otherwise record the send failure so the grace-
                # period check doesn't incorrectly suppress future notifications.
                error_message = REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER
                try:
                    self.send_error(
                        f"Error occurred for {self._report_schedule.type}:"
                        f" {self._report_schedule.name}",
                        str(ex),
                    )
                except Exception as send_ex:  # noqa: BLE001  # pylint: disable=broad-except
                    error_message = str(send_ex) or str(ex)
                    logger.warning(
                        "Failed to send error notification for report schedule "
                        "(execution %s)",
                        self._execution_id,
                        exc_info=True,
                    )
                finally:
                    try:
                        self.update_report_schedule_and_log(
                            ReportState.ERROR,
                            error_message=error_message,
                        )
                    except ReportScheduleUnexpectedError:
                        logger.warning(
                            "Failed to log ERROR state for report schedule "
                            "(execution %s) due to database issue",
                            self._execution_id,
                            exc_info=True,
                        )
                raise

        # For REPORT types the ALERT branch above is skipped, so WORKING has not
        # been set yet. Set it before the (potentially slow) send() so a
        # concurrent scheduler tick is blocked by ReportWorkingState, preventing
        # duplicate notifications. ALERT types already set WORKING above.
        if self._report_schedule.type != ReportScheduleType.ALERT:
            self.update_report_schedule_and_log(ReportState.WORKING)

        try:
            self.send()
        except Exception as first_ex:  # pylint: disable=broad-except
            if self._handle_retry_or_error(str(first_ex), first_ex):
                return  # retry scheduled — exit cleanly

            try:
                self.update_report_schedule_and_log(
                    ReportState.ERROR, error_message=str(first_ex)
                )
            except (ReportScheduleUnexpectedError, SQLAlchemyError) as logging_ex:
                # Logging failed (likely StaleDataError), but we still want to
                # raise the original error so the root cause remains visible
                db.session.rollback()  # pylint: disable=consider-using-transaction
                logger.warning(
                    "Failed to log error for report schedule (execution %s) "
                    "due to database issue",
                    self._execution_id,
                    exc_info=True,
                )
                # Re-raise the original exception, not the logging failure
                raise first_ex from logging_ex

            # A delivery failure from the Success/Grace path must notify the
            # owner just like the first-run path (ReportNotTriggeredErrorState).
            # Without this, a schedule whose previous run succeeded would fail
            # silently — e.g. once a screenshot capture starts failing closed.
            # The error grace period still throttles repeated notifications.
            if not self.is_in_error_grace_period():
                second_error_message = REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER
                try:
                    self.send_error(
                        f"Error occurred for {self._report_schedule.type}:"
                        f" {self._report_schedule.name}",
                        str(first_ex),
                    )
                except SupersetErrorsException as second_ex:
                    second_error_message = ";".join(
                        [error.message for error in second_ex.errors]
                    )
                except ReportScheduleUnexpectedError:
                    # send_error failed due to logging issue; log and continue
                    # to raise the original error
                    logger.warning(
                        "Failed to send error notification due to database issue",
                        exc_info=True,
                    )
                except Exception as second_ex:  # pylint: disable=broad-except
                    second_error_message = str(second_ex)
                finally:
                    try:
                        # Preserve the grace-period marker without another terminal log.
                        self.create_log(
                            second_error_message, include_execution_warnings=False
                        )
                    except ReportScheduleUnexpectedError:
                        # Logging failed again; log it but don't hide first_ex
                        logger.warning(
                            "Failed to log final error state due to database issue",
                            exc_info=True,
                        )
            raise

        # send() succeeded — clear retry state and log success. Any execution
        # warnings are incorporated by create_log(). Always reset regardless
        # of feature flag to prevent stale counters.
        self._reset_retry_counter()
        self.update_report_schedule_and_log(ReportState.SUCCESS, error_message=None)


class ReportScheduleStateMachine:  # pylint: disable=too-few-public-methods
    """
    Simple state machine for Alerts/Reports states
    """

    states_cls = [ReportWorkingState, ReportNotTriggeredErrorState, ReportSuccessState]

    def __init__(
        self,
        task_uuid: UUID,
        report_schedule: ReportSchedule,
        scheduled_dttm: datetime,
        report_execution_context: ReportExecutionContext | None = None,
        execution_claim: ExecutionClaim | None = None,
    ):
        self._execution_id = task_uuid
        self._report_schedule = report_schedule
        self._scheduled_dttm = scheduled_dttm
        self._report_execution_context = report_execution_context
        self._execution_claim = execution_claim
        self._state: BaseReportState | None = None

    @property
    def took_over_stuck_execution(self) -> bool:
        """Whether this run's own takeover of a stuck execution matched the row."""
        return self._state is not None and self._state.took_over_stuck_execution

    @transaction()
    def run(self) -> None:
        initial_state = (
            self._execution_claim.initial_state
            if self._execution_claim is not None
            else self._report_schedule.last_state
        )
        for state_cls in self.states_cls:
            if (initial_state is None and state_cls.initial) or (
                initial_state in state_cls.current_states
            ):
                state = state_cls(
                    self._report_schedule,
                    self._scheduled_dttm,
                    self._execution_id,
                    self._report_execution_context,
                )
                self._state = state
                state.next()
                break
        else:
            raise ReportScheduleStateNotFoundError()


class AsyncExecuteReportScheduleCommand(BaseCommand):
    """
    Execute all types of report schedules.
    - On reports takes chart or dashboard screenshots and sends configured notifications
    - On Alerts uses related Command AlertCommand and sends configured notifications
    """

    def __init__(
        self,
        task_id: str,
        model_id: int,
        scheduled_dttm: datetime,
        *,
        is_retry: bool = False,
        expected_owner: str | None = None,
    ):
        self._model_id = model_id
        self._scheduled_dttm = scheduled_dttm
        self._execution_id = UUID(task_id)
        self._is_retry = is_retry
        self._expected_owner = expected_owner

    def run(self) -> None:  # noqa: C901
        monotonic_started_at = time.monotonic()
        report_execution_context: ReportExecutionContext | None = None
        owns_working_state = False
        state_machine: ReportScheduleStateMachine | None = None
        model: ReportSchedule | None = None
        try:
            model = self._load_model()

            retries_enabled = feature_flag_manager.is_feature_enabled(
                "ALERT_REPORTS_RETRY"
            )
            if self._is_retry and (
                not retries_enabled
                or not model.retry_on_failure
                or model.last_state != ReportState.RETRYING
                or normalize_window(model.retry_scheduled_dttm)
                != normalize_window(self._scheduled_dttm)
            ):
                if not retries_enabled or not model.retry_on_failure:
                    cancelled = cancel_disabled_retry(
                        db.session,
                        model.id,
                        self._scheduled_dttm,
                        self._expected_owner,
                        retries_enabled=retries_enabled,
                    )
                    if cancelled:
                        logger.info(
                            "report_retry_cancelled report_schedule_id=%s "
                            "reason=retries_disabled",
                            self._model_id,
                        )
                logger.info(
                    "report_retry_discarded report_schedule_id=%s execution_id=%s",
                    self._model_id,
                    self._execution_id,
                )
                return

            # All scheduled executions share ownership and retry fencing.
            if _should_build_execution_context(model):
                # An invocation that enters on WORKING is a duplicate or stale
                # recovery, not the owner that created the active row. Its state
                # handler may terminalize a stale execution, but the command
                # boundary must never infer ownership from a replayed UUID.
                total_seconds = _execution_budget_seconds(model)
                deadline = ReportExecutionDeadline(
                    total_seconds=total_seconds,
                    started_at=monotonic_started_at,
                )
                dashboard = model.dashboard
                expected_chart_count = (
                    len(dashboard.slices)
                    if dashboard is not None and dashboard.slices is not None
                    else (1 if model.chart_id is not None else None)
                )
                report_execution_context = ReportExecutionContext(
                    execution_id=self._execution_id,
                    attempt=model.retry_attempt + 1 if self._is_retry else 1,
                    report_schedule_id=model.id,
                    dashboard_id=model.dashboard_id,
                    chart_id=model.chart_id,
                    expected_chart_count=expected_chart_count,
                    deadline=deadline,
                    capture_reserve_seconds=float(
                        app.config["ALERT_REPORTS_EXECUTION_CAPTURE_RESERVE_SECONDS"]
                    )
                    if model.type == ReportScheduleType.REPORT
                    else 0.0,
                    delivery_reserve_seconds=float(
                        app.config["ALERT_REPORTS_EXECUTION_DELIVERY_RESERVE_SECONDS"]
                    )
                    if model.type == ReportScheduleType.REPORT
                    else 0.0,
                    cleanup_reserve_seconds=float(
                        app.config["ALERT_REPORTS_EXECUTION_CLEANUP_RESERVE_SECONDS"]
                    )
                    if model.type == ReportScheduleType.REPORT
                    else 0.0,
                )
                logger.info(
                    "report_execution_start %s total_budget_seconds=%.2f "
                    "elapsed_seconds=%.2f remaining_seconds=%.2f",
                    report_execution_context.log_context,
                    deadline.total_seconds,
                    deadline.elapsed_seconds,
                    deadline.remaining_seconds,
                )

            # Resolve content identity without rejecting an attachment-free alert.
            # Content fetches and AlertCommand validate their respective identities
            # inside the state machine, where failures are logged and terminalized.
            user, username = get_executor_user(model)

            start_time: datetime = naive_utcnow()
            with (
                override_user(user),
                override_query_log_context({"report_id": model.id}),
            ):
                # Pre-commit any permalink rows before the state machine's
                # @transaction() opens. When called inside a transaction,
                # CreateDashboardPermalinkCommand only flushes (not commits),
                # leaving the row invisible to Playwright's separate DB
                # connection. Running get_dashboard_urls() here — outside any
                # transaction — lets the command commit normally. The state
                # machine's inner call to get_dashboard_urls() hits get_entry()
                # for the same deterministic UUID and returns the
                # already-committed row without a second INSERT.
                if model.dashboard_id and user is not None:
                    state = BaseReportState(
                        model,
                        self._scheduled_dttm,
                        self._execution_id,
                        report_execution_context,
                    )
                    if state._attachments_enabled():
                        try:
                            state.get_dashboard_urls()
                        except (
                            DashboardAccessDeniedError,
                            ReportScheduleExecutorAccessDeniedError,
                        ) as ex:
                            # Nothing was created to pre-commit. Failing here,
                            # before the execution is claimed, would record no
                            # log, leave the state untouched and notify no
                            # one; the state machine meets the same denial
                            # inside its error handling, which records it.
                            logger.warning(
                                "report_permalink_precommit_skipped "
                                "report_schedule_id=%s execution_id=%s "
                                "reason=%s",
                                model.id,
                                self._execution_id,
                                type(ex).__name__,
                            )
                execution_claim = None
                if model.last_state != ReportState.WORKING:
                    execution_claim = claim_execution(
                        db.session,
                        model.id,
                        str(self._execution_id),
                        self._scheduled_dttm,
                        is_retry=self._is_retry,
                        expected_owner=self._expected_owner,
                        retries_enabled=feature_flag_manager.is_feature_enabled(
                            "ALERT_REPORTS_RETRY"
                        ),
                        stale_retry_seconds=app.config.get(
                            "ALERT_REPORTS_RETRY_MAX_DELAY_SECONDS", 3600
                        ),
                    )
                    if execution_claim is None:
                        logger.info(
                            "report_execution_not_claimed schedule_id=%s",
                            model.id,
                        )
                        return
                    owns_working_state = True
                    if report_execution_context is not None:
                        report_execution_context = replace(
                            report_execution_context, execution_claimed=True
                        )
                # Entering on WORKING, the state machine may take a stuck
                # execution over for an immediate retry; the boundary below
                # asks it whether this run's own takeover matched the row.
                state_machine = ReportScheduleStateMachine(
                    self._execution_id,
                    model,
                    self._scheduled_dttm,
                    report_execution_context,
                    execution_claim,
                )
                state_machine.run()

            elapsed_seconds: float = (naive_utcnow() - start_time).total_seconds()
            logger.info(
                "Report execution as user %s completed in %.2fs - execution_id: %s",
                username,
                elapsed_seconds,
                self._execution_id,
            )
        except (CommandException, SoftTimeLimitExceeded) as ex:
            took_over = (
                state_machine is not None and state_machine.took_over_stuck_execution
            )
            if model and (owns_working_state or took_over):
                persist_owned_report_execution_terminal_error(
                    model.id,
                    self._execution_id,
                    str(ex) or type(ex).__name__,
                    type(ex).__name__,
                    self._boundary_context(
                        report_execution_context,
                        owns_working_state,
                        took_over,
                    ),
                )
            raise
        except Exception as ex:
            took_over = (
                state_machine is not None and state_machine.took_over_stuck_execution
            )
            if model and (owns_working_state or took_over):
                persist_owned_report_execution_terminal_error(
                    model.id,
                    self._execution_id,
                    str(ex) or type(ex).__name__,
                    type(ex).__name__,
                    self._boundary_context(
                        report_execution_context,
                        owns_working_state,
                        took_over,
                    ),
                )
            raise ReportScheduleUnexpectedError(str(ex)) from ex

    def _boundary_context(
        self,
        context: ReportExecutionContext | None,
        owns_working_state: bool,
        took_over: bool,
    ) -> ReportExecutionContext | None:
        """
        Context for the terminal-error write at the command boundary.

        A recovery entered on WORKING owns the schedule only if its own
        takeover UPDATE matched the stuck row. An owner read cannot tell two
        deliveries of one task id apart: the copy that lost the takeover race
        would see the winner's owner (the same id) and write Error over the
        live retry.
        """
        if context is not None and not owns_working_state and took_over:
            return replace(context, execution_claimed=True)
        return context

    def validate(self) -> None:
        self._load_model()

    def _load_model(self) -> ReportSchedule:
        """Return the schedule to execute without storing it on the command."""
        logger.info(
            "session is validated: id %s, executionid: %s",
            self._model_id,
            self._execution_id,
        )
        found = (
            db.session.query(ReportSchedule).filter_by(id=self._model_id).one_or_none()
        )
        if found is None:
            raise ReportScheduleNotFoundError()
        return found
