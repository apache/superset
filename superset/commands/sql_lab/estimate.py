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
from __future__ import annotations

import logging
from functools import cache, partial
from typing import Any, NotRequired, TypedDict

from flask import current_app as app
from flask_babel import gettext as __
from jinja2.exceptions import TemplateError
from marshmallow import ValidationError

from superset import config, db, is_feature_enabled
from superset.commands.base import BaseCommand
from superset.daos.database import DatabaseDAO
from superset.db_engine_specs.query_warning import (
    query_warning_applies_to_user,
    QueryWarningCheck,
    QueryWarningResult,
    QueryWarningRuleSchema,
    validate_query_warning_rule,
)
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    OAuth2RedirectError,
    SupersetDisallowedClientFileTransferException,
    SupersetDisallowedSQLFunctionException,
    SupersetDisallowedSQLTableException,
    SupersetDMLNotAllowedException,
    SupersetErrorException,
    SupersetGenericDBErrorException,
    SupersetTimeoutException,
)
from superset.models.core import Database
from superset.models.sql_lab import Query
from superset.sql.parse import SQLScript
from superset.sql_lab import prepare_sql_for_execution
from superset.sqllab.utils import render_and_authorize_sql, set_query_limit
from superset.utils import core as utils, json
from superset.utils.rls import (
    apply_rls,
    get_disallowed_tables,
    get_unqualified_table_schemas,
    has_qualified_table_entry,
)

logger = logging.getLogger(__name__)


class EstimateQueryCostType(TypedDict):
    database_id: int
    sql: str
    template_params: dict[str, Any]
    catalog: str | None
    schema: str | None
    check_warning: NotRequired[bool]
    query_limit: NotRequired[int | None]


class QueryEstimationCommand(BaseCommand):
    _database_id: int
    _sql: str
    _template_params: dict[str, Any]
    _schema: str
    # Set by callers that invoke ``_apply_sql_security`` on its own.
    # ``run()`` passes the database it loaded and does not assign this.
    _database: Database
    _catalog: str | None

    def __init__(self, params: EstimateQueryCostType) -> None:
        self._database_id = params["database_id"]
        self._sql = params.get("sql", "")
        self._template_params = params.get("template_params", {})
        self._schema = params.get("schema") or ""
        self._catalog = params.get("catalog")
        self._check_warning = params.get("check_warning", False)
        self._query_limit = params.get("query_limit")

    def validate(self) -> None:
        self._load_database_and_render()

    def load_database(self) -> Database:
        """Resolve the scoped connection without rendering the SQL template."""
        # Load the database through the DAO so ``DatabaseFilter`` scopes
        # visibility the same way it does on the SQL Lab execution path.
        database = DatabaseDAO.find_by_id(self._database_id)
        if not database:
            raise SupersetErrorException(
                SupersetError(
                    message=__("The database could not be found"),
                    error_type=SupersetErrorType.RESULTS_BACKEND_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=404,
            )
        return database

    def _load_database_and_render(self) -> tuple[Database, str]:
        """Load the database and render and authorize the SQL to estimate."""
        database = self.load_database()
        # Pass the SQL so table-level authorization runs, mirroring the SQL
        # Lab execution path. The template is rendered once here; the
        # rendered text is what gets checked and, in ``run()``, estimated.
        try:
            rendered_sql = render_and_authorize_sql(
                database,
                self._sql,
                self._template_params,
                catalog=self._catalog,
                schema=self._schema or None,
            )
        except TemplateError as ex:
            raise SupersetErrorException(
                SupersetError(
                    message=str(ex),
                    error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=400,
            ) from ex
        return database, rendered_sql

    def _apply_sql_security(self, sql: str, database: Database | None = None) -> str:
        """Run the disallowed-function/table, file-transfer, DML and RLS controls
        against the SQL to be estimated, mirroring
        ``sql_lab.execute_sql_statements``.

        Returns the SQL with RLS predicates injected (when ``RLS_IN_SQLLAB`` is
        enabled), so the cost estimate reflects the same constrained query the
        user would actually be allowed to run.

        ``database`` is the one ``run()`` loaded. When it is omitted, the
        database previously supplied on the command is used.
        """
        if database is None:
            database = self._database
        db_engine_spec = database.db_engine_spec
        parsed_script = SQLScript(sql, engine=db_engine_spec.engine)

        disallowed_functions = db_engine_spec.get_disallowed_sql_functions()
        if disallowed_functions and parsed_script.check_functions_present(
            disallowed_functions
        ):
            raise SupersetDisallowedSQLFunctionException(disallowed_functions)

        disallowed_tables = app.config["DISALLOWED_SQL_TABLES"].get(
            db_engine_spec.engine,
            set(),
        )
        rls_enabled = is_feature_enabled("RLS_IN_SQLLAB")

        # Resolve the effective per-query schema once, the same way the execution
        # path does (``sql_lab.execute_sql_statements``), but only when a control
        # below actually needs it. Going through ``get_default_schema_for_query``
        # rather than the static ``get_default_schema`` runs engine-specific
        # per-query security gates too — e.g. ``PostgresEngineSpec`` rejects a
        # query that sets ``search_path`` — and resolves unqualified references to
        # the schema the engine uses at runtime, so both the denylist check and
        # RLS injection match the execution path exactly.
        catalog: str | None = None
        effective_schema = ""
        if disallowed_tables or rls_enabled:
            # The resolver reads the text that is estimated as-is, without
            # rendering it again.
            catalog = self._catalog or database.get_default_catalog()
            resolved_schema = database.resolve_query_default_schema(
                sql, self._schema, catalog, rendered=True
            )
            # An explicit schema still wins for matching/RLS targeting; otherwise
            # fall back to the runtime-resolved default.
            effective_schema = self._schema or resolved_schema or ""

        # A query without a schema still reads unqualified tables through the
        # connection's search path, so RLS and schema-qualified denylist entries
        # match each against the schema it's read from there. Looking that up
        # connects to the database, so it runs at most once and only when a
        # control needs it.
        table_schemas = cache(
            partial(
                get_unqualified_table_schemas,
                database,
                catalog,
                effective_schema,
                parsed_script.statements,
            )
        )

        if disallowed_tables:
            # Honors schema-qualified denylist entries (e.g.
            # ``information_schema.tables``) and reports only the tables
            # actually referenced by the query.
            found_tables = get_disallowed_tables(
                database,
                parsed_script,
                disallowed_tables,
                table_schemas()
                if has_qualified_table_entry(disallowed_tables)
                else effective_schema,
            )
            if found_tables:
                raise SupersetDisallowedSQLTableException(found_tables)

        # Rejected regardless of `allow_dml`: these do host file I/O, not DML.
        if file_transfer_commands := parsed_script.get_client_file_transfer_commands():
            raise SupersetDisallowedClientFileTransferException(file_transfer_commands)

        if parsed_script.has_mutation() and not database.allow_dml:
            raise SupersetDMLNotAllowedException()

        if rls_enabled:
            for statement in parsed_script.statements:
                apply_rls(database, catalog, table_schemas(), statement)
            return parsed_script.format()

        return sql

    @staticmethod
    def _get_warning_rule(
        database: Database, check: QueryWarningCheck | None
    ) -> dict[str, Any]:
        """Validate applicable settings without blocking users outside the audience."""
        try:
            rule = json.loads(database.extra or "{}").get(
                "query_cost_warning", {"enabled": False}
            )
            rule = QueryWarningRuleSchema().load(rule)
            if not query_warning_applies_to_user(rule):
                return {"enabled": False}
            rule = validate_query_warning_rule(rule, check)
        except ValidationError as ex:
            raise SupersetErrorException(
                SupersetError(
                    message=__("The saved query cost warning rule is invalid."),
                    error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                    level=ErrorLevel.ERROR,
                    extra={"messages": ex.messages},
                ),
                status=400,
            ) from ex
        return rule

    def _create_warning_query(self, database: Database, rendered_sql: str) -> Query:
        """Build an unsaved query for a check outside the execution workflow."""
        from superset.sqllab.sqllab_execution_context import SqlJsonExecutionContext

        context = SqlJsonExecutionContext(
            {
                "database_id": self._database_id,
                "sql": self._sql,
                "catalog": self._catalog,
                "schema": self._schema,
                "queryLimit": self._query_limit,
                "templateParams": json.dumps(self._template_params),
            }
        )
        context.set_database(database)
        query = context.create_query()
        query.database = database
        if query in db.session:
            db.session.expunge(query)
        set_query_limit(query, rendered_sql, context.limit, database.db_engine_spec)
        return query

    @staticmethod
    def prepare_warning_sql(
        query: Query, rendered_sql: str
    ) -> tuple[str | None, str | None]:
        """Prepare the rendered SQL using the execution path."""
        spec = query.database.db_engine_spec
        script = prepare_sql_for_execution(query, rendered_sql)
        mutator = app.config["SQL_QUERY_MUTATOR"]
        if mutator and mutator is not config._default_sql_query_mutator:
            return None, __(
                "Warning checks are unavailable for custom SQL transformations."
            )
        if (
            len(script.statements) != 1
            or not script.statements[0].is_select()
            or script.statements[0].is_mutating()
        ):
            return None, __("Warning checks require a single read-only SELECT.")
        return script.format(comments=spec.allows_sql_comments), None

    def get_enabled_check(
        self, database: Database
    ) -> tuple[QueryWarningCheck, dict[str, Any]] | None:
        """Resolve eligibility without rendering a query or performing estimation."""
        check = database.db_engine_spec.get_query_warning_check()
        rule = self._get_warning_rule(database, check)
        if (
            check is None
            or not rule["enabled"]
            or not check.is_enabled(database)
            or not query_warning_applies_to_user(rule)
        ):
            return None
        return check, rule

    def _run_warning_check(self, database: Database, sql: str) -> QueryWarningResult:
        """Prepare the intended query and delegate assessment to its engine check."""
        enabled = self.get_enabled_check(database)
        if enabled is None:
            return {"action": "proceed"}
        query = self._create_warning_query(database, sql)
        prepared_sql, reason = self.prepare_warning_sql(query, sql)
        return self.assess_prepared_sql(query, prepared_sql, reason, enabled)

    def assess_prepared_sql(
        self,
        query: Query,
        prepared_sql: str | None,
        unavailable_reason: str | None,
        enabled: tuple[QueryWarningCheck, dict[str, Any]],
    ) -> QueryWarningResult:
        """Assess already prepared SQL without rendering or authorizing it again."""
        check, rule = enabled
        if prepared_sql is None:
            return {
                "action": "confirm",
                "reason": "unavailable",
                "message": unavailable_reason
                or __(
                    "The estimate is unavailable or cannot establish whether "
                    "usage is within the warning threshold."
                ),
            }
        timeout = app.config["SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT"]
        try:
            with utils.timeout(
                seconds=timeout,
                error_message=f"The assessment exceeded the {timeout} seconds timeout.",
            ):
                return check.assess(
                    query.database, query.catalog, self._schema, prepared_sql, rule
                )
        except SupersetTimeoutException:
            return {
                "action": "confirm",
                "reason": "unavailable",
                "message": __("The query cost estimate timed out."),
            }

    def run(
        self,
    ) -> list[dict[str, Any]] | QueryWarningResult:
        database, sql = self._load_database_and_render()
        if self._check_warning:
            return self._run_warning_check(database, sql)

        # Apply the same SQL security controls used by the execution path
        # (sql_lab.execute_sql_statements) so cost estimation cannot be used to
        # probe disallowed functions/tables, bypass the DML guard, or confirm
        # the existence of rows hidden by row-level security.
        sql = self._apply_sql_security(sql, database)

        timeout = app.config["SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT"]
        timeout_msg = f"The estimation exceeded the {timeout} seconds timeout."
        try:
            with utils.timeout(seconds=timeout, error_message=timeout_msg):
                cost = database.db_engine_spec.estimate_query_cost(
                    database,
                    self._catalog,
                    self._schema,
                    sql,
                    utils.QuerySource.SQL_LAB,
                )
        except SupersetTimeoutException as ex:
            logger.exception(ex)
            raise SupersetErrorException(
                SupersetError(
                    message=__(
                        "The query estimation was killed after %(sqllab_timeout)s "
                        "seconds. It might be too complex, or the database might be "
                        "under heavy load.",
                        sqllab_timeout=app.config["SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT"],
                    ),
                    error_type=SupersetErrorType.SQLLAB_TIMEOUT_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=500,
            ) from ex
        except json.JSONDecodeError as ex:
            logger.exception(ex)
            raise SupersetErrorException(
                SupersetError(
                    message=__(
                        "Unable to parse the cost estimate returned by the database."
                    ),
                    error_type=SupersetErrorType.GENERIC_BACKEND_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=500,
            ) from ex
        except OAuth2RedirectError:
            # user needs to authenticate with OAuth2 in order to run query
            raise
        except Exception as ex:
            logger.exception("Query cost estimation failed unexpectedly")
            raise SupersetGenericDBErrorException(
                utils.error_msg_from_exception(ex)
            ) from ex

        spec = database.db_engine_spec
        query_cost_formatters: dict[str, Any] = app.config[
            "QUERY_COST_FORMATTERS_BY_ENGINE"
        ]
        query_cost_formatter = query_cost_formatters.get(
            spec.engine, spec.query_cost_formatter
        )
        cost = query_cost_formatter(cost)
        return cost
