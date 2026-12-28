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
Removing Superset's row cap from a SQL Lab query, and keeping the user's own.

SQL Lab bakes ``min(dropdown limit, SQL_MAX_ROW)`` plus one truncation-probe
row into the SQL it runs, so a full export has to take that cap back out of
``Query.executed_sql`` -- the only rendered copy there is, since the original
template params are not persisted.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from superset.commands.sql_lab.streaming_export_command import (
    FullStreamingSqlResultExportCommand,
)
from superset.db_engine_specs.kusto import KustoKqlEngineSpec
from superset.db_engine_specs.oracle import OracleEngineSpec
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.exceptions import SupersetErrorException
from superset.sqllab.limiting_factor import LimitingFactor


def _command(
    *,
    sql: str = "SELECT a FROM t",
    executed_sql: str = "SELECT a FROM t LIMIT 100001",
    limiting_factor: str = LimitingFactor.DROPDOWN,
    select_sql: str | None = None,
    spec: type = PostgresEngineSpec,
) -> FullStreamingSqlResultExportCommand:
    query = MagicMock()
    query.client_id = "abc"
    query.sql = sql
    query.executed_sql = executed_sql
    query.select_sql = select_sql
    query.limiting_factor = limiting_factor
    query.catalog = None
    query.schema = None
    query.database.db_engine_spec = spec
    command = FullStreamingSqlResultExportCommand("abc")
    command._query = query  # noqa: SLF001
    return command


def test_supersets_own_cap_is_removed_from_the_exported_sql() -> None:
    command = _command()

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert "LIMIT" not in sql.upper()
    assert command._get_row_limit() is None  # noqa: SLF001


def test_a_limit_the_user_wrote_themselves_is_kept() -> None:
    """Their ``LIMIT 10`` is part of their query, not a server cap, so a full
    export of that query still returns ten rows."""
    command = _command(
        sql="SELECT a FROM t LIMIT 10",
        executed_sql="SELECT a FROM t LIMIT 11",
        limiting_factor=LimitingFactor.QUERY,
    )

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert sql == "SELECT a FROM t LIMIT 11"
    assert command._get_row_limit() == 10  # noqa: SLF001


def test_a_limit_equal_to_the_dropdown_is_treated_as_the_users_own() -> None:
    command = _command(
        sql="SELECT a FROM t LIMIT 1000",
        executed_sql="SELECT a FROM t LIMIT 1001",
        limiting_factor=LimitingFactor.QUERY_AND_DROPDOWN,
    )

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert sql == "SELECT a FROM t LIMIT 1001"
    assert command._get_row_limit() == 1000  # noqa: SLF001


def test_a_users_larger_limit_is_restored_when_the_cap_replaced_it() -> None:
    """``apply_limit`` overwrites a larger authored ``LIMIT`` in place, which
    is the other way ``limiting_factor`` lands on DROPDOWN. Dropping the cap
    without putting their limit back would return more rows than they asked
    for."""
    command = _command(
        sql="SELECT a FROM t LIMIT 500000",
        executed_sql="SELECT a FROM t LIMIT 100001",
        limiting_factor=LimitingFactor.DROPDOWN,
    )

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert "LIMIT 500000" in sql


def test_a_ctas_query_reads_its_results_back_uncapped_already() -> None:
    command = _command(select_sql="SELECT * FROM tmp_table")

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert sql == "SELECT * FROM tmp_table"
    assert command._get_row_limit() is None  # noqa: SLF001


def test_a_query_with_no_cap_at_all_is_exported_as_stored() -> None:
    command = _command(
        executed_sql="SELECT a FROM t", limiting_factor=LimitingFactor.NOT_LIMITED
    )

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert sql == "SELECT a FROM t"


def test_a_cap_that_cannot_be_removed_is_refused_rather_than_truncated() -> None:
    """Oracle releases without ``FETCH FIRST`` get a ``ROWNUM`` filter instead
    of a ``LIMIT``, which is a predicate rather than a clause to drop.
    Exporting anyway would silently stop at the cap."""
    command = _command(
        executed_sql="SELECT * FROM (SELECT a FROM t) WHERE ROWNUM <= 100001",
        spec=OracleEngineSpec,
    )

    with pytest.raises(SupersetErrorException) as excinfo:
        command._get_sql_and_database()  # noqa: SLF001

    assert excinfo.value.status == 400
    assert "cannot be removed" in str(excinfo.value.error.message)


def test_a_multi_statement_script_is_refused() -> None:
    """Engines that run a whole script as one block store every statement.
    Only the last returns rows, but running it alone would drop what the
    earlier ones set up. A read-only script gets past the shared export
    validation, so this refusal is the one that has to catch it."""
    command = _command(executed_sql="SELECT 1; SELECT * FROM t LIMIT 100001")

    with pytest.raises(SupersetErrorException) as excinfo:
        command._get_sql_and_database()  # noqa: SLF001

    assert excinfo.value.status == 400
    assert "multiple statements" in str(excinfo.value.error.message)


def test_a_script_that_writes_is_refused_before_the_cap_is_touched() -> None:
    """Re-running an export re-runs the script, so a write in it would repeat.
    The shared export validation refuses that ahead of any cap removal."""
    command = _command(
        executed_sql="CREATE TEMP TABLE x AS SELECT 1; SELECT * FROM x LIMIT 100001"
    )

    with pytest.raises(SupersetErrorException) as excinfo:
        command._get_sql_and_database()  # noqa: SLF001

    assert excinfo.value.status == 400
    assert "modify data or schema" in str(excinfo.value.error.message)


def test_the_stored_sql_is_parsed_once_for_both_the_sql_and_the_limit() -> None:
    """``run()`` asks for both; resolving twice would reparse and re-raise."""
    command = _command()

    first, *_ = command._get_sql_and_database()  # noqa: SLF001
    command._get_row_limit()  # noqa: SLF001
    second, *_ = command._get_sql_and_database()  # noqa: SLF001

    assert first == second
    assert command._resolved is not command._UNRESOLVED  # noqa: SLF001


def test_a_ctas_querys_readback_has_its_cap_removed_too() -> None:
    """``select_star`` builds the read-back SELECT with ``limit=query.limit``,
    so a CTAS export stopped at the SQL Lab cap until this was handled."""
    command = _command(
        select_sql="SELECT * FROM tmp_table LIMIT 100000",
        limiting_factor=LimitingFactor.DROPDOWN,
    )

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert "LIMIT" not in sql.upper()
    assert command._get_row_limit() is None  # noqa: SLF001


def test_a_ctas_querys_own_limit_is_still_kept() -> None:
    command = _command(
        sql="SELECT a FROM t LIMIT 10",
        select_sql="SELECT * FROM tmp_table LIMIT 10",
        limiting_factor=LimitingFactor.QUERY,
    )

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert sql == "SELECT * FROM tmp_table LIMIT 10"


def test_a_script_the_engine_ran_statement_by_statement_is_refused() -> None:
    """``executed_sql`` holds only the block that last ran, so the stored SQL
    looks like one statement. What the user submitted is the giveaway: running
    the SELECT alone would drop the search_path the first statement set."""
    command = _command(
        sql="SET search_path TO x; SELECT a FROM t",
        executed_sql="SELECT a FROM t LIMIT 100001",
    )

    with pytest.raises(SupersetErrorException) as excinfo:
        command._get_sql_and_database()  # noqa: SLF001

    assert "multiple statements" in str(excinfo.value.error.message)


def test_a_dialect_with_no_removal_is_refused_rather_than_crashing() -> None:
    """Kusto KQL cannot tell a trailing ``| take n`` of Superset's from one the
    user wrote, so it has no removal and inherits NotImplementedError."""
    command = _command(
        sql="StormEvents",
        executed_sql="StormEvents | take 100001",
        spec=KustoKqlEngineSpec,
    )

    with pytest.raises(SupersetErrorException) as excinfo:
        command._get_sql_and_database()  # noqa: SLF001

    assert excinfo.value.status == 400
    assert "cannot be removed" in str(excinfo.value.error.message)


def test_an_unreadable_authored_limit_is_refused_rather_than_unbounded() -> None:
    """With Jinja in their SQL we cannot tell "no limit of their own" from "a
    limit we cannot see", and guessing wrong means far more rows leaving the
    warehouse than they asked for."""
    command = _command(
        sql="SELECT a FROM t LIMIT {{ rows }}",
        executed_sql="SELECT a FROM t LIMIT 100001",
        limiting_factor=LimitingFactor.DROPDOWN,
    )

    with pytest.raises(SupersetErrorException) as excinfo:
        command._get_sql_and_database()  # noqa: SLF001

    assert "cannot be read" in str(excinfo.value.error.message)


def test_a_limit_the_dialect_will_not_carry_becomes_a_post_fetch_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``set_limit_value`` is a no-op for FETCH_MANY engines, so putting the
    user's larger LIMIT back into the SQL silently does nothing; it has to
    bound the fetch instead."""
    from superset.sql.parse import SQLStatement

    monkeypatch.setattr(SQLStatement, "set_limit_value", lambda *a, **k: None)
    command = _command(
        sql="SELECT a FROM t LIMIT 500000",
        executed_sql="SELECT a FROM t LIMIT 100001",
        limiting_factor=LimitingFactor.DROPDOWN,
    )

    sql, _database, _catalog, _schema = command._get_sql_and_database()  # noqa: SLF001

    assert "LIMIT" not in sql.upper()
    assert command._get_row_limit() == 500000  # noqa: SLF001


MODULE = "superset.commands.sql_lab.streaming_export_command"


def test_rls_is_not_touched_when_the_flag_is_off(mocker: MockerFixture) -> None:
    """RLS_IN_SQLLAB off means SQL Lab never injected predicates in the first
    place, so there is nothing to refresh and no reason to connect."""
    schemas = mocker.patch(f"{MODULE}.get_unqualified_table_schemas")
    mocker.patch(f"{MODULE}.is_feature_enabled", return_value=False)
    command = _command()

    sql, *_ = command._get_sql_and_database()  # noqa: SLF001

    assert "LIMIT" not in sql.upper()
    schemas.assert_not_called()


def test_todays_rls_is_applied_before_the_export_runs(
    mocker: MockerFixture,
) -> None:
    """SQL Lab writes a user's predicates into the SQL it runs and stores that
    text, so re-running it would reproduce the rules in force back then. An
    uncapped export makes that window matter."""
    mocker.patch(f"{MODULE}.is_feature_enabled", return_value=True)
    mocker.patch(f"{MODULE}.get_unqualified_table_schemas", return_value={})
    apply = mocker.patch(f"{MODULE}.apply_rls", return_value=True)
    command = _command()

    command._get_sql_and_database()  # noqa: SLF001

    apply.assert_called_once()
    # The statement handed over is the one the export is about to run, after
    # the cap came off -- not the stored text.
    statement = apply.call_args.args[3]
    assert statement.get_limit_value() is None


def test_sql_is_left_alone_when_no_rule_applies(mocker: MockerFixture) -> None:
    """Nothing to add means nothing to rewrite: reformatting SQL through the
    parser for no reason is a change with only risk attached."""
    mocker.patch(f"{MODULE}.is_feature_enabled", return_value=True)
    mocker.patch(f"{MODULE}.get_unqualified_table_schemas", return_value={})
    mocker.patch(f"{MODULE}.apply_rls", return_value=False)
    command = _command(
        executed_sql="SELECT a FROM t", limiting_factor=LimitingFactor.NOT_LIMITED
    )

    sql, *_ = command._get_sql_and_database()  # noqa: SLF001

    assert sql == "SELECT a FROM t"


def test_rls_is_refreshed_even_when_no_cap_was_removed(
    mocker: MockerFixture,
) -> None:
    """A query bounded by the user's own LIMIT needs no cap removal, but its
    stored predicates are just as old as any other query's."""
    mocker.patch(f"{MODULE}.is_feature_enabled", return_value=True)
    mocker.patch(f"{MODULE}.get_unqualified_table_schemas", return_value={})
    apply = mocker.patch(f"{MODULE}.apply_rls", return_value=True)
    command = _command(
        sql="SELECT a FROM t LIMIT 10",
        executed_sql="SELECT a FROM t LIMIT 11",
        limiting_factor=LimitingFactor.QUERY,
    )

    command._get_sql_and_database()  # noqa: SLF001

    apply.assert_called_once()


def test_rls_resolves_the_schema_the_way_sql_lab_does(mocker: MockerFixture) -> None:
    """On an engine without dynamic schemas the editor's selected schema is not
    what the connection reads from, so resolving unqualified tables against
    ``Query.schema`` would file the current rules under a schema the statement
    never touches -- leaving those tables governed by the stored predicates
    alone."""
    mocker.patch(f"{MODULE}.is_feature_enabled", return_value=True)
    schemas = mocker.patch(f"{MODULE}.get_unqualified_table_schemas", return_value={})
    mocker.patch(f"{MODULE}.apply_rls", return_value=True)
    command = _command()
    query = command._query  # noqa: SLF001
    assert query is not None
    query.schema = "editor_selected"
    query.database.resolve_query_default_schema.return_value = "from_the_uri"

    command._get_sql_and_database()  # noqa: SLF001

    assert schemas.call_args.args[2] == "from_the_uri"


def test_a_script_unsafe_to_rerun_is_refused_rather_than_served_from_storage() -> None:
    """The parent command answers a non-read-only script with the stored
    results, which carry the cap this export removes -- and that path skips
    ``_get_sql_and_database`` entirely, so no refusal ever runs. The file
    would be a "full" export of SQL_MAX_ROW rows, reported as 0 rows because
    the progress callback never fires, while the same query as xlsx is
    refused with a 400."""
    command = _command(
        executed_sql="CREATE TEMP TABLE x AS SELECT 1; SELECT * FROM x LIMIT 100001"
    )

    with pytest.raises(SupersetErrorException) as excinfo:
        command.run()

    assert excinfo.value.status == 400


@pytest.mark.parametrize(
    "authored",
    [
        "SELECT a FROM t FETCH FIRST 10 PERCENT ROWS ONLY",
        "SELECT a FROM t FETCH FIRST 10 ROWS WITH TIES",
        "SELECT a FROM t LIMIT 10 * 500",
    ],
)
def test_a_bound_that_is_not_a_fixed_count_is_refused(authored: str) -> None:
    """The parser reports these as no limit at all, which is the one reading
    that must not be acted on: taking Superset's cap off would run the query
    unbounded, against the documented promise that a limit the user wrote is
    kept."""
    command = _command(sql=authored, executed_sql="SELECT a FROM t LIMIT 100001")

    with pytest.raises(SupersetErrorException) as excinfo:
        command._get_sql_and_database()  # noqa: SLF001

    assert excinfo.value.status == 400
    assert "cannot be read" in str(excinfo.value.error.message)


@pytest.mark.parametrize(
    "authored",
    ["SELECT a FROM t", "SELECT a FROM t LIMIT ALL", "SELECT limit_amount FROM t"],
)
def test_sql_that_bounds_nothing_still_exports(authored: str) -> None:
    """``LIMIT ALL`` bounds nothing and a column called ``limit_amount`` is not
    a limit, so neither should be mistaken for one and refused."""
    command = _command(sql=authored, executed_sql="SELECT a FROM t LIMIT 100001")

    sql, *_ = command._get_sql_and_database()  # noqa: SLF001

    assert "LIMIT" not in sql.upper()


def test_a_templated_query_says_the_template_is_the_problem() -> None:
    """Re-running with a higher limit cannot help here: the template is what
    the parser cannot see past."""
    command = _command(
        sql="SELECT a FROM t WHERE d > '{{ from_dttm }}'",
        executed_sql="SELECT a FROM t LIMIT 100001",
    )

    with pytest.raises(SupersetErrorException) as excinfo:
        command._get_sql_and_database()  # noqa: SLF001

    message = str(excinfo.value.error.message)
    assert "templated" in message
    assert "higher limit" not in message


def test_the_rls_schema_is_resolved_from_the_sql_that_runs(
    mocker: MockerFixture,
) -> None:
    """The original template params are not persisted, so re-rendering the
    query's Jinja source would fail to parse a templated query and fail the
    export. The stored SQL is already rendered."""
    mocker.patch(f"{MODULE}.is_feature_enabled", return_value=True)
    mocker.patch(f"{MODULE}.get_unqualified_table_schemas", return_value={})
    mocker.patch(f"{MODULE}.apply_rls", return_value=False)
    command = _command(
        sql="SELECT * FROM {{ tbl }} LIMIT 10",
        executed_sql="SELECT * FROM orders LIMIT 11",
        limiting_factor=LimitingFactor.QUERY,
    )
    query = command._query  # noqa: SLF001
    assert query is not None

    command._get_sql_and_database()  # noqa: SLF001

    resolve = query.database.resolve_query_default_schema
    resolve.assert_called_once()
    assert "{{" not in resolve.call_args.args[0]
    assert resolve.call_args.kwargs["rendered"] is True
