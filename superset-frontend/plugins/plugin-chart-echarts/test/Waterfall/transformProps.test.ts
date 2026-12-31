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
import { ChartProps, SqlaFormData } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import { BarSeriesOption } from 'echarts/charts';
import { OpacityEnum } from '../../src/constants';
import { getWaterfallCrossFilterKey } from '../../src/Waterfall/crossFilter';
import {
  EchartsWaterfallChartProps,
  WaterfallChartTransformedProps,
} from '../../src/Waterfall/types';
import transformProps from '../../src/Waterfall/transformProps';
import { LEGEND } from '../../src/Waterfall/constants';

const extractSeries = (props: WaterfallChartTransformedProps) => {
  const { echartOptions } = props;
  const { series } = echartOptions as unknown as {
    series: [{ data: [{ value: number }] }];
  };
  return series.map(item => item.data).map(item => item.map(i => i.value));
};

const extractSeriesName = (props: WaterfallChartTransformedProps) => {
  const { echartOptions } = props;
  const { series } = echartOptions as unknown as {
    series: [{ name: string }];
  };
  return series.map(item => item.name);
};

const data = [
  { year: '2019', name: 'Sylvester', sum: 10 },
  { year: '2019', name: 'Arnold', sum: 3 },
  { year: '2020', name: 'Sylvester', sum: -10 },
  { year: '2020', name: 'Arnold', sum: 5 },
];

const formData = {
  colorScheme: 'bnbColors',
  datasource: '3__table',
  x_axis: 'year',
  metric: 'sum',
  increaseColor: { r: 0, b: 0, g: 0 },
  decreaseColor: { r: 0, b: 0, g: 0 },
  totalColor: { r: 0, b: 0, g: 0 },
  showTotal: true,
};

test('should tranform chart props for viz when breakdown not exist', () => {
  const chartProps = new ChartProps({
    formData: { ...formData, series: 'bar' },
    width: 800,
    height: 600,
    queriesData: [
      {
        data,
      },
    ],
    theme: supersetTheme,
  });
  const transformedProps = transformProps(
    chartProps as unknown as EchartsWaterfallChartProps,
  );
  expect(extractSeries(transformedProps)).toEqual([
    [0, 8, '-'],
    [13, '-', '-'],
    ['-', 5, '-'],
    ['-', '-', 8],
  ]);
});

test('should tranform chart props for viz when breakdown exist', () => {
  const chartProps = new ChartProps({
    formData: { ...formData, groupby: 'name' },
    width: 800,
    height: 600,
    queriesData: [
      {
        data,
      },
    ],
    theme: supersetTheme,
  });
  const transformedProps = transformProps(
    chartProps as unknown as EchartsWaterfallChartProps,
  );
  expect(extractSeries(transformedProps)).toEqual([
    [0, 10, '-', 3, 3, '-'],
    [10, 3, '-', '-', 5, '-'],
    ['-', '-', '-', 10, '-', '-'],
    ['-', '-', 13, '-', '-', 8],
  ]);
});

test('resolves a hex increase/decrease/total color carried over from another chart type', () => {
  // `normalizeRgbaColor` tolerates a hex string left over from switching
  // viz types (e.g. Big Number with Time Period Comparison, which stores
  // these controls as hex rather than {r,g,b,a}) -- this exercises that
  // through the actual Waterfall transform, not `normalizeRgbaColor` alone.
  const chartProps = new ChartProps({
    formData: {
      ...formData,
      increaseColor: '#336699',
      decreaseColor: '#996633',
      totalColor: '#669933',
    },
    width: 800,
    height: 600,
    queriesData: [{ data }],
    theme: supersetTheme,
  });
  const transformedProps = transformProps(
    chartProps as unknown as EchartsWaterfallChartProps,
  );
  const { series } = transformedProps.echartOptions as unknown as {
    series: { name: string; itemStyle?: { color: string } }[];
  };
  const colorByName = Object.fromEntries(
    series.map(item => [item.name, item.itemStyle?.color]),
  );
  expect(colorByName[LEGEND.INCREASE]).toBe('#336699');
  expect(colorByName[LEGEND.DECREASE]).toBe('#996633');
  expect(colorByName[LEGEND.TOTAL]).toBe('#669933');
});

test('renaming series names, checking legend and X axis labels', () => {
  const chartProps = new ChartProps({
    formData: {
      ...formData,
      increaseLabel: 'sale increase',
      decreaseLabel: 'sale decrease',
      totalLabel: 'sale total',
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data,
      },
    ],
    theme: supersetTheme,
  });
  const transformedProps = transformProps(
    chartProps as unknown as EchartsWaterfallChartProps,
  );
  expect((transformedProps.echartOptions.legend as any).data).toEqual([
    'sale increase',
    'sale decrease',
    'sale total',
  ]);

  expect((transformedProps.echartOptions.xAxis as any).data).toEqual([
    '2019',
    '2020',
    'sale total',
  ]);

  expect(extractSeriesName(transformedProps)).toEqual([
    'Assist',
    'sale increase',
    'sale decrease',
    'sale total',
  ]);
});

test('hide totals', () => {
  const chartProps = new ChartProps({
    formData: { ...formData, series: 'bar', showTotal: false },
    width: 800,
    height: 600,
    queriesData: [
      {
        data,
      },
    ],
    theme: supersetTheme,
  });
  const transformedProps = transformProps(
    chartProps as unknown as EchartsWaterfallChartProps,
  );
  expect(extractSeries(transformedProps)).toEqual([
    [0, 8],
    [13, '-'],
    ['-', 5],
    ['-', '-'],
  ]);
});

const buildAxes = (extraFormData: Record<string, unknown>) => {
  const chartProps = new ChartProps({
    formData: { ...formData, ...extraFormData },
    width: 800,
    height: 600,
    queriesData: [{ data }],
    theme: supersetTheme,
  });
  const transformedProps = transformProps(
    chartProps as unknown as EchartsWaterfallChartProps,
  );
  return {
    xAxis: transformedProps.echartOptions.xAxis as any,
    yAxis: transformedProps.echartOptions.yAxis as any,
    grid: transformedProps.echartOptions.grid as any,
  };
};

test('shows both axes by default', () => {
  const { xAxis, yAxis } = buildAxes({});
  expect(xAxis.show).not.toBe(false);
  expect(yAxis.show).not.toBe(false);
});

test('hides the whole X axis when showXAxis is false', () => {
  const { xAxis } = buildAxes({ showXAxis: false });
  // echarts hides the axis line, ticks, labels, name, and gridlines when
  // `show` is false — a single flag rather than a set of sub-flags.
  expect(xAxis.show).toBe(false);
});

test('hides the whole Y axis when showYAxis is false', () => {
  const { yAxis } = buildAxes({ showYAxis: false });
  expect(yAxis.show).toBe(false);
});

test('reclaims the bottom grid margin when the X axis is hidden', () => {
  const { grid: shown } = buildAxes({ showXAxis: true });
  const { grid: hidden } = buildAxes({ showXAxis: false });
  // The bottom margin reserves room for the X-axis labels and name; with the
  // axis hidden that space should be reclaimed for a clean, axis-free layout.
  expect(hidden.bottom).toBeLessThan(shown.bottom);
  // Hiding the X axis must not shrink the Y-axis (left) margin.
  expect(hidden.left).toBe(shown.left);
});

test('reclaims the left grid margin when the Y axis is hidden', () => {
  const { grid: shown } = buildAxes({ showYAxis: true });
  const { grid: hidden } = buildAxes({ showYAxis: false });
  expect(hidden.left).toBeLessThan(shown.left);
  expect(hidden.bottom).toBe(shown.bottom);
});

test('renders an empty chart when the query result is missing', () => {
  expect(() =>
    transformProps(
      new ChartProps({
        formData: formData as unknown as SqlaFormData,
        width: 800,
        height: 600,
        queriesData: [],
        theme: supersetTheme,
      }) as unknown as EchartsWaterfallChartProps,
    ),
  ).not.toThrow();
});

test('dims bars outside the selected period and uses a pointer cursor', () => {
  const transformedProps = transformProps(
    new ChartProps({
      formData: formData as unknown as SqlaFormData,
      width: 800,
      height: 600,
      queriesData: [{ data }],
      filterState: { selectedValues: [JSON.stringify(['2019'])] },
      emitCrossFilters: true,
      theme: supersetTheme,
    }) as unknown as EchartsWaterfallChartProps,
  );
  const series = transformedProps.echartOptions.series as BarSeriesOption[];
  expect(series[0]?.cursor).toBe('default');
  expect(series[1]?.cursor).toBe('pointer');
  const increase = series[1]?.data as Array<{
    value: number | string;
    itemStyle?: { opacity?: number };
  }>;
  expect(transformedProps.categories[0]).toBeDefined();
  expect(getWaterfallCrossFilterKey(transformedProps.categories[0]!)).toBe(
    JSON.stringify(['2019']),
  );
  expect(increase[0]?.itemStyle?.opacity).toBeUndefined();
  const decrease = series[2]?.data as Array<{
    itemStyle?: { opacity?: number };
  }>;
  expect(decrease[1]?.itemStyle?.opacity).toBe(OpacityEnum.SemiTransparent);
  const total = series[3]?.data as Array<{
    itemStyle?: { opacity?: number };
  }>;
  expect(total[2]?.itemStyle?.opacity).toBe(OpacityEnum.SemiTransparent);
});

test('uses the default cursor when cross-filtering is off', () => {
  const transformedProps = transformProps(
    new ChartProps({
      formData: formData as unknown as SqlaFormData,
      width: 800,
      height: 600,
      queriesData: [{ data }],
      emitCrossFilters: false,
      theme: supersetTheme,
    }) as unknown as EchartsWaterfallChartProps,
  );
  const series = transformedProps.echartOptions.series as BarSeriesOption[];
  expect(series[0]?.cursor).toBe('default');
});

test('dims bars outside the selection when cross-filtering is off', () => {
  const transformedProps = transformProps(
    new ChartProps({
      formData: formData as unknown as SqlaFormData,
      width: 800,
      height: 600,
      queriesData: [{ data }],
      filterState: { selectedValues: [JSON.stringify(['2019'])] },
      emitCrossFilters: false,
      theme: supersetTheme,
    }) as unknown as EchartsWaterfallChartProps,
  );
  const series = transformedProps.echartOptions.series as BarSeriesOption[];
  const increase = series[1]?.data as Array<{
    itemStyle?: { opacity?: number };
  }>;
  const decrease = series[2]?.data as Array<{
    itemStyle?: { opacity?: number };
  }>;
  expect(increase[0]?.itemStyle?.opacity).toBeUndefined();
  expect(decrease[1]?.itemStyle?.opacity).toBe(OpacityEnum.SemiTransparent);
});

const transformWaterfall = (
  rows: Record<string, string | number | boolean | null>[],
  extraFormData: Record<string, unknown>,
) =>
  transformProps(
    new ChartProps({
      formData: { ...formData, ...extraFormData },
      width: 800,
      height: 600,
      queriesData: [{ data: rows }],
      theme: supersetTheme,
    }) as unknown as EchartsWaterfallChartProps,
  );

const totalCategoryData = [
  { category: 'Revenue', sum: 100 },
  { category: 'Costs', sum: -30 },
  { category: 'Total', sum: 10 },
  { category: 'Tax', sum: -5 },
];

test('treats a data category named Total as a regular bar when totals are hidden', () => {
  const transformedProps = transformWaterfall(totalCategoryData, {
    x_axis: 'category',
    showTotal: false,
  });
  expect(extractSeries(transformedProps)).toEqual([
    [0, 70, 70, 75],
    [100, '-', 10, '-'],
    ['-', 30, '-', 5],
    ['-', '-', '-', '-'],
  ]);
  expect((transformedProps.echartOptions.xAxis as any).data).toEqual([
    'Revenue',
    'Costs',
    'Total',
    'Tax',
  ]);
  expect(transformedProps.categories[2]?.isGrandTotal).toBe(false);
  expect(transformedProps.categories[2]?.xValue).toBe('Total');
  expect(getWaterfallCrossFilterKey(transformedProps.categories[2]!)).toBe(
    JSON.stringify(['Total']),
  );
});

test('keeps a data category named Total distinct from the synthetic grand total', () => {
  const transformedProps = transformWaterfall(totalCategoryData, {
    x_axis: 'category',
    showTotal: true,
  });
  expect(extractSeries(transformedProps)).toEqual([
    [0, 70, 70, 75, '-'],
    [100, '-', 10, '-', '-'],
    ['-', 30, '-', 5, '-'],
    ['-', '-', '-', '-', 75],
  ]);
  expect(transformedProps.categories[2]?.isGrandTotal).toBe(false);
  expect(transformedProps.categories[2]?.xValue).toBe('Total');
  expect(transformedProps.categories[4]?.isGrandTotal).toBe(true);
  expect(transformedProps.categories[4]?.xValue).toBeNull();

  const { formatter } = transformedProps.echartOptions.tooltip as unknown as {
    formatter: (params: unknown) => string;
  };
  const realTotalTooltip = formatter([
    {
      seriesName: LEGEND.INCREASE,
      name: 'Total',
      dataIndex: 2,
      data: { value: 10, originalValue: 10, totalSum: 80 },
    },
  ]);
  expect(realTotalTooltip).toContain(LEGEND.INCREASE);
  const grandTotalTooltip = formatter([
    {
      seriesName: LEGEND.TOTAL,
      name: 'Total',
      dataIndex: 4,
      data: { value: 75, originalValue: 75, totalSum: 75 },
    },
  ]);
  expect(grandTotalTooltip).not.toContain(LEGEND.INCREASE);
});

test('treats a breakdown value named Total as a regular bar when totals are hidden', () => {
  const transformedProps = transformWaterfall(
    [
      { year: '2024', name: 'Total', sum: 10 },
      { year: '2024', name: 'Other', sum: 5 },
      { year: '2025', name: 'Other', sum: 7 },
    ],
    { groupby: 'name', showTotal: false },
  );
  expect(extractSeries(transformedProps)).toEqual([
    [0, 10, 15],
    [10, 5, 7],
    ['-', '-', '-'],
    ['-', '-', '-'],
  ]);
  expect((transformedProps.echartOptions.xAxis as any).data).toEqual([
    'Total',
    'Other',
    'Other',
  ]);
  expect(transformedProps.categories[0]?.isGrandTotal).toBe(false);
  expect(transformedProps.categories[0]?.xValue).toBe('2024');
  expect(transformedProps.categories[0]?.breakdownValue).toBe('Total');
  expect(getWaterfallCrossFilterKey(transformedProps.categories[0]!)).toBe(
    JSON.stringify(['2024', 'Total']),
  );
});

test('keeps a breakdown value named Total distinct from synthetic period totals', () => {
  const transformedProps = transformWaterfall(
    [
      { year: '2024', name: 'Total', sum: 10 },
      { year: '2024', name: 'Other', sum: 5 },
      { year: '2025', name: 'Other', sum: 7 },
    ],
    { groupby: 'name', showTotal: true },
  );
  expect(extractSeries(transformedProps)).toEqual([
    [0, 10, '-', 15, '-'],
    [10, 5, '-', 7, '-'],
    ['-', '-', '-', '-', '-'],
    ['-', '-', 15, '-', 22],
  ]);
  expect((transformedProps.echartOptions.xAxis as any).data).toEqual([
    'Total',
    'Other',
    '2024',
    'Other',
    '2025',
  ]);
  expect(transformedProps.categories[0]?.breakdownValue).toBe('Total');
  expect(transformedProps.categories[2]?.xOnly).toBe(true);
  expect(transformedProps.categories[2]?.breakdownValue).toBeUndefined();
});

test('labels null, zero, false and empty string categories', () => {
  const rows = [
    { year: 2020, category: null, sum: 4 },
    { year: 2020, category: 0, sum: 3 },
    { year: 2020, category: false, sum: 2 },
    { year: 2020, category: '', sum: 1 },
  ];
  const xAxisLabels = (extraFormData: Record<string, unknown>) =>
    (transformWaterfall(rows, extraFormData).echartOptions.xAxis as any).data;

  const expected = ['<NULL>', 0, 'false', '<empty string>'];
  expect(xAxisLabels({ x_axis: 'category', showTotal: false })).toEqual(
    expected,
  );
  expect(
    xAxisLabels({ x_axis: 'year', groupby: 'category', showTotal: false }),
  ).toEqual(expected);
});

test('renders NULL and empty string tooltip titles as text', () => {
  const transformedProps = transformWaterfall(
    [
      { category: null, sum: 10 },
      { category: '', sum: 5 },
    ],
    { x_axis: 'category' },
  );
  const { formatter } = transformedProps.echartOptions.tooltip as unknown as {
    formatter: (params: unknown) => string;
  };
  const xAxis = transformedProps.echartOptions.xAxis as {
    axisLabel: { formatter: (value: string, index: number) => string };
  };
  const titles = ['<NULL>', '<empty string>'].map((name, dataIndex) => {
    const tooltip = document.createElement('div');
    tooltip.innerHTML = formatter([
      {
        seriesName: LEGEND.INCREASE,
        name,
        dataIndex,
        data: { value: 1, originalValue: 1, totalSum: 1 },
      },
    ]);
    return tooltip.querySelector('span')?.textContent;
  });

  expect(titles).toEqual(['<NULL>', '<empty string>']);
  expect(xAxis.axisLabel.formatter('<NULL>', 0)).toBe('<NULL>');
});
