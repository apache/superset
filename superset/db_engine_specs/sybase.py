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

import re
from typing import Any

from sqlalchemy import types

from superset.db_engine_specs.base import ColumnTypeMapping, DatabaseCategory
from superset.db_engine_specs.mssql import MssqlEngineSpec
from superset.utils.core import GenericDataType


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

    # `timestamp` means opposite things in the two dialects this spec
    # serves: in SAP ASE it is a binary(8) version stamp like SQL Server's
    # `rowversion`, while in SQL Anywhere (the `sybase_sqlany` alias) it is
    # a real datetime. The reflected type name cannot tell them apart, so
    # keep `timestamp` temporal here rather than breaking SQL Anywhere
    # datasets; the inherited `rowversion` mapping still applies, since
    # that name is binary in every T-SQL dialect that has it.
    column_type_mappings: tuple[ColumnTypeMapping, ...] = (
        (
            re.compile(r"^timestamp\b", re.IGNORECASE),
            types.TIMESTAMP(),
            GenericDataType.TEMPORAL,
        ),
        # The N prefix that SQL Server needs for non-ASCII text is not documented
        # for SAP ASE, which picks the Unicode type of a literal by itself.
        (
            re.compile(r"^string", re.IGNORECASE),
            types.String(),
            GenericDataType.STRING,
        ),
    ) + MssqlEngineSpec.column_type_mappings

    @classmethod
    def parameters_json_schema(cls) -> Any:
        """
        Keep SAP ASE on the SQLAlchemy URI form: it connects through an ODBC
        DSN rather than the host/port URI the dynamic form builds.
        """
        return None

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        # ``MssqlEngineSpec``'s sub-second templates cast the epoch base
        # to DATETIME2, a type neither SAP ASE (which has ``bigdatetime``)
        # nor SQL Anywhere provides, so keep the generic template until
        # an ASE equivalent is confirmed on a live server.
        return cls.epoch_to_dttm().replace("{col}", "(({col})/1000)")

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        # See ``epoch_ms_to_dttm``: pinned explicitly so this does not
        # silently pick up the SQL Server template through inheritance.
        return cls.epoch_ms_to_dttm().replace("{col}", "(({col})/1000)")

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
