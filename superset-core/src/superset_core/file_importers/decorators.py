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
"""Declare file importers for the Superset host to register."""

from collections.abc import Callable, Iterable
from typing import TypeVar

from superset_core.file_importers import ExtensionFileImporter

_T = TypeVar("_T", bound=ExtensionFileImporter)


def file_importer(
    *, id: str, name: str, extensions: Iterable[str]
) -> Callable[[type[_T]], type[_T]]:
    """Register an importer class with a local ID, name and supported suffixes.

    Superset supplies the implementation during startup and prefixes the ID
    with the owning extension's identity.
    """
    raise NotImplementedError(
        "File importer decorator is initialized by Superset during startup."
    )
