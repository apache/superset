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

import logging
from collections.abc import Callable
from typing import Any, Optional
from uuid import UUID, uuid3

from sqlalchemy.exc import IntegrityError

from superset import db
from superset.daos.key_value import KeyValueDAO
from superset.key_value.exceptions import KeyValueCreateFailedError
from superset.key_value.types import (
    JsonKeyValueCodec,
    KeyValueResource,
    RowLock,
    SharedKey,
)
from superset.key_value.utils import (
    get_fallback_algorithms,
    get_uuid_namespace,
    get_uuid_namespace_with_algorithm,
    random_key,
)
from superset.utils.decorators import transaction

logger = logging.getLogger(__name__)

RESOURCE = KeyValueResource.APP
CODEC = JsonKeyValueCodec()


def _get_legacy_value(key: SharedKey) -> Optional[Any]:
    """
    Return the value stored for ``key`` under the first configured fallback
    algorithm that has one, without migrating it.
    """
    for fallback_algo in get_fallback_algorithms():
        namespace_fallback = get_uuid_namespace_with_algorithm("", fallback_algo)
        uuid_key_fallback = uuid3(namespace_fallback, key)
        value = KeyValueDAO.get_value(RESOURCE, uuid_key_fallback, CODEC)
        if value is not None:
            return value
    return None


def _create_entry_in_savepoint(uuid_key: UUID, value: Any) -> bool:
    """
    Insert the entry for ``uuid_key`` inside a savepoint.

    Releasing the savepoint flushes the insert, so it runs before this
    returns: a uniqueness conflict with a concurrent caller inserting the same
    key is absorbed here instead of failing the enclosing transaction at
    commit.

    On SQLite, pysqlite's legacy transaction mode does not ``BEGIN`` for a
    ``SELECT`` or a ``SAVEPOINT``, so one is issued here first; releasing a
    first-write savepoint would otherwise commit the insert.

    :return: ``False`` when an entry with this key already exists
    """
    # Keep unrelated pending work out of the savepoint, so the ``except``
    # below only sees this key's uniqueness conflict.
    db.session.flush()
    connection = db.session.connection()
    if (
        connection.dialect.name == "sqlite"
        and not connection.connection.dbapi_connection.in_transaction
    ):
        connection.exec_driver_sql("BEGIN")
    try:
        with db.session.begin_nested():
            KeyValueDAO.create_entry(RESOURCE, value, CODEC, uuid_key)
    except IntegrityError:
        return False
    return True


@transaction()
def get_shared_value(key: SharedKey) -> Optional[Any]:
    """
    Get a shared value by key, with configurable fallback for backward compatibility.

    If found via fallback algorithm, automatically migrates the entry to current
    algorithm's UUID. When another caller creates that entry first, the copy is
    skipped and the fallback value is still returned.
    """
    # Try with current algorithm
    namespace = get_uuid_namespace("")
    uuid_key = uuid3(namespace, key)
    value = KeyValueDAO.get_value(RESOURCE, uuid_key, CODEC)

    if value is not None:
        return value

    # Fallback: try configured fallback algorithms for legacy entries
    value = _get_legacy_value(key)

    # If found via fallback, migrate to current algorithm. The old entry is
    # kept; it can be cleaned up later with a manual migration script.
    if value is not None:
        try:
            if not _create_entry_in_savepoint(uuid_key, value):
                logger.debug("Shared entry %s was created concurrently", key)
        except KeyValueCreateFailedError as ex:
            # The value could not be encoded for the new entry; the read
            # itself still succeeded.
            logger.debug("Failed to migrate entry to current algorithm: %s", ex)

        return value

    return None


@transaction()
def set_shared_value(key: SharedKey, value: Any) -> None:
    """
    Set a shared value by key, using current hash algorithm.

    Note: This creates a new entry. To update existing entries,
    use KeyValueDAO.upsert_entry directly.
    """
    namespace = get_uuid_namespace("")
    uuid_key = uuid3(namespace, key)
    KeyValueDAO.create_entry(RESOURCE, value, CODEC, uuid_key)


@transaction()
def upsert_shared_value(key: SharedKey, value: Any) -> None:
    """
    Create or update a shared value by key, using the current hash algorithm.

    Unlike :func:`set_shared_value`, this is idempotent and may be called
    repeatedly to overwrite an existing entry.
    """
    namespace = get_uuid_namespace("")
    uuid_key = uuid3(namespace, key)
    KeyValueDAO.upsert_entry(RESOURCE, value, CODEC, uuid_key)


@transaction()
def update_shared_value(key: SharedKey, update: Callable[[Optional[Any]], Any]) -> Any:
    """
    Read, update and write a shared value in a single transaction.

    The entry is read with an exclusive row lock. When it does not exist yet, a
    placeholder row is inserted first (inside a savepoint), so the locked read
    always has a row to lock: a concurrent caller inserting the same key waits
    for, or conflicts with, the other insert and then reads the committed row
    under the lock. Concurrent callers updating the same key are therefore
    serialized on backends that support ``SELECT ... FOR UPDATE``, and each one
    sees the value written by the previous one.

    On MySQL (InnoDB), three or more concurrent first updates of a key can fail
    with a deadlock on the locked re-read, since each caller that lost the
    insert already holds a shared lock on the index record. The failing caller
    raises and writes nothing, so re-running it is safe.

    ``update`` receives the current value (``None`` when the entry does not
    exist, is expired or holds ``null``, after checking legacy entries the same
    way plain reads do) and returns the value to store. Any error raised while
    reading, in ``update`` or while writing rolls the transaction back and
    propagates, leaving the stored value unchanged.

    :return: the value written
    """
    namespace = get_uuid_namespace("")
    uuid_key = uuid3(namespace, key)
    entry = KeyValueDAO.get_entry(RESOURCE, uuid_key, lock=RowLock())
    if entry is None:
        # When another caller inserted the row first, the locked read below
        # picks up its committed value.
        if not _create_entry_in_savepoint(uuid_key, None):
            logger.debug("Shared entry %s was created concurrently", key)
        entry = KeyValueDAO.get_entry(RESOURCE, uuid_key, lock=RowLock())
    current = None if entry is None or entry.is_expired() else CODEC.decode(entry.value)
    if current is None:
        # Nothing usable under the current algorithm: honor legacy entries the
        # same way plain reads do.
        current = _get_legacy_value(key)
    new_value = update(current)
    KeyValueDAO.upsert_entry(RESOURCE, new_value, CODEC, uuid_key)
    return new_value


def get_permalink_salt(key: SharedKey) -> str:
    salt = get_shared_value(key)
    if salt is None:
        # Use a 48 bytes salt
        salt = random_key(48)
        set_shared_value(key, value=salt)
    return salt
