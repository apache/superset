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
"""The ``timezone`` field in the dataset API and in import bundles."""

from typing import Any

import pytest
from marshmallow import ValidationError

from superset.datasets.schemas import (
    DatasetPostSchema,
    DatasetPutSchema,
    ImportV1DatasetSchema,
    submitted_timezone,
)
from superset.exceptions import SupersetMarshmallowValidationError
from superset.utils import json

UNUSABLE_ZONES = ["Mars/Olympus", "America", "UTC\nx", "UTC'; DROP TABLE x--"]


def _import(payload: dict[str, Any]) -> dict[str, Any]:
    return ImportV1DatasetSchema().load(
        {
            "table_name": "t",
            "uuid": "e1b1e2a0-0000-4000-8000-000000000001",
            "version": "1.0.0",
            "database_uuid": "e1b1e2a0-0000-4000-8000-000000000002",
            **payload,
        }
    )


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "UTC", "", None])
def test_usable_and_empty_zones_are_accepted(zone: str | None) -> None:
    assert DatasetPutSchema().load({"timezone": zone})["timezone"] == zone
    created = DatasetPostSchema().load(
        {"database": 1, "table_name": "t", "timezone": zone}
    )
    assert created["timezone"] == zone
    assert _import({"timezone": zone})["timezone"] == zone


@pytest.mark.parametrize("zone", UNUSABLE_ZONES)
def test_unusable_zones_are_rejected(zone: str) -> None:
    with pytest.raises(SupersetMarshmallowValidationError) as put:
        DatasetPutSchema().load({"timezone": zone})
    assert "Invalid time zone" in str(put.value.error.extra)
    with pytest.raises(ValidationError) as post:
        DatasetPostSchema().load({"database": 1, "table_name": "t", "timezone": zone})
    (message,) = post.value.messages_dict["timezone"]
    assert "\n" not in message
    with pytest.raises(ValidationError, match="Invalid time zone"):
        _import({"timezone": zone})


def test_a_rejected_zone_is_shortened_in_the_message() -> None:
    with pytest.raises(ValidationError) as ex:
        _import({"timezone": "A" * 10_000})
    assert len(str(ex.value)) < 200


@pytest.mark.parametrize("zone", [*UNUSABLE_ZONES, 5])
def test_an_unusable_zone_in_extra_does_not_block_a_save_or_an_import(
    zone: Any,
) -> None:
    """It is ignored when the dataset is queried, so it may already be stored."""
    extra = {"timezone": zone}
    DatasetPutSchema().load({"extra": json.dumps(extra)})
    loaded = _import({"extra": extra})
    assert loaded["timezone"] is None
    assert loaded["extra"] == extra


def test_import_moves_a_zone_from_extra_to_the_field() -> None:
    loaded = _import({"extra": {"timezone": "Europe/Berlin", "keep": "me"}})
    assert loaded["timezone"] == "Europe/Berlin"
    assert loaded["extra"] == {"keep": "me"}


@pytest.mark.parametrize(
    "timezone,extra,expected",
    [
        ("Asia/Tokyo", {"timezone": "Europe/Berlin"}, "Asia/Tokyo"),
        (None, {"timezone": "Europe/Berlin"}, "Europe/Berlin"),
        ("", {"timezone": "Europe/Berlin"}, ""),
        (None, {"timezone": "Mars/Olympus"}, None),
        (None, None, None),
        (None, "not json", None),
    ],
)
def test_submitted_timezone(timezone: Any, extra: Any, expected: str | None) -> None:
    assert submitted_timezone({"timezone": timezone, "extra": extra}) == expected
