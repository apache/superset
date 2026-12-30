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

from typing import Any
from unittest.mock import MagicMock, PropertyMock

import pytest

from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.widgets.builtin import FilterBar, FilterSelect, FilterTimeRange
from superset.widgets.filter_bar_layout import vertical_bar_rows
from superset.widgets.registry import registry
from tests.unit_tests.widgets.series_widget import (
    series_widget,  # noqa: F401
    SeriesWidget,
    WIDGET_TYPE,
)

pytestmark = pytest.mark.usefixtures("series_widget")


def _series_properties(control_values, series):
    widget = registry.get(WIDGET_TYPE)
    assert widget is not None
    schema = widget.get_control_schema(control_values, series)
    return schema["$defs"]["Customization"]["properties"]["series"]


def test_series_stays_open_ended_without_dimension_or_series() -> None:
    # No control values at all.
    series = _series_properties(None, None)
    assert "properties" not in series
    # A grouping dimension but no discovered series values yet.
    series = _series_properties(
        {
            "dataBinding": {
                "datasetId": 1,
                "metrics": ["count"],
                "dimensions": ["gender"],
            }
        },
        [],
    )
    assert "properties" not in series
    # Discovered values but no grouping dimension chosen.
    series = _series_properties(
        {"dataBinding": {"datasetId": 1, "metrics": ["count"]}},
        ["boy", "girl"],
    )
    assert "properties" not in series


def test_series_populated_per_value_with_palette_colors() -> None:
    series = _series_properties(
        {
            "dataBinding": {
                "datasetId": 1,
                "metrics": ["count"],
                "dimensions": ["gender"],
            }
        },
        ["boy", "girl", "other"],
    )
    assert set(series["properties"]) == {"boy", "girl", "other"}
    # Open-ended map is replaced by concrete per-series styles.
    assert "additionalProperties" not in series
    # Each entry is titled by its series value and pre-colored from the palette.
    assert series["properties"]["boy"]["title"] == "boy"
    assert (
        series["properties"]["boy"]["properties"]["color"]["default"]
        == SeriesWidget.PALETTE[0]
    )
    assert (
        series["properties"]["girl"]["properties"]["color"]["default"]
        == SeriesWidget.PALETTE[1]
    )


def test_series_deduped_and_capped() -> None:
    binding = {
        "dataBinding": {
            "datasetId": 1,
            "metrics": ["count"],
            "dimensions": ["gender"],
        }
    }
    # Duplicates collapse (order preserved), so no repeated per-series work.
    series = _series_properties(binding, ["boy", "girl", "boy", "girl"])
    assert list(series["properties"]) == ["boy", "girl"]

    # An oversized list is capped, bounding schema construction / response size.
    many = [f"s{i}" for i in range(SeriesWidget.MAX_SERIES + 50)]
    series = _series_properties(binding, many)
    assert len(series["properties"]) == SeriesWidget.MAX_SERIES


def test_filter_select_registered() -> None:
    assert registry.get("filter.select") is FilterSelect


def test_filter_select_is_titled_like_every_other_widget() -> None:
    # Its renderer draws no label of its own: the canvas titles it by name.
    assert FilterSelect.ui.show_title is True


def test_a_filter_never_gets_fewer_rows_than_its_title_and_control() -> None:
    for widget in (FilterSelect, FilterTimeRange):
        assert widget.ui.min_row_span == 2, widget.__name__
        assert widget.ui.default_size is not None
        assert widget.ui.default_size[1] >= widget.ui.min_row_span, widget.__name__


def test_a_vertical_bar_stacks_its_filters_one_to_a_row() -> None:
    # Its rows are its own, each one whole filter: no row minimum applies there.
    assert FilterBar.stacks_children({"orientation": "vertical"}) is True
    assert FilterBar.stacks_children({"orientation": "horizontal"}) is False
    assert FilterBar.stacks_children(None) is False


def test_a_bar_sizes_itself_for_stacked_filters_exactly_when_it_stacks_them() -> None:
    # One rule decides both, so the bar's height can't drift from how it
    # holds its filters.
    class StacksAlways(FilterBar):
        @classmethod
        def stacks_children(cls, props: dict[str, Any] | None) -> bool:
            return True

    assert StacksAlways.content_rows(None, 3) == vertical_bar_rows(3, False)
    assert StacksAlways.content_rows({"applyMode": "manual"}, 3) == (
        vertical_bar_rows(3, True)
    )
    assert FilterBar.content_rows({"orientation": "horizontal"}, 3) == 3
    assert FilterBar.content_rows({"orientation": "vertical"}, 3) == (
        vertical_bar_rows(3, False)
    )


def test_filter_bar_registered() -> None:
    assert registry.get("filter.bar") is not None


def test_filter_select_dataset_enum_lists_viewable_datasets(mocker) -> None:
    # `name` is a reserved `MagicMock.__init__` kwarg (it names the mock
    # itself for repr), so it has to be set as an attribute afterward rather
    # than passed in the constructor like `id`.
    dataset_a = MagicMock(id=1)
    dataset_a.name = "main.sales"
    dataset_b = MagicMock(id=2)
    dataset_b.name = "birth_names"
    listing = mocker.patch(
        "superset.widgets.builtin.DatasetDAO.list",
        return_value=([dataset_a, dataset_b], -1),
    )
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=None)

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"datasetId": 1}, None)

    assert schema["properties"]["datasetId"]["enum"] == [1, 2]
    assert schema["properties"]["datasetId"]["x-enumNames"] == [
        "main.sales",
        "birth_names",
    ]
    assert listing.call_args.kwargs["page_size"] == FilterSelect.MAX_DATASET_CHOICES


def test_filter_select_dataset_enum_keeps_the_chosen_dataset_past_the_cap(
    mocker,
) -> None:
    listed = MagicMock(id=1)
    listed.name = "a"
    chosen = MagicMock(id=900)
    chosen.name = "z"
    mocker.patch(
        "superset.widgets.builtin.DatasetDAO.list", return_value=([listed], -1)
    )
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=chosen)

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"datasetId": 900}, None)

    assert schema["properties"]["datasetId"]["enum"] == [1, 900]


def test_filter_select_base_schema_does_not_list_datasets(mocker) -> None:
    listing = mocker.patch("superset.widgets.builtin.DatasetDAO.list")
    find_all = mocker.patch("superset.widgets.builtin.DatasetDAO.find_all")

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema(None, None)

    assert schema["properties"]["datasetId"]["enum"] == []
    assert schema["properties"]["datasetId"]["x-enumNames"] == []
    listing.assert_not_called()
    find_all.assert_not_called()


def test_filter_select_dataset_enum_blank_without_viewable_datasets(mocker) -> None:
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=None)

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"datasetId": 1}, None)

    assert schema["properties"]["datasetId"]["enum"] == []
    assert schema["properties"]["datasetId"]["x-enumNames"] == []


def test_filter_select_column_enum_blank_without_dataset(mocker) -> None:
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema(None, None)
    assert schema["properties"]["column"]["enum"] == []


def test_filter_select_column_enum_populated_from_dataset(mocker) -> None:
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    dataset = MagicMock()
    dataset.filterable_column_names = ["region", "product_line"]
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=dataset)

    widget = registry.get("filter.select")
    assert widget is not None
    # A column already chosen (unlike the payload-shape test above, which
    # covers the moment right after picking a dataset, before `column` has
    # ever been set) — re-fetching still enriches the enum, and still
    # includes the already-selected value alongside the rest.
    schema = widget.get_control_schema({"datasetId": 1, "column": "region"}, None)

    assert schema["properties"]["column"]["enum"] == ["region", "product_line"]
    dataset.raise_for_access.assert_called_once()


def test_filter_select_column_enum_populated_before_column_is_ever_set(
    mocker,
) -> None:
    # The control panel only posts `column` once the author has actually
    # touched it — right after picking a dataset, `control_values` is just
    # `{"datasetId": 1}`, with no `column` key at all (unlike the fixture
    # above, which always includes one). `column` needs a default for this
    # payload to validate at all; without one, `parsed` silently falls back
    # to `None` and `dataset_id` below is never seen.
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    dataset = MagicMock()
    dataset.filterable_column_names = ["region", "product_line"]
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=dataset)

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"datasetId": 1}, None)

    assert schema["properties"]["column"]["enum"] == ["region", "product_line"]


def test_filter_select_column_enum_blank_on_access_denied(mocker) -> None:
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    dataset = MagicMock()
    dataset.raise_for_access.side_effect = SupersetSecurityException(mocker.MagicMock())
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=dataset)

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"datasetId": 1}, None)

    assert schema["properties"]["column"]["enum"] == []


def test_filter_time_range_registered_and_accepted_by_the_filter_bar() -> None:
    assert registry.get("filter.time_range") is FilterTimeRange
    filter_bar = registry.get("filter.bar")
    assert filter_bar is not None
    assert filter_bar.behavior.accepted_children is not None
    assert "filter.time_range" in filter_bar.behavior.accepted_children


def test_filter_time_range_column_enum_lists_temporal_columns(mocker) -> None:
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    dataset = MagicMock()
    dataset.dttm_cols = ["order_date"]
    dataset.filterable_column_names = ["country", "order_date"]
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=dataset)

    widget = registry.get("filter.time_range")
    assert widget is not None
    schema = widget.get_control_schema({"datasetId": 1}, None)

    assert schema["properties"]["column"]["enum"] == ["order_date"]
    dataset.raise_for_access.assert_called_once()


def test_filter_time_range_column_enum_blank_on_access_denied(mocker) -> None:
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    dataset = MagicMock()
    dataset.raise_for_access.side_effect = SupersetSecurityException(mocker.MagicMock())
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=dataset)

    widget = registry.get("filter.time_range")
    assert widget is not None
    schema = widget.get_control_schema({"datasetId": 1}, None)

    assert schema["properties"]["column"]["enum"] == []


def test_filter_time_range_column_enum_lists_a_semantic_views_temporal_dimensions(
    mocker,
) -> None:
    _semantic_layers(mocker, True)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_accessible_summaries",
        return_value=[],
    )
    view = _view(4, "orders")
    view.columns = [
        MagicMock(column_name="country", is_dttm=False),
        MagicMock(column_name="order_date", is_dttm=True),
    ]
    view.implementation.selection_identity_version = None
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=view
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch("superset.db.session.get", return_value=view)

    widget = registry.get("filter.time_range")
    assert widget is not None
    schema = widget.get_control_schema({"semanticViewId": 4}, None)

    assert schema["properties"]["semanticViewId"]["enum"] == [4]
    assert schema["properties"]["column"]["enum"] == ["order_date"]
    assert widget.validate_control_values({"semanticViewId": 4, "column": "x"}) == []
    assert [
        error["message"]
        for error in widget.validate_control_values(
            {"datasetId": 1, "semanticViewId": 4, "column": "x"}
        )
    ] == ["Value error, Set at most one of datasetId or semanticViewId"]


def test_filter_time_range_keeps_the_shared_source_checks() -> None:
    """Its own source check replaces the shared one, so it repeats the rest:
    a half-filled form passes, and a version needs a semantic view."""
    from pydantic import ValidationError
    from superset_core.widgets.base import PARTIAL_VALUES

    from superset.widgets.controls import FilterTimeRangeControls

    FilterTimeRangeControls.model_validate(
        {"datasetId": 1, "semanticViewId": 4}, context={PARTIAL_VALUES: True}
    )
    with pytest.raises(ValidationError, match="only applies to a semantic view"):
        FilterTimeRangeControls.model_validate(
            {"datasetId": 1, "column": "ds", "semanticSelectionVersion": "v1"}
        )
    FilterTimeRangeControls.model_validate(
        {"semanticViewId": 4, "column": "ds", "semanticSelectionVersion": "v1"}
    )


@pytest.mark.parametrize(
    "default",
    [
        "past month",
        "2024-04-01 : 2024-02-01",
        "2024-01-01T00:00:00Z : today",
        "LASTDAY(DATETIME('9999-12-31'), week) : today",
    ],
)
def test_filter_time_range_refuses_an_unresolvable_default(default: str) -> None:
    from pydantic import ValidationError

    from superset.widgets.controls import FilterTimeRangeControls

    with pytest.raises(ValidationError, match="not a valid time range"):
        FilterTimeRangeControls.model_validate(
            {"datasetId": 1, "column": "order_date", "defaultTimeRange": default}
        )


@pytest.mark.parametrize("default", ["", "No filter", "Last month"])
def test_filter_time_range_accepts_a_resolvable_default(default: str) -> None:
    from superset.widgets.controls import FilterTimeRangeControls

    FilterTimeRangeControls.model_validate(
        {"datasetId": 1, "column": "order_date", "defaultTimeRange": default}
    )


def test_containers_that_draw_their_own_chrome_reserve_a_row_for_it() -> None:
    """
    A container is grown to fit its children (``_fit``), so anything it draws
    above them has to be counted or the last row lands outside its box -- as a
    group's title did, cutting off the widgets in that row.
    """
    for widget_type in ("group", "tabs"):
        widget = registry.get(widget_type)
        assert widget is not None, widget_type
        assert widget.ui.chrome_rows == 1, widget_type


def test_filter_time_range_without_a_column_reaches_every_chart() -> None:
    assert FilterTimeRange.validate_control_values({}) == []
    assert (
        FilterTimeRange.validate_control_values({"defaultTimeRange": "Last week"}) == []
    )


@pytest.mark.parametrize(
    "values",
    [{"datasetId": 1}, {"column": "order_date"}, {"datasetId": 1, "column": ""}],
)
def test_filter_time_range_takes_dataset_and_column_together(
    values: dict[str, object],
) -> None:
    errors = FilterTimeRange.validate_control_values(values)
    assert len(errors) == 1
    assert "together" in errors[0]["message"]


@pytest.mark.parametrize(
    "values",
    [
        {"dataset_id": 1},
        {"dataset_id": 1, "column": "order_date"},
        {"default_time_range": "Last week"},
    ],
)
def test_filter_time_range_refuses_python_field_names(
    values: dict[str, object],
) -> None:
    errors = FilterTimeRange.validate_control_values(values)
    assert [error["loc"] for error in errors] == [[next(iter(values))]]
    assert "Unknown field" in errors[0]["message"]


def _semantic_layers(mocker, enabled: bool) -> None:
    mocker.patch(
        "superset.semantic_layers.access.is_semantic_layers_enabled",
        return_value=enabled,
    )
    mocker.patch.dict("superset.semantic_layers.registry.registry", {"pg": object()})


def _view(view_id: int, name: str, provider: str = "pg") -> MagicMock:
    """A semantic view as the picker lists it and as the DAO finds it."""
    view = MagicMock(id=view_id)
    view.name = name
    view.provider = provider
    view.semantic_layer.type = provider
    return view


def test_filter_select_semantic_view_enum_lists_readable_views(mocker) -> None:
    _semantic_layers(mocker, True)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    view = _view(4, "orders")
    listing = mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_accessible_summaries",
        return_value=[view],
    )
    mocker.patch("superset.daos.datasource.DatasourceDAO.get_datasource")

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"semanticViewId": 4}, None)

    assert schema["properties"]["semanticViewId"]["enum"] == [4]
    assert schema["properties"]["semanticViewId"]["x-enumNames"] == ["orders"]
    assert listing.call_args.kwargs["limit"] == FilterSelect.MAX_DATASET_CHOICES


def test_filter_select_source_ids_are_served_without_a_null_default() -> None:
    """The model's ``None`` only marks a source unset: served as a plain
    integer, ``default: null`` would contradict the type."""
    widget = registry.get("filter.select")
    assert widget is not None
    properties = widget.get_control_schema(None, None)["properties"]

    for name in ("datasetId", "semanticViewId"):
        assert properties[name]["type"] == "integer", name
        assert properties[name]["x-dynamic"] is True, name
        assert "default" not in properties[name], name


def test_filter_select_pickers_stay_populated_between_sources(mocker) -> None:
    """Switching source, the panel may post both ids for a moment; the pickers
    keep their choices, and the commit refuses the pair."""
    _semantic_layers(mocker, True)
    dataset = MagicMock(id=1)
    dataset.name = "sales"
    mocker.patch(
        "superset.widgets.builtin.DatasetDAO.list", return_value=([dataset], -1)
    )
    view = _view(4, "orders")
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_accessible_summaries",
        return_value=[view],
    )
    mocker.patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    widget = registry.get("filter.select")
    assert widget is not None

    both = {"datasetId": 1, "semanticViewId": 4, "column": "country"}
    schema = widget.get_control_schema(both, None)
    assert schema["properties"]["datasetId"]["enum"] == [1]
    assert schema["properties"]["semanticViewId"]["enum"] == [4]

    assert [error["message"] for error in widget.validate_control_values(both)] == [
        "Value error, Set exactly one of datasetId or semanticViewId"
    ]
    assert widget.validate_control_values({"column": "country"})
    assert widget.validate_control_values({"semanticViewId": 4, "column": "x"}) == []


def test_filter_select_semantic_view_enum_keeps_the_chosen_view(mocker) -> None:
    """A view past the listing's page still names itself in the picker."""
    _semantic_layers(mocker, True)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    listed = _view(9, "accounts")
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_accessible_summaries",
        return_value=[listed],
    )
    chosen = _view(4, "orders")
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=chosen
    )
    mocker.patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    widget = registry.get("filter.select")
    assert widget is not None

    schema = widget.get_control_schema({"semanticViewId": 4}, None)
    assert schema["properties"]["semanticViewId"]["enum"] == [9, 4]
    assert schema["properties"]["semanticViewId"]["x-enumNames"] == [
        "accounts",
        "orders",
    ]

    chosen.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            "no", SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR, ErrorLevel.ERROR
        )
    )
    schema = widget.get_control_schema({"semanticViewId": 4}, None)
    assert schema["properties"]["semanticViewId"]["enum"] == [9]


def test_a_view_whose_provider_is_not_installed_is_not_offered(mocker) -> None:
    _semantic_layers(mocker, True)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_accessible_summaries",
        return_value=[_view(4, "orders"), _view(5, "legacy", provider="gone")],
    )
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id",
        return_value=_view(5, "legacy", provider="gone"),
    )
    mocker.patch("superset.daos.datasource.DatasourceDAO.get_datasource")

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"semanticViewId": 5}, None)

    assert schema["properties"]["semanticViewId"]["enum"] == [4]


def test_filter_select_semantic_view_enum_blank_while_disabled(mocker) -> None:
    _semantic_layers(mocker, False)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=None)
    listing = mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_accessible_summaries"
    )

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"datasetId": 1}, None)

    assert schema["properties"]["semanticViewId"]["enum"] == []
    listing.assert_not_called()


def test_filter_select_column_enum_lists_a_semantic_views_dimensions(
    mocker,
) -> None:
    _semantic_layers(mocker, False)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    view = _view(4, "orders")
    view.column_names = ["country", "order_date"]
    get = mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"semanticViewId": 4}, None)

    assert schema["properties"]["column"]["enum"] == ["country", "order_date"]
    assert get.call_args.args[1] == 4
    view.raise_for_access.assert_called()


def test_the_selection_version_offers_the_chosen_views_current_one(mocker) -> None:
    _semantic_layers(mocker, True)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    mocker.patch("superset.widgets.builtin.DatasetDAO.find_by_id", return_value=None)
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_accessible_summaries",
        return_value=[],
    )
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_by_id", return_value=None
    )
    view = _view(4, "orders")
    view.column_names = ["country"]
    view.implementation.selection_identity_version = "v2"
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch("superset.db.session.get", return_value=view)

    for widget_type, values, path in (
        ("filter.select", {"semanticViewId": 4}, ("semanticSelectionVersion",)),
        (
            "metric-tile",
            {"dataBinding": {"semanticViewId": 4, "metrics": ["revenue"]}},
            ("$defs", "DataBinding", "properties", "semanticSelectionVersion"),
        ),
    ):
        widget = registry.get(widget_type)
        assert widget is not None
        node = widget.get_control_schema(values, None)
        if path[0] != "$defs":
            node = node["properties"]
        for key in path:
            node = node[key]
        assert (node["enum"], node["default"]) == (["v2"], "v2"), widget_type

    view.implementation.selection_identity_version = None
    widget = registry.get("filter.select")
    assert widget is not None
    node = widget.get_control_schema({"semanticViewId": 4}, None)["properties"][
        "semanticSelectionVersion"
    ]
    assert (node["enum"], "default" in node) == ([], False)

    node = widget.get_control_schema({"datasetId": 1}, None)["properties"][
        "semanticSelectionVersion"
    ]
    assert (node["enum"], "default" in node) == ([], False)


def test_a_missing_or_failing_provider_leaves_the_rest_of_the_form_enriched(
    mocker,
) -> None:
    _semantic_layers(mocker, True)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    mocker.patch(
        "superset.daos.semantic_layer.SemanticViewDAO.find_accessible_summaries",
        return_value=[_view(4, "orders")],
    )
    view = _view(4, "orders", provider="gone")
    type(view).column_names = PropertyMock(side_effect=KeyError("gone"))
    type(view).columns = PropertyMock(side_effect=KeyError("gone"))
    type(view.implementation).selection_identity_version = PropertyMock(
        side_effect=KeyError("gone")
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch("superset.db.session.get", return_value=view)

    for widget_type in ("filter.select", "filter.time_range"):
        widget = registry.get(widget_type)
        assert widget is not None
        schema = widget.get_control_schema({"semanticViewId": 4}, None)
        assert schema["properties"]["semanticViewId"]["enum"] == [4], widget_type
        assert schema["properties"]["column"]["enum"] == [], widget_type
        assert schema["properties"]["semanticSelectionVersion"]["enum"] == []

    # An installed provider that fails while listing dimensions.
    view.semantic_layer.type = "pg"
    for widget_type in ("filter.select", "filter.time_range"):
        widget = registry.get(widget_type)
        assert widget is not None
        schema = widget.get_control_schema({"semanticViewId": 4}, None)
        assert schema["properties"]["semanticViewId"]["enum"] == [4], widget_type
        assert schema["properties"]["column"]["enum"] == [], widget_type


def test_filter_select_column_enum_blank_for_an_unreadable_semantic_view(
    mocker,
) -> None:
    _semantic_layers(mocker, False)
    mocker.patch("superset.widgets.builtin.DatasetDAO.list", return_value=([], -1))
    view = MagicMock()
    view.column_names = ["secret"]
    view.raise_for_access.side_effect = SupersetSecurityException(MagicMock())
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )

    widget = registry.get("filter.select")
    assert widget is not None
    schema = widget.get_control_schema({"semanticViewId": 4}, None)

    assert schema["properties"]["column"]["enum"] == []
