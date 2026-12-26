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
import sys
import urllib
from datetime import datetime
from re import Pattern
from typing import Any, Callable, TYPE_CHECKING, TypedDict

import pandas as pd
from apispec import APISpec
from apispec.ext.marshmallow import MarshmallowPlugin
from flask import current_app, g, has_app_context, has_request_context
from flask_babel import gettext as __
from marshmallow import fields, Schema
from marshmallow.exceptions import ValidationError
from sqlalchemy import column, func, types
from sqlalchemy.engine.base import Engine
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.engine.reflection import Inspector
from sqlalchemy.engine.url import URL
from sqlalchemy.sql import column as sql_column, select, sqltypes
from sqlalchemy.sql.expression import table as sql_table

from superset.constants import TimeGrain
from superset.databases.schemas import encrypted_field_properties, EncryptedString
from superset.databases.utils import make_url_safe
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    BasicPropertiesType,
    DatabaseCategory,
)
from superset.db_engine_specs.exceptions import (
    SupersetDBAPIConnectionError,
    SupersetDBAPICredentialsError,
    SupersetDBAPIOperationalError,
)
from superset.db_engine_specs.query_warning import (
    is_read_only_warning_query,
    QueryCostEstimate,
    QueryCostThresholdCheck,
    warning_query_error,
)
from superset.errors import SupersetError, SupersetErrorType
from superset.exceptions import SupersetException
from superset.sql.parse import LimitMethod, SQLScript, Table
from superset.superset_typing import FetchedRows, ResultSetColumnType
from superset.utils import core as utils, json
from superset.utils.fetch_memory_cap import is_fetch_memory_cap_disabled
from superset.utils.hashing import hash_from_str

if TYPE_CHECKING:
    from sqlalchemy.sql.expression import Select

logger = logging.getLogger(__name__)

try:
    import google.auth
    from google.api_core.exceptions import (
        BadGateway,
        BadRequest,
        GatewayTimeout,
        InternalServerError,
        NotFound,
        RetryError,
        ServerError,
        ServiceUnavailable,
    )
    from google.cloud import bigquery
    from google.cloud.bigquery import dbapi as bigquery_dbapi
    from google.oauth2 import service_account

    dependencies_installed = True
except ImportError:
    dependencies_installed = False

try:
    import pandas_gbq

    can_upload = True
except ModuleNotFoundError:
    can_upload = False

if TYPE_CHECKING:
    from superset.models.core import Database  # pragma: no cover


logger = logging.getLogger()


# BigQuery string escape sequences keyed off documented escapes in
# https://cloud.google.com/bigquery/docs/reference/standard-sql/lexical#string_and_bytes_literals.
# Backslash MUST be first so subsequent escapes don't double-escape their own
# backslash.  ``\?``, ``\"`` and ``\``` are valid BigQuery escapes but
# intentionally omitted because those characters do not require escaping
# inside a single-quoted literal.  ``\0`` is NOT a valid BigQuery escape
# (octal escapes require exactly three digits); the null byte instead falls
# through to the ``\xhh`` fallback below.
_BIGQUERY_STRING_ESCAPES = {
    "\\": "\\\\",
    "'": "\\'",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\b": "\\b",
    "\f": "\\f",
    "\v": "\\v",
    "\a": "\\a",
}


def _process_string_literal(value: str) -> str:
    """
    Escape a string value for use as a BigQuery SQL literal.

    BigQuery requires backslash escaping for single quotes inside string
    literals (``'O\\'Brien'``).  Doubled single quotes (``'O''Brien'``) are
    **not** valid — BigQuery parses them as two concatenated string literals
    without whitespace, causing a syntax error:
    ``concatenated string literals must be separated by whitespace``.

    BigQuery also forbids literal newlines, carriage returns, and other
    control characters inside a quoted string; those must be written using
    escape sequences (``\\n``, ``\\r``, ``\\t`` …).  Control characters
    without a named escape are emitted as a ``\\xhh`` hex escape; printable
    Unicode passes through unchanged because BigQuery accepts UTF-8 inside
    string literals.

    The upstream ``sqlalchemy-bigquery`` dialect relies on Python's ``repr()``
    to quote values, which switches to double-quote delimiters when the
    string contains an apostrophe (e.g. ``repr("O'Brien")`` → ``"O'Brien"``).
    Double-quoted tokens inside compiled SQL would be parsed as identifiers,
    so the query also fails.  This helper always produces a single-quoted
    literal.
    """
    parts = []
    for ch in value:
        escape = _BIGQUERY_STRING_ESCAPES.get(ch)
        if escape is not None:
            parts.append(escape)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            parts.append(f"\\x{ord(ch):02x}")
        else:
            parts.append(ch)
    return f"'{''.join(parts)}'"


def _monkeypatch_bigquery_string_literal() -> None:
    """
    Patch the sqlalchemy-bigquery dialect so that string literals containing
    apostrophes are rendered correctly when ``literal_binds=True``.

    Without this patch, a filter value like ``O'Brien`` is compiled as the
    double-quoted identifier ``"O'Brien"`` instead of the single-quoted literal
    ``'O\\'Brien'``, causing BigQuery to return a syntax error.

    This follows the same pattern used for the Databricks dialect fix in
    ``superset/db_engine_specs/databricks.py``.
    """
    try:
        from sqlalchemy_bigquery import BigQueryDialect

        class BigQuerySafeString(types.TypeDecorator):
            impl = types.String
            cache_ok = True

            def literal_processor(self, dialect: Any) -> Callable[[str], str]:
                if dialect.name != "bigquery":
                    return super().literal_processor(dialect)
                # pylint: disable=protected-access
                if not dialect.identifier_preparer._double_percents:
                    return _process_string_literal

                # A dialect with a pyformat DB-API doubles the percent signs in
                # everything else it compiles, and callers such as
                # ``Database.compile_sqla_query`` halve them again afterwards.
                def process(value: str) -> str:
                    return _escape_percents(_process_string_literal(value))

                return process

        BigQueryDialect.colspecs[types.String] = BigQuerySafeString

        # The dialect's own bytes literals double their percent signs even when
        # the dialect does not, which only works out when the driver halves
        # them. ``BigQueryEngineSpec.execute`` keeps percent signs as written,
        # so these have to follow the dialect as well.
        binary_cls = BigQueryDialect.colspecs.get(types._Binary)
        if binary_cls is not None and not getattr(
            binary_cls, "_superset_patched", False
        ):
            upstream_literal_processor = binary_cls.literal_processor

            def literal_processor(self: Any, dialect: Any) -> Callable[[bytes], str]:
                if dialect.identifier_preparer._double_percents:
                    return upstream_literal_processor(self, dialect)
                return repr

            binary_cls.literal_processor = literal_processor
            binary_cls._superset_patched = True

    except ImportError:
        pass


def _escape_percents(sql: str) -> str:
    """
    Double the percent signs in SQL that goes to the driver without parameters.

    The BigQuery DB-API cursor replaces ``%%`` with ``%`` in every statement,
    even when ``execute`` receives no parameters, so SQL that is not escaped
    first reaches BigQuery with each ``%%`` turned into ``%``.
    """
    return sql.replace("%", "%%")


def _monkeypatch_bigquery_no_parameters() -> None:
    """
    Patch the sqlalchemy-bigquery dialect so that a statement run with the
    ``no_parameters`` execution option reaches BigQuery as written.

    SQLAlchemy then calls ``cursor.execute(statement)``, expecting the driver
    to leave percent signs alone when there are no parameters. The BigQuery
    driver does not, see ``_escape_percents``. Only driver SQL
    (``exec_driver_sql``) is escaped: a compiled statement already has its
    percent signs doubled by the compiler.
    """
    try:
        from sqlalchemy_bigquery import BigQueryDialect

        def do_execute_no_params(
            self: Any,  # pylint: disable=unused-argument
            cursor: Any,
            statement: str,
            context: Any = None,
        ) -> None:
            if getattr(context, "compiled", None) is None:
                statement = _escape_percents(statement)
            cursor.execute(statement)

        BigQueryDialect.do_execute_no_params = do_execute_no_params

    except ImportError:
        pass


_monkeypatch_bigquery_string_literal()
_monkeypatch_bigquery_no_parameters()


CONNECTION_DATABASE_PERMISSIONS_REGEX = re.compile(
    "Access Denied: Project (?P<project_name>.+?): User does not have "
    + "bigquery.jobs.create permission in project (?P<project>.+?)"
)

TABLE_DOES_NOT_EXIST_REGEX = re.compile(
    'Table name "(?P<table>.*?)" missing dataset while no default '
    "dataset is set in the request"
)

COLUMN_DOES_NOT_EXIST_REGEX = re.compile(
    r"Unrecognized name: (?P<column>.*?) at \[(?P<location>.+?)\]"
)

SCHEMA_DOES_NOT_EXIST_REGEX = re.compile(
    r"bigquery error: 404 Not found: Dataset (?P<dataset>.*?):"
    r"(?P<schema>.*?) was not found in location"
)

SYNTAX_ERROR_REGEX = re.compile(
    'Syntax error: Expected end of input but got identifier "(?P<syntax_error>.+?)"'
)

ma_plugin = MarshmallowPlugin()

# Initial sample size for the progressive fetch in ``fetch_data``. Reading a
# small first batch lets us measure the row size before deciding how many
# more rows fit within ``BQ_FETCH_MAX_MB``.
_BQ_INITIAL_SAMPLE_ROWS = 1000


class BigQueryParametersSchema(Schema):
    credentials_info = EncryptedString(
        required=False,
        metadata={"description": "Contents of BigQuery JSON credentials."},
    )
    query = fields.Dict(required=False)


class BigQueryParametersType(TypedDict):
    credentials_info: dict[str, Any]
    query: dict[str, Any]


class BigQueryEngineSpec(BaseEngineSpec):  # pylint: disable=too-many-public-methods
    """Engine spec for Google's BigQuery

    As contributed by @mxmzdlv on issue #945"""

    engine = "bigquery"
    engine_name = "Google BigQuery"
    # The engine's default text comparison is binary, so a mirrored
    # ``partition_col = T(v)`` agrees with the ``col = v`` it stands in for.
    binary_string_comparison = True
    max_column_name_length = 128
    disable_ssh_tunneling = True

    # BigQuery quotes identifiers with backticks rather than ANSI double quotes,
    # and escapes an embedded backtick with a backslash rather than by
    # doubling it (GoogleSQL, unlike MySQL/MariaDB backticks).
    identifier_quote_start: str = "`"
    identifier_quote_end: str = "`"
    identifier_quote_escape_by_doubling: bool = False

    parameters_schema = BigQueryParametersSchema()
    default_driver = "bigquery"
    sqlalchemy_uri_placeholder = "bigquery://{project_id}"

    metadata = {
        "description": (
            "Google BigQuery is a serverless, highly scalable data warehouse."
        ),
        "logo": "google-big-query.svg",
        "homepage_url": "https://cloud.google.com/bigquery/",
        "categories": [
            DatabaseCategory.CLOUD_GCP,
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["sqlalchemy-bigquery"],
        "connection_string": "bigquery://{project_id}",
        "install_instructions": (
            'echo "sqlalchemy-bigquery" >> ./docker/requirements-local.txt'
        ),
        "authentication_methods": [
            {
                "name": "Service Account JSON",
                "description": (
                    "Upload service account credentials JSON or paste in Secure Extra"
                ),
                "secure_extra": {
                    "credentials_info": {
                        "type": "service_account",
                        "project_id": "...",
                        "private_key_id": "...",
                        "private_key": "...",
                        "client_email": "...",
                        "client_id": "...",
                        "auth_uri": "...",
                        "token_uri": "...",
                    }
                },
            },
        ],
        "notes": (
            "Create a Service Account via GCP console with access to "
            "BigQuery datasets. For CSV/Excel uploads, also install pandas_gbq."
        ),
        "warnings": [
            "Google BigQuery Python SDK is not compatible with gevent. "
            "Use a worker type other than gevent when deploying with gunicorn.",
        ],
        "docs_url": "https://github.com/googleapis/python-bigquery-sqlalchemy",
    }

    # BigQuery doesn't maintain context when running multiple statements in the
    # same cursor, so we need to run all statements at once
    run_multiple_statements_as_one = True

    allows_hidden_cc_in_orderby = True

    supports_catalog = supports_dynamic_catalog = supports_cross_catalog_queries = True
    supports_dynamic_schema = True
    supports_grouping_sets = True

    # when editing the database, mask this field in `encrypted_extra`
    # pylint: disable=invalid-name
    encrypted_extra_sensitive_fields = {
        "$.credentials_info.private_key": "Service Account Private Key",
    }

    """
    https://www.python.org/dev/peps/pep-0249/#arraysize
    raw_connections bypass the sqlalchemy-bigquery query execution context and deal with
    raw dbapi connection directly.
    If this value is not set, the default value is set to 1, as described here,
    https://googlecloudplatform.github.io/google-cloud-python/latest/_modules/google/cloud/bigquery/dbapi/cursor.html#Cursor

    The default value of 5000 is derived from the sqlalchemy-bigquery.
    https://github.com/googleapis/python-bigquery-sqlalchemy/blob/4e17259088f89eac155adc19e0985278a29ecf9c/sqlalchemy_bigquery/base.py#L762
    """
    arraysize = 5000

    _date_trunc_functions = {
        "DATE": "DATE_TRUNC",
        "DATETIME": "DATETIME_TRUNC",
        "TIME": "TIME_TRUNC",
        "TIMESTAMP": "TIMESTAMP_TRUNC",
    }

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "CAST(TIMESTAMP_SECONDS("
        "UNIX_SECONDS(CAST({col} AS TIMESTAMP))"
        ") AS {type})",
        TimeGrain.MINUTE: "CAST(TIMESTAMP_SECONDS("
        "60 * DIV(UNIX_SECONDS(CAST({col} AS TIMESTAMP)), 60)"
        ") AS {type})",
        TimeGrain.FIVE_MINUTES: "CAST(TIMESTAMP_SECONDS("
        "5*60 * DIV(UNIX_SECONDS(CAST({col} AS TIMESTAMP)), 5*60)"
        ") AS {type})",
        TimeGrain.TEN_MINUTES: "CAST(TIMESTAMP_SECONDS("
        "10*60 * DIV(UNIX_SECONDS(CAST({col} AS TIMESTAMP)), 10*60)"
        ") AS {type})",
        TimeGrain.FIFTEEN_MINUTES: "CAST(TIMESTAMP_SECONDS("
        "15*60 * DIV(UNIX_SECONDS(CAST({col} AS TIMESTAMP)), 15*60)"
        ") AS {type})",
        TimeGrain.THIRTY_MINUTES: "CAST(TIMESTAMP_SECONDS("
        "30*60 * DIV(UNIX_SECONDS(CAST({col} AS TIMESTAMP)), 30*60)"
        ") AS {type})",
        TimeGrain.HOUR: "{func}({col}, HOUR)",
        TimeGrain.DAY: "{func}({col}, DAY)",
        TimeGrain.WEEK: "{func}({col}, WEEK)",
        TimeGrain.WEEK_STARTING_MONDAY: "{func}({col}, ISOWEEK)",
        TimeGrain.MONTH: "{func}({col}, MONTH)",
        TimeGrain.QUARTER: "{func}({col}, QUARTER)",
        TimeGrain.YEAR: "{func}({col}, YEAR)",
    }

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        CONNECTION_DATABASE_PERMISSIONS_REGEX: (
            __(
                "Unable to connect. Verify that the following roles are set "
                'on the service account: "BigQuery Data Viewer", '
                '"BigQuery Metadata Viewer", "BigQuery Job User" '
                "and the following permissions are set "
                '"bigquery.readsessions.create", '
                '"bigquery.readsessions.getData"'
            ),
            SupersetErrorType.CONNECTION_DATABASE_PERMISSIONS_ERROR,
            {},
        ),
        TABLE_DOES_NOT_EXIST_REGEX: (
            __(
                'The table "%(table)s" does not exist. '
                "A valid table must be used to run this query.",
            ),
            SupersetErrorType.TABLE_DOES_NOT_EXIST_ERROR,
            {},
        ),
        COLUMN_DOES_NOT_EXIST_REGEX: (
            __('We can\'t seem to resolve column "%(column)s" at line %(location)s.'),
            SupersetErrorType.COLUMN_DOES_NOT_EXIST_ERROR,
            {},
        ),
        SCHEMA_DOES_NOT_EXIST_REGEX: (
            __(
                'The schema "%(schema)s" does not exist. '
                "A valid schema must be used to run this query."
            ),
            SupersetErrorType.SCHEMA_DOES_NOT_EXIST_ERROR,
            {},
        ),
        SYNTAX_ERROR_REGEX: (
            __(
                "Please check your query for syntax errors at or near "
                '"%(syntax_error)s". Then, try running your query again.'
            ),
            SupersetErrorType.SYNTAX_ERROR,
            {},
        ),
    }

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: dict[str, Any] | None = None
    ) -> str | None:
        sqla_type = cls.get_sqla_column_type(target_type)
        if isinstance(sqla_type, types.Date):
            return f"CAST('{dttm.date().isoformat()}' AS DATE)"
        if isinstance(sqla_type, types.TIMESTAMP):
            return f"""CAST('{dttm.isoformat(timespec="microseconds")}' AS TIMESTAMP)"""
        if isinstance(sqla_type, types.DateTime):
            return f"""CAST('{dttm.isoformat(timespec="microseconds")}' AS DATETIME)"""
        if isinstance(sqla_type, types.Time):
            return f"""CAST('{dttm.strftime("%H:%M:%S.%f")}' AS TIME)"""
        return None

    @classmethod
    def get_fetch_memory_cap(cls) -> int | None:
        """
        The configured fetch memory budget in MB, or ``None`` when disabled.
        """
        # ``BQ_FETCH_MAX_MB`` has a default in ``config.py``, so use bracket
        # access in-context — a missing key should surface as a loud KeyError
        # rather than be silently masked by a duplicated default here. The
        # 200 fallback is only used when running outside an app context
        # (e.g., direct unit-test calls to ``fetch_data``).
        max_mb: int | None = (
            current_app.config["BQ_FETCH_MAX_MB"] if has_app_context() else 200
        )
        # ``None`` or ``0`` turns the cap off.
        return max_mb or None

    @classmethod
    def has_fetch_memory_cap(cls) -> bool:
        """
        BigQuery fetches may stop at ``BQ_FETCH_MAX_MB``.

        This holds even while the setting is ``None``/``0``, so results cached
        before an operator changes it stay keyed apart from downloads.
        """
        return True

    @staticmethod
    def _record_fetch_memory_limit(row_count: int, memory_limited: bool) -> None:
        """Accumulate truncation across a chart's main and time-offset fetches."""
        if not has_request_context():
            return
        was_limited = getattr(g, "bq_memory_limited", False)
        g.bq_memory_limited = was_limited or memory_limited
        if memory_limited:
            g.bq_memory_limited_row_count = (
                min(g.bq_memory_limited_row_count, row_count)
                if was_limited
                else row_count
            )
        elif not was_limited:
            g.bq_memory_limited_row_count = row_count

    @classmethod
    def _fetch_all_data(
        cls, cursor: Any, limit: int | None = None
    ) -> list[tuple[Any, ...]]:
        """Fetch without the memory budget, up to ``limit`` rows."""
        data = cls._fetch_storage_arrow_rows(cursor, limit)
        if data is None:
            data = super().fetch_data(cursor, limit)
            if data and type(data[0]).__name__ == "Row":
                data = [r.values() for r in data]  # type: ignore
        cls._record_fetch_memory_limit(len(data), False)
        return data

    @classmethod
    def _fetch_storage_arrow_rows(
        cls, cursor: Any, limit: int | None = None
    ) -> list[tuple[Any, ...]] | None:
        """
        Read every row through the BigQuery Storage API, a column at a time.

        The DB-API cursor reads the same Arrow record batches from a single
        Storage API stream, but converts each cell on its own (``as_py``) and
        builds a ``Row`` per row; on a large download that is most of the
        fetch time. Converting whole columns with ``to_pylist`` gives the same
        values, in the same order, several times faster.

        Returns ``None``, leaving the fetch to the DB-API, unless ``cursor`` is
        a BigQuery DB-API cursor that has not started fetching and would read
        through the Storage API: the REST fallback converts values through a
        different path, so it stays with the DB-API.
        """
        if not dependencies_installed or cls.column_type_mutators:
            return None
        if not isinstance(cursor, bigquery_dbapi.Cursor) or not cursor.description:
            return None
        # Private DB-API state, read defensively (see ``_get_cursor_schema``).
        rows = getattr(cursor, "_query_rows", None)
        bqstorage_client = getattr(cursor.connection, "_bqstorage_client", None)
        should_use_bqstorage = getattr(rows, "_should_use_bqstorage", None)
        table_project = getattr(getattr(rows, "_table", None), "project", None)
        if (
            rows is None
            or bqstorage_client is None
            or should_use_bqstorage is None
            or getattr(cursor, "_query_data", None) is not None
            # The DB-API opens the read session in the result table's project
            # and ``to_arrow_iterable`` in the client's; read only where they
            # are the same, so permissions and billing do not move.
            or table_project is None
            or table_project != getattr(rows, "_billing_project", None)
            or not should_use_bqstorage(bqstorage_client, create_bqstorage_client=False)
        ):
            return None

        # Same limit handling as ``BaseEngineSpec.fetch_data``.
        max_rows = limit if cls.limit_method == LimitMethod.FETCH_MANY else None
        data: list[tuple[Any, ...]] = []
        try:
            # One stream keeps the DB-API's row order.
            for batch in rows.to_arrow_iterable(
                bqstorage_client=bqstorage_client, max_stream_count=1
            ):
                columns = [column.to_pylist() for column in batch.columns]
                data.extend(zip(*columns, strict=True))
                if max_rows and len(data) >= max_rows:
                    del data[max_rows:]
                    break
        except Exception as ex:
            raise cls.get_dbapi_mapped_exception(ex) from ex
        # The rows are consumed: a later fetch returns nothing, as after
        # ``fetchall``.
        cursor._query_data = iter(())
        return data

    @classmethod
    def execute(
        cls,
        cursor: Any,
        query: str,
        database: Database,
        **kwargs: Any,
    ) -> None:
        """
        Execute a SQL query, keeping its percent signs as written.

        The query is final SQL with no parameters, but the driver still halves
        every ``%%`` in it, so the percent signs are doubled first.
        """
        super().execute(cursor, _escape_percents(query), database, **kwargs)

    @classmethod
    def fetch_data(cls, cursor: Any, limit: int | None = None) -> list[tuple[Any, ...]]:  # noqa: C901
        """
        Progressive fetch for BigQuery to prevent browser memory overload.

        Samples a first batch to estimate row size, then extrapolates the
        total number of rows that fit within ``BQ_FETCH_MAX_MB``.
        Falls back to the parent implementation if the initial read fails.
        Errors after consuming rows propagate instead of returning partial data.

        The budget is skipped when ``BQ_FETCH_MAX_MB`` is ``None``/``0`` and
        for fetches that are not rendered in the browser (file exports), which
        run inside ``fetch_memory_cap_disabled``.
        """
        max_mb = cls.get_fetch_memory_cap()
        if max_mb is None or is_fetch_memory_cap_disabled():
            return cls._fetch_all_data(cursor, limit)
        max_bytes = max_mb * 1024 * 1024

        first_batch: list[Any] = []
        try:
            initial_batch_size = (
                min(_BQ_INITIAL_SAMPLE_ROWS, limit)
                if limit
                else _BQ_INITIAL_SAMPLE_ROWS
            )
            first_batch = cursor.fetchmany(initial_batch_size)

            if not first_batch:
                cls._record_fetch_memory_limit(0, False)
                return []

            # Support BigQuery Row objects (PR #4071)
            if type(first_batch[0]).__name__ == "Row":
                first_batch = [r.values() for r in first_batch]

            # Estimate how many rows fit in the memory budget.
            # Sum container + element sizes (one level deep) for a better
            # estimate. Most BigQuery cell values are primitives (str, int,
            # float, date), so one level captures the dominant allocation.
            first_batch_bytes = sum(
                sys.getsizeof(row) + sum(sys.getsizeof(v) for v in row)
                for row in first_batch
            )
            rows_fetched = len(first_batch)
            avg_bytes_per_row = first_batch_bytes / rows_fetched
            total_rows_for_target = int(max_bytes / avg_bytes_per_row)

            if limit:
                total_rows_for_target = min(limit, total_rows_for_target)

            remaining_rows = total_rows_for_target - rows_fetched

            # First batch already covers the budget or the result set
            if rows_fetched < initial_batch_size or remaining_rows <= 0:
                # A full sample can also be the entire result. Confirm an omitted
                # row; a bounded cursor leaves its own EOF probe to the executor.
                memory_limited = (
                    remaining_rows <= 0
                    and rows_fetched == initial_batch_size
                    and bool(cursor.fetchmany(1))
                )
                cls._record_fetch_memory_limit(len(first_batch), memory_limited)
                return FetchedRows(first_batch, truncated=memory_limited)

            # Fetch one extra row to confirm truncation without false positives
            second_batch: list[Any] = cursor.fetchmany(remaining_rows + 1) or []
            if second_batch and type(second_batch[0]).__name__ == "Row":
                second_batch = [r.values() for r in second_batch]

            # Truncation is confirmed only when more rows exist beyond the budget
            memory_limited = len(second_batch) > remaining_rows
            if memory_limited:
                second_batch = second_batch[:remaining_rows]

            data = first_batch + second_batch

            cls._record_fetch_memory_limit(len(data), memory_limited)
            return FetchedRows(data, truncated=memory_limited)

        except Exception as ex:  # pylint: disable=broad-except
            # A forward-only cursor cannot replay the consumed sample. Falling
            # back after an estimation, second-batch, or EOF-probe failure would
            # silently discard it and return only the remaining rows as success.
            if first_batch:
                raise cls.get_dbapi_mapped_exception(ex) from ex
            # An initial read failure leaves no buffered rows to lose.
            return cls._fetch_all_data(cursor, limit)

    @staticmethod
    def _mutate_label(label: str) -> str:
        """
        BigQuery field_name should start with a letter or underscore and contain only
        alphanumeric characters. Labels that start with a number are prefixed with an
        underscore. Any unsupported characters are replaced with underscores and an
        md5 hash is added to the end of the label to avoid possible collisions.

        :param label: Expected expression label
        :return: Conditionally mutated label
        """
        label_hashed = "_" + hash_from_str(label)

        # if label starts with number, add underscore as first character
        label_mutated = "_" + label if re.match(r"^\d", label) else label

        # replace non-alphanumeric characters with underscores
        label_mutated = re.sub(r"[^\w]+", "_", label_mutated)
        if label_mutated != label:
            # add first 5 chars from md5 hash to label to avoid possible collisions
            label_mutated += label_hashed[:6]

        return label_mutated

    @classmethod
    def _truncate_label(cls, label: str) -> str:
        """BigQuery requires column names start with either a letter or
        underscore. To make sure this is always the case, an underscore is prefixed
        to the md5 hash of the original label.

        :param label: expected expression label
        :return: truncated label
        """
        return "_" + hash_from_str(label)

    @classmethod
    def where_latest_partition(
        cls,
        database: Database,
        table: Table,
        query: Select,
        columns: list[ResultSetColumnType] | None = None,
    ) -> Select | None:
        if partition_column := cls.get_time_partition_column(database, table):
            max_partition_id = cls.get_max_partition_id(database, table)
            if max_partition_id is not None:
                query = query.where(
                    column(partition_column)
                    == func.PARSE_DATE("%Y%m%d", max_partition_id)
                )

        return query

    @classmethod
    def get_max_partition_id(
        cls,
        database: Database,
        table: Table,
    ) -> Select | None:
        # Compose schema from catalog and schema
        schema_parts = []
        if table.catalog:
            schema_parts.append(table.catalog)
        if table.schema:
            schema_parts.append(table.schema)
        schema_parts.append("INFORMATION_SCHEMA")
        schema = ".".join(schema_parts)
        # Define a virtual table reference to INFORMATION_SCHEMA.PARTITIONS
        partitions_table = sql_table(
            "PARTITIONS",
            sql_column("partition_id"),
            sql_column("table_name"),
            schema=schema,
        )

        # Build the query
        query = (
            select(func.max(partitions_table.c.partition_id).label("max_partition_id"))
            .where(partitions_table.c.table_name == table.table)
            .where(
                partitions_table.c.partition_id.notin_(
                    ["__NULL__", "__UNPARTITIONED__"]
                )
            )
        )

        # Compile to BigQuery SQL
        compiled_query = query.compile(
            dialect=database.get_dialect(),
            compile_kwargs={"literal_binds": True},
        )

        # Run the query and handle result
        with database.get_raw_connection(
            catalog=table.catalog,
            schema=table.schema,
        ) as conn:
            cursor = conn.cursor()
            cursor.execute(str(compiled_query))
            if row := cursor.fetchone():
                return row[0]
        return None

    @classmethod
    def get_time_partition_column(
        cls,
        database: Database,
        table: Table,
    ) -> str | None:
        with cls.get_engine(
            database, catalog=table.catalog, schema=table.schema
        ) as engine:
            client = cls._get_client(engine, database)
            table_ref = f"{table.schema}.{table.table}"
            if table.catalog:
                table_ref = f"{table.catalog}.{table_ref}"
            bq_table = client.get_table(table_ref)

            if bq_table.time_partitioning:
                return bq_table.time_partitioning.field
        return None

    @classmethod
    def get_extra_table_metadata(
        cls,
        database: Database,
        table: Table,
    ) -> dict[str, Any]:
        from google.api_core.exceptions import NotFound

        payload: dict[str, Any] = {}
        try:
            partition_column = cls.get_time_partition_column(database, table)
        except NotFound:
            # The table was dropped/renamed (or is otherwise not resolvable);
            # partition metadata is optional enrichment, so degrade gracefully.
            logger.warning(
                "BigQuery table %s not found while fetching extra metadata",
                table,
            )
            return payload
        with cls.get_engine(
            database, catalog=table.catalog, schema=table.schema
        ) as engine:
            if partition_column:
                max_partition_id = cls.get_max_partition_id(database, table)
                sql = cls.select_star(
                    database,
                    table,
                    engine.dialect,
                    indent=False,
                    show_cols=False,
                    latest_partition=True,
                )
                payload.update(
                    {
                        "partitions": {
                            "cols": [partition_column],
                            "latest": {partition_column: max_partition_id},
                            "partitionQuery": sql,
                        },
                        "indexes": [
                            {
                                "name": "partitioned",
                                "cols": [partition_column],
                                "type": "partitioned",
                            }
                        ],
                    }
                )
        return payload

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "TIMESTAMP_SECONDS({col})"

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        return "TIMESTAMP_MILLIS({col})"

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        return "TIMESTAMP_MICROS({col})"

    @classmethod
    def df_to_sql(
        cls,
        database: Database,
        table: Table,
        df: pd.DataFrame,
        to_sql_kwargs: dict[str, Any],
    ) -> None:
        """
        Upload data from a Pandas DataFrame to a database.

        Calls `pandas_gbq.DataFrame.to_gbq` which requires `pandas_gbq` to be installed.

        Note this method does not create metadata for the table.

        :param database: The database to upload the data to
        :param table: The table to upload the data to
        :param df: The dataframe with data to be uploaded
        :param to_sql_kwargs: The kwargs to be passed to pandas.DataFrame.to_sql` method
        """
        if not can_upload:
            raise SupersetException(
                "Could not import libraries needed to upload data to BigQuery."
            )

        if not table.schema:
            raise SupersetException("The table schema must be defined")

        to_gbq_kwargs = {}
        with cls.get_engine(
            database,
            catalog=table.catalog,
            schema=table.schema,
        ) as engine:
            to_gbq_kwargs = {
                "destination_table": str(table),
                "project_id": engine.url.host,
            }

        # Add credentials if they are set on the SQLAlchemy dialect.

        if creds := engine.dialect.credentials_info:
            to_gbq_kwargs["credentials"] = (
                service_account.Credentials.from_service_account_info(creds)
            )

        # Only pass through supported kwargs.
        supported_kwarg_keys = {"if_exists"}

        for key in supported_kwarg_keys:
            if key in to_sql_kwargs:
                to_gbq_kwargs[key] = to_sql_kwargs[key]

        pandas_gbq.to_gbq(df, **to_gbq_kwargs)

    @classmethod
    def _get_client(
        cls,
        engine: Engine,
        database: Database,  # pylint: disable=unused-argument
    ) -> bigquery.Client:
        """
        Return the BigQuery client associated with an engine.
        """
        if not dependencies_installed:
            raise SupersetException(
                "Could not import libraries needed to connect to BigQuery."
            )

        project: str | None = engine.url.host or None

        if credentials_info := engine.dialect.credentials_info:
            credentials = service_account.Credentials.from_service_account_info(
                credentials_info
            )
            return bigquery.Client(credentials=credentials, project=project)

        try:
            credentials = google.auth.default()[0]
            return bigquery.Client(credentials=credentials, project=project)
        except google.auth.exceptions.DefaultCredentialsError as ex:
            raise SupersetDBAPIConnectionError(
                "The database credentials could not be found."
            ) from ex

    @classmethod
    def estimate_query_cost(  # pylint: disable=too-many-arguments
        cls,
        database: Database,
        catalog: str | None,
        schema: str,
        sql: str,
        source: utils.QuerySource | None = None,
    ) -> list[dict[str, Any]]:
        """
        Estimate the cost of a multiple statement SQL query.

        :param database: Database instance
        :param catalog: Database project
        :param schema: Database schema
        :param sql: SQL query with possibly multiple statements
        :param source: Source of the query (eg, "sql_lab")
        """
        extra = database.get_extra(source) or {}
        if not cls.get_allow_cost_estimate(extra):
            raise SupersetException("Database does not support cost estimation")

        parsed_script = SQLScript(sql, engine=cls.engine)

        with cls.get_engine(
            database,
            catalog=catalog,
            schema=schema,
            source=source,
        ) as engine:
            client = cls._get_client(engine, database)
            return [
                cls.custom_estimate_statement_cost(
                    cls.process_statement(statement, database),
                    client,
                )
                for statement in parsed_script.statements
            ]

    @classmethod
    def get_default_catalog(cls, database: Database) -> str:
        """
        Get the default catalog.
        """
        url = database.url_object

        # The SQLAlchemy driver accepts both `bigquery://project` (where the project is
        # technically a host) and `bigquery:///project` (where it's a database). But
        # both can be missing, and the project is inferred from the authentication
        # credentials.
        if project := url.host or url.database:
            return project

        with database.get_sqla_engine() as engine:
            client = cls._get_client(engine, database)
            return client.project

    @classmethod
    def get_catalog_names(
        cls,
        database: Database,
        inspector: Inspector,
    ) -> set[str]:
        """
        Get all catalogs.

        In BigQuery, a catalog is called a "project".
        """
        # pylint: disable=import-outside-toplevel
        from google.api_core.exceptions import Forbidden, TooManyRequests

        engine: Engine
        with database.get_sqla_engine() as engine:
            try:
                client = cls._get_client(engine, database)
            except SupersetDBAPIConnectionError:
                logger.warning(
                    "Could not connect to database to get catalogs due to missing "
                    "credentials. This is normal in certain circustances, for example, "
                    "doing an import."
                )
                # return {} here, since it will be repopulated when creds are added
                return set()

            try:
                projects = list(client.list_projects())
            except (Forbidden, TooManyRequests) as ex:
                if isinstance(ex, Forbidden) and not {
                    error.get("reason") for error in ex.errors
                } & {"quotaExceeded", "rateLimitExceeded"}:
                    raise
                raise SupersetDBAPIOperationalError(
                    __(
                        "BigQuery quota exceeded while listing projects. Please "
                        "retry later or request a quota increase from Google Cloud."
                    )
                ) from ex

        return {project.project_id for project in projects}

    @classmethod
    def adjust_engine_params(
        cls,
        uri: URL,
        connect_args: dict[str, Any],
        catalog: str | None = None,
        schema: str | None = None,
    ) -> tuple[URL, dict[str, Any]]:
        if not uri.host:
            # Triple-slash form (e.g., bigquery:///project): project is in database.
            default_catalog = uri.database
            default_schema = None
        else:
            # Standard forms: bigquery://project, bigquery://project/dataset
            default_catalog = uri.host
            default_schema = uri.database or None  # coerce empty string to None

        uri = uri.set(
            host=catalog or default_catalog,
            database=schema or default_schema,
        )

        return uri, connect_args

    @classmethod
    def get_schema_from_engine_params(
        cls,
        sqlalchemy_uri: URL,
        connect_args: dict[str, Any],
    ) -> str | None:
        """
        Return the default dataset encoded in a ``bigquery://project/dataset`` URI.

        The BigQuery SQLAlchemy driver uses the URL ``database`` component as the
        default dataset, but only when ``host`` (the project) is also present.
        The triple-slash form ``bigquery:///project`` puts the project in
        ``database`` with no host, so we guard against misidentifying it as a
        dataset.
        """
        if sqlalchemy_uri.host and sqlalchemy_uri.database:
            return sqlalchemy_uri.database
        return None

    @classmethod
    def get_allow_cost_estimate(cls, extra: dict[str, Any]) -> bool:
        return True

    @classmethod
    def get_query_warning_check(cls) -> QueryCostThresholdCheck | None:
        """Opt only the verified BigQueryEngineSpec into native cost warnings."""
        return (
            QueryCostThresholdCheck("bytes_processed")
            if cls is BigQueryEngineSpec
            else None
        )

    @classmethod
    def estimate_query_cost_for_warning(
        cls,
        database: Database,
        catalog: str | None,
        schema: str,
        sql: str,
    ) -> QueryCostEstimate:
        """Dry-run with the execution connection's client and job defaults."""
        if cls.get_query_warning_check() is None or not dependencies_installed:
            return QueryCostEstimate()
        script = SQLScript(sql, engine=cls.engine)
        if not is_read_only_warning_query(script):
            return QueryCostEstimate()
        with database.get_raw_connection(
            catalog=catalog, schema=schema, source=utils.QuerySource.SQL_LAB
        ) as connection:
            dbapi_connection = connection.driver_connection
            if not isinstance(dbapi_connection, bigquery_dbapi.Connection):
                return QueryCostEstimate()
            # google-cloud-bigquery's DB-API has no public client accessor.
            # Tested with the minimum supported SDK/driver and installed versions.
            client = getattr(dbapi_connection, "_client", None)
            if not isinstance(client, bigquery.Client):
                return QueryCostEstimate()
            # The SDK accepts final SQL directly. Only DB-API execution escapes %.
            try:
                job = client.query(
                    cls.process_statement(script.statements[0], database),
                    job_config=bigquery.QueryJobConfig(dry_run=True),
                    job_retry=None,
                )
            except (BadRequest, NotFound, ServerError, RetryError) as ex:
                cause = ex.cause if isinstance(ex, RetryError) else ex
                if isinstance(cause, (BadRequest, NotFound)):
                    raise warning_query_error(database, cause) from ex
                if not isinstance(
                    cause,
                    (
                        InternalServerError,
                        BadGateway,
                        ServiceUnavailable,
                        GatewayTimeout,
                    ),
                ):
                    raise
                return QueryCostEstimate(
                    unavailable_reason=__(
                        "BigQuery is temporarily unable to provide "
                        "a query cost estimate."
                    )
                )
            return cls._query_cost_warning_estimate(job)

    @staticmethod
    def _query_cost_warning_estimate(job: bigquery.QueryJob) -> QueryCostEstimate:
        """Read response statistics without rounding or SDK integer coercion."""
        # The public serializer omits response statistics, and the SDK exposes
        # neither accuracy nor row-security metadata through public accessors.
        resource = getattr(job, "_properties", {})
        if not isinstance(resource, dict):
            return QueryCostEstimate()
        statistics = resource.get("statistics", {})
        if not isinstance(statistics, dict):
            return QueryCostEstimate()
        query_statistics = statistics.get("query", {})
        row_security_statistics = statistics.get("rowLevelSecurityStatistics", {})
        if not isinstance(query_statistics, dict) or not isinstance(
            row_security_statistics, dict
        ):
            return QueryCostEstimate()
        accuracy = query_statistics.get("totalBytesProcessedAccuracy")
        row_security_applied = row_security_statistics.get("rowLevelSecurityApplied")
        if row_security_applied is not None and not isinstance(
            row_security_applied, bool
        ):
            return QueryCostEstimate()
        if row_security_applied is True:
            return QueryCostEstimate(
                unavailable_reason=__(
                    "BigQuery cannot provide an estimate when row-level "
                    "security hides usage."
                )
            )
        bytes_processed = query_statistics.get("totalBytesProcessed")
        # The REST API represents int64 byte counts as decimal strings.
        if isinstance(bytes_processed, str) and re.fullmatch(
            r"[0-9]+", bytes_processed
        ):
            try:
                bytes_processed = int(bytes_processed)
            except ValueError:
                bytes_processed = None
        if isinstance(bytes_processed, bool) or not isinstance(bytes_processed, int):
            bytes_processed = None
        return QueryCostEstimate.from_value(
            bytes_processed,
            accuracy if isinstance(accuracy, str) else None,
        )

    @classmethod
    def custom_estimate_statement_cost(
        cls,
        statement: str,
        client: bigquery.Client,
    ) -> dict[str, Any]:
        """
        Custom version that receives a client instead of a cursor.
        """
        job_config = bigquery.QueryJobConfig(dry_run=True)
        query_job = client.query(statement, job_config=job_config)

        # Format Bytes.
        # TODO: Humanize in case more db engine specs need to be added,
        # this should be made a function outside this scope.
        byte_division = 1024
        query_bytes_processed = getattr(query_job, "total_bytes_processed", None)
        if isinstance(query_bytes_processed, int) and not isinstance(
            query_bytes_processed, bool
        ):
            if query_bytes_processed // byte_division == 0:
                byte_type = "B"
                total_bytes_processed: int | float = query_bytes_processed
            elif query_bytes_processed // (byte_division**2) == 0:
                byte_type = "KB"
                total_bytes_processed = round(query_bytes_processed / byte_division, 2)
            elif query_bytes_processed // (byte_division**3) == 0:
                byte_type = "MB"
                total_bytes_processed = round(
                    query_bytes_processed / (byte_division**2), 2
                )
            else:
                byte_type = "GB"
                total_bytes_processed = round(
                    query_bytes_processed / (byte_division**3), 2
                )

            return {f"{byte_type} Processed": total_bytes_processed}
        return {}

    @classmethod
    def query_cost_formatter(
        cls, raw_cost: list[dict[str, Any]]
    ) -> list[dict[str, str]]:
        return [{k: str(v) for k, v in row.items()} for row in raw_cost]

    @classmethod
    def build_sqlalchemy_uri(
        cls,
        parameters: BigQueryParametersType,
        encrypted_extra: dict[str, Any] | None = None,
    ) -> str:
        query = parameters.get("query", {})
        query_params = urllib.parse.urlencode(query)

        if encrypted_extra:
            credentials_info = encrypted_extra.get("credentials_info")
            if isinstance(credentials_info, str):
                credentials_info = json.loads(credentials_info)
            project_id = credentials_info.get("project_id")
        if not encrypted_extra:
            raise ValidationError("Missing service credentials")

        if project_id:
            return f"{cls.default_driver}://{project_id}/?{query_params}"

        raise ValidationError("Invalid service credentials")

    @classmethod
    def get_parameters_from_uri(
        cls,
        uri: str,
        encrypted_extra: dict[str, Any] | None = None,
    ) -> Any:
        value = make_url_safe(uri)

        # Building parameters from encrypted_extra and uri
        if encrypted_extra:
            # ``value.query`` needs to be explicitly converted into a dict (from an
            # ``immutabledict``) so that it can be JSON serialized
            return {**encrypted_extra, "query": dict(value.query)}

        raise ValidationError("Invalid service credentials")

    @classmethod
    def get_dbapi_exception_mapping(cls) -> dict[type[Exception], type[Exception]]:
        # pylint: disable=import-outside-toplevel
        from google.auth.exceptions import DefaultCredentialsError, RefreshError

        return {
            DefaultCredentialsError: SupersetDBAPIConnectionError,
            # e.g. ``invalid_grant: Invalid JWT Signature`` after the service
            # account key was rotated or revoked
            RefreshError: SupersetDBAPICredentialsError,
        }

    @classmethod
    def validate_parameters(
        cls,
        properties: BasicPropertiesType,  # pylint: disable=unused-argument
    ) -> list[SupersetError]:
        return []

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
            openapi_version="3.0.0",
            plugins=[ma_plugin],
        )

        ma_plugin.init_spec(spec)
        ma_plugin.converter.add_attribute_function(encrypted_field_properties)
        spec.components.schema(cls.__name__, schema=cls.parameters_schema)
        return spec.to_dict()["components"]["schemas"][cls.__name__]

    @classmethod
    def select_star(  # pylint: disable=too-many-arguments
        cls,
        database: Database,
        table: Table,
        dialect: Dialect,
        limit: int = 100,
        show_cols: bool = False,
        indent: bool = True,
        latest_partition: bool = True,
        cols: list[ResultSetColumnType] | None = None,
    ) -> str:
        """
        Remove array structures from `SELECT *`.

        BigQuery supports structures and arrays of structures, eg:

            author STRUCT<name STRING, email STRING>
            trailer ARRAY<STRUCT<key STRING, value STRING>>

        When loading metadata for a table each key in the struct is displayed as a
        separate pseudo-column, eg:

            - author
            - author.name
            - author.email
            - trailer
            - trailer.key
            - trailer.value

        When generating the `SELECT *` statement we want to remove any keys from
        structs inside an array, since selecting them results in an error. The correct
        select statement should look like this:

            SELECT
              `author`,
              `author`.`name`,
              `author`.`email`,
              `trailer`
            FROM
              table

        Selecting `trailer.key` or `trailer.value` results in an error, as opposed to
        selecting `author.name`, since they are keys in a structure inside an array.

        This method removes any array pseudo-columns.
        """
        if cols:
            # For arrays of structs, remove the child columns, otherwise the query
            # will fail.
            array_prefixes = {
                col["column_name"]
                for col in cols
                if isinstance(col["type"], sqltypes.ARRAY)
            }
            cols = [
                col
                for col in cols
                if "." not in col["column_name"]
                or col["column_name"].split(".")[0] not in array_prefixes
            ]

        return super().select_star(
            database,
            table,
            dialect,
            limit,
            show_cols,
            indent,
            latest_partition,
            cols,
        )

    @classmethod
    def _get_fields(cls, cols: list[ResultSetColumnType]) -> list[Any]:
        """
        Label columns using their fully qualified name.

        BigQuery supports columns of type `struct`, which are basically dictionaries.
        When loading metadata for a table with struct columns, each key in the struct
        is displayed as a separate pseudo-column, eg:

            author STRUCT<name STRING, email STRING>

        Will be shown as 3 columns:

            - author
            - author.name
            - author.email

        If we select those fields:

            SELECT `author`, `author`.`name`, `author`.`email` FROM table

        The resulting columns will be called "author", "name", and "email", This may
        result in a clash with other columns. To prevent that, we explicitly label
        the columns using their fully qualified name, so we end up with "author",
        "author__name" and "author__email", respectively.
        """
        return [
            column(c["column_name"]).label(c["column_name"].replace(".", "__"))
            for c in cols
        ]

    @classmethod
    def expand_nested_columns(
        cls,
        cursor: Any,
        columns: list[ResultSetColumnType],
    ) -> list[ResultSetColumnType]:
        """
        Add the STRUCT members that ``cursor.description`` drops as dotted
        columns, matching what the inspector returns for physical tables.
        """
        schema = cls._get_cursor_schema(cursor)
        if not schema or len(schema) != len(columns):
            return columns
        taken = {col["column_name"] for col in columns}
        expanded: list[ResultSetColumnType] = []
        for col, field in zip(columns, schema, strict=True):
            expanded.append(col)
            expanded.extend(cls._expand_schema_field(field, col["column_name"], taken))
        return expanded

    @staticmethod
    def _get_cursor_schema(cursor: Any) -> list[Any] | None:
        # The DB-API cursor keeps the RowIterator of the last execute(), whose
        # schema still has the nested fields that cursor.description drops; the
        # public query_job property would cost an extra API call
        rows = getattr(cursor, "_query_rows", None)
        schema = getattr(rows, "schema", None)
        return list(schema) if schema else None

    @classmethod
    def _expand_schema_field(
        cls,
        field: Any,
        prefix: str,
        taken: set[str],
    ) -> list[ResultSetColumnType]:
        if field.field_type not in {"RECORD", "STRUCT"} or field.mode == "REPEATED":
            return []
        columns: list[ResultSetColumnType] = []
        for child in field.fields:
            name = f"{prefix}.{child.name}"
            if name in taken:
                continue
            taken.add(name)
            # the inspector types REPEATED members as ARRAY
            repeated = child.mode == "REPEATED"
            spec = None if repeated else cls.get_column_spec(child.field_type)
            is_dttm = bool(spec and spec.is_dttm)
            columns.append(
                ResultSetColumnType(
                    name=name,
                    column_name=name,
                    type="ARRAY" if repeated else child.field_type,
                    type_generic=utils.GenericDataType.TEMPORAL
                    if is_dttm
                    else (spec.generic_type if spec else None),
                    is_dttm=is_dttm,
                    nested_field=True,
                )
            )
            columns.extend(cls._expand_schema_field(child, name, taken))
        return columns

    @classmethod
    def parse_error_exception(cls, exception: Exception) -> Exception:
        try:
            return type(exception)(str(exception).splitlines()[0].strip())
        except Exception:  # pylint: disable=broad-except
            # If for some reason we get an exception, for example, no new line
            # We will return the original exception
            return exception

    @staticmethod
    def _information_schema_ref(schema: str, catalog: str | None) -> str:
        escaped_schema = schema.replace("`", "``")
        if catalog:
            escaped_catalog = catalog.replace("`", "``")
            return f"`{escaped_catalog}.{escaped_schema}.INFORMATION_SCHEMA.TABLES`"
        return f"`{escaped_schema}.INFORMATION_SCHEMA.TABLES`"

    @classmethod
    def get_materialized_view_names(
        cls,
        database: Database,
        inspector: Inspector,
        schema: str | None,
    ) -> set[str]:
        """
        Get all materialized views from BigQuery.

        BigQuery materialized views are not returned by the standard
        get_view_names() method, so we need to query INFORMATION_SCHEMA directly.
        """
        if not schema:
            return set()

        catalog = database.get_default_catalog()
        information_schema = cls._information_schema_ref(schema, catalog)
        query = f"""
        SELECT table_name
        FROM {information_schema}
        WHERE table_type = 'MATERIALIZED VIEW'
        """  # noqa: S608

        materialized_views = set()
        try:
            with database.get_raw_connection(catalog=catalog, schema=schema) as conn:
                cursor = conn.cursor()
                cursor.execute(query)
                materialized_views = {row[0] for row in cursor.fetchall()}
        except Exception:
            # If we can't fetch materialized views, return empty set
            logger.warning(
                "Unable to fetch materialized views for schema %s",
                schema,
                exc_info=True,
            )

        return materialized_views

    @classmethod
    def get_view_names(
        cls,
        database: Database,
        inspector: Inspector,
        schema: str | None,
    ) -> set[str]:
        """
        Get all views from BigQuery, excluding materialized views.

        BigQuery's standard view discovery includes materialized views,
        but we want to separate them for proper categorization.
        """
        if not schema:
            return set()

        catalog = database.get_default_catalog()
        information_schema = cls._information_schema_ref(schema, catalog)
        query = f"""
        SELECT table_name
        FROM {information_schema}
        WHERE table_type = 'VIEW'
        """  # noqa: S608

        views = set()
        try:
            with database.get_raw_connection(catalog=catalog, schema=schema) as conn:
                cursor = conn.cursor()
                cursor.execute(query)
                views = {row[0] for row in cursor.fetchall()}
        except Exception:
            # If we can't fetch views, fall back to the default implementation
            logger.warning(
                "Unable to fetch views for schema %s, falling back to default",
                schema,
                exc_info=True,
            )
            return super().get_view_names(database, inspector, schema)

        return views
