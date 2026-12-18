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
"""
A CommandException already classified as a 4xx (e.g. ForbiddenError wrapped
as ImportAssetError, status=403) must not be re-logged at ERROR level by the
dispatcher, since that unconditionally pages Sentry even though the HTTP
response sent back to the client is already a clean 403.
"""

from unittest.mock import patch

import pytest

from superset.commands.dashboard.importers.dispatcher import ImportDashboardsCommand
from superset.commands.exceptions import CommandException


class _FakeVersionCommand:
    def __init__(self, status: int) -> None:
        self.status = status
        self.warnings: list[str] = []

    def run(self) -> None:
        exc = CommandException("boom")
        exc.status = self.status
        raise exc


@pytest.mark.parametrize(
    "status,expected_level", [(403, "warning"), (500, "exception")]
)
def test_dispatcher_logs_by_status(status: int, expected_level: str) -> None:
    command = ImportDashboardsCommand(contents={})
    with (
        patch(
            "superset.commands.dashboard.importers.dispatcher.command_versions",
            [lambda *args, **kwargs: _FakeVersionCommand(status)],
        ),
        patch("superset.commands.dashboard.importers.dispatcher.logger") as mock_logger,
    ):
        with pytest.raises(CommandException):
            command.run()
        getattr(mock_logger, expected_level).assert_called_once()
        other_level = "exception" if expected_level == "warning" else "warning"
        getattr(mock_logger, other_level).assert_not_called()
