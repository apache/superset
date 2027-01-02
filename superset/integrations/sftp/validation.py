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

import unicodedata

from flask_babel import gettext as _

from superset.integrations.sftp.config import (
    get_sftp_servers,
    SftpConfigError,
    SftpServer,
)
from superset.reports.models import ReportDataFormat, ReportScheduleType
from superset.utils import json

FILE_FORMATS = frozenset(
    {
        ReportDataFormat.CSV,
        ReportDataFormat.XLSX,
        ReportDataFormat.PDF,
        ReportDataFormat.PNG,
    }
)


class SftpRecipientValidationError(ValueError):
    def __init__(self, message: str, field: str = "recipients") -> None:
        super().__init__(message)
        self.field = field


def normalize_folder(value: object) -> str:
    if not isinstance(value, str) or any(
        char == "\\" or unicodedata.category(char) in ("Cc", "Cs") for char in value
    ):
        raise SftpRecipientValidationError(
            _("The SFTP folder can't contain backslashes or control characters")
        )
    parts = [part for part in value.strip().split("/") if part not in ("", ".")]
    if ".." in parts:
        raise SftpRecipientValidationError(_("The SFTP folder can't contain .."))
    return "/".join(parts)


def validate_sftp_recipient(
    recipient_config: object,
    schedule_type: str | None,
    report_format: str | None,
) -> tuple[SftpServer, str]:
    try:
        servers = {server.key: server for server in get_sftp_servers()}
    except SftpConfigError:
        raise SftpRecipientValidationError(
            _("Invalid SFTP server configuration")
        ) from None
    if schedule_type != ReportScheduleType.REPORT:
        raise SftpRecipientValidationError(
            _("SFTP delivery is only available for reports"), "type"
        )
    if report_format not in FILE_FORMATS:
        raise SftpRecipientValidationError(
            _("SFTP delivery requires the PNG, PDF, CSV or Excel format"),
            "report_format",
        )
    if isinstance(recipient_config, str):
        try:
            recipient_config = json.loads(recipient_config)
        except json.JSONDecodeError:
            recipient_config = None
    if not isinstance(recipient_config, dict) or not recipient_config.get("target"):
        raise SftpRecipientValidationError(_("An SFTP server is required"))
    server = servers.get(str(recipient_config["target"]))
    if server is None:
        raise SftpRecipientValidationError(_("The SFTP server is not configured"))
    return server, normalize_folder(recipient_config.get("path") or "")
