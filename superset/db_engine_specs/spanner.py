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

from sqlalchemy import cast, Date, TIMESTAMP
from sqlalchemy.sql.elements import ColumnClause
from sqlalchemy.types import NullType

from superset.constants import TimeGrain
from superset.db_engine_specs.base import (
    BaseEngineSpec,
    DatabaseCategory,
    TimestampExpression,
)


class SpannerEngineSpec(BaseEngineSpec):
    """Database engine support for Cloud Spanner using GoogleSQL."""

    engine = "spanner"
    engine_name = "Google Cloud Spanner"
    default_driver = "spanner"
    drivers = {"spanner": "Google Cloud Spanner"}

    metadata = {
        "description": (
            "Google Cloud Spanner is a fully managed, globally distributed "
            "relational database. Superset supports its GoogleSQL dialect."
        ),
        "homepage_url": "https://cloud.google.com/spanner",
        "categories": [
            DatabaseCategory.CLOUD_GCP,
            DatabaseCategory.PROPRIETARY,
        ],
        "pypi_packages": ["sqlalchemy-spanner"],
        "connection_string": (
            "spanner+spanner:///projects/{project_id}/instances/{instance_id}"
            "/databases/{database_id}"
        ),
        "install_instructions": (
            'echo "sqlalchemy-spanner" >> ./docker/requirements-local.txt'
        ),
        "notes": (
            "Credentials come from Google application default credentials, for "
            "example the GOOGLE_APPLICATION_CREDENTIALS environment variable. "
            "Time grains truncate in UTC, so buckets start at midnight UTC. A "
            "DATE column keeps its DATE type after grouping."
        ),
        "docs_url": "https://github.com/googleapis/python-spanner-sqlalchemy",
    }

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.SECOND: "TIMESTAMP_TRUNC({col}, SECOND, 'UTC')",
        TimeGrain.MINUTE: "TIMESTAMP_TRUNC({col}, MINUTE, 'UTC')",
        TimeGrain.HOUR: "TIMESTAMP_TRUNC({col}, HOUR, 'UTC')",
        TimeGrain.DAY: "TIMESTAMP_TRUNC({col}, DAY, 'UTC')",
        TimeGrain.WEEK: "TIMESTAMP_TRUNC({col}, WEEK, 'UTC')",
        TimeGrain.WEEK_STARTING_SUNDAY: "TIMESTAMP_TRUNC({col}, WEEK(SUNDAY), 'UTC')",
        TimeGrain.WEEK_STARTING_MONDAY: "TIMESTAMP_TRUNC({col}, WEEK(MONDAY), 'UTC')",
        TimeGrain.MONTH: "TIMESTAMP_TRUNC({col}, MONTH, 'UTC')",
        TimeGrain.QUARTER: "TIMESTAMP_TRUNC({col}, QUARTER, 'UTC')",
        TimeGrain.YEAR: "TIMESTAMP_TRUNC({col}, YEAR, 'UTC')",
    }

    @classmethod
    def get_timestamp_expr(
        cls,
        col: ColumnClause,
        pdf: str | None,
        time_grain: str | None,
    ) -> TimestampExpression:
        """Truncate DATE values without converting them to timestamps."""
        if time_grain and isinstance(col.type, NullType):
            # SQL Lab results have no column type, so a DATE can't be told apart
            # from a TIMESTAMP. TIMESTAMP_TRUNC rejects DATE, but a cast to
            # TIMESTAMP works for both.
            col = cast(col, TIMESTAMP)
        expression = super().get_timestamp_expr(col, pdf, time_grain)
        if (
            isinstance(col.type, Date)
            and expression.name.startswith("TIMESTAMP_TRUNC(")
            and expression.name.endswith(", 'UTC')")
        ):
            arguments = expression.name.removeprefix("TIMESTAMP_TRUNC(").removesuffix(
                ", 'UTC')"
            )
            return TimestampExpression(f"DATE_TRUNC({arguments})", col, type_=col.type)
        return expression
