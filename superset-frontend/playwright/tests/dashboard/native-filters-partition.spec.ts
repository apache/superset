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

/**
 * A new native filter on a partition-mapped dataset starts with a time range,
 * once a chart run has confirmed the mapping, so listing its values does not
 * read every partition.
 *
 * When the default applies (verdict, ordering, temporal column) is covered by
 * the `partitionedTimeRange` unit tests; this spec covers the journey: the
 * confirmation a real chart run records on the backend reaches the filter
 * config modal. It needs the `PARTITION_FILTER_MAPPING` flag and an examples
 * engine opted into the feature (see `helpers/api/partitionMapping.ts`), and
 * skips itself otherwise.
 */

import { testWithAssets as test, expect } from '../../helpers/fixtures';
import { waitForPost } from '../../helpers/api/intercepts';
import {
  MAPPED_COLUMN,
  SEEDED_DAY,
  apiGetPartitionMappingSummary,
  apiSetHourlyPartitionMapping,
  createAuthedContext,
  createPartitionedDataset,
  dropPartitionedTable,
  getExamplesDatabaseId,
  requireOrSkipPartitionFilterMapping,
  seedPartitionedTable,
  uniqueTableName,
} from '../../helpers/api/partitionMapping';
import { DashboardFilterBar } from '../../components/dashboard';
import { DashboardPage } from '../../pages/DashboardPage';
import { TIMEOUT } from '../../utils/constants';
import { createDashboardWithCharts } from './dashboard-test-helpers';

let databaseId: number | undefined;
let tableName: string | undefined;

test.beforeAll(async ({ browser }, testInfo) => {
  test.setTimeout(TIMEOUT.SLOW_TEST * 2);
  const context = await createAuthedContext(browser, testInfo);
  try {
    const page = await context.newPage();
    await requireOrSkipPartitionFilterMapping(page);
    databaseId = await getExamplesDatabaseId(page);
    tableName = uniqueTableName('pfm_e2e_filter', testInfo);
    await seedPartitionedTable(page, databaseId, tableName);
  } finally {
    await context.close();
  }
});

test.afterAll(async ({ browser }, testInfo) => {
  if (databaseId === undefined || tableName === undefined) {
    return;
  }
  const context = await createAuthedContext(browser, testInfo);
  try {
    await dropPartitionedTable(await context.newPage(), databaseId, tableName);
  } finally {
    await context.close();
  }
});

test('new filter on a mapped dataset starts at Last week once a chart run confirms the mapping', async ({
  page,
  testAssets,
}) => {
  test.setTimeout(TIMEOUT.SLOW_TEST * 2);
  if (databaseId === undefined || tableName === undefined) {
    throw new Error('beforeAll did not seed the partitioned table');
  }

  const datasetId = await createPartitionedDataset(page, databaseId, tableName);
  testAssets.trackDataset(datasetId);
  await apiSetHourlyPartitionMapping(page, datasetId);

  // Saved but not yet confirmed: nothing has run the transform on the engine.
  expect(await apiGetPartitionMappingSummary(page, datasetId)).toMatchObject({
    active: true,
    is_monotonic: true,
    mapped_column: MAPPED_COLUMN,
    evaluable: null,
  });

  const { dashboardId } = await createDashboardWithCharts(
    page,
    testAssets,
    test.info(),
    {
      datasetId,
      chartNamePrefix: 'pfm_e2e_filter',
      chartSpecs: [
        {
          viz_type: 'big_number_total',
          params: {
            metric: {
              expressionType: 'SQL',
              sqlExpression: 'COUNT(*)',
              label: 'row_count',
            },
            adhoc_filters: [
              {
                clause: 'WHERE',
                expressionType: 'SIMPLE',
                subject: MAPPED_COLUMN,
                operator: 'TEMPORAL_RANGE',
                comparator: SEEDED_DAY.timeRange,
              },
            ],
          },
        },
      ],
    },
  );

  // The dashboard's chart run is what confirms the mapping.
  const dashboard = new DashboardPage(page);
  const chartData = waitForPost(page, 'api/v1/chart/data', {
    pathMatch: true,
  });
  await dashboard.gotoById(dashboardId);
  await dashboard.waitForLoad();
  expect((await chartData).status()).toBe(200);
  await expect
    .poll(
      async () =>
        (await apiGetPartitionMappingSummary(page, datasetId))?.evaluable,
      { timeout: TIMEOUT.API_RESPONSE },
    )
    .toBe(true);

  // The dashboard has no filters yet, so its filter bar starts collapsed. A
  // new filter's dataset defaults to the dashboard's only dataset, the mapped
  // one.
  const filterBar = new DashboardFilterBar(page);
  await filterBar.expand();
  const configModal = await filterBar.openNativeFiltersConfigModal();
  await configModal.addFilter();

  await expect(configModal.partitionedTimeRangeDefaultNotice).toBeVisible({
    timeout: TIMEOUT.API_RESPONSE,
  });
  await expect(configModal.preFilterCheckbox).toBeChecked();
  await expect(configModal.preFilterTimeRange).toContainText('Last week');
});
