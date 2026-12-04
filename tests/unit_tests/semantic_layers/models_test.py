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

"""Tests for semantic layer models."""

from __future__ import annotations

import os
import uuid
from collections.abc import Hashable, Iterator
from dataclasses import replace
from datetime import date, datetime, timezone
from itertools import permutations
from pathlib import Path
from typing import Any, cast
from unittest.mock import ANY, MagicMock, patch, PropertyMock

import pyarrow as pa
import pytest
from flask import Flask
from flask.testing import FlaskClient
from pytest_mock import MockerFixture
from sqlalchemy import inspect, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session
from superset_core.semantic_layers.context import ExecutionMethod
from superset_core.semantic_layers.errors import SemanticResultCompletenessReason
from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    Filter,
    Grain,
    GrainDefault,
    Grains,
    Metric,
    Operator,
    PredicateType,
    SemanticRequest,
    SemanticResult,
)
from superset_core.semantic_layers.view import SemanticViewFeature
from werkzeug.test import TestResponse

from superset.common.query_context_factory import QueryContextFactory
from superset.common.query_object import QueryObject
from superset.common.tabular_query import _resolve_time_column
from superset.exceptions import QueryObjectValidationError
from superset.semantic_layers.models import (
    ColumnMetadata,
    get_column_type,
    MetricMetadata,
    SemanticLayer,
    SemanticView,
)
from superset.superset_typing import ExplorableData
from superset.utils.core import GenericDataType

# =============================================================================
# get_column_type tests
# =============================================================================


@pytest.fixture
def explicit_model_namespace(app: Flask, mocker: MockerFixture) -> Iterator[None]:
    """Give transient model tests an identity without a metadata-store fixture."""
    mocker.patch.dict(
        app.config, {"SEMANTIC_LAYER_CACHE_NAMESPACE": "model-unit-tests"}
    )
    durable_lookup: MagicMock = mocker.patch(
        "superset.semantic_layers.models.metadata_namespace"
    )
    yield
    durable_lookup.assert_not_called()


@pytest.mark.parametrize(
    "grains, expected",
    [
        ((None, Grains.DAY, Grains.HOUR), None),
        ((Grains.DAY, Grains.HOUR, Grains.MONTH), Grains.HOUR),
        ((Grain("Custom B", "P5D"), Grain("Custom A", "P2D")), Grain("A", "P2D")),
    ],
)
def test_column_metadata_preserves_declared_default(
    grains: tuple[Grain | None, ...], expected: Grain | None
) -> None:
    """Metadata preserves the declared native, standard or custom default."""
    dimension: Dimension = Dimension(
        "event_time",
        "event_time",
        pa.timestamp("us"),
        grains=frozenset(grain for grain in grains if grain is not None),
        allows_default_grain=None in grains,
        omitted_grain=expected or GrainDefault.NATIVE,
        ungrained_filter=expected or GrainDefault.NATIVE,
    )
    dimensions: tuple[Dimension, ...] = (dimension,)
    implementation: MagicMock = MagicMock()
    view: SemanticView = SemanticView()
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=PropertyMock,
        return_value=implementation,
    ):
        for ordering in permutations(dimensions):
            implementation.get_dimensions.return_value = ordering
            implementation.get_compatible_dimensions.side_effect = (
                lambda selected_metrics,
                selected_dimensions: implementation.get_dimensions()
            )
            assert len(view._unique_dimensions) == 1
            assert view._unique_dimensions[0].omitted_grain == (
                expected or GrainDefault.NATIVE
            )


def test_column_metadata_rejects_ambiguous_grain_ids() -> None:
    """Metadata must not hide an ambiguity that prevents query mapping."""
    implementation: MagicMock = MagicMock()
    implementation.get_dimensions.return_value = {
        Dimension(
            "a", "event_time", pa.timestamp("us"), grains=frozenset({Grains.MONTH})
        ),
        Dimension(
            "b", "event_time", pa.timestamp("us"), grains=frozenset({Grains.MONTH})
        ),
        Dimension("raw", "event_time", pa.timestamp("us")),
    }
    implementation.get_compatible_dimensions.side_effect = (
        lambda selected_metrics, selected_dimensions: implementation.get_dimensions()
    )
    view: SemanticView = SemanticView()
    with (
        patch.object(
            SemanticView,
            "implementation",
            new_callable=PropertyMock,
            return_value=implementation,
        ),
        pytest.raises(QueryObjectValidationError, match="ambiguous"),
    ):
        _columns: list[ColumnMetadata] = view.columns


def test_get_column_type_temporal_date() -> None:
    """Test that date types map to TEMPORAL."""
    assert get_column_type(pa.date32()) == GenericDataType.TEMPORAL
    assert get_column_type(pa.date64()) == GenericDataType.TEMPORAL


def test_get_column_type_temporal_timestamp() -> None:
    """Test that timestamp types map to TEMPORAL."""
    assert get_column_type(pa.timestamp("us")) == GenericDataType.TEMPORAL


def test_get_column_type_temporal_time() -> None:
    """Test that time types map to TEMPORAL."""
    assert get_column_type(pa.time64("us")) == GenericDataType.TEMPORAL
    assert get_column_type(pa.time32("ms")) == GenericDataType.TEMPORAL


def test_get_column_type_numeric_integer() -> None:
    """Test that integer types map to NUMERIC."""
    assert get_column_type(pa.int64()) == GenericDataType.NUMERIC
    assert get_column_type(pa.int32()) == GenericDataType.NUMERIC


def test_get_column_type_numeric_float() -> None:
    """Test that float types map to NUMERIC."""
    assert get_column_type(pa.float64()) == GenericDataType.NUMERIC


def test_get_column_type_numeric_decimal() -> None:
    """Test that decimal types map to NUMERIC."""
    assert get_column_type(pa.decimal128(38, 10)) == GenericDataType.NUMERIC


def test_get_column_type_numeric_duration() -> None:
    """Test that duration types map to NUMERIC."""
    assert get_column_type(pa.duration("us")) == GenericDataType.NUMERIC


def test_get_column_type_boolean() -> None:
    """Test that boolean types map to BOOLEAN."""
    assert get_column_type(pa.bool_()) == GenericDataType.BOOLEAN


def test_get_column_type_string() -> None:
    """Test that string types map to STRING."""
    assert get_column_type(pa.utf8()) == GenericDataType.STRING
    assert get_column_type(pa.large_utf8()) == GenericDataType.STRING


def test_get_column_type_binary() -> None:
    """Test that binary types map to STRING."""
    assert get_column_type(pa.binary()) == GenericDataType.STRING


def test_get_column_type_unknown() -> None:
    """Test that unknown types default to STRING."""
    assert get_column_type(pa.null()) == GenericDataType.STRING


# =============================================================================
# MetricMetadata tests
# =============================================================================


def test_metric_metadata_required_fields() -> None:
    """Test MetricMetadata with required fields only."""
    metadata = MetricMetadata(
        metric_name="revenue",
        expression="SUM(amount)",
    )
    assert metadata.metric_name == "revenue"
    assert metadata.expression == "SUM(amount)"
    assert metadata.verbose_name is None
    assert metadata.description is None
    assert metadata.d3format is None
    assert metadata.currency is None
    assert metadata.warning_text is None
    assert metadata.certified_by is None
    assert metadata.certification_details is None


def test_metric_metadata_all_fields() -> None:
    """Test MetricMetadata with all fields."""
    metadata = MetricMetadata(
        metric_name="revenue",
        expression="SUM(amount)",
        verbose_name="Total Revenue",
        description="Sum of all revenue",
        d3format="$,.2f",
        currency={"symbol": "$", "symbolPosition": "prefix"},
        warning_text="Data may be incomplete",
        certified_by="Data Team",
        certification_details="Verified Q1 2024",
    )
    assert metadata.metric_name == "revenue"
    assert metadata.expression == "SUM(amount)"
    assert metadata.verbose_name == "Total Revenue"
    assert metadata.description == "Sum of all revenue"
    assert metadata.d3format == "$,.2f"
    assert metadata.currency == {"symbol": "$", "symbolPosition": "prefix"}
    assert metadata.warning_text == "Data may be incomplete"
    assert metadata.certified_by == "Data Team"
    assert metadata.certification_details == "Verified Q1 2024"


# =============================================================================
# ColumnMetadata tests
# =============================================================================


def test_column_metadata_required_fields() -> None:
    """Test ColumnMetadata with required fields only."""
    metadata = ColumnMetadata(
        column_name="order_date",
        type="DATE",
        is_dttm=True,
    )
    assert metadata.column_name == "order_date"
    assert metadata.type == "DATE"
    assert metadata.is_dttm is True
    assert metadata.verbose_name is None
    assert metadata.description is None
    assert metadata.groupby is True
    assert metadata.filterable is True
    assert metadata.expression is None
    assert metadata.python_date_format is None
    assert metadata.advanced_data_type is None
    assert metadata.extra is None


def test_column_metadata_all_fields() -> None:
    """Test ColumnMetadata with all fields."""
    metadata = ColumnMetadata(
        column_name="order_date",
        type="DATE",
        is_dttm=True,
        verbose_name="Order Date",
        description="Date of the order",
        groupby=True,
        filterable=True,
        expression="DATE(order_timestamp)",
        python_date_format="%Y-%m-%d",
        advanced_data_type="date",
        extra='{"grain": "day"}',
    )
    assert metadata.column_name == "order_date"
    assert metadata.type == "DATE"
    assert metadata.is_dttm is True
    assert metadata.verbose_name == "Order Date"
    assert metadata.description == "Date of the order"
    assert metadata.groupby is True
    assert metadata.filterable is True
    assert metadata.expression == "DATE(order_timestamp)"
    assert metadata.python_date_format == "%Y-%m-%d"
    assert metadata.advanced_data_type == "date"
    assert metadata.extra == '{"grain": "day"}'


# =============================================================================
# SemanticLayer tests
# =============================================================================


def test_semantic_layer_repr_with_name() -> None:
    """Test SemanticLayer __repr__ with name."""
    layer = SemanticLayer()
    layer.name = "My Semantic Layer"
    layer.uuid = uuid.uuid4()
    assert repr(layer) == "My Semantic Layer"


def test_semantic_layer_repr_without_name() -> None:
    """Test SemanticLayer __repr__ without name (uses uuid)."""
    layer = SemanticLayer()
    layer.name = None
    test_uuid = uuid.uuid4()
    layer.uuid = test_uuid
    assert repr(layer) == str(test_uuid)


def test_semantic_layer_implementation_not_implemented(mocker: MockerFixture) -> None:
    """Test that implementation raises KeyError for unregistered type."""
    mocker.patch(
        "superset.semantic_layers.execution.semantic_namespace", return_value="test"
    )
    layer: SemanticLayer = SemanticLayer()
    with pytest.raises(KeyError):
        _ = layer.implementation


def test_semantic_layer_implementation_is_scoped_to_owning_session(
    session: Session, mocker: MockerFixture
) -> None:
    """The same identity reuses bindings within, but never across, ORM sessions."""
    from flask import current_app
    from flask_appbuilder.security.sqla.models import User

    from superset.utils.core import override_user
    from tests.unit_tests.semantic_layers.conftest import LegacyLayer

    engine: Engine = cast(Engine, session.get_bind())
    SemanticLayer.metadata.create_all(engine)
    layer_id: uuid.UUID = uuid.uuid4()
    session.add(
        SemanticLayer(
            uuid=layer_id, name="Session scoped", type="test", configuration="{}"
        )
    )
    session.commit()
    mocker.patch.dict(
        current_app.config, {"SEMANTIC_LAYER_CACHE_NAMESPACE": "session-test"}
    )
    mocker.patch.dict("superset.semantic_layers.models.registry", {"test": LegacyLayer})
    factory: MagicMock = mocker.spy(LegacyLayer, "from_configuration")
    first_session: Session
    second_session: Session
    with (
        override_user(User(id=7)),
        Session(engine) as first_session,
        Session(engine) as second_session,
    ):
        first_layer: SemanticLayer | None = first_session.get(SemanticLayer, layer_id)
        second_layer: SemanticLayer | None = second_session.get(SemanticLayer, layer_id)
        assert first_layer is not None
        assert second_layer is not None
        assert first_layer is not second_layer
        first: LegacyLayer = cast(LegacyLayer, first_layer.implementation)
        assert first_layer.implementation is first
        second: LegacyLayer = cast(LegacyLayer, second_layer.implementation)
        assert second_layer.implementation is second
        assert first_layer.implementation is first
        assert first.context == second.context
        assert first.context.principal_id == "7"
        assert first is not second
        assert factory.call_count == 2


@pytest.mark.usefixtures("explicit_model_namespace")
def test_semantic_layer_implementation(mocker: MockerFixture) -> None:
    """Test that implementation returns a configured semantic layer."""
    from superset.semantic_layers.execution import current_host_execution_context

    mocker.patch(
        "superset.semantic_layers.execution.semantic_namespace", return_value="test"
    )
    layer: SemanticLayer = SemanticLayer(
        type="test_type", configuration='{"key": "value"}'
    )
    mock_class: MagicMock = MagicMock(
        supported_execution_methods={ExecutionMethod.CONNECTION}
    )
    mock_impl: MagicMock = mock_class.from_configuration.return_value
    with patch.dict(
        "superset.semantic_layers.models.registry", {"test_type": mock_class}
    ):
        assert layer.implementation is mock_impl
        assert layer.implementation is mock_impl
    mock_class.from_configuration.assert_called_once_with(
        {"key": "value"},
        cache_token=layer.metadata_generation,
        context=current_host_execution_context(),
        credentials=None,
        transport=ANY,
    )


# =============================================================================
# SemanticView tests
# =============================================================================


@pytest.fixture
def mock_dimensions() -> list[Dimension]:
    """Create mock dimensions for testing."""
    return [
        Dimension(
            id="orders.order_date",
            name="order_date",
            type=pa.date32(),
            definition="orders.order_date",
            description="Date of the order",
            grains=frozenset({Grains.DAY}),
            allows_default_grain=False,
            omitted_grain=Grains.DAY,
            ungrained_filter=Grains.DAY,
            verbose_name="Order date",
        ),
        Dimension(
            id="products.category",
            name="category",
            type=pa.utf8(),
            definition="products.category",
            description="Product category",
            verbose_name="Category",
        ),
    ]


@pytest.fixture
def mock_metrics() -> list[Metric]:
    """Create mock metrics for testing."""
    return [
        Metric(
            id="orders.revenue",
            name="revenue",
            type=pa.float64(),
            definition="SUM(orders.amount)",
            description="Total revenue",
            verbose_name="Total revenue",
            d3format="$,.2f",
        ),
        Metric(
            id="orders.count",
            name="order_count",
            type=pa.int64(),
            definition="COUNT(*)",
            description="Number of orders",
            verbose_name="Order count",
            d3format=",.0f",
        ),
    ]


@pytest.fixture
def mock_implementation(
    mock_dimensions: list[Dimension],
    mock_metrics: list[Metric],
) -> MagicMock:
    """Create a mock implementation."""
    impl = MagicMock()
    impl.get_dimensions.return_value = mock_dimensions
    impl.get_compatible_dimensions.side_effect = (
        lambda selected_metrics, selected_dimensions: impl.get_dimensions()
    )
    impl.get_metrics.return_value = mock_metrics
    impl.uid.return_value = "semantic_view_uid_123"
    impl.features = frozenset()
    impl.preferred_temporal_dimension = None
    return impl


@pytest.fixture
def semantic_view(
    mock_implementation: MagicMock, mocker: MockerFixture
) -> SemanticView:
    """Create a SemanticView with mocked implementation."""
    layer = SemanticLayer()
    layer.name = "Test Layer"
    layer.uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")
    layer.perm = "[Test Layer](id:87654321432187654321876543218765)"

    view = SemanticView()
    view.name = "Orders View"
    view.description = "View of order data"
    view.id = 1
    view.uuid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    view.semantic_layer_uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")
    view.semantic_layer = layer
    view.cache_timeout = 3600
    view.configuration = "{}"
    view.perm = "[Test Layer].[Orders View](id:1)"

    mocker.patch.object(
        SemanticView,
        "implementation",
        new_callable=PropertyMock,
        return_value=mock_implementation,
    )

    return view


def test_semantic_view_repr_with_name() -> None:
    """Test SemanticView __repr__ with name."""
    view = SemanticView()
    view.name = "My View"
    view.uuid = uuid.uuid4()
    assert repr(view) == "My View"


def test_semantic_view_repr_without_name() -> None:
    """Test SemanticView __repr__ without name (uses uuid)."""
    view = SemanticView()
    view.name = None
    test_uuid = uuid.uuid4()
    view.uuid = test_uuid
    assert repr(view) == str(test_uuid)


def test_semantic_view_type() -> None:
    """Test SemanticView type property."""
    view = SemanticView()
    assert view.type == "semantic_view"


def test_semantic_view_table_name() -> None:
    """Test SemanticView table_name property."""
    view = SemanticView()
    view.name = "Orders View"
    assert view.table_name == "Orders View"


def test_semantic_view_kind() -> None:
    """Test SemanticView kind property."""
    view = SemanticView()
    assert view.kind == "semantic_view"


def test_semantic_view_offset() -> None:
    """Test SemanticView offset property."""
    view = SemanticView()
    assert view.offset == 0


def test_semantic_view_is_rls_supported() -> None:
    """Test SemanticView is_rls_supported property."""
    view = SemanticView()
    assert view.is_rls_supported is False


def test_semantic_view_query_language() -> None:
    """Test SemanticView query_language property."""
    view = SemanticView()
    assert view.query_language is None


def test_semantic_view_get_query_str() -> None:
    """Reject query previews that cannot provide a semantic provider request."""
    view: SemanticView = SemanticView()
    with pytest.raises(
        QueryObjectValidationError, match="produced when the chart runs"
    ):
        view.get_query_str({})


def test_semantic_query_placeholder_is_absent() -> None:
    """Keep the retired placeholder out of backend and frontend source."""
    root: Path = Path(__file__).resolve().parents[3]
    directory: Path
    current: str
    directories: list[str]
    filenames: list[str]
    filename: str
    for directory in (root / "superset", root / "superset-frontend" / "src"):
        for current, directories, filenames in os.walk(directory):
            directories[:] = sorted(set(directories) - {"static", "__pycache__"})
            for filename in filenames:
                source: Path = Path(current) / filename
                if source.suffix in {".py", ".ts", ".tsx", ".js", ".jsx"}:
                    assert (
                        b"Not implemented for semantic layers"
                        not in source.read_bytes()
                    ), str(source)


def test_semantic_view_query_endpoint_returns_error(
    client: FlaskClient,
    full_api_access: None,
    mocker: MockerFixture,
) -> None:
    """Return a semantic query validation error in the chart-data envelope."""
    view: SemanticView = SemanticView(id=1)
    implementation: MagicMock = MagicMock()
    implementation.get_dimensions.return_value = []
    implementation.get_compatible_dimensions.side_effect = (
        lambda selected_metrics, selected_dimensions: implementation.get_dimensions()
    )
    implementation.get_metrics.return_value = []
    mocker.patch.object(
        SemanticView,
        "implementation",
        new_callable=PropertyMock,
        return_value=implementation,
    )
    mocker.patch(
        "superset.daos.datasource.DatasourceDAO.get_datasource", return_value=view
    )
    mocker.patch.object(SemanticView, "raise_for_access")

    response: TestResponse = client.post(
        "/api/v1/chart/data",
        json={
            "datasource": {"id": 1, "type": "semantic_view"},
            "queries": [{}],
            "result_type": "query",
            "result_format": "json",
        },
    )

    assert response.status_code == 200
    assert response.json["result"][0]["error"]
    assert response.json["result"][0]["language"] is None
    assert "query" not in response.json["result"][0]


@pytest.mark.parametrize("version", [None, "producer-v1", "producer-v2"])
@pytest.mark.usefixtures("explicit_model_namespace")
def test_semantic_view_get_extra_cache_keys(version: str | None) -> None:
    """Keep NULL normalization and producer guarantees in the result identity."""
    from superset.common.query_object import QueryObject

    provider: MagicMock = MagicMock()
    provider.result_cache_version = version
    view: SemanticView = SemanticView(semantic_layer=SemanticLayer(type="fixture"))
    query: QueryObject = QueryObject(
        columns=["category"],
        filters=[{"col": "category", "op": "NOT IN", "val": ["a"]}],
    )
    with patch.dict("superset.semantic_layers.models.registry", {"fixture": provider}):
        composed_key: str = query.cache_key(
            extra_cache_keys=view.get_extra_cache_keys({})
        )
        expected: list[Hashable] = [
            view.metadata_generation,
            "semantic-null-filters-v2",
            "semantic-grain-selection-v2",
        ]
        if version is not None:
            expected.append(("semantic-result-version", "fixture", version))
        assert composed_key != query.cache_key(
            extra_cache_keys=[expected[0], "semantic-null-filters-v1", *expected[2:]]
        )
        assert view.get_extra_cache_keys({}) == expected
        assert composed_key != query.cache_key(extra_cache_keys=expected[1:])
        assert composed_key != query.cache_key(
            extra_cache_keys=[expected[0], *expected[2:]]
        )
        assert composed_key != query.cache_key(
            extra_cache_keys=[
                key for key in expected if key != "semantic-grain-selection-v2"
            ]
        )
        assert composed_key != query.cache_key(extra_cache_keys=[])
        if version is not None:
            assert composed_key != query.cache_key(
                extra_cache_keys=[("semantic-result-version", "fixture", version)]
            )
            assert composed_key != query.cache_key(
                extra_cache_keys=["semantic-null-filters-v2"]
            )
        assert composed_key == query.cache_key(
            extra_cache_keys=view.get_extra_cache_keys({})
        )
    provider.assert_not_called()


@pytest.mark.parametrize(
    ("overrides", "marked"),
    [
        ({}, True),
        ({"series_limit_metric": None}, True),
        ({"series_limit_metric": "total_sales"}, False),
        ({"series_limit": 0}, False),
        ({"series_columns": []}, False),
        ({"columns": []}, False),
        ({"metrics": []}, False),
    ],
)
def test_semantic_view_cache_keys_mark_default_series_rank(
    overrides: dict[str, Any], marked: bool, explicit_model_namespace: None
) -> None:
    """
    A series limit without a Sort by metric now ranks by the first metric, so its
    chart-data cache entries must not be shared with results ranked by name.
    """
    from superset.superset_typing import QueryObjectDict

    query_obj: dict[str, Any] = {
        "metrics": ["total_sales"],
        "columns": ["category"],
        "series_columns": ["category"],
        "series_limit": 5,
        **overrides,
    }
    provider: MagicMock = MagicMock()
    provider.result_cache_version = None
    view: SemanticView = SemanticView(semantic_layer=SemanticLayer(type="fixture"))
    with patch.dict("superset.semantic_layers.models.registry", {"fixture": provider}):
        keys: list[Hashable] = view.get_extra_cache_keys(
            cast(QueryObjectDict, query_obj)
        )

    assert ("semantic-series-rank-first-metric-v1" in keys) is marked


def test_semantic_view_perm() -> None:
    """Test SemanticView perm stores the view-level permission string."""
    view = SemanticView()
    view.perm = "[My Layer].[My View](id:42)"
    assert view.perm == "[My Layer].[My View](id:42)"


def test_semantic_view_perm_none_by_default() -> None:
    """Test SemanticView perm is None when not set."""
    view = SemanticView()
    assert view.perm is None


def test_semantic_view_get_perm() -> None:
    """Test SemanticView.get_perm() format: [layer].[view](id:N)."""
    layer = SemanticLayer()
    layer.name = "My Layer"
    layer.uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")

    view = SemanticView()
    view.id = 42
    view.name = "My View"
    view.semantic_layer = layer
    assert view.get_perm() == "[My Layer].[My View](id:42)"


def test_semantic_view_get_perm_without_layer() -> None:
    """Test get_perm uses 'unknown' when no semantic_layer."""
    view = SemanticView()
    view.id = 1
    view.name = "Orphan View"
    view.semantic_layer = None  # type: ignore
    assert view.get_perm() == "[unknown].[Orphan View](id:1)"


def test_semantic_view_uid(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
    mock_metrics: list[Metric],
) -> None:
    """Test SemanticView uid property."""
    view = SemanticView()
    view.name = "Test View"
    view.uuid = uuid.uuid4()
    view.semantic_layer_uuid = uuid.uuid4()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.uid == "semantic_view_uid_123"


def test_semantic_view_metrics(
    mock_implementation: MagicMock,
    mock_metrics: list[Metric],
) -> None:
    """Test SemanticView metrics property."""
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        metrics = view.metrics
        assert len(metrics) == 2
        assert metrics[0].metric_name == "revenue"
        assert metrics[0].expression == "SUM(orders.amount)"
        assert metrics[0].verbose_name == "Total revenue"
        assert metrics[0].description == "Total revenue"
        assert metrics[0].d3format == "$,.2f"
        assert metrics[1].metric_name == "order_count"


def test_semantic_view_columns(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """Test SemanticView columns property."""
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        columns = view.columns
        assert len(columns) == 2
        assert columns[0].column_name == "order_date"
        assert columns[0].type == "date32[day]"
        assert columns[0].is_dttm is True
        assert columns[0].verbose_name == "Order date"
        assert columns[0].description == "Date of the order"
        assert columns[1].column_name == "category"
        assert columns[1].type == "string"
        assert columns[1].is_dttm is False
        assert columns[1].verbose_name == "Category"


def test_semantic_view_column_names(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """Test SemanticView column_names property."""
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        column_names = view.column_names
        assert column_names == ["order_date", "category"]


def test_semantic_view_get_time_grains(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """Test SemanticView get_time_grains property."""
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        time_grains = view.get_time_grains()
        assert len(time_grains) == 1
        assert time_grains[0]["name"] == "Day"
        assert time_grains[0]["duration"] == "P1D"


def test_semantic_view_has_drill_by_columns_all_exist(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """Test has_drill_by_columns when all columns exist."""
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.has_drill_by_columns(["order_date", "category"]) is True


def test_semantic_view_has_drill_by_columns_some_missing(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """Test has_drill_by_columns when some columns are missing."""
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.has_drill_by_columns(["order_date", "nonexistent"]) is False


def test_semantic_view_has_drill_by_columns_empty(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """Test has_drill_by_columns with empty list."""
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.has_drill_by_columns([]) is True


def test_semantic_view_data(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
    mock_metrics: list[Metric],
) -> None:
    """Test SemanticView data property."""
    from superset.semantic_layers.models import SemanticLayer

    mock_implementation.configure_mock(selection_identity_version="cube-member-id-v1")
    layer = SemanticLayer()
    layer.name = "My Semantic Layer"
    layer.uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")
    layer.perm = "[My Semantic Layer](id:87654321432187654321876543218765)"

    view = SemanticView()
    view.name = "Orders View"
    view.description = "View of order data"
    view.id = 1
    view.uuid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    view.semantic_layer_uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")
    view.semantic_layer = layer
    view.cache_timeout = 3600

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        data = view.data

        # Check core fields
        assert data["id"] == 1
        assert data["uid"] == "semantic_view_uid_123"
        assert data["type"] == "semantic_view"
        assert data["semantic_selection_version"] == "cube-member-id-v1"
        assert data["name"] == "Orders View"
        assert data["description"] == "View of order data"
        assert data["cache_timeout"] == 3600
        assert data["database"] == {}
        assert data["parent"] == {"name": "My Semantic Layer"}

        # Check columns
        assert len(data["columns"]) == 2
        assert data["columns"][0]["column_name"] == "order_date"
        assert data["columns"][0]["type"] == "date32[day]"
        assert data["columns"][0]["is_dttm"] is True
        assert data["columns"][0]["type_generic"] == GenericDataType.TEMPORAL
        assert data["columns"][0]["verbose_name"] == "Order date"
        assert data["columns"][1]["column_name"] == "category"
        assert data["columns"][1]["type"] == "string"
        assert data["columns"][1]["type_generic"] == GenericDataType.STRING
        assert data["columns"][1]["verbose_name"] == "Category"

        # Check metrics
        assert len(data["metrics"]) == 2
        assert data["metrics"][0]["metric_name"] == "revenue"
        assert data["metrics"][0]["expression"] == "SUM(orders.amount)"
        assert data["metrics"][0]["verbose_name"] == "Total revenue"
        assert data["metrics"][0]["d3format"] == "$,.2f"
        assert data["metrics"][1]["metric_name"] == "order_count"
        assert data["metrics"][1]["verbose_name"] == "Order count"
        assert data["metrics"][1]["d3format"] == ",.0f"

        assert data["verbose_map"] == {
            "revenue": "Total revenue",
            "order_count": "Order count",
            "order_date": "Order date",
            "category": "Category",
        }
        assert data["column_formats"] == {
            "revenue": "$,.2f",
            "order_count": ",.0f",
        }

        # Check column_types and column_names
        assert data["column_types"] == [
            GenericDataType.TEMPORAL,
            GenericDataType.STRING,
        ]
        assert data["column_names"] == ["order_date", "category"]

        # Check other fields
        assert data["table_name"] == "Orders View"
        assert data["datasource_name"] == "Orders View"
        assert data["offset"] == 0
        # Semantic views don't model raw rows, so neither samples nor
        # drill-to-detail are available.
        assert data["supports_samples"] is False
        assert data["supports_drill_to_detail"] is False


def test_semantic_view_supports_samples_is_false() -> None:
    """The class-level flag opts SemanticView out of the Samples affordance."""
    assert SemanticView.supports_samples is False


def test_semantic_view_abc_features_default_empty() -> None:
    """A provider that declares nothing inherits an empty feature set.

    ``features`` is a class attribute with a ``frozenset()`` default, so
    ``implementation.features`` never raises for minimal providers and the
    picker degrades to Saved-only instead of a 500.
    """
    from superset_core.semantic_layers.view import (
        SemanticView as SemanticViewABC,
    )

    assert SemanticViewABC.features == frozenset()


def test_semantic_view_abc_preferred_temporal_dimension_is_optional() -> None:
    """Existing providers inherit no preferred temporal dimension."""
    from superset_core.semantic_layers.view import SemanticView as SemanticViewABC

    assert SemanticViewABC.preferred_temporal_dimension is None


@pytest.mark.parametrize(
    ("preferred", "expected"),
    [
        ("metric_time", "metric_time"),
        (None, None),
        ("missing_time", None),
        ("", None),
        (42, None),
        ("entity_name", None),
    ],
)
def test_semantic_view_data_honors_exposed_temporal_preference(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
    preferred: object,
    expected: str | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Backend and Explore use the same exposed temporal preference."""
    mock_implementation.get_dimensions.return_value = [
        Dimension(id="entity.time", name="entity_time", type=pa.date32()),
        Dimension(id="entity.name", name="entity_name", type=pa.string()),
        Dimension(id="metric.time", name="metric_time", type=pa.timestamp("us")),
    ]
    mock_implementation.get_compatible_dimensions.side_effect = (
        lambda selected_metrics,
        selected_dimensions: mock_implementation.get_dimensions()
    )
    mock_implementation.preferred_temporal_dimension = preferred

    assert semantic_view.main_dttm_col == expected
    data: ExplorableData = semantic_view.data

    assert data["columns"][0]["column_name"] == "entity_time"
    assert data["columns"][0]["is_dttm"] is True
    assert data["main_dttm_col"] == expected
    assert data["granularity_sqla"] == [
        ("entity_time", "entity_time"),
        ("metric_time", "metric_time"),
    ]
    if expected is not None:
        assert _resolve_time_column(semantic_view, semantic_view.name, None, True) == (
            expected
        )
    assert any(
        "preferred_temporal_dimension" in record.message for record in caplog.records
    ) is (preferred is not None and expected is None)


def test_semantic_view_preference_supplies_filter_granularity(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
) -> None:
    """A bounded ad-hoc axis uses the view's preferred time dimension for filters."""
    mock_implementation.get_dimensions.return_value = [
        Dimension(id="entity.time", name="entity_time", type=pa.date32()),
        Dimension(id="metric.time", name="metric_time", type=pa.timestamp("us")),
    ]
    mock_implementation.get_compatible_dimensions.side_effect = (
        lambda selected_metrics,
        selected_dimensions: mock_implementation.get_dimensions()
    )
    mock_implementation.preferred_temporal_dimension = "metric_time"
    axis: dict[str, str] = {
        "expressionType": "SQL",
        "sqlExpression": "amount / 10",
        "label": "amount_bucket",
    }
    query_object: MagicMock = MagicMock(spec=QueryObject)
    query_object.granularity = None
    query_object.from_dttm = datetime(2024, 1, 1, tzinfo=timezone.utc)
    query_object.to_dttm = datetime(2024, 1, 31, tzinfo=timezone.utc)
    query_object.time_range = "2024-01-01 : 2024-01-31"
    query_object.columns = [axis]
    query_object.post_processing = []
    query_object.filter = []

    QueryContextFactory()._apply_granularity(
        query_object, {"x_axis": axis}, semantic_view
    )

    assert query_object.granularity == "metric_time"
    assert query_object.columns == [axis]


def test_semantic_view_data_features_empty(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
) -> None:
    """A view with no declared features serializes an empty feature list."""
    mock_implementation.features = frozenset()

    data: ExplorableData = semantic_view.data

    assert data["semantic_view_features"] == []


def test_semantic_view_data_features_declared(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
) -> None:
    """Declared view features are serialized as their stable string values."""
    mock_implementation.features = frozenset(
        {
            SemanticViewFeature.ADHOC_COLUMN_EXPRESSIONS,
            SemanticViewFeature.GROUP_LIMIT,
        }
    )

    data: ExplorableData = semantic_view.data

    assert data["semantic_view_features"] == [
        "GROUP_LIMIT",
    ]
    # Declaring features must not change the expression-less dimension
    # contract from #41456: semantic dimensions stay "physical" to the UI.
    assert all(column["expression"] is None for column in data["columns"])


def test_semantic_view_data_features_tolerates_raw_string(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
) -> None:
    """Raw strings are ignored, while valid enum grants survive."""
    mock_implementation.features = frozenset(
        {SemanticViewFeature.GROUP_LIMIT, "CUSTOM_PROVIDER_FEATURE"}
    )

    data: ExplorableData = semantic_view.data

    assert data["semantic_view_features"] == [
        "GROUP_LIMIT",
    ]


def test_semantic_view_data_features_ignores_non_string_member(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
) -> None:
    """Non-enum values are ignored instead of serialized into capabilities."""
    mock_implementation.features = frozenset({SemanticViewFeature.GROUP_LIMIT, 7})

    data: ExplorableData = semantic_view.data

    assert data["semantic_view_features"] == ["GROUP_LIMIT"]


@pytest.fixture
def mock_grain_catalog_dimensions() -> list[Dimension]:
    """One temporal catalog member declares its supported grains and default."""
    base = {
        "id": "orders.created_at",
        "name": "created_at",
        "type": pa.timestamp("us"),
        "definition": "orders.created_at",
        "description": "Order timestamp",
    }
    return [
        Dimension(
            **base,
            grains=frozenset({Grains.HOUR, Grains.DAY, Grains.MONTH}),
            allows_default_grain=False,
            omitted_grain=Grains.HOUR,
            ungrained_filter=Grains.HOUR,
        ),
        Dimension(
            id="products.category",
            name="category",
            type=pa.utf8(),
            definition="products.category",
            description="Product category",
        ),
    ]


def test_semantic_view_columns_keep_one_grain_capable_member(
    mock_grain_catalog_dimensions: list[Dimension],
) -> None:
    """A time column with multiple supported grains is exposed once."""
    impl = MagicMock()
    impl.get_dimensions.return_value = mock_grain_catalog_dimensions
    impl.get_compatible_dimensions.side_effect = (
        lambda selected_metrics, selected_dimensions: impl.get_dimensions()
    )
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: impl),
    ):
        columns = view.columns
        assert [c.column_name for c in columns] == ["created_at", "category"]
        assert columns[0].is_dttm is True
        assert view.column_names == ["created_at", "category"]


def test_semantic_view_get_time_grains_dedupes_across_dimensions(
    mock_grain_catalog_dimensions: list[Dimension],
) -> None:
    """Grains shared across multiple time dimensions are returned once each."""
    extra_dim: Dimension = Dimension(
        id="shipments.shipped_at",
        name="shipped_at",
        type=pa.timestamp("us"),
        definition="shipments.shipped_at",
        description=None,
        grains=frozenset({Grains.DAY}),
        allows_default_grain=False,
        omitted_grain=Grains.DAY,
        ungrained_filter=Grains.DAY,
    )
    impl = MagicMock()
    impl.get_dimensions.return_value = mock_grain_catalog_dimensions + [extra_dim]
    impl.get_compatible_dimensions.side_effect = (
        lambda selected_metrics, selected_dimensions: impl.get_dimensions()
    )
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: impl),
    ):
        grains = view.get_time_grains()

    durations = sorted(grain["duration"] or "" for grain in grains)
    assert durations == sorted(["PT1H", "P1D", "P1M"])


def test_semantic_view_data_populates_time_grain_sqla(
    mock_grain_catalog_dimensions: list[Dimension],
    mock_metrics: list[Metric],
) -> None:
    """``data['time_grain_sqla']`` mirrors ``get_time_grains`` for the explore UI."""
    from superset.semantic_layers.models import SemanticLayer

    impl = MagicMock()
    impl.get_dimensions.return_value = mock_grain_catalog_dimensions
    impl.get_compatible_dimensions.side_effect = (
        lambda selected_metrics, selected_dimensions: impl.get_dimensions()
    )
    impl.get_metrics.return_value = mock_metrics
    impl.uid.return_value = "semantic_view_uid_123"
    impl.features = frozenset()

    layer = SemanticLayer()
    layer.name = "My Semantic Layer"
    layer.uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")
    layer.perm = "[My Semantic Layer](id:87654321432187654321876543218765)"

    view = SemanticView()
    view.name = "Orders View"
    view.description = "View of order data"
    view.id = 1
    view.uuid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    view.semantic_layer_uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")
    view.semantic_layer = layer
    view.cache_timeout = 3600

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: impl),
    ):
        data = view.data

    assert data["column_names"] == ["created_at", "category"]
    assert len(data["columns"]) == 2
    assert data["columns"][0]["is_dttm"] is True
    # ``time_grain_sqla`` in ExplorableData is ``(duration, name)`` tuples.
    grain_durations = sorted(entry[0] for entry in data["time_grain_sqla"])
    assert grain_durations == sorted(["PT1H", "P1D", "P1M"])
    # #41456 contract: temporal semantic dimensions keep ``expression=None``
    # so the explore UI preserves the time-grain affordance, and the feature
    # list serializes alongside without altering column metadata.
    assert all(column["expression"] is None for column in data["columns"])
    assert data["semantic_view_features"] == []


def test_semantic_view_supports_drill_to_detail_is_false() -> None:
    """The class-level flag opts SemanticView out of Drill to detail."""
    assert SemanticView.supports_drill_to_detail is False


def test_semantic_view_get_query_result(
    mock_implementation: MagicMock,
) -> None:
    """Test SemanticView get_query_result method."""
    view = SemanticView()

    mock_query_object = MagicMock()
    mock_query_object.post_processing = []
    mock_result = MagicMock()

    with patch(
        "superset.semantic_layers.models.get_results",
        return_value=mock_result,
    ) as mock_get_results:
        result = view.get_query_result(mock_query_object)

        mock_get_results.assert_called_once_with(mock_query_object)
        mock_query_object.exec_post_processing.assert_not_called()
        assert result == mock_result


def test_semantic_view_get_query_result_runs_post_processing(
    mock_implementation: MagicMock,
) -> None:
    """
    ``get_query_result`` must run ``query_object.exec_post_processing`` so that
    features like ``percent_metrics`` (contribution) are applied to the semantic
    layer's DataFrame — matching the dataset flow in
    ``superset/models/helpers.py``.
    """
    import pandas as pd

    view = SemanticView()

    input_df = pd.DataFrame({"Orders Count": [40000.0]})
    processed_df = pd.DataFrame({"Orders Count": [40000.0], "%Orders Count": [1.0]})

    mock_query_object = MagicMock()
    mock_query_object.post_processing = [
        {
            "operation": "contribution",
            "options": {
                "columns": ["Orders Count"],
                "rename_columns": ["%Orders Count"],
            },
        }
    ]
    mock_query_object.exec_post_processing.return_value = processed_df

    mock_result = MagicMock()
    mock_result.df = input_df

    with patch(
        "superset.semantic_layers.models.get_results",
        return_value=mock_result,
    ):
        result = view.get_query_result(mock_query_object)

    mock_query_object.exec_post_processing.assert_called_once_with(input_df)
    assert result is mock_result
    assert list(result.df.columns) == ["Orders Count", "%Orders Count"]


def test_semantic_view_get_query_result_wraps_post_processing_errors(
    mock_implementation: MagicMock,
) -> None:
    """
    ``InvalidPostProcessingError`` raised from post-processing must be re-raised
    as ``QueryObjectValidationError`` so the API surfaces a clean 400 rather
    than a 500.
    """
    import pandas as pd

    from superset.exceptions import (
        InvalidPostProcessingError,
        QueryObjectValidationError,
    )

    view = SemanticView()

    mock_query_object = MagicMock()
    mock_query_object.post_processing = [{"operation": "bogus"}]
    mock_query_object.exec_post_processing.side_effect = InvalidPostProcessingError(
        "boom"
    )

    mock_result = MagicMock()
    mock_result.df = pd.DataFrame({"count": [1]})

    with (
        patch(
            "superset.semantic_layers.models.get_results",
            return_value=mock_result,
        ),
        pytest.raises(QueryObjectValidationError, match="boom"),
    ):
        view.get_query_result(mock_query_object)


def test_semantic_view_get_query_result_wraps_post_processing_type_error(
    mock_implementation: MagicMock,
) -> None:
    """
    A raw ``TypeError`` from pandas inside ``exec_post_processing`` (e.g.
    ``resample.mean()`` on a DataFrame that carries an object-dtype column
    alongside numeric metrics — a normal real-world query result) must be
    surfaced as ``QueryObjectValidationError`` (400) rather than propagating
    as a system 500, matching the dataset flow in
    ``superset/models/helpers.py`` (apache/superset#44463).
    """
    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.exceptions import QueryObjectValidationError

    view = SemanticView()

    # DatetimeIndex + object-dtype "category" column makes
    # ``df.resample("1D").mean()`` raise a raw TypeError in pandas >= 2.x.
    df = pd.DataFrame(
        {"metric": [1.0, 2.0], "category": ["a", "b"]},
        index=pd.to_datetime(["2023-01-01", "2023-01-03"]),
    )

    query_object = QueryObject(
        row_limit=10,
        post_processing=[
            {"operation": "resample", "options": {"method": "mean", "rule": "1D"}}
        ],
    )

    mock_result = MagicMock()
    mock_result.df = df

    with (
        patch(
            "superset.semantic_layers.models.get_results",
            return_value=mock_result,
        ),
        pytest.raises(QueryObjectValidationError),
    ):
        view.get_query_result(query_object)


def test_semantic_view_get_query_result_leaves_a_custom_operation_fault_unwrapped(
    mock_implementation: MagicMock,
) -> None:
    """
    A fault inside a custom operation must not be reported as a bad request.

    An operation registered through ``EXTRA_PANDAS_POSTPROCESSING_OPS`` is the
    operator's own code. ``exec_post_processing`` leaves its exceptions alone,
    and this path must not convert them either, or a bug in that operation
    answers 400 and tells the caller their request was malformed.
    """
    import pandas as pd

    from superset.common.query_object import QueryObject
    from superset.exceptions import QueryObjectValidationError

    def _raise_type_error(df: pd.DataFrame, **options: Any) -> pd.DataFrame:
        raise TypeError("a fault inside the operator's own code")

    view = SemanticView()
    mock_result = MagicMock()
    mock_result.df = pd.DataFrame({"metric": [1.0, 2.0]})

    query_object = QueryObject(
        row_limit=10,
        post_processing=[{"operation": "_raise_type_error"}],
    )

    with (
        patch(
            "superset.semantic_layers.models.get_results",
            return_value=mock_result,
        ),
        patch.dict(
            "superset.common.query_object.current_app.config",
            {"EXTRA_PANDAS_POSTPROCESSING_OPS": [_raise_type_error]},
        ),
        pytest.raises(TypeError, match="operator's own code") as excinfo,
    ):
        view.get_query_result(query_object)

    assert not isinstance(excinfo.value, QueryObjectValidationError)


def test_semantic_view_get_query_result_skips_post_processing_on_empty_df(
    mock_implementation: MagicMock,
) -> None:
    """
    Match the dataset flow's guard: skip post-processing when the DataFrame is
    empty. Contribution and other ops assume at least one row.
    """
    import pandas as pd

    view = SemanticView()

    mock_query_object = MagicMock()
    mock_query_object.post_processing = [{"operation": "contribution"}]

    mock_result = MagicMock()
    mock_result.df = pd.DataFrame()

    with patch(
        "superset.semantic_layers.models.get_results",
        return_value=mock_result,
    ):
        result = view.get_query_result(mock_query_object)

    mock_query_object.exec_post_processing.assert_not_called()
    assert result is mock_result


def test_semantic_view_data_for_slices(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
    mock_metrics: list[Metric],
) -> None:
    """Test SemanticView data_for_slices returns same as data."""
    from superset.semantic_layers.models import SemanticLayer

    layer = SemanticLayer()
    layer.name = "My Semantic Layer"
    layer.uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")
    layer.perm = "[My Semantic Layer](id:87654321432187654321876543218765)"

    view = SemanticView()
    view.name = "Orders View"
    view.description = "View of order data"
    view.id = 1
    view.uuid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    view.semantic_layer_uuid = uuid.UUID("87654321-4321-8765-4321-876543218765")
    view.semantic_layer = layer
    view.cache_timeout = 3600

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.data_for_slices([]) == view.data


def test_semantic_view_catalog_perm() -> None:
    """Test SemanticView catalog_perm returns None."""
    view = SemanticView()
    assert view.catalog_perm is None


def test_semantic_view_schema_perm() -> None:
    """Test SemanticView schema_perm returns None."""
    view = SemanticView()
    assert view.schema_perm is None


def test_semantic_view_schema() -> None:
    """Test SemanticView schema returns None."""
    view = SemanticView()
    assert view.schema is None


def test_semantic_view_url() -> None:
    """Test SemanticView url property."""
    view = SemanticView()
    view.uuid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert view.url == "/semantic_view/12345678-1234-5678-1234-567812345678/"


def test_semantic_view_explore_url() -> None:
    """Test SemanticView explore_url property."""
    view = SemanticView()
    view.id = 42
    assert (
        view.explore_url == "/explore/?datasource_type=semantic_view&datasource_id=42"
    )


@pytest.mark.usefixtures("explicit_model_namespace")
def test_semantic_view_implementation(mocker: MockerFixture) -> None:
    """Views share the layer binding and canonicalize equivalent configuration."""
    from superset.semantic_layers.execution import SemanticBindingMemo

    view: SemanticView = SemanticView(
        name="Test View", configuration='{"tenant": "A", "key": "value"}'
    )
    view.semantic_layer = SemanticLayer()
    equivalent: SemanticView = SemanticView(
        name="Test View",
        configuration='{"key": "value", "tenant": "A"}',
        semantic_layer=view.semantic_layer,
    )
    different: SemanticView = SemanticView(
        name="Test View",
        configuration='{"tenant": "B", "key": "value"}',
        semantic_layer=view.semantic_layer,
    )
    provider: MagicMock = MagicMock()
    first: MagicMock = MagicMock()
    second: MagicMock = MagicMock()
    provider.get_semantic_view.side_effect = [first, second]
    memo: SemanticBindingMemo = SemanticBindingMemo()
    mocker.patch.object(SemanticBindingMemo, "for_layer", return_value=memo)
    mocker.patch.object(memo, "bind", return_value=(provider, {}))
    assert view.implementation is first
    assert view.implementation is first
    assert equivalent.implementation is first
    provider.get_semantic_view.assert_called_once_with(
        "Test View", {"tenant": "A", "key": "value"}
    )
    assert different.implementation is second
    assert different.implementation is not first
    assert provider.get_semantic_view.call_count == 2
    provider.get_semantic_view.assert_called_with(
        "Test View", {"tenant": "B", "key": "value"}
    )


def test_semantic_view_get_compatible_metrics(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
    mock_metrics: list[Metric],
) -> None:
    """Test SemanticView get_compatible_metrics maps names to objects and back."""
    view = SemanticView()

    mock_implementation.get_compatible_metrics.return_value = {mock_metrics[0]}

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        result: list[str] = view.get_compatible_metrics(
            selected_metrics=["revenue", "missing_metric"],
            selected_dimensions=["order_date"],
        )

    assert result == ["revenue"]
    args = mock_implementation.get_compatible_metrics.call_args.args
    assert args[0] == {mock_metrics[0]}
    assert args[1] == {DimensionSelection(mock_dimensions[0], Grains.DAY)}


def test_semantic_view_get_compatible_dimensions(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
    mock_metrics: list[Metric],
) -> None:
    """Test SemanticView get_compatible_dimensions maps names to objects and back."""
    view = SemanticView()

    mock_implementation.get_compatible_dimensions.side_effect = None
    mock_implementation.get_compatible_dimensions.return_value = {mock_dimensions[1]}

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        result: list[str] = view.get_compatible_dimensions(
            selected_metrics=["order_count", "missing_metric"],
            selected_dimensions=["category"],
        )

    assert result == ["category"]
    args = mock_implementation.get_compatible_dimensions.call_args.args
    assert args[0] == {mock_metrics[1]}
    assert args[1] == {DimensionSelection(mock_dimensions[1])}


# =============================================================================
# SemanticLayer.get_perm tests
# =============================================================================


def test_semantic_layer_loads_all_semantic_views(session: Session) -> None:
    """A reloaded layer exposes every stored view as a collection."""
    assert inspect(SemanticLayer).relationships.semantic_views.uselist is True
    SemanticView.metadata.create_all(session.get_bind())
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid.uuid4(), name="Orders", type="test", configuration="{}"
    )
    views: list[SemanticView] = [
        SemanticView(name=name, semantic_layer=layer, configuration="{}")
        for name in ("Daily", "Monthly")
    ]
    session.add_all([layer, *views])
    session.flush()
    session.expire(layer, ["semantic_views"])

    assert isinstance(layer.semantic_views, list)
    assert {view.name for view in layer.semantic_views} == {"Daily", "Monthly"}


@pytest.mark.parametrize("load_before_delete", [True, False])
def test_semantic_layer_delete_removes_multiple_views(
    session: Session, load_before_delete: bool
) -> None:
    """Loaded and unloaded relationships delete all persisted child rows."""
    engine: Engine = cast(Engine, session.get_bind())
    connection: Connection
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
    SemanticView.metadata.create_all(engine)
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid.uuid4(), name="Orders", type="test", configuration="{}"
    )
    views: list[SemanticView] = [
        SemanticView(name=name, semantic_layer=layer, configuration="{}")
        for name in ("Daily", "Monthly")
    ]
    session.add_all([layer, *views])
    session.flush()
    view_ids: set[int] = {view.id for view in views}
    session.expire(layer, ["semantic_views"])
    if load_before_delete:
        assert {view.id for view in layer.semantic_views} == view_ids

    session.delete(layer)
    session.flush()

    assert session.scalars(select(SemanticView.id)).all() == []


def test_semantic_view_compatible_dimensions_sort_names(
    mock_implementation: MagicMock,
) -> None:
    """Compatibility returns sorted names while catalogs carry grain capabilities."""
    variants: list[Dimension] = [
        Dimension(
            "orders.created_at",
            "created_at",
            pa.timestamp("us"),
            grains=frozenset({Grains.DAY, Grains.MONTH, Grains.YEAR}),
        )
    ]
    category: Dimension = Dimension(
        id="category", name="category", type=pa.utf8(), definition="category"
    )
    view: SemanticView = SemanticView()
    mock_implementation.get_dimensions.return_value = set(variants + [category])
    mock_implementation.get_compatible_dimensions.side_effect = (
        lambda selected_metrics,
        selected_dimensions: mock_implementation.get_dimensions()
    )
    mock_implementation.get_compatible_dimensions.side_effect = [
        set(variants + [category]),
        set([category] + list(reversed(variants))),
    ]
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.get_compatible_dimensions([], []) == ["category", "created_at"]
        assert view.get_compatible_dimensions([], []) == ["category", "created_at"]


def test_semantic_layer_get_perm() -> None:
    """Test SemanticLayer.get_perm() format."""
    layer = SemanticLayer()
    layer.name = "My Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    assert layer.get_perm() == "[My Layer](id:abcdef1234567890abcdef1234567890)"


def test_semantic_layer_get_perm_special_characters() -> None:
    """Test get_perm with special characters in the layer name."""
    layer = SemanticLayer()
    layer.name = "Layer [with] (parens)"
    layer.uuid = uuid.UUID("11111111-1111-1111-1111-111111111111")
    assert (
        layer.get_perm()
        == "[Layer [with] (parens)](id:11111111111111111111111111111111)"
    )


# =============================================================================
# SemanticLayer.raise_for_access tests
# =============================================================================


def test_semantic_layer_raise_for_access_all_datasources(app: Any) -> None:
    """Test raise_for_access passes when user has all_datasource_access."""
    from superset import security_manager

    layer = SemanticLayer()
    layer.name = "Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    layer.perm = layer.get_perm()

    with patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    ):
        layer.raise_for_access()


def test_semantic_layer_raise_for_access_perm(app: Any) -> None:
    """Test raise_for_access passes when user has datasource_access to the
    layer's perm."""
    from superset import security_manager

    layer = SemanticLayer()
    layer.name = "Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    layer.perm = layer.get_perm()

    with (
        patch.object(
            security_manager, "can_access_all_datasources", return_value=False
        ),
        patch.object(
            security_manager, "can_access", return_value=True
        ) as mock_can_access,
    ):
        layer.raise_for_access()
        mock_can_access.assert_called_once_with("datasource_access", layer.perm)


def test_semantic_layer_raise_for_access_denied(app: Any) -> None:
    """Test raise_for_access raises SupersetSecurityException when denied."""
    from superset import security_manager
    from superset.exceptions import SupersetSecurityException

    layer = SemanticLayer()
    layer.name = "Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    layer.perm = layer.get_perm()

    with (
        patch.object(
            security_manager, "can_access_all_datasources", return_value=False
        ),
        patch.object(security_manager, "can_access", return_value=False),
    ):
        with pytest.raises(SupersetSecurityException):
            layer.raise_for_access()


def test_semantic_layer_raise_for_access_no_perm_denied(app: Any) -> None:
    """Test raise_for_access raises SupersetSecurityException when the layer
    has no perm set, without even attempting a datasource_access check."""
    from superset import security_manager
    from superset.exceptions import SupersetSecurityException

    layer = SemanticLayer()
    layer.name = "Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    layer.perm = None

    with (
        patch.object(
            security_manager, "can_access_all_datasources", return_value=False
        ),
        patch.object(security_manager, "can_access") as mock_can_access,
    ):
        with pytest.raises(SupersetSecurityException):
            layer.raise_for_access()
        mock_can_access.assert_not_called()


# =============================================================================
# SemanticView.raise_for_access tests
# =============================================================================


def test_semantic_view_raise_for_access_all_datasources(app: Any) -> None:
    """Test raise_for_access passes when user has all_datasource_access."""
    from superset import security_manager

    layer = SemanticLayer()
    layer.name = "Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    layer.perm = layer.get_perm()

    view = SemanticView()
    view.semantic_layer = layer

    with patch.object(
        security_manager, "can_access_all_datasources", return_value=True
    ):
        view.raise_for_access()


def test_semantic_view_raise_for_access_view_perm(app: Any) -> None:
    """Test raise_for_access passes when user has view-level perm."""
    from superset import security_manager

    layer = SemanticLayer()
    layer.name = "Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    layer.perm = layer.get_perm()

    view = SemanticView()
    view.id = 1
    view.name = "My View"
    view.semantic_layer = layer
    view.perm = "[Layer].[My View](id:1)"

    with (
        patch.object(
            security_manager, "can_access_all_datasources", return_value=False
        ),
        patch.object(
            security_manager, "can_access", return_value=True
        ) as mock_can_access,
    ):
        view.raise_for_access()
        mock_can_access.assert_called_once_with(
            "datasource_access", "[Layer].[My View](id:1)"
        )


def test_semantic_view_raise_for_access_layer_perm(app: Any) -> None:
    """Test raise_for_access passes via layer perm when view perm is denied."""
    from superset import security_manager

    layer = SemanticLayer()
    layer.name = "Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    layer.perm = layer.get_perm()

    view = SemanticView()
    view.id = 1
    view.name = "My View"
    view.semantic_layer = layer
    view.perm = "[Layer].[My View](id:1)"

    def side_effect(permission: str, perm: str) -> bool:
        # Deny view perm, allow layer perm
        return perm == layer.perm

    with (
        patch.object(
            security_manager, "can_access_all_datasources", return_value=False
        ),
        patch.object(
            security_manager, "can_access", side_effect=side_effect
        ) as mock_can_access,
    ):
        view.raise_for_access()
        assert mock_can_access.call_count == 2


def test_semantic_view_raise_for_access_denied(app: Any) -> None:
    """Test raise_for_access raises SupersetSecurityException when denied."""
    from superset import security_manager
    from superset.exceptions import SupersetSecurityException

    layer = SemanticLayer()
    layer.name = "Layer"
    layer.uuid = uuid.UUID("abcdef12-3456-7890-abcd-ef1234567890")
    layer.perm = layer.get_perm()

    view = SemanticView()
    view.id = 1
    view.name = "My View"
    view.semantic_layer = layer
    view.perm = "[Layer].[My View](id:1)"

    with (
        patch.object(
            security_manager, "can_access_all_datasources", return_value=False
        ),
        patch.object(security_manager, "can_access", return_value=False),
    ):
        with pytest.raises(SupersetSecurityException):
            view.raise_for_access()


# =============================================================================
# create_missing_perms backfill tests
# =============================================================================


def test_create_missing_perms_backfills_semantic_layer_perm(app: Any) -> None:
    """Test that create_missing_perms sets perm on layers with perm=NULL."""
    from superset import security_manager
    from superset.extensions import db

    layer = SemanticLayer()
    layer.name = "Backfill Layer"
    layer.uuid = uuid.UUID("aaaa1111-2222-3333-4444-555566667777")
    layer.type = "test"
    layer.perm = None  # simulate pre-existing layer without perm

    db.session.add(layer)
    db.session.flush()

    try:
        with (
            patch.object(security_manager, "_get_all_pvms", return_value=[]),
            patch.object(security_manager, "add_permission_view_menu") as mock_add_pvm,
        ):
            security_manager.create_missing_perms()

        expected_perm = "[Backfill Layer](id:aaaa1111222233334444555566667777)"
        assert layer.perm == expected_perm
        mock_add_pvm.assert_any_call("datasource_access", expected_perm)
    finally:
        db.session.rollback()


def test_create_missing_perms_backfills_semantic_view_perm(app: Any) -> None:
    """Test that create_missing_perms sets perm on views with perm=NULL."""
    from superset import security_manager
    from superset.extensions import db

    layer = SemanticLayer()
    layer.name = "Backfill Layer"
    layer.uuid = uuid.UUID("aaaa1111-2222-3333-4444-555566667777")
    layer.type = "test"
    layer.perm = "[Backfill Layer](id:aaaa1111222233334444555566667777)"

    view = SemanticView()
    view.name = "Backfill View"
    view.semantic_layer_uuid = layer.uuid
    view.perm = None  # simulate pre-existing view without perm

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    try:
        with (
            patch.object(security_manager, "_get_all_pvms", return_value=[]),
            patch.object(security_manager, "add_permission_view_menu") as mock_add_pvm,
        ):
            security_manager.create_missing_perms()

        expected_perm = f"[Backfill Layer].[Backfill View](id:{view.id})"
        assert view.perm == expected_perm
        mock_add_pvm.assert_any_call("datasource_access", expected_perm)
    finally:
        db.session.rollback()


# =============================================================================
# SemanticView.get_perm with explicit layer_name
# =============================================================================


def test_semantic_view_get_perm_explicit_layer_name() -> None:
    """Test get_perm with explicit layer_name parameter."""
    view = SemanticView()
    view.id = 5
    view.name = "My View"
    view.semantic_layer = None  # type: ignore
    assert (
        view.get_perm(layer_name="Explicit Layer") == "[Explicit Layer].[My View](id:5)"
    )


# =============================================================================
# Event listener tests
# =============================================================================


def test_semantic_view_after_insert_sets_perm(app: Any) -> None:
    """Test that the after_insert event listener sets the perm column."""
    from superset.extensions import db

    layer = SemanticLayer()
    layer.name = "Event Layer"
    layer.uuid = uuid.UUID("eeee1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Event View"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    try:
        assert view.perm == f"[Event Layer].[Event View](id:{view.id})"
    finally:
        db.session.rollback()


def test_semantic_view_before_update_updates_perm(app: Any) -> None:
    """Test that renaming a view updates its perm via the before_update event."""
    from superset.extensions import db

    layer = SemanticLayer()
    layer.name = "Update Layer"
    layer.uuid = uuid.UUID("dddd1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Old Name"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    try:
        view.name = "New Name"
        db.session.flush()
        assert view.perm == f"[Update Layer].[New Name](id:{view.id})"
    finally:
        db.session.rollback()


def test_semantic_view_before_update_syncs_dependent_slice_perms(app: Any) -> None:
    """Renaming a view also updates dependent charts' denormalized perm.

    The chart-list access filter matches no-viewer semantic-view charts on
    ``Slice.perm``, so a rename must propagate the new perm to the chart or the
    chart loses visibility in lists even for entitled users.
    """
    from superset import security_manager
    from superset.charts.filters import ChartFilter
    from superset.extensions import db
    from superset.models.slice import Slice
    from superset.utils.core import DatasourceType

    layer = SemanticLayer()
    layer.name = "Sync Layer"
    layer.uuid = uuid.UUID("bbbb1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Old Sync View"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    chart = Slice(
        slice_name="On the view",
        datasource_type=DatasourceType.SEMANTIC_VIEW,
        datasource_id=view.id,
        datasource_name="Old Sync View",
        viz_type="table",
        params="{}",
    )
    db.session.add(chart)
    db.session.flush()

    try:
        assert chart.perm == view.perm

        view.name = "New Sync View"
        db.session.flush()
        db.session.expire(chart)
        db.session.expire(view)

        new_perm = view.perm
        assert chart.perm == new_perm

        # The chart stays discoverable through the chart-list access filter
        # (ChartFilter._apply_viewers) that matches by Slice.perm.
        with (
            patch("superset.charts.filters.get_user_id", return_value=None),
            patch.object(
                security_manager, "user_view_menu_names", return_value={new_perm}
            ),
            patch.object(security_manager, "get_accessible_databases", return_value=[]),
        ):
            filt: ChartFilter = ChartFilter.__new__(ChartFilter)
            filt.model = Slice
            visible = filt._apply_viewers(db.session.query(Slice)).all()
            assert chart.id in {slc.id for slc in visible}
    finally:
        db.session.rollback()


def test_chart_filter_no_viewer_semantic_view_layer_perm_grants_visibility(
    app: Any,
) -> None:
    """A datasource_access grant on the parent layer makes a no-viewer
    semantic-view chart discoverable through the chart-list access filter
    (mirrors SemanticView.raise_for_access)."""
    from superset import security_manager
    from superset.charts.filters import ChartFilter
    from superset.extensions import db
    from superset.models.slice import Slice
    from superset.utils.core import DatasourceType

    layer = SemanticLayer()
    layer.name = "Layer Grant Layer"
    layer.uuid = uuid.UUID("cccc1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Layer Grant View"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    chart = Slice(
        slice_name="On the layer-granted view",
        datasource_type=DatasourceType.SEMANTIC_VIEW,
        datasource_id=view.id,
        datasource_name="Layer Grant View",
        viz_type="table",
        params="{}",
    )
    db.session.add(chart)
    db.session.flush()

    try:
        # The insert listener stamps the computed perms on flush.
        layer_perm = layer.perm
        assert layer_perm
        assert chart.perm == view.perm

        with (
            patch("superset.charts.filters.get_user_id", return_value=None),
            patch.object(
                security_manager, "user_view_menu_names", return_value={layer_perm}
            ),
            patch.object(security_manager, "get_accessible_databases", return_value=[]),
        ):
            filt: ChartFilter = ChartFilter.__new__(ChartFilter)
            filt.model = Slice
            visible = filt._apply_viewers(db.session.query(Slice)).all()
            assert chart.id in {slc.id for slc in visible}
    finally:
        db.session.rollback()


def test_chart_filter_no_viewer_semantic_view_unrelated_perm_denies_visibility(
    app: Any,
) -> None:
    """An unrelated datasource_access grant does not expose a no-viewer
    semantic-view chart through the chart-list access filter."""
    from superset import security_manager
    from superset.charts.filters import ChartFilter
    from superset.extensions import db
    from superset.models.slice import Slice
    from superset.utils.core import DatasourceType

    layer = SemanticLayer()
    layer.name = "Unrelated Perm Layer"
    layer.uuid = uuid.UUID("dddd1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Unrelated Perm View"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    chart = Slice(
        slice_name="On the unrelated-perm view",
        datasource_type=DatasourceType.SEMANTIC_VIEW,
        datasource_id=view.id,
        datasource_name="Unrelated Perm View",
        viz_type="table",
        params="{}",
    )
    db.session.add(chart)
    db.session.flush()

    try:
        with (
            patch("superset.charts.filters.get_user_id", return_value=None),
            patch.object(
                security_manager,
                "user_view_menu_names",
                return_value={"[someone][else](id:98765)"},
            ),
            patch.object(security_manager, "get_accessible_databases", return_value=[]),
        ):
            filt: ChartFilter = ChartFilter.__new__(ChartFilter)
            filt.model = Slice
            visible = filt._apply_viewers(db.session.query(Slice)).all()
            assert chart.id not in {slc.id for slc in visible}
    finally:
        db.session.rollback()


def test_semantic_layer_after_delete_calls_security_manager() -> None:
    """Test SemanticLayer.after_delete delegates to security manager."""
    from superset import security_manager

    mapper = MagicMock()
    connection = MagicMock()
    target = MagicMock(spec=SemanticLayer)

    with patch.object(security_manager, "semantic_layer_after_delete") as mock_hook:
        SemanticLayer.after_delete(mapper, connection, target)

    mock_hook.assert_called_once_with(mapper, connection, target)


def test_semantic_layer_before_delete_calls_security_manager() -> None:
    """Test SemanticLayer.before_delete delegates to security manager."""
    from superset import security_manager

    mapper: MagicMock = MagicMock()
    connection: MagicMock = MagicMock()
    target: MagicMock = MagicMock(spec=SemanticLayer)

    mock_hook: MagicMock = MagicMock()
    with patch.object(security_manager, "semantic_layer_before_delete", mock_hook):
        SemanticLayer.before_delete(mapper, connection, target)

    mock_hook.assert_called_once_with(mapper, connection, target)


def test_semantic_view_after_delete_calls_security_manager() -> None:
    """Test SemanticView.after_delete delegates to security manager."""
    from superset import security_manager

    mapper = MagicMock()
    connection = MagicMock()
    target = MagicMock(spec=SemanticView)

    with patch.object(security_manager, "semantic_view_after_delete") as mock_hook:
        SemanticView.after_delete(mapper, connection, target)

    mock_hook.assert_called_once_with(mapper, connection, target)


def test_semantic_layer_rename_cascades_to_view_perms(app: Any) -> None:
    """Test that renaming a layer cascades the perm update to its views."""
    from superset.extensions import db

    layer = SemanticLayer()
    layer.name = "Old Layer"
    layer.uuid = uuid.UUID("cccc1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Cascade View"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    assert view.perm == f"[Old Layer].[Cascade View](id:{view.id})"

    try:
        layer.name = "New Layer"
        db.session.flush()

        # Cascade update is via raw SQL, so refresh the ORM object
        db.session.refresh(view)
        assert view.perm == f"[New Layer].[Cascade View](id:{view.id})"
    finally:
        db.session.rollback()


def test_semantic_layer_rename_cascades_to_slice_perms(app: Any) -> None:
    """Renaming a layer updates dependent charts' denormalized perm.

    The chart-list access filter matches no-viewer semantic-view charts on
    ``Slice.perm`` (mirroring ``set_related_perm``), so a layer rename that
    rewrites the view perms must also rewrite the perm of charts pinned to
    those views or the charts lose list visibility for entitled users.
    """
    from superset.extensions import db
    from superset.models.slice import Slice
    from superset.utils.core import DatasourceType

    layer = SemanticLayer()
    layer.name = "Old Slice Layer"
    layer.uuid = uuid.UUID("dddd1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Slice View"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    chart = Slice(
        slice_name="On cascade view",
        datasource_type=DatasourceType.SEMANTIC_VIEW,
        datasource_id=view.id,
        datasource_name="Slice View",
        viz_type="table",
        params="{}",
    )
    db.session.add(chart)
    db.session.flush()

    assert chart.perm == view.perm

    try:
        layer.name = "New Slice Layer"
        db.session.flush()

        # Cascade update is via raw SQL, so refresh the ORM objects
        db.session.refresh(view)
        db.session.refresh(chart)
        assert chart.perm == f"[New Slice Layer].[Slice View](id:{view.id})"
    finally:
        db.session.rollback()


def test_semantic_layer_rename_then_chart_write_keeps_slice_perm(app: Any) -> None:
    """A chart written after a layer rename gets the view's new perm.

    The rename rewrites the view and chart perms through the connection. The
    chart's update hook then copies the perm from the view instance loaded
    before the rename, so that instance must hold the new perm.
    """
    from superset.extensions import db
    from superset.models.slice import Slice
    from superset.utils.core import DatasourceType

    layer = SemanticLayer()
    layer.name = "Old Write Layer"
    layer.uuid = uuid.UUID("eeee1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Write View"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    chart = Slice(
        slice_name="On write view",
        datasource_type=DatasourceType.SEMANTIC_VIEW,
        datasource_id=view.id,
        datasource_name="Write View",
        viz_type="table",
        params="{}",
    )
    db.session.add(chart)
    db.session.flush()

    try:
        layer.name = "New Write Layer"
        db.session.flush()

        # The chart loads after the rename; the view stays loaded from before.
        db.session.expire(chart)
        chart.slice_name = "On write view (edited)"
        db.session.flush()

        db.session.refresh(chart)
        assert chart.perm == f"[New Write Layer].[Write View](id:{view.id})"
    finally:
        db.session.rollback()


# =============================================================================
# build_semantic_view_query dual perm tests
# =============================================================================


def test_build_semantic_view_query_view_perm_grants_access(app: Any) -> None:
    """Test that view-level perm grants access in build_semantic_view_query."""
    from superset import security_manager
    from superset.daos.datasource import DatasourceDAO
    from superset.extensions import db

    layer = SemanticLayer()
    layer.name = "Query Layer"
    layer.uuid = uuid.UUID("bbbb1111-2222-3333-4444-555566667777")
    layer.type = "test"

    view = SemanticView()
    view.name = "Query View"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    try:
        # Only grant the view-level perm (not the layer perm)
        with (
            patch.object(
                security_manager, "can_access_all_datasources", return_value=False
            ),
            patch.object(
                security_manager,
                "user_view_menu_names",
                return_value={view.perm},
            ),
        ):
            query = DatasourceDAO.build_semantic_view_query(name_filter=None)
            results = db.session.execute(query).fetchall()

        item_ids = [row.item_id for row in results]
        assert view.id in item_ids
    finally:
        db.session.rollback()


def test_build_semantic_view_query_layer_perm_grants_access(app: Any) -> None:
    """Test that layer-level perm grants access in build_semantic_view_query."""
    from superset import security_manager
    from superset.daos.datasource import DatasourceDAO
    from superset.extensions import db

    layer = SemanticLayer()
    layer.name = "Query Layer 2"
    layer.uuid = uuid.UUID("aaaa2222-3333-4444-5555-666677778888")
    layer.type = "test"

    view = SemanticView()
    view.name = "Query View 2"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    try:
        # Only grant the layer-level perm (not the view perm)
        with (
            patch.object(
                security_manager, "can_access_all_datasources", return_value=False
            ),
            patch.object(
                security_manager,
                "user_view_menu_names",
                return_value={layer.perm},
            ),
        ):
            query = DatasourceDAO.build_semantic_view_query(name_filter=None)
            results = db.session.execute(query).fetchall()

        item_ids = [row.item_id for row in results]
        assert view.id in item_ids
    finally:
        db.session.rollback()


def test_build_semantic_view_query_no_perm_excludes(app: Any) -> None:
    """Test that views are excluded when user has neither view nor layer perm."""
    from superset import security_manager
    from superset.daos.datasource import DatasourceDAO
    from superset.extensions import db

    layer = SemanticLayer()
    layer.name = "Query Layer 3"
    layer.uuid = uuid.UUID("aaaa3333-4444-5555-6666-777788889999")
    layer.type = "test"

    view = SemanticView()
    view.name = "Query View 3"
    view.semantic_layer_uuid = layer.uuid

    db.session.add(layer)
    db.session.add(view)
    db.session.flush()

    try:
        with (
            patch.object(
                security_manager, "can_access_all_datasources", return_value=False
            ),
            patch.object(
                security_manager,
                "user_view_menu_names",
                return_value={"[unrelated](id:xxx)"},
            ),
        ):
            query = DatasourceDAO.build_semantic_view_query(name_filter=None)
            results = db.session.execute(query).fetchall()

        item_ids = [row.item_id for row in results]
        assert view.id not in item_ids
    finally:
        db.session.rollback()


def _values_result(values: list[Any], name: str = "category") -> SemanticResult:
    return SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="values query")],
        results=pa.table({name: pa.array(values)}),
    )


def test_values_for_column_delegates_to_get_values_sorted_and_limited(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """The provider ABC's purpose-built get_values is the fetch; the host
    sorts ascending and truncates, so the page is deterministic rather than
    an arbitrary provider-order subset."""
    view = SemanticView()
    mock_implementation.get_values.return_value = _values_result(
        ["Electronics", "Books", "Clothing"]
    )

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.values_for_column("category", limit=2) == ["Books", "Clothing"]

    mock_implementation.get_values.assert_called_once_with(
        DimensionSelection(mock_dimensions[1]), None
    )
    mock_implementation.get_table.assert_not_called()


def test_values_for_column_dataset_endpoint_flags_are_ignored(
    mock_implementation: MagicMock,
) -> None:
    """denormalize_column/array_elements are accepted for endpoint signature
    compatibility and change nothing."""
    view = SemanticView()
    mock_implementation.get_values.return_value = _values_result(["x"])

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.values_for_column(
            "category", denormalize_column=True, array_elements=True
        ) == ["x"]


def test_values_for_column_unknown_column_and_metric_raise_key_error(
    mock_implementation: MagicMock,
) -> None:
    """Unknown names — metric names included — are the caller's error; the
    endpoint maps KeyError to a 400 naming the column."""
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        with pytest.raises(KeyError):
            view.values_for_column("no_such_column")
        with pytest.raises(KeyError):
            view.values_for_column("revenue")
    mock_implementation.get_values.assert_not_called()


def test_values_for_column_empty_and_none_results_return_empty_list(
    mock_implementation: MagicMock,
) -> None:
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        mock_implementation.get_values.return_value = _values_result([])
        assert view.values_for_column("category") == []

        mock_implementation.get_values.return_value = SemanticResult(
            requests=[SemanticRequest(type="SQL", definition="values query")],
            results=None,
        )
        assert view.values_for_column("category") == []


def test_values_for_column_nulls_sort_first_and_numbers_survive(
    mock_implementation: MagicMock,
) -> None:
    """Non-text values arrive JSON-safe and typed; arrow nulls become None
    and sort ahead of values."""
    view = SemanticView()
    mock_implementation.get_values.return_value = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="values query")],
        results=pa.table({"category": pa.array([3.0, None, 1.5])}),
    )

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.values_for_column("category") == [None, 1.5, 3.0]


def test_values_for_column_single_unnamed_column_is_accepted(
    mock_implementation: MagicMock,
) -> None:
    """get_values contracts a single-column table; a provider that names the
    column differently still works when there is exactly one column."""
    view = SemanticView()
    mock_implementation.get_values.return_value = _values_result(["x"], name="anything")

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.values_for_column("category") == ["x"]


def test_values_for_column_ambiguous_result_is_a_server_error(
    mock_implementation: MagicMock,
) -> None:
    """A multi-column result without the dimension is not the caller's 400."""
    view = SemanticView()
    mock_implementation.get_values.return_value = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="values query")],
        results=pa.table({"a": pa.array(["x"]), "b": pa.array(["y"])}),
    )

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        with pytest.raises(ValueError, match="category"):
            view.values_for_column("category")


@pytest.mark.parametrize("reverse", [False, True])
def test_values_for_column_uses_declared_omitted_grain(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
    reverse: bool,
) -> None:
    """Suggestions use the declared DAY fallback regardless of catalog order."""
    dimension: Dimension = replace(
        mock_dimensions[0], grains=frozenset({Grains.DAY, Grains.MONTH})
    )
    dims: list[Dimension] = [dimension, mock_dimensions[1]]
    if reverse:
        dims = list(reversed(dims))
    mock_implementation.get_dimensions.return_value = dims
    mock_implementation.get_compatible_dimensions.side_effect = (
        lambda selected_metrics,
        selected_dimensions: mock_implementation.get_dimensions()
    )
    mock_implementation.get_values.return_value = _values_result([], name="order_date")
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        view.values_for_column("order_date")

    assert mock_implementation.get_values.call_args.args[0] == DimensionSelection(
        dimension, Grains.DAY
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_values_for_column_uses_declared_native_default(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
    reverse: bool,
) -> None:
    """Suggestions honor an explicit native default regardless of supported buckets."""
    unaggregated: Dimension = replace(
        mock_dimensions[0],
        grains=frozenset({Grains.DAY, Grains.MONTH}),
        allows_default_grain=True,
        omitted_grain=GrainDefault.NATIVE,
        ungrained_filter=GrainDefault.NATIVE,
    )
    dims: list[Dimension] = [unaggregated, mock_dimensions[1]]
    if reverse:
        dims = list(reversed(dims))
    mock_implementation.get_dimensions.return_value = dims
    mock_implementation.get_compatible_dimensions.side_effect = (
        lambda selected_metrics,
        selected_dimensions: mock_implementation.get_dimensions()
    )
    mock_implementation.get_values.return_value = _values_result([], name="order_date")
    view = SemanticView()

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        view.values_for_column("order_date")

    assert mock_implementation.get_values.call_args.args[0] == DimensionSelection(
        unaggregated
    )


def test_values_for_column_sorts_struct_values_without_error(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """A STRUCT-typed dimension arrives as Python dicts, which have no natural
    order; the sort must fall back to a deterministic canonical order instead
    of raising TypeError, keeping nulls first."""
    view = SemanticView()
    mock_implementation.get_values.return_value = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="values query")],
        results=pa.table(
            {
                "category": pa.array(
                    [{"code": "b", "n": 2}, None, {"code": "a", "n": 1}],
                    type=pa.struct([("code", pa.string()), ("n", pa.int64())]),
                )
            }
        ),
    )

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        values = view.values_for_column("category")

    # Exact expected order: nulls first, then canonical-string order of
    # the dicts (json.dumps with sorted keys puts code "a" before "b").
    assert values == [None, {"code": "a", "n": 1}, {"code": "b", "n": 2}]


def test_values_for_column_sorts_list_values_with_null_elements(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """A LIST-typed dimension can hold null ELEMENTS inside the arrays;
    comparing [None, "a"] with ["a"] raises TypeError under natural ordering,
    so the fallback order must apply. Whole-null values still sort first."""
    view = SemanticView()
    mock_implementation.get_values.return_value = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="values query")],
        results=pa.table(
            {
                "category": pa.array(
                    [[None, "a"], None, ["a"], ["b", None]],
                    type=pa.list_(pa.string()),
                )
            }
        ),
    )

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        values = view.values_for_column("category")

    assert values[0] is None
    assert len(values) == 4
    assert [None, "a"] in values
    assert ["a"] in values
    assert ["b", None] in values


def test_values_for_column_normalizes_non_finite_floats(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """NaN and Infinity in a numeric dimension must become None before the
    result leaves the model: emitted raw they render the endpoint's body as
    invalid strict JSON (browsers' JSON.parse throws and the picker silently
    empties -- the exact failure class this feature exists to kill), and NaN
    defeats the ascending sort (every comparison is False). Datasets guard
    the same edge by replacing NaN with None after the query."""
    view = SemanticView()
    mock_implementation.get_values.return_value = SemanticResult(
        requests=[SemanticRequest(type="SQL", definition="values query")],
        results=pa.table(
            {
                "category": pa.array(
                    [1.5, float("nan"), 0.5, float("inf"), float("-inf"), None],
                    type=pa.float64(),
                )
            }
        ),
    )

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        values = view.values_for_column("category")

    # Non-finite floats collapse to None alongside the real null: nulls
    # first, finite values in ascending order, everything JSON-safe.
    assert values == [None, None, None, None, 0.5, 1.5]
    assert all(v is None or isinstance(v, float) for v in values)


def test_values_for_column_scalar_sort_unchanged(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """Scalar dimensions keep the natural ascending order, nulls first --
    the fallback must not engage for orderable values."""
    view = SemanticView()
    mock_implementation.get_values.return_value = _values_result(["10", "2", None, "1"])

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        # Natural string order: "1" < "10" < "2" (not the fallback's order
        # of the same strings, which would coincide here, but the nulls-first
        # natural contract is what the endpoint tests already pin).
        assert view.values_for_column("category") == [None, "1", "10", "2"]


def test_semantic_view_normalize_columns_is_false() -> None:
    assert SemanticView().normalize_columns is False


def test_values_for_column_search_narrows_at_the_provider(
    mock_implementation: MagicMock,
    mock_dimensions: list[Dimension],
) -> None:
    """Search text becomes a containment LIKE filter, so values beyond the
    bounded first page are findable. The filter model cannot declare an escape
    character, so wildcards pass through: over-matching is the safe failure
    for suggestions."""
    view = SemanticView()
    mock_implementation.get_values.return_value = _values_result(["Books"])

    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert view.values_for_column("category", search="oo%k_") == ["Books"]

    dimension, filters = mock_implementation.get_values.call_args.args
    assert dimension == DimensionSelection(mock_dimensions[1])
    (narrowing,) = filters
    assert narrowing.type is PredicateType.WHERE
    assert narrowing.column == DimensionSelection(mock_dimensions[1])
    assert narrowing.operator is Operator.LIKE
    assert narrowing.value == "%oo%k_%"


@pytest.mark.parametrize("rejected", [False, True])
def test_values_search_failure_never_retries_without_filter(
    mock_implementation: MagicMock,
    rejected: bool,
) -> None:
    """Both deliberate rejections and operational faults keep the search constraint."""
    from superset_core.semantic_layers.errors import SemanticQueryRejectedError

    from superset.semantic_layers.exceptions import (
        SemanticLayerExecutionError,
        SemanticLayerQueryRejectedError,
    )

    view: SemanticView = SemanticView()
    failure: Exception = (
        SemanticQueryRejectedError("INVALID_FILTER")
        if rejected
        else RuntimeError("private-provider-fault")
    )
    expected: type[Exception] = (
        SemanticLayerQueryRejectedError if rejected else SemanticLayerExecutionError
    )
    mock_implementation.get_values.side_effect = [failure, _values_result(["Books"])]
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        with pytest.raises(expected):
            view.values_for_column("category", search="oo")

    mock_implementation.get_values.assert_called_once()
    assert mock_implementation.get_values.call_args.args[1] is not None


@pytest.mark.parametrize(
    "method", ["get_compatible_metrics", "get_compatible_dimensions"]
)
@pytest.mark.parametrize("ambiguous", [False, True])
def test_compatibility_resolves_selections_and_rejects_duplicate_names(
    method: str, ambiguous: bool
) -> None:
    """Compatibility composes native selections and rejects name collisions."""
    raw: Dimension = Dimension(
        "event_time", "event_time", pa.timestamp("us"), grains=frozenset({Grains.MONTH})
    )
    duplicate: Dimension = replace(raw, id="duplicate")
    catalog: tuple[Dimension, ...] = (raw, duplicate) if ambiguous else (raw,)
    implementation: MagicMock = MagicMock()
    implementation.get_metrics.return_value = set()
    provider_method: MagicMock = getattr(implementation, method)
    provider_method.return_value = set()
    view: SemanticView = SemanticView()
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=PropertyMock,
        return_value=implementation,
    ):
        for ordering in permutations(catalog):
            implementation.get_dimensions.return_value = ordering
            if ambiguous:
                with pytest.raises(QueryObjectValidationError, match="ambiguous"):
                    getattr(view, method)([], ["event_time"])
                provider_method.assert_not_called()
            else:
                assert getattr(view, method)([], ["event_time"]) == []
                assert provider_method.call_args.args[1] == {DimensionSelection(raw)}


def test_semantic_view_data_row_offset_capability(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
) -> None:
    """Expose the optional bounded-offset contract through existing metadata."""
    declared: frozenset[SemanticViewFeature] = frozenset(
        {SemanticViewFeature.ROW_OFFSET, SemanticViewFeature.GROUP_LIMIT}
    )
    mock_implementation.features = declared

    data: ExplorableData = semantic_view.data

    assert data["semantic_view_features"] == ["GROUP_LIMIT", "ROW_OFFSET"]
    assert SemanticViewFeature.ROW_OFFSET.value == "ROW_OFFSET"


@pytest.mark.parametrize("reason", ["incomplete", "unverified"])
def test_values_search_translates_provider_completeness_error(
    mock_implementation: MagicMock,
    reason: SemanticResultCompletenessReason,
) -> None:
    """A search failure retains the provider's fail-closed completeness error."""
    from superset_core.semantic_layers import errors as core_errors

    from superset.exceptions import SemanticResultCompletenessError

    view: SemanticView = SemanticView()
    failure: core_errors.SemanticResultCompletenessError = (
        core_errors.SemanticResultCompletenessError(reason)
    )
    mock_implementation.get_values.side_effect = failure
    captured: pytest.ExceptionInfo[SemanticResultCompletenessError]
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        with pytest.raises(SemanticResultCompletenessError) as captured:
            view.values_for_column("category", search="oo")

    assert captured.value.reason == reason
    assert captured.value.__cause__ is failure
    mock_implementation.get_values.assert_called_once()
    assert mock_implementation.get_values.call_args.args[1] is not None


@pytest.mark.parametrize("version", [None, "metricflow-completeness-v1"])
@pytest.mark.usefixtures("explicit_model_namespace")
def test_result_generation_reads_class_without_provider_construction(
    version: str | None,
) -> None:
    provider: MagicMock = MagicMock()
    provider.result_cache_version = version
    view: SemanticView = SemanticView(semantic_layer=SemanticLayer(type="fixture"))
    with patch.dict("superset.semantic_layers.models.registry", {"fixture": provider}):
        assert view.result_cache_version == version
        expected: list[Hashable] = [
            view.metadata_generation,
            "semantic-null-filters-v2",
            "semantic-grain-selection-v2",
        ]
        if version is not None:
            expected.append(("semantic-result-version", "fixture", version))
        assert view.get_extra_cache_keys({}) == expected
    provider.assert_not_called()


@pytest.mark.parametrize("version", ["", " ", True, 1])
def test_invalid_result_generation_fails_configuration(version: Any) -> None:
    provider: MagicMock = MagicMock()
    provider.result_cache_version = version
    view: SemanticView = SemanticView(semantic_layer=SemanticLayer(type="fixture"))
    with patch.dict("superset.semantic_layers.models.registry", {"fixture": provider}):
        with pytest.raises(
            QueryObjectValidationError, match="Invalid semantic result cache version"
        ):
            assert view.result_cache_version is None


def test_completeness_failure_does_not_retry_unfiltered_values(
    mock_implementation: MagicMock,
) -> None:
    from superset.exceptions import SemanticResultCompletenessError

    view: SemanticView = SemanticView()
    error: SemanticResultCompletenessError = SemanticResultCompletenessError(
        "incomplete"
    )
    mock_implementation.get_values.side_effect = [error, _values_result(["Books"])]
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        with pytest.raises(SemanticResultCompletenessError):
            view.values_for_column("category", search="oo")
    assert mock_implementation.get_values.call_count == 1


def test_unregistered_provider_cannot_use_guarded_result_cache() -> None:
    """An absent provider declaration cannot downgrade to legacy cache identity."""
    view: SemanticView = SemanticView(semantic_layer=SemanticLayer(type="fixture"))
    with patch.dict("superset.semantic_layers.models.registry", {}, clear=True):
        with pytest.raises(QueryObjectValidationError, match="unavailable"):
            view.get_extra_cache_keys({})


@pytest.mark.parametrize("children_loaded", [False, True])
def test_layer_delete_removes_child_view_permissions(
    session: Any, children_loaded: bool
) -> None:
    """Deleting a layer removes each child view's access permission.

    The permission and its role grants are removed whether or not the views
    are loaded in the session.

    Unloaded views are removed by the database ``ON DELETE CASCADE``
    (``passive_deletes=True``), so their ORM ``after_delete`` hook never runs.
    Superset enables SQLite foreign keys on its metadata engines; enable them
    here so the cascade behaves as it does in production.
    """
    from flask_appbuilder.security.sqla.models import PermissionView, Role
    from sqlalchemy import text

    from superset import security_manager

    session.execute(text("PRAGMA foreign_keys=ON"))
    SemanticLayer.metadata.create_all(session.get_bind())
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid.uuid4(), name="Deleted Layer", type="test", configuration="{}"
    )
    session.add(layer)
    session.flush()
    # Two children exercise both loaded ORM deletion and unloaded DB cascade.
    views: list[SemanticView] = [
        SemanticView(name=name, semantic_layer_uuid=layer.uuid, configuration="{}")
        for name in ("Child View", "Second Child View")
    ]
    session.add_all(views)
    session.flush()
    view_perms: list[str] = [view.perm for view in views]
    pvms: list[PermissionView | None] = [
        security_manager.find_permission_view_menu("datasource_access", view_perm)
        for view_perm in view_perms
    ]
    assert all(pvms)
    role: Role = Role(name="child view reader", permissions=pvms)
    session.add(role)
    session.commit()
    role_id: int = role.id

    if children_loaded:
        assert layer.semantic_views
    else:
        session.expire(layer, ["semantic_views"])
    session.delete(layer)
    session.commit()
    session.expire_all()

    assert session.query(SemanticView).count() == 0
    assert all(
        security_manager.find_permission_view_menu("datasource_access", view_perm)
        is None
        for view_perm in view_perms
    )
    assert session.get(Role, role_id).permissions == []


def test_layer_delete_batches_permission_ownership_queries(session: Any) -> None:
    """The unloaded layer hook batches child permission ownership checks."""
    from sqlalchemy import event, inspect

    from superset import security_manager

    SemanticLayer.metadata.create_all(session.get_bind())
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid.uuid4(), name="Many Views", type="test", configuration="{}"
    )
    session.add(layer)
    session.flush()
    views: list[SemanticView] = [
        SemanticView(
            name=f"Child {number}", semantic_layer_uuid=layer.uuid, configuration="{}"
        )
        for number in range(30)
    ]
    session.add_all(views)
    session.flush()
    connection: Connection = session.connection()
    selects: list[str] = []

    def record_select(
        _connection: Connection,
        _cursor: Any,
        statement: str,
        _parameters: Any,
        _context: Any,
        _executemany: bool,
    ) -> None:
        """Record ownership reads during the deletion hook."""
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    delete_pvm: MagicMock = MagicMock()
    event.listen(connection, "before_cursor_execute", record_select)
    try:
        with patch.object(security_manager, "_delete_pvm_on_sqla_event", delete_pvm):
            security_manager.semantic_layer_before_delete(
                inspect(SemanticLayer), connection, layer
            )
    finally:
        event.remove(connection, "before_cursor_execute", record_select)

    assert delete_pvm.call_count == 30
    assert len(selects) <= 4
    assert sum("ab_view_menu" in statement for statement in selects) == 1
    assert all("configuration" not in statement.lower() for statement in selects)
    assert all(
        " IN (" not in statement.upper()
        for statement in selects
        if "ab_view_menu" not in statement
    )
    assert all("NOT IN" not in statement.upper() for statement in selects)


@pytest.mark.parametrize("deleted", ["layer", "view"])
def test_view_delete_keeps_permission_another_resource_owns(
    session: Any, deleted: str
) -> None:
    """Deleting a view preserves permissions owned by a live resource.

    This holds for both direct view deletion and layer deletion.
    """
    from flask_appbuilder.security.sqla.models import PermissionView, Role
    from sqlalchemy import text

    from superset import security_manager
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    session.execute(text("PRAGMA foreign_keys=ON"))
    SemanticLayer.metadata.create_all(session.get_bind())
    database: Database = Database(database_name="shared", sqlalchemy_uri="sqlite://")
    dataset: SqlaTable = SqlaTable(id=1, table_name="orders", database=database)
    session.add(dataset)
    session.flush()
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid.uuid4(), name="shared", type="test", configuration="{}"
    )
    session.add(layer)
    session.flush()
    view: SemanticView = SemanticView(
        id=1, name="orders", semantic_layer_uuid=layer.uuid, configuration="{}"
    )
    session.add(view)
    session.flush()
    assert view.perm == dataset.perm
    key: str = dataset.perm
    pvm: PermissionView | None = security_manager.find_permission_view_menu(
        "datasource_access", key
    )
    assert pvm is not None
    role: Role = Role(name="orders reader", permissions=[pvm])
    session.add(role)
    session.commit()
    role_id: int = role.id

    session.delete(layer if deleted == "layer" else view)
    session.commit()
    session.expire_all()

    assert session.query(SemanticView).count() == 0
    assert session.get(SqlaTable, 1) is not None
    assert security_manager.find_permission_view_menu("datasource_access", key)
    assert [p.view_menu.name for p in session.get(Role, role_id).permissions] == [key]


def test_layer_delete_keeps_permission_a_view_in_another_layer_owns(
    session: Session,
) -> None:
    """Deleting one layer retains a key used by a view in another layer."""
    from flask_appbuilder.security.sqla.models import PermissionView, Role
    from sqlalchemy import text, update

    from superset import security_manager

    session.execute(text("PRAGMA foreign_keys=ON"))
    SemanticLayer.metadata.create_all(session.get_bind())
    deleted_layer: SemanticLayer = SemanticLayer(
        uuid=uuid.uuid4(), name="Deleted Layer", type="test", configuration="{}"
    )
    retained_layer: SemanticLayer = SemanticLayer(
        uuid=uuid.uuid4(), name="Retained Layer", type="test", configuration="{}"
    )
    session.add_all([deleted_layer, retained_layer])
    session.flush()
    deleted_view: SemanticView = SemanticView(
        name="Deleted View",
        semantic_layer_uuid=deleted_layer.uuid,
        configuration="{}",
    )
    retained_view: SemanticView = SemanticView(
        name="Retained View",
        semantic_layer_uuid=retained_layer.uuid,
        configuration="{}",
    )
    session.add_all([deleted_view, retained_view])
    session.flush()
    key: str = deleted_view.perm
    pvm: PermissionView | None = security_manager.find_permission_view_menu(
        "datasource_access", key
    )
    assert pvm is not None
    role: Role = Role(name="shared view reader", permissions=[pvm])
    session.add(role)
    session.commit()
    role_id: int = role.id
    retained_view_id: int = retained_view.id

    # Model a legacy shared key without invoking the view update event.
    session.execute(
        update(SemanticView.__table__)
        .where(SemanticView.__table__.c.id == retained_view_id)
        .values(perm=key)
    )
    session.commit()
    session.expire(deleted_layer, ["semantic_views"])
    session.delete(deleted_layer)
    session.commit()
    session.expire_all()

    assert session.get(SemanticView, retained_view_id).perm == key
    assert security_manager.find_permission_view_menu("datasource_access", key)
    assert [p.view_menu.name for p in session.get(Role, role_id).permissions] == [key]


def test_dataset_delete_keeps_permission_a_semantic_view_owns(session: Any) -> None:
    """Deleting a dataset retains grants still used by a semantic view."""
    from flask_appbuilder.security.sqla.models import PermissionView, Role

    from superset import security_manager
    from superset.connectors.sqla.models import SqlaTable
    from superset.models.core import Database

    SemanticLayer.metadata.create_all(session.get_bind())
    database: Database = Database(database_name="shared", sqlalchemy_uri="sqlite://")
    dataset: SqlaTable = SqlaTable(id=1, table_name="orders", database=database)
    session.add(dataset)
    session.flush()
    layer: SemanticLayer = SemanticLayer(
        uuid=uuid.uuid4(), name="shared", type="test", configuration="{}"
    )
    session.add(layer)
    session.flush()
    view: SemanticView = SemanticView(
        id=1, name="orders", semantic_layer_uuid=layer.uuid, configuration="{}"
    )
    session.add(view)
    session.flush()
    assert view.perm == dataset.perm
    key: str = view.perm
    pvm: PermissionView | None = security_manager.find_permission_view_menu(
        "datasource_access", key
    )
    assert pvm is not None
    role: Role = Role(name="shared permission reader", permissions=[pvm])
    session.add(role)
    session.commit()
    role_id: int = role.id

    session.delete(dataset)
    session.commit()
    session.expire_all()

    assert session.get(SemanticView, view.id) is not None
    assert security_manager.find_permission_view_menu("datasource_access", key)
    assert [p.view_menu.name for p in session.get(Role, role_id).permissions] == [key]


@pytest.mark.parametrize("reason", ["incomplete", "unverified"])
@pytest.mark.parametrize("search", ["oo", None], ids=["search", "page"])
def test_public_completeness_error_in_values_is_host_error_without_retry(
    mock_implementation: MagicMock,
    search: str | None,
    reason: SemanticResultCompletenessReason,
) -> None:
    """A docs-following provider's error must not trigger the unfiltered retry."""
    from superset_core.semantic_layers import errors as core_errors

    from superset.exceptions import SemanticResultCompletenessError

    view: SemanticView = SemanticView()
    failure: core_errors.SemanticResultCompletenessError = (
        core_errors.SemanticResultCompletenessError(reason)
    )
    mock_implementation.get_values.side_effect = [failure, _values_result(["Books"])]
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        with pytest.raises(SemanticResultCompletenessError) as excinfo:
            view.values_for_column("category", search=search)
    assert excinfo.value.reason == reason
    assert excinfo.value.__cause__ is failure
    assert mock_implementation.get_values.call_count == 1


@pytest.mark.parametrize(
    "data_type",
    [
        pa.int64(),
        pa.date32(),
        pa.string(),
        pa.large_string(),
        pa.string_view(),
        pa.dictionary(pa.int32(), pa.string()),
        pa.dictionary(pa.int32(), pa.large_string()),
        pa.dictionary(pa.int32(), pa.string_view()),
        pa.dictionary(pa.int32(), pa.int64()),
    ],
)
def test_values_search_only_narrows_text_dimensions(
    mock_implementation: MagicMock,
    data_type: pa.DataType,
) -> None:
    """Non-text pickers receive a bounded page without an invalid LIKE request."""
    dimension: Dimension = Dimension("category", "category", data_type)
    view: SemanticView = SemanticView()
    mock_implementation.get_dimensions.return_value = {dimension}
    mock_implementation.get_compatible_dimensions.side_effect = (
        lambda selected_metrics,
        selected_dimensions: mock_implementation.get_dimensions()
    )
    value_type: pa.DataType = (
        data_type.value_type if pa.types.is_dictionary(data_type) else data_type
    )
    values: list[Any] = (
        [date(2026, 1, 12), date(2026, 1, 2), date(2026, 1, 1)]
        if pa.types.is_date(value_type)
        else [12, 2, 1]
        if pa.types.is_integer(value_type)
        else ["12", "212", "112"]
    )
    mock_implementation.get_values.return_value = SemanticResult(
        requests=[],
        results=pa.table(
            {
                "category": pa.array(values, type=value_type).dictionary_encode()
                if pa.types.is_dictionary(data_type)
                else pa.array(values, type=data_type)
            }
        ),
    )
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert (
            view.values_for_column("category", search="12", limit=2)
            == sorted(values)[:2]
        )
    mock_implementation.get_values.assert_called_once()
    filters: set[Filter] | None = mock_implementation.get_values.call_args.args[1]
    if (
        pa.types.is_string(value_type)
        or pa.types.is_large_string(value_type)
        or pa.types.is_string_view(value_type)
    ):
        assert filters is not None
        assert len(filters) == 1
        assert next(iter(filters)).value == "%12%"
    else:
        assert filters is None


def test_values_rejection_logs_view_and_dimension(
    mock_implementation: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log the host-selected search rejection without provider diagnostics."""
    from superset_core.semantic_layers.errors import SemanticQueryRejectedError

    from superset.semantic_layers.exceptions import SemanticLayerQueryRejectedError

    view: SemanticView = SemanticView(uuid=uuid.uuid4())
    mock_implementation.get_values.side_effect = SemanticQueryRejectedError(
        "INVALID_FILTER"
    )
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        with caplog.at_level("WARNING"), pytest.raises(SemanticLayerQueryRejectedError):
            view.values_for_column("category", search="private-search")
    assert str(view.uuid) in caplog.text
    assert "category" in caplog.text
    assert "INVALID_FILTER" in caplog.text
    assert "private-search" not in caplog.text
    mock_implementation.get_values.assert_called_once()


def test_time_grains_display_known_fineness_before_custom_durations(
    mock_implementation: MagicMock,
) -> None:
    view: SemanticView = SemanticView()
    mock_implementation.get_dimensions.return_value = [
        Dimension(
            "time",
            "time",
            pa.timestamp("us"),
            grains=frozenset(
                {
                    Grains.HOUR,
                    Grains.DAY,
                    Grains.WEEK,
                    Grains.MONTH,
                    Grains.QUARTER,
                    Grains.YEAR,
                    Grains.get("P2M"),
                }
            ),
        )
    ]
    with patch.object(
        SemanticView,
        "implementation",
        new_callable=lambda: property(lambda s: mock_implementation),
    ):
        assert [grain["duration"] for grain in view.get_time_grains()] == [
            "PT1H",
            "P1D",
            "P1W",
            "P1M",
            "P3M",
            "P1Y",
            "P2M",
        ]


@pytest.mark.parametrize(
    "declarations", [None, 7, "GROUP_LIMIT", {"GROUP_LIMIT": True}]
)
def test_semantic_view_data_ignores_malformed_features(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
    declarations: object,
) -> None:
    """Invalid feature containers grant nothing and cannot break metadata."""
    mock_implementation.features = declarations
    data: ExplorableData = semantic_view.data
    assert data["semantic_view_features"] == []


@pytest.mark.parametrize(
    "declarations",
    [
        None,
        [
            "GROUP_LIMIT",
            7,
            SemanticViewFeature.ADHOC_COLUMN_EXPRESSIONS,
            SemanticViewFeature.GROUP_LIMIT,
        ],
    ],
)
def test_semantic_view_api_and_model_feature_parity(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
    declarations: object,
) -> None:
    """Datasource info advertises exactly the model's supported grants."""
    from inspect import unwrap

    from superset.datasource.api import DatasourceRestApi

    mock_implementation.features = declarations
    api: DatasourceRestApi = DatasourceRestApi()
    resolved: MagicMock = MagicMock(explorable=semantic_view)
    with (
        patch.object(api, "_resolve_for_query", return_value=resolved),
        patch.object(api, "response") as response,
    ):
        unwrap(DatasourceRestApi.datasource_info)(api, "semantic_view", 1)
    assert response.call_args.args == (200,)
    payload: dict[str, Any] = response.call_args.kwargs["result"]
    assert payload["capabilities"]["features"] == payload["semantic_view_features"]
    assert payload["semantic_view_features"] == (
        [] if declarations is None else ["GROUP_LIMIT"]
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_temporal_preference_survives_catalog_order(
    mock_implementation: MagicMock,
    semantic_view: SemanticView,
    reverse: bool,
) -> None:
    """The exposed default and choices do not depend on catalog variant order."""
    dimensions: list[Dimension] = [
        Dimension(id="ship", name="ship_date", type=pa.date32()),
        Dimension(
            id="order",
            name="order_date",
            type=pa.date32(),
            grains=frozenset({Grains.WEEK}),
        ),
    ]
    mock_implementation.get_dimensions.return_value = (
        list(reversed(dimensions)) if reverse else dimensions
    )
    mock_implementation.preferred_temporal_dimension = "order_date"

    data: ExplorableData = semantic_view.data

    assert data["main_dttm_col"] == "order_date"
    assert sorted(data["granularity_sqla"]) == [
        ("order_date", "order_date"),
        ("ship_date", "ship_date"),
    ]
