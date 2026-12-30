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
"""Derive a virtual dataset's catalog and schema from its SQL."""

from __future__ import annotations

import logging
from functools import cache
from typing import Any, TYPE_CHECKING

from marshmallow.validate import Length

from superset.connectors.sqla.models import SqlaTable
from superset.datasets.schemas import DatasetPutSchema
from superset.models.helpers import template_params_for_access_check
from superset.sql.parse import process_jinja_sql

if TYPE_CHECKING:
    from superset.models.core import Database

logger = logging.getLogger(__name__)


def derive_catalog_schema_from_sql(  # noqa: C901
    sql: str,
    database: Database,
    template_params: dict[str, Any],
) -> tuple[str | None, str | None] | None:
    """
    The single ``(catalog, schema)`` location every table in ``sql`` names.

    Returns ``None`` when no location can be derived safely, in which case the
    caller keeps the catalog and schema it was given: the SQL fails to render or
    parse, is not a plain read, changes the default schema, quotes a table
    location (whose identity may be case-sensitive), references no table or an
    unqualified one, spans more than one location, or names a location longer
    than the dataset's columns or the dataset PUT API accept. A derived catalog of
    ``None`` means the SQL named only the schema, so the caller's catalog stands.

    The SQL is rendered with the params chart execution exposes, so the derived
    location comes from the SQL the access check sees.
    """
    try:
        parse_result = process_jinja_sql(
            sql,
            database,
            template_params_for_access_check(template_params),
        )
    except Exception:  # pylint: disable=broad-exception-caught
        logger.debug(
            "Keeping submitted dataset schema because optional SQL "
            "template processing failed",
            exc_info=True,
        )
        return None

    script = parse_result.script
    tables = {table for table in parse_result.tables if table.table}
    if len(tables) != len(parse_result.tables):
        logger.debug(
            "Ignoring empty table-name parser artifacts while deriving "
            "the dataset schema"
        )

    if script.has_unparseable_statement:
        logger.debug(
            "Keeping submitted dataset schema because the SQL contains "
            "an unparseable statement"
        )
    elif script.has_show_statement():
        logger.debug(
            "Keeping submitted dataset schema because the SQL contains "
            "a metadata statement"
        )
    elif script.has_mutation():
        logger.debug(
            "Keeping submitted dataset schema because the SQL mutates database state"
        )
    elif script.changes_default_schema():
        logger.debug(
            "Keeping submitted dataset schema because the SQL changes "
            "the default schema"
        )
    elif script.has_quoted_table_location():
        logger.debug(
            "Keeping submitted dataset schema because a quoted table "
            "location may have case-sensitive identity"
        )
    elif not tables:
        logger.debug(
            "Keeping submitted dataset schema because the SQL has no table references"
        )
    elif any(table.schema is None for table in tables):
        logger.debug(
            "Keeping submitted dataset schema because the SQL has an "
            "unqualified table reference"
        )
    elif len(locations := {(table.catalog, table.schema) for table in tables}) != 1:
        logger.debug(
            "Keeping submitted dataset schema because the SQL spans "
            "multiple catalog/schema locations"
        )
    elif _exceeds_column_length(*(location := next(iter(locations)))):
        logger.debug(
            "Keeping submitted dataset schema because the SQL names a "
            "location longer than the dataset can store"
        )
    else:
        return location
    return None


def _exceeds_column_length(catalog: str | None, schema: str | None) -> bool:
    """
    Whether the location won't fit the dataset's catalog or schema.

    Each field is held to the smaller of its column length and the
    ``DatasetPutSchema`` limit, since the editor echoes the stored location on
    its next save and a value the PUT API rejects would block every later edit.
    """
    return any(
        value is not None
        and (length := _max_length(field)) is not None
        and len(value) > length
        for field, value in (("catalog", catalog), ("schema", schema))
    )


@cache
def _max_length(field: str) -> int | None:
    """The tightest length limit on ``field``, from the column and PUT schema."""
    limits = [
        validator.max
        for validator in DatasetPutSchema().fields[field].validators
        if isinstance(validator, Length) and validator.max is not None
    ]
    if (column_length := getattr(SqlaTable, field).type.length) is not None:
        limits.append(column_length)
    return min(limits, default=None)
