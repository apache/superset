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
 * The parts of the thumbnail capture that decide what gets captured and which
 * files get written, kept apart from the browser so Jest can test them.
 */

export interface ExampleChart {
  id: number;
  sliceName: string;
  vizType: string;
}

/** GETs an API path and returns its parsed body, or throws if it failed. */
export type GetJson = (endpoint: string) => Promise<unknown>;

export type ColorScheme = 'light' | 'dark';

/** UUID the examples database is created with (EXAMPLES_DB_UUID). */
const EXAMPLES_DB_UUID = 'a2dc77af-e654-49bb-b321-40f6b559a1ee';
const PAGE_SIZE = 100;

async function fetchAll<T>(
  getJson: GetJson,
  endpoint: string,
  filters = '',
): Promise<T[]> {
  const rows: T[] = [];
  for (let page = 0; ; page += 1) {
    const q = encodeURIComponent(
      `(${filters}page_size:${PAGE_SIZE},page:${page})`,
    );
    const { result } = (await getJson(`${endpoint}?q=${q}`)) as { result: T[] };
    rows.push(...result);
    if (result.length < PAGE_SIZE) return rows;
  }
}

/**
 * Lists the charts on every dashboard whose dataset is in the examples
 * database, so charts over any other data never become a thumbnail.
 * Dashboards whose charts can't be read come back in `failures`.
 */
export async function discoverExampleCharts(
  getJson: GetJson,
): Promise<{ charts: ExampleChart[]; failures: string[] }> {
  const databases = await fetchAll<{
    id: number;
    uuid?: string;
    database_name: string;
  }>(getJson, 'api/v1/database/');
  const examplesDb =
    databases.find(({ uuid }) => uuid === EXAMPLES_DB_UUID) ??
    databases.find(({ database_name: name }) => name === 'examples');
  if (!examplesDb) {
    throw new Error('No examples database found; are the examples loaded?');
  }
  const datasets = await fetchAll<{ id: number }>(
    getJson,
    'api/v1/dataset/',
    `filters:!((col:database,opr:rel_o_m,value:${examplesDb.id})),`,
  );
  const exampleDatasources = new Set(datasets.map(({ id }) => `${id}__table`));

  const dashboards = await fetchAll<{ id: number; dashboard_title?: string }>(
    getJson,
    'api/v1/dashboard/',
  );
  const charts = new Map<number, ExampleChart>();
  const failures: string[] = [];
  for (const { id, dashboard_title: title } of dashboards) {
    try {
      const { result } = (await getJson(`api/v1/dashboard/${id}/charts`)) as {
        result: {
          id?: number;
          slice_name?: string;
          form_data?: { viz_type?: string; datasource?: string };
        }[];
      };
      result.forEach(({ id: chartId, slice_name: sliceName, form_data }) => {
        const vizType = form_data?.viz_type;
        if (
          chartId &&
          sliceName &&
          vizType &&
          exampleDatasources.has(form_data?.datasource ?? '')
        ) {
          charts.set(chartId, { id: chartId, sliceName, vizType });
        }
      });
    } catch (error) {
      failures.push(`dashboard ${id} (${title ?? 'untitled'}): ${error}`);
    }
  }
  return { charts: [...charts.values()], failures };
}

/**
 * Checks that the page really switches theme with the system color scheme,
 * going by the theme mode the app reports rather than by comparing captures:
 * the capture paints its own page background, so a light chart on a dark page
 * would look like a dark render.
 *
 * Returns whether dark images can be captured, and throws if even the light
 * scheme renders dark, since every light image would then be wrong.
 */
export async function canCaptureDark(
  readThemeMode: (colorScheme: ColorScheme) => Promise<string | null>,
): Promise<boolean> {
  const light = await readThemeMode('light');
  if (light !== 'light') {
    throw new Error(
      `The light color scheme rendered a "${light}" theme; set THEME_DEFAULT_MODE to "system" before capturing`,
    );
  }
  return (await readThemeMode('dark')) === 'dark';
}

const CARTO = 'https://basemaps.cartocdn.com';
const LIGHT_CARTO_STYLE =
  /^https:\/\/basemaps\.cartocdn\.com\/gl\/(?:positron|voyager)-gl-style\/style\.json(?:\?.*)?$/;
const LIGHT_RASTER_TILE =
  /^https:\/\/(?:(?:[abc]\.)?tile\.openstreetmap\.org|(?:[a-d]\.)?basemaps\.cartocdn\.com\/(?:light_all|rastertiles\/voyager))\/(\d+)\/(\d+)\/(\d+)(@2x)?\.png$/;

/**
 * Map charts keep the base map saved with the chart in either theme, so their
 * dark captures would show a light map next to dark chrome. Returns the CARTO
 * Dark Matter equivalent of a light base-map request (keyless, like the light
 * ones), or null for any other URL, so the capture can swap it in for dark
 * images only.
 */
export function darkBaseMapUrl(url: string): string | null {
  if (LIGHT_CARTO_STYLE.test(url)) {
    return `${CARTO}/gl/dark-matter-gl-style/style.json`;
  }
  const tile = url.match(LIGHT_RASTER_TILE);
  if (tile) {
    const [, z, x, y, retina = ''] = tile;
    return `${CARTO}/dark_all/${z}/${x}/${y}${retina}.png`;
  }
  return null;
}
