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
"""Unit tests for UpdateReportScheduleCommand.validate()."""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import Mock, patch

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.exc import IntegrityError, PendingRollbackError

from superset.commands.report.exceptions import (
    ReportScheduleForbiddenError,
    ReportScheduleInvalidError,
    ReportScheduleUpdateFailedError,
)
from superset.commands.report.update import UpdateReportScheduleCommand
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.reports.models import (
    ReportCreationMethod,
    ReportDataFormat,
    ReportScheduleType,
    ReportState,
)
from superset.utils import json

_REAL_VALIDATE_EXECUTORS = UpdateReportScheduleCommand._validate_executors


def _make_model(
    mocker: MockerFixture,
    *,
    model_type: ReportScheduleType | str,
    database_id: int | None,
    creation_method: ReportCreationMethod = ReportCreationMethod.ALERTS_REPORTS,
) -> Mock:
    model = mocker.Mock()
    model.type = model_type
    model.database_id = database_id
    model.creation_method = creation_method
    model.name = "test_schedule"
    model.crontab = "0 9 * * *"
    model.last_state = "noop"
    model.editors = []
    model.recipients = []
    model.chart_id = None
    model.dashboard_id = None
    model.extra_json = None
    model.report_format = "PNG"
    model.run_as = None
    model.run_as_type = None
    model.run_alert_query_as = None
    model.run_alert_query_as_type = None
    model.retry_on_failure = False
    model.send_failed_reports = False
    return model


def _setup_mocks(mocker: MockerFixture, model: Mock) -> None:
    mocker.patch(
        "superset.commands.report.update.ReportScheduleDAO.find_by_id",
        return_value=model,
    )
    mocker.patch(
        "superset.commands.report.update.security_manager.raise_for_editorship",
    )
    mocker.patch(
        "superset.commands.report.update.DatabaseDAO.find_by_id",
        return_value=mocker.Mock(),
    )
    mocker.patch.object(
        UpdateReportScheduleCommand,
        "validate_chart_dashboard",
    )
    mocker.patch.object(
        UpdateReportScheduleCommand,
        "validate_report_frequency",
    )
    # Alert-query validation has dedicated coverage in base_test.py; these
    # tests focus on database-presence handling, so stub it out here.
    mocker.patch.object(
        UpdateReportScheduleCommand,
        "validate_alert_query",
    )
    mocker.patch.object(UpdateReportScheduleCommand, "_validate_executors")
    mocker.patch(
        "superset.commands.report.update.compute_subjects",
    )


def _get_validation_messages(
    exc_info: pytest.ExceptionInfo[ReportScheduleInvalidError],
) -> dict[str, str]:
    """Extract field→first message string from ReportScheduleInvalidError."""
    raw = exc_info.value.normalized_messages()
    result = {}
    for field, msgs in raw.items():
        if isinstance(msgs, list):
            result[field] = str(msgs[0])
        else:
            result[field] = str(msgs)
    return result


# --- Report type: database must NOT be set ---


def test_report_with_database_in_payload_rejected(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"database": 5})
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "database" in messages
    assert "not allowed" in messages["database"].lower()


def test_report_with_database_none_in_payload_accepted(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"database": None})
    cmd.validate()  # should not raise


def test_report_no_database_in_payload_model_has_db_rejected(
    mocker: MockerFixture,
) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=5)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={})
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "database" in messages
    assert "not allowed" in messages["database"].lower()


def test_report_no_database_anywhere_accepted(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={})
    cmd.validate()  # should not raise


# --- Alert type: database MUST be set ---


def test_alert_with_database_in_payload_accepted(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=None)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"database": 5})
    cmd.validate()  # should not raise


def test_alert_with_database_none_in_payload_rejected(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"database": None})
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "database" in messages
    assert "required" in messages["database"].lower()


def test_alert_no_database_in_payload_model_has_db_accepted(
    mocker: MockerFixture,
) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={})
    cmd.validate()  # should not raise


@pytest.mark.parametrize("feature_enabled", [False, True])
@pytest.mark.parametrize(
    ("payload", "should_validate"),
    [
        ({"name": "renamed", "sql": "SELECT 1", "database": 5}, False),
        ({"sql": "SELECT 2", "database": 5}, True),
        ({"sql": "SELECT 1", "database": 6}, True),
    ],
)
def test_alert_query_validation_requires_a_condition_change(
    mocker: MockerFixture,
    feature_enabled: bool,
    payload: dict[str, Any],
    should_validate: bool,
) -> None:
    """Resubmitted SQL and database do not recheck the editor's data access."""
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    model.sql = "SELECT 1"
    model.database = mocker.Mock()
    _setup_mocks(mocker, model)
    mocker.patch(
        "superset.commands.report.update.is_feature_enabled",
        return_value=feature_enabled,
    )

    UpdateReportScheduleCommand(model_id=1, data=payload).validate()

    validate_query = cast(Mock, UpdateReportScheduleCommand.validate_alert_query)
    if should_validate:
        validate_query.assert_called_once()
    else:
        validate_query.assert_not_called()


def test_alert_no_database_anywhere_rejected(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=None)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={})
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "database" in messages
    assert "required" in messages["database"].lower()


# --- Type transitions ---


def test_alert_to_report_without_clearing_db_rejected(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(
        model_id=1, data={"type": ReportScheduleType.REPORT}
    )
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "database" in messages
    assert "not allowed" in messages["database"].lower()


def test_alert_to_report_with_db_cleared_accepted(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(
        model_id=1,
        data={"type": ReportScheduleType.REPORT, "database": None},
    )
    cmd.validate()  # should not raise


def test_report_to_alert_without_db_rejected(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(
        model_id=1, data={"type": ReportScheduleType.ALERT}
    )
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "database" in messages
    assert "required" in messages["database"].lower()


def test_report_with_nonexistent_database_returns_not_allowed(
    mocker: MockerFixture,
) -> None:
    """Report + nonexistent DB must return 'not allowed', not 'does not exist'."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)
    mocker.patch(
        "superset.commands.report.update.DatabaseDAO.find_by_id",
        return_value=None,
    )

    cmd = UpdateReportScheduleCommand(model_id=1, data={"database": 99999})
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "database" in messages
    assert "not allowed" in messages["database"].lower()
    assert "does not exist" not in messages["database"].lower()


def test_report_to_alert_with_db_accepted(mocker: MockerFixture) -> None:
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(
        model_id=1,
        data={"type": ReportScheduleType.ALERT, "database": 5},
    )
    cmd.validate()  # should not raise


# --- Recipient enforcement for chart/dashboard reports ---

_PATCH_GET_USER_EMAIL = "superset.commands.report.update.get_user_email"
_PATCH_IS_ADMIN = "superset.commands.report.update.security_manager.is_admin"


def test_chart_report_update_recipient_overridden_with_owner_email(
    mocker: MockerFixture,
) -> None:
    """Updating recipients on a chart report always locks them to the owner's email."""
    model = _make_model(
        mocker,
        model_type=ReportScheduleType.REPORT,
        database_id=None,
        creation_method=ReportCreationMethod.CHARTS,
    )
    _setup_mocks(mocker, model)
    mocker.patch(_PATCH_IS_ADMIN, return_value=False)

    data = {
        "recipients": [
            {
                "type": "Email",
                "recipient_config_json": {"target": "other@example.com"},
            }
        ]
    }
    cmd = UpdateReportScheduleCommand(model_id=1, data=data)
    with patch(_PATCH_GET_USER_EMAIL, return_value="owner@example.com"):
        _, properties = cmd._validated_model_and_properties()

    recipients = properties["recipients"]
    assert len(recipients) == 1
    assert recipients[0]["recipient_config_json"]["target"] == "owner@example.com"


def test_dashboard_report_update_recipient_overridden_with_owner_email(
    mocker: MockerFixture,
) -> None:
    """Updating recipients on a dashboard report locks them to the owner's email."""
    model = _make_model(
        mocker,
        model_type=ReportScheduleType.REPORT,
        database_id=None,
        creation_method=ReportCreationMethod.DASHBOARDS,
    )
    _setup_mocks(mocker, model)
    mocker.patch(_PATCH_IS_ADMIN, return_value=False)

    data = {
        "recipients": [
            {
                "type": "Email",
                "recipient_config_json": {"target": "other@example.com"},
            }
        ]
    }
    cmd = UpdateReportScheduleCommand(model_id=1, data=data)
    with patch(_PATCH_GET_USER_EMAIL, return_value="owner@example.com"):
        _, properties = cmd._validated_model_and_properties()

    recipients = properties["recipients"]
    assert len(recipients) == 1
    assert recipients[0]["recipient_config_json"]["target"] == "owner@example.com"


@pytest.mark.parametrize(
    "creation_method",
    [ReportCreationMethod.CHARTS, ReportCreationMethod.DASHBOARDS],
)
def test_chart_dashboard_report_update_recipients_kept_for_admin(
    mocker: MockerFixture,
    creation_method: ReportCreationMethod,
) -> None:
    """Admins editing a chart/dashboard report keep the recipients they set."""
    model = _make_model(
        mocker,
        model_type=ReportScheduleType.REPORT,
        database_id=None,
        creation_method=creation_method,
    )
    _setup_mocks(mocker, model)
    mocker.patch(_PATCH_IS_ADMIN, return_value=True)

    recipients = [
        {
            "type": "Email",
            "recipient_config_json": {"target": "owner@example.com"},
        },
        {
            "type": "Email",
            "recipient_config_json": {"target": "team@example.com"},
        },
    ]
    cmd = UpdateReportScheduleCommand(model_id=1, data={"recipients": recipients})
    with patch(_PATCH_GET_USER_EMAIL, return_value="admin@example.com"):
        _, properties = cmd._validated_model_and_properties()

    assert properties["recipients"] == recipients


def test_alerts_reports_update_recipient_not_overridden(
    mocker: MockerFixture,
) -> None:
    """Recipients on admin-created alerts/reports are not modified on update."""
    model = _make_model(
        mocker,
        model_type=ReportScheduleType.REPORT,
        database_id=None,
        creation_method=ReportCreationMethod.ALERTS_REPORTS,
    )
    _setup_mocks(mocker, model)

    original_recipient = {
        "type": "Email",
        "recipient_config_json": {"target": "team@example.com"},
    }
    cmd = UpdateReportScheduleCommand(
        model_id=1, data={"recipients": [original_recipient]}
    )
    with patch(_PATCH_GET_USER_EMAIL, return_value="owner@example.com"):
        _, properties = cmd._validated_model_and_properties()

    assert (
        properties["recipients"][0]["recipient_config_json"]["target"]
        == "team@example.com"
    )


def test_chart_report_update_no_recipients_in_payload_unchanged(
    mocker: MockerFixture,
) -> None:
    """If recipients are not in the update payload, nothing is changed."""
    model = _make_model(
        mocker,
        model_type=ReportScheduleType.REPORT,
        database_id=None,
        creation_method=ReportCreationMethod.CHARTS,
    )
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"name": "new name"})
    with patch(_PATCH_GET_USER_EMAIL, return_value="owner@example.com"):
        _, properties = cmd._validated_model_and_properties()

    assert "recipients" not in properties


def test_chart_report_update_no_user_email_raises(mocker: MockerFixture) -> None:
    """Update fails with a validation error when the user has no email address."""
    model = _make_model(
        mocker,
        model_type=ReportScheduleType.REPORT,
        database_id=None,
        creation_method=ReportCreationMethod.CHARTS,
    )
    _setup_mocks(mocker, model)
    mocker.patch(_PATCH_IS_ADMIN, return_value=False)

    cmd = UpdateReportScheduleCommand(
        model_id=1,
        data={
            "recipients": [
                {"type": "Email", "recipient_config_json": {"target": "x@y.com"}}
            ]
        },
    )
    with patch(_PATCH_GET_USER_EMAIL, return_value=None):
        with pytest.raises(ReportScheduleInvalidError) as exc_info:
            cmd.validate()

    messages = _get_validation_messages(exc_info)
    assert "recipients" in messages


# --- Deactivation state reset ---


def test_deactivation_resets_working_state_to_noop(mocker: MockerFixture) -> None:
    """Deactivating a report in WORKING state should reset last_state to NOOP."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.last_state = ReportState.WORKING
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": False})
    _, properties = cmd._validated_model_and_properties()
    assert properties["last_state"] == ReportState.NOOP


def test_deactivation_from_non_working_does_not_reset(mocker: MockerFixture) -> None:
    """Deactivating a report NOT in WORKING state should not touch last_state."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.last_state = ReportState.SUCCESS
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": False})
    _, properties = cmd._validated_model_and_properties()
    assert "last_state" not in properties


# --- Editorship check ---


def test_editorship_check_raises_forbidden(mocker: MockerFixture) -> None:
    """Non-editor should get ReportScheduleForbiddenError."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)
    mocker.patch(
        "superset.commands.report.update.security_manager.raise_for_editorship",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="Forbidden",
                error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    )

    cmd = UpdateReportScheduleCommand(model_id=1, data={})
    with pytest.raises(ReportScheduleForbiddenError):
        cmd.validate()


# --- Dashboard extra (activeTabs) validation on update ---


def test_update_rejects_invalid_active_tab_ids(mocker: MockerFixture) -> None:
    """On PUT, activeTabs must be validated against the model's dashboard layout.

    The dashboard is not in the payload, so validation must fall back to the
    existing model's dashboard; tab ids absent from position_json are rejected.
    """
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.dashboard.position_json = '{"TAB-valid": {}}'
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(
        model_id=1,
        data={"extra": {"dashboard": {"activeTabs": ["TAB-missing"]}}},
    )
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "extra" in messages
    assert "invalid tab ids" in messages["extra"].lower()


def test_update_accepts_valid_active_tab_ids(mocker: MockerFixture) -> None:
    """A tab id present in the model dashboard's position_json passes validation."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.dashboard.position_json = '{"TAB-valid": {}}'
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(
        model_id=1,
        data={"extra": {"dashboard": {"activeTabs": ["TAB-valid"]}}},
    )
    cmd.validate()  # should not raise


# --- Database not found for alert ---


def test_alert_with_nonexistent_database_rejected(mocker: MockerFixture) -> None:
    """Alert with a database ID that doesn't exist should fail validation."""
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=None)
    _setup_mocks(mocker, model)
    mocker.patch(
        "superset.commands.report.update.DatabaseDAO.find_by_id",
        return_value=None,
    )

    cmd = UpdateReportScheduleCommand(model_id=1, data={"database": 99999})
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "database" in messages
    assert "does not exist" in messages["database"].lower()


# --- Retry config validation on update ---


_PATCH_RETRY_FLAG = "superset.commands.report.update.is_feature_enabled"


def test_update_accepts_retry_on_alert(mocker: MockerFixture) -> None:
    """Alerts opt into the same bounded retry configuration as reports."""
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    _setup_mocks(mocker, model)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"retry_on_failure": True})
    _, properties = cmd._validated_model_and_properties()
    assert properties["retry_on_failure"] is True


def test_update_rejects_send_failed_without_retry(mocker: MockerFixture) -> None:
    """send_failed_reports=True requires retry_on_failure=True."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"send_failed_reports": True})
    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "send_failed_reports" in messages


def test_update_accepts_retry_on_report(mocker: MockerFixture) -> None:
    """Enabling retries on a report schedule is accepted."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    _setup_mocks(mocker, model)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)

    cmd = UpdateReportScheduleCommand(
        model_id=1, data={"retry_on_failure": True, "retry_max_attempts": 5}
    )
    cmd.validate()  # should not raise


def test_run_translates_concurrent_duplicate_name_to_validation_error(
    mocker: MockerFixture,
) -> None:
    """A duplicate name/type that hits the database unique constraint at flush
    time becomes the same name validation error as the old pre-check."""
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    command = UpdateReportScheduleCommand(model_id=1, data={"name": "dup"})
    command._model = model
    mocker.patch.object(
        command,
        "_validated_model_and_properties",
        return_value=(model, command._properties),
    )
    mocker.patch("superset.commands.report.update.ReportScheduleDAO.update")
    flushed = False

    def failing_flush() -> None:
        nonlocal flushed
        flushed = True
        raise IntegrityError("stmt", {}, Exception("duplicate name"))

    def model_type() -> ReportScheduleType:
        # A failed flush expires the model; touching it afterwards raises.
        if flushed:
            raise PendingRollbackError("expired after failed flush")
        return ReportScheduleType.ALERT

    type(model).type = mocker.PropertyMock(side_effect=model_type)
    mocker.patch(
        "superset.commands.report.update.db.session.flush", side_effect=failing_flush
    )
    recheck = mocker.patch(
        "superset.commands.report.update.ReportScheduleDAO.validate_update_uniqueness",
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
        mocker.call.recheck("dup", ReportScheduleType.ALERT, expect_id=1),
    ]


def test_run_reraises_integrity_error_that_is_not_a_duplicate_name(
    mocker: MockerFixture,
) -> None:
    """A constraint failure unrelated to name/type must not be reported as a
    duplicate name."""
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    command = UpdateReportScheduleCommand(model_id=1, data={"name": "unique"})
    command._model = model
    mocker.patch.object(
        command,
        "_validated_model_and_properties",
        return_value=(model, command._properties),
    )
    mocker.patch("superset.commands.report.update.ReportScheduleDAO.update")
    mocker.patch(
        "superset.commands.report.update.db.session.flush",
        side_effect=IntegrityError("stmt", {}, Exception("other constraint")),
    )
    mocker.patch(
        "superset.commands.report.update.ReportScheduleDAO.validate_update_uniqueness",
        return_value=True,
    )
    mocker.patch("superset.db.session.rollback")

    with pytest.raises(ReportScheduleUpdateFailedError):
        command.run()


# --- Re-enabling a report whose referenced filter/tab was deleted ---


def _stale_extra_model(mocker: MockerFixture, *, active: bool) -> Mock:
    """A deactivated report whose stored extra points at a deleted filter."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.active = active
    model.dashboard.position_json = '{"TAB-live": {}}'
    model.dashboard.json_metadata = (
        '{"native_filter_configuration": [{"id": "NATIVE_FILTER-live"}]}'
    )
    model.extra = {
        "dashboard": {
            "nativeFilters": [
                {
                    "nativeFilterId": "NATIVE_FILTER-deleted",
                    "columnName": "state",
                    "filterType": "filter_select",
                    "filterValues": ["TX"],
                }
            ]
        }
    }
    return model


def test_reenable_rejected_when_stored_filter_was_deleted(
    mocker: MockerFixture,
) -> None:
    """Switching a report back on must validate the extra already stored on it.

    The Alerts & Reports list toggle PUTs ``{"active": true}`` and nothing
    else, so validation has to fall back to the model's own extra or a report
    referencing a deleted filter is re-enabled and then silently delivers the
    unfiltered dashboard.
    """
    model = _stale_extra_model(mocker, active=False)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "extra" in messages
    assert "NATIVE_FILTER-deleted" in messages["extra"]


def _deleted_anchor_model(mocker: MockerFixture) -> Mock:
    """A deactivated report whose stored anchor points at a deleted tab."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.active = False
    model.dashboard.position_json = '{"TAB-live": {}}'
    model.extra = {"dashboard": {"anchor": "TAB-deleted"}}
    return model


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_rejected_when_stored_anchor_tab_was_deleted(
    mocker: MockerFixture,
) -> None:
    model = _deleted_anchor_model(mocker)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "extra" in messages
    assert "invalid tab ids" in messages["extra"].lower()


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": False},
)
def test_reenable_accepted_for_deleted_tab_while_tabs_flag_is_off(
    mocker: MockerFixture,
) -> None:
    """A stale tab id must not block the toggle when tabs are never applied.

    ``get_dashboard_urls`` ignores ``anchor``/``activeTabs`` while
    ``ALERT_REPORT_TABS`` is off, and the modal shows no tab picker, so
    refusing the re-enable would strand a report the user cannot repair.
    """
    model = _deleted_anchor_model(mocker)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    cmd.validate()


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_accepted_when_only_an_ignored_active_tab_was_deleted(
    mocker: MockerFixture,
) -> None:
    """A report saved before this check must still switch back on.

    Under a JSON-list anchor the per-tab permalinks carry no ``activeTabs``,
    so a deleted id there changes nothing about what is delivered. Such a
    report saved fine under the old rules and delivered fine; re-validating
    the stored extra on re-enable must not start refusing it.
    """
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.active = False
    model.dashboard.position_json = '{"TAB-live": {}, "TAB-other": {}}'
    model.extra = {
        "dashboard": {
            "anchor": json.dumps(["TAB-live", "TAB-other"]),
            "activeTabs": ["TAB-live", "TAB-deleted"],
        }
    }
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    cmd.validate()


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_still_rejected_when_a_used_anchor_tab_was_deleted(
    mocker: MockerFixture,
) -> None:
    """The anchor ids that branch does apply are still enforced on re-enable."""
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.active = False
    model.dashboard.position_json = '{"TAB-live": {}}'
    model.extra = {"dashboard": {"anchor": json.dumps(["TAB-live", "TAB-deleted"])}}
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    assert "TAB-deleted" in _get_validation_messages(exc_info)["extra"]


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_with_an_empty_dashboard_layout(
    mocker: MockerFixture,
) -> None:
    """A null layout reads as an empty one, so a filter-only report still toggles on.

    This is the reported case: the toggle re-checks the stored extra, and a
    dashboard whose ``position_json`` is ``null`` must not stand in the way of
    re-enabling a report that only pins filters.
    """
    model = _stale_extra_model(mocker, active=False)
    model.dashboard.position_json = "null"
    model.extra["dashboard"]["nativeFilters"][0]["nativeFilterId"] = (
        "NATIVE_FILTER-live"
    )
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    cmd.validate()


@pytest.mark.parametrize("position_json", ["[]", '"a string"', "3"])
def test_reenable_checks_filters_on_a_non_object_layout(
    mocker: MockerFixture,
    position_json: str,
) -> None:
    """A layout of the wrong shape is neither crashed on nor grounds for refusal.

    Reading tab ids off a list or a scalar used to raise straight out of this
    path, which the toggle turned into a 500. The layout cannot settle which
    tabs exist, and the toggle submits no new layout to correct, so the tab
    ids are left unchecked rather than stranding the report. The stored
    filters are still validated, so this stale one is still caught.
    """
    model = _stale_extra_model(mocker, active=False)
    model.dashboard.position_json = position_json
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    assert "NATIVE_FILTER-deleted" in _get_validation_messages(exc_info)["extra"]


@pytest.mark.parametrize("json_metadata", ["[]", '"a string"'])
def test_reenable_refused_when_metadata_cannot_confirm_the_filter(
    mocker: MockerFixture,
    json_metadata: str,
) -> None:
    """Metadata that cannot confirm the stored filter must not let the toggle pass.

    ``native_filter_configuration`` lives in this column, so metadata of the
    wrong shape leaves the stored filter id unconfirmable. Letting the
    re-enable through is precisely the reported bug: the report switches on
    and then delivers the dashboard unfiltered, recording a success. The
    re-enable is refused rather than silently accepted.
    """
    model = _stale_extra_model(mocker, active=False)
    model.dashboard.json_metadata = json_metadata
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    assert "dashboard metadata" in _get_validation_messages(exc_info)["extra"]


def test_reenable_with_null_metadata_reports_the_missing_filter(
    mocker: MockerFixture,
) -> None:
    """Null metadata reads as an empty filter configuration, not a shape error.

    The stored filter genuinely does not exist on such a dashboard, so the
    re-enable is refused by name rather than over the metadata itself.
    """
    model = _stale_extra_model(mocker, active=False)
    model.dashboard.json_metadata = "null"
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    assert "NATIVE_FILTER-deleted" in _get_validation_messages(exc_info)["extra"]


def test_reenable_with_null_filter_configuration_reports_the_missing_filter(
    mocker: MockerFixture,
) -> None:
    """``native_filter_configuration: null`` reads as no filters, not a shape
    error, so the stored filter is refused by name."""
    model = _stale_extra_model(mocker, active=False)
    model.dashboard.json_metadata = '{"native_filter_configuration": null}'
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    assert "NATIVE_FILTER-deleted" in _get_validation_messages(exc_info)["extra"]


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_survives_non_object_filter_configuration_entries(
    mocker: MockerFixture,
) -> None:
    """A non-object entry in native_filter_configuration must not 500 either."""
    model = _stale_extra_model(mocker, active=False)
    model.dashboard.json_metadata = (
        '{"native_filter_configuration": ["not-an-object", 7, null]}'
    )
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        cmd.validate()
    messages = _get_validation_messages(exc_info)
    assert "does not exist on the dashboard" in messages["extra"]


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_accepted_for_attachment_free_alert(
    mocker: MockerFixture,
) -> None:
    """An alert that sends no attachment never applies its stored ids.

    It links to the plain dashboard, so a deleted filter or tab cannot change
    what it delivers and must not block switching it back on.
    """
    model = _stale_extra_model(mocker, active=False)
    model.type = ReportScheduleType.ALERT
    # An alert requires a database; without one it would fail validation for
    # an unrelated reason and prove nothing about the stored extra.
    model.database_id = 5
    model.report_format = ReportDataFormat.NONE
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    cmd.validate()


def test_reenable_accepted_when_stored_references_are_live(
    mocker: MockerFixture,
) -> None:
    """A clean report still toggles back on."""
    model = _stale_extra_model(mocker, active=False)
    model.extra["dashboard"]["nativeFilters"][0]["nativeFilterId"] = (
        "NATIVE_FILTER-live"
    )
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    cmd.validate()  # should not raise


def test_metadata_edit_not_blocked_by_a_stale_stored_filter(
    mocker: MockerFixture,
) -> None:
    """Only the re-enable transition consults the stored extra.

    An unrelated edit (here, a rename) on an already-deactivated report must
    stay possible, otherwise a report with a stale filter becomes uneditable
    and the user cannot fix it.
    """
    model = _stale_extra_model(mocker, active=False)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"name": "renamed"})

    cmd.validate()  # should not raise


def test_deactivating_not_blocked_by_a_stale_stored_filter(
    mocker: MockerFixture,
) -> None:
    """Switching a report off is always allowed."""
    model = _stale_extra_model(mocker, active=True)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": False})

    cmd.validate()  # should not raise


def test_submitted_extra_still_wins_over_the_stored_one(
    mocker: MockerFixture,
) -> None:
    """Re-enabling while fixing the filter in the same PUT must succeed."""
    model = _stale_extra_model(mocker, active=False)
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(
        model_id=1,
        data={
            "active": True,
            "extra": {
                "dashboard": {
                    "nativeFilters": [
                        {
                            "nativeFilterId": "NATIVE_FILTER-live",
                            "columnName": "state",
                            "filterType": "filter_select",
                            "filterValues": ["TX"],
                        }
                    ]
                }
            },
        },
    )

    cmd.validate()  # should not raise


def test_reenable_of_a_filter_only_report_on_a_list_layout(
    mocker: MockerFixture,
) -> None:
    """A layout of the wrong shape must not strand a report that only pins filters.

    Delivery reads such a layout as "cannot tell" and keeps sending, so a
    report on a dashboard whose ``position_json`` is ``[]`` goes on delivering
    for as long as it is on. Refusing the toggle over the same layout would
    let it be switched off and never switched back on.
    """
    model = _stale_extra_model(mocker, active=False)
    model.dashboard.position_json = "[]"
    model.extra["dashboard"]["nativeFilters"][0]["nativeFilterId"] = (
        "NATIVE_FILTER-live"
    )
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    cmd.validate()


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_not_blocked_by_active_tabs_on_the_plain_dashboard_url(
    mocker: MockerFixture,
) -> None:
    """Stored ``activeTabs`` are never applied when the plain URL is delivered.

    With no anchor, no url params and no filters, ``get_dashboard_urls`` links
    to the dashboard itself, so a deleted id in ``activeTabs`` changes nothing
    about what is sent and must not keep the report switched off.
    """
    model = _make_model(mocker, model_type=ReportScheduleType.REPORT, database_id=None)
    model.active = False
    model.dashboard.position_json = '{"TAB-live": {}}'
    model.extra = {"dashboard": {"activeTabs": ["TAB-deleted"]}}
    _setup_mocks(mocker, model)

    cmd = UpdateReportScheduleCommand(model_id=1, data={"active": True})

    cmd.validate()


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_while_switching_to_a_chart_ignores_the_old_dashboard(
    mocker: MockerFixture,
) -> None:
    """A report moved to a chart no longer applies its stored dashboard ids.

    The PUT sends no ``extra``, so ``dashboard`` falls back to the model's old
    one; re-checking its stored tabs would refuse an edit that has already
    stopped referring to them.
    """
    model = _deleted_anchor_model(mocker)
    _setup_mocks(mocker, model)
    chart = mocker.Mock()
    chart.id = 7

    cmd = UpdateReportScheduleCommand(
        model_id=1, data={"active": True, "chart": chart.id}
    )
    cmd._properties["chart"] = chart

    cmd.validate()


@patch.dict(
    "superset.extensions.feature_flag_manager._feature_flags",
    {"ALERT_REPORT_TABS": True},
)
def test_reenable_ignores_the_old_dashboard_of_a_report_already_on_a_chart(
    mocker: MockerFixture,
) -> None:
    """The list toggle sends only ``active``, so the chart comes from the model."""
    model = _deleted_anchor_model(mocker)
    model.chart_id = 7
    _setup_mocks(mocker, model)
    UpdateReportScheduleCommand(model_id=1, data={"active": True}).validate()


# --- Content and condition edits under ALERT_REPORTS_EXECUTORS ---


def _executor_user(user_id: int, username: str) -> Mock:
    user = Mock()
    user.id = user_id
    user.username = username
    user.is_active = True
    return user


def _setup_configured_executor(
    mocker: MockerFixture,
    app: Any,
    model: Mock,
    executors: list[Any],
    current_user: Mock,
    users: list[Mock],
) -> None:
    """Run the real executor checks with the dynamic executor flag off."""
    _setup_mocks(mocker, model)
    mocker.patch.object(
        UpdateReportScheduleCommand,
        "_validate_executors",
        _REAL_VALIDATE_EXECUTORS,
    )
    mocker.patch.object(UpdateReportScheduleCommand, "validate_executor_target_access")
    mocker.patch.object(UpdateReportScheduleCommand, "_validate_attachment_executor")
    mocker.patch.dict(app.config, {"ALERT_REPORTS_EXECUTORS": executors})
    mocker.patch(
        "superset.commands.report.update.is_feature_enabled", return_value=False
    )
    mocker.patch(
        "superset.commands.report.update.security_manager.is_admin",
        return_value=False,
    )
    by_name = {user.username: user for user in users}
    mocker.patch(
        "superset.commands.report.base.security_manager.find_user",
        side_effect=by_name.get,
    )
    mocker.patch("superset.commands.report.update.get_user", return_value=current_user)
    mocker.patch(
        "superset.commands.report.update.get_user_id", return_value=current_user.id
    )


@pytest.mark.parametrize(
    "data",
    [
        {"sql": "SELECT 2"},
        {"database": 7},
        {"recipients": [{"type": "Email", "recipient_config_json": {"target": "a"}}]},
    ],
)
def test_creator_executor_refuses_edits_by_another_editor(
    mocker: MockerFixture, app: Any, data: dict[str, Any]
) -> None:
    """A co-editor cannot change what a schedule run as its creator does."""
    from superset.tasks.types import ExecutorType

    creator = _executor_user(2, "creator")
    editor = _executor_user(1, "editor")
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    model.sql = "SELECT 1"
    model.created_by = creator
    _setup_configured_executor(
        mocker, app, model, [ExecutorType.CREATOR], editor, [creator, editor]
    )

    with pytest.raises(ReportScheduleInvalidError) as exc_info:
        UpdateReportScheduleCommand(model_id=1, data=data).validate()

    assert "executor" in _get_validation_messages(exc_info)


def test_creator_executor_allows_edits_by_the_creator(
    mocker: MockerFixture, app: Any
) -> None:
    """The user the schedule runs as may still change its condition."""
    from superset.tasks.types import ExecutorType

    creator = _executor_user(2, "creator")
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    model.sql = "SELECT 1"
    model.created_by = creator
    _setup_configured_executor(
        mocker, app, model, [ExecutorType.CREATOR], creator, [creator]
    )

    UpdateReportScheduleCommand(model_id=1, data={"sql": "SELECT 2"}).validate()


def test_creator_executor_allows_metadata_edits_by_another_editor(
    mocker: MockerFixture, app: Any
) -> None:
    """Renaming or pausing does not change what the schedule delivers."""
    from superset.tasks.types import ExecutorType

    creator = _executor_user(2, "creator")
    editor = _executor_user(1, "editor")
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    model.sql = "SELECT 1"
    model.created_by = creator
    _setup_configured_executor(
        mocker, app, model, [ExecutorType.CREATOR], editor, [creator, editor]
    )

    UpdateReportScheduleCommand(
        model_id=1, data={"name": "renamed", "active": False}
    ).validate()


def test_modifier_executor_allows_edits_by_the_saving_user(
    mocker: MockerFixture, app: Any
) -> None:
    """A schedule that runs as whoever saves it runs as the current user."""
    from superset.tasks.types import ExecutorType

    creator = _executor_user(2, "creator")
    editor = _executor_user(1, "editor")
    model = _make_model(mocker, model_type=ReportScheduleType.ALERT, database_id=5)
    model.sql = "SELECT 1"
    model.created_by = creator
    model.changed_by = creator
    _setup_configured_executor(
        mocker, app, model, [ExecutorType.MODIFIER], editor, [creator, editor]
    )

    UpdateReportScheduleCommand(model_id=1, data={"sql": "SELECT 2"}).validate()
