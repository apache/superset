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
import logging
import lzma
import zlib
from collections.abc import Generator
from io import BytesIO
from pathlib import Path
from typing import Any, IO, Optional
from zipfile import BadZipFile, is_zipfile, ZipFile, ZipInfo

import pandas as pd
import pyarrow.parquet as pq
from flask_babel import lazy_gettext as _
from pyarrow.lib import ArrowException
from werkzeug.datastructures import FileStorage

from superset.commands.database.exceptions import DatabaseUploadFailed
from superset.commands.database.uploaders.base import (
    BaseDataReader,
    FileMetadata,
    ReaderOptions,
)
from superset.exceptions import SupersetException
from superset.utils.core import check_is_safe_zip

logger = logging.getLogger(__name__)


# Errors ``zipfile`` raises for a corrupt, truncated, encrypted or otherwise
# unreadable archive or member; mirrors ``open_import_bundle``.
_ZIP_READ_ERRORS = (
    BadZipFile,
    zlib.error,
    NotImplementedError,
    RuntimeError,
    EOFError,
    OSError,
    lzma.LZMAError,
)


def _is_data_entry(entry: ZipInfo) -> bool:
    """
    Whether a ZIP entry holds a data file.

    Folder entries hold no data. Names that start with "." or "_" are system or
    marker files, such as the ``__MACOSX/._<name>`` entries that macOS archives
    add, ``.DS_Store`` or Spark's ``_SUCCESS``. pyarrow's dataset discovery skips
    the same prefixes.
    """
    return not entry.is_dir() and not Path(entry.filename).name.startswith((".", "_"))


class ColumnarReaderOptions(ReaderOptions, total=False):
    columns_read: list[str]


class ColumnarReader(BaseDataReader):
    def __init__(
        self,
        options: Optional[ColumnarReaderOptions] = None,
    ) -> None:
        options = options or {}
        super().__init__(
            options=dict(options),
        )

    def _read_buffer_to_dataframe(self, buffer: IO[bytes]) -> pd.DataFrame:
        kwargs: dict[str, Any] = {
            "path": buffer,
        }
        if self._options.get("columns_read"):
            kwargs["columns"] = self._options.get("columns_read")
        try:
            return pd.read_parquet(**kwargs)
        except (
            pd.errors.ParserError,
            pd.errors.EmptyDataError,
            UnicodeDecodeError,
            ValueError,
        ) as ex:
            raise DatabaseUploadFailed(
                message=_("Parsing error: %(error)s", error=str(ex))
            ) from ex
        except Exception as ex:
            raise DatabaseUploadFailed(_("Error reading Columnar file")) from ex

    @staticmethod
    def _yield_files(file: FileStorage) -> Generator[IO[bytes], None, None]:
        """
        Yields files from the provided file. If the file is a zip file, it yields each
        file within the zip file. If it's a single file, it yields the file itself.

        :param file: The file to yield files from.
        :return: A generator that yields files.
        """
        file_suffix = Path(file.filename).suffix
        if not file_suffix:
            raise DatabaseUploadFailed(_("Unexpected no file extension found"))
        file_suffix = file_suffix[1:]  # remove the dot
        if file_suffix == "zip":
            if not is_zipfile(file):
                raise DatabaseUploadFailed(_("Not a valid ZIP file"))
            try:
                zip_file = ZipFile(file)
            except _ZIP_READ_ERRORS as ex:
                raise DatabaseUploadFailed(_("Not a valid ZIP file")) from ex
            with zip_file:
                # guard against decompression bombs before reading entries,
                # mirroring the importer path
                try:
                    check_is_safe_zip(zip_file)
                except SupersetException as ex:
                    raise DatabaseUploadFailed(str(ex)) from ex
                entries = [
                    entry for entry in zip_file.infolist() if _is_data_entry(entry)
                ]
                if not entries:
                    raise DatabaseUploadFailed(_("ZIP file contains no data files"))
                # check if all file types are of the same extension
                file_suffixes = {Path(entry.filename).suffix for entry in entries}
                if len(file_suffixes) > 1:
                    raise DatabaseUploadFailed(
                        _("ZIP file contains multiple file types")
                    )
                for entry in entries:
                    # Only the member read sits inside the try: the yield stays
                    # outside so errors thrown into the generator by consumers
                    # are not mistaken for a corrupt archive.
                    try:
                        with zip_file.open(entry) as file_in_zip:
                            data = file_in_zip.read()
                    except _ZIP_READ_ERRORS as ex:
                        raise DatabaseUploadFailed(_("Not a valid ZIP file")) from ex
                    yield BytesIO(data)
        else:
            yield file

    def file_to_dataframe(self, file: FileStorage) -> pd.DataFrame:
        """
        Read Columnar file into a DataFrame

        :return: pandas DataFrame
        :throws DatabaseUploadFailed: if there is an error reading the file
        """
        return pd.concat(
            self._read_buffer_to_dataframe(buffer) for buffer in self._yield_files(file)
        )

    def file_metadata(self, file: FileStorage) -> FileMetadata:
        column_names = set()
        try:
            for file_item in self._yield_files(file):
                parquet_file = pq.ParquetFile(file_item)
                column_names.update(parquet_file.metadata.schema.names)  # pylint: disable=no-member
        except ArrowException as ex:
            raise DatabaseUploadFailed(
                message=_("Parsing error: %(error)s", error=str(ex))
            ) from ex
        return {
            "items": [
                {
                    "column_names": list(column_names),
                    "sheet_name": None,
                }
            ]
        }
