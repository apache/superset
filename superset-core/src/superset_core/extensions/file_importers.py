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
"""Public contract for extensions that import tabular files."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import BinaryIO, TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from pandas import DataFrame


class FileImportSource(TypedDict):
    """A selectable source within an uploaded file."""

    id: str
    name: str


class FileImportError(ValueError):
    """An uploaded file could not be parsed by the importer."""


class ExtensionFileImporter(ABC):
    """Inspect an uploaded file and read one source as a DataFrame.

    Importer instances are shared across requests. Keep request data local to
    the methods, and leave the borrowed stream open.
    """

    id: str
    name: str
    extensions: frozenset[str]

    @abstractmethod
    def list_sources(self, file: BinaryIO) -> list[FileImportSource]:
        """List the file's sources with unique, nonempty IDs."""
        ...

    @abstractmethod
    def read_source(self, file: BinaryIO, source_id: str) -> DataFrame:
        """Read a single source. Raise FileImportError for unreadable content."""
        ...
