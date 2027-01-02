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
from datetime import datetime
from typing import Optional

import pytest
from pytest_mock import MockerFixture
from sqlalchemy.engine.url import make_url

from tests.unit_tests.db_engine_specs.utils import assert_convert_dttm
from tests.unit_tests.fixtures.common import dttm  # noqa: F401


@pytest.mark.parametrize(
    "target_type,expected_result",
    [
        ("Date", "TO_DATE('2019-01-02', 'YYYY-MM-DD')"),
        (
            "TimeStamp",
            "TO_TIMESTAMP('2019-01-02 03:04:05.678', 'YYYY-MM-DD HH24:MI:SS.FFF')",
        ),
        ("UnknownType", None),
    ],
)
def test_convert_dttm(
    target_type: str,
    expected_result: Optional[str],
    dttm: datetime,  # noqa: F811
) -> None:
    from superset.db_engine_specs.dremio import DremioEngineSpec as spec  # noqa: N813

    assert_convert_dttm(spec, target_type, expected_result, dttm)


def test_get_allows_alias_in_select(mocker: MockerFixture) -> None:
    from superset.db_engine_specs.dremio import DremioEngineSpec

    database = mocker.MagicMock()

    database.get_extra.return_value = {}
    assert DremioEngineSpec.get_allows_alias_in_select(database) is True

    database.get_extra.return_value = {"version": "24.1.0"}
    assert DremioEngineSpec.get_allows_alias_in_select(database) is True

    database.get_extra.return_value = {"version": "24.0.0"}
    assert DremioEngineSpec.get_allows_alias_in_select(database) is False


def test_epoch_to_dttm() -> None:
    from superset.db_engine_specs.dremio import DremioEngineSpec as spec  # noqa: N813

    # TO_DATE(<epoch seconds>) returns a DATE and loses the time of day
    assert spec.epoch_to_dttm().format(col="ts") == "TO_TIMESTAMP(ts)"
    assert spec.epoch_ms_to_dttm().format(col="ts") == "TO_TIMESTAMP(((ts)/1000))"


def test_supports_backend() -> None:
    from superset.db_engine_specs.dremio import DremioEngineSpec

    assert DremioEngineSpec.supports_backend("dremio") is True
    assert DremioEngineSpec.supports_backend("dremio", "flight") is True
    # sqlalchemy-dremio 3.x only registers the Arrow Flight dialect
    assert DremioEngineSpec.supports_backend("dremio", "pyodbc") is False


def test_driver_connection_strings_use_encryption() -> None:
    from superset.db_engine_specs.dremio import DremioEngineSpec

    for driver in DremioEngineSpec.metadata["drivers"]:
        assert "UseEncryption=true" in driver["connection_string"]


def test_uri_placeholder_matches_documented_connection_string() -> None:
    """
    The placeholder shown in the connection form is the documented Dremio
    Cloud connection string, with the same query parameters.
    """
    from superset.db_engine_specs.dremio import DremioEngineSpec

    documented = DremioEngineSpec.metadata["connection_string"]

    assert (
        DremioEngineSpec.sqlalchemy_uri_placeholder.replace("<TOKEN>", "{token}")
        == documented
    )
    assert make_url(DremioEngineSpec.sqlalchemy_uri_placeholder).query == {
        "Token": "<TOKEN>",
        "UseEncryption": "true",
    }
