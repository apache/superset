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
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from superset import db
from superset.daos.base import BaseDAO
from superset.key_value.exceptions import (
    KeyValueCreateFailedError,
    KeyValueUpdateFailedError,
)
from superset.key_value.models import KeyValueEntry
from superset.key_value.types import Key, KeyValueCodec, KeyValueResource, RowLock
from superset.key_value.utils import get_filter
from superset.utils.core import get_user_id

logger = logging.getLogger(__name__)


class KeyValueDAO(BaseDAO[KeyValueEntry]):
    @staticmethod
    def get_entry(
        resource: KeyValueResource,
        key: Key,
        lock: RowLock | None = None,
        *,
        session: Session | None = None,
    ) -> KeyValueEntry | None:
        session = session or db.session
        filter_ = get_filter(resource, key)
        query = session.query(KeyValueEntry).filter_by(**filter_)
        if lock is not None:
            # A locking read also returns the latest committed row under
            # REPEATABLE READ, where a plain SELECT would keep using the
            # transaction's earlier snapshot. ``populate_existing`` refreshes an
            # entry already loaded in this session with the locked row.
            query = lock.apply(query).populate_existing()
        return query.first()

    @classmethod
    def get_value(
        cls,
        resource: KeyValueResource,
        key: Key,
        codec: KeyValueCodec,
    ) -> Any:
        entry = cls.get_entry(resource, key)
        if not entry or entry.is_expired():
            return None

        return codec.decode(entry.value)

    @staticmethod
    def delete_entry(resource: KeyValueResource, key: Key) -> bool:
        if entry := KeyValueDAO.get_entry(resource, key):
            db.session.delete(entry)
            return True

        return False

    @staticmethod
    def delete_entry_if_value_matches(
        resource: KeyValueResource, key: Key, expected_value: bytes
    ) -> bool:
        """
        Atomically delete an entry only while it still holds ``expected_value``.

        For keys that are reused by successive generations of a value (an
        expired entry swept and replaced under the same key), a plain
        read-then-delete cleanup can remove a newer generation it never saw.
        Matching the stored bytes in the ``DELETE`` itself makes the removal
        generation-scoped on every backend, the same way
        :meth:`consume_entry` makes single-use consumption atomic.
        """
        filter_ = get_filter(resource, key)
        deleted = (
            db.session.query(KeyValueEntry)
            .filter_by(**filter_)
            .filter(KeyValueEntry.value == expected_value)
            .delete(synchronize_session=False)
        )
        return deleted == 1

    @staticmethod
    def consume_entry(resource: KeyValueResource, key: Key) -> bool:
        """
        Atomically delete an unexpired entry, returning whether this call removed it.

        The delete is a single conditional ``DELETE`` whose row count decides the
        outcome, so when several transactions race to consume the same entry
        exactly one of them gets ``True``, on every backend: a loser either
        blocks on the winner's row lock and then matches nothing, or matches
        nothing outright. Use it for single-use secrets, where reading the entry
        and then deleting it in two statements would let two callers both
        succeed.
        """
        filter_ = get_filter(resource, key)
        deleted = (
            db.session.query(KeyValueEntry)
            .filter_by(**filter_)
            .filter(
                or_(
                    KeyValueEntry.expires_on.is_(None),
                    KeyValueEntry.expires_on > datetime.now(),
                )
            )
            .delete(synchronize_session=False)
        )
        return deleted == 1

    @staticmethod
    def delete_expired_entries(resource: KeyValueResource) -> None:
        """
        Bulk-delete every expired entry for the given resource.

        Callers that pass an explicit ``key`` to ``create_entry`` along with an
        ``expires_on`` must invoke this once before their ``create_entry`` call(s);
        see :meth:`create_entry` for the rationale. Expired entries are also removed
        in bulk across all resources by the scheduled ``prune_key_value`` task.
        """
        (
            db.session.query(KeyValueEntry)
            .filter(
                and_(
                    KeyValueEntry.resource == resource.value,
                    KeyValueEntry.expires_on <= datetime.now(),
                )
            )
            .delete()
        )

    @staticmethod
    def delete_expired_entry(
        resource: KeyValueResource, key: Key, *, session: Session | None = None
    ) -> None:
        """
        Delete the entry for ``key`` if it has expired.

        Use this instead of :meth:`delete_expired_entries` before creating a
        single keyed entry. It locks only that key's row. The bulk delete locks
        every expired row of the resource and waits on rows other transactions
        hold, so on MySQL two transactions running it can deadlock.

        The row is looked up first and deleted by primary key, so transactions
        replacing the same expired entry don't wait on each other's locks in the
        unique ``uuid`` index, which the following insert also needs. The delete
        checks the expiry again in case the row changed after the lookup.

        SQLite skips the lookup and deletes by key. A transaction that has
        already read can't wait for another connection's write: its own first
        write fails at once with "database is locked". Starting with the delete
        makes it wait. SQLite has one writer at a time and no index locks, so the
        deadlock above can't happen there.
        """
        session = session or db.session
        now = datetime.now()
        if session.get_bind().dialect.name == "sqlite":
            (
                session.query(KeyValueEntry)
                .filter_by(**get_filter(resource, key))
                .filter(KeyValueEntry.expires_on <= now)
                .delete(synchronize_session=False)
            )
            return

        entry_id = (
            session.query(KeyValueEntry.id)
            .filter_by(**get_filter(resource, key))
            .filter(KeyValueEntry.expires_on <= now)
            .scalar()
        )
        if entry_id is not None:
            (
                session.query(KeyValueEntry)
                .filter(KeyValueEntry.id == entry_id, KeyValueEntry.expires_on <= now)
                .delete(synchronize_session=False)
            )

    @staticmethod
    def create_entry(
        resource: KeyValueResource,
        value: Any,
        codec: KeyValueCodec,
        key: Key | None = None,
        expires_on: datetime | None = None,
        *,
        session: Session | None = None,
    ) -> KeyValueEntry:
        """
        Create a new entry in the key-value store.

        .. note::
            This method intentionally does **not** purge expired entries. Callers
            that pass an explicit ``key`` along with an ``expires_on`` must call
            :meth:`delete_expired_entries` for the same ``resource`` once before
            creating their entries (or :meth:`delete_expired_entry` for a single
            key). Purging is deliberately hoisted out of this
            method so that a transaction creating many entries pays the cleanup cost
            only once up front rather than on every insert. An expired entry still
            occupying the same ``key`` would otherwise cause this insert to fail the
            unique constraint. (Entries created without an explicit ``key`` get an
            auto-generated id and cannot collide, so they need no prior purge.)
        """
        session = session or db.session
        try:
            encoded_value = codec.encode(value)
        except Exception as ex:
            raise KeyValueCreateFailedError("Unable to encode value") from ex
        entry = KeyValueEntry(
            resource=resource.value,
            value=encoded_value,
            created_on=datetime.now(),
            created_by_fk=get_user_id(),
            expires_on=expires_on,
        )
        if key is not None:
            try:
                if isinstance(key, UUID):
                    entry.uuid = key
                else:
                    entry.id = key
            except ValueError as ex:
                raise KeyValueCreateFailedError() from ex
        session.add(entry)
        return entry

    @classmethod
    def upsert_entry(
        cls,
        resource: KeyValueResource,
        value: Any,
        codec: KeyValueCodec,
        key: Key,
        expires_on: datetime | None = None,
    ) -> KeyValueEntry:
        """
        Update an existing entry or create it if it does not exist.

        Because this overwrites any existing entry for the key (expired or not), it
        does not require a prior :meth:`delete_expired_entries` call.
        """
        try:
            encoded_value = codec.encode(value)
        except Exception as ex:
            # Like ``create_entry``, a failed encode is a failed create, but only
            # when there is no entry to update.
            if cls.get_entry(resource, key) is None:
                raise KeyValueCreateFailedError("Unable to encode value") from ex
            raise
        filter_ = get_filter(resource, key)
        entry = cls.upsert(
            attributes={**filter_, "value": encoded_value, "expires_on": expires_on},
            lookup_columns=list(filter_),
        )
        if entry in db.session.new:
            entry.created_on = datetime.now()
            entry.created_by_fk = get_user_id()
        else:
            entry.changed_on = datetime.now()
            entry.changed_by_fk = get_user_id()
        return entry

    @staticmethod
    def update_entry(
        resource: KeyValueResource,
        value: Any,
        codec: KeyValueCodec,
        key: Key,
        expires_on: datetime | None = None,
    ) -> KeyValueEntry:
        """
        Update an existing entry, raising ``KeyValueUpdateFailedError`` if no entry
        exists for the given key.
        """
        if entry := KeyValueDAO.get_entry(resource, key):
            entry.value = codec.encode(value)
            entry.expires_on = expires_on
            entry.changed_on = datetime.now()
            entry.changed_by_fk = get_user_id()
            return entry

        raise KeyValueUpdateFailedError()
