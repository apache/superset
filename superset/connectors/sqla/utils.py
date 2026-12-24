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
from collections.abc import Iterable, Iterator
from functools import lru_cache
from typing import Callable, TYPE_CHECKING, TypeVar
from uuid import UUID

from flask_babel import lazy_gettext as _
from jinja2 import UndefinedError
from sqlalchemy.engine.url import URL as SqlaURL  # noqa: N811
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.orm import DeclarativeMeta
from sqlalchemy.orm.exc import ObjectDeletedError
from sqlalchemy.sql.type_api import TypeEngine

from superset import db
from superset.constants import LRU_CACHE_MAX_SIZE
from superset.db_engine_specs.exceptions import SupersetDBAPIError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import (
    SupersetErrorException,
    SupersetGenericDBErrorException,
    SupersetParseError,
    SupersetSecurityException,
    SupersetSyntaxErrorException,
    SupersetVirtualTableParseException,
)
from superset.models.core import Database
from superset.models.helpers import template_params_for_access_check
from superset.result_set import SupersetResultSet
from superset.sql.parse import SQLScript, Table
from superset.superset_typing import ResultSetColumnType

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from superset.connectors.sqla.models import SqlaTable


def get_physical_table_metadata(
    database: Database,
    table: Table,
    normalize_columns: bool,
) -> list[ResultSetColumnType]:
    """Use SQLAlchemy inspector to get table metadata"""
    db_engine_spec = database.db_engine_spec
    db_dialect = database.get_dialect()

    # Table does not exist or is not visible to a connection.
    if not (
        database.has_table(table)
        or database.has_view(table)
        or db_engine_spec.has_unreflected_view(database, table)
    ):
        raise NoSuchTableError(table)

    cols = database.get_columns(table)
    for col in cols:
        try:
            if isinstance(col["type"], TypeEngine):
                name = col["column_name"]
                if not normalize_columns:
                    name = db_engine_spec.denormalize_name(db_dialect, name)

                db_type = db_engine_spec.column_datatype_to_string(
                    col["type"], db_dialect
                )
                type_spec = db_engine_spec.get_column_spec(
                    db_type, db_extra=database.get_extra()
                )
                col.update(
                    {
                        "name": name,
                        "column_name": name,
                        "type": db_type,
                        "type_generic": type_spec.generic_type if type_spec else None,
                        "is_dttm": type_spec.is_dttm if type_spec else None,
                    }
                )
        # Broad exception catch, because there are multiple possible exceptions
        # from different drivers that fall outside CompileError
        except Exception:  # pylint: disable=broad-except
            col.update(
                {
                    "type": "UNKNOWN",
                    "type_generic": None,
                    "is_dttm": None,
                }
            )
    return cols


def _has_jinja_markers(sql: str) -> bool:
    """Return True if ``sql`` contains Jinja template markers (``{%`` or ``{{``)."""
    return "{%" in sql or "{{" in sql


def _raise_for_unsafe_script(script: SQLScript) -> None:
    """Reject a script that is not a single read-only statement."""
    if script.has_mutation():
        message = _("Only `SELECT` statements are allowed")
    elif len(script.statements) > 1:
        message = _("Only single queries supported")
    else:
        return
    raise SupersetSecurityException(
        SupersetError(
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            message=message,
            level=ErrorLevel.ERROR,
        )
    )


def get_virtual_table_metadata(dataset: SqlaTable) -> list[ResultSetColumnType]:
    """Use SQLparser to get virtual dataset metadata"""
    if not dataset.sql:
        raise SupersetGenericDBErrorException(
            message=_("Virtual dataset query cannot be empty"),
        )

    db_engine_spec = dataset.database.db_engine_spec
    original_sql = dataset.sql
    try:
        # Render with the params chart execution exposes, so the columns
        # come from the same SQL the access check and chart-data render.
        sql = dataset.get_template_processor().process_template(
            original_sql,
            **template_params_for_access_check(dataset.template_params_dict),
        )
    except UndefinedError as ex:
        # ``process_template``'s Jinja *render* step re-raises a raw
        # ``UndefinedError`` directly (not wrapped in
        # ``SupersetSyntaxErrorException``) when the undefined reference
        # isn't shaped like a function call — same "missing runtime
        # context" case the ``SupersetSyntaxErrorException`` branch below
        # already softens for ``RefreshDatasetCommand``. See #38012.
        raise SupersetVirtualTableParseException(
            message=_("Template processing error: %(error)s", error=str(ex)),
        ) from ex
    except SupersetSyntaxErrorException as ex:
        # ``process_template`` aggregates several jinja2 exceptions
        # (``TemplateSyntaxError``, ``SecurityError``, ``UndefinedError``,
        # ``Unicode*Error``) into ``SupersetSyntaxErrorException``. Only
        # the ``UndefinedError`` case is a "missing runtime context"
        # signal that ``RefreshDatasetCommand`` can safely soften — the
        # rest (sandbox violations, malformed template syntax, encoding
        # errors) indicate a real problem with the template that must
        # surface. See #38012.
        # str(ex) stringifies the raw SupersetError list (enum reprs and all).
        error_message = "; ".join(err.message for err in ex.errors)
        if isinstance(ex.__cause__, UndefinedError):
            raise SupersetVirtualTableParseException(
                message=_("Template processing error: %(error)s", error=error_message),
            ) from ex
        raise SupersetGenericDBErrorException(
            message=_("Template processing error: %(error)s", error=error_message),
        ) from ex
    try:
        parsed_script = SQLScript(sql, engine=db_engine_spec.engine)
    except SupersetParseError as ex:
        # ``SQLScript`` fails on any invalid SQL, including static SQL
        # with no template dependency. Only soften when the input
        # contained Jinja markers — in that case an "Invalid SQL"
        # outcome is very likely a rendering artifact (e.g. an empty
        # ``filter_values('x')`` producing ``WHERE col IN ()``) rather
        # than a genuine defect in the user's SQL, and the row is
        # already persisted by ``UpdateDatasetCommand``. Genuinely
        # invalid static SQL must still hard-error. See #38012.
        if _has_jinja_markers(original_sql):
            raise SupersetVirtualTableParseException(
                message=_("Invalid SQL: %(error)s", error=ex.error.message),
            ) from ex
        raise SupersetGenericDBErrorException(
            message=_("Invalid SQL: %(error)s", error=ex.error.message),
        ) from ex
    _raise_for_unsafe_script(parsed_script)
    return get_columns_description(
        dataset.database,
        dataset.catalog,
        dataset.schema,
        sql,
    )


def get_columns_description(
    database: Database,
    catalog: str | None,
    schema: str | None,
    query: str,
) -> list[ResultSetColumnType]:
    """
    Run a query as a probe and return the columns it describes.
    """
    limit = database.get_column_description_limit_size()
    try:
        # Both probes run on the same connection, so that a database that is down
        # or that stops answering is waited on once.
        with database.get_raw_connection(catalog=catalog, schema=schema) as conn:
            if limit == 0:
                columns = _probe_columns_without_rows(database, conn, query)
                if columns:
                    return columns
                limit = 1
            return _probe_columns(database, conn, query, limit)
    except (SupersetErrorException, SupersetDBAPIError):
        # Preserve exceptions that already carry specific, actionable typing
        # (e.g. OAuth2RedirectError, or a driver connection/timeout error
        # normalized by ``db_engine_spec.execute`` via its ``custom_errors``
        # mapping) so callers can act on them instead of seeing an opaque
        # generic DB error.
        raise
    except Exception as ex:
        raise SupersetGenericDBErrorException(message=str(ex)) from ex


def _probe_columns_without_rows(
    database: Database,
    conn: Connection,
    query: str,
) -> list[ResultSetColumnType] | None:
    """
    Describe a query with the zero-row probe, or return None if it needs a row.
    """
    try:
        columns = _probe_columns(database, conn, query, limit=0)
    except (SupersetErrorException, SupersetDBAPIError):
        raise
    except Exception as ex:  # pylint: disable=broad-except
        # A query can be valid on its own but not as a subquery, e.g. when two of
        # its columns have the same name.
        logger.debug("Zero-row column probe failed: %s", ex)
        return None

    # A driver can leave the types to be read from the rows, and mysqlclient can
    # return a long name from a derived table with a NUL in it, depending on the
    # client library that it is built with.
    if all(
        column["type"] and "\x00" not in column["column_name"] for column in columns
    ):
        return columns
    return None


def _probe_columns(
    database: Database,
    conn: Connection,
    query: str,
    limit: int,
) -> list[ResultSetColumnType]:
    # TODO(villebro): refactor to use same code that's used by
    #  sql_lab.py:execute_sql_statements
    db_engine_spec = database.db_engine_spec
    cursor = conn.cursor()
    if limit == 0:
        query = database.get_zero_row_probe_sql(query)
    else:
        query = database.apply_limit_to_sql(query, limit=limit)
    mutated_query = database.mutate_sql_based_on_config(query)
    # Callers validate the pre-mutation SQL is a single read-only
    # statement, but the mutator runs afterwards. Re-assert both on the
    # mutated text so a mutator that rewrites the query cannot turn it
    # into several statements or a write. Fail open when the dialect's
    # parser cannot read the mutated text, to avoid blocking a
    # legitimate probe.
    if mutated_query != query:
        try:
            mutated_script = SQLScript(mutated_query, engine=db_engine_spec.engine)
        except SupersetParseError:
            pass
        else:
            _raise_for_unsafe_script(mutated_script)
    db_engine_spec.execute(cursor, mutated_query, database)
    result = db_engine_spec.fetch_data(cursor, limit=limit)
    result_set = SupersetResultSet(result, cursor.description, db_engine_spec)
    if not result_set.columns and (
        retry_sql := db_engine_spec.get_column_description_retry_sql(mutated_query)
    ):
        # Some drivers (e.g. clickhouse-connect) fail to populate
        # cursor.description for a legitimate zero-row metadata probe
        # once SQL_QUERY_MUTATOR has added leading comments. Retry
        # once with a comment-safe wrapped query -- see
        # get_column_description_retry_sql -- before giving up.
        db_engine_spec.execute(cursor, retry_sql, database)
        result = db_engine_spec.fetch_data(cursor, limit=limit)
        result_set = SupersetResultSet(result, cursor.description, db_engine_spec)
    return db_engine_spec.expand_nested_columns(cursor, result_set.columns)


@lru_cache(maxsize=LRU_CACHE_MAX_SIZE)
def get_dialect_name(drivername: str) -> str:
    return SqlaURL.create(drivername).get_dialect().name


@lru_cache(maxsize=LRU_CACHE_MAX_SIZE)
def get_identifier_quoter(drivername: str) -> dict[str, Callable[[str], str]]:
    return SqlaURL.create(drivername).get_dialect()().identifier_preparer.quote


DeclarativeModel = TypeVar("DeclarativeModel", bound=DeclarativeMeta)
logger = logging.getLogger(__name__)


def find_cached_objects_in_session(
    cls: type[DeclarativeModel],
    ids: Iterable[int] | None = None,
    uuids: Iterable[UUID] | None = None,
) -> Iterator[DeclarativeModel]:
    """Find known ORM instances in cached SQLA session states.

    :param cls: a SQLA DeclarativeModel
    :param ids: ids of the desired model instances (optional)
    :param uuids: uuids of the desired instances, will be ignored if `ids` are provides
    """
    if not ids and not uuids:
        return iter([])
    uuids = uuids or []
    try:
        items = list(db.session)
    except ObjectDeletedError:
        logger.warning("ObjectDeletedError", exc_info=True)
        return iter(())

    return (
        item
        # `session` is an iterator of all known items
        for item in items
        if isinstance(item, cls) and (item.id in ids if ids else item.uuid in uuids)
    )
