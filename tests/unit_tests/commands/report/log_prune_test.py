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

from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from superset.commands.report.log_prune import AsyncPruneReportScheduleLogCommand
from superset.daos.report import (
    REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
    ReportScheduleDAO,
)
from superset.reports.models import (
    ReportExecutionLog,
    ReportSchedule,
    ReportScheduleType,
    ReportState,
)
from superset.utils import json
from superset.utils.dates import naive_utcnow

RETENTION_DAYS = 30


def _make_schedule(
    session: Session,
    schedule_type: ReportScheduleType,
    config: dict[str, object] | None = None,
) -> ReportSchedule:
    report = ReportSchedule(
        name="prune-test",
        type=schedule_type,
        crontab="* * * * *",
        log_retention=RETENTION_DAYS,
        validator_config_json=json.dumps(config) if config is not None else None,
    )
    session.add(report)
    session.flush()
    return report


def _add_old_logs(session: Session, report: ReportSchedule, count: int) -> None:
    """Add `count` logs older than retention. The log's value is its age in days,
    so a smaller value means a newer row."""
    for i in range(count):
        age_days = RETENTION_DAYS + 10 + i
        when = naive_utcnow() - timedelta(days=age_days)
        session.add(
            ReportExecutionLog(
                report_schedule=report,
                scheduled_dttm=when,
                end_dttm=when,
                state=ReportState.SUCCESS,
                value=float(age_days),
            )
        )
    session.flush()


def _remaining_values(session: Session, report: ReportSchedule) -> list[float]:
    session.expire_all()
    logs = (
        session.query(ReportExecutionLog)
        .filter(ReportExecutionLog.report_schedule_id == report.id)
        .order_by(ReportExecutionLog.end_dttm.desc())
        .all()
    )
    return [log.value for log in logs]


def test_prune_keeps_newest_rows_for_consecutive_alert(session: Session) -> None:
    ReportSchedule.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    report = _make_schedule(
        session,
        ReportScheduleType.ALERT,
        {"op": ">", "threshold": 10, "consecutive_checks": 3},
    )
    _add_old_logs(session, report, count=5)

    AsyncPruneReportScheduleLogCommand().run()

    # the 3 newest rows survive even though all are past retention
    assert _remaining_values(session, report) == [40.0, 41.0, 42.0]
    # and the alert can still read the history it needs
    recent = ReportScheduleDAO.find_recent_alert_results(report, limit=3)
    assert [log.value for log in recent] == [40.0, 41.0, 42.0]


def test_recent_alert_results_ignore_stuck_reset_noop(session: Session) -> None:
    ReportSchedule.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    report = _make_schedule(session, ReportScheduleType.ALERT)
    now = naive_utcnow()
    logs = [
        ReportExecutionLog(
            report_schedule=report,
            scheduled_dttm=now - timedelta(minutes=2),
            start_dttm=now - timedelta(minutes=2),
            end_dttm=now - timedelta(minutes=2),
            state=ReportState.NOOP,
            error_message=None,
            value=1.0,
        ),
        ReportExecutionLog(
            report_schedule=report,
            scheduled_dttm=now - timedelta(minutes=1),
            start_dttm=now - timedelta(minutes=1),
            end_dttm=now - timedelta(minutes=1),
            state=ReportState.NOOP,
            error_message="An unrelated no-op",
            value=2.0,
        ),
        ReportExecutionLog(
            report_schedule=report,
            scheduled_dttm=now,
            start_dttm=now,
            end_dttm=now,
            state=ReportState.NOOP,
            error_message=REPORT_SCHEDULE_STUCK_RESET_MESSAGE,
            value=3.0,
        ),
    ]
    session.add_all(logs)
    session.flush()

    recent = ReportScheduleDAO.find_recent_alert_results(report, limit=10)

    assert [log.value for log in recent] == [2.0, 1.0]


def test_prune_keeps_previous_row_for_percent_change_single_check(
    session: Session,
) -> None:
    ReportSchedule.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    report = _make_schedule(
        session,
        ReportScheduleType.ALERT,
        {
            "op": ">",
            "threshold": 10,
            "mode": "percent_change",
            "direction": "increase",
            "consecutive_checks": 1,
        },
    )
    _add_old_logs(session, report, count=4)

    AsyncPruneReportScheduleLogCommand().run()

    assert _remaining_values(session, report) == [40.0]


def test_prune_deletes_all_old_rows_for_plain_alert(session: Session) -> None:
    ReportSchedule.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    report = _make_schedule(
        session,
        ReportScheduleType.ALERT,
        {"op": ">", "threshold": 10},
    )
    _add_old_logs(session, report, count=4)

    AsyncPruneReportScheduleLogCommand().run()

    assert _remaining_values(session, report) == []


def test_prune_deletes_all_old_rows_for_report(session: Session) -> None:
    ReportSchedule.metadata.create_all(session.get_bind())  # pylint: disable=no-member

    report = _make_schedule(session, ReportScheduleType.REPORT)
    _add_old_logs(session, report, count=4)

    AsyncPruneReportScheduleLogCommand().run()

    assert _remaining_values(session, report) == []


@pytest.mark.parametrize("log_retention", [999_999, 1_000_000_000])
def test_prune_skips_retention_past_the_earliest_date(
    session: Session, log_retention: int
) -> None:
    """A retention past year 1 does not stop other reports' logs being pruned."""
    engine = session.get_bind()
    ReportSchedule.metadata.create_all(
        engine,
        tables=[ReportSchedule.__table__, ReportExecutionLog.__table__],
    )
    old = naive_utcnow() - timedelta(days=400)
    schedules = [
        ReportSchedule(
            name=name,
            type=ReportScheduleType.ALERT,
            crontab="0 9 * * *",
            log_retention=retention,
        )
        for name, retention in [
            ("before", 30),
            ("long", log_retention),
            ("after", 30),
        ]
    ]
    session.add_all(schedules)
    session.flush()
    for schedule in schedules:
        session.add(
            ReportExecutionLog(
                report_schedule=schedule,
                scheduled_dttm=old,
                start_dttm=old,
                end_dttm=old,
                state=ReportState.SUCCESS,
            )
        )
    session.commit()

    AsyncPruneReportScheduleLogCommand().run()

    remaining = {
        log.report_schedule.name for log in session.query(ReportExecutionLog).all()
    }
    assert remaining == {"long"}
