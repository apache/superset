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
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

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
def readable(mocker: MockerFixture) -> MagicMock:
    """Every dataset a built binding names exists and the caller can read it."""
    return mocker.patch(
        "superset.commands.canvas.placement_data.unreadable_datasets",
        return_value=set(),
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
            "query": "SELECT country ...",
            "language": "sql",
        }
    ]
    binding, filters = run_binding.call_args.args
    assert binding == BINDING
    assert filters == [RuntimeFilter(datasetId=13, column="country", values=["FR"])]
    can_view_query.assert_any_call("can_view_query", "Dashboard")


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


NAMED = {"datasetId": 14, "metrics": ["revenue"], "dimensions": ["region"]}
BY_REGION = PlacementData([{"region": "EMEA", "revenue": 12}], None, None)


def test_every_binding_the_widget_type_builds_answers_as_a_named_dataset(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    can_view_query: MagicMock,
    readable: MagicMock,
    mocker: MockerFixture,
) -> None:
    from superset_core.widgets import BindingRequest, WidgetBinding

    from superset.widgets.registry import registry

    build = MagicMock(
        return_value=[WidgetBinding("main", BINDING), WidgetBinding("by_region", NAMED)]
    )
    mocker.patch.object(registry["chart"], "build_bindings", build)
    run_binding.side_effect = [DATA, BY_REGION]
    filters = [{"datasetId": 14, "column": "region", "values": ["EMEA"]}]

    response = client.post(URL.format("chart"), json={"runtime_filters": filters})

    assert response.status_code == 200
    datasets = response.json["result"]["datasets"]
    assert [(d["name"], d["inline_data"]) for d in datasets] == [
        ("main", DATA.rows),
        ("by_region", BY_REGION.rows),
    ]
    runtime = [RuntimeFilter.model_validate(f) for f in filters]
    assert [call.args for call in run_binding.call_args_list] == [
        (BINDING, runtime),
        (NAMED, runtime),
    ]
    build.assert_called_once_with(
        BindingRequest(
            canvas_id="100",
            placement_id="chart",
            props={"dataBinding": BINDING},
            widget_id="chart-1",
        )
    )
    # Checked as a stored binding is when written, as the caller.
    assert sorted(readable.call_args.args[0]) == [13, 14]


def test_a_widget_type_the_host_doesnt_know_has_no_data(
    client: Any,
    full_api_access: None,
    canvas: Any,
    session: Session,
    run_binding: MagicMock,
) -> None:
    definition = json.loads(canvas.definition)
    definition["nodes"]["gone"] = {
        "widgetType": "extensions.acme.kpis.board",
        "props": {"dataBinding": BINDING},
    }
    definition["root"]["children"].append("gone")
    canvas.definition = json.dumps(definition)
    session.commit()

    response = client.post(URL.format("gone"), json={})

    # What an uninstalled type stored was never checked by this host.
    assert response.status_code == 404
    assert response.json["message"] == "This widget is unavailable."
    run_binding.assert_not_called()


@pytest.mark.parametrize(
    "config",
    [
        {"CANVAS_DISABLED_WIDGET_TYPES": frozenset({"chart"})},
        {"CANVAS_WIDGET_TYPE_ENABLED_FUNC": lambda widget_type: widget_type != "chart"},
    ],
)
def test_a_widget_type_turned_off_has_no_data(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    mocker: MockerFixture,
    config: dict[str, Any],
) -> None:
    mocker.patch.dict("superset.canvas.definition.registry.current_app.config", config)

    response = client.post(URL.format("chart"), json={})

    assert response.status_code == 404
    assert response.json["message"] == "This widget is unavailable."
    run_binding.assert_not_called()


@pytest.mark.parametrize("binding", ["by_region", None])
def test_the_caller_cannot_pick_a_binding(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    binding: Any,
) -> None:
    response = client.post(URL.format("chart"), json={"binding": binding})

    assert response.status_code == 400
    run_binding.assert_not_called()


def test_a_built_binding_without_a_dataset_is_not_bound_yet(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    can_view_query: MagicMock,
    readable: MagicMock,
    mocker: MockerFixture,
) -> None:
    from superset_core.widgets import WidgetBinding

    from superset.widgets.registry import registry

    unbound = WidgetBinding("draft", {"metrics": ["count"]})
    build = MagicMock(return_value=[unbound])
    mocker.patch.object(registry["chart"], "build_bindings", build)

    # A widget none of whose bindings is bound has no data.
    assert client.post(URL.format("chart"), json={}).status_code == 422
    run_binding.assert_not_called()

    build.return_value = [unbound, WidgetBinding("main", NAMED)]
    response = client.post(URL.format("chart"), json={})

    assert [d["name"] for d in response.json["result"]["datasets"]] == ["main"]
    assert run_binding.call_args.args[0] == NAMED


@pytest.mark.parametrize(
    "built",
    [
        pytest.param({**NAMED, "datasetId": "14"}, id="dataset-id-as-text"),
        pytest.param({**NAMED, "datasetId": True}, id="dataset-id-as-bool"),
        pytest.param({**NAMED, "datasetId": 14.0}, id="dataset-id-as-float"),
        pytest.param({"datasetId": 14}, id="no-metrics"),
        pytest.param({**NAMED, "rowLimit": 0}, id="row-limit-below-one"),
        pytest.param({**NAMED, "dimensions": "region"}, id="dimensions-not-a-list"),
        pytest.param(["datasetId", 14], id="not-a-binding"),
    ],
)
def test_a_built_binding_is_checked_as_a_stored_one_is_written(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    readable: MagicMock,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    built: Any,
) -> None:
    """What a widget type builds was never checked when it was written: the
    host checks it now, as ``dataBinding``, and runs nothing it refuses."""
    from superset_core.widgets import WidgetBinding

    from superset.commands.canvas.placement_data import WidgetBindingsError
    from superset.widgets.registry import registry

    mocker.patch.object(
        registry["chart"],
        "build_bindings",
        MagicMock(
            return_value=[WidgetBinding("main", BINDING), WidgetBinding("x", built)]
        ),
    )

    with caplog.at_level("WARNING", logger="superset.canvas.api"):
        response = client.post(URL.format("chart"), json={})

    # The widget type's fault, not the caller's: a server error, with its
    # detail in the log and not in the answer.
    assert response.status_code == 500
    assert "'x'" not in response.get_data(as_text=True)
    [record] = [r for r in caplog.records if r.exc_info]
    assert isinstance(record.exc_info[1].__cause__, WidgetBindingsError)
    assert "'x'" in str(record.exc_info[1].__cause__)
    run_binding.assert_not_called()


def test_a_built_binding_on_a_dataset_the_caller_cant_read_runs_nothing(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    mocker: MockerFixture,
) -> None:
    from superset_core.widgets import WidgetBinding

    from superset.widgets.registry import registry

    mocker.patch.object(
        registry["chart"],
        "build_bindings",
        MagicMock(
            return_value=[WidgetBinding("main", BINDING), WidgetBinding("x", NAMED)]
        ),
    )
    unreadable = mocker.patch(
        "superset.commands.canvas.placement_data.unreadable_datasets",
        return_value={14},
    )

    response = client.post(URL.format("chart"), json={})

    assert response.status_code == 403
    assert response.json["error_type"] == "DatasetNotAccessible"
    assert sorted(unreadable.call_args.args[0]) == [13, 14]
    # Refused before any binding runs, so no dataset answers in part.
    run_binding.assert_not_called()


def test_a_widget_type_builds_at_most_the_servers_limit_of_bindings(
    app: Any,
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    can_view_query: MagicMock,
    readable: MagicMock,
    mocker: MockerFixture,
) -> None:
    from superset_core.widgets import WidgetBinding

    from superset.widgets.registry import registry

    mocker.patch.dict(app.config, {"CANVAS_WIDGET_MAX_BINDINGS": 2})
    build = MagicMock(return_value=[WidgetBinding(f"q{i}", NAMED) for i in range(2)])
    mocker.patch.object(registry["chart"], "build_bindings", build)

    assert client.post(URL.format("chart"), json={}).status_code == 200
    assert run_binding.call_count == 2

    run_binding.reset_mock()
    build.return_value = [WidgetBinding(f"q{i}", NAMED) for i in range(3)]

    assert client.post(URL.format("chart"), json={}).status_code == 500
    run_binding.assert_not_called()


def test_a_widget_type_that_names_a_binding_twice_fails(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    readable: MagicMock,
    mocker: MockerFixture,
) -> None:
    from superset_core.widgets import WidgetBinding

    from superset.widgets.registry import registry

    mocker.patch.object(
        registry["chart"],
        "build_bindings",
        MagicMock(return_value=[WidgetBinding("main", BINDING)] * 2),
    )

    assert client.post(URL.format("chart"), json={}).status_code == 500
    run_binding.assert_not_called()


def test_one_failing_binding_fails_the_request(
    client: Any,
    full_api_access: None,
    canvas: Any,
    run_binding: MagicMock,
    readable: MagicMock,
    mocker: MockerFixture,
) -> None:
    from superset_core.widgets import WidgetBinding

    from superset.widgets.registry import registry

    mocker.patch.object(
        registry["chart"],
        "build_bindings",
        MagicMock(
            return_value=[
                WidgetBinding("main", BINDING),
                WidgetBinding("secret", NAMED),
            ]
        ),
    )
    run_binding.side_effect = [
        DATA,
        SupersetSecurityException(
            SupersetError(
                message="no access to the dataset",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    ]

    assert client.post(URL.format("chart"), json={}).status_code == 403


def test_an_already_classified_failure_keeps_its_classification() -> None:
    from superset.canvas.query_errors import (
        canvas_query_error,
        CanvasQueryError,
        CanvasQueryFailedError,
    )

    error = CanvasQueryError(403, "DatasetNotAccessible", "No access")

    assert canvas_query_error(CanvasQueryFailedError(error)) is error


def test_a_widget_type_gets_the_props_the_callers_draft_stages(
    client: Any,
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    run_binding: MagicMock,
    can_view_query: MagicMock,
    mocker: MockerFixture,
) -> None:
    """A placement read from the caller's draft hands the widget type the
    props the draft stages, over the saved widget's."""
    from superset_core.widgets import Widget

    from superset.widgets.registry import registry

    build = MagicMock(side_effect=Widget.build_bindings)
    mocker.patch.object(registry["chart"], "build_bindings", build)
    staged = FakeResolver()
    staged.props["chart-1"] = {"dataBinding": BINDING, "note": "staged"}
    mocker.patch(
        "superset.commands.canvas.placement_data.load_draft",
        return_value=MagicMock(
            canvas_id=100,
            definition={"nodes": {"chart": {"widgetId": "chart-1"}}},
            resolver=lambda: staged,
        ),
    )

    response = client.post(
        URL.format("chart"), json={}, headers={"X-Canvas-Draft": "token"}
    )

    assert response.status_code == 200
    [request] = [call.args[0] for call in build.call_args_list]
    assert (request.widget_id, request.props["note"]) == ("chart-1", "staged")

    # Without the draft, the saved widget's props.
    client.post(URL.format("chart"), json={})
    assert build.call_args.args[0].props == {"dataBinding": BINDING}


def test_a_previewed_canvas_version_hands_the_type_the_saved_widgets_props(
    client: Any,
    full_api_access: None,
    canvas: Any,
    widget_types: FakeResolver,
    run_binding: MagicMock,
    can_view_query: MagicMock,
    mocker: MockerFixture,
) -> None:
    """The version the host read the placement from goes through the check
    that the caller may read it (``version_snapshot``); widgets aren't
    versioned, so the type gets the saved widget's props, and a draft wins
    over the version."""
    from superset_core.widgets import Widget

    from superset.widgets.registry import registry

    build = MagicMock(side_effect=Widget.build_bindings)
    mocker.patch.object(registry["chart"], "build_bindings", build)
    snapshot = mocker.patch(
        "superset.commands.canvas.placement_data.version_snapshot",
        return_value={"definition": {"nodes": {"chart": {"widgetId": "chart-1"}}}},
    )
    version = "8d2b2b7e-2f5c-4a39-9a4e-3f0c1b2a7d10"

    response = client.post(
        URL.format("chart"), json={}, headers={"X-Canvas-Version": version}
    )

    assert response.status_code == 200
    assert snapshot.call_args.args[1] == UUID(version)
    assert build.call_args.args[0].props == {"dataBinding": BINDING}

    staged = FakeResolver()
    staged.props["chart-1"] = {"dataBinding": BINDING, "note": "staged"}
    mocker.patch(
        "superset.commands.canvas.placement_data.load_draft",
        return_value=MagicMock(
            canvas_id=100,
            definition={"nodes": {"chart": {"widgetId": "chart-1"}}},
            resolver=lambda: staged,
        ),
    )
    snapshot.reset_mock()
    client.post(
        URL.format("chart"),
        json={},
        headers={"X-Canvas-Draft": "token", "X-Canvas-Version": version},
    )

    snapshot.assert_not_called()
    assert build.call_args.args[0].props["note"] == "staged"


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


def test_a_built_query_runs_as_the_caller_with_their_dataset_access(
    client: Any,
    full_api_access: None,
    aggregate_canvas: Canvas,
    aggregate_table: SqlaTable,
    session: Session,
    mocker: MockerFixture,
    can_view_query: MagicMock,
) -> None:
    """A widget type builds the query; the chart data pipeline still runs it as
    the caller, and checks their access to its dataset."""
    from superset_core.widgets import BindingRequest, WidgetBinding

    from superset.extensions import security_manager
    from superset.widgets.registry import registry

    top_two = {
        "datasetId": aggregate_table.id,
        "metrics": ["total_amount"],
        "dimensions": ["category"],
        "orderBy": [{"field": "total_amount", "descending": True}],
        "rowLimit": 2,
    }

    def build(request: BindingRequest) -> list[WidgetBinding]:
        return [WidgetBinding("top_two", top_two)]

    mocker.patch.object(registry["ag-grid-table"], "build_bindings", build)
    url = f"/api/v1/canvas/{aggregate_canvas.id}/placement/amounts/data"
    before = published_state(session)

    response = client.post(url, json={})

    assert response.status_code == 200
    [dataset] = response.json["result"]["datasets"]
    assert dataset["name"] == "top_two"
    assert dataset["inline_data"] == [
        {"category": "B", "total_amount": 100},
        {"category": "F", "total_amount": 90},
    ]
    denied = mocker.patch.object(
        security_manager,
        "raise_for_access",
        side_effect=SupersetSecurityException(
            SupersetError(
                message="no access to the dataset",
                error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
                level=ErrorLevel.ERROR,
            )
        ),
    )
    # Refused as the binding is checked, before it runs.
    assert client.post(url, json={}).status_code == 403
    assert denied.call_args.kwargs["datasource"].id == aggregate_table.id
    # And again as it runs, where the check of the dataset alone passes.
    mocker.patch.object(security_manager, "can_access_datasource", return_value=True)
    assert client.post(url, json={}).status_code == 403
    assert denied.call_args.kwargs["query_context"].datasource.id == aggregate_table.id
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

    def validate(command: GetPlacementDataCommand) -> None:
        nonlocal validated
        validated = True
        command._bindings = {"main": {"datasetId": 13}}

    error = SupersetParseError("SELECT broken", message="Repair the saved expression")

    def query(*args: Any) -> None:
        assert validated
        raise error

    mocker.patch.object(
        GetPlacementDataCommand, "validate", autospec=True, side_effect=validate
    )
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
