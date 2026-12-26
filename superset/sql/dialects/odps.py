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
ODPS (MaxCompute) dialect for Superset.

sqlglot has no MaxCompute dialect. Mapping ``odps`` to Hive gets identifier
quoting and ``STRING`` right, but Hive's generator also rewrites MaxCompute
functions it doesn't support (it drops the ``DATEDIFF`` unit and the
``REGEXP_REPLACE`` occurrence, and turns ``NAMED_STRUCT`` into ``STRUCT``).
SQL Lab runs the regenerated SQL, so those rewrites change what a query does.

This dialect starts from sqlglot's base dialect, which leaves
``REGEXP_REPLACE`` and ``NAMED_STRUCT`` alone, and changes what MaxCompute
needs:

- identifiers are quoted with backticks and text types are ``STRING``;
- string literals take single or double quotes and are regenerated
  single-quoted, with single quotes escaped by a backslash; a double quote is
  written bare. Other backslash sequences are kept as written (see
  ``Odps.UNESCAPED_SEQUENCES`` and ``Odps.Generator.escape_str``);
- ``DATEDIFF`` and ``TO_CHAR`` calls are kept as written. The base dialect
  would unquote the ``DATEDIFF`` unit (``'mm'`` becomes ``MM``) and turn
  ``TO_CHAR(dt, fmt)`` into a cast;
- ``RLIKE``, ``INSTR``, ``WEEKOFYEAR`` and two-argument ``DATE_ADD`` keep
  their MaxCompute spelling. The base dialect would generate ``REGEXP_LIKE``,
  ``STR_POSITION``, ``WEEK_OF_YEAR`` and a third ``'DAY'`` argument.

This is not a full MaxCompute pass-through:

- MaxCompute doesn't escape a quote by doubling it, so ``'it''s'`` is the two
  adjacent literals ``'it'`` and ``'s'``. Adjacent literals are regenerated as
  one ``CONCAT`` call, here ``CONCAT('it', 's')``;
- the base dialect still normalizes other syntax, for example ``NVL`` becomes
  ``COALESCE``, ``IF`` becomes ``CASE WHEN``, ``SUBSTR`` becomes ``SUBSTRING``,
  ``POW`` becomes ``POWER`` and ``a REGEXP b`` becomes ``a RLIKE b``.
"""

from __future__ import annotations

import re
from typing import Any

from sqlglot import exp, generator, parser, tokens
from sqlglot.dialects.dialect import Dialect

# The units of a string literal's value: an escaped backslash, a backslash at
# the end, a backslash and the character after it, or any other character.
_STRING_UNIT = re.compile(r"\\\\|\\\Z|\\.|.", re.DOTALL)

# Operands that bind more loosely than ``RLIKE`` and need parentheses around
# them when a ``REGEXP_LIKE(...)`` call is written as an operator.
_LOOSER_THAN_RLIKE = (exp.Connector, exp.Escape, exp.Not, exp.Predicate)

# Operators that take ``RLIKE`` as an operand without parentheses: it binds
# more tightly than ``AND``, ``OR`` and ``NOT``, and an ``ESCAPE`` clause is a
# suffix of the predicate it follows, which can't be parenthesized.
_LOOSER_PARENTS = (exp.Connector, exp.Escape, exp.Not, exp.Paren)

# Every other operator. As an operand of one of these, ``RLIKE`` is
# parenthesized. That includes the comparisons: an engine that gives ``=`` and
# ``RLIKE`` the same precedence reads ``b = a RLIKE 'x'`` left to right.
_OPERATORS = (exp.Binary, exp.Unary, exp.Bracket, exp.Between, exp.In)


def _anonymous_datediff(args: list[exp.Expr]) -> exp.Anonymous:
    """
    Keep ``DATEDIFF`` arguments verbatim.

    The base parser reads the third argument as a date part and generates it
    unquoted (``'mm'`` becomes ``MM``); MaxCompute takes it as a string.
    """
    return exp.Anonymous(this="DATEDIFF", expressions=args)


def _anonymous_to_char(args: list[exp.Expr]) -> exp.Anonymous:
    """
    Keep ``TO_CHAR`` arguments verbatim.

    The base dialect turns ``TO_CHAR(dt, fmt)`` into a plain cast to text, which
    drops the format; MaxCompute needs it to build values such as ``yyyymmdd``
    partition keys.
    """
    return exp.Anonymous(this="TO_CHAR", expressions=args)


def _rlike_sql(self: generator.Generator, expression: exp.RegexpLike) -> str:
    """
    Generate ``a RLIKE b``; a call with flags stays a ``REGEXP_LIKE`` call.

    The arguments of a ``REGEXP_LIKE(...)`` call can be expressions that bind
    more loosely than the operator (``REGEXP_LIKE(a OR b, 'x')``). Those are
    parenthesized, so the operator applies to the same operands as the call.

    The call can also be an operand itself (``REGEXP_LIKE(a, 'x') || 'y'``).
    Under any operator other than ``AND``, ``OR`` and ``NOT`` the generated
    ``a RLIKE 'x'`` is parenthesized, so it stays one operand.
    """
    if expression.args.get("flag"):
        return self.function_fallback_sql(expression)

    parent = expression.parent
    is_operand = isinstance(parent, _OPERATORS) and not isinstance(
        parent, _LOOSER_PARENTS
    )

    operands = [
        exp.Paren(this=operand) if isinstance(operand, _LOOSER_THAN_RLIKE) else operand
        for operand in (expression.this.copy(), expression.expression.copy())
    ]
    sql = self.binary(
        exp.RegexpLike(this=operands[0], expression=operands[1]),
        "RLIKE",
    )
    return f"({sql})" if is_operand else sql


def _instr_sql(self: generator.Generator, expression: exp.StrPosition) -> str:
    """
    Generate ``INSTR(str, substr[, start[, nth]])``.
    """
    return self.func(
        "INSTR",
        expression.this,
        expression.args.get("substr"),
        expression.args.get("position"),
        expression.args.get("occurrence"),
    )


def _date_add_sql(self: generator.Generator, expression: exp.DateAdd) -> str:
    """
    Generate ``DATE_ADD`` without the ``'DAY'`` unit the base dialect appends.

    MaxCompute's ``DATE_ADD(startdate, delta)`` takes two arguments. A unit
    that was written is kept as an upper-case string: the parser reads it as a
    date part, which doesn't keep its case or how it was quoted.
    """
    unit = expression.args.get("unit")
    return self.func(
        "DATE_ADD",
        expression.this,
        expression.expression,
        exp.Literal.string(unit.name) if unit else None,
    )


class Odps(Dialect):
    """
    Superset's ODPS (MaxCompute) dialect, built on sqlglot's base dialect.
    """

    # Keep an escaped backslash as the two characters that were written, and
    # don't escape backslashes when generating. A backslash sequence sqlglot
    # doesn't decode (``\d``, ``\%``, ``\001``) stays in the literal as written,
    # so decoding ``\\`` to one backslash would give ``'\d'`` and ``'\\d'`` the
    # same value and regenerate both as ``'\\d'``. MaxCompute drops the
    # backslash of an escape it doesn't define, so those are different strings
    # there. String literal values in this dialect therefore hold backslash
    # sequences in their written form.
    #
    # An escaped quote is the exception: it is read as the quote alone in
    # either quote style, because the generator writes every literal in single
    # quotes and escapes the quotes itself. Left as written, the ``\'`` of
    # ``"it\'s"`` would be escaped a second time.
    UNESCAPED_SEQUENCES = {"\\\\": "\\\\", "\\'": "'", '\\"': '"'}

    class Tokenizer(tokens.Tokenizer):
        IDENTIFIERS = ["`"]
        QUOTES = ["'", '"']
        # MaxCompute escapes with a backslash; doubling the quote (the base
        # dialect's ``''``) reads as two adjacent literals there.
        STRING_ESCAPES = ["\\"]

    class Parser(parser.Parser):
        FUNCTIONS = {
            **parser.Parser.FUNCTIONS,
            "DATEDIFF": _anonymous_datediff,
            "TO_CHAR": _anonymous_to_char,
        }

    class Generator(generator.Generator):
        TYPE_MAPPING = {
            **generator.Generator.TYPE_MAPPING,
            exp.DType.TEXT: "STRING",
        }
        TRANSFORMS = {
            **generator.Generator.TRANSFORMS,
            exp.DateAdd: _date_add_sql,
            exp.RegexpLike: _rlike_sql,
            exp.StrPosition: _instr_sql,
            exp.WeekOfYear: lambda self, e: self.func("WEEKOFYEAR", e.this),
        }

        def escape_str(self, text: str, *args: Any, **kwargs: Any) -> str:
            """
            Escape the text of a string literal so it reads back as one literal.

            The tokenizer reads a literal left to right as escaped backslashes
            (kept as two characters), escaped quotes, the control characters
            sqlglot decodes (``\\n``), a backslash with any other character
            (both kept) and plain characters. This writes each of those back
            the way it was read.

            Text that didn't come from the tokenizer, such as a date part
            written as a backtick identifier, can also hold a lone backslash
            before a quote or at the end. Written as is, that backslash would
            escape the quote that follows it, or the closing quote, and the
            literal would end somewhere else. It is doubled instead.

            The remaining arguments are for byte strings, raw strings and other
            delimiters, none of which this dialect's tokenizer defines; every
            string is written the same way.
            """
            quote = self.dialect.QUOTE_END
            control_characters = self.dialect.ESCAPED_SEQUENCES

            def escape_unit(match: re.Match[str]) -> str:
                unit = match.group()
                if unit == "\\\\":
                    return unit
                if unit == "\\":
                    # a lone backslash at the end
                    return "\\\\"
                if unit == quote:
                    return "\\" + unit
                if len(unit) == 1:
                    return control_characters.get(unit, unit)
                # a lone backslash and the character after it
                if unit[1] == quote:
                    return "\\\\\\" + quote
                if unit[1] == '"':
                    return '\\\\"'
                return unit

            return self._replace_line_breaks(_STRING_UNIT.sub(escape_unit, text))
