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
import { formatNumberValue, withNumberFormats } from './numberFormat';

type Fn = (...args: unknown[]) => unknown;
type Rec = Record<string, unknown>;

const seriesOf = (option: Rec): Rec[] => option.series as Rec[];
const labelFormatter = (series: Rec): Fn =>
  (series.label as Rec).formatter as Fn;

test('formats numbers in the default format and leaves other values', () => {
  expect(formatNumberValue(3919615.659999997)).toBe('3.92M');
  expect(formatNumberValue(226243.46999999997)).toBe('226k');
  expect(formatNumberValue('Trains')).toBe('Trains');
  expect(formatNumberValue(null)).toBe('-');
  expect(formatNumberValue(NaN)).toBe('-');
  expect(formatNumberValue(Infinity)).toBe('-');
});

test("an ECharts template's {c} reads formatted, the rest as ECharts fills it", () => {
  const [pie] = seriesOf(
    withNumberFormats({
      series: [{ type: 'pie', label: { formatter: '{b}: {c} ({d}%)' } }],
    }),
  );

  expect(
    labelFormatter(pie)({
      seriesName: 'Sales',
      name: 'Trains',
      value: 226243.46999999997,
      percent: 12.5,
      $vars: ['seriesName', 'name', 'value', 'percent'],
    }),
  ).toBe('Trains: 226k (12.5%)');
});

test('a template on an axis tooltip formats each item by index', () => {
  const { tooltip } = withNumberFormats({
    tooltip: { trigger: 'axis', formatter: '{b0}: {c0} / {c1}' },
  });
  const params = [
    {
      name: 'Jan',
      value: 1110916.5199999993,
      $vars: ['seriesName', 'name', 'value'],
    },
    { name: 'Jan', value: 2.5, $vars: ['seriesName', 'name', 'value'] },
  ];

  expect(((tooltip as Rec).formatter as Fn)(params)).toBe('Jan: 1.11M / 2.5');
});

test('templates reading a dimension, and non-template formatters, are kept', () => {
  const custom = () => 'custom';
  const option = withNumberFormats({
    series: [
      { type: 'treemap', label: { formatter: '{@[1]}: {c}' } },
      { type: 'pie', label: { formatter: '{b}' } },
      { type: 'bar', data: [1.5], label: { formatter: custom } },
    ],
  });

  expect(seriesOf(option).map(labelFormatter)).toEqual([
    '{@[1]}: {c}',
    '{b}',
    custom,
  ]);
});

test('tooltips without a formatter get a default valueFormatter', () => {
  const custom = () => 'custom';
  const { tooltip } = withNumberFormats({
    tooltip: [{ trigger: 'item' }, { valueFormatter: custom }],
  });
  const [plain, own] = tooltip as Rec[];

  expect((plain.valueFormatter as Fn)(1110916.5199999993)).toBe('1.11M');
  expect((plain.valueFormatter as Fn)(['a', 2.5])).toEqual(['a', '2.5']);
  expect(own.valueFormatter).toBe(custom);
});

test('a tooltip showing a date or category dimension keeps its values as ECharts shows them', () => {
  const dataset = {
    dimensions: [
      { name: 'date', type: 'time' },
      { name: 'year', type: 'ordinal' },
      'sales',
    ],
    source: [[1735689600000, 2024, 3919615.66]],
  };
  const tooltipOf = (shown: unknown[]) =>
    withNumberFormats({
      tooltip: { trigger: 'item' },
      dataset,
      series: [{ type: 'scatter', encode: { tooltip: shown } }],
    }).tooltip as Rec;

  expect(tooltipOf(['date', 'sales']).valueFormatter).toBeUndefined();
  expect(tooltipOf([1, 2]).valueFormatter).toBeUndefined();
  expect(tooltipOf(['sales']).valueFormatter).toBeDefined();
  const ownDimensions = withNumberFormats({
    tooltip: {},
    series: [
      {
        type: 'line',
        dimensions: [{ name: 'day', type: 'time' }, 'sales'],
        encode: { tooltip: 'day' },
      },
    ],
  }).tooltip as Rec;
  expect(ownDimensions.valueFormatter).toBeUndefined();
});

test('a time axis keeps tooltip templates for ECharts to fill', () => {
  const { tooltip } = withNumberFormats({
    xAxis: { type: 'time' },
    tooltip: { formatter: '{yyyy}: {c}' },
  });

  expect((tooltip as Rec).formatter).toBe('{yyyy}: {c}');
  const polar = withNumberFormats({
    angleAxis: { type: 'time' },
    tooltip: { formatter: '{yyyy}: {c}' },
  });
  expect((polar.tooltip as Rec).formatter).toBe('{yyyy}: {c}');
});

test('value labels of scalar data get the default format', () => {
  const option = withNumberFormats({
    series: [
      { type: 'bar', data: [1.5, { value: 2 }, null], label: { show: true } },
      { type: 'line', data: [[1, 2]], label: { show: true } },
      { type: 'pie', data: [{ name: 'a', value: 1 }], label: { show: true } },
    ],
  });
  const [bar, line, pie] = seriesOf(option);

  expect(labelFormatter(bar)({ value: 3919615.659999997 })).toBe('3.92M');
  expect(line.label).toEqual({ show: true });
  expect(pie.label).toEqual({ show: true });
});

test('an axis that need not start at zero keeps every digit', () => {
  const option = withNumberFormats({
    yAxis: [
      { scale: true },
      { min: 2018, axisLabel: { formatter: '{value} kg' } },
      { min: 0 },
    ],
  });
  const [scaled, offset, fromZero] = option.yAxis as Rec[];
  const formatterOf = (axis: Rec) => (axis.axisLabel as Rec).formatter as Fn;

  expect(formatterOf(scaled)(1001200)).toBe('1,001,200');
  expect(formatterOf(offset)(2018)).toBe('2,018 kg');
  expect(formatterOf(fromZero)(1001200)).toBe('1M');
});

test('value axes format their labels unless they set a formatter', () => {
  const custom = () => 'custom';
  const option = withNumberFormats({
    xAxis: { type: 'category' },
    yAxis: [{}, { axisLabel: { formatter: '{value} kg' } }],
  });
  const [left, right] = option.yAxis as Rec[];
  const formatterOf = (axis: Rec) => (axis.axisLabel as Rec).formatter as Fn;

  expect(option.xAxis).toEqual({ type: 'category' });
  expect(formatterOf(left)(2500000)).toBe('2.5M');
  expect(formatterOf(right)(2500000)).toBe('2.5M kg');
  expect(
    withNumberFormats({ yAxis: { axisLabel: { formatter: custom } } }).yAxis,
  ).toEqual({ axisLabel: { formatter: custom } });
});
