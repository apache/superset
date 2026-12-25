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
import type { QueryFormData } from '@superset-ui/core';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import ChartRenderer, {
  chartFilters,
  chartFormData,
  type SavedChart,
} from './ChartRenderer';

// Control defaults come from the registered plugins' control panels; the
// test only needs to know they were asked for.
jest.mock('src/explore/store', () => ({
  applyDefaultFormData: (formData: Record<string, unknown>) => ({
    border_color: 'default',
    ...formData,
  }),
}));

jest.mock('src/core/charts/AssetChart', () => ({
  __esModule: true,
  default: ({ formData }: { formData: QueryFormData }) => (
    <pre data-test="asset-chart">{JSON.stringify(formData)}</pre>
  ),
}));

const chart: SavedChart = {
  vizType: 'table',
  datasourceId: 3,
  datasourceType: 'table',
  params: { metrics: ['count'], adhoc_filters: [] },
};

const filter = (filterNodeId: string, value: unknown) => ({
  filterNodeId,
  value,
});

const widget = (
  props: Record<string, unknown>,
  filters: CanvasRendererProps['filters'] = [],
) =>
  ({
    canvasId: 7,
    nodeId: 'sales',
    widgetType: 'chart',
    props,
    filters,
    crossFilters: [],
    refreshKey: 0,
  }) as unknown as CanvasRendererProps;

beforeEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

test('filters on the chart dataset become query filters; others are left out', () => {
  expect(
    chartFilters(
      [
        filter('region', { datasetId: 3, column: 'region', values: ['EU'] }),
        filter('when', { datasetId: 3, column: 'ds', timeRange: 'Last week' }),
        filter('other', { datasetId: 9, column: 'region', values: ['US'] }),
        filter('empty', { datasetId: 3, column: 'region', values: [] }),
      ],
      chart,
    ),
  ).toEqual([
    { col: 'region', op: 'IN', val: ['EU'] },
    { col: 'ds', op: 'TEMPORAL_RANGE', val: 'Last week' },
  ]);
});

test("a global time range becomes the chart's own time_range", () => {
  const formData = chartFormData(chart, [], { timeRange: 'Last year' });
  expect(formData.extra_form_data).toEqual({ time_range: 'Last year' });
  // A time range on the chart's own dataset wins over the global one.
  expect(
    chartFormData(
      chart,
      [{ col: 'ds', op: 'TEMPORAL_RANGE', val: 'Last week' }],
      { timeRange: 'Last year' },
    ).extra_form_data,
  ).toEqual({
    filters: [{ col: 'ds', op: 'TEMPORAL_RANGE', val: 'Last week' }],
  });
  // The column-less value is not a column filter for the chart's dataset.
  expect(
    chartFilters([filter('when', { timeRange: 'Last year' })], chart),
  ).toEqual([]);
});

test('the form data keeps the saved params, fills control defaults and names the chart and dataset', () => {
  const formData = chartFormData(chart, [
    { col: 'region', op: 'IN', val: ['EU'] },
  ]);
  expect(formData).toEqual({
    border_color: 'default',
    metrics: ['count'],
    adhoc_filters: [],
    viz_type: 'table',
    datasource: '3__table',
    extra_form_data: { filters: [{ col: 'region', op: 'IN', val: ['EU'] }] },
  });
  expect(
    chartFormData(
      { ...chart, params: { label_colors: { EU: '#000', US: '#111' } } },
      [],
      {
        chartId: 42,
        colors: { scheme: 'bnbColors', labelColors: { EU: '#fff' } },
      },
    ),
  ).toMatchObject({
    slice_id: 42,
    color_scheme: 'bnbColors',
    label_colors: { EU: '#fff', US: '#111' },
  });
  // Without filters the saved extra_form_data is passed through untouched.
  expect(
    chartFormData(
      { ...chart, params: { extra_form_data: { time_range: 'Last day' } } },
      [],
    ).extra_form_data,
  ).toEqual({ time_range: 'Last day' });
});

test('the saved chart is read once and drawn with the canvas filters', async () => {
  fetchMock.get('glob:*/api/v1/chart/42', {
    result: {
      viz_type: 'table',
      datasource_id: 3,
      datasource_type: 'table',
      params: JSON.stringify({ metrics: ['count'] }),
    },
  });
  render(
    <ChartRenderer
      {...widget({ chartId: 42 }, [
        filter('region', { datasetId: 3, column: 'region', values: ['EU'] }),
      ])}
    />,
    { useRedux: true },
  );

  const drawn = await screen.findByTestId('asset-chart');
  expect(JSON.parse(drawn.textContent ?? '')).toEqual({
    border_color: 'default',
    metrics: ['count'],
    viz_type: 'table',
    datasource: '3__table',
    slice_id: 42,
    extra_form_data: { filters: [{ col: 'region', op: 'IN', val: ['EU'] }] },
  });
  expect(fetchMock.callHistory.calls('glob:*/api/v1/chart/42')).toHaveLength(1);
});

test('a chart that cannot be read shows the error with a retry', async () => {
  fetchMock.get('glob:*/api/v1/chart/42', {
    status: 500,
    body: { message: 'Server error' },
  });
  render(<ChartRenderer {...widget({ chartId: 42 })} />, { useRedux: true });

  await waitFor(() =>
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument(),
  );
  expect(screen.queryByTestId('asset-chart')).not.toBeInTheDocument();
});

test('a chart the viewer cannot see says so, with no retry', async () => {
  fetchMock.get('glob:*/api/v1/chart/42', {
    status: 404,
    body: { message: 'Not found' },
  });
  render(<ChartRenderer {...widget({ chartId: 42 })} />, { useRedux: true });

  expect(
    await screen.findByText(
      "This widget's chart doesn't exist, or you don't have access to it.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: /retry/i }),
  ).not.toBeInTheDocument();
});

test('a widget without a chart id says so instead of querying', () => {
  render(<ChartRenderer {...widget({})} />, { useRedux: true });

  expect(screen.getByText('This widget names no chart.')).toBeInTheDocument();
  expect(fetchMock.callHistory.calls()).toHaveLength(0);
});
