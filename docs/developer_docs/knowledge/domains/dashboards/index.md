---
title: Dashboards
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

A dashboard is a `Dashboard` row. Its layout is stored in the `position_json` column, and its filters, colors, and other settings in the `json_metadata` column. The charts it shows are saved charts that it links through the `dashboard_slices` table. The dashboard does not own those charts.

## Pages

| When you change | Read | Main code |
| --- | --- | --- |
| How a dashboard save applies `json_metadata` | [Metadata updates](./metadata-updates.md) | `UpdateDashboardCommand`, `DashboardDAO.set_dash_metadata` |
| Which charts a saved layout links to a dashboard | [Chart membership](./chart-membership.md) | `DashboardDAO.set_dash_metadata` |
| How the API treats `positions` and `position_json` in one request | [Layout precedence](./layout-precedence.md) | `UpdateDashboardCommand.run`, `reconcile_position_json` |
| Layout repair, reserved layout ids, or detached components | [Layout repair](./layout-repair.md) | `superset/dashboards/layout.py`, `removeUnreachableComponents.ts` |
| How the frontend builds dashboard state on load | [Hydration](./hydration.md) | `hydrateDashboard` in `superset-frontend/src/dashboard/actions/hydrate.ts` |
| Native filter or cross-filter scope, or which charts a filter reaches | [Native filter scope](./native-filter-scope.md) | `superset/dashboards/filter_scope.py`, `getFormDataWithExtraFilters` |
| How an import finds, overwrites, or restores a dashboard | [Import identity](./import-identity.md) | `import_dashboard` in `superset/commands/dashboard/importers/v1/utils.py` |

## Related documentation

- [Dashboard performance](/admin-docs/configuration/dashboard-performance) explains what determines how fast a dashboard is.
- [Creating your first dashboard](/user-docs/using-superset/creating-your-first-dashboard) covers dashboards for end users.
- [DAO style guidelines](../../../guidelines/backend/dao-style-guidelines.md) set the conventions for DAOs, which commands and REST endpoints wrap.
