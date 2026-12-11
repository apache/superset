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
  - path: superset-frontend/src/dashboard/actions/hydrate.ts
    symbol: hydrateDashboard
  - path: superset-frontend/src/dashboard/util/crossFilters.ts
    symbol: getCrossFiltersConfiguration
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
  - path: tests/unit_tests/dashboards/filter_scope_test.py
    symbol: test_chart_configuration_drops_charts_not_on_the_dashboard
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

A native filter's `scope`, read against the layout, is authoritative. The `chartsInScope` and `tabsInScope` lists stored next to it are caches written when the dashboard is saved, and so are the `chartsInScope` lists of the cross-filters in `chart_configuration` and `global_chart_configuration`. The module docstring of `superset/dashboards/filter_scope.py` describes these caches. `_derive_cross_filter_scopes` and `test_chart_configuration_drops_charts_not_on_the_dashboard` show which scope each cross-filter list comes from.

The dashboard page and `GET /api/v1/dashboard/<id_or_slug>` compute the lists from the layout instead of trusting the stored ones. On the page, `DashboardContainer` computes the native filter lists with `calculateScopes`, and `hydrateDashboard` computes the cross-filter lists with `getCrossFiltersConfiguration`. The API passes `json_metadata` through `derive_json_metadata`. Import, export, and a copy that duplicates charts carry the stored caches over with their chart ids translated, and none of them derives the caches again from the layout.

## Rationale

The caches go stale when charts are added or removed, and when a dashboard is seeded, exported, or imported. Code that reads `chartsInScope` straight from the stored `json_metadata` can get a stale list. Before [#43252](https://github.com/apache/superset/pull/43252), the API served the stored lists and returned chart ids that the dashboard did not contain. The module docstring of `superset/dashboards/filter_scope.py` gives the same reason.
