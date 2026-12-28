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
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from marshmallow import ValidationError

from superset.commands.report.export import (
    ExportReportSchedulesCommand,
    report_schedule_to_dict,
)
from superset.reports.schemas import ImportV1ReportScheduleSchema
from superset.subjects.types import SubjectType


def make_schedule(**overrides: Any) -> Any:
    chart_uuid = uuid.uuid4()
    schedule = SimpleNamespace(
        id=1,
        name="Daily sales",
        type="Report",
        description="desc",
        context_markdown=None,
        email_subject=None,
        active=True,
        crontab="0 9 * * *",
        timezone="UTC",
        report_format="PNG",
        sql=None,
        validator_type=None,
        validator_config_json="{}",
        log_retention=90,
        grace_period=14400,
        working_timeout=3600,
        force_screenshot=False,
        custom_width=None,
        custom_height=None,
        include_cta=True,
        creation_method="alerts_reports",
        extra={},
        retry_on_failure=False,
        retry_max_attempts=3,
        send_failed_reports=False,
        retry_notify_owners=True,
        retry_notify_recipients=False,
        chart=SimpleNamespace(uuid=chart_uuid),
        dashboard=None,
        database=None,
        recipients=[
            SimpleNamespace(
                type="Webhook",
                recipient_config_json='{"target": "https://example.com/hook"}',
            )
        ],
        editors=[
            SimpleNamespace(
                type=SubjectType.USER,
                user=SimpleNamespace(username="alice"),
                role=None,
                group=None,
            ),
            SimpleNamespace(
                type=SubjectType.ROLE,
                user=None,
                role=SimpleNamespace(name="Alpha"),
                group=None,
            ),
        ],
        run_as=SimpleNamespace(username="alice"),
        run_as_type="fixed_user",
        run_alert_query_as=None,
        run_alert_query_as_type=None,
    )
    for key, value in overrides.items():
        setattr(schedule, key, value)
    return schedule


def test_report_schedule_to_dict_references_by_uuid_and_name() -> None:
    schedule = make_schedule()
    payload = report_schedule_to_dict(schedule)
    assert payload["chart_uuid"] == str(schedule.chart.uuid)
    assert payload["dashboard_uuid"] is None
    assert payload["recipients"] == [
        {
            "type": "Webhook",
            "recipient_config_json": {"target": "https://example.com/hook"},
        }
    ]
    assert payload["editors"] == [
        {"type": "user", "name": "alice"},
        {"type": "role", "name": "Alpha"},
    ]
    assert payload["run_as"] == "alice"
    assert payload["version"] == "1.0.0"


def test_export_file_name_distinguishes_type_and_slug_collisions() -> None:
    report = make_schedule(name="Daily sales", type="Report")
    alert = make_schedule(name="Daily sales", type="Alert")
    slug_collision = make_schedule(name="daily-sales", type="Report")
    names = {
        ExportReportSchedulesCommand._file_name(model)
        for model in (report, alert, slug_collision)
    }
    assert len(names) == 3
    assert all(name.startswith("reports/") for name in names)


def test_import_schema_accepts_exported_payload() -> None:
    payload = report_schedule_to_dict(make_schedule())
    ImportV1ReportScheduleSchema().load(payload)


def test_import_schema_rejects_unknown_recipient_type() -> None:
    payload = report_schedule_to_dict(make_schedule())
    payload["recipients"] = [{"type": "CarrierPigeon", "recipient_config_json": {}}]
    with pytest.raises(ValidationError):
        ImportV1ReportScheduleSchema().load(payload)
