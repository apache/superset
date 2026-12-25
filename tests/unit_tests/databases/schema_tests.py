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

# pylint: disable=import-outside-toplevel, invalid-name, unused-argument, redefined-outer-name

from typing import Any, Callable, Optional, TYPE_CHECKING

import pytest
from marshmallow import fields, Schema, ValidationError
from pytest_mock import MockerFixture

from superset.constants import PASSWORD_MASK
from superset.utils import json
from tests.unit_tests.conftest import with_feature_flags


@pytest.fixture(
    params=["DatabasePostSchema", "DatabasePutSchema", "ImportV1DatabaseExtraSchema"]
)
def warning_extra_loader(
    request: pytest.FixtureRequest,
) -> Callable[[dict[str, object]], dict[str, object]]:
    """Exercise the same rule through create, update, and import schemas."""
    from superset.databases import schemas

    schema = getattr(schemas, request.param)()

    def load(extra: dict[str, object]) -> dict[str, object]:
        """Load extras in the representation accepted by each connection schema."""
        if request.param == "ImportV1DatabaseExtraSchema":
            return schema.load(extra)
        result = schema.load({"database_name": "test", "extra": json.dumps(extra)})
        return json.loads(result["extra"])

    return load


@pytest.mark.parametrize("enabled", ["true", "false", 1, 0, None, [], {}])
def test_query_cost_warning_requires_boolean_opt_in(
    enabled: object,
) -> None:
    """Warning activation never coerces a truthy value to an opt-in."""
    from superset.db_engine_specs.query_warning import QueryCostWarningSchema

    message = (
        "Field may not be null."
        if enabled is None
        else "The query cost warning enabled setting must be a boolean."
    )
    with pytest.raises(ValidationError, match=message) as exc_info:
        QueryCostWarningSchema().load(
            {"enabled": enabled, "metric": "total_cost", "threshold": 10}
        )
    assert "enabled" in exc_info.value.messages


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    "threshold",
    [-1, 0, "100", True, False, None, float("inf"), float("-inf"), float("nan")],
)
def test_query_cost_warning_rejects_invalid_thresholds(
    enabled: bool,
    threshold: object,
) -> None:
    """A supplied threshold must be valid even when warnings are disabled."""
    from superset.db_engine_specs.query_warning import QueryCostWarningSchema

    message = (
        "Field may not be null."
        if threshold is None
        else "The query cost warning threshold must be a positive finite number."
    )
    with pytest.raises(ValidationError, match=message) as exc_info:
        QueryCostWarningSchema().load(
            {"enabled": enabled, "metric": "total_cost", "threshold": threshold}
        )
    assert "threshold" in exc_info.value.messages


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("threshold", [2**53, 2**53 + 1, 1e20])
def test_query_cost_warning_rejects_thresholds_beyond_browser_range(
    enabled: bool,
    threshold: int | float,
) -> None:
    """API/import thresholds must remain editable without integer rounding."""
    from superset.db_engine_specs.query_warning import QueryCostWarningSchema

    with pytest.raises(
        ValidationError, match="no greater than 9007199254740991"
    ) as exc_info:
        QueryCostWarningSchema().load(
            {"enabled": enabled, "metric": "total_cost", "threshold": threshold}
        )
    assert "threshold" in exc_info.value.messages


@pytest.mark.parametrize("threshold", [0.5, 1.5, 2**53, 2**53 + 1])
def test_query_cost_warning_requires_safe_whole_bytes(
    threshold: int | float,
) -> None:
    """Byte thresholds cannot be fractional or lose precision in SQL Lab."""
    from superset.db_engine_specs.query_warning import QueryCostWarningSchema

    with pytest.raises(ValidationError):
        QueryCostWarningSchema().load(
            {"enabled": False, "metric": "bytes_processed", "threshold": threshold}
        )


@pytest.mark.parametrize(
    "rule",
    [
        {"enabled": False},
        {"enabled": False, "metric": "total_cost", "threshold": 12.5},
        {"enabled": False, "metric": "unknown", "threshold": 12.5},
        {"enabled": True, "metric": "total_cost", "threshold": 0.125},
        {"enabled": True, "metric": "bytes_processed", "threshold": 1},
        {"enabled": True, "metric": "bytes_processed", "threshold": 2**53 - 1},
    ],
)
def test_query_cost_warning_preserves_valid_rules(
    rule: dict[str, object],
) -> None:
    """Valid rules retain their values even when warnings are disabled."""
    from superset.db_engine_specs.query_warning import QueryCostWarningSchema

    assert QueryCostWarningSchema().load(rule) == rule


def test_query_cost_warning_preserves_valid_rules_and_unrelated_settings(
    warning_extra_loader: Callable[[dict[str, object]], dict[str, object]],
) -> None:
    """Each connection schema validates warnings and retains unrelated settings."""
    extra = {
        "query_cost_warning": {
            "enabled": False,
            "all_users": True,
            "metric": "total_cost",
            "threshold": 12.5,
        },
        "cost_estimate_enabled": False,
        "engine_params": {"connect_args": {"application_name": "test"}},
    }
    assert warning_extra_loader(extra) == extra


@pytest.mark.parametrize("value", ["true", "false", 1, 0, None, [], {}])
def test_warning_audience_requires_boolean(
    warning_extra_loader: Callable[[dict[str, object]], dict[str, object]],
    value: object,
) -> None:
    """Create, update and import cannot coerce values into broader assessment access."""
    with pytest.raises(ValidationError) as error:
        warning_extra_loader(
            {
                "query_cost_warning": {
                    "enabled": True,
                    "all_users": value,
                    "metric": "total_cost",
                    "threshold": 10,
                }
            }
        )
    assert "all_users" in str(error.value.messages)


@pytest.mark.parametrize(
    "rule",
    [
        None,
        [],
        "invalid",
        {},
        {"enabled": True},
        {"enabled": True, "metric": "total_cost"},
        {"enabled": True, "threshold": 100},
        {"enabled": True, "metric": "unknown", "threshold": 12.5},
    ],
)
def test_invalid_query_cost_warning_is_rejected(
    rule: object,
) -> None:
    """A supplied rule must be well formed and complete when enabled."""
    from superset.db_engine_specs.query_warning import QueryCostWarningSchema

    with pytest.raises(ValidationError):
        QueryCostWarningSchema().load(rule)


def test_connection_schemas_reject_invalid_query_cost_warning(
    warning_extra_loader: Callable[[dict[str, object]], dict[str, object]],
) -> None:
    """Outer schemas reject invalid opt-in before engine-specific validation."""
    with pytest.raises(ValidationError) as exc_info:
        warning_extra_loader(
            {"query_cost_warning": {"enabled": "true", "metric": "total_cost"}}
        )
    assert "enabled" in str(exc_info.value.messages)


@pytest.mark.parametrize(
    "rule",
    [
        {"enabled": False},
        {"enabled": True, "metric": "bytes_processed", "threshold": 50},
    ],
)
def test_get_query_cost_warning_preserves_explicit_rule(
    rule: dict[str, object],
) -> None:
    """Reading a rule preserves its settings without mutating the supplied extra."""
    from superset.databases.schemas import get_query_cost_warning

    original = rule.copy()
    extra = {"query_cost_warning": rule}
    assert get_query_cost_warning(extra) == original
    assert extra == {"query_cost_warning": original}


def test_missing_query_cost_warning_is_disabled() -> None:
    """Connections without a rule have no implicit opt-in or threshold."""
    from superset.databases.schemas import get_query_cost_warning

    assert get_query_cost_warning({"cost_estimate_enabled": True}) == {"enabled": False}


if TYPE_CHECKING:
    from superset.databases.schemas import DatabaseParametersSchemaMixin
    from superset.models.core import Database


# pylint: disable=too-few-public-methods
class InvalidEngine:
    """
    An invalid DB engine spec.
    """


@pytest.fixture(autouse=True)
def can_write_databases(mocker: MockerFixture) -> None:
    """An import only overwrites, and so only asks, with write access."""
    mocker.patch(
        "superset.databases.schemas.security_manager.can_access", return_value=True
    )


@pytest.fixture
def dummy_schema() -> "DatabaseParametersSchemaMixin":
    """
    Fixture providing a dummy schema.
    """
    from superset.databases.schemas import DatabaseParametersSchemaMixin

    class DummySchema(DatabaseParametersSchemaMixin, Schema):
        sqlalchemy_uri = fields.String()

    return DummySchema()


@pytest.fixture
def dummy_engine(mocker: MockerFixture) -> None:
    """
    Fixture proving a dummy DB engine spec.
    """
    from superset.db_engine_specs.base import BasicParametersMixin

    class DummyEngine(BasicParametersMixin):
        engine = "dummy"
        default_driver = "dummy"

    mocker.patch("superset.databases.schemas.get_engine_spec", return_value=DummyEngine)


@pytest.fixture
def mock_bq_engine(mocker: MockerFixture) -> None:
    """
    Fixture providing a mocked BQ engine spec.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    mock_url = mocker.MagicMock()
    mock_url.get_backend_name.return_value = "bigquery"
    mock_url.get_driver_name.return_value = "bigquery"

    mocker.patch("superset.databases.schemas.make_url_safe", return_value=mock_url)
    mocker.patch(
        "superset.databases.schemas.get_engine_spec",
        return_value=BigQueryEngineSpec,
    )


def test_database_parameters_schema_mixin(
    dummy_engine: None,
    dummy_schema: "Schema",
) -> None:
    from superset.models.core import ConfigurationMethod

    payload = {
        "engine": "dummy_engine",
        "configuration_method": ConfigurationMethod.DYNAMIC_FORM,
        "parameters": {
            "username": "username",
            "password": "password",
            "host": "localhost",
            "port": 12345,
            "database": "dbname",
        },
    }
    result = dummy_schema.load(payload)
    assert result == {
        "configuration_method": ConfigurationMethod.DYNAMIC_FORM,
        "sqlalchemy_uri": "dummy+dummy://username:password@localhost:12345/dbname",
    }


def test_database_parameters_schema_mixin_no_engine(
    dummy_schema: "Schema",
) -> None:
    from superset.models.core import ConfigurationMethod

    payload = {
        "configuration_method": ConfigurationMethod.DYNAMIC_FORM,
        "parameters": {
            "username": "username",
            "password": "password",
            "host": "localhost",
            "port": 12345,
            "database": "dbname",
        },
    }
    try:
        dummy_schema.load(payload)
    except ValidationError as err:
        assert (  # noqa: PT017
            err.messages
            == {  # noqa: PT017
                "_schema": [
                    (
                        "An engine must be specified when passing individual parameters to "  # noqa: E501
                        "a database."
                    ),
                ]
            }
        )


def test_database_parameters_schema_mixin_invalid_engine(
    dummy_engine: None,
    dummy_schema: "Schema",
) -> None:
    from superset.models.core import ConfigurationMethod

    payload = {
        "engine": "dummy_engine",
        "configuration_method": ConfigurationMethod.DYNAMIC_FORM,
        "parameters": {
            "username": "username",
            "password": "password",
            "host": "localhost",
            "port": 12345,
            "database": "dbname",
        },
    }
    try:
        dummy_schema.load(payload)
    except ValidationError as err:
        assert err.messages == {  # noqa: PT017
            "_schema": ['Engine "dummy_engine" is not a valid engine.']
        }


def test_database_parameters_schema_no_mixin(
    dummy_engine: None,
    dummy_schema: "Schema",
) -> None:
    from superset.models.core import ConfigurationMethod

    payload = {
        "engine": "invalid_engine",
        "configuration_method": ConfigurationMethod.DYNAMIC_FORM,
        "parameters": {
            "username": "username",
            "password": "password",
            "host": "localhost",
            "port": 12345,
            "database": "dbname",
        },
    }
    try:
        dummy_schema.load(payload)
    except ValidationError as err:
        assert (  # noqa: PT017
            err.messages
            == {  # noqa: PT017
                "_schema": [
                    (
                        'Engine spec "InvalidEngine" does not support '
                        "being configured via individual parameters."
                    )
                ]
            }
        )


def test_database_parameters_schema_mixin_invalid_type(
    dummy_engine: None,
    dummy_schema: "Schema",
) -> None:
    from superset.models.core import ConfigurationMethod

    payload = {
        "engine": "dummy_engine",
        "configuration_method": ConfigurationMethod.DYNAMIC_FORM,
        "parameters": {
            "username": "username",
            "password": "password",
            "host": "localhost",
            "port": "badport",
            "database": "dbname",
        },
    }
    try:
        dummy_schema.load(payload)
    except ValidationError as err:
        assert err.messages == {"port": ["Not a valid integer."]}  # noqa: PT017


def test_database_parameters_schema_mixin_parameters_not_a_mapping(
    dummy_engine: None,
    dummy_schema: "Schema",
) -> None:
    """
    A malformed payload where ``parameters`` is a list (instead of a dict)
    must raise a normal ``ValidationError``, not crash with a ``TypeError``
    from calling ``list.pop(key, default)``.
    """
    from superset.models.core import ConfigurationMethod

    payload = {
        "engine": "dummy_engine",
        "configuration_method": ConfigurationMethod.DYNAMIC_FORM,
        "parameters": ["username", "password"],
    }
    with pytest.raises(ValidationError) as excinfo:
        dummy_schema.load(payload)
    assert "parameters" in excinfo.value.messages


def test_database_parameters_schema_mixin_payload_not_a_mapping(
    dummy_schema: "Schema",
) -> None:
    """
    A malformed top-level payload (eg. a JSON list instead of an object)
    must raise a normal ``ValidationError``, not crash with a ``TypeError``
    from calling ``list.pop(key, default)``.
    """
    with pytest.raises(ValidationError):
        dummy_schema.load(["not", "a", "mapping"])


def test_rename_encrypted_extra() -> None:
    """
    Test that ``encrypted_extra`` gets renamed to ``masked_encrypted_extra``.
    """
    from superset.databases.schemas import ConfigurationMethod, DatabasePostSchema

    schema = DatabasePostSchema()

    # current schema
    payload = schema.load(
        {
            "database_name": "My database",
            "masked_encrypted_extra": "{}",
        }
    )
    assert payload == {
        "database_name": "My database",
        "configuration_method": ConfigurationMethod.SQLALCHEMY_FORM,
        "masked_encrypted_extra": "{}",
    }

    # previous schema
    payload = schema.load(
        {
            "database_name": "My database",
            "encrypted_extra": "{}",
        }
    )
    assert payload == {
        "database_name": "My database",
        "configuration_method": ConfigurationMethod.SQLALCHEMY_FORM,
        "masked_encrypted_extra": "{}",
    }


def test_oauth2_schema_success() -> None:
    """
    Test a successful redirect.
    """
    from superset.databases.schemas import OAuth2ProviderResponseSchema

    schema = OAuth2ProviderResponseSchema()

    payload = schema.load({"code": "SECRET", "state": "12345"})
    assert payload == {"code": "SECRET", "state": "12345"}


def test_oauth2_schema_error() -> None:
    """
    Test a redirect with an error.
    """
    from superset.databases.schemas import OAuth2ProviderResponseSchema

    schema = OAuth2ProviderResponseSchema()

    payload = schema.load({"error": "access_denied"})
    assert payload == {"error": "access_denied"}


def test_oauth2_schema_extra() -> None:
    """
    Test a redirect with extra keys.
    """
    from superset.databases.schemas import OAuth2ProviderResponseSchema

    schema = OAuth2ProviderResponseSchema()

    payload = schema.load(
        {
            "code": "SECRET",
            "state": "12345",
            "optional": "NEW THING",
        }
    )
    assert payload == {"code": "SECRET", "state": "12345"}


def test_import_schema_rejects_both_encrypted_and_masked() -> None:
    """
    Test that ImportV1DatabaseSchema rejects configs with both
    encrypted_extra and masked_encrypted_extra.
    """
    from superset.databases.schemas import ImportV1DatabaseSchema

    schema = ImportV1DatabaseSchema()
    config = {
        "database_name": "test_db",
        "sqlalchemy_uri": "bigquery://test/",
        "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "encrypted_extra": json.dumps({"secret": "value"}),
        "masked_encrypted_extra": json.dumps({"secret": "XXXXXXXXXX"}),
        "extra": {},
        "version": "1.0.0",
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(config)
    assert "File contains both" in str(exc_info.value)


def test_import_schema_rejects_masked_fields_for_new_db(
    mock_bq_engine: None,
    mocker: MockerFixture,
) -> None:
    """
    Test that ImportV1DatabaseSchema rejects configs with PASSWORD_MASK
    values for a new DB (no existing UUID match).
    """
    from superset.databases.schemas import ImportV1DatabaseSchema

    mock_session = mocker.patch("superset.databases.schemas.db.session")
    mock_session.query.return_value.filter_by.return_value.first.return_value = None

    schema = ImportV1DatabaseSchema()
    config = {
        "database_name": "test_db",
        "sqlalchemy_uri": "bigquery://test/",
        "uuid": "bbbbbbbb-aaaa-cccc-dddd-eeeeeeeeeeff",
        "masked_encrypted_extra": json.dumps(
            {"credentials_info": {"private_key": "XXXXXXXXXX"}}
        ),
        "extra": {},
        "version": "1.0.0",
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(config)
    error_messages = str(exc_info.value)
    assert "Must provide value for masked_encrypted_extra field" in error_messages
    assert "$.credentials_info.private_key" in error_messages


def test_extra_validator_rejects_negative_schema_cache_timeout() -> None:
    """
    Test that extra_validator rejects negative schema_cache_timeout values.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_cache_timeout": {"schema_cache_timeout": -1}}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "non-negative integer" in str(exc_info.value)


def test_extra_validator_rejects_negative_table_cache_timeout() -> None:
    """
    Test that extra_validator rejects negative table_cache_timeout values.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_cache_timeout": {"table_cache_timeout": -5}}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "non-negative integer" in str(exc_info.value)


def test_extra_validator_accepts_zero_cache_timeout() -> None:
    """
    Test that extra_validator accepts zero as a valid cache timeout.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps(
            {
                "metadata_cache_timeout": {
                    "schema_cache_timeout": 0,
                    "table_cache_timeout": 0,
                }
            }
        ),
    }
    result = schema.load(payload)
    extra = json.loads(result["extra"])
    assert extra["metadata_cache_timeout"]["schema_cache_timeout"] == 0
    assert extra["metadata_cache_timeout"]["table_cache_timeout"] == 0


def test_extra_validator_accepts_positive_cache_timeout() -> None:
    """
    Test that extra_validator accepts positive cache timeout values.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps(
            {
                "metadata_cache_timeout": {
                    "schema_cache_timeout": 600,
                    "table_cache_timeout": 1200,
                }
            }
        ),
    }
    result = schema.load(payload)
    extra = json.loads(result["extra"])
    assert extra["metadata_cache_timeout"]["schema_cache_timeout"] == 600
    assert extra["metadata_cache_timeout"]["table_cache_timeout"] == 1200


@pytest.mark.parametrize("value", [123, None, True, 1.5, "abc", [], ["schema"]])
def test_extra_validator_rejects_non_dict_metadata_params(value: Any) -> None:
    """
    Test that extra_validator rejects a present but non-dict metadata_params
    with a validation error. Scalars used to raise an uncaught ``TypeError``
    (a 500), and strings or lists were iterated item by item and reported as
    invalid keys.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_params": value}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "metadata_params in Extra field must be a mapping" in str(exc_info.value)


def test_extra_validator_accepts_valid_metadata_params() -> None:
    """
    Test that extra_validator still accepts a mapping of valid MetaData
    keyword arguments, and still rejects an unknown key inside the mapping.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    result = schema.load(
        {
            "database_name": "test_db",
            "extra": json.dumps({"metadata_params": {"schema": "public"}}),
        }
    )
    assert json.loads(result["extra"])["metadata_params"] == {"schema": "public"}

    with pytest.raises(ValidationError) as exc_info:
        schema.load(
            {
                "database_name": "test_db",
                "extra": json.dumps({"metadata_params": {"not_a_param": 1}}),
            }
        )
    assert "The key not_a_param is invalid" in str(exc_info.value)


def test_extra_validator_rejects_non_dict_metadata_cache_timeout() -> None:
    """
    Test that extra_validator rejects metadata_cache_timeout when it is not a dict.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_cache_timeout": 600}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "metadata_cache_timeout must be a mapping" in str(exc_info.value)


@pytest.mark.parametrize("value", [0, "", [], False, None])
def test_extra_validator_rejects_non_dict_metadata_cache_timeout_values(
    value: Any,
) -> None:
    """
    Test that extra_validator rejects a present but non-dict
    metadata_cache_timeout, including an explicit null (None) and other falsy
    non-dict values (0, "", [], False), instead of silently treating them as
    empty. Rejecting null keeps the API in sync with the import schema.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_cache_timeout": value}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "metadata_cache_timeout must be a mapping" in str(exc_info.value)


def test_extra_validator_accepts_absent_metadata_cache_timeout() -> None:
    """
    Test that extra_validator treats an absent metadata_cache_timeout key as
    unset (valid). Only a present-but-non-dict value is rejected.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_params": {}}),
    }
    result = schema.load(payload)
    assert "metadata_cache_timeout" not in json.loads(result["extra"])


@pytest.mark.parametrize(
    "key",
    ["schema_cache_timeout", "table_cache_timeout", "catalog_cache_timeout"],
)
def test_extra_validator_rejects_null_nested_cache_timeout(key: str) -> None:
    """
    Test that extra_validator rejects an explicit null nested cache timeout
    (e.g. {"metadata_cache_timeout": {"schema_cache_timeout": null}}). Import
    (fields.Integer, no allow_none) rejects it, so the API must too, keeping
    the two paths in sync and avoiding an enabled-but-None model state.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_cache_timeout": {key: None}}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "non-negative integer" in str(exc_info.value)


@pytest.mark.parametrize("value", [True, False])
def test_extra_validator_rejects_boolean_nested_cache_timeout(value: bool) -> None:
    """
    Test that extra_validator rejects boolean nested cache timeouts. Python's
    bool is a subclass of int, so true/false would otherwise pass as 1/0;
    the import schema's fields.Integer rejects booleans, so the API must too.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps(
            {"metadata_cache_timeout": {"schema_cache_timeout": value}}
        ),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "non-negative integer" in str(exc_info.value)


def test_extra_validator_cache_timeout_error_is_actionable() -> None:
    """
    Test that the cache timeout error names the key, echoes the offending
    value and says where the value can be corrected.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_cache_timeout": {"table_cache_timeout": "abc"}}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert exc_info.value.messages["extra"] == [
        "The table_cache_timeout in metadata_cache_timeout must be a "
        'non-negative integer, but received "abc". Enter a whole number of '
        "seconds (0 or greater) under Advanced > Performance."
    ]


def test_extra_validator_cache_timeout_error_truncates_large_values() -> None:
    """
    Test that an oversized rejected value is truncated in the error message.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps(
            {"metadata_cache_timeout": {"schema_cache_timeout": "x" * 10_000}}
        ),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    message = exc_info.value.messages["extra"][0]
    assert "x" * 10_000 not in message
    assert "..." in message
    assert len(message) < 500


def test_extra_validator_rejects_negative_catalog_cache_timeout() -> None:
    """
    Test that extra_validator rejects negative catalog_cache_timeout values.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_cache_timeout": {"catalog_cache_timeout": -3}}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "non-negative integer" in str(exc_info.value)


def test_extra_validator_accepts_catalog_cache_timeout() -> None:
    """
    Test that extra_validator accepts non-negative catalog_cache_timeout values.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_cache_timeout": {"catalog_cache_timeout": 600}}),
    }
    result = schema.load(payload)
    extra = json.loads(result["extra"])
    assert extra["metadata_cache_timeout"]["catalog_cache_timeout"] == 600


def test_extra_validator_interpolates_invalid_metadata_params_key() -> None:
    """
    The message names the offending key. It is built with a lazy translated
    string, so a malformed placeholder would only fail once the message is
    rendered; asserting on the rendered text pins the interpolation.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps({"metadata_params": {"not_a_metadata_arg": 1}}),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    message = str(exc_info.value)
    assert "not_a_metadata_arg" in message
    assert "%(" not in message


def test_extra_validator_interpolates_json_decode_error() -> None:
    """
    As above, for the message raised when ``extra`` is not decodable JSON.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {"database_name": "test_db", "extra": "{not json"}
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    message = str(exc_info.value)
    # Assert on the interpolated value rather than the surrounding wording. The
    # value comes from json.JSONDecodeError, which is not translated, so this
    # stays valid under any locale.
    assert "line 1 column" in message
    assert "%(" not in message


@pytest.mark.parametrize("value", [123, None, [1, 2], True, "abc"])
def test_extra_validator_rejects_non_dict_top_level_value(value: Any) -> None:
    """
    Test that extra_validator rejects a top-level extra value that is valid
    JSON but not a mapping (int, null, list, bool, string), instead of
    letting AttributeError propagate from extra_.get("metadata_params").
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "extra": json.dumps(value),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "must be a mapping" in str(exc_info.value)


@pytest.mark.parametrize("value", [123, None, [1, 2], True, "abc"])
def test_encrypted_extra_validator_rejects_non_dict_top_level_value(
    value: Any,
) -> None:
    """
    Test that encrypted_extra_validator rejects a top-level value that is valid
    JSON but not a mapping (int, null, list, bool, string), instead of letting
    AttributeError propagate from downstream .get() calls.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "masked_encrypted_extra": json.dumps(value),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "must be a mapping" in str(exc_info.value)


@pytest.mark.parametrize(
    "credentials",
    [
        {"username": "embedded_svc"},
        {"password": "pw"},
        {"username": "embedded_svc", "password": ""},
        {"username": "   ", "password": "pw"},
        {"username": " \t ", "auth_method": "keypair", "privatekey_body": "PEM"},
        {"username": "embedded_svc", "auth_method": "keypair"},
        {"auth_method": "keypair", "privatekey_body": "-----BEGIN-----"},
        {"username": "embedded_svc", "auth_method": "keypair", "privatekey_body": "  "},
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_masked_encrypted_extra_rejects_a_half_filled_embedded_credential(
    credentials: dict[str, str],
) -> None:
    """
    Test that a direct API caller cannot store an incomplete guest credential.

    `Database.get_embedded_fallback_credentials` ignores one, so storing it leaves
    a security-relevant setting that reads as configured and never applies. The
    connection dialog is blocked by the validate command; this closes the same
    hole for a POST/PUT that never goes near the dialog. Completeness is whatever
    `superset.databases.utils.validated_embedded_credentials` accepts, for both
    auth methods.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "masked_encrypted_extra": json.dumps(
            {"embedded_credentials": credentials},
        ),
    }
    with pytest.raises(ValidationError) as exc_info:
        schema.load(payload)
    assert "Embedded guest credentials are invalid or incomplete" in str(exc_info.value)


@pytest.mark.parametrize(
    "encrypted_extra",
    [
        {"embedded_credentials": {"username": "embedded_svc", "password": "pw"}},
        {
            "embedded_credentials": {
                "username": "embedded_svc",
                "auth_method": "keypair",
                "privatekey_body": "-----BEGIN PRIVATE KEY-----",
            }
        },
        {"embedded_credentials": {}},
        {"oauth2_client_info": {"id": "client-id"}},
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_masked_encrypted_extra_accepts_complete_or_absent_credentials(
    encrypted_extra: dict[str, Any],
) -> None:
    """
    Test that complete, empty and absent credentials all load.
    """
    from superset.databases.schemas import DatabasePostSchema

    DatabasePostSchema().load(
        {
            "database_name": "test_db",
            "masked_encrypted_extra": json.dumps(encrypted_extra),
        }
    )


def test_import_accepts_a_half_filled_embedded_credential() -> None:
    """
    Test that the import schema is deliberately not tightened.

    The check lives on `DatabaseParametersSchemaMixin` rather than on
    `encrypted_extra_validator`, which also backs the import schemas: rejecting
    this in the schema would refuse existing exports whatever the feature flags.
    `import_database` refuses it only while the embedded fallback is on.
    """
    from superset.databases.schemas import ImportV1DatabaseSchema

    ImportV1DatabaseSchema().load(
        {
            "database_name": "test_db",
            "sqlalchemy_uri": "snowflake://user:pw@account/db",
            "uuid": "e4b5b8a1-9c6f-4a2d-8f3e-1a2b3c4d5e6f",
            "version": "1.0.0",
            "encrypted_extra": json.dumps(
                {"embedded_credentials": {"username": "embedded_svc"}},
            ),
        }
    )


def test_cache_timeout_rejects_values_below_minus_one() -> None:
    """
    Test that cache_timeout rejects values less than -1.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "cache_timeout": -5,
    }
    with pytest.raises(ValidationError):
        schema.load(payload)


def test_cache_timeout_allows_minus_one() -> None:
    """
    Test that cache_timeout allows -1 (bypass cache).
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "cache_timeout": -1,
    }
    result = schema.load(payload)
    assert result["cache_timeout"] == -1


def test_cache_timeout_allows_zero_and_positive() -> None:
    """
    Test that cache_timeout allows 0 and positive values.
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    for value in (0, 300, 86400):
        payload = {
            "database_name": "test_db",
            "cache_timeout": value,
        }
        result = schema.load(payload)
        assert result["cache_timeout"] == value


def test_cache_timeout_allows_none() -> None:
    """
    Test that cache_timeout allows None (use global default).
    """
    from superset.databases.schemas import DatabasePostSchema

    schema = DatabasePostSchema()
    payload = {
        "database_name": "test_db",
        "cache_timeout": None,
    }
    result = schema.load(payload)
    assert result["cache_timeout"] is None


def test_import_schema_allows_masked_fields_for_existing_db(
    mock_bq_engine: None,
    mocker: MockerFixture,
) -> None:
    """
    Test that ImportV1DatabaseSchema allows PASSWORD_MASK values when
    the DB already exists (UUID match). The reveal will happen later
    in import_database().
    """
    from superset.databases.schemas import ImportV1DatabaseSchema

    mock_session = mocker.patch("superset.databases.schemas.db.session")
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    mock_existing_db = mocker.MagicMock()
    mock_existing_db.db_engine_spec = BigQueryEngineSpec
    mock_existing_db.encrypted_extra = json.dumps(
        {"credentials_info": {"private_key": "stored-key"}}
    )
    mock_existing_db.sqlalchemy_uri = "bigquery://test/"
    mock_existing_db.extra = "{}"
    mock_session = mocker.patch("superset.databases.schemas.db.session")
    mock_session.query.return_value.filter_by.return_value.first.return_value = (
        mock_existing_db
    )

    schema = ImportV1DatabaseSchema()
    config = {
        "database_name": "test_db",
        "sqlalchemy_uri": "bigquery://test/",
        "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "masked_encrypted_extra": json.dumps(
            {"credentials_info": {"private_key": "XXXXXXXXXX"}}
        ),
        "extra": {},
        "version": "1.0.0",
    }
    # Should not raise - masked values are allowed for existing DBs
    schema.load(config)


def _existing_bigquery_db(mocker: MockerFixture, private_key: str) -> None:
    """Make the import schema find an existing BigQuery connection."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    existing = mocker.MagicMock()
    existing.db_engine_spec = BigQueryEngineSpec
    existing.encrypted_extra = json.dumps(
        {"credentials_info": {"private_key": private_key}}
    )
    existing.sqlalchemy_uri = "bigquery://test/"
    existing.extra = "{}"
    mock_session = mocker.patch("superset.databases.schemas.db.session")
    mock_session.query.return_value.filter_by.return_value.first.return_value = existing


def _masked_bigquery_import(sqlalchemy_uri: str = "bigquery://test/") -> dict[str, Any]:
    return {
        "database_name": "test_db",
        "sqlalchemy_uri": sqlalchemy_uri,
        "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "masked_encrypted_extra": json.dumps(
            {"credentials_info": {"private_key": PASSWORD_MASK}}
        ),
        "extra": {},
        "version": "1.0.0",
    }


def test_import_schema_asks_for_a_secret_stored_as_the_mask(
    mock_bq_engine: None,
    mocker: MockerFixture,
) -> None:
    """
    An overwrite import asks for a secret whose stored value is the mask itself.

    Releases before this one saved the mask when an overwrite import had nothing
    to reveal. Revealing it hands the mask back, so without asking here the
    import reaches the ``import_database`` backstop and fails with a 500.
    """
    from superset.databases.schemas import ImportV1DatabaseSchema

    _existing_bigquery_db(mocker, private_key=PASSWORD_MASK)

    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatabaseSchema().load(_masked_bigquery_import())
    assert "$.credentials_info.private_key" in str(excinfo.value)


def test_import_schema_asks_for_secrets_when_the_connection_moves(
    mock_bq_engine: None,
    mocker: MockerFixture,
) -> None:
    """
    An overwrite import that changes where the connection points asks for every
    masked secret: ``import_database`` never reveals stored secrets onto a new
    destination, so it would otherwise store the mask and fail with a 500.
    """
    from superset.databases.schemas import ImportV1DatabaseSchema

    _existing_bigquery_db(mocker, private_key="stored-key")

    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatabaseSchema().load(
            _masked_bigquery_import(sqlalchemy_uri="bigquery://other-project/")
        )
    assert "$.credentials_info.private_key" in str(excinfo.value)


def test_ssh_tunnel_server_address_rejects_non_hostnames() -> None:
    """server_address must look like a hostname/IP, not a URL or arbitrary text."""
    from superset.databases.schemas import DatabaseSSHTunnel

    schema = DatabaseSSHTunnel()
    base = {"server_port": 22, "username": "u", "private_key": "k"}

    for address in ("10.0.0.5", "ssh.internal.example.com", "[::1]", "bastion_host"):
        schema.load({**base, "server_address": address})

    for bad in ("http://evil/", "1.2.3.4/../x", "a b", "file:///etc/passwd"):
        with pytest.raises(ValidationError):
            schema.load({**base, "server_address": bad})


def test_ssh_tunnel_credentials_load_only() -> None:
    """
    Credential fields on DatabaseSSHTunnel are accepted on input (load) but
    never serialized in output (dump).
    """
    from superset.databases.schemas import DatabaseSSHTunnel

    schema = DatabaseSSHTunnel()
    payload = {
        "server_address": "localhost",
        "server_port": 22,
        "username": "user",
        "password": "secret",  # noqa: S106
        "private_key": "PRIVATE",
        "private_key_password": "keysecret",  # noqa: S106
    }

    # Load accepts the credential fields
    loaded = schema.load(payload)
    assert loaded["password"] == "secret"  # noqa: S105
    assert loaded["private_key"] == "PRIVATE"
    assert loaded["private_key_password"] == "keysecret"  # noqa: S105

    # Dump never emits the credential fields
    dumped = schema.dump(payload)
    assert "password" not in dumped
    assert "private_key" not in dumped
    assert "private_key_password" not in dumped
    assert dumped["server_address"] == "localhost"


def test_validate_parameters_schema_accepts_server_host_key() -> None:
    """
    ``ssh_tunnel`` payloads for databases with host-key verification
    configured include ``server_host_key``; the validate schema must not
    reject it as an unknown nested field.
    """
    from superset.databases.schemas import DatabaseValidateParametersSchema

    schema = DatabaseValidateParametersSchema()
    loaded = schema.load(
        {
            "engine": "postgresql",
            "configuration_method": "dynamic_form",
            "ssh_tunnel": {
                "server_address": "ssh.example.com",
                "server_port": 22,
                "username": "user",
                "server_host_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA",
            },
        }
    )
    assert (
        loaded["ssh_tunnel"]["server_host_key"]
        == "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA"
    )


@pytest.mark.parametrize(
    "schema_name", ["DatabasePostSchema", "DatabasePutSchema", "ImportV1DatabaseSchema"]
)
@pytest.mark.parametrize(
    "engine,metric,threshold,valid",
    [
        ("bigquery", "bytes_processed", 1, True),
        ("postgresql", "total_cost", 0.125, True),
        ("postgresql", "total_cost", 2**53 - 1, True),
        ("postgresql", "total_cost", 2**53 + 1, False),
        ("postgresql", "bytes_processed", 100, False),
        ("bigquery", "total_cost", 100, False),
        ("sqlite", "total_cost", 100, False),
    ],
)
def test_warning_schema_validates_resulting_engine(
    mocker: MockerFixture,
    schema_name: str,
    engine: str,
    metric: str,
    threshold: int | float,
    valid: bool,
) -> None:
    """Create, update and import enforce the metric of the resulting engine."""
    from superset.databases import schemas

    session = mocker.patch("superset.databases.schemas.db.session")
    session.query.return_value.filter_by.return_value.first.return_value = None
    extra = {
        "query_cost_warning": {
            "enabled": True,
            "metric": metric,
            "threshold": threshold,
        }
    }
    payload = {
        "database_name": "test",
        "sqlalchemy_uri": f"{engine}://",
        "extra": extra
        if schema_name == "ImportV1DatabaseSchema"
        else json.dumps(extra),
    }
    if schema_name == "ImportV1DatabaseSchema":
        payload.update(uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", version="1.0.0")
    schema = getattr(schemas, schema_name)()
    if valid:
        result = schema.load(payload)
        assert (
            result["extra"]
            if schema_name == "ImportV1DatabaseSchema"
            else json.loads(result["extra"])
        ) == extra
    else:
        with pytest.raises(ValidationError):
            schema.load(payload)


@pytest.mark.parametrize("engine", ["bigquery", "postgresql", "sqlite"])
@pytest.mark.parametrize(
    "extra",
    [{}, {"metadata_params": {}}, {"query_cost_warning": {"enabled": False}}],
)
def test_normalize_query_cost_warning_does_not_add_rule_fields(
    engine: str, extra: dict[str, object]
) -> None:
    """Normalization validates supplied settings without supplying a rule or fields."""
    from superset.databases.schemas import normalize_query_cost_warning

    assert normalize_query_cost_warning(extra, f"{engine}://") == extra


@pytest.mark.parametrize(
    "schema_name", ["DatabasePostSchema", "DatabasePutSchema", "ImportV1DatabaseSchema"]
)
@pytest.mark.parametrize("extra", [{}, {"metadata_params": {}}])
def test_warning_schema_keeps_rule_absent(
    mocker: MockerFixture, schema_name: str, extra: dict[str, object]
) -> None:
    """An explicit extra replacement without a rule stays free of warning settings."""
    from superset.databases import schemas

    session = mocker.patch("superset.databases.schemas.db.session")
    session.query.return_value.filter_by.return_value.first.return_value = None
    payload: dict[str, object] = {
        "database_name": "test",
        "sqlalchemy_uri": "postgresql://",
        "extra": extra
        if schema_name == "ImportV1DatabaseSchema"
        else json.dumps(extra),
    }
    if schema_name == "ImportV1DatabaseSchema":
        payload.update(uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", version="1.0.0")

    result = getattr(schemas, schema_name)().load(payload)

    saved_extra = result["extra"]
    assert (
        saved_extra
        if schema_name == "ImportV1DatabaseSchema"
        else json.loads(saved_extra)
    ) == extra


@pytest.mark.parametrize(
    "schema_name", ["DatabasePostSchema", "DatabasePutSchema", "ImportV1DatabaseSchema"]
)
def test_warning_schema_keeps_omitted_extra_absent(
    mocker: MockerFixture, schema_name: str
) -> None:
    """Warning validation does not introduce extra into a request that omitted it."""
    from superset.databases import schemas

    session = mocker.patch("superset.databases.schemas.db.session")
    session.query.return_value.filter_by.return_value.first.return_value = None
    payload = {"database_name": "test", "sqlalchemy_uri": "postgresql://"}
    if schema_name == "ImportV1DatabaseSchema":
        payload.update(uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", version="1.0.0")

    assert "extra" not in getattr(schemas, schema_name)().load(payload)


@pytest.mark.parametrize(
    "schema_name", ["DatabasePostSchema", "DatabasePutSchema", "ImportV1DatabaseSchema"]
)
@pytest.mark.parametrize(
    "rule,valid",
    [
        ({"enabled": True}, True),
        ({"enabled": False, "notice": "Review this query."}, True),
        ({"enabled": True, "notice": 12}, False),
        ({"enabled": "true"}, False),
    ],
)
def test_warning_settings_delegate_fields_to_selected_check(
    mocker: MockerFixture, schema_name: str, rule: dict[str, object], valid: bool
) -> None:
    """Non-numeric checks accept opt-in without numeric fields."""
    from superset.databases import schemas
    from tests.fixtures.query_warning import MessageOnlyQueryWarningCheck

    check = MessageOnlyQueryWarningCheck()
    spec = mocker.Mock()
    spec.get_query_warning_check.return_value = check
    mocker.patch("superset.databases.schemas.get_engine_spec", return_value=spec)
    session = mocker.patch("superset.databases.schemas.db.session")
    session.query.return_value.filter_by.return_value.first.return_value = None
    extra = {"query_cost_warning": rule, "cost_estimate_enabled": False}
    payload = {
        "database_name": "test",
        "sqlalchemy_uri": "postgresql://",
        "extra": extra
        if schema_name == "ImportV1DatabaseSchema"
        else json.dumps(extra),
    }
    if schema_name == "ImportV1DatabaseSchema":
        payload.update(uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", version="1.0.0")
    if not valid:
        with pytest.raises(
            ValidationError, match="notice" if "notice" in rule else "enabled"
        ):
            getattr(schemas, schema_name)().load(payload)
        return
    result = getattr(schemas, schema_name)().load(payload)
    assert (
        result["extra"]
        if schema_name == "ImportV1DatabaseSchema"
        else json.loads(result["extra"])
    ) == extra


def _fallback_off(mocker: MockerFixture, disabled_flag: str) -> None:
    mocker.patch(
        "superset.extensions.feature_flag_manager.get_feature_flags",
        return_value={
            "EMBEDDED_CREDENTIAL_FALLBACK": True,
            "EMBEDDED_SUPERSET": True,
            disabled_flag: False,
        },
    )


@pytest.mark.parametrize(
    "disabled_flag", ["EMBEDDED_CREDENTIAL_FALLBACK", "EMBEDDED_SUPERSET"]
)
@pytest.mark.parametrize(
    "schema_name,database_id",
    [("DatabasePutSchema", 1), ("DatabaseTestConnectionSchema", None)],
)
def test_disabled_embedded_credentials_survive_unrelated_api_edits(
    mocker: MockerFixture,
    disabled_flag: str,
    schema_name: str,
    database_id: Optional[int],
) -> None:
    """
    With the fallback off, a stored credential -- even a partial import -- is
    preserved: re-saving it unchanged and testing the connection both load.
    """
    from superset.databases import schemas
    from superset.models.core import Database

    _fallback_off(mocker, disabled_flag)
    stored = json.dumps({"embedded_credentials": {"username": "embedded_svc"}})
    mocker.patch(
        "superset.databases.schemas.db.session.get",
        return_value=Database(sqlalchemy_uri="sqlite://", encrypted_extra=stored),
    )
    schema = getattr(schemas, schema_name)
    loaded = (schema(database_id=database_id) if database_id else schema()).load(
        {
            "database_name": "renamed",
            "sqlalchemy_uri": "snowflake://user:pw@account/db",
            "masked_encrypted_extra": stored,
        }
    )
    assert loaded["masked_encrypted_extra"] == stored


@pytest.mark.parametrize(
    "schema_name",
    ["DatabasePostSchema", "DatabasePutSchema", "DatabaseTestConnectionSchema"],
)
@pytest.mark.parametrize("valid", [True, False])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_api_schemas_use_the_engine_credential_validator(
    mocker: MockerFixture, schema_name: str, valid: bool
) -> None:
    """Save and test endpoints accept the same credential shapes as execution."""
    from superset.databases import schemas
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import Database

    class TokenEngineSpec(SqliteEngineSpec):
        @classmethod
        def validate_embedded_credentials(
            cls, credentials: Any
        ) -> dict[str, str] | None:
            if isinstance(credentials, dict) and credentials.get("token"):
                return credentials
            return None

    mocker.patch.object(Database, "get_db_engine_spec", return_value=TokenEngineSpec)
    credentials = (
        {"token": "engine-token"} if valid else {"username": "svc", "password": "pw"}
    )
    payload = {
        "database_name": "test_db",
        "sqlalchemy_uri": "sqlite://",
        "masked_encrypted_extra": json.dumps({"embedded_credentials": credentials}),
    }
    schema = getattr(schemas, schema_name)()
    if valid:
        assert (
            schema.load(payload)["masked_encrypted_extra"]
            == payload["masked_encrypted_extra"]
        )
    else:
        with pytest.raises(ValidationError) as excinfo:
            schema.load(payload)
        assert "masked_encrypted_extra" in excinfo.value.messages


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_partial_update_uses_the_stored_engine_credential_validator(
    mocker: MockerFixture,
) -> None:
    """An update without a URI still validates with the connection's engine."""
    from superset.databases.schemas import DatabasePutSchema
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import Database

    database = Database(sqlalchemy_uri="sqlite://")
    mocker.patch("superset.databases.schemas.db.session.get", return_value=database)
    validator = mocker.patch.object(
        SqliteEngineSpec, "validate_embedded_credentials", return_value={"token": "t"}
    )
    payload = {
        "masked_encrypted_extra": json.dumps({"embedded_credentials": {"token": "t"}})
    }
    DatabasePutSchema(database_id=1).load(payload)
    validator.assert_called_with({"token": "t"})


@pytest.mark.parametrize(
    "credentials",
    [
        "not json",
        "[]",
        "42",
        [],
        False,
        0,
        '{"username": "embedded_svc", "password": "pw"}',
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_api_rejects_malformed_embedded_credentials(credentials: Any) -> None:
    """Valid outer JSON must not hide a malformed credential value."""
    from superset.databases.schemas import DatabasePostSchema

    with pytest.raises(ValidationError) as excinfo:
        DatabasePostSchema().load(
            {
                "database_name": "test_db",
                "masked_encrypted_extra": json.dumps(
                    {"embedded_credentials": credentials}
                ),
            }
        )
    assert "masked_encrypted_extra" in excinfo.value.messages


_CLIENT = {
    "id": "client",
    "secret": "secret",
    "scope": "refresh_token",
    "authorization_request_uri": "https://oauth.example/authorize",
    "token_request_uri": "https://oauth.example/token",
}
_CREDENTIALS = {"username": "embedded_svc", "password": "embedded_pw"}


@pytest.mark.parametrize(
    "impersonate_user,client,global_client,credentials,expect_error",
    [
        # Impersonation off -> every viewer on the base account.
        (False, _CLIENT, False, _CREDENTIALS, True),
        # No OAuth2 client -> the credential never applies.
        (True, None, False, _CREDENTIALS, True),
        (True, _CLIENT, False, _CREDENTIALS, False),
        # A deployment-wide client counts as OAuth2 on the connection.
        (True, None, True, _CREDENTIALS, False),
        # A cleared credential is "no credential", wherever it is saved.
        (False, None, False, {"username": "", "password": ""}, False),
        # A blank client is no client, so impersonation alone can't
        # make the credential apply.
        (True, {**_CLIENT, "id": "", "secret": ""}, False, _CREDENTIALS, True),
        (True, {**_CLIENT, "secret": "  "}, False, _CREDENTIALS, True),
        (True, {**_CLIENT, "id": ""}, False, _CREDENTIALS, True),
        # A stored secret comes back masked on edit and still counts.
        (True, {**_CLIENT, "secret": "XXXXXXXXXX"}, False, _CREDENTIALS, False),
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_credentials_need_oauth2_and_impersonation(
    mocker: MockerFixture,
    impersonate_user: bool,
    client: Optional[dict[str, str]],
    global_client: bool,
    credentials: dict[str, str],
    expect_error: bool,
) -> None:
    """A credential that could never apply is refused instead of saved."""
    from flask import current_app

    from superset.databases.schemas import DatabasePostSchema
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    mocker.patch.object(SqliteEngineSpec, "supports_embedded_credential_fallback", True)
    mocker.patch.object(SqliteEngineSpec, "supports_oauth2", True)
    mocker.patch.dict(
        current_app.config,
        {"DATABASE_OAUTH2_CLIENTS": {"SQLite": _CLIENT} if global_client else {}},
    )
    extra: dict[str, Any] = {"embedded_credentials": credentials}
    if client:
        extra["oauth2_client_info"] = client
    payload = {
        "database_name": "test_db",
        "sqlalchemy_uri": "sqlite://",
        "impersonate_user": impersonate_user,
        "masked_encrypted_extra": json.dumps(extra),
    }

    if expect_error:
        with pytest.raises(ValidationError) as excinfo:
            DatabasePostSchema().load(payload)
        assert "Impersonate logged in user" in str(excinfo.value.messages)
    else:
        DatabasePostSchema().load(payload)


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_credentials_requirement_skips_engines_without_the_fallback() -> None:
    """On an engine that has not opted in the credential is inert; not refused."""
    from superset.databases.schemas import DatabasePostSchema

    DatabasePostSchema().load(
        {
            "database_name": "test_db",
            "sqlalchemy_uri": "sqlite://",
            "impersonate_user": False,
            "masked_encrypted_extra": json.dumps(
                {"embedded_credentials": _CREDENTIALS}
            ),
        }
    )


def _pem(passphrase: str) -> str:
    """A freshly generated RSA private key, PEM-encoded under ``passphrase``."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    return (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(passphrase.encode()),
        )
        .decode()
    )


def _snowflake_keypair_payload(body: str, passphrase: str) -> dict[str, Any]:
    return {
        "database_name": "test_db",
        "sqlalchemy_uri": "snowflake://base_user@xy12345/db",
        "impersonate_user": True,
        "masked_encrypted_extra": json.dumps(
            {
                "oauth2_client_info": _CLIENT,
                "embedded_credentials": {
                    "username": "embedded_svc",
                    "auth_method": "keypair",
                    "privatekey_body": body,
                    "privatekey_pass": passphrase,
                },
            }
        ),
    }


@pytest.mark.parametrize(
    "body, passphrase, expect_error",
    [
        ("right", "key passphrase", False),
        ("right", "wrong passphrase", True),
        ("not a PEM key", "key passphrase", True),
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_an_unreadable_embedded_key_is_refused_at_save(
    body: str, passphrase: str, expect_error: bool
) -> None:
    """A key pair that cannot be decoded is refused when saved."""
    from superset.databases.schemas import DatabasePostSchema

    pem = _pem("key passphrase") if body == "right" else body
    payload = _snowflake_keypair_payload(pem, passphrase)

    if not expect_error:
        DatabasePostSchema().load(payload)
        return
    with pytest.raises(ValidationError) as excinfo:
        DatabasePostSchema().load(payload)
    messages = str(excinfo.value.messages)
    assert "private key could not be read" in messages
    assert passphrase not in messages
    assert all(line not in messages for line in pem.splitlines()[1:-1] or [pem])


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_an_unreadable_embedded_key_in_a_json_string_is_refused_at_save() -> None:
    """
    A credential nested as a JSON string is refused at save without echoing it.

    Saving stores the value as sent and query time refuses a string, so the save
    is refused as incomplete before the key itself is checked.
    """
    from superset.databases.schemas import DatabasePostSchema

    pem = _pem("key passphrase")
    payload = _snowflake_keypair_payload(pem, "wrong passphrase")
    extra = json.loads(payload["masked_encrypted_extra"])
    extra["embedded_credentials"] = json.dumps(extra["embedded_credentials"])
    payload["masked_encrypted_extra"] = json.dumps(extra)

    with pytest.raises(ValidationError) as excinfo:
        DatabasePostSchema().load(payload)
    messages = str(excinfo.value.messages)
    assert "invalid or incomplete" in messages
    assert "wrong passphrase" not in messages
    assert all(line not in messages for line in pem.splitlines()[1:-1])


@pytest.mark.parametrize(
    "new_passphrase, expect_error",
    [("XXXXXXXXXX", False), ("key passphrase", False), ("wrong passphrase", True)],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_an_edit_checks_the_embedded_key_against_its_stored_secrets(
    mocker: MockerFixture, new_passphrase: str, expect_error: bool
) -> None:
    """
    An edit sends an unchanged key and passphrase masked. They are restored from
    the stored connection before the key is checked, so an untouched credential
    still saves and a new passphrase is checked against the stored key.
    """
    from superset.databases.schemas import DatabasePutSchema
    from superset.models.core import Database

    saved = _snowflake_keypair_payload(_pem("key passphrase"), "key passphrase")
    stored = Database(
        sqlalchemy_uri=saved["sqlalchemy_uri"],
        impersonate_user=True,
        encrypted_extra=saved["masked_encrypted_extra"],
    )
    mocker.patch("superset.databases.schemas.db.session.get", return_value=stored)
    payload = _snowflake_keypair_payload("XXXXXXXXXX", new_passphrase)
    del payload["database_name"], payload["sqlalchemy_uri"]

    if expect_error:
        with pytest.raises(ValidationError) as excinfo:
            DatabasePutSchema(database_id=1).load(payload)
        assert "private key could not be read" in str(excinfo.value.messages)
    else:
        DatabasePutSchema(database_id=1).load(payload)


@pytest.mark.parametrize("stored_impersonate_user", [True, False])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_embedded_credentials_requirement_uses_stored_impersonation_on_update(
    mocker: MockerFixture, stored_impersonate_user: bool
) -> None:
    """An update that omits impersonate_user is judged by the stored setting."""
    from superset.databases.schemas import DatabasePutSchema
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import Database

    mocker.patch.object(SqliteEngineSpec, "supports_embedded_credential_fallback", True)
    stored = Database(
        sqlalchemy_uri="sqlite://", impersonate_user=stored_impersonate_user
    )
    mocker.patch("superset.databases.schemas.db.session.get", return_value=stored)
    payload = {
        "masked_encrypted_extra": json.dumps(
            {"embedded_credentials": _CREDENTIALS, "oauth2_client_info": _CLIENT}
        )
    }

    if stored_impersonate_user:
        DatabasePutSchema(database_id=1).load(payload)
    else:
        with pytest.raises(ValidationError):
            DatabasePutSchema(database_id=1).load(payload)


@pytest.mark.parametrize(
    "stored_encrypted_extra",
    [None, json.dumps({"oauth2_client_info": {"id": "client"}})],
)
def test_import_schema_asks_for_masks_an_existing_db_cannot_reveal(
    mocker: MockerFixture, stored_encrypted_extra: Optional[str]
) -> None:
    """
    Overwriting a connection asks for secrets it has no stored value for.

    A connection promoted by a dashboard bundle exists without its OAuth2 client
    or embedded credential. Importing its database export over it used to store
    the mask itself as the secret (QA OEF-SECRET-04).
    """
    from superset.databases.schemas import ImportV1DatabaseSchema
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    existing = mocker.MagicMock()
    existing.db_engine_spec = SqliteEngineSpec
    existing.encrypted_extra = stored_encrypted_extra
    mock_session = mocker.patch("superset.databases.schemas.db.session")
    mock_session.query.return_value.filter_by.return_value.first.return_value = existing

    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatabaseSchema().load(
            {
                "database_name": "promoted",
                "sqlalchemy_uri": "sqlite://",
                "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "masked_encrypted_extra": json.dumps(
                    {
                        "oauth2_client_info": {"id": "client", "secret": "XXXXXXXXXX"},
                        "embedded_credentials": {
                            "username": "svc",
                            "password": "XXXXXXXXXX",
                        },
                    }
                ),
                "extra": {},
                "version": "1.0.0",
            }
        )

    messages = str(excinfo.value.messages)
    assert "$.oauth2_client_info.secret" in messages
    assert "$.embedded_credentials.password" in messages


@pytest.mark.parametrize(
    "changed_field, stored_secret, expect_prompt",
    [
        (None, "stored-secret", False),
        ("authorization_request_uri", "stored-secret", True),
        ("token_request_uri", "stored-secret", True),
        ("redirect_uri", "stored-secret", True),
        ("token_request_uri", "", False),
    ],
)
def test_import_schema_asks_for_oauth2_secret_when_an_endpoint_changes(
    mocker: MockerFixture,
    changed_field: Optional[str],
    stored_secret: str,
    expect_prompt: bool,
) -> None:
    """
    Overwriting a connection asks for the OAuth2 client secret when the bundle
    changes an OAuth2 endpoint, as the update API requires a new secret then.
    """
    from superset.databases.schemas import ImportV1DatabaseSchema
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    client: dict[str, str] = {
        "id": "client",
        "secret": stored_secret,
        "authorization_request_uri": "https://idp.example.com/authorize",
        "token_request_uri": "https://idp.example.com/token",
        "redirect_uri": "https://superset.example.com/api/v1/database/oauth2/",
    }
    incoming: dict[str, str] = {**client, "secret": "XXXXXXXXXX"}
    if changed_field:
        incoming[changed_field] = "https://other.example.com/x"
    existing = mocker.MagicMock()
    existing.db_engine_spec = SqliteEngineSpec
    existing.sqlalchemy_uri = "sqlite://"
    existing.extra = "{}"
    existing.encrypted_extra = json.dumps({"oauth2_client_info": client})
    mock_session = mocker.patch("superset.databases.schemas.db.session")
    mock_session.query.return_value.filter_by.return_value.first.return_value = existing
    mocker.patch(
        "superset.databases.schemas.security_manager.can_access", return_value=True
    )

    payload: dict[str, Any] = {
        "database_name": "existing",
        "sqlalchemy_uri": "sqlite://",
        "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "masked_encrypted_extra": json.dumps({"oauth2_client_info": incoming}),
        "extra": {},
        "version": "1.0.0",
    }

    if not expect_prompt:
        ImportV1DatabaseSchema().load(payload)
        return
    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatabaseSchema().load(payload)
    assert "$.oauth2_client_info.secret" in str(excinfo.value.messages)


def _stored_connection(
    mocker: MockerFixture,
    *,
    credentials: Optional[dict[str, str]] = _CREDENTIALS,
    impersonate_user: bool = True,
    client: Optional[dict[str, str]] = _CLIENT,
) -> "Database":
    """A stored per-user OAuth2 connection, optionally carrying a guest credential."""
    from superset.db_engine_specs.sqlite import SqliteEngineSpec
    from superset.models.core import Database

    mocker.patch.object(SqliteEngineSpec, "supports_embedded_credential_fallback", True)
    extra: dict[str, Any] = {}
    if client is not None:
        extra["oauth2_client_info"] = client
    if credentials is not None:
        extra["embedded_credentials"] = credentials
    stored = Database(
        sqlalchemy_uri="sqlite://",
        impersonate_user=impersonate_user,
        encrypted_extra=json.dumps(extra),
    )
    mocker.patch("superset.databases.schemas.db.session.get", return_value=stored)
    return stored


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_turning_impersonation_off_is_refused_while_a_credential_is_stored(
    mocker: MockerFixture,
) -> None:
    """
    The API must refuse what the dialog refuses. An update that turns
    impersonation off without resending Secure Extra keeps the stored credential
    attached, and every embedded viewer would then run as the base account.
    """
    from superset.databases.schemas import DatabasePutSchema

    _stored_connection(mocker)

    with pytest.raises(ValidationError) as excinfo:
        DatabasePutSchema(database_id=1).load({"impersonate_user": False})

    assert "impersonate_user" in excinfo.value.messages
    assert "Clear the embedded credentials" in str(excinfo.value.messages)


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_keeping_impersonation_on_with_a_blank_stored_client_names_the_client(
    mocker: MockerFixture,
) -> None:
    """
    A credential stored beside a blank OAuth2 client (saved before a blank client
    counted as none) is stranded with impersonation still on. Re-applying
    ``impersonate_user: true`` is refused, but over the client, not as if
    impersonation were being turned off.
    """
    from superset.databases.schemas import DatabasePutSchema

    _stored_connection(mocker, client={"id": "", "secret": ""})

    with pytest.raises(ValidationError) as excinfo:
        DatabasePutSchema(database_id=1).load({"impersonate_user": True})

    assert "masked_encrypted_extra" in excinfo.value.messages
    assert "impersonate_user" not in excinfo.value.messages
    assert "Configure OAuth2 client information" in str(excinfo.value.messages)


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"impersonate_user": False}, id="impersonation-only"),
        pytest.param(
            {"impersonate_user": False, "database_name": "renamed"},
            id="with-an-unrelated-edit",
        ),
        pytest.param(
            {
                "impersonate_user": False,
                "masked_encrypted_extra": json.dumps(
                    {
                        "oauth2_client_info": _CLIENT,
                        "embedded_credentials": _CREDENTIALS,
                    }
                ),
            },
            id="resending-the-credential",
        ),
        pytest.param(
            {
                "masked_encrypted_extra": json.dumps(
                    {"embedded_credentials": _CREDENTIALS}
                ),
            },
            id="dropping-the-oauth2-client",
        ),
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_no_update_strands_a_stored_credential(
    mocker: MockerFixture, payload: dict[str, Any]
) -> None:
    """
    However the update is shaped, it cannot leave a credential on a connection
    without impersonation or without an OAuth2 client.
    """
    from superset.databases.schemas import DatabasePutSchema

    _stored_connection(mocker)

    with pytest.raises(ValidationError):
        DatabasePutSchema(database_id=1).load(payload)


@pytest.mark.parametrize(
    "payload",
    [
        # Clearing the credential in the same save is the way out.
        pytest.param(
            {
                "impersonate_user": False,
                "masked_encrypted_extra": json.dumps({"oauth2_client_info": _CLIENT}),
            },
            id="clearing-the-credential",
        ),
        pytest.param(
            {
                "impersonate_user": False,
                "masked_encrypted_extra": json.dumps(
                    {"embedded_credentials": {"username": "", "password": ""}}
                ),
            },
            id="blanking-the-credential",
        ),
        pytest.param({"impersonate_user": True}, id="impersonation-kept-on"),
        pytest.param({"database_name": "renamed"}, id="unrelated-edit"),
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_impersonation_updates_that_leave_no_stranded_credential_are_allowed(
    mocker: MockerFixture, payload: dict[str, Any]
) -> None:
    from superset.databases.schemas import DatabasePutSchema

    _stored_connection(mocker)

    DatabasePutSchema(database_id=1).load(payload)


@pytest.mark.parametrize(
    "credentials",
    [
        pytest.param(None, id="no-stored-credential"),
        pytest.param({"username": "", "password": ""}, id="cleared-credential"),
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_turning_impersonation_off_is_allowed_without_a_stored_credential(
    mocker: MockerFixture, credentials: Optional[dict[str, str]]
) -> None:
    from superset.databases.schemas import DatabasePutSchema

    _stored_connection(mocker, credentials=credentials)

    DatabasePutSchema(database_id=1).load({"impersonate_user": False})


@pytest.mark.parametrize(
    "disabled_flag", ["EMBEDDED_CREDENTIAL_FALLBACK", "EMBEDDED_SUPERSET"]
)
def test_turning_impersonation_off_is_allowed_with_the_fallback_off(
    mocker: MockerFixture, disabled_flag: str
) -> None:
    """With the fallback off a stored credential is inert and must not block edits."""
    from superset.databases.schemas import DatabasePutSchema

    mocker.patch(
        "superset.extensions.feature_flag_manager.get_feature_flags",
        return_value={
            "EMBEDDED_CREDENTIAL_FALLBACK": True,
            "EMBEDDED_SUPERSET": True,
            disabled_flag: False,
        },
    )
    _stored_connection(mocker)

    DatabasePutSchema(database_id=1).load({"impersonate_user": False})


@pytest.mark.parametrize("encrypted_extra", ["null", "[1]", ""])
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_a_stored_secure_extra_without_an_object_carries_no_credential(
    mocker: MockerFixture, encrypted_extra: str
) -> None:
    from superset.databases.schemas import DatabasePutSchema

    stored: Database = _stored_connection(mocker)
    stored.encrypted_extra = encrypted_extra

    DatabasePutSchema(database_id=1).load({"impersonate_user": False})


_FALLBACK_OFF_MESSAGE = "can't be added or changed while the embedded credential"


@pytest.mark.parametrize(
    "disabled_flag", ["EMBEDDED_CREDENTIAL_FALLBACK", "EMBEDDED_SUPERSET"]
)
@pytest.mark.parametrize(
    "credentials",
    [
        pytest.param(_CREDENTIALS, id="complete"),
        pytest.param({"username": "EMBED_VIEWER"}, id="half-filled"),
    ],
)
def test_a_new_credential_is_refused_while_the_fallback_is_off(
    mocker: MockerFixture, disabled_flag: str, credentials: dict[str, str]
) -> None:
    """
    Nothing validates a credential while the fallback is off, and one
    stored then goes live unchecked when the fallback is turned on.
    """
    from superset.databases.schemas import DatabasePostSchema

    _fallback_off(mocker, disabled_flag)

    with pytest.raises(ValidationError) as excinfo:
        DatabasePostSchema().load(
            {
                "database_name": "test_db",
                "sqlalchemy_uri": "sqlite://",
                "masked_encrypted_extra": json.dumps(
                    {"embedded_credentials": credentials}
                ),
            }
        )

    assert "masked_encrypted_extra" in excinfo.value.messages
    assert _FALLBACK_OFF_MESSAGE in str(excinfo.value.messages)


@pytest.mark.parametrize(
    "stored_credentials",
    [
        pytest.param(None, id="added"),
        pytest.param(_CREDENTIALS, id="changed"),
    ],
)
def test_adding_or_changing_a_credential_is_refused_while_the_fallback_is_off(
    mocker: MockerFixture, stored_credentials: Optional[dict[str, str]]
) -> None:
    """The M3 repro: a non-impersonating connection given a credential by PUT."""
    from superset.databases.schemas import DatabasePutSchema

    _fallback_off(mocker, "EMBEDDED_CREDENTIAL_FALLBACK")
    _stored_connection(
        mocker, credentials=stored_credentials, impersonate_user=False, client=None
    )

    with pytest.raises(ValidationError) as excinfo:
        DatabasePutSchema(database_id=1).load(
            {
                "masked_encrypted_extra": json.dumps(
                    {"embedded_credentials": {"username": "EMBED_VIEWER"}}
                )
            }
        )

    assert _FALLBACK_OFF_MESSAGE in str(excinfo.value.messages)


@pytest.mark.parametrize(
    "payload",
    [
        # What the dialog loads and posts back: the secret comes back masked.
        pytest.param(
            {
                "masked_encrypted_extra": json.dumps(
                    {
                        "oauth2_client_info": {**_CLIENT, "secret": "XXXXXXXXXX"},
                        "embedded_credentials": {
                            **_CREDENTIALS,
                            "password": "XXXXXXXXXX",
                        },
                    }
                ),
                "database_name": "renamed",
            },
            id="masked-round-trip",
        ),
        pytest.param(
            {
                "masked_encrypted_extra": json.dumps(
                    {
                        "oauth2_client_info": _CLIENT,
                        "embedded_credentials": _CREDENTIALS,
                    }
                ),
                "impersonate_user": False,
            },
            id="unchanged-with-other-edits",
        ),
        pytest.param({"impersonate_user": False}, id="no-secure-extra"),
        pytest.param(
            {"masked_encrypted_extra": json.dumps({"oauth2_client_info": _CLIENT})},
            id="cleared",
        ),
        pytest.param(
            {
                "masked_encrypted_extra": json.dumps(
                    {"embedded_credentials": {"username": "", "password": ""}}
                )
            },
            id="blanked",
        ),
    ],
)
def test_a_stored_credential_is_left_alone_while_the_fallback_is_off(
    mocker: MockerFixture, payload: dict[str, Any]
) -> None:
    """
    With the fallback off, the stored credential and the
    edits around it keep working, so turning the fallback back on restores it.
    """
    from superset.databases.schemas import DatabasePutSchema

    _fallback_off(mocker, "EMBEDDED_CREDENTIAL_FALLBACK")
    _stored_connection(mocker)

    DatabasePutSchema(database_id=1).load(payload)


def test_a_new_connection_without_a_credential_loads_while_the_fallback_is_off(
    mocker: MockerFixture,
) -> None:
    from superset.databases.schemas import DatabasePostSchema

    _fallback_off(mocker, "EMBEDDED_CREDENTIAL_FALLBACK")

    DatabasePostSchema().load(
        {
            "database_name": "test_db",
            "sqlalchemy_uri": "sqlite://",
            "masked_encrypted_extra": json.dumps(
                {"embedded_credentials": {"auth_method": "password"}}
            ),
        }
    )


@pytest.mark.parametrize(
    "value, present",
    [
        (None, False),
        ("", False),
        ({}, False),
        ({"auth_method": "keypair"}, False),
        ({"username": "  ", "password": ""}, False),
        ({"username": "svc"}, True),
        (_CREDENTIALS, True),
        ([], True),
        ("not json", True),
    ],
)
def test_embedded_credentials_present(value: Any, present: bool) -> None:
    from superset.databases.utils import embedded_credentials_present

    assert embedded_credentials_present(value) is present


@pytest.mark.parametrize(
    "stored_credentials,refused",
    [
        ({"username": "embedded_svc"}, True),
        ({"username": "embedded_svc", "password": PASSWORD_MASK}, True),
        ({"username": "embedded_svc", "password": "stored"}, False),
    ],
)
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_masked_embedded_secret_needs_a_stored_value(
    mocker: MockerFixture, stored_credentials: dict[str, str], refused: bool
) -> None:
    """A mask with nothing stored behind it would be saved as the credential."""
    from superset.databases.schemas import DatabasePutSchema
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
    from superset.models.core import Database

    mocker.patch.object(Database, "db_engine_spec", new=SnowflakeEngineSpec)
    database = Database(
        sqlalchemy_uri="snowflake://svc@account/db",
        impersonate_user=True,
        encrypted_extra=json.dumps({"embedded_credentials": stored_credentials}),
    )
    mocker.patch("superset.databases.schemas.db.session.get", return_value=database)
    payload = {
        "masked_encrypted_extra": json.dumps(
            {
                "oauth2_client_info": {"id": "client", "secret": "secret"},
                "embedded_credentials": {
                    "username": "embedded_svc",
                    "password": PASSWORD_MASK,
                },
            }
        ),
    }

    if not refused:
        DatabasePutSchema(database_id=1).load(payload)
        return
    with pytest.raises(ValidationError, match="invalid or incomplete"):
        DatabasePutSchema(database_id=1).load(payload)


@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_test_connection_leaves_masks_to_the_command() -> None:
    """
    The schema has no `database_id` to reveal a mask with, and saves nothing, so
    testing a saved connection must not refuse the mask the dialog sends back.
    """
    from superset.databases.schemas import (
        DatabasePostSchema,
        DatabaseTestConnectionSchema,
    )

    payload = {
        "database_name": "test_db",
        "sqlalchemy_uri": "snowflake://svc@account/db",
        "impersonate_user": True,
        "masked_encrypted_extra": json.dumps(
            {
                "oauth2_client_info": _CLIENT,
                "embedded_credentials": {
                    "username": "embedded_svc",
                    "password": PASSWORD_MASK,
                },
            }
        ),
    }

    DatabaseTestConnectionSchema().load(payload)
    with pytest.raises(ValidationError, match="invalid or incomplete"):
        DatabasePostSchema().load(payload)


def test_import_schema_checks_masks_with_the_incoming_engine(
    mock_bq_engine: None,
    mocker: MockerFixture,
) -> None:
    """An overwrite moving to another engine is checked against that engine's paths."""
    from superset.databases.schemas import ImportV1DatabaseSchema
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    existing = mocker.MagicMock()
    existing.db_engine_spec = SqliteEngineSpec
    existing.encrypted_extra = None
    existing.sqlalchemy_uri = "sqlite://"
    existing.extra = "{}"
    mock_session = mocker.patch("superset.databases.schemas.db.session")
    mock_session.query.return_value.filter_by.return_value.first.return_value = existing

    with pytest.raises(ValidationError, match="credentials_info.private_key"):
        ImportV1DatabaseSchema().load(
            {
                "database_name": "test_db",
                "sqlalchemy_uri": "bigquery://test/",
                "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "masked_encrypted_extra": json.dumps(
                    {"credentials_info": {"private_key": PASSWORD_MASK}}
                ),
                "extra": {},
                "version": "1.0.0",
            }
        )


@pytest.mark.parametrize("schema_name", ["DatabasePostSchema", "DatabasePutSchema"])
def test_databricks_form_clear_catalog_removes_legacy_override(
    schema_name: str,
) -> None:
    """Both create and update normalize cleared fields before persisting extra."""
    from superset.databases import schemas

    schema = getattr(schemas, schema_name)()
    payload = schema.load(
        {
            "database_name": "Databricks",
            "configuration_method": "dynamic_form",
            "engine": "databricks",
            "driver": "databricks-sql-python",
            "parameters": {
                "host": "host",
                "port": 443,
                "access_token": "test-token",
                "default_schema": "default",
                "http_path_field": "/legacy",
                "default_catalog": "",
            },
            "extra": json.dumps(
                {
                    "engine_params": {
                        "connect_args": {"catalog": "old", "http_path": "/legacy"}
                    }
                }
            ),
        }
    )
    args = json.loads(payload["extra"])["engine_params"]["connect_args"]
    assert "catalog" not in args
    assert args["http_path"] == "/legacy"


def _existing_connection_with_secure_extra(
    mocker: MockerFixture,
    stored: dict[str, Any],
    can_write: bool = True,
) -> None:
    """Make the import schema find a connection storing this Secure Extra."""
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    existing = mocker.MagicMock()
    existing.db_engine_spec = SnowflakeEngineSpec
    existing.encrypted_extra = json.dumps(stored)
    existing.sqlalchemy_uri = "snowflake://account/db"
    existing.extra = "{}"
    mock_session = mocker.patch("superset.databases.schemas.db.session")
    mock_session.query.return_value.filter_by.return_value.first.return_value = existing
    mocker.patch(
        "superset.databases.schemas.security_manager.can_access",
        return_value=can_write,
    )


def _masked_snowflake_import(
    masked: dict[str, Any], sqlalchemy_uri: str = "snowflake://account/db"
) -> dict[str, Any]:
    return {
        "database_name": "shared",
        "sqlalchemy_uri": sqlalchemy_uri,
        "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "masked_encrypted_extra": json.dumps(masked),
        "extra": {},
        "version": "1.0.0",
    }


@pytest.mark.parametrize(
    "sqlalchemy_uri",
    ["snowflake://account/db", "snowflake://elsewhere/db"],
)
def test_import_schema_asks_nothing_of_a_role_that_cannot_write_databases(
    mocker: MockerFixture, sqlalchemy_uri: str
) -> None:
    """
    `import_database` leaves the connection alone without `can_write` on Database,
    so a secret asked for here would be dropped, even for a bundle that moves it.
    """
    from superset.databases.schemas import ImportV1DatabaseSchema

    _existing_connection_with_secure_extra(mocker, {}, can_write=False)

    ImportV1DatabaseSchema().load(
        _masked_snowflake_import(
            {"oauth2_client_info": {"id": "client", "secret": PASSWORD_MASK}},
            sqlalchemy_uri,
        )
    )


@pytest.mark.parametrize(
    "stored,incoming,expected",
    [
        (
            {"oauth2_client_info": {"id": "prod", "secret": "prod-secret"}},
            {"oauth2_client_info": {"id": "staging", "secret": PASSWORD_MASK}},
            ["$.oauth2_client_info.secret"],
        ),
        (
            {"embedded_credentials": {"username": "prod", "password": "prod-pw"}},
            {
                "embedded_credentials": {
                    "username": "staging",
                    "password": PASSWORD_MASK,
                }
            },
            ["$.embedded_credentials.password"],
        ),
        (
            {
                "embedded_credentials": {
                    "username": "prod",
                    "privatekey_body": "prod-key",
                    "privatekey_pass": "prod-pass",
                }
            },
            {
                "embedded_credentials": {
                    "username": "staging",
                    "privatekey_body": PASSWORD_MASK,
                    "privatekey_pass": PASSWORD_MASK,
                }
            },
            [
                "$.embedded_credentials.privatekey_body",
                "$.embedded_credentials.privatekey_pass",
            ],
        ),
        # A stored block naming nobody cannot vouch for the one in the file.
        (
            {"oauth2_client_info": {"secret": "stored"}},
            {"oauth2_client_info": {"id": "staging", "secret": PASSWORD_MASK}},
            ["$.oauth2_client_info.secret"],
        ),
    ],
)
def test_import_schema_asks_for_a_secret_when_the_file_names_someone_else(
    mocker: MockerFixture,
    stored: dict[str, Any],
    incoming: dict[str, Any],
    expected: list[str],
) -> None:
    """Instances sharing a connection must not end up with each other's pairs."""
    from superset.databases.schemas import ImportV1DatabaseSchema

    _existing_connection_with_secure_extra(mocker, stored)

    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatabaseSchema().load(_masked_snowflake_import(incoming))
    assert all(path in str(excinfo.value.messages) for path in expected)


@pytest.mark.parametrize(
    "incoming",
    [
        {"oauth2_client_info": {"id": "client", "secret": PASSWORD_MASK}},
        # Hand-written: nothing to compare, and nothing mispaired by revealing.
        {"oauth2_client_info": {"secret": PASSWORD_MASK}},
    ],
)
def test_import_schema_reveals_a_secret_for_the_same_identity(
    mocker: MockerFixture, incoming: dict[str, Any]
) -> None:
    from superset.databases.schemas import ImportV1DatabaseSchema

    _existing_connection_with_secure_extra(
        mocker, {"oauth2_client_info": {"id": "client", "secret": "stored"}}
    )

    ImportV1DatabaseSchema().load(_masked_snowflake_import(incoming))


def test_import_schema_reveals_a_stored_null_secret(mocker: MockerFixture) -> None:
    """An archived export masks an optional passphrase the key never had."""
    from superset.databases.schemas import ImportV1DatabaseSchema

    _existing_connection_with_secure_extra(
        mocker,
        {"auth_params": {"privatekey_body": "key", "privatekey_pass": None}},
    )

    ImportV1DatabaseSchema().load(
        _masked_snowflake_import(
            {
                "auth_params": {
                    "privatekey_body": PASSWORD_MASK,
                    "privatekey_pass": PASSWORD_MASK,
                }
            }
        )
    )


_KEYS_THAT_ARE_NOT_JSONPATH = pytest.mark.parametrize(
    "key",
    ["a b", 'a"b', "a&b", "`parent`", "a.b", "*"],
    ids=["space", "quote", "ampersand", "backticks", "dot", "star"],
)


@_KEYS_THAT_ARE_NOT_JSONPATH
@pytest.mark.parametrize("stored_value", [None, "stored"])
def test_import_schema_handles_masked_key_that_is_not_a_jsonpath(
    mocker: MockerFixture, key: str, stored_value: Optional[str]
) -> None:
    """
    Overwriting a connection with a masked Secure Extra key whose name isn't
    valid JSONPath asks for its value when nothing is stored for it, and loads
    when a value is stored.
    """
    from superset.databases.schemas import ImportV1DatabaseSchema
    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    existing = mocker.MagicMock()
    existing.db_engine_spec = SqliteEngineSpec
    existing.sqlalchemy_uri = "sqlite://"
    existing.extra = "{}"
    existing.encrypted_extra = json.dumps(
        {"other": "x"} if stored_value is None else {key: stored_value}
    )
    mock_session = mocker.patch("superset.databases.schemas.db.session")
    mock_session.query.return_value.filter_by.return_value.first.return_value = existing

    config = {
        "database_name": "test_db",
        "sqlalchemy_uri": "sqlite://",
        "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "masked_encrypted_extra": json.dumps({key: PASSWORD_MASK}),
        "extra": {},
        "version": "1.0.0",
    }

    if stored_value is None:
        with pytest.raises(ValidationError) as excinfo:
            ImportV1DatabaseSchema().load(config)
        # A key named `*` is reported as `$.*`, the same text as the catch-all
        # path the base engine spec declares, so it picks up that path's label.
        label = " (Encrypted Extra)" if key == "*" else ""
        assert excinfo.value.messages == {
            "_schema": [
                f"Must provide value for masked_encrypted_extra field: $.{key}{label}"
            ]
        }
    else:
        ImportV1DatabaseSchema().load(config)


@_KEYS_THAT_ARE_NOT_JSONPATH
@with_feature_flags(EMBEDDED_CREDENTIAL_FALLBACK=True, EMBEDDED_SUPERSET=True)
def test_update_schema_accepts_masked_key_that_is_not_a_jsonpath(
    mocker: MockerFixture, key: str
) -> None:
    """
    Updating a connection that stores an embedded credential, with a masked
    Secure Extra key whose name isn't valid JSONPath next to it, loads: the key
    is outside the credential, so the credential check has nothing to refuse.
    """
    from superset.databases.schemas import DatabasePutSchema

    _stored_connection(mocker)
    payload = {
        "masked_encrypted_extra": json.dumps(
            {
                "oauth2_client_info": _CLIENT,
                "embedded_credentials": _CREDENTIALS,
                key: PASSWORD_MASK,
            }
        ),
    }

    loaded = DatabasePutSchema(database_id=1).load(payload)

    assert loaded["masked_encrypted_extra"] == payload["masked_encrypted_extra"]
