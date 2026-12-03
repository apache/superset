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
"""Bridge extension file importers to the shared database upload pipeline."""

from typing import Any

from flask_babel import lazy_gettext as _
from marshmallow import ValidationError
from pandas import DataFrame
from superset_core.extensions.file_importers import (
    ExtensionFileImporter,
    FileImportError,
    FileImportSource,
)
from werkzeug.datastructures import FileStorage

from superset.commands.database.exceptions import DatabaseUploadFailed
from superset.commands.database.uploaders.base import BaseDataReader, FileMetadata
from superset.extensions.context import ConcreteExtensionContext, use_context


class ExtensionDataReader(BaseDataReader):
    """Delegate parsing to an extension and retain the standard database writer."""

    def __init__(
        self,
        options: dict[str, Any],
        *,
        importer: ExtensionFileImporter,
        context: ConcreteExtensionContext,
    ) -> None:
        """Bind an importer and its extension context to the upload request."""
        super().__init__(options)
        self._importer = importer
        self._context = context

    def _list_sources(self, file: FileStorage) -> list[FileImportSource]:
        """Inspect the file in the owning extension's context."""
        with use_context(self._context):
            try:
                return self._importer.list_sources(file.stream)
            except FileImportError as ex:
                raise DatabaseUploadFailed(exception=ex) from ex

    def file_metadata(self, file: FileStorage) -> FileMetadata:
        """Expose selectable sources in the metadata response."""
        return {"sources": self._list_sources(file)}

    def file_to_dataframe(self, file: FileStorage) -> DataFrame:
        """Validate the selected source against this file and read its data."""
        source_id = self._options.get("source_id")
        if not source_id or not any(
            source["id"] == source_id for source in self._list_sources(file)
        ):
            raise ValidationError({"source_id": [_("Select a source from the file.")]})
        file.stream.seek(0)
        with use_context(self._context):
            try:
                return self._importer.read_source(file.stream, source_id)
            except FileImportError as ex:
                raise DatabaseUploadFailed(exception=ex) from ex
