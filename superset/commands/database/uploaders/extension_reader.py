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

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from flask_babel import lazy_gettext as _
from marshmallow import ValidationError
from pandas import DataFrame
from superset_core.file_importers import (
    ExtensionFileImporter,
    FileImportError,
    FileImportSource,
)
from werkzeug.datastructures import FileStorage

from superset.commands.database.exceptions import DatabaseUploadFailed
from superset.commands.database.uploaders.base import BaseDataReader, FileMetadata
from superset.extensions.context import ConcreteExtensionContext, use_context

logger = logging.getLogger(__name__)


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

    @contextmanager
    def _reader_context(self) -> Iterator[None]:
        """Run importer callbacks in context and translate parsing failures."""
        with use_context(self._context):
            try:
                yield
            except FileImportError as ex:
                raise DatabaseUploadFailed(
                    message=_("Parsing error: %(error)s", error=str(ex))
                ) from ex
            except Exception as ex:  # pylint: disable=broad-except
                logger.exception(
                    "Unexpected file importer error in extension %s",
                    self._context.extension.id,
                )
                raise DatabaseUploadFailed(exception=ex) from ex

    def _list_sources(self, file: FileStorage) -> dict[str, FileImportSource]:
        """Index sources by their string IDs, rejecting ambiguous entries."""
        sources: dict[str, FileImportSource] = {}
        with self._reader_context():
            for source in self._importer.list_sources(file.stream):
                source_id = source["id"]
                if not isinstance(source_id, (str, int)) or isinstance(source_id, bool):
                    raise FileImportError("Source IDs must be strings or integers.")
                key = str(source_id)
                if not key or key in sources:
                    raise FileImportError("Source IDs must be unique and nonempty.")
                sources[key] = {"id": source_id, "name": source["name"]}
        return sources

    def file_metadata(self, file: FileStorage) -> FileMetadata:
        """Expose the same source IDs that the multipart upload accepts."""
        return {
            "sources": [
                {"id": key, "name": source["name"]}
                for key, source in self._list_sources(file).items()
            ],
        }

    def file_to_dataframe(self, file: FileStorage) -> DataFrame:
        """Look up the selected source and pass its original ID to the importer."""
        source_id = self._options.get("source_id")
        source = self._list_sources(file).get(source_id) if source_id else None
        if source is None:
            raise ValidationError({"source_id": [_("Select a source from the file.")]})
        with self._reader_context():
            file.stream.seek(0)
            return self._importer.read_source(file.stream, source["id"])
