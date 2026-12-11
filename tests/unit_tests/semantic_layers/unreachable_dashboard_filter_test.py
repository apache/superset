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

"""Dashboard filters a chart's metrics can't reach are reported, not sent.

A semantic view can offer dimensions that only some of its metrics reach. A
dashboard filter on such a dimension can't constrain the receiving chart, so
it is skipped and reported as rejected (the dashboard's "not applied"
indicator) instead of being sent to the provider, which would refuse it.
"""

from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, PropertyMock

import pyarrow as pa
import pytest
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from superset_core.semantic_layers.types import (
    Dimension,
    Filter,
    Metric,
    Operator,
    SemanticQuery,
    SemanticResult,
)
from superset_core.semantic_layers.view import SemanticViewFeature
from werkzeug.test import TestResponse

from superset.semantic_layers.mapper import map_query_object, ValidatedQueryObject
from superset.semantic_layers.models import SemanticView
from superset.utils.core import QueryObjectFilterClause

CATEGORY: Dimension = Dimension("category", "category", pa.string())
ORDERED_AT: Dimension = Dimension("ordered_at", "ordered_at", pa.timestamp("ms"))
REGION: Dimension = Dimension("region", "region", pa.string())
# Offered by the view, but not reachable from the chart's metric.
LOCATION: Dimension = Dimension("location", "location", pa.string())
TOTAL: Metric = Metric("total_amount", "total_amount", pa.int64(), "SUM(amount)")
MARGIN: Metric = Metric("margin", "margin", pa.int64(), "SUM(margin)")
REACHABILITY: frozenset[SemanticViewFeature] = frozenset(
    {SemanticViewFeature.FILTER_REACHABILITY}
)


@pytest.fixture
def semantic_view(mocker: MockerFixture) -> tuple[SemanticView, MagicMock]:
    """Use real host metadata and query mapping with an observable provider."""
    implementation: MagicMock = MagicMock(selection_identity_version=None)
    implementation.uid.return_value = "unreachable-filter-view"
    implementation.features = REACHABILITY
    implementation.get_dimensions.return_value = {
        CATEGORY,
        REGION,
        LOCATION,
        ORDERED_AT,
    }
    implementation.get_metrics.return_value = {TOTAL, MARGIN}
    implementation.get_compatible_dimensions.return_value = {CATEGORY, REGION}
    implementation.get_table.return_value = SemanticResult(
        requests=[],
        results=pa.table({"category": ["Books"], "total_amount": [7]}),
    )
    view: SemanticView = SemanticView(id=74, name="Orders", cache_timeout=-1)
    mocker.patch.object(
        SemanticView,
        "implementation",
        new_callable=PropertyMock,
        return_value=implementation,
    )
    mocker.patch.object(
        SemanticView,
        "result_cache_version",
        new_callable=PropertyMock,
        return_value=None,
    )
    mocker.patch.object(
        SemanticView,
        "metadata_generation",
        new_callable=PropertyMock,
        return_value="unreachable-filter-test-generation",
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(SemanticView, "raise_for_access")
    return view, implementation


@pytest.fixture
def provider(semantic_view: tuple[SemanticView, MagicMock]) -> MagicMock:
    return semantic_view[1]


def _request(
    filters: list[QueryObjectFilterClause],
    *,
    metrics: list[str] | None = None,
    **query: Any,
) -> dict[str, Any]:
    """Build an ordinary synchronous JSON chart-data request."""
    return {
        "datasource": {"id": 74, "type": "semantic_view"},
        "queries": [
            {
                "columns": ["category"],
                "metrics": ["total_amount"] if metrics is None else metrics,
                "filters": filters,
                **query,
            },
        ],
        "result_type": "full",
        "result_format": "json",
    }


def _filtered_columns(filters: Any) -> set[str]:
    """Names of the dimensions a set of provider filters constrains."""
    return {
        flt.column.name
        for flt in filters or ()
        if isinstance(flt, Filter) and flt.column is not None
    }


def _sent_query(provider: MagicMock) -> SemanticQuery:
    provider.get_table.assert_called_once()
    return provider.get_table.call_args.args[0]


def test_unreachable_dashboard_filter_is_reported_not_applied(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """The chart renders, the filter is rejected and the provider never sees it."""
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [
                {"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True},
                {"col": "region", "op": "IN", "val": ["East"], "isExtra": True},
            ]
        ),
    )

    assert response.status_code == 200, response.json
    assert response.json is not None
    result: dict[str, Any] = response.json["result"][0]
    assert result["data"] == [{"category": "Books", "total_amount": 7}]
    assert result["rejected_filter_columns"] == ["location"]
    assert result["rejected_filters"] == [
        {"column": "location", "reason": "not_in_datasource"}
    ]
    assert result["applied_filters"] == [{"column": "region"}]
    assert _filtered_columns(_sent_query(provider).filters) == {"region"}
    provider.get_compatible_dimensions.assert_called_once_with({TOTAL}, set())


def test_reachable_dashboard_filter_is_applied(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """A dashboard filter the metrics reach is sent and reported applied."""
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [{"col": "region", "op": "IN", "val": ["East"], "isExtra": True}]
        ),
    )

    assert response.status_code == 200, response.json
    assert response.json is not None
    result: dict[str, Any] = response.json["result"][0]
    assert result["rejected_filter_columns"] == []
    assert result["applied_filters"] == [{"column": "region"}]
    assert _filtered_columns(_sent_query(provider).filters) == {"region"}


def test_chart_defined_filter_on_unreachable_dimension_is_still_sent(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """Dropping the chart's own predicate would widen its results silently."""
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request([{"col": "location", "op": "IN", "val": ["Brooklyn"]}]),
    )

    assert response.status_code == 200, response.json
    assert _filtered_columns(_sent_query(provider).filters) == {"location"}
    provider.get_compatible_dimensions.assert_not_called()


def test_chart_filter_keeps_a_shared_column_when_the_dashboard_one_is_skipped(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """Only the dashboard clause is skipped; the chart's own clause still goes."""
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [
                {"col": "location", "op": "IN", "val": ["Queens"]},
                {"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True},
            ]
        ),
    )

    assert response.status_code == 200, response.json
    sent: set[Any] = {
        flt.value
        for flt in _sent_query(provider).filters or ()
        if isinstance(flt, Filter) and flt.column == LOCATION
    }
    assert sent == {frozenset({"Queens"})}
    assert response.json is not None
    result: dict[str, Any] = response.json["result"][0]
    # The chart's own clause applied; the dashboard's clause did not.
    assert result["applied_filters"] == [{"column": "location"}]
    assert result["rejected_filter_columns"] == ["location"]


def test_group_limit_inherits_filters_without_the_unreachable_one(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """The series-limit subquery inherits the main query's filters."""
    provider.features = REACHABILITY | {SemanticViewFeature.GROUP_LIMIT}
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [
                {"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True},
                {"col": "region", "op": "IN", "val": ["East"], "isExtra": True},
            ],
            series_limit=1,
            series_columns=["category"],
        ),
    )

    assert response.status_code == 200, response.json
    query: SemanticQuery = _sent_query(provider)
    assert _filtered_columns(query.filters) == {"region"}
    assert query.group_limit is not None
    assert query.group_limit.filters is None


def test_separate_group_limit_filters_skip_the_unreachable_dashboard_filter(
    semantic_view: tuple[SemanticView, MagicMock],
) -> None:
    """Separate inner time bounds rebuild the filters; the skip still holds."""
    view, implementation = semantic_view
    implementation.features = REACHABILITY | {SemanticViewFeature.GROUP_LIMIT}
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=view,
        columns=["category"],
        metrics=["total_amount"],
        series_limit=1,
        series_columns=["category"],
        inner_from_dttm=datetime(2025, 10, 1),
        inner_to_dttm=datetime(2025, 10, 2),
        filters=[
            {"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True},
            {"col": "region", "op": "IN", "val": ["East"], "isExtra": True},
        ],
    )

    (query,) = map_query_object(query_object)

    assert _filtered_columns(query.filters) == {"region"}
    assert query.group_limit is not None
    assert query.group_limit.filters is not None
    assert _filtered_columns(query.group_limit.filters) == {"region"}


def test_query_without_metrics_applies_dashboard_filters(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """With no metric selected, every view dimension is reachable."""
    provider.get_table.return_value = SemanticResult(
        requests=[], results=pa.table({"category": ["Books"]})
    )
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [{"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True}],
            metrics=[],
        ),
    )

    assert response.status_code == 200, response.json
    assert response.json is not None
    assert response.json["result"][0]["rejected_filter_columns"] == []
    assert _filtered_columns(_sent_query(provider).filters) == {"location"}
    provider.get_compatible_dimensions.assert_not_called()


def test_compatibility_failure_fails_the_chart_instead_of_dropping_filters(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """Without a reachability answer nothing is skipped or queried."""
    provider.get_compatible_dimensions.side_effect = RuntimeError("listing failed")
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [{"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True}]
        ),
    )

    # A provider fault: the generic backend error, without the provider's text.
    assert response.status_code == 500
    assert "listing failed" not in response.get_data(as_text=True)
    provider.get_table.assert_not_called()


def test_without_the_reachability_feature_dashboard_filters_are_sent(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """A compatibility answer only means reachability when the provider says so.

    Some providers narrow the dimension picker for other reasons (for example
    drill-down members); their dashboard filters keep being applied.
    """
    provider.features = frozenset()
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [{"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True}]
        ),
    )

    assert response.status_code == 200, response.json
    assert response.json is not None
    assert response.json["result"][0]["rejected_filter_columns"] == []
    assert _filtered_columns(_sent_query(provider).filters) == {"location"}
    provider.get_compatible_dimensions.assert_not_called()


def test_dashboard_time_range_is_never_skipped(
    semantic_view: tuple[SemanticView, MagicMock],
) -> None:
    """Time bounds also reach the query through the time axis, so a dashboard
    time range is sent unchanged rather than reported not applied."""
    view, implementation = semantic_view
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=view,
        columns=["category"],
        metrics=["total_amount"],
        from_dttm=datetime(2025, 10, 1),
        to_dttm=datetime(2025, 11, 1),
        filters=[
            {
                "col": "ordered_at",
                "op": "TEMPORAL_RANGE",
                "val": "2025-10-01 : 2025-11-01",
                "isExtra": True,
            },
        ],
    )

    (query,) = map_query_object(query_object)

    assert "ordered_at" in _filtered_columns(query.filters)
    implementation.get_compatible_dimensions.assert_not_called()


def test_reachability_includes_the_series_ranking_metric(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """The series-limit subquery inherits the filters, so its metric must reach them."""
    provider.features = REACHABILITY | {SemanticViewFeature.GROUP_LIMIT}
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [{"col": "region", "op": "IN", "val": ["East"], "isExtra": True}],
            series_limit=1,
            series_columns=["category"],
            series_limit_metric="margin",
        ),
    )

    assert response.status_code == 200, response.json
    provider.get_compatible_dimensions.assert_called_once_with({TOTAL, MARGIN}, set())


def test_answer_missing_the_charts_own_dimensions_skips_nothing(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """An answer that omits the chart's own grouping can't be a reachability
    answer, so dashboard filters are sent rather than silently skipped."""
    provider.get_compatible_dimensions.return_value = set()
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [{"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True}]
        ),
    )

    assert response.status_code == 200, response.json
    assert response.json is not None
    assert response.json["result"][0]["rejected_filter_columns"] == []
    assert _filtered_columns(_sent_query(provider).filters) == {"location"}


def test_time_offset_queries_skip_the_unreachable_dashboard_filter(
    semantic_view: tuple[SemanticView, MagicMock],
) -> None:
    """Every comparison query is filtered like the main query."""
    view, _ = semantic_view
    query_object: ValidatedQueryObject = ValidatedQueryObject(
        datasource=view,
        columns=["category"],
        metrics=["total_amount"],
        time_offsets=["1 year ago"],
        filters=[
            {"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True},
            {"col": "region", "op": "IN", "val": ["East"], "isExtra": True},
        ],
    )

    queries = map_query_object(query_object)

    assert len(queries) == 2
    assert [_filtered_columns(query.filters) for query in queries] == [
        {"region"},
        {"region"},
    ]


def test_time_range_stays_when_another_dashboard_clause_on_its_column_is_skipped(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """Skipping is per clause: the column's time range still constrains."""
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [
                {"col": "ordered_at", "op": "IS NOT NULL", "isExtra": True},
                {
                    "col": "ordered_at",
                    "op": "TEMPORAL_RANGE",
                    "val": "2025-10-01 : 2025-11-01",
                    "isExtra": True,
                },
            ]
        ),
    )

    assert response.status_code == 200, response.json
    sent: list[Filter] = [
        flt
        for flt in _sent_query(provider).filters or ()
        if isinstance(flt, Filter) and flt.column == ORDERED_AT
    ]
    assert sent
    assert Operator.IS_NOT_NULL not in {flt.operator for flt in sent}
    assert response.json is not None
    result: dict[str, Any] = response.json["result"][0]
    assert result["rejected_filter_columns"] == ["ordered_at"]
    assert {"column": "ordered_at"} in result["applied_filters"]


@pytest.mark.parametrize(
    "limit",
    [{"series_limit": 0}, {"series_limit": 1}],
    ids=["no limit", "no series columns"],
)
def test_inactive_ranking_metric_does_not_narrow_reachability(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
    limit: dict[str, Any],
) -> None:
    """A saved ranking metric only counts when a series-limit query runs."""
    provider.features = REACHABILITY | {SemanticViewFeature.GROUP_LIMIT}
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [{"col": "region", "op": "IN", "val": ["East"], "isExtra": True}],
            series_limit_metric="margin",
            **limit,
        ),
    )

    assert response.status_code == 200, response.json
    provider.get_compatible_dimensions.assert_called_once_with({TOTAL}, set())


def test_reachability_includes_a_sort_metric_outside_the_chart_metrics(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """The query is also ordered by this metric, so it must reach the filters."""
    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json=_request(
            [{"col": "region", "op": "IN", "val": ["East"], "isExtra": True}],
            orderby=[["margin", False]],
        ),
    )

    assert response.status_code == 200, response.json
    provider.get_compatible_dimensions.assert_called_once_with({TOTAL, MARGIN}, set())


def test_empty_answer_skips_nothing_on_a_chart_without_grouping(
    client: FlaskClient,
    full_api_access: None,
    provider: MagicMock,
) -> None:
    """With no grouped dimension to check against, an empty answer is no answer."""
    provider.get_compatible_dimensions.return_value = set()
    provider.get_table.return_value = SemanticResult(
        requests=[], results=pa.table({"total_amount": [7]})
    )
    payload: dict[str, Any] = _request(
        [{"col": "location", "op": "IN", "val": ["Brooklyn"], "isExtra": True}]
    )
    payload["queries"][0]["columns"] = []

    response: TestResponse = client.post("/api/v1/chart/data", json=payload)

    assert response.status_code == 200, response.json
    assert response.json is not None
    assert response.json["result"][0]["rejected_filter_columns"] == []
    assert _filtered_columns(_sent_query(provider).filters) == {"location"}
