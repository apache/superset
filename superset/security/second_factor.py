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
enforced role without a usable provider. A ``before_request`` backstop signs
out any session that is both pending and signed in.

Known phase-1 limit: a user whose role is enforced but who is not enrolled yet
(``ENROLL``) is refused, and an administrator has to enroll them.

With no provider registered and no enforced role every hook returns before
touching the session, so sign-in behaves exactly as without this module.
"""

from __future__ import annotations

import logging
import time
from contextlib import contextmanager, nullcontext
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
from flask_babel import gettext as __
from flask_login import logout_user
from sqlalchemy.exc import IntegrityError
from superset_core.authentication.types import FactorRequirement, SecondFactor
from werkzeug.wrappers import Response as WerkzeugResponse

from superset.extensions.context import get_current_extension_context, use_context
from superset.key_value.types import JsonKeyValueCodec, KeyValueResource
from superset.utils.core import override_user

logger = logging.getLogger(__name__)

PENDING_KEY = "_sf_pending"
PENDING_TTL_SECONDS = 300
MAX_ATTEMPTS = 5
CHALLENGE_ENDPOINT = "SecondFactorView.challenge"
JWT_LOGIN_ENDPOINT = "SecurityApi.login"

_ATTEMPTS = KeyValueResource.SECOND_FACTOR_ATTEMPT
_CODEC = JsonKeyValueCodec()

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


def on_primary_login(user: Any) -> None:
    """Decide whether this sign-in needs a second factor.

    Called from ``on_user_login``. Records the verdict on ``g`` for the
    ``after_request`` hook, which enforces it.
    """
    if not is_enabled():
        return
    # A new primary sign-in supersedes an abandoned challenge; left in place,
    # it would make the backstop sign out a login that is not held.
    session.pop(PENDING_KEY, None)
    required_roles = set(
        current_app.config.get("AUTH_SECOND_FACTOR_REQUIRED_ROLES") or ()
    )
    enforced = any(role.name in required_roles for role in user.roles)
    factors: list[str] = []
    needs_enrollment = False
    try:
        for key in registry:
            with provider_call(key, user) as provider:
                requirement = provider.requirement(user.id)
            if requirement is FactorRequirement.VERIFY:
                factors.append(key)
            elif requirement is FactorRequirement.ENROLL:
                needs_enrollment = True
        if factors:
            with provider_call(factors[0], user) as provider:
                provider.begin(user.id)
    except Exception:  # pylint: disable=broad-except
        logger.exception("A second factor provider failed; refusing the sign-in")
        g._second_factor_refused = __(  # pylint: disable=protected-access
            "Sign-in is unavailable right now. Try again later or contact an "
            "administrator."
        )
        return

    if factors:
        g._second_factor_pending = {"uid": user.id, "factors": factors}  # pylint: disable=protected-access
    elif enforced:
        logger.warning(
            "Refusing sign-in of user %s: their role requires a second factor",
            user.id,
        )
        g._second_factor_refused = (  # pylint: disable=protected-access
            __(
                "Your role requires a second sign-in factor and you are not "
                "enrolled. Ask an administrator to enroll you."
            )
            if needs_enrollment
            else __(
                "Your role requires a second sign-in factor, but none is "
                "available. Contact an administrator."
            )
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


def claim_attempt(pending: PendingLogin) -> Optional[int]:
    """Count one verify attempt against the pending login's nonce.

    Each attempt claims one of ``MAX_ATTEMPTS`` slots in the key-value store,
    whose unique key makes the count hold under concurrency and against a
    replayed session cookie. Returns the slot number, or ``None`` once all are
    used.
    """
    # pylint: disable=import-outside-toplevel
    from datetime import datetime

    from superset.daos.key_value import KeyValueDAO
    from superset.extensions import db

    KeyValueDAO.delete_expired_entries(_ATTEMPTS)
    namespace = UUID(pending["nonce"])
    for slot in range(MAX_ATTEMPTS):
        try:
            with db.session.begin_nested():
                KeyValueDAO.create_entry(
                    resource=_ATTEMPTS,
                    value={},
                    codec=_CODEC,
                    key=uuid5(namespace, str(slot)),
                    expires_on=datetime.fromtimestamp(pending["exp"]),
                )
            db.session.commit()  # pylint: disable=consider-using-transaction
            return slot
        except IntegrityError:
            continue
    db.session.commit()  # pylint: disable=consider-using-transaction
    return None


def _login_url() -> str:
    from superset.extensions import (
        appbuilder,  # pylint: disable=import-outside-toplevel
    )

    return appbuilder.get_url_for_login


def _hold_login(response: Response) -> WerkzeugResponse:
    """Enforce the verdict ``on_primary_login`` left on ``g``."""
    pending = g.pop("_second_factor_pending", None)
    refused = g.pop("_second_factor_refused", None)
    if pending is None and refused is None:
        return response

    # pylint: disable=import-outside-toplevel
    from superset.security.session_invalidation import SESSION_LOGIN_AT_KEY

    logout_user()
    session.pop(SESSION_LOGIN_AT_KEY, None)
    is_jwt_login = request.endpoint == JWT_LOGIN_ENDPOINT

    if refused is not None:
        session.pop(PENDING_KEY, None)
        if is_jwt_login:
            return _json_response(401, message=refused)
        if current_app.config.get("AUTH_TYPE") == AUTH_REMOTE_USER:
            # Redirecting to the login view would sign the user in again from
            # the proxy header and loop.
            return Response(refused, 403)
        flash(refused, "danger")
        return redirect(_login_url())

    session[PENDING_KEY] = PendingLogin(
        uid=pending["uid"],
        factors=pending["factors"],
        nonce=str(uuid4()),
        exp=time.time() + PENDING_TTL_SECONDS,
        # Already validated by the login view; validated again on verify.
        next=response.location if response.status_code in (301, 302, 303) else None,
    )
    if is_jwt_login:
        return _json_response(
            401,
            message=__("A second sign-in factor is required."),
            second_factor_required=True,
        )
    return redirect(url_for(CHALLENGE_ENDPOINT))


def _refuse_mixed_session() -> Optional[WerkzeugResponse]:
    """Sign out a session that is both pending and signed in."""
    if not is_enabled() or get_pending() is None or "_user_id" not in session:
        return None
    logger.warning("Signing out a session that is still pending a second factor")
    logout_user()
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
