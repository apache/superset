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
import { ChartProps } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { supersetTheme } from '@apache-superset/core/theme';
import { BarSeriesOption } from 'echarts/charts';
import transformProps from '../../src/Histogram/transformProps';
import {
  getHistogramCrossFilterDataMask,
  getHistogramCrossFilterKey,
} from '../../src/Histogram/crossFilter';
import {
  HistogramChartProps,
  HistogramFormData,
} from '../../src/Histogram/types';

jest.mock('@apache-superset/core/translation', () => {
  const translation = jest.requireActual<
    typeof import('@apache-superset/core/translation')
  >('@apache-superset/core/translation');
  return { ...translation, t: jest.fn(translation.t) };
});

const formData: HistogramFormData = {
  datasource: '5__table',
  granularity_sqla: 'ds',
  viz_type: 'histogram',
  column: 'price',
  groupby: [],
  bins: 2,
  cumulative: false,
  normalize: false,
  sliceId: 1,
  showLegend: true,
  showSelectorLegend: true,
  showValue: false,
  xAxisFormat: '',
  xAxisTitle: '',
  yAxisFormat: '',
  yAxisTitle: '',
};

const createChartProps = (
  data: Record<string, unknown>[],
  overrides: Partial<HistogramFormData> = {},
) =>
  new ChartProps({
    formData: { ...formData, ...overrides },
    width: 800,
    height: 600,
    queriesData: [{ data }],
    theme: supersetTheme,
  });

const readChart = (props: ChartProps) => {
  const transformed = transformProps(props as HistogramChartProps);
  const { xAxis, series } = transformed.echartOptions as {
    xAxis: { data: string[] };
    series: BarSeriesOption[];
  };
  return { xAxis, series };
};

test('a bin keeps the formatted right edge used by the axis', () => {
  const props = createChartProps([
    {
      '0 - 33.333333333333336': 4,
      '33.333333333333336 - 66.66666666666667': 2,
    },
  ]);
  const transformed = transformProps(props as HistogramChartProps);
  const { xAxis } = transformed.echartOptions as {
    xAxis: { data: string[] };
  };
  const [histogramBin] = transformed.bins;

  expect(histogramBin.isLast).toBe(false);
  expect(xAxis.data[0]).toBe(`0 - ${histogramBin.endLabel}`);
  expect(histogramBin.endLabel).not.toBe(String(histogramBin.end));
  expect(
    getHistogramCrossFilterDataMask({
      column: 'price',
      groupby: [],
      bin: histogramBin,
      groupbyValues: [],
      selectedKeys: [],
      cumulative: true,
    }).dataMask,
  ).toEqual(
    expect.objectContaining({
      extraFormData: {
        filters: [{ col: 'price', op: '<', val: histogramBin.end }],
      },
      filterState: expect.objectContaining({
        label: `< ${histogramBin.endLabel}`,
      }),
    }),
  );
});

test('transforms bin columns into an axis category and a bar series', () => {
  const { xAxis, series } = readChart(
    createChartProps([{ '0 - 5': 3, '5 - 10': 7 }]),
  );

  expect(xAxis.data).toHaveLength(2);
  expect(series).toHaveLength(1);
  expect(series[0].data).toEqual([{ value: 3 }, { value: 7 }]);
});

test('keeps physical groupby columns off the x-axis', () => {
  const { xAxis, series } = readChart(
    createChartProps([{ region: 'WEST', '0 - 5': 3, '5 - 10': 7 }], {
      groupby: ['region'],
    }),
  );

  expect(xAxis.data).toHaveLength(2);
  expect(xAxis.data.every(label => !label.includes('NaN'))).toBe(true);
  expect(series[0].name).toBe('WEST');
  expect(series[0].data).toEqual([{ value: 3 }, { value: 7 }]);
});

test('does not treat adhoc groupby labels as histogram bin edges', () => {
  /**
   * Query results key groupby columns by getColumnLabel(), but groupby
   * membership was checked against the raw form-data entries. Adhoc columns
   * are objects, so they fail that filter, get parsed as bin edges, and
   * show up as a NaN bin label on the x-axis.
   */
  const adhocGroupby = {
    expressionType: 'SQL' as const,
    sqlExpression: 'UPPER(region)',
    label: 'region_upper',
  };
  const { xAxis, series } = readChart(
    createChartProps([{ region_upper: 'WEST', '0 - 5': 3, '5 - 10': 7 }], {
      groupby: [adhocGroupby],
    }),
  );

  expect(xAxis.data).toHaveLength(2);
  expect(xAxis.data.every(label => !label.includes('NaN'))).toBe(true);
  expect(series[0].name).toBe('WEST');
  expect(series[0].data).toEqual([{ value: 3 }, { value: 7 }]);
});

test('dims bars outside the selected bin and uses a pointer cursor', () => {
  const props = new ChartProps({
    formData,
    width: 800,
    height: 600,
    queriesData: [{ data: [{ '0 - 5': 3, '5 - 10': 7 }] }],
    theme: supersetTheme,
    filterState: {
      selectedValues: [getHistogramCrossFilterKey({ start: 0, end: 5 }, [])],
    },
    emitCrossFilters: true,
  });
  const { series } = readChart(props);
  const points = series[0].data as {
    value: number;
    itemStyle?: { opacity?: number };
  }[];

  expect(points[0].itemStyle?.opacity).toBeUndefined();
  expect(points[1].itemStyle?.opacity).toBe(0.3);
  expect(series[0].cursor).toBe('pointer');
});

test('leaves bars undimmed when the selected edges match no bar', () => {
  const props = new ChartProps({
    formData,
    width: 800,
    height: 600,
    queriesData: [{ data: [{ '0 - 5': 3, '5 - 10': 7 }] }],
    theme: supersetTheme,
    filterState: {
      selectedValues: [getHistogramCrossFilterKey({ start: 1, end: 6 }, [])],
    },
  });
  const { series } = readChart(props);
  const points = series[0].data as {
    value: number;
    itemStyle?: { opacity?: number };
  }[];

  expect(points[0].itemStyle?.opacity).toBeUndefined();
  expect(points[1].itemStyle?.opacity).toBeUndefined();
});

test("dims another group's bar for the same selected bin", () => {
  const props = new ChartProps({
    formData: { ...formData, groupby: ['region'] },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { region: 'WEST', '0 - 5': 3, '5 - 10': 1 },
          { region: 'EAST', '0 - 5': 4, '5 - 10': 2 },
        ],
      },
    ],
    theme: supersetTheme,
    filterState: {
      selectedValues: [
        getHistogramCrossFilterKey({ start: 0, end: 5 }, ['WEST']),
      ],
    },
  });
  const { series } = readChart(props);
  const opacity = (seriesIndex: number, dataIndex: number) =>
    (
      series[seriesIndex].data as {
        itemStyle?: { opacity?: number };
      }[]
    )[dataIndex].itemStyle?.opacity;

  expect(series[0].name).toBe('WEST');
  expect(series[1].name).toBe('EAST');
  expect(opacity(0, 0)).toBeUndefined();
  expect(opacity(1, 0)).toBe(0.3);
});

test('renders an empty chart when the query returns no rows', () => {
  const props = new ChartProps({
    formData,
    width: 800,
    height: 600,
    queriesData: [{ data: [] }],
    theme: supersetTheme,
  });

  const { xAxis, series } = readChart(props);

  expect(xAxis.data).toEqual([]);
  expect(series).toEqual([]);
});

test('tooltip rows start with a marker in the series color', () => {
  const { tooltip } = transformProps(
    createChartProps([{ '0 - 5': 3, '5 - 10': 7 }]) as HistogramChartProps,
  ).echartOptions as { tooltip: { formatter: (params: unknown) => string } };
  const html = tooltip.formatter([
    { name: '0 - 5', seriesName: 'price', value: 3, color: '#1f77b4' },
  ]);
  expect(html.replace(/\s/g, '')).toContain('style="color:#1f77b4;');
  expect(html).toContain('price');
});

const readYAxis = (props: ChartProps) =>
  transformProps(props as HistogramChartProps).echartOptions.yAxis as {
    type: string;
    min?: number;
    startValue?: number;
  };

test('log scale anchors the y-axis below the smallest non-zero count', () => {
  const yAxis = readYAxis(
    createChartProps([{ '0 - 5': 80, '5 - 10': 0, '10 - 15': 1 }], {
      yAxisLogScale: true,
    }),
  );

  expect(yAxis.type).toBe('log');
  expect(yAxis.min).toBe(0.1);
  expect(yAxis.startValue).toBe(0.1);
});

test('log scale keeps normalized fractions above the y-axis minimum', () => {
  const yAxis = readYAxis(
    createChartProps([{ '0 - 5': 0.016, '5 - 10': 0, '10 - 15': 0.978 }], {
      yAxisLogScale: true,
      normalize: true,
    }),
  );

  expect(yAxis.type).toBe('log');
  expect(yAxis.min).toBe(0.01);
  expect(yAxis.startValue).toBe(0.01);
});

test('charts saved without the log scale option keep a linear y-axis', () => {
  const yAxis = readYAxis(createChartProps([{ '0 - 5': 3, '5 - 10': 7 }]));

  expect(yAxis.type).toBe('value');
  expect(yAxis).not.toHaveProperty('min');
  expect(yAxis).not.toHaveProperty('startValue');
});

test('tooltip total row label is translated', () => {
  const props = createChartProps(
    [
      { region: 'WEST', '0 - 5': 3, '5 - 10': 1 },
      { region: 'EAST', '0 - 5': 4, '5 - 10': 2 },
    ],
    { groupby: ['region'] },
  );
  const { tooltip } = transformProps(props as HistogramChartProps)
    .echartOptions as { tooltip: { formatter: (params: unknown) => string } };
  jest
    .mocked(t)
    .mockImplementationOnce((text: string) =>
      text === 'Total' ? 'Gesamt' : text,
    );
  const html = tooltip.formatter([
    { name: '0 - 5', seriesName: 'WEST', value: 3, color: '#1f77b4' },
    { name: '0 - 5', seriesName: 'EAST', value: 4, color: '#ff7f0e' },
  ]);
  expect(t).toHaveBeenCalledWith('Total');
  expect(html).toContain('Gesamt');
  expect(html).not.toContain('Total');
});

test('a single-element column array is named after the column', () => {
  const { series } = readChart(
    createChartProps([{ '0 - 5': 3, '5 - 10': 7 }], { column: ['price'] }),
  );

  expect(series.map(s => s.name)).toEqual(['price']);
});

test('multiple columns: one series per column on shared bins', () => {
  const { xAxis, series } = readChart(
    createChartProps(
      [
        { __column__: 'avg', '0 - 5': 3, '5 - 10': 7 },
        { __column__: 'p90', '0 - 5': 1, '5 - 10': 9 },
      ],
      { column: ['avg', 'p90'] },
    ),
  );

  expect(xAxis.data).toHaveLength(2);
  expect(series.map(s => s.name)).toEqual(['avg', 'p90']);
  expect(series[1].data).toEqual([{ value: 1 }, { value: 9 }]);
});

test('multiple columns with groupby: series are named group, column', () => {
  const { xAxis, series } = readChart(
    createChartProps(
      [
        { region: 'WEST', __column__: 'avg', '0 - 5': 3, '5 - 10': 7 },
        { region: 'WEST', __column__: 'p90', '0 - 5': 1, '5 - 10': 9 },
      ],
      { column: ['avg', 'p90'], groupby: ['region'] },
    ),
  );

  expect(xAxis.data).toHaveLength(2);
  expect(series.map(s => s.name)).toEqual(['WEST, avg', 'WEST, p90']);
});

test('multiple columns turn cross-filtering off', () => {
  const props = new ChartProps({
    formData: { ...formData, column: ['avg', 'p90'] },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { __column__: 'avg', '0 - 5': 3, '5 - 10': 7 },
          { __column__: 'p90', '0 - 5': 1, '5 - 10': 9 },
        ],
      },
    ],
    theme: supersetTheme,
    emitCrossFilters: true,
  });
  const transformed = transformProps(props as HistogramChartProps);
  const { series } = transformed.echartOptions as { series: BarSeriesOption[] };

  expect(transformed.emitCrossFilters).toBe(false);
  expect(series.every(s => s.cursor === 'default')).toBe(true);
});
