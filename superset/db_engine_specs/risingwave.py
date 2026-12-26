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
from collections.abc import Callable

from sqlalchemy.sql.elements import ColumnElement

from superset.db_engine_specs.base import DatabaseCategory
from superset.db_engine_specs.postgres import PostgresEngineSpec


class RisingWaveDbEngineSpec(PostgresEngineSpec):
    engine = "risingwave"
    engine_name = "RisingWave"

    # ``TO_TIMESTAMP(text, text)`` with PostgreSQL templates is not verified
    # against RisingWave, so temporal string columns keep the plain ``CAST``.
    supports_to_timestamp_template = False
    default_driver = ""
    sqlalchemy_uri_placeholder = (
        "risingwave://user:password@host:port/dbname[?key=value&key=value...]"
    )

    # `PostgresEngineSpec._extended_aggregations` (MEDIAN/STDDEV_SAMP/VAR_SAMP) is
    # verified against real Postgres behavior, not RisingWave's streaming query
    # engine; disable it here until someone confirms the same expressions against
    # a live RisingWave instance.
    _extended_aggregations: dict[str, Callable[[ColumnElement], ColumnElement]] = {}

    metadata = {
        "description": "RisingWave is a distributed streaming database.",
        "logo": "risingwave.svg",
        "homepage_url": "https://risingwave.com/",
        "categories": [
            DatabaseCategory.ANALYTICAL_DATABASES,
            DatabaseCategory.OPEN_SOURCE,
        ],
        "pypi_packages": ["sqlalchemy-risingwave"],
        "connection_string": (
            "risingwave://root@{hostname}:{port}/{database}?sslmode=disable"
        ),
        "default_port": 4566,
        "docs_url": "https://github.com/risingwavelabs/sqlalchemy-risingwave",
    }
