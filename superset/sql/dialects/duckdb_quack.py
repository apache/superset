# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements. See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership. The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License. You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied. See the License for the
# specific language governing permissions and limitations
# under the License.
"""
This module is meant to register a SQLAlchemy dialect for ``duckdb+quack://``
URLs.

It also contains workarounds for issues encountered with upgrades for
SQLAlchemy and DuckDB Quack. Note that it is not ideal to allow either of these
two workarounds to be committed to Superset and we should discuss alternatives
for duckdb_engine which are better maintained.

1. Bound parameters
Quack does not forward bound parameter values to the server: it sends ``$N``
placeholders without them (https://github.com/duckdb/duckdb-quack/issues/323).
SQL-level ``PREPARE``/``EXECUTE`` works because the values travel inside the
``EXECUTE`` text, so this dialect runs every parameterized statement that way.

2. duckdb-engine inherits  SQLAlchemy's Postgres primary/foreign-key reflection,
which from SQLAlchemy 2.0.55 casts to REGCLASS, a type DuckDB lacks.
https://github.com/Mause/duckdb_engine/issues/1405.

The inspector uses the dialect methods -  get_pk_constraint, get_multi_pk_constraint,
get_foreign_keys, get_multi_foreign_keys, get_unique_constraints,
get_multi_unique_constraints, get_check_constraints, get_multi_check_constraints

"""

from __future__ import annotations

import datetime
import decimal
import uuid
from collections.abc import Iterable
from typing import Any

from duckdb_engine import Dialect as DuckDBEngineDialect
from sqlalchemy import bindparam, text
from sqlalchemy.engine import (
    Connection,
    ObjectKind,
    ObjectScope,
    reflection,
    Row,
)
from sqlalchemy.engine.interfaces import (
    ReflectedCheckConstraint,
    ReflectedForeignKeyConstraint,
    ReflectedPrimaryKeyConstraint,
    ReflectedUniqueConstraint,
    TableKey,
)

# Re-prepared before every parameterized statement on a connection.
_STATEMENT_NAME = "sa_stmt"


# DuckDB integer types, smallest first, each with its range (low <= v < high).
_INT_TYPES = (
    ("INTEGER", -(2**31), 2**31),
    ("BIGINT", -(2**63), 2**63),
    ("UBIGINT", 0, 2**64),
    ("HUGEINT", -(2**127), 2**127),
    ("UHUGEINT", 0, 2**128),
)


def _decimal_literal(value: decimal.Decimal) -> str:
    """
    Cast a Decimal to DECIMAL(width, scale) sized from its digits and exponent.
    NaN and infinity become FLOAT; a value wider than 38 digits becomes DOUBLE.
    E.g. 12.5 -> DECIMAL(3,1), 1E+2 -> DECIMAL(3,0), 1E-7 -> DECIMAL(8,7).
    """
    if not value.is_finite():
        return f"'{value}'::FLOAT"
    digits = len(value.as_tuple().digits)
    exponent = int(value.as_tuple().exponent)
    scale = max(-exponent, 0)
    # Width includes trailing zeros from a positive exponent (1E+2 is 100)
    # and a leading zero when every digit is after the point (1E-7).
    width = max(digits + max(exponent, 0), scale + 1)
    if width > 38:
        return f"'{value}'::DOUBLE"
    return f"'{value:f}'::DECIMAL({width},{scale})"


def _literal(value: Any) -> str:  # noqa: C901
    """Write a Python value as a DuckDB SQL literal."""
    # None -> NULL
    if value is None:
        return "NULL"

    # bool -> BOOLEAN. Checked before int, since bool is an int subclass.
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"

    # int -> the smallest integer type that holds it.
    if isinstance(value, int):
        for type_name, low, high in _INT_TYPES:
            if low <= value < high:
                return f"{value}::{type_name}"
        raise ValueError(f"Integer {value} does not fit in 128 bits")

    # float -> DOUBLE. Quoted so NaN and infinity parse too.
    if isinstance(value, float):
        return f"'{value!r}'::DOUBLE"

    # Decimal -> DECIMAL, DOUBLE or FLOAT; see _decimal_literal.
    if isinstance(value, decimal.Decimal):
        return _decimal_literal(value)

    # str -> VARCHAR, with single quotes doubled.
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"

    # bytes, bytearray, memoryview -> BLOB, one \xNN escape per byte.
    if isinstance(value, (bytes, bytearray, memoryview)):
        hexed = "".join(f"\\x{b:02X}" for b in bytes(value))
        return f"'{hexed}'::BLOB"

    # uuid.UUID -> UUID
    if isinstance(value, uuid.UUID):
        return f"'{value}'::UUID"

    # datetime -> TIMESTAMPTZ if it has a time zone, else TIMESTAMP.
    # Checked before date, since datetime is a date subclass.
    if isinstance(value, datetime.datetime):
        cast = "TIMESTAMPTZ" if value.tzinfo is not None else "TIMESTAMP"
        return f"'{value.isoformat()}'::{cast}"

    # date -> DATE
    if isinstance(value, datetime.date):
        return f"'{value.isoformat()}'::DATE"

    # time -> TIMETZ if it has a time zone, else TIME.
    if isinstance(value, datetime.time):
        cast = "TIMETZ" if value.tzinfo is not None else "TIME"
        return f"'{value.isoformat()}'::{cast}"

    # timedelta -> INTERVAL, as a count of microseconds.
    if isinstance(value, datetime.timedelta):
        micros = (value.days * 86400 + value.seconds) * 1_000_000 + value.microseconds
        return f"INTERVAL '{micros} microseconds'"

    # list, tuple -> LIST
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_literal(v) for v in value) + "]"

    # dict -> STRUCT, with keys turned into strings.
    if isinstance(value, dict):
        items = ", ".join(
            f"{_literal(str(k))}: {_literal(v)}" for k, v in value.items()
        )
        return "{" + items + "}"

    # Any other type is written as its string form.
    return _literal(str(value))


class DuckDBQuackDialect(DuckDBEngineDialect):
    """duckdb-engine dialect that runs parameterized statements as PREPARE + EXECUTE."""

    def do_execute(
        self,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any | None = None,
    ) -> None:
        """Inline bound values through ``PREPARE``/``EXECUTE``."""
        if not parameters:
            self.do_execute_no_params(cursor, statement, context)
            return
        self._prepare(cursor, statement)
        self._execute_prepared(cursor, parameters, context)

    def do_executemany(
        self,
        cursor: Any,
        statement: Any,
        parameters: Any,
        context: Any | None = None,
    ) -> None:
        """Prepare ``statement`` once, then ``EXECUTE`` it per parameter set."""
        self._prepare(cursor, statement)
        for params in parameters:
            self._execute_prepared(cursor, params, context)

    def _prepare(self, cursor: Any, statement: str) -> None:
        """Prepare ``statement`` on the server under ``_STATEMENT_NAME``."""
        cursor.connection.execute(f"PREPARE {_STATEMENT_NAME} AS {statement}")

    def _execute_prepared(
        self,
        cursor: Any,
        parameters: Any,
        context: Any | None = None,
    ) -> None:
        """Run the prepared statement with ``parameters`` inlined as literals."""
        args = ", ".join(_literal(v) for v in parameters)
        self.do_execute_no_params(cursor, f"EXECUTE {_STATEMENT_NAME}({args})", context)

    def _constraint_rows(
        self,
        connection: Connection,
        schema: str | None,
        filter_names: Iterable[str] | None,
        constraint_type: str,
        scope: ObjectScope = ObjectScope.DEFAULT,
        kind: ObjectKind = ObjectKind.TABLE | ObjectKind.VIEW,
    ) -> list[Row[Any]]:
        """
        Return one row per constraint of ``constraint_type``, plus one row with
        NULL constraint fields for each table or view that has none.

        Rows are ``(table_name, constraint_column_names, constraint_name,
        referenced_table, referenced_column_names, expression)`` for objects in
        ``schema`` (the current schema when ``None``). ``scope`` picks the
        current catalog, temporary objects, or both; ``kind`` picks tables,
        views, or both.
        """
        # DuckDB has no materialized views, so only these two kinds can match.
        kinds = [
            name
            for flag, name in ((ObjectKind.TABLE, "table"), (ObjectKind.VIEW, "view"))
            if flag in kind
        ]
        if not kinds:
            return []

        query = """
            SELECT r.table_name, c.constraint_column_names, c.constraint_name,
                   c.referenced_table, c.referenced_column_names, c.expression
            FROM (
                SELECT database_name, schema_name, table_name,
                       'table' AS kind, temporary
                FROM duckdb_tables()
                UNION ALL
                SELECT database_name, schema_name, view_name AS table_name,
                       'view' AS kind, temporary
                FROM duckdb_views()
                WHERE NOT internal
            ) AS r
            LEFT JOIN duckdb_constraints() AS c
                ON c.database_name = r.database_name
                AND c.schema_name = r.schema_name
                AND c.table_name = r.table_name
                AND c.constraint_type = :constraint_type
            WHERE r.schema_name = COALESCE(:schema, current_schema())
              AND r.kind IN :kinds
              AND (
                  (:include_default AND r.database_name = current_database())
                  OR (:include_temporary AND r.temporary)
              )
        """
        params: dict[str, Any] = {
            "constraint_type": constraint_type,
            "schema": schema,
            "kinds": kinds,
            # DEFAULT -> current catalog only, TEMPORARY -> temp only, ANY -> both.
            "include_default": scope != ObjectScope.TEMPORARY,
            "include_temporary": scope != ObjectScope.DEFAULT,
        }
        bindparams = [bindparam("kinds", expanding=True)]
        if filter_names:
            query += " AND r.table_name IN :filter_names"
            bindparams.append(bindparam("filter_names", expanding=True))
            params["filter_names"] = list(filter_names)
        return list(connection.execute(text(query).bindparams(*bindparams), params))

    @reflection.cache
    def get_pk_constraint(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> ReflectedPrimaryKeyConstraint:
        """
        Return the primary key of a table in the current catalog, e.g.
        ``{"constrained_columns": ["id"], "name": "users_pk"}``.
        """
        data = dict(
            self.get_multi_pk_constraint(
                connection,
                schema=schema,
                filter_names=[table_name],
                scope=ObjectScope.ANY,
                kind=ObjectKind.ANY,
                **kw,
            )
        )
        return data.get((schema, table_name), {"constrained_columns": [], "name": None})

    def get_multi_pk_constraint(
        self,
        connection: Connection,
        schema: str | None,
        filter_names: Iterable[str] | None,
        scope: ObjectScope,
        kind: ObjectKind,
        **kw: Any,
    ) -> Iterable[tuple[TableKey, ReflectedPrimaryKeyConstraint]]:
        """Return the primary key of each table, keyed by ``(schema, table)``."""
        return [
            (
                (schema, table_name),
                {"constrained_columns": list(columns or []), "name": name},
            )
            for table_name, columns, name, _, _, _ in self._constraint_rows(
                connection, schema, filter_names, "PRIMARY KEY", scope, kind
            )
        ]

    @reflection.cache
    def get_foreign_keys(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        postgresql_ignore_search_path: bool = False,
        **kw: Any,
    ) -> list[ReflectedForeignKeyConstraint]:
        """Return the foreign keys of a table in the current catalog."""
        data = dict(
            self.get_multi_foreign_keys(
                connection,
                schema=schema,
                filter_names=[table_name],
                scope=ObjectScope.ANY,
                kind=ObjectKind.ANY,
                **kw,
            )
        )
        return data.get((schema, table_name), [])

    def get_multi_foreign_keys(
        self,
        connection: Connection,
        schema: str | None,
        filter_names: Iterable[str] | None,
        scope: ObjectScope,
        kind: ObjectKind,
        postgresql_ignore_search_path: bool = False,
        **kw: Any,
    ) -> Iterable[tuple[TableKey, list[ReflectedForeignKeyConstraint]]]:
        """
        Return the foreign keys of each table, keyed by ``(schema, table)``.

        ``duckdb_constraints()`` does not report the referenced table's schema,
        so ``referred_schema`` is the schema being reflected.
        """
        fks: dict[TableKey, list[ReflectedForeignKeyConstraint]] = {}
        for (
            table_name,
            columns,
            name,
            ref_table,
            ref_columns,
            _,
        ) in self._constraint_rows(
            connection, schema, filter_names, "FOREIGN KEY", scope, kind
        ):
            table_fks = fks.setdefault((schema, table_name), [])
            if name is not None:
                table_fks.append(
                    {
                        "name": name,
                        "constrained_columns": list(columns),
                        "referred_schema": schema,
                        "referred_table": ref_table,
                        "referred_columns": list(ref_columns),
                        "options": {},
                    }
                )
        return list(fks.items())

    @reflection.cache
    def get_unique_constraints(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[ReflectedUniqueConstraint]:
        """Return the unique constraints of a table in the current catalog."""
        data = dict(
            self.get_multi_unique_constraints(
                connection,
                schema=schema,
                filter_names=[table_name],
                scope=ObjectScope.ANY,
                kind=ObjectKind.ANY,
                **kw,
            )
        )
        return data.get((schema, table_name), [])

    def get_multi_unique_constraints(
        self,
        connection: Connection,
        schema: str | None,
        filter_names: Iterable[str] | None,
        scope: ObjectScope,
        kind: ObjectKind,
        **kw: Any,
    ) -> Iterable[tuple[TableKey, list[ReflectedUniqueConstraint]]]:
        """Return the unique constraints of each table, keyed by ``(schema, table)``."""
        uniques: dict[TableKey, list[ReflectedUniqueConstraint]] = {}
        for table_name, columns, name, _, _, _ in self._constraint_rows(
            connection, schema, filter_names, "UNIQUE", scope, kind
        ):
            table_uniques = uniques.setdefault((schema, table_name), [])
            if name is not None:
                table_uniques.append({"name": name, "column_names": list(columns)})
        return list(uniques.items())

    @reflection.cache
    def get_check_constraints(
        self,
        connection: Connection,
        table_name: str,
        schema: str | None = None,
        **kw: Any,
    ) -> list[ReflectedCheckConstraint]:
        """Return the check constraints of a table in the current catalog."""
        data = dict(
            self.get_multi_check_constraints(
                connection,
                schema=schema,
                filter_names=[table_name],
                scope=ObjectScope.ANY,
                kind=ObjectKind.ANY,
                **kw,
            )
        )
        return data.get((schema, table_name), [])

    def get_multi_check_constraints(
        self,
        connection: Connection,
        schema: str | None,
        filter_names: Iterable[str] | None,
        scope: ObjectScope,
        kind: ObjectKind,
        **kw: Any,
    ) -> Iterable[tuple[TableKey, list[ReflectedCheckConstraint]]]:
        """Return the check constraints of each table, keyed by ``(schema, table)``."""
        checks: dict[TableKey, list[ReflectedCheckConstraint]] = {}
        for table_name, _, name, _, _, expression in self._constraint_rows(
            connection, schema, filter_names, "CHECK", scope, kind
        ):
            table_checks = checks.setdefault((schema, table_name), [])
            if name is not None:
                table_checks.append({"name": name, "sqltext": expression})
        return list(checks.items())
