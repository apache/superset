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
from datetime import timedelta

import pytest
from sqlalchemy.orm.session import Session

from superset.commands.report.log_prune import AsyncPruneReportScheduleLogCommand
from superset.reports.models import (
    ReportExecutionLog,
    ReportSchedule,
    ReportScheduleType,
    ReportState,
)
from superset.utils.dates import naive_utcnow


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
