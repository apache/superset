---
title: Layout repair runs on load and on save
status: implemented
supports:
  - docs/developer_docs/knowledge/principles/stored-layout-is-untrusted.md
scope:
  - dashboards
  - dashboard layout
  - position_json
evidence:
  - path: superset/dashboards/layout.py
    symbol: remove_unreachable_components
  - path: superset/dashboards/layout.py
    symbol: RESERVED_IDS
  - path: superset/daos/dashboard.py
    symbol: _repair_dangling_chart_nodes
  - path: superset/daos/dashboard.py
    symbol: _is_empty_chart_slot
  - path: superset-frontend/src/dashboard/util/removeUnreachableComponents.ts
    symbol: RESERVED_IDS
  - path: superset-frontend/src/dashboard/actions/hydrate.ts
    symbol: hydrateDashboard
  - path: tests/unit_tests/dashboards/layout_test.py
    symbol: test_detached_grid_of_a_tabbed_dashboard_is_kept
  - path: tests/unit_tests/dashboards/layout_test.py
    symbol: test_detached_subtree_with_a_cycle_is_removed
  - path: superset-frontend/src/dashboard/util/removeUnreachableComponents.test.ts
  - url: https://github.com/apache/superset/pull/44303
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

The frontend repairs a dashboard layout on load: `hydrateDashboard` passes the stored layout through `removeUnreachableComponents` before it builds any dashboard state from it, so the rest of the dashboard page reads only the repaired layout. The comment above that call says why. The backend repairs it when a save goes through `DashboardDAO.set_dash_metadata` or `reconcile_position_json`: both call `_repair_dangling_chart_nodes`, which calls `repair_position`, a wrapper around `remove_unreachable_components`. Both implementations apply these rules:

- A component that cannot be reached from `ROOT_ID` is removed.
- The reserved ids `ROOT_ID`, `GRID_ID`, and `HEADER_ID` are never removed. A detached reserved id keeps its entry with no children. A dashboard with top-level tabs keeps an empty, detached `GRID_ID`.
- A detached chart, markdown component, or header is reattached rather than dropped. It goes into the deepest `GRID` or `TAB` in its stored `parents` that is still reachable. A reachable row or column in `parents` does not count. Without such a container, it goes into the first component under `ROOT_ID`, or into that component's first tab when it holds tabs. A detached chart that also appears in a reachable position is not added twice.
- Entries that are not components, such as `DASHBOARD_VERSION_KEY`, are kept. The frontend lists that key in its `RESERVED_IDS`. The backend skips every entry that is not a dict.

The two differ on a detached `CHART` without a usable `chartId`. The frontend reattaches one whose `chartId` is `null`, because it tests only for `undefined`, and drops one whose `meta` has no `chartId`. `remove_unreachable_components` drops both. On save, `_repair_dangling_chart_nodes` first turns a `CHART` whose `meta` has a `null` or missing `chartId` into the missing-chart placeholder, a `MARKDOWN` node, and the repair then reattaches the placeholder.

## Rationale

Superset renders only what hangs off `ROOT_ID`, so a detached component is invisible. It still stays in `position_json`, where code that walks every entry can find it. A detached subtree that holds a cycle crashed the filter scope modal with "Maximum call stack size exceeded" ([#44303](https://github.com/apache/superset/pull/44303)). The frontend repair handles a stored layout that still holds a detached subtree. The backend repair keeps a dashboard update from storing one.

Reattaching keeps what a detached component owns. A chart keeps its layout id, its `chart_configuration` entry, and its dashboard membership. Markdown and header text exist only in `position_json`, so dropping them would lose the text.

The two implementations must stay in step. The comment on the backend `RESERVED_IDS` says it mirrors the frontend set. `layout_test.py` and `removeUnreachableComponents.test.ts` cover most of the same cases. Only `layout_test.py` tests how reattached components wrap into rows by width and a child id that has no entry, and neither file tests a `CHART` whose `chartId` is `null`. A change to the rules in one file needs the same change in the other.
