---
title: Dashboard import matches by UUID, then by active slug, and restores in place
status: implemented
supports:
  - docs/developer_docs/knowledge/principles/references-do-not-grant-access.md
  - docs/developer_docs/knowledge/principles/soft-deleted-rows-keep-their-links.md
scope:
  - dashboards
  - dashboard import
  - soft delete
evidence:
  - path: superset/commands/dashboard/importers/v1/utils.py
    symbol: import_dashboard
  - path: superset/commands/importers/v1/utils.py
    symbol: find_existing_for_import
  - path: superset/models/dashboard.py
    symbol: Dashboard._unique_constraints
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_import_slug_collision_requires_overwrite_permission
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_dashboard_import_matches_existing_active_by_slug
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_import_soft_deleted_dashboard_overwrite_restores_in_place
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_import_soft_deleted_dashboard_non_overwrite_raises_for_non_editor
  - path: superset/commands/dashboard/importers/v1/__init__.py
    symbol: ImportDashboardsCommand._import
  - url: https://github.com/apache/superset/pull/42582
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

`import_dashboard` in `superset/commands/dashboard/importers/v1/utils.py` finds the dashboard that a config updates by its UUID, soft-deleted dashboards included, and then by a slug that an active dashboard uses. When the import runs for a request user, it checks that user's access and editorship before it changes the dashboard, whichever way it matched. A soft-deleted match is restored and updated in place, so it keeps its primary key. An import with `overwrite` then replaces the chart links of the dashboard it matched with the charts in the bundle, whether that dashboard was soft-deleted or not (`ImportDashboardsCommand._import`).

## Rationale

The comments in `import_dashboard` explain both steps. The slug step exists because `Dashboard.import_from_dict` matches an existing row on any unique constraint of the model, and `Dashboard._unique_constraints` adds `slug` to them. Before [#42582](https://github.com/apache/superset/pull/42582), a config with a new UUID and a used slug updated that dashboard without the checks that a UUID match goes through. Deleting the match and creating it again would give the dashboard a new primary key and remove its `dashboard_slices`, editor, viewer, and tag rows. Restoring in place avoids that. The docstring of `find_existing_for_import` makes restore in place the pattern for other importers that adopt soft delete.
