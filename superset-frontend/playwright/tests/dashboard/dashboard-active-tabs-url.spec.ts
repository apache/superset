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

import getEmptyLayout from '../../../src/dashboard/util/getEmptyLayout';
import {
  DASHBOARD_GRID_ID,
  DASHBOARD_ROOT_ID,
} from '../../../src/dashboard/util/constants';
import {
  TABS_TYPE,
  TAB_TYPE,
} from '../../../src/dashboard/util/componentTypes';
import { testWithAssets, expect } from '../../helpers/fixtures';
import { apiPost } from '../../helpers/api/requests';
import { apiPostDashboard } from '../../helpers/api/dashboard';
import { TIMEOUT } from '../../utils/constants';
import { DashboardPage } from '../../pages/DashboardPage';

const TABS_ID = 'TABS-TOP';
const FIRST_TAB_ID = 'TAB-A';
const SECOND_TAB_ID = 'TAB-B';
// The URL carries the tab's readable name, derived from its title.
const FIRST_TAB_URL_NAME = 'tab-a';
const SECOND_TAB_URL_NAME = 'tab-b';

function buildTabbedLayout() {
  const emptyLayout = getEmptyLayout();
  const tab = (id: string, text: string) => ({
    type: TAB_TYPE,
    id,
    children: [],
    parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID, TABS_ID],
    meta: { text, defaultText: 'Tab title', placeholder: 'Tab title' },
  });
  return {
    ...emptyLayout,
    [DASHBOARD_GRID_ID]: {
      ...emptyLayout[DASHBOARD_GRID_ID],
      children: [TABS_ID],
    },
    [TABS_ID]: {
      type: TABS_TYPE,
      id: TABS_ID,
      children: [FIRST_TAB_ID, SECOND_TAB_ID],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
      meta: {},
    },
    [FIRST_TAB_ID]: tab(FIRST_TAB_ID, 'Tab A'),
    [SECOND_TAB_ID]: tab(SECOND_TAB_ID, 'Tab B'),
  };
}

async function createTabbedDashboard(
  page: Parameters<typeof apiPostDashboard>[0],
  trackDashboard: (id: number) => void,
  titlePrefix: string,
): Promise<number> {
  const response = await apiPostDashboard(page, {
    dashboard_title: `${titlePrefix}_${Date.now()}`,
    position_json: JSON.stringify(buildTabbedLayout()),
    published: true,
  });
  const { id } = (await response.json()) as { id: number };
  trackDashboard(id);
  return id;
}

const activeTabsParam = (page: { url(): string }) =>
  new URL(page.url()).searchParams.get('active_tabs');

testWithAssets(
  'selecting a tab writes active_tabs to the URL and a reload restores it',
  async ({ page, testAssets }) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST);
    const dashboardId = await createTabbedDashboard(
      page,
      id => testAssets.trackDashboard(id),
      'active_tabs_write',
    );

    const dashboard = new DashboardPage(page);
    await dashboard.gotoById(dashboardId);
    await dashboard.waitForLoad();

    await dashboard.switchDashboardTab('Tab B');
    await expect.poll(() => activeTabsParam(page)).toBe(SECOND_TAB_URL_NAME);

    await page.reload();
    await dashboard.waitForLoad();
    await expect
      .poll(() => dashboard.getActiveDashboardTabName())
      .toBe('Tab B');
  },
);

testWithAssets(
  'an active_tabs deep link opens on the requested tab',
  async ({ page, testAssets }) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST);
    const dashboardId = await createTabbedDashboard(
      page,
      id => testAssets.trackDashboard(id),
      'active_tabs_link',
    );

    const dashboard = new DashboardPage(page);
    await page.goto(`dashboard/${dashboardId}/?active_tabs=${SECOND_TAB_ID}`);
    await dashboard.waitForLoad();
    await expect
      .poll(() => dashboard.getActiveDashboardTabName())
      .toBe('Tab B');
  },
);

testWithAssets(
  'active_tabs in the URL wins over the permalink tabs, also after Try again',
  async ({ page, testAssets }) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST);
    const dashboardId = await createTabbedDashboard(
      page,
      id => testAssets.trackDashboard(id),
      'active_tabs_retry',
    );

    // The permalink stores Tab A; the link overrides it with Tab B.
    const permalinkResponse = await apiPost(
      page,
      `api/v1/dashboard/${dashboardId}/permalink`,
      { dataMask: {}, activeTabs: [FIRST_TAB_ID] },
    );
    const { key } = (await permalinkResponse.json()) as { key: string };

    // Fail the permalink lookup until the viewer clicks "Try again".
    let failLookups = true;
    await page.route('**/api/v1/dashboard/permalink/**', route =>
      failLookups ? route.abort() : route.continue(),
    );

    const dashboard = new DashboardPage(page);
    await page.goto(
      `dashboard/${dashboardId}/?permalink_key=${key}&active_tabs=${SECOND_TAB_ID}`,
    );
    const tryAgain = page.getByRole('button', { name: 'Try again' });
    await tryAgain.waitFor({ state: 'visible', timeout: TIMEOUT.PAGE_LOAD });

    failLookups = false;
    await tryAgain.click();
    await expect(tryAgain).toBeHidden({ timeout: TIMEOUT.API_RESPONSE });

    await expect
      .poll(() => dashboard.getActiveDashboardTabName())
      .toBe('Tab B');
    // Selecting another tab afterwards must still be tracked in the URL, which
    // only holds when the retry hydrated the same tabs the page shows.
    await expect.poll(() => activeTabsParam(page)).toBe(SECOND_TAB_URL_NAME);
    await dashboard.switchDashboardTab('Tab A');
    await expect.poll(() => activeTabsParam(page)).toBe(FIRST_TAB_URL_NAME);
  },
);

testWithAssets(
  'Try again keeps the permalink tabs when the link names none',
  async ({ page, testAssets }) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST);
    const dashboardId = await createTabbedDashboard(
      page,
      id => testAssets.trackDashboard(id),
      'active_tabs_retry_permalink',
    );

    // The permalink stores Tab B and the link adds no active_tabs. The failed
    // load falls back to Tab A and writes it to the address bar, which a retry
    // must not mistake for tabs requested by the link.
    const permalinkResponse = await apiPost(
      page,
      `api/v1/dashboard/${dashboardId}/permalink`,
      { dataMask: {}, activeTabs: [SECOND_TAB_ID] },
    );
    const { key } = (await permalinkResponse.json()) as { key: string };

    let failLookups = true;
    await page.route('**/api/v1/dashboard/permalink/**', route =>
      failLookups ? route.abort() : route.continue(),
    );

    const dashboard = new DashboardPage(page);
    await page.goto(`dashboard/${dashboardId}/?permalink_key=${key}`);
    const tryAgain = page.getByRole('button', { name: 'Try again' });
    await tryAgain.waitFor({ state: 'visible', timeout: TIMEOUT.PAGE_LOAD });
    await expect.poll(() => activeTabsParam(page)).toBe(FIRST_TAB_URL_NAME);

    failLookups = false;
    await tryAgain.click();
    await expect(tryAgain).toBeHidden({ timeout: TIMEOUT.API_RESPONSE });

    await expect
      .poll(() => dashboard.getActiveDashboardTabName())
      .toBe('Tab B');
    await expect.poll(() => activeTabsParam(page)).toBe(SECOND_TAB_URL_NAME);
  },
);
