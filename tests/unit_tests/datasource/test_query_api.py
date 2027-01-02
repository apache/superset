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

"""Unit tests for the datasource query endpoint's schema and wiring."""

from typing import Any

import numpy as np
import pandas as pd
import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture

from superset.common.chart_data import ChartDataResultFormat


@pytest.fixture
def schema():
    from superset.datasource.schemas import DatasourceQuerySchema

    return DatasourceQuerySchema()


def test_defaults_to_json_result_format(schema) -> None:
    """JSON is the primary contract; Arrow is an explicit opt-in."""
    loaded = schema.load({"metrics": ["count"]})

    assert loaded["result_format"] == ChartDataResultFormat.JSON
    assert loaded["offset"] == 0
    assert loaded["order"] == []
    assert loaded["use_cache"] is True
    assert loaded["force"] is False


def test_accepts_arrow_result_format(schema) -> None:
    loaded = schema.load({"metrics": ["count"], "result_format": "arrow"})

    assert loaded["result_format"] == ChartDataResultFormat.ARROW


def test_accepts_adhoc_metric_objects(schema) -> None:
    """metrics is Raw because Metric is `AdhocMetric | str`."""
    adhoc = {
        "expressionType": "SQL",
        "sqlExpression": "SUM(a)/SUM(b)",
        "label": "Ratio",
    }
    assert schema.load({"metrics": [adhoc]})["metrics"] == [adhoc]


def test_rejects_empty_request(schema) -> None:
    """A query with neither metrics nor dimensions has nothing to select."""
    with pytest.raises(ValidationError, match="at least one metric or dimension"):
        schema.load({})


def test_time_grain_accepted_without_explicit_axis(schema) -> None:
    """The schema cannot know which dimensions are temporal, so grain
    resolution is validated in the API against the datasource's columns."""
    assert schema.load({"metrics": ["count"], "time_grain": "P1D"})["time_grain"] == (
        "P1D"
    )
    loaded = schema.load(
        {"metrics": ["count"], "dimensions": ["ds"], "time_grain": "P1M"}
    )
    assert loaded["time_grain"] == "P1M"


def test_rejects_limit_above_cap(schema) -> None:
    with pytest.raises(ValidationError):
        schema.load({"metrics": ["count"], "limit": 500_000})


def test_rejects_negative_offset(schema) -> None:
    with pytest.raises(ValidationError):
        schema.load({"metrics": ["count"], "offset": -1})


def test_order_carries_per_column_direction(schema) -> None:
    """Mirrors SemanticQuery's OrderTuple rather than one flag for all columns."""
    loaded = schema.load(
        {
            "metrics": ["count"],
            "order": [{"column": "count"}, {"column": "region", "descending": False}],
        }
    )

    assert loaded["order"] == [
        {"column": "count", "descending": True},
        {"column": "region", "descending": False},
    ]


def test_order_requires_a_column(schema) -> None:
    with pytest.raises(ValidationError):
        schema.load({"metrics": ["count"], "order": [{"descending": True}]})


def test_rejects_unknown_filter_operator(schema) -> None:
    """Filters reuse ChartDataFilterSchema, which validates against
    FilterOperator."""
    with pytest.raises(ValidationError):
        schema.load(
            {"metrics": ["count"], "filters": [{"col": "a", "op": "NOPE", "val": 1}]}
        )


def test_accepts_ilike_operator(schema) -> None:
    """ILIKE is a valid wire operator and now reaches semantic views too."""
    loaded = schema.load(
        {"metrics": ["count"], "filters": [{"col": "a", "op": "ILIKE", "val": "%x%"}]}
    )
    assert loaded["filters"][0]["op"] == "ILIKE"


def test_query_routes_registered(app) -> None:
    rules = {
        rule.rule
        for rule in app.url_map.iter_rules()
        if "/api/v1/datasource" in rule.rule
    }

    assert "/api/v1/datasource/<datasource_type>/<int:datasource_id>/query" in rules
    assert "/api/v1/datasource/<datasource_type>/<int:datasource_id>" in rules


def test_both_new_routes_share_can_query(app) -> None:
    """Sharing can_query keeps the metadata route off can_get, which
    PUBLIC_ROLE_PERMISSIONS already grants for chart rendering."""
    from superset.datasource.api import DatasourceRestApi

    assert DatasourceRestApi.method_permission_name["query"] == "query"
    assert DatasourceRestApi.method_permission_name["datasource_info"] == "query"


def test_can_query_is_gamma_readable(app) -> None:
    """Without this, Datasource being in GAMMA_READ_ONLY_MODEL_VIEWS makes
    _is_alpha_only withhold can_query from Gamma."""
    from superset.security.manager import SupersetSecurityManager

    assert "can_query" in SupersetSecurityManager.READ_ONLY_PERMISSION
    assert "Datasource" in SupersetSecurityManager.GAMMA_READ_ONLY_MODEL_VIEWS


def test_arrow_is_not_export_gated() -> None:
    """Arrow is a programmatic transport, not a human file export, so it stays
    out of table_like() and its can_export_data / can_csv gate."""
    assert ChartDataResultFormat.ARROW not in ChartDataResultFormat.table_like()


def test_arrow_serializer_round_trips() -> None:
    import pyarrow as pa

    from superset.common.query_context_processor import QueryContextProcessor

    df = pd.DataFrame({"region": ["EMEA", "APAC"], "sales": [10, 20]})
    payload = QueryContextProcessor._to_arrow_ipc(df)

    assert isinstance(payload, bytes)
    restored = pa.ipc.open_stream(payload).read_all().to_pandas()
    pd.testing.assert_frame_equal(restored, df)


@pytest.mark.parametrize("scalar", [int, np.int64], ids=["python-int", "numpy-int64"])
def test_to_arrow_ipc_object_big_integers_int64(scalar: type) -> None:
    """Nullable integers kept as exact objects serialize as int64 across the
    signed range, with nulls preserved."""
    import pyarrow as pa

    from superset.common.query_context_processor import QueryContextProcessor

    values = [2**63 - 1, None, -(2**63), 2**53 + 1, 7]
    frame = pd.DataFrame(
        {
            "value": pd.Series(
                [None if v is None else scalar(v) for v in values], dtype=object
            )
        }
    )

    table = pa.ipc.open_stream(QueryContextProcessor._to_arrow_ipc(frame)).read_all()

    assert table.schema.field("value").type == pa.int64()
    assert table.column("value").to_pylist() == values


def test_chart_data_schema_rejects_arrow() -> None:
    """`ARROW` lives on the shared enum so `get_data` can serialize it, but
    `_send_chart_response` has no Arrow branch — accepting it on chart/data
    would execute the query and only then fail with "Unsupported result_format".
    """
    from superset.charts.schemas import ChartDataQueryContextSchema

    field = ChartDataQueryContextSchema().fields["result_format"]

    with pytest.raises(ValidationError) as excinfo:
        field.deserialize("arrow")
    assert "arrow" in str(excinfo.value)
    assert "/api/v1/datasource/" in str(excinfo.value)

    # Its own formats are unaffected.
    for fmt in ("json", "csv", "xlsx"):
        assert field.deserialize(fmt) == ChartDataResultFormat(fmt)


def test_rejects_cache_timeout_below_disabled_sentinel(schema) -> None:
    """-1 is CACHE_DISABLED_TIMEOUT; below that is meaningless and would reach
    the cache backend as an arbitrary negative timeout."""
    assert (
        schema.load({"metrics": ["count"], "cache_timeout": -1})["cache_timeout"] == -1
    )
    assert (
        schema.load({"metrics": ["count"], "cache_timeout": 300})["cache_timeout"]
        == 300
    )

    with pytest.raises(ValidationError):
        schema.load({"metrics": ["count"], "cache_timeout": -2})


def test_rejects_unsupported_result_formats(schema) -> None:
    for fmt in ("csv", "xlsx"):
        with pytest.raises(ValidationError):
            schema.load({"metrics": ["count"], "result_format": fmt})


def test_semantic_views_advertise_only_mapper_supported_operators() -> None:
    from superset.semantic_layers.mapper import SUPPORTED_FILTER_OPERATORS
    from superset.utils.core import FilterOperator

    assert SUPPORTED_FILTER_OPERATORS < {op.value for op in FilterOperator}
    assert FilterOperator.TEMPORAL_RANGE.value in SUPPORTED_FILTER_OPERATORS
    assert FilterOperator.CONTAINS_ANY.value not in SUPPORTED_FILTER_OPERATORS


def test_offset_rejected_when_engine_cannot_paginate(app) -> None:
    from unittest.mock import MagicMock, patch

    from superset.datasource.api import DatasourceRestApi

    resolved = MagicMock()
    resolved.explorable.database.db_engine_spec.supports_offset = False
    resolved.explorable.database.db_engine_spec.engine = "elasticsearch"
    payload: dict[str, Any] = {
        "offset": 10,
        "time_grain": None,
        "time_column": None,
        "dimensions": [],
    }

    api = DatasourceRestApi()
    with patch.object(api, "response_400", side_effect=AssertionError("rejected")) as m:
        with pytest.raises(AssertionError):
            api._execute_and_respond(resolved, payload)
    assert "offset" in m.call_args.kwargs["message"]


def test_rejects_unsupported_time_grain(app) -> None:
    """A grain the engine cannot express reaches get_timestamp_expr, which
    raises NotImplementedError rather than a validation error."""
    from unittest.mock import MagicMock, patch

    from superset.datasource.api import DatasourceRestApi

    resolved = MagicMock()
    resolved.explorable.database.db_engine_spec.supports_offset = True
    resolved.explorable.get_time_grains.return_value = [{"duration": "P1D"}]
    resolved.resolve_grain_column.return_value = "ds"
    payload: dict[str, Any] = {
        "offset": 0,
        "time_grain": "P1DD",
        "time_column": "ds",
        "dimensions": [],
    }

    api = DatasourceRestApi()
    with patch.object(api, "response_400", side_effect=AssertionError) as m:
        with pytest.raises(AssertionError):
            api._execute_and_respond(resolved, payload)
    assert "Unsupported time_grain" in m.call_args.kwargs["message"]


@pytest.mark.parametrize("budget", [100, None, 0])
@pytest.mark.parametrize("datasource_type", ["table", "query"])
def test_column_values_cache_key_tracks_fetch_memory_budget(
    mocker: MockerFixture,
    app_context: None,
    budget: int | None,
    datasource_type: str,
) -> None:
    """Column-value suggestions must not reuse rows capped by another budget."""
    from unittest.mock import PropertyMock

    from flask import current_app

    from superset.connectors.sqla.models import SqlaTable
    from superset.datasource.api import _column_values_cache_key
    from superset.db_engine_specs.bigquery import BigQueryEngineSpec
    from superset.models.core import Database
    from superset.models.sql_lab import Query

    database = Database(id=1, database_name="test_db", sqlalchemy_uri="sqlite://")
    datasource = (
        SqlaTable(id=1, table_name="t", database=database)
        if datasource_type == "table"
        else Query(id=1, database=database, sql="SELECT * FROM t")
    )
    mocker.patch.object(
        type(database),
        "db_engine_spec",
        new_callable=PropertyMock,
        return_value=BigQueryEngineSpec,
    )
    mocker.patch(
        "superset.datasource.api.security_manager.get_rls_cache_key", return_value=[]
    )
    mocker.patch.dict(current_app.config, {"BQ_FETCH_MAX_MB": 200})
    query = {"col": "n", "limit": 100000}
    capped_key = _column_values_cache_key(datasource, query)
    current_app.config["BQ_FETCH_MAX_MB"] = budget
    assert _column_values_cache_key(datasource, query) != capped_key


@pytest.mark.parametrize("datasource_type", ["table", "query"])
@pytest.mark.parametrize("oauth_enabled", [False, True])
@pytest.mark.parametrize("impersonate_user", [False, True])
def test_column_values_cache_key_tracks_oauth_identity(
    mocker: MockerFixture,
    datasource_type: str,
    oauth_enabled: bool,
    impersonate_user: bool,
) -> None:
    """Only impersonating OAuth callers require separate column-value entries."""
    from types import SimpleNamespace

    from flask import g

    from superset.connectors.sqla.models import SqlaTable
    from superset.datasource.api import (
        _column_values_cache_key,
        get_cached_column_values,
    )
    from superset.models.core import Database
    from superset.models.sql_lab import Query

    database = Database(
        id=1,
        database_name="test_db",
        sqlalchemy_uri="sqlite://",
        impersonate_user=impersonate_user,
    )
    datasource = (
        SqlaTable(id=1, table_name="t", database=database)
        if datasource_type == "table"
        else Query(id=1, database=database, sql="SELECT * FROM t")
    )
    mocker.patch.object(database, "is_oauth2_enabled", return_value=oauth_enabled)
    mocker.patch(
        "superset.utils.cache_keys.feature_flag_manager.is_feature_enabled",
        return_value=False,
    )
    mocker.patch(
        "superset.datasource.api.security_manager.get_rls_cache_key", return_value=[]
    )
    mocker.patch.object(datasource, "get_inner_rls_cache_key", return_value=[])
    query = {"col": "region", "limit": 100, "q": None}
    mocker.patch.object(
        g._get_current_object(), "user", SimpleNamespace(id=101), create=True
    )
    first = _column_values_cache_key(datasource, query)
    assert _column_values_cache_key(datasource, dict(query)) == first
    g.user = SimpleNamespace(id=102)
    second = _column_values_cache_key(datasource, query)
    assert (second != first) is (oauth_enabled and impersonate_user)
    assert _column_values_cache_key(datasource, dict(query)) == second
    assert _column_values_cache_key(datasource, {**query, "q": "west"}) != second

    cache: dict[str, list[str]] = {}
    # The unit-test cache is a NullCache, which ``_set_data_cache`` skips.
    mocker.patch("superset.datasource.api.is_null_cache", return_value=False)
    mocker.patch("superset.datasource.api.cache_manager.data_cache.get", cache.get)
    mocker.patch(
        "superset.datasource.api.cache_manager.data_cache.set",
        side_effect=lambda key, value, **kwargs: cache.update({key: value}),
    )
    values = mocker.patch.object(datasource, "values_for_column", return_value=["west"])
    hits: list[bool] = []
    for user_id in (101, 102, 103):
        g.user = SimpleNamespace(id=user_id)
        payload, hit = get_cached_column_values(
            datasource,
            column_name="region",
            limit=100,
            denormalize_column=False,
        )
        assert payload == ["west"]
        hits.append(hit)
    expected_entries = 3 if oauth_enabled and impersonate_user else 1
    assert len(cache) == expected_entries
    assert values.call_count == expected_entries
    assert hits == ([False] * 3 if expected_entries == 3 else [False, True, True])


@pytest.mark.parametrize(
    "dataset_timeout, data_cache_default, search, expected",
    [
        # DATA_CACHE_CONFIG's default applies, not the metadata cache's.
        (None, 600, None, 600),
        (None, None, None, 86400),
        (120, 600, None, 120),
        # 0 is flask-caching's "never expire", not "unset".
        (0, 600, None, 0),
        # Search entries stay bounded, including under "never expire".
        (0, 600, "we", 60),
        (None, 600, "we", 60),
        (-1, 600, None, None),
    ],
)
def test_column_values_cache_timeout_follows_data_cache_chain(
    mocker: MockerFixture,
    dataset_timeout: int | None,
    data_cache_default: int | None,
    search: str | None,
    expected: int | None,
) -> None:
    """Column values resolve their TTL like chart data does."""
    from types import SimpleNamespace

    from flask import current_app

    from superset.datasource.api import get_cached_column_values

    datasource: Any = SimpleNamespace(
        uid="1__table",
        cache_timeout=dataset_timeout,
        values_for_column=mocker.Mock(return_value=["west"]),
    )
    mocker.patch("superset.datasource.api._column_values_cache_key", return_value="key")
    mocker.patch(
        "superset.datasource.api.cache_manager.data_cache.get", return_value=None
    )
    mocker.patch("superset.datasource.api.is_null_cache", return_value=False)
    cache_set = mocker.patch("superset.datasource.api.cache_manager.data_cache.set")
    data_cache_config: dict[str, Any] = {"CACHE_TYPE": "NullCache"}
    if data_cache_default is not None:
        data_cache_config["CACHE_DEFAULT_TIMEOUT"] = data_cache_default
    mocker.patch.dict(
        current_app.config,
        {"DATA_CACHE_CONFIG": data_cache_config, "CACHE_DEFAULT_TIMEOUT": 86400},
    )

    get_cached_column_values(
        datasource,
        column_name="region",
        limit=100,
        denormalize_column=False,
        search=search,
    )

    if expected is None:
        cache_set.assert_not_called()
    else:
        cache_set.assert_called_once_with("key", ["west"], timeout=expected)


def _run_query_endpoint(app, can_view_query: bool) -> dict[str, Any]:
    """Run ``_run`` against a stubbed query-context payload and decode it."""
    from unittest.mock import MagicMock, patch

    from flask import Response

    from superset.datasource.api import DatasourceRestApi
    from superset.utils import json

    resolved = MagicMock()
    resolved.explorable.id = 1
    resolved.explorable.type = "table"
    payload: dict[str, Any] = {
        "result_format": ChartDataResultFormat.JSON,
        "use_cache": True,
        "force": False,
        "cache_timeout": None,
    }
    result = {"queries": [{"data": [{"a": 1}], "query": "SELECT a FROM t"}]}

    api = DatasourceRestApi()
    with (
        app.test_request_context("/api/v1/datasource/table/1/query"),
        patch(
            "superset.datasource.api.execute_tabular_query",
            return_value=result,
        ),
        patch(
            "superset.datasource.api.security_manager.is_guest_user",
            return_value=False,
        ),
        patch(
            "superset.datasource.api.security_manager.can_access",
            return_value=can_view_query,
        ) as can_access,
    ):
        response = api._run(resolved, payload, {})

    assert isinstance(response, Response)
    assert response.status_code == 200
    can_access.assert_any_call("can_view_query", "Dashboard")
    return json.loads(response.get_data(as_text=True))["result"][0]


def test_query_endpoint_keeps_sql_with_can_view_query(app) -> None:
    """A role with "can view query on Dashboard" receives the generated SQL."""
    query = _run_query_endpoint(app, can_view_query=True)

    assert query["query"] == "SELECT a FROM t"
    assert query["data"] == [{"a": 1}]


def test_query_endpoint_drops_sql_without_can_view_query(app) -> None:
    """A role without "can view query on Dashboard" receives the data but not
    the generated SQL, as on ``/api/v1/chart/data``."""
    query = _run_query_endpoint(app, can_view_query=False)

    assert "query" not in query
    assert query["data"] == [{"a": 1}]


def test_sql_lab_column_values_keep_default_timeout(mocker: MockerFixture) -> None:
    """A SQL Lab query has no timeout setting, so its fixed 0 is the default."""
    from flask import current_app

    from superset.datasource.api import get_cached_column_values
    from superset.models.sql_lab import Query

    query = Query(id=1)
    mocker.patch.object(Query, "values_for_column", return_value=["west"])
    mocker.patch("superset.datasource.api._column_values_cache_key", return_value="key")
    mocker.patch(
        "superset.datasource.api.cache_manager.data_cache.get", return_value=None
    )
    mocker.patch("superset.datasource.api.is_null_cache", return_value=False)
    cache_set = mocker.patch("superset.datasource.api.cache_manager.data_cache.set")
    mocker.patch.dict(
        current_app.config,
        {
            "DATA_CACHE_CONFIG": {
                "CACHE_TYPE": "NullCache",
                "CACHE_DEFAULT_TIMEOUT": 600,
            }
        },
    )

    get_cached_column_values(
        query,
        column_name="region",
        limit=100,
        denormalize_column=False,
    )

    cache_set.assert_called_once_with("key", ["west"], timeout=600)
