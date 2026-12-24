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
import unittest
from collections.abc import Iterator
from unittest.mock import patch

import pytest
from flask.ctx import AppContext
from sqlalchemy import text
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.mysql import DATE, NVARCHAR, TEXT, VARCHAR

from superset.connectors.sqla.utils import get_columns_description
from superset.db_engine_specs.mysql import MySQLEngineSpec
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.models.core import Database
from superset.superset_typing import ResultSetColumnType
from superset.utils.database import get_example_database
from tests.integration_tests.base_tests import SupersetTestCase

PROBE_TABLE = "column_probe_types"
PROBE_COLUMNS = {
    "c_tinyint": ("TINYINT", "1"),
    "c_smallint": ("SMALLINT", "1"),
    "c_mediumint": ("MEDIUMINT", "1"),
    "c_int": ("INT", "1"),
    "c_bigint": ("BIGINT UNSIGNED", "1"),
    "c_decimal": ("DECIMAL(12, 4)", "1.5"),
    "c_float": ("FLOAT", "1.5"),
    "c_double": ("DOUBLE", "1.5"),
    "c_bit": ("BIT(8)", "b'1'"),
    "c_date": ("DATE", "'2026-01-01'"),
    "c_datetime": ("DATETIME(3)", "'2026-01-01 10:00:00'"),
    "c_timestamp": ("TIMESTAMP NULL", "'2026-01-01 10:00:00'"),
    "c_time": ("TIME", "'10:00:00'"),
    "c_year": ("YEAR", "2026"),
    "c_char": ("CHAR(3)", "'abc'"),
    "c_varchar": ("VARCHAR(50)", "'abc'"),
    "c_text": ("TEXT", "'abc'"),
    "c_longtext": ("LONGTEXT", "'abc'"),
    "c_varbinary": ("VARBINARY(3)", "'abc'"),
    "c_blob": ("BLOB", "'abc'"),
    "c_enum": ("ENUM('a', 'b')", "'a'"),
    "c_set": ("SET('a', 'b')", "'a,b'"),
    "c_json": ("JSON", "'[1]'"),
    "c_null": ("INT", "NULL"),
}


@pytest.fixture
def probe_database(app_context: AppContext) -> Iterator[Database]:
    """The example database with a one-row table that covers the MySQL types."""
    database = get_example_database()
    if database.backend != "mysql":
        pytest.skip("The zero-row probe is specific to MySQL")

    columns = ", ".join(f"{name} {type_}" for name, (type_, _) in PROBE_COLUMNS.items())
    values = ", ".join(value for _, value in PROBE_COLUMNS.values())
    with database.get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE IF EXISTS {PROBE_TABLE}"))
            conn.execute(text(f"CREATE TABLE {PROBE_TABLE} ({columns})"))
            conn.execute(text(f"INSERT INTO {PROBE_TABLE} VALUES ({values})"))  # noqa: S608
    yield database
    with database.get_sqla_engine() as engine:
        with engine.begin() as conn:
            conn.execute(text(f"DROP TABLE {PROBE_TABLE}"))


def _get_columns_with_both_probes(
    database: Database, query: str
) -> tuple[list[ResultSetColumnType], list[ResultSetColumnType]]:
    """The columns read by the zero-row probe and by the one-row probe."""
    with patch.object(
        Database, "apply_limit_to_sql", autospec=True
    ) as apply_limit_to_sql:
        zero_rows = get_columns_description(database, None, None, query)
        # The fallback to the one-row probe would make the comparison meaningless.
        apply_limit_to_sql.assert_not_called()

    with patch.object(
        MySQLEngineSpec, "get_column_description_limit_size", return_value=1
    ):
        one_row = get_columns_description(database, None, None, query)

    assert one_row
    return zero_rows, one_row


@pytest.mark.parametrize(
    "query",
    [
        f"SELECT * FROM {PROBE_TABLE}",  # noqa: S608
        f"SELECT * FROM {PROBE_TABLE} UNION ALL SELECT * FROM {PROBE_TABLE}",  # noqa: S608
        f"WITH cte AS (SELECT * FROM {PROBE_TABLE}) SELECT * FROM cte",  # noqa: S608
        (
            "SELECT c_varchar, COUNT(*) AS n, SUM(c_decimal) AS total, "  # noqa: S608
            "AVG(c_int) AS average, MAX(c_datetime) AS latest, "
            "DATE_FORMAT(c_date, '%Y-%m') AS month, CONCAT(c_char, 'x') AS label, "
            "CASE WHEN c_int > 0 THEN c_date END AS maybe_date "
            f"FROM {PROBE_TABLE} GROUP BY c_varchar, c_date, c_char, c_int"
        ),
    ],
    ids=["table", "union", "cte", "expressions"],
)
def test_zero_row_probe_returns_the_same_columns(
    probe_database: Database, query: str
) -> None:
    """Both probes return the same names and types."""
    zero_rows, one_row = _get_columns_with_both_probes(probe_database, query)

    assert zero_rows == one_row


def test_zero_row_probe_literals(probe_database: Database) -> None:
    """
    Literals keep their generic type.

    MySQL sizes them to their value in a derived table, so the type of an integer
    is `LONG` rather than `LONGLONG`.
    """
    zero_rows, one_row = _get_columns_with_both_probes(
        probe_database, "SELECT 1 AS i, 1.5 AS d, 'x' AS s, 1 + 1, YEAR(NOW()) AS y"
    )

    for zero, one in zip(zero_rows, one_row, strict=True):
        for key in ("column_name", "type_generic", "is_dttm"):
            assert zero[key] == one[key]


def test_zero_row_probe_falls_back_on_duplicate_column_names(
    probe_database: Database,
) -> None:
    """MySQL rejects a derived table that has two columns with the same name."""
    query = f"SELECT a.c_int, b.c_int FROM {PROBE_TABLE} a, {PROBE_TABLE} b"  # noqa: S608

    with patch.object(
        Database,
        "apply_limit_to_sql",
        autospec=True,
        side_effect=Database.apply_limit_to_sql,
    ) as apply_limit_to_sql:
        columns = get_columns_description(probe_database, None, None, query)

    apply_limit_to_sql.assert_called_once()
    assert [column["type"] for column in columns] == ["LONG", "LONG"]


def test_zero_row_probe_falls_back_on_long_column_names(
    probe_database: Database,
) -> None:
    """A long name read through a derived table can end in a NUL."""
    query = f"SELECT CONCAT(c_varchar, '{'x' * 240}') FROM {PROBE_TABLE}"  # noqa: S608

    columns = get_columns_description(probe_database, None, None, query)

    assert "\x00" not in columns[0]["column_name"]


class TestMySQLEngineSpecsDbEngineSpec(SupersetTestCase):
    @unittest.skipUnless(
        SupersetTestCase.is_module_installed("MySQLdb"), "mysqlclient not installed"
    )
    def test_get_datatype_mysql(self):
        """Tests related to datatype mapping for MySQL"""
        assert "TINY" == MySQLEngineSpec.get_datatype(1)
        assert "VARCHAR" == MySQLEngineSpec.get_datatype(15)

    def test_column_datatype_to_string(self):
        test_cases = (
            (DATE(), "DATE"),
            (VARCHAR(length=255), "VARCHAR(255)"),
            (
                VARCHAR(length=255, charset="latin1", collation="utf8mb4_general_ci"),
                "VARCHAR(255)",
            ),
            (NVARCHAR(length=128), "NATIONAL VARCHAR(128)"),
            (TEXT(), "TEXT"),
        )

        for original, expected in test_cases:
            actual = MySQLEngineSpec.column_datatype_to_string(
                original, mysql.dialect()
            )
            assert actual == expected

    def test_extract_error_message(self):
        from MySQLdb._exceptions import OperationalError

        message = "Unknown table 'BIRTH_NAMES1' in information_schema"
        exception = OperationalError(message)
        extracted_message = MySQLEngineSpec._extract_error_message(exception)
        assert extracted_message == message

        exception = OperationalError(123, message)
        extracted_message = MySQLEngineSpec._extract_error_message(exception)
        assert extracted_message == message

    def test_extract_errors(self):
        """
        Test that custom error messages are extracted correctly.
        """
        msg = "mysql: Access denied for user 'test'@'testuser.com'"
        result = MySQLEngineSpec.extract_errors(Exception(msg))
        assert result == [
            SupersetError(
                error_type=SupersetErrorType.CONNECTION_ACCESS_DENIED_ERROR,
                message='Either the username "test" or the password is incorrect.',
                level=ErrorLevel.ERROR,
                extra={
                    "invalid": ["username", "password"],
                    "engine_name": "MySQL",
                    "issue_codes": [
                        {
                            "code": 1014,
                            "message": "Issue 1014 - Either the"
                            " username or the password is wrong.",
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

        msg = "mysql: Unknown MySQL server host 'badhostname.com'"
        result = MySQLEngineSpec.extract_errors(Exception(msg))
        assert result == [
            SupersetError(
                error_type=SupersetErrorType.CONNECTION_INVALID_HOSTNAME_ERROR,
                message='Unknown MySQL server host "badhostname.com".',
                level=ErrorLevel.ERROR,
                extra={
                    "invalid": ["host"],
                    "engine_name": "MySQL",
                    "issue_codes": [
                        {
                            "code": 1007,
                            "message": "Issue 1007 - The hostname"
                            " provided can't be resolved.",
                        }
                    ],
                },
            )
        ]

        msg = "mysql: Can't connect to MySQL server on 'badconnection.com'"
        result = MySQLEngineSpec.extract_errors(Exception(msg))
        assert result == [
            SupersetError(
                error_type=SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
                message='The host "badconnection.com" might be '
                "down and can't be reached.",
                level=ErrorLevel.ERROR,
                extra={
                    "invalid": ["host", "port"],
                    "engine_name": "MySQL",
                    "issue_codes": [
                        {
                            "code": 1007,
                            "message": "Issue 1007 - The hostname provided"
                            " can't be resolved.",
                        }
                    ],
                },
            )
        ]

        msg = "mysql: Can't connect to MySQL server on '93.184.216.34'"
        result = MySQLEngineSpec.extract_errors(Exception(msg))
        assert result == [
            SupersetError(
                error_type=SupersetErrorType.CONNECTION_HOST_DOWN_ERROR,
                message='The host "93.184.216.34" might be down and can\'t be reached.',
                level=ErrorLevel.ERROR,
                extra={
                    "invalid": ["host", "port"],
                    "engine_name": "MySQL",
                    "issue_codes": [
                        {
                            "code": 10007,
                            "message": "Issue 1007 - The hostname provided "
                            "can't be resolved.",
                        }
                    ],
                },
            )
        ]

        msg = "mysql: Unknown database 'badDB'"
        result = MySQLEngineSpec.extract_errors(Exception(msg))
        assert result == [
            SupersetError(
                message='Unable to connect to database "badDB".',
                error_type=SupersetErrorType.CONNECTION_UNKNOWN_DATABASE_ERROR,
                level=ErrorLevel.ERROR,
                extra={
                    "invalid": ["database"],
                    "engine_name": "MySQL",
                    "issue_codes": [
                        {
                            "code": 1015,
                            "message": "Issue 1015 - Either the database is spelled incorrectly or does not exist.",  # noqa: E501
                        }
                    ],
                },
            )
        ]

        msg = "check the manual that corresponds to your MySQL server version for the right syntax to use near 'from_"  # noqa: E501
        result = MySQLEngineSpec.extract_errors(Exception(msg))
        assert result == [
            SupersetError(
                message='Please check your query for syntax errors near "from_". Then, try running your query again.',  # noqa: E501
                error_type=SupersetErrorType.SYNTAX_ERROR,
                level=ErrorLevel.ERROR,
                extra={
                    "engine_name": "MySQL",
                    "issue_codes": [
                        {
                            "code": 1030,
                            "message": "Issue 1030 - The query has a syntax error.",
                        }
                    ],
                },
            )
        ]
