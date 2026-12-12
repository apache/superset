---
title: Glossary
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

Terms that the knowledge pages use, with the code names behind them. When a task uses one of the ambiguous terms, find out which meaning it has before you change code.

## Canvas

Ambiguous. It can mean either of these:

- A canvas: a row of the `Canvas` model in the `canvases` table, behind the `CANVAS` feature flag. The comment on that flag calls it the next generation of dashboards. A canvas places widgets, not saved charts, and keeps its layout, its widget placements, and its filter scopes in its own `definition` column. It has no `position_json`, no `json_metadata`, and no `dashboard_slices` rows, so the dashboard pages do not describe it.
- The HTML `<canvas>` element that the ECharts chart plugins draw into.

## Chart

Ambiguous. It can mean any of these:

- A saved chart: a row of the `Slice` model in the `slices` table.
- A chart on a dashboard: a `CHART` node in the layout whose `meta.chartId` names a saved chart.
- A member chart: a saved chart that a dashboard links through the `dashboard_slices` table. See [chart membership](./domains/dashboards/chart-membership.md).

## Chart customization

An entry in `json_metadata.chart_customization_config`. The dashboard frontend keeps chart customizations in the `nativeFilters` Redux slice, next to the native filters: `hydrateDashboard` merges the two lists.

## Cross-filter

A filter that a chart on a dashboard emits. Its data mask is keyed by the id of the emitting chart. Its scope lives in `chart_configuration` and `global_chart_configuration` in `json_metadata`. See [native filter scope](./domains/dashboards/native-filter-scope.md).

## Dashboard state

Ambiguous. It can mean any of these:

- The `dashboardState` Redux slice, which holds UI state such as `editMode`.
- All the Redux slices that `HYDRATE_DASHBOARD` fills.
- The stored dashboard: the `position_json` and `json_metadata` columns.

## Data mask

The value that a native filter or a cross-filter holds, typed `DataMask`. It has three fields: `extraFormData`, `filterState`, and `ownState`. The `dataMask` Redux slice keys masks by native filter id, by chart customization id, or, for a cross-filter, by chart id. `getFormDataWithExtraFilters` merges the `extraFormData` of the masks in scope into a chart's `extra_form_data`.

## Filter

Ambiguous. On a dashboard it means a native filter or a cross-filter. The two have different scope fields, as [native filter scope](./domains/dashboards/native-filter-scope.md) describes.

## Hydration

Building the dashboard's Redux state from the API responses when a dashboard opens. `hydrateDashboard` does it in one `HYDRATE_DASHBOARD` action, after it repairs the stored layout. See [layout repair](./domains/dashboards/layout-repair.md).

## `json_metadata`

The JSON column on `Dashboard` that holds settings with no column of their own, such as native filters, chart customizations, cross-filter configuration, colors, and the refresh frequency. A save merges the keys it sends into the stored value. See [partial updates](./principles/partial-updates.md).

## Layout

The tree of components that places charts and other content on a dashboard. Components are keyed by id and hang off `ROOT_ID`. Their types include `GRID`, `HEADER`, `ROW`, `COLUMN`, `TABS`, `TAB`, `CHART`, `MARKDOWN`, and `DIVIDER`. The layout has three names:

- `position_json` is the stored column.
- `positions` is the same tree sent inside `json_metadata` on a save. When a save sends both, `positions` wins. See [partial updates](./principles/partial-updates.md).
- `dashboardLayout` is the Redux slice.

## Missing-chart placeholder

A `MARKDOWN` node that a save puts in place of a `CHART` node whose chart does not exist, or whose chart is not a member of the dashboard and cannot be read by the caller. See [chart membership](./domains/dashboards/chart-membership.md).

## Native filter

An entry in `json_metadata.native_filter_configuration`, shown in the dashboard filter bar. See [native filter scope](./domains/dashboards/native-filter-scope.md).

## Scope

Ambiguous. For a native filter, `scope` is authoritative. It holds `rootPath`, `excluded`, and optional `selectedLayers`. `chartsInScope` and `tabsInScope` are lists derived from it and the layout. See [native filter scope](./domains/dashboards/native-filter-scope.md).

## Soft-deleted

A row whose `deleted_at` is set. While the `SOFT_DELETE` feature flag is on, a visibility filter hides it from ORM queries until it is restored. Code comments also call a soft-deleted chart "archived". See [chart membership](./domains/dashboards/chart-membership.md) and [import identity](./domains/dashboards/import-identity.md).
