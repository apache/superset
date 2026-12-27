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

from typing import Any, cast
from unittest.mock import MagicMock

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.exc import IntegrityError

from superset.commands.report.create import CreateReportScheduleCommand
from superset.commands.report.exceptions import (
    DatabaseNotFoundValidationError,
    ReportScheduleAlertRequiredDatabaseValidationError,
    ReportScheduleCreateFailedError,
    ReportScheduleInvalidError,
)
from superset.reports.models import ReportScheduleType
from superset.utils import json


def _make_dashboard(position: dict[str, Any]) -> MagicMock:
    dashboard = MagicMock()
    dashboard.position_json = json.dumps(position)
    return dashboard


def test_validate_report_extra_null_extra() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {"extra": None}

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 0


def test_validate_report_extra_null_dashboard() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {"extra": {"dashboard": {}}, "dashboard": None}

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 0


def test_validate_report_extra_empty_active_tabs() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"activeTabs": []}},
        "dashboard": _make_dashboard({"TAB-1": {}, "TAB-2": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 0


def test_validate_report_extra_valid_tabs() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"activeTabs": ["TAB-1"]}},
        "dashboard": _make_dashboard({"TAB-1": {}, "TAB-2": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 0


def test_validate_report_extra_invalid_tabs() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"activeTabs": ["TAB-999"]}},
        "dashboard": _make_dashboard({"TAB-1": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert exceptions[0].field_name == "extra"


def test_validate_report_extra_anchor_json_valid() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"anchor": '["TAB-1"]'}},
        "dashboard": _make_dashboard({"TAB-1": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 0


def test_validate_report_extra_anchor_invalid_ids() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"anchor": '["TAB-999"]'}},
        "dashboard": _make_dashboard({"TAB-1": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert exceptions[0].field_name == "extra"


def test_validate_report_extra_anchor_string_valid() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"anchor": "TAB-1"}},
        "dashboard": _make_dashboard({"TAB-1": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 0


def test_validate_report_extra_anchor_string_invalid() -> None:
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"anchor": "TAB-999"}},
        "dashboard": _make_dashboard({"TAB-1": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert exceptions[0].field_name == "extra"


def test_validate_report_extra_anchor_non_string_type() -> None:
    # extra.dashboard.anchor is an untyped user-supplied value, so a non-string
    # JSON scalar (here an int) reaching json.loads must surface a
    # ValidationError rather than letting a raw TypeError escape.
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"anchor": 42}},
        "dashboard": _make_dashboard({"TAB-1": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert exceptions[0].field_name == "extra"


def test_validate_report_extra_anchor_non_string_unhashable_type() -> None:
    # extra.dashboard.anchor is an untyped user-supplied value. A non-empty
    # list (or dict) makes json.loads raise TypeError; the except body must not
    # then hash the raw value (dict membership / set.add) and leak a fresh,
    # uncaught TypeError. It must surface a ValidationError like every other
    # malformed-anchor case.
    command = CreateReportScheduleCommand({})
    command._properties = {
        "extra": {"dashboard": {"anchor": [1, 2]}},
        "dashboard": _make_dashboard({"TAB-1": {}}),
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert exceptions[0].field_name == "extra"


def test_validate_report_extra_malformed_position_json() -> None:
    # A dashboard whose position_json is not valid JSON must surface a
    # ValidationError rather than letting a raw JSONDecodeError escape.
    command = CreateReportScheduleCommand({})
    dashboard = MagicMock()
    dashboard.position_json = "{not valid json"
    command._properties = {
        "extra": {"dashboard": {"activeTabs": ["TAB-1"]}},
        "dashboard": dashboard,
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert exceptions[0].field_name == "extra"


@pytest.mark.parametrize("position_json", ["[]", '"TAB-1"', "1", '["TAB-1"]'])
def test_validate_report_extra_non_object_position_json(position_json: str) -> None:
    # Valid JSON of the wrong shape must surface a ValidationError rather than
    # an AttributeError from looking up tab ids on a non-dict.
    command = CreateReportScheduleCommand({})
    dashboard = MagicMock()
    dashboard.position_json = position_json
    command._properties = {
        "extra": {"dashboard": {"activeTabs": ["TAB-1"], "anchor": "TAB-1"}},
        "dashboard": dashboard,
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert exceptions[0].field_name == "extra"
    assert "position_json" in str(exceptions[0].messages)


def test_validate_report_extra_null_position_json_is_an_empty_layout() -> None:
    command = CreateReportScheduleCommand({})
    dashboard = MagicMock()
    dashboard.position_json = "null"
    command._properties = {
        "extra": {"dashboard": {"activeTabs": ["TAB-1"]}},
        "dashboard": dashboard,
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert "Invalid tab ids" in str(exceptions[0].messages)


@pytest.mark.parametrize(
    "json_metadata",
    ["[]", "1", '{"native_filter_configuration": {"id": "x"}}'],
)
def test_validate_report_extra_non_object_json_metadata(json_metadata: str) -> None:
    command = CreateReportScheduleCommand({})
    dashboard = MagicMock()
    dashboard.position_json = json.dumps({"TAB-1": {}})
    dashboard.json_metadata = json_metadata
    command._properties = {
        "extra": {
            "dashboard": {
                "nativeFilters": [
                    {
                        "nativeFilterId": "NATIVE_FILTER-1",
                        "filterType": "filter_select",
                        "columnName": "col",
                        "filterValues": [],
                    }
                ]
            }
        },
        "dashboard": dashboard,
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert "dashboard metadata" in str(exceptions[0].messages)


def test_validate_report_extra_skips_non_string_filter_ids() -> None:
    # A native_filter_configuration entry with an unhashable id (list/dict)
    # must be skipped rather than raising TypeError while building the set.
    command = CreateReportScheduleCommand({})
    dashboard = MagicMock()
    dashboard.position_json = json.dumps({"TAB-1": {}})
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {"id": ["NATIVE_FILTER-1"]},
                {"id": {"nested": "x"}},
                {"id": "NATIVE_FILTER-2"},
            ]
        }
    )
    command._properties = {
        "extra": {
            "dashboard": {
                "nativeFilters": [
                    {
                        "nativeFilterId": "NATIVE_FILTER-1",
                        "filterType": "filter_select",
                        "columnName": "col",
                        "filterValues": [],
                    },
                    {
                        "nativeFilterId": "NATIVE_FILTER-2",
                        "filterType": "filter_select",
                        "columnName": "col",
                        "filterValues": [],
                    },
                ]
            }
        },
        "dashboard": dashboard,
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert "NATIVE_FILTER-1" in str(exceptions[0].messages)
    assert "does not exist" in str(exceptions[0].messages)


def test_validate_report_extra_malformed_json_metadata() -> None:
    # A dashboard whose json_metadata is not valid JSON must surface a
    # ValidationError while validating native filters rather than letting a
    # raw JSONDecodeError escape.
    command = CreateReportScheduleCommand({})
    dashboard = MagicMock()
    dashboard.position_json = json.dumps({"TAB-1": {}})
    dashboard.json_metadata = "{not valid json"
    command._properties = {
        "extra": {
            "dashboard": {
                "nativeFilters": [
                    {
                        "nativeFilterId": "NATIVE_FILTER-1",
                        "filterType": "filter_select",
                        "columnName": "col",
                        "filterValues": [],
                    }
                ]
            }
        },
        "dashboard": dashboard,
    }

    exceptions: list[ValidationError] = []
    command._validate_report_extra(exceptions)

    assert len(exceptions) == 1
    assert exceptions[0].field_name == "extra"


# ---------------------------------------------------------------------------
# Phase 1 gap closure: validate() — alert + database combos
# ---------------------------------------------------------------------------


def _stub_validate_deps(mocker: MockerFixture) -> None:
    """Stub out all DAO and base-class calls inside validate() so the test
    can exercise a single validation branch in isolation."""
    mocker.patch.object(CreateReportScheduleCommand, "_populate_recipients")
    mocker.patch.object(CreateReportScheduleCommand, "validate_report_frequency")
    mocker.patch.object(CreateReportScheduleCommand, "validate_chart_dashboard")
    mocker.patch.object(CreateReportScheduleCommand, "_validate_report_extra")
    mocker.patch(
        "superset.commands.report.create.ReportScheduleDAO"
        ".validate_unique_creation_method",
        return_value=True,
    )
    mocker.patch("superset.commands.report.create.populate_subjects")
    mocker.patch.object(CreateReportScheduleCommand, "_validate_executors")


def test_validate_alert_missing_database_key(mocker: MockerFixture) -> None:
    """Alert type without a 'database' key raises the required-database error."""
    _stub_validate_deps(mocker)

    command = CreateReportScheduleCommand({})
    command._properties = {
        "type": ReportScheduleType.ALERT,
        "name": "Test Alert",
        "crontab": "* * * * *",
        "creation_method": "alerts_reports",
    }

    with pytest.raises(ReportScheduleInvalidError) as exc:
        command.validate()

    assert any(
        isinstance(e, ReportScheduleAlertRequiredDatabaseValidationError)
        for e in exc.value._exceptions
    )


def test_validate_alert_nonexistent_database(mocker: MockerFixture) -> None:
    """Alert type with a database ID that doesn't exist raises not-found."""
    _stub_validate_deps(mocker)
    mocker.patch(
        "superset.commands.report.create.DatabaseDAO.find_by_id",
        return_value=None,
    )

    command = CreateReportScheduleCommand({})
    command._properties = {
        "type": ReportScheduleType.ALERT,
        "name": "Test Alert",
        "crontab": "* * * * *",
        "creation_method": "alerts_reports",
        "database": 999,
    }

    with pytest.raises(ReportScheduleInvalidError) as exc:
        command.validate()

    assert any(
        isinstance(e, DatabaseNotFoundValidationError) for e in exc.value._exceptions
    )


@pytest.mark.parametrize(
    "recipient_config,report_format,field",
    [
        ({"target": "removed"}, "PDF", "recipients"),
        ({"target": "removed"}, "CSV", "report_format"),
    ],
)
def test_validate_checks_sftp_recipients(
    mocker: MockerFixture,
    recipient_config: dict[str, Any],
    report_format: str,
    field: str,
) -> None:
    _stub_validate_deps(mocker)
    command = CreateReportScheduleCommand(
        {
            "type": ReportScheduleType.REPORT,
            "name": "Test Report",
            "crontab": "* * * * *",
            "creation_method": "alerts_reports",
            "dashboard": 1,
            "report_format": report_format,
            "recipients": [{"type": "SFTP", "recipient_config_json": recipient_config}],
        }
    )
    with pytest.raises(ReportScheduleInvalidError) as exc:
        command.validate()
    assert field in exc.value.normalized_messages()


def test_run_translates_concurrent_duplicate_name_to_validation_error(
    mocker: MockerFixture,
) -> None:
    """A duplicate name/type that hits the database unique constraint at flush
    time becomes the same name validation error as the old pre-check."""
    command = CreateReportScheduleCommand({})
    command._properties = {
        "type": ReportScheduleType.ALERT,
        "name": "dup",
        "crontab": "0 9 * * *",
    }
    mocker.patch.object(
        command, "_validated_properties", return_value=command._properties
    )
    mocker.patch(
        "superset.commands.report.create.ReportScheduleDAO.create",
    )
    mocker.patch(
        "superset.commands.report.create.db.session.flush",
        side_effect=IntegrityError("stmt", {}, Exception("duplicate name")),
    )
    recheck = mocker.patch(
        "superset.commands.report.create.ReportScheduleDAO.validate_update_uniqueness",
        return_value=False,
    )
    rollback = mocker.patch("superset.db.session.rollback")
    calls = mocker.Mock()
    calls.attach_mock(rollback, "rollback")
    calls.attach_mock(recheck, "recheck")

    # Run through the @transaction wrapper: the API only maps
    # ReportScheduleInvalidError to a 422, so the error must leave run() as one.
    with pytest.raises(ReportScheduleInvalidError) as exc:
        command.run()

    errors = cast(dict[str, list[Any]], exc.value.normalized_messages())
    assert [str(message) for message in errors["name"]] == [
        'An alert named "dup" already exists'
    ]
    # The failed session is rolled back before it is queried again.
    assert calls.mock_calls[:2] == [
        mocker.call.rollback(),
        mocker.call.recheck("dup", ReportScheduleType.ALERT),
    ]


def test_run_reraises_integrity_error_that_is_not_a_duplicate_name(
    mocker: MockerFixture,
) -> None:
    """A constraint failure unrelated to name/type must not be reported as a
    duplicate name."""
    command = CreateReportScheduleCommand({})
    command._properties = {
        "type": ReportScheduleType.ALERT,
        "name": "unique",
        "crontab": "0 9 * * *",
    }
    mocker.patch.object(
        command, "_validated_properties", return_value=command._properties
    )
    mocker.patch("superset.commands.report.create.ReportScheduleDAO.create")
    mocker.patch(
        "superset.commands.report.create.db.session.flush",
        side_effect=IntegrityError("stmt", {}, Exception("other constraint")),
    )
    mocker.patch(
        "superset.commands.report.create.ReportScheduleDAO.validate_update_uniqueness",
        return_value=True,
    )
    mocker.patch("superset.db.session.rollback")

    with pytest.raises(ReportScheduleCreateFailedError):
        command.run()
