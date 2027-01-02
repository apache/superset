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
"""Import alert/report schedules from exported YAML."""

import logging
from typing import Any

from marshmallow import Schema, ValidationError

from superset import db, is_feature_enabled, security_manager
from superset.commands.importers.v1 import ImportModelsCommand
from superset.commands.report.create import CreateReportScheduleCommand
from superset.commands.report.exceptions import ReportScheduleImportError
from superset.commands.report.update import UpdateReportScheduleCommand
from superset.daos.report import ReportScheduleDAO
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.reports.models import ReportSchedule, ReportScheduleType
from superset.reports.schemas import ImportV1ReportScheduleSchema
from superset.subjects.models import Subject
from superset.subjects.types import SubjectType
from superset.subjects.utils import get_user_subject
from superset.tasks.types import ExecutorType
from superset.utils.core import get_user

logger = logging.getLogger(__name__)


def _resolve_uuid(model_cls: Any, uuid: Any, kind: str) -> Any:
    """Resolve a referenced asset by UUID or raise a clear import error."""
    if not uuid:
        return None
    model = db.session.query(model_cls).filter_by(uuid=str(uuid)).first()
    if model is None:
        raise ReportScheduleImportError(
            f"Referenced {kind} with UUID {uuid} does not exist; "
            f"import the {kind} first or include it in the bundle"
        )
    return model


def _resolve_editor_subjects(refs: list[dict[str, Any]] | None) -> list[int]:
    """Resolve exported editor references to subject ids, skipping misses."""
    subject_ids: list[int] = []
    for ref in refs or []:
        ref_type, name = ref.get("type"), ref.get("name")
        if not name:
            continue
        query = db.session.query(Subject)
        if ref_type == "user":
            subject = (
                query.join(Subject.user)
                .filter(
                    Subject.type == SubjectType.USER,
                    security_manager.user_model.username == name,
                )
                .first()
            )
        elif ref_type == "role":
            subject = (
                query.join(Subject.role)
                .filter(
                    Subject.type == SubjectType.ROLE,
                    security_manager.role_model.name == name,
                )
                .first()
            )
        elif ref_type == "group":
            subject = (
                query.join(Subject.group)
                .filter(
                    Subject.type == SubjectType.GROUP,
                    security_manager.group_model.name == name,
                )
                .first()
            )
        else:
            continue
        if subject and subject.id not in subject_ids:
            subject_ids.append(subject.id)
    return subject_ids


def _executor_payload(
    config: dict[str, Any], field: str, *, is_alert_query: bool = False
) -> tuple[dict[str, Any], bool]:
    """Build the executor fields for one Run As slot.

    Returns ``(payload_fields, drop_to_unresolved)``. A username that
    resolves to an active user is preserved only when the importer may set
    that executor (an admin, or the user themselves -- the same rule the
    create/update commands enforce). Otherwise the executor is dropped to
    ``fixed_user`` with no user: the schedule stays inactive after import
    and cannot silently execute as the importer, as another user named by
    the bundle, or as the deployment's legacy executor. An admin can then
    assign an executor explicitly. A legacy (unset) content executor is
    preserved for admins only, for the same reason; an unset alert-query
    executor inherits the content executor and is preserved as-is.
    """
    username = config.get(field)
    executor_type = config.get(f"{field}_type")
    user = security_manager.find_user(username) if username else None
    importer = get_user()
    if user is not None and user.is_active:
        if security_manager.is_admin() or (
            importer is not None and importer.id == user.id
        ):
            return {field: user.id, f"{field}_type": ExecutorType.FIXED_USER}, False
        return {}, True
    if username or executor_type == ExecutorType.FIXED_USER:
        # Named (or formerly fixed) executor cannot be resolved here.
        return {}, True
    if is_alert_query:
        return {field: None, f"{field}_type": None}, False
    if security_manager.is_admin():
        return {field: None, f"{field}_type": None}, False
    return {}, True


def _build_payload(
    config: dict[str, Any],
    editors: list[int],
    references: dict[str, Any],
    is_alert: bool,
) -> tuple[dict[str, Any], list[str]]:
    """Translate an exported config into a create/update command payload."""
    chart = references.get("chart")
    dashboard = references.get("dashboard")
    database = references.get("database")
    payload: dict[str, Any] = {
        "name": config["name"],
        "type": config["type"],
        "description": config.get("description"),
        "context_markdown": config.get("context_markdown"),
        "email_subject": config.get("email_subject"),
        # Imported schedules never start sending on their own.
        "active": False,
        "crontab": config["crontab"],
        "timezone": config.get("timezone") or "UTC",
        "report_format": config.get("report_format"),
        "sql": config.get("sql"),
        "validator_type": config.get("validator_type"),
        "validator_config_json": config.get("validator_config_json") or {},
        "log_retention": config.get("log_retention"),
        "grace_period": config.get("grace_period"),
        "working_timeout": config.get("working_timeout"),
        "force_screenshot": bool(config.get("force_screenshot")),
        "custom_width": config.get("custom_width"),
        "custom_height": config.get("custom_height"),
        "include_cta": config.get("include_cta"),
        "creation_method": config.get("creation_method"),
        "extra": config.get("extra") or {},
        "chart": chart.id if chart else None,
        "dashboard": dashboard.id if dashboard else None,
        "database": database.id if database else None,
        "recipients": [
            {
                "type": recipient["type"],
                "recipient_config_json": recipient.get("recipient_config_json") or {},
            }
            for recipient in config.get("recipients") or []
        ],
        "editors": editors,
    }
    # Optional numeric fields left unset in the bundle keep model defaults
    # on create and stored values on overwrite, instead of writing NULL
    # into non-nullable columns.
    for field in (
        "log_retention",
        "grace_period",
        "working_timeout",
        "report_format",
    ):
        if payload[field] is None:
            del payload[field]
    if is_feature_enabled("ALERT_REPORTS_RETRY"):
        for field in (
            "retry_on_failure",
            "retry_max_attempts",
            "send_failed_reports",
            "retry_notify_owners",
            "retry_notify_recipients",
        ):
            if config.get(field) is not None:
                payload[field] = config[field]

    drop_executors: list[str] = []
    if is_feature_enabled("ALERT_REPORT_DYNAMIC_EXECUTOR"):
        fields, drop = _executor_payload(config, "run_as")
        payload.update(fields)
        if drop:
            drop_executors.append("run_as")
        if is_alert:
            fields, drop = _executor_payload(
                config, "run_alert_query_as", is_alert_query=True
            )
            payload.update(fields)
            if drop:
                drop_executors.append("run_alert_query_as")
    return payload, drop_executors


def import_report_schedule(
    config: dict[str, Any], overwrite: bool = False
) -> ReportSchedule:
    """Import a single alert/report schedule from a config dictionary.

    Identity is the ``(name, type)`` unique constraint. The schedule is
    created or overwritten through the regular create/update commands, so
    every save-time validation applies to imports exactly as it does to
    the API: alert SQL checks, recipient policy, frequency limits, target
    access and Run As restrictions. Imported schedules always land
    inactive, whatever the bundle says, so promoting a bundle between
    environments never starts sending notifications by surprise; an
    editor activates the schedule explicitly after checking it.
    """
    user = get_user()
    if user is not None and not security_manager.can_access(
        "can_write", "ReportSchedule"
    ):
        raise ReportScheduleImportError(
            "User doesn't have permission to import report schedules"
        )

    existing = (
        db.session.query(ReportSchedule)
        .filter_by(name=config["name"], type=config["type"])
        .first()
    )
    if existing and not overwrite:
        raise ReportScheduleImportError(
            f'A {str(config["type"]).lower()} named "{config["name"]}" '
            "already exists and `overwrite=true` was not passed"
        )

    is_alert = config["type"] == ReportScheduleType.ALERT
    if not is_alert and config.get("database_uuid"):
        raise ReportScheduleImportError("Database reference is not allowed on a report")
    chart = _resolve_uuid(Slice, config.get("chart_uuid"), "chart")
    dashboard = _resolve_uuid(Dashboard, config.get("dashboard_uuid"), "dashboard")
    database = _resolve_uuid(Database, config.get("database_uuid"), "database")

    editors = _resolve_editor_subjects(config.get("editors"))
    if not existing and user is not None:
        # Mirror the other importers: the importer can maintain what they
        # just created, even if none of the exported editors resolved.
        importer_subject = get_user_subject(user.id)
        if importer_subject and importer_subject.id not in editors:
            editors.append(importer_subject.id)

    payload, drop_executors = _build_payload(
        config,
        editors,
        {"chart": chart, "dashboard": dashboard, "database": database},
        is_alert,
    )

    # preserve_recipients: an import is a portability operation, not a
    # new chart/dashboard subscription, so the exported recipients are
    # kept exactly as exported rather than silently remapped onto the
    # importer's email. They still go through the recipient schema,
    # teams and recipient-policy validation, and the schedule lands
    # inactive, so nothing is sent until an editor reviews the
    # recipients and activates it.
    if existing:
        schedule = UpdateReportScheduleCommand(
            existing.id, payload, preserve_recipients=True
        ).run()
    else:
        schedule = CreateReportScheduleCommand(payload, preserve_recipients=True).run()

    if drop_executors:
        # The create/update commands default or preserve an executor when
        # the fields are omitted; replace that with the unresolved
        # fixed-user state described in _executor_payload.
        for field in drop_executors:
            setattr(schedule, field, None)
            setattr(schedule, f"{field}_type", ExecutorType.FIXED_USER)
        db.session.flush()
    return schedule


def duplicate_report_schedule_errors(
    configs: dict[str, Any],
) -> list[ValidationError]:
    """Validation errors for report files sharing one ``(name, type)``.

    Shared by the dedicated report importer and the assets importer so a
    bundle carrying two files for the same schedule is refused before
    any writes, in either file order, instead of the second file
    silently overwriting the first under ``overwrite=true``.
    """
    exceptions: list[ValidationError] = []
    seen: set[tuple[Any, Any]] = set()
    for file_name, config in configs.items():
        if not file_name.startswith("reports/"):
            continue
        identity = (config.get("name"), config.get("type"))
        if identity in seen:
            exceptions.append(
                ValidationError(
                    {
                        file_name: (
                            f"Duplicate {str(identity[1]).lower()} named "
                            f'"{identity[0]}" in the import bundle'
                        )
                    }
                )
            )
        seen.add(identity)
    return exceptions


class ImportReportSchedulesCommand(ImportModelsCommand):
    """Import alert/report schedules."""

    dao = ReportScheduleDAO
    model_name = "report_schedule"
    prefix = "reports/"
    schemas: dict[str, Schema] = {
        "reports/": ImportV1ReportScheduleSchema(),
    }
    import_error = ReportScheduleImportError

    @classmethod
    def _get_uuids(cls) -> set[str]:
        # Schedules have no UUID; identity is (name, type).
        return set()

    def _prevent_overwrite_existing_model(
        self, exceptions: list[ValidationError], configs: dict[str, Any]
    ) -> None:
        exceptions.extend(duplicate_report_schedule_errors(configs))
        for file_name, config in configs.items():
            if not file_name.startswith(self.prefix):
                continue
            identity = (config.get("name"), config.get("type"))
            if self.overwrite:
                continue
            existing = (
                db.session.query(ReportSchedule.id)
                .filter_by(name=identity[0], type=identity[1])
                .first()
            )
            if existing:
                exceptions.append(
                    ValidationError(
                        {
                            file_name: (
                                f"{str(identity[1]).title()} already exists "
                                "and `overwrite=true` was not passed"
                            )
                        }
                    )
                )

    @staticmethod
    def _import(
        configs: dict[str, Any],
        overwrite: bool = False,
        contents: dict[str, Any] | None = None,
    ) -> None:
        for file_name, config in configs.items():
            if file_name.startswith("reports/"):
                import_report_schedule(config, overwrite=overwrite)
