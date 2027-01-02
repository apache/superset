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
  fetchTimeRange,
  formatResolvedTimeRange,
  isEmptyResolvedTimeRange,
  parseTimeRangeDatasource,
} from '@superset-ui/core';
import {
  buildTimeRangeString,
  formatTimeRange,
  formatTimeRangeComparison,
} from '../../src/time-comparison/fetchTimeRange';

beforeAll(() => fetchMock.mockGlobal());
afterAll(() => fetchMock.hardReset());

afterEach(() => fetchMock.clearHistory().removeRoutes());

test('generates proper time range string', () => {
  expect(
    buildTimeRangeString('2010-07-30T00:00:00', '2020-07-30T00:00:00'),
  ).toBe('2010-07-30T00:00:00 : 2020-07-30T00:00:00');
  expect(buildTimeRangeString('', '2020-07-30T00:00:00')).toBe(
    ' : 2020-07-30T00:00:00',
  );
  expect(buildTimeRangeString('', '')).toBe(' : ');
});

test('generates a readable time range', () => {
  expect(formatTimeRange('Last 7 days')).toBe('Last 7 days');
  expect(formatTimeRange('No filter')).toBe('No filter');
  expect(formatTimeRange('Yesterday : Tomorrow')).toBe(
    'Yesterday ≤ col < Tomorrow',
  );
  expect(formatTimeRange('2010-07-30T00:00:00 : 2020-07-30T00:00:00')).toBe(
    '2010-07-30 ≤ col < 2020-07-30',
  );
  expect(formatTimeRange('2010-07-30T01:00:00 : ')).toBe(
    '2010-07-30T01:00:00 ≤ col < ∞',
  );
  expect(formatTimeRange(' : 2020-07-30T00:00:00')).toBe(
    '-∞ ≤ col < 2020-07-30',
  );
  expect(formatTimeRange('')).toBe('');
});

test('formatTimeRange applies an optional D3 date format to both endpoints without reinterpreting the timezone', () => {
  // jest.config.js pins the test runner to America/New_York, so if the
  // implementation ever parsed these naive ISO strings as local time
  // instead of UTC, the formatted date/time below would shift.
  expect(
    formatTimeRange(
      '2019-01-14T23:30:00 : 2019-01-21T08:15:00',
      'col',
      '%Y-%m-%d %H:%M',
    ),
  ).toBe('2019-01-14 23:30 ≤ col < 2019-01-21 08:15');

  expect(
    formatTimeRange(
      '2019-01-14T01:32:10 : 2019-01-21T01:32:10',
      'col',
      '%d-%m-%Y %H:%M:%S',
    ),
  ).toBe('14-01-2019 01:32:10 ≤ col < 21-01-2019 01:32:10');
});

test('formatTimeRange preserves the -∞/∞ placeholders when a date format is set', () => {
  expect(formatTimeRange('2019-01-14T00:00:00 : ', 'col', '%d-%m-%Y')).toBe(
    '14-01-2019 ≤ col < ∞',
  );
  expect(formatTimeRange(' : 2019-01-21T00:00:00', 'col', '%d-%m-%Y')).toBe(
    '-∞ ≤ col < 21-01-2019',
  );
});

test('formatTimeRange leaves human-readable values untouched even when a date format is set', () => {
  expect(formatTimeRange('Last week', 'col', '%d-%m-%Y')).toBe('Last week');
  expect(formatTimeRange('No filter', 'col', '%d-%m-%Y')).toBe('No filter');
  expect(formatTimeRange('Yesterday : Tomorrow', 'col', '%d-%m-%Y')).toBe(
    'Yesterday ≤ col < Tomorrow',
  );
});

test('returns a formatted time range from response', async () => {
  fetchMock.get('glob:*/api/v1/time_range/?q=%27Last+day%27', {
    result: [
      {
        since: '2021-04-13T00:00:00',
        until: '2021-04-14T00:00:00',
        timeRange: 'Last day',
      },
    ],
  });

  const timeRange = await fetchTimeRange('Last day', 'temporal_col');
  expect(timeRange).toEqual({
    value: '2021-04-13 ≤ temporal_col < 2021-04-14',
    isEmpty: false,
  });
});

test('fetchTimeRange sends the dataset so the range uses its clock', async () => {
  fetchMock.get(
    'glob:*/api/v1/time_range/?q=%27Last+day%27&datasource_id=7&datasource_type=table',
    {
      result: [
        {
          since: '2021-04-13T00:00:00',
          until: '2021-04-14T00:00:00',
          timeRange: 'Last day',
        },
      ],
    },
  );

  const timeRange = await fetchTimeRange(
    'Last day',
    'temporal_col',
    undefined,
    undefined,
    {
      id: 7,
      type: 'table',
    },
  );
  expect(timeRange).toEqual({
    value: '2021-04-13 ≤ temporal_col < 2021-04-14',
    isEmpty: false,
  });
});

test.each([
  {
    description: 'identical timestamps',
    since: '2021-04-13T00:00:00',
    until: '2021-04-13T00:00:00',
    isEmpty: true,
  },
  {
    description: 'identical timestamps with microseconds',
    since: '2021-04-13T00:00:00.000001',
    until: '2021-04-13T00:00:00.000001',
    isEmpty: true,
  },
  {
    description: 'timestamps differing only in microseconds',
    since: '2021-04-13T00:00:00.000001',
    until: '2021-04-13T00:00:00.000002',
    isEmpty: false,
  },
  {
    description: 'an open start',
    since: '',
    until: '2021-04-13T00:00:00',
    isEmpty: false,
  },
  {
    description: 'an open end',
    since: '2021-04-13T00:00:00',
    until: '',
    isEmpty: false,
  },
  {
    description: 'two open endpoints',
    since: '',
    until: '',
    isEmpty: false,
  },
])(
  'flags an evaluated range as empty with $description',
  async ({ since, until, isEmpty }) => {
    fetchMock.get('glob:*/api/v1/time_range/*', {
      result: [{ since, until, timeRange: 'today : today' }],
    });

    expect(await fetchTimeRange('today : today')).toMatchObject({ isEmpty });
  },
);

test('returns a formatted time range from response using a custom date format', async () => {
  fetchMock.get('glob:*/api/v1/time_range/?q=%27Last+day%27', {
    result: [
      {
        since: '2021-04-13T00:00:00',
        until: '2021-04-14T00:00:00',
        timeRange: 'Last day',
      },
    ],
  });

  const timeRange = await fetchTimeRange(
    'Last day',
    'temporal_col',
    undefined,
    '%d/%m/%Y',
  );
  expect(timeRange).toEqual({
    value: '13/04/2021 ≤ temporal_col < 14/04/2021',
    isEmpty: false,
  });
});

test('returns a formatted time range from empty response', async () => {
  fetchMock.get('glob:*/api/v1/time_range/?q=%27Last+day%27', {
    result: [],
  });

  const timeRange = await fetchTimeRange('Last day');
  expect(timeRange).toEqual({
    value: '-∞ ≤ col < ∞',
    isEmpty: false,
  });
});

test('returns a formatted error message from response', async () => {
  const getTimeRangeUrl = 'glob:*/api/v1/time_range/?q=%27Last+day%27';
  fetchMock.get(
    getTimeRangeUrl,
    {
      throws: new Response(JSON.stringify({ message: 'Network error' })),
    },
    { name: getTimeRangeUrl },
  );
  let timeRange = await fetchTimeRange('Last day');
  expect(timeRange).toEqual({
    error: 'Network error',
  });

  fetchMock.removeRoute(getTimeRangeUrl);
  fetchMock.get(
    getTimeRangeUrl,
    {
      throws: new Error('Internal Server Error'),
    },
    { name: getTimeRangeUrl },
  );
  timeRange = await fetchTimeRange('Last day');
  expect(timeRange).toEqual({
    error: 'Internal Server Error',
  });

  fetchMock.removeRoute(getTimeRangeUrl);
  fetchMock.get(
    getTimeRangeUrl,
    {
      throws: new Response(JSON.stringify({ statusText: 'Network error' }), {
        statusText: 'Network error',
      }),
    },
    { name: getTimeRangeUrl },
  );
  timeRange = await fetchTimeRange('Last day');
  expect(timeRange).toEqual({
    error: 'Network error',
  });
});

test('fetchTimeRange with shift', async () => {
  fetchMock.getOnce(
    'glob:*/api/v1/time_range/?q=!((timeRange:%27Last+day%27),(shift%3A%27last%20month%27%2CtimeRange%3A%27Last%20day%27))',
    {
      result: [
        {
          since: '2021-04-13T00:00:00',
          until: '2021-04-14T00:00:00',
          timeRange: 'Last day',
          shift: null,
        },
        {
          since: '2021-03-13T00:00:00',
          until: '2021-03-14T00:00:00',
          timeRange: 'Last day',
          shift: 'last month',
        },
      ],
    },
  );

  const timeRange = await fetchTimeRange('Last day', 'temporal_col', [
    'last month',
  ]);

  expect(timeRange).toEqual({
    value: [
      'temporal_col: 2021-04-13 to 2021-04-14 vs\n  2021-03-13 to 2021-03-14',
    ],
    isEmpty: false,
  });
});

test('fetchTimeRange with shift flags a comparison range that collapses to empty', async () => {
  fetchMock.getOnce('glob:*/api/v1/time_range/*', {
    result: [
      {
        since: '2023-03-30T00:00:00',
        until: '2023-03-31T00:00:00',
        timeRange: '2023-03-30 : 2023-03-31',
        shift: null,
      },
      {
        since: '2023-02-28T00:00:00',
        until: '2023-02-28T00:00:00',
        timeRange: '2023-03-30 : 2023-03-31',
        shift: '1 month ago',
      },
    ],
  });

  const timeRange = await fetchTimeRange(
    '2023-03-30 : 2023-03-31',
    'temporal_col',
    ['1 month ago'],
  );

  expect(timeRange).toMatchObject({ isEmpty: true });
});

test('formatTimeRangeComparison', () => {
  expect(
    formatTimeRangeComparison(
      '2021-04-13T00:00:00 : 2021-04-14T00:00:00',
      '2021-03-13T00:00:00 : 2021-03-14T00:00:00',
    ),
  ).toEqual('col: 2021-04-13 to 2021-04-14 vs\n  2021-03-13 to 2021-03-14');

  expect(
    formatTimeRangeComparison(
      '2021-04-13T00:00:00 : 2021-04-14T00:00:00',
      '2021-03-13T00:00:00 : 2021-03-14T00:00:00',
      'col_name',
    ),
  ).toEqual(
    'col_name: 2021-04-13 to 2021-04-14 vs\n  2021-03-13 to 2021-03-14',
  );
});

test('formatResolvedTimeRange formats a resolved range as the "Actual time range" text', () => {
  expect(
    formatResolvedTimeRange({
      since: '2025-05-24T00:00:00',
      until: '2025-05-31T00:00:00',
    }),
  ).toBe('2025-05-24 ≤ col < 2025-05-31');
  expect(
    formatResolvedTimeRange({ since: '2025-01-01T00:00:00', until: null }),
  ).toBe('2025-01-01 ≤ col < ∞');
  expect(formatResolvedTimeRange({ since: null, until: null })).toBe(
    '-∞ ≤ col < ∞',
  );
  expect(
    formatResolvedTimeRange({
      since: '2025-05-31T08:30:00',
      until: '2025-05-31T14:30:00',
    }),
  ).toBe('2025-05-31T08:30:00 ≤ col < 2025-05-31T14:30:00');
});

test('formatResolvedTimeRange applies an optional date format', () => {
  expect(
    formatResolvedTimeRange(
      { since: '2025-05-24T00:00:00', until: '2025-05-31T00:00:00' },
      '%d-%m-%Y',
    ),
  ).toBe('24-05-2025 ≤ col < 31-05-2025');
  expect(
    formatResolvedTimeRange(
      { since: '2025-01-01T00:00:00', until: null },
      '%d-%m-%Y',
    ),
  ).toBe('01-01-2025 ≤ col < ∞');
});

test.each([
  ['a dataset key', '7__table', { id: 7, type: 'table' }],
  [
    'an object',
    { id: 7, type: 'table', columns: [] },
    { id: 7, type: 'table' },
  ],
  [
    'an object with a text id',
    { id: '7', type: 'query' },
    { id: 7, type: 'query' },
  ],
  ['a key without an id', 'x__table', undefined],
  ['a key without a type', '7__', undefined],
  ['text that is not a key', 'table', undefined],
  ['an object without an id', { type: 'table' }, undefined],
  ['an object with an unusable id', { id: 'x', type: 'table' }, undefined],
  ['an object with an empty type', { id: 7, type: '' }, undefined],
  ['null', null, undefined],
  ['nothing', undefined, undefined],
])('parseTimeRangeDatasource reads %s', (_case, value, expected) => {
  expect(parseTimeRangeDatasource(value)).toEqual(expected);
});

const REPEATED_HOUR = {
  since: '2026-11-01T01:30:00',
  until: '2026-11-01T01:30:00',
  since_offset: '-05:00',
  until_offset: '-06:00',
  timeRange: 'DATEADD(DATETIME("now"), -1, hour) : now',
};

test('both passes of a repeated hour are told apart and are not an empty range', async () => {
  fetchMock.get('glob:*/api/v1/time_range/*', { result: [REPEATED_HOUR] });

  expect(await fetchTimeRange('Last hour')).toEqual({
    value:
      '2026-11-01T01:30:00 (UTC-05:00) ≤ col < 2026-11-01T01:30:00 (UTC-06:00)',
    isEmpty: false,
  });
  expect(await fetchTimeRange('Last hour', 'col', undefined, '%H:%M')).toEqual({
    value: '01:30 (UTC-05:00) ≤ col < 01:30 (UTC-06:00)',
    isEmpty: false,
  });
});

test('a range that starts and ends on the same pass of a repeated hour is empty', async () => {
  fetchMock.get('glob:*/api/v1/time_range/*', {
    result: [{ ...REPEATED_HOUR, since_offset: '-06:00' }],
  });

  expect(await fetchTimeRange('now : now')).toMatchObject({ isEmpty: true });
});

test('a comparison shows the pass of a repeated hour on both of its ranges', async () => {
  fetchMock.get('glob:*/api/v1/time_range/*', {
    result: [
      REPEATED_HOUR,
      {
        since: '2026-11-01T00:30:00',
        until: '2026-11-01T01:30:00',
        until_offset: '-05:00',
        timeRange: REPEATED_HOUR.timeRange,
        shift: '1 hour ago',
      },
    ],
  });

  expect(await fetchTimeRange('Last hour', 'col', ['1 hour ago'])).toEqual({
    value: [
      'col: 2026-11-01T01:30:00 (UTC-05:00) to 2026-11-01T01:30:00 (UTC-06:00) vs\n' +
        '  2026-11-01T00:30:00 to 2026-11-01T01:30:00 (UTC-05:00)',
    ],
    isEmpty: false,
  });
});

test('a resolved range uses its offsets for its text and to tell if it is empty', () => {
  const range = {
    since: '2026-11-01T01:30:00',
    until: '2026-11-01T01:30:00',
    sinceOffset: '-05:00',
    untilOffset: '-06:00',
  };
  expect(formatResolvedTimeRange(range)).toBe(
    '2026-11-01T01:30:00 (UTC-05:00) ≤ col < 2026-11-01T01:30:00 (UTC-06:00)',
  );
  expect(isEmptyResolvedTimeRange(range)).toBe(false);
  expect(isEmptyResolvedTimeRange({ ...range, sinceOffset: '-06:00' })).toBe(
    true,
  );
  expect(isEmptyResolvedTimeRange({ since: null, until: null })).toBe(false);
});
