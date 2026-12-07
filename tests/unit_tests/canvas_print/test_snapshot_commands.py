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
# pylint: disable=import-outside-toplevel, unused-argument
from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from flask import current_app
from flask.ctx import AppContext
from flask_appbuilder.security.sqla.models import Role, User

from superset.commands.canvas_print.exceptions import CanvasPdfSnapshotNotFoundError
from superset.commands.canvas_print.snapshot import (
    CreateCanvasPrintSnapshotCommand,
    DeleteCanvasPrintSnapshotCommand,
    GetCanvasPrintSnapshotCommand,
)
from superset.extensions import db
from superset.utils.core import override_user

VALUE = {"snapshot": {"version": 1}, "layout": {"version": 1}}


@pytest.fixture
def clean_key_value_store(app_context: AppContext) -> Generator[None, None, None]:
    # Snapshot commands commit, so a plain rollback cannot undo them.
    from superset.key_value.models import KeyValueEntry

    db.session.query(KeyValueEntry).delete()
    db.session.commit()  # pylint: disable=consider-using-transaction
    yield
    db.session.query(KeyValueEntry).delete()
    db.session.commit()  # pylint: disable=consider-using-transaction


def _user(username: str) -> User:
    user = db.session.query(User).filter_by(username=username).one_or_none()
    if user is None:
        role = db.session.query(Role).filter_by(name="Admin").one()
        user = User(
            first_name=username,
            last_name="Tester",
            email=f"{username}@example.org",
            username=username,
            roles=[role],
        )
        db.session.add(user)
        db.session.commit()  # pylint: disable=consider-using-transaction
    return user


def test_owner_can_read_snapshot(clean_key_value_store: None) -> None:
    owner = _user("canvas_owner")
    with override_user(owner):
        key = CreateCanvasPrintSnapshotCommand(VALUE).run()
        assert GetCanvasPrintSnapshotCommand(key).run() == VALUE


def test_snapshot_records_owner_and_expiry(clean_key_value_store: None) -> None:
    from superset.key_value.models import KeyValueEntry

    owner = _user("canvas_owner")
    with override_user(owner):
        key = CreateCanvasPrintSnapshotCommand(VALUE).run()

    entry = db.session.query(KeyValueEntry).filter_by(uuid=key).one()
    ttl = timedelta(seconds=current_app.config["CANVAS_PDF_SNAPSHOT_TTL"])
    assert entry.created_by_fk == owner.id
    assert entry.resource == "canvas_print_snapshot"
    assert entry.expires_on is not None
    assert (
        datetime.now() < entry.expires_on <= datetime.now() + ttl + timedelta(seconds=5)
    )


def test_other_user_cannot_read_snapshot(clean_key_value_store: None) -> None:
    with override_user(_user("canvas_owner")):
        key = CreateCanvasPrintSnapshotCommand(VALUE).run()

    with override_user(_user("canvas_other")):
        with pytest.raises(CanvasPdfSnapshotNotFoundError):
            GetCanvasPrintSnapshotCommand(key).run()


def test_expired_snapshot_is_not_found(clean_key_value_store: None) -> None:
    from superset.key_value.models import KeyValueEntry

    owner = _user("canvas_owner")
    with override_user(owner):
        key = CreateCanvasPrintSnapshotCommand(VALUE).run()
        entry = db.session.query(KeyValueEntry).filter_by(uuid=key).one()
        entry.expires_on = datetime.now() - timedelta(seconds=1)
        db.session.commit()  # pylint: disable=consider-using-transaction

        with pytest.raises(CanvasPdfSnapshotNotFoundError):
            GetCanvasPrintSnapshotCommand(key).run()


def test_unknown_snapshot_is_not_found(clean_key_value_store: None) -> None:
    with override_user(_user("canvas_owner")):
        with pytest.raises(CanvasPdfSnapshotNotFoundError):
            GetCanvasPrintSnapshotCommand(uuid4()).run()


def test_delete_removes_snapshot(clean_key_value_store: None) -> None:
    with override_user(_user("canvas_owner")):
        key = CreateCanvasPrintSnapshotCommand(VALUE).run()

        assert DeleteCanvasPrintSnapshotCommand(key).run() is True
        assert DeleteCanvasPrintSnapshotCommand(key).run() is False
        with pytest.raises(CanvasPdfSnapshotNotFoundError):
            GetCanvasPrintSnapshotCommand(key).run()
