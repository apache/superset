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
import random
import re
import time

import pytest
from pytest_mock import MockerFixture

from superset.models.helpers import ExploreMixin

PLACEHOLDER = "superset_declared_fixed"


def _reference_neutralize(sql: str) -> str:
    """The three sequential lazy substitutions ``_neutralize_jinja`` matches."""
    sql = re.sub(r"\{\{.*?\}\}", PLACEHOLDER, sql, flags=re.DOTALL)
    sql = re.sub(r"\{%.*?%\}", " ", sql, flags=re.DOTALL)
    sql = re.sub(r"\{#.*?#\}", " ", sql, flags=re.DOTALL)
    return sql


@pytest.fixture(autouse=True)
def _fixed_sentinel(mocker: MockerFixture) -> None:
    mocker.patch.object(
        ExploreMixin, "_declared_table_sentinel", return_value=PLACEHOLDER
    )


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "SELECT * FROM sales",
        "SELECT * FROM {{ table }}",
        "SELECT * FROM t {% if x %}WHERE a = 1{% endif %}",
        "SELECT 1 {# note #} FROM t",
        "{% {{ a }} %}",
        "{# a {{ b #} }}",
        "{{ a %} b }}",
        "{% a {# b %} c #}",
        "{{ unclosed",
        "{%{{ a }}%}",
        "SELECT '{{' AS x, '}}' AS y",
        "{{\n  table\n}}\n{%\n  if x\n%}",
        "{{" * 5 + "}}",
    ],
)
def test_neutralize_jinja_matches_reference(sql: str) -> None:
    assert ExploreMixin._neutralize_jinja(sql) == _reference_neutralize(sql)


def test_neutralize_jinja_random_strings_match_reference() -> None:
    rng = random.Random(11)  # noqa: S311
    alphabet = "{}%#ab \n"
    for _ in range(5000):
        sql = "".join(rng.choices(alphabet, k=rng.randint(0, 40)))
        assert ExploreMixin._neutralize_jinja(sql) == _reference_neutralize(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "{{" * 100_000,
        "{%" * 100_000,
        "{#" * 100_000,
        "{{{%{#" * 50_000,
        "SELECT * FROM t WHERE " + "{{" * 100_000 + "}}",
    ],
)
def test_neutralize_jinja_long_input_is_fast(sql: str) -> None:
    start = time.perf_counter()
    ExploreMixin._neutralize_jinja(sql)
    assert time.perf_counter() - start < 1.0
