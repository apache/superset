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

from collections.abc import Iterator
from io import BytesIO
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pandas as pd
import pytest
import yaml
from pytest_mock import MockerFixture

from superset.commands.dashboard.exceptions import DashboardNotFoundError
from superset.commands.dashboard.export_example import (
    _make_bytes_generator,
    _make_yaml_generator,
    export_chart,
    export_dataset_data,
    export_dataset_yaml,
    ExportExampleCommand,
    prune_excluded_references,
    remap_position,
    sanitize_filename,
)
from superset.common.db_query_status import QueryStatus
from superset.errors import ErrorLevel, SupersetError, SupersetErrorType
from superset.exceptions import SupersetSecurityException
from superset.utils import json
from tests.fixtures.time_range_enforcement import make_dataset, set_limits
from tests.fixtures.time_range_policy import policy, set_limits_flag


def test_sanitize_filename_basic():
    """Test basic filename sanitization."""
    assert sanitize_filename("my_dashboard") == "my_dashboard"
    assert sanitize_filename("My Dashboard") == "My_Dashboard"
    assert sanitize_filename("test-name") == "test-name"


def test_sanitize_filename_special_chars():
    """Test sanitization of special characters."""
    assert sanitize_filename("test/name") == "test_name"
    assert sanitize_filename("test:name") == "test_name"
    assert sanitize_filename("test<>name") == "test_name"


def test_sanitize_filename_collapses_underscores():
    """Test that multiple underscores are collapsed."""
    assert sanitize_filename("test___name") == "test_name"
    assert sanitize_filename("a  b  c") == "a_b_c"


def test_make_yaml_generator():
    """Test YAML generator function."""
    config = {"key": "value", "number": 42}
    generator = _make_yaml_generator(config)

    result = generator()
    assert isinstance(result, bytes)

    parsed = yaml.safe_load(result.decode("utf-8"))
    assert parsed == config


def test_make_bytes_generator():
    """Test bytes generator function."""
    data = b"test binary data"
    generator = _make_bytes_generator(data)

    result = generator()
    assert result == data


def test_export_dataset_yaml():
    """Test dataset YAML export."""
    # Create mock dataset
    mock_dataset = MagicMock()
    mock_dataset.table_name = "test_table"
    mock_dataset.main_dttm_col = "created_at"
    mock_dataset.description = "Test description"
    mock_dataset.default_endpoint = None
    mock_dataset.offset = 0
    mock_dataset.cache_timeout = None
    mock_dataset.catalog = None
    mock_dataset.sql = None
    mock_dataset.template_params = None
    mock_dataset.filter_select_enabled = True
    mock_dataset.fetch_values_predicate = None
    mock_dataset.extra = None
    mock_dataset.normalize_columns = False
    mock_dataset.always_filter_main_dttm = False
    mock_dataset.uuid = uuid4()
    mock_dataset.metrics = []
    mock_dataset.columns = []

    result = export_dataset_yaml(mock_dataset)

    assert result["table_name"] == "test_table"
    assert result["main_dttm_col"] == "created_at"
    assert result["description"] == "Test description"
    assert result["uuid"] == str(mock_dataset.uuid)
    assert result["version"] == "1.0.0"
    # Schema should be None (use target database default)
    assert result["schema"] is None


@pytest.mark.parametrize(
    "engine, marker, expected_sql",
    [
        ("sybase", "sybase_ase", "SELECT CAST(x AS BYTEA) FROM t"),
        ("sybase_sqlany", "sybase_sqlany", "SELECT CAST(x AS TIMESTAMP) FROM t"),
    ],
)
def test_sybase_example_timestamp_round_trip(
    mocker: MockerFixture, engine: str, marker: str, expected_sql: str
) -> None:
    """Preserved virtual SQL distinguishes ASE row versions from SQL Anywhere dates."""
    from superset.commands.importers.v1.examples import transpile_virtual_dataset_sql

    dataset = _make_definition_dataset(1, "t")
    dataset.database.db_engine_spec.engine = engine
    dataset.sql = "SELECT CAST(x AS TIMESTAMP) FROM t"
    config = export_dataset_yaml(dataset, preserve_virtual=True)
    assert config["source_db_engine"] == marker

    mock_db = mocker.patch("superset.commands.importers.v1.examples.db")
    mock_db.session.get.return_value.db_engine_spec.engine = "postgresql"
    transpile_virtual_dataset_sql(config, 1)

    assert config["sql"] == expected_sql


def test_export_dataset_yaml_with_metrics():
    """Test dataset YAML export includes metrics."""
    mock_metric = MagicMock()
    mock_metric.metric_name = "count"
    mock_metric.verbose_name = "Count"
    mock_metric.metric_type = "count"
    mock_metric.expression = "COUNT(*)"
    mock_metric.description = "Row count"
    mock_metric.d3format = None
    mock_metric.currency = None
    mock_metric.extra = None
    mock_metric.warning_text = None

    mock_dataset = MagicMock()
    mock_dataset.table_name = "test_table"
    mock_dataset.main_dttm_col = None
    mock_dataset.description = None
    mock_dataset.default_endpoint = None
    mock_dataset.offset = 0
    mock_dataset.cache_timeout = None
    mock_dataset.catalog = None
    mock_dataset.sql = None
    mock_dataset.template_params = None
    mock_dataset.filter_select_enabled = True
    mock_dataset.fetch_values_predicate = None
    mock_dataset.extra = None
    mock_dataset.normalize_columns = False
    mock_dataset.always_filter_main_dttm = False
    mock_dataset.uuid = uuid4()
    mock_dataset.metrics = [mock_metric]
    mock_dataset.columns = []

    result = export_dataset_yaml(mock_dataset)

    assert len(result["metrics"]) == 1
    assert result["metrics"][0]["metric_name"] == "count"
    assert result["metrics"][0]["expression"] == "COUNT(*)"


def test_export_chart():
    """Test chart YAML export."""
    mock_chart = MagicMock()
    mock_chart.slice_name = "Test Chart"
    mock_chart.description = "A test chart"
    mock_chart.certified_by = None
    mock_chart.certification_details = None
    mock_chart.viz_type = "table"
    mock_chart.params_dict = {"groupby": ["col1"]}
    mock_chart.cache_timeout = None
    mock_chart.uuid = uuid4()

    dataset_uuid = str(uuid4())

    result = export_chart(mock_chart, dataset_uuid)

    assert result["slice_name"] == "Test Chart"
    assert result["description"] == "A test chart"
    assert result["viz_type"] == "table"
    assert result["params"] == {"groupby": ["col1"]}
    assert result["uuid"] == str(mock_chart.uuid)
    assert result["dataset_uuid"] == dataset_uuid
    assert result["version"] == "1.0.0"
    # query_context should be None (contains stale IDs)
    assert result["query_context"] is None


def test_export_example_command_not_found():
    """Test ExportExampleCommand raises error for non-existent dashboard."""
    with patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao:
        mock_dao.find_by_id.return_value = None

        command = ExportExampleCommand(dashboard_id=9999)

        with pytest.raises(DashboardNotFoundError):
            list(command.run())


def test_export_example_command_single_dataset():
    """Test ExportExampleCommand with single dataset dashboard."""
    # Create mock objects
    mock_chart = MagicMock()
    mock_chart.id = 1
    mock_chart.uuid = uuid4()
    mock_chart.slice_name = "Test Chart"
    mock_chart.description = None
    mock_chart.certified_by = None
    mock_chart.certification_details = None
    mock_chart.viz_type = "table"
    mock_chart.params_dict = {}
    mock_chart.cache_timeout = None

    mock_dataset = MagicMock()
    mock_dataset.id = 1
    mock_dataset.uuid = uuid4()
    mock_dataset.table_name = "test_table"
    mock_dataset.main_dttm_col = None
    mock_dataset.description = None
    mock_dataset.default_endpoint = None
    mock_dataset.offset = 0
    mock_dataset.cache_timeout = None
    mock_dataset.catalog = None
    mock_dataset.schema = None
    mock_dataset.sql = None
    mock_dataset.template_params = None
    mock_dataset.filter_select_enabled = True
    mock_dataset.fetch_values_predicate = None
    mock_dataset.extra = None
    mock_dataset.normalize_columns = False
    mock_dataset.always_filter_main_dttm = False
    mock_dataset.metrics = []
    mock_dataset.columns = []
    mock_dataset.database = MagicMock()

    mock_chart.datasource = mock_dataset

    mock_dashboard = MagicMock()
    mock_dashboard.id = 1
    mock_dashboard.uuid = uuid4()
    mock_dashboard.dashboard_title = "Test Dashboard"
    mock_dashboard.description = None
    mock_dashboard.css = None
    mock_dashboard.slug = "test-dashboard"
    mock_dashboard.certified_by = None
    mock_dashboard.certification_details = None
    mock_dashboard.published = True
    mock_dashboard.position = {}
    mock_dashboard.json_metadata = "{}"
    mock_dashboard.slices = [mock_chart]

    with (
        patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao,
        patch(
            "superset.commands.dashboard.export_example.export_dataset_data"
        ) as mock_export_data,
    ):
        mock_dao.find_by_id.return_value = mock_dashboard
        mock_export_data.return_value = b"parquet data"

        command = ExportExampleCommand(dashboard_id=1, export_data=True)
        files = dict(command.run())

        # Should have single dataset structure
        assert "dataset.yaml" in files
        assert "data.parquet" in files
        assert "dashboard.yaml" in files
        assert any(f.startswith("charts/") for f in files)

        # Verify content generators work
        dataset_content = files["dataset.yaml"]()
        assert isinstance(dataset_content, bytes)
        dataset_yaml = yaml.safe_load(dataset_content.decode("utf-8"))
        assert dataset_yaml["table_name"] == "test_table"


def test_export_example_command_no_data():
    """Test ExportExampleCommand with export_data=False."""
    mock_chart = MagicMock()
    mock_chart.id = 1
    mock_chart.uuid = uuid4()
    mock_chart.slice_name = "Test Chart"
    mock_chart.description = None
    mock_chart.certified_by = None
    mock_chart.certification_details = None
    mock_chart.viz_type = "table"
    mock_chart.params_dict = {}
    mock_chart.cache_timeout = None

    mock_dataset = MagicMock()
    mock_dataset.id = 1
    mock_dataset.uuid = uuid4()
    mock_dataset.table_name = "test_table"
    mock_dataset.main_dttm_col = None
    mock_dataset.description = None
    mock_dataset.default_endpoint = None
    mock_dataset.offset = 0
    mock_dataset.cache_timeout = None
    mock_dataset.catalog = None
    mock_dataset.schema = None
    mock_dataset.sql = None
    mock_dataset.template_params = None
    mock_dataset.filter_select_enabled = True
    mock_dataset.fetch_values_predicate = None
    mock_dataset.extra = None
    mock_dataset.normalize_columns = False
    mock_dataset.always_filter_main_dttm = False
    mock_dataset.metrics = []
    mock_dataset.columns = []

    mock_chart.datasource = mock_dataset

    mock_dashboard = MagicMock()
    mock_dashboard.id = 1
    mock_dashboard.uuid = uuid4()
    mock_dashboard.dashboard_title = "Test Dashboard"
    mock_dashboard.description = None
    mock_dashboard.css = None
    mock_dashboard.slug = "test-dashboard"
    mock_dashboard.certified_by = None
    mock_dashboard.certification_details = None
    mock_dashboard.published = True
    mock_dashboard.position = {}
    mock_dashboard.json_metadata = "{}"
    mock_dashboard.slices = [mock_chart]

    with patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao:
        mock_dao.find_by_id.return_value = mock_dashboard

        command = ExportExampleCommand(dashboard_id=1, export_data=False)
        files = dict(command.run())

        # Should have dataset.yaml but no data.parquet
        assert "dataset.yaml" in files
        assert "data.parquet" not in files
        assert "dashboard.yaml" in files


def _make_data_export_dataset(rows: list[dict[str, Any]]) -> MagicMock:
    """A dataset mock whose query() returns ``rows`` as a DataFrame."""
    import pandas as pd

    dataset = MagicMock()
    dataset.table_name = "private_table"
    dataset.database = MagicMock()  # truthy
    dataset.columns = [
        MagicMock(column_name=name, expression=None) for name in ("uid", "data")
    ]
    result = MagicMock()
    result.status = QueryStatus.SUCCESS
    result.df = pd.DataFrame(rows)
    dataset.query.return_value = result
    return dataset


@pytest.fixture
def patched_db() -> Iterator[MagicMock]:
    """Patch ``superset.db`` so merge() returns the dataset unchanged."""
    with patch("superset.db") as mock_db:
        mock_db.session.merge.side_effect = lambda d: d
        yield mock_db


def test_export_dataset_data_skips_when_access_denied(patched_db: MagicMock) -> None:
    """
    A requester without access to the dataset must get no data file, and the
    underlying rows must never be fetched (no fallback raw read).
    """
    dataset = _make_data_export_dataset([{"uid": 1, "data": "secret"}])
    dataset.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )

    assert export_dataset_data(dataset) is None

    dataset.raise_for_access.assert_called_once()
    dataset.query.assert_not_called()


@pytest.mark.parametrize(("enabled", "exported"), [(True, False), (False, True)])
def test_export_leaves_out_data_the_dashboard_time_range_limits_apply_to(
    mocker: MockerFixture, patched_db: MagicMock, enabled: bool, exported: bool
) -> None:
    """A limit set only on the exported dashboard leaves out its dataset's data."""
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import security_manager
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    set_limits_flag(mocker, enabled)
    mocker.patch.object(security_manager, "raise_for_access")
    set_limits(mocker, None)
    result = MagicMock(status=QueryStatus.SUCCESS, df=pd.DataFrame({"name": ["a"]}))
    mocker.patch.object(SqlaTable, "query", return_value=result)
    dashboard = Dashboard(
        id=3,
        json_metadata=json.dumps({"time_range_limits": policy(max_span=(30, "P1D"))}),
        slices=[Slice(id=11, slice_name="c", params="{}", table=make_dataset())],
    )
    mocker.patch(
        "superset.commands.dashboard.export_example.DashboardDAO.find_by_id",
        return_value=dashboard,
    )

    files = dict(ExportExampleCommand(dashboard_id=3, export_data=True).run())

    assert ("data.parquet" in files) == exported


def test_export_dataset_data_fetches_through_query_path(patched_db: MagicMock) -> None:
    """
    Rows are fetched through the dataset's own query builder (which applies the
    per-row filters), and exactly those rows are what gets written to Parquet.
    """
    import pandas as pd

    own_rows = [{"uid": 6, "data": "row-for-user-6"}]
    dataset = _make_data_export_dataset(own_rows)

    payload = export_dataset_data(dataset)

    assert payload is not None
    dataset.raise_for_access.assert_called_once()
    dataset.query.assert_called_once()

    # The fetch goes through query() with a column projection, not a raw read.
    query_obj = dataset.query.call_args.args[0]
    assert query_obj["columns"] == ["uid", "data"]
    assert query_obj["is_timeseries"] is False
    assert "row_limit" in query_obj

    # Only the rows query() returned are exported.
    exported = pd.read_parquet(BytesIO(payload))
    assert exported.to_dict("records") == own_rows


def test_export_dataset_data_applies_row_limit_at_query_level(
    patched_db: MagicMock,
) -> None:
    """sample_rows is passed as a SQL-level row_limit, not applied post-fetch."""
    dataset = _make_data_export_dataset([{"uid": 1, "data": "a"}])

    export_dataset_data(dataset, sample_rows=5)

    query_obj = dataset.query.call_args.args[0]
    assert query_obj["row_limit"] == 5


def test_export_dataset_data_skips_on_failed_query(patched_db: MagicMock) -> None:
    """
    The query path signals failure via status rather than raising, so a failed
    query must yield no data file instead of an empty/partial Parquet.
    """
    dataset = _make_data_export_dataset([{"uid": 1, "data": "a"}])
    dataset.query.return_value.status = QueryStatus.FAILED

    assert export_dataset_data(dataset) is None


def _make_definition_dataset(dataset_id: int, table_name: str) -> MagicMock:
    """A dataset mock populated enough for export_dataset_yaml to serialize."""
    dataset = MagicMock()
    dataset.id = dataset_id
    dataset.uuid = uuid4()
    dataset.table_name = table_name
    dataset.main_dttm_col = None
    dataset.description = None
    dataset.default_endpoint = None
    dataset.offset = 0
    dataset.cache_timeout = None
    dataset.catalog = None
    dataset.schema = None
    dataset.sql = None
    dataset.template_params = None
    dataset.filter_select_enabled = True
    dataset.fetch_values_predicate = None
    dataset.extra = None
    dataset.normalize_columns = False
    dataset.always_filter_main_dttm = False
    dataset.metrics = []
    dataset.columns = []
    dataset.database = MagicMock()
    return dataset


def _make_definition_chart(
    chart_id: int, name: str | None, dataset: MagicMock
) -> MagicMock:
    chart = MagicMock()
    chart.id = chart_id
    chart.uuid = uuid4()
    chart.slice_name = name
    chart.description = None
    chart.certified_by = None
    chart.certification_details = None
    chart.viz_type = "table"
    chart.params_dict = {}
    chart.cache_timeout = None
    chart.datasource = dataset
    return chart


def _make_definition_dashboard(charts: list[MagicMock]) -> MagicMock:
    dashboard = MagicMock()
    dashboard.id = 1
    dashboard.uuid = uuid4()
    dashboard.dashboard_title = "Test Dashboard"
    dashboard.description = None
    dashboard.css = None
    dashboard.slug = "test-dashboard"
    dashboard.certified_by = None
    dashboard.certification_details = None
    dashboard.published = True
    dashboard.position = {}
    dashboard.json_metadata = "{}"
    dashboard.slices = charts
    return dashboard


def test_export_example_command_omits_definitions_without_access() -> None:
    """
    A member dataset the requester cannot access (raise_for_access raising) and
    the chart backed by it must be left out of the exported definitions, while
    an accessible dataset and its chart are still exported. This mirrors the
    per-dataset access check #40976 applied to the exported sample data.
    """
    accessible_a = _make_definition_dataset(10, "accessible_a")
    accessible_b = _make_definition_dataset(11, "accessible_b")
    restricted_ds = _make_definition_dataset(12, "restricted_table")
    restricted_ds.raise_for_access.side_effect = SupersetSecurityException(
        SupersetError(
            message="denied",
            error_type=SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR,
            level=ErrorLevel.ERROR,
        )
    )

    chart_a = _make_definition_chart(1, "Accessible Chart A", accessible_a)
    chart_b = _make_definition_chart(2, "Accessible Chart B", accessible_b)
    restricted_chart = _make_definition_chart(3, "Restricted Chart", restricted_ds)
    dashboard = _make_definition_dashboard([chart_a, chart_b, restricted_chart])
    dashboard.position = {
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": ["ROW-1"]},
        "ROW-1": {
            "id": "ROW-1",
            "type": "ROW",
            "children": ["CHART-a", "CHART-r"],
        },
        "CHART-a": {
            "id": "CHART-a",
            "type": "CHART",
            "children": [],
            "meta": {"chartId": 1, "sliceName": "Accessible Chart A"},
        },
        "CHART-r": {
            "id": "CHART-r",
            "type": "CHART",
            "children": [],
            "meta": {"chartId": 3, "sliceName": "Restricted Chart"},
        },
    }
    dashboard.json_metadata = json.dumps(
        {
            "native_filter_configuration": [
                {
                    "id": "NATIVE_FILTER-ok",
                    "targets": [{"datasetId": 10, "column": {"name": "x"}}],
                    "chartsInScope": [1, 2, 3],
                    "scope": {"rootPath": ["ROOT_ID"], "excluded": [3]},
                },
                {
                    "id": "NATIVE_FILTER-restricted",
                    "targets": [{"datasetId": 12, "column": {"name": "y"}}],
                    "chartsInScope": [1, 2, 3],
                },
            ],
            "chart_configuration": {
                "1": {"id": 1, "crossFilters": {"chartsInScope": [2, 3]}},
                "3": {"id": 3, "crossFilters": {"chartsInScope": [1, 2]}},
            },
            "global_chart_configuration": {"chartsInScope": [1, 2, 3]},
        }
    )

    with (
        patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao,
        patch(
            "superset.commands.dashboard.export_example.export_dataset_data"
        ) as mock_export_data,
    ):
        mock_dao.find_by_id.return_value = dashboard
        mock_export_data.return_value = b"parquet data"

        command = ExportExampleCommand(dashboard_id=1, export_data=True)
        files = dict(command.run())

    # The accessible datasets and their charts are exported.
    assert "datasets/accessible_a.yaml" in files
    assert "datasets/accessible_b.yaml" in files
    assert "charts/Accessible_Chart_A.yaml" in files
    assert "charts/Accessible_Chart_B.yaml" in files
    # The dataset the requester cannot access, and the chart backed by it, are
    # omitted entirely from the bundle.
    assert "datasets/restricted_table.yaml" not in files
    assert "charts/Restricted_Chart.yaml" not in files
    # No parquet data file is emitted for the omitted dataset either.
    assert not any("restricted" in name for name in files)
    # The dashboard definition is still exported, without references to the
    # omitted chart or dataset.
    dashboard_yaml = files["dashboard.yaml"]().decode()
    assert "Restricted Chart" not in dashboard_yaml
    exported = yaml.safe_load(dashboard_yaml)
    assert "CHART-r" not in exported["position"]
    assert exported["position"]["ROW-1"]["children"] == ["CHART-a"]
    assert exported["position"]["CHART-a"]["meta"]["uuid"] == str(chart_a.uuid)
    metadata = exported["metadata"]
    native_filters = metadata["native_filter_configuration"]
    assert [f["id"] for f in native_filters] == ["NATIVE_FILTER-ok"]
    assert native_filters[0]["chartsInScope"] == [str(chart_a.uuid), str(chart_b.uuid)]
    assert native_filters[0]["scope"]["excluded"] == []
    assert list(metadata["chart_configuration"]) == [str(chart_a.uuid)]
    assert metadata["chart_configuration"][str(chart_a.uuid)]["crossFilters"][
        "chartsInScope"
    ] == [str(chart_b.uuid)]
    assert metadata["global_chart_configuration"]["chartsInScope"] == [
        str(chart_a.uuid),
        str(chart_b.uuid),
    ]


def test_export_example_command_exports_all_definitions_with_full_access() -> None:
    """
    When the requester can access every member dataset, every dataset and chart
    definition is exported (behavior is unchanged for a fully entitled user).
    """
    ds_one = _make_definition_dataset(10, "table_one")
    ds_two = _make_definition_dataset(11, "table_two")
    # Both datasets grant access (MagicMock.raise_for_access returns normally).
    chart_one = _make_definition_chart(1, "Chart One", ds_one)
    chart_two = _make_definition_chart(2, "Chart Two", ds_two)
    dashboard = _make_definition_dashboard([chart_one, chart_two])

    with (
        patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao,
        patch(
            "superset.commands.dashboard.export_example.export_dataset_data"
        ) as mock_export_data,
    ):
        mock_dao.find_by_id.return_value = dashboard
        mock_export_data.return_value = b"parquet data"

        command = ExportExampleCommand(dashboard_id=1, export_data=True)
        files = dict(command.run())

    assert "datasets/table_one.yaml" in files
    assert "datasets/table_two.yaml" in files
    assert "charts/Chart_One.yaml" in files
    assert "charts/Chart_Two.yaml" in files


def test_remap_position_tolerates_null_children() -> None:
    position = {
        "ROOT_ID": {"type": "ROOT", "children": None},
        "CHART-a": {"type": "CHART", "meta": {"chartId": 1}},
    }

    result = remap_position(position, {1: "uuid-a"}, set())

    assert result["ROOT_ID"]["children"] is None
    assert result["CHART-a"]["meta"]["uuid"] == "uuid-a"


def test_prune_excluded_references_accepts_null_native_filters() -> None:
    """A null filter list is pruned to an empty list instead of failing."""
    json_metadata: dict[str, Any] = {"native_filter_configuration": None}

    prune_excluded_references(json_metadata, {1}, {7})

    assert json_metadata["native_filter_configuration"] == []


def test_export_example_command_deduplicates_chart_filenames() -> None:
    """Charts whose sanitized names collide get unique YAML filenames."""
    dataset = _make_definition_dataset(10, "sales")
    charts = [
        _make_definition_chart(1, "Revenue ($)", dataset),
        _make_definition_chart(2, "Revenue (%)", dataset),
        _make_definition_chart(3, "revenue", dataset),
        _make_definition_chart(4, "Unique Chart", dataset),
    ]
    dashboard = _make_definition_dashboard(charts)

    with patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao:
        mock_dao.find_by_id.return_value = dashboard
        entries = list(ExportExampleCommand(dashboard_id=1, export_data=False).run())

    chart_files = [name for name, _ in entries if name.startswith("charts/")]
    assert len(chart_files) == 4
    assert len({name.lower() for name in chart_files}) == 4
    assert chart_files == [
        "charts/Revenue.yaml",
        f"charts/Revenue-{str(charts[1].uuid)[:8]}.yaml",
        f"charts/revenue-{str(charts[2].uuid)[:8]}.yaml",
        "charts/Unique_Chart.yaml",
    ]


@pytest.mark.parametrize("slice_name", ["???", "", None])
def test_export_example_command_handles_empty_sanitized_chart_name(
    slice_name: str | None,
) -> None:
    """Punctuation-only, empty, or missing slice names fall back to a UUID stem."""
    dataset = _make_definition_dataset(10, "sales")
    chart = _make_definition_chart(1, slice_name, dataset)
    dashboard = _make_definition_dashboard([chart])

    with patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao:
        mock_dao.find_by_id.return_value = dashboard
        entries = list(ExportExampleCommand(dashboard_id=1, export_data=False).run())

    chart_files = [name for name, _ in entries if name.startswith("charts/")]
    assert chart_files == [f"charts/chart-{str(chart.uuid)[:8]}.yaml"]


def test_export_example_command_falls_back_on_short_uuid_collision() -> None:
    """Distinct UUIDs sharing a short prefix still produce unique files."""
    dataset = _make_definition_dataset(10, "sales")
    chart_a = _make_definition_chart(1, "Revenue", dataset)
    chart_b = _make_definition_chart(2, "Revenue", dataset)
    chart_c = _make_definition_chart(3, "Revenue", dataset)
    chart_d = _make_definition_chart(4, "Revenue", dataset)
    chart_a.uuid = "11111111-aaaa-bbbb-cccc-000000000001"
    chart_b.uuid = "11111111-aaaa-bbbb-cccc-000000000002"
    chart_c.uuid = "11111111-aaaa-bbbb-cccc-000000000003"
    chart_d.uuid = "11111111-aaaa-bbbb-cccc-000000000004"
    dashboard = _make_definition_dashboard([chart_a, chart_b, chart_c, chart_d])

    with patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao:
        mock_dao.find_by_id.return_value = dashboard
        entries = list(ExportExampleCommand(dashboard_id=1, export_data=False).run())

    chart_files = [name for name, _ in entries if name.startswith("charts/")]
    assert chart_files == [
        "charts/Revenue.yaml",
        "charts/Revenue-11111111.yaml",
        "charts/Revenue-11111111-aaaa-bbbb-cccc-000000000003.yaml",
        "charts/Revenue-11111111-aaaa-bbbb-cccc-000000000004.yaml",
    ]


def test_export_example_command_deduplicates_dataset_files() -> None:
    datasets = [
        _make_definition_dataset(10, "Sales/Total"),
        _make_definition_dataset(11, "sales:total"),
        _make_definition_dataset(12, "SALES_TOTAL"),
        _make_definition_dataset(13, "???"),
    ]
    for index, dataset in enumerate(datasets, start=1):
        dataset.uuid = f"11111111-aaaa-bbbb-cccc-{index:012d}"
    charts = [
        _make_definition_chart(index, f"Chart {index}", dataset)
        for index, dataset in enumerate(datasets, start=1)
    ]
    dashboard = _make_definition_dashboard(charts)
    with (
        patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao,
        patch(
            "superset.commands.dashboard.export_example.export_dataset_data",
            return_value=b"data",
        ),
    ):
        mock_dao.find_by_id.return_value = dashboard
        files = dict(ExportExampleCommand(dashboard_id=1, export_data=True).run())

    stems = [
        "Sales_Total",
        "sales_total-11111111",
        "SALES_TOTAL-11111111-aaaa-bbbb-cccc-000000000003",
        "dataset-11111111",
    ]
    assert [name for name in files if name.startswith("datasets/")] == [
        f"datasets/{stem}.yaml" for stem in stems
    ]
    for stem, dataset in zip(stems, datasets, strict=True):
        config = yaml.safe_load(files[f"datasets/{stem}.yaml"]())
        assert config["uuid"] == str(dataset.uuid)
        assert config["data_file"] == f"{stem}.parquet"
        assert files[f"data/{stem}.parquet"]() == b"data"


def test_export_example_command_handles_natural_uuid_suffix_collision() -> None:
    dataset = _make_definition_dataset(10, "sales")
    chart = _make_definition_chart(4, "Revenue", dataset)
    chart.uuid = "11111111-aaaa-bbbb-cccc-000000000004"
    charts = [
        _make_definition_chart(1, "Revenue", dataset),
        _make_definition_chart(2, "Revenue-11111111", dataset),
        _make_definition_chart(3, f"Revenue-{chart.uuid}", dataset),
        chart,
    ]
    dashboard = _make_definition_dashboard(charts)
    with patch("superset.commands.dashboard.export_example.DashboardDAO") as mock_dao:
        mock_dao.find_by_id.return_value = dashboard
        files = dict(ExportExampleCommand(dashboard_id=1, export_data=False).run())

    assert f"charts/Revenue-{chart.uuid}-2.yaml" in files
    assert len([name for name in files if name.startswith("charts/")]) == 4
