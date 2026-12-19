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

from typing import Any
from unittest.mock import MagicMock, PropertyMock

from pytest_mock import MockerFixture

from superset.commands.explore.get import GetExploreCommand
from superset.commands.explore.parameters import CommandParameters
from superset.connectors.sqla.models import SqlaTable, TableColumn


def test_explore_returns_the_chart_time_scope(mocker: MockerFixture) -> None:
    """Explore gets the chart's own time scope to apply a dashboard time range."""
    dataset: SqlaTable = SqlaTable(
        id=42,
        table_name="orders",
        main_dttm_col="ds",
        columns=[
            TableColumn(column_name="ds", is_dttm=True),
            TableColumn(column_name="created_at", is_dttm=True),
        ],
    )
    mocker.patch.object(
        SqlaTable, "data", new_callable=PropertyMock, return_value={"name": "orders"}
    )
    mocker.patch(
        "superset.commands.explore.get.get_form_data",
        return_value=({"x_axis": "created_at"}, None),
    )
    mocker.patch(
        "superset.commands.explore.get.get_datasource_info",
        side_effect=lambda id, kind, form: (id, kind),
    )
    mocker.patch(
        "superset.commands.explore.get.utils.convert_legacy_filters_into_adhoc"
    )
    mocker.patch("superset.commands.explore.get.utils.merge_extra_filters")
    mocker.patch("superset.commands.explore.get.utils.merge_request_params")
    mocker.patch("superset.commands.explore.get.request", new=MagicMock())
    mocker.patch(
        "superset.commands.explore.get.sanitize_datasource_data",
        side_effect=lambda data: data,
    )
    mocker.patch(
        "superset.commands.explore.get.security_manager"
    ).can_access.return_value = True
    mocker.patch(
        "superset.commands.explore.get.DatasourceDAO.get_datasource",
        return_value=dataset,
    )
    mocker.patch(
        "superset.commands.explore.get.DatasetDAO.get_rls_filters_for_dataset",
        return_value=[],
    )

    result: dict[str, Any] | None = GetExploreCommand(
        CommandParameters(None, None, 42, "table", None)
    ).run()

    assert result is not None
    assert result["time_scope"] == {
        "known": True,
        "columns": ["created_at", "ds"],
        "time_column": None,
        "axis_time_column": "created_at",
    }


def _explore_semantic_view(
    mocker: MockerFixture,
    form_data: dict[str, Any],
    data: dict[str, Any] | Exception,
    merge: bool = False,
) -> dict[str, Any] | None:
    """Run Explore on a semantic view whose datasource data is ``data``.

    ``data`` may be the provider fault reading it raises. With ``merge``, the
    dashboard context in ``form_data`` is merged as Explore does.
    """
    from superset.semantic_layers.models import SemanticView

    view: SemanticView = SemanticView(id=42, name="orders_view")
    behavior: dict[str, Any] = (
        {"side_effect": data} if isinstance(data, Exception) else {"return_value": data}
    )
    mocker.patch.object(SemanticView, "data", new_callable=PropertyMock, **behavior)
    # The scope comes from the dimensions in the datasource data: reading the
    # view's columns again would query the semantic layer a second time.
    for name in ("columns", "main_dttm_col"):
        mocker.patch.object(
            SemanticView,
            name,
            new_callable=PropertyMock,
            side_effect=AssertionError(f"{name} read"),
        )
    mocker.patch(
        "superset.commands.explore.get.get_form_data", return_value=(form_data, None)
    )
    mocker.patch(
        "superset.commands.explore.get.get_datasource_info",
        side_effect=lambda id, kind, form: (id, kind),
    )
    mocker.patch(
        "superset.commands.explore.get.utils.convert_legacy_filters_into_adhoc"
    )
    if not merge:
        mocker.patch("superset.commands.explore.get.utils.merge_extra_filters")
    mocker.patch("superset.commands.explore.get.utils.merge_request_params")
    mocker.patch("superset.commands.explore.get.request", new=MagicMock())
    mocker.patch(
        "superset.commands.explore.get.sanitize_datasource_data",
        side_effect=lambda data: data,
    )
    mocker.patch(
        "superset.commands.explore.get.security_manager"
    ).can_access.return_value = True
    mocker.patch(
        "superset.commands.explore.get.DatasourceDAO.get_datasource",
        return_value=view,
    )
    return GetExploreCommand(
        CommandParameters(None, None, 42, "semantic_view", None)
    ).run()


def test_explore_returns_a_semantic_view_time_scope(mocker: MockerFixture) -> None:
    """A semantic view's time scope comes from its time dimensions.

    Its tile query applies a dashboard time range to the chart's time columns
    only, as for a SQL dataset with the same columns, so Explore opened from
    the dashboard shows the same ranges.
    """
    result = _explore_semantic_view(
        mocker,
        {"x_axis": "created_at"},
        {
            "name": "orders_view",
            "columns": [
                {"column_name": "ds", "is_dttm": True},
                {"column_name": "created_at", "is_dttm": True},
                {"column_name": "country", "is_dttm": False},
            ],
            "main_dttm_col": "ds",
            "always_filter_main_dttm": False,
        },
    )
    assert result is not None
    assert result["time_scope"] == {
        "known": True,
        "columns": ["created_at", "ds"],
        "time_column": None,
        "axis_time_column": "created_at",
    }


def test_explore_semantic_view_without_dimensions_has_an_unknown_scope(
    mocker: MockerFixture,
) -> None:
    """Without dimension data, every time filter takes the range, as before."""
    result = _explore_semantic_view(
        mocker, {"x_axis": "created_at"}, {"name": "orders_view"}
    )
    assert result is not None
    assert result["time_scope"]["known"] is False


_VIEW_DATA: dict[str, Any] = {
    "name": "orders_view",
    "columns": [
        {"column_name": "ds", "is_dttm": True},
        {"column_name": "created_at", "is_dttm": True},
        {"column_name": "updated_at", "is_dttm": True},
    ],
    "main_dttm_col": "ds",
    "always_filter_main_dttm": False,
}


def _dashboard_form_data() -> dict[str, Any]:
    return {
        "x_axis": "created_at",
        "adhoc_filters": [
            {
                "clause": "WHERE",
                "expressionType": "SIMPLE",
                "operator": "TEMPORAL_RANGE",
                "subject": subject,
                "comparator": comparator,
            }
            for subject, comparator in (
                ("ds", "No filter"),
                ("updated_at", "2000-01-01 : 2001-01-01"),
            )
        ],
        "extra_form_data": {"time_range": "Last week"},
    }


def _comparators(result: dict[str, Any] | None) -> list[tuple[str, str]]:
    assert result is not None
    return [
        (flt["subject"], flt["comparator"])
        for flt in result["form_data"]["adhoc_filters"]
    ]


def test_explore_merges_a_semantic_view_range_from_its_datasource_data(
    mocker: MockerFixture,
) -> None:
    """The dashboard range merge reads the view's dimensions from its datasource
    data, loaded once, not from the semantic layer again."""
    from superset.semantic_layers.models import SemanticView

    result = _explore_semantic_view(
        mocker, _dashboard_form_data(), dict(_VIEW_DATA), merge=True
    )
    assert _comparators(result) == [
        ("ds", "Last week"),
        ("updated_at", "2000-01-01 : 2001-01-01"),
    ]
    assert result is not None
    assert result["time_scope"]["known"] is True
    assert SemanticView.__dict__["data"].call_count == 1


def test_explore_semantic_view_provider_fault_has_no_time_scope(
    mocker: MockerFixture,
) -> None:
    """A provider fault reading the view leaves its time columns unknown: the
    request succeeds without a time scope, and the range lands on every time
    filter, as before."""
    from superset.semantic_layers.exceptions import SemanticLayerExecutionError

    result = _explore_semantic_view(
        mocker, _dashboard_form_data(), SemanticLayerExecutionError(), merge=True
    )
    assert result is not None
    assert "time_scope" not in result
    assert _comparators(result) == [
        ("ds", "Last week"),
        ("updated_at", "Last week"),
    ]


def test_explore_dataset_with_unreadable_data_has_no_time_scope(
    mocker: MockerFixture,
) -> None:
    """A dataset whose data cannot be loaded (a broken database connection)
    leaves its time columns unknown: Explore still returns its error message
    instead of reading the datasource again, and no time scope is computed."""
    from superset.exceptions import SupersetException

    dataset: SqlaTable = SqlaTable(id=42, table_name="orders", main_dttm_col="ds")
    mocker.patch.object(
        SqlaTable,
        "data",
        new_callable=PropertyMock,
        side_effect=SupersetException("broken"),
    )
    mocker.patch(
        "superset.commands.explore.get.get_form_data",
        return_value=({"x_axis": "created_at"}, None),
    )
    mocker.patch(
        "superset.commands.explore.get.get_datasource_info",
        side_effect=lambda id, kind, form: (id, kind),
    )
    mocker.patch(
        "superset.commands.explore.get.utils.convert_legacy_filters_into_adhoc"
    )
    merge = mocker.patch("superset.commands.explore.get.utils.merge_extra_filters")
    mocker.patch("superset.commands.explore.get.utils.merge_request_params")
    mocker.patch("superset.commands.explore.get.request", new=MagicMock())
    mocker.patch(
        "superset.commands.explore.get.sanitize_datasource_data",
        side_effect=lambda data: data,
    )
    mocker.patch(
        "superset.commands.explore.get.security_manager"
    ).can_access.return_value = True
    mocker.patch(
        "superset.commands.explore.get.DatasourceDAO.get_datasource",
        return_value=dataset,
    )
    mocker.patch(
        "superset.commands.explore.get.DatasetDAO.get_rls_filters_for_dataset",
        return_value=[],
    )
    get_scope = mocker.patch("superset.commands.explore.get.get_explore_time_scope")

    result: dict[str, Any] | None = GetExploreCommand(
        CommandParameters(None, None, 42, "table", None)
    ).run()

    assert result is not None
    assert result["message"] == "broken"
    assert "time_scope" not in result
    get_scope.assert_not_called()
    assert merge.call_args.args[1] is None
