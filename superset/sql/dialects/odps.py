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
  single-quoted, with quotes escaped by a backslash. Backslash sequences are
  kept as written (see ``Odps.UNESCAPED_SEQUENCES``);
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

from sqlglot import exp, generator, parser, tokens
from sqlglot.dialects.dialect import Dialect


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
    """
    if expression.args.get("flag"):
        return self.function_fallback_sql(expression)
    return self.binary(expression, "RLIKE")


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
    that was written is kept.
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
    UNESCAPED_SEQUENCES = {"\\\\": "\\\\"}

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
