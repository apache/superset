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
"""``SqlaTable.temporal_semantics`` reads the dataset, its engine and the config."""

from collections.abc import Callable

import pytest
from flask import Flask
from pytest_mock import MockerFixture

from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database

pytestmark = pytest.mark.usefixtures("app_context", "dataset_timezone_flag")


def _table(extra: str | None, uri: str = "sqlite://") -> SqlaTable:
    database = Database(database_name="db", sqlalchemy_uri=uri)
    return SqlaTable(table_name="events", database=database, extra=extra)


def test_the_engine_decides_whether_sql_can_bucket(
    sqlite_supports_timezone_bucketing: None,
) -> None:
    berlin = '{"timezone": "Europe/Berlin"}'
    supported = _table(berlin).temporal_semantics
    unsupported = _table(berlin, "mysql://u:p@h/db").temporal_semantics
    assert (supported.zone_name, supported.sql_bucketing) == ("Europe/Berlin", True)
    assert (unsupported.zone_name, unsupported.sql_bucketing) == (
        "Europe/Berlin",
        False,
    )
    # A dataset without a usable database still renders.
    assert SqlaTable(table_name="t", extra=berlin).temporal_semantics.zone_name


def test_the_default_applies_only_with_the_flag_on(
    app: Flask,
    mocker: MockerFixture,
    dataset_timezone_flag: Callable[[bool], None],
    sqlite_supports_timezone_bucketing: None,
) -> None:
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "Europe/Berlin"})
    assert _table(None).temporal_semantics.zone_name == "Europe/Berlin"
    assert _table(None, "mysql://u:p@h/db").temporal_semantics.is_unchanged
    dataset_timezone_flag(False)
    assert _table(None).temporal_semantics.is_unchanged


@pytest.mark.parametrize(
    "extra",
    [
        "[]",
        "3",
        '"text"',
        '{"timezone": null}',
        "{",
        pytest.param("[" * 100_000, id="deep"),
        pytest.param("9" * 5_000, id="long"),
    ],
)
def test_an_extra_without_a_zone_has_none(extra: str) -> None:
    assert _table(extra).get_dataset_timezone() is None
    assert _table(extra).temporal_semantics.is_unchanged


@pytest.mark.parametrize("zone", ['"Not/AZone"', "5", '["Asia/Tokyo"]', "false"])
def test_an_unusable_zone_does_not_inherit_the_default(
    app: Flask,
    mocker: MockerFixture,
    dataset_timezone_flag: Callable[[bool], None],
    sqlite_supports_timezone_bucketing: None,
    zone: str,
) -> None:
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "Europe/Berlin"})
    table = _table(f'{{"timezone": {zone}}}')
    assert table.temporal_semantics.is_unchanged
    dataset_timezone_flag(False)
    assert not table._has_valid_dataset_timezone()
