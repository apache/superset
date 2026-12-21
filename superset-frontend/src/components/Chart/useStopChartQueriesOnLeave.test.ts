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
import { act, renderHook } from '@testing-library/react';
import { stopChartQuery } from 'src/explore/exploreUtils';
import type { ChartState } from 'src/explore/types';
import useStopChartQueriesOnLeave, {
  getRunningChartQuery,
  type RunningChartQuery,
} from './useStopChartQueriesOnLeave';

jest.mock('src/explore/exploreUtils', () => ({
  stopChartQuery: jest.fn(() => Promise.resolve()),
}));

const mockedStopChartQuery = stopChartQuery as jest.MockedFunction<
  typeof stopChartQuery
>;

type ChartRun = Pick<
  ChartState,
  'chartStatus' | 'chartUpdateEndTime' | 'latestQueryId' | 'queryController'
>;

const loadingChart = (clientId: string): ChartRun => ({
  chartStatus: 'loading',
  chartUpdateEndTime: null,
  latestQueryId: clientId,
  queryController: new AbortController(),
});

const runningQueries = (charts: ChartRun[]): RunningChartQuery[] =>
  charts
    .map(getRunningChartQuery)
    .filter((query): query is RunningChartQuery => query !== null);

beforeEach(() => {
  mockedStopChartQuery.mockClear();
});

test('getRunningChartQuery only reports a chart whose run is in flight', () => {
  const running = loadingChart('running');
  expect(getRunningChartQuery(running)).toEqual({
    clientId: 'running',
    controller: running.queryController,
  });
  expect(
    getRunningChartQuery({
      ...loadingChart('finished'),
      chartStatus: 'success',
      chartUpdateEndTime: 1700000000000,
    }),
  ).toBeNull();
  // A queued trigger still carrying the previous, finished run's id.
  expect(
    getRunningChartQuery({
      ...loadingChart('queued'),
      chartUpdateEndTime: 1700000000000,
    }),
  ).toBeNull();
  expect(getRunningChartQuery(undefined)).toBeNull();
});

test('unmounting stops every in-flight chart query and nothing else', () => {
  const first = loadingChart('first');
  const second = loadingChart('second');
  const done: ChartRun = {
    ...loadingChart('done'),
    chartStatus: 'success',
    chartUpdateEndTime: 1700000000000,
  };
  const { unmount } = renderHook(() =>
    useStopChartQueriesOnLeave(() => runningQueries([first, second, done])),
  );
  expect(mockedStopChartQuery).not.toHaveBeenCalled();

  unmount();

  expect(first.queryController?.signal.aborted).toBe(true);
  expect(second.queryController?.signal.aborted).toBe(true);
  expect(done.queryController?.signal.aborted).toBe(false);
  expect(mockedStopChartQuery.mock.calls).toEqual([
    ['first', { keepalive: true }],
    ['second', { keepalive: true }],
  ]);
});

test('pagehide stops in-flight chart queries once, even if unmount follows', () => {
  const running = loadingChart('running');
  const { unmount } = renderHook(() =>
    useStopChartQueriesOnLeave(() => runningQueries([running])),
  );

  act(() => {
    window.dispatchEvent(new Event('pagehide'));
  });
  expect(running.queryController?.signal.aborted).toBe(true);
  expect(mockedStopChartQuery).toHaveBeenCalledTimes(1);
  expect(mockedStopChartQuery).toHaveBeenCalledWith('running', {
    keepalive: true,
  });

  unmount();
  expect(mockedStopChartQuery).toHaveBeenCalledTimes(1);
});

test('reads the queries in flight at leave time, not at mount', () => {
  let charts: ChartRun[] = [];
  const { unmount } = renderHook(() =>
    useStopChartQueriesOnLeave(() => runningQueries(charts)),
  );
  charts = [loadingChart('started-later')];

  unmount();

  expect(mockedStopChartQuery).toHaveBeenCalledWith('started-later', {
    keepalive: true,
  });
});
