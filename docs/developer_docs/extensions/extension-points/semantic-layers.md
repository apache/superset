---
title: Semantic Layers
description: Define semantic layer connections, catalog members and query behavior in a Superset extension.
sidebar_position: 4
---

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

# Semantic Layers

See [cache invalidation](../../semantic-layer-cache-clear.md) for the required
cache-token factory argument and provider cache requirements.

See [Execution context](#execution-context) for provider construction and connection-mode guarantees, and [Filter expressions](#filter-expressions) for the filter contract providers must honor.

Extensions can register custom semantic layer implementations that allow Superset to connect to external data modeling frameworks. Each semantic layer defines how to authenticate, discover semantic views (tables/metrics/dimensions), and execute queries against the external system.

```python
from typing import Any

from superset_core.semantic_layers.context import (
    SemanticCredentials,
    SemanticExecutionContext,
)
from superset_core.semantic_layers.config import SemanticCredentialReadiness
from superset_core.semantic_layers.decorators import semantic_layer
from superset_core.semantic_layers.layer import SemanticLayer
from superset_core.semantic_layers.transport import ProviderTransport

from my_extension.config import MyConfig
from my_extension.view import MySemanticView


@semantic_layer(
    id="my_platform",
    name="My Data Platform",
    description="Connect to My Data Platform's semantic layer",
)
class MySemanticLayer(SemanticLayer[MyConfig, MySemanticView]):
    configuration_class = MyConfig

    def __init__(
        self,
        configuration: MyConfig,
        *,
        cache_token: str,
        context: SemanticExecutionContext,
        transport: ProviderTransport,
    ) -> None:
        self.configuration: MyConfig = configuration
        self.cache_token: str = cache_token
        self.context: SemanticExecutionContext = context
        self.transport: ProviderTransport = transport

    @classmethod
    def from_configuration(
        cls,
        configuration: dict[str, Any],
        *,
        cache_token: str,
        context: SemanticExecutionContext,
        transport: ProviderTransport,
        credentials: SemanticCredentials | None = None,
    ) -> "MySemanticLayer":
        config: MyConfig = MyConfig.model_validate(configuration)
        return cls(
            config, cache_token=cache_token, context=context, transport=transport
        )

    @classmethod
    def get_configuration_schema(
        cls,
        configuration: MyConfig | None = None,
        *,
        transport: ProviderTransport,
        readiness: SemanticCredentialReadiness,
    ) -> dict[str, Any]:
        return MyConfig.model_json_schema()

    @classmethod
    def get_runtime_schema(
        cls,
        configuration: MyConfig,
        runtime_data: dict[str, Any] | None = None,
        *,
        transport: ProviderTransport,
        readiness: SemanticCredentialReadiness,
    ) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    def get_semantic_views(self, runtime_configuration: dict) -> set[MySemanticView]:
        # Return available views from the external platform
        ...

    def get_semantic_view(
        self, name: str, additional_configuration: dict
    ) -> MySemanticView:
        # Return a specific view by name
        ...
```

**Note**: The `@semantic_layer` decorator automatically detects context and applies appropriate ID prefixing:

- **Extension context**: ID prefixed as `extensions.{publisher}.{name}.{id}`
- **Host context**: Original ID used as-is

The decorator registers the class in the semantic layers registry, making it available in the UI for users to create connections. The `configuration_class` should be a Pydantic model that defines the fields needed to connect (credentials, project, database, etc.). Superset uses the model's JSON schema to render the configuration form dynamically.

### Display name and logo

A provider can declare a short display name and a logo, for compact UI such as a provider picker:

```python
@semantic_layer(
    id="my_platform",
    name="My Data Platform Semantic Layer",
    short_name="My Data Platform",
    logo="images/my-platform.svg",
)
class MySemanticLayer(SemanticLayer[MyConfig, MySemanticView]): ...
```

`GET /api/v1/semantic_layer/types` returns them for each provider as `short_name` and `logo_url`; either is `null` when the provider declares none or Superset refused the value. Clients should fall back to `name` and to a generic icon in that case.

Superset's connection picker shows each provider as a tile labelled with `short_name` (or `name`) and showing the logo, and uses `short_name` as the default display name for a new connection. A provider without a usable logo gets a neutral icon. An operator can replace any provider's logo with a `DB_IMAGES` entry in `superset_text.yml`, which the frontend build reads, keyed by the provider's full id (for example `extensions.my-publisher.my-extension.my_platform`) or by its last segment (`my_platform`).

- **`short_name`** is non-empty plain text. Anything else is ignored with a warning.
- **`logo`** is a path to an image inside the extension's own bundle, relative to `frontend/dist` (here, `frontend/dist/images/my-platform.svg`). Superset returns it as `/api/v1/extensions/<publisher>/<name>/<logo>?v=<extension version>`, so the browser never loads a provider logo from another host. Like other API paths, `logo_url` is relative to the application root.
- The path may contain only letters, digits, `_`, `-`, `.` and `/`, must not start with `storage/`, and must end in `.svg`, `.png`, `.jpg`, `.jpeg`, `.gif` or `.webp`. Superset ignores any other value (a URL, an absolute path, `..`, `%` escapes, and so on) with a warning and registers the provider anyway. It does not check that the file exists in the bundle, so a misspelled path gives a broken image.
- Bundle files are served with a one-year cache. The `?v=` parameter changes with each extension release, so bump the extension version when the logo changes.
- A provider built into Superset (registered outside any extension) gives an image under the host's static path instead, such as `/static/assets/images/my-platform.svg`. An extension that registers its provider outside its entrypoint import is treated the same way, so register providers when the entrypoint is imported.

**Compatibility:** `short_name` and `logo` are new in the `apache-superset-core` release after 0.2.0. Hosts from 0.2.0 and earlier raise `TypeError` when a provider passes them, which stops the rest of the extension's entrypoint from loading. Either declare them only when your extension's minimum supported `apache-superset-core` includes them, or pass them only when the host supports them:

```python
import inspect

from superset_core.semantic_layers import decorators

display = {"short_name": "My Data Platform", "logo": "images/my-platform.svg"}
supported = inspect.signature(decorators.semantic_layer).parameters
display = {key: value for key, value in display.items() if key in supported}


@decorators.semantic_layer(
    id="my_platform", name="My Data Platform Semantic Layer", **display
)
class MySemanticLayer(SemanticLayer[MyConfig, MySemanticView]): ...
```

Hosts that support these arguments log a warning and ignore any registration argument they do not recognize, instead of failing to load the provider. Registration arguments are therefore limited to display metadata that is safe to ignore; anything that changes a provider's behavior is declared on the provider class, where the host can check for it.

## Configuration form layout hints

The connection form renders fields one per line, in `x-propertyOrder` order (or the schema's property order). A provider can shape the form with optional `x-` keywords on a field's JSON Schema. Each one is a presentation hint only: it changes neither validation nor the configuration Superset stores, and a host that does not know a hint ignores it. `x-row`, `x-advanced` and `x-hidden` arrange the form itself, so they apply to top-level properties only; on a nested property they are ignored.

Two defaults apply with or without hints: `integer` and `number` fields render as a numeric input (showing the schema default until the user changes it) rather than a slider, and an input without `examples` has no placeholder.

| Keyword | Value | Effect |
|---|---|---|
| `examples` | list | The first entry is the input's placeholder, shown as "e.g. …". Without it the input has no placeholder. |
| `description` | string | Shown as an info tooltip next to the label. |
| `x-tooltip` | `false` | No tooltip, for a description that only repeats the label. |
| `x-help-visible` | `true` | Shows the description below the field instead of in a tooltip. Use it when the field can't be filled in without reading it. PEM fields (`x-input-type: "pem"`) always show it. |
| `x-row` | string | Fields with the same value sit side by side, at the position of the first of them. Keep a row to two or three short fields. |
| `x-advanced` | `true` | Moves the field into a collapsed "Advanced settings" section after the other fields. The section opens by itself when one of its fields has a validation error. Use it for fields most users leave at their defaults. |
| `x-hidden` | `true` | The top-level field is not rendered. A value already in the configuration (for example from an older form, or set by an API client) is kept and saved unchanged. Hidden fields are still validated, so a hidden field must accept every value it may already hold, and it must not be required (with Pydantic, giving it a default does that). Don't hide `x-dynamic` or `readOnly` fields: the form clears a dynamic field when its inputs change, and a read-only default is only written while its field is rendered (an `x-advanced` field counts, even while its section is collapsed). A hidden `const` field works as usual. |
| `x-unit` | string | For `integer` and `number` fields: shown after the input, for example `seconds`. `seconds`, `minutes`, `hours`, `days`, `rows` and `pages` are translated; any other value is shown as is. A nullable number (`int \| None`, an `anyOf` in JSON Schema) is not covered: give it a default instead. |
| `x-pending` | object | For `x-dynamic` string fields: a placeholder for each entry in `x-dependsOn`. While an input is missing and the provider has returned no options, the field shows as a disabled list with the placeholder for the first missing input, for example "Enter an access token first"; a stored value stays visible. Once the inputs are filled the field works as before, including manual entry while options load. |

With Pydantic, set the hints through `json_schema_extra`:

```python
from pydantic import BaseModel, Field


class MyConfig(BaseModel):
    access_token: str = Field(
        title="Access token",
        json_schema_extra={"x-help-visible": True},
        description="Create one under Settings > API tokens.",
    )
    warehouse: str = Field(
        title="Warehouse",
        examples=["ANALYTICS_WH"],
        json_schema_extra={"x-row": "compute"},
    )
    role: str = Field(
        default="",
        title="Role",
        json_schema_extra={"x-row": "compute"},
    )
    project: str = Field(
        title="Project",
        json_schema_extra={
            "x-dynamic": True,
            "x-dependsOn": ["access_token"],
            "x-pending": {"access_token": "Enter an access token first"},
        },
    )
    timeout_seconds: int = Field(
        default=30,
        ge=1,
        le=300,
        title="Request timeout",
        json_schema_extra={"x-advanced": True, "x-unit": "seconds"},
    )
```

## API permissions and runtime availability

The semantic APIs check endpoint permissions before evaluating `SEMANTIC_LAYERS` through the feature flag manager. See [runtime semantic-layer availability](/admin-docs/configuration/feature-flags#runtime-semantic-layer-availability) for permission, Public-role, `OPTIONS`, and `IS_FEATURE_ENABLED_FUNC` behavior.

Semantic-view rows in the combined datasource list include `can_modify`. The
datasets list uses it for Edit, Delete, and bulk-delete eligibility. It requires
`can_write` on `SemanticView`, access to the view, and the write commands' shared
modification rule: administrator, editor granted through `EXTRA_EDITORS_RESOLVER`,
or creator. `can_modify` is a boolean and does not list editors; the row's
existing `changed_by` still names the last editor, which is the creator until the
view is first edited. This is a UI affordance, not a write authorization token: commands recheck access,
and dependent assets can still prevent deletion. A missing flag does not grant
modification permission.

## Provider obligations and isolated tests

Store the parsed configuration instance on the writable `self.configuration`
attribute, using the provider's configuration type. Assigning a raw dictionary is
a type error by design; a read-only `@property` is not supported.
The host reads this attribute to request the runtime schema.
Both schema hooks require `transport` and `readiness` keyword arguments.
`get_configuration_schema` with absent configuration or readiness other than
`SemanticCredentialReadiness.RESOLVED` must return a static schema without I/O
or a constructed provider. The host uses this form before credentials exist and
when identifying secret fields. See [readiness and failures](../semantic-provider-boundary.md)
for the schema contract and safe error signals.

Catalog discovery returns one `Dimension` per stable name, with a `frozenset` of
supported `grains`. Query dimensions, filter leaves, order/group-limit operands,
value lookups and compatibility inputs use `DimensionSelection(dimension, grain)`.
`grain=None` selects the member's *native* value: the provider's own
expression, with no bucketing added by Superset (not necessarily full timestamp
precision). These docs use "native" for every `grain=None` case; the API field
names (`allows_default_grain`, `GrainDefault.NATIVE`, `ungrained_filter`) are
unchanged. Compatibility results remain catalog dimensions with support
narrowed to the selected metrics and configured restrictions.

Every provider must be rebuilt against this SDK, including one whose catalog
declares no grains: its query code receives `DimensionSelection` operands,
which are not `Dimension` instances. `isinstance(operand, Dimension)` checks and
`operand in catalog` membership tests are silently false, so code that branches
on them drops filters or group-bys without an error. Handle operands only
through `DimensionSelection` and `catalog_selection`.

A provider whose saved view configuration names per-grain fields recovers through
re-selection. On read (`get_semantic_view`), raise `SemanticViewConfigurationError`
for a stored format it no longer accepts; the host shows fixed guidance to re-open
the view and re-select its fields. `SemanticLayer.prepare_view_configuration`
normalizes a configuration before validation and persistence. The host calls it
when a view is created, when its fields are re-selected, and once per view when
it lists the views a layer offers, so it must be pure, deterministic,
idempotent and cheap, must not raise on listing input, and must return a
dictionary. Stored-view reads and import/export do not call it.

| Field | Governs | Allowed values |
|---|---|---|
| `grains` | Explicit buckets a caller may select | Any set of `Grain`, possibly empty |
| `allows_default_grain` | Every native operand: grouping, ordering and ranking by the native value, native filter leaves and native value lookups | `True` or `False` |
| `omitted_grain` | A grouping request that names no grain | `NATIVE` (only if native grouping is allowed), an allowed `Grain`, or `REJECT` |
| `ungrained_filter` | The operand of filters the host adds without a grain (dashboard time ranges, series-limit bounds) and of value lists | `NATIVE` (only if native grouping is allowed), an allowed `Grain`, or `REJECT`. On the catalog member, `REJECT` refuses every chart with a time range or series-limit bound on it, and value lookups and filters on it that name no grain; range filters always take the catalog's value. |

Filter semantics:

- Range operators (`>`, `>=`, `<`, `<=`) compare the member's raw value,
  whatever grain the leaf carries. A dashboard time range on a curated
  month-only field therefore keeps the mid-month rows inside the range; it
  never compares month starts.
- Equality and membership operators on a grained leaf compare bucket labels. A
  bucket's value is its period start, in the dimension's type, so they match a
  clicked bucket. On a native leaf they compare the native value.
- A provider that cannot render a leaf with these semantics refuses it.
- A provider that changes how it compares a leaf changes the result of an
  unchanged query, so it must bump its `result_cache_version`.
- Time-axis and series-limit ranges the host adds are half-open
  `[start, end)` datetime bounds, also for DATE members; other time-range
  filters on a DATE member carry `date` values.
- The week anchor is provider-defined and must be documented; ISO weeks
  starting on Monday are the recommended convention.
- Explicit native predicates do not inherit an implicit bucket default.

The grain contract does not define time-zone or DST semantics. Bucket
boundaries, the zone used to bucket TIMESTAMP values, and how naive range
bounds compare with zone-aware columns follow the provider's own conventions,
which the provider declares and documents, like its week start.

A grain's identity is its whole `representation` string. Standard grains keep
their ISO 8601 durations. `native` and `reject` are defaults, never grain IDs.
For a model-defined calendar, pass the exact, case-sensitive provider keyword
to `Grain.calendar("fiscal_year", label="Fiscal year", nominal_duration="P1Y")`.
Its ID is `calendar:fiscal_year`, distinct from `P1Y`. The SDK percent-encodes
the UTF-8 name (1–255 bytes) and `Grains.get` decodes the canonical ID.
Use `Grains.declare` on the original sequence to catch duplicate IDs before
converting to a set.

`Dimension.grain_options` lists the choices supported by that member. Use the
metric-compatible member for a specific query. Only standard options have a
`duration`. A calendar's optional `nominal_duration` orders the choices; never
use it to calculate boundaries. Return period starts in the field's declared
date or timestamp type. Supply an immutable `definition` string covering the
boundary rules or their revision; it stays out of the ID and option metadata.

Explore and the compatibility API expose `grain_options` on each time field.
An empty list means no explicit buckets, even if another field supports them.
A missing or null list means support is unknown; use the legacy grain metadata.
Use the exact option ID for a selected field in chart data, for example
`extras.dimension_grains = {"orders.date": "calendar:fiscal_year"}`.
Keep `time_grain_sqla` and column `timeGrain` for standard durations only.
Each query can name only fields it groups by. A Mixed chart saves one map,
shares the x-axis selection and sends each series only its own fields.
Annotations cannot inherit a field-specific calendar. Configure their grain
independently. Time comparisons and forecasts require standard grains.

:::caution
Do not advertise named grains to a duration-only host. The host must resolve
the ID against the current catalog and account for definition changes before
using cached results. Installing the SDK alone does not enable this support.
:::

Providers bind every operand with `catalog_selection(selection, dimensions)`:

- grouping, ordering and ranking operands, and every non-range filter operand,
  native or grained (equality, membership, pattern and null checks), against
  the dimensions narrowed for the query's metrics (`get_compatible_dimensions`);
- range filter operands (`>`, `>=`, `<`, `<=`), which compare raw values,
  against the full catalog, so a time range stays valid on a dimension whose
  grains the metrics narrow. A range the host adds without a grain therefore
  takes the catalog member's `ungrained_filter`; a narrowed `ungrained_filter`
  governs only non-range filters (value lists use the catalog member). When the query's metrics
  answer a member only by whole periods, refuse a range bound inside a period
  with `UNALIGNED_TIME_RANGE`, judged from the metrics, whatever grain the
  leaf carries.

The host calls `get_compatible_dimensions` while mapping every chart query that
groups, orders or filters on a dimension, so the hook is part of the execution
path: keep it cheap and deterministic. Its refusals and backend errors are
translated like `get_table` errors. Each returned member must keep its catalog
`name` and `id` (otherwise `catalog_selection` refuses every operand) and may
only drop grains or native selection; when narrowing removes a default grain,
re-derive `omitted_grain` and `ungrained_filter` inside the narrowed support.
Empty `selected_metrics` means no metric constrains the answer. The host
binds range filter operands against the catalog definition of each field the
answer keeps. The host refuses a chart query that groups,
orders or filters on a catalog dimension missing from that answer, so the
chart's own predicates never silently disappear. Dashboard column filters and
cross-filters on such a dimension are skipped for that chart and reported as
rejected, as are dashboard filters on fields absent from the catalog, so the
dashboard shows them as incompatible. A dashboard time range on such a time
column refuses the chart.

Caller-supplied capability metadata cannot grant support. `catalog_selection`
refuses unknown or ambiguous members, unsupported grains and native operands
where they are not allowed with `SemanticQueryRejectedError(INVALID_QUERY)`.
Constructing a `DimensionSelection` outside the supplied dimension's envelope
raises `UNSUPPORTED_QUERY`. The conformance kit checks binding with a
caller-widened grain, a forged native operand and a grain the metrics narrow
out. From the `grain` fixture it also checks that a grained `>=` with a bound
inside the first bucket returns what the same bound on the native leaf returns
(so it compares raw values, neither dropping nor keeping the whole bucket).
When it cannot probe the native member (the metrics allow no native operand,
or the provider refuses the native probe or native range), it skips the
calendar range check. For standard grains it instead checks
that a bound in the first bucket's last second (last day), computed from the
grain, drops or changes that bucket, so a provider that keeps the whole bucket
fails. A provider may instead refuse
either bound with `UNSUPPORTED_QUERY` or `UNALIGNED_TIME_RANGE`. The kit also
checks that grained `=` and `IN` on bucket starts keep exactly those buckets (a
provider may instead refuse them with `UNSUPPORTED_QUERY`), and that declared
defaults stay inside each dimension's grains, also when narrowed by each
metric. The grain fixture's first bucket must hold rows on both sides of some
point inside it, rows after its first second (first day for a DATE member),
and rows before its last second (last day), whose removal changes its metrics.

`get_values(dimension, filters)` returns its Arrow value column under
`dimension.name` for nonempty results. The private `id` and display `verbose_name`
are not result-column names. Legacy single-column and empty-result handling are
unchanged. Apply filters or refuse the request; never drop them
and retry. See the SDK `SemanticView` docstrings for member identity, grain
selections and ordering before limit, and the [query error guide](../../semantic-query-errors.md)
for typed refusals versus operational faults. The selection-version guard is a
separate boundary and raises `ValueError`; it does not classify provider faults.

Bind provider construction to the supplied execution context and cache token.
An uncached provider needs no shared cache. A provider that does cache must
partition **actual lookups**, before
discovery, by the token and the existing endpoint/credential/role/view scope.
Merely assigning `self.cache_token` is not invalidation. The
[cache guide](../../semantic-layer-cache-clear.md#provider-sdk-contract) describes
the required factory and provider cache behavior. Schema transport
evolution is separate from these obligations; use the signatures supplied by the
SDK version your provider supports.

For tests without a running Superset application, install
`apache-superset-core[testing]` and enable the SDK plugin in your root `conftest.py`:

```python
pytest_plugins = ["superset_core.semantic_layers.testing"]
```

Import decorated provider modules **inside** a test or fixture that requests
`semantic_layer_registration`, after it has been activated:

```python
def test_configuration(semantic_layer_registration: None) -> None:
    from unittest.mock import create_autospec, MagicMock

    from superset_core.semantic_layers.transport import ProviderTransport
    from superset_core.semantic_layers.config import SemanticCredentialReadiness

    from my_extension.layer import MySemanticLayer

    transport: MagicMock = create_autospec(ProviderTransport, instance=True)
    schema: dict[str, object] = MySemanticLayer.get_configuration_schema(
        transport=transport,
        readiness=SemanticCredentialReadiness.UNRESOLVED,
    )
    assert schema["type"] == "object"
    transport.request.assert_not_called()
```

The fixture substitutes only the SDK registration decorator and restores it after
the test. It keeps the provider class intact, without a registry or host startup.
It does not emulate ID prefixing, duplicate detection or extension lifecycle;
keep those checks in a host integration lane. Module-level imports happen too
soon, and previously imported decorator aliases are not replaced. Use isolated
provider test processes, not a live host. An executable, SDK-only example is in
[`superset-core/tests/semantic_layers/example_provider.py`](https://github.com/apache/superset/blob/master/superset-core/tests/semantic_layers/example_provider.py).
It demonstrates discovery and values only; unsupported table/count queries are
explicitly refused, not claimed as a full provider implementation.

See [Testing semantic providers](../../semantic-layer-provider-testing.md) for the
reusable SDK conformance suite and its provider-owned fixtures.

## HTTP transport

Provider construction and both schema-discovery entry points also receive a required
keyword-only `transport: ProviderTransport`. It is a separate host capability, not
a field of the execution context or a component of binding identity. See the
[provider transport guide](../semantic-provider-transport.md) for budgets, destination
policy, errors, and a test fake.

## Execution context

The unreleased SDK uses one `SemanticLayer.from_configuration` factory with
required keyword-only `cache_token: str` and `context: SemanticExecutionContext`,
and an optional `credentials: SemanticCredentials | None = None` reserved channel.
Providers must migrate from the optional `from_configuration_with_cache_token`
hook; there is no legacy-factory fallback. Configuration validation uses the
provider's Pydantic `configuration_class`, without constructing a provider.

The frozen context contains the server-authenticated `principal_id`, sorted
`role_ids` (including group roles), `origin`, `is_guest`, `namespace`, and an
opaque `identity_digest`. It contains no tokens, passwords or Flask objects.
For unchanged identity inputs, the digest is stable within an installation across
processes and requests, is non-reversible, and rotates with the host `SECRET_KEY`.
Use it only as an opaque partition token, not as a durable user identifier or an
upstream credential. Providers must treat an unrecognized origin as unsupported;
they must not substitute `REQUEST` or silently fall back to a supported origin.
The digest excludes per-view RLS and origin. The host binds a layer and its views
in one session memo, with distinct bindings for different contexts. Providers
must retain the supplied context and metadata token with their bound instance.

The digest partitions installation, principal, roles and guest status, **not
individual guest tokens**. Guests with the same roles and namespace share a
digest even if their token's user, resources or row rules differ. It must not be
used as a guest partition key. Semantic views refuse guest row rules; connection
mode uses the same upstream account for every guest. Any future support for guest
restrictions must include them in result-cache restriction material, not the
provider catalog key. Non-connection methods remain disabled; enabling them must
preserve the requirement to refuse guests.

`ExecutionMethod.CONNECTION` is the only enabled method. Providers declare
`supported_execution_methods` (default: connection only). Under this method,
results and catalogs must not vary with the context: discovery and execution use
the configured connection credentials. The host passes `credentials=None`.
Unsupported methods and explicit policy refusals fail before provider construction
or reuse. This contract does not replace route and object authorization.

Include `cache_token` in metadata-cache keys before any lookup or eager discovery;
never use secrets as cache keys. Views echo the captured token in
`metadata_cache_token`. The context namespace uses `SEMANTIC_LAYER_CACHE_NAMESPACE`
when set, otherwise an installation UUID read or created during app initialization
when `SEMANTIC_LAYERS` is enabled, and held in app memory. Disabled startup skips
namespace database access. If the runtime flag is enabled later, first semantic
access loads or creates the same persisted identity across web and worker apps.
If startup precedes database creation (for example, Helm's
post-install upgrade), semantic access retries initialization once per access until
it succeeds. Failed attempts remain fail-closed; no temporary identity is used.
After successful initialization, namespace resolution needs no database access.
An initialization retry uses an independent metadata-database connection in
addition to any held by the caller. During repeated initialization failures or
concurrent first access, a saturated pool can therefore time out; it never falls
back to a temporary identity. Operators can configure a stable namespace to avoid
the persisted fallback, or restart workers after the database upgrade completes.
Callable tenant namespaces are evaluated at binding time and override the startup
fallback. This is distinct from the
existing metadata-generation namespace; chart, column-values and compatible-member
cache keys are unchanged. Operator workspace namespaces must agree across processes.

The existing containment `semantic_cache_scope`, context-identity and
provider-identity hooks remain in effect. Providers must supply complete,
secret-free identity material or bypass containment. A dbt manifest or compiled
catalog is still provider metadata and follows the same token partitioning rule.
Both host contexts derive role IDs from effective roles, including group grants.
The host's containment context identity (`SemanticCacheExecutionContext.host_identity`)
includes an effective-role derivation marker, so context-scoped containment keys
change even when the role list is empty. This
prevents reuse of direct-only identities after group grants are revoked and causes
a cold context-scoped containment cache; connection-scoped keys are unchanged.
The SDK `identity_digest` is unchanged. The two SDK context types coexist:
`from_configuration` receives `SemanticExecutionContext`, and
`get_semantic_cache_context_identity` receives `SemanticCacheExecutionContext`.
A future merge of the two would be a breaking change announced in the package
changelog.
`get_configuration_schema` and `get_runtime_schema` remain class methods outside
this instance-binding contract.

Only request/background origin inference is installed in this delivery; explicit
MCP/export/async binders are deferred. Before enabling any non-connection method,
the host must add async resolution pinning, effective-identity keys and refusal
checks at every cache boundary, containment identity migration, namespace startup
validation, and TTL enforcement. The reserved credentials channel and origin enum
do not enable those methods by themselves.

## Filter expressions

`SemanticQuery.filters` and `GroupLimit.filters` are AND sets of
`FilterExpression = Filter | OrFilter`. `OrFilter` is a frozen group of at least
two distinct `Filter` leaves from the same predicate stage (WHERE or HAVING).
Nested groups are unsupported. Preserve parentheses and parameterize every leaf.
Render leaves in a deterministic order, keeping bound values paired with their
predicates; frozenset iteration is not stable across processes.

The host normalizes UI `<NULL>` and `<empty string>` sentinels before coercing
values. NULL equality becomes `IS_NULL` (inequality becomes `IS_NOT_NULL`). Mixed
positive membership becomes `OrFilter(IN(non_null_values), IS_NULL)`; mixed
negative membership becomes two AND leaves, `NOT_IN` and `IS_NOT_NULL`. Empty
membership reaches providers as one `IN` or `NOT_IN` leaf with an empty
`frozenset`: render empty `IN` as FALSE and empty `NOT IN` as TRUE (NULL rows
included), never as an empty SQL list. NULL comparison/LIKE operands are rejected
before provider calls.
User exclusions with non-NULL operands become
`OrFilter(NOT_EQUALS(value), IS_NULL)`, `OrFilter(NOT_LIKE(value), IS_NULL)` or
`OrFilter(NOT_ILIKE(value), IS_NULL)`. Non-empty `NOT_IN` selections without NULL
become `OrFilter(NOT_IN(values), IS_NULL)` too. These groups keep missing-value
rows, matching ordinary datasets. Explicit NULL exclusion and empty membership
retain the leaf shapes above. This normalization applies to host user filters,
not SDK-authored predicates; unsupported operators must still be refused.
Scalar comparisons use the first collection value, or NULL for an empty collection,
matching native datasources.

The host's `superset_typing.FilterValues` permits `None` inside list selections
and variable-length tuples. SDK `FilterValues` also includes `None`.

### Provider compatibility

Semantic views do not define a dataset-level SQL fetch-values predicate. Setting
`apply_fetch_values_predicate: true` on a chart-data query is therefore a no-op for
semantic views; explicit query filters still apply, including group-limit filters.

`OrFilter` is mandatory core vocabulary, not an optional capability. Every
provider must render groups for main queries, row counts and group-limit
subqueries. Upgrade adapters before, or atomically with, the host/SDK upgrade;
leaf-only adapters cannot consume mixed positive NULL selections or NULL-preserving
exclusions, even if they previously accepted the exclusion as a leaf. `get_values` retains
`set[Filter] | None`; its host caller supplies only a LIKE leaf or no filter.

Query and group-limit readers need `isinstance` narrowing before accessing leaf
attributes such as `operator` or `column`. Upgrading the SDK alone does not add
adapter support. Pin and test a compatible host/SDK with the adapter.
The host does not check a capability before sending groups. Never silently skip
an `OrFilter`: doing so drops a query constraint. An un-upgraded adapter can fail
during execution rather than return a host validation error.

Adapters supporting older SDKs must guard the type import, including during
rollback. Do not unconditionally import `OrFilter` at module load on those hosts:

```python
from superset_core.semantic_layers import types as semantic_types

or_filter_type: type | None = getattr(semantic_types, "OrFilter", None)
```

Use the guarded type in runtime dispatch (`or_filter_type is not None` followed
by `isinstance(expression, or_filter_type)`). Grouped rendering must be implemented
before deploying against an SDK that emits groups. Keep annotations
that reference new union types behind `TYPE_CHECKING` or in a version-specific
adapter module so older SDKs can still load the legacy leaf path.

### Result caches

The host includes `semantic-null-filters-v2` in semantic result-cache keys. This
separates answers computed before NULL-preserving exclusions during rolling
deployment. Annotation cache context also includes this marker for every
datasource, so ordinary dataset charts with annotation layers rebuild their
cached results too. Keep this marker alongside metadata-generation cache keys.

Containment-cache identities use format `v6`, separating grouped predicates from
older leaf-only entries during rolling upgrades. OR groups require identical
canonical group sets for reuse; they are not flattened or used in subset proofs
or leftover row filtering. Queries with grouped predicates do not use rollup reuse.

## Declaring semantic view features

A `SemanticView` advertises what its backend supports through the `features`
frozenset. Declaration is opt-in: a view that declares nothing gets the most
conservative behavior, so a new provider is safe by default.

```python
from superset_core.semantic_layers.view import SemanticView, SemanticViewFeature


class MySemanticView(SemanticView):
    features = frozenset(
        {
            SemanticViewFeature.GROUP_LIMIT,
        }
    )
```

Only recognized, non-reserved SDK enum members grant capabilities. Raw strings,
unknown values and malformed declarations are ignored rather than normalized.
`ADHOC_COLUMN_EXPRESSIONS` remains importable but is reserved: the SDK has no
supported adhoc column query shape, so declaring it grants nothing.

The supported members are serialized to the Explore datasource payload as
`semantic_view_features` (their stable string values). The provider's registry
key is deliberately **not** sent: because the `@semantic_layer` decorator
prefixes extension IDs, no stable bare key exists to publish, and behavior
keyed off provider identity would not survive that prefixing.

For column pickers, Explore translates `semantic_view_features` exactly once, in the
datasource-to-picker-capabilities adapter
(`superset-frontend/src/explore/components/controls/DndColumnSelectControl/utils/pickerCapabilities.ts`),
into a provider-neutral `ColumnPickerCapabilities` value. That adapter is the
anti-corruption boundary between provider metadata and generic UI: picker
components consume capabilities and must not read `semantic_view_features`, a
registry key, or a user-editable display name. New provider-specific behavior
belongs in a capability, not in a comparison inside a picker component.

All semantic views get Saved-only column pickers: their dimensions are listed
as Saved options, with Simple and Custom SQL disabled. This also applies to old
payloads missing `semantic_view_features` and stale payloads containing the
reserved member. Existing unsupported expressions are not converted or saved
automatically; choose a saved dimension instead. Ordinary SQL datasets retain
their expression modes.

### Host operation metadata

The authorized datasource-info endpoint (`GET /api/v1/datasource/<type>/<id>`)
also exposes an optional `capabilities.operations` list. An operation is
something a source can do; each name describes the source's ability, not the
screen that uses it. These host operations are distinct from SDK `features`:

- `RAW_ROWS`: row-level results without aggregation.
- `ADHOC_METRICS`: metrics defined at query time rather than in the source.
- `ROW_SAMPLE`: a bounded sample of rows.
- `FILTERED_ROWS`: the rows behind a filtered aggregate.
- `SQL_HANDOFF`: hand-off of executable SQL to another tool, not a promise of
  non-executing SQL preview.

Ad-hoc metrics do not imply saved metrics or metric/dimension compatibility
discovery. Clients must ignore operation names they do not recognize rather
than reject the response.

SQL datasets and SQL Lab queries declare SQL operations. Semantic views expose
their provider's recognized SDK features through the model adapter rather than
an endpoint rule that infers capabilities from the source type. No SDK feature
maps to an operation, so semantic views declare an empty operation list; SDK
feature payloads and supported filter operators are reported separately, and
providers need no extra method. The operation list can grow additively as
future capabilities are agreed. There are no expression-kind operations.

Host implementations can optionally expose an `ExplorableCapabilities` value
through `explorable_capabilities`; it is not required by the `Explorable` protocol.
An absent declaration leaves `operations` absent, preserving legacy clients and
implementations. An explicit empty list means none of these operations, not
unknown support. Malformed explicit declarations grant no operations. The existing
capability keys remain available, including the separate `is_rls_supported` field.
Existing `supports_samples`, `supports_drill_to_detail` and
`supports_adhoc_metrics` keys are projected from the same declaration in
authorized datasource-info, Explore and dashboard metadata. Payloads that did
not carry a key do not gain it. Inaccessible dashboard placeholders expose only
their existing host-safe flags and never bind a provider to discover capabilities.
Declarations must also agree with the source's execution guards: metadata is not
a replacement for those guards. The existing column-picker adapter exposes the
optional operation list without changing picker modes or migrating consumers.
Omitted `supported_operators` and `features` on the host declaration preserve
their legacy projection; explicitly empty sets refuse those axes independently
of the operation list. A malformed declaration refuses only operations.

This is metadata, not an access grant or a replacement for query validation.
Source-owned authorization, RLS, saved charts, caches, the chart-type picker and SQL Lab
actions do not read it. A consumer that adopts it must treat an old server's
missing list as unknown, not as an explicit refusal.

## Server pagination

A view may declare `SemanticViewFeature.ROW_OFFSET` when it supports
non-negative row offsets together with a positive finite limit. This does not
promise offset-without-limit support, stable ordering without a sort, or snapshot
consistency across pages. Providers remain responsible for validating query
shapes and must honor offsets or return a clear error, never silently repeat
the first page.

The Table and AG Grid Table charts read this capability from
`semantic_view_features`. For a semantic view with missing, empty, or
unknown-only capabilities, **Server
pagination** remains visible but disabled with an explanation. Ordinary SQL
datasets keep their existing controls. Existing saved settings are preserved:
an unsupported query continues to return the provider's actionable error until
the author explicitly turns off server pagination and saves the chart. Opening
a chart or switching datasources does not rewrite pagination settings. A saved
enabled control offers a **Turn off server pagination** action beside the
explanation once datasource metadata is available. During a datasource-type
switch, controls follow the selected form-data datasource type rather than stale
metadata; capabilities from a different datasource type do not enable pagination.

This is an optional UI capability, not a new permission or a host-wide query
validator. Direct API callers continue to use provider-local enforcement.
Providers must deploy against a compatible core version before importing the
new enum member. Older providers remain valid with an empty feature set; their
Table pagination controls stay disabled until they explicitly opt in.

## Sorting by metrics on the chart

On every semantic view, Explore's **Sort by** controls offer only the metrics
already on the chart, and the raw-mode **Ordering** of AG Grid Table and
Handlebars offers only the selected columns (as the Table chart does). Asking a
provider for an extra metric just to sort by it can change which rows come back, for example when the
provider combines metrics with a full outer join. A saved chart whose Sort by
names a metric no longer on the chart is not rewritten when it opens. Instead,
the control shows an error until the author picks a metric on the chart or
clears the sort. Removing the sorted metric from the chart clears Sort by.
Box Plot's series limit metric is exempt and offers every metric: it only
ranks which series to keep and does not sort the rows.
A saved raw-mode Ordering on a column that is no longer selected is dropped
when the chart opens, as the Table chart already does.
There is no `SemanticViewFeature` for sorting by other metrics yet, so this is
the default for every provider. A future opt-in feature would relax it for a
provider that can sort by an unselected metric without changing the rows.
Providers should still refuse such a sort from API callers. Ordinary SQL
datasets keep their existing options.

## Semantic result containment caching

Superset containment caching is experimental and off by default. A provider must
explicitly opt in; the safe defaults leave caching with the provider and scope
results to an execution context:

```python
from superset_core.semantic_layers.layer import (
    SemanticCacheCapabilities,
    SemanticCacheExecutionContext,
    SemanticCacheIdentityMaterial,
    SemanticCacheResponsibility,
    SemanticCacheScope,
)


class MySemanticLayer(SemanticLayer[MyConfig, MySemanticView]):
    semantic_cache_responsibility = SemanticCacheResponsibility.SUPERSET
    semantic_cache_scope = SemanticCacheScope.EXECUTION_CONTEXT
    semantic_cache_capabilities = SemanticCacheCapabilities(
        comparisons=True,
        membership=True,
        nulls=True,
        pattern_escape="\\",
    )

    def get_semantic_cache_provider_identity(self) -> SemanticCacheIdentityMaterial:
        return SemanticCacheIdentityMaterial(
            {"provider_version": "v1", "catalog": self.configuration.catalog}
        )

    def get_semantic_cache_context_identity(
        self,
        context: SemanticCacheExecutionContext,
    ) -> SemanticCacheIdentityMaterial:
        return SemanticCacheIdentityMaterial({"tenant": self.tenant_id(context)})
```

Identity material must be secret-free and include every provider setting that can
change results. For execution-context scope, Superset also hashes the principal,
roles, guest-token claims, and row-level-security cache key. Returning `None` from
either identity method bypasses containment. Use `GLOBAL` only when results are
provably identical across principals and tenants; containment is bypassed for a
`GLOBAL` view whenever Superset row-level security applies to the request, since
that variation is invisible to the provider. With the `CACHE_QUERY_BY_USER`
feature flag enabled, `GLOBAL` containment entries are also partitioned by user
(embedded guests share one guest partition and anonymous requests share another),
so they are not shared between logged-in users. Declare only filter capabilities
whose provider semantics exactly match Superset's post-processing semantics.

`comparisons=True` assumes binary (codepoint) string ordering and equality;
`pattern_escape` assumes case-sensitive SQL LIKE. Providers using case-insensitive
collations must not opt into these capabilities. These declarations apply to
every string dimension exposed by the provider, not just the queried example.

Narrowing a time range on a grained axis always requires a provider round-trip:
leftover WHERE filters cannot be applied to cached bucket starts, including when
the filter names the raw column of that axis.

Operators enable both `SEMANTIC_LAYERS` and the development feature flag
`SEMANTIC_LAYER_CONTAINMENT_CACHE`, and configure two backends:

- `DATA_CACHE_CONFIG` holds the cached results and their descriptors. It must be
  a persistent cache shared by every web and worker process, such as `RedisCache`.
  The default `NullCache` discards every value, so containment would only ever
  miss; `RedisSentinelCache` reads from replicas that can lag the master. Both
  disable containment at startup rather than run it ineffectively.
- `DISTRIBUTED_COORDINATION_CONFIG` must select `RedisCache` or
  `RedisSentinelCache`; containment requires its atomic owner-token lease
  operations.

```python
DATA_CACHE_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_DEFAULT_TIMEOUT": 86400,
    "CACHE_KEY_PREFIX": "superset_results",
    "CACHE_REDIS_URL": "redis://redis:6379/1",
}
DISTRIBUTED_COORDINATION_CONFIG = {
    "CACHE_TYPE": "RedisCache",
    "CACHE_REDIS_HOST": "redis",
    "CACHE_REDIS_PORT": 6379,
    "CACHE_REDIS_DB": 2,
}
```

Containment follows the same cache timeout the ordinary result cache resolves for
a request (custom, then chart, then dataset), so a chart-level timeout of `-1`
bypasses containment entirely, and honors `DATA_CACHE_MAX_VALUE_SIZE`: a result
larger than that many bytes is served but not stored. The bounded defaults are
`SEMANTIC_CACHE_COORDINATION_WAIT_SECONDS = 1.0` and
`SEMANTIC_CACHE_COORDINATION_LEASE_SECONDS = 30`. A missing or unsuitable backend
and missing or invalid coordination each disable only containment, log a fixed
warning without configuration or query content, and leave provider execution
available.

The host will not cut a rolled-up cache result to satisfy a limit: when the
rolled-up row count exceeds the limit, it requests the provider's page.
Reusing an exact cached match or projecting the requested columns from a cached
superset preserves the provider's stored row order. Queries with a nonzero row
offset bypass containment reuse and run against the provider; a local sort cannot
preserve which leading rows the provider would skip.

Roll out to a canary worker cohort after recording provider latency, error rate,
and cache-backend health for a comparable baseline. Observe at least one normal
traffic cycle. Alert ownership should sit with the semantic-platform operator.
Track `semantic_cache.containment.enabled`, `semantic_cache.containment.hit`,
`semantic_cache.containment.miss`, `semantic_cache.containment.bypass`,
`semantic_cache.containment.store_skipped`, `semantic_cache.containment.store_failure`,
`semantic_cache.containment.lookup_failure`, `semantic_cache.containment.transform_failure`,
`semantic_cache.containment.prune_failure`, `semantic_cache.containment.fence_reject`,
`semantic_cache.containment.rollup_refused`,
`semantic_cache.containment.coordination_failure`,
`semantic_cache.containment.unsupported`, and `semantic_cache.containment.invalid_configuration`.
Alert on the `semantic_cache.containment.store_failure`,
`semantic_cache.containment.lookup_failure`, `semantic_cache.containment.transform_failure`,
`semantic_cache.containment.prune_failure`, and `semantic_cache.containment.coordination_failure`
counters, and unexpected `semantic_cache.containment.unsupported` or
`semantic_cache.containment.invalid_configuration` at startup.
Coordination socket/connect timeouts derive from `SEMANTIC_CACHE_COORDINATION_WAIT_SECONDS`
(with a 1 ms minimum for zero wait); these bound individual I/O calls, not the whole request.
Separate lease/value clients use a non-atomic immediate ownership recheck before writing.
The atomic Lua fence is a same-client optimisation for explicitly injected clients.
Default application initialization constructs a private coordination client, so
ordinary deployments do not exercise that optimisation even when both caches
point at the same Redis server. Reader-side fencing protects this split-store
path: each store writes a fresh nonce into both the descriptor and a result
envelope. Exact-key and containment lookups accept only matching nonempty nonces.
A stale SET after lease takeover can overwrite a payload, but a mismatched pair
is rejected rather than served. The lookup may use another valid candidate or
execute the provider. `semantic_cache.containment.fence_reject` counts lookups
that rejected at least one invalid publication (not ordinary expired values).

Maintenance rechecks the current descriptor and payload under the mutation lease
before pruning. A concurrently repaired matching pair is retained. Rejection
pruning never deletes payloads, which expire according to their own TTL. This
fence can trade cache hits for misses under a stalled writer; it is not a
cross-store transaction or a promise of linearizable refreshes. Store deduplication
also requires a matching pair, so an invalid payload cannot suppress its repair.
The cache identity format is `v4`; pre-fence `v3` entries are not reused.
Validate the split-store path under concurrent forced refreshes, whole-process
pauses exceeding the lease, and narrowed time ranges.
Define deployment-specific rollback thresholds before the
canary; recommended triggers are any provider-result mismatch, sustained provider
error regression, coordination failures above 1% of cache mutations, or lookup and
store failures above 5% of semantic requests.

Rollback by disabling `SEMANTIC_LAYER_CONTAINMENT_CACHE` and restarting every web
and worker process. Confirm worker convergence with an `enabled` gauge of zero for
each process and normal provider-query success. Cache data need not be deleted for
rollback because disabled processes do not read or write it.

## Choosing a default time dimension

A semantic view may set `preferred_temporal_dimension: str | None = None` to an
exact exposed temporal `Dimension.name`, including its qualification and case.
Use the selection name, not a provider-private ID or display label. Superset
publishes the validated name as `main_dttm_col`; `granularity_sqla` continues to
list the available temporal choices. Explore uses the default when initializing
a missing time filter. Unknown, non-temporal, or malformed declarations are
ignored with an operator warning. `None` preserves fallback without a warning.

```python
class MySemanticView(SemanticView):
    preferred_temporal_dimension: str | None = "metric_time"
```

The provider owns the selection policy; the host does not infer business meaning
from dimension names. Each name is one `Dimension`; its grains are selections of
that dimension, not competing defaults. The conformance kit checks that a
non-None declaration names an exposed Arrow date, timestamp, or time dimension
and remains unchanged when the same catalog is reloaded. It uses the existing `semantic_view` and
`semantic_reloaded_view` fixtures; providers need no new method or fixture.

Providers that omit the declaration retain Explore's existing first temporal
column fallback. Explicit saved time bindings remain authoritative. However,
saved charts with an omitted binding may adopt a provider's new default and
change results **without saving the chart**. This includes a query with an
explicit temporal filter but omitted granularity: the filter stays explicit,
while an independently supplied time range can add bounds on the preferred date.
There is no chart migration or compatibility shim. A deliberately different axis
or an existing axis/filter mismatch still requires the author's decision; the
default does not silently repair it.

Dashboard chart pagination and empty filter resets do not contribute semantic
member selections to other charts. Cross-filters that select members still carry
their source view and selection version, and incompatible views remain rejected.

Table and Interactive Table omit a dormant duration grain from semantic aggregate
requests when current metadata proves that all selected columns are non-temporal.
The saved grain is retained for later temporal selections. Unknown metadata and
explicit temporal requests continue through normal semantic validation.

### Finite compatibility evidence

`SemanticView.get_compatibility_evidence()` is an optional cache-only SDK method.
Its default `None` preserves legacy providers. An opted-in provider returns a
frozen `CompatibilityEvidence(quality, valid_for_ms)`: `known` for complete
profiles, `partial` when complete profiles prove only some exclusions, and
`unknown` when no exclusions are established. The non-negative integer lifetime
is the remaining lifetime of the immutable catalog snapshot, not its original
TTL. Expired opted-in providers return unknown, never the legacy `None` fallback.
This method must not fetch metadata or renew its lifetime.

Core attaches its own metadata generation to the `compatibility_evidence` API
sibling (format version 1), validates cache generation and expiry, and subtracts
elapsed processing time. Explore subtracts request duration and expires member
restrictions locally. `dimension_support` and explicit `dimension_grains` keep
their separate contracts; freshness is not a grant of grain support. Compatibility
cache revision v5 for semantic views excludes older cached representations. Deploy this SDK, API and
expiry-aware UI together before enabling a provider that relies on finite evidence.

Chart-data validation reports the supported grains when a requested time grain
is unavailable for a semantic dimension. When there are no supported grains,
the remedy explains whether to remove the time grain or the dimension from
the query, using the dimension's declared native-grain support.
