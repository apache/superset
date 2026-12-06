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

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.sqllab.utils import bootstrap_sqllab_data, render_and_authorize_sql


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


def test_render_and_authorize_sql_checks_the_text_it_returns() -> None:
    """
    The template is rendered once, and the rendered text the access check
    receives is the text returned for execution.
    """
    database = mock.MagicMock()
    database.db_engine_spec.engine = "sqlite"
    security_manager = mock.MagicMock()

    with (
        mock.patch("superset.security_manager", security_manager),
        mock.patch("superset.jinja_context.get_template_processor") as get_processor,
    ):
        get_processor.return_value.env.parse.return_value.find_all.return_value = []
        get_processor.return_value.process_template.return_value = "SELECT 2"
        rendered = render_and_authorize_sql(
            database, "SELECT {{ x }}", {"x": 2}, catalog=None, schema="main"
        )

    assert rendered == "SELECT 2"
    get_processor.return_value.process_template.assert_called_once_with(
        "SELECT {{ x }}", x=2
    )
    security_manager.raise_for_access.assert_called_once_with(
        database=database,
        sql="SELECT {{ x }}",
        catalog=None,
        schema="main",
        template_params={"x": 2},
        force_dataset_match=True,
        rendered_sql="SELECT 2",
    )


@pytest.mark.parametrize("engine", ["hive", "presto", "trino"])
def test_render_and_authorize_sql_checks_partition_macro_tables_first(
    engine: str,
) -> None:
    """
    Partition macros query the table they name while the template renders, so
    those tables are checked before rendering, and a denial stops the render.
    """
    database = mock.MagicMock(backend=engine)
    security_manager = mock.MagicMock()
    security_manager.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.TABLE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )
    sql = "SELECT * FROM t WHERE ds = '{{ ENGINE.latest_partition('foo.bar') }}'"
    sql = sql.replace("ENGINE", engine)

    from superset.jinja_context import get_template_processor

    processor = get_template_processor(database)
    process_template = mock.MagicMock()

    with (
        mock.patch("superset.security_manager", security_manager),
        mock.patch(
            "superset.jinja_context.get_template_processor", return_value=processor
        ),
        mock.patch.object(processor, "process_template", process_template),
        pytest.raises(SupersetSecurityException),
    ):
        render_and_authorize_sql(database, sql, {}, catalog=None, schema=None)

    process_template.assert_not_called()
    assert security_manager.raise_for_access.call_args.kwargs["rendered_sql"] == ""
