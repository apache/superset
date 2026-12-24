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

from typing import get_type_hints
from unittest.mock import Mock

import pyarrow as pa
import pytest
from superset_core.semantic_layers.config import SemanticCredentialReadiness
from superset_core.semantic_layers.context import (
    ExecutionOrigin,
    SemanticExecutionContext,
)
from superset_core.semantic_layers.errors import (
    SemanticQueryErrorCode,
    SemanticQueryRejectedError,
)
from superset_core.semantic_layers.layer import ConfigT, SemanticLayer
from superset_core.semantic_layers.transport import ProviderTransport
from superset_core.semantic_layers.types import (
    Dimension,
    DimensionSelection,
    Filter,
    Operator,
    PredicateType,
)

pytest_plugins: list[str] = ["pytester", "superset_core.semantic_layers.testing"]


def test_configuration_is_part_of_the_typed_contract() -> None:
    """Providers expose their parsed settings under the host's public accessor."""
    assert get_type_hints(SemanticLayer)["configuration"] is ConfigT


def test_sdk_only_provider(semantic_layer_registration: None) -> None:
    """Import the decorated provider only after the registration fixture starts."""
    from example_provider import ExampleLayer, ExampleView

    context: SemanticExecutionContext = SemanticExecutionContext(
        principal_id="example-user",
        role_ids=(),
        origin=ExecutionOrigin.REQUEST,
        is_guest=False,
        namespace="example-workspace",
        identity_digest="example-identity",
    )
    transport: Mock = Mock(spec=ProviderTransport)
    transport.request.side_effect = AssertionError(
        "Static provider must not use transport"
    )
    generation: str = "example-generation"
    layer: ExampleLayer = ExampleLayer.from_configuration(
        {"label": "Example"},
        cache_token=generation,
        context=context,
        transport=transport,
    )
    assert layer.context is context
    assert layer.cache_token == generation
    assert layer.configuration.label == "Example"
    assert (
        layer.get_configuration_schema(
            transport=transport, readiness=SemanticCredentialReadiness.UNRESOLVED
        )["properties"]["label"]["type"]
        == "string"
    )
    assert layer.get_runtime_schema(
        layer.configuration,
        transport=transport,
        readiness=SemanticCredentialReadiness.UNRESOLVED,
    ) == {
        "type": "object",
        "properties": {},
    }
    view: ExampleView = layer.get_semantic_view("example", {})
    assert view.uid() == "example"
    assert view.get_values(
        DimensionSelection(next(iter(view.get_dimensions())))
    ).results.to_pydict() == {"category": ["A", "B"]}
    assert view.metadata_cache_token == generation
    transport.request.assert_not_called()


def test_registration_restores_original_decorator(pytester: pytest.Pytester) -> None:
    """Exercise fixture activation and restoration in one isolated lifecycle."""
    pytester.makepyfile(
        """
        from collections.abc import Iterator

        import pytest
        from superset_core.semantic_layers import decorators

        pytest_plugins: list[str] = ["superset_core.semantic_layers.testing"]

        @pytest.fixture(autouse=True)
        def verify_restore() -> Iterator[None]:
            original: object = decorators.semantic_layer
            yield
            assert decorators.semantic_layer is original

        def test_activation(semantic_layer_registration: None) -> None:
            class Provider:
                "A test provider with no host registration."

            assert decorators.semantic_layer("example", "Example")(Provider) is Provider
        """
    )
    result: pytest.RunResult = pytester.runpytest_subprocess("-q", "-o", "addopts=")
    result.assert_outcomes(passed=1)


def test_example_rejects_unknown_dimension(semantic_layer_registration: None) -> None:
    """Unknown members are invalid queries rather than invalid filters."""
    from example_provider import ExampleView

    dimension: Dimension = Dimension(id="unknown", name="unknown", type=pa.string())
    error: pytest.ExceptionInfo[SemanticQueryRejectedError]
    with pytest.raises(SemanticQueryRejectedError) as error:
        ExampleView().get_values(DimensionSelection(dimension))
    assert error.value.code == SemanticQueryErrorCode.INVALID_QUERY


def test_example_refuses_unsupported_search(semantic_layer_registration: None) -> None:
    """A valid host LIKE search is unsupported, not an invalid user filter."""
    from example_provider import ExampleView

    view: ExampleView = ExampleView()
    dimension: Dimension = next(iter(view.get_dimensions()))
    narrowing: Filter = Filter(
        type=PredicateType.WHERE,
        column=DimensionSelection(dimension),
        operator=Operator.LIKE,
        value="%A%",
    )
    error: pytest.ExceptionInfo[SemanticQueryRejectedError]
    with pytest.raises(SemanticQueryRejectedError) as error:
        view.get_values(DimensionSelection(dimension), {narrowing})
    assert error.value.code == SemanticQueryErrorCode.UNSUPPORTED_QUERY


@pytest.mark.parametrize("description", [None, "Provider description"])
def test_registration_sets_display_metadata(
    semantic_layer_registration: None, description: str | None
) -> None:
    """The stub assigns host display metadata while leaving registration isolated."""
    from superset_core.semantic_layers.decorators import semantic_layer

    class Provider:
        """A decorated provider with inherited/default display values."""

        name: str = "Old name"
        description: str | None = "Old description"

    decorated: type[Provider] = semantic_layer(
        id="example", name="Example", description=description
    )(Provider)
    assert decorated is Provider
    assert Provider.name == "Example"
    assert Provider.description == description


def test_registration_accepts_display_name_and_logo(
    semantic_layer_registration: None,
) -> None:
    """Providers declaring a short name and logo import under the test kit."""
    from superset_core.semantic_layers.decorators import semantic_layer

    class Provider:
        """A provider declaring optional display metadata."""

    semantic_layer(
        id="example", name="Example", short_name=" Ex ", logo="images/logo.svg"
    )(Provider)
    # Normalized as the host does; the logo is resolved only by a host.
    assert Provider.short_name == "Ex"  # type: ignore[attr-defined]
    assert Provider.logo_url is None  # type: ignore[attr-defined]


@pytest.mark.parametrize("short_name", ["", "   "])
def test_registration_drops_blank_short_name(
    semantic_layer_registration: None, short_name: str
) -> None:
    """A blank short name is dropped, matching the host."""
    from superset_core.semantic_layers.decorators import semantic_layer

    class Provider:
        """A provider declaring a blank short name."""

    semantic_layer(id="example", name="Example", short_name=short_name)(Provider)
    assert Provider.short_name is None  # type: ignore[attr-defined]


@pytest.mark.parametrize("method", ["get_configuration_schema", "get_runtime_schema"])
def test_example_schema_requires_readiness(
    semantic_layer_registration: None, method: str
) -> None:
    """The example must not weaken the SDK's mandatory readiness contract."""
    from example_provider import ExampleLayer

    transport: Mock = Mock(spec=ProviderTransport)
    with pytest.raises(TypeError, match="readiness"):
        getattr(ExampleLayer, method)(None, transport=transport)
    transport.request.assert_not_called()
