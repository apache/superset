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
"""Second sign-in factor: provider registry and the pending login step.

Extensions register ``superset_core.authentication.SecondFactor`` providers.
Every primary sign-in path that reaches ``SecurityManager.on_user_login`` (the
FAB login views and the JWT ``/api/v1/security/login``) asks each provider what
it requires of the user. When one answers ``VERIFY``, or the user holds a role
listed in ``AUTH_SECOND_FACTOR_REQUIRED_ROLES``, the login is held:

- ``on_user_login`` records a verdict on ``flask.g``; it cannot stop FAB from
  calling ``login_user`` afterwards;
- an ``after_request`` hook then signs the user out again, stores a short-lived
  pending state in the session and sends the browser to the challenge page (or
  answers the JWT login with a 401 and no tokens);
- ``SecondFactorRestApi.verify`` signs the user in once a provider accepts a
  code.

Everything fails closed: a provider error refuses the sign-in, and so does an
enforced role without a usable provider or an unknown requirement value.
``on_primary_login`` also marks the session, and the ``after_request`` hook
clears the mark once the user is signed out again; a ``before_request``
backstop signs out any session that still has the mark, which only happens if
the hook failed midway.

The host counts, in the key-value store so the limits hold across processes,
without a cache and against a replayed session cookie: verify attempts per
pending sign-in, failed codes per user (enough of them lock the user's
sign-in for the rest of a 15-minute window), and codes sent per pending
sign-in and per user.

A user whose role is enforced but who is not enrolled yet (``ENROLL``) is
refused, and the message names the provider's ``enroll_page``. The host has no
enrollment-only session: extension pages load only for a signed-in user.
List a role only once its members have enrolled; for a later
member, an administrator lets them sign in once without the role enforced,
and they enroll themselves.

With no provider registered and no enforced role every hook returns before
touching the session, so sign-in behaves exactly as without this module.
"""

from __future__ import annotations

import logging
import re
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime
from typing import Any, Callable, Iterator, Optional, TypedDict
from uuid import UUID, uuid4, uuid5

from flask import (
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    request,
    Response,
    session,
    url_for,
)
from flask_appbuilder.security.manager import AUTH_REMOTE_USER
from flask_appbuilder.utils.base import get_safe_redirect
from flask_babel import gettext as __
from flask_login import login_user, logout_user
from sqlalchemy.exc import IntegrityError
from superset_core.authentication.types import FactorRequirement, SecondFactor
from werkzeug.urls import iri_to_uri
from werkzeug.wrappers import Response as WerkzeugResponse

from superset.daos.key_value import KeyValueDAO
from superset.extensions import db, security_manager
from superset.extensions.context import get_current_extension_context, use_context
from superset.key_value.models import KeyValueEntry
from superset.key_value.types import JsonKeyValueCodec, KeyValueResource
from superset.utils.core import override_user

logger = logging.getLogger(__name__)

PENDING_KEY = "_sf_pending"
# Set while a primary sign-in is being held; see ``_refuse_mixed_session``.
HOLD_KEY = "_sf_hold"
PENDING_TTL_SECONDS = 300
MAX_ATTEMPTS = 5
MAX_RESENDS = 3
RESEND_COOLDOWN_SECONDS = 30
# Per-user limits, per fixed window.
# ponytail: fixed windows, so up to twice a limit fits around a window edge;
# use a sliding window if that matters.
USER_WINDOW_SECONDS = 15 * 60
MAX_USER_FAILURES = 10
# A UTC-day window slows guessing that stays under the short one, keeping
# it well under the 100 consecutive failures NIST SP 800-63B allows per day.
# ponytail: per-day reset, not a lifetime count; add one that only a valid
# code resets if strict NIST compliance matters.
USER_DAY_SECONDS = 24 * 60 * 60
MAX_USER_DAILY_FAILURES = 30
MAX_USER_SENDS = 10
# Session keys that SAML and OAuth sign-in keep for the identity provider's
# logout; the verify step carries them over to the new session.
SSO_SESSION_PREFIXES = ("saml_", "oauth")
CHALLENGE_ENDPOINT = "SecondFactorView.challenge"
JWT_LOGIN_ENDPOINT = "SecurityApi.login"

_ATTEMPTS = KeyValueResource.SECOND_FACTOR_ATTEMPT
_THROTTLE = KeyValueResource.SECOND_FACTOR_THROTTLE
_CODEC = JsonKeyValueCodec()
_USER_NAMESPACE = UUID("0f6a4f3e-2c55-4d7e-9a0b-8f2d6c1e5b47")
# A backslash is a path separator to browsers (``/\\host`` is ``//host``), and
# browsers drop tabs and newlines anywhere in a URL.
_UNSAFE_REDIRECT = re.compile(r"[\\\x00-\x1f\x7f]")

# Registered providers by key, each with the extension context it was
# registered under (``None`` for host providers).
registry: dict[str, tuple[SecondFactor, Any]] = {}


class PendingLogin(TypedDict):
    uid: int
    factors: list[str]
    nonce: str
    exp: float
    next: Optional[str]


def second_factor_impl(
    id: str,  # noqa: A002  # pylint: disable=redefined-builtin
    name: str,
    description: str | None = None,
) -> Callable[[Any], Any]:
    """Host implementation of ``superset_core``'s ``@second_factor``."""

    def decorator(cls: Any) -> Any:
        key = id
        if context := get_current_extension_context():
            extension = context.extension
            key = f"extensions.{extension.publisher}.{extension.name}.{id}"
        existing = registry.get(key)
        if existing is not None and type(existing[0]).__qualname__ != cls.__qualname__:
            raise ValueError(f"Second factor {key!r} is already registered")
        cls.name = name
        cls.description = description
        registry[key] = (cls(), context)
        return cls

    return decorator


def is_enabled() -> bool:
    return bool(registry) or bool(
        current_app.config.get("AUTH_SECOND_FACTOR_REQUIRED_ROLES")
    )


@contextmanager
def provider_call(key: str, user: Any) -> Iterator[SecondFactor]:
    """Run provider code as ``user``, inside the provider's extension context."""
    provider, context = registry[key]
    with override_user(user), use_context(context) if context else nullcontext():
        yield provider


def on_primary_login(user: Any) -> bool:
    """Decide whether this sign-in needs a second factor.

    Called from ``on_user_login``. Records the verdict on ``g`` for the
    ``after_request`` hook, which enforces it, and returns whether the sign-in
    is held (pending a factor, or refused).
    """
    if not is_enabled():
        return False
    # A new primary sign-in supersedes an abandoned challenge or hold.
    session.pop(PENDING_KEY, None)
    session.pop(HOLD_KEY, None)
    refused, factors = _verdict(user)
    if refused is None and not factors:
        return False
    g._second_factor = {  # pylint: disable=protected-access
        "user": user,
        "factors": factors,
        "refused": refused,
    }
    session[HOLD_KEY] = True
    return True


def _verdict(user: Any) -> tuple[Optional[str], list[str]]:
    """The refusal message, if any, and the factors the user has to pass."""
    if is_locked(user.id):
        logger.warning("Refusing sign-in of user %s: too many invalid codes", user.id)
        return __("Too many invalid codes. Try again later."), []
    required_roles = set(
        current_app.config.get("AUTH_SECOND_FACTOR_REQUIRED_ROLES") or ()
    )
    enforced = any(
        role.name in required_roles for role in security_manager.get_user_roles(user)
    )
    factors: list[str] = []
    needs_enrollment = False
    enroll_page: Optional[str] = None
    try:
        for key in registry:
            with provider_call(key, user) as provider:
                # An unknown value raises, and so refuses the sign-in.
                requirement = FactorRequirement(provider.requirement(user.id))
                if requirement is FactorRequirement.ENROLL:
                    enroll_page = enroll_page or provider.enroll_page
            if requirement is FactorRequirement.VERIFY:
                factors.append(key)
            elif requirement is FactorRequirement.ENROLL:
                needs_enrollment = True
    except Exception:  # pylint: disable=broad-except
        logger.exception("A second factor provider failed; refusing the sign-in")
        return _unavailable(), []

    if factors or not enforced:
        return None, factors
    logger.warning(
        "Refusing sign-in of user %s: their role requires a second factor",
        user.id,
    )
    if needs_enrollment and enroll_page:
        return __(
            "Your role requires a second sign-in factor and you are not "
            "enrolled. Ask an administrator to let you sign in once without "
            "it, then enroll at %(page)s.",
            page=enroll_page,
        ), []
    if needs_enrollment:
        return __(
            "Your role requires a second sign-in factor and you are not "
            "enrolled. Ask an administrator to let you sign in once without "
            "it, then enroll."
        ), []
    return __(
        "Your role requires a second sign-in factor, but none is "
        "available. Contact an administrator."
    ), []


def _unavailable() -> str:
    return __(
        "Sign-in is unavailable right now. Try again later or contact an administrator."
    )


def get_pending() -> Optional[PendingLogin]:
    """Return the session's unexpired pending login, dropping an expired one."""
    pending = session.get(PENDING_KEY)
    if not pending:
        return None
    if pending.get("exp", 0) <= time.time():
        session.pop(PENDING_KEY, None)
        return None
    return pending


def _claim(
    resource: KeyValueResource,
    keys: list[UUID],
    expires_on: datetime,
    value: Optional[dict[str, Any]] = None,
) -> Optional[int]:
    """Insert the first of ``keys`` that is not taken yet.

    The key-value store's unique key makes every claim hold under concurrency
    and against a replayed session cookie. Returns the index of the claimed
    key, or ``None`` when all are taken.
    """
    KeyValueDAO.delete_expired_entries(resource)
    for index, key in enumerate(keys):
        try:
            with db.session.begin_nested():
                KeyValueDAO.create_entry(
                    resource=resource,
                    value=value or {},
                    codec=_CODEC,
                    key=key,
                    expires_on=expires_on,
                )
            db.session.commit()  # pylint: disable=consider-using-transaction
            return index
        except IntegrityError:
            continue
    db.session.commit()  # pylint: disable=consider-using-transaction
    return None


def _expiry(pending: PendingLogin) -> datetime:
    return datetime.fromtimestamp(pending["exp"])


def claim_attempt(pending: PendingLogin) -> Optional[int]:
    """Count one verify attempt against the pending login's nonce.

    Returns the attempt's slot number, or ``None`` once all ``MAX_ATTEMPTS``
    are used.
    """
    namespace = UUID(pending["nonce"])
    keys = [uuid5(namespace, str(slot)) for slot in range(MAX_ATTEMPTS)]
    return _claim(_ATTEMPTS, keys, _expiry(pending))


def _user_slots(
    kind: str, user_id: int, count: int, seconds: int = USER_WINDOW_SECONDS
) -> tuple[list[UUID], datetime]:
    """A user's ``count`` slots of one kind in the current window of
    ``seconds``, and the window's end."""
    window = int(time.time() // seconds)
    keys = [
        uuid5(_USER_NAMESPACE, f"{kind}:{seconds}:{user_id}:{window}:{slot}")
        for slot in range(count)
    ]
    return keys, datetime.fromtimestamp((window + 1) * seconds)


def _failure_limits(user_id: int) -> list[tuple[list[UUID], datetime]]:
    # Shortest window first: it fills first, so a locked user is usually
    # refused before any slot of the longer window is claimed.
    return [
        _user_slots("failure", user_id, MAX_USER_FAILURES),
        _user_slots("failure", user_id, MAX_USER_DAILY_FAILURES, USER_DAY_SECONDS),
    ]


def is_locked(user_id: int) -> bool:
    """Whether the user ran out of failed codes in any window."""
    for keys, _ in _failure_limits(user_id):
        taken = (
            db.session.query(KeyValueEntry)
            .filter(
                KeyValueEntry.resource == _THROTTLE.value,
                KeyValueEntry.uuid.in_(keys),
            )
            .count()
        )
        if taken >= len(keys):
            return True
    return False


def claim_failure(user_id: int) -> Optional[list[UUID]]:
    """Count a code check as failed until ``release`` says otherwise.

    Claimed before the provider checks the code, so parallel checks cannot
    overshoot the limits. Returns the claimed keys, or ``None`` when the user
    is locked.
    """
    claimed: list[UUID] = []
    for keys, expires_on in _failure_limits(user_id):
        index = _claim(_THROTTLE, keys, expires_on)
        if index is None:
            release(claimed)
            return None
        claimed.append(keys[index])
    return claimed


def release(keys: list[UUID]) -> None:
    """Give back ``claim_failure`` slots once the code was valid."""
    for key in keys:
        KeyValueDAO.delete_entry(_THROTTLE, key)
    db.session.commit()  # pylint: disable=consider-using-transaction


def check_failure_limit(user_id: int, check: Callable[[], bool]) -> Optional[bool]:
    """Host implementation of ``superset_core``'s ``check_failure_limit``."""
    # pylint: disable=import-outside-toplevel
    from superset.security.manager import _log_audit_event

    claimed = claim_failure(user_id)
    if claimed is None:
        return None
    passed = False
    try:
        # Only ``True`` passes; a check that raises stays counted.
        passed = check() is True
    finally:
        if passed:
            release(claimed)
        else:
            # Drop what a failed check staged; the claim is already committed.
            db.session.rollback()  # pylint: disable=consider-using-transaction
            user = security_manager.get_user_by_id(user_id)
            audit = {"username": getattr(user, "username", None), "user_id": user_id}
            _log_audit_event("UserSecondFactorFailed", audit)
            if is_locked(user_id):
                _log_audit_event("UserSecondFactorLocked", audit)
    return passed


def claim_once(user_id: int, key: str, ttl_seconds: int) -> bool:
    """Host implementation of ``superset_core``'s ``claim_once``."""
    if ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be positive")
    # Same scope as ``second_factor_impl`` gives a provider's key.
    context = get_current_extension_context()
    scope = f"extensions.{context.extension.id}" if context else ""
    name = repr(("once", scope, user_id, key))
    expires_on = datetime.fromtimestamp(time.time() + ttl_seconds)
    return _claim(_THROTTLE, [uuid5(_USER_NAMESPACE, name)], expires_on) is not None


def claim_send(user_id: int) -> bool:
    """Count one code sent to the user; ``False`` once the window's are used."""
    keys, expires_on = _user_slots("send", user_id, MAX_USER_SENDS)
    return _claim(_THROTTLE, keys, expires_on) is not None


def claim_resend(pending: PendingLogin) -> bool:
    """Count one resend: at most ``MAX_RESENDS`` per pending sign-in, each
    ``RESEND_COOLDOWN_SECONDS`` after the previous send, within the user's
    send limit."""
    namespace = UUID(pending["nonce"])
    last_sent = pending["exp"] - PENDING_TTL_SECONDS
    for slot in range(MAX_RESENDS):
        key = uuid5(namespace, f"resend:{slot}")
        sent = KeyValueDAO.get_value(_THROTTLE, key, _CODEC)
        if sent is None:
            break
        last_sent = sent["at"]
    else:
        return False
    now = time.time()
    if now < last_sent + RESEND_COOLDOWN_SECONDS:
        return False
    # Only this slot: a request that loses the race for it is refused rather
    # than moving on to the next one, which would skip the cooldown.
    claimed = _claim(_THROTTLE, [key], _expiry(pending), {"at": now})
    return claimed is not None and claim_send(pending["uid"])


def _done_key(pending: PendingLogin) -> UUID:
    return uuid5(UUID(pending["nonce"]), "done")


def is_done(pending: PendingLogin) -> bool:
    """Whether the pending sign-in was already verified."""
    return KeyValueDAO.get_entry(_THROTTLE, _done_key(pending)) is not None


def claim_done(pending: PendingLogin) -> bool:
    """Mark the pending sign-in verified; ``False`` if it already was."""
    return _claim(_THROTTLE, [_done_key(pending)], _expiry(pending)) is not None


def safe_redirect(url: Optional[str]) -> str:
    """FAB's ``get_safe_redirect``, also refusing what browsers read
    differently from it, as a URI."""
    if url and _UNSAFE_REDIRECT.search(url):
        url = None
    return iri_to_uri(get_safe_redirect(url or ""))


def sign_in(user: Any) -> bool:
    """Sign the verified user in on a fresh session, keeping what SAML and
    OAuth need to sign out at the identity provider."""
    # pylint: disable=import-outside-toplevel
    from superset.security.session_invalidation import stamp_login_time

    kept = {
        key: value
        for key, value in session.items()
        if key.startswith(SSO_SESSION_PREFIXES)
    }
    session.clear()
    session.update(kept)
    if not login_user(user):
        return False
    # After login_user: Flask-Session leaves an empty session's id as it is.
    if regenerate := getattr(current_app.session_interface, "regenerate", None):
        regenerate(session)
    stamp_login_time()
    return True


def _login_url() -> str:
    from superset.extensions import (
        appbuilder,  # pylint: disable=import-outside-toplevel
    )

    return appbuilder.get_url_for_login


def _hold_login(response: Response) -> WerkzeugResponse:
    """Enforce the verdict ``on_primary_login`` left on ``g``."""
    verdict = g.pop("_second_factor", None)
    if verdict is None:
        return response
    user = verdict["user"]
    is_jwt_login = request.endpoint == JWT_LOGIN_ENDPOINT
    signed_in = (
        response.status_code == 200
        if is_jwt_login
        else session.get("_user_id") == str(user.id)
    )
    if not signed_in:
        # The primary flow failed after ``on_user_login``, as FAB's OAuth
        # callback does on an invalid state: there is nothing to hold.
        session.pop(HOLD_KEY, None)
        return response

    # pylint: disable=import-outside-toplevel
    from superset.security.session_invalidation import SESSION_LOGIN_AT_KEY

    logout_user()
    session.pop(SESSION_LOGIN_AT_KEY, None)
    session.pop(HOLD_KEY, None)

    refused = verdict["refused"]
    factors = verdict["factors"]
    if refused is None:
        if not claim_send(user.id):
            refused = __("Too many codes were sent. Try again later.")
        else:
            try:
                with provider_call(factors[0], user) as provider:
                    provider.begin(user.id)
            except Exception:  # pylint: disable=broad-except
                logger.exception("A second factor provider failed to send a code")
                refused = _unavailable()

    if refused is not None:
        if is_jwt_login:
            return _json_response(401, message=refused)
        if current_app.config.get("AUTH_TYPE") == AUTH_REMOTE_USER:
            # Redirecting to the login view would sign the user in again from
            # the proxy header and loop.
            # Plain text: the message can carry a provider's enroll page.
            return Response(refused, 403, mimetype="text/plain")
        flash(refused, "danger")
        return redirect(_login_url())

    is_redirect = response.status_code in (301, 302, 303)
    session[PENDING_KEY] = PendingLogin(
        uid=user.id,
        factors=factors,
        nonce=str(uuid4()),
        exp=time.time() + PENDING_TTL_SECONDS,
        next=safe_redirect(response.location) if is_redirect else None,
    )
    if is_jwt_login:
        return _json_response(
            401,
            message=__("A second sign-in factor is required."),
            second_factor_required=True,
        )
    return redirect(url_for(CHALLENGE_ENDPOINT))


def _refuse_mixed_session() -> Optional[WerkzeugResponse]:
    """Sign out a session whose hold did not complete.

    ``_hold_login`` signs the user out and clears ``HOLD_KEY``; if it fails in
    between, Flask still saves the signed-in session with the error response.
    """
    if not is_enabled() or HOLD_KEY not in session or "_user_id" not in session:
        return None
    logger.warning("Signing out a session whose second-factor hold did not finish")
    logout_user()
    session.pop(HOLD_KEY, None)
    session.pop(PENDING_KEY, None)
    if request.path.startswith("/api/"):
        return _json_response(401, message=__("Sign in again."))
    return redirect(_login_url())


def _json_response(status: int, **body: Any) -> Response:
    response = jsonify(body)
    response.status_code = status
    return response


def register_second_factor_hooks(app: Any) -> None:
    """Register the hooks that hold a login until the second factor passes."""
    app.after_request(_hold_login)
    app.before_request(_refuse_mixed_session)
