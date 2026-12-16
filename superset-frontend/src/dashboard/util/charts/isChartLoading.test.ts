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
import isChartLoading, {
  getAutoRefreshSkipCapMs,
  shouldAutoRefreshSkipChart,
} from './isChartLoading';

const NOW = 1_000_000_000;

beforeEach(() => {
  jest.useFakeTimers();
  jest.setSystemTime(NOW);
});

afterEach(() => {
  jest.useRealTimers();
});

const stateWith = (
  chartUpdateStartTime: number,
  conf: Record<string, unknown> = { SUPERSET_WEBSERVER_TIMEOUT: 60 },
  refreshFrequency = 10,
) => ({
  charts: { 1: { chartUpdateStartTime, chartUpdateEndTime: null } },
  dashboardInfo: { common: { conf } },
  dashboardState: { refreshFrequency },
});

test('isChartLoading is true while a request is open and false once it ended', () => {
  expect(
    isChartLoading({ chartUpdateStartTime: 2, chartUpdateEndTime: 1 }),
  ).toBe(true);
  expect(
    isChartLoading({ chartUpdateStartTime: 1, chartUpdateEndTime: 2 }),
  ).toBe(false);
  expect(isChartLoading(undefined)).toBe(false);
});

test('isChartLoading ignores how long the request has been open without a cap', () => {
  expect(
    isChartLoading({ chartUpdateStartTime: 1, chartUpdateEndTime: null }),
  ).toBe(true);
});

test('isChartLoading stops counting a request open for longer than the cap', () => {
  const chart = { chartUpdateStartTime: NOW - 5000, chartUpdateEndTime: null };
  expect(isChartLoading(chart, 5000)).toBe(true);
  expect(isChartLoading(chart, 4999)).toBe(false);
});

test('the skip cap is the larger of the request timeout and the refresh interval', () => {
  expect(getAutoRefreshSkipCapMs(stateWith(NOW))).toBe(60000);
  expect(getAutoRefreshSkipCapMs(stateWith(NOW, undefined, 300))).toBe(300000);
});

test('the skip cap has no limit when neither a timeout nor an interval is set', () => {
  expect(getAutoRefreshSkipCapMs(stateWith(NOW, {}, 0))).toBe(Infinity);
});

test('an automatic refresh skips a chart loading within the cap', () => {
  expect(shouldAutoRefreshSkipChart(stateWith(NOW - 60000), 1)).toBe(true);
});

test('an automatic refresh no longer skips a chart loading past the cap', () => {
  expect(shouldAutoRefreshSkipChart(stateWith(NOW - 60001), 1)).toBe(false);
});
