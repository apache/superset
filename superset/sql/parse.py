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
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Generic, Optional, TYPE_CHECKING, TypeVar

import sqlglot
from flask import current_app, has_app_context
from jinja2 import nodes, Template
from sqlglot import exp
from sqlglot.dialects.dialect import (
    Dialect,
    Dialects,
    DialectType,
)
from sqlglot.dialects.singlestore import SingleStore
from sqlglot.errors import ParseError
from sqlglot.generator import Generator
from sqlglot.optimizer.pushdown_predicates import (
    pushdown_predicates,
)
from sqlglot.optimizer.scope import (
    Scope,
    ScopeType,
    traverse_scope,
)

from superset.exceptions import QueryClauseValidationException, SupersetParseError
from superset.sql.dialects import DB2, Dremio, Firebolt, Pinot

if TYPE_CHECKING:
    from superset.models.core import Database


logger = logging.getLogger(__name__)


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
    "ascend": Dialects.HIVE,
    "awsathena": Dialects.ATHENA,
    "bigquery": Dialects.BIGQUERY,
    "datastore": Dialects.BIGQUERY,
    "clickhouse": Dialects.CLICKHOUSE,
    "clickhousedb": Dialects.CLICKHOUSE,
    "cockroachdb": Dialects.POSTGRES,
    "couchbase": Dialects.MYSQL,
    # "crate": ???
    # "databend": ???
    "databricks": Dialects.DATABRICKS,
    "db2": DB2,
    # "denodo": ???
    "dremio": Dremio,
    "drill": Dialects.DRILL,
    "druid": Dialects.DRUID,
    "duckdb": Dialects.DUCKDB,
    # "dynamodb": ???
    # "elasticsearch": ???
    # "exa": ???
    # "firebird": ???
    "firebolt": Firebolt,
    "gsheets": Dialects.SQLITE,
    "hana": Dialects.POSTGRES,
    "hive": Dialects.HIVE,
    # "ibmi": ???
    "impala": Dialects.HIVE,
    # "kustosql": ???
    # "kylin": ???
    "mariadb": Dialects.MYSQL,
    "motherduck": Dialects.DUCKDB,
    "mssql": Dialects.TSQL,
    "mysql": Dialects.MYSQL,
    "netezza": Dialects.POSTGRES,
    "oceanbase": Dialects.MYSQL,
    # "ocient": ???
    # "odelasticsearch": ???
    "oracle": Dialects.ORACLE,
    "parseable": Dialects.POSTGRES,
    "pinot": Pinot,
    "postgresql": Dialects.POSTGRES,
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
    "starrocks": Dialects.STARROCKS,
    "superset": Dialects.SQLITE,
    # "taosws": ???
    "teradatasql": Dialects.TERADATA,
    "trino": Dialects.TRINO,
    "vertica": Dialects.POSTGRES,
    "yql": Dialects.CLICKHOUSE,
}


def has_aggregate(expression: str, engine: str = "base") -> bool:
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
    """
    dialect = SQLGLOT_DIALECTS.get(engine)
    try:
        parsed = sqlglot.parse_one(f"SELECT {expression}", dialect=dialect)
    except Exception:
        return True
    if parsed.find(exp.Anonymous):
        return True
    return any(
        not isinstance(agg.parent, exp.Window) for agg in parsed.find_all(exp.AggFunc)
    )


class LimitMethod(enum.Enum):
    """
    Limit methods.

    This is used to determine how to add a limit to a SQL statement.
    """

    FORCE_LIMIT = enum.auto()
    WRAP_SQL = enum.auto()
    FETCH_MANY = enum.auto()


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
    normalized_cls = type(
        f"Normalized{dialect.generator_class.__name__}",
        (dialect.generator_class,),
        {"MULTI_ARG_DISTINCT": True},
    )
    return normalized_cls(dialect=dialect, pretty=pretty, comments=comments)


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
    ) -> None:
        self.catalog = catalog
        self.schema = schema
        self.rules = rules

    def get_predicate(self, table_node: exp.Table) -> exp.Expression | None:
        """
        Get the combined RLS predicate for a table.
        """
        table = Table(
            table_node.name,
            table_node.db if table_node.db else self.schema,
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

        # Qualify with the parsed alias node, not the ``node.alias`` string (which drops
        # quoting and could inject SQL); use the table when the alias has no name.
        table_alias = node.args.get("alias")
        qualifier = (table_alias and table_alias.this) or node.this
        for column in predicate.find_all(exp.Column):
            column.set("table", qualifier.copy())

        if isinstance(node.parent, exp.From):
            select = node.parent.parent
            if where := select.args.get("where"):
                predicate = exp.And(
                    this=predicate,
                    expression=exp.Paren(this=where.this),
                )
            select.set("where", exp.Where(this=predicate))

        elif isinstance(node.parent, exp.Join):
            join = node.parent
            if on := join.args.get("on"):
                predicate = exp.And(
                    this=predicate,
                    expression=exp.Paren(this=on),
                )
            join.set("on", predicate)

        return node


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

    def is_mutating(self) -> bool:
        """
        Check if the statement mutates data (DDL/DML).

        :return: True if the statement mutates data.
        """
        raise NotImplementedError()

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
        raise NotImplementedError()

    def check_tables_present(self, tables: set[str]) -> bool:
        """
        Check if any of the given tables are present in the statement.

        :param tables: Set of table names to check for (case-insensitive)
        :return: True if any of the tables are present
        """
        raise NotImplementedError()

    def get_limit_value(self) -> int | None:
        """
        Get the limit value of the statement.
        """
        raise NotImplementedError()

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
    ) -> None:
        """
        Apply relevant RLS rules to the statement inplace.

        :param catalog: The default catalog for non-qualified table names
        :param schema: The default schema for non-qualified table names
        :param method: The method to use for applying the rules.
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


class SQLStatement(BaseSQLStatement[exp.Expression]):
    """
    A SQL statement.

    This class is used for all engines with dialects that can be parsed using sqlglot.
    """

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

        When the base dialect (engine="base" or unknown engines) fails to parse SQL
        containing backtick-quoted identifiers, we fall back to MySQL dialect which
        supports backticks natively. This handles cases like "Other" database type
        where users may have MySQL-compatible syntax with backtick-quoted table names.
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
                    return statements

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

        # `sqlglot` will parse comments after the last semicolon as a separate
        # statement; move them back to the last token in the last real statement
        if len(statements) > 1 and isinstance(statements[-1], exp.Semicolon):
            last_statement = statements.pop()
            target = _find_last_token_node(statements[-1])
            target.comments = target.comments or []
            target.comments.extend(last_statement.comments)

        return statements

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
    def _extract_tables_from_statement(
        cls,
        parsed: exp.Expression,
        engine: str,
    ) -> set[Table]:
        """
        Find all referenced tables.
        """
        dialect = SQLGLOT_DIALECTS.get(engine)
        return extract_tables_from_statement(parsed, dialect)

    def is_select(self) -> bool:
        """
        Check if the statement is a `SELECT` statement.
        """
        return isinstance(self._parsed, exp.Select)

    def is_mutating(self) -> bool:
        """
        Check if the statement mutates data (DDL/DML).

        :return: True if the statement mutates data.
        """
        mutating_nodes = (
            exp.Insert,
            exp.Update,
            exp.Delete,
            exp.Merge,
            exp.Create,
            exp.Drop,
            exp.TruncateTable,
            exp.Alter,
        )

        for node_type in mutating_nodes:
            if self._parsed.find(node_type):
                return True

        # depending on the dialect (Oracle, MS SQL) the `ALTER` is parsed as a
        # command, not an expression - check at root level
        if isinstance(self._parsed, exp.Command) and self._parsed.name == "ALTER":
            return True  # pragma: no cover

        if (
            self._dialect == Dialects.POSTGRES
            and isinstance(self._parsed, exp.Command)
            and self._parsed.name == "DO"
        ):
            # anonymous blocks can be written in many different languages (the default
            # is PL/pgSQL), so parsing them it out of scope of this class; we just
            # assume the anonymous block is mutating
            return True

        # Postgres runs DMLs prefixed by `EXPLAIN ANALYZE`, see
        # https://www.postgresql.org/docs/current/sql-explain.html
        if (
            self._dialect == Dialects.POSTGRES
            and isinstance(self._parsed, exp.Command)
            and self._parsed.name == "EXPLAIN"
            and self._parsed.expression.name.upper().startswith("ANALYZE ")
        ):
            analyzed_sql = self._parsed.expression.name[len("ANALYZE ") :]
            return SQLStatement(
                statement=analyzed_sql,
                engine=self.engine,
            ).is_mutating()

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

    def check_functions_present(self, functions: set[str]) -> bool:
        """
        Check if any of the given functions are present in the script.

        :param functions: List of functions to check for
        :return: True if any of the functions are present
        """
        present = {
            (
                function.sql_name()
                if function.sql_name() != "ANONYMOUS"
                else function.name.upper()
            )
            for function in self._parsed.find_all(exp.Func)
        }
        return any(function.upper() in present for function in functions)

    def check_tables_present(self, tables: set[str]) -> bool:
        """
        Check if any of the given tables are present in the statement.

        :param tables: Set of table names to check for (case-insensitive)
        :return: True if any of the tables are present
        """
        present = {table.table.lower() for table in self.tables}
        return any(table.lower() in present for table in tables)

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
        Parse a SQL query and return the `LIMIT` or `TOP` value, if present.
        """
        # `LIMIT 2 BY id` bounds each group, not the result set, so reporting 2
        # here would make `_set_query_limit()` clamp the whole query to 2 rows.
        if self._has_limit_by():
            return None

        if limit_node := self._parsed.args.get("limit"):
            literal = limit_node.args.get("expression") or getattr(
                limit_node, "this", None
            )
            if isinstance(literal, exp.Literal) and literal.is_int:
                return int(literal.name)

        return None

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
            for modifier in ("format", "settings"):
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
    ) -> None:
        """
        Apply relevant RLS rules to the statement inplace.

        :param catalog: The default catalog for non-qualified table names
        :param schema: The default schema for non-qualified table names
        :param method: The method to use for applying the rules.
        """
        if not predicates:
            return

        transformers = {
            RLSMethod.AS_PREDICATE: RLSAsPredicateTransformer,
            RLSMethod.AS_SUBQUERY: RLSAsSubqueryTransformer,
        }
        if method not in transformers:
            raise ValueError(f"Invalid RLS method: {method}")

        transformer = transformers[method](catalog, schema, predicates)

        # Rewrite the real table reads -- the same set ``extract_tables_from_statement``
        # authorizes -- so the filtered set equals the authorized set. (A CTE reference
        # sharing a rule's table name is not a read here.)
        seen: set[int] = set()
        reads: list[exp.Table] = []
        for scope in traverse_scope(self._parsed):
            for source in scope.sources.values():
                # dedupe by identity: a correlated LATERAL reaches one node twice
                if (
                    isinstance(source, exp.Table)
                    and not is_cte(source, scope)
                    and id(source) not in seen
                ):
                    seen.add(id(source))
                    reads.append(source)

        # Wrap the deepest reads first: a parenthesised-join head carries its join in
        # its args, so wrapping an ancestor before its descendant would strand the
        # descendant read's replacement off the live tree.
        for node in sorted(reads, key=lambda read: read.depth, reverse=True):
            replacement = transformer(node)
            if replacement is not node:
                node.replace(replacement)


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

    def is_mutating(self) -> bool:
        """
        Check if the statement mutates data (DDL/DML).

        :return: True if the statement mutates data.
        """
        return self._parsed.startswith(".") and not self._parsed.startswith(".show")

    def optimize(self) -> KustoKQLStatement:
        """
        Return optimized statement.

        Kusto KQL doesn't support optimization, so this method is a no-op.
        """
        return KustoKQLStatement(ast=self._parsed, engine=self.engine)

    def check_functions_present(self, functions: set[str]) -> bool:
        """
        Check if any of the given functions are present in the script.

        :param functions: List of functions to check for
        :return: True if any of the functions are present
        """
        logger.warning("Kusto KQL doesn't support checking for functions present.")
        return False

    def check_tables_present(self, tables: set[str]) -> bool:
        """
        Check if any of the given tables are present in the statement.

        :param tables: Set of table names to check for (case-insensitive)
        :return: True if any of the tables are present
        """
        logger.warning("Kusto KQL doesn't support checking for tables present.")
        return False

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
        AST whose table references Superset can enumerate. This covers two
        cases that must both fail closed under strict scoping:

        * SQLGlot ``exp.Command`` nodes: statements sqlglot recognises but
          cannot fully parse (e.g. dynamic SQL inside a stored-procedure
          call); ``extract_tables_from_statement`` cannot see the tables.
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
        return False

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
        return any(statement.is_mutating() for statement in self.statements)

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

    def check_tables_present(self, tables: set[str]) -> bool:
        """
        Check if any of the given tables are present in the script.

        :param tables: Set of table names to check for (case-insensitive)
        :return: True if any of the tables are present
        """
        return any(
            statement.check_tables_present(tables) for statement in self.statements
        )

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


def extract_tables_from_statement(
    statement: exp.Expression,
    dialect: Dialects | None,
) -> set[Table]:
    """
    Extract all table references in a single statement.

    Please note that this is not trivial; consider the following queries:

        DESCRIBE some_table;
        SHOW PARTITIONS FROM some_table;
        WITH masked_name AS (SELECT * FROM some_table) SELECT * FROM masked_name;

    See the unit tests for other tricky cases.
    """
    sources: Iterable[exp.Table]

    if isinstance(statement, exp.Describe):
        # A `DESCRIBE` query has no sources in sqlglot, so we need to explicitly
        # query for all tables.
        sources = statement.find_all(exp.Table)
    elif isinstance(statement, exp.Command):
        # Commands, like `SHOW COLUMNS FROM foo`, have to be converted into a
        # `SELECT` statetement in order to extract tables.
        literal = statement.find(exp.Literal)
        if not literal:
            return set()

        pseudo_sql = f"SELECT {literal.this}"
        try:
            _check_script_length(pseudo_sql, None)
            pseudo_query = sqlglot.parse_one(pseudo_sql, dialect=dialect)
        except (ParseError, SupersetParseError):
            return set()
        sources = pseudo_query.find_all(exp.Table)
    else:
        sources = [
            source
            for scope in traverse_scope(statement)
            for source in scope.sources.values()
            if isinstance(source, exp.Table) and not is_cte(source, scope)
        ]

    return {
        Table(
            source.name,
            source.db if source.db != "" else None,
            source.catalog if source.catalog != "" else None,
        )
        for source in sources
    }


def is_cte(source: exp.Table, scope: Scope) -> bool:
    """
    Does this reference resolve to a CTE rather than to a real table?

    A CTE reference is also an ``exp.Table``, so it must be excluded from a statement's
    read tables, or a rule on a table could be evaded by wrapping it in a same-named
    CTE. Resolve the name through ``Scope.cte_sources`` (not ``Scope.sources``, keyed by
    ``alias_or_name``, which would hide a real table sharing a CTE's alias); a qualified
    reference (schema or catalog) is always a table. Where sqlglot registers a name
    differently than SQL scopes it (letter-case, a ``WITH RECURSIVE`` self/forward
    reference), this errs toward reporting a table -- a spurious check, not a leak.
    """
    if source.db or source.catalog:
        # Qualified references are always physical tables, never CTEs.
        return False

    resolved = scope.cte_sources.get(source.name)
    return isinstance(resolved, Scope) and resolved.scope_type == ScopeType.CTE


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
    if val is None:
        return None

    if val[0] in {'"', "'", "`"} and val[0] == val[-1]:
        val = val[1:-1]

    return val


def process_jinja_sql(
    sql: str, database: Database, template_params: Optional[dict[str, Any]] = None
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
    :returns: JinjaSQLResult containing the processed script and table references
    :raises SupersetSecurityException: If SQLGlot is unable to parse the SQL statement
    :raises jinja2.exceptions.TemplateError: If the Jinjafied SQL could not be rendered
    """

    from superset.jinja_context import (  # pylint: disable=import-outside-toplevel
        get_template_processor,
    )

    processor = get_template_processor(database)
    ast = processor.env.parse(sql)

    tables = set()

    for node in ast.find_all(nodes.Call):
        if isinstance(node.node, nodes.Getattr) and node.node.attr in (
            "latest_partition",
            "latest_sub_partition",
        ):
            # Try to extract the table referenced in the macro.
            try:
                tables.add(
                    Table(
                        *[
                            remove_quotes(part.strip())
                            for part in node.args[0].as_const().split(".")[::-1]
                            if len(node.args) == 1
                        ]
                    )
                )
            except nodes.Impossible:
                pass

            # Replace the potentially problematic Jinja macro with some benign SQL.
            node.__class__ = nodes.TemplateData
            node.fields = nodes.TemplateData.fields
            node.data = "NULL"

    # re-render template back into a string
    code = processor.env.compile(ast)
    template = Template.from_code(processor.env, code, globals=processor.env.globals)
    rendered_sql = template.render(processor.get_context(), **(template_params or {}))

    parsed_script = SQLScript(
        processor.process_template(rendered_sql),
        engine=database.db_engine_spec.engine,
    )
    for parsed_statement in parsed_script.statements:
        tables |= parsed_statement.tables

    return JinjaSQLResult(script=parsed_script, tables=tables)


def sanitize_clause(clause: str, engine: str) -> str:
    """
    Validate a SQL clause and return it unchanged.

    The clause is parsed to ensure it is a single, well-formed statement. We
    intentionally return the *original* text rather than a re-rendered version:
    round-tripping user SQL through SQLGlot's dialect generator can silently
    alter semantics. For example, the Postgres dialect (borrowed by several
    engines) rewrites ``ROUND(AVG(x), n)`` to ``ROUND(CAST(AVG(x) AS DECIMAL),
    n)``, which rounds the value to an integer before the explicit ``ROUND`` on
    engines whose unqualified ``DECIMAL`` defaults to scale 0 (see #36113).

    Comments are the one exception: a trailing line comment can comment out
    surrounding SQL once the clause is embedded into a larger query (e.g.
    wrapped in parentheses), so any clause that contains comments is re-rendered
    to normalize them into a safe form. That re-rendering uses the *base* dialect
    rather than the engine dialect, so it normalizes comments without re-applying
    the engine-specific rewrites (e.g. the Postgres ``ROUND``/``CAST`` rewrite
    from #36113) that we deliberately avoid above. A trailing statement
    terminator is likewise stripped, since callers embed the clause inside a
    larger fragment (``WHERE (...)``) where a stray ``;`` would produce invalid
    SQL.
    """
    try:
        statement = SQLStatement(clause, engine)
        parsed = statement._parsed  # pylint: disable=protected-access
        if not any(node.comments for node in parsed.walk()):
            return clause.rstrip().rstrip(";").rstrip()

        return _normalized_generator(
            None,
            pretty=False,
            comments=True,
        ).generate(
            parsed,
            copy=True,
        )
    except SupersetParseError as ex:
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
