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
"""Unit tests for resource-level authorization in QueryEstimationCommand."""

from collections.abc import Iterator
from typing import cast
from unittest.mock import MagicMock, Mock, patch, PropertyMock

import pytest

from superset.commands.sql_lab.estimate import (
    EstimateQueryCostType,
    QueryEstimationCommand,
)
from superset.db_engine_specs.base import BaseEngineSpec
from superset.db_engine_specs.clickhouse import ClickHouseConnectEngineSpec
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.db_engine_specs.snowflake import SnowflakeEngineSpec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2RedirectError,
    SupersetErrorException,
    SupersetGenericDBErrorException,
    SupersetSecurityException,
)
from tests.unit_tests.conftest import with_feature_flags


def _make_params(**kwargs: object) -> EstimateQueryCostType:
    base: EstimateQueryCostType = {
        "database_id": 1,
        "sql": "SELECT 1",
        "template_params": {},
        "catalog": None,
        "schema": None,
    }
    base.update(kwargs)  # type: ignore[typeddict-item]
    return base


@pytest.mark.parametrize("engine", ["bigquery", "postgresql"])
@patch("superset.commands.sql_lab.estimate.app")
def test_manual_estimate_passes_native_rows_to_custom_formatter(
    mock_app: MagicMock, engine: str
) -> None:
    """Configured formatters receive unmodified engine rows and own the response."""
    formatted = [{"estimate": "custom display"}]
    formatter = MagicMock(return_value=formatted)
    mock_app.config = {
        "SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT": 10,
        "QUERY_COST_FORMATTERS_BY_ENGINE": {engine: formatter},
    }
    command = QueryEstimationCommand(_make_params())
    database = MagicMock()
    database.db_engine_spec.engine = engine
    estimate = [{"KB Processed": 1.0} if engine == "bigquery" else {"Total cost": 12.5}]
    database.db_engine_spec.estimate_query_cost.return_value = estimate
    with (
        patch.object(
            command, "_load_database_and_render", return_value=(database, "SELECT 1")
        ),
        patch.object(command, "_apply_sql_security", return_value="SELECT 1"),
    ):
        result = command.run()
    assert result is formatted
    formatter.assert_called_once_with(estimate)
    assert formatter.call_args.args[0] is estimate
    database.db_engine_spec.query_cost_formatter.assert_not_called()


def _security_exception() -> SupersetSecurityException:
    return SupersetSecurityException(
        SupersetError(
            message="Access denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.WARNING,
        )
    )


# ---------------------------------------------------------------------------
# Existing behaviour: database not found
# ---------------------------------------------------------------------------


@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_validate_raises_when_database_not_found(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
) -> None:
    """404 is raised before the access check when the database does not exist."""
    mock_dao.find_by_id.return_value = None

    command = QueryEstimationCommand(_make_params())
    with pytest.raises(SupersetErrorException) as exc_info:
        command.validate()

    assert exc_info.value.error.error_type == SupersetErrorType.RESULTS_BACKEND_ERROR
    mock_security_manager.raise_for_access.assert_not_called()


# ---------------------------------------------------------------------------
# New behaviour: database exists but caller has no access
# ---------------------------------------------------------------------------


@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_validate_raises_when_database_access_denied(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
) -> None:
    """SupersetSecurityException propagates when raise_for_access denies access."""
    mock_database = MagicMock()
    mock_dao.find_by_id.return_value = mock_database
    mock_security_manager.raise_for_access.side_effect = _security_exception()

    command = QueryEstimationCommand(_make_params())
    with pytest.raises(SupersetSecurityException):
        command.validate()

    mock_security_manager.raise_for_access.assert_called_once()


# ---------------------------------------------------------------------------
# New behaviour: authorised caller succeeds
# ---------------------------------------------------------------------------


@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_validate_succeeds_for_authorised_user(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
) -> None:
    """validate() completes without error when access is granted."""
    mock_database = MagicMock()
    mock_dao.find_by_id.return_value = mock_database
    mock_security_manager.raise_for_access.return_value = None

    command = QueryEstimationCommand(_make_params())
    command.validate()  # must not raise

    call_kwargs = mock_security_manager.raise_for_access.call_args.kwargs
    assert call_kwargs["database"] is mock_database


# ---------------------------------------------------------------------------
# Kwarg correctness
# ---------------------------------------------------------------------------


@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_raise_for_access_called_with_correct_database(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
) -> None:
    """The database object fetched from the session is passed to raise_for_access."""
    mock_database = MagicMock()
    mock_database.id = 42
    mock_dao.find_by_id.return_value = mock_database
    mock_security_manager.raise_for_access.return_value = None

    command = QueryEstimationCommand(_make_params(database_id=42))
    command.validate()

    call_kwargs = mock_security_manager.raise_for_access.call_args.kwargs
    assert call_kwargs["database"] is mock_database


# ---------------------------------------------------------------------------
# Regression: the SQL to be estimated must be authorized, not just the handle
# ---------------------------------------------------------------------------


@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_validate_authorizes_the_sql_to_be_estimated(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
) -> None:
    """
    ``raise_for_access`` must receive the SQL so table-level authorization
    runs; a bare ``database=`` argument matches no branch and checks nothing.
    """
    mock_database = MagicMock()
    mock_dao.find_by_id.return_value = mock_database

    command = QueryEstimationCommand(
        _make_params(sql="SELECT * FROM secret_table", schema="main")
    )
    command.validate()

    mock_security_manager.raise_for_access.assert_called_once_with(
        database=mock_database,
        sql="SELECT * FROM secret_table",
        catalog=None,
        schema="main",
        template_params={},
        force_dataset_match=True,
        rendered_sql="SELECT * FROM secret_table",
    )


# ---------------------------------------------------------------------------
# SQL security controls applied on the estimate path (parity with executor)
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _engine_spec_reads_estimate_app_config() -> Iterator[None]:
    """
    ``@patch("...estimate.app")`` stubs the config for this module; the engine
    spec resolves the function denylist from its own ``app`` reference, so point
    that one at the same stub.
    """
    from superset.commands.sql_lab import estimate

    proxy = MagicMock()
    type(proxy).config = PropertyMock(side_effect=lambda: estimate.app.config)
    with patch("superset.db_engine_specs.base.app", proxy):
        yield


def _make_command_with_db(
    sql: str,
    *,
    allow_dml: bool = False,
    engine_spec: type[BaseEngineSpec] = PostgresEngineSpec,
) -> QueryEstimationCommand:
    command = QueryEstimationCommand(_make_params(sql=sql))
    command._database = MagicMock()
    command._database.db_engine_spec = engine_spec
    command._database.allow_dml = allow_dml
    command._catalog = None
    command._schema = ""
    return command


@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_blocks_dml_when_not_allowed(mock_app: MagicMock) -> None:
    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    from superset.exceptions import SupersetDMLNotAllowedException

    command = _make_command_with_db("INSERT INTO t VALUES (1)", allow_dml=False)
    with pytest.raises(SupersetDMLNotAllowedException):
        command._apply_sql_security("INSERT INTO t VALUES (1)")


@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_allows_dml_when_enabled(mock_app: MagicMock) -> None:
    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    command = _make_command_with_db("INSERT INTO t VALUES (1)", allow_dml=True)
    # No exception; SQL returned unchanged (RLS disabled by default).
    assert command._apply_sql_security("INSERT INTO t VALUES (1)")


@pytest.mark.parametrize("allow_dml", [False, True])
@pytest.mark.parametrize(
    "sql, expected_heads",
    [
        ("PUT file:///tmp/data.csv @my_stage", "PUT"),
        ("GET @my_stage 'file:///tmp/'", "GET"),
        ("REMOVE @my_stage/b; PUT file:///tmp/a @my_stage", "PUT, REMOVE"),
    ],
)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_blocks_client_file_transfer(
    mock_app: MagicMock, sql: str, expected_heads: str, allow_dml: bool
) -> None:
    """
    The estimate path rejects client-side file-transfer statements regardless
    of `allow_dml`, matching the execution path.
    """
    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    from superset.exceptions import SupersetDisallowedClientFileTransferException

    command = _make_command_with_db(
        sql, allow_dml=allow_dml, engine_spec=SnowflakeEngineSpec
    )
    with pytest.raises(SupersetDisallowedClientFileTransferException) as excinfo:
        command._apply_sql_security(sql)

    assert excinfo.value.error.message == (
        "SQL statement contains disallowed client-side "
        f"file-transfer command(s): {expected_heads}"
    )


@patch("superset.commands.sql_lab.estimate.is_feature_enabled", return_value=False)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_blocks_disallowed_table(
    mock_app: MagicMock,
    mock_is_feature_enabled: MagicMock,
) -> None:
    """A query referencing a table on ``DISALLOWED_SQL_TABLES`` for the engine
    is rejected on the estimate path with ``SupersetDisallowedSQLTableException``,
    mirroring the execution-time denylist gate."""
    mock_app.config = {
        "DISALLOWED_SQL_FUNCTIONS": {},
        "DISALLOWED_SQL_TABLES": {"postgresql": {"secrets"}},
    }
    from superset.exceptions import SupersetDisallowedSQLTableException

    command = _make_command_with_db("SELECT * FROM secrets", allow_dml=True)
    cast(
        MagicMock, command._database
    ).resolve_query_default_schema.return_value = "public"
    with pytest.raises(SupersetDisallowedSQLTableException):
        command._apply_sql_security("SELECT * FROM secrets")


@patch("superset.commands.sql_lab.estimate.is_feature_enabled", return_value=False)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_denylist_runs_schema_gate(
    mock_app: MagicMock,
    mock_is_feature_enabled: MagicMock,
) -> None:
    """The denylist check resolves the effective schema through the shared
    query-aware ``resolve_query_default_schema`` (not the static
    ``get_default_schema``), so the engine's per-query security gate — e.g. the
    Postgres ``search_path`` check — runs on the estimate path even with RLS
    disabled, matching ``sql_lab.execute_sql_statements``."""
    mock_app.config = {
        "DISALLOWED_SQL_FUNCTIONS": {},
        "DISALLOWED_SQL_TABLES": {"postgresql": {"secrets"}},
    }
    # The estimated text is clean; the resolver's own check (here, of a render
    # of the source) is what rejects it.
    command = _make_command_with_db(
        "{{ 'SET search_path = other;' }} SELECT * FROM t", allow_dml=True
    )
    database = cast(MagicMock, command._database)
    database.resolve_query_default_schema.side_effect = _security_exception()

    with pytest.raises(SupersetSecurityException):
        command._apply_sql_security("SELECT * FROM t")

    database.resolve_query_default_schema.assert_called_once()


@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_blocks_disallowed_function(mock_app: MagicMock) -> None:
    """A disallowed function cannot be probed via cost estimation either."""
    mock_app.config = {
        "DISALLOWED_SQL_FUNCTIONS": {"postgresql": {"PG_SLEEP"}},
        "DISALLOWED_SQL_TABLES": {},
    }
    from superset.exceptions import SupersetDisallowedSQLFunctionException

    command = _make_command_with_db("SELECT pg_sleep(1)", allow_dml=True)
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        command._apply_sql_security("SELECT pg_sleep(1)")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM remote('host', db, tbl)",
        "SELECT * FROM url('http://example.com/data', 'CSV')",
    ],
)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_blocks_function_configured_for_parent_spec(
    mock_app: MagicMock, sql: str
) -> None:
    """``clickhousedb`` subclasses ``clickhouse``; a function listed only under
    ``clickhouse`` is still rejected on the estimate path."""
    mock_app.config = {
        "DISALLOWED_SQL_FUNCTIONS": {"clickhouse": {"remote", "url"}},
        "DISALLOWED_SQL_TABLES": {},
    }
    from superset.exceptions import SupersetDisallowedSQLFunctionException

    command = _make_command_with_db(
        sql, allow_dml=True, engine_spec=ClickHouseConnectEngineSpec
    )
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        command._apply_sql_security(sql)


@patch("superset.commands.sql_lab.estimate.app")
def test_run_blocks_inherited_function_before_cost_estimation(
    mock_app: MagicMock,
) -> None:
    """Mock only estimation IO; the wrapped spec must enforce its parent's list."""
    from superset.exceptions import SupersetDisallowedSQLFunctionException

    mock_app.config = {
        "DISALLOWED_SQL_FUNCTIONS": {"clickhouse": {"url"}},
        "DISALLOWED_SQL_TABLES": {},
        "SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT": 10,
        "QUERY_COST_FORMATTERS_BY_ENGINE": {},
    }
    spec = Mock(
        wraps=ClickHouseConnectEngineSpec, engine=ClickHouseConnectEngineSpec.engine
    )
    spec.estimate_query_cost.return_value = 100
    spec.query_cost_formatter.return_value = [{"value": 100}]
    command = _make_command_with_db("SELECT 1")
    database = MagicMock()
    database.db_engine_spec = spec
    command._database = database
    rendered = {"sql": "SELECT 1"}

    def _validated() -> tuple[MagicMock, str]:
        return database, rendered["sql"]

    with patch.object(command, "_load_database_and_render", side_effect=_validated):
        assert command.run() == [{"value": 100}]
        spec.estimate_query_cost.assert_called_once()
        spec.estimate_query_cost.reset_mock()

        rendered["sql"] = "SELECT * FROM url('http://example.com/data', 'CSV')"
        with pytest.raises(SupersetDisallowedSQLFunctionException):
            command.run()

    spec.estimate_query_cost.assert_not_called()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT pg_stat_reset()",
        "SELECT dblink_exec('host=h dbname=d', 'DELETE FROM t')",
        "SELECT dblink_connect_u('c', 'host=h dbname=d')",
        "SELECT dblink_send_query('c', 'DELETE FROM t')",
        "SELECT pg_cancel_backend(1234)",
    ],
)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_blocks_shipped_default_functions(
    mock_app: MagicMock, sql: str
) -> None:
    """Shipped DISALLOWED_SQL_FUNCTIONS catches dblink and pg_* state-mutators."""
    from superset.config import DISALLOWED_SQL_FUNCTIONS
    from superset.exceptions import SupersetDisallowedSQLFunctionException

    mock_app.config = {
        "DISALLOWED_SQL_FUNCTIONS": DISALLOWED_SQL_FUNCTIONS,
        "DISALLOWED_SQL_TABLES": {},
    }
    command = _make_command_with_db(sql, allow_dml=True)
    with pytest.raises(SupersetDisallowedSQLFunctionException):
        command._apply_sql_security(sql)


@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_allows_benign_select(mock_app: MagicMock) -> None:
    """A benign statement passes through unchanged (no false positives)."""
    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    command = _make_command_with_db("SELECT 1", allow_dml=False)
    # No disallowed content, no mutation, RLS disabled -> returned unchanged.
    assert command._apply_sql_security("SELECT 1") == "SELECT 1"


@patch("superset.commands.sql_lab.estimate.apply_rls")
@patch("superset.commands.sql_lab.estimate.is_feature_enabled", return_value=True)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_injects_rls_when_enabled(
    mock_app: MagicMock,
    mock_is_feature_enabled: MagicMock,
    mock_apply_rls: MagicMock,
) -> None:
    """With RLS_IN_SQLLAB enabled, RLS predicates are applied per statement so
    the estimate reflects the constrained query the user could actually run."""
    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    command = _make_command_with_db("SELECT * FROM t", allow_dml=False)

    result = command._apply_sql_security("SELECT * FROM t")

    mock_is_feature_enabled.assert_called_with("RLS_IN_SQLLAB")
    mock_apply_rls.assert_called_once()
    # Effective schema is resolved through the shared query-aware
    # ``Database.resolve_query_default_schema`` (which builds and expunges the
    # transient probe), keeping parity with the execution path.
    cast(MagicMock, command._database).resolve_query_default_schema.assert_called_once()
    assert isinstance(result, str)


@patch("superset.commands.sql_lab.estimate.apply_rls")
@patch("superset.commands.sql_lab.estimate.is_feature_enabled", return_value=True)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_resolves_default_schema_for_rls(
    mock_app: MagicMock,
    mock_is_feature_enabled: MagicMock,
    mock_apply_rls: MagicMock,
) -> None:
    """When no catalog/schema is supplied, RLS must be applied against the
    database's *resolved* default catalog/schema — mirroring the execution path
    (``SQLExecutor`` / ``sql_lab.execute_sql_statements``). Passing the raw
    ``""``/``None`` would let unqualified tables dodge RLS predicates that the
    real query enforces, defeating the security parity goal of this command.
    """
    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    command = _make_command_with_db("SELECT * FROM t", allow_dml=False)
    database = cast(MagicMock, command._database)
    # Caller passed nothing: schema is "" and catalog is None.
    command._schema = ""
    command._catalog = None
    database.get_default_catalog.return_value = "default_catalog"
    database.resolve_query_default_schema.return_value = "public"

    command._apply_sql_security("SELECT * FROM t")

    # Default catalog/schema are resolved before injection, in the same order
    # as the executor (catalog first, then schema derived per-query). The schema
    # goes through the shared ``resolve_query_default_schema`` so engine-specific
    # per-query security gates (e.g. the Postgres ``search_path`` check) run too.
    database.get_default_catalog.assert_called_once_with()
    database.resolve_query_default_schema.assert_called_once()

    # RLS is applied with the *resolved* values, never the raw ""/None.
    # apply_rls(database, catalog, schema, statement)
    call_args = mock_apply_rls.call_args.args
    assert call_args[1] == "default_catalog"
    assert call_args[2] == "public"


@patch("superset.commands.sql_lab.estimate.apply_rls")
@patch("superset.commands.sql_lab.estimate.is_feature_enabled", return_value=True)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_respects_explicit_catalog_schema(
    mock_app: MagicMock,
    mock_is_feature_enabled: MagicMock,
    mock_apply_rls: MagicMock,
) -> None:
    """An explicitly supplied catalog short-circuits default-catalog resolution,
    and the explicit schema wins as the RLS target — but the schema resolver
    ``resolve_query_default_schema`` is still invoked so the engine's per-query
    security gate runs even when a schema is pinned (parity with the executor,
    which calls it unconditionally)."""
    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    command = _make_command_with_db("SELECT * FROM t", allow_dml=False)
    database = cast(MagicMock, command._database)
    command._catalog = "my_catalog"
    command._schema = "my_schema"

    command._apply_sql_security("SELECT * FROM t")

    # Explicit catalog wins, so the default-catalog lookup is skipped...
    database.get_default_catalog.assert_not_called()
    # ...but the schema gate must run even when a schema is pinned, otherwise an
    # explicit-schema estimate could smuggle a ``SET search_path`` past the gate
    # the executor enforces.
    database.resolve_query_default_schema.assert_called_once()
    call_args = mock_apply_rls.call_args.args
    assert call_args[1] == "my_catalog"
    assert call_args[2] == "my_schema"


@patch("superset.commands.sql_lab.estimate.apply_rls")
@patch("superset.commands.sql_lab.estimate.is_feature_enabled", return_value=True)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_propagates_engine_schema_gate(
    mock_app: MagicMock,
    mock_is_feature_enabled: MagicMock,
    mock_apply_rls: MagicMock,
) -> None:
    """Default-schema resolution goes through ``resolve_query_default_schema``,
    so an engine-specific per-query security gate (e.g. the Postgres
    ``search_path`` check that rejects ``SET search_path = ...``) is enforced on
    the estimate path too, rather than being silently bypassed.
    """
    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    command = _make_command_with_db(
        "SET search_path = secret; SELECT * FROM t", allow_dml=True
    )
    database = cast(MagicMock, command._database)
    command._schema = ""
    command._catalog = None
    database.get_default_catalog.return_value = "default_catalog"
    database.resolve_query_default_schema.side_effect = _security_exception()

    with pytest.raises(SupersetSecurityException):
        command._apply_sql_security("SET search_path = secret; SELECT * FROM t")

    # RLS injection must not happen once the schema gate has rejected the query.
    mock_apply_rls.assert_not_called()


@patch("superset.commands.sql_lab.estimate.apply_rls")
@patch("superset.commands.sql_lab.estimate.is_feature_enabled", return_value=True)
@patch("superset.commands.sql_lab.estimate.app")
def test_apply_sql_security_schema_gate_reads_rendered_sql_as_is(
    mock_app: MagicMock,
    mock_is_feature_enabled: MagicMock,
    mock_apply_rls: MagicMock,
    app_context: None,
) -> None:
    """The SQL estimated is already rendered, so the engine's schema gate reads
    it as-is rather than rendering it again into text without the ``SET``."""
    from superset.models.core import Database
    from tests.unit_tests.conftest import with_feature_flags

    mock_app.config = {"DISALLOWED_SQL_FUNCTIONS": {}, "DISALLOWED_SQL_TABLES": {}}
    command = QueryEstimationCommand(_make_params())
    command._database = Database(
        id=1,
        database_name="pg",
        sqlalchemy_uri="postgresql://u:p@h/analytics",
        allow_dml=True,
    )
    command._schema = ""
    command._catalog = None
    rendered = (
        "SELECT 1; /* {% if 0 %} */ SET search_path TO s; /* {% endif %} */ "
        "SELECT * FROM t"
    )

    @with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
    def apply() -> None:
        command._apply_sql_security(rendered)

    with pytest.raises(SupersetSecurityException, match="search path"):
        apply()
    mock_apply_rls.assert_not_called()


# ---------------------------------------------------------------------------
# process_template() error handling: raw jinja2 errors must not leak from run()
# ---------------------------------------------------------------------------


@patch("superset.jinja_context.get_template_processor")
@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_run_wraps_raw_jinja_undefined_error(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
    mock_get_template_processor: MagicMock,
) -> None:
    """A raw jinja2 ``UndefinedError`` from ``process_template()`` (the
    bare-raise fallback in ``BaseTemplateProcessor.process_template`` for
    undefined attribute/subscript access, e.g. ``{{ foo.bar }}``) must not
    leak past ``run()`` -- it should surface as a typed
    ``SupersetErrorException``, matching the ``ExecuteSqlCommand`` sibling's
    broad-catch pattern in ``commands/sql_lab/execute.py``."""
    from jinja2.exceptions import UndefinedError

    mock_database = MagicMock()
    mock_dao.find_by_id.return_value = mock_database
    mock_security_manager.raise_for_access.return_value = None
    mock_get_template_processor.return_value.process_template.side_effect = (
        UndefinedError("'foo' is undefined")
    )

    command = QueryEstimationCommand(
        _make_params(sql="SELECT {{ foo.bar }}", template_params={"x": 1})
    )
    with pytest.raises(SupersetErrorException) as exc_info:
        command.run()

    assert exc_info.value.status == 400
    assert exc_info.value.error.error_type == SupersetErrorType.GENERIC_COMMAND_ERROR


# ---------------------------------------------------------------------------
# estimate_query_cost() error handling: a raw simplejson JSONDecodeError from
# parsing the engine's cost-estimate response must not leak from run()
# ---------------------------------------------------------------------------


@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_run_wraps_raw_jsondecodeerror_from_cost_estimation(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
) -> None:
    """A raw ``simplejson.JSONDecodeError`` raised while parsing the engine's
    cost-estimate response (e.g. Presto/Trino ``EXPLAIN (TYPE IO, FORMAT JSON)``
    emitting a bare ``NaN`` token for tables lacking computed statistics) must
    not leak past ``run()`` -- it should surface as a typed
    ``SupersetErrorException`` with a 500 ``GENERIC_BACKEND_ERROR``, mirroring
    the sibling ``TemplateError`` conversion in the same function."""
    # ``superset.utils.json`` is simplejson-backed, so ``json.JSONDecodeError``
    # here *is* ``simplejson.errors.JSONDecodeError`` -- the concrete class the
    # Presto/Trino cost-estimate parse raises, which is distinct from the stdlib
    # ``json.JSONDecodeError``. Using the util keeps us off the banned direct
    # ``simplejson`` import while exercising the exact raised type.
    from superset.utils import json

    mock_database = MagicMock()
    mock_dao.find_by_id.return_value = mock_database
    mock_security_manager.raise_for_access.return_value = None
    # The raw class actually raised by superset.utils.json (simplejson-backed)
    # when the driver response contains a literal NaN token.
    mock_database.db_engine_spec.estimate_query_cost.side_effect = json.JSONDecodeError(
        "Expecting value", "{}", 0
    )

    command = QueryEstimationCommand(_make_params())
    with pytest.raises(SupersetErrorException) as exc_info:
        command.run()

    assert exc_info.value.status == 500
    assert exc_info.value.error.error_type == SupersetErrorType.GENERIC_BACKEND_ERROR


# ---------------------------------------------------------------------------
# Raw DBAPI errors from estimate_query_cost must not leak from run()
# ---------------------------------------------------------------------------


@patch("superset.commands.sql_lab.estimate.app")
@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_run_wraps_raw_dbapi_error_from_cost_estimation(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
    mock_app: MagicMock,
) -> None:
    """A raw DBAPI exception (e.g. ``psycopg2.errors.SyntaxError``) raised by
    ``estimate_query_cost`` when EXPLAIN parses invalid SQL must not leak past
    ``run()`` — it should surface as ``SupersetGenericDBErrorException`` with
    ``status == 400`` and ``GENERIC_DB_ENGINE_ERROR``, mirroring the sibling
    pattern in ``SynchronousSqlJsonExecutor.execute()``."""
    import psycopg2.errors

    mock_database = MagicMock()
    mock_dao.find_by_id.return_value = mock_database
    mock_security_manager.raise_for_access.return_value = None
    mock_app.config = {
        "SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT": 10,
        "QUERY_COST_FORMATTERS_BY_ENGINE": {},
        "DISALLOWED_SQL_FUNCTIONS": {},
        "DISALLOWED_SQL_TABLES": {},
    }
    mock_database.db_engine_spec.estimate_query_cost.side_effect = (
        psycopg2.errors.UndefinedTable('relation "nonexistent_table" does not exist')
    )

    sql = "SELECT 1 FROM nonexistent_table"
    command = QueryEstimationCommand(_make_params(sql=sql))
    with pytest.raises(SupersetGenericDBErrorException) as exc_info:
        command.run()

    assert exc_info.value.status == 400
    assert exc_info.value.error.error_type == SupersetErrorType.GENERIC_DB_ENGINE_ERROR


# ---------------------------------------------------------------------------
# OAuth2RedirectError must pass through run() untouched, not be swallowed
# by the broad DBAPI-error catch-all above
# ---------------------------------------------------------------------------


@patch("superset.commands.sql_lab.estimate.app")
@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_run_reraises_oauth2_redirect_error_from_cost_estimation(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
    mock_app: MagicMock,
) -> None:
    """``OAuth2RedirectError`` raised by ``estimate_query_cost`` (via
    ``get_raw_connection`` -> ``check_for_oauth2``) must propagate unchanged
    so the frontend can drive the interactive re-auth flow — it must not be
    re-wrapped into ``SupersetGenericDBErrorException`` by the broad
    except-Exception clause, mirroring the sibling guard in
    ``sql_lab.py``'s ``execute_sql_statements()``."""
    mock_database = MagicMock()
    mock_dao.find_by_id.return_value = mock_database
    mock_security_manager.raise_for_access.return_value = None
    mock_app.config = {
        "SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT": 10,
        "QUERY_COST_FORMATTERS_BY_ENGINE": {},
        "DISALLOWED_SQL_FUNCTIONS": {},
        "DISALLOWED_SQL_TABLES": {},
    }
    mock_database.db_engine_spec.estimate_query_cost.side_effect = OAuth2RedirectError(
        url="https://example.org/oauth2/authorize",
        tab_id="tab-1",
        redirect_uri="https://example.org/oauth2/callback",
    )

    sql = "SELECT 1"
    command = QueryEstimationCommand(_make_params(sql=sql))
    with pytest.raises(OAuth2RedirectError) as exc_info:
        command.run()

    assert exc_info.value.status == 403


# ---------------------------------------------------------------------------
# The estimated text is the text the checks see
# ---------------------------------------------------------------------------


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@patch("superset.commands.sql_lab.estimate.app")
@patch("superset.security_manager", new_callable=MagicMock)
@patch("superset.commands.sql_lab.estimate.DatabaseDAO")
def test_run_reads_partitions_in_the_selected_schema(
    mock_dao: MagicMock,
    mock_security_manager: MagicMock,
    mock_app: MagicMock,
    app_context: None,
) -> None:
    """
    The access check qualifies a table named in ``latest_partition`` with the
    request's schema, so rendering reads the partitions of that same table,
    not of the connection's default schema.
    """
    from superset.db_engine_specs.presto import PrestoEngineSpec
    from superset.models.core import Database
    from superset.sql.parse import Table

    mock_app.config = {
        "DISALLOWED_SQL_FUNCTIONS": {},
        "DISALLOWED_SQL_TABLES": {},
        "SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT": 10,
        "QUERY_COST_FORMATTERS_BY_ENGINE": {},
    }
    mock_dao.find_by_id.return_value = Database(
        database_name="presto_db", sqlalchemy_uri="presto://host/hive"
    )
    command = QueryEstimationCommand(
        _make_params(
            sql="SELECT * FROM t WHERE ds = '{{ presto.latest_partition('t') }}'",
            template_params={"x": 1},
            catalog="hive",
            schema="selected",
        )
    )
    with (
        patch.object(
            PrestoEngineSpec,
            "latest_partition",
            return_value=(["ds"], ["2024-01-01"]),
        ) as latest_partition,
        patch.object(PrestoEngineSpec, "estimate_query_cost", return_value=[]),
    ):
        command.run()

    assert latest_partition.call_args.kwargs["table"] == Table("t", "selected", "hive")


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@patch("superset.commands.sql_lab.estimate.is_feature_enabled", return_value=False)
@patch("superset.commands.sql_lab.estimate.app")
def test_estimate_checks_the_estimated_text_for_search_path_changes(
    mock_app: MagicMock,
    mock_is_feature_enabled: MagicMock,
    app_context: None,
) -> None:
    """
    Without template parameters the estimate runs the SQL as written, so the
    Postgres ``search_path`` check runs on that text too, not only on a render
    of it, which can drop a statement the estimate still sees.
    """
    from superset.models.core import Database

    mock_app.config = {
        "DISALLOWED_SQL_FUNCTIONS": {},
        "DISALLOWED_SQL_TABLES": {"postgresql": {"blocked_table"}},
    }
    sql = "/* {% if 0 %} */ SET search_path TO other; /* {% endif %} */ SELECT * FROM t"
    command = QueryEstimationCommand(_make_params(sql=sql, schema="public"))
    command._database = Database(
        database_name="pg", sqlalchemy_uri="postgresql://user:pass@host/db"
    )

    with pytest.raises(SupersetSecurityException, match="search path"):
        command._apply_sql_security(sql)
