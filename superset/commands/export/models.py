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

from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any, Callable

import yaml
from flask import current_app
from flask_appbuilder import Model

from superset.commands.base import BaseCommand
from superset.commands.exceptions import CommandException
from superset.daos.base import BaseDAO
from superset.utils.dict_import_export import EXPORT_VERSION

METADATA_FILE_NAME = "metadata.yaml"


def get_extra_export_fields(model: Model, asset_type: str) -> dict[str, Any]:
    """Collect deployment-specific fields to serialise under ``extra``.

    Returns an empty mapping when no ``EXTRA_ASSET_EXPORT_FIELDS`` hook is
    configured, so exports are unchanged by default.
    """
    hook = current_app.config.get("EXTRA_ASSET_EXPORT_FIELDS")
    if not hook:
        return {}
    return hook(model, asset_type) or {}


class ExportModelsCommand(BaseCommand):
    dao: type[BaseDAO[Model]] = BaseDAO
    not_found: type[CommandException] = CommandException

    def __init__(
        self,
        model_ids: list[int],
        export_related: bool = True,
        include_deleted: bool = False,
    ):
        self.model_ids = model_ids
        self.export_related = export_related
        # Soft-deleted rows are hidden from ``find_by_ids`` by the visibility
        # filter. Nested exports set this so a parent asset that sits in the
        # trash still reaches the bundle, keeping the bundle's internal
        # references resolvable; the base (permission) filter still applies.
        self.include_deleted = include_deleted

    @staticmethod
    def _file_name(model: Model) -> str:
        raise NotImplementedError("Subclasses MUST implement _file_name")

    @staticmethod
    def _file_content(model: Model) -> str:
        raise NotImplementedError("Subclasses MUST implement _file_content")

    @staticmethod
    def _export(
        model: Model, export_related: bool = True, seen: set[str] | None = None
    ) -> Iterator[tuple[str, Callable[[], str]]]:
        raise NotImplementedError("Subclasses MUST implement _export")

    def run(
        self, seen: set[str] | None = None
    ) -> Iterator[tuple[str, Callable[[], str]]]:
        yield from self._export_models(self._models_from_validate(), seen)

    def _models_from_validate(self) -> list[Model]:
        """Run ``validate()`` and return the models it checked.

        ``validate()`` stays the extension point, so a subclass that only
        overrides it still has those checks run. The built-in ``validate()``
        returns the checked models, and ``run()`` uses that list.
        """
        validated = self.validate()
        if validated is None:
            return self._validated_models()
        return validated

    def _export_models(
        self,
        models: list[Model],
        seen: set[str] | None = None,
    ) -> Iterator[tuple[str, Callable[[], str]]]:
        """Yield export files for models already loaded by the caller."""
        # Use provided seen set or create new one
        if seen is None:
            seen = set()
            should_add_metadata = True
        else:
            # If seen set is provided, we're being called from another command
            should_add_metadata = False

        # Only add metadata if this is the root command
        if should_add_metadata:
            metadata = {
                "version": EXPORT_VERSION,
                "type": self.dao.model_cls.__name__,  # type: ignore
                "timestamp": datetime.now(tz=timezone.utc).isoformat(),
            }
            if METADATA_FILE_NAME not in seen:
                yield (
                    METADATA_FILE_NAME,
                    lambda: yaml.safe_dump(metadata, sort_keys=False),
                )
                seen.add(METADATA_FILE_NAME)

        for model in models:
            for file_name, file_content in self._export(
                model, self.export_related, seen
            ):
                if file_name not in seen:
                    yield file_name, file_content
                    seen.add(file_name)

    def validate(self) -> list[Model]:  # type: ignore[override]
        return self._validated_models()

    def _validated_models(self) -> list[Model]:
        """Load every requested model without storing it on the command."""
        models = (
            self.dao.find_by_ids(self.model_ids, skip_visibility_filter=True)
            if self.include_deleted
            else self.dao.find_by_ids(self.model_ids)
        )
        if len(models) != len(self.model_ids):
            raise self.not_found()
        return models
