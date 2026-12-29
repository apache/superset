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
import logging
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.dialects import sqlite

from superset.daos.database import DatabaseDAO
from superset.db_engine_specs.odps import OdpsBaseEngineSpec, OdpsEngineSpec
from superset.models.core import Database
from superset.sql.parse import Partition, Table
from superset.utils import json


def test_odps_properties() -> None:
    assert OdpsEngineSpec.engine == "odps"
    assert OdpsEngineSpec.engine_name == "ODPS (MaxCompute)"
    assert OdpsEngineSpec.default_driver == "odps"
    assert issubclass(OdpsEngineSpec, OdpsBaseEngineSpec)


def test_odps_metadata() -> None:
    metadata = OdpsEngineSpec.metadata
    assert "MaxCompute" in metadata["description"]
    assert "pyodps" in metadata["pypi_packages"]
    assert "odps://" in metadata["connection_string"]


def test_odps_base_engine_spec_get_table_metadata_raises() -> None:
    """OdpsBaseEngineSpec.get_table_metadata must not be called directly."""
    with pytest.raises(NotImplementedError):
        OdpsBaseEngineSpec.get_table_metadata(
            database=MagicMock(),
            table=Table("my_table", None, None),
        )


def test_odps_engine_spec_select_star_no_partition() -> None:
    """select_star for a non-partitioned ODPS table produces a plain SELECT *."""
    database = MagicMock()
    database.backend = "odps"
    database.get_columns.return_value = []
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(dialect=sqlite.dialect())
    )
    dialect = sqlite.dialect()

    sql = OdpsEngineSpec.select_star(
        database=database,
        table=Table("my_table", None, None),
        dialect=dialect,
        limit=100,
        show_cols=False,
        indent=False,
        latest_partition=False,
        partition=None,
    )

    assert "SELECT" in sql
    assert "my_table" in sql


def test_odps_engine_spec_select_star_with_columns() -> None:
    """select_star lists the columns when they are requested."""
    database = MagicMock()
    database.backend = "odps"
    database.get_columns.return_value = [{"column_name": "id"}, {"column_name": "name"}]
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(dialect=sqlite.dialect())
    )

    sql = OdpsEngineSpec.select_star(
        database=database,
        table=Table("my_table", None, None),
        dialect=sqlite.dialect(),
        limit=None,
        show_cols=True,
        indent=False,
        latest_partition=False,
    )

    assert sql.split() == ["SELECT", "id,", "name", "FROM", "my_table"]


def test_odps_engine_spec_select_star_with_partition() -> None:
    """select_star for a partitioned ODPS table adds a WHERE clause."""
    database = MagicMock()
    database.backend = "odps"
    database.get_columns.return_value = []
    database.compile_sqla_query = lambda query, catalog, schema: str(
        query.compile(dialect=sqlite.dialect())
    )
    dialect = sqlite.dialect()
    partition = Partition(is_partitioned_table=True, partition_column=("month",))

    sql = OdpsEngineSpec.select_star(
        database=database,
        table=Table("my_table", None, None),
        dialect=dialect,
        limit=100,
        show_cols=False,
        indent=False,
        latest_partition=False,
        partition=partition,
    )

    assert "WHERE" in sql


def test_is_odps_partitioned_table_non_odps_backend() -> None:
    """Returns (False, []) immediately for non-ODPS databases; no network call made."""
    database = MagicMock()
    database.backend = "postgresql"

    result = DatabaseDAO.is_odps_partitioned_table(database, "some_table")

    assert result == (False, [])


def test_is_odps_partitioned_table_missing_pyodps() -> None:
    """Returns (False, []) with a warning when pyodps is not installed."""
    database = MagicMock()
    database.backend = "odps"
    database.sqlalchemy_uri = (
        "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test"
    )
    database.password = "mysecret"  # noqa: S105

    with patch("superset.daos.database.ODPS", None):
        result = DatabaseDAO.is_odps_partitioned_table(database, "some_table")

    assert result == (False, [])


def test_is_odps_partitioned_table_uri_no_match(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Logs a warning and returns (False, []) when the URI doesn't match the pattern."""
    database = MagicMock()
    database.backend = "odps"
    database.sqlalchemy_uri = "odps://invalid-uri-format"
    database.password = "secret"  # noqa: S105

    with patch("superset.daos.database.ODPS", MagicMock()):
        with caplog.at_level(logging.WARNING, logger="superset.daos.database"):
            result = DatabaseDAO.is_odps_partitioned_table(database, "some_table")

    assert result == (False, [])
    assert "did not match" in caplog.text


def test_is_odps_partitioned_table_partitioned() -> None:
    """Returns (True, [field_names]) for a partitioned ODPS table."""
    database = MagicMock()
    database.backend = "odps"
    database.sqlalchemy_uri = (
        "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test"
    )
    database.password = "mysecret"  # noqa: S105

    mock_partition = MagicMock()
    mock_partition.name = "month"
    mock_table = MagicMock()
    mock_table.table_schema.partitions = [mock_partition]

    mock_odps_client = MagicMock()
    mock_odps_client.get_table.return_value = mock_table
    mock_odps_class = MagicMock(return_value=mock_odps_client)

    with patch("superset.daos.database.ODPS", mock_odps_class):
        result = DatabaseDAO.is_odps_partitioned_table(database, "my_table")

    assert result == (True, ["month"])


@pytest.mark.parametrize("partitions", [[], None])
def test_is_odps_partitioned_table_not_partitioned(
    partitions: list[Any] | None,
) -> None:
    """Returns (False, []) for a non-partitioned ODPS table."""
    database = MagicMock()
    database.backend = "odps"
    database.sqlalchemy_uri = (
        "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test"
    )
    database.password = "mysecret"  # noqa: S105

    mock_table = MagicMock()
    mock_table.table_schema.partitions = partitions
    mock_odps_client = MagicMock()
    mock_odps_client.get_table.return_value = mock_table
    mock_odps_class = MagicMock(return_value=mock_odps_client)

    with patch("superset.daos.database.ODPS", mock_odps_class):
        result = DatabaseDAO.is_odps_partitioned_table(database, "my_table")

    assert result == (False, [])


@pytest.mark.parametrize(
    "uri, schema, expected_kwargs",
    [
        (
            "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test",
            "my_schema",
            {"schema": "my_schema"},
        ),
        (
            "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test",
            None,
            {},
        ),
        (
            "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test"
            "&project_as_schema=true",
            "other_project",
            {"project": "other_project"},
        ),
        (
            "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test"
            "&project_as_schema=false",
            "my_schema",
            {"schema": "my_schema"},
        ),
    ],
)
def test_is_odps_partitioned_table_passes_schema(
    uri: str, schema: str | None, expected_kwargs: dict[str, str]
) -> None:
    """The table's schema reaches ``get_table``, the way the dialect resolves it."""
    database = MagicMock()
    database.backend = "odps"
    database.sqlalchemy_uri = uri
    database.password = "mysecret"  # noqa: S105

    mock_partition = MagicMock()
    mock_partition.name = "pt"
    mock_table = MagicMock()
    mock_table.table_schema.partitions = [mock_partition]
    mock_odps_client = MagicMock()
    mock_odps_client.get_table.return_value = mock_table
    mock_odps_class = MagicMock(return_value=mock_odps_client)

    with patch("superset.daos.database.ODPS", mock_odps_class):
        result = DatabaseDAO.is_odps_partitioned_table(database, "my_table", schema)

    assert result == (True, ["pt"])
    mock_odps_client.get_table.assert_called_once_with("my_table", **expected_kwargs)


_ODPS_URI = "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test"


@pytest.mark.parametrize(
    "uri, connect_args, expected_kwargs",
    [
        # ``connect_args`` settle the flag when the URI doesn't carry it
        (_ODPS_URI, {"project_as_schema": True}, {"project": "name"}),
        (_ODPS_URI, {"project_as_schema": False}, {"schema": "name"}),
        # ... and win over the URI, as they do when the engine is created
        (
            f"{_ODPS_URI}&project_as_schema=false",
            {"project_as_schema": True},
            {"project": "name"},
        ),
        (
            f"{_ODPS_URI}&project_as_schema=true",
            {"project_as_schema": False},
            {"schema": "name"},
        ),
        # pyodps asks the server when the value is ``None``; nothing is passed
        (_ODPS_URI, {"project_as_schema": None}, {}),
        # pyodps takes the ``connect_args`` value by truthiness
        (_ODPS_URI, {"project_as_schema": "false"}, {"project": "name"}),
        (_ODPS_URI, {"project_as_schema": 0}, {"schema": "name"}),
        # other ``connect_args`` don't change anything
        (_ODPS_URI, {"hints": {}}, {"schema": "name"}),
        (f"{_ODPS_URI}&project_as_schema=true", {}, {"project": "name"}),
    ],
)
def test_is_odps_partitioned_table_reads_connect_args(
    uri: str, connect_args: dict[str, Any], expected_kwargs: dict[str, str]
) -> None:
    """``project_as_schema`` from ``engine_params.connect_args`` is honored."""
    database = Database(
        database_name="odps",
        sqlalchemy_uri=uri,
        password="mysecret",  # noqa: S106
        extra=json.dumps({"engine_params": {"connect_args": connect_args}}),
    )

    mock_table = MagicMock()
    mock_table.table_schema.partitions = []
    mock_odps_client = MagicMock()
    mock_odps_client.get_table.return_value = mock_table

    with patch("superset.daos.database.ODPS", MagicMock(return_value=mock_odps_client)):
        DatabaseDAO.is_odps_partitioned_table(database, "my_table", "name")

    mock_odps_client.get_table.assert_called_once_with("my_table", **expected_kwargs)


@pytest.mark.parametrize(
    "extra",
    [
        # not JSON
        "{",
        # JSON, but not an object
        "[]",
        "null",
        # ``engine_params`` or its ``connect_args`` isn't an object
        '{"engine_params": null}',
        '{"engine_params": ["project_as_schema"]}',
        '{"engine_params": {"connect_args": null}}',
        '{"engine_params": {"connect_args": ["project_as_schema"]}}',
        '{"engine_params": {"connect_args": "project_as_schema"}}',
    ],
)
def test_is_odps_partitioned_table_unreadable_extra(extra: str) -> None:
    """An ``extra`` that can't be read leaves the URI to settle the schema."""
    database = Database(
        database_name="odps",
        sqlalchemy_uri=f"{_ODPS_URI}&project_as_schema=true",
        password="mysecret",  # noqa: S106
        extra=extra,
    )

    mock_table = MagicMock()
    mock_table.table_schema.partitions = []
    mock_odps_client = MagicMock()
    mock_odps_client.get_table.return_value = mock_table

    with patch("superset.daos.database.ODPS", MagicMock(return_value=mock_odps_client)):
        result = DatabaseDAO.is_odps_partitioned_table(database, "my_table", "name")

    assert result == (False, [])
    mock_odps_client.get_table.assert_called_once_with("my_table", project="name")


def test_is_odps_partitioned_table_raises_errors_from_reading_extra() -> None:
    """Only an ``extra`` that can't be read is ignored: any other error raised
    while reading it is not taken for "not partitioned"."""
    database = Database(
        database_name="odps",
        sqlalchemy_uri=_ODPS_URI,
        password="mysecret",  # noqa: S106
    )
    mock_odps_client = MagicMock()

    with (
        patch("superset.daos.database.ODPS", MagicMock(return_value=mock_odps_client)),
        patch.object(Database, "get_extra", side_effect=AttributeError("boom")),
        pytest.raises(AttributeError, match="boom"),
    ):
        DatabaseDAO.is_odps_partitioned_table(database, "my_table", "name")

    mock_odps_client.get_table.assert_not_called()


@pytest.mark.parametrize(
    "value, expected_kwargs",
    [
        ("true", {"project": "name"}),
        ("TRUE", {"project": "name"}),
        ("False", {"schema": "name"}),
        # pyodps reads the URI value as ``value.lower() != "false"``, so these
        # select project mode there too
        ("0", {"project": "name"}),
        ("no", {"project": "name"}),
        # a blank value is dropped when the URI is parsed, so the flag is unset
        ("", {"schema": "name"}),
    ],
)
def test_get_odps_schema_kwargs_reads_the_uri_like_pyodps(
    value: str, expected_kwargs: dict[str, str]
) -> None:
    """The URI's ``project_as_schema`` is read the way pyodps reads it."""
    uri = f"{_ODPS_URI}&project_as_schema={value}"
    assert DatabaseDAO._get_odps_schema_kwargs(uri, "name") == expected_kwargs


def test_get_odps_schema_kwargs_unparseable_uri() -> None:
    """A URI that can't be parsed carries no flag, so the schema is a schema."""
    assert DatabaseDAO._get_odps_schema_kwargs("not a uri", "name") == {
        "schema": "name"
    }
    assert DatabaseDAO._get_odps_schema_kwargs(
        "not a uri", "name", {"project_as_schema": True}
    ) == {"project": "name"}


@pytest.mark.parametrize(
    "uri, expected_client_args, expected_kwargs",
    [
        # ``endpoint`` first, the form the engine spec documents
        (
            "odps://mykey:mysecret@myproject/?endpoint=http://service.odps.test"
            "&project_as_schema=true",
            ("mykey", "myproject", "http://service.odps.test"),
            {"project": "name"},
        ),
        # ... and anywhere else in the query string
        (
            "odps://mykey:mysecret@myproject/?project_as_schema=true"
            "&endpoint=http://service.odps.test",
            ("mykey", "myproject", "http://service.odps.test"),
            {"project": "name"},
        ),
        (
            "odps://mykey:mysecret@myproject/?project_as_schema=false"
            "&endpoint=http://service.odps.test&tunnel_endpoint=http://tunnel.test",
            ("mykey", "myproject", "http://service.odps.test"),
            {"schema": "name"},
        ),
        (
            "odps://mykey:mysecret@myproject/?reuse_odps=true"
            "&endpoint=http://service.odps.test/api",
            ("mykey", "myproject", "http://service.odps.test/api"),
            {"schema": "name"},
        ),
        # percent-encoded values are decoded
        (
            "odps://my%40key:mysecret@myproject/?project_as_schema=true"
            "&endpoint=http%3A%2F%2Fservice.odps.test%2Fapi",
            ("my@key", "myproject", "http://service.odps.test/api"),
            {"project": "name"},
        ),
        # a repeated ``endpoint`` uses the first value
        (
            "odps://mykey:mysecret@myproject/?endpoint=http://one.test"
            "&endpoint=http://two.test",
            ("mykey", "myproject", "http://one.test"),
            {"schema": "name"},
        ),
    ],
)
def test_is_odps_partitioned_table_reads_uri_parameters_in_any_order(
    uri: str,
    expected_client_args: tuple[str, str, str],
    expected_kwargs: dict[str, str],
) -> None:
    """The access id, project and endpoint don't depend on parameter order."""
    database = MagicMock()
    database.backend = "odps"
    database.sqlalchemy_uri = uri
    database.password = "mysecret"  # noqa: S105

    mock_partition = MagicMock()
    mock_partition.name = "pt"
    mock_table = MagicMock()
    mock_table.table_schema.partitions = [mock_partition]
    mock_odps_client = MagicMock()
    mock_odps_client.get_table.return_value = mock_table
    mock_odps_class = MagicMock(return_value=mock_odps_client)

    with patch("superset.daos.database.ODPS", mock_odps_class):
        result = DatabaseDAO.is_odps_partitioned_table(database, "my_table", "name")

    access_id, project, endpoint = expected_client_args
    assert result == (True, ["pt"])
    mock_odps_class.assert_called_once_with(
        access_id, "mysecret", project, endpoint=endpoint
    )
    mock_odps_client.get_table.assert_called_once_with("my_table", **expected_kwargs)


@pytest.mark.parametrize(
    "uri",
    [
        "not a uri",
        # no access id
        "odps://myproject/?endpoint=http://service.odps.test",
        # no project
        "odps://mykey:mysecret@/?endpoint=http://service.odps.test",
        # no endpoint
        "odps://mykey:mysecret@myproject/",
        "odps://mykey:mysecret@myproject/?project_as_schema=true",
        "odps://mykey:mysecret@myproject/?endpoint=",
    ],
)
def test_is_odps_partitioned_table_incomplete_uri(
    uri: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A URI without an access id, project or endpoint makes no ODPS call."""
    database = MagicMock()
    database.backend = "odps"
    database.sqlalchemy_uri = uri
    database.password = "mysecret"  # noqa: S105
    mock_odps_class = MagicMock()

    with patch("superset.daos.database.ODPS", mock_odps_class):
        with caplog.at_level(logging.WARNING, logger="superset.daos.database"):
            result = DatabaseDAO.is_odps_partitioned_table(database, "my_table")

    assert result == (False, [])
    assert "did not match" in caplog.text
    mock_odps_class.assert_not_called()


def test_is_odps_partitioned_table_missing_access_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A database without an access key makes no ODPS call."""
    database = MagicMock()
    database.backend = "odps"
    database.sqlalchemy_uri = (
        "odps://mykey@myproject/?endpoint=http://service.odps.test"
    )
    database.password = None
    mock_odps_class = MagicMock()

    with patch("superset.daos.database.ODPS", mock_odps_class):
        with caplog.at_level(logging.WARNING, logger="superset.daos.database"):
            result = DatabaseDAO.is_odps_partitioned_table(database, "my_table")

    assert result == (False, [])
    assert "access key is missing" in caplog.text
    mock_odps_class.assert_not_called()


def test_odps_metadata_has_required_fields() -> None:
    """Regression test for #42980: OdpsEngineSpec must expose the four
    ``REQUIRED_FIELDS`` from ``lint_metadata.py`` so the DB picker renders
    the driver with useful context (description, pypi package, connection
    string template, categories).

    Deliberately narrow — checks presence + the driver package name pinned
    by the ``daos/database.py`` runtime warning for ``pyodps``. Does not
    lock down description wording, URLs, or optional-field decisions.
    """
    metadata = getattr(OdpsEngineSpec, "metadata", None)
    assert metadata is not None, "OdpsEngineSpec.metadata must be defined"
    for field in ("description", "categories", "pypi_packages", "connection_string"):
        assert field in metadata, (
            f"OdpsEngineSpec.metadata missing required field: {field}"
        )
    assert "pyodps" in metadata["pypi_packages"]
