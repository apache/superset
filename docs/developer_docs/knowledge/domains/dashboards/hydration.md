---
title: One HYDRATE_DASHBOARD action builds the dashboard state
status: implemented
scope:
  - dashboards
  - dashboard frontend state
  - redux
evidence:
  - path: superset-frontend/src/dashboard/actions/hydrate.ts
    symbol: hydrateDashboard
  - path: superset-frontend/src/dashboard/actions/hydrate.ts
    symbol: HYDRATE_DASHBOARD
  - path: superset-frontend/src/dashboard/reducers/undoableDashboardLayout.ts
    symbol: undoableReducer
  - path: superset-frontend/src/components/Chart/chartReducer.ts
  - path: superset-frontend/src/views/store.ts
  - path: superset-frontend/src/dashboard/reducers/undoableDashboardLayout.test.ts
  - path: superset-frontend/src/dashboard/actions/hydrate.test.ts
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

`hydrateDashboard` turns the dashboard and chart API responses into Redux state and dispatches the result as one `HYDRATE_DASHBOARD` action. The action payload carries these root slices of the store in `superset-frontend/src/views/store.ts`: `sliceEntities`, `charts`, `dashboardInfo`, `dataMask`, `dashboardFilters`, `nativeFilters`, `dashboardState`, and `dashboardLayout`. The reducer of each slice handles the action.

While it builds the payload, `hydrateDashboard` does three things that later code relies on:

- It repairs the stored layout before the rest of `hydrateDashboard` reads it, as [Layout repair runs on load and on save](./layout-repair.md) describes.
- It merges the native filters and the chart customizations from `json_metadata` into one list for the `nativeFilters` slice. Code that walks that slice sees both kinds.
- It computes the permission flags in `dashboardInfo`. `dash_edit_perm` and `dash_save_perm` come from the dashboard and the user, and `dash_share_perm` and `dash_export_perm` come from the user's roles.

The layout reducer clears its undo history on every `HYDRATE_DASHBOARD`. The `charts` slice is shared with Explore: its reducer replaces the whole slice on `HYDRATE_DASHBOARD` and on `HYDRATE_EXPLORE`.

## Rationale

Hydration sets the baseline for the dashboard being opened. It is not a user edit, so it must not be undoable. Clearing the history in the reducer, rather than in a later dispatch from the page component, makes the undo control start disabled. It also keeps a layout from a previously edited dashboard out of the undo stack after navigation. `undoableDashboardLayout.test.ts` checks both.

Because the `charts` reducer serves both pages, a change to how it handles hydration changes Explore too.
