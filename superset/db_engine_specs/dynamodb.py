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
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import types

from superset.constants import TimeGrain
from superset.db_engine_specs.base import BaseEngineSpec, DatabaseCategory
from superset.utils.core import GenericDataType


class DynamoDBEngineSpec(BaseEngineSpec):
    engine = "dynamodb"
    engine_name = "Amazon DynamoDB"

    # RLS uses the default sub-query method: the splice method rewrites column
    # qualifiers, and PartiQL's dotted document paths haven't been checked
    # against it on a DynamoDB table.

    metadata = {
        "description": (
            "Amazon DynamoDB is a serverless NoSQL database with SQL via PartiQL."
        ),
        "logo": "aws.png",
        "homepage_url": "https://aws.amazon.com/dynamodb/",
        "categories": [
            DatabaseCategory.CLOUD_AWS,
            DatabaseCategory.SEARCH_NOSQL,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["pydynamodb"],
        "connection_string": (
            "dynamodb://{aws_access_key_id}:{aws_secret_access_key}"
            "@dynamodb.{region}.amazonaws.com:443?connector=superset"
        ),
        "parameters": {
            "aws_access_key_id": "AWS access key ID",
            "aws_secret_access_key": "AWS secret access key",
            "region": "AWS region (e.g., us-east-1)",
        },
        "notes": "Uses PartiQL for SQL queries. Requires connector=superset parameter.",
        "docs_url": "https://github.com/passren/PyDynamoDB",
    }

    # The PyDynamoDB dialect omits top-level column aliases (PartiQL has none),
    # so an ORDER BY on a SELECT alias (e.g. a metric label) names a column that
    # does not exist. Order by the expression instead.
    allows_alias_in_orderby = False

    # PyDynamoDB describes DynamoDB numbers as NUMBER.
    column_type_mappings = (
        (
            re.compile(r"^NUMBER$", re.IGNORECASE),
            types.Numeric(),
            GenericDataType.NUMERIC,
        ),
    )

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "DATETIME(STRFTIME('%Y-%m-%dT%H:%M:%S', {col}))",
        TimeGrain.MINUTE: "DATETIME(STRFTIME('%Y-%m-%dT%H:%M:00', {col}))",
        TimeGrain.HOUR: "DATETIME(STRFTIME('%Y-%m-%dT%H:00:00', {col}))",
        TimeGrain.DAY: "DATETIME({col}, 'start of day')",
        TimeGrain.WEEK: "DATETIME({col}, 'start of day', \
            -strftime('%w', {col}) || ' days')",
        TimeGrain.MONTH: "DATETIME({col}, 'start of month')",
        TimeGrain.QUARTER: (
            "DATETIME({col}, 'start of month', "
            "printf('-%d month', (strftime('%m', {col}) - 1) % 3))"
        ),
        TimeGrain.YEAR: "DATETIME({col}, 'start of year')",
        TimeGrain.WEEK_ENDING_SATURDAY: "DATETIME({col}, 'start of day', 'weekday 6')",
        TimeGrain.WEEK_ENDING_SUNDAY: "DATETIME({col}, 'start of day', 'weekday 0')",
        # 'weekday N' leaves a date that is already weekday N unchanged, so
        # 'weekday N', '-7 days' would put the first day of a week in the week
        # before. Step back by the day of the week instead, as sqlite.py does.
        TimeGrain.WEEK_STARTING_SUNDAY: (
            "DATETIME({col}, 'start of day', -strftime('%w', {col}) || ' days')"
        ),
        TimeGrain.WEEK_STARTING_MONDAY: (
            "DATETIME({col}, 'start of day', "
            "'-' || ((strftime('%w', {col}) + 6) % 7) || ' days')"
        ),
    }

    @classmethod
    def epoch_to_dttm(cls) -> str:
        return "datetime({col}, 'unixepoch')"

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: Optional[dict[str, Any]] = None
    ) -> Optional[str]:
        sqla_type = cls.get_sqla_column_type(target_type)

        if isinstance(sqla_type, (types.String, types.DateTime)):
            # DynamoDB has no datetime type: timestamps are strings compared as
            # text, conventionally ISO 8601 ("2019-01-02T03:04:05", which is also
            # what PyDynamoDB writes for datetime values). A space separator
            # sorts before "T", so a bound like "2019-01-02 04:00:00" excluded
            # "2019-01-02T04:15:00" from a sub-day range. Fractional seconds are
            # kept when set, so sub-second bounds are not truncated.
            return f"'{dttm.isoformat()}'"

        return None
