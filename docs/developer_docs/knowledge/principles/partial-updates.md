---
title: A partial update keeps what the caller did not send
status: under-discussion
discussion: https://lists.apache.org/thread.html/17lvxp54qxqmgbtt05fb8r29v7ttrmsn
scope:
  - dashboards
evidence:
  - path: superset/commands/dashboard/update.py
    symbol: UpdateDashboardCommand.run
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.set_dash_metadata
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.update_colors_config
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.update_native_filters_config
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_preserves_unsent_json_metadata_fields
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_persists_metadata_fields_without_dedicated_handling
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_json_metadata_positions_supersede_raw_position_json
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_null_metadata_positions_reconciles_raw_field
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_preserves_refresh_frequency
  - path: tests/unit_tests/commands/dashboard/update_test.py
    symbol: test_native_filters_command_deactivates_filters_dropped_by_reorder
  - path: superset/commands/dashboard/update.py
    symbol: UpdateDashboardCommand.process_native_filter_diff
  - url: https://github.com/apache/superset/issues/42116
  - url: https://github.com/apache/superset/pull/42142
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

A request that updates part of a stored object leaves everything it did not send as it was stored. Leaving a field or a key out of a request does not reset it or delete it.

## Rationale

A request does not always carry the whole object. The dashboard page resends the whole dashboard on every save, but a script that calls the REST API can send only the keys it changes, and a client with a bug can drop one. If a save reset what it did not receive, it would silently undo an earlier edit. In [#42116](https://github.com/apache/superset/issues/42116), a `refresh_frequency` set in the JSON metadata editor went back to 0 on save. The properties modal dropped the key, and the backend reset a missing key to its default. [#42142](https://github.com/apache/superset/pull/42142) fixed the modal and changed `set_dash_metadata` to keep a key that the request leaves out.

## Where the code upholds it

No behavior note covers this principle. The reasons are already in code comments next to the code:

- `UpdateDashboardCommand.run` in `superset/commands/dashboard/update.py` keeps `json_metadata` out of the generic attribute update. The comment above that line says why.
- `DashboardDAO.set_dash_metadata` in `superset/daos/dashboard.py` merges the incoming metadata keys into the stored metadata. It also keeps the stored value of keys such as `refresh_frequency` when the request omits them. The comments there cite #42142 and #42116.
- A request that sends no layout leaves the stored layout alone. When a request sends the layout both as `positions` in `json_metadata` and as `position_json`, `positions` wins. The comment above the precedence check in `UpdateDashboardCommand.run` explains it.
- `PUT /api/v1/dashboard/<pk>/colors` changes only the color keys the request sends (`DashboardDAO.update_colors_config`).

Known exceptions:

- `set_dash_metadata` resets `shared_label_colors`, `map_label_colors`, and `color_scheme_domain` when a request omits them. The frontend derives them from the color scheme, and the comment above them says why they must not be kept.
- `set_dash_metadata` removes `color_namespace` when a request omits it. It rebuilds `default_filters` from the request whenever the request sends `positions`, and removes `filter_scopes` unless the request sends it together with `positions`.
- When a request sends `json_metadata` without `native_filter_configuration`, the stored filters stay, but `UpdateDashboardCommand.process_native_filter_diff` counts all of them as deleted. It deactivates every report on the dashboard that uses one of them and sends a notice by email.
- `PUT /api/v1/dashboard/<pk>/filters` and `PUT /api/v1/dashboard/<pk>/chart_customizations` accept a `reordered` list. When that list is not empty, an existing filter or customization that it leaves out is dropped. A comment in `UpdateDashboardNativeFiltersCommand.run` notes this for filters.
