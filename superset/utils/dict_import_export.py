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
from typing import Any

from superset import db
from superset.models.core import Database

EXPORT_VERSION = "1.0.0"

# Lists the charts picked for a chart export, so the importer can tell them
# apart from charts bundled only as annotation sources. It is a separate file
# rather than a ``metadata.yaml`` key so older importers, whose metadata schema
# rejects unknown keys, still load the bundle.
SELECTED_CHARTS_FILE_NAME = "selected_charts.yaml"
SELECTED_CHARTS_KEY = "chart_uuids"
DATABASES_KEY = "databases"
logger = logging.getLogger(__name__)

# Database fields that V1 exports write only when set. The V1 import schema
# rejects unknown keys, so a ``null`` for a field older versions don't know
# would stop them from importing bundles that never used it.
OPTIONAL_DATABASE_EXPORT_FIELDS = ("force_ctas_schema",)


def drop_unset_database_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """
    Remove optional database fields that are unset from an exported database
    payload, so the bundle stays importable by older versions.

    Every export that serializes a ``Database`` (database, dataset, chart,
    dashboard and saved query bundles) should pass its payload through this.
    """
    for field in OPTIONAL_DATABASE_EXPORT_FIELDS:
        if payload.get(field) is None:
            payload.pop(field, None)
    return payload


def export_schema_to_dict(back_references: bool) -> dict[str, Any]:
    """Exports the supported import/export schema to a dictionary"""
    databases = [
        Database.export_schema(recursive=True, include_parent_ref=back_references)
    ]
    data = {}
    if databases:
        data[DATABASES_KEY] = databases
    return data


def export_to_dict(
    recursive: bool, back_references: bool, include_defaults: bool
) -> dict[str, Any]:
    """Exports databases to a dictionary"""
    logger.info("Starting export")
    dbs = db.session.query(Database)
    databases = [
        database.export_to_dict(
            recursive=recursive,
            include_parent_ref=back_references,
            include_defaults=include_defaults,
        )
        for database in dbs
    ]
    logger.info("Exported %d %s", len(databases), DATABASES_KEY)
    data = {}
    if databases:
        data[DATABASES_KEY] = databases
    return data
