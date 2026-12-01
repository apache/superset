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

from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.engine.reflection import Inspector

from superset.db_engine_specs.base import BaseEngineSpec

if TYPE_CHECKING:
    from superset.models.core import Database


class SpannerEngineSpec(BaseEngineSpec):
    """Database engine support for Cloud Spanner using GoogleSQL."""

    engine = "spanner"
    engine_name = "Google Cloud Spanner"
    default_driver = "spanner"
    drivers = {"spanner": "Google Cloud Spanner"}

    @classmethod
    def get_view_names(
        cls,
        database: "Database",
        inspector: Inspector,
        schema: str | None,
    ) -> set[str]:
        """List built-in views from Spanner's metadata inventory."""
        if schema not in {"INFORMATION_SCHEMA", "SPANNER_SYS"}:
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
