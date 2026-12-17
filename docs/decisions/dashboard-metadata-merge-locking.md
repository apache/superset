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

# Dashboard metadata merge locking

## Context

Dashboard saves and background color synchronization merge keys into the same
JSON metadata column. A request can read a dashboard before another request
commits, then replace the column using stale metadata and erase the other
request's changes.

The write fence follows the conditional-write approach in
[chart update concurrency handling](https://github.com/apache/superset/pull/47314).

## Decision

- Dashboard saves, color syncs and MCP `update_dashboard` acquire a row write lock
  and refresh clean metadata before
  reading the keys they will merge. The caller owns commit or rollback, which
  releases the lock. Taking a lock without refreshing the identity-map value
  does not prevent a stale merge.
- With `AUTO_REFRESH_POLICY` enabled, a dashboard PUT with metadata or an
  MCP update with metadata overrides locks before validation. The policy
  check and the old value for change logging must see the same saved row
  as the merge. The merge retains its own lock for other callers. A
  validation failure rolls back the transaction and releases the lock.
- A Core no-op UPDATE acquires the write lock on PostgreSQL, MySQL and SQLite.
  Pin columns with update defaults to themselves so the fence changes neither
  audit fields nor version history. A missing or soft-deleted row is refused.
- The refresh uses a locking read so MySQL REPEATABLE READ reads the committed
  metadata after waiting, rather than its earlier snapshot. Version validity
  ordering still requires the application's READ COMMITTED default.
- Preserve pending metadata already owned by the transaction, including
  copy/create seeding and repeated merges. Unsaved dashboards need no row lock.
- Compare externally managed dashboards' authoritative colors against the
  locked metadata and refreshed management flag. Color validation takes the
  lock once; the merge reuses that transaction. Unmarked syncs pin the refreshed
  audit timestamp in the metadata update, preserving it in the same commit.

## Trade-offs and limits

Concurrent writes to different keys survive; explicit writes to the same key
follow write order. A normal dashboard property save retains its existing
behavior of clearing derived color mappings. The extra write and locking read
serialize these merges and hold the lock until the caller's transaction ends.

This change covers dashboard property saves, color synchronization and MCP
`update_dashboard` metadata merges. Native filter updates, chart customizations,
MCP chart-removal metadata cleanup and dashboard restore have separate write
paths. The MCP externally managed check still precedes the metadata lock; its
concurrent governance-change window is outside this change.

## Implementation and regression coverage

- [Dashboard DAO](../../superset/daos/dashboard.py) and
  [dashboard update commands](../../superset/commands/dashboard/update.py)
- [Stale-reader unit regressions](../../tests/unit_tests/dashboards/dao_tests.py)
  cover color/color, both color/save orders and MCP metadata merges,
  authoritative-color validation, and hard-deleted or archived rows.
- [Database concurrency regressions](../../tests/integration_tests/versioning/concurrent_save_tests.py)
  observe real PostgreSQL/MySQL lock waits, retained keys, version contents,
  audit preservation (including overlapping unmarked syncs) and MySQL's
  repeatable-read current read.
