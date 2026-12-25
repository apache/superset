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
"""Per-entry frontend access for shared extension storage, end to end.

These drive the REST routes against the real DAOs: an in-memory SQLite
session for Tier 3 and a dict-backed cache for Tier 2. The routes take the
extension id from the URL, so what they serve of a shared entry is set by the
entry's own `frontend_access`, which only the extension's backend sets or
widens.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch, PropertyMock

import pytest
from flask import Flask, g, Response
from flask_babel import Babel
from sqlalchemy.orm.session import Session
from superset_core.extensions.storage.access import FrontendAccess
from superset_core.extensions.storage.ephemeral import EphemeralSetOptions
from superset_core.extensions.storage.persistent import PersistentSetOptions
from superset_core.extensions.types import Manifest

from superset import db
from superset.exceptions import (
    AcquireDistributedLockFailedException,
    LockAlreadyHeldException,
)
from superset.extensions.context import use_context
from superset.extensions.storage import access as storage_access, ephemeral_dao
from superset.extensions.storage.access import (
    access_for_write,
    ExtensionStorageAccessDenied,
    ExtensionStorageEntryHidden,
    known,
    narrower,
)
from superset.extensions.storage.api import ExtensionStorageRestApi
from superset.extensions.storage.ephemeral import EphemeralState
from superset.extensions.storage.persistent import PersistentState
from superset.extensions.storage.persistent_model import ExtensionStorage
from superset.key_value.types import (
    JsonKeyValueCodec,
    KeyValueCodec,
    PickleKeyValueCodec,
)
from tests.unit_tests.extensions.storage.conftest import create_context

PUBLISHER = "test-org"
NAME = "test-ext"
EXTENSION_ID = f"{PUBLISHER}.{NAME}"


class _DictCache:
    """Enough of a Flask-Caching backend for the ephemeral DAO."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.timeouts: dict[str, int | None] = {}
        self.writes: list[str] = []

    def get(self, key: str) -> Any:
        return self.data.get(key)

    def set(self, key: str, value: Any, timeout: int | None = None) -> None:
        self.data[key] = value
        self.timeouts[key] = timeout
        self.writes.append(key)

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


@pytest.fixture
def storage_app(app: Flask, session: Session) -> Iterator[Flask]:
    """App with the extension_storage table, a dict cache for Tier 2, and the
    storage DAOs' distributed lock replaced by a no-op."""
    ExtensionStorage.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    app.config["SECRET_KEY"] = "test-secret-key"  # noqa: S105
    Babel(app)
    app.appbuilder = MagicMock()
    app.appbuilder.sm.is_item_public.return_value = True
    cache = _DictCache()
    ephemeral_dao._limit_warnings.clear()
    with (
        patch("superset.extensions.storage.persistent_dao.DistributedLock"),
        patch(
            "superset.extensions.storage.ephemeral_dao.cache_manager"
        ) as cache_manager,
    ):
        cache_manager.extension_ephemeral_state_cache = cache
        yield app


def _extension() -> dict[str, MagicMock]:
    """`get_extensions()` result for the test extension."""
    manifest = Manifest.model_validate(
        {"publisher": PUBLISHER, "name": NAME, "displayName": "Test"}
    )
    return {EXTENSION_ID: MagicMock(manifest=manifest)}


def _rest_response(
    app: Flask,
    handler: str,
    *args: str,
    query: str = "?shared=true",
    json: dict[str, Any] | None = None,
) -> Response:
    """Call a storage route as user 7."""
    method = {"set": "PUT", "delete": "DELETE"}.get(handler.split("_")[0], "GET")
    with app.test_request_context(
        f"/api/v1/extensions/{PUBLISHER}/{NAME}/storage{query}",
        method=method,
        json=json,
    ):
        g.user = MagicMock(id=7)
        return app.make_response(
            getattr(ExtensionStorageRestApi(), handler)(PUBLISHER, NAME, *args)
        )


def _rest(
    app: Flask,
    handler: str,
    *args: str,
    query: str = "?shared=true",
    json: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Call a storage route as user 7 and return (status, JSON body)."""
    response = _rest_response(app, handler, *args, query=query, json=json)
    return response.status_code, response.get_json()


def _backend_set(
    app: Flask, key: str, value: Any, frontend_access: FrontendAccess
) -> None:
    """Write a shared Tier 3 entry from the extension's backend."""
    with app.test_request_context(), use_context(create_context()):
        g.user = MagicMock(id=1)
        PersistentState.shared.set(
            key, value, PersistentSetOptions(frontend_access=frontend_access)
        )


def _backend_get(app: Flask, key: str) -> Any:
    with app.test_request_context(), use_context(create_context()):
        g.user = MagicMock(id=1)
        return PersistentState.shared.get(key)


def _stored_access(session: Session, key: str) -> str:
    return (
        session.query(ExtensionStorage.frontend_access)
        .filter_by(extension_id=EXTENSION_ID, key=key, user_fk=None)
        .scalar()
    )


# ── Tier 3 ────────────────────────────────────────────────────────────────────


@patch("superset.extensions.storage.utils.get_extensions")
def test_backend_writes_default_to_none(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A backend write that says nothing keeps the entry off REST."""
    mock_get_ext.return_value = _extension()
    with storage_app.test_request_context(), use_context(create_context()):
        g.user = MagicMock(id=1)
        PersistentState.shared.set("cfg", {"v": 1})

    assert _stored_access(session, "cfg") == "none"
    assert _rest(storage_app, "get_persistent", "cfg") == (200, {"result": None})


@pytest.mark.parametrize("handler", ["get_persistent", "delete_persistent"])
@patch("superset.extensions.storage.utils.get_extensions")
def test_none_entry_reads_and_deletes_like_a_missing_key(
    mock_get_ext: MagicMock, handler: str, storage_app: Flask
) -> None:
    """GET and DELETE on an entry REST may not read answer exactly as for a key
    that does not exist, so the key's existence does not show; the entry is
    left alone."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "secret", {"v": 1}, "none")

    hidden = _rest(storage_app, handler, "secret")
    missing = _rest(storage_app, handler, "never-written")

    assert hidden == missing
    assert hidden[0] == 200
    assert _backend_get(storage_app, "secret") == {"v": 1}


@patch("superset.extensions.storage.utils.get_extensions")
def test_none_entry_put_answers_like_a_missing_key(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """PUT on an entry REST may not read answers exactly as a PUT to a key
    that does not exist, so the key's existence does not show; the entry
    keeps its value and access level."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "secret", {"v": 1}, "none")
    body = {"value": {"v": 2}, "frontendAccess": "readwrite"}

    hidden = _rest(storage_app, "set_persistent", "secret", json=body)
    missing = _rest(storage_app, "set_persistent", "never-written", json=body)

    assert hidden == missing
    assert hidden[0] == 200
    assert _backend_get(storage_app, "secret") == {"v": 1}
    assert _stored_access(session, "secret") == "none"


@patch("superset.extensions.storage.utils.get_extensions")
def test_read_entry_still_refuses_a_put(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """An entry REST may read but not change refuses a PUT with 403; its
    existence already shows through GET."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "shown", {"v": 1}, "read")

    status, _ = _rest(storage_app, "set_persistent", "shown", json={"value": 2})

    assert status == 403
    assert _backend_get(storage_app, "shown") == {"v": 1}
    assert _stored_access(session, "shown") == "read"


@patch("superset.extensions.storage.utils.get_extensions")
def test_list_leaves_out_entries_rest_cannot_read(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Listing neither returns nor counts entries REST may not read, so their
    key names do not show."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "hidden-1", 1, "none")
    _backend_set(storage_app, "visible-read", 2, "read")
    _backend_set(storage_app, "visible-rw", 3, "readwrite")
    _backend_set(storage_app, "hidden-2", 4, "none")

    status, body = _rest(storage_app, "list_persistent", query="?shared=true")

    assert status == 200
    assert body["count"] == 2
    assert {entry["key"] for entry in body["result"]} == {
        "visible-read",
        "visible-rw",
    }


@patch("superset.extensions.storage.utils.get_extensions")
def test_list_returns_encrypted_entries_like_get(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """An encrypted shared entry marked `read` comes back from the list with
    the same value GET returns for it."""
    mock_get_ext.return_value = _extension()
    # The encrypt/decrypt path resolves `db.engine`, which this bare app never
    # registers; the dialect itself is unused, so any engine will do.
    engine = patch.object(
        type(db), "engine", new_callable=PropertyMock, return_value=session.get_bind()
    )
    with (
        engine,
        storage_app.test_request_context(),
        use_context(create_context()),
    ):
        g.user = MagicMock(id=1)
        PersistentState.shared.set(
            "enc",
            {"v": 1},
            PersistentSetOptions(encrypt=True, frontend_access="read"),
        )

    row = session.query(ExtensionStorage).filter_by(key="enc").one()
    assert row.is_encrypted
    assert b'"v"' not in row.value

    with engine:
        get_status, got = _rest(storage_app, "get_persistent", "enc")
        status, listed = _rest(storage_app, "list_persistent", query="?shared=true")

    assert get_status == 200
    assert got["result"] == {"v": 1}
    assert status == 200
    assert listed["count"] == 1
    assert listed["result"] == [
        {
            "key": "enc",
            "value": {"v": 1},
            "codec": "json",
            "isBinary": False,
        }
    ]
    assert listed["result"][0]["value"] == got["result"]


@patch("superset.extensions.storage.utils.get_extensions")
def test_rest_create_cannot_hold_a_key_against_the_backend(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A key REST creates first is the backend's to take back: once the
    backend writes it with `none`, REST can no longer read, change or remove
    it."""
    mock_get_ext.return_value = _extension()
    status, _ = _rest(storage_app, "set_persistent", "slot", json={"value": "rest"})
    assert status == 200
    assert _stored_access(session, "slot") == "readwrite"

    _backend_set(storage_app, "slot", "backend", "none")

    assert _stored_access(session, "slot") == "none"
    assert _rest(storage_app, "get_persistent", "slot") == (200, {"result": None})
    status, _ = _rest(storage_app, "set_persistent", "slot", json={"value": "again"})
    assert status == 200
    _rest(storage_app, "delete_persistent", "slot")
    assert _backend_get(storage_app, "slot") == "backend"


@patch("superset.extensions.storage.utils.get_extensions")
def test_rest_write_can_narrow_but_never_widen(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A REST write keeps or narrows an entry's access; it cannot widen it,
    and once narrowed to `read` the entry no longer accepts REST writes."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "doc", 1, "readwrite")

    status, _ = _rest(
        storage_app,
        "set_persistent",
        "doc",
        json={"value": 2, "frontendAccess": "read"},
    )
    assert status == 200
    assert _stored_access(session, "doc") == "read"

    status, _ = _rest(
        storage_app,
        "set_persistent",
        "doc",
        json={"value": 3, "frontendAccess": "readwrite"},
    )
    assert status == 403
    assert _stored_access(session, "doc") == "read"
    assert _rest(storage_app, "get_persistent", "doc")[1]["result"] == 2
    status, _ = _rest(storage_app, "delete_persistent", "doc")
    assert status == 403
    assert _backend_get(storage_app, "doc") == 2


@patch("superset.extensions.storage.utils.get_extensions")
def test_rest_create_is_readwrite_unless_narrowed(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A new entry created over REST is `readwrite` unless the body asks for
    `read`."""
    mock_get_ext.return_value = _extension()

    _rest(storage_app, "set_persistent", "a", json={"value": 1})
    _rest(
        storage_app,
        "set_persistent",
        "b",
        json={"value": 1, "frontendAccess": "read"},
    )

    assert _stored_access(session, "a") == "readwrite"
    assert _stored_access(session, "b") == "read"


@pytest.mark.parametrize(
    ("handler", "body"),
    [
        ("set_persistent", {"value": 1, "frontendAccess": "none"}),
        ("set_ephemeral", {"value": 1, "ttl": 60, "frontendAccess": "none"}),
    ],
)
@patch("superset.extensions.storage.utils.get_extensions")
def test_rest_write_cannot_set_none(
    mock_get_ext: MagicMock,
    handler: str,
    body: dict[str, Any],
    storage_app: Flask,
    session: Session,
) -> None:
    """REST may not store an entry as `none`, which it could then neither see
    nor remove; only the backend sets it. Refused with 400 before anything is
    written, on a new key and on an existing one."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "open", 1, "readwrite")
    _backend_set_ephemeral(storage_app, "open", 1, "readwrite")
    get_handler = handler.replace("set_", "get_")

    assert _rest(storage_app, handler, "new", json=body)[0] == 400
    assert _rest(storage_app, handler, "open", json=body)[0] == 400

    assert _stored_access(session, "new") is None
    assert _rest(storage_app, get_handler, "new")[1]["result"] is None
    assert _rest(storage_app, get_handler, "open")[1]["result"] == 1


@patch("superset.extensions.storage.utils.get_extensions")
def test_user_scoped_storage_ignores_frontend_access(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Without `?shared=true` the routes serve the caller's own entries as
    before, whatever access level they were written with."""
    mock_get_ext.return_value = _extension()

    status, _ = _rest(
        storage_app, "set_persistent", "mine", query="", json={"value": "x"}
    )
    assert status == 200
    assert _rest(storage_app, "get_persistent", "mine", query="") == (
        200,
        {"result": "x", "codec": "json", "isBinary": False},
    )
    assert _rest(storage_app, "list_persistent", query="")[1]["count"] == 1
    assert _rest(storage_app, "delete_persistent", "mine", query="")[0] == 200
    assert _rest(storage_app, "list_persistent", query="")[1]["count"] == 0


@pytest.mark.parametrize("requested", ["readwrite", "none", "bogus"])
@patch("superset.extensions.storage.utils.get_extensions")
def test_user_scoped_write_ignores_frontend_access_in_the_body(
    mock_get_ext: MagicMock, requested: str, storage_app: Flask, session: Session
) -> None:
    """A user-scoped PUT ignores `frontendAccess`: the value is neither
    checked nor stored, so user-scoped rows keep the default."""
    mock_get_ext.return_value = _extension()
    body = {"value": "x", "frontendAccess": requested}

    status, _ = _rest(storage_app, "set_persistent", "mine", query="", json=body)
    assert status == 200
    status, _ = _rest(
        storage_app, "set_ephemeral", "mine", query="", json={**body, "ttl": 60}
    )
    assert status == 200

    stored = (
        session.query(ExtensionStorage.frontend_access)
        .filter_by(extension_id=EXTENSION_ID, key="mine", user_fk=7)
        .scalar()
    )
    assert stored == "none"
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    assert [envelope["frontend_access"] for envelope in cache.data.values()] == ["none"]


# ── Tier 2 ────────────────────────────────────────────────────────────────────


def _backend_set_ephemeral(
    app: Flask, key: str, value: Any, access: FrontendAccess
) -> None:
    with app.test_request_context(), use_context(create_context()):
        g.user = MagicMock(id=1)
        EphemeralState.shared.set(
            key, value, EphemeralSetOptions(ttl=60, frontend_access=access)
        )


def _backend_get_ephemeral(app: Flask, key: str) -> Any:
    with app.test_request_context(), use_context(create_context()):
        g.user = MagicMock(id=1)
        return EphemeralState.shared.get(key)


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_none_entry_is_hidden_and_kept(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Tier 2 follows the same rules: GET, DELETE and PUT on a `none` entry
    answer as for a missing key, and the entry keeps its value."""
    mock_get_ext.return_value = _extension()
    _backend_set_ephemeral(storage_app, "secret", {"v": 1}, "none")

    hidden = _rest(storage_app, "get_ephemeral", "secret")
    assert hidden == _rest(storage_app, "get_ephemeral", "never-written")
    assert hidden == (200, {"result": None})
    assert _rest(storage_app, "delete_ephemeral", "secret") == _rest(
        storage_app, "delete_ephemeral", "never-written"
    )
    body = {"value": 2, "ttl": 60}
    hidden = _rest(storage_app, "set_ephemeral", "secret", json=body)
    assert hidden == _rest(storage_app, "set_ephemeral", "never-written", json=body)
    assert hidden[0] == 200
    assert _backend_get_ephemeral(storage_app, "secret") == {"v": 1}


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_rest_create_cannot_hold_a_key_against_the_backend(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A Tier 2 key REST creates first goes back to the backend once the
    backend writes it."""
    mock_get_ext.return_value = _extension()
    status, _ = _rest(
        storage_app, "set_ephemeral", "slot", json={"value": "rest", "ttl": 60}
    )
    assert status == 200
    assert _rest(storage_app, "get_ephemeral", "slot")[1]["result"] == "rest"

    _backend_set_ephemeral(storage_app, "slot", "backend", "none")

    assert _rest(storage_app, "get_ephemeral", "slot") == (200, {"result": None})
    status, _ = _rest(
        storage_app, "set_ephemeral", "slot", json={"value": "again", "ttl": 60}
    )
    assert status == 200
    assert _backend_get_ephemeral(storage_app, "slot") == "backend"


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_rest_write_can_narrow_but_never_widen(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A Tier 2 REST write keeps or narrows an entry's access, never widens
    it."""
    mock_get_ext.return_value = _extension()
    _backend_set_ephemeral(storage_app, "doc", 1, "readwrite")

    body = {"value": 2, "ttl": 60, "frontendAccess": "read"}
    assert _rest(storage_app, "set_ephemeral", "doc", json=body)[0] == 200
    body = {"value": 3, "ttl": 60, "frontendAccess": "readwrite"}
    assert _rest(storage_app, "set_ephemeral", "doc", json=body)[0] == 403
    assert _rest(storage_app, "delete_ephemeral", "doc")[0] == 403
    assert _rest(storage_app, "get_ephemeral", "doc")[1]["result"] == 2


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_entries_written_before_access_levels_are_backend_only(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A Tier 2 envelope without `frontend_access` counts as `none`."""
    mock_get_ext.return_value = _extension()
    _backend_set_ephemeral(storage_app, "old", "v", "readwrite")
    assert _rest(storage_app, "get_ephemeral", "old")[1]["result"] == "v"

    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    for envelope in cache.data.values():
        del envelope["frontend_access"]

    assert _rest(storage_app, "get_ephemeral", "old") == (200, {"result": None})


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_shared_writes_are_serialized_per_key(
    mock_get_ext: MagicMock, storage_app: Flask, ephemeral_shared_lock: MagicMock
) -> None:
    """Shared Tier 2 writes and deletes, from REST and from the backend, hold
    a lock on the key across the access check and the write, so a backend
    write taking the key back cannot land in between. User-scoped writes do
    not lock."""
    mock_get_ext.return_value = _extension()

    _rest(storage_app, "set_ephemeral", "k", json={"value": 1, "ttl": 60})
    _rest(storage_app, "delete_ephemeral", "k")
    _backend_set_ephemeral(storage_app, "k", 2, "none")
    locked = [
        call.kwargs
        for call in ephemeral_shared_lock.call_args_list
        if call.kwargs["namespace"] == "extension_ephemeral_shared"
    ]
    assert (
        locked
        == [
            {
                "namespace": "extension_ephemeral_shared",
                "ttl_seconds": 5,
                "extension_id": EXTENSION_ID,
                "key": "k",
            }
        ]
        * 3
    )

    ephemeral_shared_lock.reset_mock()
    _rest(storage_app, "set_ephemeral", "k", query="", json={"value": 1, "ttl": 60})
    ephemeral_shared_lock.assert_not_called()


def _set_shared_key_limit(app: Flask, limit: int | None) -> None:
    app.config["EXTENSIONS_EPHEMERAL_STORAGE"]["MAX_REST_SHARED_KEYS"] = limit


def _rest_create(
    app: Flask, key: str, ttl: int = 60, query: str = "?shared=true"
) -> int:
    return _rest(
        app, "set_ephemeral", key, query=query, json={"value": key, "ttl": ttl}
    )[0]


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_rest_shared_key_limit(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """REST can create MAX_REST_SHARED_KEYS shared keys per extension; past
    that a new key gets a 413 and stores nothing, while updates, user-scoped
    keys and backend writes still go through."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)

    assert _rest_create(storage_app, "a") == 200
    assert _rest_create(storage_app, "b") == 200
    status, body = _rest(
        storage_app, "set_ephemeral", "c", json={"value": "c", "ttl": 60}
    )
    assert status == 413
    assert "limit of 2 shared keys" in body["message"]
    assert _rest(storage_app, "get_ephemeral", "c") == (200, {"result": None})

    assert _rest_create(storage_app, "a") == 200
    assert _rest_create(storage_app, "mine", query="") == 200
    _backend_set_ephemeral(storage_app, "from-backend", 1, "readwrite")
    assert _backend_get_ephemeral(storage_app, "from-backend") == 1
    # Updating a key the backend created takes no slot either.
    body = {"value": 2, "ttl": 60}
    assert _rest(storage_app, "set_ephemeral", "from-backend", json=body)[0] == 200
    assert _rest_create(storage_app, "c") == 413


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_rest_delete_frees_a_shared_key_slot(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A REST delete frees the key's slot, also when the cache already
    evicted the entry."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    assert _rest_create(storage_app, "a") == 200
    assert _rest_create(storage_app, "b") == 200

    assert _rest(storage_app, "delete_ephemeral", "a")[0] == 200
    assert _rest_create(storage_app, "c") == 200
    assert _rest_create(storage_app, "d") == 413

    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    del cache.data[f"superset-ext:{EXTENSION_ID}:shared:b"]
    assert _rest(storage_app, "delete_ephemeral", "b")[0] == 200
    assert _rest_create(storage_app, "d") == 200


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_rest_shared_keys_count_until_their_ttl(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A key's slot frees once its latest TTL runs out, so rewriting a key
    with a longer TTL keeps it counted."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    with patch.object(ephemeral_dao, "_now", return_value=1000.0):
        assert _rest_create(storage_app, "short", ttl=10) == 200
        assert _rest_create(storage_app, "long", ttl=10) == 200
        assert _rest_create(storage_app, "long", ttl=500) == 200
        assert _rest_create(storage_app, "c") == 413

    with patch.object(ephemeral_dao, "_now", return_value=1100.0):
        assert _rest_create(storage_app, "c") == 200
        assert _rest_create(storage_app, "d") == 413


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_rest_shared_key_limit_default_and_off(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Without a MAX_REST_SHARED_KEYS entry the default applies; None turns
    the limit off."""
    mock_get_ext.return_value = _extension()
    assert (
        "MAX_REST_SHARED_KEYS" not in storage_app.config["EXTENSIONS_EPHEMERAL_STORAGE"]
    )
    with patch.object(ephemeral_dao, "DEFAULT_MAX_REST_SHARED_KEYS", 1):
        assert _rest_create(storage_app, "a") == 200
        assert _rest_create(storage_app, "b") == 413

        _set_shared_key_limit(storage_app, None)
        assert _rest_create(storage_app, "b") == 200
        assert _rest_create(storage_app, "c") == 200


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_shared_key_count_is_locked_per_extension(
    mock_get_ext: MagicMock, storage_app: Flask, ephemeral_shared_lock: MagicMock
) -> None:
    """REST shared writes and deletes update the count under a lock on the
    extension, held inside the key's lock; backend writes to keys REST didn't
    create don't touch it."""
    mock_get_ext.return_value = _extension()
    events: list[str] = []

    @contextmanager
    def lock(**kwargs: Any) -> Iterator[None]:
        name = "index" if "key" not in kwargs else "key"
        events.append(f"enter {name}")
        yield
        events.append(f"exit {name}")

    ephemeral_shared_lock.side_effect = lock
    nested = ["enter key", "enter index", "exit index", "exit key"]

    _rest_create(storage_app, "k")
    assert events == nested
    events.clear()
    _rest(storage_app, "delete_ephemeral", "k")
    assert events == nested

    events.clear()
    _backend_set_ephemeral(storage_app, "k", 2, "readwrite")
    assert events == ["enter key", "exit key"]

    # A missing key may be one the cache evicted while its slot was counted.
    events.clear()
    _backend_remove_ephemeral(storage_app, "missing")
    assert events == nested


def _index(app: Flask) -> dict[str, float] | None:
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    return cache.data.get(f"superset-ext:{EXTENSION_ID}:rest-shared-index")


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_update_after_index_entry_lapses_is_recounted(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A REST-created key keeps counting when its index entry lapses or is
    evicted before the key: the next update takes its slot again."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    with patch.object(ephemeral_dao, "_now", return_value=1000.0):
        assert _rest_create(storage_app, "a", ttl=10) == 200
        assert _rest_create(storage_app, "b", ttl=500) == 200
    with patch.object(ephemeral_dao, "_now", return_value=1010.001):
        assert _rest_create(storage_app, "a", ttl=500) == 200
        assert _rest_create(storage_app, "c", ttl=500) == 413

        cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
        del cache.data[f"superset-ext:{EXTENSION_ID}:rest-shared-index"]
        assert _rest_create(storage_app, "a", ttl=500) == 200
        assert _rest_create(storage_app, "b", ttl=500) == 200
        assert _rest_create(storage_app, "c", ttl=500) == 413


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_update_of_a_rest_created_key_is_never_refused(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """An update of a REST-created key whose index entry lapsed takes its
    slot again even when new keys filled the limit meanwhile."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    with patch.object(ephemeral_dao, "_now", return_value=1000.0):
        assert _rest_create(storage_app, "a", ttl=10) == 200
        assert _rest_create(storage_app, "b", ttl=500) == 200
    with patch.object(ephemeral_dao, "_now", return_value=1010.001):
        assert _rest_create(storage_app, "c", ttl=500) == 200
        assert _rest_create(storage_app, "a", ttl=500) == 200
        assert len(_index(storage_app) or {}) == 3
        assert _rest_create(storage_app, "d", ttl=500) == 413


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_failed_backend_overwrite_keeps_the_slot(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A backend overwrite frees the slot only once its value is stored, so
    a failed write leaves the REST-created value counted."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "a") == 200

    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    with (
        patch.object(cache, "set", side_effect=RuntimeError("cache down")),
        pytest.raises(RuntimeError),
    ):
        _backend_set_ephemeral(storage_app, "a", 2, "readwrite")
    assert _backend_get_ephemeral(storage_app, "a") == "a"
    assert len(_index(storage_app) or {}) == 1
    assert _rest_create(storage_app, "b") == 413


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_index_lives_as_long_as_its_longest_key(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """The index's cache timeout follows its longest-lived entry."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    index_key = f"superset-ext:{EXTENSION_ID}:rest-shared-index"
    with patch.object(ephemeral_dao, "_now", return_value=1000.0):
        assert _rest_create(storage_app, "a", ttl=10) == 200
        assert cache.timeouts[index_key] == 10
        assert _rest_create(storage_app, "b", ttl=500) == 200
        assert cache.timeouts[index_key] == 500


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_recreating_an_evicted_key_keeps_one_slot(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Re-creating a key the cache evicted, while the index still holds it,
    reuses its slot."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    assert _rest_create(storage_app, "a") == 200
    assert _rest_create(storage_app, "b") == 200

    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    del cache.data[f"superset-ext:{EXTENSION_ID}:shared:b"]
    assert _rest_create(storage_app, "b") == 200
    assert len(_index(storage_app) or {}) == 2
    assert _rest_create(storage_app, "c") == 413


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_hidden_and_read_only_puts_take_no_slot(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A PUT to a hidden or read-only key takes no slot, and at the limit a
    PUT to a hidden key answers as one to a missing key."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    _backend_set_ephemeral(storage_app, "hidden", 1, "none")
    _backend_set_ephemeral(storage_app, "ro", 1, "read")

    body = {"value": 2, "ttl": 60}
    assert _rest(storage_app, "set_ephemeral", "hidden", json=body)[0] == 200
    assert _rest(storage_app, "set_ephemeral", "ro", json=body)[0] == 403
    assert _index(storage_app) is None
    assert _rest_create(storage_app, "a") == 200

    missing = _rest(storage_app, "set_ephemeral", "missing", json=body)
    assert missing[0] == 413
    assert _rest(storage_app, "set_ephemeral", "hidden", json=body) == missing
    assert _backend_get_ephemeral(storage_app, "hidden") == 1


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_emptied_index_is_deleted(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    assert _rest_create(storage_app, "a") == 200
    assert _index(storage_app) is not None
    assert _rest(storage_app, "delete_ephemeral", "a")[0] == 200
    assert _index(storage_app) is None


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_unchanged_index_is_not_written_back(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Writes that leave the index as it was don't rewrite it."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    index_key = f"superset-ext:{EXTENSION_ID}:rest-shared-index"
    _backend_set_ephemeral(storage_app, "from-backend", 1, "readwrite")
    with patch.object(ephemeral_dao, "_now", return_value=1000.0):
        assert _rest_create(storage_app, "a", ttl=500) == 200
        cache.writes.clear()
        assert _rest_create(storage_app, "a", ttl=10) == 200
        assert _rest_create(storage_app, "from-backend") == 200
        assert _rest(storage_app, "delete_ephemeral", "never-written")[0] == 200
    assert index_key not in cache.writes


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_shortening_a_ttl_keeps_the_longer_count(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Shortening a key's TTL doesn't shorten its slot, so a failed value
    write can't leave the older, longer-lived value uncounted."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    with patch.object(ephemeral_dao, "_now", return_value=1000.0):
        assert _rest_create(storage_app, "a", ttl=500) == 200
        assert _rest_create(storage_app, "a", ttl=10) == 200
    with patch.object(ephemeral_dao, "_now", return_value=1100.0):
        assert _rest_create(storage_app, "b") == 413


@patch("superset.extensions.storage.utils.get_extensions")
@pytest.mark.parametrize("backend_write", ["remove", "overwrite"])
def test_ephemeral_backend_remove_or_overwrite_frees_a_slot(
    mock_get_ext: MagicMock, storage_app: Flask, backend_write: str
) -> None:
    """The backend can free the slot of a key the frontend can no longer
    change, by removing or overwriting it."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    body = {"value": 1, "ttl": 60, "frontendAccess": "read"}
    assert _rest(storage_app, "set_ephemeral", "a", json=body)[0] == 200
    assert _rest(storage_app, "delete_ephemeral", "a")[0] == 403
    assert _rest_create(storage_app, "b") == 413

    if backend_write == "remove":
        _backend_remove_ephemeral(storage_app, "a")
    else:
        _backend_set_ephemeral(storage_app, "a", 2, "readwrite")
    assert _rest_create(storage_app, "b") == 200
    # A REST update to the key the backend now owns takes no slot.
    if backend_write == "overwrite":
        assert _rest_create(storage_app, "a") == 200
        assert len(_index(storage_app) or {}) == 1


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_backend_remove_frees_the_slot_of_an_evicted_key(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A backend remove frees the slot even when the cache already evicted
    the entry."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "a") == 200

    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    del cache.data[f"superset-ext:{EXTENSION_ID}:shared:a"]
    assert _rest_create(storage_app, "b") == 413

    _backend_remove_ephemeral(storage_app, "a")
    assert _rest_create(storage_app, "b") == 200


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_turning_the_limit_off_clears_the_index(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """With the limit off, the next REST write to a new or REST-created
    shared key drops the index, so turning it back on starts a fresh count.
    A REST update of a backend-created key leaves it."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "a") == 200
    _backend_set_ephemeral(storage_app, "from-backend", 1, "readwrite")
    _set_shared_key_limit(storage_app, None)
    assert _rest_create(storage_app, "from-backend") == 200
    assert _index(storage_app) is not None
    assert _rest_create(storage_app, "b") == 200
    assert _index(storage_app) is None

    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "c") == 200
    assert _rest_create(storage_app, "d") == 413


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_key_limit_is_logged_and_names_the_extension(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "a") == 200
    with patch.object(ephemeral_dao.logger, "warning") as warning:
        status, body = _rest(
            storage_app, "set_ephemeral", "b", json={"value": 1, "ttl": 60}
        )
    assert status == 413
    assert f"Extension '{EXTENSION_ID}'" in body["message"]
    warning.assert_called_once()
    assert EXTENSION_ID in warning.call_args.args
    assert 1 in warning.call_args.args


@patch("superset.extensions.storage.utils.get_extensions")
@pytest.mark.parametrize("handler", ["set_ephemeral", "delete_ephemeral"])
def test_ephemeral_lock_timeout_is_a_503(
    mock_get_ext: MagicMock,
    storage_app: Flask,
    ephemeral_shared_lock: MagicMock,
    handler: str,
) -> None:
    mock_get_ext.return_value = _extension()
    ephemeral_shared_lock.side_effect = AcquireDistributedLockFailedException("held")
    with patch("backoff._sync.time.sleep"):
        response = _rest_response(
            storage_app, handler, "k", json={"value": 1, "ttl": 60}
        )
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "2"
    assert response.cache_control.no_store


@patch("superset.extensions.storage.utils.get_extensions")
@pytest.mark.parametrize("limit", ["1000", -1, 1.5, True])
def test_ephemeral_invalid_key_limit_is_reported(
    mock_get_ext: MagicMock, storage_app: Flask, limit: Any
) -> None:
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, limit)
    status, body = _rest(
        storage_app, "set_ephemeral", "a", json={"value": 1, "ttl": 60}
    )
    assert status == 500
    assert "MAX_REST_SHARED_KEYS" in body["message"]
    assert repr(limit) not in body["message"]
    assert _backend_get_ephemeral(storage_app, "a") is None


def _backend_remove_ephemeral(app: Flask, key: str) -> None:
    with app.test_request_context(), use_context(create_context()):
        g.user = MagicMock(id=1)
        EphemeralState.shared.remove(key)


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_invalid_key_limit_fails_a_rest_delete_before_it_deletes(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A REST delete under an invalid limit is refused with the value still
    in place, and the response leaves the configured value out."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    assert _rest_create(storage_app, "a") == 200
    _set_shared_key_limit(storage_app, "2")  # type: ignore[arg-type]

    status, body = _rest(storage_app, "delete_ephemeral", "a")
    assert status == 500
    assert "MAX_REST_SHARED_KEYS" in body["message"]
    assert "'2'" not in body["message"]
    assert _backend_get_ephemeral(storage_app, "a") == "a"
    assert len(_index(storage_app) or {}) == 1


@patch("superset.extensions.storage.utils.get_extensions")
@pytest.mark.parametrize("backend_write", ["remove", "overwrite"])
def test_ephemeral_invalid_key_limit_leaves_backend_writes_alone(
    mock_get_ext: MagicMock, storage_app: Flask, backend_write: str
) -> None:
    """Backend writes aren't limited, so an invalid limit doesn't stop a
    backend remove or overwrite of a REST-created key, which still frees its
    slot."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 2)
    assert _rest_create(storage_app, "a") == 200
    _set_shared_key_limit(storage_app, "2")  # type: ignore[arg-type]

    if backend_write == "remove":
        _backend_remove_ephemeral(storage_app, "a")
        assert _backend_get_ephemeral(storage_app, "a") is None
    else:
        _backend_set_ephemeral(storage_app, "a", 2, "readwrite")
        assert _backend_get_ephemeral(storage_app, "a") == 2
    assert _index(storage_app) is None


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_backend_overwrite_frees_the_slot_after_a_held_lock(
    mock_get_ext: MagicMock, storage_app: Flask, ephemeral_shared_lock: MagicMock
) -> None:
    """A backend overwrite that finds the index lock held is retried, and the
    retry still frees the key's slot."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "a") == 200
    refusals = [LockAlreadyHeldException("held")]

    @contextmanager
    def lock(**kwargs: Any) -> Iterator[None]:
        if "key" not in kwargs and refusals:
            raise refusals.pop()
        yield

    ephemeral_shared_lock.side_effect = lock
    with patch("backoff._sync.time.sleep"):
        _backend_set_ephemeral(storage_app, "a", 2, "readwrite")
    assert not refusals
    assert _backend_get_ephemeral(storage_app, "a") == 2
    assert _rest_create(storage_app, "b") == 200


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_backend_overwrite_goes_through_if_the_index_lock_stays_held(
    mock_get_ext: MagicMock, storage_app: Flask, ephemeral_shared_lock: MagicMock
) -> None:
    """The count is best-effort, so its lock can't stop the backend from taking a
    key back to `"none"`. The last try writes the value, holding the key's own
    lock, and leaves the slot counted until its TTL."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "a") == 200
    index = _index(storage_app)
    assert index
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    store = cache.set
    held: list[str] = []
    index_tries: list[bool] = []
    writes: list[tuple[str, list[str]]] = []

    @contextmanager
    def lock(**kwargs: Any) -> Iterator[None]:
        if "key" not in kwargs:
            index_tries.append(bool(writes))
            raise LockAlreadyHeldException("held")
        held.append(kwargs["key"])
        try:
            yield
        finally:
            held.remove(kwargs["key"])

    def record(key: str, value: Any, timeout: int | None = None) -> Any:
        writes.append((key, list(held)))
        return store(key, value, timeout)

    ephemeral_shared_lock.side_effect = lock
    with (
        patch("backoff._sync.time.sleep"),
        patch.object(cache, "set", side_effect=record),
        patch.object(ephemeral_dao.logger, "warning") as warning,
    ):
        _backend_set_ephemeral(storage_app, "a", 2, "none")

    # Every try asked for the index lock before anything was written.
    assert index_tries == [False] * ephemeral_dao.LOCK_MAX_TRIES
    assert writes == [(f"superset-ext:{EXTENSION_ID}:shared:a", ["a"])]
    warning.assert_called_once()
    assert EXTENSION_ID in warning.call_args.args
    assert _backend_get_ephemeral(storage_app, "a") == 2
    assert _index(storage_app) == index

    ephemeral_shared_lock.side_effect = None
    assert _rest(storage_app, "get_ephemeral", "a") == (200, {"result": None})
    assert _rest_create(storage_app, "b") == 413
    with patch.object(ephemeral_dao, "_now", return_value=max(index.values()) + 1):
        assert _rest_create(storage_app, "b") == 200


@patch("superset.extensions.storage.utils.get_extensions")
@pytest.mark.parametrize("from_rest", [False, True])
def test_ephemeral_overwrite_writes_nothing_if_a_lock_it_needs_stays_held(
    mock_get_ext: MagicMock,
    storage_app: Flask,
    ephemeral_shared_lock: MagicMock,
    from_rest: bool,
) -> None:
    """A backend overwrite needs the key's own lock, and a REST one the index
    lock too; either raises with the old value and its slot in place."""
    mock_get_ext.return_value = _extension()
    assert _rest_create(storage_app, "a") == 200
    index = _index(storage_app)

    @contextmanager
    def lock(**kwargs: Any) -> Iterator[None]:
        if from_rest == ("key" not in kwargs):
            raise LockAlreadyHeldException("held")
        yield

    ephemeral_shared_lock.side_effect = lock
    with patch("backoff._sync.time.sleep"):
        if from_rest:
            assert _rest_create(storage_app, "a") == 503
        else:
            with pytest.raises(AcquireDistributedLockFailedException):
                _backend_set_ephemeral(storage_app, "a", 2, "readwrite")
    assert _backend_get_ephemeral(storage_app, "a") == "a"
    assert _index(storage_app) == index


@patch("superset.extensions.storage.utils.get_extensions")
@pytest.mark.parametrize("backend_write", ["remove", "overwrite"])
def test_ephemeral_refused_cache_write_keeps_the_slot(
    mock_get_ext: MagicMock, storage_app: Flask, backend_write: str
) -> None:
    """Some cache backends report a failed write by returning False. The
    REST-created value is then still stored, so it stays counted."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "a") == 200

    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    if backend_write == "remove":
        value_key = f"superset-ext:{EXTENSION_ID}:shared:a"
        delete = cache.delete

        def refuse_value(key: str) -> Any:
            return False if key == value_key else delete(key)

        with patch.object(cache, "delete", side_effect=refuse_value):
            _backend_remove_ephemeral(storage_app, "a")
    else:
        with patch.object(cache, "set", return_value=False):
            _backend_set_ephemeral(storage_app, "a", 2, "readwrite")
    assert _backend_get_ephemeral(storage_app, "a") == "a"
    assert len(_index(storage_app) or {}) == 1
    assert _rest_create(storage_app, "b") == 413


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_refused_index_write_is_logged(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """An index the cache refuses to store (memcached does past its item size
    limit) leaves the count too low, which is logged."""
    mock_get_ext.return_value = _extension()
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    store = cache.set

    def refuse_index(key: str, value: Any, timeout: int | None = None) -> Any:
        if key.endswith(":rest-shared-index"):
            return False
        return store(key, value, timeout)

    with (
        patch.object(cache, "set", side_effect=refuse_index),
        patch.object(ephemeral_dao.logger, "warning") as warning,
    ):
        assert _rest_create(storage_app, "a") == 200
        assert _rest_create(storage_app, "b") == 200
    warning.assert_called_once()
    assert EXTENSION_ID in warning.call_args.args


class _CodecCache(_DictCache):
    """Stores encoded values, as `SupersetMetastoreCache` does, so that
    changing `codec` leaves older entries undecodable."""

    codec: KeyValueCodec = JsonKeyValueCodec()

    def get(self, key: str) -> Any:
        stored = self.data.get(key)
        return None if stored is None else self.codec.decode(stored)

    def set(self, key: str, value: Any, timeout: int | None = None) -> None:
        super().set(key, self.codec.encode(value), timeout)


@pytest.fixture
def codec_changed_app(storage_app: Flask) -> Iterator[Flask]:
    """`storage_app` holding a REST-created shared key `a` and its index, both
    written before the cache's codec changed."""
    cache = _CodecCache()
    cache_manager = ephemeral_dao.cache_manager
    with (
        patch.object(cache_manager, "extension_ephemeral_state_cache", cache),
        patch("superset.extensions.storage.utils.get_extensions") as mock_get_ext,
    ):
        mock_get_ext.return_value = _extension()
        assert _rest_create(storage_app, "a") == 200
        cache.codec = PickleKeyValueCodec()
        yield storage_app


def test_ephemeral_backend_set_replaces_an_undecodable_entry(
    codec_changed_app: Flask,
) -> None:
    with patch.object(ephemeral_dao.logger, "warning") as warning:
        _backend_set_ephemeral(codec_changed_app, "a", 2, "readwrite")
    warning.assert_called_once()
    assert _backend_get_ephemeral(codec_changed_app, "a") == 2


def test_ephemeral_backend_remove_deletes_an_undecodable_entry(
    codec_changed_app: Flask,
) -> None:
    """The entry goes, and so does the index the cache can't decode either."""
    with patch.object(ephemeral_dao.logger, "warning") as warning:
        _backend_remove_ephemeral(codec_changed_app, "a")
    assert warning.call_count == 2
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    assert cache.data == {}


def test_ephemeral_turning_the_limit_off_clears_an_undecodable_index(
    codec_changed_app: Flask,
) -> None:
    _set_shared_key_limit(codec_changed_app, None)
    assert _rest_create(codec_changed_app, "b") == 200
    assert _index(codec_changed_app) is None


@pytest.mark.parametrize("handler", ["set_ephemeral", "delete_ephemeral"])
def test_ephemeral_rest_does_not_replace_an_undecodable_entry(
    codec_changed_app: Flask, handler: str
) -> None:
    """The entry's access level can't be read, so the frontend may not write
    over it or delete it."""
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    before = dict(cache.data)
    with patch("flask_appbuilder.api.logging"):
        status, _ = _rest(codec_changed_app, handler, "a", json={"value": 2, "ttl": 60})
    assert status == 500
    assert cache.data == before


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_backend_write_raises_when_the_cache_is_down(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Only a decoding failure counts as a missing entry."""
    mock_get_ext.return_value = _extension()
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    with (
        patch.object(cache, "get", side_effect=RuntimeError("cache down")),
        pytest.raises(RuntimeError),
    ):
        _backend_set_ephemeral(storage_app, "a", 2, "readwrite")
    assert cache.data == {}


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_key_limit_warning_is_throttled_per_extension(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Repeated refusals log one warning per extension per window."""
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 0)
    with patch.object(ephemeral_dao.logger, "warning") as warning:
        for _attempt in range(3):
            assert _rest_create(storage_app, "a") == 413
        warning.assert_called_once()

        with storage_app.app_context():
            with pytest.raises(ephemeral_dao.ExtensionEphemeralKeyLimitReached):
                ephemeral_dao._record_rest_write("other.ext", "a", 60, 0)
        assert warning.call_count == 2

        with patch.object(ephemeral_dao, "LIMIT_WARNING_INTERVAL_SECONDS", 0):
            assert _rest_create(storage_app, "a") == 413
        assert warning.call_count == 3


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_update_past_the_limit_is_logged(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    mock_get_ext.return_value = _extension()
    _set_shared_key_limit(storage_app, 1)
    assert _rest_create(storage_app, "a") == 200
    cache = ephemeral_dao.cache_manager.extension_ephemeral_state_cache
    del cache.data[f"superset-ext:{EXTENSION_ID}:rest-shared-index"]
    assert _rest_create(storage_app, "b") == 200
    with patch.object(ephemeral_dao.logger, "warning") as warning:
        assert _rest_create(storage_app, "a") == 200
        warning.assert_called_once()
        assert EXTENSION_ID in warning.call_args.args
        # It holds a slot again, so the next update has nothing to report.
        assert _rest_create(storage_app, "a") == 200
        warning.assert_called_once()


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_user_scoped_write_leaves_the_index(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A user-scoped write never touches the shared index, even if a caller
    passes `from_rest`."""
    mock_get_ext.return_value = _extension()
    assert _rest_create(storage_app, "a") == 200
    with storage_app.test_request_context():
        g.user = MagicMock(id=7)
        ephemeral_dao.ExtensionEphemeralDAO.set(
            EXTENSION_ID, "mine", 1, 60, shared=False, from_rest=True
        )
    assert len(_index(storage_app) or {}) == 1


def test_config_default_key_limit_matches_the_dao() -> None:
    from superset import config

    assert (
        config.EXTENSIONS_EPHEMERAL_STORAGE["MAX_REST_SHARED_KEYS"]
        == ephemeral_dao.DEFAULT_MAX_REST_SHARED_KEYS
    )


@patch("superset.extensions.storage.utils.get_extensions")
def test_persistent_rest_delete_rechecks_access_in_the_delete(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """The REST delete repeats the access check in the DELETE statement, so a
    row the backend takes back after the delete's select survives it."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "doc", 1, "none")

    # Stands in for the row having been `readwrite` when it was selected.
    with patch(
        "superset.extensions.storage.persistent_dao.check_delete", return_value=True
    ):
        _rest(storage_app, "delete_persistent", "doc")

    assert _backend_get(storage_app, "doc") == 1


@patch("superset.extensions.storage.utils.get_extensions")
def test_persistent_rest_write_rechecks_access_in_the_update(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """The REST write repeats the access check in the UPDATE statement, so a
    row the backend takes back after the write's select keeps its value, and
    the request is answered by the row's current access: as for a missing
    key when it is now `none`, 403 when it is now `read`."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "doc", 1, "none")
    _backend_set(storage_app, "shown", 1, "read")
    real = storage_access.access_for_write

    for key, expected_status in (("doc", 200), ("shown", 403)):
        # The first check stands in for a select that still saw the row as
        # `readwrite`; the recheck after the UPDATE runs for real.
        checks: list[Any] = ["readwrite", real]
        with patch(
            "superset.extensions.storage.persistent_dao.access_for_write",
            side_effect=lambda *args, checks=checks: (
                checks.pop(0) if isinstance(checks[0], str) else checks[0](*args)
            ),
        ):
            status, _ = _rest(storage_app, "set_persistent", key, json={"value": 2})
        assert status == expected_status
        assert _backend_get(storage_app, key) == 1

    assert _stored_access(session, "doc") == "none"
    assert _stored_access(session, "shown") == "read"


@patch("superset.extensions.storage.utils.get_extensions")
def test_backend_overwrite_stores_its_access_level_over_a_stale_copy(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A backend write stores its value and access level even when the
    session still holds the row as it was before another writer changed
    both."""
    mock_get_ext.return_value = _extension()
    _backend_set(storage_app, "doc", 1, "none")
    held = session.query(ExtensionStorage).filter_by(key="doc").one()
    session.query(ExtensionStorage).filter_by(id=held.id).update(
        {
            ExtensionStorage.frontend_access: "read",
            ExtensionStorage.value: b"99",
        },
        synchronize_session=False,
    )
    assert held.frontend_access == "none"

    _backend_set(storage_app, "doc", 1, "none")

    assert (
        session.query(ExtensionStorage.frontend_access).filter_by(id=held.id).scalar()
        == "none"
    )
    assert _rest(storage_app, "get_persistent", "doc") == (200, {"result": None})
    assert _backend_get(storage_app, "doc") == 1


# ── Access level arithmetic ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("readwrite", "read", "read"),
        ("read", "readwrite", "read"),
        ("none", "readwrite", "none"),
        ("readwrite", "readwrite", "readwrite"),
        ("bogus", "readwrite", "none"),
    ],
)
def test_narrower(first: str, second: str, expected: str) -> None:
    assert narrower(first, second) == expected


@pytest.mark.parametrize(
    ("requested", "current", "from_rest", "expected"),
    [
        (None, None, False, "none"),
        ("read", "none", False, "read"),
        (None, "readwrite", False, "none"),
        ("bogus", None, False, "none"),
        (None, None, True, "readwrite"),
        ("read", None, True, "read"),
        (None, "readwrite", True, "readwrite"),
        ("none", "readwrite", True, "none"),
        ("readwrite", "readwrite", True, "readwrite"),
    ],
)
def test_access_for_write(
    requested: str | None, current: str | None, from_rest: bool, expected: str
) -> None:
    """The backend sets the level outright; a REST write keeps or narrows
    it."""
    assert access_for_write(requested, current, from_rest) == expected


def test_access_for_write_refuses_rest_writes_to_a_read_entry(app: Flask) -> None:
    Babel(app)
    with app.app_context(), pytest.raises(ExtensionStorageAccessDenied):
        access_for_write("readwrite", "read", True)


@pytest.mark.parametrize("current", ["none", "bogus"])
def test_access_for_write_reports_hidden_entries(current: str) -> None:
    """A REST write to an entry the frontend may not read raises
    `ExtensionStorageEntryHidden`, which the DAOs answer as a missing key."""
    with pytest.raises(ExtensionStorageEntryHidden):
        access_for_write("readwrite", current, True)


@pytest.mark.parametrize(
    ("level", "expected"),
    [
        ("none", "none"),
        ("read", "read"),
        ("readwrite", "readwrite"),
        ("bogus", "none"),
        (None, "none"),
    ],
)
def test_known(level: str | None, expected: str) -> None:
    assert known(level) == expected
