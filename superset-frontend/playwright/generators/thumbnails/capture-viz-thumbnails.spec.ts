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
 * Refreshes the viz picker's thumbnails and example-gallery images from the
 * example charts on a running Superset. This is a generator, not a test:
 * it only runs through `npm run thumbnails:capture` (see README.md next to
 * this file), and CI never runs it.
 *
 * Charts are discovered through the API (every chart on every dashboard),
 * and the image paths come from each plugin's own metadata (see
 * vizTypeImages.ts), so neither needs updating when examples or plugin
 * images change.
 */
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import { expect, Page, test } from '@playwright/test';
import { collectVizTypeImages, GalleryImage } from './vizTypeImages';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const FRONTEND_ROOT = path.resolve(__dirname, '..', '..', '..');

const THUMBNAIL_SIZE = { width: 512, height: 512 };
const GALLERY_SIZE = { width: 800, height: 460 };

/** Viz types whose picker thumbnail is a logo rather than a chart. */
const KEEP_THUMBNAIL = new Set(['handlebars']);

/** Charts that render plain markup, with no svg, canvas or table to wait on. */
const TEXT_ONLY_VIZ_TYPES = new Set([
  'ag-grid-table',
  'big_number_total',
  'handlebars',
  'pop_kpi',
]);
const RENDERED = '[data-test="chart-container"]:has(svg, canvas, table)';
const NOT_LOADING = ':not(:has([data-test="loading-indicator"]))';

/** Hover an element before the still, so the capture shows a tooltip. */
const HOVER_BEFORE_CAPTURE: Record<string, string> = {
  cal_heatmap: '[data-test="chart-container"] svg rect[class*=" r"]',
};

interface ExampleChart {
  id: number;
  sliceName: string;
  vizType: string;
}

interface Target {
  path: string;
  darkPath?: string;
  size: { width: number; height: number };
}

/** VIZ_TYPES=rose,bullet limits the run to those viz types. */
const vizTypeFilter = process.env.VIZ_TYPES
  ? new Set(process.env.VIZ_TYPES.split(',').map(value => value.trim()))
  : null;

/**
 * PREFERRED_SLICES="rose=Population Nightingale Rose;pie=Product Line Donut"
 * picks which chart becomes a viz type's thumbnail. Otherwise charts are
 * taken in alphabetical order.
 */
const preferredSlices = new Map(
  (process.env.PREFERRED_SLICES ?? '')
    .split(';')
    .map(pair => pair.split('=').map(part => part.trim()))
    .filter(([vizType, slice]) => vizType && slice) as [string, string][],
);

async function fetchAll<T>(page: Page, endpoint: string): Promise<T[]> {
  const rows: T[] = [];
  for (let pageNum = 0; ; pageNum += 1) {
    const q = encodeURIComponent(`(page_size:100,page:${pageNum})`);
    const response = await page.request.get(`${endpoint}?q=${q}`);
    expect(response.ok(), `GET ${endpoint}`).toBeTruthy();
    const { result } = (await response.json()) as { result: T[] };
    rows.push(...result);
    if (result.length < 100) return rows;
  }
}

async function discoverCharts(page: Page): Promise<ExampleChart[]> {
  const dashboards = await fetchAll<{ id: number }>(page, 'api/v1/dashboard/');
  const charts = new Map<number, ExampleChart>();
  for (const { id } of dashboards) {
    const response = await page.request.get(`api/v1/dashboard/${id}/charts`);
    if (!response.ok()) continue;
    const { result } = (await response.json()) as {
      result: {
        id?: number;
        slice_name?: string;
        form_data?: { viz_type?: string };
      }[];
    };
    result.forEach(chart => {
      const vizType = chart.form_data?.viz_type;
      if (chart.id && chart.slice_name && vizType) {
        charts.set(chart.id, {
          id: chart.id,
          sliceName: chart.slice_name,
          vizType,
        });
      }
    });
  }
  return [...charts.values()];
}

async function shoot(
  page: Page,
  chart: ExampleChart,
  colorScheme: 'light' | 'dark',
  file: string,
): Promise<Buffer> {
  await page.emulateMedia({ colorScheme });
  await page.goto(`explore/?slice_id=${chart.id}&standalone=1`, {
    timeout: 60_000,
  });
  // Charts sit on colorBgContainer cards on dashboards, but standalone
  // explore paints colorBgLayout; match what users see on a dashboard.
  await page
    .addStyleTag({
      content: `body, .ant-layout { background: ${
        colorScheme === 'dark' ? '#141414' : '#ffffff'
      } !important; }`,
    })
    .catch(() => {});
  const textOnly = TEXT_ONLY_VIZ_TYPES.has(chart.vizType);
  await page
    .locator(
      textOnly
        ? `[data-test="chart-container"]${NOT_LOADING}`
        : `${RENDERED}${NOT_LOADING}`,
    )
    .first()
    .waitFor({ state: 'visible', timeout: 60_000 });
  // Let animations, map tiles and fonts settle.
  await page.waitForTimeout(textOnly ? 4_000 : 2_000);
  const hover = HOVER_BEFORE_CAPTURE[chart.vizType];
  if (hover) {
    const cells = page.locator(hover);
    const count = await cells.count().catch(() => 0);
    await cells
      .nth(Math.floor(count / 2))
      .hover({ timeout: 5_000 })
      .catch(() => {});
    await page.waitForTimeout(500);
  }
  const jpeg = /\.jpe?g$/i.test(file);
  return page.screenshot(
    jpeg ? { type: 'jpeg', quality: 85 } : { type: 'png' },
  );
}

async function capture(page: Page, chart: ExampleChart, target: Target) {
  await page.setViewportSize(target.size);
  const light = await shoot(page, chart, 'light', target.path);
  fs.writeFileSync(path.join(FRONTEND_ROOT, target.path), light);
  // eslint-disable-next-line no-console
  console.log(`${chart.vizType}: ${chart.sliceName} -> ${target.path}`);
  if (!target.darkPath) return;
  const dark = await shoot(page, chart, 'dark', target.darkPath);
  if (dark.equals(light)) {
    // eslint-disable-next-line no-console
    console.log(
      `${chart.vizType}: dark render matched light, so ${target.darkPath} was left alone (is the theme following the system color scheme?)`,
    );
    return;
  }
  fs.writeFileSync(path.join(FRONTEND_ROOT, target.darkPath), dark);
  // eslint-disable-next-line no-console
  console.log(`${chart.vizType}: ${chart.sliceName} -> ${target.darkPath}`);
}

test('capture viz picker thumbnails from the example charts', async ({
  page,
}) => {
  test.skip(
    !process.env.CAPTURE_THUMBNAILS,
    'Run through `npm run thumbnails:capture`',
  );
  test.setTimeout(90 * 60_000);

  const images = collectVizTypeImages(FRONTEND_ROOT);
  const charts = await discoverCharts(page);
  expect(
    charts.length,
    'no dashboard charts found; are examples loaded?',
  ).toBeGreaterThan(0);

  const byVizType = new Map<string, ExampleChart[]>();
  charts.forEach(chart => {
    byVizType.set(chart.vizType, [
      ...(byVizType.get(chart.vizType) ?? []),
      chart,
    ]);
  });

  const failures: string[] = [];
  const unfilled: string[] = [];
  const noCharts: string[] = [];
  for (const [vizType, entry] of [...images.entries()].sort()) {
    if (vizTypeFilter && !vizTypeFilter.has(vizType)) continue;
    const group = (byVizType.get(vizType) ?? []).sort((a, b) =>
      a.sliceName.localeCompare(b.sliceName),
    );
    if (!group.length) {
      noCharts.push(vizType);
      continue;
    }
    const preferred = group.findIndex(
      chart => chart.sliceName === preferredSlices.get(vizType),
    );
    if (preferred > 0) group.unshift(...group.splice(preferred, 1));

    // The thumbnail takes the first chart and each gallery slot the next,
    // so the gallery shows different charts instead of one chart resized.
    const targets: Target[] = [];
    if (entry.thumbnail && !KEEP_THUMBNAIL.has(vizType)) {
      targets.push({
        path: entry.thumbnail,
        darkPath: entry.thumbnailDark,
        size: THUMBNAIL_SIZE,
      });
    }
    entry.gallery.forEach(({ url, urlDark }: GalleryImage) =>
      targets.push({ path: url, darkPath: urlDark, size: GALLERY_SIZE }),
    );

    for (const [index, target] of targets.entries()) {
      const chart = group[index];
      if (!chart) {
        unfilled.push(`${vizType}: ${target.path}`);
        continue;
      }
      try {
        await capture(page, chart, target);
      } catch (error) {
        failures.push(`${vizType} (${chart.sliceName}): ${error}`);
      }
    }
  }

  // eslint-disable-next-line no-console
  console.log(
    [
      noCharts.length &&
        `No example chart on any dashboard for: ${noCharts.join(', ')}`,
      unfilled.length &&
        `Left alone for lack of another distinct example chart:\n  ${unfilled.join('\n  ')}`,
    ]
      .filter(Boolean)
      .join('\n'),
  );
  expect(failures, failures.join('\n')).toEqual([]);
});
