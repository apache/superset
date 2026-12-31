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
"""``UserCreated`` / ``UserUpdated`` describe the write they record.

``UserApi.post``/``put`` call ``pre_add``/``pre_update``, then the
``datamodel`` write that commits, then ``post_add``/``post_update``. These
tests make the same calls, with another edit committed between the write and
the ``post_*`` hook, with another session committing an edit before the
``pre_*`` hook, or with the role lookup failing in the database.

The app's metadata database is in-memory SQLite unless
``SUPERSET__SQLALCHEMY_DATABASE_URI`` names another one. The failed lookup is
written for SQLite and PostgreSQL: on PostgreSQL a failed statement ends the
transaction it ran in unless it ran in a savepoint.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch, PropertyMock

import pytest
from flask_appbuilder.security.sqla.models import Role, User
from sqlalchemy import event, text
from sqlalchemy.orm import Session

from superset import db
from superset.security.manager import _capture_user_audit_values
from tests.unit_tests.fixtures.common import after_each  # noqa: F401
from tests.unit_tests.security.test_superset_user_api_subject_sync import (
    _api_for,
    _make_pending_user,
    _make_persisted_user,
)

MANAGER_LOGGER = "superset.security.manager"


def _change_everything_in_a_later_edit(user: User) -> None:
    user.username = f"{user.username}_later"
    user.email = f"{user.username}@example.org"
    user.active = False
    user.roles = []
    db.session.commit()


def _role(session: Session, name: str) -> Role:
    """A stored role by name, created when the test database does not have it."""
    role = session.query(Role).filter_by(name=name).one_or_none()
    if role is None:
        role = Role(name=name)
        session.add(role)
        session.commit()
    return role


def _commit_in_another_session(user_id: int, **changes: Any) -> None:
    """Save an edit to the user the way another request would: in a session of
    its own, which leaves the copy ``db.session`` loaded untouched."""
    with Session(db.session.get_bind()) as other:
        user = other.get(User, user_id)
        if "roles" in changes:
            changes["roles"] = [_role(other, name) for name in changes["roles"]]
            user = other.get(User, user_id)
        for attribute, value in changes.items():
            setattr(user, attribute, value)
        other.commit()


def _rename_role_in_another_session(name: str, new_name: str) -> None:
    """Rename a role the way another request would, in a session of its own."""
    with Session(db.session.get_bind()) as other:
        other.query(Role).filter_by(name=name).one().name = new_name
        other.commit()


def _stored(user_id: int) -> dict[str, Any]:
    """The audit payload as the database holds it."""
    db.session.expire_all()
    user = db.session.get(User, user_id)
    return {
        "target_username": user.username,
        "target_user_id": user.id,
        "email": user.email,
        "active": user.active,
        "roles": sorted(role.name for role in user.roles),
    }


@contextmanager
def _role_lookup_fails() -> Iterator[None]:
    """Make the database refuse to read a user's roles in the open transaction."""
    bind = db.session.get_bind()
    if bind.dialect.name == "postgresql":
        with bind.connect() as other:
            other.execute(text("LOCK TABLE ab_user_role IN ACCESS EXCLUSIVE MODE"))
            db.session.execute(text("SET LOCAL statement_timeout = 300"))
            try:
                yield
            finally:
                other.rollback()
        return
    raw = db.session.connection().connection.dbapi_connection

    def deny_user_roles(action: int, table: str | None, *args: Any) -> int:
        if action == sqlite3.SQLITE_READ and table == "ab_user_role":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    raw.set_authorizer(deny_user_roles)
    try:
        yield
    finally:
        raw.set_authorizer(None)


@contextmanager
def _rolled_back_savepoints() -> Iterator[list[str]]:
    names: list[str] = []

    def record(conn: Any, name: str, context: Any) -> None:
        names.append(name)

    bind = db.session.get_bind()
    event.listen(bind, "rollback_savepoint", record)
    try:
        yield names
    finally:
        event.remove(bind, "rollback_savepoint", record)


@patch("superset.security.manager._log_audit_event")
def test_user_created_keeps_its_values_when_a_later_edit_lands_first(
    audit: MagicMock,
    after_each: None,  # noqa: F811
) -> None:
    user = _make_pending_user("audit_values_created")
    api = _api_for()

    api.pre_add(user)
    api.datamodel.add(user)
    user_id = user.id
    _change_everything_in_a_later_edit(user)
    api.post_add(user)

    audit.assert_called_once_with(
        "UserCreated",
        {
            "target_username": "audit_values_created",
            "target_user_id": user_id,
            "email": "audit_values_created@example.org",
            "roles": ["Admin"],
        },
    )


@patch("superset.security.manager._log_audit_event")
def test_user_updated_keeps_its_values_when_a_later_edit_lands_first(
    audit: MagicMock,
    after_each: None,  # noqa: F811
) -> None:
    user = _make_persisted_user("audit_values_updated")
    user_id = user.id
    api = _api_for()
    api.appbuilder.sm.current_user.id = user_id
    user.email = "edited@example.org"

    api.pre_update(user, {})
    api.datamodel.edit(user)
    _change_everything_in_a_later_edit(user)
    api.post_update(user)

    audit.assert_called_once_with(
        "UserUpdated",
        {
            "target_username": "audit_values_updated",
            "target_user_id": user_id,
            "email": "edited@example.org",
            "active": True,
            "roles": ["Admin"],
        },
    )


@pytest.mark.parametrize("hook", ["post_add", "post_update"])
@patch("superset.security.manager._log_audit_event")
def test_user_record_is_written_without_reading_roles_again(
    audit: MagicMock, hook: str
) -> None:
    """The hooks run after the commit, so they do not load the roles; a user
    whose values were never captured is recorded as it reads by then, with
    ``roles`` unset."""
    api = _api_for()
    user = MagicMock(spec=User)
    user.username = "audit_values_uncaptured"
    type(user).roles = PropertyMock(side_effect=RuntimeError("lookup failed"))

    getattr(api, hook)(user)

    assert audit.call_args.args[1]["target_username"] == "audit_values_uncaptured"
    assert audit.call_args.args[1]["roles"] is None


@patch("superset.security.manager._log_audit_event")
def test_edit_is_saved_when_the_role_lookup_fails_in_the_database(
    audit: MagicMock,
    after_each: None,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An edit that leaves the roles alone reaches ``pre_update`` with them
    unloaded. The lookup runs in the save's transaction; when the database
    fails it, it is rolled back on its own and the edit is still saved."""
    user_id = _make_persisted_user("audit_values_lookup_fails").id
    api = _api_for()
    api.appbuilder.sm.current_user.id = user_id
    db.session.expire_all()
    user = api.datamodel.get(user_id)
    user.first_name = "Edited"

    with (
        _rolled_back_savepoints() as rolled_back,
        caplog.at_level(logging.WARNING, logger=MANAGER_LOGGER),
    ):
        with _role_lookup_fails():
            api.pre_update(user, {})
        api.datamodel.edit(user)
        api.post_update(user)

    assert len(rolled_back) == 1
    assert f"Could not read user {user_id} for the audit record" in caplog.text
    db.session.expire_all()
    assert db.session.get(User, user_id).first_name == "Edited"
    audit.assert_called_once_with(
        "UserUpdated",
        {
            "target_username": "audit_values_lookup_fails",
            "target_user_id": user_id,
            "email": "audit_values_lookup_fails@example.org",
            "active": True,
            "roles": None,
        },
    )


def test_capturing_values_does_not_flush_the_pending_edit(
    after_each: None,  # noqa: F811
) -> None:
    """``pre_update`` runs with the edit pending; loading the roles for the
    record leaves it pending for the save to write."""
    user = _make_persisted_user("audit_values_no_flush")
    db.session.expire(user)
    user.first_name = "Edited"

    with _rolled_back_savepoints() as rolled_back:
        _capture_user_audit_values(user)

    assert user in db.session.dirty
    assert rolled_back == []
    assert user._audit_values == {
        "target_username": "audit_values_no_flush",
        "target_user_id": user.id,
        "email": "audit_values_no_flush@example.org",
        "active": True,
        "roles": ["Admin"],
    }


@pytest.mark.parametrize(
    "username,earlier_roles",
    [
        ("audit_values_earlier", ["audit_values_earlier_role"]),
        ("audit_values_earlier_no_roles", []),
    ],
)
@patch("superset.security.manager._log_audit_event")
def test_user_updated_reads_its_values_together_when_an_earlier_edit_lands_first(
    audit: MagicMock,
    username: str,
    earlier_roles: list[str],
    after_each: None,  # noqa: F811
) -> None:
    """An edit loads the user, and another session saves a new email, active
    status and roles before the edit reaches ``pre_update``. The record
    carries what the edit leaves stored: its own pending change on top of the
    other session's values, not the email and status loaded before them."""
    user_id = _make_persisted_user(username).id
    for name in earlier_roles:
        _role(db.session, name)
    api = _api_for()
    api.appbuilder.sm.current_user.id = user_id
    db.session.expire_all()
    user = api.datamodel.get(user_id)
    user.first_name = "Edited"
    user.username = f"{username}_renamed"

    _commit_in_another_session(
        user_id,
        email=f"{username}_earlier@example.org",
        active=False,
        roles=earlier_roles,
    )
    api.pre_update(user, {})
    api.datamodel.edit(user)
    api.post_update(user)

    expected = {
        "target_username": f"{username}_renamed",
        "target_user_id": user_id,
        "email": f"{username}_earlier@example.org",
        "active": False,
        "roles": earlier_roles,
    }
    audit.assert_called_once_with("UserUpdated", expected)
    assert _stored(user_id) == expected
    assert db.session.get(User, user_id).first_name == "Edited"


@pytest.mark.parametrize(
    "username,pending_roles",
    [
        ("audit_values_role_added", ["Admin", "audit_values_pending_role"]),
        ("audit_values_roles_removed", []),
    ],
)
@patch("superset.security.manager._log_audit_event")
def test_user_updated_keeps_pending_changes_over_an_earlier_edit(
    audit: MagicMock,
    username: str,
    pending_roles: list[str],
    after_each: None,  # noqa: F811
) -> None:
    """The edit being saved changes the email, active status and roles, and
    another session renamed the user before ``pre_update``. The pending
    values are recorded, next to the name the other session stored."""
    user_id = _make_persisted_user(username).id
    roles = [_role(db.session, name) for name in pending_roles]
    api = _api_for()
    api.appbuilder.sm.current_user.id = user_id
    db.session.expire_all()
    user = api.datamodel.get(user_id)
    # Replacing the roles loads the stored ones, which would flush the email
    # and status first. They stay pending here: in-memory SQLite gives both
    # sessions one connection, and a flush left open on it would not survive
    # the other session's commit.
    with db.session.no_autoflush:
        user.email = f"{username}_pending@example.org"
        user.active = False
        user.roles = roles

    _commit_in_another_session(user_id, username=f"{username}_renamed")
    api.pre_update(user, {})
    api.datamodel.edit(user)
    api.post_update(user)

    expected = {
        "target_username": f"{username}_renamed",
        "target_user_id": user_id,
        "email": f"{username}_pending@example.org",
        "active": False,
        "roles": sorted(pending_roles),
    }
    audit.assert_called_once_with("UserUpdated", expected)
    assert _stored(user_id) == expected


@pytest.mark.parametrize(
    "case,stored_roles,pending_roles,recorded_roles",
    [
        ("removed", ["keep", "blue"], ["keep"], ["keep"]),
        ("added", ["keep"], ["keep", "blue"], ["green", "keep"]),
        ("kept", ["keep", "blue"], ["keep", "blue"], ["green", "keep"]),
        ("only_one_removed", ["blue"], [], []),
    ],
)
@patch("superset.security.manager._log_audit_event")
def test_user_updated_follows_a_role_another_session_renamed(
    audit: MagicMock,
    case: str,
    stored_roles: list[str],
    pending_roles: list[str],
    recorded_roles: list[str],
    after_each: None,  # noqa: F811
) -> None:
    """The edit being saved replaces the user's roles, and another session
    renames one of those roles before ``pre_update``. The edit still holds
    the role under its old name; the record lists the roles the save leaves
    stored, under the names they are stored with."""
    prefix = f"audit_values_role_renamed_{case}"
    user = _make_persisted_user(prefix)
    user_id = user.id
    user.roles = [_role(db.session, f"{prefix}_{name}") for name in stored_roles]
    for name in pending_roles:
        _role(db.session, f"{prefix}_{name}")
    db.session.commit()
    api = _api_for()
    api.appbuilder.sm.current_user.id = user_id
    db.session.expire_all()
    user = api.datamodel.get(user_id)
    # The edit loads the roles it sets, and the ones it replaces, before the
    # other session renames one.
    with db.session.no_autoflush:
        user.roles = [_role(db.session, f"{prefix}_{name}") for name in pending_roles]

    _rename_role_in_another_session(f"{prefix}_blue", f"{prefix}_green")
    api.pre_update(user, {})
    api.datamodel.edit(user)
    api.post_update(user)

    expected = {
        "target_username": prefix,
        "target_user_id": user_id,
        "email": f"{prefix}@example.org",
        "active": True,
        "roles": [f"{prefix}_{name}" for name in recorded_roles],
    }
    audit.assert_called_once_with("UserUpdated", expected)
    assert _stored(user_id) == expected


@patch("superset.security.manager._log_audit_event")
def test_user_updated_lists_a_role_the_edit_creates(
    audit: MagicMock,
    after_each: None,  # noqa: F811
) -> None:
    """A role added to the user before it has a stored row of its own has no
    id to read by; it is recorded under the name the save stores it with."""
    username = "audit_values_role_created"
    user_id = _make_persisted_user(username).id
    api = _api_for()
    api.appbuilder.sm.current_user.id = user_id
    db.session.expire_all()
    user = api.datamodel.get(user_id)
    with db.session.no_autoflush:
        user.roles = [*user.roles, Role(name=f"{username}_role")]

        api.pre_update(user, {})
    api.datamodel.edit(user)
    api.post_update(user)

    expected = {
        "target_username": username,
        "target_user_id": user_id,
        "email": f"{username}@example.org",
        "active": True,
        "roles": ["Admin", f"{username}_role"],
    }
    audit.assert_called_once_with("UserUpdated", expected)
    assert _stored(user_id) == expected


def test_role_deleted_by_another_session_is_left_out(
    after_each: None,  # noqa: F811
) -> None:
    """A role the edit adds, deleted by another session before the values are
    read, has no stored name to record."""
    username = "audit_values_role_deleted"
    user = _make_persisted_user(username)
    role_name = f"{username}_role"
    _role(db.session, role_name)
    db.session.expire_all()
    with db.session.no_autoflush:
        user.roles = [*user.roles, _role(db.session, role_name)]
    with Session(db.session.get_bind()) as other:
        other.delete(other.query(Role).filter_by(name=role_name).one())
        other.commit()

    _capture_user_audit_values(user)

    assert user._audit_values["roles"] == ["Admin"]


def test_user_without_a_stored_row_is_read_as_it_is(
    after_each: None,  # noqa: F811
) -> None:
    """A user added to the session and not flushed has no row to read."""
    user = _make_pending_user("audit_values_unflushed")
    with db.session.no_autoflush:
        db.session.add(user)
        _capture_user_audit_values(user)

    assert user._audit_values == {
        "target_username": "audit_values_unflushed",
        "target_user_id": None,
        "email": "audit_values_unflushed@example.org",
        "active": None,
        "roles": ["Admin"],
    }
