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
from sqlglot.errors import ParseError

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
        ("SELECT SKIP 5 a FROM t", None, 5, "SELECT SKIP 5 a FROM t"),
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


@pytest.mark.parametrize(
    "sql, expected",
    [
        # `FIRST`/`SKIP` values that aren't both integers stay as written, so
        # bound parameters keep their number and order
        ("SELECT FIRST ? a FROM t", "SELECT FIRST ? a FROM t"),
        ("SELECT SKIP ? a FROM t", "SELECT SKIP ? a FROM t"),
        ("SELECT FIRST ? SKIP 5 a FROM t", "SELECT FIRST ? SKIP 5 a FROM t"),
        ("SELECT FIRST 5 SKIP ? a FROM t", "SELECT FIRST 5 SKIP ? a FROM t"),
        ("SELECT FIRST ? SKIP ? a FROM t", "SELECT FIRST ? SKIP ? a FROM t"),
        ("SELECT FIRST (1 + 2) a FROM t", "SELECT FIRST (1 + 2) a FROM t"),
        (
            "SELECT FIRST (1 + 2) SKIP (3) a FROM t",
            "SELECT FIRST (1 + 2) SKIP 3 a FROM t",
        ),
        # only `?` and integers are written without parentheses
        ("SELECT SKIP (:n) a FROM t", "SELECT SKIP (:n) a FROM t"),
        (
            "SELECT FIRST (:m) SKIP (:n) a FROM t",
            "SELECT FIRST (:m) SKIP (:n) a FROM t",
        ),
        # an `OFFSET` that isn't an integer stays where it was written, after
        # the parameters of the `WHERE` clause
        ("SELECT a FROM t OFFSET ? ROWS", "SELECT a FROM t OFFSET ? ROWS"),
        ("SELECT a FROM t OFFSET :n ROWS", "SELECT a FROM t OFFSET :n ROWS"),
        (
            "SELECT a FROM t WHERE x = ? OFFSET ? ROWS",
            "SELECT a FROM t WHERE x = ? OFFSET ? ROWS",
        ),
        ("SELECT a FROM t OFFSET 5 ROWS", "SELECT SKIP 5 a FROM t"),
        # bounds that aren't both integers are written back as they were
        ("SELECT a FROM t ROWS ? TO ?", "SELECT a FROM t ROWS ? TO ?"),
        ("SELECT a FROM t ROWS :m TO :n", "SELECT a FROM t ROWS :m TO :n"),
        ("SELECT a FROM t ROWS 2 + 1 TO 10", "SELECT a FROM t ROWS 2 + 1 TO 10"),
        ("SELECT a FROM t ROWS 10 - 2 TO 10", "SELECT a FROM t ROWS 10 - 2 TO 10"),
        # sqlalchemy-firebird's `ROWS o + 1 TO o + n` with bound parameters
        ("SELECT a FROM t ROWS ? + 1 TO ? + ?", "SELECT a FROM t ROWS ? + 1 TO ? + ?"),
        ("SELECT a FROM t ROWS 2 + 1 TO 2 + ?", "SELECT a FROM t ROWS 3 TO 2 + ?"),
        ("SELECT a FROM t LIMIT 5", "SELECT a FROM t ROWS 5"),
        (
            "WITH x AS (SELECT 1 AS a) SELECT SKIP 5 a FROM x",
            "WITH x AS (SELECT 1 AS a) SELECT SKIP 5 a FROM x",
        ),
    ],
)
def test_round_trip(sql: str, expected: str) -> None:
    """
    Row limits that aren't plain integers keep their meaning when regenerated.
    """
    assert parse_one(sql, dialect=Firebird).sql(dialect=Firebird) == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a FROM t UNION ALL SELECT SKIP 2 b FROM u",
        "SELECT a FROM t UNION ALL SELECT FIRST 2 b FROM u",
        "SELECT FIRST 2 SKIP 1 a FROM t UNION ALL SELECT FIRST 2 SKIP 3 b FROM u",
        "SELECT a FROM t UNION ALL SELECT FIRST (1 + 2) b FROM u",
        "SELECT a FROM t UNION ALL SELECT b FROM u ROWS 3",
        "SELECT a FROM t UNION ALL SELECT b FROM u ROWS 3 TO 5",
        "SELECT a FROM t UNION SELECT b FROM u OFFSET 4 ROWS",
        "SELECT a FROM t UNION ALL SELECT b FROM u UNION ALL SELECT SKIP 2 c FROM v",
        # sqlglot groups the INTERSECT; `SKIP` stays on the innermost operand
        "SELECT a FROM t UNION (SELECT b FROM u INTERSECT SELECT SKIP 2 c FROM v)",
    ],
)
def test_set_operation_limits(sql: str) -> None:
    """
    `FIRST`/`SKIP` stay on their own UNION operand, and a trailing `ROWS` stays
    on the whole UNION.
    """
    assert parse_one(sql, dialect=Firebird).sql(dialect=Firebird) == sql


def test_skip_on_union_operand_is_not_moved() -> None:
    """
    `SKIP` on the last UNION operand skips rows of that operand only.
    """
    ast = parse_one(
        "SELECT a FROM t UNION ALL SELECT SKIP 2 b FROM u",
        dialect=Firebird,
    )

    assert ast.args.get("offset") is None
    assert ast.expression.args["offset"].expression == exp.Literal.number(2)


def test_skip_on_grouped_operand_is_not_moved() -> None:
    """
    `SKIP` on the last operand of an INTERSECT that sqlglot groups under a UNION
    stays on that operand, however deep it ends up.
    """
    ast = parse_one(
        "SELECT a FROM t UNION SELECT b FROM u INTERSECT SELECT SKIP 2 c FROM v",
        dialect=Firebird,
    )

    assert ast.args.get("offset") is None
    assert ast.sql(dialect=Firebird) == (
        "SELECT a FROM t UNION (SELECT b FROM u INTERSECT SELECT SKIP 2 c FROM v)"
    )


def test_rows_bounds_are_grouped() -> None:
    """
    The `Limit` and `Offset` built from `ROWS m TO n` keep each bound grouped,
    so they hold the right row count and offset when read on their own.
    """
    ast = parse_one("SELECT a FROM t ROWS 2 + 1 TO 10", dialect=Firebird)

    assert ast.args["limit"].expression.sql() == "(10) - (2 + 1) + 1"
    assert ast.args["offset"].expression.sql() == "(2 + 1) - 1"


@pytest.mark.parametrize(
    "sql, error",
    [
        ("SELECT a FROM t rows", "Expected a row count after ROWS"),
        ("SELECT a FROM t ROWS 3 TO", "Expected a row position after TO"),
        ("SELECT SKIP 2 a FROM t OFFSET 3 ROWS", "Found multiple 'OFFSET' clauses"),
    ],
)
def test_invalid_row_limits(sql: str, error: str) -> None:
    """
    `ROWS` with no row count or no end position, or two offsets, is an error.
    """
    with pytest.raises(ParseError, match=error):
        parse_one(sql, dialect=Firebird)
