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
import unittest.mock as mock
from datetime import datetime
from textwrap import dedent
from typing import Any, Optional

import pytest
from sqlalchemy import column, table
from sqlalchemy.dialects import mssql
from sqlalchemy.dialects.mssql import (
    DATE,
    NTEXT,
    NVARCHAR,
    pymssql,
    pyodbc,
    TEXT,
    VARCHAR,
)
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.sql import select
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.types import DateTime, String, TypeEngine, UnicodeText

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.models.sql_types.mssql_sql_types import GenericString, GUID
from superset.utils.core import GenericDataType
from tests.unit_tests.db_engine_specs.utils import (
    assert_column_spec,
    assert_convert_dttm,
)
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "native_type,sqla_type,attrs,generic_type,is_dttm",
    [
        ("CHAR", String, None, GenericDataType.STRING, False),
        ("CHAR(10)", String, None, GenericDataType.STRING, False),
        ("VARCHAR", String, None, GenericDataType.STRING, False),
        ("VARCHAR(10)", String, None, GenericDataType.STRING, False),
        ("TEXT", String, None, GenericDataType.STRING, False),
        ("NCHAR(10)", UnicodeText, None, GenericDataType.STRING, False),
        ("NVARCHAR(10)", UnicodeText, None, GenericDataType.STRING, False),
        ("NTEXT", UnicodeText, None, GenericDataType.STRING, False),
        ("uniqueidentifier", GUID, None, GenericDataType.STRING, False),
        # T-SQL `timestamp` is a deprecated synonym for `rowversion`, an
        # auto-generated binary(8) version stamp, not a date or time. Both
        # spellings must classify the same way and neither is temporal.
        ("TIMESTAMP", String, None, GenericDataType.STRING, False),
        ("timestamp", String, None, GenericDataType.STRING, False),
        ("ROWVERSION", String, None, GenericDataType.STRING, False),
        ("rowversion", String, None, GenericDataType.STRING, False),
        # The real T-SQL datetime types stay temporal.
        ("DATETIME2", DateTime, None, GenericDataType.TEMPORAL, True),
        ("DATETIMEOFFSET", DateTime, None, GenericDataType.TEMPORAL, True),
        ("STRING", GenericString, None, GenericDataType.STRING, False),
    ],
)
def test_get_column_spec(
    native_type: str,
    sqla_type: type[TypeEngine],
    attrs: Optional[dict[str, Any]],
    generic_type: GenericDataType,
    is_dttm: bool,
) -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec as spec  # noqa: N813

    assert_column_spec(spec, native_type, sqla_type, attrs, generic_type, is_dttm)


def test_azure_synapse_rowversion_is_not_temporal() -> None:
    # Azure Synapse speaks T-SQL too, so its `timestamp`/`rowversion`
    # columns are the same binary version stamps as SQL Server's.
    from superset.db_engine_specs.mssql import AzureSynapseSpec as spec  # noqa: N813

    assert_column_spec(spec, "TIMESTAMP", String, None, GenericDataType.STRING, False)
    assert_column_spec(spec, "ROWVERSION", String, None, GenericDataType.STRING, False)


@pytest.mark.parametrize("native_type", ["timestamp", "rowversion"])
def test_rowversion_text_filter_compiles(native_type: str) -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec as spec  # noqa: N813

    col = column("version", spec.get_sqla_column_type(native_type))
    query = select(col).select_from(table("t")).where(col.like("%a%"))
    sql = str(
        query.compile(dialect=mssql.dialect(), compile_kwargs={"literal_binds": True})
    )
    assert "version LIKE '%a%'" in sql


def test_where_clause_n_prefix() -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    dialect = mssql.dialect()

    # non-unicode col
    sqla_column_type = MssqlEngineSpec.get_column_types("VARCHAR(10)")
    assert sqla_column_type is not None
    type_, _ = sqla_column_type
    str_col = column("col", type_=type_)

    # unicode col
    sqla_column_type = MssqlEngineSpec.get_column_types("NTEXT")
    assert sqla_column_type is not None
    type_, _ = sqla_column_type
    unicode_col = column("unicode_col", type_=type_)

    tbl = table("tbl")
    sel = (
        select(str_col, unicode_col)
        .select_from(tbl)
        .where(str_col == "abc")
        .where(unicode_col == "abc")
    )

    query = str(sel.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))
    query_expected = (
        "SELECT col, unicode_col \n"
        "FROM tbl \n"
        "WHERE col = 'abc' AND unicode_col = N'abc'"
    )
    assert query == query_expected


@pytest.mark.parametrize("dialect", [pymssql.dialect(), pyodbc.dialect()])
def test_where_clause_n_prefix_generic_string(dialect: Dialect) -> None:
    """
    The string columns of a virtual dataset can be VARCHAR or NVARCHAR
    """
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    sqla_column_type = MssqlEngineSpec.get_column_types("STRING")
    assert sqla_column_type is not None
    col = column("col", type_=sqla_column_type[0])

    def compile_(clause: ColumnElement[bool]) -> str:
        return str(
            clause.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
        )

    assert compile_(col == "Paris") == "col = 'Paris'"
    assert compile_(col == "東京") == "col = N'東京'"
    assert compile_(col.in_(["O'Hare", "東'京"])) == "col IN ('O''Hare', N'東''京')"
    assert compile_(col.like("%東京%")).startswith("col LIKE N'%")


def test_time_exp_mixed_case_col_1y() -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    col = column("MixedCase")
    expr = MssqlEngineSpec.get_timestamp_expr(col, None, "P1Y")
    result = str(expr.compile(None, dialect=mssql.dialect()))
    assert result == "DATEADD(YEAR, DATEDIFF(YEAR, 0, [MixedCase]), 0)"


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        (
            "date",
            "CONVERT(DATE, '2019-01-02', 23)",
        ),
        (
            "datetime",
            "CONVERT(DATETIME, '2019-01-02T03:04:05.678', 126)",
        ),
        (
            "smalldatetime",
            "CONVERT(SMALLDATETIME, '2019-01-02 03:04:05', 20)",
        ),
        ("Other", None),
        # `timestamp`/`rowversion` hold a binary version stamp, so there is
        # no datetime literal to convert a bound into.
        ("timestamp", None),
        ("rowversion", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, dttm)


def test_extract_error_message() -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    test_mssql_exception = Exception(
        "(8155, b\"No column name was specified for column 1 of 'inner_qry'."
        "DB-Lib error message 20018, severity 16:\\nGeneral SQL Server error: "
        'Check messages from the SQL Server\\n")'
    )
    error_message = MssqlEngineSpec.extract_error_message(test_mssql_exception)
    expected_message = (
        "mssql error: All your SQL functions need to "
        "have an alias on MSSQL. For example: SELECT COUNT(*) AS C1 FROM TABLE1"
    )
    assert expected_message == error_message

    test_mssql_exception = Exception(
        '(8200, b"A correlated expression is invalid because it is not in a '
        "GROUP BY clause.\\n\")'"
    )
    error_message = MssqlEngineSpec.extract_error_message(test_mssql_exception)
    expected_message = "mssql error: " + MssqlEngineSpec._extract_error_message(
        test_mssql_exception
    )
    assert expected_message == error_message


def test_fetch_data_no_description() -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    cursor = mock.MagicMock()
    cursor.description = []
    assert MssqlEngineSpec.fetch_data(cursor) == []


def test_fetch_data() -> None:
    from superset.db_engine_specs.base import BaseEngineSpec
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    with mock.patch.object(
        MssqlEngineSpec,
        "pyodbc_rows_to_tuples",
        return_value="converted",
    ) as mock_pyodbc_rows_to_tuples:
        cursor = mock.MagicMock()
        data = [(1, "foo")]
        with mock.patch.object(BaseEngineSpec, "fetch_data", return_value=data):
            result = MssqlEngineSpec.fetch_data(cursor, 0)
            mock_pyodbc_rows_to_tuples.assert_called_once_with(data)
            assert result == "converted"


@pytest.mark.parametrize(
    "original,expected",
    [
        (DATE(), "DATE"),
        (VARCHAR(length=255), "VARCHAR(255)"),
        (VARCHAR(length=255, collation="utf8_general_ci"), "VARCHAR(255)"),
        (NVARCHAR(length=128), "NVARCHAR(128)"),
        (TEXT(), "TEXT"),
        (NTEXT(collation="utf8_general_ci"), "NTEXT"),
    ],
)
def test_column_datatype_to_string(original: TypeEngine, expected: str) -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    actual = MssqlEngineSpec.column_datatype_to_string(original, mssql.dialect())
    assert actual == expected


@pytest.mark.parametrize(
    "original,expected",
    [
        (
            dedent(
                """
with currency as (
select 'INR' as cur
),
currency_2 as (
select 'EUR' as cur
)
select * from currency union all select * from currency_2
"""
            ),
            """WITH currency AS (
  SELECT
    'INR' AS cur
), currency_2 AS (
  SELECT
    'EUR' AS cur
), __cte AS (
  SELECT
    *
  FROM currency
  UNION ALL
  SELECT
    *
  FROM currency_2
)""",
        ),
        (
            "SELECT 1 as cnt",
            None,
        ),
        (
            dedent(
                """
select 'INR' as cur
union
select 'AUD' as cur
union
select 'USD' as cur
"""
            ),
            None,
        ),
    ],
)
def test_cte_query_parsing(original: TypeEngine, expected: str) -> None:
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    actual = MssqlEngineSpec.get_cte_query(original)
    assert actual == expected


def test_extract_errors() -> None:
    """
    Test that custom error messages are extracted correctly.
    """
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    msg = dedent(
        """
DB-Lib error message 20009, severity 9:
Unable to connect: Adaptive Server is unavailable or does not exist (localhost_)
        """
    )
    result = MssqlEngineSpec.extract_errors(Exception(msg))
    assert result == [
        SupersetError(
            error_type=SupersetErrorType.CONNECTION_INVALID_HOSTNAME_ERROR,
            message='The hostname "localhost_" cannot be resolved.',
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Microsoft SQL Server",
                "invalid": ["host"],
                "issue_codes": [
                    {
                        "code": 1007,
                        "message": "Issue 1007 - The hostname provided can't be resolved.",  # noqa: E501
                    }
                ],
            },
        )
    ]

    msg = dedent(
        """
DB-Lib error message 20009, severity 9:
Unable to connect: Adaptive Server is unavailable or does not exist (localhost)
Net-Lib error during Connection refused (61)
DB-Lib error message 20009, severity 9:
Unable to connect: Adaptive Server is unavailable or does not exist (localhost)
Net-Lib error during Connection refused (61)
        """
    )
    result = MssqlEngineSpec.extract_errors(
        Exception(msg), context={"port": 12345, "hostname": "localhost"}
    )
    assert result == [
        SupersetError(
            error_type=SupersetErrorType.CONNECTION_PORT_CLOSED_ERROR,
            message='Port 12345 on hostname "localhost" refused the connection.',
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Microsoft SQL Server",
                "invalid": ["host", "port"],
                "issue_codes": [
                    {"code": 1008, "message": "Issue 1008 - The port is closed."}
                ],
            },
        )
    ]

    msg = dedent(
        """
DB-Lib error message 20009, severity 9:
Unable to connect: Adaptive Server is unavailable or does not exist (example.com)
Net-Lib error during Operation timed out (60)
DB-Lib error message 20009, severity 9:
Unable to connect: Adaptive Server is unavailable or does not exist (example.com)
Net-Lib error during Operation timed out (60)
        """
    )
    result = MssqlEngineSpec.extract_errors(
        Exception(msg), context={"port": 12345, "hostname": "example.com"}
    )
    assert result == [
        SupersetError(
            error_type=SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
            message=(
                'The host "example.com" might be down, '
                "and can't be reached on port 12345."
            ),
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Microsoft SQL Server",
                "invalid": ["host", "port"],
                "issue_codes": [
                    {
                        "code": 1009,
                        "message": "Issue 1009 - The host might be down, and can't be reached on the provided port.",  # noqa: E501
                    }
                ],
            },
        )
    ]

    msg = dedent(
        """
DB-Lib error message 20009, severity 9:
Unable to connect: Adaptive Server is unavailable or does not exist (93.184.216.34)
Net-Lib error during Operation timed out (60)
DB-Lib error message 20009, severity 9:
Unable to connect: Adaptive Server is unavailable or does not exist (93.184.216.34)
Net-Lib error during Operation timed out (60)
        """
    )
    result = MssqlEngineSpec.extract_errors(
        Exception(msg), context={"port": 12345, "hostname": "93.184.216.34"}
    )
    assert result == [
        SupersetError(
            error_type=SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
            message=(
                'The host "93.184.216.34" might be down, '
                "and can't be reached on port 12345."
            ),
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Microsoft SQL Server",
                "invalid": ["host", "port"],
                "issue_codes": [
                    {
                        "code": 1009,
                        "message": "Issue 1009 - The host might be down, and can't be reached on the provided port.",  # noqa: E501
                    }
                ],
            },
        )
    ]

    msg = dedent(
        """
DB-Lib error message 20018, severity 14:
General SQL Server error: Check messages from the SQL Server
DB-Lib error message 20002, severity 9:
Adaptive Server connection failed (mssqldb.cxiotftzsypc.us-west-2.rds.amazonaws.com)
DB-Lib error message 20002, severity 9:
Adaptive Server connection failed (mssqldb.cxiotftzsypc.us-west-2.rds.amazonaws.com)
        """
    )
    result = MssqlEngineSpec.extract_errors(
        Exception(msg), context={"username": "testuser", "database": "testdb"}
    )
    assert result == [
        SupersetError(
            message='Either the username "testuser" or the password is incorrect.',
            error_type=SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            level=ErrorLevel.ERROR,
            extra={
                "engine_name": "Microsoft SQL Server",
                "invalid": ["username", "password"],
                "issue_codes": [
                    {
                        "code": 1014,
                        "message": "Issue 1014 - Either the username or "
                        "the password is wrong.",
                    },
                    {
                        "code": 1015,
                        "message": "Issue 1015 - Either the database is "
                        "spelled incorrectly or does not exist.",
                    },
                ],
            },
        )
    ]


@pytest.mark.parametrize(
    "name,expected_result",
    [
        ("col", "col"),
        ("Col", "Col"),
        ("COL", "COL"),
    ],
)
def test_denormalize_name(name: str, expected_result: str):
    from superset.db_engine_specs.mssql import MssqlEngineSpec as spec  # noqa: N813

    assert spec.denormalize_name(mssql.dialect(), name) == expected_result


def test_identifier_quote_uses_square_brackets() -> None:
    """SQL Server quotes identifiers with square brackets."""
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    assert MssqlEngineSpec.get_public_information()["identifier_quote"] == {
        "start": "[",
        "end": "]",
        "escape_by_doubling": True,
    }


def test_get_catalog_from_engine_params_url_path() -> None:
    """
    The database is resolved from the URL's own path segment when present --
    this is the form used by ``MssqlEngineSpec``'s own recommended connection
    string (``mssql+pymssql://...@host:port/{database}``).
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url("mssql+pymssql://user:pw@host:1433/abcm")
    assert url.database == "abcm"
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) == "abcm"


def test_get_catalog_from_engine_params_connect_args() -> None:
    """
    The database is resolved from an explicit ``connect_args["database"]``
    when the URL itself has no path segment (e.g. a host/DSN-only URI where
    the admin configured the database separately, via the "Extra" field).
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url("mssql+pyodbc://user:pw@host")
    assert url.database is None
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(url, {"database": "abcm"})
        == "abcm"
    )


def test_get_catalog_from_engine_params_odbc_connect() -> None:
    """
    The non-default pyodbc driver bundles the entire ODBC connection string
    -- including ``Database=...`` -- into a single opaque ``odbc_connect``
    query parameter that SQLAlchemy's URL parser doesn't decompose. Note this
    is also the case where ``url.database`` comes back as an empty string,
    not ``None`` -- the hook must treat both as "not statically present" and
    keep looking rather than short-circuiting on the empty string.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Server%3Dtcp%3Amyhost%2C1433%3B"
        "Database%3Dabcm%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw%3BEncrypt%3Dyes"
    )
    assert url.database == ""
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) == "abcm"


def test_get_catalog_from_engine_params_odbc_connect_no_database() -> None:
    """
    An ``odbc_connect`` string with no ``Database=`` entry resolves to None,
    same as if the parameter weren't present at all.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Server%3Dtcp%3Amyhost%2C1433%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw%3BEncrypt%3Dyes"
    )
    assert url.database == ""
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) is None


def test_get_catalog_from_engine_params_reporter_uri_returns_none() -> None:
    """
    Regression test for GH #31406: the literal reporter connection string --
    a bare host/DSN with no path, no connect_args, and no odbc_connect -- has
    no statically-determinable database anywhere in it. The actual database
    is only known to SQL Server itself, via the login's server-side default,
    at connect time. This method deliberately does not perform a live query
    to resolve it, so it must return None here, not guess.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url("mssql+pyodbc://SuperSet:pw@abcm")
    assert url.host == "abcm"
    assert url.database is None
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) is None


def test_get_catalog_from_engine_params_odbc_connect_braced_semicolon() -> None:
    """
    A brace-quoted Database value may itself contain a literal ';' -- the
    parser must not split on it.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Server%3Dtcp%3Amyhost%2C1433%3B"
        "Database%3D%7Bmy%3Bdb%7D%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) == "my;db"


def test_get_catalog_from_engine_params_odbc_connect_duplicate_database_keeps_first() -> (  # noqa: E501
    None
):
    """
    Per the ODBC specification, a driver resolves a repeated keyword to its
    first occurrence -- verified empirically against a real SQL Server and
    the actual Microsoft ODBC Driver 18 for SQL Server. A literal duplicate
    Database= inside a single odbc_connect string must resolve to the first
    value, not the last.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Database%3DA%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw%3B"
        "Database%3DB%3B"
    )
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) == "A"


def test_get_catalog_from_engine_params_initial_catalog_not_recognized() -> None:
    """
    "Initial Catalog=" is an OLEDB/ADO.NET connection-string keyword, not an
    ODBC one -- the Microsoft ODBC Driver for SQL Server's own keyword
    reference does not list it, and empirically (verified against a real
    SQL Server + msodbcsql18) it is silently ignored, falling back to the
    login's default database. Treating it as equivalent to Database= would
    report a catalog the real connection never actually uses, so the parser
    must not recognize it.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Server%3Dtcp%3Amyhost%2C1433%3B"
        "Initial+Catalog%3Dabcm%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) is None


def test_get_catalog_from_engine_params_database_wins_regardless_of_initial_catalog() -> (  # noqa: E501
    None
):
    """
    Database= is the only keyword the driver actually recognizes, so its
    value is used regardless of whether an (inert) Initial Catalog= entry
    is also present, and regardless of the order the two appear in --
    verified empirically for both orderings against the real driver.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    # Database= before Initial Catalog=
    url_database_first = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Database%3Dabcm%3B"
        "Initial+Catalog%3Dother%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(url_database_first, {}) == "abcm"
    )

    # Initial Catalog= before Database=
    url_initial_catalog_first = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Initial+Catalog%3Dother%3B"
        "Database%3Dabcm%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(url_initial_catalog_first, {})
        == "abcm"
    )


def test_get_catalog_from_engine_params_odbc_connect_wins_over_connect_args() -> None:
    """
    Verified against a real SQL Server + the actual Microsoft ODBC Driver 18
    for SQL Server: pyodbc appends connect_args onto whatever connection
    string SQLAlchemy already built, and per the ODBC specification a driver
    resolves a repeated keyword to its *first* occurrence -- so
    odbc_connect's own embedded Database= (baked into the string first)
    wins over a conflicting connect_args["database"] (appended after), not
    the other way around.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Database%3Dodbc_connect_db%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(
            url, {"database": "connect_args_db"}
        )
        == "odbc_connect_db"
    )


def test_get_catalog_from_engine_params_odbc_connect_and_connect_args_agree() -> None:
    """
    When odbc_connect's Database= and connect_args["database"] agree, the
    result is unambiguous regardless of which one "wins".
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Database%3Dabcm%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(url, {"database": "abcm"})
        == "abcm"
    )


def test_get_catalog_from_engine_params_connect_args_fallback_when_odbc_connect_has_no_database() -> (  # noqa: E501
    None
):
    """
    Verified empirically: when odbc_connect has no Database= entry at all,
    the built connection string has no such keyword for pyodbc's appended
    connect_args to conflict with -- so connect_args["database"] is
    genuinely what the driver connects to.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Server%3Dtcp%3Amyhost%2C1433%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(url, {"database": "abcm"})
        == "abcm"
    )


def test_get_catalog_from_engine_params_odbc_connect_empty_database_fails_closed() -> (  # noqa: E501
    None
):
    """
    Verified empirically: an odbc_connect string with an explicit but empty
    Database=; still counts as the driver's first occurrence of the
    keyword, so it connects to the login's default database and silently
    ignores connect_args entirely -- the hook must not fall back to
    connect_args["database"] here, since that would report a database the
    real connection doesn't use. Fails closed to None instead.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc:///?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Server%3Dtcp%3Amyhost%2C1433%3B"
        "Database%3D%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(url, {"database": "abcm"})
        is None
    )


def test_get_catalog_from_engine_params_odbc_connect_wins_over_url_path() -> None:
    """
    When odbc_connect is present, SQLAlchemy's pyodbc dialect uses it as the
    *entire* connection string and never looks at the URL's own host/database
    segments at all -- so odbc_connect's Database= must take precedence over
    a (structurally unusual, but possible) database also present in the
    URL's path.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc://user:pw@host/path_db"
        "?odbc_connect="
        "Driver%3D%7BODBC+Driver+17+for+SQL+Server%7D%3B"
        "Database%3Dodbc_connect_db%3B"
        "Uid%3DSuperSet%3BPwd%3Dpw"
    )
    assert url.database == "path_db"
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) == "odbc_connect_db"


def test_get_catalog_from_engine_params_url_path_wins_over_connect_args() -> None:
    """
    The plain (non-odbc_connect) host path bakes the URL's own database into
    the positional connection string the same way odbc_connect does --
    SQLAlchemy's PyODBCConnector.create_connect_args always emits
    "Database=<url.database>" there -- so it wins over connect_args for the
    identical structural reason, verified against the real driver.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url("mssql+pyodbc://user:pw@host/url_db")
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(
            url, {"database": "connect_args_db"}
        )
        == "url_db"
    )


def test_get_catalog_from_engine_params_database_query_param_only() -> None:
    """
    SQLAlchemy also accepts "database" as a URL query parameter, not just as
    the path segment. Verified against SQLAlchemy 2.0.52:
    mssql+pyodbc://u:p@host?database=realdb&driver=... builds
    "Database=realdb" into the positional connection string even though
    url.database itself is None -- so the query parameter must be checked,
    not just the path segment.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc://user:pw@host"
        "?database=realdb&driver=ODBC+Driver+18+for+SQL+Server"
    )
    assert url.database is None
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) == "realdb"


def test_get_catalog_from_engine_params_database_query_param_wins_over_connect_args() -> (  # noqa: E501
    None
):
    """
    A "database" query parameter is baked into the positional connection
    string the same way odbc_connect's Database= is, so it wins over a
    conflicting connect_args["database"] for the identical structural
    reason (pyodbc appends connect_args after, and the driver resolves a
    repeated keyword to its first occurrence).
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc://user:pw@host"
        "?database=realdb&driver=ODBC+Driver+18+for+SQL+Server"
    )
    assert (
        MssqlEngineSpec.get_catalog_from_engine_params(url, {"database": "otherdb"})
        == "realdb"
    )


def test_get_catalog_from_engine_params_database_query_param_wins_over_url_path() -> (  # noqa: E501
    None
):
    """
    Verified against SQLAlchemy 2.0.52: when both a path-segment database
    and a "database" query parameter are present with different values,
    PyODBCConnector.create_connect_args merges the query parameter into its
    working options *after* the path segment, so the query parameter -- not
    url.database -- is what actually ends up in the built connection
    string. This holds even with no connect_args involved at all.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc://user:pw@host/path_db"
        "?database=query_db&driver=ODBC+Driver+18+for+SQL+Server"
    )
    assert url.database == "path_db"
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) == "query_db"


def test_get_catalog_from_engine_params_empty_database_query_param_falls_back_to_url_path() -> (  # noqa: E501
    None
):
    """
    Verified against SQLAlchemy 2.0.52: unlike an explicit but empty
    Database= inside odbc_connect (which is "present" and fails closed), an
    empty "database" query parameter (?database=) is dropped entirely by
    SQLAlchemy's URL parser -- it never even appears in url.query -- so this
    is NOT equivalent to an explicit empty value. The path-segment database
    is used, matching what SQLAlchemy actually builds.
    """
    from sqlalchemy.engine import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    url = make_url(
        "mssql+pyodbc://user:pw@host/path_db"
        "?database=&driver=ODBC+Driver+18+for+SQL+Server"
    )
    assert "database" not in url.query
    assert MssqlEngineSpec.get_catalog_from_engine_params(url, {}) == "path_db"


@pytest.mark.parametrize(
    "handle", ["73", "", "73; DROP TABLE t", "-1", "1.0", "73\n", "７３"]
)
def test_sql_server_does_not_cancel_reusable_session_ids(handle: str) -> None:
    """A delayed numeric handle must never target another connection."""
    from unittest.mock import Mock

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    cursor, query = Mock(), Mock()
    assert not MssqlEngineSpec.cancel_query(cursor, query, handle)
    assert MssqlEngineSpec.get_cancel_query_id(cursor, query) is None
    assert not MssqlEngineSpec.has_implicit_cancel()
    cursor.execute.assert_not_called()


def test_other_tsql_engines_do_not_inherit_sql_server_cancellation() -> None:
    from unittest.mock import Mock

    from superset.db_engine_specs.mssql import AzureSynapseSpec
    from superset.db_engine_specs.sybase import SybaseEngineSpec

    for spec in (AzureSynapseSpec, SybaseEngineSpec):
        cursor, query = Mock(), Mock()
        assert not spec.supports_cancel_on_live_cursor
        assert not spec.can_cancel_live_cursor("pyodbc", cursor)
        assert spec.get_cancel_query_id(cursor, query) is None
        assert not spec.cancel_query(cursor, query, "73")
        cursor.execute.assert_not_called()


def test_use_equality_for_boolean_filters_property() -> None:
    """
    Test that MSSQL (and Sybase, by inheritance) use equality operators for
    boolean filters instead of IS, since T-SQL's IS keyword only supports
    NULL checks.
    """
    from superset.db_engine_specs.mssql import MssqlEngineSpec
    from superset.db_engine_specs.sybase import SybaseEngineSpec

    assert MssqlEngineSpec.use_equality_for_boolean_filters is True
    assert SybaseEngineSpec.use_equality_for_boolean_filters is True


def test_handle_boolean_filter() -> None:
    """
    Test that MSSQL uses equality operators for boolean filters instead of
    IS. Compiling with SQLAlchemy's default IS true/false against the real
    mssql dialect produces invalid T-SQL (`col IS 1` / `col IS 0`), since
    IS is a NULL-check-only predicate in T-SQL.
    """
    from sqlalchemy import Boolean, Column

    from superset.db_engine_specs.mssql import MssqlEngineSpec
    from superset.utils.core import FilterOperator

    bool_col = Column("test_col", Boolean)

    result_true = MssqlEngineSpec.handle_boolean_filter(
        bool_col, FilterOperator.IS_TRUE, True
    )
    assert (
        str(
            result_true.compile(
                dialect=mssql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )
        == "test_col = 1"
    )

    result_false = MssqlEngineSpec.handle_boolean_filter(
        bool_col, FilterOperator.IS_FALSE, False
    )
    assert (
        str(
            result_false.compile(
                dialect=mssql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )
        == "test_col = 0"
    )


def _basic_parameters(**overrides: Any) -> dict[str, Any]:
    """Build basic connection parameters, overridable per test."""
    parameters: dict[str, Any] = {
        "username": "user",
        "password": "password",
        "host": "localhost",
        "port": 1433,
        "database": "db",
        "query": {},
    }
    parameters.update(overrides)
    return parameters


def test_mssql_supports_dynamic_form() -> None:
    """
    DB Eng Specs (mssql): ``MssqlEngineSpec`` opts into the dynamic connection
    form via ``BasicParametersMixin``, exposing a parameters schema and the
    recommended pymssql driver.
    """
    from superset.db_engine_specs.base import BasicParametersMixin
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    assert issubclass(MssqlEngineSpec, BasicParametersMixin)
    assert MssqlEngineSpec.default_driver == "pymssql"
    assert MssqlEngineSpec.parameters_json_schema() is not None


def test_build_sqlalchemy_uri_uses_pymssql_driver() -> None:
    """
    DB Eng Specs (mssql): ``build_sqlalchemy_uri`` produces a
    ``mssql+pymssql://user:pass@host:port/db`` URI from the dynamic form
    parameters.
    """
    from sqlalchemy.engine.url import make_url

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    uri = MssqlEngineSpec.build_sqlalchemy_uri(_basic_parameters())  # type: ignore[arg-type]

    assert uri == "mssql+pymssql://user:password@localhost:1433/db"
    url = make_url(uri)
    assert url.drivername == "mssql+pymssql"
    assert url.username == "user"
    assert url.password == "password"  # noqa: S105
    assert url.host == "localhost"
    assert url.port == 1433
    assert url.database == "db"


def test_get_parameters_from_uri_roundtrip() -> None:
    """
    DB Eng Specs (mssql): ``get_parameters_from_uri`` is the inverse of
    ``build_sqlalchemy_uri`` for the standard host/port/user/password/database
    parameters.
    """
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    parameters = MssqlEngineSpec.get_parameters_from_uri(
        "mssql+pymssql://user:password@localhost:1433/db"
    )
    assert parameters == {
        "username": "user",
        "password": "password",
        "host": "localhost",
        "port": 1433,
        "database": "db",
        "query": {},
    }


def test_parameters_schema_has_no_encryption_toggle() -> None:
    """
    DB Eng Specs (mssql): pymssql has no URI-level encryption parameter, so the
    parameters schema omits ``encryption`` and the dynamic form shows no SSL
    toggle. Parameters read back from a URI load cleanly into the schema.
    """
    from marshmallow import ValidationError

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    schema = MssqlEngineSpec.parameters_json_schema()
    assert "encryption" not in schema["properties"]
    assert {"host", "port", "username", "password", "database"} <= set(
        schema["properties"]
    )

    parameters = MssqlEngineSpec.get_parameters_from_uri(
        "mssql+pymssql://user:password@localhost:1433/db"
    )
    loaded = MssqlEngineSpec.parameters_schema.load(parameters)
    assert MssqlEngineSpec.build_sqlalchemy_uri(loaded) == (
        "mssql+pymssql://user:password@localhost:1433/db"
    )

    with pytest.raises(ValidationError):
        MssqlEngineSpec.parameters_schema.load(_basic_parameters(encryption=True))


def test_validate_parameters_reports_missing() -> None:
    """
    DB Eng Specs (mssql): ``validate_parameters`` flags missing mandatory
    fields so the dynamic form can validate progressively.
    """
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    errors = MssqlEngineSpec.validate_parameters({"parameters": {}})
    assert len(errors) == 1
    error = errors[0]
    assert error.error_type == SupersetErrorType.CONNECTION_MISSING_PARAMETERS_ERROR
    assert error.extra is not None
    assert set(error.extra["missing"]) == {"host", "port", "username", "database"}


def test_azure_synapse_keeps_pyodbc_driver() -> None:
    """
    DB Eng Specs (mssql): ``AzureSynapseSpec`` keeps its own recommended pyodbc
    driver and URI placeholder.
    """
    from superset.db_engine_specs.mssql import AzureSynapseSpec

    assert AzureSynapseSpec.default_driver == "pyodbc"
    assert AzureSynapseSpec.sqlalchemy_uri_placeholder.startswith("mssql+pyodbc://")


@pytest.mark.parametrize(
    "spec_path",
    [
        "superset.db_engine_specs.mssql.AzureSynapseSpec",
        "superset.db_engine_specs.sybase.SybaseEngineSpec",
    ],
)
def test_mssql_subclasses_stay_on_uri_form(spec_path: str) -> None:
    """
    DB Eng Specs (mssql): Azure Synapse and SAP ASE inherit from
    ``MssqlEngineSpec`` but connect through ODBC, so they expose no parameters
    schema and keep the SQLAlchemy URI form. A dynamic-form submission for the
    ``mssql`` engine would otherwise build a pymssql URI for Synapse.
    """
    from importlib import import_module

    module_name, class_name = spec_path.rsplit(".", 1)
    spec = getattr(import_module(module_name), class_name)

    assert spec.parameters_json_schema() is None


def test_validate_parameters_rejects_named_instance_host() -> None:
    """
    DB Eng Specs (mssql): a ``host\\INSTANCE`` host gets an explanatory error on
    the host field instead of an unresolvable-hostname error.
    """
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    errors = MssqlEngineSpec.validate_parameters(
        {
            "parameters": {
                "host": "sqlserver.example.com\\SQLEXPRESS",
                "port": 1433,
                "username": "user",
                "database": "db",
            }
        }
    )

    assert len(errors) == 1
    error = errors[0]
    assert error.error_type == SupersetErrorType.CONNECTION_INVALID_HOSTNAME_ERROR
    assert error.extra is not None
    assert error.extra["invalid"] == ["host"]
    assert "Named instances" in error.message


def test_connection_tuning_query_params_cannot_redirect() -> None:
    """
    DB Eng Specs (mssql): none of the query parameters that keep a stored
    password reusable can change the destination or the login.
    """
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    assert "login_timeout" in MssqlEngineSpec.connection_tuning_query_params
    assert not MssqlEngineSpec.connection_tuning_query_params & {
        "host",
        "server",
        "port",
        "user",
        "password",
        "database",
        "odbc_connect",
        "driver",
        "encrypt",
        "trustservercertificate",
    }


# Messages raised by pymssql 2.4.1 (bundled FreeTDS) against SQL Server 2022, as
# rendered by ``str()`` on the SQLAlchemy exception (followed by its
# ``SQLALCHEMY_BACKGROUND`` suffix in the test).
SQLALCHEMY_BACKGROUND = "\n(Background on this error at: https://sqlalche.me/e/20/e3q8)"
PYMSSQL_LOGIN_FAILED = (
    '(pymssql.exceptions.OperationalError) (18456, b"Login failed for user '
    "'sa'.DB-Lib error message 20018, severity 14:\\nGeneral SQL Server error: "
    "Check messages from the SQL Server\\nDB-Lib error message 20002, severity "
    "9:\\nTDS server connection failed (localhost)\\nDB-Lib error message 20002, "
    'severity 9:\\nTDS server connection failed (localhost)\\n")'
)
PYMSSQL_UNKNOWN_USER = (
    "(pymssql.exceptions.OperationalError) (18456, b'DB-Lib error message 20018, "
    "severity 14:\\nGeneral SQL Server error: Check messages from the SQL Server"
    "\\nDB-Lib error message 20002, severity 9:\\nTDS server connection failed "
    "(localhost)\\nDB-Lib error message 20002, severity 9:\\nTDS server "
    "connection failed (localhost)\\n')"
)
PYMSSQL_UNKNOWN_DATABASE = (
    "(pymssql.exceptions.OperationalError) (18456, b'DB-Lib error message 20018, "
    "severity 11:\\nGeneral SQL Server error: Check messages from the SQL Server"
    "\\nDB-Lib error message 20018, severity 14:\\nGeneral SQL Server error: "
    "Check messages from the SQL Server\\nDB-Lib error message 20002, severity "
    "9:\\nTDS server connection failed (localhost)\\nDB-Lib error message 20002, "
    "severity 9:\\nTDS server connection failed (localhost)\\n')"
)
PYMSSQL_PORT_CLOSED = (
    "(pymssql.exceptions.OperationalError) (18456, b'DB-Lib error message 20009, "
    "severity 9:\\nUnable to connect: TDS server is unavailable or does not "
    "exist (localhost)\\nNet-Lib error during Connection refused (111)\\nDB-Lib "
    "error message 20009, severity 9:\\nUnable to connect: TDS server is "
    "unavailable or does not exist (localhost)\\nNet-Lib error during "
    "Connection refused (111)\\n')"
)
PYMSSQL_INVALID_HOSTNAME = (
    "(pymssql.exceptions.OperationalError) (18456, b'DB-Lib error message 20009, "
    "severity 9:\\nUnable to connect: TDS server is unavailable or does not "
    "exist (nonexistent.invalid)\\n')"
)
PYMSSQL_HOST_DOWN = (
    "(pymssql.exceptions.OperationalError) (18456, b'DB-Lib error message 20009, "
    "severity 9:\\nUnable to connect: TDS server is unavailable or does not "
    "exist (10.255.255.1)\\nNet-Lib error during Connection timed out (110)\\n"
    "DB-Lib error message 20009, severity 9:\\nUnable to connect: TDS server is "
    "unavailable or does not exist (10.255.255.1)\\nNet-Lib error during "
    "Connection timed out (110)\\n')"
)
PYODBC_UNKNOWN_DATABASE = (
    "(pyodbc.InterfaceError) ('28000', '[28000] [Microsoft][ODBC Driver 18 for "
    'SQL Server][SQL Server]Cannot open database "nodb" requested by the '
    "login. The login failed. (4060) (SQLDriverConnect); [28000] [Microsoft]"
    "[ODBC Driver 18 for SQL Server][SQL Server]Login failed for user 'sa'. "
    "(18456)')"
)
PYODBC_LOGIN_FAILED = (
    "(pyodbc.InterfaceError) ('28000', \"[28000] [Microsoft][ODBC Driver 18 for "
    "SQL Server][SQL Server]Login failed for user 'sa'. (18456) "
    '(SQLDriverConnect)")'
)


@pytest.mark.parametrize(
    "raw_message, error_type, message, invalid",
    [
        (
            PYMSSQL_LOGIN_FAILED,
            SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            'Either the username "sa" or the password is incorrect.',
            ["username", "password"],
        ),
        (
            PYMSSQL_UNKNOWN_USER,
            SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            'Either the username "sa" or the password is incorrect.',
            ["username", "password"],
        ),
        (
            PYMSSQL_UNKNOWN_DATABASE,
            SupersetErrorType.CONNECTION_UNKNOWN_DATABASE_ERROR,
            'Unable to connect to database "nodb".',
            ["database"],
        ),
        (
            PYMSSQL_PORT_CLOSED,
            SupersetErrorType.CONNECTION_PORT_CLOSED_ERROR,
            'Port 1433 on hostname "localhost" refused the connection.',
            ["host", "port"],
        ),
        (
            PYMSSQL_INVALID_HOSTNAME,
            SupersetErrorType.CONNECTION_INVALID_HOSTNAME_ERROR,
            'The hostname "nonexistent.invalid" cannot be resolved.',
            ["host"],
        ),
        (
            PYMSSQL_HOST_DOWN,
            SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
            'The host "localhost" might be down, and can\'t be reached on port 1433.',
            ["host", "port"],
        ),
        (
            PYODBC_UNKNOWN_DATABASE,
            SupersetErrorType.CONNECTION_UNKNOWN_DATABASE_ERROR,
            'Unable to connect to database "nodb".',
            ["database"],
        ),
        (
            PYODBC_LOGIN_FAILED,
            SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
            'Either the username "sa" or the password is incorrect.',
            ["username", "password"],
        ),
    ],
)
def test_extract_errors_pymssql_2_4(
    raw_message: str,
    error_type: SupersetErrorType,
    message: str,
    invalid: list[str],
) -> None:
    """
    Connection errors from current pymssql/FreeTDS (and pyodbc) builds are
    mapped to field-level errors that the connection form can highlight.
    """
    from superset.db_engine_specs.mssql import MssqlEngineSpec

    context = {
        "username": "sa",
        "database": "nodb",
        "hostname": "localhost",
        "port": 1433,
    }
    (error,) = MssqlEngineSpec.extract_errors(
        Exception(raw_message + SQLALCHEMY_BACKGROUND), context
    )

    assert error.error_type == error_type
    assert error.message == message
    assert error.extra is not None
    assert error.extra["invalid"] == invalid


def test_azure_synapse_properties() -> None:
    from superset.db_engine_specs.mssql import AzureSynapseSpec, MssqlEngineSpec

    assert AzureSynapseSpec.engine == "mssql"
    assert AzureSynapseSpec.engine_name == "Azure Synapse"
    assert AzureSynapseSpec.default_driver == "pyodbc"
    assert issubclass(AzureSynapseSpec, MssqlEngineSpec)


def test_azure_synapse_metadata() -> None:
    from superset.db_engine_specs.mssql import AzureSynapseSpec

    metadata = AzureSynapseSpec.metadata
    assert "Azure Synapse Analytics" in metadata["description"]
    assert metadata["logo"] == "azure.svg"
    assert "pymssql" in metadata["pypi_packages"]


def test_epoch_subsecond_templates_keep_remainder() -> None:
    """DB Eng Specs (mssql): epoch_ms/epoch_us keep sub-second resolution.

    The generic template divides by 1000 before converting, and T-SQL
    integer division truncates toward zero, dropping the millisecond /
    microsecond part of every row and rounding pre-1970 values up into
    the next second. Whole seconds plus the signed remainder (``%``
    keeps the dividend's sign) reconstruct the value exactly, and the
    DATETIME2 base keeps milliseconds off the ``datetime`` 1/300-second
    grid. The BIGINT cast matters for FLOAT/REAL epoch columns: T-SQL
    has no ``%`` for float types, so the uncast template would error
    on them. Azure Synapse speaks the same T-SQL and inherits both.
    """
    from superset.db_engine_specs.mssql import AzureSynapseSpec, MssqlEngineSpec

    for spec in (MssqlEngineSpec, AzureSynapseSpec):
        assert spec.epoch_ms_to_dttm() == (
            "DATEADD(MILLISECOND, CAST({col} AS BIGINT) % 1000, "
            "DATEADD(SECOND, CAST({col} AS BIGINT) / 1000, "
            "CAST('1970-01-01' AS DATETIME2(3))))"
        )
        assert spec.epoch_us_to_dttm() == (
            "DATEADD(MICROSECOND, CAST({col} AS BIGINT) % 1000000, "
            "DATEADD(SECOND, CAST({col} AS BIGINT) / 1000000, "
            "CAST('1970-01-01' AS DATETIME2(6))))"
        )


@pytest.mark.parametrize("pdf", ["epoch_ms", "epoch_us"])
def test_epoch_templates_keep_calculated_column_precedence(pdf: str) -> None:
    """DB Eng Specs (mssql): a calculated epoch column stays one operand.

    The column is referenced twice (quotient and remainder), so each
    reference has to stay one operand or ``start_ms + offset_ms`` would
    bind only its last term to the division and modulo. The BIGINT
    cast (needed because T-SQL has no ``%`` for FLOAT) is what groups
    it, so both casts have to wrap the whole expression.
    """
    from sqlalchemy import literal_column

    from superset.db_engine_specs.mssql import MssqlEngineSpec

    expr = MssqlEngineSpec.get_timestamp_expr(
        literal_column("start_ms + offset_ms"), pdf, None
    )
    compiled = str(expr.compile(None, dialect=mssql.dialect()))
    assert compiled.count("CAST(start_ms + offset_ms AS BIGINT)") == 2
