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
# pylint: disable=too-few-public-methods, too-many-arguments
from __future__ import annotations

import dataclasses
import logging
from typing import Any, cast, Optional, TYPE_CHECKING

from flask_babel import gettext as __
from jinja2 import TemplateError
from sqlalchemy.exc import SQLAlchemyError

from superset import db
from superset.commands.base import BaseCommand
from superset.common.db_query_status import QueryStatus
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetErrorException,
    SupersetErrorsException,
    SupersetGenericErrorException,
    SupersetParseError,
    SupersetSecurityException,
)
from superset.models.core import Database
from superset.models.sql_lab import Query
from superset.sql.execution.utils import commit_query_unless_stopped
from superset.sql.parse import SQLScript
from superset.sqllab.command_status import SqlJsonExecutionStatus
from superset.sqllab.exceptions import (
    QueryIsForbiddenToAccessException,
    SqlLabException,
)
from superset.sqllab.execution_context_convertor import ExecutionContextConvertor
from superset.sqllab.limiting_factor import LimitingFactor
from superset.sqllab.utils import scan_partition_macros
from superset.utils import json
from superset.utils.decorators import transaction

if TYPE_CHECKING:
    from superset.daos.database import DatabaseDAO
    from superset.daos.query import QueryDAO
    from superset.sqllab.sql_json_executer import SqlJsonExecutor
    from superset.sqllab.sqllab_execution_context import SqlJsonExecutionContext


logger = logging.getLogger(__name__)

CommandResult = dict[str, Any]


class ExecuteSqlCommand(BaseCommand):
    _execution_context: SqlJsonExecutionContext
    _query_dao: QueryDAO
    _database_dao: DatabaseDAO
    _access_validator: CanAccessQueryValidator
    _sql_query_render: SqlQueryRender
    _sql_json_executor: SqlJsonExecutor
    _execution_context_convertor: ExecutionContextConvertor
    _sqllab_ctas_no_limit: bool
    _log_params: dict[str, Any] | None = None

    def __init__(
        self,
        execution_context: SqlJsonExecutionContext,
        query_dao: QueryDAO,
        database_dao: DatabaseDAO,
        access_validator: CanAccessQueryValidator,
        sql_query_render: SqlQueryRender,
        sql_json_executor: SqlJsonExecutor,
        execution_context_convertor: ExecutionContextConvertor,
        sqllab_ctas_no_limit_flag: bool,
        log_params: dict[str, Any] | None = None,
    ) -> None:
        self._execution_context = execution_context
        self._query_dao = query_dao
        self._database_dao = database_dao
        self._access_validator = access_validator
        self._sql_query_render = sql_query_render
        self._sql_json_executor = sql_json_executor
        self._execution_context_convertor = execution_context_convertor
        self._sqllab_ctas_no_limit = sqllab_ctas_no_limit_flag
        self._log_params = log_params

    def validate(self) -> None:
        pass

    @transaction()
    def run(
        self,
    ) -> CommandResult:
        """Runs arbitrary sql and returns data as json"""
        try:
            query = self._try_get_existing_query()
            if self.is_query_handled(query):
                self._execution_context.set_query(query)  # type: ignore
                status = SqlJsonExecutionStatus.QUERY_ALREADY_CREATED
            else:
                status = self._run_sql_json_exec_from_scratch()

            self._execution_context_convertor.set_payload(
                self._execution_context, status
            )

            # save columns into metadata_json
            self._query_dao.save_metadata(
                self._execution_context.query, self._execution_context_convertor.payload
            )

            return {
                "status": status,
                "payload": self._execution_context_convertor.serialize_payload(),
            }
        except (SupersetErrorException, SupersetErrorsException):
            # to make sure we raising the original
            # SupersetErrorsException || SupersetErrorsException
            raise
        except QueryIsForbiddenToAccessException as ex:
            # A security denial is raised as it is, so the API answers it with
            # 403; any other failure of the access check stays a 500.
            if isinstance(ex.exception, SupersetSecurityException):
                raise
            raise SqlLabException(self._execution_context, exception=ex) from ex
        except SqlLabException:
            # Already a SQL Lab error (such as a template that fails to
            # render), so it keeps its own status and payload.
            raise
        except SQLAlchemyError as ex:
            # DBAPI-level failures (auth/connectivity/suspended warehouse, bad
            # database name, etc.) are caused by the target database or its
            # credentials, not a Superset bug, so they're a 4xx, not a 500.
            raise SqlLabException(
                self._execution_context,
                SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                exception=ex,
                status=400,
            ) from ex
        except Exception as ex:
            raise SqlLabException(self._execution_context, exception=ex) from ex

    def _try_get_existing_query(self) -> Query | None:
        return self._query_dao.find_one_or_none(
            client_id=self._execution_context.client_id,
            user_id=self._execution_context.user_id,
            sql_editor_id=self._execution_context.sql_editor_id,
        )

    @classmethod
    def is_query_handled(cls, query: Query | None) -> bool:
        return query is not None and query.status in [
            QueryStatus.RUNNING,
            QueryStatus.PENDING,
            QueryStatus.TIMED_OUT,
        ]

    def _run_sql_json_exec_from_scratch(self) -> SqlJsonExecutionStatus:
        self._execution_context.set_database(self._get_the_query_db())
        query = self._execution_context.create_query()
        self._save_new_query(query)
        try:
            logger.info("Triggering query_id: %i", query.id)

            # Partition macros (e.g. ``latest_partition``) query the table they
            # name while the template renders, so those tables are checked
            # before rendering. The template is then rendered once, and that
            # rendered text is what is checked and executed, so the checked
            # text and the executed text are the same string even when a
            # template renders differently from one call to the next.
            self._validate_partition_macro_access(query)
            self._execution_context.set_query(query)
            rendered_query = self._sql_query_render.render(self._execution_context)
            self._validate_rendered_access(query, rendered_query)
            self._validate_query_has_statements(rendered_query)
            self._set_query_limit_if_required(rendered_query)
            self._query_dao.update(
                query, {"limit": self._execution_context.query.limit}
            )
            # Commit now, before dispatch. The async executor below hands off to
            # a Celery worker that re-fetches this query on its own connection
            # (`get_query` in superset/sql_lab.py); under READ COMMITTED that
            # worker only sees the limit recomputed just above once it is
            # committed. `@transaction()` on `run()` only commits after this
            # whole method returns, which is too late: `.delay()` can hand the
            # task to an already-idle worker before that commit lands, so the
            # worker reads back the row's limit as it was at creation time (the
            # raw dropdown value from `create_query()`) instead of the smaller
            # value just computed from the query's own SQL LIMIT. Same race and
            # fix as apache/superset#40070.
            db.session.commit()  # pylint: disable=consider-using-transaction
        except Exception as ex:
            # Nothing has been dispatched yet, so whatever is pending in the
            # session (the recomputed limit, anything the access checks or the
            # render left behind) belongs to a query that will not run and is
            # discarded before the failure is recorded.
            self._save_failed_status(query, ex, discard_pending=True)
            raise
        try:
            return self._sql_json_executor.execute(
                self._execution_context, rendered_query, self._log_params
            )
        except Exception as ex:
            # The session was committed just before the dispatch, so anything
            # pending now is the executor's own record of the failure (the
            # asynchronous executor sets the status, the message and the
            # errors on the query without committing them) and is kept.
            self._save_failed_status(query, ex, discard_pending=False)
            raise

    def _save_failed_status(
        self, query: Query, ex: Exception, discard_pending: bool
    ) -> None:
        """
        Commit the ``FAILED`` status of a query that could not be run, with the
        error that failed it.

        The exception that follows makes ``@transaction()`` on ``run()`` roll
        the session back, so a status that is only set on the query is lost
        and the saved row stays ``pending``. It is committed here instead.

        An outcome that is already saved is left as it is: the executor can
        commit its own (``FAILED``, ``TIMED_OUT``), and another session can
        commit a stop or a result at any time. The write is conditional on the
        saved row for that reason, since a status read beforehand can be out of
        date. When it is declined, the saved row is reloaded and whatever was
        set on the query is dropped.

        While SQL Lab polls for updates, the errors on the saved row replace the
        ones the request was answered with, so they are saved too, unless the
        executor already set its own.

        :param query: The SQL Lab query
        :param ex: The exception that failed the query
        :param discard_pending: Whether to roll back what is pending in the
            session first, so that only the failure is committed
        """
        try:
            if discard_pending:
                db.session.rollback()  # pylint: disable=consider-using-transaction
            # Nothing may be flushed before the conditional write below.
            with db.session.no_autoflush:
                if not query.error_message:
                    errors = self._get_error_payload(ex)
                    query.error_message = "\n".join(
                        error["message"] for error in errors
                    )
                    query.set_extra_json_key("errors", errors)
                query.status = QueryStatus.FAILED
                commit_query_unless_stopped(query, keep_ended=True)
        except Exception:  # pylint: disable=broad-except
            # The caller re-raises the error that failed the query, which must
            # not be replaced by a failure to record it.
            # (The query's id is left out: reading it can query the database.)
            logger.exception("The failed status of a query was not saved")
            db.session.rollback()  # pylint: disable=consider-using-transaction

    def _get_error_payload(self, ex: Exception) -> list[dict[str, Any]]:
        """
        The errors the API answers with for an exception raised by ``run``.

        :param ex: The exception, before ``run`` wraps it
        :returns: The errors, with plain JSON values
        """
        if isinstance(ex, SupersetErrorsException):
            errors = [dataclasses.asdict(error) for error in ex.errors]
        elif isinstance(ex, SupersetErrorException):
            errors = [dataclasses.asdict(ex.error)]
        elif isinstance(ex, SqlLabException):
            errors = [ex.to_dict()]
        else:
            errors = [SqlLabException(self._execution_context, exception=ex).to_dict()]
        # Messages can be lazy translations, which are resolved here.
        return json.loads(
            json.dumps(errors, default=json.pessimistic_json_iso_dttm_ser)
        )

    def _get_the_query_db(self) -> Database:
        mydb: Any = self._database_dao.find_by_id(self._execution_context.database_id)
        self._validate_query_db(mydb)
        return mydb

    @classmethod
    def _validate_query_db(cls, database: Database | None) -> None:
        if not database:
            raise SupersetGenericErrorException(
                __(
                    "The database referenced in this query was not found. Please "
                    "contact an administrator for further assistance or try again."
                )
            )

    def _save_new_query(self, query: Query) -> None:
        """
        Saves the new SQL Lab query.

        Committing within a transaction violates the "unit of work" construct, but is
        necessary for async querying. The Celery task is defined within the confines
        of another command and needs to read a previously committed state given the
        `READ COMMITTED` isolation level.

        To mitigate said issue, ideally there would be a command to prepare said query
        and another to execute it, either in a sync or async manner.

        :param query: The SQL Lab query
        """
        try:
            self._query_dao.create(query)
        except SQLAlchemyError as ex:
            raise SqlLabException(
                self._execution_context,
                SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
                "The query record was not created as expected",
                ex,
                "Please contact an administrator for further assistance or try again.",
            ) from ex

        db.session.commit()  # pylint: disable=consider-using-transaction

    def _validate_partition_macro_access(self, query: Query) -> None:
        """
        Check the tables named in partition macros, without rendering.

        Partition macros query the table they name while the template renders,
        so those tables are checked before rendering runs them. An empty
        ``rendered_sql`` checks only those tables; the full rendered text is
        checked by ``_validate_rendered_access`` once it exists. The render
        then refuses a partition macro call on any table not checked here.
        """
        database = cast(Database, self._execution_context.database)
        allowed_partition_tables, unresolvable = scan_partition_macros(
            query.sql, database
        )
        self._execution_context.allowed_partition_tables = allowed_partition_tables
        if not (allowed_partition_tables or unresolvable):
            return
        try:
            self._access_validator.validate(
                query, self._execution_context.template_params, rendered_sql=""
            )
        except (TemplateError, RecursionError) as ex:
            # The check reads the template as the scan above does, and could
            # not parse it either (a syntax error, or nesting too deep for the
            # parser). The check did not pass, so the query stops here, before
            # anything renders, with the 400 the render gives such a template.
            # pylint: disable=import-outside-toplevel
            from superset.jinja_context import template_nested_too_deeply_message
            from superset.sqllab.query_render import template_exception

            raise template_exception(
                self._execution_context,
                reason_message=template_nested_too_deeply_message(ex)
                if isinstance(ex, RecursionError)
                else None,
            ) from ex
        except Exception as ex:
            raise QueryIsForbiddenToAccessException(self._execution_context, ex) from ex

    def _validate_rendered_access(self, query: Query, rendered_query: str) -> None:
        """
        Authorize the exact SQL that is about to execute.

        The already-rendered text is handed to the access check as
        ``rendered_sql``, so it is checked as-is with no further Jinja render,
        even when it is empty.
        """
        try:
            self._access_validator.validate(
                query,
                self._execution_context.template_params,
                rendered_sql=rendered_query,
            )
        except Exception as ex:
            raise QueryIsForbiddenToAccessException(self._execution_context, ex) from ex

    def _validate_query_has_statements(self, rendered_query: str) -> None:
        """
        Reject a rendered query that contains no executable statements
        (an empty editor, whitespace only, comments only, or a bare
        semicolon) with a typed client error, instead of letting it
        crash deeper in the execution machinery.
        """
        db_engine_spec = self._execution_context.database.db_engine_spec  # type: ignore
        try:
            statements = SQLScript(
                rendered_query, engine=db_engine_spec.engine
            ).statements
        except SupersetParseError:
            # Unparseable SQL is left for the execution path, which
            # reports the parse error as it does today.
            return
        if not statements:
            raise SupersetErrorException(
                SupersetError(
                    message=__(
                        "The query contains no executable statements. "
                        "Please write a query and try again."
                    ),
                    error_type=SupersetErrorType.INVALID_SQL_ERROR,
                    level=ErrorLevel.ERROR,
                ),
                status=400,
            )

    def _set_query_limit_if_required(
        self,
        rendered_query: str,
    ) -> None:
        if self._is_required_to_set_limit():
            self._set_query_limit(rendered_query)

    def _is_required_to_set_limit(self) -> bool:
        return not (
            self._sqllab_ctas_no_limit and self._execution_context.select_as_cta
        )

    def _set_query_limit(self, rendered_query: str) -> None:
        db_engine_spec = self._execution_context.database.db_engine_spec  # type: ignore
        limits = [
            db_engine_spec.get_limit_from_sql(rendered_query),
            self._execution_context.limit,
        ]
        if limits[0] is None or limits[0] > limits[1]:  # type: ignore
            self._execution_context.query.limiting_factor = LimitingFactor.DROPDOWN
        elif limits[1] > limits[0]:  # type: ignore
            self._execution_context.query.limiting_factor = LimitingFactor.QUERY
        else:  # limits[0] == limits[1]
            self._execution_context.query.limiting_factor = (
                LimitingFactor.QUERY_AND_DROPDOWN
            )
        self._execution_context.query.limit = min(
            lim for lim in limits if lim is not None
        )


class CanAccessQueryValidator:
    def validate(
        self,
        query: Query,
        template_params: Optional[dict[str, Any]] = None,
        rendered_sql: Optional[str] = None,
    ) -> None:
        raise NotImplementedError()


class SqlQueryRender:
    def render(self, execution_context: SqlJsonExecutionContext) -> str:
        raise NotImplementedError()
