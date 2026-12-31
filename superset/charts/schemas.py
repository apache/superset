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
# pylint: disable=too-many-lines
from __future__ import annotations

from typing import Any, TYPE_CHECKING

from flask import current_app
from flask_appbuilder.api.schemas import get_list_schema
from flask_babel import gettext as _
from marshmallow import (
    EXCLUDE,
    fields,
    post_load,
    Schema,
    validate,
    validates,
    validates_schema,
    ValidationError,
)
from marshmallow.validate import Length, NoneOf, Range
from marshmallow_union import Union

from superset.common.chart_data import ChartDataResultFormat, ChartDataResultType
from superset.common.chart_data_timing import CHART_DATA_TIMING_VERSION
from superset.constants import SemanticCacheStatus
from superset.db_engine_specs.base import builtin_time_grains
from superset.semantic_layers.bundle_schemas import SemanticViewReferenceSchema
from superset.subjects.schemas import SubjectReferenceField, SubjectResponseSchema
from superset.tags.models import TagType
from superset.utils import pandas_postprocessing, schema as utils
from superset.utils.core import (
    AnnotationType,
    DatasourceType,
    EXTENDED_METRIC_AGGREGATES,
    FilterOperator,
    PostProcessingBoxplotWhiskerType,
    PostProcessingContributionOrientation,
)
from superset.utils.pandas_postprocessing.density import (
    DENSITY_BANDWIDTH_DEFAULT,
    DENSITY_BANDWIDTH_MAX,
    DENSITY_BANDWIDTH_MIN,
    DENSITY_POINTS_MAX,
    DENSITY_POINTS_MIN,
)
from superset.utils.pandas_postprocessing.utils import PROPHET_TIME_GRAIN_MAP

if TYPE_CHECKING:
    from superset.common.query_context import QueryContext
    from superset.common.query_context_factory import QueryContextFactory


def get_time_grain_choices() -> Any:
    """Get time grain choices including addons from config"""
    try:
        # Try to get config from current app context
        time_grain_addons = current_app.config.get("TIME_GRAIN_ADDONS", {})
    except RuntimeError:
        # Outside app context, use empty addons
        time_grain_addons = {}

    return [
        i
        for i in {
            **builtin_time_grains,
            **time_grain_addons,
        }.keys()
        if i
    ]


def validate_time_grain_sqla(value: Any) -> None:
    """Ensure the time grain is supported by the configured engine specs."""
    choices = get_time_grain_choices()
    validate.OneOf(
        choices=choices,
        error=_("Must be one of: {choices}."),
    )(value)


def get_prophet_time_grain_choices() -> list[str]:
    """Get the time grains Prophet forecasting can actually resolve.

    Deliberately narrower than :func:`get_time_grain_choices`: ``prophet()``
    resolves a grain through the static ``PROPHET_TIME_GRAIN_MAP``, so an
    operator-configured ``TIME_GRAIN_ADDONS`` key has no pandas frequency to
    resolve to. Advertising one here would document a forecast the API
    cannot serve.
    """
    return list(PROPHET_TIME_GRAIN_MAP)


# Fallback upper bound for the number of Prophet forecast periods when the
# application config cannot be read (for example, outside of an app context).
DEFAULT_MAX_PROPHET_PERIODS = 10000


def get_max_prophet_periods() -> int:
    """Get the configured upper bound for Prophet forecast periods."""
    try:
        configured = current_app.config.get(
            "MAX_PROPHET_PERIODS", DEFAULT_MAX_PROPHET_PERIODS
        )
    except RuntimeError:
        # Outside app context, fall back to the default bound
        return DEFAULT_MAX_PROPHET_PERIODS

    # Normalize to int so that overrides supplied as strings (for example via
    # ``os.getenv``) don't cause a TypeError when compared by ``Range``. Fall
    # back to the default for invalid or non-positive values.
    try:
        normalized = int(configured)
    except (TypeError, ValueError):
        return DEFAULT_MAX_PROPHET_PERIODS
    return normalized if normalized > 0 else DEFAULT_MAX_PROPHET_PERIODS


def validate_prophet_periods(value: int) -> None:
    """Ensure the number of Prophet forecast periods stays within bounds."""
    max_periods = get_max_prophet_periods()
    Range(
        min=1,
        max=max_periods,
        error=_(
            "`periods` must be between 1 and %(max)s",
            max=max_periods,
        ),
    )(value)


#
# RISON/JSON schemas for query parameters
#
MAX_VIZ_TYPE_ORDER_LENGTH = 256
MAX_VIZ_TYPE_LENGTH = 250


chart_get_list_schema = {
    **get_list_schema,
    "properties": {
        **get_list_schema["properties"],
        "viz_type_order": {
            "type": "array",
            "items": {"type": "string", "maxLength": MAX_VIZ_TYPE_LENGTH},
            "maxItems": MAX_VIZ_TYPE_ORDER_LENGTH,
            "uniqueItems": True,
            "description": (
                "Visualization type slugs in display-name order. Used only when "
                "order_column is viz_type."
            ),
        },
        "include_archived_dashboards": {
            "type": "boolean",
            "default": False,
            "description": (
                "Append archived dashboards the caller may enumerate to each "
                "returned chart's dashboards, marked archived. Ignored unless "
                "soft delete is enabled."
            ),
        },
    },
}

get_delete_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}

width_height_schema = {
    "type": "array",
    "items": {"type": "integer"},
}
thumbnail_query_schema = {
    "type": "object",
    "properties": {"force": {"type": "boolean"}},
}
screenshot_query_schema = {
    "type": "object",
    "properties": {
        "force": {"type": "boolean"},
        "window_size": width_height_schema,
        "thumb_size": width_height_schema,
    },
}
get_export_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}

get_fav_star_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}

#
# Column schema descriptions
#
id_description = "The id of the chart."
slice_name_description = "The name of the chart."
localized_name_description = (
    "The chart name resolved for the viewer's locale (read-only). "
    "Falls back to slice_name when no translation applies."
)
description_description = "A description of the chart propose."
viz_type_description = "The type of chart visualization used."
editors_description = (
    "Subject IDs or explicit principal references that can alter the chart."
)
viewers_description = (
    "Subject IDs or explicit principal references that can view the chart."
)
params_description = (
    "Parameters are generated dynamically when clicking the save "
    "or overwrite button in the explore view. "
    "This JSON object for power users who may want to alter specific parameters."
)
query_context_description = (
    "The query context represents the queries that need to run "
    "in order to generate the data the visualization, and in what "
    "format the data should be returned."
)
query_context_basis_changed_on_description = (
    "The chart's `changed_on` that the supplied query context was built from, "
    "as returned by `/api/v1/explore/` (no UTC offset). "
    "When given, the update is refused if the chart has changed since, so a "
    "query context prepared from older settings is not stored."
)
query_context_generation_description = (
    "The query context generation represents whether the query_context"
    "is user generated or not so that it does not update user modified"
    "state."
)
cache_timeout_description = (
    "Duration (in seconds) of the caching timeout "
    "for this chart. Note this defaults to the datasource/table"
    " timeout if undefined."
)
datasource_id_description = (
    "The id of the dataset/datasource this new chart will use. "
    "A complete datasource identification needs `datasource_id` "
    "and `datasource_type`."
)
datasource_uid_description = (
    "The uid of the dataset/datasource this new chart will use. "
    "A complete datasource identification needs `datasource_uid` "
)
datasource_type_description = (
    "The type of dataset/datasource identified on `datasource_id`."
)
datasource_name_description = "The datasource name."
dashboards_description = "A list of dashboards to include this new chart to."
changed_on_description = "The ISO date that the chart was last changed."
slice_url_description = "The URL of the chart."
form_data_description = (
    "Form data from the Explore controls used to form the chart's data query."
)
description_markeddown_description = "Sanitized HTML version of the chart description."
certified_by_description = "Person or group that has certified this chart"
certification_details_description = "Details of the certification"
tags_description = "Tags to be associated with the chart"

openapi_spec_methods_override = {
    "get": {"get": {"summary": "Get a chart detail information"}},
    "get_list": {
        "get": {
            "summary": "Get a list of charts",
            "description": "Gets a list of charts, use Rison or JSON query "
            "parameters for filtering, sorting, pagination and "
            " for selecting specific columns and metadata.",
        }
    },
    "info": {"get": {"summary": "Get metadata information about this API resource"}},
    "related": {
        "get": {
            "description": "Get a list of all possible related entities for a chart. "
            "Use `editors` as the `column_name` parameter"
        }
    },
}


class ChartEntityResponseSchema(Schema):
    """
    Schema for a chart object
    """

    id = fields.Integer(metadata={"description": id_description})
    slice_name = fields.String(metadata={"description": slice_name_description})
    localized_name = fields.String(
        dump_only=True,
        allow_none=True,
        metadata={"description": localized_name_description},
    )
    cache_timeout = fields.Integer(metadata={"description": cache_timeout_description})
    changed_on = fields.DateTime(metadata={"description": changed_on_description})
    description = fields.String(metadata={"description": description_description})
    description_markeddown = fields.String(
        metadata={"description": description_markeddown_description}
    )
    form_data = fields.Dict(metadata={"description": form_data_description})
    slice_url = fields.String(metadata={"description": slice_url_description})
    certified_by = fields.String(metadata={"description": certified_by_description})
    certification_details = fields.String(
        metadata={"description": certification_details_description}
    )


class ChartPostSchema(Schema):
    """
    Schema to add a new chart.
    """

    slice_name = fields.String(
        metadata={"description": slice_name_description},
        required=True,
        validate=[Length(1, 250), utils.validate_not_whitespace_only],
    )
    description = fields.String(
        metadata={"description": description_description}, allow_none=True
    )
    viz_type = fields.String(
        metadata={
            "description": viz_type_description,
            "example": ["bar", "area", "table"],
        },
        validate=Length(0, 250),
    )
    editors = fields.List(
        SubjectReferenceField(metadata={"description": editors_description})
    )
    viewers = fields.List(
        SubjectReferenceField(metadata={"description": viewers_description})
    )
    params = fields.String(
        metadata={"description": params_description},
        allow_none=True,
        validate=utils.validate_json,
    )
    query_context = fields.String(
        metadata={"description": query_context_description},
        allow_none=True,
        validate=utils.validate_query_context_metadata,
    )
    query_context_generation = fields.Boolean(
        metadata={"description": query_context_generation_description}, allow_none=True
    )
    cache_timeout = fields.Integer(
        metadata={"description": cache_timeout_description}, allow_none=True
    )
    datasource_id = fields.Integer(
        metadata={"description": datasource_id_description}, required=True
    )
    datasource_type = fields.String(
        metadata={"description": datasource_type_description},
        validate=validate.OneOf(choices=[ds.value for ds in DatasourceType]),
        required=True,
    )
    datasource_name = fields.String(
        metadata={"description": datasource_name_description}, allow_none=True
    )
    dashboards = fields.List(
        fields.Integer(metadata={"description": dashboards_description})
    )
    certified_by = fields.String(
        metadata={"description": certified_by_description}, allow_none=True
    )
    certification_details = fields.String(
        metadata={"description": certification_details_description}, allow_none=True
    )
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True, validate=utils.validate_external_url)
    uuid = fields.UUID(allow_none=True)


class ChartPutSchema(utils.DiscardIsManagedExternallyMixin, Schema):
    """
    Schema to update or patch a chart
    """

    slice_name = fields.String(
        metadata={"description": slice_name_description},
        allow_none=True,
        # Whitespace-only names are refused by UpdateChartCommand, and only when
        # the name changes: clients resend the stored name, which can be blank.
        validate=Length(0, 250),
    )
    description = fields.String(
        metadata={"description": description_description}, allow_none=True
    )
    viz_type = fields.String(
        metadata={
            "description": viz_type_description,
            "example": ["bar", "area", "table"],
        },
        allow_none=True,
        validate=Length(0, 250),
    )
    editors = fields.List(
        SubjectReferenceField(metadata={"description": editors_description})
    )
    viewers = fields.List(
        SubjectReferenceField(metadata={"description": viewers_description})
    )
    params = fields.String(
        metadata={"description": params_description},
        allow_none=True,
        validate=utils.validate_json,
    )
    query_context = fields.String(
        metadata={"description": query_context_description},
        allow_none=True,
        validate=utils.validate_query_context_metadata,
    )
    query_context_generation = fields.Boolean(
        metadata={"description": query_context_generation_description}, allow_none=True
    )
    # Naive, like the stored column: databases compare an offset-aware value
    # against it differently.
    query_context_basis_changed_on = fields.NaiveDateTime(
        metadata={"description": query_context_basis_changed_on_description},
        allow_none=True,
    )
    cache_timeout = fields.Integer(
        metadata={"description": cache_timeout_description}, allow_none=True
    )
    datasource_id = fields.Integer(
        metadata={"description": datasource_id_description}, allow_none=True
    )
    datasource_type = fields.String(
        metadata={"description": datasource_type_description},
        validate=validate.OneOf(choices=[ds.value for ds in DatasourceType]),
        allow_none=True,
    )
    dashboards = fields.List(
        fields.Integer(metadata={"description": dashboards_description})
    )
    certified_by = fields.String(
        metadata={"description": certified_by_description}, allow_none=True
    )
    certification_details = fields.String(
        metadata={"description": certification_details_description}, allow_none=True
    )
    external_url = fields.String(allow_none=True, validate=utils.validate_external_url)
    tags = fields.List(fields.Integer(metadata={"description": tags_description}))
    uuid = fields.UUID(allow_none=True)
    normalization_changes: fields.Raw = fields.Raw(
        load_only=True,
        allow_none=True,
        metadata={
            "description": (
                "Optional advisory Explore hydration transitions used only to "
                "remove exact automatic normalization changes from human-readable "
                "version history. Invalid metadata is ignored."
            ),
            "type": "array",
            "maxItems": 256,
            "items": {
                "type": "object",
                "required": ["control", "from_present", "to_present"],
                "properties": {
                    "control": {"type": "string", "maxLength": 256},
                    "from_present": {"type": "boolean"},
                    "from_value": {},
                    "to_present": {"type": "boolean"},
                    "to_value": {},
                },
            },
        },
    )


class ChartGetDatasourceObjectDataResponseSchema(Schema):
    datasource_id = fields.Integer(
        metadata={"description": "The datasource identifier"}
    )
    datasource_type = fields.Integer(metadata={"description": "The datasource type"})


class ChartGetDatasourceObjectResponseSchema(Schema):
    label = fields.String(metadata={"description": "The name of the datasource"})
    value = fields.Nested(ChartGetDatasourceObjectDataResponseSchema)


class ChartGetDatasourceResponseSchema(Schema):
    count = fields.Integer(metadata={"description": "The total number of datasources"})
    result = fields.Nested(ChartGetDatasourceObjectResponseSchema)


class ChartCacheScreenshotResponseSchema(Schema):
    cache_key = fields.String(metadata={"description": "The cache key"})
    chart_url = fields.String(metadata={"description": "The url to render the chart"})
    image_url = fields.String(
        metadata={"description": "The url to fetch the screenshot"}
    )
    task_status = fields.String(
        metadata={"description": "The status of the async screenshot"}
    )
    task_updated_at = fields.String(
        metadata={"description": "The timestamp of the last change in status"}
    )


class ChartGetCachedScreenshotResponseSchema(Schema):
    task_status = fields.String(
        metadata={"description": "The status of the async screenshot"}
    )
    task_updated_at = fields.String(
        metadata={"description": "The timestamp of the last change in status"}
    )


class ChartDataColumnSchema(Schema):
    column_name = fields.String(
        metadata={"description": "The name of the target column", "example": "mycol"},
    )
    type = fields.String(
        metadata={"description": "Type of target column", "example": "BIGINT"}
    )


class ChartDataAdhocMetricSchema(Schema):
    """
    Ad-hoc metrics are used to define metrics outside the datasource.
    """

    expressionType = fields.String(  # noqa: N815
        metadata={"description": "Simple or SQL metric", "example": "SQL"},
        required=True,
        validate=validate.OneOf(choices=("SIMPLE", "SQL")),
    )
    aggregate = fields.String(
        metadata={
            "description": "Aggregation operator."
            "Only required for simple expression types."
        },
        validate=validate.OneOf(
            choices=(
                "AVG",
                "COUNT",
                "COUNT_DISTINCT",
                "MAX",
                "MIN",
                "SUM",
                *sorted(EXTENDED_METRIC_AGGREGATES),
            )
        ),
    )
    column = fields.Nested(ChartDataColumnSchema)
    sqlExpression = fields.String(  # noqa: N815
        metadata={
            "description": "The metric as defined by a SQL aggregate expression. "
            "Only required for SQL expression type.",
            "example": "SUM(weight * observations) / SUM(weight)",
        },
    )
    label = fields.String(
        metadata={
            "description": "Label for the metric. Is automatically generated unless"
            "hasCustomLabel is true, in which case label must be defined.",
            "example": "Weighted observations",
        },
    )
    hasCustomLabel = fields.Boolean(  # noqa: N815
        metadata={
            "description": "When false, the label will be automatically generated based "  # noqa: E501
            "on the aggregate expression. When true, a custom label has to be specified.",  # noqa: E501
            "example": True,
        },
    )
    optionName = fields.String(  # noqa: N815
        metadata={
            "description": "Unique identifier. Can be any string value, as long as all "
            "metrics have a unique identifier. If undefined, a random name"
            "will be generated.",
            "example": "metric_aec60732-fac0-4b17-b736-93f1a5c93e30",
        },
    )
    timeGrain = fields.String(  # noqa: N815
        metadata={
            "description": "Optional time grain for temporal filters",
            "example": "PT1M",
        },
    )
    isExtra = fields.Boolean(  # noqa: N815
        metadata={
            "description": "Indicates if the filter has been added by a filter component "  # noqa: E501
            "as opposed to being a part of the original query."
        }
    )


class ChartDataAggregateConfigField(fields.Dict):
    def __init__(self) -> None:
        super().__init__(
            metadata={
                "description": "The keys are the name of the aggregate column to be "
                "created, and the values specify the details of how to apply the "
                "aggregation. If an operator requires additional options, "
                "these can be passed here to be unpacked in the operator call. The "
                "following numpy operators are supported: average, argmin, argmax, "
                "cumsum, cumprod, max, mean, median, nansum, nanmin, nanmax, nanmean, "
                "nanmedian, min, percentile, prod, product, std, sum, var. Any options "
                "required by the operator can be passed to the `options` object.\n"
                "\n"
                "In the example, a new column `first_quantile` is created based on "
                "values in the column `my_col` using the `percentile` operator with "
                "the `q=0.25` parameter.",
                "example": {
                    "first_quantile": {
                        "operator": "percentile",
                        "column": "my_col",
                        "options": {"q": 0.25},
                    }
                },
            },
        )


class ChartDataPostProcessingOperationOptionsSchema(Schema):
    pass


class ChartDataAggregateOptionsSchema(ChartDataPostProcessingOperationOptionsSchema):
    """
    Aggregate operation config.
    """

    groupby = fields.List(
        fields.String(
            allow_none=False,
            metadata={"description": "Columns by which to group by"},
        ),
        # No lower bound: `aggregate()` reads an empty `groupby` as the
        # global-aggregation case, grouping the frame as a whole, and the
        # frontend's `aggregateOperator` emits exactly `groupby: []` for it.
        # A `minItems` constraint here would document that request as invalid.
        # The parameter has no default, though, so it is still required.
        required=True,
    )
    aggregates = ChartDataAggregateConfigField()


class ChartDataRollingOptionsSchema(ChartDataPostProcessingOperationOptionsSchema):
    """
    Rolling operation config.
    """

    columns = fields.Dict(
        metadata={
            "description": "columns on which to perform rolling, mapping source "
            "column to target column. For instance, `{'y': 'y'}` will replace the "
            "column `y` with the rolling value in `y`, while `{'y': 'y2'}` will add "
            "a column `y2` based on rolling values calculated from `y`, leaving the "
            "original column `y` unchanged.",
            "example": {"sales": "weekly_rolling_sales"},
        },
        # `rolling()` takes `columns` positionally with no default, exactly as
        # it takes `rolling_type`, which this schema already marks required.
        required=True,
    )
    rolling_type = fields.String(
        metadata={
            "description": "Type of rolling window. Any numpy function will work.",
            "example": "percentile",
        },
        validate=validate.OneOf(
            choices=(
                "average",
                "argmin",
                "argmax",
                "cumsum",
                "cumprod",
                "max",
                "mean",
                "median",
                "nansum",
                "nanmin",
                "nanmax",
                "nanmean",
                "nanmedian",
                "nanpercentile",
                "min",
                "percentile",
                "prod",
                "product",
                "std",
                "sum",
                "var",
            )
        ),
        required=True,
    )
    window = fields.Integer(
        metadata={
            "description": "Size of the rolling window in days.",
            "example": 7,
            "min": 1,
            "max": 10000,
        },
        required=True,
        validate=[
            Range(
                min=1,
                max=10000,
                error=_("`window` must be between 1 and 10000"),
            )
        ],
    )
    rolling_type_options = fields.Dict(
        metadata={
            "description": "Optional options to pass to rolling method. Needed for "
            "e.g. quantile operation.",
            "example": {},
        },
    )
    center = fields.Boolean(
        metadata={
            "description": "Should the label be at the center of the window."
            "Default: `false`",
            "example": False,
        },
    )
    win_type = fields.String(
        metadata={
            "description": "Type of window function. See "
            "[SciPy window functions](https://docs.scipy.org/doc/scipy/reference "
            "/signal.windows.html#module-scipy.signal.windows) "
            "for more details. Some window functions require passing "
            "additional parameters to `rolling_type_options`. For instance, "
            "to use `gaussian`, the parameter `std` needs to be provided."
            ""
        },
        validate=validate.OneOf(
            choices=(
                "boxcar",
                "triang",
                "blackman",
                "hamming",
                "bartlett",
                "parzen",
                "bohman",
                "blackmanharris",
                "nuttall",
                "barthann",
                "kaiser",
                "gaussian",
                "general_gaussian",
                "slepian",
                "exponential",
            )
        ),
    )
    min_periods = fields.Integer(
        metadata={
            "description": "The minimum amount of periods required for a row to be "
            "included in the result set.",
            "example": 7,
        },
    )


class ChartDataSelectOptionsSchema(ChartDataPostProcessingOperationOptionsSchema):
    """
    Sort operation config.
    """

    columns = fields.List(
        fields.String(),
        metadata={
            "description": "Columns which to select from the input data, in the desired "  # noqa: E501
            "order. If columns are renamed, the original column name should be "
            "referenced here.",
            "example": ["country", "gender", "age"],
        },
    )
    exclude = fields.List(
        fields.String(),
        metadata={
            "description": "Columns to exclude from selection.",
            "example": ["my_temp_column"],
        },
    )
    rename = fields.List(
        fields.Dict(),
        metadata={
            "description": "columns which to rename, mapping source column to target "
            "column. For instance, `{'y': 'y2'}` will rename the column `y` to `y2`.",
            "example": [{"age": "average_age"}],
        },
    )


class ChartDataSortOptionsSchema(ChartDataPostProcessingOperationOptionsSchema):
    """
    Sort operation config.
    """

    is_sort_index = fields.Boolean(
        metadata={
            "description": "Whether to sort by the index rather than by column values.",
            "example": True,
        },
    )
    by = fields.Raw(
        # TODO: add correct union type once supported by Marshmallow
        metadata={
            "description": "Name, or list of names, of the columns to sort by. "
            "Ignored when `is_sort_index` is set.",
            "example": "country",
        },
    )
    ascending = fields.Raw(
        # TODO: add correct union type once supported by Marshmallow
        metadata={
            "description": "Sort ascending (the default) or descending. A list of "
            "booleans may be given to set the direction per entry in `by`.",
            "example": True,
        },
    )


class ChartDataContributionOptionsSchema(ChartDataPostProcessingOperationOptionsSchema):
    """
    Contribution operation config.
    """

    orientation = fields.String(
        metadata={
            "description": "Should cell values be calculated across the row or column.",
            "example": "row",
        },
        required=True,
        validate=validate.OneOf(
            choices=[val.value for val in PostProcessingContributionOrientation]
        ),
    )


class ChartDataProphetOptionsSchema(ChartDataPostProcessingOperationOptionsSchema):
    """
    Prophet operation config.
    """

    time_grain = fields.String(
        metadata={
            "description": "Time grain used to specify time period increments in "
            "prediction. Supports "
            "[ISO 8601](https://en.wikipedia.org/wiki/ISO_8601#Durations) durations.",
            "example": "P1D",
        },
        validate=validate.OneOf(choices=get_prophet_time_grain_choices()),
        required=True,
    )
    periods = fields.Integer(
        metadata={
            "description": "Time periods (in units of `time_grain`) to predict into "
            "the future",
            "example": 7,
            "min": 1,
            "max": DEFAULT_MAX_PROPHET_PERIODS,
        },
        validate=validate_prophet_periods,
        required=True,
    )
    confidence_interval = fields.Float(
        metadata={
            "description": "Width of predicted confidence interval",
            "example": 0.8,
        },
        validate=[
            Range(
                min=0,
                max=1,
                min_inclusive=False,
                max_inclusive=False,
                error=_("`confidence_interval` must be between 0 and 1 (exclusive)"),
            )
        ],
        required=True,
    )
    yearly_seasonality = fields.Raw(
        # TODO: add correct union type once supported by Marshmallow
        metadata={
            "description": "Should yearly seasonality be applied. "
            "An integer value will specify Fourier order of seasonality, `None` will "
            "automatically detect seasonality.",
            "example": False,
        },
    )
    weekly_seasonality = fields.Raw(
        # TODO: add correct union type once supported by Marshmallow
        metadata={
            "description": "Should weekly seasonality be applied. "
            "An integer value will specify Fourier order of seasonality, `None` will "
            "automatically detect seasonality.",
            "example": False,
        },
    )
    daily_seasonality = fields.Raw(
        # TODO: add correct union type once supported by Marshmallow
        metadata={
            "description": "Should daily seasonality be applied. "
            "An integer value will specify Fourier order of seasonality, `None` will "
            "automatically detect seasonality.",
            "example": False,
        },
    )
    index = fields.String(
        metadata={
            "description": "Name of the column holding the x-axis data. Defaults to "
            "`__timestamp`.",
            "example": "__timestamp",
        },
    )


class ChartDataBoxplotOptionsSchema(ChartDataPostProcessingOperationOptionsSchema):
    """
    Boxplot operation config.
    """

    density_points = fields.Integer(
        strict=True,
        allow_none=True,
        validate=Range(min=DENSITY_POINTS_MIN, max=DENSITY_POINTS_MAX),
        metadata={
            "description": "Number of density curve points per group and metric. "
            "Omit or use null to keep ordinary boxplot output. "
            "Violin chart requests use 100 points.",
            "example": 100,
        },
    )
    density_bandwidth = fields.Float(
        validate=Range(min=DENSITY_BANDWIDTH_MIN, max=DENSITY_BANDWIDTH_MAX),
        metadata={
            "description": "Multiplier on the automatically chosen density bandwidth. "
            "Defaults to 1.0 and is used only when density_points is supplied.",
            "example": DENSITY_BANDWIDTH_DEFAULT,
        },
    )

    groupby = fields.List(
        fields.String(
            metadata={"description": "Columns by which to group the query."},
        ),
        allow_none=True,
    )

    metrics = fields.List(
        fields.Raw(),
        metadata={
            "description": "Aggregate expressions. Metrics can be passed as both "
            "references to datasource metrics (strings), or ad-hoc metrics"
            "which are defined only within the query object. See "
            "`ChartDataAdhocMetricSchema` for the structure of ad-hoc metrics. "
            "When metrics is undefined or null, the query is executed without a groupby. "  # noqa: E501
            "However, when metrics is an array (length >= 0), a groupby clause is added "  # noqa: E501
            "to the query."
        },
        allow_none=True,
    )

    whisker_type = fields.String(
        metadata={
            "description": "Whisker type. Any numpy function will work.",
            "example": "tukey",
        },
        validate=validate.OneOf(
            choices=([val.value for val in PostProcessingBoxplotWhiskerType])
        ),
        required=True,
    )

    percentiles = fields.Tuple(
        (
            fields.Float(
                metadata={"description": "Lower percentile"},
                validate=[
                    Range(
                        min=0,
                        max=100,
                        min_inclusive=False,
                        max_inclusive=False,
                        error=_(
                            "lower percentile must be greater than 0 and less "
                            "than 100. Must be lower than upper percentile."
                        ),
                    ),
                ],
            ),
            fields.Float(
                metadata={"description": "Upper percentile"},
                validate=[
                    Range(
                        min=0,
                        max=100,
                        min_inclusive=False,
                        max_inclusive=False,
                        error=_(
                            "upper percentile must be greater than 0 and less "
                            "than 100. Must be higher than lower percentile."
                        ),
                    ),
                ],
            ),
        ),
        metadata={
            "description": "Upper and lower percentiles for percentile whisker type.",
            "example": [1, 99],
        },
    )


class ChartDataPivotOptionsSchema(ChartDataPostProcessingOperationOptionsSchema):
    """
    Pivot operation config.
    """

    index = fields.List(
        fields.String(allow_none=False),
        metadata={
            "description": "Columns to group by on the table index (=rows)",
        },
        # `pivot()` rejects an empty index ("Pivot operation requires at least
        # one index"), so the schema has to say so. The previous `minLength`
        # metadata did neither: it is not a validator, and arrays use
        # `minItems` in OpenAPI.
        validate=Length(min=1),
        required=True,
    )
    columns = fields.List(
        fields.String(allow_none=False),
        metadata={"description": "Columns to group by on the table columns"},
    )
    # `fields.Number` became abstract in marshmallow 4; use `Float`, which
    # preserves the previous "any numeric value" semantics for this field.
    metric_fill_value = fields.Float(
        metadata={
            "description": "Value to replace missing values with in "
            "aggregate calculations."
        },
    )
    column_fill_value = fields.String(
        metadata={"description": "Value to replace missing pivot columns names with."}
    )
    drop_missing_columns = fields.Boolean(
        metadata={
            "description": "Do not include columns whose entries are all missing "
            "(default: `true`)."
        },
    )
    marginal_distributions = fields.Boolean(
        metadata={"description": "Add totals for row/column. (default: `false`)"},
    )
    marginal_distribution_name = fields.String(
        metadata={
            "description": "Name of marginal distribution row/column. (default: `All`)"
        },
    )
    aggregates = ChartDataAggregateConfigField()


class ChartDataGeohashDecodeOptionsSchema(
    ChartDataPostProcessingOperationOptionsSchema
):
    """
    Geohash decode operation config.
    """

    geohash = fields.String(
        metadata={"description": "Name of source column containing geohash string"},
        required=True,
    )
    latitude = fields.String(
        metadata={"description": "Name of target column for decoded latitude"},
        required=True,
    )
    longitude = fields.String(
        metadata={"description": "Name of target column for decoded longitude"},
        required=True,
    )


class ChartDataGeohashEncodeOptionsSchema(
    ChartDataPostProcessingOperationOptionsSchema
):
    """
    Geohash encode operation config.
    """

    latitude = fields.String(
        metadata={"description": "Name of source latitude column"},
        required=True,
    )
    longitude = fields.String(
        metadata={"description": "Name of source longitude column"},
        required=True,
    )
    geohash = fields.String(
        metadata={"description": "Name of target column for encoded geohash string"},
        required=True,
    )


class ChartDataGeodeticParseOptionsSchema(
    ChartDataPostProcessingOperationOptionsSchema
):
    """
    Geodetic point string parsing operation config.
    """

    geodetic = fields.String(
        metadata={
            "description": "Name of source column containing geodetic point strings"
        },
        required=True,
    )
    latitude = fields.String(
        metadata={"description": "Name of target column for decoded latitude"},
        required=True,
    )
    longitude = fields.String(
        metadata={"description": "Name of target column for decoded longitude"},
        required=True,
    )
    altitude = fields.String(
        metadata={
            "description": "Name of target column for decoded altitude. If omitted, "
            "altitude information in geodetic string is ignored."
        },
    )


class ChartDataPostProcessingOperationSchema(Schema):
    # OPERATIONS excludes escape_separator/unescape_separator: those are
    # internal str -> str helpers used by flatten, not DataFrame
    # post-processing operations, so dispatching one against a DataFrame
    # raises a confusing TypeError instead of the intended clean validation
    # error. No field-level `validate=` here: it would run before, and thus
    # reject, any EXTRA_PANDAS_POSTPROCESSING_OPS-registered custom
    # operation, which `validate_operation` below is responsible for
    # allowing.
    _builtin_ops = pandas_postprocessing.OPERATIONS

    operation = fields.String(
        metadata={
            "description": "Post processing operation type",
            "example": "aggregate",
        },
        required=True,
    )

    @validates("operation")
    def validate_operation(self, value: str, **kwargs: object) -> None:
        # Built-in operations validate without reading the config, so schemas can
        # still be loaded outside of an app context.
        if value in self._builtin_ops:
            return

        try:
            extra = current_app.config.get("EXTRA_PANDAS_POSTPROCESSING_OPS", [])
        except RuntimeError:
            # Outside app context, only built-in operations are known
            extra = []

        allowed = set(self._builtin_ops) | set(
            pandas_postprocessing.build_extra_ops_map(extra)
        )
        if value not in allowed:
            raise ValidationError(
                f"Must be one of: {sorted(allowed)!r}.",
            )

    options = fields.Dict(
        metadata={
            "description": "Options specifying how to perform the operation. Please "
            "refer to the respective post processing operation option schemas. "
            "For example, `ChartDataPostProcessingOperationOptions` specifies "
            "the required options for the pivot operation.",
            "example": {
                "groupby": ["country", "gender"],
                "aggregates": {
                    "age_q1": {
                        "operator": "percentile",
                        "column": "age",
                        "options": {"q": 0.25},
                    },
                    "age_mean": {
                        "operator": "mean",
                        "column": "age",
                    },
                },
            },
        },
    )


class ChartDataFilterSchema(Schema):
    col = fields.Raw(
        metadata={
            "description": "The column to filter by. Can be either a string (physical or "  # noqa: E501
            "saved expression) or an object (adhoc column)",
            "example": "country",
        },
        required=True,
    )
    op = fields.String(  # pylint: disable=invalid-name
        metadata={"description": "The comparison operator.", "example": "IN"},
        validate=utils.OneOfCaseInsensitive(
            choices=[filter_op.value for filter_op in FilterOperator]
        ),
        required=True,
    )
    val = fields.Raw(
        metadata={
            "description": "The value or values to compare against. Can be a string, "
            "integer, decimal, None or list, depending on the operator.",
            "example": ["China", "France", "Japan"],
        },
        allow_none=True,
    )
    grain = fields.String(
        metadata={
            "description": "Optional time grain for temporal filters. Omit it to "
            "use the dimension's default; null compares the native value.",
            "example": "PT1M",
        },
        allow_none=True,
    )
    isExtra = fields.Boolean(  # noqa: N815
        metadata={
            "description": "Indicates if the filter has been added by a filter "
            "component as opposed to being a part of the original query."
        }
    )


class ChartDataExtrasSchema(Schema):
    dimension_grains: fields.Dict = fields.Dict(
        keys=fields.String(),
        values=fields.String(allow_none=True),
        metadata={
            "description": "Explicit semantic dimension grains; null selects native."
        },
    )
    semantic_selection_version: fields.String = fields.String(
        allow_none=True,
        metadata={
            "description": "Identity encoding used for semantic member selections."
        },
    )
    relative_start = fields.String(
        metadata={
            "description": "Start time for relative time deltas. "
            'Default: `config["DEFAULT_RELATIVE_START_TIME"]`'
        },
        validate=validate.OneOf(choices=("today", "now")),
    )
    relative_end = fields.String(
        metadata={
            "description": "End time for relative time deltas. "
            'Default: `config["DEFAULT_RELATIVE_START_TIME"]`'
        },
        validate=validate.OneOf(choices=("today", "now")),
    )
    where = fields.String(
        metadata={
            "description": "WHERE clause to be added to queries using AND operator."
        },
    )
    having = fields.String(
        metadata={
            "description": "HAVING clause to be added to aggregate queries using "
            "AND operator."
        },
    )
    time_grain_sqla = fields.String(
        metadata={
            "description": "To what level of granularity should the temporal column be "
            "aggregated. Supports "
            "[ISO 8601](https://en.wikipedia.org/wiki/ISO_8601#Durations) durations.",
            "example": "P1D",
        },
        validate=validate_time_grain_sqla,
        allow_none=True,
    )
    instant_time_comparison_range = fields.String(
        metadata={
            "description": "This is only set using the new time comparison controls "
            "that is made available in some plugins behind the experimental "
            "feature flag."
        },
        allow_none=True,
    )
    column_order = fields.List(
        fields.String(),
        metadata={
            "description": (
                "Ordered list of column names for result ordering. "
                "Used to preserve user's column reordering (including mixed "
                "dimension columns and metrics)"
            )
        },
        allow_none=True,
    )
    transpile_to_dialect = fields.Boolean(
        metadata={
            "description": "If true, WHERE/HAVING clauses will be transpiled to the "
            "target database dialect using SQLGlot."
        },
        allow_none=True,
    )


class AnnotationLayerSchema(Schema):
    annotationType = fields.String(  # noqa: N815
        metadata={"description": "Type of annotation layer"},
        validate=validate.OneOf(choices=[ann.value for ann in AnnotationType]),
    )
    color = fields.String(
        metadata={"description": "Layer color"},
        allow_none=True,
    )
    descriptionColumns = fields.List(  # noqa: N815
        fields.String(),
        metadata={
            "description": "Columns to use as the description. If none are provided, "
            "all will be shown."
        },
    )
    hideLine = fields.Boolean(  # noqa: N815
        metadata={
            "description": "Should line be hidden. Only applies to line annotations"
        },
        allow_none=True,
    )
    intervalEndColumn = fields.String(  # noqa: N815
        metadata={
            "description": "Column containing end of interval. "
            "Only applies to interval layers"
        },
        allow_none=True,
    )
    name = fields.String(metadata={"description": "Name of layer"}, required=True)
    opacity = fields.String(
        metadata={"description": "Opacity of layer"},
        validate=validate.OneOf(
            choices=("", "opacityLow", "opacityMedium", "opacityHigh"),
        ),
        allow_none=True,
        required=False,
    )
    overrides = fields.Dict(
        keys=fields.String(
            metadata={"description": "Name of property to be overridden"},
            validate=validate.OneOf(
                choices=(
                    "filters",
                    "granularity",
                    "time_grain_sqla",
                    "time_range",
                    "time_shift",
                ),
            ),
        ),
        values=fields.Raw(allow_none=True),
        metadata={
            "description": "Properties of the source chart to override. A null "
            "value inherits the property from the chart drawing the layer; "
            "`filters` only accepts null, which applies that chart's dashboard "
            "filters to the source chart."
        },
        allow_none=True,
    )
    show = fields.Boolean(
        metadata={"description": "Should the layer be shown"}, required=True
    )
    showLabel = fields.Boolean(  # noqa: N815
        metadata={"description": "Should the label always be shown"},
        allow_none=True,
    )
    showMarkers = fields.Boolean(  # noqa: N815
        metadata={
            "description": "Should markers be shown. Only applies to line annotations."
        },
        required=True,
    )
    sourceType = fields.String(  # noqa: N815
        metadata={"description": "Type of source for annotation data"},
        validate=validate.OneOf(
            choices=(
                "",
                "line",
                "NATIVE",
                "table",
            )
        ),
    )
    style = fields.String(
        metadata={"description": "Line style. Only applies to time-series annotations"},
        validate=validate.OneOf(
            choices=(
                "dashed",
                "dotted",
                "solid",
                "longDashed",
            )
        ),
    )
    timeColumn = fields.String(  # noqa: N815
        metadata={"description": "Column with event date or interval start date"},
        allow_none=True,
    )
    titleColumn = fields.String(  # noqa: N815
        metadata={"description": "Column with title"},
        allow_none=True,
    )
    width = fields.Float(
        metadata={"description": "Width of annotation line"},
        validate=[
            Range(
                min=0,
                min_inclusive=True,
                error=_("`width` must be greater or equal to 0"),
            )
        ],
    )
    value = fields.Raw(
        metadata={
            "description": "For formula annotations, this contains the formula. "
            "For other types, this is the primary key of the source object."
        },
        required=True,
    )

    @validates_schema
    def validate_filters_override(self, data: dict[str, Any], **kwargs: Any) -> None:
        """Reject a ``filters`` override that carries filters of its own.

        The key only opts the layer in to the dashboard filters of the chart
        drawing it, so the filters a layer runs with stay the ones that chart
        was given.
        """
        if (data.get("overrides") or {}).get("filters") is not None:
            raise ValidationError(
                {"overrides": [_("The `filters` override only accepts null")]}
            )


class ChartDataDatasourceSchema(Schema):
    description = "Chart datasource"
    id = Union(
        [fields.Integer(), fields.UUID()],
        metadata={"description": "Datasource id or uuid"},
        required=True,
    )
    type = fields.String(
        metadata={"description": "Datasource type"},
        required=True,
        validate=validate.OneOf(choices=[ds.value for ds in DatasourceType]),
    )


class ChartDataQueryObjectSchema(Schema):
    class Meta:  # pylint: disable=too-few-public-methods
        unknown = EXCLUDE

    datasource = fields.Nested(ChartDataDatasourceSchema, allow_none=True)
    result_type = fields.Enum(ChartDataResultType, by_value=True, allow_none=True)

    annotation_layers = fields.List(
        fields.Nested(AnnotationLayerSchema),
        metadata={"description": "Annotation layers to apply to chart"},
        allow_none=True,
    )
    applied_time_extras = fields.Dict(
        metadata={
            "description": "A mapping of temporal extras that have been applied to "
            "the query",
            "example": {"__time_range": "1 year ago : now"},
        },
        allow_none=True,
    )
    apply_fetch_values_predicate = fields.Boolean(
        metadata={
            "description": "Add fetch values predicate (where clause) to query "
            "if defined in datasource"
        },
        allow_none=True,
    )
    filters = fields.List(fields.Nested(ChartDataFilterSchema), allow_none=True)
    granularity = fields.String(
        metadata={"description": "Name of temporal column used for time filtering. "},
        allow_none=True,
    )
    granularity_sqla = fields.String(
        metadata={
            "description": "Name of temporal column used for time filtering for SQL "
            "datasources. This field is deprecated, use `granularity` "
            "instead.",
            "deprecated": True,
        },
        allow_none=True,
    )
    groupby = fields.List(
        fields.Raw(),
        metadata={
            "description": "Columns by which to group the query. "
            "This field is deprecated, use `columns` instead."
        },
        allow_none=True,
    )
    metrics = fields.List(
        fields.Raw(),
        metadata={
            "description": "Aggregate expressions. Metrics can be passed as both "
            "references to datasource metrics (strings), or ad-hoc metrics"
            "which are defined only within the query object. See "
            "`ChartDataAdhocMetricSchema` for the structure of ad-hoc metrics."
        },
        allow_none=True,
    )
    post_processing = fields.List(
        fields.Nested(ChartDataPostProcessingOperationSchema, allow_none=True),
        allow_none=True,
        metadata={
            "description": "Post processing operations to be applied to the result set. "  # noqa: E501
            "Operations are applied to the result set in sequential order."
        },
    )
    time_range = fields.String(
        metadata={
            "description": "A time rage, either expressed as a colon separated string "
            "`since : until` or human readable freeform. Valid formats for "
            "`since` and `until` are: \n"
            "- ISO 8601\n"
            "- X days/years/hours/day/year/weeks\n"
            "- X days/years/hours/day/year/weeks ago\n"
            "- X days/years/hours/day/year/weeks from now\n"
            "\n"
            "Additionally, the following freeform can be used:\n"
            "\n"
            "- Last day\n"
            "- Last week\n"
            "- Last month\n"
            "- Last quarter\n"
            "- Last year\n"
            "- No filter\n"
            "- Last X seconds/minutes/hours/days/weeks/months/years\n"
            "- Next X seconds/minutes/hours/days/weeks/months/years\n",
            "example": "Last week",
        },
        allow_none=True,
    )
    time_shift = fields.String(
        metadata={
            "description": "A human-readable date/time shift, applied per row "
            "as calendar arithmetic (e.g. `1 month ago`). An empty value "
            "applies no shift. Please refer to "
            "[parsedatetime](https://github.com/bear/parsedatetime) "
            "documentation for details on valid values."
        },
        allow_none=True,
    )
    is_timeseries = fields.Boolean(
        metadata={"description": "Is the `query_object` a timeseries."},
        allow_none=True,
    )
    series_columns = fields.List(
        fields.Raw(),
        metadata={
            "description": "Columns to use when limiting series count. "
            "All columns must be present in the `columns` property. "
            "Requires `series_limit` and `series_limit_metric` to be set."
        },
        allow_none=True,
    )
    series_limit = fields.Integer(
        metadata={
            "description": "Maximum number of series. "
            "Requires `series` and `series_limit_metric` to be set."
        },
        allow_none=True,
    )
    series_limit_metric = fields.Raw(
        metadata={
            "description": "Metric used to limit timeseries queries by. "
            "Requires `series` and `series_limit` to be set."
        },
        allow_none=True,
    )
    group_others_when_limit_reached = fields.Boolean(
        metadata={
            "description": "When true, groups remaining series into an 'Others' "
            "category when series limit is reached. Prevents incomplete data."
        },
        load_default=False,
        allow_none=True,
    )
    grouping_sets = fields.List(
        fields.List(fields.String()),
        metadata={
            "description": "Rollup levels for non-additive totals: each entry is "
            "the list of groupby columns to group at that level (e.g. the empty "
            "list is the grand total). When set and the engine supports it, the "
            "levels are computed in a single GROUPING SETS query.",
        },
        load_default=None,
        allow_none=True,
    )
    timeseries_limit = fields.Integer(
        metadata={
            "description": "Maximum row count for timeseries queries. "
            "This field is deprecated, use `series_limit` instead."
            "Default: `0`"
        },
        allow_none=True,
    )
    timeseries_limit_metric = fields.Raw(
        metadata={
            "description": "Metric used to limit timeseries queries by. "
            "This field is deprecated, use `series_limit_metric` instead."
        },
        allow_none=True,
    )
    row_limit = fields.Integer(
        metadata={
            "description": "Maximum row count (0=disabled). "
            'Default: `config["ROW_LIMIT"]`'
        },
        allow_none=True,
        validate=[
            Range(min=0, error=_("`row_limit` must be greater than or equal to 0"))
        ],
    )
    row_offset = fields.Integer(
        metadata={"description": "Number of rows to skip. Default: `0`"},
        allow_none=True,
        validate=[
            Range(min=0, error=_("`row_offset` must be greater than or equal to 0"))
        ],
    )
    order_desc = fields.Boolean(
        metadata={"description": "Reverse order. Default: `false`"},
        allow_none=True,
    )
    extras = fields.Nested(
        ChartDataExtrasSchema,
        metadata={"description": "Extra parameters to add to the query."},
        allow_none=True,
    )
    columns = fields.List(
        fields.Raw(),
        metadata={"description": "Columns which to select in the query."},
        allow_none=True,
    )
    orderby = fields.List(
        fields.Tuple(
            (
                fields.Raw(
                    validate=[
                        Length(min=1, error=_("orderby column must be populated"))
                    ],
                    allow_none=False,
                ),
                fields.Boolean(),
            )
        ),
        metadata={
            "description": "Expects a list of lists where the first element is the "
            "column name which to sort by, and the second element is a boolean.",
            "example": [("my_col_1", False), ("my_col_2", True)],
        },
        allow_none=True,
    )
    where = fields.String(
        metadata={
            "description": "WHERE clause to be added to queries using AND operator."
            "This field is deprecated and should be passed to `extras`.",
            "deprecated": True,
        },
        allow_none=True,
    )
    having = fields.String(
        metadata={
            "description": "HAVING clause to be added to aggregate queries using "
            "AND operator. This field is deprecated and should be passed "
            "to `extras`.",
            "deprecated": True,
        },
        allow_none=True,
    )
    url_params = fields.Dict(
        metadata={
            "description": "Optional query parameters passed to a dashboard or Explore "
            " view"
        },
        keys=fields.String(metadata={"description": "The query parameter"}),
        values=fields.String(
            metadata={"description": "The value of the query parameter"}
        ),
        allow_none=True,
    )
    is_rowcount = fields.Boolean(
        metadata={"description": "Should the rowcount of the actual query be returned"},
        allow_none=True,
    )
    is_window_totals = fields.Boolean(
        metadata={
            "description": "Return the sum of each metric over the first "
            "`row_limit` rows of the query. Used as the denominator of "
            "percentages over the row limit when the chart is paged; see the "
            "`window_row_limit` option of the `contribution` post-processing "
            "operation."
        },
        allow_none=True,
    )
    time_offsets = fields.List(
        fields.String(),
        allow_none=True,
    )
    time_compare_full_range = fields.Boolean(
        required=False,
        allow_none=True,
        metadata={
            "description": (
                "When using a time comparison (time_offsets), plot each shifted "
                "series across its full time range instead of truncating it to the "
                "main series' range. Useful for comparing a partial current period "
                "against complete prior periods."
            )
        },
    )

    @post_load
    def rename_deprecated_fields(
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        _renames = (
            ("groupby", "columns"),
            ("granularity_sqla", "granularity"),
            ("timeseries_limit", "series_limit"),
            ("timeseries_limit_metric", "series_limit_metric"),
        )
        for old, new in _renames:
            value = data.pop(old, None)
            if value or value == 0:
                data[new] = value
        return data

    force_nonce = fields.String(
        metadata={
            "description": "Per-query forced-refresh idempotency token: the async "
            "task's UUID (as returned in the 202 `task_ids`, in query order). Sent "
            "on the synchronous read-back of a forced refresh so it reads the "
            "result the task warmed instead of recomputing. Because the token is "
            "the task's identity, concurrent refreshes joining the same shared task "
            "read back under the same token. Ignored when `force` is false."
        },
        required=False,
        allow_none=True,
    )


class ChartDataStopSchema(Schema):
    """Request body for POST /api/v1/chart/data/stop."""

    client_id = fields.String(
        required=True,
        validate=Length(min=1, max=64),
        metadata={
            "description": "The `client_id` sent with the chart-data request whose "
            "query should be cancelled. Resolved within the requesting user's own "
            "in-flight queries only."
        },
    )


class ChartDataQueryContextSchema(Schema):
    query_context_factory: QueryContextFactory | None = None
    # Both fields are required: QueryContextFactory.create() takes them as
    # required keyword-only arguments, so a payload missing either one cannot
    # build a QueryContext. Declaring them required makes schema.load() raise
    # a ValidationError (HTTP 400) instead of letting the post_load hook raise
    # a raw TypeError (HTTP 500).
    datasource = fields.Nested(ChartDataDatasourceSchema, required=True)
    queries = fields.List(fields.Nested(ChartDataQueryObjectSchema), required=True)
    custom_cache_timeout = fields.Integer(
        metadata={"description": "Override the default cache timeout"},
        required=False,
        allow_none=True,
    )

    force = fields.Boolean(
        metadata={
            "description": "Should the queries be forced to load from the source. "
            "Default: `false`"
        },
        allow_none=True,
    )

    force_nonce = fields.String(
        metadata={
            "description": "Forced-refresh idempotency token for a single-query "
            "request: the async task's UUID (as returned in the 202 `task_ids`). "
            "Sent on the synchronous read-back of a forced refresh so it reads the "
            "result the task warmed instead of recomputing; concurrent refreshes "
            "joining the same shared task read back under the same token. Multi-query "
            "requests set the per-query `force_nonce` on each query instead. Ignored "
            "when `force` is false."
        },
        required=False,
        allow_none=True,
    )

    client_id = fields.String(
        metadata={
            "description": "Client-generated id identifying this chart query run. "
            "When the database supports query cancellation, it lets the client "
            "stop the running query via POST /api/v1/chart/data/stop. Scoped to "
            "the requesting user, so it can never address another user's query."
        },
        required=False,
        allow_none=True,
        validate=Length(max=64),
    )

    result_type = fields.Enum(ChartDataResultType, by_value=True)
    result_format = fields.Enum(
        ChartDataResultFormat,
        by_value=True,
        # Arrow is served only by the datasource query endpoint;
        # ``_send_chart_response`` has no Arrow branch. Rejecting it here fails
        # fast, rather than executing the query and only then returning
        # "Unsupported result_format".
        validate=NoneOf(
            [ChartDataResultFormat.ARROW],
            error=(
                "result_format 'arrow' is not supported by this endpoint; use "
                "POST /api/v1/datasource/<type>/<id>/query."
            ),
        ),
    )

    form_data = fields.Raw(allow_none=True, required=False)

    async_mode = fields.Boolean(
        metadata={
            "description": "Opt this request into asynchronous execution on the "
            "Global Task Framework (requires the GLOBAL_ASYNC_QUERIES feature "
            "flag). When true the response is HTTP 202 with the query task ids to "
            "poll; when absent or false the query runs synchronously (HTTP 200). "
            "Default: `false`."
        },
        required=False,
        allow_none=True,
    )

    tab_id = fields.String(
        metadata={
            "description": "Opaque per-browser-tab id (see the frontend `getTabId`). "
            "On an async request it ref-counts this tab as a consumer of the shared "
            "chart-data task so a cancel/navigate-away from one tab doesn't abort a "
            "task another tab still awaits. Read by the API as a request-level "
            "routing hint; not part of the query context."
        },
        required=False,
        allow_none=True,
    )

    # pylint: disable=unused-argument
    @post_load
    def make_query_context(self, data: dict[str, Any], **kwargs: Any) -> QueryContext:
        # ``async_mode`` and ``tab_id`` are request-level hints (read by the API to
        # decide sync vs async and to route the per-tab subscription), not part of
        # the QueryContext, so drop them before building one.
        data.pop("async_mode", None)
        data.pop("tab_id", None)
        query_context = self.get_query_context_factory().create(**data)
        return query_context

    def get_query_context_factory(self) -> QueryContextFactory:
        if self.query_context_factory is None:
            # pylint: disable=import-outside-toplevel
            from superset.common.query_context_factory import QueryContextFactory

            self.query_context_factory = QueryContextFactory()
        return self.query_context_factory


class AnnotationDataSchema(Schema):
    columns = fields.List(
        fields.String(),
        metadata={
            "description": "Columns available in the annotation result. Only "
            "present on a native (Superset) annotation layer."
        },
    )
    records = fields.List(
        fields.Dict(
            keys=fields.String(),
        ),
        metadata={"description": "Records mapping each column name to its value"},
        required=True,
    )
    rejected_filter_columns = fields.List(
        fields.String(),
        metadata={
            "description": "Columns of dashboard filters the layer skipped: "
            "for a chart-sourced layer, filters on columns its source dataset "
            "lacks; for a Superset annotation layer, filters with an operator "
            "annotation dimensions cannot be matched on. Only present on a "
            "layer whose `overrides` inherit the dashboard filters of the "
            "chart drawing it."
        },
    )


class ChartDataQueryTimingSchema(Schema):
    """Schema for the versioned per-query timing phases."""

    query_planning_ms = fields.Float(required=True, allow_none=True)
    cache_resolution_ms = fields.Float(required=True, allow_none=True)
    data_acquisition_ms = fields.Float(required=True, allow_none=True)
    payload_assembly_ms = fields.Float(required=True, allow_none=True)
    total_ms = fields.Float(required=True)


class ChartDataTimingSchema(Schema):
    """Schema for the versioned query lifecycle timing breakdown."""

    version = fields.Integer(
        required=True,
        validate=validate.Equal(CHART_DATA_TIMING_VERSION),
    )
    query = fields.Nested(ChartDataQueryTimingSchema, required=True)


class ChartDataResponseResult(Schema):
    annotation_data = fields.Dict(
        keys=fields.String(metadata={"description": "Annotation layer name"}),
        values=fields.Nested(AnnotationDataSchema),
        metadata={"description": "All requested annotation data, by layer name"},
        allow_none=True,
    )
    cache_key = fields.String(
        metadata={"description": "Unique cache key for query object"},
        required=True,
        allow_none=True,
    )
    cached_dttm = fields.String(
        metadata={"description": "Cache timestamp"},
        required=True,
        allow_none=True,
    )
    queried_dttm = fields.String(
        metadata={
            "description": "UTC timestamp when the query was executed (ISO 8601 format)"
        },
        required=True,
        allow_none=True,
    )
    cache_timeout = fields.Integer(
        metadata={
            "description": "Cache timeout in following order: custom timeout, datasource "  # noqa: E501
            "timeout, cache default timeout, config default cache timeout."
        },
        required=True,
        allow_none=True,
    )
    error = fields.String(
        metadata={"description": "Error"},
        allow_none=True,
    )
    is_cached: fields.Boolean = fields.Boolean(
        metadata={
            "description": "True for a result cache hit. A miss or forced refresh "
            "can return null."
        },
        required=True,
        allow_none=True,
    )
    semantic_cache_status: fields.String = fields.String(
        metadata={
            "description": "Semantic containment cache provenance of this "
            "query: HIT when every semantic query behind it was served from "
            "containment, MISS when none was, MIXED when only some were "
            "(for example a time-comparison offset)."
        },
        validate=validate.OneOf([status.value for status in SemanticCacheStatus]),
        required=False,
        allow_none=True,
    )
    query = fields.String(
        metadata={
            "description": "The executed query statement. May be absent when "
            "validation errors occur."
        },
        required=False,
        allow_none=True,
    )
    status = fields.String(
        metadata={"description": "Status of the query"},
        validate=validate.OneOf(
            choices=(
                "stopped",
                "failed",
                "pending",
                "running",
                "scheduled",
                "success",
                "timed_out",
            )
        ),
        allow_none=False,
    )
    stacktrace = fields.String(
        metadata={"description": "Stacktrace if there was an error"},
        allow_none=True,
    )
    rowcount = fields.Integer(
        metadata={"description": "Amount of rows in result set"},
        allow_none=False,
    )
    data = fields.List(fields.Dict(), metadata={"description": "A list with results"})
    colnames = fields.List(
        fields.String(), metadata={"description": "A list of column names"}
    )
    collabels = fields.List(
        fields.String(),
        metadata={"description": "A list of column labels, for display purposes"},
    )
    coltypes = fields.List(
        fields.Integer(),
        metadata={"description": "A list of generic data types of each column"},
    )
    applied_filters = fields.List(
        fields.Dict(), metadata={"description": "A list with applied filters"}
    )
    rejected_filters = fields.List(
        fields.Dict(), metadata={"description": "A list with rejected filters"}
    )
    detected_currency = fields.String(
        metadata={
            "description": "Detected ISO 4217 currency code when AUTO mode is used. "
            "Returns the currency code if all filtered data contains a single currency "
            "or null if multiple currencies are present."
        },
        allow_none=True,
        load_default=None,
    )
    from_dttm = fields.Integer(
        metadata={"description": "Start timestamp of time range"},
        required=False,
        allow_none=True,
    )
    to_dttm = fields.Integer(
        metadata={"description": "End timestamp of time range"},
        required=False,
        allow_none=True,
    )
    warning = fields.String(
        metadata={
            "description": (
                "Advisory warning about the query result, "
                "including truncation or NULL metrics"
            )
        },
        allow_none=True,
    )
    timing = fields.Nested(
        ChartDataTimingSchema,
        metadata={
            "description": (
                "Optional versioned query lifecycle timing breakdown in milliseconds. "
                "Present only when CHART_DATA_INCLUDE_TIMING is enabled; disabled by "
                "default."
            )
        },
        required=False,
    )


class DashboardFilterInfoSchema(Schema):
    id = fields.String(
        metadata={"description": "The native filter ID"},
        required=True,
    )
    name = fields.String(
        metadata={"description": "The native filter name"},
        required=True,
    )
    status = fields.String(
        metadata={
            "description": "Filter status: 'applied' (default value was included "
            "in the query), 'not_applied' (filter had no default value and was "
            "omitted, matching dashboard initial-load behavior), or "
            "'not_applied_uses_default_to_first_item_prequery' (filter uses "
            "defaultToFirstItem which requires a pre-query to resolve and cannot "
            "be applied server-side)",
        },
        required=True,
    )
    column = fields.String(
        metadata={"description": "Target column name for the filter"},
        allow_none=True,
    )


class DashboardFiltersResponseSchema(Schema):
    filters = fields.List(
        fields.Nested(DashboardFilterInfoSchema),
        metadata={
            "description": "Metadata about each in-scope dashboard native filter "
            "and whether its default value was applied to the query"
        },
    )


class ChartDataResponseSchema(Schema):
    result = fields.List(
        fields.Nested(ChartDataResponseResult),
        metadata={
            "description": "A list of results for each corresponding query in the "
            "request."
        },
    )
    dashboard_filters = fields.Nested(
        DashboardFiltersResponseSchema,
        metadata={
            "description": "Metadata about dashboard native filters applied to "
            "the query. Only present when filters_dashboard_id is provided."
        },
        required=False,
    )


class ChartDataAsyncResponseSchema(Schema):
    task_ids = fields.List(
        fields.String(),
        metadata={
            "description": "UUIDs of the scheduled GTF tasks (one per QueryObject "
            "that missed the cache), in query order. The client polls "
            "`/api/v1/task/status_changes`, aggregates these tasks' statuses, and "
            "re-issues this request once they all succeed."
        },
        allow_none=False,
    )
    cursor = fields.String(
        metadata={
            "description": "Status-changes recovery cursor captured before any task "
            "was created. The client polls `/api/v1/task/status_changes` from it and "
            "is guaranteed to observe each task's completion."
        },
        allow_none=False,
    )
    tab_id = fields.String(
        metadata={
            "description": "The per-client (e.g. browser-tab) id echoed back when the "
            "caller advertised one, so a later cancel detaches exactly that client. "
            "Absent when the caller supplied none."
        },
        required=False,
        allow_none=True,
    )


class ChartFavStarResponseResult(Schema):
    id = fields.Integer(metadata={"description": "The Chart id"})
    value = fields.Boolean(metadata={"description": "The FaveStar value"})


class GetFavStarIdsSchema(Schema):
    result = fields.List(
        fields.Nested(ChartFavStarResponseResult),
        metadata={
            "description": "A list of results for each corresponding chart in the request"  # noqa: E501
        },
    )


class ImportV1ChartSchema(Schema):
    slice_name = fields.String(required=True)
    description = fields.String(allow_none=True)
    certified_by = fields.String(allow_none=True)
    certification_details = fields.String(allow_none=True)
    viz_type = fields.String(required=True)
    params = fields.Dict()
    query_context = fields.String(allow_none=True, validate=utils.validate_json)
    cache_timeout = fields.Integer(allow_none=True)
    uuid = fields.UUID(required=True)
    version = fields.String(required=True)
    dataset_uuid: fields.UUID = fields.UUID()
    datasource_ref: fields.Nested = fields.Nested(SemanticViewReferenceSchema)
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True, validate=utils.validate_external_url)
    tags = fields.List(fields.String(), allow_none=True)
    extra = fields.Dict(allow_none=True, load_only=True)

    @validates_schema
    def validate_datasource_reference(
        self, data: dict[str, Any], **kwargs: Any
    ) -> None:
        """Require exactly one legacy table or typed semantic reference."""
        if ("dataset_uuid" in data) == ("datasource_ref" in data):
            raise ValidationError(
                "Specify exactly one of dataset_uuid and datasource_ref."
            )


class ChartCacheWarmUpRequestSchema(Schema):
    chart_id = fields.Integer(
        required=True,
        metadata={"description": "The ID of the chart to warm up cache for"},
    )
    dashboard_id = fields.Integer(
        metadata={
            "description": "The ID of the dashboard to get filters for when warming cache"  # noqa: E501
        }
    )
    extra_filters = fields.String(
        metadata={"description": "Extra filters to apply when warming up cache"}
    )


class ChartCacheWarmUpResponseSingleSchema(Schema):
    chart_id = fields.Integer(
        metadata={"description": "The ID of the chart the status belongs to"}
    )
    viz_error = fields.String(
        metadata={"description": "Error that occurred when warming cache for chart"}
    )
    viz_status = fields.String(
        metadata={"description": "Status of the underlying query for the viz"}
    )
    errors = fields.List(
        fields.Dict(),
        metadata={
            "description": "SIP-40 errors, when the chart breaks the time range limits"
        },
    )


class ChartCacheWarmUpResponseSchema(Schema):
    result = fields.List(
        fields.Nested(ChartCacheWarmUpResponseSingleSchema),
        metadata={
            "description": "A list of each chart's warmup status and errors if any"
        },
    )


class TagSchema(Schema):
    id = fields.Int()
    name = fields.String()
    type = fields.Enum(TagType, by_value=True)


class UserSchema(Schema):
    id = fields.Int()
    first_name = fields.String()
    last_name = fields.String()
    email = fields.String()


class DashboardSchema(Schema):
    id = fields.Int()
    dashboard_title = fields.String()
    json_metadata = fields.String()


class ChartGetResponseSchema(Schema):
    id = fields.Int(metadata={"description": id_description})
    url = fields.String()
    cache_timeout = fields.String()
    certified_by = fields.String()
    certification_details = fields.String()
    changed_on_humanized = fields.String(data_key="changed_on_delta_humanized")
    description = fields.String()
    params = fields.String()
    slice_name = fields.String()
    localized_name = fields.String(dump_only=True, allow_none=True)
    thumbnail_url = fields.String()
    viz_type = fields.String()
    query_context = fields.String()
    is_managed_externally = fields.Boolean()
    tags = fields.Nested(TagSchema, many=True)
    editors = fields.List(fields.Nested(SubjectResponseSchema))
    viewers = fields.List(fields.Nested(SubjectResponseSchema))
    dashboards = fields.List(fields.Nested(DashboardSchema))
    uuid = fields.UUID()
    datasource_id = fields.Int()
    datasource_name_text = fields.Function(lambda obj: obj.datasource_name_text())
    datasource_type = fields.String()
    datasource_url = fields.Function(lambda obj: obj.datasource_url())
    datasource_uuid = fields.Function(
        lambda obj: (
            str(datasource_uuid)
            if (datasource_uuid := getattr(obj._display_datasource(), "uuid", None))
            else None
        ),
        allow_none=True,
        metadata={"type": "string", "format": "uuid"},
    )


CHART_SCHEMAS = (
    ChartCacheWarmUpRequestSchema,
    ChartCacheWarmUpResponseSchema,
    ChartDataQueryContextSchema,
    DashboardFiltersResponseSchema,
    ChartDataResponseSchema,
    ChartDataAsyncResponseSchema,
    # TODO: These should optimally be included in the QueryContext schema as an `anyOf`
    #  in ChartDataPostProcessingOperation.options, but since `anyOf` is not
    #  by Marshmallow<3, this is not currently possible.
    ChartDataAdhocMetricSchema,
    ChartDataAggregateOptionsSchema,
    ChartDataContributionOptionsSchema,
    ChartDataProphetOptionsSchema,
    ChartDataBoxplotOptionsSchema,
    ChartDataPivotOptionsSchema,
    ChartDataRollingOptionsSchema,
    ChartDataSelectOptionsSchema,
    ChartDataSortOptionsSchema,
    ChartDataGeohashDecodeOptionsSchema,
    ChartDataGeohashEncodeOptionsSchema,
    ChartDataGeodeticParseOptionsSchema,
    ChartEntityResponseSchema,
    ChartGetDatasourceResponseSchema,
    ChartGetResponseSchema,
    ChartCacheScreenshotResponseSchema,
    GetFavStarIdsSchema,
)
