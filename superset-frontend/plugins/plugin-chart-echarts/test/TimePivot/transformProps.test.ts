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
import { ChartProps, SqlaFormData, VizType } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import transformProps from '../../src/TimePivot/transformProps';
import { EchartsTimePivotChartProps } from '../../src/TimePivot/types';

const WEEK = 7 * 24 * 3600 * 1000;
// Mondays (UTC): 2020-01-06 and 2020-01-13
const MONDAY_1 = 1578268800000;
const MONDAY_2 = MONDAY_1 + WEEK;

const formData: SqlaFormData = {
  datasource: '5__table',
  viz_type: VizType.TimePivot,
  metric: 'sum__num',
  freq: 'W-MON',
  colorPicker: { r: 0, g: 122, b: 135, a: 1 },
};

const chartProps = (
  overrides: Partial<SqlaFormData> = {},
  data: Record<string, unknown>[] = [
    { __timestamp: MONDAY_1, sum__num: 10 },
    { __timestamp: MONDAY_2, sum__num: 20 },
  ],
) =>
  new ChartProps({
    width: 800,
    height: 400,
    formData: { ...formData, ...overrides },
    theme: supersetTheme,
    queriesData: [{ data }],
    hooks: {},
  }) as unknown as EchartsTimePivotChartProps;

test('pivots periods into one line series each, current on top', () => {
  const { echartOptions } = transformProps(chartProps());
  const { series } = echartOptions as any;

  expect(series).toHaveLength(2);
  // drawn prior-first so "current" paints on top
  expect(series.map((s: any) => s.name)).toEqual(['-1', 'current']);

  const [, current] = series;
  expect(current.type).toBe('line');
  expect(current.lineStyle.color).toBe('rgba(0, 122, 135, 1)');
  // prior period shifted onto the current period's axis, faded
  const [prior] = series;
  expect(prior.data[0][0]).toBe(MONDAY_2);
  expect(prior.lineStyle.color).toMatch(/rgba\(0, 122, 135, 0\.2/);
});

test('honors log scale and y-axis bounds', () => {
  const { echartOptions } = transformProps(
    chartProps({ yLogScale: true, yAxisBounds: [1, 100] }),
  );
  const { yAxis } = echartOptions as any;
  expect(yAxis.type).toBe('log');
  expect(yAxis.min).toBe(1);
  expect(yAxis.max).toBe(100);
});

test('reserves extra grid.top space when a large legend wraps onto more rows', () => {
  // Unbounded period_limit: 25 weekly records -> 25 periods (current + 24
  // priors), whose short "-N" labels still wrap a legend onto 2+ rows at
  // this chart width -- the exact scenario left unaddressed by Bullet's
  // dynamic legend-row estimation fix (this chart used a fixed grid.top
  // regardless of legend size).
  const manyWeeks = Array.from({ length: 25 }, (_, i) => ({
    __timestamp: MONDAY_1 + i * WEEK,
    sum__num: i,
  }));
  const singleWeek = [
    { __timestamp: MONDAY_1, sum__num: 10 },
    { __timestamp: MONDAY_2, sum__num: 20 },
  ];

  const baseline = transformProps(
    new ChartProps({
      width: 800,
      height: 400,
      formData,
      theme: supersetTheme,
      queriesData: [{ data: singleWeek }],
      hooks: {},
    }) as unknown as EchartsTimePivotChartProps,
  );
  const manySeries = transformProps(
    new ChartProps({
      width: 800,
      height: 400,
      formData,
      theme: supersetTheme,
      queriesData: [{ data: manyWeeks }],
      hooks: {},
    }) as unknown as EchartsTimePivotChartProps,
  );

  const baselineTop = (baseline.echartOptions as any).grid.top;
  const manySeriesTop = (manySeries.echartOptions as any).grid.top;
  expect(manySeriesTop).toBeGreaterThan(baselineTop);
});

test('does not reserve extra grid.top space for a large legend when it is hidden', () => {
  const manyWeeks = Array.from({ length: 25 }, (_, i) => ({
    __timestamp: MONDAY_1 + i * WEEK,
    sum__num: i,
  }));

  const shown = transformProps(
    new ChartProps({
      width: 800,
      height: 400,
      formData: { ...formData, showLegend: true },
      theme: supersetTheme,
      queriesData: [{ data: manyWeeks }],
      hooks: {},
    }) as unknown as EchartsTimePivotChartProps,
  );
  const hidden = transformProps(
    new ChartProps({
      width: 800,
      height: 400,
      formData: { ...formData, showLegend: false },
      theme: supersetTheme,
      queriesData: [{ data: manyWeeks }],
      hooks: {},
    }) as unknown as EchartsTimePivotChartProps,
  );

  expect((hidden.echartOptions as any).grid.top).toBeLessThan(
    (shown.echartOptions as any).grid.top,
  );
});

test('handles an empty result without crashing', () => {
  const props = new ChartProps({
    width: 800,
    height: 400,
    formData,
    theme: supersetTheme,
    queriesData: [{ data: [] }],
    hooks: {},
  }) as unknown as EchartsTimePivotChartProps;
  const { echartOptions } = transformProps(props);
  expect((echartOptions as any).series).toEqual([]);
});

test('monthly data by year draws every line without null gaps', () => {
  // 2003-01 to 2005-05 by month, compared by year
  const data = Array.from({ length: 29 }, (_, i) => ({
    __timestamp: Date.UTC(2003, i, 1),
    sum__num: i + 1,
  }));
  const { series } = transformProps(chartProps({ freq: 'AS' }, data))
    .echartOptions as any;

  expect(series.map((s: any) => [s.name, s.data.length])).toEqual([
    ['-2', 12],
    ['-1', 12],
    ['current', 5],
  ]);
  series.forEach((s: any) => {
    expect(s.data.every(([, y]: [number, number | null]) => y != null)).toBe(
      true,
    );
  });
  // March lands on March of the current year in every line
  expect(series.map((s: any) => s.data[2][0])).toEqual([
    Date.UTC(2005, 2, 1),
    Date.UTC(2005, 2, 1),
    Date.UTC(2005, 2, 1),
  ]);
});
