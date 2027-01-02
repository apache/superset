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

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any, TYPE_CHECKING, TypeGuard, TypeVar

import backoff
import jwt
import requests
from flask import current_app as app, g, url_for
from marshmallow import EXCLUDE, fields, post_load, Schema, validate
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value
from werkzeug.routing import BuildError

from superset import db
from superset.distributed_lock import DistributedLock
from superset.exceptions import (
    AcquireDistributedLockFailedException,
    OAuth2Error,
    OAuth2ProviderUnreachableError,
    OAuth2TokenRefreshError,
)
from superset.superset_typing import OAuth2ClientConfig, OAuth2State
from superset.utils.metadata import has_sqlite_transaction, independent_metadata_engine

if TYPE_CHECKING:
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.models.core import Database, DatabaseUserOAuth2Tokens

JWT_EXPIRATION = timedelta(minutes=5)

logger = logging.getLogger(__name__)
T = TypeVar("T")
_oauth2_retry_active: ContextVar[bool] = ContextVar(
    "oauth2_retry_active", default=False
)
_oauth2_dance_deferred: ContextVar[bool] = ContextVar(
    "oauth2_dance_deferred", default=False
)
_oauth2_connection_tokens: ContextVar[dict[tuple[int, int], str | None] | None] = (
    ContextVar("oauth2_connection_tokens", default=None)
)

# PKCE code verifier length (RFC 7636 recommends 43-128 characters)
PKCE_CODE_VERIFIER_LENGTH = 64

OAUTH2_LOCK_BACKOFF_FACTOR = 0.1
OAUTH2_LOCK_BACKOFF_BASE = 2
OAUTH2_LOCK_BACKOFF_MAX_TRIES = 8


def _find_latest_token(
    session: Session,
    user_id: int,
    database_id: int,
    *,
    populate_existing: bool = False,
) -> DatabaseUserOAuth2Tokens | None:
    """
    Return the most recently issued OAuth2 token for a (user_id, database_id) pair.

    There's a unique index on (user_id, database_id), so under normal operation
    at most one row ever exists. However production has occasionally surfaced
    duplicate rows (e.g. from a race predating the unique index, or a DB where
    the enforcing migration hasn't run yet), which makes a plain ``one_or_none()``
    raise ``MultipleResultsFound`` and turn into an unhandled 500. Querying with
    an explicit order and ``.first()`` instead tolerates duplicates by
    deterministically picking the newest row (highest id), matching the
    "keep the highest id" convention used when de-duplicating this table in
    migration da0e3f0081bf.
    """
    # pylint: disable=import-outside-toplevel
    from superset.models.core import DatabaseUserOAuth2Tokens

    query = session.query(DatabaseUserOAuth2Tokens)
    if populate_existing:
        query = query.populate_existing()
    return (
        query.filter_by(user_id=user_id, database_id=database_id)
        .order_by(DatabaseUserOAuth2Tokens.id.desc())
        .limit(1)
        .first()
    )


def _retire_token(session: Session, token: DatabaseUserOAuth2Tokens) -> None:
    """
    Delete the observed token and any older duplicate rows for its pair.

    Deleting only the newest row would let ``_find_latest_token`` fall back to an
    older duplicate (stale credentials) on the next lookup. Rows with a higher id
    than the observed one were issued after it was read, so they are preserved.
    Runs in the caller's ``session`` so it commits/rolls back with the caller.
    """
    # pylint: disable=import-outside-toplevel
    from superset.models.core import DatabaseUserOAuth2Tokens

    session.query(DatabaseUserOAuth2Tokens).filter(
        DatabaseUserOAuth2Tokens.user_id == token.user_id,
        DatabaseUserOAuth2Tokens.database_id == token.database_id,
        DatabaseUserOAuth2Tokens.id <= token.id,
    ).delete(synchronize_session="fetch")


def generate_code_verifier() -> str:
    """
    Generate a PKCE code verifier (RFC 7636).

    The code verifier is a high-entropy cryptographic random string using
    unreserved characters [A-Z] / [a-z] / [0-9] / "-" / "." / "_" / "~",
    with a minimum length of 43 characters and a maximum length of 128.
    """
    # Generate random bytes and encode as URL-safe base64
    random_bytes = secrets.token_bytes(PKCE_CODE_VERIFIER_LENGTH)
    # Use URL-safe base64 encoding without padding
    code_verifier = base64.urlsafe_b64encode(random_bytes).rstrip(b"=").decode("ascii")
    return code_verifier


def generate_code_challenge(code_verifier: str) -> str:
    """
    Generate a PKCE code challenge from a code verifier (RFC 7636).

    Uses the S256 method: BASE64URL(SHA256(code_verifier))
    """
    # Compute SHA-256 hash of the code verifier
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    # Encode as URL-safe base64 without padding
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return code_challenge


@backoff.on_exception(
    backoff.expo,
    AcquireDistributedLockFailedException,
    factor=OAUTH2_LOCK_BACKOFF_FACTOR,
    base=OAUTH2_LOCK_BACKOFF_BASE,
    max_tries=OAUTH2_LOCK_BACKOFF_MAX_TRIES,
    raise_on_giveup=False,
    giveup_log_level=logging.DEBUG,
)
def get_oauth2_access_token(
    config: OAuth2ClientConfig,
    database_id: int,
    user_id: int,
    db_engine_spec: type[BaseEngineSpec],
) -> str | None:
    """
    Return a valid OAuth2 access token.

    If the token exists but is expired and a refresh token is available the function will
    return a fresh token and store it in the database for further requests. The function
    has a retry decorator, in case a dashboard with multiple charts triggers
    simultaneous requests for refreshing a stale token; in that case only the first
    process to acquire the lock will perform the refresh, and other processes should find
    a valid token when they retry.
    """  # noqa: E501
    # Looking up a token must not flush a pending dataset write before refresh
    # has had a chance to persist its rotating credentials independently.
    with db.session.no_autoflush:
        token = _find_latest_token(db.session, user_id, database_id)
    if token is None:
        return _record_oauth2_access_token(database_id, user_id, None)

    if token.access_token and datetime.now() < token.access_token_expiration:
        return _record_oauth2_access_token(database_id, user_id, token.access_token)

    if token.refresh_token:
        return refresh_oauth2_token(config, database_id, user_id, db_engine_spec)

    # since the access token is expired and there's no refresh token, delete the entry
    _retire_token(db.session, token)

    return _record_oauth2_access_token(database_id, user_id, None)


def _record_oauth2_access_token(
    database_id: int, user_id: int, access_token: str | None
) -> str | None:
    """Remember the returned credential independently of ORM expiration."""
    if (tokens := _oauth2_connection_tokens.get()) is not None:
        _oauth2_connection_tokens.set({**tokens, (database_id, user_id): access_token})
    return access_token


@contextmanager
def _oauth2_token_session() -> Iterator[Session]:
    """Isolate token work without depending on spare request-pool capacity."""
    with independent_metadata_engine(db.session.get_bind()) as engine:
        # Keep the exact committed credential available for request synchronization.
        token_session = Session(bind=engine, expire_on_commit=False)
        try:
            yield token_session
        finally:
            token_session.close()


def _synchronize_oauth2_token(refreshed: DatabaseUserOAuth2Tokens) -> None:
    """Retain the returned credential, never a later worker's replacement."""
    with db.session.no_autoflush:
        token = _find_latest_token(db.session, refreshed.user_id, refreshed.database_id)
        if token is not None:
            for attribute in (
                "access_token",
                "access_token_expiration",
                "refresh_token",
            ):
                set_committed_value(token, attribute, getattr(refreshed, attribute))


def refresh_oauth2_token(  # noqa: C901
    config: OAuth2ClientConfig,
    database_id: int,
    user_id: int,
    db_engine_spec: type[BaseEngineSpec],
    *,
    force: bool = False,
    rejected_access_token: str | None = None,
) -> str | None:
    """Commit an exchanged token before releasing its refresh lock."""
    # Every refresh uses an isolated transaction so rotated tokens become durable
    # before the distributed lock is released, without committing unrelated work in
    # the caller's scoped session.
    with _oauth2_token_session() as token_session:
        access_token = _refresh_oauth2_token_locked(
            config,
            database_id,
            user_id,
            db_engine_spec,
            token_session,
            force=force,
            rejected_access_token=rejected_access_token,
        )
    return _record_oauth2_access_token(database_id, user_id, access_token)


def _refresh_oauth2_token_locked(  # noqa: C901
    config: OAuth2ClientConfig,
    database_id: int,
    user_id: int,
    db_engine_spec: type[BaseEngineSpec],
    token_session: Session,
    *,
    force: bool,
    rejected_access_token: str | None,
) -> str | None:
    """Refresh a token while serializing and durably persisting the exchange."""
    # pylint: disable=import-outside-toplevel

    if has_sqlite_transaction(db.session.connection()):
        # SQLite cannot durably store a rotated token on another connection
        # while the caller owns the writer. Never consume that credential or
        # commit unrelated caller work to make room for the token update.
        raise OAuth2Error(
            "Refresh the OAuth2 token before starting a SQLite transaction"
        )

    # Use longer TTL for OAuth2 token refresh (may involve network calls)
    with (
        _oauth2_token_session() as lock_session,
        DistributedLock(
            namespace="refresh_oauth2_token",
            session=lock_session,
            ttl_seconds=30,
            user_id=user_id,
            database_id=database_id,
        ),
    ):
        # Short circuit in case another request already deleted the token
        token = _find_latest_token(token_session, user_id, database_id)
        if token is None:
            return None

        # Another request may have refreshed the token while this caller waited
        # for the distributed lock. Reuse the winner rather than exchanging a
        # rotating/single-use refresh token again.
        if (
            force
            and rejected_access_token is not None
            and token.access_token != rejected_access_token
        ):
            _synchronize_oauth2_token(token)
            return token.access_token

        if (
            not force
            and token.access_token
            and datetime.now() < token.access_token_expiration
        ):
            _synchronize_oauth2_token(token)
            return token.access_token

        if not token.refresh_token:
            _retire_token(token_session, token)
            token_session.commit()  # pylint: disable=consider-using-transaction
            return None

        try:
            token_response = db_engine_spec.get_oauth2_fresh_token(
                config,
                token.refresh_token,
            )
        except db_engine_spec.oauth2_exception as ex:
            # OAuth token is no longer valid, delete it and start OAuth2 dance
            logger.warning(
                "OAuth2 token refresh failed: database_id=%s engine=%s error_type=%s; "
                "deleting token",
                database_id,
                db_engine_spec.engine,
                type(ex).__name__,
            )
            _retire_token(token_session, token)
            token_session.flush()
            token_session.commit()  # pylint: disable=consider-using-transaction
            raise OAuth2TokenRefreshError() from None
        except (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        ) as ex:
            # Transport failures talking to the provider (connection reset, timeout)
            # are expected infrastructure noise; the refresh token may still be
            # valid, so keep it and surface a typed 4xx. HTTP error responses (e.g. a
            # bad client secret) are deliberately not caught here.
            logger.warning(
                "OAuth2 token refresh could not reach provider: database_id=%s "
                "engine=%s error_type=%s",
                database_id,
                db_engine_spec.engine,
                type(ex).__name__,
            )
            raise OAuth2ProviderUnreachableError() from None
        # Engine specs can delegate to arbitrary provider clients that do not share an
        # exception base class. Sanitize every other provider-boundary failure while
        # preserving the refresh token for a later retry.
        except Exception as ex:  # pylint: disable=broad-except
            logger.error(
                "OAuth2 token refresh failed: database_id=%s engine=%s error_type=%s",
                database_id,
                db_engine_spec.engine,
                type(ex).__name__,
            )
            raise OAuth2Error("Token refresh failed") from None

        # store new access token; note that the refresh token might be revoked, in which
        # case there would be no access token in the response
        if "access_token" not in token_response:
            return None

        token.access_token = token_response["access_token"]
        token.access_token_expiration = datetime.now() + timedelta(
            seconds=token_response["expires_in"]
        )
        # Support single-use refresh tokens
        if new_refresh_token := token_response.get("refresh_token"):
            token.refresh_token = new_refresh_token

        token_session.add(token)
        # Make rotated access and refresh tokens visible to other workers before
        # releasing the distributed lock; otherwise a waiter acquires the lock, does
        # not see the new token, and exchanges the refresh token a second time. The
        # isolated session means this commits only the token row.
        token_session.commit()  # pylint: disable=consider-using-transaction
        _synchronize_oauth2_token(token)
        return token.access_token


@backoff.on_exception(
    backoff.expo,
    AcquireDistributedLockFailedException,
    factor=OAUTH2_LOCK_BACKOFF_FACTOR,
    base=OAUTH2_LOCK_BACKOFF_BASE,
    max_tries=OAUTH2_LOCK_BACKOFF_MAX_TRIES,
    giveup_log_level=logging.DEBUG,
)
def _retry_forced_refresh_until_lock_available(
    config: OAuth2ClientConfig,
    database_id: int,
    user_id: int,
    db_engine_spec: type[BaseEngineSpec],
    rejected_access_token: str | None,
) -> str | None:
    """
    Force a refresh, retrying while another worker holds the lock.

    Acquiring the distributed lock is non-blocking, so a dashboard whose charts all
    carry the same rejected token would leave every loser with an
    ``AcquireDistributedLockFailedException`` instead of the token the winner is
    about to commit. Retrying gives the winner time to commit and release; the
    loser's re-read under the lock then short circuits on the new access token
    rather than exchanging a rotating refresh token a second time. This mirrors the
    backoff that :func:`get_oauth2_access_token` already applies to the
    expired-token path.
    """
    return refresh_oauth2_token(
        config,
        database_id,
        user_id,
        db_engine_spec,
        force=True,
        rejected_access_token=rejected_access_token,
    )


def _read_refreshed_access_token(
    database_id: int,
    user_id: int,
    rejected_access_token: str | None,
) -> str | None:
    """
    Return an access token another worker committed, if it replaced the rejected one.

    Read through an isolated session so the commit made by the worker that won the
    lock is visible even when the caller's session already holds a snapshot.
    """
    with _oauth2_token_session() as token_session:
        token = _find_latest_token(token_session, user_id, database_id)
        if token is None or token.access_token == rejected_access_token:
            return None
        _synchronize_oauth2_token(token)
        return token.access_token


def force_refresh_oauth2_token(
    config: OAuth2ClientConfig,
    database_id: int,
    user_id: int,
    db_engine_spec: type[BaseEngineSpec],
    rejected_access_token: str | None = None,
) -> str | None:
    """
    Exchange a rejected access token, tolerating contention on the refresh lock.

    When the lock never frees within the backoff window, fall back to whatever the
    winning worker committed, so a loser still opens its connection with a usable
    token instead of surfacing an opaque lock error.
    """
    try:
        return _retry_forced_refresh_until_lock_available(
            config,
            database_id,
            user_id,
            db_engine_spec,
            rejected_access_token,
        )
    except AcquireDistributedLockFailedException:
        app.config["STATS_LOGGER"].incr("oauth2.forced_refresh.lock_contended")
        logger.info(
            "OAuth2 refresh lock stayed held; reusing a concurrently refreshed "
            "token if one was committed: database_id=%s",
            database_id,
        )
        return _read_refreshed_access_token(
            database_id,
            user_id,
            rejected_access_token,
        )


def execute_with_oauth2_retry(
    database: Database,
    operation: Callable[[], T],
    can_retry: Callable[[], bool] | None = None,
) -> T:
    """Refresh a rejected access token and retry an operation once."""
    connection_context = _oauth2_connection_tokens.set({})
    try:
        return _execute_with_oauth2_retry(database, operation, can_retry)
    finally:
        _oauth2_connection_tokens.reset(connection_context)


def _execute_with_oauth2_retry(  # noqa: C901
    database: Database,
    operation: Callable[[], T],
    can_retry: Callable[[], bool] | None,
) -> T:
    """Retry within an operation-local record of connection credentials."""
    # pylint: disable=import-outside-toplevel

    database_id = database.id
    user = getattr(g, "user", None)
    user_id = getattr(user, "id", None)
    token = None
    if user_id is not None:
        # Retain the identity-map entry for refresh synchronization. Capture its
        # scalar value before operation() can commit and expire the instance.
        with db.session.no_autoflush:
            token = _find_latest_token(db.session, user_id, database_id)
    rejected_access_token = token.access_token if token is not None else None
    retry_context = _oauth2_retry_active.set(True)
    try:
        try:
            return operation()
        finally:
            connection_tokens = _oauth2_connection_tokens.get() or {}
            if user_id is not None:
                rejected_access_token = connection_tokens.get(
                    (database_id, user_id), rejected_access_token
                )
            _oauth2_retry_active.reset(retry_context)
    except Exception as ex:
        # A metadata flush failure expires ORM configuration and is not an
        # authentication failure. Leave rollback to the execution owner.
        if not db.session.is_active:
            raise
        # The guest check comes first, as in `check_for_oauth2`.
        is_oauth2_error = (
            not _is_guest_request()
            and database.is_oauth2_enabled()
            and database.db_engine_spec.needs_oauth2(ex)
        )
        if not is_oauth2_error:
            raise
        if isinstance(ex, OAuth2TokenRefreshError):
            # The provider already refused the exchange. Retrying through a second
            # session can block on the token deletion held by the caller.
            app.config["STATS_LOGGER"].incr("oauth2.forced_refresh.exchange_rejected")
            database.start_oauth2_dance()
            raise
        if can_retry is not None and not can_retry():
            app.config["STATS_LOGGER"].incr(
                "oauth2.forced_refresh.query_retry_skipped_progress"
            )
            database.start_oauth2_dance()
            raise

        config = database.get_oauth2_config()
        if config is None or user_id is None:
            app.config["STATS_LOGGER"].incr("oauth2.forced_refresh.unavailable")
            raise

        stats_logger = app.config["STATS_LOGGER"]
        stats_logger.incr("oauth2.forced_refresh.exchange_attempt")
        logger.info(
            "Forcing OAuth2 token refresh after authentication failure: "
            "database_id=%s engine=%s",
            database_id,
            database.db_engine_spec.engine,
        )
        try:
            access_token = force_refresh_oauth2_token(
                config,
                database_id,
                user_id,
                database.db_engine_spec,
                rejected_access_token=rejected_access_token,
            )
        except OAuth2TokenRefreshError:
            stats_logger.incr("oauth2.forced_refresh.exchange_rejected")
            database.start_oauth2_dance()
            raise
        except Exception:
            stats_logger.incr("oauth2.forced_refresh.exchange_transient_failure")
            raise

        if access_token is None:
            stats_logger.incr("oauth2.forced_refresh.unavailable")
            database.start_oauth2_dance()

        stats_logger.incr("oauth2.forced_refresh.exchange_success")
        # Connection creation inside the retry must still defer to this operation.
        # Restore the outer guard before handling a second rejection as sign-in.
        with check_for_oauth2(database):
            retry_context = _oauth2_retry_active.set(True)
            try:
                result = operation()
            except Exception:
                stats_logger.incr("oauth2.forced_refresh.query_retry_failure")
                raise
            finally:
                _oauth2_retry_active.reset(retry_context)
        stats_logger.incr("oauth2.forced_refresh.query_retry_success")
        return result


def is_oauth2_retry_active() -> bool:
    """Return whether an outer query execution can retry an OAuth2 failure."""
    return _oauth2_retry_active.get()


@contextmanager
def defer_oauth2_dance() -> Iterator[None]:
    """
    Refuse to start the OAuth2 dance inside the block.

    Starting the dance commits the caller's session so the PKCE verifier survives
    the redirect exception. Callers that run inside a larger transaction they must
    not commit (eg an import) use this so a sign-in requirement surfaces as an
    ``OAuth2Error`` the caller can tolerate, leaving the transaction untouched.
    """
    token = _oauth2_dance_deferred.set(True)
    try:
        yield
    finally:
        _oauth2_dance_deferred.reset(token)


def is_oauth2_dance_deferred() -> bool:
    """Return whether starting the OAuth2 dance is currently refused."""
    return _oauth2_dance_deferred.get()


def encode_oauth2_state(state: OAuth2State) -> str:
    """
    Encode the OAuth2 state.
    """
    payload: dict[str, Any] = {
        "exp": datetime.now(tz=timezone.utc) + JWT_EXPIRATION,
        "database_id": state["database_id"],
        "user_id": state["user_id"],
        "default_redirect_uri": state["default_redirect_uri"],
        "tab_id": state["tab_id"],
    }

    encoded_state = jwt.encode(
        payload=payload,
        key=app.config["SECRET_KEY"],
        algorithm=app.config["DATABASE_OAUTH2_JWT_ALGORITHM"],
    )

    # Google OAuth2 needs periods to be escaped.
    encoded_state = encoded_state.replace(".", "%2E")

    return encoded_state


class OAuth2StateSchema(Schema):
    database_id = fields.Int(required=True)
    user_id = fields.Int(required=True)
    default_redirect_uri = fields.Str(required=True)
    tab_id = fields.Str(required=True)

    # pylint: disable=unused-argument
    @post_load
    def make_oauth2_state(
        self,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> OAuth2State:
        return {
            "database_id": data["database_id"],
            "user_id": data["user_id"],
            "default_redirect_uri": data["default_redirect_uri"],
            "tab_id": data["tab_id"],
        }

    class Meta:  # pylint: disable=too-few-public-methods
        # ignore `exp`
        unknown = EXCLUDE


oauth2_state_schema = OAuth2StateSchema()


def decode_oauth2_state(encoded_state: str) -> OAuth2State:
    """
    Decode the OAuth2 state.
    """
    # Google OAuth2 needs periods to be escaped.
    encoded_state = encoded_state.replace("%2E", ".")

    payload = jwt.decode(
        jwt=encoded_state,
        key=app.config["SECRET_KEY"],
        algorithms=[app.config["DATABASE_OAUTH2_JWT_ALGORITHM"]],
    )
    state = oauth2_state_schema.load(payload)

    return state


def get_oauth2_redirect_uri() -> str:
    """
    Return the OAuth2 redirect URI.

    Tries the explicit config first, then falls back to url_for().
    If url_for() fails (e.g. in headless/MCP contexts where the
    DatabaseRestApi blueprint may not be registered), raises
    OAuth2Error so callers don't silently proceed with an invalid URI.
    """
    if configured := app.config.get("DATABASE_OAUTH2_REDIRECT_URI"):
        return configured

    try:
        return url_for("DatabaseRestApi.oauth2", _external=True)
    except (BuildError, RuntimeError):
        raise OAuth2Error(
            "Unable to determine the OAuth2 redirect URI. "
            "Set DATABASE_OAUTH2_REDIRECT_URI in the configuration."
        ) from None


class OAuth2ClientConfigSchema(Schema):
    id = fields.String(required=True)
    secret = fields.String(required=True)
    scope = fields.String(required=True)
    redirect_uri = fields.String(
        required=False,
        load_default=get_oauth2_redirect_uri,
    )
    authorization_request_uri = fields.String(required=True)
    token_request_uri = fields.String(required=True)
    request_content_type = fields.String(
        required=False,
        load_default=lambda: "json",
        validate=validate.OneOf(["json", "data"]),
    )


def oauth2_client_info_configured(client_info: Any) -> TypeGuard[dict[str, Any]]:
    """
    Does a stored ``oauth2_client_info`` actually configure a client?

    A non-empty block is not enough: some forms save one with a blank client id
    and secret (plus filled-in endpoints) when OAuth2 isn't used, and
    ``OAuth2ClientConfigSchema`` accepts empty strings. Both the id and the
    secret must be non-blank. A masked secret counts as set, since masking skips
    empty values.
    """
    if not isinstance(client_info, dict):
        return False
    return all(
        isinstance(client_info.get(key), str) and client_info[key].strip()
        for key in ("id", "secret")
    )


def _is_guest_request() -> bool:
    """
    Is the current principal an embedded guest?

    Guests authenticate with a guest token rather than a Superset account, so there is
    no per-user OAuth2 token to resolve for them and no route by which they could
    authorize one.
    """
    # Prevent circular import.
    from superset import security_manager

    user = getattr(g, "user", None)
    if user is None:
        return False

    return security_manager.is_guest_user(user)


@contextmanager
def check_for_oauth2(database: Database) -> Iterator[None]:
    """
    Run code and check if OAuth2 is needed.
    """
    try:
        yield
    except Exception as ex:
        if (
            not is_oauth2_retry_active()
            # The `OAuth2TokenRefreshError` arm below reaches the dance without
            # consulting `needs_oauth2`, so the guest check it performs has to be
            # repeated here or an embedded viewer takes that arm. It comes first:
            # loading the client can itself raise, as in a worker with no redirect
            # URI, and would replace the error the guest should see.
            and not _is_guest_request()
            and database.is_oauth2_enabled()
            and (
                isinstance(ex, OAuth2TokenRefreshError)
                or database.db_engine_spec.needs_oauth2(ex)
            )
        ):
            database.db_engine_spec.start_oauth2_dance(database)
        raise
