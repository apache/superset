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

import type { Locator } from '@playwright/test';
import { expect, test } from '@playwright/test';
import {
  getDashboardByName,
  getDashboardCharts,
} from '../../helpers/api/dashboard';
import { DashboardPage } from '../../pages/DashboardPage';
import { TIMEOUT } from '../../utils/constants';
import { sliceIdFromChartDataUrl } from './dashboard-test-helpers';

interface SampleDashboard {
  title: string;
  charts: { name: string; screenshot?: string; tab?: string }[];
}

const SAMPLE_DASHBOARDS: SampleDashboard[] = [
  {
    title: "World Bank's Data",
    charts: [
      {
        name: "World's Population",
        screenshot: 'worlds-population.png',
      },
      { name: 'Box plot', screenshot: 'box-plot.png' },
    ],
  },
  {
    title: 'USA Births Names',
    charts: [
      {
        name: 'Genders by State',
        screenshot: 'genders-by-state.png',
      },
      { name: 'Top 10 Girl Name Share' },
      { name: 'Top 10 Boy Name Share' },
      { name: 'Participants' },
    ],
  },
  {
    title: 'Slack Dashboard',
    charts: [{ name: 'Messages per Channel' }],
  },
  {
    title: 'Sales Dashboard',
    charts: [
      {
        name: 'Quarterly Sales (By Product Line)',
        tab: '🎯 Sales Overview',
      },
      { name: 'Revenue by Deal Size', tab: '🧭 Exploratory' },
    ],
  },
  {
    title: 'Video Game Sales',
    charts: [
      {
        name: 'Total Sales per Market (Grouped by Genre)',
        tab: '🤿 Explore Trends',
      },
      {
        name: 'Top 10 Games: Proportion of Sales in Markets',
        tab: 'Overview',
      },
    ],
  },
];

function chartOutput(chart: Locator, vizType: string): Locator {
  if (vizType.startsWith('big_number')) {
    return chart.locator('.header-line');
  }
  return chart.locator('canvas').first();
}

for (const sample of SAMPLE_DASHBOARDS) {
  test(`${sample.title} sample charts render without errors`, async ({
    page,
  }) => {
    test.setTimeout(TIMEOUT.SLOW_TEST);

    const dashboardSummary = await getDashboardByName(page, sample.title);
    expect(
      dashboardSummary,
      `the "${sample.title}" sample dashboard should be imported`,
    ).not.toBeNull();

    const charts = await getDashboardCharts(page, dashboardSummary!.id);
    const chartsByName = new Map(
      charts.map(chart => [chart.slice_name, chart]),
    );
    const missingCharts = sample.charts
      .map(chart => chart.name)
      .filter(chartName => !chartsByName.has(chartName));
    expect(
      missingCharts,
      `the "${sample.title}" dashboard should contain its sample charts`,
    ).toEqual([]);

    const chartDataStatusBySliceId = new Map<number, number>();
    page.on('response', response => {
      if (
        response.request().method() !== 'POST' ||
        !response.url().includes('/api/v1/chart/data')
      ) {
        return;
      }
      const sliceId = sliceIdFromChartDataUrl(response.url());
      if (sliceId !== undefined) {
        chartDataStatusBySliceId.set(sliceId, response.status());
      }
    });

    const dashboard = new DashboardPage(page);
    await dashboard.gotoById(dashboardSummary!.id);
    await dashboard.waitForLoad();

    for (const { name: chartName, screenshot, tab } of sample.charts) {
      const chartResult = chartsByName.get(chartName)!;
      expect(
        chartResult.form_data,
        `"${chartName}" should be accessible to the test user`,
      ).toBeDefined();

      if (tab) {
        await dashboard.switchDashboardTab(tab);
      }

      const chart = dashboard.getChart(chartResult.id);
      await chart.scrollIntoViewIfNeeded();

      const output = chartOutput(chart, chartResult.form_data!.viz_type);
      await expect(
        output,
        `"${chartName}" should render its terminal output`,
      ).toBeVisible({ timeout: TIMEOUT.CHART_RENDER });
      if (chartResult.form_data!.viz_type.startsWith('big_number')) {
        await expect(output).toHaveText(/\d/);
      }
      await expect(
        chart.getByRole('alert'),
        `"${chartName}" should not show a chart error`,
      ).toHaveCount(0);

      const status = chartDataStatusBySliceId.get(chartResult.id);
      expect(
        [200, 202],
        `"${chartName}" chart-data response should be accepted, got ${status}`,
      ).toContain(status);

      if (screenshot) {
        await expect(chart).toHaveScreenshot(screenshot, {
          animations: 'disabled',
          caret: 'hide',
          maxDiffPixelRatio: 0.01,
        });
      }
    }
  });
}
