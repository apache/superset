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
 * Charts are discovered through the API (every dashboard chart over the
 * examples database), and the image paths come from each plugin's own metadata (see
 * vizTypeImages.ts), so neither needs updating when examples or plugin
 * images change.
 */
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import { expect, Page, Route, test } from '@playwright/test';
import {
  canCaptureDark,
  ColorScheme,
  darkBaseMapUrl,
  discoverExampleCharts,
  ExampleChart,
} from './captureRules';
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
/** The "No results" state, which has an svg of its own and so looks rendered. */
const EMPTY_STATE = '[data-test="chart-container"] .ant-empty';
const NOT_LOADING = ':not(:has([data-test="loading-indicator"]))';

/** Hover an element before the still, so the capture shows a tooltip. */
const HOVER_BEFORE_CAPTURE: Record<string, string> = {
  cal_heatmap: '[data-test="chart-container"] svg rect[class*=" r"]',
};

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

async function readThemeMode(
  page: Page,
  chart: ExampleChart,
  colorScheme: ColorScheme,
): Promise<string | null> {
  await page.emulateMedia({ colorScheme });
  await page.goto(`explore/?slice_id=${chart.id}&standalone=1`, {
    timeout: 60_000,
  });
  const root = page.locator('html[data-theme-mode]');
  await root.waitFor({ state: 'attached', timeout: 60_000 });
  return root.getAttribute('data-theme-mode');
}

const isLightBaseMap = (url: URL) => darkBaseMapUrl(url.href) !== null;

async function serveDarkBaseMap(route: Route) {
  const url = darkBaseMapUrl(route.request().url());
  if (!url) return route.continue();
  return route.fulfill({ response: await route.fetch({ url }) });
}

async function shoot(
  page: Page,
  chart: ExampleChart,
  colorScheme: ColorScheme,
  file: string,
): Promise<{ image: Buffer; empty: boolean }> {
  await page.emulateMedia({ colorScheme });
  // Map charts keep their saved (light) base map in dark mode; show a dark one
  // in dark images so they sit with the rest of the dark picker.
  await page.unroute(isLightBaseMap, serveDarkBaseMap);
  if (colorScheme === 'dark') {
    await page.route(isLightBaseMap, serveDarkBaseMap);
  }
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
  return {
    image: await page.screenshot(
      jpeg ? { type: 'jpeg', quality: 85 } : { type: 'png' },
    ),
    empty: (await page.locator(EMPTY_STATE).count()) > 0,
  };
}

/** Writes a target's images and returns the paths that show an empty chart. */
async function capture(
  page: Page,
  chart: ExampleChart,
  target: Target,
): Promise<string[]> {
  const empty: string[] = [];
  const write = (file: string, shot: { image: Buffer; empty: boolean }) => {
    fs.writeFileSync(path.join(FRONTEND_ROOT, file), shot.image);
    if (shot.empty) empty.push(file);
    // eslint-disable-next-line no-console
    console.log(`${chart.vizType}: ${chart.sliceName} -> ${file}`);
  };
  await page.setViewportSize(target.size);
  const light = await shoot(page, chart, 'light', target.path);
  write(target.path, light);
  if (!target.darkPath) return empty;
  const dark = await shoot(page, chart, 'dark', target.darkPath);
  if (dark.image.equals(light.image)) {
    // eslint-disable-next-line no-console
    console.log(
      `${chart.vizType}: dark render matched light, so ${target.darkPath} was left alone`,
    );
    return empty;
  }
  write(target.darkPath, dark);
  return empty;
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
  const { charts, failures } = await discoverExampleCharts(async endpoint => {
    const response = await page.request.get(endpoint);
    if (!response.ok()) {
      throw new Error(`GET ${endpoint} returned ${response.status()}`);
    }
    return response.json();
  });
  expect(
    charts.length,
    ['no example charts found; are examples loaded?', ...failures].join('\n'),
  ).toBeGreaterThan(0);

  const captureDark = await canCaptureDark(colorScheme =>
    readThemeMode(page, charts[0], colorScheme),
  );
  if (!captureDark) {
    // eslint-disable-next-line no-console
    console.log(
      'The theme does not follow the system color scheme, so no dark image will be written (see README.md)',
    );
  }

  const byVizType = new Map<string, ExampleChart[]>();
  charts.forEach(chart => {
    byVizType.set(chart.vizType, [
      ...(byVizType.get(chart.vizType) ?? []),
      chart,
    ]);
  });

  const emptyCaptures: string[] = [];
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
        darkPath: captureDark ? entry.thumbnailDark : undefined,
        size: THUMBNAIL_SIZE,
      });
    }
    entry.gallery.forEach(({ url, urlDark }: GalleryImage) =>
      targets.push({
        path: url,
        darkPath: captureDark ? urlDark : undefined,
        size: GALLERY_SIZE,
      }),
    );

    for (const [index, target] of targets.entries()) {
      const chart = group[index];
      if (!chart) {
        unfilled.push(`${vizType}: ${target.path}`);
        continue;
      }
      try {
        const empty = await capture(page, chart, target);
        emptyCaptures.push(
          ...empty.map(file => `${vizType} (${chart.sliceName}): ${file}`),
        );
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
      emptyCaptures.length &&
        `Shows "No results", so don't commit:\n  ${emptyCaptures.join('\n  ')}`,
    ]
      .filter(Boolean)
      .join('\n'),
  );
  expect(failures, failures.join('\n')).toEqual([]);
});
