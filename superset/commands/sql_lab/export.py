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
from typing import Any, cast, TypedDict

import pandas as pd
from flask import current_app as app
from flask_babel import gettext as __
from jinja2.exceptions import TemplateError

from superset import db, results_backend, results_backend_use_msgpack
from superset.commands.base import BaseCommand
from superset.db_engine_specs.exceptions import SupersetDBAPIProgrammingError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetErrorException, SupersetSecurityException
from superset.models.sql_lab import Query
from superset.sql.parse import SQLScript
from superset.sqllab.limiting_factor import get_export_row_limit, LimitingFactor
from superset.sqllab.utils import is_export_sql_read_only, validate_export_sql
from superset.utils import core as utils, csv
from superset.utils.fetch_memory_cap import fetch_memory_cap_disabled
from superset.views.utils import _deserialize_results_payload

logger = logging.getLogger(__name__)


class SqlExportResult(TypedDict):
    query: Query
    count: int
    data: list[Any]


class SqlResultExportCommand(BaseCommand):
    _client_id: str

    def __init__(
        self,
        client_id: str,
    ) -> None:
        self._client_id = client_id

    def validate(self) -> None:
        self._load_query()

    def _load_query(self) -> Query:
        """
        Return the query for ``self._client_id`` after an access check.

        Nothing is stashed on the command, so ``run()`` does not depend on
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

    def _should_rerun_memory_truncated_result(self, query: Query) -> bool:
        """
        Whether to rerun the query instead of exporting its stored rows.

        A result cut short by an engine fetch memory cap is incomplete, so the
        export reruns it without the cap when safe. Scripts with mutations,
        opaque control-flow bodies on any engine, and BigQuery statements that
        cannot be fully parsed export only stored rows.
        """
        if query.limiting_factor != LimitingFactor.MEMORY:
            return False
        sql = query.select_sql or query.executed_sql
        return is_export_sql_read_only(sql, query.database.db_engine_spec.engine)

    def run(
        self,
    ) -> SqlExportResult:
        query = self._load_query()
        blob = None
        if (
            results_backend
            and query.results_key
            and not self._should_rerun_memory_truncated_result(query)
        ):
            logger.info("Fetching CSV from results backend [%s]", query.results_key)
            blob = results_backend.get(query.results_key)
        if blob:
            logger.info("Decompressing")
            payload = utils.zlib_decompress(
                blob, decode=not results_backend_use_msgpack
            )
            obj = _deserialize_results_payload(
                payload, query, cast(bool, results_backend_use_msgpack)
            )

            df = pd.DataFrame(
                data=obj["data"],
                dtype=object,
                columns=[c["name"] for c in obj["columns"]],
            )

            logger.info("Using pandas to convert to CSV")
        else:
            sql = query.select_sql or query.executed_sql
            validate_export_sql(sql, query.database.db_engine_spec.engine)
            logger.info("Running a query to turn into CSV")
            if query.select_sql:
                sql = query.select_sql
                limit = None
            else:
                sql = query.executed_sql
                script = SQLScript(sql, query.database.db_engine_spec.engine)
                # when a query has multiple statements only the last one returns data
                limit = script.statements[-1].get_limit_value()
            limit = get_export_row_limit(limit, query.limit, query.limiting_factor)
            # A download is not rendered, so skip engine memory caps.
            try:
                with fetch_memory_cap_disabled():
                    df = query.database.get_df(
                        sql,
                        query.catalog,
                        query.schema,
                    )[:limit]
            except SupersetDBAPIProgrammingError as ex:
                # A rejected query is a user error; connection and operational
                # failures keep their server-side status.
                db_engine_spec = query.database.db_engine_spec
                errors = db_engine_spec.extract_errors(
                    ex, database_name=query.database.database_name
                )
                raise SupersetErrorException(errors[0], status=400) from ex

        # Manual encoding using the specified encoding (default to utf-8 if not set)
        csv_string = csv.df_to_escaped_csv(df, index=False, **app.config["CSV_EXPORT"])
        csv_data = csv_string.encode(app.config["CSV_EXPORT"].get("encoding", "utf-8"))

        return {
            "query": query,
            "count": len(df.index),
            "data": csv_data,
        }
