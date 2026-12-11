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
import { renderHook, waitFor } from '@testing-library/react';
import fetchMock from 'fetch-mock';
import rison from 'rison';
import {
  FeatureFlag,
  isFeatureEnabled,
  SupersetClient,
} from '@superset-ui/core';
import useDashboardFilterLimits, {
  type ReportFilterLimits,
} from './useDashboardFilterLimits';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const LIMITS = 'glob:*/api/v1/dashboard/1/time_range_limits/';
const CHARTS = 'glob:*/api/v1/dashboard/1/charts';
const RENDERED = 'glob:*/api/v1/report/rendered_charts/*';

const span = (days: number | null) => ({
  max_span: days === null ? null : { quantity: days, time_grain: 'P1D' },
  max_look_back: null,
  max_look_forward: null,
});

const limits = {
  result: {
    global: span(365),
    dashboard: span(null),
    datasets: [5, 6].map(id => ({
      id,
      name: `dataset ${id}`,
      policy: span(id),
    })),
    timezone: 'UTC',
  },
};

const charts = {
  result: [
    { id: 11, form_data: { datasource: '5__table' } },
    { id: 12, form_data: { datasource: '6__table' } },
  ],
};

const answer = (rendered: number[], hidden: number[]) => ({
  result: { rendered, hidden, unplaced_rendered: false },
});

/** The dataset policies a filter takes (by their span), or its status. */
const datasets = (value: ReportFilterLimits) =>
  value.status === 'on'
    ? value.limits.levels
        .filter(level => level.source === 'dataset')
        .map(level => level.policy?.max_span?.quantity)
    : value.status;

const renderedCalls = () => fetchMock.callHistory.calls(RENDERED);

const sentQuery = (index = -1) =>
  new URL(renderedCalls().at(index)?.url ?? '').searchParams.get('q') ?? '';

const renderLimits = (state: unknown) =>
  renderHook(
    ({ dashboardState }) => useDashboardFilterLimits(1, dashboardState),
    { initialProps: { dashboardState: state } },
  );

const enableFlags = (...flags: FeatureFlag[]) =>
  (isFeatureEnabled as jest.Mock).mockImplementation((flag: FeatureFlag) =>
    flags.includes(flag),
  );

beforeAll(() => {
  SupersetClient.configure().init();
});

beforeEach(() => {
  enableFlags(FeatureFlag.TimeRangeLimits, FeatureFlag.AlertReportTabs);
  fetchMock.get(LIMITS, limits);
  fetchMock.get(CHARTS, charts);
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
});

test('keeps the last answer while a tab change loads', async () => {
  let release: () => void = () => {};
  fetchMock.get(RENDERED, ({ url }: { url: string }) =>
    url.includes('TAB-B')
      ? new Promise(resolve => {
          release = () => resolve(answer([12], [11]));
        })
      : answer([11], [12]),
  );

  const { result, rerender } = renderLimits({ anchor: 'TAB-A' });
  await waitFor(() =>
    expect(datasets(result.current.limitsFor([11, 12]))).toEqual([5]),
  );

  rerender({ dashboardState: { anchor: 'TAB-B' } });
  await waitFor(() => expect(renderedCalls()).toHaveLength(2));

  expect(datasets(result.current.limitsFor([11, 12]))).toEqual([5]);
  release();
  await waitFor(() =>
    expect(datasets(result.current.limitsFor([11, 12]))).toEqual([6]),
  );
});

test('sends the tab keys with ALERT_REPORT_TABS off and lets the server decide', async () => {
  enableFlags(FeatureFlag.TimeRangeLimits);
  fetchMock.get(RENDERED, answer([11, 12], []));

  const { result } = renderLimits({ anchor: 'TAB-A', activeTabs: ['TAB-B'] });
  await waitFor(() =>
    expect(datasets(result.current.limitsFor([11, 12]))).toEqual([5, 6]),
  );

  expect(rison.decode(sentQuery())).toEqual({
    dashboard_id: 1,
    dashboard_state: { anchor: 'TAB-A', activeTabs: ['TAB-B'] },
  });
});

test.each([
  [{ anchor: '["TAB-1"]' }, `('anchor':'["TAB-1"]')`],
  [{ anchor: '[]' }, `('anchor':'[]')`],
  [{ hash: '#h' }, `('hash':'#h')`],
  [
    { activeTabs: ["it's", 'a!b'], anchor: null },
    `('anchor':!n,'activeTabs':!('it!'s','a!!b'))`,
  ],
])(
  'quotes every string of the dashboard state %j for the server',
  async (state, sent) => {
    fetchMock.get(RENDERED, answer([11, 12], []));

    const { result } = renderLimits(state);
    await waitFor(() =>
      expect(datasets(result.current.limitsFor([11, 12]))).toEqual([5, 6]),
    );

    expect(sentQuery()).toBe(`(dashboard_id:1,dashboard_state:${sent})`);
  },
);
