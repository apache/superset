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
import { act, renderHook, waitFor } from '@testing-library/react';
import fetchMock from 'fetch-mock';
import rison from 'rison';
import { SupersetClient } from '@superset-ui/core';
import useDashboardFilterLimits, {
  type ReportFilterLimits,
} from './useDashboardFilterLimits';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(() => true),
}));

const LIMITS = 'glob:*/api/v1/dashboard/1/time_range_limits/';
const REPORT_CHARTS =
  'glob:*/api/v1/dashboard/1/time_range_limits/report_charts/*';

const span = (days: number | null) => ({
  max_span: days === null ? null : { quantity: days, time_grain: 'P1D' },
  max_look_back: null,
  max_look_forward: null,
});

const limits = (datasets: number[] = [5, 6], failed: number[] = []) => ({
  result: {
    global: span(365),
    dashboard: span(null),
    datasets: datasets.map(id => ({
      id,
      name: `dataset ${id}`,
      policy: span(id),
      ...(failed.includes(id) && {
        error: { message: 'failed', error_type: 'TIME_RANGE_LIMIT_ERROR' },
      }),
    })),
    timezone: 'UTC',
  },
});

const answer = (
  charts: Record<number, number | null | 'unknown'>,
  knownCharts: number[] = [11, 12],
  missingRendered = true,
) => ({
  result: {
    charts,
    known_charts: knownCharts,
    missing_rendered: missingRendered,
  },
});

/** The dataset policies a filter takes (by their span), or its status. */
const datasets = (value: ReportFilterLimits) =>
  value.status === 'on'
    ? value.limits.levels
        .filter(level => level.source === 'dataset')
        .map(level => level.policy?.max_span?.quantity)
    : value.status;

const reportChartsCalls = () => fetchMock.callHistory.calls(REPORT_CHARTS);

const sentState = (index = -1) => {
  const call = reportChartsCalls().at(index);
  const q = new URL(call?.url ?? '').searchParams.get('q') ?? '';
  return (rison.decode(q) as { dashboard_state: unknown }).dashboard_state;
};

const settle = () =>
  act(() => new Promise(resolve => setTimeout(resolve, 400)));

const renderLimits = (state: unknown = {}) =>
  renderHook(
    ({ dashboardState }) => useDashboardFilterLimits(1, dashboardState),
    { initialProps: { dashboardState: state } },
  );

beforeAll(() => {
  SupersetClient.configure().init();
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
});

test('asks the server once, with only the tab keys of the dashboard state', async () => {
  fetchMock.get(LIMITS, limits());
  fetchMock.get(REPORT_CHARTS, answer({ 11: 5, 12: 6 }));

  const { result } = renderLimits({
    anchor: 'TAB-B',
    activeTabs: ['TAB-B1'],
    hash: 'TAB-C',
    nativeFilters: [{ nativeFilterId: 'f', filterValues: ['Last week'] }],
    urlParams: [['a', 'b']],
  });

  await waitFor(() =>
    expect(datasets(result.current.limitsFor([11]))).toEqual([5]),
  );
  expect(reportChartsCalls()).toHaveLength(1);
  expect(sentState()).toEqual({
    anchor: 'TAB-B',
    activeTabs: ['TAB-B1'],
    hash: 'TAB-C',
  });
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/dashboard/1/charts'),
  ).toHaveLength(0);
});

test.each([
  [{}, {}],
  [
    { anchor: 5, hash: 'TAB-B' },
    { anchor: null, hash: 'TAB-B' },
  ],
  [{ anchor: null }, { anchor: null }],
  [{ activeTabs: ['TAB-B', 3], hash: 7 }, {}],
  [undefined, {}],
])('dashboard state %j is sent as %j', async (state, sent) => {
  fetchMock.get(LIMITS, limits());
  fetchMock.get(REPORT_CHARTS, answer({ 11: 5 }));

  const { result } = renderLimits(state);

  await waitFor(() =>
    expect(datasets(result.current.limitsFor([11]))).toEqual([5]),
  );
  expect(sentState()).toEqual(sent);
});

test('a change to the native filters alone sends no request', async () => {
  fetchMock.get(LIMITS, limits());
  fetchMock.get(REPORT_CHARTS, answer({ 11: 5 }));
  const { result, rerender } = renderLimits({
    anchor: 'TAB-A',
    nativeFilters: [],
  });
  await waitFor(() =>
    expect(datasets(result.current.limitsFor([11]))).toEqual([5]),
  );

  rerender({ dashboardState: { anchor: 'TAB-A', nativeFilters: [{ a: 1 }] } });
  await settle();

  expect(reportChartsCalls()).toHaveLength(1);
});

test('quick tab changes send one request after the debounce, and a tab change shows no spinner', async () => {
  fetchMock.get(LIMITS, limits());
  fetchMock.get(REPORT_CHARTS, ({ url }: { url: string }) => {
    const q = new URL(url).searchParams.get('q') ?? '';
    const { dashboard_state: state } = rison.decode(q) as {
      dashboard_state: { anchor?: string };
    };
    return state.anchor === 'TAB-C' ? answer({ 12: 6 }) : answer({ 11: 5 });
  });
  const { result, rerender } = renderLimits({ anchor: 'TAB-A' });
  await waitFor(() =>
    expect(datasets(result.current.limitsFor(undefined))).toEqual([5]),
  );

  rerender({ dashboardState: { anchor: 'TAB-B' } });
  expect(datasets(result.current.limitsFor(undefined))).toEqual([5]);
  rerender({ dashboardState: { anchor: 'TAB-C' } });
  expect(datasets(result.current.limitsFor(undefined))).toEqual([5]);

  await waitFor(() =>
    expect(datasets(result.current.limitsFor(undefined))).toEqual([6]),
  );
  expect(reportChartsCalls()).toHaveLength(2);
  expect(sentState()).toEqual({ anchor: 'TAB-C' });
});

test('a stale answer is ignored', async () => {
  fetchMock.get(LIMITS, limits());
  let release: (value: unknown) => void = () => {};
  fetchMock.get(REPORT_CHARTS, ({ url }: { url: string }) =>
    url.includes('TAB-A')
      ? new Promise(resolve => {
          release = resolve;
        }).then(() => answer({ 11: 5 }))
      : answer({ 12: 6 }),
  );
  const { result, rerender } = renderLimits({ anchor: 'TAB-A' });
  await waitFor(() => expect(reportChartsCalls()).toHaveLength(1));

  rerender({ dashboardState: { anchor: 'TAB-B' } });
  await waitFor(() =>
    expect(datasets(result.current.limitsFor(undefined))).toEqual([6]),
  );
  await act(async () => release(undefined));
  await settle();

  expect(datasets(result.current.limitsFor(undefined))).toEqual([6]);
});

test.each([
  ['the request fails', { status: 500 }],
  ['the answer has no result', {}],
  [
    'the answer has no known charts',
    { result: { charts: {}, missing_rendered: true } },
  ],
  ['a chart value is malformed', answer({ 11: 'x' as unknown as number })],
])('when %s, the filter is unavailable', async (_case, response) => {
  fetchMock.get(LIMITS, limits());
  fetchMock.get(REPORT_CHARTS, response);

  const { result } = renderLimits();

  await waitFor(() =>
    expect(result.current.limitsFor([11])).toEqual({ status: 'unavailable' }),
  );
});

test('no datasets in the limits sends no request', async () => {
  fetchMock.get(LIMITS, limits([]));
  fetchMock.get(REPORT_CHARTS, answer({}));

  const { result } = renderLimits();

  await waitFor(() => expect(result.current.limitsFor([11]).status).toBe('on'));
  await settle();
  expect(reportChartsCalls()).toHaveLength(0);
});

test.each([
  [
    'an unknown chart in scope',
    { 11: 'unknown', 12: 6 } as const,
    [11],
    [11, 12],
    true,
    'unavailable',
  ],
  [
    'an unknown chart out of scope',
    { 11: 'unknown', 12: 6 } as const,
    [12],
    [11, 12],
    true,
    [6],
  ],
  [
    'an unknown chart with no scope',
    { 11: 'unknown', 12: 6 } as const,
    undefined,
    [11, 12],
    true,
    'unavailable',
  ],
  ['a non-table chart', { 11: null, 12: 6 } as const, [11], [11, 12], true, []],
  [
    'a scoped id the server does not know, missing shown',
    { 11: 5 } as const,
    [11, 99],
    [11, 12],
    true,
    'unavailable',
  ],
  [
    'a scoped id the server does not know, missing hidden',
    { 11: 5 } as const,
    [11, 99],
    [11, 12],
    false,
    [5],
  ],
  [
    'a known scoped id that is not rendered',
    { 11: 5 } as const,
    [11, 12],
    [11, 12],
    true,
    [5],
  ],
  [
    'no scope takes every rendered chart',
    { 11: 5, 12: 6 } as const,
    undefined,
    [11, 12],
    false,
    [5, 6],
  ],
])('%s', async (_case, charts, scope, known, missingRendered, expected) => {
  fetchMock.get(LIMITS, limits());
  fetchMock.get(REPORT_CHARTS, answer(charts, known, missingRendered));

  const { result } = renderLimits();

  await waitFor(() =>
    expect(result.current.limitsFor(scope).status).not.toBe('loading'),
  );
  expect(datasets(result.current.limitsFor(scope))).toEqual(expected);
});

test('a rendered dataset whose policy failed makes the filter unavailable', async () => {
  fetchMock.get(LIMITS, limits([5, 6], [6]));
  fetchMock.get(REPORT_CHARTS, answer({ 11: 5, 12: 6 }));

  const { result } = renderLimits();

  await waitFor(() =>
    expect(datasets(result.current.limitsFor([11]))).toEqual([5]),
  );
  expect(result.current.limitsFor([12])).toEqual({ status: 'unavailable' });
});

test('retry loads the limits and the report charts again', async () => {
  fetchMock.get(LIMITS, limits(), { name: 'limits' });
  fetchMock.get(REPORT_CHARTS, { status: 500 }, { name: 'report-charts' });
  const { result } = renderLimits({ anchor: 'TAB-A' });
  await waitFor(() =>
    expect(result.current.limitsFor([11])).toEqual({ status: 'unavailable' }),
  );

  fetchMock.removeRoute('report-charts');
  fetchMock.get(REPORT_CHARTS, answer({ 11: 5 }), { name: 'report-charts' });
  act(() => result.current.retry());

  await waitFor(() =>
    expect(datasets(result.current.limitsFor([11]))).toEqual([5]),
  );
  expect(fetchMock.callHistory.calls(LIMITS)).toHaveLength(2);
  expect(reportChartsCalls()).toHaveLength(2);
});

test('the hook takes no tabs flag argument', () => {
  expect(useDashboardFilterLimits).toHaveLength(2);
});
