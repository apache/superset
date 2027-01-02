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
import { DatasourceType, SupersetClient } from '@superset-ui/core';
import { extendedDayjs } from '@superset-ui/core/utils/dates';
import {
  checkBound,
  checkLimit,
  judged,
  lookBackFailure,
  mockTimeRangeCheck,
  policy,
  rangeFailure,
  rule,
  spanFailure,
  unboundedFailure,
} from 'spec/helpers/timeRangeCheck';
import {
  asLimitFailure,
  calendarDayReason,
  checkTimeRange,
  completeRule,
  CHART_RANGES_MAX_CHARTS,
  ChartRange,
  ChartRangesCall,
  ChartRangesEntry,
  chartRangesEarliestStart,
  chartRangesJudgements,
  fetchChartRanges,
  dashboardLimitLevels,
  DayBounds,
  describeFailure,
  describeFirstFailure,
  hasLimits,
  Level,
  ruleDescriptions,
  ruleLabels,
  ruleShapeErrors,
  tableDatasetId,
} from '.';

const POLICY_A = policy({
  max_span: rule(3, 'P1M'),
  max_look_back: rule(13, 'P1M'),
  max_look_forward: rule(0, 'P1D'),
});

beforeAll(() => {
  jest.useFakeTimers().setSystemTime(new Date('2031-01-15T03:00:00Z'));
});

afterAll(() => {
  jest.useRealTimers();
});

test('tableDatasetId reads only a table datasource key', () => {
  expect(tableDatasetId('5__table')).toBe(5);
  expect(tableDatasetId('5__query')).toBeNull();
  expect(tableDatasetId('5__semantic_view')).toBeNull();
  expect(tableDatasetId('')).toBeNull();
  expect(tableDatasetId(undefined)).toBeNull();
  expect(tableDatasetId('x__table')).toBeNull();
});

test('hasLimits is false without a level that sets a rule', () => {
  expect(hasLimits([])).toBe(false);
  expect(
    hasLimits([
      { source: 'global', policy: null },
      { source: 'dashboard', policy: policy() },
    ]),
  ).toBe(false);
  expect(
    hasLimits([
      { source: 'global', policy: null },
      { source: 'dataset', policy: policy({ max_span: rule(9, 'P1W') }) },
    ]),
  ).toBe(true);
});

const DASHBOARD_90_DAYS = checkLimit('dashboard', 90, 'P1D', '90 days');

const SPAN_366_DAYS = asLimitFailure(
  spanFailure(DASHBOARD_90_DAYS, '366 days'),
);

const LOOK_BACK_FAILURE = asLimitFailure(
  lookBackFailure(
    checkLimit('dashboard', 13, 'P1M', '13 months'),
    'Apr 30, 2024 (13 months ago)',
  ),
);

const BLANK_END = asLimitFailure(
  unboundedFailure('An end date is required.', 'end'),
);

const BOTH_BLANK = asLimitFailure(
  unboundedFailure('Choose a start and an end date. Time range limits are on.'),
);

test('describeFailure gives the server message', () => {
  expect(describeFailure(SPAN_366_DAYS)).toBe(
    "Range can't be longer than 90 days. This one is 366 days.",
  );
  expect(describeFailure(SPAN_366_DAYS, true)).toBe(
    "Range can't be longer than 90 days. This one is 366 days.",
  );
  expect(describeFailure(BOTH_BLANK)).toBe(
    'Choose a start and an end date. Time range limits are on.',
  );
});

test('describeFailure says "End is required on this dashboard" for a blank end on a dashboard only', () => {
  expect(describeFailure(BLANK_END, true)).toBe(
    'End is required on this dashboard',
  );
  expect(BLANK_END.message).toBe('An end date is required.');
  expect(describeFailure(BLANK_END)).toBe('An end date is required.');
  expect(describeFailure(BOTH_BLANK, true)).toBe(
    'Choose a start and an end date. Time range limits are on.',
  );
});

test('describeFirstFailure gives the dashboard span text on a dashboard, with the length only for a range', () => {
  expect(describeFirstFailure([SPAN_366_DAYS], true)).toBe(
    'Longer than this dashboard allows (90 days)',
  );
  expect(describeFirstFailure([SPAN_366_DAYS], true, true)).toBe(
    '366 days, longer than this dashboard allows (90 days)',
  );
  expect(describeFirstFailure([SPAN_366_DAYS], false, true)).toBe(
    "Range can't be longer than 90 days. This one is 366 days.",
  );
  expect(describeFirstFailure([], true)).toBeUndefined();
});

test('describeFirstFailure gives one reason for a range that breaks the span and the look-back', () => {
  const failures = [SPAN_366_DAYS, LOOK_BACK_FAILURE];

  expect(describeFirstFailure(failures, true, true)).toBe(
    '366 days, longer than this dashboard allows (90 days)',
  );
  expect(describeFirstFailure(failures, false)).toBe(
    "Range can't be longer than 90 days. This one is 366 days.",
  );
  expect(describeFirstFailure(failures.slice(1), true)).toBe(
    "Start can't be earlier than Apr 30, 2024 (13 months ago).",
  );
});

// A calendar cell is a browser-local day: the reason is the same whatever
// the time of day of the cell.
const dayReason = (
  day: string,
  bounds: DayBounds,
  calendar: 'start' | 'end',
) => {
  const results = [`${day}T00:00:00`, `${day}T23:59:59`].map(cell =>
    calendarDayReason(extendedDayjs(cell), bounds, calendar),
  );
  expect(new Set(results).size).toBe(1);
  return results[0];
};

const BEFORE_APR_30 = 'Before the earliest start allowed (Apr 30, 2024)';

const LOOK_BACK_AND_NO_FUTURE: DayBounds = {
  earliest_start: checkBound(
    '2024-04-30T00:00:00',
    'Apr 30, 2024 (13 months ago)',
    BEFORE_APR_30,
  ),
  latest_end: checkBound('2025-06-01T00:00:00', 'today', 'After today', {
    zero: true,
  }),
};

test('calendarDayReason greys days outside the earliest start and the exclusive latest end', () => {
  const bounds = LOOK_BACK_AND_NO_FUTURE;

  expect(dayReason('2024-04-29', bounds, 'start')).toBe(BEFORE_APR_30);
  expect(dayReason('2024-04-29', bounds, 'end')).toBe(BEFORE_APR_30);
  expect(dayReason('2024-04-30', bounds, 'start')).toBeNull();
  expect(dayReason('2024-04-30', bounds, 'end')).toBeNull();
  expect(dayReason('2025-05-31', bounds, 'start')).toBeNull();
  expect(dayReason('2025-06-01', bounds, 'start')).toBe('After today');
  expect(dayReason('2025-06-01', bounds, 'end')).toBeNull();
  expect(dayReason('2025-06-02', bounds, 'end')).toBe('After today');
});

test('calendarDayReason keeps a partial day of a sub-day earliest start', () => {
  const bounds: DayBounds = {
    earliest_start: checkBound(
      '2025-05-30T02:30:00',
      'May 30, 2025 02:30 (36 hours ago)',
      'Before the earliest start allowed (May 30, 2025 02:30)',
      { subDay: true },
    ),
    latest_end: null,
  };

  expect(dayReason('2025-05-29', bounds, 'start')).toBe(
    'Before the earliest start allowed (May 30, 2025 02:30)',
  );
  expect(dayReason('2025-05-30', bounds, 'start')).toBeNull();
});

test('calendarDayReason leaves every day enabled without bounds', () => {
  const bounds: DayBounds = { earliest_start: null, latest_end: null };

  expect(dayReason('2020-01-01', bounds, 'start')).toBeNull();
  expect(dayReason('2026-10-13', bounds, 'start')).toBeNull();
  expect(dayReason('2026-10-12', bounds, 'end')).toBeNull();
});

test('dashboardLimitLevels: global, each dataset with a policy, then dashboard', () => {
  const span = {
    max_span: rule(4, 'P1W'),
    max_look_back: null,
    max_look_forward: null,
  };
  const levels = dashboardLimitLevels({
    global: { max_span: null, max_look_back: null, max_look_forward: null },
    dashboard: {
      max_span: rule(3, 'P1M'),
      max_look_back: null,
      max_look_forward: null,
    },
    datasets: [{ id: 7, name: 'calls', policy: span }],
    timezone: 'Europe/Warsaw',
  });

  expect(levels).toEqual([
    {
      source: 'global',
      policy: { max_span: null, max_look_back: null, max_look_forward: null },
    },
    { source: 'dataset', policy: span },
    {
      source: 'dashboard',
      policy: {
        max_span: rule(3, 'P1M'),
        max_look_back: null,
        max_look_forward: null,
      },
    },
  ]);
  expect(hasLimits(levels)).toBe(true);
});

test('dashboardLimitLevels: unset levels and no datasets have no limits', () => {
  const unset = { max_span: null, max_look_back: null, max_look_forward: null };
  const levels = dashboardLimitLevels({
    global: unset,
    dashboard: unset,
    datasets: [],
  });

  expect(levels.map(level => level.source)).toEqual(['global', 'dashboard']);
  expect(hasLimits(levels)).toBe(false);
});

test('ruleLabels and ruleDescriptions give the editor labels and descriptions', () => {
  expect(ruleLabels()).toEqual({
    max_span: 'Longest range',
    max_look_back: 'Earliest start',
    max_look_forward: 'Latest end',
  });
  expect(ruleDescriptions()).toEqual({
    max_span: 'Start-to-end duration.',
    max_look_back: 'Earliest start from now.',
    max_look_forward: 'Latest end from now.',
  });
});

test('completeRule keeps a draft with both parts and drops a partial or empty one', () => {
  expect(completeRule({ quantity: 13, time_grain: 'P1M' })).toEqual({
    quantity: 13,
    time_grain: 'P1M',
  });
  expect(completeRule({ quantity: 0, time_grain: 'P1D' })).toEqual({
    quantity: 0,
    time_grain: 'P1D',
  });
  expect(completeRule({ quantity: 3, time_grain: null })).toBeNull();
  expect(completeRule({ quantity: null, time_grain: 'P1W' })).toBeNull();
  expect(completeRule({ quantity: null, time_grain: null })).toBeNull();
});

test('rule shape errors', () => {
  const draft = (quantity: number | null, timeGrain: string | null) => ({
    quantity,
    time_grain: timeGrain,
  });
  expect(ruleShapeErrors('max_span', draft(null, null))).toEqual({});
  expect(ruleShapeErrors('max_span', draft(1, 'P1D'))).toEqual({});
  expect(ruleShapeErrors('max_look_back', draft(0, 'P1D'))).toEqual({});
  expect(ruleShapeErrors('max_span', draft(9999, 'P1D'))).toEqual({});
  expect(ruleShapeErrors('max_span', draft(3, null))).toEqual({
    time_grain: 'Select a unit.',
  });
  expect(ruleShapeErrors('max_span', draft(null, 'P1D'))).toEqual({});
  expect(ruleShapeErrors('max_look_back', draft(null, 'P1D'))).toEqual({});
  expect(ruleShapeErrors('max_span', draft(0, 'P1D'))).toEqual({
    quantity: 'Enter a whole number from 1 to 9999.',
  });
  expect(ruleShapeErrors('max_look_forward', draft(10000, 'P1D'))).toEqual({
    quantity: 'Enter a whole number from 0 to 9999.',
  });
  expect(ruleShapeErrors('max_look_back', draft(1.5, 'P1D'))).toEqual({
    quantity: 'Enter a whole number from 0 to 9999.',
  });
});

// Chart ranges: the fixtures are endpoint answers from the integration tests.

const SERVER_NOW = '2026-10-30T12:00:00';
const SERVER_TODAY = '2026-10-30T00:00:00';
const SPAN_60 = policy({ max_span: rule(60, 'P1D') });

const range = (
  since: string | null,
  until: string | null,
  extra: Partial<ChartRange> = {},
): ChartRange => ({
  since,
  until,
  time_offset: null,
  source: [{ kind: 'adhoc_filter', query_index: 0, index: 0 }],
  ...extra,
});

const LAST_45_DAYS = range('2026-09-15T00:00:00', '2026-10-30T00:00:00');

const call = (
  charts: Record<string, unknown>[],
  keys = charts.map(chart => chart.key as string),
): ChartRangesCall => ({
  keys,
  result: {
    now: SERVER_NOW,
    today: SERVER_TODAY,
    timezone: 'UTC',
    charts: charts.map(chart => ({
      status: 'ok',
      dataset_id: 7,
      dashboard_id: null,
      ...chart,
    })) as never,
  },
});

const EARLIEST_START = checkBound(
  '2025-09-25T00:00:00',
  'Sep 25, 2025 (400 days ago)',
  'Before the earliest start allowed (Sep 25, 2025)',
);

const DASHBOARD_SPAN_FAILURE = rangeFailure(
  spanFailure(
    checkLimit('dashboard', 30, 'P1D', '30 days'),
    '45 days',
    '2026-09-30T00:00:00',
  ),
  LAST_45_DAYS,
);

const OPEN_RANGE = range(null, null, { source: null });

test('chartRangesJudgements reads each answer: valid, invalid with its failures, unbounded', () => {
  const judgements = chartRangesJudgements([
    call([
      judged({ key: 'ok', ranges: [LAST_45_DAYS] }, { status: 'valid' }),
      judged(
        { key: 'too long', ranges: [LAST_45_DAYS], dashboard_id: 1 },
        { status: 'invalid', failures: [DASHBOARD_SPAN_FAILURE] },
        EARLIEST_START,
      ),
      judged(
        { key: 'open', ranges: [OPEN_RANGE] },
        {
          status: 'unbounded',
          failures: [
            rangeFailure(
              unboundedFailure(
                'Choose a start and an end date. Time range limits are on.',
              ),
              OPEN_RANGE,
            ),
          ],
        },
      ),
    ]),
  ]);

  expect(judgements.ok).toEqual({ status: 'valid' });
  expect(judgements['too long']).toMatchObject({
    status: 'invalid',
    failures: [
      {
        reason: 'MAX_SPAN_EXCEEDED',
        rule: 'max_span',
        field: 'range',
        limit: { source: 'dashboard', quantity: 30, text: '30 days' },
        lengthText: '45 days',
        message: "Range can't be longer than 30 days. This one is 45 days.",
        range: LAST_45_DAYS,
      },
    ],
  });
  expect(judgements.open).toMatchObject({
    status: 'unbounded',
    failures: [
      {
        reason: 'UNBOUNDED_RANGE',
        field: 'range',
        message: 'Choose a start and an end date. Time range limits are on.',
        range: OPEN_RANGE,
      },
    ],
  });
});

test('chartRangesJudgements: unavailable for an unavailable judgement, a missing one, a failed call or a key with no answer', () => {
  const judgements = chartRangesJudgements([
    call([
      judged(
        { key: 'odd grain', ranges: [LAST_45_DAYS] },
        {
          status: 'unavailable',
        },
      ),
      { key: 'no judgement', ranges: [LAST_45_DAYS] },
    ]),
    { keys: ['a', 'b'], failed: true },
    call([], ['lost']),
  ]);

  expect(judgements).toEqual({
    'odd grain': { status: 'unavailable' },
    'no judgement': { status: 'unavailable' },
    a: { status: 'unavailable' },
    b: { status: 'unavailable' },
    lost: { status: 'unavailable' },
  });
});

test('chartRangesJudgements: a chart the server could not read gets its route error', () => {
  const error = {
    status: 403,
    body: { errors: [{ error_type: 'DATASOURCE_SECURITY_ACCESS_ERROR' }] },
  };
  const judgements = chartRangesJudgements([
    {
      keys: ['denied', 'good'],
      result: {
        now: SERVER_NOW,
        today: SERVER_TODAY,
        timezone: 'UTC',
        charts: [
          { key: 'denied', status: 'error', error },
          {
            key: 'good',
            status: 'ok',
            ranges: [range('2026-10-23T00:00:00', '2026-10-30T00:00:00')],
            dataset_id: 7,
            dashboard_id: null,
            judgement: { status: 'valid' },
            limits: { earliest_start: null },
          },
        ],
      },
    },
  ]);

  expect(judgements).toEqual({
    denied: { status: 'error', error },
    good: { status: 'valid' },
  });
});

test('chartRangesJudgements: a non-temporal answer is valid and says so', () => {
  const judgements = chartRangesJudgements([
    call([
      { key: 'no time', ranges: [], non_temporal: true },
      judged(
        { key: 'no time judged', ranges: [], non_temporal: true },
        {
          status: 'unavailable',
        },
      ),
    ]),
  ]);

  expect(judgements).toEqual({
    'no time': { status: 'valid', nonTemporal: true },
    'no time judged': { status: 'valid', nonTemporal: true },
  });
});

test('chartRangesEarliestStart reads the earliest start of the chart answer', () => {
  const calls: ChartRangesCall[] = [
    { keys: ['gone'], failed: true },
    call([
      judged(
        { key: 'bound', ranges: [LAST_45_DAYS], dashboard_id: 1 },
        { status: 'invalid', failures: [DASHBOARD_SPAN_FAILURE] },
        EARLIEST_START,
      ),
      judged({ key: 'free', ranges: [LAST_45_DAYS] }, { status: 'valid' }),
      { key: 'old answer', ranges: [LAST_45_DAYS] },
    ]),
    {
      keys: ['denied'],
      result: {
        now: SERVER_NOW,
        today: SERVER_TODAY,
        timezone: 'UTC',
        charts: [
          { key: 'denied', status: 'error', error: { status: 403, body: {} } },
        ],
      },
    },
  ];

  expect(chartRangesEarliestStart(calls, 'bound')).toEqual(EARLIEST_START);
  expect(chartRangesEarliestStart(calls, 'free')).toBeNull();
  expect(chartRangesEarliestStart(calls, 'old answer')).toBeNull();
  expect(chartRangesEarliestStart(calls, 'denied')).toBeNull();
  expect(chartRangesEarliestStart(calls, 'gone')).toBeNull();
  expect(chartRangesEarliestStart(calls, 'unknown')).toBeNull();
});

const CHART_RANGES_URL = 'glob:*/api/v1/time_range_limits/chart_ranges/';

const entries = (count: number): ChartRangesEntry[] =>
  Array.from({ length: count }, (_, index) => ({
    key: `c${index}`,
    query_context: {
      datasource: { id: 7, type: DatasourceType.Table },
      force: false,
      result_type: 'full',
      result_format: 'json',
      queries: [],
    },
  }));

const withClient = async (run: () => Promise<void>) => {
  jest.useRealTimers();
  fetchMock.mockGlobal();
  fetchMock.get('glob:*/api/v1/security/csrf_token/', { result: 'token' });
  SupersetClient.reset();
  await SupersetClient.configure({
    protocol: 'http:',
    host: 'localhost',
  }).init();
  try {
    await run();
  } finally {
    fetchMock.hardReset();
    jest.useFakeTimers().setSystemTime(new Date('2031-01-15T03:00:00Z'));
  }
};

const answer = (charts: ChartRangesEntry[]) => ({
  result: {
    now: SERVER_NOW,
    today: SERVER_TODAY,
    timezone: 'UTC',
    charts: charts.map(chart => ({
      key: chart.key,
      status: 'ok',
      ranges: [],
      dataset_id: 7,
      dashboard_id: null,
      judgement: { status: 'valid' },
      limits: { earliest_start: null },
    })),
  },
});

test('fetchChartRanges: one POST per 50 entries, with no retry and a 10 s timeout', async () => {
  await withClient(async () => {
    const post = jest.spyOn(SupersetClient, 'post');
    fetchMock.post(CHART_RANGES_URL, ({ options }) =>
      answer(JSON.parse(String(options.body)).charts),
    );

    const calls = await fetchChartRanges(entries(230));

    expect(CHART_RANGES_MAX_CHARTS).toBe(50);
    expect(calls.map(item => item.keys.length)).toEqual([50, 50, 50, 50, 30]);
    expect(calls.every(item => 'result' in item)).toBe(true);
    expect(post).toHaveBeenCalledTimes(5);
    expect(post.mock.calls[0][0]).toMatchObject({
      endpoint: '/api/v1/time_range_limits/chart_ranges/',
      timeout: 10000,
      fetchRetryOptions: { retries: 0 },
    });
    const sent = fetchMock.callHistory
      .calls(CHART_RANGES_URL)
      .map(item => JSON.parse(String(item.options.body)).charts.length);
    expect(sent).toEqual([50, 50, 50, 50, 30]);
    expect(fetchMock.callHistory.calls('glob:*/api/v1/time_range/*')).toEqual(
      [],
    );
    post.mockRestore();
  });
});

const DATASET_ERROR = {
  message: 'Dataset limits are unavailable.',
  error_type: 'GENERIC_BACKEND_ERROR',
};

test('fetchChartRanges sends the levels when given, and no levels key otherwise', async () => {
  await withClient(async () => {
    fetchMock.post(CHART_RANGES_URL, ({ options }) =>
      answer(JSON.parse(String(options.body)).charts),
    );
    const sent = () =>
      fetchMock.callHistory
        .calls(CHART_RANGES_URL)
        .map(item => JSON.parse(String(item.options.body)));
    const openEntry = { ...entries(1)[0], open_time_filter: true };

    await fetchChartRanges([openEntry], {
      global: SPAN_60,
      dashboard: POLICY_A,
      datasets: [
        { id: 7, name: 'events', policy: SPAN_60 },
        { id: 8, name: 'broken', policy: null, error: DATASET_ERROR },
      ],
    });
    await fetchChartRanges(entries(1), { global: null });
    await fetchChartRanges(entries(1));
    await fetchChartRanges(entries(1), null);

    expect(sent()).toEqual([
      {
        charts: [openEntry],
        levels: {
          global: SPAN_60,
          dashboard: POLICY_A,
          datasets: [
            { id: 7, policy: SPAN_60 },
            { id: 8, policy: null, error: DATASET_ERROR },
          ],
        },
      },
      {
        charts: entries(1),
        levels: { global: null, dashboard: null, datasets: [] },
      },
      { charts: entries(1) },
      { charts: entries(1) },
    ]);
  });
});

const LAST_WEEK = {
  since: '2025-05-24T00:00:00',
  until: '2025-05-31T00:00:00',
};

const SPAN_RULE: Level[] = [{ source: 'global', policy: SPAN_60 }];

test('checkTimeRange: with limits on the call has a 10 s timeout and no retry', async () => {
  await withClient(async () => {
    const post = jest.spyOn(SupersetClient, 'post');
    mockTimeRangeCheck({
      limits: {
        today_span: checkLimit('global', 60, 'P1D', '60 days'),
        use_last: {
          value: 'DATEADD(DATETIME("today"), -60, day) : today',
          label: '60 days',
        },
        line_parts: 'up to 60 days',
        line: 'Admin limit: up to 60 days.',
      },
      ranges: { 'Last week': LAST_WEEK },
    });

    const check = await checkTimeRange('Last week', SPAN_RULE);

    expect(check.status).toBe('checked');
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0]).toMatchObject({
      timeout: 10000,
      fetchRetryOptions: { retries: 0 },
    });
    post.mockRestore();
  });
});

test('checkTimeRange: a timeout is an unavailable check, another failure an error one', async () => {
  await withClient(async () => {
    const post = jest.spyOn(SupersetClient, 'post').mockRejectedValue({
      error: 'Request timed out',
      statusText: 'timeout',
      timeout: 10000,
    });

    const check = await checkTimeRange('Last week', SPAN_RULE);

    expect(check).toEqual({ timeRange: 'Last week', status: 'unavailable' });

    post.mockRejectedValue({
      error: 'Forbidden',
      statusText: 'Forbidden',
      status: 403,
    });

    expect(await checkTimeRange('Last week', SPAN_RULE)).toEqual({
      timeRange: 'Last week',
      status: 'error',
      message: 'Forbidden',
    });
    post.mockRestore();
  });
});

test('checkTimeRange: a request that rejects without a response is an unavailable check', async () => {
  await withClient(async () => {
    const post = jest.spyOn(SupersetClient, 'post').mockRejectedValue(null);

    await expect(checkTimeRange('Last week', SPAN_RULE)).resolves.toEqual({
      timeRange: 'Last week',
      status: 'unavailable',
    });
    post.mockRestore();
  });
});

test('checkTimeRange: a fetch that fails at the network is an unavailable check, a real 400 keeps its message', async () => {
  await withClient(async () => {
    fetchMock.post(
      'glob:*/api/v1/time_range_limits/check/',
      { throws: new TypeError('Failed to fetch') },
      { name: 'network' },
    );

    expect(await checkTimeRange('Last week', SPAN_RULE)).toEqual({
      timeRange: 'Last week',
      status: 'unavailable',
    });

    fetchMock.removeRoute('network');
    fetchMock.post('glob:*/api/v1/time_range_limits/check/', {
      status: 400,
      body: { message: 'Bad range' },
    });

    expect(await checkTimeRange('Last week', SPAN_RULE)).toEqual({
      timeRange: 'Last week',
      status: 'error',
      message: 'Bad range',
    });
  });
});

test('checkTimeRange: a 5xx response is an unavailable check, a 400 an error one', async () => {
  await withClient(async () => {
    const post = jest.spyOn(SupersetClient, 'post').mockRejectedValue({
      error: 'Service Unavailable',
      statusText: 'Service Unavailable',
      status: 503,
    });

    expect(await checkTimeRange('Last week', SPAN_RULE)).toEqual({
      timeRange: 'Last week',
      status: 'unavailable',
    });

    post.mockRejectedValue({
      error: 'Bad request',
      statusText: 'Bad Request',
      status: 400,
    });

    expect(await checkTimeRange('Last week', SPAN_RULE)).toEqual({
      timeRange: 'Last week',
      status: 'error',
      message: 'Bad Request',
    });
    post.mockRestore();
  });
});

test('checkTimeRange: with no limit the call is the plain request', async () => {
  await withClient(async () => {
    const post = jest.spyOn(SupersetClient, 'post');
    mockTimeRangeCheck({
      limits: { status: 'none' },
      ranges: { 'Last week': LAST_WEEK },
    });

    await checkTimeRange('Last week', [{ source: 'global', policy: null }]);

    expect(post).toHaveBeenCalledTimes(1);
    expect(Object.keys(post.mock.calls[0][0])).toEqual([
      'endpoint',
      'jsonPayload',
    ]);
    post.mockRestore();
  });
});

test('checkTimeRange sends the dataset so the check uses its clock', async () => {
  await withClient(async () => {
    const post = jest.spyOn(SupersetClient, 'post');
    mockTimeRangeCheck({
      limits: { status: 'none' },
      ranges: { 'Last week': LAST_WEEK },
    });

    await checkTimeRange('Last week', [{ source: 'global', policy: null }], {
      datasource: { id: 7, type: 'table' },
    });

    expect(post.mock.calls[0][0].jsonPayload).toMatchObject({
      datasource: { id: 7, type: 'table' },
    });
    post.mockRestore();
  });
});

test.each([
  [50, [50]],
  [51, [50, 1]],
  [100, [50, 50]],
  [101, [50, 50, 1]],
])('fetchChartRanges: %i entries go in calls of %j', async (count, sizes) => {
  await withClient(async () => {
    fetchMock.post(CHART_RANGES_URL, ({ options }) =>
      answer(JSON.parse(String(options.body)).charts),
    );

    const calls = await fetchChartRanges(entries(count));

    expect(calls.map(item => item.keys.length)).toEqual(sizes);
    expect(
      fetchMock.callHistory
        .calls(CHART_RANGES_URL)
        .map(item => JSON.parse(String(item.options.body)).charts.length),
    ).toEqual(sizes);
  });
});

test('fetchChartRanges: a failed call fails only its own keys', async () => {
  await withClient(async () => {
    let count = 0;
    fetchMock.post(CHART_RANGES_URL, ({ options }) => {
      count += 1;
      return count === 2
        ? { status: 500, body: { errors: [] } }
        : answer(JSON.parse(String(options.body)).charts);
    });

    const calls = await fetchChartRanges(entries(150), { global: SPAN_60 });
    const judgements = chartRangesJudgements(calls);

    expect('failed' in calls[1]).toBe(true);
    expect(judgements.c0).toEqual({ status: 'valid' });
    expect(judgements.c70).toEqual({ status: 'unavailable' });
    expect(judgements.c120).toEqual({ status: 'valid' });
    expect(await fetchChartRanges([])).toEqual([]);
  });
});
