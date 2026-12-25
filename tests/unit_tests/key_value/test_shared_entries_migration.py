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
"""Test hash algorithm migration for shared entries."""

from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid3

import pytest
from pytest_mock import MockerFixture


def test_get_shared_value_fallback_to_md5() -> None:
    """Test that get_shared_value falls back to MD5 when SHA-256 doesn't find entry."""
    from superset.key_value.shared_entries import get_shared_value
    from superset.key_value.types import SharedKey
    from superset.key_value.utils import get_uuid_namespace_with_algorithm

    key = SharedKey.DASHBOARD_PERMALINK_SALT
    expected_value = "test_salt_value_12345"

    # Calculate what the MD5 UUID would be
    namespace_md5 = get_uuid_namespace_with_algorithm("", "md5")
    uuid_md5 = uuid3(namespace_md5, key)

    # Mock KeyValueDAO to simulate MD5 entry exists, SHA-256 doesn't
    mock_dao = MagicMock()

    def mock_get_value(resource, uuid_key, codec):
        # Only return value if UUID matches MD5 version
        if uuid_key == uuid_md5:
            return expected_value
        return None

    mock_dao.get_value.side_effect = mock_get_value

    # Mock current_app to use SHA-256 with MD5 fallback
    mock_app = MagicMock()
    mock_app.config = {
        "HASH_ALGORITHM": "sha256",
        "HASH_ALGORITHM_FALLBACKS": ["md5"],
    }

    with patch("superset.key_value.shared_entries.KeyValueDAO", mock_dao):
        with patch("superset.key_value.utils.current_app", mock_app):
            result = get_shared_value(key)

    # Should have found the MD5 entry
    assert result == expected_value

    # Should have called get_value twice (SHA-256 first, then MD5)
    assert mock_dao.get_value.call_count == 2


def test_get_shared_value_no_fallback_when_md5() -> None:
    """Test get_shared_value with MD5 primary and MD5 in fallbacks."""
    from superset.key_value.shared_entries import get_shared_value
    from superset.key_value.types import SharedKey

    key = SharedKey.DASHBOARD_PERMALINK_SALT

    # Mock KeyValueDAO to return None (entry not found)
    mock_dao = MagicMock()
    mock_dao.get_value.return_value = None

    # Mock current_app to use MD5 with MD5 fallback (same algorithm)
    # This would cause 2 lookups if fallback included same algorithm
    mock_app = MagicMock()
    mock_app.config = {
        "HASH_ALGORITHM": "md5",
        "HASH_ALGORITHM_FALLBACKS": ["md5"],  # Fallback is same as primary
    }

    with patch("superset.key_value.shared_entries.KeyValueDAO", mock_dao):
        with patch("superset.key_value.utils.current_app", mock_app):
            result = get_shared_value(key)

    # Should return None (not found)
    assert result is None

    # Should have called get_value twice (primary + fallback, even though same algo)
    # This is expected behavior with current implementation
    assert mock_dao.get_value.call_count == 2


def test_upsert_shared_value_delegates_to_dao() -> None:
    """upsert_shared_value writes via KeyValueDAO.upsert_entry using current UUID."""
    from superset.key_value.shared_entries import (
        CODEC,
        RESOURCE,
        upsert_shared_value,
    )
    from superset.key_value.types import SharedKey
    from superset.key_value.utils import get_uuid_namespace

    key = SharedKey.GUEST_TOKEN_REVOCATION_VERSION
    value = 7

    expected_uuid = uuid3(get_uuid_namespace(""), key)

    mock_dao = MagicMock()

    with patch("superset.key_value.shared_entries.KeyValueDAO", mock_dao):
        upsert_shared_value(key, value)

    # Should upsert (not create) so the call is idempotent across create/update paths
    mock_dao.upsert_entry.assert_called_once_with(RESOURCE, value, CODEC, expected_uuid)
    mock_dao.create_entry.assert_not_called()


def test_upsert_shared_value_overwrites_existing_value() -> None:
    """Repeated upsert_shared_value calls overwrite the prior value for the same key."""
    from superset.key_value.shared_entries import upsert_shared_value
    from superset.key_value.types import SharedKey
    from superset.key_value.utils import get_uuid_namespace

    key = SharedKey.GUEST_TOKEN_REVOCATION_VERSION
    expected_uuid = uuid3(get_uuid_namespace(""), key)

    mock_dao = MagicMock()

    with patch("superset.key_value.shared_entries.KeyValueDAO", mock_dao):
        upsert_shared_value(key, 1)
        upsert_shared_value(key, 2)

    # Both writes target the same UUID and use upsert, so the latest value wins
    assert mock_dao.upsert_entry.call_count == 2
    last_call = mock_dao.upsert_entry.call_args_list[-1]
    assert last_call.args[1] == 2
    assert last_call.args[3] == expected_uuid


def test_get_shared_value_commits_migration_to_current_algorithm() -> None:
    """A fallback hit migrates the entry to the current algorithm and commits it,
    so future lookups no longer need the deprecated fallback algorithm."""
    from superset.key_value.shared_entries import get_shared_value
    from superset.key_value.types import SharedKey
    from superset.key_value.utils import get_uuid_namespace_with_algorithm

    key = SharedKey.DASHBOARD_PERMALINK_SALT
    expected_value = "legacy_md5_salt"

    # Calculate what the MD5 UUID would be
    namespace_md5 = get_uuid_namespace_with_algorithm("", "md5")
    uuid_md5 = uuid3(namespace_md5, key)

    # Mock KeyValueDAO to simulate MD5 entry exists, SHA-256 doesn't
    mock_dao = MagicMock()

    def mock_get_value(resource, uuid_key, codec):
        if uuid_key == uuid_md5:
            return expected_value
        return None

    mock_dao.get_value.side_effect = mock_get_value

    mock_app = MagicMock()
    mock_app.config = {
        "HASH_ALGORITHM": "sha256",
        "HASH_ALGORITHM_FALLBACKS": ["md5"],
    }

    with patch("superset.key_value.shared_entries.KeyValueDAO", mock_dao):
        with patch("superset.key_value.utils.current_app", mock_app):
            with patch("superset.db.session.commit") as mock_commit:
                result = get_shared_value(key)

    assert result == expected_value
    mock_dao.create_entry.assert_called_once()
    mock_commit.assert_called_once()


def test_get_shared_value_finds_sha256_first() -> None:
    """Test that get_shared_value finds SHA-256 entry first without fallback."""
    from superset.key_value.shared_entries import get_shared_value
    from superset.key_value.types import SharedKey
    from superset.key_value.utils import get_uuid_namespace_with_algorithm

    key = SharedKey.DASHBOARD_PERMALINK_SALT
    expected_value = "new_sha256_salt"

    # Calculate what the SHA-256 UUID would be
    namespace_sha256 = get_uuid_namespace_with_algorithm("", "sha256")
    uuid_sha256 = uuid3(namespace_sha256, key)

    # Mock KeyValueDAO to return value for SHA-256
    mock_dao = MagicMock()

    def mock_get_value(resource, uuid_key, codec):
        # Return value if UUID matches SHA-256 version
        if uuid_key == uuid_sha256:
            return expected_value
        return None

    mock_dao.get_value.side_effect = mock_get_value

    # Mock current_app to use SHA-256 with MD5 fallback
    mock_app = MagicMock()
    mock_app.config = {
        "HASH_ALGORITHM": "sha256",
        "HASH_ALGORITHM_FALLBACKS": ["md5"],
    }

    with patch("superset.key_value.shared_entries.KeyValueDAO", mock_dao):
        with patch("superset.key_value.utils.current_app", mock_app):
            result = get_shared_value(key)

    # Should have found the SHA-256 entry
    assert result == expected_value

    # Should have called get_value only once (found immediately)
    assert mock_dao.get_value.call_count == 1


def _salt_uuids() -> list[UUID]:
    """The entry keys the dashboard permalink salt can live under."""
    from superset.key_value.types import SharedKey
    from superset.key_value.utils import (
        get_fallback_algorithms,
        get_uuid_namespace,
        get_uuid_namespace_with_algorithm,
    )

    key = SharedKey.DASHBOARD_PERMALINK_SALT
    return [uuid3(get_uuid_namespace(""), key)] + [
        uuid3(get_uuid_namespace_with_algorithm("", algorithm), key)
        for algorithm in get_fallback_algorithms()
    ]


def _delete_salt_entries() -> None:
    from superset.extensions import db
    from superset.key_value.models import KeyValueEntry

    db.session.query(KeyValueEntry).filter(
        KeyValueEntry.__table__.c.uuid.in_(_salt_uuids())
    ).delete(synchronize_session=False)
    db.session.commit()


@pytest.fixture
def legacy_salt(app_context: None) -> Iterator[str]:
    """Store the dashboard permalink salt under a fallback algorithm only."""
    from superset.daos.key_value import KeyValueDAO
    from superset.extensions import db
    from superset.key_value.shared_entries import CODEC, RESOURCE

    _delete_salt_entries()
    KeyValueDAO.create_entry(RESOURCE, "legacy-salt", CODEC, _salt_uuids()[1])
    db.session.commit()
    yield "legacy-salt"
    db.session.rollback()
    _delete_salt_entries()


def test_get_permalink_salt_copies_legacy_entry_to_current_key(
    legacy_salt: str,
) -> None:
    """Reading a legacy salt returns it and stores a copy under the current key."""
    from superset.daos.key_value import KeyValueDAO
    from superset.extensions import db
    from superset.key_value.shared_entries import CODEC, get_permalink_salt, RESOURCE
    from superset.key_value.types import SharedKey

    current_uuid, legacy_uuid, *_ = _salt_uuids()

    assert get_permalink_salt(SharedKey.DASHBOARD_PERMALINK_SALT) == legacy_salt
    # Only committed rows survive the rollback.
    db.session.rollback()
    assert KeyValueDAO.get_value(RESOURCE, current_uuid, CODEC) == legacy_salt
    assert KeyValueDAO.get_value(RESOURCE, legacy_uuid, CODEC) == legacy_salt
    assert get_permalink_salt(SharedKey.DASHBOARD_PERMALINK_SALT) == legacy_salt


def test_get_permalink_salt_tolerates_current_entry_created_concurrently(
    mocker: MockerFixture, legacy_salt: str
) -> None:
    """If the current-key entry appears mid-read, the legacy salt is returned."""
    from superset.daos.key_value import KeyValueDAO
    from superset.extensions import db
    from superset.key_value.shared_entries import CODEC, get_permalink_salt, RESOURCE
    from superset.key_value.types import SharedKey

    current_uuid, *_ = _salt_uuids()
    get_value = KeyValueDAO.get_value
    first_read = True

    def get_value_then_concurrent_write(*args: Any, **kwargs: Any) -> Any:
        # The read under the current key misses; another reader's copy of the
        # legacy salt then lands before this one inserts its own.
        nonlocal first_read
        value = get_value(*args, **kwargs)
        if first_read:
            first_read = False
            assert value is None
            KeyValueDAO.create_entry(RESOURCE, legacy_salt, CODEC, current_uuid)
            db.session.flush()
        return value

    mocker.patch.object(
        KeyValueDAO, "get_value", side_effect=get_value_then_concurrent_write
    )

    assert get_permalink_salt(SharedKey.DASHBOARD_PERMALINK_SALT) == legacy_salt
    mocker.stopall()
    db.session.rollback()
    assert KeyValueDAO.get_value(RESOURCE, current_uuid, CODEC) == legacy_salt


def test_get_shared_value_returns_legacy_value_when_copy_cannot_be_created(
    mocker: MockerFixture, legacy_salt: str
) -> None:
    """A copy that cannot be encoded does not fail the read."""
    from superset.daos.key_value import KeyValueDAO
    from superset.extensions import db
    from superset.key_value.exceptions import KeyValueCreateFailedError
    from superset.key_value.shared_entries import CODEC, get_shared_value, RESOURCE
    from superset.key_value.types import SharedKey

    current_uuid, *_ = _salt_uuids()
    mocker.patch.object(
        KeyValueDAO,
        "create_entry",
        side_effect=KeyValueCreateFailedError("Unable to encode value"),
    )

    assert get_shared_value(SharedKey.DASHBOARD_PERMALINK_SALT) == legacy_salt
    mocker.stopall()
    db.session.rollback()
    assert KeyValueDAO.get_value(RESOURCE, current_uuid, CODEC) is None


def test_get_shared_value_returns_legacy_value_when_current_entry_holds_null(
    legacy_salt: str,
) -> None:
    """A stored null under the current key reads as the legacy value."""
    from superset.daos.key_value import KeyValueDAO
    from superset.extensions import db
    from superset.key_value.shared_entries import CODEC, get_shared_value, RESOURCE
    from superset.key_value.types import SharedKey

    current_uuid, *_ = _salt_uuids()
    KeyValueDAO.create_entry(RESOURCE, None, CODEC, current_uuid)
    db.session.commit()

    assert get_shared_value(SharedKey.DASHBOARD_PERMALINK_SALT) == legacy_salt
    # The existing row is left as it is.
    db.session.rollback()
    assert KeyValueDAO.get_value(RESOURCE, current_uuid, CODEC) is None
