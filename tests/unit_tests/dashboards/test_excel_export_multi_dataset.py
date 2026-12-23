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
from types import SimpleNamespace

from superset.dashboards.excel_export.multi_dataset import (
    chart_config_queries_two_datasets,
    chart_queries_two_datasets,
    chart_single_result_error,
    form_data_queries_two_datasets,
    parse_datasource_uid,
    TWO_DATASET_PORTABILITY_ERROR,
    two_dataset_portability_error,
    TWO_DATASET_SINGLE_RESULT_ERROR,
    unstamped_two_dataset_request_error,
)
from superset.utils import json


def test_switch_on_is_two_datasets_even_without_dataset_b() -> None:
    assert form_data_queries_two_datasets({"use_secondary_dataset": True})
    assert not form_data_queries_two_datasets({"use_secondary_dataset": False})
    assert not form_data_queries_two_datasets(None)


def test_chart_params_drive_the_two_dataset_check() -> None:
    chart = SimpleNamespace(
        params=json.dumps({"use_secondary_dataset": True, "datasource_b": "2__table"})
    )
    assert chart_queries_two_datasets(chart)
    chart.params = "{"
    assert not chart_queries_two_datasets(chart)


def test_import_export_config_detects_a_two_dataset_chart() -> None:
    config = {
        "params": {"use_secondary_dataset": True, "datasource_b": "2__table"},
    }
    assert chart_config_queries_two_datasets(config)
    assert chart_config_queries_two_datasets({"params": json.dumps(config["params"])})
    assert not chart_config_queries_two_datasets({"params": {"datasource": "1__table"}})
    assert not chart_config_queries_two_datasets(None)


def test_unstamped_two_dataset_request_is_refused() -> None:
    form_data = {"use_secondary_dataset": True, "datasource_b": "2__table"}
    assert (
        unstamped_two_dataset_request_error(form_data)
        == TWO_DATASET_SINGLE_RESULT_ERROR
    )
    assert (
        unstamped_two_dataset_request_error({**form_data, "_mixed_target": "A"}) is None
    )
    assert (
        unstamped_two_dataset_request_error({**form_data, "_mixed_target": "B"}) is None
    )
    assert unstamped_two_dataset_request_error({"use_secondary_dataset": False}) is None


def test_saved_two_dataset_chart_cannot_be_replayed_as_one_result() -> None:
    chart = SimpleNamespace(
        params=json.dumps({"use_secondary_dataset": True, "datasource_b": "2__table"})
    )
    assert chart_single_result_error(chart) == TWO_DATASET_SINGLE_RESULT_ERROR


def test_parse_datasource_uid() -> None:
    assert parse_datasource_uid("2__table") == (2, "table")
    assert parse_datasource_uid("nope") is None
    assert parse_datasource_uid(None) is None


def test_portability_error_names_the_chart_when_known(app_context: None) -> None:
    assert two_dataset_portability_error() == TWO_DATASET_PORTABILITY_ERROR
    named = two_dataset_portability_error("Sales mix")
    assert "Sales mix" in named
    assert "cannot be exported or imported yet" in named
