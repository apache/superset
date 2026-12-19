---
title: Saving a layout rebuilds dashboard chart membership
status: implemented
supports:
  - docs/developer_docs/knowledge/principles/references-do-not-grant-access.md
  - docs/developer_docs/knowledge/principles/soft-deleted-rows-keep-their-links.md
scope:
  - dashboards
  - dashboard updates
  - chart membership
evidence:
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.set_dash_metadata
  - path: superset/daos/dashboard.py
    symbol: _unreadable_new_chart_ids
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.copy_dashboard
  - path: superset/security/manager.py
    symbol: SupersetSecurityManager.has_promiscuous_dashboard_access
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_unreadable_chart_saves_like_a_missing_one
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_preserves_soft_deleted_members
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_preserves_archived_member_missing_from_layout
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_copy_dashboard_layout_chart_access
  - path: superset/daos/dashboard.py
    symbol: _raise_for_unreadable_copy_charts
  - path: superset/daos/dashboard.py
    symbol: _raise_for_unreadable_copy_content
  - url: https://github.com/apache/superset/pull/45538
  - url: https://github.com/apache/superset/pull/45800
  - url: https://github.com/apache/superset/pull/45543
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

A dashboard's charts are its rows in the `dashboard_slices` table. When a save sends the layout as `positions`, `DashboardDAO.set_dash_metadata` in `superset/daos/dashboard.py` rebuilds those rows from the layout. It links a chart that the layout adds only if the caller can read it, and it keeps a soft-deleted member linked even when the layout leaves it out. `DashboardDAO.copy_dashboard` refuses a copy that would carry a chart of the source dashboard that the caller cannot read.

## Rationale

The comments next to the code give the reason for each rule: the docstring of `_unreadable_new_chart_ids`, the comments in `set_dash_metadata` on unreadable charts and on soft-deleted members, and for a copy the docstrings of `_raise_for_unreadable_copy_charts` and `_raise_for_unreadable_copy_content`. What no single file shows is what membership controls. With `VIEWER_PROMISCUOUS_MODE` and the `ENABLE_VIEWERS` feature flag on, `SupersetSecurityManager.has_promiscuous_dashboard_access` gives a listed viewer of a published dashboard the data of its member charts. Before [#45538](https://github.com/apache/superset/pull/45538), a layout could add any chart to a dashboard. Since [#45800](https://github.com/apache/superset/pull/45800), the save stores the tile of an unreadable chart like the tile of a missing one, so it does not reveal that the chart exists.

Soft delete keeps a chart's `dashboard_slices` rows so that a restore puts the chart back on its dashboards. A save that read the members without the soft-deleted ones failed on those rows until [#45543](https://github.com/apache/superset/pull/45543).
