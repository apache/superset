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
"""Export alert/report schedules as YAML."""

import hashlib
import logging
from collections.abc import Callable, Iterator
from typing import Any

import yaml

from superset.commands.export.models import ExportModelsCommand
from superset.commands.report.exceptions import ReportScheduleNotFoundError
from superset.daos.report import ReportScheduleDAO
from superset.reports.models import ReportSchedule
from superset.subjects.types import SubjectType
from superset.utils import json
from superset.utils.dict_import_export import EXPORT_VERSION
from superset.utils.file import get_filename

logger = logging.getLogger(__name__)


def _parse_json_dict(value: str | None) -> dict[str, Any]:
    """Parse a stored JSON object, keeping the export usable if it is corrupt."""
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        logger.warning("Unable to decode JSON field during report export: %s", value)
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _editor_ref(subject: Any) -> dict[str, str] | None:
    """Reference an editor subject by principal type and name.

    Subject ids are local to an environment, so the portable identity is the
    username / role name / group name. Import resolves what it can and skips
    the rest.
    """
    if subject.type == SubjectType.USER and subject.user:
        return {"type": "user", "name": subject.user.username}
    if subject.type == SubjectType.ROLE and subject.role:
        return {"type": "role", "name": subject.role.name}
    if subject.type == SubjectType.GROUP and subject.group:
        return {"type": "group", "name": subject.group.name}
    return None


def report_schedule_to_dict(model: ReportSchedule) -> dict[str, Any]:
    """Serialize a schedule for YAML export.

    Schedules have no UUID column; their portable identity is the
    ``(name, type)`` unique constraint. Referenced charts, dashboards and
    databases are referenced by UUID, recipients are carried verbatim, and
    the executor users are referenced by username.
    """
    return {
        "name": model.name,
        "type": model.type,
        "description": model.description,
        "context_markdown": model.context_markdown,
        "email_subject": model.email_subject,
        "active": bool(model.active),
        "crontab": model.crontab,
        "timezone": model.timezone,
        "report_format": model.report_format,
        "sql": model.sql,
        "validator_type": model.validator_type,
        "validator_config_json": _parse_json_dict(model.validator_config_json),
        "log_retention": model.log_retention,
        "grace_period": model.grace_period,
        "working_timeout": model.working_timeout,
        "force_screenshot": bool(model.force_screenshot),
        "custom_width": model.custom_width,
        "custom_height": model.custom_height,
        "include_cta": model.include_cta,
        "creation_method": model.creation_method,
        "extra": model.extra or {},
        "retry_on_failure": bool(model.retry_on_failure),
        "retry_max_attempts": model.retry_max_attempts,
        "send_failed_reports": bool(model.send_failed_reports),
        "retry_notify_owners": bool(model.retry_notify_owners),
        "retry_notify_recipients": bool(model.retry_notify_recipients),
        "chart_uuid": str(model.chart.uuid) if model.chart else None,
        "dashboard_uuid": str(model.dashboard.uuid) if model.dashboard else None,
        "database_uuid": str(model.database.uuid) if model.database else None,
        "recipients": [
            {
                "type": recipient.type,
                "recipient_config_json": _parse_json_dict(
                    recipient.recipient_config_json
                ),
            }
            for recipient in model.recipients
        ],
        "editors": [ref for subject in model.editors if (ref := _editor_ref(subject))],
        "run_as": model.run_as.username if model.run_as else None,
        "run_as_type": model.run_as_type,
        "run_alert_query_as": (
            model.run_alert_query_as.username if model.run_alert_query_as else None
        ),
        "run_alert_query_as_type": model.run_alert_query_as_type,
        "version": EXPORT_VERSION,
    }


class ExportReportSchedulesCommand(ExportModelsCommand):
    """Export alert/report schedules."""

    dao = ReportScheduleDAO
    not_found = ReportScheduleNotFoundError

    @staticmethod
    def _file_name(model: ReportSchedule) -> str:
        slug = get_filename(model.name, model.id, skip_id=True)
        # (name, type) is the identity, and distinct names can slugify to the
        # same string; the type plus a short identity hash keep every file in
        # the bundle distinct instead of silently dropping one as a duplicate.
        digest = hashlib.sha1(
            f"{model.type}\0{model.name}".encode(), usedforsecurity=False
        ).hexdigest()[:8]
        return f"reports/{slug}_{str(model.type).lower()}_{digest}.yaml"

    @staticmethod
    def _file_content(model: ReportSchedule) -> str:
        return yaml.safe_dump(report_schedule_to_dict(model), sort_keys=False)

    @staticmethod
    def _export(
        model: ReportSchedule,
        export_related: bool = True,
        seen: set[str] | None = None,
    ) -> Iterator[tuple[str, Callable[[], str]]]:
        yield (
            ExportReportSchedulesCommand._file_name(model),
            lambda: ExportReportSchedulesCommand._file_content(model),
        )
