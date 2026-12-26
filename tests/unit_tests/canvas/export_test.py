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
"""Canvas widgets run for export: access, scoping, reading order and failures."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session
from superset_core.canvas import StoredWidget
from superset_core.canvas.export_types import GenericDataType, SkipReason

from superset.canvas.data import PlacementData, RuntimeFilter
from superset.commands.canvas.exceptions import (
    CanvasNotFoundError,
    CanvasPlacementNotFoundError,
)
from superset.utils import json
from tests.unit_tests.canvas.fixtures import FakeResolver, inline

pytestmark = pytest.mark.parametrize(
    "app", [{"FEATURE_FLAGS": {"CANVAS": True}}], indirect=True
)

CHART_ID = "6f1c2b6e-1d3a-4c8e-9f8a-0a1b2c3d4e5f"
CHART2_ID = "7a2d3c7f-2e4b-4d9f-8a9b-1b2c3d4e5f60"
OTHER_ID = "8b3e4d80-3f5c-4ea0-9bac-2c3d4e5f6071"
BINDING = {"datasetId": 13, "metrics": ["count"], "dimensions": ["country"]}
BINDING2 = {"datasetId": 14, "metrics": ["sum__amount"], "dimensions": []}
DATA = PlacementData([{"country": "FR", "count": 3}], None, None, {"count": 0})
FR = {"datasetId": 13, "column": "country", "values": ["FR"]}


class UuidResolver(FakeResolver):
    """Widget entities keyed by UUID, as stored canvases hold them."""

    def __init__(self, entities: dict[str, tuple[str, str, dict[str, Any]]]) -> None:
        super().__init__()
        # UUID: (widget type, name, props).
        self.entities = entities

    def widget_types(self, widget_ids: Iterable[str]) -> dict[str, str]:
        return {i: self.entities[i][0] for i in widget_ids if i in self.entities}

    def widgets(self, widget_ids: Iterable[str]) -> dict[str, StoredWidget]:
        return {
            i: StoredWidget(
                widget_type=self.entities[i][0],
                schema_version=1,
                name=self.entities[i][1],
                props=dict(self.entities[i][2]),
                revision=1,
            )
            for i in widget_ids
            if i in self.entities
        }


def definition() -> dict[str, Any]:
    from superset.canvas.definition.schemas import empty_definition

    result = empty_definition()
    result["root"]["children"] = ["tabs", "ghost"]
    result["nodes"] = {
        "tabs": inline("tabs", children=["tab-a", "tab-b"]),
        "tab-a": inline("tab", children=["chart", "fsel"]),
        "tab-b": inline("tab", children=["chart2", "text", "orphan"]),
        "chart": {"widgetId": CHART_ID},
        "fsel": inline("filter"),
        "chart2": {"widgetId": CHART2_ID},
        "text": inline("markdown"),
        # Bound, but its widget entity is gone.
        "ghost": {"widgetId": "9c4f5e91-4061-4fb1-acbd-3d4e5f607182"},
        # Bound inline, but its widget type is not installed.
        "orphan": inline("uninstalled", {"dataBinding": BINDING2}),
    }
    return result


@pytest.fixture
def resolver(widget_types: FakeResolver) -> Iterator[UuidResolver]:
    from superset.canvas.definition import registry

    uuid_resolver = UuidResolver(
        {
            CHART_ID: ("chart", "Revenue by country", {"dataBinding": BINDING}),
            CHART2_ID: ("chart", "Total amount", {"dataBinding": BINDING2}),
            OTHER_ID: ("chart", "Draft chart", {"dataBinding": {"datasetId": 99}}),
        }
    )
    registry.set_widget_resolver(uuid_resolver)
    yield uuid_resolver
    registry.set_widget_resolver(widget_types)


@pytest.fixture
def canvas(
    session: Session, mocker: MockerFixture, resolver: UuidResolver
) -> Iterator[Any]:
    from superset.models.canvas import Canvas

    Canvas.metadata.create_all(session.get_bind())  # pylint: disable=no-member
    canvas = Canvas(
        id=100,
        title="Exec overview",
        definition=json.dumps(definition()),
        definition_version=1,
        revision=1,
    )
    session.add(canvas)
    session.commit()
    mocker.patch("superset.canvas.filters.security_manager.is_admin", return_value=True)
    yield canvas
    session.rollback()


@pytest.fixture
def can_read(mocker: MockerFixture) -> MagicMock:
    return mocker.patch(
        "superset.canvas.export.security_manager.can_access", return_value=True
    )


@pytest.fixture
def run_binding(mocker: MockerFixture) -> MagicMock:
    return mocker.patch("superset.canvas.export.run_binding", return_value=DATA)


def assert_not_found(run_binding: MagicMock) -> None:
    from superset.canvas.export import (
        can_export_canvas,
        iter_canvas_widget_results,
        run_canvas_widget,
    )

    assert can_export_canvas(100) is False
    with pytest.raises(CanvasNotFoundError):
        run_canvas_widget(100, "chart", {}, {})
    assert list(iter_canvas_widget_results(100, {}, {})) == []
    run_binding.assert_not_called()


def test_flag_off_means_not_found(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock, mocker: MockerFixture
) -> None:
    mocker.patch("superset.canvas.export.is_feature_enabled", return_value=False)

    assert_not_found(run_binding)


def test_missing_can_read_canvas_means_not_found(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    can_read.return_value = False

    assert_not_found(run_binding)
    can_read.assert_any_call("can_read", "Canvas")


@pytest.mark.parametrize("granular", [False, True])
def test_running_widgets_needs_the_data_export_permission(
    canvas: Any,
    can_read: MagicMock,
    run_binding: MagicMock,
    mocker: MockerFixture,
    granular: bool,
) -> None:
    from superset.canvas.export import iter_canvas_widget_results, run_canvas_widget
    from superset.commands.canvas.exceptions import CanvasExportForbiddenError

    mocker.patch(
        "superset.canvas.export.is_feature_enabled",
        side_effect=lambda flag: flag == "CANVAS" or granular,
    )
    can_read.side_effect = lambda permission, view: permission == "can_read"

    with pytest.raises(CanvasExportForbiddenError):
        run_canvas_widget(100, "chart", {}, {})
    # Refused at the call, before any result is requested.
    with pytest.raises(CanvasExportForbiddenError):
        iter_canvas_widget_results(100, {}, {})
    run_binding.assert_not_called()


def test_row_filter_applies(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock, mocker: MockerFixture
) -> None:
    """A user who neither edits nor views the canvas, and isn't an admin."""
    mocker.patch(
        "superset.canvas.filters.security_manager.is_admin", return_value=False
    )
    mocker.patch(
        "superset.canvas.filters.security_manager.is_guest_user", return_value=False
    )
    mocker.patch("superset.subjects.filters.get_user_id", return_value=7)
    mocker.patch(
        "superset.subjects.utils.get_user_subject_ids_subquery", return_value=[1]
    )

    assert_not_found(run_binding)


def test_accepts_int_and_uuid(canvas: Any, can_read: MagicMock) -> None:
    from superset.canvas.export import can_export_canvas

    assert can_export_canvas(100) is True
    assert can_export_canvas(UUID(str(canvas.uuid))) is True
    assert can_export_canvas(101) is False


def test_run_widget_passes_reaching_filters_to_run_binding(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import run_canvas_widget

    result = run_canvas_widget(100, "chart", {"fsel": FR}, {})

    assert result.node_id == "chart"
    assert result.widget_id == UUID(CHART_ID)
    assert result.title == "Revenue by country"
    assert result.skipped_reason is None
    binding, runtime_filters = run_binding.call_args.args
    assert binding == BINDING
    assert runtime_filters == [
        RuntimeFilter(datasetId=13, column="country", values=["FR"])
    ]

    # The filter in tab A does not reach the chart in tab B.
    run_canvas_widget(100, "chart2", {"fsel": FR}, {})
    binding, runtime_filters = run_binding.call_args.args
    assert binding == BINDING2
    assert runtime_filters == []


def test_run_widget_converts_placement_data(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import run_canvas_widget

    rows = [{"d": 1700000000000, "n": 3}]
    run_binding.return_value = PlacementData(rows, None, None, {"d": 2, "n": 0})

    (query,) = run_canvas_widget(100, "chart", {}, {}).queries

    assert query.colnames == ["d", "n"]
    assert query.coltypes == [GenericDataType.TEMPORAL, GenericDataType.NUMERIC]
    assert query.data == rows


def test_run_widget_converts_empty_placement_data(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import run_canvas_widget

    run_binding.return_value = PlacementData([], None, None, {"d": 2, "x": 99})

    (query,) = run_canvas_widget(100, "chart", {}, {}).queries

    assert query.colnames == ["d", "x"]
    # An unknown type reads as a string.
    assert query.coltypes == [GenericDataType.TEMPORAL, GenericDataType.STRING]
    assert query.data == []


def test_run_widget_on_markdown_raises_value_error(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import run_canvas_widget

    for node_id in ("text", "fsel", "tabs"):
        with pytest.raises(ValueError, match="not a data widget"):
            run_canvas_widget(100, node_id, {}, {})
    run_binding.assert_not_called()


def test_run_widget_on_ghost_raises_not_found(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import run_canvas_widget

    for node_id in ("ghost", "orphan", "nowhere"):
        with pytest.raises(CanvasPlacementNotFoundError):
            run_canvas_widget(100, node_id, {}, {})
    run_binding.assert_not_called()


def test_run_widget_invalid_filter_raises(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import run_canvas_widget

    invalid = {"datasetId": 13, "column": "country", "values": [{"not": "scalar"}]}

    with pytest.raises(ValidationError):
        run_canvas_widget(100, "chart", {"fsel": invalid}, {})
    run_binding.assert_not_called()


def test_run_widget_propagates_query_failure(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import run_canvas_widget

    run_binding.side_effect = RuntimeError("query failed")

    with pytest.raises(RuntimeError, match="query failed"):
        run_canvas_widget(100, "chart", {}, {})


def test_iter_reading_order_across_tabs(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import iter_canvas_widget_results

    results = list(iter_canvas_widget_results(100, {"fsel": FR}, {}))

    assert [result.node_id for result in results] == ["chart", "chart2"]
    assert [result.title for result in results] == [
        "Revenue by country",
        "Total amount",
    ]
    assert [result.skipped_reason for result in results] == [None, None]
    assert [call.args for call in run_binding.call_args_list] == [
        (BINDING, [RuntimeFilter(datasetId=13, column="country", values=["FR"])]),
        (BINDING2, []),
    ]


def test_iter_skips_failing_widget(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import iter_canvas_widget_results

    def run(binding: dict[str, Any], _filters: Any) -> PlacementData:
        if binding == BINDING:
            raise RuntimeError("query failed")
        return DATA

    run_binding.side_effect = run

    failed, ran = iter_canvas_widget_results(100, {}, {})

    assert (failed.node_id, failed.queries, failed.skipped_reason) == (
        "chart",
        [],
        SkipReason.GENERAL,
    )
    assert failed.title == "Revenue by country"
    assert ran.node_id == "chart2"
    assert ran.skipped_reason is None
    assert ran.queries[0].data == DATA.rows


def test_iter_skips_widget_with_invalid_filter(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import iter_canvas_widget_results

    invalid = {"datasetId": 13, "column": "country", "values": [{"not": "scalar"}]}

    failed, ran = iter_canvas_widget_results(100, {"fsel": invalid}, {})

    assert failed.skipped_reason == SkipReason.GENERAL
    assert ran.skipped_reason is None


def test_iter_propagates_soft_time_limit(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.export import iter_canvas_widget_results

    run_binding.side_effect = SoftTimeLimitExceeded()

    with pytest.raises(SoftTimeLimitExceeded):
        list(iter_canvas_widget_results(100, {}, {}))


def test_reads_published_definition_only(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock, mocker: MockerFixture
) -> None:
    """A draft that rebinds the chart leaves what the export runs unchanged."""
    from superset.canvas.export import iter_canvas_widget_results, run_canvas_widget
    from superset.commands.canvas.draft import CreateCanvasDraftCommand, load_draft
    from superset.commands.canvas.placement_data import placement_in

    entries: dict[str, Any] = {}
    store = MagicMock()
    store.get.side_effect = entries.get
    store.set.side_effect = lambda key, value, timeout=None: entries.update(
        {key: value}
    )
    draft_module = "superset.commands.canvas.draft"
    mocker.patch(
        f"{draft_module}.cache_manager", MagicMock(explore_form_data_cache=store)
    )
    mocker.patch(f"{draft_module}.get_user_id", return_value=1)
    mocker.patch(
        f"{draft_module}.current_app",
        MagicMock(config={"CANVAS_DRAFT_TTL_SECONDS": 60}),
    )
    mocker.patch(f"{draft_module}.security_manager", new_callable=MagicMock)

    token = CreateCanvasDraftCommand(100).run().token
    (key,) = entries
    value = json.loads(entries[key])
    value["definition"]["nodes"]["chart"]["widgetId"] = OTHER_ID
    entries[key] = json.dumps(value)
    draft = load_draft(token)
    assert placement_in(draft.definition, "chart", draft.resolver()).props == {
        "dataBinding": {"datasetId": 99}
    }

    run_canvas_widget(100, "chart", {}, {})
    assert run_binding.call_args.args[0] == BINDING
    list(iter_canvas_widget_results(100, {}, {}))
    assert run_binding.call_args_list[1].args[0] == BINDING


def test_describe_lists_filters_that_reach_a_same_dataset_widget(
    canvas: Any, can_read: MagicMock
) -> None:
    from superset.canvas.export import describe_canvas_export

    value = {"datasetId": 13, "column": "country", "values": ["FR", "DE"]}
    info = describe_canvas_export(100, {"fsel": value}, {})

    assert info.title == "Exec overview"
    assert [(f.name, f.display_value) for f in info.applied_filters] == [
        ("fsel", "FR, DE")
    ]


def test_describe_leaves_out_other_dataset_filters(
    canvas: Any, can_read: MagicMock
) -> None:
    from superset.canvas.export import describe_canvas_export

    other = {"datasetId": 99, "column": "country", "values": ["FR"]}

    assert describe_canvas_export(100, {"fsel": other}, {}).applied_filters == []


def test_semantic_view_widget_runs_and_lists_its_own_filters(
    canvas: Any, can_read: MagicMock, run_binding: MagicMock
) -> None:
    from superset.canvas.data import RuntimeFilter
    from superset.canvas.definition import registry
    from superset.canvas.export import describe_canvas_export, run_canvas_widget

    view_binding = {"semanticViewId": 4, "metrics": ["count"], "dimensions": []}
    resolver = registry.get_widget_resolver()
    resolver.entities[CHART_ID] = ("chart", "Revenue", {"dataBinding": view_binding})
    view_filter = {"semanticViewId": 4, "column": "country", "values": ["FR"]}

    run_canvas_widget(100, "chart", {"fsel": view_filter}, {})
    assert run_binding.call_args.args == (
        view_binding,
        [RuntimeFilter(semanticViewId=4, column="country", values=["FR"])],
    )
    info = describe_canvas_export(100, {"fsel": view_filter}, {})
    assert [(f.name, f.display_value) for f in info.applied_filters] == [("fsel", "FR")]
    assert describe_canvas_export(100, {"fsel": FR}, {}).applied_filters == []


def test_describe_lists_cross_filters(canvas: Any, can_read: MagicMock) -> None:
    from superset.canvas.export import describe_canvas_export

    xchart_id = "ad5a6fa2-5172-4fc2-bdce-4e5f60718293"
    raw = definition()
    raw["nodes"]["tab-a"]["children"].append("xchart")
    raw["nodes"]["xchart"] = {"widgetId": xchart_id}
    canvas.definition = json.dumps(raw)
    from superset.canvas.definition import registry

    resolver = registry.get_widget_resolver()
    resolver.entities[xchart_id] = ("xchart", "Country picker", {})

    info = describe_canvas_export(100, {}, {"xchart": FR})

    assert [(f.name, f.display_value) for f in info.applied_filters] == [
        ("Country picker", "FR")
    ]


def test_describe_time_range_display(canvas: Any, can_read: MagicMock) -> None:
    from superset.canvas.export import describe_canvas_export

    value = {"datasetId": 13, "column": "ds", "timeRange": "Last week"}
    info = describe_canvas_export(100, {"fsel": value}, {})

    assert [f.display_value for f in info.applied_filters] == ["Last week"]


def test_describe_url_is_absolute(
    canvas: Any, can_read: MagicMock, mocker: MockerFixture
) -> None:
    from superset.canvas.export import describe_canvas_export

    mocker.patch(
        "superset.canvas.export.get_url_host",
        return_value="https://superset.example.com/",
    )

    url = describe_canvas_export(100, {}, {}).url

    assert url.startswith("https://superset.example.com/")
    assert url.endswith("/canvas/100/")


def test_describe_missing_canvas_raises_not_found(
    canvas: Any, can_read: MagicMock
) -> None:
    from superset.canvas.export import describe_canvas_export

    with pytest.raises(CanvasNotFoundError):
        describe_canvas_export(101, {}, {})


@pytest.mark.parametrize(
    "granular, permission",
    [(False, "can_csv"), (True, "can_export_data")],
)
@pytest.mark.parametrize("allowed", [True, False])
def test_can_export_data_checks_permission(
    mocker: MockerFixture, granular: bool, permission: str, allowed: bool
) -> None:
    from superset.canvas.export import can_export_data

    mocker.patch("superset.canvas.export.is_feature_enabled", return_value=granular)
    can_access = mocker.patch(
        "superset.canvas.export.security_manager.can_access", return_value=allowed
    )

    assert can_export_data() is allowed
    can_access.assert_called_once_with(permission, "Superset")


def test_generic_data_type_matches_host() -> None:
    from superset.utils.core import GenericDataType as HostGenericDataType

    assert [(m.name, m.value) for m in GenericDataType] == [
        (m.name, m.value) for m in HostGenericDataType
    ]
