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
"""Tests for file upload format discovery and reader resolution."""

from typing import Any

import pytest
from flask import Flask
from marshmallow import ValidationError
from pytest_mock import MockerFixture

from superset.commands.database.uploaders.base import BaseDataReader
from superset.commands.database.uploaders.columnar_reader import ColumnarReader
from superset.commands.database.uploaders.csv_reader import CSVReader
from superset.commands.database.uploaders.excel_reader import ExcelReader
from superset.commands.database.uploaders.registry import (
    create_upload_reader,
    get_upload_format,
    get_upload_formats,
)


@pytest.mark.parametrize(
    "format_id,reader_class",
    [("csv", CSVReader), ("excel", ExcelReader), ("columnar", ColumnarReader)],
)
def test_create_reader_preserves_options(
    format_id: str, reader_class: type[BaseDataReader], mocker: MockerFixture
) -> None:
    """Each catalog entry constructs its existing reader with unchanged options."""
    constructor = mocker.patch.object(reader_class, "__init__", return_value=None)
    options: dict[str, Any] = {"already_exists": "append", "columns_read": ["name"]}
    first = create_upload_reader(format_id, options)
    second = create_upload_reader(format_id, options)
    assert isinstance(first, reader_class)
    assert first is not second
    constructor.assert_called_with(options)


def test_unknown_format_is_rejected() -> None:
    """Unknown format IDs fail explicitly instead of selecting a fallback."""
    with pytest.raises(ValidationError) as error:
        get_upload_format("unknown")
    assert error.value.messages == {"type": ["Unknown upload format."]}


def test_catalog_resolves_active_configuration() -> None:
    """Catalog suffixes are normalized, filtered, sorted, and resolved per app."""
    app = Flask(__name__)
    app.config.update(
        CSV_EXTENSIONS={"TSV", "csv", "CSV", "txt"},
        EXCEL_EXTENSIONS={"xlsx", "xls"},
        COLUMNAR_EXTENSIONS={"zip", "parquet"},
        ALLOWED_EXTENSIONS={"CSV", "tsv", "parquet"},
    )
    with app.app_context():
        assert get_upload_formats() == [
            {"id": "csv", "name": "CSV", "extensions": ["csv", "tsv"]},
            {"id": "excel", "name": "Excel", "extensions": []},
            {"id": "columnar", "name": "Columnar", "extensions": ["parquet"]},
        ]
        app.config["ALLOWED_EXTENSIONS"] = {"txt"}
        assert get_upload_formats()[0]["extensions"] == ["txt"]

    other_app = Flask("other")
    other_app.config.update(
        CSV_EXTENSIONS={"custom"},
        EXCEL_EXTENSIONS=set(),
        COLUMNAR_EXTENSIONS=set(),
        ALLOWED_EXTENSIONS={"custom"},
    )
    with other_app.app_context():
        assert get_upload_formats()[0]["extensions"] == ["custom"]
