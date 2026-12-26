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
 * End-to-end tests for the embedded SDK load events (observeDashboardLoad,
 * observeChartFailure, getDashboardLoadState).
 *
 * The suite builds its own dashboard instead of reusing an example one, so it
 * never shares embedding config with the other embedded specs (which change
 * allowed_domains on world_health) and its result does not depend on example
 * data. The main dashboard holds two charts:
 *   - a chart that loads, and
 *   - a chart grouped by a column the dataset does not have, so its query
 *     always fails, whether it is evaluated as admin or as the guest user.
 * A second dashboard holds only the chart that loads, for the 'ready' case.
 * Embedding the main dashboard with a guest token for the second one covers
 * the 'failed' case: the token grants no access, so the dashboard never loads.
 * A third dashboard holds the chart that loads plus a native filter with a
 * value that is not applied yet (no extraFormData), on a column the dataset
 * does not have, so the filter's own query fails and the value is never
 * applied. It covers filters that cannot apply their value: with the filter
 * bar shown (the query fails) and hidden (the bar never mounts).
 */
import { test, expect, Page } from '@playwright/test';
import {
  apiEnableEmbedding,
  getAccessToken,
  getGuestToken,
} from '../../helpers/api/embedded';
import { apiPost, apiPut } from '../../helpers/api/requests';
import {
  apiPostDashboard,
  apiDeleteDashboard,
  buildSingleRowDashboardLayout,
} from '../../helpers/api/dashboard';
import { apiDeleteChart } from '../../helpers/api/chart';
import { getDatasetByName } from '../../helpers/api/dataset';
import { DashboardLoadState, EmbeddedPage } from '../../pages/EmbeddedPage';
import {
  buildFilterJsonMetadata,
  buildSelectFilter,
} from '../dashboard/dashboard-test-helpers';
import {
  EmbedAppServer,
  SUPERSET_DOMAIN,
  createAdminContext,
  skipUnlessSdkBundleBuilt,
  startEmbedAppServer,
} from '../../helpers/embeddedAppServer';
import { EMBEDDED } from '../../utils/constants';

const DATASET_NAME = 'birth_names';
// Unique per run, so leftovers from an aborted run never clash
const RUN_ID = Date.now();
const GOOD_CHART_NAME = `load_events_good_${RUN_ID}`;
const BROKEN_CHART_NAME = `load_events_broken_${RUN_ID}`;

/**
 * Create a pivot table chart on the given dataset, grouped by `rows`.
 * A query_context is stored next to params because guest (embedded) chart
 * requests are checked against it; without one every guest request is
 * rejected with a 403 (see pivot-collapse-state.spec.ts).
 */
async function createPivotChart(
  page: Page,
  datasetId: number,
  sliceName: string,
  rows: string[],
): Promise<number> {
  const params = {
    datasource: `${datasetId}__table`,
    viz_type: 'pivot_table_v2',
    groupbyRows: rows,
    groupbyColumns: [],
    metrics: ['count'],
    metricsLayout: 'COLUMNS',
    aggregateFunction: 'Count',
    valueFormat: 'SMART_NUMBER',
    row_limit: 100,
    order_desc: true,
  };
  const queryContext = {
    datasource: { id: datasetId, type: 'table' },
    force: false,
    queries: [
      {
        filters: [],
        extras: { having: '', where: '' },
        applied_time_extras: {},
        columns: rows,
        metrics: ['count'],
        orderby: [['count', false]],
        annotation_layers: [],
        row_limit: 100,
        series_limit: 0,
        order_desc: true,
        url_params: {},
        custom_params: {},
        custom_form_data: {},
      },
    ],
    form_data: params,
    result_format: 'json',
    result_type: 'full',
  };
  const response = await apiPost(page, 'api/v1/chart/', {
    slice_name: sliceName,
    viz_type: 'pivot_table_v2',
    datasource_id: datasetId,
    datasource_type: 'table',
    params: JSON.stringify(params),
    query_context: JSON.stringify(queryContext),
    query_context_generation: true,
  });
  return (await response.json()).id;
}

test.describe('Embedded dashboard load events', () => {
  test.describe.configure({ mode: 'serial' });

  // Login, guest token, iframe and every chart in the open tab have to finish
  // before the dashboard reports its final status.
  test.setTimeout(90000);

  let appServer: EmbedAppServer;
  let accessToken: string;
  let embedUuid: string;
  let dashboardId: number;
  let goodChartId: number;
  let brokenChartId: number;
  // The dashboard with only the chart that loads
  let readyEmbedUuid: string;
  let readyDashboardId: number;
  // The dashboard with the chart that loads and a filter that cannot apply
  let filterEmbedUuid: string;
  let filterDashboardId: number;

  test.beforeAll(async ({ browser }) => {
    skipUnlessSdkBundleBuilt();

    appServer = await startEmbedAppServer();
    const context = await createAdminContext(browser);
    const setupPage = await context.newPage();

    try {
      const dataset = await getDatasetByName(setupPage, DATASET_NAME);
      if (!dataset) {
        throw new Error(
          `Dataset "${DATASET_NAME}" not found. Ensure load_examples ran in CI setup.`,
        );
      }

      goodChartId = await createPivotChart(
        setupPage,
        dataset.id,
        GOOD_CHART_NAME,
        ['state'],
      );
      brokenChartId = await createPivotChart(
        setupPage,
        dataset.id,
        BROKEN_CHART_NAME,
        ['column_that_does_not_exist'],
      );

      const positionJson = buildSingleRowDashboardLayout([
        { id: goodChartId, sliceName: GOOD_CHART_NAME, width: 6, height: 50 },
        {
          id: brokenChartId,
          sliceName: BROKEN_CHART_NAME,
          width: 6,
          height: 50,
        },
      ]);
      const dashResponse = await apiPostDashboard(setupPage, {
        dashboard_title: `load_events_${RUN_ID}`,
        published: true,
        position_json: JSON.stringify(positionJson),
      });
      dashboardId = (await dashResponse.json()).id;

      const readyDashResponse = await apiPostDashboard(setupPage, {
        dashboard_title: `load_events_ready_${RUN_ID}`,
        published: true,
        position_json: JSON.stringify(
          buildSingleRowDashboardLayout([
            {
              id: goodChartId,
              sliceName: GOOD_CHART_NAME,
              width: 6,
              height: 50,
            },
          ]),
        ),
      });
      readyDashboardId = (await readyDashResponse.json()).id;

      // A filter whose value is set but not applied yet, as in a permalink
      // captured before the filter bar applied it. Its column does not exist,
      // so the filter's options query fails and the value is never applied.
      const brokenFilter = {
        ...buildSelectFilter({
          datasetId: dataset.id,
          column: 'column_that_does_not_exist',
          chartsInScope: [goodChartId],
          name: 'Broken filter',
        }),
        defaultDataMask: {
          filterState: { value: ['CA'] },
          extraFormData: {},
        },
      };
      const filterDashResponse = await apiPostDashboard(setupPage, {
        dashboard_title: `load_events_filter_${RUN_ID}`,
        published: true,
        position_json: JSON.stringify(
          buildSingleRowDashboardLayout([
            {
              id: goodChartId,
              sliceName: GOOD_CHART_NAME,
              width: 6,
              height: 50,
            },
          ]),
        ),
        json_metadata: JSON.stringify(
          buildFilterJsonMetadata({
            chartsInScope: [goodChartId],
            nativeFilters: [brokenFilter],
          }),
        ),
      });
      filterDashboardId = (await filterDashResponse.json()).id;

      // Charts only load on a dashboard they belong to
      await apiPut(setupPage, `api/v1/chart/${goodChartId}`, {
        dashboards: [dashboardId, readyDashboardId, filterDashboardId],
      });
      await apiPut(setupPage, `api/v1/chart/${brokenChartId}`, {
        dashboards: [dashboardId],
      });

      const embedded = await apiEnableEmbedding(setupPage, dashboardId);
      embedUuid = embedded.uuid;
      const readyEmbedded = await apiEnableEmbedding(
        setupPage,
        readyDashboardId,
      );
      readyEmbedUuid = readyEmbedded.uuid;
      const filterEmbedded = await apiEnableEmbedding(
        setupPage,
        filterDashboardId,
      );
      filterEmbedUuid = filterEmbedded.uuid;
      accessToken = await getAccessToken(setupPage);
    } finally {
      await context.close();
    }
  });

  test.afterAll(async ({ browser }) => {
    const context = await createAdminContext(browser);
    try {
      const cleanupPage = await context.newPage();
      for (const id of [dashboardId, readyDashboardId, filterDashboardId]) {
        if (id !== undefined) {
          await apiDeleteDashboard(cleanupPage, id, {
            failOnStatusCode: false,
          });
        }
      }
      for (const chartId of [goodChartId, brokenChartId]) {
        if (chartId !== undefined) {
          await apiDeleteChart(cleanupPage, chartId, {
            failOnStatusCode: false,
          });
        }
      }
    } catch (err) {
      // eslint-disable-next-line no-console
      console.error('[load-events teardown] cleanup failed:', err);
    } finally {
      await context.close();
    }
    if (appServer) await appServer.close();
  });

  test('host receives loading, then partial, plus one failure for the broken chart', async ({
    page,
  }) => {
    const embeddedPage = new EmbeddedPage(page);
    await embeddedPage.exposeTokenFetcher(async () =>
      getGuestToken(page, dashboardId, { accessToken }),
    );
    await embeddedPage.goto({
      appUrl: appServer.url,
      uuid: embedUuid,
      supersetDomain: SUPERSET_DOMAIN,
      emitLoadEvents: true,
    });
    await embeddedPage.waitForIframe();

    // The SDK puts bit 64 in the iframe URL when emitLoadEvents is on
    await expect(
      page.locator('iframe[title="Embedded Dashboard"]'),
    ).toHaveAttribute('src', /uiConfig=64/);

    // Wait until both charts have finished
    await expect
      .poll(
        async () => {
          const events = await embeddedPage.getLoadEvents();
          return events[events.length - 1]?.status;
        },
        { timeout: EMBEDDED.DASHBOARD_RENDER },
      )
      .toBe('partial');

    const events = await embeddedPage.getLoadEvents();
    const last: DashboardLoadState = events[events.length - 1];

    // The dashboard starts out loading, and only a status change sends an
    // event, so loading always comes first.
    expect(events[0].status).toBe('loading');
    expect(last).toEqual({
      status: 'partial',
      totalCharts: 2,
      loadedCharts: 1,
      failedCharts: 1,
    });

    // Polled because each failure is its own message and can land a moment
    // after the load event.
    await expect
      .poll(async () => (await embeddedPage.getChartFailures()).length)
      .toBe(1);
    const [failure] = await embeddedPage.getChartFailures();
    expect(failure.chartId).toBe(brokenChartId);
    expect(failure.chartName).toBe(BROKEN_CHART_NAME);
    expect(failure.errorMessage).not.toBe('');

    // Asking directly gives the same answer as the last event
    expect(await embeddedPage.getDashboardLoadState()).toEqual(last);
  });

  test('host receives loading, then ready, when every chart loads', async ({
    page,
  }) => {
    const embeddedPage = new EmbeddedPage(page);
    await embeddedPage.exposeTokenFetcher(async () =>
      getGuestToken(page, readyDashboardId, { accessToken }),
    );
    await embeddedPage.goto({
      appUrl: appServer.url,
      uuid: readyEmbedUuid,
      supersetDomain: SUPERSET_DOMAIN,
      emitLoadEvents: true,
    });
    await embeddedPage.waitForIframe();

    await expect
      .poll(
        async () => {
          const events = await embeddedPage.getLoadEvents();
          return events[events.length - 1]?.status;
        },
        { timeout: EMBEDDED.DASHBOARD_RENDER },
      )
      .toBe('ready');

    const events = await embeddedPage.getLoadEvents();
    const last: DashboardLoadState = events[events.length - 1];

    // Starts out loading and never passes through partial, since no chart
    // fails. Not an exact list: a chart can re-query once the dashboard's
    // filters initialize and briefly report loading again.
    expect(events[0].status).toBe('loading');
    expect(events.map(event => event.status)).not.toContain('partial');
    expect(last).toEqual({
      status: 'ready',
      totalCharts: 1,
      loadedCharts: 1,
      failedCharts: 0,
    });
    expect(await embeddedPage.getChartFailures()).toEqual([]);

    // Asking directly gives the same answer as the last event
    expect(await embeddedPage.getDashboardLoadState()).toEqual(last);
  });

  test('host receives failed when the guest token has no access to the dashboard', async ({
    page,
  }) => {
    const embeddedPage = new EmbeddedPage(page);
    // A valid token, but for the other dashboard, so the iframe's dashboard
    // request is denied and the dashboard itself never loads.
    const guestToken = await getGuestToken(page, readyDashboardId, {
      accessToken,
    });
    // The admin session cookie would reach the iframe and could load the
    // dashboard as admin (see the note in pivot-collapse-state.spec.ts), so
    // only the guest token may authenticate here.
    await page.context().clearCookies();
    await embeddedPage.exposeTokenFetcher(async () => guestToken);
    await embeddedPage.goto({
      appUrl: appServer.url,
      uuid: embedUuid,
      supersetDomain: SUPERSET_DOMAIN,
      emitLoadEvents: true,
    });
    await embeddedPage.waitForIframe();

    await expect
      .poll(
        async () => {
          const events = await embeddedPage.getLoadEvents();
          return events[events.length - 1]?.status;
        },
        { timeout: EMBEDDED.DASHBOARD_RENDER },
      )
      .toBe('failed');

    // Not checked: whether loading came first. The failure can land before
    // the host registers its callback, and then only the replayed state
    // arrives.
    const events = await embeddedPage.getLoadEvents();
    const last: DashboardLoadState = events[events.length - 1];
    expect(last).toEqual({
      status: 'failed',
      totalCharts: 0,
      loadedCharts: 0,
      failedCharts: 0,
    });
    // The dashboard failed, not a chart, so no chart failure is sent.
    expect(await embeddedPage.getChartFailures()).toEqual([]);

    // Asking directly gives the same answer as the last event
    expect(await embeddedPage.getDashboardLoadState()).toEqual(last);
  });

  for (const { name, hideFilters } of [
    { name: 'its query fails', hideFilters: false },
    { name: 'the filter bar is hidden', hideFilters: true },
  ]) {
    test(`host receives ready when a filter cannot apply its value because ${name}`, async ({
      page,
    }) => {
      const embeddedPage = new EmbeddedPage(page);
      await embeddedPage.exposeTokenFetcher(async () =>
        getGuestToken(page, filterDashboardId, { accessToken }),
      );
      await embeddedPage.goto({
        appUrl: appServer.url,
        uuid: filterEmbedUuid,
        supersetDomain: SUPERSET_DOMAIN,
        emitLoadEvents: true,
        hideFilters,
      });
      await embeddedPage.waitForIframe();

      // Without the fix the status stays loading forever, since the
      // filter's value is never applied.
      await expect
        .poll(
          async () => {
            const events = await embeddedPage.getLoadEvents();
            return events[events.length - 1]?.status;
          },
          { timeout: EMBEDDED.DASHBOARD_RENDER },
        )
        .toBe('ready');

      const events = await embeddedPage.getLoadEvents();
      const last: DashboardLoadState = events[events.length - 1];
      expect(last).toEqual({
        status: 'ready',
        totalCharts: 1,
        loadedCharts: 1,
        failedCharts: 0,
      });
      // The SDK passes on status changes only
      events.slice(1).forEach((event, index) => {
        expect(event.status).not.toBe(events[index].status);
      });
      if (!hideFilters) {
        // The filter bar shows the filter's error in place of the control
        await expect(
          embeddedPage.iframe.getByText('Cannot load filter'),
        ).toBeVisible();
      }
      expect(await embeddedPage.getDashboardLoadState()).toEqual(last);
    });
  }

  test('nothing is sent when emitLoadEvents is off', async ({ page }) => {
    const embeddedPage = new EmbeddedPage(page);
    await embeddedPage.exposeTokenFetcher(async () =>
      getGuestToken(page, dashboardId, { accessToken }),
    );
    await embeddedPage.goto({
      appUrl: appServer.url,
      uuid: embedUuid,
      supersetDomain: SUPERSET_DOMAIN,
    });
    await embeddedPage.waitForIframe();
    await embeddedPage.waitForDashboardContent();

    // Wait for the final state, so the broken chart has failed too and an
    // event would already have been sent if the setting were ignored.
    await expect
      .poll(async () => (await embeddedPage.getDashboardLoadState()).status, {
        timeout: EMBEDDED.DASHBOARD_RENDER,
      })
      .toBe('partial');

    expect(await embeddedPage.getLoadEvents()).toEqual([]);
    expect(await embeddedPage.getChartFailures()).toEqual([]);
  });
});
