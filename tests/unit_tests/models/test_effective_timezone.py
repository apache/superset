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
"""Which zone a dataset uses for time range bounds and labels."""

from typing import Any

import pytest
from flask import Flask
from pytest_mock import MockerFixture

from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database


def _table(zone: str | None) -> SqlaTable:
    return SqlaTable(
        table_name="events",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        extra=None if zone is None else '{"timezone": "%s"}' % zone,
    )


@pytest.mark.parametrize(
    ("zone", "flag_on", "expected"),
    [
        ("Asia/Kolkata", True, "Asia/Kolkata"),
        # ``extra["timezone"]`` applied to bounds and labels before the flag
        # existed, so turning the flag off must not remove it.
        ("Asia/Kolkata", False, "Asia/Kolkata"),
        (None, True, "Europe/Berlin"),
        (None, False, None),
    ],
)
def test_effective_timezone(
    app: Flask,
    mocker: MockerFixture,
    dataset_timezone_flag: Any,
    sqlite_supports_timezone_bucketing: None,
    zone: str | None,
    flag_on: bool,
    expected: str | None,
) -> None:
    dataset_timezone_flag(flag_on)
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "Europe/Berlin"})
    with app.app_context():
        assert _table(zone)._effective_timezone_name() == expected
