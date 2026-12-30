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
Base class for a Dashboard V2 widget's backend behavior.

Lives in ``superset_core`` so extensions can subclass it exactly the way the
host's built-in widgets do — the same contract, no app-internal imports. A
concrete widget registers itself as a whole with the ``@widget`` decorator (see
``superset_core.widgets.decorators``).

``Widget`` is the single registered unit for a widget type. Today it exposes the
**control panel** (the JSON Schema that drives the Inspector and MCP, plus
commit-time validation). It is deliberately the wrapper — not a bare
"controls" object — because a widget type's other backend concerns will hang off
the same class and register together: e.g. building a ``SemanticQuery`` from the
control values, and post-processing the query results before they reach the
viz. Those aren't relevant to the frontend, but they belong in the same registry
entry, so they live here rather than in a parallel registry.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, ClassVar

from pydantic import BaseModel, ValidationError

# Reuse the Semantic Layer's schema helper: it turns a Pydantic model into a
# JSON Schema, preserves field order, and blanks ``x-dynamic`` enums when no
# configuration is supplied — the exact machinery the SIP proposes to share.
from superset_core.semantic_layers.config import build_configuration_schema
from superset_core.widgets.behavior import WidgetBehavior, WidgetUi
from superset_core.widgets.enrichment import (
    build_dependency_graph,
    dynamic_field_paths,
    EnricherFn,
    run_enrichers,
    toposort_or_raise,
)

logger = logging.getLogger(__name__)

# Set in the Pydantic validation context while a form is being edited: see
# ``Widget.get_control_schema``.
PARTIAL_VALUES = "partial_values"

# Set in the Pydantic validation context by ``Widget.validate_control_values``
# to the trusted saved props it was given (``None`` for a new widget).
PREVIOUS_VALUES = "previous_values"

# Upgrades stored props by one schema version.
PropsMigrator = Callable[[dict[str, Any]], dict[str, Any]]


def _unknown_keys(
    model: BaseModel, raw: Any, loc: tuple[str, ...] = ()
) -> list[dict[str, Any]]:
    """
    Keys in ``raw`` that ``model``, as parsed from it, doesn't declare.

    Pydantic ignores undeclared fields by default, so a misspelled or invented
    prop would be stored and silently do nothing.
    """
    if not isinstance(raw, dict) or model.model_config.get("extra") == "allow":
        return []
    fields = type(model).model_fields
    known = {name: name for name in fields} | {
        field.alias: name for name, field in fields.items() if field.alias
    }
    errors = [
        {"loc": [*loc, key], "message": "Unknown field"}
        for key in raw
        if key not in known
    ]
    for key, value in raw.items():
        if key not in known:
            continue
        parsed = getattr(model, known[key])
        if isinstance(parsed, BaseModel):
            errors.extend(_unknown_keys(parsed, value, (*loc, key)))
        elif isinstance(parsed, list) and isinstance(value, list):
            for index, (item, raw_item) in enumerate(zip(parsed, value, strict=False)):
                if isinstance(item, BaseModel):
                    errors.extend(
                        _unknown_keys(item, raw_item, (*loc, key, str(index)))
                    )
    return errors


class PropsVersionError(ValueError):
    """Stored props this server can't bring to the widget's schema version."""


class Widget:
    """
    Base class for a Dashboard V2 widget's backend behavior (the registered
    unit for a widget type).

    A concrete widget type is declared with the ``@widget`` decorator (which
    sets ``widget_type``/``name``/``description``) and sets a ``controls_class``
    (a Pydantic model). The model's JSON Schema *is* the control panel; it
    describes the widget's ``node.props`` and is served to both the frontend and
    MCP. Future backend concerns for a widget type (e.g. ``build_semantic_query``
    from the control values, or a query-result handler) will be added here as
    sibling methods so a widget is always registered as a whole.
    """

    widget_type: str
    name: str
    description: str = ""
    controls_class: type[BaseModel]
    # Only increases; any change to what stored props mean bumps it and adds a
    # migrator from the previous version.
    schema_version: ClassVar[int] = 1
    # Keyed by the version each one upgrades from.
    migrators: ClassVar[Mapping[int, PropsMigrator]] = {}
    behavior: ClassVar[WidgetBehavior] = WidgetBehavior()
    ui: ClassVar[WidgetUi] = WidgetUi()

    @classmethod
    def is_available(cls) -> bool:
        """
        Whether this widget type can be used for the current request, as a
        chart type plugin answers ``is_available``.

        A type that answers ``False`` is treated as one that isn't
        registered: it's left out of every list of widget types, no canvas
        can add it, no saved widget of it can be created or have its props
        changed (its name and editors still can), its placements show as
        unavailable and are kept exactly as stored, and their data isn't
        served. The host asks on every lookup, so the answer must be cheap
        and in-process, such as a feature flag or a setting already loaded
        for the request. A check that raises makes the type unavailable.
        """
        return True

    @classmethod
    def stacks_children(cls, props: dict[str, Any] | None) -> bool:
        """
        Whether this container, as its ``props`` set it, stacks its children
        one to a row of its own height (a vertical filter bar's): their row
        spans' minimums and maximums don't apply there. No by default.
        """
        del props
        return False

    @classmethod
    def content_rows(cls, props: dict[str, Any] | None, rows: int) -> int:
        """
        The rows of its parent's grid this container needs for ``rows`` rows
        of its own content, chrome included: the canvas grows a container to
        this and shrinks it back to this when content leaves. By default the
        content's rows plus ``ui.chrome_rows``, and nothing for no content; a
        container that lays its children out on rows of another height
        overrides it, from its ``props``.
        """
        del props
        return rows + cls.ui.chrome_rows if rows else 0

    @classmethod
    def validate_contract(cls) -> None:
        """Check the declaration beyond its schema; raises ``ValueError``."""
        errors = [*cls.behavior.errors()]
        if cls.schema_version < 1:
            errors.append("schema_version must be at least 1")
        missing = [v for v in range(1, cls.schema_version) if v not in cls.migrators]
        if missing:
            errors.append(f"no migrators from schema versions {missing}")
        if errors:
            raise ValueError(f"widget {cls.widget_type!r}: " + "; ".join(errors))

    @classmethod
    def upgrade_props(cls, props: dict[str, Any], version: int) -> dict[str, Any]:
        """
        ``props`` stored at ``version``, upgraded to ``schema_version``.

        Raises ``PropsVersionError`` for a version newer than this widget, or
        when a migrator fails; callers keep such props as stored.
        """
        if version > cls.schema_version or version < 1:
            raise PropsVersionError(
                f"props at schema version {version}; {cls.widget_type!r} "
                f"supports up to {cls.schema_version}"
            )
        while version < cls.schema_version:
            try:
                props = cls.migrators[version](props)
            except Exception as ex:
                raise PropsVersionError(
                    f"migrating {cls.widget_type!r} props from version {version} "
                    f"failed: {ex}"
                ) from ex
            version += 1
        return props

    enrichers: ClassVar[dict[str, EnricherFn]] = {}
    # Dynamic paths whose choices MCP discovers through separate tools. Values
    # are guidance appended to the field description instead of running its
    # enricher. Human control schemas still enrich these fields.
    mcp_static_fields: ClassVar[Mapping[str, str]] = {}

    @classmethod
    def validate_control_schema(cls) -> None:
        """Validate the static control schema without running enrichers.

        Widget registration happens during application initialization, before
        there is a request user. Enrichers may perform permission-scoped data
        lookups, so registration must only verify that the schema can be built
        and that its dynamic-field dependency graph is acyclic.
        """
        schema = build_configuration_schema(cls.controls_class)
        fields = dynamic_field_paths(schema)
        toposort_or_raise(build_dependency_graph(fields), cls.widget_type)

    @classmethod
    def get_control_schema(
        cls,
        control_values: dict[str, Any] | None = None,
        series: list[str] | None = None,
        *,
        for_mcp: bool = False,
    ) -> dict[str, Any]:
        """
        Return the JSON Schema for this widget's controls.

        ``control_values`` (the full current ``node.props``) is accepted so
        dynamic fields can be enriched from it, mirroring the Semantic Layer.
        ``series`` carries the distinct dimension values the frontend
        discovered from the query results (they cannot come from
        ``control_values`` alone, which hold the dimension *name*, not its
        values). Partial or invalid values during editing are tolerated and
        fall back to the base schema; enrichment errors propagate so the caller
        can degrade gracefully. The values are validated with ``PARTIAL_VALUES``
        set in the validation context, so a rule that would reject a form
        mid-edit can stand down there and hold at ``validate_control_values``.

        Every ``x-dynamic`` field found in the built schema is enriched (if
        this widget has a registered enricher for its path, see ``enrichers``)
        in dependency order — derived from each field's own ``x-dependsOn``,
        see ``superset_core.widgets.enrichment``. A cyclic dependency raises
        ``ValueError``; for a built-in or registered widget this is caught
        once at registration time (``inject_widget_implementations``), not on
        every request.

        With ``for_mcp=True``, paths declared in ``mcp_static_fields`` omit
        their enrichers and enumeration constraints. Other dynamic fields
        still enrich; unpopulated dynamic dropdowns omit empty enums so an
        independently discovered value can satisfy the schema. A top-level
        control whose field's ``json_schema_extra`` dict sets both
        ``x-hidden`` and ``x-preserve-on-omit`` is left out: the host keeps its
        saved value when a replacement write omits it. It needs a default,
        which a widget an agent adds then takes.
        """
        parsed: BaseModel | None = None
        if control_values:
            try:
                parsed = cls.controls_class.model_validate(
                    control_values, context={PARTIAL_VALUES: True}
                )
            except Exception:  # pylint: disable=broad-except
                # Partial control values during editing are expected; fall back
                # to the base schema.
                logger.debug(
                    "Could not validate control values for %s; using base schema",
                    cls.widget_type,
                    exc_info=True,
                )
        schema = build_configuration_schema(cls.controls_class, parsed)
        fields = dynamic_field_paths(schema)
        order = toposort_or_raise(build_dependency_graph(fields), cls.widget_type)
        enrichers = {
            path: enricher
            for path, enricher in cls.enrichers.items()
            if not for_mcp or path not in cls.mcp_static_fields
        }
        run_enrichers(schema, fields, order, enrichers, parsed, series or [])
        if for_mcp:
            for path, field in fields.items():
                if path in cls.mcp_static_fields or field.get("enum") == []:
                    field.pop("enum", None)
                    field.pop("x-enumNames", None)
                if guidance := cls.mcp_static_fields.get(path):
                    field["description"] = (
                        f"{field.get('description', '')} {guidance}"
                    ).strip()
            # Hidden controls are safe to leave out of agent writes only when
            # replacement writes keep their saved value. The host reads that
            # from the field's ``json_schema_extra`` dict, so this does too.
            properties = schema.get("properties", {})
            for name, control in cls.controls_class.model_fields.items():
                extra = control.json_schema_extra
                key = control.alias or name
                if (
                    isinstance(extra, dict)
                    and extra.get("x-hidden")
                    and extra.get("x-preserve-on-omit")
                    and key in properties
                ):
                    del properties[key]
                    if key in schema.get("required", []):
                        schema["required"].remove(key)
        return schema

    @classmethod
    def normalize_control_values(cls, control_values: dict[str, Any]) -> dict[str, Any]:
        """
        ``control_values`` as ``controls_class`` parses them, keeping only the
        values that were set, so every reader sees ``17`` where ``"17"`` was
        sent. Values the model refuses are returned as given, for
        ``validate_control_values`` to report.
        """
        try:
            parsed = cls.controls_class.model_validate(control_values)
        except ValidationError:
            return control_values
        if _unknown_keys(parsed, control_values):
            return control_values
        return parsed.model_dump(mode="json", by_alias=True, exclude_unset=True)

    @classmethod
    def save_notes(cls, props: dict[str, Any], *, widget_id: str) -> list[str]:
        """
        Plain-text notes an editor reads before saving a canvas that changed
        a widget of this type, given the widget's UUID and its props at
        ``schema_version``: what
        the widget asks of the people who view it, such as loading code or
        data from another site. The host shows them read-only and caps their
        number and length; they never block a save. No notes by default.
        """
        return []

    @classmethod
    def validate_control_values(
        cls,
        control_values: dict[str, Any] | None,
        *,
        previous_values: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Strictly validate ``control_values`` against ``controls_class``,
        returning a list of ``{"loc", "message"}`` errors (empty when valid).

        This is the **commit-time** gate, distinct from ``get_control_schema``
        (which tolerates partial/invalid values so a form can be edited without
        erroring). It runs the model's full validation — including cross-field
        rules declared as Pydantic ``@model_validator`` / ``@field_validator``
        on ``controls_class`` — so a caller (or an AI) gets an actionable
        message instead of a silently-broken widget. It is widget-agnostic:
        every rule lives declaratively on the model; this method just surfaces
        whatever the model enforces. ``previous_values`` is trusted saved state
        supplied by the host, allowing opt-in rules to grandfather unchanged
        values: the props as saved, which can be at an older schema version
        than ``control_values``, so a rule comparing them allows for this
        widget's migrators.
        It does not disable any other model or unknown-key checks.
        The validation context always carries the ``PREVIOUS_VALUES`` key here,
        so rules that need saved state can run only at this write boundary;
        ``normalize_control_values`` (no context) and ``get_control_schema``
        (``PARTIAL_VALUES`` only) carry no such key. Hosts pass
        ``previous_values`` only to overrides that accept it, so an override
        keeping the older signature still works.
        """
        if control_values is None:
            return []
        try:
            parsed = cls.controls_class.model_validate(
                control_values, context={PREVIOUS_VALUES: previous_values}
            )
        except ValidationError as ex:
            return [
                {
                    "loc": [str(part) for part in error.get("loc", ())],
                    "message": error.get("msg", ""),
                }
                for error in ex.errors()
            ]
        return _unknown_keys(parsed, control_values)
