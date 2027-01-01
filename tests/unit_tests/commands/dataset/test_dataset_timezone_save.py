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
"""What saving a dataset does to its time zone."""

from typing import Any, cast
from unittest.mock import patch

import pytest
from marshmallow import ValidationError

from superset.commands.dataset.create import CreateDatasetCommand
from superset.commands.dataset.exceptions import DatasetInvalidError
from superset.commands.dataset.update import _DatasetUpdate, UpdateDatasetCommand
from superset.connectors.sqla.models import SqlaTable
from superset.datasets.schemas import store_updated_timezone
from superset.db_engine_specs.postgres import PostgresEngineSpec
from superset.models.core import Database
from superset.utils import json
from superset.utils.temporal_semantics import parse_zone

POSTGRES = Database(database_name="pg", sqlalchemy_uri="postgresql://u:p@h/db")
SQLITE = Database(database_name="lite", sqlalchemy_uri="sqlite://")


def _command(
    payload: dict[str, Any],
    timezone: str | None = None,
    extra: dict[str, Any] | None = None,
    database: Database = POSTGRES,
) -> UpdateDatasetCommand:
    payload = dict(payload)
    if isinstance(payload.get("extra"), dict):
        payload["extra"] = json.dumps(payload["extra"])
    command = UpdateDatasetCommand(1, payload)
    command._model = SqlaTable(
        table_name="t",
        database=database,
        timezone=timezone,
        extra=json.dumps(extra) if extra is not None else None,
    )
    return command


@pytest.mark.parametrize(
    "stored,stored_extra,payload,zone,extra",
    [
        # An editor that changes something else sends the zone back as it was.
        (None, {"timezone": "Asia/Tokyo", "a": 1}, {"timezone": None}, "Asia/Tokyo", 1),
        ("Asia/Tokyo", {"a": 1}, {"timezone": "Asia/Tokyo"}, "Asia/Tokyo", 0),
        (None, {"timezone": "Asia/Tokyo"}, {"description": "x"}, "Asia/Tokyo", 1),
        # Setting, changing and clearing.
        (None, None, {"timezone": "Asia/Tokyo"}, "Asia/Tokyo", 0),
        (None, {"timezone": "UTC"}, {"timezone": "Asia/Tokyo"}, "Asia/Tokyo", 0),
        ("UTC", None, {"timezone": "Asia/Tokyo"}, "Asia/Tokyo", 0),
        # An older name is saved as the current one.
        (None, None, {"timezone": "US/Eastern"}, "America/New_York", 0),
        ("UTC", None, {"extra": {"timezone": "Asia/Calcutta"}}, "Asia/Kolkata", 0),
        ("Asia/Tokyo", None, {"timezone": None}, None, 0),
        ("Asia/Tokyo", None, {"timezone": ""}, None, 0),
        (None, {"timezone": "Asia/Tokyo"}, {"timezone": ""}, None, 0),
        # A dataset without a zone, as another edit sends it back.
        ("", None, {"timezone": ""}, None, 0),
        # And one that goes back to the deployment default.
        ("", None, {"timezone": None}, None, 0),
        # Clearing does not bring back an older zone left in ``extra``.
        ("UTC", {"timezone": "Asia/Tokyo"}, {"timezone": None}, None, 0),
        # Editing ``extra`` directly.
        (None, None, {"extra": {"timezone": "Asia/Tokyo"}}, "Asia/Tokyo", 1),
        (
            "UTC",
            None,
            {"timezone": "UTC", "extra": {"timezone": "Asia/Tokyo"}},
            "Asia/Tokyo",
            0,
        ),
        (None, {"timezone": "Asia/Tokyo"}, {"timezone": None, "extra": {}}, None, 0),
        # An unusable name is ignored and left alone.
        (None, {"timezone": "Not/AZone"}, {"timezone": None}, None, 1),
    ],
)
def test_the_zone_after_a_save(
    stored: str | None,
    stored_extra: dict[str, Any] | None,
    payload: dict[str, Any],
    zone: str | None,
    extra: int,
) -> None:
    """``extra`` is whether ``extra["timezone"]`` is still there afterwards."""
    if stored_extra is not None:
        payload = {"extra": stored_extra, **payload}
    command = _command(payload, stored, stored_extra)
    model = command._model
    assert model
    store_updated_timezone(model, command._properties)
    for key in ("timezone", "extra"):
        if key in command._properties:
            setattr(model, key, command._properties[key])
    effective = parse_zone(model.get_dataset_timezone())
    assert (effective.key if effective else None) == zone
    assert ("timezone" in model.extra_dict) is bool(extra)
    # ``""`` stays apart from ``None``, which inherits the deployment default.
    cleared = payload.get("timezone") == ""
    assert (model.get_dataset_timezone() == "") is cleared
    if stored_extra and "a" in stored_extra:
        assert model.extra_dict["a"] == 1


def _errors(command: UpdateDatasetCommand, flag: bool = True) -> list[ValidationError]:
    exceptions: list[ValidationError] = []
    with patch("superset.datasets.schemas.is_feature_enabled", return_value=flag):
        update = _DatasetUpdate(cast(SqlaTable, command._model), command._properties)
        command._validate_timezone_engine(update, exceptions)
    return exceptions


@pytest.mark.parametrize(
    "command",
    [
        _command({"timezone": "Asia/Tokyo"}, database=SQLITE),
        _command({"extra": {"timezone": "Asia/Tokyo"}}, database=SQLITE),
        _command({"timezone": "Europe/London"}, database=SQLITE),
        # Moving a dataset that has a zone to another database.
        _command({"database": SQLITE}, "Asia/Tokyo"),
        _command({"database": SQLITE}, None, {"timezone": "Asia/Tokyo"}),
    ],
)
def test_an_engine_without_support_is_refused(command: UpdateDatasetCommand) -> None:
    (error,) = _errors(command)
    assert error.field_name == "timezone"
    assert "SQLite" in str(error.messages)
    assert _errors(command, flag=False) == []


@pytest.mark.parametrize(
    "command",
    [
        _command({"timezone": "Asia/Tokyo"}),
        _command({"timezone": "UTC"}, database=SQLITE),
        _command({"timezone": ""}, "Asia/Tokyo", database=SQLITE),
        # A dataset that already has a zone can still be edited.
        _command({"description": "x"}, "Asia/Tokyo", database=SQLITE),
        _command({"timezone": "Asia/Tokyo"}, "Asia/Tokyo", database=SQLITE),
        _command({"timezone": None, "database": POSTGRES}, "Asia/Tokyo", None, SQLITE),
    ],
)
def test_other_saves_are_accepted(
    command: UpdateDatasetCommand, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PostgresEngineSpec, "supports_timezone_bucketing", True)
    assert _errors(command) == []


@pytest.mark.parametrize(
    ("payload", "database", "zone"),
    [
        ({"timezone": "US/Eastern"}, POSTGRES, "America/New_York"),
        ({"timezone": " Asia/Tokyo "}, POSTGRES, "Asia/Tokyo"),
        # An empty zone is a choice, and ``null`` leaves the default in effect.
        ({"timezone": ""}, SQLITE, ""),
        ({"timezone": None}, SQLITE, None),
        ({"extra": '{"timezone": "UTC"}'}, SQLITE, None),
        ({"timezone": "Asia/Tokyo"}, SQLITE, DatasetInvalidError),
    ],
)
def test_the_zone_of_a_new_dataset(
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, Any],
    database: Database,
    zone: str | type[Exception] | None,
) -> None:
    monkeypatch.setattr(PostgresEngineSpec, "supports_timezone_bucketing", True)
    command = CreateDatasetCommand({"database": 1, "table_name": "t", **payload})
    module = "superset.commands.dataset.create"
    with (
        patch(f"{module}.DatasetDAO.get_database_by_id", return_value=database),
        patch(f"{module}.DatasetDAO.validate_uniqueness", return_value=True),
        patch(f"{module}.DatasetDAO.validate_table_exists", return_value=True),
        patch(f"{module}.security_manager.raise_for_access"),
        patch(f"{module}.populate_subjects"),
        patch.object(Database, "get_default_catalog", return_value=None),
        patch("superset.datasets.schemas.is_feature_enabled", return_value=True),
    ):
        if zone is DatasetInvalidError:
            with pytest.raises(DatasetInvalidError) as error:
                command._validated_properties()
            (reason,) = error.value._exceptions
            assert reason.field_name == "timezone"
        else:
            assert command._validated_properties().get("timezone") == zone
