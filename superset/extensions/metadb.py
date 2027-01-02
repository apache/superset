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
A SQLAlchemy dialect for querying across Superset databases.

The dialect ``superset://`` allows users to query any table in any database that has been
configured in Superset, eg:

    > SELECT * FROM "examples.birth_names";

The syntax for tables is:

    database[[.catalog].schema].table

The dialect is built on top of Shillelagh, a framework for building DB API 2.0 libraries
and SQLAlchemy dialects based on SQLite. SQLite will parse the SQL, and pass the filters
to the adapter. The adapter builds a SQLAlchemy query object reading data from the table
and applying any filters (as well as sorting, limiting, and offsetting).

Note that no aggregation is done on the database. Aggregations and other operations like
joins and unions are done in memory, using the SQLite engine.
"""  # noqa: E501

from __future__ import annotations

import contextvars
import datetime
import decimal
import operator
import urllib.parse
from collections.abc import Callable, Iterator
from functools import partial, wraps
from typing import Any, cast, TYPE_CHECKING, TypeVar

from flask import current_app
from shillelagh.adapters.base import Adapter
from shillelagh.backends.apsw.dialects.base import APSWDialect
from shillelagh.exceptions import ProgrammingError
from shillelagh.fields import (
    Boolean,
    Date,
    DateTime,
    Field,
    Float,
    Integer,
    Order,
    String,
    Time,
)
from shillelagh.filters import Equal, Filter, Range
from shillelagh.typing import RequestedOrder, Row
from sqlalchemy import func, MetaData, Table as SqlaTable, text
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.sql import Select, select

from superset import db, feature_flag_manager, security_manager
from superset.sql.parse import count_referenced_tables, Table

if TYPE_CHECKING:
    from superset.models.core import Database


def _count_referenced_tables(statement: str) -> int:
    """
    Count the distinct `superset://` virtual tables a statement references,
    so ``get_data`` can tell whether it's being asked for a standalone table
    or for one side of a multi-table statement (see ``get_data`` for why this
    matters). Shillelagh calls `SupersetShillelaghAdapter.get_data` once per
    underlying table, independently of any other table referenced by the
    same statement, so it has no way on its own to tell the two cases apart.

    Uses the real SQL parser rather than pattern-matching on quoted
    identifiers, since a naive `"db.table"`-shaped regex also matches
    dotted, double-quoted column aliases (e.g. `AS "metric.value"`) that
    have nothing to do with table references, and would misclassify a
    single-table statement as multi-table.
    """
    return count_referenced_tables(statement, "sqlite")


# `SupersetAPSWDialect.on_connect` populates `_executing_multi_table_query` for
# the duration of a statement so that `get_data` can tell whether it's being
# asked for a standalone table or for one side of a multi-table query (see
# `get_data` for why this matters).
_executing_multi_table_query: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_executing_multi_table_query", default=False
)


# pylint: disable=abstract-method
class SupersetAPSWDialect(APSWDialect):
    """
    A SQLAlchemy dialect for an internal Superset engine.

    This dialect allows query to be executed across different Superset
    databases. For example, to read data from the `birth_names` table in the
    `examples` databases:

        >>> engine = create_engine('superset://')
        >>> conn = engine.connect()
        >>> results = conn.execute(text('SELECT * FROM "examples.birth_names"'))

    Queries can also join data across different Superset databases.

    The dialect is built in top of the Shillelagh library, leveraging SQLite to
    create virtual tables on-the-fly proxying Superset tables. The
    `SupersetShillelaghAdapter` adapter is responsible for returning data when a
    Superset table is accessed.
    """

    name = "superset"

    def __init__(self, allowed_dbs: list[str] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)

        self.allowed_dbs = allowed_dbs

    def create_connect_args(self, url: URL) -> tuple[tuple[()], dict[str, Any]]:
        """
        A custom Shillelagh SQLAlchemy dialect with a single adapter configured.
        """
        return (
            (),
            {
                "path": ":memory:",
                "adapters": ["superset"],
                "adapter_kwargs": {
                    "superset": {
                        "prefix": None,
                        "allowed_dbs": self.allowed_dbs,
                    }
                },
                "safe": True,
                "isolation_level": self.isolation_level,
            },
        )

    def on_connect(self) -> Callable[[Any], None]:
        """
        Wrap cursor creation on every new DBAPI connection so ``execute`` tracks
        whether the statement it's about to run references more than one
        `superset://` virtual table, no matter how that statement reaches the
        cursor.

        SQLAlchemy's `do_execute*` hooks only fire for statements executed
        through a SQLAlchemy `Connection` (the ORM/Core path). SQL Lab, the
        primary way users query these tables, instead pulls a raw DBAPI cursor
        via `engine.raw_connection()` and calls `cursor.execute()` on it
        directly, bypassing those hooks entirely -- which would leave
        `_executing_multi_table_query` permanently `False` for that path, and
        `get_data` back to silently truncating one side of a join (see
        `get_data` and #36304). Patching the cursor factory here, at the point
        a new physical connection is established, catches every path, since
        each one ultimately calls `execute()` on a cursor obtained from this
        same connection.
        """

        def setup(dbapi_connection: Any) -> None:
            original_cursor = dbapi_connection.cursor

            def cursor(*args: Any, **kwargs: Any) -> Any:
                raw_cursor = original_cursor(*args, **kwargs)
                original_execute = raw_cursor.execute

                def execute(operation: str, parameters: Any = None) -> Any:
                    token = _executing_multi_table_query.set(
                        _count_referenced_tables(operation) > 1
                    )
                    try:
                        return original_execute(operation, parameters)
                    finally:
                        _executing_multi_table_query.reset(token)

                raw_cursor.execute = execute
                return raw_cursor

            dbapi_connection.cursor = cursor

        return setup


F = TypeVar("F", bound=Callable[..., Any])


def check_dml(method: F) -> F:
    """
    Decorator that prevents DML against databases where it's not allowed.
    """

    @wraps(method)
    def wrapper(self: SupersetShillelaghAdapter, *args: Any, **kwargs: Any) -> Any:
        # pylint: disable=protected-access
        if not self._allow_dml:
            raise ProgrammingError(f'DML not enabled in database "{self.database}"')
        return method(self, *args, **kwargs)

    return cast(F, wrapper)


def has_rowid(method: F) -> F:
    """
    Decorator that prevents updates/deletes on tables without a rowid.
    """

    @wraps(method)
    def wrapper(self: SupersetShillelaghAdapter, *args: Any, **kwargs: Any) -> Any:
        # pylint: disable=protected-access
        if not self._rowid:
            raise ProgrammingError(
                "Can only modify data in a table with a single, integer, primary key"
            )
        return method(self, *args, **kwargs)

    return cast(F, wrapper)


class Duration(Field[datetime.timedelta, datetime.timedelta]):
    """
    Shillelagh field used for representing durations as `timedelta` objects.
    """

    type = "DURATION"
    db_api_type = "DATETIME"


class Decimal(Field[decimal.Decimal, decimal.Decimal]):
    """
    Shillelagh field used for representing decimals.
    """

    type = "DECIMAL"
    db_api_type = "NUMBER"


class FallbackField(Field[Any, str]):
    """
    Fallback field for unknown types; converts to string.
    """

    type = "TEXT"
    db_api_type = "STRING"

    def parse(self, value: Any) -> str | None:
        return value if value is None else str(value)


# pylint: disable=too-many-instance-attributes
class SupersetShillelaghAdapter(Adapter):
    """
    A Shillelagh adapter for Superset tables.

    Shillelagh adapters are responsible for fetching data from a given resource,
    allowing it to be represented as a virtual table in SQLite. This one works
    as a proxy to Superset tables.
    """

    # no access to the filesystem
    safe = True

    supports_limit = True
    supports_offset = True

    type_map: dict[Any, type[Field]] = {
        bool: Boolean,
        float: Float,
        int: Integer,
        str: String,
        datetime.date: Date,
        datetime.datetime: DateTime,
        datetime.time: Time,
        datetime.timedelta: Duration,
        decimal.Decimal: Decimal,
    }

    @staticmethod
    def supports(
        uri: str,
        fast: bool = True,
        prefix: str | None = "superset",
        allowed_dbs: list[str] | None = None,
        **kwargs: Any,
    ) -> bool:
        """
        Return if a table is supported by the adapter.

        An URL for a table has the format [prefix.]database[[.catalog].schema].table,
        eg, `superset.examples.birth_names`.

        When using the Superset SQLAlchemy and DB engine spec the prefix is dropped, so
        that tables should have the format database[[.catalog].schema].table.
        """
        parts = [urllib.parse.unquote(part) for part in uri.split(".")]

        if prefix is not None:
            if parts.pop(0) != prefix:
                return False

        if allowed_dbs is not None and parts[0] not in allowed_dbs:
            return False

        return 2 <= len(parts) <= 4

    @staticmethod
    def parse_uri(uri: str) -> tuple[str]:
        """
        Pass URI through unmodified.
        """
        return (uri,)

    def __init__(
        self,
        uri: str,
        prefix: str | None = "superset",
        **kwargs: Any,
    ):
        if not feature_flag_manager.is_feature_enabled("ENABLE_SUPERSET_META_DB"):
            raise ProgrammingError("Superset meta database is disabled")

        super().__init__(**kwargs)

        parts = [urllib.parse.unquote(part) for part in uri.split(".")]

        if prefix is not None:
            if prefix != parts.pop(0):
                raise ProgrammingError("Invalid prefix")
            self.prefix = prefix

        self.database = parts.pop(0)
        self.table = parts.pop(-1)
        self.schema = parts.pop(-1) if parts else None
        self.catalog = parts.pop(-1) if parts else None

        # If the table has a single integer primary key we use that as the row ID in order  # noqa: E501
        # to perform updates and deletes. Otherwise we can only do inserts and selects.
        self._rowid: str | None = None

        # Does the database allow DDL/DML?
        self._allow_dml: bool = False

        # Read column information from the database, and store it for later.
        self._set_columns()

    @classmethod
    def get_field(cls, python_type: Any) -> Field:
        """
        Convert a Python type into a Shillelagh field.
        """
        class_ = cls.type_map.get(python_type, FallbackField)
        return class_(filters=[Equal, Range], order=Order.ANY, exact=True)

    def _set_columns(self) -> None:
        """
        Inspect the table and get its columns.

        This is done on initialization because it's expensive.
        """
        # pylint: disable=import-outside-toplevel
        from superset.models.core import Database

        database = (
            db.session.query(Database).filter_by(database_name=self.database).first()
        )
        if database is None:
            raise ProgrammingError(f"Database not found: {self.database}")
        self._allow_dml = database.allow_dml

        # verify permissions. MetaDB returns row data through a regular
        # query path, so the strict scoping used by SQL Lab applies here
        # too: the referenced table must resolve to a Superset dataset the
        # user has datasource_access on (editorship alone is not enough on
        # this strict path).
        table = Table(self.table, self.schema, self.catalog)
        security_manager.raise_for_access(
            database=database,
            table=table,
            force_dataset_match=True,
        )

        # row-level filter predicates of the dataset backing the table, applied
        # to every read so the rows returned match those the dataset exposes
        self._rls_predicates = self._get_rls_predicates(database)

        # store this callable for later whenever we need an engine
        self.engine_context = partial(
            database.get_sqla_engine,
            catalog=self.catalog,
            schema=self.schema,
        )

        # fetch column names and types
        metadata = MetaData()
        with self.engine_context() as engine:
            try:
                self._table = SqlaTable(
                    self.table,
                    metadata,
                    schema=self.schema,
                    autoload_with=engine,
                )
            except NoSuchTableError as ex:
                raise ProgrammingError(f"Table does not exist: {self.table}") from ex

        # find row ID column; we can only update/delete data into a table with a
        # single integer primary key
        primary_keys = [
            column for column in list(self._table.primary_key) if column.primary_key
        ]
        if len(primary_keys) == 1 and isinstance(
            primary_keys[0].type.python_type, type(int)
        ):
            self._rowid = primary_keys[0].name

        self.columns = {
            column.name: self.get_field(column.type.python_type)
            for column in self._table.c
        }

    def _get_rls_predicates(self, database: Database) -> list[str]:
        """
        Return the row-level filter predicates that apply to the table.

        If the predicates cannot be determined no rows are returned, rather
        than reading the table without them.
        """
        # pylint: disable=import-outside-toplevel
        from superset.utils.rls import get_predicates_for_table

        try:
            default_catalog = database.get_default_catalog()
            catalog = self.catalog or default_catalog
            schema = self.schema or database.get_default_schema(catalog)
            return get_predicates_for_table(
                Table(self.table, schema, catalog),
                database,
                default_catalog,
            )
        except Exception as ex:  # pylint: disable=broad-except
            raise ProgrammingError(
                f"Unable to load row-level filters for table: {self.table}"
            ) from ex

    def get_columns(self) -> dict[str, Field]:
        """
        Return table columns.
        """
        return self.columns

    def _build_sql(
        self,
        bounds: dict[str, Filter],
        order: list[tuple[str, RequestedOrder]],
        limit: int | None = None,
        offset: int | None = None,
    ) -> Select:
        """
        Build SQLAlchemy query object.
        """
        query = select(self._table).where(
            *(text(f"({predicate})") for predicate in self._rls_predicates)
        )

        for column_name, filter_ in bounds.items():
            column = self._table.c[column_name]
            if isinstance(filter_, Equal):
                query = query.where(column == filter_.value)
            elif isinstance(filter_, Range):
                if filter_.start is not None:
                    op = operator.ge if filter_.include_start else operator.gt
                    query = query.where(op(column, filter_.start))
                if filter_.end is not None:
                    op = operator.le if filter_.include_end else operator.lt
                    query = query.where(op(column, filter_.end))
            else:
                raise ProgrammingError(f"Invalid filter: {filter_}")

        for column_name, requested_order in order:
            column = self._table.c[column_name]
            if requested_order == Order.DESCENDING:
                column = column.desc()
            query = query.order_by(column)

        if limit is not None:
            query = query.limit(limit)
        if offset is not None:
            query = query.offset(offset)

        return query

    def get_data(
        self,
        bounds: dict[str, Filter],
        order: list[tuple[str, RequestedOrder]],
        limit: int | None = None,
        offset: int | None = None,
        **kwargs: Any,
    ) -> Iterator[Row]:
        """
        Return data for a `SELECT` statement.
        """
        app_limit: int | None = current_app.config["SUPERSET_META_DB_LIMIT"]
        if limit is None:
            # Shillelagh calls `get_data` once per table, independently of any
            # other table referenced by the same statement, so a value of `None`
            # here doesn't necessarily mean this table is the whole query -- it
            # can equally mean this table is one side of a join (or other
            # multi-table statement). Applying the app-wide default in that case
            # would silently truncate this table before the in-memory join runs,
            # dropping rows that have a genuine match on the other side with no
            # error (see #36304). Only fall back to the default for statements
            # that reference a single table, where truncating it can't hide
            # otherwise-valid matches.
            if app_limit is not None and not _executing_multi_table_query.get():
                limit = app_limit
        elif app_limit is not None:
            limit = min(limit, app_limit)

        query = self._build_sql(bounds, order, limit, offset)

        with self.engine_context() as engine:
            with engine.connect() as connection:
                rows = connection.execute(query)
                for i, row in enumerate(rows):
                    data = dict(zip(self.columns, row, strict=False))
                    data["rowid"] = data[self._rowid] if self._rowid else i
                    yield data

    @check_dml
    def insert_row(self, row: Row) -> int:
        """
        Insert a single row.
        """
        row_id: int | None = row.pop("rowid")
        if row_id and self._rowid:
            if row.get(self._rowid) != row_id:
                raise ProgrammingError(f"Invalid rowid specified: {row_id}")
            row[self._rowid] = row_id

        if (
            self._rowid
            and row[self._rowid] is None
            and self._table.c[self._rowid].autoincrement
        ):
            row.pop(self._rowid)

        query = self._table.insert().values(**row)

        with self.engine_context() as engine:
            with engine.begin() as connection:
                result = connection.execute(query)

                # return rowid
                if self._rowid:
                    return result.inserted_primary_key[0]

            query = select(func.count()).select_from(self._table)
            with engine.connect() as connection:
                return connection.execute(query).scalar()

    @check_dml
    @has_rowid
    def delete_row(self, row_id: int) -> None:
        """
        Delete a single row given its row ID.
        """
        query = self._table.delete().where(self._table.c[self._rowid] == row_id)

        with self.engine_context() as engine:
            with engine.begin() as connection:
                connection.execute(query)

    @check_dml
    @has_rowid
    def update_row(self, row_id: int, row: Row) -> None:
        """
        Update a single row given its row ID.

        Note that the updated row might have a new row ID.
        """
        new_row_id: int | None = row.pop("rowid")
        if new_row_id:
            if row.get(self._rowid) != new_row_id:
                raise ProgrammingError(f"Invalid rowid specified: {new_row_id}")
            row[self._rowid] = new_row_id

        query = (
            self._table.update()
            .where(self._table.c[self._rowid] == row_id)
            .values(**row)
        )

        with self.engine_context() as engine:
            with engine.begin() as connection:
                connection.execute(query)
