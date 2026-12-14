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
extension id from the URL, so what they serve of a shared entry is bounded by
the extension's `frontendSharedStorage.access` cap and by the entry's own
`frontend_access`, which only the extension's backend sets or widens.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, g
from flask_babel import Babel
from sqlalchemy.orm.session import Session
from superset_core.extensions.storage.access import FrontendAccess
from superset_core.extensions.storage.ephemeral import EphemeralSetOptions
from superset_core.extensions.storage.persistent import PersistentSetOptions
from superset_core.extensions.types import Manifest

from superset.extensions.context import use_context
from superset.extensions.storage import ephemeral_dao
from superset.extensions.storage.access import (
    access_for_write,
    ExtensionStorageAccessDenied,
    narrower,
)
from superset.extensions.storage.api import ExtensionStorageRestApi
from superset.extensions.storage.ephemeral import EphemeralState
from superset.extensions.storage.persistent import PersistentState
from superset.extensions.storage.persistent_model import ExtensionStorage
from tests.unit_tests.extensions.storage.conftest import create_context

PUBLISHER = "test-org"
NAME = "test-ext"
EXTENSION_ID = f"{PUBLISHER}.{NAME}"


class _DictCache:
    """Enough of a Flask-Caching backend for the ephemeral DAO."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.data.get(key)

    def set(self, key: str, value: Any, timeout: int | None = None) -> None:
        self.data[key] = value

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
    with (
        patch("superset.extensions.storage.persistent_dao.DistributedLock"),
        patch(
            "superset.extensions.storage.ephemeral_dao.cache_manager"
        ) as cache_manager,
    ):
        cache_manager.extension_ephemeral_state_cache = cache
        yield app


def _extension(access: str = "none", **permission: str) -> dict[str, MagicMock]:
    """`get_extensions()` result for the test extension."""
    config: dict[str, Any] = {"access": access}
    if permission:
        config["permission"] = permission
    manifest = Manifest.model_validate(
        {
            "publisher": PUBLISHER,
            "name": NAME,
            "displayName": "Test",
            "frontendSharedStorage": config,
        }
    )
    return {EXTENSION_ID: MagicMock(manifest=manifest)}


def _rest(
    app: Flask,
    handler: str,
    *args: str,
    query: str = "?shared=true",
    json: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Call a storage route as user 7 and return (status, JSON body)."""
    method = {"set": "PUT", "delete": "DELETE"}.get(handler.split("_")[0], "GET")
    with app.test_request_context(
        f"/api/v1/extensions/{PUBLISHER}/{NAME}/storage{query}",
        method=method,
        json=json,
    ):
        g.user = MagicMock(id=7)
        body, status = getattr(ExtensionStorageRestApi(), handler)(
            PUBLISHER, NAME, *args
        )
    return status, body.get_json()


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
    """A backend write that says nothing keeps the entry off REST, even when
    the extension's cap would allow more."""
    mock_get_ext.return_value = _extension("readwrite")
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
    mock_get_ext.return_value = _extension("readwrite")
    _backend_set(storage_app, "secret", {"v": 1}, "none")

    hidden = _rest(storage_app, handler, "secret")
    missing = _rest(storage_app, handler, "never-written")

    assert hidden == missing
    assert hidden[0] == 200
    assert _backend_get(storage_app, "secret") == {"v": 1}


@patch("superset.extensions.storage.utils.get_extensions")
def test_none_entry_cannot_be_overwritten(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """PUT on an entry REST may not write is refused, and the entry keeps its
    value and access level."""
    mock_get_ext.return_value = _extension("readwrite")
    _backend_set(storage_app, "secret", {"v": 1}, "none")

    status, _ = _rest(
        storage_app,
        "set_persistent",
        "secret",
        json={"value": {"v": 2}, "frontendAccess": "readwrite"},
    )

    assert status == 403
    assert _backend_get(storage_app, "secret") == {"v": 1}
    assert _stored_access(session, "secret") == "none"


@patch("superset.extensions.storage.utils.get_extensions")
def test_list_leaves_out_entries_rest_cannot_read(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Listing neither returns nor counts entries REST may not read, so their
    key names do not show."""
    mock_get_ext.return_value = _extension("readwrite")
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
def test_rest_create_cannot_hold_a_key_against_the_backend(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A key REST creates first is the backend's to take back: once the
    backend writes it with `none`, REST can no longer read, change or remove
    it."""
    mock_get_ext.return_value = _extension("readwrite")
    status, _ = _rest(storage_app, "set_persistent", "slot", json={"value": "rest"})
    assert status == 200
    assert _stored_access(session, "slot") == "readwrite"

    _backend_set(storage_app, "slot", "backend", "none")

    assert _stored_access(session, "slot") == "none"
    assert _rest(storage_app, "get_persistent", "slot") == (200, {"result": None})
    status, _ = _rest(storage_app, "set_persistent", "slot", json={"value": "again"})
    assert status == 403
    _rest(storage_app, "delete_persistent", "slot")
    assert _backend_get(storage_app, "slot") == "backend"


@patch("superset.extensions.storage.utils.get_extensions")
def test_rest_write_can_narrow_but_never_widen(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A REST write keeps or narrows an entry's access; it cannot widen it,
    and once narrowed to `read` the entry no longer accepts REST writes."""
    mock_get_ext.return_value = _extension("readwrite")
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
def test_rest_create_never_exceeds_the_cap(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A new entry created over REST gets the cap unless the body asks for
    less."""
    mock_get_ext.return_value = _extension("readwrite")

    _rest(storage_app, "set_persistent", "a", json={"value": 1})
    _rest(
        storage_app,
        "set_persistent",
        "b",
        json={"value": 1, "frontendAccess": "none"},
    )

    assert _stored_access(session, "a") == "readwrite"
    assert _stored_access(session, "b") == "none"


@patch("superset.extensions.storage.utils.get_extensions")
def test_manifest_cap_limits_entry_access(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """An entry the backend marks `readwrite` is still read-only over REST when
    the extension caps shared storage at `read`, and unreachable at `none`."""
    _backend_set(storage_app, "doc", {"v": 1}, "readwrite")

    mock_get_ext.return_value = _extension("read")
    assert _rest(storage_app, "get_persistent", "doc")[1]["result"] == {"v": 1}
    assert _rest(storage_app, "set_persistent", "doc", json={"value": 2})[0] == 403
    assert _rest(storage_app, "delete_persistent", "doc")[0] == 403

    mock_get_ext.return_value = _extension("none")
    assert _rest(storage_app, "get_persistent", "doc")[0] == 403
    assert _rest(storage_app, "list_persistent", query="?shared=true")[0] == 403

    assert _backend_get(storage_app, "doc") == {"v": 1}


@patch("superset.extensions.storage.utils.get_extensions")
def test_user_scoped_storage_ignores_frontend_access(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """Without `?shared=true` the routes serve the caller's own entries as
    before, whatever the manifest and the entry's access say."""
    mock_get_ext.return_value = _extension("none")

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
    """Tier 2 follows the same rules: a `none` entry reads and deletes like a
    missing key, refuses a PUT, and keeps its value."""
    mock_get_ext.return_value = _extension("readwrite")
    _backend_set_ephemeral(storage_app, "secret", {"v": 1}, "none")

    hidden = _rest(storage_app, "get_ephemeral", "secret")
    assert hidden == _rest(storage_app, "get_ephemeral", "never-written")
    assert hidden == (200, {"result": None})
    assert _rest(storage_app, "delete_ephemeral", "secret") == _rest(
        storage_app, "delete_ephemeral", "never-written"
    )
    status, _ = _rest(
        storage_app, "set_ephemeral", "secret", json={"value": 2, "ttl": 60}
    )
    assert status == 403
    assert _backend_get_ephemeral(storage_app, "secret") == {"v": 1}


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_rest_create_cannot_hold_a_key_against_the_backend(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A Tier 2 key REST creates first goes back to the backend once the
    backend writes it."""
    mock_get_ext.return_value = _extension("readwrite")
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
    assert status == 403
    assert _backend_get_ephemeral(storage_app, "slot") == "backend"


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_rest_write_can_narrow_but_never_widen(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A Tier 2 REST write keeps or narrows an entry's access, never widens
    it, and the manifest cap bounds what the entry allows."""
    mock_get_ext.return_value = _extension("readwrite")
    _backend_set_ephemeral(storage_app, "doc", 1, "readwrite")

    body = {"value": 2, "ttl": 60, "frontendAccess": "read"}
    assert _rest(storage_app, "set_ephemeral", "doc", json=body)[0] == 200
    body = {"value": 3, "ttl": 60, "frontendAccess": "readwrite"}
    assert _rest(storage_app, "set_ephemeral", "doc", json=body)[0] == 403
    assert _rest(storage_app, "delete_ephemeral", "doc")[0] == 403
    assert _rest(storage_app, "get_ephemeral", "doc")[1]["result"] == 2

    mock_get_ext.return_value = _extension("none")
    assert _rest(storage_app, "get_ephemeral", "doc")[0] == 403


@patch("superset.extensions.storage.utils.get_extensions")
def test_ephemeral_entries_written_before_access_levels_are_backend_only(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """A Tier 2 envelope without `frontend_access` counts as `none`."""
    mock_get_ext.return_value = _extension("readwrite")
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
    mock_get_ext.return_value = _extension("readwrite")

    _rest(storage_app, "set_ephemeral", "k", json={"value": 1, "ttl": 60})
    _rest(storage_app, "delete_ephemeral", "k")
    _backend_set_ephemeral(storage_app, "k", 2, "none")
    locked = [call.kwargs for call in ephemeral_shared_lock.call_args_list]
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


@patch("superset.extensions.storage.utils.get_extensions")
def test_persistent_rest_delete_rechecks_access_in_the_delete(
    mock_get_ext: MagicMock, storage_app: Flask
) -> None:
    """The REST delete repeats the access check in the DELETE statement, so a
    row the backend takes back after the delete's select survives it."""
    mock_get_ext.return_value = _extension("readwrite")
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
    row the backend takes back after the write's select keeps its value."""
    mock_get_ext.return_value = _extension("readwrite")
    _backend_set(storage_app, "doc", 1, "none")

    # Stands in for a select that still saw the row as `readwrite`.
    with patch(
        "superset.extensions.storage.persistent_dao.access_for_write",
        return_value="readwrite",
    ):
        status, _ = _rest(storage_app, "set_persistent", "doc", json={"value": 2})

    assert status == 403
    assert _backend_get(storage_app, "doc") == 1
    assert _stored_access(session, "doc") == "none"


@patch("superset.extensions.storage.utils.get_extensions")
def test_backend_overwrite_stores_its_access_level_over_a_stale_copy(
    mock_get_ext: MagicMock, storage_app: Flask, session: Session
) -> None:
    """A backend write stores its value and access level even when the
    session still holds the row as it was before another writer changed
    both."""
    mock_get_ext.return_value = _extension("readwrite")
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


# ── Required permission ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("handler", "args", "json", "permission"),
    [
        ("get_persistent", ("doc",), None, "can_read_note"),
        ("list_persistent", (), None, "can_read_note"),
        ("set_persistent", ("doc",), {"value": 1}, "can_write_note"),
        ("delete_persistent", ("doc",), None, "can_write_note"),
        ("get_ephemeral", ("doc",), None, "can_read_note"),
        ("set_ephemeral", ("doc",), {"value": 1, "ttl": 60}, "can_write_note"),
        ("delete_ephemeral", ("doc",), None, "can_write_note"),
    ],
)
@patch("superset.extensions.storage.api.security_manager", new_callable=MagicMock)
@patch("superset.extensions.storage.utils.get_extensions")
def test_declared_permission_is_required_for_shared_storage(
    mock_get_ext: MagicMock,
    mock_sm: MagicMock,
    handler: str,
    args: tuple[str, ...],
    json: dict[str, Any] | None,
    permission: str,
    storage_app: Flask,
) -> None:
    """With `frontendSharedStorage.permission` declared, the shared routes
    check it on top of the generic storage permissions: read routes the read
    permission, write routes the write one."""
    mock_get_ext.return_value = _extension(
        "readwrite",
        resource="Notes",
        read="can_read_note",
        write="can_write_note",
    )
    _backend_set(storage_app, "doc", 1, "readwrite")

    mock_sm.can_access.return_value = False
    status, _ = _rest(storage_app, handler, *args, json=json)
    assert status == 403
    mock_sm.can_access.assert_called_once_with(permission, "Notes")
    assert _backend_get(storage_app, "doc") == 1

    mock_sm.can_access.return_value = True
    status, _ = _rest(storage_app, handler, *args, json=json)
    assert status == 200


@patch("superset.extensions.storage.api.security_manager", new_callable=MagicMock)
@patch("superset.extensions.storage.utils.get_extensions")
def test_permission_not_checked_when_undeclared_or_user_scoped(
    mock_get_ext: MagicMock, mock_sm: MagicMock, storage_app: Flask
) -> None:
    """Without a declared permission only the generic storage permissions
    apply, and a declared one never applies to user-scoped requests."""
    mock_get_ext.return_value = _extension("readwrite")
    assert _rest(storage_app, "get_persistent", "doc")[0] == 200
    mock_sm.can_access.assert_not_called()

    mock_get_ext.return_value = _extension("readwrite", resource="Notes")
    mock_sm.can_access.return_value = False
    assert _rest(storage_app, "get_persistent", "doc", query="")[0] == 200
    mock_sm.can_access.assert_not_called()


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
    ("requested", "current", "cap", "expected"),
    [
        (None, None, None, "none"),
        ("read", "none", None, "read"),
        (None, "readwrite", None, "none"),
        (None, None, "readwrite", "readwrite"),
        ("read", None, "readwrite", "read"),
        (None, "readwrite", "readwrite", "readwrite"),
        ("readwrite", "readwrite", "readwrite", "readwrite"),
    ],
)
def test_access_for_write(
    requested: str | None, current: str | None, cap: str | None, expected: str
) -> None:
    """The backend (no cap) sets the level outright; a REST write keeps or
    narrows it."""
    assert access_for_write(requested, current, cap) == expected


@pytest.mark.parametrize(
    ("current", "cap"),
    [("none", "readwrite"), ("read", "readwrite"), ("readwrite", "read")],
)
def test_access_for_write_refuses_rest_writes_the_entry_does_not_allow(
    current: str, cap: str, app: Flask
) -> None:
    Babel(app)
    with app.app_context(), pytest.raises(ExtensionStorageAccessDenied):
        access_for_write("readwrite", current, cap)
