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
"""The second sign-in factor: the held login, the challenge API and the hooks."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock

import pytest
from flask import Flask, g
from flask.sessions import SecureCookieSessionInterface
from flask_appbuilder.security.manager import AUTH_REMOTE_USER
from flask_appbuilder.security.sqla.models import User
from superset_core.authentication import (
    FactorPrompt,
    FactorRequirement,
    SecondFactor,
)
from werkzeug.security import generate_password_hash

from superset import db, security_manager
from superset.key_value.models import KeyValueEntry
from superset.key_value.types import KeyValueResource
from superset.models.core import Log
from superset.security import second_factor
from superset.security.session_invalidation import SESSION_LOGIN_AT_KEY
from superset.utils.machine_auth import MachineAuthProvider

PASSWORD = "Second-Factor-Passw0rd!"  # noqa: S105
CODE = "123456"
VERIFY_URL = "/api/v1/security/second_factor/verify"
PROMPT_URL = "/api/v1/security/second_factor/prompt"
RESEND_URL = "/api/v1/security/second_factor/resend"


class FakeFactor(SecondFactor):
    def __init__(self) -> None:
        self.requirement_value = FactorRequirement.VERIFY
        self.error: Exception | None = None
        self.begun: list[int] = []

    def requirement(self, user_id: int) -> FactorRequirement:
        if self.error:
            raise self.error
        return self.requirement_value

    def prompt(self, user_id: int) -> FactorPrompt:
        return FactorPrompt(label="Enter the code from your app", can_resend=True)

    def begin(self, user_id: int) -> None:
        self.begun.append(user_id)

    def verify(self, user_id: int, code: str) -> bool:
        # The host calls providers as the pending user.
        assert g.user.id == user_id
        return code == CODE


@pytest.fixture(autouse=True)
def _empty_registry() -> Iterator[None]:
    second_factor.registry.clear()
    yield
    second_factor.registry.clear()


@pytest.fixture
def factor() -> FakeFactor:
    second_factor.second_factor_impl("fake", "Fake factor")(FakeFactor)
    provider = second_factor.registry["fake"][0]
    assert isinstance(provider, FakeFactor)
    return provider


@pytest.fixture
def user() -> Iterator[User]:
    """A committed account: the login and verify flows commit themselves."""
    role = db.session.query(security_manager.role_model).filter_by(name="Admin").one()
    created = User(
        first_name="Second",
        last_name="Factor",
        username="second_factor_user",
        email="second_factor_user@example.org",
        active=True,
        roles=[role],
        password=generate_password_hash(PASSWORD),
    )
    db.session.add(created)
    db.session.commit()
    user_id = created.id

    yield created

    db.session.rollback()
    db.session.query(Log).filter(Log.user_id == user_id).delete(
        synchronize_session=False
    )
    db.session.query(KeyValueEntry).filter(
        KeyValueEntry.resource == KeyValueResource.SECOND_FACTOR_ATTEMPT.value
    ).delete(synchronize_session=False)
    db.session.delete(db.session.get(User, user_id))
    db.session.commit()


@pytest.fixture
def client(app: Flask) -> Iterator[Any]:
    with app.test_client() as test_client:
        yield test_client
    # The unit-test app context outlives each request, and Flask-Login caches
    # the resolved user on it.
    g.pop("_login_user", None)


def _form_login(client: Any, next_url: str = "/dashboard/list/") -> Any:
    return client.post(
        f"/login/?next={next_url}",
        data={"username": "second_factor_user", "password": PASSWORD},
    )


def _jwt_login(client: Any) -> Any:
    return client.post(
        "/api/v1/security/login",
        json={
            "username": "second_factor_user",
            "password": PASSWORD,
            "provider": "db",
        },
    )


def _session(client: Any) -> dict[str, Any]:
    with client.session_transaction() as sess:
        return dict(sess)


def _attempt_rows() -> int:
    return (
        db.session.query(KeyValueEntry)
        .filter(KeyValueEntry.resource == KeyValueResource.SECOND_FACTOR_ATTEMPT.value)
        .count()
    )


def test_no_provider_leaves_login_unchanged(client: Any, user: User) -> None:
    response = _form_login(client)

    assert response.status_code == 302
    assert response.headers["Location"] == "/dashboard/list/"
    stored = _session(client)
    assert stored["_user_id"] == str(user.id)
    assert SESSION_LOGIN_AT_KEY in stored
    assert second_factor.PENDING_KEY not in stored

    jwt = _jwt_login(client)
    assert jwt.status_code == 200
    assert "access_token" in jwt.json


def test_hooks_do_not_touch_the_session_when_unused(
    app: Flask, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without providers or enforced roles, responses stay byte-identical: the
    hooks never read the session (which would add ``Vary: Cookie``)."""
    fake_session = MagicMock()
    monkeypatch.setattr(second_factor, "session", fake_session)
    with app.test_request_context("/"):
        assert second_factor._refuse_mixed_session() is None
        response = app.response_class("ok")
        assert second_factor._hold_login(response) is response
    assert fake_session.mock_calls == []


def test_verify_requirement_holds_form_login(
    client: Any, user: User, factor: FakeFactor
) -> None:
    response = _form_login(client)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login/second-factor/")
    stored = _session(client)
    assert "_user_id" not in stored
    assert SESSION_LOGIN_AT_KEY not in stored
    pending = stored[second_factor.PENDING_KEY]
    assert pending["uid"] == user.id
    assert pending["factors"] == ["fake"]
    assert pending["next"] == "/dashboard/list/"
    assert pending["exp"] > time.time()
    assert factor.begun == [user.id]


def test_verify_requirement_refuses_jwt_tokens(
    client: Any, user: User, factor: FakeFactor
) -> None:
    response = _jwt_login(client)

    assert response.status_code == 401
    assert response.json["second_factor_required"] is True
    assert "access_token" not in response.json
    assert "refresh_token" not in response.json


def test_prompt_and_resend(client: Any, user: User, factor: FakeFactor) -> None:
    _form_login(client)

    prompt = client.get(PROMPT_URL)
    assert prompt.status_code == 200
    assert prompt.json["result"] == {
        "factor": "fake",
        "label": "Enter the code from your app",
        "input": "code",
        "code_length": 6,
        "can_resend": True,
    }

    assert client.post(RESEND_URL).status_code == 200
    assert factor.begun == [user.id, user.id]


def test_correct_code_signs_in_and_redirects(
    client: Any, user: User, factor: FakeFactor
) -> None:
    _form_login(client)

    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})

    assert response.status_code == 200
    assert response.json["redirect"] == "/dashboard/list/"
    stored = _session(client)
    assert stored["_user_id"] == str(user.id)
    assert SESSION_LOGIN_AT_KEY in stored
    assert second_factor.PENDING_KEY not in stored
    actions = {
        log.action for log in db.session.query(Log).filter(Log.user_id == user.id)
    }
    assert "UserSecondFactorVerified" in actions


def test_unsafe_next_falls_back_to_index(
    client: Any, user: User, factor: FakeFactor
) -> None:
    _form_login(client)
    with client.session_transaction() as sess:
        sess[second_factor.PENDING_KEY] = {
            **sess[second_factor.PENDING_KEY],
            "next": "https://evil.example.org/",
        }

    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})

    assert response.status_code == 200
    assert "evil.example.org" not in response.json["redirect"]


def test_unknown_factor_is_rejected(
    client: Any, user: User, factor: FakeFactor
) -> None:
    _form_login(client)

    response = client.post(VERIFY_URL, json={"factor": "other", "code": CODE})

    assert response.status_code == 400
    assert _attempt_rows() == 0


def test_wrong_codes_count_and_lock_out(
    client: Any, user: User, factor: FakeFactor
) -> None:
    _form_login(client)
    pending = _session(client)[second_factor.PENDING_KEY]

    for attempt in range(1, second_factor.MAX_ATTEMPTS):
        response = client.post(VERIFY_URL, json={"factor": "fake", "code": "000000"})
        assert response.status_code == 401
        assert "start_over" not in response.json
        assert _attempt_rows() == attempt

    response = client.post(VERIFY_URL, json={"factor": "fake", "code": "000000"})
    assert response.status_code == 401
    assert response.json["start_over"] is True
    assert second_factor.PENDING_KEY not in _session(client)
    actions = [log.action for log in db.session.query(Log).filter_by(user_id=None)]
    assert actions.count("UserSecondFactorFailed") >= second_factor.MAX_ATTEMPTS

    # The count lives on the server: replaying the old session cookie, even
    # with the right code, does not buy more attempts.
    with client.session_transaction() as sess:
        sess[second_factor.PENDING_KEY] = pending
    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})
    assert response.status_code == 401
    assert response.json["start_over"] is True
    assert "_user_id" not in _session(client)


def test_expired_pending_login_starts_over(
    client: Any, user: User, factor: FakeFactor
) -> None:
    _form_login(client)
    with client.session_transaction() as sess:
        sess[second_factor.PENDING_KEY] = {
            **sess[second_factor.PENDING_KEY],
            "exp": time.time() - 1,
        }

    assert client.get(PROMPT_URL).json["start_over"] is True
    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})
    assert response.status_code == 401
    assert response.json["start_over"] is True
    assert "_user_id" not in _session(client)


def test_backstop_signs_out_a_pending_session(
    client: Any, user: User, factor: FakeFactor
) -> None:
    _form_login(client)
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
    g.pop("_login_user", None)

    response = client.get("/api/v1/me/")

    assert response.status_code == 401
    stored = _session(client)
    assert "_user_id" not in stored
    assert second_factor.PENDING_KEY not in stored


def test_provider_error_refuses_sign_in(
    client: Any, user: User, factor: FakeFactor
) -> None:
    factor.error = RuntimeError("storage down")

    response = _form_login(client)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login/")
    stored = _session(client)
    assert "_user_id" not in stored
    assert second_factor.PENDING_KEY not in stored
    assert any("unavailable" in message for _, message in stored["_flashes"])

    jwt = _jwt_login(client)
    assert jwt.status_code == 401
    assert "access_token" not in jwt.json


def test_enforced_role_without_provider_refuses_sign_in(
    app: Flask, client: Any, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(app.config, "AUTH_SECOND_FACTOR_REQUIRED_ROLES", ["Admin"])

    response = _form_login(client)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/login/")
    stored = _session(client)
    assert "_user_id" not in stored
    assert any("none is available" in message for _, message in stored["_flashes"])


def test_enforced_role_needing_enrollment_refuses_sign_in(
    app: Flask,
    client: Any,
    user: User,
    factor: FakeFactor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(app.config, "AUTH_SECOND_FACTOR_REQUIRED_ROLES", ["Admin"])
    factor.requirement_value = FactorRequirement.ENROLL

    _form_login(client)

    stored = _session(client)
    assert "_user_id" not in stored
    assert any("not enrolled" in message for _, message in stored["_flashes"])


def test_enrollment_without_enforcement_signs_in(
    client: Any, user: User, factor: FakeFactor
) -> None:
    factor.requirement_value = FactorRequirement.ENROLL

    _form_login(client)

    assert _session(client)["_user_id"] == str(user.id)
    assert factor.begun == []


def test_machine_auth_is_unaffected(app: Flask, user: User, factor: FakeFactor) -> None:
    cookies = MachineAuthProvider.get_auth_cookies(user)

    session_interface = app.session_interface
    assert isinstance(session_interface, SecureCookieSessionInterface)
    serializer = session_interface.get_signing_serializer(app)
    assert serializer is not None
    stored = serializer.loads(cookies[app.config["SESSION_COOKIE_NAME"]])
    assert stored["_user_id"] == str(user.id)
    assert second_factor.PENDING_KEY not in stored
    assert factor.begun == []


def test_duplicate_factor_id_is_rejected(factor: FakeFactor) -> None:
    class OtherFactor(FakeFactor):
        pass

    with pytest.raises(ValueError, match="already registered"):
        second_factor.second_factor_impl("fake", "Other")(OtherFactor)


@pytest.mark.parametrize("app", [{"AUTH_TYPE": AUTH_REMOTE_USER}], indirect=True)
def test_challenge_page_is_served_under_remote_user(app: Flask) -> None:
    rules = {rule.rule: rule.endpoint for rule in app.url_map.iter_rules()}
    assert rules["/login/second-factor/"] == second_factor.CHALLENGE_ENDPOINT


def test_held_responses_keep_configured_headers(
    app: Flask,
    client: Any,
    user: User,
    factor: FakeFactor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(app.config, "HTTP_HEADERS", {"X-Second-Factor-Test": "1"})

    assert _form_login(client).headers.get("X-Second-Factor-Test") == "1"
    assert _jwt_login(client).headers.get("X-Second-Factor-Test") == "1"


def test_abandoned_challenge_does_not_sign_out_a_later_login(
    client: Any, user: User, factor: FakeFactor
) -> None:
    _form_login(client)
    assert second_factor.PENDING_KEY in _session(client)

    factor.requirement_value = FactorRequirement.NONE
    _form_login(client)
    g.pop("_login_user", None)

    stored = _session(client)
    assert stored["_user_id"] == str(user.id)
    assert second_factor.PENDING_KEY not in stored
    client.get("/api/v1/me/")
    assert _session(client)["_user_id"] == str(user.id)


def test_uninstalled_factor_starts_over(
    client: Any, user: User, factor: FakeFactor
) -> None:
    _form_login(client)
    second_factor.registry.clear()

    assert client.get(PROMPT_URL).json["start_over"] is True
    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})
    assert response.status_code == 401
    assert response.json["start_over"] is True


RATE_LIMITED = {"RATELIMIT_ENABLED": True, "AUTH_RATE_LIMIT": "2 per minute"}


@pytest.mark.parametrize("app", [RATE_LIMITED], indirect=True)
def test_challenge_endpoints_are_rate_limited(client: Any) -> None:
    statuses = [
        client.post(VERIFY_URL, json={"factor": "fake", "code": CODE}).status_code
        for _ in range(3)
    ]
    assert statuses == [401, 401, 429]


@pytest.mark.parametrize(
    "app", [{**RATE_LIMITED, "AUTH_RATE_LIMITED": False}], indirect=True
)
def test_rate_limit_follows_auth_rate_limited(client: Any) -> None:
    statuses = {
        client.post(VERIFY_URL, json={"factor": "fake", "code": CODE}).status_code
        for _ in range(3)
    }
    assert statuses == {401}
