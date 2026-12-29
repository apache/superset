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
"""Unit tests for the ``template_params`` helpers in ``superset.models.helpers``."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from superset.jinja_context import (
    BaseTemplateProcessor,
    RESERVED_TEMPLATE_PARAM_NAMES,
)
from superset.models.helpers import (
    json_to_dict,
    parse_template_params,
    template_params_equivalent,
    template_params_for_access_check,
)
from superset.utils.json import JSONDecodeError


def test_template_params_equivalent_is_type_sensitive() -> None:
    """
    Compared the way execution reads them: JSON scalar types that Jinja
    distinguishes (``1`` vs ``true`` vs ``1.0``) are not equivalent even
    though the parsed dicts are Python-equal, while key order and whitespace
    do not matter.
    """
    assert template_params_equivalent('{"x": 1}', '{"x": true}') is False
    assert template_params_equivalent('{"x": 1}', '{"x": 1.0}') is False
    assert template_params_equivalent('{"x": 0}', '{"x": false}') is False
    # Same values, reserialized / reordered -> equivalent.
    assert template_params_equivalent('{"a": 1, "b": 2}', '{"b": 2, "a": 1}') is True
    assert template_params_equivalent('{ "x":  1 }', '{"x": 1}') is True
    assert template_params_equivalent({"x": 1}, '{"x": 1}') is True
    # Empty / absent are equivalent; unreadable is never equivalent (fail closed).
    assert template_params_equivalent(None, "") is True
    assert template_params_equivalent("{bad", "{bad") is False
    assert template_params_equivalent('{"x": 1}', "{bad") is False


def test_template_params_for_access_check_drops_reserved_names() -> None:
    """
    Names the template processor takes as its own keyword arguments are never
    exposed as Jinja variables at execution, so they are dropped before a
    define/repoint access check renders the SQL -- keeping the authorized
    render aligned with execution. Every other param is kept, including the
    names of the processor's positional-only arguments, which execution
    renders like any other template variable.
    """
    rendered: dict[str, Any] = {
        "user_var": 1,
        "database": "d",
        "query": "q",
        "table": "t",
        "self": "s",
    }
    params: dict[str, Any] = dict.fromkeys(RESERVED_TEMPLATE_PARAM_NAMES, "x")
    params.update(rendered)
    assert template_params_for_access_check(params) == rendered
    # The reserved set is exactly BaseTemplateProcessor's own keyword arguments:
    # the named parameters of its constructor that can be passed by keyword.
    signature = inspect.signature(BaseTemplateProcessor.__init__)
    assert RESERVED_TEMPLATE_PARAM_NAMES == {
        name
        for name, parameter in signature.parameters.items()
        if parameter.kind
        in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        )
    }


@pytest.mark.parametrize(
    "json_str, expected",
    [
        # ", }" / ", ]" inside a string value is data, not a trailing comma.
        ('{"p": "x, }"}', {"p": "x, }"}),
        ('{"p": "x, ]"}', {"p": "x, ]"}),
        ('{"p": "a, } b, ] c"}', {"p": "a, } b, ] c"}),
        # Same in keys and in nested objects / arrays.
        ('{"k, }": "v, ]"}', {"k, }": "v, ]"}),
        (
            '{"outer": {"p": "x, }"}, "items": ["y, ]", {"q": "z, }"}]}',
            {"outer": {"p": "x, }"}, "items": ["y, ]", {"q": "z, }"}]},
        ),
        # Escaped quotes / backslashes do not end the string early.
        (r'{"p": "a \", } b"}', {"p": 'a ", } b'}),
        (r'{"p": "a\\", "q": "x, }"}', {"p": "a\\", "q": "x, }"}),
        (r'{"p": "\"}", "q": "x, ]"}', {"p": '"}', "q": "x, ]"}),
        # Escaped whitespace and unicode escapes inside strings are data too.
        (r'{"p": "x,\n}"}', {"p": "x,\n}"}),
        (r'{"p": "x,\t]"}', {"p": "x,\t]"}),
        (r'{"p": "x, \u0022}"}', {"p": 'x, "}'}),
        (r'{"p": "x, \u005d"}', {"p": "x, ]"}),
        # An empty value reads as no params.
        ("", {}),
    ],
)
def test_json_to_dict_preserves_string_values(
    json_str: str, expected: dict[str, Any]
) -> None:
    assert json_to_dict(json_str) == expected


@pytest.mark.parametrize(
    "json_str",
    [
        '{"a": }',
        '{"a": 1,, }',
        '{"p": "x, }"',
        '{"a": [1, 2}',
        "{'a': 1, }",
    ],
)
def test_json_to_dict_rejects_invalid_json(json_str: str) -> None:
    with pytest.raises(JSONDecodeError):
        json_to_dict(json_str)


TRAILING_COMMA_JSON = [
    '{"a": 1, }',
    '{"a": 1,}',
    '{"a": 1,\n\t}',
    '{"a": [1, 2, ], }',
    '{"a": [1,2,]}',
    '{"a": {"b": [1, {"c": 2, }, ], }, }',
    '{"p": "x, }", }',
    '{"p": ["x, ]", ], }',
    r'{"p": "a \", }", }',
]


@pytest.mark.parametrize("json_str", TRAILING_COMMA_JSON)
def test_json_to_dict_rejects_trailing_commas(json_str: str) -> None:
    """
    Trailing commas are not valid JSON and are no longer stripped before
    parsing, so they raise like any other invalid value.
    """
    with pytest.raises(JSONDecodeError):
        json_to_dict(json_str)


@pytest.mark.parametrize("json_str", TRAILING_COMMA_JSON)
def test_parse_template_params_rejects_trailing_commas(json_str: str) -> None:
    """
    The write paths catch ``ValueError`` from ``parse_template_params`` to
    report invalid template params, which covers ``JSONDecodeError``.
    """
    with pytest.raises(ValueError):  # noqa: PT011
        parse_template_params(json_str)
