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


from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.engine.default import DefaultDialect

from superset.db_engine_specs import (
    _dialect_entry_point_retry_at,
    _failed_dialect_entry_points,
    get_available_engine_specs,
)


@pytest.fixture(autouse=True)
def reset_failed_dialect_entry_points() -> Any:
    _failed_dialect_entry_points.clear()
    _dialect_entry_point_retry_at.clear()
    yield
    _failed_dialect_entry_points.clear()
    _dialect_entry_point_retry_at.clear()


def test_get_available_engine_specs(mocker: MockerFixture) -> None:
    """
    get_available_engine_specs should return all engine specs
    """
    from superset.db_engine_specs.databricks import (
        DatabricksHiveEngineSpec,
        DatabricksNativeEngineSpec,
        DatabricksODBCEngineSpec,
    )

    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter(
            [
                DatabricksHiveEngineSpec,
                DatabricksNativeEngineSpec,
                DatabricksODBCEngineSpec,
            ]
        ),
    )

    assert list(get_available_engine_specs().keys()) == [
        DatabricksHiveEngineSpec,
        DatabricksNativeEngineSpec,
        DatabricksODBCEngineSpec,
    ]


def test_get_available_engine_specs_skips_malformed_dialect_entry_point(
    mocker: MockerFixture,
) -> None:
    """
    A third-party ``sqlalchemy.dialects`` entry point that loads successfully but
    does not resolve to a usable dialect (e.g. a module with no ``name`` or a
    named class that does not implement the dialect contract) must be skipped.

    Regression test: an unguarded ``dialect.name`` there aborted the whole
    enumeration with ``AttributeError``, which 500s every page that builds the
    bootstrap payload (e.g. ``/welcome/``), not just that one connector.
    """
    import types

    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([]),
    )

    malformed_ep = mocker.MagicMock()
    malformed_ep.name = "bogus"
    malformed_ep.value = "bogus_pkg:base"
    # ``ep.load()`` returns a module (no ``name`` attribute), as a real
    # ``name = pkg:submodule`` entry point would.
    malformed_ep.load.return_value = types.ModuleType("bogus_pkg.base")

    named_but_invalid_ep = mocker.MagicMock()
    named_but_invalid_ep.name = "named_bogus"
    named_but_invalid_ep.value = "bogus_pkg:NamedButInvalidDialect"
    named_but_invalid_ep.load.return_value = type(
        "NamedButInvalidDialect",
        (),
        {"name": "bogus", "driver": "bogus"},
    )

    def entry_points(group: str) -> list[object]:
        return (
            [malformed_ep, named_but_invalid_ep]
            if group == "sqlalchemy.dialects"
            else []
        )

    mocker.patch(
        "superset.db_engine_specs.entry_points",
        side_effect=entry_points,
    )
    warning = mocker.patch("superset.db_engine_specs.logger.warning")

    # Must not raise (previously ``AttributeError`` on ``dialect.name``).
    available = get_available_engine_specs()

    assert isinstance(available, dict)
    # The malformed entry point is skipped with a warning that identifies it.
    assert any("bogus" in str(call) for call in warning.call_args_list)
    assert any("named_bogus" in str(call) for call in warning.call_args_list)


def test_get_available_engine_specs_keeps_valid_third_party_dialect(
    mocker: MockerFixture,
) -> None:
    """A valid SQLAlchemy 2.0-style dialect is included without calling dbapi()."""
    import sqlalchemy.dialects

    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    class ValidDialect(DefaultDialect):
        name = "sqlite"
        driver = "valid_driver"

    mocker.patch.object(sqlalchemy.dialects, "__all__", [])
    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([SqliteEngineSpec]),
    )
    entry_point = mocker.MagicMock()
    entry_point.load.return_value = ValidDialect
    mocker.patch(
        "superset.db_engine_specs.entry_points",
        return_value=[entry_point],
    )

    available = get_available_engine_specs()

    assert available[SqliteEngineSpec] == {"valid_driver"}


def test_get_available_engine_specs_supports_sqlalchemy_2_native_dialect(
    mocker: MockerFixture,
) -> None:
    """A native SQLAlchemy 2 dialect is discovered through import_dbapi()."""
    import sqlalchemy.dialects

    from superset.db_engine_specs.mysql import MySQLEngineSpec

    class ValidDialect(DefaultDialect):
        driver = "mysqldb"

        @classmethod
        def import_dbapi(cls) -> object:
            return object()

    mocker.patch.object(sqlalchemy.dialects, "__all__", ["mysql"])
    mocker.patch.object(
        sqlalchemy.dialects.registry,
        "load",
        return_value=ValidDialect,
    )
    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([MySQLEngineSpec]),
    )
    mocker.patch(
        "superset.db_engine_specs.entry_points",
        return_value=[],
    )

    available = get_available_engine_specs()

    assert available[MySQLEngineSpec] == {"mysqldb"}


def test_get_available_engine_specs_restores_compiler_operators(
    mocker: MockerFixture,
) -> None:
    """
    A third-party ``sqlalchemy.dialects`` entry point that mutates SQLAlchemy's
    shared, process-global ``compiler.OPERATORS`` mapping on import (as
    ``sqlalchemy-monetdb`` does, in place, rather than subclassing) must not be
    allowed to leak that change into every other dialect for the rest of the
    process.

    Regression test: enumerating a real "monetdb" entry point here (to build the
    "available databases" list) silently changed ``!=`` rendering to ``<>`` for
    postgres/mysql/sqlite/etc. too, for the remainder of the process.
    """
    from sqlalchemy.sql import compiler as sqla_compiler, operators

    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([]),
    )

    pristine = dict(sqla_compiler.OPERATORS)
    assert pristine[operators.ne] != " <> "

    class MisbehavingDialect(DefaultDialect):
        name = "misbehaving"
        driver = "misbehaving_driver"

    def load_and_mutate_globally() -> type[MisbehavingDialect]:
        # Mirrors sqlalchemy-monetdb's `base.py`: grabs a reference to the
        # shared dict (not a copy) and mutates it in place.
        sqla_compiler.OPERATORS[operators.ne] = " <> "
        return MisbehavingDialect

    entry_point = mocker.MagicMock()
    entry_point.name = "misbehaving"
    entry_point.load.side_effect = load_and_mutate_globally
    mocker.patch(
        "superset.db_engine_specs.entry_points",
        return_value=[entry_point],
    )

    try:
        get_available_engine_specs()
        assert sqla_compiler.OPERATORS[operators.ne] == pristine[operators.ne]
    finally:
        sqla_compiler.OPERATORS.clear()
        sqla_compiler.OPERATORS.update(pristine)


@pytest.mark.parametrize("rebind", [True, False], ids=["rebind", "in_place"])
def test_get_available_engine_specs_restores_reserved_words(
    mocker: MockerFixture,
    rebind: bool,
) -> None:
    """
    A third-party ``sqlalchemy.dialects`` entry point that replaces or extends
    SQLAlchemy's shared ``IdentifierPreparer.reserved_words`` set on import (as
    ``kylinpy`` does) must not change identifier quoting for other dialects.

    Regression test: enumerating such an entry point made every dialect relying
    on the generic reserved words quote ordinary column names like ``name``,
    turning them into case-sensitive identifiers that no longer match columns
    on case-folding databases.
    """
    import sqlalchemy as sa
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.sql import compiler as sqla_compiler

    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([]),
    )

    preparer_cls = sqla_compiler.IdentifierPreparer
    pristine_object = preparer_cls.reserved_words
    pristine_words = set(pristine_object)
    assert "name" not in pristine_words

    table = sa.table("t", sa.column("name"), sa.column("user"))
    query = sa.select(table.c.name, table.c.user)

    def render() -> tuple[str, str]:
        return (
            str(query.compile(dialect=DefaultDialect())),
            str(query.compile(dialect=postgresql.dialect())),
        )

    expected = render()
    assert "t.name" in expected[0]

    class MisbehavingDialect(DefaultDialect):
        name = "misbehaving"
        driver = "misbehaving_driver"

    def load_and_mutate_globally() -> type[MisbehavingDialect]:
        if rebind:
            # Mirrors kylinpy's ``sqla_dialect.py``: rebinds the attribute on
            # the shared base class from inside a subclass body.
            preparer_cls.reserved_words = {"name", "NAME"}
        preparer_cls.reserved_words.update({"name", "__timestamp"})
        return MisbehavingDialect

    entry_point = mocker.MagicMock()
    entry_point.name = "misbehaving"
    entry_point.load.side_effect = load_and_mutate_globally
    mocker.patch(
        "superset.db_engine_specs.entry_points",
        return_value=[entry_point],
    )

    try:
        get_available_engine_specs()
        assert preparer_cls.reserved_words is pristine_object
        assert preparer_cls.reserved_words == pristine_words
        assert sqla_compiler.RESERVED_WORDS == pristine_words
        assert render() == expected
    finally:
        preparer_cls.reserved_words = pristine_object
        pristine_object.clear()
        pristine_object.update(pristine_words)


def test_get_available_engine_specs_restore_never_empties_shared_state(
    mocker: MockerFixture,
) -> None:
    """
    Restoring the shared compiler state after a misbehaving dialect loads must
    not transiently empty ``compiler.OPERATORS`` or the shared reserved-word
    set, since another thread may be compiling SQL at the same time.
    """
    from sqlalchemy.sql import compiler as sqla_compiler

    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([]),
    )

    pristine_words = set(sqla_compiler.IdentifierPreparer.reserved_words)
    pristine_operators = dict(sqla_compiler.OPERATORS)

    class NoDropSet(set):  # type: ignore[type-arg]
        def clear(self) -> None:
            raise AssertionError("reserved words were emptied")

        def difference_update(self, *others: Any) -> None:
            for other in others:
                assert not pristine_words & set(other)
            super().difference_update(*others)

    class NoDropDict(dict):  # type: ignore[type-arg]
        def clear(self) -> None:
            raise AssertionError("operators were emptied")

        def pop(self, key: Any, *args: Any) -> Any:
            assert key not in pristine_operators
            return super().pop(key, *args)

    words = NoDropSet(pristine_words)
    operators = NoDropDict(pristine_operators)
    mocker.patch.object(sqla_compiler.IdentifierPreparer, "reserved_words", words)
    mocker.patch.object(sqla_compiler, "OPERATORS", operators)

    changed_operator = next(iter(pristine_operators))
    removed_word = next(iter(pristine_words))

    class MisbehavingDialect(DefaultDialect):
        name = "misbehaving"
        driver = "misbehaving_driver"

    def load_and_mutate_globally() -> type[MisbehavingDialect]:
        words.add("name")
        words.discard(removed_word)
        operators["extra"] = " EXTRA "
        operators[changed_operator] = " CHANGED "
        return MisbehavingDialect

    entry_point = mocker.MagicMock()
    entry_point.name = "misbehaving"
    entry_point.load.side_effect = load_and_mutate_globally
    mocker.patch(
        "superset.db_engine_specs.entry_points",
        return_value=[entry_point],
    )

    get_available_engine_specs()

    assert set(words) == pristine_words
    assert dict(operators) == pristine_operators


@pytest.mark.parametrize(
    "app",
    [{"DBS_AVAILABLE_DENYLIST": {"databricks": {"pyhive", "pyodbc"}}}],
    indirect=True,
)
def test_get_available_engine_specs_with_denylist(mocker: MockerFixture) -> None:
    """
    The denylist removes items from the db engine spec list
    """
    from superset.db_engine_specs.databricks import (
        DatabricksHiveEngineSpec,
        DatabricksNativeEngineSpec,
        DatabricksODBCEngineSpec,
    )

    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter(
            [
                DatabricksHiveEngineSpec,
                DatabricksNativeEngineSpec,
                DatabricksODBCEngineSpec,
            ]
        ),
    )
    available = get_available_engine_specs()
    assert list(available.keys()) == [DatabricksNativeEngineSpec]


@pytest.mark.parametrize(
    "app",
    [
        {"DBS_AVAILABLE_DENYLIST": {"databricks": {"databricks-sql-python"}}},
        {"DBS_AVAILABLE_DENYLIST": {"databricks": {"databricks"}}},
    ],
    indirect=True,
)
def test_databricks_default_driver_denylist_keeps_legacy_name(
    mocker: MockerFixture,
) -> None:
    """Either name for the native Databricks driver hides its connection option."""
    from superset.db_engine_specs.databricks import DatabricksPythonConnectorEngineSpec

    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([DatabricksPythonConnectorEngineSpec]),
    )

    assert DatabricksPythonConnectorEngineSpec not in get_available_engine_specs()


class _MissingDBAPIDialect(DefaultDialect):
    """A native dialect whose DBAPI is not installed."""

    driver = "pyodbc"

    @classmethod
    def import_dbapi(cls) -> object:
        raise ModuleNotFoundError("No module named 'pyodbc'")


def test_get_available_engine_specs_detects_non_default_native_driver(
    mocker: MockerFixture,
) -> None:
    """
    With only pymssql installed, MSSQL is available with the pymssql driver even
    though SQLAlchemy's default ``mssql`` dialect (pyodbc) is missing.
    """
    import sqlalchemy.dialects
    from sqlalchemy.dialects.mssql.pymssql import MSDialect_pymssql

    from superset.db_engine_specs.mssql import AzureSynapseSpec, MssqlEngineSpec

    mocker.patch.object(sqlalchemy.dialects, "__all__", ["mssql"])
    mocker.patch.object(
        sqlalchemy.dialects.registry, "load", return_value=_MissingDBAPIDialect
    )
    mocker.patch.object(MSDialect_pymssql, "import_dbapi", return_value=object())
    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([MssqlEngineSpec, AzureSynapseSpec]),
    )
    mocker.patch("superset.db_engine_specs.entry_points", return_value=[])

    available = get_available_engine_specs()

    assert available[MssqlEngineSpec] == {"pymssql"}
    assert available[AzureSynapseSpec] == {"pymssql"}


def test_get_available_engine_specs_non_default_native_driver_not_installed(
    mocker: MockerFixture,
) -> None:
    """
    MSSQL has no drivers when neither pyodbc nor pymssql is installed.
    """
    import sqlalchemy.dialects
    from sqlalchemy.dialects.mssql.pymssql import MSDialect_pymssql

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    mocker.patch.object(sqlalchemy.dialects, "__all__", ["mssql"])
    mocker.patch.object(
        sqlalchemy.dialects.registry, "load", return_value=_MissingDBAPIDialect
    )
    mocker.patch.object(
        MSDialect_pymssql,
        "import_dbapi",
        side_effect=ModuleNotFoundError("No module named 'pymssql'"),
    )
    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([MssqlEngineSpec]),
    )
    mocker.patch("superset.db_engine_specs.entry_points", return_value=[])

    assert get_available_engine_specs()[MssqlEngineSpec] == set()


def test_get_available_engine_specs_only_probes_native_backends(
    mocker: MockerFixture,
) -> None:
    """
    The ``default_driver`` probe is limited to SQLAlchemy's bundled dialects:
    specs whose default driver was already detected, or whose backend is not a
    native SQLAlchemy dialect, are not probed.
    """
    import sqlalchemy.dialects

    from superset.db_engine_specs.mysql import MySQLEngineSpec
    from superset.db_engine_specs.snowflake import SnowflakeEngineSpec

    class MySQLDialect(DefaultDialect):
        driver = "mysqldb"

        @classmethod
        def import_dbapi(cls) -> object:
            return object()

    mocker.patch.object(sqlalchemy.dialects, "__all__", ["mysql"])
    mocker.patch.object(sqlalchemy.dialects.registry, "load", return_value=MySQLDialect)
    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        return_value=iter([MySQLEngineSpec, SnowflakeEngineSpec]),
    )
    mocker.patch("superset.db_engine_specs.entry_points", return_value=[])
    find_spec: MagicMock = mocker.patch("superset.db_engine_specs.find_spec")

    available = get_available_engine_specs()

    find_spec.assert_not_called()
    assert available[MySQLEngineSpec] == {"mysqldb"}
    assert available[SnowflakeEngineSpec] == set()


def test_get_available_engine_specs_skips_failed_dialect_entry_point_after_first_try(
    mocker: MockerFixture,
) -> None:
    """
    Failed imports are skipped during the retry delay; malformed declarations
    stay skipped even after the delay. Working entries load on every call.
    """
    import types

    import sqlalchemy.dialects

    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    class ValidDialect(DefaultDialect):
        name = "sqlite"
        driver = "valid_driver"

    mocker.patch.object(sqlalchemy.dialects, "__all__", [])
    mocker.patch(
        "superset.db_engine_specs.load_engine_specs",
        side_effect=lambda: iter([SqliteEngineSpec]),
    )

    clock = mocker.patch("superset.db_engine_specs.monotonic", return_value=100)
    valid_ep = mocker.MagicMock()
    valid_ep.name = "valid"
    valid_ep.value = "valid_pkg:dialect"
    valid_ep.load.return_value = ValidDialect

    broken_ep = mocker.MagicMock()
    broken_ep.name = "broken"
    broken_ep.value = "broken_pkg:dialect"
    broken_ep.load.side_effect = ImportError("missing dependency")

    malformed_ep = mocker.MagicMock()
    malformed_ep.name = "malformed"
    malformed_ep.value = "malformed_pkg:dialect"
    malformed_ep.load.return_value = types.ModuleType("malformed_pkg")

    mocker.patch(
        "superset.db_engine_specs.entry_points",
        side_effect=lambda group: (
            [broken_ep, malformed_ep, valid_ep]
            if group == "sqlalchemy.dialects"
            else []
        ),
    )
    debug = mocker.patch("superset.db_engine_specs.logger.debug")
    warning = mocker.patch("superset.db_engine_specs.logger.warning")

    available = get_available_engine_specs()

    assert available[SqliteEngineSpec] == {"valid_driver"}
    assert broken_ep.load.call_count == 1
    assert malformed_ep.load.call_count == 1
    assert valid_ep.load.call_count == 1
    assert any("broken" in str(call) for call in debug.call_args_list)
    assert any("malformed" in str(call) for call in warning.call_args_list)

    debug.reset_mock()
    warning.reset_mock()

    get_available_engine_specs()
    available = get_available_engine_specs()

    assert available[SqliteEngineSpec] == {"valid_driver"}
    assert broken_ep.load.call_count == 1
    assert malformed_ep.load.call_count == 1
    assert valid_ep.load.call_count == 3
    assert not any("broken" in str(call) for call in debug.call_args_list)
    assert not warning.called

    clock.return_value = 160
    get_available_engine_specs()
    assert broken_ep.load.call_count == 2
    assert malformed_ep.load.call_count == 1
    assert valid_ep.load.call_count == 4
    assert not warning.called

    clock.return_value = 219
    get_available_engine_specs()
    assert broken_ep.load.call_count == 2


def test_get_available_engine_specs_retries_transient_dialect_failure(
    mocker: MockerFixture,
) -> None:
    """Retry failed imports after a bounded delay without restarting the worker."""
    import sqlalchemy.dialects

    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    class RecoveringDialect(DefaultDialect):
        """A usable dialect returned after a transient import failure."""

        name = "sqlite"
        driver = "recovered_driver"

    mocker.patch.object(sqlalchemy.dialects, "__all__", [])
    mocker.patch(
        "superset.db_engine_specs.load_engine_specs", return_value=[SqliteEngineSpec]
    )
    clock = mocker.patch("superset.db_engine_specs.monotonic", return_value=100)
    entry_point = mocker.MagicMock()
    entry_point.name = "recovering"
    entry_point.value = "recovering_pkg:dialect"
    entry_point.load.side_effect = [
        RuntimeError("temporary failure"),
        RecoveringDialect,
    ]
    mocker.patch("superset.db_engine_specs.entry_points", return_value=[entry_point])

    assert get_available_engine_specs()[SqliteEngineSpec] == set()
    clock.return_value = 159
    assert get_available_engine_specs()[SqliteEngineSpec] == set()
    assert entry_point.load.call_count == 1

    clock.return_value = 160
    assert get_available_engine_specs()[SqliteEngineSpec] == {"recovered_driver"}
    assert entry_point.load.call_count == 2
    assert (entry_point.name, entry_point.value) not in _dialect_entry_point_retry_at


@pytest.mark.parametrize("retry_at", [None, 160], ids=["first_load", "expired_retry"])
def test_get_available_engine_specs_serializes_failed_dialect_loads(
    mocker: MockerFixture, retry_at: float | None
) -> None:
    """Concurrent enumerations attempt a slow failing import only once."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from time import sleep

    import sqlalchemy.dialects

    from superset.db_engine_specs.sqlite import SqliteEngineSpec

    mocker.patch.object(sqlalchemy.dialects, "__all__", [])
    mocker.patch(
        "superset.db_engine_specs.load_engine_specs", return_value=[SqliteEngineSpec]
    )
    mocker.patch("superset.db_engine_specs.app").config = {"DBS_AVAILABLE_DENYLIST": {}}
    mocker.patch(
        "superset.db_engine_specs.feature_flag_manager.is_feature_enabled",
        return_value=False,
    )
    clock = mocker.patch("superset.db_engine_specs.monotonic", return_value=160)
    entry_point = mocker.MagicMock()
    entry_point.name = "slow_broken"
    entry_point.value = "slow_broken_pkg:dialect"
    key = (entry_point.name, entry_point.value)
    if retry_at is not None:
        _dialect_entry_point_retry_at[key] = retry_at

    def slow_failure() -> None:
        """Keep the import in flight while concurrent callers check the cache."""
        sleep(0.2)
        raise RuntimeError("temporary failure")

    entry_point.load.side_effect = slow_failure
    mocker.patch("superset.db_engine_specs.entry_points", return_value=[entry_point])
    start = Barrier(20, timeout=10)

    def enumerate_drivers() -> set[str]:
        """Start all requests together at the retry deadline."""
        start.wait()
        return get_available_engine_specs()[SqliteEngineSpec]

    with ThreadPoolExecutor(max_workers=20) as executor:
        results = [executor.submit(enumerate_drivers) for _ in range(20)]
        assert all(result.result(timeout=10) == set() for result in results)

    assert entry_point.load.call_count == 1
    assert _dialect_entry_point_retry_at[key] == 220
    clock.return_value = 219
    assert get_available_engine_specs()[SqliteEngineSpec] == set()
    assert entry_point.load.call_count == 1
    clock.return_value = 220
    assert get_available_engine_specs()[SqliteEngineSpec] == set()
    assert entry_point.load.call_count == 2
