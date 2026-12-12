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

## Behavior notes

| When you change | Read | Supports | Main code |
| --- | --- | --- | --- |
| Which charts a saved layout links to a dashboard | [Chart membership](./chart-membership.md) | [References](../../principles/references-do-not-grant-access.md), [soft delete](../../principles/soft-deleted-rows-keep-their-links.md) | `DashboardDAO.set_dash_metadata` |
| Layout repair, reserved layout ids, or detached components | [Layout repair](./layout-repair.md) | [Stored layout](../../principles/stored-layout-is-untrusted.md) | `superset/dashboards/layout.py`, `removeUnreachableComponents.ts` |
| Native filter or cross-filter scope, or the chart lists derived from it | [Native filter scope](./native-filter-scope.md) | [Derived data](../../principles/derived-data-is-a-cache.md) | `superset/dashboards/filter_scope.py`, `calculateScopes` |
| How an import finds, overwrites, or restores a dashboard | [Import identity](./import-identity.md) | [References](../../principles/references-do-not-grant-access.md), [soft delete](../../principles/soft-deleted-rows-keep-their-links.md) | `import_dashboard` in `superset/commands/dashboard/importers/v1/utils.py` |

How a dashboard save applies `json_metadata`, and which of `positions` and `position_json` it uses, has no behavior note. The reasons are in comments in `UpdateDashboardCommand.run` and `DashboardDAO.set_dash_metadata`, and the [partial updates](../../principles/partial-updates.md) principle points to them.

## Related documentation

- [Dashboard performance](/admin-docs/configuration/dashboard-performance) explains what determines how fast a dashboard is.
- [Creating your first dashboard](/user-docs/using-superset/creating-your-first-dashboard) covers dashboards for end users.
- [DAO style guidelines](../../../guidelines/backend/dao-style-guidelines.md) set the conventions for DAOs, which commands and REST endpoints wrap.
