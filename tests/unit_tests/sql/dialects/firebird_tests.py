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

import pytest
from sqlglot import exp, parse_one

from superset.sql.dialects.firebird import Firebird
from superset.sql.parse import SQLScript, SQLStatement


@pytest.mark.parametrize(
    "sql, limit, offset, expected",
    [
        ("SELECT * FROM t ROWS 10", 10, None, "SELECT * FROM t ROWS 10"),
        ("SELECT * FROM t ROWS 1 TO 100", 100, None, "SELECT * FROM t ROWS 100"),
        ("SELECT * FROM t ROWS 21 TO 30", 10, 20, "SELECT * FROM t ROWS 21 TO 30"),
        # what sqlalchemy-firebird compiles `.limit(5).offset(2)` into
        ("SELECT * FROM t \n ROWS 2 + 1 TO 2 + 5", 5, 2, "SELECT * FROM t ROWS 3 TO 7"),
        ("SELECT FIRST 10 * FROM t", 10, None, "SELECT * FROM t ROWS 10"),
        ("SELECT FIRST 10 SKIP 5 a FROM t", 10, 5, "SELECT a FROM t ROWS 6 TO 15"),
        ("SELECT SKIP 5 a FROM t", None, 5, "SELECT a FROM t OFFSET 5 ROWS"),
        (
            "SELECT FIRST 3 DISTINCT a FROM t ORDER BY a",
            3,
            None,
            "SELECT DISTINCT a FROM t ORDER BY a ROWS 3",
        ),
        ("SELECT * FROM t x ROWS 3", 3, None, "SELECT * FROM t AS x ROWS 3"),
    ],
)
def test_rows_first_skip(
    sql: str,
    limit: int | None,
    offset: int | None,
    expected: str,
) -> None:
    """
    `ROWS`, `FIRST` and `SKIP` parse into `Limit`/`Offset` and come back as `ROWS`.
    """
    ast = parse_one(sql, dialect=Firebird)

    limit_node = ast.args.get("limit")
    offset_node = ast.args.get("offset")
    assert (int(limit_node.expression.name) if limit_node else None) == limit
    assert (int(offset_node.expression.name) if offset_node else None) == offset
    assert ast.sql(dialect=Firebird) == expected


def test_rows_is_not_a_table_alias() -> None:
    """
    `FROM t ROWS 1 TO 100` is a row limit, not a table aliased as "ROWS".
    """
    ast = parse_one("SELECT * FROM t ROWS 1 TO 100", dialect=Firebird)

    assert ast.find(exp.Table).alias == ""


def test_window_frame_rows() -> None:
    """
    `ROWS` in a window frame is left alone.
    """
    sql = (
        "SELECT SUM(b) OVER (ORDER BY a ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) "
        "FROM t"
    )

    assert parse_one(sql, dialect=Firebird).sql(dialect=Firebird) == sql


def test_first_as_column_name() -> None:
    """
    `FIRST` only starts a row limit when a value follows it.
    """
    sql = "SELECT first FROM t"

    ast = parse_one(sql, dialect=Firebird)

    assert ast.args.get("limit") is None
    assert ast.sql(dialect=Firebird) == sql


def test_engine_uses_firebird_dialect() -> None:
    """
    The `firebird` engine parses the SQL Superset compiles for dataset previews
    and charts, and reads its row limit.
    """
    sql = 'SELECT "AMOUNT" \nFROM "SALES" \n ROWS 1 TO 100'

    assert SQLScript(sql, "firebird").format() == (
        'SELECT\n  "AMOUNT"\nFROM "SALES"\nROWS 100'
    )
    assert SQLStatement(sql, "firebird").get_limit_value() == 100
