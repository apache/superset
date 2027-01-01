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

from copy import deepcopy
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.orm.session import Session

from superset.exceptions import QueryObjectValidationError
from superset.mcp_service.chart.chart_helpers import (
    _deck_gl_null_filters,
    _is_metric_ref,
    _resolve_deck_gl_metrics,
    _resolve_x_axis_sort_target,
    apply_form_data_filters_to_query,
    build_applied_dashboard_filters,
    build_query_dicts_from_form_data,
    build_single_query_dict,
    extract_form_data_key_from_url,
    find_chart_by_identifier,
    get_cached_form_data,
    merge_extra_form_data,
    merge_extra_form_data_filters_into_query,
    merge_form_data_filters_into_query,
    prepare_form_data_for_query,
    resolve_big_number_columns,
    resolve_deck_gl_columns,
    resolve_metrics,
    resolve_metrics_and_groupby,
)
from superset.mcp_service.dashboard_scope import compose_extra_form_data
from superset.semantic_layers.mapper import validate_filter_columns
from superset.utils import json
from superset.utils.core import QueryObjectFilterClause


@pytest.mark.parametrize("merge_site", ["dashboard", "helper"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("request_version", [None, "current", "old"])
def test_external_merge_does_not_inherit_other_members_provenance(
    merge_site: str,
    reverse: bool,
    request_version: str | None,
) -> None:
    """An unversioned request filter cannot borrow the dashboard's version."""
    scope: dict[str, Any] = {
        "filters": [{"col": "region", "op": "IN", "val": ["West"]}],
        "semantic_selection_sources": [
            {"datasource": "1__semantic_view", "version": "current"}
        ],
    }
    request: dict[str, Any] = {
        "filters": [{"col": "legacy_member", "op": "IN", "val": ["x"]}]
    }
    if request_version is not None:
        request["semantic_selection_sources"] = [
            {"datasource": "1__semantic_view", "version": request_version}
        ]
    if reverse:
        scope, request = request, scope
    merged: dict[str, Any] = (
        compose_extra_form_data(scope, request)
        if merge_site == "dashboard"
        else merge_extra_form_data(scope, request)
    )
    queries: list[dict[str, Any]] = build_query_dicts_from_form_data(
        {
            "viz_type": "pie",
            "datasource": "1__semantic_view",
            "groupby": ["region"],
            "metric": "revenue",
            "semantic_selection_version": "current",
        },
        1,
        "semantic_view",
        extra_form_data=merged,
    )
    assert queries
    query: dict[str, Any]
    for query in queries:
        assert {filter_["col"] for filter_ in query["filters"]} == {
            "region",
            "legacy_member",
        }
        assert query["extras"]["semantic_selection_version"] == (
            "current"
            if request_version == "current"
            else "unverified-external-selections"
        )


@pytest.mark.parametrize("merge_site", ["dashboard", "helper"])
@pytest.mark.parametrize(
    "unversioned",
    [
        {"filters": [{"col": "unproven", "op": "IN", "val": [1]}]},
        {"adhoc_filters": [{"subject": "unproven", "operator": "==", "comparator": 1}]},
        {"interactive_groupby": ["unproven"]},
        {"custom_form_data": {"unproven": 1}},
    ],
)
def test_repeated_merge_preserves_missing_provenance(
    merge_site: str,
    unversioned: dict[str, Any],
) -> None:
    """Versioned inputs cannot wash out a previously unproven contributor."""
    trusted: dict[str, Any] = {
        "semantic_selection_sources": [
            {"datasource": "1__semantic_view", "version": "v"}
        ],
    }
    before: dict[str, Any] = deepcopy(unversioned)
    first: dict[str, Any] = (
        compose_extra_form_data(trusted, unversioned)
        if merge_site == "dashboard"
        else merge_extra_form_data(trusted, unversioned)
    )
    final: dict[str, Any] = (
        compose_extra_form_data(first, trusted)
        if merge_site == "dashboard"
        else merge_extra_form_data(first, trusted)
    )
    assert {"datasource": "", "version": None} in final["semantic_selection_sources"]
    assert unversioned == before
    assert trusted["semantic_selection_sources"] == [
        {"datasource": "1__semantic_view", "version": "v"}
    ]


@pytest.mark.parametrize("merge_site", ["dashboard", "helper"])
def test_memberless_extra_does_not_invalidate_provenance(merge_site: str) -> None:
    """A time range supplies no semantic member needing source provenance."""
    trusted: dict[str, Any] = {
        "semantic_selection_sources": [
            {"datasource": "1__semantic_view", "version": "v"}
        ],
    }
    extra: dict[str, Any] = {"time_range": "Last week", "filters": []}
    merged: dict[str, Any] = (
        compose_extra_form_data(trusted, extra)
        if merge_site == "dashboard"
        else merge_extra_form_data(trusted, extra)
    )
    assert merged["semantic_selection_sources"] == trusted["semantic_selection_sources"]


@pytest.mark.parametrize("source_version", [None, "current", "old"])
def test_saved_query_merge_checks_external_provenance(
    source_version: str | None,
) -> None:
    """Cached query contexts must not certify newly appended unproven filters."""
    query: dict[str, Any] = {
        "filters": [],
        "extras": {"semantic_selection_version": "current"},
    }
    extra: dict[str, Any] = {
        "filters": [{"col": "region", "op": "IN", "val": ["West"]}],
    }
    if source_version is not None:
        extra["semantic_selection_sources"] = [
            {"datasource": "1__semantic_view", "version": source_version}
        ]
    merge_extra_form_data_filters_into_query(query, extra, 1, "semantic_view")
    assert query["filters"][0]["col"] == "region"
    assert query["extras"]["semantic_selection_version"] == (
        "current" if source_version == "current" else "unverified-external-selections"
    )


def test_extract_form_data_key_from_url_with_key():
    url = "http://localhost:8088/explore/?form_data_key=abc123&slice_id=1"
    assert extract_form_data_key_from_url(url) == "abc123"


def test_extract_form_data_key_from_url_no_key():
    url = "http://localhost:8088/explore/?slice_id=1"
    assert extract_form_data_key_from_url(url) is None


def test_extract_form_data_key_from_url_none():
    assert extract_form_data_key_from_url(None) is None


def test_extract_form_data_key_from_url_empty():
    assert extract_form_data_key_from_url("") is None


def test_extract_form_data_key_from_url_multiple_params():
    url = "http://localhost:8088/explore/?slice_id=5&form_data_key=xyz789&other=val"
    assert extract_form_data_key_from_url(url) == "xyz789"


@patch("superset.daos.chart.ChartDAO.find_by_id")
def test_find_chart_by_identifier_int(mock_find):
    mock_chart = MagicMock()
    mock_chart.id = 42
    mock_find.return_value = mock_chart

    result = find_chart_by_identifier(42)
    mock_find.assert_called_once_with(42)
    assert result == mock_chart


@patch("superset.daos.chart.ChartDAO.find_by_id")
def test_find_chart_by_identifier_str_digit(mock_find):
    mock_chart = MagicMock()
    mock_find.return_value = mock_chart

    result = find_chart_by_identifier("123")
    mock_find.assert_called_once_with(123)
    assert result == mock_chart


@patch("superset.daos.chart.ChartDAO.find_by_id")
def test_find_chart_by_identifier_uuid(mock_find):
    mock_chart = MagicMock()
    mock_find.return_value = mock_chart

    uuid_str = "a1b2c3d4-5678-90ab-cdef-1234567890ab"
    result = find_chart_by_identifier(uuid_str)
    mock_find.assert_called_once_with(uuid_str, id_column="uuid")
    assert result == mock_chart


@patch("superset.daos.chart.ChartDAO.find_by_id")
def test_find_chart_by_identifier_not_found(mock_find):
    mock_find.return_value = None
    result = find_chart_by_identifier(999)
    assert result is None


@patch(
    "superset.commands.explore.form_data.get.GetFormDataCommand.run",
    return_value='{"viz_type": "table"}',
)
@patch("superset.commands.explore.form_data.get.GetFormDataCommand.__init__")
def test_get_cached_form_data_success(mock_init, mock_run):
    mock_init.return_value = None
    result = get_cached_form_data("test_key")
    assert result == '{"viz_type": "table"}'


@patch(
    "superset.commands.explore.form_data.get.GetFormDataCommand.run",
    side_effect=KeyError("not found"),
)
@patch("superset.commands.explore.form_data.get.GetFormDataCommand.__init__")
def test_get_cached_form_data_key_error(mock_init, mock_run):
    mock_init.return_value = None
    result = get_cached_form_data("bad_key")
    assert result is None


def test_prepare_form_data_for_query_preserves_existing_filters_with_adhoc(
    monkeypatch,
):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "filters": [{"col": "gender", "op": "==", "val": "boy"}],
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "subject": "gender",
                "operator": "==",
                "comparator": "girl",
            }
        ],
    }
    query = {}

    prepare_form_data_for_query(form_data, 1, "table")
    apply_form_data_filters_to_query(query, form_data)

    assert query["filters"] == [
        {"col": "gender", "op": "==", "val": "boy"},
        {"col": "gender", "op": "==", "val": "girl"},
    ]


def test_prepare_form_data_for_query_merges_cached_and_request_extra_form_data(
    monkeypatch,
):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "adhoc_filters": [],
        "extra_form_data": {
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "country",
                    "operator": "==",
                    "comparator": "US",
                }
            ],
            "time_range": "Last year",
        },
    }
    query = {}

    prepare_form_data_for_query(
        form_data,
        1,
        "table",
        {
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "gender",
                    "operator": "==",
                    "comparator": "boy",
                }
            ],
            "time_range": "No filter",
        },
    )
    apply_form_data_filters_to_query(query, form_data)

    assert query["filters"] == [
        {"col": "country", "op": "==", "val": "US", "isExtra": True},
        {"col": "gender", "op": "==", "val": "boy", "isExtra": True},
    ]
    assert query["time_range"] == "No filter"


def test_build_query_dicts_from_form_data_uses_raw_all_columns(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "handlebars",
        "query_mode": "raw",
        "all_columns": ["state", "city"],
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries == [
        {
            "columns": ["state", "city"],
            "filters": [],
        }
    ]


@pytest.mark.parametrize(
    ("form_data", "expected_query"),
    [
        (
            {
                "viz_type": "world_map",
                "entity": "country_code",
                "metric": "count",
                "secondary_metric": "sum__population",
                "sort_by_metric": True,
                "adhoc_filters": [],
            },
            {
                "columns": ["country_code"],
                "metrics": ["count", "sum__population"],
                "orderby": [["count", False]],
            },
        ),
        (
            {
                "viz_type": "world_map",
                "entity": "country_code",
                "metric": "count",
                "secondary_metric": "count",
                "adhoc_filters": [],
            },
            {"columns": ["country_code"], "metrics": ["count"]},
        ),
        (
            {
                "viz_type": "country_map",
                "entity": "iso_code",
                "metric": "count",
                "adhoc_filters": [],
            },
            {"columns": ["iso_code"], "metrics": ["count"]},
        ),
    ],
)
def test_build_query_dicts_groups_entity_maps_by_entity(
    monkeypatch, form_data, expected_query
):
    """World/Country Map rebuilt without query_context keep per-entity rows."""
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert len(queries) == 1
    assert {key: queries[0].get(key) for key in expected_query} == expected_query
    if "orderby" not in expected_query:
        assert not queries[0].get("orderby")


def test_merge_form_data_filters_into_query_applies_regular_overrides():
    query = {
        "filters": [{"col": "country", "op": "==", "val": "US"}],
        "time_range": "Last year",
        "granularity": "created_at",
        "time_grain": "P1Y",
        "time_grain_sqla": "P1Y",
        "where": "region = 'NA'",
        "having": "SUM(num) > 10",
    }

    merge_form_data_filters_into_query(
        query,
        {
            "filters": [{"col": "gender", "op": "==", "val": "boy"}],
            "time_range": "No filter",
            "granularity": "updated_at",
            "time_grain": "P1D",
            "time_grain_sqla": "P1D",
            "where": "name IS NOT NULL",
            "having": "COUNT(*) > 1",
        },
    )

    assert query["filters"] == [
        {"col": "country", "op": "==", "val": "US"},
        {"col": "gender", "op": "==", "val": "boy"},
    ]
    assert query["time_range"] == "No filter"
    assert query["granularity"] == "updated_at"
    # time_grain_sqla is an extras field on the query object, not a top-level one.
    assert query["extras"]["time_grain_sqla"] == "P1D"
    # time_grain is not a query object field, so the merge leaves whatever the
    # saved query context already had rather than writing a key the schema drops.
    assert query["time_grain"] == "P1Y"
    assert query["where"] == "(region = 'NA') AND (name IS NOT NULL)"
    assert query["having"] == "(SUM(num) > 10) AND (COUNT(*) > 1)"


def test_filter_helpers_copy_relative_time_extras():
    """Relative time anchors reach both saved and freshly built queries."""
    extras = {"relative_start": "now", "relative_end": "today"}

    fresh_query = {"extras": {"where": "country = 'US'"}}
    apply_form_data_filters_to_query(fresh_query, {"extras": extras})
    assert fresh_query["extras"] == {"where": "country = 'US'", **extras}

    saved_query = {"extras": {"having": "COUNT(*) > 1"}}
    merge_form_data_filters_into_query(saved_query, {"extras": extras})
    assert saved_query["extras"] == {"having": "COUNT(*) > 1", **extras}


def test_merge_extra_form_data_filters_into_query_adds_only_extra_predicates(
    monkeypatch,
):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    query = {
        "filters": [{"col": "country", "op": "==", "val": "US"}],
        "time_range": "Last year",
        "granularity": "created_at",
        "time_grain_sqla": "P1Y",
    }

    merge_extra_form_data_filters_into_query(
        query,
        {
            "filters": [{"col": "gender", "op": "==", "val": "boy"}],
            "granularity_sqla": "updated_at",
            "time_range": "No filter",
            "time_grain_sqla": "P1D",
        },
        1,
        "table",
    )

    assert query["filters"] == [
        {"col": "country", "op": "==", "val": "US"},
        {"col": "gender", "op": "==", "val": "boy", "isExtra": True},
    ]
    assert query["time_range"] == "No filter"
    assert query["granularity"] == "updated_at"
    # The grain belongs in extras: a top-level time_grain_sqla is dropped by
    # ChartDataQueryObjectSchema (unknown = EXCLUDE) and never reaches the query.
    assert query["extras"]["time_grain_sqla"] == "P1D"


@pytest.mark.parametrize("path", ["saved", "table", "echarts_timeseries_bar"])
def test_mcp_extra_filters_keep_dashboard_provenance(
    monkeypatch: pytest.MonkeyPatch, app_context: None, path: str
) -> None:
    """A dashboard filter on a metric name is reported; a chart-owned one is refused."""
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    extra_form_data: dict[str, Any] = {
        "filters": [{"col": "total_amount", "op": "IN", "val": [1]}]
    }
    dashboard_filter: QueryObjectFilterClause = {
        "col": "total_amount",
        "op": "IN",
        "val": [1],
        "isExtra": True,
    }
    chart_owned: QueryObjectFilterClause = {
        "col": "total_amount",
        "op": "IN",
        "val": [2],
    }
    filters: list[QueryObjectFilterClause]
    if path == "saved":
        query: dict[str, Any] = {"filters": []}
        merge_extra_form_data_filters_into_query(
            query, extra_form_data, 1, "semantic_view"
        )
        filters = query["filters"]
        assert filters == [dashboard_filter]
    else:
        form_data: dict[str, Any] = {
            "viz_type": path,
            "datasource": "1__semantic_view",
            "metrics": ["total_amount"],
            "groupby": ["category"],
            "adhoc_filters": [
                {
                    "expressionType": "SIMPLE",
                    "clause": "WHERE",
                    "subject": "total_amount",
                    "operator": "IN",
                    "comparator": [2],
                }
            ],
        }
        queries: list[dict[str, Any]] = build_query_dicts_from_form_data(
            form_data, 1, "semantic_view", extra_form_data=extra_form_data
        )
        filters = queries[0]["filters"]
        assert filters == [chart_owned, dashboard_filter]

    validate_filter_columns([dashboard_filter], {"category"}, {"total_amount"})
    with pytest.raises(QueryObjectValidationError, match="total_amount"):
        validate_filter_columns([chart_owned], {"category"}, {"total_amount"})


def test_merge_extra_time_range_marks_only_unbounded_saved_ranges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request range is dashboard provenance over unbounded saved ranges only."""
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    unbounded: dict[str, Any] = {"col": "ds", "op": "TEMPORAL_RANGE", "val": None}
    bounded: dict[str, Any] = {
        "col": "ds",
        "op": "TEMPORAL_RANGE",
        "val": "2024-01-01 : 2024-06-01",
    }
    query: dict[str, Any] = {"filters": [unbounded, bounded, None]}

    merge_extra_form_data_filters_into_query(
        query, {"time_range": "Last week"}, 1, "table"
    )

    assert query["time_range"] == "Last week"
    assert unbounded["isExtra"] is True
    assert "isExtra" not in bounded


def test_merge_extra_form_data_time_grain_override_lands_in_extras(monkeypatch):
    """A time_grain_sqla override must reach the query object.

    Regression test: the override used to be written as a top-level query key,
    where ChartDataQueryObjectSchema silently discarded it, so callers passing
    a grain through extra_form_data got the chart's original grain back.
    """
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    query: dict = {"columns": ["country"], "metrics": ["count"], "filters": []}

    merge_extra_form_data_filters_into_query(
        query, {"time_grain_sqla": "P1M"}, 1, "table"
    )

    assert query["extras"]["time_grain_sqla"] == "P1M"


def test_merge_extra_form_data_time_grain_preserves_existing_extras(monkeypatch):
    """Routing the grain into extras must not clobber other extras."""
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    query: dict = {"filters": [], "extras": {"where": "country = 'US'"}}

    merge_extra_form_data_filters_into_query(
        query, {"time_grain_sqla": "P1M"}, 1, "table"
    )

    assert query["extras"]["time_grain_sqla"] == "P1M"
    assert query["extras"]["where"] == "country = 'US'"


# ---------------------------------------------------------------------------
# resolve_deck_gl_columns
# ---------------------------------------------------------------------------


def test_resolve_deck_gl_columns_latlong():
    form_data = {
        "spatial": {"type": "latlong", "lonCol": "longitude", "latCol": "latitude"},
    }
    assert resolve_deck_gl_columns(form_data) == ["longitude", "latitude"]


def test_resolve_deck_gl_columns_delimited():
    form_data = {
        "spatial": {"type": "delimited", "lonlatCol": "coords"},
    }
    assert resolve_deck_gl_columns(form_data) == ["coords"]


def test_resolve_deck_gl_columns_geohash():
    form_data = {
        "spatial": {"type": "geohash", "geohashCol": "geo"},
    }
    assert resolve_deck_gl_columns(form_data) == ["geo"]


def test_resolve_deck_gl_columns_arc_start_end():
    form_data = {
        "start_spatial": {
            "type": "latlong",
            "lonCol": "start_lon",
            "latCol": "start_lat",
        },
        "end_spatial": {"type": "latlong", "lonCol": "end_lon", "latCol": "end_lat"},
    }
    cols = resolve_deck_gl_columns(form_data)
    assert cols == ["start_lon", "start_lat", "end_lon", "end_lat"]


def test_resolve_deck_gl_columns_path_line_column():
    form_data = {
        "line_column": "path_wkt",
    }
    assert resolve_deck_gl_columns(form_data) == ["path_wkt"]


def test_resolve_deck_gl_columns_geojson():
    form_data = {
        "geojson": "geom_col",
    }
    assert resolve_deck_gl_columns(form_data) == ["geom_col"]


def test_resolve_deck_gl_columns_with_dimension():
    form_data = {
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "dimension": "category",
    }
    cols = resolve_deck_gl_columns(form_data)
    assert "lon" in cols
    assert "lat" in cols
    assert "category" in cols


def test_resolve_deck_gl_columns_deduplicates():
    form_data = {
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "dimension": "lon",  # same as lonCol — should not duplicate
    }
    cols = resolve_deck_gl_columns(form_data)
    assert cols.count("lon") == 1


def test_resolve_deck_gl_columns_empty():
    assert resolve_deck_gl_columns({}) == []


# ---------------------------------------------------------------------------
# build_query_dicts_from_form_data — Deck.gl branch
# ---------------------------------------------------------------------------


def test_build_query_dicts_deck_scatter_latlong(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert len(queries) == 1
    assert queries[0]["columns"] == ["lon", "lat"]
    assert queries[0]["metrics"] == []


def test_build_query_dicts_deck_scatter_with_size_metric(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    metric = {
        "expressionType": "SIMPLE",
        "column": {"column_name": "sales"},
        "aggregate": "SUM",
    }
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "size": metric,
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert len(queries) == 1
    assert queries[0]["columns"] == ["lon", "lat"]
    assert queries[0]["metrics"] == [metric]


def test_build_query_dicts_deck_arc(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_arc",
        "start_spatial": {
            "type": "latlong",
            "lonCol": "origin_lon",
            "latCol": "origin_lat",
        },
        "end_spatial": {"type": "latlong", "lonCol": "dest_lon", "latCol": "dest_lat"},
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert len(queries) == 1
    assert queries[0]["columns"] == ["origin_lon", "origin_lat", "dest_lon", "dest_lat"]
    assert queries[0]["metrics"] == []


def test_build_query_dicts_deck_geojson(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_geojson",
        "geojson": "geometry",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert len(queries) == 1
    assert queries[0]["columns"] == ["geometry"]
    assert queries[0]["metrics"] == []


def test_build_query_dicts_deck_hex_geohash(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_hex",
        "spatial": {"type": "geohash", "geohashCol": "geohash"},
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert len(queries) == 1
    assert queries[0]["columns"] == ["geohash"]


def test_build_query_dicts_deck_path_with_row_limit(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_path",
        "line_column": "path_col",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table", row_limit=50)

    assert queries[0]["columns"] == ["path_col"]
    assert queries[0]["row_limit"] == 50


# ---------------------------------------------------------------------------
# resolve_deck_gl_columns — display-only fields excluded
# ---------------------------------------------------------------------------


def test_resolve_deck_gl_columns_ignores_tooltip_contents():
    # tooltip_contents are display-only; BaseDeckGLViz.query_obj() does not
    # include them in columns/groupby, so the fallback should not either.
    form_data = {
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "tooltip_contents": ["name", "category"],
    }
    cols = resolve_deck_gl_columns(form_data)
    assert "name" not in cols
    assert "category" not in cols


def test_resolve_deck_gl_columns_includes_geojson_cross_filter_column():
    form_data = {
        "viz_type": "deck_geojson",
        "geojson": "geometry",
        "cross_filter_column": "region",
    }
    assert resolve_deck_gl_columns(form_data) == ["geometry", "region"]


def test_resolve_deck_gl_columns_includes_polygon_cross_filter_once():
    form_data = {
        "viz_type": "deck_polygon",
        "line_column": "geometry",
        "cross_filter_column": "geometry",
    }
    assert resolve_deck_gl_columns(form_data) == ["geometry"]


def test_resolve_deck_gl_columns_ignores_other_layers_cross_filter_column():
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "cross_filter_column": "region",
    }
    assert resolve_deck_gl_columns(form_data) == ["lon", "lat"]


# ---------------------------------------------------------------------------
# _is_metric_ref
# ---------------------------------------------------------------------------


def test_is_metric_ref_dict():
    assert _is_metric_ref({"expressionType": "SIMPLE"}) is True


def test_is_metric_ref_string_key():
    assert _is_metric_ref("count") is True
    assert _is_metric_ref("sum__sales") is True


def test_is_metric_ref_numeric_string_excluded():
    assert _is_metric_ref("100") is False
    assert _is_metric_ref("3.14") is False
    assert _is_metric_ref("0") is False


def test_is_metric_ref_integer_excluded():
    assert _is_metric_ref(100) is False


def test_is_metric_ref_none_and_empty():
    assert _is_metric_ref(None) is False
    assert _is_metric_ref("") is False


# ---------------------------------------------------------------------------
# _resolve_deck_gl_metrics (Fix 2)
# ---------------------------------------------------------------------------


def test_resolve_deck_gl_metrics_no_metrics():
    assert _resolve_deck_gl_metrics({}) == []


def test_resolve_deck_gl_metrics_size_field():
    metric = {"expressionType": "SIMPLE", "aggregate": "COUNT", "column": None}
    result = _resolve_deck_gl_metrics({"size": metric})
    assert result == [metric]


def test_resolve_deck_gl_metrics_metric_field():
    metric = {"expressionType": "SIMPLE", "aggregate": "SUM"}
    result = _resolve_deck_gl_metrics({"metric": metric})
    assert result == [metric]


def test_resolve_deck_gl_metrics_point_radius_fixed_metric():
    prf_metric = {"expressionType": "SIMPLE", "aggregate": "AVG"}
    prf = {"type": "metric", "value": prf_metric}
    result = _resolve_deck_gl_metrics({"point_radius_fixed": prf})
    assert result == [prf_metric]


def test_resolve_deck_gl_metrics_point_radius_fixed_not_metric():
    prf = {"type": "fix", "value": 100}
    result = _resolve_deck_gl_metrics({"point_radius_fixed": prf})
    assert result == []


def test_resolve_deck_gl_metrics_polygon_both_metric_and_prf():
    base_metric = {"expressionType": "SIMPLE", "aggregate": "SUM"}
    elevation_metric = {"expressionType": "SIMPLE", "aggregate": "AVG"}
    prf = {"type": "metric", "value": elevation_metric}
    result = _resolve_deck_gl_metrics(
        {"metric": base_metric, "point_radius_fixed": prf}
    )
    assert result == [base_metric, elevation_metric]


def test_resolve_deck_gl_metrics_geojson_returns_empty():
    # deck_geojson.query_obj() forces metrics=[] regardless of form_data
    metric = {"expressionType": "SIMPLE", "aggregate": "SUM"}
    result = _resolve_deck_gl_metrics(
        {"size": metric, "metric": metric}, "deck_geojson"
    )
    assert result == []


def test_resolve_deck_gl_metrics_scalar_size_excluded():
    # Numeric string size values (fixed display settings) must not be metrics
    result = _resolve_deck_gl_metrics({"size": "100"}, "deck_hex")
    assert result == []


def test_resolve_deck_gl_metrics_integer_size_excluded():
    result = _resolve_deck_gl_metrics({"size": 100}, "deck_path")
    assert result == []


def test_resolve_deck_gl_metrics_string_metric_included():
    # Non-numeric string metrics (saved metric keys) must be preserved
    result = _resolve_deck_gl_metrics({"size": "count"}, "deck_hex")
    assert result == ["count"]


def test_resolve_deck_gl_metrics_string_metric_field():
    result = _resolve_deck_gl_metrics({"metric": "sum__sales"}, "deck_arc")
    assert result == ["sum__sales"]


def test_resolve_deck_gl_metrics_string_point_radius_fixed():
    # Legacy deck_scatter: point_radius_fixed as a bare metric key string
    result = _resolve_deck_gl_metrics({"point_radius_fixed": "count"}, "deck_scatter")
    assert result == ["count"]


def test_resolve_deck_gl_metrics_numeric_point_radius_fixed_excluded():
    # Numeric string point_radius_fixed is a fixed pixel radius, not a metric
    result = _resolve_deck_gl_metrics({"point_radius_fixed": "100"}, "deck_scatter")
    assert result == []


def test_resolve_deck_gl_metrics_non_string_point_radius_fixed_excluded():
    # Non-string point_radius_fixed values (int, None, list) are excluded by
    # the isinstance(prf, str) guard in the elif branch
    assert _resolve_deck_gl_metrics({"point_radius_fixed": 100}, "deck_scatter") == []
    assert _resolve_deck_gl_metrics({"point_radius_fixed": None}, "deck_scatter") == []
    assert (
        _resolve_deck_gl_metrics({"point_radius_fixed": ["bad"]}, "deck_scatter") == []
    )


# ---------------------------------------------------------------------------
# _deck_gl_null_filters (Fix 3)
# ---------------------------------------------------------------------------


def test_deck_gl_null_filters_latlong():
    form_data = {
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
    }
    result = _deck_gl_null_filters(form_data)
    assert result == [
        {"col": "lon", "op": "IS NOT NULL", "val": ""},
        {"col": "lat", "op": "IS NOT NULL", "val": ""},
    ]


def test_deck_gl_null_filters_arc_start_end():
    form_data = {
        "start_spatial": {"type": "latlong", "lonCol": "s_lon", "latCol": "s_lat"},
        "end_spatial": {"type": "latlong", "lonCol": "e_lon", "latCol": "e_lat"},
    }
    result = _deck_gl_null_filters(form_data)
    assert result == [
        {"col": "s_lon", "op": "IS NOT NULL", "val": ""},
        {"col": "s_lat", "op": "IS NOT NULL", "val": ""},
        {"col": "e_lon", "op": "IS NOT NULL", "val": ""},
        {"col": "e_lat", "op": "IS NOT NULL", "val": ""},
    ]


def test_deck_gl_null_filters_line_column():
    form_data = {"line_column": "path_col"}
    result = _deck_gl_null_filters(form_data)
    assert result == [{"col": "path_col", "op": "IS NOT NULL", "val": ""}]


def test_deck_gl_null_filters_empty():
    assert _deck_gl_null_filters({}) == []


def test_deck_gl_null_filters_geojson_column():
    # geojson column gets an IS NOT NULL filter just like spatial columns
    form_data = {"geojson": "geometry"}
    assert _deck_gl_null_filters(form_data) == [
        {"col": "geometry", "op": "IS NOT NULL", "val": ""}
    ]


# ---------------------------------------------------------------------------
# build_query_dicts_from_form_data — null filters behavior (Fix 3)
# ---------------------------------------------------------------------------


def test_build_query_dicts_deck_scatter_adds_null_filters_by_default(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert {"col": "lon", "op": "IS NOT NULL", "val": None} in queries[0]["filters"]
    assert {"col": "lat", "op": "IS NOT NULL", "val": None} in queries[0]["filters"]


def test_build_query_dicts_deck_scatter_ignores_legacy_filter_nulls(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "filter_nulls": False,
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["filters"] == [
        {"col": "lon", "op": "IS NOT NULL", "val": None},
        {"col": "lat", "op": "IS NOT NULL", "val": None},
    ]


def test_build_query_dicts_deck_scatter_point_radius_fixed_metric(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    radius_metric = {
        "expressionType": "SIMPLE",
        "aggregate": "AVG",
        "column": {"column_name": "radius"},
    }
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "point_radius_fixed": {"type": "metric", "value": radius_metric},
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["metrics"] == [radius_metric]


def test_build_query_dicts_deck_geojson_scalar_size_produces_no_metrics(monkeypatch):
    # Regression: deck_geojson fixture has size='100' (scalar, not a metric).
    # The fallback must produce metrics=[] to match DeckGeoJson.query_obj().
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_geojson",
        "geojson": "geometry",
        "size": "100",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["metrics"] == []


def test_build_query_dicts_deck_path_ignores_fixed_size(monkeypatch):
    # The shared extractor treats every string size value as a metric before
    # Path's native adapter runs, including stale values from another layer.
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_path",
        "line_column": "path_col",
        "size": "100",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["metrics"] == []
    assert queries[0]["columns"] == ["path_col"]


def test_build_query_dicts_deck_geojson_adds_geojson_null_filter(monkeypatch):
    # deck_geojson should add IS NOT NULL on the geojson column when filter_nulls
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_geojson",
        "geojson": "geometry_col",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert {"col": "geometry_col", "op": "IS NOT NULL"} in queries[0]["filters"]


def test_build_query_dicts_deck_hex_string_metric(monkeypatch):
    # Non-numeric string size (saved metric key) must be included as a metric
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_hex",
        "spatial": {"type": "geohash", "geohashCol": "geo"},
        "size": "count",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["metrics"] == ["count"]


def test_build_query_dicts_deck_scatter_string_point_radius_fixed(monkeypatch):
    # Legacy deck_scatter with point_radius_fixed as a bare metric key string
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "point_radius_fixed": "count",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["metrics"] == ["count"]


def test_build_query_dicts_deck_scatter_numeric_radius_is_not_metric(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "point_radius_fixed": "100",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["metrics"] == []
    assert queries[0]["orderby"] == []


def test_build_query_dicts_deck_hex_orderby_when_metrics_present(monkeypatch):
    # Mirrors BaseDeckGLViz.query_obj(): orderby set from first metric (desc by default)
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    metric = {"expressionType": "SIMPLE", "aggregate": "COUNT", "column": None}
    form_data = {
        "viz_type": "deck_hex",
        "spatial": {"type": "geohash", "geohashCol": "geo"},
        "size": metric,
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["orderby"] == [[metric, False]]


def test_build_query_dicts_deck_scatter_no_orderby_without_metrics(monkeypatch):
    # No metrics → no orderby (pure spatial column query)
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["orderby"] == []


def test_build_query_dicts_deck_arc_time_grain(monkeypatch):
    # deck_arc with time_grain_sqla → is_timeseries, granularity, extras set
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_arc",
        "start_spatial": {
            "type": "latlong",
            "lonCol": "start_lon",
            "latCol": "start_lat",
        },
        "end_spatial": {
            "type": "latlong",
            "lonCol": "end_lon",
            "latCol": "end_lat",
        },
        "granularity_sqla": "ts",
        "time_grain_sqla": "P1D",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["is_timeseries"] is True
    assert queries[0]["granularity"] == "ts"
    assert queries[0].get("extras", {}).get("time_grain_sqla") == "P1D"


def test_build_query_dicts_deck_geojson_retains_shared_time_grain(monkeypatch):
    # GeoJSON forces non-timeseries execution but retains shared query extras.
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_geojson",
        "geojson": "geometry",
        "granularity_sqla": "ts",
        "time_grain_sqla": "P1D",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["is_timeseries"] is False
    assert queries[0]["extras"]["time_grain_sqla"] == "P1D"


def test_resolve_metrics_plural():
    assert resolve_metrics({"metrics": ["count"]}, "echarts_timeseries_line") == [
        "count"
    ]


def test_resolve_metrics_singular_fallback():
    assert resolve_metrics({"metric": "count"}, "pie") == ["count"]


def test_resolve_metrics_explicit_none_does_not_crash():
    # form_data["metrics"] can be explicitly null (e.g. a cleared control),
    # not just absent — must not leak None past this function.
    assert resolve_metrics({"metrics": None}, "echarts_timeseries_line") == []


def test_resolve_metrics_explicit_none_falls_back_to_singular():
    assert resolve_metrics({"metrics": None, "metric": "count"}, "pie") == ["count"]


def test_resolve_metrics_and_groupby_big_number_singular_metric():
    metrics, groupby = resolve_metrics_and_groupby(
        {"viz_type": "big_number", "metric": "count", "groupby": ["region"]}
    )
    assert metrics == ["count"]
    # big_number never groups by, even if groupby is present in form_data
    assert groupby == []


def test_resolve_metrics_and_groupby_big_number_falls_back_to_plural_metrics():
    # Some saved/migrated form_data stores the metric under "metrics" (plural)
    # even for single-metric chart types; previously this metric was dropped
    # entirely, producing a chart with no metrics and no columns.
    metrics, groupby = resolve_metrics_and_groupby(
        {"viz_type": "big_number_total", "metrics": ["count"]}
    )
    assert metrics == ["count"]
    assert groupby == []


def test_resolve_metrics_and_groupby_big_number_no_metric_returns_empty():
    metrics, groupby = resolve_metrics_and_groupby({"viz_type": "big_number"})
    assert metrics == []
    assert groupby == []


def test_resolve_metrics_and_groupby_non_singular_viz_type_uses_standard_resolution():
    metrics, groupby = resolve_metrics_and_groupby(
        {
            "viz_type": "echarts_timeseries_line",
            "metrics": ["count"],
            "groupby": ["region"],
        }
    )
    assert metrics == ["count"]
    assert groupby == ["region"]


@pytest.mark.parametrize(
    ("form_data", "expected_columns"),
    [
        (
            {
                "viz_type": "big_number",
                "granularity_sqla": "event_time",
                "metric": "count",
            },
            ["event_time"],
        ),
        (
            {
                "viz_type": "big_number",
                "x_axis": "recorded_at",
                "granularity_sqla": "event_time",
                "metric": "count",
            },
            ["recorded_at"],
        ),
        (
            {
                "viz_type": "big_number",
                "x_axis": {"column_name": "created_at"},
                "granularity_sqla": "event_time",
                "metric": "count",
            },
            ["created_at"],
        ),
        (
            {
                "viz_type": "big_number",
                "x_axis": {
                    "expressionType": "SQL",
                    "sqlExpression": "DATE_TRUNC('day', event_time)",
                    "label": "event_day",
                },
                "granularity_sqla": "event_time",
                "metric": "count",
            },
            [
                {
                    "expressionType": "SQL",
                    "sqlExpression": "DATE_TRUNC('day', event_time)",
                    "label": "event_day",
                }
            ],
        ),
    ],
)
def test_big_number_trendline_resolves_supported_time_column_aliases(
    form_data, expected_columns
):
    assert resolve_big_number_columns(form_data) == expected_columns


def test_big_number_total_does_not_add_temporal_dimension(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    query = build_query_dicts_from_form_data(
        {
            "viz_type": "big_number_total",
            "granularity_sqla": "event_time",
            "metric": "count",
        },
        1,
        "table",
    )[0]

    assert query["columns"] == []
    assert query["metrics"] == ["count"]


def test_big_number_trendline_query_preserves_time_filter_and_aggregation(
    monkeypatch,
):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    query = build_query_dicts_from_form_data(
        {
            "viz_type": "big_number",
            "granularity_sqla": "event_time",
            "metric": "count",
            "aggregation": "raw",
            "time_range": "Last week",
            "adhoc_filters": [
                {
                    "clause": "WHERE",
                    "expressionType": "SIMPLE",
                    "subject": "region",
                    "operator": "==",
                    "comparator": "EMEA",
                }
            ],
        },
        1,
        "table",
    )[0]

    assert query["metrics"] == ["count"]
    assert query["filters"] == [{"col": "region", "op": "==", "val": "EMEA"}]
    assert query["time_range"] == "Last week"
    # The trendline keeps its temporal dimension through the legacy granularity
    # binding rather than a groupby column, matching buildQuery.
    assert query["granularity"] == "event_time"
    assert query["is_timeseries"] is True


@pytest.mark.parametrize(
    ("form_data", "expected_queries"),
    [
        (
            {
                "viz_type": "echarts_timeseries_line",
                "x_axis": "event_time",
                "groupby": ["region"],
                "metrics": ["count"],
            },
            [
                {
                    "columns": [
                        {
                            "columnType": "BASE_AXIS",
                            "sqlExpression": "event_time",
                            "label": "event_time",
                            "expressionType": "SQL",
                            "isColumnReference": True,
                        },
                        "region",
                    ],
                    "metrics": ["count"],
                    "filters": [],
                    "series_columns": ["region"],
                    "orderby": [["count", False]],
                    "post_processing": [
                        {
                            "operation": "pivot",
                            "options": {
                                "index": ["event_time"],
                                "columns": ["region"],
                                "aggregates": {"count": {"operator": "mean"}},
                                "drop_missing_columns": True,
                            },
                        },
                        {"operation": "flatten"},
                    ],
                    "time_offsets": [],
                    "time_compare_full_range": False,
                }
            ],
        ),
        (
            {
                "viz_type": "table",
                "query_mode": "aggregate",
                "groupby": ["region"],
                "columns": ["stale_raw_column"],
                "metrics": ["count"],
            },
            [
                {
                    "columns": ["region"],
                    "metrics": ["count"],
                    "filters": [],
                    "orderby": [["count", False]],
                    "time_offsets": [],
                }
            ],
        ),
        (
            {"viz_type": "pie", "groupby": ["region"], "metric": "count"},
            [
                {
                    "columns": ["region"],
                    "metrics": ["count"],
                    "filters": [],
                    "post_processing": [
                        {
                            "operation": "contribution",
                            "options": {
                                "columns": ["count"],
                                "rename_columns": ["count__contribution"],
                            },
                        }
                    ],
                }
            ],
        ),
        (
            {
                "viz_type": "pivot_table_v2",
                "groupby": ["region", "product"],
                "metrics": ["count"],
            },
            [
                {
                    "columns": [],
                    "metrics": ["count"],
                    "filters": [],
                    "orderby": [["count", False]],
                    "grouping_sets": [[]],
                }
            ],
        ),
        (
            {
                "viz_type": "mixed_timeseries",
                "x_axis": "event_time",
                "groupby": ["region"],
                "metrics": ["count"],
                "groupby_b": ["product"],
                "metrics_b": ["sum_sales"],
            },
            [
                {
                    "columns": [
                        {
                            "columnType": "BASE_AXIS",
                            "sqlExpression": "event_time",
                            "label": "event_time",
                            "expressionType": "SQL",
                            "isColumnReference": True,
                        },
                        "region",
                    ],
                    "metrics": ["count"],
                    "filters": [],
                    "series_columns": ["region"],
                    "orderby": [["count", False]],
                    "post_processing": [
                        {
                            "operation": "pivot",
                            "options": {
                                "index": ["event_time"],
                                "columns": ["region"],
                                "aggregates": {"count": {"operator": "mean"}},
                                "drop_missing_columns": True,
                            },
                        },
                        {"operation": "flatten"},
                    ],
                    "time_offsets": [],
                },
                {
                    "columns": [
                        {
                            "columnType": "BASE_AXIS",
                            "sqlExpression": "event_time",
                            "label": "event_time",
                            "expressionType": "SQL",
                            "isColumnReference": True,
                        },
                        "product",
                    ],
                    "metrics": ["sum_sales"],
                    "filters": [],
                    "series_columns": ["product"],
                    "orderby": [["sum_sales", False]],
                    "post_processing": [
                        {
                            "operation": "pivot",
                            "options": {
                                "index": ["event_time"],
                                "columns": ["product"],
                                "aggregates": {"sum_sales": {"operator": "mean"}},
                                "drop_missing_columns": True,
                            },
                        },
                        {"operation": "flatten"},
                    ],
                    "time_offsets": [],
                },
            ],
        ),
        (
            {
                "viz_type": "handlebars",
                "query_mode": "raw",
                "all_columns": ["region", "product"],
            },
            [
                {
                    "columns": ["region", "product"],
                    "filters": [],
                }
            ],
        ),
        (
            {
                "viz_type": "bubble",
                "entity": "country",
                "x": "sum_sales",
                "y": "count",
                "size": "avg_price",
            },
            [
                {
                    "columns": ["country"],
                    "metrics": ["sum_sales", "count", "avg_price"],
                    "filters": [],
                }
            ],
        ),
    ],
)
def test_shared_query_builder_preserves_pre_gantt_chart_contracts(
    monkeypatch, form_data, expected_queries
):
    """Adding the Gantt branch must not alter established chart query shapes."""
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )

    assert (
        build_query_dicts_from_form_data(dict(form_data), 1, "table")
        == expected_queries
    )


def test_shared_query_builder_preserves_explicit_orderby() -> None:
    """Keep explicit saved ordering through the shared preview/compile builder."""
    form_data = {
        "viz_type": "pie",
        "groupby": ["region"],
        "metrics": ["count"],
        "orderby": [["count", True]],
        "sort_by_metric": True,
    }
    with patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="base",
    ):
        query = build_query_dicts_from_form_data(form_data, 1, "table")[0]
    assert query["orderby"] == [["count", True]]


@pytest.mark.parametrize("secondary_orderby", [None, [["sum_sales", False]]])
def test_shared_query_builder_keeps_mixed_timeseries_ordering_per_query(
    secondary_orderby: list[list[str | bool]] | None,
) -> None:
    """Primary-only ordering must not leak into the secondary series query."""
    form_data = {
        "viz_type": "mixed_timeseries",
        "x_axis": "event_time",
        "groupby": ["region"],
        "metrics": ["count"],
        "orderby": [["count", True]],
        "groupby_b": ["product"],
        "metrics_b": ["sum_sales"],
    }
    if secondary_orderby is not None:
        form_data["orderby_b"] = secondary_orderby
    with patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="base",
    ):
        primary, secondary = build_query_dicts_from_form_data(form_data, 1, "table")

    assert primary["metrics"] == ["count"]
    assert primary["orderby"] == [["count", True]]
    assert secondary["metrics"] == ["sum_sales"]
    # Query B never inherits query A's ordering: it uses orderby_b when given,
    # and otherwise falls back to its own metric.
    assert secondary["orderby"] == (secondary_orderby or [["sum_sales", False]])
    assert form_data["orderby"] == [["count", True]]


def test_build_single_query_dict_x_axis_sort_with_metric_label() -> None:
    """
    Verify build_single_query_dict maps x_axis_sort metric label to
    query orderby.
    """
    metric = {
        "label": "SUM(sales)",
        "aggregate": "SUM",
        "column": {"column_name": "sales"},
    }
    form_data = {
        "x_axis_sort": "SUM(sales)",
        "x_axis_sort_asc": False,
    }
    qd = build_single_query_dict(form_data, ["category"], [metric])
    assert qd["orderby"] == [(metric, False)]


def test_build_single_query_dict_x_axis_sort_with_metric_column_name() -> None:
    """
    Verify build_single_query_dict matches x_axis_sort column name to
    metric dict.
    """
    metric = {
        "label": "SUM(sales)",
        "aggregate": "SUM",
        "column": {"column_name": "sales"},
    }
    form_data = {
        "x_axis_sort": "sales",
        "x_axis_sort_asc": True,
    }
    qd = build_single_query_dict(form_data, ["category"], [metric])
    assert qd["orderby"] == [(metric, True)]


def test_build_single_query_dict_x_axis_sort_with_saved_metric() -> None:
    """Verify build_single_query_dict handles saved string metric in x_axis_sort."""
    form_data = {
        "x_axis_sort": "revenue",
        "x_axis_sort_asc": False,
    }
    qd = build_single_query_dict(form_data, ["category"], ["revenue"])
    assert qd["orderby"] == [("revenue", False)]


def test_build_single_query_dict_x_axis_sort_with_dimension_column() -> None:
    """Verify build_single_query_dict preserves dimension column sort."""
    form_data = {
        "x_axis_sort": "category",
        "x_axis_sort_asc": True,
    }
    qd = build_single_query_dict(form_data, ["category"], ["revenue"])
    assert qd["orderby"] == [("category", True)]


def test_build_single_query_dict_prefers_existing_orderby() -> None:
    """Verify explicit orderby in form_data takes precedence over x_axis_sort."""
    form_data = {
        "orderby": [["count", True]],
        "x_axis_sort": "sales",
        "x_axis_sort_asc": False,
    }
    qd = build_single_query_dict(form_data, ["category"], ["sales"])
    assert qd["orderby"] == [["count", True]]


def test_build_single_query_dict_temporal_chart_guards_against_x_axis_sort() -> None:
    """
    Verify temporal charts do not override chronological order with
    x_axis_sort.
    """
    metric = {
        "label": "SUM(sales)",
        "aggregate": "SUM",
        "column": {"column_name": "sales"},
    }
    # Case 1: is_timeseries flag passed
    form_data = {
        "x_axis": "order_date",
        "x_axis_sort": "SUM(sales)",
        "x_axis_sort_asc": False,
    }
    qd = build_single_query_dict(
        form_data, ["order_date"], [metric], is_timeseries=True
    )
    assert "orderby" not in qd

    # Case 2: granularity_sqla present indicates temporal chart
    form_data_temporal = {
        "viz_type": "echarts_timeseries_line",
        "x_axis": "order_date",
        "granularity_sqla": "order_date",
        "x_axis_sort": "SUM(sales)",
        "x_axis_sort_asc": False,
    }
    qd_temporal = build_single_query_dict(form_data_temporal, ["order_date"], [metric])
    assert "orderby" not in qd_temporal

    # Case 3: time_grain_sqla indicates temporal chart
    form_data_grain = {
        "viz_type": "echarts_timeseries_bar",
        "x_axis": "order_date",
        "granularity_sqla": "order_date",
        "time_grain_sqla": "P1D",
        "x_axis_sort": "SUM(sales)",
        "x_axis_sort_asc": False,
    }
    qd_grain = build_single_query_dict(form_data_grain, ["order_date"], [metric])
    assert "orderby" not in qd_grain


def test_build_query_dicts_from_form_data_xy_bar_with_x_axis_sort() -> None:
    """
    Verify build_query_dicts_from_form_data sets orderby for categorical
    xy bar chart.
    """
    metric = {
        "label": "SUM(sales)",
        "aggregate": "SUM",
        "column": {"column_name": "sales"},
    }
    form_data = {
        "viz_type": "echarts_timeseries_bar",
        "x_axis": "category",
        "metrics": [metric],
        "x_axis_sort": "SUM(sales)",
        "x_axis_sort_asc": False,
    }
    with patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="base",
    ):
        queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert len(queries) == 1
    col = queries[0]["columns"][0]
    assert (
        col if isinstance(col, str) else col.get("sqlExpression") or col.get("label")
    ) == "category"
    assert queries[0]["metrics"] == [metric]
    assert queries[0]["orderby"] == [[metric, False]]


def test_resolve_x_axis_sort_target_case_insensitive_label() -> None:
    """Verify _resolve_x_axis_sort_target matches metric label case-insensitively."""
    metric = {
        "label": "Total Sales",
        "aggregate": "SUM",
        "column": {"column_name": "sales"},
    }
    resolved = _resolve_x_axis_sort_target("total sales", [metric])
    assert resolved == metric


def test_resolve_x_axis_sort_target_case_insensitive_column() -> None:
    """
    Verify _resolve_x_axis_sort_target matches metric column name
    case-insensitively.
    """
    metric = {
        "label": "SUM(sales)",
        "aggregate": "SUM",
        "column": {"column_name": "Sales"},
    }
    resolved = _resolve_x_axis_sort_target("sales", [metric])
    assert resolved == metric


def test_resolve_x_axis_sort_target_sql_expression() -> None:
    """Verify _resolve_x_axis_sort_target matches adhoc SQL expression metric."""
    metric = {
        "expressionType": "SQL",
        "sqlExpression": "COUNT(DISTINCT user_id)",
        "label": "unique_users",
    }
    resolved = _resolve_x_axis_sort_target("count(distinct user_id)", [metric])
    assert resolved == metric


def test_resolve_x_axis_sort_target_string_metric_case_insensitive() -> None:
    """
    Verify _resolve_x_axis_sort_target matches bare string metric
    case-insensitively.
    """
    resolved = _resolve_x_axis_sort_target("totalsales", ["TotalSales"])
    assert resolved == "TotalSales"


def test_build_single_query_dict_x_axis_sort_ignores_unmatched_series_sort() -> None:
    """
    Verify build_single_query_dict does not set orderby when x_axis_sort
    contains a series-sort value (like 'sum' or 'max') that is neither
    a metric nor a column, preventing 'Unknown column used in orderby: sum'.
    """
    metric = {
        "label": "SUM(sales)",
        "aggregate": "SUM",
        "column": {"column_name": "sales"},
    }
    form_data = {
        "x_axis_sort": "sum",
        "x_axis_sort_asc": False,
    }
    qd = build_single_query_dict(form_data, ["category"], [metric])
    assert "orderby" not in qd

    # Also test with 'max'
    form_data_max = {
        "x_axis_sort": "max",
        "x_axis_sort_asc": True,
    }
    qd_max = build_single_query_dict(form_data_max, ["category"], [metric])
    assert "orderby" not in qd_max


def test_build_query_dicts_from_form_data_xy_bar_explore_default_grain() -> None:
    """
    Verify explore default time_grain_sqla ('P1D') on categorical bar chart
    (without granularity_sqla) does not cause x_axis_sort to be dropped.
    """
    metric = {
        "label": "SUM(sales)",
        "aggregate": "SUM",
        "column": {"column_name": "sales"},
    }
    form_data = {
        "viz_type": "echarts_timeseries_bar",
        "x_axis": "category",
        "time_grain_sqla": "P1D",
        "metrics": [metric],
        "x_axis_sort": "SUM(sales)",
        "x_axis_sort_asc": False,
    }
    with patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="base",
    ):
        queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert len(queries) == 1
    col = queries[0]["columns"][0]
    assert (col if isinstance(col, str) else col.get("label")) == "category"
    assert queries[0]["metrics"] == [metric]
    sort_op = {"operation": "sort", "options": {"ascending": False, "by": "SUM(sales)"}}
    assert sort_op in queries[0]["post_processing"]


def test_build_single_query_dict_x_axis_sort_ignored_when_groupby_set() -> None:
    """
    Verify build_single_query_dict does not set orderby from x_axis_sort
    when form_data has groupby set (multi-series chart).
    """
    metric = {
        "label": "SUM(sales)",
        "aggregate": "SUM",
        "column": {"column_name": "sales"},
    }
    form_data = {
        "viz_type": "echarts_timeseries_bar",
        "x_axis_sort": "SUM(sales)",
        "x_axis_sort_asc": False,
        "groupby": ["region"],
    }
    qd = build_single_query_dict(
        form_data,
        columns=["category", "region"],
        metrics=[metric],
    )
    assert "orderby" not in qd


def test_resolve_deck_gl_columns_ignores_cross_filter_column():
    form_data = {
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "cross_filter_column": "region",
    }
    cols = resolve_deck_gl_columns(form_data)
    assert "region" not in cols


def test_build_query_dicts_deck_scatter_always_filters_spatial_nulls(monkeypatch):
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_scatter",
        "spatial": {"type": "latlong", "lonCol": "lon", "latCol": "lat"},
        "filter_nulls": False,
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    null_filters = [
        f for f in queries[0].get("filters", []) if f.get("op") == "IS NOT NULL"
    ]
    # Scatter's frontend builder always adds spatial null filters; unlike
    # GeoJSON and Polygon, it has no filter_nulls control.
    assert null_filters == [
        {"col": "lon", "op": "IS NOT NULL", "val": None},
        {"col": "lat", "op": "IS NOT NULL", "val": None},
    ]


def test_build_query_dicts_deck_path_scalar_size_produces_no_metrics(monkeypatch):
    # deck_path fixture also has size='100' — scalar must not become a metric.
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_path",
        "line_column": "path_col",
        "size": "100",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["metrics"] == []


def test_build_query_dicts_deck_geojson_ignores_time_grain(monkeypatch):
    # GeoJSON's frontend builder preserves base extras but disables time series.
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data = {
        "viz_type": "deck_geojson",
        "geojson": "geometry",
        "granularity_sqla": "ts",
        "time_grain_sqla": "P1D",
        "adhoc_filters": [],
    }

    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert queries[0]["is_timeseries"] is False
    assert queries[0]["extras"]["time_grain_sqla"] == "P1D"


@pytest.mark.parametrize("viz_type", ["histogram_v2", "gantt_chart"])
@pytest.mark.parametrize(
    ("temporal_override", "expected_column"),
    [
        ({}, "other_date"),
        ({"granularity": "end_time"}, "end_time"),
        ({"granularity": None}, None),
    ],
    ids=["legacy", "normalized-override", "normalized-clear"],
)
def test_plugin_query_preserves_temporal_granularity_filter(
    monkeypatch: pytest.MonkeyPatch,
    session: Session,
    viz_type: str,
    temporal_override: dict[str, str | None],
    expected_column: str | None,
) -> None:
    """Plugin queries must apply the time range to the selected date column."""
    from flask import current_app

    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_object_factory import QueryObjectFactory
    from superset.connectors.sqla.models import SqlaTable, TableColumn
    from superset.models.core import Database

    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda *_: "sqlite",
    )
    SqlaTable.metadata.create_all(session.get_bind())
    table = SqlaTable(
        table_name="observations",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        main_dttm_col="start_time",
        columns=[
            TableColumn(column_name="value", type="FLOAT"),
            TableColumn(column_name="task", type="TEXT"),
            TableColumn(column_name="start_time", type="DATETIME", is_dttm=True),
            TableColumn(column_name="end_time", type="DATETIME", is_dttm=True),
            TableColumn(column_name="other_date", type="DATETIME", is_dttm=True),
        ],
    )
    query = build_query_dicts_from_form_data(
        {
            "viz_type": viz_type,
            "column": "value",
            "start_time": "start_time",
            "end_time": "end_time",
            "y_axis": "task",
            "granularity_sqla": "other_date",
            "time_range": "Last week",
            **temporal_override,
        },
        1,
        "table",
    )[0]
    query_object = QueryObjectFactory(current_app.config, MagicMock()).create(
        parent_result_type=ChartDataResultType.FULL,
        datasource_model_instance=table,
        **query,
    )
    sql = table.get_query_str(query_object.to_dict())

    if expected_column is None:
        assert "WHERE" not in sql, sql
    else:
        assert f"WHERE {expected_column} >= " in sql, sql
        assert f"{expected_column} < " in sql, sql
    assert query.get("granularity") == expected_column


@pytest.mark.parametrize("groupby", [[], ["region"]])
@pytest.mark.parametrize("having", [False, True])
def test_histogram_query_matches_frontend_contract(
    monkeypatch: pytest.MonkeyPatch, groupby: list[str], having: bool
) -> None:
    """Histogram queries select raw observations and run the binning operator."""
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda *_: "base",
    )
    form_data = {
        "viz_type": "histogram_v2",
        "column": "value",
        "groupby": groupby,
        "bins": 3,
        "normalize": True,
        "cumulative": True,
        "row_limit": 100,
        "adhoc_filters": [
            {
                "clause": "HAVING",
                "expressionType": "SQL",
                "sqlExpression": "COUNT(*) > 0",
            }
        ]
        if having
        else [],
    }
    query = build_query_dicts_from_form_data(form_data, 1, "table")[0]
    assert query["columns"] == [*groupby, "value"]
    # Without HAVING, metrics stay unset so the query does not GROUP BY.
    assert ("metrics" in query) is having
    assert bool(query.get("metrics")) is having
    assert query["post_processing"] == [
        {
            "operation": "histogram",
            "options": {
                "column": "value",
                "groupby": groupby,
                "bins": 3,
                "normalize": True,
                "cumulative": True,
            },
        }
    ]
    assert query["row_limit"] == 100


@pytest.mark.parametrize("axis_key", ["x_axis", "granularity_sqla"])
def test_waterfall_query_preserves_category_and_order(
    monkeypatch: pytest.MonkeyPatch, axis_key: str
) -> None:
    """Waterfall queries retain the axis and breakdown instead of a grand total."""
    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda *_: "base",
    )
    query = build_query_dicts_from_form_data(
        {
            "viz_type": "waterfall",
            axis_key: "category",
            "groupby": ["region"],
            "metric": "revenue",
            "row_limit": 20,
        },
        1,
        "table",
    )[0]
    assert query["columns"] == [
        {
            "columnType": "BASE_AXIS",
            "sqlExpression": "category",
            "label": "category",
            "expressionType": "SQL",
            "isColumnReference": True,
        }
        if axis_key == "x_axis"
        else "category",
        "region",
    ]
    assert query["metrics"] == ["revenue"]
    assert query["orderby"] == [["category", True], ["region", True]]


@pytest.mark.parametrize("legacy_axis", [False, True])
@pytest.mark.parametrize("time_grain", ["P1M", None])
def test_waterfall_query_preserves_temporal_binding(
    monkeypatch: pytest.MonkeyPatch, legacy_axis: bool, time_grain: str | None
) -> None:
    """A typed Waterfall's grain stays bound to its selected temporal column."""
    from superset.mcp_service.chart.chart_utils import map_waterfall_config
    from superset.mcp_service.chart.schemas import WaterfallChartConfig

    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda *_: "base",
    )
    form_data = map_waterfall_config(
        WaterfallChartConfig.model_validate(
            {
                "x_axis": {"name": "event_time"},
                "metric": {"name": "revenue", "aggregate": "SUM"},
                "breakdown": {"name": "region"},
                "time_grain": time_grain,
            }
        )
    )
    if legacy_axis:
        form_data["granularity_sqla"] = form_data.pop("x_axis")

    query = build_query_dicts_from_form_data(form_data, 1, "table")[0]

    assert query["columns"] == [
        "event_time"
        if legacy_axis
        else {
            "columnType": "BASE_AXIS",
            "sqlExpression": "event_time",
            "label": "event_time",
            "expressionType": "SQL",
            "isColumnReference": True,
            **({"timeGrain": time_grain} if time_grain else {}),
        },
        "region",
    ]
    assert query["orderby"] == [["event_time", True], ["region", True]]
    assert query["metrics"] == [form_data["metric"]]
    if time_grain or legacy_axis:
        assert query["granularity"] == "event_time"
    else:
        assert "granularity" not in query
    assert query.get("extras", {}).get("time_grain_sqla") == time_grain


@pytest.mark.parametrize(
    "extra_metric", [{}, {"line_width": "count"}, {"breakpoint_metric": "count"}]
)
def test_deck_path_metric_keeps_canonical_path_grouping(
    monkeypatch: pytest.MonkeyPatch, session: Session, extra_metric: dict[str, str]
) -> None:
    """Fallback Path SQL groups by paths even when aggregate metrics are present."""
    from flask import current_app

    from superset.common.chart_data import ChartDataResultType
    from superset.common.query_object_factory import QueryObjectFactory
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.models.core import Database

    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda *_: "sqlite",
    )
    SqlaTable.metadata.create_all(session.get_bind())
    table = SqlaTable(
        table_name="paths",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        columns=[TableColumn(column_name="path", type="TEXT")],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
    )
    query = build_query_dicts_from_form_data(
        {
            "viz_type": "deck_path",
            "line_column": "path",
            "metric": "count",
            **extra_metric,
        },
        1,
        "table",
    )[0]
    query_object = QueryObjectFactory(current_app.config, MagicMock()).create(
        parent_result_type=ChartDataResultType.FULL,
        datasource_model_instance=table,
        **query,
    )
    assert query_object.columns == ["path"]
    sql = table.get_query_str(query_object.to_dict())
    assert "GROUP BY path" in sql, sql
    assert "COUNT(*)" in sql, sql


@pytest.fixture(autouse=True)
def dashboard_access_filter_passthrough():
    """These tests mock the session, so the access filter has nothing to query.

    ``test_chart_dashboards.py`` runs the real filter against a database.
    """
    with patch(
        "superset.dashboards.filters.DashboardAccessFilter.apply",
        side_effect=lambda query, _value: query,
    ):
        yield


def _setup_dashboard_mock(mock_db, json_metadata, position_json="{}", chart_id=1):
    """Wire a mock db to return a Dashboard with the given fields."""
    dashboard = MagicMock()
    dashboard.json_metadata = json_metadata
    dashboard.position_json = position_json
    slc = MagicMock()
    slc.id = chart_id
    dashboard.slices = [slc]
    query_chain = mock_db.session.query.return_value
    query_chain.filter_by.return_value.one_or_none.return_value = dashboard


@patch("superset.security_manager", MagicMock())
@patch("superset.db")
def test_build_applied_dashboard_filters_malformed_json_metadata(
    mock_db,
):
    _setup_dashboard_mock(mock_db, json_metadata="not valid json {{{")
    result = build_applied_dashboard_filters(dashboard_id=1, chart_id=1)
    assert result is None


@patch("superset.security_manager", MagicMock())
@patch("superset.db")
def test_build_applied_dashboard_filters_json_metadata_is_array(
    mock_db,
):
    _setup_dashboard_mock(mock_db, json_metadata="[1, 2, 3]")
    result = build_applied_dashboard_filters(dashboard_id=1, chart_id=1)
    assert result is None


@patch("superset.security_manager", MagicMock())
@patch("superset.db")
def test_build_applied_dashboard_filters_json_metadata_is_string(
    mock_db,
):
    _setup_dashboard_mock(mock_db, json_metadata='"just a string"')
    result = build_applied_dashboard_filters(dashboard_id=1, chart_id=1)
    assert result is None


@patch("superset.security_manager", MagicMock())
@patch("superset.db")
def test_build_applied_dashboard_filters_null_native_filter_configuration(
    mock_db,
):
    _setup_dashboard_mock(
        mock_db, json_metadata='{"native_filter_configuration": null}'
    )
    result = build_applied_dashboard_filters(dashboard_id=1, chart_id=1)
    assert result == []


@patch("superset.security_manager", MagicMock())
@patch("superset.db")
def test_build_applied_dashboard_filters_skips_entries_that_are_not_objects(
    mock_db,
):
    _setup_dashboard_mock(
        mock_db,
        json_metadata='{"native_filter_configuration": ["stray", {"type": "DIVIDER"}]}',
    )
    result = build_applied_dashboard_filters(dashboard_id=1, chart_id=1)
    assert result == []


@patch("superset.security_manager", MagicMock())
@patch("superset.db")
def test_build_applied_dashboard_filters_non_list_native_filter_configuration(
    mock_db,
):
    _setup_dashboard_mock(mock_db, json_metadata='{"native_filter_configuration": {}}')
    result = build_applied_dashboard_filters(dashboard_id=1, chart_id=1)
    assert result is None


@patch("superset.security_manager", MagicMock())
@patch("superset.db")
def test_build_applied_dashboard_filters_malformed_position_json(
    mock_db,
):
    native_filter = {
        "id": "NATIVE_FILTER-1",
        "name": "Country",
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "targets": [{"column": {"name": "country"}, "datasetId": 7}],
    }
    _setup_dashboard_mock(
        mock_db,
        json_metadata=json.dumps({"native_filter_configuration": [native_filter]}),
        position_json="not valid json {{{",
    )
    result = build_applied_dashboard_filters(dashboard_id=1, chart_id=1)
    assert result is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"scope": None},
        {"defaultDataMask": None},
        {"targets": [None]},
    ],
)
@patch("superset.security_manager", MagicMock())
@patch("superset.db")
def test_build_applied_dashboard_filters_null_filter_subfield(mock_db, overrides):
    native_filter = {
        "id": "NATIVE_FILTER-1",
        "name": "Country",
        "type": "NATIVE_FILTER",
        "filterType": "filter_select",
        "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
        "targets": [{"column": {"name": "country"}, "datasetId": 7}],
        "defaultDataMask": {},
        **overrides,
    }
    _setup_dashboard_mock(
        mock_db,
        json_metadata=json.dumps({"native_filter_configuration": [native_filter]}),
    )
    result = build_applied_dashboard_filters(dashboard_id=1, chart_id=1)
    assert result is None


def test_build_query_dicts_from_form_data_passes_enum_values_as_strings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enum members in form_data reach the query as plain strings.

    Template rendering rejects non-primitive context values, so an enum a mapper
    forgets to unwrap must not leak into queries. Caller-owned data is preserved.
    """
    from copy import deepcopy
    from enum import Enum

    from superset.constants import TimeGrain

    class _FutureEnum(Enum):
        VALUE = "future"

    monkeypatch.setattr(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        lambda datasource_id, datasource_type: "base",
    )
    form_data: dict[str, Any] = {
        "viz_type": "table",
        "query_mode": "aggregate",
        "groupby": ["state"],
        "metrics": ["count"],
        "adhoc_filters": [],
        "granularity_sqla": "ds",
        "time_grain_sqla": TimeGrain.MONTH,
        "future_option": [{"nested": _FutureEnum.VALUE}],
    }

    original_form_data = deepcopy(form_data)
    queries = build_query_dicts_from_form_data(form_data, 1, "table")

    assert form_data == original_form_data
    grain = queries[0]["extras"]["time_grain_sqla"]
    assert grain == "P1M"
    assert type(grain) is str
    assert form_data["time_grain_sqla"] is TimeGrain.MONTH
    assert form_data["future_option"][0]["nested"] is _FutureEnum.VALUE


@pytest.mark.parametrize("group_temporal", [False, True])
@pytest.mark.parametrize("path", ["form_data", "saved_query_context"])
@pytest.mark.parametrize(
    "key,column,value",
    [
        ("time_grain_sqla", "__time_grain", "P1D"),
        ("granularity_sqla", "__time_col", "ship_date"),
    ],
)
def test_time_override_requires_effective_temporal_grouping(
    session: Session, group_temporal: bool, path: str, key: str, column: str, value: str
) -> None:
    """Only grains that change compiled SQL receive engine confirmation."""
    from superset.charts.schemas import ChartDataQueryObjectSchema
    from superset.common.query_actions import _filter_status
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.mcp_service.common.result_evidence import (
        chart_filter_statuses,
        strict_filter_error,
    )
    from superset.models.core import Database

    SqlaTable.metadata.create_all(session.get_bind())
    dataset = SqlaTable(
        id=7,
        table_name="orders",
        columns=[
            TableColumn(column_name="order_date", is_dttm=1, type="TIMESTAMP"),
            TableColumn(column_name="ship_date", is_dttm=1, type="TIMESTAMP"),
            TableColumn(column_name="region", type="VARCHAR"),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
        main_dttm_col="order_date",
        database=Database(id=1, database_name="db", sqlalchemy_uri="sqlite://"),
    )
    temporal_column = value if key == "granularity_sqla" else "order_date"
    dimensions = [temporal_column] if group_temporal else ["region"]
    extra_form_data = {key: value}
    with patch(
        "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
        return_value="sqlite",
    ):
        if path == "form_data":
            queries = build_query_dicts_from_form_data(
                {
                    "viz_type": "table",
                    "datasource": "7__table",
                    "metrics": ["count"],
                    "groupby": dimensions,
                    "granularity_sqla": "order_date",
                    "time_grain_sqla": "P1W",
                    "adhoc_filters": [],
                },
                7,
                "table",
                extra_form_data=extra_form_data,
            )
        else:
            queries = [
                {
                    "columns": dimensions,
                    "metrics": ["count"],
                    "granularity": "order_date",
                    "extras": {"time_grain_sqla": "P1W"},
                    "filters": [],
                }
            ]
            merge_extra_form_data_filters_into_query(
                queries[0], extra_form_data, 7, "table"
            )

    reports = []
    for query in queries:
        loaded = ChartDataQueryObjectSchema().load(query)
        query_object = QueryObject(datasource=dataset, **loaded)
        sql = dataset.get_query_str(query_object.to_dict())
        if key == "time_grain_sqla":
            query_object.extras["time_grain_sqla"] = "P1W"
            weekly_sql = dataset.get_query_str(query_object.to_dict())
            assert (sql != weekly_sql) is group_temporal
            query_object.extras["time_grain_sqla"] = value
        reports.append(_filter_status(dataset, query_object, [], []))

    statuses = chart_filter_statuses(extra_form_data, reports)
    effective = group_temporal or key == "granularity_sqla"
    expected = "applied" if effective else "unresolved"
    assert [(status.col, status.status) for status in statuses] == [(column, expected)]
    assert (strict_filter_error(statuses) is None) is effective


@pytest.mark.parametrize(
    "shape,effective",
    [
        ({"is_timeseries": True}, True),
        ({"columns": ["__timestamp"]}, True),
        ({"columns": ["__timestamp"], "is_timeseries": False}, False),
        ({"columns": ["order_date"], "metrics": ["count"]}, True),
        ({"groupby": ["order_date"], "metrics": ["count"]}, True),
        ({"groupby": ["order_date"]}, False),
        ({"columns": ["__timestamp"], "groupby": ["region"]}, False),
        ({"columns": ["order_date"]}, False),
        ({"columns": ["region"], "metrics": ["count"]}, False),
        ({"is_timeseries": True, "granularity": None}, False),
    ],
)
def test_time_grain_marker_requires_consuming_query_shape(
    shape: dict[str, Any], effective: bool
) -> None:
    """Raw temporal columns and inherited markers cannot prove grain use."""
    from superset.mcp_service.chart.chart_helpers import record_applied_time_overrides

    query = {
        "granularity": "order_date",
        "extras": {"time_grain_sqla": "P1D"},
        "applied_time_extras": {"__time_grain": "P1W", "__time_col": "order_date"},
        **shape,
    }
    record_applied_time_overrides(query, {"time_grain_sqla": "P1D"})
    assert query["applied_time_extras"].get("__time_grain") == (
        "P1D" if effective else None
    )
    assert query["applied_time_extras"]["__time_col"] == "order_date"


@pytest.mark.parametrize("viz_type", ["waterfall", "echarts_timeseries_line"])
@pytest.mark.parametrize("path", ["form_data", "saved_query_context"])
@pytest.mark.parametrize("custom_sql", [False, True])
def test_modern_axis_time_grain_override_is_applied(
    session: Session, viz_type: str, path: str, custom_sql: bool
) -> None:
    """Strict mode accepts axis grains that change SQL and SQLite buckets."""
    import sqlite3

    from superset.charts.schemas import ChartDataQueryObjectSchema
    from superset.common.query_actions import _get_query
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.mcp_service.common.result_evidence import (
        chart_filter_statuses,
        strict_filter_error,
    )
    from superset.models.core import Database
    from superset.utils.core import GenericDataType

    SqlaTable.metadata.create_all(session.get_bind())
    dataset = SqlaTable(
        id=7,
        table_name="orders",
        columns=[TableColumn(column_name="order_date", is_dttm=1, type="TIMESTAMP")],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
        main_dttm_col="order_date",
        database=Database(id=1, database_name="db", sqlalchemy_uri="sqlite://"),
    )
    form_data = {
        "viz_type": viz_type,
        "datasource": "7__table",
        "x_axis": (
            {
                "expressionType": "SQL",
                "sqlExpression": "datetime(order_date)",
                "label": "custom_date",
            }
            if custom_sql
            else "order_date"
        ),
        "metric": "count",
        "metrics": ["count"],
        "time_grain_sqla": "P1M",
        "adhoc_filters": [],
    }
    sql_by_grain: dict[str, str] = {}
    reports_by_grain: dict[str, list[dict[str, Any]]] = {}
    for grain in ("P1D", "P1W"):
        extra_form_data = {"time_grain_sqla": grain}
        with patch(
            "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
            return_value="sqlite",
        ):
            queries = build_query_dicts_from_form_data(
                form_data,
                7,
                "table",
                extra_form_data=extra_form_data if path == "form_data" else None,
            )
            if path == "saved_query_context":
                for query in queries:
                    merge_extra_form_data_filters_into_query(
                        query, extra_form_data, 7, "table"
                    )

        assert len(queries) == 1
        query = queries[0]
        assert not query.get("granularity")
        assert not query.get("is_timeseries")
        assert query["columns"][0]["columnType"] == "BASE_AXIS"
        assert query["columns"][0]["timeGrain"] == grain
        loaded = ChartDataQueryObjectSchema().load(query)
        query_object = QueryObject(datasource=dataset, **loaded)
        with patch.object(
            SqlaTable,
            "_probe_adhoc_column",
            return_value=[
                {
                    "is_dttm": True,
                    "type": "TIMESTAMP",
                    "type_generic": GenericDataType.TEMPORAL,
                }
            ],
        ):
            report = _get_query(MagicMock(datasource=dataset), query_object, False)
        sql_by_grain[grain] = report["query"]
        reports_by_grain[grain] = [report]

    assert sql_by_grain["P1D"] != sql_by_grain["P1W"]
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE orders (order_date TIMESTAMP)")
        connection.executemany(
            "INSERT INTO orders VALUES (?)",
            [
                ("2025-01-06 12:00:00",),
                ("2025-01-06 17:00:00",),
                ("2025-01-07 12:00:00",),
            ],
        )
        for grain, counts in (("P1D", [1, 2]), ("P1W", [3])):
            rows = connection.execute(sql_by_grain[grain]).fetchall()
            assert sorted(row[1] for row in rows) == counts
            statuses = chart_filter_statuses(
                {"time_grain_sqla": grain}, reports_by_grain[grain]
            )
            assert [(status.col, status.status) for status in statuses] == [
                ("__time_grain", "applied")
            ]
            assert strict_filter_error(statuses) is None


@pytest.mark.parametrize("viz_type", ["waterfall", "echarts_timeseries_line"])
@pytest.mark.parametrize("path", ["form_data", "saved_query_context"])
@pytest.mark.parametrize("custom_sql", [False, True])
def test_categorical_axis_time_grain_override_is_unresolved(
    session: Session, viz_type: str, path: str, custom_sql: bool
) -> None:
    """An unrelated temporal column cannot confirm a categorical axis grain."""
    import sqlite3

    from superset.charts.schemas import ChartDataQueryObjectSchema
    from superset.common.query_actions import _get_query
    from superset.common.query_object import QueryObject
    from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
    from superset.mcp_service.common.result_evidence import (
        chart_filter_statuses,
        strict_filter_error,
    )
    from superset.models.core import Database
    from superset.utils.core import GenericDataType

    SqlaTable.metadata.create_all(session.get_bind())
    dataset = SqlaTable(
        id=7,
        table_name="orders",
        columns=[
            TableColumn(column_name="order_date", is_dttm=1, type="TIMESTAMP"),
            TableColumn(column_name="region", type="VARCHAR"),
        ],
        metrics=[SqlMetric(metric_name="count", expression="COUNT(*)")],
        main_dttm_col="order_date",
        database=Database(id=1, database_name="db", sqlalchemy_uri="sqlite://"),
    )
    form_data = {
        "viz_type": viz_type,
        "datasource": "7__table",
        "x_axis": (
            {
                "expressionType": "SQL",
                "sqlExpression": "UPPER(region)",
                "label": "region_upper",
            }
            if custom_sql
            else "region"
        ),
        "metric": "count",
        "metrics": ["count"],
        "time_grain_sqla": "P1M",
        "adhoc_filters": [],
    }
    sql_by_grain: dict[str, str] = {}
    reports_by_grain: dict[str, list[dict[str, Any]]] = {}
    for grain in ("P1D", "P1W"):
        extra_form_data = {"time_grain_sqla": grain}
        with patch(
            "superset.mcp_service.chart.chart_helpers.resolve_datasource_engine",
            return_value="sqlite",
        ):
            queries = build_query_dicts_from_form_data(
                form_data,
                7,
                "table",
                extra_form_data=extra_form_data if path == "form_data" else None,
            )
            if path == "saved_query_context":
                for query in queries:
                    merge_extra_form_data_filters_into_query(
                        query, extra_form_data, 7, "table"
                    )

        assert len(queries) == 1
        query = queries[0]
        assert not query.get("granularity")
        assert not query.get("is_timeseries")
        assert query["columns"][0]["columnType"] == "BASE_AXIS"
        assert query["columns"][0]["timeGrain"] == grain
        loaded = ChartDataQueryObjectSchema().load(query)
        query_object = QueryObject(datasource=dataset, **loaded)
        with patch.object(
            SqlaTable,
            "_probe_adhoc_column",
            return_value=[
                {
                    "is_dttm": False,
                    "type": "VARCHAR",
                    "type_generic": GenericDataType.STRING,
                }
            ],
        ):
            report = _get_query(MagicMock(datasource=dataset), query_object, False)
        sql_by_grain[grain] = report["query"]
        reports_by_grain[grain] = [report]

    assert sql_by_grain["P1D"] == sql_by_grain["P1W"]
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE TABLE orders (region VARCHAR)")
        connection.executemany(
            "INSERT INTO orders VALUES (?)",
            [
                ("east",),
                ("east",),
                ("west",),
            ],
        )
        for grain, counts in (("P1D", [1, 2]), ("P1W", [1, 2])):
            rows = connection.execute(sql_by_grain[grain]).fetchall()
            assert sorted(row[1] for row in rows) == counts
            statuses = chart_filter_statuses(
                {"time_grain_sqla": grain}, reports_by_grain[grain]
            )
            assert [(status.col, status.status) for status in statuses] == [
                ("__time_grain", "unresolved")
            ]
            assert strict_filter_error(statuses) is not None


@pytest.mark.parametrize("column_type", ["BASE_AXIS", "SERIES", None])
@pytest.mark.parametrize("axis_grain", ["P1D", "P1W", None])
@pytest.mark.parametrize("column_key", ["columns", "groupby"])
@pytest.mark.parametrize("extras_grain", ["P1D", "P1W", None])
def test_time_grain_marker_uses_consumed_axis_grain(
    column_type: str | None,
    axis_grain: str | None,
    column_key: str,
    extras_grain: str | None,
) -> None:
    """Only matching BASE_AXIS grains count, independent of extras or position."""
    from superset.mcp_service.chart.chart_helpers import record_applied_time_overrides

    query: dict[str, Any] = {
        column_key: [
            "region",
            {
                "columnType": column_type,
                "sqlExpression": "order_date",
                "label": "order_date",
                "expressionType": "SQL",
                "timeGrain": axis_grain,
            },
        ],
        "extras": {"time_grain_sqla": extras_grain},
        "applied_time_extras": {"__time_grain": "P1W"},
    }
    record_applied_time_overrides(query, {"time_grain_sqla": "P1D"})
    assert query["applied_time_extras"].get("__time_grain") == (
        "P1D" if column_type == "BASE_AXIS" and axis_grain == "P1D" else None
    )


def test_dashboard_metric_expression_describes_provider_definition() -> None:
    """Dashboard metadata must not promise SQL for provider expressions."""
    from superset.mcp_service.dashboard.schemas import DashboardDatasetMetric

    description = DashboardDatasetMetric.model_fields["expression"].description
    assert description is not None
    assert "provider" in description
    assert "may not be SQL" in description
