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
"""
In-memory registry of Dashboard V2 widgets, keyed by widget type.

The public contract (``Widget`` base class + ``@widget`` decorator) lives in
``superset_core.widgets`` so extensions can register widgets the same way
built-ins do. This module holds only the host-side registry the concrete
decorator writes into (see
``superset.core.api.core_api_injection.inject_widget_implementations``),
mirroring ``superset.semantic_layers.registry``.
"""

from __future__ import annotations

import logging

from flask import g, has_app_context
from superset_core.widgets.base import Widget

logger = logging.getLogger(__name__)

registry: dict[str, type[Widget]] = {}


def is_available(widget: type[Widget]) -> bool:
    """
    ``widget.is_available()``, where a check that raises makes the type
    unavailable, so a failing lookup never offers a type its owner meant to
    hide. Mirrors how the MCP chart registry asks a chart type plugin.
    """
    try:
        return bool(widget.is_available())
    except Exception:  # pylint: disable=broad-except
        if _first_failure(widget.widget_type):
            logger.warning(
                "Availability check failed for widget_type=%r; treating it as "
                "unavailable",
                widget.widget_type,
                exc_info=True,
            )
        return False


def _first_failure(widget_type: str) -> bool:
    """
    Whether ``widget_type``'s check fails for the first time in this app
    context. The host asks it on every lookup, many times a request, so its
    failure is logged once a request.
    """
    if not has_app_context():
        return True
    failed: set[str] = getattr(g, "_failed_widget_checks", set())
    g._failed_widget_checks = failed | {widget_type}
    return widget_type not in failed


def available_widget(widget_type: str) -> type[Widget] | None:
    """The registered widget type ``widget_type``, if the request may use it."""
    widget = registry.get(widget_type)
    return widget if widget is not None and is_available(widget) else None


def available_widgets() -> dict[str, type[Widget]]:
    """The registered widget types the current request may use."""
    return {
        widget_type: widget
        for widget_type, widget in registry.items()
        if is_available(widget)
    }
