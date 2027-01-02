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
# pylint: disable=unused-argument, import-outside-toplevel, unused-import
from __future__ import annotations

import pickle
from datetime import datetime, timedelta
from typing import Any, TYPE_CHECKING
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from flask.ctx import AppContext
from flask_appbuilder.security.sqla.models import User
from sqlalchemy import event

from superset.extensions import db
from superset.key_value.exceptions import (
    KeyValueCreateFailedError,
    KeyValueUpdateFailedError,
)
from superset.key_value.types import (
    JsonKeyValueCodec,
    KeyValueResource,
    PickleKeyValueCodec,
    RowLock,
)
from superset.utils import json
from superset.utils.core import override_user
from tests.unit_tests.fixtures.common import admin_user, after_each  # noqa: F401

if TYPE_CHECKING:
    from superset.key_value.models import KeyValueEntry

ID_KEY = 123
UUID_KEY = UUID("3e7a2ab8-bcaf-49b0-a5df-dfb432f291cc")
RESOURCE = KeyValueResource.APP
JSON_VALUE = {"foo": "bar"}
PICKLE_VALUE = object()
JSON_CODEC = JsonKeyValueCodec()
PICKLE_CODEC = PickleKeyValueCodec()
NEW_VALUE = {"foo": "baz"}


@pytest.fixture
def key_value_entry() -> KeyValueEntry:
    from superset.key_value.models import KeyValueEntry

    entry = KeyValueEntry(
        id=ID_KEY,
        uuid=UUID_KEY,
        resource=RESOURCE,
        value=JSON_CODEC.encode(JSON_VALUE),
    )
    db.session.add(entry)
    db.session.flush()
    return entry


def test_create_id_entry(
    app_context: AppContext,
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.models import KeyValueEntry

    with override_user(admin_user):
        created_entry = KeyValueDAO.create_entry(
            resource=RESOURCE,
            value=JSON_VALUE,
            codec=JSON_CODEC,
        )
        db.session.flush()
        found_entry = (
            db.session.query(KeyValueEntry).filter_by(id=created_entry.id).one()
        )
        assert json.loads(found_entry.value) == JSON_VALUE
        assert found_entry.created_by_fk == admin_user.id


def test_create_uuid_entry(
    app_context: AppContext,
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.models import KeyValueEntry

    with override_user(admin_user):
        created_entry = KeyValueDAO.create_entry(
            resource=RESOURCE, value=JSON_VALUE, codec=JSON_CODEC
        )
        db.session.flush()

    found_entry = (
        db.session.query(KeyValueEntry).filter_by(uuid=created_entry.uuid).one()
    )
    assert json.loads(found_entry.value) == JSON_VALUE
    assert found_entry.created_by_fk == admin_user.id


def test_create_fail_json_entry(
    app_context: AppContext,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    with pytest.raises(KeyValueCreateFailedError):
        KeyValueDAO.create_entry(
            resource=RESOURCE,
            value=PICKLE_VALUE,
            codec=JSON_CODEC,
        )


def test_create_pickle_entry(
    app_context: AppContext,
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.models import KeyValueEntry

    with override_user(admin_user):
        created_entry = KeyValueDAO.create_entry(
            resource=RESOURCE,
            value=PICKLE_VALUE,
            codec=PICKLE_CODEC,
        )
        db.session.flush()
        found_entry = (
            db.session.query(KeyValueEntry).filter_by(id=created_entry.id).one()
        )
        assert isinstance(pickle.loads(found_entry.value), type(PICKLE_VALUE))  # noqa: S301
        assert found_entry.created_by_fk == admin_user.id


def test_get_value(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    value = KeyValueDAO.get_value(
        resource=RESOURCE,
        key=key_value_entry.id,
        codec=JSON_CODEC,
    )
    assert value == JSON_VALUE


def test_get_id_entry(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    found_entry = KeyValueDAO.get_entry(resource=RESOURCE, key=key_value_entry.id)
    assert found_entry is not None
    assert found_entry.id == key_value_entry.id


def test_get_uuid_entry(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    assert key_value_entry.uuid is not None
    found_entry = KeyValueDAO.get_entry(resource=RESOURCE, key=key_value_entry.uuid)
    assert found_entry is not None
    assert JSON_CODEC.decode(found_entry.value) == JSON_VALUE


def test_get_entry_shared_lock(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    """
    ``RowLock(read=True)`` must request a shared lock, not an exclusive one: exclusive
    re-reads from several concurrent permalink requests deadlock on InnoDB.
    """
    from sqlalchemy.dialects import mysql, postgresql
    from sqlalchemy.orm import Query

    from superset.daos.key_value import KeyValueDAO

    queries: list[Query] = []
    original_first = Query.first

    def capture_first(self: Query) -> KeyValueEntry | None:
        queries.append(self)
        return original_first(self)

    assert key_value_entry.uuid is not None
    with patch.object(Query, "first", capture_first):
        found_entry = KeyValueDAO.get_entry(
            resource=RESOURCE,
            key=key_value_entry.uuid,
            lock=RowLock(read=True),
        )

    assert found_entry is not None
    assert found_entry.id == key_value_entry.id

    (query,) = queries
    mysql_sql = str(query.statement.compile(dialect=mysql.dialect()))
    postgresql_sql = str(query.statement.compile(dialect=postgresql.dialect()))
    assert "LOCK IN SHARE MODE" in mysql_sql or "FOR SHARE" in mysql_sql
    assert "FOR UPDATE" not in mysql_sql
    assert "FOR SHARE" in postgresql_sql
    assert "FOR UPDATE" not in postgresql_sql


def test_get_id_entry_missing(
    app_context: AppContext,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    entry = KeyValueDAO.get_entry(resource=RESOURCE, key=456)
    assert entry is None


def test_get_expired_entry(
    app_context: AppContext,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    created_entry = KeyValueDAO.create_entry(
        resource=RESOURCE,
        value=JSON_VALUE,
        codec=JSON_CODEC,
        key=ID_KEY,
        expires_on=datetime.now() - timedelta(days=1),
    )
    found_entry = KeyValueDAO.get_entry(resource=RESOURCE, key=created_entry.id)
    assert found_entry is not None
    assert found_entry.is_expired() is True


def test_get_future_expiring_entry(
    app_context: AppContext,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    created_entry = KeyValueDAO.create_entry(
        resource=RESOURCE,
        value=JSON_VALUE,
        codec=JSON_CODEC,
        key=ID_KEY,
        expires_on=datetime.now() + timedelta(days=1),
    )
    found_entry = KeyValueDAO.get_entry(resource=RESOURCE, key=created_entry.id)
    assert found_entry is not None
    assert found_entry.is_expired() is False


def test_update_id_entry(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,  # noqa: F811
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    with override_user(admin_user):
        updated_entry = KeyValueDAO.update_entry(
            resource=RESOURCE,
            key=ID_KEY,
            value=NEW_VALUE,
            codec=JSON_CODEC,
        )
        db.session.flush()
        assert updated_entry is not None
        assert JSON_CODEC.decode(updated_entry.value) == NEW_VALUE
        assert updated_entry.id == ID_KEY
        assert updated_entry.uuid == UUID_KEY
        found_entry = KeyValueDAO.get_entry(resource=RESOURCE, key=ID_KEY)
        assert found_entry is not None
        assert JSON_CODEC.decode(found_entry.value) == NEW_VALUE
        assert found_entry.changed_by_fk == admin_user.id


def test_update_uuid_entry(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,  # noqa: F811
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    with override_user(admin_user):
        updated_entry = KeyValueDAO.update_entry(
            resource=RESOURCE,
            key=UUID_KEY,
            value=NEW_VALUE,
            codec=JSON_CODEC,
        )
    db.session.flush()
    assert updated_entry is not None
    assert JSON_CODEC.decode(updated_entry.value) == NEW_VALUE
    assert updated_entry.id == ID_KEY
    assert updated_entry.uuid == UUID_KEY
    found_entry = KeyValueDAO.get_entry(resource=RESOURCE, key=UUID_KEY)
    assert found_entry is not None
    assert JSON_CODEC.decode(found_entry.value) == NEW_VALUE
    assert found_entry.changed_by_fk == admin_user.id


def test_update_missing_entry(
    app_context: AppContext,
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    with override_user(admin_user):
        with pytest.raises(KeyValueUpdateFailedError):
            KeyValueDAO.update_entry(
                resource=RESOURCE,
                key=456,
                value=NEW_VALUE,
                codec=JSON_CODEC,
            )


def test_upsert_id_entry(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,  # noqa: F811
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    with override_user(admin_user):
        entry = KeyValueDAO.upsert_entry(
            resource=RESOURCE,
            key=ID_KEY,
            value=NEW_VALUE,
            codec=JSON_CODEC,
        )
        found_entry = KeyValueDAO.get_entry(resource=RESOURCE, key=ID_KEY)
        assert found_entry is not None
        assert JSON_CODEC.decode(found_entry.value) == NEW_VALUE
        assert entry.changed_by_fk == admin_user.id


def test_upsert_uuid_entry(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,  # noqa: F811
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    with override_user(admin_user):
        entry = KeyValueDAO.upsert_entry(
            resource=RESOURCE,
            key=UUID_KEY,
            value=NEW_VALUE,
            codec=JSON_CODEC,
        )
        db.session.flush()
        assert entry is not None
        assert entry.id == ID_KEY
        assert entry.uuid == UUID_KEY
        found_entry = KeyValueDAO.get_entry(resource=RESOURCE, key=UUID_KEY)
        assert found_entry is not None
        assert JSON_CODEC.decode(found_entry.value) == NEW_VALUE
        assert entry.changed_by_fk == admin_user.id


def test_upsert_missing_entry(
    app_context: AppContext,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    entry = KeyValueDAO.get_entry(resource=RESOURCE, key=ID_KEY)
    assert entry is None
    KeyValueDAO.upsert_entry(
        resource=RESOURCE,
        key=ID_KEY,
        value=NEW_VALUE,
        codec=JSON_CODEC,
    )
    entry = KeyValueDAO.get_entry(resource=RESOURCE, key=ID_KEY)
    assert entry is not None
    assert JSON_CODEC.decode(entry.value) == NEW_VALUE


def test_upsert_missing_entry_sets_only_created_fields(
    app_context: AppContext,
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    expires_on = datetime.now() + timedelta(days=1)
    with override_user(admin_user):
        entry = KeyValueDAO.upsert_entry(
            resource=RESOURCE,
            key=UUID_KEY,
            value=NEW_VALUE,
            codec=JSON_CODEC,
            expires_on=expires_on,
        )
    db.session.flush()
    assert entry.uuid == UUID_KEY
    assert entry.resource == RESOURCE.value
    assert entry.expires_on == expires_on
    assert entry.created_on is not None
    assert entry.created_by_fk == admin_user.id
    assert entry.changed_on is None
    assert entry.changed_by_fk is None


def test_upsert_existing_entry_keeps_created_fields(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,
    admin_user: User,  # noqa: F811
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    created_on = datetime(2024, 1, 1)
    key_value_entry.created_on = created_on
    key_value_entry.expires_on = datetime.now() - timedelta(days=1)
    db.session.flush()

    with override_user(admin_user):
        entry = KeyValueDAO.upsert_entry(
            resource=RESOURCE,
            key=ID_KEY,
            value=NEW_VALUE,
            codec=JSON_CODEC,
        )
    db.session.flush()
    assert entry is key_value_entry
    assert entry.created_on == created_on
    assert entry.created_by_fk is None
    assert entry.changed_on is not None
    assert entry.changed_by_fk == admin_user.id
    # an expired entry is overwritten, and its expiry replaced
    assert entry.expires_on is None
    assert JSON_CODEC.decode(entry.value) == NEW_VALUE


def test_upsert_missing_entry_unencodable_value(
    app_context: AppContext,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    with pytest.raises(KeyValueCreateFailedError):
        KeyValueDAO.upsert_entry(
            resource=RESOURCE,
            key=ID_KEY,
            value=PICKLE_VALUE,
            codec=JSON_CODEC,
        )
    assert not db.session.new
    assert KeyValueDAO.get_entry(resource=RESOURCE, key=ID_KEY) is None


def test_upsert_missing_entry_codec_queries_the_session(
    app_context: AppContext,
    after_each: None,  # noqa: F811
) -> None:
    """No half-built entry is pending while the codec runs, so a query is safe."""
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.models import KeyValueEntry

    class QueryingCodec(JsonKeyValueCodec):
        def encode(self, value: Any) -> bytes:
            db.session.query(KeyValueEntry).count()
            return super().encode(value)

    entry = KeyValueDAO.upsert_entry(
        resource=RESOURCE,
        key=ID_KEY,
        value=NEW_VALUE,
        codec=QueryingCodec(),
    )
    db.session.flush()
    assert JSON_CODEC.decode(entry.value) == NEW_VALUE


def test_upsert_existing_entry_unencodable_value(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.exceptions import KeyValueCodecEncodeException

    with pytest.raises(KeyValueCodecEncodeException):
        KeyValueDAO.upsert_entry(
            resource=RESOURCE,
            key=ID_KEY,
            value=PICKLE_VALUE,
            codec=JSON_CODEC,
        )
    assert JSON_CODEC.decode(key_value_entry.value) == JSON_VALUE
    assert key_value_entry.changed_on is None


def test_delete_id_entry(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    assert KeyValueDAO.delete_entry(resource=RESOURCE, key=ID_KEY) is True


def test_delete_uuid_entry(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    assert KeyValueDAO.delete_entry(resource=RESOURCE, key=UUID_KEY) is True


def test_delete_entry_missing(
    app_context: AppContext,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    assert KeyValueDAO.delete_entry(resource=RESOURCE, key=12345678) is False


def test_delete_entry_if_value_matches_only_deletes_that_generation(
    app_context: AppContext,
    key_value_entry: KeyValueEntry,
    after_each: None,  # noqa: F811
) -> None:
    from superset.daos.key_value import KeyValueDAO

    # A stale generation's cleanup must not remove the row now stored
    # under the same key.
    assert (
        KeyValueDAO.delete_entry_if_value_matches(
            resource=RESOURCE,
            key=UUID_KEY,
            expected_value=JSON_CODEC.encode(NEW_VALUE),
        )
        is False
    )
    assert KeyValueDAO.get_entry(resource=RESOURCE, key=UUID_KEY) is not None

    assert (
        KeyValueDAO.delete_entry_if_value_matches(
            resource=RESOURCE,
            key=UUID_KEY,
            expected_value=JSON_CODEC.encode(JSON_VALUE),
        )
        is True
    )
    db.session.expire_all()
    assert KeyValueDAO.get_entry(resource=RESOURCE, key=UUID_KEY) is None


def _metadata_dialect(name: str) -> Any:
    """Make the DAO see a ``name`` metadata database. Statements still run on the
    test database, since the session itself doesn't bind through this proxy."""
    bind = MagicMock()
    bind.dialect.name = name
    return patch.object(db.session, "get_bind", return_value=bind)


@pytest.mark.parametrize("dialect", ["sqlite", "mysql", "postgresql"])
@pytest.mark.parametrize("key", [ID_KEY, UUID_KEY])
def test_delete_expired_entry_only_touches_its_own_key(
    app_context: AppContext,
    after_each: None,  # noqa: F811
    key: int | UUID,
    dialect: str,
) -> None:
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.models import KeyValueEntry

    expired = datetime.now() - timedelta(days=1)
    other_key: int | UUID = (
        ID_KEY - 1
        if isinstance(key, int)
        else UUID("00000000-0000-0000-0000-000000000001")
    )
    for k in (other_key, key):
        KeyValueDAO.create_entry(
            resource=RESOURCE,
            value=JSON_VALUE,
            codec=JSON_CODEC,
            key=k,
            expires_on=expired,
        )
    db.session.flush()

    with _metadata_dialect(dialect):
        KeyValueDAO.delete_expired_entry(RESOURCE, key)

    assert KeyValueDAO.get_entry(RESOURCE, key) is None
    # Another key's expired row is left for its own owner (or the prune task).
    assert KeyValueDAO.get_entry(RESOURCE, other_key) is not None
    assert db.session.query(KeyValueEntry).count() == 1


@pytest.mark.parametrize("dialect", ["sqlite", "mysql", "postgresql"])
def test_delete_expired_entry_keeps_an_unexpired_entry(
    app_context: AppContext,
    after_each: None,  # noqa: F811
    dialect: str,
) -> None:
    from superset.daos.key_value import KeyValueDAO

    KeyValueDAO.create_entry(
        resource=RESOURCE,
        value=JSON_VALUE,
        codec=JSON_CODEC,
        key=UUID_KEY,
        expires_on=datetime.now() + timedelta(days=1),
    )
    KeyValueDAO.create_entry(
        resource=KeyValueResource.LOCK,
        value=JSON_VALUE,
        codec=JSON_CODEC,
        key=ID_KEY,
        expires_on=datetime.now() - timedelta(days=1),
    )
    db.session.flush()

    with _metadata_dialect(dialect):
        KeyValueDAO.delete_expired_entry(RESOURCE, UUID_KEY)
        # Same id, different resource: not this entry.
        KeyValueDAO.delete_expired_entry(RESOURCE, ID_KEY)

    assert KeyValueDAO.get_entry(RESOURCE, UUID_KEY) is not None
    assert KeyValueDAO.get_entry(KeyValueResource.LOCK, ID_KEY) is not None


@pytest.mark.parametrize("dialect", ["mysql", "postgresql"])
def test_delete_expired_entry_deletes_by_primary_key(
    app_context: AppContext,
    after_each: None,  # noqa: F811
    dialect: str,
) -> None:
    """The delete looks the row up by primary key, not by ``uuid``, and still
    checks the expiry. A missing or unexpired row gets no delete at all, so it
    never waits on the row's holder."""
    from superset.daos.key_value import KeyValueDAO

    deletes: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if statement.startswith("DELETE"):
            deletes.append(statement)

    KeyValueDAO.create_entry(
        resource=RESOURCE,
        value=JSON_VALUE,
        codec=JSON_CODEC,
        key=UUID_KEY,
        expires_on=datetime.now() - timedelta(days=1),
    )
    KeyValueDAO.create_entry(
        resource=RESOURCE,
        value=JSON_VALUE,
        codec=JSON_CODEC,
        key=ID_KEY,
        expires_on=datetime.now() + timedelta(days=1),
    )
    db.session.flush()

    engine = db.session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        with _metadata_dialect(dialect):
            KeyValueDAO.delete_expired_entry(RESOURCE, UUID_KEY)
            KeyValueDAO.delete_expired_entry(RESOURCE, UUID_KEY)
            KeyValueDAO.delete_expired_entry(RESOURCE, ID_KEY)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert len(deletes) == 1
    where = deletes[0].split("WHERE", 1)[1]
    assert "key_value.id =" in where
    assert "key_value.expires_on <=" in where
    assert "uuid" not in where
