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
# isort:skip_file

import logging
from collections.abc import Iterator
from collections.abc import Callable

import yaml

from superset.commands.export.models import ExportModelsCommand
from superset.models.sql_lab import SavedQuery
from superset.commands.query.exceptions import SavedQueryNotFoundError
from superset.daos.query import SavedQueryDAO
from superset.utils.dict_import_export import (
    drop_unset_database_fields,
    EXPORT_VERSION,
)
from superset.utils import json
from superset.utils.file import get_filename

logger = logging.getLogger(__name__)


class ExportSavedQueriesCommand(ExportModelsCommand):
    dao = SavedQueryDAO
    not_found = SavedQueryNotFoundError

    @staticmethod
    def _file_name(model: SavedQuery) -> str:
        # Build the path from the database, optional schema, and label, with
        # the database and query ids included like the other exporters.
        # Labels are not unique -- queries owned by different users, in
        # different catalogs, or differing only in punctuation can slugify
        # to the same name -- and the export drivers de-duplicate on file
        # name, so a name-only path silently drops every colliding query
        # after the first. ``get_filename`` also truncates over-long names
        # and falls back to the id when nothing usable remains (including a
        # null label).
        database_slug = get_filename(model.database.database_name, model.database.id)
        query_slug = get_filename(model.label or "", model.id)
        if model.schema is None:
            file_name = f"queries/{database_slug}/{query_slug}.yaml"
        else:
            schema_slug = get_filename(model.schema, model.id, skip_id=True)
            file_name = f"queries/{database_slug}/{schema_slug}/{query_slug}.yaml"
        return file_name

    @staticmethod
    def _file_content(model: SavedQuery) -> str:
        payload = model.export_to_dict(
            recursive=False,
            include_parent_ref=False,
            include_defaults=True,
            export_uuids=True,
        )
        # Older versions reject unknown keys, so only write it when set.
        if payload.get("template_parameters") is None:
            payload.pop("template_parameters", None)
        payload["version"] = EXPORT_VERSION
        payload["database_uuid"] = str(model.database.uuid)

        file_content = yaml.safe_dump(payload, sort_keys=False)
        return file_content

    @staticmethod
    def _export(
        model: SavedQuery, export_related: bool = True, seen: set[str] | None = None
    ) -> Iterator[tuple[str, Callable[[], str]]]:
        # Initialize seen set if not provided
        if seen is None:
            seen = set()

        yield (
            ExportSavedQueriesCommand._file_name(model),
            lambda: ExportSavedQueriesCommand._file_content(model),
        )

        if export_related:  # TODO: Maybe we can use database export command here?
            # include database as well
            database_slug = get_filename(
                model.database.database_name, model.database.id
            )
            file_name = f"databases/{database_slug}.yaml"

            # Only yield if not already seen (similar to dataset export)
            if file_name not in seen:
                payload = model.database.export_to_dict(
                    recursive=False,
                    include_parent_ref=False,
                    include_defaults=True,
                    export_uuids=True,
                )
                drop_unset_database_fields(payload)
                # TODO (betodealmeida): move this logic to export_to_dict once this
                # becomes the default export endpoint
                if "extra" in payload:
                    try:
                        payload["extra"] = json.loads(payload["extra"])
                    except (TypeError, json.JSONDecodeError):
                        logger.info(
                            "Unable to decode `extra` field: %s", payload["extra"]
                        )

                payload["version"] = EXPORT_VERSION

                file_content = yaml.safe_dump(payload, sort_keys=False)
                yield file_name, lambda: file_content
