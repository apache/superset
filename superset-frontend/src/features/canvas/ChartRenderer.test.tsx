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
  savedChartParams,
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

test('an excluding filter keeps the values it does not name', () => {
  expect(
    chartFilters(
      [
        filter('state', {
          datasetId: 3,
          column: 'state',
          values: ['other'],
          exclude: true,
        }),
      ],
      chart,
    ),
  ).toEqual([{ col: 'state', op: 'NOT IN', val: ['other'] }]);
});

test("a time range on the chart's own time column becomes its time_range", () => {
  // The server replaces a TEMPORAL_RANGE filter on the time column with the
  // chart's own range, so as a filter it would be dropped.
  const timed = {
    ...chart,
    params: { ...chart.params, granularity_sqla: 'ds' },
  };
  expect(
    chartFormData(
      timed,
      [
        { col: 'ds', op: 'TEMPORAL_RANGE', val: '1990 : 2005' },
        { col: 'region', op: 'IN', val: ['EU'] },
      ],
      { timeRange: 'Last year' },
    ).extra_form_data,
  ).toEqual({
    filters: [{ col: 'region', op: 'IN', val: ['EU'] }],
    time_range: '1990 : 2005',
  });
  // On another temporal column it stays a filter.
  expect(
    chartFormData(
      { ...chart, params: { ...chart.params, x_axis: 'created' } },
      [{ col: 'ds', op: 'TEMPORAL_RANGE', val: 'Last week' }],
    ).extra_form_data,
  ).toEqual({
    filters: [{ col: 'ds', op: 'TEMPORAL_RANGE', val: 'Last week' }],
  });
  // With a range on another column too, the chart's own still applies.
  expect(
    chartFormData(timed, [
      { col: 'ds', op: 'TEMPORAL_RANGE', val: '1990 : 2005' },
      { col: 'created', op: 'TEMPORAL_RANGE', val: 'Last week' },
    ]).extra_form_data,
  ).toEqual({
    filters: [{ col: 'created', op: 'TEMPORAL_RANGE', val: 'Last week' }],
    time_range: '1990 : 2005',
  });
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
    status: 404,
    body: { message: 'Not found' },
  });
  render(<ChartRenderer {...widget({ chartId: 42 })} />, { useRedux: true });

  await waitFor(() =>
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument(),
  );
  expect(screen.queryByTestId('asset-chart')).not.toBeInTheDocument();
});

test('a widget without a chart id says so instead of querying', () => {
  render(<ChartRenderer {...widget({})} />, { useRedux: true });

  expect(screen.getByText('This widget names no chart.')).toBeInTheDocument();
  expect(fetchMock.callHistory.calls()).toHaveLength(0);
});

test('legacy since and until become the time range a dashboard reads', () => {
  expect(
    savedChartParams(
      JSON.stringify({ since: '2014-01-01', until: 'now', metric: 'count' }),
    ),
  ).toEqual({ time_range: '2014-01-01 : now', metric: 'count' });
  expect(savedChartParams(JSON.stringify({ until: '2010' }))).toEqual({
    time_range: ' : 2010',
  });
});

test('a time column filtered by "No filter" queries all time', () => {
  const adhoc = [{ subject: 'ds', comparator: 'No filter' }];
  expect(
    savedChartParams(
      JSON.stringify({ granularity_sqla: 'ds', adhoc_filters: adhoc }),
    ),
  ).toEqual({
    granularity_sqla: 'ds',
    adhoc_filters: adhoc,
    time_range: 'No filter',
  });
  expect(
    savedChartParams(
      JSON.stringify({
        granularity_sqla: 'ds',
        adhoc_filters: adhoc,
        time_range: 'Last week',
      }),
    ).time_range,
  ).toBe('Last week');
});
