/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */

import {
  Browser,
  BrowserContext,
  Page,
  TestInfo,
  expect,
  test,
} from '@playwright/test';
import { isFeatureEnabled } from '../featureFlags';
import { expectStatusOneOf, extractIdFromResponse } from './assertions';
import { apiGetDatabase, getDatabaseByName } from './database';
import { apiGetDataset, apiPostDataset, ENDPOINTS } from './dataset';
import { apiPut } from './requests';
import { apiExecuteSql } from './sqllab';

/**
 * Seeding and setup for the partition filter mapping specs.
 *
 * The feature applies only on engines whose spec opts in, and the PostgreSQL
 * examples database the E2E jobs use does not. The dedicated CI step boots the
 * backend with `tests.integration_tests.superset_test_config_partition_mapping`,
 * which opens that gate, and with `SUPERSET_FEATURE_PARTITION_FILTER_MAPPING`.
 * PostgreSQL is used for its native declarative partitions.
 */

export const PARTITION_FILTER_MAPPING_FLAG = 'PARTITION_FILTER_MAPPING';

/** The examples schema; the CI examples database is always PostgreSQL. */
export const EXAMPLES_SCHEMA = 'public';

/** The seeded table's business timestamp and its hourly partition key. */
export const MAPPED_COLUMN = 'event_ts';
export const PARTITION_COLUMN = 'hour_key';

/**
 * The expression the seed uses to fill `hour_key`, as a value transform.
 * `:value` is cast before `extract`: untyped, PostgreSQL cannot pick an
 * `extract` overload for it and fails with AmbiguousFunction.
 */
export const HOURLY_TRANSFORM =
  'CAST(floor(extract(epoch from CAST(:value AS TIMESTAMP)) / 3600) * 3600 AS BIGINT)';

const SEED_START_MS = Date.UTC(2026, 2, 1);
const SEED_HOURS = 48;
const HOUR_SECONDS = 3600;
/** On the hour, off the boundary, and the last second of the hour. */
const SEED_OFFSETS_SECONDS = [0, 47 * 60 + 23, 3599];
/** Rows a dynamic-partition insert parks in the default partition. */
const NULL_KEY_ROWS: Array<[number, string]> = [
  [1001, '2026-03-01 10:15:00'],
  [1002, '2026-03-02 05:30:00'],
];

/**
 * One seeded day, as a chart time range. It covers 24 hours of three rows
 * each, plus the first NULL-key row, which only survives if the mirror admits
 * the NULL partition.
 */
export const SEEDED_DAY = {
  timeRange: '2026-03-01T00:00:00 : 2026-03-02T00:00:00',
  rowCount: 24 * SEED_OFFSETS_SECONDS.length + 1,
  /** The hour keys the time range's bounds map to. */
  firstHourKey: Date.UTC(2026, 2, 1) / 1000,
  lastHourKey: Date.UTC(2026, 2, 2) / 1000,
} as const;

/** `YYYY-MM-DD HH:MM:SS` in UTC, the way the seed writes `event_ts`. */
function sqlTimestamp(epochSeconds: number): string {
  return new Date(epochSeconds * 1000)
    .toISOString()
    .replace('T', ' ')
    .slice(0, 19);
}

/**
 * Statements creating `tableName` as a table range-partitioned by the hour on
 * `hour_key`, with a default partition, and filling it.
 */
function partitionedTableStatements(tableName: string): string[] {
  const startSeconds = SEED_START_MS / 1000;
  const statements = [
    `CREATE TABLE ${tableName} (
      id integer NOT NULL,
      ${MAPPED_COLUMN} timestamp,
      ${PARTITION_COLUMN} bigint
    ) PARTITION BY RANGE (${PARTITION_COLUMN})`,
  ];
  for (let hour = 0; hour < SEED_HOURS; hour += 1) {
    const lower = startSeconds + hour * HOUR_SECONDS;
    statements.push(
      `CREATE TABLE ${tableName}_h${String(hour).padStart(2, '0')} ` +
        `PARTITION OF ${tableName} FOR VALUES FROM (${lower}) TO (${lower + HOUR_SECONDS})`,
    );
  }
  statements.push(
    `CREATE TABLE ${tableName}_default PARTITION OF ${tableName} DEFAULT`,
  );

  const rows: string[] = [];
  let id = 1;
  for (let hour = 0; hour < SEED_HOURS; hour += 1) {
    const hourKey = startSeconds + hour * HOUR_SECONDS;
    for (const offset of SEED_OFFSETS_SECONDS) {
      rows.push(`(${id}, '${sqlTimestamp(hourKey + offset)}', ${hourKey})`);
      id += 1;
    }
  }
  for (const [rowId, timestamp] of NULL_KEY_ROWS) {
    rows.push(`(${rowId}, '${timestamp}', NULL)`);
  }
  statements.push(`INSERT INTO ${tableName} VALUES ${rows.join(', ')}`);
  return statements;
}

/** A table name unique to this run and worker. */
export function uniqueTableName(prefix: string, testInfo: TestInfo): string {
  return `${prefix}_${Date.now()}_${testInfo.workerIndex}`;
}

/** The examples database id, failing loudly when the examples never loaded. */
export async function getExamplesDatabaseId(page: Page): Promise<number> {
  const examplesDb = await getDatabaseByName(page, 'examples');
  if (!examplesDb) {
    throw new Error(
      'Examples database not found. Ensure "superset load_examples" has run.',
    );
  }
  return examplesDb.id;
}

/**
 * Whether the dedicated CI step requires the feature. That step sets it, so a
 * backend that came up without the flag or the engine opt-in fails instead of
 * shipping an empty run.
 */
const partitionMappingRequired = (): boolean =>
  process.env.PLAYWRIGHT_REQUIRE_PARTITION_FILTER_MAPPING?.toLowerCase() ===
  'true';

/**
 * Skip unless the flag is on and the examples engine supports the feature, or
 * fail when the run requires it. Must run before any seeding.
 *
 * The flag alone is not enough: on an engine that does not opt in, the editor
 * hides the mapping settings and nothing is mirrored, so these journeys could
 * only fail.
 */
export async function requireOrSkipPartitionFilterMapping(
  page: Page,
): Promise<void> {
  await page.goto('chart/list/');
  const flagOn = await isFeatureEnabled(page, PARTITION_FILTER_MAPPING_FLAG);
  let engineSupports = false;
  if (flagOn) {
    const response = await apiGetDatabase(
      page,
      await getExamplesDatabaseId(page),
    );
    const { result } = await response.json();
    engineSupports = Boolean(
      result?.engine_information?.supports_partition_filter_mapping,
    );
  }

  if (partitionMappingRequired()) {
    expect(
      flagOn,
      'PLAYWRIGHT_REQUIRE_PARTITION_FILTER_MAPPING is set, but PARTITION_FILTER_MAPPING is disabled on the backend',
    ).toBe(true);
    expect(
      engineSupports,
      'PLAYWRIGHT_REQUIRE_PARTITION_FILTER_MAPPING is set, but the examples engine does not support partition filter mapping; boot the backend with superset_test_config_partition_mapping',
    ).toBe(true);
    return;
  }
  test.skip(
    !flagOn,
    `${PARTITION_FILTER_MAPPING_FLAG} is disabled on this instance, so its UI is not rendered.`,
  );
  test.skip(
    !engineSupports,
    'The examples engine does not support partition filter mapping on this instance.',
  );
}

/**
 * A logged-in context for `beforeAll`/`afterAll`, which cannot use the
 * test-scoped `page`. Reuses the global-setup session and the project baseURL.
 */
export function createAuthedContext(
  browser: Browser,
  testInfo: TestInfo,
): Promise<BrowserContext> {
  return browser.newContext({
    storageState: 'playwright/.auth/user.json',
    baseURL: testInfo.project.use.baseURL,
  });
}

/**
 * The error SQL Lab answers when two of a fresh server process's first
 * executions race Celery's lazy task binding: `Task.bind` marks the task bound
 * before it creates `request_stack`, so a concurrent first call reaches
 * `push_request` with no stack. It fails before the task body runs, so the
 * statement never reached the database and is safe to send again. The specs
 * seed in parallel workers against a server booted just for them, which is
 * exactly that window; retrying once keeps the race out of their signal.
 */
const UNBOUND_TASK_RACE = "'NoneType' object has no attribute 'push'";

async function executeSeedStatement(
  page: Page,
  databaseId: number,
  statement: string,
) {
  const execute = () =>
    apiExecuteSql(page, databaseId, statement, EXAMPLES_SCHEMA, {
      failOnStatusCode: false,
    });
  const response = await execute();
  if (!response.ok() && (await response.text()).includes(UNBOUND_TASK_RACE)) {
    return execute();
  }
  return response;
}

/** Create and fill the hourly partitioned table in the examples database. */
export async function seedPartitionedTable(
  page: Page,
  databaseId: number,
  tableName: string,
): Promise<void> {
  for (const statement of partitionedTableStatements(tableName)) {
    const response = await executeSeedStatement(page, databaseId, statement);
    if (!response.ok()) {
      throw new Error(
        `Seeding ${tableName} failed (${response.status()}): ${await response.text()}`,
      );
    }
  }
}

/** Drop the seeded table; its partitions go with it. Never throws. */
export async function dropPartitionedTable(
  page: Page,
  databaseId: number,
  tableName: string,
): Promise<void> {
  await apiExecuteSql(
    page,
    databaseId,
    `DROP TABLE IF EXISTS ${tableName}`,
    EXAMPLES_SCHEMA,
    { failOnStatusCode: false },
  ).catch(error => {
    // eslint-disable-next-line no-console
    console.warn(`[partition mapping] Failed to drop ${tableName}:`, error);
  });
}

/** Register a physical dataset over the seeded table and return its id. */
export async function createPartitionedDataset(
  page: Page,
  databaseId: number,
  tableName: string,
): Promise<number> {
  const response = await apiPostDataset(page, {
    database: databaseId,
    catalog: null,
    schema: EXAMPLES_SCHEMA,
    table_name: tableName,
  });
  expectStatusOneOf(response, [200, 201]);
  return extractIdFromResponse(response);
}

export interface PartitionFilterMappingSummary {
  active?: boolean;
  evaluable?: boolean | null;
  is_monotonic?: boolean;
  mapped_column?: string | null;
  partition_column?: string | null;
}

interface DatasetColumn {
  id: number;
  column_name: string;
}

/** The dataset's mapping summary, as Explore and the filter config read it. */
export async function apiGetPartitionMappingSummary(
  page: Page,
  datasetId: number,
): Promise<PartitionFilterMappingSummary | null> {
  const response = await apiGetDataset(page, datasetId);
  const { result } = await response.json();
  return result.partition_filter_mapping ?? null;
}

/**
 * Map `event_ts` onto `hour_key` through the API, with the order-preserving
 * hourly transform. Every column is sent back by id: the column list in a PUT
 * is the full set, and a column left out would be deleted.
 */
export async function apiSetHourlyPartitionMapping(
  page: Page,
  datasetId: number,
): Promise<void> {
  const response = await apiGetDataset(page, datasetId);
  const { result } = await response.json();
  const columns = (result.columns as DatasetColumn[]).map(column =>
    column.column_name === MAPPED_COLUMN
      ? {
          id: column.id,
          column_name: column.column_name,
          partition_value_transform: HOURLY_TRANSFORM,
          partition_transform_is_monotonic: true,
        }
      : { id: column.id, column_name: column.column_name },
  );
  const update = await apiPut(page, `${ENDPOINTS.DATASET}${datasetId}`, {
    partition_column: PARTITION_COLUMN,
    columns,
  });
  expectStatusOneOf(update, [200]);
}
