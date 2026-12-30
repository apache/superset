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
the ``post_*`` hook, or with the role lookup failing in the database.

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
from flask_appbuilder.security.sqla.models import User
from sqlalchemy import event, text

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
