---
title: Saving a layout rebuilds dashboard chart membership
status: implemented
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
    symbol: _repair_dangling_chart_nodes
  - path: superset/security/manager.py
    symbol: SupersetSecurityManager.raise_for_access
  - path: superset/security/manager.py
    symbol: SupersetSecurityManager.has_promiscuous_dashboard_access
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.copy_dashboard
  - path: superset/daos/dashboard.py
    symbol: _raise_for_unreadable_copy_content
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_unreadable_chart_saves_like_a_missing_one
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_preserves_soft_deleted_members
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_preserves_archived_member_missing_from_layout
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_copy_dashboard_layout_chart_access
  - url: https://github.com/apache/superset/issues/39464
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

A dashboard's charts are the rows of the `dashboard_slices` table. When `DashboardDAO.set_dash_metadata` receives `positions`, it rebuilds that membership from the `CHART` nodes of the layout:

- A live member that the layout no longer contains stops being a member.
- A chart that the layout adds becomes a member only if it is already a member, the caller is an admin, or the caller can read it (`security_manager.can_access_chart`). When a copy duplicates charts, the new clones also count as allowed.
- When the layout adds a chart that is neither a member nor a new clone of the copy being saved, and the caller cannot read that chart, the chart stays unlinked and its tile is saved as the missing-chart placeholder, exactly like the tile of a chart that does not exist.
- A soft-deleted member stays a member, even when the layout omits it.

`DashboardDAO.copy_dashboard` refuses a copy whose layout carries a live source chart that the caller cannot read.

## Rationale

Membership can grant data access. With `VIEWER_PROMISCUOUS_MODE` and the `ENABLE_VIEWERS` flag on, a listed viewer of a published dashboard gets the dashboard's data. A layout must therefore not attach a chart that the caller cannot read. Saving its tile like a missing chart keeps the save from revealing that the chart exists.

Soft delete, from [SIP-208](https://github.com/apache/superset/issues/39464), leaves the junction rows in place, so restoring a chart puts it back on its dashboards.
