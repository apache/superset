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
RLS predicate injection via text splicing.

Instead of round-tripping through sqlglot's generator (which transpiles
dialect-specific functions like ``LAST_DAY`` into something else), this approach:

  1. Parses the SQL with sqlglot — only to understand structure (scope tree).
  2. Uses sqlglot's tokenizer to get byte-accurate positions for every token
     in the original SQL string.
  3. Finds the table reads RLS applies to the same way the AST-based methods
     do (``_find_scope_table_reads``, ``resolve_rls_table`` and, for reads in
     sub-queries, ``_find_subquery_scopes``), and for each one finds the exact
     byte offset to inject at — either the end of an existing ``WHERE``
     clause, or just before ``GROUP BY`` / ``ORDER BY`` / ``HAVING`` /
     ``LIMIT`` / the closing paren of a subquery.
  4. Splices the predicate text directly into the original string at that
     offset — never calling ``.sql()`` on the query, so the generator never
     runs on it.

Result: everything outside the splice points is the original SQL, byte for
byte. Dialect-specific functions, comments, and formatting are all preserved
exactly.

After splicing, the result is parsed again and checked: every read that has
predicates must have them ``AND``-ed into the condition that filters it (its
``SELECT``'s ``WHERE``, or its join's ``ON``). A statement whose reads can't be
filtered that way (a parenthesised table read, ``FROM (t)``, a table alias
that renames its columns, ``t AS x(a, b)``, a predicate holding a
sub-query, or a predicate column whose prefix isn't the table's name, such as
the nested field ``geoip.country``, for example) raises ``RLSSpliceError``, and
``SQLStatement.apply_rls`` then filters it with the AST-based sub-query method
instead.

Known limitations:
  - SQL that fails to parse under the chosen dialect raises a ``ParseError``
    (and ``SQLStatement.apply_rls`` uses the sub-query method). A thin dialect
    subclass is still required for parsing — but only for parsing, not
    generation.
  - Predicate strings are spliced in as raw SQL. They must come from a trusted
    source (the RLS config), not user input.
  - Predicate **column qualification** (prefixing bare columns with the table
    alias) renders the predicate through the sqlglot generator. Predicates
    that contain dialect-specific functions can therefore still be transpiled
    at that step, even though the surrounding query is preserved byte-for-byte.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import lru_cache

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import DialectType
from sqlglot.optimizer.scope import traverse_scope
from sqlglot.tokens import Token, Tokenizer, TokenType

from superset.sql.parse import (
    _find_scope_table_reads,
    _find_subquery_scopes,
    _flatten_and,
    resolve_rls_table,
    Table,
)

# Token types that end a WHERE clause / FROM section at the current paren depth,
# indicating where a new predicate must be inserted just before.
_CLAUSE_ENDS = {
    TokenType.GROUP_BY,
    TokenType.HAVING,
    TokenType.ORDER_BY,
    TokenType.WINDOW,
    TokenType.QUALIFY,
    TokenType.LIMIT,
    TokenType.OFFSET,
    TokenType.FETCH,
    TokenType.FOR,
    TokenType.LOCK,
    TokenType.CLUSTER_BY,
    TokenType.DISTRIBUTE_BY,
    TokenType.SORT_BY,
    TokenType.CONNECT_BY,
    TokenType.START_WITH,
    TokenType.UNION,
    TokenType.INTERSECT,
    TokenType.EXCEPT,
    # the end of the statement, which a comment can follow
    TokenType.SEMICOLON,
}

_JOIN_STARTS = {
    TokenType.JOIN,
    TokenType.STRAIGHT_JOIN,
    TokenType.JOIN_MARKER,
}

# Token types that can open a join (``LEFT JOIN``, ``CROSS APPLY``, ...). Some
# of them also name a function (``LEFT(x, 2)``), so they only start a join when
# no ``(`` follows.
_JOIN_MODIFIERS = {
    TokenType.LEFT,
    TokenType.RIGHT,
    TokenType.FULL,
    TokenType.INNER,
    TokenType.OUTER,
    TokenType.CROSS,
    TokenType.NATURAL,
    TokenType.SEMI,
    TokenType.ANTI,
    TokenType.ASOF,
    TokenType.APPLY,
}

# ``SELECT`` arguments that are written before its ``WHERE``, or in it. Any
# other one is a clause written after the ``FROM`` section.
_LEADING_SELECT_ARGS = {
    "with_",
    "kind",
    "expressions",
    "hint",
    "distinct",
    "into",
    "from_",
    "operation_modifiers",
    "exclude",
    "laterals",
    "joins",
    "prewhere",
    "where",
    "sample",
    # a ``TOP`` limit is written before ``FROM``; a trailing ``LIMIT`` is a
    # clause end, which the scan stops at
    "limit",
}


# Token types whose text is quoted: string literals and quoted identifiers.
_QUOTED_TOKENS = {
    TokenType.IDENTIFIER,
    TokenType.STRING,
    TokenType.BIT_STRING,
    TokenType.HEX_STRING,
    TokenType.BYTE_STRING,
    TokenType.NATIONAL_STRING,
    TokenType.NATIONAL_RAW_STRING,
    TokenType.RAW_STRING,
    TokenType.HEREDOC_STRING,
    TokenType.UNICODE_STRING,
}


class RLSSpliceError(Exception):
    """
    The predicates can't be spliced into this statement.
    """


@lru_cache(maxsize=None)
def _tokenizer_variants(
    tokenizer_class: type[Tokenizer],
) -> tuple[type[Tokenizer], ...]:
    """
    Tokenizers that read quoted text and comments by other common rules.

    Each one is ``tokenizer_class`` with some of its literal and comment rules
    changed, and its keywords and identifier quotes kept:

      - backslash escapes in strings and quoted identifiers, ``#`` comments and
        double-quoted strings (as in MySQL, BigQuery or Hive);
      - comments nested (or not) the other way, ``$$``/``$tag$`` quoted strings
        (as in Postgres) and ``[...]`` quoted identifiers (as in T-SQL).

    A database's own rules may differ from the dialect's: when these readings
    don't agree on where quoted text and comments start and end, a predicate
    spliced in by the dialect's reading could land inside one of them.
    """
    base = tokenizer_class
    double_quote = (
        [] if any('"' in pair for pair in (*base.QUOTES, *base.IDENTIFIERS)) else ['"']
    )
    escapes: dict[str, object] = {
        "STRING_ESCAPES": [*base.STRING_ESCAPES, "\\"],
        "IDENTIFIER_ESCAPES": [*base.IDENTIFIER_ESCAPES, "\\"],
        "COMMENTS": [*base.COMMENTS, "#"],
        "QUOTES": [*base.QUOTES, *double_quote],
    }
    brackets = (
        []
        if any("[" in pair for pair in (*base.QUOTES, *base.IDENTIFIERS))
        else [("[", "]")]
    )
    nesting: dict[str, object] = {
        "NESTED_COMMENTS": not base.NESTED_COMMENTS,
        "HEREDOC_STRINGS": [*base.HEREDOC_STRINGS, "$"],
        "HEREDOC_TAG_IS_IDENTIFIER": True,
        "HEREDOC_STRING_ALTERNATIVE": TokenType.PARAMETER,
        "SINGLE_TOKENS": {**base.SINGLE_TOKENS, "$": TokenType.HEREDOC_STRING},
        "VAR_SINGLE_TOKENS": {*base.VAR_SINGLE_TOKENS, "$"},
        "IDENTIFIERS": [*base.IDENTIFIERS, *brackets],
    }
    return tuple(
        type(f"{base.__name__}{suffix}", (base,), attributes)
        for suffix, attributes in (("Escapes", escapes), ("Nesting", nesting))
    )


def _quoted_and_comment_spans(sql: str, tokens: list[Token]) -> list[tuple[int, int]]:
    """
    The ``(start, end)`` spans of quoted text and comments in ``sql``.

    Quoted text is a quoted token's span; a comment is text between two tokens
    (or before the first, or after the last) that isn't whitespace, as the
    tokenizer leaves comments out of the token stream.
    """
    spans: list[tuple[int, int]] = []

    def add_comment(start: int, end: int) -> None:
        gap = sql[start:end]
        if stripped := gap.strip():
            first = start + gap.index(stripped)
            spans.append((first, first + len(stripped) - 1))

    position = 0
    for token in tokens:
        add_comment(position, token.start)
        if token.token_type in _QUOTED_TOKENS:
            spans.append((token.start, token.end))
        position = max(position, token.end + 1)
    add_comment(position, len(sql))
    return spans


def check_tokenizations_agree(
    sql: str,
    dialect: DialectType = None,
) -> list[tuple[int, int]]:
    """
    Check that other tokenizers read quoted text and comments in ``sql`` as the
    dialect's does.

    The tokenizer variants from ``_tokenizer_variants`` must find the same
    spans of quoted text and comments as the dialect's tokenizer, and no quoted
    text may hold a backslash, which some databases read as an escape.

    :returns: The spans of quoted text and comments the dialect finds.
    :raises RLSSpliceError: When the readings differ, a tokenizer fails, or
        quoted text holds a backslash.
    """
    resolved_dialect = sqlglot.Dialect.get_or_raise(dialect)
    tokenizer_class = resolved_dialect.tokenizer_class
    try:
        tokens = list(resolved_dialect.tokenize(sql))
        spans = _quoted_and_comment_spans(sql, tokens)
        for variant in _tokenizer_variants(tokenizer_class):
            variant_tokens = variant(dialect=resolved_dialect).tokenize(sql)
            if _quoted_and_comment_spans(sql, variant_tokens) != spans:
                raise RLSSpliceError(
                    "Tokenizers disagree on quoted text or comment boundaries"
                )
    except sqlglot.errors.TokenError as ex:
        raise RLSSpliceError("A tokenizer can't read the statement") from ex

    if any(
        "\\" in sql[token.start : token.end + 1]
        for token in tokens
        if token.token_type in _QUOTED_TOKENS
    ):
        raise RLSSpliceError("Quoted text holds a backslash")
    return spans


@dataclass(frozen=True)
class RLSRules:
    """
    The RLS rules to apply to a statement, and how to resolve its table names.

    :param catalog: The default catalog for non-qualified table names.
    :param schema: The default schema for non-qualified table names.
    :param predicates: Parsed predicates per fully qualified table.
    :param subquery_predicates: Parsed predicates for tables read inside an
        uncorrelated sub-query, or ``None`` to use ``predicates`` there too.
    :param catalog_schemas: See ``resolve_rls_table``.
    :param cte_forward_references: See ``is_cte``.
    """

    catalog: str | None
    schema: str | None
    predicates: Mapping[Table, list[exp.Expression]]
    subquery_predicates: Mapping[Table, list[exp.Expression]] | None = None
    catalog_schemas: Mapping[str, str | None] | None = None
    cte_forward_references: bool = False


def find_rls_reads(
    tree: exp.Expression,
    rules: RLSRules,
    dialect: DialectType,
) -> list[tuple[exp.Table, exp.Expression]]:
    """
    Find every table read in ``tree`` that has RLS predicates, with its predicate.

    The reads are the ones the AST-based RLS methods rewrite: those
    ``_find_scope_table_reads`` reports, each counted once. A read inside an
    uncorrelated sub-query takes its predicates from ``subquery_predicates``
    when given. The predicate returned is the ``AND`` of the table's
    predicates, with every column qualified by the read's alias (or name).
    """
    scopes = traverse_scope(tree)
    subquery_scopes = (
        _find_subquery_scopes(scopes)
        if rules.subquery_predicates is not None
        else set()
    )
    seen: set[int] = set()
    reads: list[tuple[exp.Table, exp.Expression]] = []
    for scope in scopes:
        table_rules = (
            rules.subquery_predicates
            if rules.subquery_predicates is not None and id(scope) in subquery_scopes
            else rules.predicates
        )
        for source in _find_scope_table_reads(
            scope, dialect, rules.cte_forward_references
        ):
            # dedupe by identity: a correlated LATERAL reaches one node twice
            if id(source) in seen:
                continue
            seen.add(id(source))
            table = resolve_rls_table(
                source, rules.catalog, rules.schema, rules.catalog_schemas
            )
            if predicates := table_rules.get(table):
                reads.append((source, _qualify_predicate(predicates, source)))
    return reads


def _qualify_predicate(
    predicates: list[exp.Expression],
    table_node: exp.Table,
) -> exp.Expression:
    """
    ``AND`` the predicates together and qualify their columns with the table's
    alias (or name).

    A column written with no prefix, or with the table's own name, takes the
    read's alias (or name). Any other prefix may be part of the column's own
    path (a nested field such as ``geoip.country``), so it can't be replaced:
    the predicate is left to the sub-query method, which keeps it as written.
    That holds for a prefix with more than one part too (``public.t.tenant``,
    ``a.b.country``), as a schema can't be told apart from a nested path, and
    for the query's own alias, which a stored predicate can't know. Names are
    compared as written, case included; quoting is ignored, as the prefix is
    replaced with the read's own identifier.

    :raises RLSSpliceError: When a column's prefix isn't the table's name.
    """
    predicate = sqlglot.and_(*predicates)
    if predicate.find(exp.Query):
        # Qualifying every column would also qualify the sub-query's own
        # columns with the table's alias, changing which table they read.
        raise RLSSpliceError(
            f"The predicate for table {table_node.name} holds a sub-query"
        )
    table_alias = table_node.args.get("alias")
    qualifier = (table_alias and table_alias.this) or table_node.this
    for column in predicate.find_all(exp.Column):
        if column.db or (column.table and column.table != table_node.name):
            raise RLSSpliceError(
                f"A predicate column for table {table_node.name} has a prefix "
                "that isn't the table's name"
            )
        column.set("table", qualifier.copy())
    return predicate


def _predicate_sql(predicates: list[exp.Expression], dialect: DialectType) -> str:
    """
    Render predicates as one condition that can be ``AND``-ed with another.

    Duplicates are dropped, and an ``OR`` is parenthesised so ``pred AND (...)``
    keeps it whole.
    """
    unique = list({p.sql(dialect=dialect): p for p in predicates}.values())
    combined = sqlglot.and_(*unique)
    if isinstance(combined, exp.Connector) and not isinstance(combined, exp.And):
        combined = exp.paren(combined, copy=False)
    return combined.sql(dialect=dialect)


def _splice_priority(text: str) -> int:
    """
    Priority for applying splices at the same offset.

    Insert full SQL fragments (WHERE/ON/predicates) before closing parens so
    wrapping splices like ``pred AND (existing)`` compose correctly.
    """
    return 1 if text != ")" else 0


def _after_previous_token(tokens: list[Token], index: int) -> int:
    """
    Return the offset immediately after the token preceding *index*.

    The sqlglot tokenizer strips comments and whitespace from the token stream,
    so the previous token's ``end + 1`` is the splice point that lands right
    after the last real SQL content — naturally skipping any intervening
    comments or whitespace, and never confusing ``--`` or ``/*`` inside string
    literals for real comment delimiters.
    """
    if index <= 0:
        return 0
    return tokens[index - 1].end + 1


def _end_of_statement(sql: str, tokens: list[Token]) -> int:
    """
    Return the offset right after the statement's last token.

    Text appended there lands before any trailing comment (which would
    otherwise swallow it) and before a trailing ``;``.
    """
    for token in reversed(tokens):
        if token.token_type != TokenType.SEMICOLON:
            return token.end + 1
    return len(sql)


def apply_rls_splice(
    sql: str,
    rules: RLSRules,
    dialect: DialectType = None,
) -> tuple[str, bool]:
    """
    Inject RLS predicates into ``sql`` by splicing text at the right positions.

    :param sql: The original SQL query. Returned unchanged except at splice points.
    :param rules: The rules to apply.
    :param dialect: The sqlglot dialect used for *parsing only* — to understand
        scope structure and locate token positions. The generator is never
        called on the query, so this does not affect its formatting.
    :return: The query with RLS predicates injected into every relevant SELECT
        scope, and whether any predicate was injected.
    :raises RLSSpliceError: When the predicates can't be spliced in, which
        includes SQL that tokenizers with other literal or comment rules read
        differently (see ``check_tokenizations_agree``); the statement, kept
        as written, would otherwise run unchanged on such a database.
    """
    if not any(rules.predicates.values()) and not (
        rules.subquery_predicates and any(rules.subquery_predicates.values())
    ):
        return sql, False

    check_tokenizations_agree(sql, dialect)
    resolved_dialect = sqlglot.Dialect.get_or_raise(dialect)
    tokens = list(resolved_dialect.tokenize(sql))
    tree = _parse_single_statement(sql, dialect)
    reads = find_rls_reads(tree, rules, dialect)
    if not reads:
        return sql, False

    result, inserted = _apply_splices(
        sql, _splices_for_reads(sql, tokens, reads, dialect)
    )
    _check_inserted_text(check_tokenizations_agree(result, dialect), inserted)
    return result, True


def _parse_single_statement(sql: str, dialect: DialectType) -> exp.Expression:
    """
    Parse ``sql`` as exactly one statement.

    A comment after the statement's ``;`` parses as an extra ``Semicolon``
    expression, which ``parse_one`` would wrap with the statement in a
    ``Block``; such trailing expressions are dropped here.

    :raises RLSSpliceError: When ``sql`` doesn't hold exactly one statement.
    """
    statements = [
        statement
        for statement in sqlglot.parse(sql, dialect=dialect)
        if statement is not None and not isinstance(statement, exp.Semicolon)
    ]
    if len(statements) != 1:
        raise RLSSpliceError("Splicing needs exactly one statement")
    return statements[0]


def _apply_splices(
    sql: str,
    splices: list[tuple[int, str]],
) -> tuple[str, list[tuple[int, int]]]:
    """
    Insert each splice's text at its offset in ``sql``.

    At equal offsets a ``)`` goes in front of predicate/WHERE/ON text, so
    wrapping splices like ``pred AND (existing)`` compose correctly.

    :returns: The spliced SQL, and the ``[start, end)`` range of each inserted
        text in it.
    """
    result: list[str] = []
    inserted: list[tuple[int, int]] = []
    position = 0
    length = 0
    for offset, text in sorted(
        splices, key=lambda item: (item[0], _splice_priority(item[1]))
    ):
        result.append(sql[position:offset])
        length += offset - position
        inserted.append((length, length + len(text)))
        result.append(text)
        length += len(text)
        position = offset
    result.append(sql[position:])
    return "".join(result), inserted


def _check_inserted_text(
    spans: list[tuple[int, int]],
    inserted: list[tuple[int, int]],
) -> None:
    """
    Check that no quoted text or comment runs across the edge of inserted text.

    :param spans: The ``(start, end)`` spans of quoted text and comments in the
        spliced SQL.
    :param inserted: The ``[start, end)`` range of each inserted text.
    :raises RLSSpliceError: When one does.
    """
    edges = {edge for edges in inserted for edge in edges}
    if any(start < edge <= end for start, end in spans for edge in edges):
        raise RLSSpliceError("Inserted text is inside quoted text or a comment")


def _splices_for_reads(
    sql: str,
    tokens: list[Token],
    reads: list[tuple[exp.Table, exp.Expression]],
    dialect: DialectType,
) -> list[tuple[int, str]]:
    """
    Compute the splices that apply each read's predicate.

    This mirrors ``RLSAsPredicateTransformer`` semantics:
      - predicates for FROM tables are applied to the SELECT WHERE clause as
        ``pred AND (existing_where)``
      - predicates for JOIN tables are applied to each JOIN ON clause as
        ``pred AND (existing_on)`` (or ``ON pred`` when ON is absent)

    except that a join that takes no ``ON`` (``CROSS``, ``NATURAL``, ``USING``
    or a comma) has its predicates applied to the WHERE clause, like a FROM
    table's.

    :raises RLSSpliceError: For a read with no condition to extend.
    """
    # FROM reads, grouped by the SELECT whose WHERE they extend.
    where_groups: dict[int, tuple[exp.Select, list[int], list[exp.Expression]]] = {}
    splices: list[tuple[int, str]] = []

    for source, predicate in reads:
        table_end = _table_end(source)
        if table_end is None:
            raise RLSSpliceError(f"No position for table {source.name}")

        parent = source.parent
        select = parent.parent if parent else None
        _check_read_shape(source, select)
        if (
            isinstance(parent, (exp.From, exp.Join))
            and isinstance(select, exp.Select)
            and not _where_filters_read(parent, select)
        ):
            raise RLSSpliceError(
                f"Table {source.name} is on the null-supplying side of a later "
                "outer join"
            )
        if isinstance(parent, exp.From) and isinstance(select, exp.Select):
            _, ends, predicates = where_groups.setdefault(id(select), (select, [], []))
            ends.append(table_end)
            predicates.append(predicate)
        elif (
            isinstance(parent, exp.Join)
            and isinstance(select, exp.Select)
            and parent.args.get("on") is None
            and _join_takes_no_condition(parent, source, tokens)
        ):
            # ``CROSS``/``NATURAL``/``USING``/comma joins take no ``ON``; for an
            # inner one, the ``WHERE`` filters the same rows.
            if not _is_inner_join(parent):
                raise RLSSpliceError(f"No condition to extend for table {source.name}")
            _, ends, predicates = where_groups.setdefault(id(select), (select, [], []))
            ends.append(table_end)
            predicates.append(predicate)
        elif isinstance(parent, exp.Join) and isinstance(select, exp.Select):
            if not _on_restricts_table(parent):
                # The table is on the preserved side of an outer join: an ``ON``
                # condition keeps its rows either way.
                raise RLSSpliceError(
                    f"Table {source.name} is on the preserved side of an outer join"
                )
            splices.extend(
                _find_join_splice(
                    sql, tokens, table_end, _predicate_sql([predicate], dialect)
                )
            )
        else:
            # e.g. a parenthesised read, ``FROM (t)``: no WHERE or ON of its own
            raise RLSSpliceError(f"No condition to extend for table {source.name}")

    for select, ends, predicates in where_groups.values():
        splices.extend(
            _find_where_splice(
                sql,
                tokens,
                max(ends),
                _predicate_sql(predicates, dialect),
                trailing_clauses=_has_trailing_clauses(select),
            )
        )
    return splices


def _check_read_shape(source: exp.Table, select: exp.Expression | None) -> None:
    """
    Refuse reads whose rows a condition next to them doesn't describe.

    ``PIVOT``, ``UNPIVOT``, ``TABLESAMPLE`` and ``MATCH_RECOGNIZE`` change the
    rows the ``WHERE`` (or ``ON``) sees, and an alias that renames the table's
    columns, ``t AS x(a, b)``, changes what the predicate's column names refer
    to.

    :raises RLSSpliceError: For such a read.
    """
    alias = source.args.get("alias")
    if (
        source.args.get("pivots")
        or source.args.get("sample")
        or (alias is not None and alias.args.get("columns"))
        or (isinstance(select, exp.Select) and select.args.get("match"))
    ):
        raise RLSSpliceError(f"No condition to extend for table {source.name}")


def _has_trailing_clauses(select: exp.Select) -> bool:
    """
    Does ``select`` have a clause written after its ``FROM`` section?
    """
    return any(
        value for key, value in select.args.items() if key not in _LEADING_SELECT_ARGS
    )


def _on_restricts_table(join: exp.Join) -> bool:
    """
    Does a condition in the ``ON`` of ``join`` restrict the rows of its table?

    It does for an inner join and for the right-hand (null-supplying) side of a
    ``LEFT`` join; the table of a ``RIGHT`` or ``FULL`` join is on the preserved
    side, so its rows are kept whether the ``ON`` matches or not.
    """
    side = join.side
    return side in {"", "LEFT"} and bool(side or join.kind != "OUTER")


def _join_takes_no_condition(
    join: exp.Join,
    source: exp.Table,
    tokens: list[Token],
) -> bool:
    """
    Is ``join`` one that can't have an ``ON`` clause?

    That is a ``CROSS``, ``NATURAL`` (or other method) or ``USING`` join, or a
    comma join, which parses just like a plain ``JOIN`` without ``ON``, so the
    comma is looked for in front of the table.
    """
    if join.args.get("using") or join.kind == "CROSS" or join.method:
        return True
    starts = [part.meta["start"] for part in source.parts if "start" in part.meta]
    if not starts:
        return False
    previous = [token for token in tokens if token.end < min(starts)]
    return bool(previous) and previous[-1].token_type == TokenType.COMMA


def _where_filters_read(
    parent: exp.From | exp.Join,
    select: exp.Select,
) -> bool:
    """
    Does a ``WHERE`` condition on the read in ``parent`` keep the same rows as
    filtering the table before the join?

    It doesn't when a ``RIGHT`` or ``FULL`` join follows the read in its
    ``SELECT``: that join adds rows with the read's columns all ``NULL``, which
    the ``WHERE`` would then drop. A read in a join's ``ON`` isn't affected, as
    the ``ON`` filters the table before the later join.
    """
    joins = select.args.get("joins") or []
    if isinstance(parent, exp.Join):
        if parent.args.get("on") is not None or not _is_inner_join(parent):
            return True
        position = next(
            (index for index, join in enumerate(joins) if join is parent),
            len(joins),
        )
        joins = joins[position + 1 :]
    return all(join.side not in {"RIGHT", "FULL"} for join in joins)


def _is_inner_join(join: exp.Join) -> bool:
    """
    Does ``join`` keep only the rows that match, so a ``WHERE`` filters it?
    """
    return not join.side and join.kind in {"", "CROSS", "INNER"}


def verify_rls_splice(
    before: exp.Expression,
    after: exp.Expression,
    rules: RLSRules,
    dialect: DialectType,
    spliced_sql: str | None = None,
) -> None:
    """
    Check that the spliced statement filters every read the original has.

    ``after`` (the spliced SQL, parsed) must read the same tables with the same
    predicates as ``before``, each of its reads must have its predicate
    ``AND``-ed into the condition that filters the read, and with the spliced
    predicates taken out again it must be the same statement as ``before``.
    When given, ``spliced_sql`` (the text ``after`` was parsed from) must be
    read alike by the tokenizers ``check_tokenizations_agree`` compares, so the
    database reads it as ``after`` too.

    :raises RLSSpliceError: When it doesn't.
    """
    if spliced_sql is not None:
        check_tokenizations_agree(spliced_sql, dialect)

    def leaf_sql(condition: exp.Expression) -> set[str]:
        return {
            leaf.sql(dialect=dialect, comments=False)
            for leaf in _flatten_and(condition)
        }

    def signature(
        reads: list[tuple[exp.Table, exp.Expression]],
    ) -> Counter[tuple[Table, str]]:
        return Counter(
            (
                resolve_rls_table(
                    node, rules.catalog, rules.schema, rules.catalog_schemas
                ),
                predicate.sql(dialect=dialect, comments=False),
            )
            for node, predicate in reads
        )

    # work on a copy, which has the spliced predicates taken out at the end
    stripped = after.copy()
    after_reads = find_rls_reads(stripped, rules, dialect)
    if signature(after_reads) != signature(find_rls_reads(before, rules, dialect)):
        raise RLSSpliceError("The spliced statement reads different tables")

    # the predicate leaves spliced into each condition
    conditions: dict[int, tuple[exp.Expression, set[str]]] = {}
    for node, predicate in after_reads:
        condition = _filtering_condition(node)
        if condition is None:
            raise RLSSpliceError(f"Table {node.name} is not filtered")
        predicate_leaves = leaf_sql(predicate)
        if not predicate_leaves <= leaf_sql(condition):
            raise RLSSpliceError(f"Table {node.name} is not filtered")
        _, leaves = conditions.setdefault(id(condition), (condition, set()))
        leaves.update(predicate_leaves)

    # with the spliced predicates taken out, the rest must be untouched
    for condition, leaves in conditions.values():
        _remove_spliced_predicate(condition, leaves, leaf_sql)
    if stripped.copy() != before.copy():
        raise RLSSpliceError("The spliced statement changed the original")


def _remove_spliced_predicate(
    condition: exp.Expression,
    leaves: set[str],
    leaf_sql: Callable[[exp.Expression], set[str]],
) -> None:
    """
    Take the spliced predicate, with conjuncts ``leaves``, out of ``condition``.

    A splice writes ``pred`` as a new ``WHERE``/``ON`` condition, or
    ``pred AND (existing)`` in front of an existing one; this undoes either.

    :raises RLSSpliceError: For a condition of any other shape.
    """
    if (
        isinstance(condition, exp.And)
        and isinstance(condition.expression, exp.Paren)
        and leaf_sql(condition.this) == leaves
    ):
        condition.replace(condition.expression.this)
    elif leaf_sql(condition) == leaves:
        holder = condition.parent
        if isinstance(holder, exp.Where):
            holder.pop()
        else:
            condition.pop()
    else:
        raise RLSSpliceError("The spliced condition has an unexpected shape")


def _filtering_condition(node: exp.Table) -> exp.Expression | None:
    """
    The condition a table read's predicate belongs in, if it has one.

    That is the ``ON`` of the read's join, or else the ``WHERE`` of its
    ``SELECT`` (for an inner join, when it has no ``ON``).
    """
    parent = node.parent
    select = parent.parent if parent else None
    if not isinstance(select, exp.Select):
        return None
    if isinstance(parent, exp.Join) and (
        parent.args.get("on") is not None or not _is_inner_join(parent)
    ):
        return parent.args.get("on") if _on_restricts_table(parent) else None
    if (
        isinstance(parent, (exp.From, exp.Join))
        and _where_filters_read(parent, select)
        and (where := select.args.get("where"))
    ):
        return where.this
    return None


def _table_end(source: exp.Table) -> int | None:
    ident = source.find(exp.Identifier)
    meta = getattr(ident, "_meta", None) if ident else None
    if meta is None:
        return None
    return meta.get("end")


def _scan_until_scope_boundary(
    tokens: list[Token],
    anchor: int,
    *,
    stop_at_join: bool,
) -> tuple[str, int | None]:
    """
    Scan tokens forward from ``anchor`` until a clause/scope boundary.

    Returns ``("where", index)`` when a WHERE token is found at depth 0,
    ``("boundary", index)`` for a non-WHERE boundary token, and
    ``("eof", None)`` when no boundary token is found.
    """
    depth = 0
    for i, tok in enumerate(tokens):
        if tok.start <= anchor:
            continue

        if tok.token_type == TokenType.L_PAREN:
            depth += 1
            continue

        if tok.token_type == TokenType.R_PAREN:
            if depth == 0:
                return ("boundary", i)
            depth -= 1
            continue

        if depth > 0:
            continue

        if tok.token_type == TokenType.WHERE:
            return ("where", i)

        if tok.token_type in _CLAUSE_ENDS or (
            stop_at_join and tok.token_type in _JOIN_STARTS
        ):
            return ("boundary", i)

    return ("eof", None)


def _find_condition_end(
    tokens: list[Token],
    start_index: int,
    *,
    stop_at_join: bool,
) -> int:
    """
    Find the end offset for a WHERE/ON condition body.
    """
    depth = 0
    prev_end = tokens[start_index].end
    for index in range(start_index + 1, len(tokens)):
        tok = tokens[index]
        if tok.token_type == TokenType.L_PAREN:
            depth += 1
        elif tok.token_type == TokenType.R_PAREN:
            if depth == 0:
                return prev_end + 1
            depth -= 1
        elif depth == 0 and (
            tok.token_type in _CLAUSE_ENDS
            or (stop_at_join and _ends_join_condition(tokens, index))
        ):
            return prev_end + 1
        prev_end = tok.end
    return prev_end + 1


def _starts_join(tokens: list[Token], index: int) -> bool:
    """
    Does the token at ``index`` start a join (``JOIN``, ``LEFT JOIN``, ...)?

    A join modifier followed by ``(`` is a function call, ``LEFT(x, 2)``.
    """
    token_type = tokens[index].token_type
    if token_type in _JOIN_STARTS:
        return True
    following = tokens[index + 1] if index + 1 < len(tokens) else None
    return (
        token_type in _JOIN_MODIFIERS
        and following is not None
        and following.token_type != TokenType.L_PAREN
    )


def _ends_join_condition(tokens: list[Token], index: int) -> bool:
    """
    Does the token at ``index`` (at the join's depth) end its ``ON`` condition?

    That is a ``WHERE``, the start of the next join, or the comma before the
    next ``FROM`` item.
    """
    return tokens[index].token_type in {
        TokenType.WHERE,
        TokenType.COMMA,
    } or _starts_join(tokens, index)


def _find_where_splice(
    sql: str,
    tokens: list[Token],
    anchor: int,
    pred_sql: str,
    *,
    trailing_clauses: bool = False,
) -> list[tuple[int, str]]:
    """
    Build splices for adding predicate semantics to the SELECT WHERE clause:
    ``pred`` when absent, ``pred AND (existing)`` when present.

    :param trailing_clauses: Whether the ``SELECT`` has clauses after its
        ``FROM`` section. A new ``WHERE`` goes before the first of them, so
        reaching the end of the ``SELECT`` instead means one wasn't recognised.
    :raises RLSSpliceError: When a new ``WHERE`` can't be placed.
    """
    kind, idx = _scan_until_scope_boundary(tokens, anchor, stop_at_join=False)
    if trailing_clauses and (
        idx is None
        or tokens[idx].token_type in {TokenType.R_PAREN, TokenType.SEMICOLON}
    ):
        raise RLSSpliceError("No position for the WHERE clause")
    if kind == "where" and idx is not None:
        if idx + 1 >= len(tokens):
            return [(tokens[idx].end + 1, f" {pred_sql}")]
        body_start = tokens[idx + 1].start
        body_end = _find_condition_end(tokens, idx, stop_at_join=False)
        return [
            (body_start, f"{pred_sql} AND ("),
            (body_end, ")"),
        ]

    if kind == "boundary" and idx is not None:
        return [(_after_previous_token(tokens, idx), f" WHERE {pred_sql}")]

    return [(_end_of_statement(sql, tokens), f" WHERE {pred_sql}")]


def _find_join_splice(
    sql: str,
    tokens: list[Token],
    anchor: int,
    pred_sql: str,
) -> list[tuple[int, str]]:
    """
    Build splices for adding predicate semantics to a JOIN clause:
    ``ON pred`` when ON absent, ``ON pred AND (existing_on)`` when present.
    """
    on_index, boundary_index = _scan_join_clause(tokens, anchor)

    if on_index is not None:
        if on_index + 1 >= len(tokens):
            return [(tokens[on_index].end + 1, f" {pred_sql}")]
        body_start = tokens[on_index + 1].start
        body_end = _find_condition_end(tokens, on_index, stop_at_join=True)
        return [
            (body_start, f"{pred_sql} AND ("),
            (body_end, ")"),
        ]

    if boundary_index is not None:
        return [(_after_previous_token(tokens, boundary_index), f" ON {pred_sql}")]

    return [(_end_of_statement(sql, tokens), f" ON {pred_sql}")]


def _scan_join_clause(
    tokens: list[Token],
    anchor: int,
) -> tuple[int | None, int | None]:
    """
    Find ON and boundary token indexes for a JOIN segment.
    """
    depth = 0
    on_index: int | None = None
    boundary_index: int | None = None

    for i, tok in enumerate(tokens):
        if tok.start <= anchor:
            continue

        if tok.token_type == TokenType.L_PAREN:
            depth += 1
            continue

        if tok.token_type == TokenType.R_PAREN:
            if depth == 0:
                boundary_index = i
                break
            depth -= 1
            continue

        if depth > 0:
            continue

        if tok.token_type == TokenType.ON and on_index is None:
            on_index = i
            continue

        if tok.token_type in _CLAUSE_ENDS or _ends_join_condition(tokens, i):
            boundary_index = i
            break

    return on_index, boundary_index
