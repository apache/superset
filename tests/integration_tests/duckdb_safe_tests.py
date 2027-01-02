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

"""
SQL Lab behaviour of DuckDB connections with and without safe mode.

Safe mode is on when ``PREVENT_UNSAFE_DB_CONNECTIONS`` is true and DuckDB is not in
``ALLOWED_UNSAFE_DB_DIALECTS``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask import current_app
from flask.testing import FlaskClient

from superset import db
from superset.models.core import Database
from superset.utils import json


@pytest.fixture
def duckdb_safe_mode(
    request: pytest.FixtureRequest, tmp_path: Path, app_context: Any
) -> Iterator[int]:
    """
    Set the config that decides whether DuckDB runs in safe mode, and register a
    DuckDB database that allows DML.

    Parametrize indirectly with a dict to change the config, e.g.
    ``{"PREVENT_UNSAFE_DB_CONNECTIONS": False}``. The config is restored and the
    database removed afterwards.

    Yields the database id. The database file holds a table ``t`` with one row.
    """
    import duckdb

    db_path = tmp_path / "safe_mode.duckdb"
    conn = duckdb.connect(str(db_path))
    conn.execute("CREATE TABLE t AS SELECT 1 AS a")
    conn.close()

    overrides = {
        "PREVENT_UNSAFE_DB_CONNECTIONS": True,
        "ALLOWED_UNSAFE_DB_DIALECTS": set(),
        **getattr(request, "param", {}),
    }
    missing = object()
    saved = {key: current_app.config.get(key, missing) for key in overrides}
    current_app.config.update(overrides)

    database = Database(
        database_name=f"duckdb_safe_mode_{tmp_path.name}",
        sqlalchemy_uri=f"duckdb:///{db_path}",
        allow_dml=True,
    )
    db.session.add(database)
    db.session.commit()
    try:
        yield database.id
    finally:
        db.session.delete(database)
        db.session.commit()
        for key, value in saved.items():
            if value is missing:
                current_app.config.pop(key, None)
            else:
                current_app.config[key] = value


@pytest.fixture
def json_file(tmp_path: Path) -> Path:
    """A JSON file holding ``[{"a": 1}]``."""
    path = tmp_path / "safe_mode.json"
    path.write_text('[{"a": 1}]')
    return path


@pytest.fixture
def other_database_file(tmp_path: Path) -> Path:
    """A second DuckDB file, with a table ``other_t`` holding one row."""
    import duckdb

    path = tmp_path / "other.duckdb"
    conn = duckdb.connect(str(path))
    conn.execute("CREATE TABLE other_t AS SELECT 1 AS a")
    conn.close()
    return path


def _execute(client: FlaskClient[Any], database_id: int, sql: str) -> Any:
    return client.post(
        "/api/v1/sqllab/execute/",
        json={"database_id": database_id, "sql": sql, "client_id": "duckdb_safe"},
    )


# (SQL, the part of DuckDB's error that says why safe mode blocks it).
# ``{json_file}`` and ``{other_database_file}`` are replaced with file paths.
SAFE_MODE_CASES = [
    pytest.param(
        "INSTALL httpfs; LOAD httpfs",
        "file system operations are disabled",
        id="load_extension_that_is_not_bundled",
    ),
    pytest.param(
        "INSTALL h3 FROM community; LOAD h3",
        "file system operations are disabled",
        id="load_community_extension",
    ),
    pytest.param(
        "SELECT a FROM read_json('{json_file}')",
        "file system operations are disabled",
        id="read_local_file",
    ),
    pytest.param(
        "ATTACH '{other_database_file}' AS other",
        "file system operations are disabled",
        id="attach_another_database",
    ),
    pytest.param(
        "INSERT INTO t VALUES (2)",
        "attached in read-only mode",
        id="modify_database",
    ),
    pytest.param(
        "SET threads = 1",
        "the configuration has been locked",
        id="set_option",
    ),
    pytest.param(
        "SET enable_external_access = false",
        "the configuration has been locked",
        id="set_core_option",
    ),
]


@pytest.mark.parametrize(
    "duckdb_safe_mode",
    [
        pytest.param({"PREVENT_UNSAFE_DB_CONNECTIONS": True}, id="safe_mode_on"),
        pytest.param({"PREVENT_UNSAFE_DB_CONNECTIONS": False}, id="safe_mode_off"),
    ],
    indirect=True,
)
@pytest.mark.parametrize(("sql", "reason"), SAFE_MODE_CASES)
def test_safe_mode(
    duckdb_safe_mode: int,
    json_file: Path,
    other_database_file: Path,
    sql: str,
    reason: str,
    test_client: FlaskClient[Any],
    login_as_admin: None,
) -> None:
    """Each statement fails with safe mode on, and succeeds with it off."""
    sql = sql.format(json_file=json_file, other_database_file=other_database_file)
    response = _execute(test_client, duckdb_safe_mode, sql)

    if current_app.config["PREVENT_UNSAFE_DB_CONNECTIONS"]:
        assert response.status_code != 200
        assert reason in json.loads(response.data)["errors"][0]["message"]
    else:
        assert response.status_code == 200
