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

from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import current_app
from marshmallow import ValidationError
from paramiko import RSAKey
from pytest_mock import MockerFixture

from superset.utils import json

HOST_KEY = RSAKey.generate(2048)


@pytest.fixture(autouse=True)
def sftp_servers(app_context: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        current_app.config,
        "ALERT_REPORTS_SFTP_SERVERS",
        [
            {
                "key": "finance",
                "label": "Finance drop",
                "host": "sftp.example.com",
                "username": "superset",
                "password": "s3cret-password",
                "host_key": f"{HOST_KEY.get_name()} {HOST_KEY.get_base64()}",
                "base_path": "/incoming",
            }
        ],
    )


@pytest.mark.parametrize(
    "folder,expected",
    [
        ("", ""),
        (" daily/sales ", "daily/sales"),
        ("/daily//sales/", "daily/sales"),
        ("./daily/./sales", "daily/sales"),
        ("تقارير/المبيعات", "تقارير/المبيعات"),
        ("a..b/..c", "a..b/..c"),
    ],
)
def test_normalize_folder(folder: str, expected: str) -> None:
    from superset.integrations.sftp.validation import normalize_folder

    assert normalize_folder(folder) == expected


@pytest.mark.parametrize(
    "folder",
    ["..", "../etc", "daily/../../etc", "daily\\sales", "a\nb", "a\x00b", "\ud800", 1],
)
def test_normalize_folder_invalid(folder: Any) -> None:
    from superset.integrations.sftp.validation import (
        normalize_folder,
        SftpRecipientValidationError,
    )

    with pytest.raises(SftpRecipientValidationError):
        normalize_folder(folder)


@pytest.mark.parametrize("report_format", ["CSV", "XLSX", "PDF", "PNG"])
def test_validate_sftp_recipient(report_format: str) -> None:
    from superset.integrations.sftp.validation import validate_sftp_recipient

    config = {"target": "finance", "path": "/daily/"}
    for recipient_config in (config, json.dumps(config)):
        server, folder = validate_sftp_recipient(
            recipient_config, "Report", report_format
        )
        assert (server.key, folder) == ("finance", "daily")


@pytest.mark.parametrize(
    "recipient_config,schedule_type,report_format,field",
    [
        ({"target": "finance"}, "Alert", "CSV", "type"),
        ({"target": "finance"}, "Report", "TEXT", "report_format"),
        ({"target": "finance"}, "Report", "NONE", "report_format"),
        ({"target": "removed"}, "Report", "CSV", "recipients"),
        ({"target": ""}, "Report", "CSV", "recipients"),
        ({"target": ["finance"]}, "Report", "CSV", "recipients"),
        ({}, "Report", "CSV", "recipients"),
        (None, "Report", "CSV", "recipients"),
        ("not json", "Report", "CSV", "recipients"),
        ({"target": "finance", "path": "../etc"}, "Report", "CSV", "recipients"),
    ],
)
def test_validate_sftp_recipient_invalid(
    recipient_config: Any, schedule_type: str, report_format: str, field: str
) -> None:
    from superset.integrations.sftp.validation import (
        SftpRecipientValidationError,
        validate_sftp_recipient,
    )

    with pytest.raises(SftpRecipientValidationError) as excinfo:
        validate_sftp_recipient(recipient_config, schedule_type, report_format)
    assert excinfo.value.field == field


def test_validate_sftp_recipient_invalid_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from superset.integrations.sftp.validation import (
        SftpRecipientValidationError,
        validate_sftp_recipient,
    )

    monkeypatch.setitem(current_app.config, "ALERT_REPORTS_SFTP_SERVERS", [{}])
    with pytest.raises(SftpRecipientValidationError, match="configuration"):
        validate_sftp_recipient({"target": "finance"}, "Report", "CSV")


def test_recipient_schema_accepts_path() -> None:
    from superset.reports.schemas import ReportRecipientSchema

    recipient = {
        "type": "SFTP",
        "recipient_config_json": {"target": "finance", "path": "daily"},
    }
    assert ReportRecipientSchema().load(recipient) == recipient


def _validate(properties: dict[str, Any]) -> list[ValidationError]:
    from superset.commands.report.create import CreateReportScheduleCommand

    exceptions: list[ValidationError] = []
    CreateReportScheduleCommand(
        {"type": "Report", "report_format": "CSV", **properties}
    ).validate_sftp_recipients(exceptions)
    return exceptions


def _recipient(target: str = "finance") -> dict[str, Any]:
    return {"type": "SFTP", "recipient_config_json": {"target": target}}


def test_command_accepts_one_server() -> None:
    email = {"type": "Email", "recipient_config_json": {"target": "a@example.com"}}
    assert _validate({"recipients": [email, _recipient()]}) == []
    assert _validate({"recipients": [email], "report_format": "TEXT"}) == []
    assert _validate({}) == []


def test_command_rejects_several_servers() -> None:
    exceptions = _validate({"recipients": [_recipient(), _recipient()]})
    assert [ex.normalized_messages() for ex in exceptions] == [
        {"recipients": ["A report can only use one SFTP server"]}
    ]


@pytest.mark.parametrize(
    "properties,expected",
    [
        ({"report_format": "CSV", "chart": 1}, []),
        ({"report_format": "PDF", "dashboard": 1}, []),
        ({"report_format": "CSV", "dashboard": 1}, ["report_format"]),
        ({"report_format": "XLSX", "chart": None, "dashboard": 1}, ["report_format"]),
    ],
)
def test_command_needs_a_chart_for_tabular_formats(
    properties: dict[str, Any], expected: list[str]
) -> None:
    from superset.commands.report.create import CreateReportScheduleCommand

    exceptions: list[ValidationError] = []
    CreateReportScheduleCommand(
        {"type": "Report", "recipients": [_recipient()], **properties}
    ).validate_sftp_content(exceptions)
    assert [ex.field_name for ex in exceptions] == expected


def test_command_reports_the_field_to_correct() -> None:
    exceptions = _validate({"recipients": [_recipient()], "report_format": "TEXT"})
    assert list(exceptions[0].normalized_messages()) == ["report_format"]


@pytest.mark.parametrize(
    "properties,changed",
    [
        ({"active": False}, False),
        ({"name": "Renamed"}, False),
        ({"recipients": [_recipient("removed")]}, False),
        (
            {
                "recipients": [
                    {
                        "type": "SFTP",
                        "recipient_config_json": {"target": "removed", "path": ""},
                    }
                ]
            },
            False,
        ),
        ({"recipients": [_recipient()]}, True),
        ({"report_format": "PDF"}, True),
    ],
)
def test_update_with_a_removed_server(
    mocker: MockerFixture, properties: dict[str, Any], changed: bool
) -> None:
    from superset.commands.report.update import UpdateReportScheduleCommand

    command = UpdateReportScheduleCommand(1, properties)
    command._model = mocker.MagicMock(
        type="Report",
        report_format="CSV",
        active=True,
        recipients=[
            MagicMock(type="SFTP", recipient_config_json='{"target": "removed"}')
        ],
    )
    assert command._delivery_changed() is changed
