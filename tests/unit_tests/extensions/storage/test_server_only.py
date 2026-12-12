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
"""Server-only persistent entries: hidden from the REST API, open to backend.

These run the real DAO and REST handlers against an in-memory SQLite
session, since the point is what the stored rows look like afterwards.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, g
from flask_babel import Babel
from sqlalchemy import event
from sqlalchemy.orm.session import Session

from superset.extensions.context import use_context
from superset.extensions.storage.api import ExtensionStorageRestApi
from superset.extensions.storage.persistent import (
    PersistentSetOptions,
    PersistentState,
)
from superset.extensions.storage.persistent_dao import (
    ExtensionStorageDAO,
    ExtensionStorageServerOnlyKey,
)
from superset.extensions.storage.persistent_model import ExtensionStorage
from tests.unit_tests.extensions.storage.conftest import create_context, set_user

EXT = "acme.dashboard"


@pytest.fixture(autouse=True)
def no_lock() -> Generator[None, None, None]:
    """`set()` takes a distributed lock that needs a real backend."""
    with patch("superset.extensions.storage.persistent_dao.DistributedLock"):
        yield


@pytest.fixture
def db_session(session: Session, app: Flask) -> Session:
    ExtensionStorage.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    Babel(app)
    app.appbuilder = MagicMock()
    app.appbuilder.sm.is_item_public.return_value = True
    return session


def _row(key: str, user_fk: int | None = 42) -> ExtensionStorage | None:
    return ExtensionStorageDAO.get(EXT, key, user_fk=user_fk)


def _call(app: Flask, method: str, path: str, **kwargs: Any) -> tuple[Any, int]:
    """Call a storage REST handler as user 42."""
    api = ExtensionStorageRestApi()
    url = f"/api/v1/extensions/acme/dashboard/storage/persistent{path}"
    with patch(
        "superset.extensions.storage.utils.get_extensions",
        return_value={EXT: MagicMock()},
    ):
        with app.test_request_context(url, method=method, **kwargs):
            g.user = MagicMock(id=42)
            key = path.lstrip("/")
            handler = {
                "GET": api.get_persistent if key else api.list_persistent,
                "PUT": api.set_persistent,
                "DELETE": api.delete_persistent,
            }[method]
            args = ("acme", "dashboard", key) if key else ("acme", "dashboard")
            body, status = handler(*args)
            return body.get_json(), status


def test_rest_api_cannot_reach_server_only_key(app: Flask, db_session: Session) -> None:
    """List omits the key, GET and DELETE answer as for a missing key, and
    PUT is refused without touching the stored value."""
    with app.app_context():
        ExtensionStorageDAO.set(
            EXT, "secret", b'"s3cret"', user_fk=42, server_only=True
        )
        ExtensionStorageDAO.set(EXT, "prefs", b'{"theme": "dark"}', user_fk=42)

        listed, status = _call(app, "GET", "")
        assert status == 200
        assert [e["key"] for e in listed["result"]] == ["prefs"]
        assert listed["count"] == 1

        assert _call(app, "GET", "/secret") == _call(app, "GET", "/missing")
        assert _call(app, "DELETE", "/secret") == _call(app, "DELETE", "/missing")

        body, status = _call(app, "PUT", "/secret", json={"value": "planted"})
        assert status == 403
        assert "server-only" in body["message"]

        row = _row("secret")
        assert row is not None
        assert row.value == b'"s3cret"'
        assert row.server_only is True


def test_rest_api_regular_key_unchanged(app: Flask, db_session: Session) -> None:
    """A regular key can still be written, read, listed and deleted."""
    with app.app_context():
        assert _call(app, "PUT", "/prefs", json={"value": {"a": 1}})[1] == 200
        assert _call(app, "GET", "/prefs")[0]["result"] == {"a": 1}
        assert _call(app, "GET", "")[0]["count"] == 1
        assert _call(app, "DELETE", "/prefs")[1] == 200
        assert _row("prefs") is None


def test_rest_api_hides_shared_server_only_key(app: Flask, db_session: Session) -> None:
    """`?shared=true` gets the same treatment."""
    with app.app_context():
        ExtensionStorageDAO.set(EXT, "cfg", b'"x"', user_fk=None, server_only=True)
        body, _ = _call(app, "GET", "/cfg", query_string={"shared": "true"})
        assert body["result"] is None
        _, status = _call(
            app, "PUT", "/cfg", query_string={"shared": "true"}, json={"value": 1}
        )
        assert status == 403


def test_backend_reads_and_writes_server_only_key(
    app: Flask, db_session: Session
) -> None:
    """Backend code keeps full access through the persistent state API."""
    with app.app_context(), use_context(create_context("acme", "dashboard")):
        set_user(42)
        opts = PersistentSetOptions(server_only=True)
        PersistentState.set("secret", "one", opts)
        assert PersistentState.get("secret") == "one"
        assert PersistentState.get("secret", server_only=True) == "one"

        PersistentState.set("secret", "two", opts)
        assert PersistentState.get("secret", server_only=True) == "two"

        PersistentState.remove("secret")
        assert _row("secret") is None


def test_backend_server_only_write_takes_over_client_row(
    app: Flask, db_session: Session
) -> None:
    """A value stored through the REST API before the backend wrote the key
    is not returned by `get(server_only=True)`, and a server-only write
    replaces it and sets the flag."""
    with app.app_context():
        assert _call(app, "PUT", "/secret", json={"value": "planted"})[1] == 200

    with app.app_context(), use_context(create_context("acme", "dashboard")):
        set_user(42)
        assert PersistentState.get("secret") == "planted"
        assert PersistentState.get("secret", server_only=True) is None

        PersistentState.set("secret", "real", PersistentSetOptions(server_only=True))
        assert PersistentState.get("secret", server_only=True) == "real"
        row = _row("secret")
        assert row is not None
        assert row.server_only is True


def test_regular_write_does_not_clear_server_only_flag(
    app: Flask, db_session: Session
) -> None:
    """The flag sticks: a write without it is refused, also from backend."""
    with app.app_context():
        ExtensionStorageDAO.set(EXT, "secret", b'"a"', user_fk=42, server_only=True)
        with pytest.raises(ExtensionStorageServerOnlyKey):
            ExtensionStorageDAO.set(EXT, "secret", b'"b"', user_fk=42)
        row = _row("secret")
        assert row is not None
        assert row.value == b'"a"'
        assert row.server_only is True


def test_dao_server_only_filter(app: Flask, db_session: Session) -> None:
    """`server_only` on reads: None matches any row, a bool matches the flag."""
    with app.app_context():
        ExtensionStorageDAO.set(EXT, "secret", b"1", user_fk=42, server_only=True)
        ExtensionStorageDAO.set(EXT, "prefs", b"2", user_fk=42)

        assert ExtensionStorageDAO.get(EXT, "secret", user_fk=42) is not None
        assert ExtensionStorageDAO.get(EXT, "secret", 42, server_only=False) is None
        assert ExtensionStorageDAO.get(EXT, "prefs", 42, server_only=True) is None

        entries, count = ExtensionStorageDAO.list_entries(EXT, user_fk=42)
        assert count == 2
        entries, count = ExtensionStorageDAO.list_entries(
            EXT, user_fk=42, server_only=True
        )
        assert (count, [e.key for e in entries]) == (1, ["secret"])

        assert not ExtensionStorageDAO.delete_by_key(
            EXT, "secret", 42, server_only=False
        )
        assert ExtensionStorageDAO.delete_by_key(EXT, "secret", 42, server_only=True)


def test_dao_delete_checks_server_only_in_the_delete_statement(
    app: Flask, db_session: Session
) -> None:
    """The flag is checked by the DELETE itself, not by a lookup before it,
    so a row turned server-only after such a lookup can't be deleted."""
    statements: list[str] = []

    def capture(*args: Any) -> None:
        statements.append(args[2])

    engine = db_session.get_bind()
    with app.app_context():
        ExtensionStorageDAO.set(EXT, "secret", b"1", user_fk=42, server_only=True)
        event.listen(engine, "before_cursor_execute", capture)
        try:
            assert not ExtensionStorageDAO.delete_by_key(
                EXT, "secret", 42, server_only=False
            )
        finally:
            event.remove(engine, "before_cursor_execute", capture)

    deletes = [s for s in statements if s.lstrip().upper().startswith("DELETE")]
    assert len(deletes) == 1
    assert "server_only" in deletes[0]
    assert _row("secret") is not None
