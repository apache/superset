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

interface MockParcoordChart {
  width: jest.Mock;
  height: jest.Mock;
  color: jest.Mock;
  alpha: jest.Mock;
  composite: jest.Mock;
  data: jest.Mock;
  dimensions: jest.Mock;
  types: jest.Mock;
  render: jest.Mock;
  createAxes: jest.Mock;
  shadows: jest.Mock;
  reorderable: jest.Mock;
  brushMode: jest.Mock;
  brushExtents: jest.Mock<
    Record<string, number[]> | void,
    [Record<string, number[]>?]
  >;
  highlight: jest.Mock;
  unhighlight: jest.Mock;
  on: jest.Mock;
}

const mockCharts: MockParcoordChart[] = [];
let mockNextExtents: Record<string, number[]> = {};

function mockCreateMockChart(
  extentsToReturn: Record<string, number[]>,
): MockParcoordChart {
  const chart = {} as MockParcoordChart;
  const chain = () => chart;

  chart.width = jest.fn(chain);
  chart.height = jest.fn(chain);
  chart.color = jest.fn(chain);
  chart.alpha = jest.fn(chain);
  chart.composite = jest.fn(chain);
  chart.data = jest.fn(chain);
  chart.dimensions = jest.fn(chain);
  chart.types = jest.fn(chain);
  chart.render = jest.fn(chain);
  chart.createAxes = jest.fn(chain);
  chart.shadows = jest.fn(chain);
  chart.reorderable = jest.fn(chain);
  chart.brushMode = jest.fn(chain);
  chart.brushExtents = jest.fn((extents?: Record<string, number[]>) =>
    extents === undefined ? extentsToReturn : undefined,
  );
  chart.highlight = jest.fn();
  chart.unhighlight = jest.fn();
  chart.on = jest.fn();

  return chart;
}

jest.mock('../src/vendor/parcoords/d3.parcoords', () => ({
  __esModule: true,
  default: () => () => {
    const chart = mockCreateMockChart(mockNextExtents);
    mockCharts.push(chart);
    return chart;
  },
}));

const sampleData: Record<string, unknown>[] = [
  { series: 'A', metric1: 10, metric2: 20 },
  { series: 'B', metric1: 30, metric2: 40 },
];

const createBaseProps = (
  data: Record<string, unknown>[] = sampleData,
): Parameters<typeof ParallelCoordinates>[1] => ({
  data,
  width: 800,
  height: 600,
  colorMetric: '',
  defaultLineColor: '#1f77b4',
  includeSeries: false,
  isDarkMode: false,
  linearColorScheme: 'superset_seq_1',
  metrics: ['metric1', 'metric2'],
  series: 'series',
  showDatatable: false,
});

beforeEach(() => {
  mockCharts.length = 0;
  mockNextExtents = { metric1: [10, 25] };
});

test('restores brush extents on re-render when data reference and columns are unchanged', () => {
  const element = document.createElement('div');
  const props = createBaseProps();

  ParallelCoordinates(element, props);
  ParallelCoordinates(element, { ...props, width: 1000, height: 500 });

  expect(mockCharts).toHaveLength(2);
  expect(mockCharts[0].brushExtents).toHaveBeenCalledWith();
  expect(mockCharts[1].brushExtents).toHaveBeenCalledTimes(1);
  expect(mockCharts[1].brushExtents).toHaveBeenCalledWith({
    metric1: [10, 25],
  });
});

test('does not restore brush extents when data reference changes', () => {
  const element = document.createElement('div');
  const initialProps = createBaseProps(sampleData);

  ParallelCoordinates(element, initialProps);
  ParallelCoordinates(
    element,
    createBaseProps(sampleData.map(row => ({ ...row }))),
  );

  expect(mockCharts).toHaveLength(2);
  expect(mockCharts[0].brushExtents).not.toHaveBeenCalled();
  expect(mockCharts[1].brushExtents).not.toHaveBeenCalled();
});

test('does not restore brush extents when columns change', () => {
  const element = document.createElement('div');
  const initialProps = createBaseProps();

  ParallelCoordinates(element, initialProps);
  ParallelCoordinates(element, {
    ...initialProps,
    metrics: ['metric1', 'metric3'],
  });

  expect(mockCharts).toHaveLength(2);
  expect(mockCharts[0].brushExtents).not.toHaveBeenCalled();
  expect(mockCharts[1].brushExtents).not.toHaveBeenCalled();
});
