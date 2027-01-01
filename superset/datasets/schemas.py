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
from typing import Any, TYPE_CHECKING
from uuid import UUID

from flask_babel import lazy_gettext as _
from marshmallow import (
    fields,
    post_dump,
    post_load,
    pre_load,
    Schema,
    validates,
    validates_schema,
    ValidationError,
)
from marshmallow.validate import Length, OneOf, Range, Regexp

from superset import db, is_feature_enabled, security_manager
from superset.connectors.sqla.partition_mapping import (
    MAX_TRANSFORM_LENGTH,
    PREVIEWABLE_OPERATORS,
)
from superset.exceptions import SupersetMarshmallowValidationError
from superset.models.sql_types import parse_currency_string
from superset.subjects.schemas import SubjectReferenceField
from superset.time_range_limits.policy import (
    limits_errors,
    limits_shape_error,
    stored_limits,
    stricter_errors,
    TIME_RANGE_LIMITS_KEY,
    TimeRangeLimitsInvalidError,
    validate_extra_time_range_limits,
)
from superset.utils import json
from superset.utils.core import FilterOperator
from superset.utils.date_parser import get_since_until
from superset.utils.dates import is_valid_python_date_format
from superset.utils.number_format import is_valid_d3_format
from superset.utils.schema import DiscardIsManagedExternallyMixin
from superset.utils.temporal_semantics import (
    FEATURE_FLAG,
    parse_zone,
    zone_needs_no_conversion,
)
from superset.utils.timezone_names import current_zone_name

if TYPE_CHECKING:
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

get_delete_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}
get_export_ids_schema = {
    "type": "array",
    "items": {"type": "integer"},
    "example": [1, 2, 3],
}
get_related_objects_ids_schema = get_delete_ids_schema
get_drill_info_schema = {
    "type": "object",
    "properties": {
        "dashboard_id": {"type": "integer"},
    },
}

openapi_spec_methods_override = {
    "get_list": {
        "get": {
            "summary": "Get a list of datasets",
            "description": "Gets a list of datasets, use Rison or JSON query "
            "parameters for filtering, sorting, pagination and "
            " for selecting specific columns and metadata.",
        }
    },
    "info": {"get": {"summary": "Get metadata information about this API resource"}},
}


def validate_python_date_format(dt_format: str) -> bool:
    if not is_valid_python_date_format(dt_format):
        raise ValidationError([_("Invalid date/timestamp format")])
    return True


def validate_d3format(value: str | None) -> None:
    if not is_valid_d3_format(value):
        raise ValidationError(
            [
                _(
                    "Invalid number format: must be a d3-format specifier or a "
                    "supported named format"
                )
            ]
        )


_PARTITION_KEY_RE = re.compile(r"-?[0-9]{1,19}")


def validate_partition_key(value: str) -> None:
    """
    A 64-bit integer partition key, written as plain digits.

    `re.fullmatch` rather than a ``$`` anchor, which also matches before a
    trailing newline; and bounded to the 64-bit range, so a key no partition
    column can hold is refused here rather than sent to the engine.
    """
    if not _PARTITION_KEY_RE.fullmatch(value) or not (-(2**63) <= int(value) < 2**63):
        # `str`, because marshmallow reads a lazy string as a list of messages
        # and reports it one character at a time.
        raise ValidationError(
            str(_("A partition key must be a whole number within the 64-bit range."))
        )


def get_default_time_filter(extra: Any) -> str | None:
    """
    Return a dataset's ``extra.default_time_filter`` from its ``extra``, given as
    a JSON string or a dict. Like Explore, treat unparseable metadata,
    non-string values and empty strings as unset.
    """
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except ValueError:
            return None
    time_range = extra.get("default_time_filter") if isinstance(extra, dict) else None
    return time_range if isinstance(time_range, str) and time_range else None


def get_extra_timezone(extra: Any) -> str | None:
    """
    The usable ``extra.timezone`` of a dataset's ``extra`` (JSON string or dict).

    An unusable value is ignored, as it is when the dataset is queried.
    """
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except ValueError:
            return None
    if not isinstance(extra, dict):
        return None
    zone = extra.get("timezone")
    return zone if parse_zone(zone) is not None else None


_MAX_ECHOED_ZONE = 80


def _echo_zone(zone: Any) -> str:
    """A rejected zone, bounded and without control characters."""
    text = str(zone).encode("unicode_escape").decode("ascii", "backslashreplace")
    return text if len(text) <= _MAX_ECHOED_ZONE else text[:_MAX_ECHOED_ZONE] + "..."


def validate_timezone_value(zone: Any) -> None:
    """Reject a time zone that is not a usable IANA zone."""
    if zone is None or zone == "":
        return
    if parse_zone(zone) is None:
        # `str`, because marshmallow reads a lazy string as a list of messages.
        raise ValidationError(
            str(_("Invalid time zone: %(zone)s", zone=_echo_zone(zone))),
            field_name="timezone",
        )


def submitted_timezone(data: dict[str, Any]) -> str | None:
    """
    The zone a payload asks for. An empty ``timezone`` is a choice of no zone, while
    a ``null`` or missing one leaves ``extra["timezone"]`` or the default in effect.
    """
    zone = data.get("timezone")
    if isinstance(zone, str):
        return zone.strip()
    return get_extra_timezone(data.get("extra"))


def resolve_updated_timezone(
    dataset: "SqlaTable", properties: dict[str, Any]
) -> str | None:
    """
    The dataset's own time zone after an update with ``properties``.

    Clients send every field back, so an unchanged value is not an edit: an
    empty column must not discard a zone kept in ``extra``, and a zone newly
    added to ``extra`` must win over the unchanged column.
    """
    extra_zone = get_extra_timezone(properties.get("extra", dataset.extra))
    column = properties.get("timezone", dataset.timezone)
    extra_changed = extra_zone != get_extra_timezone(dataset.extra)
    if column == dataset.timezone and extra_changed:
        return extra_zone or column
    if dataset.timezone and not column and not extra_changed:
        # Clearing the zone must not bring back an older one left in ``extra``.
        return column
    return submitted_timezone({"timezone": column, "extra": {"timezone": extra_zone}})


def store_updated_timezone(dataset: "SqlaTable", properties: dict[str, Any]) -> None:
    """Keep the zone in one place in ``properties`` once it is set or cleared."""
    if "timezone" not in properties and "extra" not in properties:
        return
    zone = resolve_updated_timezone(dataset, properties)
    if properties.get("timezone") is None and dataset.timezone is None:
        # The zone, if any, lives in ``extra`` and nobody moved it.
        properties.pop("timezone", None)
        return
    properties["timezone"] = current_zone_name(zone)
    extra = properties.get("extra", dataset.extra) or {}
    if not isinstance(extra, dict):
        try:
            extra = json.loads(extra)
        except ValueError:
            return
    if isinstance(extra, dict) and "timezone" in extra:
        rest = {key: value for key, value in extra.items() if key != "timezone"}
        properties["extra"] = json.dumps(rest)


def validate_timezone_engine(zone: str | None, database: "Database | None") -> None:
    """
    Reject a time zone on a database that cannot bucket in it.

    With the feature flag off a zone applies to labels and time ranges on every
    engine, so nothing is rejected.
    """
    if (
        not zone
        or database is None
        or database.db_engine_spec.supports_timezone_bucketing
        or not is_feature_enabled(FEATURE_FLAG)
        # UTC needs no conversion. It opts a dataset out of a deployment default.
        or zone_needs_no_conversion(zone)
    ):
        return
    spec = database.db_engine_spec
    raise ValidationError(
        # `str`, because marshmallow reads a lazy string as a list of messages.
        str(
            _(
                "The %(engine)s engine does not support dataset time zones, so "
                "the time zone cannot be saved for this dataset. Remove the "
                "time zone or use a supported database.",
                engine=spec.engine_name or spec.engine,
            )
        ),
        field_name="timezone",
    )


def validate_default_time_filter(time_range: str) -> None:
    """
    Reject a dataset default time filter that the time range parser cannot
    evaluate, since every new chart on the dataset would fail to query.
    """
    try:
        get_since_until(time_range=time_range)
    except (ValueError, ValidationError) as ex:
        # `str`, because marshmallow reads a lazy string as a list of messages.
        raise ValidationError(
            str(_("Invalid default time filter: %(range)s", range=time_range)),
            field_name="extra",
        ) from ex


class ResolveIsCertifiedMixin(Schema):
    """
    ``is_certified`` is derived from ``certified_by``/``certification_details``.
    When either is in the payload they define the state, so the (possibly
    stale, echoed-from-GET) flag is dropped. On its own, ``False`` clears the
    certification and ``True`` has no effect.
    """

    # pylint: disable=unused-argument
    @post_load
    def resolve_is_certified(
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        if "certified_by" in data or "certification_details" in data:
            data.pop("is_certified", None)
        return data


class DatasetColumnsPutSchema(ResolveIsCertifiedMixin, Schema):
    id = fields.Integer(required=False)
    column_name = fields.String(required=True, validate=Length(1, 255))
    type = fields.String(allow_none=True)
    advanced_data_type = fields.String(
        allow_none=True,
        validate=Length(1, 255),
    )
    verbose_name = fields.String(allow_none=True, metadata={Length: (1, 1024)})
    description = fields.String(allow_none=True)
    expression = fields.String(allow_none=True)
    extra = fields.String(allow_none=True)
    # Certification/warning metadata lives inside ``extra`` and is applied
    # through model property setters. Declared after ``extra`` so the DAO's
    # ``setattr`` loop applies the flat keys last and they win.
    certified_by = fields.String(allow_none=True)
    certification_details = fields.String(allow_none=True)
    warning_markdown = fields.String(allow_none=True)
    is_certified = fields.Boolean(allow_none=True)

    filterable = fields.Boolean()
    groupby = fields.Boolean()
    is_active = fields.Boolean(allow_none=True)
    is_dttm = fields.Boolean(allow_none=True, dump_default=False)
    python_date_format = fields.String(
        allow_none=True, validate=[Length(1, 255), validate_python_date_format]
    )
    datetime_format = fields.String(
        allow_none=True, validate=[Length(1, 100), validate_python_date_format]
    )
    partition_value_transform = fields.String(
        allow_none=True,
        validate=Length(1, MAX_TRANSFORM_LENGTH),
        metadata={
            "description": (
                "SQL expression containing a :value placeholder. Filters on "
                "this column are mirrored onto the dataset's partition column "
                "with the value passed through this transform."
            )
        },
    )
    # Deliberately no `load_default`: `DatasetDAO.update_columns` applies the
    # loaded payload field by field onto the stored column, so a default here
    # would let a partial column payload clear a monotonic flag the request
    # never mentioned -- and silently stop mirroring range filters. Absent
    # means "unchanged"; new columns fall back to the model's own default.
    partition_transform_is_monotonic = fields.Boolean(allow_none=True)
    uuid = fields.UUID(allow_none=True)


class DatasetMetricCurrencyPutSchema(Schema):
    symbol = fields.String(validate=Length(1, 128))
    symbolPosition = fields.String(validate=Length(1, 128))  # noqa: N815


class CurrencyField(fields.Nested):
    """
    Nested field that tolerates legacy string payloads for currency.
    """

    def _deserialize(
        self, value: Any, attr: str | None, data: dict[str, Any], **kwargs: Any
    ) -> Any:
        if isinstance(value, str):
            value = parse_currency_string(value)

        return super()._deserialize(value, attr, data, **kwargs)


class DatasetMetricsPutSchema(ResolveIsCertifiedMixin, Schema):
    id = fields.Integer()
    expression = fields.String(required=True)
    description = fields.String(allow_none=True)
    extra = fields.String(allow_none=True)
    # Certification/warning metadata lives inside ``extra`` and is applied
    # through model property setters. Declared after ``extra`` so the DAO's
    # ``setattr`` loop applies the flat keys last and they win.
    certified_by = fields.String(allow_none=True)
    certification_details = fields.String(allow_none=True)
    warning_markdown = fields.String(allow_none=True)
    is_certified = fields.Boolean(allow_none=True)

    metric_name = fields.String(required=True, validate=Length(1, 255))
    metric_type = fields.String(allow_none=True, validate=Length(1, 32))
    d3format = fields.String(
        allow_none=True, validate=[Length(1, 128), validate_d3format]
    )
    currency = CurrencyField(DatasetMetricCurrencyPutSchema, allow_none=True)
    verbose_name = fields.String(allow_none=True, metadata={Length: (1, 1024)})
    warning_text = fields.String(allow_none=True)
    uuid = fields.UUID(allow_none=True)


class FolderSchema(Schema):
    uuid = fields.UUID(required=True)
    type = fields.String(
        required=False,
        validate=OneOf(["metric", "column", "folder"]),
    )
    name = fields.String(required=False, validate=Length(1, 250))
    description = fields.String(
        required=False,
        allow_none=True,
        validate=Length(0, 1000),
    )
    # folder can contain metrics, columns, and subfolders:
    children = fields.List(
        fields.Nested(lambda: FolderSchema()),
        required=False,
        allow_none=True,
    )

    @validates_schema
    def validate_folder(self, data: dict[str, Any], **kwargs: Any) -> None:
        if "uuid" in data and len(data) == 1:
            # only UUID is present, this is a metric or column
            return

        # folder; must have children
        if "name" in data and "children" not in data:
            raise ValidationError("If 'name' is present, 'children' must be present.")


class DatasetBulkCreateTableSchema(Schema):
    """Identify one physical table or view for bulk registration."""

    schema = fields.String(allow_none=True, validate=Length(max=250))
    table_name = fields.String(required=True, validate=Length(min=1, max=250))


class DatasetBulkCreateSchema(Schema):
    """Register a bounded selection of physical tables or views."""

    database = fields.Integer(required=True, validate=Range(min=1))
    catalog = fields.String(allow_none=True, validate=Length(max=250))
    tables = fields.List(
        fields.Nested(DatasetBulkCreateTableSchema),
        required=True,
        validate=Length(min=1, max=100),
    )

    @validates_schema
    def validate_unique_tables(self, data: dict[str, Any], **kwargs: Any) -> None:
        """Reject repeated (schema, table_name) pairs within a selection."""
        keys = [(item.get("schema"), item["table_name"]) for item in data["tables"]]
        if len(keys) != len(set(keys)):
            raise ValidationError(_("Select each table only once."), "tables")


class DatasetBulkCreateResultSchema(Schema):
    """Outcome for one table in a bulk registration request."""

    schema = fields.String(allow_none=True)
    table_name = fields.String()
    status = fields.String(validate=OneOf(["created", "skipped", "failed"]))
    uuid = fields.UUID(allow_none=True)
    message = fields.String()


class DatasetPostSchema(Schema):
    database = fields.Integer(required=True)
    catalog = fields.String(allow_none=True, validate=Length(0, 250))
    schema = fields.String(allow_none=True, validate=Length(0, 250))
    table_name = fields.String(required=True, allow_none=False, validate=Length(1, 250))
    sql = fields.String(allow_none=True)
    editors = fields.List(SubjectReferenceField())
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True)
    normalize_columns = fields.Boolean(load_default=False)
    always_filter_main_dttm = fields.Boolean(load_default=False)
    currency_code_column = fields.String(allow_none=True, validate=Length(0, 250))
    partition_column = fields.String(allow_none=True, validate=Length(0, 250))
    partition_mapped_column = fields.String(allow_none=True, validate=Length(0, 250))
    template_params = fields.String(allow_none=True)
    uuid = fields.UUID(allow_none=True)
    timezone = fields.String(
        allow_none=True,
        validate=Length(0, 255),
        metadata={
            "description": "IANA time zone the dataset is bucketed and filtered in. "
            "`null` uses the `timezone` in `extra`, if there is one, and then the "
            "default of the deployment. An empty "
            "string means no time zone, also when there is a default."
        },
    )

    @validates_schema
    def validate_dataset_timezone(self, data: dict[str, Any], **kwargs: Any) -> None:
        """Reject a time zone that is not usable."""
        validate_timezone_value(data.get("timezone"))


class DatasetPutSchema(DiscardIsManagedExternallyMixin, Schema):
    table_name = fields.String(allow_none=True, validate=Length(1, 250))
    database_id = fields.Integer()
    sql = fields.String(allow_none=True)
    filter_select_enabled = fields.Boolean(allow_none=True)
    fetch_values_predicate = fields.String(allow_none=True, validate=Length(0, 1000))
    catalog = fields.String(allow_none=True, validate=Length(0, 250))
    schema = fields.String(allow_none=True, validate=Length(0, 255))
    description = fields.String(allow_none=True)
    main_dttm_col = fields.String(allow_none=True)
    currency_code_column = fields.String(allow_none=True, validate=Length(0, 250))
    partition_column = fields.String(allow_none=True, validate=Length(0, 250))
    partition_mapped_column = fields.String(allow_none=True, validate=Length(0, 250))
    normalize_columns = fields.Boolean(allow_none=True, dump_default=False)
    always_filter_main_dttm = fields.Boolean(load_default=False)
    offset = fields.Float(allow_none=True)
    default_endpoint = fields.String(allow_none=True)
    cache_timeout = fields.Integer(allow_none=True)
    is_sqllab_view = fields.Boolean(allow_none=True)
    template_params = fields.String(allow_none=True)
    editors = fields.List(SubjectReferenceField())
    columns = fields.List(fields.Nested(DatasetColumnsPutSchema))
    metrics = fields.List(fields.Nested(DatasetMetricsPutSchema))
    folders = fields.List(fields.Nested(FolderSchema), required=False)
    extra = fields.String(allow_none=True)
    external_url = fields.String(allow_none=True)
    uuid = fields.UUID(allow_none=True)
    timezone = fields.String(
        allow_none=True,
        validate=Length(0, 255),
        metadata={
            "description": "IANA time zone the dataset is bucketed and filtered in. "
            "`null` uses the `timezone` in `extra`, if there is one, and then the "
            "default of the deployment. An empty "
            "string means no time zone, also when there is a default."
        },
    )

    @validates_schema
    def validate_dataset_timezone(self, data: dict[str, Any], **kwargs: Any) -> None:
        """Reject a time zone that is not usable."""
        validate_timezone_value(data.get("timezone"))

    def handle_error(
        self,
        error: ValidationError,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        """
        Return SIP-40 error.
        """
        raise SupersetMarshmallowValidationError(error, data)


class DatasetDuplicateSchema(Schema):
    base_model_id = fields.Integer(required=True)
    table_name = fields.String(required=True, allow_none=False, validate=Length(1, 250))


class DatasetRelatedChart(Schema):
    id = fields.Integer()
    slice_name = fields.String()
    viz_type = fields.String()


class DatasetRelatedDashboard(Schema):
    id = fields.Integer()
    json_metadata = fields.Dict()
    slug = fields.String()
    title = fields.String()


class DatasetRelatedCharts(Schema):
    count = fields.Integer(metadata={"description": "Chart count"})
    restricted_count = fields.Integer(
        metadata={"description": "Charts the current user cannot access"}
    )
    result = fields.List(
        fields.Nested(DatasetRelatedChart),
        metadata={"description": "A list of dashboards"},
    )


class DatasetRelatedDashboards(Schema):
    count = fields.Integer(metadata={"description": "Dashboard count"})
    restricted_count = fields.Integer(
        metadata={"description": "Dashboards the current user cannot access"}
    )
    result = fields.List(
        fields.Nested(DatasetRelatedDashboard),
        metadata={"description": "A list of dashboards"},
    )


class DatasetRelatedObjectsResponse(Schema):
    charts = fields.Nested(DatasetRelatedCharts)
    dashboards = fields.Nested(DatasetRelatedDashboards)


class DatasetPurgeRequestSchema(Schema):
    """Validate a dataset purge confirmation payload."""

    confirmed_impact_token: fields.String = fields.String(
        required=True,
        allow_none=False,
        validate=Length(min=1),
    )


class DatasetPurgeImpactObjectSchema(Schema):
    """Describe one dependent object visible to the caller."""

    uuid: fields.UUID = fields.UUID(required=True)
    name: fields.String = fields.String(required=True)
    archived: fields.Boolean = fields.Boolean(required=True)
    url: fields.String = fields.String(required=True, allow_none=True)


class DatasetPurgeImpactCollectionSchema(Schema):
    """Validate totals and visible results for one dependent object type."""

    count: fields.Integer = fields.Integer(required=True, validate=Range(min=0))
    restricted_count: fields.Integer = fields.Integer(
        required=True, validate=Range(min=0)
    )
    result: fields.List = fields.List(
        fields.Nested(DatasetPurgeImpactObjectSchema), required=True
    )

    @validates_schema
    def validate_totals(self, data: dict[str, Any], **kwargs: Any) -> None:
        """Require visible and restricted records to equal the total."""
        count: int = data["count"]
        restricted_count: int = data["restricted_count"]
        result: list[dict[str, Any]] = data["result"]
        if restricted_count > count or len(result) + restricted_count != count:
            raise ValidationError("Impact totals do not match the result")


class DatasetPurgeImpactSchema(Schema):
    """Describe the authoritative, access-filtered dataset purge impact."""

    impact_token: fields.String = fields.String(required=True)
    charts: fields.Nested = fields.Nested(
        DatasetPurgeImpactCollectionSchema, required=True
    )
    dashboards: fields.Nested = fields.Nested(
        DatasetPurgeImpactCollectionSchema, required=True
    )


def _parse_exported_extra(data: dict[str, Any]) -> None:
    """
    Parse ``extra`` in place if it was exported as a string.

    The API stores any text in this field. Export writes a text it cannot parse
    unchanged, and one that is JSON but not an object as that number, list or
    other value. Anything that is not a JSON object is therefore read as no
    value, so that a dataset can always be imported from its own export.
    """
    extra = data.get("extra")
    if isinstance(extra, str):
        try:
            extra = json.loads(extra) if extra.strip() else None
        except ValueError:
            extra = None
    if "extra" in data:
        data["extra"] = extra if isinstance(extra, dict) else None


class ImportV1ColumnSchema(Schema):
    # pylint: disable=unused-argument
    @pre_load
    def fix_extra(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """
        Fix for extra initially being exported as a string.
        """
        _parse_exported_extra(data)

        return data

    column_name = fields.String(required=True)
    extra = fields.Dict(allow_none=True)
    verbose_name = fields.String(allow_none=True)
    is_dttm = fields.Boolean(dump_default=False, allow_none=True)
    is_active = fields.Boolean(dump_default=True, allow_none=True)
    type = fields.String(allow_none=True)
    advanced_data_type = fields.String(allow_none=True)
    groupby = fields.Boolean()
    filterable = fields.Boolean()
    expression = fields.String(allow_none=True)
    description = fields.String(allow_none=True)
    python_date_format = fields.String(
        allow_none=True, validate=[Length(1, 255), validate_python_date_format]
    )
    datetime_format = fields.String(
        allow_none=True, validate=[Length(1, 100), validate_python_date_format]
    )
    partition_value_transform = fields.String(
        allow_none=True, validate=Length(1, MAX_TRANSFORM_LENGTH)
    )
    # `load_default` so bundles predating the field do not claim their transform
    # preserves ordering, which would silently enable range mirroring on import.
    # `allow_none` because the column is nullable on purpose -- the legacy
    # datasource editor writes NULL for any field its payload omits -- and export
    # emits every field unconditionally, so an untouched export of such a dataset
    # carries an explicit null that import would otherwise refuse outright.
    partition_transform_is_monotonic = fields.Boolean(
        allow_none=True, load_default=False
    )
    uuid = fields.UUID(allow_none=True)


class ImportMetricCurrencySchema(Schema):
    symbol = fields.String(validate=Length(1, 128))
    symbolPosition = fields.String(validate=Length(1, 128))  # noqa: N815


class ImportV1MetricSchema(Schema):
    # pylint: disable=unused-argument
    @pre_load
    def fix_fields(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """
        Fix for extra and currency initially being exported as a string.
        """
        _parse_exported_extra(data)

        return data

    @pre_load
    def fix_template_params(
        self, data: dict[str, Any], **kwargs: Any
    ) -> dict[str, Any]:
        """
        Fix for template_params initially being exported as an empty string.
        """
        if (
            isinstance(data.get("template_params"), str)
            and data["template_params"].strip() == ""
        ):
            data["template_params"] = None
        return data

    metric_name = fields.String(required=True)
    verbose_name = fields.String(allow_none=True)
    metric_type = fields.String(allow_none=True)
    expression = fields.String(required=True)
    description = fields.String(allow_none=True)
    d3format = fields.String(allow_none=True, validate=validate_d3format)
    currency = CurrencyField(ImportMetricCurrencySchema, allow_none=True)
    extra = fields.Dict(allow_none=True)
    warning_text = fields.String(allow_none=True)
    uuid = fields.UUID(allow_none=True)


class ImportV1DatasetSchema(Schema):
    # pylint: disable=unused-argument
    @pre_load
    def fix_extra(self, data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """
        Fix for extra initially being exported as a string.
        And fixed bug when exporting template_params as empty string.
        """
        _parse_exported_extra(data)

        if "template_params" in data and data["template_params"] == "":
            data["template_params"] = None

        # Older bundles carry the time zone in ``extra``.
        extra = data.get("extra")
        zone = get_extra_timezone(extra)
        if extra and zone and data.get("timezone") is None:
            data["timezone"] = zone
            extra.pop("timezone")
        if isinstance(data.get("timezone"), str):
            data["timezone"] = current_zone_name(data["timezone"])

        return data

    @validates_schema
    def validate_extra_default_time_filter(
        self, data: dict[str, Any], **kwargs: Any
    ) -> None:
        """
        Reject a default time filter that new charts could not query.
        """
        if time_range := get_default_time_filter(data.get("extra")):
            validate_default_time_filter(time_range)

    @validates_schema
    def validate_dataset_timezone(self, data: dict[str, Any], **kwargs: Any) -> None:
        """Reject a time zone that is not usable."""
        validate_timezone_value(data.get("timezone"))

    @validates_schema
    def validate_unique_child_uuids(self, data: dict[str, Any], **kwargs: Any) -> None:
        """
        Reject a payload where two metrics (or two columns) share a UUID.

        UUIDs are globally unique in the database, so such a payload cannot be
        imported faithfully: the importer matches children within their parent
        by name *or* UUID, so the second entry would match the first one and
        overwrite it in place, silently collapsing two metrics/columns into one.
        Only a hand-edited bundle can produce this — an export never does.
        """
        for key, singular in (("metrics", "metric"), ("columns", "column")):
            seen: set[UUID] = set()
            duplicates: set[UUID] = set()
            for child in data.get(key) or []:
                child_uuid = child.get("uuid")
                if child_uuid is None:
                    continue
                if child_uuid in seen:
                    duplicates.add(child_uuid)
                seen.add(child_uuid)
            if duplicates:
                raise ValidationError(
                    f"Duplicate UUIDs found in {key}: "
                    f"{', '.join(sorted(str(dup) for dup in duplicates))}. "
                    f"Each {singular} must have a unique `uuid`.",
                    field_name=key,
                )

    @validates("extra")
    def validate_extra(self, value: Any, **kwargs: Any) -> None:
        try:
            validate_extra_time_range_limits(value)
        except TimeRangeLimitsInvalidError as ex:
            raise ValidationError(limits_shape_error(TIME_RANGE_LIMITS_KEY, ex)) from ex

    overwrite_existing: bool = True

    @validates_schema(skip_on_field_errors=True)
    def validate_stricter_than_global(
        self, data: dict[str, Any], **kwargs: Any
    ) -> None:
        from superset.commands.dataset.importers.v1.utils import (
            find_existing_dataset_by_identity,
        )
        from superset.commands.importers.v1.utils import find_existing_for_import
        from superset.connectors.sqla.models import SqlaTable
        from superset.models.core import Database

        policy = validate_extra_time_range_limits(data.get("extra"))

        def find_existing() -> SqlaTable | None:
            """Resolve the row using the dataset importer's identity rules."""
            existing = find_existing_for_import(SqlaTable, data["uuid"])
            if existing is None and (
                database := db.session.query(Database)
                .filter_by(uuid=data.get("database_uuid"))
                .one_or_none()
            ):
                existing = find_existing_dataset_by_identity(
                    {
                        "database_id": database.id,
                        "catalog": data.get("catalog"),
                        "schema": data.get("schema"),
                        "table_name": data.get("table_name"),
                    },
                )
            return existing

        if policy is not None and not self.overwrite_existing:
            existing = find_existing()
            if existing is not None and existing.deleted_at is None:
                return

        def find_stored() -> dict[str, Any] | None:
            """Read the policy of the row an import would update."""
            existing = find_existing()
            return stored_limits(existing.extra) if existing is not None else None

        if errors := stricter_errors(policy, "dataset", find_stored):
            raise ValidationError(
                {"extra": limits_errors(TIME_RANGE_LIMITS_KEY, errors)}
            )

    table_name = fields.String(required=True)
    main_dttm_col = fields.String(allow_none=True)
    currency_code_column = fields.String(allow_none=True)
    description = fields.String(allow_none=True)
    default_endpoint = fields.String(allow_none=True)
    offset = fields.Float()
    cache_timeout = fields.Integer(allow_none=True)
    schema = fields.String(allow_none=True)
    catalog = fields.String(allow_none=True)
    sql = fields.String(allow_none=True)
    # Source database engine for SQL transpilation (virtual datasets only)
    source_db_engine = fields.String(allow_none=True, load_default=None)
    params = fields.Dict(allow_none=True)
    template_params = fields.Dict(allow_none=True)
    filter_select_enabled = fields.Boolean()
    fetch_values_predicate = fields.String(allow_none=True)
    extra = fields.Dict(allow_none=True)
    uuid = fields.UUID(required=True)
    columns = fields.List(fields.Nested(ImportV1ColumnSchema))
    metrics = fields.List(fields.Nested(ImportV1MetricSchema))
    version = fields.String(required=True)
    database_uuid = fields.UUID(required=True)
    # Dataset import fetches remote data through http/https openers only, so
    # constrain the accepted schemes here to match (the default also admits
    # ftp/ftps).
    data = fields.URL(schemes={"http", "https"})
    is_managed_externally = fields.Boolean(allow_none=True, dump_default=False)
    external_url = fields.String(allow_none=True)
    normalize_columns = fields.Boolean(load_default=False)
    always_filter_main_dttm = fields.Boolean(load_default=False)
    partition_column = fields.String(allow_none=True)
    partition_mapped_column = fields.String(allow_none=True)
    timezone = fields.String(allow_none=True, load_default=None)
    folders = fields.List(fields.Nested(FolderSchema), required=False, allow_none=True)
    # Names of the row level security rules to link the dataset to
    rls_filters = fields.List(fields.String(), required=False, allow_none=True)
    # data_file is used by the example loading system to reference Parquet files
    data_file = fields.String(allow_none=True, load_default=None)


class GetOrCreateDatasetSchema(Schema):
    table_name = fields.String(required=True, metadata={"description": "Name of table"})
    database_id = fields.Integer(
        required=True, metadata={"description": "ID of database table belongs to"}
    )
    catalog = fields.String(
        allow_none=True,
        validate=Length(0, 250),
        metadata={"description": "The catalog the table belongs to"},
    )
    schema = fields.String(
        allow_none=True,
        validate=Length(0, 250),
        metadata={"description": "The schema the table belongs to"},
    )
    template_params = fields.String(
        metadata={"description": "Template params for the table"}
    )
    normalize_columns = fields.Boolean(load_default=False)
    always_filter_main_dttm = fields.Boolean(load_default=False)


class PartitionMappingPreviewSchema(Schema):
    """
    Payload for the dataset editor's partition mapping preview panel.

    Every field is bounded. The endpoint parses `value_transform` with sqlglot
    and then evaluates it against the warehouse, so an unbounded string is
    parser time and warehouse time an owner can spend at will; the bounds keep
    a malformed or oversized payload a 400 rather than work.
    """

    mapped_column = fields.String(
        required=True,
        # Matches the `String(250)` the mapping columns are stored in.
        validate=Length(1, 250),
        metadata={"description": "Column whose filters would be mirrored"},
    )
    partition_column = fields.String(
        load_default=None,
        allow_none=True,
        # Matches the `String(250)` the mapping columns are stored in.
        validate=Length(1, 250),
        metadata={
            "description": (
                "Candidate partition column. The editor previews a mapping "
                "before it is saved, so this overrides the stored value; "
                "omitted, the stored one is used."
            )
        },
    )
    value_transform = fields.String(
        required=True,
        allow_none=True,
        # The same bound the typed column field and the import schema enforce:
        # a transform is one expression around `:value`, and this is far past
        # anything that reads as one.
        validate=Length(1, MAX_TRANSFORM_LENGTH),
        metadata={"description": "SQL expression containing a :value placeholder"},
    )
    sample_values = fields.List(
        # Bound the items as well as the list: fifty unbounded strings is the
        # same unbounded payload with extra steps.
        fields.String(validate=Length(1, 250)),
        required=True,
        validate=Length(1, 50),
        metadata={
            "description": (
                "Values to evaluate the transform at. A comparison operator "
                "takes one; IN takes the whole list."
            )
        },
    )
    validation_partition_values = fields.List(
        fields.String(
            # The pattern documents the shape in the spec; the validator
            # enforces it, without the trailing newline `$` lets through.
            validate=[Regexp(r"^-?[0-9]{1,19}$"), validate_partition_key]
        ),
        load_default=None,
        validate=Length(1, 3),
        metadata={
            "description": (
                "One to three existing integer partition keys "
                "for explicit data validation"
            )
        },
    )
    operator = fields.String(
        # `=` mirrors under any transform, so the default is meaningful on its
        # own. A range default would refuse unless `is_monotonic` came with it.
        load_default=FilterOperator.EQUALS.value,
        validate=OneOf([operator.value for operator in sorted(PREVIEWABLE_OPERATORS)]),
        metadata={
            "description": (
                "Filter operator being mirrored. Only operators the preview "
                "can construct are accepted: TEMPORAL_RANGE is mirrored by the "
                "query path as two bounds decomposed from a since/until pair, "
                "which this request has no way to express."
            )
        },
    )
    is_monotonic = fields.Boolean(
        load_default=False,
        metadata={
            "description": (
                "Whether the owner has declared the transform order-preserving. "
                "Range operators only mirror when they have."
            )
        },
    )


class DatasetCacheWarmUpRequestSchema(Schema):
    db_name = fields.String(
        required=True,
        metadata={"description": "The name of the database where the table is located"},
    )
    table_name = fields.String(
        required=True,
        metadata={"description": "The name of the table to warm up cache for"},
    )
    dashboard_id = fields.Integer(
        metadata={
            "description": "The ID of the dashboard to get filters for when warming cache"  # noqa: E501
        }
    )
    extra_filters = fields.String(
        metadata={"description": "Extra filters to apply when warming up cache"}
    )


class DatasetCacheWarmUpResponseSingleSchema(Schema):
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


class DatasetCacheWarmUpResponseSchema(Schema):
    result = fields.List(
        fields.Nested(DatasetCacheWarmUpResponseSingleSchema),
        metadata={
            "description": "A list of each chart's warmup status and errors if any"
        },
    )


class DatasetColumnDrillInfoSchema(Schema):
    column_name = fields.String(required=True)
    verbose_name = fields.String(required=False)
    # Consumers need every column to resolve display labels, but only dimensions
    # belong in the drill-by picker, so ship the flag and let them narrow.
    groupby = fields.Boolean(required=False)


class DatasetMetricDrillInfoSchema(Schema):
    metric_name = fields.String(required=True)
    verbose_name = fields.String(required=False)


class UserSchema(Schema):
    # Deliberately excludes ``email``: drill_info is reachable by any user
    # with read access to the dataset (and, via the dashboard fallback, by
    # embedded guests), so exposing maintainer emails here would leak user
    # PII across an access boundary. Mirrors the dashboard/RLS user schemas,
    # which expose names only.
    first_name = fields.String()
    last_name = fields.String()


class DrillInfoEditorSchema(Schema):
    # Deliberately excludes ``secondary_label``: for a user-backed Subject,
    # user-subject synchronization (superset.subjects.sync.sync_user_subject)
    # stores that user's email in this field, so including it here would
    # leak the same maintainer PII that ``UserSchema`` above excludes
    # ``email`` to avoid, just through a different field name.
    id = fields.Int()
    label = fields.String()
    img = fields.String()
    type = fields.Integer()


class DatasetDrillInfoSchema(Schema):
    id = fields.Integer()
    columns = fields.List(fields.Nested(DatasetColumnDrillInfoSchema))
    metrics = fields.List(fields.Nested(DatasetMetricDrillInfoSchema))
    table_name = fields.String()
    editors = fields.List(fields.Nested(DrillInfoEditorSchema))
    created_by = fields.Nested(UserSchema)
    created_on_humanized = fields.String()
    changed_by = fields.Nested(UserSchema)
    changed_on_humanized = fields.String()

    # pylint: disable=unused-argument
    @post_dump
    def post_dump(self, serialized: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """
        Clear API response to avoid exposing sensitive information for embedded users.

        Both ``columns`` and ``metrics`` are returned whole. Besides feeding the
        drill-by dimension picker, this response is the source of the verbose map
        that labels the dashboard "View as table" results grid, and a chart can
        select any column or metric -- a raw-records table routinely selects
        non-dimension columns. Narrowing to ``groupby=True`` here left those
        columns, and every metric, showing their raw technical names. Each column
        carries its ``groupby`` flag instead, so the drill-by picker can narrow to
        dimensions client-side, which is the only consumer that needs it.

        Guests get the same lists. They reach this endpoint only through the
        dashboard fallback, which first verifies dashboard access to a dashboard
        built on this dataset, and they already see these labels rendered in that
        dashboard's charts. The branch stays minimal in every other respect.
        """
        if security_manager.is_guest_user():
            return {
                "id": serialized["id"],
                "columns": serialized["columns"],
                "metrics": serialized.get("metrics", []),
            }
        return serialized


class ColumnUsageRequestSchema(Schema):
    columns = fields.List(
        fields.String(validate=Length(1, 255)),
        required=True,
        validate=Length(1, 500),
        metadata={"description": "Names of the dataset columns to look up"},
    )
