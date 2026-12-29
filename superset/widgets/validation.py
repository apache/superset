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
"""Shared validation for saved widgets and widgets edited on a canvas."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from superset_core.widgets import PropsVersionError, Widget

from superset.widgets.data import SEMANTIC_VIEW, Source, SOURCE_KEYS, TABLE
from superset.widgets.format_validation import control_value_errors
from superset.widgets.registry import get_widget_types, WidgetTypes

logger = logging.getLogger(__name__)


def pointer(*parts: object) -> str:
    """Return a JSON pointer with each path component escaped."""
    return "/" + "/".join(
        str(part).replace("~", "~0").replace("/", "~1") for part in parts
    )


def current_props(
    widget: type[Widget],
    props: dict[str, Any],
    version: int | None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Upgrade props, preserving opt-in compatibility fields omitted by a writer."""
    try:
        upgraded = widget.upgrade_props(props, version or widget.schema_version)
    except PropsVersionError as ex:
        raise ValueError(str(ex)) from ex
    if previous is not None:
        upgraded = dict(upgraded)
        for name, model_field in widget.controls_class.model_fields.items():
            extra = model_field.json_schema_extra
            key = model_field.alias or name
            if (
                isinstance(extra, dict)
                and extra.get("x-preserve-on-omit")
                and key not in upgraded
                and name not in upgraded
                and key in previous
            ):
                upgraded[key] = previous[key]
    return widget.normalize_control_values(upgraded)


def saved_props(
    widget: type[Widget], props: dict[str, Any], version: int | None
) -> dict[str, Any]:
    """
    Stored props to compare a write against, at ``widget``'s current version.

    Props that can't be upgraded (a newer version, or a failing migrator) are
    kept as stored, as ``upgrade_props`` asks of callers, so a full
    replacement can still repair them.
    """
    try:
        return current_props(widget, props, version)
    except ValueError:
        return props


def bound_sources(props: dict[str, Any]) -> dict[Source, tuple[str, ...]]:
    """
    The datasets and semantic views ``props`` query, with where each is named.

    Raises ``ValueError`` for an id that isn't a plain integer: the data path
    would still run ``17.0`` or ``"17"`` as source 17, so letting one through
    here would skip the access check for it.
    """
    bound: dict[Source, tuple[str, ...]] = {}
    for path, source in (((), props), (("dataBinding",), props.get("dataBinding"))):
        if not isinstance(source, dict):
            continue
        for key, source_type in SOURCE_KEYS.items():
            value = source.get(key)
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"{key} must be an integer, not {value!r}")
            bound.setdefault(Source(source_type, value), (*path, key))
    return bound


def unreadable_datasets(dataset_ids: Iterable[int]) -> set[int]:
    """Those of ``dataset_ids`` that don't exist or the current user can't read."""
    # pylint: disable=import-outside-toplevel
    from superset import db, security_manager
    from superset.connectors.sqla.models import SqlaTable

    wanted = set(dataset_ids)
    if not wanted:
        return set()
    found = {
        dataset.id: dataset
        for dataset in db.session.query(SqlaTable).filter(SqlaTable.id.in_(wanted))  # type: ignore[attr-defined,unused-ignore]
    }
    return {
        dataset_id
        for dataset_id in wanted
        if dataset_id not in found
        or not security_manager.can_access_datasource(found[dataset_id])
    }


def unreadable_semantic_views(view_ids: Iterable[int]) -> set[int]:
    """Those of ``view_ids`` that don't exist or the current user can't read.

    All of them while semantic layers are disabled: the data path refuses a
    semantic view then too.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.exceptions import SupersetSecurityException
    from superset.semantic_layers.access import is_semantic_layers_enabled
    from superset.semantic_layers.models import SemanticView

    wanted = set(view_ids)
    if not wanted or not is_semantic_layers_enabled():
        return wanted
    readable: set[int] = set()
    for view in db.session.query(SemanticView).filter(SemanticView.id.in_(wanted)):
        try:
            view.raise_for_access()
        except SupersetSecurityException:
            continue
        readable.add(view.id)
    return wanted - readable


def unsupported_semantic_views(view_ids: Iterable[int]) -> dict[int, str]:
    """
    Those of ``view_ids`` whose semantic layer provider is not installed
    here, with the provider's type. Such a view is listed and bound like any
    other, then every query on it fails, so binding one is refused up front.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.semantic_layers.models import SemanticView
    from superset.semantic_layers.registry import registry

    wanted = set(view_ids)
    if not wanted:
        return {}
    return {
        view.id: view.semantic_layer.type
        for view in db.session.query(SemanticView).filter(SemanticView.id.in_(wanted))
        if view.semantic_layer.type not in registry
    }


def installed_semantic_providers() -> list[str]:
    """The semantic layer provider types installed here, by name."""
    # pylint: disable=import-outside-toplevel
    from superset.semantic_layers.registry import registry

    return sorted(registry)


def unsupported_bindings(props: dict[str, Any]) -> dict[tuple[str, ...], str]:
    """
    For each semantic view ``props`` binds whose provider is not installed,
    the path that names it and a message saying which providers are.
    """
    bound = bound_sources(props)
    view_ids = {source.id for source in bound if source.type == SEMANTIC_VIEW}
    unsupported = unsupported_semantic_views(view_ids)
    if not unsupported:
        return {}
    installed = ", ".join(installed_semantic_providers()) or "none"
    return {
        bound[Source(SEMANTIC_VIEW, view_id)]: (
            f"semantic view {view_id} uses the {provider!r} provider, which is "
            f"not installed here; installed providers: {installed}"
        )
        for view_id, provider in unsupported.items()
    }


def current_selection_version(view_id: int) -> str | None:
    """
    The selection version a versioned semantic view takes now, when the
    current user can read it; ``None`` for an unversioned, unreadable or
    missing view, and for every view while semantic layers are disabled.
    """
    # pylint: disable=import-outside-toplevel
    from superset import db
    from superset.semantic_layers.access import is_semantic_layers_enabled
    from superset.semantic_layers.models import SemanticView

    if not is_semantic_layers_enabled():
        return None
    view = db.session.get(SemanticView, view_id)
    if view is None:
        return None
    try:
        view.raise_for_access()
        version = view.implementation.selection_identity_version
    except Exception:  # pylint: disable=broad-except
        # Unreadable, or its provider is gone or failing: the query will say.
        logger.info("Not reading the selection version of semantic view %s", view_id)
        return None
    return version if isinstance(version, str) else None


def _selected_members(source: dict[str, Any]) -> dict[str, Any]:
    """What a binding or a filter picks from its view, which its selection
    version vouches for: a binding's metrics, dimensions, filters and sorting,
    or a filter's column."""
    return {
        key: source.get(key)
        for key in ("metrics", "dimensions", "filters", "orderBy", "column")
    }


def with_selection_versions(
    props: dict[str, Any], previous: dict[str, Any] | None = None
) -> dict[str, Any]:
    """
    ``props`` with each versioned semantic view it binds without a selection
    version stamped with a version. A versioned view refuses a query without
    the version its members were selected under, so a new binding written
    without one, by hand or by an agent, runs as one written with the version
    ``list_metrics`` returned. A version that is set is kept: it says which
    members the binding meant, which the host can't know better. So is the one
    ``previous`` held for the same view: a write that omits it must not mark
    a binding made under an older version as current. For the same reason a
    binding ``previous`` held for the same view without a version takes the
    current one only when the write picks its members again, never on a
    retitle.
    """
    stamped = dict(props)
    for key in (None, "dataBinding"):
        source = stamped if key is None else stamped.get(key)
        if not isinstance(source, dict):
            continue
        view_id = source.get("semanticViewId")
        if not isinstance(view_id, int) or isinstance(view_id, bool):
            continue
        if source.get("semanticSelectionVersion") is not None:
            continue
        before = previous if key is None else (previous or {}).get(key)
        if isinstance(before, dict) and before.get("semanticViewId") == view_id:
            version = before.get("semanticSelectionVersion")
            picked = _selected_members(source) != _selected_members(before)
        else:
            version, picked = None, True
        if version is None and picked:
            version = current_selection_version(view_id)
        if version is None:
            continue
        if key is None:
            stamped["semanticSelectionVersion"] = version
        else:
            stamped[key] = {**source, "semanticSelectionVersion": version}
    return stamped


def _without_title(props: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in props.items() if key != "title"}


def retitled_only(props: dict[str, Any], previous: dict[str, Any] | None) -> bool:
    """Whether ``props`` differs from ``previous`` in its title alone."""
    return previous is not None and _without_title(props) == _without_title(previous)


def newly_unreadable(
    props: dict[str, Any], previous: dict[str, Any] | None
) -> dict[Source, tuple[str, ...]]:
    """
    Sources ``props`` binds that the user can't read, unless only the title
    changed from ``previous``.

    Every other prop counts as part of the binding: its metrics and filters are
    SQL run as every viewer, and the rest (a markdown template, a chart option)
    decides where the rows end up. Someone retitling a widget another editor
    bound doesn't need access to its dataset.
    """
    bound = bound_sources(props)
    if not bound or retitled_only(props, previous):
        return {}
    ids = {
        source_type: {source.id for source in bound if source.type == source_type}
        for source_type in (TABLE, SEMANTIC_VIEW)
    }
    denied = {
        *(Source(TABLE, i) for i in unreadable_datasets(ids[TABLE])),
        *(
            Source(SEMANTIC_VIEW, i)
            for i in unreadable_semantic_views(ids[SEMANTIC_VIEW])
        ),
    }
    return {source: bound[source] for source in denied}


class WidgetContentError(ValueError):
    """A widget entity's type or props that a canvas would refuse."""

    def __init__(self, field_name: str, messages: dict[str, list[str]]) -> None:
        self.field_name = field_name
        self.messages = messages
        super().__init__(
            "; ".join(f"{path}: {', '.join(msgs)}" for path, msgs in messages.items())
        )


def checked_props(
    widget: type[Widget],
    props: dict[str, Any],
    version: int | None,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    ``props`` written at ``version``, upgraded to ``widget``'s current schema
    version and checked by its own ``validate_control_values``. Raises
    ``WidgetContentError`` naming what it refuses.
    """
    try:
        upgraded = current_props(widget, props, version, previous)
    except ValueError as ex:
        raise WidgetContentError("props", {"/props": [str(ex)]}) from ex
    messages: dict[str, list[str]] = {}
    for error in control_value_errors(widget, upgraded, previous):
        messages.setdefault(pointer("props", *error["loc"]), []).append(
            error["message"]
        )
    if messages:
        raise WidgetContentError("props", messages)
    return upgraded


def savable_as_widget(widget: type[Widget]) -> bool:
    """
    Whether the widget API saves widgets of type ``widget``: all but the
    structural ones, which ``check_entity_type`` refuses. Discovery reports it,
    so a client learns it before a write instead of from a 422.
    """
    return not widget.behavior.structural


def is_structural(widget_type: str, widget_types: WidgetTypes | None = None) -> bool:
    """
    Whether ``widget_type`` is registered as structural, a container or text,
    which a canvas stores on its placement rather than as a saved widget.
    """
    widget_types = get_widget_types() if widget_types is None else widget_types
    widget = widget_types.get(widget_type)
    return widget is not None and widget.behavior.structural


def check_entity_type(
    widget_type: str, widget_types: WidgetTypes | None = None
) -> None:
    """
    Raise ``WidgetContentError`` when ``widget_type`` is structural: the widget
    API saves and changes no widget of such a type. A type that isn't
    registered passes here, so that a widget whose extension is gone can still
    be renamed or shared; ``entity_props`` refuses it where props are checked.
    """
    if is_structural(widget_type, widget_types):
        raise WidgetContentError(
            "widget_type",
            {
                "/widgetType": [
                    f"{widget_type!r} is a structural widget type, which a canvas "
                    "stores on its placement, not as a saved widget"
                ]
            },
        )


def check_structural_change(widget_type: str, changed: Iterable[str]) -> None:
    """
    Raise ``WidgetContentError`` when ``changed`` names the ``props`` or
    ``schema_version`` of a saved widget of the structural ``widget_type``.
    One saved before the widget API refused such types keeps its content,
    while its name, description and sharing can still change: nothing on a
    canvas writes those after creation.
    """
    pointers = {"props": "/props", "schema_version": "/schemaVersion"}
    reason = (
        f"{widget_type!r} is a structural widget type, which a canvas stores on "
        "its placement: the widget API changes only its name, description and "
        "sharing"
    )
    messages = {pointers[field]: [reason] for field in changed if field in pointers}
    if messages:
        raise WidgetContentError("props", messages)


def entity_props(
    widget_type: str,
    props: dict[str, Any],
    version: int | None,
    widget_types: WidgetTypes | None = None,
    previous: dict[str, Any] | None = None,
    previous_version: int | None = None,
) -> tuple[dict[str, Any], int]:
    """
    ``props`` for a widget entity of ``widget_type``, upgraded to the type's
    current schema version and checked as ``add`` and ``set_props`` check them,
    so a widget saved outside a canvas is one a canvas can place and render.
    ``previous`` is what the widget held, so a retitle alone skips the dataset
    access check. Returns the props and the version they are at.
    """
    widget_types = get_widget_types() if widget_types is None else widget_types
    widget = widget_types.get(widget_type)
    if widget is None:
        raise WidgetContentError(
            "widget_type", {"/widgetType": [f"unknown widget {widget_type!r}"]}
        )
    check_entity_type(widget_type, widget_types)
    if previous is not None:
        previous = saved_props(widget, previous, previous_version)
    upgraded = checked_props(widget, props, version, previous)
    try:
        denied = newly_unreadable(upgraded, previous)
    except ValueError as ex:
        raise WidgetContentError("props", {"/props": [str(ex)]}) from ex
    if denied:
        raise WidgetContentError(
            "props",
            {
                pointer("props", *path): [f"unknown {source.noun}, or no access to it"]
                for source, path in denied.items()
            },
        )
    if not retitled_only(upgraded, previous) and (
        unsupported := unsupported_bindings(upgraded)
    ):
        raise WidgetContentError(
            "props",
            {
                pointer("props", *path): [message]
                for path, message in unsupported.items()
            },
        )
    return with_selection_versions(upgraded, previous), widget.schema_version
