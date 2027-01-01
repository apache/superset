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

from collections.abc import Iterator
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
    from superset.semantic_layers.registry import registry, unregister_semantic_layer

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
    unregister_semantic_layer("test_layer")


def test_inject_semantic_layer_extension_context() -> None:
    """The injected decorator prefixes ID in extension context."""
    from superset.core.api.core_api_injection import (
        inject_semantic_layer_implementations,
    )
    from superset.semantic_layers.registry import registry, unregister_semantic_layer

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
    unregister_semantic_layer(expected_id)


EXTENSION_ID = "extensions.acme.analytics.display"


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
    context.extension.version = "1.2.0"
    return context


@pytest.fixture
def isolated_registry() -> Iterator[dict[str, Any]]:
    from superset.semantic_layers.registry import _extension_manifests, registry

    saved = dict(registry)
    saved_manifests = dict(_extension_manifests)
    registry.clear()
    _extension_manifests.clear()
    yield registry
    registry.clear()
    registry.update(saved)
    _extension_manifests.clear()
    _extension_manifests.update(saved_manifests)


def test_display_metadata_defaults_to_none(
    isolated_registry: dict[str, Any],
) -> None:
    """A provider that declares neither field gets None for both."""
    layer: Any = _register(None)

    assert layer.short_name is None
    assert layer.logo_url is None


def test_extension_logo_resolves_to_versioned_bundle_url(
    isolated_registry: dict[str, Any],
) -> None:
    """An extension's logo resolves to its bundle file route, keyed by version.

    The route caches files for a year, so the version makes a new release
    fetch a changed image.
    """
    layer: Any = _register(
        _extension_context(), short_name="Acme", logo="images/acme-logo.svg"
    )

    assert layer.short_name == "Acme"
    assert (
        layer.logo_url
        == "/api/v1/extensions/acme/analytics/images/acme-logo.svg?v=1.2.0"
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
        "images/.../logo.svg",
        "a..b.svg",
        "./logo.svg",
        "images//logo.svg",
        "images\\logo.svg",
        "logo.svg?v=1",
        "logo.svg#frag",
        "%2e%2e/logo.svg",
        "images%2Flogo.svg",
        "my logo.svg",
        "\tlogo.svg",
        "logo\n.svg",
        "．．/logo.svg",
        "storage/ephemeral/logo.svg",
        "remoteEntry.js",
        "logo",
        "",
    ],
)
def test_extension_logo_refuses_urls_and_traversal(
    isolated_registry: dict[str, Any], logo: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A logo that is not an image inside the bundle is dropped with a warning."""
    layer: Any = _register(_extension_context(), short_name="Acme", logo=logo)

    assert layer.logo_url is None
    # The rest of the registration still succeeds.
    assert layer.short_name == "Acme"
    assert EXTENSION_ID in isolated_registry
    assert "Ignoring logo" in caplog.text
    assert EXTENSION_ID in caplog.text


def test_non_string_logo_is_ignored(
    isolated_registry: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """A logo of the wrong type is dropped rather than failing registration."""
    layer: Any = _register(_extension_context(), logo=["logo.svg"])

    assert layer.logo_url is None
    assert "Ignoring logo" in caplog.text


def test_host_logo_accepts_static_image(isolated_registry: dict[str, Any]) -> None:
    """A built-in provider's logo is an image under the host's /static/ path."""
    layer: Any = _register(None, logo="/static/assets/images/acme.svg")

    assert layer.logo_url == "/static/assets/images/acme.svg"


@pytest.mark.parametrize(
    "logo",
    [
        "https://example.com/logo.svg",
        "//example.com/logo.svg",
        "/\t/example.com/logo.svg",
        "javascript:alert(1)",
        "static/logo.svg",
        "/static/../logo.svg",
        "/static/%2e%2e/api/v1/me.svg",
        "/static\\logo.svg",
        "/static/app.js",
        "/logout",
        "/api/v1/me",
        "/api/v1/security/logo.svg",
    ],
)
def test_host_logo_refuses_anything_but_static_images(
    isolated_registry: dict[str, Any], logo: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A built-in provider's logo cannot point off the host or at an endpoint."""
    layer: Any = _register(None, logo=logo)

    assert layer.logo_url is None
    assert "Ignoring logo" in caplog.text


@pytest.mark.parametrize("short_name", ["", "   ", 42])
def test_unusable_short_name_is_ignored(
    isolated_registry: dict[str, Any],
    short_name: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A blank or non-text short name is dropped so the UI uses ``name``."""
    layer: Any = _register(_extension_context(), short_name=short_name)

    assert layer.short_name is None
    assert EXTENSION_ID in isolated_registry
    assert "Ignoring short_name" in caplog.text


def test_short_name_is_stripped(isolated_registry: dict[str, Any]) -> None:
    """Surrounding whitespace is removed from a declared short name."""
    layer: Any = _register(_extension_context(), short_name="  Acme ")

    assert layer.short_name == "Acme"


def test_unknown_arguments_are_ignored_with_warning(
    isolated_registry: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Arguments from a newer SDK do not break registration on this host."""
    layer: Any = _register(_extension_context(), short_name="Acme", future_option=True)

    assert EXTENSION_ID in isolated_registry
    assert layer.short_name == "Acme"
    assert "future_option" in caplog.text


def test_log_lines_cannot_be_forged_by_provider_text(
    isolated_registry: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Provider-supplied text is logged escaped, so it cannot start a new line."""
    _register(
        _extension_context(),
        logo="x\nCRITICAL:forged",
        **{"evil\nERROR:forged": True},
    )

    assert "\nCRITICAL:forged" not in caplog.text
    assert "\nERROR:forged" not in caplog.text
