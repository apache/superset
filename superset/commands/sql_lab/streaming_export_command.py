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
"""Command for streaming CSV exports of SQL Lab query results."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator
from typing import Any, cast, NamedTuple

from flask import current_app as app
from flask_babel import gettext as __, lazy_gettext as _
from flask_babel.speaklater import LazyString
from jinja2.exceptions import TemplateError

from superset import db, is_feature_enabled
from superset.commands.sql_lab.export import SqlResultExportCommand
from superset.commands.streaming_export.base import BaseStreamingCSVExportCommand
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetSecurityException
from superset.models.sql_lab import Query
from superset.sql.parse import SQLScript
from superset.sqllab.limiting_factor import (
    get_export_row_limit,
    LimitingFactor,
)
from superset.sqllab.utils import is_export_sql_read_only, validate_export_sql
from superset.utils.rls import apply_rls, get_unqualified_table_schemas

logger = logging.getLogger(__name__)


class AuthoredLimit(NamedTuple):
    """The row limit the user wrote in their own SQL.

    ``known`` tells "they wrote none" apart from "their SQL cannot be read",
    which are not the same answer when the difference decides how many rows
    leave the warehouse.
    """

    known: bool
    value: int | None = None
    # Why it could not be read, so the refusal can suggest something that
    # might actually help.
    templated: bool = False


_UNREADABLE_LIMIT = AuthoredLimit(known=False)
_TEMPLATED_LIMIT = AuthoredLimit(known=False, templated=True)

# Jinja in the stored, unrendered ``Query.sql``.
_TEMPLATE_MARKERS = re.compile(r"{{|{%")

# Lazy on purpose: an eager constant is resolved at import time and frozen in
# whatever locale was active then (same convention as sqllab/query_render.py).
# Coerced with ``str()`` where it is used.
_CANNOT_REMOVE_CAP: LazyString = _(
    "A full export is not available for this query: its row limit cannot "
    "be removed. Re-run it with a higher limit, or export it without the "
    "full option."
)


class StreamingSqlResultExportCommand(BaseStreamingCSVExportCommand):
    """
    Command to execute a streaming CSV export of SQL Lab query results.

    This command handles SQL Lab-specific logic:
    - Query validation and access control
    - SQL parsing and limit extraction
    - LimitingFactor-based row limit adjustment
    """

    def __init__(
        self,
        client_id: str,
        chunk_size: int = 1000,
        *,
        progress_callback: Callable[[int, int], None] | None = None,
        raise_on_error: bool = False,
        cancellable: bool = False,
    ):
        """
        Initialize the SQL Lab streaming export command.

        Args:
            client_id: The SQL Lab query client ID
            chunk_size: Number of rows to fetch per database query (default: 1000)
            progress_callback: See ``BaseStreamingCSVExportCommand``
            raise_on_error: See ``BaseStreamingCSVExportCommand``
            cancellable: See ``BaseStreamingCSVExportCommand``
        """
        super().__init__(
            chunk_size,
            progress_callback=progress_callback,
            raise_on_error=raise_on_error,
            cancellable=cancellable,
        )
        self._client_id = client_id
        self._query: Query | None = None

    def _load_query(self) -> Query:
        """Load the query and check that the caller can read its results."""
        query = (
            db.session.query(Query).filter_by(client_id=self._client_id).one_or_none()
        )
        if query is None:
            raise SupersetErrorException(
                SupersetError(
                    message=__(
                        "The query associated with these results could not be found. "
                        "You need to re-run the original query."
                    ),
                    error_type=SupersetErrorType.RESULTS_BACKEND_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=404,
            )

        try:
            query.raise_for_results_access()
        except SupersetSecurityException as ex:
            raise SupersetErrorException(
                SupersetError(
                    message=__("Cannot access the query"),
                    error_type=SupersetErrorType.QUERY_SECURITY_ACCESS_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=403,
            ) from ex
        except TemplateError as ex:
            raise SupersetErrorException(
                SupersetError(
                    message=str(ex),
                    error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=400,
            ) from ex
        return query

    def validate(self) -> None:
        """Validate permissions and query existence."""
        self._load_query()

    def _query_for_export(self) -> Query:
        """Return the query this export reads, loading it on first use.

        ``run()`` loads the query once, so the base exporter's hooks, which
        take no arguments, read the same object without loading or
        authorizing it again.
        """
        if self._query is None:
            self._query = self._load_query()
        return self._query

    def run(self) -> Callable[[], Iterator[str]]:
        """Stream reads, but buffer stored rows for scripts unsafe to rerun."""
        query = self._query_for_export()
        sql = query.select_sql or query.executed_sql
        if not is_export_sql_read_only(sql, query.database.db_engine_spec.engine):
            result = SqlResultExportCommand(self._client_id).run()
            encoding = app.config["CSV_EXPORT"].get("encoding", "utf-8")
            data = cast(bytes, result["data"]).decode(encoding)
            return lambda: iter([data])
        return super().run()

    def _get_sql_and_database(self) -> tuple[str, Any, str | None, str | None]:
        """
        Get the SQL query, database, catalog, and schema for SQL Lab export.

        Returns:
            Tuple of (sql_query, database_object, catalog, schema)
        """
        query = self._query_for_export()

        select_sql = query.select_sql
        executed_sql = query.executed_sql
        database = query.database

        # Get the SQL query
        sql = select_sql or executed_sql
        validate_export_sql(sql, database.db_engine_spec.engine)

        return sql, database, query.catalog, query.schema

    def _get_row_limit(self) -> int | None:
        """
        Get the row limit for SQL Lab export.

        Handles SQL Lab's complex limit logic based on limiting_factor.

        Returns:
            Adjusted row limit or None for unlimited
        """
        query = self._query_for_export()

        select_sql = query.select_sql
        executed_sql = query.executed_sql
        limiting_factor = query.limiting_factor
        database = query.database

        # Get limit from SQL
        if select_sql:
            limit = None
        else:
            sql = executed_sql
            script = SQLScript(sql, database.db_engine_spec.engine)
            # when a query has multiple statements only the last one returns data
            limit = script.statements[-1].get_limit_value()

        return get_export_row_limit(limit, query.limit, limiting_factor)


class FullStreamingSqlResultExportCommand(StreamingSqlResultExportCommand):
    """
    Command to stream a SQL Lab query result with no Superset row cap.

    SQL Lab bakes its cap into the SQL it runs: ``apply_limit()`` writes
    ``min(dropdown limit, SQL_MAX_ROW)`` (plus the one extra row that detects
    truncation) into the statement before execution, and that text is what
    ``Query.executed_sql`` holds -- or, for a CTAS query, what
    ``Query.select_sql`` reads back out of the created table. A full export
    therefore works from the stored SQL rather than re-rendering the user's
    ``Query.sql``: the original ``template_params`` are not persisted on the
    query record, so a re-render could not reproduce the SQL that actually ran
    -- which is also the SQL ``raise_for_access`` authorizes (see
    ``Query.raise_for_access``).

    A limit the *user* wrote in their own SQL is part of their query and is
    kept; only Superset's cap is removed. ``limiting_factor`` records which of
    the two was binding when the query ran.
    """

    # Sentinel for "``_resolved`` has not run yet", distinct from the ``None``
    # SQL it holds when the stored statement carries no cap to remove.
    _UNRESOLVED = object()
    _resolved: Any = _UNRESOLVED

    def run(self) -> Callable[[], Iterator[str]]:
        """Stream the rows, never the stored ones.

        The parent hands back ``SqlResultExportCommand``'s buffered results
        for a script unsafe to rerun. Those rows carry the cap this export
        exists to remove, and taking that path skips
        ``_get_sql_and_database`` -- so the multi-statement and
        ``validate_export_sql`` refusals never run and the file is silently
        truncated, while the same query as xlsx (which goes through
        ``run_rows``) is refused with a 400. Go straight to the streaming
        implementation and let those refusals decide.
        """
        return BaseStreamingCSVExportCommand.run(self)

    def _uncapped(self) -> tuple[str | None, int | None]:
        """``(SQL to run, rows to stop at)`` with Superset's cap removed.

        The SQL is ``None`` when the stored statement needs no rewriting, and
        the row count is ``None`` when nothing should bound the export.

        Resolved once: ``run()`` asks for both the SQL and the row limit, and
        each call would otherwise reparse the stored SQL (and re-raise).

        :raises SupersetErrorException: when the cap cannot be removed, so the
            export fails with an explanation instead of quietly re-applying it
        """
        assert self._query is not None
        if self._resolved is self._UNRESOLVED:
            self._resolved = self._resolve_uncapped()
        return cast("tuple[str | None, int | None]", self._resolved)

    def _resolve_uncapped(self) -> tuple[str | None, int | None]:
        assert self._query is not None
        engine = self._query.database.db_engine_spec.engine

        if self._query.select_sql:
            # A CTAS query reads its results back out of the created table,
            # but ``select_star`` builds that SELECT with ``limit=query.limit``
            # (see superset.sql_lab), so it carries the cap too.
            return self._without_cap(SQLScript(self._query.select_sql, engine))

        script = SQLScript(self._query.executed_sql, engine)
        # ``executed_sql`` holds only the block that last ran, so a script the
        # engine executed statement by statement looks like a single statement
        # here. Counting what the user actually submitted is what catches it:
        # running the row-returning statement on its own would drop whatever
        # the earlier ones set up (a ``SET search_path``, a temp table).
        if len(script.statements) > 1 or self._authored_statement_count() > 1:
            raise self._refuse(
                __(
                    "A full export is not available for a query with multiple "
                    "statements. Run the statement whose results you want to "
                    "export on its own, then export it."
                )
            )
        return self._without_cap(script)

    def _without_cap(self, script: SQLScript) -> tuple[str | None, int | None]:
        """Take Superset's cap off ``script``'s last statement.

        A limit the user wrote themselves is put back. Where the dialect will
        not carry it (``set_limit_value`` is a no-op for ``FETCH_MANY``
        engines), it is returned as a post-fetch bound instead, so their limit
        holds either way rather than the export silently running unbounded.
        """
        assert self._query is not None
        database = self._query.database
        statement = script.statements[-1]

        if statement.get_limit_value() is None:
            return None, None
        if self._query.limiting_factor in {
            LimitingFactor.QUERY,
            LimitingFactor.QUERY_AND_DROPDOWN,
        }:
            # The user's own ``LIMIT`` was the binding one, so the stored cap
            # is theirs (give or take the extra truncation row) and a full
            # export returns the same rows as a normal one.
            return None, None

        authored = self._authored_limit()
        if not authored.known:
            # Superset's cap either replaced a larger ``LIMIT`` of theirs or
            # there was none, and the stored text cannot say which. Removing
            # it on a guess could return far more than they asked for.
            if authored.templated:
                # Re-running with a higher limit cannot help: the template is
                # what the parser cannot see past.
                raise self._refuse(
                    __(
                        "A full export is not available for this query: its "
                        "SQL is templated, so the row limit it ends up with "
                        "cannot be read. Write the query without Jinja, or "
                        "export it without the full option."
                    )
                )
            raise self._refuse(
                __(
                    "A full export is not available for this query: its own "
                    "row limit cannot be read. Re-run it with a higher limit, "
                    "or export it without the full option."
                )
            )

        try:
            statement.remove_limit_value()
        except NotImplementedError as ex:
            # Dialects with no removal of their own, e.g. Kusto KQL, where a
            # trailing ``| take n`` cannot be told from one the user wrote.
            raise self._refuse(str(_CANNOT_REMOVE_CAP)) from ex
        if (remaining := statement.get_limit_value()) is not None:
            # A cap this parser will not remove: a PERCENT/WITH TIES clause
            # or the Oracle ``ROWNUM`` filter used on releases without
            # ``FETCH FIRST``. Exporting anyway would silently truncate at
            # ``remaining`` rows. (A ClickHouse ``LIMIT ... BY`` never reaches
            # here: it bounds each group rather than the result, so
            # ``get_limit_value`` reports none and it is kept as written.)
            logger.warning(
                "Cannot remove the row cap of query %s (limit still %s)",
                self._query.client_id,
                remaining,
            )
            raise self._refuse(str(_CANNOT_REMOVE_CAP))

        if (user_limit := authored.value) is None:
            return statement.format(), None

        # Superset's cap *replaced* a larger ``LIMIT`` of the user's own (the
        # other way ``limiting_factor`` lands on DROPDOWN). Put theirs back.
        statement.set_limit_value(
            user_limit, database.db_engine_spec.get_limit_method(database)
        )
        if statement.get_limit_value() == user_limit:
            return statement.format(), None
        # The dialect would not take it; bound the fetch instead.
        return statement.format(), user_limit

    def _refuse(self, message: str) -> SupersetErrorException:
        return SupersetErrorException(
            SupersetError(
                message=message,
                error_type=SupersetErrorType.GENERIC_COMMAND_ERROR,
                level=ErrorLevel.ERROR,
            ),
            status=400,
        )

    def _authored_statement_count(self) -> int:
        """How many statements the user submitted, as far as can be read.

        ``Query.sql`` is unrendered, so Jinja can defeat the parse; an
        unreadable script counts as one statement, leaving the stored SQL's
        own count as the check.
        """
        assert self._query is not None
        try:
            return len(
                SQLScript(
                    self._query.sql, self._query.database.db_engine_spec.engine
                ).statements
            )
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not count the statements of query %s",
                self._query.client_id,
                exc_info=True,
            )
            return 1

    def _authored_limit(self) -> AuthoredLimit:
        """The ``LIMIT`` the user wrote in their own SQL.

        Read from the unrendered ``Query.sql``, the only copy of their text:
        Superset's cap overwrote the one in the stored SQL. Returns
        ``_UNREADABLE_LIMIT`` when that text cannot be parsed -- Jinja can make it
        unreadable, and "no limit" and "a limit we cannot see" are not the same
        answer when the difference is how many rows leave the warehouse.
        """
        assert self._query is not None
        authored = self._query.sql or ""
        try:
            limit = self._query.database.db_engine_spec.get_limit_from_sql(authored)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not read the authored row limit of query %s",
                self._query.client_id,
                exc_info=True,
            )
            return _UNREADABLE_LIMIT
        if limit is None and _TEMPLATE_MARKERS.search(authored):
            # A template can hide a ``LIMIT``, or produce one, and the parser
            # reports no limit either way rather than failing. "No limit" is
            # not a safe reading of that when it decides how many rows leave
            # the warehouse.
            return _TEMPLATED_LIMIT
        if limit is None and self._bounds_rows(authored):
            # They bounded their rows in a way that is not a fixed count --
            # ``FETCH FIRST 10 PERCENT``, ``WITH TIES``, ``LIMIT 10 * 500``.
            # The parser reports that as no limit, and acting on it would take
            # Superset's cap off and run their query unbounded, against the
            # documented promise that a limit they wrote is kept.
            return _UNREADABLE_LIMIT
        return AuthoredLimit(known=True, value=limit)

    def _bounds_rows(self, authored: str) -> bool:
        """Whether the user's own SQL bounds its rows at all.

        Unreadable text counts as bounded: the cost of being wrong here is
        refusing an export that could have run, against running one that
        returns far more than they asked for.
        """
        assert self._query is not None
        try:
            script = SQLScript(authored, self._query.database.db_engine_spec.engine)
        except Exception:  # pylint: disable=broad-except
            logger.warning(
                "Could not parse the authored SQL of query %s",
                self._query.client_id,
                exc_info=True,
            )
            return True
        return bool(script.statements) and script.statements[-1].bounds_rows()

    def _get_sql_and_database(self) -> tuple[str, Any, str | None, str | None]:
        sql, database, catalog, schema = super()._get_sql_and_database()
        uncapped_sql, _post_fetch_limit = self._uncapped()
        sql = self._with_current_rls(uncapped_sql or sql, database, catalog)
        return sql, database, catalog, schema

    def _with_current_rls(self, sql: str, database: Any, catalog: str | None) -> str:
        """Re-apply today's row-level security to the SQL about to be exported.

        SQL Lab writes a user's RLS predicates *into* the SQL before running it
        (``apply_rls`` in ``superset.sql_lab``), and that edited text is what
        ``executed_sql`` stores. Re-running it later would therefore reproduce
        the rules that were in force when the query ran, not the ones in force
        now -- and an uncapped export makes that window matter far more than
        the capped one does.

        The stored predicates stay where they are, because nothing marks which
        ``WHERE`` clauses were injected. The current ones are added alongside,
        so the two ``AND`` together: the export can only ever return *less*
        than today's rules allow, never more. Where a rule was relaxed since
        the query ran, the old, narrower predicate still bounds the file; the
        remedy there is to re-run the query.
        """
        if not is_feature_enabled("RLS_IN_SQLLAB"):
            return sql
        assert self._query is not None
        script = SQLScript(sql, database.db_engine_spec.engine)
        # Resolved the way SQL Lab resolves it when it applies RLS in the first
        # place (``resolve_query_default_schema`` in ``superset.sql_lab``), not
        # from ``Query.schema``: an engine without dynamic schemas reads
        # unqualified tables from the schema in its URI, or the connection's
        # default, whatever the editor had selected. Going by ``Query.schema``
        # would file the current rules under a schema the statement never reads
        # from, leaving unqualified tables governed by the stored predicates
        # alone.
        #
        # ``rendered=True`` with the SQL about to run, not the query's Jinja
        # source: the original template params are not persisted, so rendering
        # it again would fail to parse a templated query and fail the export.
        effective_schema = database.resolve_query_default_schema(
            sql,
            self._query.schema,
            self._query.catalog,
            rendered=True,
        )
        table_schemas = get_unqualified_table_schemas(
            database, catalog, effective_schema, script.statements
        )
        applied = False
        for statement in script.statements:
            applied |= apply_rls(database, catalog, table_schemas, statement)
        if not applied:
            return sql
        logger.info(
            "Re-applied row-level security to the export of query %s",
            self._query.client_id,
        )
        return script.format()

    def _get_row_limit(self) -> int | None:
        """The row count to stop fetching at.

        ``None`` once the cap is out of the SQL and nothing of the user's
        replaces it: the point of the export is that nothing bounds it.
        """
        uncapped_sql, post_fetch_limit = self._uncapped()
        if uncapped_sql is not None:
            return post_fetch_limit
        return super()._get_row_limit()
