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

from collections.abc import Mapping
from typing import Any, TYPE_CHECKING

from superset.common.chart_data import ChartDataResultType
from superset.common.query_object import DEPRECATED_FIELDS, QueryObject
from superset.common.utils.time_range_utils import (
    get_column_types,
    get_dataset_now,
    get_since_until_from_time_range,
    get_time_range_filter,
    get_time_range_from_filters,
    get_time_range_normalizer,
)
from superset.superset_typing import Column
from superset.utils.core import (
    apply_max_row_limit,
    DatasourceDict,
    DatasourceType,
)

if TYPE_CHECKING:
    from superset.connectors.sqla.models import BaseDatasource
    from superset.daos.datasource import DatasourceDAO


class QueryObjectFactory:  # pylint: disable=too-few-public-methods
    _config: dict[str, Any]
    _datasource_dao: DatasourceDAO

    def __init__(
        self,
        app_configurations: dict[str, Any],
        _datasource_dao: DatasourceDAO,
    ):
        self._config = app_configurations
        self._datasource_dao = _datasource_dao

    def create(  # pylint: disable=too-many-arguments
        self,
        parent_result_type: ChartDataResultType,
        datasource: DatasourceDict | None = None,
        extras: dict[str, Any] | None = None,
        row_limit: int | None = None,
        time_range: str | None = None,
        time_shift: str | None = None,
        server_pagination: bool | None = None,
        datasource_model_instance: BaseDatasource | None = None,
        preserve_null_row_limit: bool = False,
        x_axis: Column | None = None,
        x_axis_time_filter_declined: str | None = None,
        column_types: Mapping[str, bool] | None = None,
        **kwargs: Any,
    ) -> QueryObject:
        if datasource_model_instance is None and datasource:
            datasource_model_instance = self._convert_to_model(datasource)
        # Native discovery attaches these private semantics after loading its
        # QueryContext. Stored charts and routes bypassing the public schema
        # must retain ordinary chart coercion and dataframe normalization.
        if isinstance(extras, Mapping) and "preserve_literal_values" in extras:
            extras = {
                key: value
                for key, value in extras.items()
                if key != "preserve_literal_values"
            }
        if isinstance(filters := kwargs.get("filters"), (list, tuple)) and any(
            isinstance(predicate, Mapping) and "is_literal" in predicate
            for predicate in filters
        ):
            kwargs["filters"] = [
                {key: value for key, value in predicate.items() if key != "is_literal"}
                if isinstance(predicate, Mapping) and "is_literal" in predicate
                else predicate
                for predicate in filters
            ]
        processed_extras = self._process_extras(extras)
        result_type = kwargs.setdefault("result_type", parent_result_type)

        # Rename deprecated kwargs before any processing so that downstream code
        # (time-range resolution, QueryObject) only ever sees the canonical names.
        for field in DEPRECATED_FIELDS:
            if old_val := kwargs.pop(field.old_name, None):
                kwargs.setdefault(field.new_name, old_val)

        # Process row limit taking server pagination into account
        row_limit = self._process_row_limit(
            row_limit,
            result_type,
            server_pagination=server_pagination,
            preserve_null_row_limit=preserve_null_row_limit,
        )

        filters, columns = kwargs.get("filters"), kwargs.get("columns")
        granularity = kwargs.get("granularity")
        if column_types is None:
            column_types = get_column_types(datasource_model_instance)
        processed_time_range = get_time_range_from_filters(
            time_range,
            filters,
            columns,
            x_axis,
            column_types,
            x_axis_time_filter_declined,
        )
        time_filter = (
            get_time_range_filter(
                filters, columns, x_axis, column_types, x_axis_time_filter_declined
            )
            if time_range is None and granularity is None
            else None
        )
        from_dttm, to_dttm = get_since_until_from_time_range(
            processed_time_range,
            time_shift,
            processed_extras,
            time_range_normalizer=get_time_range_normalizer(
                datasource_model_instance,
                granularity,
                filter_column=time_filter.get("col")
                if time_filter is not None
                else None,
            ),
            now=get_dataset_now(datasource_model_instance),
        )
        kwargs["from_dttm"] = from_dttm
        kwargs["to_dttm"] = to_dttm
        query_object = QueryObject(
            datasource=datasource_model_instance,
            extras=extras,
            row_limit=row_limit,
            time_range=time_range,
            time_shift=time_shift,
            **kwargs,
        )
        # The chart's x-axis and the author's answer to Explore's offer to add
        # it to the filters list, which decide where a time range lands.
        query_object.x_axis = x_axis
        query_object.x_axis_time_filter_declined = x_axis_time_filter_declined
        query_object.column_types = column_types
        return query_object

    def _convert_to_model(self, datasource: DatasourceDict) -> BaseDatasource:
        return self._datasource_dao.get_datasource(
            datasource_type=DatasourceType(datasource["type"]),
            database_id_or_uuid=datasource["id"],
        )

    def _process_extras(
        self,
        extras: dict[str, Any] | None,
    ) -> dict[str, Any]:
        extras = extras or {}
        return extras

    def _process_row_limit(
        self,
        row_limit: int | None,
        result_type: ChartDataResultType,
        server_pagination: bool | None = None,
        preserve_null_row_limit: bool = False,
    ) -> int | None:
        """Process row limit taking into account server pagination.

        :param row_limit: The requested row limit
        :param result_type: The type of result being processed
        :param server_pagination: Whether server-side pagination is enabled
        :param preserve_null_row_limit: Whether explicit null means no limit
        :return: The processed row limit
        """
        if row_limit is None and preserve_null_row_limit:
            return None

        default_row_limit = (
            self._config["SAMPLES_ROW_LIMIT"]
            if result_type == ChartDataResultType.SAMPLES
            else self._config["ROW_LIMIT"]
        )
        return apply_max_row_limit(
            row_limit or default_row_limit,
            server_pagination=server_pagination,
        )

    # light version of the view.utils.core
    # import view.utils require application context
    # Todo: move it and the view.utils.core to utils package
