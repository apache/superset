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

import re
from collections.abc import Callable
from datetime import datetime
from re import Pattern
from typing import Any, TYPE_CHECKING, TypedDict

import sqlalchemy as sa
from apispec import APISpec
from apispec.ext.marshmallow import MarshmallowPlugin
from flask import current_app as app
from flask_babel import gettext as __, lazy_gettext as _
from marshmallow import fields, Schema
from sqlalchemy import text, types
from sqlalchemy.dialects import registry
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import URL
from sqlalchemy.sql.elements import ColumnElement

from superset.constants import TimeGrain
from superset.databases.utils import (
    make_url_safe,
)
from superset.db_engine_specs.base import BaseEngineSpec, DatabaseCategory
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.utils.core import GenericDataType, get_user_agent, QuerySource

if TYPE_CHECKING:
    from superset.models.core import Database

# Resolve plain ``duckdb://`` URIs to the duckdb-sqlalchemy dialect. Explicit
# registrations take precedence over ``sqlalchemy.dialects`` entry points, so
# this wins even if another package also advertises a ``duckdb`` dialect.
# ``duckdb+duckdb_engine://`` URLs never worked with the duckdb-engine driver,
# which only exposed the ``duckdb://`` entry point.
registry.register("duckdb", "duckdb_sqlalchemy", "Dialect")


COLUMN_DOES_NOT_EXIST_REGEX = re.compile("no such column: (?P<column_name>.+)")
# A statement starting with CONNECT or DISCONNECT was run in a proxied Quack
# session. The dialect has already routed the session to the Quack server with
# CONNECT and manages that routing itself, so it rejects any attempt to route out
# of it. See the Quack docs on routing a session with CONNECT:
# https://duckdb.org/docs/2.0/quack/overview.html#routing-a-session-with-connect
QUACK_SESSION_CHANGE_REGEX = re.compile(
    "The Quack dialect manages CONNECT and DISCONNECT"
)
# The SSL certificate presented by the Quack server could not be verified, most
# often because it is self-signed. Pinning the certificate with ssl_fingerprint in
# the connection URL fixes it.
QUACK_CERTIFICATE_REGEX = re.compile(
    "SSL peer certificate or SSH remote key was not OK"
)
# The connection URL sets disable_ssl=true, so the client connects over plain
# HTTP, but the Quack server has SSL enabled and returns nothing. Removing
# disable_ssl=true from the URL fixes it.
QUACK_SERVER_REQUIRES_SSL_REGEX = re.compile("Server returned nothing")
# The client is trying to connect over SSL, but the Quack server does not have SSL
# enabled. disable_ssl defaults to false, so this happens whenever the connection
# URL does not set disable_ssl=true against a server without SSL. Adding
# disable_ssl=true to the URL fixes it.
QUACK_SERVER_WITHOUT_SSL_REGEX = re.compile("SSL connect error")
# The Quack server could not be reached at all, for example because it is shut
# down or the host or port in the connection URL is wrong. The driver's error
# names the server's host and port, which the message shown to the user leaves
# out. Matching the whole phrase keeps it from matching the SSL errors above.
QUACK_SERVER_UNREACHABLE_REGEX = re.compile(
    "Failed to send message: IO Error: Could not connect to server"
)
# The token in the connection URL (the password part) is not accepted by the Quack
# server. Correcting the password in the URL fixes it.
QUACK_AUTHENTICATION_REGEX = re.compile("Authentication failed")
# The Quack server's authorization function refused a statement, for example to
# block UPDATE and DELETE. The reason is the server's own error text, passed
# through to the user. When the function raises an error, the text after
# "Authorization callback failed: " is that error. When it returns false or NULL,
# the server only says "Authorization failed", which becomes the reason. The fix
# is on the server, in its authorization function.
QUACK_AUTHORIZATION_REGEX = re.compile(
    "(?:Authorization callback failed: (?:Invalid Input Error: )?"
    "|(?=Authorization failed))(?P<reason>.+)"
)
DEFAULT_ACCESS_TOKEN_URL = (
    "https://app.motherduck.com/token-request?appName=Superset&close=y"  # noqa: S105
)


# schema for adding a database by providing parameters instead of the
# full SQLAlchemy URI
class DuckDBParametersSchema(Schema):
    access_token = fields.String(
        allow_none=True,
        metadata={"description": __("MotherDuck token")},
        load_default=DEFAULT_ACCESS_TOKEN_URL,
    )
    database = fields.String(
        required=False, metadata={"description": __("Database name")}
    )
    query = fields.Dict(
        keys=fields.Str(),
        values=fields.Raw(),
        metadata={"description": __("Additional parameters")},
    )


class DuckDBParametersType(TypedDict, total=False):
    access_token: str | None
    database: str
    query: dict[str, Any]


class DuckDBPropertiesType(TypedDict):
    parameters: DuckDBParametersType


class DuckDBParametersMixin:
    """
    Mixin for configuring DB engine specs via a dictionary.

    With this mixin the SQLAlchemy engine can be configured through
    individual parameters, instead of the full SQLAlchemy URI. This
    mixin is for DuckDB:

        duckdb:///file_path[?key=value&key=value...]
        duckdb:///md:database[?key=value&key=value...]

    """

    engine = "duckdb"

    # schema describing the parameters used to configure the DB
    parameters_schema = DuckDBParametersSchema()

    # recommended driver name for the DB engine spec
    default_driver = ""

    # query parameter to enable encryption in the database connection
    # for Postgres this would be `{"sslmode": "verify-ca"}`, eg.
    encryption_parameters: dict[str, str] = {}

    @staticmethod
    def _is_motherduck(database: str) -> bool:
        return "md:" in database

    @classmethod
    def build_sqlalchemy_uri(  # pylint: disable=unused-argument
        cls,
        parameters: DuckDBParametersType,
        encrypted_extra: dict[str, str] | None = None,
    ) -> str:
        """
        Build SQLAlchemy URI for connecting to a DuckDB database.
        If an access token is specified, return a URI to connect to a MotherDuck database.
        """  # noqa: E501
        if parameters is None:
            parameters = {}
        query = parameters.get("query", {})
        database = parameters.get("database", ":memory:")
        token = parameters.get("access_token")

        if cls._is_motherduck(database) or (
            token and token != DEFAULT_ACCESS_TOKEN_URL
        ):
            return MotherDuckEngineSpec.build_sqlalchemy_uri(parameters)

        # SQLAlchemy 2.0 made URL a strict NamedTuple - the raw URL(...)
        # constructor now requires username/password/host/port to be passed
        # explicitly (they used to default to None). URL.create() keeps
        # those optional, matching the pre-2.0 URL(...) behavior used here.
        return str(URL.create(drivername=cls.engine, database=database, query=query))

    @classmethod
    def get_parameters_from_uri(  # pylint: disable=unused-argument
        cls, uri: str, encrypted_extra: dict[str, Any] | None = None
    ) -> DuckDBParametersType:
        url = make_url_safe(uri)
        query = {
            key: value
            for (key, value) in url.query.items()
            if (key, value) not in cls.encryption_parameters.items()
        }
        access_token = query.pop("motherduck_token", "")
        return {
            "access_token": access_token,
            "database": url.database,
            "query": query,
        }

    @classmethod
    def validate_parameters(
        cls, properties: DuckDBPropertiesType
    ) -> list[SupersetError]:
        """
        Validates any number of parameters, for progressive validation.
        """
        errors: list[SupersetError] = []

        parameters = properties.get("parameters", {})
        if cls._is_motherduck(parameters.get("database", "")):
            required = {"access_token"}
        else:
            required = set()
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
        """
        if not cls.parameters_schema:
            return None

        spec = APISpec(
            title="Database Parameters",
            version="1.0.0",
            openapi_version="3.0.2",
            plugins=[MarshmallowPlugin()],
        )
        spec.components.schema(cls.__name__, schema=cls.parameters_schema)
        return spec.to_dict()["components"]["schemas"][cls.__name__]


class DuckDBEngineSpec(DuckDBParametersMixin, BaseEngineSpec):
    engine = "duckdb"
    engine_name = "DuckDB"
    default_driver = "duckdb_sqlalchemy"
    default_driver_aliases: tuple[str, ...] = ("duckdb_engine",)

    sqlalchemy_uri_placeholder = "duckdb:////path/to/duck.db"
    supports_multivalues_insert = True

    # Verified against a live duckdb instance (in-process, no server needed),
    # including under GROUPING SETS: the grand total correctly reflects every
    # row, not an aggregate-of-aggregates. STDDEV_SAMP/VAR_SAMP values match
    # postgres/mysql exactly for the same inputs; MEDIAN matches postgres
    # (mysql has no native MEDIAN to compare against). Inherited by
    # MotherDuckEngineSpec.
    _extended_aggregations: dict[str, Callable[[ColumnElement], ColumnElement]] = {
        "MEDIAN": sa.func.median,
        "STDDEV_SAMP": sa.func.stddev_samp,
        "VAR_SAMP": sa.func.var_samp,
    }

    metadata = {
        "description": (
            "DuckDB is an in-process OLAP database designed for fast "
            "analytical queries on local data. Supports CSV, Parquet, JSON, "
            "and many other file formats."
        ),
        "logo": "duckdb.png",
        "homepage_url": "https://duckdb.org/",
        "categories": [
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.OPEN_SOURCE,
        ],
        "pypi_packages": ["duckdb", "duckdb-sqlalchemy"],
        "connection_string": "duckdb:////path/to/duck.db",
        "drivers": [
            {
                "name": "duckdb-sqlalchemy",
                "pypi_package": "duckdb-sqlalchemy",
                "connection_string": "duckdb:////path/to/duck.db",
                "is_recommended": True,
            },
        ],
        "notes": (
            "DuckDB supports both local file and in-memory databases. "
            "Use `:memory:` for in-memory database."
        ),
        "compatible_databases": [
            {
                "name": "MotherDuck",
                "description": (
                    "MotherDuck is a serverless cloud analytics platform "
                    "built on DuckDB, offering collaborative data sharing "
                    "and cloud-native scalability."
                ),
                "logo": "motherduck.png",
                "homepage_url": "https://motherduck.com/",
                "pypi_packages": ["duckdb", "duckdb-sqlalchemy"],
                "connection_string": "duckdb:///md:{database}?motherduck_token={token}",
                "parameters": {
                    "database": "MotherDuck database name",
                    "motherduck_token": "Service token from MotherDuck dashboard",
                },
                "notes": "Cloud-hosted DuckDB with collaboration features.",
                "categories": [DatabaseCategory.HOSTED_OPEN_SOURCE],
            },
        ],
    }

    # DuckDB-specific column type mappings to ensure float/double types are recognized
    column_type_mappings = (
        (
            re.compile(r"^hugeint", re.IGNORECASE),
            types.BigInteger(),
            GenericDataType.NUMERIC,
        ),
        (
            re.compile(r"^ubigint", re.IGNORECASE),
            types.BigInteger(),
            GenericDataType.NUMERIC,
        ),
        (
            re.compile(r"^uinteger", re.IGNORECASE),
            types.Integer(),
            GenericDataType.NUMERIC,
        ),
        (
            re.compile(r"^usmallint", re.IGNORECASE),
            types.SmallInteger(),
            GenericDataType.NUMERIC,
        ),
        (
            re.compile(r"^utinyint", re.IGNORECASE),
            types.SmallInteger(),
            GenericDataType.NUMERIC,
        ),
    )

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "DATE_TRUNC('second', {col})",
        TimeGrain.MINUTE: "DATE_TRUNC('minute', {col})",
        TimeGrain.FIVE_MINUTES: "TIME_BUCKET(INTERVAL 5 MINUTE, {col})",
        TimeGrain.TEN_MINUTES: "TIME_BUCKET(INTERVAL 10 MINUTE, {col})",
        TimeGrain.FIFTEEN_MINUTES: "TIME_BUCKET(INTERVAL 15 MINUTE, {col})",
        TimeGrain.THIRTY_MINUTES: "TIME_BUCKET(INTERVAL 30 MINUTE, {col})",
        TimeGrain.HOUR: "DATE_TRUNC('hour', {col})",
        TimeGrain.DAY: "DATE_TRUNC('day', {col})",
        TimeGrain.WEEK: "DATE_TRUNC('week', {col})",
        TimeGrain.MONTH: "DATE_TRUNC('month', {col})",
        TimeGrain.QUARTER: "DATE_TRUNC('quarter', {col})",
        TimeGrain.YEAR: "DATE_TRUNC('year', {col})",
    }

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        COLUMN_DOES_NOT_EXIST_REGEX: (
            __('We can\'t seem to resolve the column "%(column_name)s"'),
            SupersetErrorType.COLUMN_DOES_NOT_EXIST_ERROR,
            {},
        ),
    }

    @classmethod
    def supports_backend(cls, backend: str, driver: str | None = None) -> bool:
        """Reject the Quack driver, which QuackEngineSpec handles."""
        return driver != "quack" and super().supports_backend(backend, driver)

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "(TIMESTAMP 'epoch' + to_seconds({col}))"

    @classmethod
    def year_to_dttm(cls) -> str:
        # ``DATE_TRUNC`` has no overload taking a bare integer, float or
        # text year, so a ``%Y`` column (e.g. ``year`` on the
        # ``video_game_sales`` example dataset) failed every grained query.
        # ``MAKE_TIMESTAMP`` propagates NULL, so a missing year stays NULL,
        # and it keeps the value a timestamp for every grain: ``MAKE_DATE``
        # returns a date, which the sub-day ``TIME_BUCKET`` grains preserve
        # as a date instead of a timestamp. Only the first four
        # characters are read, matching the Postgres conversion, so
        # integer, float and text years (including ``2024.0`` and
        # season-style ``2014-15``) and an untyped calculated column
        # returning a date all read the same way.
        return (
            "MAKE_TIMESTAMP(CAST(LEFT(CAST({col} AS TEXT), 4) AS INTEGER), "
            "1, 1, 0, 0, 0)"
        )

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: dict[str, Any] | None = None
    ) -> str | None:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, (types.String, types.DateTime)):
            return f"""'{dttm.isoformat(sep=" ", timespec="microseconds")}'"""
        return None

    @classmethod
    def get_table_names(
        cls, database: Database, inspector: Inspector, schema: str | None
    ) -> set[str]:
        return set(inspector.get_table_names(schema))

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
        config: dict[str, Any] = connect_args.setdefault("config", {})
        custom_user_agent = config.pop("custom_user_agent", "")
        delim = " " if custom_user_agent else ""
        user_agent = get_user_agent(database, source)
        user_agent = user_agent.replace(" ", "-").lower()
        version_string = app.config["VERSION_STRING"]
        user_agent = f"{user_agent}/{version_string}{delim}{custom_user_agent}"
        config.setdefault("custom_user_agent", user_agent)

        return extra

    @classmethod
    def impersonate_user(
        cls,
        database: Database,
        username: str | None,
        user_token: str | None,
        url: URL,
        engine_kwargs: dict[str, Any],
    ) -> tuple[URL, dict[str, Any]]:
        # The DuckDB dialect rejects a username in the URL, so it must never
        # survive: neither the one the base implementation sets (hence never
        # calling it) nor one already configured in the SQLAlchemy URI.
        url = url._replace(username=None)

        # Local DuckDB has no user concept. Note that md: databases also
        # resolve to this spec (spec lookup is by backend name only, and
        # MotherDuck shares the duckdb:// scheme).
        if username is None or not (url.database or "").startswith("md:"):
            return url, engine_kwargs

        # Identify the logged-in user to MotherDuck for per-user session
        # attribution. The parameter is embedded in the md: path rather than
        # the SQLAlchemy URL query: the setting must reach MotherDuck at
        # connection initialization, and duckdb-engine applies unknown URL
        # query parameters via SET after connecting, which is rejected.
        # MotherDuck reads path parameter values literally (no URL decoding),
        # so only the characters structural to the path are escaped.
        session_name = (
            username.replace("%", "%25").replace("&", "%26").replace("=", "%3D")
        )
        # The impersonated user replaces any session_name configured in the path.
        base, _, params = url.database.partition("?")
        kept = [p for p in params.split("&") if p and not p.startswith("session_name=")]
        query = "&".join([*kept, f"session_name={session_name}"])
        url = url.set(database=f"{base}?{query}")

        return url, engine_kwargs


class QuackParametersSchema(Schema):
    """Connection form fields for a remote DuckDB Quack server."""

    host = fields.String(
        required=True, metadata={"description": __("Host name of the Quack server")}
    )
    port = fields.Integer(
        required=True,
        metadata={"description": __("Port the Quack server listens on")},
    )
    password = fields.String(
        required=True,
        allow_none=True,
        metadata={"description": __("Token the Quack server was started with")},
    )
    database = fields.String(
        required=False,
        allow_none=True,
        metadata={"description": __("Database (catalog) on the server to use")},
    )
    query = fields.Dict(
        keys=fields.Str(),
        values=fields.Raw(),
        metadata={"description": __("Additional parameters")},
    )


class QuackParametersType(TypedDict, total=False):
    host: str
    port: int
    password: str | None
    database: str
    query: dict[str, Any]


class QuackEngineSpec(DuckDBEngineSpec):
    """
    Picks up `duckdb+quack://` URIs, which handle proxied Quack sessions to a
    remote DuckDB Quack server.
    """

    parameters_schema = QuackParametersSchema()

    @classmethod
    def build_sqlalchemy_uri(  # type: ignore[override]  # pylint: disable=unused-argument
        cls,
        parameters: QuackParametersType,
        encrypted_extra: dict[str, str] | None = None,
    ) -> str:
        """
        Build `duckdb+quack://:{token}@{host}:{port}/{database}?{query}`.

        The token goes in the password slot with an empty user name. The password is
        rendered in full: `str(url)` would mask it as `***`.
        """
        return URL.create(
            drivername="duckdb+quack",
            username="",
            password=parameters.get("password"),
            host=parameters.get("host"),
            port=parameters.get("port"),
            database=parameters.get("database"),
            query=parameters.get("query", {}).copy(),
        ).render_as_string(hide_password=False)

    @classmethod
    def get_parameters_from_uri(  # type: ignore[override]  # pylint: disable=unused-argument
        cls, uri: str, encrypted_extra: dict[str, Any] | None = None
    ) -> QuackParametersType:
        """
        Split a `duckdb+quack://` URI back into the form's fields, so that editing a
        saved connection fills the form in again.
        """
        url = make_url_safe(uri)
        return {
            "host": url.host,
            "port": url.port,
            "password": url.password,
            "database": url.database,
            "query": dict(url.query),
        }

    @classmethod
    def validate_parameters(  # type: ignore[override]
        cls, properties: dict[str, Any]
    ) -> list[SupersetError]:
        """
        Report the required fields (`host`, `port` and `password`) still missing, for
        progressive validation as the form is filled in.
        """
        parameters = properties.get("parameters", {})
        required = {"host", "port", "password"}
        present = {key for key in parameters if parameters.get(key, ())}

        if missing := sorted(required - present):
            return [
                SupersetError(
                    message=f"One or more parameters are missing: {', '.join(missing)}",
                    error_type=SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR,
                    level=ErrorLevel.WARNING,
                    extra={"missing": missing},
                )
            ]

        return []

    engine_name = "DuckDB (Quack)"
    drivers = {"quack": "DuckDB over the Quack protocol"}
    default_driver = "quack"

    metadata = {
        "description": (
            "Quack is DuckDB's client-server protocol. Superset connects to a "
            "remote DuckDB server over Quack, so queries run on the server "
            "instead of in the Superset process."
        ),
        "logo": DuckDBEngineSpec.metadata["logo"],
        "homepage_url": DuckDBEngineSpec.metadata["homepage_url"],
        "docs_url": "https://duckdb.org/docs/current/core_extensions/quack",
        "categories": DuckDBEngineSpec.metadata["categories"],
        "pypi_packages": DuckDBEngineSpec.metadata["pypi_packages"],
        "version_requirements": "duckdb-sqlalchemy>=2.0.1.4",
        "connection_string": "duckdb+quack://:{token}@{host}:{port}/{database}",
        "parameters": {
            "token": "Token the Quack server was started with (the URL password)",
            "host": "Host name of the Quack server",
            "port": "Port the Quack server listens on",
            "database": "Database (catalog) on the server to use",
        },
        "drivers": [
            {
                "name": "duckdb-sqlalchemy",
                "pypi_package": "duckdb-sqlalchemy",
                "connection_string": (
                    "duckdb+quack://:{token}@{host}:{port}/{database}"
                ),
                "is_recommended": True,
            },
        ],
        "ssl_configuration": {
            "disable_ssl": (
                "Add disable_ssl=true to the connection URL when the server "
                "does not have SSL enabled."
            ),
            "self_signed_certificate": (
                "Add the certificate's fingerprint to the connection URL as "
                "ssl_fingerprint when the server uses a self-signed certificate."
            ),
        },
    }
    sqlalchemy_uri_placeholder = "duckdb+quack://:token@host:port/database"

    supports_catalog = True
    supports_dynamic_catalog = True
    supports_cross_catalog_queries = True

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        **DuckDBEngineSpec.custom_errors,
        QUACK_SESSION_CHANGE_REGEX: (
            _("CONNECT and DISCONNECT can not be used in a proxied Quack session."),
            SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            {},
        ),
        QUACK_CERTIFICATE_REGEX: (
            _(
                "The Quack server's SSL certificate could not be verified. If it is "
                "self-signed, add its fingerprint to the connection URL as "
                "ssl_fingerprint."
            ),  # QUACK_CERTIFICATE_MESSAGE
            SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            {},
        ),
        QUACK_SERVER_REQUIRES_SSL_REGEX: (
            _(
                "The Quack server did not accept an unencrypted connection. If it has "
                "SSL "
                "enabled, remove disable_ssl=true from the connection URL."
            ),  # QUACK_SERVER_REQUIRES_SSL_MESSAGE
            SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            {},
        ),
        QUACK_SERVER_WITHOUT_SSL_REGEX: (
            _(
                "Could not establish an SSL connection to the Quack server. If it does "
                "not "
                "have SSL enabled, add disable_ssl=true to the connection URL."
            ),  # QUACK_SERVER_WITHOUT_SSL_MESSAGE
            SupersetErrorType.GENERIC_DB_ENGINE_ERROR,
            {},
        ),
        QUACK_SERVER_UNREACHABLE_REGEX: (
            _(
                "Could not connect to the Quack server. Check that it is running and "
                "that "
                "the host and port in the connection URL are correct."
            ),  # QUACK_SERVER_UNREACHABLE_MESSAGE
            SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
            {},
        ),
        QUACK_AUTHENTICATION_REGEX: (
            _(
                "The Quack token is not valid. Check the password in the connection "
                "URL."
            ),  # QUACK_INVALID_TOKEN_MESSAGE
            SupersetErrorType.CONNECTION_INVALID_PASSWORD_ERROR,
            {},
        ),
        QUACK_AUTHORIZATION_REGEX: (
            _(
                "Not authorized by the Quack server: %(reason)s"
            ),  # QUACK_AUTHORIZATION_MESSAGE
            SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR,
            {},
        ),
    }

    @classmethod
    def supports_backend(cls, backend: str, driver: str | None = None) -> bool:
        """Skip DuckDBEngineSpec's rejection of `quack`."""
        return super(DuckDBEngineSpec, cls).supports_backend(backend, driver)

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        """Select the catalog through the URL path, which the dialect `USE`s."""
        if catalog:
            uri = uri.set(database=catalog)

        return uri, connect_args

    @classmethod
    def get_default_catalog(cls, database: Database) -> str | None:
        """The catalog in the URL path, or the server's current one without it."""
        if catalog := database.url_object.database:
            return catalog

        with database.get_sqla_engine() as engine, engine.connect() as conn:
            return conn.execute(text("SELECT current_database()")).scalar()

    @classmethod
    def get_catalog_names(
        cls,
        database: Database,
        inspector: Inspector,
    ) -> set[str]:
        """The catalogs attached to the Quack server."""
        with inspector.engine.connect() as conn:
            return {
                catalog
                for (catalog,) in conn.execute(
                    text(
                        "SELECT database_name FROM duckdb_databases()"
                        " WHERE NOT internal"
                    )
                )
            }

    @classmethod
    def get_schema_names(cls, inspector: Inspector) -> set[str]:
        """
        The schemas of the selected catalog, which the inspector is connected to,
        without the catalog.

        The dialect's own listing covers every attached catalog, as
        `<catalog>.<schema>`. The catalog is stored separately, so a schema that
        kept it would be quoted as one identifier next to the catalog in generated
        queries, as in `tpch."tpch.main".lineitem`. Querying the selected
        catalog's schemas directly returns them without the catalog.
        """
        with inspector.engine.connect() as conn:
            return {
                schema
                for (schema,) in conn.execute(
                    text(
                        "SELECT schema_name FROM duckdb_schemas()"
                        " WHERE database_name = current_database()"
                    )
                )
            }


class MotherDuckEngineSpec(DuckDBEngineSpec):
    """MotherDuck cloud analytics platform engine spec."""

    engine = "motherduck"
    engine_name = "MotherDuck"
    engine_aliases: set[str] = {"duckdb"}

    metadata = {
        "description": (
            "MotherDuck is a serverless cloud analytics platform "
            "built on DuckDB. It combines the simplicity of DuckDB with "
            "cloud-scale data sharing and collaboration."
        ),
        "logo": "motherduck.png",
        "homepage_url": "https://motherduck.com/",
        "categories": [
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.CLOUD_DATA_WAREHOUSES,
            DatabaseCategory.HOSTED_OPEN_SOURCE,
        ],
        "pypi_packages": ["duckdb", "duckdb-sqlalchemy"],
        "connection_string": "duckdb:///md:{database}?motherduck_token={token}",
        "parameters": {
            "database": "MotherDuck database name",
            "token": "Service token from MotherDuck dashboard",
        },
        "docs_url": "https://motherduck.com/docs/getting-started/",
        "drivers": [
            {
                "name": "duckdb-sqlalchemy",
                "pypi_package": "duckdb-sqlalchemy",
                "connection_string": (
                    "duckdb:///md:{database}?motherduck_token={token}"
                ),
                "is_recommended": True,
            },
        ],
    }

    supports_catalog = True
    supports_dynamic_catalog = True

    sqlalchemy_uri_placeholder = (
        "duckdb:///md:{database_name}?motherduck_token={SERVICE_TOKEN}"
    )

    @staticmethod
    def _is_motherduck(database: str) -> bool:
        return True

    @classmethod
    def build_sqlalchemy_uri(
        cls,
        parameters: DuckDBParametersType,
        encrypted_extra: dict[str, str] | None = None,
    ) -> str:
        """
        Build SQLAlchemy URI for connecting to a MotherDuck database
        """
        # make a copy so that we don't update the original
        query = parameters.get("query", {}).copy()
        database = parameters.get("database", "")
        token = parameters.get("access_token", "")

        if not database.startswith("md:"):
            database = f"md:{database}"
        if token and token != DEFAULT_ACCESS_TOKEN_URL:
            query["motherduck_token"] = token
        else:
            raise ValueError(
                f"Need MotherDuck token to connect to database '{database}'."
            )

        # SQLAlchemy 2.0 made URL a strict NamedTuple - the raw URL(...)
        # constructor now requires username/password/host/port to be passed
        # explicitly (they used to default to None). URL.create() keeps
        # those optional, matching the pre-2.0 URL(...) behavior used here.
        return str(
            URL.create(
                drivername=DuckDBEngineSpec.engine, database=database, query=query
            )
        )

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        if catalog:
            uri = uri.set(database=f"md:{catalog}")

        return uri, connect_args

    @classmethod
    def get_default_catalog(cls, database: Database) -> str | None:
        return database.url_object.database.split(":", 1)[1]

    @classmethod
    def get_catalog_names(
        cls,
        database: Database,
        inspector: Inspector,
    ) -> set[str]:
        with inspector.engine.connect() as conn:
            return {
                catalog
                for (catalog,) in conn.execute(
                    text("SELECT alias FROM MD_ALL_DATABASES() WHERE is_attached;")
                )
            }
