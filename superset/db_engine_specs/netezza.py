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

from superset.constants import TimeGrain
from superset.db_engine_specs.base import DatabaseCategory
from superset.db_engine_specs.postgres import PostgresBaseEngineSpec


class NetezzaEngineSpec(PostgresBaseEngineSpec):
    engine = "netezza"
    default_driver = "nzpy"
    engine_name = "IBM Netezza Performance Server"

    # `PostgresBaseEngineSpec._extended_aggregations` (MEDIAN/STDDEV_SAMP/VAR_SAMP)
    # is verified against real Postgres behavior, not Netezza's; disable it here
    # until someone confirms the same expressions against a live Netezza instance.
    _extended_aggregations: dict[str, Callable[[ColumnElement], ColumnElement]] = {}

    metadata = {
        "description": "IBM Netezza Performance Server is a data warehouse appliance.",
        "logo": "netezza.png",
        "homepage_url": "https://www.ibm.com/products/netezza",
        "categories": [
            DatabaseCategory.TRADITIONAL_RDBMS,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["nzalchemy"],
        "connection_string": "netezza+nzpy://{username}:{password}@{hostname}:{port}/{database}",
        "default_port": 5480,
    }

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "DATE_TRUNC('second', {col})",
        TimeGrain.MINUTE: "DATE_TRUNC('minute', {col})",
        TimeGrain.HOUR: "DATE_TRUNC('hour', {col})",
        TimeGrain.DAY: "DATE_TRUNC('day', {col})",
        TimeGrain.WEEK: "DATE_TRUNC('week', {col})",
        TimeGrain.MONTH: "DATE_TRUNC('month', {col})",
        TimeGrain.QUARTER: "DATE_TRUNC('quarter', {col})",
        TimeGrain.YEAR: "DATE_TRUNC('year', {col})",
    }

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "(timestamp 'epoch' + {col} * interval '1 second')"

    @classmethod
    def epoch_ms_to_dttm(cls) -> str:
        # The inherited ``(({col})/1000)`` divides an integer column by an
        # integer literal, and Netezza keeps that in integer arithmetic (its
        # operator table gives "3/4 returns 0"), so the milliseconds were
        # dropped. A decimal literal makes it a numeric division ("3/4.0
        # returns 0.750000"), which keeps them.
        return "(timestamp 'epoch' + ({col}) / 1000.0 * interval '1 second')"

    @classmethod
    def epoch_us_to_dttm(cls) -> str:
        # Same idea, split into whole seconds plus the microsecond remainder
        # (as the Postgres and Redshift specs do) so a large value does not
        # lose its last digits if the interval product goes through a double.
        return (
            "(timestamp 'epoch' + floor(({col}) / 1000000.0) * interval '1 second'"
            " + (({col}) - floor(({col}) / 1000000.0) * 1000000) / 1000000.0"
            " * interval '1 second')"
        )
