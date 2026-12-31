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
import functools
import inspect
import re
from collections.abc import Callable
from re import Pattern
from typing import Any

from flask_babel import lazy_gettext as _
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.exc import NoSuchTableError, SQLAlchemyError
from sqlalchemy.sql.elements import ColumnElement

from superset.db_engine_specs.base import DatabaseCategory
from superset.db_engine_specs.postgres import PostgresBaseEngineSpec
from superset.errors import SupersetErrorType

# vertica-python raises ``ConnectionError`` carrying the server's startup error
# fields, e.g. ``Severity: FATAL, Message: Invalid username or password,
# Sqlstate: 28000, Error Code: 3781``. The server gives the same message for an
# unknown user and for a wrong password.
CONNECTION_ACCESS_DENIED_REGEX = re.compile(r"Message: Invalid username or password")


class VerticaEngineSpec(PostgresBaseEngineSpec):
    engine = "vertica"
    engine_name = "Vertica"

    # `PostgresBaseEngineSpec._extended_aggregations` (MEDIAN/STDDEV_SAMP/VAR_SAMP)
    # is verified against real Postgres behavior, not Vertica's; disable it here
    # until someone confirms the same expressions against a live Vertica instance.
    _extended_aggregations: dict[str, Callable[[ColumnElement], ColumnElement]] = {}

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        **PostgresBaseEngineSpec.custom_errors,
        CONNECTION_ACCESS_DENIED_REGEX: (
            _("Either the username or the password is incorrect."),
            SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            {"invalid": ["username", "password"]},
        ),
    }

    metadata = {
        "description": "Vertica is a column-oriented analytics database.",
        "logo": "vertica.png",
        "homepage_url": "https://www.vertica.com/",
        "categories": [
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["sqlalchemy-vertica-python"],
        "connection_string": "vertica+vertica_python://{username}:{password}@{host}/{database}",
        "default_port": 5433,
        "parameters": {
            "username": "Database username",
            "password": "Database password",
            "host": "localhost, IP address, or hostname (cloud or on-prem)",
            "database": "Database name",
            "port": "Default 5433",
        },
        "notes": "Supports load balancer backup host configuration.",
        "docs_url": "http://www.vertica.com/",
    }


class InvalidSchemaNameError(SQLAlchemyError):
    """
    Raised by the reflection methods for a schema name they refuse. A
    ``SQLAlchemyError`` so that callers handle it like ``NoSuchTableError``.
    """


# Marks methods that ``monkeypatch_dialect()`` has already replaced or wrapped.
_PATCHED_ATTR = "_superset_vertica_patched"

# Characters that can't appear in a table or schema name passed to the dialect's
# reflection methods. Those methods place the names inside SQL string literals.
_INVALID_NAME_CHARS = ("'", "\\")

# Reflection methods that build their catalog queries from ``table_name`` and/or
# ``schema`` (as of sqlalchemy-vertica-python 0.6.3).
_VALIDATED_METHODS = (
    "get_columns",
    "get_table_comment",
    "get_table_names",
    "get_view_names",
    "get_pk_constraint",
    "get_unique_constraints",
    "get_check_constraints",
)

# 0.6.3 inherits these from ``PGDialect``, whose versions query ``pg_catalog``.
# SQLAlchemy 2.0 reflects tables (``Table(autoload_with=...)``) through them, so
# they are pointed at ``DefaultDialect``'s, which call the single-table methods.
_MULTI_METHODS = (
    "get_multi_columns",
    "get_multi_pk_constraint",
    "get_multi_foreign_keys",
    "get_multi_indexes",
    "get_multi_unique_constraints",
    "get_multi_check_constraints",
    "get_multi_table_comment",
    "get_multi_table_options",
)


def _is_invalid_name(name: str | None) -> bool:
    return isinstance(name, str) and any(c in name for c in _INVALID_NAME_CHARS)


def _has_schema(self: Any, connection: Connection, schema: str, **kw: Any) -> bool:
    # The reflection methods refuse these names, so report the schema as missing
    # rather than present but unreadable.
    if _is_invalid_name(schema):
        return False
    query = text(
        "SELECT EXISTS (SELECT schema_name FROM v_catalog.schemata "
        "WHERE schema_name = :schema)"
    ).bindparams(schema=schema)
    return bool(connection.execute(query).scalar())


def _has_table(
    self: Any,
    connection: Connection,
    table_name: str,
    schema: str | None = None,
    **kw: Any,
) -> bool:
    # The reflection methods refuse these names, so report the table as missing
    # rather than present but unreadable.
    if _is_invalid_name(table_name) or _is_invalid_name(schema):
        return False
    if schema is None:
        schema = self._get_default_schema_name(connection)
    query = text(
        "SELECT EXISTS (SELECT table_name FROM v_catalog.all_tables "
        "WHERE schema_name = :schema AND table_name = :table_name)"
    ).bindparams(schema=schema, table_name=table_name)
    return bool(connection.execute(query).scalar())


def _has_sequence(
    self: Any,
    connection: Connection,
    sequence_name: str,
    schema: str | None = None,
    **kw: Any,
) -> bool:
    if schema is None:
        schema = self._get_default_schema_name(connection)
    query = text(
        "SELECT EXISTS (SELECT sequence_name FROM v_catalog.sequences "
        "WHERE sequence_schema = :schema AND sequence_name = :sequence_name)"
    ).bindparams(schema=schema, sequence_name=sequence_name)
    return bool(connection.execute(query).scalar())


_HAS_METHODS: dict[str, Callable[..., bool]] = {
    "has_schema": _has_schema,
    "has_table": _has_table,
    "has_sequence": _has_sequence,
}


def _validate_reflection_names(func: Callable[..., Any]) -> Callable[..., Any]:
    """
    Wrap a reflection method so that a ``table_name`` or ``schema`` containing a
    character from ``_INVALID_NAME_CHARS`` is refused before the method runs.
    """
    signature = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        arguments = signature.bind_partial(*args, **kwargs).arguments
        for param in ("table_name", "schema"):
            value = arguments.get(param)
            if _is_invalid_name(value):
                if param == "table_name":
                    raise NoSuchTableError(value)
                raise InvalidSchemaNameError(f"Invalid schema name: {value}")
        return func(*args, **kwargs)

    setattr(wrapper, _PATCHED_ATTR, True)
    return wrapper


def _with_sequence_mapping(func: Callable[..., Any]) -> Callable[..., Any]:
    """
    Wrap ``_get_column_info`` so the ``sequence`` row of an IDENTITY column is
    passed as a mapping. 0.6.3 calls ``dict(sequence)``, which fails for a
    SQLAlchemy 2.0 ``Row``.
    """

    signature = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(*args, **kwargs)
        sequence = bound.arguments.get("sequence")
        if (mapping := getattr(sequence, "_mapping", None)) is not None:
            bound.arguments["sequence"] = dict(mapping)
        return func(*bound.args, **bound.kwargs)

    setattr(wrapper, _PATCHED_ATTR, True)
    return wrapper


def monkeypatch_dialect() -> None:
    """
    Monkeypatch sqlalchemy-vertica-python's dialect for SQLAlchemy 2.0
    compatibility, and validate table/schema names before reflection.

    ``VerticaDialect.has_table()``, ``has_schema()`` and ``has_sequence()`` (as of
    sqlalchemy-vertica-python 0.6.3) don't accept ``**kw``, but SQLAlchemy 2.0's
    ``Inspector.has_table()`` and ``has_schema()`` pass ``info_cache=...`` to them,
    raising ``TypeError: ... got an unexpected keyword argument 'info_cache'``.
    Superset's ``Database.has_table()`` goes through the inspector, so adding a
    Vertica dataset failed. Those methods are replaced with versions that accept
    ``**kw`` and pass the names to the catalog queries as bound parameters;
    ``has_table()`` and ``has_schema()`` report a name containing a single quote or
    backslash as missing, since the reflection methods refuse such names.

    The dialect's other reflection methods build their catalog queries with the
    table and schema names placed inside string literals, so a name containing a
    quote or backslash produces malformed SQL. Those methods are wrapped to
    refuse such names (``NoSuchTableError`` for a table, ``InvalidSchemaNameError``
    for a schema) before the query is built.

    The dialect inherits ``PGDialect``'s ``get_multi_*`` methods, which query
    ``pg_catalog``; SQLAlchemy 2.0 reflects tables through those, so they are
    pointed at ``DefaultDialect``'s, which call the single-table methods above.
    ``_get_column_info`` is wrapped so that IDENTITY columns reflect on 2.0.

    This is a no-op when the driver isn't installed, and safe to call more than
    once.
    """
    try:
        from sqla_vertica_python.vertica_python import VerticaDialect
    except ImportError:
        return

    for name, replacement in _HAS_METHODS.items():
        if getattr(VerticaDialect, name, None) is not replacement:
            setattr(VerticaDialect, name, replacement)

    for name in _VALIDATED_METHODS:
        method = getattr(VerticaDialect, name, None)
        if method is None or getattr(method, _PATCHED_ATTR, False):
            continue
        setattr(VerticaDialect, name, _validate_reflection_names(method))

    for name in _MULTI_METHODS:
        default = getattr(DefaultDialect, name)
        if getattr(VerticaDialect, name, None) is not default:
            setattr(VerticaDialect, name, default)

    method = getattr(VerticaDialect, "_get_column_info", None)
    if method is not None and not getattr(method, _PATCHED_ATTR, False):
        VerticaDialect._get_column_info = _with_sequence_mapping(method)


monkeypatch_dialect()
