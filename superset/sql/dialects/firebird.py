# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements. See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership. The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License. You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied. See the License for the
# specific language governing permissions and limitations
# under the License.

"""
Firebird dialect.

Firebird limits rows with its own clauses instead of ``LIMIT``/``OFFSET``:

    SELECT FIRST 10 SKIP 20 * FROM t
    SELECT * FROM t ROWS 21 TO 30

``ROWS`` is also what the ``sqlalchemy-firebird`` driver compiles every
SQLAlchemy ``.limit()``/``.offset()`` into, so Superset's own queries (the
dataset preview, chart queries) use it. sqlglot has no Firebird dialect, and its
generic dialect reads the ``ROWS`` keyword as a table alias and then fails on
the number after it. This dialect parses both forms into regular ``Limit`` and
``Offset`` nodes, and writes them back as ``ROWS``, which every Firebird
release since 2.0 accepts. Three cases are written as ``FIRST``/``SKIP``
instead: a row limit on one operand of a ``UNION`` (a trailing ``ROWS`` would
apply to the whole ``UNION``), an integer offset with no row count (``OFFSET``
needs Firebird 3), and a ``FIRST``/``SKIP`` whose values aren't all integers
(``ROWS`` would repeat the ``SKIP`` value, changing the number and order of
bound parameters). For the same reason, an ``OFFSET`` with no row count whose
value isn't an integer is written back as ``OFFSET``, after the ``WHERE``
clause.

The dialect also keeps a few spellings that sqlglot's generic dialect would
write in a form Firebird rejects, or can't read at all:

    SUBSTRING(a FROM 1 FOR 2)
    CHAR_LENGTH(a)
    MOD(x, 3)
    a CONTAINING 'x'
    a STARTING WITH 'x'

Only Firebird's own names are mapped. ``LENGTH``, ``LEN`` and ``SUBSTR`` aren't
Firebird built-ins, so a call to one of them is written back as typed.
"""

from __future__ import annotations

from sqlglot import exp, generator, parser
from sqlglot.dialects.dialect import Dialect, rename_func
from sqlglot.tokens import TokenType

# tokens that can hold a FIRST/SKIP value: a number, a parameter, or `(expr)`
VALUE_TOKENS = {
    TokenType.NUMBER,
    TokenType.PLACEHOLDER,
    TokenType.PARAMETER,
    TokenType.L_PAREN,
}


class Containing(exp.Expression, exp.Binary, exp.Predicate):
    """``a [NOT] CONTAINING b``: a case-insensitive substring match."""

    arg_types = {"this": True, "expression": True, "negate": False}


class StartingWith(exp.Expression, exp.Binary, exp.Predicate):
    """``a [NOT] {STARTING | STARTS} [WITH] b``: a case-sensitive prefix match."""

    arg_types = {"this": True, "expression": True, "negate": False}


# the keyword that starts each predicate
PREDICATES: dict[str, type[exp.Binary]] = {
    "CONTAINING": Containing,
    "STARTING": StartingWith,
    "STARTS": StartingWith,
}


def _is_int(expression: exp.Expr | None) -> bool:
    return isinstance(expression, exp.Literal) and expression.is_int


def _plus_one(expression: exp.Expr) -> exp.Expr:
    if _is_int(expression):
        return exp.Literal.number(int(expression.name) + 1)
    return exp.Add(this=expression.copy(), expression=exp.Literal.number(1))


def _rows_bounds(
    count: exp.Expr,
    skip: exp.Expr,
) -> tuple[exp.Expr, exp.Expr] | None:
    """
    Return ``(m, n)`` if ``count``/``skip`` are the ``(n) - (m) + 1`` and
    ``(m) - 1`` that ``Parser._parse_rows`` builds for ``ROWS m TO n``.
    """
    one = exp.Literal.number(1)
    if (
        isinstance(skip, exp.Sub)
        and skip.expression == one
        and isinstance(count, exp.Add)
        and count.expression == one
        and isinstance(count.this, exp.Sub)
        and count.this.expression == skip.this
    ):
        return skip.this.unnest(), count.this.this.unnest()
    return None


def _first_skip_value(expression: exp.Expr) -> str:
    """
    Write a ``FIRST``/``SKIP`` value. Only an integer and a ``?`` parameter are
    written bare; anything else (a named parameter included) goes in
    parentheses, which is the only form the parser reads back.
    """
    expression = expression.unnest()
    if _is_int(expression) or (
        isinstance(expression, exp.Placeholder) and not expression.this
    ):
        return expression.sql(dialect=Firebird)
    return exp.paren(expression, copy=True).sql(dialect=Firebird)


def _unparenthesized(expression: exp.Expr) -> exp.Expr:
    """
    Strip grouping parentheses. A sub-query is left alone: its parentheses are
    part of its syntax.
    """
    while type(expression) is exp.Paren:
        expression = expression.this
    return expression


def _substring_sql(self: generator.Generator, expression: exp.Substring) -> str:
    """
    Write ``SUBSTRING(a FROM m [FOR n])``, the only form Firebird has. A
    substring with no start position starts at 1.
    """
    this = self.sql(expression, "this")
    start = self.sql(expression, "start") or "1"
    length = self.sql(expression, "length")
    for_length = f" FOR {length}" if length else ""
    return f"SUBSTRING({this} FROM {start}{for_length})"


def _mod_sql(self: generator.Generator, expression: exp.Mod) -> str:
    """
    Write ``MOD(a, b)``; Firebird has no ``%`` operator. sqlglot groups each
    operand of the operator form in parentheses, which a function argument
    doesn't need.
    """
    return self.func(
        "MOD",
        _unparenthesized(expression.this),
        _unparenthesized(expression.expression),
    )


def _predicate_sql(
    self: generator.Generator,
    expression: Containing | StartingWith,
    keyword: str,
) -> str:
    negate = "NOT " if expression.args.get("negate") else ""
    return self.binary(expression, f"{negate}{keyword}")


class Firebird(Dialect):
    """
    Firebird dialect, with support for ``FIRST``/``SKIP`` and ``ROWS``.
    """

    class Parser(parser.Parser):
        """Firebird SQL parser."""

        # not Firebird built-ins: a call to one of these is a function the
        # database declares itself, and is written back as typed
        FUNCTIONS = {
            name: builder
            for name, builder in parser.Parser.FUNCTIONS.items()
            if name not in {"LENGTH", "LEN", "SUBSTR"}
        }

        # `FROM t ROWS 10` limits rows; it doesn't alias `t` as "ROWS"
        TABLE_ALIAS_TOKENS = parser.Parser.TABLE_ALIAS_TOKENS - {TokenType.ROWS}

        QUERY_MODIFIER_PARSERS = {
            **parser.Parser.QUERY_MODIFIER_PARSERS,
            TokenType.ROWS: lambda self: ("limit", self._parse_rows()),
        }

        def _parse_rows(self) -> exp.Limit:
            """
            Parse ``ROWS m [TO n]``, where ``m`` and ``n`` are 1-based row
            positions, into a ``Limit`` (with an ``offset`` that
            ``_parse_query_modifiers`` moves into its own ``Offset`` node).
            """
            self._match(TokenType.ROWS)
            start = self._parse_term()
            if start is None:
                self.raise_error("Expected a row count after ROWS")
            if not self._match_text_seq("TO"):
                return exp.Limit(expression=start)

            end = self._parse_term()
            if end is None:
                self.raise_error("Expected a row position after TO")
            if _is_int(start) and _is_int(end):
                skip = int(start.name) - 1
                return exp.Limit(
                    expression=exp.Literal.number(max(int(end.name) - skip, 0)),
                    offset=exp.Literal.number(skip) if skip else None,
                )

            # sqlalchemy-firebird writes `.limit(n).offset(o)` as
            # `ROWS o + 1 TO o + n`
            if (
                isinstance(start, exp.Add)
                and isinstance(end, exp.Add)
                and start.this == end.this
                and start.expression == exp.Literal.number(1)
            ):
                return exp.Limit(expression=end.expression, offset=start.this)

            # anything else keeps both bounds as written; the generator
            # recognizes this shape and writes `ROWS m TO n` back unchanged
            start, end = exp.paren(start, copy=False), exp.paren(end, copy=False)
            return exp.Limit(
                expression=exp.Add(
                    this=exp.Sub(this=end, expression=start.copy()),
                    expression=exp.Literal.number(1),
                ),
                offset=exp.Sub(this=start, expression=exp.Literal.number(1)),
            )

        def _parse_range(
            self,
            this: exp.Expr | None = None,
            parse_is: bool = False,
        ) -> exp.Expr | None:
            """
            Parse ``a [NOT] CONTAINING b`` and ``a [NOT] {STARTING | STARTS}
            [WITH] b`` after the predicates sqlglot knows. None of the keywords
            has a token type of its own, so they are matched by their text; a
            quoted identifier spelled the same way is not a keyword. Neither
            is an unquoted one with no value after it: Firebird reads that as
            a column alias (``SELECT 1 containing FROM t``).
            """
            this = super()._parse_range(this, parse_is=parse_is)
            if this is None:
                return None

            index = self._index
            negate = self._match(TokenType.NOT)
            keyword = self._curr.text.upper() if self._curr else ""
            predicate = (
                PREDICATES.get(keyword)
                if self._match(TokenType.VAR, advance=False)
                else None
            )
            if predicate is None:
                self._retreat(index)
                return this

            self._advance()
            if predicate is StartingWith:
                self._match(TokenType.WITH)
            value = self._parse_bitwise()
            if value is None:
                self._retreat(index)
                return this
            return self.expression(
                predicate(this=this, expression=value, negate=negate or None)
            )

        def _parse_firebird_value(self, keyword: str) -> exp.Expr | None:
            """
            Parse the value of a ``FIRST`` or ``SKIP`` clause, if one is next.
            """
            if not (
                self._curr
                and self._curr.text.upper() == keyword
                and self._next
                and self._next.token_type in VALUE_TOKENS
            ):
                return None

            self._advance()
            if self._match(TokenType.L_PAREN):
                value = self._parse_term()
                self._match_r_paren()
                return value
            return self._parse_placeholder() or self._parse_primary()

        def _parse_limit(
            self,
            this: exp.Expr | None = None,
            top: bool = False,
            skip_limit_token: bool = False,
        ) -> exp.Expr | None:
            if top and not skip_limit_token:
                first = self._parse_firebird_value("FIRST")
                skip = self._parse_firebird_value("SKIP")
                if first is not None or skip is not None:
                    limit = exp.Limit(expression=first, offset=skip)
                    limit.meta["top"] = True
                    return limit

            return super()._parse_limit(
                this=this,
                top=top,
                skip_limit_token=skip_limit_token,
            )

        def _parse_query_modifiers(self, this):  # type: ignore[no-untyped-def]
            this = super()._parse_query_modifiers(this)

            # Move the offset of `FIRST m SKIP n` and `ROWS m TO n` into an
            # `Offset` node, where the rest of sqlglot and Superset expect it.
            limit = this.args.get("limit") if isinstance(this, exp.Query) else None
            if isinstance(limit, exp.Limit) and limit.args.get("offset") is not None:
                if this.args.get("offset"):
                    self.raise_error("Found multiple 'OFFSET' clauses")
                offset = exp.Offset(expression=limit.args["offset"])
                # `SKIP` belongs to its own SELECT, even in a UNION operand
                offset.meta["top"] = limit.meta.get("top", False)
                this.set("offset", offset)
                limit.set("offset", None)
                if limit.expression is None:  # `SKIP n` with no `FIRST`
                    this.set("limit", None)

            return this

        def _parse_set_operations(self, this):  # type: ignore[no-untyped-def]
            this = super()._parse_set_operations(this)

            # sqlglot moves the last operand's offset onto the whole set
            # operation; put back one that came from that operand's `SKIP`.
            # That operand can be nested: sqlglot groups `b INTERSECT c` in
            # `a UNION b INTERSECT c` into a subquery.
            offset = (
                this.args.get("offset") if isinstance(this, exp.SetOperation) else None
            )
            if offset is not None and offset.meta.get("top"):
                operand = this
                while isinstance(operand, (exp.SetOperation, exp.Subquery)):
                    operand = (
                        operand.expression
                        if isinstance(operand, exp.SetOperation)
                        else operand.this
                    )
                operand.set("offset", offset.pop())

            return this

    class Generator(generator.Generator):
        """Firebird SQL generator."""

        # a UNION operand's limit is written as `FIRST`/`SKIP`, not parenthesized
        SET_OP_LIMITS = True

        TRANSFORMS = {
            **generator.Generator.TRANSFORMS,
            exp.Length: rename_func("CHAR_LENGTH"),
            exp.Mod: _mod_sql,
            exp.Substring: _substring_sql,
            Containing: lambda self, e: _predicate_sql(self, e, "CONTAINING"),
            StartingWith: lambda self, e: _predicate_sql(self, e, "STARTING WITH"),
        }

        def select_sql(self, expression: exp.Select) -> str:
            limit = expression.args.get("limit")
            offset = expression.args.get("offset")
            in_set_op = isinstance(expression.parent, exp.SetOperation)
            # a `FIRST`/`SKIP` that isn't all integers is kept as written
            as_written = any(
                node is not None
                and node.meta.get("top")
                and not _is_int(node.expression)
                for node in (limit, offset)
            )
            # so is an `OFFSET` that isn't an integer: moving it into a `SKIP`
            # would put its parameter ahead of the ones in the `WHERE` clause
            offset_only = (
                limit is None
                and offset is not None
                and (offset.meta.get("top") or _is_int(offset.expression))
            )
            if not (
                offset_only
                or (in_set_op and isinstance(limit, exp.Limit))
                or as_written
            ):
                return super().select_sql(expression)

            # `SELECT FIRST m SKIP n ...`
            clauses = []
            if limit is not None:
                clauses.append(f"FIRST {_first_skip_value(limit.expression)}")
            if offset is not None:
                clauses.append(f"SKIP {_first_skip_value(offset.expression)}")
            select = expression.copy()
            for arg in ("limit", "offset", "with_"):
                select.set(arg, None)
            sql = super().select_sql(select)
            return self.prepend_ctes(
                expression,
                f"SELECT {' '.join(clauses)}{sql[len('SELECT') :]}",
            )

        def limit_sql(self, expression: exp.Limit, top: bool = False) -> str:
            this = self.sql(expression, "this")
            count = expression.expression
            parent = expression.parent
            offset = parent.args.get("offset") if parent else None
            if not isinstance(offset, exp.Offset):
                return f"{this}{self.seg('ROWS')} {self.sql(count)}"

            skip = offset.expression
            if _is_int(skip) and _is_int(count):
                start = int(skip.name) + 1
                end = int(skip.name) + int(count.name)
                return f"{this}{self.seg('ROWS')} {start} TO {end}"

            if bounds := _rows_bounds(count, skip):
                start_sql, end_sql = (self.sql(bound) for bound in bounds)
                return f"{this}{self.seg('ROWS')} {start_sql} TO {end_sql}"

            start_sql = self.sql(_plus_one(skip))
            end_sql = self.sql(exp.Add(this=skip.copy(), expression=count.copy()))
            return f"{this}{self.seg('ROWS')} {start_sql} TO {end_sql}"

        def offset_sql(self, expression: exp.Offset) -> str:
            # with a row count, the offset is part of `ROWS m TO n`
            parent = expression.parent
            limit = parent.args.get("limit") if parent else None
            if isinstance(limit, exp.Limit):
                return self.sql(expression, "this")
            return f"{super().offset_sql(expression)} ROWS"
