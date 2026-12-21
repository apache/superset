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

from datetime import datetime
from unittest.mock import patch

import pytest
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm.session import Session

from superset.daos.report import (
    REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
    ReportScheduleDAO,
)
from superset.reports.models import (
    ReportCreationMethod,
    ReportExecutionLog,
    ReportSchedule,
    ReportScheduleType,
    ReportState,
)
from superset.utils import json


@pytest.fixture(autouse=True)
def _create_tables(session: Session) -> None:
    ReportSchedule.metadata.create_all(session.get_bind())  # pylint: disable=no-member


def _create_report(
    session: Session,
    name: str,
    extra_json: str = "{}",
) -> ReportSchedule:
    report = ReportSchedule(
        name=name,
        type=ReportScheduleType.REPORT,
        crontab="0 9 * * *",
        extra_json=extra_json,
    )
    session.add(report)
    session.flush()
    return report


def test_find_by_extra_metadata_returns_matching_reports(
    session: Session,
) -> None:
    extra = json.dumps({"dashboard_tab_ids": ["TAB-abc123"]})
    _create_report(session, "match", extra_json=extra)
    _create_report(session, "no-match", extra_json="{}")

    results = ReportScheduleDAO.find_by_extra_metadata("TAB-abc123")

    assert len(results) == 1
    assert results[0].name == "match"


def test_find_by_extra_metadata_returns_empty_when_no_match(
    session: Session,
) -> None:
    _create_report(session, "report1", extra_json='{"key": "value"}')

    results = ReportScheduleDAO.find_by_extra_metadata("nonexistent")

    assert results == []


def test_find_by_extra_metadata_escapes_percent_wildcard(
    session: Session,
) -> None:
    _create_report(session, "with-percent", extra_json='{"slug": "100%done"}')
    _create_report(session, "other", extra_json='{"slug": "100xdone"}')

    results = ReportScheduleDAO.find_by_extra_metadata("100%done")

    assert len(results) == 1
    assert results[0].name == "with-percent"


def test_find_by_extra_metadata_escapes_underscore_wildcard(
    session: Session,
) -> None:
    _create_report(session, "with-underscore", extra_json='{"slug": "a_b"}')
    _create_report(session, "other", extra_json='{"slug": "axb"}')

    results = ReportScheduleDAO.find_by_extra_metadata("a_b")

    assert len(results) == 1
    assert results[0].name == "with-underscore"


def test_find_by_native_filter_id_returns_matching_reports(
    session: Session,
) -> None:
    extra = json.dumps({"dashboard": {"nativeFilters": "NATIVE_FILTER-abc123"}})
    _create_report(session, "match", extra_json=extra)
    _create_report(session, "no-match", extra_json="{}")

    results = ReportScheduleDAO.find_by_native_filter_id("NATIVE_FILTER-abc123")

    assert len(results) == 1
    assert results[0].name == "match"


def test_find_by_native_filter_id_escapes_percent_wildcard(
    session: Session,
) -> None:
    _create_report(session, "with-percent", extra_json='{"id": "FILTER-100%x"}')
    _create_report(session, "other", extra_json='{"id": "FILTER-100yx"}')

    results = ReportScheduleDAO.find_by_native_filter_id("FILTER-100%x")

    assert len(results) == 1
    assert results[0].name == "with-percent"


def test_find_by_native_filter_id_escapes_underscore_wildcard(
    session: Session,
) -> None:
    _create_report(session, "with-underscore", extra_json='{"id": "FILTER-a_b"}')
    _create_report(session, "other", extra_json='{"id": "FILTER-axb"}')

    results = ReportScheduleDAO.find_by_native_filter_id("FILTER-a_b")

    assert len(results) == 1
    assert results[0].name == "with-underscore"


@patch("superset.daos.report.get_user_id", return_value=1)
def test_validate_unique_creation_method_ignores_other_creation_methods(
    mock_user_id, session: Session
) -> None:
    """A self-subscribed alert (creation method "alerts_reports") attached to
    a chart doesn't compete with a "charts"-sourced report for that same
    chart's one-report-per-creation-method slot."""
    existing = ReportSchedule(
        name="existing-alert",
        type=ReportScheduleType.ALERT,
        crontab="* * * * *",
        chart_id=1,
        creation_method=ReportCreationMethod.ALERTS_REPORTS,
        created_by_fk=1,
    )
    session.add(existing)
    session.flush()

    assert (
        ReportScheduleDAO.validate_unique_creation_method(
            chart_id=1, creation_method=ReportCreationMethod.CHARTS
        )
        is True
    )


@patch("superset.daos.report.get_user_id", return_value=1)
def test_validate_unique_creation_method_conflicts_on_same_creation_method(
    mock_user_id, session: Session
) -> None:
    existing = ReportSchedule(
        name="existing-report",
        type=ReportScheduleType.REPORT,
        crontab="* * * * *",
        chart_id=1,
        creation_method=ReportCreationMethod.CHARTS,
        created_by_fk=1,
    )
    session.add(existing)
    session.flush()

    assert (
        ReportScheduleDAO.validate_unique_creation_method(
            chart_id=1, creation_method=ReportCreationMethod.CHARTS
        )
        is False
    )


def test_find_active_returns_active_reports(session: Session) -> None:
    report = _create_report(session, "active-report")
    report.active = True

    results = ReportScheduleDAO.find_active()

    assert len(results) == 1
    assert results[0].name == "active-report"


@patch("superset.daos.report.db")
def test_find_active_returns_empty_list_on_programming_error(mock_db) -> None:
    mock_db.session.query.side_effect = ProgrammingError(
        "SELECT * FROM report_schedule", {}, Exception("relation does not exist")
    )

    assert ReportScheduleDAO.find_active() == []


def _create_execution_log(
    session: Session,
    schedule: ReportSchedule,
    state: ReportState,
    end_dttm: datetime,
    error_message: str | None = None,
) -> ReportExecutionLog:
    log = ReportExecutionLog(
        report_schedule=schedule,
        state=state,
        error_message=error_message,
        scheduled_dttm=end_dttm,
        start_dttm=end_dttm,
        end_dttm=end_dttm,
    )
    session.add(log)
    session.flush()
    return log


def test_find_last_error_notification_ignores_prior_non_error_logs(
    session: Session,
) -> None:
    """Historical NOOP/SUCCESS logs before an error cycle must not disable
    the error notification grace period."""
    schedule = _create_report(session, "alert-with-history")
    _create_execution_log(
        session, schedule, ReportState.SUCCESS, datetime(2026, 1, 1, 9, 50, 0)
    )
    _create_execution_log(
        session, schedule, ReportState.NOOP, datetime(2026, 1, 1, 9, 59, 0)
    )
    _create_execution_log(
        session,
        schedule,
        ReportState.ERROR,
        datetime(2026, 1, 1, 10, 0, 0),
        error_message="Database error",
    )
    marker = _create_execution_log(
        session,
        schedule,
        ReportState.ERROR,
        datetime(2026, 1, 1, 10, 0, 1),
        error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    )
    _create_execution_log(
        session, schedule, ReportState.WORKING, datetime(2026, 1, 1, 10, 1, 0)
    )
    _create_execution_log(
        session,
        schedule,
        ReportState.ERROR,
        datetime(2026, 1, 1, 10, 1, 0),
        error_message="Database error",
    )

    found = ReportScheduleDAO.find_last_error_notification(schedule)
    assert found is not None
    assert found.id == marker.id


def test_find_last_error_notification_resets_after_recovery_and_tracks_next_cycle(
    session: Session,
) -> None:
    """A non-error execution after the last error notification resets the
    grace period; a subsequent error notification starts a new cycle."""
    schedule = _create_report(session, "alert-recovery")
    _create_execution_log(
        session,
        schedule,
        ReportState.ERROR,
        datetime(2026, 1, 1, 10, 0, 1),
        error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    )
    _create_execution_log(
        session, schedule, ReportState.NOOP, datetime(2026, 1, 1, 10, 1, 0)
    )

    assert ReportScheduleDAO.find_last_error_notification(schedule) is None

    second_marker = _create_execution_log(
        session,
        schedule,
        ReportState.ERROR,
        datetime(2026, 1, 1, 10, 2, 1),
        error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    )
    found = ReportScheduleDAO.find_last_error_notification(schedule)
    assert found is not None
    assert found.id == second_marker.id


def test_find_last_error_notification_same_second_tiebreaker(
    session: Session,
) -> None:
    """When logs share the same 1-second timestamp, insertion id breaks ties."""
    same_sec = datetime(2026, 1, 1, 10, 0, 0)

    prior_noop_schedule = _create_report(session, "same-sec-prior-noop")
    _create_execution_log(session, prior_noop_schedule, ReportState.NOOP, same_sec)
    marker = _create_execution_log(
        session,
        prior_noop_schedule,
        ReportState.ERROR,
        same_sec,
        error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    )
    found = ReportScheduleDAO.find_last_error_notification(prior_noop_schedule)
    assert found is not None
    assert found.id == marker.id

    recovered_schedule = _create_report(session, "same-sec-recovered")
    _create_execution_log(
        session,
        recovered_schedule,
        ReportState.ERROR,
        same_sec,
        error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    )
    _create_execution_log(session, recovered_schedule, ReportState.NOOP, same_sec)
    assert ReportScheduleDAO.find_last_error_notification(recovered_schedule) is None


def test_find_last_error_notification_isolates_schedules_and_handles_missing_marker(
    session: Session,
) -> None:
    schedule = _create_report(session, "target-schedule")
    other = _create_report(session, "other-schedule")

    assert ReportScheduleDAO.find_last_error_notification(schedule) is None

    marker = _create_execution_log(
        session,
        schedule,
        ReportState.ERROR,
        datetime(2026, 1, 1, 10, 0, 1),
        error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    )
    _create_execution_log(
        session, other, ReportState.SUCCESS, datetime(2026, 1, 1, 10, 5, 0)
    )

    found = ReportScheduleDAO.find_last_error_notification(schedule)
    assert found is not None
    assert found.id == marker.id


def test_find_last_error_notification_ignores_retrying_logs(
    session: Session,
) -> None:
    """RETRYING rows emitted under ALERT_REPORTS_RETRY must not reset the
    error notification grace period."""
    schedule = _create_report(session, "alert-with-retries")
    marker = _create_execution_log(
        session,
        schedule,
        ReportState.ERROR,
        datetime(2026, 1, 1, 10, 0, 0),
        error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    )
    _create_execution_log(
        session,
        schedule,
        ReportState.RETRYING,
        datetime(2026, 1, 1, 10, 5, 0),
        error_message="Database error",
    )

    assert ReportScheduleDAO.find_last_error_notification(schedule) == marker

    _create_execution_log(
        session, schedule, ReportState.SUCCESS, datetime(2026, 1, 1, 10, 10, 0)
    )
    assert ReportScheduleDAO.find_last_error_notification(schedule) is None


def test_find_last_error_notification_ignores_stuck_reset_noop_logs(
    session: Session,
) -> None:
    """Stuck-execution takeover NOOP logs must not reset the error notification
    grace period, while normal NOOP recovery logs with messages still do."""
    schedule = _create_report(session, "alert-with-stuck-reset")
    marker = _create_execution_log(
        session,
        schedule,
        ReportState.ERROR,
        datetime(2026, 1, 1, 10, 0, 0),
        error_message=REPORT_SCHEDULE_ERROR_NOTIFICATION_MARKER,
    )
    _create_execution_log(
        session,
        schedule,
        ReportState.NOOP,
        datetime(2026, 1, 1, 10, 5, 0),
        error_message=REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
    )

    assert ReportScheduleDAO.find_last_error_notification(schedule) == marker

    _create_execution_log(
        session,
        schedule,
        ReportState.NOOP,
        datetime(2026, 1, 1, 10, 10, 0),
        error_message="Alert query returned False",
    )
    assert ReportScheduleDAO.find_last_error_notification(schedule) is None
