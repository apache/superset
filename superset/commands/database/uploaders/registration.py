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
"""Connect the public importer decorator to the extension loader."""

import re
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from types import ModuleType
from typing import TypeVar
from weakref import WeakKeyDictionary

from superset_core.file_importers import ExtensionFileImporter

from superset.commands.database.uploaders.extension_reader import ExtensionDataReader
from superset.commands.database.uploaders.registry import (
    register_extension_upload_formats,
    UploadFormat,
)
from superset.extensions.context import get_context

_T = TypeVar("_T", bound=ExtensionFileImporter)


@dataclass(frozen=True)
class _ImporterDeclaration:
    """An importer definition collected while a bundle is imported."""

    id: str
    name: str
    extensions: frozenset[str]
    importer_class: type[ExtensionFileImporter]


_pending: ContextVar[dict[str, _ImporterDeclaration] | None] = ContextVar(
    "pending_file_importers", default=None
)
# Python can reuse an entrypoint module across Flask app instances. Cache the
# declarations with their owner, and bind fresh readers and context per app.
_declarations: WeakKeyDictionary[
    ModuleType, tuple[str, tuple[_ImporterDeclaration, ...]]
] = WeakKeyDictionary()


def file_importer(
    *, id: str, name: str, extensions: Iterable[str]
) -> Callable[[type[_T]], type[_T]]:
    """Declare an importer while the host imports its owning extension."""
    if isinstance(extensions, str):
        raise TypeError("File importer extensions must be a collection of suffixes.")
    suffixes = frozenset(suffix.lower() for suffix in extensions)
    if not re.fullmatch(r"[a-z][a-z0-9_-]*", id):
        raise ValueError(f"Invalid local file importer ID: {id!r}")
    if (
        not name.strip()
        or not suffixes
        or any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", suffix) for suffix in suffixes)
    ):
        raise ValueError(f"Invalid name or suffixes for file importer {id!r}")

    def decorator(cls: type[_T]) -> type[_T]:
        """Collect a class without exposing a partial set after an import failure."""
        declarations = _pending.get()
        if declarations is None:
            raise RuntimeError("Register file importers from an extension entrypoint.")
        if not issubclass(cls, ExtensionFileImporter):
            raise TypeError("File importers must extend ExtensionFileImporter.")
        if id in declarations:
            raise ValueError(f"Duplicate local file importer ID: {id!r}")
        declarations[id] = _ImporterDeclaration(id, name, suffixes, cls)
        return cls

    return decorator


def load_extension_file_importers(entrypoint: str) -> None:
    """Import an entrypoint and publish its decorated importers for this app."""
    from superset.extensions.utils import eager_import  # noqa: PLC0415

    pending: dict[str, _ImporterDeclaration] = {}
    token = _pending.set(pending)
    try:
        # Use the shared loader, which also handles already imported modules.
        module = eager_import(entrypoint)
    finally:
        _pending.reset(token)

    if not pending and module not in _declarations:
        return
    context = get_context()
    owner = context.extension.id
    if pending:
        _declarations[module] = (owner, tuple(pending.values()))
    registered_owner, declarations = _declarations[module]
    if registered_owner != owner:
        raise ValueError(
            f"File importer entrypoint {entrypoint!r} belongs to {registered_owner!r}."
        )

    formats: dict[str, UploadFormat] = {}
    for declaration in declarations:
        format_id = f"extensions.{owner}.{declaration.id}"
        formats[format_id] = UploadFormat(
            id=format_id,
            name=declaration.name,
            extensions_config_key=None,
            reader_factory=partial(
                ExtensionDataReader,
                importer=declaration.importer_class(),
                context=context,
            ),
            extensions=declaration.extensions,
        )
    register_extension_upload_formats(formats)
