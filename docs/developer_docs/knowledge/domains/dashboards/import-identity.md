---
title: Dashboard import matches by UUID, then by active slug, and restores in place
status: implemented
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
    symbol: test_import_soft_deleted_dashboard_overwrite_restores_in_place
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_import_soft_deleted_dashboard_non_overwrite_raises_for_non_editor
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_dashboard_import_matches_existing_active_by_slug
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_import_slug_collision_requires_overwrite_permission
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_import_soft_deleted_dashboard_slug_collision_raises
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

`import_dashboard` in the v1 dashboard importer decides whether a dashboard config creates a dashboard or updates an existing one. It finds the existing dashboard in two steps:

1. It looks up the config's `uuid` with `find_existing_for_import`. That lookup bypasses the soft-delete visibility filter, so it also finds a soft-deleted dashboard.
2. If no dashboard has that UUID and the config has a `slug` that an active dashboard uses, that dashboard is the match. The importer replaces the config's `uuid` with the UUID of the match.

What happens next depends on the match:

- **An active dashboard.** Without `overwrite`, or when the caller lacks `can_write` on `Dashboard`, the importer returns the existing dashboard unchanged. With `overwrite`, it updates the dashboard in place. The caller must be able to access the dashboard and must be one of its editors or an admin. Otherwise the import raises `ForbiddenError`.
- **A soft-deleted dashboard.** The importer restores the dashboard and updates it in place, with or without `overwrite`. The caller needs `can_write`, access to the dashboard, and editorship or the admin role. The import fails if another active dashboard uses the slug that the restored dashboard would have.
- **No match.** The caller needs `can_write` to create the dashboard.

When there is no request user, as in background and example-loader imports, the importer skips the access and editorship checks.

## Rationale

`Dashboard.import_from_dict` matches an existing row on the model's import keys. `Dashboard._unique_constraints` adds `slug` to those keys, although the database enforces a unique slug only among active rows. Without the slug step, a config with a new UUID and an existing slug would update that dashboard without passing the permission checks that a UUID match gets.

Restoring in place, rather than deleting and recreating, keeps the primary key and the rows that point at it: `dashboard_slices`, editors, viewers, and tags. A hard delete would cascade those away. A re-import of a soft-deleted dashboard counts as a restore, so it gets the same editorship check as an explicit overwrite, and a non-editor cannot bring the dashboard back by uploading it again.

The docstring of `find_existing_for_import` names this restore-in-place handling as the pattern for other entity importers that adopt soft delete. Soft delete comes from [SIP-208](https://github.com/apache/superset/issues/39464).
