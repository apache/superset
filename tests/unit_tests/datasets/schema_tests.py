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

# pylint: disable=import-outside-toplevel, invalid-name, unused-argument, redefined-outer-name
from typing import Any

import pytest
from marshmallow import ValidationError
from pytest_mock import MockerFixture
from sqlalchemy.orm.session import Session

from superset.datasets.schemas import (
    DatasetPutSchema,
    get_default_time_filter,
    validate_default_time_filter,
    validate_partition_key,
    validate_python_date_format,
)
from superset.utils import json
from tests.fixtures.time_range_policy import set_limits_flag


# pylint: disable=too-few-public-methods
@pytest.mark.parametrize(
    "payload",
    [
        "epoch_ms",
        "epoch_s",
        "epoch_us",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y%m%d",
        "%Y-%m-%d %H:%M:%S%z",
        "%G-W%V-%u",
        # ISO week formats accepted by the earlier rule, which ``strptime``
        # can't read back without a weekday or with ``%Y``.
        "%G-W%V",
        "%Y-W%V",
        "%Y-W%V-%u",
        # Non-ISO formats, which engines such as PostgreSQL parse
        # (``TO_TIMESTAMP``) and pandas reads back with the same pattern.
        "%d%m%Y",
        "%d/%m/%Y",
        "%m/%d/%Y",
        "%d-%m-%Y %H:%M",
        "%Y/%m/%dT%H:%M:%S.%f",
        "%d-%b-%Y",
        "%d/%m/%y",
        "%d/%m/%Y %I:%M %p",
        # No directive but renders ISO 8601, accepted by the earlier rule.
        "2024-01-01",
        # Not ISO 8601 in date order, but accepted by the earlier rule, so
        # datasets storing them keep saving.
        "%Y-%m-%d %I:%M:%S",
        "%Y-%m-%d %R",
        "%Y-%m-%dT%X",
        "%Y-%m-%d %H:%S:%M",
    ],
)
def test_validate_python_date_format(payload) -> None:
    assert validate_python_date_format(payload)


@pytest.mark.parametrize(
    "payload",
    [
        "epoch_ns",
        "not a format",
        "abc",
        "%Q",
        "%Y%%",
        "%Y%Y",
        "%Y-%m-%d'",
        '%Y-%m-%d"',
        "%Y-%m-%d\\",
        "%Y-%m-%d; x",
        # No year directive, so every value would read as 1900.
        "%H",
        "%p",
        "%a",
        "%I:%M %p",
        "%m/%d",
        # ``%p`` with a 24-hour ``%H``: PostgreSQL's meridiem switches to the
        # 12-hour clock, so it would read a different time than Python does.
        "%d/%m/%Y %H:%M %p",
        "%Y-%m-%d %H:%M %p",
        # Both a 24-hour ``%H`` and a 12-hour ``%I``: the two hour fields
        # conflict, and PostgreSQL refuses ``HH24`` next to ``HH12``.
        "%d/%m/%Y %H %I %p",
        "%d/%m/%Y %H %I:%M",
    ],
)
def test_validate_python_date_format_raises(payload) -> None:
    with pytest.raises(ValidationError):
        validate_python_date_format(payload)


@pytest.mark.parametrize(
    "extra, expected",
    [
        ('{"default_time_filter": "Last week", "warning_markdown": "x"}', "Last week"),
        ({"default_time_filter": "No filter"}, "No filter"),
        ('{"default_time_filter": ""}', None),
        ('{"default_time_filter": 7}', None),
        ("{bad", None),
        ("[]", None),
        (None, None),
    ],
)
def test_get_default_time_filter(extra: Any, expected: str | None) -> None:
    """Unparseable extra, non-string and empty values count as unset."""
    assert get_default_time_filter(extra) == expected


@pytest.mark.parametrize(
    "time_range",
    [
        "No filter",
        "Last week",
        "Current day",
        "2024-01-01 : now",
        "yesterday : today",
        "2024-01-01T00:00:00Z : 2024-01-02",
    ],
)
def test_validate_default_time_filter(time_range: str) -> None:
    """Ranges the time range parser can evaluate are accepted."""
    validate_default_time_filter(time_range)


@pytest.mark.parametrize(
    "time_range",
    ["Last dya", " ", "now : 2024-01-01", "2024-01-02T00:00:00Z : 2024-01-01"],
)
def test_validate_default_time_filter_raises(time_range: str) -> None:
    """Ranges the parser rejects are reported on the extra field."""
    with pytest.raises(ValidationError) as excinfo:
        validate_default_time_filter(time_range)
    assert excinfo.value.field_name == "extra"


def test_drill_info_user_schema_does_not_expose_email() -> None:
    """
    Regression test: the drill_info-local ``UserSchema`` used to declare an
    ``email`` field. ``DatasetDrillInfoSchema`` nests it (unfiltered by
    ``select_columns``) for both ``created_by`` and ``changed_by``, so any
    user with dataset-read access -- or, via the dashboard fallback,
    embedded guests -- received maintainer email addresses. Dataset-read
    access does not imply entitlement to other users' PII.
    """
    from superset.datasets.schemas import UserSchema

    class _FakeUser:
        first_name = "Jane"
        last_name = "Doe"
        email = "jane.doe@example.com"

    dumped = UserSchema().dump(_FakeUser())
    assert "email" not in dumped
    assert dumped == {"first_name": "Jane", "last_name": "Doe"}


def test_drill_info_editor_schema_does_not_expose_secondary_label() -> None:
    """
    Regression test: ``DatasetDrillInfoSchema.editors`` used to nest the
    shared ``SubjectResponseSchema``, which includes ``secondary_label``.
    For a user-backed Subject, user-subject synchronization
    (``superset.subjects.sync.sync_user_subject``) stores that user's email
    in ``secondary_label``, so nesting it unfiltered leaked the same
    maintainer PII that dropping ``email`` from ``UserSchema`` was meant to
    close, just under a different field name.
    """
    from superset.datasets.schemas import DrillInfoEditorSchema

    class _FakeEditorSubject:
        id = 1
        label = "Jane Doe"
        secondary_label = "jane.doe@example.com"
        img = "avatar.png"
        type = 1

    dumped = DrillInfoEditorSchema().dump(_FakeEditorSubject())
    assert "secondary_label" not in dumped
    assert dumped == {"id": 1, "label": "Jane Doe", "img": "avatar.png", "type": 1}


class _FakeDrillInfoColumn:
    def __init__(self, column_name: str, groupby: bool, verbose_name: str | None):
        self.column_name = column_name
        self.groupby = groupby
        self.verbose_name = verbose_name


class _FakeDrillInfoMetric:
    def __init__(self, metric_name: str, verbose_name: str | None):
        self.metric_name = metric_name
        self.verbose_name = verbose_name


class _FakeDrillInfoDataset:
    id = 1
    table_name = "test_dataset"
    editors: list[Any] = []
    created_by = None
    changed_by = None
    created_on_humanized = "now"
    changed_on_humanized = "now"
    # "value" is a non-dimension column: a raw-records table can select it, so the
    # results grid needs its label, but the drill-by picker must not offer it. The
    # metric also named "value" exists because uniqueness is only enforced within
    # each list, so both lists have to survive serialization independently.
    columns = [
        _FakeDrillInfoColumn("category", groupby=True, verbose_name="Category Column"),
        _FakeDrillInfoColumn("value", groupby=False, verbose_name="Raw Value"),
    ]
    metrics = [
        _FakeDrillInfoMetric("sum__value", verbose_name="Yearly Total"),
        _FakeDrillInfoMetric("value", verbose_name="Raw Value Metric"),
        _FakeDrillInfoMetric("count", verbose_name=None),
    ]


def _dump_drill_info(mocker: MockerFixture, *, is_guest: bool) -> dict[str, Any]:
    from superset.datasets.schemas import DatasetDrillInfoSchema

    mocker.patch(
        "superset.datasets.schemas.security_manager.is_guest_user",
        return_value=is_guest,
    )
    return DatasetDrillInfoSchema().dump(_FakeDrillInfoDataset())


def test_drill_info_returns_columns_and_metrics_unfiltered(
    mocker: MockerFixture,
) -> None:
    """
    Both lists are returned whole, because this response resolves display labels
    for the dashboard "View as table" results grid and a chart may select any
    column or metric -- a raw-records table routinely selects non-dimension
    columns. ``groupby`` rides along so the drill-by picker can narrow to
    dimensions client-side, which is where that concern belongs; narrowing here
    would strip the labels the grid needs.
    """
    dumped = _dump_drill_info(mocker, is_guest=False)

    assert dumped["columns"] == [
        {
            "column_name": "category",
            "verbose_name": "Category Column",
            "groupby": True,
        },
        {"column_name": "value", "verbose_name": "Raw Value", "groupby": False},
    ]
    assert dumped["metrics"] == [
        {"metric_name": "sum__value", "verbose_name": "Yearly Total"},
        {"metric_name": "value", "verbose_name": "Raw Value Metric"},
        {"metric_name": "count", "verbose_name": None},
    ]


def test_drill_info_guest_payload_keeps_labels(mocker: MockerFixture) -> None:
    """
    Guests reach this endpoint only through the dashboard fallback, which first
    verifies they can access a dashboard built on the dataset, and they see the
    same labels rendered in that dashboard's charts. The branch stays minimal in
    every other respect -- no table name, editors, or audit fields.
    """
    dumped = _dump_drill_info(mocker, is_guest=True)

    assert set(dumped) == {"id", "columns", "metrics"}
    assert [col["column_name"] for col in dumped["columns"]] == ["category", "value"]
    assert dumped["metrics"] == [
        {"metric_name": "sum__value", "verbose_name": "Yearly Total"},
        {"metric_name": "value", "verbose_name": "Raw Value Metric"},
        {"metric_name": "count", "verbose_name": None},
    ]


def test_dataset_post_schema_has_all_put_scalar_fields() -> None:
    """
    Every scalar model field accepted by DatasetPutSchema should also be accepted
    by DatasetPostSchema, unless it is intentionally excluded (fields that only
    make sense after a dataset already exists).

    This prevents the class of bug where a new column is added to the update
    schema but forgotten in the create schema.
    """
    from superset.datasets.schemas import DatasetPostSchema, DatasetPutSchema

    # Fields that are intentionally only on Put: they require an existing dataset
    # or are populated server-side during creation.
    put_only_fields = {
        "columns",
        "metrics",
        "folders",
        "database_id",  # Post uses "database" (integer id) instead
        "description",
        "main_dttm_col",
        "filter_select_enabled",
        "fetch_values_predicate",
        "offset",
        "default_endpoint",
        "cache_timeout",
        "is_sqllab_view",
        "extra",
    }

    put_fields = set(DatasetPutSchema().fields.keys())
    post_fields = set(DatasetPostSchema().fields.keys())

    missing = put_fields - post_fields - put_only_fields
    assert missing == set(), (
        f"Fields {missing} are in DatasetPutSchema but missing from "
        f"DatasetPostSchema. Either add them to DatasetPostSchema or to "
        f"the put_only_fields exclusion list in this test."
    )


def test_dataset_post_schema_includes_currency_code_column() -> None:
    """Test that DatasetPostSchema accepts currency_code_column."""
    from superset.datasets.schemas import DatasetPostSchema

    schema = DatasetPostSchema()
    data = {
        "database": 1,
        "table_name": "virtual_dataset",
        "currency_code_column": "currency",
    }
    result = schema.load(data)
    assert result["currency_code_column"] == "currency"


def test_dataset_metrics_put_schema_parses_currency_string() -> None:
    """Test that DatasetMetricsPutSchema parses string currency payloads."""
    from superset.datasets.schemas import DatasetMetricsPutSchema

    schema = DatasetMetricsPutSchema()
    data = {
        "expression": "SUM(amount)",
        "metric_name": "sum_amount",
        "currency": '{"symbol": "EUR", "symbolPosition": "suffix"}',
    }
    result = schema.load(data)
    assert result["currency"] == {"symbol": "EUR", "symbolPosition": "suffix"}


def test_dataset_metrics_put_schema_parses_python_dict_string() -> None:
    """Test that DatasetMetricsPutSchema parses Python dict currency strings."""
    from superset.datasets.schemas import DatasetMetricsPutSchema

    schema = DatasetMetricsPutSchema()
    data = {
        "expression": "SUM(amount)",
        "metric_name": "sum_amount",
        "currency": "{'symbol': 'GBP', 'symbolPosition': 'prefix'}",
    }
    result = schema.load(data)
    assert result["currency"] == {"symbol": "GBP", "symbolPosition": "prefix"}


def test_dataset_metrics_put_schema_handles_malformed_currency() -> None:
    """Test that DatasetMetricsPutSchema normalizes malformed currency strings."""
    from superset.datasets.schemas import DatasetMetricsPutSchema

    schema = DatasetMetricsPutSchema()
    data = {
        "expression": "SUM(amount)",
        "metric_name": "sum_amount",
        "currency": "not valid json",
    }
    result = schema.load(data)
    assert result["currency"] == {}


def test_import_v1_metric_schema_parses_currency_string() -> None:
    """Test that ImportV1MetricSchema parses string currency payloads."""
    from superset.datasets.schemas import ImportV1MetricSchema

    schema = ImportV1MetricSchema()
    data = {
        "metric_name": "sum_amount",
        "expression": "SUM(amount)",
        "currency": '{"symbol": "CAD", "symbolPosition": "suffix"}',
    }
    result = schema.load(data)
    assert result["currency"] == {"symbol": "CAD", "symbolPosition": "suffix"}


def test_import_v1_column_schema_validates_date_formats() -> None:
    """ImportV1ColumnSchema validates python_date_format/datetime_format the
    same way the edit (PUT) schema does, so the import path does not accept a
    format string the edit path would reject."""
    from superset.datasets.schemas import ImportV1ColumnSchema

    schema = ImportV1ColumnSchema()

    ok = schema.load(
        {"column_name": "ds", "python_date_format": "%Y-%m-%d", "is_dttm": True}
    )
    assert ok["python_date_format"] == "%Y-%m-%d"

    with pytest.raises(ValidationError):
        schema.load({"column_name": "ds", "python_date_format": "%Y-%m-%d'"})

    with pytest.raises(ValidationError):
        schema.load({"column_name": "ds", "datetime_format": "not a format'"})


def test_import_v1_column_schema_accepts_non_iso_date_format() -> None:
    """A non-ISO ``python_date_format`` (``%d/%m/%Y``) loads on import, so a
    dataset exported with one can be imported again."""
    from superset.datasets.schemas import ImportV1ColumnSchema

    loaded = ImportV1ColumnSchema().load(
        {"column_name": "ds", "python_date_format": "%d/%m/%Y", "is_dttm": True}
    )
    assert loaded["python_date_format"] == "%d/%m/%Y"


def test_dataset_put_schema_accepts_non_iso_date_format() -> None:
    """The dataset edit (PUT) schema accepts a non-ISO ``python_date_format``
    and still rejects a value that isn't a format."""
    from superset.datasets.schemas import DatasetPutSchema
    from superset.exceptions import SupersetMarshmallowValidationError

    schema = DatasetPutSchema()
    loaded = schema.load(
        {"columns": [{"column_name": "ds", "python_date_format": "%d/%m/%Y"}]}
    )
    assert loaded["columns"][0]["python_date_format"] == "%d/%m/%Y"

    with pytest.raises(SupersetMarshmallowValidationError):
        schema.load(
            {"columns": [{"column_name": "ds", "python_date_format": "%d/%m/%Y'"}]}
        )


def test_dataset_put_schema_accepts_certification_metadata() -> None:
    """
    GET /api/v1/dataset/<id> exposes the certification/warning properties on
    every column and metric. Echoing that payload back on PUT must load, and
    the flat keys must be emitted after ``extra`` so they win on ``setattr``.
    """
    from superset.datasets.schemas import DatasetPutSchema

    flat = {
        "certified_by": "Data Platform",
        "certification_details": "details",
        "warning_markdown": "**warn**",
        "is_certified": True,
    }
    payload = {
        "columns": [{**flat, "column_name": "a", "extra": "{}"}],
        "metrics": [
            {**flat, "metric_name": "m", "expression": "COUNT(*)", "extra": "{}"}
        ],
    }

    result = DatasetPutSchema().load(payload)

    for item in [*result["columns"], *result["metrics"]]:
        keys = list(item)
        assert keys.index("extra") < keys.index("certified_by")
        assert {k: item.get(k) for k in flat} == {**flat, "is_certified": None}


@pytest.mark.parametrize(
    "item, expected",
    [
        ({"is_certified": False}, {"is_certified": False}),
        ({"is_certified": True}, {"is_certified": True}),
        ({"is_certified": False, "certified_by": "x"}, {"certified_by": "x"}),
        (
            {"is_certified": True, "certification_details": None},
            {"certification_details": None},
        ),
    ],
)
def test_dataset_put_schema_resolves_is_certified(
    item: dict[str, Any], expected: dict[str, Any]
) -> None:
    """``is_certified`` is kept only when the certification keys are absent."""
    from superset.datasets.schemas import DatasetColumnsPutSchema

    result = DatasetColumnsPutSchema().load({"column_name": "a", **item})

    assert result == {"column_name": "a", **expected}


@pytest.mark.parametrize("fmt", [None, ",.2f", ".3s", "SMART_NUMBER", "DURATION"])
def test_metric_put_schema_accepts_valid_d3format(fmt: Any) -> None:
    from superset.datasets.schemas import DatasetMetricsPutSchema

    result = DatasetMetricsPutSchema().load(
        {"metric_name": "m", "expression": "COUNT(*)", "d3format": fmt}
    )
    assert result["metric_name"] == "m"


@pytest.mark.parametrize(
    "fmt",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "nulld2fxk)",
        ",.2f<b>",
        "SMART_NUMBER<",
    ],
)
def test_metric_put_schema_rejects_invalid_d3format(fmt: str) -> None:
    from superset.datasets.schemas import DatasetMetricsPutSchema

    with pytest.raises(ValidationError) as exc:
        DatasetMetricsPutSchema().load(
            {"metric_name": "m", "expression": "COUNT(*)", "d3format": fmt}
        )
    assert exc.value.messages == {
        "d3format": [
            "Invalid number format: must be a d3-format specifier or a "
            "supported named format"
        ]
    }


def test_metric_put_schema_rejects_over_max_length_d3format() -> None:
    from superset.datasets.schemas import DatasetMetricsPutSchema

    # A well-formed specifier that exceeds the 128-char column limit.
    too_long = "," + "." + "1" * 130 + "f"
    with pytest.raises(ValidationError) as exc:
        DatasetMetricsPutSchema().load(
            {"metric_name": "m", "expression": "COUNT(*)", "d3format": too_long}
        )
    assert "d3format" in exc.value.messages


def test_dataset_put_schema_reports_offending_metric_index() -> None:
    from superset.datasets.schemas import DatasetPutSchema
    from superset.exceptions import SupersetMarshmallowValidationError

    # DatasetPutSchema.handle_error wraps marshmallow errors in a SIP-40 error
    # (HTTP 422); the nested payload still points at the offending metric index.
    with pytest.raises(SupersetMarshmallowValidationError) as exc:
        DatasetPutSchema().load(
            {
                "metrics": [
                    {"metric_name": "ok", "expression": "COUNT(*)", "d3format": ",.2f"},
                    {
                        "metric_name": "bad",
                        "expression": "COUNT(*)",
                        "d3format": "<script>alert(1)</script>",
                    },
                ]
            }
        )
    messages = exc.value.error.extra["messages"]
    assert 1 in messages["metrics"]
    assert "d3format" in messages["metrics"][1]


def test_import_metric_schema_rejects_invalid_d3format() -> None:
    from superset.datasets.schemas import ImportV1MetricSchema

    with pytest.raises(ValidationError) as exc:
        ImportV1MetricSchema().load(
            {
                "metric_name": "m",
                "expression": "COUNT(*)",
                "d3format": "<img src=x onerror=alert(1)>",
            }
        )
    assert "d3format" in exc.value.messages


LIMITS: dict[str, Any] = {
    "schema_version": 1,
    "max_span": {"quantity": 90, "time_grain": "P1D"},
    "max_look_back": {"quantity": 13, "time_grain": "P1M"},
    "max_look_forward": {"quantity": 0, "time_grain": "P1D"},
}
NO_LIMITS: dict[str, Any] = {
    "schema_version": 1,
    "max_span": None,
    "max_look_back": None,
    "max_look_forward": None,
}


@pytest.fixture
def limits_on(mocker: MockerFixture) -> None:
    set_limits_flag(mocker)


@pytest.fixture
def limits_off(mocker: MockerFixture) -> None:
    set_limits_flag(mocker, False)


def import_v1_dataset_config(**overrides: Any) -> dict[str, Any]:
    return {
        "table_name": "my_table",
        "uuid": "10808100-158b-42c4-842e-f32b99d88dfb",
        "version": "1.0.0",
        "database_uuid": "a2dc77af-e654-49bb-b321-40f6b559a1ee",
        **overrides,
    }


BAD_EXTRA = [
    {
        "time_range_limits": {
            **LIMITS,
            "max_span": {"quantity": 0, "time_grain": "P1D"},
        }
    },
    {
        "time_range_limits": {
            **LIMITS,
            "max_span": {"quantity": "90", "time_grain": "P1D"},
        }
    },
    {"time_range_limits": {**LIMITS, "max_range_day": 90}},
    {"time_range_limits": {**LIMITS, "max_look_back": {"quantity": 13}}},
    {
        "time_range_limits": {
            **LIMITS,
            "max_look_forward": {"quantity": 1, "time_grain": "tomorrow"},
        }
    },
    {"time_range_limits": {**LIMITS, "schema_version": 2}},
    {"time_range_limits": {"max_range": "90 days"}},
    {"time_range_limits": {}},
    {"time_range_limits": []},
    {"certification": {}, "time_range_limits": "90"},
    json.dumps(
        {
            "time_range_limits": {
                **LIMITS,
                "max_look_back": {"quantity": -1, "time_grain": "P1D"},
            }
        }
    ),
]


@pytest.mark.parametrize("extra", BAD_EXTRA)
def test_import_v1_dataset_schema_rejects_bad_time_range_limits(
    extra: Any, limits_on: None
) -> None:
    from superset.datasets.schemas import ImportV1DatasetSchema

    with pytest.raises(ValidationError) as excinfo:
        ImportV1DatasetSchema().load(import_v1_dataset_config(extra=extra))

    assert list(excinfo.value.messages) == ["extra"]


@pytest.mark.parametrize("extra", BAD_EXTRA)
def test_import_v1_dataset_schema_keeps_a_bad_policy_with_the_flag_off(
    extra: Any, limits_off: None
) -> None:
    from superset.datasets.schemas import ImportV1DatasetSchema

    loaded = ImportV1DatasetSchema().load(import_v1_dataset_config(extra=extra))

    expected = json.loads(extra) if isinstance(extra, str) else extra
    assert loaded["extra"] == expected


@pytest.mark.parametrize(
    "extra",
    [
        {"time_range_limits": LIMITS},
        json.dumps({"time_range_limits": {**LIMITS, "max_look_back": None}}),
        {"time_range_limits": None},
        {"time_range_limits": NO_LIMITS},
        {"certification": {"certified_by": "me"}},
        {},
        None,
        "",
        "not json",
        "123",
        "[]",
        123,
        [],
        True,
    ],
)
def test_import_v1_dataset_schema_accepts_valid_extra(extra: Any) -> None:
    from superset.datasets.schemas import ImportV1DatasetSchema

    loaded = ImportV1DatasetSchema().load(import_v1_dataset_config(extra=extra))

    if isinstance(extra, dict):
        assert loaded["extra"] == extra
    elif isinstance(extra, str) and extra.startswith("{"):
        assert loaded["extra"] == json.loads(extra)
    else:
        assert loaded["extra"] is None


@pytest.mark.parametrize(
    "extra, expected",
    [
        ("", None),
        ("  ", None),
        ("not json", None),
        ("123", None),
        ("[]", None),
        ("true", None),
        (123, None),
        ([], None),
        (True, None),
        ("{}", {}),
        ('{"warning_markdown": "careful"}', {"warning_markdown": "careful"}),
        ({"warning_markdown": "careful"}, {"warning_markdown": "careful"}),
        (None, None),
    ],
)
def test_import_v1_dataset_schema_reads_child_extra(
    extra: Any, expected: dict[str, Any] | None
) -> None:
    """A column or metric whose extra is not a JSON object can still be imported."""
    from superset.datasets.schemas import ImportV1DatasetSchema

    loaded = ImportV1DatasetSchema().load(
        import_v1_dataset_config(
            columns=[{"column_name": "a", "extra": extra}],
            metrics=[{"metric_name": "m", "expression": "COUNT(*)", "extra": extra}],
        )
    )

    assert loaded["columns"][0]["extra"] == expected
    assert loaded["metrics"][0]["extra"] == expected


def test_import_v1_dataset_schema_keys_errors_by_field(
    mocker: MockerFixture, session: Session
) -> None:
    from flask import current_app

    from superset.connectors.sqla.models import SqlaTable
    from superset.datasets.schemas import ImportV1DatasetSchema

    SqlaTable.metadata.create_all(session.get_bind())
    set_limits_flag(mocker)
    mocker.patch.dict(
        current_app.config,
        {
            "TIME_RANGE_LIMITS_GLOBAL": {
                **NO_LIMITS,
                "max_span": {"quantity": 12, "time_grain": "P1W"},
            }
        },
    )

    def load(quantity: int) -> dict[str, Any]:
        limits = {**NO_LIMITS, "max_span": {"quantity": quantity, "time_grain": "P1W"}}
        with pytest.raises(ValidationError) as excinfo:
            ImportV1DatasetSchema().load(
                import_v1_dataset_config(extra={"time_range_limits": limits})
            )
        return excinfo.value.messages

    assert list(load(0)["extra"]) == ["time_range_limits.max_span.quantity"]
    assert load(13) == {
        "extra": {
            "time_range_limits.max_span.quantity": [
                "Dataset longest range must be 12 weeks or less."
            ]
        }
    }


def test_import_v1_dataset_schema_without_extra() -> None:
    from superset.datasets.schemas import ImportV1DatasetSchema

    assert "extra" not in ImportV1DatasetSchema().load(import_v1_dataset_config())


def test_time_range_limits_round_trip_through_export_and_import(
    session: Session,
) -> None:
    import uuid

    import yaml

    from superset import db
    from superset.commands.dataset.export import ExportDatasetsCommand
    from superset.commands.dataset.importers.v1.utils import import_dataset
    from superset.connectors.sqla.models import SqlaTable
    from superset.datasets.schemas import ImportV1DatasetSchema
    from superset.models.core import Database

    SqlaTable.metadata.create_all(db.session.get_bind())  # pylint: disable=no-member
    database = Database(database_name="my_database", sqlalchemy_uri="sqlite://")
    db.session.add(database)
    db.session.flush()

    extra = {"certification": {"certified_by": "me"}, "time_range_limits": LIMITS}
    dataset = SqlaTable(
        table_name="my_table", database=database, extra=json.dumps(extra)
    )
    db.session.add(dataset)
    db.session.flush()

    exported = yaml.safe_load(
        ExportDatasetsCommand._file_content(dataset)  # pylint: disable=protected-access
    )
    assert exported["extra"] == extra

    config = ImportV1DatasetSchema().load(exported)
    config.update(database_id=database.id, uuid=uuid.uuid4(), table_name="copy")
    imported = import_dataset(config, ignore_permissions=True)

    assert imported.id != dataset.id
    assert json.loads(imported.extra) == extra


@pytest.mark.parametrize(
    "key",
    ["0", "1768471200", "-9223372036854775808", "9223372036854775807"],
)
def test_validate_partition_key_accepts_64_bit_integers(key: str) -> None:
    validate_partition_key(key)


@pytest.mark.parametrize(
    "key",
    [
        "1768471200\n",
        " 1",
        "1.0",
        "",
        "-",
        "9223372036854775808",
        "-9223372036854775809",
        "123456789012345678901",
    ],
)
def test_validate_partition_key_refuses_anything_else(key: str) -> None:
    """A trailing newline passed a `$` anchor; out-of-range keys reached the engine."""
    with pytest.raises(ValidationError) as excinfo:
        validate_partition_key(key)
    # One message, not one per character of a lazy string.
    assert excinfo.value.messages == [
        "A partition key must be a whole number within the 64-bit range."
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("3.5", 3.5), (3.5, 3.5), ("-5.75", -5.75), ("3", 3.0), (None, None)],
)
def test_dataset_put_schema_accepts_fractional_offset(
    raw: str | float | None, expected: float | None
) -> None:
    """The Hours offset may be fractional, sent as a number or a numeric string."""
    assert DatasetPutSchema().load({"offset": raw})["offset"] == expected
