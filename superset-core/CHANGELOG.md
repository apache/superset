<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

# Changelog

This changelog tracks the `apache-superset-core` Python package. Unreleased entries
describe the next release; the package version is bumped during the coordinated
core-package release process.

## Unreleased

Changes since `apache-superset-core` 0.2.0, the version on the 7.0 release line.

### Added

- `replaces` argument on the MCP `@tool` decorator, letting an extension tool
  replace a host tool under the host tool's name, provided it is at least as
  restrictive as the original.
- `CompatibilityEvidence` and `SemanticView.get_compatibility_evidence()` for
  optional, cache-only finite evidence that bounds Explore compatibility guidance.
- Semantic-layer provider contracts for execution context
  (`superset_core.semantic_layers.context`), cache identity and result-cache
  versioning, provider HTTP transport (`superset_core.semantic_layers.transport`),
  credential readiness (`SemanticCredentialReadiness`), OR filter groups
  (`OrFilter`, `FilterExpression`), typed query rejection and backend errors
  (`superset_core.semantic_layers.errors`).
- `SemanticView` selection identity versioning (`selection_identity_version`,
  `validate_selection_version`), `preferred_temporal_dimension`,
  `metadata_cache_token`, and the `ROW_OFFSET` feature. The
  `ADHOC_COLUMN_EXPRESSIONS` member is importable but reserved: declaring it
  grants no capability.
- `StatementResult.truncated` in `superset_core.queries.types`.
- `SemanticQueryErrorCode.RESULT_LIMIT_EXCEEDED`, for a query whose requested
  rows lie past the provider's retrieval limit. See the
  [query-error guide](../docs/developer_docs/semantic-query-errors.md).
- `SemanticResultCompletenessError` for providers that cannot guarantee a complete
  result. See the [result-completeness guide](../docs/developer_docs/semantic-result-completeness.md).
- A provider conformance test kit in `superset_core.semantic_layers.testing`; install
  `apache-superset-core[testing]` for its pytest dependency. It includes checks
  that a provider refuses a caller-widened grain or native operand, compares
  grained ranges raw and grained equality by bucket, and declares grain
  defaults inside its grains.
- Conformance kit checks for row counts (`rowcount` equal to the result
  window), every grain the `grain` case's member declares in its query
  context, and a declared `selection_identity_version`, plus opt-in checks, each enabled by
  its own fixture, that a value list or an unlimited table past the
  provider's own ceiling is whole, raises `SemanticResultCompletenessError`,
  or (for tables) refuses with `RESULT_LIMIT_EXCEEDED` before returning rows,
  and that a query missing a member's time requirement is refused before it
  runs. The kit's docstring and guide now state that a conformance pass is not
  an accuracy pass.
- `SemanticQueryErrorCode.UNALIGNED_TIME_RANGE` for a range filter whose bound
  falls inside a period the metrics can only answer whole (for example
  mid-month on a month-only metric). The host shows fixed guidance to choose
  period boundaries; the conformance kit accepts it as a range-leaf refusal.
- Grain selection types in `superset_core.semantic_layers.types`: `GrainDefault`
  (`NATIVE`, `REJECT`), `DimensionSelection` and `catalog_selection`, and the
  `Dimension` fields `grains`, `allows_default_grain`, `omitted_grain` and
  `ungrained_filter`.
- `SemanticViewConfigurationError` in `superset_core.semantic_layers.errors`,
  raised by a provider for a saved view format it no longer accepts.
- `SemanticLayer.prepare_view_configuration` normalizes a view configuration
  before validation. The host calls it when a view is created, when its fields
  are re-selected, and once per view when it lists the views a layer offers.
  It must be pure, deterministic, idempotent and cheap, must not raise on
  listing input, and must return a dictionary. The default preserves the
  supplied configuration. Stored-view reads and import/export do not call it.
- Optional `short_name` and `logo` arguments on the `@semantic_layer` decorator, so a
  provider can declare its own short display name and a logo inside its extension
  bundle. The matching host returns them as `short_name` and `logo_url` from
  `GET /api/v1/semantic_layer/types`. See
  [display name and logo](../docs/developer_docs/extensions/extension-points/semantic-layers.md#display-name-and-logo).
- `Widget.save_notes(props, *, widget_id)`: plain-text notes a widget type gives the editor,
  read-only, before they save a canvas that changed a widget of that type, such
  as what it asks of viewers. No notes by default.
- `Widget.validate_control_values(control_values, *, previous_values=None)`:
  the host passes the widget's saved props, and the validation context carries
  them under `superset_core.widgets.base.PREVIOUS_VALUES`, so a controls model
  can grandfather unchanged values at the write boundary.
  `normalize_control_values` and `get_control_schema` validate without that key.
- `superset_core.canvas.placements`: `load_placed_widget`, the saved widget a canvas
  placement shows, in the stored canvas, the caller's draft of it or a version it
  previews, read with the canvas's access rules, and `editable_widgets`, which of
  some saved widgets the current user may change. See the
  [Canvas extension point](../docs/developer_docs/extensions/extension-points/canvas.md).
- `superset_core.widgets.base.PARTIAL_VALUES`, set in the validation context while
  `Widget.get_control_schema` parses a form being edited, so a controls model can
  hold a cross-field rule for `validate_control_values` alone.
- `WidgetBehavior.created_elsewhere`, the last field, for a widget type whose
  widgets its own tools create. A canvas places an existing one by its
  `widgetId`; a canvas `add` operation asking for a new one is refused. The
  widget API and `CreateWidgetCommand` still create one, for those tools. The
  canvas schema route and the `list_widget_types` MCP tool report it as
  `createdElsewhere`. Off by default; a structural widget can't set it.
- `Widget.stacks_children(props)`: whether a container, as its props set it, stacks
  its children one to a row of its own height, as a vertical filter bar does. Its
  children's row span limits don't apply there. No by default.
- `x-preserve-on-omit` in a control field's `json_schema_extra` dict: a
  replacement write that leaves that top-level control out keeps its saved
  value. With `x-hidden` as well, `Widget.get_control_schema(for_mcp=True)`
  leaves the control out, so agents never send it; give such a control a
  default, which a widget an agent adds then takes.

### Compatibility

- Overrides of `Widget.validate_control_values` keeping the older
  `(control_values)` signature still work: the host passes `previous_values`
  only to an override that accepts it (or `**kwargs`). Such an override gets no
  grandfathering; accept `*, previous_values=None` and forward it to `super()`
  to keep it.
- `Widget.validate_control_values` now validates with a context, holding
  `PREVIOUS_VALUES`, where it passed none. A rule that took any context to mean a
  form being edited should test for `PARTIAL_VALUES` instead. The saved props it
  carries can be at an older schema version than the values it checks.
- The conformance kit's row-count, declared-grain and selection identity
  checks run on the fixtures providers already supply, so a provider that
  passed the kit before can fail them. See `UPDATING.md`.
- Breaking semantic-layer contract: `Dimension.grain` is removed. Each catalog
  `Dimension` is one member per `name` that declares its supported `grains`,
  whether native operands are allowed (`allows_default_grain`) and the
  defaults for an omitted grouping grain (`omitted_grain`) and for filters the
  host adds without a grain (`ungrained_filter`). Query, filter, order,
  group-limit, value and compatibility operands are
  `DimensionSelection(dimension, grain)` values, where `grain=None` selects
  the native value. Providers bind every operand to their own catalog with
  `catalog_selection`, which refuses unknown or ambiguous members, ids the
  provider did not issue and unsupported grains with `INVALID_QUERY`.
  Per-grain catalog variants are not supported. There is no deprecation
  period: a compatibility shim cannot present several per-grain variants as
  one member.
- **Every provider must be rebuilt against this SDK and upgraded together with
  the host**, including providers whose catalogs declare no grains. Their
  catalogs load unchanged, but their query code receives `DimensionSelection`
  operands, which are not `Dimension` instances: `operand.id` raises, and
  `isinstance(operand, Dimension)` checks and `operand in catalog` membership
  tests are silently false, so a provider that branches on them drops filters
  or group-bys without an error. Move all operand handling to
  `DimensionSelection` and `catalog_selection`. Providers must require the
  first `apache-superset-core` release after 0.2.0 (expected 0.3.0); until it
  is published, pin a git SHA instead. The host does not detect a provider
  built for an older SDK; its failures surface as generic errors.
- The host now calls `get_compatible_dimensions` while mapping every chart
  query that groups, orders or filters on a dimension, so the hook is part of
  the execution contract. Its answer must keep each catalog member's `name`
  and `id` (otherwise `catalog_selection` refuses every operand), keep each
  narrowed member's defaults inside its narrowed grains, and is translated
  like `get_table` errors when it refuses. The host refuses a chart query
  that groups, orders or filters on a dimension missing from the answer.
  Dashboard column filters and cross-filters on such a dimension are skipped
  and reported as rejected; dashboard time ranges on it are refused.
- Semantic-view column metadata (`columns[].extra` in Explore datasource data,
  the datasource API and MCP) replaces `grain` with `grains` (sorted grain
  representations) and `allows_default_grain`.
- Range filter operators compare a member's raw value whatever grain the leaf
  carries, so a dashboard time range on a grain-only member keeps mid-period
  rows. Equality and membership on a grained leaf compare bucket labels (the
  bucket start). Range operands bind to the catalog member, so a range the
  host adds without a grain takes the catalog's `ungrained_filter`, and a
  provider whose metrics answer a member only by whole periods must refuse a
  bound inside a period with `UNALIGNED_TIME_RANGE`, judged from the metrics.
- Standard grains keep their exact ISO duration IDs. Use
  `Grain.calendar("fiscal_year", label="Fiscal year", nominal_duration="P1Y")`
  for a model-defined calendar. The sole ID is `representation`, here
  `calendar:fiscal_year`. Names are case sensitive (1–255 UTF-8 bytes).
  `Grains.get` decodes canonical IDs; `native` and `reject` remain defaults,
  not IDs. Use `Grains.declare` before freezing a catalog to reject duplicates.
  `Dimension.grain_options` exposes labels and optional ordering hints, never
  the provider's `definition` revision. Bind with `catalog_selection` to
  recover the current definition. Return period starts in the member's
  declared date or timestamp type, never infer boundaries from the hint.
  The conformance kit checks raw ranges for calendars against a native
  reference and skips that check if the reference is unavailable.
  Do not advertise calendars to a duration-only host. The host must bind
  named IDs and account for definition changes before reading cached results.
  No reset accompanies the SDK alone. At the paired Cube rollout, reselect
  and save all Cube charts and independently reconfirm each Cube target of
  dashboard time-grain filters and chart customizations once, even if the
  chart has no time field or the control has no default. Other providers
  keep their selections.
- A provider must bump its `result_cache_version` whenever the result of an
  unchanged query changes meaning, for example when it changes how a filter
  leaf is compared.

- This pre-1.0 release contains breaking provider contract changes from 0.2.0:
  `SemanticLayer.from_configuration` requires keyword-only `cache_token`, `context`,
  and `transport`, and must also accept keyword-only
  `credentials: SemanticCredentials | None = None`, which the host always passes.
  `get_configuration_schema` and `get_runtime_schema` require
  keyword-only `transport` and `readiness`. `SemanticQuery.filters` and
  `GroupLimit.filters` can contain `OrFilter` groups that providers must render.
  Review the
  [extension dependency policy](../docs/developer_docs/extensions/dependencies.md)
  and test providers with the matching Superset host before deployment.
- When a query has no `order`, the matching Superset host sorts ascending by its
  first selected date, timestamp or time dimension before calling the provider,
  so `get_table` can receive a non-empty `order` the chart did not request.
  `get_row_count` receives no default order.
- The matching host rejects a view that exposes two different dimensions with the
  same `name` (`verbose_name` and `metadata` are ignored when comparing);
  Superset 7.0 hosts silently kept one. It also no longer retries a
  failed `get_values` search without its `LIKE` filter, which it sends only for
  string dimensions: raise `SemanticQueryRejectedError` for a filter the dimension
  cannot apply, or the user gets a server error.
- The `sqlalchemy-utils` upper bound is raised to `<0.44`. Python, SQLAlchemy and
  the other runtime requirements are unchanged from 0.2.0.
- Hosts from 0.2.0 and earlier raise `TypeError` when a provider passes
  `short_name` or `logo` to `@semantic_layer`; declare them only when the
  provider's minimum `apache-superset-core` includes them, or after checking the
  host decorator's signature. The matching host logs a warning and ignores
  registration arguments it does not recognize, instead of failing to load the
  provider, so registration arguments are limited to display metadata that is
  safe to ignore.

#### Migrating from per-grain dimension variants

The 0.2.0 host chose a column-metadata variant with one preference: the raw
variant (`grain=None`) first, then the first of `PT1S`, `PT1M`, `PT1H`, `P1D`,
`P1W`, `P1M`, `P3M`, `P1Y` the member offered, then other representations in
lexical order. Its grouping and filter fallbacks did not follow a declared
order, so declare the defaults you want explicitly. Declare one `Dimension`
per `name` instead:

| 0.2.0 catalog shape | New declaration |
| --- | --- |
| One raw variant only | `grains=frozenset()`; keep the defaults `allows_default_grain=True`, `omitted_grain=NATIVE` and `ungrained_filter=NATIVE`. |
| A raw variant plus grain variants G1…Gn | `grains=frozenset({G1, …, Gn})`, `allows_default_grain=True`, `omitted_grain=NATIVE`, `ungrained_filter=NATIVE`. This matches the old preference, which picked the raw variant. |
| Grain variants G1…Gn, no raw variant | `grains=frozenset({G1, …, Gn})`, `allows_default_grain=False`, and set `omitted_grain` and `ungrained_filter` explicitly. The grain the preference above picked keeps the old column metadata. `REJECT` makes callers choose a grouping grain, but as `ungrained_filter` it also refuses every chart with a time range or series-limit bound on the member, which the 0.2.0 host filtered, as well as value lookups and filters on the member that name no grain. The `NATIVE` defaults are invalid here and `Dimension` raises `ValueError`. Range filters still compare raw values. |
| One provider ID per variant | One `id` per member; map the selected `grain` to your own native member when rendering. |
| A `Dimension` variant used as a query, filter, order, group-limit or value operand | `DimensionSelection(dimension, grain)`, bound with `catalog_selection`; `grain=None` is the native value. |
| Saved view configuration that lists per-grain IDs | Refuse it with re-selection guidance or convert it on read. If a member `name` changes meaning, bump `selection_identity_version`. |

The conformance kit checks that every declared default stays inside the
dimension's grains and that metric-narrowed dimensions never widen the catalog.

This release keeps the `allows_default_grain=True` and `NATIVE` defaults, so
catalogs whose dimensions declare no grains need no change; their query code
still must, as described above. Before general availability,
`allows_default_grain`, `omitted_grain` and `ungrained_filter` will be required
whenever a dimension declares `grains`; set them explicitly now.

## 0.2.0 (7.0 release line)

Changes since the published 0.1.0. This version is not yet published to PyPI.

### Added

- Semantic-layer contracts in `superset_core.semantic_layers`: the
  `SemanticLayer` and `SemanticView` base classes, the `semantic_layer` decorator,
  query and result types (including aggregation types and the `ILIKE` and
  `NOT_ILIKE` operators), configuration helpers, and host-bound models and DAOs.
- Extension storage: `superset_core.extensions.context` (`ExtensionContext`,
  `get_context`) and ephemeral and persistent state in
  `superset_core.extensions.storage`.
- `Role`, `Group` and `Subject` models with `RoleDAO`, `GroupDAO` and `SubjectDAO`
  in `superset_core.common`.
- Task subscriptions (`superset_core.tasks.subscription.TaskSubscriptionPolicy`),
  task dependencies (`TaskDependency`, `TaskContext.get_dependency_payloads`) and
  private task properties.

### Compatibility

- `apache-superset-core` requires Python 3.11 or later and SQLAlchemy 2.0
  (`sqlalchemy>=2.0.0,<2.1`); 0.1.0 allowed Python 3.10 and SQLAlchemy 1.4. It
  also requires `sqlglot>=30.8.0,<31` (0.1.0: `<29`), `flask-appbuilder>=5.2.0`,
  `pyarrow>=16.0.0` and `isodate>=0.7.0`.
- Host extensions: `TaskProperties` no longer holds `exception_type` and
  `stack_trace` at the top level; the framework writes them under
  `private["framework"]`, which the Task REST API omits outside debug mode.
  `TaskSubscriber.user_id` is `None` for embedded-guest subscribers (`guest_key`).

## 0.1.0 (2026-05-11)

- First stable `apache-superset-core` release; earlier versions were pre-releases
  (`0.0.1rc1`–`0.0.1rc4` and `0.1.0rc1`–`0.1.0rc3`).
