---
title: A native filter's scope is authoritative and its chart lists are derived
status: implemented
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
  - path: superset/dashboards/api.py
    symbol: DashboardRestApi.get
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.update_native_filters_config
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.get_native_filter_configuration
  - path: superset-frontend/src/dashboard/components/DashboardBuilder/DashboardContainer.tsx
  - path: superset-frontend/src/dashboard/util/calculateScopes.ts
  - path: superset-frontend/src/dashboard/util/activeAllDashboardFilters.ts
    symbol: getAllActiveFilters
  - path: superset-frontend/src/dashboard/util/charts/getFormDataWithExtraFilters.ts
    symbol: getFormDataWithExtraFilters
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

Each filter in `json_metadata.native_filter_configuration` has a `scope` with a `rootPath` of layout components and a list of `excluded` chart ids. A scope can also carry `selectedLayers`. A layer selection targets its deck.gl multi-layer chart directly and overrides `rootPath` and `excluded` for that chart. That `scope`, read against the layout, is the authoritative scope. The `chartsInScope` and `tabsInScope` fields on the filter, and the `chartsInScope` lists in `chart_configuration` and `global_chart_configuration`, are caches derived from it. The caches are written when a dashboard is saved. Import, export, and a copy that duplicates charts carry the caches over with their chart ids translated, and none of them derives the caches again from the layout. Dividers in the list have no scope, and the client and the server give them empty chart lists.

The dashboard client and three server paths compute the chart lists instead of trusting the stored caches:

- The client recomputes them. `DashboardContainer` runs `calculateScopes` against the live layout whenever the layout, the chart ids, or the filters change, and writes the result to the `nativeFilters` slice. `getAllActiveFilters` reads each filter's `chartsInScope` from that slice. For a cross-filter it reads the list from `chart_configuration`, and with neither it uses every chart. `getFormDataWithExtraFilters` adds a filter's data mask to the `extra_form_data` of a chart only when the chart is in that list.
- The server derives them in three places. `GET /api/v1/dashboard/<id_or_slug>` passes `json_metadata` through `derive_json_metadata`. `DashboardDAO.get_native_filter_configuration` derives the scopes before it reads them. `DashboardDAO.update_native_filters_config` applies the request's `modified`, `deleted`, and `reordered` lists to the stored configuration and stores the result without deriving it. It returns derived scopes.

`superset/dashboards/filter_scope.py` holds the server rules. Its module docstring says that they mirror the client helpers `calculateScopes`, `getChartIdsInFilterScope`, `findTabsWithChartsInScope`, and `getCrossFiltersConfiguration`.

## Rationale

The caches go stale when charts are added or removed, and when a dashboard is seeded, exported, or imported. A stale cache names charts that the dashboard no longer contains. Before the server derived them, the JSON metadata panel and `GET /api/v1/dashboard/<id_or_slug>` disagreed on a dashboard that nobody had ever saved. Deriving on read makes the API return what the client computes, and integrations that read `native_filter_configuration` do not receive chart ids that are missing from the dashboard.

Code that reads `chartsInScope` straight from the stored `json_metadata` can see such ids. A change to the scoping rules has to be made in `filter_scope.py` and in the client helpers, or the API and the dashboard will disagree again.
