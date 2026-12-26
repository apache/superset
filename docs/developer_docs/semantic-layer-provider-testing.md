---
title: Testing semantic providers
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

# Testing semantic providers

A conformance pass is not an accuracy pass. The suite checks that a provider
keeps the SDK contract on the data its own fixtures supply. Expected answers
come from those provider fixtures, calculated independently of the provider
under test, and the suite cannot tell whether a live backend computes the right
numbers. Keep live accuracy checks against a source oracle in the provider's
own lanes.

The optional `superset_core.semantic_layers.testing` pytest plugin supplies
`semantic_layer_registration` and `SemanticProviderConformance`. Install pytest
alongside the SDK's dependencies; the normal SDK import does not load pytest.
Run the suite in an isolated provider test process without a Superset application.

Load the plugin before test collection so pytest can rewrite its assertions:

```bash
pytest -p superset_core.semantic_layers.testing path/to/provider_tests
```

Inherit the suite in your own test module:

```python
from superset_core.semantic_layers.testing import SemanticProviderConformance


class TestMyProvider(SemanticProviderConformance):
    pass
```

Provide these function-scoped pytest fixtures. Import decorated provider modules
inside fixtures that depend on `semantic_layer_registration`, not at collection
time. The fixture bypasses only decoration; host registration and lifecycle need
separate integration tests.

| Fixture | Value and responsibility |
| --- | --- |
| `semantic_view` | A real SDK view over a small deterministic backend dataset. |
| `semantic_reloaded_view` | A separately constructed view of the same catalog and identity. |
| `semantic_query_cases` | Mapping from each required case below to `(SemanticQuery, expected_arrow_table)`. Expected results must be independently calculated, not obtained from the provider under test. |
| `semantic_error_cases` | Mapping from `method:kind` to a no-argument callable that executes the actual provider method against a controlled backend outcome. Methods: `get_table`, `get_values`, `get_row_count`; kinds: `refusal`, `fault`, `incomplete`, `unverified`. Do not supply closures that simply raise the expected SDK exception. |
| `semantic_capability_cases` | One `(query, expected_table)` per advertised feature value, exercising the feature. Use a positive offset and limit for `ROW_OFFSET`; use an actual group limit for `GROUP_LIMIT`/`GROUP_OTHERS`, an `AdhocExpression` order key for `ADHOC_EXPRESSIONS_IN_ORDERBY`. Features run as separate parametrized cases; unadvertised features are skipped. `ADHOC_COLUMN_EXPRESSIONS` is always skipped with "no SDK query shape yet": `SemanticQuery.dimensions` accepts only `DimensionSelection`, and the host rejects ad-hoc dimensions. No fixture entry is required for that feature; its skip is unverified coverage, not a passing capability check. |
| `semantic_make_view` | Callable taking an opaque string token, constructing/discovering a view through the provider's binding path. Adapt the factory of your supported SDK version here. An uncached test adapter may construct a view directly; cached providers must exercise the actual binding/discovery path. |
| `semantic_change_catalog` | No-argument callable changing the controlled source catalog: add a visible member on every call, without clearing provider caches. |
| `semantic_provider_class` | `(importable_module_name, class_name)` of the layer for an isolated import and static-schema check. Dependencies must already be installed. |

Required query cases are `identity`, `grain`, `null`, `not_null`, `or`,
`or_not_in`, `or_not_equals`, `or_not_like`, `or_not_ilike`, and `order_limit`.
Use member names distinct from private IDs and display labels.
For `grain`, select a supported bucket with `DimensionSelection(dimension, grain)` and use data whose aggregation distinguishes it from native values. The catalog has one dimension per stable name, with its supported explicit `grains`. When the catalog declares no grain-bearing dimension, the case skips with an explicit reason before looking up its fixture entry; such providers may omit the `grain` entry. This reports unexercised grain coverage, not a passing grain check.
NULL and grouped-OR fixtures must select NULL and non-NULL branches observably;
the `or` case must use the host-normalized shape: one `OrFilter` containing
`IN frozenset({value_a, value_b, ...})` (at least two non-NULL values) and
`IS_NULL` for the same member, combined with an outer AND comparison in the same
predicate stage. Seed data so both IN values and the NULL branch contribute,
and removing the parentheses or dropping the outer comparison changes the result.
Also seed an excluded non-NULL category that satisfies the outer comparison,
so dropping the whole OR group changes the result.
The SQLite example uses a February lower bound, with A and NULL rows on both sides
of that bound: the correct totals are NULL=1, A=5, B=8. This distinguishes either
ordering of the outer AND and the OR group. A February C row with amount 6 must
be excluded; dropping the OR group incorrectly adds C=6 to the result.
The four exclusion cases use the same grouped shape, replacing `IN` with
`NOT IN`, `!=`, `NOT LIKE`, or `NOT ILIKE`, respectively. The `NOT IN` operand
must contain at least two non-NULL values; pattern operands must contain a
wildcard. Keep an outer AND comparison and group by the filtered dimension,
with both NULL and non-NULL groups in the expected result. Seed rows on both
sides of the outer comparison and rows excluded by the negated leaf, so dropping
the NULL branch, the group, its parentheses or the outer predicate changes the
answer. A plain non-empty negated leaf still excludes NULL: it is the explicit
`IS_NULL` branch that retains NULL rows in a user exclusion.
The SQLite example expects NULL=1 and C=6 for `NOT IN {A, B}`; NULL=1, C=6,
B=8 for `!= A`; and NULL=1, A=5, C=6 for `NOT LIKE 'B%'` and `NOT ILIKE 'b%'`.
These are required conformance cases, not optional advertised capabilities.
The example also has a January C row, so a lost pair of parentheses is observable
whether the outer AND predicate appears before or after the OR group.
Consumers upgrading the kit must provide the four fixture entries and review
the new case IDs in any explicit case allowlist before certifying providers.
Seed more result rows than the limit, in an order that differs from the requested
sort. The suite compares exact Arrow column names, types, values and row order,
without prescribing column order or field nullability.
Expected tables must be nonempty so a provider returning no data cannot pass.
The empty-membership cases need no fixture entry; they are derived from
`identity` and `or`. The `identity` result must include a NULL group: an empty
`IN` on that member must return no grouped rows, and an empty `NOT IN` must return
the identity result unchanged, NULL group included. Without grouping, an empty
`IN` still returns one aggregate row: `COUNT` and `COUNT_DISTINCT` metrics are 0;
`SUM`, `MIN`, `MAX` and `AVG` are NULL; other aggregations are not checked. Added
to the `or` group, an empty `IN` leaf leaves the result unchanged and an empty
`NOT IN` leaf makes the group match every row.
Render the empty selection as a constant or an equivalent native predicate, never
as an empty SQL list; SQLite accepts `IN ()`, so the example cannot catch a
dialect that rejects it, and provider renderer tests should pin that instead.
Multi-row query and capability cases must supply explicit order keys that totally
order the expected rows, without ties. NULL placement and the order of rows tied
on every key are provider-defined; the SDK imposes no NULLS FIRST/LAST rule.
The example orders nullable groups by their non-null, distinct metric values.
For host cache reuse policy, see [semantic-layer containment](extensions/extension-points/semantic-layers.md#semantic-result-containment-caching).

### Checks derived from the required fixtures

These checks need no new fixture entries:

- **Row counts** (`test_row_count_counts_the_result`) call `get_row_count` with
  the `identity`, `order_limit` and `grain` queries. The result must be one row
  with one integer column named `rowcount`, equal to the expected table's row
  count (for `order_limit`, the size of the limited window). A provider that
  refuses counts with `UNSUPPORTED_QUERY`, or raises
  `SemanticResultCompletenessError`, skips: record it as unverified coverage.
- **Every declared grain** (`test_declared_grains_decode`) regroups the
  `grain` case's grained member, without order, at each grain that
  `get_compatible_dimensions` returns for the query's metrics and other
  dimensions. Each result must name exactly the selected members, read the
  member at the same Arrow type as the `grain` expected table, and repeat no
  bucket. Unless the query filters on that member, on a metric or in the
  HAVING stage, `SUM` and `COUNT` metrics must keep the expected table's grand
  total at every grain (floating-point totals within a tolerance scaled by
  the column's precision and both tables' absolute values). Declare semi-additive
  or windowed measures, such as balances, as `OTHER`, not `SUM`. A grain refused
  with `SemanticResultCompletenessError` or
  `SemanticQueryRejectedError(RESULT_LIMIT_EXCEEDED)` is unverified, not failed:
  the test warns, or skips when every grain is. Any other query refusal fails:
  declare only the grains the query context can answer. An empty set of context
  grains also skips.
  Bucket boundaries (calendar alignment, week
  start, time zone) are provider conventions and are not checked. The case
  skips when the `grain` query has a limit, offset or group limit. Fixtures
  that read `request.node.callspec` must tolerate this unparametrized test.
- **Selection identity version** (`test_selection_identity_version`) runs only
  when the view declares `selection_identity_version`. The version must be a
  string, equal on the reloaded view, accepted by
  `validate_selection_version`, and refused with `ValueError` for `None` or any
  other version.

### Opt-in checks

Each of these runs only when the provider supplies its fixture; without it the
check skips with "fixture not supplied". A fixture that is supplied but whose
own dependencies are missing still errors.

| Fixture | Value | Check |
| --- | --- | --- |
| `semantic_capped_values` | `(view, selection, expected_values, cap)`: a view configured with its own page size, transport cap or ceiling of `cap` values, and the whole distinct domain of `selection`, with more than `cap` members. Include `None` when the member has NULL values. | `get_values(selection)` returns exactly that domain, without repeats, or raises `SemanticResultCompletenessError`. Returning `cap` values with no error fails. |
| `semantic_capped_table` | `(view, query, expected, cap)`: a view configured with its own row ceiling of `cap`, a query with explicit order, no offset and either no limit or a limit of at least the expected row count, and an expected table of more than `cap` rows. A provider ceiling is never a limit the caller asked for. | `get_table(query)` returns `expected`, raises `SemanticResultCompletenessError`, or refuses with `SemanticQueryRejectedError(RESULT_LIMIT_EXCEEDED)` before returning rows. A silently cut result fails. |
| `semantic_requirement_cases` | Mapping from a label to `(view, query, code)`: the query selects a member that needs a time range or time dimension it lacks; `code` is `TIME_RANGE_REQUIRED` or `TIME_DIMENSION_REQUIRED`. Back the view with a backend that refuses as the real one does, or fails if a query would execute. | `get_table` refuses with `code`; `get_row_count` refuses with `code` or `UNSUPPORTED_QUERY`. Running the query, or any other refusal, fails. |

The SQLite example supplies all three: a ceiling of three rows over four
categories (it raises `incomplete`), and a running-total metric that refuses
without a time range on `occurred`. The capped checks trust the fixture's
`cap`: they cannot tell whether the view really enforces it, and a provider
that always raises `SemanticResultCompletenessError` passes them. A provider that
always refuses with `RESULT_LIMIT_EXCEEDED` also passes the capped-table check.

The catalog check detects duplicate metric names, duplicate dimension names, metric/dimension name collisions, and unstable selection names, grain support or omission defaults across reloads. It does not make private IDs or display labels into selection keys.
The metadata test changes the source between two string-token generations.
The change fixture must retain every existing metric name and dimension capability/default contract and add at least one member; an empty, shrunken or unchanged second catalog
fails. For views that echo a token, the test checks that the first view never
claims the later generation. Legacy views can report `None`; freshness is still
checked, but token relabeling cannot be verified for those views.

The error lane asserts closed SDK refusal/completeness categories, not HTTP
status codes, host exception types or presentation messages. Fault cases reject
common programming errors (`TypeError`, `AttributeError`, `NameError`,
`AssertionError`, `KeyError`) as well as refusal/completeness exceptions; provider
lanes should additionally assert their backend-specific fault type. If a backend cannot
produce a particular `method:kind` outcome, override `test_error_categories`,
explicitly skip only that case with the backend-specific reason, and delegate
all other cases to `super().test_error_categories(...)`. Repeat both base
`@pytest.mark.parametrize` decorators on the override, with the same method and
kind lists: pytest does not inherit those marks onto an overriding method.
Record such skips as
unverified release-gate coverage, not passing conformance; do not fabricate an
SDK exception just to fill the matrix. The error lane's count cases
check only failure propagation; count values are checked by the row-count check
above. Construction fixtures avoid copying a factory signature or context type.
The host supplies default chronological ordering before calling the provider.
This suite checks the provider obligation to honor explicit ordering before limit
and offset, including the ordered grain case.

The import/schema check starts a fresh Python interpreter with the test import
path. It rejects imports of `superset`, `flask` and `flask_appbuilder`, including
transitive imports through SDK modules that depend on those frameworks, and calls
both no-configuration schema forms with `readiness=UNRESOLVED` and an inert
`ProviderTransport`. Transport requests and common file-opening, DNS and socket
connection operations are blocked. Caught attempts fail too. This is a regression
tripwire, not a sandbox or proof against every possible I/O mechanism (for example,
a native driver). Provider lanes must also replace their own transport/credential
entry points with failures to prove schema generation cannot call them.

The SDK-only examples live in `superset-core/tests/semantic_layers/`: the minimal
`example_provider.py` demonstrates registration and discovery; `conformance_provider.py`
and `test_conformance.py` show an in-memory SQLite backend with controlled failures
and explicit expected answers. SQLite runs in-process, with no server or credentials.
The example counts by running its own table query; it defines no production caching machinery.

Run the examples from the repository root:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=$PWD/superset-core/src python -m pytest -p superset_core.semantic_layers.testing -q -o addopts='' superset-core/tests/semantic_layers/test_conformance.py
```

Passing this suite is a provider-level check, not a claim that a deployed host,
MCP caller, authorization policy, or live warehouse works. Each provider must
supply honest discriminating fixtures and retain its host caller and live-provider
lanes. Provider-lane wiring must use the actual pinned SDK, never copied types.
