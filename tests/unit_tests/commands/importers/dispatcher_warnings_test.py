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
"""The import dispatchers copy skipped-field warnings from the versioned command."""

from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.commands.exceptions import CommandInvalidError


def test_dispatcher_copies_warnings(mocker: MockerFixture) -> None:
    from superset.commands.dashboard.importers import dispatcher

    versioned = MagicMock()
    versioned.return_value.warnings = ["databases/db.yaml: cluster"]
    mocker.patch.object(dispatcher, "command_versions", [versioned])

    command = dispatcher.ImportDashboardsCommand(
        {"metadata.yaml": ""}, overwrite=True, ignore_unknown_fields=True
    )
    assert command.warnings == []
    command.run()

    versioned.assert_called_once_with(
        {"metadata.yaml": ""}, overwrite=True, ignore_unknown_fields=True
    )
    assert command.warnings == ["databases/db.yaml: cluster"]
    # a copy, so later changes to the versioned command's list don't leak in
    assert command.warnings is not versioned.return_value.warnings


def test_dispatcher_keeps_no_warnings_on_failure(mocker: MockerFixture) -> None:
    from superset.commands.chart.importers import dispatcher

    versioned = MagicMock()
    versioned.return_value.warnings = ["databases/db.yaml: cluster"]
    versioned.return_value.run.side_effect = CommandInvalidError("invalid")
    mocker.patch.object(dispatcher, "command_versions", [versioned])

    command = dispatcher.ImportChartsCommand({}, ignore_unknown_fields=True)
    with pytest.raises(CommandInvalidError):
        command.run()
    assert command.warnings == []
