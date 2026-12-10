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
from unittest import mock

import pytest

from superset.sqllab.utils import bootstrap_sqllab_data


def test_bootstrap_sqllab_data_includes_non_ansi_identifier_quote() -> None:
    """
    The ``/api/v1/sqllab/`` bootstrap payload (backed by this function) must
    surface a database's dialect-specific identifier_quote characters, not
    just the ANSI default, since it seeds the initial autocomplete store
    before the async database-list fetch refreshes it.
    """
    database = mock.MagicMock()
    database.id = 1
    # `to_json()` (Flask-AppBuilder's column-based serializer) doesn't know
    # about the computed `engine_information` property, mirroring production:
    # `bootstrap_sqllab_data` falls back to `getattr(database, k)` for it.
    database.to_json.return_value = {}
    database.engine_information = {
        "supports_offset": True,
        "identifier_quote": {"start": "`", "end": "`"},
    }
    database.allows_virtual_table_explore = True

    with (
        mock.patch(
            "superset.sqllab.utils.DatabaseDAO.find_all", return_value=[database]
        ),
        mock.patch("superset.sqllab.utils.is_feature_enabled", return_value=False),
    ):
        result = bootstrap_sqllab_data(user_id=1)

    assert result["databases"][1]["engine_information"] == {
        "supports_offset": True,
        "identifier_quote": {"start": "`", "end": "`"},
    }


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("IF FALSE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF;", False),
        (
            "IF TRUE THEN SELECT 1; ELSE SELECT 2; END IF; DELETE FROM t WHERE TRUE;",
            False,
        ),
        ("IF TRUE THEN SELECT 1; ELSE SELECT 2; END IF;", False),
        ("BEGIN SELECT 1; END;", False),
        ("SELECT (", False),
        ("SELECT 1; SELECT IF(TRUE, 'LOAD DATA', 'INSERT'); -- DELETE FROM t", True),
    ],
)
def test_export_sql_requires_fully_parsed_read_only_script(
    sql: str, expected: bool
) -> None:
    """Opaque or invalid SQL cannot prove that export re-execution is safe."""
    from superset.sqllab.utils import is_export_sql_read_only

    assert is_export_sql_read_only(sql, "bigquery") is expected


@pytest.mark.parametrize("engine", ["postgresql", "bigquery"])
def test_export_sql_parse_failure_policy_is_engine_scoped(engine: str) -> None:
    """Only BigQuery export validation rejects SQL solely for a parse failure."""
    from superset.sqllab.utils import is_export_sql_read_only

    assert is_export_sql_read_only("SELECT (", engine) is (engine != "bigquery")


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("mssql", "BEGIN SELECT 1 END; SELECT 2"),
        ("mysql", "IF TRUE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF;"),
        ("postgresql", "IF TRUE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF;"),
        ("snowflake", "IF TRUE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF;"),
        ("oracle", "IF TRUE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF;"),
    ],
)
def test_export_sql_rejects_opaque_control_flow_on_every_engine(
    engine: str, sql: str
) -> None:
    """A block that hides its body is unsafe even when no mutation is detected."""
    from superset.sql.parse import SQLScript
    from superset.sqllab.utils import is_export_sql_read_only

    script = SQLScript(sql, engine)
    assert script.has_unparseable_statement
    assert not script.has_mutation()
    assert not is_export_sql_read_only(sql, engine)


@pytest.mark.parametrize(
    "engine", ["mssql", "mysql", "postgresql", "snowflake", "oracle"]
)
def test_export_sql_allows_plain_read_only_scripts(engine: str) -> None:
    """Scripting keywords inside values or comments must not reject normal reads."""
    from superset.sqllab.utils import is_export_sql_read_only

    assert is_export_sql_read_only(
        "SELECT 'BEGIN INSERT INTO t VALUES (1) END' AS n; "
        "SELECT 2 AS n -- IF TRUE THEN DELETE FROM t; END IF;",
        engine,
    )


def test_export_sql_allows_fully_parsed_read_only_blocks() -> None:
    """Control flow that is fully represented in the AST can be rerun safely."""
    from superset.sqllab.utils import is_export_sql_read_only

    assert is_export_sql_read_only("IF 1=1 SELECT 1 ELSE SELECT 2", "mssql")


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        ("FETCH NEXT FROM c INTO @v", True),
        ("OPEN c", True),
        ("CLOSE c", True),
        ("DEALLOCATE c", True),
        ("DECLARE c CURSOR FOR SELECT a FROM t", True),
        ("GO\nDELETE\nFROM t", False),
        ("FETCH NEXT FROM c INTO @v SELECT 1 INTO new_t", False),
        ("OPEN c; DELETE FROM t", False),
        ("SET NOCOUNT ON SELECT move conversation FROM t", True),
        ("SET NOCOUNT ON SELECT rename object FROM t", True),
        ("BEGIN SELECT move conversation FROM t END", False),
        ("BEGIN SELECT rename object FROM t END", False),
        ("BEGIN MOVE CONVERSATION @h TO @g END", False),
        ("BEGIN RENAME OBJECT t TO u END", False),
        ("SET LOCK_TIMEOUT 5 DISABLE TRIGGER ALL ON t", False),
        ("SET NOCOUNT ON SELECT 1 RECEIVE * FROM q", False),
        ("SET NOCOUNT ON SELECT 1 MOVE CONVERSATION @h TO @g", False),
        ("SET NOCOUNT ON SELECT 1 RENAME OBJECT t TO u", False),
    ],
)
def test_export_sql_tsql_cursor_and_batch_classification(
    engine: str, sql: str, expected: bool
) -> None:
    """Export uses the shared cursor exemptions without allowing adjacent writes."""
    from superset.sqllab.utils import is_export_sql_read_only

    assert is_export_sql_read_only(sql, engine) is expected
