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
from typing import Any, Optional, TypedDict

from flask import current_app as app
from marshmallow import fields, post_load, pre_load, Schema, validate

from superset.charts.schemas import ChartDataExtrasSchema, ChartDataFilterSchema
from superset.constants import MCP_DASHBOARD_TIME_FILTER_SUBJECT
from superset.utils.core import DatasourceType


class ExternalMetadataParams(TypedDict):
    datasource_type: str
    database_name: str
    catalog_name: Optional[str]
    schema_name: str
    table_name: str
    normalize_columns: Optional[bool]
    always_filter_main_dttm: Optional[bool]


get_external_metadata_schema = {
    "datasource_type": "string",
    "database_name": "string",
    "schema_name": "string",
    "table_name": "string",
    "normalize_columns": "boolean",
    "always_filter_main_dttm": "boolean",
}


class ExternalMetadataSchema(Schema):
    datasource_type = fields.Str(required=True)
    database_name = fields.Str(required=True)
    catalog_name = fields.Str(allow_none=True)
    schema_name = fields.Str(allow_none=True)
    table_name = fields.Str(required=True)
    normalize_columns = fields.Bool(allow_none=True)
    always_filter_main_dttm = fields.Bool(allow_none=True)

    # pylint: disable=unused-argument
    @post_load
    def normalize(
        self,
        data: ExternalMetadataParams,
        **kwargs: Any,
    ) -> ExternalMetadataParams:
        return ExternalMetadataParams(
            datasource_type=data["datasource_type"],
            database_name=data["database_name"],
            catalog_name=data.get("catalog_name"),
            schema_name=data.get("schema_name", ""),
            table_name=data["table_name"],
            normalize_columns=data.get("normalize_columns"),
            always_filter_main_dttm=data.get("always_filter_main_dttm"),
        )


class SamplesPayloadSchema(Schema):
    viz_type = fields.String(required=False)
    filters = fields.List(fields.Nested(ChartDataFilterSchema), required=False)
    granularity = fields.String(
        allow_none=True,
    )
    time_range = fields.String(
        allow_none=True,
    )
    extras = fields.Nested(
        ChartDataExtrasSchema,
        metadata={"description": "Extra parameters to add to the query."},
        allow_none=True,
    )
    x_axis = fields.Raw(
        metadata={
            "description": "X-axis of the chart the samples are drilled from, which "
            "scopes a time range to the chart's time column."
        },
        allow_none=True,
    )
    x_axis_time_filter_declined = fields.String(
        metadata={
            "description": "The x-axis whose time filter the chart's author "
            "declined, which then takes no time range of its own."
        },
        allow_none=True,
    )
    extra_form_data = fields.Dict(
        metadata={
            "description": "The dashboard time range and temporal cross-filters "
            "of the chart the samples are drilled from, as the chart applies them."
        },
        allow_none=True,
    )
    mcp_dashboard_time_filter_subject = fields.String(
        data_key=MCP_DASHBOARD_TIME_FILTER_SUBJECT,
        metadata={
            "description": "The column an MCP-generated chart the samples are "
            "drilled from binds its dashboard time filter to, which is then its "
            "time column."
        },
        allow_none=True,
    )
    url_params = fields.Dict(
        metadata={
            "description": "URL parameters of the dashboard or Explore view the "
            "samples are requested from, read by the `url_param()` Jinja macro."
        },
        keys=fields.String(),
        values=fields.String(),
        allow_none=True,
    )

    @pre_load
    # pylint: disable=unused-argument
    def handle_none(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        if data is None:
            return {}
        return data


class SamplesRequestSchema(Schema):
    datasource_type = fields.String(
        validate=validate.OneOf([e.value for e in DatasourceType]), required=True
    )
    datasource_id = fields.Integer(required=True)
    force = fields.Boolean(load_default=False)
    page = fields.Integer(load_default=1)
    per_page = fields.Integer(
        validate=validate.Range(min=1, max=10000),
        load_default=None,
    )
    dashboard_id = fields.Integer(required=False, allow_none=True, load_default=None)

    @pre_load
    def set_default_per_page(
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        # Create a mutable copy if data is immutable (e.g., request.args)
        if hasattr(data, "to_dict"):
            data = data.to_dict()
        elif not isinstance(data, dict):
            data = dict(data)

        if "per_page" not in data:
            data["per_page"] = app.config.get("SAMPLES_ROW_LIMIT", 1000)
        return data
