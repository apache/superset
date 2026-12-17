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

from superset.utils.jinja_blocks import (
    contains_jinja_block,
    strip_delimited,
    strip_jinja_blocks,
)

# The pattern the helpers replace; kept here as the reference behavior.
REFERENCE_RE = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)

CASES = [
    "",
    "plain_column",
    "SUM(x) / COUNT(*)",
    "{{ metric }}",
    "{% if x %}a{% endif %}",
    "{# comment #}",
    "a {{ b }} c {{ d }} e",
    "{{ a }}{% b %}{# c #}",
    "{{ unclosed",
    "closed }}",
    "{{",
    "}}",
    "{",
    "{}",
    "{{}}",
    "{%}",
    "{%%}",
    "{#}",
    "{##}",
    "{{}",
    "{{ a }",
    "{{ a } }",
    "{{{{ a }}}}",
    "{{ {{ a }} }}",
    "{{ a %}",
    "{% a }}",
    "{# a %} b #}",
    "{{%x%}",
    "{%{{ a }}",
    "{#{%{{ a }} %} #}",
    "{{ a }}}}",
    "{{\nmulti\nline\n}}",
    "{%\n  if x\n%}\nSUM(y)\n{%\n  endif\n%}",
    "CASE WHEN {{ x }} THEN '}}' ELSE '{{' END",
    "{{ '%}' }}",
    "x{" * 5 + "}}",
    "{{" * 5,
    "{%" * 5 + "%}",
    "{#" * 5 + "#}" * 2,
]


@pytest.mark.parametrize("text", CASES)
@pytest.mark.parametrize("placeholder", [" NULL ", "", "X"])
def test_strip_jinja_blocks_matches_reference(text: str, placeholder: str) -> None:
    assert strip_jinja_blocks(text, placeholder) == REFERENCE_RE.sub(placeholder, text)


@pytest.mark.parametrize("text", CASES)
def test_contains_jinja_block_matches_reference(text: str) -> None:
    assert contains_jinja_block(text) == bool(REFERENCE_RE.search(text))


def test_contains_jinja_block_none() -> None:
    assert contains_jinja_block(None) is False


def test_strip_jinja_blocks_default_placeholder() -> None:
    assert strip_jinja_blocks("a + {{ b }}") == "a +  NULL "


def test_random_strings_match_reference() -> None:
    rng = random.Random(42)  # noqa: S311
    alphabet = "{}%#ab \n"
    for _ in range(5000):
        text = "".join(rng.choices(alphabet, k=rng.randint(0, 40)))
        assert strip_jinja_blocks(text, " NULL ") == REFERENCE_RE.sub(" NULL ", text)
        assert contains_jinja_block(text) == bool(REFERENCE_RE.search(text))


@pytest.mark.parametrize(
    "text",
    [
        "{{" * 100_000,
        "{%" * 100_000,
        "{#" * 100_000,
        "{{{%{#" * 50_000,
        "{{" * 100_000 + "}}",
        "{%" * 100_000 + "}}#}",
    ],
)
def test_long_unbalanced_input_is_fast(text: str) -> None:
    start = time.perf_counter()
    strip_jinja_blocks(text, " NULL ")
    contains_jinja_block(text)
    assert time.perf_counter() - start < 1.0


DELIMITER_PAIRS = [("{{", "}}"), ("{%", "%}"), ("{#", "#}")]


def _reference_delimited(text: str, opener: str, closer: str, placeholder: str) -> str:
    pattern = re.escape(opener) + ".*?" + re.escape(closer)
    return re.sub(pattern, placeholder, text, flags=re.DOTALL)


@pytest.mark.parametrize("text", CASES)
@pytest.mark.parametrize(("opener", "closer"), DELIMITER_PAIRS)
@pytest.mark.parametrize("placeholder", [" ", "", "X"])
def test_strip_delimited_matches_reference(
    text: str, opener: str, closer: str, placeholder: str
) -> None:
    assert strip_delimited(text, opener, closer, placeholder) == _reference_delimited(
        text, opener, closer, placeholder
    )


def test_strip_delimited_random_strings_match_reference() -> None:
    rng = random.Random(7)  # noqa: S311
    alphabet = "{}%#ab \n"
    for _ in range(5000):
        text = "".join(rng.choices(alphabet, k=rng.randint(0, 40)))
        for opener, closer in DELIMITER_PAIRS:
            assert strip_delimited(text, opener, closer, " ") == _reference_delimited(
                text, opener, closer, " "
            )


@pytest.mark.parametrize("text", ["{{" * 100_000, "{{" * 100_000 + "}}"])
def test_strip_delimited_long_input_is_fast(text: str) -> None:
    start = time.perf_counter()
    strip_delimited(text, "{{", "}}", " ")
    assert time.perf_counter() - start < 1.0
