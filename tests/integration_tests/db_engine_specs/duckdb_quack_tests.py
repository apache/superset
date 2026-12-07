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
"""Integration tests for ``DuckDBQuackEngineSpec`` against a real quack server."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from typing import Any, TYPE_CHECKING

import pytest

from superset import db, security_manager
from superset.connectors.sqla.models import SqlaTable
from superset.constants import PASSWORD_MASK
from superset.models.core import Database
from superset.models.dashboard import Dashboard
from superset.models.slice import Slice
from superset.utils import json

if TYPE_CHECKING:
    from flask.testing import FlaskClient

QUACK_TEST_TOKEN = "MY_QUACK_TOKEN_01234567890ABCDEF"  # noqa: S105
QUACK_TEST_DATABASE = "quack_demo"
QUACK_DATABASE_NAME = "test-quack-database"


def _create_quack_database(test_client: FlaskClient[Any], uri: str) -> Database:
    """
    Create a quack database through the API and return its ``Database`` row.

    Creating through ``api/v1/database/`` runs Superset's connection test, so
    this fails when the quack server is unreachable. The caller deletes the
    row, since ``database_name`` is unique.
    """
    rv = test_client.post(
        "api/v1/database/",
        json={"database_name": QUACK_DATABASE_NAME, "sqlalchemy_uri": uri},
    )
    response = rv.get_json()
    assert rv.status_code == 201, response
    return db.session.query(Database).get(response["id"])


@pytest.fixture(scope="module")
def quack_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """
    Start a DuckDB quack server for the module and yield its Superset URI.

    The server attaches a database file as ``quack_demo`` with one table:

        ducks(id INTEGER, name VARCHAR)
            1, 'Huey'
            2, 'Dewey'
            3, 'Louie'

    Yields ``duckdb+quack://:<token>@127.0.0.1:<port>/quack_demo``. Skips the
    module when DuckDB 2.0+ or the quack extension is unavailable.
    """
    yield from _serve_quack(tmp_path_factory, server_setup=[])


# Denies any query that mentions ``secret`` and raises its own error for any
# query that mentions ``forbidden``; every other query runs unchanged.
QUACK_AUTHORIZATION_MACRO = (
    "CREATE MACRO test_authorization(client_id, query) AS CASE "
    "WHEN query ILIKE '%secret%' THEN NULL "
    "WHEN query ILIKE '%forbidden%' THEN error('Access to forbidden is denied') "
    "ELSE query END"
)


@pytest.fixture(scope="module")
def quack_authz_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """
    Start a quack server with an authorization callback and yield its URI.

    Same data as ``quack_server``; ``QUACK_AUTHORIZATION_MACRO`` is installed as
    ``quack_authorization_function``.
    """
    yield from _serve_quack(
        tmp_path_factory,
        server_setup=[
            QUACK_AUTHORIZATION_MACRO,
            "SET quack_authorization_function = 'test_authorization'",
        ],
    )


def _serve_quack(
    tmp_path_factory: pytest.TempPathFactory,
    server_setup: list[str],
) -> Iterator[str]:
    """
    Run a quack server serving ``quack_demo`` and yield its Superset URI.

    ``server_setup`` statements run on the server connection before it starts
    serving, e.g. to install authentication or authorization callbacks.
    """
    duckdb = pytest.importorskip("duckdb", minversion="2.0.0")

    db_file = tmp_path_factory.mktemp("quack") / f"{QUACK_TEST_DATABASE}.duckdb"
    with duckdb.connect(str(db_file)) as setup:
        setup.execute("CREATE TABLE ducks (id INTEGER, name VARCHAR)")
        setup.execute(
            "INSERT INTO ducks VALUES (1, 'Huey'), (2, 'Dewey'), (3, 'Louie')"
        )

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
    quack_uri = f"quack:{host}:{port}"

    server = duckdb.connect()
    server_started = False
    try:
        server.execute(f"ATTACH ? AS {QUACK_TEST_DATABASE}", [str(db_file)])
        for statement in server_setup:
            server.execute(statement)
        try:
            server.execute(
                "CALL quack_serve(?, token = ?)", [quack_uri, QUACK_TEST_TOKEN]
            ).fetchall()
        except duckdb.Error as ex:
            pytest.skip(f"quack extension unavailable: {ex}")
        server_started = True
        yield (
            f"duckdb+quack://:{QUACK_TEST_TOKEN}@{host}:{port}/{QUACK_TEST_DATABASE}"
        )
    finally:
        if server_started:
            server.execute("CALL quack_stop(?)", [quack_uri])
        server.close()


def test_create_database(
    quack_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    Creating a quack database through the API succeeds against a live server.
    """
    database = _create_quack_database(test_client, quack_server)

    # Cleanup
    db.session.delete(database)
    db.session.commit()


def test_catalog_properties(
    quack_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    Creating a quack database adds catalog-scoped permissions for the server's
    databases, e.g. ``[test-quack-database].[quack_demo]``.
    """
    database = _create_quack_database(test_client, quack_server)

    catalog_perm = security_manager.get_catalog_perm(
        database.database_name, QUACK_TEST_DATABASE
    )
    schema_perm = security_manager.get_schema_perm(
        database.database_name, QUACK_TEST_DATABASE, "main"
    )
    assert security_manager.find_permission_view_menu("catalog_access", catalog_perm)
    assert security_manager.find_permission_view_menu("schema_access", schema_perm)

    assert database.allow_multi_catalog is False
    assert database.db_engine_spec.supports_cross_catalog_queries is False

    # Cleanup
    db.session.delete(database)
    db.session.commit()


def test_create_dataset(
    quack_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    A dataset can be created on a table in the quack database's default catalog.
    """
    database = _create_quack_database(test_client, quack_server)

    rv = test_client.post(
        "api/v1/dataset/",
        json={
            "database": database.id,
            "catalog": QUACK_TEST_DATABASE,
            "schema": "main",
            "table_name": "ducks",
        },
    )
    response = rv.get_json()
    assert rv.status_code == 201, response
    assert response["result"]["catalog"] == QUACK_TEST_DATABASE

    # Cleanup
    db.session.delete(db.session.query(SqlaTable).get(response["id"]))
    db.session.delete(database)
    db.session.commit()


def test_sqllab_query(
    quack_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    SQL Lab runs a query against the quack server and returns its rows.
    """
    database = _create_quack_database(test_client, quack_server)

    rv = test_client.post(
        "api/v1/sqllab/execute/",
        json={
            "database_id": database.id,
            "sql": "SELECT id, name FROM main.ducks ORDER BY id",
            "client_id": "quack_sql",
            "schema": "main",
        },
    )
    response = rv.get_json()
    assert rv.status_code == 200, response
    assert response["data"] == [
        {"id": 1, "name": "Huey"},
        {"id": 2, "name": "Dewey"},
        {"id": 3, "name": "Louie"},
    ]

    # Cleanup
    db.session.delete(database)
    db.session.commit()


def test_masking(
    quack_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    The quack token, given as the URI password, is stored encrypted and masked
    everywhere the URI is returned.
    """
    database = _create_quack_database(test_client, quack_server)

    # Stored: the token lives in the encrypted password column, not the URI.
    assert database.password == QUACK_TEST_TOKEN
    assert QUACK_TEST_TOKEN not in database.sqlalchemy_uri
    assert PASSWORD_MASK in database.sqlalchemy_uri

    # Returned: the connection API shows the mask in place of the token.
    rv = test_client.get(f"api/v1/database/{database.id}/connection")
    body = rv.get_data(as_text=True)
    assert rv.status_code == 200, body
    assert QUACK_TEST_TOKEN not in body
    assert PASSWORD_MASK in rv.get_json()["result"]["sqlalchemy_uri"]

    # Used: the decrypted URI still carries the token to the ATTACH statement.
    assert QUACK_TEST_TOKEN in database.sqlalchemy_uri_decrypted

    # Cleanup
    db.session.delete(database)
    db.session.commit()


@pytest.mark.parametrize(
    "sql",
    [
        "DISCONNECT",
        "CONNECT remote",
        "SET threads = 1",
        "RESET threads",
        "PRAGMA threads = 1",
    ],
)
def test_sqllab_blocks_session_statements(
    sql: str,
    quack_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    SQL Lab rejects DuckDB session statements on a quack database without DML.

    ``DISCONNECT`` would otherwise move the rest of the request off the quack
    server onto Superset's local DuckDB.
    """
    database = _create_quack_database(test_client, quack_server)
    assert database.allow_dml is False

    rv = test_client.post(
        "api/v1/sqllab/execute/",
        json={
            "database_id": database.id,
            "sql": sql,
            "client_id": "quack_ses",
            "schema": "main",
        },
    )
    response = rv.get_json()
    assert rv.status_code != 200, response
    assert response["errors"][0]["error_type"] == "DML_NOT_ALLOWED_ERROR", response

    # Cleanup
    db.session.delete(database)
    db.session.commit()


@pytest.mark.parametrize(
    "credentials, error_type",
    [
        (":WRONG_TOKEN_0123456789ABCDEFGHIJ@", "CONNECTION_INVALID_PASSWORD_ERROR"),
        ("", "CONNECTION_ACCESS_DENIED_ERROR"),
    ],
    ids=["wrong_token", "missing_token"],
)
def test_authentication_errors(
    credentials: str,
    error_type: str,
    quack_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    A rejected or missing quack token is reported as a credential error, and
    the token never appears in the response.
    """
    uri = quack_server.replace(f":{QUACK_TEST_TOKEN}@", credentials)

    rv = test_client.post(
        "api/v1/database/test_connection/",
        json={"database_name": QUACK_DATABASE_NAME, "sqlalchemy_uri": uri},
    )
    body = rv.get_data(as_text=True)
    assert rv.status_code != 200, body
    assert rv.get_json()["errors"][0]["error_type"] == error_type, body


@pytest.mark.parametrize(
    "sql, message",
    [
        (
            "SELECT * FROM main.ducks WHERE name = 'secret'",
            "The quack server denied this query.",
        ),
        ("SELECT 'forbidden' AS x", "Access to forbidden is denied"),
    ],
    ids=["denied", "callback_error"],
)
def test_authorization_errors(
    sql: str,
    message: str,
    quack_authz_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    A query the server's authorization callback denies is reported in SQL Lab
    as a database permissions error.
    """
    database = _create_quack_database(test_client, quack_authz_server)

    rv = test_client.post(
        "api/v1/sqllab/execute/",
        json={
            "database_id": database.id,
            "sql": sql,
            "client_id": "quack_az",
            "schema": "main",
        },
    )
    response = rv.get_json()
    assert rv.status_code != 200, response
    error = response["errors"][0]
    assert error["error_type"] == "CONNECTION_DATABASE_PERMISSIONS_ERROR", response
    assert error["message"] == message, response

    # Cleanup
    db.session.delete(database)
    db.session.commit()


def test_create_widgets(
    quack_server: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """
    A dataset, dashboard and chart can be built on a quack database.
    """
    database = _create_quack_database(test_client, quack_server)

    rv = test_client.post(
        "api/v1/dataset/",
        json={
            "database": database.id,
            "catalog": QUACK_TEST_DATABASE,
            "schema": "main",
            "table_name": "ducks",
        },
    )
    response = rv.get_json()
    assert rv.status_code == 201, response
    dataset_id = response["id"]

    rv = test_client.post(
        "api/v1/dashboard/",
        json={"dashboard_title": "test-quack-dashboard"},
    )
    response = rv.get_json()
    assert rv.status_code == 201, response
    dashboard_id = response["id"]

    rv = test_client.post(
        "api/v1/chart/",
        json={
            "slice_name": "test-quack-chart",
            "viz_type": "table",
            "datasource_id": dataset_id,
            "datasource_type": "table",
            "params": json.dumps(
                {
                    "datasource": f"{dataset_id}__table",
                    "viz_type": "table",
                    "query_mode": "raw",
                    "all_columns": ["id", "name"],
                }
            ),
            "dashboards": [dashboard_id],
        },
    )
    response = rv.get_json()
    assert rv.status_code == 201, response
    chart_id = response["id"]

    # Cleanup
    db.session.delete(db.session.query(Slice).get(chart_id))
    db.session.delete(db.session.query(Dashboard).get(dashboard_id))
    db.session.delete(db.session.query(SqlaTable).get(dataset_id))
    db.session.delete(database)
    db.session.commit()
