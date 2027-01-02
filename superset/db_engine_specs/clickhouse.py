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
import uuid
from datetime import datetime, timezone
from typing import Any, cast, TYPE_CHECKING
from urllib import parse
from uuid import uuid4

import humanize
from flask import current_app as app, has_app_context
from flask_babel import gettext as __
from marshmallow import fields, Schema
from marshmallow.validate import Range
from sqlalchemy import column, func, types
from sqlalchemy.engine.url import URL
from sqlalchemy.exc import DBAPIError
from sqlalchemy.sql.expression import ColumnClause, ColumnElement, Label
from urllib3.exceptions import NewConnectionError

from superset import db
from superset.common.db_query_status import QueryStatus
from superset.constants import QUERY_CANCEL_KEY
from superset.databases.utils import make_url_safe
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    BasicParametersMixin,
    BasicParametersType,
    BasicPropertiesType,
    DatabaseCategory,
    TIME_LIMIT_EXCEPTIONS,
)
from superset.db_engine_specs.exceptions import SupersetDBAPIDatabaseError
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetException
from superset.extensions import cache_manager
from superset.superset_typing import ResultSetColumnType
from superset.utils.core import GenericDataType, get_query_log_comment
from superset.utils.network import is_hostname_valid, is_port_open

if TYPE_CHECKING:
    from sqlalchemy.engine.reflection import Inspector

    from superset.models.core import Database
    from superset.models.sql_lab import Query
    from superset.sql.parse import Table

logger = logging.getLogger(__name__)


class ClickHouseQueryStoppedBeforeDispatchError(Exception):
    """
    Raised internally, right before a statement would be sent to
    ClickHouse, when ``query.status`` is already STOPPED. Any exception
    type works for this purpose: ``execute_query()``
    (``superset/sql_lab.py``) wraps ``execute_with_cursor`` in its own
    generic ``except Exception`` handler that refreshes ``query`` and
    converts whatever lands here into the standard
    ``SqlLabQueryStoppedException`` flow if the status is STOPPED. A
    dedicated type exists only so the intent reads clearly at the raise
    site and in stack traces -- importing ``SqlLabQueryStoppedException``
    itself would be circular, since ``sql_lab.py`` already imports from
    ``superset.db_engine_specs``.
    """


class AggregateFunctionState(types.UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "AggregateFunction"

    def coerce_compared_value(self, op: Any, value: Any) -> types.TypeEngine[Any]:
        return types.NullType().coerce_compared_value(op, value)

    def column_expression(self, colexpr: ColumnElement) -> ColumnElement:
        element = colexpr.element if isinstance(colexpr, Label) else colexpr
        if isinstance(element, ColumnClause) and not element.is_literal:
            return func.finalizeAggregation(colexpr)
        return colexpr


class ClickHouseBaseEngineSpec(BaseEngineSpec):
    """Shared engine spec for ClickHouse."""

    time_groupby_inline = True
    # ClickHouse resolves an identifier to a SELECT alias first, in every clause:
    # with `toStartOfDay(toDateTime(ts)) AS ts`, `GROUP BY toStartOfDay(...(ts))`
    # re-truncates the alias and `WHERE ts >= ...` filters on the bucket.
    select_alias_shadows_source_column = True
    supports_multivalues_insert = True
    supports_multivalue_columns = True

    # ClickHouse doesn't support IS true/false syntax, use = true/false instead
    use_equality_for_boolean_filters = True

    # ClickHouse enforces max_rows_to_read against a pre-execution estimate
    # that ignores LIMIT, so bounded sampling queries on large tables are
    # rejected with TOO_MANY_ROWS before reading begins. Break mode keeps the
    # operator's row cap as the read bound and returns the partial result
    # instead of erroring. The clause is applied on its own line because the
    # retry operates on the final statement text, which SQL mutators may have
    # terminated with a single-line comment.
    sampling_read_limit_override_suffix = "\nSETTINGS read_overflow_mode='break'"

    @classmethod
    def apply_sampling_read_limit_override(cls, sql: str) -> str | None:
        """Append a read-overflow override so bounded sampling SQL succeeds.

        Returns ``None`` when no retry should be attempted: the SQL already
        carries the override, or it contains a SETTINGS clause from another
        source (ClickHouse permits only one per statement, so appending a
        second would produce invalid SQL — including subquery SETTINGS in
        this check merely degrades to the engine's normal rejection). The
        guard matches the clause shape ``SETTINGS <key> = ...`` rather than
        the bare token, and string literals, quoted identifiers, and comments
        are blanked out before matching, so a column named ``settings`` or a
        literal/comment merely containing that text does not suppress the
        retry. A trailing statement terminator is stripped so the SETTINGS
        clause attaches to the statement itself.
        """
        code_only = re.sub(
            r"'(?:[^']|'')*'"  # single-quoted string literals ('' escape)
            r'|"(?:[^"]|"")*"'  # double-quoted identifiers
            r"|`[^`]*`"  # backtick-quoted identifiers
            r"|--[^\n]*"  # single-line comments
            r"|/\*.*?\*/",  # block comments
            " ",
            sql,
            flags=re.DOTALL,
        )
        if re.search(r"\bSETTINGS\s+\w+\s*=", code_only, re.IGNORECASE):
            return None
        stripped = sql.rstrip().rstrip(";").rstrip()
        return f"{stripped}{cls.sampling_read_limit_override_suffix}"

    @classmethod
    def is_read_limit_error(cls, ex: Exception) -> bool:
        """Recognize ClickHouse's max_rows_to_read rejection (TOO_MANY_ROWS).

        Anchored to the error-code tokens ClickHouse emits ("Code: 158" /
        "TOO_MANY_ROWS") rather than the setting name, so unrelated errors
        that merely mention the setting are not misclassified.
        """
        message = str(ex)
        return "TOO_MANY_ROWS" in message or "Code: 158" in message

    _time_grain_expressions = {
        None: "{col}",
        "PT1S": "toStartOfSecond(toDateTime64({col}, 3))",
        "PT5S": "toDateTime(intDiv(toUInt32(toDateTime({col})), 5)*5)",
        "PT30S": "toDateTime(intDiv(toUInt32(toDateTime({col})), 30)*30)",
        "PT1M": "toStartOfMinute(toDateTime({col}))",
        "PT5M": "toDateTime(intDiv(toUInt32(toDateTime({col})), 300)*300)",
        "PT10M": "toDateTime(intDiv(toUInt32(toDateTime({col})), 600)*600)",
        "PT15M": "toDateTime(intDiv(toUInt32(toDateTime({col})), 900)*900)",
        "PT30M": "toDateTime(intDiv(toUInt32(toDateTime({col})), 1800)*1800)",
        "PT1H": "toStartOfHour(toDateTime({col}))",
        "PT6H": "toStartOfInterval(toDateTime({col}), INTERVAL 6 HOUR)",
        "P1D": "toStartOfDay(toDateTime({col}))",
        "P1W": "toMonday(toDateTime({col}))",
        "P1M": "toStartOfMonth(toDateTime({col}))",
        "P3M": "toStartOfQuarter(toDateTime({col}))",
        "P1Y": "toStartOfYear(toDateTime({col}))",
    }

    column_type_mappings = (
        (
            re.compile(r"^AggregateFunction\b", re.IGNORECASE),
            AggregateFunctionState(),
            GenericDataType.NUMERIC,
        ),
        (
            # Anchor to the start so only top-level arrays match. This must be
            # ordered before the ``Enum`` entry below: ``Array(Enum8(...))`` is a
            # real array and should classify as MULTI_VALUE, not STRING. The
            # anchor also prevents over-matching nested arrays such as
            # ``Map(String, Array(String))`` or ``Tuple(Array(String))``, which
            # are not themselves array columns and must keep their own type.
            re.compile(r"^Array\(", re.IGNORECASE),
            types.String(),
            GenericDataType.MULTI_VALUE,
        ),
        (
            re.compile(r".*Enum.*", re.IGNORECASE),
            types.String(),
            GenericDataType.STRING,
        ),
        (
            re.compile(r".*UUID.*", re.IGNORECASE),
            types.String(),
            GenericDataType.STRING,
        ),
        (
            re.compile(r".*Bool.*", re.IGNORECASE),
            types.Boolean(),
            GenericDataType.BOOLEAN,
        ),
        (
            re.compile(r".*String.*", re.IGNORECASE),
            types.String(),
            GenericDataType.STRING,
        ),
        (
            re.compile(r".*Int\d+.*", re.IGNORECASE),
            types.INTEGER(),
            GenericDataType.NUMERIC,
        ),
        (
            # ClickHouse compares intervals with plain numbers, so keep
            # them numeric instead of falling through to the default
            # Interval/STRING mapping.
            re.compile(r"^interval", re.IGNORECASE),
            types.Integer(),
            GenericDataType.NUMERIC,
        ),
        (
            re.compile(r".*Decimal.*", re.IGNORECASE),
            types.DECIMAL(),
            GenericDataType.NUMERIC,
        ),
        (
            re.compile(r".*Float.*", re.IGNORECASE),
            types.Float(),
            GenericDataType.NUMERIC,
        ),
        (
            re.compile(r".*DateTime.*", re.IGNORECASE),
            types.DateTime(),
            GenericDataType.TEMPORAL,
        ),
        (
            re.compile(r".*Date.*", re.IGNORECASE),
            types.Date(),
            GenericDataType.TEMPORAL,
        ),
    )

    @classmethod
    def array_contains_any(cls, col: ColumnElement, values: list[Any]) -> ColumnElement:
        # ClickHouse: hasAny(arr, [v1, v2]) -> 1 if arr shares any element.
        # func.array(*values) renders as array(v1, v2) == [v1, v2].
        return func.hasAny(col, func.array(*values))

    @classmethod
    def array_contains_all(cls, col: ColumnElement, values: list[Any]) -> ColumnElement:
        # ClickHouse: hasAll(arr, [v1, v2]) -> 1 if arr contains all elements.
        return func.hasAll(col, func.array(*values))

    @classmethod
    def array_length(cls, col: ColumnElement) -> ColumnElement:
        # ClickHouse: length(arr) -> number of elements
        return func.length(col)

    @classmethod
    def array_literal(cls, values: list[Any]) -> ColumnElement:
        # ClickHouse: array(v1, v2) is equivalent to the literal [v1, v2].
        return func.array(*values)

    @classmethod
    def array_explode(cls, col: ColumnElement) -> ColumnElement:
        # ClickHouse: arrayJoin(arr) yields one row per element, so
        # SELECT DISTINCT arrayJoin(arr) returns the distinct elements.
        return func.arrayJoin(col)

    # Matches the element type inside a top-level ``Array(...)`` column, e.g.
    # ``Array(Int32)`` -> ``Int32``, ``Array(Nullable(String))`` -> ``String``.
    _ARRAY_ELEMENT_RE = re.compile(r"^Array\((?P<inner>.+)\)$", re.IGNORECASE)
    # Element-type wrappers that don't change the underlying generic type.
    _ELEMENT_WRAPPER_RE = re.compile(
        r"^(?:Nullable|LowCardinality)\((?P<inner>.+)\)$", re.IGNORECASE
    )

    @classmethod
    def get_array_element_type(cls, native_type: str | None) -> GenericDataType | None:
        if not native_type:
            return None
        match = cls._ARRAY_ELEMENT_RE.match(native_type.strip())
        if not match:
            return None
        inner = match.group("inner").strip()
        # Peel wrappers (Nullable/LowCardinality) that don't alter the generic
        # type so the inner scalar type drives classification.
        while wrapper := cls._ELEMENT_WRAPPER_RE.match(inner):
            inner = wrapper.group("inner").strip()
        spec = cls.get_column_spec(inner)
        return spec.generic_type if spec else None

    @classmethod
    def _get_fields(cls, cols: list[ResultSetColumnType]) -> list[Any]:
        return [
            column(col["column_name"], type_=AggregateFunctionState()).label(
                col["column_name"]
            )
            if isinstance(
                cls.get_sqla_column_type(str(col["type"])), AggregateFunctionState
            )
            else field
            for col, field in zip(cols, super()._get_fields(cols), strict=True)
        ]

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "{col}"

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: dict[str, Any] | None = None
    ) -> str | None:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, types.Date):
            return f"toDate('{dttm.date().isoformat()}')"
        if isinstance(sqla_type, types.DateTime):
            if dttm.tzinfo is not None and dttm.utcoffset() is not None:
                dttm = dttm.astimezone(timezone.utc).replace(tzinfo=None)
            formatted_dttm: str = dttm.isoformat(sep=" ", timespec="seconds")
            return f"toDateTime('{formatted_dttm}', 'UTC')"
        return None

    @classmethod
    def get_allow_cost_estimate(cls, extra: dict[str, Any]) -> bool:
        """ClickHouse can estimate query cost with EXPLAIN ESTIMATE."""
        return True

    @classmethod
    def estimate_statement_cost(
        cls, database: Database, statement: str, cursor: Any
    ) -> dict[str, Any]:
        """
        Return the parts, rows and marks ClickHouse plans to read.

        ``EXPLAIN ESTIMATE`` does not run the query. It returns one row per
        MergeTree table with the columns ``database``, ``table``, ``parts``,
        ``rows`` and ``marks``. Only MergeTree-family tables report an estimate;
        other table engines return no row, in which case the estimate is unknown
        rather than zero:
        https://clickhouse.com/docs/sql-reference/statements/explain
        """
        cursor.execute(f"EXPLAIN ESTIMATE {statement}")
        totals: dict[str, Any] = {
            "parts_scanned": None,
            "rows_scanned": None,
            "marks_scanned": None,
        }
        # Columns are read by position: database, table, parts, rows, marks.
        for row in cursor.fetchall():
            for index, key in (
                (2, "parts_scanned"),
                (3, "rows_scanned"),
                (4, "marks_scanned"),
            ):
                if row[index] is not None:
                    totals[key] = (totals[key] or 0) + int(row[index])
        return totals

    @classmethod
    def query_cost_formatter(
        cls, raw_cost: list[dict[str, Any]]
    ) -> list[dict[str, str]]:
        """
        Show the read estimate with thousands separators.

        SQL Lab renders every key as a column, so the raw numbers are left out;
        callers that need them read ``estimate_query_cost()`` before formatting.
        Every row has the same keys, blank when ClickHouse gave no estimate,
        since the result is shown as one table.
        """
        cost = []
        for row in raw_cost:
            formatted = {}
            for label, key in (
                (__("Rows scanned"), "rows_scanned"),
                (__("Parts scanned"), "parts_scanned"),
                (__("Marks scanned"), "marks_scanned"),
            ):
                value = row.get(key)
                formatted[label] = "" if value is None else humanize.intcomma(value)
            cost.append(formatted)
        return cost


class ClickHouseEngineSpec(ClickHouseBaseEngineSpec):
    """Engine spec for clickhouse_sqlalchemy connector (legacy)"""

    engine = "clickhouse"
    engine_name = "ClickHouse (sqlalchemy)"  # Internal name for legacy connector

    _show_functions_column = "name"
    supports_file_upload = False

    metadata = {
        "description": (
            "ClickHouse is an open-source column-oriented database for real-time "
            "analytics using SQL (legacy clickhouse-sqlalchemy driver)."
        ),
        "logo": "clickhouse.svg",
        "logo_dark": "clickhouse-dark.svg",
        "homepage_url": "https://clickhouse.com/",
        "categories": [
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.OPEN_SOURCE,
        ],
        "pypi_packages": ["clickhouse-sqlalchemy"],
        "connection_string": "clickhouse://{username}:{password}@{host}:{port}/{database}",
        "default_port": 8123,
        "docs_url": "https://clickhouse.com/docs/",
        "sqlalchemy_docs_url": "https://github.com/xzkostyan/clickhouse-sqlalchemy",
    }

    @classmethod
    def get_dbapi_exception_mapping(cls) -> dict[type[Exception], type[Exception]]:
        return {NewConnectionError: SupersetDBAPIDatabaseError}

    @classmethod
    def get_dbapi_mapped_exception(cls, exception: Exception) -> Exception:
        new_exception = cls.get_dbapi_exception_mapping().get(type(exception))
        if new_exception == SupersetDBAPIDatabaseError:
            return SupersetDBAPIDatabaseError("Connection failed")
        if not new_exception:
            return exception
        return new_exception(str(exception))

    @classmethod
    @cache_manager.cache.memoize()
    def get_function_names(cls, database: Database) -> list[str]:
        """
        Get a list of function names that are able to be called on the database.
        Used for SQL Lab autocomplete.

        :param database: The database to get functions for
        :return: A list of function names usable in the database
        """
        system_functions_sql = "SELECT name FROM system.functions"
        try:
            df = database.get_df(system_functions_sql)
            if cls._show_functions_column in df:
                return df[cls._show_functions_column].tolist()
            columns = df.columns.values.tolist()
            logger.error(
                "Payload from `%s` has the incorrect format. "
                "Expected column `%s`, found: %s.",
                system_functions_sql,
                cls._show_functions_column,
                ", ".join(columns),
                exc_info=True,
            )
            # if the results have a single column, use that
            if len(columns) == 1:
                return df[columns[0]].tolist()
        except DBAPIError as ex:
            # an unreachable database is an expected, transient condition
            logger.warning(
                "Unable to fetch function names with `%s`: %s",
                system_functions_sql,
                str(ex),
            )
            return []
        except Exception as ex:  # pylint: disable=broad-except
            logger.error(
                "Query `%s` fire error %s. ",
                system_functions_sql,
                str(ex),
                exc_info=True,
            )
            return []

        # otherwise, return no function names to prevent errors
        return []


class ClickHouseParametersSchema(Schema):
    username = fields.String(allow_none=True, metadata={"description": __("Username")})
    password = fields.String(allow_none=True, metadata={"description": __("Password")})
    host = fields.String(
        required=True, metadata={"description": __("Hostname or IP address")}
    )
    port = fields.Integer(
        allow_none=True,
        metadata={"description": __("Database port")},
        validate=Range(min=0, max=65535),
    )
    database = fields.String(
        allow_none=True, metadata={"description": __("Database name")}
    )
    encryption = fields.Boolean(
        dump_default=True,
        metadata={"description": __("Use an encrypted connection to the database")},
    )
    query = fields.Dict(
        keys=fields.Str(),
        values=fields.Raw(),
        metadata={"description": __("Additional parameters")},
    )
    ssh = fields.Boolean(
        required=False,
        metadata={"description": __("Use an ssh tunnel connection to the database")},
    )


try:
    from clickhouse_connect.common import set_setting
    from clickhouse_connect.datatypes.format import set_default_formats

    # override default formats for compatibility
    set_default_formats(
        "FixedString",
        "string",
        "IPv*",
        "string",
        "UInt64",
        "signed",
        "UUID",
        "string",
        "*Int256",
        "string",
        "*Int128",
        "string",
    )
    # Importing this module happens as a side effect of iterating db_engine_specs
    # (e.g. from a standalone script or test that never builds a Flask app), so
    # `current_app` may not be bound to an app context yet -- guard the version
    # lookup rather than let that crash the import outright.
    version_string = (
        app.config.get("VERSION_STRING", "dev") if has_app_context() else "dev"
    )
    set_setting(
        "product_name",
        f"superset/{version_string}",
    )
except ImportError:  # ClickHouse Connect not installed, do nothing
    pass


class ClickHouseConnectEngineSpec(BasicParametersMixin, ClickHouseEngineSpec):
    """Engine spec for clickhouse-connect connector (recommended)"""

    engine = "clickhousedb"
    engine_name = "ClickHouse"

    default_driver = "connect"
    # Connections migrated from the legacy ``clickhouse`` spec keep the custom
    # grains operators configured under that engine name.
    time_grain_addon_aliases = ("clickhouse",)
    _function_names: list[str] = []

    # The clickhouse-connect driver supports inserting data, so re-enable the
    # file upload flow that the parent ClickHouseEngineSpec disables.
    supports_file_upload = True

    # The clickhouse-connect SQLAlchemy dialect does not support multi-values
    # inserts. Nothing reads this flag on the upload path any more — df_to_sql
    # is overridden below and never reaches the pandas-based implementation in
    # BaseEngineSpec that consults it — but it is reported by `superset
    # test-db`, so it should describe the dialect accurately rather than
    # inherit the parent's True.
    supports_multivalues_insert = False

    # What ``pandas.api.types.infer_dtype`` reports for an object column that
    # holds date or datetime values.
    _DATE_LIKE_INFERRED_TYPES = frozenset({"datetime", "datetime64", "date"})
    _INTEGER_TYPE = re.compile(r"^U?Int\d+$")

    sqlalchemy_uri_placeholder = (
        "clickhousedb://user:password@host[:port][/dbname][?secure=value&=value...]"
    )
    parameters_schema = ClickHouseParametersSchema()
    encryption_parameters = {"secure": "true"}

    supports_dynamic_schema = True

    # A chart-data run never gets a cancel id; see ``get_cancel_query_id``.
    cancel_requires_query_row = True

    metadata = {
        "description": (
            "ClickHouse is an open-source column-oriented database for real-time "
            "analytics using SQL. It's known for extremely fast query performance "
            "on large datasets."
        ),
        "logo": "clickhouse.svg",
        "logo_dark": "clickhouse-dark.svg",
        "homepage_url": "https://clickhouse.com/",
        "sqlalchemy_docs_url": (
            "https://clickhouse.com/docs/integrations/connectors/"
            "data-visualization/superset-and-clickhouse"
        ),
        "categories": [
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.OPEN_SOURCE,
        ],
        "pypi_packages": ["clickhouse-connect>=1.8.0,<2.0"],
        "connection_string": "clickhousedb://{username}:{password}@{host}:{port}/{database}",
        "default_port": 8123,
        "drivers": [
            {
                "name": "clickhouse-connect",
                "pypi_package": "clickhouse-connect>=1.8.0,<2.0",
                "connection_string": (
                    "clickhousedb://{username}:{password}@{host}:{port}/{database}"
                ),
                "is_recommended": True,
                "docs_url": "https://github.com/ClickHouse/clickhouse-connect",
                "notes": (
                    "Official ClickHouse Python driver using HTTP(S). Use the HTTP "
                    "port (8123 by default), or the HTTPS port with secure=true "
                    "(8443 for ClickHouse Cloud). Native TCP ports are not supported."
                ),
            },
            {
                "name": "clickhouse-sqlalchemy (Legacy)",
                "pypi_package": "clickhouse-sqlalchemy",
                "connection_string": (
                    "clickhouse://{username}:{password}@{host}:{port}/{database}"
                ),
                "is_recommended": False,
                "notes": (
                    "Older driver using HTTP interface. Use clickhouse-connect "
                    "for new deployments."
                ),
            },
        ],
        "connection_examples": [
            {
                "description": (
                    "ClickHouse Cloud SQL playground (demo user, no password)"
                ),
                "connection_string": (
                    "clickhousedb://demo:@sql-clickhouse.clickhouse.com:8443/uk?secure=true"
                ),
            },
            {
                "description": "ClickHouse Cloud (HTTPS)",
                "connection_string": (
                    "clickhousedb://{username}:{password}@{host}:8443/{database}?secure=true"
                ),
            },
            {
                "description": "Altinity Cloud",
                "connection_string": (
                    "clickhousedb://demo:demo@github.demo.trial.altinity.cloud"
                    "/default?secure=true"
                ),
            },
            {
                "description": "Local (default user, no password, no TLS)",
                "connection_string": "clickhousedb://default@localhost:8123/default",
            },
        ],
        "install_instructions": (
            "# For a Python environment\n"
            'pip install "clickhouse-connect>=1.8.0,<2.0"\n\n'
            "# For the repository Docker Compose setup\n"
            'echo "clickhouse-connect>=1.8.0,<2.0" >> ./docker/requirements-local.txt\n'
            "# Restart the containers after adding the driver."
        ),
        "docs_url": (
            "https://clickhouse.com/docs/integrations/connectors/"
            "data-visualization/superset-and-clickhouse"
        ),
        "notes": (
            "The SQL playground at sql.clickhouse.com uses the database endpoint "
            "sql-clickhouse.clickhouse.com; the example connects to its uk sample "
            "database. "
            "URL-encode special characters in usernames and passwords when building "
            "a SQLAlchemy URI. Use database credentials, not your ClickHouse Cloud "
            "console sign-in. For Docker deployments, localhost refers to the "
            "Superset container; use a hostname reachable from that container."
        ),
        "compatible_databases": [
            {
                "name": "ClickHouse Cloud",
                "description": (
                    "ClickHouse Cloud is the official fully-managed cloud service "
                    "for ClickHouse. It provides automatic scaling, built-in "
                    "backups, and enterprise security features."
                ),
                "logo": "clickhouse-mark.svg",
                "logo_dark": "clickhouse-mark-dark.svg",
                "homepage_url": "https://clickhouse.cloud/",
                "categories": [
                    DatabaseCategory.ANALYTICAL_DATABASES,
                    DatabaseCategory.CLOUD_DATA_WAREHOUSES,
                    DatabaseCategory.HOSTED_OPEN_SOURCE,
                ],
                "pypi_packages": ["clickhouse-connect>=1.8.0,<2.0"],
                "connection_string": (
                    "clickhousedb://{username}:{password}@{host}:8443/{database}?secure=true"
                ),
                "parameters": {
                    "username": (
                        "Database username from the service Connect dialog "
                        "(default: default)"
                    ),
                    "password": (
                        "URL-encoded database password from the service Connect dialog"
                    ),
                    "host": "HTTPS hostname from the service Connect dialog",
                    "database": "Database name (default)",
                },
                "docs_url": (
                    "https://clickhouse.com/docs/products/cloud/"
                    "getting-started/cloud-get-started"
                ),
                "notes": (
                    "Open your service in the ClickHouse Cloud console and select "
                    "Connect to find the HTTPS endpoint and database credentials. "
                    "For public connections, allow the Superset server IP address "
                    "in the service IP access list."
                ),
            },
            {
                "name": "Altinity.Cloud",
                "description": (
                    "Altinity.Cloud is a managed ClickHouse service providing "
                    "Kubernetes-native deployments with enterprise support."
                ),
                "logo": "altinity.png",
                "homepage_url": "https://altinity.cloud/",
                "categories": [
                    DatabaseCategory.ANALYTICAL_DATABASES,
                    DatabaseCategory.CLOUD_DATA_WAREHOUSES,
                    DatabaseCategory.HOSTED_OPEN_SOURCE,
                ],
                "pypi_packages": ["clickhouse-connect>=1.8.0,<2.0"],
                "connection_string": (
                    "clickhousedb://{username}:{password}@{host}/{database}?secure=true"
                ),
                "docs_url": "https://docs.altinity.com/",
            },
        ],
    }

    @classmethod
    def get_table_names(
        cls,
        database: Database,
        inspector: Inspector,
        schema: str | None,
    ) -> set[str]:
        """
        Get all the real table names within the specified schema.

        The clickhouse-connect dialect's `get_table_names` runs `SHOW TABLES`, which
        includes views, and since clickhouse-connect 1.10.1 its `get_view_names`
        returns them too; without this, every view is listed twice.

        :param database: The database to inspect
        :param inspector: The SQLAlchemy inspector
        :param schema: The schema to inspect
        :returns: The physical table names
        """

        return super().get_table_names(
            database, inspector, schema
        ) - cls.get_view_names(database, inspector, schema)

    @classmethod
    def get_dbapi_exception_mapping(cls) -> dict[type[Exception], type[Exception]]:
        return {}

    @classmethod
    def get_dbapi_mapped_exception(cls, exception: Exception) -> Exception:
        new_exception = cls.get_dbapi_exception_mapping().get(type(exception))
        if new_exception == SupersetDBAPIDatabaseError:
            return SupersetDBAPIDatabaseError("Connection failed")
        if not new_exception:
            return exception
        return new_exception(str(exception))

    @classmethod
    def get_function_names(cls, database: Database) -> list[str]:
        # pylint: disable=import-outside-toplevel, import-error
        from clickhouse_connect.driver.exceptions import ClickHouseError

        if cls._function_names:
            return cls._function_names
        try:
            names = database.get_df(
                "SELECT name FROM system.functions UNION ALL "  # noqa: S608
                + "SELECT name FROM system.table_functions LIMIT 10000"
            )["name"].tolist()
            cls._function_names = names
            return names
        except ClickHouseError:
            logger.exception("Error retrieving system.functions")
            return []

    @classmethod
    def get_datatype(cls, type_code: str) -> str:
        # keep it lowercase, as ClickHouse types aren't typical SHOUTCASE ANSI SQL
        return type_code

    @classmethod
    def get_columns(
        cls,
        inspector: Any,
        table: Table,
        options: dict[str, Any] | None = None,
    ) -> list[Any]:
        # clickhouse-connect's SQLAlchemy inspector runs reflection queries with
        # ``Engine.execute()``, which the SQLAlchemy 2.0-style ("future") engine
        # Superset builds does not implement — reflecting a table (e.g. the
        # post-upload ``fetch_metadata`` step) then raises NotImplementedError.
        # Rebind reflection to an explicit Connection, on which ``execute`` is
        # supported, and defer to the base implementation from there.
        # pylint: disable=import-outside-toplevel
        from sqlalchemy import inspect as sqla_inspect
        from sqlalchemy.engine import Engine

        bind = inspector.bind
        engine = bind if isinstance(bind, Engine) else bind.engine
        with engine.connect() as connection:
            return super().get_columns(sqla_inspect(connection), table, options)

    @classmethod
    def _clickhouse_column_type(cls, series: Any) -> str:
        """Map a pandas column to a concrete ClickHouse type name.

        We emit clickhouse-connect's native types rather than generic
        SQLAlchemy ones: in this dialect a generic ``Float`` becomes
        ``Float32`` (precision loss), a generic ``DateTime`` is second-precision
        with a post-1970 range, and ``nullable=True`` does not produce
        ``Nullable(...)`` at all. Every column is wrapped in ``Nullable`` so
        missing values round-trip as NULL instead of a coerced default.
        """
        # pylint: disable=import-outside-toplevel
        import pandas as pd

        dtype = series.dtype
        if pd.api.types.is_bool_dtype(dtype):
            inner = "Bool"
        elif pd.api.types.is_unsigned_integer_dtype(dtype):
            # e.g. 9223372036854775808 is read as uint64 and overflows Int64.
            # Not stored as UInt64: this module sets UInt64's read format to
            # "signed", so anything above 2**63 - 1 would read back negative.
            # Decimal(20, 0) holds every uint64 exactly and reads back as a
            # number.
            inner = "Decimal(20, 0)"
        elif pd.api.types.is_integer_dtype(dtype):
            inner = "Int64"
        elif pd.api.types.is_float_dtype(dtype):
            inner = "Float64"
        elif pd.api.types.is_datetime64_any_dtype(dtype):
            inner = "DateTime64(6)"
        elif (
            pd.api.types.infer_dtype(series, skipna=True)
            in cls._DATE_LIKE_INFERRED_TYPES
        ):
            # Object columns that actually hold date/datetime values.
            inner = "DateTime64(6)"
        else:
            # Text, and anything whose exact numeric type can't be inferred
            # (safer than silently rounding/overflowing).
            inner = "String"
        return f"Nullable({inner})"

    @staticmethod
    def _unwrap_clickhouse_type(ch_type: str) -> str:
        """Strip ``Nullable(...)`` and ``LowCardinality(...)`` wrappers.

        ``LowCardinality(Nullable(String))`` becomes ``String``; the wrappers
        change how a column is stored, not what its values have to be.
        """
        inner = ch_type.strip()
        while True:
            for wrapper in ("Nullable(", "LowCardinality("):
                if inner.startswith(wrapper) and inner.endswith(")"):
                    inner = inner[len(wrapper) : -1].strip()
                    break
            else:
                return inner

    @staticmethod
    def _quote_identifier(identifier: Any) -> str:
        """Quote a table, schema or column name for ClickHouse DDL.

        Inside backticks ClickHouse treats ``\\`` as an escape character as
        well as the backtick itself, so both are escaped; this matches the
        driver's own ``quote_identifier``.
        """
        escaped = str(identifier).replace("\\", "\\\\").replace("`", "\\`")
        return f"`{escaped}`"

    @classmethod
    def _coerce_to_declared_types(cls, df: Any, column_types: dict[str, str]) -> Any:
        """Make columns hold what the table's column types say they hold.

        The driver's column writers take the declared type at its word: the
        ``String`` writer calls ``encode()`` on every value and the
        ``DateTime``/``DateTime64`` writers call ``timestamp()``. An object
        column reaches them holding whatever pandas parsed out of the file, so
        it can carry something other than what its column declares, and the
        insert fails on the first value that doesn't match. Two cases arise
        from ordinary uploads:

        * A ``String`` column receiving a mix of text and numbers — an ID column
          with a single ``N/A`` cell — or only numbers, as when an all-digit
          ZIP or ID column is appended to a table that stores it as text.
          pandas gives the latter a numeric dtype rather than ``object``, so
          ``String`` columns are converted whatever their dtype. Values are
          rendered with ``str()``, which is what the declared type promises.
          ``Decimal`` and ``UUID`` render as their text form; ``bytes`` render
          as their Python repr (``"b'ab'"``) rather than being decoded, since
          decoding could itself fail on data that isn't UTF-8. A numeric column
          with gaps arrives as floats, so its values render as ``"1.0"``.
        * A ``DateTime`` or ``DateTime64`` column receiving ``datetime.date``
          objects, which have no ``timestamp()`` — only ``datetime.datetime``
          does. ``to_datetime`` normalizes both to real timestamps. Only columns
          that already hold date/datetime objects are converted, so text is
          never reparsed as a date.

        One mismatch can't be fixed by converting values: a float column going
        into an integer column. The driver rounds the values, so ``1.5`` would
        quietly be stored as ``2``. If any value has a fractional part the
        upload is rejected instead; whole floats like ``1.0``, which a column
        with gaps produces, go through.

        ``column_types`` maps column names to ClickHouse type names: the DDL
        this spec emits when it creates a table, or the server's own schema
        when appending to an existing one. Either way the types are honoured,
        not changed — only the values are made to fit them. Columns the frame
        doesn't hold, and types other than the two above, are left alone.

        NULLs are preserved, so they still round-trip as NULL.
        """
        # pylint: disable=import-outside-toplevel
        import pandas as pd

        columns: dict[str, str] = {}
        for name, ch_type in column_types.items():
            if name not in df.columns:
                continue
            inner = cls._unwrap_clickhouse_type(ch_type)
            if cls._INTEGER_TYPE.match(inner) and pd.api.types.is_float_dtype(
                df[name].dtype
            ):
                values = df[name].dropna()
                # inf % 1 is NaN, so infinities are caught here too.
                fractional = values[values % 1 != 0]
                if not fractional.empty:
                    raise SupersetException(
                        __(
                            "Column %(column)s has values with a fractional "
                            "part, such as %(value)s, but the table stores it "
                            "as %(type)s. They would be rounded, so nothing "
                            "was uploaded.",
                            column=name,
                            value=fractional.iloc[0],
                            type=ch_type,
                        )
                    )
            if inner == "String" or pd.api.types.is_object_dtype(df[name].dtype):
                columns[name] = inner
        if not columns:
            return df

        df = df.copy()
        for name, inner in columns.items():
            if inner == "String":
                df[name] = df[name].map(
                    lambda value: value if isinstance(value, str) else str(value),
                    na_action="ignore",
                )
            elif (
                inner.startswith("DateTime")
                and pd.api.types.infer_dtype(df[name], skipna=True)
                in cls._DATE_LIKE_INFERRED_TYPES
            ):
                df[name] = pd.to_datetime(df[name])
        return df

    @classmethod
    def _existing_column_types(cls, client: Any, qualified: str) -> dict[str, str]:
        """Read an existing table's column names and ClickHouse types."""
        result = client.query(f"DESCRIBE TABLE {qualified}")
        return {row[0]: row[1] for row in result.result_rows}

    @classmethod
    def df_to_sql(
        cls,
        database: Database,
        table: Table,
        df: Any,
        to_sql_kwargs: dict[str, Any],
    ) -> None:
        """Upload a DataFrame to ClickHouse.

        ClickHouse requires every table to declare a table engine, which the
        `CREATE TABLE` that pandas' ``to_sql`` emits does not. Rather than route
        through pandas — whose multi-values insert the clickhouse-connect
        dialect rejects, and whose generic SQLAlchemy types corrupt data — we
        create a ``MergeTree`` table with explicit ClickHouse types and load the
        rows through the driver's native bulk loader (``client.insert_df``).

        The table uses ``ORDER BY tuple()`` (no sort key), which is the right
        default for ad-hoc upload tables. Users who need sorting or partitioning
        can create the table in SQL Lab and upload with the "append" strategy.

        Replacing an existing table goes through a staging table and an atomic
        ``EXCHANGE TABLES`` (see ``_replace_via_staging``) so that a failed
        upload cannot destroy the data that was already there.
        """
        if_exists = to_sql_kwargs.get("if_exists", "fail")

        if to_sql_kwargs.get("index"):
            # Fold the index into columns so the table we create matches what
            # gets inserted. Preserve the uploader's requested index_label.
            df = df.reset_index(names=to_sql_kwargs.get("index_label"))

        # A spreadsheet header like 2024 arrives as an int label. The DDL
        # writes it out as text, but insert_df looks columns up by the label
        # itself, so it has to be text in the frame as well.
        names = [str(name) for name in df.columns]
        if len(set(names)) != len(names):
            duplicates = sorted({name for name in names if names.count(name) > 1})
            raise SupersetException(
                __(
                    "Column names must be unique, but these appear more than "
                    "once: %(names)s",
                    names=", ".join(duplicates),
                )
            )
        df = df.set_axis(names, axis="columns")

        _quote = cls._quote_identifier
        qualified = _quote(table.table)
        if table.schema:
            qualified = f"{_quote(table.schema)}.{qualified}"

        with cls.get_engine(
            database, catalog=table.catalog, schema=table.schema
        ) as engine:
            raw_connection = engine.raw_connection()
            try:
                # The clickhouse-connect DBAPI connection exposes the native
                # client, whose insert_df is the driver's bulk load path.
                client = raw_connection.driver_connection.client

                exists = str(client.command(f"EXISTS TABLE {qualified}")).strip() == (
                    "1"
                )
                if exists and if_exists == "fail":
                    # Raise ValueError so the uploader surfaces its friendly
                    # "table already exists" message (see UploadCommand).
                    raise ValueError(f"Table {table.table} already exists.")

                creating = not exists or if_exists == "replace"
                columns_ddl = ""
                if creating:
                    # Type the columns and bring the frame in line with those
                    # types up front, before any DDL runs: ClickHouse has no
                    # transactional DDL, so anything that can fail on the data
                    # should fail while the existing table is still standing.
                    column_types = {
                        name: cls._clickhouse_column_type(df[name])
                        for name in df.columns
                    }
                    df = cls._coerce_to_declared_types(df, column_types)
                    columns_ddl = ", ".join(
                        f"{_quote(name)} {ch_type}"
                        for name, ch_type in column_types.items()
                    )
                else:
                    # Appending to a table that already exists: its schema
                    # governs the types, not our inference, but the frame
                    # still has to satisfy that schema for the insert to go
                    # through.
                    df = cls._coerce_to_declared_types(
                        df, cls._existing_column_types(client, qualified)
                    )

                if exists and if_exists == "replace":
                    cls._replace_via_staging(client, table, qualified, df, columns_ddl)
                    return

                if creating:
                    client.command(
                        f"CREATE TABLE {qualified} ({columns_ddl}) "
                        "ENGINE = MergeTree ORDER BY tuple()"
                    )
                cls._insert_df(client, qualified, df)
            finally:
                raw_connection.close()

    @classmethod
    def _insert_df(cls, client: Any, qualified: str, df: Any) -> None:
        """Bulk load a DataFrame into an existing table.

        The quoted, schema-qualified name is passed rather than the bare one:
        the driver quotes a table name only when it contains no dot, and passes
        a dotted name straight through as ``database.table`` while dropping its
        own ``database`` argument — so a table legitimately named
        ``sales.2024`` would otherwise be written to table ``2024`` of database
        ``sales``, silently, if such a table happened to exist. A pre-qualified
        name is accepted as-is on both of the driver's paths.

        ``to_sql_kwargs["chunksize"]`` is deliberately not forwarded:
        ``insert_df`` does its own blocking, sized by data volume rather than
        by a fixed row count.
        """
        client.insert_df(qualified, df)

    @classmethod
    def _replace_via_staging(  # pylint: disable=too-many-arguments
        cls,
        client: Any,
        table: Table,
        qualified: str,
        df: Any,
        columns_ddl: str,
    ) -> None:
        """Replace an existing table without a window in which its data is gone.

        ClickHouse has no transactional DDL, so dropping the target before
        loading would make every failure from there on unrecoverable: the old
        table is already gone and the new one is empty. Instead the rows are
        loaded into a staging table first — where a failure costs nothing — and
        only then swapped in with ``EXCHANGE TABLES``, which is atomic. After
        the swap the staging name holds the *old* table, which is what gets
        dropped.
        """
        _quote = cls._quote_identifier
        staging = _quote(f"{table.table}__superset_staging_{uuid4().hex[:8]}")
        if table.schema:
            staging = f"{_quote(table.schema)}.{staging}"

        client.command(
            f"CREATE TABLE {staging} ({columns_ddl}) "
            "ENGINE = MergeTree ORDER BY tuple()"
        )
        # While this holds, the staging table is a disposable copy and cleaning
        # it up on failure is safe. It stops holding once the fallback path
        # below starts dropping the target.
        staging_is_disposable = True
        try:
            cls._insert_df(client, staging, df)
            swap_leaves_old_data_in_staging = True
            try:
                client.command(f"EXCHANGE TABLES {qualified} AND {staging}")
            except Exception as ex:  # pylint: disable=broad-except
                # Discriminated on the server's error text rather than on an
                # exception class, so this path does not have to import the
                # driver (which is an optional dependency).
                if "NOT_IMPLEMENTED" not in str(ex):
                    raise
                # EXCHANGE TABLES needs the Atomic database engine, the default
                # since ClickHouse 20.10. On a legacy Ordinary database it is
                # unavailable and multi-entity RENAME is documented as
                # non-atomic, so fall back to the narrowest window there is:
                # the rows are already loaded and only the swap remains.
                # Flipped before the DROP is sent, not after: if the table is
                # dropped but the response never arrives, the command raises
                # and staging may already hold the only copy of the data.
                staging_is_disposable = False
                client.command(f"DROP TABLE {qualified}")
                client.command(f"RENAME TABLE {staging} TO {qualified}")
                swap_leaves_old_data_in_staging = False
        except Exception:
            if staging_is_disposable:
                cls._drop_quietly(client, staging, "staging")
            else:
                # The target may have been dropped, in which case the staging
                # table holds the only copy of the data. It is kept, and
                # without a pointer to its randomly suffixed name nobody would
                # know where to look.
                logger.error(
                    "Replacing the ClickHouse table %s failed while it was "
                    "being dropped or after. The uploaded rows are kept in %s; "
                    "if %s is gone, rename it to recover them.",
                    qualified,
                    staging,
                    qualified,
                )
            raise

        if swap_leaves_old_data_in_staging:
            # Holds the replaced table. Losing this to an error would leave a
            # stray table behind but the upload itself has succeeded.
            cls._drop_quietly(client, staging, "replaced")

    @classmethod
    def _drop_quietly(cls, client: Any, qualified: str, role: str) -> None:
        try:
            client.command(f"DROP TABLE IF EXISTS {qualified}")
        except Exception:  # pylint: disable=broad-except
            logger.warning("Could not drop the %s ClickHouse table %s", role, qualified)

    @classmethod
    def build_sqlalchemy_uri(
        cls,
        parameters: BasicParametersType,
        encrypted_extra: dict[str, str] | None = None,
    ) -> str:
        url_params = parameters.copy()
        if url_params.get("encryption"):
            query = parameters.get("query", {}).copy()
            query.update(cls.encryption_parameters)
            url_params["query"] = query
        if not url_params.get("database"):
            url_params["database"] = "__default__"

        # SQLAlchemy 2.0 made URL.__str__() hide the password by default
        # (it rendered in full under 1.4); render_as_string(hide_password=
        # False) is required here since this URI is stored/used to actually
        # connect, not just displayed.
        return URL.create(
            f"{cls.engine}+{cls.default_driver}",
            username=url_params.get("username"),
            password=url_params.get("password"),
            host=url_params.get("host"),
            port=url_params.get("port"),
            database=url_params.get("database"),
            query=url_params.get("query"),
        ).render_as_string(hide_password=False)

    @classmethod
    def get_parameters_from_uri(
        cls, uri: str, encrypted_extra: dict[str, Any] | None = None
    ) -> BasicParametersType:
        url = make_url_safe(uri)
        query = dict(url.query)
        if "secure" in query:
            encryption = query.get("secure") == "true"
            query.pop("secure")
        else:
            encryption = False
        return BasicParametersType(
            username=url.username,
            password=url.password,
            host=url.host,
            port=url.port,
            database="" if url.database == "__default__" else cast(str, url.database),
            query=query,
            encryption=encryption,
        )

    @classmethod
    def validate_parameters(
        cls, properties: BasicPropertiesType
    ) -> list[SupersetError]:
        # pylint: disable=import-outside-toplevel, import-error
        from clickhouse_connect.driver import default_port

        parameters = properties.get("parameters", {})
        host = parameters.get("host", None)
        if not host:
            return [
                SupersetError(
                    "Hostname is required",
                    SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR,
                    ErrorLevel.WARNING,
                    {"missing": ["host"]},
                )
            ]
        if not is_hostname_valid(host):
            return [
                SupersetError(
                    "The hostname provided can't be resolved.",
                    SupersetErrorType.CONNECTION_INVALID_HOSTNAME_ERROR,
                    ErrorLevel.ERROR,
                    {"invalid": ["host"]},
                )
            ]
        port = parameters.get("port")
        if port is None:
            port = default_port("http", parameters.get("encryption", False))
        try:
            port = int(port)
        except (ValueError, TypeError):
            port = -1
        if port <= 0 or port >= 65535:
            return [
                SupersetError(
                    "Port must be a valid integer between 0 and 65535 (inclusive).",
                    SupersetErrorType.CONNECTION_INVALID_PORT_ERROR,
                    ErrorLevel.ERROR,
                    {"invalid": ["port"]},
                )
            ]
        if not is_port_open(host, port):
            return [
                SupersetError(
                    "The port is closed.",
                    SupersetErrorType.CONNECTION_PORT_CLOSED_ERROR,
                    ErrorLevel.ERROR,
                    {"invalid": ["port"]},
                )
            ]
        return []

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        if schema:
            uri = uri.set(database=parse.quote(schema, safe=""))
        return uri, connect_args

    @classmethod
    def get_column_description_retry_sql(cls, sql: str) -> str | None:
        # clickhouse-connect's cursor only backfills `cursor.description` for
        # a zero-row result -- e.g. the `WHERE false` probe used to detect an
        # adhoc column's type without scanning any rows -- when the operation
        # string starts with SELECT/WITH after stripping whitespace. Leading
        # SQL comments inserted by SQL_QUERY_MUTATOR (e.g. query attribution)
        # defeat that check, so wrap the untouched, already-mutated SQL in a
        # bare outer SELECT to satisfy it without altering or dropping any of
        # the mutator's comments.
        return f"SELECT * FROM (\n{sql}\n) AS __superset_type_probe LIMIT 0"  # noqa: S608

    # ClickHouse never hands back a server-assigned identifier Superset could
    # read and reuse later -- but its HTTP interface accepts a client-chosen
    # `query_id`, and `KILL QUERY WHERE query_id = ...` accepts that same id
    # from a second, independent connection. Minting it here needs no round
    # trip: `has_query_id_before_execute` (the base default) runs this before
    # the statement is sent, so the id is threaded into `execute_with_cursor`
    # below in time to be passed to the driver.
    #
    # Only `execute_with_cursor` does that threading. The GTF chart-data path
    # (`Database.get_df`) dispatches through the base `execute()` instead,
    # which never forwards a `settings` kwarg, so an id minted for that path
    # would never reach the driver -- `cancel_query`'s later `KILL QUERY
    # WHERE query_id = ...` would have nothing real to kill, and its "nothing
    # to confirm" fallback would then report a cancel that never happened.
    # `superset.tasks.query_cancel._CancellationQuery` stubs `query.id` as
    # `None` for exactly this case so engines can decline gracefully; do
    # that here rather than minting an id this engine can't actually use.
    @classmethod
    def get_cancel_query_id(  # pylint: disable=unused-argument
        cls,
        cursor: Any,
        query: Query,
    ) -> str | None:
        if query.id is None:
            return None
        return str(uuid.uuid4())

    @classmethod
    def execute_sync_with_cursor(
        cls,
        cursor: Any,
        sql: str,
        query: Query,
    ) -> None:
        """Forward the published cancellation ID for synchronous execution."""
        cls.execute_with_cursor(cursor, sql, query)

    @classmethod
    def execute_with_cursor(
        cls,
        cursor: Any,
        sql: str,
        query: Query,
    ) -> None:
        """
        Forward the id `get_cancel_query_id` recorded into `query.extra` on
        to `execute` as a `settings` kwarg -- the base `execute_with_cursor`/
        `execute` pair never threads per-query kwargs through to
        `cursor.execute()`, so cancellation needs this override to reach the
        driver at all.
        """
        logger.debug("Query %d: Running query: %s", query.id, sql)

        # Narrows (see the exception class's own docstring for how this is
        # converted, and RCA.md for why this is closable for ClickHouse but
        # not a given for every engine) the window between the per-block
        # loop's own STOPPED check (sql_lab.py, which already ran once
        # before this call) and actually sending the statement below.
        # Postgres/MySQL are accidentally safe in this exact window because
        # their cancel_query() kills the whole underlying connection, so a
        # cursor.execute() landing after that fails outright and gets
        # caught by execute_query()'s generic exception handler. ClickHouse
        # KILL QUERY has no such side effect when nothing has matched yet
        # -- the connection stays healthy and an unguarded cursor.execute()
        # here would run the statement to completion even though Superset
        # already told the user it stopped.
        try:
            # Preserve any pending caller metadata before the full refresh.
            # SQL Lab publishes executed_sql before dispatch, but this engine
            # hook also supports callers with uncommitted query attributes.
            db.session.flush()
            db.session.refresh(query)
            already_stopped = query.status == QueryStatus.STOPPED
        except TIME_LIMIT_EXCEPTIONS:
            raise
        except Exception:  # pylint: disable=broad-except
            # Best-effort, same as cancel_query()'s own refresh below: if
            # this fails without interrupting execution, fall back to dispatching the
            # statement rather than letting a diagnostic check become a
            # new failure mode of query execution itself.
            already_stopped = False

        if already_stopped:
            raise ClickHouseQueryStoppedBeforeDispatchError()

        cancel_query_id = query.extra.get(QUERY_CANCEL_KEY)
        settings = {"query_id": cancel_query_id} if cancel_query_id else None
        cls.execute(cursor, sql, query.database, settings=settings, sqllab_query=query)
        logger.debug("Query %d: Handling cursor", query.id)
        cls.handle_cursor(cursor, query)

    @classmethod
    def execute(  # pylint: disable=unused-argument
        cls,
        cursor: Any,
        query: str,
        database: Database,
        **kwargs: Any,
    ) -> None:
        if cls.arraysize:
            cursor.arraysize = cls.arraysize
        settings = kwargs.get("settings")
        if log_comment := cls.get_log_comment(
            cursor, database, kwargs.get("sqllab_query")
        ):
            settings = {"log_comment": log_comment, **(settings or {})}
        try:
            cursor.execute(query, settings=settings)
        except Exception as ex:
            raise cls.get_dbapi_mapped_exception(ex) from ex

    @classmethod
    def get_log_comment(
        cls,
        cursor: Any,
        database: Database,
        query: Query | None = None,
    ) -> str | None:
        if not (log_comment := get_query_log_comment(database, query)):
            return None
        setting = cursor.client.server_settings.get("log_comment")
        if setting is not None and setting.readonly:
            logger.warning(
                "Skipping log_comment: it is read-only for the user of database %s",
                database.database_name,
            )
            return None
        return log_comment

    # ClickHouse's own enum for the `kill_status` column `KILL QUERY SYNC`
    # returns per matched process (https://clickhouse.com/docs/sql-reference/
    # statements/kill): "finished" is the only value confirming the query
    # was actually terminated. The other four are documented failure/
    # indeterminate states -- a real process matched, but termination wasn't
    # confirmed -- and must not be reported as a successful cancel.
    _KILL_STATUS_CONFIRMED = "finished"
    _KILL_STATUS_KNOWN_NOT_CONFIRMED = frozenset(
        {"waiting", "cant_cancel", "pending", "unknown_status"}
    )

    @classmethod
    def cancel_query(cls, cursor: Any, query: Query, cancel_query_id: str) -> bool:
        """
        :param cancel_query_id: client-chosen `query_id` minted by
            `get_cancel_query_id` and passed to the driver at execute time
        :return: True if query cancelled successfully, False otherwise
        """
        # UUID4-shaped: defense-in-depth against SQL injection, mirroring
        # every other engine's own id-shaped pattern for this check (e.g.
        # Postgres/MySQL's `^\\d+$` for their integer ids).
        if not cls.validate_cancel_query_id(
            cancel_query_id,
            r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
        ):
            return False

        try:
            # SYNC blocks until ClickHouse confirms the outcome. The default
            # ASYNC mode returns immediately with kill_status="waiting" --
            # before termination is confirmed -- which would make this
            # method's return value meaningless.
            cursor.execute(  # noqa: S608
                f"KILL QUERY WHERE query_id = '{cancel_query_id}' SYNC"
            )
            rows = cursor.fetchall()
        except Exception:  # pylint: disable=broad-except
            return False

        kill_status = rows[0][0] if rows and rows[0] else None
        if kill_status == cls._KILL_STATUS_CONFIRMED:
            return True
        if kill_status in cls._KILL_STATUS_KNOWN_NOT_CONFIRMED:
            # A real process matched our query_id, but ClickHouse itself
            # couldn't confirm termination -- there's positive evidence the
            # query may still be running, so don't report success.
            return False

        # No recognizable kill_status landed in the first column. Verified
        # empirically against a real server, this covers two cases that
        # can't be told apart from this response alone:
        #   1. No process matched `query_id` at all -- most likely the query
        #      had already finished on its own between the stop request and
        #      this KILL QUERY reaching the server: ClickHouse returns a
        #      genuinely empty HTTP body for a non-matching `KILL QUERY`
        #      (0 result_rows per its own X-ClickHouse-Summary header). The
        #      desired end state -- query not running -- already holds.
        #   2. clickhouse-connect==1.9.0's DB-API cursor synthesizes a
        #      1-row "stats" result from that same X-ClickHouse-Summary
        #      header whenever the real HTTP body is empty, so `rows` is
        #      never actually `[]` here even when nothing matched; its
        #      first column is an int (a row count), never one of the
        #      known kill_status strings above.
        # Both report "nothing to confirm", not "confirmed failure" --
        # treating this as success avoids stranding the SQL Lab UI on a
        # query that has already finished on its own. See RCA.md for the
        # full reasoning and empirical verification.
        #
        # Narrow, don't ignore, the one way "nothing to confirm" can still
        # be wrong: the query may have finished -- with a real SUCCESS/
        # FAILED/TIMED_OUT result already committed -- *during* the
        # KILL QUERY SYNC round-trip above, after QueryDAO.stop_query()'s
        # own already-complete guard ran (it only checks once, before
        # calling into this method, and never re-checks after). Returning
        # True here would make that caller unconditionally overwrite the
        # just-committed status with STOPPED, destroying a legitimate
        # result. `query` is the same session-bound ORM object
        # `QueryDAO.stop_query()` already loaded, so re-reading it is a
        # plain metadata-DB read, not a change to sql_lab.py/daos/query.py.
        # This narrows the race to the (much smaller) gap between this
        # refresh and that caller's own status assignment -- it cannot be
        # closed from here without a lock that code doesn't have either.
        # See RCA.md for the full reasoning.
        try:
            db.session.refresh(query)
            already_terminal = query.status in (
                QueryStatus.SUCCESS,
                QueryStatus.FAILED,
                QueryStatus.TIMED_OUT,
            )
        except Exception:  # pylint: disable=broad-except
            # Best-effort: if the refresh itself fails for any reason,
            # fall back to the pre-existing behavior rather than letting a
            # diagnostic check become a new failure mode of its own.
            already_terminal = False

        if already_terminal:
            return False

        return True
