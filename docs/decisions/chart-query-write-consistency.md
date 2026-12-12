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

## Context

A chart's settings and saved query context describe one visualization. Updates
can validate a chart, then race a save that changes its datasource or query
definition. SQLAlchemy writes only dirty attributes, so an explicitly supplied
value equal to the loaded value can be omitted from the eventual UPDATE. That
can combine settings from one request with a saved query from another.

## Decision

- Updates supplying a datasource or query context acquire a conditional write
  fence after validation. The fence compares the loaded datasource identity;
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
nor infer a caller's intended omitted fields. The fence does not replace access
checks or the caller's responsibility to send a matching complete definition.

## Implementation and regression coverage

- [Chart update command](../../superset/commands/chart/update.py)
- [Datasource and same-datasource pairing races](../../tests/integration_tests/charts/update_datasource_tests.py)
- [Concurrent save and version consistency](../../tests/integration_tests/versioning/concurrent_save_tests.py)
- [Chart command validation and clearing rules](../../tests/unit_tests/commands/chart/update_test.py)
