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
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import registry
from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite
from sqlalchemy.engine import Connection, Engine, reflection
from sqlalchemy.exc import NoSuchTableError
from sqlalchemy.pool import StaticPool

from superset.db_engine_specs.postgres import PostgresBaseEngineSpec
from superset.db_engine_specs.vertica import VerticaEngineSpec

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


class _FakeReflectionMethods:
    """
    Reflection methods with the signatures of sqlalchemy-vertica-python 0.6.3.
    Each records the names it was called with.
    """

    calls: list[tuple[str, tuple[Any, ...]]] = []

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

    VerticaDialect.calls = []
    package = python_types.ModuleType("sqla_vertica_python")
    module = python_types.ModuleType("sqla_vertica_python.vertica_python")
    module.VerticaDialect = VerticaDialect  # type: ignore[attr-defined]
    package.vertica_python = module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sqla_vertica_python", package)
    monkeypatch.setitem(sys.modules, "sqla_vertica_python.vertica_python", module)
    registry.register(
        FAKE_DIALECT_NAME, "sqla_vertica_python.vertica_python", "VerticaDialect"
    )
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
    expected = NoSuchTableError if param == "table_name" else ValueError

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
    with pytest.raises(ValueError, match="Invalid schema name"):
        inspector.get_table_names(schema="it's")
    assert inspector.get_pk_constraint("t", schema="s")["name"] is None


def test_monkeypatch_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    dialect = _install_fake_dialect(monkeypatch)
    from superset.db_engine_specs.vertica import monkeypatch_dialect

    monkeypatch_dialect()
    patched = {
        name: getattr(dialect, name)
        for name in ("has_table", "has_schema", "has_sequence", *VALIDATED_METHODS)
    }
    monkeypatch_dialect()

    for name, method in patched.items():
        assert getattr(dialect, name) is method
    with pytest.raises(NoSuchTableError):
        dialect().get_columns(None, "it's")
    assert dialect.calls == []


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
