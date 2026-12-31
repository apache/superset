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

"""Regression tests for ASE and SQL Anywhere engine selection."""

import pytest
from pytest_mock import MockerFixture

from superset.db_engine_specs import get_engine_spec
from superset.exceptions import SupersetParseError
from superset.sql.parse import SQLGLOT_DIALECTS, SQLScript


def test_sqlany_keeps_generic_parser() -> None:
    """SQL Anywhere keeps generic parsing even when sharing the batch scan."""
    spec = get_engine_spec("sybase_sqlany")
    assert spec.engine == "sybase_sqlany"
    assert SQLGLOT_DIALECTS.get(spec.engine) is None
    sql = "SELECT FIRST col FROM t"
    script = SQLScript(sql, spec.engine)
    assert not script.has_mutation()
    assert script.format() == SQLScript(sql, "base").format()


@pytest.mark.parametrize("engine", ["sybase", "sybase_sqlany"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        ("USE scratch_db", True),
        ("BEGIN TRANSACTION", True),
        ("ROLLBACK", True),
        ("SET NOCOUNT ON DELETE FROM t", True),
        ("SET NOCOUNT ON SELECT 1", False),
        ("OPEN scratch_cursor", False),
        ("SELECT FIRST col FROM t", False),
    ],
)
def test_sqlany_shares_sybase_batch_scan(engine: str, sql: str, expected: bool) -> None:
    """Splitting the engine key preserves SQL Anywhere's inherited batch checks."""
    spec = get_engine_spec(engine)
    assert SQLScript(sql, spec.engine).has_mutation() is expected


def test_sqlany_top_keeps_generic_parse_error() -> None:
    """Preserve master's unsupported TOP syntax rather than silently using ASE."""
    spec = get_engine_spec("sybase_sqlany")
    with pytest.raises(SupersetParseError):
        SQLScript("SELECT TOP 1 col FROM t", spec.engine)


def test_ase_engine_still_refuses_nested_writes() -> None:
    """Separating SQL Anywhere must not change the ASE engine's write detection."""
    spec = get_engine_spec("sybase")
    assert spec.engine == "sybase"
    assert SQLScript("BEGIN DELETE FROM t END", spec.engine).has_mutation()
    assert not SQLScript("SELECT TOP 1 col FROM t", spec.engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
def test_receive_column_multiplication_is_read_only(engine: str) -> None:
    """A nonreserved RECEIVE column followed by multiplication is not a write."""
    from superset.sql.parse import SQLStatement

    sql = "SELECT receive * 2 FROM t"
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "expression",
    [
        "move conversation",
        "rename object",
        "rename database",
        "disable trigger",
        "enable trigger",
    ],
)
@pytest.mark.parametrize(
    "batch",
    [
        "SELECT {expression} FROM t",
        "SET NOCOUNT ON SELECT {expression} FROM t",
        "BEGIN SELECT {expression} FROM t END",
        "BEGIN SELECT {expression} END",
        "BEGIN SELECT 1, {expression} FROM t END",
        "BEGIN SELECT {expression} FROM t JOIN u ON t.id = u.id END",
    ],
)
def test_tsql_mutating_phrase_column_alias_is_read_only(
    engine: str, expression: str, batch: str
) -> None:
    """Opaque batches must not mistake a column and implicit alias for a write."""
    from superset.sql.parse import SQLStatement

    sql = batch.format(expression=expression)
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "name",
    [
        "disable",
        "enable",
        "send",
        "[begin]",
        "[end]",
        "move",
        "receive",
        "copy",
        "rename",
    ],
)
@pytest.mark.parametrize(
    "query",
    [
        "SELECT value {name} FROM t",
        "SELECT value AS {name} FROM t",
        "SELECT * FROM a JOIN b {name} ON a.id = b.id",
        "SELECT * FROM a JOIN b AS {name} ON a.id = b.id",
    ],
)
def test_tsql_mutating_phrase_heads_as_aliases_are_read_only(
    engine: str, name: str, query: str
) -> None:
    """Every phrase head can be an alias, quoting reserved BEGIN and END."""
    from superset.sql.parse import SQLStatement

    sql = query.format(name=name)
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("alias_keyword", ["", "AS "])
@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM a JOIN b {alias_keyword}send ON conversation.id = b.id",
        "SELECT * FROM a JOIN b {alias_keyword}send ON conversation = b.id",
        "SELECT * FROM a JOIN b {alias_keyword}send ON (conversation.id = b.id)",
        "SELECT * FROM a JOIN b {alias_keyword}disable ON trigger.id = b.id",
        "SELECT * FROM a JOIN b {alias_keyword}enable ON trigger.id = b.id",
        "SELECT move {alias_keyword}conversation FROM t",
        "SELECT rename {alias_keyword}object FROM t",
        "SELECT rename {alias_keyword}database FROM t",
        "SELECT [begin] {alias_keyword}dialog FROM t",
        "SELECT [begin] {alias_keyword}conversation, timer FROM t",
        "SELECT [end] {alias_keyword}conversation, @h FROM t",
        "SELECT receive {alias_keyword}[top] FROM t",
        "SELECT receive * 2 {alias_keyword}value FROM t",
        "SELECT copy {alias_keyword}[into] FROM t",
    ],
)
@pytest.mark.parametrize(
    "batch",
    ["{query}", "BEGIN {query} END", "SET NOCOUNT ON {query}"],
)
def test_tsql_mutating_phrase_aliases_are_read_only(
    engine: str, alias_keyword: str, query: str, batch: str
) -> None:
    """Every phrase keeps column/table aliases read-only, including opaque SQL."""
    from superset.sql.parse import SQLStatement

    sql = batch.format(query=query.format(alias_keyword=alias_keyword))
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "batch",
    [
        "BEGIN {write} END",
        "SET NOCOUNT ON {write}",
        "BEGIN SELECT 1 {write} END",
        "BEGIN DECLARE @n INT {write} END",
        "BEGIN IF 1=1 {write} END",
        "BEGIN IF 1=1 SELECT 1 ELSE {write} END",
        "SET LOCK_TIMEOUT 5 {write}",
        "SET NOCOUNT ON SELECT 1 {write}",
    ],
)
@pytest.mark.parametrize(
    "write",
    [
        "DISABLE TRIGGER ALL ON t",
        "ENABLE TRIGGER trg ON t",
        "SEND ON CONVERSATION @h (N'x')",
        "SEND ON CONVERSATION (@h, @other) (N'x')",
        "SEND ON CONVERSATION '00000000-0000-0000-0000-000000000001' (N'x')",
        "BEGIN DIALOG @h FROM SERVICE a TO SERVICE 'b'",
        "BEGIN CONVERSATION TIMER (@h) TIMEOUT = 60",
        "END CONVERSATION @h",
        "MOVE CONVERSATION @h TO @g",
        "RECEIVE TOP (1) * FROM q",
        "RECEIVE * FROM q",
        "COPY INTO t FROM 'x'",
        "RENAME OBJECT t TO u",
        "RENAME DATABASE d TO e",
        "RENAME OBJECT dbo.t TO u",
        "RENAME OBJECT [t] TO [u]",
        "DISABLE TRIGGER dbo.trg, [other] ON t",
        "ENABLE TRIGGER [trg] ON t",
    ],
)
def test_tsql_mutating_phrases_in_batches(engine: str, batch: str, write: str) -> None:
    """Full write syntax must be detected after control flow and unterminated SQL."""
    from superset.sql.parse import SQLStatement

    sql = batch.format(write=write)
    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "query",
    [
        "SELECT a, b * receive FROM t",
        "SELECT a + receive FROM t",
        "SELECT a FROM t WHERE receive > 1",
        "SELECT a FROM t WHERE a = 1 AND receive = 2",
        "SELECT a FROM t ORDER BY receive",
        "SELECT CASE WHEN a = 1 THEN receive END FROM t",
        "SELECT a FROM t WHERE NOT rename = 1",
        "SELECT * FROM a JOIN dbo.b send ON conversation.id = b.id",
        "SELECT a FROM t GROUP BY receive",
        "SELECT * FROM a JOIN (SELECT 1 x) send ON conversation.x = 1",
        "SELECT * FROM a, b send WHERE send.x = 1",
        "SELECT * FROM a JOIN b send ON send.id = a.id",
        "SELECT * FROM a JOIN dbo.b send ON b.x = a.x",
        "SELECT * FROM a JOIN dbo.b send ON conversation IS NULL",
        "SELECT * FROM a JOIN dbo.b send ON conversation IN (1, 2)",
        "SELECT * FROM a JOIN dbo.b send ON conversation <> b.id",
    ],
)
@pytest.mark.parametrize(
    "batch",
    ["BEGIN {query} END", "SET NOCOUNT ON {query}"],
)
def test_tsql_mutating_phrase_heads_as_operands_are_read_only(
    engine: str, query: str, batch: str
) -> None:
    """A phrase head used as an operand or a qualified-table alias is a name."""
    from superset.sql.parse import SQLStatement

    sql = batch.format(query=query)
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("name", ["receive", "rename", "reorg"])
@pytest.mark.parametrize(
    "engine, batch",
    [
        ("mssql", "{query}"),
        ("mssql", "SET NOCOUNT ON {query}"),
        ("mssql", "BEGIN {query} END"),
        ("sybase", "{query}"),
        ("sybase", "SET NOCOUNT ON {query}"),
        ("sybase", "BEGIN {query} END"),
        ("sybase_sqlany", "{query}"),
        ("sybase_sqlany", "SET NOCOUNT ON {query}"),
    ],
)
def test_tsql_simple_case_command_name_is_read_only(
    engine: str, name: str, batch: str
) -> None:
    """A simple CASE operand is a column, even inside an opaque batch."""
    from superset.sql.parse import SQLStatement

    query = f"SELECT CASE {name} WHEN 1 THEN 2 ELSE 3 END FROM t"  # noqa: S608
    sql = batch.format(query=query)
    statement = SQLStatement(sql, engine)
    assert not statement._has_tsql_unmodeled_write()
    assert not statement.is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "SET NOCOUNT ON RECEIVE CASE message_type_name "
        "WHEN 'x' THEN 1 ELSE 2 END FROM q",
        "BEGIN SELECT CASE receive WHEN 1 THEN 2 END FROM t RECEIVE * FROM q END",
        "BEGIN IF 1=1 SELECT CASE receive WHEN 1 THEN 2 END FROM t "
        "ELSE RECEIVE message_body FROM q END",
    ],
)
def test_tsql_receive_around_case_remains_mutating(engine: str, sql: str) -> None:
    """CASE expressions must not hide a real queue-removing RECEIVE."""
    from superset.sql.parse import SQLStatement

    statement = SQLStatement(sql, engine)
    assert statement._has_tsql_unmodeled_write()
    assert statement.is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "BEGIN SELECT a FROM t WHERE a > 5 RECEIVE * FROM q END",
        "BEGIN SELECT a FROM t ORDER BY a RECEIVE * FROM q END",
        "BEGIN SELECT a FROM t WHERE a = b SEND ON CONVERSATION @h (N'x') END",
        "BEGIN IF 1=1 SELECT 1 ELSE RECEIVE * FROM q END",
        "BEGIN SET XACT_ABORT ON RECEIVE * FROM q END",
        "SET NOCOUNT ON RECEIVE * FROM q",
        "BEGIN SELECT 1 SEND ON CONVERSATION CAST(@x AS UNIQUEIDENTIFIER) END",
        "BEGIN SELECT 1 SEND ON CONVERSATION",
        "SET NOCOUNT ON SELECT a FROM t WHERE a IN (1) RECEIVE * FROM q",
    ],
)
def test_tsql_mutating_phrases_after_operands(engine: str, sql: str) -> None:
    """A write that follows a complete operand still starts a statement."""
    from superset.sql.parse import SQLStatement

    statement = SQLStatement(sql, engine)
    # The token scan must find the write itself, not rely on the opaque-batch
    # fallback that also blocks these.
    assert statement._has_tsql_unmodeled_write()
    assert statement.is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "BEGIN RECEIVE * FROM q END",
        "BEGIN RECEIVE message_body FROM q END",
        "BEGIN WAITFOR (RECEIVE * FROM q), TIMEOUT 5 END",
    ],
)
def test_receive_statements_remain_mutating(engine: str, sql: str) -> None:
    """Both the phrase scan and the statement-start scan must detect RECEIVE."""
    from superset.sql.parse import SQLStatement

    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize(
    "sql",
    [
        "BEGIN SELECT 1 DISABLE TRIGGER ALL ON t END",
        "BEGIN SELECT 1 RECEIVE * FROM q END",
        "BEGIN SELECT 1 MOVE CONVERSATION @h TO @g END",
        "BEGIN SELECT 1 RENAME OBJECT t TO u END",
        "BEGIN SELECT 1 SEND ON CONVERSATION @h (N'x') END",
        "BEGIN DECLARE @h INT DISABLE TRIGGER ALL ON t END",
        "BEGIN IF 1=1 DISABLE TRIGGER ALL ON t END",
        "BEGIN IF 1=1 SELECT 1 ELSE DISABLE TRIGGER ALL ON t END",
        "SET LOCK_TIMEOUT 5 DISABLE TRIGGER ALL ON t",
        "SET NOCOUNT ON SELECT 1 DISABLE TRIGGER ALL ON t",
    ],
)
def test_tsql_mutating_phrases_without_semicolons(engine: str, sql: str) -> None:
    """An unterminated statement must not hide a later write in an opaque batch."""
    from superset.sql.parse import SQLStatement

    assert SQLStatement(sql, engine).is_mutating()
    assert SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("sql", ["RECEIVE * FROM q", "RECEIVE message_body FROM q"])
def test_unsupported_bare_receive_is_rejected(engine: str, sql: str) -> None:
    """A RECEIVE rejected by the parser cannot reach execution as a read."""
    with pytest.raises(SupersetParseError):
        SQLScript(sql, engine)


@pytest.mark.parametrize(
    "function",
    [
        "SUSER_NAME()",
        "SUSER_NAME(1)",
        "CHAR_LENGTH('a ')",
        "DATENAME(dw, created_at)",
        "DATEDIFF(dd, started_at, ended_at)",
        "NEWID(0)",
        "NEWID(1)",
        "VAR_POP(amount)",
        "CONVERT(TEXT, payload)",
        "CAST(payload AS TEXT)",
    ],
)
def test_ase_functions_round_trip(function: str) -> None:
    """Formatting for execution must retain ASE function names and arguments."""
    from superset.sql.parse import sanitize_clause, SQLStatement, transpile_to_dialect

    sql = f"SELECT {function}"
    expected = f"SELECT\n  {function}"
    assert SQLStatement(sql, "sybase").format() == expected
    assert SQLScript(sql, "sybase").format() == expected
    assert not SQLScript(sql, "sybase").has_mutation()
    name = function.split("(", 1)[0]
    assert SQLScript(sql, "sybase").get_disallowed_functions({name}) == {name}
    assert transpile_to_dialect(sql, "sybase", "sybase") == sql
    assert sanitize_clause(function, "sybase") == function


@pytest.mark.parametrize(
    ("function", "generated"),
    [
        ("ATN2(x, y)", "ATN2(x, y)"),
        ("CEILING(x)", "CEILING(x)"),
        ("CHAR(65)", "CHAR(  65)"),
        ("CHARINDEX('a', x, 2)", "CHARINDEX('a', x, 2)"),
        ("DATEADD(dd, 1, created_at)", "DATEADD(DAY, 1, created_at)"),
        ("DATEPART(dw, created_at)", "DATEPART(WEEKDAY, created_at)"),
        ("GETDATE()", "GETDATE()"),
        ("ISNULL(x, 0)", "ISNULL(x, 0)"),
        ("LEN(x)", "LEN(x)"),
        ("LEFT(x, 2)", "LEFT(x, 2)"),
        ("RIGHT(x, 2)", "RIGHT(x, 2)"),
        ("LOG(x)", "LOG(x)"),
        ("REPLICATE(x, 2)", "REPLICATE(x, 2)"),
        ("SQUARE(x)", "SQUARE(x)"),
        ("STDDEV(x)", "STDEV(x)"),
        ("VAR_SAMP(x)", "VARIANCE(x)"),
        ("CONVERT(VARCHAR, x, 23)", "CONVERT(VARCHAR, x, 23)"),
        ("DAY(created_at)", "DAY(created_at)"),
        ("MONTH(created_at)", "MONTH(created_at)"),
        ("YEAR(created_at)", "YEAR(created_at)"),
    ],
)
def test_ase_compatible_tsql_function_generation(function: str, generated: str) -> None:
    """Pin shared functions and equivalent aliases that need no ASE override."""
    from superset.sql.parse import SQLStatement

    assert SQLStatement(f"SELECT {function}", "sybase").format() == (
        f"SELECT\n  {generated}"
    )


def test_ase_virtual_dataset_normalizer_keeps_existing_policy() -> None:
    """The MSSQL-only derived-table helper does not cap or reformat ASE SQL."""
    from superset.models.helpers import _normalize_mssql_virtual_dataset_sql

    sql = "SELECT TOP 10 PERCENT amount FROM t ORDER BY amount"
    script = SQLScript(sql, "sybase")
    assert _normalize_mssql_virtual_dataset_sql(sql, script, "sybase") == sql


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("allow_dml", [False, True])
@pytest.mark.parametrize(
    ("sql", "mutating"),
    [
        ("SELECT receive * 2 FROM t", False),
        ("SET NOCOUNT ON SELECT CASE receive WHEN 1 THEN 2 END FROM t", False),
        ("BEGIN SELECT CASE receive WHEN 1 THEN 2 END FROM t END", False),
        (
            "BEGIN SELECT CASE receive WHEN 1 THEN 2 END FROM t RECEIVE * FROM q END",
            True,
        ),
        ("BEGIN RECEIVE * FROM q END", True),
        ("SET NOCOUNT ON SELECT move conversation FROM t", False),
        ("BEGIN SELECT rename object FROM t END", False),
        ("BEGIN MOVE CONVERSATION @h TO @g END", True),
        ("BEGIN RENAME OBJECT t TO u END", True),
        ("sp_help 'x'", True),
        ("EXEC sp_help 'x'", True),
        ("BEGIN SELECT 1 DISABLE TRIGGER ALL ON t END", True),
        ("BEGIN SELECT 1 RECEIVE * FROM q END", True),
        ("BEGIN SELECT 1 MOVE CONVERSATION @h TO @g END", True),
        ("BEGIN SELECT 1 RENAME OBJECT t TO u END", True),
        ("BEGIN IF 1=1 DISABLE TRIGGER ALL ON t END", True),
        ("SET LOCK_TIMEOUT 5 DISABLE TRIGGER ALL ON t", True),
        ("SET NOCOUNT ON SELECT 1 DISABLE TRIGGER ALL ON t", True),
    ],
)
def test_tsql_and_ase_readonly_execution_policy(
    engine: str, allow_dml: bool, sql: str, mutating: bool, mocker: MockerFixture
) -> None:
    """The executor permits reads but requires Allow DML for procedure/queue calls."""
    from superset.exceptions import SupersetSecurityException
    from superset.sql.execution.executor import SQLExecutor

    database = mocker.Mock(allow_dml=allow_dml)
    executor = SQLExecutor(database)
    mocker.patch.object(executor, "_check_disallowed_functions", return_value=set())
    mocker.patch.object(executor, "_check_disallowed_tables", return_value=set())
    script = SQLScript(sql, engine)
    if mutating and not allow_dml:
        with pytest.raises(
            SupersetSecurityException, match="DML queries are not allowed"
        ):
            executor._check_security(script)
    else:
        executor._check_security(script)


@pytest.mark.parametrize(
    ("sql", "expected", "formatted"),
    [
        ("SELECT current_date()", "SELECT CURRENT_DATE()", "SELECT\n  CURRENT_DATE()"),
        (
            "SELECT * FROM t WHERE d = current_date()",
            "SELECT * FROM t WHERE d = CURRENT_DATE()",
            "SELECT\n  *\nFROM t\nWHERE\n  d = CURRENT_DATE()",
        ),
        (
            "SELECT CAST(x AS TIMESTAMP)",
            "SELECT CAST(x AS TIMESTAMP)",
            "SELECT\n  CAST(x AS TIMESTAMP)",
        ),
        (
            "CREATE TABLE t (ts TIMESTAMP)",
            "CREATE TABLE t (ts TIMESTAMP)",
            "CREATE TABLE t (\n  ts TIMESTAMP\n)",
        ),
    ],
    ids=[
        "current-date-select",
        "current-date-predicate",
        "timestamp-cast",
        "timestamp-ddl",
    ],
)
def test_ase_date_and_timestamp_round_trip(
    sql: str, expected: str, formatted: str
) -> None:
    """ASE dates and row timestamps must not acquire SQL Server semantics."""
    from superset.sql.parse import SQLStatement, transpile_to_dialect

    assert SQLStatement(sql, "sybase").format() == formatted
    assert SQLScript(sql, "sybase").format() == formatted
    assert SQLScript(formatted, "sybase").format() == formatted
    assert transpile_to_dialect(sql, "sybase", "sybase") == expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("current_date()", "CURRENT_DATE()"),
        ("CAST(x AS TIMESTAMP)", "CAST(x AS TIMESTAMP)"),
        ("CONVERT(TIMESTAMP, x)", "CONVERT(TIMESTAMP, x)"),
    ],
)
def test_ase_date_and_timestamp_expression_helpers(
    expression: str, expected: str
) -> None:
    """Sanitization preserves input; nested expressions retain ASE semantics."""
    from superset.sql.parse import sanitize_clause, SQLStatement

    assert sanitize_clause(expression, "sybase") == expression
    assert SQLStatement(f"SELECT COALESCE({expression}, NULL)", "sybase").format() == (
        f"SELECT\n  COALESCE({expected}, NULL)"
    )


@pytest.mark.parametrize(
    ("dtype_name", "expected"),
    [("TIMESTAMP", "DATETIME"), ("ROWVERSION", "TIMESTAMP")],
)
def test_ase_timestamp_ast_generation(dtype_name: str, expected: str) -> None:
    """Date-time AST types must remain distinct from ASE's binary row version."""
    from sqlglot import exp

    from superset.sql.dialects.sybase import Sybase

    assert Sybase().generate(exp.DataType(this=exp.DType[dtype_name])) == expected


@pytest.mark.parametrize("source_engine", [None, "postgresql"])
@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("CAST(x AS TIMESTAMP)", "CAST(x AS DATETIME)"),
        ("CREATE TABLE t (c TIMESTAMP)", "CREATE TABLE t (c DATETIME)"),
    ],
)
def test_ase_cross_dialect_timestamp_transpilation(
    source_engine: str | None, sql: str, expected: str
) -> None:
    """Generic and PostgreSQL timestamps represent date-time values, not bytes."""
    from superset.sql.parse import transpile_to_dialect

    assert transpile_to_dialect(sql, "sybase", source_engine) == expected
    assert transpile_to_dialect(expected, "sybase", "sybase") == expected


@pytest.mark.parametrize(
    ("sql", "formatted"),
    [
        ("SELECT CAST(x AS REAL)", "SELECT\n  CAST(x AS REAL)"),
        ("SELECT CONVERT(REAL, x)", "SELECT\n  CONVERT(REAL, x)"),
        ("CREATE TABLE t (c REAL)", "CREATE TABLE t (\n  c REAL\n)"),
    ],
)
def test_ase_real_type_round_trip(sql: str, formatted: str) -> None:
    """REAL must retain its precision instead of becoming unqualified FLOAT."""
    from superset.sql.parse import SQLStatement, transpile_to_dialect

    assert SQLStatement(sql, "sybase").format() == formatted
    assert SQLScript(sql, "sybase").format() == formatted
    assert transpile_to_dialect(sql, "sybase", "sybase") == sql


@pytest.mark.parametrize("function", ["LOG10(x)", "SQUARE(2)", "SQUARE(amount)"])
def test_ase_numeric_functions_keep_semantics(function: str) -> None:
    """Keep unary LOG10 and SQUARE's floating-point return type intact."""
    from superset.sql.parse import sanitize_clause, SQLStatement, transpile_to_dialect

    sql = f"SELECT {function}"
    assert SQLStatement(sql, "sybase").format() == f"SELECT\n  {function}"
    assert SQLScript(sql, "sybase").format() == f"SELECT\n  {function}"
    assert transpile_to_dialect(sql, "sybase", "sybase") == sql
    assert sanitize_clause(function, "sybase") == function
    name = function.split("(", 1)[0]
    assert SQLScript(sql, "sybase").get_disallowed_functions({name}) == {name}


@pytest.mark.parametrize("one_block", [False, True])
@pytest.mark.parametrize("mutate_after_split", [False, True])
def test_ase_execution_blocks_preserve_date_and_timestamp(
    one_block: bool, mutate_after_split: bool, mocker: MockerFixture
) -> None:
    """Sync and async execution must send ASE SQL through either mutator policy."""
    from superset.db_engine_specs.sybase import SybaseEngineSpec
    from superset.sql.execution.executor import build_statement_blocks

    mocker.patch(
        "superset.sql.execution.executor.app",
        mocker.Mock(config={"MUTATE_AFTER_SPLIT": mutate_after_split}),
    )
    mocker.patch.object(SybaseEngineSpec, "run_multiple_statements_as_one", one_block)
    database = mocker.Mock()
    database.mutate_sql_based_on_config.side_effect = lambda sql, **kwargs: sql
    script = SQLScript("SELECT current_date(); SELECT CAST(x AS TIMESTAMP)", "sybase")

    _, blocks = build_statement_blocks(script, SybaseEngineSpec, database)

    expected = ["SELECT\n  CURRENT_DATE()", "SELECT\n  CAST(x AS TIMESTAMP)"]
    assert blocks == ([";\n".join(expected)] if one_block else expected)


@pytest.mark.parametrize("engine", ["mssql", "sybase"])
@pytest.mark.parametrize("head", ["receive", "rename", "reorg"])
@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM t {head}",
        "SELECT * FROM dbo.t {head} WHERE x = 1",
        "SELECT * FROM t {head} JOIN u ON u.x = {head}.x",
        "SELECT * FROM t JOIN u {head} ON {head}.x = t.x",
        "SELECT * FROM (SELECT 1 AS x) {head}",
        "SELECT x {head} FROM t",
        "SELECT * FROM t {head} WITH (NOLOCK)",
        "SELECT x FROM t {head} ORDER BY x",
        "SELECT x FROM t {head} GROUP BY x",
    ],
)
def test_tsql_unreserved_bare_aliases_in_batches(
    engine: str, head: str, query: str
) -> None:
    """Unreserved aliases without arguments are not command invocations."""
    from superset.sql.parse import SQLStatement

    sql = "SET NOCOUNT ON " + query.format(head=head)
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("source_engine", [None, "postgresql"])
@pytest.mark.parametrize(
    "template", ["CAST(x AS {dtype})", "CREATE TABLE t (c {dtype})"]
)
@pytest.mark.parametrize("dtype", ["TIMESTAMP(0)", "TIMESTAMP(3)", "TIMESTAMP(6)"])
def test_ase_precision_timestamp_transpilation(
    source_engine: str | None, template: str, dtype: str
) -> None:
    """ASE precision timestamps use BIGDATETIME without a precision suffix."""
    from superset.sql.parse import transpile_to_dialect

    expected = template.format(dtype="BIGDATETIME")
    assert (
        transpile_to_dialect(template.format(dtype=dtype), "sybase", source_engine)
        == expected
    )
    assert transpile_to_dialect(expected, "sybase", "sybase") == expected


@pytest.mark.parametrize(
    "source_engine, dtype",
    [
        ("snowflake", "TIMESTAMP_NTZ"),
        ("snowflake", "TIMESTAMP_NTZ(6)"),
        ("mssql", "DATETIME2(6)"),
    ],
)
def test_ase_high_precision_datetime_transpilation(
    source_engine: str, dtype: str
) -> None:
    """Zone-free high-precision source types have an ASE spelling."""
    from superset.sql.parse import transpile_to_dialect

    assert (
        transpile_to_dialect(f"CAST(x AS {dtype})", "sybase", source_engine)
        == "CAST(x AS BIGDATETIME)"
    )


@pytest.mark.parametrize(
    "source_engine, dtype",
    [
        ("postgresql", "TIMESTAMPTZ"),
        ("postgresql", "TIMESTAMPTZ(3)"),
        ("postgresql", "TIME WITH TIME ZONE"),
        ("snowflake", "TIMESTAMP_LTZ"),
        ("mssql", "DATETIMEOFFSET"),
        (None, "TIMESTAMP(9)"),
    ],
)
def test_ase_unrepresentable_datetime_types_are_rejected(
    source_engine: str | None, dtype: str
) -> None:
    """Do not silently discard zones or precision ASE cannot represent."""
    from superset.exceptions import QueryClauseValidationException
    from superset.sql.parse import transpile_to_dialect

    with pytest.raises(QueryClauseValidationException):
        transpile_to_dialect(f"CAST(x AS {dtype})", "sybase", source_engine)


@pytest.mark.parametrize(
    "dtype, expected", [("TIME(3)", "BIGTIME"), ("DATETIME(6)", "BIGDATETIME")]
)
def test_ase_precision_time_and_datetime_generation(dtype: str, expected: str) -> None:
    """Sibling temporal types cannot inherit SQL Server precision syntax."""
    from superset.sql.parse import transpile_to_dialect

    assert (
        transpile_to_dialect(f"CAST(x AS {dtype})", "sybase")
        == f"CAST(x AS {expected})"
    )


@pytest.mark.parametrize(
    "dtype_name, expected",
    [
        ("DATE32", "DATE"),
        ("TIMESTAMP_S", "BIGDATETIME"),
        ("TIMESTAMP_MS", "BIGDATETIME"),
        ("TIMESTAMP_NS", None),
        ("TIME_NS", None),
        ("DATETIME64", None),
    ],
)
def test_ase_other_scalar_temporal_ast_types(
    dtype_name: str, expected: str | None
) -> None:
    """Other scalar temporal ASTs must not leak non-ASE type names."""
    from sqlglot import exp
    from sqlglot.errors import UnsupportedError

    from superset.sql.dialects.sybase import Sybase

    dtype = exp.DataType(this=exp.DType[dtype_name])
    if expected is None:
        with pytest.raises(UnsupportedError):
            Sybase().generate(dtype)
    else:
        assert Sybase().generate(dtype) == expected


@pytest.mark.parametrize("name", ["receive", "rename", "reorg", "send", "call"])
@pytest.mark.parametrize("cast", ["CAST", "TRY_CAST"])
@pytest.mark.parametrize(
    "engine, batch",
    [
        (engine, batch)
        for engine in ("mssql", "sybase", "sybase_sqlany")
        for batch in (
            "SELECT {expression} FROM t",
            "SET NOCOUNT ON SELECT {expression} FROM t",
            "BEGIN SELECT {expression} FROM t END",
            "DECLARE @x INT SELECT {expression} FROM t",
        )
        # SQL Anywhere's generic parser does not support T-SQL blocks/declarations.
        if engine != "sybase_sqlany" or batch.startswith(("SELECT", "SET"))
    ],
)
def test_tsql_cast_command_name_is_read_only(
    engine: str, name: str, cast: str, batch: str
) -> None:
    """Cast operands spelled like command heads must not count as statements."""
    from superset.sql.parse import SQLStatement

    sql = batch.format(expression=f"{cast}({name} AS INT)")
    assert not SQLStatement(sql, engine)._has_tsql_unmodeled_write()
    assert not SQLStatement(sql, engine).is_mutating()
    assert not SQLScript(sql, engine).has_mutation()


@pytest.mark.parametrize("engine", ["mssql", "sybase", "sybase_sqlany"])
@pytest.mark.parametrize("cast", ["CAST", "TRY_CAST"])
@pytest.mark.parametrize(
    "sql",
    [
        "SET NOCOUNT ON SELECT {cast}(receive AS INT) FROM t RECEIVE * FROM q",
        "BEGIN SELECT {cast}(receive AS INT) FROM t RECEIVE message_body FROM q END",
        "BEGIN WAITFOR (RECEIVE message_body FROM q) END",
        "SET NOCOUNT ON REORG REBUILD t",
        "SET NOCOUNT ON RENAME OBJECT t TO u",
    ],
)
def test_tsql_cast_does_not_hide_real_commands(
    engine: str, cast: str, sql: str
) -> None:
    """Recognizing cast operands must preserve adjacent and parenthesized writes."""
    if engine == "sybase_sqlany" and sql.startswith("BEGIN"):
        with pytest.raises(SupersetParseError):
            SQLScript(sql.format(cast=cast), engine)
    else:
        assert SQLScript(sql.format(cast=cast), engine).has_mutation()
