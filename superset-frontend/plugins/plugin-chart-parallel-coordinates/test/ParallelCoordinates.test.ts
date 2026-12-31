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
import ParallelCoordinates from '../src/ParallelCoordinates';

type BrushExtents = Record<string, number[]>;

interface CapturedChart {
  brushExtents(extents?: BrushExtents): BrushExtents;
  brushed(): Record<string, unknown>[] | false;
}

const mockCharts: CapturedChart[] = [];

jest.mock('../src/vendor/parcoords/d3.parcoords', () => {
  (globalThis as unknown as { d3: unknown }).d3 = jest.requireActual('d3v3');
  const actual = jest.requireActual('../src/vendor/parcoords/d3.parcoords');
  return {
    __esModule: true,
    default: (config?: Record<string, unknown>) => {
      const factory = actual.default(config);
      return (element: Element | null) => {
        const chart = factory(element);
        mockCharts.push(chart);
        return chart;
      };
    },
  };
});

const lastChart = () => mockCharts[mockCharts.length - 1];

const data = Array.from({ length: 20 }, (_, i) => ({
  id: `row${i}`,
  a: i,
  b: i * 2,
}));

const baseProps = {
  data,
  width: 600,
  height: 400,
  colorMetric: '',
  defaultLineColor: '#000',
  includeSeries: false,
  isDarkMode: false,
  linearColorScheme: '',
  metrics: ['a', 'b'],
  series: 'id',
  showDatatable: false,
};

const renderInto = () => {
  const element = document.createElement('div');
  document.body.appendChild(element);
  return element;
};

beforeAll(() => {
  const context = new Proxy(
    {},
    {
      get: (target: Record<string | symbol, unknown>, key) =>
        key in target ? target[key] : () => {},
      set: (target: Record<string | symbol, unknown>, key, value) => {
        target[key] = value;
        return true;
      },
    },
  );
  jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockImplementation(() => context as unknown as CanvasRenderingContext2D);
});

beforeEach(() => {
  mockCharts.length = 0;
  document.body.innerHTML = '';
});

test('keeps brush extents when re-rendered with a new size', () => {
  const element = renderInto();
  ParallelCoordinates(element, baseProps);
  lastChart().brushExtents({ a: [5, 10] });

  ParallelCoordinates(element, { ...baseProps, width: 400, height: 300 });

  expect(mockCharts).toHaveLength(2);
  expect(lastChart().brushExtents()).toEqual({ a: [5, 10] });
  expect(lastChart().brushed()).toHaveLength(6);
});

test('shows the kept brush selection in the data table after a resize', () => {
  const element = renderInto();
  ParallelCoordinates(element, { ...baseProps, showDatatable: true });
  lastChart().brushExtents({ a: [5, 10] });

  ParallelCoordinates(element, {
    ...baseProps,
    showDatatable: true,
    width: 400,
  });

  expect(element.querySelectorAll('.grid .row')).toHaveLength(6);
});

test('discards brush extents when the data changes', () => {
  const element = renderInto();
  ParallelCoordinates(element, baseProps);
  lastChart().brushExtents({ a: [5, 10] });

  ParallelCoordinates(element, { ...baseProps, data: [...data] });

  expect(lastChart().brushExtents()).toEqual({});
});

test('discards brush extents when the metrics change', () => {
  const element = renderInto();
  ParallelCoordinates(element, baseProps);
  lastChart().brushExtents({ a: [5, 10] });

  ParallelCoordinates(element, { ...baseProps, metrics: ['a'] });

  expect(lastChart().brushExtents()).toEqual({});
});

test('keeps the series axis brush only while the chart height is unchanged', () => {
  const element = renderInto();
  const props = { ...baseProps, includeSeries: true };
  ParallelCoordinates(element, props);
  lastChart().brushExtents({ id: [0, 100], a: [5, 10] });
  const extents = lastChart().brushExtents();

  ParallelCoordinates(element, { ...props, width: 400 });
  expect(lastChart().brushExtents()).toEqual(extents);

  ParallelCoordinates(element, { ...props, width: 400, height: 300 });
  expect(lastChart().brushExtents()).toEqual({ a: [5, 10] });
});

test('starts without brushes in a new container', () => {
  ParallelCoordinates(renderInto(), baseProps);
  lastChart().brushExtents({ a: [5, 10] });

  ParallelCoordinates(renderInto(), baseProps);

  expect(lastChart().brushExtents()).toEqual({});
});
