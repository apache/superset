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
"""Catalog and reader resolution for database file uploads."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, TypedDict

from flask import current_app
from marshmallow import ValidationError
from superset_core.extensions.file_importers import ExtensionFileImporter

from superset.commands.database.uploaders.base import BaseDataReader, UploadFileType
from superset.commands.database.uploaders.columnar_reader import ColumnarReader
from superset.commands.database.uploaders.csv_reader import CSVReader
from superset.commands.database.uploaders.excel_reader import ExcelReader
from superset.commands.database.uploaders.extension_reader import ExtensionDataReader
from superset.extensions import feature_flag_manager
from superset.extensions.context import ConcreteExtensionContext

_EXTENSION_FORMATS_KEY = "file_importer_formats"


class UploadFormatMetadata(TypedDict):
    """Public description of an upload format."""

    id: str
    name: str
    extensions: list[str]


@dataclass(frozen=True)
class UploadFormat:
    """Associate a format with its reader and deployment-configured suffixes."""

    id: str
    name: str
    extensions_config_key: str | None
    reader_factory: type[BaseDataReader] | Callable[[dict[str, Any]], BaseDataReader]
    extensions: frozenset[str] = frozenset()

    @property
    def is_extension(self) -> bool:
        """Whether this entry was contributed by an extension."""
        return self.extensions_config_key is None

    def metadata(self) -> UploadFormatMetadata:
        """Describe the format using the active application's suffix policy."""
        supported = self.extensions
        if self.extensions_config_key is not None:
            supported = frozenset(
                extension.lower()
                for extension in current_app.config[self.extensions_config_key]
            )
        allowed = {
            extension.lower() for extension in current_app.config["ALLOWED_EXTENSIONS"]
        }
        return {
            "id": self.id,
            "name": self.name,
            "extensions": sorted(supported & allowed),
        }


_UPLOAD_FORMATS: dict[str, UploadFormat] = {
    format_.id: format_
    for format_ in (
        UploadFormat(UploadFileType.CSV.value, "CSV", "CSV_EXTENSIONS", CSVReader),
        UploadFormat(
            UploadFileType.EXCEL.value, "Excel", "EXCEL_EXTENSIONS", ExcelReader
        ),
        UploadFormat(
            UploadFileType.COLUMNAR.value,
            "Columnar",
            "COLUMNAR_EXTENSIONS",
            ColumnarReader,
        ),
    )
}


def register_extension_file_importers(
    importers: Sequence[ExtensionFileImporter], context: ConcreteExtensionContext
) -> None:
    """Register an entrypoint's importers together for the active app."""
    registered: dict[str, UploadFormat] = current_app.extensions.setdefault(
        _EXTENSION_FORMATS_KEY, {}
    )
    pending: dict[str, UploadFormat] = {}
    for importer in importers:
        if not isinstance(importer, ExtensionFileImporter):
            raise TypeError("Expected an ExtensionFileImporter instance.")
        if not re.fullmatch(r"[a-z][a-z0-9_.-]*", importer.id):
            raise ValueError(f"Invalid file importer ID: {importer.id!r}")
        if (
            importer.id in _UPLOAD_FORMATS
            or importer.id in registered
            or importer.id in pending
        ):
            raise ValueError(f"Duplicate file importer ID: {importer.id!r}")
        suffixes = frozenset(suffix.lower() for suffix in importer.extensions)
        if (
            not importer.name.strip()
            or not suffixes
            or any(
                not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", suffix) for suffix in suffixes
            )
        ):
            raise ValueError(
                f"Invalid name or suffixes for file importer {importer.id!r}"
            )
        pending[importer.id] = UploadFormat(
            importer.id,
            importer.name,
            None,
            partial(ExtensionDataReader, importer=importer, context=context),
            suffixes,
        )
    registered.update(pending)


def _get_extension_formats() -> dict[str, UploadFormat]:
    """Return only extensions loaded for the active app and enabled by policy."""
    if feature_flag_manager.is_feature_enabled("ENABLE_EXTENSIONS"):
        return current_app.extensions.get(_EXTENSION_FORMATS_KEY, {})
    return {}


def get_upload_format(format_id: str) -> UploadFormat:
    """Resolve a format ID, rejecting IDs absent from the catalog."""
    if format_ := _UPLOAD_FORMATS.get(format_id) or _get_extension_formats().get(
        format_id
    ):
        return format_
    raise ValidationError({"type": ["Unknown upload format."]})


def get_upload_formats() -> list[UploadFormatMetadata]:
    """List built-in formats followed by enabled extension formats."""
    return [
        format_.metadata()
        for format_ in (*_UPLOAD_FORMATS.values(), *_get_extension_formats().values())
    ]


def create_upload_reader(format_id: str, options: dict[str, Any]) -> BaseDataReader:
    """Create a fresh reader with the validated upload parameters."""
    return get_upload_format(format_id).reader_factory(options)
