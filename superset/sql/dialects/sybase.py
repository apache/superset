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
from sqlglot.errors import UnsupportedError
from sqlglot.tokens import Token


class Sybase(TSQL):
    """Keep double quotes distinct from brackets, independent of ASE quoting mode."""

    class Tokenizer(TSQL.Tokenizer):
        """Retain REAL as a named ASE type rather than conflating it with FLOAT."""

        KEYWORDS = {
            name: token
            for name, token in TSQL.Tokenizer.KEYWORDS.items()
            if name != "REAL"
        }

    class Parser(TSQL.Parser):
        """Preserve ASE function calls and remember double-quoted input tokens."""

        # Keep ASE calls opaque where T-SQL normalization changes their meaning:
        # CURRENT_USER cannot take a server ID; LEN differs from CHAR_LENGTH;
        # FORMAT/DATETIME2 are SQL Server-specific; NEWID takes an ASE option;
        # ASE calls population variance VAR_POP, not VARIANCE_POP; LOG accepts
        # no base argument; and SQUARE returns FLOAT rather than POWER's input type.
        FUNCTIONS = {
            name: parser
            for name, parser in TSQL.Parser.FUNCTIONS.items()
            if name
            not in {
                "SUSER_NAME",
                "CHAR_LENGTH",
                "DATENAME",
                "DATEDIFF",
                "NEWID",
                "VAR_POP",
                "LOG10",
                "SQUARE",
            }
        }

        def _parse_if(self) -> exp.Expression | None:
            """Keep a leading IF opaque, as ASE's generic parse did before.

            T-SQL's IF parser rejects valid ASE batches such as
            ``IF 1 = 1 UPDATE t SET a = 1``; mutation checks classify the text.
            """
            if self._tokens[0] is self._prev:
                return self._parse_as_command(self._prev)
            return super()._parse_if()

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

        # ASE has TEXT, not SQL Server's VARCHAR(MAX) replacement, and spells
        # its row timestamp type TIMESTAMP rather than ROWVERSION.
        # Date-time TIMESTAMP nodes from other dialects must use DATETIME;
        # ASE-native TIMESTAMP parses as ROWVERSION, not a date-time type.
        TYPE_MAPPING = {
            **TSQL.Generator.TYPE_MAPPING,
            exp.DType.TEXT: "TEXT",
            exp.DType.TIMESTAMP: "DATETIME",
            exp.DType.DATE32: "DATE",
            exp.DType.TIMESTAMP_S: "BIGDATETIME",
            exp.DType.TIMESTAMP_MS: "BIGDATETIME",
            exp.DType.ROWVERSION: "TIMESTAMP",
        }

        # CURRENT_DATE returns a date, whereas GETDATE includes the time.
        TRANSFORMS = {
            **TSQL.Generator.TRANSFORMS,
            exp.CurrentDate: lambda self, expression: "CURRENT_DATE()",
        }

        def datatype_sql(self, expression: exp.DataType) -> str:
            """Use ASE temporal spellings or reject unsupported representations."""
            dtype = expression.this
            if dtype in {
                exp.DType.TIMESTAMPTZ,
                exp.DType.TIMESTAMPLTZ,
                exp.DType.TIMETZ,
            }:
                raise UnsupportedError("SAP ASE has no time-zone-aware temporal type")
            if dtype in {
                exp.DType.TIMESTAMP_NS,
                exp.DType.TIME_NS,
                exp.DType.DATETIME64,
            }:
                raise UnsupportedError(
                    "Temporal type requires explicit conversion for SAP ASE"
                )
            if dtype in {
                exp.DType.TIMESTAMP,
                exp.DType.TIMESTAMPNTZ,
                exp.DType.DATETIME2,
                exp.DType.DATETIME,
                exp.DType.TIME,
            }:
                if expression.expressions:
                    precision = expression.expressions[0].this
                    if (
                        not isinstance(precision, exp.Literal)
                        or not precision.is_int
                        or not 0 <= int(precision.this) <= 6
                    ):
                        raise UnsupportedError(
                            "SAP ASE temporal precision cannot exceed six digits"
                        )
                    return "BIGTIME" if dtype == exp.DType.TIME else "BIGDATETIME"
                if dtype in {exp.DType.TIMESTAMPNTZ, exp.DType.DATETIME2}:
                    return "BIGDATETIME"
            return super().datatype_sql(expression)

        def identifier_sql(self, expression: exp.Identifier) -> str:
            """Retain double quotes; leave bracketed and generated names to T-SQL."""
            if expression.quoted and expression.meta.get("sybase_double_quoted"):
                return '"' + expression.name.replace('"', '""') + '"'
            return super().identifier_sql(expression)
