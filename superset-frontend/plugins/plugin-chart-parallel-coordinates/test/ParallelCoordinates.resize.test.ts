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
interface RealParcoordChart {
  flip(dimension: string): void;
  yscale: Record<string, (value: string | number) => number>;
  brushExtents: {
    (): Record<string, number[]>;
    (extents: Record<string, number[]>): void;
  };
  state: {
    brushed: Record<string, unknown>[] | false;
  };
}

const mockCreatedCharts: RealParcoordChart[] = [];

jest.mock('../src/vendor/parcoords/d3.parcoords', () => {
  const actual = jest.requireActual<{
    default: (config?: unknown) => (selection: unknown) => RealParcoordChart;
  }>('../src/vendor/parcoords/d3.parcoords');

  return {
    __esModule: true,
    default: (config?: unknown) => (selection: unknown) => {
      const chart = actual.default(config)(selection);
      mockCreatedCharts.push(chart);
      return chart;
    },
  };
});

const seriesData: Record<string, unknown>[] = [
  { series: 'A', metric1: 10, metric2: 20 },
  { series: 'B', metric1: 30, metric2: 40 },
  { series: 'C', metric1: 50, metric2: 60 },
  { series: 'D', metric1: 70, metric2: 80 },
  { series: 'E', metric1: 90, metric2: 100 },
];

beforeAll(() => {
  HTMLCanvasElement.prototype.getContext = jest.fn(() => ({
    clearRect: jest.fn(),
    beginPath: jest.fn(),
    moveTo: jest.fn(),
    lineTo: jest.fn(),
    stroke: jest.fn(),
    arc: jest.fn(),
    fill: jest.fn(),
    fillRect: jest.fn(),
    save: jest.fn(),
    restore: jest.fn(),
  })) as unknown as typeof HTMLCanvasElement.prototype.getContext;
});

beforeEach(() => {
  mockCreatedCharts.length = 0;
});

test('preserves series-axis brush selection when chart height is halved', async () => {
  Object.assign(window, { d3: jest.requireActual('d3v3') });
  const { default: ParallelCoordinates } =
    await import('../src/ParallelCoordinates');

  const element = document.createElement('div');
  const props: Parameters<typeof ParallelCoordinates>[1] = {
    data: seriesData,
    width: 800,
    height: 600,
    colorMetric: '',
    defaultLineColor: '#1f77b4',
    includeSeries: true,
    isDarkMode: false,
    linearColorScheme: 'superset_seq_1',
    metrics: ['metric1', 'metric2'],
    series: 'series',
    showDatatable: false,
  };

  ParallelCoordinates(element, props);
  expect(mockCreatedCharts).toHaveLength(1);

  const [initialChart] = mockCreatedCharts;
  const yB = initialChart.yscale.series('B');
  initialChart.brushExtents({ series: [yB - 5, yB + 5] });

  expect(initialChart.state.brushed).toEqual([
    expect.objectContaining({ series: 'B' }),
  ]);

  ParallelCoordinates(element, { ...props, height: 300 });
  expect(mockCreatedCharts).toHaveLength(2);

  const [, resizedChart] = mockCreatedCharts;
  expect(resizedChart.state.brushed).toEqual([
    expect.objectContaining({ series: 'B' }),
  ]);

  resizedChart.flip('series');
  const yBFlipped = resizedChart.yscale.series('B');
  resizedChart.brushExtents({ series: [yBFlipped - 5, yBFlipped + 5] });

  expect(resizedChart.state.brushed).toEqual([
    expect.objectContaining({ series: 'B' }),
  ]);

  ParallelCoordinates(element, { ...props, height: 600 });
  expect(mockCreatedCharts).toHaveLength(3);

  const [, , flippedReRenderedChart] = mockCreatedCharts;
  expect(flippedReRenderedChart.state.brushed).toEqual([
    expect.objectContaining({ series: 'B' }),
  ]);
});
