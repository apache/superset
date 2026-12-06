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

from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.models.sql_lab import Query
from superset.sqllab.limiting_factor import LimitingFactor
from superset.sqllab.utils import bootstrap_sqllab_data, set_query_limit


@pytest.mark.parametrize(
    "rule,state",
    [
        ({"enabled": False}, "disabled"),
        ({"enabled": True, "metric": "bytes_processed", "threshold": 1024}, "ready"),
        ({"enabled": False}, "unsupported"),
        (None, "invalid"),
    ],
)
def test_bootstrap_includes_cost_warning_rule(
    rule: dict[str, object] | None, state: str
) -> None:
    """SQL Lab receives the computed policy without exposing database extras."""
    database = mock.MagicMock()
    database.id = 1
    database.to_json.return_value = {}
    database.query_cost_warning = rule
    database.query_warning_state = state
    database.engine_information = {"query_warning_supported": state != "unsupported"}
    with (
        mock.patch(
            "superset.sqllab.utils.DatabaseDAO.find_all", return_value=[database]
        ),
        mock.patch("superset.sqllab.utils.is_feature_enabled", return_value=False),
    ):
        result = bootstrap_sqllab_data(user_id=1)
    assert result["databases"][1]["query_cost_warning"] == rule
    assert result["databases"][1]["query_warning_state"] == state
    assert result["databases"][1]["engine_information"] == database.engine_information
    assert "extra" not in result["databases"][1]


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
    "sql_limit,expected_limit,expected_factor",
    [
        (5, 5, LimitingFactor.QUERY),
        (500, 100, LimitingFactor.DROPDOWN),
        (100, 100, LimitingFactor.QUERY_AND_DROPDOWN),
    ],
)
def test_set_query_limit_records_limiting_factor(
    sql_limit: int, expected_limit: int, expected_factor: LimitingFactor
) -> None:
    """Truncation guidance identifies the SQL limit, dropdown, or both."""
    query = Query()

    set_query_limit(query, f"SELECT 1 LIMIT {sql_limit}", 100, PostgresEngineSpec)

    assert query.limit == expected_limit
    assert query.limiting_factor == expected_factor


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
        ("mssql", "BEGIN INSERT INTO log VALUES (1) END; SELECT n FROM t"),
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
