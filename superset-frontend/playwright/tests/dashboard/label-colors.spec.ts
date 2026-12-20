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
 * Dashboard label colors, end to end.
 *
 * Every case builds its own dashboard of pie charts over one virtual dataset
 * on the `examples` database (literal rows, so each chart's label set and
 * label order are exact), loads it in a browser and reads back the color each
 * chart hands ECharts for each label. The colors come from the `echartOptions`
 * prop of the chart's ECharts component, i.e. what is painted, after the
 * dashboard's post-render color sync has settled.
 *
 * Invariants checked on every load:
 * - within one chart, distinct labels get distinct colors while the palette
 *   has room (#36406: two labels of one chart painted the same color when the
 *   dashboard had no or an incomplete `map_label_colors`);
 * - one label has one color across every chart of the dashboard;
 * - custom label colors (`label_colors`) and saved `map_label_colors` win.
 *
 * Chart load order is forced by holding chart-data responses, since the
 * shared label color map is filled in render order and most of these bugs
 * only show in one order.
 *
 * Set LABEL_COLORS_OUTPUT_DIR to also write a full-page screenshot and a JSON
 * record of the read colors for every load, for before/after comparisons.
 */
import { mkdirSync, writeFileSync } from 'fs';
import { join } from 'path';
import type { APIResponse, Page, Route, TestInfo } from '@playwright/test';
import getEmptyLayout from '../../../src/dashboard/util/getEmptyLayout';
import {
  BACKGROUND_TRANSPARENT,
  DASHBOARD_GRID_ID,
  DASHBOARD_ROOT_ID,
} from '../../../src/dashboard/util/constants';
import {
  CHART_TYPE,
  ROW_TYPE,
  TABS_TYPE,
  TAB_TYPE,
} from '../../../src/dashboard/util/componentTypes';
import {
  testWithAssets,
  expect,
  type TestAssets,
} from '../../helpers/fixtures';
import { apiPostChart, apiPutChart } from '../../helpers/api/chart';
import {
  apiGetDashboard,
  apiPostDashboard,
  apiPutDashboard,
  type DashboardPositionJson,
} from '../../helpers/api/dashboard';
import { apiPostVirtualDataset } from '../../helpers/api/dataset';
import { getDatabaseByName } from '../../helpers/api/database';
import { extractIdFromResponse } from '../../helpers/api/assertions';
import { DashboardPage } from '../../pages/DashboardPage';
import { TIMEOUT } from '../../utils/constants';
import {
  buildFilterJsonMetadata,
  buildSelectFilter,
  sliceIdFromChartDataUrl,
} from './dashboard-test-helpers';

const SUPERSET_COLORS = [
  '#1FA8C9',
  '#454E7C',
  '#5AC189',
  '#FF7F44',
  '#666666',
  '#E04355',
  '#FCC700',
  '#A868B7',
  '#3CCCCB',
  '#A38F79',
  '#8FD3E4',
  '#A1A6BD',
  '#ACE1C4',
  '#FEC0A1',
  '#B2B2B2',
  '#EFA1AA',
  '#FDE380',
  '#D3B3DA',
  '#9EE5E5',
  '#D1C6BC',
];
const D3_CATEGORY_10 = [
  '#1f77b4',
  '#ff7f0e',
  '#2ca02c',
  '#d62728',
  '#9467bd',
  '#8c564b',
  '#e377c2',
  '#7f7f7f',
  '#bcbd22',
  '#17becf',
];
const BNB_COLORS = [
  '#29696B',
  '#5BCACE',
  '#F4B02A',
  '#F1826A',
  '#792EB2',
  '#C96EC6',
  '#921E50',
  '#B27700',
  '#9C3498',
  '#E4679D',
  '#C32F0E',
  '#9D63CA',
];

/** Time to let one chart render before releasing the next one's data. */
const RENDER_GAP_MS = 1500;
const SETTLE_TIMEOUT = 30000;
/** How long colors must hold still to count as settled. */
const SETTLE_QUIET_MS = 2500;

type LabelColors = Record<string, string>;
/** chart key -> label -> color, as painted */
type DashboardColors = Record<string, LabelColors>;

interface Row {
  chart: string;
  label: string;
  value: number;
  grp?: string;
}

interface ChartDef {
  /** Key used in the dataset's `chart_key` column and in results. */
  key: string;
  title: string;
  colorScheme?: string;
}

interface CreatedChart extends ChartDef {
  id: number;
}

interface Fixture {
  dashboardId: number;
  datasetId: number;
  charts: CreatedChart[];
  baseMetadata: Record<string, unknown>;
}

const q = (value: string) => `'${value.replace(/'/g, "''")}'`;

function rowsToSql(rows: Row[]): string {
  return rows
    .map(
      row =>
        `SELECT ${q(row.chart)} AS chart_key, ${q(row.grp ?? 'all')} AS grp, ` +
        `${q(row.label)} AS label, ${row.value} AS value`,
    )
    .join(' UNION ALL ');
}

/** Rows for one chart; values descend so the pie lists labels in this order. */
function chartRows(chart: string, labels: string[], grp?: string): Row[] {
  return labels.map((label, i) => ({
    chart,
    label,
    value: (labels.length - i) * 10,
    grp,
  }));
}

function pieParams(chart: ChartDef, datasetId: number) {
  return {
    datasource: `${datasetId}__table`,
    viz_type: 'pie',
    groupby: ['label'],
    metric: {
      expressionType: 'SQL',
      sqlExpression: 'SUM(value)',
      label: 'total',
    },
    adhoc_filters: [
      {
        expressionType: 'SIMPLE',
        subject: 'chart_key',
        operator: '==',
        comparator: chart.key,
        clause: 'WHERE',
      },
    ],
    row_limit: 100,
    sort_by_metric: true,
    color_scheme: chart.colorScheme ?? 'supersetColors',
    show_legend: true,
    legendType: 'scroll',
    legendOrientation: 'top',
    show_labels: true,
    label_type: 'key',
    labels_outside: true,
    outerRadius: 70,
    innerRadius: 30,
    donut: false,
  };
}

function chartLayoutItem(chart: CreatedChart, parents: string[]) {
  return {
    type: CHART_TYPE,
    id: `CHART-${chart.id}`,
    children: [],
    parents,
    meta: {
      chartId: chart.id,
      width: 4,
      height: 50,
      sliceName: chart.title,
    },
  };
}

/** Charts in rows of three. */
function gridLayout(charts: CreatedChart[]): DashboardPositionJson {
  const empty = getEmptyLayout();
  const layout: DashboardPositionJson = { ...empty };
  const rowIds: string[] = [];
  for (let i = 0; i < charts.length; i += 3) {
    const rowId = `ROW-${i / 3}`;
    rowIds.push(rowId);
    const rowCharts = charts.slice(i, i + 3);
    layout[rowId] = {
      type: ROW_TYPE,
      id: rowId,
      children: rowCharts.map(c => `CHART-${c.id}`),
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
      meta: { background: BACKGROUND_TRANSPARENT },
    };
    rowCharts.forEach(c => {
      layout[`CHART-${c.id}`] = chartLayoutItem(c, [
        DASHBOARD_ROOT_ID,
        DASHBOARD_GRID_ID,
        rowId,
      ]);
    });
  }
  layout[DASHBOARD_GRID_ID] = {
    ...empty[DASHBOARD_GRID_ID],
    children: rowIds,
  };
  return layout;
}

/** One top-level tab per chart, first chart in the default tab. */
function tabsLayout(charts: CreatedChart[]): DashboardPositionJson {
  const empty = getEmptyLayout();
  const layout: DashboardPositionJson = { ...empty };
  const tabIds = charts.map((_, i) => `TAB-${i}`);
  layout[DASHBOARD_GRID_ID] = {
    ...empty[DASHBOARD_GRID_ID],
    children: ['TABS-TOP'],
  };
  layout['TABS-TOP'] = {
    type: TABS_TYPE,
    id: 'TABS-TOP',
    children: tabIds,
    parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID],
    meta: {},
  };
  charts.forEach((chart, i) => {
    const tabId = tabIds[i];
    const rowId = `ROW-${i}`;
    layout[tabId] = {
      type: TAB_TYPE,
      id: tabId,
      children: [rowId],
      parents: [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID, 'TABS-TOP'],
      meta: { text: chart.title, defaultText: 'Tab title' },
    };
    const parents = [DASHBOARD_ROOT_ID, DASHBOARD_GRID_ID, 'TABS-TOP', tabId];
    layout[rowId] = {
      type: ROW_TYPE,
      id: rowId,
      children: [`CHART-${chart.id}`],
      parents,
      meta: { background: BACKGROUND_TRANSPARENT },
    };
    layout[`CHART-${chart.id}`] = chartLayoutItem(chart, [...parents, rowId]);
  });
  return layout;
}

async function createFixture(
  page: Page,
  testAssets: TestAssets,
  testInfo: TestInfo,
  options: {
    name: string;
    rows: Row[];
    charts: ChartDef[];
    layout?: (charts: CreatedChart[]) => DashboardPositionJson;
    metadata?: (
      charts: CreatedChart[],
      datasetId: number,
    ) => Record<string, unknown>;
  },
): Promise<Fixture> {
  const examplesDb = await getDatabaseByName(page, 'examples');
  if (!examplesDb) {
    throw new Error('examples database not found');
  }
  const suffix = `${Date.now()}_${testInfo.parallelIndex}`;
  const datasetResp = await apiPostVirtualDataset(page, {
    database: examplesDb.id,
    schema: '',
    table_name: `label_colors_${options.name}_${suffix}`,
    sql: rowsToSql(options.rows),
    editors: [],
  });
  expect(datasetResp.ok()).toBe(true);
  const datasetId = await extractIdFromResponse(datasetResp);
  testAssets.trackDataset(datasetId);

  const charts: CreatedChart[] = [];
  for (const chart of options.charts) {
    const resp = await apiPostChart(page, {
      slice_name: chart.title,
      viz_type: 'pie',
      datasource_id: datasetId,
      datasource_type: 'table',
      params: JSON.stringify(pieParams(chart, datasetId)),
    });
    expect(resp.ok()).toBe(true);
    const id = await extractIdFromResponse(resp);
    testAssets.trackChart(id);
    charts.push({ ...chart, id });
  }

  const baseMetadata = options.metadata?.(charts, datasetId) ?? {};
  const dashResp = await apiPostDashboard(page, {
    dashboard_title: `label_colors_${options.name}_${suffix}`,
    published: true,
    position_json: JSON.stringify((options.layout ?? gridLayout)(charts)),
    json_metadata: JSON.stringify(baseMetadata),
  });
  expect(dashResp.ok()).toBe(true);
  const dashboardId = await extractIdFromResponse(dashResp);
  testAssets.trackDashboard(dashboardId);
  for (const chart of charts) {
    await apiPutChart(page, chart.id, { dashboards: [dashboardId] });
  }
  return { dashboardId, datasetId, charts, baseMetadata };
}

async function getDashboardMetadata(
  page: Page,
  dashboardId: number,
): Promise<Record<string, unknown>> {
  const resp = await apiGetDashboard(page, dashboardId);
  const body = await resp.json();
  return JSON.parse(body.result.json_metadata || '{}');
}

/**
 * Overwrite the dashboard's color metadata, e.g. to drop the
 * `map_label_colors` a previous load persisted.
 */
async function setDashboardMetadata(
  page: Page,
  dashboardId: number,
  metadata: Record<string, unknown>,
) {
  const current = await getDashboardMetadata(page, dashboardId);
  const next: Record<string, unknown> = { ...current, ...metadata };
  if (!('map_label_colors' in metadata)) {
    delete next.map_label_colors;
    delete next.shared_label_colors;
    delete next.color_scheme_domain;
  }
  const resp = await apiPutDashboard(page, dashboardId, {
    json_metadata: JSON.stringify(next),
  });
  expect(resp.ok()).toBe(true);
}

/**
 * Color metadata as a dashboard visit persists it (see
 * `storeDashboardColorConfig`), for the given saved label colors. The stored
 * scheme domain matters: when it is stale the dashboard rewrites its metadata
 * on load, and that update re-renders the charts.
 */
function persistedColors(
  mapLabelColors: LabelColors,
  colorSchemeDomain: string[] = SUPERSET_COLORS,
): Record<string, unknown> {
  return {
    map_label_colors: mapLabelColors,
    shared_label_colors: [],
    color_scheme_domain: colorSchemeDomain,
  };
}

/**
 * Release chart-data responses in the given chart order, one render apart.
 * Charts not listed are not held.
 */
async function forceChartLoadOrder(
  page: Page,
  order: number[],
  gapMs = RENDER_GAP_MS,
) {
  const gates = order.map(() => {
    let release!: () => void;
    const promise = new Promise<void>(resolve => {
      release = resolve;
    });
    return { promise, release };
  });
  await page.route('**/api/v1/chart/data**', async (route: Route) => {
    const sliceId = sliceIdFromChartDataUrl(route.request().url());
    const index = sliceId === undefined ? -1 : order.indexOf(sliceId);
    if (index === -1) {
      await route.continue();
      return;
    }
    let released = false;
    const scheduleRelease = (delayMs: number) => {
      if (released) return;
      released = true;
      setTimeout(gates[index].release, delayMs);
    };
    try {
      let response: APIResponse | undefined;
      for (let attempt = 0; attempt < 3; attempt += 1) {
        try {
          response = await route.fetch();
          break;
        } catch (error) {
          if (
            attempt === 2 ||
            page.isClosed() ||
            !(error instanceof Error) ||
            !error.message.includes('ECONNRESET')
          ) {
            throw error;
          }
          await new Promise(resolve => setTimeout(resolve, 100 * (attempt + 1)));
        }
      }
      if (!response) {
        throw new Error('chart data request did not return a response');
      }
      if (index > 0) {
        await gates[index - 1].promise;
      }
      await route.fulfill({ response });
      scheduleRelease(gapMs);
    } catch (error) {
      scheduleRelease(0);
      throw error;
    }
  });
}

/**
 * Keep the dashboard from persisting its color map, as for a viewer who
 * cannot edit it, so every load starts from the stored metadata.
 */
async function blockColorPersistence(page: Page) {
  await page.route('**/api/v1/dashboard/*/colors*', route =>
    route.request().method() === 'PUT'
      ? route.fulfill({ status: 403, body: '{}' })
      : route.continue(),
  );
}

/**
 * Colors a chart's ECharts instance paints, keyed by label.
 *
 * The instance is found through the `useRef` hook of the chart's ECharts
 * component. Ref objects are shared by both copies of a React fiber, so this
 * stays current even when the DOM node points at the older fiber copy, which
 * is not true of the component's props. The colors are the series' item
 * visuals, i.e. what is drawn on the canvas.
 */
async function readChartColors(
  page: Page,
  chartId: number,
): Promise<LabelColors | null> {
  return page.evaluate(id => {
    type DataLike = {
      count(): number;
      getName(i: number): string;
      getItemVisual(i: number, key: string): { fill?: string } | undefined;
    };
    type SeriesLike = {
      subType: string;
      name: string;
      getData(): DataLike & {
        getVisual(key: string): { fill?: string; stroke?: string };
      };
    };
    type EchartsLike = {
      getOption(): unknown;
      getModel(): { getSeries(): SeriesLike[] } | undefined;
    };
    type Hook = { memoizedState?: unknown; next?: Hook | null };
    type Fiber = {
      memoizedState?: Hook | null;
      alternate?: Fiber | null;
      return?: Fiber | null;
    };
    const isEcharts = (v: unknown): v is EchartsLike =>
      !!v && typeof (v as EchartsLike).getOption === 'function';
    const holder = document.querySelector(`[data-test-chart-id="${id}"]`);
    const el = holder?.querySelector('[_echarts_instance_]');
    if (!el) return null;
    const fiberKey = Object.keys(el).find(k => k.startsWith('__reactFiber$'));
    if (!fiberKey) return null;
    let fiber = (el as unknown as Record<string, Fiber | undefined>)[fiberKey];
    let instance: EchartsLike | undefined;
    while (fiber && !instance) {
      for (const f of [fiber, fiber.alternate]) {
        let hook = f?.memoizedState;
        while (hook && typeof hook === 'object' && !instance) {
          const state = hook.memoizedState as { current?: unknown } | null;
          if (state && isEcharts(state.current)) instance = state.current;
          hook = hook.next;
        }
      }
      fiber = fiber.return ?? undefined;
    }
    // No model before the first setOption, nor after dispose.
    const model = instance?.getModel();
    if (!model) return null;
    const colors: Record<string, string> = {};
    model.getSeries().forEach(series => {
      const data = series.getData();
      if (series.subType === 'pie') {
        for (let i = 0; i < data.count(); i += 1) {
          colors[data.getName(i)] = String(
            data.getItemVisual(i, 'style')?.fill,
          );
        }
      } else {
        const style = data.getVisual('style');
        colors[series.name] = String(style.fill ?? style.stroke);
      }
    });
    return colors;
  }, chartId);
}

interface ColorTimelineEntry {
  ms: number;
  colors: Record<string, LabelColors | null>;
}

/** Color changes seen while settling, for checking transient frames. */
const timelines = new WeakMap<DashboardColors, ColorTimelineEntry[]>();

/**
 * Wait until every listed chart reports colors that hold still for
 * SETTLE_QUIET_MS, after the dashboard's delayed color sync. Every change seen
 * on the way is kept, so a color painted for a moment and then repaired is
 * still caught.
 */
async function readSettledColors(
  page: Page,
  charts: CreatedChart[],
): Promise<DashboardColors> {
  const start = Date.now();
  const timeline: ColorTimelineEntry[] = [];
  let previous = '';
  let lastChange = start;
  let current: Record<string, LabelColors | null> = {};
  while (Date.now() - start < SETTLE_TIMEOUT) {
    const entries = await Promise.all(
      charts.map(
        async c => [c.key, await readChartColors(page, c.id)] as const,
      ),
    );
    current = Object.fromEntries(entries);
    const serialized = JSON.stringify(current);
    if (serialized !== previous) {
      timeline.push({ ms: Date.now() - start, colors: current });
      previous = serialized;
      lastChange = Date.now();
    }
    const complete = entries.every(([, colors]) => colors);
    if (complete && Date.now() - lastChange >= SETTLE_QUIET_MS) {
      const settled = current as DashboardColors;
      timelines.set(settled, timeline);
      return settled;
    }
    await page.waitForTimeout(100);
  }
  throw new Error(`chart colors did not settle: ${previous}`);
}

/** Labels of one chart that share a color with another label of that chart. */
function duplicatesWithinChart(colors: LabelColors): string[][] {
  const byColor = new Map<string, string[]>();
  Object.entries(colors).forEach(([label, color]) => {
    const key = color.toLowerCase();
    byColor.set(key, [...(byColor.get(key) ?? []), label]);
  });
  return [...byColor.values()].filter(labels => labels.length > 1);
}

/** Labels painted differently in different charts. */
function inconsistentAcrossCharts(colors: DashboardColors): string[] {
  const seen = new Map<string, Set<string>>();
  Object.values(colors).forEach(chart =>
    Object.entries(chart).forEach(([label, color]) => {
      seen.set(label, (seen.get(label) ?? new Set()).add(color.toLowerCase()));
    }),
  );
  return [...seen.entries()]
    .filter(([, set]) => set.size > 1)
    .map(([label]) => label);
}

interface CheckOptions {
  /** Charts whose labels outnumber the palette; duplicates are expected. */
  skipDistinct?: string[];
  /** Labels that must be painted exactly this color everywhere. */
  pinned?: Record<string, string>;
  /**
   * Record duplicates painted while loading without failing on them, giving
   * the reason. For known gaps, so the rest of the case still guards.
   */
  knownTransientDuplicates?: string;
}

/**
 * Check the invariants, softly so a run records every case, and write the
 * screenshot and colors when LABEL_COLORS_OUTPUT_DIR is set.
 */
async function checkAndRecord(
  page: Page,
  testInfo: TestInfo,
  step: string,
  colors: DashboardColors,
  options: CheckOptions = {},
): Promise<Record<string, unknown>> {
  const duplicates = Object.fromEntries(
    Object.entries(colors)
      .filter(([key]) => !options.skipDistinct?.includes(key))
      .map(([key, chart]) => [key, duplicatesWithinChart(chart)])
      .filter(([, dups]) => dups.length > 0),
  );
  const inconsistent = inconsistentAcrossCharts(colors);
  // Duplicates painted at any point while loading, even if later repaired.
  const transientDuplicates = (timelines.get(colors) ?? []).flatMap(entry =>
    Object.entries(entry.colors)
      .filter(([key, chart]) => chart && !options.skipDistinct?.includes(key))
      .flatMap(([key, chart]) =>
        duplicatesWithinChart(chart as LabelColors).map(
          labels => `${entry.ms}ms ${key}: ${labels.join(' = ')}`,
        ),
      ),
  );
  const pinnedMismatches = Object.entries(options.pinned ?? {}).flatMap(
    ([label, color]) =>
      Object.entries(colors)
        .filter(([, chart]) => label in chart)
        .filter(
          ([, chart]) => chart[label].toLowerCase() !== color.toLowerCase(),
        )
        .map(([key, chart]) => `${key}:${label}=${chart[label]}`),
  );
  const record = {
    step,
    colors,
    duplicatesWithinChart: duplicates,
    inconsistentAcrossCharts: inconsistent,
    pinnedMismatches,
    transientDuplicates,
    timeline: timelines.get(colors) ?? [],
  };

  await page.mouse.move(0, 0);
  const screenshot = await page.screenshot({ fullPage: true });
  await testInfo.attach(`${step}.png`, {
    body: screenshot,
    contentType: 'image/png',
  });
  await testInfo.attach(`${step}.json`, {
    body: JSON.stringify(record, null, 2),
    contentType: 'application/json',
  });
  const outputDir = process.env.LABEL_COLORS_OUTPUT_DIR;
  if (outputDir) {
    mkdirSync(outputDir, { recursive: true });
    writeFileSync(join(outputDir, `${step}.png`), screenshot);
    writeFileSync(
      join(outputDir, `${step}.json`),
      JSON.stringify(record, null, 2),
    );
  }

  expect
    .soft(duplicates, `${step}: labels sharing a color within one chart`)
    .toEqual({});
  if (options.knownTransientDuplicates) {
    if (transientDuplicates.length > 0) {
      testInfo.annotations.push({
        type: `known: ${options.knownTransientDuplicates}`,
        description: `${step}: ${transientDuplicates.join('; ')}`,
      });
    }
  } else {
    expect
      .soft(
        transientDuplicates,
        `${step}: labels sharing a color within one chart while loading`,
      )
      .toEqual([]);
  }
  expect
    .soft(inconsistent, `${step}: labels painted differently across charts`)
    .toEqual([]);
  expect
    .soft(pinnedMismatches, `${step}: custom or saved label colors not applied`)
    .toEqual([]);
  return record;
}

async function loadDashboard(
  page: Page,
  fixture: Fixture,
  options: { order?: number[]; gapMs?: number; persist?: boolean } = {},
): Promise<DashboardPage> {
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  if (!options.persist) await blockColorPersistence(page);
  if (options.order) {
    await forceChartLoadOrder(page, options.order, options.gapMs);
  }
  const dashboard = new DashboardPage(page);
  await dashboard.gotoById(fixture.dashboardId);
  // No wait for the charts here: readSettledColors polls from the first
  // painted frame on, so short-lived colors are seen too.
  await dashboard.waitForLoad();
  return dashboard;
}

const byKey = (fixture: Fixture, key: string) => {
  const chart = fixture.charts.find(c => c.key === key);
  if (!chart) throw new Error(`no chart ${key}`);
  return chart;
};
const ids = (fixture: Fixture, keys: string[]) =>
  keys.map(key => byKey(fixture, key).id);

// The dashboard from #36406: chart B adds a label ahead of A's two labels.
const ISSUE_ROWS = [
  ...chartRows('A', ['Playstation', 'Xbox']),
  ...chartRows('B', ['PC', 'Playstation', 'Xbox']),
];
const ISSUE_CHARTS: ChartDef[] = [
  { key: 'A', title: 'A: Playstation, Xbox' },
  { key: 'B', title: 'B: PC, Playstation, Xbox' },
];

testWithAssets(
  'labels of one chart stay distinct with no saved color map (#36406)',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'issue',
      rows: ISSUE_ROWS,
      charts: ISSUE_CHARTS,
      metadata: () => ({ color_scheme: 'supersetColors' }),
    });
    // No map_label_colors key (never visited) and an empty one (what a first
    // visit persists): one render apart in both orders, then back to back.
    for (const [mapState, order, gapMs] of [
      ['no-map', ['A', 'B'], RENDER_GAP_MS],
      ['no-map', ['B', 'A'], RENDER_GAP_MS],
      ['no-map', ['A', 'B'], 0],
      ['empty-map', ['A', 'B'], RENDER_GAP_MS],
      ['empty-map', ['B', 'A'], RENDER_GAP_MS],
    ] as const) {
      await setDashboardMetadata(
        page,
        fixture.dashboardId,
        mapState === 'empty-map' ? persistedColors({}) : {},
      );
      await loadDashboard(page, fixture, {
        order: ids(fixture, [...order]),
        gapMs,
      });
      const colors = await readSettledColors(page, fixture.charts);
      await checkAndRecord(
        page,
        testInfo,
        `01-${mapState}-order-${order.join('')}${gapMs ? '' : '-no-gap'}`,
        colors,
      );
    }
  },
);

testWithAssets(
  'a partial saved color map pins its labels and the rest stay distinct',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    // Playstation saved as the palette's first color: the color an unsaved
    // label of chart B would otherwise take first.
    const partialMap = { Playstation: SUPERSET_COLORS[0] };
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'partial',
      rows: ISSUE_ROWS,
      charts: ISSUE_CHARTS,
      metadata: () => ({ color_scheme: 'supersetColors' }),
    });
    for (const order of [
      ['A', 'B'],
      ['B', 'A'],
    ]) {
      await setDashboardMetadata(
        page,
        fixture.dashboardId,
        persistedColors(partialMap),
      );
      await loadDashboard(page, fixture, { order: ids(fixture, order) });
      const colors = await readSettledColors(page, fixture.charts);
      await checkAndRecord(
        page,
        testInfo,
        `02-partial-map-order-${order.join('')}`,
        colors,
        { pinned: partialMap },
      );
    }
  },
);

testWithAssets(
  'a full saved color map is rendered exactly, in any load order',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    // Deliberately not palette order.
    const fullMap = {
      PC: SUPERSET_COLORS[3],
      Playstation: SUPERSET_COLORS[5],
      Xbox: SUPERSET_COLORS[1],
    };
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'full',
      rows: ISSUE_ROWS,
      charts: ISSUE_CHARTS,
      metadata: () => ({ color_scheme: 'supersetColors' }),
    });
    for (const order of [
      ['A', 'B'],
      ['B', 'A'],
    ]) {
      await setDashboardMetadata(
        page,
        fixture.dashboardId,
        persistedColors(fullMap),
      );
      await loadDashboard(page, fixture, { order: ids(fixture, order) });
      const colors = await readSettledColors(page, fixture.charts);
      await checkAndRecord(
        page,
        testInfo,
        `03-full-map-order-${order.join('')}`,
        colors,
        { pinned: fullMap },
      );
    }
  },
);

testWithAssets(
  'custom label colors win, and other labels avoid them',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    // Xbox forced to the palette's first color, which chart C's first label
    // would take by default.
    const labelColors = { Xbox: SUPERSET_COLORS[0] };
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'custom',
      rows: [...ISSUE_ROWS, ...chartRows('C', ['Nintendo', 'Sega'])],
      charts: [...ISSUE_CHARTS, { key: 'C', title: 'C: Nintendo, Sega' }],
      metadata: () => ({
        color_scheme: 'supersetColors',
        label_colors: labelColors,
      }),
    });
    for (const order of [
      ['A', 'B', 'C'],
      ['C', 'B', 'A'],
    ]) {
      await setDashboardMetadata(page, fixture.dashboardId, {});
      await loadDashboard(page, fixture, { order: ids(fixture, order) });
      const colors = await readSettledColors(page, fixture.charts);
      const record = await checkAndRecord(
        page,
        testInfo,
        `04-custom-label-colors-order-${order.join('')}`,
        colors,
        { pinned: labelColors },
      );
      // Not an invariant on master: recorded for the before/after report.
      testInfo.annotations.push({
        type: 'C reuses the forced Xbox color',
        description: `${record.step}: ${
          Object.entries(colors.C)
            .filter(
              ([, c]) => c.toLowerCase() === labelColors.Xbox.toLowerCase(),
            )
            .map(([l]) => l)
            .join(', ') || 'no'
        }`,
      });
    }
  },
);

testWithAssets(
  'charts with disjoint labels: colors per load order',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'disjoint',
      rows: [
        ...chartRows('A', ['Apple', 'Banana', 'Cherry']),
        ...chartRows('B', ['Oak', 'Pine', 'Birch']),
        ...chartRows('C', ['Red', 'Green', 'Blue']),
      ],
      charts: [
        { key: 'A', title: 'A: fruit' },
        { key: 'B', title: 'B: trees' },
        { key: 'C', title: 'C: colors' },
      ],
      metadata: () => ({ color_scheme: 'supersetColors' }),
    });
    const perOrder: Record<string, DashboardColors> = {};
    for (const order of [
      ['A', 'B', 'C'],
      ['C', 'B', 'A'],
    ]) {
      await setDashboardMetadata(page, fixture.dashboardId, {});
      await loadDashboard(page, fixture, { order: ids(fixture, order) });
      const colors = await readSettledColors(page, fixture.charts);
      perOrder[order.join('')] = colors;
      await checkAndRecord(
        page,
        testInfo,
        `05-disjoint-order-${order.join('')}`,
        colors,
      );
    }
    // Recorded, not asserted: with no saved map, whether a chart's colors
    // depend on which other chart rendered first.
    const [first, second] = Object.values(perOrder);
    const orderDependent = Object.keys(first).filter(
      key => JSON.stringify(first[key]) !== JSON.stringify(second[key]),
    );
    testInfo.annotations.push({
      type: 'charts whose colors change with load order',
      description: orderDependent.join(', ') || 'none',
    });
  },
);

testWithAssets(
  'more labels than the palette has colors',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    const many = Array.from(
      { length: 13 },
      (_, i) => `L${String(i + 1).padStart(2, '0')}`,
    );
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'wrap',
      rows: [
        ...chartRows('A', many),
        ...chartRows('B', ['New1', 'L01', 'New2', 'L12']),
      ],
      charts: [
        { key: 'A', title: 'A: 13 labels', colorScheme: 'd3Category10' },
        { key: 'B', title: 'B: 2 new + L01, L12', colorScheme: 'd3Category10' },
      ],
      metadata: () => ({ color_scheme: 'd3Category10' }),
    });
    for (const order of [
      ['A', 'B'],
      ['B', 'A'],
    ]) {
      await setDashboardMetadata(page, fixture.dashboardId, {});
      await loadDashboard(page, fixture, { order: ids(fixture, order) });
      const colors = await readSettledColors(page, fixture.charts);
      await checkAndRecord(
        page,
        testInfo,
        `06-wraparound-order-${order.join('')}`,
        colors,
        {
          skipDistinct: ['A'],
          // Once every palette color has an owner there is nothing left to
          // reserve, so chart B can paint a new label in an owned color until
          // the post-render sync repaints it.
          knownTransientDuplicates:
            'palette exhausted: new labels briefly share a color',
        },
      );
      const palette = new Set(D3_CATEGORY_10.map(c => c.toLowerCase()));
      const offPalette = Object.values(colors).flatMap(chart =>
        Object.values(chart).filter(c => !palette.has(c.toLowerCase())),
      );
      expect
        .soft(offPalette, 'colors outside the dashboard scheme')
        .toEqual([]);
      expect
        .soft(
          new Set(Object.values(colors.A).map(c => c.toLowerCase())).size,
          'chart A uses the whole palette',
        )
        .toBe(D3_CATEGORY_10.length);
    }
  },
);

testWithAssets(
  'chart-level color schemes on a dashboard without one, and a dashboard scheme overriding them',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    const rows = [
      ...chartRows('A', ['Playstation', 'Xbox', 'PC']),
      ...chartRows('B', ['Nintendo', 'Playstation', 'Sega']),
    ];
    const charts: ChartDef[] = [
      { key: 'A', title: 'A: supersetColors', colorScheme: 'supersetColors' },
      { key: 'B', title: 'B: bnbColors', colorScheme: 'bnbColors' },
    ];
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'schemes',
      rows,
      charts,
    });
    const superset = new Set(SUPERSET_COLORS.map(c => c.toLowerCase()));
    const bnb = new Set(BNB_COLORS.map(c => c.toLowerCase()));
    for (const order of [
      ['A', 'B'],
      ['B', 'A'],
    ]) {
      await setDashboardMetadata(page, fixture.dashboardId, {
        color_scheme: '',
      });
      await loadDashboard(page, fixture, { order: ids(fixture, order) });
      const colors = await readSettledColors(page, fixture.charts);
      await checkAndRecord(
        page,
        testInfo,
        `07a-chart-schemes-order-${order.join('')}`,
        colors,
      );
      // A chart's labels that no other chart shows use its own scheme.
      expect
        .soft(
          ['Xbox', 'PC'].filter(l => !superset.has(colors.A[l].toLowerCase())),
          'A unique labels off supersetColors',
        )
        .toEqual([]);
      expect
        .soft(
          ['Nintendo', 'Sega'].filter(l => !bnb.has(colors.B[l].toLowerCase())),
          'B unique labels off bnbColors',
        )
        .toEqual([]);
    }

    await setDashboardMetadata(page, fixture.dashboardId, {
      color_scheme: 'bnbColors',
    });
    await loadDashboard(page, fixture, { order: ids(fixture, ['A', 'B']) });
    const colors = await readSettledColors(page, fixture.charts);
    await checkAndRecord(page, testInfo, '07b-dashboard-scheme-bnb', colors);
    const offScheme = Object.values(colors).flatMap(chart =>
      Object.values(chart).filter(c => !bnb.has(c.toLowerCase())),
    );
    expect
      .soft(offScheme, 'dashboard scheme overrides chart schemes')
      .toEqual([]);
  },
);

testWithAssets(
  'a chart in a tab opened later keeps its labels distinct',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    for (const [variant, defs] of [
      ['A-first', ISSUE_CHARTS],
      ['B-first', [...ISSUE_CHARTS].reverse()],
    ] as const) {
      const fixture = await createFixture(page, testAssets, testInfo, {
        name: `tabs_${variant}`,
        rows: ISSUE_ROWS,
        charts: [...defs],
        layout: tabsLayout,
        metadata: () => ({ color_scheme: 'supersetColors' }),
      });
      const [first, second] = fixture.charts;
      const dashboard = await loadDashboard(page, fixture);
      const firstColors = await readSettledColors(page, [first]);
      await checkAndRecord(
        page,
        testInfo,
        `08-tabs-${variant}-1-default-tab`,
        firstColors,
      );
      await dashboard.switchDashboardTab(second.title);
      const secondColors = await readSettledColors(page, [second]);
      // Back to the first tab so both charts are mounted for the cross check.
      await dashboard.switchDashboardTab(first.title);
      const all = await readSettledColors(page, fixture.charts);
      await dashboard.switchDashboardTab(second.title);
      await checkAndRecord(page, testInfo, `08-tabs-${variant}-2-second-tab`, {
        ...all,
        [second.key]: secondColors[second.key],
      });
    }
  },
);

testWithAssets(
  'labels a native filter brings in after load stay distinct',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 3);
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'filter',
      rows: [
        ...chartRows('A', ['Playstation', 'Xbox'], 'g1'),
        ...chartRows('A', ['PC', 'Playstation', 'Xbox'], 'g2'),
        ...chartRows('B', ['Nintendo', 'Xbox', 'Sega'], 'other'),
      ],
      charts: [
        { key: 'A', title: 'A: filtered by grp' },
        { key: 'B', title: 'B: not filtered' },
      ],
      metadata: (charts, datasetId) => {
        const [a, b] = charts;
        const filter = buildSelectFilter({
          datasetId,
          column: 'grp',
          chartsInScope: [a.id],
          name: 'grp',
          defaultValue: 'g1',
        });
        return {
          ...buildFilterJsonMetadata({
            chartsInScope: [a.id, b.id],
            nativeFilters: [filter],
          }),
          // Keep chart B out of the filter's scope so its labels never change.
          native_filter_configuration: [
            { ...filter, scope: { rootPath: ['ROOT_ID'], excluded: [b.id] } },
          ],
          color_scheme: 'supersetColors',
        };
      },
    });
    const dashboard = await loadDashboard(page, fixture, {
      order: ids(fixture, ['A', 'B']),
    });
    const before = await readSettledColors(page, fixture.charts);
    await checkAndRecord(page, testInfo, '09-filter-1-g1', before);

    const filterBar = await dashboard.waitForFilterBar();
    await filterBar.selectOption('g2');
    await filterBar.apply();
    await expect
      .poll(async () =>
        Object.keys(
          (await readChartColors(page, byKey(fixture, 'A').id)) ?? {},
        ),
      )
      .toContain('PC');
    const after = await readSettledColors(page, fixture.charts);
    await checkAndRecord(page, testInfo, '09-filter-2-g2', after);
    // Labels already on screen keep their colors when new ones arrive.
    expect
      .soft(
        ['Playstation', 'Xbox'].filter(l => after.A[l] !== before.A[l]),
        'existing labels recolored by the filter change',
      )
      .toEqual([]);
  },
);

testWithAssets(
  'the color map a load persists renders the same on every reload',
  async ({ page, testAssets }, testInfo) => {
    testWithAssets.setTimeout(TIMEOUT.SLOW_TEST * 4);
    const fixture = await createFixture(page, testAssets, testInfo, {
      name: 'persist',
      rows: ISSUE_ROWS,
      charts: ISSUE_CHARTS,
      metadata: () => ({ color_scheme: 'supersetColors' }),
    });
    await setDashboardMetadata(page, fixture.dashboardId, {});
    const dashboard = await loadDashboard(page, fixture, {
      order: ids(fixture, ['A', 'B']),
      persist: true,
    });
    const first = await readSettledColors(page, fixture.charts);
    await checkAndRecord(page, testInfo, '10-persist-1-first-load', first);

    // Leaving the dashboard client-side unmounts it, which persists the map.
    const persisted = page.waitForResponse(
      r =>
        r.url().includes(`/api/v1/dashboard/${fixture.dashboardId}/colors`) &&
        r.request().method() === 'PUT',
      { timeout: TIMEOUT.API_RESPONSE },
    );
    await page.evaluate(() => window.dispatchEvent(new Event('beforeunload')));
    await persisted.catch(() => undefined);
    await dashboard.waitForLoad();
    const metadata = await getDashboardMetadata(page, fixture.dashboardId);
    const savedMap = (metadata.map_label_colors ?? {}) as LabelColors;
    const savedPerChart: DashboardColors = Object.fromEntries(
      Object.entries(first).map(([key, chart]) => [
        key,
        Object.fromEntries(
          Object.keys(chart)
            .filter(label => label in savedMap)
            .map(label => [label, savedMap[label]]),
        ),
      ]),
    );
    const savedDuplicates = Object.fromEntries(
      Object.entries(savedPerChart)
        .map(([key, chart]) => [key, duplicatesWithinChart(chart)])
        .filter(([, dups]) => dups.length > 0),
    );
    testInfo.annotations.push({
      type: 'persisted map_label_colors',
      description: JSON.stringify(savedMap),
    });
    const outputDir = process.env.LABEL_COLORS_OUTPUT_DIR;
    if (outputDir) {
      writeFileSync(
        join(outputDir, '10-persist-saved-map.json'),
        JSON.stringify({ savedMap, savedDuplicates }, null, 2),
      );
    }
    expect
      .soft(savedDuplicates, 'persisted map gives one chart a color twice')
      .toEqual({});

    const reloads: DashboardColors[] = [];
    for (const [i, order] of [
      ['A', 'B'],
      ['B', 'A'],
    ].entries()) {
      await loadDashboard(page, fixture, { order: ids(fixture, order) });
      const colors = await readSettledColors(page, fixture.charts);
      reloads.push(colors);
      await checkAndRecord(
        page,
        testInfo,
        `10-persist-${i + 2}-reload-order-${order.join('')}`,
        colors,
        { pinned: savedMap },
      );
    }
    // Only meaningful when a map was actually saved: a first visit persists
    // the map read at load time, which is empty for a dashboard that had
    // none, so later loads still color in render order.
    if (Object.keys(savedMap).length > 0) {
      expect
        .soft(reloads[1], 'reloads in different orders render the same colors')
        .toEqual(reloads[0]);
    } else {
      testInfo.annotations.push({
        type: 'known: an empty map_label_colors was persisted',
        description: `colors follow render order: ${JSON.stringify(reloads)}`,
      });
    }
  },
);
