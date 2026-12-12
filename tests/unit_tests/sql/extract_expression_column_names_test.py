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
Tests for extract_expression_column_names in superset/sql/parse.py
"""

import pytest
from pytest_mock import MockerFixture

from superset.sql.parse import extract_expression_column_names, MAX_FRAGMENT_LENGTH


@pytest.mark.parametrize(
    "expression,engine,expected",
    [
        ("SUM(amount)", "postgresql", {"amount"}),
        ("t.Amount + Tax", "postgresql", {"amount", "tax"}),
        ('SUM("Order Amount")', "postgresql", {"order amount"}),
        ("SUM(`Order Amount`)", "mysql", {"order amount"}),
        ("CASE WHEN a > 0 THEN b ELSE c END", None, {"a", "b", "c"}),
        ("COUNT(*)", "postgresql", set()),
        ("1 + 1", "postgresql", set()),
        ("SUM(amount)", "not-a-real-engine", {"amount"}),
    ],
)
def test_extract_expression_column_names(
    expression: str, engine: str | None, expected: set[str]
) -> None:
    assert extract_expression_column_names(expression, engine) == expected


@pytest.mark.parametrize(
    "expression",
    [
        "SUM(((amount",
        "(" * 5000 + "a" + ")" * 5000,
    ],
)
def test_extract_expression_column_names_unparsable(expression: str) -> None:
    assert extract_expression_column_names(expression, "postgresql") is None


def test_extract_expression_column_names_length_cap(mocker: MockerFixture) -> None:
    parse_one = mocker.patch("superset.sql.parse.sqlglot.parse_one")
    expression = "a" * (MAX_FRAGMENT_LENGTH + 1)
    assert extract_expression_column_names(expression, "postgresql") is None
    parse_one.assert_not_called()


def test_extract_expression_column_names_nothing_parsed(
    mocker: MockerFixture,
) -> None:
    mocker.patch("superset.sql.parse.sqlglot.parse_one", return_value=None)
    assert extract_expression_column_names("", "postgresql") is None
