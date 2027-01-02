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
"""Server-only persistent entries: a scope of their own, out of the REST API.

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
from sqlalchemy.orm.session import Session

from superset.extensions.context import use_context
from superset.extensions.storage.api import ExtensionStorageRestApi
from superset.extensions.storage.persistent import (
    PersistentListOptions,
    PersistentSetOptions,
    PersistentState,
)
from superset.extensions.storage.persistent_dao import ExtensionStorageDAO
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


def _row(
    key: str, user_fk: int | None = 42, server_only: bool = False
) -> ExtensionStorage | None:
    return ExtensionStorageDAO.get(EXT, key, user_fk=user_fk, server_only=server_only)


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
    PUT writes a separate regular entry, leaving the server-only one as is."""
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
        assert _call(app, "PUT", "/secret", json={"value": "planted"}) == _call(
            app, "PUT", "/missing", json={"value": "planted"}
        )
        assert _call(app, "GET", "/secret")[0]["result"] == "planted"

        row = _row("secret", server_only=True)
        assert row is not None
        assert row.value == b'"s3cret"'

        assert _call(app, "DELETE", "/secret")[1] == 200
        assert _row("secret") is None
        assert _row("secret", server_only=True) is not None


def test_rest_api_regular_key_unchanged(app: Flask, db_session: Session) -> None:
    """A regular key can still be written, read, listed and deleted."""
    with app.app_context():
        assert _call(app, "PUT", "/prefs", json={"value": {"a": 1}})[1] == 200
        assert _call(app, "GET", "/prefs")[0]["result"] == {"a": 1}
        assert _call(app, "GET", "")[0]["count"] == 1
        assert _call(app, "DELETE", "/prefs")[1] == 200
        assert _row("prefs") is None


def test_rest_api_hides_shared_server_only_key(app: Flask, db_session: Session) -> None:
    """`?shared=true` gets the same treatment, even with frontend access."""
    shared = {"shared": "true"}
    with app.app_context():
        # readwrite, so only the server-only scope keeps REST away from it.
        ExtensionStorageDAO.set(
            EXT,
            "cfg",
            b'"x"',
            user_fk=None,
            server_only=True,
            frontend_access="readwrite",
        )
        body, _ = _call(app, "GET", "", query_string=shared)
        assert body["count"] == 0
        body, _ = _call(app, "GET", "/cfg", query_string=shared)
        assert body["result"] is None
        assert _call(app, "DELETE", "/cfg", query_string=shared)[1] == 200
        _, status = _call(app, "PUT", "/cfg", query_string=shared, json={"value": 1})
        assert status == 200
        row = _row("cfg", user_fk=None, server_only=True)
        assert row is not None
        assert row.value == b'"x"'
        regular = _row("cfg", user_fk=None)
        assert regular is not None
        assert regular.value == b"1"


def test_backend_server_only_and_regular_entries_are_separate(
    app: Flask, db_session: Session
) -> None:
    """Backend code reaches each entry under a key by its own flag: get, set,
    list and remove on one never touch the other."""
    with app.app_context(), use_context(create_context("acme", "dashboard")):
        set_user(42)
        PersistentState.set("secret", "real", PersistentSetOptions(server_only=True))
        PersistentState.set("secret", "plain")
        assert PersistentState.get("secret") == "plain"
        assert PersistentState.get("secret", server_only=True) == "real"

        PersistentState.set("secret", "two", PersistentSetOptions(server_only=True))
        assert PersistentState.get("secret", server_only=True) == "two"
        assert PersistentState.get("secret") == "plain"

        listed = PersistentState.list(
            PersistentListOptions(page=0, page_size=10, server_only=True)
        )
        assert (listed.count, [e.value for e in listed.entries]) == (1, ["two"])
        listed = PersistentState.list(PersistentListOptions(page=0, page_size=10))
        assert (listed.count, [e.value for e in listed.entries]) == (1, ["plain"])

        PersistentState.remove("secret")
        assert PersistentState.get("secret") is None
        assert PersistentState.get("secret", server_only=True) == "two"

        PersistentState.remove("secret", server_only=True)
        assert PersistentState.get("secret", server_only=True) is None


def test_shared_accessor_server_only(app: Flask, db_session: Session) -> None:
    """`.shared` takes the same flag."""
    with app.app_context(), use_context(create_context("acme", "dashboard")):
        shared = PersistentState.shared
        shared.set("cfg", "real", PersistentSetOptions(server_only=True))
        assert shared.get("cfg") is None
        assert shared.get("cfg", server_only=True) == "real"
        shared.remove("cfg", server_only=True)
        assert shared.get("cfg", server_only=True) is None
