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
    symbol: test_copy_dashboard_layout_chart_access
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

A dashboard's charts are the rows of the `dashboard_slices` table, exposed as `Dashboard.slices`. When `DashboardDAO.set_dash_metadata` receives `positions`, it rebuilds that membership from the `CHART` nodes of the layout:

- A live member that the layout no longer contains stops being a member.
- A chart that the layout adds becomes a member only if it is already a member, the caller is an admin, or the caller can read it (`security_manager.can_access_chart`). When a copy duplicates charts, the new clones also count as allowed. Source charts get no such exemption. `DashboardDAO.copy_dashboard` refuses a copy that would carry a source chart the caller cannot read.
- When the layout adds a chart that is neither a member nor a new clone of the copy being saved, and the caller cannot read that chart, the chart stays unlinked and its tile becomes the missing-chart placeholder. The tile is saved exactly like a tile for a chart that does not exist. A member chart that the layout still contains keeps its tile and its membership even when the caller cannot read it.
- A soft-deleted member stays a member, even when the layout omits it. The rebuild reads and assigns membership with the soft-delete visibility filter turned off.

## Rationale

Membership grants data access. With `VIEWER_PROMISCUOUS_MODE` and the `ENABLE_VIEWERS` flag on, a listed viewer of a published dashboard gets the dashboard's data. An embedded guest user gets it with `EMBEDDED_SUPERSET` on. In both cases `SupersetSecurityManager.raise_for_access` allows a chart's datasource for a dashboard request when the chart is in `dashboard.slices`. A layout must therefore not attach a chart that the caller cannot read. Saving that tile like a missing chart also keeps the save from revealing that the chart exists. A copy belongs to the caller and keeps its charts after the caller loses access to the source, so the copy checks its source charts instead of trusting the source's membership.

Soft delete leaves the junction rows in place, so restoring a chart puts it back on its dashboards. If the rebuild ran with the visibility filter on, it would drop the soft-deleted member and delete its `dashboard_slices` row. The code comment in `set_dash_metadata` calls this the restore-reattach contract. The rebuild also reads the stored membership from the association table, because a baseline without the soft-deleted member makes the session insert a junction row that already exists.

Soft delete for dashboards, charts, and datasets comes from [SIP-208](https://github.com/apache/superset/issues/39464).
