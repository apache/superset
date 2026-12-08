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

from typing import Any
from unittest.mock import MagicMock, patch

import pytest


def test_semantic_layer_stub_raises() -> None:
    """The stub decorator raises NotImplementedError before initialization."""
    import importlib

    import superset_core.semantic_layers.decorators as mod

    # Reload to get the original stub (injection may have replaced it)
    importlib.reload(mod)

    with pytest.raises(NotImplementedError):
        mod.semantic_layer(id="test", name="Test")


def test_inject_semantic_layer_host_context() -> None:
    """The injected decorator registers a class in host context."""
    from superset.core.api.core_api_injection import (
        inject_semantic_layer_implementations,
    )
    from superset.semantic_layers.registry import registry

    # Clear registry for test isolation
    registry.clear()

    inject_semantic_layer_implementations()

    import superset_core.semantic_layers.decorators as mod

    # Host context: no extension context active, so no prefix
    with patch(
        "superset.extensions.context.get_current_extension_context",
        return_value=None,
    ):

        @mod.semantic_layer(id="test_layer", name="Test Layer", description="A test")
        class FakeLayer:
            pass

    assert "test_layer" in registry
    assert registry["test_layer"] is FakeLayer
    assert FakeLayer.name == "Test Layer"  # type: ignore[attr-defined]
    assert FakeLayer.description == "A test"  # type: ignore[attr-defined]

    # Cleanup
    registry.pop("test_layer", None)


def test_inject_semantic_layer_extension_context() -> None:
    """The injected decorator prefixes ID in extension context."""
    from superset.core.api.core_api_injection import (
        inject_semantic_layer_implementations,
    )
    from superset.semantic_layers.registry import registry

    registry.clear()

    mock_context = MagicMock()
    mock_context.extension.publisher = "acme"
    mock_context.extension.name = "analytics"

    inject_semantic_layer_implementations()

    import superset_core.semantic_layers.decorators as mod

    # Extension context is checked at decorator call time via module lookup
    with patch(
        "superset.extensions.context.get_current_extension_context",
        return_value=mock_context,
    ):

        @mod.semantic_layer(id="ext_layer", name="Extension Layer")
        class ExtLayer:
            pass

    expected_id = "extensions.acme.analytics.ext_layer"
    assert expected_id in registry
    assert registry[expected_id] is ExtLayer

    # Cleanup
    registry.pop(expected_id, None)


def _register(context: MagicMock | None, **kwargs: Any) -> type:
    """Register a throwaway class through the injected host decorator."""
    from superset.core.api.core_api_injection import (
        inject_semantic_layer_implementations,
    )

    inject_semantic_layer_implementations()

    import superset_core.semantic_layers.decorators as mod

    with patch(
        "superset.extensions.context.get_current_extension_context",
        return_value=context,
    ):

        @mod.semantic_layer(id="display", name="Display", **kwargs)
        class Layer:
            pass

    return Layer


def _extension_context() -> MagicMock:
    context = MagicMock()
    context.extension.publisher = "acme"
    context.extension.name = "analytics"
    return context


@pytest.fixture
def isolated_registry() -> object:
    from superset.semantic_layers.registry import registry

    saved = dict(registry)
    registry.clear()
    yield registry
    registry.clear()
    registry.update(saved)


def test_display_metadata_defaults_to_none(isolated_registry: object) -> None:
    """A provider that declares neither field gets None for both."""
    layer = _register(None)

    assert layer.short_name is None  # type: ignore[attr-defined]
    assert layer.logo_url is None  # type: ignore[attr-defined]


def test_extension_logo_resolves_to_bundle_url(isolated_registry: object) -> None:
    """An extension's relative logo path resolves to its bundle file route."""
    layer = _register(
        _extension_context(), short_name="Acme", logo="images/acme-logo.svg"
    )

    assert layer.short_name == "Acme"  # type: ignore[attr-defined]
    assert (
        layer.logo_url  # type: ignore[attr-defined]
        == "/api/v1/extensions/acme/analytics/images/acme-logo.svg"
    )


def test_extension_logo_path_is_url_quoted(isolated_registry: object) -> None:
    """Characters that are not URL-safe are percent-encoded in the logo URL."""
    layer = _register(_extension_context(), logo="my logo.svg")

    assert (
        layer.logo_url  # type: ignore[attr-defined]
        == "/api/v1/extensions/acme/analytics/my%20logo.svg"
    )


@pytest.mark.parametrize(
    "logo",
    [
        "https://example.com/logo.svg",
        "//example.com/logo.svg",
        "/static/logo.svg",
        "data:image/svg+xml;base64,PHN2Zz4=",
        "javascript:alert(1)",
        "../other-extension/logo.svg",
        "images/../../logo.svg",
        "images/..",
        "./logo.svg",
        "images//logo.svg",
        "images\\logo.svg",
        "logo.svg?v=1",
        "logo.svg#frag",
        "remoteEntry.js",
        "logo",
        "",
    ],
)
def test_extension_logo_refuses_urls_and_traversal(
    isolated_registry: object, logo: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A logo outside the extension's own bundle is dropped with a warning."""
    layer = _register(_extension_context(), short_name="Acme", logo=logo)

    assert layer.logo_url is None  # type: ignore[attr-defined]
    # The rest of the registration still succeeds.
    assert layer.short_name == "Acme"  # type: ignore[attr-defined]
    assert "extensions.acme.analytics.display" in isolated_registry  # type: ignore[operator]
    assert "logo" in caplog.text


def test_host_logo_accepts_same_origin_static_path(isolated_registry: object) -> None:
    """A built-in provider's logo is a static URL path on the host itself."""
    layer = _register(None, logo="/static/assets/images/acme.svg")

    assert layer.logo_url == "/static/assets/images/acme.svg"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "logo",
    [
        "https://example.com/logo.svg",
        "//example.com/logo.svg",
        "javascript:alert(1)",
        "static/logo.svg",
        "/static/../logo.svg",
        "/static\\logo.svg",
    ],
)
def test_host_logo_refuses_remote_urls(
    isolated_registry: object, logo: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A built-in provider's logo cannot point off the host."""
    layer = _register(None, logo=logo)

    assert layer.logo_url is None  # type: ignore[attr-defined]
    assert "logo" in caplog.text


def test_unknown_arguments_are_ignored_with_warning(
    isolated_registry: object, caplog: pytest.LogCaptureFixture
) -> None:
    """Arguments from a newer SDK do not break registration on this host."""
    layer = _register(_extension_context(), short_name="Acme", future_option=True)

    assert "extensions.acme.analytics.display" in isolated_registry  # type: ignore[operator]
    assert layer.short_name == "Acme"  # type: ignore[attr-defined]
    assert "future_option" in caplog.text
