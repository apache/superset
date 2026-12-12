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
from datetime import datetime
from re import Pattern
from typing import Any, Callable, NamedTuple, TYPE_CHECKING, TypedDict

import sqlalchemy as sa
from apispec import APISpec
from apispec.ext.marshmallow import MarshmallowPlugin
from flask import current_app as app
from flask_babel import gettext as __
from marshmallow import fields, Schema
from sqlalchemy import text, types
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import URL
from sqlalchemy.sql.elements import ColumnElement

from superset.constants import TimeGrain
from superset.databases.utils import make_url_safe
from superset.db_engine_specs.base import BaseEngineSpec, DatabaseCategory
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.utils.core import GenericDataType, get_user_agent, QuerySource

if TYPE_CHECKING:
    from superset.models.core import Database


COLUMN_DOES_NOT_EXIST_REGEX = re.compile("no such column: (?P<column_name>.+)")

# Errors raised by a quack server's authentication and authorization callbacks
# (``quack_authentication_function`` / ``quack_authorization_function``).
QUACK_AUTHENTICATION_FAILED_REGEX = re.compile(r"\bAuthentication failed\b")
QUACK_TOKEN_MISSING_REGEX = re.compile(r"Could not find a Quack authentication token")
QUACK_AUTHORIZATION_FAILED_REGEX = re.compile(r"\bAuthorization failed\b")
QUACK_AUTHORIZATION_CALLBACK_REGEX = re.compile(
    r"Authorization callback failed: (?:[\w ]+ Error: )?(?P<message>[^\n]+)"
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
    default_driver = "duckdb_engine"
    # A spec with no drivers matches every driver of its engine (see
    # supports_backend), which would claim duckdb+quack:// URIs too. Listing
    # duckdb_engine leaves those to DuckDBQuackEngineSpec.
    drivers = {"duckdb_engine": "DuckDB SQLAlchemy driver (duckdb-engine)"}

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
        "pypi_packages": ["duckdb-engine"],
        "connection_string": "duckdb:////path/to/duck.db",
        "drivers": [
            {
                "name": "duckdb-engine",
                "pypi_package": "duckdb-engine",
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
                "pypi_packages": ["duckdb", "duckdb-engine"],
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
    def epoch_to_dttm(cls) -> str:
        return "datetime({col}, 'unixepoch')"

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: dict[str, Any] | None = None
    ) -> str | None:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, (types.String, types.DateTime)):
            return f"""'{dttm.isoformat(sep=" ", timespec="microseconds")}'"""
        return None

    @classmethod
    def register_engine_events(cls, engine: sa.Engine) -> None:
        # duckdb-engine subclasses the psycopg2 PostgreSQL dialect, whose
        # class-level _backslash_escapes default is True. Unlike PostgreSQL,
        # DuckDB never runs the _set_backslash_escapes probe (there is no
        # standard_conforming_strings knob), so every literal compiled with
        # literal_binds doubles its backslashes: a filter value like
        # name\email is rendered as 'name\\email', which DuckDB reads as a
        # literal double backslash and the query silently matches zero rows.
        # DuckDB has no escape character at all, so the flag is simply wrong.
        engine.dialect._backslash_escapes = False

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
        # duckdb-engine passes a username in the URL to connect() as a kwarg
        # that duckdb rejects, so it must never survive: neither the one the
        # base implementation sets (hence never calling it) nor one already
        # configured in the SQLAlchemy URI.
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


# duckdb-engine registers only ``duckdb://``. ``duckdb+quack://`` maps to a
# duckdb-engine subclass that works around quack not forwarding bound values.
# Registered by module path, so duckdb-engine is imported only when a quack
# engine is created.
# We pick a new driver and treat this separate from the original duckdb so as to
# allow for the differences in handling the security profile of remote server
# vs local file system
sa.dialects.registry.register(
    "duckdb.quack", "superset.sql.dialects.duckdb_quack", "DuckDBQuackDialect"
)


class QuackUriParts(NamedTuple):
    """Validated pieces of a ``duckdb+quack://`` URI."""

    host: str
    port: int
    database: str
    alias: str
    attach_options: dict[str, str]


class DuckDBQuackEngineSpec(DuckDBEngineSpec):
    """DuckDB engine spec for ``duckdb+quack://`` URIs (remote DuckDB over quack)."""

    engine_name = "DuckDB (Quack)"
    default_driver = "quack"
    drivers = {"quack": "DuckDB quack remote driver"}

    sqlalchemy_uri_placeholder = "duckdb+quack://:token@host:port/db?alias=remote"

    # Catalogs are the databases on the quack server; the URI database is the
    # default one.
    supports_catalog = True
    supports_dynamic_catalog = True

    default_port = 9494
    default_alias = "remote"

    _identifier_re = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        **DuckDBEngineSpec.custom_errors,
        QUACK_TOKEN_MISSING_REGEX: (
            __("A quack token is required. Give it as the URI password."),
            SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            {},
        ),
        QUACK_AUTHENTICATION_FAILED_REGEX: (
            __("The quack token was rejected."),
            SupersetErrorType.CONNECTION_INVALID_PASSWORD_ERROR,
            {},
        ),
        QUACK_AUTHORIZATION_CALLBACK_REGEX: (
            "%(message)s",
            SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR,
            {},
        ),
        QUACK_AUTHORIZATION_FAILED_REGEX: (
            __("The quack server denied this query."),
            SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR,
            {},
        ),
    }

    @classmethod
    def _render_option_value(cls, value: str) -> str:
        """
        Render a URI query value as an ATTACH option literal.

        Booleans and integers are emitted bare (``DISABLE_SSL true``,
        ``HEARTBEAT_TIMEOUT 30``); everything else is a single-quoted string.
        """
        if value.lower() in {"true", "false"} or value.isdigit():
            return value
        escaped = value.replace("'", "''")
        return f"'{escaped}'"

    @classmethod
    def get_prequeries(
        cls,
        database: Database,
        catalog: str | None = None,
        schema: str | None = None,
        uri: URL | None = None,
    ) -> list[str]:
        """
        Return the statements that route a new connection to the quack server.

        For ``duckdb+quack://:my_token@localhost:9494/tpch?alias=remote``::

            ATTACH 'quack:localhost:9494' AS remote (TOKEN 'my_token');
            CONNECT remote;
            USE "tpch";

        The token goes in the URI password slot, so Superset stores it encrypted
        and masks it like any database password. ``alias`` names the attached
        database; every other query parameter is passed through as an ATTACH
        option (see
        https://duckdb.org/docs/2.0/quack/reference). Host and database are
        required; the port defaults to 9494 and the alias to ``remote``.
        ``USE`` selects ``catalog`` when given, otherwise the URI database.
        Statements from ``DuckDBEngineSpec.get_prequeries`` follow these.
        """
        url = (
            uri if uri is not None else make_url_safe(database.sqlalchemy_uri_decrypted)
        )
        parts = cls._get_uri_parts(url)

        escaped_database = (catalog or parts.database).replace('"', '""')
        return [
            cls._get_attach_query(parts),
            f"CONNECT {parts.alias}",
            f'USE "{escaped_database}"',
            *super().get_prequeries(database, catalog=catalog, schema=schema, uri=uri),
        ]

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        """
        Point the engine at a local in-memory DuckDB.

        The quack host, port, database and query parameters are consumed by
        ``get_prequeries``, which attaches and connects to the remote server on
        every new connection. The dialect only opens the local session.
        """
        uri, connect_args = super().adjust_engine_params(
            uri, connect_args, catalog=catalog, schema=schema
        )
        # ``URL.set`` ignores ``None`` values, so build a fresh URL to drop the
        # credentials, host, port and query.
        return URL.create(drivername=uri.drivername, database=":memory:"), connect_args

    @classmethod
    def get_default_catalog(cls, database: Database) -> str | None:
        """The database named in the URI, e.g. ``tpch``."""
        return make_url_safe(database.sqlalchemy_uri_decrypted).database

    @classmethod
    def get_catalog_names(
        cls,
        database: Database,
        inspector: Inspector,
    ) -> set[str]:
        """Databases on the quack server, excluding DuckDB's internal ones."""
        with inspector.engine.connect() as conn:
            return {
                catalog
                for (catalog,) in conn.execute(
                    text(
                        "SELECT database_name FROM duckdb_databases() "
                        "WHERE NOT internal"
                    )
                )
            }

    @classmethod
    def get_schema_names(cls, inspector: Inspector) -> set[str]:
        """
        Bare schema names in the current catalog.

        The inspector's engine was opened for one catalog (``USE`` in the
        prequeries), so this lists that database's schemas only.
        """
        with inspector.engine.connect() as conn:
            return {
                schema
                for (schema,) in conn.execute(
                    text(
                        "SELECT schema_name FROM duckdb_schemas() "
                        "WHERE database_name = current_database() "
                        "AND schema_name NOT LIKE 'pg\\_%' ESCAPE '\\'"
                    )
                )
            }

    @classmethod
    def _qualify_schema(cls, inspector: Inspector, schema: str | None) -> str | None:
        """
        Prefix a bare schema with the current catalog (``main`` -> ``tpch.main``).

        duckdb-engine filters a bare schema by name only, across every database
        on the server; qualifying it limits reflection to the current catalog.
        """
        if schema is None or "." in schema:
            return schema
        with inspector.engine.connect() as conn:
            catalog = conn.execute(text("SELECT current_database()")).scalar()
        return f"{catalog}.{schema}"

    @classmethod
    def get_table_names(
        cls,
        database: Database,
        inspector: Inspector,
        schema: str | None,
    ) -> set[str]:
        return super().get_table_names(
            database, inspector, cls._qualify_schema(inspector, schema)
        )

    @classmethod
    def get_view_names(
        cls,
        database: Database,
        inspector: Inspector,
        schema: str | None,
    ) -> set[str]:
        return super().get_view_names(
            database, inspector, cls._qualify_schema(inspector, schema)
        )

    @classmethod
    def _get_uri_parts(cls, uri: URL) -> QuackUriParts:
        """
        Validate a ``duckdb+quack://`` URI and split it into the parts the
        prequeries need.

        Host and database are required; the port defaults to 9494 and the alias
        to ``remote``. The URI password, when set, becomes the ``TOKEN`` option.
        Every query parameter other than ``alias`` becomes an ATTACH option.
        """
        if not uri.host:
            raise ValueError("A quack URI requires a host")
        if not uri.database:
            raise ValueError("A quack URI requires a database")

        query = dict(uri.query)

        alias = query.pop("alias", cls.default_alias)
        if not isinstance(alias, str) or not cls._identifier_re.match(alias):
            raise ValueError(f"Invalid quack alias: {alias!r}")

        attach_options: dict[str, str] = {}
        for name, value in query.items():
            if not cls._identifier_re.match(name):
                raise ValueError(f"Invalid quack ATTACH option name: {name!r}")
            if not isinstance(value, str):
                raise ValueError(
                    f"Quack ATTACH option {name!r} is given more than once"
                )
            attach_options[name] = value

        if uri.password:
            if any(name.lower() == "token" for name in attach_options):
                raise ValueError(
                    "Give the quack token as the URI password, not as a query parameter"
                )
            attach_options["token"] = uri.password

        return QuackUriParts(
            host=uri.host,
            port=uri.port or cls.default_port,
            database=uri.database,
            alias=alias,
            attach_options=attach_options,
        )

    @classmethod
    def _get_attach_query(cls, parts: QuackUriParts) -> str:
        """
        Build the ATTACH statement for a quack server, e.g.
        ``ATTACH 'quack:localhost:9494' AS remote (TOKEN 'my_token')``.
        """
        attach = f"ATTACH 'quack:{parts.host}:{parts.port}' AS {parts.alias}"
        if parts.attach_options:
            rendered = ", ".join(
                f"{name.upper()} {cls._render_option_value(value)}"
                for name, value in parts.attach_options.items()
            )
            attach += f" ({rendered})"
        return attach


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
        "pypi_packages": ["duckdb", "duckdb-engine"],
        "connection_string": "duckdb:///md:{database}?motherduck_token={token}",
        "parameters": {
            "database": "MotherDuck database name",
            "token": "Service token from MotherDuck dashboard",
        },
        "docs_url": "https://motherduck.com/docs/getting-started/",
        "drivers": [
            {
                "name": "duckdb-engine",
                "pypi_package": "duckdb-engine",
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
