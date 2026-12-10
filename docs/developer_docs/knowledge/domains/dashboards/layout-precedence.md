---
title: Layout writes take positions from the metadata
status: implemented
scope:
  - dashboards
  - dashboard updates
  - position_json
evidence:
  - path: superset/commands/dashboard/update.py
    symbol: UpdateDashboardCommand.run
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.set_dash_metadata
  - path: superset/daos/dashboard.py
    symbol: reconcile_position_json
  - path: superset-frontend/src/dashboard/components/Header/index.tsx
    symbol: overwriteDashboard
  - path: superset-frontend/src/dashboard/actions/dashboardState.ts
    symbol: saveDashboardRequest
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_json_metadata_positions_supersede_raw_position_json
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_null_metadata_positions_reconciles_raw_field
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

The layout of a dashboard is stored in the `position_json` column. `PUT /api/v1/dashboard/<pk>` accepts a layout in two places: `positions` inside `json_metadata`, and a raw `position_json` field. `UpdateDashboardCommand.run` resolves them as follows:

- When `json_metadata` carries a non-null `positions`, `DashboardDAO.set_dash_metadata` writes `position_json` from it and rebuilds chart membership. A raw `position_json` in the same request is superseded, and the command does not reconcile it.
- When `positions` is absent or `null`, `set_dash_metadata` leaves the layout alone. The command passes the raw `position_json` through `reconcile_position_json` before it stores the field. Chart nodes that point to no chart, or to a non-member chart that the caller cannot read, become placeholders.
- A raw `position_json` never changes chart membership. Only `positions` rebuilds it, as [Saving a layout rebuilds dashboard chart membership](./chart-membership.md) describes.

The dashboard frontend sends the layout as `positions`. `overwriteDashboard` in the dashboard header puts the layout in `metadata.positions`, and `saveDashboardRequest` sends that metadata as `json_metadata`.

## Rationale

One column has two inputs, so the command needs a fixed precedence. Reconciling a raw field that `set_dash_metadata` will overwrite costs a membership query and changes nothing, so the command skips it. A `null` `positions` makes `set_dash_metadata` skip the layout entirely. In that case the command must reconcile the raw field itself, or a layout with dangling chart references would be stored as is. Both integration tests named in the evidence check these two branches.

An API client that edits the layout through `position_json` alone gets a repaired layout, but `Dashboard.slices` does not change. A client that adds a chart must send `positions` for the chart to become a member.
