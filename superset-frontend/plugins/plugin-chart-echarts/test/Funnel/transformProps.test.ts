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
import { ChartProps, getNumberFormatter } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import type { FunnelSeriesOption } from 'echarts/charts';
import transformProps, { parseParams } from '../../src/Funnel/transformProps';
import {
  EchartsFunnelChartProps,
  EchartsFunnelLabelType,
  PercentCalcType,
} from '../../src/Funnel/types';

const formData = {
  colorScheme: 'bnbColors',
  datasource: '3__table',
  granularity_sqla: 'ds',
  metric: 'sum__num',
  groupby: ['foo', 'bar'],
};
const queriesData = [
  {
    data: [
      { foo: 'Sylvester', bar: 1, sum__num: 10 },
      { foo: 'Arnold', bar: 2, sum__num: 2.5 },
    ],
  },
];
const chartProps = new ChartProps({
  formData,
  width: 800,
  height: 600,
  queriesData,
  theme: supersetTheme,
});

test('Funnel transformProps should transform chart props for viz', () => {
  expect(transformProps(chartProps as EchartsFunnelChartProps)).toEqual(
    expect.objectContaining({
      width: 800,
      height: 600,
      echartOptions: expect.objectContaining({
        series: [
          expect.objectContaining({
            data: expect.arrayContaining([
              expect.objectContaining({
                name: 'Arnold, 2',
                value: 2.5,
              }),
              expect.objectContaining({
                name: 'Sylvester, 1',
                value: 10,
              }),
            ]),
          }),
        ],
      }),
    }),
  );
});

test('Funnel transformProps should reserve extra space for a top horizontal legend by default (40 instead of 20)', () => {
  const { echartOptions } = transformProps(
    chartProps as EchartsFunnelChartProps,
  );
  const series = echartOptions.series as FunnelSeriesOption[];
  expect(series[0].top).toBe(40);
});

test('Funnel transformProps should reserve extra space for a bottom horizontal legend by default (40 instead of 20)', () => {
  const props = new ChartProps({
    formData: { ...formData, legendOrientation: 'bottom' },
    width: 800,
    height: 600,
    queriesData,
    theme: supersetTheme,
  });
  const { echartOptions } = transformProps(props as EchartsFunnelChartProps);
  const series = echartOptions.series as FunnelSeriesOption[];
  expect(series[0].bottom).toBe(40);
});

test('Funnel transformProps should respect an explicit legend margin', () => {
  const props = new ChartProps({
    formData: { ...formData, legendMargin: 80 },
    width: 800,
    height: 600,
    queriesData,
    theme: supersetTheme,
  });
  const { echartOptions } = transformProps(props as EchartsFunnelChartProps);
  const series = echartOptions.series as FunnelSeriesOption[];
  expect(series[0].top).toBe(80);
});

test('Funnel transformProps does not apply a text border to segment labels', () => {
  // A white textBorder washes out the dark text on light-colored segments.
  const result = transformProps(chartProps as EchartsFunnelChartProps);
  const [{ label }] = result.echartOptions.series as any;
  expect(label.color).toBe(supersetTheme.colorText);
  expect(label.textBorderColor).toBeUndefined();
  expect(label.textBorderWidth).toBeUndefined();
});

test('formatFunnelLabel should generate a valid funnel chart label', () => {
  const numberFormatter = getNumberFormatter();
  const params = {
    name: 'My Label',
    value: 1234,
    percent: 12.34,
    data: { firstStepPercent: 0.5, prevStepPercent: 0.85 },
  };
  expect(
    parseParams({
      params,
      numberFormatter,
      percentCalculationType: PercentCalcType.Total,
    }),
  ).toEqual(['My Label', '1.23k', '12.34%']);
  expect(
    parseParams({
      params,
      numberFormatter,
      percentCalculationType: PercentCalcType.FirstStep,
    }),
  ).toEqual(['My Label', '1.23k', '50.00%']);
  expect(
    parseParams({
      params,
      numberFormatter,
      percentCalculationType: PercentCalcType.PreviousStep,
    }),
  ).toEqual(['My Label', '1.23k', '85.00%']);
  expect(
    parseParams({
      params: { ...params, name: '<NULL>' },
      numberFormatter,
      percentCalculationType: PercentCalcType.Total,
    }),
  ).toEqual(['<NULL>', '1.23k', '12.34%']);
  expect(
    parseParams({
      params: { ...params, name: '<NULL>' },
      numberFormatter,
      percentCalculationType: PercentCalcType.Total,
      sanitizeName: true,
    }),
  ).toEqual(['&lt;NULL&gt;', '1.23k', '12.34%']);
});

const legendQueriesData = [
  {
    data: [
      { foo: 'Sylvester', sum__num: 10 },
      { foo: 'Arnold', sum__num: 2.5 },
      { foo: 'Mark', sum__num: 13 },
    ],
  },
];
const createChartProps = (overrides = {}) =>
  new ChartProps({
    ...chartProps,
    formData: {
      ...formData,
      groupby: ['foo'],
      ...overrides,
    },
    queriesData: legendQueriesData,
  });

test('legend sorting preserves original data order when no sort specified', () => {
  const props = createChartProps({ legendSort: null });
  const result = transformProps(props as EchartsFunnelChartProps);

  const legendData = (result.echartOptions.legend as any).data;
  expect(legendData).toEqual(['Sylvester', 'Arnold', 'Mark']);
});

test('legend sorting sorts alphabetically ascending when legendSort is "asc"', () => {
  const props = createChartProps({ legendSort: 'asc' });
  const result = transformProps(props as EchartsFunnelChartProps);

  const legendData = (result.echartOptions.legend as any).data;
  expect(legendData).toEqual(['Arnold', 'Mark', 'Sylvester']);
});

test('legend sorting sorts alphabetically descending when legendSort is "desc"', () => {
  const props = createChartProps({ legendSort: 'desc' });
  const result = transformProps(props as EchartsFunnelChartProps);

  const legendData = (result.echartOptions.legend as any).data;
  expect(legendData).toEqual(['Sylvester', 'Mark', 'Arnold']);
});

test.each(['<NULL>', '<b>alpha</b>'])(
  'renders tooltip title %s as text',
  name => {
    const props = new ChartProps({
      formData: {
        ...formData,
        groupby: ['foo'],
        tooltipLabelType: EchartsFunnelLabelType.KeyValue,
      },
      width: 800,
      height: 600,
      queriesData: [{ data: [{ foo: null, sum__num: 10 }] }],
      theme: supersetTheme,
    });
    const { formatter } = transformProps(props as EchartsFunnelChartProps)
      .echartOptions.tooltip as unknown as {
      formatter: (params: unknown) => string;
    };
    const tooltip = document.createElement('div');
    tooltip.innerHTML = formatter({
      name,
      value: 10,
      percent: 100,
      data: { firstStepPercent: 1, prevStepPercent: 1 },
    });

    expect(tooltip.querySelector('span')?.textContent).toBe(name);
    expect(tooltip.querySelector('b')).toBeNull();
  },
);
