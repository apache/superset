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

from typing import Any

from superset.db_engine_specs.base import DatabaseCategory
from superset.db_engine_specs.mssql import MssqlEngineSpec


class SybaseEngineSpec(MssqlEngineSpec):
    """Engine spec for SAP ASE (Sybase)

    SAP Adaptive Server Enterprise (ASE), formerly known as Sybase SQL Server,
    is a relational database management system. It uses Transact-SQL (T-SQL)
    similar to Microsoft SQL Server.
    """

    supports_cancel_on_live_cursor = False

    engine = "sybase"
    engine_name = "SAP Sybase"

    # SAP ASE's `quoted_identifier` session option defaults to OFF, in which
    # case double-quoted strings are parsed as string literals rather than
    # identifiers. Square brackets, inherited from MssqlEngineSpec, work
    # regardless of that setting, so no override is needed here.
    default_driver = "pyodbc"

    @classmethod
    def parameters_json_schema(cls) -> Any:
        """
        Keep SAP ASE on the SQLAlchemy URI form: it connects through an ODBC
        DSN rather than the host/port URI the dynamic form builds.
        """
        return None

    metadata = {
        "description": (
            "SAP ASE (formerly Sybase) is an enterprise relational database."
        ),
        "logo": "sybase.png",
        "homepage_url": "https://www.sap.com/products/technology-platform/sybase-ase.html",
        "categories": [
            DatabaseCategory.TRADITIONAL_RDBMS,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["sqlalchemy-sybase", "pyodbc"],
        "connection_string": "sybase+pyodbc://{username}:{password}@{dsn}",
        "parameters": {
            "username": "Database username",
            "password": "Database password",
            "dsn": "ODBC Data Source Name configured for SAP ASE",
        },
        "notes": "Requires SAP ASE ODBC driver installed and configured as a DSN.",
        "docs_url": "https://help.sap.com/docs/SAP_ASE",
    }


class SQLAnywhereEngineSpec(SybaseEngineSpec):
    """Keep SQL Anywhere on generic SQL parsing rather than ASE T-SQL rules."""

    engine = "sybase_sqlany"
    engine_name = "SAP SQL Anywhere"

    metadata = {
        "description": (
            "SAP SQL Anywhere is a relational database for embedded applications."
        ),
        "logo": "sybase.png",
        "homepage_url": "https://www.sap.com/products/technology-platform/sql-anywhere.html",
        "categories": [
            DatabaseCategory.TRADITIONAL_RDBMS,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["pyodbc"],
        "connection_string": "sybase_sqlany+pyodbc://{username}:{password}@{dsn}",
        "parameters": {
            "username": "Database username",
            "password": "Database password",
            "dsn": "ODBC Data Source Name configured for SQL Anywhere",
        },
        "notes": (
            "Requires a SQL Anywhere SQLAlchemy dialect and SQL Anywhere ODBC driver."
        ),
        "docs_url": "https://help.sap.com/docs/SAP_SQL_Anywhere",
    }
