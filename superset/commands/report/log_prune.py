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
from datetime import datetime, timedelta

from sqlalchemy.exc import SQLAlchemyError

from superset import db
from superset.commands.base import BaseCommand
from superset.commands.report.exceptions import ReportSchedulePruneLogError
from superset.daos.report import ReportScheduleDAO
from superset.reports.models import ReportSchedule, ReportScheduleType
from superset.utils import json
from superset.utils.dates import naive_utcnow
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)


def _history_rows_needed(report_schedule: ReportSchedule) -> int:
    """
    How many recent log rows an alert still needs for its consecutive-run
    or percent-change check. Returns 0 when no history needs protecting.
    """
    if report_schedule.type != ReportScheduleType.ALERT:
        return 0
    try:
        config = json.loads(report_schedule.validator_config_json or "{}")
    except (TypeError, ValueError):
        return 0
    if not isinstance(config, dict):
        return 0
    consecutive_checks = config.get("consecutive_checks", 1)
    if isinstance(consecutive_checks, bool) or not isinstance(consecutive_checks, int):
        return 0
    if config.get("mode") == "percent_change" or consecutive_checks > 1:
        return consecutive_checks
    return 0


class AsyncPruneReportScheduleLogCommand(BaseCommand):
    """
    Prunes logs from all report schedules
    """

    @transaction()
    def run(self) -> None:
        self.validate()
        prune_errors = []

        for report_schedule in db.session.query(ReportSchedule).all():
            if report_schedule.log_retention is not None:
                try:
                    from_date: datetime = naive_utcnow() - timedelta(
                        days=report_schedule.log_retention
                    )
                except OverflowError:
                    # The cutoff is before year 1, so no log can be that old.
                    continue
                try:
                    protected_ids: list[int] = []
                    needed = _history_rows_needed(report_schedule)
                    if needed:
                        protected_ids = [
                            log.id
                            for log in ReportScheduleDAO.find_recent_alert_results(
                                report_schedule, limit=needed
                            )
                        ]
                    row_count = ReportScheduleDAO.bulk_delete_logs(
                        report_schedule,
                        from_date,
                        protected_ids,
                    )
                    logger.info(
                        "Deleted %s logs for report schedule id: %s",
                        str(row_count),
                        str(report_schedule.id),
                    )
                except SQLAlchemyError as ex:
                    prune_errors.append(str(ex))
        if prune_errors:
            raise ReportSchedulePruneLogError(";".join(prune_errors))

    def validate(self) -> None:
        pass
