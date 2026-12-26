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
import re
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pyarrow as pa
import pytest
from pytest_mock import MockerFixture
from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    Filter,
    Operator,
    PredicateType,
)

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_object import QueryObject
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.models.core import Database
from superset.models.slice import Slice
from superset.semantic_layers.mapper import _get_time_filter, ValidatedQueryObject
from superset.superset_typing import AdhocColumn
from superset.utils import json as superset_json
from superset.utils.cache import generate_cache_key
from superset.utils.core import QueryObjectFilterClause


def test_ordinary_context_rewrites_reach_async_cache_values() -> None:
    """Granularity, time-range, and WHERE rendering preserve cached context behavior."""
    dataset = SqlaTable(
        id=1,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name="ds", type="DATETIME", is_dttm=True),
            TableColumn(column_name="created_at", type="DATETIME", is_dttm=True),
        ],
    )
    query: dict[str, Any] = {
        "columns": ["ds"],
        "granularity": "ds",
        "time_range": "2024-01-01 : 2025-01-01",
        "filters": [
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2020-01-01 : 2021-01-01"},
            {
                "col": "created_at",
                "op": "TEMPORAL_RANGE",
                "val": "2020-01-01 : 2021-01-01",
            },
        ],
        "extras": {"where": "country = '{{ 'France' }}'", "time_grain_sqla": "P1D"},
    }
    expected = deepcopy(query)
    expected["extras"]["where"] = "country = 'France'"
    with (
        patch(
            "superset.daos.datasource.DatasourceDAO.get_datasource",
            return_value=dataset,
        ),
        patch(
            "superset.jinja_context.feature_flag_manager.is_feature_enabled",
            return_value=True,
        ),
        patch("superset.common.query_context_processor.security_manager"),
    ):
        context = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[query],
            form_data={"x_axis": "ds"},
        )
        assert context.queries[0].filter == [query["filters"][1]]
        assert context.queries[0].filter[0] is query["filters"][1]
        assert query["filters"][1]["val"] == "2020-01-01 : 2021-01-01"
        assert context.queries[0].extras is query["extras"]
        unrendered_key = context._processor.cache_key()
        context.raise_for_access()
        expected_cache_values = {
            "datasource": {"id": 1, "type": "table"},
            "queries": [expected],
            "result_type": ChartDataResultType.FULL,
            "result_format": ChartDataResultFormat.JSON,
        }
        assert context.cache_values == expected_cache_values
        assert context._processor.cache_key() == generate_cache_key(
            expected_cache_values, "qc-"
        )
        assert context._processor.cache_key() != unrendered_key
        restored = QueryContextFactory().create(**deepcopy(context.cache_values))
        assert restored.queries[0].extras["where"] == "country = 'France'"
        assert restored._processor.cache_key() == context._processor.cache_key()


class TestQueryContextFactory:
    def setup_method(self):
        self.factory = QueryContextFactory()

    def test_extract_tooltip_columns_string_items(self):
        """Test _extract_tooltip_columns with string items in tooltip_contents"""
        form_data = {"tooltip_contents": ["column1", "column2", "column3"]}

        result = self.factory._extract_tooltip_columns(form_data)

        assert result == ["column1", "column2", "column3"]

    def test_extract_tooltip_columns_dict_items(self):
        """Test _extract_tooltip_columns with dict items in tooltip_contents"""
        form_data = {
            "tooltip_contents": [
                {"item_type": "column", "column_name": "LAT"},
                {"item_type": "column", "column_name": "LON"},
                {"item_type": "metric", "metric_name": "count"},
                {"item_type": "column", "column_name": "CITY"},
            ]
        }

        result = self.factory._extract_tooltip_columns(form_data)

        assert result == ["LAT", "LON", "CITY"]

    def test_extract_tooltip_columns_mixed_items(self):
        """Test _extract_tooltip_columns with mixed string and dict items"""
        form_data = {
            "tooltip_contents": [
                "string_column",
                {"item_type": "column", "column_name": "dict_column"},
                {"item_type": "invalid", "column_name": "invalid_column"},
                {"item_type": "column"},
            ]
        }

        result = self.factory._extract_tooltip_columns(form_data)

        assert result == ["string_column", "dict_column"]

    def test_extract_tooltip_columns_empty(self):
        """Test _extract_tooltip_columns with empty or missing tooltip_contents"""
        form_data = {"tooltip_contents": []}

        result = self.factory._extract_tooltip_columns(form_data)

        assert result == []

        form_data = {}

        result = self.factory._extract_tooltip_columns(form_data)

        assert result == []

    def test_get_existing_column_names_dict_columns(self):
        """Test _get_existing_column_names with dict columns"""
        columns = [
            {"column_name": "col1"},
            {"column_name": "col2"},
            {"column_name": "col3"},
        ]

        result = self.factory._get_existing_column_names(columns)

        assert result == {"col1", "col2", "col3"}

    def test_get_existing_column_names_string_columns(self):
        """Test _get_existing_column_names with string columns"""
        columns = ["col1", "col2", "col3"]

        result = self.factory._get_existing_column_names(columns)

        assert result == {"col1", "col2", "col3"}

    def test_get_existing_column_names_mixed_columns(self):
        """Test _get_existing_column_names with mixed column types"""
        columns = [
            {"column_name": "dict_col1"},
            "string_col1",
            {"column_name": "dict_col2"},
            "string_col2",
        ]

        result = self.factory._get_existing_column_names(columns)

        assert result == {"dict_col1", "string_col1", "dict_col2", "string_col2"}

    def test_get_existing_column_names_empty(self):
        """Test _get_existing_column_names with empty columns"""
        columns = []

        result = self.factory._get_existing_column_names(columns)

        assert result == set()

    def test_get_existing_column_names_invalid_dict(self):
        """Test _get_existing_column_names with invalid dict columns"""
        columns = [
            {"column_name": "valid_col"},
            {"invalid_key": "invalid_col"},
            {"column_name": None},
            {"column_name": 123},
        ]

        result = self.factory._get_existing_column_names(columns)

        assert result == {"valid_col"}

    def test_append_missing_tooltip_columns(self):
        """Test _append_missing_tooltip_columns"""
        query_object = Mock(spec=QueryObject)
        query_object.columns = []

        tooltip_columns = ["tooltip_col1", "tooltip_col2", "existing_col"]
        existing_columns = {"existing_col"}

        with patch.object(self.factory, "_find_column_definition") as mock_find:
            mock_find.side_effect = lambda qo, col: (
                f"def_{col}" if col != "tooltip_col2" else None
            )

            self.factory._append_missing_tooltip_columns(
                query_object, tooltip_columns, existing_columns
            )

            assert len(query_object.columns) == 2
            assert "def_tooltip_col1" in query_object.columns
            assert "tooltip_col2" in query_object.columns
            assert "existing_col" not in query_object.columns

    def test_find_column_definition_found(self):
        """Test _find_column_definition when column is found"""
        query_object = Mock(spec=QueryObject)
        query_object.datasource = Mock()
        query_object.datasource.columns = [
            Mock(column_name="found_col"),
            Mock(column_name="other_col"),
        ]

        result = self.factory._find_column_definition(query_object, "found_col")

        assert result.column_name == "found_col"

    def test_find_column_definition_not_found(self):
        """Test _find_column_definition when column is not found"""
        query_object = Mock(spec=QueryObject)
        query_object.datasource = Mock()
        query_object.datasource.columns = [
            Mock(column_name="other_col1"),
            Mock(column_name="other_col2"),
        ]

        result = self.factory._find_column_definition(query_object, "missing_col")

        assert result is None

    def test_find_column_definition_no_datasource(self):
        """Test _find_column_definition when datasource is None"""
        query_object = Mock(spec=QueryObject)
        query_object.datasource = None

        result = self.factory._find_column_definition(query_object, "any_col")

        assert result is None

    def test_find_column_definition_no_columns_attr(self):
        """Test _find_column_definition when datasource has no columns attribute"""
        query_object = Mock(spec=QueryObject)
        query_object.datasource = Mock()
        del query_object.datasource.columns

        result = self.factory._find_column_definition(query_object, "any_col")

        assert result is None

    def test_add_tooltip_columns_no_form_data(self):
        """Test _add_tooltip_columns with no form_data"""
        query_object = Mock(spec=QueryObject)
        query_object.columns = Mock()
        query_object.columns.append = Mock()

        self.factory._add_tooltip_columns(query_object, None)

        query_object.columns.append.assert_not_called()

    def test_add_tooltip_columns_no_tooltip_columns(self):
        """Test _add_tooltip_columns with no tooltip columns"""
        query_object = Mock(spec=QueryObject)
        query_object.columns = Mock()
        query_object.columns.append = Mock()
        form_data = {"tooltip_contents": []}

        self.factory._add_tooltip_columns(query_object, form_data)

        query_object.columns.append.assert_not_called()

    def test_add_tooltip_columns_with_tooltip_columns(self):
        """Test _add_tooltip_columns with tooltip columns"""
        query_object = Mock(spec=QueryObject)
        query_object.columns = []
        form_data = {"tooltip_contents": ["tooltip_col1", "tooltip_col2"]}

        with (
            patch.object(self.factory, "_extract_tooltip_columns") as mock_extract,
            patch.object(
                self.factory, "_get_existing_column_names"
            ) as mock_get_existing,
            patch.object(
                self.factory, "_append_missing_tooltip_columns"
            ) as mock_append,
        ):
            mock_extract.return_value = ["tooltip_col1", "tooltip_col2"]
            mock_get_existing.return_value = set()

            self.factory._add_tooltip_columns(query_object, form_data)

            mock_extract.assert_called_once_with(form_data)
            mock_get_existing.assert_called_once_with(query_object.columns)
            mock_append.assert_called_once_with(
                query_object, ["tooltip_col1", "tooltip_col2"], set()
            )

    @patch("superset.common.query_context_factory.DatasourceDAO")
    def test_convert_to_model(self, mock_dao):
        """Test _convert_to_model"""
        datasource = {"type": "table", "id": 123}
        mock_dao.get_datasource.return_value = Mock()

        result = self.factory._convert_to_model(datasource)

        mock_dao.get_datasource.assert_called_once()
        assert result is not None

    @patch("superset.daos.datasource.DatasourceDAO.get_datasource")
    def test_create_loads_datasource_once_for_multiple_queries(
        self,
        mock_get_datasource,
    ):
        """Test query objects reuse the datasource resolved by the context."""
        datasource = Mock()
        datasource.columns = []
        mock_get_datasource.return_value = datasource

        query_context = self.factory.create(
            datasource={"type": "table", "id": 123},
            queries=[{"columns": []}, {"columns": []}],
        )

        mock_get_datasource.assert_called_once()
        assert query_context.datasource is datasource
        assert all(
            query_object.datasource is datasource
            for query_object in query_context.queries
        )

    @patch("superset.common.query_context_factory.ChartDAO")
    def test_get_slice_found(self, mock_dao):
        """Test _get_slice when slice is found"""
        slice_id = 123
        mock_slice = Mock(spec=Slice)
        mock_dao.find_by_id.return_value = mock_slice

        result = self.factory._get_slice(slice_id)

        mock_dao.find_by_id.assert_called_once_with(slice_id)
        assert result == mock_slice

    @patch("superset.common.query_context_factory.ChartDAO")
    def test_get_slice_not_found(self, mock_dao):
        """Test _get_slice when slice is not found"""
        slice_id = 123
        mock_dao.find_by_id.return_value = None

        result = self.factory._get_slice(slice_id)

        mock_dao.find_by_id.assert_called_once_with(slice_id)
        assert result is None

    def test_apply_granularity_with_x_axis(self):
        """Test _apply_granularity with x_axis in form_data"""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.columns = ["ds", "other_col"]
        query_object.post_processing = []
        query_object.filter = []

        form_data = {"x_axis": "ds"}
        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.columns == ["P1D", "other_col"]

    def test_apply_granularity_with_x_axis_dict(self):
        """Test _apply_granularity with x_axis as dict in form_data"""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.columns = [{"sqlExpression": "ds", "label": "ds"}, "other_col"]
        query_object.post_processing = []
        query_object.filter = []

        form_data = {"x_axis": {"sqlExpression": "ds"}}
        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, form_data, datasource)

        # Only the underlying expression is swapped to the overridden Time
        # Column; the column keeps its original label so the offset join, the
        # post-processing pivot and the frontend continue to reference it by the
        # label the saved chart advertises (see test_time_column_offset_repro.py).
        assert query_object.columns[0]["sqlExpression"] == "P1D"
        assert query_object.columns[0]["label"] == "ds"

    def test_apply_granularity_with_pivot_post_processing(self):
        """Test _apply_granularity with pivot post_processing"""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.columns = ["ds", "other_col"]
        query_object.post_processing = [
            {"operation": "pivot", "options": {"index": ["ds"]}}
        ]
        query_object.filter = []

        form_data = {"x_axis": "ds"}
        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.post_processing[0]["options"]["index"] == ["P1D"]

    def test_apply_granularity_with_temporal_filter(self):
        """Test _apply_granularity with temporal filter"""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.columns = ["other_col"]
        query_object.post_processing = []
        query_object.filter = [
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2023-01-01 : 2023-01-31"}
        ]

        form_data = {}
        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert len(query_object.filter) == 0

    @pytest.mark.parametrize("x_axis", [None, "ds"])
    @pytest.mark.parametrize("temporal_binding", [False, True])
    @pytest.mark.parametrize("granularity", ["ds", "other_date"])
    def test_apply_granularity_keeps_simple_filters(
        self,
        x_axis: str | None,
        temporal_binding: bool,
        granularity: str,
    ) -> None:
        """Keep comparisons unless replacing a different temporal column."""
        query_object = QueryObject(
            granularity=granularity,
            columns=["ds"],
            filters=[
                {"col": "ds", "op": ">=", "val": "2026-01-01"},
                {"col": "ds", "op": "<", "val": "2027-01-01"},
                {"col": "category", "op": "==", "val": "active"},
                {"col": "other_date", "op": ">=", "val": "2025-01-01"},
            ],
        )
        expected_filters = list(query_object.filter)
        if temporal_binding:
            query_object.filter.append(
                {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"}
            )
        datasource = SimpleNamespace(
            columns=[
                SimpleNamespace(column_name="ds", is_dttm=True),
                SimpleNamespace(column_name="other_date", is_dttm=True),
            ]
        )

        self.factory._apply_granularity(query_object, {"x_axis": x_axis}, datasource)

        if (temporal_binding or x_axis == "ds") and granularity != "ds":
            # A different Time Column replaces stale predicates on the old axis.
            expected_filters = [f for f in expected_filters if f["col"] != "ds"]
        assert query_object.filter == expected_filters

    def test_apply_granularity_with_granularity_in_temporal_filters(self):
        """Test _apply_granularity when granularity is already in temporal filters"""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.columns = ["other_col"]
        query_object.post_processing = []
        query_object.filter = [
            {"col": "P1D", "op": "TEMPORAL_RANGE", "val": "2023-01-01 : 2023-01-31"},
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2023-01-01 : 2023-01-31"},
        ]

        form_data = {}
        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert len(query_object.filter) == 1
        assert query_object.filter[0]["col"] == "ds"

    def test_apply_granularity_keeps_grained_bucket_filters(self):
        """A grained filter selects time buckets, not a range: the Time Column
        override keeps it while it drops the x-axis time filters."""
        bucket = {"col": "ds", "op": "==", "val": 1704067200000, "grain": "P1M"}
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "ship_date"
        query_object.columns = [
            {
                "sqlExpression": "ds",
                "label": "ds",
                "columnType": "BASE_AXIS",
                "timeGrain": "P1M",
            }
        ]
        query_object.post_processing = []
        query_object.filter = [
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"},
            dict(bucket),
        ]
        datasource = Mock()
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "ship_date", "is_dttm": True},
        ]

        self.factory._apply_granularity(query_object, {"x_axis": "ds"}, datasource)

        # get_sqla_query compares it to the overridden axis column by label.
        assert query_object.filter == [bucket]
        assert query_object.columns[0]["sqlExpression"] == "ship_date"

    def test_apply_granularity_keeps_a_grained_filter_on_the_time_column(self):
        """Without an x-axis the Time Column's range filter is replaced, but a
        bucket on it (e.g. a Sunburst level) is not."""
        bucket = {"col": "ds", "op": "==", "val": 1704067200000, "grain": "P1M"}
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "ds"
        query_object.columns = ["other_col"]
        query_object.post_processing = []
        query_object.filter = [
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"},
            dict(bucket),
        ]
        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, {}, datasource)

        assert query_object.filter == [bucket]

    def test_apply_granularity_no_granularity(self):
        """Test _apply_granularity when no granularity is set"""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = None
        query_object.to_dttm = None
        query_object.columns = ["ds", "other_col"]
        query_object.post_processing = []
        query_object.filter = []

        form_data = {"x_axis": "ds"}
        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.columns == ["ds", "other_col"]

    def test_apply_granularity_uses_main_datetime_for_bounded_expression_axis(
        self,
    ) -> None:
        """A bounded expression-axis query retains its physical time subject."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2024, 1, 1, tzinfo=timezone.utc)
        query_object.to_dttm = datetime(2024, 1, 31, tzinfo=timezone.utc)
        query_object.time_range = None
        query_object.columns = [
            {
                "expressionType": "SQL",
                "sqlExpression": "value / 10",
                "label": "value_bucket",
            }
        ]
        query_object.post_processing = []
        query_object.filter = []

        form_data = {"x_axis": query_object.columns[0]}
        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.granularity == "ds"
        assert query_object.columns[0]["sqlExpression"] == "value / 10"

    def test_apply_granularity_preserves_physical_temporal_axis(self) -> None:
        """A bounded physical temporal axis is not replaced by the main column."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2024, 1, 1, tzinfo=timezone.utc)
        query_object.to_dttm = datetime(2024, 1, 31, tzinfo=timezone.utc)
        query_object.columns = ["event_end"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "event_end", "is_dttm": True},
        ]

        self.factory._apply_granularity(
            query_object,
            {"x_axis": "event_end"},
            datasource,
        )

        assert query_object.granularity is None
        assert query_object.columns == ["event_end"]

    def test_inferred_granularity_preserves_independent_temporal_filter(self) -> None:
        """Inferring the filter subject does not remove another temporal filter."""
        expression = {
            "expressionType": "SQL",
            "sqlExpression": "value / 10",
            "label": "value_bucket",
        }
        temporal_filter = {
            "col": "event_end",
            "op": "TEMPORAL_RANGE",
            "val": "2024-01-10 : 2024-01-20",
        }
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2024, 1, 1, tzinfo=timezone.utc)
        query_object.to_dttm = datetime(2024, 1, 31, tzinfo=timezone.utc)
        query_object.time_range = "2024-01-01 : 2024-01-31"
        query_object.columns = [expression]
        query_object.post_processing = []
        query_object.filter = [temporal_filter]

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "event_end", "is_dttm": True},
        ]

        self.factory._apply_granularity(
            query_object,
            {"x_axis": expression},
            datasource,
        )

        assert query_object.granularity == "ds"
        assert query_object.filter == [temporal_filter]

    def test_granularity_not_inferred_from_another_temporal_filter(self) -> None:
        """A lone temporal filter remains the only time-filter subject."""
        expression = {
            "expressionType": "SQL",
            "sqlExpression": "value / 10",
            "label": "value_bucket",
        }
        temporal_filter = {
            "col": "event_end",
            "op": "TEMPORAL_RANGE",
            "val": "2024-01-10 : 2024-01-20",
        }
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2024, 1, 10, tzinfo=timezone.utc)
        query_object.to_dttm = datetime(2024, 1, 20, tzinfo=timezone.utc)
        query_object.time_range = None
        query_object.columns = [expression]
        query_object.post_processing = []
        query_object.filter = [temporal_filter]

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "event_end", "is_dttm": True},
        ]

        self.factory._apply_granularity(
            query_object,
            {"x_axis": expression},
            datasource,
        )

        assert query_object.granularity is None
        assert query_object.filter == [temporal_filter]

    @staticmethod
    def _expression_axis_query(
        filters: list[dict[str, Any]],
        time_range: str | None,
        x_axis: Any = None,
    ) -> tuple[Mock, Any, Any]:
        """Build a bounded query on a custom SQL x-axis over a dataset with ``ds``."""
        expression = {
            "columnType": "BASE_AXIS",
            "expressionType": "SQL",
            "sqlExpression": "DATE_TRUNC('day', ds)",
            "label": "DATE_TRUNC('day', ds)",
        }
        axis = expression if x_axis is None else x_axis
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2024, 1, 10, tzinfo=timezone.utc)
        query_object.to_dttm = datetime(2024, 1, 20, tzinfo=timezone.utc)
        query_object.time_range = time_range
        query_object.columns = [axis]
        query_object.post_processing = []
        query_object.filter = filters

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "event_end", "is_dttm": True},
        ]
        return query_object, axis, datasource

    @pytest.mark.parametrize(
        "val", ["2024-01-10 : 2024-01-20", "2024-01-10 : tomorrow"]
    )
    def test_inferred_granularity_carries_dropped_range_as_time_range(
        self, val: str
    ) -> None:
        """The dropped main-column range stays resolvable, verbatim, as time_range."""
        query_object, axis, datasource = self._expression_axis_query(
            [{"col": "ds", "op": "TEMPORAL_RANGE", "val": val}], None
        )

        self.factory._apply_granularity(query_object, {"x_axis": axis}, datasource)

        assert query_object.granularity == "ds"
        assert query_object.filter == []
        assert query_object.time_range == val

    def test_inferred_granularity_keeps_explicit_time_range(self) -> None:
        """An explicit time_range wins over the value of the dropped filter."""
        other = {
            "col": "event_end",
            "op": "TEMPORAL_RANGE",
            "val": "2024-02-01 : 2024-02-02",
        }
        query_object, axis, datasource = self._expression_axis_query(
            [
                {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2024-01-10 : 2024-01-20"},
                other,
            ],
            "2024-01-01 : 2024-01-31",
        )

        self.factory._apply_granularity(query_object, {"x_axis": axis}, datasource)

        assert query_object.granularity == "ds"
        assert query_object.filter == [other]
        assert query_object.time_range == "2024-01-01 : 2024-01-31"

    def test_granularity_not_inferred_without_time_range_next_to_other_filter(
        self,
    ) -> None:
        """Without a time_range, another temporal filter blocks inference.

        This pins that the carry-over never runs while an independent temporal
        filter exists, so ``_apply_filters`` has nothing to overwrite.
        """
        filters = [
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2024-01-10 : 2024-01-20"},
            {
                "col": "event_end",
                "op": "TEMPORAL_RANGE",
                "val": "2024-02-01 : 2024-02-02",
            },
        ]
        query_object, axis, datasource = self._expression_axis_query(
            list(filters), None
        )

        self.factory._apply_granularity(query_object, {"x_axis": axis}, datasource)

        assert query_object.granularity is None
        assert query_object.filter == filters
        assert query_object.time_range is None

    def test_physical_axis_keeps_temporal_filter_and_time_range(self) -> None:
        """A physical temporal axis keeps its filter and does not gain a time_range."""
        temporal_filter = {
            "col": "ds",
            "op": "TEMPORAL_RANGE",
            "val": "2024-01-10 : 2024-01-20",
        }
        query_object, axis, datasource = self._expression_axis_query(
            [temporal_filter], None, x_axis="ds"
        )

        self.factory._apply_granularity(query_object, {"x_axis": axis}, datasource)

        assert query_object.granularity is None
        assert query_object.filter == [temporal_filter]
        assert query_object.time_range is None

    def test_apply_granularity_falls_back_to_legacy_granularity_sqla(self) -> None:
        """A timeseries query with no granularity adopts the legacy time column."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.is_timeseries = True
        query_object.columns = ["ds"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "other_dttm"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "other_dttm", "is_dttm": True},
        ]

        self.factory._apply_granularity(
            query_object,
            {"granularity_sqla": "ds"},
            datasource,
        )

        assert query_object.granularity == "ds"

    @pytest.mark.parametrize(
        ("granularity", "expected"),
        [
            ("event_time", "event_time"),
            (None, "ds"),
            ("", "ds"),
            ("dropped_col", "ds"),
            ("dimension", "ds"),
        ],
    )
    def test_apply_granularity_prefers_current_form_data_key(
        self, granularity: str | None, expected: str
    ) -> None:
        """Prefer the current key while retaining valid legacy fallbacks."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.is_timeseries = True
        query_object.columns = ["ds"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "other_dttm"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "event_time", "is_dttm": True},
            {"column_name": "other_dttm", "is_dttm": True},
            {"column_name": "dimension", "is_dttm": False},
        ]

        self.factory._apply_granularity(
            query_object,
            {"granularity": granularity, "granularity_sqla": "ds"},
            datasource,
        )

        assert query_object.granularity == expected

    def test_legacy_granularity_preserves_independent_temporal_filter(self) -> None:
        """Legacy fallback preserves a filter on a different datetime column."""
        temporal_filter = {
            "col": "event_end",
            "op": "TEMPORAL_RANGE",
            "val": "2024-01-10 : 2024-01-20",
        }
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.is_timeseries = True
        query_object.columns = ["ds"]
        query_object.post_processing = []
        query_object.filter = [temporal_filter]

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "event_end", "is_dttm": True},
        ]

        self.factory._apply_granularity(
            query_object,
            {"granularity_sqla": "ds"},
            datasource,
        )

        assert query_object.granularity == "ds"
        assert query_object.filter == [temporal_filter]

    def test_apply_granularity_falls_back_to_main_dttm_col(self) -> None:
        """Without a legacy time column the dataset's main one is used."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.is_timeseries = True
        query_object.columns = ["ds"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, {}, datasource)

        assert query_object.granularity == "ds"

    def test_apply_granularity_ignores_stale_legacy_granularity_sqla(self) -> None:
        """A legacy time column the dataset no longer exposes is not adopted."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.is_timeseries = True
        query_object.columns = ["ds"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(
            query_object,
            {"granularity_sqla": "dropped_col"},
            datasource,
        )

        assert query_object.granularity == "ds"

    @pytest.mark.parametrize(
        ("granularity_sqla", "expected"),
        [
            ({"label": "ds", "sqlExpression": "ds", "expressionType": "SQL"}, "ds"),
            (
                {
                    "label": "day",
                    "sqlExpression": "DATE_TRUNC('day', ds)",
                    "expressionType": "SQL",
                },
                "other_dttm",
            ),
        ],
    )
    def test_apply_granularity_matches_adhoc_legacy_granularity_sqla(
        self, granularity_sqla: dict[str, str], expected: str
    ) -> None:
        """An adhoc legacy time column is matched by its SQL expression."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.is_timeseries = True
        query_object.columns = ["ds"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "other_dttm"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "other_dttm", "is_dttm": True},
        ]

        self.factory._apply_granularity(
            query_object,
            {"granularity_sqla": granularity_sqla},
            datasource,
        )

        assert query_object.granularity == expected

    def test_apply_granularity_keeps_explicit_granularity(self) -> None:
        """An overridden Time Column wins over the legacy form data key."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.is_timeseries = True
        query_object.columns = ["ds"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(
            query_object,
            {"granularity_sqla": "ds"},
            datasource,
        )

        assert query_object.granularity == "P1D"

    def test_apply_granularity_fallback_skipped_for_non_timeseries(self) -> None:
        """A non timeseries query needs no granularity, so none is inferred."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.is_timeseries = False
        query_object.columns = ["ds"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(
            query_object,
            {"granularity_sqla": "ds"},
            datasource,
        )

        assert query_object.granularity is None

    def test_apply_granularity_fallback_skipped_for_x_axis_query(self) -> None:
        """An x-axis query keeps its own time subject and its columns."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.is_timeseries = True
        query_object.from_dttm = None
        query_object.to_dttm = None
        query_object.columns = ["event_end"]
        query_object.post_processing = []
        query_object.filter = []

        datasource = Mock()
        datasource.main_dttm_col = "ds"
        datasource.columns = [
            {"column_name": "ds", "is_dttm": True},
            {"column_name": "event_end", "is_dttm": True},
        ]

        self.factory._apply_granularity(
            query_object,
            {"x_axis": "event_end", "granularity_sqla": "ds"},
            datasource,
        )

        assert query_object.granularity is None
        assert query_object.columns == ["event_end"]

    def test_apply_granularity_expression_xaxis_sets_main_dttm_col(self):
        """SQL expression x-axis with time range falls back to main_dttm_col."""
        from datetime import datetime

        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2023, 1, 1)
        query_object.to_dttm = None
        query_object.time_range = None
        query_object.columns = [
            {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
                "columnType": "BASE_AXIS",
            }
        ]
        query_object.filter = []

        form_data = {
            "x_axis": {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
            }
        }
        datasource = Mock()
        datasource.columns = [{"column_name": "ts", "is_dttm": True}]
        datasource.main_dttm_col = "ts"

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.granularity == "ts"

    def test_apply_granularity_expression_xaxis_no_time_range_no_fallback(self):
        """SQL expression x-axis without time range does not set granularity."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = None
        query_object.to_dttm = None
        query_object.columns = [
            {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
                "columnType": "BASE_AXIS",
            }
        ]
        query_object.filter = []

        form_data = {
            "x_axis": {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
            }
        }
        datasource = Mock()
        datasource.columns = [{"column_name": "ts", "is_dttm": True}]
        datasource.main_dttm_col = "ts"

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.granularity is None

    def test_apply_granularity_expression_xaxis_no_main_dttm_col(self):
        """SQL expression x-axis with time range but no main_dttm_col stays None."""
        from datetime import datetime

        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2023, 1, 1)
        query_object.to_dttm = None
        query_object.time_range = None
        query_object.columns = [
            {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
                "columnType": "BASE_AXIS",
            }
        ]
        query_object.filter = []

        form_data = {
            "x_axis": {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
            }
        }
        datasource = Mock()
        datasource.columns = []
        datasource.main_dttm_col = None

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.granularity is None

    def test_apply_granularity_expression_xaxis_main_dttm_not_temporal(self):
        """SQL expression x-axis fallback skipped if main_dttm_col is not temporal."""
        from datetime import datetime

        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2023, 1, 1)
        query_object.to_dttm = None
        query_object.time_range = None
        query_object.columns = [
            {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
                "columnType": "BASE_AXIS",
            }
        ]
        query_object.filter = []

        form_data = {
            "x_axis": {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
            }
        }
        datasource = Mock()
        # main_dttm_col points to a column not flagged as temporal
        datasource.columns = [{"column_name": "ts", "is_dttm": False}]
        datasource.main_dttm_col = "ts"

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.granularity is None

    def test_apply_granularity_expression_xaxis_deduplicates_temporal_filter(self):
        """Fallback removes existing TEMPORAL_RANGE filter for main_dttm_col."""
        from datetime import datetime

        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2023, 1, 1)
        query_object.to_dttm = None
        query_object.time_range = None
        query_object.columns = [
            {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
                "columnType": "BASE_AXIS",
            }
        ]
        # Pre-existing TEMPORAL_RANGE filter for the main dttm column (e.g.
        # left over from when 'ts' was the physical x-axis).
        query_object.filter = [
            {"col": "ts", "op": "TEMPORAL_RANGE", "val": "Last 7 days"},
            {"col": "other", "op": "==", "val": "foo"},
        ]

        form_data = {
            "x_axis": {
                "sqlExpression": "duration * 0.05",
                "expressionType": "SQL",
                "label": "duration * 0.05",
            }
        }
        datasource = Mock()
        datasource.columns = [{"column_name": "ts", "is_dttm": True}]
        datasource.main_dttm_col = "ts"

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.granularity == "ts"
        # TEMPORAL_RANGE filter for 'ts' removed to prevent duplicate WHERE clause
        assert not any(
            f.get("col") == "ts" and f.get("op") == "TEMPORAL_RANGE"
            for f in query_object.filter
        )
        # Unrelated filter preserved
        assert any(f.get("col") == "other" for f in query_object.filter)

    def test_apply_granularity_physical_string_xaxis_no_fallback(self):
        """Physical column string x-axis without granularity: no fallback."""
        from datetime import datetime

        query_object = Mock(spec=QueryObject)
        query_object.granularity = None
        query_object.from_dttm = datetime(2023, 1, 1)
        query_object.to_dttm = None
        query_object.columns = ["non_temporal_col"]
        query_object.filter = []

        form_data = {"x_axis": "non_temporal_col"}
        datasource = Mock()
        datasource.columns = [{"column_name": "ts", "is_dttm": True}]
        datasource.main_dttm_col = "ts"

        self.factory._apply_granularity(query_object, form_data, datasource)

        # String x-axis is not an adhoc column so no fallback should trigger
        assert query_object.granularity is None

    def test_apply_granularity_x_axis_not_temporal(self):
        """Test _apply_granularity when x_axis is not a temporal column"""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.columns = ["ds", "other_col"]
        query_object.post_processing = []
        query_object.filter = []

        form_data = {"x_axis": "other_col"}
        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, form_data, datasource)

        assert query_object.columns == ["ds", "other_col"]

    def test_apply_granularity_no_filter_to_remove(self):
        """No x-axis and no temporal filters leaves the filters untouched."""
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.columns = ["other_col"]
        query_object.post_processing = []
        query_object.filter = [{"col": "other_col", "op": "==", "val": "value"}]

        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, {}, datasource)

        assert query_object.filter == [{"col": "other_col", "op": "==", "val": "value"}]

    def test_apply_granularity_with_adhoc_temporal_filter(self):
        """An adhoc temporal filter is matched on its SQL expression."""
        adhoc_column = {"label": "ds_expr", "sqlExpression": "DATE(ds)"}
        query_object = Mock(spec=QueryObject)
        query_object.granularity = "P1D"
        query_object.columns = ["other_col"]
        query_object.post_processing = []
        query_object.filter = [
            {"col": adhoc_column, "op": "TEMPORAL_RANGE", "val": "a : b"},
            {"col": "DATE(ds)", "op": "TEMPORAL_RANGE", "val": "a : b"},
        ]

        datasource = Mock()
        datasource.columns = [{"column_name": "ds", "is_dttm": True}]

        self.factory._apply_granularity(query_object, {}, datasource)

        assert query_object.filter == [
            {"col": adhoc_column, "op": "TEMPORAL_RANGE", "val": "a : b"}
        ]

    def test_apply_filters_with_time_range(self):
        """Test _apply_filters with time_range"""
        query_object = Mock(spec=QueryObject)
        query_object.time_range = "2023-01-01 : 2023-01-31"
        query_object.filter = [
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "old_value"},
            {"col": "other_col", "op": "==", "val": "value"},
        ]

        self.factory._apply_filters(query_object)

        assert query_object.filter[0]["val"] == "2023-01-01 : 2023-01-31"

        assert query_object.filter[1]["val"] == "value"

    def test_apply_filters_no_time_range(self):
        """Test _apply_filters without time_range"""
        query_object = Mock(spec=QueryObject)
        query_object.time_range = None
        query_object.filter = [
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "old_value"}
        ]

        self.factory._apply_filters(query_object)

        assert query_object.filter[0]["val"] == "old_value"

    def test_apply_filters_no_temporal_filters(self):
        """Test _apply_filters with no temporal filters"""
        query_object = Mock(spec=QueryObject)
        query_object.time_range = "2023-01-01 : 2023-01-31"
        query_object.filter = [{"col": "other_col", "op": "==", "val": "value"}]

        self.factory._apply_filters(query_object)

        assert query_object.filter[0]["val"] == "value"

    def test_add_currency_column_no_form_data(self):
        """Test _add_currency_column when form_data is None."""
        query_object = Mock(spec=QueryObject)
        query_object.columns = ["col1"]
        datasource = Mock()

        self.factory._add_currency_column(query_object, None, datasource)

        assert query_object.columns == ["col1"]

    def test_add_currency_column_no_columns(self):
        """Test _add_currency_column when query_object has no columns."""
        query_object = Mock(spec=QueryObject)
        query_object.columns = []
        form_data = {
            "viz_type": "pivot_table_v2",
            "currency_format": {"symbol": "AUTO"},
        }
        datasource = Mock()
        datasource.currency_code_column = "currency_code"

        self.factory._add_currency_column(query_object, form_data, datasource)

        assert query_object.columns == []

    def test_add_currency_column_unsupported_viz_type(self):
        """Test _add_currency_column with unsupported viz type."""
        query_object = Mock(spec=QueryObject)
        query_object.columns = ["col1"]
        form_data = {"viz_type": "pie", "currency_format": {"symbol": "AUTO"}}
        datasource = Mock()
        datasource.currency_code_column = "currency_code"

        self.factory._add_currency_column(query_object, form_data, datasource)

        assert query_object.columns == ["col1"]

    def test_add_currency_column_symbol_not_auto(self):
        """Test _add_currency_column when symbol is not AUTO."""
        query_object = Mock(spec=QueryObject)
        query_object.columns = ["col1"]
        form_data = {"viz_type": "pivot_table_v2", "currency_format": {"symbol": "USD"}}
        datasource = Mock()
        datasource.currency_code_column = "currency_code"

        self.factory._add_currency_column(query_object, form_data, datasource)

        assert query_object.columns == ["col1"]

    def test_add_currency_column_no_currency_column_on_datasource(self):
        """Test _add_currency_column when datasource has no currency column."""
        query_object = Mock(spec=QueryObject)
        query_object.columns = ["col1"]
        form_data = {
            "viz_type": "pivot_table_v2",
            "currency_format": {"symbol": "AUTO"},
        }
        datasource = Mock()
        datasource.currency_code_column = None

        self.factory._add_currency_column(query_object, form_data, datasource)

        assert query_object.columns == ["col1"]

    def test_add_currency_column_already_in_query(self):
        """Test _add_currency_column when currency column already exists."""
        query_object = Mock(spec=QueryObject)
        query_object.columns = ["col1", "currency_code"]
        form_data = {
            "viz_type": "pivot_table_v2",
            "currency_format": {"symbol": "AUTO"},
        }
        datasource = Mock()
        datasource.currency_code_column = "currency_code"

        self.factory._add_currency_column(query_object, form_data, datasource)

        assert query_object.columns == ["col1", "currency_code"]

    def test_add_currency_column_adds_column_for_pivot_table(self):
        """Test _add_currency_column adds column for pivot_table_v2 viz type"""
        query_object = Mock(spec=QueryObject)
        query_object.columns = ["col1"]
        form_data = {
            "viz_type": "pivot_table_v2",
            "currency_format": {"symbol": "AUTO"},
        }
        datasource = Mock()
        datasource.currency_code_column = "currency_code"

        self.factory._add_currency_column(query_object, form_data, datasource)

        assert query_object.columns == ["col1", "currency_code"]

    def test_add_currency_column_skips_table_viz_type(self):
        """Test _add_currency_column does not add column for table viz type."""
        query_object = Mock(spec=QueryObject)
        query_object.columns = ["col1"]
        form_data = {"viz_type": "table", "currency_format": {"symbol": "AUTO"}}
        datasource = Mock()
        datasource.currency_code_column = "currency_code"

        self.factory._add_currency_column(query_object, form_data, datasource)

        assert query_object.columns == ["col1"]


@pytest.mark.parametrize(
    "saved", [None, "No filter", "Aucun filtre", "2024-01-01 : 2024-06-01"]
)
@pytest.mark.parametrize("dashboard", [False, True])
@pytest.mark.parametrize("already_extra", [False, True])
def test_time_override_stamps_only_unbounded_saved_predicates(
    mocker: MockerFixture,
    saved: str | None,
    dashboard: bool,
    already_extra: bool,
) -> None:
    """Rewriting a real chart range never grants it dashboard provenance."""
    mocker.patch("superset.utils.date_parser._", return_value="Aucun filtre")
    filter_: QueryObjectFilterClause = {
        "col": "ds",
        "op": "TEMPORAL_RANGE",
        "val": saved,
    }
    if already_extra:
        filter_["isExtra"] = True
    query: QueryObject = QueryObject(
        filters=[filter_], time_range="2025-01-01 : 2025-02-01"
    )
    form_data: dict[str, object] = (
        {"extra_form_data": {"time_range": query.time_range}} if dashboard else {}
    )
    QueryContextFactory()._apply_filters(query, form_data)
    assert filter_["val"] == query.time_range
    assert bool(filter_.get("isExtra")) == (
        already_extra or (dashboard and saved in (None, "No filter", "Aucun filtre"))
    )


@pytest.mark.parametrize("preferred", [None, "order_date"])
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("with_filter", [False, True])
def test_saved_temporal_bindings_use_default_only_for_omitted_granularity(
    preferred: str | None, explicit: bool, with_filter: bool
) -> None:
    """Explicit predicates stay fixed; implicit bounds may adopt a new default."""
    axis: str | AdhocColumn = (
        "ship_date"
        if explicit
        else AdhocColumn(sqlExpression="amount / 10", label="amount_bucket")
    )
    form_data: dict[str, object] = {"x_axis": axis}
    original_form_data: dict[str, object] = deepcopy(form_data)
    filters: list[QueryObjectFilterClause] = (
        [
            {
                "col": "delivery_date",
                "op": "TEMPORAL_RANGE",
                "val": "2024-01-10 : 2024-01-20",
            }
        ]
        if with_filter
        else []
    )
    original_filters: list[QueryObjectFilterClause] = deepcopy(filters)
    datasource: Mock = Mock()
    datasource.main_dttm_col = preferred
    datasource.columns = [
        {"column_name": "order_date", "is_dttm": True},
        {"column_name": "ship_date", "is_dttm": True},
        {"column_name": "delivery_date", "is_dttm": True},
    ]
    start: datetime = datetime(2024, 1, 1)
    end: datetime = datetime(2024, 2, 1)
    query: ValidatedQueryObject = ValidatedQueryObject(
        datasource=datasource,
        columns=[axis],
        metrics=[],
        granularity="ship_date" if explicit else None,
        from_dttm=start,
        to_dttm=end,
        time_range="2024-01-01 : 2024-02-01",
        filters=deepcopy(filters),
    )
    QueryContextFactory()._apply_granularity(query, form_data, datasource)
    expected: str | None = "ship_date" if explicit else preferred
    assert query.granularity == expected
    assert query.filter == original_filters
    assert form_data == original_form_data
    dimensions: dict[str, Dimension] = {
        name: Dimension(name, name, pa.date32())
        for name in ("order_date", "ship_date", "delivery_date")
    }
    predicate_subject: str | None = expected or (
        "delivery_date" if with_filter else None
    )
    predicates: set[Filter] = _get_time_filter(query, None, dimensions)
    assert predicates == (
        {
            Filter(
                PredicateType.WHERE,
                DimensionSelection(dimensions[predicate_subject]),
                Operator.GREATER_THAN_OR_EQUAL,
                start,
            ),
            Filter(
                PredicateType.WHERE,
                DimensionSelection(dimensions[predicate_subject]),
                Operator.LESS_THAN,
                end,
            ),
        }
        if predicate_subject is not None
        else set()
    )
    datasource.save.assert_not_called()


def _two_datetime_dataset() -> SqlaTable:
    return SqlaTable(
        id=1,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            TableColumn(column_name="ds", type="DATETIME", is_dttm=True),
            TableColumn(column_name="created_at", type="DATETIME", is_dttm=True),
            TableColumn(column_name="country", type="VARCHAR"),
        ],
        main_dttm_col="ds",
    )


@pytest.mark.parametrize(
    ("x_axis", "expected_from"),
    [("ds", None), ("country", datetime(2000, 1, 1))],
)
def test_time_bounds_come_from_the_temporal_x_axis(
    x_axis: str, expected_from: datetime | None
) -> None:
    """Only a non-temporal x-axis takes its bounds from another column's range."""
    query: dict[str, Any] = {
        "columns": [
            {"columnType": "BASE_AXIS", "label": x_axis, "sqlExpression": x_axis}
        ],
        "metrics": ["count"],
        "filters": [
            {
                "col": "created_at",
                "op": "TEMPORAL_RANGE",
                "val": "2000-01-01 : 2001-01-01",
            },
        ],
    }
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=_two_datetime_dataset(),
    ):
        context = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[query],
            form_data={"x_axis": x_axis},
        )
    assert context.queries[0].from_dttm == expected_from


def test_time_range_rewrites_only_the_granularity_filter() -> None:
    """A dashboard time range leaves other datetime columns' ranges intact."""
    secondary: QueryObjectFilterClause = {
        "col": "created_at",
        "op": "TEMPORAL_RANGE",
        "val": "2000-01-01 : 2001-01-01",
    }
    axis_filter: QueryObjectFilterClause = {
        "col": {"label": "ds", "sqlExpression": "ds"},
        "op": "TEMPORAL_RANGE",
        "val": "No filter",
    }
    query: QueryObject = QueryObject(
        granularity="ds",
        time_range="2024-01-01 : 2025-01-01",
        filters=[axis_filter, secondary],
    )
    QueryContextFactory()._apply_filters(query)
    assert axis_filter["val"] == "2024-01-01 : 2025-01-01"
    assert secondary["val"] == "2000-01-01 : 2001-01-01"


def _create_with_time_range(
    columns: list[Any], filters: list[Any], x_axis: Any
) -> QueryObject:
    time_range = "2024-01-01 : 2025-01-01"
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=_two_datetime_dataset(),
    ):
        context = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[
                {
                    "columns": columns,
                    "metrics": ["count"],
                    "time_range": time_range,
                    "filters": filters,
                }
            ],
            form_data={"x_axis": x_axis, "extra_form_data": {"time_range": time_range}},
        )
    return context.queries[0]


def test_time_range_bounds_the_x_axis_and_keeps_other_ranges() -> None:
    """Without a Time Column, the range replaces only the x-axis filter."""
    query = _create_with_time_range(
        [{"columnType": "BASE_AXIS", "label": "ds", "sqlExpression": "ds"}],
        [
            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"},
            {
                "col": "created_at",
                "op": "TEMPORAL_RANGE",
                "val": "2000-01-01 : 2001-01-01",
            },
        ],
        "ds",
    )
    assert query.granularity is None
    assert [(flt["col"], flt["val"]) for flt in query.filter] == [
        ("ds", "2024-01-01 : 2025-01-01"),
        ("created_at", "2000-01-01 : 2001-01-01"),
    ]


def test_time_range_bounds_a_custom_sql_x_axis_on_another_column() -> None:
    """An expression x-axis keeps the range when the main datetime differs."""
    axis: dict[str, str] = {"sqlExpression": "created_at", "label": "created_at"}
    query = _create_with_time_range(
        [{"columnType": "BASE_AXIS", **axis}],
        [{"col": "created_at", "op": "TEMPORAL_RANGE", "val": "No filter"}],
        {"expressionType": "SQL", **axis},
    )
    # The main datetime column is not bounded as well.
    assert query.granularity is None
    assert [(flt["col"], flt["val"]) for flt in query.filter] == [
        ("created_at", "2024-01-01 : 2025-01-01"),
    ]


def test_time_range_adds_a_filter_for_a_temporal_x_axis_without_one() -> None:
    """The range bounds the x-axis rather than another datetime column."""
    query = _create_with_time_range(
        [{"columnType": "BASE_AXIS", "label": "ds", "sqlExpression": "ds"}],
        [
            {
                "col": "created_at",
                "op": "TEMPORAL_RANGE",
                "val": "2000-01-01 : 2001-01-01",
            }
        ],
        "ds",
    )
    assert query.filter == [
        {
            "col": "ds",
            "op": "TEMPORAL_RANGE",
            "val": "2024-01-01 : 2025-01-01",
            "isExtra": True,
        },
        {"col": "created_at", "op": "TEMPORAL_RANGE", "val": "2000-01-01 : 2001-01-01"},
    ]


def test_time_range_rewrites_every_filter_for_a_categorical_x_axis() -> None:
    """A non-temporal x-axis leaves no known time column to scope the range."""
    query = _create_with_time_range(
        [{"columnType": "BASE_AXIS", "label": "country", "sqlExpression": "country"}],
        [
            {
                "col": "created_at",
                "op": "TEMPORAL_RANGE",
                "val": "2000-01-01 : 2001-01-01",
            }
        ],
        "country",
    )
    assert [(flt["col"], flt["val"]) for flt in query.filter] == [
        ("created_at", "2024-01-01 : 2025-01-01"),
    ]


def _create(
    query: dict[str, Any],
    form_data: dict[str, Any],
    result_type: ChartDataResultType | None = None,
) -> QueryObject:
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=_two_datetime_dataset(),
    ):
        context = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[{"metrics": ["count"], **query}],
            form_data=form_data,
            result_type=result_type,
        )
    return context.queries[0]


def test_time_range_follows_the_x_axis_of_a_query_without_columns() -> None:
    """Drill to Detail keeps the chart's other datetime ranges, as the chart does."""
    query = _create(
        {
            "time_range": "2024-01-01 : 2025-01-01",
            "filters": [
                {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"},
                {
                    "col": "created_at",
                    "op": "TEMPORAL_RANGE",
                    "val": "2000-01-01 : 2001-01-01",
                },
            ],
        },
        {"x_axis": "ds", "viz_type": "echarts_timeseries_bar"},
        ChartDataResultType.DRILL_DETAIL,
    )
    assert [(flt["col"], flt["val"]) for flt in query.filter] == [
        ("ds", "2024-01-01 : 2025-01-01"),
        ("created_at", "2000-01-01 : 2001-01-01"),
    ]


@pytest.mark.parametrize(
    "result_type, bounded",
    [
        (ChartDataResultType.FULL, set()),
        (ChartDataResultType.DRILL_DETAIL, {"created_at"}),
    ],
)
def test_a_stale_x_axis_without_a_base_axis_bounds_only_drill_to_detail(
    result_type: ChartDataResultType, bounded: set[str]
) -> None:
    """A table whose form data keeps an ``x_axis`` gets no filter on it.

    Its query has no base axis column, so the form data x-axis is not its time
    column; only Drill to Detail, whose query drops the chart's columns, takes
    the range on it.
    """
    query = _create(
        {
            "columns": ["ds"],
            "time_range": "2024-01-01 : 2025-01-01",
            "filters": [],
        },
        {"x_axis": "created_at", "viz_type": "table"},
        result_type,
    )
    assert {
        flt["col"]
        for flt in query.filter
        if flt["op"] == "TEMPORAL_RANGE" and flt["col"] == "created_at"
    } == bounded


def test_a_stale_custom_sql_x_axis_without_a_base_axis_takes_the_main_column() -> None:
    """A table with a leftover Custom SQL ``x_axis`` takes the main column."""
    query = _create(
        {
            "columns": ["country"],
            "is_timeseries": True,
            "time_range": "2024-01-01 : 2025-01-01",
            "filters": [],
        },
        {
            "x_axis": {"label": "c", "sqlExpression": "created_at"},
            "viz_type": "table",
        },
    )
    assert query.granularity == "ds"


def test_time_range_ignores_a_temporal_groupby_without_an_x_axis() -> None:
    """A table's temporal groupby is not its time column, as in its totals query."""
    query = _create(
        {
            "columns": [
                {
                    "timeGrain": "P1D",
                    "columnType": "BASE_AXIS",
                    "label": "created_at",
                    "sqlExpression": "created_at",
                }
            ],
            "time_range": "2024-01-01 : 2025-01-01",
            "filters": [{"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"}],
        },
        {"viz_type": "table"},
    )
    assert [(flt["col"], flt["val"]) for flt in query.filter] == [
        ("ds", "2024-01-01 : 2025-01-01"),
    ]


def test_time_column_on_a_table_takes_the_saved_range() -> None:
    """Without an x-axis, a temporal groupby does not discard the saved range."""
    query = _create(
        {
            "columns": [
                {
                    "timeGrain": "P1D",
                    "columnType": "BASE_AXIS",
                    "label": "created_at",
                    "sqlExpression": "created_at",
                }
            ],
            "granularity": "created_at",
            "filters": [
                {"col": "ds", "op": "TEMPORAL_RANGE", "val": "2000-01-01 : 2001-01-01"}
            ],
        },
        {"viz_type": "table"},
    )
    assert query.from_dttm == datetime(2000, 1, 1)


def test_time_range_bounds_the_column_under_a_custom_sql_x_axis() -> None:
    """A Custom SQL x-axis takes the range on the datetime column it reads."""
    axis: dict[str, str] = {"sqlExpression": "DATE(created_at)", "label": "day"}
    query = _create(
        {
            "columns": [{"columnType": "BASE_AXIS", **axis}],
            "time_range": "2024-01-01 : 2025-01-01",
            "filters": [
                {"col": "created_at", "op": "TEMPORAL_RANGE", "val": "No filter"}
            ],
        },
        {"x_axis": {"expressionType": "SQL", **axis}},
    )
    assert query.granularity is None
    assert [(flt["col"], flt["val"]) for flt in query.filter] == [
        ("created_at", "2024-01-01 : 2025-01-01"),
    ]


_DASHBOARD_RANGE = "2004-01-01 : 2005-01-01"


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        (
            [{"col": "ds", "op": "TEMPORAL_RANGE", "val": "2003-01-01 : 2004-06-01"}],
            [("created_at", _DASHBOARD_RANGE), ("ds", _DASHBOARD_RANGE)],
        ),
        (
            [{"col": "created_at", "op": "TEMPORAL_RANGE", "val": "No filter"}],
            [("created_at", _DASHBOARD_RANGE)],
        ),
        ([], [("created_at", _DASHBOARD_RANGE)]),
    ],
)
def test_custom_sql_axis_is_not_bounded_on_the_main_datetime_column(
    filters: list[dict[str, Any]], expected: list[tuple[str, str]]
) -> None:
    """The main datetime column is not inferred; a saved range on it takes ours."""
    axis: dict[str, str] = {"sqlExpression": "DATE(created_at)", "label": "day"}
    query = _create(
        {
            "columns": [{"columnType": "BASE_AXIS", **axis}],
            "time_range": _DASHBOARD_RANGE,
            "filters": filters,
        },
        {"x_axis": {"expressionType": "SQL", **axis}},
    )
    assert query.granularity is None
    assert (query.from_dttm, query.to_dttm) == (
        datetime(2004, 1, 1),
        datetime(2005, 1, 1),
    )
    assert [(flt["col"], flt["val"]) for flt in query.filter] == expected


def test_stored_query_with_an_x_axis_key_is_accepted() -> None:
    """A stored query dict carrying ``x_axis`` does not clash with the form data's."""
    query = _create(
        {
            "x_axis": "created_at",
            "columns": [
                {"columnType": "BASE_AXIS", "label": "ds", "sqlExpression": "ds"}
            ],
            "time_range": "2024-01-01 : 2025-01-01",
            "filters": [
                {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"},
                {"col": "created_at", "op": "TEMPORAL_RANGE", "val": "Last year"},
            ],
        },
        {"x_axis": "ds"},
    )
    assert [(flt["col"], flt["val"]) for flt in query.filter] == [
        ("ds", "2024-01-01 : 2025-01-01"),
        ("created_at", "Last year"),
    ]


def _custom_sql_axis_where(
    expression: str, filters: list[dict[str, Any]], shape: str
) -> str:
    """Return the WHERE clause of a chart or Drill to Detail query on SQLite."""
    axis: dict[str, str] = {"sqlExpression": expression, "label": "x"}
    query: dict[str, Any] = {
        "time_range": "2024-01-01 : 2025-01-01",
        "filters": filters,
        **(
            {
                "columns": [{"columnType": "BASE_AXIS", **axis}],
                "metrics": [
                    {
                        "expressionType": "SQL",
                        "sqlExpression": "COUNT(*)",
                        "label": "count",
                    }
                ],
            }
            if shape == "chart"
            else {"columns": ["country"], "metrics": []}
        ),
    }
    dataset = SqlaTable(
        id=1,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            *(
                TableColumn(column_name=name, type="DATETIME", is_dttm=True)
                for name in ("ds", "created_at", "shipped_at")
            ),
            TableColumn(column_name="country", type="VARCHAR"),
        ],
        main_dttm_col="ds",
    )
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=dataset,
    ):
        context = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[query],
            form_data={"x_axis": {"expressionType": "SQL", **axis}},
            result_type=(
                ChartDataResultType.DRILL_DETAIL if shape == "drill" else None
            ),
        )
    query_object: QueryObject = context.queries[0]
    sql: str = dataset.get_query_str(query_object.to_dict())
    match = re.search(r"WHERE(.*?)(?:GROUP BY|ORDER BY|LIMIT|$)", sql, re.S)
    return " ".join(match.group(1).split()) if match else ""


_DS_2024 = "ds >= '2024-01-01 00:00:00' AND ds < '2025-01-01 00:00:00'"


@pytest.mark.parametrize("shape", ["chart", "drill"])
@pytest.mark.parametrize(
    "expression",
    ["COALESCE(created_at, ds)", "julianday(created_at) - julianday(ds)"],
)
def test_custom_sql_axis_over_several_datetime_columns_bounds_the_main_one(
    app_context: None, expression: str, shape: str
) -> None:
    """An axis reading several datetime columns keeps the main column's bound."""
    assert _custom_sql_axis_where(expression, [], shape) == _DS_2024


@pytest.mark.parametrize("shape", ["chart", "drill"])
def test_custom_sql_axis_over_several_datetime_columns_is_bounded_as_master(
    app_context: None, shape: str
) -> None:
    """An axis reading two datetime columns has no known one: ranges as master."""
    saved: dict[str, Any] = {
        "col": "shipped_at",
        "op": "TEMPORAL_RANGE",
        "val": "2000-01-01 : 2001-01-01",
    }
    assert _custom_sql_axis_where("COALESCE(created_at, ds)", [saved], shape) == (
        f"{_DS_2024} AND shipped_at >= '2024-01-01 00:00:00'"
        " AND shipped_at < '2025-01-01 00:00:00'"
    )


@pytest.mark.parametrize("shape", ["chart", "drill"])
def test_custom_sql_axis_over_one_datetime_column_bounds_that_column(
    app_context: None, shape: str
) -> None:
    """An axis reading one datetime column takes the range on it alone."""
    assert _custom_sql_axis_where("DATE(created_at)", [], shape) == (
        "created_at >= '2024-01-01 00:00:00' AND created_at < '2025-01-01 00:00:00'"
    )


@pytest.mark.parametrize("shape", ["chart", "drill"])
def test_custom_sql_axis_over_no_datetime_column_bounds_the_main_one(
    app_context: None, shape: str
) -> None:
    """An axis reading no datetime column keeps the main column's bound."""
    assert _custom_sql_axis_where("value / 10", [], shape) == _DS_2024


_T = "2004-01-01 : 2005-01-01"
_COUNT: dict[str, str] = {
    "expressionType": "SQL",
    "sqlExpression": "COUNT(*)",
    "label": "count",
}


def _flt(col: str, val: str, **extra: Any) -> dict[str, Any]:
    return {"col": col, "op": "TEMPORAL_RANGE", "val": val, **extra}


def _axis(expression: str) -> dict[str, str]:
    return {"columnType": "BASE_AXIS", "sqlExpression": expression, "label": "x"}


def _custom(expression: str) -> dict[str, str]:
    return {"expressionType": "SQL", "sqlExpression": expression, "label": "x"}


def _physical(column: str) -> dict[str, str]:
    return {"columnType": "BASE_AXIS", "sqlExpression": column, "label": column}


def _dashboard(**form_data: Any) -> dict[str, Any]:
    return {"extra_form_data": {"time_range": _T}, **form_data}


_BUCKET = "2004-03-01 00:00:00 : 2004-04-01 00:00:00"

# (query, form_data) shapes whose time range the factory rewrites.
_REWRITE_SHAPES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "table": (
        {
            "columns": ["country"],
            "filters": [
                _flt("created_at", "No filter"),
                _flt("updated_at", "2003-01-01 : 2004-06-01"),
            ],
        },
        _dashboard(viz_type="table"),
    ),
    "table totals": (
        {
            "columns": [],
            "filters": [
                _flt("created_at", "No filter"),
                _flt("updated_at", "2003-01-01 : 2004-06-01"),
            ],
        },
        _dashboard(viz_type="table"),
    ),
    "categorical x-axis": (
        {
            "columns": [_physical("country")],
            "filters": [
                _flt("created_at", "No filter"),
                _flt("updated_at", "2003-01-01 : 2004-06-01"),
            ],
        },
        _dashboard(x_axis="country"),
    ),
    "temporal x-axis with its filter": (
        {
            "columns": [_physical("ds")],
            "filters": [
                _flt("ds", "No filter"),
                _flt("created_at", "2003-01-01 : 2004-06-01"),
            ],
        },
        _dashboard(x_axis="ds"),
    ),
    "temporal x-axis without its filter": (
        {
            "columns": [_physical("ds")],
            "filters": [_flt("created_at", "2003-01-01 : 2004-06-01")],
        },
        _dashboard(x_axis="ds"),
    ),
    "custom sql one column": (
        {"columns": [_axis("DATE(created_at)")], "filters": []},
        _dashboard(x_axis=_custom("DATE(created_at)")),
    ),
    "custom sql one column, main unbounded": (
        {"columns": [_axis("DATE(created_at)")], "filters": [_flt("ds", "No filter")]},
        _dashboard(x_axis=_custom("DATE(created_at)")),
    ),
    "custom sql one column, main saved": (
        {
            "columns": [_axis("DATE(created_at)")],
            "filters": [_flt("ds", "2003-01-01 : 2004-06-01")],
        },
        _dashboard(x_axis=_custom("DATE(created_at)")),
    ),
    "custom sql several columns": (
        {
            "columns": [_axis("COALESCE(created_at, ds)")],
            "filters": [_flt("updated_at", "2000-01-01 : 2001-01-01")],
        },
        _dashboard(x_axis=_custom("COALESCE(created_at, ds)")),
    ),
    "custom sql no datetime column": (
        {"columns": [_axis("value / 10")], "filters": []},
        _dashboard(x_axis=_custom("value / 10")),
    ),
    "cross-filter": (
        {
            "columns": [_physical("created_at")],
            "time_range": _BUCKET,
            "filters": [
                _flt("ds", "2000-01-01 : 2001-01-01"),
                _flt("created_at", "Last year"),
                _flt("ds", _BUCKET, isExtra=True),
            ],
        },
        {
            "x_axis": "created_at",
            "extra_form_data": {
                "filters": [_flt("ds", _BUCKET)],
                "time_range": _BUCKET,
            },
        },
    ),
    "time column override": (
        {
            "columns": [_physical("ds")],
            "granularity": "created_at",
            "filters": [_flt("ds", "No filter")],
        },
        {
            "x_axis": "ds",
            "extra_form_data": {"granularity_sqla": "created_at", "time_range": _T},
        },
    ),
    "drill to detail": (
        {
            "columns": ["country"],
            "metrics": [],
            "filters": [
                _flt("ds", "No filter"),
                _flt("created_at", "2003-01-01 : 2004-06-01"),
            ],
        },
        _dashboard(x_axis="ds"),
    ),
    "drill to detail, custom sql axis": (
        {"columns": ["country"], "metrics": [], "filters": [_flt("ds", "No filter")]},
        _dashboard(x_axis=_custom("DATE(created_at)")),
    ),
}


def _sync_and_rebuilt(
    query: dict[str, Any], form_data: dict[str, Any]
) -> list[tuple[list[dict[str, Any]], str, str | None]]:
    """Build a query, then rebuild it as an async task does; describe both.

    Each is described by its filters, its SQLite SQL and its cache key.
    """
    from superset.common.query_serialization import (
        load_serialized_query,
        serialize_query,
    )

    dataset = SqlaTable(
        id=1,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=[
            *(
                TableColumn(column_name=name, type="DATETIME", is_dttm=True)
                for name in ("ds", "created_at", "updated_at")
            ),
            TableColumn(column_name="country", type="VARCHAR"),
            TableColumn(column_name="value", type="INTEGER"),
        ],
        main_dttm_col="ds",
    )
    described: list[tuple[list[dict[str, Any]], str, str | None]] = []
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=dataset,
    ):
        context = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[{"metrics": [_COUNT], "time_range": _T, **deepcopy(query)}],
            form_data=deepcopy(form_data),
        )
        rebuilt = load_serialized_query(
            superset_json.loads(superset_json.dumps(serialize_query(context, 0)))
        )
        for each in (context, rebuilt):
            query_object: QueryObject = each.queries[0]
            query_object.validate()
            described.append(
                (
                    [dict(flt) for flt in query_object.filter],
                    dataset.get_query_str(query_object.to_dict()),
                    each.query_cache_key(query_object),
                )
            )
    return described


@pytest.mark.parametrize("shape", list(_REWRITE_SHAPES))
def test_async_rebuild_reproduces_the_time_range_rewrite(
    app_context: None, shape: str
) -> None:
    """A query rebuilt from its serialized form gets the same filters, SQL and key."""
    sync, rebuilt = _sync_and_rebuilt(*_REWRITE_SHAPES[shape])
    assert rebuilt[0] == sync[0]
    assert rebuilt[1] == sync[1]
    assert rebuilt[2] == sync[2]


@pytest.mark.parametrize("shape", ["table", "categorical x-axis"])
def test_async_rebuild_without_a_time_column_bounds_every_range(
    app_context: None, shape: str
) -> None:
    """Without a known time column every range takes it, also when rebuilt."""
    for _filters, sql, _key in _sync_and_rebuilt(*_REWRITE_SHAPES[shape]):
        assert "updated_at >= '2004-01-01 00:00:00'" in sql


def test_async_rebuild_bounds_the_axis_and_main_columns(app_context: None) -> None:
    """The axis column gets a filter and the main column's takes the range too."""
    for _filters, sql, _key in _sync_and_rebuilt(
        *_REWRITE_SHAPES["custom sql one column, main unbounded"]
    ):
        assert "ds >= '2004-01-01 00:00:00'" in sql
        assert "created_at >= '2004-01-01 00:00:00'" in sql


@pytest.mark.parametrize("filters", [5, "ds", [5, None, "x"]])
def test_malformed_extra_form_data_filters_are_ignored(filters: object) -> None:
    """Client-supplied extra_form_data filters of the wrong shape are not a 500."""
    query = _create(
        {
            "columns": [_physical("ds")],
            "time_range": _T,
            "filters": [_flt("ds", "No filter")],
        },
        {"x_axis": "ds", "extra_form_data": {"time_range": _T, "filters": filters}},
    )
    assert [(flt["col"], flt["val"]) for flt in query.filter] == [("ds", _T)]


@pytest.mark.parametrize(
    ("x_axis", "extra_query"),
    [
        pytest.param("created_at", {}, id="x-axis"),
        pytest.param(
            {
                "expressionType": "SQL",
                "sqlExpression": "DATE(created_at)",
                "label": "x",
            },
            {},
            id="custom-sql-axis",
        ),
        pytest.param("created_at", {"time_offsets": ["1 year ago"]}, id="comparison"),
    ],
)
def test_query_creation_reads_the_column_metadata_as_master_does(
    app_context: None, x_axis: Any, extra_query: dict[str, Any]
) -> None:
    """Building a query reads a datasource's columns twice and its main datetime
    column once, as before the time scope (#39681): on a semantic view each read
    asks the provider for its dimensions."""
    from unittest.mock import PropertyMock

    columns = [
        TableColumn(column_name=name, type="DATETIME", is_dttm=True)
        for name in ("ds", "created_at", "updated_at")
    ]
    table = SqlaTable(
        id=1,
        table_name="events",
        database=Database(database_name="test", sqlalchemy_uri="sqlite://"),
        columns=list(columns),
        main_dttm_col="ds",
    )
    axis = (
        x_axis
        if isinstance(x_axis, dict)
        else {"expressionType": "SQL", "sqlExpression": x_axis, "label": x_axis}
    )
    time_range = "2004-01-01 : 2005-01-01"
    with (
        patch(
            "superset.daos.datasource.DatasourceDAO.get_datasource",
            return_value=table,
        ),
        patch.object(
            SqlaTable, "columns", new_callable=PropertyMock, return_value=columns
        ) as columns_read,
        patch.object(
            SqlaTable, "main_dttm_col", new_callable=PropertyMock, return_value="ds"
        ) as main_read,
    ):
        QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[
                {
                    "columns": [{"columnType": "BASE_AXIS", **axis}],
                    "metrics": ["count"],
                    "filters": [
                        {
                            "col": "updated_at",
                            "op": "TEMPORAL_RANGE",
                            "val": "2000-01-01 : 2001-01-01",
                        }
                    ],
                    "time_range": time_range,
                    **extra_query,
                }
            ],
            form_data={"x_axis": x_axis, "extra_form_data": {"time_range": time_range}},
        )
    assert columns_read.call_count == 2
    assert main_read.call_count == 1


def test_a_chart_scopes_every_query_by_one_base_axis_decision() -> None:
    """A query without a base axis column takes the chart's x-axis scope.

    Big Number with Trendline sends a second query with no columns; both
    queries bound the same column.
    """
    time_range = "2024-01-01 : 2025-01-01"
    with patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=_two_datetime_dataset(),
    ):
        context = QueryContextFactory().create(
            datasource={"id": 1, "type": "table"},
            queries=[
                {
                    "columns": [
                        {
                            "columnType": "BASE_AXIS",
                            "label": "ds",
                            "sqlExpression": "ds",
                        }
                    ],
                    "metrics": ["count"],
                    "time_range": time_range,
                    "filters": [],
                },
                {
                    "columns": [],
                    "metrics": ["count"],
                    "time_range": time_range,
                    "filters": [],
                },
            ],
            form_data={
                "x_axis": "ds",
                "extra_form_data": {"time_range": time_range},
            },
        )
    bounded = [
        {f["col"] for f in query.filter if f["op"] == "TEMPORAL_RANGE"}
        for query in context.queries
    ]
    assert bounded[0] == bounded[1]
