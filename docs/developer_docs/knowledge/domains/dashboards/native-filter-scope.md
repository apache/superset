---
title: A native filter's scope is authoritative and its chart lists are derived
status: implemented
supports:
  - docs/developer_docs/knowledge/principles/derived-data-is-a-cache.md
scope:
  - dashboards
  - native filters
  - cross-filters
  - filter scope
evidence:
  - path: superset/dashboards/filter_scope.py
    symbol: derive_json_metadata
  - path: superset/dashboards/filter_scope.py
    symbol: get_chart_ids_in_scope
  - path: superset/dashboards/filter_scope.py
    symbol: _derive_cross_filter_scopes
  - path: superset/dashboards/api.py
    symbol: DashboardRestApi.get
  - path: superset-frontend/src/dashboard/components/DashboardBuilder/DashboardContainer.tsx
  - path: superset-frontend/src/dashboard/util/calculateScopes.ts
  - path: superset/commands/dashboard/importers/v1/utils.py
    symbol: update_id_refs
  - path: superset/commands/dashboard/export.py
    symbol: _stabilize_chart_ids
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO._remap_filter_scopes
  - path: tests/unit_tests/dashboards/filter_scope_test.py
    symbol: test_stale_charts_in_scope_is_replaced
  - path: tests/unit_tests/dashboards/filter_scope_test.py
    symbol: test_derive_json_metadata_round_trip
  - url: https://github.com/apache/superset/pull/43252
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

## Statement

Each filter in `json_metadata.native_filter_configuration` has a `scope` with a `rootPath` of layout components and a list of `excluded` chart ids. That `scope`, read against the layout, is the authoritative scope. The `chartsInScope` and `tabsInScope` fields on a native filter are caches derived from that filter's scope. The `chartsInScope` lists in `chart_configuration` and `global_chart_configuration` are caches too, each derived from its own cross-filter scope: the global list from `global_chart_configuration.scope`, and each chart's list from its `crossFilters.scope`, or from the global list when it has none. The caches are written when a dashboard is saved. Import, export, and a copy that duplicates charts carry the caches over with their chart ids translated, and none of them derives the caches again from the layout.

The dashboard page and `GET /api/v1/dashboard/<id_or_slug>` compute the chart lists instead of trusting the stored caches. `DashboardContainer` runs `calculateScopes` against the live layout and writes the result to the `nativeFilters` slice. The API passes `json_metadata` through `derive_json_metadata` in `superset/dashboards/filter_scope.py`.

## Rationale

The caches go stale when charts are added or removed, and when a dashboard is seeded, exported, or imported. Code that reads `chartsInScope` straight from the stored `json_metadata` can get a stale list. Before [#43252](https://github.com/apache/superset/pull/43252), the API served the stored lists and returned chart ids that the dashboard did not contain. The module docstring of `superset/dashboards/filter_scope.py` gives the same reason.
