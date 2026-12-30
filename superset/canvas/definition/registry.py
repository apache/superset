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
Where the canvas looks up widget types and persisted widgets.

Widget types come from the registry, which built-ins and extensions register
into with ``@widget``; widget entities through a ``WidgetResolver``. A canvas
sees only the types the request may use (``Widget.is_available``): one that
isn't available reads as one that isn't registered, so its placements are
unresolved placeholders, kept exactly as stored.
"""

from __future__ import annotations

from collections.abc import Mapping

from superset_core.canvas import WidgetResolver
from superset_core.widgets import Widget

WidgetTypes = Mapping[str, type[Widget]]

UNAVAILABLE_TYPE = "this widget's type is unavailable here"


def get_widget_types() -> WidgetTypes:
    """The registered widget types the current request may use."""
    from superset.widgets.registry import available_widgets

    return available_widgets()


def widget_type_availability(widget_type: str) -> bool | None:
    """
    Whether ``widget_type`` is available to this request, or ``None`` when
    this host doesn't have it registered at all.
    """
    from superset.widgets.registry import is_available, registry

    widget = registry.get(widget_type)
    return None if widget is None else is_available(widget)


def widget_type_available(widget_type: str) -> bool:
    """Whether ``widget_type`` is registered here and available to this request."""
    return widget_type_availability(widget_type) is True


def widget_type_unavailable(widget_type: str) -> bool:
    """
    Whether ``widget_type`` is registered here but not available to this
    request, as opposed to one this host doesn't know at all.
    """
    return widget_type_availability(widget_type) is False


def unavailable_widgets(resolver: WidgetResolver, widget_ids: set[str]) -> set[str]:
    """
    The saved widgets among ``widget_ids`` whose type is registered here but
    not available to the request.
    """
    from superset.widgets.registry import is_available, registry

    if not widget_ids:
        return set()
    unavailable = {
        widget_type
        for widget_type, widget in registry.items()
        if not is_available(widget)
    }
    # The types first: while every one is available, no widget is looked up.
    if not unavailable:
        return set()
    return {
        widget_id
        for widget_id, widget_type in resolver.widget_types(widget_ids).items()
        if widget_type in unavailable
    }


_resolver: WidgetResolver | None = None


def set_widget_resolver(resolver: WidgetResolver | None) -> None:
    global _resolver
    _resolver = resolver


def get_widget_resolver() -> WidgetResolver:
    """The configured resolver, by default the ``widgets`` table."""
    if _resolver is not None:
        return _resolver
    from superset.canvas.widgets import DatabaseWidgetResolver

    return DatabaseWidgetResolver()
