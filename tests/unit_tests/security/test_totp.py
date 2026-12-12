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
"""The built-in TOTP second factor: the math, enrollment, sign-in and API."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from flask import g
from flask_appbuilder.security.sqla.models import User
from sqlalchemy import text
from superset_core.authentication import FactorRequirement
from werkzeug.security import generate_password_hash

from superset import db, security_manager
from superset.extensions import csrf
from superset.key_value.models import KeyValueEntry
from superset.key_value.types import KeyValueResource
from superset.models.core import Log
from superset.models.user_totp import UserTotp
from superset.security import second_factor, totp
from superset.security.manager import SupersetSecurityManager
from superset.utils.encrypt import SecretsMigrator

TOTP_ON = pytest.mark.parametrize(
    "app", [{"AUTH_SECOND_FACTOR_TOTP": True}], indirect=True
)

PASSWORD = "Totp-Factor-Passw0rd!"  # noqa: S105
API = "/api/v1/security/totp"
RFC_KEY = b"12345678901234567890"


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(totp, "time", fake)
    return fake


@pytest.fixture(autouse=True)
def _registry() -> Iterator[None]:
    """Only the TOTP factor, registered as the app does when the flag is on."""
    second_factor.registry.clear()
    totp.register_totp_factor()
    yield
    second_factor.registry.clear()


def _grant(role_name: str, *permissions: str) -> Any:
    """Grant ``permissions`` on the TOTP API to a role, creating either."""
    role = security_manager.add_role(role_name)
    for permission in permissions:
        security_manager.add_permission_role(
            role, security_manager.add_permission_view_menu(permission, "TOTP")
        )
    db.session.commit()
    return role


def _make_user(username: str, role_name: str = "Admin") -> User:
    role = db.session.query(security_manager.role_model).filter_by(name=role_name).one()
    user = User(
        first_name="Totp",
        last_name="Factor",
        username=username,
        email=f"{username}@example.org",
        active=True,
        roles=[role],
        password=generate_password_hash(PASSWORD),
    )
    db.session.add(user)
    db.session.commit()
    return user


def _cleanup(user_ids: list[int]) -> None:
    db.session.rollback()
    db.session.query(UserTotp).filter(UserTotp.user_id.in_(user_ids)).delete(
        synchronize_session=False
    )
    db.session.query(Log).filter(Log.user_id.in_(user_ids)).delete(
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
    for user_id in user_ids:
        db.session.delete(db.session.get(User, user_id))
    db.session.commit()


@pytest.fixture
def user() -> Iterator[User]:
    _grant("Admin", "can_read", "can_write", "can_reset_totp")
    created = _make_user("totp_user")
    yield created
    _cleanup([created.id])


@pytest.fixture
def client(app: Any) -> Iterator[Any]:
    with app.test_client() as test_client:
        yield test_client
    g.pop("_login_user", None)


def _code(secret: str, step: int) -> str:
    return totp.hotp(base64.b32decode(secret), step)


def _step(clock: Clock) -> int:
    return int(clock.now // totp.STEP_SECONDS)


def _enroll(user_id: int, clock: Clock) -> tuple[str, list[str]]:
    secret = totp.start(user_id, "totp_user")["secret"]
    codes = totp.confirm(user_id, _code(secret, _step(clock)))
    assert codes is not None
    clock.now += totp.STEP_SECONDS
    return secret, codes


def _login(client: Any, username: str = "totp_user") -> Any:
    return client.post("/login/", data={"username": username, "password": PASSWORD})


def test_hotp_matches_rfc4226_vectors() -> None:
    expected = [
        "755224",
        "287082",
        "359152",
        "969429",
        "338314",
        "254676",
        "287922",
        "162583",
        "399871",
        "520489",
    ]
    assert [totp.hotp(RFC_KEY, counter) for counter in range(10)] == expected


@pytest.mark.parametrize(
    "unix_time,expected",
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_totp_matches_rfc6238_sha1_vectors(unix_time: int, expected: str) -> None:
    assert totp.hotp(RFC_KEY, unix_time // totp.STEP_SECONDS, digits=8) == expected


def test_window_is_one_step_either_side(clock: Clock) -> None:
    secret = base64.b32encode(RFC_KEY).decode()
    now = _step(clock)
    for offset in (-1, 0, 1):
        assert totp.match_step(secret, _code(secret, now + offset)) == now + offset
    for offset in (-2, 2):
        assert totp.match_step(secret, _code(secret, now + offset)) is None
    assert totp.match_step(secret, "12345") is None
    assert totp.match_step(secret, "１２３４５６") is None


def test_enrollment_flow(user: User, clock: Clock) -> None:
    factor = totp.TotpFactor()
    assert factor.requirement(user.id) is FactorRequirement.ENROLL
    assert totp.status(user.id) == {"enrolled": False}

    started = totp.start(user.id, "totp_user")
    assert started["otpauth_uri"].startswith("otpauth://totp/Superset:totp_user?")
    assert f"secret={started['secret']}" in started["otpauth_uri"]
    # Still pending: a wrong code does not enroll.
    assert totp.confirm(user.id, "000000") is None
    assert factor.requirement(user.id) is FactorRequirement.ENROLL

    codes = totp.confirm(user.id, _code(started["secret"], _step(clock)))
    assert codes is not None
    assert len(codes) == totp.RECOVERY_CODE_COUNT
    assert factor.requirement(user.id) is FactorRequirement.VERIFY
    assert totp.status(user.id) == {"enrolled": True, "recovery_codes_left": 10}
    record = db.session.query(UserTotp).filter_by(user_id=user.id).one()
    assert record.pending_secret is None
    assert all(code.replace("-", "") not in record.recovery_codes for code in codes)

    # An enrolled user cannot replace the secret without a code.
    with pytest.raises(totp.AlreadyEnrolledError):
        totp.start(user.id, "totp_user")
    with pytest.raises(totp.AlreadyEnrolledError):
        totp.confirm(user.id, _code(started["secret"], _step(clock)))


def test_confirm_code_is_burned(user: User, clock: Clock) -> None:
    secret = totp.start(user.id, "totp_user")["secret"]
    code = _code(secret, _step(clock))
    assert totp.confirm(user.id, code) is not None
    assert totp.check_code(user.id, code) is False


def test_pending_secret_expires(user: User, clock: Clock) -> None:
    secret = totp.start(user.id, "totp_user")["secret"]
    db.session.query(UserTotp).filter_by(user_id=user.id).update(
        {"pending_expires_on": datetime.now() - timedelta(seconds=1)}
    )
    db.session.commit()
    assert totp.confirm(user.id, _code(secret, _step(clock))) is None
    assert totp.is_enrolled(user.id) is False


def test_codes_cannot_be_replayed(user: User, clock: Clock) -> None:
    secret, _ = _enroll(user.id, clock)
    now = _step(clock)
    assert totp.check_code(user.id, _code(secret, now)) is True
    assert totp.check_code(user.id, _code(secret, now)) is False
    # An older step in the window is refused once a newer one was used.
    assert totp.check_code(user.id, _code(secret, now - 1)) is False
    assert totp.check_code(user.id, _code(secret, now + 1)) is True
    clock.now += totp.STEP_SECONDS
    # Used ahead of time, the next step's code stays burned.
    assert totp.check_code(user.id, _code(secret, now + 1)) is False


def test_burn_is_a_compare_and_set(
    user: User, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A request that read the row before another one burned a code cannot
    accept the same code again."""
    secret, codes = _enroll(user.id, clock)
    stale = SimpleNamespace(
        id=db.session.query(UserTotp.id).filter_by(user_id=user.id).scalar(),
        secret=secret,
        recovery_codes=db.session.query(UserTotp.recovery_codes)
        .filter_by(user_id=user.id)
        .scalar(),
    )
    code = _code(secret, _step(clock))
    assert totp.check_code(user.id, code) is True
    assert totp.check_code(user.id, codes[0]) is True
    monkeypatch.setattr(totp, "_record", lambda user_id: stale)
    assert totp.check_code(user.id, code) is False
    assert totp.check_code(user.id, codes[0]) is False


def test_recovery_codes_are_single_use(user: User, clock: Clock) -> None:
    _, codes = _enroll(user.id, clock)
    assert totp.check_code(user.id, f"  {codes[0]} ") is True
    assert totp.check_code(user.id, codes[0]) is False
    assert totp.check_code(user.id, codes[1].replace("-", "")) is True
    assert totp.status(user.id)["recovery_codes_left"] == 8
    assert totp.check_code(user.id, "0000-0000-0000") is False
    assert totp.check_code(user.id, "not a code") is False


def test_unreadable_secret_fails_closed(user: User, clock: Clock) -> None:
    secret, _ = _enroll(user.id, clock)
    db.session.execute(
        text("UPDATE user_totp SET secret = 'unreadable' WHERE user_id = :id"),
        {"id": user.id},
    )
    db.session.commit()
    db.session.expire_all()

    # Still enrolled: the factor is not dropped.
    assert totp.TotpFactor().requirement(user.id) is FactorRequirement.VERIFY
    with pytest.raises(totp.AlreadyEnrolledError):
        totp.start(user.id, "totp_user")
    try:
        passed = totp.check_code(user.id, _code(secret, _step(clock)))
    except Exception:  # noqa: BLE001  # pylint: disable=broad-except
        passed = False
    assert passed is False
    db.session.rollback()


def test_secret_columns_are_rotated_by_re_encrypt_secrets() -> None:
    tables = SecretsMigrator("").discover_encrypted_fields()
    assert set(tables["user_totp"][1]) == {"secret", "pending_secret"}


def test_sign_in_asks_for_a_code(client: Any, user: User, clock: Clock) -> None:
    secret, _ = _enroll(user.id, clock)
    response = _login(client)
    assert response.status_code == 302
    assert response.location.endswith("/login/second-factor/")

    prompt = client.get("/api/v1/security/second_factor/prompt").json["result"]
    assert prompt["factor"] == "totp"
    assert prompt["code_length"] is None

    verify = "/api/v1/security/second_factor/verify"
    code = _code(secret, _step(clock))
    assert (
        client.post(verify, json={"factor": "totp", "code": "000000"}).status_code
        == 401
    )
    assert client.post(verify, json={"factor": "totp", "code": code}).status_code == 200


@TOTP_ON
def test_api_enrolls_and_disables(client: Any, user: User, clock: Clock) -> None:
    assert _login(client).status_code == 302
    assert client.get(f"{API}/status").json["result"] == {"enrolled": False}

    started = client.post(f"{API}/start")
    assert started.status_code == 200
    assert started.headers["Cache-Control"] == "no-store"
    secret = started.json["result"]["secret"]

    bad = client.post(f"{API}/confirm", json={"code": "000000"})
    assert bad.status_code == 400
    confirmed = client.post(
        f"{API}/confirm", json={"code": _code(secret, _step(clock))}
    )
    assert confirmed.status_code == 200
    assert confirmed.headers["Cache-Control"] == "no-store"
    assert len(confirmed.json["result"]["recovery_codes"]) == 10
    assert client.post(f"{API}/start").status_code == 400

    clock.now += totp.STEP_SECONDS
    wrong = client.post(f"{API}/disable", json={"code": "000000"})
    assert wrong.status_code == 400
    assert totp.is_enrolled(user.id)
    # The invalid code counts against the sign-in failure limit.
    assert (
        db.session.query(KeyValueEntry)
        .filter(KeyValueEntry.resource == KeyValueResource.SECOND_FACTOR_THROTTLE.value)
        .count()
        > 0
    )
    disabled = client.post(f"{API}/disable", json={"code": _code(secret, _step(clock))})
    assert disabled.status_code == 200
    assert not totp.is_enrolled(user.id)


@TOTP_ON
def test_disable_is_refused_when_locked(
    client: Any, user: User, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret, _ = _enroll(user.id, clock)
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
        sess["_fresh"] = True
    monkeypatch.setattr(second_factor, "claim_failure", lambda user_id: None)
    response = client.post(f"{API}/disable", json={"code": _code(secret, _step(clock))})
    assert response.status_code == 429
    assert totp.is_enrolled(user.id)


@TOTP_ON
def test_api_refuses_anonymous_users(client: Any) -> None:
    assert client.get(f"{API}/status").status_code == 401
    assert client.post(f"{API}/start").status_code == 401


@TOTP_ON
def test_api_refuses_bearer_tokens(client: Any, user: User) -> None:
    """A JWT or API key cannot enroll a device or spend the failure limit."""
    response = client.post(
        "/api/v1/security/login",
        json={"username": "totp_user", "password": PASSWORD, "provider": "db"},
    )
    token = response.json["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.post(f"{API}/start", headers=headers).status_code == 401
    assert (
        client.post(f"{API}/disable", json={"code": "000000"}, headers=headers)
    ).status_code == 401
    assert not db.session.query(UserTotp).filter_by(user_id=user.id).count()


@TOTP_ON
def test_admin_reset_needs_its_own_permission(
    client: Any, user: User, clock: Clock
) -> None:
    _enroll(user.id, clock)
    role = _grant("totp_self_service", "can_read", "can_write")
    member = _make_user("totp_member", "totp_self_service")
    try:
        assert _login(client, "totp_member").status_code == 302
        assert client.get(f"{API}/status").status_code == 200
        assert client.delete(f"{API}/users/{user.id}").status_code == 403
        assert totp.is_enrolled(user.id)
        client.get("/logout/")

        admin = _make_user("totp_admin")
        try:
            assert _login(client, "totp_admin").status_code == 302
            assert client.delete(f"{API}/users/{user.id}").status_code == 200
            assert not totp.is_enrolled(user.id)
            assert client.delete(f"{API}/users/999999").status_code == 404
        finally:
            _cleanup([admin.id])
    finally:
        _cleanup([member.id])
        db.session.delete(role)
        db.session.commit()


def test_reset_permission_is_admin_only() -> None:
    sm = SupersetSecurityManager.__new__(SupersetSecurityManager)

    def pvm(permission: str) -> SimpleNamespace:
        return SimpleNamespace(
            permission=SimpleNamespace(name=permission),
            view_menu=SimpleNamespace(name="TOTP"),
        )

    assert sm._is_admin_only(pvm("can_reset_totp"))
    assert not sm._is_gamma_pvm(pvm("can_reset_totp"))
    assert not sm._is_alpha_pvm(pvm("can_reset_totp"))
    assert sm._is_gamma_pvm(pvm("can_read"))
    assert sm._is_gamma_pvm(pvm("can_write"))


@pytest.mark.parametrize(
    "app",
    [{"AUTH_SECOND_FACTOR_TOTP": True, "WTF_CSRF_ENABLED": True}],
    indirect=True,
)
def test_api_checks_csrf(client: Any, user: User) -> None:
    assert "TotpRestApi" not in {
        blueprint.name for blueprint in csrf._exempt_blueprints
    }
    with client.session_transaction() as sess:
        sess["_user_id"] = str(user.id)
        sess["_fresh"] = True
    assert client.get(f"{API}/status").status_code == 200
    response = client.post(f"{API}/start", json={})
    assert response.status_code == 400
    assert "CSRF" in response.get_data(as_text=True)
    assert not db.session.query(UserTotp).filter_by(user_id=user.id).count()


def test_off_by_default_registers_nothing(client: Any) -> None:
    second_factor.registry.clear()
    assert client.get(f"{API}/status").status_code == 404
