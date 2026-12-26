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

# pylint: disable=line-too-long, import-outside-toplevel, protected-access, invalid-name

from datetime import datetime
from itertools import islice
from types import SimpleNamespace
from typing import Any, Optional
from unittest import mock

import pytest
from google.cloud.bigquery import SchemaField
from pytest_mock import MockerFixture
from sqlalchemy import column, select
from sqlalchemy.engine.url import make_url
from sqlalchemy.sql import sqltypes
from sqlalchemy_bigquery import BigQueryDialect

from superset.app import SupersetApp
from superset.sql.parse import Table
from superset.superset_typing import FetchedRows, ResultSetColumnType
from superset.utils import json
from superset.utils.core import GenericDataType
from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "processed,expected",
    [
        (None, {}),
        (0, {"B Processed": 0}),
        (1025, {"KB Processed": 1.0}),
        (1024**4 + 1, {"GB Processed": 1024.0}),
    ],
)
def test_manual_dry_run_preserves_display_fields(
    processed: int | None, expected: dict[str, int | float]
) -> None:
    """Manual dry runs retain their display units without adding raw-value fields."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    client = mock.MagicMock()
    client.query.return_value.total_bytes_processed = processed
    result = BigQueryEngineSpec.custom_estimate_statement_cost("SELECT 1", client)

    assert result == expected
    assert client.query.call_args.kwargs["job_config"].dry_run is True


def test_get_fields() -> None:
    """
    Test the custom ``_get_fields`` method.

    The method adds custom labels (aliases) to the columns to prevent
    collision when referencing record fields. Eg, if we had these two
    columns:

        name STRING
        project STRUCT<name STRING>

    One could write this query:

        SELECT
            `name`,
            `project`.`name`
        FROM
            the_table

    But then both columns would get aliased as "name".

    The custom method will replace the fields so that the final query
    looks like this:

        SELECT
            `name` AS `name`,
            `project`.`name` AS project__name
        FROM
            the_table

    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    columns: list[ResultSetColumnType] = [
        {"column_name": "limit", "name": "limit", "type": "STRING", "is_dttm": False},
        {"column_name": "name", "name": "name", "type": "STRING", "is_dttm": False},
        {
            "column_name": "project.name",
            "name": "project.name",
            "type": "STRING",
            "is_dttm": False,
        },
    ]
    fields = BigQueryEngineSpec._get_fields(columns)

    query = select(*fields)
    assert str(query.compile(dialect=BigQueryDialect())) == (
        "SELECT `limit` AS `limit`, `name` AS `name`, "
        "`project`.`name` AS `project__name`"
    )


def test_select_star(mocker: MockerFixture) -> None:
    """
    Test the ``select_star`` method.

    The method removes pseudo-columns from structures inside arrays. While these
    pseudo-columns show up as "columns" for metadata reasons, we can't select them
    in the query, as opposed to fields from non-array structures.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    cols: list[ResultSetColumnType] = [
        {
            "column_name": "trailer",
            "name": "trailer",
            "type": sqltypes.ARRAY(sqltypes.JSON()),
            "nullable": True,
            "comment": None,
            "default": None,
            "precision": None,
            "scale": None,
            "max_length": None,
            "is_dttm": False,
        },
        {
            "column_name": "trailer.key",
            "name": "trailer.key",
            "type": sqltypes.String(),
            "nullable": True,
            "comment": None,
            "default": None,
            "precision": None,
            "scale": None,
            "max_length": None,
            "is_dttm": False,
        },
        {
            "column_name": "trailer.value",
            "name": "trailer.value",
            "type": sqltypes.String(),
            "nullable": True,
            "comment": None,
            "default": None,
            "precision": None,
            "scale": None,
            "max_length": None,
            "is_dttm": False,
        },
        {
            "column_name": "trailer.email",
            "name": "trailer.email",
            "type": sqltypes.String(),
            "nullable": True,
            "comment": None,
            "default": None,
            "precision": None,
            "scale": None,
            "max_length": None,
            "is_dttm": False,
        },
    ]

    # mock the database so we can compile the query
    database = mocker.MagicMock()
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(dialect=BigQueryDialect(), compile_kwargs={"literal_binds": True})
    )

    dialect = BigQueryDialect()

    sql = BigQueryEngineSpec.select_star(
        database=database,
        table=Table("my_table"),
        dialect=dialect,
        limit=100,
        show_cols=True,
        indent=True,
        latest_partition=False,
        cols=cols,
    )
    assert (
        sql
        == """SELECT
  `trailer` AS `trailer`
FROM `my_table`
LIMIT 100"""
    )


def test_get_parameters_from_uri_serializable() -> None:
    """
    Test that the result from ``get_parameters_from_uri`` is JSON serializable.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    parameters = BigQueryEngineSpec.get_parameters_from_uri(
        "bigquery://dbt-tutorial-347100/",
        {"access_token": "TOP_SECRET"},
    )
    assert parameters == {"access_token": "TOP_SECRET", "query": {}}
    assert json.loads(json.dumps(parameters)) == parameters


def test_unmask_encrypted_extra() -> None:
    """
    Test that the private key can be reused from the previous `encrypted_extra`.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    old = json.dumps(
        {
            "credentials_info": {
                "project_id": "black-sanctum-314419",
                "private_key": "SECRET",
            },
        }
    )
    new = json.dumps(
        {
            "credentials_info": {
                "project_id": "yellow-unicorn-314419",
                "private_key": "XXXXXXXXXX",
            },
        }
    )

    assert BigQueryEngineSpec.unmask_encrypted_extra(old, new) == json.dumps(
        {
            "credentials_info": {
                "project_id": "yellow-unicorn-314419",
                "private_key": "SECRET",
            },
        }
    )


def test_unmask_encrypted_extra_field_changeed() -> None:
    """
    Test that the private key is not reused when the field has changed.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    old = json.dumps(
        {
            "credentials_info": {
                "project_id": "black-sanctum-314419",
                "private_key": "SECRET",
            },
        }
    )
    new = json.dumps(
        {
            "credentials_info": {
                "project_id": "yellow-unicorn-314419",
                "private_key": "NEW-SECRET",
            },
        }
    )

    assert BigQueryEngineSpec.unmask_encrypted_extra(old, new) == json.dumps(
        {
            "credentials_info": {
                "project_id": "yellow-unicorn-314419",
                "private_key": "NEW-SECRET",
            },
        }
    )


def test_unmask_encrypted_extra_when_old_is_none() -> None:
    """
    Test that a `None` value for the old field works for `encrypted_extra`.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    old = None
    new = json.dumps(
        {
            "credentials_info": {
                "project_id": "yellow-unicorn-314419",
                "private_key": "XXXXXXXXXX",
            },
        }
    )

    assert BigQueryEngineSpec.unmask_encrypted_extra(old, new) == json.dumps(
        {
            "credentials_info": {
                "project_id": "yellow-unicorn-314419",
                "private_key": "XXXXXXXXXX",
            },
        }
    )


def test_unmask_encrypted_extra_when_new_is_none() -> None:
    """
    Test that a `None` value for the new field works for `encrypted_extra`.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    old = json.dumps(
        {
            "credentials_info": {
                "project_id": "black-sanctum-314419",
                "private_key": "SECRET",
            },
        }
    )
    new = None

    assert BigQueryEngineSpec.unmask_encrypted_extra(old, new) is None


def test_mask_encrypted_extra() -> None:
    """
    Test that the private key is masked when the database is edited.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    config = json.dumps(
        {
            "credentials_info": {
                "project_id": "black-sanctum-314419",
                "private_key": "SECRET",
            },
        }
    )

    assert BigQueryEngineSpec.mask_encrypted_extra(config) == json.dumps(
        {
            "credentials_info": {
                "project_id": "black-sanctum-314419",
                "private_key": "XXXXXXXXXX",
            },
        }
    )


def test_mask_encrypted_extra_when_empty() -> None:
    """
    Test that the encrypted extra will return a none value if the field is empty.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    assert BigQueryEngineSpec.mask_encrypted_extra(None) is None


def test_parse_error_message() -> None:
    """
    Test that we parse a received message and just extract the useful information.

    Example errors:
    bigquery error: 400 Syntax error:  Table \"case_detail_all_suites\" must be qualified with a dataset (e.g. dataset.table).

    (job ID: ddf30b05-44e8-4fbf-aa29-40bfccaed886)
                                                -----Query Job SQL Follows-----
    |    .    |    .    |    .    |\n   1:select * from case_detail_all_suites\n   2:LIMIT 1001\n    |    .    |    .    |    .    |
    """  # noqa: E501
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    message = 'bigquery error: 400 Syntax error: Table "case_detail_all_suites" must be qualified with a dataset (e.g. dataset.table).\n\n(job ID: ddf30b05-44e8-4fbf-aa29-40bfccaed886)\n\n     -----Query Job SQL Follows-----     \n\n    |    .    |    .    |    .    |\n   1:select * from case_detail_all_suites\n   2:LIMIT 1001\n    |    .    |    .    |    .    |'  # noqa: E501
    expected_result = 'bigquery error: 400 Syntax error: Table "case_detail_all_suites" must be qualified with a dataset (e.g. dataset.table).'  # noqa: E501
    assert (
        str(BigQueryEngineSpec.parse_error_exception(Exception(message)))
        == expected_result
    )


def test_parse_error_raises_exception() -> None:
    """
    Test that we handle any exception we might get from calling the parse_error_exception method.

    Example errors:
    400 Syntax error: Expected "(" or keyword UNNEST but got "@" at [4:80]
    bigquery error: 400 Table \"case_detail_all_suites\" must be qualified with a dataset (e.g. dataset.table).
    """  # noqa: E501
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    message = 'bigquery error: 400 Syntax error: Table "case_detail_all_suites" must be qualified with a dataset (e.g. dataset.table).'  # noqa: E501
    message_2 = "6"
    expected_result = 'bigquery error: 400 Syntax error: Table "case_detail_all_suites" must be qualified with a dataset (e.g. dataset.table).'  # noqa: E501
    assert (
        str(BigQueryEngineSpec.parse_error_exception(Exception(message)))
        == expected_result
    )
    assert str(BigQueryEngineSpec.parse_error_exception(Exception(message_2))) == "6"


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "CAST('2019-01-02' AS DATE)"),
        ("DateTime", "CAST('2019-01-02T03:04:05.678900' AS DATETIME)"),
        ("TimeStamp", "CAST('2019-01-02T03:04:05.678900' AS TIMESTAMP)"),
        ("Time", "CAST('03:04:05.678900' AS TIME)"),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    """
    DB Eng Specs (bigquery): Test conversion to date time
    """
    from superset.db_engine_specs.bigquery import (
        BigQueryEngineSpec as spec,  # noqa: N813
    )

    assert_convert_dttm(spec, target_type, expected_result, dttm)


def test_get_default_catalog(mocker: MockerFixture) -> None:
    """
    Test that we get the default catalog from the connection URI.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.core import Database

    mocker.patch.object(Database, "get_sqla_engine")
    get_client = mocker.patch.object(BigQueryEngineSpec, "_get_client")
    get_client().project = "project"

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="bigquery://project",
    )
    assert BigQueryEngineSpec.get_default_catalog(database) == "project"

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="bigquery:///project",
    )
    assert BigQueryEngineSpec.get_default_catalog(database) == "project"

    database = Database(
        database_name="my_db",
        sqlalchemy_uri="bigquery://",
    )
    assert BigQueryEngineSpec.get_default_catalog(database) == "project"


@pytest.mark.parametrize(
    ("sqlalchemy_uri", "schema", "expected_project"),
    [
        ("bigquery://uri-project", None, "uri-project"),
        ("bigquery:///uri-project", None, "uri-project"),
        ("bigquery://", "dataset_name", None),
    ],
)
def test_get_client_resolves_uri_project_with_service_account_credentials(
    mocker: MockerFixture,
    sqlalchemy_uri: str,
    schema: str | None,
    expected_project: str | None,
) -> None:
    """Test that service-account clients use the project from the engine URI."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    credentials_info = {"project_id": "credential-project"}
    credentials = mock.Mock()
    engine = mock.MagicMock()
    engine.url = BigQueryEngineSpec.adjust_engine_params(
        make_url(sqlalchemy_uri), {}, schema=schema
    )[0]
    engine.dialect.credentials_info = credentials_info
    create_credentials = mocker.patch(
        "superset.db_engine_specs.bigquery.service_account.Credentials."
        "from_service_account_info",
        return_value=credentials,
    )
    client = mocker.patch("superset.db_engine_specs.bigquery.bigquery.Client")

    BigQueryEngineSpec._get_client(engine, mock.Mock())

    create_credentials.assert_called_once_with(credentials_info)
    client.assert_called_once_with(credentials=credentials, project=expected_project)


@pytest.mark.parametrize(
    ("sqlalchemy_uri", "schema", "expected_project"),
    [
        ("bigquery://uri-project", None, "uri-project"),
        ("bigquery:///uri-project", None, "uri-project"),
        ("bigquery://", "dataset_name", None),
    ],
)
def test_get_client_resolves_uri_project_with_application_default_credentials(
    mocker: MockerFixture,
    sqlalchemy_uri: str,
    schema: str | None,
    expected_project: str | None,
) -> None:
    """Test that ADC clients use the project from the engine URI."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    credentials = mock.Mock()
    engine = mock.MagicMock()
    engine.url = BigQueryEngineSpec.adjust_engine_params(
        make_url(sqlalchemy_uri), {}, schema=schema
    )[0]
    engine.dialect.credentials_info = None
    get_default_credentials = mocker.patch(
        "superset.db_engine_specs.bigquery.google.auth.default",
        return_value=(credentials, "credential-project"),
    )
    client = mocker.patch("superset.db_engine_specs.bigquery.bigquery.Client")

    BigQueryEngineSpec._get_client(engine, mock.Mock())

    get_default_credentials.assert_called_once_with()
    client.assert_called_once_with(credentials=credentials, project=expected_project)


def test_get_time_partition_column_uses_catalog_in_table_reference(
    mocker: MockerFixture,
) -> None:
    """
    Test that partition metadata lookup preserves the BigQuery project.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    database = mock.Mock()
    engine = mock.MagicMock()
    get_engine = mocker.patch.object(BigQueryEngineSpec, "get_engine")
    get_engine.return_value.__enter__.return_value = engine
    client = mocker.patch.object(BigQueryEngineSpec, "_get_client").return_value
    client.get_table.return_value.time_partitioning.field = "ds"

    result = BigQueryEngineSpec.get_time_partition_column(
        database,
        Table("my_table", "my_dataset", "other_project"),
    )

    assert result == "ds"
    client.get_table.assert_called_once_with("other_project.my_dataset.my_table")


def test_get_extra_table_metadata_table_not_found(mocker: MockerFixture) -> None:
    """
    Test that a missing table yields empty extra metadata instead of raising.
    """
    from google.api_core.exceptions import NotFound

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    mocker.patch.object(
        BigQueryEngineSpec,
        "get_time_partition_column",
        side_effect=NotFound("table gone"),
    )

    result = BigQueryEngineSpec.get_extra_table_metadata(
        mock.Mock(), Table("my_table", "my_dataset", "my_project")
    )

    assert result == {}


def test_get_extra_table_metadata_other_errors_propagate(
    mocker: MockerFixture,
) -> None:
    """
    Test that errors other than NotFound (e.g. 403) are not swallowed.
    """
    from google.api_core.exceptions import Forbidden

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    mocker.patch.object(
        BigQueryEngineSpec,
        "get_time_partition_column",
        side_effect=Forbidden("denied"),
    )

    with pytest.raises(Forbidden):
        BigQueryEngineSpec.get_extra_table_metadata(
            mock.Mock(), Table("my_table", "my_dataset", "my_project")
        )


def test_get_extra_table_metadata_partitioned(mocker: MockerFixture) -> None:
    """
    Test that partitioned tables still return partition metadata.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    mocker.patch.object(
        BigQueryEngineSpec, "get_time_partition_column", return_value="ds"
    )
    mocker.patch.object(
        BigQueryEngineSpec, "get_max_partition_id", return_value="20240101"
    )
    mocker.patch.object(BigQueryEngineSpec, "select_star", return_value="SELECT 1")
    mocker.patch.object(BigQueryEngineSpec, "get_engine")

    result = BigQueryEngineSpec.get_extra_table_metadata(
        mock.Mock(), Table("my_table", "my_dataset", "my_project")
    )

    assert result["partitions"] == {
        "cols": ["ds"],
        "latest": {"ds": "20240101"},
        "partitionQuery": "SELECT 1",
    }
    assert result["indexes"][0]["cols"] == ["ds"]


def test_adjust_engine_params_catalog_as_host() -> None:
    """
    Test passing a custom catalog.

    In this test, the original URI has the catalog as the host.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    url = make_url("bigquery://project")

    uri = BigQueryEngineSpec.adjust_engine_params(url, {})[0]
    assert str(uri) == "bigquery://project"

    uri = BigQueryEngineSpec.adjust_engine_params(
        url,
        {},
        catalog="other-project",
    )[0]
    assert uri.host == "other-project"
    assert not uri.database  # no dataset when only catalog is overridden


def test_adjust_engine_params_schema_as_dataset() -> None:
    """
    Test that passing a schema sets it as the BigQuery default dataset.

    BigQuery requires table names to be fully qualified (project.dataset.table)
    unless a default dataset is set via the URL database component. When schema
    is provided, the URL database should be updated so unqualified table names
    resolve to schema.table_name.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    url = make_url("bigquery://project")

    # Without schema, URL is unchanged
    uri = BigQueryEngineSpec.adjust_engine_params(url, {})[0]
    assert str(uri) == "bigquery://project"

    # With schema, database component is set to enable default dataset
    uri = BigQueryEngineSpec.adjust_engine_params(
        url,
        {},
        schema="my_dataset",
    )[0]
    assert uri.database == "my_dataset"

    # catalog + schema: catalog goes to host, schema goes to database
    uri = BigQueryEngineSpec.adjust_engine_params(
        url,
        {},
        catalog="other-project",
        schema="my_dataset",
    )[0]
    assert uri.host == "other-project"
    assert uri.database == "my_dataset"

    # Triple-slash form (bigquery:///project): project must not be overwritten
    triple_slash_url = make_url("bigquery:///my_project")
    uri = BigQueryEngineSpec.adjust_engine_params(
        triple_slash_url,
        {},
        schema="my_dataset",
    )[0]
    assert uri.host == "my_project"
    assert uri.database == "my_dataset"


def test_get_schema_from_engine_params() -> None:
    """
    Test that get_schema_from_engine_params returns the dataset from
    bigquery://project/dataset URIs and None for all other URL forms.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    # Standard form: project in host, dataset in database
    assert (
        BigQueryEngineSpec.get_schema_from_engine_params(
            make_url("bigquery://project/my_dataset"), {}
        )
        == "my_dataset"
    )

    # Project-only URI — no default dataset configured
    assert (
        BigQueryEngineSpec.get_schema_from_engine_params(
            make_url("bigquery://project"), {}
        )
        is None
    )

    # Triple-slash form — database component is the project, not a dataset
    assert (
        BigQueryEngineSpec.get_schema_from_engine_params(
            make_url("bigquery:///my_project"), {}
        )
        is None
    )

    # Bare URI — no project, no dataset
    assert (
        BigQueryEngineSpec.get_schema_from_engine_params(make_url("bigquery://"), {})
        is None
    )


def test_get_materialized_view_names() -> None:
    """
    Test get_materialized_view_names method.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    database = mock.Mock()
    database.get_default_catalog.return_value = "my_project"

    inspector = mock.Mock()

    # Mock the raw connection and cursor
    cursor_mock = mock.Mock()
    cursor_mock.fetchall.return_value = [
        ("materialized_view_1",),
        ("materialized_view_2",),
    ]

    connection_mock = mock.Mock()
    connection_mock.cursor.return_value = cursor_mock
    connection_mock.__enter__ = mock.Mock(return_value=connection_mock)
    connection_mock.__exit__ = mock.Mock(return_value=None)

    database.get_raw_connection.return_value = connection_mock

    result = BigQueryEngineSpec.get_materialized_view_names(
        database=database, inspector=inspector, schema="my_dataset"
    )

    assert result == {"materialized_view_1", "materialized_view_2"}

    # Verify the SQL query was correct
    cursor_mock.execute.assert_called_once()
    executed_query = cursor_mock.execute.call_args[0][0]
    assert "INFORMATION_SCHEMA.TABLES" in executed_query
    assert "table_type = 'MATERIALIZED VIEW'" in executed_query


def test_get_view_names_excludes_materialized_views() -> None:
    """
    Test get_view_names excludes materialized views.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    database = mock.Mock()
    database.get_default_catalog.return_value = "my_project"

    inspector = mock.Mock()

    # Mock the raw connection and cursor
    cursor_mock = mock.Mock()
    # Return only regular views, not materialized views
    cursor_mock.fetchall.return_value = [
        ("regular_view_1",),
        ("regular_view_2",),
    ]

    connection_mock = mock.Mock()
    connection_mock.cursor.return_value = cursor_mock
    connection_mock.__enter__ = mock.Mock(return_value=connection_mock)
    connection_mock.__exit__ = mock.Mock(return_value=None)

    database.get_raw_connection.return_value = connection_mock

    result = BigQueryEngineSpec.get_view_names(
        database=database, inspector=inspector, schema="my_dataset"
    )

    assert result == {"regular_view_1", "regular_view_2"}

    # Verify the SQL query only gets regular views
    cursor_mock.execute.assert_called_once()
    executed_query = cursor_mock.execute.call_args[0][0]
    assert "INFORMATION_SCHEMA.TABLES" in executed_query
    assert "table_type = 'VIEW'" in executed_query
    # Ensure it's not querying for materialized views
    assert "MATERIALIZED VIEW" not in executed_query


def _patch_bq_fetch_deps(
    mocker: MockerFixture, max_mb: int = 200
) -> tuple[mock.MagicMock, mock.MagicMock]:
    """Helper to patch Flask g and current_app for BigQuery fetch_data tests."""
    # `new_callable=mock.MagicMock` is pinned explicitly rather than relying on
    # ``mocker.patch``'s auto-detection of the mock class. That detection
    # inspects whatever object currently sits at the patched attribute, so if
    # an earlier test in the same session ever leaves an ``AsyncMock`` there
    # (e.g. an improperly torn-down patch), every subsequent patch of the same
    # attribute -- even ones created fresh here -- would also become an
    # ``AsyncMock``, since ``AsyncMock`` classifies its own non-dunder child
    # attributes as ``AsyncMock`` too. Pinning the callable sidesteps that
    # self-perpetuating class inference entirely.
    flask_g = mocker.patch(
        "superset.db_engine_specs.bigquery.g", new_callable=mock.MagicMock
    )
    app = mocker.patch(
        "superset.db_engine_specs.bigquery.current_app", new_callable=mock.MagicMock
    )
    flask_g.bq_memory_limited = False
    flask_g.bq_memory_limited_row_count = 0
    # Make current_app truthy and .config.get() return a plain int
    app.__bool__ = mock.Mock(return_value=True)
    app.config = mock.MagicMock()
    app.config.get = mock.Mock(return_value=max_mb)
    # ``fetch_data`` only records ``g.bq_memory_limited*`` when
    # ``has_request_context()`` is true. Outside of a real Flask request
    # (as in these unit tests) that's always false, so without patching it
    # the assignments never happen and the mocked ``g`` attributes stay
    # unset child mocks instead of the expected booleans/counts.
    mocker.patch(
        "superset.db_engine_specs.bigquery.has_request_context", return_value=True
    )
    return flask_g, app


def test_fetch_data_within_memory_limit(mocker: MockerFixture) -> None:
    """
    Test that fetch_data returns all rows when the result fits within the
    configured memory limit.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    rows = [(1, "a"), (2, "b"), (3, "c")]

    cursor = mock.MagicMock()
    # First fetchmany returns all rows; the result set is smaller than limit
    cursor.fetchmany.return_value = rows

    flask_g, _ = _patch_bq_fetch_deps(mocker, max_mb=200)

    result = BigQueryEngineSpec.fetch_data(cursor, limit=100)

    assert result == rows
    assert flask_g.bq_memory_limited is False
    assert flask_g.bq_memory_limited_row_count == 3


def test_fetch_data_truncated_by_memory_limit(mocker: MockerFixture) -> None:
    """
    Test that fetch_data truncates results and sets the memory_limited flag
    when the memory budget is exceeded.

    We use a very small budget (1 MB) so that after the first batch the
    method computes ``remaining_rows <= 0``, hitting the truncation path.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    # 1000 rows of ~10KB each --> first batch ~10 MB >> 1 MB budget
    first_batch = [(i, "x" * 10_000) for i in range(1000)]

    cursor = mock.MagicMock()
    cursor.fetchmany.return_value = first_batch

    # 1 MB budget: first batch exceeds it, so remaining_rows <= 0
    flask_g, _ = _patch_bq_fetch_deps(mocker, max_mb=1)

    result = BigQueryEngineSpec.fetch_data(cursor, limit=None)

    assert result == first_batch
    assert flask_g.bq_memory_limited is True
    assert flask_g.bq_memory_limited_row_count == len(first_batch)


@pytest.mark.parametrize("row_count", [3, 4, 5])
@pytest.mark.parametrize("limit", [None, 4, 8])
def test_fetch_data_eof_probe_preserves_budgeted_rows(
    mocker: MockerFixture, row_count: int, limit: int | None
) -> None:
    """Only an explicitly truncated result omits the out-of-budget probe row."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    flask_g, app = _patch_bq_fetch_deps(mocker, max_mb=1)
    mocker.patch("superset.db_engine_specs.bigquery.has_app_context", return_value=True)
    app.config = {"BQ_FETCH_MAX_MB": 1}
    mocker.patch("superset.db_engine_specs.bigquery._BQ_INITIAL_SAMPLE_ROWS", 4)
    # Each one-cell row is estimated at 256 KiB: four rows exactly fill 1 MiB.
    mocker.patch("superset.db_engine_specs.bigquery.sys.getsizeof", return_value=131072)
    rows = [(i,) for i in range(row_count)]
    remaining = iter(rows)
    cursor = mock.MagicMock()
    cursor.fetchmany.side_effect = lambda size: list(islice(remaining, size))

    result = BigQueryEngineSpec.fetch_data(cursor, limit=limit)

    assert result == rows[:4]
    assert isinstance(result, FetchedRows)
    assert result.truncated is (row_count > 4)
    assert flask_g.bq_memory_limited is (row_count > 4)
    assert flask_g.bq_memory_limited_row_count == len(result)
    if not result.truncated:
        assert result == rows
    expected_calls = [mock.call(4)]
    if row_count >= 4:
        expected_calls.append(mock.call(1))
    assert cursor.fetchmany.call_args_list == expected_calls
    assert list(remaining) == []
    cursor.fetchall.assert_not_called()


@pytest.mark.parametrize("sample_rows", [2, 4])
@pytest.mark.parametrize(
    ("offset_fetch", "expected_count"),
    [
        ("complete", 4),
        ("empty", 4),
        ("fallback", 4),
        ("download", 4),
        ("disabled", 4),
        ("smaller_cap", 2),
        ("larger_cap", 4),
    ],
)
def test_fetch_data_preserves_time_offset_truncation(
    app: SupersetApp,
    mocker: MockerFixture,
    sample_rows: int,
    offset_fetch: str,
    expected_count: int,
) -> None:
    """An offset fetch cannot erase a main query's cached truncation warning."""
    from datetime import timedelta

    import pandas as pd
    from flask import g

    from superset.common.utils.query_cache_manager import QueryCacheManager
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.helpers import QueryResult
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    mocker.patch.dict(app.config, {"BQ_FETCH_MAX_MB": 1})
    mocker.patch(
        "superset.db_engine_specs.bigquery._BQ_INITIAL_SAMPLE_ROWS", sample_rows
    )
    # Four rows fill 1 MiB, exercising both sample and second-batch truncation.
    mocker.patch("superset.db_engine_specs.bigquery.sys.getsizeof", return_value=131072)
    persist = mocker.patch.object(QueryCacheManager, "set", return_value=True)

    def cursor_for(row_count: int) -> mock.MagicMock:
        """Build a forward-only cursor for each main or offset query."""
        rows = [(i,) for i in range(row_count)]
        remaining = iter(rows)
        cursor = mock.MagicMock()
        cursor.fetchmany.side_effect = lambda size: list(islice(remaining, size))
        cursor.fetchall.return_value = rows
        return cursor

    with app.test_request_context():
        main = BigQueryEngineSpec.fetch_data(cursor_for(10))
        assert len(main) == 4
        assert g.bq_memory_limited is True
        offset_cursor = cursor_for(3 if offset_fetch == "complete" else 0)
        if offset_fetch == "fallback":
            offset_cursor.fetchmany.side_effect = RuntimeError("initial read failed")
            offset_cursor.fetchall.return_value = [(1,)]
        if offset_fetch in {"smaller_cap", "larger_cap"}:
            mocker.patch("superset.db_engine_specs.bigquery._BQ_INITIAL_SAMPLE_ROWS", 2)
            mocker.patch(
                "superset.db_engine_specs.bigquery.sys.getsizeof",
                return_value=262144 if offset_fetch == "smaller_cap" else 65536,
            )
            offset_cursor = cursor_for(10)
        if offset_fetch == "disabled":
            app.config["BQ_FETCH_MAX_MB"] = None
        if offset_fetch == "download":
            with fetch_memory_cap_disabled():
                BigQueryEngineSpec.fetch_data(offset_cursor)
        else:
            BigQueryEngineSpec.fetch_data(offset_cursor)

        cache = QueryCacheManager()
        cache.set_query_result(
            key="time-comparison",
            query_result=QueryResult(
                df=pd.DataFrame(main), query="", duration=timedelta(0)
            ),
        )
        assert cache.bq_memory_limited is True
        assert cache.bq_memory_limited_row_count == expected_count
        assert persist.call_args.kwargs["value"]["bq_memory_limited"] is True
        assert (
            persist.call_args.kwargs["value"]["bq_memory_limited_row_count"]
            == expected_count
        )
        assert g.bq_memory_limited is False
        assert g.bq_memory_limited_row_count == 0


def test_fetch_data_empty_result(mocker: MockerFixture) -> None:
    """
    Test that fetch_data handles an empty result set gracefully.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    cursor = mock.MagicMock()
    cursor.fetchmany.return_value = []

    flask_g, _ = _patch_bq_fetch_deps(mocker, max_mb=200)

    result = BigQueryEngineSpec.fetch_data(cursor, limit=100)

    assert result == []
    assert flask_g.bq_memory_limited is False
    assert flask_g.bq_memory_limited_row_count == 0


def test_fetch_data_fallback_on_exception(mocker: MockerFixture) -> None:
    """
    Test that fetch_data falls back to the parent implementation when the
    progressive fetch raises an exception.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    cursor = mock.MagicMock()
    cursor.fetchmany.side_effect = RuntimeError("cursor error")
    cursor.fetchall.return_value = [(1, "a"), (2, "b")]
    cursor.description = [("col1", None), ("col2", None)]

    flask_g, _ = _patch_bq_fetch_deps(mocker, max_mb=200)

    result = BigQueryEngineSpec.fetch_data(cursor, limit=None)

    assert result == [(1, "a"), (2, "b")]
    assert flask_g.bq_memory_limited is False
    assert flask_g.bq_memory_limited_row_count == 2


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("failure_stage", ["probe", "second_batch", "estimate"])
def test_fetch_data_does_not_discard_sample_after_error(
    mocker: MockerFixture, bounded: bool, failure_stage: str
) -> None:
    """A failure after consuming rows must not return only the cursor remainder."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.db_engine_specs.exceptions import SupersetDBAPIConnectionError
    from superset.sql.execution.executor import _LimitedCursor

    _, app = _patch_bq_fetch_deps(mocker)
    mocker.patch("superset.db_engine_specs.bigquery.has_app_context", return_value=True)
    app.config = {"BQ_FETCH_MAX_MB": 1}
    mocker.patch("superset.db_engine_specs.bigquery._BQ_INITIAL_SAMPLE_ROWS", 2)
    mocker.patch.object(
        BigQueryEngineSpec,
        "get_dbapi_exception_mapping",
        return_value={OSError: SupersetDBAPIConnectionError},
    )
    # Two ~600 KB rows exceed 1 MiB (EOF probe); ~300 KB rows leave room
    # for a second batch after the two-row sample.
    probe_cell_bytes = 600_000
    second_batch_cell_bytes = 300_000
    cell_bytes = (
        probe_cell_bytes if failure_stage == "probe" else second_batch_cell_bytes
    )
    row = ("x" * cell_bytes,)
    cursor = mock.MagicMock()
    cursor.description = [("n", "STRING", None, None, None, None, None)]
    cursor.fetchmany.side_effect = (
        [[row, row]]
        if failure_stage == "estimate"
        else [[row, row], OSError("read failed")]
    )
    cursor.fetchall.return_value = [row]
    if failure_stage == "estimate":
        mocker.patch(
            "superset.db_engine_specs.bigquery.sys.getsizeof",
            side_effect=OSError("read failed"),
        )

    with pytest.raises(SupersetDBAPIConnectionError, match="read failed"):
        BigQueryEngineSpec.fetch_data(_LimitedCursor(cursor, 5) if bounded else cursor)

    assert cursor.fetchmany.call_count == (1 if failure_stage == "estimate" else 2)
    cursor.fetchall.assert_not_called()


def test_fetch_data_converts_bigquery_row_objects(mocker: MockerFixture) -> None:
    """
    Test that BigQuery Row objects are converted to plain values.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    class FakeRow:
        """Mimics google.cloud.bigquery.table.Row"""

        def __init__(self, vals: tuple[Any, ...]) -> None:
            self._vals = vals

        def values(self) -> tuple[Any, ...]:
            return self._vals

    FakeRow.__name__ = "Row"

    rows = [FakeRow((1, "a")), FakeRow((2, "b"))]

    cursor = mock.MagicMock()
    cursor.fetchmany.return_value = rows

    flask_g, _ = _patch_bq_fetch_deps(mocker, max_mb=200)

    result = BigQueryEngineSpec.fetch_data(cursor, limit=100)

    assert result == [(1, "a"), (2, "b")]
    assert flask_g.bq_memory_limited is False


def _bq_rows_over_one_mb_budget(
    mocker: MockerFixture, row_count: int
) -> tuple[list[tuple[int]], mock.MagicMock]:
    """A cursor over ``row_count`` rows estimated at 256 KiB each (4 fit 1 MiB)."""
    mocker.patch("superset.db_engine_specs.bigquery._BQ_INITIAL_SAMPLE_ROWS", 4)
    mocker.patch("superset.db_engine_specs.bigquery.sys.getsizeof", return_value=131072)
    rows = [(i,) for i in range(row_count)]
    remaining = iter(rows)
    cursor = mock.MagicMock()
    cursor.description = [("n", "INTEGER", None, None, None, None, None)]
    cursor.fetchmany.side_effect = lambda size: list(islice(remaining, size))
    cursor.fetchall.side_effect = lambda: list(remaining)
    return rows, cursor


def test_fetch_data_ignores_memory_cap_for_downloads(mocker: MockerFixture) -> None:
    """
    Fetches for downloads (CSV/XLSX exports) are not rendered in the browser,
    so they return every row instead of stopping at ``BQ_FETCH_MAX_MB``.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    flask_g, app = _patch_bq_fetch_deps(mocker, max_mb=1)
    mocker.patch("superset.db_engine_specs.bigquery.has_app_context", return_value=True)
    app.config = {"BQ_FETCH_MAX_MB": 1}
    rows, cursor = _bq_rows_over_one_mb_budget(mocker, row_count=10)

    with fetch_memory_cap_disabled():
        result = BigQueryEngineSpec.fetch_data(cursor)

    assert result == rows
    assert not getattr(result, "truncated", False)
    assert flask_g.bq_memory_limited is False
    assert flask_g.bq_memory_limited_row_count == 10


def test_fetch_data_download_scope_still_honors_row_limit(
    mocker: MockerFixture,
) -> None:
    """Skipping the memory cap keeps the caller's row limit."""
    from superset.db_engine_specs.base import LimitMethod
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    _, app = _patch_bq_fetch_deps(mocker, max_mb=1)
    mocker.patch("superset.db_engine_specs.bigquery.has_app_context", return_value=True)
    app.config = {"BQ_FETCH_MAX_MB": 1}
    mocker.patch.object(BigQueryEngineSpec, "limit_method", LimitMethod.FETCH_MANY)
    rows, cursor = _bq_rows_over_one_mb_budget(mocker, row_count=10)

    with fetch_memory_cap_disabled():
        result = BigQueryEngineSpec.fetch_data(cursor, limit=7)

    assert result == rows[:7]


def test_fetch_data_keeps_memory_cap_outside_download_scope(
    mocker: MockerFixture,
) -> None:
    """On-screen fetches keep the cap once the download scope has exited."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    flask_g, app = _patch_bq_fetch_deps(mocker, max_mb=1)
    mocker.patch("superset.db_engine_specs.bigquery.has_app_context", return_value=True)
    app.config = {"BQ_FETCH_MAX_MB": 1}
    with fetch_memory_cap_disabled():
        pass
    rows, cursor = _bq_rows_over_one_mb_budget(mocker, row_count=10)

    result = BigQueryEngineSpec.fetch_data(cursor)

    assert result == rows[:4]
    assert isinstance(result, FetchedRows)
    assert result.truncated is True
    assert flask_g.bq_memory_limited is True


def _storage_batches() -> list[Any]:
    """Two Storage API record batches with nulls and nested values."""
    import pyarrow as pa

    schema = pa.schema(
        [
            ("n", pa.int64()),
            ("label", pa.string()),
            ("ts", pa.timestamp("us", tz="UTC")),
            ("tags", pa.list_(pa.string())),
        ]
    )
    return [
        pa.RecordBatch.from_pylist(
            [
                {
                    "n": i,
                    "label": None if i % 3 == 0 else f"v{i}",
                    "ts": datetime(2024, 1, 1, 0, 0, i % 60),
                    "tags": [f"t{i}"] if i % 2 else None,
                }
                for i in range(start, start + 5)
            ],
            schema=schema,
        )
        for start in (0, 5)
    ]


def _storage_cursor(
    mocker: MockerFixture,
    batches: list[Any],
    *,
    bqstorage_client: Any = None,
    uses_storage: bool = True,
    billing_project: str = "my-project",
) -> tuple[Any, list[tuple[Any, ...]]]:
    """
    A BigQuery DB-API cursor over ``batches`` read from the Storage API, and
    the rows the DB-API itself returns for them.
    """
    from google.cloud.bigquery.dbapi import _helpers as dbapi_helpers, Cursor

    def storage_rows() -> Any:
        # bigquery_storage_v1.reader._ArrowStreamParser.to_rows
        for batch in batches:
            for row in zip(*batch.columns, strict=True):
                yield dict(zip(batch.schema.names, row, strict=True))

    dbapi_rows = [
        row.values() for row in dbapi_helpers.to_bq_table_rows(storage_rows())
    ]
    connection = SimpleNamespace(
        _client=None,
        _bqstorage_client=bqstorage_client
        if bqstorage_client is not None
        else mock.sentinel.bqstorage_client,
    )
    cursor = Cursor(connection)
    cursor.description = [
        (name, "STRING", None, None, None, None, True)
        for name in batches[0].schema.names
    ]
    query_rows = mock.MagicMock()
    query_rows._should_use_bqstorage.return_value = uses_storage
    query_rows._table.project = "my-project"
    query_rows._billing_project = billing_project
    query_rows.to_arrow_iterable.return_value = iter(batches)
    cursor._query_rows = query_rows

    # What ``Cursor.fetchall`` returns when it reads these batches itself.
    mocker.patch.object(
        Cursor,
        "fetchall",
        autospec=True,
        side_effect=lambda _cursor: list(
            dbapi_helpers.to_bq_table_rows(storage_rows())
        ),
    )
    return cursor, dbapi_rows


def test_download_fetch_reads_storage_batches_by_column(
    mocker: MockerFixture,
) -> None:
    """
    A download reads the Storage API record batches a column at a time instead
    of converting every cell through the DB-API, and returns the same rows.
    """
    from google.cloud.bigquery.dbapi import Cursor

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    flask_g, _ = _patch_bq_fetch_deps(mocker, max_mb=200)
    cursor, dbapi_rows = _storage_cursor(mocker, _storage_batches())

    with fetch_memory_cap_disabled():
        result = BigQueryEngineSpec.fetch_data(cursor, limit=100)

    assert result == dbapi_rows
    assert [type(value) for value in result[1]] == [
        type(value) for value in dbapi_rows[1]
    ]
    Cursor.fetchall.assert_not_called()
    cursor._query_rows.to_arrow_iterable.assert_called_once_with(
        bqstorage_client=mock.sentinel.bqstorage_client, max_stream_count=1
    )
    # The rows are consumed, as after ``fetchall``.
    assert cursor.fetchmany(10) == []
    assert flask_g.bq_memory_limited is False
    assert flask_g.bq_memory_limited_row_count == 10


def test_download_fetch_storage_batches_honor_fetch_many_limit(
    mocker: MockerFixture,
) -> None:
    """The column read keeps ``BaseEngineSpec.fetch_data``'s row limit."""
    from superset.db_engine_specs.base import LimitMethod
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    _patch_bq_fetch_deps(mocker, max_mb=200)
    mocker.patch.object(BigQueryEngineSpec, "limit_method", LimitMethod.FETCH_MANY)
    cursor, dbapi_rows = _storage_cursor(mocker, _storage_batches())

    with fetch_memory_cap_disabled():
        result = BigQueryEngineSpec.fetch_data(cursor, limit=7)

    assert result == dbapi_rows[:7]


def test_download_fetch_without_storage_read_uses_dbapi(
    mocker: MockerFixture,
) -> None:
    """
    A result the DB-API would page through the REST API (small or cached
    results) keeps the DB-API fetch, whose value conversion differs.
    """
    from google.cloud.bigquery.dbapi import Cursor

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    _patch_bq_fetch_deps(mocker, max_mb=200)
    cursor, dbapi_rows = _storage_cursor(mocker, _storage_batches(), uses_storage=False)

    with fetch_memory_cap_disabled():
        result = BigQueryEngineSpec.fetch_data(cursor)

    assert result == dbapi_rows
    Cursor.fetchall.assert_called_once()
    cursor._query_rows.to_arrow_iterable.assert_not_called()


def test_download_fetch_result_in_other_project_uses_dbapi(
    mocker: MockerFixture,
) -> None:
    """
    A result table outside the client's project keeps the DB-API read, whose
    read session is opened in the table's project.
    """
    from google.cloud.bigquery.dbapi import Cursor

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    _patch_bq_fetch_deps(mocker, max_mb=200)
    cursor, dbapi_rows = _storage_cursor(
        mocker, _storage_batches(), billing_project="other-project"
    )

    with fetch_memory_cap_disabled():
        result = BigQueryEngineSpec.fetch_data(cursor)

    assert result == dbapi_rows
    Cursor.fetchall.assert_called_once()
    cursor._query_rows.to_arrow_iterable.assert_not_called()


def test_download_fetch_after_fetching_started_uses_dbapi(
    mocker: MockerFixture,
) -> None:
    """Rows the DB-API already started reading are not read a second time."""
    from google.cloud.bigquery.dbapi import Cursor

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    _patch_bq_fetch_deps(mocker, max_mb=200)
    cursor, _ = _storage_cursor(mocker, _storage_batches())
    cursor._query_data = iter(())

    with fetch_memory_cap_disabled():
        BigQueryEngineSpec.fetch_data(cursor)

    Cursor.fetchall.assert_called_once()
    cursor._query_rows.to_arrow_iterable.assert_not_called()


def test_download_fetch_storage_error_is_mapped(mocker: MockerFixture) -> None:
    """A Storage API failure surfaces like any other fetch error."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled

    _patch_bq_fetch_deps(mocker, max_mb=200)
    cursor, _ = _storage_cursor(mocker, _storage_batches())
    cursor._query_rows.to_arrow_iterable.side_effect = RuntimeError("stream reset")
    mapped = mocker.patch.object(
        BigQueryEngineSpec,
        "get_dbapi_mapped_exception",
        return_value=ValueError("mapped"),
    )

    with fetch_memory_cap_disabled(), pytest.raises(ValueError, match="mapped"):
        BigQueryEngineSpec.fetch_data(cursor)

    assert str(mapped.call_args.args[0]) == "stream reset"


@pytest.mark.parametrize("max_mb", [None, 0])
def test_fetch_data_memory_cap_can_be_disabled(
    mocker: MockerFixture, max_mb: int | None
) -> None:
    """``BQ_FETCH_MAX_MB = None`` (or ``0``) turns the cap off."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    flask_g, app = _patch_bq_fetch_deps(mocker)
    mocker.patch("superset.db_engine_specs.bigquery.has_app_context", return_value=True)
    app.config = {"BQ_FETCH_MAX_MB": max_mb}
    rows, cursor = _bq_rows_over_one_mb_budget(mocker, row_count=10)

    result = BigQueryEngineSpec.fetch_data(cursor)

    assert result == rows
    assert flask_g.bq_memory_limited is False


@pytest.mark.parametrize("max_mb", [200, None, 0])
def test_has_fetch_memory_cap(mocker: MockerFixture, max_mb: int | None) -> None:
    """
    Engines that can truncate fetches report a memory cap whatever its current
    setting, so cached results stay keyed apart from downloads when it changes.
    """
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    _, app = _patch_bq_fetch_deps(mocker)
    mocker.patch("superset.db_engine_specs.bigquery.has_app_context", return_value=True)
    app.config = {"BQ_FETCH_MAX_MB": max_mb}

    assert BigQueryEngineSpec.has_fetch_memory_cap() is True
    assert BaseEngineSpec.has_fetch_memory_cap() is False


def test_string_literal_with_apostrophe() -> None:
    """
    Test that string literals containing apostrophes are properly escaped
    for BigQuery using backslash escaping.

    BigQuery requires backslash escaping for single quotes ('O\\'Brien').
    Doubled single quotes ('O''Brien') are NOT valid — BigQuery parses them
    as two concatenated string literals, causing a syntax error.
    The upstream sqlalchemy-bigquery dialect uses ``repr()`` which switches
    to double-quote delimiters when the value contains an apostrophe.
    Double-quoted tokens are identifiers in BigQuery, causing syntax errors.
    """
    from sqlalchemy import column as sa_column

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec  # noqa: F811

    # Trigger module load to ensure the monkey-patch is applied
    assert BigQueryEngineSpec is not None

    dialect = BigQueryDialect()

    stmt = select(sa_column("name")).where(sa_column("name") == "Fernando's")
    compiled_sql = str(
        stmt.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )

    # The compiled SQL must use single-quoted literal with backslash-escaped
    # apostrophes.  Doubled single quotes are NOT valid in BigQuery.
    assert "= 'Fernando\\'s'" in compiled_sql
    # Must NOT contain doubled-quote escaping (BigQuery rejects this)
    assert "''" not in compiled_sql
    # Must NOT contain double-quoted identifiers
    assert '\\"' not in compiled_sql


def test_string_literal_without_apostrophe() -> None:
    """
    Test that normal string literals (without apostrophes) still compile
    correctly after the monkey-patch.
    """
    from sqlalchemy import column as sa_column

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec  # noqa: F811

    assert BigQueryEngineSpec is not None

    dialect = BigQueryDialect()

    stmt = select(sa_column("name")).where(sa_column("name") == "Fernando")
    compiled_sql = str(
        stmt.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )

    assert "= 'Fernando'" in compiled_sql


def test_string_literal_in_filter_with_apostrophe() -> None:
    """
    Test that IN filters with apostrophes in values compile correctly
    using backslash escaping.
    """
    from sqlalchemy import column as sa_column

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec  # noqa: F811

    assert BigQueryEngineSpec is not None

    dialect = BigQueryDialect()

    stmt = select(sa_column("name")).where(
        sa_column("name").in_(["Fernando's", "O'Brien"])
    )
    compiled_sql = str(
        stmt.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )

    assert "'Fernando\\'s'" in compiled_sql
    assert "'O\\'Brien'" in compiled_sql
    # Must NOT contain doubled-quote escaping
    assert "''" not in compiled_sql


def test_process_string_literal_directly() -> None:
    """
    Test _process_string_literal covers backslash escaping for apostrophes,
    control-character escaping (newline/CR/tab/etc.), the ``\\xhh`` fallback
    for control chars without a named escape, and pass-through for printable
    Unicode and other characters BigQuery accepts unescaped.
    """
    from superset.db_engine_specs.bigquery import _process_string_literal

    # Plain values
    assert _process_string_literal("hello") == "'hello'"
    assert _process_string_literal("") == "''"

    # Apostrophes (the original fix)
    assert _process_string_literal("O'Brien") == "'O\\'Brien'"
    assert _process_string_literal("it's a test") == "'it\\'s a test'"

    # Backslashes must be escaped before apostrophes
    assert _process_string_literal("C:\\path") == "'C:\\\\path'"
    assert _process_string_literal("it's C:\\path") == "'it\\'s C:\\\\path'"

    # Literal backslash followed by 'n' (two characters, not a newline)
    # must produce the two-char sequence '\\n' (escaped backslash + n) so
    # BigQuery does not misread it as a newline escape.
    assert _process_string_literal("\\n") == "'\\\\n'"

    # Control characters must be escaped using named escapes — BigQuery
    # rejects literal control characters inside quoted strings.
    assert _process_string_literal("foo\nbar") == "'foo\\nbar'"
    assert _process_string_literal("foo\rbar") == "'foo\\rbar'"
    assert _process_string_literal("foo\tbar") == "'foo\\tbar'"
    assert _process_string_literal("a\bb\fc\vd\ae") == "'a\\bb\\fc\\vd\\ae'"

    # Control characters without a named escape fall through to ``\\xhh``.
    assert _process_string_literal("null\0byte") == "'null\\x00byte'"
    assert _process_string_literal("a\x01b") == "'a\\x01b'"
    assert _process_string_literal("a\x1bb") == "'a\\x1bb'"
    assert _process_string_literal("a\x7fb") == "'a\\x7fb'"

    # Double quotes do NOT need escaping in single-quoted BigQuery literals.
    assert _process_string_literal('say "hello"') == "'say \"hello\"'"

    # Printable Unicode and percent signs pass through unchanged.
    assert _process_string_literal("café") == "'café'"
    assert _process_string_literal("日本") == "'日本'"
    assert _process_string_literal("100%") == "'100%'"

    # Combined: apostrophe + newline + backslash + unicode.
    assert _process_string_literal("it's\nC:\\café") == "'it\\'s\\nC:\\\\café'"


def test_process_string_literal_no_literal_control_chars() -> None:
    """
    Regression test for the issue raised in PR #38835 review: BigQuery
    rejects literal control characters inside quoted string literals, so the
    output must never contain them as literal characters.
    """
    from superset.db_engine_specs.bigquery import _process_string_literal

    for char in ["\n", "\r", "\t", "\b", "\f", "\v", "\a", "\0", "\x01", "\x7f"]:
        result = _process_string_literal(f"prefix{char}suffix")
        assert char not in result, (
            f"Literal {char!r} leaked into output {result!r}; "
            "BigQuery would reject this literal."
        )


def test_string_literal_with_newline_in_filter() -> None:
    """
    End-to-end regression test for @rusackas's review feedback on PR #38835:
    a filter value containing a newline must compile to valid BigQuery SQL
    using the ``\\n`` escape sequence, not a literal newline.
    """
    from sqlalchemy import column as sa_column

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec  # noqa: F811

    assert BigQueryEngineSpec is not None

    dialect = BigQueryDialect()
    stmt = select(sa_column("note")).where(sa_column("note") == "line1\nline2")
    compiled_sql = str(
        stmt.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
    )

    # Must use the escape sequence form, not a literal newline.
    assert "'line1\\nline2'" in compiled_sql
    assert "\n" not in compiled_sql.split("note")[-1]


def test_literal_processor_non_bigquery_dialect() -> None:
    """
    Test that BigQuerySafeString.literal_processor falls back to the parent
    implementation when used with a non-BigQuery dialect.
    """
    from sqlalchemy import create_engine

    from superset.db_engine_specs.bigquery import (
        _monkeypatch_bigquery_string_literal,  # noqa: F811
    )

    _monkeypatch_bigquery_string_literal()

    safe_cls = BigQueryDialect.colspecs[sqltypes.String]
    instance = safe_cls()

    # Use a non-BigQuery dialect (sqlite)
    sqlite_dialect = create_engine("sqlite://").dialect
    processor = instance.literal_processor(sqlite_dialect)

    # The fallback processor should still produce a valid quoted string
    assert processor is not None


def test_monkeypatch_is_applied() -> None:
    """
    Test that _monkeypatch_bigquery_string_literal installs the custom
    type decorator into BigQueryDialect.colspecs.
    """
    from sqlalchemy.sql import sqltypes as sa_sqltypes

    from superset.db_engine_specs.bigquery import (
        BigQueryEngineSpec,  # noqa: F811
    )

    assert BigQueryEngineSpec is not None

    colspecs = BigQueryDialect.colspecs
    assert sa_sqltypes.String in colspecs
    safe_cls = colspecs[sa_sqltypes.String]
    assert safe_cls.__name__ == "BigQuerySafeString"


def test_literal_processor_returns_process_string_literal_for_bigquery() -> None:
    """
    Test that BigQuerySafeString.literal_processor returns the
    _process_string_literal function when given a BigQuery dialect,
    and that calling it produces correctly escaped output.
    """
    from superset.db_engine_specs.bigquery import (
        _monkeypatch_bigquery_string_literal,
        _process_string_literal,
    )

    _monkeypatch_bigquery_string_literal()

    safe_cls = BigQueryDialect.colspecs[sqltypes.String]
    instance = safe_cls()

    dialect = BigQueryDialect()
    processor = instance.literal_processor(dialect)

    assert processor is _process_string_literal
    assert processor("O'Brien") == "'O\\'Brien'"
    assert processor("plain") == "'plain'"


def test_monkeypatch_handles_missing_bigquery_package() -> None:
    """
    Test that _monkeypatch_bigquery_string_literal gracefully handles
    the case where sqlalchemy_bigquery is not installed.
    """
    import builtins

    from superset.db_engine_specs.bigquery import (
        _monkeypatch_bigquery_string_literal,
    )

    original_import = builtins.__import__

    def mock_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "sqlalchemy_bigquery":
            raise ImportError("mocked missing package")
        return original_import(name, *args, **kwargs)

    with mock.patch("builtins.__import__", side_effect=mock_import):
        # Should not raise — the except ImportError branch handles it
        _monkeypatch_bigquery_string_literal()


def test_identifier_quote_uses_backticks() -> None:
    """BigQuery quotes identifiers with backticks, not ANSI double quotes, and
    escapes an embedded backtick with a backslash rather than by doubling it."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    assert BigQueryEngineSpec.get_public_information()["identifier_quote"] == {
        "start": "`",
        "end": "`",
        "escape_by_doubling": False,
    }


def test_where_latest_partition_filters_null_partitions(
    mocker: MockerFixture,
) -> None:
    """
    Test that get_max_partition_id excludes __NULL__ and __UNPARTITIONED__.

    When a table has NULL values in the partitioning column, BigQuery creates a
    partition named __NULL__. If no explicit WHERE filter is applied during
    the initial scan, BigQuery may also report an __UNPARTITIONED__ partition.
    Both of these special IDs sort lexicographically higher than numeric
    YYYYMMDD strings and would otherwise become max(partition_id), causing
    PARSE_DATE('%Y%m%d', '__NULL__') to fail.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    database = mock.MagicMock()
    engine = mock.MagicMock()
    engine_ctx = mock.MagicMock()
    engine_ctx.__enter__.return_value = engine
    mocker.patch.object(BigQueryEngineSpec, "get_engine", return_value=engine_ctx)

    # Mock the partition metadata query: __NULL__ partitions are filtered out
    cursor_mock = mock.MagicMock()
    cursor_mock.fetchone.return_value = ("20251231",)
    raw_conn_mock = mock.MagicMock()
    raw_conn_mock.cursor.return_value = cursor_mock
    database.get_raw_connection.return_value.__enter__.return_value = raw_conn_mock
    database.get_dialect.return_value = BigQueryDialect()

    # Mock time_partitioning to identify the partition column
    client = mocker.patch.object(BigQueryEngineSpec, "_get_client").return_value
    bq_table_mock = mock.MagicMock()
    bq_table_mock.time_partitioning.field = "partition_date"
    client.get_table.return_value = bq_table_mock

    table = Table("test_table", "test_dataset", "test_project")

    # Ensure the generated SQL filters out __NULL__ and __UNPARTITIONED__
    max_partition = BigQueryEngineSpec.get_max_partition_id(database, table)
    assert max_partition == "20251231"

    # The returned SQL should be the result of filtering, not one of the special IDs
    executed_sql = cursor_mock.execute.call_args[0][0]
    assert "__NULL__" in executed_sql or "NOT IN" in executed_sql
    assert "__UNPARTITIONED__" in executed_sql or "NOT IN" in executed_sql


def test_where_latest_partition_skips_where_clause_when_max_is_none(
    mocker: MockerFixture,
) -> None:
    """
    Test that where_latest_partition leaves the query untouched when the table
    has only reserved partitions and get_max_partition_id returns None.

    Without the guard, the filter would compile to
    PARSE_DATE('%Y%m%d', None), which fails at query time.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    database = mock.MagicMock()

    # All partitions are reserved, so the aggregate returns NULL
    cursor_mock = mock.MagicMock()
    cursor_mock.fetchone.return_value = (None,)
    raw_conn_mock = mock.MagicMock()
    raw_conn_mock.cursor.return_value = cursor_mock
    database.get_raw_connection.return_value.__enter__.return_value = raw_conn_mock
    database.get_dialect.return_value = BigQueryDialect()

    client = mocker.patch.object(BigQueryEngineSpec, "_get_client").return_value
    bq_table_mock = mock.MagicMock()
    bq_table_mock.time_partitioning.field = "partition_date"
    client.get_table.return_value = bq_table_mock

    table = Table("test_table", "test_dataset", "test_project")
    query = select(column("foo"))

    filtered = BigQueryEngineSpec.where_latest_partition(database, table, query)

    # No WHERE clause was appended: the query is returned unchanged
    assert filtered is query
    assert not query.whereclause


def _struct_schema() -> list[SchemaField]:
    return [
        SchemaField("date", "DATE"),
        SchemaField(
            "calendar",
            "RECORD",
            fields=[
                SchemaField("day_num_of_month", "INTEGER"),
                SchemaField("day", "STRING"),
                SchemaField("client_year", "INTEGER"),
                SchemaField(
                    "client",
                    "RECORD",
                    fields=[
                        SchemaField("week_number", "INTEGER"),
                        SchemaField("week_start_date", "DATE"),
                    ],
                ),
            ],
        ),
        SchemaField("currency", "STRING"),
        SchemaField("event_count", "INTEGER"),
    ]


def _top_level_columns(schema: list[SchemaField]) -> list[ResultSetColumnType]:
    return [
        ResultSetColumnType(
            name=field.name,
            column_name=field.name,
            type=field.field_type,
            is_dttm=field.field_type == "DATE",
        )
        for field in schema
    ]


EXPANDED_STRUCT_NAMES = [
    "date",
    "calendar",
    "calendar.day_num_of_month",
    "calendar.day",
    "calendar.client_year",
    "calendar.client",
    "calendar.client.week_number",
    "calendar.client.week_start_date",
    "currency",
    "event_count",
]


def test_expand_nested_columns_adds_struct_fields() -> None:
    """
    STRUCT members dropped by ``cursor.description`` are added as dotted columns.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    schema = _struct_schema()
    columns = _top_level_columns(schema)
    cursor = SimpleNamespace(_query_rows=SimpleNamespace(schema=schema))

    result = BigQueryEngineSpec.expand_nested_columns(cursor, columns)

    assert [col["column_name"] for col in result] == EXPANDED_STRUCT_NAMES
    assert result[0] is columns[0]
    assert result[1] is columns[1]
    assert result[8] is columns[2]
    assert result[9] is columns[3]
    by_name = {col["column_name"]: col for col in result}
    assert by_name["calendar.day"]["type"] == "STRING"
    assert by_name["calendar.day"]["type_generic"] == GenericDataType.STRING
    assert by_name["calendar.day"]["is_dttm"] is False
    assert by_name["calendar.day"]["nested_field"] is True
    assert "nested_field" not in by_name["calendar"]
    assert by_name["calendar.day_num_of_month"]["type_generic"] == (
        GenericDataType.NUMERIC
    )
    assert by_name["calendar.client"]["type"] == "RECORD"
    assert by_name["calendar.client"]["type_generic"] is None
    week_start = by_name["calendar.client.week_start_date"]
    assert week_start["type"] == "DATE"
    assert week_start["is_dttm"] is True
    assert week_start["type_generic"] == GenericDataType.TEMPORAL


def test_expand_nested_columns_skips_repeated_record_children() -> None:
    """
    Children of an ARRAY<STRUCT> are not selectable as ``a.b`` and are skipped;
    REPEATED members are typed as arrays, like the inspector does.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    schema = [
        SchemaField(
            "calendar",
            "RECORD",
            fields=[
                SchemaField("tags", "STRING", mode="REPEATED"),
                SchemaField("dates", "DATE", mode="REPEATED"),
                SchemaField(
                    "items",
                    "RECORD",
                    mode="REPEATED",
                    fields=[SchemaField("sku", "STRING")],
                ),
            ],
        ),
        SchemaField(
            "trailer",
            "RECORD",
            mode="REPEATED",
            fields=[SchemaField("key", "STRING"), SchemaField("value", "STRING")],
        ),
    ]
    cursor = SimpleNamespace(_query_rows=SimpleNamespace(schema=schema))

    result = BigQueryEngineSpec.expand_nested_columns(
        cursor, _top_level_columns(schema)
    )

    assert [col["column_name"] for col in result] == [
        "calendar",
        "calendar.tags",
        "calendar.dates",
        "calendar.items",
        "trailer",
    ]
    for col in result[1:4]:
        assert col["type"] == "ARRAY"
        assert col["type_generic"] is None
        assert col["is_dttm"] is False
        assert col["nested_field"] is True


@pytest.mark.parametrize(
    "cursor",
    [
        SimpleNamespace(_query_rows=None, query_job=None),
        SimpleNamespace(),
        SimpleNamespace(
            _query_rows=None,
            query_job=SimpleNamespace(result=mock.Mock(side_effect=AssertionError)),
        ),
    ],
)
def test_expand_nested_columns_without_schema_is_noop(cursor: Any) -> None:
    """
    Without a result schema on the cursor the columns are returned unchanged.

    ``query_job`` is never read, since it costs an API call.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    columns = _top_level_columns(_struct_schema())

    assert BigQueryEngineSpec.expand_nested_columns(cursor, columns) is columns


def test_expand_nested_columns_schema_length_mismatch_is_noop() -> None:
    """
    A schema that does not line up with the columns is ignored.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    schema = _struct_schema()
    columns = _top_level_columns(schema)
    cursor = SimpleNamespace(_query_rows=SimpleNamespace(schema=schema[:2]))

    assert BigQueryEngineSpec.expand_nested_columns(cursor, columns) == columns


def test_expand_nested_columns_reads_real_dbapi_cursor(mocker: MockerFixture) -> None:
    """
    The nested schema is read from the DB-API cursor without an extra API call.
    """
    from google.cloud.bigquery.dbapi import Connection

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    schema = _struct_schema()
    client = mocker.MagicMock()
    client.query_and_wait.return_value = SimpleNamespace(
        schema=schema, total_rows=0, num_dml_affected_rows=None, job_id=None
    )
    cursor = Connection(client=client).cursor()
    cursor.execute("SELECT * FROM t")

    result = BigQueryEngineSpec.expand_nested_columns(
        cursor, _top_level_columns(schema)
    )

    assert [col["column_name"] for col in result] == EXPANDED_STRUCT_NAMES
    client.get_job.assert_not_called()


def test_expand_nested_columns_keeps_user_alias() -> None:
    """
    A selected column already named like a STRUCT member is not duplicated.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    schema = [
        SchemaField(
            "calendar",
            "RECORD",
            fields=[SchemaField("day", "STRING"), SchemaField("year", "INTEGER")],
        ),
        SchemaField("calendar.day", "STRING"),
    ]
    columns = _top_level_columns(schema)
    cursor = SimpleNamespace(_query_rows=SimpleNamespace(schema=schema))

    result = BigQueryEngineSpec.expand_nested_columns(cursor, columns)

    assert [col["column_name"] for col in result] == [
        "calendar",
        "calendar.year",
        "calendar.day",
    ]
    assert result[2] is columns[1]


@pytest.mark.parametrize(
    "value,accuracy,row_security,expected",
    [
        ("0", "PRECISE", False, 0),
        ("100", "PRECISE", False, 100),
        (str(2**60 + 1), "PRECISE", False, 2**60 + 1),
        ("101", "LOWER_BOUND", False, 101),
        ("100", "LOWER_BOUND", False, 100),
        ("101", "UPPER_BOUND", False, 101),
        ("100", "UPPER_BOUND", False, 100),
        ("0", "UNKNOWN", False, 0),
        ("101", None, False, 101),
        ("101", "PRECISE", True, None),
        (None, "PRECISE", False, None),
        ("masked", "PRECISE", False, None),
        ("1.5", "PRECISE", False, None),
        (True, "PRECISE", False, None),
        (-1, "PRECISE", False, None),
        pytest.param("9" * 5000, "PRECISE", False, None, id="exceeds-int-digit-limit"),
    ],
)
def test_warning_dry_run_uses_execution_client_and_raw_statistics(
    mocker: MockerFixture,
    value: object,
    accuracy: str | None,
    row_security: bool,
    expected: int | None,
) -> None:
    """Exercise the SDK and driver's real connection shapes without a warehouse."""
    from google.auth.credentials import AnonymousCredentials
    from google.cloud.bigquery import Client, QueryJob
    from sqlalchemy import create_engine

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.utils.core import QuerySource

    assert BigQueryEngineSpec.get_query_cost_warning_metric() == "bytes_processed"

    # Patch only credential discovery; let the installed driver construct its client.
    mocker.patch(
        "google.auth.default", return_value=(AnonymousCredentials(), "project")
    )
    engine = create_engine(
        "bigquery://project/dataset?location=EU&priority=BATCH&maximum_bytes_billed=10000"
    )
    database = mocker.MagicMock()
    database.mutate_sql_based_on_config.side_effect = lambda sql, **kwargs: sql
    connection = engine.raw_connection()
    database.get_raw_connection.return_value.__enter__.return_value = connection
    client = connection.driver_connection._client
    assert isinstance(client, Client)
    job = QueryJob.from_api_repr(
        {
            "jobReference": {
                "jobId": "dry-run",
                "projectId": "project",
                "location": "EU",
            },
            "configuration": {"query": {"query": "SELECT 1"}, "dryRun": True},
            "statistics": {
                "query": {
                    "totalBytesProcessed": value,
                    "totalBytesProcessedAccuracy": accuracy,
                },
                "rowLevelSecurityStatistics": {"rowLevelSecurityApplied": row_security},
            },
        },
        client,
    )
    api_call = mocker.patch.object(client, "_call_api", return_value=job._properties)
    query = mocker.spy(client, "query")
    try:
        estimate = BigQueryEngineSpec.estimate_query_cost_for_warning(
            database, "project", "dataset", "SELECT 1"
        )
        query.assert_called_once()
        assert estimate.accuracy == (None if row_security else accuracy)
        assert bool(estimate.unavailable_reason) is row_security
        assert estimate.value == expected
        if row_security:
            assert estimate.unavailable_reason is not None
            assert "row-level security" in estimate.unavailable_reason
        if value == str(2**60 + 1):
            assert estimate.value == 2**60 + 1
        config = query.call_args.kwargs["job_config"]
        assert config.dry_run is True
        submitted = api_call.call_args.kwargs["data"]
        assert submitted["configuration"]["dryRun"] is True
        assert submitted["configuration"]["query"]["defaultDataset"] == {
            "projectId": "project",
            "datasetId": "dataset",
        }
        assert submitted["configuration"]["query"]["priority"] == "BATCH"
        assert submitted["configuration"]["query"]["maximumBytesBilled"] == "10000"
        assert submitted["jobReference"]["location"] == "EU"
        assert query.call_args.kwargs["job_retry"] is None
        assert client.project == "project"
        assert client.location == "EU"
        defaults = client.default_query_job_config
        assert defaults.default_dataset.dataset_id == "dataset"
        assert defaults.priority == "BATCH"
        assert defaults.maximum_bytes_billed == 10000
        database.get_raw_connection.assert_called_once_with(
            catalog="project", schema="dataset", source=QuerySource.SQL_LAB
        )
    finally:
        connection.close()
        engine.dispose()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT PARSE_DATE('%%Y-%%m-%%d', '2026-01-01')",
        "SELECT '50%'",
        "SELECT '%%%%'",
        "SELECT 1",
        "SELECT 1 UNION ALL SELECT 2",
    ],
)
def test_warning_sql_matches_dbapi_execution_formatting(
    mocker: MockerFixture, sql: str
) -> None:
    """The direct dry run and SQL Lab execution send identical SQL to BigQuery."""
    from google.auth.credentials import AnonymousCredentials
    from google.cloud.bigquery import Client, QueryJob
    from google.cloud.bigquery.dbapi import Connection

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    client = Client(project="project", credentials=AnonymousCredentials())
    connection = Connection(client=client, prefer_bqstorage_client=False)
    database = mocker.MagicMock()
    database.mutate_sql_based_on_config.side_effect = lambda sql, **kwargs: sql
    database.get_raw_connection.return_value.__enter__.return_value = SimpleNamespace(
        driver_connection=connection
    )
    job = QueryJob("dry-run", sql, client)
    api_call = mocker.patch.object(client, "_call_api", return_value=job._properties)
    process = mocker.spy(BigQueryEngineSpec, "process_statement")
    try:
        BigQueryEngineSpec.estimate_query_cost_for_warning(
            database, "project", "dataset", sql
        )
        process.assert_called_once()
        api_call.assert_called_once()
        warning_request = api_call.call_args.kwargs["data"]
        assert warning_request["configuration"]["dryRun"] is True

        # Supply completed REST responses for either jobs.query or jobs.insert.
        api_call.reset_mock()
        api_call.return_value = {
            "jobReference": {"projectId": "project", "jobId": "execution"},
            "configuration": {"query": {"query": sql}},
            "status": {"state": "DONE"},
            "jobComplete": True,
            "schema": {"fields": []},
            "totalRows": "0",
            "rows": [],
        }
        BigQueryEngineSpec.execute(connection.cursor(), process.spy_return, database)
        execution_request = api_call.call_args_list[0].kwargs["data"]
        execution_sql = (
            execution_request["configuration"]["query"]["query"]
            if "configuration" in execution_request
            else execution_request["query"]
        )
        assert warning_request["configuration"]["query"]["query"] == execution_sql
        assert " ".join(execution_sql.split()) == sql
    finally:
        connection.close()
        client.close()


def test_warning_dry_run_unverified_bigquery_subclass_is_unsupported(
    mocker: MockerFixture,
) -> None:
    """A subclass must explicitly verify warning support before opting in."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    class UnverifiedBigQuery(BigQueryEngineSpec):
        """A connector with unverified dry-run semantics."""

    database = mocker.MagicMock()
    assert UnverifiedBigQuery.get_query_cost_warning_metric() is None
    assert UnverifiedBigQuery.get_query_warning_check() is None
    assert (
        UnverifiedBigQuery.estimate_query_cost_for_warning(
            database, None, "", "SELECT 1"
        ).value
        is None
    )
    database.get_raw_connection.assert_not_called()


@pytest.mark.parametrize(
    "statistics",
    [
        None,
        [],
        {},
        {"query": []},
        {"query": {"totalBytesProcessed": "1"}},
        {
            "query": {
                "totalBytesProcessed": "1",
                "totalBytesProcessedAccuracy": "PRECISE",
            },
            "rowLevelSecurityStatistics": "masked",
        },
        {
            "query": {
                "totalBytesProcessed": "1",
                "totalBytesProcessedAccuracy": "PRECISE",
            },
            "rowLevelSecurityStatistics": {"rowLevelSecurityApplied": "false"},
        },
    ],
)
def test_warning_dry_run_malformed_metadata_is_unavailable(statistics: object) -> None:
    """SDK response metadata must have the documented shape to prove a bound."""
    from google.auth.credentials import AnonymousCredentials
    from google.cloud.bigquery import Client, QueryJob

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    client = Client(project="project", credentials=AnonymousCredentials())
    job = QueryJob("dry-run", "SELECT 1", client)
    job._properties["statistics"] = statistics
    estimate = BigQueryEngineSpec._query_cost_warning_estimate(job)
    assert estimate.value is None or estimate.accuracy is None


def test_warning_dry_run_non_mapping_job_resource_is_unavailable(
    mocker: MockerFixture,
) -> None:
    """A job without a resource mapping cannot prove a bound."""
    from google.auth.credentials import AnonymousCredentials
    from google.cloud.bigquery import Client, QueryJob

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    client = Client(project="project", credentials=AnonymousCredentials())
    job = QueryJob("dry-run", "SELECT 1", client)
    mocker.patch.object(job, "_properties", None)
    assert BigQueryEngineSpec._query_cost_warning_estimate(job).value is None


@pytest.mark.parametrize("sql", ["SELECT 1; SELECT 2", "CREATE TABLE t AS SELECT 1"])
def test_warning_dry_run_unsupported_script_does_not_contact_bigquery(
    mocker: MockerFixture, sql: str
) -> None:
    """Warning estimates do not submit unsupported scripts or CTAS jobs."""
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    database = mocker.MagicMock()
    assert (
        BigQueryEngineSpec.estimate_query_cost_for_warning(
            database, None, "", sql
        ).value
        is None
    )
    database.get_raw_connection.assert_not_called()


@pytest.mark.parametrize("bigquery_driver", [False, True])
def test_warning_dry_run_without_driver_client_does_not_contact_bigquery(
    mocker: MockerFixture, bigquery_driver: bool
) -> None:
    """Only the BigQuery DB-API connection's own SDK client may run the dry run."""
    from google.cloud.bigquery.dbapi import Connection

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    driver_connection = (
        mocker.MagicMock(spec=Connection, _client=object())
        if bigquery_driver
        else object()
    )
    database = mocker.MagicMock()
    database.get_raw_connection.return_value.__enter__.return_value = SimpleNamespace(
        driver_connection=driver_connection
    )
    assert (
        BigQueryEngineSpec.estimate_query_cost_for_warning(
            database, "project", "dataset", "SELECT 1"
        ).value
        is None
    )
    database.get_raw_connection.assert_called_once()
    database.mutate_sql_based_on_config.assert_not_called()


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 501, 502, 503, 504])
def test_warning_transient_provider_errors_require_confirmation(
    mocker: MockerFixture, status: int, wrapped: bool
) -> None:
    """Only recognized server failures become unavailable; client errors still raise."""
    from google.api_core.exceptions import from_http_status, RetryError
    from google.auth.credentials import AnonymousCredentials
    from google.cloud.bigquery import Client
    from google.cloud.bigquery.dbapi import Connection

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.db_engine_specs.query_warning import QueryCostThresholdCheck
    from superset.exceptions import SupersetErrorsException

    client = Client(project="project", credentials=AnonymousCredentials())
    connection = Connection(client=client, prefer_bqstorage_client=False)
    database = mocker.MagicMock(db_engine_spec=BigQueryEngineSpec)
    database.mutate_sql_based_on_config.side_effect = lambda sql, **kwargs: sql
    database.get_raw_connection.return_value.__enter__.return_value = SimpleNamespace(
        driver_connection=connection
    )
    error = from_http_status(status, "provider error")
    if wrapped:
        error = RetryError("retries exhausted", error)
    query = mocker.patch.object(client, "query", side_effect=error)
    try:
        check = QueryCostThresholdCheck("bytes_processed")
        rule = {"enabled": True, "metric": "bytes_processed", "threshold": 10}
        if status in {500, 502, 503, 504}:
            result = check.assess(database, "project", "dataset", "SELECT 1", rule)
            assert result["action"] == "confirm"
            assert result["reason"] == "unavailable"
            assert "temporarily" in result["message"]
        elif status in {400, 404}:
            with pytest.raises(SupersetErrorsException) as caught:
                check.assess(database, "project", "dataset", "SELECT 1", rule)
            assert caught.value.status == 400
            assert caught.value.errors[0].message == "provider error"
        else:
            with pytest.raises(type(error)):
                check.assess(database, "project", "dataset", "SELECT 1", rule)
        query.assert_called_once()
        assert query.call_args.kwargs["job_config"].dry_run is True
    finally:
        connection.close()
        client.close()


def test_get_dbapi_mapped_exception_refresh_error() -> None:
    """
    A rejected service-account key (``invalid_grant``) is a client error, not a 500.
    """
    from google.auth.exceptions import RefreshError

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.db_engine_specs.exceptions import (
        SupersetDBAPIConnectionError,
        SupersetDBAPICredentialsError,
    )

    ex = BigQueryEngineSpec.get_dbapi_mapped_exception(
        RefreshError("invalid_grant: Invalid JWT Signature.")
    )
    assert isinstance(ex, SupersetDBAPICredentialsError)
    assert isinstance(ex, SupersetDBAPIConnectionError)
    assert ex.status == 400


def test_get_catalog_names_quota_exceeded(mocker: MockerFixture) -> None:
    """
    Test that a BigQuery quota error is surfaced as a typed DBAPI error.
    """
    from google.api_core.exceptions import Forbidden

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.db_engine_specs.exceptions import SupersetDBAPIOperationalError

    client = mock.Mock()
    client.list_projects.side_effect = Forbidden(
        "Quota exceeded: Your user exceeded quota for concurrent projects.list "
        "requests",
        errors=[{"reason": "quotaExceeded"}],
    )
    mocker.patch.object(BigQueryEngineSpec, "_get_client", return_value=client)

    with pytest.raises(SupersetDBAPIOperationalError, match="quota exceeded"):
        BigQueryEngineSpec.get_catalog_names(mock.MagicMock(), mock.MagicMock())


def test_get_catalog_names_other_forbidden_propagates(mocker: MockerFixture) -> None:
    """
    Test that non-quota 403 errors are not rewritten.
    """
    from google.api_core.exceptions import Forbidden

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    client = mock.Mock()
    client.list_projects.side_effect = Forbidden("permission denied")
    mocker.patch.object(BigQueryEngineSpec, "_get_client", return_value=client)

    with pytest.raises(Forbidden):
        BigQueryEngineSpec.get_catalog_names(mock.MagicMock(), mock.MagicMock())


def test_get_catalog_names_forbidden_mentioning_quota_propagates(
    mocker: MockerFixture,
) -> None:
    """
    Test that a 403 is only rewritten based on its structured reason, not on
    the word "quota" appearing in the message.
    """
    from google.api_core.exceptions import Forbidden

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    client = mock.Mock()
    client.list_projects.side_effect = Forbidden(
        "Caller does not have permission on the quota project my-quota-project",
        errors=[{"reason": "forbidden"}],
    )
    mocker.patch.object(BigQueryEngineSpec, "_get_client", return_value=client)

    with pytest.raises(Forbidden):
        BigQueryEngineSpec.get_catalog_names(mock.MagicMock(), mock.MagicMock())


@pytest.mark.parametrize(
    "pdf,conversion",
    [
        ("epoch_s", "TIMESTAMP_SECONDS(ts)"),
        ("epoch_ms", "TIMESTAMP_MILLIS(ts)"),
        ("epoch_us", "TIMESTAMP_MICROS(ts)"),
    ],
)
@pytest.mark.parametrize(
    "time_grain,expected_template",
    [
        (
            "PT1S",
            "CAST(TIMESTAMP_SECONDS("
            "UNIX_SECONDS(CAST({conversion} AS TIMESTAMP))"
            ") AS TIMESTAMP)",
        ),
        (
            "PT5M",
            "CAST(TIMESTAMP_SECONDS("
            "5*60 * DIV(UNIX_SECONDS(CAST({conversion} AS TIMESTAMP)), 5*60)"
            ") AS TIMESTAMP)",
        ),
        ("PT1H", "TIMESTAMP_TRUNC({conversion}, HOUR)"),
        ("P1D", "TIMESTAMP_TRUNC({conversion}, DAY)"),
        ("P1Y", "TIMESTAMP_TRUNC({conversion}, YEAR)"),
    ],
)
def test_epoch_column_time_grain_expressions(
    pdf: str, conversion: str, time_grain: str, expected_template: str
) -> None:
    """
    Epoch temporal columns are INT64 in BigQuery, but the epoch conversion
    yields a TIMESTAMP, so grained expressions must resolve the trunc
    function and cast type from that converted type instead of leaving
    ``{func}``/``{type}`` placeholders in the generated SQL.
    """
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    col = column("ts", type_=sqltypes.BigInteger())
    actual = BigQueryEngineSpec.get_timestamp_expr(
        col=col, pdf=pdf, time_grain=time_grain
    )
    assert str(actual) == expected_template.format(conversion=conversion)


def _bigquery_client_mock() -> mock.MagicMock:
    """
    A stand-in for the BigQuery client, so the real DB-API cursor can run.
    """
    client = mock.MagicMock()
    rows = client.query_and_wait.return_value
    rows.schema = None
    rows.total_rows = 0
    rows.num_dml_affected_rows = None
    return client


def _bigquery_engine(client: mock.MagicMock) -> Any:
    """
    An engine on the real dialect and DB-API, talking to a mocked client.
    """
    from sqlalchemy import create_engine

    return create_engine(
        "bigquery://project?user_supplied_client=True",
        connect_args={"client": client},
    )


PERCENT_SQL = [
    "SELECT '100%%'",
    "SELECT '100%'",
    "SELECT '%%%'",
    "SELECT '%s', '%(value)s'",
    "SELECT * FROM t WHERE a LIKE '%%foo%' AND MOD(b, 2) = 0",
    "SELECT 1",
]


@pytest.mark.parametrize("sql", PERCENT_SQL)
def test_execute_keeps_percent_signs(sql: str) -> None:
    """
    The SQL the client receives is the SQL Superset executed.

    The driver's ``_format_operation`` halves ``%%`` even when ``execute`` gets
    no parameters, so ``execute`` has to double the percent signs first. The
    real DB-API cursor is used here, only the client is mocked.
    """
    from google.cloud.bigquery.dbapi import connect

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    client = _bigquery_client_mock()
    cursor = connect(client=client).cursor()
    database = mock.MagicMock()

    BigQueryEngineSpec.execute(cursor, sql, database)

    assert client.query_and_wait.call_args.args[0] == sql


def test_execute_with_cursor_keeps_percent_signs(mocker: MockerFixture) -> None:
    """
    SQL Lab reaches the cursor through ``execute_with_cursor``.
    """
    from google.cloud.bigquery.dbapi import connect

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec

    mocker.patch("superset.db_engine_specs.base.db")
    client = _bigquery_client_mock()
    cursor = connect(client=client).cursor()
    query = mock.MagicMock()

    BigQueryEngineSpec.execute_with_cursor(cursor, "SELECT '100%%'", query)

    assert client.query_and_wait.call_args.args[0] == "SELECT '100%%'"


def test_compiled_query_keeps_percent_signs(mocker: MockerFixture) -> None:
    """
    A chart query keeps its percent signs from compilation to the client.

    ``compile_sqla_query`` halves ``%%`` when the dialect doubles percent signs,
    so the string literal processor has to double them like the rest of the
    compiler does.
    """
    from google.cloud.bigquery.dbapi import connect
    from sqlalchemy import String, text

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.core import Database

    client = _bigquery_client_mock()
    engine = _bigquery_engine(client)
    assert engine.dialect.identifier_preparer._double_percents

    database = Database(database_name="bq", sqlalchemy_uri="bigquery://project")
    get_sqla_engine = mocker.patch.object(Database, "get_sqla_engine")
    get_sqla_engine.return_value.__enter__.return_value = engine

    query = (
        select(column("a"))
        .where(column("a", String) == "x%%y")
        .where(column("b", String) == "50%")
        .where(text("c LIKE '7%%'"))
    )
    sql = database.compile_sqla_query(query)
    expected = "SELECT `a` \nWHERE `a` = 'x%%y' AND `b` = '50%' AND c LIKE '7%%'"
    assert sql == expected

    cursor = connect(client=client).cursor()
    BigQueryEngineSpec.execute(cursor, sql, database)

    assert client.query_and_wait.call_args.args[0] == expected


def test_string_literal_percent_signs_follow_the_dialect() -> None:
    """
    String literals double ``%`` only when the dialect doubles percent signs.
    """
    safe_cls = BigQueryDialect.colspecs[sqltypes.String]

    plain = BigQueryDialect()
    assert not plain.identifier_preparer._double_percents
    assert safe_cls().literal_processor(plain)("a%%b'c") == "'a%%b\\'c'"

    doubling = _bigquery_engine(_bigquery_client_mock()).dialect
    assert doubling.identifier_preparer._double_percents
    assert safe_cls().literal_processor(doubling)("a%%b'c") == "'a%%%%b\\'c'"


@pytest.mark.parametrize("sql", PERCENT_SQL)
def test_driver_sql_without_parameters_keeps_percent_signs(sql: str) -> None:
    """
    The streaming export runs ``exec_driver_sql`` with ``no_parameters``.
    """
    import superset.db_engine_specs.bigquery  # noqa: F401

    client = _bigquery_client_mock()
    with _bigquery_engine(client).connect() as connection:
        connection.execution_options(
            stream_results=True, no_parameters=True
        ).exec_driver_sql(sql)

    assert client.query_and_wait.call_args.args[0] == sql


def test_driver_sql_with_parameters_is_unchanged() -> None:
    """
    With parameters the driver formats the statement, as before.
    """
    import superset.db_engine_specs.bigquery  # noqa: F401

    client = _bigquery_client_mock()
    with _bigquery_engine(client).connect() as connection:
        connection.execution_options(no_parameters=True).exec_driver_sql(
            "SELECT %(value)s, '100%%'", {"value": 1}
        )

    assert client.query_and_wait.call_args.args[0] == "SELECT @`value`, '100%'"


def test_compiled_statement_without_parameters_is_unchanged() -> None:
    """
    A compiled statement has its percent signs doubled by the compiler already.
    """
    from sqlalchemy import text

    import superset.db_engine_specs.bigquery  # noqa: F401

    client = _bigquery_client_mock()
    with _bigquery_engine(client).connect() as connection:
        connection.execution_options(no_parameters=True).execute(text("SELECT '50%'"))

    assert client.query_and_wait.call_args.args[0] == "SELECT '50%'"


def test_bytes_literal_keeps_percent_signs(mocker: MockerFixture) -> None:
    """
    Bytes literals reach the client as written, whichever dialect compiled them.
    """
    from google.cloud.bigquery.dbapi import connect
    from sqlalchemy import LargeBinary, literal

    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.core import Database

    client = _bigquery_client_mock()
    engine = _bigquery_engine(client)
    database = Database(database_name="bq", sqlalchemy_uri="bigquery://project")
    get_sqla_engine = mocker.patch.object(Database, "get_sqla_engine")
    get_sqla_engine.return_value.__enter__.return_value = engine

    query = select(literal(b"50%", LargeBinary), literal(b"a%%b", LargeBinary))
    expected = "SELECT b'50%' AS `anon_1`, b'a%%b' AS `anon_2`"

    # The way Jinja macros and RLS predicates compile: no DB-API, no doubling.
    plain = str(
        query.compile(dialect=BigQueryDialect(), compile_kwargs={"literal_binds": True})
    )
    # The way chart queries compile: doubled, then halved.
    compiled = database.compile_sqla_query(query)

    for sql in (plain, compiled):
        assert sql == expected
        cursor = connect(client=client).cursor()
        BigQueryEngineSpec.execute(cursor, sql, database)
        assert client.query_and_wait.call_args.args[0] == expected
