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
from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture
from sqlalchemy import text
from sqlalchemy.orm.session import Session

from superset.canvas.data import PlacementData, query_context_payload, RuntimeFilter
from superset.connectors.sqla.models import SqlaTable, SqlMetric, TableColumn
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.models.canvas import Canvas
from superset.models.core import Database
from superset.utils import json
from superset.utils.core import ExtraFiltersReasonType
from superset.widgets.models import Widget
from tests.unit_tests.canvas.fixtures import FakeResolver

pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)

URL = "/api/v1/canvas/100/placement/{}/data"
BINDING = {"datasetId": 13, "metrics": ["count"], "dimensions": ["country"]}
DATA = PlacementData([{"country": "FR", "count": 3}], "SELECT country ...", "sql")


@pytest.fixture
def canvas(
    session: Session, mocker: MockerFixture, widget_types: FakeResolver
) -> Iterator[Any]:
    from superset.canvas.definition.schemas import empty_definition
    from superset.models.canvas import Canvas

    definition = empty_definition()
    definition["root"]["children"] = ["chart", "text"]
    # The chart's binding is saved with its widget, not on the canvas.
    widget_types.props["chart-1"] = {"dataBinding": BINDING}
    definition["nodes"] = {
        "chart": {"widgetId": "chart-1"},
        "text": {"widgetType": "markdown", "props": {}},
    }
    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    canvas = Canvas(
        id=100,
        title="Exec overview",
        definition=json.dumps(definition),
        definition_version=1,
        revision=1,
    )
    session.add(canvas)
    session.commit()
    mocker.patch("superset.canvas.filters.security_manager.is_admin", return_value=True)
    yield canvas
    session.rollback()


@pytest.fixture
def run_binding(mocker: MockerFixture) -> MagicMock:
    return mocker.patch(
        "superset.commands.canvas.placement_data.run_binding", return_value=DATA
    )


@pytest.fixture
def can_view_query(mocker: MockerFixture) -> MagicMock:
    return mocker.patch(
        "superset.canvas.api.security_manager.can_access", return_value=True
    )


def test_returns_rows_and_the_query_that_ran(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    can_view_query: MagicMock,
) -> None:
    response = client.post(
        URL.format("chart"),
        json={
            "runtime_filters": [
                {"datasetId": 13, "column": "country", "values": ["FR"]}
            ]
        },
    )

    assert response.status_code == 200
    assert response.json["result"]["datasets"] == [
        {
            "name": "main",
            "row_count": 1,
            "inline_data": [{"country": "FR", "count": 3}],
            "coltypes": {},
            "truncated": False,
            "column_formats": {},
            "currency_formats": {},
            "from_dttm": None,
            "to_dttm": None,
            "applied_filters": [],
            "rejected_filters": [],
            "ignored_filters": [],
            "query": "SELECT country ...",
            "language": "sql",
        }
    ]
    binding, filters = run_binding.call_args.args
    assert binding == BINDING
    assert filters == [RuntimeFilter(datasetId=13, column="country", values=["FR"])]
    can_view_query.assert_any_call("can_view_query", "Dashboard")


def test_the_answer_says_how_the_query_ran(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
) -> None:
    run_binding.return_value = PlacementData(
        [{"country": "FR", "count": 3}],
        None,
        None,
        coltypes={"country": 1, "count": 0},
        truncated=True,
        column_formats={"count": ",d"},
        currency_formats={"count": {"symbol": "EUR", "symbolPosition": "suffix"}},
        from_dttm=datetime(2024, 1, 1),
        to_dttm=datetime(2024, 2, 1),
        applied_filters=[{"column": "country"}, {"column": "order_date"}],
        ignored_filters=[
            {
                "datasetId": 14,
                "column": "country",
                "reason": ExtraFiltersReasonType.NOT_THIS_DATASET,
            }
        ],
    )

    dataset = client.post(URL.format("chart"), json={}).json["result"]["datasets"][0]

    assert dataset["coltypes"] == {"country": 1, "count": 0}
    assert dataset["truncated"] is True
    assert dataset["column_formats"] == {"count": ",d"}
    assert dataset["currency_formats"] == {
        "count": {"symbol": "EUR", "symbolPosition": "suffix"}
    }
    # Epoch milliseconds, as the chart data API serializes them.
    assert dataset["from_dttm"] == 1704067200000
    assert dataset["to_dttm"] == 1706745600000
    assert dataset["applied_filters"] == [
        {"column": "country"},
        {"column": "order_date"},
    ]
    assert dataset["rejected_filters"] == []
    assert dataset["ignored_filters"] == [
        {"datasetId": 14, "column": "country", "reason": "not_this_dataset"}
    ]


def test_the_query_needs_view_query(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    can_view_query: MagicMock,
) -> None:
    can_view_query.return_value = False

    response = client.post(URL.format("chart"), json={})

    dataset = response.json["result"]["datasets"][0]
    assert dataset["inline_data"] == [{"country": "FR", "count": 3}]
    assert "query" not in dataset


def test_unknown_and_unbound_placements(
    client: Any, full_api_access: None, canvas: Any, run_binding: MagicMock
) -> None:
    assert client.post(URL.format("missing"), json={}).status_code == 404
    assert client.post(URL.format("text"), json={}).status_code == 422
    run_binding.assert_not_called()


@pytest.mark.parametrize(
    "caller, status",
    [("viewer", 200), ("stranger", 404), ("guest", 404)],
)
def test_data_follows_canvas_read_access(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    run_binding: MagicMock,
    mocker: MockerFixture,
    caller: str,
    status: int,
) -> None:
    """The data endpoint walks the same access path as reading the canvas."""
    from superset.subjects.models import Subject

    viewer = Subject(id=1, label="viewer", type=1)
    canvas.viewers = [viewer]
    session.commit()
    mocker.patch(
        "superset.canvas.filters.security_manager.is_admin", return_value=False
    )
    mocker.patch(
        "superset.canvas.filters.security_manager.is_guest_user",
        return_value=caller == "guest",
    )
    mocker.patch("superset.subjects.filters.get_user_id", return_value=7)
    mocker.patch(
        "superset.subjects.utils.get_user_subject_ids_subquery",
        return_value=[1] if caller in {"viewer", "guest"} else [2],
    )

    response = client.post(URL.format("chart"), json={})

    assert response.status_code == status
    assert run_binding.called is (status == 200)


def test_without_dataset_access(
    client: Any, full_api_access: None, canvas: Any, run_binding: MagicMock
) -> None:
    run_binding.side_effect = SupersetSecurityException(
        SupersetError(
            message="Dataset access denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )

    assert client.post(URL.format("chart"), json={}).status_code == 403


def test_rejects_malformed_filters(
    client: Any, full_api_access: None, canvas: Any, run_binding: MagicMock
) -> None:
    response = client.post(
        URL.format("chart"),
        json={"runtime_filters": [{"datasetId": 13, "column": "", "values": "FR"}]},
    )

    assert response.status_code == 400
    run_binding.assert_not_called()


@pytest.mark.parametrize(
    "override",
    [
        pytest.param({"datasetId": 99}, id="dataset"),
        pytest.param({"dataBinding": {"datasetId": 99}}, id="binding"),
        pytest.param({"datasource": {"id": 99, "type": "table"}}, id="datasource"),
        pytest.param({"user_id": 1}, id="user"),
        pytest.param({"actor": {"id": 1}}, id="actor"),
        pytest.param({"async": True}, id="async"),
    ],
)
def test_placement_request_cannot_replace_source_or_actor(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    override: dict[str, Any],
) -> None:
    """Reject execution context supplied outside the stored placement binding."""
    response = client.post(URL.format("chart"), json=override)

    assert response.status_code == 400
    run_binding.assert_not_called()


def test_a_draft_of_another_canvas_is_not_found(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    mocker: MockerFixture,
) -> None:
    mocker.patch(
        "superset.commands.canvas.placement_data.load_draft",
        return_value=MagicMock(canvas_id=101),
    )

    response = client.post(
        URL.format("chart"), json={}, headers={"X-Canvas-Draft": "token"}
    )

    assert response.status_code == 404
    run_binding.assert_not_called()


def test_fixed_filters_become_query_filters_and_sql_clauses() -> None:
    payload = query_context_payload(
        {
            **BINDING,
            "filters": [
                {"column": "country", "op": "=", "value": "FR"},
                {"column": "deal_size", "op": "IN", "value": ["Small", "Medium"]},
                {"column": "status", "op": "IS NOT NULL"},
                {"column": "active", "op": "IS TRUE"},
                {"column": "order_date", "op": "TEMPORAL_RANGE", "value": "Last week"},
                {"sql": "a > 1"},
                {"sql": "SUM(revenue) > 100", "clause": "HAVING"},
            ],
        }
    )

    query = payload["queries"][0]
    assert query["filters"] == [
        {"col": "country", "op": "==", "val": "FR"},
        {"col": "deal_size", "op": "IN", "val": ["Small", "Medium"]},
        {"col": "status", "op": "IS NOT NULL", "val": None},
        {"col": "active", "op": "IS TRUE", "val": None},
        {"col": "order_date", "op": "TEMPORAL_RANGE", "val": "Last week"},
    ]
    assert query["extras"] == {
        "where": "(a > 1)",
        "having": "(SUM(revenue) > 100)",
    }


@pytest.mark.parametrize(
    "stored, message",
    [
        # Explore's adhoc filter shape.
        (
            {
                "expressionType": "SIMPLE",
                "subject": "country",
                "operator": "==",
                "comparator": "Atlantis",
            },
            r"filter 0 \(column\) is not valid",
        ),
        ({"country": "Atlantis"}, r"filter 0 \(column\) is not valid"),
        ({"column": "country", "op": "IN", "value": "Atlantis"}, "non-empty list"),
        ({"column": "country", "op": "IS NULL", "value": "Atlantis"}, "no value"),
        ({"column": "ds", "op": "TEMPORAL_RANGE", "value": 7}, "time range"),
        # Reported against the SQL filter's field, not as a missing column.
        ({"sql": "a > 1", "clause": "where"}, r"filter 0 \(clause\).*WHERE"),
    ],
)
def test_a_filter_of_an_unknown_shape_is_refused_not_skipped(
    stored: dict[str, Any], message: str
) -> None:
    """Skipping it would show every row under a filtered title."""
    from superset.exceptions import QueryObjectValidationError

    with pytest.raises(QueryObjectValidationError, match=message):
        query_context_payload({**BINDING, "filters": [stored]})


@pytest.mark.parametrize("stored", [{"column": "country"}, "country = 'FR'"])
def test_filters_that_are_not_a_list_are_refused(stored: Any) -> None:
    from superset.exceptions import QueryObjectValidationError

    with pytest.raises(QueryObjectValidationError, match="filters are not valid"):
        query_context_payload({**BINDING, "filters": stored})


def test_a_filter_on_a_column_the_dataset_lacks_is_an_error_not_unfiltered_rows(
    client: Any,
    full_api_access: None,
    aggregate_canvas: Canvas,
    session: Session,
    can_view_query: MagicMock,
) -> None:
    """The query pipeline drops such a filter and reports it as rejected."""
    widget = session.query(Widget).one()
    props = deepcopy(widget.props)
    props["dataBinding"]["filters"] = [
        {"column": "nonexistent", "op": "=", "value": "zzz"}
    ]
    widget.props = props
    session.commit()

    response = client.post(
        f"/api/v1/canvas/{aggregate_canvas.id}/placement/amounts/data", json={}
    )

    assert response.status_code == 400
    assert "nonexistent" in response.json["message"]


@pytest.mark.parametrize("source", ["runtime", "binding"])
def test_a_time_range_on_a_column_that_is_not_temporal_is_an_error(
    client: Any,
    full_api_access: None,
    aggregate_canvas: Canvas,
    aggregate_table: SqlaTable,
    session: Session,
    can_view_query: MagicMock,
    source: str,
) -> None:
    """Run anyway, it would compare the column as text and match nothing."""
    body: dict[str, Any] = {}
    if source == "runtime":
        body["runtime_filters"] = [
            {
                "datasetId": aggregate_table.id,
                "column": "category",
                "timeRange": "Last month",
            }
        ]
    else:
        widget = session.query(Widget).one()
        props = deepcopy(widget.props)
        props["dataBinding"]["filters"] = [
            {"column": "category", "op": "TEMPORAL_RANGE", "value": "Last month"}
        ]
        widget.props = props
        session.commit()

    response = client.post(
        f"/api/v1/canvas/{aggregate_canvas.id}/placement/amounts/data", json=body
    )

    assert response.status_code == 400
    assert "category" in response.json["message"]
    assert "temporal" in response.json["message"]


def test_runtime_filters_narrow_only_the_bindings_dataset() -> None:
    payload = query_context_payload(
        BINDING,
        [
            RuntimeFilter(datasetId=13, column="country", values=["FR"]),
            RuntimeFilter(datasetId=14, column="country", values=["DE"]),
            RuntimeFilter(datasetId=13, column="deal_size", values=[]),
        ],
    )

    assert payload["queries"][0]["filters"] == [
        {"col": "country", "op": "IN", "val": ["FR"]}
    ]


@pytest.mark.parametrize("values", [[None], [None, "FR"]], ids=["only", "among"])
def test_a_null_value_reaches_the_query_in_its_in_list(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    values: list[str | None],
) -> None:
    """The query pipeline reads ``None`` in an ``IN`` list as ``IS NULL``."""
    response = client.post(
        URL.format("chart"),
        json={
            "runtime_filters": [
                {"datasetId": 13, "column": "country", "values": values}
            ]
        },
    )

    assert response.status_code == 200
    _, filters = run_binding.call_args.args
    assert filters == [RuntimeFilter(datasetId=13, column="country", values=values)]
    assert query_context_payload(BINDING, filters)["queries"][0]["filters"] == [
        {"col": "country", "op": "IN", "val": values}
    ]


def test_a_time_range_filter_becomes_a_temporal_range_filter() -> None:
    payload = query_context_payload(
        BINDING,
        [
            RuntimeFilter(datasetId=13, column="order_date", timeRange="Last month"),
            RuntimeFilter(datasetId=14, column="order_date", timeRange="Last year"),
        ],
    )

    assert payload["queries"][0]["filters"] == [
        {"col": "order_date", "op": "TEMPORAL_RANGE", "val": "Last month"}
    ]


@pytest.mark.parametrize(
    "runtime_filter",
    [
        pytest.param(
            {"datasetId": 13, "column": "order_date", "timeRange": ""}, id="empty"
        ),
        pytest.param(
            {
                "datasetId": 13,
                "column": "order_date",
                "values": ["2024"],
                "timeRange": "Last month",
            },
            id="both",
        ),
        pytest.param({"datasetId": 13, "column": "order_date"}, id="neither"),
        pytest.param(
            {"datasetId": 13, "column": "order_date", "timerange": "Last month"},
            id="misspelt",
        ),
        pytest.param(
            {"datasetId": 13, "column": "order_date", "timeRange": "past month"},
            id="unresolvable",
        ),
        pytest.param(
            {
                "datasetId": 13,
                "column": "order_date",
                "timeRange": "2024-04-01 : 2024-02-01",
            },
            id="reversed",
        ),
        pytest.param(
            {
                "datasetId": 13,
                "column": "order_date",
                "timeRange": "2024-01-01T00:00:00Z : today",
            },
            id="mixed-timezones",
        ),
        pytest.param(
            {
                "datasetId": 13,
                "column": "order_date",
                "timeRange": "LASTDAY(DATETIME('9999-12-31'), week) : today",
            },
            id="out-of-range",
        ),
    ],
)
def test_rejects_malformed_time_range_filters(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    runtime_filter: dict[str, Any],
) -> None:
    response = client.post(
        URL.format("chart"), json={"runtime_filters": [runtime_filter]}
    )

    assert response.status_code == 400
    run_binding.assert_not_called()


ADHOC_SUM = {
    "expressionType": "SIMPLE",
    "aggregate": "SUM",
    "column": {"column_name": "amount"},
    "label": "total_amount",
}
AGGREGATE_ROWS = [
    ("E", 1),
    ("A", 7),
    ("G", 18),
    ("C", 3),
    ("B", 35),
    ("D", 27),
    ("F", 14),
    ("B", 29),
    ("C", 8),
    ("E", 4),
    ("F", 34),
    ("G", 23),
    ("A", 11),
    ("D", 12),
    ("G", 19),
    ("F", 42),
    ("D", 31),
    ("E", 5),
    ("B", 36),
    ("A", 22),
    ("C", 9),
]


@pytest.fixture
def aggregate_table(session: Session, tmp_path: Path) -> SqlaTable:
    """Persist shuffled input rows whose aggregate rank differs from row rank."""
    path = tmp_path / "canvas_aggregate_data.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE amounts (category TEXT, alternate_category TEXT, amount INT)"
        )
        connection.executemany(
            "INSERT INTO amounts VALUES (?, ?, ?)",
            [
                (category, f"group_{category}", amount)
                for category, amount in AGGREGATE_ROWS
            ],
        )

    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    table = SqlaTable(
        table_name="amounts",
        database=Database(
            database_name="canvas_aggregates", sqlalchemy_uri=f"sqlite:///{path}"
        ),
        columns=[
            TableColumn(column_name="category", type="TEXT", groupby=True),
            TableColumn(column_name="alternate_category", type="TEXT", groupby=True),
            TableColumn(column_name="amount", type="INTEGER"),
        ],
        metrics=[SqlMetric(metric_name="total_amount", expression="SUM(amount)")],
        cache_timeout=-1,
    )
    session.add(table)
    session.commit()
    return table


@pytest.fixture
def aggregate_canvas(
    aggregate_table: SqlaTable, session: Session, mocker: MockerFixture
) -> Canvas:
    """A persisted canvas and widget that use the real database widget resolver."""
    from superset.canvas.definition.schemas import empty_definition

    widget = Widget(
        widget_type="ag-grid-table",
        name="Aggregated amounts",
        props={
            "dataBinding": {
                "datasetId": aggregate_table.id,
                "metrics": ["total_amount"],
                "dimensions": ["category"],
                "orderBy": [{"field": "total_amount", "descending": True}],
                "rowLimit": 5,
            },
            "columnDefs": [{"field": "total_amount", "headerName": "Total amount"}],
        },
    )
    session.add(widget)
    session.flush()
    definition = empty_definition()
    definition["root"]["children"] = ["amounts"]
    definition["nodes"] = {"amounts": {"widgetId": str(widget.uuid), "layout": {}}}
    canvas = Canvas(
        title="Aggregate queries",
        slug="aggregate-queries",
        definition=json.dumps(definition),
        definition_version=1,
        revision=1,
    )
    session.add(canvas)
    session.commit()
    mocker.patch("superset.canvas.filters.security_manager.is_admin", return_value=True)
    mocker.patch("superset.commands.canvas.apply_ops.publish_realtime")
    return canvas


def published_state(session: Session) -> dict[str, Any]:
    """Snapshot persisted Canvas/widget/dataset state around read or rejected calls."""
    return {
        "canvases": [
            (row.id, row.title, row.definition, row.revision)
            for row in session.query(Canvas).order_by(Canvas.id)
        ],
        "widgets": [
            (row.id, str(row.uuid), deepcopy(row.props), row.revision)
            for row in session.query(Widget).order_by(Widget.id)
        ],
        "datasets": [
            (row.id, row.table_name, row.sql, tuple(row.column_names))
            for row in session.query(SqlaTable).order_by(SqlaTable.id)
        ],
        "metrics": [
            (row.id, row.metric_name, row.expression)
            for row in session.query(SqlMetric).order_by(SqlMetric.id)
        ],
    }


@pytest.mark.parametrize("metric", ["total_amount", ADHOC_SUM], ids=["stored", "adhoc"])
@pytest.mark.parametrize(
    "descending, expected",
    [
        (True, [("B", 100), ("F", 90), ("D", 70), ("G", 60), ("A", 40)]),
        (False, [("E", 10), ("C", 20), ("A", 40), ("G", 60), ("D", 70)]),
        (None, None),
    ],
    ids=["top-five", "bottom-five", "limit-without-order"],
)
@pytest.mark.parametrize(
    "view_query", [True, False], ids=["query-visible", "query-hidden"]
)
def test_preview_and_page_execute_the_same_aggregate_query(
    client: Any,
    full_api_access: None,
    aggregate_canvas: Canvas,
    aggregate_table: SqlaTable,
    session: Session,
    mocker: MockerFixture,
    can_view_query: MagicMock,
    metric: str | dict[str, Any],
    descending: bool | None,
    expected: list[tuple[str, int]] | None,
    view_query: bool,
) -> None:
    """Execute both callers through real SQL without publishing changes."""
    from superset.commands.chart.data.get_data_command import ChartDataCommand
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    widget = session.query(Widget).one()
    props = deepcopy(widget.props)
    binding = props["dataBinding"]
    binding["metrics"] = [deepcopy(metric)]
    if descending is None:
        binding.pop("orderBy")
    else:
        binding["orderBy"] = [{"field": "total_amount", "descending": descending}]
    widget.props = props
    session.commit()
    before = published_state(session)
    can_view_query.return_value = view_query
    run = mocker.spy(ChartDataCommand, "run")
    query = query_context_payload(binding)["queries"][0]

    assert query["metrics"] == [metric]
    assert query["columns"] == ["category"]
    assert query["row_limit"] == 5
    assert query["orderby"] == (
        [] if descending is None else [[metric, not descending]]
    )

    response = client.post(
        f"/api/v1/canvas/{aggregate_canvas.id}/placement/amounts/data", json={}
    )
    assert response.status_code == 200
    page = response.json["result"]["datasets"][0]
    preview, image = _preview_widget_impl(aggregate_canvas.id, "amounts", False)

    assert "error" not in preview
    assert image is None
    assert run.call_count == 2
    assert preview["sample_rows"] == page["inline_data"]
    assert preview["row_count"] == page["row_count"] <= 5
    assert preview["columns"] == ["category", "total_amount"]
    if expected is not None:
        assert page["inline_data"] == [
            {"category": category, "total_amount": total}
            for category, total in expected
        ]
    if view_query:
        assert preview["query"] == page["query"]
        assert preview["query_language"] == page["language"] == "sql"
        sql = page["query"].upper()
        assert "SUM(AMOUNT)" in sql
        if descending is None:
            assert "ORDER BY" not in sql
        else:
            direction = "DESC" if descending else "ASC"
            assert f"ORDER BY TOTAL_AMOUNT {direction}" in sql
    else:
        assert "query" not in preview
        assert "query" not in page
    assert published_state(session) == before
    with aggregate_table.database.get_sqla_engine() as engine:
        with engine.connect() as connection:
            rows = connection.execute(text("SELECT category, amount FROM amounts"))
            assert list(rows) == AGGREGATE_ROWS


@pytest.mark.parametrize(
    "row_limit, max_rows, row_count, truncated",
    [
        (5, 1000, 5, True),
        # Explore's rule: reaching the limit may have cut rows off.
        (7, 1000, 7, True),
        (10, 1000, 7, False),
        # Cut at the server's maximum, under the binding's own limit.
        (10, 3, 3, True),
    ],
    ids=["cut", "at-the-limit", "under-the-limit", "clamped"],
)
def test_truncated_says_whether_the_row_limit_was_reached(
    client: Any,
    full_api_access: None,
    aggregate_canvas: Canvas,
    session: Session,
    app: Any,
    mocker: MockerFixture,
    row_limit: int,
    max_rows: int,
    row_count: int,
    truncated: bool,
) -> None:
    """The seven categories, against the limit the query ran with."""
    mocker.patch.dict(app.config, {"SQL_MAX_ROW": max_rows})
    widget = session.query(Widget).one()
    props = deepcopy(widget.props)
    props["dataBinding"]["rowLimit"] = row_limit
    widget.props = props
    session.commit()

    response = client.post(
        f"/api/v1/canvas/{aggregate_canvas.id}/placement/amounts/data", json={}
    )

    assert response.status_code == 200
    dataset = response.json["result"]["datasets"][0]
    assert dataset["row_count"] == row_count
    assert dataset["truncated"] is truncated


def test_the_answer_lists_a_filter_on_another_dataset_as_ignored(
    client: Any,
    full_api_access: None,
    aggregate_canvas: Canvas,
    aggregate_table: SqlaTable,
    can_view_query: MagicMock,
) -> None:
    """It narrows nothing, and the answer says why."""
    url = f"/api/v1/canvas/{aggregate_canvas.id}/placement/amounts/data"
    own = {"datasetId": aggregate_table.id, "column": "category", "values": ["B", "C"]}
    other = aggregate_table.id + 1
    elsewhere = [
        {"datasetId": other, "column": "category", "values": ["A"]},
        {"datasetId": other, "column": "order_date", "timeRange": "Last year"},
    ]

    def answer(runtime_filters: list[dict[str, Any]]) -> dict[str, Any]:
        response = client.post(url, json={"runtime_filters": runtime_filters})
        assert response.status_code == 200
        return response.json["result"]["datasets"][0]

    dataset, own_only = answer([own, *elsewhere]), answer([own])

    assert dataset["inline_data"] == own_only["inline_data"]
    assert dataset["inline_data"] == [
        {"category": "B", "total_amount": 100},
        {"category": "C", "total_amount": 20},
    ]
    assert dataset["ignored_filters"] == [
        {"datasetId": other, "column": "category", "reason": "not_this_dataset"},
        {"datasetId": other, "column": "order_date", "reason": "not_this_dataset"},
    ]
    assert own_only["ignored_filters"] == []


def test_the_formats_of_the_metrics_among_the_columns(
    full_api_access: None, aggregate_table: SqlaTable, session: Session
) -> None:
    """As the dataset saves them; a currency without a symbol formats nothing."""
    from superset.canvas.data import run_binding

    aggregate_table.metrics[0].d3format = ",.2f"
    aggregate_table.metrics[0].currency = {"symbol": "EUR", "symbolPosition": "suffix"}
    aggregate_table.metrics += [
        SqlMetric(
            metric_name="largest_amount",
            expression="MAX(amount)",
            d3format=",d",
            currency={"symbolPosition": "prefix"},
        ),
        SqlMetric(
            metric_name="smallest_amount",
            expression="MIN(amount)",
            d3format=".1%",
            currency={"symbol": "USD", "symbolPosition": "prefix"},
        ),
    ]
    session.commit()

    data = run_binding(
        {
            "datasetId": aggregate_table.id,
            "metrics": ["total_amount", "largest_amount"],
            "dimensions": ["category"],
        }
    )

    assert data.column_formats == {"total_amount": ",.2f", "largest_amount": ",d"}
    assert data.currency_formats == {
        "total_amount": {"symbol": "EUR", "symbolPosition": "suffix"}
    }


def test_replaced_draft_dimension_queries_effective_widget_props(
    client: Any,
    full_api_access: None,
    aggregate_canvas: Canvas,
    session: Session,
    mocker: MockerFixture,
    can_view_query: MagicMock,
) -> None:
    """A complete props replacement uses the draft binding and preserves other props."""
    from cachelib import SimpleCache

    from superset.commands.canvas.draft import CreateCanvasDraftCommand
    from superset.mcp_service.canvas.tool.apply_canvas_draft_ops import (
        _apply_canvas_draft_ops_impl,
    )
    from superset.mcp_service.canvas.tool.canvas_draft_common import describe
    from superset.mcp_service.canvas.tool.get_canvas_draft import _get_canvas_draft_impl
    from superset.mcp_service.canvas.tool.preview_widget import _preview_widget_impl

    mocker.patch(
        "superset.commands.canvas.draft.cache_manager",
        SimpleNamespace(explore_form_data_cache=SimpleCache()),
    )
    mocker.patch("superset.commands.canvas.draft.get_user_id", return_value=5)
    before = published_state(session)
    draft = CreateCanvasDraftCommand(aggregate_canvas.id).run()
    widget_id = draft.definition["nodes"]["amounts"]["widgetId"]
    props = deepcopy(
        describe(draft, include_definition=True)["widgets"][widget_id]["props"]
    )
    props["dataBinding"]["dimensions"] = ["alternate_category"]
    changed = _apply_canvas_draft_ops_impl(
        draft.token,
        draft.revision,
        [{"op": "set_props", "id": "amounts", "props": props}],
    )

    assert "error" not in changed
    assert changed["revision"] == draft.revision + 1
    effective = _get_canvas_draft_impl(draft.token, include_resolved=False)
    assert effective["widgets"][widget_id]["props"]["columnDefs"] == props["columnDefs"]
    response = client.post(
        f"/api/v1/canvas/{aggregate_canvas.id}/placement/amounts/data",
        json={},
        headers={"X-Canvas-Draft": draft.token},
    )
    assert response.status_code == 200
    page = response.json["result"]["datasets"][0]
    preview, _ = _preview_widget_impl(
        aggregate_canvas.id, "amounts", False, draft_token=draft.token
    )

    expected = [
        {"alternate_category": f"group_{category}", "total_amount": amount}
        for category, amount in [("B", 100), ("F", 90), ("D", 70), ("G", 60), ("A", 40)]
    ]
    assert page["inline_data"] == preview["sample_rows"] == expected
    assert page["query"] == preview["query"]
    assert published_state(session) == before


@pytest.mark.parametrize(
    "title, ops, error_path",
    [
        ("", None, None),
        (
            "Invalid canonical operation",
            [
                {"op": "add", "id": "first", "widgetType": "ag-grid-table"},
                {"op": "remove"},
                {"op": "add", "id": "last", "widgetType": "markdown"},
            ],
            "/ops/1/id",
        ),
        (
            "Invalid middle operation",
            [
                {"op": "add", "id": "first", "widgetType": "ag-grid-table"},
                {"op": "remove", "id": "missing"},
                {"op": "add", "id": "last", "widgetType": "markdown"},
            ],
            "/ops/1",
        ),
    ],
    ids=["metadata", "canonical-operations", "definition-operations"],
)
def test_initial_create_failure_leaves_no_persisted_objects(
    aggregate_canvas: Canvas,
    aggregate_table: SqlaTable,
    session: Session,
    title: str,
    ops: list[dict[str, Any]] | None,
    error_path: str | None,
    mocker: MockerFixture,
) -> None:
    """Failed initial operations retain neither the new canvas nor staged widgets."""
    from cachelib import SimpleCache

    from superset.mcp_service.canvas.tool.create_canvas import _create_canvas_impl

    mocker.patch(
        "superset.commands.canvas.draft.cache_manager",
        SimpleNamespace(explore_form_data_cache=SimpleCache()),
    )
    mocker.patch("superset.commands.canvas.draft.get_user_id", return_value=5)
    mocker.patch("superset.security_manager.can_access_datasource", return_value=True)
    before = published_state(session)
    operations = deepcopy(ops)
    if operations:
        operations[0]["props"] = {
            "dataBinding": {
                "datasetId": aggregate_table.id,
                "metrics": ["total_amount"],
            }
        }
    result = _create_canvas_impl(title, None, None, operations)

    assert "error" in result
    if error_path is not None:
        assert any(error["path"] == error_path for error in result["errors"])
    assert published_state(session) == before


@pytest.mark.parametrize("family", ["canvas", "future", "query-shaped", "unexpected"])
def test_command_does_not_classify_definition_validation_failures(
    mocker: MockerFixture,
    family: str,
) -> None:
    """Only query execution failures belong to the query transport contract."""
    from superset.commands.canvas.exceptions import CanvasInvalidError
    from superset.commands.canvas.placement_data import GetPlacementDataCommand
    from superset.exceptions import QueryObjectValidationError

    class FutureCanvasValidationError(CanvasInvalidError):
        """A later Canvas validation error must not require an API allowlist."""

    error = {
        "canvas": CanvasInvalidError(),
        "future": FutureCanvasValidationError(),
        "query-shaped": QueryObjectValidationError("Invalid definition field"),
        "unexpected": RuntimeError("Definition resolution failed"),
    }[family]
    mocker.patch.object(GetPlacementDataCommand, "validate", side_effect=error)
    query = mocker.patch("superset.commands.canvas.placement_data.run_binding")

    with pytest.raises(type(error)) as exc_info:
        GetPlacementDataCommand("100", "chart", []).run()

    assert exc_info.value is error
    query.assert_not_called()


def test_command_query_failure_retains_classification_and_original_traceback(
    mocker: MockerFixture,
) -> None:
    """A validated binding wraps only its query error, preserving the cause."""
    from superset.canvas.query_errors import CanvasQueryFailedError
    from superset.commands.canvas.placement_data import GetPlacementDataCommand
    from superset.exceptions import SupersetParseError

    mocker.patch("superset.security_manager.is_guest_user", return_value=False)
    validated = False

    def validate() -> None:
        nonlocal validated
        validated = True

    error = SupersetParseError("SELECT broken", message="Repair the saved expression")

    def query(*args: Any) -> None:
        assert validated
        raise error

    mocker.patch.object(GetPlacementDataCommand, "validate", side_effect=validate)
    mocker.patch(
        "superset.commands.canvas.placement_data.run_binding", side_effect=query
    )
    with pytest.raises(CanvasQueryFailedError) as exc_info:
        GetPlacementDataCommand("100", "chart", []).run()

    assert exc_info.value.__cause__ is error
    assert exc_info.value.error.status == 422
    assert exc_info.value.error.error_type == "QueryError"
    assert (
        exc_info.value.error.errors[0].error_type == SupersetErrorType.INVALID_SQL_ERROR
    )


def test_a_time_grain_groups_the_first_dimension_as_explores_x_axis() -> None:
    payload = query_context_payload(
        {
            **BINDING,
            "dimensions": ["order_date", "country"],
            "timeGrain": "P1M",
            "orderBy": [{"field": "order_date"}],
        }
    )

    query = payload["queries"][0]
    assert query["columns"] == [
        {
            "columnType": "BASE_AXIS",
            "expressionType": "SQL",
            "sqlExpression": "order_date",
            "label": "order_date",
            "isColumnReference": True,
            "timeGrain": "P1M",
        },
        "country",
    ]
    # A sort by the label sorts by the truncated column.
    assert query["orderby"] == [["order_date", True]]
    assert query_context_payload(BINDING)["queries"][0]["columns"] == ["country"]


def test_a_time_grain_without_a_sort_sorts_by_period() -> None:
    payload = query_context_payload(
        {**BINDING, "dimensions": ["order_date", "country"], "timeGrain": "P1M"}
    )

    assert payload["queries"][0]["orderby"] == [["order_date", True]]


@pytest.fixture
def sales_table(session: Session, tmp_path: Path) -> SqlaTable:
    path = tmp_path / "canvas_sales.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE sales (sold_on DATETIME, region TEXT, amount INT)"
        )
        connection.executemany(
            "INSERT INTO sales VALUES (?, ?, ?)",
            [
                ("2024-01-03 00:00:00", "east", 1),
                ("2024-01-28 00:00:00", "east", 2),
                ("2024-02-10 00:00:00", "west", 4),
            ],
        )
    SqlaTable.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    table = SqlaTable(
        table_name="sales",
        database=Database(
            database_name="canvas_sales", sqlalchemy_uri=f"sqlite:///{path}"
        ),
        columns=[
            TableColumn(column_name="sold_on", type="DATETIME", is_dttm=True),
            TableColumn(column_name="region", type="TEXT", groupby=True),
            TableColumn(column_name="amount", type="INTEGER"),
        ],
        metrics=[SqlMetric(metric_name="total", expression="SUM(amount)")],
        cache_timeout=-1,
    )
    session.add(table)
    session.commit()
    return table


def test_a_monthly_grain_returns_one_row_per_month(
    full_api_access: None, sales_table: SqlaTable
) -> None:
    from superset.canvas.data import run_binding

    data = run_binding(
        {
            "datasetId": sales_table.id,
            "metrics": ["total"],
            "dimensions": ["sold_on"],
            "timeGrain": "P1M",
        }
    )

    assert [row["total"] for row in data.rows] == [3, 4]
    assert len({row["sold_on"] for row in data.rows}) == 2


def test_the_time_range_and_filters_the_query_used(
    full_api_access: None, sales_table: SqlaTable
) -> None:
    from superset.canvas.data import run_binding

    data = run_binding(
        {"datasetId": sales_table.id, "metrics": ["total"], "dimensions": ["region"]},
        [
            RuntimeFilter(datasetId=sales_table.id, column="region", values=["east"]),
            RuntimeFilter(
                datasetId=sales_table.id,
                column="sold_on",
                timeRange="2024-01-01 : 2024-02-01",
            ),
        ],
    )

    assert data.rows == [{"region": "east", "total": 3}]
    assert data.from_dttm == datetime(2024, 1, 1)
    assert data.to_dttm == datetime(2024, 2, 1)
    assert data.applied_filters == [{"column": "region"}, {"column": "sold_on"}]
    assert data.rejected_filters == []
    assert data.ignored_filters == []


def test_a_runtime_filter_on_another_dataset_is_ignored_with_the_reason(
    full_api_access: None, sales_table: SqlaTable
) -> None:
    from superset.canvas.data import run_binding

    binding = {
        "datasetId": sales_table.id,
        "metrics": ["total"],
        "dimensions": ["region"],
    }
    own = RuntimeFilter(datasetId=sales_table.id, column="region", values=["east"])
    other = sales_table.id + 1
    elsewhere = [
        RuntimeFilter(datasetId=other, column="region", values=["west"]),
        RuntimeFilter(datasetId=other, column="sold_on", timeRange="Last year"),
    ]

    data = run_binding(binding, [own, *elsewhere])

    assert data.rows == run_binding(binding, [own]).rows
    assert data.rows == [{"region": "east", "total": 3}]
    assert data.applied_filters == [{"column": "region"}]
    assert data.ignored_filters == [
        {"datasetId": other, "column": "region", "reason": "not_this_dataset"},
        {"datasetId": other, "column": "sold_on", "reason": "not_this_dataset"},
    ]


def test_without_a_time_range_the_query_used_none(
    full_api_access: None, sales_table: SqlaTable
) -> None:
    from superset.canvas.data import run_binding

    data = run_binding({"datasetId": sales_table.id, "metrics": ["total"]})

    assert data.from_dttm is None
    assert data.to_dttm is None
    assert data.applied_filters == []


@pytest.mark.parametrize(
    "values, expected",
    [
        ([None], [{"region": None, "total": 8}]),
        (
            [None, "west"],
            [{"region": None, "total": 8}, {"region": "west", "total": 4}],
        ),
    ],
    ids=["only", "among"],
)
def test_a_null_value_keeps_the_rows_where_the_column_is_empty(
    full_api_access: None,
    sales_table: SqlaTable,
    values: list[str | None],
    expected: list[dict[str, Any]],
) -> None:
    from superset.canvas.data import run_binding

    with sales_table.database.get_sqla_engine() as engine:
        with engine.begin() as connection:
            connection.execute(
                text("INSERT INTO sales VALUES ('2024-02-11 00:00:00', NULL, 8)")
            )

    data = run_binding(
        {
            "datasetId": sales_table.id,
            "metrics": ["total"],
            "dimensions": ["region"],
            "orderBy": [{"field": "region"}],
        },
        [RuntimeFilter(datasetId=sales_table.id, column="region", values=values)],
    )

    assert data.rows == expected
    assert "region IS NULL" in (data.query or "")
    assert data.applied_filters == [{"column": "region"}]


def test_a_time_grain_on_a_column_that_is_not_temporal_is_an_error(
    full_api_access: None, sales_table: SqlaTable
) -> None:
    from superset.canvas.data import run_binding
    from superset.exceptions import QueryObjectValidationError

    with pytest.raises(QueryObjectValidationError, match="region.*temporal"):
        run_binding(
            {
                "datasetId": sales_table.id,
                "metrics": ["total"],
                "dimensions": ["region"],
                "timeGrain": "P1M",
            }
        )


def test_a_time_grain_the_database_lacks_is_an_error(
    full_api_access: None, sales_table: SqlaTable, app: Any, mocker: MockerFixture
) -> None:
    from superset.canvas.data import run_binding
    from superset.exceptions import QueryObjectValidationError

    mocker.patch.dict(app.config, {"TIME_GRAIN_DENYLIST": ["P3M"]})
    with pytest.raises(QueryObjectValidationError, match="no P3M time grain"):
        run_binding(
            {
                "datasetId": sales_table.id,
                "metrics": ["total"],
                "dimensions": ["sold_on"],
                "timeGrain": "P3M",
            }
        )
