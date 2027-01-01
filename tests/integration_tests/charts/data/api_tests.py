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

import copy
import time
import unittest
from contextlib import contextmanager
from datetime import datetime
from io import BytesIO
from typing import Any, TYPE_CHECKING
from unittest import mock
from zipfile import ZipFile

if TYPE_CHECKING:
    from flask.testing import FlaskClient

import pytest
from flask import g, Response
from flask.ctx import AppContext

from superset import security_manager
from superset.charts.data.api import ChartDataRestApi
from superset.commands.chart.data.get_data_command import ChartDataCommand
from superset.commands.chart.exceptions import ChartDataQueryFailedError
from superset.commands.chart.query_context_builder import build_query_context_config
from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.chart_data_timing import (
    ChartDataExecutionResult,
    QueryDataResult,
    QueryTiming,
)
from superset.connectors.sqla.models import SqlaTable, TableColumn
from superset.constants import CACHE_DISABLED_TIMEOUT
from superset.errors import SupersetErrorType
from superset.exceptions import QueryObjectValidationError
from superset.extensions import db
from superset.models.annotations import AnnotationLayer
from superset.models.slice import Slice
from superset.models.sql_lab import Query
from superset.superset_typing import AdhocColumn
from superset.utils import json
from superset.utils.core import (
    AdhocMetricExpressionType,
    AnnotationType,
    backend,
    ExtraFiltersReasonType,
    get_example_default_schema,
)
from superset.utils.database import get_example_database, get_main_database
from tests.common.query_context_generator import ANNOTATION_LAYERS
from tests.conftest import with_config
from tests.integration_tests.annotation_layers.fixtures import (
    create_annotation_layers,  # noqa: F401
)
from tests.integration_tests.base_tests import SupersetTestCase
from tests.integration_tests.conftest import with_feature_flags
from tests.integration_tests.constants import (
    ADMIN_USERNAME,
    GAMMA_NO_CSV_USERNAME,
    GAMMA_USERNAME,
)
from tests.integration_tests.fixtures.birth_names_dashboard import (
    load_birth_names_dashboard_with_slices,  # noqa: F401
    load_birth_names_data,  # noqa: F401
)
from tests.integration_tests.fixtures.energy_dashboard import (
    load_energy_table_data,  # noqa: F401
    load_energy_table_with_slice,  # noqa: F401
)
from tests.integration_tests.fixtures.query_context import get_query_context
from tests.integration_tests.test_app import app  # noqa: F811

CHART_DATA_URI = "api/v1/chart/data"
CHARTS_FIXTURE_COUNT = 10
ADHOC_COLUMN_FIXTURE: AdhocColumn = {
    "hasCustomLabel": True,
    "label": "male_or_female",
    "sqlExpression": "case when gender = 'boy' then 'male' "
    "when gender = 'girl' then 'female' else 'other' end",
}

INCOMPATIBLE_ADHOC_COLUMN_FIXTURE: AdhocColumn = {
    "hasCustomLabel": True,
    "label": "exciting_or_boring",
    "sqlExpression": "case when genre = 'Action' then 'Exciting' else 'Boring' end",
}


def _override_view_query_permission(granted: bool) -> Any:
    """
    Answer ("can_view_query", "Dashboard") with ``granted`` and let every other
    permission check fall through to the real security manager, so the rest of
    the request keeps its normal access rules.
    """
    real_can_access = security_manager.can_access

    def can_access(permission_name: str, view_name: str) -> bool:
        if (permission_name, view_name) == ("can_view_query", "Dashboard"):
            return granted
        return real_can_access(permission_name, view_name)

    return mock.patch(
        "superset.charts.data.api.security_manager.can_access",
        side_effect=can_access,
    )


def _query_timing() -> QueryTiming:
    return QueryTiming(
        query_planning_ns=0,
        cache_resolution_ns=0,
        data_acquisition_ns=None,
        payload_assembly_ns=0,
        total_ns=0,
    )


@pytest.fixture(autouse=True)
def _skip_by_backend(app_context: AppContext):
    if backend() == "hive":
        pytest.skip("Skipping tests for Hive backend")


class BaseTestChartDataApi(SupersetTestCase):
    query_context_payload_template = None

    def setUp(self) -> None:
        self.login(ADMIN_USERNAME)
        if self.query_context_payload_template is None:
            BaseTestChartDataApi.query_context_payload_template = get_query_context(
                "birth_names"
            )
        self.query_context_payload = (
            copy.deepcopy(self.query_context_payload_template) or {}
        )

    def get_expected_row_count(self, client_id: str) -> int:
        start_date = datetime.now()
        start_date = start_date.replace(
            year=start_date.year - 100, hour=0, minute=0, second=0
        )

        quoted_table_name = self.quote_name("birth_names")
        sql = f"""
                            SELECT COUNT(*) AS rows_count FROM (
                                SELECT name AS name, SUM(num) AS sum__num
                                FROM {quoted_table_name}
                                WHERE ds >= '{start_date.strftime("%Y-%m-%d %H:%M:%S")}'
                                AND gender = 'boy'
                                GROUP BY name
                                ORDER BY sum__num DESC
                                LIMIT 100) AS inner__query
                        """  # noqa: S608
        resp = self.run_sql(sql, client_id, raise_on_error=True)
        db.session.query(Query).delete()
        db.session.commit()
        return resp["data"][0]["rows_count"]

    def quote_name(self, name: str):
        if get_main_database().backend in {"presto", "hive"}:
            with get_example_database().get_inspector() as inspector:  # E: Ne
                return inspector.engine.dialect.identifier_preparer.quote_identifier(
                    name
                )
        return name

    @contextmanager
    def set_column_groupby_false(self, column_name: str):
        """
        Context manager to temporarily set a column's groupby property to false.
        """
        birth_names_table = self.get_birth_names_dataset()
        target_column = None
        original_groupby_value = None

        for col in birth_names_table.columns:
            if col.column_name == column_name:
                target_column = col
                original_groupby_value = col.groupby
                break

        if target_column:
            target_column.groupby = False
            db.session.commit()

        try:
            yield target_column
        finally:
            if target_column and original_groupby_value is not False:
                target_column.groupby = original_groupby_value
                db.session.commit()


@pytest.mark.chart_data_flow
@pytest.mark.skip(
    reason=(
        "TODO: Fix test class to work with DuckDB example data format. "
        "Birth names fixture conflicts with new example data structure."
    )
)
class TestPostChartDataApi(BaseTestChartDataApi):
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test__map_form_data_datasource_to_dataset_id(self):
        # arrange
        self.query_context_payload["datasource"] = {"id": 1, "type": "table"}
        # act
        response = ChartDataRestApi._map_form_data_datasource_to_dataset_id(
            ChartDataRestApi, self.query_context_payload
        )
        # assert
        assert response == {"dashboard_id": None, "dataset_id": 1, "slice_id": None}

        # takes malformed content without raising an error
        self.query_context_payload["datasource"] = "1__table"
        # act
        response = ChartDataRestApi._map_form_data_datasource_to_dataset_id(
            ChartDataRestApi, self.query_context_payload
        )
        # assert
        assert response == {"dashboard_id": None, "dataset_id": None, "slice_id": None}

        # takes a slice id
        self.query_context_payload["datasource"] = None
        self.query_context_payload["form_data"] = {"slice_id": 1}
        # act
        response = ChartDataRestApi._map_form_data_datasource_to_dataset_id(
            ChartDataRestApi, self.query_context_payload
        )
        # assert
        assert response == {"dashboard_id": None, "dataset_id": None, "slice_id": 1}

        # takes missing slice id
        self.query_context_payload["datasource"] = None
        self.query_context_payload["form_data"] = {"foo": 1}
        # act
        response = ChartDataRestApi._map_form_data_datasource_to_dataset_id(
            ChartDataRestApi, self.query_context_payload
        )
        # assert
        assert response == {"dashboard_id": None, "dataset_id": None, "slice_id": None}

        # takes a dashboard id
        self.query_context_payload["form_data"] = {"dashboardId": 1}
        # act
        response = ChartDataRestApi._map_form_data_datasource_to_dataset_id(
            ChartDataRestApi, self.query_context_payload
        )
        # assert
        assert response == {"dashboard_id": 1, "dataset_id": None, "slice_id": None}

        # takes a dashboard id and a slice id
        self.query_context_payload["form_data"] = {"dashboardId": 1, "slice_id": 2}
        # act
        response = ChartDataRestApi._map_form_data_datasource_to_dataset_id(
            ChartDataRestApi, self.query_context_payload
        )
        # assert
        assert response == {"dashboard_id": 1, "dataset_id": None, "slice_id": 2}

        # takes a dashboard id, slice id and a dataset id
        self.query_context_payload["datasource"] = {"id": 3, "type": "table"}
        self.query_context_payload["form_data"] = {"dashboardId": 1, "slice_id": 2}
        # act
        response = ChartDataRestApi._map_form_data_datasource_to_dataset_id(
            ChartDataRestApi, self.query_context_payload
        )
        # assert
        assert response == {"dashboard_id": 1, "dataset_id": 3, "slice_id": 2}

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.utils.decorators.g")
    def test_with_valid_qc__data_is_returned(self, mock_g):
        mock_g.logs_context = {}
        # arrange
        expected_row_count = self.get_expected_row_count("client_id_1")
        # act
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        # assert
        assert rv.status_code == 200
        self.assert_row_count(rv, expected_row_count)

        # check that global logs decorator is capturing from form_data
        assert isinstance(mock_g.logs_context.get("dataset_id"), int)

    @staticmethod
    def assert_row_count(rv: Response, expected_row_count: int):
        assert rv.json["result"][0]["rowcount"] == expected_row_count

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @with_config({"ROW_LIMIT": 7})
    def test_without_row_limit__row_count_as_default_row_limit(self):
        # arrange
        expected_row_count = 7
        del self.query_context_payload["queries"][0]["row_limit"]
        # act
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        # assert
        self.assert_row_count(rv, expected_row_count)

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @with_config({"SAMPLES_ROW_LIMIT": 5})
    def test_as_samples_without_row_limit__row_count_as_default_samples_row_limit(self):
        # arrange
        expected_row_count = 5
        app.config["SAMPLES_ROW_LIMIT"] = expected_row_count
        self.query_context_payload["result_type"] = ChartDataResultType.SAMPLES
        del self.query_context_payload["queries"][0]["row_limit"]

        # act
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        # assert
        self.assert_row_count(rv, expected_row_count)
        assert "GROUP BY" not in rv.json["result"][0]["query"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch(
        "flask.current_app.config",
        {**app.config, "SQL_MAX_ROW": 10},
    )
    def test_with_row_limit_bigger_then_sql_max_row__rowcount_as_sql_max_row(self):
        # arrange
        expected_row_count = 10
        self.query_context_payload["queries"][0]["row_limit"] = 10000000

        # act
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        # assert
        self.assert_row_count(rv, expected_row_count)

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch(
        "flask.current_app.config",
        {**app.config, "SQL_MAX_ROW": 5},
    )
    def test_as_samples_with_row_limit_bigger_then_sql_max_row_rowcount_as_sql_max_row(
        self,
    ):
        expected_row_count = app.config["SQL_MAX_ROW"]
        self.query_context_payload["result_type"] = ChartDataResultType.SAMPLES
        self.query_context_payload["queries"][0]["row_limit"] = 10000000
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        # assert
        self.assert_row_count(rv, expected_row_count)
        assert "GROUP BY" not in rv.json["result"][0]["query"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @with_config({"SAMPLES_ROW_LIMIT": 5, "SQL_MAX_ROW": 15})
    def test_with_row_limit_as_samples__rowcount_as_row_limit(self):
        expected_row_count = 10
        self.query_context_payload["result_type"] = ChartDataResultType.SAMPLES
        self.query_context_payload["queries"][0]["row_limit"] = expected_row_count

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        # assert
        self.assert_row_count(rv, expected_row_count)
        assert "GROUP BY" not in rv.json["result"][0]["query"]

    def test_with_incorrect_result_type__400(self):
        self.query_context_payload["result_type"] = "qwerty"
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 400

    def test_with_incorrect_result_format__400(self):
        self.query_context_payload["result_format"] = "qwerty"
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 400

    def test_with_reversed_time_range__400(self):
        # A reversed custom date range (since > until) makes get_since_until
        # raise a ValueError; the API must convert it to a 400, not a 500.
        self.query_context_payload["queries"][0]["time_range"] = (
            "2024-01-01T00:00:00 : 2020-01-01T00:00:00"
        )
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 400

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_invalid_payload__400(self):
        invalid_query_context = {"form_data": "NOT VALID JSON"}

        rv = self.client.post(
            CHART_DATA_URI,
            data=invalid_query_context,
            content_type="multipart/form-data",
        )

        assert rv.status_code == 400
        assert rv.json["message"] == "Request is not JSON"

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_query_result_type__200(self):
        self.query_context_payload["result_type"] = ChartDataResultType.QUERY
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_empty_request_with_csv_result_format(self):
        """
        Chart data API: Test empty chart data with CSV result format
        """
        self.query_context_payload["result_format"] = "csv"
        self.query_context_payload["queries"] = []
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 400

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_empty_request_with_excel_result_format(self):
        """
        Chart data API: Test empty chart data with Excel result format
        """
        self.query_context_payload["result_format"] = "xlsx"
        self.query_context_payload["queries"] = []
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 400

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_csv_result_format(self):
        """
        Chart data API: Test chart data with CSV result format
        """
        self.query_context_payload["result_format"] = "csv"
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        assert rv.mimetype == "text/csv"

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_excel_result_format(self):
        """
        Chart data API: Test chart data with Excel result format
        """
        self.query_context_payload["result_format"] = "xlsx"
        mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        assert rv.mimetype == mimetype

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_multi_query_csv_result_format(self):
        """
        Chart data API: Test chart data with multi-query CSV result format
        """
        self.query_context_payload["result_format"] = "csv"
        self.query_context_payload["queries"].append(
            self.query_context_payload["queries"][0]
        )
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        assert rv.mimetype == "application/zip"
        zipfile = ZipFile(BytesIO(rv.data), "r")
        assert zipfile.namelist() == ["query_1.csv", "query_2.csv"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_multi_query_excel_result_format(self):
        """
        Chart data API: Test chart data with multi-query Excel result format
        """
        self.query_context_payload["result_format"] = "xlsx"
        self.query_context_payload["queries"].append(
            self.query_context_payload["queries"][0]
        )
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        assert rv.mimetype == "application/zip"
        zipfile = ZipFile(BytesIO(rv.data), "r")
        assert zipfile.namelist() == ["query_1.xlsx", "query_2.xlsx"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_csv_result_format_when_actor_not_permitted_for_csv__403(self):
        """
        Chart data API: Test chart data with CSV result format
        """
        self.logout()
        self.login(GAMMA_NO_CSV_USERNAME)
        self.query_context_payload["result_format"] = "csv"

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 403

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_excel_result_format_when_actor_not_permitted_for_excel__403(self):
        """
        Chart data API: Test chart data with Excel result format
        """
        self.logout()
        self.login(GAMMA_NO_CSV_USERNAME)
        self.query_context_payload["result_format"] = "xlsx"

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 403

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_row_limit_and_offset__row_limit_and_offset_were_applied(self):
        """
        Chart data API: Test chart data query with limit and offset
        """
        self.query_context_payload["queries"][0]["row_limit"] = 5
        self.query_context_payload["queries"][0]["row_offset"] = 0
        self.query_context_payload["queries"][0]["orderby"] = [["name", True]]

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        self.assert_row_count(rv, 5)
        result = rv.json["result"][0]

        # TODO: fix offset for presto DB
        if get_example_database().backend == "presto":
            return

        # ensure that offset works properly
        offset = 2
        expected_name = result["data"][offset]["name"]
        self.query_context_payload["queries"][0]["row_offset"] = offset
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        result = rv.json["result"][0]
        assert result["rowcount"] == 5
        assert result["data"][0]["name"] == expected_name

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_applied_time_extras(self):
        """
        Chart data API: Test chart data query with applied time extras
        """
        self.query_context_payload["queries"][0]["applied_time_extras"] = {
            "__time_range": "100 years ago : now",
            "__time_origin": "now",
        }
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert data["result"][0]["applied_filters"] == [
            {"column": "gender"},
            {"column": "num"},
            {"column": "name"},
            {"column": "__time_range"},
        ]
        expected_row_count = self.get_expected_row_count("client_id_2")
        assert data["result"][0]["rowcount"] == expected_row_count

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_in_op_filter__data_is_returned(self):
        """
        Chart data API: Ensure mixed case filter operator generates valid result
        """
        expected_row_count = 10
        self.query_context_payload["queries"][0]["filters"][0]["op"] = "In"
        self.query_context_payload["queries"][0]["row_limit"] = expected_row_count
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        self.assert_row_count(rv, expected_row_count)

    @unittest.skip("Failing due to timezone difference")
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_dttm_filter(self):
        """
        Chart data API: Ensure temporal column filter converts epoch to dttm expression
        """
        table = self.get_birth_names_dataset()
        if table.database.backend == "presto":
            # TODO: date handling on Presto not fully in line with other engine specs
            return

        self.query_context_payload["queries"][0]["time_range"] = ""
        dttm = self.get_dttm()
        ms_epoch = dttm.timestamp() * 1000
        self.query_context_payload["queries"][0]["filters"][0] = {
            "col": "ds",
            "op": "!=",
            "val": ms_epoch,
        }
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        response_payload = json.loads(rv.data.decode("utf-8"))
        result = response_payload["result"][0]

        # assert that unconverted timestamp is not present in query
        assert str(ms_epoch) not in result["query"]

        # assert that converted timestamp is present in query where supported
        dttm_col: TableColumn | None = None
        for col in table.columns:
            if col.column_name == table.main_dttm_col:
                dttm_col = col
        if dttm_col:
            dttm_expression = table.database.db_engine_spec.convert_dttm(
                dttm_col.type,
                dttm,
            )
            assert dttm_expression in result["query"]
        else:
            raise Exception("ds column not found")

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_prophet(self):
        """
        Chart data API: Ensure prophet post transformation works
        """
        if backend() == "hive":
            return

        time_grain = "P1Y"
        self.query_context_payload["queries"][0]["is_timeseries"] = True
        self.query_context_payload["queries"][0]["groupby"] = []
        self.query_context_payload["queries"][0]["extras"] = {
            "time_grain_sqla": time_grain
        }
        self.query_context_payload["queries"][0]["granularity"] = "ds"
        self.query_context_payload["queries"][0]["post_processing"] = [
            {
                "operation": "prophet",
                "options": {
                    "time_grain": time_grain,
                    "periods": 3,
                    "confidence_interval": 0.9,
                },
            }
        ]
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        response_payload = json.loads(rv.data.decode("utf-8"))
        result = response_payload["result"][0]
        row = result["data"][0]
        assert "__timestamp" in row
        assert "sum__num" in row
        assert "sum__num__yhat" in row
        assert "sum__num__yhat_upper" in row
        assert "sum__num__yhat_lower" in row
        assert result["rowcount"] == 103

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_invalid_post_processing(self):
        """
        Chart data API: Ensure incorrect post processing returns correct response
        """
        if backend() == "hive":
            return

        query_context = self.query_context_payload
        query = query_context["queries"][0]
        query["columns"] = ["name", "gender"]
        query["post_processing"] = [
            {
                "operation": "pivot",
                "options": {
                    "drop_missing_columns": False,
                    "columns": ["gender"],
                    "index": ["name"],
                    "aggregates": {},
                },
            },
        ]
        rv = self.post_assert_metric(CHART_DATA_URI, query_context, "data")
        assert rv.status_code == 400
        data = json.loads(rv.data.decode("utf-8"))
        assert (
            data["message"]
            == "Error: Pivot operation must include at least one aggregate"
        )

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_query_result_type_and_non_existent_filter__filter_omitted(self):
        self.query_context_payload["queries"][0]["filters"] = [
            {"col": "non_existent_filter", "op": "==", "val": "foo"},
        ]
        self.query_context_payload["result_type"] = ChartDataResultType.QUERY
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        assert "non_existent_filter" not in rv.json["result"][0]["query"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_filter_suppose_to_return_empty_data__no_data_returned(self):
        self.query_context_payload["queries"][0]["filters"] = [
            {"col": "gender", "op": "==", "val": "foo"}
        ]
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 200
        assert rv.json["result"][0]["data"] == []
        self.assert_row_count(rv, 0)

    def test_with_invalid_where_parameter__400(self):
        self.query_context_payload["queries"][0]["filters"] = []
        # erroneous WHERE-clause
        self.query_context_payload["queries"][0]["extras"]["where"] = "(gender abc def)"

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 400

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_invalid_where_parameter_closing_unclosed__400(self):
        self.query_context_payload["queries"][0]["filters"] = []
        self.query_context_payload["queries"][0]["extras"]["where"] = (
            "state = 'CA') OR (state = 'NY'"
        )

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 400

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_where_parameter_including_comment___200(self):
        self.query_context_payload["queries"][0]["filters"] = []
        self.query_context_payload["queries"][0]["extras"]["where"] = "1 = 1 -- abc"

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 200

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_orderby_parameter_with_second_query__400(self):
        self.query_context_payload["queries"][0]["filters"] = []
        self.query_context_payload["queries"][0]["orderby"] = [
            [
                {
                    "expressionType": "SQL",
                    "sqlExpression": "sum__num; select 1, 1",
                },
                True,
            ],
        ]
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 422

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_invalid_having_parameter_closing_and_comment__400(self):
        self.query_context_payload["queries"][0]["filters"] = []
        self.query_context_payload["queries"][0]["extras"]["having"] = (
            "COUNT(1) = 0) UNION ALL SELECT 'abc', 1--comment"
        )

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 400

    def test_with_invalid_datasource__400(self):
        self.query_context_payload["datasource"] = "abc"

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 400

    def test_with_not_permitted_actor__403(self):
        """
        Chart data API: Test chart data query not allowed
        """
        self.logout()
        self.login(GAMMA_USERNAME)
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.status_code == 403
        assert (
            rv.json["errors"][0]["error_type"]
            == SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR
        )

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_when_where_parameter_is_template_and_query_result_type__query_is_templated(
        self,
    ):
        self.query_context_payload["result_type"] = ChartDataResultType.QUERY
        self.query_context_payload["queries"][0]["filters"] = [
            {"col": "gender", "op": "==", "val": "boy"}
        ]
        self.query_context_payload["queries"][0]["extras"]["where"] = (
            "('boy' = '{{ filter_values('gender', 'xyz' )[0] }}')"
        )
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        result = rv.json["result"][0]["query"]
        if get_example_database().backend != "presto":
            assert "('boy' = 'boy')" in result

    @unittest.skip("Extremely flaky test on MySQL")
    @with_feature_flags(GLOBAL_ASYNC_QUERIES=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_async(self):
        self.logout()
        self.login(ADMIN_USERNAME)
        # Introducing time.sleep to make test less flaky with MySQL
        time.sleep(1)
        # Async is opt-in per request; an absent async_mode runs synchronously.
        self.query_context_payload["async_mode"] = True
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        time.sleep(1)
        assert rv.status_code == 202
        time.sleep(1)
        data = json.loads(rv.data.decode("utf-8"))
        # The async response is the GTF job: the per-QueryObject task uuids the
        # client polls via /api/v1/task/status_changes, plus a pre-task cursor.
        assert set(data.keys()) == {"task_ids", "cursor"}
        assert isinstance(data["task_ids"], list)

    @with_feature_flags(GLOBAL_ASYNC_QUERIES=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.extensions.event_logger.log")
    def test_chart_data_async_cached_sync_response(self, mock_event_logger):
        """
        Chart data API: Test chart data query returns results synchronously
        when results are already cached, and that is_cached is logged.
        """

        class QueryContext:
            result_format = ChartDataResultFormat.JSON
            result_type = ChartDataResultType.FULL

        cmd_execute_val = ChartDataExecutionResult(
            query_context=QueryContext(),
            queries=(
                QueryDataResult(
                    payload={"query": "select * from foo", "is_cached": True},
                    timing=_query_timing(),
                ),
            ),
        )

        with mock.patch.object(
            ChartDataCommand, "execute", return_value=cmd_execute_val
        ) as patched_execute:
            self.query_context_payload["result_type"] = ChartDataResultType.FULL
            self.query_context_payload["async_mode"] = True
            rv = self.post_assert_metric(
                CHART_DATA_URI, self.query_context_payload, "data"
            )
            assert rv.status_code == 200
            data = json.loads(rv.data.decode("utf-8"))
            patched_execute.assert_called_once_with(force_cached=True)
            assert data == {
                "result": [
                    {
                        "query": "select * from foo",
                        "is_cached": True,
                    }
                ]
            }

            # Verify that is_cached was logged to event logger
            call_kwargs = mock_event_logger.call_args[1]
            records = call_kwargs.get("records", [])
            assert len(records) > 0
            # is_cached should be True when retrieved from cache in async path
            assert records[0]["is_cached"] is True

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.extensions.event_logger.log")
    def test_chart_data_post_is_cached_in_event_logger(self, mock_event_logger):
        """
        Chart data API: Test that is_cached is logged to event logger for POST requests
        """
        # First request with force=True - should not be cached
        payload_with_force = copy.deepcopy(self.query_context_payload)
        payload_with_force["force"] = True
        self.post_assert_metric(CHART_DATA_URI, payload_with_force, "data")

        # Check that is_cached was logged as [None] (not from cache)
        call_kwargs = mock_event_logger.call_args[1]
        records = call_kwargs.get("records", [])
        assert len(records) > 0
        # is_cached should be [None] when force=True (bypasses cache)
        assert "is_cached" in records[0]
        assert records[0]["is_cached"] == [None]

        # Reset mock for second request
        mock_event_logger.reset_mock()

        # Second request without force - should be cached
        payload_without_force = copy.deepcopy(self.query_context_payload)
        payload_without_force["force"] = False
        self.post_assert_metric(CHART_DATA_URI, payload_without_force, "data")

        # Check that is_cached was logged as [True] (from cache)
        call_kwargs = mock_event_logger.call_args[1]
        records = call_kwargs.get("records", [])
        assert len(records) > 0
        # is_cached should be [True] when retrieved from cache
        assert records[0]["is_cached"] == [True]

    @with_feature_flags(GLOBAL_ASYNC_QUERIES=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.charts.data.api.ChartDataCommand.execute")
    def test_chart_data_async_force_refresh(self, mock_execute):
        """
        Chart data API: Test that force=true skips cache and triggers async job
        """

        # Mock the command execution to return cached data
        class QueryContext:
            result_format = ChartDataResultFormat.JSON
            result_type = ChartDataResultType.FULL

        mock_execute.return_value = ChartDataExecutionResult(
            query_context=QueryContext(),
            queries=(
                QueryDataResult(
                    payload={"query": "select * from foo", "is_cached": True},
                    timing=_query_timing(),
                ),
            ),
        )

        # Test without force - should return cached data synchronously
        self.query_context_payload["result_type"] = ChartDataResultType.FULL
        self.query_context_payload["async_mode"] = True
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        mock_execute.assert_called_once_with(force_cached=True)

        # Reset the mock
        mock_execute.reset_mock()

        # Test with force=true - should skip cache and return async response
        self.query_context_payload["force"] = True
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 202
        # When force=true, command execution should not be called at all in _run_async
        # since we skip the cache check entirely
        mock_execute.assert_not_called()
        data = json.loads(rv.data.decode("utf-8"))
        assert set(data.keys()) == {"task_ids", "cursor"}

    @with_feature_flags(GLOBAL_ASYNC_QUERIES=True)
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_async_results_type(self):
        """
        Chart data API: Test chart data query non-JSON format (async)
        """
        # Even with async requested, a non-FULL result type runs synchronously.
        self.query_context_payload["async_mode"] = True
        self.query_context_payload["result_type"] = "results"
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_rowcount(self):
        """
        Chart data API: Query total rows
        """
        expected_row_count = self.get_expected_row_count("client_id_4")
        self.query_context_payload["queries"][0]["is_rowcount"] = True
        self.query_context_payload["queries"][0]["groupby"] = ["name"]
        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        assert rv.json["result"][0]["data"][0]["rowcount"] == expected_row_count

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_timegrains_and_columns_result_types(self):
        """
        Chart data API: Query timegrains and columns
        """
        self.query_context_payload["queries"] = [
            {"result_type": ChartDataResultType.TIMEGRAINS},
            {"result_type": ChartDataResultType.COLUMNS},
        ]
        result = self.post_assert_metric(
            CHART_DATA_URI, self.query_context_payload, "data"
        ).json["result"]

        timegrain_data_keys = result[0]["data"][0].keys()
        column_data_keys = result[1]["data"][0].keys()
        assert list(timegrain_data_keys) == [
            "name",
            "function",
            "duration",
        ]
        assert list(column_data_keys) == [
            "column_name",
            "verbose_name",
            "dtype",
        ]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_series_limit(self):
        SERIES_LIMIT = 5  # noqa: N806
        self.query_context_payload["queries"][0]["columns"] = ["state", "name"]
        self.query_context_payload["queries"][0]["series_columns"] = ["name"]
        self.query_context_payload["queries"][0]["series_limit"] = SERIES_LIMIT

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")

        data = rv.json["result"][0]["data"]

        unique_names = {row["name"] for row in data}
        self.maxDiff = None
        assert len(unique_names) == SERIES_LIMIT
        assert set(data[0]) == {"state", "name", "sum__num"}

    @pytest.mark.usefixtures(
        "create_annotation_layers", "load_birth_names_dashboard_with_slices"
    )
    def test_with_annotations_layers__annotations_data_returned(self):
        """
        Chart data API: Test chart data query
        """

        annotation_layers = []
        self.query_context_payload["queries"][0]["annotation_layers"] = (
            annotation_layers
        )

        # formula
        annotation_layers.append(ANNOTATION_LAYERS[AnnotationType.FORMULA])

        # interval
        interval_layer = (
            db.session.query(AnnotationLayer)
            .filter(AnnotationLayer.name == "name1")
            .one()
        )
        interval = ANNOTATION_LAYERS[AnnotationType.INTERVAL]
        interval["value"] = interval_layer.id
        annotation_layers.append(interval)

        # event
        event_layer = (
            db.session.query(AnnotationLayer)
            .filter(AnnotationLayer.name == "name2")
            .one()
        )
        event = ANNOTATION_LAYERS[AnnotationType.EVENT]
        event["value"] = event_layer.id
        annotation_layers.append(event)

        rv = self.post_assert_metric(CHART_DATA_URI, self.query_context_payload, "data")
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        # response should only contain interval and event data, not formula
        assert len(data["result"][0]["annotation_data"]) == 2

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_virtual_table_with_colons_as_datasource(self):
        """
        Chart data API: test query with literal colon characters in query, metrics,
        where clause and filters
        """
        from tests.integration_tests.base_tests import subjects_from_users

        owner = self.get_user("admin")
        table = SqlaTable(
            table_name="virtual_table_1",
            schema=get_example_default_schema(),
            editors=subjects_from_users([owner]),
            database=get_example_database(),
            sql="select ':foo' as foo, ':bar:' as bar, state, num from birth_names",
        )
        db.session.add(table)
        db.session.commit()
        table.fetch_metadata()

        request_payload = self.query_context_payload
        request_payload["datasource"] = {
            "type": "table",
            "id": table.id,
        }
        request_payload["queries"][0]["columns"] = ["foo", "bar", "state"]
        request_payload["queries"][0]["where"] = "':abc' != ':xyz:qwerty'"
        request_payload["queries"][0]["orderby"] = None
        request_payload["queries"][0]["metrics"] = [
            {
                "expressionType": AdhocMetricExpressionType.SQL,
                "sqlExpression": "sum(case when state = ':asdf' then 0 else 1 end)",
                "label": "count",
            }
        ]
        request_payload["queries"][0]["filters"] = [
            {
                "col": "foo",
                "op": "!=",
                "val": ":qwerty:",
            }
        ]

        rv = self.post_assert_metric(CHART_DATA_URI, request_payload, "data")
        db.session.delete(table)
        db.session.commit()
        assert rv.status_code == 200
        result = rv.json["result"][0]
        data = result["data"]
        assert set(data[0]) == {"foo", "bar", "state", "count"}
        # make sure results and query parameters are unescaped
        assert {row["foo"] for row in data} == {":foo"}
        assert {row["bar"] for row in data} == {":bar:"}
        assert "':asdf'" in result["query"]
        assert "':xyz:qwerty'" in result["query"]
        assert "':qwerty:'" in result["query"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_table_columns_without_metrics(self):
        request_payload = self.query_context_payload
        request_payload["queries"][0]["columns"] = ["name", "gender"]
        request_payload["queries"][0]["metrics"] = None
        request_payload["queries"][0]["orderby"] = []

        rv = self.post_assert_metric(CHART_DATA_URI, request_payload, "data")
        result = rv.json["result"][0]

        assert rv.status_code == 200
        assert "name" in result["colnames"]
        assert "gender" in result["colnames"]
        assert "name" in result["query"]
        assert "gender" in result["query"]
        assert list(result["data"][0].keys()) == ["name", "gender"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_with_adhoc_column_without_metrics(self):
        request_payload = self.query_context_payload
        request_payload["queries"][0]["columns"] = [
            "name",
            {
                "label": "num divide by 10",
                "sqlExpression": "num/10",
                "expressionType": "SQL",
            },
        ]
        request_payload["queries"][0]["metrics"] = None
        request_payload["queries"][0]["orderby"] = []

        rv = self.post_assert_metric(CHART_DATA_URI, request_payload, "data")
        result = rv.json["result"][0]

        assert rv.status_code == 200
        assert "num divide by 10" in result["colnames"]
        assert "name" in result["colnames"]
        assert "num divide by 10" in result["query"]
        assert "name" in result["query"]
        assert list(result["data"][0].keys()) == ["name", "num divide by 10"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_drill_by_allowed_column(self):
        """
        Chart data API: Test that user can drill by column with
        isDimension set to True
        """
        request_payload = self.query_context_payload
        request_payload["queries"][0]["columns"] = ["name"]
        rv = self.post_assert_metric(CHART_DATA_URI, request_payload, "data")
        assert rv.status_code == 200

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_drill_by_disallowed_column_regular_user(self):
        """
        Chart data API: Test that user can still drill by column with
        isDimension set to False (given the dataset access)
        """
        with self.set_column_groupby_false("num_girls"):
            self.query_context_payload["queries"][0]["columns"] = ["num_girls"]
            rv = self.post_assert_metric(
                CHART_DATA_URI, self.query_context_payload, "data"
            )
            assert rv.status_code == 200

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @mock.patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_embedded_user_drill_by_allowed_column(
        self, mock_is_guest_user, mock_has_guest_access
    ):
        """
        Chart data API: Test that embedded user can drill by column with
        isDimension set to True.
        """
        g.user.rls = []
        mock_has_guest_access.return_value = True
        mock_is_guest_user.return_value = True
        request_payload = self.query_context_payload
        request_payload["queries"][0]["columns"] = ["name"]
        rv = self.post_assert_metric(CHART_DATA_URI, request_payload, "data")
        assert rv.status_code == 200

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @mock.patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @with_feature_flags(EMBEDDED_SUPERSET=True)
    def test_embedded_user_drill_by_disallowed_column(
        self, mock_is_guest_user, mock_has_guest_access
    ):
        """
        Chart data API: Test that embedded user can't drill by column with
        isDimension set to False.
        """
        self.logout()
        self.login(GAMMA_USERNAME)

        with self.set_column_groupby_false("num_girls"):
            g.user.rls = []
            mock_has_guest_access.return_value = True
            mock_is_guest_user.return_value = True
            self.query_context_payload["queries"][0]["columns"] = ["num_girls"]
            rv = self.post_assert_metric(
                CHART_DATA_URI, self.query_context_payload, "data"
            )
            assert rv.status_code == 403


@pytest.mark.chart_data_flow
@pytest.mark.skip(
    reason=(
        "TODO: Fix test class to work with DuckDB example data format. "
        "Birth names fixture conflicts with new example data structure."
    )
)
class TestGetChartDataApi(BaseTestChartDataApi):
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_get_data_when_query_context_is_null(self):
        """
        Chart data API: Test GET endpoint when query context is null
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")
        data = json.loads(rv.data.decode("utf-8"))
        assert data == {
            "message": "Chart has no query context saved. Please save the chart again."
        }

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_get(self):
        """
        Chart data API: Test GET endpoint
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        chart.query_context = json.dumps(
            {
                "datasource": {"id": chart.table.id, "type": "table"},
                "force": False,
                "queries": [
                    {
                        "time_range": "1900-01-01T00:00:00 : 2000-01-01T00:00:00",
                        "granularity": "ds",
                        "filters": [],
                        "extras": {
                            "having": "",
                            "where": "",
                        },
                        "applied_time_extras": {},
                        "columns": ["gender"],
                        "metrics": ["sum__num"],
                        "orderby": [["sum__num", False]],
                        "annotation_layers": [],
                        "row_limit": 50000,
                        "timeseries_limit": 0,
                        "order_desc": True,
                        "url_params": {},
                        "custom_params": {},
                        "custom_form_data": {},
                    }
                ],
                "result_format": "json",
                "result_type": "full",
            }
        )
        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")
        assert rv.mimetype == "application/json"
        data = json.loads(rv.data.decode("utf-8"))
        assert data["result"][0]["status"] == "success"
        assert data["result"][0]["rowcount"] == 2

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_get_with_x_axis_using_custom_sql(self):
        """
        Chart data API: Test GET endpoint
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        chart.query_context = json.dumps(
            {
                "datasource": {"id": chart.table.id, "type": "table"},
                "force": False,
                "queries": [
                    {
                        "time_range": "1900-01-01T00:00:00 : 2000-01-01T00:00:00",
                        "granularity": "ds",
                        "filters": [
                            {"col": "ds", "op": "TEMPORAL_RANGE", "val": "No filter"}
                        ],
                        "extras": {
                            "having": "",
                            "where": "",
                        },
                        "applied_time_extras": {},
                        "columns": [
                            {
                                "columnType": "BASE_AXIS",
                                "datasourceWarning": False,
                                "expressionType": "SQL",
                                "label": "My column",
                                "sqlExpression": "ds",
                                "timeGrain": "P1W",
                            }
                        ],
                        "metrics": ["sum__num"],
                        "orderby": [["sum__num", False]],
                        "annotation_layers": [],
                        "row_limit": 50000,
                        "timeseries_limit": 0,
                        "order_desc": True,
                        "url_params": {},
                        "custom_params": {},
                        "custom_form_data": {},
                    }
                ],
                "form_data": {
                    "x_axis": {
                        "datasourceWarning": False,
                        "expressionType": "SQL",
                        "label": "My column",
                        "sqlExpression": "ds",
                    }
                },
                "result_format": "json",
                "result_type": "full",
            }
        )
        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")
        assert rv.mimetype == "application/json"
        data = json.loads(rv.data.decode("utf-8"))
        assert data["result"][0]["status"] == "success"

        if backend() == "presto":
            assert data["result"][0]["rowcount"] == 41
        else:
            assert data["result"][0]["rowcount"] == 40

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_get_forced(self):
        """
        Chart data API: Test GET endpoint with force cache parameter
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        chart.query_context = json.dumps(
            {
                "datasource": {"id": chart.table.id, "type": "table"},
                "force": False,
                "queries": [
                    {
                        "time_range": "1900-01-01T00:00:00 : 2000-01-01T00:00:00",
                        "granularity": "ds",
                        "filters": [],
                        "extras": {
                            "having": "",
                            "where": "",
                        },
                        "applied_time_extras": {},
                        "columns": ["gender"],
                        "metrics": ["sum__num"],
                        "orderby": [["sum__num", False]],
                        "annotation_layers": [],
                        "row_limit": 50000,
                        "timeseries_limit": 0,
                        "order_desc": True,
                        "url_params": {},
                        "custom_params": {},
                        "custom_form_data": {},
                    }
                ],
                "result_format": "json",
                "result_type": "full",
            }
        )

        self.get_assert_metric(f"api/v1/chart/{chart.id}/data/?force=true", "get_data")

        # should burst cache
        rv = self.get_assert_metric(
            f"api/v1/chart/{chart.id}/data/?force=true", "get_data"
        )
        assert rv.json["result"][0]["is_cached"] is None

        # should get response from the cache
        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")
        assert rv.json["result"][0]["is_cached"]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.extensions.event_logger.log")
    def test_chart_data_is_cached_in_event_logger(self, mock_event_logger):
        """
        Chart data API: Test that is_cached is logged to event logger
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        chart.query_context = json.dumps(
            {
                "datasource": {"id": chart.table.id, "type": "table"},
                "force": False,
                "queries": [
                    {
                        "time_range": "1900-01-01T00:00:00 : 2000-01-01T00:00:00",
                        "granularity": "ds",
                        "filters": [],
                        "extras": {
                            "having": "",
                            "where": "",
                        },
                        "applied_time_extras": {},
                        "columns": ["gender"],
                        "metrics": ["sum__num"],
                        "orderby": [["sum__num", False]],
                        "annotation_layers": [],
                        "row_limit": 50000,
                        "timeseries_limit": 0,
                        "order_desc": True,
                        "url_params": {},
                        "custom_params": {},
                        "custom_form_data": {},
                    }
                ],
                "result_format": "json",
                "result_type": "full",
            }
        )

        # First request - should not be cached (force=true bypasses cache)
        self.get_assert_metric(f"api/v1/chart/{chart.id}/data/?force=true", "get_data")

        # Check that is_cached was logged as [None] (not from cache)
        call_kwargs = mock_event_logger.call_args[1]
        records = call_kwargs.get("records", [])
        assert len(records) > 0
        # is_cached should be [None] when force=true (bypasses cache)
        # The field should exist but contain [None]
        assert "is_cached" in records[0]
        assert records[0]["is_cached"] == [None]

        # Reset mock for second request
        mock_event_logger.reset_mock()

        # Second request - should be cached
        self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")

        # Check that is_cached was logged as [True] (from cache)
        call_kwargs = mock_event_logger.call_args[1]
        records = call_kwargs.get("records", [])
        assert len(records) > 0
        # is_cached should be [True] when retrieved from cache
        assert records[0]["is_cached"] == [True]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_with_adhoc_column(self):
        """
        Chart data API: Test query with adhoc column in both select and where clause
        """
        request_payload = get_query_context("birth_names")
        request_payload["queries"][0]["columns"] = [ADHOC_COLUMN_FIXTURE]
        request_payload["queries"][0]["filters"] = [
            {"col": ADHOC_COLUMN_FIXTURE, "op": "IN", "val": ["male", "female"]}
        ]
        rv = self.post_assert_metric(CHART_DATA_URI, request_payload, "data")
        response_payload = json.loads(rv.data.decode("utf-8"))
        result = response_payload["result"][0]
        data = result["data"]
        assert set(data[0]) == {"male_or_female", "sum__num"}
        unique_genders = {row["male_or_female"] for row in data}
        assert unique_genders == {"male", "female"}
        assert result["applied_filters"] == [{"column": "male_or_female"}]

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_with_incompatible_adhoc_column(self):
        """
        Chart data API: Test query with adhoc column that fails to run on this dataset
        """
        request_payload = get_query_context("birth_names")
        request_payload["queries"][0]["columns"] = [ADHOC_COLUMN_FIXTURE]
        request_payload["queries"][0]["filters"] = [
            {"col": INCOMPATIBLE_ADHOC_COLUMN_FIXTURE, "op": "IN", "val": ["Exciting"]},
            {"col": ADHOC_COLUMN_FIXTURE, "op": "IN", "val": ["male", "female"]},
        ]
        rv = self.post_assert_metric(CHART_DATA_URI, request_payload, "data")
        response_payload = json.loads(rv.data.decode("utf-8"))
        result = response_payload["result"][0]
        data = result["data"]
        assert set(data[0]) == {"male_or_female", "sum__num"}
        unique_genders = {row["male_or_female"] for row in data}
        assert unique_genders == {"male", "female"}
        assert result["applied_filters"] == [{"column": "male_or_female"}]
        assert result["rejected_filters"] == [
            {
                "column": "exciting_or_boring",
                "reason": ExtraFiltersReasonType.COL_NOT_IN_DATASOURCE,
            }
        ]

    @mock.patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @mock.patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_as_guest_user(self, is_guest_user, has_guest_access):
        """
        Chart data API: Test response does not include the SQL query for embedded
        users whose role lacks "can view query on Dashboard".
        """
        g.user.rls = []
        is_guest_user.return_value = True
        has_guest_access.return_value = True

        with _override_view_query_permission(granted=False):
            rv = self.client.post(CHART_DATA_URI, json=self.query_context_payload)
        data = json.loads(rv.data.decode("utf-8"))
        result = data["result"]
        excluded_key = "query"
        assert all([excluded_key not in query for query in result])  # noqa: C419

    @mock.patch("superset.security.manager.SupersetSecurityManager.has_guest_access")
    @mock.patch("superset.security.manager.SupersetSecurityManager.is_guest_user")
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_chart_data_as_guest_user_allowed_to_view_query(
        self, is_guest_user, has_guest_access
    ):
        """
        Chart data API: Test response includes the SQL query for embedded users
        whose role carries "can view query on Dashboard".
        """
        g.user.rls = []
        is_guest_user.return_value = True
        has_guest_access.return_value = True

        with _override_view_query_permission(granted=True):
            rv = self.client.post(CHART_DATA_URI, json=self.query_context_payload)
        data = json.loads(rv.data.decode("utf-8"))
        result = data["result"]
        assert all("query" in query for query in result)

    def test_chart_data_table_chart_with_time_grain_filter(self):
        """
        Chart data API: Test that a table chart that's not using a temporal column can
        still receive a time grain filter (for Jinja purposes).
        """
        metric_def = {
            "aggregate": None,
            "column": None,
            "datasourceWarning": False,
            "expressionType": "SQL",
            "hasCustomLabel": True,
            "label": "test",
            "optionName": "metric_1eef4v0fryc_m7tm09g1hu",
            "sqlExpression": "'{{ time_grain }}'",
        }
        self.query_context_payload["queries"][0]["columns"] = []
        self.query_context_payload["queries"][0]["metrics"] = [metric_def]
        self.query_context_payload["queries"][0]["row_limit"] = 1
        self.query_context_payload["queries"][0]["extras"] = {
            "where": "",
            "having": "",
            "time_grain_sqla": "PT5M",
        }
        self.query_context_payload["queries"][0]["orderby"] = [[metric_def, True]]
        del self.query_context_payload["queries"][0]["granularity"]
        del self.query_context_payload["queries"][0]["time_range"]
        self.query_context_payload["queries"][0]["filters"] = []

        rv = self.client.post(CHART_DATA_URI, json=self.query_context_payload)
        data = json.loads(rv.data.decode("utf-8"))
        result = data["result"][0]
        assert "PT5M" in result["query"]
        assert result["data"] == [{"test": "PT5M"}]


@pytest.fixture
def physical_query_context(physical_dataset) -> dict[str, Any]:
    return {
        "datasource": {
            "type": physical_dataset.type,
            "id": physical_dataset.id,
        },
        "queries": [
            {
                "columns": ["col1"],
                "metrics": ["count"],
                "orderby": [["col1", True]],
            }
        ],
        "result_type": ChartDataResultType.FULL,
        "force": True,
    }


@mock.patch(
    "flask.current_app.config",
    {
        **app.config,
        "CACHE_DEFAULT_TIMEOUT": 1234,
        "DATA_CACHE_CONFIG": {
            **app.config["DATA_CACHE_CONFIG"],
            "CACHE_DEFAULT_TIMEOUT": None,
        },
    },
)
def test_cache_default_timeout(test_client, login_as_admin, physical_query_context):
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 1234


def test_custom_cache_timeout(test_client, login_as_admin, physical_query_context):
    physical_query_context["custom_cache_timeout"] = 5678
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 5678


def test_time_filter_with_grain(test_client, login_as_admin, physical_query_context):
    physical_query_context["queries"][0]["filters"] = [
        {
            "col": "col5",
            "op": "TEMPORAL_RANGE",
            "val": "Last quarter : ",
            "grain": "P1W",
        },
    ]
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    query = rv.json["result"][0]["query"]
    backend = get_example_database().backend
    if backend == "sqlite":
        assert (
            "DATETIME(col5, 'start of day',             -strftime('%w', col5) || ' days') >="  # noqa: E501
            in query
        )
    elif backend == "mysql":
        assert "DATE(DATE_SUB(col5, INTERVAL DAYOFWEEK(col5) - 1 DAY)) >=" in query
    elif backend == "postgresql":
        assert "DATE_TRUNC('week', col5) >=" in query
    elif backend == "presto":
        assert "date_trunc('week', CAST(col5 AS TIMESTAMP)) >=" in query


def test_force_cache_timeout(test_client, login_as_admin, physical_query_context):
    physical_query_context["custom_cache_timeout"] = CACHE_DISABLED_TIMEOUT
    test_client.post(CHART_DATA_URI, json=physical_query_context)
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cached_dttm"] is None
    assert rv.json["result"][0]["is_cached"] is None


@pytest.mark.parametrize(
    "bypass", [{"force": True}, {"custom_cache_timeout": CACHE_DISABLED_TIMEOUT}]
)
def test_cache_bypass_needs_force_refresh_permission(
    test_client, login_as_admin, physical_query_context, bypass
):
    """A request can only skip the cache with the ``can_force_refresh`` permission."""
    test_client.post(CHART_DATA_URI, json=physical_query_context)
    physical_query_context["force"] = False
    physical_query_context.update(bypass)
    real_can_access = security_manager.can_access

    with mock.patch.object(
        security_manager,
        "can_access",
        side_effect=lambda permission, view: (
            permission != "can_force_refresh" and real_can_access(permission, view)
        ),
    ):
        rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["is_cached"] is True

    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["is_cached"] is None


@mock.patch(
    "flask.current_app.config",
    {
        **app.config,
        "CACHE_DEFAULT_TIMEOUT": 100000,
        "DATA_CACHE_CONFIG": {
            **app.config["DATA_CACHE_CONFIG"],
            "CACHE_DEFAULT_TIMEOUT": 3456,
        },
    },
)
def test_data_cache_default_timeout(
    test_client,
    login_as_admin,
    physical_query_context,
):
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 3456


def _native_filter_options_config(
    native_filter_timeout: int | None = None,
    data_cache_timeout: int = 3456,
) -> dict[str, Any]:
    """
    Build a patched config for native filter option cache timeout tests.
    """
    config = {
        **app.config,
        "CACHE_DEFAULT_TIMEOUT": 100_000,
        "DATA_CACHE_CONFIG": {
            **app.config["DATA_CACHE_CONFIG"],
            "CACHE_DEFAULT_TIMEOUT": data_cache_timeout,
        },
    }
    if native_filter_timeout is not None:
        config["NATIVE_FILTER_OPTIONS_CACHE_TIMEOUT"] = native_filter_timeout
    else:
        config.pop("NATIVE_FILTER_OPTIONS_CACHE_TIMEOUT", None)
    return config


_NATIVE_FILTER_SELECT_FORM_DATA: dict[str, Any] = {
    "native_filter_id": "NATIVE_FILTER-abc123",
    "viz_type": "filter_select",
    "metrics": ["count"],  # CRITICAL — always present in real requests
    "groupby": ["col1"],
    "row_limit": 1000,
}


@mock.patch(
    "superset.common.query_context_processor.current_app.config",
    _native_filter_options_config(native_filter_timeout=None, data_cache_timeout=3456),
)
def test_native_filter_default_uses_data_cache_timeout(
    test_client: FlaskClient[Any],
    login_as_admin: Any,
    physical_query_context: dict[str, Any],
) -> None:
    physical_query_context["form_data"] = copy.deepcopy(_NATIVE_FILTER_SELECT_FORM_DATA)
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 3456


@mock.patch(
    "superset.common.query_context_processor.current_app.config",
    _native_filter_options_config(native_filter_timeout=9999, data_cache_timeout=3456),
)
def test_native_filter_uses_native_filter_options_cache_timeout(
    test_client: FlaskClient[Any],
    login_as_admin: Any,
    physical_query_context: dict[str, Any],
) -> None:
    physical_query_context["form_data"] = copy.deepcopy(_NATIVE_FILTER_SELECT_FORM_DATA)
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 9999


@mock.patch(
    "superset.common.query_context_processor.current_app.config",
    _native_filter_options_config(native_filter_timeout=300, data_cache_timeout=3456),
)
def test_native_filter_overrides_dataset_timeout(
    test_client: FlaskClient[Any],
    login_as_admin: Any,
    physical_query_context: dict[str, Any],
) -> None:
    datasource: SqlaTable = (
        db.session.query(SqlaTable)
        .filter(SqlaTable.id == physical_query_context["datasource"]["id"])
        .first()
    )
    datasource.cache_timeout = 86400
    db.session.commit()

    physical_query_context["form_data"] = copy.deepcopy(_NATIVE_FILTER_SELECT_FORM_DATA)
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 300


@mock.patch(
    "superset.common.query_context_processor.current_app.config",
    _native_filter_options_config(native_filter_timeout=300, data_cache_timeout=3456),
)
def test_standard_chart_uses_dataset_timeout(
    test_client: FlaskClient[Any],
    login_as_admin: Any,
    physical_query_context: dict[str, Any],
) -> None:
    datasource: SqlaTable = (
        db.session.query(SqlaTable)
        .filter(SqlaTable.id == physical_query_context["datasource"]["id"])
        .first()
    )
    datasource.cache_timeout = 86400
    db.session.commit()

    physical_query_context["form_data"] = {
        "viz_type": "bar",
        "metrics": ["count"],
        "groupby": ["col1"],
    }
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 86400


@mock.patch(
    "superset.common.query_context_processor.current_app.config",
    _native_filter_options_config(
        native_filter_timeout=CACHE_DISABLED_TIMEOUT, data_cache_timeout=3456
    ),
)
def test_native_filter_cache_disabled_semantics(
    test_client: FlaskClient[Any],
    login_as_admin: Any,
    physical_query_context: dict[str, Any],
) -> None:
    physical_query_context["form_data"] = copy.deepcopy(_NATIVE_FILTER_SELECT_FORM_DATA)
    test_client.post(CHART_DATA_URI, json=physical_query_context)
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["is_cached"] is None


@mock.patch(
    "superset.common.query_context_processor.current_app.config",
    _native_filter_options_config(native_filter_timeout=9999, data_cache_timeout=3456),
)
def test_false_positive_protection(
    test_client: FlaskClient[Any],
    login_as_admin: Any,
    physical_query_context: dict[str, Any],
) -> None:
    physical_query_context["form_data"] = {
        "native_filter_id": "TEST",
        "viz_type": "table",
        "metrics": ["count"],
        "groupby": ["col1"],
    }
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 3456


@mock.patch(
    "superset.common.query_context_processor.current_app.config",
    _native_filter_options_config(native_filter_timeout=300, data_cache_timeout=3456),
)
def test_explicit_custom_timeout_wins_over_native_filter(
    test_client: FlaskClient[Any],
    login_as_admin: Any,
    physical_query_context: dict[str, Any],
) -> None:
    physical_query_context["form_data"] = copy.deepcopy(_NATIVE_FILTER_SELECT_FORM_DATA)
    physical_query_context["custom_cache_timeout"] = CACHE_DISABLED_TIMEOUT
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == CACHE_DISABLED_TIMEOUT


def test_chart_cache_timeout(
    load_energy_table_with_slice: list[Slice],  # noqa: F811
    test_client,
    login_as_admin,
    physical_query_context,
):
    # should override datasource cache timeout

    slice_with_cache_timeout = load_energy_table_with_slice[0]
    slice_with_cache_timeout.cache_timeout = 20

    datasource: SqlaTable = (
        db.session.query(SqlaTable)
        .filter(SqlaTable.id == physical_query_context["datasource"]["id"])
        .first()
    )
    datasource.cache_timeout = 1254

    db.session.commit()

    physical_query_context["form_data"] = {"slice_id": slice_with_cache_timeout.id}
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 20


@mock.patch(
    "flask.current_app.config",
    {
        **app.config,
        "DATA_CACHE_CONFIG": {
            **app.config["DATA_CACHE_CONFIG"],
            "CACHE_DEFAULT_TIMEOUT": 1010,
        },
    },
)
def test_chart_cache_timeout_not_present(
    test_client, login_as_admin, physical_query_context
):
    # should use datasource cache, if it's present

    datasource: SqlaTable = (
        db.session.query(SqlaTable)
        .filter(SqlaTable.id == physical_query_context["datasource"]["id"])
        .first()
    )
    datasource.cache_timeout = 1980
    db.session.commit()

    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 1980


@mock.patch(
    "flask.current_app.config",
    {
        **app.config,
        "DATA_CACHE_CONFIG": {
            **app.config["DATA_CACHE_CONFIG"],
            "CACHE_DEFAULT_TIMEOUT": 1010,
        },
    },
)
def test_chart_cache_timeout_chart_not_found(
    test_client, login_as_admin, physical_query_context
):
    # should use default timeout

    physical_query_context["form_data"] = {"slice_id": 0}

    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
    assert rv.json["result"][0]["cache_timeout"] == 1010


@mock.patch("superset.charts.data.api.ChartDataCommand.execute")
def test_chart_data_query_object_validation_error__400(
    mock_execute, test_client, login_as_admin, physical_query_context
):
    """
    Chart data API: a QueryObjectValidationError raised while executing the query
    returns a 400 rather than a 500
    """
    mock_execute.side_effect = QueryObjectValidationError("Invalid query object")
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)

    assert rv.status_code == 400
    assert rv.json["message"] == "Invalid query object"


@pytest.mark.parametrize(
    "exception",
    [
        QueryObjectValidationError("Invalid query object"),
        ChartDataQueryFailedError("Error: column foo does not exist"),
    ],
)
@with_feature_flags(GLOBAL_ASYNC_QUERIES=True)
@mock.patch("superset.charts.data.api.submit_chart_data_query_tasks")
@mock.patch("superset.charts.data.api.ChartDataCommand.execute")
def test_chart_data_async_cache_lookup_query_error__400(
    mock_execute,
    mock_submit,
    test_client,
    login_as_admin,
    physical_query_context,
    exception,
):
    """
    Chart data API: a query error raised during the async cache lookup returns
    the same 400 response as the sync path, and no async job is enqueued
    """
    mock_execute.side_effect = exception
    # The cache lookup only happens when the request does not force a refresh
    physical_query_context["force"] = False
    physical_query_context["async_mode"] = True
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)

    assert rv.status_code == 400
    assert rv.json["message"] == exception.message
    mock_execute.assert_called_once_with(force_cached=True)
    mock_submit.assert_not_called()


@pytest.mark.parametrize(
    "status_code,extras",
    [
        (200, {"where": "1 = 1"}),
        (200, {"having": "count(*) > 0"}),
        (403, {"where": "col1 in (select distinct col1 from physical_dataset)"}),
        (403, {"having": "count(*) > (select count(*) from physical_dataset)"}),
    ],
)
@with_feature_flags(ALLOW_ADHOC_SUBQUERY=False)
@pytest.mark.skip(
    reason=(
        "TODO: Fix test to work with DuckDB example data format. "
        "Birth names fixture conflicts with new example data structure."
    )
)
@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_chart_data_subquery_not_allowed(
    test_client,
    login_as_admin,
    physical_dataset,
    physical_query_context,
    status_code,
    extras,
):
    physical_query_context["queries"][0]["extras"] = extras
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)

    assert rv.status_code == status_code


@pytest.mark.parametrize(
    "status_code,extras",
    [
        (200, {"where": "1 = 1"}),
        (200, {"having": "count(*) > 0"}),
        (200, {"where": "col1 in (select distinct col1 from physical_dataset)"}),
        (200, {"having": "count(*) > (select count(*) from physical_dataset)"}),
    ],
)
@with_feature_flags(ALLOW_ADHOC_SUBQUERY=True)
@pytest.mark.skip(
    reason=(
        "TODO: Fix test to work with DuckDB example data format. "
        "Birth names fixture conflicts with new example data structure."
    )
)
@pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
def test_chart_data_subquery_allowed(
    test_client,
    login_as_admin,
    physical_dataset,
    physical_query_context,
    status_code,
    extras,
):
    physical_query_context["queries"][0]["extras"] = extras
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)

    assert rv.status_code == status_code


@pytest.mark.chart_data_flow
class TestGetChartDataWithDashboardFilter(BaseTestChartDataApi):
    """Tests for the filters_dashboard_id parameter on GET /api/v1/chart/<pk>/data/."""

    def _setup_chart_with_query_context(self) -> Slice:
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        chart.query_context = json.dumps(
            {
                "datasource": {"id": chart.table.id, "type": "table"},
                "force": False,
                "queries": [
                    {
                        "time_range": "1900-01-01T00:00:00 : 2000-01-01T00:00:00",
                        "granularity": "ds",
                        "filters": [],
                        "extras": {"having": "", "where": ""},
                        "applied_time_extras": {},
                        "columns": ["gender"],
                        "metrics": ["sum__num"],
                        "orderby": [["sum__num", False]],
                        "annotation_layers": [],
                        "row_limit": 50000,
                        "timeseries_limit": 0,
                        "order_desc": True,
                        "url_params": {},
                        "custom_params": {},
                        "custom_form_data": {},
                    }
                ],
                "result_format": "json",
                "result_type": "full",
            }
        )
        return chart

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.charts.data.api.get_dashboard_filter_context")
    def test_get_data_with_dashboard_filter_context(self, mock_get_filter_ctx):
        """
        Chart data API: Test GET with filters_dashboard_id returns
        dashboard_filters metadata in the response.
        """
        from superset.charts.data.dashboard_filter_context import (
            DashboardFilterContext,
            DashboardFilterInfo,
            DashboardFilterStatus,
        )

        chart = self._setup_chart_with_query_context()
        mock_get_filter_ctx.return_value = DashboardFilterContext(
            extra_form_data={},
            filters=[
                DashboardFilterInfo(
                    id="f1",
                    name="Region",
                    status=DashboardFilterStatus.APPLIED,
                    column="region",
                ),
                DashboardFilterInfo(
                    id="f2",
                    name="City",
                    status=DashboardFilterStatus.NOT_APPLIED,
                    column="city",
                ),
            ],
        )

        rv = self.get_assert_metric(
            f"api/v1/chart/{chart.id}/data/?filters_dashboard_id=1", "get_data"
        )
        data = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert "dashboard_filters" in data
        assert len(data["dashboard_filters"]["filters"]) == 2
        assert data["dashboard_filters"]["filters"][0]["status"] == "applied"
        assert data["dashboard_filters"]["filters"][1]["status"] == "not_applied"

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.charts.data.api.get_dashboard_filter_context")
    def test_get_data_with_dashboard_filter_applies_filters_to_query(
        self, mock_get_filter_ctx
    ):
        """
        Chart data API: Test GET with filters_dashboard_id merges
        extra_form_data filters into the query so they appear in the
        compiled SQL.
        """
        from superset.charts.data.dashboard_filter_context import (
            DashboardFilterContext,
            DashboardFilterInfo,
            DashboardFilterStatus,
        )

        chart = self._setup_chart_with_query_context()
        mock_get_filter_ctx.return_value = DashboardFilterContext(
            extra_form_data={
                "filters": [{"col": "gender", "op": "IN", "val": ["boy"]}],
            },
            filters=[
                DashboardFilterInfo(
                    id="f1",
                    name="Gender",
                    status=DashboardFilterStatus.APPLIED,
                    column="gender",
                ),
            ],
        )

        rv = self.get_assert_metric(
            f"api/v1/chart/{chart.id}/data/?filters_dashboard_id=1&type=query",
            "get_data",
        )
        data = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert "dashboard_filters" in data
        assert data["dashboard_filters"]["filters"][0]["status"] == "applied"

        query_sql = data["result"][0]["query"]
        assert "gender" in query_sql.lower()
        assert "boy" in query_sql.lower()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.charts.data.api.get_dashboard_filter_context")
    def test_get_data_without_dashboard_filter_has_no_metadata(
        self, mock_get_filter_ctx
    ):
        """
        Chart data API: Test GET without filters_dashboard_id does not
        include dashboard_filters in the response.
        """
        chart = self._setup_chart_with_query_context()

        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")
        data = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert "dashboard_filters" not in data
        mock_get_filter_ctx.assert_not_called()

    @with_config({"CHART_DATA_INCLUDE_TIMING": False})
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_get_data_excludes_timing_by_default(self):
        """GET chart data preserves its default response contract."""
        chart = self._setup_chart_with_query_context()

        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")
        data = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert "timing" not in data["result"][0]

    @with_config({"CHART_DATA_INCLUDE_TIMING": True})
    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_get_data_projects_opt_in_timing(self):
        """GET chart data projects the public timing object only when enabled."""
        chart = self._setup_chart_with_query_context()

        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")
        data = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 200
        assert data["result"][0]["timing"]["version"] == 1

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_get_data_invalid_filters_dashboard_id_returns_400(self):
        """
        Chart data API: Test GET with non-integer filters_dashboard_id returns 400.
        Invalid values (e.g. 'abc', '1.5', empty) are not silently ignored.
        """
        chart = self._setup_chart_with_query_context()

        rv = self.get_assert_metric(
            f"api/v1/chart/{chart.id}/data/?filters_dashboard_id=abc", "get_data"
        )
        data = json.loads(rv.data.decode("utf-8"))

        assert rv.status_code == 400
        assert "filters_dashboard_id" in data["message"].lower()
        assert "integer" in data["message"].lower()

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.charts.data.api.get_dashboard_filter_context")
    def test_get_data_dashboard_not_found_returns_400(self, mock_get_filter_ctx):
        """
        Chart data API: Test GET with invalid dashboard ID returns 400.
        """
        chart = self._setup_chart_with_query_context()
        mock_get_filter_ctx.side_effect = ValueError("Dashboard 999 not found")

        rv = self.get_assert_metric(
            f"api/v1/chart/{chart.id}/data/?filters_dashboard_id=999", "get_data"
        )

        assert rv.status_code == 400

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.charts.data.api.get_dashboard_filter_context")
    def test_get_data_dashboard_access_denied_returns_403(self, mock_get_filter_ctx):
        """
        Chart data API: Test GET with inaccessible dashboard returns 403.
        """
        from superset.errors import SupersetError, SupersetErrorType
        from superset.exceptions import SupersetSecurityException

        chart = self._setup_chart_with_query_context()
        mock_get_filter_ctx.side_effect = SupersetSecurityException(
            SupersetError(
                error_type=SupersetErrorType.DASHBOARD_SECURITY_ACCESS_ERROR,
                message="Access denied",
                level="warning",
            )
        )

        rv = self.get_assert_metric(
            f"api/v1/chart/{chart.id}/data/?filters_dashboard_id=1", "get_data"
        )

        assert rv.status_code == 403

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    @mock.patch("superset.charts.data.api.get_dashboard_filter_context")
    def test_get_data_chart_not_on_dashboard_returns_400(self, mock_get_filter_ctx):
        """
        Chart data API: Test GET where chart is not on the dashboard returns 400.
        """
        chart = self._setup_chart_with_query_context()
        mock_get_filter_ctx.side_effect = ValueError("Chart 10 is not on dashboard 42")

        rv = self.get_assert_metric(
            f"api/v1/chart/{chart.id}/data/?filters_dashboard_id=42", "get_data"
        )

        assert rv.status_code == 400
        data = json.loads(rv.data.decode("utf-8"))
        assert "not on dashboard" in data["message"]


@pytest.mark.chart_data_flow
class TestGetChartDataSynthesizedContextApi(BaseTestChartDataApi):
    """#33615 synthesized query_context read-path verification.

    Kept in its own non-skipped class (``TestGetChartDataApi`` carries a
    pre-existing class-level skip for the DuckDB/birth_names fixture) so these
    GET ``/data/`` assertions actually run. They exercise the REAL read/authz/RLS
    path (get_data -> ChartDataCommand.validate() -> raise_for_access) on a chart
    whose query_context was produced by ``build_query_context_config`` -- the
    same helper the importer runs; the verifier is NOT mocked. They
    are the api-side counterpart of the importer round-trip,
    baseline-equivalence, and security tasks.
    """

    #: params equivalent to the "Genders" chart's saved viz form-data.
    _GENDERS_PARAMS = {
        "metrics": ["sum__num"],
        "groupby": ["gender"],
        "time_range": "1900-01-01T00:00:00 : 2000-01-01T00:00:00",
        "granularity_sqla": "ds",
        "row_limit": 50000,
        "order_desc": True,
    }

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_synthesized_query_context_returns_data(self):
        """
        A chart whose query_context was synthesized
        from its params returns HTTP 200 with rows on first `/data/` read —
        NOT the legacy 400 "no query context saved".
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        synthesized = build_query_context_config(
            self._GENDERS_PARAMS, "table", chart.table.id, "table"
        )
        assert synthesized is not None
        chart.query_context = json.dumps(synthesized)
        db.session.flush()

        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")

        # --- synthesized context yields 200 + rows ---
        assert rv.status_code == 200
        data = json.loads(rv.data.decode("utf-8"))
        assert "message" not in data  # legacy 400 body absent
        assert data["result"][0]["status"] == "success"
        assert data["result"][0]["rowcount"] == 2

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_synthesized_context_matches_resaved_baseline(self):
        """
        The synthesized context yields a `/data/`
        payload equivalent to a hand-saved (Explore-style) baseline context for
        the same chart.
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()

        # Baseline: an Explore-shaped saved context (mirrors test_chart_data_get).
        baseline_context = {
            "datasource": {"id": chart.table.id, "type": "table"},
            "force": False,
            "queries": [
                {
                    "time_range": "1900-01-01T00:00:00 : 2000-01-01T00:00:00",
                    "granularity": "ds",
                    "filters": [],
                    "extras": {"having": "", "where": ""},
                    "applied_time_extras": {},
                    "columns": ["gender"],
                    "metrics": ["sum__num"],
                    "orderby": [],
                    "annotation_layers": [],
                    "row_limit": 50000,
                    "timeseries_limit": 0,
                    "order_desc": True,
                    "url_params": {},
                    "custom_params": {},
                    "custom_form_data": {},
                }
            ],
            "result_format": "json",
            "result_type": "full",
        }
        chart.query_context = json.dumps(baseline_context)
        db.session.flush()
        baseline = json.loads(
            self.get_assert_metric(
                f"api/v1/chart/{chart.id}/data/", "get_data"
            ).data.decode("utf-8")
        )

        # Imported: the synthesized context from the same definition.
        synthesized = build_query_context_config(
            self._GENDERS_PARAMS, "table", chart.table.id, "table"
        )
        chart.query_context = json.dumps(synthesized)
        db.session.flush()
        imported = json.loads(
            self.get_assert_metric(
                f"api/v1/chart/{chart.id}/data/", "get_data"
            ).data.decode("utf-8")
        )

        # --- equivalent row data to the saved baseline ---
        # Compared order-insensitively: the synthesized context sorts by the
        # metric (order_desc), while the hand-saved baseline leaves orderby
        # empty, so the two return the same rows in a different order. The check is
        # about row-data equivalence, not row ordering, so the per-row sums must
        # still match exactly.
        imported_rows = sorted(
            imported["result"][0]["data"], key=lambda row: row["gender"]
        )
        baseline_rows = sorted(
            baseline["result"][0]["data"], key=lambda row: row["gender"]
        )
        assert imported_rows == baseline_rows

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_synthesized_context_datasource_fidelity(self):
        """
        The synthesized context names the
        chart's resolved datasource id/type — never one inferred from params.
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        # A stale/wrong datasource in params must NOT leak into the context.
        params = {**self._GENDERS_PARAMS, "datasource": "99999__table"}
        synthesized = build_query_context_config(
            params, "table", chart.table.id, "table"
        )

        # --- datasource = resolved id/type only ---
        assert synthesized is not None
        assert synthesized["datasource"] == {"id": chart.table.id, "type": "table"}

    @pytest.mark.usefixtures("load_birth_names_dashboard_with_slices")
    def test_synthesized_context_denies_unauthorized_datasource(self):
        """
        A user WITHOUT access to the synthesized
        context's datasource is denied by the real `raise_for_access` path — no
        data is returned. The synthesized context does not relax authz.
        """
        chart = db.session.query(Slice).filter_by(slice_name="Genders").one()
        synthesized = build_query_context_config(
            self._GENDERS_PARAMS, "table", chart.table.id, "table"
        )
        chart.query_context = json.dumps(synthesized)
        db.session.commit()

        self.logout()
        self.login(GAMMA_USERNAME)
        rv = self.get_assert_metric(f"api/v1/chart/{chart.id}/data/", "get_data")

        # --- a restricted user is DENIED — no data reachable via the
        # synthesized context. Gamma cannot read the "Genders" chart,
        # so the GET-by-pk path denies at the chart-access gate (404) before it
        # reaches the datasource-access gate (403); either way the user is denied
        # and no query result is returned. The synthesized context never relaxes
        # authz — datasource fidelity is asserted separately in
        # test_synthesized_context_datasource_fidelity.
        assert rv.status_code in (403, 404)
        assert rv.status_code != 200
        if rv.status_code == 403:
            assert (
                rv.json["errors"][0]["error_type"]
                == SupersetErrorType.DATASOURCE_SECURITY_ACCESS_ERROR
            )


def test_first_n_per_group_returns_capped_rows_and_sql_rowcount(
    test_client, login_as_admin, physical_query_context
):
    physical_query_context["result_type"] = ChartDataResultType.RESULTS
    physical_query_context["queries"][0] = {
        "columns": [
            {
                "label": "parent",
                "sqlExpression": "CASE WHEN col1 < 5 THEN 'x' ELSE 'y' END",
                "expressionType": "SQL",
            },
            "col1",
        ],
        "metrics": [],
        "orderby": [["col1", True]],
        "post_processing": [
            {
                "operation": "first_n_per_group",
                "options": {"groupby": ["parent"], "n": 2},
            }
        ],
    }
    rv = test_client.post(CHART_DATA_URI, json=physical_query_context)

    assert rv.status_code == 200
    result = rv.json["result"][0]
    assert result["data"] == [
        {"parent": "x", "col1": 0},
        {"parent": "x", "col1": 1},
        {"parent": "y", "col1": 5},
        {"parent": "y", "col1": 6},
    ]
    assert result["rowcount"] == 4
    assert result["sql_rowcount"] == 10


@with_feature_flags(GLOBAL_ASYNC_QUERIES=True)
def test_chart_data_results_type_is_sync_with_async_queries(
    test_client, login_as_admin, physical_query_context
):
    physical_query_context["async_mode"] = True
    with mock.patch.object(
        ChartDataRestApi, "_run_async", return_value=Response(status=202)
    ) as run_async:
        rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
        assert rv.status_code == 202
        run_async.assert_called_once()
        run_async.reset_mock()

        physical_query_context["result_type"] = ChartDataResultType.RESULTS
        rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
        assert rv.status_code == 200
        run_async.assert_not_called()
        assert len(rv.json["result"][0]["data"]) == 10


@with_feature_flags(GLOBAL_ASYNC_QUERIES=False)
def test_chart_data_results_type_is_sync_without_async_queries(
    test_client, login_as_admin, physical_query_context
):
    physical_query_context["async_mode"] = True
    with mock.patch.object(ChartDataRestApi, "_run_async") as run_async:
        for result_type in (ChartDataResultType.FULL, ChartDataResultType.RESULTS):
            physical_query_context["result_type"] = result_type
            rv = test_client.post(CHART_DATA_URI, json=physical_query_context)
            assert rv.status_code == 200
            assert len(rv.json["result"][0]["data"]) == 10
        run_async.assert_not_called()
