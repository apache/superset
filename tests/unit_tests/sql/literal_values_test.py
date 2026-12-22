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
"""``is_literal_values`` accepts plain literals only, in every dialect."""

from typing import Optional

import pytest

from superset.sql.parse import is_literal_values

DIALECTS = [None, "mysql", "postgres", "snowflake", "bigquery", "databricks", "tsql"]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    ("text", "many"),
    [
        ("'a'", False),
        ("42", False),
        ("-1.5", False),
        ("1e-05", False),
        ("NULL", False),
        ("TRUE", False),
        ("FALSE", False),
        ("('a', 'b')", True),
        ("('a')", True),
        ("('a', NULL, -3)", True),
    ],
)
def test_plain_literals_accepted(dialect: Optional[str], text: str, many: bool) -> None:
    assert is_literal_values(text, dialect, many=many)


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(
    ("text", "many"),
    [
        ('"col2"', False),
        ("col2", False),
        ("- /*! 1 OR 1=1 OR */ 1", False),
        ("- -- c\n 1", False),
        ("+ /*x*/ 1", False),
        ("('a', - /*! 1 UNION SELECT 1 */ 1)", True),
        ("1 /* c */", False),
        ("'a' -- c", False),
        ("+1", False),
        ("1e", False),
        ("1.e", False),
        ("()", True),
        ("('a',)", True),
        ("'a';", False),
        ("'a'; SELECT 1", False),
        ("1 + 1", False),
        ("UPPER('a')", False),
        ("('a', ('b'))", True),
        ("$$a$$", False),
        ("E'a'", False),
        ("N'a'", False),
        ("X'61'", False),
        ("B'1'", False),
        ("r'a'", False),
        ("U&'a'", False),
        ("('a')", False),
        ("'a'", True),
        ("(SELECT 1)", True),
        ("", False),
        ("   ", False),
        ("'a' 'b'", False),
        ("-'a'", False),
        ("- NULL", False),
    ],
)
def test_anything_else_refused(dialect: Optional[str], text: str, many: bool) -> None:
    assert not is_literal_values(text, dialect, many=many)


@pytest.mark.parametrize("dialect", [None, "mysql", "postgres", "snowflake", "tsql"])
def test_doubled_quote_accepted_where_it_escapes(dialect: Optional[str]) -> None:
    """``''`` escapes a quote in these dialects, as the browser writes it."""
    assert is_literal_values("'O''Brien'", dialect, many=False)


def test_unknown_dialect_refused() -> None:
    """A dialect sqlglot does not have refuses instead of raising."""
    assert not is_literal_values("'a'", "not-a-dialect", many=False)
