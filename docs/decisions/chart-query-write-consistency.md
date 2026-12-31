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

# Chart query-definition writes

Introduced in [PR #47314](https://github.com/apache/superset/pull/47314).
The query-context basis fence follows up
[PR #47778](https://github.com/apache/superset/pull/47778).

## Context

A chart's settings and saved query context describe one visualization. Updates
can validate a chart, then race a save that changes its datasource or query
definition. SQLAlchemy writes only dirty attributes, so an explicitly supplied
value equal to the loaded value can be omitted from the eventual UPDATE. That
can combine settings from one request with a saved query from another.

## Decision

- Updates supplying a datasource or query context acquire a conditional write
  fence after validation. The fence compares the loaded datasource identity
  (and, for a query-context backfill, the empty stored query context);
  a mismatch uses the existing reload-and-retry error. The command owns the
  transaction and retains the fence through its ORM write and commit.
- The fence is a Core no-op UPDATE. It acquires a write lock on SQLite as well
  as PostgreSQL and MySQL. Columns with update defaults are pinned to themselves
  so the fence does not itself create an audit edit or history entry.
- Explicitly assign and mark each supplied `params`, `viz_type` and
  `query_context` as modified. When a request supplies all three, all three
  persist together even if some equal their initially loaded values. A
  concurrent same-datasource definition change does not reject the request;
  the requested values take precedence in write order.
- Preserve partial-update semantics: do not fill omitted settings from the
  stale loaded object. A datasource repoint without a replacement context is
  the deliberate exception: clear the old context so it cannot target the old
  datasource. Unrelated concurrent field changes remain intact.
- A caller that builds a query context from a chart it loaded earlier may send
  `query_context_basis_changed_on`, the chart's `changed_on` at load time. The
  fence then also compares `changed_on`, and a mismatch is refused with the
  same reload-and-retry error (HTTP 422). Explore's background backfill sends
  it, so a context built before a same-datasource change, such as a version
  restore that cleared the saved context, cannot land after that change and
  store the replaced query again. The value is a precondition only, never
  written, and a backfill carrying it still counts as a query-context-only
  update. Callers that omit it keep the fence without `changed_on`.
- Concurrent backfills refuse each other: storing one moves `changed_on`, so
  when two sessions open the same chart without a saved context, the second
  save gets the 422. That is expected, so the refusal has its own exception,
  carries `"reason": "query_context_basis_changed"` in the response, and is
  logged at info rather than error.
- A query-context-only update fills in a missing query context; replacing a
  stored one needs editorship like any other edit. Such a backfill also fences
  on the stored `query_context` still being the empty value it was validated
  against, with or without a basis, so it cannot replace a context saved in
  the meantime. Losing that race is reported like a stale basis.
- Retain the stronger expected-basis fence for callers that prepared a chart
  update from a certified snapshot. It runs before normal validation and
  refreshes the locked row, including under MySQL REPEATABLE READ.

## Trade-offs and limits

A row lock alone does not make SQLAlchemy write unchanged requested values;
marking fields modified alone does not keep the validated datasource stable.
Both are needed. The lock lives until the command transaction ends and can make
concurrent updates wait.

The command preserves the values supplied by a request. It does not validate
that arbitrary partial settings and query contexts are analytically equivalent,
nor infer a caller's intended omitted fields.

The basis fence uses `changed_on`, so any later save refuses a pending backfill,
not only a query change; the backfill is best-effort and runs again the next
time the chart opens without a saved context. Two saves within the database's
timestamp resolution (whole seconds on MySQL `DATETIME`) are not told apart by
`changed_on`; a backfill is still refused if the other save stored a query
context, through its empty-context precondition. The fence does not replace access
checks or the caller's responsibility to send a matching complete definition.

## Implementation and regression coverage

- [Chart update command](../../superset/commands/chart/update.py)
- [Datasource and same-datasource pairing races](../../tests/integration_tests/charts/update_datasource_tests.py)
- [Concurrent save and version consistency](../../tests/integration_tests/versioning/concurrent_save_tests.py)
- [Chart command validation and clearing rules](../../tests/unit_tests/commands/chart/update_test.py)
- [Version restore and stale background query-context saves](../../tests/unit_tests/versioning/test_restore_query_context.py)
- [Explore background backfill](../../superset-frontend/src/explore/components/ExploreChartPanel/index.tsx)
