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
"""Command for streaming CSV exports of chart data."""

from __future__ import annotations

import io
from typing import Any, TYPE_CHECKING

from superset.commands.streaming_export.base import BaseStreamingCSVExportCommand
from superset.common.query_actions import selected_column_names
from superset.models.helpers import ExploreMixin
from superset.utils.csv import build_export_timezone_plan, ExportTimezonePlan

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext


class StreamingCSVExportCommand(BaseStreamingCSVExportCommand):
    """
    Command to execute a streaming CSV export for chart data.

    This command handles chart-specific logic:
    - QueryContext validation
    - Datasource preparation and SQL generation
    - No row limit (exports all chart data)
    """

    def __init__(
        self,
        query_context: QueryContext,
        chunk_size: int = 1000,
    ):
        """
        Initialize the chart streaming export command.

        Args:
            query_context: The query context containing datasource and query details
            chunk_size: Number of rows to fetch per database query (default: 1000)
        """
        super().__init__(chunk_size)
        self._query_context = query_context
        self._timezone_plan: ExportTimezonePlan | None = None
        self._columns: list[str] = []
        self._labels: list[str] = []

    def validate(self) -> None:
        """Validate permissions and query context."""
        self._query_context.raise_for_access()

    def _get_sql_and_database(self) -> tuple[str, Any, str | None, str | None]:
        """
        Get the SQL query, database, catalog, and schema for chart export.

        Returns:
            Tuple of (sql_query, database_object, catalog, schema)
        """
        # Get datasource and generate SQL query
        # Note: datasource should already be attached to a session from query_context
        datasource = self._query_context.datasource
        query_obj = self._query_context.queries[0]
        if isinstance(datasource, ExploreMixin):
            query = datasource.get_query_str_extended(query_obj.to_dict())
            sql_query = query.full_sql
            self._timezone_plan = build_export_timezone_plan(
                datasource,
                query_obj.granularity,
                local_labels=query.sql_shifted_temporal_labels,
                time_grain=(query_obj.extras or {}).get("time_grain_sqla"),
                selected=selected_column_names(query_obj),
                instant_labels=getattr(
                    query.sql_shifted_temporal_labels, "instants", ()
                ),
            )
            self._labels = query.labels_expected
        else:
            sql_query = datasource.get_query_str(query_obj.to_dict())
        database = getattr(datasource, "database", None)
        catalog = getattr(datasource, "catalog", None)
        schema = getattr(datasource, "schema", None)

        return sql_query, database, catalog, schema

    def _write_csv_header(
        self, columns: list[str], csv_writer: Any, buffer: io.StringIO
    ) -> tuple[str, int]:
        """Write the header, keeping the labels to convert each row by."""
        # Some engines, such as Drill, return other names than those of the query.
        matches = len(self._labels) == len(columns)
        self._columns = self._labels if matches else columns
        return super()._write_csv_header(columns, csv_writer, buffer)

    def _format_row_values(
        self, row: tuple[Any, ...], decimal_separator: str | None
    ) -> list[Any]:
        """Format a row, with its temporal values in the dataset zone."""
        if self._timezone_plan:
            row = self._timezone_plan.localize_row(self._columns, row)
        return super()._format_row_values(row, decimal_separator)

    def _get_row_limit(self) -> int | None:
        """
        Get the row limit for chart export.

        Returns:
            None (no limit for chart exports)
        """
        return None
