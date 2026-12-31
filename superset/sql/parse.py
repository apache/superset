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

import copy
import enum
import logging
import re
import urllib.parse
from collections.abc import Callable, Iterator, Mapping, Set as AbstractSet
from dataclasses import dataclass
from functools import cached_property, lru_cache
from string import ascii_lowercase, ascii_uppercase
from typing import Any, Generic, Optional, TYPE_CHECKING, TypeVar

import sqlglot
from flask import current_app, has_app_context
from jinja2 import nodes, Template
from sqlglot import exp
from sqlglot.dialects.bigquery import BigQuery
from sqlglot.dialects.dialect import (
    Dialect,
    Dialects,
    DialectType,
    NormalizationStrategy,
)
from sqlglot.dialects.hive import Hive
from sqlglot.dialects.mysql import MySQL
from sqlglot.dialects.singlestore import SingleStore
from sqlglot.dialects.tsql import TSQL
from sqlglot.errors import OptimizeError, ParseError, SqlglotError
from sqlglot.generator import Generator
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.pushdown_predicates import (
    pushdown_predicates,
)
from sqlglot.optimizer.scope import (
    _traverse_ctes,
    _traverse_scope,
    Scope,
    ScopeType,
    traverse_scope,
)
from sqlglot.tokens import Token, Tokenizer, TokenType

from superset.exceptions import QueryClauseValidationException, SupersetParseError
from superset.sql.dialects import (
    Databend,
    DB2,
    Dremio,
    Firebird,
    Firebolt,
    Hana,
    Odps,
    OpenSearch,
    Pinot,
    StarRocks,
    Vertica,
)

if TYPE_CHECKING:
    from superset.models.core import Database


logger = logging.getLogger(__name__)


class _BigQueryScriptTokenizer(BigQuery.Tokenizer):
    """Expose scripting bodies instead of swallowing them as command strings."""

    COMMANDS: set[TokenType] = set()

    def statement_heads(  # noqa: C901
        self, sql: str, at_statement_start: bool = True
    ) -> Iterator[Token]:
        """Yield possible statement heads, not CASE-expression branch values.

        This is a mutation hint for opaque bodies, not proof that SQL is safe
        to replay. Export safety must still reject bodies without a full AST.
        CASE at a statement boundary has statement lists in its branches;
        elsewhere it is an expression, including in control-flow predicates.
        """
        tokens = self.tokenize(sql)
        expression_cases: list[bool] = []
        expression_depth = 0
        skip_next = False
        for index, token in enumerate(tokens):
            word = token.text.upper()
            if skip_next:
                skip_next = False
                continue
            if (
                at_statement_start
                and index + 1 < len(tokens)
                and tokens[index + 1].token_type == TokenType.COLON
            ):
                # Labels prefix blocks/loops; they are not statements themselves.
                skip_next = True
                continue
            if token.token_type in {TokenType.STRING, TokenType.IDENTIFIER} or (
                index > 0 and tokens[index - 1].token_type == TokenType.DOT
            ):
                at_statement_start = False
                continue
            if word == "END":
                suffix = tokens[index + 1] if index + 1 < len(tokens) else None
                skip_next = bool(
                    suffix
                    and suffix.token_type
                    not in {TokenType.STRING, TokenType.IDENTIFIER}
                    and suffix.text.upper()
                    in {"IF", "LOOP", "WHILE", "REPEAT", "FOR", "CASE"}
                )
                if expression_cases and (
                    not skip_next or (suffix and suffix.text.upper() == "CASE")
                ):
                    expression_depth -= expression_cases.pop()
                at_statement_start = False
            elif word == "CASE":
                expression_cases.append(not at_statement_start)
                expression_depth += not at_statement_start
                at_statement_start = False
            elif token.token_type == TokenType.SEMICOLON:
                at_statement_start = True
            elif expression_depth == 0 and word in {"THEN", "ELSE", "DO"}:
                at_statement_start = True
            elif at_statement_start and word in {"BEGIN", "LOOP", "REPEAT"}:
                continue
            else:
                if at_statement_start:
                    yield token
                at_statement_start = False


def _check_script_length(script: str, engine: str | None) -> None:
    """
    Reject scripts whose UTF-8 byte length exceeds the configured maximum
    before they reach sqlglot. Sits at every code path in this module that
    hands a string to ``sqlglot.parse`` or ``sqlglot.parse_one`` so the
    bound cannot be bypassed by a direct caller.

    The check is in bytes, not Unicode code points, because the
    threat model is parser memory and CPU on the encoded payload that
    sqlglot ingests.
    """
    # Imported lazily to avoid a circular import (``superset.config`` pulls in
    # ``superset.jinja_context``, which imports this module).
    from superset import config

    # The live app config wins when a Flask app context is active (honoring any
    # operator override); otherwise (Alembic migrations, scripts, isolated unit
    # tests) fall back to the documented default declared in ``superset.config``
    # so the bound stays sourced from configuration rather than duplicated here.
    max_length = (
        current_app.config.get("SQL_MAX_PARSE_LENGTH", config.SQL_MAX_PARSE_LENGTH)
        if has_app_context()
        else config.SQL_MAX_PARSE_LENGTH
    )

    if max_length is None:
        return
    if (byte_length := len(script.encode("utf-8"))) > max_length:
        raise SupersetParseError(
            script,
            engine,
            message=(
                f"SQL script length ({byte_length} bytes) exceeds the "
                f"configured maximum of {max_length} bytes."
            ),
        )


# mapping between DB engine specs and sqlglot dialects
SQLGLOT_DIALECTS = {
    "base": Dialects.DIALECT,
    "awsathena": Dialects.ATHENA,
    "bigquery": Dialects.BIGQUERY,
    "datastore": Dialects.BIGQUERY,
    "cfwae": "cfwae",
    "clickhouse": Dialects.CLICKHOUSE,
    "clickhousedb": Dialects.CLICKHOUSE,
    "cockroachdb": Dialects.POSTGRES,
    "couchbase": Dialects.MYSQL,
    # "crate": ???
    "d1": Dialects.SQLITE,
    "databend": Databend,
    "databricks": Dialects.DATABRICKS,
    "db2": DB2,
    # "denodo": ???
    "doris": Dialects.DORIS,
    "dremio": Dremio,
    "drill": Dialects.DRILL,
    "druid": Dialects.DRUID,
    "duckdb": Dialects.DUCKDB,
    # "dynamodb": ???
    # "elasticsearch": ???
    # "exa": ???
    "firebird": Firebird,
    "firebolt": Firebolt,
    "gsheets": Dialects.SQLITE,
    "greenplum": Dialects.POSTGRES,
    "hana": Hana,
    "hive": Dialects.HIVE,
    # "ibmi": ???
    "impala": Dialects.HIVE,
    # "kustosql": ???
    # "kylin": ???
    "materialize": Dialects.MATERIALIZE,
    "mariadb": Dialects.MYSQL,
    "motherduck": Dialects.DUCKDB,
    "mssql": Dialects.TSQL,
    "mysql": Dialects.MYSQL,
    "netezza": Dialects.POSTGRES,
    "oceanbase": Dialects.MYSQL,
    # "ocient": ???
    "odelasticsearch": OpenSearch,
    "odps": Odps,
    "openobserve": Dialects.POSTGRES,
    "oracle": Dialects.ORACLE,
    "parseable": Dialects.POSTGRES,
    "pinot": Pinot,
    "postgresql": Dialects.POSTGRES,
    "postgres": Dialects.POSTGRES,
    "presto": Dialects.PRESTO,
    "pydoris": Dialects.DORIS,
    "redshift": Dialects.REDSHIFT,
    "risingwave": Dialects.RISINGWAVE,
    "shillelagh": Dialects.SQLITE,
    "singlestoredb": SingleStore,
    "snowflake": Dialects.SNOWFLAKE,
    # "solr": ???
    "spark": Dialects.SPARK,
    "sqlite": Dialects.SQLITE,
    "starrocks": StarRocks,
    "superset": Dialects.SQLITE,
    # "taosws": ???
    "teradatasql": Dialects.TERADATA,
    "trino": Dialects.TRINO,
    "vertica": Vertica,
    # "ydb" is a plugin dialect (ydb-sqlglot-plugin) auto-discovered via entry_points,
    # hence a string name rather than a class reference like the built-in dialects.
    "yql": "ydb",
}


# Engines whose sqlglot dialect normalizes identifiers in general, but whose
# *object* names (catalog, schema, table) are case-sensitive regardless, so a
# reference differing only in case names a different table. NORMALIZATION_STRATEGY
# describes identifier resolution as a whole and doesn't draw this distinction.
CASE_SENSITIVE_OBJECT_NAMES = {
    # dataset and table ids are case-sensitive; only column names, aliases and
    # keywords are not
    "bigquery",
    "datastore",
    # the dfs plugin's table names are filesystem paths
    "drill",
    # datasource names are case-sensitive
    "druid",
    # shillelagh-backed: the "table" is a URL or an adapter-specific identifier
    # rather than a SQLite object name
    "gsheets",
    "shillelagh",
    "superset",
}

# Dialects whose engines fold an unquoted identifier to one case before resolving
# it, including against a CTE's name, while keeping a quoted identifier as written.
# A CTE reference is matched to its CTE by the folded name on these engines; others
# keep the exact name match, which reports a case-mismatched CTE reference as a
# table read rather than risk hiding a real one.
CTE_NAME_FOLDING_DIALECTS = {
    Dialects.ORACLE,
    Dialects.POSTGRES,
    Dialects.SNOWFLAKE,
}
_CTE_ASCII_UPPER = str.maketrans(ascii_lowercase, ascii_uppercase)
_CTE_ASCII_LOWER = str.maketrans(ascii_uppercase, ascii_lowercase)

# Engines where a ``WITH RECURSIVE`` CTE body can read any CTE of its clause,
# including one defined later, rather than only itself and the earlier ones.
CTE_FORWARD_REFERENCE_ENGINES = {"postgres", "postgresql"}

# Reserved words that a dialect evaluates as niladic functions when written
# without parentheses, but that sqlglot parses as plain column references. Each
# keyword maps to the names of the functions it is equivalent to, so a
# disallowed-function entry for either spelling matches. Only unquoted,
# unqualified references count; a quoted or table-qualified ``user`` is a column.
NILADIC_FUNCTION_KEYWORDS: dict[Any, dict[str, set[str]]] = {
    Dialects.ORACLE: {"USER": set(), "UID": set()},
    Dialects.POSTGRES: {
        "USER": {"CURRENT_USER"},
        "CURRENT_ROLE": {"CURRENT_USER"},
    },
    Dialects.TSQL: {"USER": {"USER_NAME"}},
}

# Niladic keywords that some sqlglot releases parse into a function node whose
# ``sql_name()`` differs from the keyword (Oracle's ``USER`` became
# ``exp.CurrentUser`` in sqlglot 30.38, ``UID`` became ``exp.CurrentUserId``).
# Each node type maps to the keyword it was written as, so a disallowed-function
# entry for the keyword still matches whichever way the keyword was parsed.
NILADIC_FUNCTION_NODES: dict[Any, dict[type[exp.Expression], str]] = {
    Dialects.ORACLE: {exp.CurrentUser: "USER", exp.CurrentUserId: "UID"},
}


@lru_cache(maxsize=None)
def folds_unquoted_object_names(engine: str) -> bool:
    """
    Return True when the engine doesn't treat unquoted catalog, schema and table
    names as case-sensitive, either folding them to a single case (PostgreSQL
    lowercases, Snowflake uppercases) or ignoring case entirely (SQLite).

    On such an engine a table referenced with mismatched casing still resolves to
    the same physical table, so callers matching a reference against a stored name
    must compare case-insensitively rather than exactly.

    This reads the sqlglot dialect, for callers already working with parsed SQL.
    ``BaseEngineSpec.denormalize_name`` answers a related question from the
    SQLAlchemy dialect, for callers working with a live connection.

    Note that the dataset lookup behind ``raise_for_access``
    (``query_datasources_by_name``) deliberately stays case-sensitive: matching a
    reference case-insensitively there would widen permissions, so it is left
    fail-closed and is not a caller of this.
    """
    if engine in CASE_SENSITIVE_OBJECT_NAMES:
        return False

    dialect = SQLGLOT_DIALECTS.get(engine)
    if dialect is None or dialect is Dialects.DIALECT:
        # an engine with no dialect of its own (including ``base``, what engines
        # without a spec report): don't guess at its identifier semantics
        return False
    try:
        strategy = Dialect.get_or_raise(dialect).NORMALIZATION_STRATEGY
    except ValueError:
        # plugin dialect named by string (see SQLGLOT_DIALECTS) that isn't installed
        return False
    return strategy is not NormalizationStrategy.CASE_SENSITIVE


def has_aggregate(
    expression: str, engine: str = "base", fail_open: bool = True
) -> bool:
    """
    Return True if the SQL expression contains an aggregate function, ignoring
    only an aggregate that is *itself* windowed (``SUM(x) OVER (...)``), which
    doesn't collapse rows and is just as invalid under a GROUP BY as a plain
    column. A plain aggregate nested inside a windowed one
    (``SUM(SUM(x)) OVER ()``) still counts.

    Deliberately permissive so a valid query is never wrongly blocked: an
    aggregate inside a scalar subquery still counts, and it fails open (returns
    True) on a parse error or an unmodelled function (``exp.Anonymous``) that
    might itself be an aggregate.

    :param fail_open: what an undecidable expression returns. True (the default)
        suits a caller rejecting non-aggregates, which must not block a query it
        could not parse. Callers that instead grant something to an aggregate --
        such as sizing a query by the rows it collapses to -- pass False, so an
        expression that cannot be proven to aggregate is not treated as one.
    """
    dialect = SQLGLOT_DIALECTS.get(engine)
    try:
        parsed = sqlglot.parse_one(f"SELECT {expression}", dialect=dialect)
    except Exception:
        return fail_open
    if parsed.find(exp.Anonymous):
        return fail_open
    return any(
        not isinstance(agg.parent, exp.Window) for agg in parsed.find_all(exp.AggFunc)
    )


def strip_comments(sql: str, engine: str = "base") -> str | None:
    """
    ``sql`` with its comments removed and every other character as written.

    Read off the engine's own lexer, so a comment marker inside a string literal
    is data and stays. A comment between two tokens becomes one space, so it
    cannot join them; one before the first token or after the last is dropped.
    Returns ``None`` when the text does not tokenize, or when what is left does
    not lex to the same tokens with no comment -- the text is never guessed at.
    """
    dialect = SQLGLOT_DIALECTS.get(engine)
    try:
        lexer = Dialect.get_or_raise(dialect)
        tokens = lexer.tokenize(sql)
    except Exception:  # pylint: disable=broad-except
        return None
    if not tokens:
        # Nothing but whitespace and comments: nothing is left once they go.
        return ""
    pieces = []
    previous_end = -1
    for token in tokens:
        gap = sql[previous_end + 1 : token.start]
        if gap.strip():
            gap = " " if previous_end >= 0 else ""
        pieces.append(gap)
        pieces.append(sql[token.start : token.end + 1])
        previous_end = token.end
    tail = sql[previous_end + 1 :]
    pieces.append("" if tail.strip() else tail)
    stripped = "".join(pieces)
    try:
        relexed = lexer.tokenize(stripped)
    except Exception:  # pylint: disable=broad-except
        return None
    if any(token.comments for token in relexed) or [
        (token.token_type, token.text) for token in relexed
    ] != [(token.token_type, token.text) for token in tokens]:
        return None
    return stripped


def is_constant_expression(expression: str, engine: str = "base") -> bool:
    """
    Return True if the SQL expression is a bare constant: a string or numeric
    literal (including a negated number such as ``-1``), ``NULL``, or (outside
    SQLite) a boolean literal, optionally wrapped in parentheses.

    Anything that merely contains a constant (``CASE WHEN 1=1 THEN 'x' END``,
    ``CAST('x' AS VARCHAR)``, ``'a' || col``) is not a bare constant. Fails closed
    (returns False) on a parse error, so an expression that can't be proven
    constant is never treated as one.

    ``TRUE``/``FALSE`` are not bare constants on SQLite: they are ordinary
    identifiers there, resolved to a column of that name when one exists.
    """
    dialect = SQLGLOT_DIALECTS.get(engine)
    try:
        parsed = sqlglot.parse_one(f"SELECT {expression}", dialect=dialect)
    except Exception:
        return False
    if not isinstance(parsed, exp.Select) or len(parsed.expressions) != 1:
        return False
    node = parsed.expressions[0].unnest()
    if isinstance(node, exp.Boolean):
        return dialect != Dialects.SQLITE
    return node.is_number or isinstance(node, (exp.Literal, exp.Null))


def _parse_single_projection(expression: str, engine: str) -> exp.Expression | None:
    """
    Parse ``SELECT <expression>`` and return its only projection, or ``None``
    when it doesn't parse, exceeds ``SQL_MAX_PARSE_LENGTH``, or carries more
    than one projection or any other clause (``ds FROM t``).

    The engine's dialect is tried first, then the permissive base dialect:
    sqlglot doesn't model every engine function (e.g. MySQL's
    ``DATE_ADD(ds, 1)``), and callers only need the shape of the expression.
    """
    sql = f"SELECT {expression}"
    try:
        _check_script_length(sql, engine)
    except SupersetParseError:
        return None
    for dialect in dict.fromkeys((SQLGLOT_DIALECTS.get(engine), None)):
        try:
            parsed = sqlglot.parse_one(sql, dialect=dialect)
        except Exception:  # pylint: disable=broad-except  # noqa: S112
            continue
        if (
            isinstance(parsed, exp.Select)
            and len(parsed.expressions) == 1
            and not any(
                value for key, value in parsed.args.items() if key != "expressions"
            )
        ):
            return parsed.expressions[0]
        return None
    return None


def _is_qualified_name(tokens: list[Token]) -> bool:
    """``name`` or ``a.b.name``: names separated by single dots."""
    if len(tokens) % 2 == 0:
        return False
    return all(
        token.token_type == TokenType.DOT
        if i % 2
        else token.token_type == TokenType.IDENTIFIER
        or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", token.text) is not None
        for i, token in enumerate(tokens)
    )


def _closing_paren_index(tokens: list[Token], start: int) -> int | None:
    """Index of the ``)`` matching the ``(`` at ``tokens[start]``."""
    depth = 0
    for i, token in enumerate(tokens[start:], start):
        if token.token_type == TokenType.L_PAREN:
            depth += 1
        elif token.token_type == TokenType.R_PAREN:
            depth -= 1
            if depth == 0:
                return i
    return None


def _is_call_or_parenthesized(expression: str, engine: str) -> bool:
    """
    Lexically, is ``expression`` one call (``name(...)``, optionally qualified
    as ``a.b.name(...)``) or one pair of outer parentheses, with the closing
    parenthesis of that call or pair as its last token?

    This complements the AST check in ``is_atomic_expression``: sqlglot maps some
    operators onto function nodes (ClickHouse's ``c ? a : f(b)`` parses as
    ``exp.If``), which only the source tokens tell apart from a real call.
    """
    tokens = None
    for dialect in dict.fromkeys((SQLGLOT_DIALECTS.get(engine), None)):
        try:
            tokens = Dialect.get_or_raise(dialect).tokenize(expression)
            break
        except Exception:  # pylint: disable=broad-except  # noqa: S112
            continue
    start = next(
        (
            i
            for i, token in enumerate(tokens or [])
            if token.token_type == TokenType.L_PAREN
        ),
        None,
    )
    if not tokens or start is None:
        return False
    if start and not _is_qualified_name(tokens[:start]):
        return False
    return _closing_paren_index(tokens, start) == len(tokens) - 1


def is_atomic_expression(expression: str, engine: str = "base") -> bool:
    """
    Return True if the SQL expression is a single operand that needs no
    parentheses to be embedded in a larger expression: a bare column, a single
    function call (``DATE_ADD(ds, 1)``, or schema-qualified such as
    ``analytics.to_date(ds)``), or an expression already wrapped in one pair of
    outer parentheses.

    Anything with a top-level operator (``a + b``, ``x OR y``, ``a || b``), a
    ``CASE`` expression, an alias, a comment, or any other clause is not
    atomic. Fails closed (returns False) when the expression doesn't parse, so
    one that can't be proven atomic is parenthesized by the caller.
    """
    if any(marker in expression for marker in ("--", "#", "/*", "//")):
        # A comment could swallow whatever SQL follows the expression.
        return False
    node = _parse_single_projection(expression, engine)
    if isinstance(node, exp.Column):
        return True
    # A function call or outer parentheses span the whole expression; this also
    # rules out ``CASE ... END``, postfix forms such as ``x::date`` and
    # operators sqlglot models as functions.
    if node is None or not _is_call_or_parenthesized(expression, engine):
        return False
    # The tokens are ``name(...)`` here, and whether sqlglot models the call as
    # a function or an operator (MySQL's ``MOD(a, 2)`` is ``exp.Mod``) doesn't
    # matter; only a prefix keyword operator such as ``NOT (x)`` looks the same
    # and still binds loosely.
    return isinstance(node, exp.Paren) or not isinstance(node, exp.Unary)


class LimitMethod(enum.Enum):
    """
    Limit methods.

    This is used to determine how to add a limit to a SQL statement.
    """

    FORCE_LIMIT = enum.auto()
    WRAP_SQL = enum.auto()
    FETCH_MANY = enum.auto()
    # Wrap the query and filter on Oracle's `ROWNUM`, for releases before 12c,
    # which have no `FETCH FIRST`.
    WRAP_ROWNUM = enum.auto()


class CTASMethod(enum.Enum):
    TABLE = enum.auto()
    VIEW = enum.auto()


def _normalized_generator(
    dialect_name: DialectType,
    *,
    pretty: bool,
    comments: bool,
) -> Generator:
    """
    Generator that preserves multi-argument DISTINCT expressions.

    Build a sqlglot generator that preserves user-written multi-argument
    DISTINCT expressions verbatim. Postgres, Presto, Trino, and DuckDB
    set ``MULTI_ARG_DISTINCT = False`` to emulate the unsupported
    ``COUNT(DISTINCT a, b)`` idiom via a ``CASE WHEN`` row-expression, which
    silently corrupts user-defined aggregates that natively accept multiple
    arguments. Superset's sanitize / format paths normalize user SQL — they
    do not transpile — so the emulation is undesirable here.
    """
    dialect = Dialect.get_or_raise(dialect_name)
    base_cls = dialect.generator_class

    def select_sql(self: Generator, expression: exp.Select) -> str:
        # Dialects without native ``SELECT ... INTO`` regenerate it as
        # ``CREATE TABLE <target> AS SELECT ...``. That's wrong when the target
        # is a variable (MySQL ``SELECT 1 INTO @v``, ``INTO :v``): the user
        # assigned a value, and the rewrite sends a CREATE TABLE the server
        # rejects. Keep the clause as written for variable targets.
        if not self.SUPPORTS_SELECT_INTO and _is_select_into_variable(
            expression, self.dialect
        ):
            self.SUPPORTS_SELECT_INTO = True
            try:
                return base_cls.select_sql(self, expression)
            finally:
                del self.SUPPORTS_SELECT_INTO
        return base_cls.select_sql(self, expression)

    normalized_cls = type(
        f"Normalized{base_cls.__name__}",
        (base_cls,),
        {"MULTI_ARG_DISTINCT": True, "select_sql": select_sql},
    )
    return normalized_cls(dialect=dialect, pretty=pretty, comments=comments)


def _is_select_into_variable(select: exp.Select, dialect: Dialect) -> bool:
    """
    Whether ``select`` has an ``INTO`` clause whose target is a variable.

    ``SELECT ... INTO @v`` (MySQL-family; MySQL also allows dots, as in
    ``@my.var``) and ``INTO :v`` (Oracle, Snowflake) assign the result to a
    variable. Any other target names a table, including a typed query parameter
    such as ClickHouse ``{dest:Identifier}``, an anonymous ``?``, and Hive-family
    ``${name}``, which is text substitution rather than a variable.
    """
    into = select.args.get("into")
    target = into.this if into else None
    if not isinstance(target, exp.Table):
        return False
    head = target.args.get("catalog") or target.args.get("db") or target.this
    if isinstance(head, exp.Parameter):
        return not isinstance(dialect, Hive)
    return (
        isinstance(head, exp.Placeholder)
        and isinstance(head.this, (exp.Var, exp.Identifier, str))
        and not head.args.get("kind")
    )


class RLSMethod(enum.Enum):
    """
    Methods for enforcing RLS.
    """

    AS_PREDICATE = enum.auto()
    AS_SUBQUERY = enum.auto()


class RLSTransformer:
    """
    AST transformer to apply RLS rules.
    """

    def __init__(
        self,
        catalog: str | None,
        schema: str | None,
        rules: dict[Table, list[exp.Expression]],
        catalog_schemas: Mapping[str, str | None] | None = None,
    ) -> None:
        self.catalog = catalog
        self.schema = schema
        self.rules = rules
        self.catalog_schemas = catalog_schemas

    def get_predicate(self, table_node: exp.Table) -> exp.Expression | None:
        """
        Get the combined RLS predicate for a table.

        A table naming a catalog but no schema (``catalog..table``) is read from the
        schema its catalog gives it, when ``catalog_schemas`` says (``None`` when it
        doesn't, which is not the schema the statement's own tables default to).
        """
        table_schema = table_node.db if table_node.db else self.schema
        if (
            not table_node.db
            and table_node.catalog
            and self.catalog_schemas is not None
        ):
            table_schema = self.catalog_schemas.get(table_node.catalog.lower())
        table = Table(
            table_node.name,
            table_schema,
            table_node.catalog if table_node.catalog else self.catalog,
        )
        if predicates := self.rules.get(table):
            return sqlglot.and_(*predicates)

        return None

    def __call__(self, node: exp.Table) -> exp.Expression:
        raise NotImplementedError()


class RLSAsPredicateTransformer(RLSTransformer):
    """
    Apply Row Level Security role as a predicate.

    This transformer will apply any RLS predicates to the relevant tables. For example,
    given the RLS rule:

        table: some_table
        clause: id = 42

    If a user subject to the rule runs the following query:

        SELECT foo FROM some_table WHERE bar = 'baz'

    The query will be modified to:

        SELECT foo FROM some_table WHERE bar = 'baz' AND id = 42

    This approach is probably less secure than using subqueries, so it's only used for
    databases without support for subqueries.
    """

    def __call__(self, node: exp.Table) -> exp.Expression:
        predicate = self.get_predicate(node)
        if not predicate:
            return node

        # A table in parentheses, ``(tbl)`` or ``((tbl)) AS t``, and the table heading
        # a parenthesised join group, ``(tbl JOIN other ON ...)``, parse as a
        # ``Subquery`` wrapping the table. Attach the predicate where the outermost
        # wrapper sits, as for a bare table, qualified by the name visible there.
        table_alias = node.args.get("alias")
        target: exp.Expression = node
        while isinstance(target.parent, exp.Subquery) and target.arg_key == "this":
            target = target.parent
            if wrapper_alias := target.args.get("alias"):
                if node.args.get("joins"):
                    # The alias names the whole join group and hides the table's
                    # own name, so no qualifier reaches only this table's columns.
                    raise ValueError(
                        "Cannot apply a predicate to a table heading an aliased "
                        "join group"
                    )
                table_alias = wrapper_alias

        # Qualify with the parsed alias node, not the ``node.alias`` string (which drops
        # quoting and could inject SQL); use the table when the alias has no name.
        qualifier = (table_alias and table_alias.this) or node.this
        for column in predicate.find_all(exp.Column):
            column.set("table", qualifier.copy())

        if isinstance(target.parent, exp.From):
            select = target.parent.parent
            if where := select.args.get("where"):
                predicate = exp.And(
                    this=predicate,
                    expression=exp.Paren(this=where.this),
                )
            select.set("where", exp.Where(this=predicate))

        elif isinstance(target.parent, exp.Join):
            self._add_predicate_to_join(target.parent, predicate)

        else:
            raise ValueError(
                "Cannot apply a predicate to a table read outside FROM or JOIN"
            )

        return node

    @staticmethod
    def _add_predicate_to_join(join: exp.Join, predicate: exp.Expression) -> None:
        """
        AND the RLS predicate into a join's ON condition.
        """
        if on := join.args.get("on"):
            predicate = exp.And(
                this=predicate,
                expression=exp.Paren(this=on),
            )
        # A join with no condition parses as a CROSS JOIN, which cannot take
        # an ON clause in most dialects. Filtering a cross join on the
        # predicate is the same as an inner join on it.
        if (join.args.get("kind") or "").upper() == "CROSS":
            join.set("kind", None)
        join.set("on", predicate)


class RLSAsSubqueryTransformer(RLSTransformer):
    """
    Apply Row Level Security role as a subquery.

    This transformer will apply any RLS predicates to the relevant tables. For example,
    given the RLS rule:

        table: some_table
        clause: id = 42

    If a user subject to the rule runs the following query:

        SELECT foo FROM some_table WHERE bar = 'baz'

    The query will be modified to:

        SELECT foo FROM (SELECT * FROM some_table WHERE id = 42) AS some_table
        WHERE bar = 'baz'

    This approach is probably more secure than using predicates, but it doesn't work for
    all databases.
    """

    def __call__(self, node: exp.Table) -> exp.Expression:
        if predicate := self.get_predicate(node):
            if existing_alias := node.args.get("alias"):
                # Reuse the parsed alias node, not the ``node.alias`` string: that drops
                # quoting (SQL in an alias re-emits as SQL) and the column-alias list.
                alias = existing_alias
            else:
                # Use just the table name (not schema-qualified) so that
                # column references like ``table.column`` still resolve after
                # the table is replaced with a subquery.  Using the full
                # ``schema.table`` path as a quoted identifier creates a
                # mismatch: the columns reference ``table`` but the alias is
                # ``"schema.table"``, which are different identifiers.
                alias = exp.TableAlias(this=exp.Identifier(this=node.name, quoted=True))

            node.set("alias", None)
            node = exp.Subquery(
                this=exp.Select(
                    expressions=[exp.Star()],
                    where=exp.Where(this=predicate),
                    from_=exp.From(this=node.copy()),
                ),
                alias=alias,
            )

        return node


_RLS_TRANSFORMERS: dict[RLSMethod, type[RLSTransformer]] = {
    RLSMethod.AS_PREDICATE: RLSAsPredicateTransformer,
    RLSMethod.AS_SUBQUERY: RLSAsSubqueryTransformer,
}


@dataclass(eq=True, frozen=True)
class Table:
    """
    A fully qualified SQL table conforming to [[catalog.]schema.]table.
    """

    table: str
    schema: str | None = None
    catalog: str | None = None

    def __str__(self) -> str:
        """
        Return the fully qualified SQL table name.

        Should not be used for SQL generation, only for logging and debugging, since the
        quoting is not engine-specific.
        """
        return ".".join(
            urllib.parse.quote(part, safe="").replace(".", "%2E")
            for part in [self.catalog, self.schema, self.table]
            if part
        )

    def __eq__(self, other: Any) -> bool:
        return str(self) == str(other)

    def qualify(
        self,
        *,
        catalog: str | None = None,
        schema: str | None = None,
    ) -> Table:
        """
        Return a new Table with the given schema and/or catalog, if not already set.
        """
        return Table(
            table=self.table,
            schema=self.schema or schema,
            catalog=self.catalog or catalog,
        )


# A table reference in a script (name, schema, catalog), with identifiers
# normalized the way the dialect resolves them and a missing schema or catalog
# filled in from the script's defaults. Used to tell when a later statement
# refers to a table created earlier in the same script.
TableKey = tuple[str, Optional[str], Optional[str]]


@dataclass(eq=True, frozen=True)
class NameDefaults:
    """
    The schema and catalog an unqualified table name resolves to when a script
    runs (e.g. the query's default schema), used to compare table references
    written with and without qualification.
    """

    schema: str | None = None
    catalog: str | None = None


# No default schema or catalog: unqualified names are compared as written.
NO_NAME_DEFAULTS = NameDefaults()


@dataclass(eq=True, frozen=True)
class Partition:
    """
    Partition object, with two attribute keys:
    is_partitioned_table and partition_column,
    used to provide partition information
    Here is an example of an object:
    Partition(is_partitioned_table=True, partition_column=("month", "day"))
    """

    is_partitioned_table: bool
    partition_column: tuple[str, ...] | None = None

    def __str__(self) -> str:
        """
        Return a string representation of the Partition object.
        """
        partition_column_str = (
            ", ".join(map(str, self.partition_column))
            if self.partition_column
            else "None"
        )
        return (
            f"Partition(is_partitioned_table={self.is_partitioned_table}, "
            f"partition_column=[{partition_column_str}])"
        )


# To avoid unnecessary parsing/formatting of queries, the statement has the concept of
# an "internal representation", which is the AST of the SQL statement. For most of the
# engines supported by Superset this is `sqlglot.exp.Expression`, but there is a special
# case: KustoKQL uses a different syntax and there are no Python parsers for it, so we
# store the AST as a string (the original query), and manipulate it with regular
# expressions.
InternalRepresentation = TypeVar("InternalRepresentation")

# The base type. This helps type checking the `split_query` method correctly, since each
# derived class has a more specific return type (the class itself). This will no longer
# be needed once Python 3.11 is the lowest version supported. See PEP 673 for more
# information: https://peps.python.org/pep-0673/
TBaseSQLStatement = TypeVar("TBaseSQLStatement")  # pylint: disable=invalid-name


def _match_denylist_entries(
    entries: set[str],
    present_bare: set[str],
    present_qualified: set[str],
    present_by_name: set[str],
) -> set[str]:
    """
    The denylist entries a statement reads.

    :param entries: The entries to check for (case-insensitive)
    :param present_bare: The lower-cased names of the tables read
    :param present_qualified: The lower-cased qualified names of the tables read
    :param present_by_name: The lower-cased names of the tables read from a schema
        that isn't known, which a schema-qualified entry matches by name alone
    :return: The matched entries, in their original denylist form
    """
    found: set[str] = set()
    for entry in entries:
        needle = entry.lower()
        if "." in needle:
            if (
                needle in present_qualified
                or needle.rsplit(".", 1)[1] in present_by_name
            ):
                found.add(entry)
        elif needle in present_bare:
            found.add(entry)
    return found


class _TSQLStatementTokenizer(TSQL.Tokenizer):
    """Tokenize the text after a command head instead of folding it into one token."""

    COMMANDS: set[TokenType] = set()


class BaseSQLStatement(Generic[InternalRepresentation]):
    """
    Base class for SQL statements.

    The class should be instantiated with a string representation of the script and, for
    efficiency reasons, optionally with a pre-parsed AST. This is useful with
    `sqlglot.parse`, which will split a script in multiple already parsed statements.

    The `engine` parameters comes from the `engine` attribute in a Superset DB engine
    spec.
    """

    def __init__(
        self,
        statement: str | None = None,
        engine: str = "base",
        ast: InternalRepresentation | None = None,
    ):
        if ast:
            self._parsed = ast
        elif statement:
            self._parsed = self._parse_statement(statement, engine)
        else:
            raise ValueError("Either statement or ast must be provided")

        self.engine = engine
        self.tables = self._extract_tables_from_statement(self._parsed, self.engine)

    @classmethod
    def split_script(
        cls: type[TBaseSQLStatement],
        script: str,
        engine: str,
    ) -> list[TBaseSQLStatement]:
        """
        Split a script into multiple instantiated statements.

        This is a helper function to split a full SQL script into multiple
        `BaseSQLStatement` instances. It's used by `SQLScript` when instantiating the
        statements within a script.
        """
        raise NotImplementedError()

    @classmethod
    def _parse_statement(
        cls,
        statement: str,
        engine: str,
    ) -> InternalRepresentation:
        """
        Parse a string containing a single SQL statement, and returns the parsed AST.

        Derived classes should not assume that `statement` contains a single statement,
        and MUST explicitly validate that. Since this validation is parser dependent the
        responsibility is left to the children classes.
        """
        raise NotImplementedError()

    @classmethod
    def _extract_tables_from_statement(
        cls,
        parsed: InternalRepresentation,
        engine: str,
    ) -> set[Table]:
        """
        Extract all table references in a given statement.
        """
        raise NotImplementedError()

    def get_write_target_tables(
        self,
        script_created: AbstractSet[TableKey] = frozenset(),
        defaults: NameDefaults = NO_NAME_DEFAULTS,
    ) -> set[Table]:
        """
        Return the existing-object write/DDL target base table(s) of this
        statement.

        This is the object a statement writes to, alters, drops, truncates,
        indexes or replaces (the INSERT / UPDATE / DELETE / MERGE / COPY
        target, the DROP TABLE / DROP VIEW / TRUNCATE / ALTER TABLE / ALTER
        VIEW target, the CREATE INDEX ON-table, and the CREATE OR REPLACE TABLE
        / VIEW target), including the targets of data-modifying statements
        nested in a ``WITH`` clause, which the read-scope extraction behind
        ``tables`` does not yield. A NEW object being created (plain CREATE
        TABLE / CREATE VIEW / CTAS / SELECT ... INTO target, RENAME TO new
        name) is never returned, and neither is the source of a ``CREATE TABLE
        ... LIKE`` (only its structure is copied) or a temporary or session
        object (a ``CREATE TEMP ...`` target, a T-SQL ``#temp`` table or
        ``@table`` variable). Kept separate from ``tables`` so callers can
        apply their own rule to write targets (``raise_for_write_target_access``
        checks them separately from read sources). Defaults to an empty set; statement
        classes whose parser can model a write/DDL target override this.

        :param script_created: Keys (see :meth:`get_created_table_keys`) of the
            tables and views created by earlier statements of the same script;
            a target referring to one of them is not returned
        :param defaults: The schema and catalog an unqualified name resolves to
        """
        return set()

    def get_created_table_keys(
        self,
        script_created: AbstractSet[TableKey] = frozenset(),
        defaults: NameDefaults = NO_NAME_DEFAULTS,
    ) -> set[TableKey]:
        """
        Return the keys of the tables and views this statement creates.

        A key is the table's (name, schema, catalog), with identifiers
        normalized the way the dialect resolves them and a missing schema or
        catalog taken from ``defaults`` (see ``SQLStatement._table_key``). A
        statement yields a key when it is guaranteed to create the object or
        creates a temporary one: any ``CREATE TABLE`` / ``CREATE VIEW`` (CTAS
        and ``CREATE OR REPLACE`` included) except a non-temporary ``... IF NOT
        EXISTS``, which may leave an existing object in place; any temporary
        ``CREATE``; a ``SELECT ... INTO`` target; and the new name of an
        ``ALTER TABLE ... RENAME TO`` whose old name is in ``script_created``.
        Defaults to an empty set.

        :param script_created: Keys of the objects created by earlier
            statements of the same script
        :param defaults: The schema and catalog an unqualified name resolves to
        """
        return set()

    def get_removed_table_keys(
        self,
        defaults: NameDefaults = NO_NAME_DEFAULTS,
    ) -> set[TableKey]:
        """
        Return the keys of the tables and views this statement drops or renames
        away.

        After such a statement the name no longer refers to an object created
        earlier in the script. Defaults to an empty set.

        :param defaults: The schema and catalog an unqualified name resolves to
        """
        return set()

    def keeps_script_objects(self) -> bool:
        """
        Return whether the objects created earlier in the script are still
        known to be the ones their names refer to after this statement.

        A statement that may discard them (``ROLLBACK``, ``DISCARD TEMP``,
        ``COMMIT`` of an ``ON COMMIT DROP`` table) or change how a name
        resolves (``USE``, ``SET search_path``, schema DDL) ends that, so a
        later reference to the same name is checked again. Defaults to
        ``False``, which only ever checks more references.
        """
        return False

    def format(self, comments: bool = True) -> str:
        """
        Format the statement, optionally ommitting comments.
        """
        raise NotImplementedError()

    def get_settings(self) -> dict[str, str | bool]:
        """
        Return any settings set by the statement.

        For example, for this statement:

            sql> SET foo = 'bar';

        The method should return `{"foo": "'bar'"}`. Note the single quotes.
        """
        raise NotImplementedError()

    def is_select(self) -> bool:
        """
        Check if the statement is a `SELECT` statement.
        """
        raise NotImplementedError()

    def is_mutating(self) -> bool:  # noqa: C901
        """
        Check if the statement mutates data (DDL/DML).

        :return: True if the statement mutates data.
        """
        raise NotImplementedError()

    def is_destructive(self) -> bool:
        """
        Check if the statement is destructive DDL (DROP, TRUNCATE, ALTER).

        :return: True if the statement is destructive DDL.
        """
        raise NotImplementedError()

    def get_client_file_transfer_command(self) -> str | None:
        """
        Return the client-side file-transfer command head, if this is one.

        Defaults to ``None``; engines that have such commands override this.

        :return: The uppercased command head (e.g. ``"PUT"``), else ``None``.
        """
        return None

    def optimize(self) -> BaseSQLStatement[InternalRepresentation]:
        """
        Return optimized statement.
        """
        raise NotImplementedError()

    def check_functions_present(self, functions: set[str]) -> bool:
        """
        Check if any of the given functions are present in the script.

        :param functions: List of functions to check for
        :return: True if any of the functions are present
        """
        return bool(self.get_disallowed_functions(functions))

    def get_disallowed_functions(self, functions: set[str]) -> set[str]:
        """
        Return the subset of ``functions`` referenced by this statement.

        :param functions: Set of function names to check for
        :return: The matched entries, in their original denylist form
        """
        raise NotImplementedError()

    def check_tables_present(
        self, tables: set[str], default_schema: str | None = None
    ) -> bool:
        """
        Check if any of the given tables are present in the statement.

        :param tables: Set of table names to check for (case-insensitive)
        :param default_schema: Schema unqualified references resolve to at
            runtime (e.g. the session ``search_path`` / selected schema)
        :return: True if any of the tables are present
        """
        raise NotImplementedError()

    def changes_search_path(self) -> bool:
        """
        Check if the statement changes the session ``search_path``.

        Defaults to ``False``; engines whose statements can rebind unqualified
        schema resolution override this.

        :return: True if the statement changes the session ``search_path``
        """
        return False

    def changes_default_schema(self) -> bool:
        """
        Check if the statement changes the schema used to resolve unqualified
        table names.

        Defaults to ``False``; engines whose statements can rebind unqualified
        schema resolution override this.

        :return: True if the statement rebinds default schema resolution
        """
        return False

    def has_quoted_table_location(self) -> bool:
        """Check whether a table has a quoted catalog or schema identifier."""
        return False

    def is_show_statement(self) -> bool:
        """Check whether this is a SHOW metadata statement."""
        return False

    def get_disallowed_tables(
        self,
        tables: set[str],
        default_schema: str | None = None,
        schema_indeterminate: bool = False,
        catalog_schemas: Mapping[str, str | None] | None = None,
    ) -> set[str]:
        """
        Return the subset of ``tables`` referenced by this statement.

        :param tables: Set of table names to check for (case-insensitive)
        :param default_schema: Schema unqualified references resolve to at
            runtime (e.g. the session ``search_path`` / selected schema)
        :param schema_indeterminate: When True, unqualified references are
            matched against schema-qualified entries too (see
            :meth:`SQLStatement.get_disallowed_tables`)
        :param catalog_schemas: The schema a reference naming a catalog but no
            schema is read from, by lower-cased catalog (see
            :meth:`SQLStatement.get_disallowed_tables`)
        :return: The matched entries, in their original denylist form
        """
        raise NotImplementedError()

    def get_limit_value(self) -> int | None:
        """
        Get the limit value of the statement.
        """
        raise NotImplementedError()

    def cap_limit_value(
        self,
        limit: int,
        method: LimitMethod = LimitMethod.FORCE_LIMIT,
    ) -> None:
        """Apply a row cap without increasing an existing smaller limit."""
        current_limit = self.get_limit_value()
        if current_limit is None or limit < current_limit:
            self.set_limit_value(limit, method)

    def set_limit_value(
        self,
        limit: int,
        method: LimitMethod = LimitMethod.FORCE_LIMIT,
    ) -> None:
        """
        Add a limit to the statement.
        """
        raise NotImplementedError()

    def has_cte(self) -> bool:
        """
        Check if the statement has a CTE.

        :return: True if the statement has a CTE at the top level.
        """
        raise NotImplementedError()

    def as_cte(self, alias: str = "__cte") -> BaseSQLStatement[InternalRepresentation]:
        """
        Rewrite the statement as a CTE.

        :param alias: The alias to use for the CTE.
        :return: A new BaseSQLStatement[InternalRepresentation] with the CTE.
        """
        raise NotImplementedError()

    def as_create_table(
        self,
        table: Table,
        method: CTASMethod,
    ) -> BaseSQLStatement[InternalRepresentation]:
        """
        Rewrite the statement as a `CREATE TABLE AS` statement.

        :param table: The table to create.
        :param method: The method to use for creating the table.
        :return: A new BaseSQLStatement[InternalRepresentation] with the CTE.
        """
        raise NotImplementedError()

    def has_subquery(self) -> bool:
        """
        Check if the statement has a subquery.

        :return: True if the statement has a subquery at the top level.
        """
        raise NotImplementedError()

    def get_select_aliases(self) -> list[str | None]:
        """
        The alias of each expression in this statement's ``SELECT`` list.

        :return: one entry per select expression, ``None`` where unaliased
        """
        raise NotImplementedError()

    def parse_predicate(self, predicate: str) -> InternalRepresentation:
        """
        Parse a predicate string into an AST.

        :param predicate: The predicate to parse.
        :return: The parsed predicate.
        """
        raise NotImplementedError()

    def apply_rls(
        self,
        catalog: str | None,
        schema: str | None,
        predicates: dict[Table, list[InternalRepresentation]],
        method: RLSMethod,
        subquery_predicates: dict[Table, list[InternalRepresentation]] | None = None,
        catalog_schemas: Mapping[str, str | None] | None = None,
    ) -> bool:
        """
        Apply relevant RLS rules to the statement inplace.

        :param catalog: The default catalog for non-qualified table names
        :param schema: The default schema for non-qualified table names
        :param predicates: The rules to apply, by table.
        :param method: The method to use for applying the rules.
        :param subquery_predicates: The rules for tables read inside a sub-query
            (scalar, ``IN`` or ``EXISTS``, correlated or not) or a ``LATERAL``/
            ``CROSS APPLY`` body, which the enclosing query's own predicates don't
            reach. Defaults to ``predicates``.
        :param catalog_schemas: The schema a reference naming a catalog but no
            schema (``catalog..table``) is read from, by lower-cased catalog, or
            ``None`` when the catalog doesn't say. Without it such a reference
            defaults to ``schema``, like any other table.
        :returns: True if any rule was applied, False otherwise.
        """
        raise NotImplementedError()

    def __str__(self) -> str:
        return self.format()


_SELECT_TRAILING_CLAUSES: tuple[str, ...] = (
    "options",
    "settings",
    "format",
    "locks",
    "offset",
    "limit",
    "sort",
    "cluster",
    "distribute",
    "order",
    "windows",
    "qualify",
    "having",
    "group",
    "where",
    "joins",
    "laterals",
    "from",
    "into",
    "expressions",
)


def _get_select_trailing_child(node: exp.Select) -> exp.Expression | None:
    for clause_name in _SELECT_TRAILING_CLAUSES:
        val = node.args.get(clause_name)
        if isinstance(val, list) and val:
            return _find_last_token_node(val[-1])
        if isinstance(val, exp.Expression):
            return _find_last_token_node(val)
    return None


def _find_last_token_node(node: exp.Expression) -> exp.Expression:
    """
    Find the last token/leaf node in SQL generation order to attach trailing comments.

    Avoids optimizer hints (exp.Hint) and non-trailing subtrees to prevent injecting
    trailing comments inside optimizer hint blocks (e.g. /*+ SET_VAR(...) */).
    """
    if isinstance(node, exp.Select):
        if trailing := _get_select_trailing_child(node):
            return trailing

    children: list[exp.Expression] = []
    for k, v in node.args.items():
        if k in ("hint", "comments"):
            continue
        if isinstance(v, exp.Expression):
            children.append(v)
        elif isinstance(v, list):
            children.extend(item for item in v if isinstance(item, exp.Expression))

    if children:
        return _find_last_token_node(children[-1])

    return node


def _collect_sql_statements(
    statements: list[exp.Expression | None],
) -> list[exp.Expression]:
    """Collect real statements and attach comment-only segments in source order."""
    parsed_statements: list[exp.Expression] = []
    leading_comments: list[str] = []
    for statement in statements:
        # Empty statements from consecutive semicolons have no AST.
        if statement is None:
            continue
        # sqlglot represents comment-only segments as Semicolon nodes.
        if isinstance(statement, exp.Semicolon):
            if parsed_statements:
                target = _find_last_token_node(parsed_statements[-1])
                target.add_comments(statement.comments or [])
            else:
                leading_comments.extend(statement.comments or [])
            continue
        if leading_comments:
            statement.comments = leading_comments + (statement.comments or [])
            leading_comments = []
        parsed_statements.append(statement)

    return parsed_statements


# Alternation ordered so a quoted region is consumed whole before either
# comment form can match inside it, keeping a `--` or `/*` that is merely
# part of a literal from truncating the text after it. Each of the two
# regions that scan forward for a closing delimiter -- the dollar-quoted
# literal and the block comment -- needs a trailing "runs to end"
# alternative for the unterminated case: without one the lazy `.*?` rescans
# to end of text from every opener in turn, which is quadratic on input a
# user controls. The unterminated literal stays inside the `literal` group
# so it is preserved rather than blanked, since text a gate would match must
# not disappear.
_COMMENT_RE_TEMPLATE = r"""
      (?P<literal>
          {single_quoted}                       # single-quoted string
        | {double_quoted}                       # double-quoted identifier
        | \$(?P<tag>\w*)\$.*?\$(?P=tag)\$       # dollar-quoted string
        | \$\w*\$.*                             # unterminated: runs to end
      )
    | {line_comment}[^\n]*                      # line comment
    | /\*.*?\*/                                 # block comment
    | /\*.*                                     # unterminated: runs to end
    """


def _quoted_literal_pattern(quote: str, backslash_escapes: bool) -> str:
    """
    Build the pattern matching one quoted region, delimiters included.

    The doubled delimiter (``'it''s'``) always escapes. A backslash only
    escapes on the dialects that say so, and where it does it must be
    recognised: without it the scan ends the literal at the escaped quote of
    ``'it\\'s -- x'``, reads the rest as code, and lets the ``--`` blank out
    text the server actually runs, hiding it from every gate that scans here.

    The alternatives are kept mutually exclusive -- the negated class drops
    the escape character rather than overlapping with it -- so exactly one
    branch can start at any position. An overlapping form would let a run of
    backslashes with no closing quote backtrack exponentially, on text a user
    controls.

    :param quote: The delimiter character
    :param backslash_escapes: Whether a backslash escapes on this dialect
    :return: The pattern for one quoted region
    """
    if backslash_escapes:
        return rf"{quote}(?:[^{quote}\\]|\\.|{quote}{quote})*{quote}"
    return rf"{quote}(?:[^{quote}]|{quote}{quote})*{quote}"


@lru_cache(maxsize=None)
def _comment_re_for(dialect: Dialects | None) -> re.Pattern[str]:
    """
    Return the comment pattern a dialect's raw statement text is lexed with.

    Both rules that vary are read off sqlglot rather than listed here, so a
    dialect cannot be lexed with the wrong one because a list was not kept in
    step: the MySQL family is identified by subclassing (``Doris``,
    ``StarRocks`` and ``SingleStore`` all subclass ``MySQL``, as does this
    repo's own ``Pinot``), and backslash escaping is read off the tokenizer.

    MySQL-family engines only start a comment on ``--`` when whitespace (or
    end of line) follows: ``1--2`` is arithmetic there. Stripping it as a
    comment would delete text the server executes and blind every gate that
    scans this body, so those dialects get the stricter rule.

    An unknown dialect is lexed as if backslashes escape. That direction is
    the safe one: treating an escape that is not one only ever folds more
    text into a literal, which is preserved and still scanned, while missing
    a real escape blanks executable text.

    Cached because the answer depends only on the dialect, so a script would
    otherwise re-derive it, and instantiate a sqlglot ``Dialect``, per
    statement.

    :param dialect: The statement's sqlglot dialect, or ``None`` when unknown
    :return: The compiled comment pattern
    """
    dialect_cls = Dialect.get_or_raise(dialect) if dialect else None
    backslash_escapes = (
        dialect_cls is None or "\\" in dialect_cls.tokenizer_class.STRING_ESCAPES
    )
    line_comment = r"--(?=[ \t\r\n]|$)" if isinstance(dialect_cls, MySQL) else "--"
    return re.compile(
        _COMMENT_RE_TEMPLATE.format(
            single_quoted=_quoted_literal_pattern("'", backslash_escapes),
            double_quoted=_quoted_literal_pattern('"', backslash_escapes),
            line_comment=line_comment,
        ),
        re.DOTALL | re.VERBOSE,
    )


def find_unmatched_parenthesis(sql: str, engine: str) -> int | None:
    """
    Locate an unmatched parenthesis, ignoring quoted text and comments.

    :param sql: The SQL text to scan
    :param engine: The engine whose dialect tokenizes the text
    :return: The 1-based position of the first unmatched closing parenthesis,
        or of the innermost unclosed opening one; ``None`` when they balance
        or the text cannot be tokenized (so the parser can explain it)
    """
    try:
        tokens = sqlglot.tokenize(sql, read=SQLGLOT_DIALECTS.get(engine))
    except sqlglot.errors.TokenError:
        return None
    openings: list[int] = []
    for token in tokens:
        if token.token_type == TokenType.L_PAREN:
            openings.append(token.start + 1)
        elif token.token_type == TokenType.R_PAREN:
            if not openings:
                return token.start + 1
            openings.pop()
    return openings[-1] if openings else None


# Oracle 11g and older cap identifiers at 30 bytes.
ORACLE_LEGACY_MAX_IDENTIFIER_LENGTH = 30


def _oracle_output_identifier(projection: exp.Expression) -> exp.Identifier | None:
    """
    Return the identifier naming a projected column, if it has one.
    """
    if isinstance(projection, exp.Alias):
        identifier = projection.args.get("alias")
    elif isinstance(projection, exp.Column):
        identifier = projection.this
    else:
        return None
    return identifier if isinstance(identifier, exp.Identifier) else None


def _oracle_name_key(identifier: exp.Identifier) -> str:
    """
    Return the name Oracle compares, since unquoted names are case-insensitive.
    """
    return identifier.name if identifier.quoted else identifier.name.upper()


def _unique_oracle_alias(identifier: exp.Identifier, taken: set[str]) -> exp.Identifier:
    """
    Return a `_2`, `_3`, ... variant of the identifier that isn't taken yet.

    The limit is in bytes, so a multibyte name is cut on a character boundary.
    """
    suffix = 2
    while True:
        tail = f"_{suffix}"
        budget = ORACLE_LEGACY_MAX_IDENTIFIER_LENGTH - len(tail)
        stem = identifier.name.encode()[:budget].decode(errors="ignore")
        alias = exp.to_identifier(stem + tail, quoted=identifier.quoted)
        if _oracle_name_key(alias) not in taken:
            return alias
        suffix += 1


def _deduplicate_oracle_output_names(query: exp.Expression) -> None:
    """
    Rename repeated output columns so the query can be wrapped on Oracle.

    Before 12c the row limit wraps the query in `SELECT * FROM (<query>) WHERE
    ROWNUM <= n`, and Oracle 11g rejects that wrapper when the query returns two
    columns with the same name, as in `SELECT a.id, b.id FROM a JOIN b ...`, with
    "ORA-00918: column ambiguously defined". The second and later copies get a
    `_2`, `_3`, ... suffix instead. A set operation takes its column names from
    its leftmost query, so that is the one renamed, and parentheses around the
    query are looked through.

    Two shapes are left as they are and still fail with ORA-00918 once wrapped:
    qualified stars such as `a.*, b.*` or `a.*, b.id`, whose names aren't known
    without the schema (a bare `*` over a join works), and a repeated expression
    without an alias, such as `SELECT 1 + 1, 1 + 1`, which Oracle names after its
    text. Neither ran before 12c without this rewrite either, since `FETCH FIRST`
    fails there, and listing the columns with aliases avoids both.
    """
    while isinstance(query, (exp.SetOperation, exp.Subquery)):
        query = query.this
    if not isinstance(query, exp.Select):
        return

    identifiers = [_oracle_output_identifier(p) for p in query.expressions]
    taken = {_oracle_name_key(identifier) for identifier in identifiers if identifier}
    seen: set[str] = set()
    for projection, identifier in zip(query.expressions, identifiers, strict=True):
        if identifier is None:
            continue
        if _oracle_name_key(identifier) not in seen:
            seen.add(_oracle_name_key(identifier))
            continue

        alias = _unique_oracle_alias(identifier, taken)
        taken.add(_oracle_name_key(alias))
        if isinstance(projection, exp.Alias):
            projection.set("alias", alias)
        else:
            projection.replace(exp.alias_(projection.copy(), alias))


def _oracle_wrap_may_reject_output_names(query: exp.Expression) -> bool:
    """
    Whether wrapping may still hit ORA-00918 after renaming repeated names.

    Qualified stars hide their output names behind the schema, and a repeated
    unaliased expression is named after its text, so neither can be made
    unique by `_deduplicate_oracle_output_names`. A bare `*` is left alone:
    Oracle accepts it over a join.
    """
    while isinstance(query, (exp.SetOperation, exp.Subquery)):
        query = query.this
    if not isinstance(query, exp.Select):
        return False

    projections = query.expressions
    if (
        any(
            isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star)
            for projection in projections
        )
        and len(projections) > 1
    ):
        return True

    unnamed = [
        projection.sql(dialect="oracle").upper()
        for projection in projections
        if _oracle_output_identifier(projection) is None
        and not isinstance(projection, exp.Star)
    ]
    return len(unnamed) != len(set(unnamed))


def _strip_db_link(name: str) -> str:
    """Drop an Oracle database-link suffix (``REQUEST@lnk`` -> ``REQUEST``)."""
    return name.split("@", 1)[0]


# The arguments of a FROM item that is only a name with an optional alias.
_NAME_ARGS: frozenset[str] = frozenset({"this", "alias"})


def _is_snowflake_qualified_nextval(column: exp.Column) -> bool:
    """Whether a column is a qualified, unquoted ``NEXTVAL``."""
    return bool(
        column.table
        and column.name.upper() == "NEXTVAL"
        and not column.this.args.get("quoted")
    )


def _is_snowflake_nextval_column(column: exp.Column, scope: Scope | None) -> bool:
    """
    Whether ``<qualifier>.nextval`` is a column of a subquery or CTE.

    That holds when the qualifier is a single name that the column's own query
    selects from, and that source is a plain subquery or CTE whose select list
    returns a column named NEXTVAL. Anything else -- a longer qualifier, a
    table, a source whose columns are renamed, pivoted, pattern-matched or
    come from ``*``, a reference to an outer query -- is left as a sequence
    reference.

    Names are compared as written, so the statement's identifiers have to be
    normalized the way Snowflake resolves them first.

    :param column: An unquoted, qualified column named NEXTVAL
    :param scope: The scope of the query the column is written in, if known
    :return: True if the column is known to be an ordinary column
    """
    if (
        scope is None
        or len(column.parts) != 2
        or scope.expression.args.get("match")
        or column.table not in scope.selected_sources
    ):
        return False

    # The node is the table reference for a CTE, and the inner query for a
    # subquery, whose alias is on the parent.
    node, source = scope.selected_sources[column.table]
    holder = node if isinstance(node, exp.Table) else node.parent
    if (
        not isinstance(source, Scope)
        or not isinstance(holder, (exp.Table, exp.Subquery))
        # Only a name and an alias: `t(a)`, PIVOT, UNPIVOT, a sample or a
        # longer name can change which columns the source returns.
        or any(value for key, value in holder.args.items() if key not in _NAME_ARGS)
        or holder.alias_column_names
    ):
        return False

    definition = source.expression.parent
    if isinstance(holder, exp.Subquery):
        if definition is not holder:
            return False
    elif not (
        # A CTE defined once, without a column list, that the reference names
        # with a plain name; a recursive CTE's reference to itself is left
        # alone.
        isinstance(definition, exp.CTE)
        and isinstance(holder.this, exp.Identifier)
        and not definition.alias_column_names
        and holder.name == definition.alias
        and isinstance(definition.parent, exp.With)
        and [cte.alias for cte in definition.parent.expressions].count(holder.name) == 1
    ):
        return False

    return any(
        isinstance(select, (exp.Alias, exp.Column))
        and select.alias_or_name == "NEXTVAL"
        for select in source.expression.selects
    )


def _is_dotted_call(function: exp.Expression) -> bool:
    """Whether ``function`` is the call at the right end of an ``exp.Dot`` chain."""
    parent = function.parent
    return isinstance(parent, exp.Dot) and parent.expression is function


def _call_path(node: exp.Expression) -> list[str]:
    """
    Return the upper-cased dotted path of a call, e.g. ``["SYS", "UTL_HTTP",
    "REQUEST"]``.

    The parser folds an Oracle database link (``REQUEST@lnk.example.com``) into
    the chain, so the path is cut at the first part carrying ``@``.
    """
    parts = node.flatten() if isinstance(node, exp.Dot) else node.parts
    names: list[str] = []
    for part in parts:
        names.append(_strip_db_link(part.name).upper())
        if "@" in part.name:
            break
    return names


def _flatten_and(condition: exp.Expression) -> list[exp.Expression]:
    """
    Return the leaves of a chain of `AND`s, looking through parentheses.

    `exp.And.flatten()` only unwraps a left- or right-leaning chain of plain
    `AND`s; a nested `AND` grouped in parentheses, as in `x AND (y AND z)`,
    comes back as a single `And` leaf rather than its own `y` and `z` leaves.
    This walks an explicit stack instead, so a condition `AND`-ed together with
    others stays found regardless of how it is grouped, and a long chain of
    predicates cannot hit the recursion limit.
    """
    leaves: list[exp.Expression] = []
    stack = [condition]
    while stack:
        node = stack.pop().unnest()
        if isinstance(node, exp.And):
            stack.append(node.expression)
            stack.append(node.this)
        else:
            leaves.append(node)
    return leaves


# Tokens that end a projection once all of its own tokens have been passed: the
# separator before the next one, a parenthesis closing around the select list,
# or the clause after it.
_PROJECTION_BOUNDARIES = {
    TokenType.COMMA,
    TokenType.R_PAREN,
    TokenType.FROM,
    TokenType.WHERE,
    TokenType.GROUP_BY,
    TokenType.HAVING,
    TokenType.ORDER_BY,
    TokenType.LIMIT,
    TokenType.OFFSET,
    TokenType.FETCH,
    TokenType.UNION,
    TokenType.INTERSECT,
    TokenType.EXCEPT,
    TokenType.WINDOW,
    TokenType.QUALIFY,
    TokenType.INTO,
    TokenType.SEMICOLON,
}


def _leading_depth(tokens: list[Token], index: int, is_subquery: bool) -> int:
    """
    Count the parentheses a projection opens before its first positioned token.

    Those directly before it belong to the projection, and so does the
    ``(SELECT [DISTINCT]`` opening a scalar subquery, whose keywords carry no
    position of their own.
    """
    depth = 0
    for token in reversed(tokens[:index]):
        if token.token_type == TokenType.L_PAREN:
            depth += 1
        elif not (
            is_subquery
            and token.token_type
            in (TokenType.SELECT, TokenType.DISTINCT, TokenType.ALL)
        ):
            break
    return depth


def _projection_end(tokens: list[Token], projection: exp.Expression) -> int | None:
    """
    Return the offset just past a projection in the text it was parsed from, or
    None when its tokens can't be located.

    The projection starts at its first positioned token (see ``_leading_depth``).
    It ends before the comma that separates it from the next projection, before
    the clause that follows the select list, or before a closing parenthesis it
    didn't open, whichever comes first once all of its own positioned tokens
    have been passed.
    """
    positioned = [node.meta for node in projection.walk() if "start" in node.meta]
    if not positioned:
        return None
    first = min(meta["start"] for meta in positioned)
    last = max(meta["end"] for meta in positioned)
    index = next((i for i, token in enumerate(tokens) if token.start == first), None)
    if index is None:
        return None

    is_subquery = isinstance(projection, exp.Subquery) or isinstance(
        projection.unnest(), (exp.Subquery, exp.Select, exp.Exists)
    )
    depth = _leading_depth(tokens, index, is_subquery)
    end: int | None = None
    for token in tokens[index:]:
        token_type = token.token_type
        if depth == 0 and token.start > last and token_type in _PROJECTION_BOUNDARIES:
            break
        if token_type == TokenType.L_PAREN:
            depth += 1
        elif token_type == TokenType.R_PAREN:
            if depth == 0:
                return None
            depth -= 1
        end = token.end + 1
    return end if depth == 0 else None


class SQLStatement(BaseSQLStatement[exp.Expression]):
    """
    A SQL statement.

    This class is used for all engines with dialects that can be parsed using sqlglot.
    """

    # Function names that mutate server-side state but appear in the AST as
    # plain function calls inside a non-mutating wrapper. Used by
    # ``is_mutating()`` to classify e.g. PostgreSQL large-object writers.
    # Names are uppercased for comparison.
    _MUTATING_FUNCTION_NAMES: frozenset[str] = frozenset(
        {
            "LO_FROM_BYTEA",
            "LO_EXPORT",
            "LO_IMPORT",
            "LO_PUT",
            "LO_CREATE",
            "LO_CREAT",
            "LOWRITE",
            "LO_TRUNCATE",
            "LO_TRUNCATE64",
            "LO_UNLINK",
            # PostgreSQL sequence mutators. `SELECT setval('seq', N)` and
            # `SELECT nextval('seq')` look like reads but change sequence state
            # for every subsequent caller. (`currval` only reads the session's
            # last value, so it is intentionally not listed.)
            "SETVAL",
            "NEXTVAL",
            # dblink functions open a separate connection and auto-commit,
            # so writes persist even when the outer transaction is read-only.
            "DBLINK",
            "DBLINK_EXEC",
            "DBLINK_CONNECT",
            "DBLINK_CONNECT_U",
            "DBLINK_SEND_QUERY",
            # PostgreSQL state-mutating functions callable via SELECT
            "PG_CANCEL_BACKEND",
            "PG_RELOAD_CONF",
            "PG_ROTATE_LOGFILE",
            "PG_STAT_RESET",
            "PG_SWITCH_WAL",
            "PG_LOGICAL_EMIT_MESSAGE",
            "PG_CREATE_RESTORE_POINT",
            "PG_DROP_REPLICATION_SLOT",
            # pg_terminate_backend forcibly ends another session (same admin
            # class as pg_cancel_backend, which cancels its current query).
            "PG_TERMINATE_BACKEND",
            # Advisory-lock functions acquire or release a server-side lock that
            # outlives the statement and is visible to every other session, so
            # the call changes shared state even though it reads like a boolean
            # probe. The session-level forms hold until explicitly released (or
            # the session ends); the pg_try_* forms differ only in returning
            # instead of waiting; the _xact_ forms scope the lock to the current
            # transaction. _shared takes the lock in shared mode.
            "PG_ADVISORY_LOCK",
            "PG_ADVISORY_LOCK_SHARED",
            "PG_ADVISORY_UNLOCK",
            "PG_ADVISORY_UNLOCK_SHARED",
            "PG_ADVISORY_UNLOCK_ALL",
            "PG_ADVISORY_XACT_LOCK",
            "PG_ADVISORY_XACT_LOCK_SHARED",
            "PG_TRY_ADVISORY_LOCK",
            "PG_TRY_ADVISORY_LOCK_SHARED",
            "PG_TRY_ADVISORY_XACT_LOCK",
            "PG_TRY_ADVISORY_XACT_LOCK_SHARED",
            # pg_notify sends a notification that every session LISTENing on the
            # channel observes, so the call changes shared state even though it
            # reads like a SELECT.
            "PG_NOTIFY",
        }
    )

    # Opaque ``exp.Command`` heads whose body is another statement kept as
    # unparsed text, rather than server state the head keyword fully
    # describes (as in ``VACUUM`` or ``REFRESH``). Anything the nested body
    # does is invisible to node-type matching, so checks that inspect the
    # tree have to fall back to the raw text for these. Procedural bodies
    # are not SQL and cannot be re-parsed, unlike an ``EXPLAIN`` tail, which
    # is handled by ``_explain_analyze_body`` instead.
    _NESTED_BODY_COMMAND_NAMES: frozenset[str] = frozenset(
        {
            "DO",  # PL/pgSQL anonymous block
            "PREPARE",  # PREPARE u AS UPDATE ... ; EXECUTE u
            "EXECUTE",  # body is the prepared statement
            "EXEC",  # MSSQL spelling of EXECUTE
            "CALL",  # procedure body
        }
    )

    # Constructs that sqlglot represents as an opaque ``exp.Command`` (no
    # structured AST) and that can mutate server state. Every nested-body
    # head is included, since a statement carried as text is conservatively
    # assumed to mutate. The head keywords are not engine-specific (MySQL
    # ``CALL`` / ``LOAD DATA INFILE`` and MSSQL ``EXEC`` reach the same
    # ``exp.Command`` fallback as their PostgreSQL counterparts), so
    # ``is_mutating()`` applies this list for every dialect.
    _MUTATING_COMMAND_NAMES: frozenset[str] = _NESTED_BODY_COMMAND_NAMES | frozenset(
        {
            "COPY",  # server-side file ingest into a table
            "GRANT",
            "REVOKE",
            "REFRESH",  # REFRESH MATERIALIZED VIEW
            "REINDEX",
            "VACUUM",
            # StarRocks/MySQL-family admin and job-control commands that
            # sqlglot has no structured node for, so every form always falls
            # back to an opaque exp.Command with one of these heads:
            # ADMIN SET/REPAIR/CHECK/SKIP, BACKUP/RESTORE SNAPSHOT,
            # CANCEL BACKUP/RESTORE/LOAD/EXPORT/ALTER TABLE/REFRESH/DECOMMISSION/REPAIR,
            # EXPORT TABLE, SUBMIT TASK, PAUSE/RESUME/STOP ROUTINE LOAD, and
            # RECOVER TABLE/PARTITION/DATABASE.
            "ADMIN",
            "BACKUP",
            "RESTORE",
            "CANCEL",
            "EXPORT",
            "SUBMIT",
            "PAUSE",
            "RESUME",
            "STOP",
            "RECOVER",
            # StarRocks blacklist management (ADD/DELETE SQLBLACKLIST,
            # ADD/DELETE BACKEND|COMPUTE NODE BLACKLIST) is the only case
            # that reaches this opaque-Command path with an ADD/DELETE head;
            # ordinary ALTER TABLE ADD ... and the DML DELETE statement
            # always parse into their own structured node instead.
            "ADD",
            "DELETE",
            # DDL head-tokens that sqlglot falls back to exp.Command for
            # whenever the body uses syntax it does not model
            # (CREATE EXTENSION/FUNCTION...LANGUAGE C/PUBLICATION/etc.,
            # ALTER ROLE/SYSTEM/..., DROP EXTENSION/RULE/...). Well-formed
            # CREATE TABLE/ALTER TABLE/DROP TABLE are already caught by the
            # node-type tuple; these entries close the fallback path.
            "CREATE",
            "ALTER",
            "DROP",
            # MySQL LOAD DATA INFILE ingests server files into a table;
            # PostgreSQL LOAD '/path/lib.so' dlopens a shared library.
            "LOAD",
            # MySQL REPLACE INTO is destructive DML and RENAME TABLE is DDL;
            # both fall back to an opaque exp.Command with these heads (no
            # structured node), and neither has a read-only form.
            "REPLACE",
            "RENAME",
            # Table-level writes that sqlglot only models for some of their
            # forms; the rest fall back to an opaque exp.Command with these
            # heads, e.g. Oracle `TRUNCATE TABLE t DROP STORAGE`, ClickHouse
            # `TRUNCATE ALL TABLES FROM db`, `EXCHANGE TABLES a AND b`,
            # `ATTACH TABLE t` and `OPTIMIZE TABLE t FINAL DEDUPLICATE`,
            # MySQL `OPTIMIZE TABLE t` and Hive/Spark `MSCK REPAIR TABLE t`.
            # DETACH, UNDROP and PURGE have no Command form in the pinned
            # sqlglot: ClickHouse `DETACH TABLE t` is exp.Detach and Snowflake
            # `UNDROP TABLE t` is exp.Undrop (both in the node-type tuple),
            # while ClickHouse `UNDROP TABLE t` and Oracle `PURGE TABLE t`
            # fail to parse. Their entries cover a release that falls back to
            # a Command for them. None has a read-only form.
            "TRUNCATE",
            "EXCHANGE",
            "ATTACH",
            "DETACH",
            "OPTIMIZE",
            "UNDROP",
            "PURGE",
            "MSCK",
            # MySQL `LOCK TABLES t WRITE` / `UNLOCK TABLES` take and release
            # table locks that hold until released or the session ends.
            "LOCK",
            "UNLOCK",
            # Redshift/Athena `UNLOAD (...) TO 's3://...'` writes query results
            # to object storage, the counterpart of `COPY ... TO`.
            "UNLOAD",
            # Teradata `COLLECT STATISTICS` / `COLLECT STATS` writes optimizer
            # statistics, like ANALYZE. (Teradata `COMMENT` is handled in
            # is_mutating(), since one of its forms is a read.)
            "COLLECT",
            # Keyword-only session and server commands. Older sqlglot parsed
            # them as a bare column or alias, which is_mutating() treats as a
            # command; newer releases fall back to an opaque exp.Command, so
            # the head has to be listed. `LISTEN`/`NOTIFY`/`UNLISTEN` change
            # notification state shared across sessions, `DISCARD` resets
            # session state, and `DEALLOCATE` drops a prepared statement or
            # cursor.
            "LISTEN",
            "NOTIFY",
            "UNLISTEN",
            "DISCARD",
            "DEALLOCATE",
            # NOTE: `SHOW` is intentionally NOT included. It is a read (mutates
            # nothing), so classifying it as mutating would be wrong for every
            # is_mutating()/has_mutation() consumer (the commit decision, the
            # "only SELECT allowed" validators, limit handling), not just the
            # read-only gate. Gating information-disclosure reads such as
            # `SHOW server_version` belongs in a denylist (DISALLOWED_SQL_FUNCTIONS
            # already blocks version()/pg_read_file), not in the mutation check.
        }
    )

    # A string literal, or an AS/IS clause, in the body of an unparsed COMMENT.
    _COMMENT_WRITE_RE = re.compile(r"'|\b(?:AS|IS)\b", re.IGNORECASE)
    # Double-quoted identifiers and comments, removed first so their contents
    # can't match.
    _COMMENT_IGNORED_TEXT_RE = re.compile(
        r'"(?:[^"]|"")*"|/\*.*?\*/|--[^\n]*', re.DOTALL
    )

    # Stage file-management heads: ``PUT``/``GET`` move files between the host
    # running the query and a stage, so they do host file I/O; ``REMOVE`` and
    # its ``RM`` alias delete files within the stage. None read or write table
    # data. This is Snowflake syntax but is matched on every dialect, since the
    # heads are not valid statements elsewhere: a global list cannot reject a
    # real query, while scoping it to one dialect would let Snowflake-compatible
    # engines through.
    _CLIENT_FILE_TRANSFER_COMMAND_NAMES: frozenset[str] = frozenset(
        {"PUT", "GET", "REMOVE", "RM"}
    )

    # The same heads inside a nested body, which cannot be re-parsed and so is
    # matched on raw text. A stage (``@``) or a ``file://`` URL has to follow
    # the head, since these words are ordinary identifiers elsewhere and a bare
    # keyword match would flag a body merely selecting a column named
    # ``remove``. A run of quotes is skipped rather than exactly one: a body
    # nested inside a string literal carries its own quotes doubled
    # (``EXECUTE IMMEDIATE 'PUT ''file://...'''``).
    _CLIENT_FILE_TRANSFER_NESTED_BODY_RE = re.compile(
        rf"\b({'|'.join(sorted(_CLIENT_FILE_TRANSFER_COMMAND_NAMES))})"
        r"""\s+['"]*(?:@|file://)""",
        re.IGNORECASE,
    )

    # Opening delimiter of a dollar-quoted region, e.g. `$$` or `$tag$`.
    _DOLLAR_QUOTE_OPEN_RE = re.compile(r"\$\w*\$")

    # A literal nests once per level of dynamic-SQL indirection (an
    # `EXECUTE IMMEDIATE` inside an `EXECUTE IMMEDIATE`), so a handful covers
    # every form that actually executes. The bound is what stops a body of
    # deeply nested `$tag$` regions, whose nesting a user controls, from
    # recursing once per level and exhausting the stack; past it the text is
    # left as found, which keeps it visible to the gates rather than removed.
    _MAX_LITERAL_NESTING = 32

    # Command-fallback heads that are only mutating on dialects where the
    # structured form (`exp.Set`) is reserved for benign session variables,
    # so the opaque-Command fallback is reached exclusively by the dangerous
    # forms. On PostgreSQL that's SET ROLE / SET SESSION AUTHORIZATION /
    # RESET ROLE (`SET search_path = ...` parses as exp.Set and never reaches
    # here). On StarRocks (and MySQL, which shares the same parser) it's SET
    # PASSWORD FOR .../SET ROLE/SET DEFAULT ROLE/SET DEFAULT STORAGE VOLUME
    # -- every ordinary `SET var = value` there also parses as exp.Set, so
    # widening this dialect-by-dialect is safe: it only ever matches forms
    # sqlglot couldn't model as a session variable in the first place.
    _SET_RESET_COMMAND_NAMES: frozenset[str] = frozenset(
        {
            "SET",
            "RESET",  # RESET ROLE / RESET ALL reverts SET; same class as SET
        }
    )
    _SET_RESET_MUTATING_DIALECTS: frozenset[Dialects] = frozenset(
        {
            Dialects.POSTGRES,
            Dialects.STARROCKS,
            # MySQL shares StarRocks' parser: ordinary `SET var = value` parses
            # as exp.Set, so the opaque-Command fallback is reached only by the
            # dangerous forms (SET PASSWORD FOR .../SET ROLE).
            Dialects.MYSQL,
        }
    )

    # Dialects where `SELECT ... INTO target` is native CTAS: it creates a
    # table whatever the target looks like, so every `INTO` is mutating there.
    _SELECT_INTO_CTAS_DIALECTS: frozenset[Dialects] = frozenset(
        {
            Dialects.POSTGRES,
            Dialects.REDSHIFT,
            Dialects.TSQL,
        }
    )

    # Dialects with no `SELECT ... INTO` of their own, variable targets
    # included, whose generator regenerates every `INTO` as
    # `CREATE TABLE ... AS SELECT` (Athena's delegates to the Hive and Trino
    # generators). Every `INTO` is mutating there too.
    _SELECT_INTO_ALWAYS_REGENERATED_DIALECTS: frozenset[Dialects] = frozenset(
        {
            Dialects.ATHENA,
        }
    )

    # Dialects where `SELECT ... INTO target` only ever assigns into a variable
    # and is sent as written. Oracle `SELECT col INTO v FROM t` is PL/SQL
    # variable assignment, and Db2 and SAP HANA `SELECT ... INTO` assign host,
    # global or SQLScript variables; none of them creates a table. Every other
    # dialect either supports `SELECT ... INTO new_table` natively or has the
    # statement regenerated as `CREATE TABLE ... AS SELECT`, so an `INTO` that
    # doesn't name a variable is mutating there.
    _SELECT_INTO_VARIABLE_ONLY_DIALECTS: frozenset[Dialects | type[Dialect]] = (
        frozenset(
            {
                Dialects.ORACLE,
                DB2,
                Hana,
            }
        )
    )

    # Dialects where a standalone `END [TRANSACTION | WORK]` is COMMIT.
    _END_COMMITS_DIALECTS: frozenset[Dialects | type[Dialect]] = frozenset(
        {
            Dialects.POSTGRES,
            Dialects.REDSHIFT,
            Dialects.MATERIALIZE,
            Dialects.RISINGWAVE,
            Dialects.SQLITE,
            Dialects.DUCKDB,
            Vertica,
        }
    )

    # Functions that change server-side state when selected: they take or
    # release locks shared with other sessions, cancel queries or transactions,
    # control tasks and pipes, write log, trace or event records, or change
    # references, per dialect (the PostgreSQL ones are in
    # _MUTATING_FUNCTION_NAMES). Names are uppercased for comparison.
    _DIALECT_MUTATING_FUNCTION_NAMES: dict[Dialects, frozenset[str]] = {
        Dialects.MYSQL: frozenset({"GET_LOCK", "RELEASE_LOCK", "RELEASE_ALL_LOCKS"}),
        Dialects.SNOWFLAKE: frozenset(
            {
                "SYSTEM$CANCEL_QUERY",
                "SYSTEM$ABORT_SESSION",
                "SYSTEM$CANCEL_ALL_QUERIES",
                "SYSTEM$ABORT_TRANSACTION",
                # Task and pipe control.
                "SYSTEM$PIPE_FORCE_RESUME",
                "SYSTEM$USER_TASK_CANCEL_ONGOING_EXECUTIONS",
                "SYSTEM$TASK_DEPENDENTS_ENABLE",
                "SYSTEM$CANCEL_TASK_GRAPH",
                "SYSTEM$SNOWPIPE_STREAMING_UPDATE_CHANNEL_OFFSET_TOKEN",
                "SYSTEM$PIPE_REBINDING_WITH_NOTIFICATION_CHANNEL",
                "SYSTEM$INGEST_REBIND_PIPE",
                "SYSTEM$CONVERT_PIPES_SQS_TO_SNS",
                # Log, trace and event writes.
                "SYSTEM$LOG",
                "SYSTEM$LOG_TRACE",
                "SYSTEM$LOG_DEBUG",
                "SYSTEM$LOG_INFO",
                "SYSTEM$LOG_WARN",
                "SYSTEM$LOG_ERROR",
                "SYSTEM$LOG_FATAL",
                "SYSTEM$ADD_EVENT",
                "SYSTEM$SET_RETURN_VALUE",
                "SYSTEM$SET_SPAN_ATTRIBUTES",
                "SYSTEM$REPORT_HEALTH_STATUS",
                "SYSTEM$CREATE_BILLING_EVENT",
                "SYSTEM$CREATE_BILLING_EVENTS",
                # Native app references.
                "SYSTEM$ADD_REFERENCE",
                "SYSTEM$REMOVE_REFERENCE",
                "SYSTEM$REMOVE_ALL_REFERENCES",
                "SYSTEM$SET_REFERENCE",
                # `TABLE(GETNEXTVAL(seq))` advances the sequence.
                "GETNEXTVAL",
            }
        ),
    }

    # MySQL `START ...` modes that start replication rather than a transaction.
    _REPLICATION_START_MODES: frozenset[str] = frozenset(
        {"REPLICA", "SLAVE", "GROUP_REPLICATION"}
    )

    # `SET` scopes that change a system variable server-wide (and, for the
    # PERSIST forms, in the persisted server configuration) rather than for
    # the session.
    _SERVER_SET_SCOPES: frozenset[str] = frozenset(
        {"GLOBAL", "PERSIST", "PERSIST_ONLY"}
    )

    # Session variables whose change affects more than the session's own
    # results: `sql_log_bin` turns binary logging of its writes off.
    _MUTATING_SESSION_VARIABLES: frozenset[str] = frozenset({"SQL_LOG_BIN"})

    @classmethod
    def _is_server_scoped_set_item(cls, set_item: exp.Expression) -> bool:
        """
        Check whether one `SET` assignment changes server-wide state.

        Covers `SET GLOBAL v = x`, `SET PERSIST v = x`, `SET PERSIST_ONLY v = x`,
        their `@@global.v` / `@@persist.v` / `@@persist_only.v` spellings,
        `SET GLOBAL TRANSACTION ...`, and assignments to `sql_log_bin` at any
        scope.

        :param set_item: An item of an `exp.Set`
        :return: True if the assignment changes server-wide state
        """
        # `SET GLOBAL TRANSACTION ...` sets the default for every new session.
        if set_item.args.get("global_"):
            return True
        assignment = set_item.this
        if not isinstance(assignment, exp.EQ):
            return False
        target = assignment.this
        scope = (
            target.args.get("kind")
            if isinstance(target, exp.SessionParameter)
            else set_item.args.get("kind")
        )
        return str(scope or "").upper() in cls._SERVER_SET_SCOPES or (
            isinstance(target, (exp.Column, exp.SessionParameter))
            and target.name.upper() in cls._MUTATING_SESSION_VARIABLES
        )

    def count_select_expressions(self) -> int:
        """
        How many expressions this statement's ``SELECT`` list holds.

        A caller that wraps a user-supplied fragment in ``SELECT <fragment>``
        parses successfully whether the fragment is one expression or a
        comma-separated list, and the two are not interchangeable: the second
        returns more columns than the caller asked for. Returns 0 for anything
        that is not a ``SELECT``.
        """
        if not isinstance(self._parsed, exp.Select):
            return 0
        return len(self._parsed.expressions)

    def has_same_projection(self, other: SQLStatement) -> bool:
        """
        Whether both statements select one structurally equal expression.

        Redundant parentheses, letter case, whitespace and comments do not
        count as differences, so a caller can recognize a known expression
        however it was typed.
        """
        projections = [
            statement._parsed.expressions[0].unnest()
            for statement in (self, other)
            if isinstance(statement._parsed, exp.Select)
            and len(statement._parsed.expressions) == 1
        ]
        return len(projections) == 2 and projections[0] == projections[1]

    def is_bare_select_expression(self) -> bool:
        """
        Whether this is ``SELECT <one expression>`` and nothing else.

        `count_select_expressions` counts only the projection, so
        ``SELECT secret FROM vault`` holds one expression and satisfies it. A
        caller that splices a user-supplied fragment into a larger statement as
        *text* needs the stronger claim: no FROM, no WHERE, no GROUP BY, no
        clause of any kind -- otherwise whatever the caller appends after the
        fragment lands inside the fragment's own syntax instead of its own.

        Stated as "no populated argument other than the projection" rather than
        as a denylist of clause names, so a sqlglot release or a dialect that
        introduces a clause this does not know about fails closed.

        This says nothing about sub-queries, which live *inside* the projection:
        callers that care need `has_subquery` as well.
        """
        if not isinstance(self._parsed, exp.Select):
            return False
        if len(self._parsed.expressions) != 1:
            return False
        return not self.get_clause_names()

    def get_clause_names(self) -> set[str]:
        """
        Which clauses other than the projection this ``SELECT`` populates.

        `is_bare_select_expression` answers "none of them", which is too strong
        for a caller that assembles a statement with a FROM clause of its own
        and needs to know that nothing *else* came along with it.

        Reported as the set that is present rather than as a denylist of clause
        names, for the same reason: a sqlglot release or a dialect introducing a
        clause this does not know about shows up in the answer instead of being
        silently permitted.

        Returns an empty set for anything that is not a ``SELECT``, which such a
        caller has to reject on other grounds anyway.

        Trailing underscores are stripped, because sqlglot appends one to the
        names that collide with a Python keyword -- its FROM clause is
        ``from_``. Callers should not have to know that, nor track it across
        sqlglot releases.

        :return: clause names, e.g. ``{"from", "where"}``
        """
        if not isinstance(self._parsed, exp.Select):
            return set()
        return {
            key.rstrip("_")
            for key, value in self._parsed.args.items()
            if value and key != "expressions"
        }

    def get_from_clause_sql(self) -> str | None:
        """
        This statement's ``FROM`` clause, rendered back to SQL.

        For comparing an assembled statement's FROM against the one its builder
        intended. Both sides are rendered rather than compared as raw text, so
        the comparison does not depend on the whitespace the builder happened to
        use. Identifier case is preserved, as it has to be for an engine that
        treats it as significant.

        :return: the rendered clause, or ``None`` where there is no FROM
        """
        if not isinstance(self._parsed, exp.Select):
            return None
        # ``from_`` is sqlglot's own name for it, the trailing underscore being
        # how it avoids the Python keyword; both are read so that the lookup
        # does not depend on which one a given release uses.
        from_clause = self._parsed.args.get("from_") or self._parsed.args.get("from")
        return from_clause.sql(dialect=self._dialect) if from_clause else None

    def get_select_aliases(self) -> list[str | None]:
        """
        The alias of each expression in this statement's ``SELECT`` list.

        ``None`` where an expression carries no alias. A caller that builds a
        projection per input and reads the results back positionally needs the
        aliases it asked for to have survived -- a comment inside a spliced
        fragment swallows the rest of its line, alias included, and the query
        still returns the right number of columns.

        Returns an empty list for anything that is not a ``SELECT``.

        :return: one entry per select expression, in order
        """
        if not isinstance(self._parsed, exp.Select):
            return []
        return [
            expression.alias if isinstance(expression, exp.Alias) else None
            for expression in self._parsed.expressions
        ]

    def get_select_literal_value(self) -> str | None:
        """
        The string this statement's single projection denotes, if it is one.

        For a caller that rendered a value into SQL text and needs to know that
        the engine reads it back as the same value. Whether the renderer's
        escaping is the escaping the engine honours is a per-engine, and
        sometimes per-session, property; parsing the rendered text in the
        engine's own dialect answers it rather than assuming it.

        ``None`` where the projection is anything but exactly one string
        literal -- a value that broke out of its quotes parses as a
        concatenation, a function call or a syntax error, and none of those is
        the value the caller rendered.

        An alias is not part of what the projection denotes, so one is read
        through: ``SELECT 'a' AS v0`` answers ``a``.

        :return: the string the projection denotes, or ``None``
        """
        if not isinstance(self._parsed, exp.Select):
            return None
        expressions = self._parsed.expressions
        if len(expressions) != 1:
            return None
        expression = expressions[0].unalias()
        if not isinstance(expression, exp.Literal) or not expression.is_string:
            return None
        return str(expression.this)

    def has_comment(self) -> bool:
        """
        Whether this statement carries a SQL comment anywhere in it.

        Read off the parse rather than from the text, which is what makes it
        both dialect-aware and literal-aware for free: sqlglot attaches a
        comment to the node it follows only where its lexer for that dialect
        saw a comment, so a value of ``a--b`` inside a string literal is data
        and answers ``False``.

        For a caller that assembles a statement and reads its results back
        positionally: a comment swallows the rest of its line, and text the
        caller appended after a spliced fragment can end up inside it.

        :return: whether any node carries a comment
        """
        return any(node.comments for node in self._parsed.walk())

    def count_bare_column_references(self, name: str) -> int:
        """
        How many times ``name`` appears as a column reference in this statement.

        A caller that stands a placeholder in for a value -- replacing it in the
        *text* before parsing -- cannot otherwise tell whether the placeholder
        landed somewhere the engine will evaluate. Substituting an identifier
        and counting the column references it produced answers that: a
        substitution that fell inside a string literal or a comment yields no
        column reference at all, because neither holds parseable nodes.

        Compared case-insensitively, since a dialect may normalize the case of
        an unquoted identifier.

        :param name: the identifier to count references to
        :return: the number of column references to ``name``
        """
        target = name.lower()
        return sum(
            1
            for column in self._parsed.find_all(exp.Column)
            if column.name.lower() == target
        )

    def get_column_names(self) -> set[str]:
        """
        The unqualified names of every column reference in this statement.

        Qualified or not: ``orders_seq.NEXTVAL`` answers ``{"nextval"}``, which
        is what a caller asking about a pseudo-column needs, since the
        qualifier is the sequence's own name.

        Lowercased, since a dialect may normalize the case of an unquoted
        identifier.

        :return: the column names referenced, lowercased
        """
        return {
            column.name.lower()
            for column in self._parsed.find_all(exp.Column)
            if column.name
        }

    def get_niladic_functions(self) -> set[str]:
        """
        Names of functions called with no arguments.

        Some functions mean something entirely different with an empty argument
        list: on Hive and Impala ``unix_timestamp()`` is the current time while
        ``unix_timestamp(x)`` is a pure conversion. Callers that care about
        determinism have to tell those apart by arity, so a name-based check
        like ``check_functions_present`` is not enough.
        """
        niladic: set[str] = set()
        for function in self._parsed.find_all(exp.Func):
            sql_name = function.sql_name()
            name = function.name.upper() if sql_name == "ANONYMOUS" else sql_name
            if not self._function_args(function):
                niladic.add(name.upper())
        return niladic

    @staticmethod
    def _function_args(function: exp.Func) -> list[Any]:
        """
        The arguments a function node was called with.

        `exp.Anonymous` keeps the function *name* in `this` and the arguments in
        `expressions`, while a named node like `exp.Lower` keeps its single
        argument in `this` -- so the two shapes have to be read differently or
        every anonymous call looks like it takes one argument.
        """
        if isinstance(function, exp.Anonymous):
            return list(function.expressions or [])

        args: list[Any] = []
        for value in function.args.values():
            if value is None:
                continue
            args.extend(value if isinstance(value, list) else [value])
        return args

    def __init__(
        self,
        statement: str | None = None,
        engine: str = "base",
        ast: exp.Expression | None = None,
    ):
        self._dialect = SQLGLOT_DIALECTS.get(engine)
        super().__init__(statement, engine, ast)

    @classmethod
    def _parse(cls, script: str, engine: str) -> list[exp.Expression]:
        """
        Parse helper.
        """
        return cls._parse_with_dialect(script, engine)[0]

    @classmethod
    def _parse_with_dialect(
        cls,
        script: str,
        engine: str,
    ) -> tuple[list[exp.Expression], DialectType]:
        """
        Parse helper that also returns the dialect the successful parse used.

        When the base dialect (engine="base" or unknown engines) fails to parse SQL
        containing backtick-quoted identifiers, we fall back to MySQL dialect which
        supports backticks natively. This handles cases like "Other" database type
        where users may have MySQL-compatible syntax with backtick-quoted table names.
        The returned dialect is the MySQL one in that case, so callers that need to
        read the text the way the parser did can do so.
        """
        _check_script_length(script, engine)
        dialect = SQLGLOT_DIALECTS.get(engine)
        try:
            statements = sqlglot.parse(script, dialect=dialect)
        except sqlglot.errors.ParseError as ex:
            # If parsing fails with base dialect (or no dialect for unknown engines)
            # and the script contains backticks, retry with MySQL dialect which
            # supports backtick-quoted identifiers
            if (dialect is None or dialect == Dialects.DIALECT) and "`" in script:
                logger.warning(
                    "Parsing with base dialect failed for engine %r; "
                    "script contains backticks, falling back to MySQL dialect",
                    engine,
                )
                try:
                    statements = sqlglot.parse(script, dialect=Dialects.MYSQL)
                except Exception:  # pylint: disable=broad-except
                    # If MySQL dialect also fails (including bare, unmodeled
                    # exceptions that escape sqlglot), raise the original error
                    logger.debug("MySQL dialect fallback also failed", exc_info=True)
                else:
                    return _collect_sql_statements(statements), Dialects.MYSQL

            kwargs = (
                {
                    "highlight": ex.errors[0]["highlight"],
                    "line": ex.errors[0]["line"],
                    "column": ex.errors[0]["col"],
                }
                if ex.errors
                else {}
            )
            raise SupersetParseError(script, engine, **kwargs) from ex
        except sqlglot.errors.SqlglotError as ex:
            raise SupersetParseError(
                script,
                engine,
                message="Unable to parse script",
            ) from ex
        except Exception as ex:
            # Some dialect-specific sqlglot transforms (e.g. Snowflake's
            # DATE_TRUNC handling) raise bare exceptions like AttributeError
            # instead of a SqlglotError subclass on malformed input, which
            # would otherwise propagate as an unhandled 500.
            raise SupersetParseError(
                script,
                engine,
                message="Unable to parse script",
            ) from ex

        return _collect_sql_statements(statements), dialect

    @classmethod
    def split_script(
        cls,
        script: str,
        engine: str,
    ) -> list[SQLStatement]:
        return [
            cls(ast=ast, engine=engine) for ast in cls._parse(script, engine) if ast
        ]

    @classmethod
    def _parse_statement(
        cls,
        statement: str,
        engine: str,
    ) -> exp.Expression:
        """
        Parse a single SQL statement.
        """
        statements = cls.split_script(statement, engine)
        if len(statements) != 1:
            raise SupersetParseError(
                statement,
                engine,
                message="SQLStatement should have exactly one statement",
            )

        return statements[0]._parsed  # pylint: disable=protected-access

    @classmethod
    def _parse_statement_with_dialect(
        cls,
        statement: str,
        engine: str,
    ) -> tuple[exp.Expression, DialectType]:
        """
        Parse a single SQL statement and return it with the dialect that parsed it.

        Validates exactly as ``_parse_statement`` does. The tree returned is a copy
        taken before the statement is built: building it normalizes the tree it
        holds (for example, the catalog names of Snowflake tables), so the copy is
        what the text parses to.
        """
        statements, dialect = cls._parse_with_dialect(statement, engine)
        snapshots = [ast.copy() for ast in statements if ast]
        parsed = [cls(ast=ast, engine=engine) for ast in statements if ast]
        if len(parsed) != 1:
            raise SupersetParseError(
                statement,
                engine,
                message="SQLStatement should have exactly one statement",
            )

        return snapshots[0], dialect

    @classmethod
    def _extract_tables_from_statement(
        cls,
        parsed: exp.Expression,
        engine: str,
    ) -> set[Table]:
        """
        Find all referenced tables.
        """
        dialect = SQLGLOT_DIALECTS.get(engine)
        return extract_tables_from_statement(
            parsed,
            dialect,
            cte_forward_references=engine in CTE_FORWARD_REFERENCE_ENGINES,
        )

    def get_write_target_tables(
        self,
        script_created: AbstractSet[TableKey] = frozenset(),
        defaults: NameDefaults = NO_NAME_DEFAULTS,
    ) -> set[Table]:
        """
        Return the existing-object write/DDL target base table(s) of this
        statement.

        See :meth:`BaseSQLStatement.get_write_target_tables`. ``exp.Show`` has no
        write/DDL target, matching ``extract_tables_from_statement``.
        """
        if isinstance(self._parsed, exp.Show):
            return set()

        targets = [
            target
            for target in _find_write_target_tables(self._parsed, self._dialect)
            if not (
                script_created
                and self._reference_keys(target, defaults) & script_created
            )
        ]
        # T-SQL lets a data-modifying statement target a CTE of its own WITH
        # clause (an updatable CTE), which writes through to the CTE's read
        # sources. Only the CTEs of the statement's own top-level WITH clause
        # can be named as its target; a CTE defined inside a subquery is not
        # visible there, and other dialects resolve the target to a table.
        with_ = self._parsed.args.get("with_")
        if (
            self._dialect in _DIALECTS_WITH_UPDATABLE_CTES
            and isinstance(with_, exp.With)
            and any(not target.db for target in targets)
        ):
            cte_keys = {
                self._table_key(exp.Table(this=alias.this.copy()))
                for cte in with_.expressions
                if isinstance(cte, exp.CTE)
                and isinstance(alias := cte.args.get("alias"), exp.TableAlias)
                and isinstance(alias.this, exp.Identifier)
            }
            targets = [
                target
                for target in targets
                if target.db or self._table_key(target) not in cte_keys
            ]
        # Resolve each target's identifiers the way the dialect does, mirroring
        # ``_table_key``: the per-table check matches dataset names exactly, so
        # an unquoted name the engine folds (e.g. PostgreSQL lower-casing
        # ``SECRET`` to ``secret``, Snowflake upper-casing it) must be folded
        # here too, or the lookup would miss the registered dataset.
        dialect: Any = self._dialect
        return {
            _node_to_table(normalize_identifiers(target.copy(), dialect=dialect))
            for target in targets
        }

    def get_created_table_keys(
        self,
        script_created: AbstractSet[TableKey] = frozenset(),
        defaults: NameDefaults = NO_NAME_DEFAULTS,
    ) -> set[TableKey]:
        """
        Return the keys of the tables and views this statement creates.

        See :meth:`BaseSQLStatement.get_created_table_keys`. An unqualified
        temporary object lives outside the default schema in dialects that keep
        temporary objects in a namespace of their own (e.g. PostgreSQL's
        ``pg_temp``), so its key is left unqualified there: it then stands only
        for later unqualified references, not for a schema-qualified one, which
        names a permanent table.
        """
        statement = self._parsed
        if (
            isinstance(statement, exp.Create)
            and _ddl_kind(statement) in {"TABLE", "VIEW"}
            and (_is_temporary_create(statement) or not statement.args.get("exists"))
        ):
            return self._created_key(
                statement.this, _is_temporary_create(statement), defaults
            )
        if isinstance(statement, exp.Select) and isinstance(
            into := statement.args.get("into"), exp.Into
        ):
            return self._created_key(
                into.this, bool(into.args.get("temporary")), defaults
            )
        if isinstance(statement, exp.Alter) and isinstance(
            old := _unwrap_schema(statement.this), exp.Table
        ):
            matched = self._reference_keys(old, defaults) & script_created
            keys: set[TableKey] = set()
            for action in statement.args.get("actions") or []:
                new = action.this if isinstance(action, exp.AlterRename) else None
                if not matched or not isinstance(new, exp.Table) or not new.name:
                    continue
                if new.db:
                    keys |= self._keys(new, defaults)
                    continue
                # Engines disagree on where an unqualified new name lands (the
                # renamed object's schema, or the default one), so only the
                # keys both readings agree on are kept: an unqualified
                # temporary object's own key, or a key in the default schema.
                name = self._table_key(new)[0]
                default_keys = self._keys(new, defaults)
                keys.update(
                    key
                    for _, schema, catalog in matched
                    if (key := (name, schema, catalog))[1] is None
                    or key in default_keys
                )
            return keys
        return set()

    def keeps_script_objects(self) -> bool:
        """
        See :meth:`BaseSQLStatement.keeps_script_objects`. Kept by queries, DML,
        ``TRUNCATE`` and table, view or index DDL only, and not when they call
        a function sqlglot does not model (e.g. PostgreSQL ``set_config``), which
        may change name resolution as a side effect.
        """
        statement = self._parsed
        if statement.find(exp.Anonymous):
            return False
        if isinstance(statement, (exp.Create, exp.Drop, exp.Alter)):
            return _ddl_kind(statement) in {"TABLE", "VIEW", "INDEX"}
        return isinstance(
            statement,
            (exp.Query, exp.TruncateTable, *_DATA_MODIFYING_STATEMENTS),
        )

    def get_removed_table_keys(
        self,
        defaults: NameDefaults = NO_NAME_DEFAULTS,
    ) -> set[TableKey]:
        """
        Return the keys of the tables and views this statement drops or renames
        away.

        See :meth:`BaseSQLStatement.get_removed_table_keys`.
        """
        statement = self._parsed
        nodes: list[exp.Expression] = []
        if isinstance(statement, exp.Drop) and _ddl_kind(statement) in {
            "TABLE",
            "VIEW",
        }:
            nodes = list(statement.args.get("tables") or [])
        elif isinstance(statement, exp.Alter) and any(
            isinstance(action, exp.AlterRename)
            for action in statement.args.get("actions") or []
        ):
            nodes = [statement.this]
        keys: set[TableKey] = set()
        for node in map(_unwrap_schema, nodes):
            if isinstance(node, exp.Table) and node.name:  # pragma: no branch
                keys |= self._reference_keys(node, defaults)
        return keys

    def _created_key(
        self,
        node: exp.Expression | None,
        temporary: bool,
        defaults: NameDefaults,
    ) -> set[TableKey]:
        """
        Return the key of the object a ``CREATE`` or ``SELECT ... INTO`` names
        (see :meth:`get_created_table_keys`).
        """
        node = _unwrap_schema(node)
        if not isinstance(node, exp.Table) or not node.name:
            return set()  # pragma: no cover
        if (
            temporary
            and not node.db
            and self._dialect not in _DIALECTS_WITH_SCHEMA_SCOPED_TEMPORARY_TABLES
        ):
            return {self._table_key(node)}
        return self._keys(node, defaults)

    def _reference_keys(
        self,
        node: exp.Table,
        defaults: NameDefaults,
    ) -> set[TableKey]:
        """
        Return the keys a table reference may stand for: its keys resolved with
        ``defaults`` (see :meth:`_keys`) and, for an unqualified reference, also
        its unqualified key (the key of an unqualified temporary object, see
        :meth:`get_created_table_keys`).
        """
        keys = self._keys(node, defaults)
        if not node.db:
            keys.add(self._table_key(node))
        return keys

    def _keys(
        self,
        node: exp.Table,
        defaults: NameDefaults,
    ) -> set[TableKey]:
        """
        Return the keys of a table reference resolved with ``defaults``.

        The default schema and catalog are already-resolved names (e.g. the
        ``search_path`` entry ``MySchema``), so the primary key uses them
        exactly as given. A default reported in a different case than the
        engine resolves it in (e.g. a lower-cased name for an engine that
        upper-cases unquoted identifiers) is also matched by a second key that
        normalizes it like an unquoted name. Matching either key only ever
        treats more references as the script's own objects.
        """
        return {
            self._table_key(node, defaults),
            self._table_key(node, defaults, exact_defaults=False),
        }

    def _table_key(
        self,
        node: exp.Table,
        defaults: NameDefaults = NO_NAME_DEFAULTS,
        exact_defaults: bool = True,
    ) -> TableKey:
        """
        Return the key of a table reference: its name, schema and catalog, with
        a missing schema or catalog taken from ``defaults`` and identifiers
        normalized the way the dialect resolves them (e.g. unquoted names are
        case-folded). A default is used as an exact, already-resolved name, or
        with ``exact_defaults=False`` normalized like an unquoted name (see
        :meth:`_keys`). A T-SQL local (``#t``) or
        global (``##t``) temporary table keeps its prefix, so it never shares a
        key with a permanent table of the same name.

        This is the one identity used to compare table references within a
        script: created, renamed and dropped objects, later write targets and
        CTE names.
        """
        table = node.copy()
        for arg, default in (("db", defaults.schema), ("catalog", defaults.catalog)):
            if default and not table.args.get(arg):
                table.set(arg, exp.Identifier(this=default, quoted=exact_defaults))
        # ``SQLGLOT_DIALECTS`` mixes ``Dialects`` members and dialect classes.
        dialect: Any = self._dialect
        normalized = normalize_identifiers(table, dialect=dialect)
        prefix = ""
        if isinstance(identifier := normalized.this, exp.Identifier):
            if identifier.args.get("global_"):
                prefix = "##"
            elif identifier.args.get("temporary"):
                prefix = "#"
        return (
            prefix + normalized.name,
            normalized.db or None,
            normalized.catalog or None,
        )

    def is_select(self) -> bool:
        """
        Check if the statement is a `SELECT` statement.
        """
        return isinstance(self._parsed, exp.Select)

    def _command_head(self) -> str | None:
        """
        Return the head keyword of an opaque ``exp.Command``, uppercased.

        ``exp.Command.name`` preserves the source case of the head keyword, so
        every comparison against it has to be case-insensitive; centralizing
        the check keeps a caller from silently disabling a branch by omitting
        the fold.

        :return: The uppercased head keyword, or ``None`` when the statement
            parsed into a structured expression rather than a command
        """
        parsed = self._parsed
        return parsed.name.upper() if isinstance(parsed, exp.Command) else None

    @cached_property
    def _nested_body_text(self) -> str | None:
        """
        Return the raw body of a command that carries a statement as text.

        The body of a :attr:`_NESTED_BODY_COMMAND_NAMES` command is invisible
        to node-type matching and cannot be re-parsed, so gates that inspect
        the tree fall back to scanning this text. Comments are stripped here
        rather than by each caller, so every such gate scans the same text;
        see :meth:`_strip_comments` for why.

        Cached because three gates ask for the same body in a single request,
        one of them twice, so the strip would otherwise run about five times
        over identical text. Caching is safe
        because the two methods that rebuild ``_parsed`` in place cannot reach a
        statement this returns text for: ``set_limit`` returns early unless the
        node is an ``exp.Query``, and ``remove_unbounded_top_level_order_by``
        needs an ``order`` argument, while a nested body is only ever carried by
        an opaque ``exp.Command``, which is neither.

        :return: The body text with comments removed, or ``None`` when this
            statement does not carry a nested body
        """
        if (head := self._command_head()) not in self._NESTED_BODY_COMMAND_NAMES:
            return None
        body = self._parsed.expression
        # sqlglot keeps the body as a literal node, whose `str()` re-renders it
        # as a quoted SQL string: the whole body gets wrapped in quotes and the
        # quotes inside it are doubled. Reading the value off the node yields
        # the body as written, so a scan sees the same text the server runs.
        text = body.name if isinstance(body, exp.Literal) else str(body)
        # A `DO $$ ... $$` body arrives with its dollar-quote wrapper attached.
        # That wrapper is statement syntax, not a literal -- the code inside it
        # runs -- so it is peeled off before the strip, leaving the text either
        # side of it in place. Any `$tag$` region still nested inside really is
        # a literal, and is preserved as one.
        text = self._peel_dollar_quote(text, head)
        return self._strip_comments(text)

    @property
    def _comment_re(self) -> re.Pattern[str]:
        """
        Return the comment pattern this statement's dialect is lexed with.

        :return: The compiled comment pattern for this statement's dialect
        """
        return _comment_re_for(self._dialect)

    @classmethod
    def _peel_dollar_quote(cls, text: str, head: str | None) -> str:
        """
        Remove the delimiters of the body's dollar-quoted code wrapper, keeping
        its contents and the text either side of it.

        Only a region that the head itself introduces is a wrapper: a ``DO``
        block, which takes nothing else, or a region running to the end of the
        body (``EXECUTE IMMEDIATE $$...$$``). A region that stops short of the
        end is one argument among several (``CALL p($q$...$q$, ...)``) and so is
        an ordinary literal; unwrapping that would expose its contents as code,
        letting a ``--`` inside it comment out the rest of the body and blind
        every gate that scans this text.

        Matching the closing delimiter by search rather than by backtracking
        regex keeps this linear: a pattern that scans forward for a closer
        rescans to end of text from every opener that has none, which is
        quadratic on input a user controls.

        :param text: The raw body text to peel
        :param head: The statement's command head, which decides whether a
            region that stops short of the end is a wrapper or an argument
        :return: The text with the wrapper's delimiters removed, or unchanged
            when the body has no dollar-quoted wrapper
        """
        if not (opener := cls._DOLLAR_QUOTE_OPEN_RE.search(text)):
            return text
        delimiter = opener.group()
        closer = text.find(delimiter, opener.end())
        if closer == -1:
            return text
        if head != "DO" and text[closer + len(delimiter) :].strip():
            return text
        return (
            text[: opener.start()]
            + text[opener.end() : closer]
            + text[closer + len(delimiter) :]
        )

    @staticmethod
    def _split_literal(literal: str) -> tuple[str, str, str]:
        """
        Split a matched literal into its delimiters and the text between them.

        :param literal: The literal as matched, delimiters included
        :return: The opening delimiter, the interior, and the closing
            delimiter, which is empty when the literal is unterminated
        """
        if not literal.startswith("$"):
            # `'...'` and `"..."` both delimit with a single character.
            return literal[0], literal[1:-1], literal[-1]
        delimiter = literal[: literal.index("$", 1) + 1]
        interior = literal[len(delimiter) :]
        if not interior.endswith(delimiter):
            return delimiter, interior, ""
        return delimiter, interior[: -len(delimiter)], delimiter

    def _strip_comments(self, text: str, depth: int = 0) -> str:
        """
        Blank out SQL comments in raw statement text, preserving literals.

        Commented-out code never runs, so no gate should classify on it.
        Literals are deliberately kept: a nested body runs its dynamic SQL out
        of a literal (``EXECUTE IMMEDIATE '...'``), so dropping them would
        blind such a scan to the very form it exists to catch.

        That same reason makes the text *inside* a literal executable, so its
        comments are stripped too, one literal at a time. Rescanning only the
        interior is what keeps that safe: a `--` inside a literal can blank out
        the rest of that literal, but never reaches past the closing delimiter
        to truncate the statements after it. Without this a comment wedged into
        a quoted body (``EXECUTE IMMEDIATE 'PUT/**/file:///a @s'``) would split
        a head from its argument and hide it from every gate that scans here,
        while the dollar-quoted spelling of the same statement was caught.

        :param text: The raw statement text to scan
        :param depth: How many levels of literal this text is already inside
        :return: The text with each comment replaced by a single space, so
            tokens either side of a removed comment stay separated
        """
        # Text carrying neither comment opener has nothing to strip, and the
        # substitution below would be an identity: no comment branch can match,
        # and every literal branch returns the literal unchanged. This is the
        # same test `replace` already applies per literal, hoisted to the whole
        # scan so the common comment-free body skips the pass entirely.
        if "--" not in text and "/*" not in text:
            return text

        def replace(match: re.Match[str]) -> str:
            if (literal := match.group("literal")) is None:
                return " "
            # A literal carrying neither comment opener has nothing to strip,
            # and descending anyway costs a full scan per literal on text a
            # user controls: a body of nothing but quotes is one recursion per
            # `''` pair, which is ~20x the per-character cost of ordinary text.
            if depth >= self._MAX_LITERAL_NESTING or (
                "--" not in literal and "/*" not in literal
            ):
                return literal
            opening, interior, closing = self._split_literal(literal)
            return opening + self._strip_comments(interior, depth + 1) + closing

        return self._comment_re.sub(replace, text)

    def _explain_analyze_body(self) -> str | None:
        """
        Return the inner statement of an ``EXPLAIN ANALYZE``, if this is one.

        ``EXPLAIN ANALYZE <statement>`` executes the statement for real
        (PostgreSQL and MySQL both run the body), see
        https://www.postgresql.org/docs/current/sql-explain.html, so a check
        that classifies a statement has to look through the wrapper. sqlglot
        keeps the whole tail as opaque text on an ``exp.Command``, and the
        flag may be spelled ``ANALYSE``, be separated by any whitespace, or
        appear in a parenthesized option list such as
        ``EXPLAIN (ANALYZE, BUFFERS) ...``, so the tail is normalized here.

        :return: The inner statement text for an ``EXPLAIN`` carrying
            ``ANALYZE`` (empty when the tail holds nothing but options), or
            ``None`` when the statement is not one
        """
        if self._command_head() != "EXPLAIN":
            return None

        tail = self._parsed.expression.name.strip() if self._parsed.expression else ""

        # sqlglot preserves the raw tail text, comments included; strip
        # leading comments so an option list hidden behind `/* ... */` or
        # `-- ...` is still recognized.
        while True:
            if tail.startswith("/*") and "*/" in tail:
                tail = tail.split("*/", 1)[1].lstrip()
            elif tail.startswith("--"):
                parts = tail.split("\n", 1)
                tail = parts[1].lstrip() if len(parts) > 1 else ""
            else:
                break

        # Reduce both spellings to the option text plus the statement that
        # follows it, so one search decides whether the flag is set.
        if tail.startswith("("):
            options, _, tail = tail[1:].partition(")")
        elif match := re.match(
            # A keyword need not be followed by whitespace: PostgreSQL
            # accepts `EXPLAIN ANALYZE(SELECT ...)`, so match on the word
            # boundary and let the separator be empty.
            r"(?:(?:ANALYZE|ANALYSE|VERBOSE)\b\s*)+",
            tail,
            re.IGNORECASE,
        ):
            options, tail = match.group(), tail[match.end() :]
        else:
            return None

        if not re.search(r"\b(ANALYZE|ANALYSE)\b", options, re.IGNORECASE):
            return None
        return tail.strip()

    def _has_snowflake_sequence_advance(self) -> bool:
        """
        Check for a Snowflake ``seq.nextval``, which advances the sequence.

        It parses as a qualified column reference named NEXTVAL (unquoted; a
        quoted "nextval" is an ordinary column). The same text is an ordinary
        column where the qualifier is a subquery or CTE that the query selects
        from and that returns a column of that name, as in
        ``SELECT t.nextval FROM (SELECT 1 AS nextval) t``.

        :return: True if the statement advances a sequence
        """
        if self._dialect != Dialects.SNOWFLAKE or not any(
            _is_snowflake_qualified_nextval(column)
            for column in self._parsed.find_all(exp.Column)
        ):
            return False

        try:
            # Resolve names the way Snowflake does (unquoted names are
            # upper-cased) so that they can be compared as written.
            normalized = self._parsed.copy()
            for identifier in normalized.find_all(exp.Identifier):
                if not identifier.args.get("quoted"):
                    identifier.set("this", identifier.name.upper())
            # The query a column is written in is the first one the traversal
            # reports it for; outer queries report it again when correlated.
            scopes: dict[int, Scope] = {}
            for scope in traverse_scope(normalized):
                for column in scope.columns:
                    scopes.setdefault(id(column), scope)
            return not all(
                _is_snowflake_nextval_column(column, scopes.get(id(column)))
                for column in normalized.find_all(exp.Column)
                if _is_snowflake_qualified_nextval(column)
            )
        except SqlglotError:
            # Names sqlglot cannot resolve are left as sequence references.
            return True

    def _classify_explain_analyze_body(
        self, classify: Callable[[SQLStatement], bool]
    ) -> bool | None:
        """
        Apply ``classify`` to the inner statement of an ``EXPLAIN ANALYZE``.

        Both the mutation and the ``search_path`` gates have to look through the
        wrapper, because the body runs for real, and both have to stay
        fail-closed when it carries the flag but cannot be classified.

        :param classify: The check to apply to the re-parsed inner statement
        :return: The classification of the inner statement, ``True`` when the
            body cannot be parsed or holds nothing but options, or ``None``
            when this statement is not an ``EXPLAIN ANALYZE``
        """
        if (inner_sql := self._explain_analyze_body()) is None:
            return None
        if not inner_sql:
            return True
        try:
            return classify(SQLStatement(statement=inner_sql, engine=self.engine))
        except SupersetParseError:
            return True

    # Control-flow commands can carry an unparsed body that hides writes.
    # Keep this separate from mutation detection: an opaque read-only block
    # is not a detected mutation, but still cannot safely be rerun for export.
    _SCRIPTING_COMMAND_NAMES: frozenset[str] = frozenset(
        {
            "BEGIN",
            "IF",
            "ELSEIF",
            "ELSE",
            "WHILE",
            "LOOP",
            "REPEAT",
            "FOR",
            "EXCEPTION",
        }
    )

    def has_opaque_scripting_body(self) -> bool:
        """Check for control-flow bodies the AST cannot fully represent."""
        return any(
            command.name.upper() in self._SCRIPTING_COMMAND_NAMES
            for command in self._parsed.find_all(exp.Command)
        )

    def _has_mutating_bigquery_script_body(self) -> bool:
        """Inspect opaque control-flow bodies without mistaking quoted text for SQL."""
        if self._dialect != Dialects.BIGQUERY:
            return False
        for command in self._parsed.find_all(exp.Command):
            if command.name.upper() not in self._SCRIPTING_COMMAND_NAMES:
                continue
            body = command.expression
            text = body.name if isinstance(body, exp.Literal) else str(body or "")
            if self._bigquery_body_has_mutation(
                text,
                at_statement_start=command.name.upper()
                not in {"IF", "ELSEIF", "WHILE", "FOR"},
            ):
                return True
        return False

    @classmethod
    def _bigquery_body_has_mutation(
        cls, sql: str, at_statement_start: bool = True
    ) -> bool:
        """Detect write heads without interpreting branch expressions as SQL."""
        mutating_names = cls._MUTATING_COMMAND_NAMES | {
            "INSERT",
            "UPDATE",
            "MERGE",
            "TRUNCATE",
            "COMMIT",
        }
        return any(
            token.text.upper() in mutating_names
            for token in _BigQueryScriptTokenizer().statement_heads(
                sql, at_statement_start
            )
        )

    def is_mutating(self) -> bool:  # noqa: C901
        """
        Check if the statement mutates data (DDL/DML).

        :return: True if the statement mutates data.
        """
        # Transact-SQL cursor statements and `GOTO <label>` parse as a bare
        # alias, which holds no node the checks below look for, so the
        # Transact-SQL scan decides them on its own.
        if self._is_tsql_cursor_statement():
            return self._has_tsql_unmodeled_write()

        mutating_nodes = (
            exp.Insert,
            exp.Update,
            exp.Delete,
            exp.Merge,
            exp.Create,
            exp.Drop,
            exp.TruncateTable,
            exp.Alter,
            # sqlglot has structured nodes for these DML/DCL forms in
            # PostgreSQL and other dialects; without them an opaque exp.Command
            # check would still miss the structured-parse path.
            exp.Copy,  # COPY <table> FROM/TO (server-side file ingest)
            exp.LoadData,  # LOAD DATA INTO/OVERWRITE ingests external files
            exp.Grant,
            exp.Revoke,
            # COMMENT ON TABLE/COLUMN/etc. writes to system catalog pg_description.
            exp.Comment,
            # A bare COMMIT persists earlier writes on the same connection, so
            # treat it as mutating.
            exp.Commit,
            # EXEC/EXECUTE invokes a stored procedure whose body is opaque;
            # some dialects (e.g. MSSQL) parse it as this structured node
            # rather than an opaque exp.Command, so treat it as mutating here
            # too.
            exp.Execute,
            # ANALYZE (re)computes and persists CBO statistics server-side,
            # including dropping/updating histograms -- structured on
            # MySQL-family dialects, so the exp.Command fallback below never
            # sees it there.
            exp.Analyze,
            # KILL terminates another session's connection or running query.
            # Structured on MySQL-family dialects (never falls back to
            # exp.Command), so without this it reads as a safe no-op.
            exp.Kill,
            # REFRESH MATERIALIZED VIEW / REFRESH EXTERNAL TABLE kick off a
            # real data-rewrite job. Structured on MySQL-family dialects; the
            # "REFRESH" entry in _MUTATING_COMMAND_NAMES below only ever
            # fires for dialects where this instead falls back to
            # exp.Command.
            exp.Refresh,
            # ATTACH/DETACH (SQLite) connect or disconnect a database file;
            # ATTACH can bring a writable database into scope. Structured
            # nodes on SQLite, so the exp.Command fallback never sees them.
            exp.Attach,
            exp.Detach,
            # INSTALL <extension> (DuckDB) fetches an extension and writes it
            # into the local extension directory; it loads code rather than
            # reading data and has no read-only form. sqlglot models it as a
            # structured exp.Install, so the exp.Command fallback never sees
            # it (unlike the sibling LOAD, which has no structured node and is
            # caught by the "LOAD" entry in _MUTATING_COMMAND_NAMES below).
            exp.Install,
            # `LOAD DATA ... INTO TABLE` (Hive/Spark) writes rows into a table
            # from a file. Structured as its own node, so the exp.Command
            # fallback below never sees it.
            exp.LoadData,
            # BigQuery `EXPORT DATA ... AS SELECT` writes the query result to
            # external storage (for example a Cloud Storage bucket). sqlglot
            # models it as a structured node wrapping the SELECT, so the
            # "EXPORT" entry in _MUTATING_COMMAND_NAMES below, which only
            # fires for the opaque exp.Command fallback, never sees it.
            exp.Export,
            # Snowflake `UNDROP TABLE/SCHEMA/DATABASE` restores a dropped
            # object. Structured on Snowflake, so the exp.Command fallback
            # never sees it there.
            exp.Undrop,
        )

        if self._parsed.find(*mutating_nodes):
            return True

        # sqlglot has no node for keyword-only commands such as ``CHECKPOINT``,
        # ``SHUTDOWN``, ``FLUSH PRIVILEGES`` or ``LISTEN channel``, and parses
        # them as a bare column or alias expression rather than falling back to
        # ``exp.Command``. A statement whose top-level expression is a bare
        # identifier or alias is a command, not a query, so treat it as mutating.
        if isinstance(self._parsed, (exp.Column, exp.Alias, exp.Identifier, exp.Var)):
            return True

        if self._has_mutating_bigquery_script_body():
            return True
        # DuckDB `PRAGMA import_database('<dir>')` replays the CREATE/INSERT
        # scripts written by `EXPORT DATABASE`, writing those tables into the
        # current database. `PRAGMA copy_database(src, dst)` likewise copies the
        # tables and data of one attached database into another. sqlglot models
        # both as an `exp.Pragma` wrapping a function-call body (`exp.Anonymous`)
        # rather than a structured write node, so they are matched by name here.
        # The name is what matters, not the node type: argument-taking read-only
        # pragmas such as `table_info('t')` parse to the same `exp.Anonymous`
        # shape and must be left untouched, while bare read-only pragmas such as
        # `database_list` parse their body as an `exp.Column` instead.
        if isinstance(self._parsed, exp.Pragma):
            pragma_body = self._parsed.this
            if isinstance(pragma_body, exp.Anonymous) and pragma_body.name.upper() in {
                "IMPORT_DATABASE",
                "COPY_DATABASE",
            }:
                return True

        if self._has_select_into_table():
            return True

        # A standalone `END` (`END TRANSACTION`, `END WORK`) is COMMIT on
        # PostgreSQL-compatible dialects, Vertica, SQLite and DuckDB. After another
        # statement sqlglot parses it as `exp.EndStatement`, which the
        # `exp.Commit` check above doesn't see. Elsewhere `END` closes a
        # procedural block whose statements are checked on their own.
        if self._dialect in self._END_COMMITS_DIALECTS and isinstance(
            self._parsed, exp.EndStatement
        ):
            return True

        # SQLite `RELEASE [SAVEPOINT] name` on the outermost savepoint commits
        # the transaction that `SAVEPOINT` opened. It parses as an opaque
        # `exp.Command`.
        if self._dialect == Dialects.SQLITE and (
            (self._command_head() or "").partition(" ")[0] == "RELEASE"
        ):
            return True

        # `SET PASSWORD = ...` (changing the current session's own password)
        # parses as an ordinary structured `exp.Set` on StarRocks/MySQL --
        # the same node type as a benign `SET time_zone = 'UTC'` -- so it
        # can't be distinguished by node type or command name the way
        # `SET PASSWORD FOR other_user = ...` is (that form has no structured
        # representation and falls back to exp.Command, caught above). This
        # walks the assignment targets looking specifically for the
        # `PASSWORD` pseudo-variable.
        if isinstance(self._parsed, exp.Set) and any(
            isinstance((assignment := set_item.this), exp.EQ)
            and isinstance(assignment.this, exp.Column)
            and assignment.this.name.upper() == "PASSWORD"
            for set_item in self._parsed.expressions
        ):
            return True

        if (
            self._dialect == Dialects.MYSQL
            and isinstance(self._parsed, exp.Set)
            and any(
                self._is_server_scoped_set_item(set_item)
                for set_item in self._parsed.expressions
            )
        ):
            return True

        # MySQL `START REPLICA` / `START SLAVE` / `START GROUP_REPLICATION`
        # parse as a transaction start with the replication keyword as its
        # mode; they are the counterparts of the `STOP` commands.
        if isinstance(self._parsed, exp.Transaction) and any(
            str(mode).split(maxsplit=1)[0].upper() in self._REPLICATION_START_MODES
            for mode in self._parsed.args.get("modes") or []
            if str(mode).strip()
        ):
            return True

        # Snowflake `USE ROLE r` / `USE SECONDARY ROLES ...` switch the
        # session's roles, as `SET ROLE` does elsewhere.
        if any(
            str(use.args.get("kind") or "").upper() in {"ROLE", "SECONDARY ROLES"}
            for use in self._parsed.find_all(exp.Use)
        ):
            return True

        if self._has_snowflake_sequence_advance():
            return True

        # Function calls that mutate server-side state without an enclosing
        # mutating AST node. Notable example: PostgreSQL large-object writers
        # (`lo_export` writes to the server filesystem, `lo_from_bytea`/
        # `lo_create`/`lo_put`/`lo_import`/`lowrite` mutate the pg_largeobject
        # catalog). These appear as plain function calls inside an `exp.Select`
        # and would otherwise pass the read-only gate. Every name in
        # _MUTATING_FUNCTION_NAMES is PostgreSQL-specific, so the walk is gated
        # on the dialect: other engines may expose read-only functions/UDFs with
        # the same names, and flagging those would wrongly block read-only
        # queries. Each parses as an `exp.Anonymous`, whose `.name` is the bare
        # function identifier. The walk is restricted to `exp.Anonymous` rather
        # than the broader `exp.Func`, because for built-in function nodes (e.g.
        # `exp.Upper`) `.name` returns the first argument's text, not the
        # function name, so `SELECT upper('lo_export')` would otherwise be
        # misclassified as mutating.
        if self._dialect == Dialects.POSTGRES and any(
            function.name.upper() in self._MUTATING_FUNCTION_NAMES
            for function in self._parsed.find_all(exp.Anonymous)
        ):
            return True

        # The same walk for the MySQL and Snowflake functions that change
        # server-side state, gated on their own dialects.
        if (
            dialect_functions := self._DIALECT_MUTATING_FUNCTION_NAMES.get(
                self._dialect
            )
        ) and any(
            function.name.upper() in dialect_functions
            for function in self._parsed.find_all(exp.Anonymous)
        ):
            return True

        # Statements that sqlglot cannot model parse as an opaque
        # `exp.Command`. The `.name` attribute on `exp.Command` preserves
        # the source-case of the head keyword (so `create extension ...`
        # would yield `'create'`), which means the lookups must be
        # case-insensitive. This also covers the dialects (Oracle, MS SQL)
        # where `ALTER` itself is parsed as a command, not an expression.
        if isinstance(self._parsed, exp.Command):
            command_name = self._parsed.name.upper()

            # Newer sqlglot releases fold multi-word heads into ``name``
            # (e.g. ``ADD SQLBLACKLIST``), so match on the leading keyword.
            if command_name.partition(" ")[0] in self._MUTATING_COMMAND_NAMES:
                return True

            if (
                self._dialect in self._SET_RESET_MUTATING_DIALECTS
                and command_name in self._SET_RESET_COMMAND_NAMES
            ):
                return True

            # Unparsed COMMENT (Teradata `COMMENT [ON] <object> [AS|IS] 'text'`)
            # writes the catalog, like COMMENT ON. Teradata's `COMMENT <object>`
            # with no text reads the comment back, so only a body carrying text
            # or an AS/IS clause counts as a write.
            # Matched on the leading keyword, like the check above.
            if command_name.partition(" ")[0] == "COMMENT" and (
                self._COMMENT_WRITE_RE.search(
                    self._COMMENT_IGNORED_TEXT_RE.sub(
                        "", str(self._parsed.expression or "")
                    )
                )
            ):
                return True

            # Anything wrapped in `EXPLAIN ANALYZE` runs for real, so the
            # inner statement decides.
            inner = self._classify_explain_analyze_body(SQLStatement.is_mutating)
            if inner is not None:
                return inner

        return self._has_tsql_unmodeled_write()

    def _has_select_into_table(self) -> bool:
        """
        Whether any ``SELECT`` in the statement has an ``INTO`` naming a table.

        ``SELECT ... INTO new_table`` parses as ``exp.Select`` with an ``into``
        arg. The walk covers every nested ``SELECT``, since the clause can sit
        on one branch of a set operation or inside parentheses and still create
        the table. On dialects without native ``SELECT ... INTO`` the statement
        is regenerated as ``CREATE TABLE ... AS SELECT`` before it's sent, so it
        creates the table there too.
        """
        if self._dialect in self._SELECT_INTO_VARIABLE_ONLY_DIALECTS:
            return False
        for select in self._parsed.find_all(exp.Select):
            if not select.args.get("into"):
                continue
            if (
                self._dialect in self._SELECT_INTO_CTAS_DIALECTS
                or self._dialect in self._SELECT_INTO_ALWAYS_REGENERATED_DIALECTS
            ):
                return True
            try:
                dialect = Dialect.get_or_raise(self._dialect)
            except ValueError:
                return True
            if not _is_select_into_variable(select, dialect):
                return True
        return False

    # Engines that speak Transact-SQL: SQL Server, and SAP ASE / SQL Anywhere,
    # whose engine spec extends the SQL Server one.
    _TSQL_ENGINES: frozenset[str] = frozenset({"mssql", "sybase"})

    # Transact-SQL reserved words that only start statements which write data,
    # change schema, permissions or session identity, or administer the server.
    # Being reserved, none of them can be an unquoted name on the server, so one
    # found outside a literal or quoted name in the text sent to the server
    # means that text runs such a statement. A few of these are not reserved on
    # SAP ASE; there an unquoted column with one of those names is classified
    # as a write, which errs toward blocking.
    _TSQL_MUTATING_KEYWORDS: frozenset[str] = frozenset(
        {
            "ADD",
            "ALTER",
            "BACKUP",
            "CHECKPOINT",
            "COMMIT",
            "CREATE",
            "DBCC",
            "DELETE",
            "DENY",
            "DISK",
            "DROP",
            "DUMP",
            "EXEC",
            "EXECUTE",
            "GRANT",
            "INSERT",
            "KILL",
            "LOAD",
            "MERGE",
            "RECONFIGURE",
            "RESTORE",
            "REVERT",
            "REVOKE",
            "ROLLBACK",
            "SETUSER",
            "SHUTDOWN",
            "TRUNCATE",
            "UPDATE",
            "UPDATETEXT",
            # `USE db` switches the session's database (`USE PLAN` and
            # `USE HINT` query hints are left out where the word is checked).
            "USE",
            "WRITETEXT",
        }
    )

    # ``SET`` options that switch the session to another login, user or role,
    # matching the ``SET ROLE`` / ``SET SESSION AUTHORIZATION`` forms that are
    # already treated as mutating on PostgreSQL. The SQL Server generator drops
    # ``SESSION`` from the latter, so ``AUTHORIZATION`` is matched as well.
    _TSQL_IDENTITY_SET_OPTIONS: frozenset[str] = frozenset(
        {"AUTHORIZATION", "PROXY", "ROLE", "SESSION"}
    )

    # ``SET`` options that change how the session runs later statements:
    # explicit identity values, implicit or chained transactions, and
    # compile-only execution (`ANSI_DEFAULTS ON` turns implicit transactions
    # on as well).
    _TSQL_SESSION_MODE_SET_OPTIONS: frozenset[str] = frozenset(
        {
            "ANSI_DEFAULTS",
            "CHAINED",
            "IDENTITY_INSERT",
            "IMPLICIT_TRANSACTIONS",
            "NOEXEC",
        }
    )

    # Cursor management statements and ``GOTO <label>``, which sqlglot reads
    # as ``<keyword> AS <name>``.
    _TSQL_CURSOR_KEYWORDS: frozenset[str] = frozenset(
        {"OPEN", "CLOSE", "DEALLOCATE", "GOTO"}
    )

    # Writes and server administration whose leading word is not reserved, so
    # it can also be an unquoted name. These are matched only in text that
    # sqlglot keeps opaque, and only where a statement can start: the word in
    # a select list, after ``FROM`` or ``JOIN``, or as an ``AS`` alias is a
    # name. Elsewhere a column or alias spelled the same way is classified as
    # a write, which errs toward blocking.
    _TSQL_UNRESERVED_WRITE_PHRASES: tuple[tuple[str, ...], ...] = (
        ("DISABLE", "TRIGGER"),
        ("ENABLE", "TRIGGER"),
        # Service Broker: sending, receiving (which removes messages from the
        # queue), and opening, moving or ending a conversation all write.
        ("SEND",),
        ("RECEIVE",),
        ("BEGIN", "DIALOG"),
        ("BEGIN", "CONVERSATION"),
        ("END", "CONVERSATION"),
        ("MOVE", "CONVERSATION"),
        # Azure Synapse and Fabric rename.
        ("RENAME",),
        # SAP ASE table and database administration.
        ("REORG",),
        ("ONLINE", "DATABASE"),
        ("MOUNT", "DATABASE"),
        ("UNMOUNT", "DATABASE"),
        ("QUIESCE", "DATABASE"),
        # Transaction starts (`ROLLBACK` is reserved and listed above).
        ("BEGIN", "TRAN"),
        ("BEGIN", "TRANSACTION"),
        ("BEGIN", "DISTRIBUTED"),
    )

    # A sequence advance is an expression rather than a statement, so it is
    # matched at any position of opaque text, select lists included.
    _TSQL_SEQUENCE_ADVANCE: tuple[str, ...] = ("NEXT", "VALUE", "FOR")

    # Words after which an unreserved word is a name, not a statement head.
    _TSQL_NAME_POSITION_WORDS: frozenset[str] = frozenset(
        {"AS", "SELECT", "FROM", "JOIN", ",", "DISTINCT"}
    )

    # Tokens whose text is a literal or a quoted name rather than a keyword.
    _TSQL_LITERAL_TOKEN_TYPES: frozenset[TokenType] = frozenset(
        {
            TokenType.STRING,
            TokenType.NATIONAL_STRING,
            TokenType.RAW_STRING,
            TokenType.HEREDOC_STRING,
            TokenType.UNICODE_STRING,
            TokenType.BIT_STRING,
            TokenType.HEX_STRING,
            TokenType.BYTE_STRING,
            TokenType.IDENTIFIER,
        }
    )

    # ASCII control characters other than tab, LF and CR, which the scan treats
    # as word separators. Line breaks stay as they are: they end a `--` comment.
    _TSQL_CONTROL_CHARACTERS: re.Pattern[str] = re.compile(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
    )

    def _is_tsql_cursor_statement(self) -> bool:
        """Recognize ``OPEN``/``CLOSE``/``DEALLOCATE <cursor>`` or ``GOTO <label>``."""
        head = self._parsed.this
        return (
            self.engine in self._TSQL_ENGINES
            and isinstance(self._parsed, exp.Alias)
            and isinstance(head, exp.Column)
            and len(head.parts) == 1
            and not head.this.quoted
            and head.name.upper() in self._TSQL_CURSOR_KEYWORDS
        )

    def _has_tsql_unmodeled_write(self) -> bool:
        """
        Check a Transact-SQL statement for writes the AST does not show.

        Transact-SQL needs no terminator between the statements of a batch, so
        the text of one parsed statement can carry several. sqlglot keeps the
        extra ones as the opaque text of a command (``SET NOCOUNT ON`` or
        ``DECLARE @x INT`` followed by an ``UPDATE``) or reads their keyword as
        an implicit alias, so node-type matching never sees them. The text that
        is sent to the server is scanned instead, since each of those forms
        keeps the reserved keyword that starts the write.

        A statement that is only a name, optionally with an alias-shaped
        argument (``CHECKPOINT``, ``SHUTDOWN``, ``p``), runs that command or
        stored procedure when it starts a batch. sqlglot reads it as a column
        reference, so it is treated like ``EXEC``.

        :return: True if the statement runs a write the AST does not model
        """
        if self.engine not in self._TSQL_ENGINES:
            return False

        # Database switches, transaction control and sequence advances that
        # sqlglot does model, as `USE`, `BEGIN TRAN`, `ROLLBACK` and
        # `NEXT VALUE FOR` nodes.
        if self._parsed.find(exp.Use, exp.Transaction, exp.Rollback, exp.NextValueFor):
            return True

        if (
            isinstance(self._parsed, (exp.Condition, exp.Alias))
            and not self._is_tsql_cursor_statement()
        ):
            return True

        # Command bodies and control-flow blocks are text sqlglot did not
        # model, so writes with an unreserved leading word are looked for too.
        opaque = bool(
            self._parsed.find(exp.Command, exp.IfBlock, exp.WhileBlock, exp.Block)
        )
        # Control characters separate words for the scan, as whitespace does,
        # but the tokenizer would otherwise fold them into a single name.
        text = self._TSQL_CONTROL_CHARACTERS.sub(" ", self.format(comments=False))
        tokens = _TSQLStatementTokenizer().tokenize(text)
        # Multi-word keywords such as `UPDATE STATISTICS` are one token, so only
        # the first word counts. Literals and quoted names get no word.
        words = [
            token.text.split(maxsplit=1)[0].upper()
            if token.text and token.token_type not in self._TSQL_LITERAL_TOKEN_TYPES
            else ""
            for token in tokens
        ]
        return any(
            self._tsql_write_starts_at(tokens, words, index, opaque)
            for index in range(len(words))
        )

    def _tsql_write_starts_at(
        self,
        tokens: list[Token],
        words: list[str],
        index: int,
        opaque: bool,
    ) -> bool:
        """
        Check whether a write starts at one token of Transact-SQL text.

        :param tokens: The tokens of the text sent to the server
        :param words: The upper-cased first word of each token, empty for
            literals and quoted names
        :param index: The position of the candidate token
        :param opaque: Whether the text holds parts sqlglot did not model
        :return: True if a write starts at the token
        """
        word = words[index]
        if not word:
            return False
        previous = tokens[index - 1] if index else None
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        # `t.update`, `@update` and `#update` are names, not keywords. A sigil
        # only makes a name of a word written directly after it: in `@ DELETE`
        # the `@` stands alone and `DELETE` is still a keyword.
        if previous and (
            previous.token_type == TokenType.DOT
            or (
                previous.token_type in {TokenType.PARAMETER, TokenType.HASH}
                and previous.end + 1 == tokens[index].start
            )
        ):
            return False
        # `SELECT ... INTO t` creates a table; `FETCH ... INTO @v` assigns.
        if word == "INTO":
            return not (following and following.token_type == TokenType.PARAMETER)
        if word == "SET":
            return self._tsql_set_changes_session(tokens, words, index)
        # `CALL p` and `{call p}` call a procedure; `call` followed by anything
        # but a name, or in a select list, FROM clause or alias, is a name.
        if word == "CALL":
            return (
                opaque
                and following is not None
                and following.token_type in {TokenType.VAR, TokenType.IDENTIFIER}
                and not self._tsql_in_name_position(tokens, words, index)
            )
        if opaque and (
            words[index : index + len(self._TSQL_SEQUENCE_ADVANCE)]
            == list(self._TSQL_SEQUENCE_ADVANCE)
            or (
                any(
                    words[index : index + len(phrase)] == list(phrase)
                    for phrase in self._TSQL_UNRESERVED_WRITE_PHRASES
                )
                and not self._tsql_in_name_position(tokens, words, index)
            )
        ):
            return True
        if word not in self._TSQL_MUTATING_KEYWORDS:
            # `RAISERROR (...) WITH LOG` writes the message to the server's
            # error log, as `xp_logevent` does.
            return word == "RAISERROR" and self._tsql_raiserror_logs(words, index)
        # `FOR UPDATE` declares an updatable cursor, and `MERGE JOIN` /
        # `MERGE UNION` are join and union hints.
        if word == "UPDATE" and previous and previous.text.upper() == "FOR":
            return False
        if word == "USE":
            return not self._is_tsql_use_query_hint(previous, following)
        return not (
            word == "MERGE"
            and following is not None
            and following.text.upper() in {"JOIN", "UNION"}
        )

    @staticmethod
    def _tsql_raiserror_logs(words: list[str], index: int) -> bool:
        """
        Check whether ``RAISERROR (...)`` carries the ``LOG`` option.

        :param words: The upper-cased first word of each token, empty for
            literals and quoted names
        :param index: The position of the ``RAISERROR`` token
        :return: True if the options after the argument list include ``LOG``
        """
        if words[index + 1 : index + 2] != ["("]:
            return False
        depth = 0
        for position in range(index + 1, len(words)):
            depth += {"(": 1, ")": -1}.get(words[position], 0)
            if not depth:
                break
        # `WITH` then option names separated by commas; the list ends at the
        # first name that no comma follows.
        options = words[position + 1 :]
        if options[:1] != ["WITH"]:
            return False
        names = options[1::2]
        separators = options[2::2] + [""]
        listed = next(i for i, separator in enumerate(separators) if separator != ",")
        return "LOG" in names[: listed + 1]

    @staticmethod
    def _tsql_before_top_operand(tokens: list[Token], position: int) -> int:
        """
        Step back over a ``TOP`` operand: a number or ``(expression)``.

        :param tokens: The tokens of the text sent to the server
        :param position: The position where the operand would end
        :return: The position before the operand; ``position`` itself when no
            operand ends there, and -1 when its parentheses are unbalanced
        """
        if position < 0:
            return position
        if tokens[position].token_type == TokenType.NUMBER:
            return position - 1
        if tokens[position].token_type != TokenType.R_PAREN:
            return position
        depth = 0
        for start in range(position, -1, -1):
            if tokens[start].token_type == TokenType.R_PAREN:
                depth += 1
            elif tokens[start].token_type == TokenType.L_PAREN:
                depth -= 1
            if not depth:
                return start - 1 if start < position else position
        return -1

    def _tsql_in_name_position(
        self,
        tokens: list[Token],
        words: list[str],
        index: int,
    ) -> bool:
        """
        Check whether an unreserved word sits where only a name can.

        That is the first item of a select list, or the word after ``AS``,
        ``SELECT``, ``FROM``, ``JOIN``, ``DISTINCT`` or a comma: no statement
        starts there. Literals and quoted names carry no word, so a string
        spelled like one of those keywords does not count.

        :param tokens: The tokens of the text sent to the server
        :param words: The upper-cased first word of each token, empty for
            literals and quoted names
        :param index: The position of the candidate token
        :return: True if the token can only be a name
        """
        return (
            index > 0 and words[index - 1] in self._TSQL_NAME_POSITION_WORDS
        ) or self._tsql_starts_select_list(tokens, words, index)

    def _tsql_starts_select_list(
        self,
        tokens: list[Token],
        words: list[str],
        index: int,
    ) -> bool:
        """
        Check whether a token is the first item of a ``SELECT`` list.

        That is the token after ``SELECT [ALL | DISTINCT]`` and an optional
        ``TOP n`` or ``TOP (expression)``, which ``PERCENT`` and ``WITH TIES``
        can follow.

        :param tokens: The tokens of the text sent to the server
        :param words: The upper-cased first word of each token, empty for
            literals and quoted names
        :param index: The position of the candidate token
        :return: True if the token starts a select list
        """

        def word(position: int) -> str:
            return words[position] if position >= 0 else ""

        position = index - 1
        if word(position) == "TIES" and word(position - 1) == "WITH":
            position -= 2
        if word(position) == "PERCENT":
            position -= 1
        operand_end = position
        position = self._tsql_before_top_operand(tokens, position)
        if position < operand_end or operand_end < index - 1:
            # An operand, `PERCENT` or `WITH TIES` only belongs to a `TOP`.
            if position == operand_end or word(position) != "TOP":
                return False
            position -= 1
        if word(position) in {"ALL", "DISTINCT"}:
            position -= 1
        return word(position) == "SELECT"

    def _tsql_set_changes_session(
        self,
        tokens: list[Token],
        words: list[str],
        index: int,
    ) -> bool:
        """
        Check whether a ``SET`` switches identity or a session mode.

        ``SET a, b ON`` sets several options at once, so every option in the
        comma-separated list is checked.

        :param tokens: The tokens of the text sent to the server
        :param words: The upper-cased first word of each token
        :param index: The position of the ``SET`` token
        :return: True if the ``SET`` names an identity or session-mode option
        """
        options = self._TSQL_IDENTITY_SET_OPTIONS | self._TSQL_SESSION_MODE_SET_OPTIONS
        position = index + 1
        while position < len(words):
            if words[position] in options:
                return True
            if not (
                position + 1 < len(tokens)
                and tokens[position + 1].token_type == TokenType.COMMA
            ):
                return False
            position += 2
        return False

    def _is_tsql_use_query_hint(
        self,
        previous: Token | None,
        following: Token | None,
    ) -> bool:
        """
        Recognize ``USE PLAN`` / ``USE HINT`` inside an ``OPTION (...)`` clause.

        :param previous: The token before ``USE``
        :param following: The token after ``USE``
        :return: True for a query hint rather than a database switch, which
            ``USE [plan]`` still is
        """
        return (
            previous is not None
            and previous.token_type in {TokenType.L_PAREN, TokenType.COMMA}
            and following is not None
            and following.token_type not in self._TSQL_LITERAL_TOKEN_TYPES
            and following.text.upper() in {"HINT", "PLAN"}
        )

    def get_client_file_transfer_command(self) -> str | None:
        """
        Return the client-side file-transfer command head, if this is one.

        :return: The uppercased command head (e.g. ``"PUT"``), else ``None``.
        """
        # Three shapes to cover: sqlglot models only the quoted-path forms
        # structurally (``PUT 'file://...' @s`` -> ``exp.Put``, whose ``key`` is
        # the head lowercased); every other form falls back to an opaque
        # ``exp.Command``; and a nested body executes for real yet is invisible
        # to both, so it is scanned as raw text, as ``changes_search_path``
        # does for its own forms.
        if isinstance(self._parsed, (exp.Put, exp.Get)):
            return self._parsed.key.upper()
        if (head := self._command_head()) in self._CLIENT_FILE_TRANSFER_COMMAND_NAMES:
            return head
        if (body := self._nested_body_text) and (
            match := self._CLIENT_FILE_TRANSFER_NESTED_BODY_RE.search(body)
        ):
            return match.group(1).upper()
        return None

    def is_destructive(self) -> bool:
        """
        Check if the statement is destructive DDL (DROP, TRUNCATE, ALTER).

        Unlike ``is_mutating()``, this excludes non-destructive DML
        (INSERT, UPDATE, DELETE, MERGE) and CREATE.

        :return: True if the statement is destructive DDL.
        """
        destructive_nodes = (
            exp.Drop,
            exp.TruncateTable,
            exp.Alter,
        )

        for node_type in destructive_nodes:
            if self._parsed.find(node_type):
                return True

        # Handle ALTER parsed as Command (Oracle, MS SQL dialects)
        if isinstance(self._parsed, exp.Command) and self._parsed.name == "ALTER":
            return True  # pragma: no cover

        return False

    def format(self, comments: bool = True) -> str:
        """
        Pretty-format the SQL statement.
        """
        return _normalized_generator(
            self._dialect,
            pretty=True,
            comments=comments,
        ).generate(self._parsed, copy=True)

    def format_select_clause(
        self, *, orderby: bool = False, apply_dialect: bool = True
    ) -> str:
        """Unwrap a synthetic SELECT using its parsed projection or ORDER BY nodes.

        Extract clauses structurally so keywords inside comments are never wrappers.
        Disable dialect rewrites when unwrapping sanitize_clause's neutral output.
        """
        if not isinstance(self._parsed, exp.Select):
            raise SupersetParseError("Expected a SELECT statement")
        select = self._parsed
        clause = select.args.get("order") if orderby else select
        if clause is None:
            raise SupersetParseError("Expected an ORDER BY clause")
        expressions = [expression.copy() for expression in clause.expressions]
        if expressions:
            expressions[0].add_comments(select.comments)
        generator = _normalized_generator(
            self._dialect if apply_dialect else None, pretty=False, comments=True
        )
        result = ", ".join(generator.generate(expression) for expression in expressions)
        if not orderby and (distinct := select.args.get("distinct")):
            result = f"{generator.generate(distinct.copy())} {result}"
        return result

    def get_settings(self) -> dict[str, str | bool]:
        """
        Return the settings for the SQL statement.

            >>> statement = SQLStatement("SET foo = 'bar'")
            >>> statement.get_settings()
            {"foo": "'bar'"}

        """
        return {
            eq.this.sql(
                dialect=self._dialect,
                comments=False,
            ): eq.expression.sql(comments=False)
            for set_item in self._parsed.find_all(exp.SetItem)
            for eq in set_item.find_all(exp.EQ)
        }

    def optimize(self) -> SQLStatement:
        """
        Return optimized statement.
        """
        # only optimize statements that have a custom dialect
        if not self._dialect:
            return SQLStatement(ast=self._parsed.copy(), engine=self.engine)

        optimized = pushdown_predicates(self._parsed, dialect=self._dialect)

        return SQLStatement(ast=optimized, engine=self.engine)

    def get_disallowed_functions(self, functions: set[str]) -> set[str]:
        """
        Return the subset of ``functions`` referenced by this statement.

        :param functions: Set of function names to check for
        :return: The matched entries, in their original denylist form
        """
        # Build the set of SQL-level function names present in the AST. For
        # Anonymous nodes the name is stored directly; for named Func nodes we
        # use sql_name(). We also add dialect parser aliases so that functions
        # that are normalised by a dialect (e.g. VERSION() -> CurrentVersion in
        # Postgres, sql_name = CURRENT_VERSION) can still be matched by their
        # original SQL name.
        dialect_cls = Dialect.get_or_raise(self._dialect) if self._dialect else None
        parser_cls = getattr(dialect_cls, "parser_class", None) if dialect_cls else None
        parser_functions: dict[str, Any] = (
            getattr(parser_cls, "FUNCTIONS", {}) if parser_cls is not None else {}
        )

        present: set[str] = set()
        for function in self._parsed.find_all(exp.Func):
            sql_name = function.sql_name()
            if sql_name != "ANONYMOUS":
                present.add(sql_name)
                # Add any dialect-level aliases that resolve to the same class
                # (e.g. 'VERSION' -> CurrentVersion when dialect is Postgres).
                func_type = type(function)
                for key, builder in parser_functions.items():
                    try:
                        if builder.__self__ is func_type:
                            present.add(key)
                    except AttributeError:
                        pass
            else:
                if _is_dotted_call(function):
                    present.add(_call_path(function.parent)[-1])
                else:
                    present.add(_strip_db_link(function.name).upper())

        if self._dialect == Dialects.ORACLE:
            present |= self._get_oracle_package_calls()

        # MySQL `@@<name>` syntax (also Oracle/SQL-Server `@@name`) parses as
        # `exp.SessionParameter`, which is *not* a subclass of `exp.Func`, so
        # the walk above misses it. Include those names so denylist entries
        # like `version` or `hostname` match `SELECT @@version`.
        for param in self._parsed.find_all(exp.SessionParameter):
            present.add(param.name.upper())

        present |= self._get_bare_function_names()

        return {function for function in functions if function.upper() in present}

    def _get_bare_function_names(self) -> set[str]:
        """
        Return the names of functions referenced without call syntax.

        Covers niladic functions written without parentheses and statement
        forms that sqlglot does not parse into ``exp.Func`` nodes.

        :return: Uppercased function names
        """
        names: set[str] = set()

        # Niladic functions written without parentheses (e.g. ``SELECT user`` in
        # Postgres) parse as column references, so match the dialect's reserved
        # keywords when they appear unquoted and unqualified.
        if keywords := NILADIC_FUNCTION_KEYWORDS.get(self._dialect):
            for column in self._parsed.find_all(exp.Column):
                identifier = column.this
                if (
                    isinstance(identifier, exp.Identifier)
                    and not identifier.quoted
                    and not column.table
                    and (name := identifier.name.upper()) in keywords
                ):
                    names.add(name)
                    names.update(keywords[name])

        # Some of those keywords parse into function nodes instead, named after
        # the node rather than the keyword (Oracle ``USER`` is ``CURRENT_USER``).
        if nodes := NILADIC_FUNCTION_NODES.get(self._dialect):
            for node in self._parsed.find_all(*nodes):
                name = nodes[type(node)]
                names.add(name)
                names.update((keywords or {}).get(name, set()))

        # Statements such as ``KILL 123`` parse to statement nodes, and syntax
        # sqlglot does not model falls back to ``exp.Command``; neither is an
        # ``exp.Func``, so match them by their leading keyword.
        if self._parsed.find(exp.Kill):
            names.add("KILL")
        for command in self._parsed.find_all(exp.Command):
            names.add(command.name.upper())

        return names

    def _get_oracle_package_calls(self) -> set[str]:
        """
        Return the package and ``PACKAGE.FUNCTION`` of each Oracle package call.

        A call without parentheses (``UTL_INADDR.GET_HOST_NAME``) parses as a
        column; it is told apart from a column reference by a qualifier that
        names no table, alias or CTE in the statement.
        """
        sources = {
            node.alias_or_name.upper()
            for node in self._parsed.find_all(exp.Table, exp.TableAlias)
        }
        paths = [
            _call_path(node.parent)
            for node in self._parsed.find_all(exp.Anonymous)
            if _is_dotted_call(node)
        ]
        paths += [
            path
            for column in self._parsed.find_all(exp.Column)
            if len(path := _call_path(column)) > 1 and path[-2] not in sources
        ]
        return {
            name
            for *qualifiers, leaf in paths
            if qualifiers and qualifiers[-1]
            for name in (qualifiers[-1], f"{qualifiers[-1]}.{leaf}")
        }

    def check_tables_present(
        self, tables: set[str], default_schema: str | None = None
    ) -> bool:
        """
        Check if any of the given tables are present in the statement.

        Denylist entries may be bare (``pg_stat_activity``) or
        schema-qualified (``information_schema.tables``). Bare entries
        match by table name regardless of schema; qualified entries
        require the schema to match too. This lets us block all access
        to ``information_schema`` without also blocking any
        user-authored table that happens to be named ``tables``.

        :param tables: Set of table names to check for (case-insensitive)
        :param default_schema: Schema unqualified references resolve to at
            runtime (e.g. the session ``search_path`` / selected schema)
        :return: True if any of the given tables is referenced
        """
        # no ``catalog_schemas``: a ``catalog..table`` reference matches a qualified
        # entry by name in any schema, which errs toward a match (nothing in
        # production calls this; the denylist callers use ``get_disallowed_tables``)
        return bool(self.get_disallowed_tables(tables, default_schema))

    @staticmethod
    def _normalize_setting_name(name: str) -> str:
        """
        Strip the quoting a setting name may carry and case-fold it.

        Quoted and bare spellings are equivalent in Postgres (``SET
        "search_path" = ...``), so every comparison goes through this.
        """
        return name.strip("\"'").lower()

    def _leading_setting_name(self, head: str) -> str | None:
        """
        Return the name of the setting an opaque ``SET``/``RESET`` addresses.

        Exotic forms (e.g. ``SET search_path TO "$user", public`` or ``SET
        SCHEMA 'x'``) fall back to an opaque ``exp.Command`` and never reach
        ``get_settings()``. Reading only the leading name keeps a statement
        whose *value* merely contains a setting name (``SET ROLE
        my_search_path_role``) from being misclassified.

        :param head: The command keyword the statement must lead with
        :return: The setting name, lowercased and stripped of any quoting, or
            ``None`` when this is not an opaque command with that head
        """
        if self._command_head() != head:
            return None
        tokens = str(self._parsed.expression).replace("=", " ").split()
        while tokens and tokens[0].upper() in {"SESSION", "LOCAL", "CURRENT"}:
            tokens.pop(0)
        return self._normalize_setting_name(tokens[0]) if tokens else None

    def _may_rebind_via_set_config(self) -> bool:
        """
        Return True if a ``set_config()`` call may rebind ``search_path``.

        The call rebinds the search path without a ``SET`` statement, so it
        never reaches ``get_settings()`` and has to be found on the parsed
        tree. PostgreSQL evaluates the setting name as an expression, so a
        non-literal name (e.g. ``set_config('search_' || 'path', ...)``)
        cannot be resolved statically and is reported as a rebind too.
        """
        for func in self._parsed.find_all(exp.Anonymous):
            if func.name.lower() != "set_config":
                continue
            setting = func.expressions[0] if func.expressions else None
            if (
                not isinstance(setting, exp.Literal)
                or setting.name.lower() == "search_path"
            ):
                return True
        return False

    def changes_search_path(self) -> bool:
        """
        Return True if the statement changes the session ``search_path``.

        A rebind makes unqualified references in later statements resolve to a
        schema other than the caller's ``default_schema``, so denylist matching
        against ``default_schema`` alone becomes unreliable once such a
        statement is present. Detection errs towards ``True`` where the setting
        name or the statement body can't be resolved statically.
        """
        # `SET search_path = schema` (and the `TO`/`SESSION`/`LOCAL` variants)
        # parse as a structured exp.Set, surfaced by get_settings(). Strip any
        # identifier quoting so `SET "search_path" = ...` (equivalent to the
        # unquoted form in Postgres) is still recognized.
        if any(
            self._normalize_setting_name(key) == "search_path"
            for key in self.get_settings()
        ):
            return True
        if self._may_rebind_via_set_config():
            return True
        # `EXPLAIN ANALYZE <statement>` runs the body, so a rebind inside it
        # takes effect even though the wrapper hides it from the scan above.
        inner = self._classify_explain_analyze_body(SQLStatement.changes_search_path)
        if inner is not None:
            return inner
        if (setting := self._leading_setting_name("SET")) is not None:
            return setting == "search_path"
        # `RESET search_path` (and `RESET ALL`) restores the server default,
        # which is a rebind just as much as setting an explicit value: the
        # default need not be the schema the caller selected.
        if (setting := self._leading_setting_name("RESET")) is not None:
            return setting in {"search_path", "all"}
        # A nested body is not re-parseable, so a rebind inside it stays
        # invisible to the scans above. Match its raw text instead, erring
        # towards a match: `set_config` is matched alongside `search_path`
        # because a computed setting name never spells the latter
        # contiguously. Whole-word matching keeps an unrelated identifier that
        # merely embeds one of them (`reset_config`) from being flagged.
        body = self._nested_body_text
        return bool(
            body and re.search(r"\b(search_path|set_config)\b", body, re.IGNORECASE)
        )

    def changes_default_schema(self) -> bool:
        """
        Return True if the statement rebinds default schema resolution.

        Covers ``USE`` statements (MySQL-, Doris- and Snowflake-family
        engines) and ``SET [CURRENT] SCHEMA`` / ``SET CATALOG`` variants, in
        addition to anything that changes the Postgres ``search_path``.
        Unqualified table names in later statements on the same cursor then
        resolve against a different schema.
        """
        for use in self._parsed.find_all(exp.Use):
            kind = use.args.get("kind")
            # `USE WAREHOUSE ...` selects compute, not a namespace, and does
            # not affect how table names resolve.
            if kind and kind.name.upper() == "WAREHOUSE":
                continue
            return True
        # `SET SCHEMA 'x'` / `SET CATALOG 'x'` rebind resolution through a
        # structured setting rather than a search path.
        rebinding_settings = {
            "schema",
            "current_schema",
            "current schema",
            "catalog",
        }
        if any(
            self._normalize_setting_name(key) in rebinding_settings
            for key in self.get_settings()
        ):
            return True
        # The same forms falling back to an opaque exp.Command.
        if self._leading_setting_name("SET") in rebinding_settings:
            return True
        # `SET SCHEMA 'x'` rebinds resolution exactly as `SET search_path TO x`
        # does, so a nested body carrying one is matched on the raw text, as
        # `changes_search_path` does for its own forms. Unlike a search path,
        # a schema is named all over ordinary SQL, so the `SET` head is
        # required: a body that merely creates or references one is not a
        # rebind. The optional qualifier mirrors the tokens the non-nested
        # path strips, so `SET LOCAL SCHEMA` is matched in either position.
        body = self._nested_body_text
        if body and re.search(
            r"\bset\s+(?:(?:session|local|current)\s+)?(?:schema|catalog)\b",
            body,
            re.IGNORECASE,
        ):
            return True
        # An `EXPLAIN ANALYZE` body runs for real, so the rebind it carries
        # takes effect. Recursing with this method rather than deferring to
        # `changes_search_path` keeps the forms above visible through the
        # wrapper too.
        inner = self._classify_explain_analyze_body(SQLStatement.changes_default_schema)
        if inner is not None:
            return inner
        return self.changes_search_path()

    def has_quoted_table_location(self) -> bool:
        """Return whether a table has a quoted catalog or schema identifier."""
        for table in self._parsed.find_all(exp.Table):
            for identifier_name in ("catalog", "db"):
                identifier = table.args.get(identifier_name)
                if isinstance(identifier, exp.Identifier) and identifier.args.get(
                    "quoted"
                ):
                    return True
        return False

    def is_show_statement(self) -> bool:
        """Return whether this is a SHOW metadata statement."""
        return isinstance(self._parsed, exp.Show)

    def get_disallowed_tables(
        self,
        tables: set[str],
        default_schema: str | None = None,
        schema_indeterminate: bool = False,
        catalog_schemas: Mapping[str, str | None] | None = None,
    ) -> set[str]:
        """
        Return the subset of ``tables`` referenced by this statement.

        Matching mirrors :meth:`check_tables_present`: bare entries match by
        table name regardless of schema, while schema-qualified entries
        require the schema to match too. Entries are returned in their
        original denylist form so callers can report exactly which
        denylisted tables were hit.

        A reference without an explicit schema is resolved against
        ``default_schema`` when one is supplied, so an unqualified ``tables``
        run under ``search_path = information_schema`` still matches the
        ``information_schema.tables`` entry, while the same name under a
        user schema does not.

        :param tables: Set of table names to check for (case-insensitive)
        :param default_schema: Schema unqualified references resolve to at
            runtime (e.g. the session ``search_path`` / selected schema)
        :param schema_indeterminate: When True, the effective ``search_path``
            cannot be pinned to ``default_schema`` (e.g. the script contains a
            ``SET search_path``), so an unqualified reference is matched
            against the bare-name portion of schema-qualified entries too, to
            avoid bypassing a qualified denylist entry
        :param catalog_schemas: The schema a reference naming a catalog but no
            schema (``catalog..table``) is read from, by lower-cased catalog. Such
            a reference isn't read from ``default_schema``, which is the schema of
            the catalog the query runs in, so it's matched against the schema its
            catalog gives it, and against the bare-name portion of every
            schema-qualified entry when the catalog isn't in the mapping, or has
            no schema in it, as the schema is then unknown
        :return: The matched entries, in their original denylist form
        """
        fallback = default_schema.lower() if default_schema else None
        present_bare: set[str] = set()
        present_qualified: set[str] = set()
        present_unqualified: set[str] = set()
        present_unresolved: set[str] = set()
        for t in self.tables:
            bare = t.table.lower()
            present_bare.add(bare)
            if t.schema:
                present_qualified.add(f"{t.schema.lower()}.{bare}")
                # Also index the fully-qualified (catalog.schema.table) form so a
                # three-part denylist entry can match; without this, qualified
                # entries deeper than schema.table would silently never match.
                if t.catalog:
                    present_qualified.add(
                        f"{t.catalog.lower()}.{t.schema.lower()}.{bare}"
                    )
            elif t.catalog:
                # read from the schema its catalog gives it, not from the schema
                # the query's own catalog defaults to
                present_unqualified.add(bare)
                if catalog_schema := (catalog_schemas or {}).get(t.catalog.lower()):
                    present_qualified.add(f"{catalog_schema.lower()}.{bare}")
                    present_qualified.add(
                        f"{t.catalog.lower()}.{catalog_schema.lower()}.{bare}"
                    )
                else:
                    present_unresolved.add(bare)
            else:
                present_unqualified.add(bare)
                # An unqualified reference can only be resolved against a known
                # default schema. When ``default_schema`` is None (the runtime
                # search_path is unknown to us), a qualified denylist entry is
                # matched only via the ``schema_indeterminate`` bare-name
                # fallback below, never here, this is an inherent limit of static
                # analysis without the live search_path.
                if fallback:
                    present_qualified.add(f"{fallback}.{bare}")
        return _match_denylist_entries(
            tables,
            present_bare,
            present_qualified,
            # references a schema-qualified entry matches by table name alone
            present_unresolved
            | (present_unqualified if schema_indeterminate else set()),
        )

    def _has_limit_by(self) -> bool:
        """
        Check if the statement has a ClickHouse `LIMIT ... BY` clause.

        `LIMIT n BY <cols>` keeps `n` rows *per group*, so it is a de-duplication
        clause rather than a row cap. sqlglot models the `BY` columns as the
        `expressions` of the root `Limit` node, or of the root `Offset` node for
        the `LIMIT n OFFSET m BY x` and `LIMIT m, n BY x` spellings.

        :return: True if the statement's limit or offset carries `BY` columns.
        """
        for arg in ("limit", "offset"):
            node = self._parsed.args.get(arg)
            if isinstance(node, exp.Expression) and node.expressions:
                return True

        return False

    def get_limit_value(self) -> int | None:
        """
        Return a fixed outer `LIMIT`, `TOP`, or `FETCH` row count, if known.
        """
        # `LIMIT 2 BY id` bounds each group, not the result set, so reporting 2
        # here would make `_set_query_limit()` clamp the whole query to 2 rows.
        if self._has_limit_by():
            return None

        if limit_node := self._parsed.args.get("limit"):
            options = limit_node.args.get("limit_options")
            if options and (
                options.args.get("percent") or options.args.get("with_ties")
            ):
                return None
            if isinstance(limit_node, exp.Fetch):
                literal = limit_node.args.get("count")
                # FETCH FIRST ROW ONLY has an implicit count of one.
                if literal is None:
                    return 1
            else:
                literal = limit_node.args.get("expression")
            while isinstance(literal, exp.Paren):
                literal = literal.this
            if isinstance(literal, exp.Literal) and literal.is_int:
                return int(literal.name)

        return self._get_rownum_limit()

    def _get_rownum_limit(self) -> int | None:
        """
        Return the row cap of a top-level Oracle `ROWNUM` filter, if any.

        Oracle releases before 12c have no `FETCH FIRST`, so a `ROWNUM <= n`
        condition in the outer `WHERE` is how a query caps its rows there. It is
        also the shape `set_limit_value()` produces with `WRAP_ROWNUM`. Only
        conditions that are `AND`-ed into the filter count: under an `OR` the
        comparison no longer bounds the result.
        """
        if self._dialect != Dialects.ORACLE or not isinstance(self._parsed, exp.Select):
            return None

        where = self._parsed.args.get("where")
        if where is None:
            return None

        conditions = _flatten_and(where.this)
        caps = []
        for predicate in conditions:
            predicate = predicate.unnest()
            if isinstance(predicate, (exp.LTE, exp.LT)):
                rownum, bound = predicate.this, predicate.expression
            elif isinstance(predicate, (exp.GTE, exp.GT)):
                bound, rownum = predicate.this, predicate.expression
            else:
                continue

            rownum = rownum.unnest()
            bound = bound.unnest()
            if (
                isinstance(rownum, exp.Column)
                and not rownum.table
                # A quoted "rownum" is a column of that name, not the pseudocolumn.
                and not rownum.this.quoted
                and rownum.name.upper() == "ROWNUM"
                and isinstance(bound, exp.Literal)
                and bound.is_int
            ):
                # `ROWNUM < n` keeps one row fewer than `ROWNUM <= n`.
                strict = isinstance(predicate, (exp.LT, exp.GT))
                caps.append(max(int(bound.name) - strict, 0))

        return min(caps, default=None)

    def cap_limit_value(
        self,
        limit: int,
        method: LimitMethod = LimitMethod.FORCE_LIMIT,
    ) -> None:
        """Preserve complex limits, using a SQL cap only when safe to wrap."""
        if (
            self._parsed.args.get("limit") is not None
            and self.get_limit_value() is None
            and method in {LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL}
            and isinstance(self._parsed, exp.Query)
        ):
            # SQL Server derived tables reject unnamed or duplicate output
            # columns, including names hidden behind stars. Preserve the SQL
            # restriction and let the executor cap returned rows instead.
            if self._dialect == Dialects.TSQL:
                return

            if self._dialect == Dialects.ORACLE:
                # The derived-table wrapper rejects duplicate output names
                # with ORA-00918, which `FETCH FIRST ... PERCENT`/`WITH TIES`
                # accepts unwrapped. Rename repeated names the way the
                # `ROWNUM` wrapper does; where the names can't be made
                # unique (qualified stars, repeated unaliased expressions),
                # preserve the restriction and let the executor cap rows.
                if _oracle_wrap_may_reject_output_names(self._parsed):
                    return
                _deduplicate_oracle_output_names(self._parsed)

            # PERCENT, WITH TIES and expressions aren't fixed row counts. Keep
            # them intact: replacing them could enlarge a smaller result set.
            self.set_limit_value(limit, LimitMethod.WRAP_SQL)
            subquery = self._parsed.args["from_"].this
            # Oracle requires unquoted identifiers to start with a letter, so
            # the alias is quoted there (ORA-00911 otherwise).
            subquery.set(
                "alias",
                exp.TableAlias(
                    this=exp.to_identifier(
                        "__superset_limit",
                        quoted=self._dialect == Dialects.ORACLE,
                    )
                ),
            )
        else:
            super().cap_limit_value(limit, method)

    def cast_round_arguments_to_numeric(self, *, widen_real: bool = False) -> bool:
        """Cast one two-argument ROUND for a missing PostgreSQL signature.

        Call only after the server rejects ROUND(real/double precision, integer)
        and the engine spec opts into unconstrained NUMERIC. A successful query
        must never be rewritten: other servers can default DECIMAL to scale zero.
        Multiple ROUND operands are ambiguous without database type information,
        so leave those queries unchanged. Widen real to double precision first
        to avoid PostgreSQL's six-significant-digit real-to-numeric conversion.

        :returns: Whether the statement was changed.
        """
        rounds = [
            node
            for node in self._parsed.find_all(exp.Round)
            if node.args.get("decimals") is not None
        ]
        if len(rounds) != 1 or (value := rounds[0].this) is None:
            return False
        unwrapped = value
        while isinstance(unwrapped, exp.Paren):
            unwrapped = unwrapped.this
        if isinstance(unwrapped, exp.Cast) and unwrapped.to.is_type(
            exp.DataType.Type.DECIMAL
        ):
            return False
        if widen_real:
            value = exp.Cast(
                this=value, to=exp.DataType.build(exp.DataType.Type.DOUBLE)
            )
        rounds[0].set(
            "this",
            exp.Cast(this=value, to=exp.DataType.build(exp.DataType.Type.DECIMAL)),
        )
        return True

    def set_limit_value(
        self,
        limit: int,
        method: LimitMethod = LimitMethod.FORCE_LIMIT,
    ) -> None:
        """
        Modify the `LIMIT` or `TOP` value of the SQL statement inplace.
        """
        # Only query expressions -- `SELECT`, `UNION`, subqueries -- can carry a
        # limit. Everything else (`SHOW`, `DESCRIBE`, `SET`, `USE`, `GRANT`, and
        # anything sqlglot falls back to parsing as an opaque `Command`) has no
        # `LIMIT` slot, so it is left untouched.
        #
        # `apply_limit()` only skips *mutating* statements, so read-only metadata
        # statements do reach this method. Forcing a limit into one rewrites it
        # into something the engine never asked for: on MySQL/StarRocks a `SHOW`
        # renders with two `LIMIT` keywords and is rejected outright ("Getting
        # syntax error ... Unexpected input 'LIMIT'"), and `WRAP_SQL` buries it
        # in `SELECT * FROM (SHOW DATABASES)`. Dialects that would render a
        # valid `SHOW ... LIMIT` are skipped too: `SHOW` returns bounded
        # metadata, so there is nothing to truncate.
        #
        # The guard is on the node category rather than an `exp.Show`
        # special-case so it holds for every non-query statement, including ones
        # whose generators may learn to render a `limit` arg in a later sqlglot.
        if not isinstance(self._parsed, exp.Query):
            return

        # Oracle only gained `FETCH FIRST` in 12c, and that is how sqlglot
        # renders every Oracle limit, so on 10g and 11g a limited query fails
        # with "ORA-00933: SQL command not properly ended". There, cap the rows
        # by filtering the original query on `ROWNUM` from outside. `ROWNUM` is
        # assigned after the inner `ORDER BY` runs, so the first `n` rows are
        # still the top `n`. SQLAlchemy uses the same rewrite for pre-12c
        # servers. The wrapper rejects duplicate output column names (ORA-00918)
        # on 11g and 23ai alike, so they are renamed first, and later releases
        # keep `FETCH FIRST`, which accepts them.
        if method == LimitMethod.WRAP_ROWNUM:
            inner = self._parsed.copy()
            # Keep CTEs at statement level rather than inside the derived table.
            cte = inner.args.pop("with_", None)
            _deduplicate_oracle_output_names(inner)
            wrapper = exp.Select(
                expressions=[exp.Star()],
                from_=exp.From(this=exp.Subquery(this=inner)),
                where=exp.Where(
                    this=exp.LTE(
                        this=exp.column("ROWNUM"),
                        expression=exp.Literal.number(limit),
                    )
                ),
            )
            if cte:
                wrapper.set("with_", cte)

            self._parsed = wrapper
            return

        # A ClickHouse `LIMIT ... BY` occupies the very `limit`/`offset` slot that
        # `FORCE_LIMIT` overwrites, so forcing a row cap in place would drop the
        # `BY` grouping and silently change what the query returns. The cap can't
        # be appended alongside it either -- sqlglot rejects ClickHouse's native
        # `LIMIT n BY x LIMIT m` with "Found multiple 'LIMIT' clauses" -- so it
        # goes on a wrapping query instead, exactly as `WRAP_SQL` does.
        if method == LimitMethod.FORCE_LIMIT and not self._has_limit_by():
            self._parsed.args["limit"] = exp.Limit(
                expression=exp.Literal(this=str(limit), is_string=False)
            )
        elif method in {LimitMethod.FORCE_LIMIT, LimitMethod.WRAP_SQL}:
            inner = self._parsed.copy()
            wrapper = exp.Select(
                expressions=[exp.Star()],
                limit=exp.Limit(
                    expression=exp.Literal(this=str(limit), is_string=False)
                ),
                from_=exp.From(this=exp.Subquery(this=inner)),
            )

            # `FORMAT` and `SETTINGS` configure the query rather than produce
            # rows, and only mean what they say at the top level: ClickHouse
            # rejects `FORMAT` inside a subquery outright, and a nested
            # `SETTINGS` binds to that subquery alone, so top-level-only settings
            # such as `extremes` would quietly stop applying. Moving them onto
            # the wrapper keeps their original whole-query scope. Row-producing
            # modifiers stay in the subquery, where ClickHouse keeps honoring
            # them: a wrapped `WITH TOTALS` query still emits its totals block,
            # and `WITH ROLLUP`/`WITH CUBE` still emit their extra rows.
            # Keep CTEs and top-level modifiers at statement level rather than
            # inside the derived table.
            for modifier in ("with_", "format", "settings"):
                if value := inner.args.pop(modifier, None):
                    wrapper.set(modifier, value)

            self._parsed = wrapper
        else:  # method == LimitMethod.FETCH_MANY
            pass

    def has_cte(self) -> bool:
        """
        Check if the statement has a CTE.

        :return: True if the statement has a CTE at the top level.
        """
        return bool(self._parsed.args.get("with_"))

    def remove_unbounded_top_level_order_by(self) -> bool:
        """Drop ordering that becomes invalid when this query is embedded."""
        if (
            self._parsed.args.get("order")
            and not self._parsed.args.get("limit")
            and not self._parsed.args.get("offset")
            and not self._parsed.args.get("for_")
        ):
            self._parsed.set("order", None)
            return True
        return False

    def as_cte(self, alias: str = "__cte") -> SQLStatement:
        """
        Rewrite the statement as a CTE.

        This is needed by MS SQL when the query includes CTEs. In that case the CTEs
        need to be moved to the top of the query when we wrap it as a subquery when
        building charts.

        :param alias: The alias to use for the CTE.
        :return: A new SQLStatement with the CTE.
        """
        existing_ctes = self._parsed.args["with_"].expressions if self.has_cte() else []
        self._parsed.args["with_"] = None
        new_cte = exp.CTE(
            this=self._parsed.copy(),
            alias=exp.TableAlias(this=exp.Identifier(this=alias)),
        )
        return SQLStatement(
            ast=exp.With(expressions=[*existing_ctes, new_cte], this=None),
            engine=self.engine,
        )

    def as_create_table(self, table: Table, method: CTASMethod) -> SQLStatement:
        """
        Rewrite the statement as a `CREATE TABLE AS` statement.

        :param table: The table to create.
        :param method: The method to use for creating the table.
        :return: A new SQLStatement with the create table statement.
        """
        table_expr = exp.Table(
            this=exp.Identifier(this=table.table, quoted=True),
            db=exp.Identifier(this=table.schema, quoted=True) if table.schema else None,
            catalog=exp.Identifier(this=table.catalog, quoted=True)
            if table.catalog
            else None,
        )
        create_table = exp.Create(
            this=table_expr,
            kind=method.name,
            expression=self._parsed.copy(),
        )

        return SQLStatement(ast=create_table, engine=self.engine)

    def has_subquery(self) -> bool:
        """
        Check if the statement has a subquery.

        Covers explicit subqueries, set operations (``UNION``/``INTERSECT``/
        ``EXCEPT``), and any nested ``SELECT`` regardless of the top-level node
        type (e.g. when wrapped in parentheses or a set operation).

        :return: True if the statement has a subquery.
        """
        return (
            self.is_set_operation()
            or bool(self._parsed.find(exp.Subquery))
            or any(
                select != self._parsed for select in self._parsed.find_all(exp.Select)
            )
        )

    def is_set_operation(self) -> bool:
        """
        Check if the statement is a top-level set operation (UNION/INTERSECT/EXCEPT).
        """
        return isinstance(self._parsed, exp.SetOperation)

    @staticmethod
    def _outermost_select(parsed: exp.Expression | None) -> exp.Select | None:
        """
        The SELECT whose projections name a statement's result columns: the
        statement itself, or the left-most branch of a set operation.
        """
        while isinstance(parsed, (exp.SetOperation, exp.Subquery)):
            parsed = parsed.this
        return parsed if isinstance(parsed, exp.Select) else None

    def alias_unnamed_projections(self, sql: str, prefix: str) -> str:
        """
        Give every unnamed projection of the outermost SELECT the positional name
        the engine reports for it, as an explicit alias.

        Engines like Presto and Trino label an unaliased expression such as
        ``count(*)`` as ``_col0`` in the result set, but that label is for display
        only: an outer query cannot reference it. Aliasing the expression as
        ``<prefix><zero-based position>`` keeps the reported name and makes it
        referenceable once the statement is wrapped in a subquery.

        The aliases are inserted into the original text rather than regenerating
        the statement, since a round trip through SQLGlot can change what an
        expression means (Presto's ``log(10, x)`` comes back as ``LOG(x, 10)``).

        Only the outermost SELECT is changed; for a set operation that is its
        left-most branch, since the engine names the result columns from it. The
        SQL is returned unchanged when its projections include a star (the
        positions of the other expressions are then unknown), when it isn't a
        plain SELECT or set operation of SELECTs, when it already uses a name
        like ``<prefix><N>`` (which an added alias could shadow), or when the
        aliases can't be placed in the text with certainty. A projection whose
        place in the text can't be found (``NULL``, ``TRUE``, ``CURRENT_DATE``
        carry no token positions) is left unaliased; the others still get theirs.

        :param sql: The text this statement was parsed from
        :param prefix: The prefix of the engine's positional column names
        :return: The SQL with the aliases added, or ``sql`` unchanged
        """
        select = self._outermost_select(self._parsed)
        if select is None or select.is_star:
            return sql

        positional_name = re.compile(re.escape(prefix) + r"\d+", re.IGNORECASE)
        if any(
            positional_name.fullmatch(identifier.name)
            for identifier in self._parsed.find_all(exp.Identifier)
        ):
            return sql

        unnamed = [
            (position, projection)
            for position, projection in enumerate(select.expressions)
            # a column (possibly in parentheses) or a field access keeps its name
            if not isinstance(projection, exp.Alias)
            and not isinstance(projection.unnest(), (exp.Column, exp.Dot))
        ]
        if not unnamed:
            return sql

        try:
            tokens = Dialect.get_or_raise(SQLGLOT_DIALECTS.get(self.engine)).tokenize(
                sql
            )
        except (SqlglotError, ValueError):
            return sql

        aliases = {position: f"{prefix}{position}" for position, _ in unnamed}
        insertions: list[tuple[int, str]] = []
        for position, projection in unnamed:
            end = _projection_end(tokens, projection)
            if end is None:
                # nothing to anchor an alias on (e.g. NULL, TRUE, CURRENT_DATE)
                del aliases[position]
                continue
            insertions.append((end, aliases[position]))

        aliased = sql
        for end, alias in sorted(insertions, reverse=True):
            aliased = f"{aliased[:end]} AS {alias}{aliased[end:]}"
        return aliased if self._has_aliases(aliased, aliases) else sql

    def _has_aliases(self, aliased: str, aliases: dict[int, str]) -> bool:
        """
        Whether ``aliased`` parses to this statement with the aliases applied, so
        a misplaced alias can never change the query. The statements are compared
        rendered, since an aliased subquery parses as a subquery with an alias
        rather than as an alias of a subquery.
        """
        expected = self._parsed.copy()
        expected_select = self._outermost_select(expected)
        if expected_select is None:
            return False
        for position, alias in aliases.items():
            projection = expected_select.expressions[position]
            projection.replace(exp.alias_(projection.copy(), alias))
        try:
            reparsed = self._parse(aliased, self.engine)
        except SupersetParseError:
            return False
        dialect = SQLGLOT_DIALECTS.get(self.engine)
        return len(reparsed) == 1 and reparsed[0].sql(
            dialect=dialect, comments=False
        ) == expected.sql(dialect=dialect, comments=False)

    def get_unmodelled_functions(self) -> set[str]:
        """
        Return the names of function calls SQLGlot does not model.

        Such calls parse into ``exp.Anonymous`` and their behavior is opaque: a
        user-defined function or a dialect builtin such as ``query_to_xml`` or
        ``dblink`` can read tables named in string arguments, which ``tables``
        cannot report.

        :return: The function names, as written; a qualified call keeps its
            qualifier (``my_schema.my_function``) so it is never mistaken for a
            builtin of the same name
        """
        names: set[str] = set()
        for node in self._parsed.find_all(exp.Anonymous):
            parent = node.parent
            if isinstance(parent, exp.Dot) and parent.expression is node:
                names.add(f"{parent.this.sql()}.{node.name}")
            else:
                names.add(node.name)
        return names

    def has_dynamic_table_source(self) -> bool:
        """
        Check if the statement reads from something other than a named table.

        Table functions (``read_csv(...)``, ``generate_series(...)``) and
        dynamically named tables (``IDENTIFIER('t')``, Snowflake ``TABLE('t')``)
        carry no table name for ``tables`` to report.

        :return: True if any table source is not a plain named table
        """
        return (
            any(
                not isinstance(table.this, exp.Identifier)
                for table in self._parsed.find_all(exp.Table)
            )
            or self._parsed.find(exp.TableFromRows) is not None
        )

    def parse_predicate(self, predicate: str) -> exp.Expression:
        """
        Parse a predicate string into an AST.

        :param predicate: The predicate to parse.
        :return: The parsed predicate.
        """
        _check_script_length(predicate, self.engine)
        try:
            return sqlglot.parse_one(predicate, dialect=self._dialect)
        except sqlglot.errors.ParseError as ex:
            kwargs = (
                {
                    "highlight": ex.errors[0]["highlight"],
                    "line": ex.errors[0]["line"],
                    "column": ex.errors[0]["col"],
                }
                if ex.errors
                else {}
            )
            raise SupersetParseError(predicate, self.engine, **kwargs) from ex
        except sqlglot.errors.SqlglotError as ex:
            raise SupersetParseError(
                predicate,
                self.engine,
                message="Unable to parse predicate",
            ) from ex
        except Exception as ex:
            # Same as `_parse`: dialect-specific sqlglot transforms can raise
            # bare exceptions (AttributeError, IndexError, ...) on malformed
            # input instead of a SqlglotError subclass.
            raise SupersetParseError(
                predicate,
                self.engine,
                message="Unable to parse predicate",
            ) from ex

    def apply_rls(
        self,
        catalog: str | None,
        schema: str | None,
        predicates: dict[Table, list[exp.Expression]],
        method: RLSMethod,
        subquery_predicates: dict[Table, list[exp.Expression]] | None = None,
        catalog_schemas: Mapping[str, str | None] | None = None,
    ) -> bool:
        """
        Apply relevant RLS rules to the statement inplace.

        :param catalog: The default catalog for non-qualified table names
        :param schema: The default schema for non-qualified table names
        :param predicates: The rules to apply, by table.
        :param method: The method to use for applying the rules.
        :param subquery_predicates: The rules for tables read inside a sub-query
            (scalar, ``IN`` or ``EXISTS``, correlated or not) or a ``LATERAL``/
            ``CROSS APPLY`` body, which the enclosing query's own predicates don't
            reach. Defaults to ``predicates``.
        :param catalog_schemas: The schema a reference naming a catalog but no
            schema (``catalog..table``) is read from, by lower-cased catalog, or
            ``None`` when the catalog doesn't say. Without it such a reference
            defaults to ``schema``, like any other table.
        :returns: True if any rule was applied, False otherwise.
        """
        if not predicates and not subquery_predicates:
            return False

        if method not in _RLS_TRANSFORMERS:
            raise ValueError(f"Invalid RLS method: {method}")

        transformer_class = _RLS_TRANSFORMERS[method]
        transformer = transformer_class(catalog, schema, predicates, catalog_schemas)
        subquery_transformer = transformer
        scopes = _traverse_statement_scopes(self._parsed)
        subquery_scopes: set[int] = set()
        if subquery_predicates is not None:
            subquery_transformer = transformer_class(
                catalog, schema, subquery_predicates, catalog_schemas
            )
            subquery_scopes = _find_subquery_scopes(scopes)

        # Rewrite the real table reads -- the same set ``extract_tables_from_statement``
        # authorizes -- so the filtered set equals the authorized set. (A CTE reference
        # sharing a rule's table name is not a read here.)
        seen: set[int] = set()
        reads: list[tuple[exp.Table, RLSTransformer]] = []
        for scope in scopes:
            scope_transformer = (
                subquery_transformer if id(scope) in subquery_scopes else transformer
            )
            for source in _find_scope_table_reads(
                scope,
                self._dialect,
                self.engine in CTE_FORWARD_REFERENCE_ENGINES,
            ):
                # dedupe by identity: a correlated LATERAL reaches one node twice
                if id(source) not in seen:
                    seen.add(id(source))
                    reads.append((source, scope_transformer))

        # Wrap the deepest reads first: a parenthesised-join head carries its join in
        # its args, so wrapping an ancestor before its descendant would strand the
        # descendant read's replacement off the live tree.
        applied = False
        for node, node_transformer in sorted(
            reads, key=lambda read: read[0].depth, reverse=True
        ):
            applied = applied or node_transformer.get_predicate(node) is not None
            replacement = node_transformer(node)
            if replacement is not node:
                node.replace(replacement)

        return applied


class KQLSplitState(enum.Enum):
    """
    State machine for splitting a KQL script.

    The state machine keeps track of whether we're inside a string or not, so we
    don't split the script in a semi-colon that's part of a string.
    """

    OUTSIDE_STRING = enum.auto()
    INSIDE_SINGLE_QUOTED_STRING = enum.auto()
    INSIDE_DOUBLE_QUOTED_STRING = enum.auto()
    INSIDE_MULTILINE_STRING = enum.auto()


class KQLTokenType(enum.Enum):
    """
    Token types for KQL.
    """

    STRING = enum.auto()
    WORD = enum.auto()
    NUMBER = enum.auto()
    SEMICOLON = enum.auto()
    WHITESPACE = enum.auto()
    OTHER = enum.auto()


def classify_non_string_kql(text: str) -> list[tuple[KQLTokenType, str]]:
    """
    Classify non-string KQL.
    """
    tokens: list[tuple[KQLTokenType, str]] = []
    for m in re.finditer(r"[A-Za-z_][A-Za-z_0-9]*|\d+|\s+|.", text):
        tok = m.group(0)
        if tok == ";":
            tokens.append((KQLTokenType.SEMICOLON, tok))
        elif tok.isdigit():
            tokens.append((KQLTokenType.NUMBER, tok))
        elif re.match(r"[A-Za-z_][A-Za-z_0-9]*", tok):
            tokens.append((KQLTokenType.WORD, tok))
        elif re.match(r"\s+", tok):
            tokens.append((KQLTokenType.WHITESPACE, tok))
        else:
            tokens.append((KQLTokenType.OTHER, tok))

    return tokens


def tokenize_kql(kql: str) -> list[tuple[KQLTokenType, str]]:
    """
    Turn a KQL script into a flat list of tokens.
    """

    state = KQLSplitState.OUTSIDE_STRING
    tokens: list[tuple[KQLTokenType, str]] = []
    buffer = ""
    script = kql

    for i, ch in enumerate(script):
        if state == KQLSplitState.OUTSIDE_STRING:
            if ch in {"'", '"'}:
                if buffer:
                    tokens.extend(classify_non_string_kql(buffer))
                    buffer = ""
                state = (
                    KQLSplitState.INSIDE_SINGLE_QUOTED_STRING
                    if ch == "'"
                    else KQLSplitState.INSIDE_DOUBLE_QUOTED_STRING
                )
                buffer = ch
            elif ch == "`" and buffer.endswith("``"):
                # the first two backticks were buffered as plain text; flush
                # whatever precedes them before starting the string literal
                if buffer[:-2]:
                    tokens.extend(classify_non_string_kql(buffer[:-2]))
                state = KQLSplitState.INSIDE_MULTILINE_STRING
                buffer = "```"
            else:
                buffer += ch
        else:
            buffer += ch
            end_str = (
                (
                    state == KQLSplitState.INSIDE_SINGLE_QUOTED_STRING
                    and ch == "'"
                    and script[i - 1] != "\\"
                )
                or (
                    state == KQLSplitState.INSIDE_DOUBLE_QUOTED_STRING
                    and ch == '"'
                    and script[i - 1] != "\\"
                )
                or (
                    state == KQLSplitState.INSIDE_MULTILINE_STRING
                    and len(buffer) >= 6
                    and buffer.endswith("```")
                )
            )
            if end_str:
                tokens.append((KQLTokenType.STRING, buffer))
                buffer = ""
                state = KQLSplitState.OUTSIDE_STRING

    if buffer:
        tokens.extend(classify_non_string_kql(buffer))

    return tokens


def split_kql(kql: str) -> list[str]:
    """
    Split a KQL script into statements on semicolons,
    ignoring those inside strings.
    """
    tokens = tokenize_kql(kql)
    stmts_tokens: list[list[tuple[KQLTokenType, str]]] = []
    current: list[tuple[KQLTokenType, str]] = []

    for ttype, val in tokens:
        if ttype == KQLTokenType.SEMICOLON:
            if current:
                stmts_tokens.append(current)
                current = []
        else:
            current.append((ttype, val))

    if current:
        stmts_tokens.append(current)

    return ["".join(val for _, val in stmt) for stmt in stmts_tokens]


class KustoKQLStatement(BaseSQLStatement[str]):
    """
    Special class for Kusto KQL.

    Kusto KQL is a SQL-like language, but it's not supported by sqlglot. Queries look
    like this:

        StormEvents
        | summarize PropertyDamage = sum(DamageProperty) by State
        | join kind=innerunique PopulationData on State
        | project State, PropertyDamagePerCapita = PropertyDamage / Population
        | sort by PropertyDamagePerCapita

    See https://learn.microsoft.com/en-us/azure/data-explorer/kusto/query/ for more
    details about it.
    """

    def __init__(
        self,
        statement: str | None = None,
        engine: str = "kustokql",
        ast: str | None = None,
    ):
        super().__init__(statement, engine, ast)

    @classmethod
    def split_script(
        cls,
        script: str,
        engine: str,
    ) -> list[KustoKQLStatement]:
        """
        Split a script at semi-colons.

        Since we don't have a parser, we use a simple state machine based function. See
        https://learn.microsoft.com/en-us/azure/data-explorer/kusto/query/scalar-data-types/string
        for more information.
        """
        return [
            cls(statement, engine, statement.strip()) for statement in split_kql(script)
        ]

    @classmethod
    def _parse_statement(
        cls,
        statement: str,
        engine: str,
    ) -> str:
        if engine != "kustokql":
            raise SupersetParseError(
                statement,
                engine,
                message=f"Invalid engine: {engine}",
            )

        statements = split_kql(statement)
        if len(statements) != 1:
            raise SupersetParseError(
                statement,
                engine,
                message="KustoKQLStatement should have exactly one statement",
            )

        return statements[0].strip()

    @classmethod
    def _extract_tables_from_statement(
        cls,
        parsed: str,
        engine: str,
    ) -> set[Table]:
        """
        Extract all tables referenced in the statement.

            StormEvents
            | where InjuriesDirect + InjuriesIndirect > 50
            | join (PopulationData) on State
            | project State, Population, TotalInjuries = InjuriesDirect + InjuriesIndirect

        """  # noqa: E501
        logger.warning(
            "Kusto KQL doesn't support table extraction. This means that data access "
            "roles will not be enforced by Superset in the database."
        )
        return set()

    def format(self, comments: bool = True) -> str:
        """
        Pretty-format the SQL statement.
        """
        return self._parsed.strip()

    def get_settings(self) -> dict[str, str | bool]:
        """
        Return the settings for the SQL statement.

            >>> statement = KustoKQLStatement("set querytrace;")
            >>> statement.get_settings()
            {"querytrace": True}

        """
        set_regex = r"^set\s+(?P<name>\w+)(?:\s*=\s*(?P<value>\w+))?$"
        if match := re.match(set_regex, self._parsed, re.IGNORECASE):
            return {match.group("name"): match.group("value") or True}

        return {}

    def is_select(self) -> bool:
        """
        Check if the statement is a `SELECT` statement.
        """
        return not self._parsed.startswith(".")

    def is_mutating(self) -> bool:  # noqa: C901
        """
        Check if the statement mutates data (DDL/DML).

        :return: True if the statement mutates data.
        """
        return self._parsed.startswith(".") and not self._parsed.startswith(".show")

    def is_destructive(self) -> bool:
        """
        Check if the statement is destructive DDL.

        Kusto KQL uses dot-commands for management operations. Destructive
        operations start with ``.drop`` or ``.alter``.

        :return: True if the statement is destructive DDL.
        """
        lower = self._parsed.lower()
        return lower.startswith(".drop") or lower.startswith(".alter")

    def optimize(self) -> KustoKQLStatement:
        """
        Return optimized statement.

        Kusto KQL doesn't support optimization, so this method is a no-op.
        """
        return KustoKQLStatement(ast=self._parsed, engine=self.engine)

    def get_disallowed_functions(self, functions: set[str]) -> set[str]:
        """
        Return the subset of ``functions`` referenced by this statement.

        :param functions: Set of function names to check for
        :return: The matched entries, in their original denylist form
        """
        logger.warning("Kusto KQL doesn't support checking for functions present.")
        return set()

    def check_tables_present(
        self, tables: set[str], default_schema: str | None = None
    ) -> bool:
        """
        Check if any of the given tables are present in the statement.

        :param tables: Set of table names to check for (case-insensitive)
        :param default_schema: Unused; accepted for interface parity
        :return: True if any of the tables are present
        """
        logger.warning("Kusto KQL doesn't support checking for tables present.")
        return False

    def get_disallowed_tables(
        self,
        tables: set[str],
        default_schema: str | None = None,
        schema_indeterminate: bool = False,
        catalog_schemas: Mapping[str, str | None] | None = None,
    ) -> set[str]:
        """
        Return the subset of ``tables`` referenced by this statement.

        :param tables: Set of table names to check for (case-insensitive)
        :param default_schema: Unused; accepted for interface parity
        :param schema_indeterminate: Unused; accepted for interface parity
        :param catalog_schemas: Unused; accepted for interface parity
        :return: The matched entries, in their original denylist form
        """
        logger.warning("Kusto KQL doesn't support checking for tables present.")
        return set()

    def get_limit_value(self) -> int | None:
        """
        Get the limit value of the statement.
        """
        tokens = [
            token
            for token in tokenize_kql(self._parsed)
            if token[0] != KQLTokenType.WHITESPACE
        ]
        for idx, (ttype, val) in enumerate(tokens):
            if ttype != KQLTokenType.STRING and val.lower() in {"take", "limit"}:
                if idx + 1 < len(tokens) and tokens[idx + 1][0] == KQLTokenType.NUMBER:
                    return int(tokens[idx + 1][1])
                break

        return None

    def set_limit_value(
        self,
        limit: int,
        method: LimitMethod = LimitMethod.FORCE_LIMIT,
    ) -> None:
        """
        Add a limit to the statement.
        """
        if method != LimitMethod.FORCE_LIMIT:
            raise SupersetParseError(
                self._parsed,
                self.engine,
                message="Kusto KQL only supports the FORCE_LIMIT method.",
            )

        tokens = tokenize_kql(self._parsed)
        found_limit_token = False
        for idx, (ttype, val) in enumerate(tokens):
            if ttype != KQLTokenType.STRING and val.lower() in {"take", "limit"}:
                found_limit_token = True

            if found_limit_token and ttype == KQLTokenType.NUMBER:
                tokens[idx] = (KQLTokenType.NUMBER, str(limit))
                break
        else:
            tokens.extend(
                [
                    (KQLTokenType.WHITESPACE, " "),
                    (KQLTokenType.WORD, "|"),
                    (KQLTokenType.WHITESPACE, " "),
                    (KQLTokenType.WORD, "take"),
                    (KQLTokenType.WHITESPACE, " "),
                    (KQLTokenType.NUMBER, str(limit)),
                ]
            )

        self._parsed = "".join(val for _, val in tokens)

    def parse_predicate(self, predicate: str) -> str:
        """
        Parse a predicate string into an AST.

        :param predicate: The predicate to parse.
        :return: The parsed predicate.
        """
        return predicate


class SQLScript:
    """
    A SQL script, with 0+ statements.
    """

    # Special engines that can't be parsed using sqlglot. Supporting non-SQL engines
    # adds a lot of complexity to Superset, so we should avoid adding new engines to
    # this data structure.
    special_engines = {
        "kustokql": KustoKQLStatement,
    }

    def __init__(
        self,
        script: str,
        engine: str,
    ):
        statement_class = self.special_engines.get(engine, SQLStatement)
        self.engine = engine
        self.statements = statement_class.split_script(script, engine)
        # BigQuery's AST can silently omit ELSE branches and trailing writes.
        # Preserve the source for mutation hints, never for proving replay safe.
        self._opaque_bigquery_source = (
            script
            if engine == "bigquery" and self.has_opaque_scripting_body()
            else None
        )

    def format(self, comments: bool = True) -> str:
        """
        Pretty-format the SQL script.

        Note that even though KQL is very different from SQL, multiple statements are
        still separated by semi-colons.
        """
        return ";\n".join(statement.format(comments) for statement in self.statements)

    @property
    def has_unparseable_statement(self) -> bool:
        """
        True if any statement in the script cannot be fully modeled as an
        AST whose table references Superset can enumerate. This covers the
        following cases, which must all fail closed under strict scoping:

        * SQLGlot ``exp.Command`` nodes: statements sqlglot recognises but
          cannot fully parse (e.g. dynamic SQL inside a stored-procedure
          call); ``extract_tables_from_statement`` cannot see the tables.
        * ``exp.Show`` statements with no extractable target (e.g.
          ``SHOW TABLES FROM some_schema``): the statement reads database
          metadata, but there is no table reference for the per-table check
          to enforce against.
        * Non-sqlglot engines (e.g. Kusto KQL): the statement class does
          not produce a sqlglot AST at all and its
          ``_extract_tables_from_statement`` returns an empty set, so the
          per-table check would have nothing to enforce against.
        """
        for statement in self.statements:
            if not isinstance(statement, SQLStatement):
                return True
            if isinstance(statement._parsed, exp.Command):  # noqa: SLF001
                return True
            if (
                isinstance(statement._parsed, exp.Show)  # noqa: SLF001
                and not statement.tables
            ):
                return True
        return False

    def get_write_target_tables(
        self,
        default_schema: str | None = None,
        default_catalog: str | None = None,
    ) -> set[Table]:
        """
        Return the write/DDL target base table(s) across all statements.

        See :meth:`BaseSQLStatement.get_write_target_tables`. Used by callers
        that authorize access per base table (``raise_for_write_target_access``)
        to scope the statements' write/DDL targets, not only their read sources.

        A target that refers to a table or view created by an earlier statement
        of the same script (e.g. ``CREATE TEMP TABLE t AS ...; INSERT INTO t
        ...; DROP TABLE t``, ``SELECT ... INTO t ...; UPDATE t ...``, or
        ``CREATE TABLE s.t ...; INSERT INTO t ...`` when ``s`` is the default
        schema) refers to that new object and is not returned; renaming it
        carries this over to the new name. Dropping it, or a statement that may
        discard it or change name resolution (see
        :meth:`BaseSQLStatement.keeps_script_objects`), ends this, so a later
        reference to the same name is returned again.

        :param default_schema: The schema an unqualified name resolves to
        :param default_catalog: The catalog an unqualified name resolves to
        """
        defaults = NameDefaults(default_schema, default_catalog)
        targets: set[Table] = set()
        created: set[TableKey] = set()
        for statement in self.statements:
            targets |= statement.get_write_target_tables(created, defaults)
            added = statement.get_created_table_keys(created, defaults)
            created -= statement.get_removed_table_keys(defaults)
            created |= added
            if not statement.keeps_script_objects():
                created.clear()
        return targets

    def has_opaque_scripting_body(self) -> bool:
        """Check for opaque SQL control flow, excluding metadata and KQL reads."""
        return any(
            isinstance(statement, SQLStatement)
            and statement.has_opaque_scripting_body()
            for statement in self.statements
        )

    def get_settings(self) -> dict[str, str | bool]:
        """
        Return the settings for the SQL script.

            >>> statement = SQLScript("SET foo = 'bar'; SET foo = 'baz'")
            >>> statement.get_settings()
            {"foo": "'baz'"}

        """
        settings: dict[str, str | bool] = {}
        for statement in self.statements:
            settings.update(statement.get_settings())

        return settings

    def has_mutation(self) -> bool:
        """
        Check if the script contains mutating statements.

        :return: True if the script contains mutating statements
        """
        return any(statement.is_mutating() for statement in self.statements) or bool(
            self._opaque_bigquery_source
            and SQLStatement._bigquery_body_has_mutation(self._opaque_bigquery_source)
        )

    def mutation_count(self) -> int:
        """
        Count the mutating statements in the script.

        :return: The number of statements that mutate state
        """
        count = sum(statement.is_mutating() for statement in self.statements)
        # ``has_mutation`` also flags an opaque BigQuery scripting body that no
        # individual statement reports as mutating (e.g. an ``INSERT`` inside an
        # ``IF ... END IF``). Keep the count in step with it so such a body
        # still counts as at least one mutation and the two never contradict.
        if count == 0 and self.has_mutation():
            return 1
        return count

    def get_client_file_transfer_commands(self) -> list[str]:
        """
        Return the client-side file-transfer command heads in the script.

        Sorted here so that every caller renders the heads in the same order:
        the set these are deduplicated into iterates arbitrarily, which would
        otherwise leave each error message to remember to sort for itself.

        :return: The sorted, deduplicated uppercased command heads found
            (empty when none).
        """
        return sorted(
            {
                command
                for statement in self.statements
                if (command := statement.get_client_file_transfer_command()) is not None
            }
        )

    def has_destructive(self) -> bool:
        """
        Check if the script contains destructive DDL (DROP, TRUNCATE, ALTER).

        :return: True if any statement is destructive DDL.
        """
        return any(statement.is_destructive() for statement in self.statements)

    def changes_default_schema(self) -> bool:
        """
        Check if any statement rebinds default schema resolution.

        :return: True if any statement changes the schema (``USE``,
            ``SET SCHEMA``) or the Postgres ``search_path`` used to resolve
            unqualified table names
        """
        return any(statement.changes_default_schema() for statement in self.statements)

    def has_quoted_table_location(self) -> bool:
        """Check if any table has a quoted catalog or schema identifier."""
        return any(
            statement.has_quoted_table_location() for statement in self.statements
        )

    def has_show_statement(self) -> bool:
        """Check if the script contains a SHOW metadata statement."""
        return any(statement.is_show_statement() for statement in self.statements)

    def optimize(self) -> SQLScript:
        """
        Return optimized script.
        """
        script = copy.deepcopy(self)
        script.statements = [  # type: ignore
            statement.optimize() for statement in self.statements
        ]

        return script

    def check_functions_present(self, functions: set[str]) -> bool:
        """
        Check if any of the given functions are present in the script.

        :param functions: List of functions to check for
        :return: True if any of the functions are present
        """
        return any(
            statement.check_functions_present(functions)
            for statement in self.statements
        )

    def get_disallowed_functions(self, functions: set[str]) -> set[str]:
        """
        Return the subset of ``functions`` referenced anywhere in the script.

        :param functions: Set of function names to check for
        :return: The matched entries, in their original denylist form
        """
        found: set[str] = set()
        for statement in self.statements:
            found |= statement.get_disallowed_functions(functions)
        return found

    def check_tables_present(
        self, tables: set[str], default_schema: str | None = None
    ) -> bool:
        """
        Check if any of the given tables are present in the script.

        :param tables: Set of table names to check for (case-insensitive)
        :param default_schema: Schema unqualified references resolve to at
            runtime (e.g. the session ``search_path`` / selected schema)
        :return: True if any of the tables are present
        """
        # no ``catalog_schemas``: a ``catalog..table`` reference matches a qualified
        # entry by name in any schema, which errs toward a match (nothing in
        # production calls this; the denylist callers use ``get_disallowed_tables``)
        return bool(self.get_disallowed_tables(tables, default_schema))

    def get_disallowed_tables(
        self,
        tables: set[str],
        default_schema: str | None = None,
        catalog_schemas: Mapping[str, str | None] | None = None,
    ) -> set[str]:
        """
        Return the subset of ``tables`` referenced anywhere in the script.

        :param tables: Set of table names to check for (case-insensitive)
        :param default_schema: Schema unqualified references resolve to at
            runtime (e.g. the session ``search_path`` / selected schema)
        :param catalog_schemas: The schema a reference naming a catalog but no
            schema is read from, by lower-cased catalog (see
            :meth:`SQLStatement.get_disallowed_tables`)
        :return: The matched entries, in their original denylist form
        """
        # A `SET search_path` only affects statements that run *after* it, so
        # track the indeterminate state in statement order: an unqualified
        # reference is matched conservatively (against the bare-name portion of
        # qualified denylist entries) only once a preceding statement has
        # rebound the search path. This keeps a qualified denylist entry from
        # being bypassed (e.g. `SET search_path = information_schema; SELECT *
        # FROM tables`) without penalizing statements that ran beforehand.
        found: set[str] = set()
        schema_indeterminate = False
        for statement in self.statements:
            found |= statement.get_disallowed_tables(
                tables, default_schema, schema_indeterminate, catalog_schemas
            )
            if statement.changes_search_path():
                schema_indeterminate = True
        return found

    def is_valid_ctas(self) -> bool:
        """
        Check if the script contains a valid CTAS statement.

        CTAS (`CREATE TABLE AS SELECT`) can only be run with scripts where the last
        statement is a `SELECT`.
        """
        return self.statements[-1].is_select()

    def is_valid_cvas(self) -> bool:
        """
        Check if the script contains a valid CVAS statement.

        CVAS (`CREATE VIEW AS SELECT`) can only be run with scripts with a single
        `SELECT` statement.
        """
        return len(self.statements) == 1 and self.statements[0].is_select()


def _find_show_statement_tables(statement: exp.Show) -> set[Table]:
    """
    Build the table references for a ``SHOW`` statement.

    Structured metadata statements (`SHOW CREATE TABLE foo.bar`,
    `SHOW COLUMNS FROM foo`, ...) reference their target via dedicated
    args rather than query sources, so build the table references
    explicitly. Statements with no extractable target (e.g.
    `SHOW TABLES FROM some_schema`) yield an empty set and are treated
    as unparseable for authorization purposes (see
    `SQLScript.has_unparseable_statement`).

    ``SHOW`` statements reference a single metadata target, never a join, so
    (unlike ``_find_table_sources``) there is no distinct occurrence-counting
    variant of this helper: the deduplicated set is always the right count.
    """
    show_tables = {
        _node_to_table(source)
        for source in statement.find_all(exp.Table)
        # A `db` arg scoping the statement to a schema (e.g. the catalog.schema
        # target of `SHOW TABLES IN catalog.schema`) is itself an `exp.Table`
        # with no table part, so it is picked up by `find_all` above without
        # this guard -- as a phantom empty-name table, not a real reference.
        if source.name
    }
    if target := statement.args.get("target"):
        db = statement.args.get("db")
        if isinstance(db, exp.Table):
            # Also an artifact of the catalog.schema `db` arg above: unlike a
            # plain `Identifier`, its schema/catalog live in `.db`/`.catalog`,
            # not `.name` (which is empty, since it has no table part).
            db_name = db.db or None
            db_catalog = db.catalog or None
        else:
            db_name = db.name if isinstance(db, exp.Expression) else db
            db_catalog = None
        show_tables.add(
            Table(
                target.name if isinstance(target, exp.Expression) else str(target),
                db_name,
                db_catalog,
            )
        )
    return show_tables


def _find_table_sources(  # noqa: C901
    statement: exp.Expression,
    dialect: Dialects | None,
    cte_forward_references: bool = False,
) -> list[exp.Table]:
    """
    Find every table reference (occurrence, not deduplicated) in a statement.

    Please note that this is not trivial; consider the following queries:

        DESCRIBE some_table;
        SHOW PARTITIONS FROM some_table;
        WITH masked_name AS (SELECT * FROM some_table) SELECT * FROM masked_name;

    See the unit tests for other tricky cases. Note that `exp.Show` statements
    are not handled here: see `_find_show_statement_tables`.
    """
    if isinstance(statement, exp.Describe):
        # A `DESCRIBE` query has no sources in sqlglot, so we need to explicitly
        # query for all tables.
        return list(statement.find_all(exp.Table))
    if isinstance(statement, exp.LoadData):
        # `LOAD DATA ... INTO TABLE <t>` (Hive/Spark) writes rows into its
        # target table but builds no SELECT scope for scope traversal to walk,
        # so the target table is read directly off the node.
        return list(statement.find_all(exp.Table))
    if isinstance(statement, exp.Values):
        try:
            return [
                source
                for query in statement.find_all(exp.Query)
                if query.find_ancestor(exp.Query) is None
                for scope in traverse_scope(query)
                for source in _find_scope_table_reads(
                    scope, dialect, cte_forward_references
                )
            ]
        except OptimizeError:
            # Same flat-scan fallback as the general path below.
            return list(statement.find_all(exp.Table))
    if isinstance(statement, exp.Export):
        # BigQuery `EXPORT DATA ... AS SELECT` wraps the query it reads in
        # the export node, and scope traversal builds no scope for the
        # wrapper, so the tables are read from the inner query instead.
        inner = statement.this
        if isinstance(inner, exp.Expression):
            return _find_table_sources(inner, dialect, cte_forward_references)
        return []
    if isinstance(statement, exp.Command):
        # Commands, like `SHOW COLUMNS FROM foo`, have to be converted into a
        # `SELECT` statetement in order to extract tables.
        literal = statement.find(exp.Literal)
        if not literal:
            return []

        pseudo_sql = f"SELECT {literal.this}"
        try:
            _check_script_length(pseudo_sql, None)
            pseudo_query = sqlglot.parse_one(pseudo_sql, dialect=dialect)
        except (ParseError, SupersetParseError):
            return []
        return list(pseudo_query.find_all(exp.Table))

    try:
        scopes = _traverse_statement_scopes(statement)
    except OptimizeError:
        # A set operation (UNION/INTERSECT/EXCEPT) whose operand isn't a
        # query sqlglot can build a scope for (e.g. a bare predicate such as
        # the `1 = 1` in `1 = 1 UNION ALL SELECT password FROM users`, which
        # can show up in a malformed/injected custom SQL fragment) makes
        # scope traversal raise rather than just skip that operand. Fall
        # back to a flat scan so table extraction stays best-effort instead
        # of blowing up the whole statement.
        return list(statement.find_all(exp.Table))

    return [
        source
        for scope in scopes
        for source in _find_scope_table_reads(scope, dialect, cte_forward_references)
    ]


def _traverse_statement_scopes(statement: exp.Expression) -> list[Scope]:
    """
    Traverse a statement by its scopes, including the queries sqlglot leaves out.

    ``traverse_scope`` doesn't descend into the rows of a ``VALUES`` list that is
    the body of a ``LATERAL`` or the source of an ``INSERT`` or a ``CREATE TABLE
    ... AS``, so a sub-query in one of those rows (``INSERT INTO t VALUES ((SELECT
    ... FROM u))``) gets no scope, even though the engine runs it. Each query left
    out is traversed here as a sub-query of the nearest scope around it, so it sees
    the same CTEs any other sub-query written there would.

    Only whole statements are completed this way. Anything else (a predicate, a
    bare ``WITH`` clause) is left to ``traverse_scope`` alone. sqlglot has no
    public entry point for traversing a query under an existing scope, hence the
    two private helpers.

    :param statement: The statement to traverse
    :returns: The scopes found by ``traverse_scope``, followed by those of the
        queries it left out
    """
    scopes = traverse_scope(statement)
    if not isinstance(
        statement,
        (
            exp.Query,
            exp.DDL,
            exp.DML,
            exp.Values,
            exp.IfBlock,
            exp.WhileBlock,
            exp.Block,
        ),
    ):
        return scopes

    traversed = {id(scope.expression): scope for scope in scopes}
    # breadth-first, so a query comes before the queries nested inside it
    missed = [
        query
        for query in statement.find_all(exp.Select, exp.SetOperation)
        if id(query) not in traversed
    ]
    if not missed:
        return scopes

    if scopes:
        # the scope of the statement itself, which holds its CTEs
        root = scopes[-1]
        while root.parent:
            root = root.parent
    else:
        # sqlglot stopped before reading the statement's own CTEs
        root = Scope(statement)
        scopes = list(_traverse_ctes(root))
        traversed = {id(scope.expression): scope for scope in scopes}

    for query in missed:
        if id(query) in traversed:
            continue
        ancestor = query.parent
        while ancestor is not None and id(ancestor) not in traversed:
            ancestor = ancestor.parent
        parent = traversed[id(ancestor)] if ancestor is not None else root
        for scope in _traverse_scope(
            parent.branch(query, scope_type=ScopeType.SUBQUERY)
        ):
            scopes.append(scope)
            traversed[id(scope.expression)] = scope

    return scopes


def _find_scope_table_reads(
    scope: Scope,
    dialect: DialectType,
    cte_forward_references: bool = False,
) -> list[exp.Table]:
    """
    Find the real tables a scope reads, leaving out its CTE references.

    sqlglot lists a reference it matches to a CTE by the exact name as the CTE's
    scope in ``Scope.sources``, not as the table. On a dialect that folds CTE names
    such a reference can still read a table (``WITH "Sales" ... FROM Sales`` reads
    ``sales`` on PostgreSQL), so those references are checked again there.

    :param dialect: The statement's sqlglot dialect
    :param cte_forward_references: See ``is_cte``
    """
    reads = [
        source
        for source in scope.sources.values()
        if isinstance(source, exp.Table)
        and not is_cte(source, scope, dialect, cte_forward_references)
    ]
    if _folds_cte_names(dialect):
        reads.extend(
            table
            for table in scope.tables
            if isinstance(scope.sources.get(table.alias_or_name), Scope)
            and not is_cte(table, scope, dialect, cte_forward_references)
        )
    return reads


def _node_to_table(node: exp.Table) -> Table:
    """
    Build a :class:`Table` from a sqlglot ``exp.Table`` node.

    Shared by :func:`extract_tables_from_statement` (read sources) and
    :meth:`SQLStatement.get_write_target_tables` (write/DDL targets) so both
    reconstruct the fully qualified name the same way: an empty ``db`` /
    ``catalog`` (which sqlglot uses for an unqualified reference) becomes
    ``None`` rather than ``""``.
    """
    return Table(
        node.name,
        node.db if node.db != "" else None,
        node.catalog if node.catalog != "" else None,
    )


def _ddl_kind(statement: exp.Expression) -> str | None:
    """
    Return the object kind of a CREATE / DROP / ALTER statement, upper-cased.

    ``exp.Create`` / ``exp.Drop`` / ``exp.Alter`` carry the kind of object they
    act on in the ``kind`` arg (``"TABLE"``, ``"SCHEMA"``, ``"DATABASE"``,
    ``"VIEW"``, ``"INDEX"``, ``"FUNCTION"``, ...). The kind, not the node type,
    is what distinguishes the object class, so e.g. ``CREATE SCHEMA foo`` (which
    even models ``foo`` as a nameless ``exp.Table``) is told apart from
    ``CREATE TABLE foo`` here. Returns ``None`` when no string kind is present.
    """
    kind = statement.args.get("kind")
    return kind.upper() if isinstance(kind, str) else None


# Dialects in which the target of an INSERT / UPDATE / DELETE / MERGE may name
# a CTE of the statement's own top-level WITH clause (an updatable CTE, which
# writes through to the CTE's sources). Elsewhere the target names a table or
# view.
_DIALECTS_WITH_UPDATABLE_CTES: set[Any] = {Dialects.TSQL}

# Dialects in which a temporary table belongs to a regular schema (database),
# so an unqualified temporary table is created in the default schema and can
# also be referred to qualified with it. Elsewhere temporary objects live in a
# namespace of their own (e.g. PostgreSQL's ``pg_temp``), where a
# schema-qualified name refers to a permanent table instead.
_DIALECTS_WITH_SCHEMA_SCOPED_TEMPORARY_TABLES: set[Any] = {
    Dialects.MYSQL,
    Dialects.DORIS,
    Dialects.SNOWFLAKE,
    Dialects.ORACLE,
    SingleStore,
    StarRocks,
}

# Statement types that write to a table and may also appear inside a CTE
# (``WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d``).
_DATA_MODIFYING_STATEMENTS = (exp.Insert, exp.Update, exp.Delete, exp.Merge)


def _is_temporary_create(statement: exp.Create) -> bool:
    """
    Whether a ``CREATE`` makes a temporary or session object (``CREATE
    TEMP[ORARY] ...``, ``CREATE GLOBAL TEMPORARY ...``, ``CREATE VOLATILE
    ...``), which never refers to an existing permanent object.
    """
    properties = statement.args.get("properties")
    return isinstance(properties, exp.Properties) and any(
        isinstance(prop, (exp.TemporaryProperty, exp.VolatileProperty))
        for prop in properties.expressions
    )


def _write_target_candidate_nodes(
    statement: exp.Expression,
    dialect: DialectType = None,
) -> list[exp.Expression]:
    """
    Collect the AST node(s) that hold a statement's EXISTING-object target(s).

    Returns the raw candidate nodes (each a ``Table`` or a column-list
    ``Schema`` wrapper); :func:`_find_write_target_tables` narrows them to real
    base tables. Covers the statement itself and every INSERT / UPDATE /
    DELETE / MERGE nested in one of its CTEs. See
    :func:`_statement_target_candidate_nodes`.
    """
    nodes = _statement_target_candidate_nodes(statement, dialect)
    for cte in statement.find_all(exp.CTE):
        if isinstance(cte.this, _DATA_MODIFYING_STATEMENTS):
            nodes.extend(_statement_target_candidate_nodes(cte.this, dialect))
    return nodes


def _statement_target_candidate_nodes(  # noqa: C901
    statement: exp.Expression,
    dialect: DialectType = None,
) -> list[exp.Expression]:
    """
    Collect the AST node(s) that hold a single statement's EXISTING-object
    target(s), without looking into its CTEs.

    Only references to an object that must already exist are collected -- the
    thing a user without access should not be able to mutate, drop, alter, or
    replace. A reference that NAMES A NEW object being created (the
    plain ``CREATE TABLE`` / CTAS target, the ``RENAME TO`` new name) is never
    a candidate. ``CREATE OR REPLACE TABLE`` is the exception: its target
    replaces any existing table of that name, so it is a candidate, unless the
    statement creates a temporary object. ``DROP TEMPORARY TABLE`` only drops
    a temporary table and has no candidate.
    """
    # INSERT / MERGE write to an existing base table, held in ``this``; there is
    # no object-kind to guard on. (The MERGE / INSERT-SELECT read source comes
    # through the read-source extractor, not here.)
    if isinstance(statement, (exp.Insert, exp.Merge)):
        return [statement.this]
    # DELETE / UPDATE may modify more than one table (MySQL multi-table forms).
    if isinstance(statement, exp.Delete):
        return _delete_target_nodes(statement, dialect)
    if isinstance(statement, exp.Update):
        return _update_target_nodes(statement, dialect)
    # Snowflake ``INSERT ALL | FIRST INTO a ... INTO b ... SELECT ...``: each
    # ``INTO`` clause is an ``exp.Insert`` whose ``this`` is the target.
    if isinstance(statement, exp.MultitableInserts):
        return [
            conditional.this.this
            for conditional in statement.expressions
            if isinstance(conditional, exp.ConditionalInsert)
            and isinstance(conditional.this, exp.Insert)
        ]
    # ``COPY INTO t FROM ...`` / ``COPY t FROM ...`` loads into the table held
    # in ``this`` (``kind`` is True for the FROM direction). The unload
    # direction (``COPY INTO @stage FROM t`` / ``COPY t TO ...``) only reads.
    if isinstance(statement, exp.Copy) and statement.args.get("kind") is True:
        return [statement.this]
    # ALTER TABLE acts on the existing (old) table, held in ``this`` -- for
    # ADD COLUMN and for RENAME TO alike. The RENAME TO new name is a NEW object
    # and is intentionally NOT collected. ``ALTER TABLE a SWAP WITH b``
    # (Snowflake) also acts on the existing table ``b``. ALTER VIEW likewise
    # acts on the existing view in ``this``.
    if isinstance(statement, exp.Alter) and _ddl_kind(statement) in {
        "TABLE",
        "VIEW",
    }:
        return [statement.this] + [
            action.this
            for action in statement.args.get("actions") or []
            if isinstance(action, exp.SwapTable)
        ]
    # DROP TABLE / DROP VIEW / DROP MATERIALIZED VIEW drop existing object(s),
    # held under ``tables``; DROP of any other kind (SCHEMA / DATABASE / INDEX
    # / ...) does not name a table or view.
    if (
        isinstance(statement, exp.Drop)
        and _ddl_kind(statement) in {"TABLE", "VIEW"}
        and not statement.args.get("temporary")
    ):
        return list(statement.args.get("tables") or [])
    # TRUNCATE empties existing base table(s), held under ``expressions``.
    if isinstance(statement, exp.TruncateTable):
        return list(statement.args.get("expressions") or [])
    if isinstance(statement, exp.Create):
        return _create_existing_object_nodes(statement)
    return []


def _unwrap_schema(node: exp.Expression | None) -> exp.Expression | None:
    """
    Return the table of a column-list ``Schema`` wrapper (e.g. the ``t`` of
    ``INSERT INTO t (a, b)``), or the node itself.
    """
    return node.this if isinstance(node, exp.Schema) else node


def _source_identifier(source: exp.Expression) -> exp.Identifier | None:
    """
    Return the identifier a ``FROM`` / ``JOIN`` / ``USING`` source is referred
    to by: its alias, or the bare name of an unaliased table.
    """
    alias = source.args.get("alias")
    if isinstance(alias, exp.TableAlias) and isinstance(alias.this, exp.Identifier):
        return alias.this
    if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
        return source.this
    return None


def _identifier_key(identifier: exp.Identifier, dialect: DialectType) -> str:
    """
    Return an identifier normalized the way the dialect resolves it: a quoted
    identifier is kept exactly as written, an unquoted one is normalized (e.g.
    lower-cased for PostgreSQL, upper-cased for Snowflake).
    """
    return normalize_identifiers(identifier.copy(), dialect=dialect).name


def _find_sources(
    identifier: exp.Identifier,
    sources: list[exp.Expression],
    dialect: DialectType,
) -> list[exp.Expression]:
    """
    Return the sources whose alias (or bare name) is ``identifier``.

    MySQL multi-table ``DELETE`` / ``UPDATE`` and T-SQL ``UPDATE ... FROM`` /
    ``DELETE ... FROM`` name their target, and MySQL qualifies ``SET``
    columns, by the alias (or the bare name) of a source listed in the
    ``FROM`` / ``JOIN`` / ``USING`` clause.

    Identifiers are compared the way the dialect resolves them (see
    :func:`_identifier_key`). In a dialect whose identifier case sensitivity
    depends on the server configuration (e.g. MySQL), a name that matches no
    source exactly is also compared case-insensitively. More than one match
    means the reference is ambiguous.
    """
    key = _identifier_key(identifier, dialect)
    named = [
        (source, source_identifier)
        for source in sources
        if (source_identifier := _source_identifier(source)) is not None
    ]
    if exact := [
        source
        for source, source_identifier in named
        if _identifier_key(source_identifier, dialect) == key
    ]:
        return exact
    if (
        Dialect.get_or_raise(dialect).normalization_strategy
        is not NormalizationStrategy.CASE_SENSITIVE
    ):
        return []
    folded = identifier.name.casefold()
    return [
        source
        for source, source_identifier in named
        if source_identifier.name.casefold() == folded
    ]


def _resolve_table_reference(
    reference: exp.Expression,
    sources: list[exp.Expression],
    dialect: DialectType,
) -> exp.Expression | None:
    """
    Resolve an unqualified table name or alias used in a target list to the
    source table it designates (see :func:`_find_sources`).

    A reference to a source that is not a table (e.g. a derived table), or to
    more than one source, resolves to ``None``. A reference that matches no
    source names a table directly and is returned as is.
    """
    if (
        isinstance(reference, exp.Table)
        and not reference.db
        and isinstance(identifier := reference.this, exp.Identifier)
        and (matches := _find_sources(identifier, sources, dialect))
    ):
        if len(matches) == 1 and isinstance(matches[0], exp.Table):
            return matches[0]
        return None
    return reference


def _joined_sources(node: exp.Expression | None) -> list[exp.Expression]:
    """
    Return a ``FROM`` source and the sources it joins (``t1 JOIN t2 ...``).
    """
    if not isinstance(node, exp.Expression):
        return []
    return [node] + [
        join.this for join in node.args.get("joins") or [] if isinstance(join, exp.Join)
    ]


def _resolved_nodes(
    references: list[exp.Expression],
    sources: list[exp.Expression],
    dialect: DialectType,
) -> list[exp.Expression]:
    """
    Resolve each reference with :func:`_resolve_table_reference`, dropping the
    ones that designate a source other than a table, or more than one source.
    """
    return [
        node
        for reference in references
        if (node := _resolve_table_reference(reference, sources, dialect)) is not None
    ]


def _delete_target_nodes(
    statement: exp.Delete,
    dialect: DialectType = None,
) -> list[exp.Expression]:
    """
    Collect the table(s) a ``DELETE`` removes rows from.

        DELETE FROM t WHERE ...                     -- ``t``
        DELETE t1, t2 FROM t1 JOIN t2 ON ...        -- ``t1`` and ``t2`` (MySQL)
        DELETE FROM t1, t2 USING t1 JOIN t2 ON ...  -- ``t1`` and ``t2`` (MySQL)
        DELETE a FROM t1 a JOIN t2 b ON ...         -- ``t1`` (T-SQL)
        DELETE TOP (10) FROM t                      -- ``t`` (T-SQL)

    In these forms the target list may name a source table by its alias, which
    is resolved to that table. A table that is only joined to (and not listed
    as a target) is a read source, not a target. A statement modifier the
    parser places in the target list (T-SQL ``TOP (n)``, MySQL ``QUICK`` /
    ``LOW_PRIORITY``) is not a table; when nothing else is listed, the ``FROM``
    table is the target.
    """
    using: list[exp.Expression] = []
    for node in statement.args.get("using") or []:
        using.extend(_joined_sources(node))

    # ``DELETE t1, t2 FROM ...``: the targets are listed under ``tables`` and
    # the ``FROM`` clause (``this`` and its joins) only supplies the sources.
    listed = [
        node
        for node in statement.args.get("tables") or []
        if not _is_keyword_artifact(node)
    ]
    if listed:
        return _resolved_nodes(listed, _joined_sources(statement.this) + using, dialect)

    # ``DELETE FROM t1, t2 USING ...``: the target list is ``this`` and its
    # (condition-less) joins, resolved against the ``USING`` sources. When none
    # resolves to a table, ``this`` is kept, unless it names a ``USING`` source
    # that is not a table (e.g. a derived table aliased with that name).
    if using:
        if resolved := _resolved_nodes(_joined_sources(statement.this), using, dialect):
            return resolved
        if _names_non_table_source(statement.this, using, dialect):
            return []

    return [statement.this]


def _names_non_table_source(
    reference: exp.Expression,
    sources: list[exp.Expression],
    dialect: DialectType,
) -> bool:
    """
    Whether an unqualified table name or alias used in a target list names a
    source that is not a table (e.g. a derived table), see
    :func:`_find_sources`.
    """
    return (
        isinstance(reference, exp.Table)
        and not reference.db
        and isinstance(identifier := reference.this, exp.Identifier)
        and any(
            not isinstance(source, exp.Table)
            for source in _find_sources(identifier, sources, dialect)
        )
    )


# Dialects with MySQL's ``UPDATE [LOW_PRIORITY] [IGNORE] t ...`` modifiers,
# which the parser may read as a table ``LOW_PRIORITY`` aliased ``t``.
_DIALECTS_WITH_MYSQL_UPDATE_MODIFIERS: set[Any] = {
    Dialects.MYSQL,
    Dialects.DORIS,
    SingleStore,
    StarRocks,
}


def _recover_modified_table(
    node: exp.Expression,
    dialect: DialectType,
) -> exp.Expression:
    """
    Return the table of a MySQL ``UPDATE LOW_PRIORITY t ...``, which the parser
    models as a table ``LOW_PRIORITY`` aliased ``t``, or ``node`` itself.
    """
    alias = node.args.get("alias")
    if (
        dialect in _DIALECTS_WITH_MYSQL_UPDATE_MODIFIERS
        and _is_keyword_artifact(node)
        and isinstance(alias, exp.TableAlias)
        and isinstance(alias.this, exp.Identifier)
        and not alias.columns
    ):
        return exp.Table(this=alias.this.copy())
    return node


def _update_target_nodes(
    statement: exp.Update,
    dialect: DialectType = None,
) -> list[exp.Expression]:
    """
    Collect the table(s) an ``UPDATE`` modifies.

        UPDATE t SET a = 1                                  -- ``t``
        UPDATE LOW_PRIORITY t SET a = 1                     -- ``t`` (MySQL)
        UPDATE t1 JOIN t2 ON ... SET t2.a = 1               -- ``t2`` (MySQL)
        UPDATE t1 a JOIN t2 b ON ... SET b.c = 1, a.d = 2   -- ``t1`` and ``t2``
        UPDATE t1 a JOIN t2 b ON ... SET c = 1              -- ``t1`` and ``t2``
        UPDATE t1 JOIN (SELECT ...) d ON ... SET c = 1      -- ``t1`` (MySQL)
        UPDATE a SET c = 1 FROM t1 a JOIN t2 b ON ...       -- ``t1`` (T-SQL)

    In a single-table ``UPDATE``, ``this`` is the target; when it names a
    source of the ``FROM`` clause (T-SQL), by alias or bare name compared the
    way the dialect resolves identifiers, it is resolved to that table, or
    dropped when that source is not a table or when it names more than one
    source.

    In the MySQL multi-table form (``this`` with joins), a table, the first one
    included, is a target when a ``SET`` column is qualified with its name or
    alias; a table that is only joined to is a read source. An unqualified
    ``SET`` column resolves to whichever joined table has that column, which
    cannot be told from the statement alone when more than one table is
    joined, so every joined base table is treated as a target then (fail
    closed) rather than leaving one unchecked. When exactly one of the joined
    sources is a table (the others being derived tables), it is the table an
    unqualified ``SET`` column belongs to.
    """
    sources = _joined_sources(statement.this)
    if len(sources) < 2:
        from_ = statement.args.get("from_")
        from_sources = (
            _joined_sources(from_.this) if isinstance(from_, exp.From) else []
        )
        return _resolved_nodes(
            [_recover_modified_table(statement.this, dialect)],
            from_sources,
            dialect,
        )

    nodes: list[exp.Expression] = []
    unqualified = False
    for assignment in statement.expressions:
        column = assignment.this if isinstance(assignment, exp.EQ) else None
        if not isinstance(column, exp.Column):
            continue
        qualifier = column.args.get("table")
        if qualifier is None:
            unqualified = True
            continue
        if not isinstance(qualifier, exp.Identifier):
            continue  # pragma: no cover
        matches = _find_sources(qualifier, sources, dialect)
        if (
            len(matches) == 1
            and isinstance(node := matches[0], exp.Table)
            and node not in nodes
        ):
            nodes.append(node)
    tables = [source for source in sources if isinstance(source, exp.Table)]
    if unqualified:
        # An unqualified ``SET`` column could belong to any of the joined base
        # tables, and which one cannot be told from the statement alone. Each
        # is therefore treated as a write target, so none is left unchecked
        # (fail closed); when exactly one source is a table, that is the one it
        # resolves to anyway.
        for table in tables:
            if table not in nodes:
                nodes.append(table)
    # A statement modifier read as a joined table (``UPDATE LOW_PRIORITY t1
    # JOIN ...``) is not a table; it still counts as a source above, so an
    # unqualified ``SET`` column stays unattributed.
    return [node for node in nodes if not _is_keyword_artifact(node)]


def _create_existing_object_nodes(statement: exp.Create) -> list[exp.Expression]:
    """
    Collect the EXISTING-object reference(s) of a ``CREATE`` statement.

    A ``CREATE`` usually names a new object, which is not an existing-object
    target. But some ``CREATE`` forms also act on an object that may already
    exist:

        CREATE INDEX idx ON existing(a)          -- the ON/base table ``existing``
        CREATE OR REPLACE TABLE t AS SELECT ...  -- ``t``, replaced if it exists

    The new object itself (``idx``, plain ``CREATE TABLE`` and CTAS targets) is
    excluded, and so is the source of ``CREATE TABLE new LIKE src`` / ``CREATE
    TABLE new (LIKE src)``, whose structure is only copied. A CTAS read source
    (``AS SELECT ... FROM src``) is a read source and comes through the
    read-source extractor, not here.
    """
    kind = _ddl_kind(statement)
    # CREATE INDEX ... ON <table>: the index is built on an existing base table,
    # modelled as the ``table`` arg of the ``exp.Index`` in ``this``. The index
    # name itself is the new object and is not collected.
    if kind == "INDEX":
        index = statement.this
        if isinstance(index, exp.Index):
            table = index.args.get("table")
            return [table] if table is not None else []
        return []  # pragma: no cover
    # CREATE OR REPLACE TABLE / VIEW <t>: ``t`` is replaced when it already
    # exists, so it is a candidate target (possibly wrapped in a column-list
    # Schema). A temporary object only ever replaces a temporary object.
    if (
        kind in {"TABLE", "VIEW"}
        and statement.args.get("replace")
        and statement.this is not None
        and not _is_temporary_create(statement)
    ):
        return [statement.this]
    return []


# Statement modifiers that sqlglot may model as a table in a ``DELETE`` /
# ``UPDATE`` target position (e.g. T-SQL ``DELETE TOP (10) FROM t`` yields a
# table ``TOP``, MySQL ``DELETE QUICK FROM t`` a table ``QUICK``). Only those
# positions are filtered: elsewhere (``INSERT INTO top``, ``DROP TABLE
# percent``, ...) such a name is a real table.
_STATEMENT_MODIFIER_KEYWORDS = frozenset(
    {"TOP", "PERCENT", "QUICK", "LOW_PRIORITY", "IGNORE", "ONLY"}
)


def _is_keyword_artifact(node: exp.Expression) -> bool:
    """
    Whether a ``DELETE`` / ``UPDATE`` target candidate is a statement modifier
    keyword the parser modelled as a table: an unqualified, unquoted name in
    ``_STATEMENT_MODIFIER_KEYWORDS``. A table actually named that way has to
    be quoted or qualified to be used in these positions.
    """
    return (
        isinstance(node, exp.Table)
        and not node.db
        and isinstance(identifier := node.this, exp.Identifier)
        and not identifier.quoted
        and identifier.name.upper() in _STATEMENT_MODIFIER_KEYWORDS
    )


def _find_write_target_tables(
    statement: exp.Expression,
    dialect: DialectType = None,
) -> list[exp.Table]:
    """
    Find the EXISTING-object base table(s) a statement writes to, alters,
    drops, truncates, or indexes.

    ``_find_table_sources`` builds its result from ``traverse_scope``, which
    only yields the read-scope sources (the ``FROM`` / ``JOIN`` references a
    scope reads from). The base table a statement *writes to*, alters, or
    otherwise acts on is modelled elsewhere in the AST and is never returned by
    scope traversal:

        INSERT INTO target SELECT ... FROM source   -- only ``source`` is a source
        INSERT ALL INTO target ... SELECT ...        -- each INTO target
        UPDATE target SET ...
        UPDATE t1 JOIN t2 ON ... SET t2.c = ...      -- ``t2``
        DELETE FROM target
        DELETE t1, t2 FROM t1 JOIN t2 ON ...         -- ``t1`` and ``t2``
        MERGE INTO target USING source ...           -- only ``source`` is a source
        COPY INTO target FROM @stage                 -- the loaded table
        DROP TABLE target / DROP VIEW target
        TRUNCATE TABLE target
        ALTER TABLE target ADD COLUMN ...
        ALTER TABLE target RENAME TO new             -- only ``target`` (existing)
        ALTER TABLE target SWAP WITH other           -- ``target`` and ``other``
        ALTER VIEW target ...
        CREATE INDEX idx ON target(...)              -- the ON/base table
        CREATE OR REPLACE TABLE target AS ...        -- the replaced table
        CREATE OR REPLACE VIEW target AS ...         -- the replaced view
        WITH d AS (DELETE FROM target RETURNING *) SELECT * FROM d

    Only references to an object that may already exist are collected: a
    reference that names a NEW object being created (plain ``CREATE TABLE`` /
    ``CREATE VIEW`` / CTAS / ``SELECT ... INTO`` target, ``RENAME TO`` new
    name) or a temporary object (``CREATE TEMP ...``) is never collected.
    Other object classes (schema, database, function, ...) contribute no
    candidate (see :func:`_write_target_candidate_nodes`). A candidate is kept
    only when it is a named table identifier: a schema/database object
    modelled as a nameless Table, a stage or location (``COPY INTO @stage``,
    ``COPY INTO 's3://...'``), a T-SQL table variable (``@t``) and a T-SQL
    temporary table (``#t`` / ``##t``) are skipped. The read sources of
    ``INSERT ... SELECT`` / ``CREATE ... AS SELECT`` / ``MERGE`` still come
    through ``_find_table_sources``; this only adds the existing-object target.
    """
    targets: list[exp.Table] = []
    for candidate in _write_target_candidate_nodes(statement, dialect):
        # The column-list form wraps the table in a Schema node, e.g.
        # ``INSERT INTO t (a, b)``.
        node = _unwrap_schema(candidate)
        if (
            isinstance(node, exp.Table)
            and node.name
            and isinstance(identifier := node.this, exp.Identifier)
            and not identifier.args.get("temporary")
            and not identifier.args.get("global_")
        ):
            targets.append(node)
    return targets


def extract_tables_from_statement(
    statement: exp.Expression,
    dialect: Dialects | None,
    cte_forward_references: bool = False,
) -> set[Table]:
    """
    Extract all distinct table references in a single statement.

    :param cte_forward_references: The engine lets a ``WITH RECURSIVE`` CTE read
        a CTE defined later in the same clause (see ``is_cte``)
    """
    if dialect == Dialects.SNOWFLAKE:
        # Permissions use physical catalog names. Fold only unquoted SQL inputs,
        # before extracting strings and losing the quoting information. Fold the
        # statement itself, not a copy: RLS rules are keyed by these tables and
        # matched against this AST, so both must spell the catalog the same way.
        # Snowflake resolves an unquoted name to uppercase, so the query is
        # equivalent.
        for source in statement.find_all(exp.Table):
            catalog = source.args.get("catalog")
            if isinstance(catalog, exp.Identifier) and not catalog.quoted:
                catalog.set("this", catalog.name.upper())

    if isinstance(statement, exp.Show):
        return _find_show_statement_tables(statement)

    return {
        _node_to_table(source)
        for source in _find_table_sources(statement, dialect, cte_forward_references)
    }


def count_referenced_tables(statement: str, dialect: Dialects | str | None) -> int:
    """
    Count the table references in a raw SQL string.

    This counts occurrences, not distinct tables, so a self-join referencing
    the same physical table twice (via two aliases) is still counted as 2 -
    callers use this count to decide whether a statement is a join, and a
    self-join needs the same treatment as a join across different tables.
    A CTE that's referenced more than once (e.g. self-joined) is weighted the
    same way: each reference to it counts its own underlying tables again,
    since a CTE is inlined at every place it's used (see
    ``_count_weighted_table_references``).

    Falls back to a conservative count of 1 (i.e. "not multi-table") if the
    statement can't be parsed, since callers gating multi-table-only behavior
    on this count should default to treating an unparseable statement as a
    single table.
    """
    try:
        _check_script_length(statement, str(dialect) if dialect else None)
        parsed = sqlglot.parse_one(statement, dialect=dialect)
        if isinstance(parsed, exp.Show):
            return len(_find_show_statement_tables(parsed))
        if isinstance(parsed, (exp.Describe, exp.Command, exp.Export)):
            # None of these has join semantics for a per-table row cap to
            # interact with, so the plain (unweighted) extraction already
            # used for permissioning is fine here too.
            return len(_find_table_sources(parsed, dialect))
        return _count_weighted_table_references(parsed)
    except Exception:  # pylint: disable=broad-except
        return 1


def _count_weighted_table_references(statement: exp.Expression) -> int:
    """
    Count table references the way callers gating multi-table-only behavior
    need: weighting each CTE by how many times it's actually referenced,
    not by how many distinct tables its own definition reads.

    ``_find_table_sources`` (used for permissioning) intentionally counts a
    CTE's underlying tables exactly once regardless of how many times the
    CTE is referenced downstream, since permission checks only care about
    the *set* of tables read. But a CTE that wraps a single virtual table
    and is then self-joined N ways is inlined at each of those N places, so
    it triggers N separate reads of that table -- one per join side -- and
    must count as N here too. Otherwise a per-table row cap (see
    ``SUPERSET_META_DB_LIMIT`` and #36304) looks safe to apply and silently
    truncates one side of the self-join away before the join runs.
    """

    def resolve(scope: Scope, seen: frozenset[int]) -> list[exp.Table]:
        if id(scope) in seen:
            return []  # guards a WITH RECURSIVE self-reference from looping forever
        seen = seen | {id(scope)}
        tables: list[exp.Table] = []
        for _, source in scope.selected_sources.values():
            if isinstance(source, exp.Table) and not is_cte(source, scope):
                tables.append(source)
            elif isinstance(source, Scope) and source.scope_type == ScopeType.CTE:
                tables.extend(resolve(source, seen))
        return tables

    return sum(
        len(resolve(scope, frozenset()))
        for scope in traverse_scope(statement)
        if scope.scope_type != ScopeType.CTE
    )


def _find_subquery_scopes(scopes: list[Scope]) -> set[int]:
    """
    Find the scopes whose rows the enclosing query's own predicates don't reach.

    That is every ``SUBQUERY`` scope -- a scalar, ``IN`` or ``EXISTS`` sub-query,
    correlated or not, and the body of a ``LATERAL``/``CROSS APPLY`` (sqlglot wraps
    it in a ``SUBQUERY`` scope under the ``UDTF``) -- every scope nested inside one,
    and every CTE one of them reads from, including the scopes nested inside that
    CTE. Only a CTE named in the sub-query's own ``FROM`` or joins counts, not every
    CTE in lexical scope (which ``Scope.sources`` holds), so a CTE only joined in the
    main ``FROM`` keeps the outer query's rules. A CTE read both from a sub-query and
    from the statement's ``FROM`` counts as a sub-query, so its reads get the stricter
    rules. The wrapping ``UDTF`` scope itself is left out: it re-reads the enclosing
    table a correlated ``LATERAL`` references, which the outer query already covers.

    A correlated sub-query and a ``LATERAL`` body are included for the same reason as
    an uncorrelated one: the enclosing query's predicate application targets the
    tables read in its own ``FROM`` and joins, never a table read inside the nested
    scope, so a rule keyed to a table referenced there is applied only when this set
    routes it the completing predicates. A table that carries no rule of its own
    receives nothing (``get_predicate`` returns ``None``), so a lookup table whose
    columns a rule never names is left as written.

    :param scopes: The scopes of the statement, as returned by ``traverse_scope``
    :returns: The ``id`` of each scope found
    """
    found: set[int] = set()
    pending = [scope for scope in scopes if scope.scope_type == ScopeType.SUBQUERY]
    while pending:
        scope = pending.pop()
        if id(scope) in found:
            continue
        found.add(id(scope))
        pending.extend(child for child in scopes if child.parent is scope)
        pending.extend(
            source
            for _, source in scope.selected_sources.values()
            if isinstance(source, Scope) and source.scope_type == ScopeType.CTE
        )
    return found


def is_cte(
    source: exp.Table,
    scope: Scope,
    dialect: DialectType = None,
    cte_forward_references: bool = False,
) -> bool:
    """
    Does this reference resolve to a CTE rather than to a real table?

    A CTE reference is also an ``exp.Table``, so it must be excluded from a statement's
    read tables, or a rule on a table could be evaded by wrapping it in a same-named
    CTE. Resolve the name through ``Scope.cte_sources`` (not ``Scope.sources``, keyed by
    ``alias_or_name``, which would hide a real table sharing a CTE's alias); a qualified
    reference (schema or catalog) is always a table.

    sqlglot registers a CTE under its name as written, so on a dialect in
    ``CTE_NAME_FOLDING_DIALECTS`` ASCII letters in both names are folded the way
    the engine folds them (``WITH Sales ... FROM sales`` reads the CTE on PostgreSQL,
    while ``WITH "Sales" ... FROM Sales`` reads the table). Other dialects compare the
    names exactly, which errs toward reporting a table -- a spurious check, not a
    leak.

    :param dialect: The statement's sqlglot dialect
    :param cte_forward_references: The engine lets a ``WITH RECURSIVE`` CTE body
        read any CTE of the same clause, including one defined after it, which
        sqlglot doesn't register as visible there
    """
    if source.db or source.catalog:
        # Qualified references are always physical tables, never CTEs.
        return False

    # the CTEs visible here, by the name sqlglot registers, with their identifier
    ctes: dict[str, exp.Expression | None] = {
        name: _find_cte_identifier(cte_scope)
        for name, cte_scope in scope.cte_sources.items()
        if isinstance(cte_scope, Scope) and cte_scope.scope_type == ScopeType.CTE
    }
    if cte_forward_references:
        cte = source.find_ancestor(exp.CTE)
        while cte is not None:
            clause = cte.parent
            if isinstance(clause, exp.With) and clause.args.get("recursive"):
                for sibling in clause.expressions:
                    ctes.setdefault(sibling.alias, sibling.args["alias"].this)
            cte = cte.find_ancestor(exp.CTE)

    if not _folds_cte_names(dialect) or not isinstance(source.this, exp.Identifier):
        return source.name in ctes

    name = _cte_name_key(source.this, dialect)
    return any(
        identifier is not None and _cte_name_key(identifier, dialect) == name
        for identifier in ctes.values()
    )


def _cte_name_key(identifier: exp.Expression, dialect: DialectType) -> str:
    """Fold only ASCII letters of an unquoted CTE identifier.

    Python's Unicode uppercasing expands names such as ``straße`` to ``STRASSE``,
    unlike Oracle's identifier rules. Non-ASCII mappings depend on the database
    character set; leaving those characters intact may report an extra table,
    but must not hide a real read behind a different CTE name.
    """
    if not isinstance(identifier, exp.Identifier) or identifier.quoted:
        return identifier.name
    translation = _CTE_ASCII_LOWER if dialect == Dialects.POSTGRES else _CTE_ASCII_UPPER
    return identifier.name.translate(translation)


def _folds_cte_names(dialect: DialectType) -> bool:
    """
    Does the dialect match a CTE reference to its CTE by the folded name?
    """
    return dialect in CTE_NAME_FOLDING_DIALECTS


def _find_cte_identifier(cte_scope: Scope) -> exp.Expression | None:
    """
    The identifier naming a CTE, with its quoting.

    A recursive CTE's scope can hold just its anchor query, so the CTE is the
    nearest ``exp.CTE`` ancestor of the scope's expression rather than its parent.
    """
    cte = cte_scope.expression.find_ancestor(exp.CTE)
    return cte and cte.args["alias"].this


T = TypeVar("T", str, None)


@dataclass
class JinjaSQLResult:
    """
    Result of processing Jinja SQL.

    Contains the processed SQL script and extracted table references.
    """

    script: SQLScript
    tables: set[Table]


def remove_quotes(val: T) -> T:
    """
    Helper that removes surrounding quotes from strings.
    """
    if not val:
        return val

    if val[0] in {'"', "'", "`"} and val[0] == val[-1]:
        val = val[1:-1]

    return val


def partition_macro_table(name: str, engine: str | None = None) -> Table:
    """
    The table a partition macro (e.g. ``latest_partition``) names.

    The name is ``[[catalog.]schema.]table``, parsed in the engine's dialect
    so quoting follows that engine: a dot inside a quoted part
    (double-quoted on Presto, backtick-quoted on Hive) stays in that part
    instead of separating schema from table. Unqualified parts are left unset
    for the caller to resolve.

    :param name: The table name passed to the macro
    :param engine: The engine whose dialect parses ``name``
    :returns: The table, as named
    :raises SupersetParseError: If the name has more than three parts, an
        empty part, or a comment that parsing would drop from the name
    """

    def invalid_name() -> SupersetParseError:
        return SupersetParseError(
            str(name),
            engine,
            message=(
                f"Invalid table name {name!r} in a partition macro; expected "
                "`[[catalog.]schema.]table`"
            ),
        )

    dialect = SQLGLOT_DIALECTS.get(engine) if engine else None
    text = str(name).strip()
    # sqlglot drops a leading dot rather than reporting an empty first part.
    if not text or text.startswith("."):
        raise invalid_name()
    try:
        sqlglot.parse_one(text, into=exp.Table, dialect=dialect)
    except SqlglotError:
        # ``exp.to_table`` falls back to splitting on dots for a name the
        # dialect cannot parse as a table. That keeps names macros have
        # accepted, such as a backtick-quoted part on Presto, working; the
        # parts it returns still carry their quotes and whitespace.
        fallback = True
    else:
        fallback = False
    try:
        parsed = exp.to_table(text, dialect=dialect)
    except (SqlglotError, ValueError) as ex:
        raise invalid_name() from ex
    catalog = parsed.args.get("catalog")
    schema = parsed.args.get("db")
    if (
        # More than three parts leave a ``Dot`` where the table belongs,
        # and an empty part (``a..b``) leaves an empty string.
        not isinstance(parsed.this, exp.Identifier)
        or (catalog is not None and not isinstance(catalog, exp.Identifier))
        or (schema is not None and not isinstance(schema, exp.Identifier))
        # A comment (``orders--archive``) is dropped from the name, which
        # would read a different table than named.
        or parsed.comments
        # The fallback split drops an empty part (``a..t-x``) instead of
        # keeping it.
        or (fallback and any(not part.strip() for part in text.split(".")))
    ):
        raise invalid_name()
    parts: list[str | None] = [
        catalog.name if catalog else None,
        schema.name if schema else None,
        parsed.name,
    ]
    if fallback:
        parts = [
            remove_quotes(part.strip()) if part and part.strip() else part
            for part in parts
        ]
        # A part still opening or closing with a quote is a fragment of a
        # quoted name the fallback split at its quoted dot, such as a
        # backtick-quoted name on Presto, where a backtick does not quote
        # identifiers. Reading it would read a different table than named.
        if any(part and (part[0] in "\"'`[" or part[-1] in "\"'`]") for part in parts):
            raise invalid_name()
    table = parts[2]
    if (
        not table
        or not table.strip()
        or any(part is not None and not part.strip() for part in parts[:2])
    ):
        raise invalid_name()
    return Table(table=table, schema=parts[1], catalog=parts[0])


# Jinja macros that execute statements against the analytical database when
# rendered; their table references are extracted before rendering, and the
# macros are stubbed out during a validation-time render.
PARTITION_MACRO_NAMES = (
    "first_latest_partition",
    "latest_partition",
    "latest_partitions",
    "latest_sub_partition",
)


def _stub_partition_macros(context: dict[str, Any], stub: Callable[..., Any]) -> None:
    """
    Replace live partition macros in a template context with ``stub``.

    A call that survives neutralization (e.g. via a subscript or dynamic
    attribute lookup) then does not execute during a validation render. Every
    namespace holding them is stubbed, not only the processor's own: some
    processors expose the same macros under a second name (``presto`` on Trino,
    ``hive`` on Spark).

    :param context: The template context, updated in place
    :param stub: The callable that replaces each partition macro
    """
    for name, value in list(context.items()):
        if isinstance(value, dict) and any(
            callable(value.get(key)) for key in PARTITION_MACRO_NAMES
        ):
            context[name] = {
                key: (
                    stub if key in PARTITION_MACRO_NAMES and callable(macro) else macro
                )
                for key, macro in value.items()
            }


def _extract_partition_macro_tables(
    ast: nodes.Template | None,
    *,
    neutralize: bool,
    on_unresolvable: Callable[[], Any],
    engine: str | None = None,
) -> set[Table]:
    """
    Collect tables statically named in partition macro calls from a parsed
    Jinja AST, optionally neutralizing those calls to ``NULL`` before rendering.
    """
    tables: set[Table] = set()
    if ast is None:
        return tables

    for node in ast.find_all(nodes.Call):
        if (
            isinstance(node.node, nodes.Getattr)
            and node.node.attr in PARTITION_MACRO_NAMES
        ):
            # Extract the table referenced in the macro. The reference must
            # be statically evaluable; otherwise raise rather than render.
            # A constant that is not a table name raises SupersetParseError
            # from partition_macro_table, which callers already handle.
            try:
                if len(node.args) != 1:
                    raise nodes.Impossible()
                tables.add(partition_macro_table(node.args[0].as_const(), engine))
            except nodes.Impossible:
                on_unresolvable()

            if neutralize:
                # Replace the potentially problematic Jinja macro with some benign SQL.
                node.__class__ = nodes.TemplateData
                node.fields = nodes.TemplateData.fields
                node.data = "NULL"

    return tables


def process_jinja_sql(
    sql: str,
    database: Database,
    template_params: Optional[dict[str, Any]] = None,
    rendered_sql: Optional[str] = None,
    *,
    partition_macros_only: bool = False,
) -> JinjaSQLResult:
    """
    Process Jinja-templated SQL and extract table references.

    Due to Jinja templating, a multiphase approach is necessary as the Jinjafied SQL
    statement may represent invalid SQL which is non-parsable by SQLGlot.

    Firstly, we extract any tables referenced within the confines of specific Jinja
    macros. Secondly, we replace these non-SQL Jinja calls with a pseudo-benign SQL
    expression to help ensure that the resulting SQL statements are parsable by
    SQLGlot.

    :param sql: The Jinjafied SQL statement
    :param database: The database associated with the SQL statement
    :param template_params: Optional template parameters for Jinja templating
    :param rendered_sql: The already-rendered text of ``sql``. When given, ``sql``
        is not rendered again: the tables named in its partition macros are read
        from the template, and ``rendered_sql`` is parsed as-is, so the result
        describes exactly the text that is executed.
    :param partition_macros_only: When True, read only the tables named in
        partition macros from ``sql`` without rendering or parsing the SQL body.
        Cannot be combined with ``rendered_sql``.
    :returns: JinjaSQLResult containing the processed script and table references
    :raises ValueError: If both ``partition_macros_only`` and ``rendered_sql`` are set
    :raises SupersetSecurityException: If SQLGlot is unable to parse the SQL statement
    :raises jinja2.exceptions.TemplateError: If the Jinjafied SQL could not be rendered
    :raises SupersetParseError: If a partition macro references a table that
        cannot be determined statically
    """
    if partition_macros_only and rendered_sql is not None:
        raise ValueError("Cannot combine partition_macros_only=True with rendered_sql")

    from superset.jinja_context import (  # pylint: disable=import-outside-toplevel
        get_template_processor,
        NoOpTemplateProcessor,
    )

    processor = get_template_processor(database)
    # With templating off nothing renders, so no macro can run and the SQL is
    # never read as a template: a literal such as ``'{{1,2}}'`` stays plain SQL.
    ast = (
        None
        if isinstance(processor, NoOpTemplateProcessor)
        else processor.env.parse(sql)
    )

    def raise_for_unresolvable_macro() -> Any:
        raise SupersetParseError(
            sql,
            database.db_engine_spec.engine,
            message=(
                "Unable to determine the table referenced by a partition "
                "macro; use a single constant table reference"
            ),
        )

    tables = _extract_partition_macro_tables(
        ast,
        neutralize=rendered_sql is None and not partition_macros_only,
        on_unresolvable=raise_for_unresolvable_macro,
        engine=processor.engine,
    )

    if partition_macros_only:
        return JinjaSQLResult(
            script=SQLScript("", engine=database.db_engine_spec.engine),
            tables=tables,
        )

    # Render the neutralized template once, using the same context
    # ``process_template`` builds at execution time, so the validated SQL
    # matches the executed SQL. A no-op processor runs the raw SQL at
    # execution time, so validate that raw SQL directly. SQL the caller
    # already rendered is parsed as-is.
    if rendered_sql is None:
        if ast is None:
            rendered_sql = processor.process_template(sql)
        else:
            code = processor.env.compile(ast)
            template = Template.from_code(
                processor.env,
                code,
                globals=processor.env.globals,
            )
            context = processor.get_template_context(**(template_params or {}))
            _stub_partition_macros(
                context, lambda *args, **kwargs: raise_for_unresolvable_macro()
            )
            rendered_sql = template.render(context)

    parsed_script = SQLScript(
        rendered_sql,
        engine=database.db_engine_spec.engine,
    )
    for parsed_statement in parsed_script.statements:
        tables |= parsed_statement.tables

    return JinjaSQLResult(script=parsed_script, tables=tables)


# Context a clause is re-parsed in when, parsed on its own, it is an opaque command.
_EXPRESSION_CONTEXT = "SELECT 1 WHERE "
_EXPRESSION_CONTEXT_TOKENS = 3  # SELECT, 1, WHERE

_WHITESPACE_RE = re.compile(r"\s*")

# String literals: STRING and its prefixed forms (national, raw, byte, hex, ...).
_STRING_TOKEN_TYPES = frozenset(
    token_type for token_type in TokenType if token_type.name.endswith("STRING")
)

# A piece of the text between two tokens: (is_comment, text). For a comment the
# text is its body in the input and the whole ``/* ... */`` in the output.
_GapItem = tuple[bool, str]


class _CommentRewriteError(Exception):
    """The comments of a clause cannot be normalized, leaving the rest as written."""


def _public_comment_table(tokenizer: type[Tokenizer]) -> dict[str, str | None]:
    """
    The comment openers in a tokenizer's public ``COMMENTS``, mapped to their
    closers (``None`` for a comment that runs to the end of the line).
    """
    table: dict[str, str | None] = {}
    for comment in tokenizer.COMMENTS:
        if isinstance(comment, str):
            table[comment] = None
        else:
            table[comment[0]] = comment[1]
    return table


def _comment_table(tokenizer: type[Tokenizer]) -> dict[str, str | None]:
    """
    The comment openers a tokenizer recognizes, mapped to their closers.

    ``_COMMENTS`` is the table the lexer itself uses: the public ``COMMENTS`` plus
    the hint opener and ``{#``. Without it the public list is used, and a comment
    with an opener it lacks is not found in the text, which rejects the clause.
    """
    return getattr(tokenizer, "_COMMENTS", None) or _public_comment_table(tokenizer)


def _skip_whitespace(text: str, index: int) -> int:
    match = _WHITESPACE_RE.match(text, index)
    return match.end() if match else index


def _comment_bodies(tokens: list[Token], hint_start: str) -> list[str]:
    """
    The bodies of the comments the lexer found, in source order.

    The lexer attaches a comment to the token before it if they share a line and
    to the token after it otherwise. A hint token also carries the hint's own text
    among its comments; that is part of the token, not a comment.
    """
    bodies: list[str] = []
    for token in tokens:
        comments = list(token.comments or [])
        if token.token_type == TokenType.HINT:
            body = token.text[len(hint_start) : -len("*/")]
            if not token.text.startswith(hint_start) or body not in comments:
                raise _CommentRewriteError("unrecognized optimizer hint")
            comments.remove(body)
        bodies.extend(comments)
    return bodies


def _token_gaps(text: str, tokens: list[Token]) -> list[str]:
    """
    The text before each token, followed by the text after the last one.
    """
    gaps: list[str] = []
    previous_end = 0
    for token in tokens:
        if (
            token.start < previous_end
            or token.end < token.start
            or token.end >= len(text)
        ):
            raise _CommentRewriteError("tokens do not tile the text")
        gaps.append(text[previous_end : token.start])
        previous_end = token.end + 1
    gaps.append(text[previous_end:])
    return gaps


def _comment_length(
    text: str,
    index: int,
    body: str,
    openers: list[tuple[str, str | None]],
) -> int:
    """
    The length of the comment with the given body that starts at ``index``.
    """
    for opener, closer in openers:
        comment = opener + body + (closer or "")
        if text.startswith(comment, index):
            return len(comment)
    raise _CommentRewriteError("text between tokens")


def _block_comment_items(gap: str) -> list[_GapItem]:
    """
    Split a gap that must hold only whitespace and block comments of the form
    ``_CommentWriter`` writes: ``/*``, a whitespace character, text without a
    comment delimiter, a whitespace character, ``*/``.
    """
    items: list[_GapItem] = []
    index = 0
    while index < len(gap):
        if (end := _skip_whitespace(gap, index)) > index:
            items.append((False, gap[index:end]))
            index = end
            continue
        close = gap.find("*/", index + 2) if gap.startswith("/*", index) else -1
        inner = gap[index + 2 : close]
        if (
            close < 0
            or not inner
            or not inner[0].isspace()
            or not inner[-1].isspace()
            or "/*" in inner
        ):
            raise _CommentRewriteError("unexpected text between tokens")
        items.append((True, gap[index : close + 2]))
        index = close + 2
    return items


class _CommentWriter:
    """
    Builds the rewritten clause, with every comment as a block comment.

    A comment body is padded and stripped of comment delimiters by sqlglot's
    ``sanitize_comment``, so it cannot open an executable or hint comment
    (``/*!``, ``/*M!``, ``/*+``). A space is added where a comment would
    otherwise touch the text next to it.
    """

    def __init__(self, generator: Generator) -> None:
        self._generator = generator
        self._pieces: list[str] = []
        self._after_comment = False

    def write(self, text: str, comment: bool = False) -> None:
        if not text:
            return
        last = self._pieces[-1][-1] if self._pieces else " "
        if (comment or self._after_comment) and not (
            last.isspace() or text[0].isspace()
        ):
            self._pieces.append(" ")
        self._pieces.append(text)
        self._after_comment = comment

    def block_comment(self, body: str) -> str:
        body = self._generator.sanitize_comment(body) if body else " "
        return f"/*{body}*/"

    def gap(self, items: list[_GapItem], relocate: bool = False) -> list[str]:
        """
        Write the whitespace and comments of a gap.

        With ``relocate``, the comments are returned (as block comments) instead
        of written, and a space stands in if the gap had no whitespace.
        """
        comments = [
            self.block_comment(text) for is_comment, text in items if is_comment
        ]
        relocate = relocate and bool(comments)
        for is_comment, text in items:
            if not is_comment:
                self.write(text)
            elif not relocate:
                self.write(self.block_comment(text), comment=True)
        if relocate and all(is_comment for is_comment, _ in items):
            self.write(" ")
        return comments if relocate else []

    def text(self) -> str:
        return "".join(self._pieces).rstrip()


class _CommentNormalizer:
    """
    Rewrites the comments of a clause and checks that nothing else changed.

    ``parsed`` and ``dialect`` are what the clause was validated with. With a
    ``prefix`` they are those of ``prefix + clause``, which the lexer then reads;
    token offsets stay relative to the clause.
    """

    def __init__(
        self,
        clause: str,
        engine: str,
        dialect: DialectType,
        parsed: exp.Expression,
        prefix: str = "",
    ) -> None:
        self._clause = clause
        self._engine = engine
        self._parsed = parsed
        self._prefix = prefix
        self._lexer = Dialect.get_or_raise(dialect)
        self._tokens, self._bodies = self._lex(clause)
        self._kept = len(self._tokens)
        while self._kept and self._tokens[self._kept - 1].token_type == (
            TokenType.SEMICOLON
        ):
            self._kept -= 1

    def _lex(self, text: str) -> tuple[list[Token], list[str]]:
        """
        The tokens of ``text`` and its comment bodies, in source order.

        A comment on the line of the prefix is attached to the prefix's last
        token, so the comments of the prefix tokens belong to the clause.
        """
        try:
            tokens = self._lexer.tokenize(self._prefix + text)
        except SqlglotError as ex:
            raise _CommentRewriteError("text does not tokenize") from ex
        except Exception as ex:
            # Some dialect tokenizers (e.g. Athena's, which composes Trino's
            # and Hive's) raise bare exceptions like NameError on malformed
            # module state instead of a SqlglotError subclass, which would
            # otherwise propagate as an unhandled 500 (see sanitize_clause's
            # docstring for why this path is reached at all).
            raise _CommentRewriteError("text does not tokenize") from ex
        carried: list[str] = []
        if self._prefix:
            head = 0
            while head < len(tokens) and tokens[head].start < len(self._prefix):
                if tokens[head].end >= len(self._prefix):
                    raise _CommentRewriteError("token spans the clause boundary")
                carried.extend(tokens[head].comments or [])
                head += 1
            if head != _EXPRESSION_CONTEXT_TOKENS:
                raise _CommentRewriteError("unexpected tokens before the clause")
            tokens = tokens[head:]
            for token in tokens:
                token.start -= len(self._prefix)
                token.end -= len(self._prefix)
        hint_start = self._lexer.tokenizer_class.HINT_START
        return tokens, carried + _comment_bodies(tokens, hint_start)

    def normalize(self) -> str:
        """
        The clause with its comments rewritten; the clause itself if it has none.
        """
        if not self._bodies:
            return self._clause.rstrip().rstrip(";").rstrip()
        # A backtick is not an identifier quote in this lexer, so a comment marker
        # inside one reads as a comment, and where that comment ends is unknown.
        if any(
            token.token_type == TokenType.UNKNOWN and token.text == "`"
            for token in self._tokens
        ):
            raise _CommentRewriteError("ambiguous backtick")
        gap_items = self._scan_gaps()
        output = self._rewrite(gap_items)
        self._verify(output, gap_items)
        return output

    def _scan_gaps(self) -> list[list[_GapItem]]:
        """
        Split each gap between tokens into whitespace and comments.

        The lexer reports how many comments there are and what each says, in
        order, which fixes where each ends (a line comment ends at ``\\n``, and in
        some dialects at a lone ``\\r``). A gap with anything else in it, or a
        comment the lexer did not report, is an error.
        """
        table = _comment_table(self._lexer.tokenizer_class)
        openers = sorted(table.items(), key=lambda item: -len(item[0]))
        scanned: list[list[_GapItem]] = []
        position = 0
        for gap in _token_gaps(self._clause, self._tokens):
            items: list[_GapItem] = []
            index = 0
            while index < len(gap):
                if (end := _skip_whitespace(gap, index)) > index:
                    items.append((False, gap[index:end]))
                    index = end
                    continue
                if position >= len(self._bodies):
                    raise _CommentRewriteError("text between tokens")
                body = self._bodies[position]
                items.append((True, body))
                index += _comment_length(gap, index, body, openers)
                position += 1
            scanned.append(items)
        if position != len(self._bodies):
            raise _CommentRewriteError("comment not found in the text")
        return scanned

    def _rewrite(self, gap_items: list[list[_GapItem]]) -> str:
        """
        The clause with each comment replaced by a block comment.

        Everything else is copied as written, in place: whitespace (including the
        newline that ends a line comment), tokens, engine-specific syntax.
        Trailing statement terminators are dropped.

        Adjacent string literals (``'a' 'b'``) are one value, and PostgreSQL
        accepts a comment between them only if it is a line comment followed by a
        newline. So the comments of such a gap are moved, in order, to just after
        the last literal of the run, and the whitespace stays where it was.
        """
        writer = _CommentWriter(self._lexer.generator())
        is_string = [token.token_type in _STRING_TOKEN_TYPES for token in self._tokens]
        held: list[str] = []
        for index, token in enumerate(self._tokens):
            in_run = (
                0 < index < self._kept and is_string[index] and is_string[index - 1]
            )
            held += writer.gap(gap_items[index], relocate=in_run)
            text = self._clause[token.start : token.end + 1]
            if index >= self._kept:
                if text != ";":
                    raise _CommentRewriteError("dropped token is not a terminator")
                continue
            writer.write(text)
            continues = (
                index + 1 < self._kept and is_string[index] and is_string[index + 1]
            )
            if held and not continues:
                for comment in held:
                    writer.write(comment, comment=True)
                held = []
        writer.gap(gap_items[-1])
        return writer.text()

    def _verify(self, output: str, gap_items: list[list[_GapItem]]) -> None:
        """
        Check that ``output`` differs from the clause only in its comments.

        None of this shares code with the rewrite, and it reads the output with
        the dialect the clause was parsed with:

        1. the tokens are the clause's, without trailing terminators;
        2. between tokens there is only whitespace and well-formed block comments,
           so no line comment, executable comment or hint is left;
        3. whitespace other than spaces is unchanged, gap by gap;
        4. there are as many comments as in the clause, by text and by the lexer;
        5. no comment sits between two adjacent string literals;
        6. the output parses to exactly the statement the clause parsed to.
        """
        tokens, bodies = self._lex(output)

        def signature(token_list: list[Token]) -> list[tuple[TokenType, str]]:
            return [(token.token_type, token.text) for token in token_list]

        if signature(tokens) != signature(self._tokens[: self._kept]):
            raise _CommentRewriteError("tokens changed")
        items = [_block_comment_items(gap) for gap in _token_gaps(output, tokens)]
        if len(bodies) != len(self._bodies) or len(self._bodies) != sum(
            is_comment for gap in items for is_comment, _ in gap
        ):
            raise _CommentRewriteError("comments added or lost")

        def spacing(gap: list[_GapItem]) -> str:
            return "".join(text for is_comment, text in gap if not is_comment).replace(
                " ", ""
            )

        for index in range(self._kept):
            if spacing(gap_items[index]) != spacing(items[index]):
                raise _CommentRewriteError("whitespace changed")
            if (
                index
                and tokens[index].token_type in _STRING_TOKEN_TYPES
                and tokens[index - 1].token_type in _STRING_TOKEN_TYPES
                and any(is_comment for is_comment, _ in items[index])
            ):
                raise _CommentRewriteError("comment between adjacent string literals")
        try:
            _check_script_length(self._prefix + output, self._engine)
            reparsed = [
                statement
                for statement in _collect_sql_statements(
                    sqlglot.parse(self._prefix + output, dialect=self._lexer)
                )
                if statement
            ]
        except (SqlglotError, SupersetParseError) as ex:
            raise _CommentRewriteError("output does not parse") from ex
        if len(reparsed) != 1 or reparsed[0] != self._parsed:
            raise _CommentRewriteError("parse tree changed")


def _parse_in_expression_context(
    clause: str,
    engine: str,
) -> tuple[exp.Expression, DialectType] | None:
    """
    The syntax tree and dialect of ``clause`` read as an expression, if it is one.

    A statement keyword at the start can make sqlglot parse a clause as an opaque
    command (a ``REPLACE(...)`` call in MySQL, a column named ``explain`` in
    PostgreSQL) although it is an ordinary expression wherever it is embedded.
    Parsing it after ``SELECT 1 WHERE`` tells the two apart.
    """
    try:
        statements, dialect = SQLStatement._parse_with_dialect(
            _EXPRESSION_CONTEXT + clause, engine
        )
    except SupersetParseError:
        return None
    parsed = [statement for statement in statements if statement]
    if len(parsed) != 1 or isinstance(parsed[0], exp.Command):
        return None
    return parsed[0], dialect


def sanitize_clause(clause: str, engine: str) -> str:
    """
    Validate a SQL clause and return it with its comments normalized.

    The clause is parsed to ensure it is a single, well-formed statement. We
    intentionally return the *original* text rather than a re-rendered version:
    round-tripping user SQL through SQLGlot's dialect generator can silently
    alter semantics. For example, the Postgres dialect (borrowed by several
    engines) rewrites ``ROUND(AVG(x), n)`` to ``ROUND(CAST(AVG(x) AS DECIMAL),
    n)``, which rounds the value to an integer before the explicit ``ROUND`` on
    engines whose unqualified ``DECIMAL`` defaults to scale 0 (see #36113), and
    the base dialect rewrites engine syntax such as Postgres ``ARRAY[...]`` and
    ``->>`` or MySQL backtick identifiers.

    Comments are the one thing that changes: a trailing line comment can comment
    out surrounding SQL once the clause is embedded into a larger query (e.g.
    wrapped in parentheses), so each comment is rewritten in place as a block
    comment with the same text. Everything else, including whitespace and
    engine-specific syntax, is kept as written. Comments are located with the
    lexer of the dialect the clause was parsed with, the result is checked to
    differ from the input only in its comments, and a clause for which that
    cannot be established is rejected rather than re-rendered. A trailing
    statement terminator is stripped, since callers embed the clause inside a
    larger fragment (``WHERE (...)``) where a stray ``;`` would produce invalid
    SQL.

    A clause that starts with a statement keyword can be parsed on its own as an
    opaque command although it is an expression (a ``REPLACE(...)`` call in MySQL,
    a column named ``explain`` in PostgreSQL); it is then read as an expression.
    Whatever remains an opaque command is handled as before: returned as written,
    or re-rendered if it carries comments.
    """
    try:
        parsed, dialect = SQLStatement._parse_statement_with_dialect(clause, engine)
        prefix = ""
        if isinstance(parsed, exp.Command):
            if (expression := _parse_in_expression_context(clause, engine)) is None:
                if not any(node.comments for node in parsed.walk()):
                    return clause.rstrip().rstrip(";").rstrip()
                return _normalized_generator(
                    None,
                    pretty=False,
                    comments=True,
                ).generate(parsed, copy=True)
            parsed, dialect = expression
            prefix = _EXPRESSION_CONTEXT
        return _CommentNormalizer(clause, engine, dialect, parsed, prefix).normalize()
    except (SupersetParseError, _CommentRewriteError) as ex:
        raise QueryClauseValidationException(f"Invalid SQL clause: {clause}") from ex


def transpile_to_dialect(
    sql: str,
    target_engine: str,
    source_engine: str | None = None,
    identify: bool = False,
) -> str:
    """
    Transpile SQL from one database dialect to another using SQLGlot.

    Args:
        sql: The SQL query to transpile
        target_engine: The target database engine (e.g., "mysql", "postgresql")
        source_engine: The source database engine. If None, uses generic SQL dialect.
        identify: If True, quote all identifiers per the target dialect.

    Returns:
        The transpiled SQL string

    If the target engine is not in SQLGLOT_DIALECTS, returns the SQL as-is.
    """
    target_dialect = SQLGLOT_DIALECTS.get(target_engine)

    # If no dialect mapping exists, return as-is
    if target_dialect is None:
        return sql

    # Get source dialect (default to generic if not specified)
    source_dialect = SQLGLOT_DIALECTS.get(source_engine) if source_engine else Dialect

    try:
        _check_script_length(sql, source_engine)
        parsed = sqlglot.parse_one(sql, dialect=source_dialect)
        return Dialect.get_or_raise(target_dialect).generate(
            parsed,
            copy=True,
            comments=False,
            pretty=False,
            identify=identify,
        )
    except ParseError as ex:
        raise QueryClauseValidationException(f"Cannot parse SQL clause: {sql}") from ex
    except Exception as ex:
        raise QueryClauseValidationException(
            f"Cannot transpile SQL to {target_engine}: {sql}"
        ) from ex


MAX_FRAGMENT_LENGTH = 10_000


def extract_expression_column_names(
    expression: str,
    engine: str | None = None,
) -> set[str] | None:
    if len(expression) > MAX_FRAGMENT_LENGTH:
        return None
    try:
        parsed = sqlglot.parse_one(
            expression,
            dialect=SQLGLOT_DIALECTS.get(engine) if engine else None,
        )
    except (SqlglotError, RecursionError):
        return None
    if parsed is None:
        return None
    return {
        column.name.lower() for column in parsed.find_all(exp.Column) if column.name
    }
