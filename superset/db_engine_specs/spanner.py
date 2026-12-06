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
import re
from typing import Any, TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.engine.reflection import Inspector

from superset.db_engine_specs.base import BaseEngineSpec
from superset.exceptions import OAuth2RedirectError

if TYPE_CHECKING:
    from sqlalchemy.engine import Dialect

    from superset.models.core import Database
    from superset.sql.parse import Table
    from superset.superset_typing import ResultSetColumnType


logger = logging.getLogger(__name__)

SYSTEM_SCHEMAS = {"INFORMATION_SCHEMA", "SPANNER_SYS"}


class SpannerEngineSpec(BaseEngineSpec):
    """Database engine support for Cloud Spanner using GoogleSQL."""

    engine = "spanner"
    engine_name = "Google Cloud Spanner"
    default_driver = "spanner"
    drivers = {"spanner": "Google Cloud Spanner"}

    _time_grain_expressions = {None: "{col}"}

    @classmethod
    def get_view_names(
        cls,
        database: "Database",
        inspector: Inspector,
        schema: str | None,
    ) -> set[str]:
        """List built-in views from Spanner's metadata inventory."""
        if schema not in SYSTEM_SCHEMAS:
            return super().get_view_names(database, inspector, schema)

        statement = text(
            "SELECT table_name FROM INFORMATION_SCHEMA.TABLES "
            "WHERE UPPER(table_schema) = :schema AND table_type = 'VIEW'"
        )
        try:
            with inspector.engine.connect() as connection:
                return set(connection.execute(statement, {"schema": schema}).scalars())
        except Exception as ex:
            raise cls.get_dbapi_mapped_exception(ex) from ex

    @classmethod
    def has_unreflected_view(cls, database: "Database", table: "Table") -> bool:
        """Check the built-in system views, which the driver does not reflect."""
        if table.schema not in SYSTEM_SCHEMAS:
            return False

        try:
            with database.get_inspector(
                catalog=table.catalog, schema=table.schema
            ) as inspector:
                return table.table in cls.get_view_names(
                    database, inspector, table.schema
                )
        except OAuth2RedirectError:
            raise
        except Exception:  # pylint: disable=broad-except
            logger.warning("Has view failed", exc_info=True)
            return False

    @classmethod
    def get_datatype(cls, type_code: Any) -> str | None:
        """Translate the integer Spanner DB-API type codes to native names."""
        if not isinstance(type_code, int):
            return super().get_datatype(type_code)

        from google.cloud.spanner_v1.types import TypeCode

        try:
            native_type = TypeCode(type_code)
        except ValueError:
            return None
        return (
            native_type.name if native_type != TypeCode.TYPE_CODE_UNSPECIFIED else None
        )

    @classmethod
    def get_columns(
        cls,
        inspector: Inspector,
        table: "Table",
        options: dict[str, Any] | None = None,
    ) -> list["ResultSetColumnType"]:
        """Read result metadata when a system view is missing from column reflection."""
        schema = table.schema
        if schema in SYSTEM_SCHEMAS and not re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_]*", table.table
        ):
            return []

        columns = super().get_columns(inspector, table, options)
        if columns or schema is None or schema not in SYSTEM_SCHEMAS:
            return columns

        quote = inspector.engine.dialect.identifier_preparer.quote_identifier
        # The schema is one of SYSTEM_SCHEMAS, the table name matched an identifier
        # pattern above, and both are quoted, so nothing user-controlled is raw SQL.
        query = f"SELECT * FROM {quote(schema)}.{quote(table.table)} LIMIT 0"  # noqa: S608
        try:
            with inspector.engine.connect() as connection:
                with connection.exec_driver_sql(query) as result:
                    if result.cursor is not None:
                        for name, type_code, *_ in result.cursor.description or ():
                            native_type = cls.get_datatype(type_code)
                            spec = cls.get_column_spec(native_type)
                            columns.append(
                                {
                                    "name": name,
                                    "column_name": name,
                                    "type": native_type,
                                    "is_dttm": spec.is_dttm if spec else None,
                                    "type_generic": spec.generic_type if spec else None,
                                }
                            )
        except Exception as ex:
            raise cls.get_dbapi_mapped_exception(ex) from ex
        return columns

    @classmethod
    def select_star(
        cls,
        database: "Database",
        table: "Table",
        dialect: "Dialect",
        limit: int = 100,
        show_cols: bool = False,
        indent: bool = True,
        latest_partition: bool = True,
        cols: list["ResultSetColumnType"] | None = None,
    ) -> str:
        """Preserve separately quoted schema and view names in system previews."""
        return super().select_star(
            database,
            table,
            dialect,
            limit=limit,
            show_cols=show_cols,
            indent=indent and table.schema not in SYSTEM_SCHEMAS,
            latest_partition=latest_partition,
            cols=cols,
        )
