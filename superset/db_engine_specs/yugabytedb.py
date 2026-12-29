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

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.sql.elements import ColumnElement

from superset.db_engine_specs.base import DatabaseCategory
from superset.db_engine_specs.postgres import (
    PostgresBaseEngineSpec,
    PostgresEngineSpec,
)


class YugabyteDBEngineSpec(PostgresBaseEngineSpec):
    """
    Engine spec for YugabyteDB.

    YugabyteDB is a distributed SQL database built on top of PostgreSQL.
    """

    engine = "yugabytedb"
    engine_name = "YugabyteDB"
    default_driver = "psycopg2"

    # `PostgresBaseEngineSpec._extended_aggregations` (MEDIAN/STDDEV_SAMP/VAR_SAMP)
    # is verified against real Postgres behavior, not YugabyteDB's distributed
    # query engine; disable it here until someone confirms the same expressions
    # against a live YugabyteDB instance.
    _extended_aggregations: dict[str, Callable[[ColumnElement], ColumnElement]] = {}

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        # YSQL is built from PostgreSQL's query layer, where ``bigint / 1000``
        # truncates toward zero: the inherited ``(({col})/1000)`` template drops
        # the milliseconds and moves pre-1970 values into the next second.
        # The Postgres interval scaling keeps both (see PostgresEngineSpec).
        return PostgresEngineSpec.epoch_ms_to_dttm()

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        return PostgresEngineSpec.epoch_us_to_dttm()

    metadata = {
        "description": (
            "YugabyteDB is a distributed SQL database built on top of PostgreSQL."
        ),
        "logo": "yugabyte.png",
        "homepage_url": "https://www.yugabyte.com/",
        "categories": [
            DatabaseCategory.CLOUD_DATA_WAREHOUSES,
            DatabaseCategory.TRADITIONAL_RDBMS,
            DatabaseCategory.OPEN_SOURCE,
        ],
        "pypi_packages": ["psycopg2"],
        "connection_string": (
            "postgresql://{username}:{password}@{host}:{port}/{database}"
        ),
        "default_port": 5433,
        "notes": "Uses the PostgreSQL driver. psycopg2 comes bundled with Superset.",
        "docs_url": "https://docs.yugabyte.com/",
    }
