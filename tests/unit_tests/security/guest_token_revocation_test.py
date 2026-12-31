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
from collections.abc import Iterator
from typing import Any, cast
from uuid import UUID, uuid3

import pytest
from flask import current_app
from pytest_mock import MockerFixture
from sqlalchemy.exc import SQLAlchemyError

from superset.extensions import appbuilder, db
from superset.security.guest_token import (
    bump_guest_token_revocation_version,
    get_current_guest_token_revocation_version,
    GUEST_TOKEN_REVOCATION_CLAIM,
    GuestTokenResources,
    GuestTokenResourceType,
    GuestTokenRevocationVersionError,
    GuestTokenRlsRule,
    GuestTokenUser,
)
from superset.security.manager import SupersetSecurityManager

USER: GuestTokenUser = {"username": "guest"}
RESOURCES: GuestTokenResources = [
    {"type": GuestTokenResourceType.DASHBOARD, "id": "some-uuid"}
]
RLS: list[GuestTokenRlsRule] = []


def _decode(sm: SupersetSecurityManager, raw_token: bytes) -> dict[str, Any]:
    # PyJWT returns a str at runtime, though the helper is typed as bytes.
    return sm.parse_jwt_guest_token(cast(str, raw_token))


def test_minted_token_carries_revocation_claim_when_enabled(
    mocker: MockerFixture, app_context: None
) -> None:
    """A token minted with revocation enabled carries the current version."""
    sm = SupersetSecurityManager(appbuilder)
    current_app.config["GUEST_TOKEN_REVOCATION_ENABLED"] = True
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=3,
    )

    raw_token = sm.create_guest_access_token(USER, RESOURCES, RLS)
    decoded = _decode(sm, raw_token)
    assert decoded[GUEST_TOKEN_REVOCATION_CLAIM] == 3


def test_minted_token_uses_default_version_when_disabled(
    mocker: MockerFixture, app_context: None
) -> None:
    """When revocation is disabled, the metadata store is not consulted."""
    sm = SupersetSecurityManager(appbuilder)
    current_app.config["GUEST_TOKEN_REVOCATION_ENABLED"] = False
    read_version = mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
    )

    raw_token = sm.create_guest_access_token(USER, RESOURCES, RLS)
    decoded = _decode(sm, raw_token)
    assert decoded[GUEST_TOKEN_REVOCATION_CLAIM] == 0
    read_version.assert_not_called()


def test_token_not_revoked_when_feature_disabled(
    mocker: MockerFixture, app_context: None
) -> None:
    """With the feature off, even an old-versioned token is never revoked."""
    sm = SupersetSecurityManager(appbuilder)
    current_app.config["GUEST_TOKEN_REVOCATION_ENABLED"] = False
    # Even if the stored version is high, disabled => never revoked.
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=99,
    )
    assert sm._is_guest_token_revoked({GUEST_TOKEN_REVOCATION_CLAIM: 0}) is False


def test_legacy_token_without_claim_valid_by_default(
    mocker: MockerFixture, app_context: None
) -> None:
    """A pre-feature token (no claim) is valid until version is bumped above 0."""
    sm = SupersetSecurityManager(appbuilder)
    current_app.config["GUEST_TOKEN_REVOCATION_ENABLED"] = True
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=0,
    )
    # No revocation claim at all (legacy token).
    assert sm._is_guest_token_revoked({"user": USER}) is False


def test_legacy_token_revoked_after_bump(
    mocker: MockerFixture, app_context: None
) -> None:
    """Once the expected version is bumped, legacy (v0) tokens are rejected."""
    sm = SupersetSecurityManager(appbuilder)
    current_app.config["GUEST_TOKEN_REVOCATION_ENABLED"] = True
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=1,
    )
    assert sm._is_guest_token_revoked({"user": USER}) is True


def test_current_versioned_token_not_revoked(
    mocker: MockerFixture, app_context: None
) -> None:
    """A token minted at the current version is accepted."""
    sm = SupersetSecurityManager(appbuilder)
    current_app.config["GUEST_TOKEN_REVOCATION_ENABLED"] = True
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=2,
    )
    assert sm._is_guest_token_revoked({GUEST_TOKEN_REVOCATION_CLAIM: 2}) is False
    assert sm._is_guest_token_revoked({GUEST_TOKEN_REVOCATION_CLAIM: 3}) is False


def test_malformed_claim_treated_as_default(
    mocker: MockerFixture, app_context: None
) -> None:
    """A non-integer claim falls back to the default version (0)."""
    sm = SupersetSecurityManager(appbuilder)
    current_app.config["GUEST_TOKEN_REVOCATION_ENABLED"] = True
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=1,
    )
    assert sm._is_guest_token_revoked({GUEST_TOKEN_REVOCATION_CLAIM: "oops"}) is True


def _revocation_uuids() -> list[UUID]:
    """The entry keys the revocation version can live under (current + legacy)."""
    # pylint: disable=import-outside-toplevel
    from superset.key_value.types import SharedKey
    from superset.key_value.utils import (
        get_fallback_algorithms,
        get_uuid_namespace,
        get_uuid_namespace_with_algorithm,
    )

    key = SharedKey.GUEST_TOKEN_REVOCATION_VERSION
    return [uuid3(get_uuid_namespace(""), key)] + [
        uuid3(get_uuid_namespace_with_algorithm("", algorithm), key)
        for algorithm in get_fallback_algorithms()
    ]


def _delete_revocation_entries() -> None:
    # pylint: disable=import-outside-toplevel
    from superset.key_value.models import KeyValueEntry

    db.session.query(KeyValueEntry).filter(
        KeyValueEntry.__table__.c.uuid.in_(_revocation_uuids())
    ).delete(synchronize_session=False)
    db.session.commit()  # pylint: disable=consider-using-transaction


@pytest.fixture
def clean_key_value_store(app_context: None) -> Iterator[None]:
    """Remove the revocation entries around a test; the bump commits its writes."""
    _delete_revocation_entries()
    yield
    _delete_revocation_entries()


def _stored_version() -> Any:
    # pylint: disable=import-outside-toplevel
    from superset.key_value.shared_entries import get_shared_value
    from superset.key_value.types import SharedKey

    return get_shared_value(SharedKey.GUEST_TOKEN_REVOCATION_VERSION)


def _store_version(value: Any) -> None:
    # pylint: disable=import-outside-toplevel
    from superset.key_value.shared_entries import upsert_shared_value
    from superset.key_value.types import SharedKey

    upsert_shared_value(SharedKey.GUEST_TOKEN_REVOCATION_VERSION, value)


def test_bump_increments_stored_version(clean_key_value_store: None) -> None:
    """bump_guest_token_revocation_version reads, increments and persists."""
    _store_version(5)

    assert bump_guest_token_revocation_version() == 6
    assert _stored_version() == 6
    assert bump_guest_token_revocation_version() == 7
    assert _stored_version() == 7


def test_bump_from_empty_store_creates_entry(clean_key_value_store: None) -> None:
    """The first bump, with no stored entry, writes default + 1."""
    assert _stored_version() is None

    assert bump_guest_token_revocation_version() == 1
    assert _stored_version() == 1


def test_bump_reads_entry_with_row_lock(
    mocker: MockerFixture, clean_key_value_store: None
) -> None:
    """The bump reads the stored entry with an exclusive row lock."""
    # pylint: disable=import-outside-toplevel
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.types import RowLock

    _store_version(2)
    get_entry = mocker.spy(KeyValueDAO, "get_entry")

    assert bump_guest_token_revocation_version() == 3
    assert get_entry.call_args_list[0].kwargs["lock"] == RowLock()


def test_bump_raises_on_read_error_and_keeps_version(
    mocker: MockerFixture, clean_key_value_store: None
) -> None:
    """A failed read during the bump raises and leaves the stored version as is."""
    # pylint: disable=import-outside-toplevel
    from superset.daos.key_value import KeyValueDAO

    _store_version(5)
    mocker.patch.object(
        KeyValueDAO,
        "get_entry",
        side_effect=SQLAlchemyError("metadata store unavailable"),
    )
    upsert = mocker.spy(KeyValueDAO, "upsert_entry")

    with pytest.raises(GuestTokenRevocationVersionError, match="unavailable"):
        bump_guest_token_revocation_version()

    upsert.assert_not_called()
    mocker.stopall()
    assert _stored_version() == 5


def test_bump_treats_invalid_stored_value_as_default(
    caplog: pytest.LogCaptureFixture, clean_key_value_store: None
) -> None:
    """A non-integer stored value is bumped from the default, as validation reads it."""
    _store_version("not-an-int")

    assert bump_guest_token_revocation_version() == 1
    assert _stored_version() == 1
    assert "not-an-int" in caplog.text


@pytest.mark.parametrize("stored", [float("inf"), None])
def test_bump_treats_unusable_stored_value_as_default(
    stored: Any, clean_key_value_store: None
) -> None:
    """An overflowing or JSON-null stored value is bumped from the default."""
    _store_version(stored)

    assert bump_guest_token_revocation_version() == 1
    assert _stored_version() == 1


def test_bump_continues_from_legacy_entry(clean_key_value_store: None) -> None:
    """With only a legacy-algorithm entry, the bump continues from its value."""
    # pylint: disable=import-outside-toplevel
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.shared_entries import CODEC, RESOURCE

    current_uuid, legacy_uuid, *_ = _revocation_uuids()
    KeyValueDAO.create_entry(RESOURCE, 7, CODEC, legacy_uuid)
    db.session.commit()  # pylint: disable=consider-using-transaction

    assert bump_guest_token_revocation_version() == 8
    assert KeyValueDAO.get_value(RESOURCE, current_uuid, CODEC) == 8


def test_bump_continues_from_entry_created_concurrently(
    mocker: MockerFixture, clean_key_value_store: None
) -> None:
    """If another bump creates the entry first, this one increments its value."""
    # pylint: disable=import-outside-toplevel
    from superset.daos.key_value import KeyValueDAO

    get_entry = KeyValueDAO.get_entry
    create_entry = KeyValueDAO.create_entry
    first_read = True

    def get_entry_missing_once(*args: Any, **kwargs: Any) -> Any:
        # The first locked read misses, as if another bump had not committed yet.
        nonlocal first_read
        if first_read:
            first_read = False
            _store_version(3)
            return None
        return get_entry(*args, **kwargs)

    def create_entry_conflicting(*args: Any, **kwargs: Any) -> Any:
        create_entry(*args, **kwargs)
        db.session.flush()  # raises: the row already exists

    get_entry_mock = mocker.patch.object(
        KeyValueDAO, "get_entry", side_effect=get_entry_missing_once
    )
    mocker.patch.object(
        KeyValueDAO, "create_entry", side_effect=create_entry_conflicting
    )

    assert bump_guest_token_revocation_version() == 4
    # The re-read after the conflicting insert locks the row as well.
    assert sum("lock" in call.kwargs for call in get_entry_mock.call_args_list) == 2
    mocker.stopall()
    assert _stored_version() == 4


def test_bump_raises_on_write_error_and_keeps_version(
    mocker: MockerFixture, clean_key_value_store: None
) -> None:
    """A failed write rolls back and leaves the stored version unchanged."""
    # pylint: disable=import-outside-toplevel
    from superset.daos.key_value import KeyValueDAO

    _store_version(5)
    upsert_entry = KeyValueDAO.upsert_entry

    def stage_then_fail(*args: Any, **kwargs: Any) -> Any:
        # Stage and flush the new value first, so only the rollback restores 5.
        upsert_entry(*args, **kwargs)
        db.session.flush()
        raise SQLAlchemyError("write failed")

    mocker.patch.object(KeyValueDAO, "upsert_entry", side_effect=stage_then_fail)

    with pytest.raises(GuestTokenRevocationVersionError):
        bump_guest_token_revocation_version()

    mocker.stopall()
    assert _stored_version() == 5


def test_failed_first_bump_leaves_no_entry(
    mocker: MockerFixture, clean_key_value_store: None
) -> None:
    """A first bump that fails after the placeholder insert leaves no row behind."""
    # pylint: disable=import-outside-toplevel
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.models import KeyValueEntry

    # On a SQLite metadata DB the savepoint around the placeholder insert is the
    # first statement that writes, so releasing it must not commit. Other backends
    # leave no row either, so the check holds whatever the test database is.
    mocker.patch.object(
        KeyValueDAO, "upsert_entry", side_effect=SQLAlchemyError("write failed")
    )

    with pytest.raises(GuestTokenRevocationVersionError):
        bump_guest_token_revocation_version()

    mocker.stopall()
    db.session.rollback()  # pylint: disable=consider-using-transaction
    assert (
        db.session.query(KeyValueEntry)
        .filter(KeyValueEntry.__table__.c.uuid.in_(_revocation_uuids()))
        .count()
        == 0
    )


def test_get_version_reads_stored_value(clean_key_value_store: None) -> None:
    """The validation-time getter returns the stored version."""
    _store_version(4)
    assert get_current_guest_token_revocation_version() == 4


def test_get_version_reads_legacy_entry_when_current_entry_created_concurrently(
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    clean_key_value_store: None,
) -> None:
    """A read that migrates a legacy entry tolerates a concurrent first write."""
    # pylint: disable=import-outside-toplevel
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.shared_entries import CODEC, RESOURCE

    current_uuid, legacy_uuid, *_ = _revocation_uuids()
    KeyValueDAO.create_entry(RESOURCE, 7, CODEC, legacy_uuid)
    db.session.commit()  # pylint: disable=consider-using-transaction

    get_value = KeyValueDAO.get_value
    first_read = True

    def get_value_then_concurrent_write(*args: Any, **kwargs: Any) -> Any:
        # The read under the current key misses; the row then appears before
        # the reader inserts its own copy of the legacy value.
        nonlocal first_read
        value = get_value(*args, **kwargs)
        if first_read:
            first_read = False
            assert value is None
            _store_version(8)
            db.session.flush()
        return value

    mocker.patch.object(
        KeyValueDAO, "get_value", side_effect=get_value_then_concurrent_write
    )

    with caplog.at_level("WARNING"):
        assert get_current_guest_token_revocation_version() == 7
    assert "Could not read guest token revocation version" not in caplog.text
    mocker.stopall()
    # The row written concurrently is kept, and later reads return it.
    assert KeyValueDAO.get_value(RESOURCE, current_uuid, CODEC) == 8
    assert get_current_guest_token_revocation_version() == 8


def test_get_version_migrates_legacy_entry(clean_key_value_store: None) -> None:
    """With only a legacy-algorithm entry, a read copies it to the current key."""
    # pylint: disable=import-outside-toplevel
    from superset.daos.key_value import KeyValueDAO
    from superset.key_value.shared_entries import CODEC, RESOURCE

    current_uuid, legacy_uuid, *_ = _revocation_uuids()
    KeyValueDAO.create_entry(RESOURCE, 7, CODEC, legacy_uuid)
    db.session.commit()  # pylint: disable=consider-using-transaction

    assert get_current_guest_token_revocation_version() == 7
    db.session.rollback()  # pylint: disable=consider-using-transaction
    assert KeyValueDAO.get_value(RESOURCE, current_uuid, CODEC) == 7
    assert KeyValueDAO.get_value(RESOURCE, legacy_uuid, CODEC) == 7


def test_get_version_defaults_when_missing(mocker: MockerFixture) -> None:
    """A missing metadata entry yields the default version 0."""
    # pylint: disable=import-outside-toplevel
    import superset.security.guest_token as gt

    mocker.patch(
        "superset.key_value.shared_entries.get_shared_value", return_value=None
    )
    assert gt.get_current_guest_token_revocation_version() == 0


def test_get_version_falls_back_on_store_error(mocker: MockerFixture) -> None:
    """A metadata-store read failure falls back to the default version (0).

    This exercises the broad-except branch that keeps a transient store outage
    from hard-failing every guest-token validation (fail-open to the
    pre-feature behaviour).
    """
    # pylint: disable=import-outside-toplevel
    import superset.security.guest_token as gt

    mocker.patch(
        "superset.key_value.shared_entries.get_shared_value",
        side_effect=RuntimeError("metadata store unavailable"),
    )
    assert gt.get_current_guest_token_revocation_version() == 0


def test_get_version_falls_back_on_malformed_stored_value(
    mocker: MockerFixture,
) -> None:
    """A non-integer stored value falls back to the default version (0)."""
    # pylint: disable=import-outside-toplevel
    import superset.security.guest_token as gt

    mocker.patch(
        "superset.key_value.shared_entries.get_shared_value",
        return_value="not-an-int",
    )
    assert gt.get_current_guest_token_revocation_version() == 0


def test_revoked_token_rejected_through_request_flow(
    mocker: MockerFixture, app_context: None
) -> None:
    """The full request->parse->revocation flow rejects a revoked token.

    ``get_guest_user_from_request`` must return ``None`` (so the login manager
    issues a 401) when a parsed, otherwise-valid token has been revoked by a
    version bump. A current-version token still resolves to a guest user.
    """
    sm = SupersetSecurityManager(appbuilder)
    current_app.config["GUEST_TOKEN_REVOCATION_ENABLED"] = True

    # Mint a token stamped with version 1.
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=1,
    )
    raw_token = sm.create_guest_access_token(USER, RESOURCES, RLS)

    header_name = current_app.config["GUEST_TOKEN_HEADER_NAME"]
    request = mocker.MagicMock()
    request.headers = {header_name: raw_token}
    request.form = {}

    # Expected version has been bumped above the token's version => revoked.
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=2,
    )
    assert sm.get_guest_user_from_request(request) is None

    # When the expected version matches, the same token resolves to a user.
    mocker.patch(
        "superset.security.manager.get_current_guest_token_revocation_version",
        return_value=1,
    )
    guest_user = sm.get_guest_user_from_request(request)
    assert guest_user is not None
    assert guest_user.is_guest_user is True
