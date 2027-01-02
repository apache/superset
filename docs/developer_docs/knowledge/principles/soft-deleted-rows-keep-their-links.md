---
title: A soft-deleted row keeps its identity and its links
status: under-discussion
discussion: https://lists.apache.org/thread.html/17lvxp54qxqmgbtt05fb8r29v7ttrmsn
scope:
  - dashboards
evidence:
  - path: superset/daos/base.py
    symbol: BaseDAO.soft_delete
  - path: superset/models/helpers.py
    symbol: SoftDeleteMixin.soft_delete
  - path: superset/daos/dashboard.py
    symbol: DashboardDAO.set_dash_metadata
  - path: superset/commands/importers/v1/utils.py
    symbol: find_existing_for_import
  - path: superset/commands/importers/v1/utils.py
    symbol: clear_soft_deleted_for_import
  - path: tests/integration_tests/dashboards/api_tests.py
    symbol: TestDashboardApi.test_update_dashboard_keeps_archived_chart_slot
  - path: tests/unit_tests/dao/dashboard_test.py
    symbol: test_set_dash_metadata_preserves_soft_deleted_members
  - path: tests/unit_tests/dashboards/commands/importers/v1/import_test.py
    symbol: test_import_soft_deleted_dashboard_overwrite_restores_in_place
  - path: tests/unit_tests/charts/commands/importers/v1/import_test.py
    symbol: test_import_soft_deleted_chart_overwrite_restores_in_place
  - path: tests/unit_tests/datasets/commands/importers/v1/import_test.py
    symbol: test_import_soft_deleted_dataset_overwrite_restores_in_place
  - path: superset/commands/deletion_retention/purge_cascade.py
  - path: superset/tasks/deletion_retention.py
    symbol: purge_soft_deleted
  - path: superset/cli/deletion_retention.py
    symbol: force_purge
  - path: superset/commands/dashboard/importers/v1/__init__.py
    symbol: ImportDashboardsCommand._import
  - url: https://github.com/apache/superset/issues/39464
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

A soft-deleted row keeps its primary key and every row that points to it. When it is restored, it comes back with the same links it had before it was deleted.

## Rationale

Soft delete exists so that a delete can be undone ([SIP-208](https://github.com/apache/superset/issues/39464)). SIP-208 keeps a soft-deleted chart's `dashboard_slices` rows, so a restored chart reappears on its dashboards. Code that drops a link while the row is hidden, or that replaces the row instead of restoring it, makes part of the delete permanent.

Code that reads relationships through the ORM does not see soft-deleted rows, so code that rewrites a relationship can get their links wrong. A dashboard save compared its new chart list with a stored list that hid archived charts. Every save of a dashboard that held an archived chart then failed, until [#45543](https://github.com/apache/superset/pull/45543) made the save read the stored links with archived charts included.

## Where the code upholds it

- While the `SOFT_DELETE` feature flag is on, deleting a chart, dashboard, or dataset through its DAO only sets `deleted_at` on the row (`BaseDAO.soft_delete`). It deletes nothing else.
- [Chart membership](../domains/dashboards/chart-membership.md): a layout save keeps a soft-deleted member chart linked, even when the layout leaves it out.
- [Import identity](../domains/dashboards/import-identity.md): importing a soft-deleted dashboard again restores it in place. The chart and dataset importers do the same, as the docstring of `find_existing_for_import` asks.

Known exceptions:

- Soft delete keeps a row for a limited time. The scheduled task `purge_soft_deleted` hard-deletes soft-deleted dashboards, charts, and datasets once they have been deleted for longer than the retention window, 30 days by default, and the `force-purge` command of the `superset deletion-retention` CLI group purges one at once. The purge also deletes their link rows, including the `dashboard_slices` row that ties a purged chart to a live dashboard. The module docstring of `superset/commands/deletion_retention/purge_cascade.py` lists what it removes.
- An import with `overwrite` that restores a soft-deleted dashboard replaces its chart links with the charts in the bundle, as it does for any dashboard it matches. See [Import identity](../domains/dashboards/import-identity.md).
- `clear_soft_deleted_for_import` hard-deletes a soft-deleted match so that an import can create the row again. The docstring of `find_existing_for_import` calls it an escape hatch for importers that cannot restore in place. No importer calls it.

SIP-208 still describes importers that hard-delete a soft-deleted match. The importers no longer do that: they restore the row in place.
