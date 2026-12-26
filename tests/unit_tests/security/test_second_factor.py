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

import re
import time
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest
from flask import Flask, g, redirect, session
from flask.sessions import SecureCookieSessionInterface
from flask_appbuilder.security.manager import AUTH_REMOTE_USER
from flask_appbuilder.security.sqla.models import Group, User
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
        KeyValueEntry.resource.in_(
            [
                KeyValueResource.SECOND_FACTOR_ATTEMPT.value,
                KeyValueResource.SECOND_FACTOR_THROTTLE.value,
            ]
        )
    ).delete(synchronize_session=False)
    db.session.delete(db.session.get(User, user_id))
    db.session.commit()


class Clock:
    """The second-factor module's clock, started just after a 15-minute
    boundary so a test never straddles two lock windows. It runs ahead of the
    real clock, so key-value rows never look expired to the database."""

    def __init__(self) -> None:
        self.now = (time.time() // 900 + 1) * 900 + 1

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(second_factor, "time", fake)
    return fake


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Every audit event, as (action, payload)."""
    events: list[tuple[str, dict[str, Any]]] = []

    def record(action: str, payload: dict[str, Any]) -> None:
        events.append((action, payload))

    monkeypatch.setattr("superset.security.manager._log_audit_event", record)
    monkeypatch.setattr("superset.security.api._log_audit_event", record)
    return events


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


def test_prompt_and_resend(
    client: Any, user: User, factor: FakeFactor, clock: Clock
) -> None:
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

    clock.advance(31)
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


@pytest.mark.parametrize("result", [1, "yes"])
def test_truthy_non_true_result_refuses_sign_in(
    client: Any,
    user: User,
    factor: FakeFactor,
    monkeypatch: pytest.MonkeyPatch,
    result: Any,
) -> None:
    monkeypatch.setattr(factor, "verify", lambda user_id, code: result)
    _form_login(client)

    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})

    assert response.status_code == 401
    assert "_user_id" not in _session(client)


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


def test_backstop_signs_out_a_hold_that_failed_midway(
    app: Flask,
    client: Any,
    user: User,
    factor: FakeFactor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the hold breaks after FAB's ``login_user``, Flask still saves the
    signed-in session with the 500; the marker set by ``on_primary_login``
    makes the next request sign it out."""
    monkeypatch.setitem(app.config, "PROPAGATE_EXCEPTIONS", False)
    with monkeypatch.context() as broken:
        broken.setattr(
            second_factor, "logout_user", MagicMock(side_effect=RuntimeError)
        )
        assert _form_login(client).status_code == 500
    g.pop("_login_user", None)
    assert _session(client)["_user_id"] == str(user.id)

    response = client.get("/api/v1/me/")

    assert response.status_code == 401
    stored = _session(client)
    assert "_user_id" not in stored
    assert second_factor.HOLD_KEY not in stored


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
    messages = [message for _, message in stored["_flashes"]]
    assert any("not enrolled" in message for message in messages)
    assert not any(" at /" in message for message in messages)


def test_enforced_role_needing_enrollment_names_the_enroll_page(
    app: Flask,
    client: Any,
    user: User,
    factor: FakeFactor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(app.config, "AUTH_SECOND_FACTOR_REQUIRED_ROLES", ["Admin"])
    factor.requirement_value = FactorRequirement.ENROLL
    factor.enroll_page = "/extensions/pages/fake.settings"

    _form_login(client)

    stored = _session(client)
    assert "_user_id" not in stored
    assert second_factor.PENDING_KEY not in stored
    assert any(
        "then enroll at /extensions/pages/fake.settings" in message
        for _, message in stored["_flashes"]
    )

    # Under REMOTE_USER the refusal is a plain-text page.
    monkeypatch.setitem(app.config, "AUTH_TYPE", AUTH_REMOTE_USER)
    response = _form_login(client)
    assert response.status_code == 403
    assert response.mimetype == "text/plain"
    assert b"/extensions/pages/fake.settings" in response.data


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


# Security review #1 regressions.


def test_enforced_role_from_a_group_is_enforced(
    app: Flask, client: Any, user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 1: roles that come from a FAB group count too."""
    monkeypatch.setitem(app.config, "AUTH_SECOND_FACTOR_REQUIRED_ROLES", ["Admin"])
    group = Group(name="second_factor_group", label="2FA", roles=list(user.roles))
    user.roles = []
    user.groups = [group]
    db.session.commit()
    try:
        _form_login(client)

        stored = _session(client)
        assert "_user_id" not in stored
        assert any("none is available" in message for _, message in stored["_flashes"])
    finally:
        user.groups = []
        db.session.delete(group)
        db.session.commit()


def test_failures_across_sign_ins_lock_the_user(
    client: Any,
    user: User,
    factor: FakeFactor,
    clock: Clock,
    audit: list[tuple[str, dict[str, Any]]],
) -> None:
    """Item 2: a new primary sign-in resets the per-nonce cap, not the
    per-user one: ten failures in fifteen minutes lock the user."""
    _form_login(client)
    spare = _session(client)[second_factor.PENDING_KEY]
    for _ in range(2):
        _form_login(client)
        for _ in range(5):
            client.post(VERIFY_URL, json={"factor": "fake", "code": "000000"})

    # The primary sign-in is refused while locked ...
    response = _form_login(client)
    assert response.headers["Location"].endswith("/login/")
    stored = _session(client)
    assert "_user_id" not in stored
    assert second_factor.PENDING_KEY not in stored
    assert any("Too many" in message for _, message in stored["_flashes"])

    # ... and so is a pending sign-in from before the lock, with the right code.
    with client.session_transaction() as sess:
        sess[second_factor.PENDING_KEY] = spare
    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})
    assert response.status_code == 401
    assert response.json["start_over"] is True
    assert "_user_id" not in _session(client)
    assert "UserSecondFactorLocked" in [action for action, _ in audit]

    # The lock lifts with the window.
    clock.advance(900)
    assert _form_login(client).headers["Location"].endswith("/login/second-factor/")


def _same_origin(url: str) -> bool:
    """Whether a browser would stay on this origin when sent to ``url``."""
    if re.search(r"[\\\x00-\x20\x7f]", url):
        return False
    parts = urlsplit(url)
    return parts.scheme in ("", "http") and parts.netloc in ("", "localhost")


UNSAFE_NEXT = [
    "/\\evil.example",
    "/\\/evil.example",
    "\\\\evil",
    "//evil.example",
    "https://evil.example/",
    "/\t/evil.example",
    "/\x01/evil.example",
    "/x\x7f\\evil.example",
]


@pytest.mark.parametrize("next_url", UNSAFE_NEXT)
def test_unsafe_stored_next_is_not_returned(
    client: Any, user: User, factor: FakeFactor, next_url: str
) -> None:
    """Item 3: verify never answers with a cross-origin ``redirect``."""
    _form_login(client)
    with client.session_transaction() as sess:
        sess[second_factor.PENDING_KEY] = {
            **sess[second_factor.PENDING_KEY],
            "next": next_url,
        }

    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})

    assert response.status_code == 200
    assert _same_origin(response.json["redirect"]), response.json["redirect"]


@pytest.mark.parametrize(
    "query",
    ["%2F%5Cevil.example", "/%5C/evil.example", "%5C%5Cevil", "%2F%2Fevil.example"],
)
def test_unsafe_login_next_is_not_stored(
    client: Any, user: User, factor: FakeFactor, query: str
) -> None:
    """Item 3: the ``next`` FAB accepted is checked again before it is kept."""
    _form_login(client, query)

    stored = _session(client)[second_factor.PENDING_KEY]["next"]
    assert stored is None or _same_origin(stored), stored


def test_encoded_backslash_stays_a_local_path(
    client: Any, user: User, factor: FakeFactor
) -> None:
    """Item 3: a literal ``%5C`` is not a separator to browsers, so it is kept
    as a path on this origin."""
    _form_login(client, "/%255Cevil.example")

    assert _session(client)[second_factor.PENDING_KEY]["next"] == "/%5Cevil.example"
    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})
    assert response.json["redirect"] == "/%5Cevil.example"


def test_resend_has_a_cooldown_and_a_cap(
    client: Any, user: User, factor: FakeFactor, clock: Clock
) -> None:
    """Item 4: three resends per pending sign-in, 30 s apart."""
    _form_login(client)

    assert client.post(RESEND_URL).status_code == 429
    for _ in range(3):
        clock.advance(31)
        assert client.post(RESEND_URL).status_code == 200
    assert client.post(RESEND_URL).status_code == 429
    clock.advance(31)
    assert client.post(RESEND_URL).status_code == 429
    assert len(factor.begun) == 4


def test_sends_are_capped_per_user(
    client: Any,
    user: User,
    factor: FakeFactor,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 4: signing in again does not reset the per-user send count."""
    monkeypatch.setattr(second_factor, "MAX_USER_SENDS", 3)
    _form_login(client)
    for _ in range(2):
        clock.advance(31)
        assert client.post(RESEND_URL).status_code == 200
    clock.advance(31)
    assert client.post(RESEND_URL).status_code == 429

    _form_login(client)
    stored = _session(client)
    assert "_user_id" not in stored
    assert second_factor.PENDING_KEY not in stored
    assert any("Too many codes" in message for _, message in stored["_flashes"])
    assert len(factor.begun) == 3


def test_failed_oauth_callback_creates_no_pending_state(
    app: Flask, user: User, factor: FakeFactor
) -> None:
    """Item 5: FAB's ``oauth_authorized`` calls ``auth_user_oauth`` (and so
    ``on_user_login``) before it checks the state; on an invalid state it
    redirects to the login page without signing the user in."""
    with app.test_request_context("/oauth-authorized/google"):
        security_manager.on_user_login(user)
        response = redirect("/login/")

        assert second_factor._hold_login(response) is response
        assert second_factor.PENDING_KEY not in session
        assert second_factor.HOLD_KEY not in session
    assert factor.begun == []


def test_verified_sign_in_cannot_be_replayed(
    client: Any, user: User, factor: FakeFactor
) -> None:
    """Item 6: the attempts a verified sign-in did not use are void."""
    _form_login(client)
    pending = _session(client)[second_factor.PENDING_KEY]
    assert (
        client.post(VERIFY_URL, json={"factor": "fake", "code": CODE}).status_code
        == 200
    )

    with client.session_transaction() as sess:
        sess.clear()
        sess[second_factor.PENDING_KEY] = pending
    g.pop("_login_user", None)
    response = client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})

    assert response.status_code == 401
    assert response.json["start_over"] is True
    assert "_user_id" not in _session(client)


@pytest.mark.parametrize(
    "value, location",
    [("verify", "/login/second-factor/"), ("bogus", "/login/"), (None, "/login/")],
)
def test_requirement_values_are_coerced(
    client: Any, user: User, factor: FakeFactor, value: Any, location: str
) -> None:
    """Item 7: a plain ``"verify"`` holds, anything unknown refuses."""
    factor.requirement_value = value

    response = _form_login(client)

    assert response.headers["Location"].endswith(location)
    assert "_user_id" not in _session(client)


def test_verify_keeps_sso_keys_and_regenerates_the_session(
    app: Flask,
    client: Any,
    user: User,
    factor: FakeFactor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Item 8: SAML and OAuth logout state survives the verify, and the
    signed-in session gets a new id (Flask-Session skips an empty one)."""
    regenerate = MagicMock(side_effect=lambda sess: "_user_id" in sess)
    monkeypatch.setattr(app.session_interface, "regenerate", regenerate, raising=False)
    _form_login(client)
    with client.session_transaction() as sess:
        sess["saml_name_id"] = "name-id"
        sess["oauth_provider"] = "google"
        sess["unrelated"] = "dropped"

    assert (
        client.post(VERIFY_URL, json={"factor": "fake", "code": CODE}).status_code
        == 200
    )

    stored = _session(client)
    assert stored["saml_name_id"] == "name-id"
    assert stored["oauth_provider"] == "google"
    assert "unrelated" not in stored
    regenerate.assert_called_once()
    assert "_user_id" in regenerate.call_args.args[0]


def test_held_sign_in_is_logged_in_at_verify(
    client: Any,
    user: User,
    factor: FakeFactor,
    audit: list[tuple[str, dict[str, Any]]],
) -> None:
    """Item 9: ``UserLoggedIn`` waits for the second factor."""
    _form_login(client)
    actions = [action for action, _ in audit]
    assert "UserPrimaryAuthSucceeded" in actions
    assert "UserLoggedIn" not in actions

    client.post(VERIFY_URL, json={"factor": "fake", "code": CODE})

    assert [action for action, _ in audit][-2:] == [
        "UserSecondFactorVerified",
        "UserLoggedIn",
    ]


def test_sign_in_without_a_factor_is_logged_in_once(
    client: Any, user: User, audit: list[tuple[str, dict[str, Any]]]
) -> None:
    _form_login(client)

    assert [action for action, _ in audit] == ["UserLoggedIn"]


def test_daily_failure_ceiling_outlasts_the_short_window(
    client: Any, user: User, factor: FakeFactor, clock: Clock
) -> None:
    """Slow guessing that stays under the 15-minute limit still stops at the
    daily one."""
    clock.now = (clock.now // 86400 + 1) * 86400 + 1
    windows = second_factor.MAX_USER_DAILY_FAILURES // second_factor.MAX_USER_FAILURES
    for _ in range(windows):
        for _ in range(2):
            _form_login(client)
            for _ in range(5):
                client.post(VERIFY_URL, json={"factor": "fake", "code": "000000"})
        clock.advance(900)

    assert _form_login(client).headers["Location"].endswith("/login/")

    clock.advance(86400)
    assert _form_login(client).headers["Location"].endswith("/login/second-factor/")


def test_resend_refused_after_verify_or_lock(
    client: Any, user: User, factor: FakeFactor, clock: Clock
) -> None:
    """A cookie replayed after verify, or a locked user, gets no new code."""
    _form_login(client)
    pending = _session(client)[second_factor.PENDING_KEY]
    assert (
        client.post(VERIFY_URL, json={"factor": "fake", "code": CODE}).status_code
        == 200
    )
    sent = len(factor.begun)
    clock.advance(60)
    with client.session_transaction() as sess:
        sess.clear()
        sess[second_factor.PENDING_KEY] = pending
    g.pop("_login_user", None)
    response = client.post(RESEND_URL)
    assert response.status_code == 401
    assert len(factor.begun) == sent

    # A locked user gets no new code from a pending sign-in either.
    _form_login(client)
    pending = _session(client)[second_factor.PENDING_KEY]
    for _ in range(second_factor.MAX_USER_FAILURES):
        assert second_factor.claim_failure(user.id) is not None
    clock.advance(60)
    sent = len(factor.begun)
    with client.session_transaction() as sess:
        sess[second_factor.PENDING_KEY] = pending
    response = client.post(RESEND_URL)
    assert response.status_code == 401
    assert len(factor.begun) == sent


def test_check_failure_limit_shares_the_sign_in_lock(
    app: Flask,
    user: User,
    clock: Clock,
    audit: list[tuple[str, dict[str, Any]]],
) -> None:
    from superset_core.authentication import limits

    from superset.core.api.core_api_injection import (
        inject_second_factor_implementations,
    )

    inject_second_factor_implementations()
    check_failure_limit = limits.check_failure_limit
    assert check_failure_limit is second_factor.check_failure_limit

    # A valid code gives its failure back.
    for _ in range(second_factor.MAX_USER_FAILURES):
        assert check_failure_limit(user.id, lambda: True) is True
    assert not second_factor.is_locked(user.id)

    assert audit == []

    # A check that raises stays counted, and so does a truthy non-True result.
    def broken() -> bool:
        raise RuntimeError("provider error")

    def truthy() -> Any:
        return 1

    with pytest.raises(RuntimeError):
        check_failure_limit(user.id, broken)
    assert check_failure_limit(user.id, truthy) is False

    # What a failed check staged is rolled back.
    def stages_a_write() -> bool:
        user.first_name = "Changed"
        return False

    assert check_failure_limit(user.id, stages_a_write) is False
    assert user.first_name == "Second"

    for _ in range(second_factor.MAX_USER_FAILURES - 4):
        assert check_failure_limit(user.id, lambda: False) is False
    failed = ("UserSecondFactorFailed", {"username": user.username, "user_id": user.id})
    assert audit == [failed] * (second_factor.MAX_USER_FAILURES - 1)
    assert not second_factor.is_locked(user.id)
    assert check_failure_limit(user.id, lambda: False) is False
    assert second_factor.is_locked(user.id)
    assert audit[-2:] == [failed, ("UserSecondFactorLocked", failed[1])]

    # Locked: the check is not called, and sign-in is refused too.
    called: list[bool] = []

    def valid() -> bool:
        called.append(True)
        return True

    assert check_failure_limit(user.id, valid) is None
    assert called == []
    assert second_factor.claim_failure(user.id) is None


def test_claim_once_is_single_use_per_user_key_and_extension(
    app: Flask, user: User, clock: Clock
) -> None:
    from types import SimpleNamespace

    from superset_core.authentication import limits

    from superset.core.api.core_api_injection import (
        inject_second_factor_implementations,
    )
    from superset.extensions.context import use_context

    inject_second_factor_implementations()
    claim_once = limits.claim_once
    assert claim_once is second_factor.claim_once

    def extension(name: str) -> Any:
        return SimpleNamespace(extension=SimpleNamespace(id=f"acme.{name}"))

    with use_context(extension("totp")):
        assert claim_once(user.id, "step:1", 90) is True
        assert claim_once(user.id, "step:1", 90) is False
        assert claim_once(user.id, "step:2", 90) is True
        assert claim_once(user.id + 1, "step:1", 90) is True
    # Another extension, and the host, have keys of their own.
    with use_context(extension("other")):
        assert claim_once(user.id, "step:1", 90) is True
    assert claim_once(user.id, "step:1", 90) is True
    assert claim_once(user.id, "step:1", 90) is False

    # The claim holds for the TTL it was given.
    newest = (
        db.session.query(KeyValueEntry)
        .filter(KeyValueEntry.resource == KeyValueResource.SECOND_FACTOR_THROTTLE.value)
        .order_by(KeyValueEntry.id.desc())
        .first()
    )
    assert newest is not None
    assert newest.expires_on.timestamp() == pytest.approx(clock.now + 90)

    with pytest.raises(ValueError, match="ttl_seconds"):
        claim_once(user.id, "step:3", 0)
