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
"""Time range checks for Mixed Timeseries charts that query two datasets."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from pytest_mock import MockerFixture

from superset.time_range_limits.enforcement import (
    _chart_sources,
    _two_dataset_form_data_b,
)
from superset.utils import json
from tests.fixtures.time_range_enforcement import make_dataset


def _chart(
    *,
    datasource_a: Any,
    datasource_b_uid: str | None = "8__table",
    query_context: str | None = '{"stale": true}',
) -> Any:
    form_data = {
        "viz_type": "mixed_timeseries",
        "datasource": f"{datasource_a.id}__table",
        "use_secondary_dataset": True,
        "time_range": "Last week",
        "x_axis": "ds",
        "x_axis_b": "other_ts",
        "granularity_sqla": "ds",
    }
    if datasource_b_uid is not None:
        form_data["datasource_b"] = datasource_b_uid
    return SimpleNamespace(
        id=11,
        viz_type="mixed_timeseries",
        query_context=query_context,
        params=json.dumps(form_data),
        form_data=form_data,
        resolved_datasource=datasource_a,
        datasource_id=datasource_a.id,
        datasource_type="table",
    )


def test_two_dataset_chart_sources_use_both_datasets(
    mocker: MockerFixture,
) -> None:
    dataset_a = make_dataset()
    dataset_b = make_dataset()
    dataset_b.id = 8
    mocker.patch(
        "superset.commands.utils.get_datasource_by_id",
        return_value=dataset_b,
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        side_effect=lambda **kwargs: (
            dataset_b if kwargs.get("database_id_or_uuid") == 8 else dataset_a
        ),
    )

    sources = _chart_sources(_chart(datasource_a=dataset_a), None)

    assert len(sources) == 2
    assert sources[0].datasource.id == dataset_a.id
    assert sources[1].datasource.id == dataset_b.id
    assert sources[1].queries[0].granularity == "other_ts"


def test_two_dataset_form_data_b_maps_query_b_time_compare() -> None:
    mapped = _two_dataset_form_data_b(
        {
            "x_axis": "ds",
            "x_axis_b": "other_ts",
            "time_compare": ["1 year ago"],
            "time_compare_b": ["2 years ago"],
            "datasource": "7__table",
            "datasource_b": "8__table",
        }
    )

    assert mapped["time_compare"] == ["2 years ago"]
    assert mapped["x_axis"] == "other_ts"
    assert mapped["datasource"] == "8__table"


def test_two_dataset_chart_without_dataset_b_cannot_be_checked(
    mocker: MockerFixture,
) -> None:
    dataset_a = make_dataset()
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource",
        return_value=dataset_a,
    )

    with pytest.raises(ValueError, match="Dataset B is missing"):
        _chart_sources(
            _chart(datasource_a=dataset_a, datasource_b_uid=None),
            None,
        )
