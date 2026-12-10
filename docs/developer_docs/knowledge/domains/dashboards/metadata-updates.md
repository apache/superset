---
title: Dashboard metadata updates merge into the stored metadata
status: implemented
scope:
  - dashboards
  - dashboard updates
  - json_metadata
evidence:
  - path: superset/dashboards/api.py
    symbol: DashboardRestApi.put
  - path: superset/commands/dashboard/update.py
    symbol: UpdateDashboardCommand.run
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.set_dash_metadata
  - path: superset/daos/dashboard.py
    symbol: _SET_DASH_METADATA_SPECIAL_KEYS
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_preserves_unsent_json_metadata_fields
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_persists_metadata_fields_without_dedicated_handling
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_preserves_refresh_frequency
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

`PUT /api/v1/dashboard/<pk>` runs `UpdateDashboardCommand`. The command applies `tags` through `update_tags` and every other field except `json_metadata` through `DashboardDAO.update`. It then passes the parsed `json_metadata` to `DashboardDAO.set_dash_metadata`, which starts from the stored metadata and merges the incoming keys into it. A key that the request omits keeps its stored value.

Keys in `_SET_DASH_METADATA_SPECIAL_KEYS` skip that merge and have their own rules:

- `refresh_frequency`, `color_scheme`, `label_colors`, `expanded_slices`, and `cross_filters_enabled` keep their stored value when the request omits them. A dashboard that has never had one of them gets a default.
- `shared_label_colors`, `map_label_colors`, and `color_scheme_domain` reset to empty values when the request omits them.
- `color_namespace` is removed when the request omits it or sends `null`.
- `filter_scopes` is rebuilt when the request sends `positions` and `filter_scopes` together. Otherwise the stored value is removed.
- `default_filters` is rebuilt from the request when the request sends `positions`. It keeps only entries for charts that the request's layout contains. The key holds a JSON-encoded string, so a request that sends `positions` without `default_filters` stores `"{}"`. Without `positions`, the stored value stays.
- `positions` is never stored in the metadata. It replaces `position_json`, as [Layout writes take positions from the metadata](./layout-precedence.md) describes.

Three other endpoints change parts of the metadata through their own commands: `PUT /api/v1/dashboard/<pk>/filters`, `PUT /api/v1/dashboard/<pk>/chart_customizations`, and `PUT /api/v1/dashboard/<pk>/colors`. This page does not cover them.

## Rationale

If `json_metadata` went through the generic attribute update, the stored metadata would be overwritten before `set_dash_metadata` reads it. The merge would then have nothing to merge against, and every omitted key would reset. The comment in `UpdateDashboardCommand.run` records this, and `test_update_dashboard_preserves_unsent_json_metadata_fields` checks it.

The generic merge keeps keys that have no dedicated handling, such as `show_chart_timestamps` and `stagger_refresh`, when someone edits them in the JSON metadata editor. Keeping a stored value for the defaulted keys stops a save from wiping a `refresh_frequency` that was set in that editor.

The three label color keys reset on purpose. The frontend derives them from `color_scheme` and `label_colors`, and the dashboard properties modal never sends them. If they were kept, a color scheme change would leave stale label colors in place.

A key added to `_SET_DASH_METADATA_SPECIAL_KEYS` no longer reaches the stored metadata through the merge. It needs its own handling in `set_dash_metadata`, or the request value is dropped.
