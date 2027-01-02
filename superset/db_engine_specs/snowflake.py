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

import logging
import re
from collections.abc import Callable
from datetime import datetime
from re import Pattern
from typing import Any, cast, Optional, TYPE_CHECKING, TypedDict
from urllib import parse

import humanize
import sqlalchemy as sa
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import serialization
from flask import current_app as app, has_request_context
from flask_babel import gettext as __, lazy_gettext as _
from marshmallow import (
    fields,
    pre_load,
    Schema,
    validates_schema,
    ValidationError,
)
from marshmallow.validate import OneOf
from sqlalchemy import text, types
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import DatabaseError as SqlalchemyDatabaseError
from sqlalchemy.sql import quoted_name
from sqlalchemy.sql.elements import ColumnElement
from typing_extensions import NotRequired

from superset import is_feature_enabled
from superset.constants import PASSWORD_MASK, TimeGrain
from superset.databases.types import EncryptedString
from superset.databases.utils import make_url_safe
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    BasicPropertiesType,
    build_parameters_json_schema,
    DatabaseAuthMethod,
    DatabaseCategory,
)
from superset.db_engine_specs.postgres import PostgresBaseEngineSpec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import OAuth2TokenRefreshError
from superset.models.sql_lab import Query
from superset.superset_typing import (
    OAuth2ClientConfig,
    OAuth2State,
)
from superset.utils import json
from superset.utils.core import get_user_agent, QuerySource
from superset.utils.oauth2 import encode_oauth2_state, generate_code_challenge

if TYPE_CHECKING:
    from superset.models.core import Database

try:
    from snowflake.connector.errors import DatabaseError
except ImportError:
    # Use a distinct sentinel type when snowflake is not installed to avoid
    # matching unrelated exception types (using `Exception` would be too broad).
    class _SnowflakeDatabaseError(Exception):
        """Sentinel type to stand in for snowflake.connector.errors.DatabaseError."""

        pass

    DatabaseError = _SnowflakeDatabaseError


class CustomSnowflakeAuthErrorMeta(type):
    """
    Metaclass whose ``__instancecheck__`` matches Snowflake's invalid/expired
    OAuth access-token error, so ``CustomSnowflakeAuthError`` can be used as the
    ``oauth2_exception`` that triggers the OAuth2 re-auth dance.

    This is only honored via ``isinstance()`` (the path used by
    ``BaseEngineSpec.needs_oauth2()``); ``except`` clauses do not call
    ``__instancecheck__``, so it must not be relied on for exception catching.
    """

    def __instancecheck__(cls, instance: object) -> bool:
        """
        Match Snowflake's invalid/expired OAuth token error, whether it arrives
        wrapped by SQLAlchemy (e.g. ``Engine``-based execution) or as the raw
        DBAPI exception — ``BaseEngineSpec.execute()`` runs against a bare
        cursor and never wraps it, so both shapes must be handled here.
        """
        orig: object = instance
        if isinstance(instance, SqlalchemyDatabaseError):
            orig = cast(SqlalchemyDatabaseError, instance).orig

        return isinstance(orig, DatabaseError) and (
            getattr(orig, "errno", None) == 390303
            or "Invalid OAuth access token" in str(orig)
        )


class CustomSnowflakeAuthError(DatabaseError, metaclass=CustomSnowflakeAuthErrorMeta):
    """Snowflake OAuth error type matched via the metaclass above (see note there)."""


# Regular expressions to catch custom errors
OBJECT_DOES_NOT_EXIST_REGEX = re.compile(
    r"Object (?P<object>.*?) does not exist or not authorized."
)

SYNTAX_ERROR_REGEX = re.compile(
    "syntax error line (?P<line>.+?) at position (?P<position>.+?) "
    "unexpected '(?P<syntax_error>.+?)'."
)

ACCOUNT_SUSPENDED_REGEX = re.compile(
    r"account is suspended due to lack of payment method", re.IGNORECASE
)

TRIAL_EXPIRED_REGEX = re.compile(
    r"Your free trial has ended and all of your virtual warehouses "
    r"have been suspended"
)

logger = logging.getLogger(__name__)


AUTH_METHOD_PASSWORD = "password"  # noqa: S105
AUTH_METHOD_KEYPAIR = "keypair"

# Private key material is never previewed.
UNPREVIEWED_FIELDS = frozenset(
    {"$.auth_params.privatekey_body", "$.auth_params.privatekey_pass"}
)


class SnowflakeParametersSchema(Schema):
    """
    Connection form parameters.

    Which credential fields are required depends on ``auth_method``; subclasses
    adding a method extend ``required_by_auth_method`` and redeclare
    ``auth_method`` with the extra choice.
    """

    # fields required for each authentication method, besides the ones every
    # method needs
    required_by_auth_method: dict[str, tuple[str, ...]] = {
        AUTH_METHOD_PASSWORD: ("password",),
        AUTH_METHOD_KEYPAIR: ("privatekey_body",),
    }

    username = fields.Str(required=True)
    # no load default: a request that does not name a method is told apart from one
    # that asks for the password method (see ``get_encrypted_extra_from_parameters``)
    auth_method = fields.Str(
        validate=OneOf([AUTH_METHOD_PASSWORD, AUTH_METHOD_KEYPAIR]),
        metadata={
            "description": "How to authenticate; password when omitted",
            "default": AUTH_METHOD_PASSWORD,
        },
    )
    password = fields.Str()
    privatekey_body = fields.Str(
        metadata={"description": "Private key in PEM format (key pair only)"}
    )
    privatekey_pass = fields.Str(
        metadata={"description": "Passphrase of an encrypted private key (key pair)"}
    )
    # reported when editing a connection whose key is read from a file on the
    # server; never read as input (see ``drop_submitted_key_path``)
    privatekey_path = fields.Str(
        dump_only=True,
        metadata={
            "description": (
                "Server file path of a key configured outside the form (read-only)"
            )
        },
    )
    account = fields.Str(required=True)
    database = fields.Str(required=True)
    role = fields.Str(required=True)
    warehouse = fields.Str(required=True)
    # Unlike GSheets, the endpoints cannot be defaulted: they live on the customer's
    # own Snowflake account (`https://<account>.snowflakecomputing.com/oauth/...`),
    # so there is no URI that would be right for every deployment. The scope is
    # configured explicitly to match the integration's permitted session role.
    oauth2_client_info = EncryptedString(
        required=False,
        metadata={
            "description": "OAuth2 client information",
        },
        allow_none=True,
    )
    embedded_credentials = EncryptedString(
        required=False,
        metadata={
            "description": (
                "Password or PEM key pair used only for embedded guest requests. "
                "Every embedded viewer of this connection queries as this one "
                "Snowflake user; "
                "logged-in users are unaffected and continue to use OAuth2."
            ),
        },
        allow_none=True,
    )

    @pre_load
    def drop_submitted_key_path(
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        """
        Ignore any submitted ``privatekey_path``.

        The edit form receives the stored path for display and may send it back.
        Whatever is sent, of any type, is discarded unread: it is never compared
        with the stored path, stored, or reflected in a response, so it cannot be
        used to probe for the stored path.
        """
        return {k: v for k, v in data.items() if k != "privatekey_path"}

    @pre_load
    def normalize_private_key(
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        """
        Turn escaped line breaks in a pasted key into real ones.

        Keys copied from JSON or single-line notes carry a literal backslash and
        ``n`` between lines. The mask and keys without such sequences are left as
        they are.
        """
        body = data.get("privatekey_body")
        if isinstance(body, str) and body != PASSWORD_MASK and "\\n" in body:
            data = {
                **data,
                "privatekey_body": body.replace("\\r\\n", "\n").replace("\\n", "\n"),
            }
        return data

    @staticmethod
    def _private_key_problem(body: str | None) -> str | None:
        """Describe what is wrong with a pasted key, without quoting it."""
        if body is None or body == PASSWORD_MASK:
            return None
        if not body.strip():
            return __("The private key is empty.")
        if "-----BEGIN" not in body:
            return __(
                "The private key must be pasted in PEM format, "
                "starting with a -----BEGIN line."
            )
        return None

    @validates_schema(pass_original=True, skip_on_field_errors=False)
    def validate_credentials(
        self, data: dict[str, Any], original_data: dict[str, Any], **kwargs: Any
    ) -> None:
        """
        Require the credentials of the selected authentication method.

        Missing values are reported with the same message as a ``required`` field.
        Messages never include submitted values.
        """
        method: str = data.get("auth_method", AUTH_METHOD_PASSWORD)
        if "auth_method" in original_data and "auth_method" not in data:
            return  # invalid choice, already reported on the field
        errors: dict[str, list[str]] = {}
        for name in self.required_by_auth_method.get(method, ()):
            # whether a key is needed depends on the stored connection, which only
            # ``get_encrypted_extra_from_parameters`` can see
            if name == "privatekey_body":
                continue
            if name not in original_data:
                errors[name] = [str(fields.Field.default_error_messages["required"])]

        if method == AUTH_METHOD_KEYPAIR:
            if problem := self._private_key_problem(data.get("privatekey_body")):
                errors["privatekey_body"] = [problem]
            passphrase = data.get("privatekey_pass")
            if passphrase and not passphrase.strip():
                errors["privatekey_pass"] = [__("The passphrase is blank.")]

        if errors:
            raise ValidationError(errors)


class SnowflakeParametersType(TypedDict, total=False):
    username: str
    auth_method: str
    password: str
    privatekey_body: str
    privatekey_pass: str
    account: str
    database: str
    role: str
    warehouse: str
    oauth2_client_info: NotRequired[dict[str, Any] | None]
    embedded_credentials: NotRequired[dict[str, Any] | None]


# Snowflake driver arguments that choose who a connection signs in as. Embedded
# guests sign in as the embedded account only, so none of the connection's own
# may reach the driver on their login.
_CONNECTION_IDENTITY_ARGUMENTS = (
    "user",
    "password",
    "role",
    "authenticator",
    "token",
    "private_key",
    "private_key_file",
    "private_key_file_pwd",
    "private_key_pwd",
    "passcode",
    "passcode_in_password",
)


def _apply_keypair_auth(
    auth_params: dict[str, Any], connect_args: dict[str, Any]
) -> None:
    """Load the private key in ``auth_params`` into the connector arguments."""
    connect_args["private_key"] = SnowflakeEngineSpec._load_private_key(auth_params)


class SnowflakeEngineSpec(PostgresBaseEngineSpec):
    engine = "snowflake"
    engine_name = "Snowflake"
    force_column_alias_quotes = True
    max_column_name_length = 256

    # Snowflake documents native MEDIAN/STDDEV_SAMP/VAR_SAMP aggregate functions
    # (docs.snowflake.com/en/sql-reference/functions/{median,stddev_samp,var_samp}),
    # confirmed against that reference, not a live Snowflake instance. STDDEV_SAMP/
    # VAR_SAMP are plain function calls, same spelling as inherited from
    # `PostgresBaseEngineSpec`, so those are reused directly. MEDIAN is overridden:
    # Snowflake's own `MEDIAN(x)` is a plain function call, unlike Postgres's
    # `percentile_cont(0.5) WITHIN GROUP (ORDER BY x)` (Postgres has no native
    # MEDIAN), so there is no reason to compile the more complex inherited form.
    _extended_aggregations: dict[str, Callable[[ColumnElement], ColumnElement]] = {
        "MEDIAN": sa.func.median,
        "STDDEV_SAMP": PostgresBaseEngineSpec._extended_aggregations["STDDEV_SAMP"],
        "VAR_SAMP": PostgresBaseEngineSpec._extended_aggregations["VAR_SAMP"],
    }

    # Snowflake doesn't support IS true/false syntax, use = true/false instead
    use_equality_for_boolean_filters = True

    # Snowflake defines its own time grain templates with uppercase DATE_TRUNC
    # units, so the lowercase normalization inherited from
    # PostgresBaseEngineSpec does not apply.
    preserves_custom_sql_metric_source = False

    @classmethod
    def normalize_custom_sql_metric(cls, expression: str) -> str:
        """Leave custom metric SQL unchanged; Snowflake grains are uppercase."""
        return expression

    parameters_schema = SnowflakeParametersSchema()

    # Handlers for the ``auth_method`` values stored in ``encrypted_extra``, called
    # with its ``auth_params`` and the connector arguments to update. Methods not
    # listed here must be allowed through ``ALLOWED_EXTRA_AUTHENTICATIONS``.
    auth_method_handlers: dict[
        str, Callable[[dict[str, Any], dict[str, Any]], None]
    ] = {AUTH_METHOD_KEYPAIR: _apply_keypair_auth}

    default_driver = "snowflake"
    sqlalchemy_uri_placeholder = "snowflake://"

    supports_dynamic_schema = True
    supports_catalog = supports_dynamic_catalog = supports_cross_catalog_queries = True
    supports_grouping_sets = True

    @classmethod
    def prepare_identifier(cls, name: str, exact_case: bool = False) -> str:
        """
        Quote exact-case names verbatim. Snowflake folds unquoted identifiers to
        uppercase, so a case-sensitive lowercase alias such as ``"species"`` in a
        virtual dataset only resolves when quoted. Physical dataset metadata can
        be stale or normalized, so it keeps SQLAlchemy's automatic quoting.
        """
        if exact_case:
            return quoted_name(name, quote=True)
        return name

    metadata = {
        "description": "Snowflake is a cloud-native data warehouse.",
        "logo": "snowflake.svg",
        "homepage_url": "https://www.snowflake.com/",
        "categories": [
            DatabaseCategory.CLOUD_DATA_WAREHOUSES,
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["snowflake-sqlalchemy"],
        "connection_string": (
            "snowflake://{user}:{password}@{account}.{region}/{database}"
            "?role={role}&warehouse={warehouse}"
        ),
        "install_instructions": (
            'echo "snowflake-sqlalchemy" >> ./docker/requirements-local.txt'
        ),
        "connection_examples": [
            {
                "description": "With role and warehouse",
                "connection_string": (
                    "snowflake://{user}:{password}@{account}.{region}/{database}"
                    "?role={role}&warehouse={warehouse}"
                ),
            },
            {
                "description": "With defaults (role/warehouse optional)",
                "connection_string": (
                    "snowflake://{user}:{password}@{account}.{region}/{database}"
                ),
            },
        ],
        "authentication_methods": [
            {
                "name": "Key Pair Authentication",
                "description": "Use an RSA key pair instead of a password",
                "requirements": (
                    "Key pair must be generated and public key registered in Snowflake"
                ),
                "secure_extra": {
                    "auth_method": "keypair",
                    "auth_params": {
                        "privatekey_body": "-----BEGIN PRIVATE KEY-----\\n...",
                        "privatekey_pass": "...",
                    },
                },
                "notes": (
                    'In the connection form choose "Key pair", paste the private '
                    "key in PEM format (line breaks written as \\n are converted) "
                    "and, if the key is encrypted, its passphrase. A connection "
                    "that reads its key from a file (`privatekey_path`) keeps "
                    "working until a key is pasted, which replaces the path. "
                    "When pasting the key into Secure Extra, merge it to one line "
                    "with \\n between lines; `privatekey_path` can be used instead "
                    "of `privatekey_body` there."
                ),
            },
            {
                "name": "OAuth 2.0",
                "description": (
                    "Run each user's queries with their own Snowflake OAuth token"
                ),
                "requirements": (
                    "A Snowflake custom OAuth security integration whose "
                    "OAUTH_REDIRECT_URI is Superset's redirect URI "
                    "(/api/v1/database/oauth2/ by default), and "
                    "'Impersonate logged in user' turned on for the connection"
                ),
                "secure_extra": {
                    "oauth2_client_info": {
                        "id": "<client_id>",
                        "secret": "<client_secret>",
                        "scope": "session:role:<role> refresh_token",
                        "authorization_request_uri": (
                            "https://<account>.snowflakecomputing.com/oauth/authorize"
                        ),
                        "token_request_uri": (
                            "https://<account>.snowflakecomputing.com"
                            "/oauth/token-request"
                        ),
                    }
                },
                "notes": (
                    "Enter the client details under 'OAuth2 client information' in "
                    "the connection dialog, or configure a deployment-wide client in "
                    "DATABASE_OAUTH2_CLIENTS['Snowflake']. Not used for queries run "
                    "outside a web request (such as alert queries and async chart "
                    "queries), which connect with the connection's own credentials."
                ),
            },
        ],
        "notes": (
            "Schema is not required in connection string. "
            "Ensure user has privileges for all "
            "databases/schemas/tables/views/warehouses."
        ),
        "docs_url": "https://docs.snowflake.com/en/user-guide/key-pair-auth.html",
    }

    # pylint: disable=invalid-name
    encrypted_extra_sensitive_fields = {
        "$.auth_params.privatekey_body": "Private Key Body",
        "$.auth_params.privatekey_pass": "Private Key Password",
        "$.oauth2_client_info.secret": "OAuth2 Client Secret",
        # The username is deliberately left visible: an admin needs to be able to see
        # which Snowflake user embedded queries run as without having to re-enter it.
        "$.embedded_credentials.password": "Embedded Fallback Password",
        "$.embedded_credentials.privatekey_body": "Embedded Fallback Private Key",
        "$.embedded_credentials.privatekey_pass": "Embedded Fallback Key Passphrase",
    }

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "DATE_TRUNC('SECOND', {col})",
        TimeGrain.MINUTE: "DATE_TRUNC('MINUTE', {col})",
        TimeGrain.FIVE_MINUTES: "DATEADD(MINUTE, \
            FLOOR(DATE_PART(MINUTE, {col}) / 5) * 5, DATE_TRUNC('HOUR', {col}))",
        TimeGrain.TEN_MINUTES: "DATEADD(MINUTE,  \
            FLOOR(DATE_PART(MINUTE, {col}) / 10) * 10, DATE_TRUNC('HOUR', {col}))",
        TimeGrain.FIFTEEN_MINUTES: "DATEADD(MINUTE, \
            FLOOR(DATE_PART(MINUTE, {col}) / 15) * 15, DATE_TRUNC('HOUR', {col}))",
        TimeGrain.THIRTY_MINUTES: "DATEADD(MINUTE, \
            FLOOR(DATE_PART(MINUTE, {col}) / 30) * 30, DATE_TRUNC('HOUR', {col}))",
        TimeGrain.HOUR: "DATE_TRUNC('HOUR', {col})",
        TimeGrain.DAY: "DATE_TRUNC('DAY', {col})",
        TimeGrain.WEEK: "DATE_TRUNC('WEEK', {col})",
        TimeGrain.MONTH: "DATE_TRUNC('MONTH', {col})",
        TimeGrain.QUARTER: "DATE_TRUNC('QUARTER', {col})",
        TimeGrain.YEAR: "DATE_TRUNC('YEAR', {col})",
    }

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        OBJECT_DOES_NOT_EXIST_REGEX: (
            __("%(object)s does not exist in this database."),
            SupersetErrorType.OBJECT_DOES_NOT_EXIST_ERROR,
            {},
        ),
        SYNTAX_ERROR_REGEX: (
            __(
                "Please check your query for syntax errors at or "
                'near "%(syntax_error)s". Then, try running your query again.'
            ),
            SupersetErrorType.SYNTAX_ERROR,
            {},
        ),
        ACCOUNT_SUSPENDED_REGEX: (
            _(
                "This Snowflake account is suspended due to a lack of payment "
                "method. Please contact your Snowflake account administrator."
            ),
            SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR,
            {},
        ),
        TRIAL_EXPIRED_REGEX: (
            _(
                "Your Snowflake trial has expired and your warehouses are "
                "suspended. The Snowflake account owner needs to add billing "
                "information in the Snowflake web UI to re-enable access."
            ),
            SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR,
            {},
        ),
    }

    # OAuth 2.0 support
    supports_oauth2: bool = True

    # Snowflake's `impersonate_user` below sets `authenticator=oauth` whether or not a
    # token exists, so the fallback path in `Database._get_sqla_engine` -- which skips
    # impersonation entirely -- is what lets a stored username/password authenticate.
    supports_embedded_credential_fallback: bool = True
    # `CustomSnowflakeAuthError` is only matched via `isinstance()` (see the
    # metaclass docstring above), so it's paired with `OAuth2TokenRefreshError`
    # (a real subclass) to keep `refresh_oauth2_token`'s `except` clause working.
    oauth2_exception: type[Exception] | tuple[type[Exception], ...] = (
        CustomSnowflakeAuthError,
        OAuth2TokenRefreshError,
    )

    @classmethod
    def is_oauth2_enabled(cls) -> bool:
        """
        Return whether OAuth2 authentication is enabled.
        """

        # When alerts or reports connect to the database in the background,
        # OAuth2 authentication fails; therefore, OAuth2 authentication is disabled
        # for background execution.
        if not has_request_context():
            return False

        return (
            cls.supports_oauth2
            and cls.engine_name in app.config["DATABASE_OAUTH2_CLIENTS"]
        )

    @classmethod
    def get_oauth2_config(cls) -> OAuth2ClientConfig | None:
        """
        Build the DB engine spec level OAuth2 client config.
        """
        if not cls.is_oauth2_enabled():
            return None

        return super().get_oauth2_config()

    @classmethod
    def impersonate_user(
        cls,
        database: Database,
        username: str | None,
        user_token: str | None,
        url: URL,
        engine_kwargs: dict[str, Any],
    ) -> tuple[URL, dict[str, Any]]:
        """
        Modify URL and/or engine kwargs to impersonate a different user.
        """
        connect_args: dict[str, Any] = engine_kwargs.setdefault("connect_args", {})

        # When test_connection is executed (i.e., when validate_default_parameters is
        # set to True in connect_args), authentication via OAuth is not performed.
        #
        # ``database.is_oauth2_enabled()`` returns True for a database-level OAuth2
        # client (``encrypted_extra.oauth2_client_info``) regardless of request
        # context, unlike the app-config-based check in ``is_oauth2_enabled()``
        # above. Background executions (alerts/reports) have no per-user token, so
        # ``has_request_context()`` must be checked explicitly here too, or OAuth
        # gets switched on with no token to send.
        if (
            not connect_args.get("validate_default_parameters", False)
            and has_request_context()
            and database.is_oauth2_enabled()
        ):
            url = url.update_query_dict({"authenticator": "oauth"})
            connect_args["authenticator"] = "oauth"

            if user_token:
                if username is not None:
                    if is_feature_enabled("IMPERSONATE_WITH_EMAIL_PREFIX"):
                        # ``Database._get_sqla_engine()`` has already looked
                        # up the login and substituted the email prefix into
                        # ``username`` before calling this method when this
                        # flag is on. Looking it up again here as if it were
                        # still the login would fail whenever the two differ,
                        # leaving the default/service-account username paired
                        # with this user's OAuth token. Use it as given.
                        url = url.set(username=username)
                    elif email := database.get_impersonation_email(url):
                        url = url.set(username=email)

                url = url.update_query_dict({"token": user_token})

        return url, engine_kwargs

    @classmethod
    def apply_embedded_credentials(
        cls,
        database: Database,
        credentials: dict[str, str],
        url: URL,
        engine_kwargs: dict[str, Any],
    ) -> tuple[URL, dict[str, Any]]:
        """
        Apply an embedded guest credential, by password or by key pair.

        Called instead of :meth:`impersonate_user`, which above sets
        ``authenticator=oauth`` whether or not a token exists -- skipping it is what
        lets a stored credential authenticate at all, and is why this engine opts
        into the fallback.

        The base implementation puts the username and, for password authentication,
        the password on the URL. A key pair cannot go there: the driver takes it as
        DER bytes in ``connect_args``.

        Guests run with the fallback user's default role, not the connection's
        ``role``: the connection form always writes one into the URI, and a
        least-privilege fallback user -- or a programmatic access token restricted
        to its own role -- is not granted it, so Snowflake would refuse the session.
        """
        url, engine_kwargs = super().apply_embedded_credentials(
            database, credentials, url, engine_kwargs
        )
        # Everything that signs in as the connection's own account goes: the
        # driver merges the URI query and `connect_args` into its arguments, so a
        # `user`/`password`, key or token left in either would win over the
        # embedded account. `authenticator=SNOWFLAKE_JWT` would also make the
        # driver expect a key pair from a password guest; it picks key-pair
        # sign-in itself when the embedded credential supplies `private_key`.
        url = url.difference_update_query(_CONNECTION_IDENTITY_ARGUMENTS)
        connect_args = engine_kwargs.get("connect_args", {})
        for argument in _CONNECTION_IDENTITY_ARGUMENTS:
            connect_args.pop(argument, None)

        if credentials.get("auth_method") == "keypair":
            try:
                private_key = cls._load_private_key(credentials)
            except (TypeError, UnsupportedAlgorithm, ValueError) as ex:
                # Only the class: the message is the library's, and a bad key is
                # no place to risk echoing part of one.
                database.refuse_embedded_guest(
                    "its embedded guest key pair could not be loaded "
                    f"({type(ex).__name__}). Check the private key and its "
                    'passphrase under "Embedded guest credentials" on the connection.'
                )
            engine_kwargs.setdefault("connect_args", {})["private_key"] = private_key

        return url, engine_kwargs

    @classmethod
    def get_embedded_credentials_error(cls, credentials: dict[str, str]) -> str | None:
        """
        Refuse a key pair whose key does not decode with its passphrase.

        Decoding happens before any connection exists, so a bad key would otherwise
        save cleanly and only fail once an embedded viewer opens a chart.
        """
        if credentials.get("auth_method") != "keypair":
            return None
        try:
            cls._load_private_key(credentials)
        except (TypeError, ValueError, UnsupportedAlgorithm):
            # The exception text is not passed on: keep key material out of the
            # response however the parser chooses to describe it.
            return __(
                "The embedded guest private key could not be read. Provide a PEM "
                "private key and its correct passphrase (leave the passphrase "
                "empty for an unencrypted key)."
            )
        return None

    @classmethod
    def get_oauth2_authorization_uri(
        cls,
        config: OAuth2ClientConfig,
        state: OAuth2State,
        code_verifier: str | None = None,  # pylint: disable=unused-argument
    ) -> str:
        """
        Return URI for initial OAuth2 request.
        """
        uri = config["authorization_request_uri"]
        cls._validate_oauth2_endpoint_host(uri)
        # When calling the Snowflake OAuth authorization endpoint for a custom client,
        # specify only the query parameters documented in the URL below.
        # Adding unsupported parameters
        # (e.g., `prompt` as used in BaseEngineSpec.get_oauth2_authorization_uri)
        # will cause an error.
        # https://docs.snowflake.com/user-guide/oauth-custom#query-parameters
        params: dict[str, str] = {
            "scope": config["scope"],
            "response_type": "code",
            "state": encode_oauth2_state(state),
            "redirect_uri": config["redirect_uri"],
            "client_id": config["id"],
        }

        # Add PKCE parameters (RFC 7636) if code_verifier is provided
        if code_verifier:
            params["code_challenge"] = generate_code_challenge(code_verifier)
            params["code_challenge_method"] = "S256"

        return parse.urljoin(uri, "?" + parse.urlencode(params))

    @staticmethod
    def get_extra_params(
        database: Database, source: QuerySource | None = None
    ) -> dict[str, Any]:
        """
        Add a user agent to be used in the requests.
        """
        extra: dict[str, Any] = BaseEngineSpec.get_extra_params(database)
        engine_params: dict[str, Any] = extra.setdefault("engine_params", {})
        connect_args: dict[str, Any] = engine_params.setdefault("connect_args", {})
        user_agent = get_user_agent(database, source)

        connect_args.setdefault("application", user_agent)

        return extra

    @classmethod
    def get_catalog_for_connection(
        cls,
        database: "Database",
        uri: URL,
        catalog: str | None,
    ) -> str | None:
        """Prefer an existing physical catalog over an old saved URI alias."""
        uri_catalog = uri.database.split("/", 1)[0]
        # Only ambiguous URI aliases require a listing. Listing itself opens an
        # engine without a catalog override, so it cannot recurse here.
        if catalog and cls._is_legacy_default_catalog(catalog, uri_catalog, set()):
            # Classification must bypass the shared dropdown cache: a newly
            # created physical name, or another user's visibility, can change
            # which database this selection denotes. get_inspector opens under
            # the connecting identity (including impersonation/guest fallback),
            # not a separate service account. Reuse only within this app context.
            if cls._is_legacy_default_catalog(
                catalog, uri_catalog, cls._get_connection_catalogs(database)
            ):
                return None
        return catalog

    @staticmethod
    def _get_connection_catalogs(database: "Database") -> set[str]:
        """
        List physical catalogs under the connecting identity, once per app context.

        A chart query opens an engine to compile and another to execute; an
        uncached listing for each costs two extra Snowflake logins apiece.
        Flask g scopes reuse to a request or a Celery task, never a shared cache.
        """
        from flask import g, has_app_context

        from superset.utils.core import get_username

        if database.id is None or not has_app_context():
            return database.get_all_catalog_names(cache=False)
        listings = g.setdefault("_snowflake_connection_catalogs", {})
        key = (database.id, get_username())
        if key not in listings:
            listings[key] = database.get_all_catalog_names(cache=False)
        return listings[key]

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: Optional[str] = None,
        schema: Optional[str] = None,
    ) -> tuple[URL, dict[str, Any]]:
        if "/" in uri.database:
            current_catalog, current_schema = uri.database.split("/", 1)
        else:
            current_catalog, current_schema = uri.database, None

        if catalog:
            # Catalog arguments are physical names from listings or the resolved
            # default, not SQL identifiers. Quote them before reconnecting so a
            # case-sensitive catalog cannot become a different uppercase one.
            # The driver percent-decodes the database, so encode the quoted name.
            current_catalog = parse.quote(
                '"' + catalog.replace('"', '""') + '"',
                safe='"',
            )

        adjusted_database = "/".join(
            [
                current_catalog,
                schema or current_schema or "",
            ]
        ).rstrip("/")

        uri = uri.set(database=adjusted_database)
        if "%" in current_catalog:
            # snowflake-sqlalchemy 1.x only decodes the database when a schema
            # path is present, and 2.x does not decode it at all. SQLAlchemy
            # applies connect_args after dialect URL args, so pass the decoded
            # name explicitly rather than depend on either behavior.
            connect_args = {
                **connect_args,
                "database": parse.unquote_plus(current_catalog),
            }

        return uri, connect_args

    @classmethod
    def get_schema_from_engine_params(
        cls,
        sqlalchemy_uri: URL,
        connect_args: dict[str, Any],
    ) -> Optional[str]:
        """
        Return the configured schema.
        """
        if not sqlalchemy_uri.database:
            return None

        database = sqlalchemy_uri.database.strip("/")

        if "/" not in database:
            return None

        return parse.unquote(database.split("/")[1])

    @classmethod
    def get_default_catalog(cls, database: "Database") -> str:
        """
        Return the default catalog.
        """
        # Resolve the URI identifier before it becomes a permission name. Catalog
        # listings already contain physical names, including case-sensitive ones.
        return cls._resolve_catalog_identifier(
            database.url_object.database.split("/")[0]
        )

    @classmethod
    def normalize_catalog(cls, database: "Database", catalog: str) -> str:
        """
        Fold every spelling of the default catalog onto its physical name.

        Snowflake returns unquoted database names in uppercase, while the URI
        may spell the same database in any case, and earlier versions stored the
        URI identifier verbatim. A dataset or import that spells the default
        catalog in another case means the same database. Quoted (case-sensitive)
        names and other catalogs are left as given.
        """
        default_catalog = cls.get_default_catalog(database)
        uri_catalog = database.url_object.database.split("/")[0]
        if cls._resolve_catalog_identifier(catalog) == default_catalog or catalog in {
            uri_catalog,
            parse.unquote(uri_catalog),
        }:
            return default_catalog
        return catalog

    @staticmethod
    def _resolve_catalog_identifier(identifier: str) -> str:
        """
        Resolve a URI catalog identifier to the physical database name.
        """
        catalog = parse.unquote(identifier)
        if catalog.startswith('"') and catalog.endswith('"'):
            return catalog[1:-1].replace('""', '"')
        return catalog.upper()

    @classmethod
    def _is_legacy_default_catalog(
        cls, catalog: str, uri_catalog: str, physical_catalogs: set[str]
    ) -> bool:
        """
        Return True for a catalog stored by earlier versions as the default.

        Those versions stored the URI identifier verbatim (eg, ``sales`` for the
        ``SALES`` database), and connected using it unquoted. Keep the URI
        identifier for them only when it is not an existing physical catalog.
        If both exist, physical identity wins; guessing would cross catalogs.
        """
        return (
            catalog
            in {
                uri_catalog,
                parse.unquote(uri_catalog),
            }
            and catalog != cls._resolve_catalog_identifier(uri_catalog)
            and (catalog not in physical_catalogs)
        )

    @classmethod
    def get_catalog_reference_schema(cls, catalog: str) -> str | None:
        """
        A two-dot name (``db..table``) reads the ``PUBLIC`` schema of the database,
        whatever schema the session is in.
        """
        return "PUBLIC"

    @classmethod
    def get_catalog_names(
        cls,
        database: "Database",
        inspector: Inspector,
    ) -> set[str]:
        """
        Return all catalogs.

        In Snowflake, a catalog is called a "database".

        ``information_schema.databases`` requires the session to have a current
        database. Snowflake doesn't check at login that the URI database can be
        used by the connecting role, so the session may have none (eg, when the
        role can't ``USE`` that database). ``SHOW DATABASES`` works regardless
        of the session's current database.
        """
        with inspector.engine.connect() as conn:
            return {row.name for row in conn.execute(text("SHOW DATABASES"))}

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "DATEADD(S, {col}, '1970-01-01')"

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        return "DATEADD(MS, {col}, '1970-01-01')"

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        return "DATEADD(US, {col}, '1970-01-01')"

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: Optional[dict[str, Any]] = None
    ) -> Optional[str]:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, types.Date):
            return f"TO_DATE('{dttm.date().isoformat()}')"
        if isinstance(sqla_type, types.TIMESTAMP):
            return f"""TO_TIMESTAMP('{dttm.isoformat(timespec="microseconds")}')"""
        if isinstance(sqla_type, types.DateTime):
            return f"""CAST('{dttm.isoformat(timespec="microseconds")}' AS DATETIME)"""
        return None

    @staticmethod
    def mutate_db_for_connection_test(database: "Database") -> None:
        """
        By default, snowflake doesn't validate if the user/role has access to the chosen
        database.

        :param database: instance to be mutated
        """
        extra = json.loads(database.extra or "{}")
        engine_params = extra.get("engine_params", {})
        connect_args = engine_params.get("connect_args", {})
        connect_args["validate_default_parameters"] = True
        engine_params["connect_args"] = connect_args
        extra["engine_params"] = engine_params
        database.extra = json.dumps(extra)

    @classmethod
    def get_cancel_query_id(cls, cursor: Any, query: Query) -> Optional[str]:
        """
        Get Snowflake session ID that will be used to cancel all other running
        queries in the same session.

        :param cursor: Cursor instance in which the query will be executed
        :param query: Query instance
        :return: Snowflake Session ID
        """
        cursor.execute("SELECT CURRENT_SESSION()")
        row = cursor.fetchone()
        return row[0]

    @classmethod
    def cancel_query(cls, cursor: Any, query: Query, cancel_query_id: str) -> bool:
        """
        Cancel query in the underlying database.

        :param cursor: New cursor instance to the db of the query
        :param query: Query instance
        :param cancel_query_id: Snowflake Session ID
        :return: True if query cancelled successfully, False otherwise
        """
        # Validate cancel_query_id to prevent SQL injection
        # Snowflake CURRENT_SESSION() returns an alphanumeric VARCHAR session ID
        if not cls.validate_cancel_query_id(cancel_query_id, r"^[a-zA-Z0-9]+$"):
            return False

        try:
            cursor.execute(f"SELECT SYSTEM$CANCEL_ALL_QUERIES({cancel_query_id})")
        except Exception:  # pylint: disable=broad-except
            return False

        return True

    @classmethod
    def get_allow_cost_estimate(cls, extra: dict[str, Any]) -> bool:
        """Snowflake can estimate query cost with EXPLAIN USING JSON."""
        return True

    @classmethod
    def estimate_statement_cost(
        cls, database: Database, statement: str, cursor: Any
    ) -> dict[str, Any]:
        """
        Return the partitions and bytes Snowflake plans to scan.

        ``EXPLAIN`` compiles the statement without running it, so it needs no
        warehouse, but compilation uses Cloud Services credits. Statements
        Snowflake cannot plan (``SHOW``, DDL) make ``EXPLAIN`` fail. ``USING
        JSON`` returns one row with one column holding the plan, whose
        ``GlobalStats`` sum the pruning estimates over all table scans:
        https://docs.snowflake.com/en/sql-reference/sql/explain
        """
        cursor.execute(f"EXPLAIN USING JSON {statement}")
        row = cursor.fetchone()
        if row is None:
            return {
                "bytes_scanned": None,
                "partitions_scanned": None,
                "partitions_total": None,
            }
        plan = json.loads(row[0])
        stats = plan.get("GlobalStats") if isinstance(plan, dict) else None
        if not isinstance(stats, dict):
            stats = {}
        return {
            "bytes_scanned": stats.get("bytesAssigned"),
            "partitions_scanned": stats.get("partitionsAssigned"),
            "partitions_total": stats.get("partitionsTotal"),
        }

    @classmethod
    def query_cost_formatter(
        cls, raw_cost: list[dict[str, Any]]
    ) -> list[dict[str, str]]:
        """
        Show the scan estimate in readable units.

        SQL Lab renders every key as a column, so the raw numbers are left out;
        callers that need them read ``estimate_query_cost()`` before formatting.
        Every row has the same keys, blank when Snowflake gave no estimate,
        since the result is shown as one table.
        """
        cost = []
        for row in raw_cost:
            scanned = row.get("bytes_scanned")
            assigned = row.get("partitions_scanned")
            total = row.get("partitions_total")
            cost.append(
                {
                    "Bytes scanned": (
                        "" if scanned is None else humanize.naturalsize(scanned)
                    ),
                    "Partitions scanned": (
                        ""
                        if assigned is None or total is None
                        else f"{humanize.intcomma(assigned)} of "
                        f"{humanize.intcomma(total)}"
                    ),
                }
            )
        return cost

    @classmethod
    def build_sqlalchemy_uri(
        cls,
        parameters: SnowflakeParametersType,
        encrypted_extra: Optional[  # pylint: disable=unused-argument
            dict[str, Any]
        ] = None,
    ) -> str:
        # SQLAlchemy 2.0 made URL.__str__() hide the password by default
        # (it rendered in full under 1.4); render_as_string(hide_password=
        # False) is required here since this URI is stored/used to actually
        # connect, not just displayed.
        return URL.create(
            "snowflake",
            username=parameters.get("username"),
            password=(
                None
                if parameters.get("auth_method") == AUTH_METHOD_KEYPAIR
                else parameters.get("password")
            ),
            host=parameters.get("account"),
            database=parameters.get("database"),
            query={
                "role": parameters.get("role"),
                "warehouse": parameters.get("warehouse"),
            },
        ).render_as_string(hide_password=False)

    @classmethod
    def get_parameters_from_uri(
        cls,
        uri: str,
        encrypted_extra: Optional[dict[str, Any]] = None,
    ) -> Any:
        url = make_url_safe(uri)
        query = dict(url.query.items())
        parameters: dict[str, Any] = {
            "username": url.username,
            "password": url.password,
            "account": url.host,
            "database": url.database,
            "role": query.get("role"),
            "warehouse": query.get("warehouse"),
        }
        if encrypted_extra is None:
            return parameters

        if encrypted_extra.get("auth_method") == AUTH_METHOD_KEYPAIR:
            # stored secrets are reported as the mask, whatever the caller passed
            auth_params = encrypted_extra.get("auth_params") or {}
            parameters.pop("password")
            parameters["auth_method"] = AUTH_METHOD_KEYPAIR
            for name in ("privatekey_body", "privatekey_pass"):
                if auth_params.get(name):
                    parameters[name] = PASSWORD_MASK
            if not auth_params.get("privatekey_body") and auth_params.get(
                "privatekey_path"
            ):
                # informational: a path is not a secret and is already part of the
                # masked encrypted extra returned by the same endpoints
                parameters["privatekey_path"] = auth_params["privatekey_path"]
        else:
            parameters["auth_method"] = AUTH_METHOD_PASSWORD
        return parameters

    @classmethod
    def get_auth_methods(cls) -> list[DatabaseAuthMethod]:
        return [
            {
                "id": AUTH_METHOD_PASSWORD,
                "label": __("Password"),
                "fields": ["password"],
            },
            {
                "id": AUTH_METHOD_KEYPAIR,
                "label": __("Key pair"),
                "fields": ["privatekey_body", "privatekey_pass"],
            },
        ]

    @classmethod
    def encrypted_extra_hints(
        cls, encrypted_extra: str | None, length: int
    ) -> list[dict[str, Any]]:
        """
        Hints for the sensitive fields, without a preview of private key material.

        The private key and its passphrase are still listed, but never carry a
        suffix.
        """
        return [
            {**hint, "suffix": None} if hint["path"] in UNPREVIEWED_FIELDS else hint
            for hint in super().encrypted_extra_hints(encrypted_extra, length)
        ]

    @classmethod
    def get_encrypted_extra_from_parameters(
        cls,
        parameters: dict[str, Any],
        encrypted_extra: dict[str, Any],
        stored_encrypted_extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Store the key pair credentials of the form in ``encrypted_extra``.

        Choosing the password method removes key pair settings a previous save left
        behind; authenticators stored by other means are left alone, as are
        requests that do not name a method.

        A connection whose key is read from a server file (``privatekey_path``)
        keeps using the stored path when no key is pasted. Only the stored path is
        used: a path in the request, in ``parameters`` or in ``encrypted_extra``, is
        never read. Pasting a key replaces the stored path.
        """
        method = parameters.get("auth_method")
        result = dict(encrypted_extra)
        if method == AUTH_METHOD_KEYPAIR:
            auth_params: dict[str, Any]
            if parameters.get("privatekey_body"):
                auth_params = {"privatekey_body": parameters["privatekey_body"]}
            elif stored_path := cls._stored_key_path(stored_encrypted_extra):
                auth_params = {"privatekey_path": stored_path}
            else:
                raise ValidationError(
                    {
                        "privatekey_body": [
                            str(fields.Field.default_error_messages["required"])
                        ]
                    }
                )
            if parameters.get("privatekey_pass"):
                auth_params["privatekey_pass"] = parameters["privatekey_pass"]
            result["auth_method"] = AUTH_METHOD_KEYPAIR
            result["auth_params"] = auth_params
        elif (
            method == AUTH_METHOD_PASSWORD
            and result.get("auth_method") == AUTH_METHOD_KEYPAIR
        ):
            del result["auth_method"]
            result.pop("auth_params", None)
        return result

    @classmethod
    def reuses_stored_credentials(
        cls,
        parameters: dict[str, Any],
        stored_encrypted_extra: dict[str, Any] | None,
    ) -> bool:
        """A key pair request without a key that relies on the stored key file."""
        return (
            parameters.get("auth_method") == AUTH_METHOD_KEYPAIR
            and not parameters.get("privatekey_body")
            and cls._stored_key_path(stored_encrypted_extra) is not None
        )

    @staticmethod
    def _stored_key_path(stored_encrypted_extra: dict[str, Any] | None) -> str | None:
        """The key file path of a stored key pair connection that has no pasted key."""
        if not stored_encrypted_extra:
            return None
        if stored_encrypted_extra.get("auth_method") != AUTH_METHOD_KEYPAIR:
            return None
        auth_params = stored_encrypted_extra.get("auth_params") or {}
        if auth_params.get("privatekey_body"):
            return None
        path = auth_params.get("privatekey_path")
        return path if isinstance(path, str) and path else None

    @classmethod
    def validate_parameters(
        cls, properties: BasicPropertiesType
    ) -> list[SupersetError]:
        errors: list[SupersetError] = []
        parameters = properties.get("parameters", {})
        method = str(parameters.get("auth_method") or AUTH_METHOD_PASSWORD)
        required = {
            "warehouse",
            "username",
            "database",
            "account",
            "role",
            *SnowflakeParametersSchema.required_by_auth_method.get(method, ()),
        }
        present = {key for key in parameters if parameters.get(key, ())}

        if missing := sorted(required - present):
            errors.append(
                SupersetError(
                    message=f"One or more parameters are missing: {', '.join(missing)}",
                    error_type=SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR,
                    level=ErrorLevel.WARNING,
                    extra={"missing": missing},
                ),
            )
        return errors

    @classmethod
    def parameters_json_schema(cls) -> Any:
        """
        Return configuration parameters as OpenAPI.

        Delegates rather than inheriting: this spec is not a ``BasicParametersMixin``
        user -- its ``build_sqlalchemy_uri`` takes ``SnowflakeParametersType``, which
        the mixin's signature does not admit -- but it needs the same schema,
        including the ``x-encrypted-extra`` tagging and the embedded-credential
        gating.
        """
        return build_parameters_json_schema(cls)

    @classmethod
    def update_params_from_encrypted_extra(
        cls,
        database: "Database",
        params: dict[str, Any],
    ) -> None:
        # To use OAuth authentication, a database connection must first be created using
        # another authenticator (typically key-pair authentication)
        # with “Impersonate logged in user” enabled.
        # Key-pair authentication is used for connection tests,
        # while OAuth authentication is used when executing actual queries,
        # such as in SQL Lab or dashboards.
        # Therefore, when using OAuth authentication, the key-pair authentication
        # settings are not loaded, and the connection is established using OAuth only.
        connect_args: dict[str, Any] = params.get("connect_args") or {}
        if connect_args.get("authenticator") == "oauth":
            return

        # The guest path skips impersonation, leaving `authenticator` unset, so the
        # check above does not catch it. Its credential has already been applied by
        # `apply_embedded_credentials`; return before the connection's own
        # `auth_params` can be layered on top of it.
        if database.embedded_fallback_applies():
            return

        if not database.encrypted_extra:
            return
        try:
            encrypted_extra = json.loads(database.encrypted_extra)
        except json.JSONDecodeError as ex:
            logger.error(ex, exc_info=True)
            raise
        auth_method = encrypted_extra.get("auth_method", None)
        auth_params = encrypted_extra.get("auth_params", {})
        if not auth_method:
            return
        connect_args = params.setdefault("connect_args", {})
        if handler := cls.auth_method_handlers.get(auth_method):
            handler(auth_params, connect_args)
        else:
            allowed_extra_auths = app.config["ALLOWED_EXTRA_AUTHENTICATIONS"].get(
                "snowflake", {}
            )
            if auth_method in allowed_extra_auths:
                snowflake_auth = allowed_extra_auths.get(auth_method)
            else:
                raise ValueError(
                    f"For security reason, custom authentication '{auth_method}' "
                    f"must be listed in 'ALLOWED_EXTRA_AUTHENTICATIONS' config"
                )
            connect_args["auth"] = snowflake_auth(**auth_params)

    @staticmethod
    def _load_private_key(auth_params: dict[str, Any]) -> bytes:
        """Convert a PEM private key into the bytes required by Snowflake."""
        if privatekey_body := auth_params.get("privatekey_body"):
            key = privatekey_body.encode()
        else:
            with open(auth_params["privatekey_path"], "rb") as key_file:
                key = key_file.read()

        privatekey_pass = auth_params.get("privatekey_pass")
        password = privatekey_pass.encode() if privatekey_pass else None
        private_key = serialization.load_pem_private_key(
            key,
            password=password,
            backend=default_backend(),
        )
        return private_key.private_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
