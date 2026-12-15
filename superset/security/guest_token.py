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
import hashlib
import logging
import re
from typing import Any, Optional, TypedDict, Union

from flask import current_app
from flask_appbuilder.security.sqla.models import Group, Role
from flask_login import AnonymousUserMixin

from superset.utils.backports import StrEnum

logger = logging.getLogger(__name__)


def incr_security_metric(action: str) -> None:
    """Increment the ``security.<action>`` metric, never raising."""
    # Deferred: superset.extensions imports the security manager, which imports
    # this module.
    from superset.extensions import (  # pylint: disable=import-outside-toplevel
        stats_logger_manager,
    )

    try:
        stats_logger_manager.instance.incr(f"security.{action}")
    except Exception:  # pylint: disable=broad-except
        logger.warning("Failed to emit audit metric: %s", action, exc_info=True)


def build_guest_token_audit_payload(
    issuer_user_id: Optional[int],
    source_ip: Optional[str],
    body: dict[str, Any],
    token: str,
    header_name: str = "X-GuestToken",
    header_budget_bytes: object = None,
) -> dict[str, Any]:
    """Build security-relevant metadata for a guest-token issuance event.

    Captures who issued the token, from where, what it grants, and a hash of
    the issued token (never the raw token) so a later investigation into a
    misissued or over-scoped token can be scoped from the audit log.
    """
    resources = body.get("resources") or []
    rls = body.get("rls") or []
    token_bytes = len(token.encode("utf-8"))
    # HTTP/1-style accounting: name + colon-space + value + CRLF.
    header_bytes = token_bytes + len(header_name.encode("utf-8")) + 4
    # Match JavaScript's positive safe-integer budget, without coercing settings.
    # Invalid deployment values must not turn successful issuance into an error.
    budget = (
        int(header_budget_bytes)
        if isinstance(header_budget_bytes, (int, float))
        and not isinstance(header_budget_bytes, bool)
        and 0 < header_budget_bytes <= 2**53 - 1
        and int(header_budget_bytes) == header_budget_bytes
        else None
    )
    return {
        "token_bytes": token_bytes,
        "header_bytes": header_bytes,
        "header_budget_bytes": budget,
        "header_budget_exceeded": budget is not None and header_bytes > budget,
        "issuer_user_id": issuer_user_id,
        "source_ip": source_ip,
        "resources": [
            f"{resource.get('type')}:{resource.get('id')}" for resource in resources
        ],
        "datasets": body.get("datasets"),
        # RLS clauses can carry data values; record only the datasets in scope
        # and the rule count, not the clause text.
        "rls_datasets": [rule.get("dataset") for rule in rls],
        "rls_rule_count": len(rls),
        # Hash, not the raw token, so the log can be correlated without
        # becoming a credential store.
        "token_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
    }


# JWT claim that carries the revocation version a token was minted with.
GUEST_TOKEN_REVOCATION_CLAIM = "rev"  # noqa: S105

# Tokens minted before the revocation feature existed carry no version claim.
# They are treated as version 0, which is only rejected once an admin has
# explicitly bumped the expected version above 0.
DEFAULT_GUEST_TOKEN_REVOCATION_VERSION = 0


class GuestTokenRevocationVersionError(Exception):
    """Raised when the stored guest-token revocation version cannot be used."""


def _parse_guest_token_revocation_version(value: Any) -> int:
    """
    Convert a stored revocation version to an int.

    A missing entry (``None``) means revocation has never been triggered, so the
    default version is returned.

    :raises GuestTokenRevocationVersionError: if the value is not an integer
    """
    if value is None:
        return DEFAULT_GUEST_TOKEN_REVOCATION_VERSION
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as ex:
        raise GuestTokenRevocationVersionError(
            f"Invalid guest token revocation version stored: {value!r}"
        ) from ex


def get_current_guest_token_revocation_version() -> int:
    """
    Return the minimum guest-token revocation version accepted at validation time.

    The value is stored in the metadata database via the ``key_value`` store so it
    can be bumped at runtime (e.g. via the ``revoke-guest-tokens`` CLI command)
    without a code deploy. A missing entry means revocation has never been
    triggered, so the default version is returned.
    """
    # pylint: disable=import-outside-toplevel
    from superset.key_value.shared_entries import get_shared_value
    from superset.key_value.types import SharedKey

    try:
        value = get_shared_value(SharedKey.GUEST_TOKEN_REVOCATION_VERSION)
    except Exception:  # pylint: disable=broad-except
        # Never let a metadata-store hiccup hard-fail token validation; fall back
        # to the default version (fail-open to the pre-feature behaviour).
        logger.warning("Could not read guest token revocation version", exc_info=True)
        return DEFAULT_GUEST_TOKEN_REVOCATION_VERSION
    try:
        return _parse_guest_token_revocation_version(value)
    except GuestTokenRevocationVersionError:
        logger.warning("Invalid guest token revocation version stored: %r", value)
        return DEFAULT_GUEST_TOKEN_REVOCATION_VERSION


def bump_guest_token_revocation_version() -> int:
    """
    Increment and persist the guest-token revocation version, revoking every
    outstanding guest token minted with a lower version.

    Unlike :func:`get_current_guest_token_revocation_version`, a read error
    raises instead of falling back to the default, so a failed read never
    restarts the version from the default. A stored value that reads fine but
    is not an integer is treated as the default, as validation does, and
    logged. The read, increment and write run in one transaction holding a row
    lock (see :func:`superset.key_value.shared_entries.update_shared_value`),
    so on backends with row locks concurrent bumps each increment the value
    written by the previous one.

    :return: the new revocation version
    :raises GuestTokenRevocationVersionError: if the stored version cannot be
        read or updated; the transaction is rolled back
    """
    # pylint: disable=import-outside-toplevel
    from superset.key_value.shared_entries import update_shared_value
    from superset.key_value.types import SharedKey

    def increment(value: Any) -> int:
        try:
            current = _parse_guest_token_revocation_version(value)
        except GuestTokenRevocationVersionError:
            # Minting and validation already treat this value as the default.
            logger.warning(
                "Invalid guest token revocation version stored: %r; "
                "bumping from the default",
                value,
            )
            current = DEFAULT_GUEST_TOKEN_REVOCATION_VERSION
        return current + 1

    try:
        new_version = update_shared_value(
            SharedKey.GUEST_TOKEN_REVOCATION_VERSION, increment
        )
    except GuestTokenRevocationVersionError:
        raise
    except Exception as ex:
        logger.warning("Could not update guest token revocation version", exc_info=True)
        cause = ex.__cause__ or ex
        raise GuestTokenRevocationVersionError(
            f"Could not update the guest token revocation version: {cause!r}"
        ) from ex
    logger.info("Bumped guest token revocation version to %d", new_version)
    return new_version


class GuestTokenUser(TypedDict, total=False):
    username: str
    first_name: str
    last_name: str
    attributes: Optional[dict[str, Any]]


# Upper bound for the identity strings carried in a guest token's ``user``
# claim, a generous bound for a display identity.
GUEST_TOKEN_IDENTITY_MAX_LENGTH = 255
GUEST_TOKEN_IDENTITY_FIELDS = ("username", "first_name", "last_name")
# C0/C1 control characters plus the Unicode line/paragraph separators, i.e.
# everything ``str.splitlines()`` treats as a line break.
_INVALID_IDENTITY_CHARS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


class GuestTokenIdentityError(ValueError):
    """Raised when a guest token's ``user`` claim carries an invalid identity."""


class GuestTokenIdentityShapeError(GuestTokenIdentityError):
    """The ``user`` claim is not an object at all; never warn-only."""


def validate_guest_token_identity(user: Optional[GuestTokenUser]) -> None:
    """Validate the identity strings carried in a guest token's ``user`` claim.

    ``username``/``first_name``/``last_name`` are supplied by the host
    application that mints the token and later surface in log lines, cache
    keys, and request context. Constrain them to bounded, single-line strings
    where they enter the system, consistent with how other request-supplied
    strings are validated: a display identity has no reason to carry control
    characters or line separators (e.g. an embedded newline) or an unbounded
    value.

    ``attributes`` is not covered: it is free-form, host-defined data whose
    values are not display strings.

    A missing ``user`` claim is not rejected here; that check belongs to the
    point where the token is consumed.

    :param user: the ``user`` claim from a guest token
    :raises GuestTokenIdentityError: if a provided identity field is not a
        valid string
    """
    if user is None:
        return
    if not isinstance(user, dict):
        raise GuestTokenIdentityShapeError("Guest token user must be an object")
    for field in GUEST_TOKEN_IDENTITY_FIELDS:
        value = user.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            raise GuestTokenIdentityError(f"Guest token {field} must be a string")
        if len(value) > GUEST_TOKEN_IDENTITY_MAX_LENGTH:
            raise GuestTokenIdentityError(
                f"Guest token {field} exceeds the maximum length"
            )
        if _INVALID_IDENTITY_CHARS_RE.search(value):
            raise GuestTokenIdentityError(
                f"Guest token {field} contains invalid characters"
            )


def enforce_guest_token_identity(
    user: Optional[GuestTokenUser],
    resources: Optional["GuestTokenResources"] = None,
) -> None:
    """Validate a guest token identity, honoring the warn-first rollout flag.

    While ``GUEST_TOKEN_IDENTITY_ENFORCE`` is False an invalid identity is logged,
    counted (``security.GuestTokenIdentityViolation``) and allowed through; once it
    is True the underlying ``GuestTokenIdentityError`` propagates and the caller
    rejects the token. A ``user`` claim that is not an object is always rejected,
    since nothing downstream can build a guest user from it. Mint and consume
    paths call this rather than ``validate_guest_token_identity`` directly.

    :param user: the ``user`` claim from a guest token
    :param resources: the token's ``resources`` claim, logged to attribute the
        violation to the embedded resource it was minted for
    """
    try:
        validate_guest_token_identity(user)
    except GuestTokenIdentityShapeError:
        raise
    except GuestTokenIdentityError as exc:
        if current_app.config["GUEST_TOKEN_IDENTITY_ENFORCE"]:
            raise
        incr_security_metric("GuestTokenIdentityViolation")
        # ``resources`` is an unvalidated claim on the consume path.
        resource_ids = (
            [r.get("id") for r in resources if isinstance(r, dict)]
            if isinstance(resources, list)
            else []
        )
        logger.warning(
            "Guest token identity violation (warn-only): %s; resources=%s",
            exc,
            resource_ids,
        )


class GuestTokenResourceType(StrEnum):
    DASHBOARD = "dashboard"


class GuestTokenResource(TypedDict):
    type: GuestTokenResourceType
    id: Union[str, int]


GuestTokenResources = list[GuestTokenResource]


class GuestTokenRlsRule(TypedDict):
    dataset: Optional[str]
    clause: str


class _GuestTokenRequired(TypedDict):
    """Required JWT claims for a guest token payload."""

    iat: float
    exp: float
    user: GuestTokenUser
    resources: GuestTokenResources
    rls_rules: list[GuestTokenRlsRule]


class GuestToken(_GuestTokenRequired, total=False):
    """JWT claims for an embedded guest token.

    ``datasets`` is an optional allowlist of dataset IDs the guest may access.
    When absent the guest can access all datasets linked to the embedded dashboard,
    preserving existing behaviour.  When present only the listed IDs are permitted.
    """

    datasets: list[int]
    # Revocation version the token was minted with. Absent on tokens minted
    # before the revocation feature was introduced.
    rev: int


class GuestUser(AnonymousUserMixin):
    """
    Used as the "anonymous" user in case of guest authentication (embedded)
    """

    is_guest_user = True
    # FAB 5.0 renamed active to is_active, keeping both for backwards compatibility
    active = is_active = True

    @property
    def is_authenticated(self) -> bool:
        """
        This is set to true because guest users should be considered authenticated,
        at least in most places. The treatment of this flag is kind of inconsistent.
        """
        return True

    @property
    def is_anonymous(self) -> bool:
        """
        This is set to false because lots of code assumes that
        if user.is_anonymous, then role = Public
        But guest users need to have their own role independent of Public.
        """
        return False

    def __init__(self, token: GuestToken, roles: list[Role]):
        user = token["user"]
        self.guest_token = token
        self.username = user.get("username", "guest_user")
        self.first_name = user.get("first_name", "Guest")
        self.last_name = user.get("last_name", "User")
        self.roles = roles
        self.groups: list[Group] = []  # Guest users don't belong to any groups
        self.resources = token["resources"]
        self.rls = token.get("rls_rules", [])
