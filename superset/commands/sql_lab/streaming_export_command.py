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

from collections.abc import Callable, Iterator
from typing import Any, cast

from flask import current_app as app
from flask_babel import gettext as __
from jinja2.exceptions import TemplateError

from superset import db
from superset.commands.sql_lab.export import SqlResultExportCommand
from superset.commands.streaming_export.base import BaseStreamingCSVExportCommand
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetSecurityException
from superset.models.sql_lab import Query
from superset.sql.parse import SQLScript
from superset.sqllab.limiting_factor import get_export_row_limit
from superset.sqllab.utils import is_export_sql_read_only, validate_export_sql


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
    ):
        """
        Initialize the SQL Lab streaming export command.

        Args:
            client_id: The SQL Lab query client ID
            chunk_size: Number of rows to fetch per database query (default: 1000)
        """
        super().__init__(chunk_size)
        self._client_id = client_id
        self._query: Query | None = None

    def validate(self) -> None:
        """Validate permissions and query existence."""
        self._load_query()

    def _load_query(self) -> Query:
        """
        Return the query for ``self._client_id`` after an access check.

        ``validate()`` calls this for its raising side effect only and stashes
        nothing; ``run()`` calls it directly so it does not depend on
        ``validate()`` having run first.
        """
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

    def run(self) -> Callable[[], Iterator[str]]:
        """Stream reads, but buffer stored rows for scripts unsafe to rerun."""
        # Load the query here rather than relying on a prior ``validate()``.
        # The base class reads it back through ``_get_sql_and_database()`` and
        # ``_get_row_limit()`` while the request's DB session is still open, so
        # it is kept on ``self`` for the duration of this call only.
        query = self._load_query()
        self._query = query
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
        assert self._query is not None

        select_sql = self._query.select_sql
        executed_sql = self._query.executed_sql
        database = self._query.database

        # Get the SQL query
        sql = select_sql or executed_sql
        validate_export_sql(sql, database.db_engine_spec.engine)

        return sql, database, self._query.catalog, self._query.schema

    def _get_row_limit(self) -> int | None:
        """
        Get the row limit for SQL Lab export.

        Handles SQL Lab's complex limit logic based on limiting_factor.

        Returns:
            Adjusted row limit or None for unlimited
        """
        assert self._query is not None

        select_sql = self._query.select_sql
        executed_sql = self._query.executed_sql
        limiting_factor = self._query.limiting_factor
        database = self._query.database

        # Get limit from SQL
        if select_sql:
            limit = None
        else:
            sql = executed_sql
            script = SQLScript(sql, database.db_engine_spec.engine)
            # when a query has multiple statements only the last one returns data
            limit = script.statements[-1].get_limit_value()

        return get_export_row_limit(limit, self._query.limit, limiting_factor)
