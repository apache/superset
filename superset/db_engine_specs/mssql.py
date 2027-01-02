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
from datetime import datetime
from re import Pattern
from typing import Any, Optional

from flask_babel import gettext as __, lazy_gettext as _
from sqlalchemy import types
from sqlalchemy.dialects.mssql.base import SMALLDATETIME
from sqlalchemy.engine.url import URL

from superset.constants import TimeGrain
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    BasicParametersMixin,
    BasicParametersSchema,
    BasicParametersType,
    BasicPropertiesType,
    ColumnTypeMapping,
    DatabaseCategory,
)
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.models.sql_types.mssql_sql_types import GenericString, GUID
from superset.utils.core import GenericDataType

logger = logging.getLogger(__name__)


# Regular expressions to catch custom errors.
#
# pymssql reports FreeTDS DB-Lib messages. Older FreeTDS builds call the server
# "Adaptive Server" while the builds bundled with pymssql 2.3+ say "TDS server",
# and the trailing errno differs per platform (61/60 on macOS, 111/110 on Linux).
# The SQL Server text of a login failure is not always included, so a failed
# login is also recognized by its DB-Lib message 20018 at severity 14, and an
# unknown database (server error 4060, severity 11) by a severity-11 message
# reported ahead of it. The pyodbc variants carry the SQL Server text verbatim.
CONNECTION_UNKNOWN_DATABASE_REGEX = re.compile(
    r'Cannot open database ".*?" requested by the login'
    r"|DB-Lib error message 20018, severity 11:.*?"
    r"DB-Lib error message 20018, severity 14:",
    re.DOTALL,
)
CONNECTION_ACCESS_DENIED_REGEX = re.compile(
    r"Login failed for user '.*?'"
    r"|DB-Lib error message 20018, severity 14:"
    r"|Adaptive Server connection failed"
)
CONNECTION_INVALID_HOSTNAME_REGEX = re.compile(
    r"(?:Adaptive|TDS) [Ss]erver is unavailable or does not exist "
    r"\((?P<hostname>[^)]*)\)(?!.*Net-Lib error).*$",
    re.DOTALL,
)
CONNECTION_PORT_CLOSED_REGEX = re.compile(
    r"Net-Lib error during Connection refused \((?:61|111)\)"
)
CONNECTION_HOST_DOWN_REGEX = re.compile(
    r"Net-Lib error during (?:Operation|Connection) timed out \((?:60|110)\)"
)


class MssqlEngineSpec(BasicParametersMixin, BaseEngineSpec):
    engine = "mssql"
    engine_name = "Microsoft SQL Server"

    # AVG() returns the input's integer type here (AVG(bit) errors), so
    # integer inputs are cast to decimal to keep the fractional mean.
    avg_integer_cast = types.Numeric(38, 6)

    # SQL Server quotes identifiers with square brackets; only the closing bracket
    # needs escaping (by doubling).
    identifier_quote_start: str = "["
    identifier_quote_end: str = "]"

    # Enables the dynamic connection form: the recommended pymssql driver uses a
    # standard host/port/username/password/database URI, so ``BasicParametersMixin``
    # can build it as ``mssql+pymssql://user:pass@host:port/db``.
    default_driver = "pymssql"
    # pymssql negotiates TLS at the TDS protocol level rather than through a URI
    # query parameter, so there is no encryption flag to inject into the URL and
    # the form does not offer an SSL toggle.
    parameters_schema = BasicParametersSchema(exclude=("encryption",))
    sqlalchemy_uri_placeholder = (
        "mssql+pymssql://user:password@host:port/dbname[?key=value&key=value...]"
    )
    # URI query parameters that only tune a connection (timeouts, character set,
    # ...); ``get_connection_identity`` ignores them, so editing only these keeps
    # the stored password reusable. pymssql passes URI query parameters as
    # ``connect()`` keyword arguments (which include ``host``/``server``/``port``)
    # and pyodbc folds them into the ODBC connection string, so only options that
    # cannot redirect the connection or weaken its encryption are listed.
    connection_tuning_query_params: frozenset[str] = frozenset(
        {"appname", "autocommit", "charset", "login_timeout", "tds_version", "timeout"}
    )

    metadata = {
        "description": (
            "Microsoft SQL Server is a relational database management system."
        ),
        "logo": "msql.png",
        "homepage_url": "https://www.microsoft.com/en-us/sql-server",
        "categories": [
            DatabaseCategory.TRADITIONAL_RDBMS,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["pymssql"],
        "connection_string": "mssql+pymssql://{username}:{password}@{host}:{port}/{database}",
        "default_port": 1433,
        "drivers": [
            {
                "name": "pymssql",
                "pypi_package": "pymssql",
                "connection_string": "mssql+pymssql://{username}:{password}@{host}:{port}/{database}",
                "is_recommended": True,
            },
            {
                "name": "pyodbc",
                "pypi_package": "pyodbc",
                "connection_string": "mssql+pyodbc:///?odbc_connect=Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3BServer%3Dtcp%3A%3C{host}%3E%2C1433%3BDatabase%3D{database}%3BUid%3D{username}%3BPwd%3D{password}%3BEncrypt%3Dyes%3BConnection+Timeout%3D30",
                "is_recommended": False,
                "notes": (
                    "Connection string must be URL-encoded. "
                    "Special characters like @ need encoding."
                ),
            },
        ],
        "docs_url": "https://docs.sqlalchemy.org/en/20/core/engines.html#escaping-special-characters-such-as-signs-in-passwords",
    }

    max_column_name_length = 128
    allows_cte_in_subquery = False
    supports_multivalues_insert = True
    supports_cancel_on_live_cursor = True

    # T-SQL's IS keyword only supports NULL checks (IS [NOT] NULL); there is
    # no generic IS <literal> predicate, so a boolean filter compiled with
    # SQLAlchemy's default IS true/false emits invalid syntax (IS 1 / IS 0).
    use_equality_for_boolean_filters = True

    @classmethod
    def can_cancel_live_cursor(cls, driver: str, cursor: Any) -> bool:
        """Only pyodbc's ``cancel()`` (ODBC SQLCancel) is safe across threads."""
        return driver == "pyodbc" and super().can_cancel_live_cursor(driver, cursor)

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "DATEADD(SECOND, \
            DATEDIFF(SECOND, '2000-01-01', {col}), '2000-01-01')",
        TimeGrain.MINUTE: "DATEADD(MINUTE, DATEDIFF(MINUTE, 0, {col}), 0)",
        TimeGrain.FIVE_MINUTES: "DATEADD(MINUTE, \
            DATEDIFF(MINUTE, 0, {col}) / 5 * 5, 0)",
        TimeGrain.TEN_MINUTES: "DATEADD(MINUTE, \
            DATEDIFF(MINUTE, 0, {col}) / 10 * 10, 0)",
        TimeGrain.FIFTEEN_MINUTES: "DATEADD(MINUTE, \
            DATEDIFF(MINUTE, 0, {col}) / 15 * 15, 0)",
        TimeGrain.THIRTY_MINUTES: "DATEADD(MINUTE, \
            DATEDIFF(MINUTE, 0, {col}) / 30 * 30, 0)",
        TimeGrain.HOUR: "DATEADD(HOUR, DATEDIFF(HOUR, 0, {col}), 0)",
        TimeGrain.DAY: "DATEADD(DAY, DATEDIFF(DAY, 0, {col}), 0)",
        TimeGrain.WEEK: "DATEADD(DAY, 1 - DATEPART(WEEKDAY, {col}),"
        " DATEADD(DAY, DATEDIFF(DAY, 0, {col}), 0))",
        TimeGrain.MONTH: "DATEADD(MONTH, DATEDIFF(MONTH, 0, {col}), 0)",
        TimeGrain.QUARTER: "DATEADD(QUARTER, DATEDIFF(QUARTER, 0, {col}), 0)",
        TimeGrain.YEAR: "DATEADD(YEAR, DATEDIFF(YEAR, 0, {col}), 0)",
        TimeGrain.WEEK_STARTING_SUNDAY: "DATEADD(DAY, -1,"
        " DATEADD(WEEK, DATEDIFF(WEEK, 0, {col}), 0))",
        TimeGrain.WEEK_STARTING_MONDAY: "DATEADD(WEEK,"
        " DATEDIFF(WEEK, 0, DATEADD(DAY, -1, {col})), 0)",
    }

    column_type_mappings: tuple[ColumnTypeMapping, ...] = (
        # T-SQL `timestamp` is a synonym for `rowversion`, a binary(8) version
        # stamp with no date or time in it. SQLAlchemy's own `TIMESTAMP` type
        # can't render string literals, so `String` keeps text filters compiling.
        (
            re.compile(r"^(timestamp|rowversion)\b", re.IGNORECASE),
            types.String(),
            GenericDataType.STRING,
        ),
        (
            re.compile(r"^smalldatetime.*", re.IGNORECASE),
            SMALLDATETIME(),
            GenericDataType.TEMPORAL,
        ),
        (
            re.compile(r"^uniqueidentifier.*", re.IGNORECASE),
            GUID(),
            GenericDataType.STRING,
        ),
        (
            # the type of every string column in a virtual dataset
            re.compile(r"^string", re.IGNORECASE),
            GenericString(),
            GenericDataType.STRING,
        ),
    )

    custom_errors: dict[Pattern[str], tuple[str, SupersetErrorType, dict[str, Any]]] = {
        # must precede the access denied pattern: a login to an unknown
        # database also reports the generic login failure
        CONNECTION_UNKNOWN_DATABASE_REGEX: (
            _('Unable to connect to database "%(database)s".'),
            SupersetErrorType.CONNECTION_UNKNOWN_DATABASE_ERROR,
            {"invalid": ["database"]},
        ),
        CONNECTION_ACCESS_DENIED_REGEX: (
            _('Either the username "%(username)s" or the password is incorrect.'),
            SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            {"invalid": ["username", "password"]},
        ),
        CONNECTION_INVALID_HOSTNAME_REGEX: (
            _('The hostname "%(hostname)s" cannot be resolved.'),
            SupersetErrorType.CONNECTION_INVALID_HOSTNAME_ERROR,
            {"invalid": ["host"]},
        ),
        CONNECTION_PORT_CLOSED_REGEX: (
            _('Port %(port)s on hostname "%(hostname)s" refused the connection.'),
            SupersetErrorType.CONNECTION_PORT_CLOSED_ERROR,
            {"invalid": ["host", "port"]},
        ),
        CONNECTION_HOST_DOWN_REGEX: (
            _(
                'The host "%(hostname)s" might be down, and can\'t be '
                "reached on port %(port)s."
            ),
            SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
            {"invalid": ["host", "port"]},
        ),
    }

    @classmethod
    def get_connection_identity(cls, uri: URL, connect_args: dict[str, Any]) -> URL:
        return uri.difference_update_query(cls.connection_tuning_query_params)

    @classmethod
    def get_parameters_from_uri(
        cls, uri: str, encrypted_extra: Optional[dict[str, Any]] = None
    ) -> BasicParametersType:
        parameters = super().get_parameters_from_uri(uri, encrypted_extra)
        # ``encryption`` is not part of the parameters schema. The base
        # implementation derives it from an ``all(...)`` over the (empty)
        # ``encryption_parameters``, which would vacuously return True; dropping
        # it keeps edit-mode saves loadable by ``parameters_schema``.
        parameters.pop("encryption", None)
        return parameters

    @classmethod
    def validate_parameters(
        cls, properties: BasicPropertiesType
    ) -> list[SupersetError]:
        host = properties.get("parameters", {}).get("host") or ""
        if "\\" in host:
            # a named instance (``host\INSTANCE``) would otherwise be reported
            # as an unresolvable hostname
            return [
                SupersetError(
                    message=__(
                        "Named instances can't be entered as the host. Enter "
                        "only the host and the port the instance listens on, "
                        "or connect with a SQLAlchemy URI instead."
                    ),
                    error_type=SupersetErrorType.CONNECTION_INVALID_HOSTNAME_ERROR,
                    level=ErrorLevel.ERROR,
                    extra={"invalid": ["host"]},
                )
            ]
        return super().validate_parameters(properties)

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "dateadd(S, {col}, '1970-01-01')"

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        # The generic template divides by 1000 first, and T-SQL integer
        # division truncates toward zero, so every row lost its
        # milliseconds and pre-1970 values rounded up into the next
        # second. Adding the whole seconds and the signed remainder
        # separately reconstructs the value exactly: ``%`` keeps the
        # dividend's sign, so quotient and remainder agree for negative
        # values too. The column is cast to BIGINT in both places
        # because T-SQL has no ``%`` for FLOAT (or REAL), so a float
        # epoch column would error instead of converting. A direct
        # ``DATEADD(MILLISECOND, {col}, ...)`` is not an option either,
        # as its number argument is an ``int`` and an epoch_ms value
        # for a present-day date overflows it. The base is cast to
        # DATETIME2 because a string literal resolves to ``datetime``,
        # whose 1/300-second grid rounds milliseconds to
        # .000/.003/.007.
        return (
            "DATEADD(MILLISECOND, CAST({col} AS BIGINT) % 1000, "
            "DATEADD(SECOND, CAST({col} AS BIGINT) / 1000, "
            "CAST('1970-01-01' AS DATETIME2(3))))"
        )

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        # Same quotient-plus-remainder split as ``epoch_ms_to_dttm``,
        # including the BIGINT cast for float columns. DATETIME2(6) is
        # required here rather than just preferred: DATEADD does not
        # accept a microsecond datepart on a ``datetime`` value at all.
        return (
            "DATEADD(MICROSECOND, CAST({col} AS BIGINT) % 1000000, "
            "DATEADD(SECOND, CAST({col} AS BIGINT) / 1000000, "
            "CAST('1970-01-01' AS DATETIME2(6))))"
        )

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: Optional[dict[str, Any]] = None
    ) -> Optional[str]:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, types.Date):
            return f"CONVERT(DATE, '{dttm.date().isoformat()}', 23)"
        if isinstance(sqla_type, SMALLDATETIME):
            datetime_formatted = dttm.isoformat(sep=" ", timespec="seconds")
            return f"""CONVERT(SMALLDATETIME, '{datetime_formatted}', 20)"""
        if isinstance(sqla_type, types.DateTime):
            datetime_formatted = dttm.isoformat(timespec="milliseconds")
            return f"""CONVERT(DATETIME, '{datetime_formatted}', 126)"""
        return None

    @classmethod
    def fetch_data(
        cls, cursor: Any, limit: Optional[int] = None
    ) -> list[tuple[Any, ...]]:
        data = super().fetch_data(cursor, limit)
        # Lists of `pyodbc.Row` need to be unpacked further
        return cls.pyodbc_rows_to_tuples(data)

    @classmethod
    def get_catalog_from_engine_params(
        cls,
        sqlalchemy_uri: URL,
        connect_args: dict[str, Any],
    ) -> str | None:
        """
        Resolve the database from genuine, statically-configured connection
        settings only, checked in the order the actual connection is built --
        not the order that's easiest to read in Python.

        ``pyodbc.connect()`` always appends ``connect_args`` as extra
        "key=value;" pairs onto whatever positional connection string
        SQLAlchemy already built, and per the ODBC specification a driver
        resolves a repeated keyword to its *first* occurrence. So whichever
        database is already baked into that positional string always wins
        over ``connect_args["database"]``, which only takes effect when the
        built string doesn't specify a database at all. Verified empirically
        against a real SQL Server + the actual Microsoft ODBC Driver 18 for
        SQL Server: a ``Database=`` embedded in ``odbc_connect`` or the URL
        wins over a conflicting ``connect_args["database"]`` every time --
        even an *empty* ``Database=`` wins and silently suppresses
        ``connect_args``, since the driver stops at the first occurrence of
        the keyword regardless of its value.

        Within that positional string itself, precedence is, in order:

        - ``odbc_connect``, which becomes the *entire* string and makes
          SQLAlchemy ignore the URL's own host/database/query entirely.
        - A ``database`` *query parameter* on the URL (e.g.
          ``?database=foo``), which ``PyODBCConnector.create_connect_args``
          merges into its working options *after* the URL's own path-segment
          database -- so it silently overrides a conflicting path segment,
          not just a missing one. Verified against SQLAlchemy 2.0.52:
          ``mssql+pyodbc://u:p@host/path_db?database=query_db`` builds
          ``Database=query_db``, never ``path_db``.
        - The URL's own path-segment database (``sqlalchemy_uri.database``),
          used only when there's no ``database`` query parameter.

        Only ``Database=`` is recognized inside ``odbc_connect`` --
        ``Initial Catalog=`` is an OLEDB/ADO.NET connection-string keyword,
        not an ODBC one. Microsoft's own ODBC Driver for SQL Server keyword
        reference does not list it, and empirically the driver silently
        ignores it (falls back to the login's default database) when it's
        the only database-selecting keyword present -- so treating it as
        authoritative here would report a catalog the real connection never
        actually uses.

        Returns None when none of these statically state a database -- e.g.
        a host/DSN-only URI that relies on the SQL login's server-side
        default database, or an ``odbc_connect`` string with an explicit but
        empty ``Database=``. That default is only known to SQL Server
        itself, at connect time; resolving it would require a live query,
        which this method deliberately does not perform.
        """
        odbc_connect = sqlalchemy_uri.query.get("odbc_connect", "")
        if isinstance(odbc_connect, str) and odbc_connect:
            found, database = cls._parse_odbc_connect_database(odbc_connect)
            if found:
                # odbc_connect is the entire connection string, checked by
                # the driver before connect_args is ever appended -- so its
                # own Database= (present at all, even empty) is final.
                return database
        elif (
            isinstance(query_database := sqlalchemy_uri.query.get("database"), str)
            and query_database
        ):
            # A "database" query parameter is merged into the URL's own
            # options *after* the path segment, so it overrides -- not just
            # supplements -- sqlalchemy_uri.database in the built string.
            return query_database
        elif sqlalchemy_uri.database:
            return sqlalchemy_uri.database

        if isinstance(database := connect_args.get("database"), str) and database:
            return database

        return None

    @staticmethod
    def _parse_odbc_connect_database(odbc_connect: str) -> tuple[bool, str | None]:
        """
        Parse a ``Database=`` entry out of a raw ODBC connection string,
        respecting brace-quoted (``{...}``) values that may themselves
        contain a literal ``;`` (e.g. ``Database={my;db}``).

        Returns ``(found, value)``. ``found`` is True as soon as a
        ``Database=`` keyword appears at all -- even with an empty value --
        because the ODBC "first occurrence wins" rule means the driver
        resolves the keyword right there and never actually reaches a later
        ``connect_args["database"]``; callers must not fall back to
        ``connect_args`` in that case, only when ``found`` is False.
        """
        parts = []
        current: list[str] = []
        depth = 0
        for char in odbc_connect:
            if char == "{":
                depth += 1
                current.append(char)
            elif char == "}":
                depth = max(0, depth - 1)
                current.append(char)
            elif char == ";" and depth == 0:
                parts.append("".join(current))
                current = []
            else:
                current.append(char)
        parts.append("".join(current))

        for part in parts:
            key, _, value = part.partition("=")
            key = key.strip().lower()
            value = value.strip()
            if value.startswith("{") and value.endswith("}") and len(value) >= 2:
                value = value[1:-1]
            if key == "database":
                return True, value or None

        return False, None

    @classmethod
    def extract_error_message(cls, ex: Exception) -> str:
        if str(ex).startswith("(8155,"):
            return (
                f"{cls.engine} error: All your SQL functions need to "  # noqa: S608
                "have an alias on MSSQL. For example: SELECT COUNT(*) AS C1 FROM TABLE1"
            )
        return f"{cls.engine} error: {cls._extract_error_message(ex)}"


class AzureSynapseSpec(MssqlEngineSpec):
    supports_cancel_on_live_cursor = False

    engine = "mssql"
    engine_name = "Azure Synapse"
    default_driver = "pyodbc"
    sqlalchemy_uri_placeholder = (
        "mssql+pyodbc://user:password@host:port/dbname[?key=value&key=value...]"
    )

    @classmethod
    def parameters_json_schema(cls) -> Any:
        """
        Keep Azure Synapse on the SQLAlchemy URI form.

        Synapse connects through pyodbc with ODBC-specific query parameters
        (driver, encryption, authentication) that the dynamic form can't express,
        and a dynamic-form submission for the ``mssql`` engine resolves to
        ``MssqlEngineSpec``, which builds a pymssql URI.
        """
        return None

    metadata = {
        "description": (
            "Azure Synapse Analytics is a cloud-based enterprise data warehouse "
            "from Microsoft that combines big data and data warehousing."
        ),
        "logo": "azure.svg",
        "homepage_url": "https://azure.microsoft.com/en-us/products/synapse-analytics/",
        "categories": [
            DatabaseCategory.CLOUD_DATA_WAREHOUSES,
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["pymssql"],
        "connection_string": (
            "mssql+pymssql://{username}@{server}:{password}@"
            "{server}.database.windows.net:1433/{database}"
        ),
    }
