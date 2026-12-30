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

from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.exc import IntegrityError

from superset.commands.report.duplicate import DuplicateReportScheduleCommand
from superset.commands.report.exceptions import ReportScheduleDuplicateFailedError
from superset.reports.models import ReportScheduleType


def _make_duplicate(name: str) -> MagicMock:
    duplicate = MagicMock()
    duplicate.name = name
    # ``ReportSchedule.type`` is a plain string column.
    duplicate.type = ReportScheduleType.ALERT.value
    return duplicate


def _make_command(
    mocker: MockerFixture, duplicates: list[MagicMock]
) -> tuple[DuplicateReportScheduleCommand, MagicMock]:
    command = DuplicateReportScheduleCommand(1)
    mocker.patch.object(command, "_load_model", return_value=MagicMock())
    build = mocker.patch.object(command, "_build_duplicate", side_effect=duplicates)
    mocker.patch("superset.commands.report.duplicate.db.session.add")
    mocker.patch("superset.db.session.rollback")
    mocker.patch("superset.db.session.commit")
    return command, build


def test_run_retries_with_next_name_on_name_conflict(
    mocker: MockerFixture,
) -> None:
    """A concurrent duplicate that took the picked name is retried with the
    next suffix instead of failing the request."""
    first = _make_duplicate("dup (copy)")
    second = _make_duplicate("dup (copy 2)")
    command, build = _make_command(mocker, [first, second])
    flush = mocker.patch(
        "superset.commands.report.duplicate.db.session.flush",
        side_effect=[
            IntegrityError("stmt", {}, Exception("duplicate name")),
            None,
        ],
    )
    # The picked name is taken, so the IntegrityError is a name conflict.
    mocker.patch(
        "superset.commands.report.duplicate.ReportScheduleDAO"
        ".validate_update_uniqueness",
        return_value=False,
    )

    assert command.run() is second
    assert build.call_count == 2
    assert flush.call_count == 2


def test_run_fails_fast_on_non_name_integrity_error(
    mocker: MockerFixture,
) -> None:
    """An IntegrityError unrelated to the (name, type) constraint (for
    example a foreign key to a chart deleted concurrently) cannot be fixed
    by picking another name, so it surfaces immediately instead of being
    retried with every suffix."""
    command, build = _make_command(mocker, [_make_duplicate("dup (copy)")])
    flush = mocker.patch(
        "superset.commands.report.duplicate.db.session.flush",
        side_effect=IntegrityError("stmt", {}, Exception("foreign key")),
    )
    # The picked name is still free, so this was not a name conflict.
    recheck = mocker.patch(
        "superset.commands.report.duplicate.ReportScheduleDAO"
        ".validate_update_uniqueness",
        return_value=True,
    )
    logger = mocker.patch("superset.commands.report.duplicate.logger")

    with pytest.raises(ReportScheduleDuplicateFailedError) as exc:
        command.run()

    assert build.call_count == 1
    assert flush.call_count == 1
    recheck.assert_called_once_with("dup (copy)", ReportScheduleType.ALERT)
    # The original error is logged and chained, not discarded.
    logger.exception.assert_called_once()
    assert isinstance(exc.value.__cause__, IntegrityError)
