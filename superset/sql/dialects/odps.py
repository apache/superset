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

This dialect starts from sqlglot's base dialect, which leaves those three
alone, and changes what MaxCompute needs: backtick-quoted identifiers,
single- or double-quoted string literals escaped with a backslash, ``STRING``
for text types, and ``DATEDIFF`` and ``TO_CHAR`` calls kept as written.

The base dialect still normalizes some other functions to an equivalent
spelling (``RLIKE`` becomes ``REGEXP_LIKE``, ``INSTR`` becomes
``STR_POSITION`` and ``DATE_ADD(ds, 1)`` gains an explicit ``'DAY'`` unit), so
this is not a full MaxCompute pass-through.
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


class Odps(Dialect):
    """
    Superset's ODPS (MaxCompute) dialect, built on sqlglot's base dialect.
    """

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
