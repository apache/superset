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

- Both merge paths acquire a row write lock and refresh clean metadata before
  reading the keys they will merge. The caller owns commit or rollback, which
  releases the lock. Taking a lock without refreshing the identity-map value
  does not prevent a stale merge.
- A Core no-op UPDATE acquires the write lock on PostgreSQL, MySQL and SQLite.
  Pin columns with update defaults to themselves so the fence changes neither
  audit fields nor version history. A missing or soft-deleted row is refused.
- The refresh uses a locking read so MySQL REPEATABLE READ reads the committed
  metadata after waiting, rather than its earlier snapshot. Version validity
  ordering still requires the application's READ COMMITTED default.
- Preserve pending metadata already owned by the transaction, including
  copy/create seeding and repeated merges. Unsaved dashboards need no row lock.
- Compare externally managed dashboards' authoritative colors against the
  locked metadata. Refresh the committed audit timestamp before an unmarked
  sync captures it for restoration.

## Trade-offs and limits

Concurrent writes to different keys survive; explicit writes to the same key
follow write order. A normal dashboard property save retains its existing
behavior of clearing derived color mappings. The extra write and locking read
serialize these merges and hold the lock until the caller's transaction ends.

This change covers dashboard property saves and color synchronization. Native
filter updates and chart customizations have separate merge paths. The existing
unmarked color-sync command restores audit time in a second transaction; the
lock here does not span that later transaction.

## Implementation and regression coverage

- [Dashboard DAO](../../superset/daos/dashboard.py) and
  [dashboard update commands](../../superset/commands/dashboard/update.py)
- [Stale-reader unit regressions](../../tests/unit_tests/dashboards/dao_tests.py)
  cover color/color and both color/save orders, authoritative-color validation
  and a vanished row.
- [Database concurrency regressions](../../tests/integration_tests/versioning/concurrent_save_tests.py)
  observe real PostgreSQL/MySQL lock waits, retained keys, version contents,
  audit preservation and MySQL's repeatable-read current read.
