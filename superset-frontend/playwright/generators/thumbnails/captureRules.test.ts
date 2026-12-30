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
import {
  canCaptureDark,
  darkBaseMapUrl,
  discoverExampleCharts,
  GetJson,
} from './captureRules';

const EXAMPLES_UUID = 'a2dc77af-e654-49bb-b321-40f6b559a1ee';

/** Serves list endpoints page by page, and throws for paths it has no body for. */
const api = (bodies: Record<string, unknown[]>): jest.Mock =>
  jest.fn(async (endpoint: string) => {
    const [path, query = ''] = endpoint.split('?q=');
    if (!(path in bodies)) throw new Error(`GET ${path} returned 500`);
    const page = /page:(\d+)/.exec(decodeURIComponent(query));
    const start = page ? Number(page[1]) * 100 : 0;
    return {
      result: page ? bodies[path].slice(start, start + 100) : bodies[path],
    };
  });

const chart = (id: number, datasource?: string) => ({
  id,
  slice_name: `Chart ${id}`,
  form_data: { viz_type: 'rose', datasource },
});

test('only takes charts whose dataset is in the examples database', async () => {
  const getJson = api({
    'api/v1/database/': [
      { id: 1, uuid: 'other', database_name: 'warehouse' },
      { id: 2, uuid: EXAMPLES_UUID, database_name: 'renamed' },
    ],
    'api/v1/dataset/': [{ id: 10 }],
    'api/v1/dashboard/': [{ id: 5 }],
    'api/v1/dashboard/5/charts': [
      chart(1, '10__table'),
      chart(2, '11__table'),
      chart(3, '10__query'),
      chart(4),
      { id: 5, slice_name: 'No access' },
    ],
  });

  const { charts, failures } = await discoverExampleCharts(getJson as GetJson);

  expect(charts).toEqual([{ id: 1, sliceName: 'Chart 1', vizType: 'rose' }]);
  expect(failures).toEqual([]);
  const datasetCall = getJson.mock.calls
    .map(([endpoint]) => decodeURIComponent(endpoint))
    .find(endpoint => endpoint.startsWith('api/v1/dataset/'));
  expect(datasetCall).toContain('(col:database,opr:rel_o_m,value:2)');
});

test('falls back to the database name, and reads every page', async () => {
  const getJson = api({
    'api/v1/database/': [{ id: 2, uuid: 'x', database_name: 'examples' }],
    'api/v1/dataset/': Array.from({ length: 150 }, (_, id) => ({ id })),
    'api/v1/dashboard/': [{ id: 5 }],
    'api/v1/dashboard/5/charts': [chart(1, '149__table')],
  });

  const { charts } = await discoverExampleCharts(getJson as GetJson);

  expect(charts.map(({ id }) => id)).toEqual([1]);
});

test('reports a dashboard whose charts fail to load and keeps going', async () => {
  const getJson = api({
    'api/v1/database/': [
      { id: 2, uuid: EXAMPLES_UUID, database_name: 'examples' },
    ],
    'api/v1/dataset/': [{ id: 10 }],
    'api/v1/dashboard/': [{ id: 5, dashboard_title: 'Broken' }, { id: 6 }],
    'api/v1/dashboard/6/charts': [chart(1, '10__table')],
  });

  const { charts, failures } = await discoverExampleCharts(getJson as GetJson);

  expect(charts).toHaveLength(1);
  expect(failures).toEqual([
    'dashboard 5 (Broken): Error: GET api/v1/dashboard/5/charts returned 500',
  ]);
});

test('stops when there is no examples database', async () => {
  const getJson = api({
    'api/v1/database/': [{ id: 1, uuid: 'x', database_name: 'warehouse' }],
  });

  await expect(discoverExampleCharts(getJson as GetJson)).rejects.toThrow(
    'No examples database found',
  );
});

test('captures dark images only when the theme goes dark', async () => {
  await expect(canCaptureDark(async scheme => scheme)).resolves.toBe(true);
  await expect(canCaptureDark(async () => 'light')).resolves.toBe(false);
});

test('stops when the light scheme does not render a light theme', async () => {
  await expect(canCaptureDark(async () => 'dark')).rejects.toThrow(
    'rendered a "dark" theme',
  );
});

test('swaps light base maps for CARTO Dark Matter', () => {
  expect(
    darkBaseMapUrl(
      'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json',
    ),
  ).toBe('https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json');
  expect(darkBaseMapUrl('https://tile.openstreetmap.org/12/655/1583.png')).toBe(
    'https://basemaps.cartocdn.com/dark_all/12/655/1583.png',
  );
  expect(
    darkBaseMapUrl('https://b.basemaps.cartocdn.com/light_all/3/1/2@2x.png'),
  ).toBe('https://basemaps.cartocdn.com/dark_all/3/1/2@2x.png');
});

test('leaves other requests alone', () => {
  [
    'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json',
    'https://basemaps.cartocdn.com/dark_all/1/2/3.png',
    'https://tiles.basemaps.cartocdn.com/vectortiles/carto.streets/v1/1/2/3.mvt',
    'http://localhost:8088/api/v1/chart/data',
  ].forEach(url => expect(darkBaseMapUrl(url)).toBeNull());
});
