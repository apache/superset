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
  charts: { name: string; tab?: string }[];
}

const SAMPLE_DASHBOARDS: SampleDashboard[] = [
  {
    title: "World Bank's Data",
    charts: [{ name: "World's Population" }, { name: 'Box plot' }],
  },
  {
    title: 'USA Births Names',
    charts: [
      { name: 'Genders by State' },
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
  {
    // One example per viz type that has no chart on any other sample dashboard.
    title: 'Misc Charts',
    charts: [
      { name: 'Population Time Series' },
      { name: 'Population Smooth Line' },
      { name: 'Population Step Line' },
      { name: 'Population Nightingale Rose' },
      { name: 'Total Sales Bullet' },
      { name: 'Sales Period Pivot' },
      { name: 'Sales Calendar Heatmap' },
      { name: 'Population Partition' },
      { name: 'Population Paired t-Test' },
      { name: 'Product Line Time Table' },
      { name: 'Sales Handlebars List' },
      { name: 'Point Cluster Map' },
      { name: 'Deck.gl Contour' },
      { name: 'Deck.gl Heatmap' },
      { name: 'Deck.gl GeoJson' },
    ],
  },
];

// Viz types that draw to SVG or HTML instead of a canvas, mapped to the element
// that shows they rendered. The SVG ones name an element only the plugin draws,
// because the "No results" empty state has an inline SVG of its own.
const NON_CANVAS_OUTPUT: Record<string, string> = {
  cal_heatmap: '.cal-heatmap-container .graph-subdomain-group rect',
  partition: '.superset-legacy-chart-partition rect',
  paired_ttest: 'table',
  time_table: 'table',
  handlebars: 'li',
};

function chartOutput(chart: Locator, vizType: string): Locator {
  if (vizType.startsWith('big_number')) {
    return chart.locator('.header-line');
  }
  if (vizType in NON_CANVAS_OUTPUT) {
    return chart
      .locator('[data-test="chart-container"]')
      .locator(NON_CANVAS_OUTPUT[vizType])
      .first();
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

    for (const { name: chartName, tab } of sample.charts) {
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
    }
  });
}
