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
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest
from flask import current_app, g

from superset.charts.data.form_data import (
    set_form_data,
    set_query_context_form_data,
)
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_context_processor import _apply_time_range
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.constants import NO_TIME_RANGE
from superset.jinja_context import (
    _chart_x_axis_scoped,
    ExtraCache,
    get_dataset_id_from_context,
)
from superset.models.core import Database


def _jinja_query_context(
    *,
    filters: list[dict[str, Any]] | None = None,
    time_range: str = "Last week",
    url_params: dict[str, str] | None = None,
) -> SimpleNamespace:
    """Build a QueryContext-shaped object from a real QueryObject."""
    query = QueryObject(
        filters=cast(Any, filters or [{"col": "region", "op": "IN", "val": ["North"]}]),
        time_range=time_range,
    )
    return SimpleNamespace(
        queries=[query],
        form_data={"url_params": url_params or {"tenant": "acme"}},
    )


def assert_request_dependent_jinja_macros(
    *,
    expected_filter_col: str = "region",
    expected_filter_val: str = "North",
    expected_url_param: str | None = "tenant",
    expected_url_value: str = "acme",
    expected_time_range: str | None = "Last week",
    expected_dataset_id: int = 7,
) -> None:
    """Assert Jinja macros resolve the same inputs as a chart-data API request."""
    extra_cache = ExtraCache()
    assert extra_cache.filter_values(expected_filter_col) == [expected_filter_val]
    assert extra_cache.get_filters(expected_filter_col) == [
        {"col": expected_filter_col, "op": "IN", "val": [expected_filter_val]}
    ]
    if expected_url_param is not None:
        assert extra_cache.url_param(expected_url_param) == expected_url_value
    if expected_time_range is not None:
        assert extra_cache.get_time_filter().time_range == expected_time_range
    # metric() without an explicit dataset ID performs this lookup.
    assert get_dataset_id_from_context("count") == expected_dataset_id


def test_set_form_data_exposes_payload_on_flask_global() -> None:
    """The shared helper publishes form data for request-independent queries."""
    payload: dict[str, Any] = {"queries": [{"filters": []}]}

    with current_app.test_request_context():
        set_form_data(payload)

        assert g.form_data is payload


def test_query_context_form_data_supports_request_dependent_jinja_macros() -> None:
    """Chart queries expose filters, URL parameters, and the datasource to Jinja."""
    query_context = _jinja_query_context()

    with current_app.test_request_context():
        set_query_context_form_data(cast(Any, query_context), 7, "table")
        assert_request_dependent_jinja_macros()


def test_query_context_form_data_does_not_hoist_temporal_range_filter() -> None:
    """A TEMPORAL_RANGE filter alone is not a published time range.

    Chart-data API and async workers serialize QueryObject.to_dict(), which
    omits time_range. Inventing one from filters would make get_time_filter()
    diverge from the request-body path.
    """
    query = QueryObject(
        filters=cast(
            Any,
            [
                {
                    "col": "order_date",
                    "op": "TEMPORAL_RANGE",
                    "val": "Last week",
                }
            ],
        ),
        time_range=None,
    )
    query_context = SimpleNamespace(queries=[query], form_data={})

    with current_app.test_request_context():
        set_query_context_form_data(cast(Any, query_context), 7, "table")
        assert ExtraCache().get_time_filter().time_range == NO_TIME_RANGE


def _adhoc_axis_request() -> tuple[SqlaTable, dict[str, Any]]:
    """A chart whose range is only in a TEMPORAL_RANGE filter on ``ds``."""
    dataset = SqlaTable(
        id=7,
        table_name="events",
        main_dttm_col="ds",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name="ds", type="DATETIME", is_dttm=True),
            TableColumn(column_name="ds_end", type="DATETIME", is_dttm=True),
        ],
    )
    x_axis = {
        "columnType": "BASE_AXIS",
        "expressionType": "SQL",
        "sqlExpression": "DATE_TRUNC('day', ds)",
        "label": "DATE_TRUNC('day', ds)",
    }
    temporal_filter = {
        "col": "ds",
        "op": "TEMPORAL_RANGE",
        "val": "2024-01-10 : 2024-01-20",
    }
    request_body: dict[str, Any] = {
        "datasource": {"id": 7, "type": "table"},
        "queries": [
            {
                "columns": [x_axis],
                "metrics": ["count"],
                "filters": [temporal_filter],
            }
        ],
        "form_data": {"x_axis": x_axis},
    }
    return dataset, request_body


def test_inferred_time_column_publishes_the_request_time_range() -> None:
    """Jinja sees the same time range on every path when granularity is inferred.

    With an adhoc x-axis and no ``time_range``, the factory folds the
    TEMPORAL_RANGE filter on the main datetime column into the granularity and
    carries its range as ``QueryObject.time_range``. Warm-up, async and checked
    requests read the built query, the synchronous chart-data request reads the
    request body, which has no ``time_range``: all of them must render the same.
    """
    dataset, request_body = _adhoc_axis_request()
    time_range = request_body["queries"][0]["filters"][0]["val"]

    with current_app.test_request_context(json=request_body):
        request_time = ExtraCache().get_time_filter()
        request_column_time = ExtraCache().get_time_filter("ds")

    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=dataset,
    ):
        query_context = QueryContextFactory().create(**deepcopy(request_body))
    query = query_context.queries[0]
    # The factory still resolves the range for its own consumers.
    assert query.granularity == "ds"
    assert query.time_range == time_range

    with current_app.test_request_context():
        set_query_context_form_data(query_context, 7, "table")
        built_time = ExtraCache().get_time_filter()
        built_column_time = ExtraCache().get_time_filter("ds")

    assert request_time.time_range == NO_TIME_RANGE
    assert request_column_time.time_range == time_range
    assert built_time == request_time
    assert built_column_time == request_column_time


@pytest.mark.parametrize(
    "layer",
    [
        {"timeColumn": None},
        {"timeColumn": "ds"},
        # An Interval layer swaps the range filters for one-sided overlap
        # bounds after the recorded filters are cleared.
        {
            "annotationType": "INTERVAL",
            "timeColumn": "ds",
            "intervalEndColumn": "ds_end",
        },
    ],
)
def test_annotation_time_range_replaces_the_folded_range(
    layer: dict[str, Any],
) -> None:
    """A layer's time range is the one Jinja sees on its source chart.

    ``_apply_time_range`` reassigns ``time_range`` after the factory folded the
    source chart's saved TEMPORAL_RANGE filter into it. The saved range must not
    come back through the recorded filters.
    """
    dataset, request_body = _adhoc_axis_request()
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=dataset,
    ):
        query_context = QueryContextFactory().create(**deepcopy(request_body))

    layer_range = "2024-03-01 : 2024-03-05"
    _apply_time_range(query_context, layer_range, layer)

    with current_app.test_request_context():
        set_query_context_form_data(query_context, 7, "table")
        cache = ExtraCache()
        assert cache.get_time_filter().time_range == layer_range
        assert cache.get_time_filter("ds").time_range == layer_range
        ranges = [filter_["val"] for filter_ in ExtraCache().get_filters("ds")]

    assert ranges == ([layer_range] if layer["timeColumn"] else [])
    if "intervalEndColumn" in layer:
        # The overlap bounds, not the layer's range as a whole.
        assert [
            (filter_["col"], filter_["val"])
            for filter_ in query_context.queries[0].filter
        ] == [("ds", " : 2024-03-05 00:00:00"), ("ds_end", "2024-03-01 00:00:00 : ")]


def test_query_context_form_data_accepts_explicit_time_range() -> None:
    """Tabular callers overlay the range without setting QueryObject.time_range."""
    query = QueryObject(
        filters=cast(Any, [{"col": "region", "op": "IN", "val": ["North"]}]),
        time_range=None,
    )
    query_context = SimpleNamespace(queries=[query], form_data={})

    with current_app.test_request_context():
        set_query_context_form_data(
            cast(Any, query_context), 7, "table", time_range="Last week"
        )
        assert ExtraCache().get_time_filter().time_range == "Last week"


def test_one_sided_comparison_on_other_column_is_not_time_range() -> None:
    """A >= filter on a non-granularity column is not a time range."""
    query = QueryObject(
        filters=cast(
            Any,
            [{"col": "amount", "op": ">=", "val": "1966-01-01 00:00:00"}],
        ),
        time_range=None,
        granularity="ds",
    )
    query_context = SimpleNamespace(queries=[query], form_data={})

    with current_app.test_request_context():
        set_query_context_form_data(cast(Any, query_context), 7, "table")
        assert ExtraCache().get_time_filter().time_range == NO_TIME_RANGE


def test_query_context_form_data_carries_the_chart_wide_base_axis_decision() -> None:
    """An async worker's single rebuilt query reads the chart-wide decision.

    The worker rebuilds one query of a chart; without the stored decision the
    macros would look at that query alone and scope its range differently from
    the factory.
    """
    query = QueryObject(
        filters=cast(
            Any,
            [
                {
                    "col": "created_at",
                    "op": "TEMPORAL_RANGE",
                    "val": "Last week",
                }
            ],
        ),
        time_range=None,
    )
    query_context = SimpleNamespace(
        queries=[query],
        form_data={"x_axis": "ds"},
        chart_has_base_axis=True,
    )

    with current_app.test_request_context():
        set_query_context_form_data(cast(Any, query_context), 7, "table")
        assert g.form_data["chart_has_base_axis"] is True
        assert _chart_x_axis_scoped() is True

    query_context.chart_has_base_axis = False
    with current_app.test_request_context():
        set_query_context_form_data(cast(Any, query_context), 7, "table")
        assert _chart_x_axis_scoped() is False
