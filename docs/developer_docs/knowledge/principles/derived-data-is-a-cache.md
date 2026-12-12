---
title: Stored derived data is a cache, and readers recompute it
status: under-discussion
discussion: https://lists.apache.org/thread.html/17lvxp54qxqmgbtt05fb8r29v7ttrmsn
scope:
  - dashboards
evidence:
  - path: superset/dashboards/filter_scope.py
    symbol: derive_json_metadata
  - path: superset-frontend/src/dashboard/util/calculateScopes.ts
    symbol: calculateScopes
  - path: superset/charts/data/dashboard_filter_context.py
    symbol: _is_filter_in_scope_for_chart
  - path: superset/commands/dashboard/importers/v1/utils.py
    symbol: update_id_refs
  - path: superset-frontend/src/dashboard/actions/dashboardState.ts
    symbol: applyDashboardLabelsColorOnLoad
  - path: tests/unit_tests/dashboards/filter_scope_test.py
    symbol: test_stale_charts_in_scope_is_replaced
  - path: tests/unit_tests/charts/test_dashboard_filter_context.py
    symbol: test_filter_in_scope_ignores_stale_charts_in_scope
  - path: tests/unit_tests/dashboards/commands/importers/v1/utils_test.py
    symbol: test_update_id_refs_remaps_charts_in_scope
  - path: superset/commands/dashboard/export.py
    symbol: ExportDashboardsCommand._file_content
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.set_dash_metadata
  - url: https://github.com/apache/superset/pull/43252
  - url: https://github.com/apache/superset/pull/41214
  - url: https://github.com/apache/superset/pull/40140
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

When a stored value can be computed from other stored data, that other data is the source of truth. The stored value is a cache. Code that needs the value computes it from the source instead of reading the cache.

## Rationale

A cache is correct only when it is written. It goes stale when its source changes without a save that rewrites it, for example when charts are added or removed, or when a dashboard is imported or loaded as an example. Code that trusted a stale cache gave wrong results:

- `GET /api/v1/dashboard/<id_or_slug>` returned native filter scopes that named charts the dashboard did not contain ([#43252](https://github.com/apache/superset/pull/43252)).
- The chart data API with `filters_dashboard_id` left out filters that applied to the chart ([#41214](https://github.com/apache/superset/pull/41214)).
- An imported dashboard applied filters to the wrong charts, because the cache kept the chart ids of the source environment ([#40140](https://github.com/apache/superset/pull/40140)).

## Where the code upholds it

- [Native filter scope](../domains/dashboards/native-filter-scope.md) describes the chart lists cached next to each filter scope, and the readers that compute them again.
- The chart data API decides whether a dashboard filter applies to a chart from the filter's scope, not from its cached chart list (`_is_filter_in_scope_for_chart` in `superset/charts/data/dashboard_filter_context.py`).

Known exceptions:

- The dashboard keeps the stored label color map. On load, `applyDashboardLabelsColorOnLoad` applies the stored `map_label_colors` while the color scheme is still valid, so colors stay the same across reloads. It computes a new map only when the stored one is missing or the scheme is no longer valid.
- A dashboard export reads the `meta.uuid` stored on each chart node of the layout (`ExportDashboardsCommand._file_content`). A save through `DashboardDAO.set_dash_metadata` rewrites that value from the node's `chartId`, but the export does not look it up again.
