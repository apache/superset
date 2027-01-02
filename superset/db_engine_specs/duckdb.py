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
from datetime import date, datetime, timedelta
from re import Pattern
from typing import Any, cast, Literal, TYPE_CHECKING, TypedDict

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
from superset.databases.utils import (
    get_columns_metadata,
    get_indexes_metadata,
    get_keys_metadata,
    make_url_safe,
)
from superset.db_engine_specs.base import BaseEngineSpec, DatabaseCategory
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.utils.core import GenericDataType, get_user_agent, QuerySource

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.engine import Row

    from superset.databases.schemas import (
        TableMetadataForeignKeysIndexesResponse,
        TableMetadataPrimaryKeyResponse,
        TableMetadataResponse,
    )
    from superset.models.core import Database
    from superset.sql.parse import Partition, Table


COLUMN_DOES_NOT_EXIST_REGEX = re.compile("no such column: (?P<column_name>.+)")
DEFAULT_ACCESS_TOKEN_URL = (
    "https://app.motherduck.com/token-request?appName=Superset&close=y"  # noqa: S105
)


def _split_listed_schema(schema: str | None) -> tuple[str | None, str | None]:
    """
    Split a schema listed as ``catalog.schema`` into its catalog and schema,
    unquoted. duckdb-engine lists schemas that way, quoting either part when
    it needs it (``"Keys".main`` gives ``("Keys", "main")``). Any other schema
    gives no catalog and the schema as is.
    """
    if schema and "." in schema:
        catalog, schema = (part.strip('"') for part in schema.split(".", 1))
        return catalog, schema
    return None, schema


def _query_constraints(
    database: Database,
    table: Table,
    constraint_type: Literal["PRIMARY KEY", "FOREIGN KEY"],
) -> Sequence[Row[Any]]:
    """
    Return the rows of DuckDB's ``duckdb_constraints()`` catalog function for
    the constraints of ``constraint_type`` on ``table``.

    SQLAlchemy's primary/foreign key reflection is not used because
    duckdb-engine inherits it from the PostgreSQL dialect, which casts to
    ``REGCLASS``, a type DuckDB does not have
    (https://github.com/Mause/duckdb_engine/issues/1405).
    """
    query = text(
        """
        SELECT constraint_name, constraint_column_names,
               referenced_table, referenced_column_names
        FROM duckdb_constraints()
        WHERE constraint_type = :constraint_type
          AND table_name = :table_name
          AND schema_name = COALESCE(:schema, current_schema())
          AND database_name = COALESCE(:catalog, current_database())
        ORDER BY constraint_index
        """
    )
    listed_catalog, schema = _split_listed_schema(table.schema)
    catalog = listed_catalog or table.catalog
    params = {
        "constraint_type": constraint_type,
        "table_name": table.table,
        "schema": schema,
        "catalog": catalog,
    }
    with database.get_sqla_engine(catalog=table.catalog, schema=table.schema) as engine:
        with engine.connect() as conn:
            return conn.execute(query, params).fetchall()


def get_pk_constraint(database: Database, table: Table) -> dict[str, Any]:
    """
    Return the primary key of ``table`` in the table metadata response shape:
    ``name``, ``column_names`` and ``type`` (``"pk"``). A table without a
    primary key gives ``{"name": None, "column_names": []}``.
    """
    rows = _query_constraints(database, table, "PRIMARY KEY")
    if not rows:
        return {"name": None, "column_names": []}
    name, columns, _, _ = rows[0]
    return {"name": name, "column_names": list(columns), "type": "pk"}


def get_fk_constraint(
    database: Database, table: Table
) -> list[TableMetadataForeignKeysIndexesResponse]:
    """
    Return the foreign keys of ``table`` in the table metadata response shape,
    with ``type`` ``"fk"``.

    ``duckdb_constraints()`` does not report the referenced table's schema,
    so ``referred_schema`` is the schema of ``table``; DuckDB does not allow
    a foreign key to reference a table in another schema. A schema listed as
    ``catalog.schema`` gives just the schema, unquoted (``main``).
    """
    _, referred_schema = _split_listed_schema(table.schema)
    foreign_keys = [
        {
            "name": name,
            "column_names": list(columns),
            "referred_schema": referred_schema,
            "referred_table": referred_table,
            "referred_columns": list(referred_columns),
            "options": {},
            "type": "fk",
        }
        for name, columns, referred_table, referred_columns in _query_constraints(
            database, table, "FOREIGN KEY"
        )
    ]
    return cast("list[TableMetadataForeignKeysIndexesResponse]", foreign_keys)


# DuckDB's default ``to_arrow_reader`` batch size.
DUCKDB_ARROW_BATCH_SIZE = 1_000_000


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


# DuckDB types whose Arrow export, after ``normalize_arrow_column``, gives the same
# result as Python rows. Any other type, nested types included, uses the row path.
DUCKDB_ARROW_TYPES = frozenset(
    {
        "bigint",
        "blob",
        "boolean",
        "date",
        "decimal",
        "double",
        "enum",
        "float",
        "hugeint",
        "integer",
        "smallint",
        "timestamp",
        "timestamp with time zone",
        "tinyint",
        "ubigint",
        "uinteger",
        "usmallint",
        "utinyint",
        "uuid",
        "varchar",
    }
)

_EPOCH = datetime(1970, 1, 1)
_DAY_US = 86_400_000_000
_GREGORIAN_CYCLE_DAYS = 146_097


def _format_far_temporal(value: int, is_date: bool, suffix: str) -> str:
    """
    Format days (dates) or microseconds (timestamps) since the epoch the way
    DuckDB does for years Python cannot represent, e.g. ``0044-03-15 (BC)``.
    """
    days, micros = (value, 0) if is_date else divmod(value, _DAY_US)
    cycles, offset = divmod(days, _GREGORIAN_CYCLE_DAYS)
    day = _EPOCH.date() + timedelta(days=offset)
    year = day.year + 400 * cycles
    era = "" if year > 0 else " (BC)"
    text = f"{year if year > 0 else 1 - year:04d}-{day:%m-%d}{era}"
    if is_date:
        return text
    time = (_EPOCH + timedelta(microseconds=micros)).time().isoformat()
    return f"{text} {time.rstrip('0') if '.' in time else time}{suffix}"


def _normalize_out_of_range_temporal(column: Any) -> Any:
    """
    Convert dates and microsecond timestamps outside years 1-9999 like DuckDB's
    Python fetch, or return None if there are none. Infinities become the
    earliest or latest Python value. If other values are out of range, the row
    constructor cannot mix them with dates, so the whole column is strings.
    """
    import pyarrow as pa
    import pyarrow.compute as pc

    is_date = pa.types.is_date32(column.type)
    storage = pa.int32() if is_date else pa.int64()
    infinity = 2**31 - 1 if is_date else 2**63 - 1
    if is_date:
        low, high = (d.toordinal() - _EPOCH.toordinal() for d in (date.min, date.max))
    else:
        low, high = (
            (d - _EPOCH) // timedelta(microseconds=1)
            for d in (datetime.min, datetime.max)
        )
    values = column.cast(storage)
    bounds = pc.min_max(values).as_py()
    if bounds["min"] is None or (bounds["min"] >= low and bounds["max"] <= high):
        return None

    first = next(value for value in values if value.is_valid)
    starts_infinite = abs(first.as_py()) == infinity
    values = pc.if_else(pc.equal(values, infinity), pa.scalar(high, storage), values)
    values = pc.if_else(pc.equal(values, -infinity), pa.scalar(low, storage), values)
    bounds = pc.min_max(values).as_py()
    if bounds["min"] >= low and bounds["max"] <= high:
        # DuckDB returns infinities without a time zone, and the row constructor
        # takes the column's time zone from its first value.
        naive = not is_date and starts_infinite
        return values.cast(pa.timestamp("us") if naive else column.type)

    tz = None if is_date else column.type.tz
    in_range = pc.and_(pc.greater_equal(values, low), pc.less_equal(values, high))
    python_values = pc.if_else(in_range, values, None).cast(column.type).to_pylist()
    return pa.chunked_array(
        [
            pa.array(
                [
                    None
                    if raw is None
                    else str(value)
                    if value is not None
                    else _format_far_temporal(raw, is_date, "+00" if tz else "")
                    for raw, value in zip(
                        values.to_pylist(), python_values, strict=True
                    )
                ],
                type=pa.string(),
            )
        ]
    )


class DuckDBEngineSpec(DuckDBParametersMixin, BaseEngineSpec):
    engine = "duckdb"
    supports_arrow_result = True
    engine_name = "DuckDB"
    default_driver = "duckdb_engine"

    @classmethod
    def fetch_arrow(cls, cursor: Any, limit: int | None = None) -> Any:
        """
        Fetch Arrow only when every column type matches the row path.

        This is decided from the description because opening the reader consumes
        the result. DECIMAL(38, 0) is excluded because DuckDB exports HUGEINT as
        the same Arrow type.
        """
        for _, type_code, *_ in cursor.description or []:
            if (
                getattr(type_code, "id", None) not in DUCKDB_ARROW_TYPES
                or str(type_code) == "DECIMAL(38,0)"
            ):
                return None
        return super().fetch_arrow(cursor, limit)

    @classmethod
    def _arrow_reader_method(cls, cursor: Any) -> Any:
        """Open DuckDB's reader with batches no larger than the row limit."""
        method = getattr(cursor, "to_arrow_reader", None)
        if method is None:
            return super()._arrow_reader_method(cursor)
        return lambda limit: (
            method()
            if limit is None
            else method(batch_size=max(1, min(limit, DUCKDB_ARROW_BATCH_SIZE)))
        )

    @classmethod
    def normalize_arrow_column(cls, field: Any, column: Any) -> Any:
        """
        Match DuckDB's Python fetch: HUGEINT (exported as ``decimal128(38, 0)``)
        becomes int64, or strings when a value does not fit, FLOAT is widened to
        a double, and dates and timestamps outside Python's range are converted.
        """
        import pyarrow as pa
        import pyarrow.compute as pc

        if (
            pa.types.is_decimal(field.type)
            and field.type.precision == 38
            and field.type.scale == 0
        ):
            try:
                return pc.cast(column, pa.int64())
            except pa.ArrowInvalid:
                return pc.cast(column, pa.string())
        if pa.types.is_float32(field.type):
            return pc.cast(column, pa.float64())
        if pa.types.is_date32(field.type) or (
            pa.types.is_timestamp(field.type) and field.type.unit == "us"
        ):
            return _normalize_out_of_range_temporal(column)
        return None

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
    def get_table_metadata(
        cls,
        database: Database,
        table: Table,
        partition: Partition | None = None,
    ) -> TableMetadataResponse:
        """
        Same payload as ``superset.databases.utils.get_table_metadata``, but
        the primary and foreign keys are read with ``get_pk_constraint`` and
        ``get_fk_constraint`` instead
        of SQLAlchemy's inspector, which fails on DuckDB.
        """
        columns = database.get_columns(table)
        primary_key = get_pk_constraint(database, table)
        foreign_keys = get_fk_constraint(database, table)
        indexes = get_indexes_metadata(database, table)
        keys = get_keys_metadata(primary_key, foreign_keys, indexes)
        return {
            "name": table.table,
            "columns": get_columns_metadata(columns, keys),
            "selectStar": database.select_star(
                table,
                show_cols=bool(columns),
                indent=True,
                cols=columns,
                latest_partition=True,
            ),
            "primaryKey": cast("TableMetadataPrimaryKeyResponse", primary_key),
            "foreignKeys": foreign_keys,
            "indexes": keys,
            "comment": database.get_table_comment(table),
        }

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
