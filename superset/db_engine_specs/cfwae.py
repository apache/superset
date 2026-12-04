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

import re
from datetime import datetime, timezone
from typing import Any, TYPE_CHECKING

from flask_babel import gettext as _
from sqlalchemy import types
from sqlalchemy.sql.compiler import IdentifierPreparer

from superset.constants import TimeGrain
from superset.db_engine_specs.base import BaseEngineSpec, DatabaseCategory
from superset.exceptions import QueryObjectValidationError
from superset.utils.hashing import hash_from_str

if TYPE_CHECKING:
    from sqlalchemy.engine.reflection import Inspector

    from superset.db_engine_specs.base import MetricType
    from superset.models.core import Database
    from superset.sql.parse import Table


class CloudflareWorkersAnalyticsEngineSpec(BaseEngineSpec):
    """Query Workers Analytics Engine datasets through Cloudflare's SQL API."""

    engine = "cfwae"
    engine_name = "Cloudflare Workers Analytics Engine"
    default_driver = "httpx"
    drivers = {"httpx": "Cloudflare SQL API"}
    supports_file_upload = False
    supports_schemas = False
    disable_ssh_tunneling = True

    allows_cte_in_subquery = False
    allows_joins = False
    # Superset names derived tables. WAE only accepts unnamed subqueries.
    allows_subqueries = False
    allows_hidden_orderby_agg = False
    select_alias_shadows_source_column = True

    metadata = {
        "description": "Cloudflare Workers Analytics Engine stores time-series events.",
        "logo": "cloudflare.png",
        "categories": [DatabaseCategory.TIME_SERIES],
        "pypi_packages": ["sqlalchemy-cf-analytics-engine"],
        "connection_string": "cfwae://{account_id}:{api_token}@",
        "install_instructions": 'pip install "apache-superset[cfwae]"',
        "version_requirements": "Python 3.11 or later and SQLAlchemy 2.x.",
        "homepage_url": "https://developers.cloudflare.com/analytics/analytics-engine/",
        "notes": (
            "Use an API token with Account Analytics: Read access to the account. "
            "Each dataset is a table. Use whole seconds for timestamp filters. "
            "COUNT() counts stored rows. Use SUM(_sample_interval) to estimate "
            "the number of events. Filter strings cannot contain apostrophes "
            "or backslashes."
        ),
    }
    sqlalchemy_uri_placeholder = metadata["connection_string"]

    _time_grain_expressions = {
        None: "{col}",
        TimeGrain.HOUR: "toStartOfInterval({col}, INTERVAL '1' HOUR)",
        TimeGrain.DAY: "toStartOfInterval({col}, INTERVAL '1' DAY)",
    }

    @staticmethod
    def _mutate_label(label: str) -> str:
        """Use a stable SQL alias for display labels WAE cannot quote."""
        if (
            re.fullmatch(r"[a-z_][a-z0-9_]*", label)
            and label not in IdentifierPreparer.reserved_words
        ):
            return label
        return f"_{hash_from_str(label)}"

    @classmethod
    def get_metrics(
        cls, database: Database, inspector: Inspector, table: Table
    ) -> list[MetricType]:
        """Create the default stored-row count using WAE's zero-argument aggregate."""
        return [
            {
                "metric_name": "count",
                "verbose_name": "COUNT()",
                "metric_type": "count",
                "expression": "COUNT()",
            }
        ]

    @classmethod
    def normalize_custom_sql_metric(cls, expression: str) -> str:
        """Render the default count saved by the generic engine spec."""
        if expression.strip().upper() == "COUNT(*)":
            return "COUNT()"
        return expression

    @classmethod
    def convert_dttm(
        cls, target_type: str, dttm: datetime, db_extra: dict[str, Any] | None = None
    ) -> str | None:
        """Render timestamp filters as WAE DateTime literals in UTC."""
        if not isinstance(cls.get_sqla_column_type(target_type), types.DateTime):
            return None
        if dttm.utcoffset() is not None:
            dttm = dttm.astimezone(timezone.utc).replace(tzinfo=None)
        if dttm.microsecond:
            raise QueryObjectValidationError(
                _("Use whole seconds in Workers Analytics Engine timestamp filters.")
            )
        return f"toDateTime('{dttm.isoformat(sep=' ')}')"
