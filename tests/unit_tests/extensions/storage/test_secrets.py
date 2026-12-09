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

"""Real-query isolation and durability checks for private extension credentials."""

from __future__ import annotations

# ruff: noqa: S105
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator
from unittest.mock import patch

import pytest
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy import Column, create_engine, Integer, MetaData, select, Table
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from superset.extensions.context import use_context
from superset.extensions.storage.connection import credential_bind
from superset.extensions.storage.secret_model import ExtensionSecret
from superset.extensions.storage.secrets import SecretsState
from tests.unit_tests.extensions.storage.conftest import create_context, set_user


@pytest.fixture
def secret_engine(tmp_path: Path) -> Iterator[Engine]:
    """Use independent connections, as web requests and workers do."""
    engine = create_engine(f"sqlite:///{tmp_path / 'private.db'}")
    users = Table("ab_user", MetaData(), Column("id", Integer, primary_key=True))
    users.create(engine)
    with engine.begin() as connection:
        connection.execute(users.insert(), [{"id": 42}, {"id": 43}])
    ExtensionSecret.__table__.create(engine)
    yield engine
    engine.dispose()


def test_secrets_require_extension_and_user(app: Flask, secret_engine: Engine) -> None:
    """Neither an unbound extension nor an anonymous call can read credentials."""
    with (
        app.app_context(),
        Session(secret_engine) as outer,
        patch("superset.extensions.storage.secrets.db", SimpleNamespace(session=outer)),
    ):
        with pytest.raises(RuntimeError, match="extension context"):
            SecretsState.get("token")
        with use_context(create_context()):
            with pytest.raises(RuntimeError, match="authenticated user"):
                SecretsState.get("token")


def test_credentials_progress_with_an_exhausted_request_pool(
    app: Flask, secret_engine: Engine
) -> None:
    """Credential commits need no second slot in the caller's full request pool."""
    engine = create_engine(
        secret_engine.url,
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.1,
    )
    app.config["SECRET_KEY"] = "test-secret"
    with (
        app.test_request_context(),
        use_context(create_context()),
        Session(engine) as outer,
        patch("superset.extensions.storage.secrets.db", SimpleNamespace(session=outer)),
    ):
        set_user(42)
        outer.connection()
        isolated = credential_bind(outer, ExtensionSecret)
        assert isolated.pool is not engine.pool
        assert isolated.pool.size() == engine.pool.size() == 1
        assert isolated is credential_bind(outer, ExtensionSecret)
        assert list(isolated.dispatch.engine_connect)
        SecretsState.set("token", "committed")
        assert SecretsState.get("token") == "committed"
        # Exceptions in an independent write return its pool slot and leave
        # the caller's connection and transaction usable.
        with pytest.raises(ValueError, match="size limit"):
            SecretsState.set("token", "x" * 65537)
        assert isolated.pool.checkedout() == 0
        assert engine.pool.checkedout() == 1
        with isolated.connect() as connection:
            stale_connection = connection.connection.dbapi_connection
        # Simulate a server closing a socket after it returned to the pool.
        stale_connection.close()
        assert SecretsState.get("token") == "committed"
        outer.rollback()
        assert SecretsState.get("token") == "committed"
        isolated.dispose()
    engine.dispose()


def test_secret_storage_has_room_for_encryption_overhead() -> None:
    """MySQL must use MEDIUMBLOB rather than the smaller default BLOB."""
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable

    ddl = str(CreateTable(ExtensionSecret.__table__).compile(dialect=mysql.dialect()))
    assert "value BLOB(16777215)" in ddl


def test_credential_pool_discards_inherited_connections(
    app: Flask, secret_engine: Engine, mocker: MockerFixture
) -> None:
    """A worker must recreate its credential pool without closing parent sockets."""
    import os

    with app.app_context(), Session(secret_engine) as caller:
        parent = credential_bind(caller, ExtensionSecret)
        dispose = mocker.spy(parent, "dispose")
        mocker.patch(
            "superset.extensions.storage.connection.os.getpid",
            return_value=os.getpid() + 1,
        )
        child = credential_bind(caller, ExtensionSecret)
        assert child is not parent
        assert child.pool is not parent.pool
        dispose.assert_called_once_with(close=False)
        child.dispose()


def test_in_memory_credentials_keep_the_same_database(app: Flask) -> None:
    """Recreating a SQLite memory pool would silently open a different database."""
    engine = create_engine("sqlite:///:memory:")
    with app.app_context(), Session(engine) as caller:
        assert credential_bind(caller, ExtensionSecret) is engine
    engine.dispose()


def test_fresh_reads_and_durable_writes(app: Flask, secret_engine: Engine) -> None:
    """Rotated values survive caller rollback and cannot hit an old identity map."""
    app.config["SECRET_KEY"] = "test-secret"
    with (
        app.app_context(),
        use_context(create_context()),
        Session(secret_engine) as outer,
        patch("superset.extensions.storage.secrets.db", SimpleNamespace(session=outer)),
    ):
        set_user(42)
        SecretsState.set("token", {"refresh_token": "old"})
        assert SecretsState.get("token") == {"refresh_token": "old"}
        SecretsState.set("token", {"refresh_token": "new"})
        assert SecretsState.get("token") == {"refresh_token": "new"}
        outer.rollback()
        assert SecretsState.get("token") == {"refresh_token": "new"}
        with Session(secret_engine) as reader:
            row = reader.scalar(select(ExtensionSecret))
            assert b"refresh_token" not in row.value
            assert b"new" not in row.value
        SecretsState.remove("token")
        assert SecretsState.get("token") is None


def test_user_extension_and_metastore_isolation(
    app: Flask, secret_engine: Engine, tmp_path: Path
) -> None:
    """Identical local IDs and keys in different customer stores never overlap."""
    app.config["SECRET_KEY"] = "test-secret"
    second = create_engine(f"sqlite:///{tmp_path / 'other.db'}")
    ExtensionSecret.__table__.create(second)
    try:
        with (
            app.app_context(),
            use_context(create_context()),
            Session(secret_engine) as outer,
            patch(
                "superset.extensions.storage.secrets.db", SimpleNamespace(session=outer)
            ),
        ):
            set_user(42)
            SecretsState.set("token", "alice")
            set_user(43)
            assert SecretsState.get("token") is None
            SecretsState.set("token", "bob")
            set_user(42)
            assert SecretsState.get("token") == "alice"
            with use_context(create_context(name="other")):
                assert SecretsState.get("token") is None
        with (
            app.app_context(),
            use_context(create_context()),
            Session(second) as other,
            patch(
                "superset.extensions.storage.secrets.db", SimpleNamespace(session=other)
            ),
        ):
            set_user(42)
            assert SecretsState.get("token") is None
    finally:
        second.dispose()


def test_semantic_calls_cannot_fall_back_to_extension_scope(
    app: Flask, secret_engine: Engine
) -> None:
    """An unsaved semantic configuration cannot access extension-wide tokens."""
    from superset.extensions.storage.secrets import semantic_secret_resource

    app.config["SECRET_KEY"] = "test-secret"
    with (
        app.app_context(),
        use_context(create_context()),
        Session(secret_engine) as outer,
        patch("superset.extensions.storage.secrets.db", SimpleNamespace(session=outer)),
    ):
        set_user(42)
        SecretsState.set("token", "extension-wide")
        token = semantic_secret_resource.set("")
        try:
            with pytest.raises(ValueError, match="private draft"):
                SecretsState.get("token")
        finally:
            semantic_secret_resource.reset(token)


def test_browser_persistent_operations_cannot_reach_private_table(
    app: Flask,
    secret_engine: Engine,
) -> None:
    """Real REST handlers cannot read, overwrite, list or delete a private key."""
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    from flask_babel import Babel

    from superset.extensions.storage.api import ExtensionStorageRestApi
    from superset.extensions.storage.persistent_model import ExtensionStorage

    ExtensionStorage.__table__.create(secret_engine)
    app.config["SECRET_KEY"] = "test-secret"
    Babel(app)
    app.appbuilder = MagicMock()
    app.appbuilder.sm.is_item_public.return_value = True
    with (
        app.test_request_context(method="PUT", json={"value": "browser"}),
        use_context(create_context()),
        Session(secret_engine) as session,
        patch("superset.db", SimpleNamespace(session=session)),
        patch(
            "superset.extensions.storage.secrets.db", SimpleNamespace(session=session)
        ),
        patch(
            "superset.extensions.storage.persistent_dao.db",
            SimpleNamespace(session=session, engine=secret_engine),
        ),
        patch(
            "superset.extensions.storage.persistent_dao.DistributedLock",
            return_value=nullcontext(),
        ),
        patch(
            "superset.extensions.storage.utils.get_extensions",
            return_value={"test-org.test-ext": MagicMock()},
        ),
    ):
        set_user(42)
        SecretsState.set("same-key", "private")
        api = ExtensionStorageRestApi()
        body, status = api.get_persistent("test-org", "test-ext", "same-key")
        assert status == 200
        assert body.get_json()["result"] is None
        body, status = api.list_persistent("test-org", "test-ext")
        assert status == 200
        assert body.get_json()["count"] == 0
        assert api.set_persistent("test-org", "test-ext", "same-key")[1] == 200
        body, status = api.get_persistent("test-org", "test-ext", "same-key")
        assert status == 200
        assert body.get_json()["result"] == "browser"
        assert SecretsState.get("same-key") == "private"
        assert api.delete_persistent("test-org", "test-ext", "same-key")[1] == 200
        assert SecretsState.get("same-key") == "private"
