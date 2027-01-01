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
# pylint: disable=invalid-name, redefined-outer-name, too-many-lines


import inspect
import itertools
import logging
import re
import sqlite3
from typing import Any

import pytest
import sqlglot
from pytest_mock import MockerFixture
from sqlglot import Dialect, Dialects, exp, parse_one
from sqlglot.optimizer.scope import build_scope, Scope, ScopeType, traverse_scope
from sqlglot.tokens import Token, TokenType

from superset.exceptions import QueryClauseValidationException, SupersetParseError
from superset.jinja_context import JinjaTemplateProcessor
from superset.sql.dialects import Odps
from superset.sql.parse import (
    _check_script_length,
    _comment_bodies,
    _comment_table,
    _CommentNormalizer,
    _CommentRewriteError,
    _CommentWriter,
    _count_weighted_table_references,
    _EXPRESSION_CONTEXT,
    _find_last_token_node,
    _find_table_sources,
    _get_select_trailing_child,
    _is_snowflake_nextval_column,
    _projection_end,
    _public_comment_table,
    _token_gaps,
    _traverse_statement_scopes,
    BaseSQLStatement,
    count_referenced_tables,
    CTASMethod,
    extract_tables_from_statement,
    find_unmatched_parenthesis,
    folds_unquoted_object_names,
    has_aggregate,
    is_atomic_expression,
    is_constant_expression,
    JinjaSQLResult,
    KQLTokenType,
    KustoKQLStatement,
    LimitMethod,
    Partition,
    partition_macro_table,
    process_jinja_sql,
    remove_quotes,
    RLSMethod,
    sanitize_clause,
    split_kql,
    SQLGLOT_DIALECTS,
    SQLScript,
    SQLStatement,
    strip_comments,
    Table,
    tokenize_kql,
    transpile_to_dialect,
)
from tests.integration_tests.conftest import with_feature_flags


def test_table() -> None:
    """
    Test the `Table` class and its string conversion.

    Special characters in the table, schema, or catalog name should be escaped correctly.
    """  # noqa: E501
    assert str(Table("tbname")) == "tbname"
    assert str(Table("tbname", "schemaname")) == "schemaname.tbname"
    assert (
        str(Table("tbname", "schemaname", "catalogname"))
        == "catalogname.schemaname.tbname"
    )
    assert (
        str(Table("table.name", "schema/name", "catalog\nname"))
        == "catalog%0Aname.schema%2Fname.table%2Ename"
    )


def test_table_qualify() -> None:
    """
    Test the `Table.qualify` method.

    The qualify method should add schema and/or catalog if not already set,
    but should not override existing values.
    """
    # Table with no schema or catalog
    table = Table("tbname")

    # Add schema only
    qualified = table.qualify(schema="schemaname")
    assert qualified.table == "tbname"
    assert qualified.schema == "schemaname"
    assert qualified.catalog is None
    assert str(qualified) == "schemaname.tbname"

    # Add catalog only
    qualified = table.qualify(catalog="catalogname")
    assert qualified.table == "tbname"
    assert qualified.schema is None
    assert qualified.catalog == "catalogname"
    assert str(qualified) == "catalogname.tbname"

    # Add both schema and catalog
    qualified = table.qualify(schema="schemaname", catalog="catalogname")
    assert qualified.table == "tbname"
    assert qualified.schema == "schemaname"
    assert qualified.catalog == "catalogname"
    assert str(qualified) == "catalogname.schemaname.tbname"

    # Table with existing schema - should not override
    table_with_schema = Table("tbname", "existingschema")
    qualified = table_with_schema.qualify(schema="newschema")
    assert qualified.schema == "existingschema"
    assert str(qualified) == "existingschema.tbname"

    # Table with existing catalog - should not override
    table_with_catalog = Table("tbname", catalog="existingcatalog")
    qualified = table_with_catalog.qualify(catalog="newcatalog")
    assert qualified.catalog == "existingcatalog"
    assert str(qualified) == "existingcatalog.tbname"

    # Table with existing schema and catalog - should not override
    fully_qualified = Table("tbname", "existingschema", "existingcatalog")
    qualified = fully_qualified.qualify(schema="newschema", catalog="newcatalog")
    assert qualified.schema == "existingschema"
    assert qualified.catalog == "existingcatalog"
    assert str(qualified) == "existingcatalog.existingschema.tbname"

    # Table with schema but no catalog - should add catalog only
    table_with_schema_only = Table("tbname", "existingschema")
    qualified = table_with_schema_only.qualify(
        schema="newschema", catalog="catalogname"
    )
    assert qualified.schema == "existingschema"
    assert qualified.catalog == "catalogname"
    assert str(qualified) == "catalogname.existingschema.tbname"

    # Table with catalog but no schema - should add schema only
    table_with_catalog_only = Table("tbname", catalog="existingcatalog")
    qualified = table_with_catalog_only.qualify(
        schema="schemaname", catalog="newcatalog"
    )
    assert qualified.schema == "schemaname"
    assert qualified.catalog == "existingcatalog"
    assert str(qualified) == "existingcatalog.schemaname.tbname"

    # Calling qualify with no arguments should return equivalent table
    qualified = table.qualify()
    assert qualified.table == table.table
    assert qualified.schema == table.schema
    assert qualified.catalog == table.catalog


def test_partition() -> None:
    """
    Test the `Partition` class and its string conversion.
    """
    # Test partitioned table with partition columns
    partition = Partition(is_partitioned_table=True, partition_column=("col1", "col2"))
    assert partition.is_partitioned_table is True
    assert partition.partition_column == ("col1", "col2")
    assert (
        str(partition)
        == "Partition(is_partitioned_table=True, partition_column=[col1, col2])"
    )

    # Test non-partitioned table
    partition_none = Partition(is_partitioned_table=False, partition_column=None)
    assert partition_none.is_partitioned_table is False
    assert partition_none.partition_column is None
    assert (
        str(partition_none)
        == "Partition(is_partitioned_table=False, partition_column=[None])"
    )

    # Test equality
    partition1 = Partition(is_partitioned_table=True, partition_column=("col1",))
    partition2 = Partition(is_partitioned_table=True, partition_column=("col1",))
    partition3 = Partition(is_partitioned_table=True, partition_column=("col2",))
    assert partition1 == partition2
    assert partition1 != partition3

    # A frozen dataclass with a tuple field must be hashable (a list field would
    # raise TypeError: unhashable type at hash time).
    assert hash(partition1) == hash(partition2)
    assert len({partition1, partition2, partition3}) == 2


def extract_tables_from_sql(sql: str, engine: str = "postgresql") -> set[Table]:
    """
    Helper function to extract tables from SQL.
    """
    dialect = SQLGLOT_DIALECTS.get(engine)
    return {
        table
        for statement in SQLScript(sql, engine).statements
        for table in extract_tables_from_statement(statement._parsed, dialect)
    }


@pytest.mark.parametrize(
    "engine,catalog,expected",
    [
        ("snowflake", "sales", "SALES"),
        ("snowflake", "Sales", "SALES"),
        ("snowflake", "SALES", "SALES"),
        ("snowflake", '"sales"', "sales"),
        ("snowflake", '"Sales"', "Sales"),
        ("snowflake", '"SALES"', "SALES"),
        ("postgresql", "sales", "sales"),
        ("postgresql", '"Sales"', "Sales"),
    ],
)
def test_extract_catalog_preserves_quoted_snowflake_case(
    engine: str, catalog: str, expected: str
) -> None:
    """Only unquoted Snowflake SQL catalogs are folded."""
    prefixes = ["SELECT * FROM"]
    if engine == "snowflake":
        prefixes.append("SHOW COLUMNS IN TABLE")
    for prefix in prefixes:
        statement = SQLStatement(f"{prefix} {catalog}.marts.orders", engine)
        assert extract_tables_from_statement(
            statement._parsed, SQLGLOT_DIALECTS.get(engine)
        ) == {Table("orders", "marts", expected)}


@pytest.mark.parametrize(
    "catalog,expected",
    [
        ("sales", "SALES"),
        ("Sales", "SALES"),
        ("SALES", "SALES"),
        ('"sales"', '"sales"'),
        ('"Sales"', '"Sales"'),
    ],
)
def test_snowflake_statement_spells_catalog_like_its_tables(
    catalog: str, expected: str
) -> None:
    """
    The statement itself is folded, not a copy, so the AST and ``tables`` agree.

    RLS rules are keyed by ``tables`` and matched against the AST, so an AST that
    still spells the catalog in lowercase silently drops the predicate.
    """
    sql = f"SELECT * FROM {catalog}.marts.orders"  # noqa: S608
    statement = SQLStatement(sql, "snowflake")
    assert statement._parsed.find(exp.Table).catalog == expected.strip('"')
    assert statement.format().endswith(f"{expected}.marts.orders")
    assert {t.catalog for t in statement.tables} == {expected.strip('"')}


def test_extract_tables_from_sql() -> None:
    """
    Test that referenced tables are parsed correctly from the SQL.
    """
    assert extract_tables_from_sql("SELECT * FROM tbname") == {Table("tbname")}
    assert extract_tables_from_sql("SELECT * FROM tbname foo") == {Table("tbname")}
    assert extract_tables_from_sql("SELECT * FROM tbname AS foo") == {Table("tbname")}

    # underscore
    assert extract_tables_from_sql("SELECT * FROM tb_name") == {Table("tb_name")}

    # quotes
    assert extract_tables_from_sql('SELECT * FROM "tbname"') == {Table("tbname")}

    # unicode
    assert extract_tables_from_sql('SELECT * FROM "tb_name" WHERE city = "Lübeck"') == {
        Table("tb_name")
    }

    # columns
    assert extract_tables_from_sql("SELECT field1, field2 FROM tb_name") == {
        Table("tb_name")
    }
    assert extract_tables_from_sql("SELECT t1.f1, t2.f2 FROM t1, t2") == {
        Table("t1"),
        Table("t2"),
    }

    # named table
    assert extract_tables_from_sql(
        "SELECT a.date, a.field FROM left_table a LIMIT 10"
    ) == {Table("left_table")}

    assert extract_tables_from_sql(
        "SELECT FROM (SELECT FROM forbidden_table) AS forbidden_table;"
    ) == {Table("forbidden_table")}

    assert extract_tables_from_sql(
        "select * from (select * from forbidden_table) forbidden_table"
    ) == {Table("forbidden_table")}


def test_extract_tables_copy_unload_reads() -> None:
    """
    A ``COPY`` unload reads its bare table, so extraction must report it.

    The query form (``COPY (SELECT ...) TO ...``) builds a SELECT scope and
    was already covered; the bare-table forms build no scope, so the table
    a ``COPY <table> TO ...`` / ``COPY INTO @stage FROM <table>`` reads was
    invisible to the per-table access check. The load forms write their
    target instead, which extraction leaves out like other write targets.
    """
    assert extract_tables_from_sql(
        "COPY secret_table TO '/tmp/out.csv'", "postgresql"
    ) == {Table("secret_table")}
    assert extract_tables_from_sql(
        "COPY sch.secret_table (a, b) TO STDOUT", "postgresql"
    ) == {Table("secret_table", "sch")}
    assert extract_tables_from_sql("COPY secret_table TO 'out.parquet'", "duckdb") == {
        Table("secret_table")
    }
    assert extract_tables_from_sql(
        "COPY INTO @my_stage FROM secret_table", "snowflake"
    ) == {Table("secret_table")}
    assert extract_tables_from_sql(
        "COPY INTO @my_stage FROM sch.secret_table", "snowflake"
    ) == {Table("secret_table", "sch")}
    # A quoted unload target (external location / stage path) parses as a
    # literal rather than a stage variable; the read table still counts.
    assert extract_tables_from_sql(
        "COPY INTO 's3://bucket/x' FROM secret_table", "snowflake"
    ) == {Table("secret_table")}
    assert extract_tables_from_sql(
        "COPY INTO '@my_stage/a b' FROM secret_table", "snowflake"
    ) == {Table("secret_table")}
    # Query form keeps working.
    assert extract_tables_from_sql(
        "COPY (SELECT * FROM secret_table) TO '/tmp/out.csv'", "postgresql"
    ) == {Table("secret_table")}
    # Load forms write the target; it is not a read.
    assert (
        extract_tables_from_sql("COPY secret_table FROM '/tmp/in.csv'", "postgresql")
        == set()
    )
    assert (
        extract_tables_from_sql("COPY INTO secret_table FROM @my_stage", "snowflake")
        == set()
    )


def test_count_referenced_tables() -> None:
    """
    Test that ``count_referenced_tables`` counts table reference occurrences
    (not distinct tables), ignoring dotted quoted aliases, and falls back to
    1 for unparseable SQL.
    """
    assert count_referenced_tables('SELECT * FROM "db.table1"', Dialects.SQLITE) == 1
    assert (
        count_referenced_tables(
            'SELECT COUNT(id) AS "metric.value" FROM "db.table1"', Dialects.SQLITE
        )
        == 1
    )
    assert (
        count_referenced_tables(
            'SELECT t1.b, t2.b FROM "db.table1" AS t1 '
            'JOIN "db.table2" AS t2 ON t1.a = t2.a',
            Dialects.SQLITE,
        )
        == 2
    )
    assert count_referenced_tables("this is not valid sql (((", Dialects.SQLITE) == 1
    assert count_referenced_tables("SHOW CREATE TABLE s1.t1", "mysql") == 1


def test_count_referenced_tables_self_join() -> None:
    """
    A self-join references the same physical table twice via two aliases;
    it must still count as 2 (a join), not 1 (deduplicated to a single
    table), or the caller's multi-table detection would incorrectly treat
    it as single-table.
    """
    assert (
        count_referenced_tables(
            'SELECT l.a, r.a FROM "db.table1" AS l JOIN "db.table1" AS r ON l.a = r.a',
            Dialects.SQLITE,
        )
        == 2
    )


def test_count_referenced_tables_cte_self_join() -> None:
    """
    A CTE that reads a single virtual table and is then self-joined must
    count as 2, matching the direct self-join case, since the CTE is
    inlined at each of its two consumption sites and triggers a read of
    that table for both sides of the join.
    """
    assert (
        count_referenced_tables(
            'WITH cte AS (SELECT a FROM "db.table1") '
            "SELECT l.a, r.a FROM cte AS l JOIN cte AS r ON l.a = r.a",
            Dialects.SQLITE,
        )
        == 2
    )
    # A CTE used exactly once, with no join, still counts as a single table.
    assert (
        count_referenced_tables(
            'WITH cte AS (SELECT a FROM "db.table1") SELECT a FROM cte',
            Dialects.SQLITE,
        )
        == 1
    )
    # A CTE joined against a distinct real table also counts as 2.
    assert (
        count_referenced_tables(
            'WITH cte AS (SELECT a FROM "db.table1") '
            'SELECT l.a, r.a FROM cte AS l JOIN "db.table2" AS r ON l.a = r.a',
            Dialects.SQLITE,
        )
        == 2
    )
    # Nested CTEs: a CTE built on top of another CTE, then self-joined,
    # still weights the base CTE's own table by the self-join count.
    assert (
        count_referenced_tables(
            'WITH base AS (SELECT a FROM "db.table1"), derived AS (SELECT a FROM base) '
            "SELECT l.a, r.a FROM derived AS l JOIN derived AS r ON l.a = r.a",
            Dialects.SQLITE,
        )
        == 2
    )


def test_count_referenced_tables_describe() -> None:
    """
    ``DESCRIBE`` (and other ``exp.Describe``/``exp.Command`` statements) has
    no join semantics for a per-table row cap to interact with, so it takes
    the plain unweighted table-extraction path rather than
    ``_count_weighted_table_references``.
    """
    assert count_referenced_tables("DESCRIBE table1", Dialects.SQLITE) == 1


def test_count_referenced_tables_derived_subqueries() -> None:
    """
    Two distinct derived (non-CTE) subqueries joined together must each
    resolve their own tables directly, without recursing as if they were
    CTE sources -- covering the branch in ``_count_weighted_table_references``
    where a selected source is a ``Scope`` but not a CTE.
    """
    assert (
        count_referenced_tables(
            'SELECT l.a, r.a FROM (SELECT a FROM "db.table1") AS l '
            'JOIN (SELECT a FROM "db.table1") AS r ON l.a = r.a',
            Dialects.SQLITE,
        )
        == 2
    )


def test_count_weighted_table_references_self_referential_scope_guard(
    mocker: MockerFixture,
) -> None:
    """
    ``_count_weighted_table_references`` must not recurse forever on a
    self-referential ``Scope`` graph, the shape a ``WITH RECURSIVE`` CTE
    could in principle produce if sqlglot ever resolved its own
    self-reference to the same ``Scope`` object instead of a bare
    ``exp.Table``. The ``seen`` guard must catch the repeat visit and treat
    it as contributing no further table reads.
    """
    from sqlglot.optimizer.scope import Scope, ScopeType  # noqa: PLC0415

    cte_scope = Scope.__new__(Scope)
    cte_scope.scope_type = ScopeType.CTE
    # The CTE's own body references itself.
    cte_scope._selected_sources = {"t": (None, cte_scope)}  # noqa: SLF001

    root_scope = Scope.__new__(Scope)
    root_scope.scope_type = ScopeType.ROOT
    root_scope._selected_sources = {"t": (None, cte_scope)}  # noqa: SLF001

    mocker.patch(
        "superset.sql.parse.traverse_scope",
        return_value=[cte_scope, root_scope],
    )

    assert _count_weighted_table_references(mocker.MagicMock()) == 0


def test_count_referenced_tables_respects_parse_length_cap(
    mocker: MockerFixture,
) -> None:
    """
    ``count_referenced_tables`` must not bypass ``SQL_MAX_PARSE_LENGTH``: an
    oversized statement should fail the length check before reaching
    sqlglot, and fall back to the conservative single-table count. The
    statement references two tables so that bypassing the guard (and
    reaching sqlglot) would produce a different, detectable result.
    """
    mocker.patch("superset.config.SQL_MAX_PARSE_LENGTH", 100)
    mocker.patch("superset.sql.parse.has_app_context", return_value=False)
    padding = "1, " * 50
    statement = (
        'SELECT * FROM "db.table1" AS t1 '  # noqa: S608
        'JOIN "db.table2" AS t2 ON t1.a = t2.a '
        f"WHERE t1.a IN ({padding}1)"
    )
    assert len(statement.encode("utf-8")) > 100
    assert count_referenced_tables(statement, Dialects.SQLITE) == 1


def test_extract_tables_subselect() -> None:
    """
    Test that tables inside subselects are parsed correctly.
    """
    assert extract_tables_from_sql(
        """
SELECT sub.*
FROM (
    SELECT *
        FROM s1.t1
        WHERE day_of_week = 'Friday'
    ) sub, s2.t2
WHERE sub.resolution = 'NONE'
"""
    ) == {Table("t1", "s1"), Table("t2", "s2")}

    assert extract_tables_from_sql(
        """
SELECT sub.*
FROM (
    SELECT *
    FROM s1.t1
    WHERE day_of_week = 'Friday'
) sub
WHERE sub.resolution = 'NONE'
"""
    ) == {Table("t1", "s1")}

    assert extract_tables_from_sql(
        """
SELECT * FROM t1
WHERE s11 > ANY (
    SELECT COUNT(*) /* no hint */ FROM t2
    WHERE NOT EXISTS (
        SELECT * FROM t3
        WHERE ROW(5*t2.s1,77)=(
            SELECT 50,11*s1 FROM t4
        )
    )
)
"""
    ) == {Table("t1"), Table("t2"), Table("t3"), Table("t4")}


def test_extract_tables_select_in_expression() -> None:
    """
    Test that parser works with `SELECT`s used as expressions.
    """
    assert extract_tables_from_sql("SELECT f1, (SELECT count(1) FROM t2) FROM t1") == {
        Table("t1"),
        Table("t2"),
    }
    assert extract_tables_from_sql(
        "SELECT f1, (SELECT count(1) FROM t2) as f2 FROM t1"
    ) == {
        Table("t1"),
        Table("t2"),
    }


def test_extract_tables_parenthesis() -> None:
    """
    Test that parenthesis are parsed correctly.
    """
    assert extract_tables_from_sql("SELECT f1, (x + y) AS f2 FROM t1") == {Table("t1")}


def test_extract_tables_with_schema() -> None:
    """
    Test that schemas are parsed correctly.
    """
    assert extract_tables_from_sql("SELECT * FROM schemaname.tbname") == {
        Table("tbname", "schemaname")
    }
    assert extract_tables_from_sql('SELECT * FROM "schemaname"."tbname"') == {
        Table("tbname", "schemaname")
    }
    assert extract_tables_from_sql('SELECT * FROM "schemaname"."tbname" foo') == {
        Table("tbname", "schemaname")
    }
    assert extract_tables_from_sql('SELECT * FROM "schemaname"."tbname" AS foo') == {
        Table("tbname", "schemaname")
    }


def test_extract_tables_union() -> None:
    """
    Test that `UNION` queries work as expected.
    """
    assert extract_tables_from_sql("SELECT * FROM t1 UNION SELECT * FROM t2") == {
        Table("t1"),
        Table("t2"),
    }
    assert extract_tables_from_sql("SELECT * FROM t1 UNION ALL SELECT * FROM t2") == {
        Table("t1"),
        Table("t2"),
    }
    assert extract_tables_from_sql(
        "SELECT * FROM t1 INTERSECT ALL SELECT * FROM t2"
    ) == {
        Table("t1"),
        Table("t2"),
    }


def test_extract_tables_select_from_values() -> None:
    """
    Test that selecting from values returns no tables.
    """
    assert extract_tables_from_sql("SELECT * FROM VALUES (13, 42)") == set()


def test_extract_tables_values_with_subquery() -> None:
    """
    Test that a top-level ``VALUES`` clause whose rows contain sub-queries has
    those sub-queries' tables extracted.

    A bare ``VALUES`` row expression is not a query sqlglot builds a scope for,
    so scope traversal alone would miss any table a scalar sub-query inside the
    row reads, even though the engine evaluates it.
    """
    assert extract_tables_from_sql(
        "VALUES ((SELECT string_agg(name, ',') FROM t1))"
    ) == {Table("t1")}

    assert extract_tables_from_sql(
        "VALUES ((SELECT max(id) FROM t1)), ((SELECT min(id) FROM t2))"
    ) == {Table("t1"), Table("t2")}

    # A CTE defined inside the sub-query resolves to its underlying table, not
    # the CTE alias.
    assert extract_tables_from_sql(
        "VALUES ((WITH c AS (SELECT * FROM t1) SELECT count(*) FROM c))"
    ) == {Table("t1")}
    # ...including when the CTE is referenced from a deeper sub-query.
    assert extract_tables_from_sql(
        "VALUES ((WITH c AS (SELECT * FROM t1) SELECT (SELECT count(*) FROM c)))"
    ) == {Table("t1")}

    # Rows with no sub-query still read no tables.
    assert extract_tables_from_sql("VALUES (1, 2), (3, 4)") == set()

    # A set operation operand sqlglot can't build a scope for falls back to a
    # flat scan, like the same fragment does outside ``VALUES``.
    assert extract_tables_from_sql(
        "VALUES ((SELECT 1 FROM t1 WHERE x IN (1 = 1 UNION ALL SELECT y FROM t2)))"
    ) == {Table("t1"), Table("t2")}


def test_extract_tables_select_array() -> None:
    """
    Test that queries selecting arrays work as expected.
    """
    assert extract_tables_from_sql(
        """
SELECT ARRAY[1, 2, 3] AS my_array
FROM t1 LIMIT 10
"""
    ) == {Table("t1")}


def test_extract_tables_select_if() -> None:
    """
    Test that queries with an `IF` work as expected.
    """
    assert extract_tables_from_sql(
        """
SELECT IF(CARDINALITY(my_array) >= 3, my_array[3], NULL)
FROM t1 LIMIT 10
"""
    ) == {Table("t1")}


def test_extract_tables_with_catalog() -> None:
    """
    Test that catalogs are parsed correctly.
    """
    assert extract_tables_from_sql("SELECT * FROM catalogname.schemaname.tbname") == {
        Table("tbname", "schemaname", "catalogname")
    }


def test_extract_tables_illdefined() -> None:
    """
    Test that ill-defined tables return an empty set.
    """
    with pytest.raises(SupersetParseError) as excinfo:
        extract_tables_from_sql("SELECT * FROM schemaname.")
    assert str(excinfo.value) == "Error parsing near '.' at line 1:25"

    with pytest.raises(SupersetParseError) as excinfo:
        extract_tables_from_sql("SELECT * FROM catalogname.schemaname.")
    assert str(excinfo.value) == "Error parsing near '.' at line 1:37"

    with pytest.raises(SupersetParseError) as excinfo:
        extract_tables_from_sql("SELECT * FROM catalogname..")
    assert str(excinfo.value) == "Error parsing near '.' at line 1:27"

    with pytest.raises(SupersetParseError) as excinfo:
        extract_tables_from_sql('SELECT * FROM "tbname')
    assert str(excinfo.value) == "Unable to parse script"

    # odd edge case that works
    assert extract_tables_from_sql("SELECT * FROM catalogname..tbname") == {
        Table(table="tbname", schema=None, catalog="catalogname")
    }


def test_extract_tables_show_tables_from() -> None:
    """
    Test `SHOW TABLES FROM`.

    No individual table target is extractable, so the statement must be
    flagged as unparseable for authorization purposes instead of passing
    strict scoping with an empty table set.
    """
    assert (
        extract_tables_from_sql("SHOW TABLES FROM s1 like '%order%'", "mysql") == set()
    )
    assert SQLScript(
        "SHOW TABLES FROM s1 like '%order%'", "mysql"
    ).has_unparseable_statement


def test_extract_tables_show_tables_starrocks_catalog_schema() -> None:
    """
    Regression guard for the StarRocks catalog-qualified schema override.

    Unlike MySQL, `db` there can itself be an ``exp.Table`` (built via
    ``_parse_table_parts(is_db_reference=True)`` so a dotted
    ``catalog.schema`` parses), which ``find_all(exp.Table)`` would
    otherwise also pick up as a phantom, empty-name table reference --
    breaking the invariant that a schema-only `SHOW TABLES` target extracts
    no tables and is flagged unparseable for authorization purposes.
    """
    assert (
        extract_tables_from_sql("SHOW TABLES IN catalog_1.schema_a", "starrocks")
        == set()
    )
    assert extract_tables_from_sql("SHOW TABLES FROM schema_a", "starrocks") == set()
    assert SQLScript(
        "SHOW TABLES IN catalog_1.schema_a", "starrocks"
    ).has_unparseable_statement

    # A target-bearing SHOW must still resolve the real table, threading the
    # catalog.schema `db` scope through correctly rather than dropping it
    # (`exp.Table.name` is empty for a schema-only reference; the schema and
    # catalog live in `.db`/`.catalog` instead).
    assert extract_tables_from_sql(
        "SHOW COLUMNS FROM tbl FROM catalog_1.schema_a", "starrocks"
    ) == {Table("tbl", "schema_a", "catalog_1")}


@pytest.mark.parametrize("clause", ["DROP KEY k", "DROP CHECK c"])
def test_starrocks_alter_table_drop_with_explicit_kind(clause: str) -> None:
    """
    sqlglot routes ``ALTER TABLE ... DROP KEY|CHECK`` through ``_parse_drop``
    with an explicit ``kind``; the StarRocks override must accept it.
    """
    from superset.sql.dialects.starrocks import StarRocks

    ast = sqlglot.parse_one(f"ALTER TABLE t {clause}", dialect=StarRocks)
    assert ast.find(exp.Drop) is not None


@pytest.mark.parametrize("engine", ["postgresql", "trino", "mysql"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        pytest.param(
            "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
            {"t0", "t1"},
            id="lateral",
        ),
        pytest.param(
            "SELECT * FROM t0 CROSS JOIN LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
            {"t0", "t1"},
            id="cross-join-lateral",
        ),
        pytest.param(
            "SELECT * FROM t0, LATERAL "
            "(VALUES ((SELECT a FROM t1)), ((SELECT a FROM t2 UNION SELECT a FROM t3)))"
            " v(x)",
            {"t0", "t1", "t2", "t3"},
            id="lateral-several-rows",
        ),
        pytest.param(
            "SELECT * FROM t0, LATERAL "
            "(VALUES ((SELECT a FROM t1 WHERE a IN (SELECT a FROM t2)))) v(x)",
            {"t0", "t1", "t2"},
            id="lateral-nested",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES ((SELECT a FROM t1))",
            {"t1"},
            id="insert",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES (1, (SELECT a FROM t1)), (2, (SELECT a FROM t2))",
            {"t1", "t2"},
            id="insert-several-rows",
        ),
        pytest.param(
            "CREATE TABLE x AS VALUES ((SELECT a FROM t1))",
            {"t1"},
            id="ctas",
        ),
        # A CTE referenced from the row resolves to the table it reads, and a
        # CTE defined inside the row is not a table.
        pytest.param(
            "WITH c AS (SELECT * FROM t1) "
            "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM c))) v(x)",
            {"t0", "t1"},
            id="lateral-outer-cte",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM t1) INSERT INTO t0 VALUES ((SELECT a FROM c))",
            {"t1"},
            id="insert-outer-cte",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES "
            "((WITH c AS (SELECT * FROM t1) SELECT count(*) FROM c))",
            {"t1"},
            id="insert-inner-cte",
        ),
        # In an UPDATE or a DELETE the scopes sqlglot does build hang off the
        # statement's own scope, which is where the CTEs are looked up.
        pytest.param(
            "UPDATE t0 SET a = (SELECT a FROM t1) "
            "FROM LATERAL (VALUES ((SELECT a FROM t2))) v(x)",
            {"t1", "t2"},
            id="update-lateral",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM t1) "
            "UPDATE t0 SET a = 1 FROM LATERAL (VALUES ((SELECT a FROM c))) v(x)",
            {"t1"},
            id="update-lateral-outer-cte",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM t1) "
            "DELETE FROM t0 USING LATERAL (VALUES ((SELECT a FROM c))) v(x)",
            {"t1"},
            id="delete-lateral-outer-cte",
        ),
        # Rows with no sub-query read no tables.
        pytest.param(
            "SELECT * FROM t0, LATERAL (VALUES (1), (2)) v(x)",
            {"t0"},
            id="lateral-literals",
        ),
        pytest.param("INSERT INTO t0 VALUES (1, 2)", set(), id="insert-literals"),
        pytest.param("CREATE TABLE x AS VALUES (1, 2)", set(), id="ctas-literals"),
    ],
)
def test_extract_tables_values_subquery_in_statement(
    sql: str,
    expected: set[str],
    engine: str,
) -> None:
    """
    Test that sub-queries in the rows of a ``VALUES`` list inside a ``LATERAL``,
    an ``INSERT`` or a ``CREATE TABLE ... AS`` have their tables extracted.

    sqlglot's scope traversal doesn't descend into those rows, even though the
    engine evaluates the sub-queries in them.
    """
    assert extract_tables_from_sql(sql, engine) == {Table(name) for name in expected}


def test_extract_tables_insert_parenthesized_values_subquery() -> None:
    """
    Test that a parenthesized ``VALUES`` list as the source of an ``INSERT``,
    which sqlglot reads as a column list, has its sub-query's tables extracted.
    """
    assert extract_tables_from_sql("INSERT INTO t0 (VALUES ((SELECT a FROM t1)))") == {
        Table("t1")
    }


def test_extract_tables_values_subquery_counted_once() -> None:
    """
    Test that a table read from a ``VALUES`` row is reported once per reference,
    including in the forms the scope traversal already covers.
    """
    for sql in (
        "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
        "SELECT * FROM t0, (VALUES ((SELECT a FROM t1))) v(x)",
        "SELECT * FROM t0 WHERE a IN (VALUES ((SELECT a FROM t1)))",
        "WITH c AS (SELECT * FROM t1) "
        "UPDATE t0 SET a = 1 FROM LATERAL (VALUES ((SELECT a FROM c))) v(x)",
    ):
        sources = _find_table_sources(sqlglot.parse_one(sql, "postgres"), None)
        assert [source.name for source in sources].count("t1") == 1


@pytest.mark.parametrize(
    "engine",
    [
        "awsathena",
        "bigquery",
        "clickhouse",
        "databricks",
        "db2",
        "doris",
        "duckdb",
        "hive",
        "mssql",
        "oracle",
        "presto",
        "redshift",
        "snowflake",
        "spark",
        "sqlite",
        "starrocks",
        "teradatasql",
    ],
)
@pytest.mark.parametrize(
    "sql, expected",
    [
        pytest.param(
            "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
            {"t0", "t1"},
            id="lateral",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES ((SELECT a FROM t1))",
            {"t1"},
            id="insert",
        ),
        pytest.param(
            "CREATE TABLE x AS VALUES ((SELECT a FROM t1))",
            {"t1"},
            id="ctas",
        ),
    ],
)
def test_extract_tables_values_subquery_other_dialects(
    sql: str,
    expected: set[str],
    engine: str,
) -> None:
    """
    Test that the three ``VALUES`` forms have their sub-query's tables extracted
    on the other dialects too, whether or not the engine itself accepts the form.
    """
    assert extract_tables_from_sql(sql, engine) == {Table(name) for name in expected}


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        pytest.param(
            "SELECT * FROM t0 CROSS APPLY (VALUES ((SELECT a FROM t1))) v(x)",
            "mssql",
            {Table("t0"), Table("t1")},
            id="cross-apply",
        ),
        pytest.param(
            "SELECT * FROM t0 OUTER APPLY (VALUES ((SELECT a FROM t1))) v(x)",
            "mssql",
            {Table("t0"), Table("t1")},
            id="outer-apply",
        ),
        pytest.param(
            "SELECT * FROM t0 "
            "LEFT JOIN LATERAL (VALUES ((SELECT a FROM t1))) v(x) ON TRUE",
            "postgresql",
            {Table("t0"), Table("t1")},
            id="left-join-lateral",
        ),
        pytest.param(
            "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM c1.s1.t1))) v(x)",
            "postgresql",
            {Table("t0"), Table("t1", "s1", "c1")},
            id="lateral-qualified",
        ),
        pytest.param(
            "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM t1, "
            "LATERAL (VALUES ((SELECT a FROM t2))) w(y)))) v(x)",
            "postgresql",
            {Table("t0"), Table("t1"), Table("t2")},
            id="lateral-in-lateral",
        ),
        pytest.param(
            "CREATE TABLE x AS "
            "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
            "postgresql",
            {Table("t0"), Table("t1")},
            id="ctas-select-lateral",
        ),
        pytest.param(
            "SELECT * INTO x FROM t0, LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
            "postgresql",
            {Table("t0"), Table("t1")},
            id="select-into-lateral",
        ),
        pytest.param(
            "INSERT INTO t0 (a, b) VALUES (1, (SELECT a FROM s1.t1))",
            "postgresql",
            {Table("t1", "s1")},
            id="insert-column-list-qualified",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES ((SELECT a FROM t1)) ON CONFLICT DO NOTHING",
            "postgresql",
            {Table("t1")},
            id="insert-on-conflict",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES ((SELECT a FROM t1)) RETURNING (SELECT a FROM t2)",
            "postgresql",
            {Table("t1"), Table("t2")},
            id="insert-returning",
        ),
        pytest.param(
            "INSERT OVERWRITE TABLE t0 VALUES ((SELECT a FROM t1))",
            "hive",
            {Table("t1")},
            id="insert-overwrite",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES ((SELECT a FROM t1 UNION SELECT a FROM t2))",
            "postgresql",
            {Table("t1"), Table("t2")},
            id="insert-set-operation",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES ((SELECT a FROM t1)); "
            "CREATE TABLE x AS VALUES ((SELECT a FROM t2))",
            "postgresql",
            {Table("t1"), Table("t2")},
            id="script",
        ),
        pytest.param(
            "CREATE VIEW x AS VALUES ((SELECT a FROM t1))",
            "postgresql",
            {Table("t1")},
            id="create-view",
        ),
        pytest.param(
            "DELETE FROM t0 USING LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
            "postgresql",
            {Table("t1")},
            id="delete-using-lateral",
        ),
        pytest.param(
            "MERGE INTO t0 USING (VALUES ((SELECT a FROM t1))) AS v(x) "
            "ON t0.a = v.x WHEN MATCHED THEN UPDATE SET a = v.x",
            "postgresql",
            {Table("t1")},
            id="merge-using-values",
        ),
        pytest.param(
            "MERGE INTO t0 USING t2 ON t0.a = t2.a "
            "WHEN NOT MATCHED THEN INSERT (a) VALUES ((SELECT a FROM t1))",
            "postgresql",
            {Table("t1"), Table("t2")},
            id="merge-insert-values",
        ),
        pytest.param(
            "COPY (VALUES ((SELECT a FROM t1))) TO 'out.csv'",
            "postgresql",
            {Table("t1")},
            id="copy-values",
        ),
    ],
)
def test_extract_tables_values_subquery_statement_forms(
    sql: str,
    engine: str,
    expected: set[Table],
) -> None:
    """
    Test the other statements a ``VALUES`` list with a sub-query in a row can sit
    in: other join and ``APPLY`` forms, qualified names, and the ``INSERT``,
    ``CREATE``, ``DELETE``, ``MERGE`` and ``COPY`` variants.
    """
    assert extract_tables_from_sql(sql, engine) == expected


_VALUES_SUBQUERY_STATEMENTS = [
    "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
    "SELECT * FROM t0, LATERAL "
    "(VALUES ((SELECT a FROM t1 WHERE a IN (SELECT a FROM t2)))) v(x)",
    "INSERT INTO t0 VALUES ((SELECT a FROM t1)), ((SELECT a FROM t2))",
    "CREATE TABLE x AS VALUES ((SELECT a FROM t1))",
    "VALUES ((SELECT a FROM t1))",
    "WITH c AS (SELECT * FROM t1) INSERT INTO t0 VALUES ((SELECT a FROM c))",
    "WITH c AS (SELECT * FROM t1) "
    "UPDATE t0 SET a = 1 FROM LATERAL (VALUES ((SELECT a FROM c))) v(x)",
    "MERGE INTO t0 USING t2 ON t0.a = t2.a "
    "WHEN NOT MATCHED THEN INSERT (a) VALUES ((SELECT a FROM t1))",
]


@pytest.mark.parametrize("sql", _VALUES_SUBQUERY_STATEMENTS)
def test_traverse_statement_scopes_one_scope_per_query(sql: str) -> None:
    """
    Test that every query in a statement gets exactly one scope, and that the
    scopes sqlglot builds itself come first, unchanged.
    """
    statement = parse_one(sql, "postgres")
    scopes = _traverse_statement_scopes(statement)
    expressions = [id(scope.expression) for scope in scopes]

    assert len(expressions) == len(set(expressions))
    assert {
        id(query) for query in statement.find_all(exp.Select, exp.SetOperation)
    } <= set(expressions)
    builtin = [id(scope.expression) for scope in traverse_scope(statement)]
    assert expressions[: len(builtin)] == builtin


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t0",
        "SELECT * FROM t0 WHERE a IN (SELECT a FROM t1)",
        "SELECT * FROM t0, (VALUES ((SELECT a FROM t1))) v(x)",
        "WITH c AS (SELECT * FROM t1) SELECT * FROM c UNION SELECT * FROM t2",
        "INSERT INTO t0 SELECT * FROM t1",
        "INSERT INTO t0 VALUES (1, 2)",
        "CREATE TABLE x AS SELECT * FROM t1",
    ],
)
def test_traverse_statement_scopes_nothing_missed(sql: str) -> None:
    """
    Test that a statement sqlglot traverses in full comes back as
    ``traverse_scope`` gives it.
    """
    statement = parse_one(sql, "postgres")
    assert [
        id(scope.expression) for scope in _traverse_statement_scopes(statement)
    ] == [id(scope.expression) for scope in traverse_scope(statement)]


@pytest.mark.parametrize(
    "sql",
    [
        "a IN (SELECT a FROM t1)",
        "a = (VALUES ((SELECT a FROM t1)))",
    ],
)
def test_traverse_statement_scopes_not_a_statement(sql: str) -> None:
    """
    Test that only whole statements are completed: a predicate is left to
    ``traverse_scope``, which builds no scope for it.
    """
    assert _traverse_statement_scopes(parse_one(sql, "postgres")) == []


@pytest.mark.parametrize(
    "sql, parent",
    [
        pytest.param(
            "SELECT * FROM t0, LATERAL (VALUES ((SELECT a FROM t1))) v(x)",
            "VALUES ((SELECT a FROM t1))",
            id="lateral",
        ),
        pytest.param(
            "INSERT INTO t0 VALUES ((SELECT a FROM t1))",
            "INSERT INTO t0 VALUES ((SELECT a FROM t1))",
            id="insert",
        ),
        pytest.param(
            "WITH c AS (SELECT 1) INSERT INTO t0 VALUES ((SELECT a FROM t1))",
            "WITH c AS (SELECT 1) INSERT INTO t0 VALUES ((SELECT a FROM t1))",
            id="insert-with-cte",
        ),
        pytest.param(
            "SELECT * FROM t0 WHERE a IN "
            "(SELECT a FROM t2, LATERAL (VALUES ((SELECT a FROM t1))) v(x))",
            "VALUES ((SELECT a FROM t1))",
            id="lateral-in-subquery",
        ),
    ],
)
def test_traverse_statement_scopes_added_scope(sql: str, parent: str) -> None:
    """
    Test that a query sqlglot left out is added as a sub-query scope of the
    nearest scope around it.
    """
    statement = parse_one(sql, "postgres")
    added = [
        scope
        for scope in _traverse_statement_scopes(statement)
        if scope.expression.sql("postgres") == "SELECT a FROM t1"
    ]
    assert len(added) == 1
    assert added[0].scope_type == ScopeType.SUBQUERY
    assert added[0].parent.expression.sql("postgres") == parent


def test_traverse_statement_scopes_resolves_outer_cte() -> None:
    """
    Test that a query added from a ``VALUES`` row sees the statement's CTEs: a
    reference to one is a CTE scope there, not a table.
    """
    statement = parse_one(
        "WITH c AS (SELECT * FROM t1) INSERT INTO t0 VALUES ((SELECT a FROM c))",
        "postgres",
    )
    scopes = {
        scope.expression.sql("postgres"): scope
        for scope in _traverse_statement_scopes(statement)
    }
    assert list(scopes) == ["SELECT * FROM t1", "SELECT a FROM c"]
    source = scopes["SELECT a FROM c"].sources["c"]
    assert isinstance(source, Scope)
    assert source.scope_type == ScopeType.CTE
    assert source is scopes["SELECT * FROM t1"]


def test_extract_tables_show_create_table() -> None:
    """
    Test `SHOW CREATE TABLE`.

    The target table must enter table-level authorization.
    """
    assert extract_tables_from_sql("SHOW CREATE TABLE s1.t1", "mysql") == {
        Table("t1", "s1")
    }
    assert not SQLScript("SHOW CREATE TABLE s1.t1", "mysql").has_unparseable_statement


def test_format_show_tables() -> None:
    """
    Test format when `ast.sql()` raises an exception.
    """
    assert (
        SQLScript("SHOW TABLES FROM s1 like '%order%'", "mysql").format()
        == "SHOW TABLES FROM s1 LIKE '%order%'"
    )


@pytest.mark.parametrize("engine", ["doris", "pydoris"])
@pytest.mark.parametrize(
    "function,expected",
    [
        ("VAR_SAMP", "VAR_SAMP"),
        ("VAR_POP", "VAR_POP"),
        ("VARIANCE", "VAR_POP"),
        ("STDDEV_SAMP", "STDDEV_SAMP"),
        ("STDDEV_POP", "STDDEV_POP"),
        ("STDDEV", "STDDEV_POP"),
    ],
)
def test_format_doris_statistics(engine: str, function: str, expected: str) -> None:
    """Both Doris URI names must preserve sample and population semantics."""
    sql = f"SELECT {function.lower()}(v_double) FROM samples"  # noqa: S608

    assert (
        SQLScript(sql, engine).format()
        == f"SELECT\n  {expected}(v_double)\nFROM samples"
    )


@pytest.mark.parametrize("engine", ["doris", "pydoris"])
def test_doris_parses_quoted_identifiers(engine: str) -> None:
    """Resolve backtick-quoted tables and columns for both Doris URI names."""
    sql = "SELECT `sales amount` FROM `sales db`.`order details`"
    statement = SQLStatement(sql, engine)

    assert statement.tables == {Table("order details", schema="sales db")}
    assert " ".join(statement.format().split()) == sql


def test_format_no_dialect() -> None:
    """
    Test format with an engine that has no corresponding dialect.
    """
    assert (
        SQLScript("SELECT col FROM t WHERE col NOT IN (1, 2)", "dremio").format()
        == """
SELECT
  col
FROM t
WHERE
  NOT col IN (1, 2)
        """.strip()
    )


def test_format_odps_keeps_backticks_and_string_type() -> None:
    """
    Test that formatting ODPS (MaxCompute) SQL keeps its identifier quoting and types.

    The table preview formats the generated ``SELECT *``; a schema that needs
    quoting, such as ``default``, has to stay backtick-quoted and ``STRING`` has
    to stay ``STRING`` for MaxCompute to accept the query.
    """
    sql = (
        "SELECT * FROM `default`.`my_table` WHERE CAST(pt AS STRING) LIKE '%' LIMIT 100"
    )
    assert (
        SQLScript(sql, "odps").format()
        == """
SELECT
  *
FROM `default`.`my_table`
WHERE
  CAST(pt AS STRING) LIKE '%'
LIMIT 100
        """.strip()
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT DATEDIFF(a, b, 'mm') FROM t",
        "SELECT REGEXP_REPLACE(a, 'x', 'y', 1) FROM t",
        "SELECT NAMED_STRUCT('f1', a, 'f2', b) FROM t",
        "SELECT `my col` FROM `p`.`s`.`t`",
        "SELECT * FROM t WHERE pt = TO_CHAR(DATEADD(GETDATE(), -1, 'dd'), 'yyyymmdd')",
        "SELECT * FROM t WHERE a RLIKE 'x' AND NOT b RLIKE 'y'",
        "SELECT INSTR(a, 'b'), INSTR(a, 'b', 2, 1) FROM t",
        "SELECT WEEKOFYEAR(dt) FROM t",
        "SELECT DATE_ADD(ds, 1), DATE_SUB(ds, 1) FROM t",
    ],
)
def test_format_odps_keeps_maxcompute_functions(sql: str) -> None:
    """
    Test that formatting ODPS (MaxCompute) SQL doesn't rewrite valid functions.

    SQL Lab runs the regenerated SQL, so a dialect that drops the DATEDIFF unit,
    the REGEXP_REPLACE occurrence or the NAMED_STRUCT field names silently
    changes what the query does. The same goes for spellings MaxCompute doesn't
    have: ``REGEXP_LIKE`` for ``RLIKE``, ``STR_POSITION`` for ``INSTR``,
    ``WEEK_OF_YEAR`` for ``WEEKOFYEAR`` and a third ``DATE_ADD`` argument.
    """
    assert " ".join(SQLScript(sql, "odps").format().split()) == sql


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            """SELECT "O'Brien" AS b FROM t""",
            r"SELECT 'O\'Brien' AS b FROM t",
        ),
        (
            r"SELECT 'it\'s' AS b FROM t",
            r"SELECT 'it\'s' AS b FROM t",
        ),
        (
            r"""SELECT "say \"hi\"" AS b FROM t""",
            """SELECT 'say "hi"' AS b FROM t""",
        ),
    ],
)
def test_format_odps_escapes_quotes_with_backslash(sql: str, expected: str) -> None:
    """
    Test that ODPS (MaxCompute) string literals escape quotes with a backslash.

    MaxCompute escapes with a backslash, not by doubling the quote. Strings are
    regenerated single-quoted, so an apostrophe from a double-quoted literal has
    to come out as ``\\'``: ``''`` would read as two adjacent literals.
    """
    assert " ".join(SQLScript(sql, "odps").format().split()) == expected


@pytest.mark.parametrize(
    "sql",
    [
        # an escape MaxCompute doesn't define: it drops the backslash, so
        # doubling it would turn the pattern ``d{4}`` into ``\d{4}``
        r"SELECT * FROM t WHERE a RLIKE '\d{4}'",
        r"SELECT * FROM t WHERE a LIKE '100\%'",
        # an escaped backslash
        r"SELECT * FROM t WHERE a RLIKE '\\d+'",
        r"SELECT REGEXP_REPLACE(a, '\\d+', 'n') FROM t",
        r"SELECT 'a\\' AS b, 'c' AS d FROM t",
        r"SELECT 'a\\\'b' AS c FROM t",
        # escapes MaxCompute defines
        r"SELECT 'a\tb', 'a\nb', 'a\rb', 'a\0b', 'a\001b', 'a\x41b' FROM t",
    ],
)
def test_format_odps_keeps_backslash_sequences(sql: str) -> None:
    """
    Test that ODPS (MaxCompute) string literals keep backslash sequences as written.

    The engine gives ``\\d`` and ``\\\\d`` different values, so regenerating one
    as the other changes what a pattern matches.
    """
    assert " ".join(SQLScript(sql, "odps").format().split()) == sql


def test_format_odps_folds_adjacent_string_literals() -> None:
    """
    Test what a doubled quote inside an ODPS (MaxCompute) literal becomes.

    MaxCompute doesn't escape a quote by doubling it, so ``'it''s'`` is the two
    adjacent literals ``'it'`` and ``'s'``. They are regenerated as one
    ``CONCAT`` call, as for any adjacent literals.
    """
    assert (
        " ".join(SQLScript("SELECT 'it''s' AS b FROM t", "odps").format().split())
        == "SELECT CONCAT('it', 's') AS b FROM t"
    )
    assert (
        " ".join(SQLScript("SELECT 'a' 'b' AS c FROM t", "odps").format().split())
        == "SELECT CONCAT('a', 'b') AS c FROM t"
    )


@pytest.mark.parametrize(
    "sql, tables, has_mutation",
    [
        ("SELECT * FROM t", {Table("t")}, False),
        ("SELECT * FROM `default`.`my_table`", {Table("my_table", "default")}, False),
        (
            "SELECT * FROM p.s.t1 JOIN `p2`.`s2`.`t2` ON t1.a = t2.a",
            {Table("t1", "s", "p"), Table("t2", "s2", "p2")},
            False,
        ),
        # names are reported as written, quoted or not
        ("SELECT * FROM MyTable", {Table("MyTable")}, False),
        ("SELECT * FROM `MyTable`", {Table("MyTable")}, False),
        ("WITH c AS (SELECT * FROM s) SELECT * FROM c", {Table("s")}, False),
        (
            "SELECT * FROM t LATERAL VIEW EXPLODE(arr) x AS y",
            {Table("t")},
            False,
        ),
        # the functions this dialect keeps as written don't hide the table
        (
            "SELECT TO_CHAR(dt, 'yyyymmdd'), DATEDIFF(a, b, 'mm') FROM t "
            "WHERE a RLIKE 'x'",
            {Table("t")},
            False,
        ),
        ("SELECT 'DROP TABLE t' FROM t", {Table("t")}, False),
        (
            "INSERT OVERWRITE TABLE t PARTITION (pt='1') SELECT * FROM s",
            {Table("s")},
            True,
        ),
        ("INSERT INTO t VALUES (1)", set(), True),
        ("CREATE TABLE a AS SELECT * FROM b", {Table("b")}, True),
        ("TRUNCATE TABLE t", set(), True),
        ("DROP TABLE IF EXISTS t", set(), True),
        ("ALTER TABLE t DROP PARTITION (pt='1')", set(), True),
        ("DELETE FROM t WHERE a = 1", set(), True),
        ("UPDATE t SET a = 1", set(), True),
        (
            "MERGE INTO t USING s ON t.a = s.a WHEN MATCHED THEN UPDATE SET t.b = s.b",
            {Table("s")},
            True,
        ),
        ("SELECT 1; DROP TABLE t", set(), True),
        ("SELECT * FROM a; SELECT * FROM `b`", {Table("a"), Table("b")}, False),
    ],
)
def test_odps_tables_and_has_mutation(
    sql: str,
    tables: set[Table],
    has_mutation: bool,
) -> None:
    """
    Test table extraction and mutation detection for ODPS (MaxCompute) SQL.

    Both read the tree this dialect parses, and they decide which datasets a
    query is checked against and whether it may run on a read-only connection.
    Table names come back as written; matching them to datasets without regard
    to case is ``folds_unquoted_object_names``'s part.
    """
    script = SQLScript(sql, "odps")
    assert {
        table for statement in script.statements for table in statement.tables
    } == tables
    assert script.has_mutation() is has_mutation


def _odps_trees(script: SQLScript) -> list[exp.Expr]:
    """
    The parsed expression of each statement in an ODPS script.
    """
    trees = [statement._parsed for statement in script.statements]
    assert all(isinstance(tree, exp.Expr) for tree in trees)
    return trees


def _odps_round_trip_problem(sql: str) -> str | None:
    """
    Regenerate ODPS SQL and compare it with what was parsed.

    Returns ``None`` when the round trip is clean, otherwise a description of
    what changed. Input that doesn't parse raises ``SupersetParseError``.
    """

    def string_values(script: SQLScript) -> list[str]:
        return [
            literal.this
            for tree in _odps_trees(script)
            for literal in tree.find_all(exp.Literal)
            if literal.is_string
        ]

    parsed = SQLScript(sql, "odps")
    regenerated = parsed.format()
    try:
        reparsed = SQLScript(regenerated, "odps")
    except SupersetParseError:
        return f"{sql!r} regenerates as {regenerated!r}, which doesn't parse"

    if len(reparsed.statements) != len(parsed.statements):
        return (
            f"{sql!r} has {len(parsed.statements)} statement(s), "
            f"{regenerated!r} has {len(reparsed.statements)}"
        )
    if string_values(reparsed) != string_values(parsed):
        return (
            f"{sql!r} holds {string_values(parsed)!r}, "
            f"{regenerated!r} holds {string_values(reparsed)!r}"
        )
    if reparsed.format() != regenerated:
        return f"{regenerated!r} regenerates as {reparsed.format()!r}"
    return None


def _odps_literal_bodies(atoms: list[str], max_atoms: int) -> set[str]:
    """
    Every string made of up to ``max_atoms`` of the given pieces.
    """
    return {
        "".join(combination)
        for size in range(1, max_atoms + 1)
        for combination in itertools.product(atoms, repeat=size)
    }


# quotes and backslashes alone and in the pairs the tokenizer reads as one unit
ODPS_QUOTE_ATOMS = ["a", "'", '"', "\\", "\\\\", "\\'", '\\"']
# characters that change what follows a backslash, or end a statement
ODPS_EXTRA_ATOMS = [";", "n", "d", "\n", "\t", " "]


def test_format_odps_string_literals_round_trip() -> None:
    """
    Test that regenerated ODPS (MaxCompute) string literals keep their value.

    Generated SQL is what gets executed, so for every literal that parses,
    in either quote style, the regenerated SQL has to parse back to the same
    literal values and the same number of statements. A literal that ends early
    would leave the rest of its text outside the string.
    """
    bodies = _odps_literal_bodies(ODPS_QUOTE_ATOMS, 4) | _odps_literal_bodies(
        ODPS_QUOTE_ATOMS + ODPS_EXTRA_ATOMS, 3
    )
    checked = {"'": 0, '"': 0}
    problems = []
    for body in sorted(bodies):
        for quote in checked:
            sql = f"SELECT {quote}{body}{quote} AS c FROM t"  # noqa: S608
            try:
                problem = _odps_round_trip_problem(sql)
            except SupersetParseError:
                continue
            checked[quote] += 1
            if problem:
                problems.append(problem)

    # most bodies with an unbalanced quote don't parse; make sure plenty do,
    # in each quote style
    assert checked["'"] > 2000
    assert checked['"'] > 2000
    assert problems == []


def test_odps_round_trip_problem_raises_for_unparseable_sql() -> None:
    """
    Test that the round-trip helper doesn't pass input it couldn't parse.
    """
    with pytest.raises(SupersetParseError):
        _odps_round_trip_problem("SELECT 'a FROM t")


def test_format_odps_json_path_with_quote_in_key() -> None:
    """
    Test an ODPS (MaxCompute) JSON path whose key holds a double quote.

    The path is regenerated with the key in double quotes and the quote
    escaped. That text isn't a path sqlglot can read back, so the second pass
    keeps it as a plain string: still one literal in one statement, and stable.
    """
    sql = r"""SELECT JSON_EXTRACT(j, "$['a\"b']") FROM t"""
    regenerated = " ".join(SQLScript(sql, "odps").format().split())
    assert regenerated == r"""SELECT JSON_EXTRACT(j, '$["a\\"b"]') FROM t"""

    reparsed = SQLScript(regenerated, "odps")
    assert len(reparsed.statements) == 1
    assert [
        literal.this for literal in _odps_trees(reparsed)[0].find_all(exp.Literal)
    ] == [r"""$["a\\"b"]"""]
    assert " ".join(reparsed.format().split()) == regenerated


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            r"""SELECT "it\'s" AS b FROM t""",
            r"SELECT 'it\'s' AS b FROM t",
        ),
        (
            r"""SELECT * FROM t WHERE a = "x\'; DROP TABLE t; --" """.strip(),
            r"SELECT * FROM t WHERE a = 'x\'; DROP TABLE t; --'",
        ),
        (
            r"""SELECT 'say \"hi\"' AS b FROM t""",
            """SELECT 'say "hi"' AS b FROM t""",
        ),
        (
            r"""SELECT "a\\'b" AS c FROM t""",
            r"SELECT 'a\\\'b' AS c FROM t",
        ),
    ],
)
def test_format_odps_reads_escaped_quotes_in_either_quote_style(
    sql: str,
    expected: str,
) -> None:
    """
    Test that a backslash-escaped quote is one quote character in any literal.

    ``\\'`` inside a double-quoted literal is an apostrophe, the same as inside
    a single-quoted one. Keeping the backslash and then escaping the apostrophe
    again would regenerate ``'it\\\\'s'``, which ends after the backslash.
    """
    script = SQLScript(sql, "odps")
    assert " ".join(script.format().split()) == expected
    assert len(SQLScript(script.format(), "odps").statements) == 1
    assert _odps_round_trip_problem(sql) is None


def test_format_odps_literal_from_any_text_stays_one_literal() -> None:
    """
    Test that an ODPS (MaxCompute) literal can't end early, whatever its text.

    Not every literal comes from a parsed literal: a date part written as a
    backtick identifier becomes one, for example. Whatever the text holds, the
    generated literal has to read back as a single literal in a single
    statement, and regenerate as the same SQL.
    """
    texts = _odps_literal_bodies(ODPS_QUOTE_ATOMS, 4) | _odps_literal_bodies(
        ODPS_QUOTE_ATOMS + ODPS_EXTRA_ATOMS, 3
    )
    problems = []
    for text in sorted(texts):
        sql = exp.select(exp.Literal.string(text).as_("c")).from_("t").sql(Odps)
        try:
            reparsed = SQLScript(sql, "odps")
        except SupersetParseError:
            problems.append(f"{text!r} generates {sql!r}, which doesn't parse")
            continue
        literals = [
            literal
            for tree in _odps_trees(reparsed)
            for literal in tree.find_all(exp.Literal)
        ]
        if len(reparsed.statements) != 1 or len(literals) != 1:
            problems.append(f"{text!r} generates {sql!r}")
        elif (regenerated := _odps_trees(reparsed)[0].sql(Odps)) != sql:
            problems.append(f"{sql!r} regenerates as {regenerated!r}")

    assert problems == []


@pytest.mark.parametrize(
    "template",
    [
        "SELECT DATE_ADD(ds, 1, `{name}`) FROM t",
        "SELECT DATE_TRUNC(`{name}`, ds) FROM t",
    ],
)
def test_format_odps_literal_built_from_identifier(template: str) -> None:
    """
    Test ODPS (MaxCompute) functions that turn a backtick identifier into a string.

    The identifier's text reaches the generator without having been read as a
    string literal, so it can hold a lone backslash before a quote.
    """
    names = _odps_literal_bodies(ODPS_QUOTE_ATOMS + [";", " "], 3) | {
        "x\\' FROM t; DROP TABLE t; --",
        "x\\\\' FROM t; DROP TABLE t; --",
    }
    problems = []
    for name in sorted(names):
        sql = template.format(name=name)
        parsed = SQLScript(sql, "odps")
        regenerated = parsed.format()
        try:
            reparsed = SQLScript(regenerated, "odps")
        except SupersetParseError:
            problems.append(f"{sql!r} regenerates as {regenerated!r}")
            continue
        if (
            len(parsed.statements) != 1
            or len(reparsed.statements) != 1
            or reparsed.format() != regenerated
            or reparsed.statements[0].tables != parsed.statements[0].tables
        ):
            problems.append(f"{sql!r} regenerates as {regenerated!r}")

    assert problems == []


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(a, 'x', 'i')",
            "SELECT * FROM t WHERE REGEXP_LIKE(a, 'x', 'i')",
        ),
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(a OR b, 'x')",
            "SELECT * FROM t WHERE (a OR b) RLIKE 'x'",
        ),
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(a, b OR c)",
            "SELECT * FROM t WHERE a RLIKE (b OR c)",
        ),
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(a = b, 'x')",
            "SELECT * FROM t WHERE (a = b) RLIKE 'x'",
        ),
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(NOT a, 'x')",
            "SELECT * FROM t WHERE (NOT a) RLIKE 'x'",
        ),
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(CONCAT(a, b), 'x')",
            "SELECT * FROM t WHERE CONCAT(a, b) RLIKE 'x'",
        ),
        (
            "SELECT * FROM t WHERE a || b RLIKE 'x' OR c",
            "SELECT * FROM t WHERE a || b RLIKE 'x' OR c",
        ),
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(a, b LIKE c ESCAPE '!')",
            "SELECT * FROM t WHERE a RLIKE (b LIKE c ESCAPE '!')",
        ),
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(a LIKE b ESCAPE '!', 'x')",
            "SELECT * FROM t WHERE (a LIKE b ESCAPE '!') RLIKE 'x'",
        ),
    ],
)
def test_format_odps_rlike_keeps_its_operands(sql: str, expected: str) -> None:
    """
    Test that ``RLIKE`` is generated around the same operands that were parsed.

    ``REGEXP_LIKE(a OR b, 'x')`` has one first argument; written as an operator
    without parentheses it would read as ``a OR (b RLIKE 'x')``. A call with
    flags has no operator form and stays a call.
    """

    def operands(script: SQLScript) -> list[exp.Expr]:
        rlike = _odps_trees(script)[0].find(exp.RegexpLike)
        assert rlike is not None
        return [rlike.this.unnest(), rlike.expression.unnest()]

    script = SQLScript(sql, "odps")
    regenerated = _odps_trees(script)[0].sql(Odps)
    assert regenerated == expected
    assert operands(SQLScript(regenerated, "odps")) == operands(script)
    assert operands(SQLScript(script.format(), "odps")) == operands(script)


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            "SELECT REGEXP_LIKE(a, 'x') || 'y' FROM t",
            "SELECT (a RLIKE 'x') || 'y' FROM t",
        ),
        (
            "SELECT 'y' || REGEXP_LIKE(a, 'x') FROM t",
            "SELECT 'y' || (a RLIKE 'x') FROM t",
        ),
        (
            "SELECT REGEXP_LIKE(a, 'x') + 1 FROM t",
            "SELECT (a RLIKE 'x') + 1 FROM t",
        ),
        (
            "SELECT -REGEXP_LIKE(a, 'x') FROM t",
            "SELECT -(a RLIKE 'x') FROM t",
        ),
        (
            "SELECT REGEXP_LIKE(a, 'x')[0] FROM t",
            "SELECT (a RLIKE 'x')[0] FROM t",
        ),
        (
            "SELECT * FROM t WHERE b LIKE REGEXP_LIKE(a, 'x')",
            "SELECT * FROM t WHERE b LIKE (a RLIKE 'x')",
        ),
        (
            "SELECT * FROM t WHERE b = REGEXP_LIKE(a, 'x')",
            "SELECT * FROM t WHERE b = (a RLIKE 'x')",
        ),
        (
            "SELECT * FROM t WHERE b BETWEEN REGEXP_LIKE(a, 'x') AND c",
            "SELECT * FROM t WHERE b BETWEEN (a RLIKE 'x') AND c",
        ),
        (
            "SELECT * FROM t WHERE REGEXP_LIKE(a, 'x') IN (b, c)",
            "SELECT * FROM t WHERE (a RLIKE 'x') IN (b, c)",
        ),
        # parentheses that were written aren't doubled
        (
            "SELECT (a RLIKE 'x') || 'y' FROM t",
            "SELECT (a RLIKE 'x') || 'y' FROM t",
        ),
        # nothing to add under AND, OR, NOT, or outside an operator
        (
            "SELECT * FROM t WHERE NOT REGEXP_LIKE(a, 'x') AND REGEXP_LIKE(b, 'y')",
            "SELECT * FROM t WHERE NOT a RLIKE 'x' AND b RLIKE 'y'",
        ),
        (
            "SELECT REGEXP_LIKE(a, 'x') AS c, COALESCE(REGEXP_LIKE(a, 'x'), b) FROM t",
            "SELECT a RLIKE 'x' AS c, COALESCE(a RLIKE 'x', b) FROM t",
        ),
        # an ESCAPE clause follows the predicate as it is
        (
            "SELECT * FROM t WHERE a LIKE b RLIKE c ESCAPE '!'",
            "SELECT * FROM t WHERE (a LIKE b) RLIKE c ESCAPE '!'",
        ),
        # a call with flags stays a call, which needs no parentheses
        (
            "SELECT REGEXP_LIKE(a, 'x', 'i') || 'y' FROM t",
            "SELECT REGEXP_LIKE(a, 'x', 'i') || 'y' FROM t",
        ),
    ],
)
def test_format_odps_rlike_as_an_operand(sql: str, expected: str) -> None:
    """
    Test that ``RLIKE`` stays one operand of the operator around it.

    ``REGEXP_LIKE(a, 'x') || 'y'`` concatenates the result of the match;
    written as ``a RLIKE 'x' || 'y'`` it would match ``a`` against ``'x' || 'y'``.
    """

    def without_parentheses(script: SQLScript) -> exp.Expr:
        tree = _odps_trees(script)[0].copy()
        for paren in list(tree.find_all(exp.Paren)):
            paren.replace(paren.this)
        return tree

    script = SQLScript(sql, "odps")
    regenerated = _odps_trees(script)[0].sql(Odps)
    assert regenerated == expected
    reparsed = SQLScript(regenerated, "odps")
    assert without_parentheses(reparsed) == without_parentheses(script)
    assert _odps_trees(reparsed)[0].sql(Odps) == regenerated


def test_format_oracle_group_by_keeps_explicit_expressions() -> None:
    """
    Test that formatting Oracle SQL doesn't rewrite ``GROUP BY`` to ordinals.

    Oracle doesn't support positional grouping (``GROUP BY 1, 2``) and fails
    with ``ORA-00979: not a GROUP BY expression``. sqlglot < 27.21.0 rewrote
    ``GROUP BY`` expressions that matched aliased projections into ordinals
    when generating Oracle SQL, breaking chart queries.

    Regression test for https://github.com/apache/superset/issues/35414,
    fixed by upgrading sqlglot.
    """
    sql = (
        "SELECT TRUNC(CAST(order_date AS DATE), 'MONTH') AS __timestamp, "
        'region AS region, SUM(sales) AS "SUM(sales)" '
        "FROM orders "
        "GROUP BY TRUNC(CAST(order_date AS DATE), 'MONTH'), region "
        'ORDER BY "SUM(sales)" DESC'
    )
    formatted = SQLStatement(sql, engine="oracle").format()

    # pretty-formatting puts each `GROUP BY` item on its own line
    group_by_clause = formatted.split("GROUP BY")[1].split("ORDER BY")[0]
    group_by_items = [
        line.strip().rstrip(",") for line in group_by_clause.strip().splitlines()
    ]
    assert group_by_items == [
        "TRUNC(CAST(order_date AS DATE), 'MONTH')",
        "region",
    ]
    # no item should have been replaced by a positional reference
    assert not any(item.isdigit() for item in group_by_items)


def test_format_oracle_group_by_keeps_explicit_expressions_subquery() -> None:
    """
    Test that formatting an Oracle chart query doesn't rewrite ``GROUP BY``
    to ordinals when the aggregated column comes from a virtual dataset
    subquery.

    This mirrors the query shape SQLAlchemy generates for a bar chart with a
    dimension and a ``COUNT(*)`` metric on a virtual dataset, which is the
    reproduction reported in
    https://github.com/apache/superset/issues/28327 (``ORA-00979: not a
    GROUP BY expression``). Fixed by the same sqlglot upgrade that resolved
    https://github.com/apache/superset/issues/35414.
    """
    sql = (
        "SELECT bar AS bar, COUNT(*) AS count "
        "FROM (SELECT 'foo' AS bar FROM dual) AS virtual_table "
        "GROUP BY bar"
    )
    formatted = SQLStatement(sql, engine="oracle").format()

    group_by_clause = formatted.split("GROUP BY")[1]
    group_by_items = [
        line.strip().rstrip(",") for line in group_by_clause.strip().splitlines()
    ]
    assert group_by_items == ["bar"]
    # no item should have been replaced by a positional reference
    assert not any(item.isdigit() for item in group_by_items)


def test_format_hana_preserves_quoted_identifier_casing() -> None:
    """
    Regression test for https://github.com/apache/superset/issues/39328.

    HANA is mapped to the Postgres sqlglot dialect (there's no dedicated HANA
    dialect upstream). HANA calculation-view invocations address the view as
    a quoted, case-sensitive identifier followed by a PLACEHOLDER parameter
    list, e.g. ``"zbw.10_001/INVENTORY"('PLACEHOLDER' = (...))`` -- sqlglot's
    parser treats that shape as a function call, so Postgres's inherited
    function-name normalization (``NORMALIZE_FUNCTIONS = "upper"``) re-cased
    the quoted identifier to ``"ZBW.10_001/INVENTORY"``. HANA resolves
    calculation-view names case-sensitively, so the re-cased identifier no
    longer exists and SQL Lab fails with ``invalid table name`` even though
    the user's original query was valid.
    """
    sql = (
        'SELECT * FROM _sys_bic."zbw.10_001/INVENTORY"\n'
        "(\n"
        "  'PLACEHOLDER' = ('$$IP_DATE_TO$$', ''),\n"
        "  'PLACEHOLDER' = ('$$IP_DATE_FROM$$', '')\n"
        ")"
    )
    formatted = SQLStatement(sql, engine="hana").format()

    assert '"zbw.10_001/INVENTORY"' in formatted
    assert "$$IP_DATE_TO$$" in formatted
    assert "$$IP_DATE_FROM$$" in formatted


def test_format_hana_custom_function_call_untouched() -> None:
    """
    The HANA dialect disables function-name normalization entirely (see
    ``test_format_hana_preserves_quoted_identifier_casing``), which only
    affects functions sqlglot doesn't recognize (parsed as
    ``exp.Anonymous`` -- built-ins like ``COUNT`` have their own dedicated
    AST node and always generate with a fixed canonical casing regardless).
    An unrecognized, mixed-case function call must round-trip with its
    original casing intact rather than being forced to uppercase.
    """
    formatted = SQLStatement("SELECT MyCustomFunc(col) FROM t", engine="hana").format()

    assert "MyCustomFunc(col)" in formatted


def test_split_no_dialect() -> None:
    """
    Test the statement split when the engine has no corresponding dialect.
    """
    sql = "SELECT col FROM t WHERE col NOT IN (1, 2); SELECT * FROM t; SELECT foo"
    statements = SQLScript(sql, "dremio").statements
    assert len(statements) == 3
    assert statements[0].format() == "SELECT\n  col\nFROM t\nWHERE\n  NOT col IN (1, 2)"
    assert statements[1].format() == "SELECT\n  *\nFROM t"
    assert statements[2].format() == "SELECT\n  foo"


def test_extract_tables_show_columns_from() -> None:
    """
    Test `SHOW COLUMNS FROM`.
    """
    assert extract_tables_from_sql("SHOW COLUMNS FROM t1") == {Table("t1")}


def test_extract_tables_where_subquery() -> None:
    """
    Test that tables in a `WHERE` subquery are parsed correctly.
    """
    assert extract_tables_from_sql(
        """
SELECT name
FROM t1
WHERE regionkey = (SELECT max(regionkey) FROM t2)
"""
    ) == {Table("t1"), Table("t2")}

    assert extract_tables_from_sql(
        """
SELECT name
FROM t1
WHERE regionkey IN (SELECT regionkey FROM t2)
"""
    ) == {Table("t1"), Table("t2")}

    assert extract_tables_from_sql(
        """
SELECT name
FROM t1
WHERE EXISTS (SELECT 1 FROM t2 WHERE t1.regionkey = t2.regionkey);
"""
    ) == {Table("t1"), Table("t2")}


def test_extract_tables_describe() -> None:
    """
    Test `DESCRIBE`.
    """
    assert extract_tables_from_sql("DESCRIBE t1") == {Table("t1")}


def test_extract_tables_show_partitions() -> None:
    """
    Test `SHOW PARTITIONS`.
    """
    assert extract_tables_from_sql(
        """
SHOW PARTITIONS FROM orders
WHERE ds >= '2013-01-01' ORDER BY ds DESC
"""
    ) == {Table("orders")}


def test_extract_tables_join() -> None:
    """
    Test joins.
    """
    assert extract_tables_from_sql(
        "SELECT t1.*, t2.* FROM t1 JOIN t2 ON t1.a = t2.a;"
    ) == {
        Table("t1"),
        Table("t2"),
    }

    assert extract_tables_from_sql(
        """
SELECT a.date, b.name
FROM left_table a
JOIN (
    SELECT
        CAST((b.year) as VARCHAR) date,
        name
    FROM right_table
) b
ON a.date = b.date
"""
    ) == {Table("left_table"), Table("right_table")}

    assert extract_tables_from_sql(
        """
SELECT a.date, b.name
FROM left_table a
LEFT INNER JOIN (
    SELECT
        CAST((b.year) as VARCHAR) date,
        name
    FROM right_table
) b
ON a.date = b.date
"""
    ) == {Table("left_table"), Table("right_table")}

    assert extract_tables_from_sql(
        """
SELECT a.date, b.name
FROM left_table a
RIGHT OUTER JOIN (
    SELECT
        CAST((b.year) as VARCHAR) date,
        name
    FROM right_table
) b
ON a.date = b.date
"""
    ) == {Table("left_table"), Table("right_table")}

    assert extract_tables_from_sql(
        """
SELECT a.date, b.name
FROM left_table a
FULL OUTER JOIN (
    SELECT
        CAST((b.year) as VARCHAR) date,
        name
        FROM right_table
) b
ON a.date = b.date
"""
    ) == {Table("left_table"), Table("right_table")}


def test_extract_tables_semi_join() -> None:
    """
    Test `LEFT SEMI JOIN`.
    """
    assert extract_tables_from_sql(
        """
SELECT a.date, b.name
FROM left_table a
LEFT SEMI JOIN (
    SELECT
        CAST((b.year) as VARCHAR) date,
        name
    FROM right_table
) b
ON a.data = b.date
"""
    ) == {Table("left_table"), Table("right_table")}


def test_extract_tables_combinations() -> None:
    """
    Test a complex case with nested queries.
    """
    assert extract_tables_from_sql(
        """
SELECT * FROM t1
WHERE s11 > ANY (
    SELECT * FROM t1 UNION ALL SELECT * FROM (
        SELECT t6.*, t3.* FROM t6 JOIN t3 ON t6.a = t3.a
    ) tmp_join
    WHERE NOT EXISTS (
        SELECT * FROM t3
        WHERE ROW(5*t3.s1,77)=(
            SELECT 50,11*s1 FROM t4
        )
    )
)
"""
    ) == {Table("t1"), Table("t3"), Table("t4"), Table("t6")}

    assert extract_tables_from_sql(
        """
SELECT * FROM (
    SELECT * FROM (
        SELECT * FROM (
            SELECT * FROM EmployeeS
        ) AS S1
    ) AS S2
) AS S3
"""
    ) == {Table("EmployeeS")}


def test_extract_tables_with() -> None:
    """
    Test `WITH`.
    """
    assert extract_tables_from_sql(
        """
WITH
    x AS (SELECT a FROM t1),
    y AS (SELECT a AS b FROM t2),
    z AS (SELECT b AS c FROM t3)
SELECT c FROM z
"""
    ) == {Table("t1"), Table("t2"), Table("t3")}

    assert extract_tables_from_sql(
        """
WITH
    x AS (SELECT a FROM t1),
    y AS (SELECT a AS b FROM x),
    z AS (SELECT b AS c FROM y)
SELECT c FROM z
"""
    ) == {Table("t1")}


def test_extract_tables_reusing_aliases() -> None:
    """Test that the parser follows aliases.

    A non-recursive ``WITH`` item sees only items declared before it, so a forward
    reference resolves to the table of that name -- a real read that must be extracted.
    """
    # `q1` first: the `q2` in its body, and `q2`'s `src`, are both tables.
    assert extract_tables_from_sql(
        """
with q1 as ( select key from q2 where key = '5'),
q2 as ( select key from src where key = '5')
select * from (select key from q1) a
"""
    ) == {Table("q2"), Table("src")}

    # `src` first: its `q2` is a table; `q2`'s `src` and the outer `src` are the CTE.
    assert extract_tables_from_sql(
        """
with src as ( select key from q2 where key = '5'),
q2 as ( select key from src where key = '5')
select * from (select key from src) a
"""
    ) == {Table("q2")}


def test_extract_tables_cte_name_shared_with_table() -> None:
    """Test that a CTE's name does not hide reads of the table it is named after.

    Only a reference resolving to the CTE may be excluded; dropping any other costs it
    both its row filter and its access check.
    """
    # A qualified reference -- in the CTE body or elsewhere -- is the table.
    assert extract_tables_from_sql(
        "WITH orders AS (SELECT * FROM public.orders) SELECT * FROM orders"
    ) == {Table("orders", "public")}
    assert extract_tables_from_sql(
        "WITH orders AS (SELECT 1 AS d) "
        "SELECT * FROM (SELECT * FROM public.orders) AS z"
    ) == {Table("orders", "public")}

    # A non-recursive CTE cannot see itself, so its own name in its body is the table.
    assert extract_tables_from_sql(
        "WITH orders AS (SELECT * FROM orders) SELECT * FROM orders"
    ) == {Table("orders")}

    # A catalog disqualifies like a schema; `cat..orders` is checked only when pivoted.
    assert extract_tables_from_sql(
        "WITH orders AS (SELECT 1 AS amt, 'a' AS mth) "
        "SELECT * FROM cat..orders PIVOT(SUM(amt) FOR mth IN ('a'))",
        engine="snowflake",
    ) == {Table("orders", None, "CAT")}


def test_extract_tables_cte_reference_not_table() -> None:
    """Test the counterpart: a reference that resolves to a CTE is not a table.

    A recursive item's reference to itself is the shape a bare-name compare gets wrong.
    """
    assert (
        extract_tables_from_sql(
            "WITH RECURSIVE t AS ("
            "SELECT 1 AS n UNION ALL SELECT n + 1 FROM t WHERE n < 5"
            ") SELECT * FROM t"
        )
        == set()
    )


def test_extract_tables_pivoted_cte_reference_is_not_a_table() -> None:
    """Test that pivoting a CTE reference does not make it a table read.

    Pivoting yields a new relation, so sqlglot keeps the reference as an ``exp.Table``
    -- the one shape where a CTE reference reaches ``is_cte()`` unqualified.
    """
    assert extract_tables_from_sql(
        "WITH c AS (SELECT a, b FROM other_table) "
        "SELECT * FROM c PIVOT(SUM(b) FOR a IN ('p'))",
        engine="snowflake",
    ) == {Table("other_table")}
    # Also when the pivot sits inside a derived table.
    assert extract_tables_from_sql(
        "WITH c AS (SELECT a, b FROM other_table) "
        "SELECT * FROM (SELECT * FROM c PIVOT(SUM(b) FOR a IN ('p'))) AS z",
        engine="snowflake",
    ) == {Table("other_table")}


def test_extract_tables_aliased_cte_does_not_hide_table() -> None:
    """Test that aliasing a CTE reference does not erase a table of the same name.

    ``Scope.sources`` is keyed by ``alias_or_name`` and would file the table under the
    CTE's alias; ``cte_sources`` is keyed by CTE name only.
    """
    assert extract_tables_from_sql(
        "WITH c AS (SELECT 1 AS n) SELECT s2.* FROM c AS other_table, other_table AS s2"
    ) == {Table("other_table")}
    assert extract_tables_from_sql(
        "WITH c AS (SELECT 1 AS n) "
        "SELECT s2.* FROM c AS other_table LEFT JOIN other_table AS s2 ON TRUE"
    ) == {Table("other_table")}


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        # PostgreSQL folds both unquoted names, so `sales` reads the CTE
        ("WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales", "postgresql", set()),
        ("WITH sales AS (SELECT 1 AS n) SELECT * FROM SALES", "postgresql", set()),
        ('WITH "sales" AS (SELECT 1 AS n) SELECT * FROM Sales', "postgresql", set()),
        ("WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales", "snowflake", set()),
        ('WITH "SALES" AS (SELECT 1 AS n) SELECT * FROM sales', "snowflake", set()),
        ("WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales", "oracle", set()),
        (
            "WITH RECURSIVE T(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t) "
            "SELECT * FROM t",
            "postgresql",
            set(),
        ),
        (
            "SELECT * FROM (WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales) AS x",
            "postgresql",
            set(),
        ),
        # a quoted name keeps its case, so the folded reference reads the table
        (
            'WITH "Sales" AS (SELECT 1 AS n) SELECT * FROM sales',
            "postgresql",
            {Table("sales")},
        ),
        (
            'WITH "Sales" AS (SELECT 1 AS n) SELECT * FROM Sales',
            "postgresql",
            {Table("Sales")},
        ),
        (
            'WITH sales AS (SELECT 1 AS n) SELECT * FROM "Sales"',
            "postgresql",
            {Table("Sales")},
        ),
        (
            'WITH "Sales" AS (SELECT 1 AS n) SELECT * FROM sales',
            "snowflake",
            {Table("sales")},
        ),
        # a CTE body reads the table its CTE shadows
        (
            "WITH sales AS (SELECT * FROM sales) SELECT * FROM sales",
            "postgresql",
            {Table("sales")},
        ),
        # dialects whose case rules aren't fixed keep the exact match
        (
            "WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales",
            "mysql",
            {Table("sales")},
        ),
        (
            "WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales",
            "mssql",
            {Table("sales")},
        ),
        (
            "WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales",
            "bigquery",
            {Table("sales")},
        ),
        ("WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales", "base", {Table("sales")}),
    ],
)
def test_extract_tables_cte_name_folding(
    sql: str, engine: str, expected: set[Table]
) -> None:
    """
    Test that a CTE reference matches its CTE by the name the engine resolves.

    On an engine that folds unquoted identifiers, a reference differing from its
    CTE's name only in case reads the CTE, and one matching a quoted CTE name only
    as written reads a table.
    """
    assert extract_tables_from_sql(sql, engine) == expected
    assert {
        table
        for statement in SQLScript(sql, engine).statements
        for table in statement.tables
    } == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        # under RECURSIVE, `sales` is the CTE declared after `a`
        (
            "WITH RECURSIVE a AS (SELECT n FROM sales), sales AS (SELECT 1 AS n) "
            "SELECT * FROM a",
            "postgresql",
            set(),
        ),
        (
            "WITH RECURSIVE a AS (SELECT n FROM Sales), sales AS (SELECT 1 AS n) "
            "SELECT * FROM a",
            "postgresql",
            set(),
        ),
        # also from a nested CTE body inside the recursive clause
        (
            "WITH RECURSIVE x AS (WITH y AS (SELECT * FROM sales) SELECT * FROM y), "
            "sales AS (SELECT 1 AS n) SELECT * FROM x",
            "postgresql",
            set(),
        ),
        # without RECURSIVE a CTE only sees the ones before it
        (
            "WITH a AS (SELECT n FROM sales), sales AS (SELECT 1 AS n) SELECT * FROM a",
            "postgresql",
            {Table("sales")},
        ),
        # engines not known to resolve forward references keep reporting the table
        (
            "WITH RECURSIVE a AS (SELECT n FROM sales), sales AS (SELECT 1 AS n) "
            "SELECT * FROM a",
            "cockroachdb",
            {Table("sales")},
        ),
        (
            "WITH RECURSIVE a AS (SELECT n FROM sales), sales AS (SELECT 1 AS n) "
            "SELECT * FROM a",
            "mysql",
            {Table("sales")},
        ),
    ],
)
def test_extract_tables_recursive_cte_forward_reference(
    sql: str, engine: str, expected: set[Table]
) -> None:
    """
    Test that a ``WITH RECURSIVE`` CTE body can read a CTE defined after it.
    """
    assert {
        table
        for statement in SQLScript(sql, engine).statements
        for table in statement.tables
    } == expected


def test_extract_tables_forward_reference_needs_engine() -> None:
    """
    Test that the module-level extractor resolves forward references on request.
    """
    sql = (
        "WITH RECURSIVE q1 AS (SELECT key FROM q2), q2 AS (SELECT 1 AS key) "
        "SELECT * FROM q1"
    )
    assert extract_tables_from_sql(sql) == {Table("q2")}
    statement = SQLScript(sql, "postgresql").statements[0]
    assert (
        extract_tables_from_statement(
            statement._parsed, Dialects.POSTGRES, cte_forward_references=True
        )
        == set()
    )


def test_extract_tables_multistatement() -> None:
    """
    Test that the parser works with multiple statements.
    """
    assert extract_tables_from_sql("SELECT * FROM t1; SELECT * FROM t2") == {
        Table("t1"),
        Table("t2"),
    }
    assert extract_tables_from_sql("SELECT * FROM t1; SELECT * FROM t2;") == {
        Table("t1"),
        Table("t2"),
    }
    assert extract_tables_from_sql(
        "ADD JAR file:///hive.jar; SELECT * FROM t1;",
        engine="hive",
    ) == {Table("t1")}


def test_extract_tables_complex() -> None:
    """
    Test a few complex queries.
    """
    assert extract_tables_from_sql(
        """
SELECT sum(m_examples) AS "sum__m_example"
FROM (
    SELECT
        COUNT(DISTINCT id_userid) AS m_examples,
        some_more_info
    FROM my_b_table b
    JOIN my_t_table t ON b.ds=t.ds
    JOIN my_l_table l ON b.uid=l.uid
    WHERE
        b.rid IN (
            SELECT other_col
            FROM inner_table
        )
        AND l.bla IN ('x', 'y')
    GROUP BY 2
    ORDER BY 2 ASC
) AS "meh"
ORDER BY "sum__m_example" DESC
LIMIT 10;
"""
    ) == {
        Table("my_l_table"),
        Table("my_b_table"),
        Table("my_t_table"),
        Table("inner_table"),
    }

    assert extract_tables_from_sql(
        """
SELECT *
FROM table_a AS a, table_b AS b, table_c as c
WHERE a.id = b.id and b.id = c.id
"""
    ) == {Table("table_a"), Table("table_b"), Table("table_c")}

    assert extract_tables_from_sql(
        """
SELECT somecol AS somecol
FROM (
    WITH bla AS (
        SELECT col_a
        FROM a
        WHERE
            1=1
            AND column_of_choice NOT IN (
                SELECT interesting_col
                FROM b
            )
    ),
    rb AS (
        SELECT yet_another_column
        FROM (
            SELECT a
            FROM c
            GROUP BY the_other_col
        ) not_table
        LEFT JOIN bla foo
        ON foo.prop = not_table.bad_col0
        WHERE 1=1
        GROUP BY
            not_table.bad_col1 ,
            not_table.bad_col2 ,
        ORDER BY not_table.bad_col_3 DESC ,
            not_table.bad_col4 ,
            not_table.bad_col5
    )
    SELECT random_col
    FROM d
    WHERE 1=1
    UNION ALL SELECT even_more_cols
    FROM e
    WHERE 1=1
    UNION ALL SELECT lets_go_deeper
    FROM f
    WHERE 1=1
    GROUP BY last_col
    LIMIT 50000
)
"""
    ) == {Table("a"), Table("b"), Table("c"), Table("d"), Table("e"), Table("f")}


def test_extract_tables_mixed_from_clause() -> None:
    """
    Test that the parser handles a `FROM` clause with table and subselect.
    """
    assert extract_tables_from_sql(
        """
SELECT *
FROM table_a AS a, (select * from table_b) AS b, table_c as c
WHERE a.id = b.id and b.id = c.id
"""
    ) == {Table("table_a"), Table("table_b"), Table("table_c")}


def test_extract_tables_nested_select() -> None:
    """
    Test that the parser handles selects inside functions.
    """
    assert extract_tables_from_sql(
        """
select (extractvalue(1,concat(0x7e,(select GROUP_CONCAT(TABLE_NAME)
from INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA like "%bi%"),0x7e)));
""",
        "mysql",
    ) == {Table("COLUMNS", "INFORMATION_SCHEMA")}

    assert extract_tables_from_sql(
        """
select (extractvalue(1,concat(0x7e,(select GROUP_CONCAT(COLUMN_NAME)
from INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_NAME="bi_achievement_daily"),0x7e)));
""",
        "mysql",
    ) == {Table("COLUMNS", "INFORMATION_SCHEMA")}


def test_extract_tables_complex_cte_with_prefix() -> None:
    """
    Test that the parser handles CTEs with prefixes.
    """
    assert extract_tables_from_sql(
        """
WITH CTE__test (SalesPersonID, SalesOrderID, SalesYear)
AS (
    SELECT SalesPersonID, SalesOrderID, YEAR(OrderDate) AS SalesYear
    FROM SalesOrderHeader
    WHERE SalesPersonID IS NOT NULL
)
SELECT SalesPersonID, COUNT(SalesOrderID) AS TotalSales, SalesYear
FROM CTE__test
GROUP BY SalesYear, SalesPersonID
ORDER BY SalesPersonID, SalesYear;
"""
    ) == {Table("SalesOrderHeader")}


def test_extract_tables_qualified_reference_matching_cte_name() -> None:
    """
    Test that a schema/catalog-qualified reference is resolved as a physical
    table even when its final name component matches a CTE defined in scope.

    A CTE name is always a bare identifier, so ``public.orders`` cannot be the
    CTE ``orders`` and must be reported as the physical table it names.
    """
    # schema-qualified reference shadowed by a same-named bare CTE
    assert extract_tables_from_sql(
        "WITH orders AS (SELECT 1) SELECT * FROM public.orders"
    ) == {Table("orders", "public")}

    # the CTE itself still references its own physical source
    assert extract_tables_from_sql(
        "WITH orders AS (SELECT * FROM staging.orders) SELECT * FROM public.orders"
    ) == {Table("orders", "staging"), Table("orders", "public")}

    # catalog-qualified reference shadowed by a same-named bare CTE
    assert extract_tables_from_sql(
        "WITH orders AS (SELECT 1) SELECT * FROM cat.public.orders"
    ) == {Table("orders", "public", "cat")}


def test_extract_tables_bare_cte_still_excluded() -> None:
    """
    Test that a genuine bare CTE reference is still not reported as a table.
    """
    assert extract_tables_from_sql(
        "WITH foo AS (SELECT * FROM target_table) SELECT * FROM foo"
    ) == {Table("target_table")}


def test_extract_tables_unreferenced_cte_does_not_shadow_table() -> None:
    """
    Test that a CTE that is defined but not used by the outer query does not
    change extraction of a physical table sharing its name.
    """
    assert extract_tables_from_sql(
        "WITH orders AS (SELECT 1) SELECT * FROM orders_summary"
    ) == {Table("orders_summary")}


def test_extract_tables_identifier_list_with_keyword_as_alias() -> None:
    """
    Test that aliases that are keywords are parsed correctly.
    """
    assert extract_tables_from_sql(
        """
WITH
    f AS (SELECT * FROM foo),
    match AS (SELECT * FROM f)
SELECT * FROM match
"""
    ) == {Table("foo")}


def test_sqlscript() -> None:
    """
    Test the `SQLScript` class.
    """
    script = SQLScript("SELECT 1; SELECT 2;", "sqlite")

    assert len(script.statements) == 2
    assert script.format() == "SELECT\n  1;\nSELECT\n  2"
    assert script.statements[0].format() == "SELECT\n  1"

    script = SQLScript("SET a=1; SET a=2; SELECT 3;", "sqlite")
    assert script.get_settings() == {"a": "2"}

    query = SQLScript(
        """set querytrace;
Events | take 100""",
        "kustokql",
    )
    assert query.get_settings() == {"querytrace": True}


@pytest.mark.parametrize("engine", ["base", "sqlite", "postgresql", "mysql"])
@pytest.mark.parametrize(
    "comment",
    [
        "--",
        "-- trailing comment",
        "/* trailing comment */",
        "/* trailing comment */ ;; -- c",
        "/* trailing comment */ ; -- c",
        "",
    ],
)
@pytest.mark.parametrize("sql", ["SELECT 1;;", ";;SELECT 1;;;", "SELECT 2;;SELECT 1;;"])
def test_sqlscript_trailing_comments_after_empty_statements(
    engine: str, comment: str, sql: str
) -> None:
    """Ignore empty statements and preserve comments on the last real statement."""
    script = SQLScript(f"{sql}\n{comment}", engine)

    assert len(script.statements) == (2 if "SELECT 2" in sql else 1)
    assert script.statements[-1].format(comments=False) == "SELECT\n  1"
    # Bare "--" guards against crashes; only comments with text check preservation.
    if "trailing comment" in comment:
        formatted = script.statements[-1].format()
        assert "trailing comment" in formatted
        if "-- c" in comment:
            assert formatted.index("trailing comment") < formatted.index("/* c */")
        if len(script.statements) == 2:
            assert "trailing comment" not in script.statements[0].format()


@pytest.mark.parametrize("engine", ["base", "sqlite", "postgresql", "mysql"])
@pytest.mark.parametrize(
    "sql, expected_sql, expected_comments",
    [
        ("SELECT * FROM a;; /* x */ ;; -- c", ["SELECT\n  *\nFROM a"], [["x", "c"]]),
        ("SELECT 1; /* x */ ; -- c", ["SELECT\n  1"], [["x", "c"]]),
        (";; -- only comment", [], []),
        ("-- only", [], []),
        (";;", [], []),
        ("", [], []),
        (
            "SELECT 1;;; /* x */ ;; SELECT 2",
            ["SELECT\n  1", "SELECT\n  2"],
            [["x"], []],
        ),
        (
            ";; /* x */ ; /* y */ ; SELECT 1 /* z */",
            ["SELECT\n  1"],
            [["x", "y", "z"]],
        ),
        (
            "SELECT 1; /* x */ ; /* y */ ; SELECT 2; /* z */ ; -- c",
            ["SELECT\n  1", "SELECT\n  2"],
            [["x", "y"], ["z", "c"]],
        ),
    ],
)
def test_sqlscript_comment_only_segments(
    engine: str,
    sql: str,
    expected_sql: list[str],
    expected_comments: list[list[str]],
) -> None:
    """Keep real statements and preserve each comment's statement and order."""
    statements = SQLScript(sql, engine).statements

    # Some engines/drivers reject comment-only queries (e.g. PostgreSQL/psycopg2).
    # Semicolon nodes are truthy, so split_script's truthiness check retains them.
    assert not any(
        isinstance(statement._parsed, exp.Semicolon) for statement in statements
    )
    assert [
        statement.format(comments=False) for statement in statements
    ] == expected_sql
    for statement, comments in zip(statements, expected_comments, strict=True):
        formatted = statement.format()
        assert re.findall(r"/\*\s*(.*?)\s*\*/", formatted) == comments


@pytest.mark.parametrize("engine", ["base", "unknown-engine"])
def test_sqlscript_comment_only_segments_with_mysql_fallback(engine: str) -> None:
    """Normalize comment-only segments after falling back to the MySQL parser."""
    statements = SQLScript(
        "SELECT * FROM `a`;; /* x */ ; SELECT 2; -- c", engine
    ).statements

    assert [statement.format(comments=False) for statement in statements] == [
        'SELECT\n  *\nFROM "a"',
        "SELECT\n  2",
    ]
    assert re.findall(r"/\*\s*(.*?)\s*\*/", statements[0].format()) == ["x"]
    assert re.findall(r"/\*\s*(.*?)\s*\*/", statements[1].format()) == ["c"]


def test_sqlscript_format_preserves_optimizer_hint_block() -> None:
    """
    Regression for #38189: an inline `--` comment trailing a query with a
    `/*+ SET_VAR(...) */` optimizer hint must not get repositioned inside
    the hint block during `format()` -- that would corrupt the hint syntax
    (StarRocks and other engines using the `/*+ ... */` convention reject
    a nested `/* */` inside it). `format()` is what Superset's execution
    path actually sends to the engine (see `executor.py`/`celery_task.py`).
    """
    sql = """SELECT /*+ SET_VAR(query_timeout = 3000) */ col1, col2
FROM my_table
LIMIT 100

-- increase timeout for large scans"""
    statement = SQLScript(sql, "starrocks").statements[0]
    formatted = statement.format()

    hint = "/*+ SET_VAR(query_timeout = 3000) */"
    assert hint in formatted
    assert "SET_VAR(query_timeout /*" not in formatted
    # the trailing comment must survive, and land outside (after) the hint
    # block rather than being dropped or relocated into it
    hint_end = formatted.index(hint) + len(hint)
    assert "increase timeout for large scans" in formatted[hint_end:]


def test_sqlscript_format_preserves_optimizer_hint_block_with_semicolon() -> None:
    """
    Same as `test_sqlscript_format_preserves_optimizer_hint_block`, but with
    a terminating `;` on the statement -- verifies #38189 fix so that trailing
    `--` comments land after the statement rather than injected into the
    `/*+ SET_VAR(...) */` hint block for StarRocks/MySQL-style engines.
    """
    sql = """SELECT /*+ SET_VAR(query_timeout = 3000) */ col1, col2
FROM my_table
LIMIT 100;

-- increase timeout for large scans"""
    statement = SQLScript(sql, "starrocks").statements[0]
    formatted = statement.format()

    hint = "/*+ SET_VAR(query_timeout = 3000) */"
    assert hint in formatted
    assert "SET_VAR(query_timeout /*" not in formatted
    hint_end = formatted.index(hint) + len(hint)
    assert "increase timeout for large scans" in formatted[hint_end:]


def test_sqlscript_format_preserves_optimizer_hint_with_cte_and_semicolon() -> None:
    """
    Ensure optimizer hints with CTEs and trailing comments survive formatting intact.
    """
    sql = """WITH cte AS (SELECT 1 AS id)
SELECT /*+ SET_VAR(query_timeout = 3000) */ id
FROM cte
WHERE id = 1;

-- trailing explanation comment"""
    statement = SQLScript(sql, "mysql").statements[0]
    formatted = statement.format()

    hint = "/*+ SET_VAR(query_timeout = 3000) */"
    assert hint in formatted
    assert "SET_VAR(query_timeout /*" not in formatted
    hint_end = formatted.index(hint) + len(hint)
    assert "trailing explanation comment" in formatted[hint_end:]


def test_find_last_token_node_branches() -> None:
    """
    Directly test all branches of _find_last_token_node and _get_select_trailing_child.
    """
    # 1. Empty select returns None from _get_select_trailing_child
    # and falls back to node
    empty_select = exp.Select()
    assert _get_select_trailing_child(empty_select) is None
    assert _find_last_token_node(empty_select) is empty_select

    # 2. Select with list clause vs single Expression clause
    select_with_exprs = exp.Select(expressions=[exp.Literal.number(1)])
    assert _get_select_trailing_child(select_with_exprs) == exp.Literal.number(1)

    select_with_where = exp.Select(where=exp.Where(this=exp.Literal.number(2)))
    assert _get_select_trailing_child(select_with_where) == exp.Literal.number(2)

    # 3. Node with hint or comments in args is skipped during child traversal
    col_with_comment = exp.Column(this="foo", comments=["my comment"])
    assert _find_last_token_node(col_with_comment) is not None

    table_with_hint = exp.Table(
        this="bar", hint=exp.Hint(expressions=[exp.var("HINT")])
    )
    assert _find_last_token_node(table_with_hint) is not None

    # 4. Non-select node with list of expressions
    tup = exp.Tuple(expressions=[exp.Literal.number(1), exp.Literal.number(2)])
    assert _find_last_token_node(tup) == exp.Literal.number(2)

    # 5. Leaf node with no children returns itself
    lit = exp.Literal.number(42)
    assert _find_last_token_node(lit) is lit


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        (
            " SELECT foo FROM tbl ; ",
            "postgresql",
            ["SELECT\n  foo\nFROM tbl"],
        ),
        (
            "SELECT foo FROM tbl1; SELECT bar FROM tbl2;",
            "postgresql",
            ["SELECT\n  foo\nFROM tbl1", "SELECT\n  bar\nFROM tbl2"],
        ),
        (
            "let foo = 1; tbl | where bar == foo",
            "kustokql",
            ["let foo = 1", "tbl | where bar == foo"],
        ),
        (
            "SELECT 1; -- extraneous comment",
            "postgresql",
            ["SELECT\n  1 /* extraneous comment */"],
        ),
        (
            "SHOW TABLES FROM s1 like '%order%';",
            "mysql",
            ["SHOW TABLES FROM s1 LIKE '%order%'"],
        ),
        (
            "SELECT 1; SELECT 2; SELECT 3;",
            "unknown-engine",
            [
                "SELECT\n  1",
                "SELECT\n  2",
                "SELECT\n  3",
            ],
        ),
    ],
)
def test_sqlscript_split(sql: str, engine: str, expected: list[str]) -> None:
    """
    Test the `SQLScript` class with a script that has a single statement.
    """
    script = SQLScript(sql, engine)
    assert [statement.format() for statement in script.statements] == expected


def test_sqlstatement() -> None:
    """
    Test the `SQLStatement` class.
    """
    statement = SQLStatement(
        "SELECT * FROM table1 UNION ALL SELECT * FROM table2",
        "sqlite",
    )

    assert (
        statement.format()
        == "SELECT\n  *\nFROM table1\nUNION ALL\nSELECT\n  *\nFROM table2"
    )
    assert str(statement) == statement.format()

    assert statement.tables == {
        Table(table="table1", schema=None, catalog=None),
        Table(table="table2", schema=None, catalog=None),
    }

    assert statement.parse_predicate("a > 1") == exp.GT(
        this=exp.Column(this=exp.Identifier(this="a", quoted=False)),
        expression=exp.Literal(this="1", is_string=False),
    )

    statement = SQLStatement("SET a=1", "sqlite")
    assert statement.get_settings() == {"a": "1"}

    with pytest.raises(
        ValueError,
        match="Either statement or ast must be provided",
    ):
        SQLStatement()


def test_kustokqlstatement() -> None:
    """
    Test the `KustoKQLStatement` class.
    """
    statement = KustoKQLStatement("foo | take 100", "kustokql")

    assert statement.format() == "foo | take 100"
    assert str(statement) == statement.format()

    # doesn't support table extraction
    assert statement.tables == set()

    # optimize is a no-op
    assert statement.optimize().format() == "foo | take 100"

    # predicate parsing is also no-op
    assert statement.parse_predicate("a > 1") == "a > 1"

    with pytest.raises(SupersetParseError, match="Invalid engine: invalid-engine"):
        KustoKQLStatement("foo | take 100", "invalid-engine")

    with pytest.raises(
        SupersetParseError,
        match="KustoKQLStatement should have exactly one statement",
    ):
        KustoKQLStatement("foo | take 1; bar | take 2", "kustokql")


def test_kustokqlstatement_split_script() -> None:
    """
    Test the `KustoKQLStatement` split method.
    """
    statements = KustoKQLStatement.split_script(
        """
let totalPagesPerDay = PageViews
| summarize by Page, Day = startofday(Timestamp)
| summarize count() by Day;
let materializedScope = PageViews
| summarize by Page, Day = startofday(Timestamp);
let cachedResult = materialize(materializedScope);
cachedResult
| project Page, Day1 = Day
| join kind = inner
(
    cachedResult
    | project Page, Day2 = Day
)
on Page
| where Day2 > Day1
| summarize count() by Day1, Day2
| join kind = inner
    totalPagesPerDay
on $left.Day1 == $right.Day
| project Day1, Day2, Percentage = count_*100.0/count_1
        """,
        "kustokql",
    )
    assert len(statements) == 4


def test_kustokqlstatement_with_program() -> None:
    """
    Test the `KustoKQLStatement` split method when the KQL has a program.
    """
    statements = KustoKQLStatement.split_script(
        """
print program = ```
  public class Program {
    public static void Main() {
      System.Console.WriteLine("Hello!");
    }
  }```
        """,
        "kustokql",
    )
    assert len(statements) == 1


def test_kustokqlstatement_with_set() -> None:
    """
    Test the `KustoKQLStatement` split method when the KQL has a set command.
    """
    statements = KustoKQLStatement.split_script(
        """
set querytrace;
Events | take 100
        """,
        "kustokql",
    )
    assert len(statements) == 2
    assert statements[0].format() == "set querytrace"
    assert statements[1].format() == "Events | take 100"


@pytest.mark.parametrize(
    "kql,statements",
    [
        ('print banner=strcat("Hello", ", ", "World!")', 1),
        (r"print 'O\'Malley\'s'", 1),
        (r"print 'O\'Mal;ley\'s'", 1),
        ("print ```foo;\nbar;\nbaz;```\n", 1),
    ],
)
def test_kustokql_statement_split_special(kql: str, statements: int) -> None:
    assert len(KustoKQLStatement.split_script(kql, "kustokql")) == statements


@pytest.mark.parametrize(
    "kql, expected",
    [
        (";Table | take 5", ["Table | take 5"]),
        (";Table | take 5;", ["Table | take 5"]),
        (
            """
let totalPagesPerDay = PageViews
| summarize by Page, Day = startofday(Timestamp)
| summarize count() by Day;
let materializedScope = PageViews
| summarize by Page, Day = startofday(Timestamp);
let cachedResult = materialize(materializedScope);
cachedResult
| project Page, Day1 = Day
| join kind = inner
(
    cachedResult
    | project Page, Day2 = Day
)
on Page
| where Day2 > Day1
| summarize count() by Day1, Day2
| join kind = inner
    totalPagesPerDay
on $left.Day1 == $right.Day
| project Day1, Day2, Percentage = count_*100.0/count_1
            """,
            [
                """
let totalPagesPerDay = PageViews
| summarize by Page, Day = startofday(Timestamp)
| summarize count() by Day""",
                """
let materializedScope = PageViews
| summarize by Page, Day = startofday(Timestamp)""",
                """
let cachedResult = materialize(materializedScope)""",
                """
cachedResult
| project Page, Day1 = Day
| join kind = inner
(
    cachedResult
    | project Page, Day2 = Day
)
on Page
| where Day2 > Day1
| summarize count() by Day1, Day2
| join kind = inner
    totalPagesPerDay
on $left.Day1 == $right.Day
| project Day1, Day2, Percentage = count_*100.0/count_1
            """,
            ],
        ),
        # text preceding a multi-line string literal must be kept
        (
            "print x = ```a;b```",
            ["print x = ```a;b```"],
        ),
        (
            "T | where Name == ```O'Brien``` | take 10; print 2",
            ["T | where Name == ```O'Brien``` | take 10", " print 2"],
        ),
        (
            "print ```a``````b;c```; print 2",
            ["print ```a``````b;c```", " print 2"],
        ),
        (
            "print ``````; print 2",
            ["print ``````", " print 2"],
        ),
    ],
)
def test_split_kql(kql: str, expected: list[str]) -> None:
    """
    Test the `split_kql` function.
    """
    assert split_kql(kql) == expected


@pytest.mark.parametrize(
    ("engine", "sql", "expected"),
    [
        ("sqlite", "SELECT 1", False),
        ("sqlite", "INSERT INTO foo VALUES (1)", True),
        ("sqlite", "UPDATE foo SET bar = 2 WHERE id = 1", True),
        ("sqlite", "DELETE FROM foo WHERE id = 1", True),
        ("sqlite", "CREATE TABLE foo (id INT, bar TEXT)", True),
        ("sqlite", "DROP TABLE foo", True),
        ("sqlite", "EXPLAIN SELECT * FROM foo", False),
        ("sqlite", "PRAGMA table_info(foo)", False),
        ("postgresql", "SELECT 1", False),
        ("postgresql", "INSERT INTO foo (id, bar) VALUES (1, 'test')", True),
        ("postgresql", "UPDATE foo SET bar = 'new' WHERE id = 1", True),
        ("postgresql", "DELETE FROM foo WHERE id = 1", True),
        ("postgresql", "CREATE TABLE foo (id SERIAL PRIMARY KEY, bar TEXT)", True),
        ("postgresql", "DROP TABLE foo", True),
        ("postgresql", "EXPLAIN ANALYZE SELECT * FROM foo", False),
        ("postgresql", "EXPLAIN ANALYZE DELETE FROM foo", True),
        # SHOW reads server configuration; it mutates nothing, so it is NOT
        # classified as mutating (that would be wrong for the commit/limit/
        # "only SELECT" consumers of has_mutation()). Gating disclosure reads
        # belongs in DISALLOWED_SQL_FUNCTIONS, not the mutation check.
        ("postgresql", "SHOW search_path", False),
        # SET search_path parses as exp.Set (a structured node), not
        # exp.Command, so the SET-in-mutating-commands rule does NOT
        # catch it. Pure GUC reads/writes stay non-mutating.
        ("postgresql", "SET search_path TO public", False),
        (
            "postgres",
            """
            with source as (
                select 1 as one
            )
            select * from source
            """,
            False,
        ),
        ("trino", "SELECT 1", False),
        ("trino", "INSERT INTO foo VALUES (1, 'bar')", True),
        ("trino", "UPDATE foo SET bar = 'baz' WHERE id = 1", True),
        ("trino", "DELETE FROM foo WHERE id = 1", True),
        ("trino", "CREATE TABLE foo (id INT, bar VARCHAR)", True),
        ("trino", "DROP TABLE foo", True),
        ("trino", "EXPLAIN SELECT * FROM foo", False),
        ("trino", "SHOW SCHEMAS", False),
        ("trino", "SET SESSION optimization_level = '3'", False),
        ("kustokql", "tbl | limit 100", False),
        ("kustokql", "let foo = 1; tbl | where bar == foo", False),
        ("kustokql", ".show tables", False),
        ("kustokql", "print 1", False),
        ("kustokql", "set querytrace; Events | take 100", False),
        ("kustokql", ".drop table foo", True),
        ("kustokql", ".set-or-append table foo <| bar", True),
        ("base", "SHOW LOCKS test EXTENDED", False),
        ("base", "SET hivevar:desc='Legislators'", False),
        ("base", "UPDATE t1 SET col1 = NULL", True),
        ("base", "EXPLAIN SELECT 1", False),
        ("base", "SELECT 1", False),
        ("base", "WITH bla AS (SELECT 1) SELECT * FROM bla", False),
        ("base", "SHOW CATALOGS", False),
        ("base", "SHOW TABLES", False),
        ("hive", "UPDATE t1 SET col1 = NULL", True),
        ("hive", "INSERT OVERWRITE TABLE tabB SELECT a.Age FROM TableA", True),
        ("hive", "SHOW LOCKS test EXTENDED", False),
        ("hive", "SET hivevar:desc='Legislators'", False),
        ("hive", "EXPLAIN SELECT 1", False),
        ("hive", "SELECT 1", False),
        ("hive", "WITH bla AS (SELECT 1) SELECT * FROM bla", False),
        ("presto", "SET hivevar:desc='Legislators'", False),
        ("presto", "UPDATE t1 SET col1 = NULL", True),
        ("presto", "INSERT OVERWRITE TABLE tabB SELECT a.Age FROM TableA", True),
        ("presto", "SHOW LOCKS test EXTENDED", False),
        ("presto", "EXPLAIN SELECT 1", False),
        ("presto", "SELECT 1", False),
        ("presto", "WITH bla AS (SELECT 1) SELECT * FROM bla", False),
    ],
)
def test_has_mutation(engine: str, sql: str, expected: bool) -> None:
    """
    Test the `has_mutation` method.
    """
    assert SQLScript(sql, engine).has_mutation() == expected


@pytest.mark.parametrize(
    "engine, sql, expected",
    [
        # Plain SELECT parses to a proper AST node.
        ("postgresql", "SELECT * FROM foo", False),
        # CALL parses to ``exp.Command`` on Postgres.
        ("postgresql", "CALL my_proc(1);", True),
        # A script that mixes a parseable statement with an unparseable one
        # is still flagged so strict scoping can refuse the whole script.
        ("postgresql", "SELECT 1; CALL my_proc();", True),
        # Non-sqlglot engines (e.g. Kusto KQL) do not produce a parseable
        # AST and cannot have their tables enumerated, so they must be
        # flagged as unparseable to fail closed under strict scoping.
        ("kustokql", "print 1", True),
    ],
)
def test_has_unparseable_statement(engine: str, sql: str, expected: bool) -> None:
    """
    Test the `has_unparseable_statement` property used by strict scoping to
    refuse statements that sqlglot couldn't fully model.
    """
    assert SQLScript(sql, engine).has_unparseable_statement is expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT last(my_value_column, my_time_column) FROM my_table",
        "SELECT first(my_value_column, my_time_column) FROM my_table",
        "SELECT time_bucket('1 hour', my_time_column) AS bucket FROM my_table",
    ],
)
def test_postgres_parses_timescaledb_hyperfunctions(sql: str) -> None:
    """
    Regression for #32028: TimescaleDB extends Postgres with hyperfunctions
    (``last``, ``first``, ``time_bucket``, etc.) that take more arguments
    than vanilla Postgres equivalents. SQL Lab tolerates them (it routes
    raw SQL straight to the engine), but the dashboard chart path runs the
    SQL through ``SQLScript`` for inspection. A strict per-function arity
    check in sqlglot was rejecting these queries with ``The number of
    provided arguments (2) is greater than the maximum number of supported
    arguments (1)``, which broke dashboards built on TimescaleDB datasets.

    These tests pin that the parse path tolerates Postgres-dialect SQL
    using TimescaleDB hyperfunction signatures. If a future sqlglot
    upgrade reintroduces the strict arity check, this fails immediately.
    """
    SQLScript(sql, "postgresql")  # Must not raise.


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT JSON_VALUE(h, '$.a' RETURNING BIGINT) AS x FROM t",
        "SELECT JSON_VALUE(h, CONCAT('$[''', d, ''']') RETURNING BIGINT) AS x FROM t",
    ],
)
def test_druid_parses_json_value_returning(sql: str) -> None:
    """
    Regression for #36954: Druid's ``JSON_VALUE`` takes a ``RETURNING <type>``
    clause, and a virtual dataset using it failed with "Unable to parse SQL"
    even though Druid itself runs the query. sqlglot parses the clause for the
    Druid dialect since 30.12.0, so this pins it against a future upgrade.
    """
    assert "RETURNING BIGINT" in SQLScript(sql, "druid").format()


@pytest.mark.parametrize(
    "path",
    [
        "'$.a'",
        "CONCAT('$.', d)",
    ],
)
def test_postgres_parses_json_value_returning(path: str) -> None:
    """
    Regression for #36954: the same ``JSON_VALUE ... RETURNING <type>`` clause
    failed for Postgres with "Error parsing near 'returning'". sqlglot parses it
    for the Postgres dialect since 30.23.0 and keeps the JSON path as written, so
    this pins both against a future upgrade.
    """
    sql = f"SELECT JSON_VALUE(h, {path} RETURNING BIGINT) AS x FROM t"  # noqa: S608
    formatted = SQLScript(sql, "postgresql").format()
    assert f"JSON_VALUE(h, {path} RETURNING BIGINT)" in formatted


@pytest.mark.parametrize(
    "operator",
    [
        "MATCH",
        "MATCH_ANY",
        "MATCH_ALL",
        "MATCH_PHRASE",
        "MATCH_PHRASE_PREFIX",
        "MATCH_PHRASE_EDGE",
        "MATCH_REGEXP",
    ],
)
@pytest.mark.parametrize("engine", ["doris", "pydoris"])
def test_doris_parses_full_text_search_operators(operator: str, engine: str) -> None:
    """
    Regression for #36770: Doris full-text search operators failed in SQL Lab
    with "Invalid expression / Unexpected token". sqlglot parses them for the
    Doris dialect since 30.23.0, so this pins them against a future upgrade.
    """
    sql = f"SELECT * FROM t WHERE c {operator} 'word1 word2'"  # noqa: S608
    assert f"c {operator} 'word1 word2'" in SQLScript(sql, engine).format()


@pytest.mark.parametrize("engine", ["doris", "pydoris"])
def test_doris_parses_match_with_analyzer(engine: str) -> None:
    """
    Doris also takes a parenthesized operand and ``USING ANALYZER`` after it.
    """
    sql = "SELECT * FROM t WHERE c NOT MATCH_ANY ('x') USING ANALYZER 'standard'"
    formatted = SQLScript(sql, engine).format()
    assert re.search(
        r"NOT c MATCH_ANY\s*\(\s*'x'\s*\)\s*USING ANALYZER 'standard'",
        formatted,
    )


@pytest.mark.parametrize(
    "engine",
    ["oracle", "postgresql", "trino", "presto", "hive", "base"],
)
def test_with_clause_containing_union_is_not_mutating(engine: str) -> None:
    """
    Regression for #25659: a SELECT with a WITH clause whose CTEs contain
    UNION (or UNION ALL) must not be classified as mutating, on any dialect.

    The original bug surfaced on Oracle, where saving a virtual dataset built
    from such a query failed with "Only `SELECT` statements are allowed". The
    parser was misclassifying the WITH+UNION construct as DML.

    Multiple dialects are exercised because the bug arose from sqlglot's
    per-dialect AST shape — Oracle's representation of the same query may
    differ from Postgres/Trino, and a fix that only touches one dialect
    leaves the others exposed to the same regression.
    """
    sql = """
    WITH set1 AS (SELECT 1 AS n UNION SELECT 2),
         set2 AS (SELECT * FROM set1)
    SELECT * FROM set2
    """
    assert not SQLScript(sql, engine).has_mutation(), (
        f"WITH+UNION misclassified as mutating on {engine!r}; "
        "this would block the query from being saved as a virtual dataset."
    )


def test_with_clause_containing_union_all_is_not_mutating_oracle() -> None:
    """
    Companion to test_with_clause_containing_union_is_not_mutating: the
    original bug report (#25659) used the exact Oracle-flavored shape below
    (``SYSDATE FROM DUAL`` is the Oracle no-op for "now"). Pinning the
    verbatim repro guards against a future dialect-specific regression that
    a generic ``SELECT 1`` test might miss.
    """
    sql = """
    WITH SET1 AS (SELECT SYSDATE FROM DUAL UNION ALL SELECT SYSDATE FROM DUAL),
         SET2 AS (SELECT * FROM SET1)
    SELECT * FROM SET2
    """
    assert not SQLScript(sql, "oracle").has_mutation()


@pytest.mark.parametrize("engine", ["clickhouse", "clickhousedb"])
def test_clickhouse_parametric_aggregate_parses_and_is_read_only(engine: str) -> None:
    """
    Regression for #37285: ClickHouse parametric aggregate functions use a
    double pair of parentheses — ``groupConcat(', ')(part_name)`` — where the
    first list holds the aggregate's parameters and the second its arguments.

    Older sqlglot versions choked on the second parenthesized list, so SQL
    Lab either mangled the query sent to the database or, with DDL/DML
    disallowed, refused to run it because it "could not be parsed to confirm
    it is a read-only query". The sqlglot bump to >=30 fixed the parsing;
    pinning the reporter's verbatim query guards against a future
    dialect-specific regression. Both ClickHouse engine specs are exercised
    since each resolves the sqlglot dialect independently.
    """
    sql = """
    select
      groupConcat(', ')(part_name) as concatenated
    from system.parts
    """
    script = SQLScript(sql, engine)  # Must not raise.
    assert not script.has_mutation(), (
        f"Parametric aggregate misclassified as mutating on {engine!r}; "
        "this would block the query on connections without DDL/DML allowed."
    )


def test_get_settings() -> None:
    """
    Test `get_settings` in some edge cases.
    """
    sql = """
set
-- this is a tricky comment
search_path -- another one
= bar;
SELECT * FROM some_table;
    """
    assert SQLScript(sql, "postgresql").get_settings() == {"search_path": "bar"}


@pytest.mark.parametrize(
    "app",
    [{"SQLGLOT_DIALECTS_EXTENSIONS": {"custom": Dialects.MYSQL}}],
    indirect=True,
)
def test_custom_dialect(app: None) -> None:
    """
    Test that custom dialects are loaded correctly.
    """
    assert SQLGLOT_DIALECTS.get("custom") == Dialects.MYSQL


@pytest.mark.parametrize(
    "engine",
    [
        "awsathena",
        "base",
        "bigquery",
        "clickhouse",
        "clickhousedb",
        "cockroachdb",
        "couchbase",
        "crate",
        "databend",
        "databricks",
        "db2",
        "denodo",
        "dremio",
        "drill",
        "druid",
        "duckdb",
        "dynamodb",
        "elasticsearch",
        "exa",
        "firebird",
        "firebolt",
        "gsheets",
        "hana",
        "hive",
        "ibmi",
        "impala",
        "kustokql",
        "kustosql",
        "kylin",
        "mariadb",
        "motherduck",
        "mssql",
        "mysql",
        "netezza",
        "oceanbase",
        "ocient",
        "odelasticsearch",
        "oracle",
        "pinot",
        "postgresql",
        "presto",
        "pydoris",
        "redshift",
        "risingwave",
        "shillelagh",
        "snowflake",
        "solr",
        "sqlite",
        "starrocks",
        "superset",
        "teradatasql",
        "trino",
        "vertica",
    ],
)
@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT 1", False),
        ("with source as ( select 1 as one ) select * from source", False),
        ("ALTER TABLE foo ADD COLUMN bar INT", True),
        # COMMENT ON parses as a typed exp.Comment node across dialects; it
        # writes to the catalog (pg_description on Postgres) so it is gated.
        ("COMMENT ON TABLE t IS 'note'", True),
    ],
)
def test_is_mutating(sql: str, engine: str, expected: bool) -> None:
    """
    Global tests for `is_mutating`, covering all supported engines.
    """
    assert SQLStatement(sql, engine).is_mutating() == expected


@pytest.mark.parametrize(
    "sql, engine",
    [
        # Opaque `exp.Command` fallbacks must fail closed on every dialect,
        # not only PostgreSQL.
        ("CALL evil_proc()", "mysql"),
        ("LOAD '/tmp/x.so'", "postgres"),
        ("EXEC dbo.evil_proc", "mssql"),
        # The EXPLAIN ANALYZE unwrap must handle the parenthesized
        # option-list, whitespace, alternate-spelling, and leading-comment
        # forms: PostgreSQL executes the inner DML for all of them.
        ("EXPLAIN (ANALYZE) UPDATE t SET x = 1", "postgresql"),
        ("EXPLAIN (ANALYZE, BUFFERS) DELETE FROM t", "postgresql"),
        ("EXPLAIN ANALYZE\nUPDATE t SET x = 1", "postgresql"),
        ("EXPLAIN ANALYSE UPDATE t SET x = 1", "postgresql"),
        ("EXPLAIN /* c */ (ANALYZE) UPDATE t SET x = 1", "postgresql"),
        # A bare COMMIT persists every prior write on the connection even
        # when the execution layer skips its own commit call.
        ("COMMIT", "postgresql"),
        ("COMMIT", "mysql"),
        # Further EXPLAIN ANALYZE edge forms: a leading line comment before
        # the option, a VERBOSE qualifier, an empty option list, and an
        # inner statement that cannot be parsed all fail closed as mutating.
        ("EXPLAIN --c\nANALYZE UPDATE t SET x = 1", "postgresql"),
        ("EXPLAIN ANALYZE VERBOSE UPDATE t SET x = 1", "postgresql"),
        ("EXPLAIN (ANALYZE)", "postgresql"),
        ("EXPLAIN ANALYZE )))", "postgresql"),
        # The flag need not be followed by whitespace.
        ("EXPLAIN ANALYZE(DELETE FROM t)", "postgresql"),
        # SQLite ATTACH/DETACH and MySQL REPLACE INTO / RENAME TABLE /
        # SET PASSWORD FOR fall past node-type matching (opaque command or
        # dialect-specific structured nodes) and must be gated as mutating.
        ("ATTACH DATABASE 'x.db' AS y", "sqlite"),
        ("DETACH DATABASE y", "sqlite"),
        ("REPLACE INTO t VALUES (1)", "mysql"),
        ("RENAME TABLE a TO b", "mysql"),
        ("SET PASSWORD FOR 'u'@'h' = 'p'", "mysql"),
    ],
)
def test_is_mutating_fails_closed_on_gate_blind_spots(sql: str, engine: str) -> None:
    """
    `is_mutating` must fail closed on statements that slip past node-type
    matching: non-PostgreSQL command fallbacks, normalized `EXPLAIN ANALYZE`
    variants, and structured `COMMIT`.
    """
    assert SQLStatement(sql, engine).is_mutating()


@pytest.mark.parametrize(
    "sql, engine",
    [
        # Write forms that fall back to an opaque command on other dialects.
        ("TRUNCATE TABLE t DROP STORAGE", "oracle"),
        ("TRUNCATE TABLE t REUSE STORAGE", "oracle"),
        ("TRUNCATE ALL TABLES FROM db", "clickhouse"),
        ("EXCHANGE TABLES a AND b", "clickhouse"),
        ("ATTACH TABLE t", "clickhouse"),
        ("OPTIMIZE TABLE t FINAL DEDUPLICATE", "clickhouse"),
        ("MSCK REPAIR TABLE t", "hive"),
    ],
)
def test_has_mutation_opaque_command_writes(sql: str, engine: str) -> None:
    """
    A statement sqlglot cannot model is sent to the database as written, so the
    read-only check must not treat it as a read when it carries a write.
    """
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize(
    "engine, sql, node",
    [
        ("oracle", "TRUNCATE TABLE t DROP STORAGE", exp.Command),
        ("clickhouse", "TRUNCATE ALL TABLES FROM db", exp.Command),
        ("clickhouse", "EXCHANGE TABLES a AND b", exp.Command),
        ("clickhouse", "ATTACH TABLE t", exp.Command),
        ("clickhouse", "DETACH TABLE t", exp.Detach),
        ("clickhouse", "OPTIMIZE TABLE t FINAL DEDUPLICATE", exp.Command),
        ("mysql", "OPTIMIZE TABLE t", exp.Command),
        ("snowflake", "UNDROP TABLE t", exp.Undrop),
        ("hive", "MSCK REPAIR TABLE t", exp.Command),
        ("spark", "MSCK REPAIR TABLE t", exp.Command),
        ("mysql", "LOCK TABLES t WRITE", exp.Command),
        ("mysql", "UNLOCK TABLES", exp.Command),
    ],
)
def test_is_mutating_command_heads_per_dialect(
    engine: str, sql: str, node: type[exp.Expression]
) -> None:
    """
    Each example in the comment on the table-level heads of
    ``_MUTATING_COMMAND_NAMES`` parses to the node it names on its dialect and
    is classified as mutating.
    """
    statement = SQLStatement(sql, engine)
    assert type(statement._parsed) is node
    assert statement.is_mutating()


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("clickhouse", "UNDROP TABLE t"),
        ("oracle", "PURGE TABLE t"),
    ],
)
def test_command_heads_without_command_form(engine: str, sql: str) -> None:
    """
    UNDROP on ClickHouse and PURGE on Oracle do not parse in the pinned
    sqlglot, so they raise a parse error rather than reaching the Command
    fallback. If a sqlglot upgrade makes this fail, the statement now parses:
    replace the case with an assertion that it is classified as mutating.
    """
    with pytest.raises(SupersetParseError):
        SQLStatement(sql, engine)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT TOP 10 * FROM t",
        "SET NOCOUNT ON",
        "DECLARE @x INT",
        "WITH c AS (SELECT 1 AS a) SELECT a FROM c",
        "SELECT * FROM t WITH (NOLOCK)",
    ],
)
def test_has_mutation_tsql_reads(sql: str) -> None:
    """T-SQL reads that sqlglot models are still reads."""
    assert not SQLScript(sql, "mssql").has_mutation()


@pytest.mark.parametrize(
    "engine, sql",
    [
        pytest.param(
            "mssql", "SET NOCOUNT ON UPDATE scratch_t SET a = 1", id="tsql_batch_case_1"
        ),
        pytest.param(
            "sybase",
            "SET NOCOUNT ON UPDATE scratch_t SET a = 1",
            id="tsql_batch_case_2",
        ),
        pytest.param(
            "mssql", "SET NOCOUNT ON\nDELETE scratch_t", id="tsql_batch_case_3"
        ),
        pytest.param(
            "sybase",
            "SET ROWCOUNT 0 INSERT scratch_t VALUES (1)",
            id="tsql_batch_case_4",
        ),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON SELECT a INTO scratch_u FROM scratch_t",
            id="tsql_batch_case_5",
        ),
        pytest.param(
            "sybase",
            "SET NOCOUNT ON SELECT a INTO scratch_u FROM scratch_t",
            id="tsql_batch_case_6",
        ),
        pytest.param(
            "mssql", "DECLARE @x INT UPDATE scratch_t SET a = 1", id="tsql_batch_case_7"
        ),
        pytest.param(
            "mssql", "PRINT 'x' UPDATE scratch_t SET a = 1", id="tsql_batch_case_8"
        ),
        pytest.param(
            "mssql", "BEGIN UPDATE scratch_t SET a = 1 END", id="tsql_batch_case_9"
        ),
        pytest.param(
            "mssql",
            "BEGIN TRY DELETE FROM scratch_t END TRY BEGIN CATCH END CATCH",
            id="tsql_batch_case_10",
        ),
        pytest.param(
            "sybase", "IF 1 = 1 UPDATE scratch_t SET a = 1", id="tsql_batch_case_11"
        ),
        pytest.param(
            "sybase",
            "IF 1 = 1 SELECT 1 ELSE DELETE FROM scratch_t",
            id="tsql_batch_case_12",
        ),
        pytest.param(
            "mssql",
            "IF EXISTS (SELECT 1) DELETE FROM scratch_t",
            id="tsql_batch_case_13",
        ),
        pytest.param(
            "sybase",
            "IF EXISTS (SELECT 1) DELETE FROM scratch_t",
            id="tsql_batch_case_14",
        ),
        pytest.param(
            "mssql", "WHILE 1 = 0 DELETE FROM scratch_t", id="tsql_batch_case_15"
        ),
        pytest.param(
            "sybase",
            "SELECT a INTO scratch_u FROM scratch_t",
            id="tsql_batch_case_16",
        ),
        pytest.param("mssql", "CHECKPOINT", id="tsql_batch_case_17"),
        pytest.param("sybase", "CHECKPOINT", id="tsql_batch_case_18"),
        pytest.param("mssql", "RECONFIGURE", id="tsql_batch_case_19"),
        pytest.param("mssql", "SHUTDOWN", id="tsql_batch_case_20"),
        pytest.param("sybase", "SHUTDOWN", id="tsql_batch_case_21"),
        pytest.param("mssql", "DBCC CHECKDB", id="tsql_batch_case_22"),
        pytest.param("mssql", "UPDATE STATISTICS scratch_t", id="tsql_batch_case_23"),
        pytest.param("mssql", "scratch_proc", id="tsql_batch_case_24"),
        pytest.param("sybase", "dbo.scratch_proc", id="tsql_batch_case_25"),
        pytest.param(
            "mssql", "SELECT 1 DELETE FROM scratch_t", id="tsql_batch_case_26"
        ),
        pytest.param(
            "sybase", "SELECT N'x' DELETE FROM scratch_t", id="tsql_batch_case_27"
        ),
        pytest.param("mssql", "SELECT 1 COMMIT", id="tsql_batch_case_28"),
        pytest.param("sybase", "SET PROXY scratch_user", id="tsql_batch_case_29"),
        pytest.param(
            "sybase",
            "SET SESSION AUTHORIZATION 'scratch_user'",
            id="tsql_batch_case_30",
        ),
        pytest.param(
            "mssql",
            "SET SESSION AUTHORIZATION 'scratch_user'",
            id="tsql_batch_case_31",
        ),
        pytest.param("sybase", "SET ROLE scratch_role ON", id="tsql_batch_case_32"),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON DISABLE TRIGGER ALL ON scratch_t",
            id="tsql_batch_case_33",
        ),
        pytest.param(
            "sybase",
            "SET NOCOUNT ON REORG REBUILD scratch_t",
            id="tsql_batch_case_34",
        ),
        pytest.param(
            "sybase",
            "SET CHAINED OFF ONLINE DATABASE scratch_db",
            id="tsql_batch_case_35",
        ),
        pytest.param(
            "mssql",
            "DECLARE @h UNIQUEIDENTIFIER SEND ON CONVERSATION @h",
            id="tsql_batch_case_36",
        ),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON RECEIVE TOP (1) * FROM scratch_q",
            id="tsql_batch_case_37",
        ),
        pytest.param(
            "mssql",
            "DECLARE @ INT SELECT @ DELETE FROM scratch_t",
            id="tsql_batch_sigil_separated_from_name",
        ),
        pytest.param(
            "mssql",
            "SELECT a FROM scratch_t\x01DELETE\x01FROM\x01scratch_u",
            id="tsql_batch_control_character_separators",
        ),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON DELETE\x01FROM scratch_t",
            id="tsql_batch_command_head_control_character_separators",
        ),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON REVERT",
            id="tsql_batch_command_head_followed_by_revert",
        ),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON -- x\nDELETE FROM scratch_t",
            id="tsql_batch_command_head_line_comment_mssql",
        ),
        pytest.param(
            "sybase",
            "SET NOCOUNT ON -- x\nDELETE FROM scratch_t",
            id="tsql_batch_command_head_line_comment_sybase",
        ),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON\r\n-- c\r\nDELETE FROM scratch_t",
            id="tsql_batch_command_head_line_comment_crlf_mssql",
        ),
        pytest.param(
            "sybase",
            "SET NOCOUNT ON\r\n-- c\r\nDELETE FROM scratch_t",
            id="tsql_batch_command_head_line_comment_crlf_sybase",
        ),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON\nSELECT 1 AS enable\nDELETE FROM scratch_t",
            id="tsql_batch_explicit_alias_then_write",
        ),
        pytest.param(
            "mssql",
            "SET NOCOUNT ON\n" + "SELECT 1 AS a\n" * 300 + "DELETE FROM scratch_t",
            id="tsql_batch_long_batch_then_write",
        ),
        # A top-level expression that is not a bare name or alias.
        pytest.param("mssql", "GETDATE()", id="tsql_batch_top_level_expression"),
    ],
)
def test_has_mutation_tsql_batch(engine: str, sql: str) -> None:
    """
    Transact-SQL runs every statement of a batch without a terminator between
    them, so a write that follows another statement, or a bare command or
    procedure name, is classified as mutating.
    """
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("SELECT a FROM scratch_t", id="tsql_batch_read_1"),
        pytest.param("SET NOCOUNT ON", id="tsql_batch_read_2"),
        pytest.param(
            "SET ANSI_NULLS ON SELECT a FROM scratch_t", id="tsql_batch_read_3"
        ),
        pytest.param("OPEN c", id="tsql_batch_read_4"),
        pytest.param("CLOSE c", id="tsql_batch_read_5"),
        pytest.param("DEALLOCATE c", id="tsql_batch_read_6"),
        pytest.param("FETCH NEXT FROM c INTO @v", id="tsql_batch_read_7"),
        pytest.param(
            "SELECT 'UPDATE scratch_t SET a = 1' AS s", id="tsql_batch_read_8"
        ),
        pytest.param("SELECT @x = a FROM scratch_t", id="tsql_batch_read_9"),
        pytest.param("SELECT 1 AS sp_configure", id="tsql_batch_read_10"),
        pytest.param(
            "WITH c AS (SELECT 1 AS a) SELECT a FROM c", id="tsql_batch_read_11"
        ),
        pytest.param("SELECT a FROM scratch_t WITH (NOLOCK)", id="tsql_batch_read_12"),
        pytest.param("SELECT s.update FROM scratch_t AS s", id="tsql_batch_read_13"),
        pytest.param(
            "SELECT inserted_at, deleted FROM scratch_t", id="tsql_batch_read_14"
        ),
        pytest.param(
            "SELECT DATEADD(day, 1, a) FROM scratch_t", id="tsql_batch_read_15"
        ),
        pytest.param(
            "SELECT send, receive, reorg FROM scratch_t", id="tsql_batch_read_16"
        ),
        pytest.param("SET ROWCOUNT 1", id="tsql_batch_read_17"),
        pytest.param(
            "SET NOCOUNT ON\nSELECT 1 AS enable", id="tsql_batch_read_explicit_alias"
        ),
        pytest.param(
            "SET NOCOUNT ON\n" + "SELECT 1 AS a\n" * 300,
            id="tsql_batch_read_long_batch",
        ),
    ],
)
def test_has_mutation_tsql_batch_reads(engine: str, sql: str) -> None:
    """Reads, cursor statements and keywords used as names stay non-mutating."""
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("DECLARE @x INT", id="tsql_batch_read_mssql_1"),
        pytest.param("PRINT 'x'", id="tsql_batch_read_mssql_2"),
        pytest.param("BEGIN SELECT 1 END", id="tsql_batch_read_mssql_3"),
        pytest.param(
            "DECLARE c CURSOR FOR SELECT a FROM scratch_t FOR UPDATE",
            id="tsql_batch_read_mssql_4",
        ),
        pytest.param(
            "SELECT a FROM scratch_t OPTION (MERGE JOIN)",
            id="tsql_batch_read_mssql_5",
        ),
        pytest.param(
            "SELECT 1 AS [update], s.[delete] FROM scratch_t AS s",
            id="tsql_batch_read_mssql_6",
        ),
    ],
)
def test_has_mutation_tsql_batch_reads_mssql(sql: str) -> None:
    """SQL Server-only read forms stay non-mutating."""
    assert not SQLScript(sql, "mssql").has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "DECLARE @s DATE = '2020-01-01', @e DATE = '2020-02-01'\nSELECT 1",
            id="declare_list_then_select",
        ),
        pytest.param("SET DATEFIRST 1\nSELECT 1", id="set_datefirst_then_select"),
        pytest.param("SET STATISTICS TIME ON", id="set_statistics_time"),
        pytest.param(
            "SET NOCOUNT ON\nSELECT 1\nSELECT 2", id="set_then_unterminated_selects"
        ),
        pytest.param("IF @x IS NULL SET @x = 1", id="if_assignment"),
        pytest.param("IF 1=1 BEGIN PRINT 'x' END", id="if_print_block"),
        pytest.param("BEGIN SELECT 1; SELECT 2 END", id="block_split_by_semicolon"),
        pytest.param(
            "IF EXISTS (SELECT 1 FROM t) SELECT 1 ELSE BEGIN SELECT 2 END",
            id="if_else_block",
        ),
        pytest.param(
            "IF 1=1 SELECT CASE WHEN a = 1 THEN 1 ELSE 2 END FROM t ELSE SELECT 3",
            id="if_case_else",
        ),
        pytest.param(
            "SET NOCOUNT ON\nSELECT 1 UNION SELECT 2\nSELECT 3", id="union_then_select"
        ),
    ],
)
def test_has_mutation_tsql_reads_that_work_on_master(engine: str, sql: str) -> None:
    """Read-only batches that master allows stay allowed with Allow DML off."""
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("IF 1=1 SELECT 1 ELSE DELETE FROM t", id="if_else_write"),
        pytest.param("IF 1=1 SELECT 1 DELETE FROM t", id="if_trailing_write"),
        pytest.param(
            "IF 1=1 SELECT 1 ELSE BEGIN SELECT 2 DELETE FROM t END",
            id="if_else_block_write",
        ),
        pytest.param("IF 1=1 p", id="if_procedure_name"),
        pytest.param("IF 1=1 EXEC p", id="if_exec"),
        pytest.param("IF NEXT VALUE FOR s > 1 SELECT 1", id="if_sequence_condition"),
        pytest.param("IF 1=1 SELECT 1 INTO t", id="if_select_into"),
        pytest.param("IF 1=1 BEGIN TRAN ELSE SELECT 1", id="if_begin_tran"),
        pytest.param(
            "IF 1=1 SELECT CASE WHEN a = 1 THEN 1 ELSE 2 END FROM t "
            "ELSE INSERT INTO t VALUES (1)",
            id="if_case_else_write",
        ),
        pytest.param("IF 1=1 SELECT 1 ELSE", id="if_empty_else"),
        pytest.param("BEGIN UPDATE t SET a = 1; SELECT 2 END", id="block_write"),
        pytest.param("BEGIN SELECT 1 UPDATE t SET a = 1", id="open_block_write"),
        pytest.param(
            "SET NOCOUNT ON\nSELECT 1\nINSERT t SELECT 2", id="selects_then_insert"
        ),
        pytest.param("SET NOCOUNT ON\nSELECT 1\nSELECT 2 INTO t", id="select_into"),
        pytest.param(
            "SET NOCOUNT ON\nSELECT 1\nSELECT 2\nCHECKPOINT", id="selects_then_command"
        ),
    ],
)
def test_has_mutation_tsql_split_reads_keep_writes(engine: str, sql: str) -> None:
    """Splitting IF branches, open blocks and unterminated SELECTs keeps writes."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "head",
    [
        pytest.param("IF 1=1 SELECT 1 ELSE " * 20, id="if_else_chain"),
        pytest.param("SET NOCOUNT ON\n" + "SELECT 1 AS a\n" * 300, id="select_run"),
    ],
)
def test_tsql_split_reads_parse_volume_is_linear(
    mocker: MockerFixture, engine: str, head: str
) -> None:
    """IF branches and unterminated SELECTs do not reparse the tail per split."""
    tail = "SELECT " + ", ".join(f"{i} AS col_{i}" for i in range(3000))
    sql = head + tail
    parse = mocker.spy(sqlglot, "parse")

    assert not SQLScript(sql, engine).has_mutation()

    assert sum(len(call.args[0]) for call in parse.call_args_list) <= len(sql) * 3
    assert sum(call.args[0] == tail for call in parse.call_args_list) == 1


def test_tsql_if_keeps_source_text() -> None:
    """A leading IF is classified from its text, not sqlglot's misplaced tree."""
    sql = "IF @x IS NULL SET @x = 1"
    (statement,) = SQLScript(sql, "mssql").statements
    assert isinstance(statement, SQLStatement)
    assert isinstance(statement._parsed, exp.IfBlock)
    assert statement._parsed.meta["tsql_if_source"] == sql
    (statement,) = SQLScript(sql, "sybase").statements
    assert statement.format() == sql


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR ('audit', 16, 1) WITH LOG",
            id="tsql_raiserror_log_after_set",
        ),
        pytest.param(
            "BEGIN\nSET NOCOUNT ON\nRAISERROR ('audit', 16, 1) WITH LOG\nEND",
            id="tsql_raiserror_log_in_block",
        ),
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR (N'a %s', 16, 1, @x) WITH NOWAIT, LOG",
            id="tsql_raiserror_log_in_option_list",
        ),
        pytest.param(
            "SET NOCOUNT ON\nraiserror ('audit', 16, 1) with log",
            id="tsql_raiserror_log_lower_case",
        ),
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR ('a %d', 16, 1, LEN('x')) WITH LOG",
            id="tsql_raiserror_log_nested_parens",
        ),
    ],
)
def test_has_mutation_tsql_raiserror_with_log(sql: str) -> None:
    """`RAISERROR ... WITH LOG` writes the message to the server's error log."""
    assert SQLScript(sql, "mssql").has_mutation()


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR ('audit', 16, 1)",
            id="tsql_raiserror_no_options",
        ),
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR ('audit', 16, 1) WITH NOWAIT",
            id="tsql_raiserror_nowait",
        ),
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR ('WITH LOG', 16, 1)",
            id="tsql_raiserror_log_in_message",
        ),
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR ('audit', 16, 1) WITH NOWAIT\nSELECT 1 AS log",
            id="tsql_raiserror_option_list_ends",
        ),
    ],
)
def test_has_mutation_tsql_raiserror_without_log(sql: str) -> None:
    """A complete literal RAISERROR without LOG only returns a message."""
    assert not SQLScript(sql, "mssql").has_mutation()


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR ('audit', 16, 1) WITH NOWAIT,",
            id="tsql_raiserror_trailing_comma",
        ),
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR 50000 'log'",
            id="tsql_raiserror_without_argument_list",
        ),
        pytest.param(
            "SET NOCOUNT ON\nRAISERROR ('audit', 16, 1",
            id="tsql_raiserror_unclosed_argument_list",
        ),
    ],
)
def test_tsql_unclassified_raiserror(sql: str) -> None:
    """An incomplete message cannot be authorized by the absence of LOG."""
    statement = SQLStatement(sql, "mssql")
    assert not statement._has_tsql_unmodeled_write()
    assert statement.is_mutating()


def test_has_mutation_tsql_call_after_unbalanced_paren() -> None:
    """An unmatched `)` is no `TOP` operand and doesn't hide the `CALL` after it."""
    assert SQLScript("SET NOCOUNT ON SELECT a) CALL p", "mssql").has_mutation()


def test_has_mutation_tsql_set_list_ends_after_comma() -> None:
    """An option list that ends on a comma names no session-mode option."""
    statement = SQLStatement("SET NOCOUNT ON SET NOCOUNT,", "mssql")
    assert not statement._has_tsql_unmodeled_write()
    assert statement.is_mutating()  # Incomplete SET cannot be classified as a read.


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("prefix_count", [1, 30, 300])
@pytest.mark.parametrize(
    "prefix",
    [
        "SET NOCOUNT ON",
        "SET ANSI_NULLS OFF",
        "SET STATISTICS IO ON",
        "SET STATISTICS TIME ON",
    ],
)
@pytest.mark.parametrize("has_tail", [False, True])
@pytest.mark.parametrize(
    "separator", [" ", " -- option\n", " /* outer /* nested */ comment */ "]
)
def test_tsql_set_prefix_chain_parses_tail_once(
    mocker: MockerFixture,
    engine: str,
    prefix_count: int,
    prefix: str,
    has_tail: bool,
    separator: str,
) -> None:
    """Count parses rather than timing a batch whose query dwarfs its prefixes."""
    tail = (
        "SELECT " + ", ".join(f"{i} AS col_{i}" for i in range(3000))
        if has_tail
        else ""
    )
    parse = mocker.spy(sqlglot, "parse")
    sql = (prefix + separator) * prefix_count + tail

    assert not SQLScript(sql, engine).has_mutation()

    assert parse.call_count == (2 if has_tail else 1)
    if has_tail:
        assert parse.call_args_list[-1].args[0] == tail


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("prefix_count", [1, 30, 300])
def test_tsql_nested_prefix_chain_parses_tail_once(
    mocker: MockerFixture, engine: str, prefix_count: int
) -> None:
    """Nested read bodies must not reparse the tail for every SET prefix."""
    tail = "SELECT " + ", ".join(f"{i} AS col_{i}" for i in range(3000))
    body = "SET NOCOUNT ON " * prefix_count + tail
    parse = mocker.spy(sqlglot, "parse")

    assert not SQLScript(f"BEGIN {body} END", engine).has_mutation()

    assert parse.call_count == 2
    assert parse.call_args_list[-1].args[0] == tail


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("depth", [5, 30])
@pytest.mark.parametrize(
    "opening, closing",
    [
        ("BEGIN ", " END"),
        ("SET NOCOUNT ON BEGIN ", " END"),
        ("BEGIN TRY ", " END TRY BEGIN CATCH SELECT 1 END CATCH"),
    ],
)
def test_tsql_nested_read_blocks_parse_volume_is_linear(
    mocker: MockerFixture, engine: str, depth: int, opening: str, closing: str
) -> None:
    """Each nesting level must not parse everything inside it again."""
    tail = "SELECT " + ", ".join(f"{i} AS col_{i}" for i in range(3000))
    sql = opening * depth + tail + closing * depth
    parse = mocker.spy(sqlglot, "parse")

    assert not SQLScript(sql, engine).has_mutation()

    assert sum(len(call.args[0]) for call in parse.call_args_list) <= len(sql) * 2
    assert sum(call.args[0] == tail for call in parse.call_args_list) == 1


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        ("BEGIN BEGIN SELECT 1 END END", False),
        ("BEGIN BEGIN SET NOCOUNT ON END END", False),
        ("BEGIN SET NOCOUNT ON BEGIN UPDATE t SET a = 1 END END", True),
        ("BEGIN BEGIN SELECT 1 INTO t END END", True),
        ("BEGIN BEGIN TRAN SELECT 1 END END", True),
        ("BEGIN BEGIN EXEC p END END", True),
        (
            "BEGIN TRY BEGIN SELECT 1 END END TRY "
            "BEGIN CATCH BEGIN SELECT 2 END END CATCH",
            False,
        ),
        (
            "BEGIN TRY BEGIN SELECT 1 END END TRY "
            "BEGIN CATCH BEGIN DELETE FROM t END END CATCH",
            True,
        ),
        ("BEGIN BEGIN SELECT 1 /* END */ END END", False),
        ("BEGIN BEGIN SELECT 1 -- END\n END", True),
    ],
)
def test_tsql_nested_read_blocks_classify_innermost_body(
    engine: str, sql: str, expected: bool
) -> None:
    """Peeling nested wrappers keeps the classification of the bodies."""
    assert SQLScript(sql, engine).has_mutation() is expected


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "body, read_only",
    [
        pytest.param("", False, id="empty"),
        pytest.param(" \n\t ", False, id="whitespace"),
        pytest.param("/* no statement */", False, id="comment-only"),
        pytest.param("SELECT 'unterminated", False, id="token-error"),
        pytest.param("SELECT 1; SELECT 2", True, id="semicolon-reads"),
        pytest.param("SET NOCOUNT ON; DELETE FROM t", False, id="semicolon-write"),
    ],
)
def test_tsql_read_body_fallback_preserves_validation(
    engine: str, body: str, read_only: bool
) -> None:
    """Unpeelable bodies must reach validation intact, not become empty leaves."""
    statement = SQLStatement("SELECT 1", engine)
    assert statement._tsql_read_body_leaves(body) == [body]

    command = exp.Command(this="BEGIN", expression=f"{body} END")
    assert statement._is_classified_read_only_command(command) is read_only


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "body",
    [
        "IF SELECT 1",
        "IF 1 + SELECT 1",
        "IF 1=1 SELECT 1 END",
        "IF 1=1 SELECT 1 )",
        "IF 1=1 SELECT (1",
        "IF 1=1 SELECT 1 ELSE",
    ],
)
def test_tsql_malformed_if_body_is_not_read_only(engine: str, body: str) -> None:
    """Missing predicates and unbalanced branches must fail closed when peeled."""
    statement = SQLStatement("SELECT 1", engine)
    assert statement._tsql_read_body_leaves(body) is None
    assert not statement._is_tsql_read(body)


def test_tsql_read_leaf_recursion_error_fails_closed(mocker: MockerFixture) -> None:
    """A parser recursion limit must not turn an unclassified body into a read."""
    statement = SQLStatement("SELECT 1", "mssql")
    mocker.patch("superset.sql.parse.SQLScript", side_effect=RecursionError)
    assert not statement._is_tsql_read_leaf("SELECT 1")


def test_sybase_if_inside_procedure_uses_structured_parser() -> None:
    """Only a leading IF is opaque; a procedure body keeps the nested AST."""
    statement = SQLStatement("CREATE PROCEDURE p AS IF 1=1 SELECT 1", "sybase")
    assert isinstance(statement._parsed, exp.Create)
    branch = statement._parsed.find(exp.IfBlock)
    assert branch is not None
    assert branch.find(exp.Select) is not None
    assert statement.is_mutating()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
def test_tsql_long_mixed_prefix_chain_parses_each_segment_once(
    mocker: MockerFixture, engine: str
) -> None:
    """No prefix may cause the remaining prefixes and large query to be parsed."""
    tail = "SELECT " + ", ".join(f"{i} AS col_{i}" for i in range(3000))
    prefix = "SET NOCOUNT ON DECLARE @x INT = 1 SET @x = 2 "
    sql = prefix * 100 + tail
    parse = mocker.spy(sqlglot, "parse")
    assert not SQLScript(sql, engine).has_mutation()
    assert sum(len(call.args[0]) for call in parse.call_args_list) <= len(sql) * 2
    assert sum(call.args[0] == tail for call in parse.call_args_list) == 1


@pytest.mark.parametrize("engine", ["mssql", "sybase", "sybase_sqlany"])
@pytest.mark.parametrize("prefix_count", [30, 300])
@pytest.mark.parametrize("separator", ["\n", "\r\n", "\t", ";\n"])
def test_tsql_set_prefix_chain_parse_volume_is_linear(
    mocker: MockerFixture, engine: str, prefix_count: int, separator: str
) -> None:
    """Line, tab and statement separators must not reparse the tail per prefix."""
    tail = "SELECT " + ", ".join(f"{i} AS col_{i}" for i in range(3000))
    sql = ("SET NOCOUNT ON" + separator) * prefix_count + tail
    parse = mocker.spy(sqlglot, "parse")

    assert not SQLScript(sql, engine).has_mutation()

    assert parse.call_count <= 2
    assert sum(len(call.args[0]) for call in parse.call_args_list) <= len(sql) * 2


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "tail, expected",
    [
        ("SELECT 1", False),
        ("", False),
        ("UPDATE t SET a = 1", True),
        ("SELECT 1 INTO t", True),
        ("SET NOCOUNT,", True),
        ("unknown_command", True),
        ("RAISERROR ('message', 16, 1) WITH NOWAIT", False),
        ("RAISERROR ('message', 16, 1) WITH LOG", True),
    ],
)
def test_tsql_mixed_set_prefix_chain_classifies_tail(
    engine: str, tail: str, expected: bool
) -> None:
    """Stripping session options must preserve complete-tail classification."""
    prefix = "SET NOCOUNT ON\nset ANSI_NULLS off\tSET STATISTICS IO ON SET ROWCOUNT 2 "
    assert SQLScript(prefix * 30 + tail, engine).has_mutation() is expected


def test_tsql_before_top_operand_edges() -> None:
    """No operand ends before the first token or at an unbalanced `)`."""
    tokens = [Token(TokenType.VAR, "CALL"), Token(TokenType.R_PAREN, ")")]
    assert SQLStatement._tsql_before_top_operand(tokens, -1) == -1
    assert SQLStatement._tsql_before_top_operand(tokens, 1) == -1


@pytest.mark.parametrize("engine", ["mysql", "sqlite"])
def test_is_mutating_replace_function_is_read(engine: str) -> None:
    """The REPLACE() string function inside a SELECT is a read; only the
    REPLACE INTO statement form is mutating."""
    assert not SQLStatement(
        "SELECT REPLACE(name, 'a', 'b') FROM t", engine
    ).is_mutating()


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        # Keyword-only commands that parse as a bare column or alias.
        ("SHUTDOWN", "mysql", True),
        ("RESTART", "mysql", True),
        ("FLUSH PRIVILEGES", "mysql", True),
        ("FLUSH TABLES", "mysql", True),
        ("RESET MASTER", "mysql", True),
        ("CHECKPOINT", "postgresql", True),
        ("LISTEN channel", "postgresql", True),
        ("NOTIFY channel", "postgresql", True),
        ("UNLISTEN channel", "postgresql", True),
        ("CLUSTER t", "postgresql", True),
        ("DISCARD ALL", "postgresql", True),
        ("CHECKPOINT", "mssql", True),
        ("SHUTDOWN", "mssql", True),
        ("RECONFIGURE", "mssql", True),
        ("DBCC FREEPROCCACHE", "mssql", True),
        ("PURGE RECYCLEBIN", "oracle", True),
        ("PURGE DBA_RECYCLEBIN", "oracle", True),
        ("UNLOCK INSTANCE", "mysql", True),
        ("CHECKPOINT", "snowflake", True),
        ("CHECKPOINT", "duckdb", True),
        # Commands that already fall back to exp.Command keep their result.
        ("VACUUM t", "postgresql", True),
        ("VACUUM", "sqlite", True),
        # Queries and introspection statements stay non-mutating.
        ("SELECT 1", "mysql", False),
        ("SELECT col FROM t", "postgresql", False),
        ("SELECT col AS alias FROM t", "postgresql", False),
        ("WITH c AS (SELECT 1) SELECT * FROM c", "postgresql", False),
        ("TABLE t", "postgresql", False),
        ("VALUES (1)", "postgresql", False),
        ("SHOW TABLES", "mysql", False),
        ("SHOW search_path", "postgresql", False),
        ("SHOW TABLES", "snowflake", False),
        ("DESCRIBE t", "mysql", False),
        ("DESCRIBE TABLE t", "snowflake", False),
        ("EXPLAIN SELECT 1", "mysql", False),
        ("EXPLAIN SELECT 1", "postgresql", False),
        ("SELECT 1", "mssql", False),
        ("PRAGMA database_list", "duckdb", False),
    ],
)
def test_is_mutating_keyword_only_statements(
    sql: str, engine: str, expected: bool
) -> None:
    """
    A statement whose top-level expression is a bare identifier or alias
    (e.g. ``CHECKPOINT``, ``FLUSH PRIVILEGES``) is a command, not a query, so
    `is_mutating` classifies it as mutating. Queries keep their classification.
    """
    assert SQLStatement(sql, engine).is_mutating() is expected


@pytest.mark.parametrize(
    "sql, engine",
    [
        ("MOVE c", "postgresql"),
        ("CLOSE c", "postgresql"),
        ("DEALLOCATE x", "postgresql"),
        ("HELP 'contents'", "mysql"),
        ("XA RECOVER", "mysql"),
        ("EXISTS t", "clickhouse"),
    ],
)
def test_is_mutating_keyword_only_reads_are_mutating(sql: str, engine: str) -> None:
    """
    These statements only read, but they are keyword-only and get the same
    treatment as other commands. This is intended: keyword-only statements are
    treated as commands and fail closed, so don't "fix" these to non-mutating.
    """
    assert SQLStatement(sql, engine).is_mutating() is True


@pytest.mark.parametrize(
    "engine",
    ["postgresql", "redshift", "cockroachdb", "greenplum", "vertica", "db2"],
)
@pytest.mark.parametrize(
    "sql",
    [
        "LISTEN channel",
        "NOTIFY channel",
        "NOTIFY channel, 'payload'",
        "UNLISTEN channel",
        "UNLISTEN *",
        "DISCARD ALL",
        "DISCARD PLANS",
        "DISCARD TEMP",
        "discard all",
        "DEALLOCATE x",
        "DEALLOCATE ALL",
        "DEALLOCATE PREPARE x",
    ],
)
def test_is_mutating_session_commands_parsed_as_command(engine: str, sql: str) -> None:
    """
    On the Postgres-derived dialects these statements parse to an opaque
    ``exp.Command`` rather than a bare column or alias, so they are classified
    by their leading keyword, in every form and not only the single-word one.
    """
    assert isinstance(SQLStatement(sql, engine)._parsed, exp.Command)
    assert SQLStatement(sql, engine).is_mutating() is True
    assert SQLScript(sql, engine).has_mutation() is True


@pytest.mark.parametrize("engine", ["trino", "presto", "awsathena", "starrocks"])
def test_is_mutating_deallocate_prepare(engine: str) -> None:
    """
    ``DEALLOCATE PREPARE`` drops a prepared statement and is classified the same
    way as the ``PREPARE`` and ``EXECUTE`` that go with it.
    """
    for sql in ("PREPARE x FROM SELECT 1", "EXECUTE x", "DEALLOCATE PREPARE x"):
        assert SQLStatement(sql, engine).is_mutating() is True


@pytest.mark.parametrize("engine", ["postgresql", "redshift", "trino", "starrocks"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT listen, notify, unlisten, discard, deallocate FROM t",
        "SELECT 1 AS discard",
        "SELECT * FROM listen AS notify",
        "WITH listen AS (SELECT 1 AS discard) SELECT discard FROM listen",
    ],
)
def test_is_mutating_session_command_words_as_names_are_reads(
    engine: str, sql: str
) -> None:
    """
    The same words used as column, alias, table or CTE names leave a query a
    read: only a statement that starts with one is a command.
    """
    assert SQLStatement(sql, engine).is_mutating() is False
    assert SQLScript(sql, engine).has_mutation() is False


@pytest.mark.parametrize("engine", ["hive", "spark"])
def test_load_data_target_table_is_extracted(engine: str) -> None:
    """
    `LOAD DATA ... INTO TABLE <t>` (Hive/Spark) writes rows into its target
    table but builds no SELECT scope, so the target table has to be read
    directly off the node for the per-table extraction to see it.
    """
    assert SQLStatement("LOAD DATA INPATH '/tmp/x' INTO TABLE t", engine).tables == {
        Table("t")
    }
    assert SQLStatement(
        "LOAD DATA LOCAL INPATH '/tmp/x' OVERWRITE INTO TABLE db.t", engine
    ).tables == {Table("t", "db")}


@pytest.mark.parametrize("engine", ["hive", "spark"])
def test_load_data_is_mutating(engine: str) -> None:
    """
    `LOAD DATA ... INTO TABLE` is a structured node, not an opaque command, so
    the classifier recognizes it as a table-writing statement directly.
    """
    assert SQLStatement("LOAD DATA INPATH '/tmp/x' INTO TABLE t", engine).is_mutating()


def test_bigquery_export_data_is_mutating() -> None:
    """
    BigQuery `EXPORT DATA ... AS SELECT` writes the query result to external
    storage (for example a Cloud Storage bucket the caller controls), so it
    is a mutating statement even though sqlglot models it as a structured
    node wrapping a SELECT rather than an opaque command. The tables the
    inner query reads are extracted for the data-access check, with CTE
    references resolved to the tables behind them.
    """
    statement = SQLStatement(
        "EXPORT DATA OPTIONS(uri='gs://bucket/*.csv', format='CSV') "
        "AS SELECT * FROM my_dataset.my_table",
        "bigquery",
    )
    assert statement.is_mutating()
    assert statement.tables == {Table("my_table", "my_dataset")}

    cte_statement = SQLStatement(
        "EXPORT DATA OPTIONS(uri='gs://bucket/*.csv') "
        "AS WITH recent AS (SELECT * FROM my_dataset.my_table) "
        "SELECT * FROM recent",
        "bigquery",
    )
    assert cte_statement.is_mutating()
    assert cte_statement.tables == {Table("my_table", "my_dataset")}

    no_query = SQLStatement("EXPORT DATA OPTIONS(uri='gs://bucket/*.csv')", "bigquery")
    assert no_query.is_mutating()
    assert no_query.tables == set()


def test_import_database_pragma_is_mutating() -> None:
    """
    DuckDB `PRAGMA import_database('<dir>')` replays `EXPORT DATABASE` scripts,
    writing tables into the current database, so it is classified as a
    table-writing statement. A read-only pragma keeps its read classification.
    """
    assert SQLStatement("PRAGMA import_database('/tmp/db')", "duckdb").is_mutating()
    assert not SQLStatement("PRAGMA database_list", "duckdb").is_mutating()


def test_copy_database_pragma_is_mutating() -> None:
    """
    DuckDB `PRAGMA copy_database(src, dst)` copies the tables and data of one
    attached database into another, so it is classified as a table-writing
    statement alongside `import_database`.
    """
    assert SQLStatement("PRAGMA copy_database(src_db, dst_db)", "duckdb").is_mutating()


def test_read_only_pragmas_stay_read() -> None:
    """
    The pragma name is what classifies it, not the node type. A bare read-only
    pragma (`database_list`) and an argument-taking read-only pragma
    (`table_info('t')`, which parses to the same `exp.Anonymous` body as the
    write pragmas) both keep their read classification.
    """
    assert not SQLStatement("PRAGMA database_list", "duckdb").is_mutating()
    assert not SQLStatement("PRAGMA table_info('t')", "duckdb").is_mutating()


@pytest.mark.parametrize(
    "engine, sql",
    [
        # SELECT ... INTO below the root (set operation branch or subquery)
        ("postgresql", "SELECT * INTO t FROM foo UNION SELECT * FROM bar"),
        ("postgresql", "(SELECT * INTO t FROM foo)"),
        ("redshift", "SELECT * INTO t FROM foo UNION ALL SELECT * FROM bar"),
        ("redshift", "(SELECT * INTO t FROM foo)"),
        # Spark table cache management
        ("spark", "CACHE TABLE t"),
        ("spark", "CACHE LAZY TABLE t AS SELECT 1"),
        ("spark", "UNCACHE TABLE t"),
        # ClickHouse SYSTEM commands
        ("clickhouse", "SYSTEM STOP MERGES"),
        ("clickhouse", "SYSTEM FLUSH LOGS"),
        # SQLite header-writing pragmas
        ("sqlite", "PRAGMA user_version = 42"),
        ("sqlite", "PRAGMA main.user_version = 42"),
        ("sqlite", "PRAGMA user_version(42)"),
        ("sqlite", "PRAGMA application_id = 1"),
        ("sqlite", "PRAGMA schema_version = 5"),
        ("sqlite", "PRAGMA journal_mode = WAL"),
        # PostgreSQL functions that change server-side state
        ("postgresql", "SELECT pg_create_physical_replication_slot('s')"),
        ("postgresql", "SELECT pg_create_logical_replication_slot('s', 'pgoutput')"),
        ("postgresql", "SELECT pg_copy_physical_replication_slot('a', 'b')"),
        ("postgresql", "SELECT pg_copy_logical_replication_slot('a', 'b')"),
        ("postgresql", "SELECT pg_replication_slot_advance('s', '0/0')"),
        ("postgresql", "SELECT * FROM pg_logical_slot_get_changes('s', NULL, NULL)"),
        (
            "postgresql",
            "SELECT * FROM pg_logical_slot_get_binary_changes('s', NULL, NULL)",
        ),
        ("postgresql", "SELECT pg_sync_replication_slots()"),
        ("postgresql", "SELECT pg_replication_origin_create('o')"),
        ("postgresql", "SELECT pg_replication_origin_drop('o')"),
        ("postgresql", "SELECT pg_replication_origin_advance('o', '0/0')"),
        ("postgresql", "SELECT pg_replication_origin_session_setup('o')"),
        ("postgresql", "SELECT pg_replication_origin_session_reset()"),
        ("postgresql", "SELECT pg_replication_origin_xact_setup('0/0', now())"),
        ("postgresql", "SELECT pg_replication_origin_xact_reset()"),
        ("postgresql", "SELECT pg_promote()"),
        ("postgresql", "SELECT pg_wal_replay_pause()"),
        ("postgresql", "SELECT pg_wal_replay_resume()"),
        ("postgresql", "SELECT pg_backup_start('label')"),
        ("postgresql", "SELECT * FROM pg_backup_stop()"),
        ("postgresql", "SELECT pg_log_standby_snapshot()"),
        ("postgresql", "SELECT pg_log_backend_memory_contexts(1234)"),
        ("postgresql", "SELECT pg_import_system_collations('pg_catalog')"),
        ("postgresql", "SELECT pg_extension_config_dump('t', '')"),
        ("postgresql", "SELECT pg_stat_reset_shared('io')"),
        ("postgresql", "SELECT pg_stat_reset_single_table_counters(1234)"),
        ("postgresql", "SELECT pg_stat_reset_single_function_counters(1234)"),
        ("postgresql", "SELECT pg_stat_reset_slru()"),
        ("postgresql", "SELECT pg_stat_reset_replication_slot('s')"),
        ("postgresql", "SELECT pg_stat_reset_subscription_stats(1234)"),
        ("postgresql", "SELECT pg_stat_statements_reset()"),
    ],
)
def test_is_mutating_state_changing_statements(engine: str, sql: str) -> None:
    """
    Statements that change server or database-file state are classified as
    mutating, including SELECT ... INTO nested below the root, Spark cache
    management, ClickHouse SYSTEM commands, SQLite header pragmas and
    PostgreSQL state-changing functions.
    """
    assert SQLStatement(sql, engine).is_mutating() is True


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("postgresql", "SELECT 1 UNION SELECT 2"),
        ("postgresql", "SELECT * FROM (SELECT 1) AS s"),
        ("mssql", "SELECT * FROM (SELECT 1 AS a) AS s"),
        ("spark", "SELECT * FROM t"),
        ("sqlite", "PRAGMA user_version"),
        ("sqlite", "PRAGMA main.user_version"),
        ("sqlite", "PRAGMA journal_mode"),
        ("sqlite", "PRAGMA table_info(foo)"),
        ("postgresql", "SELECT pg_current_wal_lsn()"),
    ],
)
def test_is_mutating_state_changing_controls_stay_read(engine: str, sql: str) -> None:
    """
    Plain reads, bare read pragmas and read-only functions keep their read
    classification.
    """
    assert SQLStatement(sql, engine).is_mutating() is False


def test_plain_select_stays_read_and_table_correct() -> None:
    """
    A plain `SELECT` keeps its read classification and single-table extraction
    alongside the added statement forms.
    """
    statement = SQLStatement("SELECT * FROM t", "hive")
    assert statement.tables == {Table("t")}
    assert not statement.is_mutating()


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("PUT file:///tmp/data.csv @my_stage", "PUT"),
        ("GET @my_stage file:///tmp/", "GET"),
        # A quoted local path parses to ``exp.Put``/``exp.Get`` rather than
        # the opaque Command fallback, but is the same documented syntax.
        ("PUT 'file:///tmp/data.csv' @my_stage", "PUT"),
        ("GET @my_stage 'file:///tmp/'", "GET"),
        ("REMOVE @my_stage/path", "REMOVE"),
        # ``RM`` is a documented alias of ``REMOVE``.
        ("RM @my_stage/path", "RM"),
        # The head keyword is matched case-insensitively.
        ("put file:///tmp/data.csv @my_stage", "PUT"),
        # Ordinary analytics statements are not file-transfer commands.
        ("SELECT 1", None),
        ("INSERT INTO t VALUES (1)", None),
        # ``LIST``/``LS`` only enumerate staged files (a read), so they are
        # intentionally not treated as file-transfer commands here.
        ("LIST @my_stage", None),
        # A nested body runs for real but is kept as unparsed text, so the
        # head match cannot see it and the raw body is scanned instead.
        ("EXECUTE IMMEDIATE $$ REMOVE @my_stage/path $$", "REMOVE"),
        ("EXECUTE IMMEDIATE 'RM @my_stage/path'", "RM"),
        ("EXECUTE IMMEDIATE $$ PUT file:///tmp/data.csv @my_stage $$", "PUT"),
        ("EXECUTE IMMEDIATE $$ GET @my_stage file:///tmp/ $$", "GET"),
        # The body scan requires a stage/``file://`` reference after the head,
        # so a body that merely names a column after one is not flagged.
        ("EXECUTE IMMEDIATE $$ SELECT remove FROM t $$", None),
        ("EXECUTE IMMEDIATE $$ SELECT put, rm FROM t $$", None),
        # Commented-out code in a body never runs, so it is not a command.
        ("EXECUTE IMMEDIATE $$ -- GET @my_stage file:///tmp/\nSELECT 1 $$", None),
        ("EXECUTE IMMEDIATE $$ /* PUT file:///tmp/a @s */ SELECT 1 $$", None),
        # A `--` inside a literal opens no comment, so the text after it is
        # still scanned.
        ("EXECUTE IMMEDIATE $$ CALL p('a--b'); RM @my_stage/c $$", "RM"),
        # A body runs dynamic SQL out of a literal, so a head inside one is
        # matched: the literal is the statement the server executes.
        ("CALL run('PUT file:///tmp/data.csv @my_stage')", "PUT"),
        # A nested literal carries its own quotes doubled, so the scan has to
        # look past a run of them rather than a single one.
        ("EXECUTE IMMEDIATE 'PUT ''file:///tmp/data.csv'' @my_stage'", "PUT"),
        ("CALL run('PUT ''file:///tmp/data.csv'' @my_stage')", "PUT"),
        ("EXECUTE IMMEDIATE 'GET @my_stage ''file:///tmp/'''", "GET"),
        # A `--` inside a dollar-quoted literal is data, not a comment, so the
        # command after it is still scanned.
        ("EXECUTE IMMEDIATE $$ SELECT $q$--$q$; RM @my_stage/c $$", "RM"),
        # An unterminated block comment runs to the end of the body, so what
        # follows it never executes.
        ("EXECUTE IMMEDIATE $$ /* PUT file:///tmp/a @my_stage $$", None),
        # A dollar-quoted argument that stops short of the end of the body is
        # an ordinary literal, not the code wrapper, so it stays quoted: the
        # `--` inside it opens no comment and the argument after it is scanned.
        ("CALL p($$--$$, 'PUT file:///tmp/a @my_stage')", "PUT"),
        ("CALL p($q$--$q$, 'GET @my_stage file:///tmp/a')", "GET"),
        # An opener with no matching closer delimits nothing, so there is no
        # wrapper to peel: the body is scanned as written and the command
        # after the stray opener is still caught.
        ("EXECUTE IMMEDIATE 'SELECT $q$ ; RM @my_stage/c'", "RM"),
        # The body a literal carries is what the server runs, so a comment
        # wedged inside it is stripped like any other: it cannot be used to
        # split a head from its argument and slip the command past the scan.
        ("EXECUTE IMMEDIATE 'PUT/*x*/file:///tmp/a @my_stage'", "PUT"),
        ("EXECUTE IMMEDIATE 'PUT -- x\nfile:///tmp/a @my_stage'", "PUT"),
        ("CALL p('REMOVE/*x*/@my_stage/b')", "REMOVE"),
        # Stripping inside a literal stops at its closing delimiter, so a `--`
        # in one still cannot comment out the statements that follow it.
        ("EXECUTE IMMEDIATE $$ CALL p('--'); RM @my_stage/c $$", "RM"),
        # A backslash escapes the quote on this dialect, so the literal does
        # not end at the quote it precedes. Reading that quote as the closing
        # one would leave the rest of the body looking like code, letting the
        # `--` blank out the command that follows it.
        ("CALL p('it\\'s -- x', 'PUT file:///tmp/a @my_stage')", "PUT"),
        ('CALL p("it\\"s -- x", \'GET @my_stage file:///tmp/a\')', "GET"),
        # A head that really is commented out inside the body still does not
        # run, so it is still not reported.
        ("EXECUTE IMMEDIATE 'SELECT 1 -- PUT file:///tmp/a @my_stage'", None),
        ("CALL some_procedure()", None),
    ],
)
def test_get_client_file_transfer_command(sql: str, expected: str | None) -> None:
    """
    `get_client_file_transfer_command` returns the command head for Snowflake
    client-side file-transfer statements and ``None`` for anything else.
    """
    assert SQLStatement(sql, "snowflake").get_client_file_transfer_command() == expected


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("PUT file:///tmp/data.csv @my_stage", ["PUT"]),
        ("SELECT 1; GET @my_stage file:///tmp/", ["GET"]),
        ("SELECT 1; PUT 'file:///tmp/data.csv' @my_stage", ["PUT"]),
        # Heads are deduplicated and returned in sorted order, so the error
        # messages built from them read the same on every run. Written here in
        # the reverse of the order the statements appear in.
        ("REMOVE @s/b; PUT file:///a @s", ["PUT", "REMOVE"]),
        ("PUT file:///a @s; PUT file:///b @s", ["PUT"]),
        ("SELECT 1; EXECUTE IMMEDIATE $$ REMOVE @s/b $$", ["REMOVE"]),
        ("SELECT 1", []),
    ],
)
def test_get_client_file_transfer_commands_script(
    sql: str, expected: list[str]
) -> None:
    """
    `SQLScript.get_client_file_transfer_commands` collects every file-transfer
    command head across the statements in a multi-statement script, sorted and
    deduplicated.
    """
    assert SQLScript(sql, "snowflake").get_client_file_transfer_commands() == expected


def test_strip_comments_bounds_literal_nesting() -> None:
    """
    `_strip_comments` stops descending into nested literals past a fixed depth,
    so a body whose nesting a user controls cannot exhaust the stack. Past the
    bound the text is left as found rather than dropped, so it stays visible to
    the gates that scan it.
    """
    statement = SQLStatement("SELECT 1", "postgresql")
    depth = SQLStatement._MAX_LITERAL_NESTING + 1
    # Each `$t<n>$ ... $t<n>$` region is one level of literal nesting.
    nested = "/* c */"
    for level in range(depth):
        nested = f"$t{level}${nested}$t{level}$"

    stripped = statement._strip_comments(nested)

    # The whole structure survives, and the comment below the bound does not.
    assert stripped.startswith(f"$t{depth - 1}$")
    assert "/* c */" in stripped
    # The same comment one level above the bound is stripped.
    assert "/* c */" not in statement._strip_comments("$t0$/* c */$t0$")


def test_split_literal_reports_unterminated_dollar_quote() -> None:
    """
    `_split_literal` reports an empty closing delimiter when a dollar-quoted
    literal never closes, so a caller can tell an unterminated region apart
    from one that closes normally rather than treating the two the same.
    """
    opening, interior, closing = SQLStatement._split_literal("$t$--")

    assert (opening, interior, closing) == ("$t$", "--", "")


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            """
DO $$
BEGIN
  INSERT INTO public.users (name, real_name)
    VALUES ('SQLLab bypass DML', 'SQLLab bypass DML');
END;
$$;
            """,
            True,
        ),
        (
            """
DO $$
BEGIN
    IF (SELECT COUNT(*) FROM orders WHERE status = 'pending') > 100 THEN
        RAISE NOTICE 'High pending order volume detected';
    END IF;
END;
$$;
            """,
            True,
        ),
    ],
)
def test_is_mutating_anonymous_block(sql: str, expected: bool) -> None:
    """
    Test for `is_mutating` with a Postgres anonymous block.

    Since we can't parse the PL/pgSQL inside the block we always assume it is mutating.
    """
    assert SQLStatement(sql, "postgresql").is_mutating() == expected


@pytest.mark.parametrize(
    "sql, expected",
    [
        # PostgreSQL large-object writers: each mutates server state. The bare
        # SELECT wrapper is irrelevant because the function call itself is the
        # side effect.
        ("SELECT lo_from_bytea(0, decode('deadbeef', 'hex'))", True),
        ("SELECT lo_export(12345, '/tmp/payload.bin')", True),
        ("SELECT lo_import('/etc/passwd')", True),
        ("SELECT lo_put(12345, 0, decode('00', 'hex'))", True),
        ("SELECT lo_create(0)", True),
        # lo_creat is the legacy large-object creator (distinct from lo_create).
        ("SELECT lo_creat(-1)", True),
        ("SELECT lowrite(12345, decode('00', 'hex'))", True),
        # lo_truncate/lo_truncate64 shrink an existing large object: a write.
        ("SELECT lo_truncate(12345, 0)", True),
        ("SELECT lo_truncate64(12345, 0)", True),
        # lo_unlink deletes a large object outright.
        ("SELECT lo_unlink(12345)", True),
        # PostgreSQL sequence mutators. setval()/nextval() look like reads but
        # advance sequence state for every subsequent caller.
        ("SELECT setval('public.my_seq', 1000)", True),
        ("SELECT SETVAL('public.my_seq', 1)", True),
        ("SELECT nextval('public.my_seq')", True),
        # currval() only reads the session's last value, so it is not mutating.
        ("SELECT currval('public.my_seq')", False),
        # dblink functions that open remote connections or dispatch async writes.
        ("SELECT dblink_exec('host=h dbname=d', 'DELETE FROM t')", True),
        ("SELECT dblink_connect('myconn', 'host=h dbname=d')", True),
        ("SELECT dblink_connect_u('myconn', 'host=h dbname=d')", True),
        ("SELECT dblink_send_query('myconn', 'DELETE FROM t')", True),
        ("SELECT * FROM dblink('host=h dbname=d', 'SELECT 1') AS t(c int)", True),
        # pg_* state-mutating functions callable via SELECT.
        ("SELECT pg_cancel_backend(1234)", True),
        ("SELECT pg_reload_conf()", True),
        ("SELECT pg_stat_reset()", True),
        ("SELECT pg_switch_wal()", True),
        ("SELECT pg_logical_emit_message(true, 'channel', 'msg')", True),
        ("SELECT pg_create_restore_point('rp1')", True),
        ("SELECT pg_drop_replication_slot('slot1')", True),
        ("SELECT pg_rotate_logfile()", True),
        # pg_terminate_backend ends another session outright (same class as
        # pg_cancel_backend).
        ("SELECT pg_terminate_backend(1234)", True),
        # Advisory-lock functions acquire or release a server-side lock that
        # outlives the statement and every other session can observe, so the
        # call changes shared state despite reading like a boolean probe.
        ("SELECT pg_advisory_lock(1)", True),
        ("SELECT pg_advisory_lock_shared(1)", True),
        ("SELECT pg_advisory_unlock(1)", True),
        ("SELECT pg_advisory_unlock_shared(1)", True),
        ("SELECT pg_advisory_unlock_all()", True),
        ("SELECT pg_advisory_xact_lock(1)", True),
        ("SELECT pg_advisory_xact_lock_shared(1)", True),
        ("SELECT pg_try_advisory_lock(1)", True),
        ("SELECT pg_try_advisory_lock_shared(1)", True),
        ("SELECT pg_try_advisory_xact_lock(1)", True),
        ("SELECT pg_try_advisory_xact_lock_shared(1)", True),
        # pg_notify delivers a notification to every session LISTENing on the
        # channel, so it changes shared state despite reading like a SELECT.
        ("SELECT pg_notify('channel', 'payload')", True),
        # Read-side large-object functions are intentionally NOT classified
        # as mutating here. They are still blocked via the function denylist
        # (see DISALLOWED_SQL_FUNCTIONS) but they do not write state.
        ("SELECT lo_get(12345)", False),
        ("SELECT loread(12345, 1024)", False),
        # Case-insensitive matching: the AST stores the raw casing for
        # anonymous functions, the check uppercases both sides.
        ("SELECT LO_EXPORT(12345, '/tmp/x')", True),
        # `SELECT INTO new_table FROM existing` creates a new relation; treat
        # as mutating even though sqlglot parses it as exp.Select.
        ("SELECT * INTO new_table FROM existing_table", True),
        ("SELECT col INTO TEMP new_table FROM existing_table", True),
        # A built-in function whose first string argument happens to match a
        # mutating name must NOT be flagged. sqlglot parses these into dedicated
        # nodes (e.g. exp.Upper) whose `.name` is the argument text, not the
        # function name, so the walk is restricted to exp.Anonymous to avoid a
        # false positive on this read-only query.
        ("SELECT upper('lo_export')", False),
        ("SELECT length('setval')", False),
        # Plain SELECT must remain non-mutating.
        ("SELECT 1", False),
        ("SELECT * FROM users WHERE id = 1", False),
    ],
)
def test_is_mutating_postgres_function_and_select_into(
    sql: str, expected: bool
) -> None:
    """
    `is_mutating` must catch mutating function calls (PostgreSQL large-object
    writers) and `SELECT ... INTO new_table` even though the wrapping AST
    node is a plain `exp.Select`.
    """
    assert SQLStatement(sql, "postgresql").is_mutating() == expected


@pytest.mark.parametrize(
    "engine, sql",
    [
        # `SELECT ... INTO new_table` is CTAS only in Postgres/Redshift/T-SQL.
        # In Oracle PL/SQL and MySQL the same syntax assigns into a variable
        # and is a read, so it must NOT be classified as mutating.
        ("oracle", "SELECT col INTO v FROM existing_table"),
        ("mysql", "SELECT col INTO @v FROM existing_table"),
    ],
)
def test_is_mutating_select_into_variable_is_read(engine: str, sql: str) -> None:
    """
    `SELECT ... INTO target` is only CTAS (mutating) for dialects where the
    syntax creates a table. On Oracle/MySQL it assigns into a variable and is
    a read, so `is_mutating` must return False there.
    """
    assert SQLStatement(sql, engine).is_mutating() is False


@pytest.mark.parametrize(
    "engine, sql",
    [
        # `SELECT ... INTO new_table` is CTAS on Redshift and T-SQL just as it
        # is on Postgres, so each dialect in _SELECT_INTO_CTAS_DIALECTS must
        # classify the statement as mutating.
        ("redshift", "SELECT * INTO new_table FROM existing_table"),
        ("redshift", "SELECT col INTO new_table FROM existing_table"),
        ("mssql", "SELECT * INTO new_table FROM existing_table"),
        ("mssql", "SELECT col INTO new_table FROM existing_table"),
    ],
)
def test_is_mutating_select_into_ctas_dialects(engine: str, sql: str) -> None:
    """
    `SELECT ... INTO new_table` creates a table on the CTAS dialects beyond
    Postgres (Redshift, T-SQL), so `is_mutating` must return True there.
    """
    assert SQLStatement(sql, engine).is_mutating() is True


@pytest.mark.parametrize(
    "engine, sql",
    [
        # Dialects without native SELECT ... INTO regenerate it as
        # CREATE TABLE ... AS SELECT before it's sent.
        ("mysql", "SELECT a INTO scratch_u FROM scratch_t"),
        ("mysql", "SELECT a INTO scratch_u FROM scratch_t UNION SELECT 1"),
        ("duckdb", "SELECT a INTO scratch_u FROM scratch_t"),
        ("duckdb", "SELECT a INTO TEMP scratch_u FROM scratch_t"),
        ("sqlite", "SELECT a INTO scratch_u FROM scratch_t"),
        ("snowflake", "SELECT a INTO scratch_u FROM scratch_t"),
        ("bigquery", "SELECT a INTO scratch_u FROM scratch_t"),
        ("trino", "SELECT a INTO scratch_u FROM scratch_t"),
        ("clickhouse", "SELECT a INTO scratch_u FROM scratch_t"),
        ("databricks", "SELECT a INTO scratch_u FROM scratch_t"),
        ("sybase", "SELECT a INTO scratch_u FROM scratch_t"),
        ("base", "SELECT a INTO scratch_u FROM scratch_t"),
        ("mysql", "WITH c AS (SELECT 1 AS a) SELECT a INTO scratch_u FROM c"),
        # A typed or anonymous query parameter names a table, not a variable.
        ("clickhouse", "SELECT 1 INTO {dest:Identifier}"),
        ("mysql", "SELECT 1 INTO ?"),
        ("spark", "SELECT 1 INTO ${target}"),
        # Athena has no variable INTO, and every INTO is regenerated as CTAS.
        ("awsathena", "SELECT a INTO scratch_u FROM scratch_t"),
        ("awsathena", "SELECT a INTO @scratch_u FROM scratch_t"),
        ("awsathena", "SELECT a INTO :scratch_u FROM scratch_t"),
        # Native SELECT ... INTO new_table.
        ("vertica", "SELECT a INTO scratch_u FROM scratch_t"),
        # The INTO can sit on one branch of a set operation, or inside
        # parentheses, and still create the table.
        ("postgresql", "SELECT a INTO scratch_u FROM scratch_t UNION SELECT 1"),
        ("postgresql", "SELECT a INTO scratch_u FROM scratch_t EXCEPT SELECT 1"),
        ("postgresql", "SELECT a INTO scratch_u FROM scratch_t INTERSECT SELECT 1"),
        ("postgresql", "(SELECT a INTO scratch_u FROM scratch_t)"),
        ("redshift", "SELECT a INTO scratch_u FROM scratch_t UNION SELECT 1"),
        ("mssql", "SELECT a INTO scratch_u FROM scratch_t UNION SELECT 1"),
        ("mssql", "(SELECT a INTO scratch_u FROM scratch_t)"),
    ],
)
def test_is_mutating_select_into_table_any_dialect(engine: str, sql: str) -> None:
    """
    `SELECT ... INTO <table>` creates the table on every dialect except Oracle,
    either natively or through the CTAS form it's regenerated as.
    """
    assert SQLScript(sql, engine).has_mutation() is True


@pytest.mark.parametrize(
    "engine, sql, expected",
    [
        ("mysql", "SELECT 1 INTO @v", "SELECT\n  1\nINTO @v"),
        (
            "mysql",
            "SELECT a INTO @v FROM scratch_t",
            "SELECT\n  a\nINTO @v\nFROM scratch_t",
        ),
        ("mysql", "SELECT 1, 2 INTO @v, @w", "SELECT\n  1,\n  2\nINTO @v, @w"),
        ("mysql", "SELECT 1 INTO @my.var", "SELECT\n  1\nINTO @my.var"),
        (
            "spark",
            "SELECT 1 INTO ${target}",
            "CREATE TABLE ${target} AS SELECT\n  1",
        ),
        (
            "clickhouse",
            "SELECT 1 INTO {dest:Identifier}",
            "CREATE TABLE {dest: Identifier} AS SELECT\n  1",
        ),
        (
            "mysql",
            "SELECT a INTO scratch_u FROM scratch_t",
            "CREATE TABLE scratch_u AS SELECT\n  a\nFROM scratch_t",
        ),
        (
            "awsathena",
            "SELECT a INTO @scratch_u FROM scratch_t",
            "CREATE TABLE @scratch_u AS SELECT\n  a\nFROM scratch_t",
        ),
    ],
)
def test_format_select_into_variable_kept(engine: str, sql: str, expected: str) -> None:
    """
    `SELECT ... INTO @v` assigns a variable, so it's sent as written rather
    than regenerated as `CREATE TABLE @v AS SELECT ...`.
    """
    assert SQLStatement(sql, engine).format() == expected


def test_is_mutating_select_into_unresolved_dialect(mocker: MockerFixture) -> None:
    """
    When the engine's dialect can't be loaded (a plugin dialect that isn't
    installed), the `INTO` target can't be told apart from a variable, so the
    statement counts as mutating.
    """
    ast = sqlglot.parse_one("SELECT a INTO @v FROM scratch_t", dialect="mysql")
    statement = SQLStatement(ast=ast, engine="yql")
    mocker.patch.object(Dialect, "get_or_raise", side_effect=ValueError("Unknown"))
    assert statement.is_mutating() is True


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("postgresql", "SELECT 1; END"),
        ("postgresql", "BEGIN; SELECT 1; END"),
        ("redshift", "SELECT 1; END"),
        ("sqlite", "END"),
        ("sqlite", "END TRANSACTION"),
        ("sqlite", "SELECT 1; END"),
        ("sqlite", "SELECT 1; END TRANSACTION"),
        ("sqlite", "RELEASE scratch_s"),
        ("sqlite", "RELEASE SAVEPOINT scratch_s"),
        ("duckdb", "SELECT 1; END"),
        ("cockroachdb", "SELECT 1; END"),
        ("risingwave", "SELECT 1; END"),
        ("materialize", "SELECT 1; END"),
        ("vertica", "END"),
        ("vertica", "SELECT 1; END"),
    ],
)
def test_has_mutation_end_statement(engine: str, sql: str) -> None:
    """
    `END` (and SQLite `RELEASE`) commits the open transaction, like `COMMIT`.
    """
    assert SQLScript(sql, engine).has_mutation() is True


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("sqlite", 'SELECT "END"'),
        ("sqlite", 'SELECT 1 AS "END"'),
        ("sqlite", "SELECT CASE WHEN a = 1 THEN 2 END FROM scratch_t"),
        ("postgresql", "SELECT CASE WHEN a = 1 THEN 2 END FROM scratch_t"),
        ("postgresql", "RELEASE SAVEPOINT scratch_s"),
        ("postgresql", "SAVEPOINT scratch_s"),
        ("sqlite", "SAVEPOINT scratch_s"),
        ("mysql", "SELECT 1 INTO @v"),
        ("mysql", "SELECT 1 INTO @my.var"),
        ("mysql", "SELECT 1, 2 INTO @v, @w"),
        ("bigquery", "SELECT 1 INTO @v"),
        ("snowflake", "SELECT a INTO :v FROM scratch_t"),
        ("oracle", "SELECT a INTO :v FROM scratch_t"),
        ("db2", "SELECT COUNT(*) INTO app.row_count FROM scratch_t"),
        ("hana", "SELECT COUNT(*) INTO v FROM scratch_t"),
        # END closes a procedural block outside the PostgreSQL family.
        ("oracle", "SELECT 1 FROM dual; END"),
        ("mysql", "SELECT 1; END"),
    ],
)
def test_has_mutation_end_and_into_reads(engine: str, sql: str) -> None:
    """
    Reads that mention `END` or assign into a variable stay reads.
    """
    assert SQLScript(sql, engine).has_mutation() is False


_TSQL_SESSION_WRITES = [
    # Database context switch.
    "USE master",
    "USE [master]",
    "SET NOCOUNT ON USE master",
    "SET NOCOUNT ON USE [plan]",
    "SET NOCOUNT ON USE hint",
    # Transaction control.
    "BEGIN TRAN",
    "BEGIN TRANSACTION",
    "BEGIN TRAN t1",
    "BEGIN DISTRIBUTED TRANSACTION",
    "ROLLBACK",
    "ROLLBACK TRAN",
    "ROLLBACK TRANSACTION sp1",
    "ROLLBACK WORK",
    "SET NOCOUNT ON BEGIN TRAN",
    "SET NOCOUNT ON ROLLBACK TRAN",
    # Session modes.
    "SET IDENTITY_INSERT t ON",
    "SET IMPLICIT_TRANSACTIONS ON",
    "SET NOEXEC ON",
    "SET CHAINED ON",
    "SET NOCOUNT ON SET IDENTITY_INSERT t ON",
    "SET NOCOUNT ON SET NOCOUNT, IMPLICIT_TRANSACTIONS ON",
    "SET NOCOUNT ON SET NOCOUNT, NOEXEC ON",
    "SET ANSI_DEFAULTS ON",
    # Procedure calls after a command head.
    "SET NOCOUNT ON CALL p()",
    "SET NOCOUNT ON\nCALL p()",
    "SET NOCOUNT ON {call p}",
    "DECLARE @x INT CALL p()",
    "SET NOCOUNT ON SELECT a FROM t WHERE a IN (1) CALL p",
    "SET NOCOUNT ON SELECT TOP (1) a FROM t WHERE a IN (1) CALL p",
    "SET NOCOUNT ON SELECT a FROM t WHERE a > 5 CALL p",
    "SET NOCOUNT ON SELECT a FROM t WHERE a > ALL (SELECT 1) CALL p",
    "SET NOCOUNT ON SELECT 1 UNION ALL SELECT 2 CALL p",
    "SET NOCOUNT ON SELECT a FROM t ORDER BY a OFFSET 5 ROWS CALL p",
    # A literal spelled like a keyword does not make the next word a name.
    "SET NOCOUNT ON PRINT 'as' CALL p",
    "SET NOCOUNT ON PRINT 'select' CALL p",
    # Statements whose leading word is not reserved, at a statement head.
    "SET NOCOUNT ON SEND ON CONVERSATION @h MESSAGE TYPE m",
    "DECLARE @h UNIQUEIDENTIFIER SEND ON CONVERSATION @h",
    "SET NOCOUNT ON RECEIVE TOP (1) * FROM q",
    "SET NOCOUNT ON\nRECEIVE TOP (1) * FROM q",
    "SET NOCOUNT ON SELECT 1 AS a RECEIVE TOP (1) * FROM q",
    "SET NOCOUNT ON SELECT a FROM t RENAME OBJECT t TO u",
    "SET NOCOUNT ON SELECT a FROM t WHERE a IN (1) SEND ON CONVERSATION @h",
    "SET NOCOUNT ON SELECT TOP (1) a FROM t WHERE a IN (1) REORG REBUILD t",
    "SET NOCOUNT ON SELECT 1 UNION ALL SELECT 2 RENAME OBJECT t TO u",
    "SET NOCOUNT ON PRINT 'as' RECEIVE TOP (1) * FROM q",
    "SET NOCOUNT ON PRINT 'select' SEND ON CONVERSATION @h",
    "SET NOCOUNT ON PRINT ',' RENAME OBJECT t TO u",
    "SET NOCOUNT ON SELECT 1 AS a DISABLE TRIGGER ALL ON t",
    # Sequence advance.
    "SELECT NEXT VALUE FOR s",
    "SELECT NEXT VALUE FOR dbo.s AS id",
    "SET NOCOUNT ON SELECT NEXT VALUE FOR s",
    "SET NOCOUNT ON SELECT a, NEXT VALUE FOR s FROM t",
    "SET NOCOUNT ON SELECT TOP (1) NEXT VALUE FOR s",
]

# Forms the sybase engine does not parse at all, so they never reach the check.
_TSQL_SESSION_WRITES_MSSQL_ONLY = {
    "USE [master]",
    "ROLLBACK TRAN",
    "ROLLBACK TRANSACTION sp1",
    "DECLARE @x INT CALL p()",
    "DECLARE @h UNIQUEIDENTIFIER SEND ON CONVERSATION @h",
    "SELECT NEXT VALUE FOR s",
    "SELECT NEXT VALUE FOR dbo.s AS id",
}


@pytest.mark.parametrize(
    "engine, sql",
    [("mssql", sql) for sql in _TSQL_SESSION_WRITES]
    + [
        ("sybase", sql)
        for sql in _TSQL_SESSION_WRITES
        if sql not in _TSQL_SESSION_WRITES_MSSQL_ONLY
    ],
)
def test_has_mutation_tsql_session_statements(engine: str, sql: str) -> None:
    """
    T-SQL statements that switch the database, control transactions, change
    session modes, call procedures or advance a sequence are mutating.
    """
    assert SQLScript(sql, engine).has_mutation() is True


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("mssql", "SELECT a FROM t OPTION (USE PLAN N'<ShowPlanXML/>')"),
        ("mssql", "SET NOCOUNT ON\nSELECT a FROM t OPTION (USE PLAN N'<x/>')"),
        *(
            (engine, sql)
            for engine in ("mssql", "sybase")
            for sql in (
                "GOTO lbl",
                "SELECT 1",
                "SET NOCOUNT ON",
                "SET NOCOUNT ON\nSELECT 1",
                "SET STATISTICS IO ON",
                "SELECT next_value, value FROM t",
                "SELECT [call] FROM t",
                "SET NOCOUNT ON\nSELECT call FROM t",
                "SET NOCOUNT ON\nSELECT 1 AS call",
                "SET NOCOUNT ON\nSELECT call, a FROM t",
                "SET NOCOUNT ON SELECT call c FROM t",
                "SET NOCOUNT ON SELECT * FROM call c",
                "SET NOCOUNT ON SELECT ALL call c FROM t",
                "SET NOCOUNT ON SELECT DISTINCT call c FROM t",
                "SET NOCOUNT ON SELECT TOP (1) call c FROM t",
                "SET NOCOUNT ON SELECT TOP 1 call c FROM t",
                "SET NOCOUNT ON SELECT DISTINCT TOP (1) call c FROM t",
                "SET NOCOUNT ON SELECT ALL TOP (1) call c FROM t",
                "SET NOCOUNT ON SELECT TOP (1) PERCENT call c FROM t",
                "SET NOCOUNT ON SELECT TOP (1) WITH TIES call c FROM t ORDER BY c",
                "SET NOCOUNT ON SELECT TOP (5) PERCENT WITH TIES call c FROM t",
                "SET NOCOUNT ON SELECT TOP ((1 + 1) * 2) call c FROM t",
                "SET NOCOUNT ON SELECT 1 AS send",
                "SET NOCOUNT ON\nSELECT 1 AS receive",
                "SET NOCOUNT ON SELECT rename FROM t",
                "SET NOCOUNT ON SELECT a, receive FROM t",
                "SET NOCOUNT ON SELECT send, receive, rename, reorg FROM t",
                "SET NOCOUNT ON SELECT * FROM send s",
                "SET NOCOUNT ON SELECT a FROM t JOIN receive r ON r.a = t.a",
                "SET NOCOUNT ON SELECT DISTINCT rename FROM t",
                "SET NOCOUNT ON SELECT ALL reorg FROM t",
                "SET NOCOUNT ON SELECT TOP (1) receive FROM t",
                "SET NOCOUNT ON SELECT TOP 1 PERCENT send FROM t",
                "SET NOCOUNT ON SELECT t.send, t.rename FROM t",
                "OPEN cur",
                "CLOSE cur",
                "DEALLOCATE cur",
                "SELECT a FROM t ORDER BY a OFFSET 0 ROWS FETCH NEXT 5 ROWS ONLY",
            )
        ),
    ],
)
def test_has_mutation_tsql_session_statement_reads(engine: str, sql: str) -> None:
    """
    Reads and control flow next to those statements stay non-mutating.
    """
    assert SQLScript(sql, engine).has_mutation() is False


@pytest.mark.parametrize(
    "engine, sql",
    [
        # The mutating-function names are PostgreSQL built-ins. On other engines
        # a same-named read-only function or UDF must NOT be flagged as
        # mutating, otherwise read-only queries get wrongly blocked.
        ("mysql", "SELECT setval(my_col)"),
        ("mysql", "SELECT lo_export(id, path) FROM t"),
        ("base", "SELECT setval(my_col)"),
        ("trino", "SELECT lowrite(x)"),
    ],
)
def test_is_mutating_function_names_scoped_to_postgres(engine: str, sql: str) -> None:
    """
    `_MUTATING_FUNCTION_NAMES` is PostgreSQL-specific, so the function-name walk
    only runs for the Postgres dialect; same-named functions on other engines
    must stay non-mutating.
    """
    assert SQLStatement(sql, engine).is_mutating() is False


@pytest.mark.parametrize(
    "engine, sql",
    [
        # Server-wide and persisted system variables.
        ("mysql", "SET GLOBAL max_connections = 100"),
        ("mysql", "SET PERSIST max_connections = 100"),
        ("mysql", "SET PERSIST_ONLY max_connections = 100"),
        ("mysql", "SET @@GLOBAL.max_connections = 100"),
        ("mysql", "SET @@persist.max_connections = 100"),
        ("mysql", "SET @@PERSIST_ONLY.max_connections = 100"),
        ("mysql", "SET SESSION sql_mode = '', GLOBAL max_connections = 100"),
        ("mysql", "SET GLOBAL TRANSACTION READ ONLY"),
        ("mysql", "SET GLOBAL TRANSACTION ISOLATION LEVEL READ COMMITTED"),
        # Binary logging for the session.
        ("mysql", "SET sql_log_bin = 0"),
        ("mysql", "SET SESSION sql_log_bin = 0"),
        ("mysql", "SET @@sql_log_bin = 0"),
        ("mysql", "SET @@session.sql_log_bin = 0"),
        # Replication control, matching STOP REPLICA / STOP SLAVE.
        ("mysql", "START REPLICA"),
        ("mysql", "START SLAVE"),
        ("mysql", "START REPLICA SQL_THREAD"),
        ("mysql", "START GROUP_REPLICATION"),
        # Table locks and named locks.
        ("mysql", "LOCK TABLES t WRITE"),
        ("mysql", "LOCK TABLES t READ, u WRITE"),
        ("mysql", "UNLOCK TABLES"),
        ("mysql", "SELECT GET_LOCK('x', 0)"),
        ("mysql", "SELECT RELEASE_LOCK('x')"),
        ("mysql", "SELECT RELEASE_ALL_LOCKS()"),
        ("mariadb", "SELECT GET_LOCK('x', 0)"),
        # Query and session control.
        ("snowflake", "SELECT SYSTEM$CANCEL_QUERY('abc')"),
        ("snowflake", "SELECT SYSTEM$ABORT_SESSION(123)"),
        ("snowflake", "SELECT SYSTEM$CANCEL_ALL_QUERIES(123)"),
        ("snowflake", "SELECT system$cancel_query('abc')"),
        ("snowflake", "SELECT SYSTEM$ABORT_TRANSACTION(123)"),
        # Task and pipe control.
        ("snowflake", "SELECT SYSTEM$PIPE_FORCE_RESUME('db.s.p')"),
        ("snowflake", "SELECT SYSTEM$USER_TASK_CANCEL_ONGOING_EXECUTIONS('t')"),
        ("snowflake", "SELECT SYSTEM$TASK_DEPENDENTS_ENABLE('db.s.t')"),
        ("snowflake", "SELECT SYSTEM$CANCEL_TASK_GRAPH(ROOT_NAME => 'db.s.t')"),
        ("snowflake", "SELECT SYSTEM$CANCEL_TASK_GRAPH(GRAPH_NAME => 'g')"),
        (
            "snowflake",
            "SELECT SYSTEM$SNOWPIPE_STREAMING_UPDATE_CHANNEL_OFFSET_TOKEN("
            "'db.s.t', 'c', 'tok')",
        ),
        ("snowflake", "SELECT SYSTEM$PIPE_REBINDING_WITH_NOTIFICATION_CHANNEL('p')"),
        ("snowflake", "SELECT SYSTEM$INGEST_REBIND_PIPE('p')"),
        ("snowflake", "SELECT SYSTEM$CONVERT_PIPES_SQS_TO_SNS('b', 'arn')"),
        # Log, trace and event writes.
        ("snowflake", "SELECT SYSTEM$LOG('info', 'm')"),
        ("snowflake", "SELECT SYSTEM$LOG_TRACE('m')"),
        ("snowflake", "SELECT SYSTEM$LOG_DEBUG('m')"),
        ("snowflake", "SELECT SYSTEM$LOG_INFO('m')"),
        ("snowflake", "SELECT SYSTEM$LOG_WARN('m')"),
        ("snowflake", "SELECT SYSTEM$LOG_ERROR('m')"),
        ("snowflake", "SELECT SYSTEM$LOG_FATAL('m')"),
        ("snowflake", "SELECT SYSTEM$ADD_EVENT('e')"),
        ("snowflake", "SELECT SYSTEM$SET_RETURN_VALUE('v')"),
        ("snowflake", "SELECT SYSTEM$SET_SPAN_ATTRIBUTES(OBJECT_CONSTRUCT('k', 1))"),
        ("snowflake", "SELECT SYSTEM$REPORT_HEALTH_STATUS('OK')"),
        ("snowflake", "SELECT SYSTEM$CREATE_BILLING_EVENT('c', '', 0, 0, 1, '', '')"),
        ("snowflake", "SELECT SYSTEM$CREATE_BILLING_EVENTS('[]')"),
        # Application references.
        ("snowflake", "SELECT SYSTEM$ADD_REFERENCE('r', 'x')"),
        ("snowflake", "SELECT SYSTEM$REMOVE_REFERENCE('r', 'x')"),
        ("snowflake", "SELECT SYSTEM$REMOVE_ALL_REFERENCES('r')"),
        ("snowflake", "SELECT SYSTEM$SET_REFERENCE('r', 'x')"),
        ("snowflake", "SELECT a, system$log_info('m') FROM t"),
        # Sequence advance.
        ("snowflake", "SELECT s.nextval"),
        ("snowflake", "SELECT seq1.NEXTVAL, a FROM t"),
        ("snowflake", "SELECT db.sch.s.nextval"),
        ("snowflake", "INSERT INTO t SELECT s.nextval"),
        ("snowflake", "SELECT * FROM TABLE(GETNEXTVAL(seq1)) s"),
        # A sequence next to a subquery, CTE or table of another name, or one
        # whose columns do not include that name.
        ("snowflake", "SELECT s.nextval FROM (SELECT 1 AS nextval) t"),
        ("snowflake", "WITH t AS (SELECT 1 AS nextval) SELECT s.nextval FROM t"),
        ("snowflake", "WITH t AS (SELECT 1 AS nextval) SELECT t.nextval FROM t AS u"),
        ("snowflake", "SELECT t.nextval FROM (SELECT 1 AS a) t"),
        ("snowflake", "SELECT t.nextval FROM (SELECT 1 AS nextval) t(a)"),
        ("snowflake", "WITH t(a) AS (SELECT 1 AS nextval) SELECT t.nextval FROM t"),
        ("snowflake", 'SELECT t.nextval FROM (SELECT 1 AS "nextval") t'),
        ("snowflake", "SELECT * FROM a, LATERAL (SELECT s.nextval) q"),
        (
            "snowflake",
            'WITH "t" AS (SELECT 1 AS nextval), T AS (SELECT 2 AS a) '
            "SELECT s.nextval FROM t AS s",
        ),
        (
            "snowflake",
            "WITH RECURSIVE q(a, n) AS (SELECT 1 AS nextval, 1 UNION ALL "
            "SELECT s.nextval, n + 1 FROM q AS s WHERE n < 2) SELECT * FROM q",
        ),
        (
            "snowflake",
            "WITH q AS (SELECT 1 AS nextval) "
            "SELECT s.nextval FROM q AS s UNPIVOT (v FOR n IN (nextval))",
        ),
        (
            "snowflake",
            "WITH q AS (SELECT 1 AS nextval, 2 AS k) "
            "SELECT s.nextval FROM q AS s PIVOT (SUM(nextval) FOR k IN (2))",
        ),
        (
            "snowflake",
            "SELECT t.nextval FROM (SELECT 1 AS a) t "
            'CROSS JOIN (SELECT 2 AS nextval) "t"',
        ),
        (
            "snowflake",
            "SELECT t.nextval FROM (SELECT 1 AS nextval) t "
            "CROSS JOIN (SELECT 2 AS a) T",
        ),
        (
            "snowflake",
            "WITH t AS (SELECT 1 AS nextval) "
            "SELECT (WITH T AS (SELECT 1 AS a) SELECT s.nextval FROM t s)",
        ),
        (
            "snowflake",
            "WITH t AS (SELECT 1 AS nextval) SELECT s.nextval FROM db..t AS s",
        ),
        (
            "snowflake",
            "WITH t AS (SELECT 1 AS nextval) SELECT s.nextval FROM db.sch.t AS s",
        ),
        (
            "snowflake",
            "SELECT t.nextval FROM (SELECT 1 AS nextval) t MATCH_RECOGNIZE ("
            "MEASURES MATCH_NUMBER() AS n ONE ROW PER MATCH "
            "PATTERN (A) DEFINE A AS TRUE)",
        ),
        (
            "snowflake",
            "WITH t AS (SELECT 1 AS a), t AS (SELECT 2 AS nextval) "
            "SELECT t.nextval FROM t",
        ),
        (
            "snowflake",
            "SELECT t.nextval /* sqlglot.meta case_sensitive */ "
            'FROM (SELECT 1 AS nextval) "t"',
        ),
        (
            "snowflake",
            "WITH t AS (SELECT 1 AS nextval) SELECT s.nextval FROM IDENTIFIER($t) AS s",
        ),
        (
            "snowflake",
            'WITH "@T" AS (SELECT 1 AS nextval) SELECT s.nextval FROM @t AS s',
        ),
        ("snowflake", "SELECT t.nextval FROM (SELECT * FROM x) t"),
        ("snowflake", "SELECT t.nextval FROM (SELECT s.nextval) t"),
        ("snowflake", "SELECT db.sch.t.nextval FROM (SELECT 1 AS nextval) t"),
        ("snowflake", "SELECT (SELECT s.nextval) FROM (SELECT 1 AS nextval) t"),
        # Role switches.
        ("snowflake", "USE ROLE admin"),
        ("snowflake", "USE SECONDARY ROLES ALL"),
        ("snowflake", "USE SECONDARY ROLES NONE"),
        # Restores a dropped object.
        ("snowflake", "UNDROP TABLE t"),
        ("snowflake", "UNDROP SCHEMA s"),
        ("snowflake", "UNDROP DATABASE d"),
    ],
)
def test_is_mutating_server_and_session_commands(engine: str, sql: str) -> None:
    """
    Statements that change server configuration, replication, locks, sequences,
    other sessions or the session role are classified as mutating.
    """
    assert SQLScript(sql, engine).has_mutation() is True


def test_snowflake_nextval_column_subquery_defined_elsewhere(
    mocker: MockerFixture,
) -> None:
    """
    A subquery source whose query is not the one aliased in the FROM clause is
    left as a sequence reference.
    """
    scope = build_scope(
        parse_one("SELECT S.NEXTVAL FROM (SELECT 1 AS NEXTVAL) AS S", "snowflake")
    )
    other = build_scope(
        parse_one("SELECT X.NEXTVAL FROM (SELECT 1 AS NEXTVAL) AS X", "snowflake")
    )
    assert scope is not None
    assert other is not None
    column = scope.expression.find(exp.Column)
    assert _is_snowflake_nextval_column(column, scope)

    node, _ = scope.selected_sources["S"]
    _, source = other.selected_sources["X"]
    mocker.patch.object(
        Scope,
        "selected_sources",
        new_callable=mocker.PropertyMock,
        return_value={"S": (node, source)},
    )
    assert not _is_snowflake_nextval_column(column, scope)


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("mysql", "SELECT 1"),
        ("mysql", "SELECT a FROM t"),
        ("mysql", "SET @v = 1"),
        ("mysql", "SET NAMES utf8"),
        ("mysql", "SET SESSION sql_mode = ''"),
        ("mysql", "SET @@session.sql_mode = ''"),
        ("mysql", "SET time_zone = '+00:00'"),
        ("mysql", "START TRANSACTION"),
        ("mysql", "SELECT IS_FREE_LOCK('x')"),
        ("mysql", "SELECT get_lock FROM t"),
        ("mysql", "START TRANSACTION READ ONLY"),
        ("postgresql", "SELECT get_lock('x', 0)"),
        ("snowflake", "SELECT SYSTEM$LAST_CHANGE_COMMIT_TIME('t')"),
        ("snowflake", "SELECT SYSTEM$TYPEOF(1)"),
        ("snowflake", "SELECT SYSTEM$STREAM_HAS_DATA('s')"),
        ("snowflake", "SELECT SYSTEM$WAIT(1)"),
        ("snowflake", "SELECT SYSTEM$GET_ALL_REFERENCES('r')"),
        ("snowflake", "SELECT a FROM t"),
        ("snowflake", "SELECT nextval FROM t"),
        ("snowflake", 'SELECT t."nextval" FROM (SELECT 1 AS "nextval") t'),
        ("snowflake", "SET sql_log_bin = 0"),
        ("postgresql", "SET myapp.sql_log_bin = '0'"),
        ("mysql", "SET TRANSACTION READ ONLY"),
        ("mysql", "SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED"),
        ("snowflake", "USE DATABASE d"),
        ("snowflake", "USE WAREHOUSE w"),
        ("snowflake", "USE SCHEMA d.s"),
        ("trino", "SELECT system$cancel_query('abc')"),
        ("postgresql", "SELECT s.nextval FROM s"),
    ],
)
def test_is_mutating_server_and_session_command_reads(engine: str, sql: str) -> None:
    """
    Reads next to those statements, and the same names on other engines, stay
    non-mutating.
    """
    assert SQLScript(sql, engine).has_mutation() is False


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT t.NEXTVAL FROM (SELECT 1 AS NEXTVAL) t",
        "SELECT t.nextval FROM (SELECT 1 AS nextval) t",
        "SELECT t.nextval FROM (SELECT 1 AS nextval) AS t",
        "WITH t AS (SELECT 1 AS NEXTVAL) SELECT t.NEXTVAL FROM t",
        "WITH t AS (SELECT 1 AS nextval) SELECT u.nextval FROM t AS u",
        'SELECT t.nextval FROM (SELECT 1 AS "NEXTVAL") t',
        'SELECT "T".nextval FROM (SELECT a AS nextval FROM x) t',
        "SELECT t.nextval, t.a FROM (SELECT nextval, a FROM x) t JOIN y ON y.a = t.a",
        "SELECT t.nextval FROM (SELECT 1 AS nextval UNION ALL SELECT 2) t",
        "WITH t AS (SELECT 1 AS nextval UNION ALL SELECT 2) SELECT t.nextval FROM t",
        "WITH t AS (SELECT 1 AS nextval) SELECT T.nextval FROM T",
        "WITH t AS (SELECT 1 AS nextval, 2 AS a) "
        "SELECT t.nextval FROM t JOIN y ON y.a = t.a WHERE t.nextval > 0",
        'WITH "t" AS (SELECT 1 AS nextval) SELECT "t".nextval FROM "t"',
        'SELECT t.nextval FROM (SELECT 1 AS nextval) t CROSS JOIN (SELECT 2 AS a) "t"',
    ],
)
def test_is_mutating_snowflake_nextval_column_of_subquery(sql: str) -> None:
    """
    A column named NEXTVAL that a subquery or CTE returns is an ordinary
    column when it is read through that source's name.
    """
    assert SQLScript(sql, "snowflake").has_mutation() is False


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("postgresql", "SELECT pg_advisory_lock(1)"),
        ("postgresql", "SELECT nextval('s')"),
    ],
)
def test_is_mutating_postgres_lock_and_sequence(engine: str, sql: str) -> None:
    """
    The PostgreSQL lock and sequence functions keep their classification.
    """
    assert SQLScript(sql, engine).has_mutation() is True


@pytest.mark.parametrize(
    "sql, expected",
    [
        # PostgreSQL constructs that sqlglot parses as opaque exp.Command.
        # Each can wrap a DML body or change effective server state.
        ("PREPARE u AS UPDATE t SET x = 1", True),
        ("PREPARE i AS INSERT INTO t VALUES (1)", True),
        ("EXECUTE my_plan", True),
        ("CALL my_writing_procedure()", True),
        ("COPY t FROM '/tmp/data.csv'", True),
        ("GRANT SELECT ON t TO public", True),
        ("REVOKE SELECT ON t FROM public", True),
        ("SET ROLE other_role", True),
        ("REFRESH MATERIALIZED VIEW mv", True),
        ("REINDEX TABLE t", True),
        ("VACUUM t", True),
        # SHOW commands are reads (they mutate nothing), so they are NOT
        # classified as mutating. Gating information-disclosure reads such as
        # SHOW server_version belongs in DISALLOWED_SQL_FUNCTIONS (which already
        # blocks pg_read_file, version(), etc.), not in the mutation check.
        ("SHOW search_path", False),
        ("SHOW all", False),
        ("SHOW server_version", False),
        # RESET reverts a prior SET (e.g. RESET ROLE backs out SET ROLE).
        ("RESET ROLE", True),
        # DDL head-tokens that sqlglot falls back to exp.Command for when the
        # body uses syntax it does not model. One representative per
        # head-token branch (CREATE/ALTER/DROP); they all hit the same
        # set-lookup so additional CREATE PUBLICATION/SUBSCRIPTION/etc.
        # cases would not add coverage.
        (
            "CREATE FUNCTION x() RETURNS int AS '/tmp/x.so', 'i' LANGUAGE C",
            True,
        ),
        ("CREATE EXTENSION pg_trgm", True),  # non-FUNCTION DDL via Command
        ("ALTER SYSTEM SET wal_level = 'logical'", True),
        ("DROP EXTENSION pg_trgm", True),
        # LOAD dlopens a shared library on the PG host. Same RCE primitive
        # as `CREATE FUNCTION ... LANGUAGE C` if the library path is
        # attacker-controlled (e.g. via a prior COPY-to-program foothold).
        ("LOAD '/tmp/x.so'", True),
        # Case-insensitive: sqlglot preserves source case on Command.name,
        # so the set lookup must normalise. Regression for the original
        # bug where a lowercase head-token bypassed the gate.
        ("create extension pg_trgm", True),
        ("load '/tmp/x.so'", True),
        # Pre-existing positive controls
        ("DO $$ BEGIN UPDATE t SET x = 1; END $$", True),
        ("EXPLAIN ANALYZE UPDATE t SET x = 1", True),
    ],
)
def test_is_mutating_postgres_command_constructs(sql: str, expected: bool) -> None:
    """
    Several PostgreSQL constructs are represented by sqlglot as opaque
    `exp.Command` nodes (no structured AST). `is_mutating` recognises them
    by command name so they cannot slip past the read-only gate.
    """
    assert SQLStatement(sql, "postgresql").is_mutating() == expected


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("redshift", "UNLOAD ('SELECT 1') TO 's3://scratch/x' IAM_ROLE 'arn'"),
        ("redshift", "unload ('SELECT 1') to 's3://scratch/x' iam_role 'arn'"),
        (
            "awsathena",
            "UNLOAD (SELECT 1) TO 's3://scratch/x' WITH (format = 'PARQUET')",
        ),
        ("teradatasql", "COLLECT STATISTICS ON scratch_t COLUMN a"),
        ("teradatasql", "COLLECT STATS ON scratch_t COLUMN a"),
        ("teradatasql", "COMMENT scratch_t 'x'"),
        ("teradatasql", "COMMENT scratch_t AS 'x'"),
        ("teradatasql", "comment scratch_t is 'x'"),
        ("teradatasql", "COMMENT ON scratch_t 'x'"),
        ("teradatasql", "COMMENT \"Sales AS Report\" 'x'"),
    ],
)
def test_has_mutation_unparsed_write_commands(engine: str, sql: str) -> None:
    """
    Write statements that sqlglot keeps as an opaque `exp.Command` are
    classified by their head keyword.
    """
    assert SQLScript(sql, engine).has_mutation() is True


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("redshift", "SELECT 1 AS unload"),
        ("teradatasql", "SELECT collect, comment FROM scratch_t"),
        # Teradata COMMENT without text reads the comment back.
        ("teradatasql", "COMMENT scratch_t"),
        ("teradatasql", 'COMMENT "Sales AS Report"'),
        ("teradatasql", 'COMMENT "It\'s"'),
        ("teradatasql", "COMMENT /* this is a lookup */ scratch_t"),
        ("teradatasql", "COMMENT -- it's a lookup\nscratch_t"),
    ],
)
def test_has_mutation_unparsed_command_heads_reads(engine: str, sql: str) -> None:
    """
    The head keywords only count at the start of an opaque command, and a
    Teradata `COMMENT` without text stays a read.
    """
    assert SQLScript(sql, engine).has_mutation() is False


@pytest.mark.parametrize(
    "name, body, expected",
    [
        ("COMMENT ON", " scratch_t 'x'", True),
        ("comment on", " scratch_t is 'x'", True),
        ("COMMENT ON", " scratch_t", False),
    ],
)
def test_is_mutating_comment_command_folded_head(
    name: str, body: str, expected: bool
) -> None:
    """
    An opaque `COMMENT` is matched on its leading keyword, so a sqlglot release
    that folds `COMMENT ON` into the command name is classified the same way.
    """
    ast = exp.Command(this=name, expression=body)
    assert SQLStatement(ast=ast, engine="teradatasql").is_mutating() is expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        # Extension/loader statement heads that bring code or files into the
        # engine rather than reading data. ADD JAR/FILE/ARCHIVE (Hive/Spark)
        # register an artefact with the cluster; sqlglot has no structured
        # node for them, so they fall back to an opaque exp.Command whose
        # head keyword is "ADD". INSTALL (DuckDB) fetches an extension into
        # the local extension directory and parses as a structured
        # exp.Install. LOAD (DuckDB) activates an installed extension and
        # falls back to an exp.Command with head "LOAD". None have a
        # read-only form, so each is classified as mutating, consistent with
        # the other opaque-command heads.
        ("ADD JAR '/tmp/udf.jar'", "hive", True),
        ("ADD FILE '/tmp/dict.txt'", "hive", True),
        ("ADD ARCHIVE '/tmp/bundle.tgz'", "hive", True),
        ("ADD JAR '/tmp/udf.jar'", "spark", True),
        ("INSTALL httpfs", "duckdb", True),
        ("LOAD httpfs", "duckdb", True),
        # Negative controls: an ordinary read and an ALTER ... ADD COLUMN
        # (which parses as a structured exp.Alter, already mutating as DDL)
        # confirm the "ADD" head match does not widen to benign statements.
        ("SELECT 1", "duckdb", False),
        ("SELECT 1 FROM t", "hive", False),
    ],
)
def test_is_mutating_extension_load_statements(
    sql: str, engine: str, expected: bool
) -> None:
    """
    Extension/loader statement heads (ADD JAR/FILE/ARCHIVE, INSTALL, LOAD)
    load code or files into the engine instead of reading data, so
    `is_mutating` classifies them alongside the other opaque-command heads.
    """
    assert SQLStatement(sql, engine).is_mutating() == expected


@pytest.mark.parametrize(
    "sql, engine, functions, expected",
    [
        # MySQL `@@<name>` syntax parses as exp.SessionParameter, which is
        # not a subclass of exp.Func. The walker must include it so the
        # denylist entry for `version` still catches `SELECT @@version`.
        ("SELECT @@version", "mysql", {"version"}, True),
        ("SELECT @@global.version", "mysql", {"version"}, True),
        ("SELECT @@hostname", "mysql", {"hostname"}, True),
        ("SELECT @@datadir", "mysql", {"datadir"}, True),
        # Negative control: a session parameter not in the denylist must
        # not match.
        ("SELECT @@autocommit", "mysql", {"version", "hostname"}, False),
        # A plain SELECT does not introduce session-parameter names.
        ("SELECT 1", "mysql", {"version"}, False),
        # The pre-existing exp.Func walk still works for normal calls.
        ("SELECT version()", "mysql", {"version"}, True),
        # PostgreSQL large-object functions are exp.Anonymous calls. The
        # walk includes them; the denylist entry catches them.
        ("SELECT lo_export(12345, '/tmp/x')", "postgresql", {"lo_export"}, True),
        (
            "SELECT lo_from_bytea(0, decode('00','hex'))",
            "postgresql",
            {"lo_from_bytea"},
            True,
        ),
        ("SELECT loread(12345, 1024)", "postgresql", {"loread"}, True),
    ],
)
def test_check_functions_present_session_parameter(
    sql: str, engine: str, functions: set[str], expected: bool
) -> None:
    """
    `check_functions_present` must visit `exp.SessionParameter` so that
    denylist entries for names like `version` or `hostname` also match
    `SELECT @@version` / `SELECT @@hostname` in MySQL.
    """
    assert SQLScript(sql, engine).check_functions_present(functions) == expected


@pytest.mark.parametrize(
    "sql, engine, functions, expected",
    [
        # Postgres evaluates bare ``user`` and ``current_role`` as
        # ``current_user``; sqlglot parses them as column references.
        ("SELECT user", "postgresql", {"current_user"}, {"current_user"}),
        ("SELECT user", "postgresql", {"user"}, {"user"}),
        ("SELECT USER FROM t", "postgresql", {"current_user"}, {"current_user"}),
        (
            "SELECT 1 FROM t WHERE owner = user",
            "postgresql",
            {"current_user"},
            {"current_user"},
        ),
        ("SELECT current_role", "postgresql", {"current_user"}, {"current_user"}),
        # Forms sqlglot already parses as function nodes keep matching.
        ("SELECT current_user", "postgresql", {"current_user"}, {"current_user"}),
        ("SELECT session_user", "postgresql", {"session_user"}, {"session_user"}),
        ("SELECT CURRENT_USER()", "mysql", {"current_user"}, {"current_user"}),
        # T-SQL ``USER`` is equivalent to ``USER_NAME()``.
        ("SELECT user", "mssql", {"user_name"}, {"user_name"}),
        ("SELECT user FROM dual", "oracle", {"user"}, {"user"}),
        # Quoted or qualified references are columns, not functions.
        ('SELECT "user" FROM t', "postgresql", {"current_user", "user"}, set()),
        ("SELECT t.user FROM t", "postgresql", {"current_user", "user"}, set()),
        ('SELECT "current_role" FROM t', "postgresql", {"current_user"}, set()),
        ("SELECT [user] FROM t", "mssql", {"user_name"}, set()),
        # Similarly named identifiers do not match.
        ("SELECT user_id, username FROM t", "postgresql", {"current_user"}, set()),
        # MySQL requires parentheses for USER(), so a bare ``user`` is a column.
        ("SELECT user FROM t", "mysql", {"user"}, set()),
        ("SELECT `user` FROM t", "mysql", {"user"}, set()),
        ("SELECT user()", "mysql", {"user"}, {"user"}),
        # Statement forms are matched by their leading keyword.
        ("KILL 123", "mysql", {"kill"}, {"kill"}),
        ("KILL QUERY 123", "mysql", {"kill"}, {"kill"}),
        ("KILL CONNECTION 123", "mysql", {"kill"}, {"kill"}),
        ("SELECT 1; KILL 123", "mysql", {"kill"}, {"kill"}),
        ("KILL 123", "mysql", {"sleep"}, set()),
        ("VACUUM t", "postgresql", {"vacuum"}, {"vacuum"}),
        ("VACUUM t", "postgresql", {"pg_sleep"}, set()),
    ],
)
def test_get_disallowed_functions_niladic_and_statements(
    sql: str, engine: str, functions: set[str], expected: set[str]
) -> None:
    """
    Niladic functions written without parentheses and statement forms such as
    ``KILL`` are matched against the configured function names.
    """
    assert SQLScript(sql, engine).get_disallowed_functions(functions) == expected


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql, functions, expected",
    [
        ("SELECT user", {"USER", "USER_NAME"}, {"USER", "USER_NAME"}),
        ("SELECT UsEr", {"user_name"}, {"user_name"}),
        ("SELECT user", {"USER_NAME"}, {"USER_NAME"}),
        ("SELECT 1 FROM t WHERE owner = user", {"USER_NAME"}, {"USER_NAME"}),
        ('SELECT "user" FROM t', {"USER", "USER_NAME"}, set()),
        ("SELECT [user] FROM t", {"USER", "USER_NAME"}, set()),
        ("SELECT t.user FROM t", {"USER", "USER_NAME"}, set()),
        ("SELECT user_id, username FROM t", {"USER", "USER_NAME"}, set()),
    ],
)
def test_tsql_niladic_user_function_names(
    engine: str, sql: str, functions: set[str], expected: set[str]
) -> None:
    """ASE and SQL Server match bare USER without matching column references."""
    script = SQLScript(sql, engine)
    assert script.check_functions_present(functions) == bool(expected)
    assert script.get_disallowed_functions(functions) == expected


@pytest.mark.parametrize(
    "sql, functions, expected",
    [
        # A package-qualified call parses as an `exp.Anonymous` leaf (`REQUEST`)
        # under an `exp.Dot` carrying the package identifier. The walk also
        # records the package token, so a denylist naming the package matches.
        (
            "SELECT UTL_HTTP.REQUEST('http://x') FROM dual",
            {"utl_http"},
            {"utl_http"},
        ),
        # Case-insensitivity holds for the package token too.
        (
            "SELECT utl_http.request('http://x') FROM dual",
            {"utl_http"},
            {"utl_http"},
        ),
        # A schema-qualified package call (`SYS.UTL_HTTP.REQUEST`) still records
        # the immediate package token.
        (
            "SELECT SYS.UTL_HTTP.REQUEST('x') FROM dual",
            {"utl_http"},
            {"utl_http"},
        ),
        # The dotted `package.function` form is recorded as well, so a denylist
        # may target a single function in the package rather than all of it.
        (
            "SELECT UTL_HTTP.REQUEST('x') FROM dual",
            {"utl_http.request"},
            {"utl_http.request"},
        ),
        # The leaf name is still recorded alongside the package token, so a
        # denylist naming the bare function keeps matching (existing behavior).
        (
            "SELECT UTL_FILE.FOPEN('d', 'f', 'r') FROM dual",
            {"fopen"},
            {"fopen"},
        ),
        # A database link is folded into the dot chain by the parser; the
        # chain is cut at the `@` so the package and function still match.
        (
            "SELECT UTL_HTTP.REQUEST@lnk('http://x') FROM dual",
            {"utl_http", "utl_http.request", "request"},
            {"utl_http", "utl_http.request", "request"},
        ),
        (
            "SELECT UTL_HTTP.REQUEST@lnk.example.com('http://x') FROM dual",
            {"utl_http", "utl_http.request", "request"},
            {"utl_http", "utl_http.request", "request"},
        ),
        (
            "SELECT DBMS_XMLGEN.GETXML@lnk.example.com('select 1') FROM dual",
            {"getxml"},
            {"getxml"},
        ),
        (
            "SELECT DBURITYPE@lnk.x('/HR/EMP').getclob() FROM dual",
            {"dburitype"},
            {"dburitype"},
        ),
        (
            "SELECT getxml@lnk('x') FROM dual",
            {"getxml"},
            {"getxml"},
        ),
        # Quoted identifiers.
        (
            'SELECT "UTL_HTTP"."REQUEST"(\'x\') FROM dual',
            {"utl_http"},
            {"utl_http"},
        ),
        # Parenthesis-less calls parse as a column; the package and dotted
        # pair are recorded, never the bare leaf.
        (
            "SELECT UTL_INADDR.GET_HOST_NAME FROM dual",
            {"utl_inaddr", "utl_inaddr.get_host_name", "get_host_name"},
            {"utl_inaddr", "utl_inaddr.get_host_name"},
        ),
        (
            "SELECT UTL_FILE.FCLOSE_ALL FROM dual",
            {"utl_file"},
            {"utl_file"},
        ),
        (
            "SELECT SYS.UTL_INADDR.GET_HOST_NAME@lnk.example.com FROM dual",
            {"utl_inaddr.get_host_name"},
            {"utl_inaddr.get_host_name"},
        ),
        # Negative control: a column qualified by a table or alias in the
        # statement is a column reference, not a package call.
        (
            "SELECT utl_file.col FROM files utl_file",
            {"utl_file"},
            set(),
        ),
        (
            "WITH utl_http AS (SELECT 1 AS request FROM dual) "
            "SELECT utl_http.request FROM utl_http",
            {"utl_http", "utl_http.request"},
            set(),
        ),
        # Negative control: a package call whose package is not denylisted does
        # not match just because it is dotted.
        (
            "SELECT my_app.helper('x') FROM dual",
            {"utl_http", "utl_file"},
            set(),
        ),
        # Negative control: a dotted non-call reference (schema.table.column)
        # has no `exp.Anonymous` node and is never flagged.
        (
            "SELECT my_schema.my_table.col FROM my_schema.my_table",
            {"my_schema", "my_table"},
            set(),
        ),
    ],
)
def test_get_disallowed_functions_package_qualified(
    sql: str, functions: set[str], expected: set[str]
) -> None:
    """
    `get_disallowed_functions` recognises Oracle-style package-qualified calls
    (`UTL_HTTP.REQUEST(...)`) by recording the package token and the dotted
    `package.function` form in addition to the bare leaf name, without
    affecting ordinary non-dotted calls or dotted non-call references.
    """
    assert SQLStatement(sql, "oracle").get_disallowed_functions(functions) == expected


@pytest.mark.parametrize(
    "sql, engine",
    [
        ("SELECT user.f(1)", "mysql"),
        ("SELECT version.f(1)", "postgresql"),
        ("SELECT t.version FROM t", "postgresql"),
    ],
)
def test_get_disallowed_functions_qualifier_not_recorded_off_oracle(
    sql: str, engine: str
) -> None:
    """
    Outside Oracle, a schema or table qualifier is never recorded as a package,
    so a UDF in a schema that shares a denylisted name is not refused.
    """
    assert (
        SQLStatement(sql, engine).get_disallowed_functions({"user", "version"}) == set()
    )


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT UTL_HTTP.REQUEST('http://x') FROM dual", {"utl_http"}),
        ("SELECT DBMS_LDAP.INIT('host', 389) FROM dual", {"dbms_ldap"}),
        (
            "SELECT UTL_INADDR.GET_HOST_ADDRESS FROM dual",
            {"utl_inaddr"},
        ),
        ("SELECT count(*) FROM my_table", set()),
    ],
)
def test_get_disallowed_functions_oracle_config_default(
    sql: str, expected: set[str]
) -> None:
    """
    The shipped Oracle ``DISALLOWED_SQL_FUNCTIONS`` entry catches the file /
    network / LDAP packages, including the parenthesis-less form, while leaving
    a benign analytics query untouched.
    """
    from superset.config import DISALLOWED_SQL_FUNCTIONS

    assert (
        SQLStatement(sql, "oracle").get_disallowed_functions(
            DISALLOWED_SQL_FUNCTIONS["oracle"]
        )
        == expected
    )


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT 1", False),
        ("INSERT INTO t VALUES (1)", False),
        ("UPDATE t SET x = 1", False),
        ("DELETE FROM t", False),
        ("MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE", False),
        ("CREATE TABLE t (id INT)", False),
        ("DROP TABLE t", True),
        ("DROP TABLE IF EXISTS t", True),
        ("DROP VIEW v", True),
        ("TRUNCATE TABLE t", True),
        ("ALTER TABLE t ADD COLUMN x INT", True),
        ("ALTER TABLE t DROP COLUMN x", True),
    ],
)
def test_is_destructive(sql: str, expected: bool) -> None:
    """
    Test that ``is_destructive`` detects DROP, TRUNCATE, and ALTER
    but not SELECT, INSERT, UPDATE, DELETE, MERGE, or CREATE.
    """
    assert SQLStatement(sql, "postgresql").is_destructive() == expected


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT 1; INSERT INTO t VALUES (1)", False),
        ("SELECT 1; DROP TABLE t", True),
        ("SELECT 1; TRUNCATE TABLE t", True),
        ("CREATE TABLE t (id INT); ALTER TABLE t ADD COLUMN x INT", True),
    ],
)
def test_has_destructive(sql: str, expected: bool) -> None:
    """
    Test that ``has_destructive`` on SQLScript detects destructive DDL
    across multiple statements.
    """
    assert SQLScript(sql, "postgresql").has_destructive() == expected


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT 1 UNION SELECT 2", True),
        ("SELECT 1 UNION ALL SELECT 2", True),
        ("SELECT 1 INTERSECT SELECT 2", True),
        ("SELECT 1 EXCEPT SELECT 2", True),
        ("SELECT 1", False),
        ("WITH cte AS (SELECT 1) SELECT * FROM cte", False),
        ("SELECT * FROM (SELECT 1 UNION SELECT 2) AS sub", False),
    ],
)
def test_is_set_operation(sql: str, expected: bool) -> None:
    """
    Test that ``is_set_operation`` detects top-level UNION/INTERSECT/EXCEPT
    but not nested set operations inside a sub-query.
    """
    assert SQLStatement(sql, "postgresql").is_set_operation() == expected


@pytest.mark.parametrize(
    "kql, expected",
    [
        (".drop table T", True),
        (".alter table T (col:string)", True),
        (".show tables", False),
        ("T | count", False),
    ],
)
def test_kusto_is_destructive(kql: str, expected: bool) -> None:
    """
    Test ``is_destructive`` on KustoKQLStatement.
    """
    from superset.sql.parse import KustoKQLStatement

    assert KustoKQLStatement(kql, "kustokql").is_destructive() == expected


def test_optimize() -> None:
    """
    Test that the `optimize` method works as expected.

    The SQL optimization only works with engines that have a corresponding dialect.
    """
    sql = """
SELECT anon_1.a, anon_1.b
FROM (SELECT some_table.a AS a, some_table.b AS b, some_table.c AS c
FROM some_table) AS anon_1
WHERE anon_1.a > 1 AND anon_1.b = 2
    """

    optimized = """
SELECT
  anon_1.a,
  anon_1.b
FROM (
  SELECT
    some_table.a AS a,
    some_table.b AS b,
    some_table.c AS c
  FROM some_table
  WHERE
    some_table.a > 1 AND some_table.b = 2
) AS anon_1
WHERE
  TRUE AND TRUE
    """.strip()

    not_optimized = """
SELECT
  anon_1.a,
  anon_1.b
FROM (
  SELECT
    some_table.a AS a,
    some_table.b AS b,
    some_table.c AS c
  FROM some_table
) AS anon_1
WHERE
  anon_1.a > 1 AND anon_1.b = 2
    """.strip()

    assert SQLStatement(sql, "sqlite").optimize().format() == optimized
    assert SQLStatement(sql, "crate").optimize().format() == not_optimized

    # also works for scripts
    assert SQLScript(sql, "sqlite").optimize().format() == optimized


def test_firebolt() -> None:
    """
    Test that Firebolt 3rd party dialect is registered correctly.

    We need a custom dialect for Firebolt because it parses `NOT col IN (1, 2)` as
    `(NOT col) IN (1, 2)` instead of `NOT (col IN (1, 2))`, which will fail when `col`
    is not a boolean.

    Note that `NOT col = 1` works as expected in Firebolt, parsing as `NOT (col = 1)`.
    """
    sql = "SELECT col NOT IN (1, 2) FROM tbl"
    assert (
        SQLStatement(sql, "firebolt").format()
        == """
SELECT
  NOT (
    col IN (1, 2)
  )
FROM tbl
    """.strip()
    )

    sql = "SELECT NOT col = 1 FROM tbl"
    assert (
        SQLStatement(sql, "firebolt").format()
        == """
SELECT
  NOT col = 1
FROM tbl
    """.strip()
    )


def test_firebolt_old() -> None:
    """
    Test the dialect for the old Firebolt syntax.
    """
    from superset.sql.dialects import FireboltOld
    from superset.sql.parse import SQLGLOT_DIALECTS

    SQLGLOT_DIALECTS["firebolt"] = FireboltOld

    sql = "SELECT * FROM t1 UNNEST(col1 AS foo)"
    assert (
        SQLStatement(sql, "firebolt").format()
        == """
SELECT
  *
FROM t1 UNNEST(col1 AS foo)
        """.strip()
    )


def test_firebolt_old_escape_string() -> None:
    """
    Test the dialect for the old Firebolt syntax.
    """
    from superset.sql.dialects import FireboltOld
    from superset.sql.parse import SQLGLOT_DIALECTS

    SQLGLOT_DIALECTS["firebolt"] = FireboltOld

    # both '' and \' are valid escape sequences
    sql = r"SELECT 'foo''bar', 'foo\'bar'"

    # but they normalize to ''
    assert (
        SQLStatement(sql, "firebolt").format()
        == """
SELECT
  'foo''bar',
  'foo''bar'
        """.strip()
    )


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT * FROM users LIMIT 10", "postgresql", 10),
        (
            """
WITH cte_example AS (
  SELECT * FROM my_table
  LIMIT 100
)
SELECT * FROM cte_example
LIMIT 10;
        """,
            "postgresql",
            10,
        ),
        ("SELECT * FROM users ORDER BY id DESC LIMIT 25", "postgresql", 25),
        ("SELECT * FROM users", "postgresql", None),
        ("SELECT TOP 5 name FROM employees", "teradatasql", 5),
        ("SELECT TOP (42) * FROM table_name", "teradatasql", 42),
        ("select * from table", "postgresql", None),
        ("select * from mytable limit 10", "postgresql", 10),
        (
            "select * from (select * from my_subquery limit 10) where col=1 limit 20",
            "postgresql",
            20,
        ),
        ("select * from (select * from my_subquery limit 10);", "postgresql", None),
        (
            "select * from (select * from my_subquery limit 10) where col=1 limit 20;",
            "postgresql",
            20,
        ),
        ("select * from mytable limit 20, 10", "postgresql", 10),
        ("select * from mytable limit 10 offset 20", "postgresql", 10),
        (
            """
SELECT id, value, i
FROM (SELECT * FROM my_table LIMIT 10),
LATERAL generate_series(1, value) AS i;
        """,
            "postgresql",
            None,
        ),
        # not really valid SQL, but let's roll with it
        ("SELECT * FROM my_table LIMIT invalid", "postgresql", None),
        ("SELECT TOP 5 PERCENT * FROM t", "mssql", None),
        ("SELECT TOP 5 WITH TIES * FROM t ORDER BY n", "mssql", None),
        ("SELECT * FROM t FETCH FIRST 5 ROWS ONLY", "postgresql", 5),
        ("SELECT * FROM t FETCH FIRST ROW ONLY", "postgresql", 1),
        ("SELECT * FROM t FETCH FIRST 0 ROWS ONLY", "postgresql", 0),
        ("SELECT * FROM t ORDER BY n FETCH FIRST 5 ROWS WITH TIES", "postgresql", None),
        ("SELECT * FROM t LIMIT ((5))", "sqlite", 5),
        ("SELECT * FROM t LIMIT (0)", "sqlite", 0),
        ("SELECT * FROM t LIMIT (2 + 3)", "sqlite", None),
        # A ClickHouse `LIMIT ... BY` caps rows per group, not overall, so it is
        # not a row limit. sqlglot hangs the `BY` columns off the `Limit` node,
        # or off the `Offset` node for the `OFFSET` / `m, n` spellings.
        ("SELECT * FROM t ORDER BY id, val LIMIT 2 BY id", "clickhouse", None),
        ("SELECT * FROM t ORDER BY id, val LIMIT 2 BY id, val", "clickhouse", None),
        (
            "SELECT * FROM t ORDER BY id, val LIMIT 2 OFFSET 1 BY id",
            "clickhouse",
            None,
        ),
        ("SELECT * FROM t ORDER BY id, val LIMIT 1, 2 BY id", "clickhouse", None),
        # ... while a plain ClickHouse limit, with or without an offset, is.
        ("SELECT * FROM t ORDER BY c LIMIT 555", "clickhouse", 555),
        ("SELECT * FROM t LIMIT 5 OFFSET 3", "clickhouse", 5),
        ("SELECT * FROM t LIMIT 3, 5", "clickhouse", 5),
        # Oracle before 12c caps rows with a `ROWNUM` filter in the outer
        # `WHERE`, alone or `AND`-ed with other conditions.
        ("SELECT * FROM t WHERE ROWNUM <= 5", "oracle", 5),
        ("SELECT * FROM t WHERE rownum < 5", "oracle", 4),
        ("SELECT * FROM t WHERE 5 >= ROWNUM", "oracle", 5),
        ("SELECT * FROM t WHERE 5 > ROWNUM", "oracle", 4),
        ("SELECT * FROM t WHERE (ROWNUM <= (5))", "oracle", 5),
        ("SELECT * FROM t WHERE x = 1 AND ROWNUM <= 5", "oracle", 5),
        ("SELECT * FROM t WHERE ROWNUM <= 9 AND x = 1 AND ROWNUM < 4", "oracle", 3),
        ("SELECT * FROM t WHERE ROWNUM < 0", "oracle", 0),
        ("SELECT * FROM (SELECT * FROM t) WHERE ROWNUM <= 11", "oracle", 11),
        # A nested `AND` grouped in parentheses still bounds the result, no
        # matter which side of the chain it is on.
        ("SELECT * FROM t WHERE x = 1 AND (y = 2 AND ROWNUM <= 5)", "oracle", 5),
        ("SELECT * FROM t WHERE (x = 1 AND y = 2) AND ROWNUM <= 5", "oracle", 5),
        (
            "SELECT * FROM t WHERE (x = 1 AND ROWNUM <= 9) AND (y = 2 AND ROWNUM < 4)",
            "oracle",
            3,
        ),
        # ... but not when the comparison doesn't bound the outer result.
        ("SELECT * FROM t WHERE x = 1 OR ROWNUM <= 5", "oracle", None),
        ("SELECT * FROM t WHERE x = 1 AND (y = 2 OR ROWNUM <= 5)", "oracle", None),
        ("SELECT * FROM t WHERE ROWNUM >= 5", "oracle", None),
        ("SELECT * FROM t WHERE ROWNUM <= :n", "oracle", None),
        ("SELECT * FROM t WHERE t.rownum <= 5", "oracle", None),
        # A quoted "rownum" is a column of that name, not the pseudocolumn.
        ('SELECT * FROM t WHERE "rownum" <= 5', "oracle", None),
        ('SELECT * FROM t WHERE "ROWNUM" <= 5', "oracle", None),
        ("SELECT * FROM t WHERE x = 1", "oracle", None),
        ("SELECT * FROM (SELECT * FROM t WHERE ROWNUM <= 5)", "oracle", None),
        ("SELECT a FROM t WHERE ROWNUM <= 5 UNION SELECT a FROM u", "oracle", None),
        # `ROWNUM` is only Oracle's pseudocolumn; elsewhere it is a plain column.
        ("SELECT * FROM t WHERE rownum <= 5", "postgresql", None),
    ],
)
def test_get_limit_value(sql: str, engine: str, expected: str) -> None:
    assert SQLStatement(sql, engine).get_limit_value() == expected


@pytest.mark.parametrize("method", [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL])
@pytest.mark.parametrize("limit", [1, 10])
def test_cap_limit_hoists_cte_with_expression_limit(
    method: LimitMethod, limit: int
) -> None:
    """Hoist CTEs while preserving expression limits and enforcing the outer cap."""
    sql = (
        "WITH numbers AS (SELECT 1 AS n UNION ALL SELECT 2 UNION ALL SELECT 3) "
        "SELECT n FROM numbers ORDER BY n LIMIT (1 + 1)"
    )
    statement = SQLStatement(sql, "sqlite")
    assert statement.get_limit_value() is None

    statement.cap_limit_value(limit, method)
    rendered = statement.format()
    parsed = parse_one(rendered, dialect="sqlite")
    subquery = parsed.args["from_"].this

    assert rendered.startswith("WITH numbers AS (")
    assert parsed.args["with_"].expressions[0].alias == "numbers"
    assert subquery.alias == "__superset_limit"
    assert subquery.this.args.get("with_") is None
    assert statement.get_limit_value() == limit
    with sqlite3.connect(":memory:") as connection:
        original_rows = connection.execute(sql).fetchall()
        assert original_rows == [(1,), (2,)]
        assert connection.execute(rendered).fetchall() == original_rows[:limit]


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("method", [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL])
@pytest.mark.parametrize("top", ["50 PERCENT", "5 WITH TIES", "(@n)"])
@pytest.mark.parametrize(
    "projection", ["1 AS n, 2 AS n", "COUNT(*)", "a.id, b.id", "a.*, b.*", "a.id AS n"]
)
def test_cap_limit_preserves_tsql_restrictions(
    engine: str, method: LimitMethod, top: str, projection: str
) -> None:
    """T-SQL restrictions survive caps without imposing derived-table rules."""
    statement = SQLStatement(
        f"SELECT TOP {top} {projection} FROM a JOIN b ON a.id = b.id ORDER BY 1",  # noqa: S608
        engine,
    )
    original = statement.format()

    statement.cap_limit_value(10, method)

    assert statement.format() == original
    assert statement.get_limit_value() is None


@pytest.mark.parametrize("method", [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL])
@pytest.mark.parametrize(
    "fetch", ["FETCH FIRST 50 PERCENT ROWS ONLY", "FETCH FIRST 5 ROWS WITH TIES"]
)
@pytest.mark.parametrize(
    "projection, renamed",
    [
        ("a.id, b.id", "b.id AS id_2"),
        ("a.id AS n, b.id AS n", "b.id AS n_2"),
        ("a.id AS n", None),
        ("COUNT(*)", None),
        ("*", None),
        ("a.*", None),
        ("*, 1 + 1", None),
        ("1 + 1, 2 + 2", None),
    ],
)
def test_cap_limit_oracle_complex_fetch_wraps_with_unique_names(
    method: LimitMethod, fetch: str, projection: str, renamed: str | None
) -> None:
    """Oracle caps wrap complex FETCH limits, renaming duplicate outputs."""
    statement = SQLStatement(
        f"SELECT {projection} FROM a JOIN b ON a.id = b.id ORDER BY 1 {fetch}",  # noqa: S608
        "oracle",
    )
    assert statement.get_limit_value() is None

    statement.cap_limit_value(10, method)

    rendered = statement.format(comments=False)
    # Oracle rejects unquoted names that don't start with a letter (ORA-00911).
    assert ') "__superset_limit"\nFETCH FIRST 10 ROWS ONLY' in rendered
    assert fetch in rendered
    assert statement.get_limit_value() == 10
    if renamed:
        assert renamed in rendered


@pytest.mark.parametrize(
    "engine, quoted",
    [("oracle", True), ("postgresql", False), ("sqlite", False)],
)
def test_cap_limit_wrapper_alias_round_trips(engine: str, quoted: bool) -> None:
    """The wrapper alias is quoted only on Oracle and survives a re-parse."""
    statement = SQLStatement(
        "SELECT a FROM t ORDER BY a FETCH FIRST 5 ROWS WITH TIES", engine
    )

    statement.cap_limit_value(10)

    rendered = statement.format(comments=False)
    reparsed = SQLStatement(rendered, engine)
    alias = reparsed._parsed.args["from_"].this.args["alias"].this
    assert alias.name == "__superset_limit"
    assert alias.quoted is quoted
    assert reparsed.format(comments=False) == rendered


@pytest.mark.parametrize("method", [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL])
@pytest.mark.parametrize(
    "fetch", ["FETCH FIRST 50 PERCENT ROWS ONLY", "FETCH FIRST 5 ROWS WITH TIES"]
)
@pytest.mark.parametrize("projection", ["a.*, b.*", "a.*, b.id", "1 + 1, 1 + 1"])
def test_cap_limit_preserves_oracle_restrictions_it_cannot_wrap(
    method: LimitMethod, fetch: str, projection: str
) -> None:
    """Oracle shapes whose output names can't be made unique stay unwrapped."""
    statement = SQLStatement(
        f"SELECT {projection} FROM a JOIN b ON a.id = b.id ORDER BY 1 {fetch}",  # noqa: S608
        "oracle",
    )
    original = statement.format()

    statement.cap_limit_value(10, method)

    assert statement.format() == original
    assert statement.get_limit_value() is None


@pytest.mark.parametrize("method", [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL])
@pytest.mark.parametrize(
    "fetch", ["FETCH FIRST 50 PERCENT ROWS ONLY", "FETCH FIRST 5 ROWS WITH TIES"]
)
@pytest.mark.parametrize(
    "sql, renamed",
    [
        # A set operation takes its output names from its leftmost query.
        (
            "SELECT a.id, b.id FROM a JOIN b ON a.id = b.id "
            "UNION ALL SELECT a.id, b.id FROM a JOIN b ON a.id = b.id ORDER BY 1",
            "b.id AS id_2",
        ),
        # Parentheses around the query are looked through.
        (
            "(SELECT a.id, b.id FROM a JOIN b ON a.id = b.id) ORDER BY 1",
            "b.id AS id_2",
        ),
        # A parenthesised VALUES query has generated names, so it wraps.
        ("(VALUES (1), (2))", None),
    ],
)
def test_cap_limit_oracle_complex_fetch_wraps_compound_queries(
    method: LimitMethod, fetch: str, sql: str, renamed: str | None
) -> None:
    """Oracle caps look through set operations and parentheses to rename."""
    statement = SQLStatement(f"{sql} {fetch}", "oracle")  # noqa: S608
    assert statement.get_limit_value() is None

    statement.cap_limit_value(10, method)

    rendered = statement.format(comments=False)
    # Oracle rejects unquoted names that don't start with a letter (ORA-00911).
    assert ') "__superset_limit"\nFETCH FIRST 10 ROWS ONLY' in rendered
    assert fetch in rendered
    assert statement.get_limit_value() == 10
    if renamed:
        assert renamed in rendered


@pytest.mark.parametrize("method", [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL])
@pytest.mark.parametrize(
    "fetch", ["FETCH FIRST 50 PERCENT ROWS ONLY", "FETCH FIRST 5 ROWS WITH TIES"]
)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a.*, b.* FROM a JOIN b ON a.id = b.id "
        "UNION ALL SELECT a.*, b.* FROM a JOIN b ON a.id = b.id",
        "SELECT 1 + 1, 1 + 1 FROM a UNION ALL SELECT 1, 2 FROM b",
        "(SELECT a.*, b.id FROM a JOIN b ON a.id = b.id)",
    ],
)
def test_cap_limit_preserves_oracle_compound_restrictions_it_cannot_wrap(
    method: LimitMethod, fetch: str, sql: str
) -> None:
    """Compound Oracle shapes that can't be made unique stay unwrapped."""
    statement = SQLStatement(f"{sql} {fetch}", "oracle")  # noqa: S608
    original = statement.format()

    statement.cap_limit_value(10, method)

    assert statement.format() == original
    assert statement.get_limit_value() is None


@pytest.mark.parametrize(
    "kql, expected",
    [
        ("StormEvents | take 10", 10),
        ("StormEvents | limit 20", 20),
        ("StormEvents | where State == 'FL' | summarize count()", None),
        ("StormEvents | where name has 'limit 10'", None),
        ("AnotherTable | take 5", 5),
        ("datatable(x:int) [1, 2, 3] | take 100", 100),
        (
            """
    Table1 | where msg contains 'abc;xyz'
           | limit 5
    """,
            5,
        ),
        ("table | take five", None),
    ],
)
def test_get_kql_limit_value(kql: str, expected: str) -> None:
    assert KustoKQLStatement(kql, "kustokql").get_limit_value() == expected


@pytest.mark.parametrize(
    "sql, engine, limit, method, expected",
    [
        (
            "SELECT * FROM t",
            "postgresql",
            10,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM t\nLIMIT 10",
        ),
        (
            "SELECT * FROM t LIMIT 1000",
            "postgresql",
            10,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM t\nLIMIT 10",
        ),
        (
            "SELECT * FROM t",
            "mssql",
            10,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 10\n  *\nFROM t",
        ),
        (
            "SELECT * FROM t",
            "teradatasql",
            10,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 10\n  *\nFROM t",
        ),
        (
            "SELECT * FROM t",
            "oracle",
            10,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM t\nFETCH FIRST 10 ROWS ONLY",
        ),
        (
            "SELECT * FROM t",
            "db2",
            10,
            LimitMethod.WRAP_SQL,
            "SELECT\n  *\nFROM (\n  SELECT\n    *\n  FROM t\n)\nLIMIT 10",
        ),
        (
            "SEL TOP 1000 * FROM My_table",
            "teradatasql",
            100,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 100\n  *\nFROM My_table",
        ),
        (
            "SEL TOP 1000 * FROM My_table;",
            "teradatasql",
            100,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 100\n  *\nFROM My_table",
        ),
        (
            "SEL TOP 1000 * FROM My_table;",
            "teradatasql",
            1000,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 1000\n  *\nFROM My_table",
        ),
        (
            "SELECT TOP 1000 * FROM My_table;",
            "teradatasql",
            100,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 100\n  *\nFROM My_table",
        ),
        (
            "SELECT TOP 1000 * FROM My_table;",
            "teradatasql",
            10000,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 10000\n  *\nFROM My_table",
        ),
        (
            "SELECT TOP 1000 * FROM My_table",
            "mssql",
            100,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 100\n  *\nFROM My_table",
        ),
        (
            "SELECT TOP 1000 * FROM My_table;",
            "mssql",
            100,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 100\n  *\nFROM My_table",
        ),
        (
            "SELECT TOP 1000 * FROM My_table;",
            "mssql",
            10000,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 10000\n  *\nFROM My_table",
        ),
        (
            "SELECT TOP 1000 * FROM My_table;",
            "mssql",
            1000,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 1000\n  *\nFROM My_table",
        ),
        (
            """
with abc as (select * from test union select * from test1)
select TOP 100 * from currency
            """,
            "mssql",
            1000,
            LimitMethod.FORCE_LIMIT,
            """
WITH abc AS (
  SELECT
    *
  FROM test
  UNION
  SELECT
    *
  FROM test1
)
SELECT
TOP 1000
  *
FROM currency
            """.strip(),
        ),
        (
            "SELECT DISTINCT x from tbl",
            "mssql",
            100,
            LimitMethod.FORCE_LIMIT,
            "SELECT DISTINCT\nTOP 100\n  x\nFROM tbl",
        ),
        (
            "SELECT 1 as cnt",
            "mssql",
            10,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 10\n  1 AS cnt",
        ),
        (
            "select TOP 1000 * from abc where id=1",
            "mssql",
            10,
            LimitMethod.FORCE_LIMIT,
            "SELECT\nTOP 10\n  *\nFROM abc\nWHERE\n  id = 1",
        ),
        (
            "SELECT * FROM birth_names -- SOME COMMENT",
            "postgresql",
            1000,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM birth_names /* SOME COMMENT */\nLIMIT 1000",
        ),
        (
            "SELECT * FROM birth_names -- SOME COMMENT WITH LIMIT 555",
            "postgresql",
            1000,
            LimitMethod.FORCE_LIMIT,
            """
SELECT
  *
FROM birth_names /* SOME COMMENT WITH LIMIT 555 */
LIMIT 1000
            """.strip(),
        ),
        (
            "SELECT * FROM birth_names LIMIT 555",
            "postgresql",
            1000,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM birth_names\nLIMIT 1000",
        ),
        (
            "SELECT * FROM birth_names LIMIT 555",
            "postgresql",
            1000,
            LimitMethod.FETCH_MANY,
            "SELECT\n  *\nFROM birth_names\nLIMIT 555",
        ),
        # A ClickHouse `LIMIT ... BY` shares the `limit`/`offset` slot with the
        # row limit, so `FORCE_LIMIT` wraps instead of overwriting it.
        (
            "SELECT * FROM limit_by ORDER BY id, val LIMIT 2 BY id",
            "clickhouse",
            1001,
            LimitMethod.FORCE_LIMIT,
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM limit_by
  ORDER BY
    id,
    val
  LIMIT 2 BY id
)
LIMIT 1001
            """.strip(),
        ),
        (
            "SELECT * FROM limit_by ORDER BY id, val LIMIT 2 BY id, val",
            "clickhouse",
            1001,
            LimitMethod.FORCE_LIMIT,
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM limit_by
  ORDER BY
    id,
    val
  LIMIT 2 BY id, val
)
LIMIT 1001
            """.strip(),
        ),
        # For `LIMIT n OFFSET m BY x` sqlglot hangs the `BY` columns off the
        # `Offset` node instead, so the `limit` arg alone doesn't reveal them.
        (
            "SELECT * FROM limit_by ORDER BY id, val LIMIT 2 OFFSET 1 BY id",
            "clickhouse",
            1001,
            LimitMethod.FORCE_LIMIT,
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM limit_by
  ORDER BY
    id,
    val
  LIMIT 2
  OFFSET 1 BY id
)
LIMIT 1001
            """.strip(),
        ),
        (
            "SELECT * FROM limit_by ORDER BY id, val LIMIT 1, 2 BY id",
            "clickhouse",
            1001,
            LimitMethod.FORCE_LIMIT,
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM limit_by
  ORDER BY
    id,
    val
  LIMIT 2
  OFFSET 1 BY id
)
LIMIT 1001
            """.strip(),
        ),
        # `WITH TOTALS` rides into the subquery untouched: ClickHouse keeps
        # emitting the totals block for a wrapped query, so the cap really is
        # the only thing the rewrite adds.
        (
            "SELECT id, count() AS c FROM limit_by "
            "GROUP BY id WITH TOTALS ORDER BY id LIMIT 2 BY id",
            "clickhouse",
            1001,
            LimitMethod.FORCE_LIMIT,
            """
SELECT
  *
FROM (
  SELECT
    id,
    count() AS c
  FROM limit_by
  GROUP BY
    id
  WITH TOTALS
  ORDER BY
    id
  LIMIT 2 BY id
)
LIMIT 1001
            """.strip(),
        ),
        # `SETTINGS` and `FORMAT` do not survive a demotion into the subquery,
        # so they move up onto the wrapper instead.
        (
            "SELECT * FROM limit_by ORDER BY id LIMIT 2 BY id "
            "SETTINGS extremes = 1 FORMAT JSONCompact",
            "clickhouse",
            1001,
            LimitMethod.FORCE_LIMIT,
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM limit_by
  ORDER BY
    id
  LIMIT 2 BY id
)
LIMIT 1001
SETTINGS extremes = 1
FORMAT JSONCompact
            """.strip(),
        ),
        # A ClickHouse limit without a `BY` still takes the in-place path.
        (
            "SELECT * FROM t ORDER BY c LIMIT 555",
            "clickhouse",
            1001,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM t\nORDER BY\n  c\nLIMIT 1001",
        ),
        (
            "SELECT * FROM t LIMIT 5 OFFSET 3",
            "clickhouse",
            1001,
            LimitMethod.FORCE_LIMIT,
            "SELECT\n  *\nFROM t\nLIMIT 1001\nOFFSET 3",
        ),
    ],
)
def test_set_limit_value(
    sql: str,
    engine: str,
    limit: int,
    method: LimitMethod,
    expected: str,
) -> None:
    statement = SQLStatement(sql, engine)
    statement.set_limit_value(limit, method)
    assert statement.format() == expected


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            "SELECT 1 AS col1 FROM dual",
            """
SELECT
  *
FROM (
  SELECT
    1 AS col1
  FROM dual
)
WHERE
  ROWNUM <= 11
            """.strip(),
        ),
        # The ordering stays inside, so `ROWNUM` numbers the sorted rows.
        (
            "SELECT n FROM t ORDER BY n DESC FETCH FIRST 5 ROWS ONLY",
            """
SELECT
  *
FROM (
  SELECT
    n
  FROM t
  ORDER BY
    n DESC
  FETCH FIRST 5 ROWS ONLY
)
WHERE
  ROWNUM <= 11
            """.strip(),
        ),
        (
            "WITH c AS (SELECT n FROM t) SELECT n FROM c ORDER BY n",
            """
WITH c AS (
  SELECT
    n
  FROM t
)
SELECT
  *
FROM (
  SELECT
    n
  FROM c
  ORDER BY
    n
)
WHERE
  ROWNUM <= 11
            """.strip(),
        ),
        (
            "SELECT n FROM t UNION ALL SELECT n FROM u",
            """
SELECT
  *
FROM (
  SELECT
    n
  FROM t
  UNION ALL
  SELECT
    n
  FROM u
)
WHERE
  ROWNUM <= 11
            """.strip(),
        ),
    ],
)
def test_set_limit_value_oracle_rownum(sql: str, expected: str) -> None:
    """
    Oracle before 12c has no `FETCH FIRST`, so the cap is a `ROWNUM` filter.
    """
    statement = SQLStatement(sql, "oracle")
    statement.set_limit_value(11, LimitMethod.WRAP_ROWNUM)
    assert statement.format() == expected
    assert statement.get_limit_value() == 11


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT a.n, b.n FROM a JOIN b ON a.n = b.n", ["n", "n_2"]),
        ("SELECT a.n, b.N, n_2 FROM t", ["n", "N_3", "n_2"]),
        ("SELECT a.n AS v, b.n AS v, c.n AS V FROM t", ["v", "v_2", "V_3"]),
        # Quoted names are case-sensitive, unquoted ones are not.
        ('SELECT 1 AS "x", 2 AS "x", 3 AS x FROM dual', ["x", "x_2", "x"]),
        ("(SELECT a.n, b.n FROM a, b)", ["n", "n_2"]),
        # A set operation takes its names from its leftmost query.
        ("SELECT a.n, b.n FROM a, b UNION ALL SELECT 1, 1 FROM dual", ["n", "n_2"]),
        # Legacy Oracle caps names at 30 bytes, suffix included.
        (
            "SELECT a.cccccccccccccccccccccccccccccc, "
            "b.cccccccccccccccccccccccccccccc FROM a, b",
            ["c" * 30, "c" * 28 + "_2"],
        ),
        # The limit is in bytes: "ç" takes two, so the stem keeps 14 of them.
        (
            "SELECT a.ççççççççççççççç, b.ççççççççççççççç FROM a, b",
            ["ç" * 15, "ç" * 14 + "_2"],
        ),
        ("SELECT n FROM t", ["n"]),
    ],
)
def test_set_limit_value_oracle_rownum_renames_duplicates(
    sql: str, expected: list[str]
) -> None:
    """
    Oracle rejects a wrapped query with repeated output names (ORA-00918).
    """
    statement = SQLStatement(sql, "oracle")
    statement.set_limit_value(11, LimitMethod.WRAP_ROWNUM)

    inner = statement._parsed.args["from_"].this.this
    while isinstance(inner, (exp.SetOperation, exp.Subquery)):
        inner = inner.this
    assert [projection.alias_or_name for projection in inner.expressions] == expected


def test_set_limit_value_oracle_rownum_keeps_unnamed_projections() -> None:
    """
    Star projections and unnamed expressions have no name to make unique.
    """
    statement = SQLStatement("SELECT a.*, b.*, 1 + 1, 1 + 1 FROM a, b", "oracle")
    statement.set_limit_value(11, LimitMethod.WRAP_ROWNUM)
    assert statement.format(comments=False) == (
        "SELECT\n  *\nFROM (\n  SELECT\n    a.*,\n    b.*,\n    1 + 1,\n"
        "    1 + 1\n  FROM a, b\n)\nWHERE\n  ROWNUM <= 11"
    )


def test_deduplicate_oracle_output_names_ignores_non_select() -> None:
    """
    Only a `SELECT` list has output names to rename.
    """
    from superset.sql.parse import _deduplicate_oracle_output_names

    values = parse_one("VALUES (1, 1)", dialect="postgres")
    _deduplicate_oracle_output_names(values)
    assert values.sql() == "VALUES (1, 1)"


@pytest.mark.parametrize(
    "condition, expected",
    [
        ("x = 1", ["x = 1"]),
        ("x = 1 AND y = 2", ["x = 1", "y = 2"]),
        ("x = 1 AND y = 2 AND z = 3", ["x = 1", "y = 2", "z = 3"]),
        # A nested `AND` grouped in parentheses is still unwrapped, on
        # either side of the chain.
        ("x = 1 AND (y = 2 AND z = 3)", ["x = 1", "y = 2", "z = 3"]),
        ("(x = 1 AND y = 2) AND z = 3", ["x = 1", "y = 2", "z = 3"]),
        ("(x = 1 AND (y = 2 AND z = 3))", ["x = 1", "y = 2", "z = 3"]),
        # An `OR` is a leaf, not a chain to look through.
        ("x = 1 OR y = 2", ["x = 1 OR y = 2"]),
        ("x = 1 AND (y = 2 OR z = 3)", ["x = 1", "y = 2 OR z = 3"]),
    ],
)
def test_flatten_and(condition: str, expected: list[str]) -> None:
    """
    `_flatten_and` returns every `AND`-ed leaf, regardless of grouping.
    """
    from superset.sql.parse import _flatten_and

    parsed = parse_one(f"SELECT * FROM t WHERE {condition}", dialect="oracle")  # noqa: S608
    leaves = _flatten_and(parsed.args["where"].this)
    assert [leaf.sql() for leaf in leaves] == expected


def test_flatten_and_deep_chain_does_not_recurse() -> None:
    """
    A parenthesized `AND` chain deeper than the recursion limit is flattened
    iteratively, returning every leaf in order.
    """
    import sys

    from superset.sql.parse import _flatten_and

    depth = sys.getrecursionlimit() + 100
    leaves = [
        exp.EQ(this=exp.column(f"c{i}"), expression=exp.Literal.number(i))
        for i in range(depth)
    ]
    chain: exp.Expression = leaves[0]
    for leaf in leaves[1:]:
        chain = exp.Paren(this=exp.And(this=chain, expression=leaf))

    assert _flatten_and(chain) == leaves


@pytest.mark.parametrize(
    "sql, limit, expected",
    [
        ("SELECT n FROM t", 10, 10),
        ("SELECT n FROM t WHERE ROWNUM <= 5", 10, 5),
        ("SELECT n FROM t WHERE ROWNUM <= 50", 10, 10),
        ("SELECT n FROM t WHERE x = 1 AND (y = 2 AND ROWNUM <= 5)", 10, 5),
        ("SELECT n FROM t WHERE (ROWNUM <= 5 AND y = 2) AND x = 1", 10, 5),
        ("SELECT * FROM (SELECT n FROM t) WHERE ROWNUM <= 11", 11, 11),
    ],
)
def test_cap_limit_value_oracle_rownum(sql: str, limit: int, expected: int) -> None:
    """
    A `ROWNUM` cap keeps a smaller `ROWNUM` filter and isn't stacked on itself.
    """
    statement = SQLStatement(sql, "oracle")
    statement.cap_limit_value(limit, LimitMethod.WRAP_ROWNUM)
    assert statement.get_limit_value() == expected
    if expected < limit or sql.startswith("SELECT * FROM ("):
        assert statement.format() == SQLStatement(sql, "oracle").format()


@pytest.mark.parametrize("engine", ["clickhouse", "clickhousedb"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM limit_by ORDER BY id, val LIMIT 2 BY id",
        "SELECT * FROM limit_by ORDER BY id, val LIMIT 2 BY id, val",
        "SELECT * FROM limit_by ORDER BY id, val LIMIT 2 OFFSET 1 BY id",
        "SELECT * FROM limit_by ORDER BY id, val LIMIT 1, 2 BY id",
    ],
)
def test_set_limit_value_preserves_clickhouse_limit_by(sql: str, engine: str) -> None:
    """
    A row limit must not cannibalize a ClickHouse ``LIMIT ... BY``.

    ``LIMIT 2 BY id`` keeps 2 rows *per id*; ``FORCE_LIMIT`` used to build a
    fresh ``Limit`` node over ``args["limit"]``, dropping the ``BY`` columns and
    turning the query into a flat ``LIMIT 1001`` -- a different result set, with
    no error to hint at it. ``get_limit_value()`` reported the per-group 2 as a
    row cap on top of that, so ``_set_query_limit()`` clamped the query to 2 rows.

    The cap can't simply be appended next to the ``BY`` either: sqlglot cannot
    parse ClickHouse's own ``LIMIT n BY x LIMIT m`` ("Found multiple 'LIMIT'
    clauses"), so the result would not survive a reparse. Wrapping the query is
    what keeps both the grouping and the cap.
    """
    statement = SQLStatement(sql, engine)
    assert statement.get_limit_value() is None

    statement.set_limit_value(1001, LimitMethod.FORCE_LIMIT)
    limited = statement.format()

    assert "BY id" in limited
    assert limited.endswith("LIMIT 1001")
    # The rewrite has to be valid ClickHouse, not just valid-looking.
    assert SQLStatement(limited, engine).format() == limited


def test_set_limit_value_keeps_clickhouse_top_level_modifiers() -> None:
    """
    The wrap must not demote clauses that only work at the top level.

    ClickHouse rejects `FORMAT` inside a subquery outright, and a `SETTINGS`
    attached to a subquery binds to that subquery alone -- top-level-only
    settings such as ``extremes`` would silently stop applying. Both therefore
    move onto the wrapper, which is where the original query had them.

    The row-producing modifiers are left alone, because ClickHouse honors them
    inside a `FROM` subquery: a wrapped `WITH TOTALS` query still emits its
    totals block, and `WITH ROLLUP`/`WITH CUBE` still emit their extra rows.
    Hoisting those would change the result rather than preserve it.
    """
    statement = SQLStatement(
        "SELECT id, count() AS c FROM limit_by "
        "GROUP BY id WITH TOTALS ORDER BY id LIMIT 2 BY id "
        "SETTINGS extremes = 1 FORMAT JSONCompact",
        "clickhouse",
    )
    statement.set_limit_value(1001, LimitMethod.FORCE_LIMIT)
    limited = statement.format()

    assert limited.endswith("LIMIT 1001\nSETTINGS extremes = 1\nFORMAT JSONCompact")
    # `WITH TOTALS` stays with the aggregation it belongs to.
    assert "WITH TOTALS\n" in limited.split("LIMIT 2 BY id")[0]
    assert SQLStatement(limited, "clickhouse").format() == limited


@pytest.mark.parametrize("engine", ["db2", "hana"])
@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "WITH cte AS (SELECT 1 AS x) SELECT * FROM cte",
            "WITH cte AS (\n  SELECT\n    1 AS x\n)\n"
            "SELECT\n  *\nFROM (\n  SELECT\n    *\n  FROM cte\n)\nLIMIT 10",
        ),
        (
            "WITH cte AS (SELECT 1 AS x) SELECT * FROM cte UNION ALL SELECT 2 AS x",
            "WITH cte AS (\n  SELECT\n    1 AS x\n)\n"
            "SELECT\n  *\nFROM (\n  SELECT\n    *\n  FROM cte\n"
            "  UNION ALL\n  SELECT\n    2 AS x\n)\nLIMIT 10",
        ),
        (
            "WITH RECURSIVE cte AS (SELECT 1 AS x) SELECT * FROM cte",
            "WITH RECURSIVE cte AS (\n  SELECT\n    1 AS x\n)\n"
            "SELECT\n  *\nFROM (\n  SELECT\n    *\n  FROM cte\n)\nLIMIT 10",
        ),
    ],
)
def test_set_limit_value_wrap_sql_hoists_cte(
    sql: str, engine: str, expected: str
) -> None:
    """Keep CTEs at statement level rather than inside the wrapped derived table."""
    statement = SQLStatement(sql, engine)
    statement.set_limit_value(10, LimitMethod.WRAP_SQL)

    assert statement.format() == expected


def test_set_limit_value_clickhouse_limit_by_hoists_cte() -> None:
    """Hoist CTEs alongside ClickHouse top-level modifiers when wrapping LIMIT BY."""
    statement = SQLStatement(
        "WITH cte AS (SELECT 1 AS id, 2 AS v) "
        "SELECT id, v FROM cte ORDER BY id LIMIT 2 BY id "
        "SETTINGS extremes = 1 FORMAT JSONCompact",
        "clickhouse",
    )
    statement.set_limit_value(1001, LimitMethod.FORCE_LIMIT)
    limited = statement.format()

    assert limited.startswith("WITH cte AS (")
    assert limited.endswith("LIMIT 1001\nSETTINGS extremes = 1\nFORMAT JSONCompact")
    assert "LIMIT 2 BY id" in limited
    assert SQLStatement(limited, "clickhouse").format() == limited


@pytest.mark.parametrize(
    "engine", ["clickhouse", "clickhousedb", "postgresql", "mysql"]
)
def test_set_limit_value_without_limit_by_stays_in_place(engine: str) -> None:
    """
    Queries with no ``LIMIT ... BY`` keep the cheaper in-place rewrite.

    The wrap is reserved for the ``LIMIT ... BY`` case; everything else -- every
    non-ClickHouse dialect, and ClickHouse's own plain ``LIMIT`` -- must still
    have its limit replaced without gaining a subquery.
    """
    statement = SQLStatement("SELECT * FROM t ORDER BY c LIMIT 555", engine)
    statement.set_limit_value(1001, LimitMethod.FORCE_LIMIT)
    assert statement.format() == "SELECT\n  *\nFROM t\nORDER BY\n  c\nLIMIT 1001"


@pytest.mark.parametrize(
    "method",
    [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL],
)
@pytest.mark.parametrize(
    "engine",
    [
        # Engines whose sqlglot dialect parses `SHOW` into a real `exp.Show`
        # node (as opposed to falling back to an opaque `exp.Command`, which
        # doesn't expose a `limit` arg and so was never affected by this bug).
        "starrocks",
        "mysql",
        "snowflake",
    ],
)
@pytest.mark.parametrize(
    "sql",
    [
        "SHOW TABLES",
        "SHOW DATABASES",
        "SHOW CREATE TABLE test.will_test1",
    ],
)
def test_set_limit_value_leaves_show_statements_unchanged(
    sql: str, engine: str, method: LimitMethod
) -> None:
    """
    Regression for #36939: no limit method may touch ``SHOW`` statements.

    ``SHOW`` statements have no `LIMIT` clause in sqlglot's expression tree,
    so forcing one via ``args["limit"]`` doesn't reject cleanly, it produces
    a malformed statement with two ``LIMIT`` keywords (one from a stray
    rendering of the bare ``Limit`` expression, one from the forced value).
    StarRocks (and presumably other engines) reject that outright: "Getting
    syntax error ... Unexpected input 'LIMIT'". The statement should be
    left untouched instead, matching how ``SELECT`` statements without a
    scannable row source aren't force-limited either.

    ``WRAP_SQL`` is wrong on a ``SHOW`` for the same reason but fails more
    quietly, rewriting it as ``SELECT * FROM (SHOW DATABASES)``, so both
    methods are covered here.

    Covers multiple engines, not just StarRocks: the fix guards on the AST
    node category (``exp.Query``), not the dialect, so any engine whose
    sqlglot dialect parses ``SHOW`` into a real ``Show`` node (e.g. MySQL,
    Snowflake) is equally exposed and must be equally protected.
    """
    statement = SQLStatement(sql, engine)
    original = statement.format()
    statement.set_limit_value(1000, method)
    assert statement.format() == original
    assert "LIMIT" not in statement.format()


@pytest.mark.parametrize(
    "sql, expected_catalog, expected_db",
    [
        ("SHOW TABLES IN catalog_1.schema_a", "catalog_1", "schema_a"),
        ("SHOW TABLES FROM catalog_1.schema_a", "catalog_1", "schema_a"),
        ("SHOW TABLES IN schema_a", None, "schema_a"),
        ("SHOW TABLES FROM schema_a", None, "schema_a"),
        ("SHOW DATABASES IN catalog_1", None, "catalog_1"),
    ],
)
def test_show_tables_in_catalog_qualified_schema(
    sql: str, expected_catalog: str | None, expected_db: str
) -> None:
    """
    StarRocks supports a catalog-qualified schema reference in
    ``SHOW TABLES/DATABASES FROM|IN <schema>``, e.g.
    ``SHOW TABLES IN catalog.schema``, which sqlglot's MySQL-derived parser
    doesn't support: the schema is parsed with ``_parse_id_var()``, which only
    ever consumes a single identifier, leaving the ``.schema`` part dangling
    and rejected as an unexpected token. The ``superset.sql.dialects.StarRocks``
    override reparses the schema with ``_parse_table_parts(is_db_reference=True)``
    so a dotted ``catalog.schema`` (or a plain schema) both parse correctly.
    """
    show = SQLStatement(sql, "starrocks")._parsed
    assert isinstance(show, exp.Show)

    db = show.args.get("db")
    assert isinstance(db, exp.Table)
    catalog = db.args.get("catalog")
    assert (catalog.name if catalog else None) == expected_catalog
    assert db.args.get("db").name == expected_db


def test_show_binlog_events_in_log_name_still_parses() -> None:
    """
    Regression guard: the override must not break the pre-existing meaning of
    ``IN`` for ``SHOW BINLOG/RELAYLOG EVENTS IN 'log_name'``, where ``IN``
    introduces a string log name rather than a schema reference.
    """
    show = SQLStatement(
        "SHOW BINLOG EVENTS IN 'log.000001' FROM 4", "starrocks"
    )._parsed
    assert isinstance(show, exp.Show)
    assert show.args.get("log").name == "log.000001"
    assert show.args.get("position").name == "4"


@pytest.mark.parametrize(
    "sql",
    [
        # Admin / cluster / job-control statements sqlglot's MySQL-derived
        # grammar has no dedicated handling for, so it used to try (and
        # fail) to read the head keyword as a generic expression.
        'ADMIN SET FRONTEND CONFIG ("disable_balance" = "true")',
        'ADMIN CHECK TABLET (10000, 10001) PROPERTIES("type" = "consistency")',
        "ADMIN REPAIR TABLE tbl1 PARTITION (p1, p2)",
        "BACKUP SNAPSHOT example_db.snapshot_label1 TO example_repo "
        'PROPERTIES ("type" = "full")',
        "RESTORE SNAPSHOT example_db.snapshot_label1 FROM example_repo "
        'ON (backup_tbl) PROPERTIES("backup_timestamp"="2018-05-04-16-45-08")',
        "RECOVER DATABASE example_db",
        "RECOVER TABLE example_db.example_tbl",
        "RECOVER PARTITION p1 FROM example_tbl",
        "CANCEL BACKUP FROM example_db",
        "CANCEL RESTORE FROM example_db",
        'CANCEL LOAD WHERE LABEL = "example_label"',
        'CANCEL EXPORT WHERE queryid = "921d8f80-7c9d-11eb-9342-acde48001121"',
        "CANCEL ALTER TABLE COLUMN FROM example_db.my_table",
        'EXPORT TABLE testTbl TO "hdfs://h:9000/a/b/c/testTbl_" WITH BROKER',
        "PAUSE ROUTINE LOAD FOR example_db.example_tbl1_ordertest1",
        "RESUME ROUTINE LOAD FOR example_db.example_tbl1_ordertest1",
        "STOP ROUTINE LOAD FOR example_db.example_tbl1_ordertest1",
        "SUBMIT TASK etl0 AS CREATE TABLE tbl1 AS SELECT * FROM src_tbl",
        "SUBMIT TASK AS INSERT OVERWRITE tbl2 SELECT * FROM src_tbl",
        "DEALLOCATE PREPARE select_by_id_stmt",
        # StarRocks blacklist management. sqlglot tokenizes these multi-word
        # heads as a single COMMAND token.
        'ADD SQLBLACKLIST "select count(*) from .+"',
        "DELETE SQLBLACKLIST 3, 4",
        "ADD BACKEND BLACKLIST 10001",
        "DELETE BACKEND BLACKLIST 10001",
        "ADD COMPUTE NODE BLACKLIST 10005",
        # Ordinary ADD/DELETE must be unaffected by the blacklist commands.
        "ALTER TABLE t ADD COLUMN c INT",
        "DELETE FROM my_table WHERE k1 = 3",
        # TRANSLATE TRINO translates a Trino SELECT into StarRocks SQL; sqlglot
        # tokenizes the two-word head as a COMMAND.
        "TRANSLATE TRINO SELECT 1",
        "TRANSLATE TRINO SELECT id, name FROM products WHERE category = 'Electronics'",
        # Ordinary use of the scalar function must be unaffected.
        "SELECT TRANSLATE(col, 'a', 'b') FROM t",
    ],
)
def test_starrocks_admin_and_job_control_statements_parse(sql: str) -> None:
    SQLStatement(sql, "starrocks")


@pytest.mark.parametrize(
    "sql",
    [
        "KILL ANALYZE 266030",
        "KILL QUERY 5",
        "KILL 20",
        "REFRESH DICTIONARY dict_obj",
        "REFRESH CONNECTIONS",
        "REFRESH MATERIALIZED VIEW lo_mv1",
        "REFRESH MATERIALIZED VIEW lo_mv1 FORCE",
        'REFRESH MATERIALIZED VIEW lo_mv1 PARTITION START ("2020-02-01") '
        'END ("2020-03-01") FORCE',
        "REFRESH MATERIALIZED VIEW lo_mv1 WITH SYNC MODE",
        "CANCEL REFRESH MATERIALIZED VIEW lo_mv1",
        "CANCEL REFRESH MATERIALIZED VIEW lo_mv1 FORCE",
        "CANCEL REFRESH DICTIONARY dict_obj",
        "SHOW CREATE FUNCTION default_db.python_add(BIGINT)",
        "SHOW CREATE FUNCTION default_db.python_add",
        "CREATE MATERIALIZED VIEW lo_mv3 DISTRIBUTED BY HASH(`lo_orderkey`) "
        "REFRESH SCHEDULE START ('2023-07-01 10:00:00') EVERY (INTERVAL 1 DAY) "
        "AS SELECT lo_orderkey FROM lineorder",
        "SHOW COLUMNS FROM t1",
        "REFRESH TABLE t1",
        "SHOW PROFILE",
        # No REFRESH kind keyword matches; falls back to an opaque Command
        # rather than raising.
        "REFRESH foo",
        # No START/EVERY schedule at all.
        "CREATE MATERIALIZED VIEW mv1 DISTRIBUTED BY HASH(x) REFRESH MANUAL "
        "AS SELECT x FROM t",
        # Existing forms these overrides must not regress.
        "REFRESH EXTERNAL TABLE t1",
        # REFRESH EXTERNAL TABLE / TABLE's own PARTITION(...) clause -- using
        # `_parse_table_parts` unconditionally for the target would raise
        # before this clause is ever reached.
        "REFRESH EXTERNAL TABLE hudi1 PARTITION('date=2022-12-20', 'date=2022-12-21')",
        "REFRESH TABLE t1 PARTITION('p1')",
        "CREATE MATERIALIZED VIEW lo_mv1 DISTRIBUTED BY HASH(`lo_orderkey`) "
        "REFRESH ASYNC START ('2023-07-01 10:00:00') EVERY (INTERVAL 1 DAY) "
        "AS SELECT lo_orderkey FROM lineorder",
    ],
)
def test_starrocks_kill_refresh_show_create_function_parse(sql: str) -> None:
    SQLStatement(sql, "starrocks")


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        # `this` is a placeholder Var required by the base Refresh expression,
        # not a real target name; the generic REFRESH {kind} {this} rendering
        # would otherwise duplicate the word.
        ("REFRESH CONNECTIONS", "REFRESH CONNECTIONS"),
        # A standalone ALTER TABLE ADD ROLLUP action's own "ADD ROLLUP"
        # keywords live on the RollupIndex node, not on the enclosing ALTER.
        (
            "ALTER TABLE db.tbl ADD ROLLUP r1(col1, col2) FROM r0",
            "ALTER TABLE db.tbl\nADD ROLLUP r1(col1, col2) FROM r0",
        ),
        # Dual-bound `VALUES [(...), (...))` range partition must round-trip
        # as the same half-open bound, not collapse into a single-bound
        # `VALUES LESS THAN (...)` partition with a different meaning.
        (
            "CREATE TABLE t(k1 INT) PARTITION BY RANGE (k1) "
            "(PARTITION p1 VALUES [('2021-01-01'), ('2021-01-31'))) "
            "DISTRIBUTED BY HASH(k1)",
            "CREATE TABLE t (\n  k1 INT\n)\n"
            "PARTITION BY RANGE (k1) (PARTITION p1 VALUES "
            "[('2021-01-01'), ('2021-01-31')))\n"
            "DISTRIBUTED BY HASH (\n  k1\n)",
        ),
        # StarRocks' single-argument INTERVAL form must round-trip with the
        # INTERVAL keyword, not the generic positional Func rendering.
        (
            "CREATE TABLE t(dt DATETIME) PARTITION BY time_slice(dt, INTERVAL 7 day) "
            "DISTRIBUTED BY HASH(dt)",
            "CREATE TABLE t (\n  dt DATETIME\n)\n"
            "PARTITION BY TIME_SLICE(dt, INTERVAL '7' DAY)\n"
            "DISTRIBUTED BY HASH (\n  dt\n)",
        ),
        # The 3-argument boundary form, and the non-CONNECTIONS/non-dual-bound/
        # non-ALTER-action fallback paths of each override above, must keep
        # deferring to the base StarRocks generator rather than always taking
        # the specialized branch.
        (
            "CREATE TABLE t(dt DATETIME) "
            "PARTITION BY TIME_SLICE(dt, INTERVAL 7 DAY, FLOOR) "
            "DISTRIBUTED BY HASH(dt)",
            "CREATE TABLE t (\n  dt DATETIME\n)\n"
            "PARTITION BY TIME_SLICE(dt, INTERVAL '7' DAY, FLOOR)\n"
            "DISTRIBUTED BY HASH (\n  dt\n)",
        ),
        ("REFRESH TABLE t1", "REFRESH TABLE t1"),
        ("REFRESH DICTIONARY dict_obj", "REFRESH DICTIONARY dict_obj"),
        (
            "CREATE TABLE t (k1 INT, k2 INT) DUPLICATE KEY (k1) "
            "DISTRIBUTED BY HASH (k1) ROLLUP (r1 (k1) FROM t)",
            "CREATE TABLE t (\n  k1 INT,\n  k2 INT\n)\n"
            "DUPLICATE KEY (k1)\n"
            "DISTRIBUTED BY HASH (\n  k1\n)\n"
            "ROLLUP (r1(k1) FROM t)",
        ),
        (
            "CREATE TABLE t(k1 INT) PARTITION BY RANGE (k1) "
            '(PARTITION p1 VALUES LESS THAN ("10")) DISTRIBUTED BY HASH(k1)',
            "CREATE TABLE t (\n  k1 INT\n)\n"
            "PARTITION BY RANGE (k1) (PARTITION p1 VALUES LESS THAN ('10'))\n"
            "DISTRIBUTED BY HASH (\n  k1\n)",
        ),
        # REFRESH MATERIALIZED VIEW's FORCE / PARTITION START(...) END(...) /
        # WITH {SYNC|ASYNC} MODE clauses must round-trip, not vanish --
        # `format()` is what SQL Lab actually sends to the database.
        (
            "REFRESH MATERIALIZED VIEW lo_mv1 FORCE",
            "REFRESH MATERIALIZED VIEW lo_mv1 FORCE",
        ),
        (
            "REFRESH MATERIALIZED VIEW lo_mv1 PARTITION START ('2020-02-01') "
            "END ('2020-03-01')",
            "REFRESH MATERIALIZED VIEW lo_mv1 PARTITION START ('2020-02-01') "
            "END ('2020-03-01')",
        ),
        # FORCE is accepted either right after the view name or after the
        # PARTITION clause; it always renders after PARTITION.
        (
            "REFRESH MATERIALIZED VIEW lo_mv1 FORCE PARTITION START ('2020-02-01') "
            "END ('2020-03-01')",
            "REFRESH MATERIALIZED VIEW lo_mv1 PARTITION START ('2020-02-01') "
            "END ('2020-03-01') FORCE",
        ),
        (
            "REFRESH MATERIALIZED VIEW lo_mv1 PARTITION START ('2020-02-01') "
            "END ('2020-03-01') FORCE",
            "REFRESH MATERIALIZED VIEW lo_mv1 PARTITION START ('2020-02-01') "
            "END ('2020-03-01') FORCE",
        ),
        (
            "REFRESH MATERIALIZED VIEW lo_mv1 WITH SYNC MODE",
            "REFRESH MATERIALIZED VIEW lo_mv1 WITH SYNC MODE",
        ),
        (
            "REFRESH MATERIALIZED VIEW lo_mv1 WITH ASYNC MODE",
            "REFRESH MATERIALIZED VIEW lo_mv1 WITH ASYNC MODE",
        ),
    ],
)
def test_starrocks_generator_round_trip(sql: str, expected: str) -> None:
    # SQL Lab regenerates SQL from this AST via `format()` for every
    # statement it executes (see `build_statement_blocks` in
    # `superset/sql/execution/executor.py`), so an incorrect round-trip here
    # would send malformed or semantically wrong SQL to the database.
    assert SQLStatement(sql, "starrocks").format() == expected


@pytest.mark.parametrize(
    "sql",
    [
        # Aggregate/unique-key column agg-function suffix.
        "CREATE TABLE t(k1 INT, v2 INT SUM) AGGREGATE KEY(k1) DISTRIBUTED BY HASH(k1)",
        'CREATE TABLE t(k1 INT, v2 INT REPLACE_IF_NOT_NULL DEFAULT "10") '
        "AGGREGATE KEY(k1) DISTRIBUTED BY HASH(k1)",
        # Generated columns without the parenthesized `AS (expr)` form.
        "CREATE TABLE t1(id INT, newcol1 INT AS id + 1)",
        "CREATE TABLE test_tbl1(id INT NOT NULL, data_array ARRAY<int> NOT NULL, "
        "newcol1 DOUBLE AS array_avg(data_array)) PRIMARY KEY (id) "
        "DISTRIBUTED BY HASH(id)",
        "CREATE TABLE t1(id INT, newcol1 INT AS (id + 1))",  # existing form
        # Bare, unnamed inline KEY constraint (a primary/duplicate key marker
        # with no name or column list is also accepted; see the CONSTRAINT_
        # PARSERS override below).
        "CREATE TABLE t (k1 INT, KEY (k1))",
        # Named inline KEY index def (an alias for INDEX with no leading
        # keyword), which routes through the same override's identifier-then-
        # column-list branch rather than the immediate "(" branch above.
        "CREATE TABLE t (k1 INT, KEY idx_name (k1))",
        # GIN/NGRAM full-text index with an inline properties list.
        "CREATE TABLE t(k1 INT, INDEX idx (k1) USING GIN ('parser' = 'english')) "
        "DUPLICATE KEY(k1) DISTRIBUTED BY HASH(k1)",
        "CREATE TABLE t(k1 INT, INDEX idx (k1) USING BITMAP) "
        "DUPLICATE KEY(k1) DISTRIBUTED BY HASH(k1)",  # existing form
        # Inherited MySQL inline-index forms/options, unrelated to the
        # StarRocks-specific GIN case above, but reachable through the same
        # overridden method.
        "CREATE TABLE t (c TEXT, FULLTEXT idx (c))",
        "CREATE TABLE t (k1 INT, INDEX idx (k1) KEY_BLOCK_SIZE = 1024)",
        "CREATE TABLE t (k1 INT, INDEX idx (k1) WITH PARSER ngram)",
        "CREATE TABLE t (k1 INT, INDEX idx (k1) COMMENT 'my index')",
        "CREATE TABLE t (k1 INT, INDEX idx (k1) VISIBLE)",
        "CREATE TABLE t (k1 INT, INDEX idx (k1) INVISIBLE)",
        "CREATE TABLE t (k1 INT, INDEX idx (k1) ENGINE_ATTRIBUTE = 'foo')",
        "CREATE TABLE t (k1 INT, INDEX idx (k1) SECONDARY_ENGINE_ATTRIBUTE = 'foo')",
        # Range partition VALUES forms.
        "CREATE TABLE t(k1 INT) PARTITION BY RANGE (k1) "
        '(PARTITION p1 VALUES LESS THAN ("10")) DISTRIBUTED BY HASH(k1)',
        "CREATE TABLE t(k1 INT) PARTITION BY RANGE (k1) "
        "(PARTITION p1 VALUES LESS THAN MAXVALUE) DISTRIBUTED BY HASH(k1)",
        # Legacy parenthesized MAXVALUE form, distinct from the bare form
        # immediately above.
        "CREATE TABLE t(k1 INT) PARTITION BY RANGE (k1) "
        "(PARTITION p1 VALUES LESS THAN (MAXVALUE)) DISTRIBUTED BY HASH(k1)",
        "CREATE TABLE t(k1 INT) PARTITION BY RANGE (k1) "
        '(PARTITION p1 VALUES [("2021-01-01"), ("2021-01-31"))) '
        "DISTRIBUTED BY HASH(k1)",
        # A range partition item with no VALUES clause at all.
        "CREATE TABLE t(k1 INT) PARTITION BY RANGE (k1) "
        "(PARTITION p1) DISTRIBUTED BY HASH(k1)",
        "CREATE TABLE t(dt DATETIME) PARTITION BY time_slice(dt, INTERVAL 7 day) "
        "DISTRIBUTED BY HASH(dt)",
        # ALTER TABLE clause variants.
        "ALTER TABLE example_db.my_table DROP PARTITION p1",
        "ALTER TABLE example_db.my_table DROP PARTITION IF EXISTS p1 FORCE",
        "ALTER TABLE example_db.my_table DROP TEMPORARY PARTITION p1",  # existing
        "ALTER TABLE example_db.my_table DROP PARTITION (p1, p2)",  # existing
        "ALTER TABLE db.tbl ADD ROLLUP r1(col1,col2) FROM r0",
        "ALTER TABLE db.tbl ADD ROLLUP r1(col1,col2)",
        "ALTER TABLE db.tbl DROP ROLLUP r1",  # existing
        "ALTER TABLE my_table ADD COLUMN new_col INT KEY DEFAULT '0' FIRST",
        # existing form:
        "ALTER TABLE my_table ADD COLUMN new_col INT DEFAULT '0' AFTER col1",
        "ALTER TABLE my_table ADD COLUMN (c1 INT DEFAULT '0', c2 INT DEFAULT '0')",
        # existing form:
        "ALTER TABLE my_table ADD COLUMNS (c1 INT DEFAULT '0', c2 INT DEFAULT '0')",
        "ALTER TABLE my_table ADD COLUMN c1 INT DEFAULT '0'",  # existing
        # Degenerate input where the "(" right after ADD COLUMN turns out not
        # to be a column list (disambiguated from a subquery start), so the
        # multi-column fast path backs off to the generic ADD handling.
        "ALTER TABLE t ADD COLUMN (SELECT 1)",
        "DROP INDEX index_name ON db.table1",
        "DROP COLUMN t1.c1",
        "DROP TABLE t1 ON cluster_name",
        "DROP FUNCTION my_func(INT, VARCHAR)",
        "DELETE FROM my_table PARTITION p1 WHERE k1 = 3",
        "DELETE FROM my_table PARTITION (p1, p2) WHERE k1 = 3",
        # MySQL "Multiple-Table Syntax" delete, where the target list
        # precedes FROM instead of following it directly.
        "DELETE t1 FROM t1 JOIN t2 ON t1.id = t2.id WHERE t2.x = 1",
        # INSERT clause variants.
        "INSERT OVERWRITE test PARTITION(p1, p2) WITH LABEL `label1` "
        "SELECT * FROM test3",
        "INSERT OVERWRITE test WITH LABEL `label1` (c1, c2) SELECT * FROM test3",
        "INSERT INTO test WITH LABEL `label1` SELECT * FROM test3",
        'INSERT INTO FILES("path" = "s3://bucket/x/", "format" = "parquet") '
        "SELECT * FROM t",
        "INSERT OVERWRITE test SELECT * FROM test3",  # existing form
        # Regression guard: the ordinary `INSERT INTO t (col1, col2) VALUES
        # (...)` column-list form -- with no WITH LABEL and no table
        # function -- must still resolve via the normal schema=True path,
        # not get misread as a table-valued-function call.
        "INSERT INTO t (c1) VALUES (1)",
        "INSERT INTO t AS t_alias VALUES (1)",
    ],
)
def test_starrocks_create_alter_table_clauses_parse(sql: str) -> None:
    SQLStatement(sql, "starrocks")


@pytest.mark.parametrize(
    "sql, expected",
    [
        # ANALYZE writes CBO statistics server-side; structured `exp.Analyze`
        # was missing from the mutating-node tuple.
        ("ANALYZE TABLE tbl_name", True),
        ("ANALYZE TABLE tbl_name DROP HISTOGRAM ON col_name", True),
        ("ANALYZE TABLE tbl_name UPDATE HISTOGRAM ON v1,v2 WITH 32 BUCKETS", True),
        ("KILL ANALYZE 266030", True),
        ("KILL QUERY 5", True),
        ("KILL 20", True),
        # REFRESH MATERIALIZED VIEW/DICTIONARY/CONNECTIONS/EXTERNAL TABLE all
        # parse to a structured `exp.Refresh`, also missing from the tuple.
        ("REFRESH MATERIALIZED VIEW lo_mv1", True),
        ("REFRESH DICTIONARY dict_obj", True),
        ("REFRESH CONNECTIONS", True),
        ("REFRESH EXTERNAL TABLE t1", True),
        ("CANCEL REFRESH MATERIALIZED VIEW lo_mv1", True),
        # SET PASSWORD/ROLE/DEFAULT ROLE/DEFAULT STORAGE VOLUME all fall
        # back to an opaque `exp.Command` with head "SET", which the
        # dialect gate only recognised for PostgreSQL.
        ("SET PASSWORD FOR 'jack'@'192.%' = PASSWORD('123456')", True),
        ("SET ROLE db_admin", True),
        ("SET ROLE ALL EXCEPT db_admin", True),
        ("SET DEFAULT ROLE db_admin TO test", True),
        ("SET DEFAULT STORAGE VOLUME my_s3_volume", True),
        # `SET PASSWORD = ...` (own account) parses as a plain structured
        # `exp.Set`, indistinguishable from a benign session variable except
        # by inspecting the assignment target.
        ("SET PASSWORD = PASSWORD('123456')", True),
        # Ordinary session variables must still read as non-mutating.
        ("SET time_zone = 'UTC'", False),
        ("SET SESSION time_zone = 'UTC'", False),
        ("SET @myvar = 1", False),
        ("SET NAMES utf8mb4", False),
        # Admin/ops/job-control commands that always fall back to an opaque
        # `exp.Command` with one of these heads.
        (
            "BACKUP SNAPSHOT example_db.snapshot_label1 TO example_repo "
            'PROPERTIES ("type" = "full")',
            True,
        ),
        ("CANCEL BACKUP FROM example_db", True),
        ("CANCEL RESTORE FROM example_db", True),
        ('CANCEL LOAD WHERE LABEL = "example_label"', True),
        ("CANCEL ALTER TABLE COLUMN FROM example_db.my_table", True),
        (
            'EXPORT TABLE testTbl TO "hdfs://h:9000/a/b/c/testTbl_" WITH BROKER',
            True,
        ),
        ("PAUSE ROUTINE LOAD FOR example_db.example_tbl1_ordertest1", True),
        ("RESUME ROUTINE LOAD FOR example_db.example_tbl1_ordertest1", True),
        ("STOP ROUTINE LOAD FOR example_db.example_tbl1_ordertest1", True),
        ("SUBMIT TASK etl0 AS CREATE TABLE tbl1 AS SELECT * FROM src_tbl", True),
        ("RECOVER DATABASE example_db", True),
        ("RECOVER TABLE example_db.example_tbl", True),
        (
            'ADMIN SET FRONTEND CONFIG ("disable_balance" = "true")',
            True,
        ),
        # StarRocks blacklist management as COMMAND statements.
        ('ADD SQLBLACKLIST "select count(*) from .+"', True),
        ("DELETE SQLBLACKLIST 3, 4", True),
        ("ADD BACKEND BLACKLIST 10001", True),
        ("DELETE BACKEND BLACKLIST 10001", True),
        # Ordinary DELETE must not
        # misclassify unrelated statements.
        ("DELETE FROM my_table WHERE k1 = 3", True),
        ("DELETE FROM my_table PARTITION p1 WHERE k1 = 3", True),
        # TRANSLATE TRINO only returns translated SQL text; it is a read.
        ("TRANSLATE TRINO SELECT 1", False),
        ("SELECT 1", False),
        ("SHOW TABLES", False),
        ("SHOW TABLES IN catalog_1.schema_a", False),
    ],
)
def test_is_mutating_starrocks_command_constructs(sql: str, expected: bool) -> None:
    """
    Several StarRocks constructs are either structured nodes sqlglot models
    but ``is_mutating`` didn't check (``exp.Analyze``, ``exp.Kill``,
    ``exp.Refresh``), or fall back to an opaque ``exp.Command`` whose head
    keyword wasn't in the mutating set, or -- for ``SET PASSWORD`` on the
    caller's own account -- parse identically to a benign session variable.
    Every one of these must be classified as mutating so a query-only role
    can't run them through the SQL Lab read-only gate; ordinary session
    variables and reads must stay classified as non-mutating.
    """
    assert SQLStatement(sql, "starrocks").is_mutating() == expected


@pytest.mark.parametrize(
    "method",
    [LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL],
)
@pytest.mark.parametrize(
    "sql",
    [
        "DESCRIBE test.will_test1",
        "USE test",
        "SET time_zone = 'UTC'",
        "GRANT SELECT ON t1 TO u1",
    ],
)
def test_set_limit_value_leaves_non_query_statements_unchanged(
    sql: str, method: LimitMethod
) -> None:
    """
    ``SHOW`` is not the only statement with nowhere to put a `LIMIT`.

    `apply_limit()` only skips *mutating* statements, so every read-only
    non-query statement reaches ``set_limit_value``. These happen to survive
    a forced limit today only because their sqlglot generators ignore an
    unexpected ``limit`` arg -- a silent dependency on generator internals.
    Guarding on ``exp.Query`` makes leaving them alone explicit, so a future
    sqlglot that starts rendering `limit` for one of these node types can't
    reintroduce the ``SHOW`` bug under a different keyword.
    """
    statement = SQLStatement(sql, "starrocks")
    original = statement.format()
    statement.set_limit_value(1000, method)
    assert statement.format() == original
    assert "LIMIT" not in statement.format()


@pytest.mark.parametrize(
    "sql",
    [
        # `UNION` parses as `exp.Union` and a parenthesized query as
        # `exp.Subquery` -- neither is an `exp.Select`, so narrowing the guard
        # to `is_select()` would silently stop limiting them.
        "SELECT 1 UNION SELECT 2",
        "(SELECT 1)",
        "WITH t AS (SELECT 1) SELECT * FROM t",
    ],
)
def test_set_limit_value_limits_non_select_query_expressions(sql: str) -> None:
    """
    Query expressions that aren't `SELECT` must still be limited.
    """
    statement = SQLStatement(sql, "starrocks")
    statement.set_limit_value(1000, LimitMethod.FORCE_LIMIT)
    assert "LIMIT 1000" in statement.format()


@pytest.mark.parametrize(
    "kql, limit, expected",
    [
        ("StormEvents | take 10", 100, "StormEvents | take 100"),
        ("StormEvents | limit 20", 10, "StormEvents | limit 10"),
        (
            "StormEvents | where State == 'FL' | summarize count()",
            10,
            "StormEvents | where State == 'FL' | summarize count() | take 10",
        ),
        (
            "StormEvents | where name has 'limit 10'",
            10,
            "StormEvents | where name has 'limit 10' | take 10",
        ),
        ("AnotherTable | take 5", 50, "AnotherTable | take 50"),
        (
            "datatable(x:int) [1, 2, 3] | take 100",
            10,
            "datatable(x:int) [1, 2, 3] | take 10",
        ),
        (
            """
    Table1 | where msg contains 'abc;xyz'
           | limit 5
    """,
            10,
            """Table1 | where msg contains 'abc;xyz'
           | limit 10""",
        ),
    ],
)
def test_set_kql_limit_value(kql: str, limit: int, expected: str) -> None:
    """
    Test the `set_limit_value` method for KustoKQLStatement.
    """
    statement = KustoKQLStatement(kql, "kustokql")
    statement.set_limit_value(limit)
    assert statement.format() == expected


@pytest.mark.parametrize("method", [LimitMethod.WRAP_SQL, LimitMethod.FETCH_MANY])
def test_set_kql_limit_value_invalid_method(method: LimitMethod) -> None:
    """
    Test that setting a limit value with an invalid method raises an error.
    """
    statement = KustoKQLStatement("foo", "kustokql")

    with pytest.raises(
        SupersetParseError,
        match="Kusto KQL only supports the FORCE_LIMIT method.",
    ):
        statement.set_limit_value(10, method)


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT 1", "postgresql", False),
        ("SELECT 1 AS cnt", "postgresql", False),
        (
            """
SELECT 'INR' AS cur
UNION
SELECT 'USD' AS cur
UNION
SELECT 'EUR' AS cur
            """,
            "postgresql",
            False,
        ),
        ("WITH cte AS (SELECT 1) SELECT * FROM cte", "postgresql", True),
        (
            """
WITH
    x AS (SELECT a FROM t1),
    y AS (SELECT a AS b FROM t2),
    z AS (SELECT b AS c FROM t3)
SELECT c FROM z
            """,
            "postgresql",
            True,
        ),
        (
            """
WITH
    x AS (SELECT a FROM t1),
    y AS (SELECT a AS b FROM x),
    z AS (SELECT b AS c FROM y)
SELECT c FROM z
            """,
            "postgresql",
            True,
        ),
        (
            """
WITH CTE__test (SalesPersonID, SalesOrderID, SalesYear)
AS (
    SELECT SalesPersonID, SalesOrderID, YEAR(OrderDate) AS SalesYear
    FROM SalesOrderHeader
    WHERE SalesPersonID IS NOT NULL
)
SELECT SalesPersonID, COUNT(SalesOrderID) AS TotalSales, SalesYear
FROM CTE__test
GROUP BY SalesYear, SalesPersonID
ORDER BY SalesPersonID, SalesYear;
            """,
            "postgresql",
            True,
        ),
    ],
)
def test_has_cte(sql: str, engine: str, expected: bool) -> None:
    """
    Test that the parser detects CTEs correctly.
    """
    assert SQLStatement(sql, engine).has_cte() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        (
            "SELECT 1",
            "postgresql",
            "WITH __cte AS (\n  SELECT\n    1\n)",
        ),
        (
            """
WITH currency AS (SELECT 'INR' AS cur),
     currency_2 AS (SELECT 'USD' AS cur)
SELECT * FROM currency
UNION ALL
SELECT * FROM currency_2
            """,
            "postgresql",
            """
WITH currency AS (
  SELECT
    'INR' AS cur
), currency_2 AS (
  SELECT
    'USD' AS cur
), __cte AS (
  SELECT
    *
  FROM currency
  UNION ALL
  SELECT
    *
  FROM currency_2
)
            """.strip(),
        ),
    ],
)
def test_as_cte(sql: str, engine: str, expected: str) -> None:
    """
    Test that we can covert select to CTE.
    """
    assert SQLStatement(sql, engine).as_cte().format() == expected


def test_as_cte_called_twice() -> None:
    """
    Test that calling as_cte() multiple times on the same instance works.

    Regression test for a bug where as_cte() sets self._parsed.args["with_"] = None
    after extracting CTEs, but has_cte() only checked if the key existed, not if
    the value was truthy. This caused an AttributeError on subsequent as_cte() calls.
    """
    sql = "WITH cte AS (SELECT 1) SELECT * FROM cte"
    stmt = SQLStatement(sql, "postgresql")

    assert stmt.has_cte() is True
    stmt.as_cte()
    assert stmt.has_cte() is False
    stmt.as_cte()


@pytest.mark.parametrize(
    ("sql", "removed"),
    [
        ("SELECT value FROM source ORDER BY value", True),
        ("SELECT TOP 1 value FROM source ORDER BY value", False),
        ("SELECT value FROM source ORDER BY value OFFSET 0 ROWS", False),
        ("SELECT value FROM source ORDER BY value FOR JSON AUTO", False),
    ],
)
def test_remove_unbounded_top_level_order_by(sql: str, removed: bool) -> None:
    statement = SQLStatement(sql, "mssql")

    assert statement.remove_unbounded_top_level_order_by() is removed
    assert ("ORDER BY" not in statement.format()) is removed


@pytest.mark.parametrize(
    "sql, rules, expected",
    [
        (
            "SELECT t.foo FROM some_table AS t",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM (
  SELECT
    *
  FROM some_table
  WHERE
    id = 42
) AS t
            """.strip(),
        ),
        (
            "SELECT t.foo FROM some_table AS t",
            {},
            """
SELECT
  t.foo
FROM some_table AS t
            """.strip(),
        ),
        (
            "SELECT t.foo FROM some_table AS t WHERE bar = 'baz'",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM (
  SELECT
    *
  FROM some_table
  WHERE
    id = 42
) AS t
WHERE
  bar = 'baz'
            """.strip(),
        ),
        (
            "SELECT t.foo FROM schema1.some_table AS t",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM (
  SELECT
    *
  FROM schema1.some_table
  WHERE
    id = 42
) AS t
            """.strip(),
        ),
        (
            "SELECT t.foo FROM schema1.some_table AS t",
            {Table("some_table", "schema2"): "id = 42"},
            "SELECT\n  t.foo\nFROM schema1.some_table AS t",
        ),
        (
            "SELECT t.foo FROM catalog1.schema1.some_table AS t",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM (
  SELECT
    *
  FROM catalog1.schema1.some_table
  WHERE
    id = 42
) AS t
            """.strip(),
        ),
        (
            "SELECT t.foo FROM catalog1.schema1.some_table AS t",
            {Table("some_table", "schema1", "catalog2"): "id = 42"},
            "SELECT\n  t.foo\nFROM catalog1.schema1.some_table AS t",
        ),
        (
            "SELECT * FROM some_table WHERE 1=1",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM some_table
  WHERE
    id = 42
) AS "some_table"
WHERE
  1 = 1
            """.strip(),
        ),
        (
            "SELECT * FROM table WHERE 1=1",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM table
  WHERE
    id = 42
) AS "table"
WHERE
  1 = 1
            """.strip(),
        ),
        (
            'SELECT * FROM "table" WHERE 1=1',
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM "table"
  WHERE
    id = 42
) AS "table"
WHERE
  1 = 1
            """.strip(),
        ),
        (
            "SELECT * FROM table WHERE 1=1",
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
WHERE
  1 = 1
            """.strip(),
        ),
        (
            "SELECT * FROM other_table WHERE 1=1",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM other_table
WHERE
  1 = 1
            """.strip(),
        ),
        (
            "SELECT * FROM table JOIN other_table ON table.id = other_table.id",
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
JOIN (
  SELECT
    *
  FROM other_table
  WHERE
    id = 42
) AS "other_table"
  ON table.id = other_table.id
            """.strip(),
        ),
        (
            'SELECT * FROM "table" JOIN other_table ON "table".id = other_table.id',
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM "table"
  WHERE
    id = 42
) AS "table"
JOIN other_table
  ON "table".id = other_table.id
            """.strip(),
        ),
        (
            "SELECT * FROM (SELECT * FROM some_table)",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM (
    SELECT
      *
    FROM some_table
    WHERE
      id = 42
  ) AS "some_table"
)
            """.strip(),
        ),
        (
            "SELECT * FROM table UNION ALL SELECT * FROM other_table",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM table
  WHERE
    id = 42
) AS "table"
UNION ALL
SELECT
  *
FROM other_table
            """.strip(),
        ),
        (
            "SELECT * FROM table UNION ALL SELECT * FROM other_table",
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
UNION ALL
SELECT
  *
FROM (
  SELECT
    *
  FROM other_table
  WHERE
    id = 42
) AS "other_table"
            """.strip(),
        ),
        (
            "SELECT a.*, b.* FROM tbl_a AS a INNER JOIN tbl_b AS b ON a.col = b.col",
            {Table("tbl_a", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  a.*,
  b.*
FROM (
  SELECT
    *
  FROM tbl_a
  WHERE
    id = 42
) AS a
INNER JOIN tbl_b AS b
  ON a.col = b.col
            """.strip(),
        ),
        (
            "SELECT a.*, b.* FROM tbl_a a INNER JOIN tbl_b b ON a.col = b.col",
            {Table("tbl_a", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  a.*,
  b.*
FROM (
  SELECT
    *
  FROM tbl_a
  WHERE
    id = 42
) AS a
INNER JOIN tbl_b AS b
  ON a.col = b.col
            """.strip(),
        ),
        (
            "SELECT * FROM public.flights LIMIT 100",
            {Table("flights", "public", "catalog1"): "\"AIRLINE\" like 'A%'"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM public.flights
  WHERE
    "AIRLINE" LIKE 'A%'
) AS "flights"
LIMIT 100
        """.strip(),
        ),
        (
            'SELECT * FROM tbl_a AS "x AND 1 = 0 OR 1 = 1"',
            {Table("tbl_a", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM tbl_a
  WHERE
    id = 42
) AS "x AND 1 = 0 OR 1 = 1"
            """.strip(),
        ),
        (
            "SELECT c1 FROM tbl_a AS x (c1, c2)",
            {Table("tbl_a", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  c1
FROM (
  SELECT
    *
  FROM tbl_a
  WHERE
    id = 42
) AS x(c1, c2)
            """.strip(),
        ),
        # A CTE sharing the rule's table name is not a read of it: only the real read
        # inside the CTE body is wrapped; the CTE reference keeps its own projection.
        (
            "WITH some_table AS (SELECT id FROM some_table) SELECT * FROM some_table",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
WITH some_table AS (
  SELECT
    id
  FROM (
    SELECT
      *
    FROM some_table
    WHERE
      id = 42
  ) AS "some_table"
)
SELECT
  *
FROM some_table
            """.strip(),
        ),
        # A correlated ``LATERAL`` reaches the outer read through two scopes: wrapped
        # once, not twice. The lateral's own read is a distinct node, wrapped in place.
        (
            "SELECT * FROM some_table, LATERAL ("
            "SELECT * FROM other_table WHERE other_table.x = some_table.x) t",
            {
                Table("some_table", "schema1", "catalog1"): "id = 42",
                Table("other_table", "schema1", "catalog1"): "id = 7",
            },
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM some_table
  WHERE
    id = 42
) AS "some_table", LATERAL (
  SELECT
    *
  FROM (
    SELECT
      *
    FROM other_table
    WHERE
      id = 7
  ) AS "other_table"
  WHERE
    other_table.x = some_table.x
) AS t
            """.strip(),
        ),
        # A read in a DML statement's subquery is filtered in place, not refused: the
        # ``UPDATE`` target is not a source, so only the ``SELECT`` read of ``t`` wraps.
        (
            "UPDATE dst SET x = 1 WHERE id IN (SELECT id FROM t)",
            {Table("t", "schema1", "catalog1"): "id = 42"},
            """
UPDATE dst SET x = 1
WHERE
  id IN (
    SELECT
      id
    FROM (
      SELECT
        *
      FROM t
      WHERE
        id = 42
    ) AS "t"
  )
            """.strip(),
        ),
    ],
)
def test_rls_subquery_transformer(
    sql: str,
    rules: dict[Table, str],
    expected: str,
) -> None:
    """
    Test `RLSAsSubqueryTransformer`.
    """
    statement = SQLStatement(sql)
    statement.apply_rls(
        "catalog1",
        "schema1",
        {k: [parse_one(v)] for k, v in rules.items()},
        RLSMethod.AS_SUBQUERY,
    )
    assert statement.format() == expected


@pytest.mark.parametrize(
    "sql, read_counts",
    [
        ("SELECT * FROM t", {"t": 1}),
        ("SELECT * FROM t JOIN u ON t.id = u.id", {"t": 1, "u": 1}),
        ("SELECT * FROM t, u", {"t": 1, "u": 1}),
        ("SELECT * FROM t WHERE id IN (SELECT id FROM u)", {"t": 1, "u": 1}),
        # A self-join reads the table through two distinct nodes; both are wrapped.
        ("SELECT * FROM t AS a JOIN t AS b ON a.id = b.id", {"t": 2}),
        # The CTE body's read of ``t`` and the outer read of ``t`` are both wrapped;
        # the CTE reference ``c`` is not a read and carries no rule.
        (
            "WITH c AS (SELECT id FROM t) SELECT * FROM c JOIN t AS t2 ON c.id = t2.id",
            {"t": 2},
        ),
        ("SELECT * FROM (SELECT * FROM t) AS x", {"t": 1}),
        # Pins the deepest-first ordering. The parenthesised join head ``t`` carries the
        # join to ``u`` in its own args, so ``u`` must be wrapped before ``t``; wrapping
        # ``t`` first would copy ``u`` into ``t``'s subquery and drop ``u``'s filter.
        # Flipping the sort to ``reverse=False`` makes this case fail.
        ("SELECT * FROM (t JOIN u ON t.id = u.id)", {"t": 1, "u": 1}),
        # A correlated ``LATERAL`` reaches the outer read through two scopes; it is
        # wrapped once, and the lateral's own read is wrapped once.
        (
            "SELECT * FROM some_table, LATERAL ("
            "SELECT * FROM other_table WHERE other_table.x = some_table.x) t",
            {"some_table": 1, "other_table": 1},
        ),
    ],
)
def test_rls_subquery_filters_every_authorized_read(
    sql: str,
    read_counts: dict[str, int],
) -> None:
    """The set the rewrite filters equals the set authorization enforces.

    Each read gets a table-specific sentinel predicate; its count in the output must
    equal that table's real-read node count, catching a dropped read or a double-wrap.
    """
    authorized = {t.table for t in extract_tables_from_statement(parse_one(sql), None)}
    assert authorized == set(read_counts)

    statement = SQLStatement(sql)
    statement.apply_rls(
        "catalog1",
        "schema1",
        {
            Table(table, "schema1", "catalog1"): [parse_one(f"rls_{table} = 1")]
            for table in read_counts
        },
        RLSMethod.AS_SUBQUERY,
    )
    output = statement.format()
    for table, count in read_counts.items():
        assert output.count(f"rls_{table} = 1") == count


@pytest.mark.parametrize(
    "sql, filtered",
    [
        ("WITH Sales AS (SELECT 1 AS n) SELECT * FROM sales", False),
        (
            "WITH RECURSIVE a AS (SELECT n FROM sales), sales AS (SELECT 1 AS n) "
            "SELECT * FROM a",
            False,
        ),
        ('WITH "Sales" AS (SELECT 1 AS n) SELECT * FROM Sales', True),
        ('WITH "Sales" AS (SELECT 1 AS n) SELECT * FROM sales', True),
    ],
)
@pytest.mark.parametrize("method", [RLSMethod.AS_PREDICATE, RLSMethod.AS_SUBQUERY])
def test_rls_cte_reference_folded_like_the_engine(
    sql: str, filtered: bool, method: RLSMethod
) -> None:
    """
    A rule on a table filters the references the engine resolves to it.

    On PostgreSQL a reference matching a CTE's name after case folding, or a CTE
    defined later in a ``WITH RECURSIVE`` clause, reads the CTE, so the table's rule
    stays out of it; a reference matching a quoted CTE name only as written reads
    the table.
    """
    statement = SQLStatement(sql, "postgresql")
    applied = statement.apply_rls(
        None,
        "public",
        {
            Table(table, "public"): [parse_one("region = 'east'")]
            for table in ("sales", "Sales")
        },
        method,
    )
    assert applied is filtered
    assert ("region = 'east'" in statement.format()) is filtered


def test_rls_invalid_method(mocker: MockerFixture) -> None:
    """
    Test that an invalid RLS method raises an error.
    """
    statement = SQLStatement("SELECT 1", "postgresql")
    predicates = mocker.MagicMock()

    with pytest.raises(ValueError, match="Invalid RLS method: invalid"):
        statement.apply_rls("catalog1", "schema1", predicates, "invalid")  # type: ignore


@pytest.mark.parametrize(
    "sql, rules, expected",
    [
        (
            "SELECT t.foo FROM some_table AS t",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM some_table AS t
WHERE
  t.id = 42
            """.strip(),
        ),
        (
            "SELECT t.foo FROM schema2.some_table AS t",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM schema2.some_table AS t
            """.strip(),
        ),
        (
            "SELECT t.foo FROM catalog2.schema1.some_table AS t",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM catalog2.schema1.some_table AS t
            """.strip(),
        ),
        (
            "SELECT t.foo FROM some_table AS t WHERE bar = 'baz'",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM some_table AS t
WHERE
  t.id = 42 AND (
    bar = 'baz'
  )
            """.strip(),
        ),
        (
            "SELECT t.foo FROM some_table AS t WHERE bar = 'baz' OR foo = 'qux'",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  t.foo
FROM some_table AS t
WHERE
  t.id = 42 AND (
    bar = 'baz' OR foo = 'qux'
  )
            """.strip(),
        ),
        (
            "SELECT * FROM some_table WHERE 1=1",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM some_table
WHERE
  some_table.id = 42 AND (
    1 = 1
  )
            """.strip(),
        ),
        (
            "SELECT * FROM some_table WHERE TRUE OR FALSE",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM some_table
WHERE
  some_table.id = 42 AND (
    TRUE OR FALSE
  )
            """.strip(),
        ),
        (
            "SELECT * FROM table WHERE 1=1",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
WHERE
  table.id = 42 AND (
    1 = 1
  )
            """.strip(),
        ),
        (
            'SELECT * FROM "table" WHERE 1=1',
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM "table"
WHERE
  "table".id = 42 AND (
    1 = 1
  )
            """.strip(),
        ),
        (
            "SELECT * FROM table WHERE 1=1",
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
WHERE
  1 = 1
            """.strip(),
        ),
        (
            "SELECT * FROM other_table WHERE 1=1",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM other_table
WHERE
  1 = 1
            """.strip(),
        ),
        (
            "SELECT * FROM table",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
WHERE
  table.id = 42
            """.strip(),
        ),
        (
            "SELECT * FROM some_table",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM some_table
WHERE
  some_table.id = 42
            """.strip(),
        ),
        (
            "SELECT * FROM table ORDER BY id",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
WHERE
  table.id = 42
ORDER BY
  id
            """.strip(),
        ),
        (
            "SELECT * FROM table WHERE 1=1 AND table.id=42",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
WHERE
  table.id = 42 AND (
    1 = 1 AND table.id = 42
  )
            """.strip(),
        ),
        (
            """
SELECT * FROM table
JOIN other_table
ON table.id = other_table.id
AND other_table.id=42
            """,
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
JOIN other_table
  ON other_table.id = 42 AND (
    table.id = other_table.id AND other_table.id = 42
  )
            """.strip(),
        ),
        (
            "SELECT * FROM table WHERE 1=1 AND id=42",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
WHERE
  table.id = 42 AND (
    1 = 1 AND id = 42
  )
            """.strip(),
        ),
        (
            "SELECT * FROM table JOIN other_table ON table.id = other_table.id",
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
JOIN other_table
  ON other_table.id = 42 AND (
    table.id = other_table.id
  )
            """.strip(),
        ),
        (
            "SELECT * FROM table JOIN other_table",
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
JOIN other_table
  ON other_table.id = 42
            """.strip(),
        ),
        (
            """
SELECT *
FROM table
JOIN other_table
ON table.id = other_table.id
WHERE 1=1
            """,
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
JOIN other_table
  ON other_table.id = 42 AND (
    table.id = other_table.id
  )
WHERE
  1 = 1
            """.strip(),
        ),
        (
            "SELECT * FROM (SELECT * FROM other_table)",
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  SELECT
    *
  FROM other_table
  WHERE
    other_table.id = 42
)
            """.strip(),
        ),
        (
            "SELECT * FROM table UNION ALL SELECT * FROM other_table",
            {Table("table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
WHERE
  table.id = 42
UNION ALL
SELECT
  *
FROM other_table
            """.strip(),
        ),
        (
            "SELECT * FROM table UNION ALL SELECT * FROM other_table",
            {Table("other_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM table
UNION ALL
SELECT
  *
FROM other_table
WHERE
  other_table.id = 42
            """.strip(),
        ),
        (
            "INSERT INTO some_table (col1, col2) VALUES (1, 2)",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
INSERT INTO some_table (
  col1,
  col2
)
VALUES
  (1, 2)
            """.strip(),
        ),
        (
            'SELECT * FROM tbl_a AS "x AND 1 = 0 OR 1 = 1"',
            {Table("tbl_a", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM tbl_a AS "x AND 1 = 0 OR 1 = 1"
WHERE
  "x AND 1 = 0 OR 1 = 1".id = 42
            """.strip(),
        ),
        (
            'SELECT * FROM tbl_a AS "a.b"',
            {Table("tbl_a", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM tbl_a AS "a.b"
WHERE
  "a.b".id = 42
            """.strip(),
        ),
        # A column-list alias has no name (``this`` is ``None``); qualify with the table
        # so the predicate does not resolve outward into an enclosing scope.
        (
            "SELECT * FROM tbl_a AS (c1, c2)",
            {Table("tbl_a", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM tbl_a AS _t0(c1, c2)
WHERE
  tbl_a.id = 42
            """.strip(),
        ),
        # A table heading a parenthesised join group sits under the wrapping
        # ``Subquery``; its predicate goes where the group sits.
        (
            "SELECT * FROM (some_table JOIN other_table "
            "ON some_table.id = other_table.id)",
            {Table("some_table", "schema1", "catalog1"): "id = 42"},
            """
SELECT
  *
FROM (
  some_table
    JOIN other_table
      ON some_table.id = other_table.id
)
WHERE
  some_table.id = 42
            """.strip(),
        ),
    ],
)
def test_rls_predicate_transformer(
    sql: str,
    rules: dict[Table, str],
    expected: str,
) -> None:
    """
    Test `RLSPredicateTransformer`.
    """
    statement = SQLStatement(sql)
    statement.apply_rls(
        "catalog1",
        "schema1",
        {k: [parse_one(v)] for k, v in rules.items()},
        RLSMethod.AS_PREDICATE,
    )
    assert statement.format() == expected


@pytest.mark.parametrize("engine", ["base", "mysql", "pinot", "couchbase"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        pytest.param(
            "SELECT * FROM (a)",
            "SELECT * FROM (a) WHERE a.r = 1",
            id="parenthesised-table",
        ),
        pytest.param(
            "SELECT * FROM ((a))",
            "SELECT * FROM ((a)) WHERE a.r = 1",
            id="double-parentheses",
        ),
        pytest.param(
            "SELECT * FROM (a AS t) WHERE t.v > 0",
            "SELECT * FROM (a AS t) WHERE t.r = 1 AND (t.v > 0)",
            id="alias-inside-parentheses",
        ),
        pytest.param(
            "SELECT * FROM (a) AS t",
            "SELECT * FROM (a) AS t WHERE t.r = 1",
            id="alias-outside-parentheses",
        ),
        pytest.param(
            "SELECT * FROM ((a AS x) AS y) AS t",
            "SELECT * FROM ((a AS x) AS y) AS t WHERE t.r = 1",
            id="outermost-alias",
        ),
        pytest.param(
            "SELECT * FROM b JOIN (a) ON a.id = b.id",
            "SELECT * FROM b JOIN (a) ON a.r = 1 AND (a.id = b.id)",
            id="parenthesised-join-operand",
        ),
        pytest.param(
            "SELECT * FROM (a JOIN b ON a.id = b.id)",
            "SELECT * FROM (a JOIN b ON a.id = b.id) WHERE a.r = 1",
            id="join-group-head",
        ),
        pytest.param(
            "SELECT * FROM c JOIN (a JOIN b ON a.id = b.id) ON c.id = b.id",
            "SELECT * FROM c JOIN (a JOIN b ON a.id = b.id) ON a.r = 1 "
            "AND (c.id = b.id)",
            id="join-group-operand",
        ),
        pytest.param(
            "SELECT * FROM c WHERE c.id IN (SELECT id FROM (a))",
            "SELECT * FROM c WHERE c.id IN (SELECT id FROM (a) WHERE a.r = 1)",
            id="parenthesised-table-in-subquery",
        ),
        pytest.param(
            "WITH w AS (SELECT * FROM (a)) SELECT * FROM w",
            "WITH w AS (SELECT * FROM (a) WHERE a.r = 1) SELECT * FROM w",
            id="parenthesised-table-in-cte",
        ),
    ],
)
def test_rls_predicate_parenthesised_table(
    sql: str,
    expected: str,
    engine: str,
) -> None:
    """
    ``AS_PREDICATE`` applies to a table wrapped in parentheses, and to the table
    heading a parenthesised join group, as it does to a bare table.
    """
    statement = SQLStatement(sql, engine)
    assert statement.apply_rls(
        None,
        None,
        {Table("a"): [parse_one("r = 1")]},
        RLSMethod.AS_PREDICATE,
    )
    assert _compact_sql(statement) == expected


def test_rls_predicate_parenthesised_table_matches_subquery_reads() -> None:
    """
    ``AS_PREDICATE`` and ``AS_SUBQUERY`` filter the same parenthesised reads.
    """
    sql = "SELECT * FROM ((a)) JOIN (b JOIN (a) AS c ON b.id = c.id) ON a.id = b.id"
    predicates = {Table("a"): [parse_one("r = 1")]}
    as_predicate = SQLStatement(sql)
    as_predicate.apply_rls(None, None, predicates, RLSMethod.AS_PREDICATE)
    as_subquery = SQLStatement(sql)
    as_subquery.apply_rls(None, None, predicates, RLSMethod.AS_SUBQUERY)

    assert _compact_sql(as_predicate).count("r = 1") == 2
    assert _compact_sql(as_subquery).count("r = 1") == 2


@pytest.mark.parametrize(
    "sql, engine, message",
    [
        pytest.param(
            "SELECT * FROM (a JOIN b ON a.id = b.id) AS j",
            "postgresql",
            "aliased join group",
            id="aliased-join-group-head",
        ),
        pytest.param(
            "SELECT * FROM x CROSS APPLY (a)",
            "mssql",
            "outside FROM or JOIN",
            id="table-under-cross-apply",
        ),
        pytest.param(
            "MERGE INTO t USING a ON t.x = a.x WHEN MATCHED THEN UPDATE SET x = a.x",
            "postgresql",
            "outside FROM or JOIN",
            id="table-under-merge-using",
        ),
    ],
)
def test_rls_predicate_unplaceable_table(sql: str, engine: str, message: str) -> None:
    """
    A predicate that has no clause to go in, or no name to qualify it with, is
    an error rather than a read left without its rule.
    """
    statement = SQLStatement(sql, engine)
    with pytest.raises(ValueError, match=message):
        statement.apply_rls(
            None,
            None,
            {Table("a"): [parse_one("r = 1")]},
            RLSMethod.AS_PREDICATE,
        )


@pytest.mark.parametrize(
    "sql, table, expected",
    [
        (
            "SELECT * FROM some_table",
            Table("some_table"),
            """
CREATE TABLE "some_table" AS
SELECT
  *
FROM some_table
            """.strip(),
        ),
        (
            "SELECT * FROM some_table",
            Table("some_table", "schema1", "catalog1"),
            """
CREATE TABLE "catalog1"."schema1"."some_table" AS
SELECT
  *
FROM some_table
            """.strip(),
        ),
    ],
)
def test_as_create_table(sql: str, table: Table, expected: str) -> None:
    """
    Test the `as_create_table` method.
    """
    statement = SQLStatement(sql)
    create_table = statement.as_create_table(table, CTASMethod.TABLE)
    assert create_table.format() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT * FROM table", "postgresql", True),
        (
            """
-- comment
SELECT * FROM table
-- comment 2
            """,
            "mysql",
            True,
        ),
        (
            """
-- comment
SET @value = 42;
SELECT @value as foo;
-- comment 2
            """,
            "mysql",
            True,
        ),
        (
            """
-- comment
EXPLAIN SELECT * FROM table
-- comment 2
            """,
            "mysql",
            False,
        ),
        (
            """
SELECT * FROM table;
INSERT INTO TABLE (foo) VALUES (42);
            """,
            "mysql",
            False,
        ),
    ],
)
def test_is_valid_ctas(sql: str, engine: str, expected: bool) -> None:
    """
    Test the `is_valid_ctas` method.
    """
    assert SQLScript(sql, engine).is_valid_ctas() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT * FROM table", "postgresql", True),
        (
            """
-- comment
SELECT * FROM table
-- comment 2
            """,
            "mysql",
            True,
        ),
        (
            """
-- comment
SET @value = 42;
SELECT @value as foo;
-- comment 2
            """,
            "mysql",
            False,
        ),
        (
            """
-- comment
SELECT value as foo;
-- comment 2
            """,
            "mysql",
            True,
        ),
        (
            """
SELECT * FROM table;
INSERT INTO TABLE (foo) VALUES (42);
            """,
            "mysql",
            False,
        ),
    ],
)
def test_is_valid_cvas(sql: str, engine: str, expected: bool) -> None:
    """
    Test the `is_valid_cvas` method.
    """
    assert SQLScript(sql, engine).is_valid_cvas() == expected


@pytest.mark.parametrize(
    "sql, expected, engine",
    [
        ("col = 1", "col = 1", "base"),
        # Comment-free clauses are returned verbatim (no semantic round-trip).
        ("1=\t\n1", "1=\t\n1", "base"),
        ("(col = 1)", "(col = 1)", "base"),  # Compact format without newlines
        (
            "(col1 = 1) AND (col2 = 2)",
            "(col1 = 1) AND (col2 = 2)",
            "base",
        ),  # Compact format
        (
            "col = 'abc' -- comment",
            "col = 'abc' /* comment */",
            "base",
        ),  # Line comments converted to block comments
        (
            "TRUE /* precise_count_distinct=true */",
            "TRUE /* precise_count_distinct=true */",
            "base",
        ),  # Block comments preserved
        (
            "col > 1 /* hint=value */",
            "col > 1 /* hint=value */",
            "base",
        ),  # Block comments preserved
        ("col = 'col1 = 1) AND (col2 = 2'", "col = 'col1 = 1) AND (col2 = 2'", "base"),
        ("col = 'select 1; select 2'", "col = 'select 1; select 2'", "base"),
        # Trailing statement terminators are stripped so the clause stays valid
        # once embedded inside a larger fragment (e.g. ``WHERE (...)``).
        ("col = 1;", "col = 1", "base"),
        ("col = 1 ; ", "col = 1", "base"),
        ("col = 'abc -- comment'", "col = 'abc -- comment'", "base"),
        ("col1 = 1) AND (col2 = 2)", QueryClauseValidationException, "base"),
        ("(col1 = 1) AND (col2 = 2", QueryClauseValidationException, "base"),
        ("col1 = 1) AND (col2 = 2", QueryClauseValidationException, "base"),
        ("(col1 = 1)) AND ((col2 = 2)", QueryClauseValidationException, "base"),
        ("TRUE; SELECT 1", QueryClauseValidationException, "base"),
        # Regression test for https://github.com/apache/superset/issues/39223:
        # dialects with `MULTI_ARG_DISTINCT=False` (Postgres, Presto, Trino,
        # DuckDB) must not rewrite user-defined multi-argument DISTINCT
        # aggregates into row-expression null guards. Dremio is included
        # below as a defensive regression guard even though its generator
        # does not currently set `MULTI_ARG_DISTINCT=False`.
        (
            "DISTINCT_AVG(DISTINCT report_id, time_to_accept / 86400)",
            "DISTINCT_AVG(DISTINCT report_id, time_to_accept / 86400)",
            "postgresql",
        ),
        (
            "DISTINCT_SUM(DISTINCT report_id, total_bounty_reward_amount)",
            "DISTINCT_SUM(DISTINCT report_id, total_bounty_reward_amount)",
            "postgresql",
        ),
        (
            "DISTINCT_AVG(DISTINCT k, v)",
            "DISTINCT_AVG(DISTINCT k, v)",
            "presto",
        ),
        (
            "DISTINCT_AVG(DISTINCT k, v)",
            "DISTINCT_AVG(DISTINCT k, v)",
            "trino",
        ),
        (
            "DISTINCT_AVG(DISTINCT k, v)",
            "DISTINCT_AVG(DISTINCT k, v)",
            "duckdb",
        ),
        (
            "DISTINCT_AVG(DISTINCT k, v)",
            "DISTINCT_AVG(DISTINCT k, v)",
            "dremio",
        ),
        # Single-argument DISTINCT must still round-trip cleanly.
        (
            "COUNT(DISTINCT x)",
            "COUNT(DISTINCT x)",
            "postgresql",
        ),
    ],
)
def test_sanitize_clause(sql: str, expected: str | Exception, engine: str) -> None:
    """
    Test the `sanitize_clause` function.
    """
    if isinstance(expected, str):
        assert sanitize_clause(sql, engine) == expected
    else:
        with pytest.raises(expected):
            sanitize_clause(sql, engine)


def test_sanitize_clause_wraps_bare_tokenizer_exceptions(
    mocker: MockerFixture,
) -> None:
    """
    Regression test for a 500: some dialect tokenizers (e.g.
    Athena's, composed from Trino's and Hive's) can raise bare exceptions
    like ``NameError`` instead of a ``SqlglotError`` subclass. Those must be
    wrapped into ``QueryClauseValidationException`` rather than propagating
    as an unhandled 500 out of ``ChartDataRestApi.data``.

    Only the comment normalizer's tokenizer is broken here: parsing the clause
    first has to succeed for the normalizer to be reached at all.
    """
    real_init = _CommentNormalizer.__init__

    def broken_init(self: _CommentNormalizer, *args: Any, **kwargs: Any) -> None:
        # Build the normalizer for real, then break only its lexer, so the
        # initial parse of the clause is untouched.
        mocker.patch.object(
            Dialect.get_or_raise(args[2]).__class__,
            "tokenize",
            side_effect=NameError("name '_TrinoTokenizer' is not defined"),
        )
        real_init(self, *args, **kwargs)

    mocker.patch.object(_CommentNormalizer, "__init__", broken_init)
    with pytest.raises(QueryClauseValidationException):
        sanitize_clause("1 = 1", "trino")


@pytest.mark.parametrize(
    "engine",
    ["postgresql", "redshift", "cockroachdb", "netezza", "hana", "base", "mysql"],
)
def test_sanitize_clause_preserves_aggregation_semantics(engine: str) -> None:
    """
    Regression test for https://github.com/apache/superset/issues/36113.

    `sanitize_clause` must not silently rewrite a user-authored expression. The
    Postgres SQLGlot dialect (which several engines borrow) rewrites
    ``ROUND(AVG(x), n)`` to ``ROUND(CAST(AVG(x) AS DECIMAL), n)`` at generation
    time. On engines whose unqualified ``DECIMAL`` defaults to scale 0 (e.g.
    Redshift, Netezza) the injected cast rounds the aggregate to an integer
    *before* the explicit ``ROUND``, producing wrong results.

    The clause must be returned unchanged regardless of the engine dialect.
    """
    clause = "ROUND(AVG(col), 4)"
    sanitized = sanitize_clause(clause, engine)
    assert "CAST" not in sanitized.upper(), (
        f"sanitize_clause injected a cast for engine {engine!r}: {sanitized!r}"
    )
    assert sanitized == clause


@pytest.mark.parametrize(
    "engine",
    ["postgresql", "redshift", "cockroachdb", "netezza", "hana", "base", "mysql"],
)
def test_sanitize_clause_preserves_aggregation_semantics_with_comment(
    engine: str,
) -> None:
    """
    Regression test for https://github.com/apache/superset/issues/36113.

    A clause that contains a comment takes the re-rendering branch of
    ``sanitize_clause``. That branch must normalize comments using the *base*
    dialect rather than the engine dialect, so it must not re-apply the Postgres
    ``ROUND(AVG(x), n)`` -> ``ROUND(CAST(AVG(x) AS DECIMAL), n)`` rewrite that
    truncates results on engines where ``DECIMAL`` defaults to scale 0.
    """
    clause = "ROUND(AVG(col), 4) /* precise_count_distinct=true */"
    sanitized = sanitize_clause(clause, engine)
    assert "CAST" not in sanitized.upper(), (
        f"sanitize_clause injected a cast for engine {engine!r}: {sanitized!r}"
    )
    # The comment-handling branch must preserve the user-authored expression and
    # comment payload, not just avoid the cast (otherwise dropping the comment or
    # rewriting the clause entirely would still pass the assertion above).
    assert "ROUND(AVG(col), 4)" in sanitized, (
        f"sanitize_clause rewrote the clause for engine {engine!r}: {sanitized!r}"
    )
    assert "precise_count_distinct=true" in sanitized, (
        f"sanitize_clause dropped the comment for engine {engine!r}: {sanitized!r}"
    )


def _lexer_tokens(sql: str, engine: str) -> list[tuple[Any, str]]:
    """
    The ``(type, text)`` tokens of ``sql`` per the engine's lexer.

    The lexer skips comments and whitespace, so this compares SQL syntax
    independently of both.
    """
    dialect = Dialect.get_or_raise(SQLGLOT_DIALECTS.get(engine))
    return [(token.token_type, token.text) for token in dialect.tokenize(sql)]


COMMENTED_ENGINE_CLAUSES = [
    pytest.param(
        "postgresql",
        """SUM(quantity) FILTER (
  WHERE size IN ('Small', 'Medium') -- only small/medium
    AND NOT ARRAY[product_line] && ARRAY['No', 'Ships']
) > 1""",
        """SUM(quantity) FILTER (
  WHERE size IN ('Small', 'Medium')
    AND NOT ARRAY[product_line] && ARRAY['No', 'Ships']
) > 1""",
        "only small/medium",
        id="postgresql-array-line-comment",
    ),
    pytest.param(
        "postgresql",
        "NOT ARRAY[product_line] && ARRAY['No', 'Ships'] /* block comment */",
        "NOT ARRAY[product_line] && ARRAY['No', 'Ships']",
        "block comment",
        id="postgresql-array-block-comment",
    ),
    pytest.param(
        "postgresql",
        "payload->>'key' = 'value' -- json operator",
        "payload->>'key' = 'value'",
        "json operator",
        id="postgresql-json-operator",
    ),
    pytest.param(
        "mysql",
        "`my col` > 1 -- quoted identifier",
        "`my col` > 1",
        "quoted identifier",
        id="mysql-quoted-identifier",
    ),
]


@pytest.mark.parametrize(
    "engine, clause, uncommented_clause, comment", COMMENTED_ENGINE_CLAUSES
)
def test_sanitize_clause_with_comment_preserves_engine_syntax(
    engine: str, clause: str, uncommented_clause: str, comment: str
) -> None:
    """
    A clause that contains a comment must keep its engine-specific syntax.

    Comment normalization must not re-render the clause with a dialect other than
    the engine's. Rendering with the base dialect turns Postgres ``ARRAY[...]``
    into ``ARRAY(...)`` (a sub-query to Postgres), ``->>`` into
    ``JSON_EXTRACT_SCALAR``, and MySQL backtick identifiers into double-quoted
    strings.

    Syntax is compared as lexer tokens, so neither the placement of comments nor
    insignificant whitespace is pinned.
    """
    sanitized = sanitize_clause(clause, engine)
    assert _lexer_tokens(sanitized, engine) == _lexer_tokens(
        uncommented_clause, engine
    ), f"sanitize_clause changed the syntax for engine {engine!r}: {sanitized!r}"


@pytest.mark.parametrize(
    "clause, expected",
    [
        pytest.param(
            "EXISTS (SELECT 1 FROM sales.marts.orders) -- note",
            "EXISTS (SELECT 1 FROM sales.marts.orders) /* note */",
            id="lowercase-catalog",
        ),
        pytest.param(
            "EXISTS (SELECT 1 FROM Sales.Marts.Orders) /* note */",
            "EXISTS (SELECT 1 FROM Sales.Marts.Orders) /* note */",
            id="mixed-case-catalog",
        ),
        pytest.param(
            "(SELECT MAX(id) FROM sales.marts.orders) > 1 -- note",
            "(SELECT MAX(id) FROM sales.marts.orders) > 1 /* note */",
            id="scalar-subquery",
        ),
        pytest.param(
            "EXISTS (SELECT 1 FROM SALES.marts.orders) -- note",
            "EXISTS (SELECT 1 FROM SALES.marts.orders) /* note */",
            id="uppercase-catalog",
        ),
        pytest.param(
            'EXISTS (SELECT 1 FROM "sales".marts.orders) -- note',
            'EXISTS (SELECT 1 FROM "sales".marts.orders) /* note */',
            id="quoted-catalog",
        ),
        pytest.param(
            "EXISTS (SELECT 1 FROM sales.marts.orders)",
            "EXISTS (SELECT 1 FROM sales.marts.orders)",
            id="no-comment",
        ),
    ],
)
def test_sanitize_clause_keeps_the_spelling_of_snowflake_catalogs(
    clause: str, expected: str
) -> None:
    """
    A commented clause that names a catalog keeps the catalog as written.

    Building a ``SQLStatement`` folds unquoted Snowflake catalogs to uppercase in
    its own syntax tree, which is not the tree the normalized clause is checked
    against, and the text of the clause is not changed by that.
    """
    sanitized = sanitize_clause(clause, "snowflake")
    assert sanitized == expected
    assert _lexer_tokens(sanitized, "snowflake") == _lexer_tokens(clause, "snowflake")
    assert sanitize_clause(sanitized, "snowflake") == sanitized


def test_snowflake_statement_still_folds_catalogs_after_sanitize_clause() -> None:
    """
    Sanitizing a clause leaves how a ``SQLStatement`` spells catalogs unchanged.
    """
    sanitize_clause("EXISTS (SELECT 1 FROM sales.marts.orders) -- note", "snowflake")
    statement = SQLStatement("SELECT * FROM sales.marts.orders", "snowflake")
    assert statement._parsed.find(exp.Table).catalog == "SALES"
    assert statement.tables == {Table("orders", "marts", "SALES")}


@pytest.mark.parametrize(
    "engine, clause, uncommented_clause, comment", COMMENTED_ENGINE_CLAUSES
)
def test_sanitize_clause_with_comment_is_safe_to_embed(
    engine: str, clause: str, uncommented_clause: str, comment: str
) -> None:
    """
    A normalized comment is retained and cannot comment out SQL after the clause.

    The clause is embedded in a larger query with its closing parenthesis on the
    same line, so a surviving line comment would swallow it.
    """
    sanitized = sanitize_clause(clause, engine)
    assert comment in sanitized
    embedded = _lexer_tokens(f"SELECT 1 WHERE ({sanitized}) AND 1 = 1", engine)
    assert [text for _, text in embedded[-5:]] == [")", "AND", "1", "=", "1"]


@pytest.mark.parametrize(
    "engine, clause",
    [
        ("mysql", "a = 1 # note"),
        ("mysql", "a = 1 -- note"),
        ("postgresql", "a = 1 -- note /* nested"),
        ("postgresql", "a = 1 -- note */ AND b = 2"),
        ("postgresql", "a = 1 /* x */ -- y"),
        ("base", "a = 1 -- note"),
    ],
)
def test_sanitize_clause_with_line_comment_is_safe_to_embed(
    engine: str, clause: str
) -> None:
    """
    Line comments are normalized so that they cannot comment out SQL after them.
    """
    sanitized = sanitize_clause(clause, engine)
    embedded = _lexer_tokens(f"SELECT 1 WHERE ({sanitized}) AND 1 = 1", engine)
    assert [text for _, text in embedded[-5:]] == [")", "AND", "1", "=", "1"]
    assert "--" not in sanitized
    assert "#" not in sanitized


@pytest.mark.parametrize(
    "engine, clause, marker",
    [
        ("mysql", "a = 1 /*! + 2 */", "/*!"),
        ("mysql", "a = 1 /*M! + 2 */", "/*M!"),
        ("mysql", "a = 1 /*!50000 + 2 */", "/*!"),
        ("mysql", "a = 1 /*+ SET_VAR(sql_mode='') */", "/*+"),
        ("postgresql", "a = 1 /*+ Leading(t) */", "/*+"),
    ],
)
def test_sanitize_clause_keeps_comments_inert(
    engine: str, clause: str, marker: str
) -> None:
    """
    Comments that some engines act on (version-conditional ``/*!`` and ``/*M!``
    comments, optimizer-hint ``/*+`` comments) are normalized into plain comments.

    The lexer reads all of them as comments, so they must not be passed through
    in a form the database would execute.
    """
    sanitized = sanitize_clause(clause, engine)
    assert marker not in sanitized
    assert "/*" in sanitized


CASE_SENSITIVE_TOKEN_TYPES = {
    TokenType.IDENTIFIER,
    TokenType.VAR,
    *(token_type for token_type in TokenType if token_type.name.endswith("STRING")),
}


@pytest.mark.parametrize(
    "engine, clause, uncommented_clause",
    [
        pytest.param(
            "mysql",
            "REPLACE(name, 'a', 'b') = 'c'",
            "REPLACE(name, 'a', 'b') = 'c'",
            id="mysql-function",
        ),
        pytest.param(
            "mysql",
            "/* note */ REPLACE(name, 'a', 'b') = 'c'",
            "REPLACE(name, 'a', 'b') = 'c'",
            id="mysql-function-leading-comment",
        ),
        pytest.param(
            "mariadb",
            "/* note */ REPLACE(name, 'a', 'b') = 'c'",
            "REPLACE(name, 'a', 'b') = 'c'",
            id="mariadb-function-leading-comment",
        ),
        pytest.param(
            "postgresql",
            "explain > 0",
            "explain > 0",
            id="postgresql-column",
        ),
        pytest.param(
            "postgresql",
            "/* note */ explain > 0",
            "explain > 0",
            id="postgresql-column-leading-comment",
        ),
        pytest.param(
            "redshift",
            "/* note */ explain > 0",
            "explain > 0",
            id="redshift-column-leading-comment",
        ),
    ],
)
def test_sanitize_clause_accepts_expression_that_starts_with_a_statement_keyword(
    engine: str, clause: str, uncommented_clause: str
) -> None:
    """
    An expression whose first word is also a statement keyword is a valid clause.

    On its own, sqlglot reads some of these (a ``REPLACE(...)`` call in MySQL, a
    column named ``explain`` in PostgreSQL) as an opaque command. Wherever a
    clause is embedded they are ordinary expressions, so they must still be
    accepted, with their syntax and any comment intact.

    Keywords are compared case-insensitively; string literals, quoted
    identifiers and names are compared as written.
    """

    def folded(sql: str) -> list[tuple[Any, str]]:
        return [
            (
                token_type,
                text if token_type in CASE_SENSITIVE_TOKEN_TYPES else text.upper(),
            )
            for token_type, text in _lexer_tokens(f"SELECT {sql}", engine)
        ]

    sanitized = sanitize_clause(clause, engine)
    assert folded(sanitized) == folded(uncommented_clause)
    assert ("note" in sanitized) == ("note" in clause)
    embedded = _lexer_tokens(f"SELECT 1 WHERE ({sanitized}) AND 1 = 1", engine)
    assert [text for _, text in embedded[-5:]] == [")", "AND", "1", "=", "1"]


def _normalized(engine: str, clause: str) -> str:
    """
    ``sanitize_clause(clause, engine)``, after checking what holds for any clause
    that has comments: the result has the clause's syntax (comments, whitespace
    and trailing terminators aside), cannot comment out SQL that follows it, and
    normalizes to itself.
    """
    sanitized = sanitize_clause(clause, engine)
    _, dialect = SQLStatement._parse_with_dialect(clause, engine)
    lexer = Dialect.get_or_raise(dialect)

    def syntax(sql: str) -> list[tuple[Any, str]]:
        tokens = lexer.tokenize(f"SELECT 1 WHERE {sql}")
        while tokens and tokens[-1].token_type == TokenType.SEMICOLON:
            tokens.pop()
        return [(token.token_type, token.text) for token in tokens]

    assert syntax(sanitized) == syntax(clause)
    embedded = lexer.tokenize(f"SELECT 1 WHERE ({sanitized}) AND 1 = 1")
    assert [token.text for token in embedded[-5:]] == [")", "AND", "1", "=", "1"]
    assert sanitize_clause(sanitized, engine) == sanitized
    return sanitized


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("base", "`my/*col*/` > 1", "`my/*col*/` > 1"),
        ("base", "`my#col` > 1", "`my#col` > 1"),
        ("base", "`my/*col*/` > 1 -- c", "`my/*col*/` > 1 /* c */"),
        ("base", "`my#col` > 1 /* c */", "`my#col` > 1 /* c */"),
        ("timescaledb", "`my/*col*/` > 1", "`my/*col*/` > 1"),
        ("timescaledb", "`my#col` > 1", "`my#col` > 1"),
        ("timescaledb", "`my/*col*/` > 1 -- c", "`my/*col*/` > 1 /* c */"),
        ("timescaledb", "`my#col` > 1 /* c */", "`my#col` > 1 /* c */"),
        ("mysql", "`my/*col*/` > 1 -- c", "`my/*col*/` > 1 /* c */"),
        ("mysql", "`my#col` > 1 /* c */", "`my#col` > 1 /* c */"),
        ("mysql", "`my--col` > 1 /* c */", "`my--col` > 1 /* c */"),
        ("mysql", "`my--col` > 1\n-- c", "`my--col` > 1\n/* c */"),
        ("bigquery", "`my/*col*/` > 1 -- c", "`my/*col*/` > 1 /* c */"),
        ("bigquery", "`my#col` > 1 /* c */", "`my#col` > 1 /* c */"),
        ("bigquery", "`my--col` > 1 /* c */", "`my--col` > 1 /* c */"),
        ("bigquery", "`my--col` > 1\n-- c", "`my--col` > 1\n/* c */"),
    ],
)
def test_sanitize_clause_reads_comments_with_the_dialect_that_parsed_the_clause(
    engine: str, clause: str, expected: str
) -> None:
    """
    Comment markers inside backtick identifiers are not comments, in the engines
    whose lexer quotes with backticks and in the base dialect when it falls back
    to MySQL to parse them.
    """
    assert _normalized(engine, clause) == expected


@pytest.mark.parametrize("engine", ["base", "timescaledb"])
@pytest.mark.parametrize("clause", ["`my--col` > 1", "`my--col` > 1 -- c"])
def test_sanitize_clause_rejects_dashes_in_backticks_without_a_backtick_lexer(
    engine: str, clause: str
) -> None:
    """
    Where the lexer does not quote with backticks, ``--`` inside one starts a
    comment and where that comment ends cannot be told, so the clause is rejected
    rather than guessed at.
    """
    with pytest.raises(QueryClauseValidationException):
        sanitize_clause(clause, engine)


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("postgresql", "col = 'foo' -- note\n'bar'", "col = 'foo' \n'bar' /* note */"),
        ("redshift", "col = 'foo' -- note\n'bar'", "col = 'foo' \n'bar' /* note */"),
        ("timescaledb", "col = 'foo' -- note\n'bar'", "col = 'foo' \n'bar' /* note */"),
        ("mysql", "col = 'foo' -- note\n'bar'", "col = 'foo' \n'bar' /* note */"),
        ("base", "col = 'foo' -- note\n'bar'", "col = 'foo' \n'bar' /* note */"),
        ("bigquery", "col = 'foo' # note\n'bar'", "col = 'foo' \n'bar' /* note */"),
        ("snowflake", "col = 'foo' // note\n'bar'", "col = 'foo' \n'bar' /* note */"),
        (
            "postgresql",
            "col = 'foo' -- note\r\n'bar'",
            "col = 'foo' \r\n'bar' /* note */",
        ),
        (
            "postgresql",
            "col = 'foo' /* note */\n'bar'",
            "col = 'foo' \n'bar' /* note */",
        ),
        (
            "postgresql",
            "col = 'foo'\n/* note */ 'bar'",
            "col = 'foo'\n 'bar' /* note */",
        ),
        (
            "postgresql",
            "col = 'foo' -- n1\n'bar' -- n2\n'baz'",
            "col = 'foo' \n'bar' \n'baz' /* n1 */ /* n2 */",
        ),
        (
            "postgresql",
            "col = 'foo' -- n1\n'bar' -- n2\n'baz' AND x = 1",
            "col = 'foo' \n'bar' \n'baz' /* n1 */ /* n2 */ AND x = 1",
        ),
        ("postgresql", "col = 'foo'/**/'bar'", "col = 'foo' 'bar' /* */"),
        (
            "postgresql",
            "col IN ('a' -- x\n'b', 'c')",
            "col IN ('a' \n'b' /* x */ , 'c')",
        ),
    ],
)
def test_sanitize_clause_moves_comments_out_of_adjacent_string_literals(
    engine: str, clause: str, expected: str
) -> None:
    """
    Adjacent string literals are one value, and PostgreSQL accepts a comment
    between them only if it is a line comment followed by a newline. Comments in
    such a gap move to after the last literal; whitespace stays where it was.
    """
    sanitized = _normalized(engine, clause)
    assert sanitized == expected
    dialect = Dialect.get_or_raise(SQLGLOT_DIALECTS.get(engine))
    tokens = dialect.tokenize(sanitized)
    for previous, token in zip(tokens, tokens[1:], strict=False):
        if previous.token_type == token.token_type == TokenType.STRING:
            assert "/*" not in sanitized[previous.end + 1 : token.start]


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("mysql", "a = 1--1", "a = 1--1"),
        ("mysql", "a = 1-- c", "a = 1 /* c */"),
        ("mysql", "a = 1--\tc", "a = 1 /*\tc */"),
        ("mysql", "a = 1 # c", "a = 1 /* c */"),
        ("mysql", "a = 1 --c", "a = 1 --c"),
        ("snowflake", "a = 1 // c\n AND b = 2", "a = 1 /* c */\n AND b = 2"),
        ("clickhouse", "a = 1 # c", "a = 1 /* c */"),
        ("clickhouse", "a = 1 #! c", "a = 1 /* c */"),
        ("postgresql", "a /* x /* y */ z */ AND b", "a /* x / * y * / z */ AND b"),
        (
            "clickhouse",
            "a /* x /* y */ z */ AND b -- c",
            "a /* x / * y * / z */ AND b /* c */",
        ),
        ("mysql", "a /* x /* y */ AND b", "a /* x / * y */ AND b"),
        ("mysql", "a /* x /* y */ AND b -- c", "a /* x / * y */ AND b /* c */"),
    ],
)
def test_sanitize_clause_follows_the_comment_syntax_of_the_dialect(
    engine: str, clause: str, expected: str
) -> None:
    """
    What is a comment, and where it ends, is decided by the engine's lexer: MySQL
    needs whitespace after ``--``, Snowflake has ``//``, ClickHouse and MySQL have
    ``#``, and only some dialects nest block comments.
    """
    assert _normalized(engine, clause) == expected


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("mysql", "x = 'it\\'s -- x' -- real", "x = 'it\\'s -- x' /* real */"),
        ("mysql", 'x = "q\\" -- x" # real', 'x = "q\\" -- x" /* real */'),
        ("mysql", "x = 'a\\\\' -- real", "x = 'a\\\\' /* real */"),
        ("bigquery", "x = 'it\\'s # x' # real", "x = 'it\\'s # x' /* real */"),
        ("postgresql", "x = '-- x'", "x = '-- x'"),
        ("postgresql", "x = '/* x */' /* real */", "x = '/* x */' /* real */"),
        (
            "postgresql",
            "x = $$ -- x /* y $$ -- real",
            "x = $$ -- x /* y $$ /* real */",
        ),
        ("postgresql", '"col--x" = 1 -- c', '"col--x" = 1 /* c */'),
    ],
)
def test_sanitize_clause_leaves_comment_markers_in_quoted_text_alone(
    engine: str, clause: str, expected: str
) -> None:
    """
    Comment markers inside string literals, quoted identifiers and dollar-quoted
    strings are data, including after a backslash escape.
    """
    assert _normalized(engine, clause) == expected


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("postgresql", "a = 1 -- a\r\n  AND b = 2", "a = 1 /* a */\r\n  AND b = 2"),
        ("postgresql", "a\t=\t1\t--\tc\n\tAND\tb", "a\t=\t1\t/*\tc */\n\tAND\tb"),
        (
            "postgresql",
            "café = 'naïve ☃' -- ünicode 😀",
            "café = 'naïve ☃' /* ünicode 😀 */",
        ),
        ("postgresql", "a = 1 -- x y\nAND b = 2", "a = 1 /* x y */\nAND b = 2"),
        ("postgresql", "a = 1 --", "a = 1 /* */"),
        ("postgresql", "a = 1 /**/", "a = 1 /* */"),
        ("postgresql", "a/**/=/**/1", "a /* */ = /* */ 1"),
        ("postgresql", "  a = 1 -- c  \n  ", "  a = 1 /* c  */"),
        ("postgresql", "a = 1 -- a\rAND b = 2", "a = 1 /* a */\rAND b = 2"),
        ("mysql", "a = 1 -- a\rAND b = 2", "a = 1 /* a\rAND b = 2 */"),
        (
            "postgresql",
            "a = 1 -- a\n-- b\n/* c */ -- d",
            "a = 1 /* a */\n/* b */\n/* c */ /* d */",
        ),
        ("postgresql", "-- lead\na = 1", "/* lead */\na = 1"),
        ("postgresql", "/* lead */ a = 1", "/* lead */ a = 1"),
        ("postgresql", "a/**/AND/**/b", "a /* */ AND /* */ b"),
        ("postgresql", "1 -/**/- 2", "1 - /* */ - 2"),
    ],
)
def test_sanitize_clause_keeps_whitespace_where_it_was(
    engine: str, clause: str, expected: str
) -> None:
    """
    Only the comments change: tabs, line breaks (including the one that ends a
    line comment), unicode and the spacing around comments are kept, and a
    comment never joins the tokens next to it. Whether a lone carriage return
    ends a line comment is the lexer's call.
    """
    assert _normalized(engine, clause) == expected


@pytest.mark.parametrize("engine", ["postgresql", "mysql", "base"])
@pytest.mark.parametrize(
    "clause",
    ["-- only a comment", "/* only */", "a = 1 -- c\n; b = 2 -- d"],
)
def test_sanitize_clause_rejects_clauses_that_are_not_one_expression(
    engine: str, clause: str
) -> None:
    with pytest.raises(QueryClauseValidationException):
        sanitize_clause(clause, engine)


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("postgresql", "col=1;", "col=1"),
        ("postgresql", "col=1;;", "col=1"),
        ("postgresql", "col=1; -- c", "col=1 /* c */"),
        ("postgresql", "col = 1 ;/*a*/;/*b*/ -- c", "col = 1 /* a */ /* b */ /* c */"),
        ("postgresql", "col=1 -- c\n;", "col=1 /* c */"),
        ("postgresql", "; col=1 -- c", "; col=1 /* c */"),
        ("mysql", "col=1; # c", "col=1 /* c */"),
    ],
)
def test_sanitize_clause_drops_trailing_terminators(
    engine: str, clause: str, expected: str
) -> None:
    """
    Callers embed the clause in a larger fragment, where a trailing ``;`` would
    be a syntax error, also when comments surround it.
    """
    assert _normalized(engine, clause) == expected


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        (engine, clause, expected)
        for engine in ("postgresql", "mysql")
        for clause, expected in [
            ("a = 1 -- note /* nested", "a = 1 /* note / * nested */"),
            ("a = 1 -- note */ x", "a = 1 /* note * / x */"),
            ("a = 1 -- note /* x */ y", "a = 1 /* note / * x * / y */"),
            ("a = 1 /* x -- y */", "a = 1 /* x -- y */"),
            ("a = 1 -- */\nAND b = 2", "a = 1 /* * / */\nAND b = 2"),
            ("a = 1 -- /*\nAND b = 2 -- */", "a = 1 /* / * */\nAND b = 2 /* * / */"),
        ]
    ],
)
def test_sanitize_clause_neutralizes_comment_delimiters_in_comment_text(
    engine: str, clause: str, expected: str
) -> None:
    """
    The text of a line comment can contain ``*/`` or ``/*``; it is rewritten so
    that it neither ends the new block comment early nor opens a nested one.
    """
    assert _normalized(engine, clause) == expected


@pytest.mark.parametrize(
    "clause, expected",
    [
        ("a = 1 /*! + 2 */", "a = 1 /* ! + 2 */"),
        ("a = 1 /*!50000 + 2 */", "a = 1 /* !50000 + 2 */"),
        ("a = 1 /*M! + 2 */", "a = 1 /* M! + 2 */"),
        ("a = 1 /*T! + 2 */", "a = 1 /* T! + 2 */"),
        ("a = 1 /*\n! + 2 */", "a = 1 /*\n! + 2 */"),
        ("a = 1 /*!*/ AND b", "a = 1 /* ! */ AND b"),
        ("a = 1 /*!!*/", "a = 1 /* !! */"),
        ("a = 1 /*! + 2 */ -- c", "a = 1 /* ! + 2 */ /* c */"),
    ],
)
def test_sanitize_clause_pads_version_conditional_comments(
    clause: str, expected: str
) -> None:
    """
    MySQL runs the text of ``/*!`` (and MariaDB's ``/*M!``) comments; padding the
    start of the text turns them into plain comments.
    """
    assert _normalized("mysql", clause) == expected


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("mysql", "a = 1 /*+ x */", "a = 1 /* x */"),
        ("mysql", "SELECT /*+ x */ a", "SELECT /*+ x */ a"),
        ("mysql", "SELECT /*+ x */ a -- c", "SELECT /*+ x */ a /* c */"),
        (
            "mysql",
            "SELECT\n-- c\n/*+ h */ a FROM t",
            "SELECT\n/* c */\n/*+ h */ a FROM t",
        ),
        ("oracle", "SELECT /*+ x */ a FROM t -- c", "SELECT /*+ x */ a FROM t /* c */"),
        ("base", "SELECT /*+ x */ a -- c", "SELECT /*+ x */ a /* c */"),
        ("postgresql", "SELECT /*+ x */ a", "SELECT /* + x */ a"),
    ],
)
def test_sanitize_clause_treats_hints_as_part_of_the_statement(
    engine: str, clause: str, expected: str
) -> None:
    """
    A hint directly after ``SELECT`` is a token of the statement and is kept as
    written, as it always was; anywhere else ``/*+`` is an ordinary comment.
    """
    assert sanitize_clause(clause, engine) == expected


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("timescaledb", "tags = ARRAY['a','b'] -- c", "tags = ARRAY['a','b'] /* c */"),
        ("yugabytedb", "x::int > 1 -- c", "x::int > 1 /* c */"),
        ("postgresql", "payload->>'k' = 'v' -- c", "payload->>'k' = 'v' /* c */"),
        ("postgresql", "x = ANY(ARRAY[1,2]) -- c", "x = ANY(ARRAY[1,2]) /* c */"),
        (
            "postgresql",
            "created_at::date = '2020-01-01' -- c",
            "created_at::date = '2020-01-01' /* c */",
        ),
        (
            "snowflake",
            "v:a.b::string = 'x' -- c",
            "v:a.b::string = 'x' /* c */",
        ),
        ("bigquery", "`my col` = 1 -- c", "`my col` = 1 /* c */"),
        ("mysql", "a / b > 1 -- c", "a / b > 1 /* c */"),
        ("mysql", "x REGEXP '^a' -- c", "x REGEXP '^a' /* c */"),
        (
            "clickhouse",
            "toStartOfMonth(ts) = '2020-01-01' -- c",
            "toStartOfMonth(ts) = '2020-01-01' /* c */",
        ),
    ],
)
def test_sanitize_clause_keeps_engine_syntax_next_to_a_comment(
    engine: str, clause: str, expected: str
) -> None:
    """
    Engine-specific syntax is kept as written, including on engines that have no
    sqlglot dialect of their own.
    """
    assert _normalized(engine, clause) == expected


@pytest.mark.parametrize(
    "engine, clause, rewritten",
    [
        ("postgresql", "a = 1 -- c", "a = 1 -- c"),
        ("mysql", "a = 1 -- c", "a = 1 /*! c */"),
        ("mysql", "a = 1 -- c", "a = 1 /*+ c */"),
        ("postgresql", "a = 1 -- c", "a = 1"),
        ("postgresql", "a = 1 -- c", "a = 1 /* c */ /* c */"),
        ("postgresql", "a = 1 -- c", "a = 2 /* c */"),
        ("postgresql", "a = 1 -- c", "a = 1 /* c"),
        ("postgresql", "a = 1 -- note /* nested", "a = 1 /* note /* nested */"),
        ("postgresql", "a/**/AND/**/b", "aANDb"),
        ("postgresql", "a = 1 -- c\nAND b = 2", "a = 1 /* c */ AND b = 2"),
        (
            "postgresql",
            "col = 'foo' -- note\n'bar'",
            "col = 'foo' /* note */\n'bar'",
        ),
        ("mysql", "`my/*col*/` > 1 -- c", "`my /* col */ ` > 1 /* c */"),
    ],
)
def test_sanitize_clause_rejects_a_rewrite_that_changes_more_than_comments(
    monkeypatch: pytest.MonkeyPatch, engine: str, clause: str, rewritten: str
) -> None:
    """
    The rewritten clause is checked independently of the rewrite: a live line
    comment, a version-conditional or hint comment, a lost or added comment, a
    changed token, an unterminated comment, tokens joined by a removed comment,
    a lost line break, a comment between adjacent string literals, or text read
    with the wrong dialect is an error, not a result.
    """
    monkeypatch.setattr(
        _CommentNormalizer, "_rewrite", lambda self, gap_items: rewritten
    )
    with pytest.raises(QueryClauseValidationException):
        sanitize_clause(clause, engine)


def test_sanitize_clause_rejects_an_unreadable_expression_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    A clause read after ``SELECT 1 WHERE`` is checked against that context too.
    """
    monkeypatch.setattr("superset.sql.parse._EXPRESSION_CONTEXT_TOKENS", 2)
    with pytest.raises(QueryClauseValidationException):
        sanitize_clause("/* note */ explain > 0", "postgresql")


def test_sqlstatement_rejects_a_script_of_several_statements() -> None:
    """
    A single statement is required when a ``SQLStatement`` is built from text.
    """
    with pytest.raises(SupersetParseError, match="exactly one statement"):
        SQLStatement("SELECT 1; SELECT 2", "postgresql")


@pytest.mark.parametrize(
    "statements",
    [
        pytest.param([exp.Command(this="SHOW")], id="command"),
        pytest.param([parse_one("SELECT 1"), parse_one("SELECT 2")], id="several"),
    ],
)
def test_sanitize_clause_reads_a_clause_as_an_expression_only_if_it_is_one(
    monkeypatch: pytest.MonkeyPatch, statements: list[exp.Expression]
) -> None:
    """
    A clause that is not read as exactly one expression after ``SELECT 1 WHERE``
    is handled as a command, and is returned as written, with its comment
    normalized like any other.
    """
    parse = SQLStatement._parse_with_dialect

    def parse_with_dialect(script: str, engine: str) -> Any:
        if script.startswith(_EXPRESSION_CONTEXT):
            return statements, "postgres"
        return parse(script, engine)

    monkeypatch.setattr(
        SQLStatement, "_parse_with_dialect", staticmethod(parse_with_dialect)
    )
    assert (
        sanitize_clause("/* note */ EXPLAIN > 0", "postgresql")
        == "/* note */ EXPLAIN > 0"
    )


def _assert_rejected_because(clause: str, engine: str, reason: str) -> None:
    """
    ``sanitize_clause`` rejects the clause, and the cause is the given check.
    """
    with pytest.raises(QueryClauseValidationException) as excinfo:
        sanitize_clause(clause, engine)
    assert isinstance(excinfo.value.__cause__, _CommentRewriteError)
    assert str(excinfo.value.__cause__) == reason


def test_sanitize_clause_rejects_a_clause_whose_normalized_form_is_too_long(
    mocker: MockerFixture,
) -> None:
    """
    The normalized clause is parsed again, so it is held to the same length cap
    as the clause, and a comment gains characters when it becomes a block comment.
    """
    mocker.patch("superset.config.SQL_MAX_PARSE_LENGTH", 12)
    mocker.patch("superset.sql.parse.has_app_context", return_value=False)
    assert sanitize_clause("a = 1", "postgresql") == "a = 1"
    _assert_rejected_because("a = 1 -- c", "postgresql", "output does not parse")


def test_sanitize_clause_rejects_a_clause_that_parses_differently_when_normalized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    The normalized clause must parse to the statement the clause was validated as.
    """
    parse = SQLStatement._parse_statement_with_dialect

    def parse_statement_with_dialect(statement: str, engine: str) -> Any:
        return exp.Null(), parse(statement, engine)[1]

    monkeypatch.setattr(
        SQLStatement,
        "_parse_statement_with_dialect",
        staticmethod(parse_statement_with_dialect),
    )
    _assert_rejected_because("a = 1 -- c", "postgresql", "parse tree changed")


@pytest.mark.parametrize(
    "clause, alter, reason",
    [
        pytest.param(
            "a = 1 -- c\nAND b = 2 /* d */",
            lambda tokens, bodies: (tokens, bodies[:1]),
            "text between tokens",
            id="comment-not-reported",
        ),
        pytest.param(
            "a = 1 -- c",
            lambda tokens, bodies: (tokens, [*bodies, "extra"]),
            "comment not found in the text",
            id="comment-not-in-the-text",
        ),
        pytest.param(
            "a = 1 -- c\nAND b",
            lambda tokens, bodies: (
                [*tokens[:-1], Token(TokenType.SEMICOLON, "b", 1, 1, 15, 15)],
                bodies,
            ),
            "dropped token is not a terminator",
            id="dropped-token-is-not-a-terminator",
        ),
    ],
)
def test_sanitize_clause_rejects_comments_that_do_not_match_the_lexer_report(
    monkeypatch: pytest.MonkeyPatch, clause: str, alter: Any, reason: str
) -> None:
    """
    The comments the lexer reports must be exactly the ones found in the text, and
    only statement terminators may be dropped from its end. Each is rejected by
    its own check, not by a later one that happens to reject the same output.
    """
    lex = _CommentNormalizer._lex
    monkeypatch.setattr(
        _CommentNormalizer, "_lex", lambda self, text: alter(*lex(self, text))
    )
    _assert_rejected_because(clause, "postgresql", reason)


def test_comment_normalizer_rejects_a_token_that_spans_the_clause_boundary() -> None:
    """
    A prefix that does not end where a token ends cannot be told apart from the
    clause that follows it.
    """
    with pytest.raises(_CommentRewriteError, match="token spans the clause boundary"):
        _CommentNormalizer(
            "explain > 0", "postgresql", "postgres", exp.Null(), "SELECT 1 WHERE"
        )


def test_comment_bodies_rejects_a_hint_that_is_not_a_comment_of_its_token() -> None:
    """
    An optimizer hint token is a comment of its own, whose body the lexer reports.
    """
    lexer = Dialect.get_or_raise("mysql")
    tokens = lexer.tokenize("SELECT /*+ x */ 1")
    hint_start = lexer.tokenizer_class.HINT_START
    assert _comment_bodies(tokens, hint_start) == []
    next(t for t in tokens if t.token_type == TokenType.HINT).comments = []
    with pytest.raises(_CommentRewriteError, match="unrecognized optimizer hint"):
        _comment_bodies(tokens, hint_start)


@pytest.mark.parametrize("text, start", [("a = 1", 0), ("a", 2)])
def test_token_gaps_rejects_tokens_that_do_not_tile_the_text(
    text: str, start: int
) -> None:
    """
    Tokens must follow each other in the text, and lie within it.
    """
    tokens = Dialect.get_or_raise("postgres").tokenize("a = 1")
    tokens[1].start = start
    with pytest.raises(_CommentRewriteError, match="tokens do not tile the text"):
        _token_gaps(text, tokens)


def test_token_gaps_rejects_a_zero_length_token() -> None:
    """
    A token covers at least one character: its end is inclusive, so an end just
    before its start is an empty span that cannot occur in a tiling of the text.
    """
    tokens = Dialect.get_or_raise("postgres").tokenize("a = 1")
    tokens[1].end = tokens[1].start - 1
    with pytest.raises(_CommentRewriteError, match="tokens do not tile the text"):
        _token_gaps("a = 1", tokens)


def test_comment_writer_ignores_empty_text() -> None:
    """
    Writing nothing adds nothing, not even a separating space.
    """
    writer = _CommentWriter(Dialect.get_or_raise("postgres").generator())
    writer.write("")
    writer.write("a")
    writer.write("", comment=True)
    writer.write("b")
    assert writer.text() == "ab"


@pytest.mark.parametrize(
    "tokenizer", [dialect.tokenizer_class for dialect in Dialect.classes.values()]
)
def test_comment_table_extends_the_public_comment_list(tokenizer: Any) -> None:
    """
    The fallback table, taken from the public ``COMMENTS`` of a tokenizer, never
    has an opener or closer that the table the lexer uses does not have.
    """
    public = _public_comment_table(tokenizer)
    assert public.items() <= _comment_table(tokenizer).items()


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("postgresql", "a = 1 {# note #}", "a = 1 /* note */"),
        ("mysql", "a = 1 /*+ note */", "a = 1 /* note */"),
    ],
)
def test_sanitize_clause_fails_closed_without_the_lexer_comment_table(
    monkeypatch: pytest.MonkeyPatch, engine: str, clause: str, expected: str
) -> None:
    """
    If sqlglot's table of comment openers is unavailable, the public list is used.
    Comments it does not list (``{# ... #}``, ``/*+ ... */``) are then not found
    in the text, and the clause is rejected instead of being rewritten wrongly;
    comments it does list are unaffected.
    """
    assert sanitize_clause(clause, engine) == expected
    assert sanitize_clause("a = 1 -- c /* d */", engine) == "a = 1 /* c / * d * / */"
    monkeypatch.setattr("superset.sql.parse._comment_table", _public_comment_table)
    with pytest.raises(QueryClauseValidationException):
        sanitize_clause(clause, engine)
    assert sanitize_clause("a = 1 -- c /* d */", engine) == "a = 1 /* c / * d * / */"


@pytest.mark.parametrize(
    "clause, expected",
    [
        pytest.param(
            "a = 1 -- " + "x" * 100_000,
            "a = 1 /* " + "x" * 100_000 + " */",
            id="long-line-comment",
        ),
        pytest.param(
            "a = 1 /* " + "x" * 100_000 + " */",
            "a = 1 /* " + "x" * 100_000 + " */",
            id="long-block-comment",
        ),
        pytest.param(
            "a = 1" + " " * 100_000 + "-- c",
            "a = 1" + " " * 100_000 + "/* c */",
            id="long-whitespace",
        ),
        pytest.param(
            " AND ".join(["a = 1 /* c */"] * 1_000),
            " AND ".join(["a = 1 /* c */"] * 1_000),
            id="many-comments",
        ),
        pytest.param(
            "a = 1 " + "/**/ " * 20_000,
            ("a = 1 " + "/* */ " * 20_000).rstrip(),
            id="many-adjacent-comments",
        ),
    ],
)
def test_sanitize_clause_handles_large_comments(clause: str, expected: str) -> None:
    assert sanitize_clause(clause, "postgresql") == expected


@pytest.mark.parametrize(
    "engine, clause, expected",
    [
        ("mysql", "REPLACE(name, 'a', 'b') = 'c'", "REPLACE(name, 'a', 'b') = 'c'"),
        (
            "mysql",
            "/* note */ REPLACE(name, 'a', 'b') = 'c'",
            "/* note */ REPLACE(name, 'a', 'b') = 'c'",
        ),
        (
            "mysql",
            "REPLACE(name, 'a', 'b') = 'c' -- c",
            "REPLACE(name, 'a', 'b') = 'c' /* c */",
        ),
        (
            "mysql",
            "-- lead\nREPLACE(name, 'a', 'b') = 'c'",
            "/* lead */\nREPLACE(name, 'a', 'b') = 'c'",
        ),
        (
            "mysql",
            "/*+ x */ REPLACE(name, 'a', 'b') = 'c'",
            "/* x */ REPLACE(name, 'a', 'b') = 'c'",
        ),
        (
            "mysql",
            "REPLACE(name, 'a', 'b') = 'c'; -- c",
            "REPLACE(name, 'a', 'b') = 'c' /* c */",
        ),
        (
            "mysql",
            "REPLACE(`my col`, 'a', 'b') = 'c' -- c",
            "REPLACE(`my col`, 'a', 'b') = 'c' /* c */",
        ),
        (
            "mariadb",
            "/* note */ REPLACE(name, 'a', 'b') = 'c'",
            "/* note */ REPLACE(name, 'a', 'b') = 'c'",
        ),
        (
            "mariadb",
            "REPLACE(name, 'a', 'b') = 'c' -- c",
            "REPLACE(name, 'a', 'b') = 'c' /* c */",
        ),
        *[
            (engine, clause, expected)
            for engine in ("postgresql", "redshift", "cockroachdb", "timescaledb")
            for clause, expected in [
                ("explain > 0", "explain > 0"),
                ("/* note */ explain > 0", "/* note */ explain > 0"),
                ("explain > 0 -- c", "explain > 0 /* c */"),
                ("-- lead\nexplain > 0", "/* lead */\nexplain > 0"),
                ("explain > 0; -- c", "explain > 0 /* c */"),
            ]
        ],
        ("postgresql", "refresh > 0 -- c", "refresh > 0 /* c */"),
        (
            "postgresql",
            "/* note */ explain > 0 AND tags && ARRAY['a']",
            "/* note */ explain > 0 AND tags && ARRAY['a']",
        ),
    ],
)
def test_sanitize_clause_normalizes_comments_of_expressions_that_start_with_a_keyword(
    engine: str, clause: str, expected: str
) -> None:
    """
    An expression that starts with a statement keyword is normalized like any
    other: comments anywhere in it, including after the first word, are rewritten
    and the rest is kept as written.
    """
    assert _normalized(engine, clause) == expected


@pytest.mark.parametrize("engine", ["postgresql", "mysql"])
@pytest.mark.parametrize(
    "clause",
    [
        "CALL refresh_totals()",
        "/* note */ CALL refresh_totals()",
        "EXECUTE refresh_totals(1)",
        "/* note */ EXECUTE refresh_totals(1)",
        "VACUUM totals",
    ],
)
def test_sanitize_clause_keeps_existing_handling_of_statement_input(
    engine: str, clause: str
) -> None:
    """
    Input that parses as a statement rather than as an expression is not read as
    a clause: these inputs come back as written. Only these inputs are pinned;
    nothing is promised for other statements.
    """
    assert sanitize_clause(clause, engine) == clause


@pytest.mark.parametrize("engine", ["postgresql", "base", "bigquery"])
@pytest.mark.parametrize(
    "clause",
    [
        "SHOW DATABASES",
        "RESET statement_timeout",
        "EXPLAIN (ANALYZE, BUFFERS) DELETE FROM t",
        "/* note */ SHOW DATABASES",
    ],
)
def test_sanitize_clause_does_not_read_a_statement_as_an_expression(
    engine: str, clause: str
) -> None:
    """
    The expression context is ``SELECT 1 WHERE``, not a bare ``SELECT``: after a
    bare ``SELECT`` these statements parse as a column and its alias.
    """
    assert sanitize_clause(clause, engine) == clause


@pytest.mark.parametrize(
    "engine",
    [
        "postgresql",
        "presto",
        "trino",
        "duckdb",
        "dremio",
    ],
)
def test_sqlstatement_format_preserves_multi_arg_distinct(engine: str) -> None:
    """
    Regression guard for https://github.com/apache/superset/issues/39223:
    ``SQLStatement.format()`` must not rewrite user-defined multi-argument
    DISTINCT aggregates into row-expression null guards. This is the SQL Lab /
    executor path; the metric-expression path is covered by
    ``test_sanitize_clause``.
    """
    sql = "SELECT DISTINCT_AVG(DISTINCT a, b) FROM t"
    formatted = SQLScript(sql, engine).format()
    assert "DISTINCT_AVG(DISTINCT a, b)" in formatted
    assert "CASE WHEN" not in formatted


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    "engine",
    [
        "hive",
        "presto",
        "trino",
    ],
)
@pytest.mark.parametrize(
    "macro, expected",
    [
        (
            "latest_partition('foo.bar')",
            {Table(table="bar", schema="foo")},
        ),
        (
            "latest_partition(' foo.bar ')",  # Non-atypical user error which works
            {Table(table="bar", schema="foo")},
        ),
        (
            "latest_partition('foo.%s'|format('bar'))",
            {Table(table="bar", schema="foo")},
        ),
        (
            "latest_sub_partition('foo.bar', baz='qux')",
            {Table(table="bar", schema="foo")},
        ),
        (
            "latest_partitions('foo.bar')",
            {Table(table="bar", schema="foo")},
        ),
        (
            "first_latest_partition('foo.bar')",
            {Table(table="bar", schema="foo")},
        ),
    ],
)
def test_extract_tables_from_jinja_sql(
    mocker: MockerFixture,
    engine: str,
    macro: str,
    expected: set[Table],
) -> None:
    assert (
        process_jinja_sql(
            sql=f"'{{{{ {engine}.{macro} }}}}'",
            database=mocker.MagicMock(backend=engine),
        ).tables
        == expected
    )


@pytest.mark.parametrize(
    "engine",
    [
        "hive",
        "presto",
        "trino",
    ],
)
@pytest.mark.parametrize(
    "macro",
    [
        "latest_partition('foo.%s'|format(str('bar')))",
        "latest_partition('foo.{}'.format('bar'))",
        "latest_partitions('foo.{}'.format('bar'))",
        # A partition macro with the wrong number of arguments cannot be
        # resolved to a single table, so it must also fail closed.
        "latest_partition('foo.bar', 'extra')",
    ],
)
def test_extract_tables_from_jinja_sql_fails_closed(
    mocker: MockerFixture,
    engine: str,
    macro: str,
) -> None:
    """
    A partition macro whose table reference cannot be evaluated statically
    must fail closed, as the macro would otherwise execute against a table
    that never entered the authorization check.
    """
    with pytest.raises(SupersetParseError):
        process_jinja_sql(
            sql=f"'{{{{ {engine}.{macro} }}}}'",
            database=mocker.MagicMock(backend=engine),
        )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    "engine",
    [
        "hive",
        "presto",
        "trino",
    ],
)
@pytest.mark.parametrize(
    "macro",
    [
        "latest_partition('a.b.c.d')",
        "latest_partition('a..b')",
        "latest_partition('')",
    ],
)
def test_extract_tables_from_jinja_sql_malformed_partition_macro_name(
    mocker: MockerFixture,
    engine: str,
    macro: str,
) -> None:
    """
    A constant partition macro argument that is not a table name raises
    ``SupersetParseError`` during discovery, the error callers of
    ``process_jinja_sql`` already handle, rather than escaping as a raw
    ``ValueError``.
    """
    with pytest.raises(SupersetParseError, match="Invalid table name"):
        process_jinja_sql(
            sql=f"'{{{{ {engine}.{macro} }}}}'",
            database=mocker.MagicMock(backend=engine),
        )


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize(
    "backend, namespace",
    [
        ("presto", "presto"),
        ("hive", "hive"),
        ("trino", "trino"),
        # Trino and Spark also expose their macros under the engine they
        # replace.
        ("trino", "presto"),
        ("spark", "spark"),
        ("spark", "hive"),
    ],
)
@pytest.mark.parametrize(
    "macro",
    [
        "latest_partition",
        "latest_partitions",
        "first_latest_partition",
        "latest_sub_partition",
    ],
)
def test_process_jinja_sql_does_not_run_partition_macros_by_subscript(
    mocker: MockerFixture,
    backend: str,
    namespace: str,
    macro: str,
) -> None:
    """
    A partition macro called through a subscript is not found by the static
    scan, so its table is not collected. The validation render must not run
    it, whichever namespace it is read from; it fails closed instead.
    """
    database = mocker.MagicMock(backend=backend)
    database.db_engine_spec.engine = backend
    database.db_engine_spec.latest_partition.return_value = (["ds"], ["2024-01-01"])
    database.db_engine_spec.latest_sub_partition.return_value = "2024-01-01"

    with pytest.raises(SupersetParseError):
        process_jinja_sql(
            sql=f"SELECT '{{{{ {namespace}['{macro}']('other.t') }}}}'",
            database=database,
        )

    database.db_engine_spec.latest_partition.assert_not_called()
    database.db_engine_spec.latest_sub_partition.assert_not_called()


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_process_jinja_sql_keeps_partition_named_template_params(
    mocker: MockerFixture,
) -> None:
    """
    Only callables are stubbed: a template parameter that happens to use a
    partition macro name renders as given.
    """
    database = mocker.MagicMock(backend="trino")
    database.db_engine_spec.engine = "trino"

    result = process_jinja_sql(
        sql="SELECT * FROM {{ params['latest_partition'] }}",
        database=database,
        template_params={"params": {"latest_partition": "t"}},
    )

    assert result.tables == {Table("t")}


def test_sqlscript_unmodeled_sqlglot_exception_raises_parse_error(
    mocker: MockerFixture,
) -> None:
    """
    Dialect-specific sqlglot transforms can raise bare exceptions (e.g. an
    ``AttributeError``) instead of a ``SqlglotError``; these must surface as a
    ``SupersetParseError`` rather than an unhandled 500.
    """
    mocker.patch(
        "superset.sql.parse.sqlglot.parse",
        side_effect=AttributeError("'NoneType' object has no attribute 'is_type'"),
    )
    with pytest.raises(SupersetParseError, match="Unable to parse script"):
        SQLScript("SELECT DATE_TRUNC('day', col) FROM t", "snowflake")


def test_sqlscript_mysql_backtick_retry_unmodeled_exception_raises_parse_error(
    mocker: MockerFixture,
) -> None:
    """
    The MySQL backtick retry runs inside the ``ParseError`` handler, so a bare
    exception raised by the retry must still surface as a ``SupersetParseError``
    (reporting the original parse failure) rather than an unhandled 500.
    """
    mocker.patch(
        "superset.sql.parse.sqlglot.parse",
        side_effect=[
            sqlglot.errors.ParseError("base dialect failed"),
            AttributeError("'NoneType' object has no attribute 'is_type'"),
        ],
    )
    with pytest.raises(SupersetParseError):
        SQLScript("SELECT `a` FROM t WHERE DATE_ADD(x) > 1", "base")


def test_parse_predicate_unmodeled_sqlglot_exception_raises_parse_error(
    mocker: MockerFixture,
) -> None:
    """
    ``SQLStatement.parse_predicate`` must convert bare exceptions raised by
    dialect-specific sqlglot transforms into a ``SupersetParseError``.
    """
    statement = SQLStatement("SELECT 1 FROM t", "snowflake")
    mocker.patch(
        "superset.sql.parse.sqlglot.parse_one",
        side_effect=IndexError("list index out of range"),
    )
    with pytest.raises(SupersetParseError, match="Unable to parse predicate"):
        statement.parse_predicate("OBJECT_CONSTRUCT(col) = 1")


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=False)
def test_extract_tables_from_jinja_sql_disabled(mocker: MockerFixture) -> None:
    """
    Test the function when the feature flag is disabled.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.engine = "mssql"

    assert process_jinja_sql(
        sql="SELECT 1 FROM t",
        database=database,
    ).tables == {Table("t")}


def test_extract_tables_from_jinja_sql_invalid_function(mocker: MockerFixture) -> None:
    """
    Test the function with an invalid function.
    """
    database = mocker.MagicMock(backend="postgresql")

    processor = JinjaTemplateProcessor(database)
    processor.env.globals["my_table"] = lambda: "t"
    mocker.patch(
        "superset.jinja_context.get_template_processor",
        return_value=processor,
    )

    assert process_jinja_sql(
        sql="SELECT * FROM {{ my_table() }}",
        database=database,
    ).tables == {Table("t")}


def test_process_jinja_sql_result_object_structure(mocker: MockerFixture) -> None:
    """
    Test that process_jinja_sql returns a proper JinjaSQLResult object
    with correct script and tables properties.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.engine = "postgresql"

    result = process_jinja_sql(
        sql="SELECT id FROM users WHERE active = true",
        database=database,
    )

    # Test that result is the correct type
    assert isinstance(result, JinjaSQLResult)

    # Test that script property returns a SQLScript
    assert hasattr(result, "script")
    assert isinstance(result.script, SQLScript)

    # Test that tables property returns a set of Tables
    assert hasattr(result, "tables")
    assert isinstance(result.tables, set)
    assert result.tables == {Table("users")}

    # Test that the script contains the expected SQL
    formatted_sql = result.script.format()
    assert "users" in formatted_sql
    assert "active = TRUE" in formatted_sql


def test_process_jinja_sql_template_params_parameter(mocker: MockerFixture) -> None:
    """
    Test that the template_params parameter is properly handled.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.engine = "postgresql"

    processor = JinjaTemplateProcessor(database)
    mocker.patch(
        "superset.jinja_context.get_template_processor",
        return_value=processor,
    )

    # Test that template_params parameter is accepted and passed through
    result = process_jinja_sql(
        sql="SELECT * FROM table_name",
        database=database,
        template_params={"param1": "value1"},
    )

    # Verify the function accepts the parameter without error
    assert isinstance(result, JinjaSQLResult)
    assert result.tables == {Table("table_name")}


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_process_jinja_sql_renders_exactly_once(mocker: MockerFixture) -> None:
    """
    The authorization path must validate exactly the SQL that executes.

    A template whose first render emits Jinja comment markers inside SQL
    comments used to be rendered a second time, which stripped the markers
    and everything between them from the validated SQL while the executed
    SQL (rendered once) kept the extra statement text.
    """
    database = mocker.MagicMock(backend="postgresql")
    database.db_engine_spec.engine = "postgresql"

    result = process_jinja_sql(
        sql=(
            'SELECT * FROM granted /*{{ "{#" }}*/ '
            'UNION SELECT * FROM restricted /*{{ "#}" }}*/'
        ),
        database=database,
    )

    assert Table("restricted") in result.tables
    assert Table("granted") in result.tables


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
def test_process_jinja_sql_parses_rendered_sql_as_is(mocker: MockerFixture) -> None:
    """
    With ``rendered_sql``, that text is parsed exactly as given, even when it
    still contains Jinja syntax, and the template is not rendered.
    """
    database = mocker.MagicMock(backend="postgresql")
    database.db_engine_spec.engine = "postgresql"
    processor = JinjaTemplateProcessor(database)
    render = mocker.patch.object(processor, "get_template_context")
    mocker.patch(
        "superset.jinja_context.get_template_processor",
        return_value=processor,
    )
    rendered_sql = (
        "SELECT * FROM granted /* {% if 0 %} */ "
        "UNION SELECT * FROM restricted /* {% endif %} */"
    )

    result = process_jinja_sql(
        sql="SELECT * FROM {{ 'granted' }}",
        database=database,
        rendered_sql=rendered_sql,
    )

    render.assert_not_called()
    assert result.tables == {Table("granted"), Table("restricted")}


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("engine", ["hive", "presto", "trino"])
def test_process_jinja_sql_rendered_sql_keeps_partition_macro_tables(
    mocker: MockerFixture,
    engine: str,
) -> None:
    """
    The table a partition macro names is read from the template, since the
    rendered text only holds the value the macro returned. An empty
    ``rendered_sql`` yields only those tables.
    """
    database = mocker.MagicMock(backend=engine)
    sql = "SELECT * FROM t WHERE ds = '{{ ENGINE.latest_partition('foo.bar') }}'"
    sql = sql.replace("ENGINE", engine)

    assert process_jinja_sql(
        sql=sql,
        database=database,
        rendered_sql="SELECT * FROM t WHERE ds = '2024-01-01'",
    ).tables == {Table("t"), Table(table="bar", schema="foo")}
    assert process_jinja_sql(sql=sql, database=database, rendered_sql="").tables == {
        Table(table="bar", schema="foo")
    }


@with_feature_flags(ENABLE_TEMPLATE_PROCESSING=True)
@pytest.mark.parametrize("engine", ["hive", "presto", "trino"])
def test_process_jinja_sql_partition_macros_only(
    mocker: MockerFixture,
    engine: str,
) -> None:
    """
    ``partition_macros_only=True`` extracts only the tables named in partition
    macros without rendering the template or parsing the SQL body.
    """
    database = mocker.MagicMock(backend=engine)
    database.db_engine_spec.engine = engine
    sql = "SELECT * FROM t WHERE ds = '{{ ENGINE.latest_partition('foo.bar') }}'"
    sql = sql.replace("ENGINE", engine)

    result = process_jinja_sql(sql=sql, database=database, partition_macros_only=True)

    assert result.tables == {Table(table="bar", schema="foo")}
    assert result.script.statements == []

    for conflicting_rendered_sql in ("SELECT 1", ""):
        with pytest.raises(ValueError, match="partition_macros_only"):
            process_jinja_sql(
                sql=sql,
                database=database,
                rendered_sql=conflicting_rendered_sql,
                partition_macros_only=True,
            )


@pytest.mark.parametrize(
    "name, engine, expected",
    [
        ("table", "presto", Table("table")),
        ("schema.table", "presto", Table(table="table", schema="schema")),
        (
            "catalog.schema.table",
            "presto",
            Table(table="table", schema="schema", catalog="catalog"),
        ),
        (" foo . bar ", "presto", Table(table="bar", schema="foo")),
        # A dot inside a quoted part belongs to that identifier: splitting on
        # it read a different table than the one the macro named. Which
        # character quotes an identifier depends on the engine.
        ('"my.table"', "presto", Table("my.table")),
        (
            '"my.schema"."my.table"',
            "trino",
            Table(table="my.table", schema="my.schema"),
        ),
        ('"a""b".t', "presto", Table(table="t", schema='a"b')),
        ("`my.table`", "hive", Table("my.table")),
        (
            "`my.schema`.`my.table`",
            "spark",
            Table(table="my.table", schema="my.schema"),
        ),
        ("`a``b`.t", "hive", Table(table="t", schema="a`b")),
        # A backtick-quoted part without a dot in it has been accepted on
        # Presto, where a backtick does not quote identifiers.
        (" other .`t`", "presto", Table(table="t", schema="other")),
        # Comment markers inside a quoted part belong to that identifier;
        # only a comment sqlglot would drop from the name is rejected.
        ('"orders--archive"', "presto", Table("orders--archive")),
        ("`s.t/*x*/`", "hive", Table("s.t/*x*/")),
    ],
)
def test_partition_macro_table_quoted_dots(
    name: str, engine: str, expected: Table
) -> None:
    assert partition_macro_table(name, engine) == expected


@pytest.mark.parametrize(
    "name, engine",
    [
        ("a.b.c.d", "presto"),
        ("a..b", "presto"),
        ("", "presto"),
        (" ", "presto"),
        (".table", "presto"),
        ("table.", "presto"),
        ('""', "presto"),
        # A backtick does not quote identifiers on Presto, so this is not a
        # table named ``my.table`` there.
        ("`my.table`", "presto"),
        # sqlglot reads these as comments and drops them, which would read
        # a different table than the one named.
        ("orders--archive", "presto"),
        ("s.t/*x*/", "presto"),
        # The fallback split drops an empty part instead of keeping it, so
        # this must be refused like ``a..b`` rather than read as ``a.t-x``.
        ("a..t-x", "presto"),
    ],
)
def test_partition_macro_table_rejects_invalid_names(name: str, engine: str) -> None:
    """A name that is not ``[[catalog.]schema.]table`` is a parse error."""
    with pytest.raises(SupersetParseError, match="Invalid table name"):
        partition_macro_table(name, engine)


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT * FROM users", "postgresql", True),
        ("WITH cte AS (SELECT * FROM users) SELECT * FROM cte", "postgresql", True),
        ("CREATE TABLE users AS SELECT * FROM users", "postgresql", False),
        ("ALTER TABLE users ADD COLUMN age INT", "postgresql", False),
        ("SET @value = 42", "postgresql", False),
    ],
)
def test_sqlstatement_is_select(sql: str, engine: str, expected: bool) -> None:
    """
    Test the `SQLStatement.is_select()` method.
    """
    assert SQLStatement(sql, engine).is_select() == expected


@pytest.mark.parametrize(
    "kql, expected",
    [
        ("StormEvents | take 10", True),
        ("StormEvents | limit 20", True),
        ("StormEvents | where State == 'FL' | summarize count()", True),
        ("StormEvents | where name has 'limit 10'", True),
        ("AnotherTable | take 5", True),
        ("datatable(x:int) [1, 2, 3] | take 100", True),
        (".create table StormEvents (x:int)", False),
        (".ingest inline into table StormEvents <| StormEvents | take 10", False),
    ],
)
def test_kqlstatement_is_select(kql: str, expected: bool) -> None:
    """
    Test the `KustoKQLStatement.is_select()` method.
    """
    assert KustoKQLStatement(kql, "kustokql").is_select() == expected


def test_singlestore_engine_mapping():
    """
    Test the `singlestoredb` dialect is properly used.
    """
    sql = "SELECT COUNT(*) AS `COUNT(*)`"
    statement = SQLStatement(sql, engine="singlestoredb")
    assert statement.is_select()

    # Should parse without errors
    formatted = statement.format()
    assert "COUNT(*)" in formatted


def test_awsathena_engine_mapping():
    """
    Test the `awsathena` dialect is properly mapped to ATHENA instead of PRESTO.
    """
    sql = (
        "USING EXTERNAL FUNCTION my_func(x INT) RETURNS INT LAMBDA 'lambda_name' "
        "SELECT my_func(id) FROM my_table"
    )
    statement = SQLStatement(sql, engine="awsathena")

    # Should parse without errors using Athena dialect
    statement.format()


def test_remove_quotes() -> None:
    """
    Test the `remove_quotes` helper function.
    """
    assert remove_quotes(None) is None
    assert remove_quotes('"foo"') == "foo"
    assert remove_quotes("'foo'") == "foo"
    assert remove_quotes("`foo`") == "foo"
    assert remove_quotes("'foo`") == "'foo`"
    assert remove_quotes("") == ""


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT * FROM table", "postgresql", False),
        ("SELECT VERSION()", "postgresql", True),
        ("SELECT query_to_xml()", "postgresql", True),
        ("WITH cte AS (SELECT * FROM table) SELECT * FROM cte", "postgresql", False),
        (
            """
SELECT *
FROM query_to_xml('SELECT * from some_table WHERE id = 42')
            """,
            "postgresql",
            True,
        ),
        ("Table | limit 10", "kustokql", False),
    ],
)
def test_check_functions_present(sql: str, engine: str, expected: bool) -> None:
    """
    Check the `check_functions_present` method.
    """
    functions = {"version", "query_to_xml"}
    assert SQLScript(sql, engine).check_functions_present(functions) == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT * FROM my_table", "postgresql", False),
        ("SELECT * FROM pg_stat_activity", "postgresql", True),
        ("SELECT * FROM PG_STAT_ACTIVITY", "postgresql", True),
        ("SELECT * FROM pg_roles", "postgresql", True),
        (
            "WITH cte AS (SELECT 1) SELECT * FROM cte",
            "postgresql",
            False,
        ),
        (
            "SELECT * FROM my_table; SELECT * FROM pg_settings",
            "postgresql",
            True,
        ),
        (
            "SELECT * FROM schema.pg_stat_activity",
            "postgresql",
            True,
        ),
        ("Table | limit 10", "kustokql", False),
    ],
)
def test_check_tables_present(sql: str, engine: str, expected: bool) -> None:
    """
    Check the `check_tables_present` method.
    """
    tables = {"pg_stat_activity", "pg_roles", "pg_settings"}
    assert SQLScript(sql, engine).check_tables_present(tables) == expected


@pytest.mark.parametrize(
    "engine, sql, denylist, expected",
    [
        # Postgres: schema-qualified denylist entry matches schema-qualified
        # reference.
        (
            "postgresql",
            "SELECT * FROM information_schema.tables",
            {"information_schema.tables"},
            True,
        ),
        # ... and is case-insensitive.
        (
            "postgresql",
            "SELECT * FROM INFORMATION_SCHEMA.TABLES",
            {"information_schema.tables"},
            True,
        ),
        # Schema-qualified denylist entry does NOT match a bare-name table
        # of the same name in another schema. A user table named `tables`
        # remains queryable.
        (
            "postgresql",
            "SELECT * FROM public.tables",
            {"information_schema.tables"},
            False,
        ),
        (
            "postgresql",
            "SELECT * FROM tables",
            {"information_schema.tables"},
            False,
        ),
        # Bare-name denylist entry still matches by table name only
        # (existing behavior, schema-agnostic).
        (
            "postgresql",
            "SELECT * FROM pg_stat_activity",
            {"pg_stat_activity"},
            True,
        ),
        (
            "postgresql",
            "SELECT * FROM pg_catalog.pg_stat_activity",
            {"pg_stat_activity"},
            True,
        ),
        # Mixed entries: one schema-qualified, one bare. Match either.
        (
            "postgresql",
            "SELECT * FROM information_schema.columns",
            {"information_schema.tables", "information_schema.columns"},
            True,
        ),
        (
            "postgresql",
            "SELECT * FROM pg_roles",
            {"information_schema.tables", "pg_roles"},
            True,
        ),
        # Negative control.
        (
            "postgresql",
            "SELECT * FROM my_table",
            {"information_schema.tables", "pg_roles"},
            False,
        ),
        # MySQL: the shipped DISALLOWED_SQL_TABLES['mysql'] entries are all
        # schema-qualified (`mysql.user`, `performance_schema.threads`,
        # `performance_schema.processlist`). Without schema-aware matching
        # the entries are dead config. These cases pin the fix.
        (
            "mysql",
            "SELECT user, host, authentication_string FROM mysql.user",
            {"mysql.user"},
            True,
        ),
        (
            "mysql",
            "SELECT * FROM performance_schema.threads",
            {"performance_schema.threads"},
            True,
        ),
        (
            "mysql",
            "SELECT * FROM performance_schema.processlist",
            {"performance_schema.processlist"},
            True,
        ),
        # MySQL must NOT block a user-authored table that shares the leaf
        # name with the system view.
        (
            "mysql",
            "SELECT * FROM mydb.user",
            {"mysql.user"},
            False,
        ),
        # MSSQL: same shape, `sys.*` entries are schema-qualified.
        (
            "mssql",
            "SELECT name, password_hash FROM sys.sql_logins",
            {"sys.sql_logins"},
            True,
        ),
        (
            "mssql",
            "SELECT name, sid FROM sys.server_principals",
            {"sys.server_principals"},
            True,
        ),
        (
            "mssql",
            "SELECT * FROM sys.configurations",
            {"sys.configurations"},
            True,
        ),
        # MSSQL must NOT block a user-authored table sharing the leaf name.
        (
            "mssql",
            "SELECT * FROM mydb.sql_logins",
            {"sys.sql_logins"},
            False,
        ),
        # Three-part (catalog.schema.table) denylist entries match the
        # fully-qualified reference, the multi-dot form is indexed rather than
        # silently dead.
        (
            "trino",
            "SELECT * FROM cat.sys.sql_logins",
            {"cat.sys.sql_logins"},
            True,
        ),
        # ... and a different catalog must NOT match.
        (
            "trino",
            "SELECT * FROM other.sys.sql_logins",
            {"cat.sys.sql_logins"},
            False,
        ),
    ],
)
def test_check_tables_present_schema_qualified(
    engine: str, sql: str, denylist: set[str], expected: bool
) -> None:
    """
    `check_tables_present` must distinguish schema-qualified denylist
    entries (e.g. `information_schema.tables`, `mysql.user`,
    `sys.sql_logins`) from bare-name entries (e.g. `pg_stat_activity`).
    Schema-qualified entries only match schema-qualified references in
    the SQL; bare entries match the table name regardless of schema.

    Covers Postgres, MySQL, and MSSQL dialects so the shipped
    DISALLOWED_SQL_TABLES entries for each remain effective.
    """
    assert SQLScript(sql, engine).check_tables_present(denylist) == expected


@pytest.mark.parametrize(
    "engine, sql, denylist, expected",
    [
        # A schema-qualified match is reported in its original denylist form,
        # not collapsed to the bare leaf name and not the whole denylist.
        (
            "postgresql",
            "SELECT * FROM information_schema.tables",
            {"information_schema.tables", "information_schema.columns", "pg_roles"},
            {"information_schema.tables"},
        ),
        # Bare-name match is reported as-is.
        (
            "postgresql",
            "SELECT * FROM pg_catalog.pg_stat_activity",
            {"pg_stat_activity", "pg_roles"},
            {"pg_stat_activity"},
        ),
        # Multiple references across statements union their matches.
        (
            "postgresql",
            "SELECT * FROM information_schema.tables; SELECT * FROM pg_roles",
            {"information_schema.tables", "pg_roles", "pg_settings"},
            {"information_schema.tables", "pg_roles"},
        ),
        # No match returns an empty set.
        (
            "postgresql",
            "SELECT * FROM my_table",
            {"information_schema.tables", "pg_roles"},
            set(),
        ),
        # A three-part (catalog.schema.table) denylist entry matches a
        # fully-qualified reference, reported in its original form.
        (
            "trino",
            "SELECT * FROM cat.sys.sql_logins",
            {"cat.sys.sql_logins"},
            {"cat.sys.sql_logins"},
        ),
        # ... but only when the catalog lines up: a different catalog does not
        # match the three-part entry.
        (
            "trino",
            "SELECT * FROM other.sys.sql_logins",
            {"cat.sys.sql_logins"},
            set(),
        ),
    ],
)
def test_get_disallowed_tables(
    engine: str, sql: str, denylist: set[str], expected: set[str]
) -> None:
    """
    `get_disallowed_tables` returns exactly the denylist entries referenced,
    in their original (possibly schema-qualified) form, so callers can report
    precisely which tables were hit instead of echoing the whole denylist.
    """
    assert SQLScript(sql, engine).get_disallowed_tables(denylist) == expected


@pytest.mark.parametrize(
    "sql, default_schema, denylist, expected",
    [
        # Unqualified reference resolves to the default schema, so it matches
        # a schema-qualified denylist entry when the schemas line up (e.g. a
        # connection whose search_path is `information_schema`).
        (
            "SELECT * FROM tables",
            "information_schema",
            {"information_schema.tables"},
            {"information_schema.tables"},
        ),
        # ... case-insensitively.
        (
            "SELECT * FROM tables",
            "INFORMATION_SCHEMA",
            {"information_schema.tables"},
            {"information_schema.tables"},
        ),
        # The same unqualified name under a user schema must NOT match: a user
        # table named `tables` stays queryable.
        (
            "SELECT * FROM tables",
            "public",
            {"information_schema.tables"},
            set(),
        ),
        # An explicit schema on the reference wins over the default schema.
        (
            "SELECT * FROM public.tables",
            "information_schema",
            {"information_schema.tables"},
            set(),
        ),
        # Without a default schema, behavior is unchanged: unqualified
        # references never match schema-qualified entries.
        (
            "SELECT * FROM tables",
            None,
            {"information_schema.tables"},
            set(),
        ),
        # Bare-name denylist entries are schema-agnostic and unaffected by the
        # default schema.
        (
            "SELECT * FROM pg_stat_activity",
            "information_schema",
            {"pg_stat_activity"},
            {"pg_stat_activity"},
        ),
        # The default schema is forwarded to every statement in a script, so an
        # unqualified reference in a later statement is resolved too.
        (
            "SELECT * FROM my_table; SELECT * FROM tables",
            "information_schema",
            {"information_schema.tables"},
            {"information_schema.tables"},
        ),
    ],
)
def test_get_disallowed_tables_default_schema(
    sql: str,
    default_schema: str | None,
    denylist: set[str],
    expected: set[str],
) -> None:
    """
    `get_disallowed_tables` resolves an unqualified reference against the
    supplied default schema, so a denylisted system view (e.g.
    `information_schema.tables`) is still caught when reached without an
    explicit schema under that search_path, without blocking a same-named
    user table under a different schema.
    """
    assert (
        SQLScript(sql, "postgresql").get_disallowed_tables(denylist, default_schema)
        == expected
    )


@pytest.mark.parametrize(
    "denylist, default_schema, catalog_schemas, expected",
    [
        # read from the schema its catalog gives it, not the query's default schema
        ({"PUBLIC.SALES"}, "ANALYTICS", {"otherdb": "PUBLIC"}, {"PUBLIC.SALES"}),
        ({"ANALYTICS.SALES"}, "ANALYTICS", {"otherdb": "PUBLIC"}, set()),
        ({"X.SALES"}, "ANALYTICS", {"otherdb": "PUBLIC"}, set()),
        # with or without its catalog
        (
            {"OTHERDB.PUBLIC.SALES"},
            "ANALYTICS",
            {"otherdb": "PUBLIC"},
            {"OTHERDB.PUBLIC.SALES"},
        ),
        ({"OTHERDB.ANALYTICS.SALES"}, "ANALYTICS", {"otherdb": "PUBLIC"}, set()),
        # a bare entry matches whatever the schema
        ({"SALES"}, "ANALYTICS", {"otherdb": "PUBLIC"}, {"SALES"}),
        # an unknown schema: a qualified entry matches by table name
        ({"PUBLIC.SALES"}, "ANALYTICS", {"otherdb": None}, {"PUBLIC.SALES"}),
        ({"ANALYTICS.SALES"}, None, {"otherdb": None}, {"ANALYTICS.SALES"}),
        ({"ANALYTICS.SALES"}, "ANALYTICS", None, {"ANALYTICS.SALES"}),
        ({"ANALYTICS.SALES"}, "ANALYTICS", {}, {"ANALYTICS.SALES"}),
        ({"ANALYTICS.OTHER"}, "ANALYTICS", None, set()),
        # another catalog's schema doesn't say anything about this one's
        ({"ANALYTICS.SALES"}, "ANALYTICS", {"thirddb": "PUBLIC"}, {"ANALYTICS.SALES"}),
    ],
)
def test_get_disallowed_tables_reference_naming_a_catalog(
    denylist: set[str],
    default_schema: str | None,
    catalog_schemas: dict[str, str | None] | None,
    expected: set[str],
) -> None:
    """
    A reference naming a catalog but no schema (`OTHERDB..SALES`) isn't read from
    the default schema of the catalog the query runs in, so `get_disallowed_tables`
    matches it against the schema its catalog gives it, or, when that isn't known,
    against a qualified entry's table name whatever its schema.
    """
    script = SQLScript("SELECT * FROM OTHERDB..SALES", "snowflake")

    assert (
        script.get_disallowed_tables(denylist, default_schema, catalog_schemas)
        == expected
    )


@pytest.mark.parametrize(
    "sql, default_schema, denylist, expected",
    [
        # `SET search_path` rebinds where an unqualified reference resolves, so
        # the static default schema can no longer be trusted. A qualified
        # denylist entry must still match the later unqualified reference,
        # otherwise the block is trivially bypassable.
        (
            "SET search_path = information_schema; SELECT * FROM tables",
            "public",
            {"information_schema.tables"},
            {"information_schema.tables"},
        ),
        # `SET search_path TO "$user", ...` falls back to an exp.Command (it is
        # not a structured exp.Set), exercising the same conservative matching
        # via the command-name detection branch.
        (
            'SET search_path TO "$user", information_schema; SELECT * FROM tables',
            "public",
            {"information_schema.tables"},
            {"information_schema.tables"},
        ),
        # `set_config('search_path', ...)` rebinds the search path through a
        # function call and must trigger the same conservative matching.
        (
            "SELECT set_config('search_path', 'information_schema', true);"
            " SELECT * FROM tables",
            "public",
            {"information_schema.tables"},
            {"information_schema.tables"},
        ),
        # The search-path change only affects later statements: a statement that
        # runs before it keeps resolving against the original default schema, so
        # its unqualified reference must NOT be widened.
        (
            "SELECT * FROM tables; SET search_path = information_schema",
            "public",
            {"information_schema.tables"},
            set(),
        ),
        # An explicitly qualified reference is unambiguous and must NOT be
        # widened to match a different schema's denylist entry.
        (
            "SET search_path = information_schema; SELECT * FROM public.tables",
            "public",
            {"information_schema.tables"},
            set(),
        ),
        # Without a search_path change, matching is unchanged: an unqualified
        # reference under a user schema does not match the qualified entry.
        (
            "SELECT * FROM tables",
            "public",
            {"information_schema.tables"},
            set(),
        ),
    ],
)
def test_get_disallowed_tables_search_path_change(
    sql: str,
    default_schema: str | None,
    denylist: set[str],
    expected: set[str],
) -> None:
    """
    A `SET search_path` in the script makes unqualified references resolve to a
    schema other than the caller's default, so `get_disallowed_tables` matches
    them against schema-qualified entries too, closing a denylist bypass.
    """
    assert (
        SQLScript(sql, "postgresql").get_disallowed_tables(denylist, default_schema)
        == expected
    )


@pytest.mark.parametrize(
    "sql, expected",
    [
        # Structured `SET search_path` (exp.Set), surfaced via get_settings().
        ("SET search_path = information_schema", True),
        # Exotic form that falls back to exp.Command; the leading setting name
        # is `search_path`.
        ('SET search_path TO "$user", public', True),
        # `SET SESSION ...` can also fall back to exp.Command; the optional
        # SESSION/LOCAL qualifier is skipped before matching the setting name.
        ("SET SESSION search_path FROM CURRENT", True),
        # A quoted identifier is equivalent to the unquoted form in Postgres,
        # so it must be recognized too (both the exp.Set and exp.Command forms).
        ('SET "search_path" = information_schema', True),
        ('SET "search_path" TO "$user", public', True),
        # A `SET` whose value merely contains the substring `search_path` must
        # not be misclassified (the setting being changed is `ROLE`).
        ("SET ROLE app_search_path_user", False),
        # `set_config('search_path', ...)` rebinds the path via a function call.
        ("SELECT set_config('search_path', 'information_schema', true)", True),
        # Postgres evaluates the setting name, so a name built from an
        # expression rebinds the path just like the literal form. It can't be
        # resolved statically, so it's treated as a change.
        ("SELECT set_config('search_' || 'path', 'information_schema', true)", True),
        (
            "SELECT set_config(CONCAT('search_', 'path'), 'information_schema', true)",
            True,
        ),
        # A `set_config` with no arguments at all can't be resolved either.
        ("SELECT set_config()", True),
        # A rebind inside a statement whose body the parser leaves opaque (here
        # a PL/pgSQL block) is not reachable on the tree, so it is matched on
        # the raw text instead of being let through, in either spelling.
        (
            "DO $$ BEGIN PERFORM set_config('search_path', 'information_schema', "
            "false); END $$",
            True,
        ),
        ("DO $$ BEGIN SET search_path TO information_schema; END $$", True),
        ("DO $$ BEGIN EXECUTE 'SET search_path = information_schema'; END $$", True),
        ("CALL rebind_the_path()", False),
        # A computed setting name never spells `search_path` contiguously, so
        # the raw-text fallback matches on `set_config` as well.
        (
            "DO $$ BEGIN PERFORM set_config('search_' || 'path', "
            "'information_schema', false); END $$",
            True,
        ),
        # An opaque statement body with no rebind in it is not a change.
        ("DO $$ BEGIN PERFORM pg_sleep(0); END $$", False),
        # Opaque statements that can't carry a nested statement are not
        # text-matched, so naming the setting doesn't make them a change.
        ("SHOW search_path", False),
        ("EXPLAIN ANALYZE SELECT * FROM some_table", False),
        # `EXPLAIN ANALYZE` runs its body for real, so a rebind inside it
        # takes effect. The tail is SQL, so it is classified by re-parsing
        # rather than text-matched, in every spelling of the flag.
        (
            "EXPLAIN ANALYZE SELECT set_config('search_path', "
            "'information_schema', false)",
            True,
        ),
        (
            "EXPLAIN (ANALYZE, BUFFERS) SELECT set_config('search_path', "
            "'information_schema', false)",
            True,
        ),
        (
            "EXPLAIN ANALYSE SELECT set_config('search_path', "
            "'information_schema', false)",
            True,
        ),
        # A plain `EXPLAIN` only plans the body, so nothing is rebound.
        (
            "EXPLAIN SELECT set_config('search_path', 'information_schema', false)",
            False,
        ),
        # Re-parsing keeps the `EXPLAIN` tail precise: a table whose name
        # merely contains the setting is not a change.
        ("EXPLAIN ANALYZE SELECT * FROM search_path_audit", False),
        # PostgreSQL does not require whitespace after the flag.
        (
            "EXPLAIN ANALYZE(SELECT set_config('search_path', "
            "'information_schema', false))",
            True,
        ),
        # A body carrying the flag that can't be classified fails closed,
        # whether it holds nothing but options or doesn't parse at all.
        ("EXPLAIN (ANALYZE)", True),
        ("EXPLAIN ANALYZE )))", True),
        # The raw-text fallback matches whole words, so an unrelated routine
        # whose name merely embeds one of them is not a change.
        ("CALL reset_config()", False),
        ("CALL my_search_path_helper()", False),
        # `RESET` restores the server default, which need not be the schema
        # the caller selected, so it rebinds resolution just as `SET` does.
        ("RESET search_path", True),
        ("RESET ALL", True),
        ("RESET statement_timeout", False),
        # A different setting changed through `set_config` is not a search-path
        # change.
        ("SELECT set_config('statement_timeout', '0', true)", False),
        # An unrelated (non-`set_config`) function call is not a change either.
        ("SELECT my_custom_func(1)", False),
        # The nested-body text is scanned with comments removed, so a rebind
        # that is only commented out is not a change, while one carried in a
        # string literal (the body's dynamic SQL) still is.
        ("DO $$ BEGIN -- SET search_path TO evil\nPERFORM 1; END $$", False),
        ("DO $$ BEGIN /* SET search_path TO evil */ PERFORM 1; END $$", False),
        ("EXECUTE IMMEDIATE 'SET search_path TO evil'", True),
        # A `--` inside a dollar-quoted literal is data, not a comment, so
        # removing comments must not swallow the rebind that follows it.
        (
            "DO $$ BEGIN PERFORM $q$--$q$; EXECUTE 'SET search_path TO evil'; END $$",
            True,
        ),
        ("SELECT 1", False),
    ],
)
def test_changes_search_path(sql: str, expected: bool) -> None:
    """
    `changes_search_path` detects search-path rebinds (via `SET` or
    `set_config`) without misclassifying unrelated `SET` statements.
    """
    assert SQLStatement(sql, "postgresql").changes_search_path() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        # `USE` rebinds the schema for every later statement on the cursor.
        ("USE tenant_b; SELECT * FROM orders", "mysql", True),
        ("use `tenant_b`", "mysql", True),
        ("USE SCHEMA tenant_b", "snowflake", True),
        # Warehouse selection changes compute, not name resolution.
        ("USE WAREHOUSE compute_wh", "snowflake", False),
        # Search-path changes are schema rebinds too.
        ("SET search_path = tenant_b", "postgresql", True),
        (
            "SELECT set_config('search_path', 'tenant_b', false)",
            "postgresql",
            True,
        ),
        # A `set_config()` with a computed setting name fails closed.
        (
            "SELECT set_config('search' || '_path', 'tenant_b', false)",
            "postgresql",
            True,
        ),
        # `SET SCHEMA` is an alias for a search-path rebind on Postgres and
        # a schema rebind on DB2-family engines.
        ("SET SCHEMA 'tenant_b'", "postgresql", True),
        ("SELECT * FROM orders", "mysql", False),
        ("SET statement_timeout = 10", "postgresql", False),
        # A structured `SET current_schema = ...` rebinds resolution through
        # a setting rather than a search path.
        ("SET current_schema = foo", "postgresql", True),
        # `SET CATALOG`/`SET SCHEMA` that fall back to an opaque command are
        # schema rebinds, including the `CURRENT` spelling; an unrelated `SET`
        # command (e.g. `SET ROLE`) is not.
        ("SET CATALOG tenant_b", "postgresql", True),
        ("SET CURRENT SCHEMA foo", "postgresql", True),
        ("SET ROLE admin", "postgresql", False),
        # A rebind inside a body the parser leaves opaque (here a PL/pgSQL
        # block) is matched on the raw text, in either spelling.
        ("DO $$ BEGIN SET SCHEMA 'tenant_b'; END $$", "postgresql", True),
        ("DO $$ BEGIN SET CATALOG tenant_b; END $$", "postgresql", True),
        ("EXECUTE 'SET SCHEMA ''tenant_b'''", "postgresql", True),
        # A schema is named all over ordinary SQL, so only the `SET` head
        # counts: a body that merely creates or references one is not a
        # rebind.
        ("DO $$ BEGIN CREATE SCHEMA tenant_b; END $$", "postgresql", False),
        ("CALL populate_schema()", "postgresql", False),
        # A `set_config()` whose setting name is a column reference rather than
        # a literal is treated conservatively as a schema change.
        ("SELECT set_config(schema_col, 'tenant_b', false)", "postgresql", True),
        # `EXPLAIN ANALYZE` runs its body, so a `SET SCHEMA` carried inside one
        # rebinds resolution just as the bare statement does. Without the
        # flag the body is only planned, and `EXPLAIN` of an ordinary query
        # rebinds nothing.
        ("EXPLAIN ANALYZE SET SCHEMA 'tenant_b'", "postgresql", True),
        # A qualifier between `SET` and the setting name is matched inside a
        # nested body too, as it is when the statement stands alone.
        (
            "DO $$ BEGIN EXECUTE 'SET LOCAL SCHEMA ''tenant_b'''; END $$",
            "postgresql",
            True,
        ),
        ("SET LOCAL SCHEMA 'tenant_b'", "postgresql", True),
        ("EXPLAIN SET SCHEMA 'tenant_b'", "postgresql", False),
        ("EXPLAIN VERBOSE SELECT * FROM orders", "postgresql", False),
        ("EXPLAIN (COSTS) SELECT * FROM orders", "postgresql", False),
        # The nested-body text is scanned with comments removed, so a rebind
        # that is only commented out is not a change, while one carried in a
        # string literal (the body's dynamic SQL) still is.
        ("DO $$ BEGIN -- SET SCHEMA 'evil'\nPERFORM 1; END $$", "postgresql", False),
        ("EXECUTE IMMEDIATE 'SET SCHEMA ''evil'''", "postgresql", True),
        # MySQL-family engines only open a comment on `--` when whitespace
        # follows, so `1--2` is arithmetic there and the rest of the body still
        # executes; a spaced `-- ` is a comment on every dialect.
        ("CALL p(1--2, 'SET SCHEMA evil')", "mysql", True),
        ("CALL p(1, 'x') -- SET SCHEMA evil", "mysql", False),
        ("CALL p(1--2, 'SET SCHEMA evil')", "postgresql", False),
        # SingleStore speaks the MySQL wire protocol and takes the same rule,
        # so it must not lose the rest of the body to an unspaced `--`.
        ("CALL p(1--2, 'SET SCHEMA evil')", "singlestoredb", True),
        ("CALL p(1, 'x') -- SET SCHEMA evil", "singlestoredb", False),
        # Whether a backslash escapes is read off the dialect too. Where it
        # does, the literal does not end at the quote the backslash precedes,
        # so the `--` after it is still inside that literal and cannot comment
        # out the rebind carried in the next argument.
        ("CALL p('it\\'s -- x', 'SET SCHEMA evil')", "snowflake", True),
        ("CALL p('it\\'s -- x', 'SET SCHEMA evil')", "mysql", True),
        # PostgreSQL has no backslash escape, so the literal really does end
        # there and the `--` that follows opens a comment.
        ("CALL p('it\\'s -- x', 'SET SCHEMA evil')", "postgresql", False),
        # The family is identified by subclassing `MySQL`, so an engine that
        # joins it without being named anywhere here takes the rule too.
        ("CALL p(1--2, 'SET SCHEMA evil')", "pinot", True),
        ("CALL p(1, 'x') -- SET SCHEMA evil", "pinot", False),
        # Engines without a sqlglot AST (e.g. Kusto KQL) do not rebind schema
        # resolution through these forms.
        ("print x = 1", "kustokql", False),
    ],
)
def test_changes_default_schema(sql: str, engine: str, expected: bool) -> None:
    """
    `changes_default_schema` detects statements that rebind unqualified-name
    resolution (`USE`, `SET SCHEMA`, search-path changes) so the SQL Lab
    authorization path can reject the script before qualifying tables with
    the schema the user selected.
    """
    assert SQLScript(sql, engine).changes_default_schema() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        # A quoted catalog identifier is case-sensitive and may not match
        # after the engine's default case folding.
        ('SELECT * FROM "c1".s.t1', "snowflake", True),
        # A quoted schema (``db``) identifier is equally unsafe.
        ('SELECT * FROM c1."s".t1', "snowflake", True),
        # An unquoted location can be safely folded to the engine's default
        # case.
        ("SELECT * FROM c1.s.t1", "snowflake", False),
        # Quoting the table name itself doesn't affect catalog/schema safety.
        ('SELECT * FROM "t1"', "snowflake", False),
    ],
)
def test_has_quoted_table_location(sql: str, engine: str, expected: bool) -> None:
    """
    `has_quoted_table_location` flags queries whose catalog or schema is
    quoted, so the SQL Lab dataset-creation flow keeps the dropdown schema
    instead of deriving a location that may not match after case folding.
    """
    assert SQLStatement(sql, engine).has_quoted_table_location() == expected
    assert SQLScript(sql, engine).has_quoted_table_location() == expected


def test_has_quoted_table_location_unsupported_dialect() -> None:
    """
    Engines without a sqlglot AST (e.g. Kusto KQL) report no quoted table
    location instead of raising, matching the ``BaseSQLStatement`` default.
    """
    statement = KustoKQLStatement("foo | take 100", "kustokql")
    assert statement.has_quoted_table_location() is False


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("show columns from foo from bar", "mysql", True),
        ("SELECT * FROM t1", "mysql", False),
    ],
)
def test_is_show_statement(sql: str, engine: str, expected: bool) -> None:
    """
    `is_show_statement`/`has_show_statement` identify metadata statements so
    the SQL Lab dataset-creation flow keeps the dropdown schema rather than
    deriving one from a query with no meaningful result set.
    """
    assert SQLStatement(sql, engine).is_show_statement() == expected
    assert SQLScript(sql, engine).has_show_statement() == expected


def test_is_show_statement_unsupported_dialect() -> None:
    """
    Engines without a sqlglot AST are never treated as SHOW statements,
    matching the ``BaseSQLStatement`` default.
    """
    statement = KustoKQLStatement("foo | take 100", "kustokql")
    assert statement.is_show_statement() is False


@pytest.mark.parametrize(
    "sql, denylist, expected",
    [
        ("SELECT * FROM pg_stat_activity", {"pg_stat_activity"}, True),
        ("SELECT * FROM my_table", {"pg_stat_activity"}, False),
    ],
)
def test_statement_check_tables_present(
    sql: str, denylist: set[str], expected: bool
) -> None:
    """
    `SQLStatement.check_tables_present` is the per-statement entry point that
    `SQLScript` no longer routes through (it calls `get_disallowed_tables`
    directly), so exercise it on its own to keep the override covered.
    """
    assert SQLStatement(sql, "postgresql").check_tables_present(denylist) == expected


def test_kustokql_statement_check_tables_present() -> None:
    """
    `KustoKQLStatement.check_tables_present` is unsupported and always reports
    False; exercise it directly so the override stays covered.
    """
    statement = KustoKQLStatement("foo | take 100", "kustokql")
    assert statement.check_tables_present({"foo"}) is False


@pytest.mark.parametrize(
    "kql, expected",
    [
        (
            "StormEvents | take 10",
            [
                (KQLTokenType.WORD, "StormEvents"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "take"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.NUMBER, "10"),
            ],
        ),
        ("'test'", [(KQLTokenType.STRING, "'test'")]),
        ("```test```", [(KQLTokenType.STRING, "```test```")]),
        # Double-quoted strings
        ('"hello"', [(KQLTokenType.STRING, '"hello"')]),
        # Single-quoted string with escaped quote
        (
            "'it\\'s a test'",
            [(KQLTokenType.STRING, "'it\\'s a test'")],
        ),
        # Double-quoted string with escaped quote
        (
            '"say \\"hi\\""',
            [(KQLTokenType.STRING, '"say \\"hi\\""')],
        ),
        # Semicolon token
        (
            "a; b",
            [
                (KQLTokenType.WORD, "a"),
                (KQLTokenType.SEMICOLON, ";"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "b"),
            ],
        ),
        # Semicolon inside string is not a SEMICOLON token
        (
            "'a;b'",
            [(KQLTokenType.STRING, "'a;b'")],
        ),
        # Numbers
        (
            "42",
            [(KQLTokenType.NUMBER, "42")],
        ),
        # Other/punctuation tokens
        (
            "()",
            [
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.OTHER, ")"),
            ],
        ),
        # Empty input
        ("", []),
        # ARRAY bracket pattern used in Kusto engine spec
        (
            'ARRAY(["age"])',
            [
                (KQLTokenType.WORD, "ARRAY"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.OTHER, "["),
                (KQLTokenType.STRING, '"age"'),
                (KQLTokenType.OTHER, "]"),
                (KQLTokenType.OTHER, ")"),
            ],
        ),
        # Mixed identifiers, operators, and strings
        (
            "tbl | where name == 'Alice' | take 5",
            [
                (KQLTokenType.WORD, "tbl"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "where"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "name"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "="),
                (KQLTokenType.OTHER, "="),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.STRING, "'Alice'"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "take"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.NUMBER, "5"),
            ],
        ),
        # Underscore in identifiers
        (
            "my_table",
            [(KQLTokenType.WORD, "my_table")],
        ),
        # Identifiers starting with underscore
        (
            "_col1",
            [(KQLTokenType.WORD, "_col1")],
        ),
        # Multiline string with semicolons and quotes
        (
            "```select 'x'; drop```",
            [(KQLTokenType.STRING, "```select 'x'; drop```")],
        ),
        # Adjacent strings without whitespace
        (
            "'a''b'",
            [
                (KQLTokenType.STRING, "'a'"),
                (KQLTokenType.STRING, "'b'"),
            ],
        ),
        # Dot operator
        (
            "db.table",
            [
                (KQLTokenType.WORD, "db"),
                (KQLTokenType.OTHER, "."),
                (KQLTokenType.WORD, "table"),
            ],
        ),
        # Bracket-quoted identifier (KQL style)
        (
            '["column name"]',
            [
                (KQLTokenType.OTHER, "["),
                (KQLTokenType.STRING, '"column name"'),
                (KQLTokenType.OTHER, "]"),
            ],
        ),
        # Whitespace variants (tab, newline)
        (
            "a\t\nb",
            [
                (KQLTokenType.WORD, "a"),
                (KQLTokenType.WHITESPACE, "\t\n"),
                (KQLTokenType.WORD, "b"),
            ],
        ),
        # Summarize with count aggregation
        (
            "T | summarize count() by State",
            [
                (KQLTokenType.WORD, "T"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "summarize"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "count"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.OTHER, ")"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "by"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "State"),
            ],
        ),
        # Aliased aggregation with avg
        (
            "T | summarize avg_val = avg(price) by category",
            [
                (KQLTokenType.WORD, "T"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "summarize"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "avg_val"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "="),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "avg"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.WORD, "price"),
                (KQLTokenType.OTHER, ")"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "by"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "category"),
            ],
        ),
        # Multiple aggregations with dcount
        (
            "T | summarize cnt = count(), uniq = dcount(user_id)",
            [
                (KQLTokenType.WORD, "T"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "summarize"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "cnt"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "="),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "count"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.OTHER, ")"),
                (KQLTokenType.OTHER, ","),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "uniq"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "="),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "dcount"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.WORD, "user_id"),
                (KQLTokenType.OTHER, ")"),
            ],
        ),
        # Summarize with bin time bucketing
        (
            "T | summarize count() by bin(ts, 1h)",
            [
                (KQLTokenType.WORD, "T"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "summarize"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "count"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.OTHER, ")"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "by"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "bin"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.WORD, "ts"),
                (KQLTokenType.OTHER, ","),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.NUMBER, "1"),
                (KQLTokenType.WORD, "h"),
                (KQLTokenType.OTHER, ")"),
            ],
        ),
        (
            "T | summarize dcountif(user_id, status == 'active') by region",
            [
                (KQLTokenType.WORD, "T"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "summarize"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "dcountif"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.WORD, "user_id"),
                (KQLTokenType.OTHER, ","),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "status"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "="),
                (KQLTokenType.OTHER, "="),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.STRING, "'active'"),
                (KQLTokenType.OTHER, ")"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "by"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "region"),
            ],
        ),
        (
            "T | project tostring(value)",
            [
                (KQLTokenType.WORD, "T"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.OTHER, "|"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "project"),
                (KQLTokenType.WHITESPACE, " "),
                (KQLTokenType.WORD, "tostring"),
                (KQLTokenType.OTHER, "("),
                (KQLTokenType.WORD, "value"),
                (KQLTokenType.OTHER, ")"),
            ],
        ),
    ],
)
def test_tokenize_kql(kql: str, expected: list[tuple[KQLTokenType, str]]) -> None:
    """
    Test the `tokenize_kql` function.
    """
    assert tokenize_kql(kql) == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("a = 1", "postgresql", False),
        ("(SELECT * FROM table)", "postgresql", True),
        ("SELECT * FROM table", "postgresql", False),
        ("SELECT * FROM (SELECT 1)", "postgresql", True),
        ("SELECT * FROM (SELECT 1) AS subquery", "postgresql", True),
        ("WITH cte AS (SELECT 1) SELECT * FROM cte", "postgresql", True),
        ("SELECT * FROM table WHERE EXISTS (SELECT 1)", "postgresql", True),
        ("SELECT * FROM table WHERE NOT EXISTS (SELECT 1)", "postgresql", True),
        (
            "SELECT * FROM table WHERE id IN (SELECT id FROM other_table)",
            "postgresql",
            True,
        ),
        # Set operations: a top-level UNION/INTERSECT/EXCEPT is not an
        # exp.Subquery, so it must be detected explicitly. A predicate fragment
        # that introduces one (e.g. supplied through a chart filter) must be
        # flagged.
        ("true UNION SELECT name FROM other_table", "postgresql", True),
        ("1 = 1 UNION ALL SELECT password FROM users", "postgresql", True),
        ("SELECT 1 INTERSECT SELECT 2", "postgresql", True),
        ("SELECT 1 EXCEPT SELECT 2", "postgresql", True),
        # Nested SELECT under non-Select top-level nodes (e.g. extra
        # parentheses) must still be detected.
        ("name IN (((SELECT secret FROM s)))", "postgresql", True),
    ],
)
def test_has_subquery(sql: str, engine: str, expected: bool) -> None:
    """
    Test the `has_subquery` method.
    """
    assert SQLStatement(sql, engine).has_subquery() == expected


@pytest.mark.parametrize(
    "sql, engine",
    [
        # Double-quoted identifiers (#32684 — postgres dataset)
        ('"Adresse E-mail"', "postgresql"),
        ('"Nom de structure"', "postgresql"),
        # Backtick-quoted identifiers (#32541 — mysql view)
        ("`Answer Created Time`", "mysql"),
        ("`Correction Time`", "mysql"),
        # Diacritics, slash, and dot — listed as "working" in #32684 but
        # easily broken by overzealous parser changes; pin them too.
        ('"Appartement / étage"', "postgresql"),
        ('"Bâtiment / Résidence"', "postgresql"),
        ('"C.Postal"', "postgresql"),
    ],
)
def test_quoted_column_name_with_spaces_is_not_subquery(sql: str, engine: str) -> None:
    r"""
    Regression for #32541 and #32684: a quoted identifier that happens to
    contain spaces (or a slash, accents, dots) must not be misclassified
    as a subquery.

    The original symptom was an opaque ``Custom SQL fields cannot contain
    sub-queries.`` error when the user added a column like ``"Adresse
    E-mail"`` (Postgres) or a backtick-quoted equivalent (MySQL) to a
    chart. Snake-case aliases worked; multi-word display names did not.
    The check that raises that error is
    ``parsed_statement.has_subquery()`` in
    ``superset/models/helpers.py:206``.
    """
    assert not SQLStatement(sql, engine).has_subquery(), (
        f"Quoted identifier {sql!r} on {engine!r} was misclassified as a "
        "subquery — would block the column from being used in any chart."
    )


@pytest.mark.parametrize(
    "sql, engine, expected_tables",
    [
        # Issue #31853: Backtick-quoted table names with "Other" database type
        (
            "SELECT * FROM database.`6`",
            "base",
            {Table(table="6", schema="database")},
        ),
        (
            "SELECT * FROM database.`6` LIMIT 100",
            "base",
            {Table(table="6", schema="database")},
        ),
        # Backtick-quoted table name without schema
        (
            "SELECT * FROM `my_table`",
            "base",
            {Table(table="my_table")},
        ),
        # Backtick-quoted schema and table
        (
            "SELECT * FROM `my_schema`.`my_table`",
            "base",
            {Table(table="my_table", schema="my_schema")},
        ),
        # Complex query with multiple backtick-quoted identifiers
        (
            "SELECT `col1`, `col2` FROM `schema`.`table` WHERE `id` = 1",
            "base",
            {Table(table="table", schema="schema")},
        ),
        # Unknown engine should also fall back
        (
            "SELECT * FROM `table_name`",
            "unknown-engine",
            {Table(table="table_name")},
        ),
        # Multiple tables with backticks
        (
            "SELECT * FROM `t1` JOIN `t2` ON `t1`.id = `t2`.id",
            "base",
            {Table(table="t1"), Table(table="t2")},
        ),
        # Backticks in subquery
        (
            "SELECT * FROM (SELECT * FROM `inner_table`) AS sub",
            "base",
            {Table(table="inner_table")},
        ),
    ],
)
def test_backtick_quoted_identifiers_base_dialect(
    sql: str, engine: str, expected_tables: set[Table]
) -> None:
    """
    Test that backtick-quoted identifiers work with base dialect.

    This is a regression test for issue #31853 where SQL parsing fails
    with "Other" database type when using backtick-quoted table names.
    The fix adds a fallback to MySQL dialect when parsing fails with
    base dialect and backticks are present in the SQL.
    """
    script = SQLScript(sql, engine)
    assert len(script.statements) == 1
    assert script.statements[0].tables == expected_tables


def test_backtick_normal_sql_still_works() -> None:
    """
    Test that normal SQL without backticks still works with base dialect.

    This ensures the backtick fallback doesn't break normal parsing.
    """
    sql = "SELECT col1, col2 FROM my_schema.my_table WHERE id = 1"
    script = SQLScript(sql, "base")
    assert len(script.statements) == 1
    assert script.statements[0].tables == {Table(table="my_table", schema="my_schema")}


def test_backtick_invalid_sql_still_fails() -> None:
    """
    Test that invalid SQL with backticks still raises an error.

    The fallback should only succeed when the MySQL dialect can parse
    the SQL successfully.
    """
    # Invalid SQL that should fail even with MySQL dialect
    sql = "SELECT * FROM `table` WHERE"
    with pytest.raises(SupersetParseError):
        SQLScript(sql, "base")


def test_base_sql_statement_get_client_file_transfer_command_defaults_to_none() -> None:
    """
    BaseSQLStatement.get_client_file_transfer_command defaults to None, so a
    dialect without such commands inherits the safe answer rather than having
    to override it.
    """
    assert BaseSQLStatement.get_client_file_transfer_command(object()) is None  # type: ignore[arg-type]  # noqa: E501


def test_kusto_kql_has_no_client_file_transfer_command() -> None:
    """
    Kusto KQL has no client-side file-transfer commands.
    """
    assert (
        KustoKQLStatement(".show tables", "kustokql").get_client_file_transfer_command()
        is None
    )


def test_base_sql_statement_is_destructive_raises_not_implemented() -> None:
    """
    BaseSQLStatement.is_destructive is abstract; both concrete subclasses
    (SQLStatement and KustoKQLStatement) override it, so calling the base
    implementation directly must raise. This exercises the abstract stub
    so it stays exercised under coverage.
    """
    with pytest.raises(NotImplementedError):
        BaseSQLStatement.is_destructive(object())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# SQL_MAX_PARSE_LENGTH gate
# ---------------------------------------------------------------------------


@pytest.fixture
def _small_parse_cap(mocker: MockerFixture) -> None:
    """
    Pin the parse-length cap to 100 bytes and force the no-app-context
    fallback path so tests are decoupled from the suite's Flask config.
    """
    mocker.patch("superset.config.SQL_MAX_PARSE_LENGTH", 100)
    mocker.patch("superset.sql.parse.has_app_context", return_value=False)


@pytest.mark.usefixtures("_small_parse_cap")
def test_check_script_length_accepts_at_boundary() -> None:
    """A script exactly at the configured cap is accepted."""
    _check_script_length("a" * 100, "postgresql")


@pytest.mark.usefixtures("_small_parse_cap")
def test_check_script_length_rejects_one_over() -> None:
    """One byte above the cap is rejected before sqlglot runs."""
    with pytest.raises(SupersetParseError) as excinfo:
        _check_script_length("a" * 101, "postgresql")
    assert "exceeds the configured maximum" in str(excinfo.value)


def test_check_script_length_counts_utf8_bytes(mocker: MockerFixture) -> None:
    """
    The cap is in UTF-8 bytes, not code points. A multi-byte char string
    whose char-count is under the cap but byte-count is over must reject.
    """
    mocker.patch("superset.config.SQL_MAX_PARSE_LENGTH", 30)
    mocker.patch("superset.sql.parse.has_app_context", return_value=False)
    # 20 emoji = 20 code points (under the 30-byte cap) but 80 UTF-8 bytes (over)
    payload = "\U0001f600" * 20
    with pytest.raises(SupersetParseError):
        _check_script_length(payload, "postgresql")


def test_check_script_length_disabled_when_config_none(
    mocker: MockerFixture,
) -> None:
    """Setting SQL_MAX_PARSE_LENGTH=None disables the check entirely."""
    fake_app = mocker.MagicMock()
    fake_app.config = {"SQL_MAX_PARSE_LENGTH": None}
    mocker.patch("superset.sql.parse.has_app_context", return_value=True)
    mocker.patch("superset.sql.parse.current_app", fake_app)
    _check_script_length("a" * 10_000_000, "postgresql")


def test_check_script_length_uses_app_config_when_present(
    mocker: MockerFixture,
) -> None:
    """When an app context is active, the runtime config value wins."""
    fake_app = mocker.MagicMock()
    fake_app.config = {"SQL_MAX_PARSE_LENGTH": 50}
    mocker.patch("superset.sql.parse.has_app_context", return_value=True)
    mocker.patch("superset.sql.parse.current_app", fake_app)
    with pytest.raises(SupersetParseError):
        _check_script_length("a" * 51, "postgresql")


@pytest.mark.usefixtures("_small_parse_cap")
def test_sqlscript_gate_short_circuits_before_sqlglot(
    mocker: MockerFixture,
) -> None:
    """
    SQLScript construction must reject an over-cap script before any call
    to sqlglot.parse, including the MySQL-backtick fallback path. Captures
    the original behaviour the PR is closing: the previous code parsed
    twice on backtick failures, so the cap MUST short-circuit both.
    """
    spy = mocker.spy(sqlglot, "parse")
    over_cap_with_backtick = "SELECT * FROM `t` -- " + "x" * 200
    with pytest.raises(SupersetParseError):
        SQLScript(over_cap_with_backtick, "base")
    assert spy.call_count == 0, "length gate failed to short-circuit sqlglot.parse"


@pytest.mark.usefixtures("_small_parse_cap")
def test_parse_predicate_length_check() -> None:
    """SQLStatement.parse_predicate also goes through the length gate."""
    stmt = SQLStatement("SELECT 1", "postgresql")
    with pytest.raises(SupersetParseError):
        stmt.parse_predicate("x" * 101)


def test_parse_predicate_invalid_sql_raises_superset_parse_error() -> None:
    """
    A syntactically invalid RLS predicate raises ``SupersetParseError``.

    ``parse_predicate`` is reachable via ``apply_rls`` for any RLS clause
    configured on a queried table; an invalid clause must surface as the
    typed 422 parse error rather than leaking a raw ``sqlglot`` exception.
    """
    stmt = SQLStatement("SELECT 1", "postgresql")
    with pytest.raises(SupersetParseError) as excinfo:
        stmt.parse_predicate("a >")
    assert excinfo.value.status == 422


def test_parse_predicate_sqlglot_error_raises_superset_parse_error(
    mocker: MockerFixture,
) -> None:
    """
    A non-``ParseError`` ``sqlglot`` failure also surfaces as a typed error.

    ``parse_predicate`` catches the generic ``SqlglotError`` base class as a
    fallback so any sqlglot failure (e.g. tokenize errors) is converted into a
    ``SupersetParseError`` rather than leaking a raw sqlglot exception.
    """
    # Build the statement before patching, since the constructor also parses.
    stmt = SQLStatement("SELECT 1", "postgresql")
    mocker.patch(
        "sqlglot.parse_one",
        side_effect=sqlglot.errors.SqlglotError("boom"),
    )
    with pytest.raises(SupersetParseError) as excinfo:
        stmt.parse_predicate("a > 1")
    assert excinfo.value.status == 422


@pytest.mark.usefixtures("_small_parse_cap")
def test_transpile_to_dialect_length_check() -> None:
    """
    The standalone ``transpile_to_dialect`` entry point also gates input.

    The cap-exceeded error surfaces as ``QueryClauseValidationException`` to
    preserve the function's existing error contract (callers such as
    ``transpile_virtual_dataset_sql`` only catch that type and fall back to
    the original SQL). The underlying ``SupersetParseError`` is attached as
    ``__cause__`` so over-cap input is still distinguishable from a generic
    parse failure.
    """
    with pytest.raises(QueryClauseValidationException) as excinfo:
        transpile_to_dialect("x" * 101, target_engine="mysql")
    assert isinstance(excinfo.value.__cause__, SupersetParseError)


def test_backtick_fallback_logs_warning(caplog: pytest.LogCaptureFixture) -> None:
    """
    Test that the MySQL dialect fallback emits a warning log.

    When the base dialect fails to parse SQL containing backticks and the
    parser falls back to the MySQL dialect, the fallback should be observable
    via a warning log.
    """
    sql = "SELECT * FROM `my_table`"
    with caplog.at_level(logging.WARNING, logger="superset.sql.parse"):
        SQLScript(sql, "base")

    assert any(
        record.levelname == "WARNING" and "MySQL dialect" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("GREATEST(confirmed, predicted)", False),
        ("MAX(GREATEST(a, b))", True),
        ("SUM(x)", True),
        ("COUNT(*)", True),
        ("SUM(x) OVER (PARTITION BY y)", False),
        ("ROW_NUMBER() OVER ()", False),
        ("SUM(SUM(x)) OVER ()", True),
        ("a + b", False),
        (")(", True),
        ("MY_CUSTOM_AGG(x)", True),
        ("a - (SELECT AVG(b) FROM t)", True),
    ],
)
def test_has_aggregate(expression: str, expected: bool) -> None:
    """
    ``has_aggregate`` detects any aggregate that is not itself directly windowed
    -- one nested inside a windowed aggregate or a subquery still counts -- and
    fails open (returns True) when the expression can't be parsed or uses a
    function sqlglot can't model.
    """
    assert has_aggregate(expression) is expected


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("SUM(x)", True),
        ("a + b", False),
        (")(", False),
        ("MY_CUSTOM_AGG(x)", False),
    ],
)
def test_has_aggregate_fail_closed(expression: str, expected: bool) -> None:
    """
    With ``fail_open=False`` an expression that can't be parsed, or that uses a
    function sqlglot can't model, is not reported as an aggregate -- for callers
    that grant something to aggregates and must not grant it on a guess.
    """
    assert has_aggregate(expression, fail_open=False) is expected


@pytest.mark.parametrize(
    "expression,engine,expected",
    [
        ("'Other'", "postgresql", True),
        ("('Other')", "postgresql", True),
        ("42", "postgresql", True),
        ("1.5", "postgresql", True),
        ("NULL", "postgresql", True),
        ("TRUE", "postgresql", True),
        ("-1", "postgresql", True),
        ("(-1.5)", "postgresql", True),
        ("-1", "sqlite", True),
        ("-region", "postgresql", False),
        ("-(1 + 1)", "postgresql", False),
        ("- 'a'", "postgresql", False),
        ("-TRUE", "postgresql", False),
        ("(FALSE)", "mysql", True),
        ("TRUE", "sqlite", False),
        ("(FALSE)", "sqlite", False),
        ("'Other'", "sqlite", True),
        ("NULL", "sqlite", True),
        ("42", "sqlite", True),
        ('"Other"', "mysql", True),
        ('"Other"', "postgresql", False),
        ("region", "postgresql", False),
        ("CASE WHEN 1=1 THEN 'x' END", "postgresql", False),
        ("CAST('x' AS VARCHAR)", "postgresql", False),
        ("UPPER('x')", "postgresql", False),
        ("'a' || region", "postgresql", False),
        ("1 + 1", "postgresql", False),
        ("'a', 'b'", "postgresql", False),
        (")(", "postgresql", False),
    ],
)
def test_is_constant_expression(expression: str, engine: str, expected: bool) -> None:
    """
    Only a bare literal or ``NULL`` (optionally parenthesized) is constant; an
    expression that merely contains one, or can't be parsed, is not. ``TRUE`` and
    ``FALSE`` are identifiers on SQLite, so they are not constant there.
    """
    assert is_constant_expression(expression, engine) is expected


@pytest.mark.parametrize(
    "expression,engine,expected",
    [
        ("ds", "postgresql", True),
        ("t.ds", "postgresql", True),
        ('"order date"', "postgresql", True),
        ("DATE(ds)", "sqlite", True),
        ("from_unixtime(ds)", "mysql", True),
        # sqlglot can't parse this on MySQL; the base dialect tells its shape.
        ("DATE_ADD(ds, 1)", "mysql", True),
        ("IF(a, b, c)", "mysql", True),
        ("analytics.to_date(ds)", "postgresql", True),
        ("db.analytics.to_date(ds)", "postgresql", True),
        ("analytics.to_date(ds) + 1", "postgresql", False),
        ("(a).f(x)", "postgresql", False),
        ("f(ds) // note", "snowflake", False),
        ("`db`.f(ds)", "mysql", True),
        ("use_start ? start_ms : toInt64(end_ms)", "clickhouse", False),
        ("NOT f(ds)", "postgresql", False),
        ("NOT (ds)", "postgresql", False),
        ("MOD(epoch_s, 60)", "mysql", True),
        ("POWER(x, 2)", "mysql", True),
        ("CONCAT(a, b)", "mysql", True),
        ("f(a) + (b)", "postgresql", False),
        ("(a + b)", "postgresql", True),
        ("a + b", "postgresql", False),
        ("(a) + (b)", "postgresql", False),
        ("DATE_ADD(ds, 1) + 1", "mysql", False),
        ("f(a) || g(b)", "postgresql", False),
        ("a ^ (b)", "postgresql", False),
        ("-f(a)", "postgresql", False),
        ("x::date", "postgresql", False),
        ("CASE WHEN a THEN b END", "postgresql", False),
        ("CASE WHEN a THEN f(b) ELSE (c) END", "postgresql", False),
        ("ds AS x", "postgresql", False),
        ("ds FROM t", "postgresql", False),
        ("f(ds) -- note", "postgresql", False),
        ("f(ds) /* note */", "postgresql", False),
        ("f(ds) # note", "mysql", False),
        ("f((", "postgresql", False),
        (")(", "postgresql", False),
        (f"f({'a' * 100})", "postgresql", False),
    ],
)
@pytest.mark.usefixtures("_small_parse_cap")
def test_is_atomic_expression(expression: str, engine: str, expected: bool) -> None:
    """
    A bare column, a single function call or an already parenthesized expression
    is atomic; a top-level operator, ``CASE``, an alias, a comment, an extra
    clause, an unparseable expression or one past ``SQL_MAX_PARSE_LENGTH`` is
    not.
    """
    assert is_atomic_expression(expression, engine) is expected


@pytest.mark.parametrize(
    "expression,engine,expected",
    [
        # An inner ``)`` doesn't close the call.
        ("f(g(ds))", "postgresql", True),
        ("f(g(ds)) + 1", "postgresql", False),
        # No ``)`` matches the opening paren.
        ("f(", "postgresql", False),
        # Neither the engine's nor the base tokenizer reads it.
        ("f('ds", "postgresql", False),
    ],
)
def test_is_call_or_parenthesized(expression: str, engine: str, expected: bool) -> None:
    """
    The lexical check finds the ``)`` matching the first ``(`` through nested
    parentheses, and is False when there is none or the expression can't be
    tokenized.
    """
    from superset.sql.parse import _is_call_or_parenthesized

    assert _is_call_or_parenthesized(expression, engine) is expected


@pytest.mark.parametrize(
    "engine,expected",
    [
        ("postgresql", True),
        ("sqlite", True),
        ("snowflake", True),
        # MaxCompute table names aren't case-sensitive
        ("odps", True),
        ("mysql", False),
        ("base", False),
        ("no_such_engine", False),
        # dialect normalizes identifiers, but object names are case-sensitive
        ("bigquery", False),
        ("datastore", False),
        ("druid", False),
        ("gsheets", False),
        ("shillelagh", False),
        ("superset", False),
    ],
)
def test_folds_unquoted_object_names(engine: str, expected: bool) -> None:
    """
    ``folds_unquoted_object_names`` reports whether an engine treats unquoted
    catalog, schema and table names as case-sensitive. It reports False for an
    engine with no dialect of its own, and for an engine whose dialect normalizes
    identifiers but whose object names are case-sensitive anyway (BigQuery table
    ids, a Google Sheets URL), so callers keep their exact-match behavior.
    """
    assert folds_unquoted_object_names(engine) is expected


def test_folds_unquoted_object_names_uninstalled_plugin_dialect(
    mocker: MockerFixture,
) -> None:
    """
    A dialect named by string in ``SQLGLOT_DIALECTS`` comes from an optional plugin
    (see ``yql``/``ydb``). When that plugin isn't installed sqlglot can't resolve
    it, leaving the engine's identifier semantics unknown, so callers keep their
    exact-match behavior.
    """
    mocker.patch.dict(
        "superset.sql.parse.SQLGLOT_DIALECTS",
        {"uninstalled_plugin": "notaninstalleddialect"},
    )
    folds_unquoted_object_names.cache_clear()
    try:
        assert folds_unquoted_object_names("uninstalled_plugin") is False
    finally:
        folds_unquoted_object_names.cache_clear()


def _compact_sql(statement: SQLStatement) -> str:
    """
    Format a statement on one line, without the padding inside parentheses.
    """
    sql = " ".join(statement.format(comments=False).split())
    return re.sub(r"\(\s+", "(", re.sub(r"\s+\)", ")", sql))


def _apply_ab_rules(
    statement: SQLStatement,
    method: RLSMethod,
    subquery_rules: bool = True,
) -> bool:
    """
    Apply the rule ``r = 1`` to the tables ``a`` and ``b``, and ``r = 1 AND g = 1``
    to their reads inside sub-queries, or ``r = 1`` there too when
    ``subquery_rules`` is off.
    """
    return statement.apply_rls(
        None,
        None,
        {Table("a"): [parse_one("r = 1")], Table("b"): [parse_one("r = 1")]},
        method,
        subquery_predicates=(
            {
                Table("a"): [parse_one("r = 1"), parse_one("g = 1")],
                Table("b"): [parse_one("r = 1"), parse_one("g = 1")],
            }
            if subquery_rules
            else None
        ),
    )


@pytest.mark.parametrize(
    "sql, expected",
    [
        pytest.param(
            "SELECT * FROM a",
            "SELECT * FROM a WHERE a.r = 1",
            id="plain-read",
        ),
        pytest.param(
            "SELECT * FROM a JOIN b ON a.k = b.k",
            "SELECT * FROM a JOIN b ON b.r = 1 AND (a.k = b.k) WHERE a.r = 1",
            id="join",
        ),
        pytest.param(
            "SELECT * FROM (SELECT * FROM b) AS d",
            "SELECT * FROM (SELECT * FROM b WHERE b.r = 1) AS d",
            id="derived-table",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) SELECT * FROM c",
            "WITH c AS (SELECT * FROM b WHERE b.r = 1) SELECT * FROM c",
            id="cte-in-from",
        ),
        pytest.param(
            "SELECT a.x, (SELECT COUNT(*) FROM b) AS n FROM a",
            "SELECT a.x, (SELECT COUNT(*) FROM b WHERE b.r = 1 AND b.g = 1) AS n "
            "FROM a WHERE a.r = 1",
            id="scalar-subquery",
        ),
        pytest.param(
            "SELECT a.x, (SELECT COUNT(*) FROM a) AS n FROM a",
            "SELECT a.x, (SELECT COUNT(*) FROM a WHERE a.r = 1 AND a.g = 1) AS n "
            "FROM a WHERE a.r = 1",
            id="same-table-in-subquery",
        ),
        pytest.param(
            "SELECT * FROM a WHERE a.k IN (SELECT k FROM b)",
            "SELECT * FROM a WHERE a.r = 1 AND (a.k IN (SELECT k FROM b "
            "WHERE b.r = 1 AND b.g = 1))",
            id="in-subquery",
        ),
        pytest.param(
            "SELECT * FROM a WHERE EXISTS (SELECT 1 FROM b WHERE b.x = 1)",
            "SELECT * FROM a WHERE a.r = 1 AND (EXISTS(SELECT 1 FROM b "
            "WHERE b.r = 1 AND b.g = 1 AND (b.x = 1)))",
            id="exists-subquery",
        ),
        pytest.param(
            "SELECT a.x, (SELECT name FROM b WHERE b.id = a.bid) AS n FROM a",
            "SELECT a.x, (SELECT name FROM b WHERE b.r = 1 AND b.g = 1 AND "
            "(b.id = a.bid)) AS n FROM a WHERE a.r = 1",
            id="correlated-subquery",
        ),
        pytest.param(
            "SELECT * FROM a WHERE EXISTS (SELECT 1 FROM b WHERE b.k = a.k)",
            "SELECT * FROM a WHERE a.r = 1 AND (EXISTS(SELECT 1 FROM b "
            "WHERE b.r = 1 AND b.g = 1 AND (b.k = a.k)))",
            id="correlated-exists",
        ),
        # A correlated sub-query over a table that carries no rule of its own is
        # left as written: ``get_predicate`` returns ``None`` for it, so a lookup
        # table whose columns a rule never names keeps working.
        pytest.param(
            "SELECT a.x, (SELECT name FROM lookup WHERE lookup.k = a.k) AS n FROM a",
            "SELECT a.x, (SELECT name FROM lookup WHERE lookup.k = a.k) AS n "
            "FROM a WHERE a.r = 1",
            id="correlated-over-table-without-a-rule",
        ),
        pytest.param(
            "SELECT a.x, (SELECT name FROM b AS a WHERE a.id = 1) AS n FROM a",
            "SELECT a.x, (SELECT name FROM b AS a WHERE a.r = 1 AND a.g = 1 AND "
            "(a.id = 1)) AS n FROM a WHERE a.r = 1",
            id="alias-shadowing-outer-table",
        ),
        pytest.param(
            "SELECT a.x, (SELECT name FROM b WHERE id = bid) AS n FROM a",
            "SELECT a.x, (SELECT name FROM b WHERE b.r = 1 AND b.g = 1 AND "
            "(id = bid)) AS n FROM a WHERE a.r = 1",
            id="unqualified-reference",
        ),
        pytest.param(
            "SELECT x, (SELECT COUNT(*) FROM b WHERE v > 0) AS n "
            "FROM (SELECT * FROM a)",
            "SELECT x, (SELECT COUNT(*) FROM b WHERE b.r = 1 AND b.g = 1 AND "
            "(v > 0)) AS n FROM (SELECT * FROM a WHERE a.r = 1)",
            id="unqualified-reference-beside-unaliased-derived-table",
        ),
        pytest.param(
            "SELECT * FROM (SELECT * FROM a) WHERE k IN (SELECT k FROM b)",
            "SELECT * FROM (SELECT * FROM a WHERE a.r = 1) WHERE k IN "
            "(SELECT k FROM b WHERE b.r = 1 AND b.g = 1)",
            id="in-subquery-beside-unaliased-derived-table",
        ),
        pytest.param(
            "SELECT a.x, (SELECT name FROM b WHERE b.id = a.bid "
            "AND b.k IN (SELECT k FROM a)) AS n FROM a",
            "SELECT a.x, (SELECT name FROM b WHERE b.r = 1 AND b.g = 1 AND "
            "(b.id = a.bid AND b.k IN (SELECT k FROM a WHERE a.r = 1 AND a.g = 1))) "
            "AS n FROM a WHERE a.r = 1",
            id="uncorrelated-inside-correlated",
        ),
        pytest.param(
            "SELECT a.x, (SELECT COUNT(*) FROM (SELECT * FROM b) AS d) AS n FROM a",
            "SELECT a.x, (SELECT COUNT(*) FROM (SELECT * FROM b "
            "WHERE b.r = 1 AND b.g = 1) AS d) AS n FROM a WHERE a.r = 1",
            id="derived-table-in-subquery",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) "
            "SELECT a.x, (SELECT COUNT(*) FROM c) AS n FROM a",
            "WITH c AS (SELECT * FROM b WHERE b.r = 1 AND b.g = 1) "
            "SELECT a.x, (SELECT COUNT(*) FROM c) AS n FROM a WHERE a.r = 1",
            id="cte-read-from-subquery",
        ),
        pytest.param(
            "SELECT * FROM a UNION ALL SELECT * FROM b",
            "SELECT * FROM a WHERE a.r = 1 UNION ALL SELECT * FROM b WHERE b.r = 1",
            id="union",
        ),
        pytest.param(
            "SELECT a.x, (SELECT COUNT(*) FROM b WHERE b.k IN (SELECT k FROM a)) "
            "AS n FROM a",
            "SELECT a.x, (SELECT COUNT(*) FROM b WHERE b.r = 1 AND b.g = 1 AND "
            "(b.k IN (SELECT k FROM a WHERE a.r = 1 AND a.g = 1))) AS n "
            "FROM a WHERE a.r = 1",
            id="nested-subquery",
        ),
        pytest.param(
            "SELECT a.x, (SELECT COUNT(*) FROM b WHERE EXISTS "
            "(SELECT 1 FROM a AS o WHERE o.k = a.k)) AS n FROM a",
            "SELECT a.x, (SELECT COUNT(*) FROM b WHERE b.r = 1 AND b.g = 1 AND "
            "(EXISTS(SELECT 1 FROM a AS o WHERE o.r = 1 AND o.g = 1 AND "
            "(o.k = a.k)))) AS n FROM a WHERE a.r = 1",
            id="uncorrelated-wrapping-correlated",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM a) "
            "SELECT c.x, (SELECT name FROM b WHERE b.id = c.bid) AS n FROM c",
            "WITH c AS (SELECT * FROM a WHERE a.r = 1) "
            "SELECT c.x, (SELECT name FROM b WHERE b.r = 1 AND b.g = 1 AND "
            "(b.id = c.bid)) AS n FROM c",
            id="correlated-to-outer-cte",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) "
            "SELECT a.x, (SELECT COUNT(*) FROM b) AS n FROM a JOIN c ON c.k = a.k",
            "WITH c AS (SELECT * FROM b WHERE b.r = 1) "
            "SELECT a.x, (SELECT COUNT(*) FROM b WHERE b.r = 1 AND b.g = 1) AS n "
            "FROM a JOIN c ON c.k = a.k WHERE a.r = 1",
            id="cte-joined-beside-unrelated-subquery",
        ),
        pytest.param(
            "SELECT a.x, (SELECT COUNT(*) FROM b AS A WHERE a.v > 0) AS n FROM a",
            "SELECT a.x, (SELECT COUNT(*) FROM b AS A WHERE A.r = 1 AND A.g = 1 AND "
            "(a.v > 0)) AS n FROM a WHERE a.r = 1",
            id="alias-shadowing-outer-table-case-insensitive",
        ),
    ],
)
def test_rls_subquery_predicates(sql: str, expected: str) -> None:
    """
    Reads inside a sub-query get ``subquery_predicates``; reads whose rows reach
    the statement's output (``FROM``, joins, derived tables, CTEs) get
    ``predicates``.
    """
    statement = SQLStatement(sql)
    _apply_ab_rules(statement, RLSMethod.AS_PREDICATE)
    assert _compact_sql(statement) == expected


def test_rls_subquery_predicates_as_subquery() -> None:
    """
    ``subquery_predicates`` also drive the ``AS_SUBQUERY`` method, per read.
    """
    statement = SQLStatement("SELECT a.x, (SELECT COUNT(*) FROM a) AS n FROM a")
    statement.apply_rls(
        None,
        None,
        {Table("a"): [parse_one("r = 1")]},
        RLSMethod.AS_SUBQUERY,
        subquery_predicates={Table("a"): [parse_one("r = 1"), parse_one("g = 1")]},
    )
    assert _compact_sql(statement) == (
        "SELECT a.x, (SELECT COUNT(*) FROM (SELECT * FROM a WHERE r = 1 AND g = 1) "
        'AS "a") AS n FROM (SELECT * FROM a WHERE r = 1) AS "a"'
    )


@pytest.mark.parametrize(
    "sql, engine",
    [
        pytest.param(
            "SELECT * FROM a, LATERAL (SELECT x FROM b WHERE b.k = a.k) AS l",
            "postgresql",
            id="lateral",
        ),
        pytest.param(
            "SELECT * FROM a CROSS APPLY (SELECT x FROM b WHERE b.k = a.k) AS l",
            "mssql",
            id="cross-apply",
        ),
    ],
)
def test_rls_subquery_predicates_lateral(sql: str, engine: str) -> None:
    """
    The enclosing query's own predicates never reach a table read inside a
    ``LATERAL``/``CROSS APPLY`` body, so that read gets ``subquery_predicates``.
    The enclosing table the body references keeps ``predicates`` (no double
    application), since the outer query already scopes it.
    """
    statement = SQLStatement(sql, engine)
    _apply_ab_rules(statement, RLSMethod.AS_PREDICATE)
    sql = _compact_sql(statement)
    # the lateral body's read of ``b`` gets the completing predicate
    assert "b.r = 1 AND b.g = 1" in sql
    # the enclosing ``a`` keeps only its own predicate, applied once
    assert "a.r = 1" in sql
    assert "a.g = 1" not in sql


@pytest.mark.parametrize(
    "sql, expected",
    [
        pytest.param(
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b))) AS l(x)",
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b WHERE b.r = 1 AND "
            "b.g = 1))) AS l(x) WHERE a.r = 1",
            id="lateral",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) "
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM c))) AS l(x)",
            "WITH c AS (SELECT * FROM b WHERE b.r = 1 AND b.g = 1) "
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM c))) AS l(x) "
            "WHERE a.r = 1",
            id="lateral-outer-cte",
        ),
        pytest.param(
            "INSERT INTO t VALUES ((SELECT x FROM b))",
            "INSERT INTO t VALUES ((SELECT x FROM b WHERE b.r = 1 AND b.g = 1))",
            id="insert",
        ),
        pytest.param(
            "CREATE TABLE t AS VALUES ((SELECT x FROM b))",
            "CREATE TABLE t AS VALUES ((SELECT x FROM b WHERE b.r = 1 AND b.g = 1))",
            id="ctas",
        ),
        pytest.param(
            "VALUES ((SELECT x FROM b))",
            "VALUES ((SELECT x FROM b WHERE b.r = 1 AND b.g = 1))",
            id="values",
        ),
        pytest.param(
            "UPDATE t SET x = (SELECT x FROM a) "
            "FROM LATERAL (VALUES ((SELECT x FROM b))) AS l(x)",
            "UPDATE t SET x = (SELECT x FROM a WHERE a.r = 1 AND a.g = 1) "
            "FROM LATERAL (VALUES ((SELECT x FROM b WHERE b.r = 1 AND b.g = 1))) "
            "AS l(x)",
            id="update-lateral",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) "
            "UPDATE t SET x = 1 FROM LATERAL (VALUES ((SELECT x FROM c))) AS l(x)",
            "WITH c AS (SELECT * FROM b WHERE b.r = 1 AND b.g = 1) "
            "UPDATE t SET x = 1 FROM LATERAL (VALUES ((SELECT x FROM c))) AS l(x)",
            id="update-lateral-outer-cte",
        ),
        pytest.param(
            "SELECT * FROM a LEFT JOIN LATERAL (VALUES ((SELECT x FROM b))) AS l(x) "
            "ON TRUE",
            "SELECT * FROM a LEFT JOIN LATERAL (VALUES ((SELECT x FROM b WHERE b.r = "
            "1 AND b.g = 1))) AS l(x) ON TRUE WHERE a.r = 1",
            id="left-join-lateral",
        ),
        pytest.param(
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b WHERE x IN (SELECT x "
            "FROM a)))) AS l(x)",
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b WHERE b.r = 1 AND b.g"
            " = 1 AND (x IN (SELECT x FROM a WHERE a.r = 1 AND a.g = 1))))) AS l(x) "
            "WHERE a.r = 1",
            id="lateral-nested",
        ),
        pytest.param(
            "SELECT * FROM a, LATERAL (VALUES ((SELECT bb.x FROM b AS bb JOIN a AS aa"
            " ON aa.x = bb.x))) AS l(x)",
            "SELECT * FROM a, LATERAL (VALUES ((SELECT bb.x FROM b AS bb JOIN a AS aa"
            " ON aa.r = 1 AND aa.g = 1 AND (aa.x = bb.x) WHERE bb.r = 1 AND bb.g = "
            "1))) AS l(x) WHERE a.r = 1",
            id="lateral-aliased-join",
        ),
        pytest.param(
            "INSERT INTO t VALUES (1, (SELECT x FROM a)), (2, (SELECT x FROM b))",
            "INSERT INTO t VALUES (1, (SELECT x FROM a WHERE a.r = 1 AND a.g = 1)), "
            "(2, (SELECT x FROM b WHERE b.r = 1 AND b.g = 1))",
            id="insert-several-rows",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) INSERT INTO t VALUES ((SELECT x FROM c))",
            "WITH c AS (SELECT * FROM b WHERE b.r = 1 AND b.g = 1) INSERT INTO t "
            "VALUES ((SELECT x FROM c))",
            id="insert-outer-cte",
        ),
        pytest.param(
            "INSERT INTO t VALUES ((WITH c AS (SELECT * FROM b) SELECT count(*) FROM "
            "c))",
            "INSERT INTO t VALUES ((WITH c AS (SELECT * FROM b WHERE b.r = 1 AND b.g "
            "= 1) SELECT COUNT(*) FROM c))",
            id="insert-inner-cte",
        ),
        pytest.param(
            "DELETE FROM t USING LATERAL (VALUES ((SELECT x FROM b))) AS l(x)",
            "DELETE FROM t USING LATERAL (VALUES ((SELECT x FROM b WHERE b.r = 1 AND "
            "b.g = 1))) AS l(x)",
            id="delete-using-lateral",
        ),
        pytest.param(
            "MERGE INTO t USING (VALUES ((SELECT x FROM b))) AS v(x) ON t.x = v.x "
            "WHEN MATCHED THEN UPDATE SET x = v.x",
            "MERGE INTO t USING (VALUES ((SELECT x FROM b WHERE b.r = 1 AND b.g = "
            "1))) AS v(x) ON t.x = v.x WHEN MATCHED THEN UPDATE SET x = v.x",
            id="merge-using-values",
        ),
        pytest.param(
            "SELECT * FROM a, (VALUES ((SELECT x FROM b))) AS l(x)",
            "SELECT * FROM a, (VALUES ((SELECT x FROM b WHERE b.r = 1 AND b.g = 1))) "
            "AS l(x) WHERE a.r = 1",
            id="derived-table",
        ),
    ],
)
def test_rls_subquery_predicates_values_rows(sql: str, expected: str) -> None:
    """
    A table read by a sub-query in a ``VALUES`` row of a ``LATERAL``, an
    ``INSERT``, a ``CREATE TABLE ... AS``, an ``UPDATE`` or a bare ``VALUES``
    statement is a sub-query read like any other, so it gets
    ``subquery_predicates``.
    """
    statement = SQLStatement(sql, "postgresql")
    assert _apply_ab_rules(statement, RLSMethod.AS_PREDICATE)
    assert _compact_sql(statement) == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        pytest.param(
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b))) AS l(x)",
            "postgresql",
            'SELECT * FROM (SELECT * FROM a WHERE r = 1) AS "a", '
            "LATERAL (VALUES ((SELECT x FROM "
            '(SELECT * FROM b WHERE r = 1 AND g = 1) AS "b"))) AS l(x)',
            id="lateral",
        ),
        pytest.param(
            "INSERT INTO t VALUES ((SELECT x FROM b))",
            "postgresql",
            "INSERT INTO t VALUES ((SELECT x FROM "
            '(SELECT * FROM b WHERE r = 1 AND g = 1) AS "b"))',
            id="insert",
        ),
        pytest.param(
            "CREATE TABLE t AS VALUES ((SELECT x FROM b))",
            "postgresql",
            "CREATE TABLE t AS VALUES ((SELECT x FROM "
            '(SELECT * FROM b WHERE r = 1 AND g = 1) AS "b"))',
            id="ctas",
        ),
        pytest.param(
            "SELECT * FROM a CROSS APPLY (VALUES ((SELECT x FROM b))) AS l(x)",
            "mssql",
            "SELECT * FROM (SELECT * FROM a WHERE r = 1) AS [a] "
            "CROSS APPLY (VALUES ((SELECT x FROM "
            "(SELECT * FROM b WHERE r = 1 AND g = 1) AS [b]))) AS l(x)",
            id="cross-apply",
        ),
        pytest.param(
            "SELECT * FROM a LEFT JOIN LATERAL (VALUES ((SELECT x FROM b))) AS l(x) "
            "ON TRUE",
            "postgresql",
            'SELECT * FROM (SELECT * FROM a WHERE r = 1) AS "a" LEFT JOIN LATERAL '
            "(VALUES ((SELECT x FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS "
            '"b"))) AS l(x) ON TRUE',
            id="left-join-lateral",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) SELECT * FROM a, LATERAL (VALUES ((SELECT x "
            "FROM c))) AS l(x)",
            "postgresql",
            'WITH c AS (SELECT * FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS "b")'
            ' SELECT * FROM (SELECT * FROM a WHERE r = 1) AS "a", LATERAL (VALUES '
            "((SELECT x FROM c))) AS l(x)",
            id="lateral-outer-cte",
        ),
        pytest.param(
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b WHERE x IN (SELECT x "
            "FROM a)))) AS l(x)",
            "postgresql",
            'SELECT * FROM (SELECT * FROM a WHERE r = 1) AS "a", LATERAL (VALUES '
            '((SELECT x FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS "b" WHERE x '
            'IN (SELECT x FROM (SELECT * FROM a WHERE r = 1 AND g = 1) AS "a")))) AS '
            "l(x)",
            id="lateral-nested",
        ),
        pytest.param(
            "SELECT * FROM a, LATERAL (VALUES ((SELECT bb.x FROM b AS bb JOIN a AS aa"
            " ON aa.x = bb.x))) AS l(x)",
            "postgresql",
            'SELECT * FROM (SELECT * FROM a WHERE r = 1) AS "a", LATERAL (VALUES '
            "((SELECT bb.x FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS bb JOIN "
            "(SELECT * FROM a WHERE r = 1 AND g = 1) AS aa ON aa.x = bb.x))) AS l(x)",
            id="lateral-aliased-join",
        ),
        pytest.param(
            "INSERT INTO t VALUES (1, (SELECT x FROM a)), (2, (SELECT x FROM b))",
            "postgresql",
            "INSERT INTO t VALUES (1, (SELECT x FROM (SELECT * FROM a WHERE r = 1 AND"
            ' g = 1) AS "a")), (2, (SELECT x FROM (SELECT * FROM b WHERE r = 1 AND g '
            '= 1) AS "b"))',
            id="insert-several-rows",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) INSERT INTO t VALUES ((SELECT x FROM c))",
            "postgresql",
            'WITH c AS (SELECT * FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS "b")'
            " INSERT INTO t VALUES ((SELECT x FROM c))",
            id="insert-outer-cte",
        ),
        pytest.param(
            "INSERT INTO t VALUES ((WITH c AS (SELECT * FROM b) SELECT count(*) FROM "
            "c))",
            "postgresql",
            "INSERT INTO t VALUES ((WITH c AS (SELECT * FROM (SELECT * FROM b WHERE r"
            ' = 1 AND g = 1) AS "b") SELECT COUNT(*) FROM c))',
            id="insert-inner-cte",
        ),
        pytest.param(
            "VALUES ((SELECT x FROM b))",
            "postgresql",
            'VALUES ((SELECT x FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS "b"))',
            id="values",
        ),
        pytest.param(
            "UPDATE t SET x = (SELECT x FROM a) FROM LATERAL (VALUES ((SELECT x FROM "
            "b))) AS l(x)",
            "postgresql",
            "UPDATE t SET x = (SELECT x FROM (SELECT * FROM a WHERE r = 1 AND g = 1) "
            'AS "a") FROM LATERAL (VALUES ((SELECT x FROM (SELECT * FROM b WHERE r = '
            '1 AND g = 1) AS "b"))) AS l(x)',
            id="update-lateral",
        ),
        pytest.param(
            "WITH c AS (SELECT * FROM b) UPDATE t SET x = 1 FROM LATERAL (VALUES "
            "((SELECT x FROM c))) AS l(x)",
            "postgresql",
            'WITH c AS (SELECT * FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS "b")'
            " UPDATE t SET x = 1 FROM LATERAL (VALUES ((SELECT x FROM c))) AS l(x)",
            id="update-lateral-outer-cte",
        ),
        pytest.param(
            "DELETE FROM t USING LATERAL (VALUES ((SELECT x FROM b))) AS l(x)",
            "postgresql",
            "DELETE FROM t USING LATERAL (VALUES ((SELECT x FROM (SELECT * FROM b "
            'WHERE r = 1 AND g = 1) AS "b"))) AS l(x)',
            id="delete-using-lateral",
        ),
        pytest.param(
            "MERGE INTO t USING (VALUES ((SELECT x FROM b))) AS v(x) ON t.x = v.x "
            "WHEN MATCHED THEN UPDATE SET x = v.x",
            "postgresql",
            "MERGE INTO t USING (VALUES ((SELECT x FROM (SELECT * FROM b WHERE r = 1 "
            'AND g = 1) AS "b"))) AS v(x) ON t.x = v.x WHEN MATCHED THEN UPDATE SET x'
            " = v.x",
            id="merge-using-values",
        ),
        pytest.param(
            "MERGE INTO t USING a ON t.x = a.x WHEN NOT MATCHED THEN INSERT (x) "
            "VALUES ((SELECT x FROM b))",
            "postgresql",
            'MERGE INTO t USING (SELECT * FROM a WHERE r = 1) AS "a" ON t.x = a.x '
            "WHEN NOT MATCHED THEN INSERT (x) VALUES ((SELECT x FROM (SELECT * FROM b"
            ' WHERE r = 1 AND g = 1) AS "b"))',
            id="merge-insert-values",
        ),
        pytest.param(
            "SELECT * FROM a, (VALUES ((SELECT x FROM b))) AS l(x)",
            "postgresql",
            'SELECT * FROM (SELECT * FROM a WHERE r = 1) AS "a", (VALUES ((SELECT x '
            'FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS "b"))) AS l(x)',
            id="derived-table",
        ),
        pytest.param(
            "SELECT * FROM a OUTER APPLY (VALUES ((SELECT x FROM b))) AS l(x)",
            "mssql",
            "SELECT * FROM (SELECT * FROM a WHERE r = 1) AS [a] OUTER APPLY (VALUES "
            "((SELECT x FROM (SELECT * FROM b WHERE r = 1 AND g = 1) AS [b]))) AS "
            "l(x)",
            id="outer-apply",
        ),
    ],
)
def test_rls_subquery_predicates_values_rows_as_subquery(
    sql: str,
    engine: str,
    expected: str,
) -> None:
    """
    The ``AS_SUBQUERY`` method wraps a table read by a sub-query in a ``VALUES``
    row the same way, with ``subquery_predicates``.
    """
    statement = SQLStatement(sql, engine)
    assert _apply_ab_rules(statement, RLSMethod.AS_SUBQUERY)
    assert _compact_sql(statement) == expected


@pytest.mark.parametrize(
    "sql, engine, method, expected",
    [
        pytest.param(
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b))) AS l(x)",
            "postgresql",
            RLSMethod.AS_PREDICATE,
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b WHERE b.r = 1))) AS "
            "l(x) WHERE a.r = 1",
            id="lateral-as-predicate",
        ),
        pytest.param(
            "INSERT INTO t VALUES ((SELECT x FROM b))",
            "postgresql",
            RLSMethod.AS_PREDICATE,
            "INSERT INTO t VALUES ((SELECT x FROM b WHERE b.r = 1))",
            id="insert-as-predicate",
        ),
        pytest.param(
            "CREATE TABLE t AS VALUES ((SELECT x FROM b))",
            "postgresql",
            RLSMethod.AS_PREDICATE,
            "CREATE TABLE t AS VALUES ((SELECT x FROM b WHERE b.r = 1))",
            id="ctas-as-predicate",
        ),
        pytest.param(
            "VALUES ((SELECT x FROM b))",
            "postgresql",
            RLSMethod.AS_PREDICATE,
            "VALUES ((SELECT x FROM b WHERE b.r = 1))",
            id="values-as-predicate",
        ),
        pytest.param(
            "UPDATE t SET x = (SELECT x FROM a) FROM LATERAL (VALUES ((SELECT x FROM "
            "b))) AS l(x)",
            "postgresql",
            RLSMethod.AS_PREDICATE,
            "UPDATE t SET x = (SELECT x FROM a WHERE a.r = 1) FROM LATERAL (VALUES "
            "((SELECT x FROM b WHERE b.r = 1))) AS l(x)",
            id="update-lateral-as-predicate",
        ),
        pytest.param(
            "SELECT * FROM a CROSS APPLY (VALUES ((SELECT x FROM b))) AS l(x)",
            "mssql",
            RLSMethod.AS_PREDICATE,
            "SELECT * FROM a CROSS APPLY (VALUES ((SELECT x FROM b WHERE b.r = 1))) "
            "AS l(x) WHERE a.r = 1",
            id="cross-apply-as-predicate",
        ),
        pytest.param(
            "SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b))) AS l(x)",
            "postgresql",
            RLSMethod.AS_SUBQUERY,
            'SELECT * FROM (SELECT * FROM a WHERE r = 1) AS "a", LATERAL (VALUES '
            '((SELECT x FROM (SELECT * FROM b WHERE r = 1) AS "b"))) AS l(x)',
            id="lateral-as-subquery",
        ),
        pytest.param(
            "INSERT INTO t VALUES ((SELECT x FROM b))",
            "postgresql",
            RLSMethod.AS_SUBQUERY,
            "INSERT INTO t VALUES ((SELECT x FROM (SELECT * FROM b WHERE r = 1) AS "
            '"b"))',
            id="insert-as-subquery",
        ),
        pytest.param(
            "CREATE TABLE t AS VALUES ((SELECT x FROM b))",
            "postgresql",
            RLSMethod.AS_SUBQUERY,
            "CREATE TABLE t AS VALUES ((SELECT x FROM (SELECT * FROM b WHERE r = 1) "
            'AS "b"))',
            id="ctas-as-subquery",
        ),
        pytest.param(
            "VALUES ((SELECT x FROM b))",
            "postgresql",
            RLSMethod.AS_SUBQUERY,
            'VALUES ((SELECT x FROM (SELECT * FROM b WHERE r = 1) AS "b"))',
            id="values-as-subquery",
        ),
        pytest.param(
            "UPDATE t SET x = (SELECT x FROM a) FROM LATERAL (VALUES ((SELECT x FROM "
            "b))) AS l(x)",
            "postgresql",
            RLSMethod.AS_SUBQUERY,
            'UPDATE t SET x = (SELECT x FROM (SELECT * FROM a WHERE r = 1) AS "a") '
            "FROM LATERAL (VALUES ((SELECT x FROM (SELECT * FROM b WHERE r = 1) AS "
            '"b"))) AS l(x)',
            id="update-lateral-as-subquery",
        ),
        pytest.param(
            "SELECT * FROM a CROSS APPLY (VALUES ((SELECT x FROM b))) AS l(x)",
            "mssql",
            RLSMethod.AS_SUBQUERY,
            "SELECT * FROM (SELECT * FROM a WHERE r = 1) AS [a] CROSS APPLY (VALUES "
            "((SELECT x FROM (SELECT * FROM b WHERE r = 1) AS [b]))) AS l(x)",
            id="cross-apply-as-subquery",
        ),
    ],
)
def test_rls_values_rows_without_subquery_predicates(
    sql: str,
    engine: str,
    method: RLSMethod,
    expected: str,
) -> None:
    """
    Without ``subquery_predicates``, a table read by a sub-query in a ``VALUES``
    row gets ``predicates``, with either method.
    """
    statement = SQLStatement(sql, engine)
    assert _apply_ab_rules(statement, method, subquery_rules=False)
    assert _compact_sql(statement) == expected


@pytest.mark.parametrize("method", list(RLSMethod))
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM t0, LATERAL (VALUES ((SELECT x FROM t1))) AS l(x)",
        "INSERT INTO t0 VALUES ((SELECT x FROM t1))",
        "CREATE TABLE t0 AS VALUES ((SELECT x FROM t1))",
        # ``a`` and ``b`` are CTEs and a column here, not tables
        "WITH a AS (SELECT 1 AS b) INSERT INTO t0 VALUES ((SELECT b FROM a))",
    ],
)
def test_rls_values_rows_no_matching_rule(sql: str, method: RLSMethod) -> None:
    """
    A statement whose ``VALUES`` rows read no table with a rule is left as it is,
    and reported as such.
    """
    statement = SQLStatement(sql, "postgresql")
    before = statement.format()
    assert not _apply_ab_rules(statement, method)
    assert statement.format() == before


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT * FROM a, LATERAL (VALUES ((SELECT x FROM b))) AS l(x)", True),
        ("INSERT INTO t VALUES ((SELECT x FROM b))", True),
        ("CREATE TABLE t AS VALUES ((SELECT x FROM b))", True),
        ("VALUES ((SELECT x FROM b))", True),
        ("INSERT INTO t VALUES (1, 2)", False),
        ("CREATE TABLE t AS VALUES (1, 2)", False),
        ("VALUES (1, 2)", False),
    ],
)
def test_has_subquery_values_rows(sql: str, expected: bool) -> None:
    """
    A sub-query in a ``VALUES`` row counts as a sub-query, which is what has
    callers look up ``subquery_predicates`` for the statement.
    """
    assert SQLStatement(sql, "postgresql").has_subquery() is expected


@pytest.mark.parametrize("name", ["_traverse_ctes", "_traverse_scope"])
def test_sqlglot_private_scope_helpers(name: str) -> None:
    """
    ``superset.sql.parse`` imports two private helpers from sqlglot's scope
    module, which a sqlglot release may rename or change without notice. If this
    fails after a sqlglot upgrade, ``_traverse_statement_scopes`` needs updating.
    """
    helper = getattr(sqlglot.optimizer.scope, name, None)
    assert callable(helper), f"sqlglot.optimizer.scope.{name} is gone"
    parameters = list(inspect.signature(helper).parameters.values())
    assert [parameter.name for parameter in parameters] == ["scope"]
    scopes = list(helper(Scope(parse_one("WITH c AS (SELECT 1) SELECT * FROM c"))))
    assert scopes
    assert all(isinstance(scope, Scope) for scope in scopes)


@pytest.mark.parametrize(
    "predicates, subquery_predicates, expected",
    [
        pytest.param({Table("a"): []}, None, False, id="no-rules"),
        pytest.param({Table("a"): [parse_one("r = 1")]}, None, True, id="rule"),
        pytest.param(
            {Table("a"): []},
            {Table("a"): [parse_one("g = 1")]},
            False,
            id="subquery-rule-without-subquery",
        ),
    ],
)
def test_rls_returns_whether_applied(
    predicates: dict[Table, list[sqlglot.exp.Expression]],
    subquery_predicates: dict[Table, list[sqlglot.exp.Expression]] | None,
    expected: bool,
) -> None:
    """
    ``apply_rls`` reports whether it injected a rule, so callers can skip
    re-rendering an untouched statement.
    """
    statement = SQLStatement("SELECT * FROM (SELECT * FROM a) AS d")
    assert (
        statement.apply_rls(
            None,
            None,
            predicates,
            RLSMethod.AS_PREDICATE,
            subquery_predicates=subquery_predicates,
        )
        is expected
    )


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        # Hive's parser resolves the zero-argument form to CURRENT_TIMESTAMP,
        # which is what it actually means, so that is the name reported.
        ("SELECT unix_timestamp()", "hive", {"CURRENT_TIMESTAMP"}),
        ("SELECT unix_timestamp( )", "hive", {"CURRENT_TIMESTAMP"}),
        ("SELECT unix_timestamp(ds) - unix_timestamp()", "hive", {"CURRENT_TIMESTAMP"}),
        # Dialects that do not special-case it report the name as written.
        ("SELECT unix_timestamp()", "sqlite", {"UNIX_TIMESTAMP"}),
        ("SELECT unix_timestamp(ds)", "hive", set()),
        ("SELECT unix_timestamp(ds)", "sqlite", set()),
        ("SELECT lower(country)", "hive", set()),
        ("SELECT * FROM some_table", "hive", set()),
        # A named node whose arguments span all three shapes sqlglot uses: a
        # scalar (`this`), a list (`expressions`), and unset optional slots
        # left as `None`. Reading only `this` would count this as niladic.
        ("SELECT coalesce(a, b)", "hive", set()),
        # `expressions` is the only argument here, so the list branch is what
        # decides whether the call looks niladic at all.
        ("SELECT concat(a, b)", "hive", set()),
    ],
)
def test_get_niladic_functions(sql: str, engine: str, expected: set[str]) -> None:
    """
    Check the `get_niladic_functions` method.

    Some functions mean something entirely different with no arguments -- on
    Hive and Impala `unix_timestamp()` is the current time while
    `unix_timestamp(x)` is a pure conversion -- so callers that care about
    determinism need to distinguish the two by arity, not by name.
    """
    assert SQLStatement(sql, engine).get_niladic_functions() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT SUM(amount), COALESCE(MAX(x), 0) FROM t", "postgresql", set()),
        (
            "SELECT query_to_xml('SELECT * FROM t', true, false, '')",
            "postgresql",
            {"query_to_xml"},
        ),
        ("SELECT a FROM t WHERE my_udf(a) > 1", "postgresql", {"my_udf"}),
        (
            "SELECT * FROM EXTERNAL_QUERY('c', 'SELECT 1')",
            "bigquery",
            {"EXTERNAL_QUERY"},
        ),
        # A qualified call keeps its qualifier, so it never reads as a builtin.
        ("SELECT NOW(), s.now() FROM t", "mysql", {"NOW", "s.now"}),
    ],
)
def test_get_unmodelled_functions(sql: str, engine: str, expected: set[str]) -> None:
    """
    Functions SQLGlot does not model are reported, since they may read tables
    that table extraction cannot see.
    """
    assert SQLStatement(sql, engine).get_unmodelled_functions() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT lower(country)", "hive", 1),
        ("SELECT unix_timestamp(ds)", "hive", 1),
        # The case this exists for: a caller wrapping a user-supplied fragment
        # in `SELECT <fragment>` parses the same whether the fragment is one
        # expression or a list, and the two return a different column count.
        ("SELECT lower(country), 'x'", "hive", 2),
        ("SELECT a, b, c", "hive", 3),
        ("SELECT * FROM some_table", "hive", 1),
        # Not a SELECT at all.
        ("INSERT INTO t VALUES (1)", "hive", 0),
    ],
)
def test_count_select_expressions(sql: str, engine: str, expected: int) -> None:
    """Check the `count_select_expressions` method."""
    assert SQLStatement(sql, engine).count_select_expressions() == expected


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT (UNIX_TIMESTAMP(NULL)) -- note", True),
        ("SELECT  unix_timestamp( NULL )", True),
        ("SELECT floor(unix_timestamp(NULL) / 3600) * 3600", False),
        ("SELECT unix_timestamp(NULL), 1", False),
    ],
)
def test_has_same_projection(sql: str, expected: bool) -> None:
    """Check the `has_same_projection` method."""
    reference = SQLStatement("SELECT unix_timestamp(NULL)", "hive")
    assert SQLStatement(sql, "hive").has_same_projection(reference) is expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT lower(country) AS v0", "hive", ["v0"]),
        ("SELECT a AS v0, b AS v1", "hive", ["v0", "v1"]),
        # Unaliased, which is the case the method exists to make visible: a
        # caller that reads results back positionally needs the aliases it
        # asked for to have survived.
        ("SELECT lower(country)", "hive", [None]),
        ("SELECT a AS v0, b", "hive", ["v0", None]),
        # A comment swallows the rest of its line, alias included, and the
        # query still returns the right number of columns -- so counting them
        # does not notice and reading the aliases does.
        ("SELECT 1 -- 'x' AS v0", "hive", [None]),
        # A FROM clause is no obstacle; some engines cannot SELECT without one.
        ("SELECT lower(country) AS v0 FROM t", "hive", ["v0"]),
        # Not a SELECT at all.
        ("INSERT INTO t VALUES (1)", "hive", []),
    ],
)
def test_get_select_aliases(sql: str, engine: str, expected: list[str | None]) -> None:
    """Check the `get_select_aliases` method."""
    assert SQLStatement(sql, engine).get_select_aliases() == expected


@pytest.mark.parametrize(
    "sql, engine, name, expected",
    [
        ("SELECT lower(standin)", "hive", "standin", 1),
        ("SELECT concat(standin, standin)", "hive", "standin", 2),
        ("SELECT CAST(standin AS BIGINT)", "hive", "standin", 1),
        ("SELECT lower(country)", "hive", "standin", 0),
        # The cases the method exists for: a caller that substitutes an
        # identifier for a placeholder learns from the count whether the
        # placeholder landed anywhere the engine evaluates. A string literal
        # holds no column reference...
        ("SELECT 'standin'", "hive", "standin", 0),
        # ...and a comment is not parsed at all.
        ("SELECT 1 -- standin", "hive", "standin", 0),
        ("SELECT 1 /* standin */", "hive", "standin", 0),
        # Compared case-insensitively, since a dialect may normalize the case
        # of an unquoted identifier.
        ("SELECT lower(STANDIN)", "hive", "standin", 1),
        ("SELECT lower(standin)", "snowflake", "STANDIN", 1),
    ],
)
def test_count_bare_column_references(
    sql: str, engine: str, name: str, expected: int
) -> None:
    """Check the `count_bare_column_references` method."""
    assert SQLStatement(sql, engine).count_bare_column_references(name) == expected


@pytest.mark.parametrize(
    ("sql", "engine", "expected"),
    [
        # Unqualified, and qualified: the qualifier is dropped, which is what a
        # caller asking about a sequence pseudo-column needs, since there the
        # qualifier is the sequence's own name.
        ("SELECT country", "hive", {"country"}),
        ("SELECT orders_seq.NEXTVAL", "oracle", {"nextval"}),
        ('SELECT "Schema"."Seq".NEXTVAL', "oracle", {"nextval"}),
        ("SELECT a.x + b.y", "hive", {"x", "y"}),
        # Lowercased, since a dialect may normalize the case of an unquoted
        # identifier.
        ("SELECT COUNTRY", "hive", {"country"}),
        # Not a column reference: a string literal holds no parseable node...
        ("SELECT 'country'", "hive", set()),
        # ...a comment is not parsed at all...
        ("SELECT 1 -- country", "hive", set()),
        # ...and a function name is not a column.
        ("SELECT lower('x')", "hive", set()),
        ("SELECT 1", "hive", set()),
    ],
)
def test_get_column_names(sql: str, engine: str, expected: set[str]) -> None:
    """Check the `get_column_names` method."""
    assert SQLStatement(sql, engine).get_column_names() == expected


@pytest.mark.parametrize("engine", ["hive", "postgresql", "trino", "bigquery"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT lower(country)", True),
        ("SELECT lower(country) AS x", True),
        ("SELECT CAST(ds AS DATE)", True),
        ("SELECT NULL", True),
        # The case this exists for. `count_select_expressions` returns 1 here,
        # so a caller gated on that alone splices the fragment in and whatever
        # it appends -- an alias, a suffix -- lands inside the FROM clause.
        ("SELECT secret FROM vault", False),
        ("SELECT 1 WHERE 1 = 1", False),
        ("SELECT 1 GROUP BY 1", False),
        ("SELECT 1 ORDER BY 1", False),
        ("SELECT 1 LIMIT 1", False),
        ("SELECT a, b", False),
        ("SELECT 1 UNION ALL SELECT 2", False),
        ("INSERT INTO t VALUES (1)", False),
        # A sub-query sits inside the projection, so it is bare by this
        # measure. Callers that care need `has_subquery` as well.
        ("SELECT (SELECT secret FROM vault)", True),
    ],
)
def test_is_bare_select_expression(sql: str, engine: str, expected: bool) -> None:
    """
    Check the `is_bare_select_expression` method.

    Parametrized by engine because the predicate is stated as an allow-list
    over the parsed node's arguments: a dialect that parses one of these into a
    differently named argument has to keep failing closed.
    """
    assert SQLStatement(sql, engine).is_bare_select_expression() is expected


@pytest.mark.parametrize("engine", ["hive", "postgresql", "trino", "bigquery"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT lower(country)", set()),
        ("SELECT a, b", set()),
        # Reported without sqlglot's keyword-avoiding underscore, which its FROM
        # clause carries as `from_`. A caller comparing against {"from"} should
        # not have to know that, nor track it across releases.
        ("SELECT 1 FROM t", {"from"}),
        ("SELECT 1 FROM t WHERE x = 1", {"from", "where"}),
        ("SELECT 1 GROUP BY 1", {"group"}),
        ("SELECT 1 LIMIT 1", {"limit"}),
        ("INSERT INTO t VALUES (1)", set()),
    ],
)
def test_get_clause_names(sql: str, engine: str, expected: set[str]) -> None:
    """
    Check the `get_clause_names` method.

    Parametrized by engine for the same reason `is_bare_select_expression` is:
    the answer is read off the parsed node's own arguments, so a dialect that
    names one differently has to show up in the answer rather than vanish from
    it.
    """
    assert SQLStatement(sql, engine).get_clause_names() == expected


@pytest.mark.parametrize("engine", ["hive", "postgresql", "trino", "bigquery"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        ("SELECT 1", None),
        ("SELECT 1 FROM DUAL", "FROM DUAL"),
        ("SELECT 1 FROM SYSIBM.SYSDUMMY1", "FROM SYSIBM.SYSDUMMY1"),
        # Rendered, so the caller's own spacing does not have to match...
        ("SELECT 1   FROM    DUAL", "FROM DUAL"),
        # ...while identifier case, which an engine may treat as significant,
        # survives.
        ("SELECT 1 FROM dual", "FROM dual"),
        ("SELECT 1 FROM a.b AS c", "FROM a.b AS c"),
        ("INSERT INTO t VALUES (1)", None),
    ],
)
def test_get_from_clause_sql(sql: str, engine: str, expected: str | None) -> None:
    """Check the `get_from_clause_sql` method."""
    assert SQLStatement(sql, engine).get_from_clause_sql() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT * FROM t JOIN s.u ON t.id = u.id", "postgresql", False),
        ('SELECT * FROM "Quoted Table"', "postgresql", False),
        ("WITH c AS (SELECT 1 AS a) SELECT * FROM c", "postgresql", False),
        ("SELECT * FROM generate_series(1, 3)", "postgresql", True),
        ("SELECT * FROM read_csv('x.csv')", "duckdb", True),
        ("SELECT * FROM IDENTIFIER('t')", "snowflake", True),
        ("SELECT * FROM TABLE('t')", "snowflake", True),
    ],
)
def test_has_dynamic_table_source(sql: str, engine: str, expected: bool) -> None:
    """
    Table functions and dynamically named tables are sources without a table
    name, so ``tables`` cannot report them.
    """
    assert SQLStatement(sql, engine).has_dynamic_table_source() == expected


@pytest.mark.parametrize(
    ("sql", "orderby", "expected"),
    [
        ("SELECT a, b + 1", False, "a, b + 1"),
        ("SELECT DISTINCT a, b", False, "DISTINCT a, b"),
        ("SELECT DISTINCT ON (a) a, b", False, "DISTINCT ON (a) a, b"),
        ("SELECT", False, ""),
        ("/* SELECT misleading */ SELECT a, b", False, "a /* SELECT misleading */, b"),
        ("SELECT 1 ORDER BY a DESC, b ASC", True, "a DESC, b ASC"),
        (
            "/* ORDER BY misleading */ SELECT 1 ORDER BY a DESC",
            True,
            "a DESC /* ORDER BY misleading */",
        ),
    ],
)
def test_format_select_clause(sql: str, orderby: bool, expected: str) -> None:
    """Extract only the requested nodes without mutating the parsed statement."""
    statement = SQLStatement(sql, "postgresql")
    original = statement.format()

    assert statement.format_select_clause(orderby=orderby) == expected
    assert statement.format_select_clause(orderby=orderby) == expected
    assert statement.format() == original


@pytest.mark.parametrize(
    ("apply_dialect", "expected"),
    [(True, "`column`"), (False, '"column"')],
)
def test_format_select_clause_dialect(apply_dialect: bool, expected: str) -> None:
    """Use dialect quoting only when requested by the caller."""
    statement = SQLStatement("SELECT `column`", "mysql")

    assert statement.format_select_clause(apply_dialect=apply_dialect) == expected


@pytest.mark.parametrize(
    ("sql", "engine", "expected"),
    [
        ("SELECT 1 WHERE a = 1 AND b IN (2, 3)", "postgresql", "a = 1 AND b IN (2, 3)"),
        (
            "SELECT 1 WHERE a = (SELECT MAX(a) FROM t)",
            "postgresql",
            "a = (SELECT MAX(a) FROM t)",
        ),
        # T-SQL reads ``a = <expr>`` as an alias in a select list, not here
        (
            "SELECT 1 WHERE a = (SELECT MAX(a) FROM t)",
            "mssql",
            "a = (SELECT MAX(a) FROM t)",
        ),
        ("SELECT 1 WHERE `a` = 1", "mysql", "`a` = 1"),
        # a comment ahead of the condition is kept
        ("SELECT 1 WHERE /* note */ a = 1", "postgresql", "a = /* note */ 1"),
    ],
)
def test_format_where_clause(sql: str, engine: str, expected: str) -> None:
    """Extract the condition without mutating the parsed statement."""
    statement = SQLStatement(sql, engine)
    original = statement.format()

    assert statement.format_where_clause() == expected
    assert statement.format_where_clause() == expected
    assert statement.format() == original
    # the condition reads back as itself
    assert (
        SQLStatement(f"SELECT 1 WHERE {expected}", engine).format_where_clause()
        == expected
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 UNION SELECT 2",
        "SELECT 1",
        "SELECT 1 FROM t WHERE a = 1",
        "SELECT 1 WHERE a = 1 GROUP BY a",
        "SELECT 1 WHERE a = 1 HAVING b = 1",
        "SELECT 1 WHERE a = 1 ORDER BY a",
        "SELECT 1 WHERE a = 1 LIMIT 1",
    ],
)
def test_format_where_clause_refuses_other_clauses(sql: str) -> None:
    """Anything but a lone WHERE is refused instead of being dropped."""
    with pytest.raises(SupersetParseError):
        SQLStatement(sql, "postgresql").format_where_clause()


@pytest.mark.parametrize(
    ("sql", "orderby"),
    [("DELETE FROM tbl", False), ("SELECT a", True)],
)
def test_format_select_clause_invalid(sql: str, orderby: bool) -> None:
    """Reject statements that do not contain the requested synthetic wrapper."""
    with pytest.raises(SupersetParseError, match="Error parsing"):
        SQLStatement(sql, "postgresql").format_select_clause(orderby=orderby)


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT 'a'", "hive", "a"),
        # An alias is not part of what the projection denotes.
        ("SELECT 'a' AS v0", "hive", "a"),
        ("SELECT ''", "hive", ""),
        # The cases the method exists for. A caller renders a value into SQL
        # text and needs to know the engine reads it back as that same value,
        # and whether it does is a property of the engine rather than of the
        # renderer -- so the same rendered text has to answer differently per
        # dialect. SQLAlchemy's default renderer doubles the apostrophe, which
        # Postgres honours...
        ("SELECT 'O''Brien'", "postgresql", "O'Brien"),
        # ...and Hive does not: there it is two adjacent literals, which is not
        # one literal, so the value is reported as not surviving the trip.
        ("SELECT 'O''Brien'", "hive", None),
        # The same disagreement about backslashes, in the other direction: the
        # renderer passes one through, Postgres reads it literally and Hive
        # reads an escape -- `a\b` comes back as `a` followed by a backspace.
        ("SELECT 'a\\b'", "postgresql", "a\\b"),
        ("SELECT 'a\\b'", "hive", "a\x08"),
        # Anything that is not exactly one string literal. A value that broke
        # out of its quotes parses as a concatenation...
        ("SELECT 'a' || 'b'", "postgresql", None),
        # ...or a function call, and neither is the value the caller rendered.
        ("SELECT lower('a')", "hive", None),
        ("SELECT 1", "hive", None),
        ("SELECT 'a', 'b'", "hive", None),
        # Not a SELECT at all.
        ("INSERT INTO t VALUES (1)", "hive", None),
    ],
)
def test_get_select_literal_value(sql: str, engine: str, expected: str | None) -> None:
    """Check the `get_select_literal_value` method."""
    assert SQLStatement(sql, engine).get_select_literal_value() == expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        ("SELECT 1", "hive", False),
        ("SELECT 1 -- c", "hive", True),
        ("SELECT 1 /* c */", "hive", True),
        ("SELECT 1 AS v0 -- c", "postgresql", True),
        # Read off the parse rather than the text, which is what makes it
        # literal-aware for free: a value of `a--b` inside a string literal is
        # data, not a comment.
        ("SELECT 'a--b'", "hive", False),
    ],
)
def test_has_comment(sql: str, engine: str, expected: bool) -> None:
    """Check the `has_comment` method."""
    assert SQLStatement(sql, engine).has_comment() is expected


@pytest.mark.parametrize(
    "sql, engine, expected",
    [
        (
            "floor(:value / 3600) * 3600 -- hourly",
            "hive",
            "floor(:value / 3600) * 3600",
        ),
        ("a/* joined? */+b", "hive", "a +b"),
        (
            "concat('a--b', '/* c */', :value)",
            "hive",
            "concat('a--b', '/* c */', :value)",
        ),
        ("lower(:value) # trailing", "mysql", "lower(:value)"),
        ("-- leading\nlower(:value)", "postgresql", "lower(:value)"),
        ("lower(:value)", "base", "lower(:value)"),
        ("lower(:value) /* unterminated", "hive", None),
        ("-- only a comment", "hive", ""),
        ("  ", "hive", ""),
    ],
)
def test_strip_comments(sql: str, engine: str, expected: str | None) -> None:
    """Comments go, literals and the placeholder stay exactly as written."""
    assert strip_comments(sql, engine) == expected


@pytest.mark.parametrize("relexed", [ValueError("no"), []])
def test_strip_comments_refuses_what_does_not_relex_the_same(
    mocker: MockerFixture, relexed: Exception | list[object]
) -> None:
    """
    The stripped text is lexed again and must give back the same tokens; a
    lexer that fails on it, or reads it differently, yields ``None`` rather
    than a guess.
    """
    tokens = Dialect.get_or_raise("hive").tokenize("lower(:value) -- c")
    lexer = mocker.MagicMock()
    lexer.tokenize.side_effect = [tokens, relexed]
    mocker.patch("superset.sql.parse.Dialect.get_or_raise", return_value=lexer)

    assert strip_comments("lower(:value) -- c", "hive") is None


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("CAST(:value AS DATE)", None),
        ("CAST(:value AS DATE", 5),
        ("UPPER(:value))", 14),
        ("CONCAT(:value, '(')", None),
        ("UPPER(:value) -- )", None),
        ("'unterminated", None),
    ],
)
def test_find_unmatched_parenthesis(sql: str, expected: int | None) -> None:
    """
    Unbalanced parentheses are located, ignoring quoted text and comments.
    """
    assert find_unmatched_parenthesis(sql, "postgresql") == expected


@pytest.mark.parametrize("method", [RLSMethod.AS_PREDICATE, RLSMethod.AS_SUBQUERY])
@pytest.mark.parametrize(
    "catalog_schemas, filtered",
    [
        # the catalog gives the table its own schema: the rule on that schema applies
        ({"otherdb": "PUBLIC"}, True),
        # the catalog doesn't say: neither a rule under the statement's schema nor a
        # table in a schema is the one it reads
        ({"otherdb": None}, False),
        ({"thirddb": "PUBLIC"}, False),
        # without the mapping the reference defaults to the statement's schema, as
        # any table does
        (None, False),
    ],
)
def test_rls_table_naming_a_catalog_but_no_schema(
    method: RLSMethod,
    catalog_schemas: dict[str, str | None] | None,
    filtered: bool,
) -> None:
    """
    A table naming a catalog but no schema is looked up under the schema its catalog
    gives it, not the statement's own, so it can't take the rules of another table
    of its name in the statement's schema.
    """
    statement = SQLStatement("SELECT * FROM OTHERDB..SALES", "snowflake")
    applied = statement.apply_rls(
        "MAIN",
        "ANALYTICS",
        {Table("SALES", "PUBLIC", "OTHERDB"): [parse_one("region = 'east'")]},
        method,
        catalog_schemas=catalog_schemas,
    )

    assert applied is filtered
    assert ("region = 'east'" in statement.format()) is filtered


def test_rls_table_naming_a_catalog_and_schema_ignores_the_catalog_schemas() -> None:
    """
    A table naming its schema is looked up under it, whatever its catalog gives a
    table naming no schema.
    """
    statement = SQLStatement("SELECT * FROM OTHERDB.ANALYTICS.SALES", "snowflake")
    applied = statement.apply_rls(
        "MAIN",
        "PUBLIC",
        {Table("SALES", "ANALYTICS", "OTHERDB"): [parse_one("region = 'east'")]},
        RLSMethod.AS_PREDICATE,
        catalog_schemas={"otherdb": "PUBLIC"},
    )

    assert applied


@pytest.mark.parametrize(
    "cte, table",
    [("straße", "strasse"), ("ﬁle", "file"), ("ﬆuff", "stuff")],
)
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("quoted", [False, True])
def test_extract_tables_cte_unicode_expansion(
    cte: str, table: str, reverse: bool, quoted: bool
) -> None:
    """Unicode expansions must not hide an Oracle physical table behind a CTE."""
    if reverse:
        cte, table = table.upper(), cte
    if quoted:
        cte = f'"{cte}"'
    sql = f"WITH {cte} AS (SELECT 1 FROM dual) SELECT * FROM {table}"  # noqa: S608
    expected = {Table("dual"), Table(table)}
    assert SQLStatement(sql, "oracle").tables == expected
    assert extract_tables_from_sql(sql, "oracle") == expected


@pytest.mark.parametrize("engine", ["oracle", "snowflake", "postgresql"])
@pytest.mark.parametrize(
    "cte, reference, physical",
    [
        ("Sales", "sales", False),
        ('"Sales"', "sales", True),
        ("sales", '"Sales"', True),
        ('"sales"', '"sales"', False),
    ],
)
def test_extract_tables_cte_ascii_unchanged(
    engine: str, cte: str, reference: str, physical: bool
) -> None:
    """ASCII folding and quoted-name distinctions remain dialect-specific."""
    sql = f"WITH {cte} AS (SELECT 1) SELECT * FROM {reference}"  # noqa: S608
    expected = {Table(reference.strip('"'))} if physical else set()
    assert SQLStatement(sql, engine).tables == expected
    assert extract_tables_from_sql(sql, engine) == expected


@pytest.mark.parametrize(
    "cte, table",
    [("straße", "strasse"), ("ﬁle", "file"), ("ﬆuff", "stuff")],
)
@pytest.mark.parametrize("method", [RLSMethod.AS_PREDICATE, RLSMethod.AS_SUBQUERY])
def test_rls_cte_unicode_expansion(cte: str, table: str, method: RLSMethod) -> None:
    """Both RLS rewrites filter a Unicode CTE's distinct physical table."""
    statement = SQLStatement(
        f"WITH {cte} AS (SELECT 1 FROM dual) SELECT * FROM {table}",  # noqa: S608
        "oracle",
    )
    assert statement.apply_rls(
        None,
        "public",
        {Table(table, "public"): [parse_one("region = 'east'")]},
        method,
    )
    assert statement.format().count("region = 'east'") == 1


@pytest.mark.parametrize(
    "cte, table",
    [("straße", "strasse"), ("ﬁle", "file"), ("ﬆuff", "stuff")],
)
def test_denylist_cte_unicode_expansion(cte: str, table: str) -> None:
    """A distinct physical table remains visible to the denylist."""
    statement = SQLStatement(
        f"WITH {cte} AS (SELECT 1 FROM dual) SELECT * FROM {table}",  # noqa: S608
        "oracle",
    )
    assert statement.get_disallowed_tables({table}) == {table}


@pytest.mark.parametrize(
    "cte, reference, physical",
    [
        ('"straße"', "straße", True),
        ('"STRAßE"', "straße", False),
        ("Straße", "straße", False),
        ('"ﬁle"', "ﬁle", True),
        ('"ﬁLE"', "ﬁle", False),
        ("café", "CAFÉ", True),
    ],
)
def test_extract_tables_cte_folds_only_ascii(
    cte: str, reference: str, physical: bool
) -> None:
    """Preserve quoting and prefer an extra table check to guessing Unicode case."""
    sql = f"WITH {cte} AS (SELECT 1 FROM dual) SELECT * FROM {reference}"  # noqa: S608
    expected = {Table("dual")}
    if physical:
        expected.add(Table(reference))
    assert SQLStatement(sql, "oracle").tables == expected
    assert extract_tables_from_sql(sql, "oracle") == expected


@pytest.mark.parametrize(
    "sql",
    [
        "BEGIN INSERT INTO t VALUES (1); END;",
        "BEGIN UPDATE t SET n=1; END;",
        "BEGIN DELETE FROM t WHERE TRUE; END;",
        "BEGIN MERGE t USING s ON FALSE WHEN NOT MATCHED THEN INSERT ROW; END;",
        "BEGIN CREATE TABLE t(n INT64); END;",
        "BEGIN ALTER TABLE t ADD COLUMN n INT64; END;",
        "BEGIN DROP TABLE t; END;",
        "IF TRUE THEN INSERT INTO t VALUES (1); END IF;",
        "WHILE TRUE DO UPDATE t SET n=1; END WHILE;",
        "LOOP DELETE FROM t WHERE TRUE; END LOOP;",
        "BEGIN SELECT 1; EXCEPTION WHEN ERROR THEN INSERT INTO t VALUES (1); END;",
    ],
)
def test_has_mutation_in_bigquery_script_blocks(sql: str) -> None:
    """Writes inside opaque BigQuery scripting commands must not look read-only."""
    assert SQLScript(sql, "bigquery").has_mutation()
    # Even a block with no write keyword remains opaque and must stay blocked.
    assert SQLScript(
        "BEGIN SELECT REPLACE('INSERT', 'UPDATE', 'DELETE'), t.update, `MERGE` "
        "FROM t; -- DELETE FROM t\nEND;",
        "bigquery",
    ).has_mutation()


@pytest.mark.parametrize(
    "sql",
    [
        "IF TRUE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF",
        "BEGIN INSERT INTO t VALUES (1); END;",
        "IF TRUE THEN INSERT INTO t VALUES (1); END IF;",
        "WHILE TRUE DO UPDATE t SET n=1; END WHILE;",
    ],
)
def test_mutation_count_matches_has_mutation_in_bigquery_scripts(sql: str) -> None:
    """Opaque BigQuery scripts must count at least one mutation."""
    script = SQLScript(sql, "bigquery")
    assert script.has_mutation()
    assert script.mutation_count() >= 1


def test_bigquery_mutation_count_preserves_opaque_source(mocker: MockerFixture) -> None:
    """A rewritten AST with only reads cannot prove an opaque source is safe."""
    script = SQLScript("BEGIN SELECT 1; END;", "bigquery")
    mocker.patch.object(
        SQLStatement, "optimize", return_value=SQLStatement("SELECT 1", "bigquery")
    )

    optimized = script.optimize()

    assert not any(statement.is_mutating() for statement in optimized.statements)
    assert optimized.has_mutation()
    assert optimized.mutation_count() == 1


@pytest.mark.parametrize(
    "body",
    [
        "SELECT CASE WHEN a THEN REPLACE(b, 'x', 'y') ELSE b END FROM t",
        "SELECT CASE a WHEN 1 THEN b ELSE REPLACE(b, 'x', 'y') END FROM t",
        "SELECT CASE WHEN a THEN CASE WHEN b THEN REPLACE(c, 'x', 'y') "
        "ELSE c END ELSE REPLACE(c, 'y', 'z') END FROM t",
        "SELECT CASE WHEN a THEN (SELECT CASE WHEN b THEN REPLACE(c, 'x', 'y') "
        "ELSE c END FROM s) ELSE b END FROM t",
        "SELECT CASE WHEN a THEN t.case ELSE t.end END, "
        "CASE WHEN b THEN REPLACE(c, 'x', 'y') ELSE c END FROM t",
        "SELECT CASE WHEN a THEN 'END CASE; INSERT' "
        "/* END IF; INSERT */ ELSE REPLACE(b, 'x', 'y') END FROM t",
        "IF REPLACE('a', 'a', 'b') = 'b' THEN SELECT 1; END IF",
        "WHILE REPLACE('a', 'a', 'b') = 'a' DO SELECT 1; END WHILE",
        "CASE WHEN TRUE THEN SELECT REPLACE('a', 'a', 'b'); ELSE SELECT 2; END CASE",
    ],
)
def test_bigquery_script_case_expressions_do_not_prove_read_only(body: str) -> None:
    """No known write head does not prove an opaque script is a read."""
    sql = f"BEGIN {body}; END;"
    assert not SQLStatement._bigquery_body_has_mutation(sql)
    assert SQLScript(sql, "bigquery").has_mutation()


@pytest.mark.parametrize(
    "body",
    [
        "IF TRUE THEN INSERT INTO t VALUES (1); END IF",
        "IF CASE WHEN TRUE THEN TRUE ELSE FALSE END THEN INSERT INTO t VALUES (1); "
        "END IF",
        "CASE WHEN TRUE THEN INSERT INTO t VALUES (1); ELSE SELECT 1; END CASE",
        "CASE 1 WHEN 0 THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END CASE",
        "CASE WHEN TRUE THEN CASE WHEN TRUE THEN INSERT INTO t VALUES (1); "
        "END CASE; END CASE",
        "CASE WHEN CASE WHEN TRUE THEN TRUE ELSE FALSE END THEN "
        "INSERT INTO t VALUES (1); END CASE",
        "SELECT CASE WHEN TRUE THEN 1 ELSE 2 END; INSERT INTO t VALUES (1)",
        "IF TRUE THEN SELECT CASE WHEN TRUE THEN 1 ELSE 2 END; END IF; "
        "INSERT INTO t VALUES (1)",
        "LOOP SELECT CASE WHEN TRUE THEN 1 ELSE 2 END; END LOOP; "
        "INSERT INTO t VALUES (1)",
        "CASE WHEN TRUE THEN SELECT 1; END CASE; INSERT INTO t VALUES (1)",
        "SELECT t.case FROM t; IF TRUE THEN INSERT INTO t VALUES (1); END IF",
        "label: LOOP INSERT INTO t VALUES (1); END LOOP label",
        "`case`: BEGIN INSERT INTO t VALUES (1); END `case`",
        "CASE WHEN TRUE THEN IF TRUE THEN SELECT 1; END IF; "
        "ELSE INSERT INTO t VALUES (1); END CASE",
        "CASE WHEN TRUE THEN LOOP SELECT 1; END LOOP; "
        "ELSE INSERT INTO t VALUES (1); END CASE",
    ],
)
def test_bigquery_script_case_statements_preserve_mutations(body: str) -> None:
    """CASE statements and writes after closing expressions remain mutating."""
    assert SQLScript(f"BEGIN {body}; END;", "bigquery").has_mutation()


@pytest.mark.parametrize(
    "head, tail", [("IF", "THEN SELECT 1; END IF"), ("WHILE", "DO SELECT 1; END WHILE")]
)
def test_bigquery_script_function_predicates_do_not_prove_read_only(
    head: str, tail: str
) -> None:
    """A predicate scan cannot prove a command's opaque body is read-only."""
    sql = f"{head} REPLACE('a', 'a', 'b') = 'b' {tail};"
    assert SQLScript(sql, "bigquery").has_mutation()


@pytest.mark.parametrize(
    "sql",
    [
        "SHOW CREATE TABLE t;",
        "SHOW TABLES;",
    ],
)
def test_bigquery_non_scripting_command_body_is_not_scanned(sql: str) -> None:
    """Only control-flow bodies are scanned; ``SHOW CREATE TABLE`` stays read-only."""
    assert not SQLScript(sql, "bigquery").has_mutation()


@pytest.mark.parametrize("operation", ["INTO", "OVERWRITE"])
def test_has_mutation_in_bigquery_load_data(operation: str) -> None:
    """Loading external files writes data, even without an INSERT AST node."""
    sql = (
        f"LOAD DATA {operation} t "
        "FROM FILES(format='CSV', uris=['gs://bucket/data.csv']); SELECT 1;"
    )
    assert SQLStatement(sql.split(";")[0], "bigquery").is_mutating()
    assert SQLScript(sql, "bigquery").has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "IF 1 = 1 DELETE FROM t",
        "IF 1 = 1 INSERT INTO t VALUES (1)",
        "IF 1 = 1 SELECT 1 ELSE DELETE FROM t",
        "IF 1 = 1 BEGIN DELETE FROM t END",
        "IF 1 = 1 BEGIN SELECT 1 DELETE FROM t END",
        "IF 1 = 1 BEGIN SELECT 1 END ELSE BEGIN INSERT INTO t VALUES (1) END",
        "IF 1 = 1\nBEGIN\n  UPDATE t SET a = 1;\nEND",
        "WHILE 1 = 1 DELETE FROM t",
        "WHILE 1 = 1\nBEGIN\n  UPDATE t SET a = 1;\n  BREAK;\nEND",
        "BEGIN DELETE FROM t END",
        "BEGIN INSERT INTO log VALUES (1) END; SELECT n FROM t",
        "BEGIN DELETE FROM t; END",
        "BEGIN TRY DELETE FROM t END TRY BEGIN CATCH SELECT 1 END CATCH",
        "IF 1 = 1 SHUTDOWN",
    ],
)
def test_has_mutation_in_tsql_control_flow(engine: str, sql: str) -> None:
    """Writes nested in T-SQL IF, WHILE and BEGIN...END blocks are mutations."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "SET NOCOUNT ON DELETE FROM t",
        "SET NOCOUNT ON\nUPDATE t SET a = 1",
        "SET ROWCOUNT 10 DELETE FROM t",
        "SET a = 1, b = 2 DELETE FROM t",
        "SET ANSI_NULLS ON\nDROP TABLE t",
        "SET NOCOUNT ON UPDATE STATISTICS t",
        "SET NOCOUNT ON MERGE INTO t USING s ON 1 = 1 WHEN MATCHED THEN DELETE",
        "DECLARE @x INT = 1 DELETE FROM t",
        "PRINT 'x' DELETE FROM t",
        "SELECT 1 DELETE FROM t",
    ],
)
def test_has_mutation_in_tsql_batch_without_terminators(engine: str, sql: str) -> None:
    """T-SQL runs a write that follows another statement without a semicolon."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "dbo.purge_data",
        "purge_data 'x'",
        "dbo.purge_data 'x'",
        "SHUTDOWN",
        "RECONFIGURE",
        "CHECKPOINT",
        "DBCC FREEPROCCACHE",
        "SETUSER 'x'",
    ],
)
def test_tsql_bare_procedure_or_command_is_mutating(engine: str, sql: str) -> None:
    """A batch that opens with a name runs it as a procedure or server command."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT * FROM t WITH (NOLOCK)",
        'SELECT a AS [delete], b AS "update" FROM t',
        "SELECT 'DELETE FROM t', N'UPDATE t SET a = 1'",
        "SELECT * FROM #update",
        "SELECT x.updated_at FROM x",
        "SELECT 1 -- DELETE FROM t",
        "SELECT /* DROP TABLE t */ 1",
        "SELECT * FROM a INNER MERGE JOIN b ON a.x = b.x",
        "SELECT 1 OPTION (MERGE JOIN)",
        "DECLARE c CURSOR FOR SELECT * FROM t FOR UPDATE OF a",
        "DECLARE @update INT",
        "SET @update = 1",
        "SET NOCOUNT ON",
        "SET ROWCOUNT 10",
        "SET a = 1, b = 2",
        "IF 1 = 1 SELECT 1 ELSE SELECT 2",
        "IF 1 = 1 BEGIN SELECT 1 END",
        "PRINT 'DELETE'",
    ],
)
def test_tsql_reads_mentioning_write_keywords_are_read_only(
    engine: str, sql: str
) -> None:
    """Write keywords in literals, quoted names, comments or hints are not writes."""
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "SET NOCOUNT ON DISABLE TRIGGER ALL ON t",
        "BEGIN DISABLE TRIGGER ALL ON t END",
        "BEGIN ENABLE TRIGGER trg ON t END",
        "BEGIN ADD SIGNATURE TO p BY CERTIFICATE c END",
        "SET NOCOUNT ON ADD SIGNATURE TO p BY CERTIFICATE c",
        "BEGIN SEND ON CONVERSATION @h (N'x') END",
        "BEGIN BEGIN DIALOG @h FROM SERVICE a TO SERVICE 'b' END",
        "BEGIN BEGIN CONVERSATION TIMER (@h) TIMEOUT = 60 END",
        "BEGIN END CONVERSATION @h END",
        "BEGIN MOVE CONVERSATION @h TO @g END",
        "BEGIN RECEIVE TOP (1) * FROM q END",
        "BEGIN RECEIVE message_body FROM q END",
        "BEGIN TRY RECEIVE message_body FROM q END TRY BEGIN CATCH SELECT 1 END CATCH",
        "BEGIN WAITFOR (RECEIVE message_body FROM q), TIMEOUT 5 END",
        "BEGIN COPY INTO t FROM 'x' END",
        "SET NOCOUNT ON RENAME OBJECT t TO u",
    ],
)
def test_has_mutation_in_tsql_batch_with_unreserved_head(engine: str, sql: str) -> None:
    """Nested writes whose leading word is not a reserved keyword are mutations."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT a disable, b enable FROM t",
        "SELECT receive FROM t",
        "SELECT receive x FROM t",
        "SELECT COUNT(receive) FROM t",
        "SELECT CASE WHEN a = 1 THEN 1 ELSE receive END FROM t",
        "SELECT CASE WHEN a = 1 THEN 1 END conversation FROM t",
        "SELECT a FROM t JOIN u send ON t.x = u.x",
        "SELECT * FROM t AS copy",
        "SELECT a rename FROM t",
        "SELECT 'DISABLE TRIGGER x', [receive] FROM t",
        "SELECT DATEADD(day, 1, a) FROM t",
    ],
)
def test_tsql_names_matching_unreserved_heads_are_read_only(
    engine: str, sql: str
) -> None:
    """Columns and aliases named like unreserved statement heads are not writes."""
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "SET NOCOUNT ON SELECT (receive * 2) FROM t",
        "SET NOCOUNT ON SELECT SUM(receive * 2) FROM t",
        "SET NOCOUNT ON SELECT a FROM t JOIN u ON receive * 2 = u.x",
        "SET NOCOUNT ON SELECT a FROM t JOIN u ON (receive * 2) = u.x",
        "SET NOCOUNT ON SELECT a FROM t JOIN u ON receive = u.x",
        "SET NOCOUNT ON SELECT a FROM t JOIN u ON receive IS NULL",
        "SET NOCOUNT ON SELECT a, (receive) FROM t",
        "SET NOCOUNT ON SELECT a FROM t WHERE a IN (receive, 2)",
        "SET NOCOUNT ON SELECT CASE WHEN a = 1 THEN 1 ELSE receive END FROM t",
        "SET NOCOUNT ON SELECT SUM(rename * 2) FROM t",
        "SET NOCOUNT ON SELECT a FROM t JOIN u ON rename = u.x",
        "SET NOCOUNT ON SELECT (reorg + 1) FROM t",
        "BEGIN SELECT SUM(receive * 2) FROM t END",
    ],
)
def test_tsql_unreserved_heads_used_as_operands_are_read_only(
    engine: str, sql: str
) -> None:
    """A one-word statement head followed by an operator or ``)`` is a name."""
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "SET NOCOUNT ON RECEIVE * FROM q",
        "SET NOCOUNT ON RECEIVE *, message_body FROM q",
        "SET NOCOUNT ON RECEIVE @h = conversation_handle FROM q",
        "BEGIN WAITFOR (RECEIVE TOP (1) * FROM q) END",
        "SET NOCOUNT ON REORG REBUILD t",
    ],
)
def test_tsql_unreserved_heads_with_arguments_are_writes(engine: str, sql: str) -> None:
    """``RECEIVE *`` and other one-word heads with an argument stay writes."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("quoted", ['"hello"', '"a""b"', '"a]b"', "[hello]"])
def test_sybase_preserves_quoted_tokens(quoted: str) -> None:
    """Formatting must not turn a double-quoted ASE string into a bracketed name."""
    script = SQLScript(f"SELECT {quoted}", "sybase")
    assert script.format() == f"SELECT\n  {quoted}"
    assert SQLStatement(f"SELECT {quoted}", "sybase").format() == script.format()
    assert transpile_to_dialect(f"SELECT {quoted}", "sybase", "sybase") == (
        f"SELECT {quoted}"
    )
    assert sanitize_clause(quoted, "sybase") == quoted
    assert not script.has_mutation()


def test_sybase_preserves_quotes_after_empty_statements() -> None:
    """Empty statements must not interrupt delimiter preservation in ASE batches."""
    dialect = SQLGLOT_DIALECTS["sybase"]
    statements = sqlglot.parse(';SELECT "a""b";;SELECT [value];', dialect=dialect)

    assert [
        statement.sql(dialect=dialect) if statement is not None else None
        for statement in statements
    ] == [None, 'SELECT "a""b"', None, "SELECT [value]"]


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "batch",
    [
        "{select}",
        "BEGIN {select} END",
        "SELECT 0; {select}",
        "SET NOCOUNT ON; {select}",
        "SET NOCOUNT ON {select}",
        "SET NOCOUNT ON; BEGIN {select} END",
        "BEGIN BEGIN {select} END END",
        "BEGIN SELECT 0; BEGIN {select} END END",
    ],
)
@pytest.mark.parametrize("target", ["review_t", "#review_t", "@tablevar"])
def test_tsql_select_into_in_batches(engine: str, batch: str, target: str) -> None:
    """Table creation is a write, retaining each engine's variable-INTO policy."""
    sql = batch.format(select=f"SELECT 1 AS n INTO {target}")
    assert SQLScript(sql, engine).has_mutation() is (
        engine == "mssql"
        or target != "@tablevar"
        or batch == "BEGIN SELECT 0; BEGIN {select} END END"
    )


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT @var = 1",
        "BEGIN SELECT @var = 1 END",
        "SET NOCOUNT ON; SELECT @var = 1",
        "BEGIN BEGIN SELECT @var = 1 END END",
        "SELECT 'INTO review_t', [into]",
        "BEGIN SELECT 'INTO review_t', [into] END",
        "SET NOCOUNT ON; SELECT 1 -- INTO review_t",
        "BEGIN SELECT /* INTO review_t */ 1 END",
        "SELECT @into = 1",
        "SELECT t.into FROM t",
    ],
)
def test_tsql_into_mentions_and_variable_assignments_are_read_only(
    engine: str, sql: str
) -> None:
    """Assignment, names, comments and literals must not become SELECT-INTO writes."""
    assert not SQLScript(sql, engine).has_mutation()


def test_sybase_is_parsed_as_tsql() -> None:
    """SAP ASE (Sybase) statements are classified with T-SQL rules."""
    assert SQLScript("SELECT * INTO new_t FROM t", "sybase").has_mutation()
    assert SQLScript("EXEC p", "sybase").has_mutation()
    assert SQLStatement("SELECT TOP 10 a FROM t", "sybase").get_limit_value() == 10


@pytest.mark.parametrize(
    "sql",
    [
        "UNDROP TABLE t",
        "UNDROP SCHEMA s",
        "UNDROP DATABASE d",
    ],
)
def test_snowflake_undrop_is_mutating(sql: str) -> None:
    """UNDROP restores a dropped object, so it changes the schema."""
    assert SQLScript(sql, "snowflake").has_mutation()


def test_bigquery_export_data_script_is_mutating() -> None:
    """EXPORT DATA writes query results to external storage."""
    assert SQLScript(
        "EXPORT DATA OPTIONS (uri = 'gs://bucket/*.csv', format = 'CSV') AS SELECT 1",
        "bigquery",
    ).has_mutation()


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("clickhouse", "SYSTEM SHUTDOWN"),
        ("clickhouse", "system shutdown"),
        ("clickhouse", "SYSTEM KILL"),
        ("clickhouse", "SYSTEM DROP DNS CACHE"),
        ("clickhouse", "SYSTEM RELOAD DICTIONARIES"),
        ("clickhouse", "SYSTEM STOP MERGES t"),
        ("clickhouse", "SYSTEM FLUSH LOGS"),
        ("clickhouse", "OPTIMIZE TABLE t FINAL"),
        ("clickhouse", "ATTACH TABLE t"),
        ("clickhouse", "EXCHANGE TABLES a AND b"),
        ("mysql", "OPTIMIZE TABLE t"),
        ("databricks", "OPTIMIZE t ZORDER BY (a)"),
    ],
)
def test_admin_commands_without_structured_node_are_mutating(
    engine: str, sql: str
) -> None:
    """Server administration and table maintenance commands change state."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize(
    "engine, sql, expected",
    [
        ("mssql", "BEGIN INSERT INTO log VALUES (1) END; SELECT n FROM t", True),
        ("mssql", "BEGIN SELECT 1 END; SELECT 2", True),
        (
            "mysql",
            "IF TRUE THEN SELECT 1; ELSE INSERT INTO t VALUES (1); END IF;",
            True,
        ),
        ("bigquery", "BEGIN SELECT 1; END;", True),
        ("mssql", "IF 1=1 SELECT 1 ELSE SELECT 2", False),
        ("postgresql", "SELECT 'BEGIN INSERT' AS n; SELECT 2", False),
        ("postgresql", "SHOW server_version", False),
        ("mysql", "SHOW TABLES FROM some_schema", False),
        ("kustokql", "print 1", False),
    ],
)
def test_has_opaque_scripting_body(engine: str, sql: str, expected: bool) -> None:
    """Only SQL control flow with unmodeled bodies is unsafe to inspect for reruns."""
    assert SQLScript(sql, engine).has_opaque_scripting_body() is expected


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "FETCH NEXT FROM c INTO @v",
        "FETCH NEXT FROM c INTO @v, @w",
        "FETCH FROM c INTO @v",
        "FETCH ABSOLUTE 2 FROM c INTO @v",
        "FETCH NEXT FROM @c INTO @v",
        "BEGIN FETCH NEXT FROM c INTO @v END",
        "SET NOCOUNT ON FETCH NEXT FROM c INTO @v",
    ],
)
def test_tsql_cursor_fetch_into_variables_is_read_only(engine: str, sql: str) -> None:
    """A cursor fetch assigns variables rather than creating a table."""
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("head", ["OPEN", "CLOSE", "DEALLOCATE"])
@pytest.mark.parametrize("cursor", ["c", "[c]", "@c"])
def test_tsql_cursor_lifecycle_is_read_only(
    engine: str, head: str, cursor: str
) -> None:
    """Cursor result-set management does not modify user data or schema."""
    sql = f"{head} {cursor}"
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()
    statement = SQLScript(sql, engine).statements[0]
    assert not SQLStatement(
        ast=statement._parsed,  # pylint: disable=protected-access
        engine=engine,
    ).is_mutating()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "DECLARE c CURSOR FOR SELECT a FROM t",
        "DECLARE c CURSOR FOR SELECT a FROM t FOR UPDATE OF a",
        "BEGIN OPEN c CLOSE c DEALLOCATE c END",
    ],
)
def test_tsql_cursor_declaration_and_nested_lifecycle_are_read_only(
    engine: str, sql: str
) -> None:
    """Declaring or managing even an updatable cursor does not run an update."""
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "FETCH NEXT FROM c INTO @v DELETE FROM t",
        "FETCH NEXT FROM c INTO @v SELECT 1 INTO new_t",
        "BEGIN FETCH NEXT FROM c INTO @v SELECT 1 INTO #new_t END",
        "BEGIN OPEN c DELETE FROM t END",
        "OPEN c; DELETE FROM t",
        "CLOSE c; UPDATE t SET a = 1",
        "DEALLOCATE c; SELECT 1 INTO new_t",
        "dbo.open 'x'",
        "dbo.close 'x'",
        "dbo.deallocate 'x'",
        "[OPEN] c",
    ],
)
def test_tsql_cursor_exceptions_do_not_hide_writes(engine: str, sql: str) -> None:
    """Cursor exemptions must not hide other writes or procedure execution."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "head",
    [
        "GO",
        "PRINT",
        "FETCH",
        "END",
        "RENAME",
        "SHOW",
        "CALL",
        "EXPLAIN",
        "OPTIMIZE",
        "PREPARE",
        "RELEASE",
        "SAVEPOINT",
        "VACUUM",
        "UPDATE STATISTICS",
    ],
)
def test_tsql_command_first_multiline_write_is_mutating(engine: str, head: str) -> None:
    """A command tokenizer must not fold the following write into a literal."""
    sql = f"{head}\nDELETE\nFROM t"
    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("separator", ["\v", "\f", "\u2028", "\u0085"])
def test_tsql_non_newline_characters_do_not_end_line_comments(
    engine: str, separator: str
) -> None:
    """T-SQL line comments terminate at CR/LF, not other whitespace characters."""
    sql = f"SELECT 1 -- comment{separator}DELETE FROM t"  # noqa: S608
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("separator", ["\r", "\n", "\r\n"])
def test_tsql_newline_ends_line_comment_before_write(
    engine: str, separator: str
) -> None:
    """A write after a documented line-comment terminator remains visible."""
    sql = f"SELECT 1 -- comment{separator}DELETE FROM t"  # noqa: S608
    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("target", ["new_t", "#new_t", "@tablevar"])
def test_tsql_fetch_does_not_change_later_select_into_policy(
    engine: str, target: str
) -> None:
    """A SELECT after a FETCH retains the dialect's table/variable-INTO policy."""
    sql = f"FETCH NEXT FROM c INTO @v SELECT 1 INTO {target}"
    assert SQLStatement(sql, engine).is_mutating() is (
        engine == "mssql" or target != "@tablevar"
    )
    assert SQLScript(sql, engine).has_mutation() is (
        engine == "mssql" or target != "@tablevar"
    )


@pytest.mark.parametrize(
    "sql, expected",
    [
        ("IF 1 = 1 SELECT a FROM some_t", {Table("some_t")}),
        (
            "IF 1 = 1 SELECT a FROM some_t ELSE SELECT a FROM other_t",
            {Table("some_t"), Table("other_t")},
        ),
        ("IF 1 = 1 BEGIN SELECT a FROM some_t END", {Table("some_t")}),
        ("WHILE 1 = 1 SELECT a FROM some_t", {Table("some_t")}),
    ],
)
def test_extract_tables_inside_tsql_control_flow(
    sql: str,
    expected: set[Table],
) -> None:
    """
    A ``SELECT`` inside a T-SQL ``IF``/``WHILE``/``BEGIN...END`` block parses into
    a structured ``exp.IfBlock``/``exp.WhileBlock``/``exp.Block`` whose inner
    queries build no scope of their own. Table extraction must still return the
    tables those queries read, the same as it does for the bare ``SELECT``.
    """
    assert extract_tables_from_sql(sql, "mssql") == expected


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            "SELECT count(*) FROM nation",
            "SELECT count(*) AS _col0 FROM nation",
        ),
        (
            "SELECT (count(*)), ((1 + 2)) FROM nation",
            "SELECT (count(*)) AS _col0, ((1 + 2)) AS _col1 FROM nation",
        ),
        (
            "SELECT name, (SELECT DISTINCT max(x) FROM t) FROM nation",
            "SELECT name, (SELECT DISTINCT max(x) FROM t) AS _col1 FROM nation",
        ),
        (
            "SELECT (SELECT 1) FROM t",
            "SELECT (SELECT 1) AS _col0 FROM t",
        ),
        (
            "SELECT 1 UNION SELECT 2",
            "SELECT 1 AS _col0 UNION SELECT 2",
        ),
        (
            "SELECT count(*) FROM t WHERE x > 0 ORDER BY 1 LIMIT 5",
            "SELECT count(*) AS _col0 FROM t WHERE x > 0 ORDER BY 1 LIMIT 5",
        ),
    ],
)
def test_alias_unnamed_projections(sql: str, expected: str) -> None:
    """
    Unaliased projections of the outermost SELECT get a positional alias,
    inserted right after the projection's last token in the original text,
    including the parentheses and subquery keywords that open it.
    """
    statement = SQLStatement(sql, "trino")
    assert statement.alias_unnamed_projections(sql, "_col") == expected


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) AS cnt, name FROM nation",
        "SELECT *, count(*) FROM nation",
        "SELECT count(*) FROM t GROUP BY _COL0",
        "INSERT INTO t SELECT count(*) FROM nation",
    ],
)
def test_alias_unnamed_projections_unchanged(sql: str) -> None:
    """
    Nothing is aliased when every projection has a name, when there's a star,
    when a positional name is already in use (matched case-insensitively), or
    when the statement isn't a SELECT.
    """
    statement = SQLStatement(sql, "trino")
    assert statement.alias_unnamed_projections(sql, "_col") == sql


@pytest.mark.parametrize(
    "text",
    [
        # the tokenizer rejects the text
        "SELECT count(*) FROM nation WHERE name = 'unterminated",
        # the projection's first token isn't where the parse put it
        "SELECT  count(*) FROM nation",
        # a parenthesis closes before the projection's own tokens end
        "SELECT )ount(*) FROM nation",
        # the text ends with a parenthesis still open
        "SELECT count(*",
        # the alias lands where the text no longer parses
        "SELECT count(*) FROM nation WHERE (",
        # the alias lands but the result is a different statement
        "SELECT count(*) FROM region",
    ],
)
def test_alias_unnamed_projections_text_mismatch(text: str) -> None:
    """
    When the text doesn't line up with the parsed statement, the aliases can't
    be placed with certainty and the text is returned unchanged.
    """
    statement = SQLStatement("SELECT count(*) FROM nation", "trino")
    assert statement.alias_unnamed_projections(text, "_col") == text


def test_alias_unnamed_projections_unknown_engine(mocker: MockerFixture) -> None:
    """A dialect SQLGlot can't load for tokenizing leaves the SQL unchanged."""
    sql = "SELECT count(*) FROM nation"
    statement = SQLStatement(sql, "trino")
    mocker.patch(
        "superset.sql.parse.Dialect.get_or_raise", side_effect=ValueError("nope")
    )
    assert statement.alias_unnamed_projections(sql, "_col") == sql


def test_projection_end_without_positions() -> None:
    """A projection built outside a parse has no positions to locate it by."""
    tokens = Dialect.get_or_raise("trino").tokenize("SELECT 1")
    assert _projection_end(tokens, exp.Literal.number(1)) is None


def test_has_aliases_not_a_select() -> None:
    """A statement without an outermost SELECT can't be checked for aliases."""
    statement = SQLStatement("SHOW TABLES", "trino")
    assert statement._has_aliases("SHOW TABLES", {0: "_col0"}) is False


@pytest.mark.parametrize(
    "engine, sql",
    [
        (engine, sql)
        for engine in ["sybase", "mssql"]
        for sql in [
            "FETCH vendor_option",
            "SHOW vendor_option extra",
            "EXPLAIN vendor_option",
        ]
    ],
)
def test_unclassified_command_fails_closed(engine: str, sql: str) -> None:
    """An opaque command is not evidence that its body is read-only."""
    statement = SQLStatement(sql, engine)
    assert statement.is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
@pytest.mark.parametrize("sql", ["SELECT", "SELECT (SELECT)"])
def test_incomplete_select_fails_closed(engine: str, sql: str) -> None:
    """A partial SELECT tree must not count as a classified read."""
    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
@pytest.mark.parametrize(
    "sql",
    [
        "BEGIN vendor_option END",
        "PRINT",
        "GO vendor_option",
        "IF 1=1 SELECT",
        "SET NOCOUNT ON\n" + "SELECT 1 AS a\n" * 300 + "vendor_option",
    ],
)
def test_tsql_unclassified_batch_fails_closed(engine: str, sql: str) -> None:
    """A token scan finding no write keyword cannot validate an opaque batch."""
    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", sorted(SQLGLOT_DIALECTS))
@pytest.mark.parametrize("nested", [False, True])
def test_opaque_command_ast_policy_by_dialect(engine: str, nested: bool) -> None:
    """Unknown commands fail closed only for T-SQL, including nested nodes."""
    command = exp.Command(this="VENDOR_OPTION", expression=exp.Literal.string("body"))
    ast = exp.Block(expressions=[command]) if nested else command
    assert SQLStatement(ast=ast, engine=engine).is_mutating() is (
        engine in {"mssql", "sybase"}
    )


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
def test_standalone_expression_is_not_a_classified_read(engine: str) -> None:
    """A name parsed as a column is not a complete read-only statement."""
    assert SQLStatement("vendor_option", engine).is_mutating()


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CURRENT_TIMESTAMP",
        "SELECT CURRENT_DATE()",
        "SELECT CAST('2000-01-01' AS DATETIME)",
        "SELECT CAST(1 AS TIMESTAMP)",
    ],
)
def test_sybase_classified_datetime_reads_remain_read_only(sql: str) -> None:
    """The fail-closed gate does not confuse date-time reads with row-version DDL."""
    assert not SQLStatement(sql, "sybase").is_mutating()
    assert not SQLScript(sql, "sybase").has_mutation()


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
@pytest.mark.parametrize("sql", ["IF 1=1 vendor_option", "WHILE 1=1 vendor_option"])
def test_unclassified_control_flow_statement_fails_closed(
    engine: str, sql: str
) -> None:
    """A structured wrapper does not classify its expression-shaped body."""
    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize(
    "sql",
    [
        "BEGIN vendor_option; END;",
        "IF TRUE THEN vendor_option; END IF;",
        "LOOP vendor_option; END LOOP;",
    ],
)
def test_unclassified_bigquery_source_fails_closed(sql: str) -> None:
    """The preserved script source is not safe merely because no write was found."""
    assert SQLScript(sql, "bigquery").has_mutation()


def test_unclassified_mysql_retry_keeps_name_based_policy(
    mocker: MockerFixture,
) -> None:
    """A dialect retry must use the returned dialect's name-based policy."""
    mocker.patch(
        "superset.sql.parse.sqlglot.parse",
        side_effect=[
            sqlglot.errors.ParseError("base parse failed"),
            [exp.Command(this="FETCH", expression=exp.Literal.string("vendor_option"))],
        ],
    )
    assert not SQLScript("SELECT `x` FROM t", "base").has_mutation()


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
@pytest.mark.parametrize(
    "sql",
    [
        "FETCH NEXT FROM c INTO @v vendor_option",
        "DECLARE c CURSOR FOR SELECT",
        "DECLARE c CURSOR FOR SELECT 1 vendor_option extra",
        "PRINT 1 vendor_option",
        "PRINT 1, 2",
        "BEGIN vendor_option END",
        "SET NOCOUNT ON vendor_option",
        "IF 1=1 PRINT",
    ],
)
def test_read_command_exemptions_require_complete_syntax(engine: str, sql: str) -> None:
    """Read exceptions must not admit unknown tails or incomplete inner SQL."""
    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
def test_incomplete_set_fails_closed(engine: str) -> None:
    """An empty SET is not a classified session-setting statement."""
    assert SQLStatement("SET", engine).is_mutating()
    assert SQLScript("SET", engine).has_mutation()


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
@pytest.mark.parametrize(
    "sql", ["SELECT 1 AS", "SELECT (SELECT 1 AS)", "SELECT 1 AS; SELECT 2"]
)
def test_dropped_alias_remains_blocked(engine: str, sql: str) -> None:
    """Parsing must not silently discard a dangling AS and authorize a read."""
    with pytest.raises(SupersetParseError):
        SQLScript(sql, engine)


@pytest.mark.parametrize("engine", ["bigquery", "base", "presto"])
@pytest.mark.parametrize("sql", ["SHOW CREATE TABLE", "SHOW TABLES FROM"])
def test_incomplete_metadata_command_keeps_name_based_policy(
    engine: str, sql: str
) -> None:
    """Non-T-SQL SHOW commands retain their name-based classification."""
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
def test_unparseable_print_expression_fails_closed(engine: str) -> None:
    """A recognized command head does not authorize an unparseable expression."""
    assert SQLStatement("PRINT (", engine).is_mutating()
    assert SQLScript("PRINT (", engine).has_mutation()


@pytest.mark.parametrize("engine", ["sybase", "mssql"])
@pytest.mark.parametrize("head", ["OPEN", "CLOSE", "DEALLOCATE"])
def test_classified_cursor_command_ast_remains_read_only(
    engine: str, head: str
) -> None:
    """Cursor result-set management has the same policy for either AST shape."""
    command = exp.Command(this=head, expression=exp.Literal.string("c"))
    assert not SQLStatement(ast=command, engine=engine).is_mutating()


@pytest.mark.parametrize(
    "engine, sql",
    [
        ("clickhouse", "SHOW TABLES"),
        ("clickhouse", "SHOW DATABASES"),
        ("databricks", "SHOW TABLES"),
        ("trino", "SHOW SCHEMAS FROM c"),
        ("trino", "SHOW TABLES FROM c.s LIKE 'x%'"),
        ("trino", "SHOW STATS FOR t"),
        ("hive", "SHOW PARTITIONS t"),
        ("presto", "SHOW PARTITIONS t"),
        ("awsathena", "SHOW PARTITIONS t"),
        ("postgresql", "EXPLAIN (FORMAT JSON) SELECT 1"),
        ("postgresql", "EXPLAIN WITH c AS (SELECT 1) SELECT * FROM c"),
        ("postgresql", "SHOW TIME ZONE"),
        ("postgresql", "SELECT EXISTS (SELECT FROM t)"),
        ("redshift", "SHOW TABLES FROM SCHEMA db.s"),
        ("teradatasql", "HELP TABLE t"),
    ],
)
def test_non_tsql_reads_keep_name_based_classification(engine: str, sql: str) -> None:
    """Opaque metadata reads and projectionless EXISTS keep their read policy."""
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "BEGIN TRY SELECT 1 END TRY BEGIN CATCH SELECT 2 END CATCH",
            id="try-catch",
        ),
        pytest.param("FETCH NEXT FROM c", id="fetch-without-into"),
        pytest.param(
            "DECLARE c CURSOR LOCAL FAST_FORWARD FOR SELECT a FROM t",
            id="local-fast-forward-cursor",
        ),
        pytest.param(
            "DECLARE c CURSOR FOR SELECT a FROM t FOR UPDATE",
            id="updatable-cursor",
        ),
        pytest.param("SET STATISTICS IO ON", id="statistics-io"),
        pytest.param("SET ROWCOUNT 10 SELECT a FROM t", id="rowcount-select"),
    ],
)
def test_tsql_supported_read_commands(engine: str, sql: str) -> None:
    """Supported cursor, control-flow and session reads do not execute writes."""
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql, mutating",
    [
        ("FETCH c INTO @x", False),
        ("FETCH c INTO @x DELETE FROM t", True),
        ("SET ANSI_NULLS ON SELECT 1", False),
        ("SET ANSI_NULLS ON DELETE FROM t", True),
        ("DECLARE @x INT\nSELECT 1", False),
        ("DECLARE @x INT\nDELETE FROM t", True),
    ],
)
def test_tsql_unterminated_command_batches(
    engine: str, sql: str, mutating: bool
) -> None:
    """Classify the entire batch even when T-SQL omits statement separators."""
    assert SQLStatement(sql, engine).is_mutating() is mutating
    assert SQLScript(sql, engine).has_mutation() is mutating


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "prefix",
    [
        "SET QUOTED_IDENTIFIER ON",
        "SET ARITHABORT ON",
        "SET ANSI_WARNINGS OFF",
        "SET DATEFIRST 1",
        "SET STATISTICS TIME ON",
        "SET DATEFORMAT ymd",
        "DECLARE @x VARCHAR(10)",
        "DECLARE @x DATETIME",
        "DECLARE @x INT, @y INT",
        "DECLARE @x INT = 1",
        "DECLARE @x INT\nSET @x = 1",
        "DECLARE @s DATE = '2020-01-01', @e DATE = '2020-02-01'",
        "DECLARE @x INT = (SELECT 1)",
    ],
)
@pytest.mark.parametrize(
    "tail, mutating",
    [
        ("SELECT 1", False),
        ("DELETE FROM t", True),
        ("SELECT 1 INTO t", True),
        ("unknown_command", True),
    ],
)
def test_tsql_extended_unterminated_command_batches(
    engine: str, prefix: str, tail: str, mutating: bool
) -> None:
    """Classify scalar declarations and session options with their entire tail."""
    sql = prefix + "\n" + tail
    assert SQLStatement(sql, engine).is_mutating() is mutating
    assert SQLScript(sql, engine).has_mutation() is mutating


def test_postgres_as_keyword_alias_parses() -> None:
    """Postgres permits AS as an unquoted alias, including at the script end."""
    statement = SQLStatement("SELECT 1 AS as", "postgresql")
    assert statement._parsed.expressions[0].alias == "as"
    assert not statement.is_mutating()


def test_non_tsql_parse_does_not_retokenize(mocker: MockerFixture) -> None:
    """Alias validation must not add a second tokenization on other engines."""
    tokenize = mocker.spy(type(Dialect.get_or_raise("postgres")), "tokenize")
    SQLScript("SELECT 1", "postgresql")
    assert tokenize.call_count == 1


@pytest.mark.parametrize("sql", ["OPTIMIZE TABLE t", "SYSTEM FLUSH LOGS"])
def test_clickhouse_mutating_command_names(mocker: MockerFixture, sql: str) -> None:
    """Opaque maintenance commands are writes even outside fail-closed dialects."""
    statement = SQLStatement(sql, "clickhouse")
    assert isinstance(statement._parsed, exp.Command)
    assert statement.is_mutating()

    # Removing the head must change the outcome: this is a name check, not a
    # blanket rejection of every opaque command.
    mocker.patch.object(
        SQLStatement,
        "_MUTATING_COMMAND_NAMES",
        SQLStatement._MUTATING_COMMAND_NAMES - {sql.partition(" ")[0]},
    )
    assert not statement.is_mutating()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "BEGIN TRY vendor_option END TRY BEGIN CATCH SELECT 2 END CATCH",
        "BEGIN TRY SELECT 1 END TRY BEGIN CATCH vendor_option END CATCH",
        "SET STATISTICS IO ON vendor_option",
        "SET ANSI_NULLS ON vendor_option",
        "SET ROWCOUNT 10 FETCH vendor_option",
        "FETCH NEXT FROM c vendor_option",
        "FETCH c INTO @x vendor_option",
        "DECLARE @x INT\nSELECT",
        "DECLARE @x INT\nvendor_option",
        "DECLARE c CURSOR LOCAL FAST_FORWARD FOR SELECT",
        "DECLARE c CURSOR FOR SELECT a FROM t FOR UPDATE vendor_option",
    ],
)
def test_tsql_supported_reads_reject_unclassified_bodies(engine: str, sql: str) -> None:
    """Read syntax does not authorize unknown branch bodies or trailing commands."""
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["clickhouse", "mysql", "bigquery", "postgresql"])
@pytest.mark.parametrize(
    "head", ["SYSTEM", "OPTIMIZE", "ATTACH", "EXCHANGE", "ADD SQLBLACKLIST"]
)
@pytest.mark.parametrize("nested", [False, True])
def test_mutating_command_name_ast_policy(engine: str, head: str, nested: bool) -> None:
    """Name checks cover nested opaque mutations and multi-word command heads."""
    command = exp.Command(this=head.lower(), expression=exp.Literal.string("body"))
    ast = exp.Block(expressions=[command]) if nested else command
    assert SQLStatement(ast=ast, engine=engine).is_mutating()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
def test_tsql_unclassified_block_ast_fails_closed(engine: str) -> None:
    """A structured block cannot make an expression-shaped body a safe read."""
    ast = exp.Block(expressions=[exp.column("vendor_option")])
    assert SQLStatement(ast=ast, engine=engine).is_mutating()


@pytest.mark.parametrize(
    "name,expected",
    [
        ("t", Table("t")),
        ("s.t", Table("t", "s")),
        ("c.s.t", Table("t", "s", "c")),
        (' s . "t" ', Table("t", "s")),
    ],
)
def test_partition_macro_table(name: str, expected: Table) -> None:
    """
    A partition macro's table name is read as ``[[catalog.]schema.]table``.
    """
    assert partition_macro_table(name) == expected


@pytest.mark.parametrize(
    "name", ["", "a.b.c.d", "s.", ".t", "s..t", '""', 'x.""', '"".t']
)
def test_partition_macro_table_rejects_a_malformed_name(name: str) -> None:
    """
    A malformed partition macro table name is a parse error, not a raw
    ``TypeError`` or ``IndexError``.
    """
    with pytest.raises(SupersetParseError, match="Invalid table name"):
        partition_macro_table(name)


@pytest.mark.parametrize(
    "sql, expected_sql, changed",
    [
        (
            "SELECT ROUND(SUM(CASE WHEN year < 2000 THEN sales ELSE 0 END), 2) FROM t",
            "SELECT ROUND(CAST(SUM(CASE WHEN year < 2000 THEN sales ELSE 0 END) "
            "AS DECIMAL), 2) FROM t",
            True,
        ),
        (
            "SELECT round(avg(x), 1) AS a FROM t",
            "SELECT ROUND(CAST(AVG(x) AS DECIMAL), 1) AS a FROM t",
            True,
        ),
        ("SELECT ROUND(x) FROM t", "SELECT ROUND(x) FROM t", False),
        (
            "SELECT ROUND(x::numeric, 2) FROM t",
            "SELECT ROUND(CAST(x AS DECIMAL), 2) FROM t",
            False,
        ),
        ("SELECT x FROM t", "SELECT x FROM t", False),
    ],
)
def test_cast_round_arguments_to_numeric(
    sql: str, expected_sql: str, changed: bool
) -> None:
    """
    A two-argument ``ROUND`` gets a ``NUMERIC`` value, which PostgreSQL needs:
    it has no ``ROUND(double precision, integer)``.
    """
    statement = SQLStatement(sql, "postgresql")

    assert statement.cast_round_arguments_to_numeric() is changed
    assert statement.format(comments=False).split() == expected_sql.split()


def test_cast_round_widens_real_before_numeric() -> None:
    """Widen REAL before NUMERIC to preserve its significant digits."""
    statement = SQLStatement("SELECT ROUND(SUM(x), 2) FROM t", "postgresql")

    assert statement.cast_round_arguments_to_numeric(widen_real=True)
    assert (
        statement.format(comments=False).split()
        == (
            "SELECT ROUND(CAST(CAST(SUM(x) AS DOUBLE PRECISION) AS DECIMAL), 2) FROM t"
        ).split()
    )
    assert not statement.cast_round_arguments_to_numeric(widen_real=True)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ROUND((x::numeric(10,4)), 2) FROM t",
        "SELECT ROUND(x, 2), ROUND(y, 3) FROM t",
        "SELECT ROUND(ROUND(x, 3), 2) FROM t",
    ],
)
def test_cast_round_does_not_guess_ambiguous_or_explicit_types(sql: str) -> None:
    """A server signature must map to one uncast operand, not a guess."""
    statement = SQLStatement(sql, "postgresql")
    before = statement.format()
    assert not statement.cast_round_arguments_to_numeric(widen_real=True)
    assert statement.format() == before
