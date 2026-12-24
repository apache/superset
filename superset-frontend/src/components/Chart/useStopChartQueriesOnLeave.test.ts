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
import { logging } from '@apache-superset/core/utils';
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
  | 'id'
  | 'chartStatus'
  | 'chartUpdateEndTime'
  | 'latestQueryId'
  | 'latestSecondaryQueryId'
  | 'queryController'
>;

const loadingChart = (clientId: string, id = 1): ChartRun => ({
  id,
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
    chartId: 1,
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
  // Hydrated on a dashboard but never started: no run to stop or re-run.
  expect(
    getRunningChartQuery({
      ...loadingChart('never-started'),
      latestQueryId: undefined,
      queryController: null,
    }),
  ).toBeNull();
  expect(getRunningChartQuery(undefined)).toBeNull();
});

test('leaving stops Query B of a two-dataset chart as well as Query A', () => {
  const running = {
    ...loadingChart('query-a'),
    latestSecondaryQueryId: 'query-b',
  };
  expect(getRunningChartQuery(running)).toEqual({
    chartId: 1,
    clientId: 'query-a',
    secondaryClientId: 'query-b',
    controller: running.queryController,
  });

  const { unmount } = renderHook(() =>
    useStopChartQueriesOnLeave(() => runningQueries([running])),
  );
  unmount();

  expect(running.queryController?.signal.aborted).toBe(true);
  expect(mockedStopChartQuery.mock.calls).toEqual([
    ['query-a', { keepalive: true }],
    ['query-b', { keepalive: true }],
  ]);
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

test.each([
  [
    'throws',
    () => {
      throw new Error('client not configured');
    },
  ],
  ['rejects', () => Promise.reject(new Error('network error'))],
])(
  'a stop call that %s does not keep the other queries from being stopped',
  async (_, failingStop) => {
    const loggedError = jest
      .spyOn(logging, 'error')
      .mockImplementation(() => {});
    mockedStopChartQuery.mockImplementationOnce(failingStop);
    const first = loadingChart('first');
    const second = loadingChart('second');
    renderHook(() =>
      useStopChartQueriesOnLeave(() => runningQueries([first, second])),
    );

    await act(async () => {
      window.dispatchEvent(new Event('pagehide'));
    });

    expect(first.queryController?.signal.aborted).toBe(true);
    expect(second.queryController?.signal.aborted).toBe(true);
    expect(mockedStopChartQuery.mock.calls.map(([id]) => id)).toEqual([
      'first',
      'second',
    ]);
    expect(loggedError).toHaveBeenCalledTimes(1);
    loggedError.mockRestore();
  },
);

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

test('a new leaveKey stops the queries started for the previous one', () => {
  const running = loadingChart('previous-page');
  const { rerender } = renderHook(
    ({ leaveKey }: { leaveKey: string }) =>
      useStopChartQueriesOnLeave(() => runningQueries([running]), {
        leaveKey,
      }),
    { initialProps: { leaveKey: 'first' } },
  );
  rerender({ leaveKey: 'first' });
  expect(mockedStopChartQuery).not.toHaveBeenCalled();

  rerender({ leaveKey: 'second' });

  expect(running.queryController?.signal.aborted).toBe(true);
  expect(mockedStopChartQuery).toHaveBeenCalledWith('previous-page', {
    keepalive: true,
  });
});

test('a page restored from the back/forward cache hands back what pagehide stopped', () => {
  const onRestore = jest.fn();
  const running = loadingChart('running', 7);
  renderHook(() =>
    useStopChartQueriesOnLeave(() => runningQueries([running]), {
      onRestore,
    }),
  );

  act(() => {
    window.dispatchEvent(new Event('pagehide'));
  });
  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: false }),
    );
  });
  expect(onRestore).not.toHaveBeenCalled();

  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: true }),
    );
  });
  expect(onRestore).toHaveBeenCalledTimes(1);
  expect(onRestore.mock.calls[0][0]).toEqual([
    expect.objectContaining({ chartId: 7, clientId: 'running' }),
  ]);

  // Handed back once; a later restore with nothing stopped calls nothing.
  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: true }),
    );
  });
  expect(onRestore).toHaveBeenCalledTimes(1);
});
