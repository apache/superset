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
- `SemanticResultCompletenessError` for providers that cannot guarantee a complete
  result. See the [result-completeness guide](../docs/developer_docs/semantic-result-completeness.md).
- A provider conformance test kit in `superset_core.semantic_layers.testing`; install
  `apache-superset-core[testing]` for its pytest dependency. It includes checks
  that a provider refuses a caller-widened grain or native operand, compares
  grained ranges raw and grained equality by bucket, and declares grain
  defaults inside its grains.
- `SemanticQueryErrorCode.UNALIGNED_TIME_RANGE` for a range filter whose bound
  falls inside a period the metrics can only answer whole (for example
  mid-month on a month-only metric). The host shows fixed guidance to choose
  period boundaries; the conformance kit accepts it as a range-leaf refusal.
- `SemanticLayer.prepare_view_configuration` normalizes explicit new-view
  submissions before validation and persistence. The default preserves the
  supplied configuration. Stored-view reads and import/export do not call it.

### Compatibility

- Breaking semantic-layer contract: each catalog `Dimension` is one member per
  `name` that declares its supported `grains`, whether native grouping is
  allowed (`allows_default_grain`) and the defaults for an omitted grouping
  grain (`omitted_grain`) and for filters the host adds without a grain
  (`ungrained_filter`). Query, filter, order, group-limit, value and
  compatibility operands are `DimensionSelection(dimension, grain)` values,
  where `grain=None` selects the native value. Providers bind every operand to
  their own catalog with `catalog_selection`, which refuses unknown or
  ambiguous members and unsupported grains with `INVALID_QUERY`. Upgrade the
  host and every provider together; per-grain catalog variants are not
  supported. The host now calls `get_compatible_dimensions` while mapping
  chart queries and refuses one that groups, orders or filters on a dimension
  missing from the answer, so the hook is part of the execution contract.
  Dashboard column filters and cross-filters on such a dimension are skipped
  and reported as rejected; dashboard time ranges on it are refused. Providers
  must require the first
  `apache-superset-core` release after 0.2.0 (expected 0.3.0); until it is
  published, pin a git SHA instead.
- Range filter operators compare a member's raw value whatever grain the leaf
  carries, so a dashboard time range on a grain-only member keeps mid-period
  rows. Equality and membership on a grained leaf compare bucket labels (the
  bucket start).
- A grain's identity is its whole `representation` string. Unprefixed values
  are ISO 8601 durations. The `<kind>:<name>` form (for example
  `calendar:fiscal_year`) is reserved for named calendars and other bucket
  kinds and must not be emitted yet; `native` and `reject` are never grain
  representations.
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

#### Migrating from per-grain dimension variants

The 0.2.0 host chose a variant for omitted grouping grains, filters and column
metadata with one preference: the raw variant (`grain=None`) first, then the
finest known grain. Declare one `Dimension` per `name` instead:

| 0.2.0 catalog shape | New declaration |
| --- | --- |
| One raw variant only | `grains=frozenset()`; keep the defaults `allows_default_grain=True`, `omitted_grain=NATIVE` and `ungrained_filter=NATIVE`. |
| A raw variant plus grain variants G1…Gn | `grains={G1…Gn}`, `allows_default_grain=True`, `omitted_grain=NATIVE`, `ungrained_filter=NATIVE`. This matches the old preference, which picked the raw variant. |
| Grain variants G1…Gn, no raw variant | `grains={G1…Gn}`, `allows_default_grain=False`, and set `omitted_grain` and `ungrained_filter` explicitly: the finest Gi keeps the old fallback, `REJECT` makes callers choose. The `NATIVE` defaults are invalid here and `Dimension` raises `ValueError`. Range filters still compare raw values. |
| One provider ID per variant | One `id` per member; map the selected `grain` to your own native member when rendering. |
| A `Dimension` variant used as a query, filter, order, group-limit or value operand | `DimensionSelection(dimension, grain)`, bound with `catalog_selection`; `grain=None` is the native value. |
| Saved view configuration that lists per-grain IDs | Refuse it with re-selection guidance or convert it on read. If a member `name` changes meaning, bump `selection_identity_version`. |

The conformance kit checks that every declared default stays inside the
dimension's grains and that metric-narrowed dimensions never widen the catalog.

This release keeps the `allows_default_grain=True` and `NATIVE` defaults so
dimensions without grains need no change. Before general availability,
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
