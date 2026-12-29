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
"""A dataset stores its time zone in a column; ``extra`` is the older place."""

from typing import Any

import pytest

from superset.connectors.sqla.models import SqlaTable
from superset.models.core import Database
from superset.utils import json


@pytest.mark.parametrize(
    ("column", "extra", "expected"),
    [
        ("Asia/Kolkata", None, "Asia/Kolkata"),
        ("  Asia/Tokyo  ", None, "Asia/Tokyo"),
        ("Europe/London", "Asia/Kolkata", "Europe/London"),
        (None, "Europe/Berlin", "Europe/Berlin"),
        # A dataset that has opted out of a zone.
        ("", "Europe/Berlin", ""),
        ("   ", None, ""),
        (None, None, None),
    ],
)
def test_the_column_wins_over_extra(
    column: str | None, extra: Any, expected: str | None
) -> None:
    table = SqlaTable(
        table_name="t", timezone=column, extra=json.dumps({"timezone": extra})
    )
    assert table.get_dataset_timezone() == expected


def test_the_explore_payload_has_the_column() -> None:
    """Clients of the legacy save endpoint send this payload back."""
    table = SqlaTable(
        table_name="t",
        database=Database(database_name="db", sqlalchemy_uri="sqlite://"),
        timezone="Asia/Kolkata",
    )
    assert table.data["timezone"] == "Asia/Kolkata"


def test_the_mcp_service_reports_the_zone() -> None:
    from superset.mcp_service.dataset.schemas import serialize_dataset_object

    info = serialize_dataset_object(SqlaTable(table_name="t", timezone="Asia/Tokyo"))
    assert info is not None
    assert info.timezone == "Asia/Tokyo"
