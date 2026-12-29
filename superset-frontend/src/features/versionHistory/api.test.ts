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
import fetchMock from 'fetch-mock';
import {
  createChartFromSnapshot,
  createDashboardFromSnapshot,
  fetchActivity,
  fetchDashboardHydrationData,
  fetchDashboardRestoreRemovalCount,
  restoreVersion,
} from './api';
import type {
  ChartVersionSnapshot,
  DashboardVersionSnapshot,
  VersionMeta,
} from './types';

const versionMeta: VersionMeta = {
  version_uuid: 'version-uuid',
  version_number: 3,
  transaction_id: 12,
  operation_type: 'update',
  issued_at: '2025-12-05T17:18:00',
  changed_by: null,
  changes: [],
};

const positions = {
  ROOT_ID: { type: 'ROOT', id: 'ROOT_ID', children: ['GRID_ID'] },
  'CHART-abc': {
    type: 'CHART',
    id: 'CHART-abc',
    children: [],
    meta: { chartId: 101, uuid: 'chart-101-uuid', width: 4, height: 50 },
  },
};

const snapshot: DashboardVersionSnapshot = {
  dashboard_title: 'Sales overview',
  position_json: JSON.stringify(positions),
  json_metadata: JSON.stringify({ color_scheme: 'supersetColors' }),
  css: '.dashboard { color: red; }',
  description: null,
  slug: null,
  certified_by: null,
  certification_details: null,
  published: true,
  theme_id: null,
  uuid: 'dash-uuid',
  _version: versionMeta,
};

const LIST_ENDPOINT = 'glob:*/api/v1/dashboard/?q=*';
const CHART_LIST_ENDPOINT = 'glob:*/api/v1/chart/?q=*';
const COPY_ENDPOINT = 'glob:*/api/v1/dashboard/42/copy/';

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

const ACTIVITY_ENDPOINT = 'glob:*/api/v1/chart/chart-uuid/activity/?*';

test('fetchActivity sends the base pagination params and omits empty filters', async () => {
  fetchMock.get(ACTIVITY_ENDPOINT, { result: [], count: 0 });

  await fetchActivity('chart', 'chart-uuid', { include: 'self', page: 2 });

  const url = new URL(fetchMock.callHistory.calls(ACTIVITY_ENDPOINT)[0].url);
  expect(url.searchParams.get('include')).toBe('self');
  expect(url.searchParams.get('page')).toBe('2');
  expect(url.searchParams.get('page_size')).toBe('25');
  // No search filter was supplied, so it must not be sent.
  expect(url.searchParams.has('q')).toBe(false);
});

test('fetchActivity forwards a trimmed q filter', async () => {
  fetchMock.get(ACTIVITY_ENDPOINT, { result: [], count: 0 });

  await fetchActivity('chart', 'chart-uuid', { q: '  revenue  ' });

  const url = new URL(fetchMock.callHistory.calls(ACTIVITY_ENDPOINT)[0].url);
  expect(url.searchParams.get('q')).toBe('revenue');
});

test('fetchActivity omits q when it is whitespace only', async () => {
  fetchMock.get(ACTIVITY_ENDPOINT, { result: [], count: 0 });

  await fetchActivity('chart', 'chart-uuid', { q: '   ' });

  const url = new URL(fetchMock.callHistory.calls(ACTIVITY_ENDPOINT)[0].url);
  expect(url.searchParams.has('q')).toBe(false);
});

test('fetchActivity returns the ETag of the live version it was read against', async () => {
  fetchMock.get(ACTIVITY_ENDPOINT, {
    body: { result: [], count: 0 },
    headers: { ETag: '"live-version"' },
  });

  const response = await fetchActivity('chart', 'chart-uuid');

  expect(response.etag).toBe('"live-version"');
});

const RESTORE_ENDPOINT =
  'glob:*/api/v1/chart/chart-uuid/versions/version-uuid/restore';

test('restoreVersion sends the ETag it is given as If-Match', async () => {
  fetchMock.post(RESTORE_ENDPOINT, { message: 'OK' });

  await restoreVersion('chart', 'chart-uuid', 'version-uuid', '"live-version"');

  const headers = new Headers(
    fetchMock.callHistory.calls(RESTORE_ENDPOINT)[0].options.headers,
  );
  expect(headers.get('If-Match')).toBe('"live-version"');
});

test('restoreVersion restores unconditionally when it has no ETag', async () => {
  fetchMock.post(RESTORE_ENDPOINT, { message: 'OK' });

  await restoreVersion('chart', 'chart-uuid', 'version-uuid');

  const headers = new Headers(
    fetchMock.callHistory.calls(RESTORE_ENDPOINT)[0].options.headers,
  );
  expect(headers.has('If-Match')).toBe(false);
});

test('createDashboardFromSnapshot copies via the source dashboard with snapshot layout', async () => {
  fetchMock.get(LIST_ENDPOINT, { result: [{ id: 42 }], count: 1 });
  fetchMock.get(CHART_LIST_ENDPOINT, { result: [{ id: 101 }], count: 1 });
  fetchMock.post(
    COPY_ENDPOINT,
    { result: { id: 77, last_modified_time: 1 } },
    { name: 'post-copy' },
  );

  const newId = await createDashboardFromSnapshot(
    'dash-uuid',
    {
      ...snapshot,
      json_metadata:
        '{"color_scheme":"supersetColors","auto_refresh_policy":{"legacy":9007199254740993},"refresh_frequency":60}',
    },
    'Sales overview (copy from Dec 5)',
  );

  expect(newId).toBe(77);
  const calls = fetchMock.callHistory.calls('post-copy');
  expect(calls).toHaveLength(1);
  const payload = JSON.parse(calls[0].options.body as string);
  expect(payload.dashboard_title).toBe('Sales overview (copy from Dec 5)');
  expect(payload.css).toBe('.dashboard { color: red; }');
  expect(payload.replace_metadata).toBe(true);
  expect(payload.json_metadata).toContain(
    '"auto_refresh_policy":{"legacy":9007199254740993}',
  );
  expect(payload.json_metadata).toContain('"refresh_frequency":60');
  // The copy endpoint derives the new dashboard's chart associations
  // from the `positions` key of json_metadata; the snapshot layout must
  // be embedded there so the fork references the snapshot's charts.
  const metadata = JSON.parse(payload.json_metadata);
  expect(metadata.color_scheme).toBe('supersetColors');
  expect(metadata.positions).toEqual(positions);
});

test('createDashboardFromSnapshot sends adjusted refresh settings over the snapshot ones', async () => {
  fetchMock.get(LIST_ENDPOINT, { result: [{ id: 42 }], count: 1 });
  fetchMock.get(CHART_LIST_ENDPOINT, { result: [{ id: 101 }], count: 1 });
  fetchMock.post(
    COPY_ENDPOINT,
    { result: { id: 78, last_modified_time: 1 } },
    { name: 'post-adjusted-copy' },
  );
  const settings = {
    auto_refresh_policy: {
      auto_refresh_allowed: true,
      maximum_refresh_interval: 3600,
    },
    refresh_frequency: 600,
  };

  await createDashboardFromSnapshot(
    'dash-uuid',
    {
      ...snapshot,
      json_metadata: JSON.stringify({
        color_scheme: 'supersetColors',
        auto_refresh_policy: {
          auto_refresh_allowed: true,
          maximum_refresh_interval: 21600,
        },
        refresh_frequency: 10,
      }),
    },
    'Sales overview (copy from Dec 5)',
    settings,
  );

  const [call] = fetchMock.callHistory.calls('post-adjusted-copy');
  const metadata = JSON.parse(
    JSON.parse(call.options.body as string).json_metadata,
  );
  expect(metadata).toMatchObject({
    ...settings,
    color_scheme: 'supersetColors',
  });
  expect(metadata.positions).toEqual(positions);
});

test('createDashboardFromSnapshot swaps deleted-chart slots for placeholders', async () => {
  const positionsWithDeleted = {
    ...positions,
    'CHART-dead': {
      type: 'CHART',
      id: 'CHART-dead',
      children: [],
      meta: { chartId: 999, uuid: 'chart-999-uuid', width: 4, height: 50 },
    },
  };
  fetchMock.get(LIST_ENDPOINT, { result: [{ id: 42 }], count: 1 });
  // Only chart 101 still resolves; 999 was deleted since the snapshot.
  fetchMock.get(CHART_LIST_ENDPOINT, { result: [{ id: 101 }], count: 1 });
  fetchMock.post(
    COPY_ENDPOINT,
    { result: { id: 79, last_modified_time: 1 } },
    { name: 'post-copy-deleted' },
  );

  await createDashboardFromSnapshot(
    'dash-uuid',
    { ...snapshot, position_json: JSON.stringify(positionsWithDeleted) },
    'Copy with deleted chart',
  );

  const calls = fetchMock.callHistory.calls('post-copy-deleted');
  const metadata = JSON.parse(
    JSON.parse(calls[0].options.body as string).json_metadata,
  );
  // The copy endpoint silently skips chart associations it cannot
  // resolve, which would leave a dead slot in the forked layout; the
  // payload must carry the same placeholder the preview renders instead
  // of the dead chart reference.
  expect(metadata.positions['CHART-dead']).toEqual({
    type: 'MARKDOWN',
    id: 'CHART-dead',
    children: [],
    meta: { width: 4, height: 50, code: 'This chart no longer exists.' },
  });
  expect(metadata.positions['CHART-abc']).toEqual(positions['CHART-abc']);
});

test('createDashboardFromSnapshot sends an explicit empty layout, not no layout', async () => {
  fetchMock.get(LIST_ENDPOINT, { result: [{ id: 42 }], count: 1 });
  fetchMock.post(
    COPY_ENDPOINT,
    { result: { id: 78, last_modified_time: 1 } },
    { name: 'post-copy-empty' },
  );

  await createDashboardFromSnapshot(
    'dash-uuid',
    { ...snapshot, position_json: null, json_metadata: null, css: null },
    'Bare copy',
  );

  const calls = fetchMock.callHistory.calls('post-copy-empty');
  const payload = JSON.parse(calls[0].options.body as string);
  expect(payload.css).toBe('');
  // `positions` must be present even when the snapshot had no layout: the
  // copy endpoint rebuilds layout and chart associations from this key, so
  // omitting it leaves the fork carrying the *source's current* charts —
  // today's dashboard under a historical name.
  expect(JSON.parse(payload.json_metadata)).toEqual({ positions: {} });
});

test('createDashboardFromSnapshot rejects when the source dashboard is gone', async () => {
  fetchMock.get(LIST_ENDPOINT, { result: [], count: 0 });

  await expect(
    createDashboardFromSnapshot('dash-uuid', snapshot, 'Orphan copy'),
  ).rejects.toThrow('No dashboard found for uuid dash-uuid');
});

test('createChartFromSnapshot rejects a version with no viz type or dataset', async () => {
  // Every version-table column is nullable — a row written for a delete
  // carries nulls throughout. Posting it would fail validation server-side
  // with a message the user cannot act on.
  const chartSnapshot = {
    slice_name: 'Sales',
    params: null,
    viz_type: null,
    query_context: null,
    description: null,
    cache_timeout: null,
    datasource_id: null,
    datasource_type: null,
    uuid: 'chart-uuid',
    _version: versionMeta,
  } as ChartVersionSnapshot;

  await expect(
    createChartFromSnapshot(chartSnapshot, 'Sales (copy)'),
  ).rejects.toThrow(/does not record a visualization type and dataset/);
  expect(fetchMock.callHistory.calls('glob:*/api/v1/chart/')).toHaveLength(0);
});

test.each([0, 2])(
  'fetches the current restore removal count: %s',
  async count => {
    const endpoint =
      'glob:*/api/v1/dashboard/dash/versions/saved/?include_restore_impact=true';
    fetchMock.get(endpoint, {
      result: { _restore_impact: { removed_chart_count: count } },
    });
    await expect(
      fetchDashboardRestoreRemovalCount('dash', 'saved'),
    ).resolves.toBe(count);
  },
);

test.each([undefined, null, '2', -1, 1.5])(
  'rejects an invalid restore count: %s',
  async count => {
    fetchMock.get(
      'glob:*/api/v1/dashboard/dash/versions/saved/?include_restore_impact=true',
      {
        result: { _restore_impact: { removed_chart_count: count } },
      },
    );
    await expect(
      fetchDashboardRestoreRemovalCount('dash', 'saved'),
    ).rejects.toThrow('Invalid restore impact response');
  },
);

test('bounds a stalled restore-impact request so confirmation can recover', async () => {
  jest.useFakeTimers();
  try {
    fetchMock.get(
      'glob:*/api/v1/dashboard/dash/versions/saved/?include_restore_impact=true',
      () => new Promise(() => {}),
    );
    let failure: unknown;
    const request = fetchDashboardRestoreRemovalCount('dash', 'saved').catch(
      error => {
        failure = error;
      },
    );
    await jest.advanceTimersByTimeAsync(10000);
    expect(failure).toMatchObject({ statusText: 'timeout' });
    await request;
  } finally {
    jest.useRealTimers();
  }
});

test('live hydration after preview or restore keeps unchecked policy integers and numeric chart IDs', async () => {
  const digits = `1${'0'.repeat(400)}`;
  const legacy = `[9007199254740993,${digits},false]`;
  fetchMock.get('glob:*/api/v1/dashboard/42?q=*', {
    result: {
      id: 42,
      json_metadata: `{"auto_refresh_policy":{"legacy":${legacy}},"timed_refresh_immune_slices":[123]}`,
    },
  });
  fetchMock.get('glob:*/api/v1/dashboard/42/charts', { result: [] });
  const { dashboard } = await fetchDashboardHydrationData(42);
  expect(JSON.stringify(dashboard.metadata.auto_refresh_policy)).toBe(
    `{"legacy":${legacy}}`,
  );
  expect(dashboard.metadata.timed_refresh_immune_slices).toEqual([123]);
});
