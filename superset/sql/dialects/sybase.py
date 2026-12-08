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

"""SAP ASE's T-SQL syntax with quote-preserving SQL generation."""

from __future__ import annotations

from sqlglot import exp
from sqlglot.dialects.tsql import TSQL
from sqlglot.tokens import Token


class Sybase(TSQL):
    """Keep double quotes distinct from brackets, independent of ASE quoting mode."""

    class Parser(TSQL.Parser):
        """Remember which quoted tokens used double quotes in the input."""

        def parse(
            self, raw_tokens: list[Token], sql: str
        ) -> list[exp.Expression | None]:
            """Preserve delimiters without choosing a QUOTED_IDENTIFIER mode."""
            statements = super().parse(raw_tokens, sql)
            for statement in statements:
                if statement is None:
                    continue
                for identifier in statement.find_all(exp.Identifier):
                    start = identifier.meta.get("start")
                    if (
                        identifier.quoted
                        and isinstance(start, int)
                        and sql[start] == '"'
                    ):
                        identifier.meta["sybase_double_quoted"] = True
            return statements

    class Generator(TSQL.Generator):
        """Avoid rewriting an ASE double-quoted string as a bracketed identifier."""

        def identifier_sql(self, expression: exp.Identifier) -> str:
            """Retain double quotes; leave bracketed and generated names to T-SQL."""
            if expression.quoted and expression.meta.get("sybase_double_quoted"):
                return '"' + expression.name.replace('"', '""') + '"'
            return super().identifier_sql(expression)
