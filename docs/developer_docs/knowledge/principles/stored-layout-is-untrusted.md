---
title: A stored layout is repaired, never trusted
status: under-discussion
discussion: https://lists.apache.org/thread.html/17lvxp54qxqmgbtt05fb8r29v7ttrmsn
scope:
  - dashboards
evidence:
  - path: superset/dashboards/layout.py
    symbol: remove_unreachable_components
  - path: superset-frontend/src/dashboard/util/removeUnreachableComponents.ts
  - path: superset/daos/dashboard.py
    symbol: _repair_dangling_chart_nodes
  - path: superset/models/dashboard.py
    symbol: Dashboard.tabs
  - path: superset/dashboards/filter_scope.py
    symbol: get_chart_ids_in_scope
  - path: superset/charts/data/dashboard_filter_context.py
    symbol: _is_filter_in_scope_for_chart
  - path: superset/commands/dashboard/create.py
    symbol: CreateDashboardCommand.run
  - path: superset/mcp_service/dashboard/layout_validation.py
    symbol: rebuild_parent_chains
  - path: tests/unit_tests/models/dashboard_test.py
    symbol: test_tabs_skips_children_missing_from_the_layout
  - path: superset/mcp_service/dashboard/layout_validation.py
    symbol: validate_dashboard_layout
  - path: superset/dashboards/filter_scope.py
    symbol: build_chart_layout_items
  - path: superset/versioning/diff.py
    symbol: _layout_parent_id
  - url: https://github.com/apache/superset/pull/44303
  - url: https://github.com/apache/superset/pull/39355
  - url: https://github.com/apache/superset/pull/43575
  - url: https://github.com/apache/superset/pull/44028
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

A stored dashboard layout may be malformed. Code that reads it repairs it first or copes with any shape. Code that writes it repairs it, or rejects it, before storing it.

## Rationale

The REST API does not validate a layout's structure, and the dashboard editor is not its only writer: imports and API clients write layouts too. Code that assumed a well-formed layout has broken dashboards:

- A component dropped into one of its own descendants left a detached cycle. The filter scope modal then failed with "Maximum call stack size exceeded". [#39355](https://github.com/apache/superset/pull/39355) guarded the traversal, and [#44303](https://github.com/apache/superset/pull/44303) prevented the drop and repaired stored layouts.
- A `children` entry with no matching node made every later update of the dashboard fail with a 500 ([#43575](https://github.com/apache/superset/pull/43575)).
- A chart hard-deleted while it was on a dashboard left a tile that pointed at nothing and gained `uuid: null` on every save ([#44028](https://github.com/apache/superset/pull/44028)).

## Where the code upholds it

- [Layout repair](../domains/dashboards/layout-repair.md) describes the repair that the frontend runs on load and the backend runs on save, and where the rules the two implementations share are stated.
- `Dashboard.tabs` skips nodes it cannot read instead of failing ([#43575](https://github.com/apache/superset/pull/43575)).
- The MCP tools that change a layout check its structure with `validate_dashboard_layout` and refuse a malformed one.

Known exceptions:

- Some write paths store a layout as they receive it, without the backend repair. Two of them are `POST /api/v1/dashboard/` with a raw `position_json` and no `positions` in `json_metadata`, and a dashboard import. The frontend still repairs the layout when the dashboard opens.
- Some backend readers take each chart's stored `parents` chain as it is. Among them are the filter scope derivation in `superset/dashboards/filter_scope.py`, the scope check of the chart data API in `superset/charts/data/dashboard_filter_context.py`, and the move detection of the version diff in `superset/versioning/diff.py`. The docstring of `rebuild_parent_chains` in the MCP layout validation describes what a truncated chain does to the derived scope lists.
- The filter scope derivation and the scope check of the chart data API also read a chart node's `meta` without checking that it is an object.
