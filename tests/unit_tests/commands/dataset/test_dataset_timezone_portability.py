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
"""Exports carry the zone set on the dataset, and imports store or clear it."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import yaml
from flask import Flask
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset import security_manager
from superset.commands.dashboard.importers.v1 import ImportDashboardsCommand
from superset.commands.database.export import ExportDatabasesCommand
from superset.commands.dataset.export import ExportDatasetsCommand
from superset.commands.dataset.importers.v1.utils import import_dataset
from superset.commands.importers.v1 import ImportModelsCommand
from superset.commands.importers.v1.assets import ImportAssetsCommand
from superset.commands.importers.v1.examples import ImportExamplesCommand
from superset.commands.importers.v1.import_warnings import (
    add_import_warning,
    collect_import_warnings,
)
from superset.connectors.sqla.models import SqlaTable
from superset.datasets.schemas import ImportV1DatasetSchema
from superset.models.core import Database
from superset.utils import json

pytestmark = pytest.mark.usefixtures(
    "dataset_timezone_flag", "sqlite_supports_timezone_bucketing"
)

SUPPORTED = "sqlite://"
UNSUPPORTED = "mysql://u:p@h/db"


def _database(session: Session, uri: str) -> Database:
    SqlaTable.metadata.create_all(session.get_bind())
    database = Database(database_name=uuid.uuid4().hex, sqlalchemy_uri=uri)
    session.add(database)
    session.flush()
    return database


def _export(session: Session, **fields: Any) -> dict[str, Any]:
    dataset = SqlaTable(
        table_name="events", database=_database(session, SUPPORTED), **fields
    )
    session.add(dataset)
    session.flush()
    return yaml.safe_load(ExportDatasetsCommand._file_content(dataset))


def _import(
    session: Session,
    mocker: MockerFixture,
    payload: dict[str, Any],
    uri: str,
    warnings: list[str] | None = None,
    **stored: Any,
) -> SqlaTable:
    """Import ``payload``, over a dataset with the ``stored`` fields if any."""
    mocker.patch.object(security_manager, "can_access", return_value=True)
    # The schema only checks a file. What is imported is the file as it was read,
    # without the defaults of the schema.
    ImportV1DatasetSchema().load(payload)
    config = payload | {
        "database_id": _database(session, uri).id,
        "uuid": uuid.uuid4(),
        "table_name": "imported",
    }
    if stored:
        ids = {key: config[key] for key in ("database_id", "uuid", "table_name")}
        session.add(SqlaTable(**ids, **stored))
        session.flush()
    with collect_import_warnings([] if warnings is None else warnings):
        return import_dataset(config, overwrite=bool(stored), ignore_permissions=True)


def test_an_export_leaves_out_the_deployment_default(
    app: Flask, mocker: MockerFixture, session: Session
) -> None:
    """The target deployment has its own default."""
    mocker.patch.dict(app.config, {"DATASET_TIMEZONE_DEFAULT": "Asia/Tokyo"})
    assert "Asia/Tokyo" not in str(_export(session))


def test_a_zone_survives_a_round_trip(session: Session, mocker: MockerFixture) -> None:
    payload = _export(session, timezone="Europe/Berlin")
    assert payload["timezone"] == "Europe/Berlin"
    warnings: list[str] = []
    imported = _import(session, mocker, payload, SUPPORTED, warnings)
    assert imported.timezone == "Europe/Berlin"
    assert not warnings


@pytest.mark.parametrize(
    ("exported", "zone"),
    [
        ({}, None),
        ({"timezone": ""}, ""),
        ({"timezone": "Europe/Berlin"}, "Europe/Berlin"),
        ({"extra": '{"timezone": "Europe/Berlin"}'}, "Europe/Berlin"),
    ],
)
def test_an_overwrite_replaces_the_stored_zone(
    session: Session, mocker: MockerFixture, exported: dict[str, str], zone: str | None
) -> None:
    payload = _export(session, **exported)
    imported = _import(session, mocker, payload, SUPPORTED, timezone="Asia/Tokyo")
    assert imported.get_dataset_timezone() == zone


@pytest.mark.parametrize("zone", [None, "Europe/Berlin"])
def test_a_database_export_leaves_out_an_unset_zone(
    session: Session, zone: str | None
) -> None:
    """Earlier versions refuse a file with a key that they do not know."""
    database = _database(session, SUPPORTED)
    session.add(SqlaTable(table_name="events", database=database, timezone=zone))
    session.flush()
    files = dict(ExportDatabasesCommand._export(database))
    (content,) = (read() for name, read in files.items() if name.startswith("datasets"))
    assert yaml.safe_load(content).get("timezone", "missing") == (zone or "missing")


@pytest.mark.parametrize(
    ("in_extra", "column", "effective"),
    [
        ("Europe/Berlin", "Europe/Berlin", "Europe/Berlin"),
        # Stored before names were checked: the import keeps it, and it has no
        # effect, as on the source.
        ("Mars/Olympus", None, "Mars/Olympus"),
    ],
)
def test_a_zone_in_extra_moves_to_the_column(
    session: Session,
    mocker: MockerFixture,
    in_extra: str,
    column: str | None,
    effective: str,
) -> None:
    payload = _export(session, extra=json.dumps({"timezone": in_extra, "keep": "me"}))
    imported = _import(session, mocker, payload, SUPPORTED)
    assert imported.timezone == column
    assert imported.get_dataset_timezone() == effective
    assert json.loads(imported.extra)["keep"] == "me"


@pytest.mark.parametrize("flag_on", [True, False])
@pytest.mark.parametrize("field", ["timezone", "extra"])
def test_an_unsupported_engine_clears_the_zone_and_warns(
    session: Session,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    dataset_timezone_flag: Any,
    field: str,
    flag_on: bool,
) -> None:
    zone = "Europe/Berlin"
    value = zone if field == "timezone" else json.dumps({"timezone": zone})
    payload = _export(session, **{field: value})
    dataset_timezone_flag(flag_on)
    warnings: list[str] = []
    imported = _import(session, mocker, payload, UNSUPPORTED, warnings)

    if flag_on:
        assert imported.get_dataset_timezone() is None
        assert len(warnings) == 1
        assert zone in warnings[0]
        assert zone in caplog.text
    else:
        # The zone still applies to labels and time ranges on every engine.
        assert imported.timezone == zone
        assert not warnings


@pytest.mark.parametrize(
    "command_class",
    [
        ImportModelsCommand,
        ImportDashboardsCommand,
        ImportAssetsCommand,
        ImportExamplesCommand,
    ],
)
def test_every_import_command_returns_the_warning(
    session: Session, mocker: MockerFixture, command_class: Any
) -> None:
    """Datasets are imported by several commands, and each has its own ``run``."""
    mocker.patch.object(command_class, "_configs_from_validate", return_value=({}, []))
    mocker.patch.object(
        command_class, "_import", side_effect=lambda *a, **k: add_import_warning("zone")
    )
    command = command_class({})
    command.run()
    assert command.warnings == ["zone"]
