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
"""
JWTs and API keys follow the same sign-out time as browser sessions: once a
user's ``sessions_invalidated_at`` is set (for example by disabling the
account), a credential issued before it is no longer accepted, and one issued
afterwards is.
"""

import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from flask import current_app, g
from flask_appbuilder.security.sqla.models import User
from flask_jwt_extended import create_access_token, create_refresh_token
from freezegun import freeze_time
from sqlalchemy.orm.session import Session

from superset.extensions import db, security_manager
from superset.mcp_service.auth import (
    _resolve_user_from_jwt_context,
    _validate_api_key_fallback,
)
from superset.mcp_service.composite_token_verifier import CompositeTokenVerifier
from superset.models.user_attributes import UserAttribute
from superset.security.session_invalidation import is_credential_invalidated

# All within the access token lifetime, so only the sign-out time decides.
ISSUED = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
DISABLED = datetime(2026, 1, 1, 10, 2, tzinfo=timezone.utc)
REENABLED = datetime(2026, 1, 1, 10, 4, tzinfo=timezone.utc)
LATER = datetime(2026, 1, 1, 10, 6, tzinfo=timezone.utc)


@pytest.fixture
def user(session: Session, mocker: Any) -> User:
    # Look users up in the real test session, and grant every permission so
    # the tests exercise only the credential checks.
    mocker.patch("superset.security.SupersetSecurityManager.session", session)
    mocker.patch.object(security_manager, "_has_view_access", return_value=True)
    mocker.patch(
        "superset.views.users.api.user_response_schema.dump",
        side_effect=lambda user: {"id": user.id},
    )
    User.metadata.create_all(session.get_bind())
    UserAttribute.metadata.create_all(session.get_bind())
    user = User(
        first_name="Token",
        last_name="User",
        username="token_sign_out_user",
        email="token_sign_out_user@example.org",
        active=True,
    )
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def api_keys_enabled(mocker: Any) -> None:
    mocker.patch.dict(current_app.config, {"FAB_API_KEY_ENABLED": True})


def _tokens(user: User) -> dict[str, str]:
    identity = str(user.id)
    return {
        "access": create_access_token(identity=identity, fresh=True),
        "refresh": create_refresh_token(identity=identity),
    }


def _disable_and_reenable(user: User) -> None:
    with freeze_time(DISABLED):
        user.active = False
        db.session.commit()
    with freeze_time(REENABLED):
        user.active = True
        db.session.commit()
    assert user.extra_attributes[0].sessions_invalidated_at is not None


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _forget_previous_request() -> None:
    # The test app context outlives each request, so drop the user that an
    # earlier request resolved; only the bearer credential is then in play.
    for key in (
        "_login_user",
        "user",
        "_api_key_user",
        "_jwt_extended_jwt",
        "_jwt_extended_jwt_header",
        "_jwt_extended_jwt_user",
    ):
        g.pop(key, None)


def _me(client: Any, token: str) -> int:
    _forget_previous_request()
    return client.get("/api/v1/me/", headers=_bearer(token)).status_code


def _refresh(client: Any, token: str) -> int:
    _forget_previous_request()
    return client.post("/api/v1/security/refresh", headers=_bearer(token)).status_code


# -- JWT access and refresh tokens --


def test_access_token_issued_before_disable_is_rejected_after_reenable(
    client: Any, user: User
) -> None:
    with freeze_time(ISSUED):
        tokens = _tokens(user)
        assert _me(client, tokens["access"]) == 200

    _disable_and_reenable(user)

    with freeze_time(LATER):
        assert _me(client, tokens["access"]) == 401


def test_refresh_token_issued_before_disable_is_rejected_after_reenable(
    client: Any, user: User
) -> None:
    with freeze_time(ISSUED):
        tokens = _tokens(user)

    _disable_and_reenable(user)

    with freeze_time(LATER):
        assert _refresh(client, tokens["refresh"]) == 401


def test_tokens_issued_after_reenable_are_accepted(client: Any, user: User) -> None:
    _disable_and_reenable(user)

    with freeze_time(LATER):
        tokens = _tokens(user)
        assert _me(client, tokens["access"]) == 200
        assert _refresh(client, tokens["refresh"]) == 200


def test_tokens_of_user_never_disabled_are_accepted(client: Any, user: User) -> None:
    with freeze_time(ISSUED):
        tokens = _tokens(user)

    with freeze_time(LATER):
        assert _me(client, tokens["access"]) == 200
        assert _refresh(client, tokens["refresh"]) == 200
    assert not user.extra_attributes


# -- API keys --


@pytest.fixture(params=["UTC", "America/Chicago", "Asia/Tokyo"])
def local_timezone(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Exercise naive local creation times on both sides of UTC."""
    try:
        with monkeypatch.context() as environment:
            environment.setenv("TZ", request.param)
            time.tzset()
            yield
    finally:
        time.tzset()


def _create_api_key(user: User, created_on: datetime | None = None) -> str:
    result = security_manager.create_api_key(user, name="test key")
    assert result is not None
    if created_on is not None:
        model = security_manager.api_key_model
        api_key = db.session.query(model).filter_by(uuid=result["uuid"]).one()
        api_key.created_on = created_on
        db.session.commit()
    return result["key"]


def _disable_and_reenable_in_the_past(user: User) -> None:
    """Disable and re-enable ``user`` a few minutes before the real clock."""
    now = datetime.now(timezone.utc)
    with freeze_time(now - timedelta(minutes=10)):
        user.active = False
        db.session.commit()
    with freeze_time(now - timedelta(minutes=5)):
        user.active = True
        db.session.commit()


def _old_api_key(user: User) -> str:
    """An API key created before the user is disabled and re-enabled."""
    # FAB stores ``created_on`` as a naive local ``datetime.now()``.
    key = _create_api_key(user, created_on=datetime.now() - timedelta(minutes=20))
    _disable_and_reenable_in_the_past(user)
    return key


@pytest.mark.usefixtures("api_keys_enabled", "local_timezone")
def test_api_key_created_before_disable_is_rejected_after_reenable(
    client: Any, user: User
) -> None:
    key = _old_api_key(user)

    assert security_manager.validate_api_key(key) is None
    assert _me(client, key) == 401


@pytest.mark.usefixtures("api_keys_enabled", "local_timezone")
def test_api_key_created_after_reenable_is_accepted(client: Any, user: User) -> None:
    _disable_and_reenable_in_the_past(user)
    key = _create_api_key(user)

    assert security_manager.validate_api_key(key) == user
    assert _me(client, key) == 200


@pytest.mark.usefixtures("api_keys_enabled")
def test_api_key_of_user_never_disabled_is_accepted(client: Any, user: User) -> None:
    key = _create_api_key(user, created_on=datetime.now() - timedelta(days=30))

    assert security_manager.validate_api_key(key) == user
    assert _me(client, key) == 200


# -- MCP --


def _mcp_access_token(claims: dict[str, Any]) -> MagicMock:
    token = MagicMock()
    token.claims = claims
    token.client_id = ""
    del token.subject
    del token.payload
    return token


def _resolve_mcp_jwt_user(user: User, iat: datetime) -> Any:
    token = _mcp_access_token({"sub": user.username, "iat": int(iat.timestamp())})
    with (
        patch("fastmcp.server.dependencies.get_access_token", return_value=token),
        patch(
            "superset.mcp_service.auth.load_user_with_relationships",
            return_value=user,
        ),
    ):
        return _resolve_user_from_jwt_context(current_app)


def test_mcp_jwt_issued_before_disable_is_rejected_after_reenable(
    user: User,
) -> None:
    _disable_and_reenable(user)

    with pytest.raises(ValueError, match="issued before"):
        _resolve_mcp_jwt_user(user, ISSUED)


def test_mcp_jwt_without_iat_is_rejected_after_reenable(user: User) -> None:
    _disable_and_reenable(user)
    token = _mcp_access_token({"sub": user.username})
    with (
        patch("fastmcp.server.dependencies.get_access_token", return_value=token),
        patch(
            "superset.mcp_service.auth.load_user_with_relationships",
            return_value=user,
        ),
    ):
        with pytest.raises(ValueError, match="no iat claim"):
            _resolve_user_from_jwt_context(current_app)


def test_mcp_jwt_issued_after_reenable_is_accepted(user: User) -> None:
    _disable_and_reenable(user)

    assert _resolve_mcp_jwt_user(user, LATER) == user


def _resolve_mcp_jwt_user_with_iat(user: User, iat: Any) -> Any:
    token: MagicMock = _mcp_access_token({"sub": user.username, "iat": iat})
    with (
        freeze_time(LATER),
        patch("fastmcp.server.dependencies.get_access_token", return_value=token),
        patch(
            "superset.mcp_service.auth.load_user_with_relationships",
            return_value=user,
        ),
    ):
        return _resolve_user_from_jwt_context(current_app)


@pytest.mark.parametrize(
    "iat",
    [
        int(LATER.timestamp()) * 1000,  # milliseconds rather than seconds
        int(LATER.timestamp()) + 3600,
        int(LATER.timestamp()) + 31,  # just past the clock skew
        10**400,
    ],
)
def test_mcp_jwt_with_future_iat_is_rejected_after_reenable(
    user: User, iat: int
) -> None:
    """An ``iat`` later than now is not a usable issue time, like a missing one."""
    _disable_and_reenable(user)

    with pytest.raises(ValueError, match="in the future"):
        _resolve_mcp_jwt_user_with_iat(user, iat)


def test_mcp_jwt_with_future_iat_of_user_never_disabled_is_accepted(
    user: User,
) -> None:
    assert _resolve_mcp_jwt_user_with_iat(user, int(LATER.timestamp()) * 1000) == user


@pytest.mark.parametrize("skew", [10, 30])
def test_mcp_jwt_with_iat_within_clock_skew_is_accepted(user: User, skew: int) -> None:
    _disable_and_reenable(user)

    iat = int(LATER.timestamp()) + skew
    assert _resolve_mcp_jwt_user_with_iat(user, iat) == user


def test_mcp_jwt_of_user_never_disabled_is_accepted(user: User) -> None:
    assert _resolve_mcp_jwt_user(user, ISSUED) == user


@pytest.mark.usefixtures("api_keys_enabled")
def test_mcp_api_key_created_before_disable_is_rejected_after_reenable(
    user: User,
) -> None:
    key = _old_api_key(user)
    verifier = CompositeTokenVerifier(None, ["sst_"], app=current_app)

    assert verifier._validate_api_key_sync(key) is None
    with pytest.raises(PermissionError):
        _validate_api_key_fallback(current_app, key)


@pytest.mark.usefixtures("api_keys_enabled")
def test_mcp_api_key_created_after_reenable_is_accepted(user: User) -> None:
    _disable_and_reenable_in_the_past(user)
    key = _create_api_key(user)
    verifier = CompositeTokenVerifier(None, ["sst_"], app=current_app)

    assert verifier._validate_api_key_sync(key) == (user.username, [])
    assert _validate_api_key_fallback(current_app, key) == user


@pytest.mark.usefixtures("api_keys_enabled")
def test_rejected_api_key_restores_the_previous_request_user(user: User) -> None:
    key = _old_api_key(user)
    g.user = "previous user"
    g._api_key_user = True

    assert security_manager.validate_api_key(key) is None
    assert g.user == "previous user"
    assert g._api_key_user is True


def test_rejected_jwt_leaves_no_request_user(user: User) -> None:
    _disable_and_reenable(user)
    g.pop("user", None)
    jwt_data = {"sub": str(user.id), "iat": int(ISSUED.timestamp())}

    assert security_manager.load_user_jwt({}, jwt_data) is None
    assert "user" not in g


def test_failed_check_restores_the_request_user(user: User, mocker: Any) -> None:
    _disable_and_reenable(user)
    g.user = "previous user"
    mocker.patch(
        "superset.security.session_invalidation.is_credential_invalidated",
        side_effect=RuntimeError("lookup failed"),
    )
    jwt_data = {"sub": str(user.id), "iat": int(LATER.timestamp())}

    with pytest.raises(RuntimeError, match="lookup failed"):
        security_manager.load_user_jwt({}, jwt_data)
    assert g.user == "previous user"


# -- Issue time handling --


@pytest.mark.parametrize(
    "issued_at",
    [None, "1767261600", True, float("nan"), float("inf")],
)
def test_unknown_issue_time_is_invalidated_when_a_sign_out_time_exists(
    user: User, issued_at: Any
) -> None:
    assert is_credential_invalidated(user, issued_at) is False
    _disable_and_reenable(user)
    assert is_credential_invalidated(user, issued_at) is True


def test_issue_time_equal_to_sign_out_time_is_accepted(user: User) -> None:
    _disable_and_reenable(user)
    epoch = DISABLED.timestamp()

    assert is_credential_invalidated(user, epoch - 1) is True
    assert is_credential_invalidated(user, int(epoch)) is False
    assert is_credential_invalidated(user, 10**400) is False
