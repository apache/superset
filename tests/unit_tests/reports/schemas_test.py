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

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture

from superset.reports.schemas import (
    ReportRecipientSchema,
    ReportSchedulePostSchema,
    ReportSchedulePutSchema,
    ReportScheduleSubscribeSchema,
    ValidatorConfigJSONSchema,
)


@pytest.mark.parametrize(
    "schema_class", [ReportSchedulePostSchema, ReportSchedulePutSchema]
)
@pytest.mark.parametrize("field", ["run_as_type", "run_alert_query_as_type"])
def test_per_schedule_executor_accepts_only_specific_user(
    schema_class: type, field: str
) -> None:
    schema = schema_class()
    assert schema.fields[field].deserialize("fixed_user") == "fixed_user"
    assert schema.fields[field].deserialize(None) is None
    for executor_type in (
        "creator",
        "creator_editor",
        "modifier",
        "modifier_editor",
        "editor",
    ):
        with pytest.raises(ValidationError):
            schema.fields[field].deserialize(executor_type)


@pytest.mark.parametrize(
    "schema_cls", [ReportSchedulePostSchema, ReportSchedulePutSchema]
)
@pytest.mark.parametrize("enabled", [True, False])
def test_alert_retry_schema(
    mocker: MockerFixture, schema_cls: type, enabled: bool
) -> None:
    """Both APIs accept alert retry settings only when the feature is enabled."""
    mocker.patch("superset.reports.schemas.is_feature_enabled", return_value=enabled)
    result = schema_cls().load(
        {
            "type": "Alert",
            "name": "Retry alert",
            "crontab": "* * * * *",
            "database": 1,
            "sql": "SELECT 1",
            "validator_type": "not null",
            "retry_on_failure": True,
            "retry_max_attempts": 3,
        }
    )
    if enabled:
        assert result["retry_on_failure"] is True
        assert result["retry_max_attempts"] == 3
    else:
        assert not result.get("retry_on_failure", False)


@pytest.mark.parametrize("consecutive_checks", [1, 100])
def test_validator_config_accepts_consecutive_checks(
    consecutive_checks: int,
) -> None:
    result = ValidatorConfigJSONSchema().load(
        {"op": ">", "threshold": 10, "consecutive_checks": consecutive_checks}
    )

    assert result["consecutive_checks"] == consecutive_checks


def test_validator_config_rejects_fractional_consecutive_checks() -> None:
    with pytest.raises(ValidationError):
        ValidatorConfigJSONSchema().load(
            {"op": ">", "threshold": 10, "consecutive_checks": 2.9}
        )


def test_validator_config_defaults_mode_to_fixed_and_allows_omitted_direction() -> None:
    result = ValidatorConfigJSONSchema().load({"op": ">", "threshold": 10})

    assert result["mode"] == "fixed"
    assert "direction" not in result


@pytest.mark.parametrize("direction", ["increase", "decrease"])
def test_validator_config_accepts_percent_change(
    direction: str,
) -> None:
    result = ValidatorConfigJSONSchema().load(
        {
            "op": ">",
            "threshold": 10,
            "mode": "percent_change",
            "direction": direction,
            "consecutive_checks": 2,
        }
    )

    assert result["mode"] == "percent_change"
    assert result["direction"] == direction
    assert result["consecutive_checks"] == 2


def test_validator_config_rejects_invalid_mode() -> None:
    with pytest.raises(ValidationError):
        ValidatorConfigJSONSchema().load(
            {"op": ">", "threshold": 10, "mode": "invalid"}
        )


def test_validator_config_rejects_invalid_percent_change_direction() -> None:
    with pytest.raises(ValidationError):
        ValidatorConfigJSONSchema().load(
            {
                "op": ">",
                "threshold": 10,
                "mode": "percent_change",
                "direction": "sideways",
            }
        )


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(
            {"op": ">", "threshold": 10, "mode": "percent_change"},
            id="missing",
        ),
        pytest.param(
            {
                "op": ">",
                "threshold": 10,
                "mode": "percent_change",
                "direction": None,
            },
            id="null",
        ),
    ],
)
def test_validator_config_requires_direction_for_percent_change(
    config: dict[str, object],
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        ValidatorConfigJSONSchema().load(config)

    assert "direction" in exc_info.value.messages


@pytest.mark.parametrize("consecutive_checks", [0, 101])
def test_validator_config_rejects_out_of_range_consecutive_checks(
    consecutive_checks: int,
) -> None:
    with pytest.raises(ValidationError):
        ValidatorConfigJSONSchema().load(
            {"op": ">", "threshold": 10, "consecutive_checks": consecutive_checks}
        )


def test_report_post_schema_custom_width_validation(mocker: MockerFixture) -> None:
    """
    Test the custom width validation.
    """
    mocker.patch(
        "flask.current_app.config",
        {
            "ALERT_REPORTS_MIN_CUSTOM_SCREENSHOT_WIDTH": 100,
            "ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH": 200,
        },
    )

    schema = ReportSchedulePostSchema()

    schema.load(
        {
            "type": "Report",
            "name": "A report",
            "description": "My report",
            "active": True,
            "crontab": "* * * * *",
            "timezone": "America/Los_Angeles",
            "custom_width": 100,
        }
    )

    # not required
    schema.load(
        {
            "type": "Report",
            "name": "A report",
            "description": "My report",
            "active": True,
            "crontab": "* * * * *",
            "timezone": "America/Los_Angeles",
        }
    )

    with pytest.raises(ValidationError) as excinfo:
        schema.load(
            {
                "type": "Report",
                "name": "A report",
                "description": "My report",
                "active": True,
                "crontab": "* * * * *",
                "timezone": "America/Los_Angeles",
                "custom_width": 1000,
            }
        )
    assert excinfo.value.messages == {
        "custom_width": ["Screenshot width must be between 100px and 200px"]
    }


def test_report_recipient_schema_email_valid() -> None:
    """Valid email target is accepted by the recipient schema."""
    schema = ReportRecipientSchema()
    result = schema.load(
        {
            "type": "Email",
            "recipient_config_json": {"target": "user@example.com"},
        }
    )
    assert result["recipient_config_json"]["target"] == "user@example.com"


@pytest.mark.parametrize("address", ["me@localmailserver", "me@192.168.6.7"])
def test_report_recipient_schema_email_accepts_dotless_and_ip_hosts(
    address: str,
) -> None:
    """Addresses on a single-label host or an IPv4 host are accepted."""
    schema = ReportRecipientSchema()
    result = schema.load(
        {
            "type": "Email",
            "recipient_config_json": {
                "target": address,
                "ccTarget": address,
                "bccTarget": address,
            },
        }
    )
    assert result["recipient_config_json"] == {
        "target": address,
        "ccTarget": address,
        "bccTarget": address,
    }


@pytest.mark.parametrize(
    "address", ["me@.b", "me@a..b", "me@-mail", "me@mail-", "me@a.-b.com"]
)
def test_report_recipient_schema_email_rejects_malformed_host(address: str) -> None:
    """Hosts with empty or hyphen-edged labels are rejected."""
    schema = ReportRecipientSchema()
    with pytest.raises(ValidationError) as excinfo:
        schema.load(
            {
                "type": "Email",
                "recipient_config_json": {"target": address},
            }
        )
    assert "target" in excinfo.value.messages


def test_report_recipient_schema_email_invalid_target() -> None:
    """Invalid email address in target field raises a validation error."""
    schema = ReportRecipientSchema()
    with pytest.raises(ValidationError) as excinfo:
        schema.load(
            {
                "type": "Email",
                "recipient_config_json": {"target": "not-an-email"},
            }
        )
    assert "target" in excinfo.value.messages


def test_report_recipient_schema_email_invalid_cc() -> None:
    """Invalid address in ccTarget field raises a validation error."""
    schema = ReportRecipientSchema()
    with pytest.raises(ValidationError) as excinfo:
        schema.load(
            {
                "type": "Email",
                "recipient_config_json": {
                    "target": "user@example.com",
                    "ccTarget": "bad-email",
                },
            }
        )
    assert "ccTarget" in excinfo.value.messages


def test_report_recipient_schema_email_invalid_bcc() -> None:
    """Invalid address in bccTarget field raises a validation error."""
    schema = ReportRecipientSchema()
    with pytest.raises(ValidationError) as excinfo:
        schema.load(
            {
                "type": "Email",
                "recipient_config_json": {
                    "target": "user@example.com",
                    "bccTarget": "not-valid",
                },
            }
        )
    assert "bccTarget" in excinfo.value.messages


def test_report_recipient_schema_email_empty_bcc_allowed() -> None:
    """Empty string in bccTarget is accepted (optional field)."""
    schema = ReportRecipientSchema()
    result = schema.load(
        {
            "type": "Email",
            "recipient_config_json": {
                "target": "user@example.com",
                "bccTarget": "",
            },
        }
    )
    assert result["recipient_config_json"]["target"] == "user@example.com"


def test_report_recipient_schema_email_empty_cc_allowed() -> None:
    """Empty string in ccTarget is accepted (optional field)."""
    schema = ReportRecipientSchema()
    result = schema.load(
        {
            "type": "Email",
            "recipient_config_json": {
                "target": "user@example.com",
                "ccTarget": "",
            },
        }
    )
    assert result["recipient_config_json"]["target"] == "user@example.com"


def test_report_recipient_schema_slack_skips_email_validation() -> None:
    """Slack recipients are not validated as email addresses."""
    schema = ReportRecipientSchema()
    result = schema.load(
        {
            "type": "Slack",
            "recipient_config_json": {"target": "#general"},
        }
    )
    assert result["recipient_config_json"]["target"] == "#general"


def test_subscribe_schema_ignores_excluded_fields(mocker: MockerFixture) -> None:
    """Excluded fields sent by the client are silently dropped, not rejected."""
    mocker.patch(
        "flask.current_app.config",
        {
            "ALERT_REPORTS_MIN_CUSTOM_SCREENSHOT_WIDTH": 100,
            "ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH": 2000,
        },
    )
    schema = ReportScheduleSubscribeSchema()
    result = schema.load(
        {
            "type": "Report",
            "name": "My subscription",
            "crontab": "0 9 * * *",
            "timezone": "UTC",
            "chart": 1,
            # These are excluded server-side — should be silently dropped
            "recipients": [
                {"type": "Email", "recipient_config_json": {"target": "x@y.com"}}
            ],
            "creation_method": "alerts_reports",
        }
    )
    assert "recipients" not in result
    assert "creation_method" not in result
    assert "owners" not in result


def test_subscribe_schema_rejects_alert_type(mocker: MockerFixture) -> None:
    """Subscribe endpoint must not allow Alert type — prevents privilege escalation."""
    mocker.patch(
        "flask.current_app.config",
        {
            "ALERT_REPORTS_MIN_CUSTOM_SCREENSHOT_WIDTH": 100,
            "ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH": 2000,
        },
    )
    schema = ReportScheduleSubscribeSchema()
    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {
                "type": "Alert",
                "name": "My alert",
                "crontab": "0 9 * * *",
                "timezone": "UTC",
                "chart": 1,
            }
        )
    assert "type" in exc_info.value.messages


MINIMAL_POST_PAYLOAD = {
    "type": "Report",
    "name": "A report",
    "crontab": "* * * * *",
    "timezone": "America/Los_Angeles",
}


@pytest.mark.parametrize(
    "schema_class,payload_base",
    [
        (ReportSchedulePostSchema, MINIMAL_POST_PAYLOAD),
        (ReportSchedulePutSchema, {}),
    ],
    ids=["post", "put"],
)
def test_run_as_fields_stripped_when_feature_disabled(
    mocker: MockerFixture, schema_class: type, payload_base: dict[str, object]
) -> None:
    """Legacy clients can send executor keys without persisting or validating them."""
    mocker.patch("superset.reports.schemas.is_feature_enabled", return_value=False)
    result = schema_class().load(
        {
            **payload_base,
            "run_as": "invalid-user-id",
            "run_alert_query_as": "invalid-user-id",
            "run_as_type": "creator",
            "run_alert_query_as_type": "creator",
        }
    )
    assert (
        not {
            "run_as",
            "run_alert_query_as",
            "run_as_type",
            "run_alert_query_as_type",
        }
        & result.keys()
    )


@pytest.mark.parametrize(
    "schema_class,payload_base",
    [
        (ReportSchedulePostSchema, MINIMAL_POST_PAYLOAD),
        (ReportSchedulePutSchema, {}),
    ],
    ids=["post", "put"],
)
def test_run_as_fields_validated_when_feature_enabled(
    mocker: MockerFixture, schema_class: type, payload_base: dict[str, object]
) -> None:
    """Enabled schemas reject unsupported executor types and malformed IDs."""
    mocker.patch("superset.reports.schemas.is_feature_enabled", return_value=True)
    with pytest.raises(ValidationError) as exc:
        schema_class().load(
            {
                **payload_base,
                "run_as": "invalid-user-id",
                "run_alert_query_as": "invalid-user-id",
                "run_as_type": "creator",
                "run_alert_query_as_type": "creator",
            }
        )
    assert set(exc.value.messages) == {
        "run_as",
        "run_alert_query_as",
        "run_as_type",
        "run_alert_query_as_type",
    }


CUSTOM_WIDTH_CONFIG = {
    "ALERT_REPORTS_MIN_CUSTOM_SCREENSHOT_WIDTH": 600,
    "ALERT_REPORTS_MAX_CUSTOM_SCREENSHOT_WIDTH": 2400,
}


@pytest.mark.parametrize(
    "schema_class,payload_base",
    [
        (ReportSchedulePostSchema, MINIMAL_POST_PAYLOAD),
        (ReportSchedulePutSchema, {}),
    ],
    ids=["post", "put"],
)
@pytest.mark.parametrize(
    "width,should_pass",
    [
        (599, False),
        (600, True),
        (2400, True),
        (2401, False),
        (None, True),
    ],
)
def test_custom_width_boundary_values(
    mocker: MockerFixture,
    schema_class: type,
    payload_base: dict[str, object],
    width: int | None,
    should_pass: bool,
) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = schema_class()
    payload = {**payload_base, "custom_width": width}

    if should_pass:
        schema.load(payload)
    else:
        with pytest.raises(ValidationError) as exc:
            schema.load(payload)
        assert "custom_width" in exc.value.messages


def test_working_timeout_validation(mocker: MockerFixture) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    post_schema = ReportSchedulePostSchema()
    put_schema = ReportSchedulePutSchema()

    # POST: working_timeout=0 and -1 are invalid (min=1)
    with pytest.raises(ValidationError) as exc:
        post_schema.load({**MINIMAL_POST_PAYLOAD, "working_timeout": 0})
    assert "working_timeout" in exc.value.messages

    with pytest.raises(ValidationError) as exc:
        post_schema.load({**MINIMAL_POST_PAYLOAD, "working_timeout": -1})
    assert "working_timeout" in exc.value.messages

    # POST: working_timeout=1 is valid
    post_schema.load({**MINIMAL_POST_PAYLOAD, "working_timeout": 1})

    # PUT: working_timeout=None is valid (allow_none=True)
    put_schema.load({"working_timeout": None})


def test_log_retention_post_vs_put_parity(mocker: MockerFixture) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    post_schema = ReportSchedulePostSchema()
    put_schema = ReportSchedulePutSchema()

    # 0 is the "None" option.
    created = post_schema.load({**MINIMAL_POST_PAYLOAD, "log_retention": 0})
    assert created["log_retention"] == 0
    assert put_schema.load({"log_retention": 0})["log_retention"] == 0

    post_schema.load({**MINIMAL_POST_PAYLOAD, "log_retention": 1})

    with pytest.raises(ValidationError) as exc:
        post_schema.load({**MINIMAL_POST_PAYLOAD, "log_retention": -1})
    assert exc.value.messages["log_retention"] == ["Value must be 0 or greater"]

    with pytest.raises(ValidationError) as exc:
        put_schema.load({"log_retention": -1})
    assert exc.value.messages["log_retention"] == ["Value must be 0 or greater"]


def test_report_type_disallows_database(mocker: MockerFixture) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = ReportSchedulePostSchema()

    with pytest.raises(ValidationError) as exc:
        schema.load({**MINIMAL_POST_PAYLOAD, "database": 1})
    assert "database" in exc.value.messages


def test_alert_type_allows_database(mocker: MockerFixture) -> None:
    """Alert type should accept database; only Report type blocks it."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = ReportSchedulePostSchema()
    result = schema.load({**MINIMAL_POST_PAYLOAD, "type": "Alert", "database": 1})
    assert result["database"] == 1


# ---------------------------------------------------------------------------
# Phase 1b gap closure: crontab validator, name length, PUT parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "crontab,should_pass",
    [
        ("* * * * *", True),
        ("0 0 * * 0", True),
        ("*/5 * * * *", True),
        ("not a cron", False),
        ("* * * *", False),  # too few fields
        ("", False),
    ],
    ids=["every-min", "weekly", "every-5", "invalid-text", "too-few-fields", "empty"],
)
def test_crontab_validation(
    mocker: MockerFixture,
    crontab: str,
    should_pass: bool,
) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = ReportSchedulePostSchema()
    payload = {**MINIMAL_POST_PAYLOAD, "crontab": crontab}

    if should_pass:
        result = schema.load(payload)
        assert result["crontab"] == crontab
    else:
        with pytest.raises(ValidationError) as exc:
            schema.load(payload)
        assert "crontab" in exc.value.messages


def test_name_empty_rejected(mocker: MockerFixture) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = ReportSchedulePostSchema()

    with pytest.raises(ValidationError) as exc:
        schema.load({**MINIMAL_POST_PAYLOAD, "name": ""})
    assert "name" in exc.value.messages


def test_name_at_max_length_accepted(mocker: MockerFixture) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = ReportSchedulePostSchema()
    long_name = "x" * 150
    result = schema.load({**MINIMAL_POST_PAYLOAD, "name": long_name})
    assert result["name"] == long_name


def test_name_over_max_length_rejected(mocker: MockerFixture) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = ReportSchedulePostSchema()

    with pytest.raises(ValidationError) as exc:
        schema.load({**MINIMAL_POST_PAYLOAD, "name": "x" * 151})
    assert "name" in exc.value.messages


def test_put_schema_allows_database_on_report_type(mocker: MockerFixture) -> None:
    """PUT schema lacks validate_report_references — database on Report type is
    accepted (documents current behavior; POST schema correctly rejects this)."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    put_schema = ReportSchedulePutSchema()
    result = put_schema.load({"type": "Report", "database": 1})
    assert result["database"] == 1

    # POST schema rejects it (verify the asymmetry)
    post_schema = ReportSchedulePostSchema()
    with pytest.raises(ValidationError) as exc:
        post_schema.load({**MINIMAL_POST_PAYLOAD, "database": 1})
    assert "database" in exc.value.messages


# ---------------------------------------------------------------------------
# Retry config field tests
# ---------------------------------------------------------------------------


_PATCH_RETRY_FLAG = "superset.reports.schemas.is_feature_enabled"


def test_retry_fields_defaults(mocker: MockerFixture) -> None:
    """POST schema: retry fields have correct defaults when omitted."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)
    schema = ReportSchedulePostSchema()
    result = schema.load(MINIMAL_POST_PAYLOAD)
    assert result["retry_on_failure"] is False
    assert result["retry_max_attempts"] == 3
    assert result["send_failed_reports"] is False
    assert result["retry_notify_owners"] is True
    assert result["retry_notify_recipients"] is False


def test_retry_fields_accepted(mocker: MockerFixture) -> None:
    """POST schema: retry fields are accepted with valid values."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)
    schema = ReportSchedulePostSchema()
    result = schema.load(
        {
            **MINIMAL_POST_PAYLOAD,
            "retry_on_failure": True,
            "retry_max_attempts": 5,
            "send_failed_reports": True,
            "retry_notify_owners": False,
            "retry_notify_recipients": True,
        }
    )
    assert result["retry_on_failure"] is True
    assert result["retry_max_attempts"] == 5
    assert result["send_failed_reports"] is True
    assert result["retry_notify_owners"] is False
    assert result["retry_notify_recipients"] is True


@pytest.mark.parametrize(
    "value",
    [0, 11, -1],
    ids=["zero", "eleven", "negative"],
)
def test_retry_max_attempts_out_of_range(mocker: MockerFixture, value: int) -> None:
    """POST schema: retry_max_attempts outside 1–10 is rejected."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)
    schema = ReportSchedulePostSchema()
    with pytest.raises(ValidationError) as exc:
        schema.load(
            {
                **MINIMAL_POST_PAYLOAD,
                "retry_on_failure": True,
                "retry_max_attempts": value,
            }
        )
    assert "retry_max_attempts" in exc.value.messages


@pytest.mark.parametrize(
    "value",
    [1, 10],
    ids=["min", "max"],
)
def test_retry_max_attempts_boundary_values(mocker: MockerFixture, value: int) -> None:
    """POST schema: retry_max_attempts at boundaries (1 and 10) is accepted."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)
    schema = ReportSchedulePostSchema()
    result = schema.load(
        {**MINIMAL_POST_PAYLOAD, "retry_on_failure": True, "retry_max_attempts": value}
    )
    assert result["retry_max_attempts"] == value


def test_send_failed_reports_requires_retry_on_failure(
    mocker: MockerFixture,
) -> None:
    """POST schema: send_failed_reports=True with retry_on_failure=False is rejected."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)
    schema = ReportSchedulePostSchema()
    with pytest.raises(ValidationError) as exc:
        schema.load(
            {
                **MINIMAL_POST_PAYLOAD,
                "retry_on_failure": False,
                "send_failed_reports": True,
            }
        )
    assert "send_failed_reports" in exc.value.messages


def test_put_schema_accepts_retry_fields(mocker: MockerFixture) -> None:
    """PUT schema: retry fields are accepted as optional partial updates."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)
    schema = ReportSchedulePutSchema()
    result = schema.load({"retry_on_failure": True, "retry_max_attempts": 7})
    assert result["retry_on_failure"] is True
    assert result["retry_max_attempts"] == 7


def test_put_schema_retry_max_attempts_out_of_range(
    mocker: MockerFixture,
) -> None:
    """PUT schema: retry_max_attempts outside 1–10 is rejected."""
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    mocker.patch(_PATCH_RETRY_FLAG, return_value=True)
    schema = ReportSchedulePutSchema()
    with pytest.raises(ValidationError) as exc:
        schema.load({"retry_max_attempts": 11})
    assert "retry_max_attempts" in exc.value.messages


@pytest.mark.parametrize(
    "schema_class,payload_base",
    [
        (ReportSchedulePostSchema, MINIMAL_POST_PAYLOAD),
        (ReportSchedulePutSchema, {}),
    ],
    ids=["post", "put"],
)
def test_include_cta_round_trips(
    mocker: MockerFixture, schema_class, payload_base
) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = schema_class()

    result = schema.load({**payload_base, "include_cta": False})
    assert result["include_cta"] is False

    result = schema.load({**payload_base, "include_cta": True})
    assert result["include_cta"] is True

    # explicit null is accepted and round-trips as None (legacy NULL rows are
    # treated as True at execution time)
    result = schema.load({**payload_base, "include_cta": None})
    assert result["include_cta"] is None

    # omitted key is absent from the load result (the model default applies)
    result = schema.load(payload_base)
    assert "include_cta" not in result


@pytest.mark.parametrize(
    "schema_class,payload_base",
    [
        (ReportSchedulePostSchema, MINIMAL_POST_PAYLOAD),
        (ReportSchedulePutSchema, {}),
    ],
    ids=["post", "put"],
)
def test_include_cta_rejects_non_boolean(
    mocker: MockerFixture, schema_class, payload_base
) -> None:
    mocker.patch("flask.current_app.config", CUSTOM_WIDTH_CONFIG)
    schema = schema_class()

    with pytest.raises(ValidationError) as exc:
        schema.load({**payload_base, "include_cta": "not-a-boolean"})
    assert "include_cta" in exc.value.messages


def test_report_recipient_schema_slack_channel_id_valid() -> None:
    """A Slack channel id is accepted."""
    schema = ReportRecipientSchema()
    result = schema.load(
        {
            "type": "SlackV2",
            "recipient_config_json": {"target": "C08CSCSDCSY"},
        }
    )
    assert result["recipient_config_json"]["target"] == "C08CSCSDCSY"


def test_report_recipient_schema_slack_multiple_channel_ids_valid() -> None:
    """Several channel ids in one target are accepted."""
    schema = ReportRecipientSchema()
    result = schema.load(
        {
            "type": "SlackV2",
            "recipient_config_json": {"target": "C04BY4U57M3,C06GXKAQNMS"},
        }
    )
    assert result["recipient_config_json"]["target"] == "C04BY4U57M3,C06GXKAQNMS"


def test_report_recipient_schema_slack_channel_name_invalid() -> None:
    """A channel name is rejected, since it would save and never deliver."""
    schema = ReportRecipientSchema()
    with pytest.raises(ValidationError) as excinfo:
        schema.load(
            {
                "type": "SlackV2",
                "recipient_config_json": {"target": "data-alerts"},
            }
        )
    assert "target" in excinfo.value.messages
    assert "data-alerts" in str(excinfo.value.messages["target"])


def test_report_recipient_schema_slack_mixed_target_invalid() -> None:
    """A target mixing an id with a name is rejected, and names the bad part."""
    schema = ReportRecipientSchema()
    with pytest.raises(ValidationError) as excinfo:
        schema.load(
            {
                "type": "SlackV2",
                "recipient_config_json": {"target": "C08CSCSDCSY,data-alerts"},
            }
        )
    assert "data-alerts" in str(excinfo.value.messages["target"])
    assert "C08CSCSDCSY" not in str(excinfo.value.messages["target"])


def test_report_recipient_schema_slack_empty_target_invalid() -> None:
    """An empty Slack target is rejected."""
    schema = ReportRecipientSchema()
    with pytest.raises(ValidationError) as excinfo:
        schema.load(
            {
                "type": "SlackV2",
                "recipient_config_json": {"target": "   "},
            }
        )
    assert "target" in excinfo.value.messages


def test_report_recipient_schema_legacy_slack_channel_name_allowed() -> None:
    """The deprecated Slack v1 type still accepts a channel name.

    v1 sends with files_upload/chat_postMessage, both of which resolve a name,
    and existing v1 recipients are auto-upgraded to SlackV2 on first send by
    update_report_schedule_slack_v2. Validating names away here would break that
    upgrade path.
    """
    schema = ReportRecipientSchema()
    result = schema.load(
        {
            "type": "Slack",
            "recipient_config_json": {"target": "data-alerts"},
        }
    )
    assert result["recipient_config_json"]["target"] == "data-alerts"
