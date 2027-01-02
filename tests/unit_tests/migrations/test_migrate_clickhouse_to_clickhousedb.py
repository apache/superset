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
"""Tests for migration ``f7b3a9c14e02_migrate_clickhouse_to_clickhousedb``."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from importlib import import_module
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import Engine

from superset.extensions import encrypted_field_factory

migration = import_module(
    "superset.migrations.versions."
    "2026-11-23_00-00_f7b3a9c14e02_migrate_clickhouse_to_clickhousedb"
)
_migrate_uri = migration._migrate_uri

# Superset stores the password as this mask rather than the real credential
MASK = "X" * 10
CHANGED_ON = datetime(2026, 1, 1)


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    sa.Table(
        "dbs",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("sqlalchemy_uri", sa.String(1024)),
        sa.Column("extra", sa.Text),
        sa.Column("encrypted_extra", sa.Text),
        sa.Column("configuration_method", sa.String(255)),
        sa.Column("changed_on", sa.DateTime),
    )
    metadata.create_all(engine)
    yield engine
    engine.dispose()


def _seed(
    engine: Engine,
    uris: dict[int, str],
    extras: dict[int, str | None] | None = None,
    encrypted_extras: dict[int, str | None] | None = None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            migration.databases.insert(),
            [
                {
                    "id": id_,
                    "sqlalchemy_uri": uri,
                    "extra": (extras or {}).get(id_),
                    "encrypted_extra": (encrypted_extras or {}).get(id_),
                    "configuration_method": "sqlalchemy_form",
                    "changed_on": CHANGED_ON,
                }
                for id_, uri in uris.items()
            ],
        )


def _methods(engine: Engine) -> dict[int, str]:
    with engine.connect() as conn:
        return dict(
            conn.execute(
                sa.select(
                    migration.databases.c.id,
                    migration.databases.c.configuration_method,
                )
            ).fetchall()
        )


def _uris(engine: Engine) -> dict[int, str]:
    with engine.connect() as conn:
        return dict(
            conn.execute(
                sa.select(
                    migration.databases.c.id, migration.databases.c.sqlalchemy_uri
                )
            ).fetchall()
        )


def _run(engine: Engine, upgrading: bool) -> None:
    """Execute with real Alembic operations and deliberately small batches."""
    with engine.begin() as conn, patch.object(migration, "BATCH_SIZE", 2):
        with Operations.context(MigrationContext.configure(conn)):
            (migration.upgrade if upgrading else migration.downgrade)()


@pytest.mark.parametrize(
    "uri,expected",
    [
        # HTTP driver: only the scheme changes
        (
            f"clickhouse://user:{MASK}@host:8123/db",
            f"clickhousedb+connect://user:{MASK}@host:8123/db",
        ),
        (
            f"clickhouse+http://user:{MASK}@host:8123/db",
            f"clickhousedb+connect://user:{MASK}@host:8123/db",
        ),
        # no port and no TLS: both drivers default to 8123, so none is added
        ("clickhouse://localhost/default", "clickhousedb+connect://localhost/default"),
        # verify has the same meaning in both drivers
        (
            f"clickhouse://user:{MASK}@host:8443/db?protocol=https&verify=false",
            f"clickhousedb+connect://user:{MASK}@host:8443/db?secure=true&verify=false",
        ),
        # an "@" in the credentials is not the separator
        (
            "clickhouse+native://user:p@ss@host:9000/db",
            "clickhousedb+connect://user:p@ss@host:8123/db",
        ),
        # an empty database path is the legacy driver's "default" database
        ("clickhouse://localhost", "clickhousedb+connect://localhost/default"),
        (
            "clickhouse://localhost:8123/",
            "clickhousedb+connect://localhost:8123/default",
        ),
        (
            "clickhouse+native://localhost",
            "clickhousedb+connect://localhost:8123/default",
        ),
        # IPv6 literal hosts keep their brackets
        ("clickhouse://[::1]:8123/db", "clickhousedb+connect://[::1]:8123/db"),
        ("clickhouse+native://[::1]/db", "clickhousedb+connect://[::1]:8123/db"),
    ],
)
def test_migrate_uri_http(uri: str, expected: str) -> None:
    assert _migrate_uri(uri) == expected


@pytest.mark.parametrize(
    "uri,expected",
    [
        # legacy TLS flag becomes clickhouse-connect's secure
        (
            f"clickhouse://user:{MASK}@host:8443/db?protocol=https",
            f"clickhousedb+connect://user:{MASK}@host:8443/db?secure=true",
        ),
        # without a port the legacy driver used 8123 even for https, while
        # clickhouse-connect would pick 8443 for secure=true, so 8123 is pinned
        (
            f"clickhouse://user:{MASK}@host/db?protocol=https",
            f"clickhousedb+connect://user:{MASK}@host:8123/db?secure=true",
        ),
        # protocol=http is the plaintext default and is dropped
        (
            f"clickhouse://user:{MASK}@host:8123/db?protocol=http",
            f"clickhousedb+connect://user:{MASK}@host:8123/db",
        ),
        # the legacy HTTP driver ignored secure, so it must not turn TLS on...
        (
            f"clickhouse://user:{MASK}@host:8123/db?secure=true",
            f"clickhousedb+connect://user:{MASK}@host:8123/db",
        ),
        # ...nor leave a conflicting duplicate next to the translated flag
        (
            f"clickhouse://user:{MASK}@host:8443/db?secure=false&protocol=https",
            f"clickhousedb+connect://user:{MASK}@host:8443/db?secure=true",
        ),
        # clickhouse-connect only reads true/1/y/yes as true, so other truthy
        # spellings are written out canonically
        (
            "clickhouse://host:8443/db?protocol=https&verify=on",
            "clickhousedb+connect://host:8443/db?secure=true&verify=true",
        ),
        (
            "clickhouse://host:8443/db?protocol=https&verify=t",
            "clickhousedb+connect://host:8443/db?secure=true&verify=true",
        ),
        (
            "clickhouse://host:8443/db?protocol=https&verify=off",
            "clickhousedb+connect://host:8443/db?secure=true&verify=false",
        ),
        # the translated flag keeps the position of the one it replaces
        (
            "clickhouse://host:8443/db?verify=true&protocol=https&verify=true",
            "clickhousedb+connect://host:8443/db?verify=true&secure=true&verify=true",
        ),
    ],
)
def test_migrate_uri_translates_tls(uri: str, expected: str) -> None:
    assert _migrate_uri(uri) == expected


@pytest.mark.parametrize(
    "uri,expected",
    [
        # native default port 9000 moves to the HTTP interface (8123)
        (
            f"clickhouse+native://user:{MASK}@host:9000/db",
            f"clickhousedb+connect://user:{MASK}@host:8123/db",
        ),
        (
            f"clickhouse+asynch://user:{MASK}@host:9000/db",
            f"clickhousedb+connect://user:{MASK}@host:8123/db",
        ),
        # no explicit port implies the native default 9000
        (
            f"clickhouse+native://user:{MASK}@host/db",
            f"clickhousedb+connect://user:{MASK}@host:8123/db",
        ),
        # a falsy secure is plaintext in both drivers and is dropped
        (
            "clickhouse+native://host:9000/db?secure=false",
            "clickhousedb+connect://host:8123/db",
        ),
    ],
)
def test_migrate_uri_native(uri: str, expected: str) -> None:
    assert _migrate_uri(uri) == expected


@pytest.mark.parametrize(
    "uri",
    [
        # already on the clickhousedb backend, or another engine
        f"clickhousedb+connect://user:{MASK}@host:8123/db",
        f"clickhousedb://user:{MASK}@host:8443/db?secure=true",
        f"postgresql://user:{MASK}@host:5432/db",
        "clickhouse-not-a-uri",
        # a non-default native port has no known HTTP equivalent
        f"clickhouse+native://user:{MASK}@host:9440/db",
        # native TLS has no known HTTP port either
        "clickhouse+native://host:9000/db?secure=true",
        # parameters the drivers don't share are not carried over silently
        "clickhouse://host:8123/db?endpoint=clickhouse",
        "clickhouse://host:8123/db?timeout=30",
        "clickhouse://host:8443/db?protocol=https&ca_certs=/etc/ca.pem",
        "clickhouse://host:8443/db?protocol=https&verify=/etc/ca.pem",
        "clickhouse+native://host:9000/db?compression=lz4",
        "clickhouse://host:8123/db?protocol=ftp",
        # clickhouse-connect infers TLS from these ports whatever secure says
        "clickhouse://host:8443/db",
        "clickhouse://host:443/db?protocol=http",
        "clickhouse://host:443/db?secure=true",
        # an unknown driver
        "clickhouse+mystery://host:8123/db",
    ],
)
def test_migrate_uri_leaves_row_alone(uri: str) -> None:
    assert _migrate_uri(uri) is None


def test_migrate_uri_ignores_at_sign_in_query() -> None:
    """An "@" after the authority must not be mistaken for the separator."""
    assert (
        _migrate_uri("clickhouse+native://host:9000/db@x")
        == "clickhousedb+connect://host:8123/db@x"
    )


def test_migrate_uri_skips_rows_that_would_overflow_the_column() -> None:
    padding = "x" * (migration.URI_MAX_LENGTH - len("clickhouse://host/"))
    uri = f"clickhouse://host/{padding}"
    assert len(uri) == migration.URI_MAX_LENGTH
    assert _migrate_uri(uri) is None


def test_upgrade_rewrites_only_convertible_rows(engine: Engine, caplog) -> None:
    _seed(
        engine,
        {
            1: f"clickhouse://user:{MASK}@host:8123/db",
            2: f"clickhouse+native://user:{MASK}@host:9000/db",
            3: f"clickhouse+native://user:{MASK}@host:9440/db",
            4: f"clickhousedb+connect://user:{MASK}@host:8123/db",
            5: f"postgresql://user:{MASK}@host:5432/db",
            6: "clickhouse://host:8123/db?endpoint=proxy",
        },
    )

    _run(engine, upgrading=True)

    assert _uris(engine) == {
        1: f"clickhousedb+connect://user:{MASK}@host:8123/db",
        2: f"clickhousedb+connect://user:{MASK}@host:8123/db",
        3: f"clickhouse+native://user:{MASK}@host:9440/db",
        4: f"clickhousedb+connect://user:{MASK}@host:8123/db",
        5: f"postgresql://user:{MASK}@host:5432/db",
        6: "clickhouse://host:8123/db?endpoint=proxy",
    }
    # skipped rows reach the operator by id
    assert "id=3" in caplog.text
    assert "id=6" in caplog.text


def test_upgrade_is_idempotent(engine: Engine) -> None:
    _seed(engine, {1: f"clickhouse://user:{MASK}@host:8123/db"})

    _run(engine, upgrading=True)
    _run(engine, upgrading=True)

    assert _uris(engine) == {1: f"clickhousedb+connect://user:{MASK}@host:8123/db"}


def test_round_trip_restores_original_uris(engine: Engine) -> None:
    original = {
        1: f"clickhouse://user:{MASK}@host/db?protocol=https&verify=false",
        2: f"clickhouse+native://user:{MASK}@host/db?secure=false",
        3: f"clickhouse+native://user:{MASK}@host:9440/db",
    }
    _seed(engine, original)

    _run(engine, upgrading=True)
    _run(engine, upgrading=False)

    assert _uris(engine) == original
    assert not sa.inspect(engine).has_table(migration.records.name)


def test_downgrade_leaves_native_and_edited_connections(engine: Engine) -> None:
    """Rows created on clickhousedb, or edited after the upgrade, stay put."""
    _seed(
        engine,
        {
            1: f"clickhouse://user:{MASK}@host:8123/db",
            2: f"clickhouse://user:{MASK}@host:8123/db",
            3: f"clickhousedb+connect://user:{MASK}@host:8123/db",
        },
    )
    _run(engine, upgrading=True)
    with engine.begin() as conn:
        conn.execute(
            migration.databases.update()
            .where(migration.databases.c.id == 2)
            .values(changed_on=datetime(2026, 2, 1))
        )

    _run(engine, upgrading=False)

    assert _uris(engine) == {
        1: f"clickhouse://user:{MASK}@host:8123/db",
        2: f"clickhousedb+connect://user:{MASK}@host:8123/db",
        3: f"clickhousedb+connect://user:{MASK}@host:8123/db",
    }


@pytest.mark.parametrize(
    "edit",
    [
        {"changed_on": datetime(2026, 2, 1)},
        {"configuration_method": "sqlalchemy_form"},
    ],
)
def test_downgrade_skips_a_row_edited_after_its_fingerprint_check(
    engine: Engine, caplog: pytest.LogCaptureFixture, edit: dict[str, object]
) -> None:
    """An edit between the fingerprint check and the update is not overwritten."""
    uri = f"clickhouse://user:{MASK}@host:8123/db"
    _seed(engine, {1: uri})
    _run(engine, upgrading=True)
    migrated = _uris(engine)[1]
    fingerprint = migration._fingerprint

    def edit_after_check(*args: object) -> str:
        result = fingerprint(*args)
        migration.op.get_bind().execute(
            migration.databases.update()
            .where(migration.databases.c.id == 1)
            .values(**edit)
        )
        return result

    with patch.object(migration, "_fingerprint", side_effect=edit_after_check):
        _run(engine, upgrading=False)

    assert _uris(engine) == {1: migrated}
    assert "changed during the downgrade" in caplog.text


def test_upgrade_switches_converted_rows_to_the_dynamic_form(engine: Engine) -> None:
    """The edit modal picks its form from configuration_method."""
    _seed(
        engine,
        {
            1: f"clickhouse://user:{MASK}@host:8123/db",
            2: f"clickhouse+native://user:{MASK}@host:9440/db",
        },
    )

    _run(engine, upgrading=True)

    # the skipped row keeps the URI editor it can still be edited in
    assert _methods(engine) == {1: "dynamic_form", 2: "sqlalchemy_form"}


def test_round_trip_restores_configuration_method(engine: Engine) -> None:
    _seed(engine, {1: f"clickhouse://user:{MASK}@host:8123/db"})

    _run(engine, upgrading=True)
    _run(engine, upgrading=False)

    assert _methods(engine) == {1: "sqlalchemy_form"}
    assert _uris(engine) == {1: f"clickhouse://user:{MASK}@host:8123/db"}


@pytest.mark.parametrize(
    "extra",
    [
        # clickhouse-connect would send this as an unknown server setting
        '{"engine_params": {"connect_args": {"timeout": 30}}}',
        # ...and would coerce the CA path to False, disabling verification
        '{"engine_params": {"connect_args": {"verify": "/etc/ssl/ca.pem"}}}',
        # an extra that cannot be inspected is not assumed to be safe
        "{not json",
        '["not", "an", "object"]',
        '{"engine_params": ["not", "an", "object"]}',
    ],
)
def test_upgrade_skips_rows_with_driver_connect_args(
    engine: Engine, caplog, extra: str
) -> None:
    uri = f"clickhouse://user:{MASK}@host:8123/db"
    _seed(engine, {1: uri}, extras={1: extra})

    _run(engine, upgrading=True)

    assert _uris(engine) == {1: uri}
    assert _methods(engine) == {1: "sqlalchemy_form"}
    assert "id=1" in caplog.text


@pytest.mark.parametrize(
    "extra",
    [
        None,
        "",
        "{}",
        '{"engine_params": {}}',
        '{"engine_params": {"connect_args": {}}}',
        '{"engine_params": {"pool_size": 5}, "allows_virtual_table_explore": true}',
    ],
)
def test_upgrade_converts_rows_without_connect_args(
    engine: Engine, extra: str | None
) -> None:
    _seed(engine, {1: f"clickhouse://user:{MASK}@host:8123/db"}, extras={1: extra})

    _run(engine, upgrading=True)

    assert _uris(engine) == {1: f"clickhousedb+connect://user:{MASK}@host:8123/db"}


def test_upgrade_converts_https_rows_on_tls_inferred_ports() -> None:
    assert (
        _migrate_uri("clickhouse://host:443/db?protocol=https")
        == "clickhousedb+connect://host:443/db?secure=true"
    )
    assert (
        _migrate_uri("clickhouse://host:8443/db?protocol=https")
        == "clickhousedb+connect://host:8443/db?secure=true"
    )


def test_upgrade_logs_plaintext_tls_port_rows(engine: Engine, caplog) -> None:
    uri = "clickhouse://host:8443/db"
    _seed(engine, {1: uri})

    _run(engine, upgrading=True)

    assert _uris(engine) == {1: uri}
    assert "id=1" in caplog.text


def _encrypt(payload: str) -> str:
    """Encrypt the way the ``dbs.encrypted_extra`` column does."""
    field = encrypted_field_factory.create(sa.Text)
    return field.process_bind_param(payload, sa.engine.default.DefaultDialect())


@pytest.mark.parametrize(
    "encrypted_extra",
    [
        lambda: None,
        lambda: "",
        lambda: _encrypt("{}"),
        lambda: _encrypt("null"),
    ],
)
def test_upgrade_migrates_rows_with_empty_encrypted_extra(
    engine: Engine, encrypted_extra
) -> None:
    """The UI/API store an encrypted ``{}`` when no secrets are supplied."""
    _seed(
        engine,
        {1: f"clickhouse://user:{MASK}@host:8123/db"},
        encrypted_extras={1: encrypted_extra()},
    )

    _run(engine, upgrading=True)

    assert _uris(engine) == {1: f"clickhousedb+connect://user:{MASK}@host:8123/db"}
    assert _methods(engine) == {1: "dynamic_form"}


@pytest.mark.parametrize(
    "encrypted_extra",
    [
        lambda: _encrypt('{"connect_args": {"verify": "/ca.pem"}}'),
        lambda: _encrypt("[]"),
        lambda: _encrypt("not json"),
        lambda: "ciphertext",
    ],
)
def test_upgrade_skips_rows_with_unsafe_encrypted_extra(
    engine: Engine, caplog, encrypted_extra
) -> None:
    """Non-empty, non-object, or unreadable encrypted_extra is not guessed at."""
    uri = f"clickhouse://user:{MASK}@host:8123/db"
    _seed(engine, {1: uri}, encrypted_extras={1: encrypted_extra()})

    _run(engine, upgrading=True)

    assert _uris(engine) == {1: uri}
    assert _methods(engine) == {1: "sqlalchemy_form"}
    assert "id=1" in caplog.text
    assert "/ca.pem" not in caplog.text


@pytest.mark.parametrize(
    "edit",
    [
        {"extra": '{"engine_params": {"connect_args": {"verify": "/ca.pem"}}}'},
        {"encrypted_extra": "ciphertext"},
        {"changed_on": datetime(2026, 2, 1)},
    ],
)
def test_upgrade_skips_a_row_edited_after_it_was_read(
    engine: Engine, edit: dict[str, object]
) -> None:
    """An edit landing between the read and the write is not overwritten."""
    uri = f"clickhouse://user:{MASK}@host:8123/db"
    _seed(engine, {1: uri})
    rewrite = migration._rewrite

    def edit_after_read(value: str) -> str | None:
        result = rewrite(value)
        migration.op.get_bind().execute(
            migration.databases.update()
            .where(migration.databases.c.id == 1)
            .values(**edit)
        )
        return result

    with patch.object(migration, "_rewrite", side_effect=edit_after_read):
        _run(engine, upgrading=True)

    assert _uris(engine) == {1: uri}
    assert _methods(engine) == {1: "sqlalchemy_form"}


def test_upgrade_does_not_log_malformed_connect_args_values(
    engine: Engine, caplog
) -> None:
    """A non-object ``connect_args`` may hold a credential; it stays out of logs."""
    _seed(
        engine,
        {1: f"clickhouse://user:{MASK}@host:8123/db"},
        extras={1: '{"engine_params": {"connect_args": "password=hunter2"}}'},
    )

    _run(engine, upgrading=True)

    assert "id=1" in caplog.text
    assert "hunter2" not in caplog.text


def test_downgrade_restores_a_row_with_null_changed_on(engine: Engine) -> None:
    """A NULL ``changed_on`` still matches its fingerprint and the guarded UPDATE."""
    uri = f"clickhouse://user:{MASK}@host:8123/db"
    _seed(engine, {1: uri})
    with engine.begin() as conn:
        conn.execute(migration.databases.update().values(changed_on=None))
    _run(engine, upgrading=True)
    assert _uris(engine) == {1: f"clickhousedb+connect://user:{MASK}@host:8123/db"}

    _run(engine, upgrading=False)

    assert _uris(engine) == {1: uri}
