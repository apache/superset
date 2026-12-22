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
 * The dataset owner's partition filter mapping journey, end to end against a
 * real PostgreSQL partitioned table: configure the mapping in the dataset
 * editor, see the engine confirm the transform, save, and find the mirrored
 * partition predicate in a chart's query.
 *
 * The operator, type and engine-gate matrix is covered by the unit and
 * PostgreSQL integration tests; this spec covers only the journey through the
 * real UI. It needs the `PARTITION_FILTER_MAPPING` flag and an examples engine
 * opted into the feature (see `helpers/api/partitionMapping.ts`), and skips
 * itself otherwise.
 */

import { testWithAssets as test, expect } from '../../helpers/fixtures';
import { apiPostChart } from '../../helpers/api/chart';
import {
  expectStatusOneOf,
  extractIdFromResponse,
} from '../../helpers/api/assertions';
import { ENDPOINTS } from '../../helpers/api/dataset';
import { waitForPost, waitForPut } from '../../helpers/api/intercepts';
import {
  HOURLY_TRANSFORM,
  MAPPED_COLUMN,
  PARTITION_COLUMN,
  SEEDED_DAY,
  apiGetPartitionMappingSummary,
  createAuthedContext,
  createPartitionedDataset,
  dropPartitionedTable,
  getExamplesDatabaseId,
  requireOrSkipPartitionFilterMapping,
  seedPartitionedTable,
  uniqueTableName,
} from '../../helpers/api/partitionMapping';
import { ConfirmDialog, EditDatasetModal } from '../../components/modals';
import { DatasetListPage } from '../../pages/DatasetListPage';
import { ExplorePage } from '../../pages/ExplorePage';
import { TIMEOUT } from '../../utils/constants';

let databaseId: number | undefined;
let tableName: string | undefined;

test.beforeAll(async ({ browser }, testInfo) => {
  test.setTimeout(TIMEOUT.SLOW_TEST * 2);
  const context = await createAuthedContext(browser, testInfo);
  try {
    const page = await context.newPage();
    await requireOrSkipPartitionFilterMapping(page);
    databaseId = await getExamplesDatabaseId(page);
    tableName = uniqueTableName('pfm_e2e_owner', testInfo);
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

test('owner maps a time column onto its partition and a chart query prunes on it', async ({
  page,
  testAssets,
}) => {
  test.setTimeout(TIMEOUT.SLOW_TEST * 2);
  if (databaseId === undefined || tableName === undefined) {
    throw new Error('beforeAll did not seed the partitioned table');
  }

  const datasetId = await createPartitionedDataset(page, databaseId, tableName);
  testAssets.trackDataset(datasetId);

  // A chart over one seeded day. Its query has no partition predicate until
  // the mapping below is saved.
  const chartResponse = await apiPostChart(page, {
    slice_name: `${tableName}_one_day`,
    viz_type: 'big_number_total',
    datasource_id: datasetId,
    datasource_type: 'table',
    params: JSON.stringify({
      datasource: `${datasetId}__table`,
      viz_type: 'big_number_total',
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
    }),
  });
  expectStatusOneOf(chartResponse, [200, 201]);
  const chartId = await extractIdFromResponse(chartResponse);
  testAssets.trackChart(chartId);

  // Open the editor the way an owner does, from the dataset list.
  const datasetListPage = new DatasetListPage(page);
  await datasetListPage.goto();
  await datasetListPage.waitForTableLoad();
  await expect(datasetListPage.getDatasetRow(tableName)).toBeVisible({
    timeout: TIMEOUT.API_RESPONSE,
  });
  await datasetListPage.clickEditAction(tableName);

  const editModal = new EditDatasetModal(page);
  await editModal.waitForReady();
  await editModal.enableEditMode();
  await editModal.clickColumnsTab();

  await editModal.selectPartitionColumn(PARTITION_COLUMN);
  await editModal.expandColumn(MAPPED_COLUMN);

  // The preview asks the engine to evaluate the transform as typed. Wait for
  // the request carrying both the transform and the ordering flag, since
  // each edit fires its own preview.
  const previewResponse = page.waitForResponse(
    response =>
      response.request().method() === 'POST' &&
      response
        .url()
        .includes(`/dataset/${datasetId}/partition_mapping/preview`) &&
      response.request().postDataJSON()?.value_transform === HOURLY_TRANSFORM &&
      response.request().postDataJSON()?.is_monotonic === true,
  );
  await editModal.fillPartitionValueTransform(HOURLY_TRANSFORM);
  await editModal.checkTransformPreservesOrdering();
  expect((await previewResponse).status()).toBe(200);

  const preview = editModal.partitionMappingPreview;
  await expect(preview).toBeVisible({ timeout: TIMEOUT.API_RESPONSE });
  await expect(preview).toContainText(
    'Expression evaluated — data not checked',
  );
  await expect(preview).toContainText(PARTITION_COLUMN);

  const saveResponse = waitForPut(page, `${ENDPOINTS.DATASET}${datasetId}`);
  await editModal.clickSave();
  await new ConfirmDialog(page).clickOk({ timeout: TIMEOUT.CONFIRM_DIALOG });
  expectStatusOneOf(await saveResponse, [200]);
  await editModal.waitForHidden();

  // The mapping the editor saved is live and order-preserving.
  expect(await apiGetPartitionMappingSummary(page, datasetId)).toMatchObject({
    active: true,
    is_monotonic: true,
    mapped_column: MAPPED_COLUMN,
    partition_column: PARTITION_COLUMN,
  });

  // The chart over the mapped column: its query carries the mirrored
  // predicate, and the rows match an unpruned read, including the row parked
  // in the NULL partition.
  const explorePage = new ExplorePage(page);
  const chartData = waitForPost(page, 'api/v1/chart/data', {
    pathMatch: true,
  });
  await explorePage.goto(chartId, { timeout: TIMEOUT.EXPLORE_PAGE_LOAD });
  expectStatusOneOf(await chartData, [200]);
  await expect(explorePage.getChartContainer()).toContainText(
    String(SEEDED_DAY.rowCount),
    { timeout: TIMEOUT.CHART_RENDER },
  );

  await expect(explorePage.getPartitionPruningIndicator()).toBeVisible();

  const viewQuery = await explorePage.openViewQuery();
  await expect(viewQuery).toContainText(
    new RegExp(`${PARTITION_COLUMN}\\s*>=\\s*${SEEDED_DAY.firstHourKey}`),
    { timeout: TIMEOUT.API_RESPONSE },
  );
  await expect(viewQuery).toContainText(
    new RegExp(`${PARTITION_COLUMN}\\s*<=\\s*${SEEDED_DAY.lastHourKey}`),
  );
  await expect(viewQuery).toContainText(
    new RegExp(`${PARTITION_COLUMN}\\s+IS\\s+NULL`, 'i'),
  );
});
