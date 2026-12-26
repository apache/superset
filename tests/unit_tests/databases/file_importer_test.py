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
"""Exercise extension file import through the database REST API."""

import sys
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

import pytest
from flask import current_app
from flask.testing import FlaskClient
from pandas import DataFrame
from pytest_mock import MockerFixture
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from superset_core.extensions import context
from superset_core.file_importers import (
    ExtensionFileImporter,
    FileImportError,
    FileImportSource,
)

from superset.app import SupersetApp
from superset.commands.database.uploaders.registry import get_upload_formats
from superset.initialization import SupersetAppInitializer
from superset.models.core import Database
from superset.utils import json
from tests.unit_tests.conftest import with_feature_flags


class SampleImporter(ExtensionFileImporter):
    """Read a small JSON file whose keys represent its sources."""

    def list_sources(self, file: BinaryIO) -> list[FileImportSource]:
        """Inspect the sources and verify the extension context is set."""
        assert context.get_context().extension.id == "test.sample"
        try:
            return [
                {"id": 0 if name == "0" else name, "name": name}
                for name in json.loads(file.read())
            ]
        except ValueError as ex:
            raise FileImportError("Invalid sample file") from ex

    def read_source(self, file: BinaryIO, source_id: str | int) -> DataFrame:
        """Read the chosen source from the start of the stream."""
        assert context.get_context().extension.id == "test.sample"
        assert source_id != "0"
        return DataFrame(json.loads(file.read())[str(source_id)])


SAMPLE_FORMAT = "extensions.test.sample.sample"
SECOND_FORMAT = "extensions.other.sample.sample"


@pytest.fixture
def sample_importer(tmp_path: Path, mocker: MockerFixture) -> Iterator[None]:
    """Load two bundles that use the same local importer ID."""
    extension_paths = []
    entrypoints = []
    for publisher in ("test", "other"):
        entrypoint = f"{publisher}_file_importer_entrypoint"
        extension_root = tmp_path / publisher
        dist = extension_root / "dist"
        backend = dist / "backend" / "src"
        backend.mkdir(parents=True)
        (dist / "manifest.json").write_text(
            json.dumps(
                {
                    "publisher": publisher,
                    "name": "sample",
                    "displayName": "Sample",
                    "version": "1.0.0",
                    "backend": {"entrypoint": entrypoint},
                }
            ),
            encoding="utf-8",
        )
        (backend / f"{entrypoint}.py").write_text(
            "from superset_core.file_importers.decorators import file_importer\n"
            "from tests.unit_tests.databases.file_importer_test import SampleImporter\n"
            '@file_importer(id="sample", name="Sample", extensions={"sample"})\n'
            "class Importer(SampleImporter):\n"
            "    pass\n",
            encoding="utf-8",
        )
        extension_paths.append(str(extension_root))
        entrypoints.append(entrypoint)
    mocker.patch.dict(
        current_app.config,
        {
            "LOCAL_EXTENSIONS": extension_paths,
            "EXTENSIONS_PATH": None,
            "ALLOWED_EXTENSIONS": {"csv", "SAMPLE"},
        },
    )
    mocker.patch.object(sys, "meta_path", list(sys.meta_path))
    mocker.patch.dict(current_app.extensions)
    mocker.patch("superset.utils.log.DBEventLogger.log")
    try:
        SupersetAppInitializer(current_app._get_current_object()).init_extensions()
        yield
    finally:
        for entrypoint in entrypoints:
            sys.modules.pop(entrypoint, None)


@with_feature_flags(ENABLE_EXTENSIONS=True)
def test_cached_importers_follow_app_configuration(sample_importer: None) -> None:
    """Reuse a cached entrypoint without leaking another app's importers."""
    app = SupersetApp("other-app")
    app.config.update(current_app.config)
    app.config["LOCAL_EXTENSIONS"] = app.config["LOCAL_EXTENSIONS"][:1]
    with app.app_context():
        SupersetAppInitializer(app).init_extensions()
        format_ids = {format_["id"] for format_ in get_upload_formats()}
    assert SAMPLE_FORMAT in format_ids
    assert SECOND_FORMAT not in format_ids


def sample_file() -> tuple[BytesIO, str]:
    """Supply two sources so selecting the wrong one is observable."""
    return BytesIO(b'{"first": [{"value": 1}], "0": [{"value": 2}]}'), "x.SAMPLE"


@pytest.fixture
def upload_destination(
    tmp_path: Path, mocker: MockerFixture, session: Session
) -> Database:
    """Register an isolated writable SQLite destination for upload tests."""
    database = Database(
        database_name="extension_upload_destination",
        sqlalchemy_uri=f"sqlite:///{tmp_path / 'destination.db'}",
        allow_file_upload=True,
    )
    mocker.patch(
        "superset.commands.database.uploaders.base.get_user", return_value=None
    )
    Database.metadata.create_all(session.get_bind())
    session.add(database)
    session.commit()
    return database


@with_feature_flags(ENABLE_EXTENSIONS=True)
def test_extension_file_import(
    client: FlaskClient,
    full_api_access: None,
    sample_importer: None,
    upload_destination: Database,
) -> None:
    """Discover and import a source identified by the integer zero."""
    catalog = client.get("/api/v1/database/upload_formats/")
    assert catalog.status_code == 200
    assert {"id": SAMPLE_FORMAT, "name": "Sample", "extensions": ["sample"]} in (
        catalog.json["result"]
    )

    assert {"id": SECOND_FORMAT, "name": "Sample", "extensions": ["sample"]} in (
        catalog.json["result"]
    )

    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": SAMPLE_FORMAT, "file": sample_file()},
    )
    assert response.status_code == 200
    assert response.json["result"]["sources"] == [
        {"id": "first", "name": "first"},
        {"id": "0", "name": "0"},
    ]

    url = f"/api/v1/database/{upload_destination.id}/upload/"
    response = client.post(
        url,
        data={
            "type": SAMPLE_FORMAT,
            "file": sample_file(),
            "source_id": "unknown",
            "table_name": "imported",
        },
    )
    assert response.status_code == 400
    assert "source_id" in response.json["message"]

    response = client.post(
        url,
        data={
            "type": SAMPLE_FORMAT,
            "file": sample_file(),
            "source_id": "0",
            "table_name": "imported",
        },
    )
    assert response.status_code == 201, response.json
    engine = create_engine(upload_destination.sqlalchemy_uri)
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT value FROM imported")).scalar() == 2
    finally:
        engine.dispose()


@with_feature_flags(ENABLE_EXTENSIONS=True)
@pytest.mark.parametrize(
    "format_id,suffix,allowed,field",
    [
        ("unknown", "sample", {"sample"}, "type"),
        (SAMPLE_FORMAT, "csv", {"csv", "sample"}, "file"),
        (SAMPLE_FORMAT, "sample", {"csv"}, "file"),
    ],
)
def test_extension_file_import_rejects_invalid_format_or_suffix(
    client: FlaskClient,
    full_api_access: None,
    sample_importer: None,
    mocker: MockerFixture,
    format_id: str,
    suffix: str,
    allowed: set[str],
    field: str,
) -> None:
    """Reject unknown formats and files outside either suffix allowlist."""
    mocker.patch.dict(current_app.config, {"ALLOWED_EXTENSIONS": allowed})
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": format_id, "file": (sample_file()[0], f"x.{suffix}")},
    )
    assert response.status_code == 400
    assert field in response.json["message"]


@with_feature_flags(ENABLE_EXTENSIONS=True)
@pytest.mark.parametrize("upload", [False, True])
def test_importer_parser_errors_return_upload_failure(
    client: FlaskClient,
    full_api_access: None,
    sample_importer: None,
    upload_destination: Database,
    mocker: MockerFixture,
    upload: bool,
) -> None:
    """Unexpected exceptions in either callback become controlled upload errors."""
    error = ValueError("internal parser details")
    data: dict[str, str | tuple[BytesIO, str]] = {
        "type": SAMPLE_FORMAT,
        "file": sample_file(),
    }
    if upload:
        mocker.patch.object(SampleImporter, "read_source", side_effect=error)
        data.update({"source_id": "0", "table_name": "imported"})
        url = f"/api/v1/database/{upload_destination.id}/upload/"
    else:
        mocker.patch.object(SampleImporter, "list_sources", side_effect=error)
        url = "/api/v1/database/upload_metadata/"
    response = client.post(url, data=data)
    assert response.status_code == 422
    assert "internal parser details" not in response.get_data(as_text=True)


@with_feature_flags(ENABLE_EXTENSIONS=True)
def test_file_import_error_message_reaches_the_client(
    client: FlaskClient,
    full_api_access: None,
    sample_importer: None,
) -> None:
    """Importers can explain why a file is unreadable."""
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": SAMPLE_FORMAT, "file": (BytesIO(b"not json"), "x.sample")},
    )
    assert response.status_code == 422
    assert "Invalid sample file" in response.get_data(as_text=True)


@with_feature_flags(ENABLE_EXTENSIONS=True)
def test_rejects_ambiguous_source_ids(
    client: FlaskClient,
    full_api_access: None,
    sample_importer: None,
    mocker: MockerFixture,
) -> None:
    """Two original IDs may not serialize to the same form value."""
    mocker.patch.object(
        SampleImporter,
        "list_sources",
        return_value=[{"id": 0, "name": "Number"}, {"id": "0", "name": "Text"}],
    )
    response = client.post(
        "/api/v1/database/upload_metadata/",
        data={"type": SAMPLE_FORMAT, "file": sample_file()},
    )
    assert response.status_code == 422


@pytest.mark.parametrize("upload", [False, True])
@pytest.mark.parametrize(
    "filename,allowed",
    [
        ("data.parquet", {"csv", "parquet"}),
        ("data.csv", {"parquet"}),
    ],
)
def test_built_in_format_rejects_disallowed_suffix(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
    upload: bool,
    filename: str,
    allowed: set[str],
) -> None:
    """Both endpoints enforce the format and global allowlists."""
    mocker.patch.dict(current_app.config, {"ALLOWED_EXTENSIONS": allowed})
    data: dict[str, str | tuple[BytesIO, str]] = {
        "type": "csv",
        "file": (BytesIO(b"a,b\n1,2"), filename),
    }
    if upload:
        data["table_name"] = "imported"
        url = "/api/v1/database/1/upload/"
    else:
        url = "/api/v1/database/upload_metadata/"
    response = client.post(url, data=data)
    assert response.status_code == 400
    assert "file" in response.json["message"]
