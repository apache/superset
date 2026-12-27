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
# pylint: disable=unused-argument, import-outside-toplevel, protected-access
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.engine.url import make_url

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.utils import json
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa

SYNTAX_ERROR_REGEX = re.compile(
    ": mismatched input '(?P<syntax_error>.*?)'. Expecting: "
)


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "DATE '2019-01-02'"),
        ("TimeStamp", "TIMESTAMP '2019-01-02 03:04:05.678'"),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.athena import AthenaEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, dttm)


def test_extract_errors() -> None:
    """
    Test that custom error messages are extracted correctly.
    """

    from superset.db_engine_specs.athena import AthenaEngineSpec

    msg = ": mismatched input 'from_'. Expecting: "
    result = AthenaEngineSpec.extract_errors(Exception(msg))
    assert result == [
        SupersetError(
            message='Please check your query for syntax errors at or near "from_". Then, try running your query again.',  # noqa: E501
            error_type=SupersetErrorType.SYNTAX_ERROR,
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Amazon Athena",
                "issue_codes": [
                    {
                        "code": 1030,
                        "message": "Issue 1030 - The query has a syntax error.",
                    }
                ],
            },
        )
    ]


def test_get_text_clause_with_colon() -> None:
    """
    Make sure text clauses don't escape the colon character
    """

    from superset.db_engine_specs.athena import AthenaEngineSpec

    query = (
        "SELECT foo FROM tbl WHERE " r"abc >= TIMESTAMP '2021-11-26T00\:00\:00.000000'"
    )
    text_clause = AthenaEngineSpec.get_text_clause(query)
    assert text_clause.text == query


def test_handle_boolean_filter() -> None:
    """
    Test that Athena uses equality operators for boolean filters instead of IS.
    """
    from sqlalchemy import Boolean, Column

    from superset.db_engine_specs.athena import AthenaEngineSpec

    # Create a mock SQLAlchemy column
    bool_col = Column("test_col", Boolean)

    # Test IS_TRUE filter - use actual FilterOperator values
    from superset.utils.core import FilterOperator

    result_true = AthenaEngineSpec.handle_boolean_filter(
        bool_col, FilterOperator.IS_TRUE, True
    )
    # The result should be a equality comparison, not an IS comparison
    assert (
        str(result_true.compile(compile_kwargs={"literal_binds": True}))
        == "test_col = true"
    )

    # Test IS_FALSE filter
    result_false = AthenaEngineSpec.handle_boolean_filter(
        bool_col, FilterOperator.IS_FALSE, False
    )
    assert (
        str(result_false.compile(compile_kwargs={"literal_binds": True}))
        == "test_col = false"
    )


def test_adjust_engine_params() -> None:
    """
    Test `adjust_engine_params`.

    The method can be used to adjust the schema dynamically.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    url = make_url("awsathena+rest://athena.us-east-1.amazonaws.com:443/default")

    uri = AthenaEngineSpec.adjust_engine_params(url, {})[0]
    assert str(uri) == "awsathena+rest://athena.us-east-1.amazonaws.com:443/default"

    uri = AthenaEngineSpec.adjust_engine_params(
        url,
        {},
        schema="new_schema",
    )[0]
    assert str(uri) == "awsathena+rest://athena.us-east-1.amazonaws.com:443/new_schema"

    uri = AthenaEngineSpec.adjust_engine_params(
        url,
        {},
        catalog="new_catalog",
    )[0]
    assert (
        str(uri)
        == "awsathena+rest://athena.us-east-1.amazonaws.com:443/default?catalog_name=new_catalog"
    )

    uri = AthenaEngineSpec.adjust_engine_params(
        url,
        {},
        catalog="new_catalog",
        schema="new_schema",
    )[0]
    assert (
        str(uri)
        == "awsathena+rest://athena.us-east-1.amazonaws.com:443/new_schema?catalog_name=new_catalog"
    )


def test_get_schema_from_engine_params() -> None:
    """
    Test the ``get_schema_from_engine_params`` method.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    assert (
        AthenaEngineSpec.get_schema_from_engine_params(
            make_url(
                "awsathena+rest://athena.us-east-1.amazonaws.com:443/default?s3_staging_dir=s3%3A%2F%2Fathena-staging"
            ),
            {},
        )
        == "default"
    )

    assert (
        AthenaEngineSpec.get_schema_from_engine_params(
            make_url(
                "awsathena+rest://athena.us-east-1.amazonaws.com:443?s3_staging_dir=s3%3A%2F%2Fathena-staging"
            ),
            {},
        )
        is None
    )


def test_build_sqlalchemy_uri_full() -> None:
    """
    Test ``build_sqlalchemy_uri`` with every parameter supplied.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    uri = AthenaEngineSpec.build_sqlalchemy_uri(
        {
            "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
            "aws_secret_access_key": "secret/with+special=chars",
            "region_name": "us-east-1",
            "s3_staging_dir": "s3://my-bucket/staging/",
            "schema_name": "default",
            "work_group": "primary",
        }
    )
    assert uri == (
        "awsathena+rest://AKIAIOSFODNN7EXAMPLE:secret%2Fwith+special%3Dchars@"
        "athena.us-east-1.amazonaws.com/default"
        "?s3_staging_dir=s3%3A%2F%2Fmy-bucket%2Fstaging%2F&work_group=primary"
    )


def test_build_sqlalchemy_uri_minimal() -> None:
    """
    Test ``build_sqlalchemy_uri`` with only the required parameters.

    Without explicit credentials (e.g. IAM role based auth) the URI has no
    user/password, no schema, and no work group.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    uri = AthenaEngineSpec.build_sqlalchemy_uri(
        {
            "region_name": "eu-west-1",
            "s3_staging_dir": "s3://another-bucket/",
        }
    )
    assert uri == (
        "awsathena+rest://athena.eu-west-1.amazonaws.com"
        "?s3_staging_dir=s3%3A%2F%2Fanother-bucket%2F"
    )


def test_get_parameters_from_uri() -> None:
    """
    Test ``get_parameters_from_uri`` extracts each parameter back out.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    parameters = AthenaEngineSpec.get_parameters_from_uri(
        "awsathena+rest://AKIAIOSFODNN7EXAMPLE:secret%2Fkey@"
        "athena.us-east-1.amazonaws.com/default"
        "?s3_staging_dir=s3%3A%2F%2Fmy-bucket%2Fstaging%2F&work_group=primary"
    )
    assert parameters == {
        "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
        "aws_secret_access_key": "secret/key",
        "region_name": "us-east-1",
        "s3_staging_dir": "s3://my-bucket/staging/",
        "schema_name": "default",
        "work_group": "primary",
    }


def test_parameters_round_trip() -> None:
    """
    Building a URI and parsing it back should yield the original parameters.
    """
    from superset.db_engine_specs.athena import (
        AthenaEngineSpec,
        AthenaParametersType,
    )

    parameters: AthenaParametersType = {
        "aws_access_key_id": "AKIAIOSFODNN7EXAMPLE",
        "aws_secret_access_key": "secret/with+special=chars",
        "region_name": "us-east-1",
        "s3_staging_dir": "s3://my-bucket/staging/",
        "schema_name": "default",
        "work_group": "primary",
    }
    uri = AthenaEngineSpec.build_sqlalchemy_uri(parameters)
    assert AthenaEngineSpec.get_parameters_from_uri(uri) == parameters


@pytest.mark.parametrize(
    "s3_staging_dir",
    ["", None, "absent"],
)
def test_build_sqlalchemy_uri_work_group_only(s3_staging_dir: str | None) -> None:
    """
    An empty or missing S3 location is left out of the URI.
    """
    from superset.db_engine_specs.athena import (
        AthenaEngineSpec,
        AthenaParametersType,
    )

    parameters: AthenaParametersType = {
        "region_name": "us-east-1",
        "work_group": "wg",
    }
    if s3_staging_dir != "absent":
        parameters["s3_staging_dir"] = s3_staging_dir

    uri = AthenaEngineSpec.build_sqlalchemy_uri(parameters)
    assert uri == "awsathena+rest://athena.us-east-1.amazonaws.com?work_group=wg"


def test_parameters_round_trip_work_group_only() -> None:
    """
    A work-group-only connection round-trips without an S3 location.
    """
    from superset.db_engine_specs.athena import (
        AthenaEngineSpec,
        AthenaParametersType,
    )

    uri = "awsathena+rest://athena.us-east-1.amazonaws.com/default?work_group=wg"
    parameters = AthenaEngineSpec.get_parameters_from_uri(uri)
    expected: AthenaParametersType = {
        "aws_access_key_id": None,
        "aws_secret_access_key": None,
        "region_name": "us-east-1",
        "schema_name": "default",
        "work_group": "wg",
    }
    assert parameters == expected
    assert "s3_staging_dir" not in parameters
    assert AthenaEngineSpec.build_sqlalchemy_uri(parameters) == uri
    assert (
        AthenaEngineSpec.validate_parameters(
            {"parameters": parameters}  # type: ignore
        )
        == []
    )


def test_get_parameters_from_uri_non_standard_host() -> None:
    """
    A host that doesn't match the ``athena.<region>.amazonaws.com`` shape is
    returned verbatim as ``region_name``.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    parameters = AthenaEngineSpec.get_parameters_from_uri(
        "awsathena+rest://vpce-1234.athena.us-east-1.vpce.amazonaws.com/default"
        "?s3_staging_dir=s3%3A%2F%2Fbucket%2F"
    )
    assert parameters["region_name"] == "vpce-1234.athena.us-east-1.vpce.amazonaws.com"
    assert parameters["s3_staging_dir"] == "s3://bucket/"


def test_parameters_json_schema() -> None:
    """
    Test that the OpenAPI schema exposes the expected fields.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    schema = AthenaEngineSpec.parameters_json_schema()
    assert set(schema["properties"]) == {
        "aws_access_key_id",
        "aws_secret_access_key",
        "region_name",
        "s3_staging_dir",
        "schema_name",
        "work_group",
        "query",
    }
    assert schema["required"] == ["region_name"]


def test_parameters_schema_load_without_s3_staging_dir() -> None:
    """
    The S3 location is optional, so a work-group-only payload loads cleanly.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    assert AthenaEngineSpec.parameters_schema is not None
    loaded = AthenaEngineSpec.parameters_schema.load(
        {"region_name": "us-east-1", "work_group": "primary"}
    )
    assert loaded == {"region_name": "us-east-1", "work_group": "primary"}


def test_validate_parameters_missing_required() -> None:
    """
    Test that ``validate_parameters`` flags a missing region.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    errors = AthenaEngineSpec.validate_parameters(
        {"parameters": {"work_group": "primary"}}  # type: ignore
    )
    assert len(errors) == 1
    assert errors[0].error_type == (
        SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR
    )
    assert errors[0].extra is not None
    assert errors[0].extra["missing"] == ["region_name"]


@pytest.mark.parametrize(
    "parameters",
    [
        {"region_name": "us-east-1"},
        {"region_name": "us-east-1", "s3_staging_dir": "", "work_group": ""},
        {"region_name": "us-east-1", "s3_staging_dir": None, "work_group": None},
    ],
)
def test_validate_parameters_missing_s3_and_work_group(
    parameters: dict[str, Any],
) -> None:
    """
    Without an S3 location or a work group, both fields are flagged.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    errors = AthenaEngineSpec.validate_parameters(
        {"parameters": parameters}  # type: ignore
    )
    assert len(errors) == 1
    assert errors[0].error_type == (
        SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR
    )
    assert errors[0].extra is not None
    assert errors[0].extra["missing"] == ["s3_staging_dir", "work_group"]


def test_validate_parameters_missing_everything() -> None:
    """
    An empty payload flags the region plus both result-location fields.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    errors = AthenaEngineSpec.validate_parameters({"parameters": {}})
    assert len(errors) == 1
    assert errors[0].extra is not None
    assert errors[0].extra["missing"] == [
        "region_name",
        "s3_staging_dir",
        "work_group",
    ]


def test_validate_parameters_work_group_only() -> None:
    """
    A work group alone is enough; it can supply the result location.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    errors = AthenaEngineSpec.validate_parameters(
        {
            "parameters": {  # type: ignore
                "region_name": "us-east-1",
                "s3_staging_dir": "",
                "work_group": "primary",
            }
        }
    )
    assert errors == []


def test_validate_parameters_valid() -> None:
    """
    Test that ``validate_parameters`` passes when required parameters exist.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    errors = AthenaEngineSpec.validate_parameters(
        {
            "parameters": {  # type: ignore
                "region_name": "us-east-1",
                "s3_staging_dir": "s3://my-bucket/staging/",
            }
        }
    )
    assert errors == []


def test_parameters_round_trip_preserves_extra_query_params() -> None:
    """
    Re-saving a dynamic-form connection keeps every URI query parameter that is
    not a dedicated form field (catalog, IAM role, custom endpoint).
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    uri = (
        "awsathena+rest://AKIAIOSFODNN7EXAMPLE:secret@"
        "athena.us-east-1.amazonaws.com/default"
        "?s3_staging_dir=s3%3A%2F%2Fbucket%2F"
        "&work_group=primary"
        "&catalog_name=my_catalog"
        "&role_arn=arn%3Aaws%3Aiam%3A%3A123456789012%3Arole%2Fathena"
        "&endpoint_url=https%3A%2F%2Fathena.us-east-1.amazonaws.com"
    )
    parameters = AthenaEngineSpec.get_parameters_from_uri(uri)
    assert parameters["query"] == {
        "catalog_name": "my_catalog",
        "role_arn": "arn:aws:iam::123456789012:role/athena",
        "endpoint_url": "https://athena.us-east-1.amazonaws.com",
    }
    assert parameters["s3_staging_dir"] == "s3://bucket/"
    assert parameters["work_group"] == "primary"

    rebuilt = make_url(AthenaEngineSpec.build_sqlalchemy_uri(parameters))
    assert dict(rebuilt.query) == dict(make_url(uri).query)
    assert rebuilt.host == "athena.us-east-1.amazonaws.com"


def test_parameters_round_trip_form_fields_win_over_query() -> None:
    """
    The dedicated S3/work group fields take precedence over a duplicate key in
    the additional parameters, and empty values are left out of the URI.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    uri = AthenaEngineSpec.build_sqlalchemy_uri(
        {
            "region_name": "us-east-1",
            "s3_staging_dir": "s3://form-bucket/",
            "query": {
                "s3_staging_dir": "s3://query-bucket/",
                "catalog_name": "my_catalog",
                "role_arn": None,
            },
        }
    )
    assert dict(make_url(uri).query) == {
        "s3_staging_dir": "s3://form-bucket/",
        "catalog_name": "my_catalog",
    }


@pytest.mark.parametrize(
    "uri",
    [
        # VPC / PrivateLink endpoint, with and without an explicit port
        "awsathena+rest://AKIA:secret@vpce-0123-abcd.athena.us-east-1"
        ".vpce.amazonaws.com:443/default?s3_staging_dir=s3%3A%2F%2Fbucket%2F",
        "awsathena+rest://AKIA:secret@vpce-0123-abcd.athena.us-east-1"
        ".vpce.amazonaws.com/default?work_group=primary",
        # China partition regional host
        "awsathena+rest://AKIA:secret@athena.cn-north-1.amazonaws.com.cn/default"
        "?work_group=primary",
    ],
)
def test_parameters_round_trip_preserves_host(uri: str) -> None:
    """
    Non-standard hosts (and their port) survive a round trip instead of being
    re-prefixed into a malformed ``athena.<host>.amazonaws.com`` endpoint.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    parameters = AthenaEngineSpec.get_parameters_from_uri(uri)
    rebuilt = make_url(AthenaEngineSpec.build_sqlalchemy_uri(parameters))
    original = make_url(uri)
    assert rebuilt.host == original.host
    assert rebuilt.port == original.port
    assert rebuilt.database == original.database
    assert dict(rebuilt.query) == dict(original.query)


def test_get_parameters_from_uri_china_region() -> None:
    """
    A China-partition regional host reduces to its region code.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    parameters = AthenaEngineSpec.get_parameters_from_uri(
        "awsathena+rest://athena.cn-north-1.amazonaws.com.cn/default?work_group=primary"
    )
    assert parameters["region_name"] == "cn-north-1"


def test_get_parameters_from_uri_standard_host_port_dropped() -> None:
    """
    PyAthena ignores the port of a standard regional host, so it reduces to
    just the region code (the rebuilt URI connects identically).
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    parameters = AthenaEngineSpec.get_parameters_from_uri(
        "awsathena+rest://athena.us-east-1.amazonaws.com:443/default?work_group=primary"
    )
    assert parameters["region_name"] == "us-east-1"
    assert "query" not in parameters


ATHENA_QUERY_ID = "2fb0785f-d4b8-44a5-94a3-32057325b53e"


class _FakePyAthenaCursor:
    """Shaped like a PyAthena cursor: the ID appears once the query is started."""

    def __init__(self) -> None:
        self.query_id: Optional[str] = None
        self.arraysize = 1
        self.connection = MagicMock()

    def execute(
        self,
        operation: str,
        on_start_query_execution: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.query_id = ATHENA_QUERY_ID
        if on_start_query_execution:
            on_start_query_execution(ATHENA_QUERY_ID)


def test_get_cancel_query_id_reads_the_started_query() -> None:
    """The query execution ID is only known once the statement is submitted."""
    from superset.db_engine_specs.athena import AthenaEngineSpec

    cursor = _FakePyAthenaCursor()
    assert AthenaEngineSpec.get_cancel_query_id(cursor, MagicMock()) is None
    cursor.execute("SELECT 1")
    assert AthenaEngineSpec.get_cancel_query_id(cursor, MagicMock()) == ATHENA_QUERY_ID
    assert AthenaEngineSpec.has_query_id_before_execute is False


def test_cancel_query_stops_the_execution() -> None:
    from superset.db_engine_specs.athena import AthenaEngineSpec

    cursor = _FakePyAthenaCursor()
    assert AthenaEngineSpec.cancel_query(cursor, MagicMock(), ATHENA_QUERY_ID) is True
    cursor.connection.client.stop_query_execution.assert_called_once_with(
        QueryExecutionId=ATHENA_QUERY_ID
    )


def test_cancel_query_failure_returns_false() -> None:
    from superset.db_engine_specs.athena import AthenaEngineSpec

    cursor = _FakePyAthenaCursor()
    cursor.connection.client.stop_query_execution.side_effect = Exception("boom")
    assert AthenaEngineSpec.cancel_query(cursor, MagicMock(), ATHENA_QUERY_ID) is False
    cursor.connection.client.stop_query_execution.assert_called_once_with(
        QueryExecutionId=ATHENA_QUERY_ID
    )


@pytest.mark.parametrize("cancel_query_id", ["123", "'; DROP TABLE x; --", ""])
def test_cancel_query_rejects_malformed_ids(cancel_query_id: str) -> None:
    from superset.db_engine_specs.athena import AthenaEngineSpec

    cursor = _FakePyAthenaCursor()
    assert AthenaEngineSpec.cancel_query(cursor, MagicMock(), cancel_query_id) is False
    cursor.connection.client.stop_query_execution.assert_not_called()


@pytest.mark.parametrize(
    "initial_extra,final_extra",
    [
        ({}, {"early_cancel_query": True}),
        ({"cancel_query": ATHENA_QUERY_ID}, {"cancel_query": ATHENA_QUERY_ID}),
    ],
)
def test_prepare_cancel_query(
    initial_extra: dict[str, Any], final_extra: dict[str, Any]
) -> None:
    from superset.db_engine_specs.athena import AthenaEngineSpec
    from superset.models.sql_lab import Query

    query = Query(extra_json=json.dumps(initial_extra))
    AthenaEngineSpec.prepare_cancel_query(query)
    assert query.extra == final_extra


@pytest.mark.parametrize("read_only", [False, True])
def test_execute_with_cursor_publishes_cancel_id_while_running(
    mocker: MockerFixture,
    read_only: bool,
) -> None:
    """The ID is stored and committed from the query-start callback."""
    from superset.common.db_query_status import QueryStatus
    from superset.db_engine_specs.athena import AthenaEngineSpec
    from superset.models.sql_lab import Query
    from superset.sql.execution.executor import _ReadOnlyCursor

    mock_db = mocker.patch("superset.db_engine_specs.athena.db")
    handle_cursor = mocker.patch.object(AthenaEngineSpec, "handle_cursor")
    cancel_query = mocker.patch.object(AthenaEngineSpec, "cancel_query")
    query = Query(extra_json="{}", status=QueryStatus.RUNNING)
    query.database = MagicMock()
    driver = _FakePyAthenaCursor()
    cursor = (
        _ReadOnlyCursor(driver, "SELECT 1", AthenaEngineSpec.engine)
        if read_only
        else driver
    )

    AthenaEngineSpec.execute_with_cursor(cursor, "SELECT 1", query)

    assert query.extra["cancel_query"] == ATHENA_QUERY_ID
    mock_db.session.commit.assert_called_once()
    cancel_query.assert_not_called()
    handle_cursor.assert_called_once_with(cursor, query)


@pytest.mark.parametrize(
    "extra,status",
    [
        ({"early_cancel_query": True}, "running"),
        ({}, "stopped"),
    ],
)
def test_execute_with_cursor_honours_a_stop_requested_before_the_id(
    mocker: MockerFixture, extra: dict[str, Any], status: str
) -> None:
    """A stop that arrived before the ID existed is carried out once it does."""
    from superset.db_engine_specs.athena import AthenaEngineSpec
    from superset.models.sql_lab import Query

    mocker.patch("superset.db_engine_specs.athena.db")
    mocker.patch.object(AthenaEngineSpec, "handle_cursor")
    cancel_query = mocker.patch.object(AthenaEngineSpec, "cancel_query")
    query = Query(extra_json=json.dumps(extra), status=status)
    query.database = MagicMock()
    cursor = _FakePyAthenaCursor()

    AthenaEngineSpec.execute_with_cursor(cursor, "SELECT 1", query)

    cancel_query.assert_called_once_with(cursor, query, ATHENA_QUERY_ID)


def test_execute_with_cursor_stop_between_statements_cancels_the_new_execution(
    mocker: MockerFixture,
) -> None:
    """
    A Stop that lands after statement 1 finished leaves its (stale) execution
    ID under ``cancel_query``. Statement 2 must replace it with its own ID and
    be cancelled with that ID, never the finished execution's.
    """
    from superset.common.db_query_status import QueryStatus
    from superset.db_engine_specs.athena import AthenaEngineSpec
    from superset.models.sql_lab import Query

    first_id = "11111111-1111-1111-1111-111111111111"
    mocker.patch("superset.db_engine_specs.athena.db")
    mocker.patch.object(AthenaEngineSpec, "handle_cursor")
    cancel_query = mocker.patch.object(AthenaEngineSpec, "cancel_query")
    query = Query(
        extra_json=json.dumps({"cancel_query": first_id}),
        status=QueryStatus.STOPPED,
    )
    query.database = MagicMock()
    cursor = _FakePyAthenaCursor()

    AthenaEngineSpec.execute_with_cursor(cursor, "SELECT 2", query)

    assert query.extra["cancel_query"] == ATHENA_QUERY_ID
    cancel_query.assert_called_once_with(cursor, query, ATHENA_QUERY_ID)


@pytest.mark.parametrize(
    "extra,status,stops",
    [
        ({}, "running", False),
        ({"early_cancel_query": True}, "running", True),
    ],
)
def test_execute_with_cursor_releases_the_connection_before_polling(
    mocker: MockerFixture, extra: dict[str, Any], status: str, stops: bool
) -> None:
    """
    Reading the query back after the publish reopens a metadata transaction;
    it is released again once the early-stop check is done, so it doesn't sit
    idle while the cursor waits on Athena.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec
    from superset.models.sql_lab import Query

    calls = MagicMock()
    mock_db = mocker.patch("superset.db_engine_specs.athena.db")
    calls.attach_mock(mock_db.session.commit, "commit")
    calls.attach_mock(
        mocker.patch.object(AthenaEngineSpec, "cancel_query"), "cancel_query"
    )
    calls.attach_mock(
        mocker.patch("superset.db_engine_specs.athena.warm_and_release_connection"),
        "release",
    )
    calls.attach_mock(
        mocker.patch.object(AthenaEngineSpec, "handle_cursor"), "handle_cursor"
    )
    query = Query(extra_json=json.dumps(extra), status=status)
    query.database = MagicMock()
    cursor = _FakePyAthenaCursor()

    AthenaEngineSpec.execute_with_cursor(cursor, "SELECT 1", query)

    names = [name for name, *_ in calls.mock_calls]
    expected = ["commit", "release", "handle_cursor"]
    if stops:
        expected.insert(1, "cancel_query")
    assert names == expected
    calls.release.assert_called_once_with(query)


def test_execute_with_cursor_survives_a_failed_publish(
    mocker: MockerFixture,
) -> None:
    """Cancel bookkeeping errors never fail the statement itself."""
    from superset.db_engine_specs.athena import AthenaEngineSpec
    from superset.models.sql_lab import Query

    mock_db = mocker.patch("superset.db_engine_specs.athena.db")
    mock_db.session.commit.side_effect = Exception("metadata db down")
    handle_cursor = mocker.patch.object(AthenaEngineSpec, "handle_cursor")
    query = Query(extra_json="{}")
    query.database = MagicMock()

    AthenaEngineSpec.execute_with_cursor(_FakePyAthenaCursor(), "SELECT 1", query)

    handle_cursor.assert_called_once()


class _ExpiringQuery:
    """
    Shaped like a ``Query`` whose attributes are expired by a rollback:
    reading ``id`` afterwards would reload the row through the session.
    """

    def __init__(self) -> None:
        self.extra: dict[str, Any] = {}
        self.status = "running"
        self.database = MagicMock()
        self.expired = False

    @property
    def id(self) -> int:
        if self.expired:
            raise RuntimeError("reloaded an expired query")
        return 42

    def set_extra_json_key(self, key: str, value: Any) -> None:
        self.extra[key] = value


def test_execute_with_cursor_does_not_reload_the_query_after_a_failed_publish(
    mocker: MockerFixture,
) -> None:
    """
    The rollback after a failed publish expires the query; the warning logs
    the id read up front, so it neither reopens a metadata transaction nor
    lets a failed reload escape the callback.
    """
    from superset.db_engine_specs.athena import AthenaEngineSpec

    query = _ExpiringQuery()
    mock_db = mocker.patch("superset.db_engine_specs.athena.db")
    mock_db.session.commit.side_effect = Exception("metadata db down")
    mock_db.session.rollback.side_effect = lambda: setattr(query, "expired", True)
    handle_cursor = mocker.patch.object(AthenaEngineSpec, "handle_cursor")
    warning = mocker.patch("superset.db_engine_specs.athena.logger.warning")

    AthenaEngineSpec.execute_with_cursor(
        _FakePyAthenaCursor(),
        "SELECT 1",
        query,  # type: ignore[arg-type]
    )

    handle_cursor.assert_called_once()
    warning.assert_called_once()
    assert warning.call_args.args[1] == 42


def test_execute_with_cursor_rolls_back_a_failed_publish(
    mocker: MockerFixture,
) -> None:
    """A commit that fails while publishing the ID leaves the session usable."""
    import sqlalchemy as sa
    from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, Session

    from superset.db_engine_specs.athena import AthenaEngineSpec
    from superset.models.sql_lab import Query

    class Base(DeclarativeBase):
        pass

    class Row(Base):
        __tablename__ = "row"
        id: Mapped[int] = mapped_column(primary_key=True)

    engine = sa.create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Row(id=1))
        session.commit()
        # A pending row that can't be flushed makes the publish commit fail.
        session.add(Row(id=1))
        mocker.patch("superset.db_engine_specs.athena.db.session", session)

        def handle_cursor(*_args: Any) -> None:
            # Later status and result writes go through the same session.
            session.execute(sa.text("SELECT 1"))
            session.commit()

        mocker.patch.object(
            AthenaEngineSpec, "handle_cursor", side_effect=handle_cursor
        )
        query = Query(extra_json="{}")
        query.database = MagicMock()

        AthenaEngineSpec.execute_with_cursor(_FakePyAthenaCursor(), "SELECT 1", query)


def test_execute_falls_back_for_cursors_without_the_callback() -> None:
    """Cursors that don't take the callback (e.g. PyAthenaJDBC) run as before."""
    from superset.db_engine_specs.athena import AthenaEngineSpec

    cursor = MagicMock(spec=["execute", "arraysize"])
    cursor.execute = MagicMock()
    AthenaEngineSpec.execute(
        cursor, "SELECT 1", MagicMock(), on_start_query_execution=lambda _: None
    )
    cursor.execute.assert_called_once_with("SELECT 1")
