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
import importlib
import sys
import types as python_types
from typing import Any, Optional

import pytest
from sqlalchemy import create_engine, inspect, MetaData, Table, text
from sqlalchemy.dialects import registry
from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite
from sqlalchemy.engine import Connection, Engine, reflection
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.exc import NoSuchTableError, OperationalError, SQLAlchemyError
from sqlalchemy.pool import StaticPool

from superset.db_engine_specs.postgres import PostgresBaseEngineSpec
from superset.db_engine_specs.vertica import (
    InvalidSchemaNameError,
    VerticaEngineSpec,
)
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType

FAKE_DIALECT_NAME = "fakevertica"

# Reflection methods the shim validates, with the positional arguments (after
# ``connection``) used to call them.
VALIDATED_METHODS = {
    "get_columns": ("table_name", "schema"),
    "get_table_comment": ("table_name", "schema"),
    "get_table_names": ("schema",),
    "get_view_names": ("schema",),
    "get_pk_constraint": ("table_name", "schema"),
    "get_unique_constraints": ("table_name", "schema"),
    "get_check_constraints": ("table_name", "schema"),
}

INVALID_NAMES = ["it's", "back\\slash"]

MULTI_METHODS = (
    "get_multi_columns",
    "get_multi_pk_constraint",
    "get_multi_foreign_keys",
    "get_multi_indexes",
    "get_multi_unique_constraints",
    "get_multi_check_constraints",
    "get_multi_table_comment",
    "get_multi_table_options",
)


class _FakeReflectionMethods:
    """
    Reflection methods with the signatures of sqlalchemy-vertica-python 0.6.3.
    Each records the names it was called with.
    """

    calls: list[tuple[str, tuple[Any, ...]]] = []

    # 0.6.3 inherits these from ``PGDialect``, whose versions query ``pg_catalog``
    def _pg_multi_method(self, *args: Any, **kw: Any) -> Any:
        raise AssertionError("PGDialect get_multi_* method called")

    get_multi_columns = _pg_multi_method
    get_multi_pk_constraint = _pg_multi_method
    get_multi_foreign_keys = _pg_multi_method
    get_multi_indexes = _pg_multi_method
    get_multi_unique_constraints = _pg_multi_method
    get_multi_check_constraints = _pg_multi_method
    get_multi_table_comment = _pg_multi_method
    get_multi_table_options = _pg_multi_method

    def _record(self, method: str, *args: Any) -> list[Any]:
        self.calls.append((method, args))
        return []

    @reflection.cache
    def get_columns(
        self,
        connection: Connection,
        table_name: str,
        schema: Optional[str] = None,
        **kw: Any,
    ) -> list[Any]:
        return self._record("get_columns", table_name, schema)

    @reflection.cache
    def get_table_comment(
        self,
        connection: Connection,
        table_name: str,
        schema: Optional[str] = None,
        **kw: Any,
    ) -> dict[str, Any]:
        self._record("get_table_comment", table_name, schema)
        return {"text": None}

    @reflection.cache
    def get_table_names(
        self, connection: Connection, schema: Optional[str] = None, **kw: Any
    ) -> list[Any]:
        return self._record("get_table_names", schema)

    @reflection.cache
    def get_view_names(
        self, connection: Connection, schema: Optional[str] = None, **kw: Any
    ) -> list[Any]:
        return self._record("get_view_names", schema)

    @reflection.cache
    def get_pk_constraint(
        self,
        connection: Connection,
        table_name: str,
        schema: Optional[str] = None,
        **kw: Any,
    ) -> dict[str, Any]:
        self._record("get_pk_constraint", table_name, schema)
        return {"constrained_columns": [], "name": None}

    @reflection.cache
    def get_unique_constraints(
        self,
        connection: Connection,
        table_name: str,
        schema: Optional[str] = None,
        **kw: Any,
    ) -> list[Any]:
        return self._record("get_unique_constraints", table_name, schema)

    @reflection.cache
    def get_check_constraints(
        self,
        connection: Connection,
        table_name: str,
        schema: Optional[str] = None,
        **kw: Any,
    ) -> list[Any]:
        return self._record("get_check_constraints", table_name, schema)


def _install_fake_dialect(monkeypatch: pytest.MonkeyPatch) -> type[Any]:
    """
    Install a stand-in for ``sqla_vertica_python.vertica_python`` in
    ``sys.modules`` and return its (not yet patched) dialect class.

    The ``has_*`` methods copy the signatures of sqlalchemy-vertica-python 0.6.3,
    which take no ``**kw``. The dialect runs on SQLite so that
    ``sqlalchemy.inspect()`` can open a real connection.
    """

    class VerticaDialect(_FakeReflectionMethods, SQLiteDialect_pysqlite):
        name = FAKE_DIALECT_NAME
        supports_statement_cache = True

        def _get_default_schema_name(self, connection: Connection) -> str:
            return "public"

        def has_schema(self, connection: Connection, schema: str) -> bool:
            return schema == "s"

        def has_table(
            self,
            connection: Connection,
            table_name: str,
            schema: Optional[str] = None,
        ) -> bool:
            return table_name == "t"

        def has_sequence(
            self,
            connection: Connection,
            sequence_name: str,
            schema: Optional[str] = None,
        ) -> bool:
            return sequence_name == "seq"

        def _get_column_info(
            self,
            name: str,
            data_type: str,
            is_nullable: bool,
            default: Optional[str],
            is_identity: bool,
            is_primary_key: bool,
            sequence: Any,
        ) -> dict[str, Any]:
            # same parameters as 0.6.3, which calls ``dict(sequence)``: fine for
            # the mapping SQLAlchemy 1.4 rows were, an error for a 2.0 ``Row``
            info: dict[str, Any] = {"name": name, "type": data_type}
            if sequence:
                info["autoincrement"] = True
                info["sequence"] = dict(sequence)
            return info

    VerticaDialect.calls = []
    package = python_types.ModuleType("sqla_vertica_python")
    module = python_types.ModuleType("sqla_vertica_python.vertica_python")
    module.VerticaDialect = VerticaDialect  # type: ignore[attr-defined]
    package.vertica_python = module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sqla_vertica_python", package)
    monkeypatch.setitem(sys.modules, "sqla_vertica_python.vertica_python", module)
    # set through monkeypatch so the registration is undone on teardown
    monkeypatch.setitem(registry.impls, FAKE_DIALECT_NAME, lambda: VerticaDialect)
    return VerticaDialect


def _catalog_engine() -> Engine:
    """
    An engine for the fake dialect whose SQLite database has a ``v_catalog``
    schema with the catalog tables the ``has_*`` queries read.
    """
    engine = create_engine(f"{FAKE_DIALECT_NAME}://", poolclass=StaticPool)
    with engine.begin() as conn:
        conn.execute(text("ATTACH DATABASE ':memory:' AS v_catalog"))
        conn.execute(text("CREATE TABLE v_catalog.schemata (schema_name TEXT)"))
        conn.execute(
            text(
                "CREATE TABLE v_catalog.all_tables (schema_name TEXT, table_name TEXT)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE v_catalog.sequences "
                "(sequence_schema TEXT, sequence_name TEXT)"
            )
        )
        conn.execute(text("INSERT INTO v_catalog.schemata VALUES ('s'), ('it''s')"))
        conn.execute(
            text(
                "INSERT INTO v_catalog.all_tables VALUES "
                "('public', 't'), ('s', 'other'), ('s', 'it''s')"
            )
        )
        conn.execute(text("INSERT INTO v_catalog.sequences VALUES ('public', 'seq')"))
    return engine


def test_has_table_fails_without_monkeypatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    SQLAlchemy 2.0's ``Inspector.has_table()`` passes ``info_cache`` to the
    dialect, which the unpatched 0.6.3 signature rejects.
    """
    _install_fake_dialect(monkeypatch)
    inspector = inspect(create_engine(f"{FAKE_DIALECT_NAME}://"))

    with pytest.raises(TypeError, match="info_cache"):
        inspector.has_table("t")
    with pytest.raises(TypeError, match="info_cache"):
        inspector.has_schema("s")


def test_monkeypatch_fixes_inspector_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()
    inspector = inspect(_catalog_engine())

    assert inspector.has_table("t") is True
    assert inspector.has_table("t", schema="s") is False
    assert inspector.has_table("other", schema="s") is True
    assert inspector.has_table("missing") is False
    assert inspector.has_schema("s") is True
    assert inspector.has_schema("missing") is False
    assert inspector.has_sequence("seq") is True
    assert inspector.has_sequence("missing") is False


def test_has_methods_use_bound_parameters(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    The replacement ``has_*`` methods pass names as bound parameters, so the
    SQL text never contains the names themselves.
    """
    dialect = _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()
    name = 'odd"name; --'
    statements: list[Any] = []

    class RecordingConnection:
        def execute(self, statement: Any) -> Any:
            statements.append(statement)
            return python_types.SimpleNamespace(scalar=lambda: 0)

    conn = RecordingConnection()
    instance = dialect()
    instance.has_schema(conn, name, info_cache={})
    instance.has_table(conn, name, name, info_cache={})
    instance.has_sequence(conn, name, name, info_cache={})

    assert len(statements) == 3
    for statement in statements:
        assert name not in statement.text
        assert all(bind.value == name for bind in statement._bindparams.values())
    assert set(statements[0]._bindparams) == {"schema"}
    assert set(statements[1]._bindparams) == {"schema", "table_name"}
    assert set(statements[2]._bindparams) == {"schema", "sequence_name"}


@pytest.mark.parametrize("name", INVALID_NAMES)
def test_has_methods_report_invalid_names_as_missing(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """
    ``has_table``/``has_schema`` refuse the same names the reflection methods do,
    so a table the reflection methods can't read is reported as missing rather
    than present. The catalog holds a schema and a table named ``it's``.
    """
    _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()
    inspector = inspect(_catalog_engine())

    assert inspector.has_table(name, schema="s") is False
    assert inspector.has_table("t", schema=name) is False
    assert inspector.has_schema(name) is False
    with pytest.raises(NoSuchTableError):
        inspector.get_columns(name, schema="s")


@pytest.mark.parametrize(
    "method,param",
    [
        (method, param)
        for method, params in VALIDATED_METHODS.items()
        for param in params
    ],
)
@pytest.mark.parametrize("name", INVALID_NAMES)
def test_reflection_methods_refuse_invalid_names(
    monkeypatch: pytest.MonkeyPatch, method: str, param: str, name: str
) -> None:
    dialect = _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()
    params = VALIDATED_METHODS[method]
    values = {"table_name": "t", "schema": "s", param: name}
    args = [values[p] for p in params]
    expected = NoSuchTableError if param == "table_name" else InvalidSchemaNameError

    with pytest.raises(expected):
        getattr(dialect(), method)(None, *args, info_cache={})
    # also when passed by keyword
    with pytest.raises(expected):
        getattr(dialect(), method)(
            None, info_cache={}, **dict(zip(params, args, strict=True))
        )
    assert dialect.calls == []


@pytest.mark.parametrize("method", VALIDATED_METHODS)
def test_reflection_methods_accept_valid_names(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    dialect = _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()
    values = {"table_name": "my_table", "schema": "my schema"}
    args = tuple(values[p] for p in VALIDATED_METHODS[method])

    getattr(dialect(), method)(None, *args, info_cache={})
    getattr(dialect(), method)(None, *args[:1])  # schema left as default

    assert dialect.calls == [
        (method, args),
        (method, args[:1] + (None,) * (len(args) - 1)),
    ]


def test_reflection_names_are_validated_through_the_inspector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()
    inspector = inspect(create_engine(f"{FAKE_DIALECT_NAME}://"))

    with pytest.raises(NoSuchTableError):
        inspector.get_columns("it's", schema="s")
    with pytest.raises(InvalidSchemaNameError, match="Invalid schema name"):
        inspector.get_table_names(schema="it's")
    assert inspector.get_pk_constraint("t", schema="s")["name"] is None


def test_invalid_schema_name_error_is_a_sqlalchemy_error() -> None:
    """
    The table metadata endpoints turn ``SQLAlchemyError`` into a 422, so a
    refused schema name gets the same response as a refused table name.
    """
    assert issubclass(InvalidSchemaNameError, SQLAlchemyError)


def test_fake_dialect_registration_is_undone() -> None:
    with pytest.MonkeyPatch.context() as mp:
        _install_fake_dialect(mp)
        assert FAKE_DIALECT_NAME in registry.impls
    assert FAKE_DIALECT_NAME not in registry.impls


def test_monkeypatch_uses_single_table_multi_reflection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    0.6.3 inherits the ``get_multi_*`` methods from ``PGDialect``, which query
    ``pg_catalog``. The shim points them at ``DefaultDialect``'s, which call the
    (validated) single-table methods.
    """
    dialect = _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()

    for name in MULTI_METHODS:
        assert getattr(dialect, name) is getattr(DefaultDialect, name)


def test_monkeypatch_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    dialect = _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()
    patched = {
        name: getattr(dialect, name)
        for name in (
            "has_table",
            "has_schema",
            "has_sequence",
            "_get_column_info",
            *VALIDATED_METHODS,
            *MULTI_METHODS,
        )
        if hasattr(dialect, name)
    }
    monkeypatch_dialect()

    for name, method in patched.items():
        assert getattr(dialect, name) is method
    with pytest.raises(NoSuchTableError):
        dialect().get_columns(None, "it's")
    assert dialect.calls == []


def test_monkeypatch_maps_identity_sequence_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    An IDENTITY column's ``sequence`` arrives as a SQLAlchemy 2.0 ``Row``, which
    ``dict()`` rejects. The shim hands the driver a mapping instead, so the path
    is covered here without the real driver installed.
    """
    dialect = _install_fake_dialect(monkeypatch)
    unpatched = dialect._get_column_info
    engine = create_engine(f"{FAKE_DIALECT_NAME}://", poolclass=StaticPool)
    with engine.connect() as conn:
        sequence = conn.execute(
            text("SELECT 't_seq' AS name, 1 AS start, 1 AS increment")
        ).one()
    args = ("id", "int", False, None, True, True)

    with pytest.raises(ValueError, match="dictionary update sequence"):
        unpatched(engine.dialect, *args, sequence=sequence)

    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()

    info = engine.dialect._get_column_info(*args, sequence=sequence)
    assert info["autoincrement"] is True
    assert info["sequence"] == {"name": "t_seq", "start": 1, "increment": 1}
    # a column without a sequence is passed through untouched
    assert "sequence" not in engine.dialect._get_column_info(*args, None)
    # the sequence may also be passed positionally
    positional = engine.dialect._get_column_info(*args, sequence)
    assert positional["sequence"] == info["sequence"]


def test_monkeypatch_replaces_has_methods_that_take_kwargs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    A driver release whose ``has_table`` already takes ``**kw`` still gets the
    bound-parameter version.
    """
    dialect = _install_fake_dialect(monkeypatch)

    def has_table(
        self: Any,
        connection: Connection,
        table_name: str,
        schema: Optional[str] = None,
        **kw: Any,
    ) -> bool:
        return True

    monkeypatch.setattr(dialect, "has_table", has_table)
    from superset.db_engine_specs.vertica import _has_table, monkeypatch_dialect

    monkeypatch_dialect()

    assert dialect.has_table is _has_table


def test_monkeypatch_is_applied_at_import_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_dialect(monkeypatch)
    monkeypatch.delitem(sys.modules, "superset.db_engine_specs.vertica")
    importlib.import_module("superset.db_engine_specs.vertica")

    inspector = inspect(_catalog_engine())
    assert inspector.has_table("t") is True
    with pytest.raises(NoSuchTableError):
        inspector.get_columns("it's")


def test_monkeypatch_is_a_noop_without_the_driver_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "sqla_vertica_python", None)
    monkeypatch.setitem(sys.modules, "sqla_vertica_python.vertica_python", None)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()  # should not raise


def test_vertica_properties() -> None:
    assert VerticaEngineSpec.engine == "vertica"
    assert VerticaEngineSpec.engine_name == "Vertica"
    assert issubclass(VerticaEngineSpec, PostgresBaseEngineSpec)
    assert VerticaEngineSpec._extended_aggregations == {}


def test_vertica_metadata() -> None:
    metadata = VerticaEngineSpec.metadata
    assert "Vertica is a column-oriented analytics database" in metadata["description"]
    assert metadata["logo"] == "vertica.png"
    assert "sqlalchemy-vertica-python" in metadata["pypi_packages"]
    assert metadata["default_port"] == 5433


class _RecordingDBAPI:
    """
    A DB-API module standing in for ``vertica_python``. Its cursors record every
    statement and answer the catalog queries sqlalchemy-vertica-python sends for
    a table ``s.t`` with an IDENTITY column ``id`` and a ``name`` column.
    """

    paramstyle = "pyformat"
    Error = Exception

    # (substring of the statement, column names, rows), first match wins
    RESPONSES: list[tuple[str, list[str], list[tuple[Any, ...]]]] = [
        ("version()", ["version"], [("Vertica Analytic Database v12.0.4-0",)]),
        ("current_schema()", ["current_schema"], [("public",)]),
        ("isolation level", ["level"], [("read committed",)]),
        ("v_catalog.primary_keys", ["column_name"], [("id",)]),
        (
            "v_catalog.columns",
            [
                "column_name",
                "data_type",
                "column_default",
                "is_nullable",
                "is_identity",
                "ordinal_position",
            ],
            [
                ("id", "int", None, False, True, 1),
                ("name", "varchar(80)", None, True, False, 2),
            ],
        ),
        ("v_catalog.sequences", ["name", "start", "increment"], [("t_seq", 1, 1)]),
        ("v_catalog.comments", ["comment"], [(None,)]),
        ("constraint_type = 'p'", ["id", "name", "column_name"], [(1, "pk", "id")]),
    ]

    def __init__(self) -> None:
        self.statements: list[str] = []

    def connect(self, *args: Any, **kwargs: Any) -> "_RecordingConnection":
        return _RecordingConnection(self)


class _RecordingCursor:
    rowcount = -1
    arraysize = 1

    def __init__(self, dbapi: _RecordingDBAPI) -> None:
        self._dbapi = dbapi
        self._rows: list[tuple[Any, ...]] = []
        self.description: Any = None

    def execute(self, statement: str, parameters: Any = None) -> None:
        self._dbapi.statements.append(statement)
        # anything else gets an empty result
        columns, self._rows = ["value"], []
        for fragment, response_columns, rows in self._dbapi.RESPONSES:
            if fragment in statement:
                columns, self._rows = response_columns, list(rows)
                break
        self.description = [(c, None, None, None, None, None, None) for c in columns]

    def fetchone(self) -> Any:
        return self._rows.pop(0) if self._rows else None

    def fetchmany(self, size: int | None = None) -> list[Any]:
        size = size or self.arraysize
        rows, self._rows = self._rows[:size], self._rows[size:]
        return rows

    def fetchall(self) -> list[Any]:
        rows, self._rows = self._rows, []
        return rows

    def close(self) -> None:
        pass


class _RecordingConnection:
    def __init__(self, dbapi: _RecordingDBAPI) -> None:
        self._dbapi = dbapi

    def cursor(self) -> _RecordingCursor:
        return _RecordingCursor(self._dbapi)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.fixture
def real_vertica_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Engine, _RecordingDBAPI]:
    """
    An engine for the real sqlalchemy-vertica-python dialect (when installed)
    over a recording DB-API, with the shim applied.
    """
    driver = pytest.importorskip("sqla_vertica_python.vertica_python")
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    # the dialect's entry point is missing when the package is only importable
    monkeypatch.setitem(
        registry.impls, "vertica.vertica_python", lambda: driver.VerticaDialect
    )

    monkeypatch_dialect()
    dbapi = _RecordingDBAPI()
    engine = create_engine(
        "vertica+vertica_python://user@host/db",
        module=dbapi,
        poolclass=StaticPool,
    )
    return engine, dbapi


def test_real_driver_autoload_reads_v_catalog(
    real_vertica_engine: tuple[Engine, _RecordingDBAPI],
) -> None:
    """
    ``Table(autoload_with=)`` (what ``Database.get_table`` does) reflects the
    table through the dialect's ``v_catalog`` queries, not ``pg_catalog``.
    """
    engine, dbapi = real_vertica_engine

    table = Table("t", MetaData(), schema="s", autoload_with=engine)

    assert [column.name for column in table.columns] == ["id", "name"]
    assert table.columns["id"].primary_key
    assert not any("pg_catalog" in statement for statement in dbapi.statements)


def test_real_driver_get_columns_with_identity_column(
    real_vertica_engine: tuple[Engine, _RecordingDBAPI],
) -> None:
    engine, _ = real_vertica_engine

    columns = inspect(engine).get_columns("t", schema="s")

    assert [column["name"] for column in columns] == ["id", "name"]
    assert columns[0]["autoincrement"] is True
    assert columns[0]["sequence"] == {"name": "t_seq", "start": 1, "increment": 1}
    assert "sequence" not in columns[1]


def test_real_driver_refuses_invalid_names(
    real_vertica_engine: tuple[Engine, _RecordingDBAPI],
) -> None:
    engine, dbapi = real_vertica_engine
    inspector = inspect(engine)
    dbapi.statements.clear()

    with pytest.raises(NoSuchTableError):
        Table("it's", MetaData(), schema="s", autoload_with=engine)
    with pytest.raises(InvalidSchemaNameError):
        Table("t", MetaData(), schema="it's", autoload_with=engine)
    with pytest.raises(NoSuchTableError):
        inspector.get_columns("it's", schema="s")
    assert not any("it's" in statement for statement in dbapi.statements)


# What vertica-python raises when the server rejects a login: the server's
# startup error fields, joined by the driver.
VERTICA_LOGIN_FAILURE = (
    "Severity: FATAL, Message: Invalid username or password, "
    "Sqlstate: 28000, Error Code: 3781"
)

ACCESS_DENIED = SupersetError(
    message="Either the username or the password is incorrect.",
    error_type=SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
    level=ErrorLevel.ERROR,
    extra={
        "engine_name": "Vertica",
        "invalid": ["username", "password"],
        "issue_codes": [
            {
                "code": 1014,
                "message": "Issue 1014 - Either the username or the password is wrong.",
            },
            {
                "code": 1015,
                "message": "Issue 1015 - Either the database is spelled incorrectly "
                "or does not exist.",
            },
        ],
    },
)


def test_vertica_login_failure_is_mapped() -> None:
    """
    A login rejected by the server is reported as an access-denied error rather
    than a generic database engine error.
    """
    ex = OperationalError(
        "statement",
        {},
        Exception(f"(vertica_python.errors.ConnectionError) {VERTICA_LOGIN_FAILURE}"),
    )

    assert VerticaEngineSpec.extract_errors(ex) == [ACCESS_DENIED]


def test_vertica_login_failure_from_real_driver_error() -> None:
    """
    The message vertica-python builds from the server's error response, as raised
    by the driver and wrapped by SQLAlchemy, is mapped.
    """
    errors = pytest.importorskip("vertica_python.errors")
    error_response = pytest.importorskip(
        "vertica_python.vertica.messages.backend_messages.error_response"
    )
    response = error_response.ErrorResponse(
        b"SFATAL\x00C28000\x00MInvalid username or password\x00V3781\x00\x00"
    )
    assert response.error_message() == VERTICA_LOGIN_FAILURE

    ex = OperationalError(
        "statement", {}, errors.ConnectionError(response.error_message())
    )

    assert VerticaEngineSpec.extract_errors(ex) == [ACCESS_DENIED]


def test_vertica_other_connection_errors_stay_generic() -> None:
    """
    Errors that are not a login failure, such as an expired password, are not
    reported as incorrect credentials.
    """
    ex = Exception("The password for user alice has expired")

    errors = VerticaEngineSpec.extract_errors(ex)

    assert [error.error_type for error in errors] == [
        SupersetErrorType.GENERIC_DB_ENGINE_ERROR
    ]


def test_vertica_keeps_inherited_postgres_errors() -> None:
    """
    The mappings inherited from the Postgres spec still apply.
    """
    for regex in PostgresBaseEngineSpec.custom_errors:
        assert regex in VerticaEngineSpec.custom_errors
