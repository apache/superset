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
from unittest import mock

import pytest
from pytest_mock import MockerFixture

from superset.app import SupersetApp
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetSecurityException
from superset.sqllab.utils import (
    bootstrap_sqllab_data,
    get_export_sql,
    render_and_authorize_sql,
)
from tests.unit_tests.conftest import with_feature_flags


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


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
def test_export_rejects_unparseable_tsql_update(engine: str) -> None:
    """An unparsed conditional write must not be replayed during export."""
    from superset.sqllab.utils import is_export_sql_read_only

    assert not is_export_sql_read_only("IF 1 = 1 UPDATE scratch_t SET a = 1", engine)


@pytest.mark.parametrize("engine", ["postgresql", "bigquery", "mssql", "sybase"])
def test_export_sql_parse_failure_policy_is_engine_scoped(engine: str) -> None:
    """BigQuery and T-SQL exports require a successful parse."""
    from superset.sqllab.utils import is_export_sql_read_only

    assert is_export_sql_read_only("SELECT (", engine) is (engine == "postgresql")


@pytest.mark.parametrize("engine", ["sybase", "sybase_sqlany"])
def test_sqlany_export_keeps_sybase_parse_failure_policy(engine: str) -> None:
    """The separate SQL Anywhere key must not relax the export fallback."""
    from superset.sqllab.utils import is_export_sql_read_only

    assert not is_export_sql_read_only("SELECT (", engine)
    assert is_export_sql_read_only("SELECT 1", engine)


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
    """Opaque bodies cannot be replayed, regardless of mutation classification."""
    from superset.sql.parse import SQLScript
    from superset.sqllab.utils import is_export_sql_read_only

    script = SQLScript(sql, engine)
    assert script.has_unparseable_statement
    # The name-based policy does not inspect opaque IF bodies on these engines.
    assert not script.has_mutation()
    assert script.has_opaque_scripting_body()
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
        ("SET NOCOUNT ON SELECT CASE receive WHEN 1 THEN 2 END FROM t", True),
        ("BEGIN SELECT CASE receive WHEN 1 THEN 2 END FROM t END", False),
        (
            "SET NOCOUNT ON SELECT CASE receive WHEN 1 THEN 2 END FROM t "
            "RECEIVE * FROM q",
            False,
        ),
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


def _jinja_security_manager(can_access_database: bool) -> mock.MagicMock:
    security_manager = mock.MagicMock()
    security_manager.can_access_database.return_value = can_access_database
    return security_manager


def _presto_database() -> mock.MagicMock:
    database = mock.MagicMock(backend="presto")
    database.db_engine_spec.engine = "presto"
    database.db_engine_spec.latest_partition.return_value = (
        ["ds"],
        ["2024-01-01"],
    )
    return database


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t WHERE ds = '{{ presto['latest_partition']('secret.t') }}'",
        (
            "{% set lp = presto.latest_partition %}"
            "SELECT * FROM t WHERE ds = '{{ lp('secret.t') }}'"
        ),
        (
            "{% set name = 'secret.t' %}"
            "SELECT * FROM t WHERE ds = '{{ presto.latest_partition(name) }}'"
        ),
    ],
    ids=["subscript", "set-alias", "variable-argument"],
)
def test_render_and_authorize_sql_refuses_partition_macros_it_did_not_check(
    sql: str, app_context: None
) -> None:
    """
    A partition macro call the check before rendering could not read from the
    template is refused when it runs, before it queries its table.
    """
    from superset.exceptions import SupersetParseError

    database = _presto_database()
    with (
        mock.patch("superset.security_manager"),
        mock.patch(
            "superset.jinja_context.security_manager",
            new=_jinja_security_manager(can_access_database=False),
        ),
        pytest.raises(SupersetParseError),
    ):
        render_and_authorize_sql(database, sql, {}, catalog=None, schema="main")

    database.db_engine_spec.latest_partition.assert_not_called()


def test_render_and_authorize_sql_runs_partition_macros_it_checked(
    app_context: None,
) -> None:
    """A partition macro call the check read from the template runs as before."""
    from superset.sql.parse import Table

    database = _presto_database()
    sql = "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('secret.t') }}'"
    with (
        mock.patch("superset.security_manager"),
        mock.patch(
            "superset.jinja_context.security_manager",
            new=_jinja_security_manager(can_access_database=False),
        ),
    ):
        rendered = render_and_authorize_sql(
            database, sql, {}, catalog=None, schema="main"
        )

    assert rendered == "SELECT * FROM t WHERE ds = '2024-01-01'"
    assert database.db_engine_spec.latest_partition.call_args.kwargs["table"] == (
        Table("t", "secret")
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT '{{ presto.latest_partition('secret. t ') }}'",
        "SELECT '{{ presto.latest_partition('secret.\"t\"') }}'",
        "SELECT '{{ presto.latest_partition(\"'secret'.t\") }}'",
    ],
)
def test_render_and_authorize_sql_reads_the_partition_table_it_checked(
    sql: str, app_context: None
) -> None:
    """
    A partition macro reads the same table the check read from the template,
    however the name is spaced or quoted.
    """
    from superset.sql.parse import process_jinja_sql, Table

    database = _presto_database()
    with (
        mock.patch("superset.security_manager"),
        mock.patch(
            "superset.jinja_context.security_manager",
            new=_jinja_security_manager(can_access_database=False),
        ),
    ):
        checked = process_jinja_sql(sql, database, partition_macros_only=True).tables
        render_and_authorize_sql(database, sql, {}, catalog=None, schema="main")

    assert checked == {Table("t", "secret")}
    assert database.db_engine_spec.latest_partition.call_args.kwargs["table"] == (
        Table("t", "secret")
    )


def test_render_and_authorize_sql_custom_processor_without_kwargs(
    app_context: None,
) -> None:
    """
    A custom template processor whose ``__init__`` takes no ``**kwargs`` still
    works: the allowed partition tables are set after construction, not passed
    to the constructor, and partition macros it did not check are refused.
    """
    from superset.exceptions import SupersetParseError
    from superset.jinja_context import (
        get_template_processor,
        PrestoTemplateProcessor,
    )

    class NarrowPrestoTemplateProcessor(PrestoTemplateProcessor):
        def __init__(
            self, database: Any, query: Any = None, table: Any = None, /
        ) -> None:
            super().__init__(database, query, table)

    database = _presto_database()
    checked = "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('secret.t') }}'"
    unchecked = (
        "SELECT * FROM t WHERE ds = '{{ presto['latest_partition']('secret.t') }}'"
    )
    with (
        mock.patch("superset.security_manager"),
        mock.patch(
            "superset.jinja_context.security_manager",
            new=_jinja_security_manager(can_access_database=False),
        ),
        mock.patch(
            "superset.jinja_context.get_template_processors",
            return_value={"presto": NarrowPrestoTemplateProcessor},
        ),
    ):
        rendered = render_and_authorize_sql(
            database, checked, {}, catalog=None, schema="main"
        )
        with pytest.raises(SupersetParseError):
            render_and_authorize_sql(
                database, unchecked, {}, catalog=None, schema="main"
            )
        # ``get_template_processor`` takes (database, table, query) and builds
        # the processor with (database, query, table); each lands in its slot.
        table = mock.MagicMock(name="table")
        query = mock.MagicMock(name="query")
        processor = get_template_processor(database, table, query)

    assert rendered == "SELECT * FROM t WHERE ds = '2024-01-01'"
    database.db_engine_spec.latest_partition.assert_called_once()
    assert isinstance(processor, NarrowPrestoTemplateProcessor)
    assert processor._table is table
    assert processor._query is query


def test_render_and_authorize_sql_database_access_runs_any_partition_macro(
    app_context: None,
) -> None:
    """A user with access to the whole database may read any table, so their
    partition macros run in any form, as before."""
    database = _presto_database()
    sql = "SELECT * FROM t WHERE ds = '{{ presto['latest_partition']('secret.t') }}'"
    with (
        mock.patch("superset.security_manager"),
        mock.patch(
            "superset.jinja_context.security_manager",
            new=_jinja_security_manager(can_access_database=True),
        ),
    ):
        rendered = render_and_authorize_sql(
            database, sql, {}, catalog=None, schema="main"
        )

    assert rendered == "SELECT * FROM t WHERE ds = '2024-01-01'"


def test_render_and_authorize_sql_resolves_partition_tables_in_selected_schema(
    app_context: None,
) -> None:
    """
    An unqualified table in a partition macro is read from the selected schema,
    the schema the access check resolves it in.
    """
    from superset.sql.parse import Table

    database = _presto_database()
    sql = "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('foo') }}'"
    with (
        mock.patch("superset.security_manager"),
        mock.patch(
            "superset.jinja_context.security_manager",
            new=_jinja_security_manager(can_access_database=False),
        ),
    ):
        render_and_authorize_sql(database, sql, {}, catalog=None, schema="analytics")

    assert database.db_engine_spec.latest_partition.call_args.kwargs["table"] == (
        Table("foo", "analytics")
    )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=False)
def test_render_and_authorize_sql_templating_off(app_context: None) -> None:
    """
    With templating off nothing is rendered, so SQL that only looks like Jinja
    is checked and returned unchanged rather than refused as a template.
    """
    from superset.sqllab.utils import scan_partition_macros

    database = mock.MagicMock()
    database.db_engine_spec.engine = "postgresql"
    sql = "SELECT '{{1,2},{3,4}}'::int[]"
    security_manager = mock.MagicMock()

    with mock.patch("superset.security_manager", security_manager):
        assert scan_partition_macros(sql, database) == (set(), False)
        assert (
            render_and_authorize_sql(database, sql, {}, catalog=None, schema=None)
            == sql
        )

    assert security_manager.raise_for_access.call_args.kwargs["rendered_sql"] == sql


@pytest.mark.parametrize("name", ["a.b.c.d", ""])
def test_render_and_authorize_sql_rejects_a_malformed_partition_table(
    name: str, app_context: None
) -> None:
    """A malformed partition macro table name is a parse error."""
    from superset.exceptions import SupersetParseError

    database = _presto_database()
    sql = "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('NAME') }}'"
    sql = sql.replace("NAME", name)
    with (
        mock.patch("superset.security_manager"),
        pytest.raises(SupersetParseError, match="Invalid table name"),
    ):
        render_and_authorize_sql(database, sql, {}, catalog=None, schema="main")

    database.db_engine_spec.latest_partition.assert_not_called()


def test_scan_partition_macros_returns_tables_and_unresolvable_flag(
    app_context: None,
) -> None:
    """
    ``scan_partition_macros`` returns ``(tables, unresolvable)`` from a single
    template scan: static tables for normal partition macros, empty/False when
    no partition macros are present, and empty/True when the macro or template
    cannot be resolved statically.
    """
    from superset.sql.parse import Table
    from superset.sqllab.utils import scan_partition_macros

    database = _presto_database()

    assert scan_partition_macros("SELECT * FROM t", database) == (set(), False)
    assert scan_partition_macros(
        "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('secret.t') }}'",
        database,
    ) == ({Table("t", "secret")}, False)
    assert scan_partition_macros(
        "SELECT * FROM t WHERE ds = '{{ presto.latest_partition(table_var) }}'",
        database,
    ) == (set(), True)
    assert scan_partition_macros(
        "SELECT '{{1,2},{3,4}}'::int[]",
        database,
    ) == (set(), True)


def test_scan_partition_macros_treats_deep_nesting_as_unresolvable(
    app_context: None,
) -> None:
    """
    A template nested too deeply for the parser is unresolvable, like one that
    does not parse, so the callers' access check still runs.
    """
    from superset.sqllab.utils import scan_partition_macros

    sql = "SELECT {{ " + "(" * 200 + "1" + ")" * 200 + " }}"

    assert scan_partition_macros(sql, _presto_database()) == (set(), True)


def test_render_and_authorize_sql_checks_access_for_a_deeply_nested_template(
    app_context: None,
) -> None:
    """
    The access check before the render runs for a template nested too deeply
    to scan, and the render then refuses it as a template error.
    """
    from superset.exceptions import SupersetTemplateException

    sql = "SELECT {{ " + "(" * 200 + "1" + ")" * 200 + " }}"
    security_manager = mock.MagicMock()

    with (
        mock.patch("superset.security_manager", security_manager),
        pytest.raises(SupersetTemplateException, match="nested too deeply"),
    ):
        render_and_authorize_sql(_presto_database(), sql, {}, catalog=None, schema=None)

    security_manager.raise_for_access.assert_called_once()
    assert security_manager.raise_for_access.call_args.kwargs["rendered_sql"] == ""


def test_render_and_authorize_sql_scans_partition_macros_once(
    app_context: None,
) -> None:
    """
    ``render_and_authorize_sql`` scans the template for partition macros once
    per request (using ``partition_macros_only=True``) rather than once to
    check for macros and again to collect allowed tables.
    """
    from superset.sql.parse import process_jinja_sql

    database = _presto_database()
    sql = "SELECT * FROM t WHERE ds = '{{ presto.latest_partition('secret.t') }}'"
    with (
        mock.patch("superset.security_manager"),
        mock.patch(
            "superset.jinja_context.security_manager",
            new=_jinja_security_manager(can_access_database=False),
        ),
        mock.patch(
            "superset.sqllab.utils.process_jinja_sql",
            wraps=process_jinja_sql,
        ) as spy_process,
    ):
        render_and_authorize_sql(database, sql, {}, catalog=None, schema="main")

    spy_process.assert_called_once_with(sql, database, partition_macros_only=True)


@pytest.mark.parametrize(
    ("stored_mode", "current_mode"),
    [(True, True), (False, False), (None, True)],
)
def test_get_export_sql_replays_script_when_mutation_mode_matches(
    mocker: MockerFixture,
    app: SupersetApp,
    stored_mode: bool | None,
    current_mode: bool,
) -> None:
    """A script stored under the current mode, or by an older row, is replayed."""
    mocker.patch.dict(app.config, {"MUTATE_AFTER_SPLIT": current_mode})
    query = mocker.MagicMock()
    query.select_sql = None
    query.executed_sql = "SELECT 1"
    query.database.db_engine_spec.engine = "postgresql"
    query.extra = {"executed_script": "SET x = 1\n;\nSELECT 1"}
    if stored_mode is not None:
        query.extra["executed_script_mutate_after_split"] = stored_mode

    assert get_export_sql(query) == "SET x = 1\n;\nSELECT 1"


@pytest.mark.parametrize("current_mode", [True, False])
def test_get_export_sql_requires_rerun_when_mutation_mode_changed(
    mocker: MockerFixture, app: SupersetApp, current_mode: bool
) -> None:
    """Flipping MUTATE_AFTER_SPLIT after execution would mutate twice or never."""
    mocker.patch.dict(app.config, {"MUTATE_AFTER_SPLIT": current_mode})
    query = mocker.MagicMock()
    query.select_sql = None
    query.executed_sql = "SELECT 1"
    query.database.db_engine_spec.engine = "postgresql"
    query.extra = {
        "executed_script": "SET x = 1\n;\nSELECT 1",
        "executed_script_mutate_after_split": not current_mode,
    }

    with pytest.raises(SupersetErrorException):
        get_export_sql(query)


def test_get_export_sql_skips_mode_check_when_not_replaying(
    mocker: MockerFixture, app: SupersetApp
) -> None:
    """Choosing the SQL without replaying it does not refuse a changed mode."""
    mocker.patch.dict(app.config, {"MUTATE_AFTER_SPLIT": True})
    query = mocker.MagicMock()
    query.select_sql = None
    query.executed_sql = "SELECT 1"
    query.database.db_engine_spec.engine = "postgresql"
    query.extra = {
        "executed_script": "SET x = 1\n;\nSELECT 1",
        "executed_script_mutate_after_split": False,
    }

    assert get_export_sql(query, check_mode=False) == "SET x = 1\n;\nSELECT 1"


def test_get_export_sql_falls_back_when_changed_mode_script_is_not_read_only(
    mocker: MockerFixture, app: SupersetApp
) -> None:
    """A script that would not be replayed anyway does not trip the mode check."""
    mocker.patch.dict(app.config, {"MUTATE_AFTER_SPLIT": True})
    query = mocker.MagicMock()
    query.select_sql = None
    query.executed_sql = "SELECT 1"
    query.database.db_engine_spec.engine = "postgresql"
    query.extra = {
        "executed_script": "DELETE FROM t;\nSELECT 1",
        "executed_script_mutate_after_split": False,
    }

    assert get_export_sql(query) == "SELECT 1"
