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

import { init } from 'echarts';
import { render } from 'spec/helpers/testing-library';
import AlertResultHistoryChart, {
  HistoryPoint,
} from './AlertResultHistoryChart';

jest.mock('echarts', () => ({
  init: jest.fn(),
}));

const chart = {
  setOption: jest.fn(),
  resize: jest.fn(),
  dispose: jest.fn(),
};

const points: HistoryPoint[] = [
  [Date.parse('2026-01-01T00:00:00Z'), 10],
  [Date.parse('2026-01-02T00:00:00Z'), 20],
];

const originalResizeObserver = global.ResizeObserver;

class MockResizeObserver {
  readonly callback: ResizeObserverCallback;

  static observeMock = jest.fn();

  static disconnectMock = jest.fn();

  static callbackMock: ResizeObserverCallback | undefined;

  unobserve = jest.fn();

  observe = MockResizeObserver.observeMock;

  disconnect = MockResizeObserver.disconnectMock;

  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
    MockResizeObserver.callbackMock = callback;
  }
}

beforeEach(() => {
  jest.clearAllMocks();
  MockResizeObserver.observeMock.mockReset();
  MockResizeObserver.disconnectMock.mockReset();
  MockResizeObserver.callbackMock = undefined;
  (init as jest.Mock).mockReturnValue(chart);
  global.ResizeObserver = MockResizeObserver as typeof ResizeObserver;
});

afterEach(() => {
  global.ResizeObserver = originalResizeObserver;
});

test('initializes an ECharts time-series chart with the supplied points', () => {
  const { container } = render(<AlertResultHistoryChart points={points} />);

  expect(
    container.querySelector('[data-test="alert-result-history-chart"]'),
  ).toHaveStyle({
    width: '100%',
    height: '400px',
  });
  expect(init).toHaveBeenCalledTimes(1);

  const [[option]] = chart.setOption.mock.calls;
  expect(option.useUTC).toBe(true);
  expect(option.xAxis.type).toBe('time');
  expect(option.xAxis.name).toBe('Time (UTC)');
  expect(option.xAxis.nameLocation).toBe('middle');
  expect(option.xAxis.axisLabel.formatter).toBe('{MM}-{dd} {HH}:{mm}');
  expect(option.yAxis.type).toBe('value');
  expect(option.yAxis.name).toBe('Value');
  expect(option.yAxis.nameLocation).toBe('middle');
  expect(option.grid).toEqual({ left: 72, right: 24, top: 24, bottom: 48 });
  expect(option.tooltip).toEqual({ trigger: 'axis' });
  expect(option.series[0].data).toEqual(points);
  expect(option.series[0].showSymbol).toBe(true);
});

test('shows symbols at 100 points and hides them above 100 points', () => {
  const hundredPoints = Array.from(
    { length: 100 },
    (_, index) => [index * 1000, index] as HistoryPoint,
  );
  const manyPoints = Array.from(
    { length: 101 },
    (_, index) => [index * 1000, index] as HistoryPoint,
  );

  const { rerender } = render(
    <AlertResultHistoryChart points={hundredPoints} />,
  );

  expect(chart.setOption.mock.calls[0][0].series[0].showSymbol).toBe(true);

  rerender(<AlertResultHistoryChart points={manyPoints} />);

  expect(chart.setOption.mock.calls[1][0].series[0].showSymbol).toBe(false);
});

test('uses updated points when the supplied data changes', () => {
  const { rerender } = render(<AlertResultHistoryChart points={points} />);
  const updatedPoints: HistoryPoint[] = [
    [Date.parse('2026-02-01T00:00:00Z'), 30],
  ];

  rerender(<AlertResultHistoryChart points={updatedPoints} />);

  expect(chart.dispose).toHaveBeenCalledTimes(1);
  expect(chart.setOption.mock.calls[1][0].series[0].data).toEqual(
    updatedPoints,
  );
});

test('uses a custom height and resizes with its container', () => {
  const { container } = render(
    <AlertResultHistoryChart points={points} height={240} />,
  );

  expect(
    container.querySelector('[data-test="alert-result-history-chart"]'),
  ).toHaveStyle({
    height: '240px',
  });
  expect(MockResizeObserver.observeMock).toHaveBeenCalled();

  const chartContainer = container.querySelector(
    '[data-test="alert-result-history-chart"]',
  );
  expect(MockResizeObserver.observeMock).toHaveBeenCalledWith(chartContainer);

  expect(MockResizeObserver.callbackMock).toBeDefined();
  MockResizeObserver.callbackMock?.([], {} as ResizeObserver);

  expect(chart.resize).toHaveBeenCalledTimes(1);
});

test('initializes without resize observation when ResizeObserver is unavailable', () => {
  Object.defineProperty(global, 'ResizeObserver', {
    configurable: true,
    value: undefined,
  });

  const { unmount } = render(<AlertResultHistoryChart points={points} />);

  expect(init).toHaveBeenCalledTimes(1);
  unmount();
  expect(chart.dispose).toHaveBeenCalledTimes(1);
});

test('disposes the chart and disconnects resize observation on unmount', () => {
  const { unmount } = render(<AlertResultHistoryChart points={points} />);

  unmount();

  expect(MockResizeObserver.disconnectMock).toHaveBeenCalled();
  expect(chart.dispose).toHaveBeenCalledTimes(1);
});
