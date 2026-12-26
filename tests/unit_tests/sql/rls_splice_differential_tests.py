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
"""
Differential tests for ``RLSMethod.AS_PREDICATE_SPLICE``.

Each query is filtered with the splice method and with ``AS_SUBQUERY``, both
results are run against the same in-memory SQLite fixture, and the rows must
match. Splicing may fall back to the sub-query method for a shape it can't
handle, but it must never return rows the sub-query method filters out.
"""

import sqlite3
from collections.abc import Iterator

import pytest

from superset.sql.parse import RLSMethod, SQLStatement, Table

FIXTURE = """
CREATE TABLE a (id INTEGER, tenant INTEGER, v TEXT, w TEXT);
CREATE TABLE b (id INTEGER, tenant INTEGER, a_id INTEGER, v TEXT);
CREATE TABLE c (id INTEGER, tenant INTEGER, b_id INTEGER);
CREATE TABLE allowed (id INTEGER, tenant INTEGER);
INSERT INTO a VALUES (1, 1, 'x', 'p'), (2, 2, 'y', 'q'), (3, 1, 'z', 'r'),
    (4, 2, NULL, 's');
INSERT INTO b VALUES (1, 1, 1, 'x'), (2, 2, 2, 'y'), (12, 1, 5, 'z'),
    (13, 2, 3, 'w'), (14, 1, 3, 'z');
INSERT INTO c VALUES (100, 1, 1), (101, 2, 2), (102, 1, 99), (103, 1, 12);
INSERT INTO allowed VALUES (1, 1), (2, 1), (12, 1), (13, 2);
"""

TENANT_RULES: dict[Table, list[str]] = {
    Table("a"): ["tenant = 1"],
    Table("b"): ["tenant = 1"],
    Table("c"): ["tenant = 1"],
    Table("a", "main"): ["tenant = 1"],
}

Rows = list[tuple[object, ...]]


@pytest.fixture(scope="module")
def connection() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(":memory:")
    conn.executescript(FIXTURE)
    yield conn
    conn.close()


def _filter(sql: str, rules: dict[Table, list[str]], method: RLSMethod) -> str:
    statement = SQLStatement(sql, "sqlite")
    statement.apply_rls(None, None, rules, method)
    return statement.format()


def _rows(connection: sqlite3.Connection, sql: str) -> Rows:
    return sorted(connection.execute(sql).fetchall(), key=repr)


def _assert_same_rows(
    connection: sqlite3.Connection,
    sql: str,
    rules: dict[Table, list[str]],
) -> None:
    if sqlite3.sqlite_version_info < (3, 39) and (
        " RIGHT JOIN " in sql or " FULL " in sql
    ):
        pytest.skip("RIGHT and FULL joins need SQLite 3.39 or newer")
    expected = _filter(sql, rules, RLSMethod.AS_SUBQUERY)
    spliced = _filter(sql, rules, RLSMethod.AS_PREDICATE_SPLICE)
    assert _rows(connection, spliced) == _rows(connection, expected), spliced


@pytest.mark.parametrize(
    "sql",
    [
        # trailing comments, after the statement and after its ``;``
        "SELECT id FROM a -- trailing",
        "SELECT id FROM a WHERE id > 0 -- trailing",
        "SELECT id FROM a /* trailing */",
        "SELECT * FROM a;\n-- trailing",
        "SELECT * FROM a; /* trailing */",
        "SELECT * FROM a WHERE id > 0;\n-- trailing",
        "SELECT * FROM a WHERE id = 1;",
        "SELECT * FROM a /* c */ WHERE id > 0",
        "SELECT * FROM a WHERE v = 'x' -- c\nOR v = 'y'",
        "SELECT * FROM a WHERE v = 'x' /* ) */ OR v = 'y'",
        "SELECT * FROM (SELECT * FROM a -- c\n) s",
        # comment markers and keywords inside string literals
        "SELECT * FROM a WHERE v = '--' OR v = 'x'",
        "SELECT * FROM a WHERE v = 'WHERE' ORDER BY id",
        # joins that take no ON
        "SELECT a.id, b.id FROM a CROSS JOIN b",
        "SELECT a.id, b.id FROM a NATURAL JOIN b",
        "SELECT a.id, b.id FROM a JOIN b USING (id)",
        "SELECT a.id, b.id FROM a, b WHERE a.id = b.a_id",
        "SELECT * FROM a JOIN b ON a.id = b.a_id, c",
        "SELECT * FROM a, c JOIN b ON c.b_id = b.id",
        "SELECT * FROM a CROSS JOIN b LEFT JOIN c ON c.b_id = b.id",
        "SELECT * FROM a NATURAL LEFT JOIN b",
        "SELECT * FROM a LEFT JOIN b USING (id)",
        # outer joins, with the filtered table on either side
        "SELECT a.id, b.id FROM a LEFT JOIN b ON a.id = b.a_id",
        "SELECT a.id, b.id FROM b LEFT JOIN a ON a.id = b.a_id",
        "SELECT a.id, b.id FROM a RIGHT JOIN b ON a.id = b.a_id",
        "SELECT a.id, b.id FROM a FULL OUTER JOIN b ON a.id = b.a_id",
        "SELECT a.id, b.id, c.id FROM a CROSS JOIN c RIGHT JOIN b ON a.id = b.a_id",
        "SELECT a.id, b.id FROM a, b RIGHT JOIN c ON b.id = c.b_id",
        "SELECT a.id, c.id FROM a LEFT JOIN b ON a.id = b.a_id "
        "RIGHT JOIN c ON c.b_id = b.id",
        "SELECT * FROM a LEFT OUTER JOIN b ON a.id = b.a_id "
        "LEFT JOIN c ON c.b_id = b.id",
        "SELECT * FROM a LEFT JOIN b ON a.id = b.a_id OR b.v = 'z' WHERE a.id > 0",
        # inner joins
        "SELECT a.id, b.id FROM a JOIN b ON a.id = b.a_id",
        "SELECT * FROM a JOIN b ON a.id = b.a_id OR b.v = 'z'",
        "SELECT a.id, b.id FROM a INNER JOIN b ON a.id = b.a_id "
        "LEFT JOIN c ON c.b_id = b.id",
        "SELECT a1.id, a2.id FROM a a1 JOIN a a2 ON a1.id = a2.id",
        "SELECT * FROM a AS b JOIN b AS a ON a.a_id = b.id",
        "SELECT * FROM a b, b a WHERE a.a_id = b.id",
        # existing WHERE clauses that need parentheses kept
        "SELECT a.id FROM a WHERE a.v = 'x' OR a.v = 'y'",
        "SELECT * FROM a WHERE NOT v = 'x'",
        "SELECT * FROM a WHERE id BETWEEN 1 AND 3",
        "SELECT * FROM a WHERE (id = 1 OR id = 3) AND v IS NOT NULL",
        # clauses after FROM
        "SELECT count(*) FROM a GROUP BY tenant HAVING count(*) > 0",
        "SELECT * FROM a GROUP BY id HAVING id IN (SELECT a_id FROM b)",
        "SELECT * FROM a LIMIT 2",
        "SELECT * FROM a ORDER BY id LIMIT 2 OFFSET 1",
        "SELECT * FROM a ORDER BY (SELECT 1)",
        "SELECT DISTINCT tenant FROM a",
        "SELECT max(id) FROM a",
        "SELECT id, row_number() OVER (ORDER BY id) FROM a",
        # set operations
        "SELECT id FROM a UNION SELECT id FROM b ORDER BY 1",
        "SELECT * FROM a WHERE id IN (1, 2) UNION ALL SELECT * FROM a WHERE id = 3",
        "SELECT * FROM a INTERSECT SELECT * FROM a WHERE id < 4",
        "SELECT * FROM a EXCEPT SELECT * FROM a WHERE id = 1",
        "SELECT * FROM (SELECT * FROM a UNION SELECT * FROM a) s",
        # sub-queries and CTEs
        "WITH q AS (SELECT * FROM a) SELECT * FROM q",
        "WITH a AS (SELECT * FROM b) SELECT * FROM a",
        "WITH q AS (SELECT * FROM a WHERE id > 1) "
        "SELECT * FROM q JOIN b ON q.id = b.a_id",
        "SELECT * FROM a WHERE id IN (SELECT a_id FROM b)",
        "SELECT * FROM a WHERE id = (SELECT max(a_id) FROM b)",
        "SELECT * FROM a WHERE EXISTS (SELECT 1 FROM b WHERE b.a_id = a.id)",
        "SELECT a.id, (SELECT count(*) FROM b WHERE b.a_id = a.id) FROM a",
        "SELECT a.id FROM a WHERE a.id IN "
        "(SELECT b.a_id FROM b WHERE b.v = 'x' OR b.v = 'y')",
        "SELECT * FROM (a)",
        "SELECT * FROM (SELECT * FROM a) s",
        "SELECT * FROM a, (SELECT * FROM b) s",
        # quoted and schema-qualified names
        'SELECT * FROM "a" WHERE id > 1',
        "SELECT * FROM main.a",
        "SELECT * FROM main.a JOIN b ON a.id = b.a_id",
    ],
)
def test_splice_matches_subquery(connection: sqlite3.Connection, sql: str) -> None:
    """
    The splice method returns the same rows as the sub-query method.
    """
    _assert_same_rows(connection, sql, TENANT_RULES)


@pytest.mark.parametrize(
    "sql, rules",
    [
        # a rule on one side of an outer join only, so the other side's
        # unmatched rows are kept
        (
            "SELECT a.id, b.id FROM a RIGHT JOIN b ON a.id = b.a_id",
            {Table("a"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id FROM a RIGHT JOIN b ON a.id = b.a_id",
            {Table("b"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id FROM a FULL JOIN b ON a.id = b.a_id",
            {Table("a"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id FROM a FULL JOIN b ON a.id = b.a_id",
            {Table("b"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id FROM a LEFT JOIN b ON a.id = b.a_id",
            {Table("a"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id FROM a LEFT JOIN b ON a.id = b.a_id",
            {Table("b"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id, c.id FROM a CROSS JOIN c RIGHT JOIN b ON a.id = b.a_id",
            {Table("c"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id, c.id FROM a, c FULL JOIN b ON c.b_id = b.id",
            {Table("c"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id, c.id FROM a LEFT JOIN b ON a.id = b.a_id "
            "RIGHT JOIN c ON c.b_id = b.id",
            {Table("a"): ["tenant = 1"]},
        ),
        (
            "SELECT a.id, b.id, c.id FROM a RIGHT JOIN b ON a.id = b.a_id CROSS JOIN c",
            {Table("c"): ["tenant = 1"]},
        ),
        # a predicate holding a sub-query, whose own columns must keep
        # reading the sub-query's table
        ("SELECT * FROM a", {Table("a"): ["id IN (SELECT id FROM allowed)"]}),
        (
            "SELECT * FROM a JOIN b ON a.id = b.a_id",
            {Table("a"): ["id IN (SELECT id FROM allowed)"]},
        ),
        (
            "SELECT * FROM b LEFT JOIN a ON a.id = b.a_id",
            {Table("a"): ["id IN (SELECT id FROM allowed)"]},
        ),
        ("SELECT * FROM a", {Table("a"): ["id = (SELECT min(id) FROM allowed)"]}),
        (
            "SELECT * FROM a",
            {Table("a"): ["EXISTS (SELECT 1 FROM allowed WHERE allowed.id = id)"]},
        ),
        # predicates with OR, NOT and CASE
        (
            "SELECT * FROM a WHERE v = 'x' OR v = 'y'",
            {Table("a"): ["tenant = 1 OR id = 2"]},
        ),
        (
            "SELECT * FROM a JOIN b ON a.id = b.a_id OR b.v = 'z'",
            {Table("b"): ["tenant = 1 OR id = 11"]},
        ),
        ("SELECT * FROM a", {Table("a"): ["tenant = 1", "id < 3"]}),
        (
            "SELECT * FROM a",
            {Table("a"): ["v IS NULL OR v = 'x'", "tenant = 2 OR tenant = 1"]},
        ),
        ("SELECT * FROM a", {Table("a"): ["NOT tenant = 2"]}),
        (
            "SELECT * FROM a",
            {Table("a"): ["CASE WHEN tenant = 1 THEN 1 ELSE 0 END = 1"]},
        ),
    ],
)
def test_splice_matches_subquery_for_predicate_shapes(
    connection: sqlite3.Connection,
    sql: str,
    rules: dict[Table, list[str]],
) -> None:
    """
    The splice method returns the same rows as the sub-query method for
    predicates of each shape.
    """
    _assert_same_rows(connection, sql, rules)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.id, b.id FROM a NATURAL JOIN b",
        "SELECT a.id, b.id FROM a JOIN b USING (id)",
        "SELECT * FROM main.a",
        "SELECT * FROM main.a JOIN b ON a.id = b.a_id",
    ],
)
def test_splice_filters_rows(connection: sqlite3.Connection, sql: str) -> None:
    """
    The fixture has rows for these queries that the rules keep and rows they
    filter out, so the differential tests above compare a real filter.
    """
    unfiltered = _rows(connection, sql)
    spliced = _rows(
        connection,
        _filter(sql, TENANT_RULES, RLSMethod.AS_PREDICATE_SPLICE),
    )
    assert spliced
    assert len(spliced) < len(unfiltered)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM a;\n-- trailing",
        "SELECT * FROM a; /* trailing */",
        "SELECT * FROM a WHERE id > 0;\n-- trailing",
    ],
)
def test_splice_before_trailing_comment(sql: str) -> None:
    """
    A comment after the statement's ``;`` keeps the statement spliced, with
    the predicate before the ``;`` and the comment kept as written, ended by a
    newline.
    """
    spliced = _filter(sql, TENANT_RULES, RLSMethod.AS_PREDICATE_SPLICE)
    statement, _, comment = sql.partition(";")
    assert spliced.endswith(f";{comment}\n")
    assert spliced.startswith(statement.split(" WHERE ")[0])
    assert "WHERE a.tenant = 1" in spliced


@pytest.mark.parametrize(
    "sql, rules",
    [
        # an alias that renames the table's columns
        ("SELECT * FROM a AS x(tenant, id)", TENANT_RULES),
        ("SELECT x.k FROM a AS x(k, t)", TENANT_RULES),
        # a predicate holding a sub-query
        ("SELECT * FROM a", {Table("a"): ["id IN (SELECT id FROM allowed)"]}),
    ],
)
def test_splice_falls_back_to_subquery(
    sql: str,
    rules: dict[Table, list[str]],
) -> None:
    """
    Shapes the splice method can't filter like the sub-query method are
    filtered with the sub-query method.
    """
    expected = SQLStatement(sql, "postgresql")
    expected.apply_rls(None, None, rules, RLSMethod.AS_SUBQUERY)
    spliced = SQLStatement(sql, "postgresql")
    assert spliced.apply_rls(None, None, rules, RLSMethod.AS_PREDICATE_SPLICE)
    assert spliced.format() == expected.format()
