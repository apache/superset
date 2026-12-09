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
import { MemoryRouter } from 'react-router-dom';
import {
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import Doctor from 'src/pages/Doctor';

const mockAddDangerToast = jest.fn();
const mockAddSuccessToast = jest.fn();
const mockAddWarningToast = jest.fn();
jest.mock('src/components/MessageToasts/withToasts', () => ({
  useToasts: () => ({
    addDangerToast: mockAddDangerToast,
    addSuccessToast: mockAddSuccessToast,
    addWarningToast: mockAddWarningToast,
  }),
}));

const doctorEndpoint = 'glob:*/api/v1/doctor/';
const recentEndpoint = 'glob:*/api/v1/doctor/actions/recent';
const mockRecent = (changes: unknown[] = [], capped = false) =>
  fetchMock.get(recentEndpoint, { result: { changes, notes: [], capped } });

const renderDoctor = () =>
  render(
    <MemoryRouter>
      <Doctor />
    </MemoryRouter>,
    { useRedux: true },
  );

beforeEach(() => {
  fetchMock.removeRoutes().clearHistory();
  mockRecent();
  fetchMock.get(doctorEndpoint, {
    generated_at: '2026-12-09T00:00:00+00:00',
    results: [
      {
        status: 'warn',
        message: 'DATA_CACHE_CONFIG uses NullCache.',
        fix: 'Use RedisCache.',
        check: 'cache-backends',
        area: 'Cache',
      },
      {
        status: 'ok',
        message: 'GLOBAL_ASYNC_QUERIES is off.',
        fix: '',
        check: 'async-queries',
        area: 'Async',
      },
    ],
  });
});

afterEach(() => {
  fetchMock.removeRoutes().clearHistory();
});

test('groups results by area with status, message and fix', async () => {
  renderDoctor();

  expect(
    await screen.findByText('DATA_CACHE_CONFIG uses NullCache.'),
  ).toBeInTheDocument();
  expect(screen.getByText('Cache')).toBeInTheDocument();
  expect(screen.getByText('Async')).toBeInTheDocument();
  expect(screen.getByText('warn')).toBeInTheDocument();
  expect(screen.getByText('Fix: Use RedisCache.')).toBeInTheDocument();
  expect(
    screen.getByRole('button', { name: 'Export for review' }),
  ).toBeInTheDocument();
});

test('Refresh runs the checks again', async () => {
  renderDoctor();
  await screen.findByText('GLOBAL_ASYNC_QUERIES is off.');

  await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));

  await waitFor(() =>
    expect(fetchMock.callHistory.calls(doctorEndpoint)).toHaveLength(2),
  );
  expect(
    await screen.findByText('GLOBAL_ASYNC_QUERIES is off.'),
  ).toBeInTheDocument();
});

test('a failed export shows a toast and stays on the page', async () => {
  fetchMock.get('glob:*/api/v1/doctor/export/', 500);
  renderDoctor();
  await screen.findByText('GLOBAL_ASYNC_QUERIES is off.');

  await userEvent.click(
    screen.getByRole('button', { name: 'Export for review' }),
  );

  await waitFor(() =>
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      expect.stringContaining('Could not export the report'),
    ),
  );
  expect(screen.getByText('GLOBAL_ASYNC_QUERIES is off.')).toBeInTheDocument();
});

const action = {
  object_type: 'chart',
  object_id: 12,
  field: 'cache_timeout',
  value: 3600,
};
const record = {
  suggestion: {
    object_type: 'chart',
    object_id: 12,
    field: 'cache_timeout',
    current: 60,
    proposed: 3600,
    reason: '',
    finding_id: '',
  },
  object_uuid: 'b7a1c2d3-0000-4000-8000-000000000001',
  applied_version_uuid: 'b7a1c2d3-0000-4000-8000-000000000002',
  restore_version_uuid: 'b7a1c2d3-0000-4000-8000-000000000003',
  applied_at: '2026-12-09T01:02:03',
  log_id: 42,
};

const mockActionResult = (
  extra: Record<string, unknown> = {},
  own: string | null = '60',
) => {
  fetchMock.removeRoutes();
  mockRecent();
  fetchMock.get(doctorEndpoint, {
    generated_at: '2026-12-09T00:00:00+00:00',
    results: [
      {
        status: 'warn',
        message: 'Chart 12 misses its cache.',
        fix: '',
        details: [],
        check: 'chart-cache',
        area: 'Cache',
        action: { ...action, ...extra },
      },
    ],
  });
  // The chart API serializes cache_timeout as a string.
  fetchMock.get('glob:*/api/v1/chart/12', { result: { cache_timeout: own } });
};

test('Apply confirms old and new values, then Undo restores', async () => {
  mockActionResult();
  fetchMock.post('glob:*/api/v1/doctor/actions/apply', { result: record });
  fetchMock.post('glob:*/api/v1/doctor/actions/undo', {
    result: { value: 60 },
  });
  renderDoctor();
  await screen.findByText('Chart 12 misses its cache.');

  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  expect(
    await screen.findByText(
      'Change cache_timeout of chart 12 from 60 to 3600. You can undo it from this page.',
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      'Data served from the cache will then be up to 3600 seconds old.',
    ),
  ).toBeInTheDocument();
  const dialog = screen.getByRole('dialog');
  await userEvent.click(within(dialog).getByRole('button', { name: 'Apply' }));

  expect(
    await screen.findByText(/Applied: chart 12 cache_timeout from 60 to 3600/),
  ).toBeInTheDocument();
  // The change is listed in its own block, and the finding offers no Apply.
  expect(screen.getByText('Applied changes')).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Apply' }),
  ).not.toBeInTheDocument();
  const applyCall = fetchMock.callHistory.lastCall(
    'glob:*/api/v1/doctor/actions/apply',
  );
  expect(JSON.parse(applyCall?.options.body as string)).toEqual({
    object_type: 'chart',
    object_id: 12,
    field: 'cache_timeout',
    current: 60,
    proposed: 3600,
  });

  await userEvent.click(screen.getByRole('button', { name: 'Undo' }));

  await waitFor(() =>
    expect(mockAddSuccessToast).toHaveBeenCalledWith(
      'Restored cache_timeout to 60',
    ),
  );
  const undoCall = fetchMock.callHistory.lastCall(
    'glob:*/api/v1/doctor/actions/undo',
  );
  expect(JSON.parse(undoCall?.options.body as string)).toEqual(record);
  await waitFor(() =>
    expect(
      screen.queryByRole('button', { name: 'Undo' }),
    ).not.toBeInTheDocument(),
  );
});

test('Measure shows before and after counts or not enough data', async () => {
  mockActionResult();
  fetchMock.post('glob:*/api/v1/doctor/actions/apply', { result: record });
  fetchMock.get('glob:*/api/v1/doctor/actions/measure?*', {
    result: {
      status: 'not_enough_data',
      reason: 'Fewer than 30 requests with a known hit or miss.',
      cache_timeout: 3600,
      max_age_s: 3600,
      before: { hits: 4, misses: 6, miss_query_ms_p50: 210 },
      after: { hits: 9, misses: 1, miss_query_ms_p50: null },
    },
  });
  renderDoctor();
  await screen.findByText('Chart 12 misses its cache.');
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  await userEvent.click(
    within(await screen.findByRole('dialog')).getByRole('button', {
      name: 'Apply',
    }),
  );

  await userEvent.click(await screen.findByRole('button', { name: 'Measure' }));

  expect(
    await screen.findByText(
      'Before: 4 hits, 6 misses, median miss time 210 ms',
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText('After: 9 hits, 1 misses, median miss time unknown'),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      'Not enough data: Fewer than 30 requests with a known hit or miss.',
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      'Data served from the cache is at most 3600 seconds old, by construction of cache_timeout 3600.',
    ),
  ).toBeInTheDocument();
  const url = fetchMock.callHistory.lastCall(
    'glob:*/api/v1/doctor/actions/measure?*',
  )?.url;
  expect(url).toContain('since=2026-12-09T01%3A02%3A03');
  expect(url).toContain('object_type=chart');
  expect(url).toContain('log_id=42');
  expect(
    screen.getByText(/Before and after are adjacent windows/),
  ).toBeInTheDocument();
});

test.each([
  [
    true,
    [18.9, 56.1],
    'Hit rate 50.0% before, 87.5% after: +37.5 points, with a 95 percent interval of +18.9 to +56.1 points. The interval leaves out 0, so the hit rate changed.',
  ],
  [
    false,
    [-8.1, 83.1],
    'Hit rate 50.0% before, 87.5% after: +37.5 points, with a 95 percent interval of -8.1 to +83.1 points. Not enough evidence of a change: the interval includes 0.',
  ],
])(
  'Measure shows the hit rate change with its interval (evidence %s)',
  async (evidence, interval, text) => {
    fetchMock.removeRoutes();
    mockRecent([record]);
    fetchMock.get(doctorEndpoint, {
      generated_at: '2026-12-09T00:00:00+00:00',
      results: [],
    });
    fetchMock.get('glob:*/api/v1/doctor/actions/measure?*', {
      result: {
        status: 'ok',
        cache_timeout: 3600,
        max_age_s: 3600,
        before: { hits: 20, misses: 20, miss_query_ms_p50: 200 },
        after: { hits: 35, misses: 5, miss_query_ms_p50: 100 },
        change: {
          hit_rate: {
            before: 0.5,
            after: 0.875,
            points: 37.5,
            points_ci95: interval,
            evidence,
          },
        },
      },
    });
    renderDoctor();

    await userEvent.click(
      await screen.findByRole('button', { name: 'Measure' }),
    );

    expect(await screen.findByText(text)).toBeInTheDocument();
  },
);

test('Apply to a chart that inherits its timeout sends null as expected', async () => {
  // The chart has no own value; 900 is the one it inherits.
  mockActionResult({ current: null, effective: 900 }, null);
  fetchMock.post('glob:*/api/v1/doctor/actions/apply', { result: record });
  renderDoctor();
  await screen.findByText('Chart 12 misses its cache.');
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  expect(
    await screen.findByText(
      'Change cache_timeout of chart 12 from inherited 900 s to 3600. You can undo it from this page.',
    ),
  ).toBeInTheDocument();
  await userEvent.click(
    within(screen.getByRole('dialog')).getByRole('button', {
      name: 'Apply',
    }),
  );

  await waitFor(() =>
    expect(
      fetchMock.callHistory.lastCall('glob:*/api/v1/doctor/actions/apply'),
    ).toBeTruthy(),
  );
  const applyCall = fetchMock.callHistory.lastCall(
    'glob:*/api/v1/doctor/actions/apply',
  );
  // The own value is current and expected; effective is sent to be recorded.
  expect(JSON.parse(applyCall?.options.body as string)).toEqual({
    object_type: 'chart',
    object_id: 12,
    field: 'cache_timeout',
    current: null,
    proposed: 3600,
    expected: null,
    effective: 900,
  });
});

test('Apply shows a concurrent edit as a warning', async () => {
  mockActionResult();
  fetchMock.post('glob:*/api/v1/doctor/actions/apply', {
    result: {
      ...record,
      concurrent_edit: true,
      warning: 'Another edit was saved while this change was applied.',
    },
  });
  renderDoctor();
  await screen.findByText('Chart 12 misses its cache.');
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  await userEvent.click(
    within(await screen.findByRole('dialog')).getByRole('button', {
      name: 'Apply',
    }),
  );

  expect(
    await screen.findByText(
      'Another edit was saved while this change was applied.',
    ),
  ).toBeInTheDocument();
});

test('a change saved without a version shows its warning and no Undo', async () => {
  fetchMock.removeRoutes();
  mockRecent([
    {
      ...record,
      applied_version_uuid: '',
      restore_version_uuid: '',
      warning: 'Applied, but no new version was recorded.',
    },
  ]);
  fetchMock.get(doctorEndpoint, {
    generated_at: '2026-12-09T00:00:00+00:00',
    results: [],
  });
  renderDoctor();

  expect(
    await screen.findByText('Applied, but no new version was recorded.'),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Measure' })).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Undo' }),
  ).not.toBeInTheDocument();
});

test('says when the log scan is capped', async () => {
  fetchMock.removeRoutes();
  mockRecent([], true);
  fetchMock.get(doctorEndpoint, {
    generated_at: '2026-12-09T00:00:00+00:00',
    results: [],
  });
  renderDoctor();
  expect(
    await screen.findByText(
      'Older doctor changes may be missing: the log scan is capped.',
    ),
  ).toBeInTheDocument();
});

test('changes applied before a reload keep Undo and Measure', async () => {
  // The finding is gone after the change, so the record is listed on its own.
  fetchMock.removeRoutes();
  mockRecent([record]);
  fetchMock.get(doctorEndpoint, {
    generated_at: '2026-12-09T00:00:00+00:00',
    results: [],
  });
  fetchMock.post('glob:*/api/v1/doctor/actions/undo', {
    result: { value: 60, warning: 'An edit was reverted too.' },
  });
  renderDoctor();

  expect(await screen.findByText('Applied changes')).toBeInTheDocument();
  expect(
    screen.getByText(/Applied: chart 12 cache_timeout from 60 to 3600/),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Measure' })).toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Undo' }));

  await waitFor(() =>
    expect(screen.queryByText('Applied changes')).not.toBeInTheDocument(),
  );
  expect(mockAddWarningToast).toHaveBeenCalledWith('An edit was reverted too.');
  const undoCall = fetchMock.callHistory.lastCall(
    'glob:*/api/v1/doctor/actions/undo',
  );
  expect(JSON.parse(undoCall?.options.body as string)).toEqual(record);
});

test('lists a change edited since without Undo and says why', async () => {
  fetchMock.removeRoutes();
  mockRecent([
    {
      ...record,
      suggestion: { ...record.suggestion, current: null },
      effective: 10,
      stale: true,
    },
  ]);
  fetchMock.get(doctorEndpoint, {
    generated_at: '2026-12-09T00:00:00+00:00',
    results: [],
  });
  renderDoctor();

  expect(
    await screen.findByText(
      /Applied: chart 12 cache_timeout from inherited 10 s to 3600/,
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      'This chart changed after the change was applied, so Undo is not offered.',
    ),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'Undo' }),
  ).not.toBeInTheDocument();
});

test('a refused apply shows the server message in a toast', async () => {
  mockActionResult();
  fetchMock.post('glob:*/api/v1/doctor/actions/apply', {
    status: 409,
    body: { message: 'cache_timeout is now 120, not 60.' },
  });
  renderDoctor();
  await screen.findByText('Chart 12 misses its cache.');
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  await userEvent.click(
    within(await screen.findByRole('dialog')).getByRole('button', {
      name: 'Apply',
    }),
  );

  await waitFor(() =>
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      'Could not apply the change: cache_timeout is now 120, not 60.',
    ),
  );
  expect(
    screen.queryByRole('button', { name: 'Undo' }),
  ).not.toBeInTheDocument();
});
