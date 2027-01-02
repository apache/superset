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
import pytest

from superset.db_engine_specs.teradata import TeradataEngineSpec


def test_teradata_properties() -> None:
    assert TeradataEngineSpec.engine == "teradatasql"
    assert TeradataEngineSpec.engine_name == "Teradata"
    assert TeradataEngineSpec.max_column_name_length == 30


def test_teradata_metadata() -> None:
    metadata = TeradataEngineSpec.metadata
    desc = metadata["description"]
    assert "Teradata is an enterprise data warehouse platform" in desc
    assert metadata["logo"] == "teradata.png"
    assert "teradatasqlalchemy" in metadata["pypi_packages"]
    assert metadata["default_port"] == 1025


def test_teradata_epoch_to_dttm() -> None:
    assert TeradataEngineSpec.epoch_to_dttm().format(col="ts") == (
        "CAST(((CAST(DATE '1970-01-01' + (ts / 86400) AS TIMESTAMP(0) AT 0)) AT 0)"
        " + ((ts MOD 86400) * INTERVAL '00:00:01' HOUR TO SECOND) AS TIMESTAMP(0))"
    )


@pytest.mark.parametrize(
    "time_grain,expected",
    [
        (None, "ts"),
        (
            "PT1M",
            "CAST(CAST(ts AS DATE) AS TIMESTAMP(0))"
            " + CAST(EXTRACT(HOUR FROM CAST(ts AS TIMESTAMP)) AS INTERVAL HOUR)"
            " + CAST(EXTRACT(MINUTE FROM CAST(ts AS TIMESTAMP)) AS INTERVAL MINUTE)",
        ),
        (
            "PT1H",
            "CAST(CAST(ts AS DATE) AS TIMESTAMP(0))"
            " + CAST(EXTRACT(HOUR FROM CAST(ts AS TIMESTAMP)) AS INTERVAL HOUR)",
        ),
        ("P1D", "TRUNC(CAST(ts as DATE), 'DDD')"),
        ("P1W", "TRUNC(CAST(ts as DATE), 'IW')"),
        ("P1M", "TRUNC(CAST(ts as DATE), 'MONTH')"),
        ("P3M", "TRUNC(CAST(ts as DATE), 'Q')"),
        ("P1Y", "TRUNC(CAST(ts as DATE), 'YEAR')"),
    ],
)
def test_time_grain_expressions(time_grain: str | None, expected: str) -> None:
    actual = TeradataEngineSpec._time_grain_expressions[time_grain].format(col="ts")
    assert actual == expected
