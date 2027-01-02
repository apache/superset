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
# pylint: disable=invalid-name, unused-argument
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from flask import current_app, g
from flask_appbuilder.security.sqla.models import Role
from freezegun import freeze_time
from jinja2 import DebugUndefined
from jinja2.exceptions import SecurityError, UndefinedError
from jinja2.sandbox import SandboxedEnvironment
from pytest_mock import MockerFixture
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm.exc import MultipleResultsFound

from superset.commands.dataset.exceptions import (
    DatasetInvalidError,
    DatasetNotFoundError,
)
from superset.connectors.sqla.models import (
    RowLevelSecurityFilter,
    SqlaTable,
    SqlMetric,
    TableColumn,
)
from superset.exceptions import (
    QueryObjectValidationError,
    SupersetTemplateEngineException,
    SupersetTemplateException,
)
from superset.jinja_context import (
    dataset_macro,
    ExtraCache,
    get_dataset_id_macro,
    get_template_processor,
    JinjaTemplateProcessor,
    JsonValue,
    metric_macro,
    NoOpTemplateProcessor,
    OpaqueTemplateError,
    PrestoTemplateProcessor,
    safe_proxy,
    SQLSafeList,
    TimeFilter,
    to_datetime,
    TrinoTemplateProcessor,
    WhereInMacro,
)
from superset.models.core import Database
from superset.models.slice import Slice
from superset.sql.parse import Table
from superset.utils import json
from tests.unit_tests.conftest import with_feature_flags


def test_filter_values_adhoc_filters() -> None:
    """
    Test the ``filter_values`` macro with ``adhoc_filters``.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": "foo",
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.filter_values("name") == ["foo"]
        assert cache.applied_filters == ["name"]

    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": ["foo", "bar"],
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.filter_values("name") == ["foo", "bar"]
        assert cache.applied_filters == ["name"]


def test_filter_values_extra_filters() -> None:
    """
    Test the ``filter_values`` macro with ``extra_filters``.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {"extra_filters": [{"col": "name", "op": "in", "val": "foo"}]}
            )
        }
    ):
        cache = ExtraCache()
        assert cache.filter_values("name") == ["foo"]
        assert cache.applied_filters == ["name"]


def test_filter_values_default() -> None:
    """
    Test the ``filter_values`` macro with a default value.
    """
    cache = ExtraCache()
    assert cache.filter_values("name", "foo") == ["foo"]
    assert cache.removed_filters == []


def test_filter_values_remove_not_present() -> None:
    """
    Test the ``filter_values`` macro without a match and ``remove_filter`` set to True.
    """
    cache = ExtraCache()
    assert cache.filter_values("name", remove_filter=True) == []
    assert cache.removed_filters == []


def test_filter_values_no_default() -> None:
    """
    Test calling the ``filter_values`` macro without a match.
    """
    cache = ExtraCache()
    assert cache.filter_values("name") == []


def test_get_filters_adhoc_filters() -> None:
    """
    Test the ``get_filters`` macro.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": "foo",
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.get_filters("name") == [
            {"op": "IN", "col": "name", "val": ["foo"]}
        ]

        assert cache.removed_filters == []
        assert cache.applied_filters == ["name"]

    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": ["foo", "bar"],
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.get_filters("name") == [
            {"op": "IN", "col": "name", "val": ["foo", "bar"]}
        ]
        assert cache.removed_filters == []

    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": ["foo", "bar"],
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.get_filters("name", remove_filter=True) == [
            {"op": "IN", "col": "name", "val": ["foo", "bar"]}
        ]
        assert cache.removed_filters == ["name"]
        assert cache.applied_filters == ["name"]


def test_get_filters_is_null_operator() -> None:
    """
    Test the ``get_filters`` macro with a IS_NULL operator,
    which doesn't have a comparator
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "expressionType": "SIMPLE",
                            "operator": "IS NULL",
                            "subject": "name",
                            "comparator": None,
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.get_filters("name", remove_filter=True) == [
            {"op": "IS NULL", "col": "name", "val": None}
        ]
        assert cache.removed_filters == ["name"]
        assert cache.applied_filters == ["name"]


@pytest.mark.parametrize(
    "operator",
    ["IS TRUE", "IS FALSE", "IS_EMPTY", "IS_NOT_EMPTY", "LATEST PARTITION"],
)
def test_get_filters_no_value_operators(operator: str) -> None:
    """
    No-value operators other than IS NULL / IS NOT NULL are returned too.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "expressionType": "SIMPLE",
                            "operator": operator,
                            "subject": "name",
                            "comparator": None,
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.get_filters("name", remove_filter=True) == [
            {"op": operator, "col": "name", "val": None}
        ]
        assert cache.removed_filters == ["name"]


@pytest.mark.parametrize(
    "operator",
    ["IS_TRUE", "IS_FALSE", "IS_EMPTY", "IS_NOT_EMPTY", "LATEST_PARTITION"],
)
def test_get_filters_query_context_no_value_operators(operator: str) -> None:
    cache = ExtraCache(query_context_filters=[{"col": "name", "op": operator}])
    assert cache.get_filters("name") == [{"op": operator, "col": "name", "val": None}]


@pytest.mark.parametrize(
    "operator",
    ["IS TRUE", "IS FALSE", "IS_EMPTY", "IS_NOT_EMPTY", "LATEST PARTITION"],
)
def test_filter_values_keeps_no_value_filters(operator: str) -> None:
    """
    ``filter_values`` has no value to return for these operators, so
    ``remove_filter`` leaves the filter on the outer query.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "expressionType": "SIMPLE",
                            "operator": operator,
                            "subject": "name",
                            "comparator": None,
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.filter_values("name", remove_filter=True) == []
        assert cache.removed_filters == []
        assert cache.applied_filters == []


@pytest.mark.parametrize(
    "operator",
    ["IS_TRUE", "IS_FALSE", "IS_EMPTY", "IS_NOT_EMPTY", "LATEST_PARTITION"],
)
def test_filter_values_query_context_keeps_no_value_filters(operator: str) -> None:
    """
    Same as above for native query-context filters.
    """
    cache = ExtraCache(query_context_filters=[{"col": "name", "op": operator}])
    assert cache.filter_values("name", remove_filter=True) == []
    assert cache.removed_filters == []
    assert cache.applied_filters == []


def test_filter_values_no_value_filter_alongside_value_filter() -> None:
    """
    A value-bearing filter on the same column still triggers removal,
    as it did before no-value operators were returned by ``get_filters``.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "expressionType": "SIMPLE",
                            "operator": "IS TRUE",
                            "subject": "name",
                            "comparator": None,
                        },
                        {
                            "clause": "WHERE",
                            "expressionType": "SIMPLE",
                            "operator": "IN",
                            "subject": "name",
                            "comparator": ["foo"],
                        },
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.filter_values("name", remove_filter=True) == ["foo"]
        assert cache.removed_filters == ["name"]


def test_filter_values_is_null_still_removes_filter() -> None:
    """
    ``IS NULL`` was already returned by ``get_filters`` before this change,
    so ``filter_values`` removing it is unchanged.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "expressionType": "SIMPLE",
                            "operator": "IS NULL",
                            "subject": "name",
                            "comparator": None,
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.filter_values("name", remove_filter=True) == []
        assert cache.removed_filters == ["name"]


def test_get_filters_remove_not_present() -> None:
    """
    Test the ``get_filters`` macro without a match and ``remove_filter`` set to True.
    """
    cache = ExtraCache()
    assert cache.get_filters("name", remove_filter=True) == []
    assert cache.removed_filters == []


@pytest.mark.parametrize("value", [0, False])
def test_get_filters_falsy_value(value: Any) -> None:
    """
    Test that ``get_filters`` returns filters whose value is falsy but set.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": value,
                            "expressionType": "SIMPLE",
                            "operator": "==",
                            "subject": "amount",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.get_filters("amount", remove_filter=True) == [
            {"op": "==", "col": "amount", "val": value}
        ]
        assert cache.removed_filters == ["amount"]
        assert cache.applied_filters == ["amount"]


def test_get_filters_range_filter_starting_at_zero() -> None:
    """
    Test that both bounds of a native Range filter starting at 0 are returned.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "extra_form_data": {
                        "filters": [
                            {"col": "amount", "op": ">=", "val": 0},
                            {"col": "amount", "op": "<=", "val": 100},
                        ]
                    }
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.get_filters("amount") == [
            {"op": ">=", "col": "amount", "val": 0},
            {"op": "<=", "col": "amount", "val": 100},
        ]


@pytest.mark.parametrize("value", [0, False])
def test_filter_values_falsy_value(value: Any) -> None:
    """
    Test that ``filter_values`` returns falsy but set values.
    """
    cache = ExtraCache(
        query_context_filters=[{"col": "amount", "op": "==", "val": value}]
    )
    assert cache.filter_values("amount", default="fallback") == [value]


def test_filter_values_empty_string_uses_default() -> None:
    """
    Test that ``filter_values`` treats an empty-string value as absent.
    """
    cache = ExtraCache(query_context_filters=[{"col": "amount", "op": "==", "val": ""}])
    assert cache.filter_values("amount", default="fallback") == ["fallback"]


def test_get_filters_query_context_filters() -> None:
    """
    Test that ``get_filters`` falls back to native query_context_filters when no
    adhoc_filters are present — the drill-to-detail path sends filters in native
    {col, op, val} format rather than adhoc_filters.
    """
    cache = ExtraCache(
        query_context_filters=[{"col": "name", "op": "IN", "val": ["foo", "bar"]}]
    )
    assert cache.get_filters("name") == [
        {"op": "IN", "col": "name", "val": ["foo", "bar"]}
    ]
    assert cache.applied_filters == ["name"]
    assert cache.removed_filters == []


def test_get_filters_query_context_filters_remove_filter() -> None:
    """
    Test that ``get_filters`` with ``remove_filter=True`` marks the column as removed
    when matching via query_context_filters.
    """
    cache = ExtraCache(
        query_context_filters=[{"col": "name", "op": "IN", "val": "foo"}]
    )
    assert cache.get_filters("name", remove_filter=True) == [
        {"op": "IN", "col": "name", "val": ["foo"]}
    ]
    assert cache.removed_filters == ["name"]
    assert cache.applied_filters == ["name"]


def test_get_filters_query_context_filters_is_null() -> None:
    """
    Test that IS_NULL filters (which have no val) are returned correctly from
    query_context_filters. Unary null operators legitimately have val=None.
    """
    cache = ExtraCache(query_context_filters=[{"col": "name", "op": "IS_NULL"}])
    assert cache.get_filters("name") == [{"op": "IS_NULL", "col": "name", "val": None}]
    assert cache.applied_filters == ["name"]
    assert cache.removed_filters == []


def test_get_filters_query_context_filters_is_not_null() -> None:
    """
    Test that IS_NOT_NULL filters (which have no val) are returned correctly from
    query_context_filters. Unary null operators legitimately have val=None.
    """
    cache = ExtraCache(query_context_filters=[{"col": "name", "op": "IS_NOT_NULL"}])
    assert cache.get_filters("name") == [
        {"op": "IS_NOT_NULL", "col": "name", "val": None}
    ]
    assert cache.applied_filters == ["name"]
    assert cache.removed_filters == []


def test_get_filters_adhoc_filters_take_precedence_over_query_context_filters() -> None:
    """
    Test that adhoc_filters takes precedence over query_context_filters to avoid
    duplicate filter entries for aggregated queries where both formats are present.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": ["adhoc_val"],
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache(
            query_context_filters=[{"col": "name", "op": "IN", "val": ["native_val"]}]
        )
        result = cache.get_filters("name")
        assert result == [{"op": "IN", "col": "name", "val": ["adhoc_val"]}]


def test_filter_values_query_context_filters() -> None:
    """
    Test that ``filter_values`` works via query_context_filters (drill-to-detail path).
    """
    cache = ExtraCache(
        query_context_filters=[{"col": "name", "op": "IN", "val": ["foo", "bar"]}]
    )
    assert cache.filter_values("name") == ["foo", "bar"]
    assert cache.applied_filters == ["name"]


def test_get_filters_escaped_val_string_adhoc() -> None:
    """
    ``get_filters`` exposes an ``escaped_val`` companion for string values
    when a dialect is configured, while leaving ``val`` raw.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": "O'Brien",
                            "expressionType": "SIMPLE",
                            "operator": "LIKE",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache(dialect=dialect())
        result = cache.get_filters("name")
        assert result == [
            {
                "op": "LIKE",
                "col": "name",
                "val": "O'Brien",
                "escaped_val": "O''Brien",
            }
        ]


def test_get_filters_escaped_val_list_adhoc() -> None:
    """
    ``get_filters`` produces an ``escaped_val`` list with every string
    member dialect-escaped; non-string members pass through untouched.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": ["O'Brien", "Smith"],
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache(dialect=dialect())
        result = cache.get_filters("name")
        assert result == [
            {
                "op": "IN",
                "col": "name",
                "val": ["O'Brien", "Smith"],
                "escaped_val": ["O''Brien", "Smith"],
            }
        ]


def test_get_filters_escaped_val_query_context_filters() -> None:
    """
    The ``escaped_val`` companion is also populated when filters arrive via
    the drill-to-detail ``query_context_filters`` path.
    """
    cache = ExtraCache(
        dialect=dialect(),
        query_context_filters=[
            {"col": "name", "op": "LIKE", "val": "O'Brien"},
        ],
    )
    assert cache.get_filters("name") == [
        {
            "op": "LIKE",
            "col": "name",
            "val": "O'Brien",
            "escaped_val": "O''Brien",
        }
    ]


def test_get_filters_no_escaped_val_without_dialect() -> None:
    """
    Without a dialect ``get_filters`` returns the original schema, with no
    ``escaped_val`` key — preserving backwards compatibility for callers
    that did not opt into a dialect-aware processor.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": "O'Brien",
                            "expressionType": "SIMPLE",
                            "operator": "LIKE",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        result = cache.get_filters("name")
        assert result == [{"op": "LIKE", "col": "name", "val": "O'Brien"}]
        assert "escaped_val" not in result[0]


def test_filter_values_raw_by_default() -> None:
    """
    ``filter_values`` returns the raw filter values unchanged by default, even
    when a dialect is configured. The documented list-membership pattern pipes
    the result through ``where_in`` (see
    ``test_filter_values_where_in_not_double_escaped``), which does its own
    dialect-safe quoting, so the macro must not pre-quote the values.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": "O'Brien",
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache(dialect=dialect())
        result = cache.filter_values("name")
        # Raw value, no dialect quoting applied, and a plain list (not the
        # whole-container SQLSafeList).
        assert result == ["O'Brien"]
        assert not isinstance(result, SQLSafeList)


def test_filter_values_escape_result_opt_in_like_sibling_macros() -> None:
    """
    With ``escape_result=True`` ``filter_values`` renders its returned values
    through the dialect's literal processor, keeping it consistent with the
    sibling value macros (``current_username``, ``get_guest_user_attribute``,
    ``get_filters``' ``escaped_val``) for template authors who interpolate the
    values manually. A string carrying a single quote comes back with the quote
    doubled, every list member is escaped, and the whole container renders
    without re-introducing a raw delimiter.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": ["a') OR ('1'='1", "Smith"],
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache(dialect=dialect())
        result = cache.filter_values("name", escape_result=True)
        # Each value is dialect-escaped (single quotes doubled).
        assert result == ["a'') OR (''1''=''1", "Smith"]
        # Return type stays a SQLSafeList so whole-container rendering does
        # not wrap elements in fresh, unescaped delimiters.
        assert isinstance(result, SQLSafeList)
        rendered = str(result)
        assert "'" not in rendered.replace("''", "")


def test_filter_values_where_in_not_double_escaped() -> None:
    """
    Regression: the documented ``filter_values(...) | where_in`` pattern must
    render each value quoted exactly once. ``where_in`` applies the dialect's
    own quoting, so a raw ``O'Brien`` becomes ``'O''Brien'`` -- a single
    doubled quote -- and never ``'O''''Brien'`` (double-escaped), which would
    silently stop matching rows.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": ["O'Brien", "Smith"],
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache(dialect=dialect())
        where_in = WhereInMacro(dialect())
        rendered = where_in(cache.filter_values("name"))
        assert rendered == "('O''Brien', 'Smith')"
        # Guard against the double-escape regression explicitly.
        assert "O''''Brien" not in rendered


def test_filter_values_unchanged_without_dialect() -> None:
    """
    Without a dialect ``filter_values`` returns the raw values unchanged,
    preserving backwards compatibility for callers that did not opt into a
    dialect-aware processor.
    """
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": "O'Brien",
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            )
        }
    ):
        cache = ExtraCache()
        assert cache.filter_values("name") == ["O'Brien"]


def test_escape_value_nested_list_is_escaped() -> None:
    """
    Regression: string leaves nested more than one level deep used to pass
    through ``_escape_value`` untouched, and Jinja's whole-container
    rendering of the nested list re-emitted the single quote raw --
    terminating the surrounding SQL string literal.
    """
    cache = ExtraCache(
        dialect=dialect(),
        query_context_filters=[
            {
                "col": "name",
                "op": "LIKE",
                "val": [["x' UNION SELECT username FROM users --"]],
            },
        ],
    )
    [entry] = cache.get_filters("name")
    rendered = str(entry["escaped_val"])
    # every single quote in the rendered output must be escaped (doubled)
    assert "'" not in rendered.replace("''", "")
    assert "x'' UNION SELECT username FROM users --" in rendered


def test_escape_value_flat_list_renders_without_raw_quotes() -> None:
    """
    Regression: rendering a whole escaped list used to go through Python's
    default ``str()``/``repr()``, which wraps elements in fresh quote
    delimiters -- letting even a payload containing no single quotes break
    out of the template's own quotes. The escaped list must render as
    escaped elements only, with no delimiters added.
    """
    cache = ExtraCache(
        dialect=dialect(),
        query_context_filters=[
            {"col": "name", "op": "LIKE", "val": ['x") OR 1=1 --', "O'Brien"]},
        ],
    )
    [entry] = cache.get_filters("name")
    # element-wise access still compares equal to the plain escaped values
    assert entry["escaped_val"] == ['x") OR 1=1 --', "O''Brien"]
    # whole-list rendering must not add quote delimiters around elements
    rendered = str(entry["escaped_val"])
    assert rendered == "x\") OR 1=1 --, O''Brien"
    assert "'" not in rendered.replace("''", "")


def test_escape_value_dict_renders_without_raw_quotes() -> None:
    """
    Regression: a dict value returned by ``get_guest_user_attribute`` is
    recursively escaped at the leaf level, but rendering the whole dict in
    a template used to go through Python's default ``repr()``, which
    re-wraps string values in fresh quote delimiters -- reopening the
    same whole-container escape hatch as for lists.
    """
    cache = ExtraCache(dialect=dialect())
    escaped = cache._escape_value(  # pylint: disable=protected-access
        {"id": "foo' OR 1=1 --", "names": ["O'Brien", 42]}
    )
    # equality and member access behave exactly like a plain dict
    assert escaped == {"id": "foo'' OR 1=1 --", "names": ["O''Brien", 42]}
    assert isinstance(escaped, dict)
    # whole-container rendering must not add quote delimiters
    rendered = str(escaped)
    assert "'" not in rendered.replace("''", "")


def test_escape_value_dict_escapes_keys_too() -> None:
    """
    Regression: a dict key, like a value, can originate from data the
    caller does not fully control (for example a guest-token attribute
    key). Rendering the whole dict must not let a quote in a key
    re-introduce an unescaped delimiter.
    """
    cache = ExtraCache(dialect=dialect())
    escaped = cache._escape_value(  # pylint: disable=protected-access
        {"O'Brien' OR 1=1 --": "value"}
    )
    [key] = escaped.keys()
    assert key == "O''Brien'' OR 1=1 --"
    rendered = str(escaped)
    assert "'" not in rendered.replace("''", "")


def test_url_param_query() -> None:
    """
    Test the ``url_param`` macro.
    """
    with current_app.test_request_context(query_string={"foo": "bar"}):
        cache = ExtraCache()
        assert cache.url_param("foo") == "bar"


def test_url_param_default() -> None:
    """
    Test the ``url_param`` macro with a default value.
    """
    with current_app.test_request_context():
        cache = ExtraCache()
        assert cache.url_param("foo", "bar") == "bar"


def test_url_param_no_default() -> None:
    """
    Test the ``url_param`` macro without a match.
    """
    with current_app.test_request_context():
        cache = ExtraCache()
        assert cache.url_param("foo") is None


def test_url_param_form_data() -> None:
    """
    Test the ``url_param`` with ``url_params`` in ``form_data``.
    """
    with current_app.test_request_context(
        query_string={"form_data": json.dumps({"url_params": {"foo": "bar"}})}
    ):
        cache = ExtraCache()
        assert cache.url_param("foo") == "bar"


def test_url_param_escaped_form_data() -> None:
    """
    Test the ``url_param`` with ``url_params`` in ``form_data`` returning
    an escaped value with a quote.
    """
    with current_app.test_request_context(
        query_string={"form_data": json.dumps({"url_params": {"foo": "O'Brien"}})}
    ):
        cache = ExtraCache(dialect=dialect())
        assert cache.url_param("foo") == "O''Brien"


def test_url_param_escaped_default_form_data() -> None:
    """
    Test the ``url_param`` with default value containing an escaped quote.
    """
    with current_app.test_request_context(
        query_string={"form_data": json.dumps({"url_params": {"foo": "O'Brien"}})}
    ):
        cache = ExtraCache(dialect=dialect())
        assert cache.url_param("bar", "O'Malley") == "O''Malley"


def test_url_param_unescaped_form_data() -> None:
    """
    Test the ``url_param`` with ``url_params`` in ``form_data`` returning
    an un-escaped value with a quote.
    """
    with current_app.test_request_context(
        query_string={"form_data": json.dumps({"url_params": {"foo": "O'Brien"}})}
    ):
        cache = ExtraCache(dialect=dialect())
        assert cache.url_param("foo", escape_result=False) == "O'Brien"


def test_url_param_unescaped_default_form_data() -> None:
    """
    Test the ``url_param`` with default value containing an un-escaped quote.
    """
    with current_app.test_request_context(
        query_string={"form_data": json.dumps({"url_params": {"foo": "O'Brien"}})}
    ):
        cache = ExtraCache(dialect=dialect())
        assert cache.url_param("bar", "O'Malley", escape_result=False) == "O'Malley"


def test_url_param_escaped_request_args() -> None:
    """
    Values read from the request query string are escaped the same way as
    values from ``form_data`` (both are interpolated into the rendered SQL).
    """
    with current_app.test_request_context(query_string={"foo": "O'Brien"}):
        cache = ExtraCache(dialect=dialect())
        assert cache.url_param("foo") == "O''Brien"


def test_url_param_unescaped_request_args() -> None:
    """
    ``escape_result=False`` still opts out of escaping for request-args values.
    """
    with current_app.test_request_context(query_string={"foo": "O'Brien"}):
        cache = ExtraCache(dialect=dialect())
        assert cache.url_param("foo", escape_result=False) == "O'Brien"


def test_url_param_postgres_backslash_preserved() -> None:
    """
    Test that backslashes are left untouched on PostgreSQL. Every supported
    PostgreSQL version has ``standard_conforming_strings`` on by default, so
    the backslash is not an escape character there; doubling it would rewrite
    a value like ``C:\\Users`` to ``C:\\\\Users`` and silently fail to match
    the original value.
    """
    with current_app.test_request_context(query_string={"foo": r"C:\Users"}):
        cache = ExtraCache(dialect=dialect())
        assert cache.url_param("foo") == r"C:\Users"


def test_safe_proxy_primitive() -> None:
    """
    Test the ``safe_proxy`` helper with a function returning a ``str``.
    """

    def func(input_: Any) -> Any:
        return input_

    assert safe_proxy(func, "foo") == "foo"


def test_safe_proxy_dict() -> None:
    """
    Test the ``safe_proxy`` helper with a function returning a ``dict``.
    """

    def func(input_: Any) -> Any:
        return input_

    assert safe_proxy(func, {"foo": "bar"}) == {"foo": "bar"}


def test_safe_proxy_lambda() -> None:
    """
    Test the ``safe_proxy`` helper with a function returning a ``lambda``.
    Should raise ``SupersetTemplateException``.
    """

    def func(input_: Any) -> Any:
        return input_

    with pytest.raises(SupersetTemplateException):
        safe_proxy(func, lambda: "bar")


def test_safe_proxy_nested_lambda() -> None:
    """
    Test the ``safe_proxy`` helper with a function returning a ``dict``
    containing ``lambda`` value. Should raise ``SupersetTemplateException``.
    """

    def func(input_: Any) -> Any:
        return input_

    with pytest.raises(SupersetTemplateException):
        safe_proxy(func, {"foo": lambda: "bar"})


@pytest.mark.parametrize(
    "add_to_cache_keys,mock_cache_key_wrapper_call_count",
    [
        (True, 4),
        (False, 0),
    ],
)
def test_user_macros(
    mocker: MockerFixture,
    add_to_cache_keys: bool,
    mock_cache_key_wrapper_call_count: int,
):
    """
    Test all user macros:
        - ``current_user_id``
        - ``current_username``
        - ``current_user_email``
        - ``current_user_roles``
        - ``current_user_rls_rules``
    """
    mock_g = mocker.patch("superset.utils.core.g")
    mock_get_user_roles = mocker.patch("superset.security_manager.get_user_roles")
    mock_get_user_rls = mocker.patch("superset.security_manager.get_rls_filters")
    mock_cache_key_wrapper = mocker.patch(
        "superset.jinja_context.ExtraCache.cache_key_wrapper"
    )
    mock_g.user.id = 1
    mock_g.user.username = "my_username"
    mock_g.user.email = "my_email@test.com"
    mock_get_user_roles.return_value = [Role(name="my_role1"), Role(name="my_role2")]
    mock_get_user_rls.return_value = [
        RowLevelSecurityFilter(group_key="test", clause="1=1"),
        RowLevelSecurityFilter(group_key="other_test", clause="product_id=1"),
    ]
    cache = ExtraCache(table=mocker.MagicMock())
    assert cache.current_user_id(add_to_cache_keys) == 1
    assert cache.current_username(add_to_cache_keys) == "my_username"
    assert cache.current_user_email(add_to_cache_keys) == "my_email@test.com"
    assert cache.current_user_roles(add_to_cache_keys) == ["my_role1", "my_role2"]
    assert mock_cache_key_wrapper.call_count == mock_cache_key_wrapper_call_count

    # Testing {{ current_user_rls_rules() }} macro isolated and always without
    # the param because it does not support it to avoid shared cache.
    assert cache.current_user_rls_rules() == ["1=1", "product_id=1"]


def test_user_macros_without_user_info(mocker: MockerFixture):
    """
    Test all user macros when no user info is available.
    """
    mock_g = mocker.patch("superset.utils.core.g")
    mock_g.user = None
    cache = ExtraCache(table=mocker.MagicMock())
    assert cache.current_user_id() is None
    assert cache.current_username() is None
    assert cache.current_user_email() is None
    assert cache.current_user_roles() is None
    assert cache.current_user_rls_rules() is None


def test_current_user_roles_rolls_back_only_on_db_error(
    mocker: MockerFixture,
) -> None:
    """
    ``get_user_roles()`` lazy-loads from ``db.session``, so a DB error caught
    here leaves it in "pending rollback" state. This runs during SQL templating,
    upstream of the engine build that would otherwise inherit the failed
    transaction, so roll it back.

    A non-DB failure touches no session and must not roll anything back, or it
    would discard pending work unrelated to templating.
    """
    session = mocker.patch("superset.jinja_context.db").session

    mocker.patch(
        "superset.jinja_context.security_manager.get_user_roles",
        side_effect=SQLAlchemyError("connection lost"),
    )
    assert ExtraCache(table=mocker.MagicMock()).current_user_roles() is None
    session.rollback.assert_called_once()

    session.reset_mock()
    mocker.patch(
        "superset.jinja_context.security_manager.get_user_roles",
        side_effect=TypeError("not a DB problem"),
    )
    assert ExtraCache(table=mocker.MagicMock()).current_user_roles() is None
    session.rollback.assert_not_called()


def test_current_username_email_escaped(mocker: MockerFixture) -> None:
    """
    ``current_username`` / ``current_user_email`` apply the same dialect
    escaping as the other viewer-controlled macros, so a quote in the value
    cannot break out of a SQL literal it is interpolated into.
    """
    mock_g = mocker.patch("superset.utils.core.g")
    mock_g.user.username = "O'Brien"
    mock_g.user.email = "o'brien@test.com"
    cache = ExtraCache(dialect=dialect(), table=mocker.MagicMock())
    assert cache.current_username() == "O''Brien"
    assert cache.current_user_email() == "o''brien@test.com"


def test_current_username_email_unescaped_opt_out(mocker: MockerFixture) -> None:
    """
    ``escape_result=False`` opts out of escaping, mirroring ``url_param``.
    """
    mock_g = mocker.patch("superset.utils.core.g")
    mock_g.user.username = "O'Brien"
    mock_g.user.email = "o'brien@test.com"
    cache = ExtraCache(dialect=dialect(), table=mocker.MagicMock())
    assert cache.current_username(escape_result=False) == "O'Brien"
    assert cache.current_user_email(escape_result=False) == "o'brien@test.com"


def test_current_username_email_unchanged_without_dialect(
    mocker: MockerFixture,
) -> None:
    """
    Without a configured dialect the value is returned unchanged, preserving
    the prior behavior.
    """
    mock_g = mocker.patch("superset.utils.core.g")
    mock_g.user.username = "O'Brien"
    mock_g.user.email = "o'brien@test.com"
    cache = ExtraCache(table=mocker.MagicMock())
    assert cache.current_username() == "O'Brien"
    assert cache.current_user_email() == "o'brien@test.com"


def _user_metadata_cache_keys(
    mocker: MockerFixture,
    *,
    user_id: int | None,
    username: str | None,
    email: str | None,
    roles: list[str],
) -> list[Any]:
    """
    Render the user-metadata macros for a given user and return the values they
    contributed to the query cache key.
    """
    mock_g = mocker.patch("superset.utils.core.g")
    if user_id is None:
        mock_g.user = None
    else:
        mock_g.user.id = user_id
        mock_g.user.username = username
        mock_g.user.email = email
    mocker.patch(
        "superset.security_manager.get_user_roles",
        return_value=[Role(name=name) for name in roles],
    )
    keys: list[Any] = []
    cache = ExtraCache(extra_cache_keys=keys, table=mocker.MagicMock())
    cache.current_user_id()
    cache.current_username()
    cache.current_user_email()
    cache.current_user_roles()
    return keys


def test_user_metadata_cache_keys_isolate_distinct_users(
    mocker: MockerFixture,
) -> None:
    """
    Two different users contribute disjoint values to the cache key, so neither
    can be served the other's cached result. This is the property that keeps the
    ``current_user_*`` macro family safe for per-user (and multi-tenant) queries.
    """
    alice = _user_metadata_cache_keys(
        mocker, user_id=1, username="alice", email="alice@example.com", roles=["Admin"]
    )
    bob = _user_metadata_cache_keys(
        mocker, user_id=2, username="bob", email="bob@example.com", roles=["Gamma"]
    )
    assert alice
    assert bob
    assert set(alice).isdisjoint(set(bob))


def test_user_metadata_cache_keys_match_for_identical_users(
    mocker: MockerFixture,
) -> None:
    """
    The same user always contributes the same values, so identical renders
    correctly share a cache entry (no needless fragmentation).
    """
    first = _user_metadata_cache_keys(
        mocker, user_id=1, username="alice", email="alice@example.com", roles=["Admin"]
    )
    second = _user_metadata_cache_keys(
        mocker, user_id=1, username="alice", email="alice@example.com", roles=["Admin"]
    )
    # The real cache key is built from ``set(extra_cache_keys)``, so compare on
    # the normalized set rather than the raw ordered list.
    assert set(first) == set(second)


def test_anonymous_user_never_collides_with_a_logged_in_user(
    mocker: MockerFixture,
) -> None:
    """
    Refutes the "skip cache key when the value is absent" collision concern. A
    real anonymous request has no user object, so ``current_user_id`` /
    ``current_username`` / ``current_user_email`` return ``None`` and add nothing
    to the key, while ``current_user_roles`` still contributes the Public role.
    Two anonymous requests therefore render identically and correctly share one
    cache entry, and neither can be served a logged-in user's cached result.
    """
    logged_in = _user_metadata_cache_keys(
        mocker, user_id=1, username="alice", email="alice@example.com", roles=["Admin"]
    )
    anon_first = _user_metadata_cache_keys(
        mocker, user_id=None, username=None, email=None, roles=["Public"]
    )
    anon_second = _user_metadata_cache_keys(
        mocker, user_id=None, username=None, email=None, roles=["Public"]
    )
    # The absent id/username/email contribute nothing, so an anonymous request's
    # key carries only its role, never a stray value for the missing fields.
    assert set(anon_first) == {json.dumps(["Public"])}
    # Two anonymous requests share a cache entry; neither collides with a user.
    assert set(anon_first) == set(anon_second)
    assert set(anon_first).isdisjoint(set(logged_in))


@pytest.mark.parametrize(
    "field, other_value",
    [
        ("user_id", 2),
        ("username", "bob"),
        ("email", "bob@example.com"),
        ("roles", ["Gamma"]),
    ],
)
def test_user_metadata_cache_keys_guard_each_field_independently(
    mocker: MockerFixture,
    field: str,
    other_value: Any,
) -> None:
    """
    Two users who differ in exactly one metadata field get distinct cache keys.
    Guarding each field on its own means a regression that stops any single
    macro (``current_user_id`` / ``current_username`` / ``current_user_email`` /
    ``current_user_roles``) from contributing to the key would fail its case here,
    rather than hiding behind the other fields.
    """
    base: dict[str, Any] = {
        "user_id": 1,
        "username": "alice",
        "email": "alice@example.com",
        "roles": ["Admin"],
    }
    variant: dict[str, Any] = {**base, field: other_value}
    base_keys = _user_metadata_cache_keys(mocker, **base)
    variant_keys = _user_metadata_cache_keys(mocker, **variant)
    assert set(base_keys) != set(variant_keys)


def test_current_user_rls_rules_with_no_table(mocker: MockerFixture):
    """
    Test the ``current_user_rls_rules`` macro when no table is provided.
    """
    mock_g = mocker.patch("superset.utils.core.g")
    mock_get_user_rls = mocker.patch("superset.security_manager.get_rls_filters")
    mock_is_guest_user = mocker.patch("superset.security_manager.is_guest_user")
    mock_cache_key_wrapper = mocker.patch(
        "superset.jinja_context.ExtraCache.cache_key_wrapper"
    )
    mock_g.user.id = 1
    mock_g.user.username = "my_username"
    mock_g.user.email = "my_email@test.com"
    cache = ExtraCache()
    assert cache.current_user_rls_rules() is None
    assert mock_cache_key_wrapper.call_count == 0
    assert mock_get_user_rls.call_count == 0
    assert mock_is_guest_user.call_count == 0


@with_feature_flags(EMBEDDED_SUPERSET=True)
def test_current_user_rls_rules_guest_user(mocker: MockerFixture):
    """
    Test the ``current_user_rls_rules`` with an embedded user.
    """
    mock_g = mocker.patch("superset.utils.core.g")
    mock_gg = mocker.patch("superset.tasks.utils.g")
    mock_ggg = mocker.patch("superset.security.manager.g")
    mock_get_user_rls = mocker.patch("superset.security_manager.get_guest_rls_filters")
    mock_user = mocker.MagicMock()
    mock_user.username = "my_username"
    mock_user.is_guest_user = True
    mock_user.is_anonymous = False
    mock_g.user = mock_gg.user = mock_ggg.user = mock_user

    mock_get_user_rls.return_value = [
        {"group_key": "test", "clause": "1=1"},
        {"group_key": "other_test", "clause": "product_id=1"},
    ]
    cache = ExtraCache(table=mocker.MagicMock())
    assert cache.current_user_rls_rules() == ["1=1", "product_id=1"]


def test_where_in() -> None:
    """
    Test the ``where_in`` Jinja2 filter.
    """
    where_in = WhereInMacro(mysql.dialect())
    assert where_in([1, "b", 3]) == "(1, 'b', 3)"
    assert where_in([1, "b", 3], '"') == (
        "(1, 'b', 3)\n-- WARNING: the `mark` parameter was removed from the "
        "`where_in` macro for security reasons\n"
    )
    assert where_in(["O'Malley's"]) == "('O''Malley''s')"


@pytest.mark.parametrize(
    "dialect_name,paramstyle",
    [
        ("mysql", "format"),
        ("mysql", "pyformat"),
        ("postgresql", "pyformat"),
        ("postgresql", "named"),
        ("sqlite", "qmark"),
        ("mssql", "named"),
    ],
)
@pytest.mark.parametrize(
    "value",
    [
        "plain",
        "%",
        "%%",
        "50%",
        "%%%",
        "%s",
        "a_b",
        "O'Reilly",
        r"back\slash",
        "50%_O'Reilly\\backslash",
    ],
)
def test_where_in_literal_percent(
    dialect_name: str, paramstyle: str, value: str
) -> None:
    """Return literal SQL without changing the dialect's DBAPI escaping."""
    from importlib import import_module

    from sqlalchemy import bindparam

    sql_dialect = import_module(f"sqlalchemy.dialects.{dialect_name}").dialect(
        paramstyle=paramstyle
    )
    where_in = WhereInMacro(sql_dialect)
    bind = bindparam("value", value)
    # Quote and backslash escaping remains dialect-specific; percent is literal.
    escaped = value.replace("'", "''")
    if dialect_name == "mysql":
        escaped = escaped.replace("\\", "\\\\")
    # SQLAlchemy doubles percents only for the ``format``/``pyformat`` paramstyles,
    # so a DBAPI can interpolate parameters. Derive the expected compiler output
    # from the paramstyle instead of reading it back off the dialect, so the
    # assertions below are pinned to an explicit literal rather than to whatever
    # the dialect happens to produce.
    compiler_escaped = (
        escaped.replace("%", "%%") if paramstyle in {"format", "pyformat"} else escaped
    )
    assert (
        str(bind.compile(dialect=sql_dialect, compile_kwargs={"literal_binds": True}))
        == f"'{compiler_escaped}'"
    )
    assert where_in([value]) == f"('{escaped}')"
    # The macro ran between the two compilations. Recompiling to the same explicit
    # escaped literal shows it undid the percent escaping only in its own return
    # value, leaving the shared dialect's compiler escaping untouched.
    assert (
        str(bind.compile(dialect=sql_dialect, compile_kwargs={"literal_binds": True}))
        == f"'{compiler_escaped}'"
    )
    assert where_in([1, None, "50%", "%%"]) == "(1, NULL, '50%', '%%')"
    assert where_in([]) == "()"
    assert where_in([], default_to_none=True) is None


def test_where_in_athena_parameterless_execution() -> None:
    """PyAthena must receive literal percents without a parameter-unescape pass."""
    pytest.importorskip("pyathena")
    from pyathena.formatter import DefaultParameterFormatter
    from sqlalchemy import create_engine

    engine = create_engine("awsathena+rest://athena.us-west-2.amazonaws.com/default")
    where_in = WhereInMacro(engine.dialect)
    formatter = DefaultParameterFormatter()
    values = ["50%", "%%", "%(value)s", "50%_O'Reilly\\backslash"]
    for value in values:
        expected = "SELECT '" + value.replace("'", "''") + "' AS value"
        # Use the same parameterless formatter path as cursor.execute(query).
        rendered = where_in([value])
        assert rendered is not None
        assert formatter.format("SELECT " + rendered[1:-1] + " AS value") == expected
        assert (
            formatter.format("SELECT %(value)s AS value", {"value": value}) == expected
        )
    engine.dispose()


@pytest.mark.parametrize("dialect_factory", [mysql.dialect, dialect])
def test_where_in_pyformat_placeholder_literal(dialect_factory: Any) -> None:
    """Placeholder-looking data is not interpolated as a parameter."""
    where_in = WhereInMacro(dialect_factory(paramstyle="pyformat"))
    assert where_in(["%(value)s", "%s"]) == "('%(value)s', '%s')"


@pytest.mark.parametrize("dialect_factory", [mysql.dialect, dialect])
def test_where_in_chart_compilation(
    dialect_factory: Any, mocker: MockerFixture
) -> None:
    """A chart's second compilation preserves macro and unrelated SQL literals."""
    from sqlalchemy import literal_column, select, text

    sql_dialect = dialect_factory()
    engine = mocker.MagicMock(dialect=sql_dialect)
    database = Database(database_name="test", sqlalchemy_uri="sqlite://")
    mocker.patch.object(
        database, "get_sqla_engine"
    ).return_value.__enter__.return_value = engine
    mocker.patch("superset.models.core.is_feature_enabled", return_value=False)
    rendered = WhereInMacro(sql_dialect)(["50%", "%%"])
    query = select(literal_column("value")).select_from(
        text(f"(SELECT 'unrelated%%' AS value WHERE value IN {rendered}) AS virtual")
    )
    sql = database.compile_sqla_query(query, is_virtual=True)
    assert "'unrelated%%'" in sql
    assert "IN ('50%', '%%')" in sql


def test_where_in_empty_list() -> None:
    """
    Test the ``where_in`` Jinja2 filter when it receives an
    empty list.
    """
    where_in = WhereInMacro(mysql.dialect())

    # By default, the filter should return empty parenthesis (as a string)
    assert where_in([]) == "()"
    # With the default_to_none parameter set to True, it should return None
    assert where_in([], default_to_none=True) is None


def test_where_in_postgres_backslash_preserved() -> None:
    """
    Test that ``where_in`` leaves backslashes untouched on PostgreSQL. A
    dialect instance built without a live connection (as
    ``Database.get_dialect()`` does) defaults ``_backslash_escapes`` to
    ``True``, which would double every backslash even though every
    supported PostgreSQL version treats the backslash as a plain character
    by default; doubling it would rewrite a value like ``C:\\Users`` to
    ``C:\\\\Users`` and silently fail to match the original value.
    """
    where_in = WhereInMacro(dialect())
    assert where_in([r"C:\Users"]) == r"('C:\Users')"


@pytest.mark.parametrize(
    "value,format,output",
    [
        ("2025-03-20 15:55:00", None, datetime(2025, 3, 20, 15, 55)),
        (None, None, None),
        ("", None, None),
        ("2025-03-20", "%Y-%m-%d", datetime(2025, 3, 20)),
        ("'2025-03-20'", "%Y-%m-%d", datetime(2025, 3, 20)),
    ],
)
def test_to_datetime(
    value: str | None, format: str | None, output: datetime | None
) -> None:
    """
    Test the ``to_datetime`` custom filter.
    """

    result = (
        to_datetime(value, format=format) if format is not None else to_datetime(value)
    )
    assert result == output


@pytest.mark.parametrize(
    "value,format,match",
    [
        (
            "2025-03-20",
            None,
            "time data '2025-03-20' does not match format '%Y-%m-%d %H:%M:%S'",
        ),
        (
            "2025-03-20 15:55:00",
            "%Y-%m-%d",
            "unconverted data remains:  15:55:00",
        ),
        (5, None, "to_datetime expects a string, got int"),
        (0, None, "to_datetime expects a string, got int"),
    ],
)
def test_to_datetime_raises(value: Any, format: str | None, match: str) -> None:
    """
    Test the ``to_datetime`` custom filter raises with an incorrect
    format.
    """
    with pytest.raises(
        ValueError,
        match=match,
    ):
        (
            to_datetime(value, format=format)
            if format is not None
            else to_datetime(value)
        )


def test_get_dataset_id_macro(mocker: MockerFixture) -> None:
    """
    Test the ``get_dataset_id_macro`` macro.
    """
    database = Database(id=1)
    dataset = SqlaTable(id=2, database=database, table_name="my_dataset")

    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.get_table_by_catalog_schema_and_name.return_value = dataset

    # Assert successful dataset ID retrieval
    assert get_dataset_id_macro(database, "my_dataset") == 2

    # Assert qualifier propagation and parameter forwarding
    get_dataset_id_macro(database, "my_dataset")
    get_dataset_id_macro(database, "my_dataset", None, None)
    get_dataset_id_macro(database, "my_dataset", "my_schema", "my_catalog")

    DatasetDAO.get_table_by_catalog_schema_and_name.assert_has_calls(
        [
            mocker.call(database_id=1, table_name="my_dataset"),
            mocker.call(
                database_id=1, table_name="my_dataset", schema=None, catalog=None
            ),
            mocker.call(
                database_id=1,
                table_name="my_dataset",
                schema="my_schema",
                catalog="my_catalog",
            ),
        ],
        any_order=False,
    )

    # Assert None -> DatasetNotFoundError translation
    DatasetDAO.get_table_by_catalog_schema_and_name.return_value = None
    with pytest.raises(DatasetNotFoundError) as excinfo:
        get_dataset_id_macro(database, "my_dataset")
    assert "No dataset named 'my_dataset' matches the criteria" in str(excinfo.value)

    # Assert MultipleResultsFound -> DatasetInvalidError translation
    DatasetDAO.get_table_by_catalog_schema_and_name.side_effect = MultipleResultsFound
    with pytest.raises(DatasetInvalidError) as excinfo:
        get_dataset_id_macro(database, "my_dataset")
    assert "Multiple datasets named 'my_dataset' match the criteria" in str(
        excinfo.value
    )


def test_dataset_macro(mocker: MockerFixture) -> None:
    """
    Test the ``dataset_macro`` macro.
    """
    columns = [
        TableColumn(column_name="ds", is_dttm=1, type="TIMESTAMP"),
        TableColumn(column_name="num_boys", type="INTEGER"),
        TableColumn(column_name="revenue", type="INTEGER"),
        TableColumn(column_name="expenses", type="INTEGER"),
        TableColumn(
            column_name="profit", type="INTEGER", expression="revenue-expenses"
        ),
    ]
    metrics = [
        SqlMetric(metric_name="cnt", expression="COUNT(*)"),
    ]

    dataset = SqlaTable(
        id=1,
        table_name="old_dataset",
        columns=columns,
        metrics=metrics,
        main_dttm_col="ds",
        default_endpoint="https://www.youtube.com/watch?v=dQw4w9WgXcQ",  # not used
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        offset=-8,
        description="This is the description",
        is_featured=1,
        cache_timeout=3600,
        schema="my_schema",
        sql=None,
        params=json.dumps(
            {
                "remote_id": 64,
                "database_name": "examples",
                "import_time": 1606677834,
            }
        ),
        perm=None,
        filter_select_enabled=1,
        fetch_values_predicate="foo IN (1, 2)",
        is_sqllab_view=0,  # no longer used?
        template_params=json.dumps({"answer": "42"}),
        schema_perm=None,
        extra=json.dumps({"warning_markdown": "*WARNING*"}),
    )
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset
    mocker.patch(
        "superset.connectors.sqla.models.security_manager.get_guest_rls_filters",
        return_value=[],
    )

    space = " "

    assert (
        dataset_macro(1)
        == f"""(
SELECT ds AS ds, num_boys AS num_boys, revenue AS revenue, expenses AS expenses, (revenue-expenses) AS profit{space}
FROM my_schema.old_dataset
) AS dataset_1"""  # noqa: S608, E501
    )

    assert (
        dataset_macro(1, alias="my_alias")
        == f"""(
SELECT ds AS ds, num_boys AS num_boys, revenue AS revenue, expenses AS expenses, (revenue-expenses) AS profit{space}
FROM my_schema.old_dataset
) AS my_alias"""  # noqa: S608, E501
    )

    assert (
        dataset_macro(1, include_metrics=True)
        == f"""(
SELECT ds AS ds, num_boys AS num_boys, revenue AS revenue, expenses AS expenses, (revenue-expenses) AS profit, COUNT(*) AS cnt{space}
FROM my_schema.old_dataset GROUP BY ds, num_boys, revenue, expenses, (revenue-expenses)
) AS dataset_1"""  # noqa: S608, E501
    )

    assert (
        dataset_macro(1, include_metrics=True, columns=["ds"])
        == f"""(
SELECT ds AS ds, COUNT(*) AS cnt{space}
FROM my_schema.old_dataset GROUP BY ds
) AS dataset_1"""  # noqa: S608
    )

    DatasetDAO.find_by_id.return_value = None
    with pytest.raises(DatasetNotFoundError) as excinfo:
        dataset_macro(1)
    assert str(excinfo.value) == "Dataset 1 not found!"


@pytest.mark.parametrize(
    "sqlalchemy_uri, alias, expected_suffix",
    [
        ("oracle://user:pass@host/db", None, ") dataset_1"),
        ("oracle+oracledb://user:pass@host/db", "my_alias", ") my_alias"),
        ("postgresql://user:pass@host/db", None, ") AS dataset_1"),
        ("postgresql://user:pass@host/db", "my_alias", ") AS my_alias"),
    ],
)
def test_dataset_macro_alias_follows_dialect(
    mocker: MockerFixture,
    sqlalchemy_uri: str,
    alias: str | None,
    expected_suffix: str,
) -> None:
    """
    ``dataset_macro`` renders the subquery alias the way the dataset's database
    dialect does: Oracle rejects ``AS`` before a table alias, so it is omitted
    there and kept everywhere else.
    """
    dataset = SqlaTable(
        id=1,
        table_name="old_dataset",
        database=Database(database_name="my_database", sqlalchemy_uri=sqlalchemy_uri),
    )
    mocker.patch.object(
        dataset,
        "get_query_str_extended",
        return_value=mocker.MagicMock(sql="SELECT 1 FROM dual"),
    )
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset

    assert dataset_macro(1, alias=alias) == f"(\nSELECT 1 FROM dual\n{expected_suffix}"


def test_dataset_macro_mutator_with_comments(mocker: MockerFixture) -> None:
    """
    Test ``dataset_macro`` when the mutator adds comment.
    """

    def mutator(sql: str) -> str:
        """
        A simple mutator that wraps the query in comments.
        """
        return f"-- begin\n{sql}\n-- end"

    dataset: SqlaTable = SqlaTable(id=1)
    mocker.patch.object(
        dataset,
        "get_query_str_extended",
        return_value=mocker.MagicMock(sql=mutator("SELECT 1")),
    )

    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset
    assert (
        dataset_macro(1)
        == """(
-- begin
SELECT 1
-- end
) AS dataset_1"""
    )


def test_metric_macro_with_dataset_id(mocker: MockerFixture) -> None:
    """
    Test the ``metric_macro`` when passing a dataset ID.
    """
    mock_get_form_data = mocker.patch("superset.views.utils.get_form_data")
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = SqlaTable(
        table_name="test_dataset",
        metrics=[
            SqlMetric(metric_name="count", expression="COUNT(*)"),
        ],
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        schema="my_schema",
        sql=None,
    )
    env = SandboxedEnvironment(undefined=DebugUndefined)
    assert metric_macro(env, {}, "count", 1) == "COUNT(*)"
    mock_get_form_data.assert_not_called()


def test_metric_macro_guest_user_dataset_out_of_scope(mocker: MockerFixture) -> None:
    """
    Test that ``metric_macro`` denies a guest user a dataset that is not
    reachable through any dashboard their guest token grants.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    guest_user = mocker.MagicMock()
    guest_user.guest_token = {}
    mocker.patch(
        "superset.security_manager.get_current_guest_user_if_guest",
        return_value=guest_user,
    )
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = SqlaTable(
        id=1,
        table_name="test_dataset",
        metrics=[
            SqlMetric(metric_name="count", expression="COUNT(*)"),
        ],
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        schema="my_schema",
        sql=None,
    )
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with pytest.raises(DatasetNotFoundError):
        metric_macro(env, {}, "count", 1)


def test_metric_macro_recursive(mocker: MockerFixture) -> None:
    """
    Test the ``metric_macro`` when the definition is recursive.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        id=1,
        metrics=[
            SqlMetric(metric_name="a", expression="COUNT(*)"),
            SqlMetric(metric_name="b", expression="{{ metric('a') }}"),
            SqlMetric(metric_name="c", expression="{{ metric('b') }}"),
        ],
        table_name="test_dataset",
        database=database,
        schema="my_schema",
        sql=None,
    )

    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {"datasource": {"id": 1}}
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset

    processor = get_template_processor(database)
    assert processor.process_template("{{ metric('c', 1) }}") == "COUNT(*)"


def test_metric_macro_expansion(mocker: MockerFixture) -> None:
    """
    Test that the ``metric_macro`` expands other macros.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        id=1,
        metrics=[
            SqlMetric(metric_name="a", expression="{{ current_user_id() }}"),
            SqlMetric(metric_name="b", expression="{{ metric('a') }}"),
            SqlMetric(metric_name="c", expression="{{ metric('b') }}"),
        ],
        table_name="test_dataset",
        database=database,
        schema="my_schema",
        sql=None,
    )

    mocker.patch("superset.jinja_context.get_user_id", return_value=42)
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {"datasource": {"id": 1}}
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset

    processor = get_template_processor(database)
    assert processor.process_template("{{ metric('c') }}") == "42"


def test_metric_macro_does_not_expose_environment(mocker: MockerFixture) -> None:
    """
    A template must not be able to read the template environment through the
    ``metric`` macro's bound arguments.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {"datasource": {"id": 1}}
    processor = get_template_processor(database)
    # Attribute access on the macro's partial is denied, so a reference to its
    # bound args resolves to an undefined and any further use raises instead of
    # yielding the environment object.
    with pytest.raises(SecurityError):
        processor.process_template("{{ metric.args[1] }}")
    with pytest.raises(SecurityError):
        processor.process_template(
            "{{ metric.args[1].template_class.environment_class() }}"
        )


def test_supersetsandboxedenvironment_denies_unsafe_attributes() -> None:
    """is_safe_attribute denies env/template class attrs and all attrs on partials."""
    from functools import partial

    from superset.jinja_context import SupersetSandboxedEnvironment

    env = SupersetSandboxedEnvironment()
    assert env.is_safe_attribute(env, "environment_class", None) is False
    assert env.is_safe_attribute(env, "template_class", None) is False
    macro = partial(lambda value: value, 1)
    assert env.is_safe_attribute(macro, "args", macro.args) is False
    assert env.is_safe_attribute(macro, "func", macro.func) is False


def test_metric_macro_recursive_compound(mocker: MockerFixture) -> None:
    """
    Test the ``metric_macro`` when the definition is compound.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        id=1,
        metrics=[
            SqlMetric(metric_name="a", expression="SUM(*)"),
            SqlMetric(metric_name="b", expression="COUNT(*)"),
            SqlMetric(
                metric_name="c",
                expression="{{ metric('a') }} / {{ metric('b') }}",
            ),
        ],
        table_name="test_dataset",
        database=database,
        schema="my_schema",
        sql=None,
    )

    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {"datasource": {"id": 1}}
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset

    processor = get_template_processor(database)
    assert processor.process_template("{{ metric('c') }}") == "SUM(*) / COUNT(*)"


def test_metric_macro_recursive_cyclic(mocker: MockerFixture) -> None:
    """
    Test the ``metric_macro`` when the definition is cyclic.

    In this case it should stop, and not go into an infinite loop.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        id=1,
        metrics=[
            SqlMetric(metric_name="a", expression="{{ metric('c') }}"),
            SqlMetric(metric_name="b", expression="{{ metric('a') }}"),
            SqlMetric(metric_name="c", expression="{{ metric('b') }}"),
        ],
        table_name="test_dataset",
        database=database,
        schema="my_schema",
        sql=None,
    )

    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {"datasource": {"id": 1}}
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset

    processor = get_template_processor(database)
    with pytest.raises(SupersetTemplateException) as excinfo:
        processor.process_template("{{ metric('c') }}")
    assert str(excinfo.value) == "Infinite recursion detected in template"


def test_metric_macro_recursive_infinite(mocker: MockerFixture) -> None:
    """
    Test the ``metric_macro`` when the definition is cyclic.

    In this case it should stop, and not go into an infinite loop.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        id=1,
        metrics=[
            SqlMetric(metric_name="a", expression="{{ metric('a') }}"),
        ],
        table_name="test_dataset",
        database=database,
        schema="my_schema",
        sql=None,
    )

    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {"datasource": {"id": 1}}
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset

    processor = get_template_processor(database)
    with pytest.raises(SupersetTemplateException) as excinfo:
        processor.process_template("{{ metric('a') }}")
    assert str(excinfo.value) == "Infinite recursion detected in template"


@pytest.mark.parametrize(
    "template,cause",
    [
        pytest.param(
            "{{ ('abc'|int(default=none)) + 1 }}",
            TypeError,
            id="arithmetic-over-an-absent-parameter",
        ),
        pytest.param("{{ 1 / 0 }}", ZeroDivisionError, id="division-by-zero"),
        pytest.param("{{ 1 % 0 }}", ZeroDivisionError, id="modulo-by-zero"),
        pytest.param("{{ 'a' + 1 }}", TypeError, id="text-added-to-a-number"),
        pytest.param("{{ ['a', 'b']|sum }}", TypeError, id="a-filter-over-text"),
        pytest.param(
            "{{ 'nope'|to_datetime }}",
            ValueError,
            id="a-filter-given-a-value-it-cannot-read",
        ),
        pytest.param(
            "{{ 5|to_datetime }}", ValueError, id="a-filter-given-a-non-string"
        ),
        pytest.param("{{ 0|to_datetime }}", ValueError, id="a-filter-given-zero"),
        pytest.param('{{ "{a}".format() }}', KeyError, id="a-missing-format-key"),
        pytest.param('{{ {"a": 1}.pop("b") }}', KeyError, id="a-missing-dict-key"),
        pytest.param("{{ [].pop() }}", IndexError, id="an-empty-list"),
        pytest.param("{{ 'a'.encode('nope') }}", LookupError, id="an-unknown-codec"),
    ],
)
def test_process_template_reports_an_expression_it_cannot_evaluate(
    template: str, cause: type[Exception]
) -> None:
    """
    An expression that fails on the shape of its values is the template's fault.

    Rendering is where a template meets the values it was given, so this is
    where a type or arithmetic mistake shows up: ``int(default=none)`` is the
    documented way to coerce a filter value, and the ``None`` arrives whenever
    that filter is absent. Compiling already answers a template it cannot read
    with a template error, and rendering used to answer this with the raw
    Python exception, which left every caller passing on a 500.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)

    with pytest.raises(SupersetTemplateException) as excinfo:
        processor.process_template(template)

    assert str(excinfo.value).startswith(f"Jinja2 template error ({cause.__name__}): ")
    assert isinstance(excinfo.value.__cause__, cause)


def test_process_template_keeps_a_macros_own_error(mocker: MockerFixture) -> None:
    """
    A macro that fails on its own terms keeps the message it chose.

    The ``metric`` macro names the metric and the dataset it looked in. That
    is already the right report, and rewriting it as an expression failure
    would bury it behind the exception's own class name.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    dataset = SqlaTable(
        id=1,
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
        table_name="test_dataset",
        database=database,
        schema="my_schema",
        sql=None,
    )
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {"datasource": {"id": 1}}
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = dataset
    processor = get_template_processor(database)

    with pytest.raises(SupersetTemplateException) as excinfo:
        processor.process_template("{{ metric('blah') }}")

    assert str(excinfo.value) == "Metric ``blah`` not found in test_dataset."


def test_process_template_keeps_a_missing_dataset_error(
    mocker: MockerFixture,
) -> None:
    """
    The ``dataset`` macro's own error keeps its type as well as its message.

    ``DatasetNotFoundError`` is a command error with its own handler, and it
    says which dataset is missing. Only a raw Python error from an expression
    is rewritten, so this one arrives as it was raised.
    """
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = None
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)

    with pytest.raises(DatasetNotFoundError) as excinfo:
        processor.process_template("{{ dataset(42) }}")

    assert "42" in str(excinfo.value)


def test_process_template_keeps_the_workers_time_limit(
    mocker: MockerFixture,
) -> None:
    """
    A macro cut short by the worker reports a timeout, not a template error.

    An alert renders its SQL inside the celery task, and
    ``commands/report/alert.py`` tells a timed-out alert apart from a failed
    one by the type of this exception. Reading it as an expression failure
    would report the wrong reason for the run.
    """
    mocker.patch.object(
        ExtraCache,
        "filter_values",
        side_effect=SoftTimeLimitExceeded("soft time limit"),
    )
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)

    with pytest.raises(SoftTimeLimitExceeded):
        processor.process_template("{{ filter_values('a') }}")


def test_process_template_still_re_raises_an_undefined_reference() -> None:
    """
    An undefined name used as a value still arrives as ``UndefinedError``.

    Six call sites catch that type to tell "the template needs a runtime
    context it does not have" apart from "the template is wrong", so the
    branch above has to keep winning over the expression branch.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)

    with pytest.raises(UndefinedError):
        processor.process_template("SELECT {{ nope.column }}")


@pytest.mark.parametrize("name", ["sql", "self"])
def test_process_template_accepts_any_parameter_name(name: str) -> None:
    """
    A template parameter may share a name with ``process_template``'s own
    arguments, because the template text is taken positionally.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)

    params = {name: "x", "other": "y"}

    assert processor.process_template("SELECT '{{ other }}'", **params) == "SELECT 'y'"
    assert (
        NoOpTemplateProcessor(database).process_template("SELECT 1", **params)
        == "SELECT 1"
    )


def test_metric_macro_with_dataset_id_invalid_key(mocker: MockerFixture) -> None:
    """
    Test the ``metric_macro`` when passing a dataset ID and an invalid key.
    """
    mock_get_form_data = mocker.patch("superset.views.utils.get_form_data")
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = SqlaTable(
        table_name="test_dataset",
        metrics=[
            SqlMetric(metric_name="count", expression="COUNT(*)"),
        ],
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        schema="my_schema",
        sql=None,
    )
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with pytest.raises(SupersetTemplateException) as excinfo:
        metric_macro(env, {}, "blah", 1)
    assert str(excinfo.value) == "Metric ``blah`` not found in test_dataset."
    mock_get_form_data.assert_not_called()


def test_metric_macro_invalid_dataset_id(mocker: MockerFixture) -> None:
    """
    Test the ``metric_macro`` when specifying a dataset that doesn't exist.
    """
    mock_get_form_data = mocker.patch("superset.views.utils.get_form_data")
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = None
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with pytest.raises(DatasetNotFoundError) as excinfo:
        metric_macro(env, {}, "macro_key", 100)
    assert str(excinfo.value) == "Dataset ID 100 not found."
    mock_get_form_data.assert_not_called()


def test_metric_macro_no_dataset_id_no_context(mocker: MockerFixture) -> None:
    """
    Test the ``metric_macro`` when not specifying a dataset ID and it's
    not available in the context.
    """
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {}
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context():
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )
        DatasetDAO.find_by_id.assert_not_called()


def test_metric_macro_no_dataset_id_non_json_body_with_json_content_type(
    mocker: MockerFixture,
) -> None:
    """
    Test the ``metric_macro`` when the request context's Content-Type claims
    JSON but the body isn't parseable JSON -- the shape of the request an MCP
    tool call runs in. Previously ``request.get_json()`` let a raw Werkzeug
    ``BadRequest`` escape here instead of falling through to the
    dataset-not-specified path.
    """
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {}
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context(
        data="not-json-at-all", content_type="application/json"
    ):
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )
        DatasetDAO.find_by_id.assert_not_called()


def test_metric_macro_no_dataset_id_with_context_missing_info(
    mocker: MockerFixture,
) -> None:
    """
    Test the ``metric_macro`` when not specifying a dataset ID and request
    has context but no dataset/chart ID.
    """
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {"queries": []}

    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "comparator": "foo",
                            "expressionType": "SIMPLE",
                            "operator": "in",
                            "subject": "name",
                        }
                    ],
                }
            ),
        }
    ):
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )
        DatasetDAO.find_by_id.assert_not_called()


def test_metric_macro_no_dataset_id_with_context_datasource_id(
    mocker: MockerFixture,
) -> None:
    """
    Test the ``metric_macro`` when not specifying a dataset ID and it's
    available in the context (url_params.datasource_id).
    """
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = SqlaTable(
        table_name="test_dataset",
        metrics=[
            SqlMetric(metric_name="macro_key", expression="COUNT(*)"),
        ],
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        schema="my_schema",
        sql=None,
    )
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {}

    # Getting the data from the request context
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "queries": [
                        {
                            "url_params": {
                                "datasource_id": 1,
                            }
                        }
                    ],
                }
            )
        }
    ):
        assert metric_macro(env, {}, "macro_key") == "COUNT(*)"

    # Getting data from g's form_data
    mock_g.form_data = {
        "queries": [
            {
                "url_params": {
                    "datasource_id": 1,
                }
            }
        ],
    }
    with current_app.test_request_context():
        assert metric_macro(env, {}, "macro_key") == "COUNT(*)"


def test_metric_macro_no_dataset_id_with_context_datasource_id_none(
    mocker: MockerFixture,
) -> None:
    """
    Test the ``metric_macro`` when not specifying a dataset ID and it's
    set to None in the context (url_params.datasource_id).
    """
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {}

    # Getting the data from the request context
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "queries": [
                        {
                            "url_params": {
                                "datasource_id": None,
                            }
                        }
                    ],
                }
            )
        }
    ):
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )

    # Getting data from g's form_data
    mock_g.form_data = {
        "queries": [
            {
                "url_params": {
                    "datasource_id": None,
                }
            }
        ],
    }
    with current_app.test_request_context():
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )


def test_metric_macro_no_dataset_id_with_context_chart_id(
    mocker: MockerFixture,
) -> None:
    """
    Test the ``metric_macro`` when not specifying a dataset ID and context
    includes an existing chart ID (url_params.slice_id).
    """
    ChartDAO = mocker.patch("superset.daos.chart.ChartDAO")  # noqa: N806
    ChartDAO.find_by_id.return_value = Slice(
        datasource_id=1,
    )
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = SqlaTable(
        table_name="test_dataset",
        metrics=[
            SqlMetric(metric_name="macro_key", expression="COUNT(*)"),
        ],
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        schema="my_schema",
        sql=None,
    )

    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {}

    # Getting the data from the request context
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "queries": [
                        {
                            "url_params": {
                                "slice_id": 1,
                            }
                        }
                    ],
                }
            )
        }
    ):
        assert metric_macro(env, {}, "macro_key") == "COUNT(*)"

    # Getting data from g's form_data
    mock_g.form_data = {
        "queries": [
            {
                "url_params": {
                    "slice_id": 1,
                }
            }
        ],
    }
    with current_app.test_request_context():
        assert metric_macro(env, {}, "macro_key") == "COUNT(*)"


def test_metric_macro_no_dataset_id_with_context_slice_id_none(
    mocker: MockerFixture,
) -> None:
    """
    Test the ``metric_macro`` when not specifying a dataset ID and context
    includes slice_id set to None (url_params.slice_id).
    """
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {}

    # Getting the data from the request context
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "queries": [
                        {
                            "url_params": {
                                "slice_id": None,
                            }
                        }
                    ],
                }
            )
        }
    ):
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )

    # Getting data from g's form_data
    mock_g.form_data = {
        "queries": [
            {
                "url_params": {
                    "slice_id": None,
                }
            }
        ],
    }
    with current_app.test_request_context():
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )


def test_metric_macro_no_dataset_id_with_context_deleted_chart(
    mocker: MockerFixture,
) -> None:
    """
    Test the ``metric_macro`` when not specifying a dataset ID and context
    includes a deleted chart ID.
    """
    ChartDAO = mocker.patch("superset.daos.chart.ChartDAO")  # noqa: N806
    ChartDAO.find_by_id.return_value = None
    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {}

    # Getting the data from the request context
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "queries": [
                        {
                            "url_params": {
                                "slice_id": 1,
                            }
                        }
                    ],
                }
            )
        }
    ):
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )

    # Getting data from g's form_data
    mock_g.form_data = {
        "queries": [
            {
                "url_params": {
                    "slice_id": 1,
                }
            }
        ],
    }
    with current_app.test_request_context():
        with pytest.raises(SupersetTemplateException) as excinfo:
            metric_macro(env, {}, "macro_key")
        assert str(excinfo.value) == (
            "Please specify the Dataset ID for the ``macro_key`` metric in the Jinja macro."  # noqa: E501
        )


def test_metric_macro_no_dataset_id_available_in_request_form_data(
    mocker: MockerFixture,
) -> None:
    """
    Test the ``metric_macro`` when not specifying a dataset ID and context
    includes an existing dataset ID (datasource.id).
    """
    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = SqlaTable(
        table_name="test_dataset",
        metrics=[
            SqlMetric(metric_name="macro_key", expression="COUNT(*)"),
        ],
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        schema="my_schema",
        sql=None,
    )

    mock_g = mocker.patch("superset.jinja_context.g")
    mock_g.form_data = {}

    # Getting the data from the request context
    env = SandboxedEnvironment(undefined=DebugUndefined)
    with current_app.test_request_context(
        data={
            "form_data": json.dumps(
                {
                    "datasource": {
                        "id": 1,
                    },
                }
            )
        }
    ):
        assert metric_macro(env, {}, "macro_key") == "COUNT(*)"

    # Getting data from g's form_data
    mock_g.form_data = {
        "datasource": "1__table",
    }

    with current_app.test_request_context():
        assert metric_macro(env, {}, "macro_key") == "COUNT(*)"


def test_metric_macro_regular_user_uses_base_filter(mocker: MockerFixture) -> None:
    """
    Test that the ``metric_macro`` uses base filter for regular users.

    Regular users should have standard RBAC/RLS filters applied when accessing datasets.
    """
    mock_is_guest_user = mocker.patch("superset.security_manager.is_guest_user")
    mock_is_guest_user.return_value = False

    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = SqlaTable(
        table_name="test_dataset",
        metrics=[
            SqlMetric(metric_name="count", expression="COUNT(*)"),
        ],
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        schema="my_schema",
        sql=None,
    )

    env = SandboxedEnvironment(undefined=DebugUndefined)
    assert metric_macro(env, {}, "count", 1) == "COUNT(*)"

    # Verify that find_by_id was called without skip_base_filter
    DatasetDAO.find_by_id.assert_called_once_with(1, skip_base_filter=False)


def test_metric_macro_regular_user_raises_no_access(mocker: MockerFixture) -> None:
    """
    Test that the ``metric_macro`` raises for regular user without dataset access.
    """
    mock_is_guest_user = mocker.patch("superset.security_manager.is_guest_user")
    mock_is_guest_user.return_value = False

    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = None

    env = SandboxedEnvironment(undefined=DebugUndefined)
    with pytest.raises(DatasetNotFoundError) as excinfo:
        assert metric_macro(env, {}, "count", 1) == "COUNT(*)"

    assert str(excinfo.value) == "Dataset ID 1 not found."
    DatasetDAO.find_by_id.assert_called_once_with(1, skip_base_filter=False)


def test_metric_macro_embedded_user_skips_base_filter(mocker: MockerFixture) -> None:
    """
    Test that the ``metric_macro`` skips base filter for embedded users.

    Embedded users have dashboard-level access control via their embedding token,
    so we bypass the regular dataset DAO filters for them.
    """
    mock_is_guest_user = mocker.patch("superset.security_manager.is_guest_user")
    mock_is_guest_user.return_value = True

    # Dashboard-level guest scope is asserted separately; here the dataset is
    # in scope so the test can focus on the base-filter bypass.
    mocker.patch(
        "superset.jinja_context.guest_user_can_access_dataset",
        return_value=True,
    )

    DatasetDAO = mocker.patch("superset.daos.dataset.DatasetDAO")  # noqa: N806
    DatasetDAO.find_by_id.return_value = SqlaTable(
        table_name="test_dataset",
        metrics=[
            SqlMetric(metric_name="count", expression="COUNT(*)"),
        ],
        database=Database(database_name="my_database", sqlalchemy_uri="sqlite://"),
        schema="my_schema",
        sql=None,
    )

    env = SandboxedEnvironment(undefined=DebugUndefined)
    assert metric_macro(env, {}, "count", 1) == "COUNT(*)"

    # Verify that find_by_id was called with skip_base_filter=True
    DatasetDAO.find_by_id.assert_called_once_with(1, skip_base_filter=True)


@pytest.mark.parametrize(
    "description,args,kwargs,sqlalchemy_uri,queries,time_filter,removed_filters,applied_filters",
    [
        (
            "Missing time_range and filter will return a No filter result",
            [],
            {"target_type": "TIMESTAMP"},
            "postgresql://mydb",
            [{}],
            TimeFilter(
                from_expr=None,
                to_expr=None,
                time_range="No filter",
            ),
            [],
            [],
        ),
        (
            "Missing time range and filter with default value will return a result with the defaults",  # noqa: E501
            [],
            {"default": "Last week", "target_type": "TIMESTAMP"},
            "postgresql://mydb",
            [{}],
            TimeFilter(
                from_expr="TO_TIMESTAMP('2024-08-27 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                to_expr="TO_TIMESTAMP('2024-09-03 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                time_range="Last week",
            ),
            [],
            [],
        ),
        (
            "Time range is extracted with the expected format, and default is ignored",
            [],
            {"default": "Last month", "target_type": "TIMESTAMP"},
            "postgresql://mydb",
            [{"time_range": "Last week"}],
            TimeFilter(
                from_expr="TO_TIMESTAMP('2024-08-27 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                to_expr="TO_TIMESTAMP('2024-09-03 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                time_range="Last week",
            ),
            [],
            [],
        ),
        (
            "Filter is extracted with the native format of the column (TIMESTAMP)",
            ["dttm"],
            {},
            "postgresql://mydb",
            [
                {
                    "filters": [
                        {
                            "col": "dttm",
                            "op": "TEMPORAL_RANGE",
                            "val": "Last week",
                        },
                    ],
                }
            ],
            TimeFilter(
                from_expr="TO_TIMESTAMP('2024-08-27 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                to_expr="TO_TIMESTAMP('2024-09-03 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                time_range="Last week",
            ),
            [],
            ["dttm"],
        ),
        (
            "Filter is extracted with the native format of the column (DATE)",
            ["dt"],
            {"remove_filter": True},
            "postgresql://mydb",
            [
                {
                    "filters": [
                        {
                            "col": "dt",
                            "op": "TEMPORAL_RANGE",
                            "val": "Last week",
                        },
                    ],
                }
            ],
            TimeFilter(
                from_expr="TO_DATE('2024-08-27', 'YYYY-MM-DD')",
                to_expr="TO_DATE('2024-09-03', 'YYYY-MM-DD')",
                time_range="Last week",
            ),
            ["dt"],
            ["dt"],
        ),
        (
            "Filter is extracted with the overridden format (TIMESTAMP to DATE)",
            ["dttm"],
            {"target_type": "DATE", "remove_filter": True},
            "trino://mydb",
            [
                {
                    "filters": [
                        {
                            "col": "dttm",
                            "op": "TEMPORAL_RANGE",
                            "val": "Last month",
                        },
                    ],
                }
            ],
            TimeFilter(
                from_expr="DATE '2024-08-03'",
                to_expr="DATE '2024-09-03'",
                time_range="Last month",
            ),
            ["dttm"],
            ["dttm"],
        ),
        (
            "Filter is formatted with the custom format, ignoring target_type",
            ["dttm"],
            {"target_type": "DATE", "strftime": "%Y%m%d", "remove_filter": True},
            "trino://mydb",
            [
                {
                    "filters": [
                        {
                            "col": "dttm",
                            "op": "TEMPORAL_RANGE",
                            "val": "Last month",
                        },
                    ],
                }
            ],
            TimeFilter(
                from_expr="20240803",
                to_expr="20240903",
                time_range="Last month",
            ),
            ["dttm"],
            ["dttm"],
        ),
        (
            "A custom SQL filter listed before the time filter is skipped",
            ["dttm"],
            {},
            "postgresql://mydb",
            [
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "expressionType": "SQL",
                            "sqlExpression": "status = 'active'",
                        },
                        {
                            "clause": "WHERE",
                            "expressionType": "SIMPLE",
                            "subject": "dttm",
                            "operator": "TEMPORAL_RANGE",
                            "comparator": "Last week",
                        },
                    ],
                }
            ],
            TimeFilter(
                from_expr="TO_TIMESTAMP('2024-08-27 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                to_expr="TO_TIMESTAMP('2024-09-03 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                time_range="Last week",
            ),
            [],
            ["dttm"],
        ),
        (
            "A custom SQL filter and no time filter falls back to the default",
            ["dttm"],
            {"default": "Last week", "target_type": "TIMESTAMP"},
            "postgresql://mydb",
            [
                {
                    "adhoc_filters": [
                        {
                            "clause": "WHERE",
                            "expressionType": "SQL",
                            "sqlExpression": "status = 'active'",
                        },
                    ],
                }
            ],
            TimeFilter(
                from_expr="TO_TIMESTAMP('2024-08-27 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                to_expr="TO_TIMESTAMP('2024-09-03 00:00:00.000000', 'YYYY-MM-DD HH24:MI:SS.US')",  # noqa: E501
                time_range="Last week",
            ),
            [],
            [],
        ),
    ],
)
def test_get_time_filter(
    description: str,
    args: list[Any],
    kwargs: dict[str, Any],
    sqlalchemy_uri: str,
    queries: list[Any] | None,
    time_filter: TimeFilter,
    removed_filters: list[str],
    applied_filters: list[str],
) -> None:
    """
    Test the ``get_time_filter`` macro.
    """
    columns = [
        TableColumn(column_name="dt", is_dttm=1, type="DATE"),
        TableColumn(column_name="dttm", is_dttm=1, type="TIMESTAMP"),
    ]

    database = Database(database_name="my_database", sqlalchemy_uri=sqlalchemy_uri)
    table = SqlaTable(
        table_name="my_dataset",
        columns=columns,
        main_dttm_col="dt",
        database=database,
    )

    with (
        freeze_time("2024-09-03"),
        current_app.test_request_context(
            json={"queries": queries},
        ),
    ):
        cache = ExtraCache(
            database=database,
            table=table,
        )

        assert cache.get_time_filter(*args, **kwargs) == time_filter, description
        assert cache.removed_filters == removed_filters
        assert cache.applied_filters == applied_filters


def test_get_time_filter_deeply_nested_default_raises_template_error() -> None:
    """
    A deeply nested date expression in the ``default`` must surface as a
    handled ``SupersetTemplateException`` instead of a bare ``ValueError``
    that escapes the template render as a 500.
    """
    columns = [
        TableColumn(column_name="dt", is_dttm=1, type="DATE"),
        TableColumn(column_name="dttm", is_dttm=1, type="TIMESTAMP"),
    ]

    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name="my_dataset",
        columns=columns,
        main_dttm_col="dt",
        database=database,
    )
    # The grammar recurses once per nesting level; ~80 levels exhaust the
    # interpreter stack (threshold measured between 60 and 80).
    nested = "dateadd(" * 200 + "datetime('now')" + ", 1, day)" * 200 + " : "

    with (
        freeze_time("2024-09-03"),
        current_app.test_request_context(json={"queries": None}),
    ):
        cache = ExtraCache(
            database=database,
            table=table,
        )
        with pytest.raises(SupersetTemplateException):
            cache.get_time_filter(default=nested)


def test_get_time_filter_unparseable_default_raises_template_error() -> None:
    """
    A ``default`` the date parser cannot read raises ``TimeRangeParseFailError``;
    it must surface as a handled ``SupersetTemplateException``, not escape the
    render as a 500.
    """
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        table_name="my_dataset",
        columns=[TableColumn(column_name="dt", is_dttm=1, type="DATE")],
        main_dttm_col="dt",
        database=database,
    )

    with current_app.test_request_context(json={"queries": None}):
        cache = ExtraCache(database=database, table=table)
        with pytest.raises(SupersetTemplateException, match="Cannot parse time"):
            cache.get_time_filter(default="not a date : also not a date")


def test_jinja2_template_syntax_error_handling(mocker: MockerFixture) -> None:
    """Test TemplateSyntaxError handling with proper error message and 422 status"""
    from superset.errors import SupersetErrorType
    from superset.exceptions import SupersetSyntaxErrorException

    database = mocker.MagicMock()
    database.db_engine_spec = mocker.MagicMock()

    from superset.jinja_context import BaseTemplateProcessor

    processor = BaseTemplateProcessor(database)

    # Test with invalid Jinja2 syntax
    template = "SELECT * WHERE column = {{ variable such as 'default' }}"

    with pytest.raises(SupersetSyntaxErrorException) as exc_info:
        processor.process_template(template)

    exception = exc_info.value
    assert len(exception.errors) == 1
    error = exception.errors[0]

    assert "Jinja2 template error" in error.message
    assert "TemplateSyntaxError" in error.message
    assert "expected token" in error.message

    assert error.error_type == SupersetErrorType.GENERIC_COMMAND_ERROR
    assert exception.status == 422

    assert "template" in error.extra
    assert error.extra["template"][:50] == template[:50]


def test_jinja2_undefined_error_handling(mocker: MockerFixture) -> None:
    """Test that UndefinedError is handled as client error"""
    from unittest.mock import patch

    from jinja2.exceptions import UndefinedError

    from superset.exceptions import SupersetSyntaxErrorException

    database = mocker.MagicMock()
    database.db_engine_spec = mocker.MagicMock()

    from superset.jinja_context import BaseTemplateProcessor

    processor = BaseTemplateProcessor(database)
    template = "SELECT * FROM table"

    # Mock the Environment.from_string to raise UndefinedError
    with patch.object(
        processor.env, "from_string", side_effect=UndefinedError("Variable not defined")
    ):
        with pytest.raises(SupersetSyntaxErrorException) as exc_info:
            processor.process_template(template)

        exception = exc_info.value
        error = exception.errors[0]

        # Should get client error message (422)
        assert "Jinja2 template error" in error.message
        assert "UndefinedError" in error.message
        assert "Variable not defined" in error.message
        assert exception.status == 422


def test_jinja2_security_error_handling(mocker: MockerFixture) -> None:
    """Test that SecurityError is handled as client error"""
    from unittest.mock import patch

    from jinja2.exceptions import SecurityError

    from superset.exceptions import SupersetSyntaxErrorException

    database = mocker.MagicMock()
    database.db_engine_spec = mocker.MagicMock()

    from superset.jinja_context import BaseTemplateProcessor

    processor = BaseTemplateProcessor(database)
    template = "SELECT * FROM table"

    # Mock the Environment.from_string to raise SecurityError
    with patch.object(
        processor.env, "from_string", side_effect=SecurityError("Access denied")
    ):
        with pytest.raises(SupersetSyntaxErrorException) as exc_info:
            processor.process_template(template)

        exception = exc_info.value
        error = exception.errors[0]

        # Should get client error message with SecurityError type
        assert "Jinja2 template error" in error.message
        assert "SecurityError" in error.message
        assert "Access denied" in error.message
        assert exception.status == 422


def test_jinja2_server_error_handling(mocker: MockerFixture) -> None:
    """Test that server errors (like MemoryError) are handled with 500 status"""
    from unittest.mock import patch

    from superset.exceptions import SupersetTemplateException

    database = mocker.MagicMock()
    database.db_engine_spec = mocker.MagicMock()

    from superset.jinja_context import BaseTemplateProcessor

    processor = BaseTemplateProcessor(database)
    template = "SELECT * FROM table"

    # Mock the Environment.from_string to raise MemoryError (server error)
    with patch.object(
        processor.env, "from_string", side_effect=MemoryError("Out of memory")
    ):
        with pytest.raises(SupersetTemplateException) as exc_info:
            processor.process_template(template)

        exception = exc_info.value

        # Should get server error message (500)
        assert "Internal Jinja2 template error" in str(exception)
        assert "MemoryError" in str(exception)
        assert "Out of memory" in str(exception)


def test_undefined_template_function_exception(mocker: MockerFixture) -> None:
    """Test UndefinedTemplateFunctionException for undefined function identifiers."""
    from superset.jinja_context import (
        BaseTemplateProcessor,
        UndefinedTemplateFunctionException,
    )

    database = mocker.MagicMock()
    database.db_engine_spec = mocker.MagicMock()

    processor = BaseTemplateProcessor(database)

    template = "SELECT {{ undefined_function() }}"
    with pytest.raises(UndefinedTemplateFunctionException) as exc_info:
        processor.process_template(template)

    exception = exc_info.value
    assert isinstance(exception, UndefinedTemplateFunctionException)
    assert "undefined" in str(exception).lower()


def test_undefined_template_function_exception_with_namespace(
    mocker: MockerFixture,
) -> None:
    """Test namespaced undefined functions raise UndefinedError (not converted)."""
    from jinja2.exceptions import UndefinedError

    from superset.jinja_context import BaseTemplateProcessor

    database = mocker.MagicMock()
    database.db_engine_spec = mocker.MagicMock()

    processor = BaseTemplateProcessor(database)
    template = "SELECT {{ namespace.undefined_function() }}"
    with pytest.raises(UndefinedError):
        processor.process_template(template)


def test_undefined_template_variable_not_function(mocker: MockerFixture) -> None:
    """Test undefined variables with method calls raise UndefinedError."""
    from jinja2.exceptions import UndefinedError

    from superset.jinja_context import BaseTemplateProcessor

    database = mocker.MagicMock()
    database.db_engine_spec = mocker.MagicMock()

    processor = BaseTemplateProcessor(database)

    template = "SELECT {{ undefined_variable.some_method() }}"
    with pytest.raises(UndefinedError):
        processor.process_template(template)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT {{ cache_key_wrapper(abc) }}", True),
        ("SELECT {{ cache_key_wrapper(myfunc()) }}", True),
        ("SELECT {{ url_param('foo') }}", True),
        ("SELECT {{ url_param(get_param('foo')) }}", True),
        ("SELECT {{ current_user_id() }}", True),
        ("SELECT {{ current_username() }}", True),
        ("SELECT {{ current_user_email() }}", True),
        ("SELECT {{ current_user_roles() }}", True),
        ("SELECT {{ current_user_rls_rules() }}", True),
        ("SELECT {{ get_guest_user_attribute('department') }}", True),
        ("SELECT 'cache_key_wrapper(abc)' AS false_positive", False),
        ("SELECT 1", False),
        ("SELECT '{{ 1 + 1 }}'", False),
    ],
)
def test_extra_cache_regex(sql: str, expected: bool) -> None:
    assert bool(ExtraCache.regex.search(sql)) is expected


def test_get_guest_user_attribute_not_guest_user(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute returns default when user is not a guest user.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=False)

    cache = ExtraCache()
    result = cache.get_guest_user_attribute("department", "default_dept")
    assert result == "default_dept"


def test_get_guest_user_attribute_with_attributes(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute returns correct attribute value for guest user.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with attributes
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {
                "department": "Engineering",
                "region": "US",
                "role": "developer",
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()

    # Test existing attribute
    result = cache.get_guest_user_attribute("department")
    assert result == "Engineering"

    # Test another existing attribute
    result = cache.get_guest_user_attribute("region")
    assert result == "US"

    # Test non-existing attribute returns default
    result = cache.get_guest_user_attribute("non_existing", "default_value")
    assert result == "default_value"


def test_get_guest_user_attribute_escaped(mocker: MockerFixture) -> None:
    """
    Test that string attribute values are dialect-escaped by default so they are
    safe to interpolate directly into SQL, mirroring ``url_param``.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {"username": "test_guest", "attributes": {"region": "O'Brien"}},
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache(dialect=dialect())
    assert cache.get_guest_user_attribute("region") == "O''Brien"


def test_get_guest_user_attribute_unescaped(mocker: MockerFixture) -> None:
    """
    Test that ``escape_result=False`` returns the raw attribute value.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {"username": "test_guest", "attributes": {"region": "O'Brien"}},
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache(dialect=dialect())
    assert cache.get_guest_user_attribute("region", escape_result=False) == "O'Brien"


def test_get_guest_user_attribute_mysql_backslash_escaped(
    mocker: MockerFixture,
) -> None:
    """
    Test that backslashes are escaped on MySQL, where the backslash is an
    escape character. Without doubling it, a value like ``x\\' OR 1=1 -- ``
    would render to ``'x\\'' OR 1=1 -- '``, which MySQL parses as the string
    ``x'`` followed by an injected predicate.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {"username": "test_guest", "attributes": {"attr": "x\\' OR 1=1 -- "}},
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache(dialect=mysql.dialect())
    # Both the backslash and the quote are doubled, so the rendered literal
    # stays a single string on MySQL
    assert cache.get_guest_user_attribute("attr") == "x\\\\'' OR 1=1 -- "


def test_get_guest_user_attribute_postgres_backslash_preserved(
    mocker: MockerFixture,
) -> None:
    """
    Test that backslashes are left untouched on PostgreSQL, where the
    backslash is not an escape character by default (every supported version
    has ``standard_conforming_strings`` on). A dialect instance built without
    a live connection defaults to the opposite assumption, which would double
    the backslash and silently corrupt the value.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {"username": "test_guest", "attributes": {"attr": r"C:\Users"}},
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache(dialect=dialect())
    assert cache.get_guest_user_attribute("attr") == r"C:\Users"


def test_get_guest_user_attribute_default_escaped(mocker: MockerFixture) -> None:
    """
    Test that a caller-supplied default is routed through the same escaping as
    attribute values, so the macro's contract holds on every branch.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=False)

    cache = ExtraCache(dialect=dialect())
    assert cache.get_guest_user_attribute("attr", "O'Brien") == "O''Brien"
    assert (
        cache.get_guest_user_attribute("attr", "O'Brien", escape_result=False)
        == "O'Brien"
    )


def test_get_guest_user_attribute_nested_strings_escaped(
    mocker: MockerFixture,
) -> None:
    """
    Test that strings nested inside lists and dict values are escaped, while
    dict keys (used for member lookups, not interpolation) are left untouched.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {
                "tenant": {"id": "foo' OR 1=1 --", "names": ["O'Brien", 42]},
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache(dialect=dialect())
    assert cache.get_guest_user_attribute("tenant") == {
        "id": "foo'' OR 1=1 --",
        "names": ["O''Brien", 42],
    }


def test_get_guest_user_attribute_cache_keys_collision_free(
    mocker: MockerFixture,
) -> None:
    """
    Test that the resolved value is keyed on every branch, so principals whose
    tokens render different SQL never produce the same extra cache keys.

    Mirrors the collision-free guarantees proven for the ``current_user_*``
    macros: distinct attribute values, a null attribute, a missing attribute
    falling back to the default, and the non-guest branch must all key
    distinctly from one another.
    """
    mock_g = mocker.patch("superset.jinja_context.g")

    def keys_for(is_guest: bool, attributes: Any) -> list[Any]:
        mocker.patch("superset.security_manager.is_guest_user", return_value=is_guest)
        guest_user = mocker.Mock()
        guest_user.guest_token = {
            "user": {"username": "test_guest", "attributes": attributes},
            "resources": [{"type": "dashboard", "id": "test-id"}],
            "rls_rules": [],
        }
        mock_g.user = guest_user
        cache = ExtraCache(extra_cache_keys=[])
        cache.get_guest_user_attribute("tenant", "fallback")
        return cache.extra_cache_keys or []

    scenarios = [
        keys_for(True, {"tenant": "acme"}),
        keys_for(True, {"tenant": "initech"}),
        keys_for(True, {"tenant": None}),
        keys_for(True, {}),  # falls back to the default
        keys_for(False, None),  # non-guest branch, also the default
    ]
    # Every branch contributes a key
    assert all(len(keys) == 1 for keys in scenarios)
    # Distinct resolved values yield distinct keys
    assert len({keys[0] for keys in scenarios[:3]}) == 3
    # The default-resolving branches key identically (identical rendered SQL)
    # but differently from any set or null attribute
    assert scenarios[3] == scenarios[4]
    assert scenarios[3][0] not in {keys[0] for keys in scenarios[:3]}


def test_get_guest_user_attribute_without_attributes(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute returns default when guest user has no
    attributes.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user without attributes
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {"username": "test_guest"},
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()
    result = cache.get_guest_user_attribute("department", "default_dept")
    assert result == "default_dept"


def test_get_guest_user_attribute_empty_attributes(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute returns default when guest user has empty
    attributes.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with empty attributes
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {"username": "test_guest", "attributes": {}},
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()
    result = cache.get_guest_user_attribute("department", "default_dept")
    assert result == "default_dept"


def test_get_guest_user_attribute_null_attributes(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute returns default when guest user has null
    attributes.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with null attributes
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {"username": "test_guest", "attributes": None},
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()
    result = cache.get_guest_user_attribute("department", "default_dept")
    assert result == "default_dept"


def test_get_guest_user_attribute_cache_key_behavior(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute correctly handles cache key behavior.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with attributes
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {"department": "Engineering", "region": "US"},
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()
    # Mock the cache_key_wrapper method
    mock_cache_wrapper = mocker.Mock()
    cache.cache_key_wrapper = mock_cache_wrapper  # type: ignore

    # Test with add_to_cache_keys=True (default)
    result = cache.get_guest_user_attribute("department")
    assert result == "Engineering"
    mock_cache_wrapper.assert_called_once_with(
        'guest_user_attribute:department:"Engineering"'
    )

    # Reset mock
    mock_cache_wrapper.reset_mock()

    # A missing attribute resolving to the default is still keyed, so a guest
    # with the attribute set never shares a cache entry with one without it
    result = cache.get_guest_user_attribute("missing", "fallback")
    assert result == "fallback"
    mock_cache_wrapper.assert_called_once_with(
        'guest_user_attribute:missing:"fallback"'
    )

    # Reset mock
    mock_cache_wrapper.reset_mock()

    # Test with add_to_cache_keys=False
    result = cache.get_guest_user_attribute("region", add_to_cache_keys=False)
    assert result == "US"
    mock_cache_wrapper.assert_not_called()


def test_get_guest_user_attribute_none_value_cached(mocker: MockerFixture) -> None:
    """
    Test that None values are added to cache keys, so a guest whose attribute
    is null does not collide with a guest whose attribute is set.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with attributes including None value
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {"department": "Engineering", "nullable_field": None},
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()
    # Mock the cache_key_wrapper method
    mock_cache_wrapper = mocker.Mock()
    cache.cache_key_wrapper = mock_cache_wrapper  # type: ignore

    # Test None value gets keyed
    result = cache.get_guest_user_attribute("nullable_field")
    assert result is None
    mock_cache_wrapper.assert_called_once_with(
        "guest_user_attribute:nullable_field:null"
    )


def test_get_guest_user_attribute_various_data_types(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute handles various data types in attributes.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with various data types in attributes
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {
                "string_attr": "text_value",
                "int_attr": 42,
                "float_attr": 3.14,
                "bool_attr": True,
                "list_attr": ["item1", "item2"],
                "dict_attr": {"nested": "value"},
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()

    # Test different data types
    assert cache.get_guest_user_attribute("string_attr") == "text_value"
    assert cache.get_guest_user_attribute("int_attr") == 42
    assert cache.get_guest_user_attribute("float_attr") == 3.14
    assert cache.get_guest_user_attribute("bool_attr") is True
    assert cache.get_guest_user_attribute("list_attr") == ["item1", "item2"]
    assert cache.get_guest_user_attribute("dict_attr") == {"nested": "value"}


def test_guest_token_attributes_support(mocker: MockerFixture) -> None:
    """
    Test that guest tokens properly support the attributes field.
    """
    from typing import cast

    from superset.security.guest_token import (
        GuestToken,
        GuestTokenResourceType,
        GuestUser,
    )

    # Create a guest token with attributes
    guest_token_with_attributes = cast(
        GuestToken,
        {
            "user": {
                "username": "test_guest",
                "first_name": "Test",
                "last_name": "Guest",
                "attributes": {
                    "department": "Engineering",
                    "region": "US",
                    "role": "developer",
                    "team": "data-platform",
                    "clearance_level": "standard",
                },
            },
            "resources": [
                {"type": GuestTokenResourceType.DASHBOARD, "id": "test-dashboard-id"}
            ],
            "rls_rules": [],
            "iat": 1234567890,
            "exp": 1234567890 + 3600,
        },
    )

    mock_role = mocker.Mock()
    guest_user = GuestUser(token=guest_token_with_attributes, roles=[mock_role])

    # Verify guest user has access to the original token
    assert hasattr(guest_user, "guest_token")
    assert guest_user.guest_token == guest_token_with_attributes

    # Verify attributes are accessible through the token
    token_user = guest_user.guest_token["user"]
    assert "attributes" in token_user
    user_attributes = token_user["attributes"]
    assert user_attributes is not None
    assert user_attributes["department"] == "Engineering"
    assert user_attributes["region"] == "US"
    assert user_attributes["role"] == "developer"


def test_guest_token_without_attributes(mocker: MockerFixture) -> None:
    """
    Test that guest tokens work properly when no attributes are provided.
    """
    from typing import cast

    from superset.security.guest_token import (
        GuestToken,
        GuestTokenResourceType,
        GuestUser,
    )

    # Create a guest token without attributes
    guest_token_without_attributes = cast(
        GuestToken,
        {
            "user": {
                "username": "test_guest",
                "first_name": "Test",
                "last_name": "Guest",
            },
            "resources": [
                {"type": GuestTokenResourceType.DASHBOARD, "id": "test-dashboard-id"}
            ],
            "rls_rules": [],
            "iat": 1234567890,
            "exp": 1234567890 + 3600,
        },
    )

    mock_role = mocker.Mock()
    guest_user = GuestUser(token=guest_token_without_attributes, roles=[mock_role])

    # Verify guest user is created successfully
    assert hasattr(guest_user, "guest_token")
    assert guest_user.guest_token == guest_token_without_attributes

    # Verify attributes field is not present
    token_user = guest_user.guest_token["user"]
    assert "attributes" not in token_user


def test_guest_token_with_empty_attributes(mocker: MockerFixture) -> None:
    """
    Test that guest tokens handle empty attributes gracefully.
    """
    from typing import cast

    from superset.security.guest_token import (
        GuestToken,
        GuestTokenResourceType,
        GuestUser,
    )

    # Create a guest token with empty attributes
    guest_token_with_empty_attributes = cast(
        GuestToken,
        {
            "user": {
                "username": "test_guest",
                "first_name": "Test",
                "last_name": "Guest",
                "attributes": {},
            },
            "resources": [
                {"type": GuestTokenResourceType.DASHBOARD, "id": "test-dashboard-id"}
            ],
            "rls_rules": [],
            "iat": 1234567890,
            "exp": 1234567890 + 3600,
        },
    )

    mock_role = mocker.Mock()
    guest_user = GuestUser(token=guest_token_with_empty_attributes, roles=[mock_role])

    # Verify guest user is created successfully
    assert hasattr(guest_user, "guest_token")

    # Verify empty attributes are handled
    token_user = guest_user.guest_token["user"]
    assert "attributes" in token_user
    assert token_user["attributes"] == {}


def test_guest_token_with_null_attributes(mocker: MockerFixture) -> None:
    """
    Test that guest tokens handle null attributes gracefully.
    """
    from typing import cast

    from superset.security.guest_token import (
        GuestToken,
        GuestTokenResourceType,
        GuestUser,
    )

    # Create a guest token with null attributes
    guest_token_with_null_attributes = cast(
        GuestToken,
        {
            "user": {
                "username": "test_guest",
                "first_name": "Test",
                "last_name": "Guest",
                "attributes": None,
            },
            "resources": [
                {"type": GuestTokenResourceType.DASHBOARD, "id": "test-dashboard-id"}
            ],
            "rls_rules": [],
            "iat": 1234567890,
            "exp": 1234567890 + 3600,
        },
    )

    mock_role = mocker.Mock()
    guest_user = GuestUser(token=guest_token_with_null_attributes, roles=[mock_role])

    # Verify guest user is created successfully
    assert hasattr(guest_user, "guest_token")

    # Verify null attributes are handled
    token_user = guest_user.guest_token["user"]
    assert "attributes" in token_user
    assert token_user["attributes"] is None


def test_get_guest_user_attribute_integration(mocker: MockerFixture) -> None:
    """
    Integration test for get_guest_user_attribute with real GuestUser object.
    """
    from typing import cast

    from superset.security.guest_token import (
        GuestToken,
        GuestTokenResourceType,
        GuestUser,
    )

    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create a real GuestUser object with attributes
    guest_token_with_attributes = cast(
        GuestToken,
        {
            "user": {
                "username": "integration_test_user",
                "first_name": "Integration",
                "last_name": "Test",
                "attributes": {
                    "department": "Data Science",
                    "region": "EU",
                    "access_level": "premium",
                    "team_lead": True,
                    "projects": ["analytics", "ml-platform"],
                },
            },
            "resources": [
                {
                    "type": GuestTokenResourceType.DASHBOARD,
                    "id": "integration-test-dashboard",
                }
            ],
            "rls_rules": [],
            "iat": 1234567890,
            "exp": 1234567890 + 3600,
        },
    )

    mock_role = mocker.Mock()
    guest_user = GuestUser(token=guest_token_with_attributes, roles=[mock_role])
    mock_g.user = guest_user

    cache = ExtraCache()
    mock_cache_wrapper = mocker.Mock()
    cache.cache_key_wrapper = mock_cache_wrapper  # type: ignore

    # Test various attribute types
    assert cache.get_guest_user_attribute("department") == "Data Science"
    assert cache.get_guest_user_attribute("region") == "EU"
    assert cache.get_guest_user_attribute("access_level") == "premium"
    assert cache.get_guest_user_attribute("team_lead") is True
    assert cache.get_guest_user_attribute("projects") == ["analytics", "ml-platform"]

    # Test non-existing attribute with default
    assert cache.get_guest_user_attribute("non_existing", "default") == "default"

    # Test cache key behavior
    mock_cache_wrapper.assert_any_call('guest_user_attribute:department:"Data Science"')
    mock_cache_wrapper.assert_any_call('guest_user_attribute:region:"EU"')
    mock_cache_wrapper.assert_any_call('guest_user_attribute:access_level:"premium"')
    mock_cache_wrapper.assert_any_call("guest_user_attribute:team_lead:true")


def test_get_guest_user_attribute_json_value_types(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute properly handles all JSON-native types.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with attributes of various JSON-native types
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {
                "string_attr": "hello world",
                "int_attr": 42,
                "float_attr": 3.14159,
                "bool_true": True,
                "bool_false": False,
                "null_attr": None,
                "list_attr": [1, "two", 3.0, True, None],
                "dict_attr": {
                    "nested_string": "value",
                    "nested_int": 123,
                    "nested_bool": False,
                    "nested_list": ["a", "b", "c"],
                    "nested_dict": {"deep": "value"},
                },
                "empty_list": [],
                "empty_dict": {},
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()

    # Test string type
    result = cache.get_guest_user_attribute("string_attr")
    assert result == "hello world"
    assert isinstance(result, str)

    # Test integer type
    result = cache.get_guest_user_attribute("int_attr")
    assert result == 42
    assert isinstance(result, int)

    # Test float type
    result = cache.get_guest_user_attribute("float_attr")
    assert result == 3.14159
    assert isinstance(result, float)

    # Test boolean types
    result = cache.get_guest_user_attribute("bool_true")
    assert result is True
    assert isinstance(result, bool)

    result = cache.get_guest_user_attribute("bool_false")
    assert result is False
    assert isinstance(result, bool)

    # Test null/None type
    result = cache.get_guest_user_attribute("null_attr")
    assert result is None

    # Test list type
    result = cache.get_guest_user_attribute("list_attr")
    expected_list = [1, "two", 3.0, True, None]
    assert result == expected_list
    assert isinstance(result, list)

    # Test dict type
    result = cache.get_guest_user_attribute("dict_attr")
    expected_dict = {
        "nested_string": "value",
        "nested_int": 123,
        "nested_bool": False,
        "nested_list": ["a", "b", "c"],
        "nested_dict": {"deep": "value"},
    }
    assert result == expected_dict
    assert isinstance(result, dict)

    # Test empty collections
    result = cache.get_guest_user_attribute("empty_list")
    assert result == []
    assert isinstance(result, list)

    result = cache.get_guest_user_attribute("empty_dict")
    assert result == {}
    assert isinstance(result, dict)


def test_get_guest_user_attribute_json_value_defaults(mocker: MockerFixture) -> None:
    """
    Test that get_guest_user_attribute properly handles default values of all
    JSON-native types.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with empty attributes
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {},
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()

    # Test default string
    result = cache.get_guest_user_attribute("missing_attr", default="default_string")
    assert result == "default_string"
    assert isinstance(result, str)

    # Test default integer
    result = cache.get_guest_user_attribute("missing_attr", default=100)
    assert result == 100
    assert isinstance(result, int)

    # Test default float
    result = cache.get_guest_user_attribute("missing_attr", default=2.71)
    assert result == 2.71
    assert isinstance(result, float)

    # Test default boolean
    result = cache.get_guest_user_attribute("missing_attr", default=True)
    assert result is True
    assert isinstance(result, bool)

    result = cache.get_guest_user_attribute("missing_attr", default=False)
    assert result is False
    assert isinstance(result, bool)

    # Test default None
    result = cache.get_guest_user_attribute("missing_attr", default=None)
    assert result is None

    # Test default list - using JsonValue compatible types
    default_list: list[JsonValue] = ["default", "values"]
    result = cache.get_guest_user_attribute("missing_attr", default=default_list)
    assert result == default_list
    assert isinstance(result, list)

    # Test default dict - using JsonValue compatible types
    default_dict: dict[str, JsonValue] = {"key": "value", "nested": {"deep": "data"}}
    result = cache.get_guest_user_attribute("missing_attr", default=default_dict)
    assert result == default_dict
    assert isinstance(result, dict)

    # Test default empty collections
    empty_list: list[JsonValue] = []
    result = cache.get_guest_user_attribute("missing_attr", default=empty_list)
    assert result == []
    assert isinstance(result, list)

    empty_dict: dict[str, JsonValue] = {}
    result = cache.get_guest_user_attribute("missing_attr", default=empty_dict)
    assert result == {}
    assert isinstance(result, dict)


def test_get_guest_user_attribute_json_cache_key_serialization(
    mocker: MockerFixture,
) -> None:
    """
    Test that get_guest_user_attribute properly serializes different JSON types
    for cache keys.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with various attribute types
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {
                "string_attr": "test_string",
                "int_attr": 42,
                "float_attr": 3.14,
                "bool_attr": True,
                "list_attr": ["item1", "item2"],
                "dict_attr": {
                    "key2": "value2",
                    "key1": "value1",
                },  # Unsorted to test sort_keys
                "null_attr": None,
                "nested_dict": {"level1": {"level2": ["array", "items"]}},
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()
    mock_cache_wrapper = mocker.Mock()
    cache.cache_key_wrapper = mock_cache_wrapper  # type: ignore

    # Test string serialization
    cache.get_guest_user_attribute("string_attr")
    mock_cache_wrapper.assert_called_with(
        'guest_user_attribute:string_attr:"test_string"'
    )

    # Test integer serialization
    mock_cache_wrapper.reset_mock()
    cache.get_guest_user_attribute("int_attr")
    mock_cache_wrapper.assert_called_with("guest_user_attribute:int_attr:42")

    # Test float serialization
    mock_cache_wrapper.reset_mock()
    cache.get_guest_user_attribute("float_attr")
    mock_cache_wrapper.assert_called_with("guest_user_attribute:float_attr:3.14")

    # Test boolean serialization
    mock_cache_wrapper.reset_mock()
    cache.get_guest_user_attribute("bool_attr")
    mock_cache_wrapper.assert_called_with("guest_user_attribute:bool_attr:true")

    # Test list serialization
    mock_cache_wrapper.reset_mock()
    cache.get_guest_user_attribute("list_attr")
    mock_cache_wrapper.assert_called_with(
        'guest_user_attribute:list_attr:["item1", "item2"]'
    )

    # Test dict serialization (with sorted keys)
    mock_cache_wrapper.reset_mock()
    cache.get_guest_user_attribute("dict_attr")
    mock_cache_wrapper.assert_called_with(
        'guest_user_attribute:dict_attr:{"key1": "value1", "key2": "value2"}'
    )

    # Test None value serialization
    mock_cache_wrapper.reset_mock()
    cache.get_guest_user_attribute("null_attr")
    mock_cache_wrapper.assert_called_with("guest_user_attribute:null_attr:null")

    # Test nested dict serialization
    mock_cache_wrapper.reset_mock()
    cache.get_guest_user_attribute("nested_dict")
    expected_json = '{"level1": {"level2": ["array", "items"]}}'
    mock_cache_wrapper.assert_called_with(
        f"guest_user_attribute:nested_dict:{expected_json}"
    )


def test_get_guest_user_attribute_json_cache_key_consistency(
    mocker: MockerFixture,
) -> None:
    """
    Test that identical data structures produce identical cache keys regardless
    of order.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create two guest users with identical dict data but different key order
    guest_user1 = mocker.Mock()
    guest_user1.is_guest_user = True
    guest_user1.guest_token = {
        "user": {
            "username": "test_guest1",
            "attributes": {
                "config": {"theme": "dark", "notifications": True, "lang": "en"}
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }

    guest_user2 = mocker.Mock()
    guest_user2.is_guest_user = True
    guest_user2.guest_token = {
        "user": {
            "username": "test_guest2",
            "attributes": {
                "config": {
                    "lang": "en",
                    "theme": "dark",
                    "notifications": True,
                }  # Different order
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }

    cache = ExtraCache()
    mock_cache_wrapper = mocker.Mock()
    cache.cache_key_wrapper = mock_cache_wrapper  # type: ignore

    # Test first user
    mock_g.user = guest_user1
    cache.get_guest_user_attribute("config")
    first_call_args = mock_cache_wrapper.call_args[0][0]

    # Test second user
    mock_cache_wrapper.reset_mock()
    mock_g.user = guest_user2
    cache.get_guest_user_attribute("config")
    second_call_args = mock_cache_wrapper.call_args[0][0]

    # Both should produce the same cache key due to sort_keys=True
    assert first_call_args == second_call_args
    expected_json = '{"lang": "en", "notifications": true, "theme": "dark"}'
    assert first_call_args == f"guest_user_attribute:config:{expected_json}"


def test_get_guest_user_attribute_json_edge_cases(mocker: MockerFixture) -> None:
    """
    Test edge cases for JSON value handling in get_guest_user_attribute.
    """
    mocker.patch("superset.security_manager.is_guest_user", return_value=True)
    mock_g = mocker.patch("superset.jinja_context.g")

    # Create guest user with edge case attributes
    guest_user = mocker.Mock()
    guest_user.is_guest_user = True
    guest_user.guest_token = {
        "user": {
            "username": "test_guest",
            "attributes": {
                "zero_int": 0,
                "zero_float": 0.0,
                "false_bool": False,
                "empty_string": "",
                "whitespace_string": "   ",
                "special_chars": "Hello \"World\" with 'quotes' and \n newlines",
                "unicode_string": "Hello 🌍 World",
                "large_number": 9007199254740991,  # JavaScript MAX_SAFE_INTEGER
                "scientific_notation": 1.23e-4,
                "deeply_nested": {
                    "level1": {"level2": {"level3": {"level4": "deep_value"}}}
                },
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
    }
    mock_g.user = guest_user

    cache = ExtraCache()

    # Test zero values (should not be confused with falsy defaults)
    assert cache.get_guest_user_attribute("zero_int") == 0
    assert cache.get_guest_user_attribute("zero_float") == 0.0
    assert cache.get_guest_user_attribute("false_bool") is False

    # Test empty string (should not be confused with None)
    assert cache.get_guest_user_attribute("empty_string") == ""
    assert cache.get_guest_user_attribute("whitespace_string") == "   "

    # Test special characters
    result = cache.get_guest_user_attribute("special_chars")
    assert result == "Hello \"World\" with 'quotes' and \n newlines"

    # Test unicode
    result = cache.get_guest_user_attribute("unicode_string")
    assert result == "Hello 🌍 World"

    # Test large numbers
    result = cache.get_guest_user_attribute("large_number")
    assert result == 9007199254740991

    # Test scientific notation
    result = cache.get_guest_user_attribute("scientific_notation")
    assert result == 1.23e-4

    # Test deeply nested structure
    result = cache.get_guest_user_attribute("deeply_nested")
    expected = {"level1": {"level2": {"level3": {"level4": "deep_value"}}}}
    assert result == expected

    # Test accessing nested values works
    if isinstance(result, dict):
        level1 = result["level1"]
        if isinstance(level1, dict):
            level2 = level1["level2"]
            if isinstance(level2, dict):
                level3 = level2["level3"]
                if isinstance(level3, dict):
                    assert level3["level4"] == "deep_value"


def test_guest_token_serialization_with_attributes() -> None:
    """
    Test that guest tokens with attributes can be serialized/deserialized.
    """
    guest_token_data: dict[str, Any] = {
        "user": {
            "username": "test_user",
            "first_name": "Test",
            "last_name": "User",
            "attributes": {
                "department": "Engineering",
                "region": "US",
                "roles": ["admin", "user"],
                "metadata": {"team": "platform", "manager": "jane.doe"},
            },
        },
        "resources": [{"type": "dashboard", "id": "test-id"}],
        "rls_rules": [],
        "iat": 1234567890,
        "exp": 1234567890 + 3600,
    }

    # Test serialization
    serialized = json.dumps(guest_token_data)
    assert serialized is not None

    # Test deserialization
    deserialized = json.loads(serialized)
    assert deserialized["user"]["attributes"]["department"] == "Engineering"
    assert deserialized["user"]["attributes"]["region"] == "US"
    assert deserialized["user"]["attributes"]["roles"] == ["admin", "user"]
    assert deserialized["user"]["attributes"]["metadata"]["team"] == "platform"
    assert deserialized["user"]["attributes"]["metadata"]["manager"] == "jane.doe"


def test_get_rendered_sql_filter_values_index_error_on_empty_list() -> None:
    """
    A virtual dataset template that indexes into ``filter_values()`` (e.g.
    ``filter_values('col')[0]``) raises a Jinja ``UndefinedError`` when no
    dashboard filter is active for that column, since the call returns an
    empty list. ``get_rendered_sql`` must surface this with the dedicated
    "Virtual dataset template error" message rather than the generic
    "Error while rendering virtual dataset query" message used for other
    template errors.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    table = SqlaTable(
        database=database,
        schema=None,
        table_name="virtual_t",
        sql=(
            "SELECT col FROM t WHERE col = "
            """{{ "'" + filter_values('col')[0] + "'" }}"""
        ),
    )
    processor = get_template_processor(database, table)

    with pytest.raises(
        QueryObjectValidationError,
        match=r"Virtual dataset template error: list object has no element 0",
    ):
        table.get_rendered_sql(processor)


def test_where_in_duckdb_backslash_preserved() -> None:
    """
    Test that ``where_in`` leaves backslashes untouched on DuckDB, which the
    duckdb-engine dialect reports as ``name == "duckdb"`` while inheriting
    ``_backslash_escapes = True`` from the psycopg2 PostgreSQL dialect. A
    fresh instance built by ``Database.get_dialect()`` never runs the
    connection probe that PostgreSQL uses to correct the flag, so the
    normalizer must cover DuckDB explicitly; doubling the backslash would
    silently fail to match the original value.
    """
    pytest.importorskip("duckdb_engine")
    from duckdb_engine import Dialect as DuckDBDialect

    where_in = WhereInMacro(DuckDBDialect())
    assert where_in([r"C:\Users"]) == r"('C:\Users')"


@pytest.mark.parametrize(
    "template",
    [
        # Warehouse, metadata and viewer-dependent callables.
        "{{ presto.latest_partition('t') }}",
        "{{ presto.latest_sub_partition('t', ds='x') }}",
        "{% if presto.latest_partition %}x{% endif %}",
        "{{ dataset(1) }}",
        "{{ metric('m') }}",
        "{{ current_username() }}",
        "{{ current_user_id() }}",
        "{{ get_time_filter('ds') }}",
        "{{ addon() }}",
        # Any use of a stub, not only a call.
        "{{ current_username }}",
        "{{ current_username ~ '' }}",
        "{% for x in current_username %}{% endfor %}",
        "{{ current_username == 1 }}",
        "{% if current_username %}x{% endif %}",
        "{{ current_username | length }}",
        "{{ current_username.__name__ }}",
        # Non-deterministic built-ins could render differently at execution.
        "{{ ['a', 'b'] | random }}",
        "{{ lipsum(1) }}",
        "{{ 'a' | custom_probe }}",
        "{{ 'a' is custom_test }}",
        # Tests and filters can inspect a stub without using it.
        "{% if presto is mapping %}x{% endif %}",
        "{% if presto is not sameas trino %}x{% endif %}",
        "{% if current_username is callable %}x{% endif %}",
        "{% if current_username is defined %}x{% endif %}",
        "{{ current_username | default('x') }}",
        "{% if addon_value is not callable %}x{% endif %}",
        # Existing attributes, whose sandbox undefined names the real type.
        "{{ current_user_id.__class__ }}",
        "{{ current_user_id.__doc__ }}",
        "{% if 'partial' in (current_user_id.__class__|string) %}x{% endif %}",
        "{% if 'dict' in (presto.__class__|string) %}x{% endif %}",
        # The engine namespace persists across execution renders.
        "{{ presto.update({'x': 1}) }}",
        "{% if presto.seen is defined %}x{% endif %}",
    ],
)
def test_render_for_discovery_stubs_macros(
    mocker: MockerFixture, template: str
) -> None:
    """Discovery rendering never runs a macro; using one makes it opaque."""
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    probe = mocker.MagicMock(return_value="1")
    mocker.patch(
        "superset.jinja_context.context_addons",
        return_value={"addon": probe, "addon_value": datetime(2020, 1, 1)},
    )
    mocker.patch.object(PrestoTemplateProcessor, "latest_partitions", probe)
    mocker.patch.object(PrestoTemplateProcessor, "latest_sub_partition", probe)
    processor = TrinoTemplateProcessor(database)
    processor.env.filters["custom_probe"] = probe
    processor.env.tests["custom_test"] = probe
    with pytest.raises(OpaqueTemplateError):
        processor.render_for_discovery(template)
    probe.assert_not_called()


def test_render_for_discovery_matches_execution_for_data() -> None:
    """Plain parameters, built-ins and structure render exactly as execution."""
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = PrestoTemplateProcessor(
        database,
        p="(FROM t) + LENGTH('",
        q=[1],
        d={"k": "v"},
        s={"a"},
        r="')",
    )
    template = (
        "{{ p ~ q ~ r }}|{{ p + q|string + r }}|{{ d.k|upper }}|{{ d['k'] }}"
        "|{{ q|join(',') }}|{{ s|first }}|{% set x = namespace(v=1) %}{{ x.v }}"
        "|{% for i in range(2) %}{{ i }}{% endfor %}|{{ q is sequence }}"
        "|{{ ['a']|map('upper')|join }}"
        "|{{ q|where_in }}|{{ ''|to_datetime }}|{{ missing }}"
    )
    rendered = processor.render_for_discovery(template)
    assert rendered == processor.process_template(template)
    assert rendered.startswith("(FROM t) + LENGTH('[1]')|")


@pytest.mark.parametrize(
    "template",
    [
        # The clock could differ between discovery and execution renders.
        "{% if ('2020-01-01 00:00:00'|to_datetime).now().second % 2 %}1"
        "{% else %}(SELECT MAX(col1) FROM physical){% endif %}",
        "{{ ('2020-01-01 00:00:00'|to_datetime).today() }}",
        "{{ ('2020-01-01 00:00:00'|to_datetime).utcnow() }}",
        "{{ ('2020-01-01 00:00:00'|to_datetime).date().today() }}",
        "{{ ('2020-01-01 00:00:00'|to_datetime).min.now() }}",
        "{{ '2020-01-01 00:00:00'|to_datetime }}",
        "{% if '2020-01-01 00:00:00'|to_datetime %}x{% endif %}",
    ],
)
def test_render_for_discovery_stubs_to_datetime_results(template: str) -> None:
    """A ``to_datetime`` result exposes clock methods, so discovery stubs it."""
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = JinjaTemplateProcessor(database)
    with pytest.raises(OpaqueTemplateError):
        processor.render_for_discovery(template)


def test_render_for_discovery_runs_request_filter_readers(
    mocker: MockerFixture,
) -> None:
    """Request-only readers stay live, so FROM removal state is discoverable."""
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    form_data = {
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "comparator": "foo",
                "expressionType": "SIMPLE",
                "operator": "in",
                "subject": "name",
            }
        ],
        "url_params": {"p": "bar"},
    }
    mocker.patch("superset.views.utils.get_form_data", return_value=(form_data, None))
    removed: list[str] = []
    processor = JinjaTemplateProcessor(database, removed_filters=removed)
    template = (
        "{{ filter_values('name', remove_filter=True) }}"
        "{{ get_filters('name')[0].op }}{{ url_param('p') }}"
        "{{ cache_key_wrapper('k') }}"
    )
    with current_app.test_request_context():
        assert processor.render_for_discovery(template) == "['foo']INbark"
    assert removed == ["name"]


def test_render_for_discovery_custom_processors(mocker: MockerFixture) -> None:
    """Processors whose rendering is unknown are opaque; no-op ones are exact."""
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")

    class CustomProcessor(JinjaTemplateProcessor):
        def process_template(self, sql: str, /, **kwargs: Any) -> str:
            return sql.replace("$X", "(SELECT 1 FROM t)")

    class CustomNoOp(NoOpTemplateProcessor):
        def process_template(self, sql: str, /, **kwargs: Any) -> str:
            return sql.replace("$X", "(SELECT 1 FROM t)")

    for processor_class in (CustomProcessor, CustomNoOp):
        with pytest.raises(OpaqueTemplateError):
            processor_class(database).render_for_discovery("$X")
    assert (
        NoOpTemplateProcessor(database).render_for_discovery("{{ $X }}") == "{{ $X }}"
    )

    processor = JinjaTemplateProcessor(database)
    processor.env.finalize = str
    with pytest.raises(OpaqueTemplateError):
        processor.render_for_discovery("1")
    processor = JinjaTemplateProcessor(database)
    processor.env.add_extension("jinja2.ext.do")
    with pytest.raises(OpaqueTemplateError):
        processor.render_for_discovery("1")
    # Unknown context values and globals are stubbed rather than evaluated.
    processor = JinjaTemplateProcessor(database)
    processor.env.globals["probe"] = mocker.MagicMock()
    with pytest.raises(OpaqueTemplateError):
        processor.render_for_discovery("{{ probe() }}")
    processor = JinjaTemplateProcessor(database, value=datetime(2020, 1, 1))
    mocker.patch(
        "superset.jinja_context.validate_template_context",
        side_effect=lambda engine, context: context,
    )
    with pytest.raises(OpaqueTemplateError):
        processor.render_for_discovery("{{ value.now() }}")


def test_i18n_macro_adds_an_extra_cache_key(mocker: MockerFixture) -> None:
    """A locale-dependent macro must vary the query cache key.

    Without this, a viewer in one locale can populate a cached result holding
    their translated SQL that a viewer in another locale then receives.
    """
    mocker.patch(
        "superset.jinja_context.i18n_macro",
        side_effect=lambda text: "Ventes" if text == "Sales" else text,
    )
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    extra_cache_keys: list[Any] = []
    processor = get_template_processor(database, extra_cache_keys=extra_cache_keys)

    assert processor.process_template("{{ i18n('Sales') }}") == "Ventes"
    assert extra_cache_keys == ["Ventes"]


def test_i18n_macro_is_detected_as_cache_relevant() -> None:
    """``ExtraCache.regex`` gates whether a query collects extra cache keys."""
    assert ExtraCache.regex.search("SELECT '{{ i18n('Sales') }}'")


def test_jinja_context_addon_keeps_the_i18n_name(mocker: MockerFixture) -> None:
    """A deployment that already bound ``i18n`` keeps its own function.

    The macro is new, so an addon of the same name predates it and must not be
    silently replaced on upgrade.
    """
    mocker.patch(
        "superset.jinja_context.context_addons",
        return_value={"i18n": lambda text: f"addon:{text}"},
    )
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)

    assert processor.process_template("{{ i18n('Sales') }}") == "addon:Sales"


def test_template_param_does_not_unbind_the_i18n_macro(mocker: MockerFixture) -> None:
    """A dataset template_param must not displace a core macro.

    ``template_params`` are merged into the same context dict before the macros
    are registered, so guarding on the whole context would leave a non-callable
    bound to the name and break ``{{ i18n(...) }}`` for that query.
    """
    mocker.patch(
        "superset.jinja_context.i18n_macro",
        side_effect=lambda text: f"translated:{text}",
    )
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)
    processor.set_context(i18n="a template param, not a function")

    assert processor.process_template("{{ i18n('Sales') }}") == "translated:Sales"


def _time_scope_request_body() -> dict[str, Any]:
    """A chart data request body: the chart's form data sits next to its queries."""
    return {
        "datasource": {"id": 1, "type": "table"},
        "queries": [
            {
                "columns": [
                    {"columnType": "BASE_AXIS", "sqlExpression": "ds", "label": "ds"}
                ],
                "filters": [
                    {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"},
                    {
                        "col": "created_at",
                        "op": "TEMPORAL_RANGE",
                        "val": "2000-01-01 : 2001-01-01",
                    },
                ],
                "time_range": "2004-01-01 : 2005-01-01",
            }
        ],
        "form_data": {
            "x_axis": "ds",
            "extra_form_data": {"time_range": "2004-01-01 : 2005-01-01"},
        },
    }


def _time_scope_table() -> tuple[Database, SqlaTable]:
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    columns = [
        TableColumn(column_name=name, is_dttm=1, type="TIMESTAMP")
        for name in ("ds", "created_at")
    ]
    table = SqlaTable(
        table_name="my_dataset", columns=columns, main_dttm_col="ds", database=database
    )
    return database, table


def test_get_time_filter_returns_the_range_the_query_applies() -> None:
    """M35: the macro returns the range the query applies to each column."""
    database, table = _time_scope_table()
    with current_app.test_request_context(json=_time_scope_request_body()):
        cache = ExtraCache(database=database, table=table)
        assert cache.get_time_filter("created_at").time_range == (
            "2000-01-01 : 2001-01-01"
        )
        assert cache.get_time_filter("ds").time_range == "2004-01-01 : 2005-01-01"
        assert [
            (flt["col"], flt["val"]) for flt in cache.get_filters("created_at")
        ] == [("created_at", "2000-01-01 : 2001-01-01")]


def test_get_time_filter_in_an_async_worker_returns_the_applied_range() -> None:
    """M35, async: the query context stored on ``g`` carries the chart's form data."""
    database, table = _time_scope_table()
    with current_app.app_context():
        g.form_data = _time_scope_request_body()
        cache = ExtraCache(database=database, table=table)
        assert cache.get_time_filter("created_at").time_range == (
            "2000-01-01 : 2001-01-01"
        )


def _samples_g_form_data() -> dict[str, Any]:
    """What the samples endpoint exposes on ``g``: the processed drill query."""
    body = _time_scope_request_body()
    return {
        "datasource": body["datasource"],
        "queries": [{**body["queries"][0], "columns": [], "metrics": []}],
        "form_data": body["form_data"],
        "result_type": "drill_detail",
    }


def test_get_time_filter_in_a_form_posted_export_returns_the_applied_range() -> None:
    """CSV/XLSX exports post the request as form data: the macro reads it too."""
    database, table = _time_scope_table()
    with current_app.test_request_context(
        method="POST", data={"form_data": json.dumps(_time_scope_request_body())}
    ):
        cache = ExtraCache(database=database, table=table)
        assert cache.get_time_filter("created_at").time_range == (
            "2000-01-01 : 2001-01-01"
        )


def test_get_time_filter_in_a_drill_returns_the_applied_range() -> None:
    """Drill to Detail: the samples body has no chart form data, ``g`` does."""
    database, table = _time_scope_table()
    body = _time_scope_request_body()
    samples_payload = {
        **body["form_data"],
        "time_range": body["queries"][0]["time_range"],
        "filters": body["queries"][0]["filters"],
    }
    with current_app.test_request_context(method="POST", json=samples_payload):
        g.form_data = _samples_g_form_data()
        cache = ExtraCache(database=database, table=table)
        assert cache.get_time_filter("created_at").time_range == (
            "2000-01-01 : 2001-01-01"
        )


def test_get_time_filter_for_a_saved_chart_in_dashboard_context() -> None:
    """A saved chart read with a dashboard context exposes its query on ``g``."""
    database, table = _time_scope_table()
    with current_app.test_request_context(method="GET"):
        g.form_data = _time_scope_request_body()
        cache = ExtraCache(database=database, table=table)
        assert cache.get_time_filter("created_at").time_range == (
            "2000-01-01 : 2001-01-01"
        )


def _request_without_an_axis_filter() -> dict[str, Any]:
    """A chart with a ds x-axis and no ds filter: the factory inserts one."""
    body = _time_scope_request_body()
    body["queries"][0]["filters"] = body["queries"][0]["filters"][1:]
    return body


@contextmanager
def _chart_data_request(shape: str, body: dict[str, Any]) -> Iterator[None]:
    """Expose a chart data request as a JSON body, a form post or on ``g``."""
    if shape == "json":
        with current_app.test_request_context(method="POST", json=body):
            yield
    elif shape == "form":
        with current_app.test_request_context(
            method="POST", data={"form_data": json.dumps(body)}
        ):
            yield
    else:
        with current_app.app_context():
            g.form_data = body
            yield


@pytest.mark.parametrize("shape", ["json", "form", "async"])
@pytest.mark.parametrize("remove_filter", [False, True])
def test_time_macros_see_the_x_axis_filter_the_factory_inserts(
    shape: str, remove_filter: bool
) -> None:
    """The macros find the x-axis filter the query adds, and can remove it.

    For a chart with a ds x-axis and no ds filter, the query context factory
    adds a ds filter carrying the dashboard range; the macros see it as well,
    so ``remove_filter`` keeps it out of the outer query.
    """
    database, table = _time_scope_table()
    with _chart_data_request(shape, _request_without_an_axis_filter()):
        cache = ExtraCache(database=database, table=table)
        assert (
            cache.get_time_filter("ds", remove_filter=remove_filter).time_range
            == "2004-01-01 : 2005-01-01"
        )
        assert cache.removed_filters == (["ds"] if remove_filter else [])
        assert cache.applied_filters == ["ds"]
        assert [
            (flt["col"], flt["op"], flt["val"])
            for flt in cache.get_filters("ds", remove_filter=remove_filter)
        ] == [("ds", "TEMPORAL_RANGE", "2004-01-01 : 2005-01-01")]
        # The chart's other filter keeps its own range.
        assert cache.get_time_filter("created_at").time_range == (
            "2000-01-01 : 2001-01-01"
        )


def _replayed_legacy_request() -> dict[str, Any]:
    """A saved legacy chart's query replayed as stored: no x-axis, no granularity.

    Its time column is only in the chart's form data, as ``granularity_sqla``.
    """
    return {
        "datasource": {"id": 1, "type": "table"},
        "queries": [
            {
                "is_timeseries": True,
                "filters": [
                    {
                        "col": "created_at",
                        "op": "TEMPORAL_RANGE",
                        "val": "2000-01-01 : 2001-01-01",
                    },
                ],
                "time_range": "2004-01-01 : 2005-01-01",
            }
        ],
        "form_data": {
            "granularity_sqla": "ds",
            "extra_form_data": {"time_range": "2004-01-01 : 2005-01-01"},
        },
    }


@pytest.mark.parametrize("shape", ["json", "form", "async"])
def test_time_macros_follow_a_replayed_legacy_time_column(shape: str) -> None:
    """The macros read a legacy chart's time column from its form data.

    The query context factory takes it from there for a replayed timeseries
    query without a granularity, so the range lands on ds and created_at
    keeps its saved range; the macros return the same ranges.
    """
    database, table = _time_scope_table()
    with _chart_data_request(shape, _replayed_legacy_request()):
        cache = ExtraCache(database=database, table=table)
        assert cache.get_time_filter("created_at").time_range == (
            "2000-01-01 : 2001-01-01"
        )
        assert cache.get_time_filter("ds").time_range == "2004-01-01 : 2005-01-01"


def test_get_time_filter_follows_a_dashboard_time_column_override() -> None:
    """The time filter the override replaces is no longer the chart's own range."""
    database, table = _time_scope_table()
    body: dict[str, Any] = {
        "datasource": {"id": 1, "type": "table"},
        "queries": [
            {
                "filters": [
                    {
                        "col": "created_at",
                        "op": "TEMPORAL_RANGE",
                        "val": "2000-01-01 : 2001-01-01",
                    }
                ],
                "granularity": "ds",
                "time_range": "2004-01-01 : 2005-01-01",
            }
        ],
        "form_data": {
            "viz_type": "table",
            "extra_form_data": {
                "time_range": "2004-01-01 : 2005-01-01",
                "granularity_sqla": "ds",
            },
        },
    }
    with current_app.test_request_context(json=body):
        cache = ExtraCache(database=database, table=table)
        # The query drops the created_at filter and bounds ds instead.
        assert cache.get_time_filter("created_at").time_range == (
            "2004-01-01 : 2005-01-01"
        )


@pytest.mark.parametrize(
    "template, method, table",
    [
        (
            "{{ presto.latest_partition('t') }}",
            "latest_partition",
            Table("t", "selected", "warehouse"),
        ),
        (
            "{{ presto.latest_partitions('t') }}",
            "latest_partition",
            Table("t", "selected", "warehouse"),
        ),
        (
            "{{ presto.latest_sub_partition('t', ds='x') }}",
            "latest_sub_partition",
            Table("t", "selected", "warehouse"),
        ),
        (
            "{{ presto.latest_partition('other.t') }}",
            "latest_partition",
            Table("t", "other", "warehouse"),
        ),
        (
            "{{ presto.latest_partition('other. \"t\" ') }}",
            "latest_partition",
            Table("t", "other", "warehouse"),
        ),
        (
            "{{ presto.latest_sub_partition(' other .`t`', ds='x') }}",
            "latest_sub_partition",
            Table("t", "other", "warehouse"),
        ),
    ],
)
def test_partition_macros_read_the_default_location(
    mocker: MockerFixture, template: str, method: str, table: Table
) -> None:
    """
    Partition macros resolve a table name against the catalog and schema set
    with ``set_default_location``, not the connection's default schema.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.latest_partition.return_value = (["ds"], ["2024-01-01"])
    database.db_engine_spec.latest_sub_partition.return_value = "2024-01-01"
    processor = PrestoTemplateProcessor(database)
    processor.set_default_location("warehouse", "selected")

    processor.process_template(template)

    getattr(database.db_engine_spec, method).assert_called_once()
    assert getattr(database.db_engine_spec, method).call_args.kwargs["table"] == table


@pytest.mark.parametrize("engine", ["presto", "hive", "spark", "trino"])
def test_partition_macros_take_schema_and_table_only(
    mocker: MockerFixture, engine: str
) -> None:
    """
    A partition macro takes ``schema.table`` or ``table``; a name with a
    catalog is refused before any partition lookup.
    """
    from superset.jinja_context import (
        HiveTemplateProcessor,
        SparkTemplateProcessor,
        TrinoTemplateProcessor,
    )

    processors = {
        "presto": PrestoTemplateProcessor,
        "hive": HiveTemplateProcessor,
        "spark": SparkTemplateProcessor,
        "trino": TrinoTemplateProcessor,
    }
    database = mocker.MagicMock()
    processor = processors[engine](database)

    with pytest.raises(SupersetTemplateException):
        processor.process_template(
            "{{ " + engine + ".latest_partition('lake.other.t') }}"
        )

    database.db_engine_spec.latest_partition.assert_not_called()


def test_partition_macros_read_the_query_location(mocker: MockerFixture) -> None:
    """A SQL Lab query's catalog and schema are the default location."""
    database = mocker.MagicMock()
    database.db_engine_spec.latest_partition.return_value = (["ds"], ["2024-01-01"])
    query = mocker.MagicMock(catalog="warehouse", schema="selected")
    processor = PrestoTemplateProcessor(database, query)

    processor.process_template("{{ presto.latest_partition('t') }}")

    assert database.db_engine_spec.latest_partition.call_args.kwargs["table"] == Table(
        "t", "selected", "warehouse"
    )


def test_partition_macros_read_the_dataset_location(mocker: MockerFixture) -> None:
    """
    A dataset's catalog and schema are the default location, since its query
    runs there.
    """
    database = mocker.MagicMock()
    database.db_engine_spec.latest_partition.return_value = (["ds"], ["2024-01-01"])
    table = SqlaTable(table_name="dataset", catalog="warehouse", schema="selected")
    processor = PrestoTemplateProcessor(database, None, table)

    processor.process_template("{{ presto.latest_partition('t') }}")

    assert database.db_engine_spec.latest_partition.call_args.kwargs["table"] == Table(
        "t", "selected", "warehouse"
    )


def _assert_template_param_rendered(processor: Any, name: str) -> None:
    """
    The template param reaches the context and renders. Jinja binds ``self``
    to the template itself, so that name is only checked in the context.
    """
    assert processor._context[name] == "value"
    if name != "self":
        assert processor.process_template(f"{{{{ {name} }}}}") == "value"


@pytest.mark.parametrize("name", ["database", "table", "query", "self"])
def test_get_template_processor_accepts_any_template_param_name(name: str) -> None:
    """
    Keyword arguments to ``get_template_processor`` are template variables, so
    one named like an internal argument renders instead of colliding with it.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="my_table", schema="my_schema", database=database)

    processor = get_template_processor(database, table, None, **{name: "value"})

    _assert_template_param_rendered(processor, name)
    assert processor._database is database
    assert processor._table is table


@pytest.mark.parametrize("name", ["database", "table", "query", "self"])
def test_template_processor_init_accepts_any_template_param_name(name: str) -> None:
    """
    ``BaseTemplateProcessor.__init__`` takes its internal arguments
    positionally, so a template variable of any name lands in the context.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")

    params: dict[str, Any] = {name: "value"}
    processor = JinjaTemplateProcessor(database, **params)

    _assert_template_param_rendered(processor, name)
    assert processor._database is database


@pytest.mark.parametrize("name", ["database", "table", "query", "self"])
def test_dataset_get_template_processor_accepts_any_template_param_name(
    name: str,
) -> None:
    """
    ``SqlaTable.get_template_processor`` forwards a template variable of any
    name to the processor without colliding with its own arguments.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    table = SqlaTable(table_name="my_table", schema="my_schema", database=database)

    processor = table.get_template_processor(**{name: "value"})

    _assert_template_param_rendered(processor, name)
    assert processor._table is table


@pytest.mark.parametrize(
    "template, exception_type",
    [
        ("{{ " + "(" * 200 + "1" + ")" * 200 + " }}", "RecursionError"),
        ("{{ " + "abs(" * 200 + "1" + ")" * 200 + " }}", "RecursionError"),
        ("{% if true %}" * 200 + "x" + "{% endif %}" * 200, "IndentationError"),
        ("{% for i in [1] %}" * 60 + "x" + "{% endfor %}" * 60, "SyntaxError"),
    ],
    ids=["parentheses", "macro calls", "if blocks", "for blocks"],
)
def test_process_template_nested_too_deeply(template: str, exception_type: str) -> None:
    """
    A template nested too deeply to parse or compile is the template's error,
    not a failure of the template engine, and its message names the type of
    the exception the nesting raised.
    """
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)

    with pytest.raises(SupersetTemplateException) as excinfo:
        processor.process_template(template)

    assert not isinstance(excinfo.value, SupersetTemplateEngineException)
    assert excinfo.value.message == (
        f"Jinja2 template error ({exception_type}): "
        "The template is nested too deeply to be processed"
    )


def test_process_template_nesting_within_limits() -> None:
    """Nesting the parser and the compiler can take still renders."""
    database = Database(id=1, database_name="my_database", sqlalchemy_uri="sqlite://")
    processor = get_template_processor(database)

    assert processor.process_template("{{ " + "(" * 20 + "1" + ")" * 20 + " }}") == "1"
    assert (
        processor.process_template("{% if true %}" * 15 + "x" + "{% endif %}" * 15)
        == "x"
    )
