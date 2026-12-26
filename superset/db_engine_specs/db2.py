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
from typing import Optional, Union

from sqlalchemy import types
from sqlalchemy.engine.reflection import Inspector

from superset.constants import TimeGrain
from superset.db_engine_specs.base import BaseEngineSpec, DatabaseCategory
from superset.models.core import Database
from superset.sql.parse import LimitMethod, Table

logger = logging.getLogger(__name__)


class Db2EngineSpec(BaseEngineSpec):
    engine = "db2"
    engine_aliases = {"ibm_db_sa"}
    engine_name = "IBM Db2"

    # AVG() truncates the fraction for integer inputs here; 31 is the
    # maximum decimal precision, still holding any bigint integer part.
    avg_integer_cast = types.Numeric(31, 6)
    select_without_from_suffix = " FROM SYSIBM.SYSDUMMY1"

    metadata = {
        "description": (
            "IBM Db2 is a family of data management products for enterprise workloads, "
            "available on-premises, in containers, and across cloud platforms."
        ),
        "logo": "ibm-db2.svg",
        "homepage_url": "https://www.ibm.com/db2",
        "categories": [
            DatabaseCategory.TRADITIONAL_RDBMS,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["ibm_db_sa"],
        "connection_string": "db2+ibm_db://{username}:{password}@{hostname}:{port}/{database}",
        "default_port": 50000,
        "drivers": [
            {
                "name": "ibm_db_sa (with LIMIT)",
                "connection_string": "db2+ibm_db://{username}:{password}@{hostname}:{port}/{database}",
                "is_recommended": True,
            },
            {
                "name": "ibm_db_sa (without LIMIT syntax)",
                "connection_string": "ibm_db_sa://{username}:{password}@{hostname}:{port}/{database}",
                "is_recommended": False,
                "notes": (
                    "Db2 11.1.0 or higher is required to support SQL compatibility "
                    "enhancements. "
                    "Use for older Db2 versions without LIMIT [n] syntax. "
                    "Recommended for SQL Lab."
                ),
            },
        ],
        "compatible_databases": [
            {
                "name": "IBM Db2 for i (AS/400)",
                "description": (
                    "Db2 for i is a fully integrated database engine on IBM i (AS/400) "
                    "systems. Uses a different SQLAlchemy driver optimized for IBM i."
                ),
                "logo": "ibm-db2.svg",
                "homepage_url": "https://www.ibm.com/products/db2-for-i",
                "pypi_packages": ["sqlalchemy-ibmi"],
                "connection_string": "ibmi://{username}:{password}@{host}/{database}",
                "parameters": {
                    "username": "IBM i username",
                    "password": "IBM i password",
                    "host": "IBM i system host",
                    "database": "Library/schema name",
                },
                "docs_url": "https://github.com/IBM/sqlalchemy-ibmi",
                "categories": [DatabaseCategory.PROPRIETARY],
            },
        ],
        "docs_url": "https://github.com/ibmdb/python-ibmdbsa",
    }

    limit_method = LimitMethod.WRAP_SQL
    force_column_alias_quotes = True
    max_column_name_length = 30

    supports_dynamic_schema = True
    supports_multivalues_insert = True

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "DATE_TRUNC('SECOND', {col})",
        TimeGrain.MINUTE: "DATE_TRUNC('MINUTE', {col})",
        TimeGrain.HOUR: "DATE_TRUNC('HOUR', {col})",
        TimeGrain.DAY: "DATE_TRUNC('DAY', {col})",
        TimeGrain.WEEK: "DATE_TRUNC('WEEK', {col})",
        TimeGrain.MONTH: "DATE_TRUNC('MONTH', {col})",
        TimeGrain.QUARTER: "DATE_TRUNC('QUARTER', {col})",
        TimeGrain.YEAR: "DATE_TRUNC('YEAR', {col})",
    }

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "(TIMESTAMP('1970-01-01', '00:00:00') + {col} SECONDS)"

    @classmethod
    def get_table_comment(
        cls,
        inspector: Inspector,
        table: Table,
    ) -> Optional[str]:
        """
        Get comment of table from a given schema

        :param inspector: SqlAlchemy Inspector instance
        :param table: Table instance
        :return: comment of table
        """
        try:
            table_comment = inspector.get_table_comment(table.table, table.schema)
            return table_comment.get("text")
        except Exception as ex:  # pylint: disable=broad-except
            logger.error("Unexpected error while fetching table comment", exc_info=True)
            logger.exception(ex)
            return None

    @classmethod
    def get_prequeries(
        cls,
        database: Database,
        catalog: Union[str, None] = None,
        schema: Union[str, None] = None,
    ) -> list[str]:
        """
        Set the search path to the specified schema.

        This is important for two reasons: in SQL Lab it will allow queries to run in
        the schema selected in the dropdown, resolving unqualified table names to the
        expected schema.

        But more importantly, in SQL Lab this is used to check if the user has access to
        any tables with unqualified names. If the schema is not set by SQL Lab it could
        be anything, and we would have to block users from running any queries
        referencing tables without an explicit schema.

        The schema name is denormalized like reflection does, so a schema created
        quoted and lower case (``CREATE SCHEMA "lowonly"``) resolves to its
        upper-case name (``LOWONLY``), matching ``get_table_names``. Such schemas
        are not reachable through unqualified names in SQL Lab.
        """
        if not schema:
            return []
        # Schema names come from the inspector, where unquoted (upper-case) DB2
        # names are normalized to lower case. Quoting that name as-is would
        # select a different, usually non-existent, schema, so convert it back
        # to the name stored in the catalog first.
        name = cls.denormalize_name(database.get_dialect(), schema)
        escaped = name.replace('"', '""')
        return [f'set current_schema "{escaped}"']
