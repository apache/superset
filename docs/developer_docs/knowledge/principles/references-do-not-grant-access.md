---
title: Saving a reference does not grant access to its target
status: under-discussion
discussion: https://lists.apache.org/thread.html/17lvxp54qxqmgbtt05fb8r29v7ttrmsn
scope:
  - dashboards
evidence:
  - path: superset/security/manager.py
    symbol: SupersetSecurityManager.has_promiscuous_dashboard_access
  - path: superset/daos/dashboard.py
    symbol: _unreadable_new_chart_ids
  - path: superset/daos/dashboard.py
    symbol: _raise_for_unreadable_new_filter_targets
  - path: superset/commands/dashboard/importers/v1/utils.py
    symbol: import_dashboard
  - path: superset/commands/chart/importers/v1/utils.py
    symbol: _ensure_can_read_existing_chart
  - path: tests/unit_tests/subjects/test_promiscuous_dashboard_access.py
    symbol: test_carrying_charts_or_filter_targets_onto_a_dashboard_takes_access
  - path: tests/unit_tests/charts/commands/importers/v1/import_test.py
    symbol: test_import_existing_chart_reuse_requires_read_access
  - url: https://github.com/apache/superset/pull/45538
  - url: https://github.com/apache/superset/pull/45800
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

Saving a reference to another object does not give anyone access to that object. A save accepts a new reference only when the caller already has the access that the reference would give.

## Rationale

References can carry access. With the `ENABLE_VIEWERS` feature flag and `VIEWER_PROMISCUOUS_MODE` on, a listed viewer of a published dashboard can read the data of the dashboard's charts and of its native filter targets. If a save could add any reference, a user who can edit a dashboard could attach a chart or a dataset they cannot read, and every viewer of the dashboard could then read its data. Before [#45538](https://github.com/apache/superset/pull/45538), the server did not check the charts that a layout added.

The same holds when the reference points at an object that the save would change. An import config that names an existing dashboard by its slug refers to that dashboard. Before [#42582](https://github.com/apache/superset/pull/42582), such a config updated the dashboard without the overwrite checks that a UUID match goes through.

## Where the code upholds it

- [Chart membership](../domains/dashboards/chart-membership.md): a layout save links a new chart only when the caller can read it. Since [#45800](https://github.com/apache/superset/pull/45800), the save stores the tile of an unreadable chart like the tile of a missing one, so it does not reveal that the chart exists.
- [Import identity](../domains/dashboards/import-identity.md): an import that matches a dashboard by slug goes through the same checks as one that matches by UUID.
- `_raise_for_unreadable_new_filter_targets` in `superset/daos/dashboard.py` refuses a native filter that newly targets a dataset the caller cannot read.
- A chart import that reuses an existing chart requires the caller to be able to read it (`_ensure_can_read_existing_chart`).

Known exceptions:

- A reference the object already has is kept without a new check. A save keeps a member chart, or a filter target the dashboard already had, even when the caller can no longer read it. This way a save never drops a reference it did not add.
- Imports that run without a request user, such as background and example-loader imports, skip the access and editorship checks.
