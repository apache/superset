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
from pytest_mock import MockerFixture

from superset.commands.database.exceptions import (
    ValidatorSQL400Error,
    ValidatorSQLError,
)
from superset.commands.database.validate_sql import ValidateSQLCommand
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetSyntaxErrorException,
    SupersetTemplateException,
)
from superset.jinja_context import UndefinedTemplateFunctionException
from superset.sql_validators.base import SQLValidationAnnotation


@pytest.fixture
def mock_database(mocker: MockerFixture) -> MagicMock:
    """Create a mock database with a Presto engine."""
    database = mocker.MagicMock()
    database.id = 1
    database.db_engine_spec.engine = "presto"

    DatabaseDAO = mocker.patch(  # noqa: N806
        "superset.commands.database.validate_sql.DatabaseDAO"
    )
    DatabaseDAO.find_by_id.return_value = database
    # Access checks (partition-macro tables before rendering, the rendered
    # text after) have their own coverage, so keep them a no-op here.
    mocker.patch("superset.security_manager.raise_for_access")
    return database


@pytest.fixture
def mock_validator(mocker: MockerFixture) -> MagicMock:
    """Create a mock SQL validator."""
    validator = mocker.MagicMock()
    validator.name = "PrestoDBSQLValidator"
    validator.validate.return_value = []

    get_validator_by_name = mocker.patch(
        "superset.commands.database.validate_sql.get_validator_by_name"
    )
    get_validator_by_name.return_value = validator
    return validator


@pytest.fixture
def mock_config(mocker: MockerFixture) -> dict[str, Any]:
    """Mock the application config."""
    config = {
        "SQL_VALIDATORS_BY_ENGINE": {"presto": "PrestoDBSQLValidator"},
        "SQLLAB_VALIDATION_TIMEOUT": 30,
    }
    mocker.patch("superset.commands.database.validate_sql.app.config", config)
    return config


@pytest.fixture
def mock_template_processor(
    mocker: MockerFixture, mock_database: MagicMock
) -> MagicMock:
    """Create a mock template processor."""
    template_processor = mocker.MagicMock()
    get_template_processor = mocker.patch(
        "superset.jinja_context.get_template_processor"
    )
    get_template_processor.return_value = template_processor
    return template_processor


@pytest.mark.usefixtures("mock_validator", "mock_config")
def test_validate_sql_follows_the_sqllab_dataset_match_flag(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_template_processor: MagicMock,
) -> None:
    """Live validation uses the same access check as Run.

    With the flag off, a schema grant is not flagged in the editor.
    Editorship and unscoped SQL stay denied either way.
    """
    from flask import current_app

    raise_for_access = mocker.patch("superset.security_manager.raise_for_access")
    sql = "SELECT * FROM birth_names"
    mock_template_processor.process_template.return_value = sql
    data = {
        "sql": sql,
        "schema": "public",
        "catalog": "cat",
        "template_params": {"a": 1},
    }

    ValidateSQLCommand(model_id=1, data=data).run()
    raise_for_access.assert_called_once_with(
        database=mock_database,
        sql=sql,
        catalog="cat",
        schema="public",
        template_params={"a": 1},
        force_dataset_match=True,
        allow_editorship=False,
        reject_unscoped_sql=True,
        rendered_sql=sql,
    )

    raise_for_access.reset_mock()
    mocker.patch.dict(current_app.config, {"SQLLAB_REQUIRE_DATASET_MATCH": False})
    ValidateSQLCommand(model_id=1, data=data).run()
    assert raise_for_access.call_args.kwargs["force_dataset_match"] is False
    assert raise_for_access.call_args.kwargs["allow_editorship"] is False
    assert raise_for_access.call_args.kwargs["reject_unscoped_sql"] is True


def test_validate_sql_with_jinja_templates(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """Test that Jinja templates are rendered before SQL validation."""
    sql_with_jinja = """SELECT *
        FROM birth_names
        WHERE 1=1
        {% if city_filter is defined %}
            AND city = '{{ city_filter }}'
        {% endif %}
        LIMIT {{ limit | default(100) }}"""

    mock_template_processor.process_template.return_value = (
        "SELECT *\nFROM birth_names\nWHERE 1=1\nLIMIT 100"
    )

    data = {"sql": sql_with_jinja, "schema": "public", "template_params": {}}
    command = ValidateSQLCommand(model_id=1, data=data)
    result = command.run()

    mock_template_processor.process_template.assert_called_once_with(sql_with_jinja)
    mock_validator.validate.assert_called_once()
    assert result == []


def test_validate_sql_with_jinja_templates_and_params(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """Test that Jinja templates are rendered with parameters before SQL validation."""
    sql_with_jinja = """SELECT *
        FROM birth_names
        WHERE 1=1
        {% if city_filter is defined %}
            AND city = '{{ city_filter }}'
        {% endif %}
        LIMIT {{ limit }}"""

    template_params = {"city_filter": "New York", "limit": 50}
    mock_template_processor.process_template.return_value = (
        "SELECT *\nFROM birth_names\nWHERE 1=1\n    AND city = 'New York'\nLIMIT 50"
    )

    data = {
        "sql": sql_with_jinja,
        "schema": "public",
        "template_params": template_params,
    }
    command = ValidateSQLCommand(model_id=1, data=data)
    result = command.run()

    mock_template_processor.process_template.assert_called_once_with(
        sql_with_jinja, **template_params
    )
    mock_validator.validate.assert_called_once()
    assert result == []


def test_validate_sql_without_jinja_templates(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """Test that regular SQL without Jinja templates still works."""
    simple_sql = "SELECT * FROM birth_names LIMIT 100"
    mock_template_processor.process_template.return_value = simple_sql

    data = {"sql": simple_sql, "schema": "public", "template_params": {}}
    command = ValidateSQLCommand(model_id=1, data=data)
    result = command.run()

    mock_template_processor.process_template.assert_called_once()
    mock_validator.validate.assert_called_once()
    assert result == []


def test_validate_sql_returns_serialized_annotations(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """Test that validator annotations are serialized into the command result.

    Also covers the case where a Jinja template renders successfully but the
    rendered SQL is invalid: the rendered SQL is what reaches the validator, and
    its annotations are not swallowed by template processing.
    """
    templated_sql = "SELECT col1 from_ {{ table }}"
    invalid_sql = "SELECT col1 from_ table1"
    mock_template_processor.process_template.return_value = invalid_sql
    mock_validator.validate.return_value = [
        SQLValidationAnnotation(
            message='ERROR: syntax error at or near "table1"',
            line_number=1,
            start_column=None,
            end_column=None,
        )
    ]

    data = {"sql": templated_sql, "schema": "public", "template_params": {}}
    command = ValidateSQLCommand(model_id=1, data=data)

    assert command.run() == [
        {
            "line_number": 1,
            "start_column": None,
            "end_column": None,
            "message": 'ERROR: syntax error at or near "table1"',
        }
    ]
    assert mock_validator.validate.call_args.args[0] == invalid_sql


def test_validate_sql_template_syntax_error(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    Test that template syntax errors are properly surfaced to the client.

    When template processing raises a SupersetSyntaxErrorException (e.g.,
    invalid Jinja2 syntax, undefined variables), it should be caught and
    converted to a ValidatorSQL400Error with detailed error information
    including line numbers.
    """
    syntax_error = SupersetError(
        message="Jinja2 template error (UndefinedError): 'city_filter' is undefined",
        error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
        level=ErrorLevel.ERROR,
        extra={"template": "SELECT * FROM...", "line": 3},
    )
    mock_template_processor.process_template.side_effect = SupersetSyntaxErrorException(
        [syntax_error]
    )

    sql_with_undefined_var = """SELECT *
        FROM birth_names
        WHERE city = '{{ city_filter }}'
        LIMIT 100"""

    data = {
        "sql": sql_with_undefined_var,
        "schema": "public",
        "template_params": {},
    }
    command = ValidateSQLCommand(model_id=1, data=data)

    with pytest.raises(ValidatorSQL400Error) as exc_info:
        command.run()

    error = exc_info.value
    assert error.error.message is not None
    assert "'city_filter' is undefined" in error.error.message
    mock_validator.validate.assert_not_called()


def test_validate_sql_template_processing_error(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    Test that internal template processing errors are properly surfaced to the client.

    When template processing raises a SupersetTemplateException (e.g., recursion,
    unexpected failures), it should be caught and converted to a ValidatorSQL400Error
    with an appropriate error message.
    """
    mock_template_processor.process_template.side_effect = SupersetTemplateException(
        "Infinite recursion detected in template"
    )

    data = {
        "sql": "SELECT * FROM birth_names LIMIT 100",
        "schema": "public",
        "template_params": {},
    }
    command = ValidateSQLCommand(model_id=1, data=data)

    with pytest.raises(ValidatorSQL400Error) as exc_info:
        command.run()

    error = exc_info.value
    assert error.error.message is not None
    assert "Template processing failed" in error.error.message
    assert "Infinite recursion" in error.error.message
    mock_validator.validate.assert_not_called()


def test_validate_sql_undefined_template_function(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
    mocker: MockerFixture,
) -> None:
    """
    Test that an undefined Jinja function is logged at WARNING, not ERROR.

    UndefinedTemplateFunctionException is a subclass of SupersetTemplateException
    raised when the user references an undefined Jinja function (e.g. a dbt-style
    `ref(...)` macro). This is a user input mistake, not a system fault, so it
    must be logged at WARNING without a traceback while still surfacing the same
    ValidatorSQL400Error to the client. Prior to the fix it fell into the generic
    SupersetTemplateException branch and was logged at ERROR with exc_info.
    """
    logger_warning = mocker.patch(
        "superset.commands.database.validate_sql.logger.warning"
    )
    logger_error = mocker.patch("superset.commands.database.validate_sql.logger.error")

    mock_template_processor.process_template.side_effect = (
        UndefinedTemplateFunctionException("'ref' is undefined")
    )

    data = {
        "sql": "SELECT * FROM {{ ref('my_model') }} LIMIT 100",
        "schema": "public",
        "template_params": {},
    }
    command = ValidateSQLCommand(model_id=1, data=data)

    with pytest.raises(ValidatorSQL400Error) as exc_info:
        command.run()

    error = exc_info.value
    assert error.error.message is not None
    assert "Template processing failed" in error.error.message
    assert "'ref' is undefined" in error.error.message
    mock_validator.validate.assert_not_called()

    # The whole point of the fix: log at WARNING (no traceback), not ERROR.
    logger_warning.assert_called_once()
    logger_error.assert_not_called()
    # No exc_info=True passed to the warning call (no full traceback).
    assert "exc_info" not in logger_warning.call_args.kwargs


def test_validate_sql_generic_exception_from_render_propagates(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    An unexpected (non-template) error while rendering is not reported as a
    problem with the query: it propagates unchanged to the server-error path,
    and the validator does not run.
    """
    error = RuntimeError("Unexpected error occurred")
    mock_template_processor.process_template.side_effect = error

    data = {
        "sql": "SELECT * FROM birth_names",
        "schema": "public",
        "template_params": {},
    }
    command = ValidateSQLCommand(model_id=1, data=data)

    with pytest.raises(RuntimeError) as exc_info:
        command.run()

    assert exc_info.value is error
    mock_validator.validate.assert_not_called()


def test_validate_sql_generic_exception_from_validator_is_wrapped(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    An unexpected error from the validator itself is still converted to a
    ValidatorSQLError naming the validator.
    """
    mock_validator.validate.side_effect = RuntimeError("Unexpected error occurred")

    data = {"sql": "SELECT * FROM birth_names", "schema": "public"}
    with pytest.raises(ValidatorSQLError) as exc_info:
        ValidateSQLCommand(model_id=1, data=data).run()

    message = exc_info.value.error.message
    assert "PrestoDBSQLValidator" in message
    assert "Unexpected error occurred" in message


def test_validate_sql_reads_partitions_in_the_selected_schema(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    The access check qualifies a table named in ``latest_partition`` with the
    request's schema, so rendering reads the partitions of that same table,
    not of the connection's default schema.
    """
    from superset.jinja_context import PrestoTemplateProcessor
    from superset.sql.parse import Table

    mocker.patch(
        "superset.jinja_context.get_template_processor",
        side_effect=lambda database: PrestoTemplateProcessor(database=database),
    )
    mock_database.db_engine_spec.latest_partition.return_value = (
        ["ds"],
        ["2024-01-01"],
    )

    data = {
        "sql": "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('t') }}'",
        "catalog": "hive",
        "schema": "selected",
        "template_params": {},
    }
    ValidateSQLCommand(model_id=1, data=data).run()

    assert mock_database.db_engine_spec.latest_partition.call_args.kwargs[
        "table"
    ] == Table("t", "selected", "hive")
    mock_validator.validate.assert_called_once_with(
        "SELECT * FROM t WHERE ds = '2024-01-01'",
        "hive",
        "selected",
        mock_database,
    )


def test_validate_sql_checks_and_validates_one_render(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    The template is rendered once, the access check receives that rendered
    text, and the same text is what gets validated, even when the template
    renders differently from one call to the next.
    """
    get_template_processor = mocker.patch(
        "superset.jinja_context.get_template_processor"
    )
    processor = get_template_processor.return_value
    processor.env.parse.return_value.find_all.return_value = []
    processor.process_template.side_effect = ["SELECT 1", "SELECT 2"]
    raise_for_access = mocker.patch("superset.security_manager.raise_for_access")

    data = {
        "sql": "SELECT {{ n }}",
        "catalog": "hive",
        "schema": "public",
        "template_params": {"n": 1},
    }
    ValidateSQLCommand(model_id=1, data=data).run()

    processor.process_template.assert_called_once_with("SELECT {{ n }}", n=1)
    mock_validator.validate.assert_called_once_with(
        "SELECT 1", "hive", "public", mock_database
    )
    raise_for_access.assert_called_once_with(
        database=mock_database,
        sql="SELECT {{ n }}",
        catalog="hive",
        schema="public",
        template_params={"n": 1},
        force_dataset_match=True,
        allow_editorship=False,
        reject_unscoped_sql=True,
        rendered_sql="SELECT 1",
    )


def test_validate_sql_access_error_is_not_wrapped(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    An access error from the check on the rendered text is raised as-is, not
    turned into a validator error, and the validator does not run.
    """
    from superset.exceptions import SupersetSecurityException

    error = SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
            message="You need access to the following tables: `public.t`",
            level=ErrorLevel.ERROR,
        )
    )
    mocker.patch("superset.security_manager.raise_for_access", side_effect=error)

    data = {"sql": "SELECT * FROM t", "schema": "public", "template_params": {}}
    with pytest.raises(SupersetSecurityException):
        ValidateSQLCommand(model_id=1, data=data).run()

    mock_validator.validate.assert_not_called()


def test_validate_sql_oauth2_redirect_from_access_check_is_not_wrapped(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    An OAuth2 redirect raised by the access check keeps its own payload, so the
    client can start the sign-in, and the validator does not run.
    """
    from superset.exceptions import OAuth2RedirectError

    error = OAuth2RedirectError(
        url="https://auth.example.org/authorize",
        tab_id="tab",
        redirect_uri="https://superset.example.org/oauth2/",
    )
    mocker.patch("superset.security_manager.raise_for_access", side_effect=error)

    data = {"sql": "SELECT * FROM t", "schema": "public", "template_params": {}}
    with pytest.raises(OAuth2RedirectError):
        ValidateSQLCommand(model_id=1, data=data).run()

    mock_validator.validate.assert_not_called()


def test_validate_sql_parse_error_from_validator_is_wrapped(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    A parse error raised by the validator itself, not by the access check, is
    reported as a validator error naming the validator.
    """
    from superset.exceptions import SupersetParseError

    mock_template_processor.process_template.return_value = "SELECT * FROM"
    mock_validator.validate.side_effect = SupersetParseError(
        "SELECT * FROM", engine="presto", message="Unexpected end of query"
    )

    data = {"sql": "SELECT * FROM", "schema": "public", "template_params": {}}
    with pytest.raises(ValidatorSQLError) as exc_info:
        ValidateSQLCommand(model_id=1, data=data).run()

    assert "PrestoDBSQLValidator" in exc_info.value.error.message


def test_validate_sql_parse_error_from_access_check_is_not_wrapped(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    A parse error raised by the access check (e.g. the refusal of a partition
    macro on a table the check did not cover) is raised as-is, not turned into
    a validator error, and the validator does not run.
    """
    from superset.exceptions import SupersetParseError

    error = SupersetParseError(
        "SELECT * FROM t", engine="presto", message="Unexpected partition macro"
    )
    mocker.patch("superset.security_manager.raise_for_access", side_effect=error)

    data = {"sql": "SELECT * FROM t", "schema": "public", "template_params": {}}
    with pytest.raises(SupersetParseError) as exc_info:
        ValidateSQLCommand(model_id=1, data=data).run()

    assert exc_info.value is error
    mock_validator.validate.assert_not_called()


def test_validate_sql_oauth2_error_from_access_check_is_not_wrapped(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    An OAuth2 error raised by the access check keeps its own payload, and the
    validator does not run.
    """
    from superset.exceptions import OAuth2Error

    error = OAuth2Error("Token exchange failed")
    mocker.patch("superset.security_manager.raise_for_access", side_effect=error)

    data = {"sql": "SELECT * FROM t", "schema": "public", "template_params": {}}
    with pytest.raises(OAuth2Error) as exc_info:
        ValidateSQLCommand(model_id=1, data=data).run()

    assert exc_info.value is error
    mock_validator.validate.assert_not_called()


def test_validate_sql_superset_error_from_render_is_not_wrapped(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    Any typed Superset error raised while rendering or checking keeps its own
    status and payload, not only the access, parse and OAuth2 errors, and the
    validator does not run.
    """
    from superset.exceptions import SupersetGenericDBErrorException

    error = SupersetGenericDBErrorException("Unable to parse the database extra")
    mock_template_processor.process_template.side_effect = error

    data = {"sql": "SELECT * FROM t", "schema": "public", "template_params": {}}
    with pytest.raises(SupersetGenericDBErrorException) as exc_info:
        ValidateSQLCommand(model_id=1, data=data).run()

    assert exc_info.value is error
    assert exc_info.value.status == 400
    mock_validator.validate.assert_not_called()


def test_validate_sql_operational_error_from_access_check_propagates(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    A database error from the access check (e.g. while looking up the default
    schema) is not blamed on the query: it propagates unchanged, even when its
    message contains a 4xx-looking number, and the validator does not run.
    """
    from sqlalchemy.exc import OperationalError

    error = OperationalError("SELECT 1", {}, Exception("could not connect to host:443"))
    mocker.patch("superset.security_manager.raise_for_access", side_effect=error)

    data = {"sql": "SELECT * FROM t", "schema": "public", "template_params": {}}
    with pytest.raises(OperationalError) as exc_info:
        ValidateSQLCommand(model_id=1, data=data).run()

    assert exc_info.value is error
    mock_validator.validate.assert_not_called()


def test_validate_sql_dataset_not_found_from_render_keeps_its_status(
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_template_processor: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    A missing dataset referenced by the ``dataset()`` macro keeps its own 404
    instead of becoming a validator error.
    """
    from superset.commands.dataset.exceptions import DatasetNotFoundError

    error = DatasetNotFoundError()
    mock_template_processor.process_template.side_effect = error

    data = {
        "sql": "SELECT * FROM {{ dataset(42) }}",
        "schema": "public",
        "template_params": {},
    }
    with pytest.raises(DatasetNotFoundError) as exc_info:
        ValidateSQLCommand(model_id=1, data=data).run()

    assert exc_info.value is error
    assert exc_info.value.status == 404
    mock_validator.validate.assert_not_called()


def test_validate_sql_raw_jinja_error_is_a_400_with_line(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
) -> None:
    """
    A raw Jinja2 error from parsing a malformed template before rendering (the
    partition-macro check) is reported like other template syntax errors: a
    400 with the line number, not the generic validator error.
    """
    from jinja2 import TemplateSyntaxError

    mocker.patch(
        "superset.security_manager.raise_for_access",
        side_effect=TemplateSyntaxError("unexpected '}'", lineno=2),
    )

    data = {
        "sql": "SELECT *\nFROM t WHERE ds = '{{ presto.latest_partition('t') }'",
        "schema": "public",
        "template_params": {},
    }
    with pytest.raises(ValidatorSQL400Error) as exc_info:
        ValidateSQLCommand(model_id=1, data=data).run()

    error = exc_info.value.error
    assert "unexpected '}'" in error.message
    assert "PrestoDBSQLValidator" not in error.message
    assert error.extra is not None
    assert error.extra["line"] == 2
    mock_validator.validate.assert_not_called()


@pytest.mark.parametrize(
    "sql,expected",
    [
        pytest.param(
            "SELECT {{ 1 + 'a' }}",
            ValidatorSQL400Error,
            id="translated-template-error-is-a-query-error",
        ),
        pytest.param(
            'SELECT {{ "{a}".format() }}',
            ValidatorSQL400Error,
            id="lookup-error-is-a-query-error",
        ),
    ],
)
def test_validate_sql_real_render_error_classification(
    mocker: MockerFixture,
    mock_database: MagicMock,
    mock_validator: MagicMock,
    mock_config: dict[str, Any],
    sql: str,
    expected: type[Exception],
) -> None:
    """
    Errors raised by a real template render are classified by what the template
    processor turns them into.
    """
    mocker.patch(
        "superset.jinja_context.feature_flag_manager.is_feature_enabled",
        return_value=True,
    )

    data = {"sql": sql, "schema": "public", "template_params": {}}
    with pytest.raises(expected):
        ValidateSQLCommand(model_id=1, data=data).run()

    mock_validator.validate.assert_not_called()
