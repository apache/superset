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
import { render, waitFor } from '@testing-library/react';
import {
  ChartProps,
  getChartComponentRegistry,
  SqlaFormData,
} from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import pieTransform from '../../../plugin-chart-echarts/src/Pie/transformProps';
import { ChartWrapper } from '../../src/components/ChartWrapper';
import { ChartConfigFeature } from '../../src/types';
import { getChartConfigs } from '../../src/util/transformPropsUtil';

const VIZ_TYPE = 'cartodiagram_chart_wrapper_test';
type RenderedProps = {
  echartOptions: { series: { center: unknown; radius: unknown }[] };
  width: number;
  height: number;
};
const renderedProps = jest.fn<void, [RenderedProps]>();

const location = JSON.stringify({ type: 'Point', coordinates: [10, 51] });
const data = [
  { geom: location, cat: 'bar', total: 1 },
  { geom: location, cat: 'baz', total: 2 },
];
const halfDonutParams: SqlaFormData = {
  viz_type: 'pie',
  datasource: '1__table',
  slice_id: 1,
  groupby: ['cat'],
  metric: 'total',
  show_legend: false,
  donut: true,
  start_angle: 180,
  swept_angle: 180,
};

const halfDonutFeature = (): ChartConfigFeature => {
  // getChartConfigs nulls the size, as the Cartodiagram does for every chart.
  const chartProps = new ChartProps({
    width: 800,
    height: 600,
    theme: supersetTheme,
    formData: halfDonutParams,
    queriesData: [{ data }],
  });
  const [feature] = getChartConfigs(
    { viz_type: 'pie', params: halfDonutParams },
    'geom',
    chartProps,
    pieTransform,
  ).features;
  return feature;
};

const renderWrapper = (
  chartConfig: ChartConfigFeature,
  width: number,
  height: number,
) =>
  render(
    <ChartWrapper
      vizType={VIZ_TYPE}
      theme={supersetTheme}
      locale="en"
      width={width}
      height={height}
      chartConfig={chartConfig}
    />,
  );

const lastRenderedProps = () => renderedProps.mock.calls.at(-1)?.[0];
const lastRenderedSeries = () => lastRenderedProps()?.echartOptions.series[0];

beforeAll(() => {
  getChartComponentRegistry().registerValue(
    VIZ_TYPE,
    (props: RenderedProps) => {
      renderedProps(props);
      return null;
    },
  );
});

afterAll(() => {
  getChartComponentRegistry().remove(VIZ_TYPE);
});

beforeEach(() => {
  renderedProps.mockClear();
});

test('lays out a half donut at the size of a non-square overlay', async () => {
  const feature = halfDonutFeature();
  // Without a size, the transform assumes a square rect.
  expect(feature.properties.echartOptions.series[0].center).toEqual([
    '50%',
    '67.5%',
  ]);

  renderWrapper(feature, 200, 100);

  await waitFor(() => expect(renderedProps).toHaveBeenCalled());
  const series = lastRenderedSeries();
  expect(series?.center).toEqual([100, 85]);
  expect(series?.radius).toEqual(['60%', '140%']);
  expect(lastRenderedProps()).toMatchObject({
    width: 200,
    height: 100,
  });
});

test('lays out a half donut at the size of a square overlay', async () => {
  renderWrapper(halfDonutFeature(), 100, 100);

  await waitFor(() => expect(renderedProps).toHaveBeenCalled());
  const series = lastRenderedSeries();
  expect(series?.center).toEqual([50, 67.5]);
  expect(series?.radius).toEqual(['30%', '70%']);
});

test('passes the transformed props through when a chart has no getSizedProps', async () => {
  const echartOptions = { series: [{ center: ['50%', '50%'] }] };
  renderWrapper(
    {
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [10, 51] },
      properties: { echartOptions },
    },
    200,
    100,
  );

  await waitFor(() => expect(renderedProps).toHaveBeenCalled());
  expect(lastRenderedProps()).toMatchObject({
    echartOptions,
    width: 200,
    height: 100,
  });
});

test('lays out a half donut again when the overlay is resized', async () => {
  const feature = halfDonutFeature();
  const { rerender } = renderWrapper(feature, 100, 100);
  await waitFor(() => expect(renderedProps).toHaveBeenCalled());

  rerender(
    <ChartWrapper
      vizType={VIZ_TYPE}
      theme={supersetTheme}
      locale="en"
      width={200}
      height={100}
      chartConfig={feature}
    />,
  );

  expect(lastRenderedSeries()?.center).toEqual([100, 85]);
});
