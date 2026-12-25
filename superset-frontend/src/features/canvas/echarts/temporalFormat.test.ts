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

import { getTimeFormatterRegistry } from '@superset-ui/core';
import { withMonthlyFormats } from './temporalFormat';
import { resolveOption } from './resolveBindings';
import { applyStructuredChrome, type EchartsChromeValue } from './chrome';
import { applyStructuredSeries } from './structuredSeries';

type Option = Record<string, unknown>;
type Axis = {
  data: unknown[];
  axisLabel?: { formatter?: (value: unknown) => string; color?: string };
  axisPointer?: {
    label?: { formatter?: (params: { value: unknown }) => string };
  };
};
const rows = [
  { month: '2002-12', other: '2002-12', amount: 1 },
  { month: '2003-01', other: '2003-01', amount: 2 },
  { month: '2003-03', other: '2003-03', amount: 3 },
];
const bound = {
  xAxis: {
    type: 'category',
    data: { $bind: { source: 'dimension', alias: 'month' } },
  },
};
const resolve = (option: Option, chrome?: EchartsChromeValue) =>
  applyStructuredChrome(resolveOption(option, { rows, theme: {} }), chrome);
const format = (option: Option, chrome?: EchartsChromeValue) =>
  withMonthlyFormats(resolve(option, chrome), option, { month: '%b %Y' });

test('only labels change; data, series, order and authored options do not', () => {
  const option = {
    ...bound,
    series: [
      { type: 'line', data: { $bind: { source: 'metric', alias: 'amount' } } },
    ],
  };
  const before = JSON.stringify(option);
  const resolved = resolve(option);
  const result = withMonthlyFormats(resolved, option, { month: '%b %Y' });
  const axis = result.xAxis as Axis;
  expect(axis.data).toBe((resolved.xAxis as Axis).data);
  expect(axis.data).toEqual(['2002-12', '2003-01', '2003-03']);
  expect(axis.data.map(value => axis.axisLabel?.formatter?.(value))).toEqual([
    'Dec 2002',
    'Jan 2003',
    'Mar 2003',
  ]);
  expect(axis.axisPointer?.label?.formatter?.({ value: '2003-01' })).toBe(
    'Jan 2003',
  );
  expect(result.series).toBe(resolved.series);
  expect(JSON.stringify(option)).toBe(before);
});

test('structured series supply lineage for their generated category axis', () => {
  const option = applyStructuredSeries(
    {},
    {
      chartType: 'line',
      dataBinding: { dimensions: ['month'], metrics: ['amount'] },
    },
  );
  expect((format(option).xAxis as Axis).axisLabel?.formatter?.('2003-01')).toBe(
    'Jan 2003',
  );
});

test.each([
  { type: 'time', data: bound.xAxis.data },
  { type: 'value', data: bound.xAxis.data },
  { type: 'category', data: ['2003-01'] },
  {
    type: 'category',
    data: { $bind: { source: 'dimension', alias: 'other' } },
  },
  { type: 'category', data: { $bind: { source: 'metric', alias: 'month' } } },
  {
    type: 'category',
    data: { $bind: { source: 'records', fields: { value: 'month' } } },
  },
  {
    type: 'category',
    data: { $bind: { source: 'tuples', fields: ['month'] } },
  },
])('does not infer lineage from matching values: %p', axis => {
  const option = { xAxis: axis };
  expect(format(option)).toEqual(resolve(option));
});

type Zoom = Record<string, unknown>;
const zoomed = (zoom: Zoom): Zoom => {
  const option = { ...bound, dataZoom: [zoom] };
  const result = withMonthlyFormats(resolve(option), option, {
    month: '%b %Y',
  });
  return (result.dataZoom as Zoom[])[0];
};

test.each([
  ['a slider', { type: 'slider' }],
  ['an untyped (slider)', {}],
  ['an axis-indexed slider', { xAxisIndex: [0] }],
])('%s zoom labels its handles as the monthly axis does', (_name, zoom) => {
  const { labelFormatter } = zoomed(zoom);
  expect(
    (labelFormatter as (value: unknown, text: unknown) => string)(1, '2003-01'),
  ).toBe('Jan 2003');
});

test.each([
  ['an inside zoom', { type: 'inside' }],
  ['an authored label formatter', { labelFormatter: '{value}' }],
  ['a zoom on another axis', { yAxisIndex: 0 }],
])('%s keeps its labels as authored', (_name, zoom) => {
  expect(zoomed(zoom)).toEqual(zoom);
});

test.each([null, false, [{ type: 'inside' }, null]])(
  'a dataZoom of %p gains no slider',
  dataZoom => {
    const option = { ...bound, dataZoom };
    const result = withMonthlyFormats(resolve(option), option, {
      month: '%b %Y',
    });
    expect(result.dataZoom).toEqual(dataZoom);
  },
);

test('missing presentation metadata leaves categories unchanged', () => {
  const resolved = resolve(bound);
  expect(withMonthlyFormats(resolved, bound)).toEqual(resolved);
});

test('horizontal and multiple category axes keep their own lineage and styles', () => {
  const option = {
    yAxis: [
      { ...bound.xAxis, axisLabel: { color: 'red' } },
      {
        ...bound.xAxis,
        data: { $bind: { source: 'dimension', alias: 'other' } },
      },
    ],
  };
  const axes = format(option).yAxis as Axis[];
  expect(axes[0].axisLabel?.formatter?.('2003-01')).toBe('Jan 2003');
  expect(axes[0].axisLabel?.color).toBe('red');
  expect(axes[1].axisLabel).toBeUndefined();
});

test.each([
  { axisPointer: { label: { formatter: 'Period {value}' } } },
  {
    tooltip: {
      axisPointer: { label: { formatter: { $template: '{{value}}!' } } },
    },
  },
  { tooltip: [{ axisPointer: { label: { formatter: 'Period {value}' } } }] },
])('an inherited pointer formatter is not shadowed: %p', override => {
  const option = { ...bound, ...override };
  expect((format(option).xAxis as Axis).axisPointer).toBeUndefined();
});

test('explicit pointer and tooltip templates win independently of axis labels', () => {
  const option = {
    xAxis: {
      ...bound.xAxis,
      axisPointer: { label: { formatter: { $template: '{{value}}!' } } },
    },
    tooltip: { formatter: { $template: '{{name}} custom' } },
  };
  const resolved = resolve(option);
  const result = withMonthlyFormats(resolved, option, { month: '%b %Y' });
  expect((result.xAxis as Axis).axisLabel?.formatter?.('2003-01')).toBe(
    'Jan 2003',
  );
  expect((result.xAxis as Axis).axisPointer).toBe(
    (resolved.xAxis as Axis).axisPointer,
  );
  expect(result.tooltip).toBe(resolved.tooltip);
});

test.each([
  ['2002-12', 'Dec 2002'],
  ['2003-01', 'Jan 2003'],
  ['2003-03', 'Mar 2003'],
  ['2003-12-31 19:00:00', '2003-12-31 19:00:00'],
  ['2003-01-01', '2003-01-01'],
  ['2003-00', '2003-00'],
  ['2003-13', '2003-13'],
  [null, ''],
  ['not a month', 'not a month'],
])('monthly display leaves non-bucket values intact: %s', (value, expected) => {
  expect((format(bound).xAxis as Axis).axisLabel?.formatter?.(value)).toBe(
    expected,
  );
});

test('monthly display uses the configured d3 locale', () => {
  const registry = getTimeFormatterRegistry();
  const locale = registry.d3Format;
  registry.remove('%b %Y');
  registry.setD3Format({
    shortMonths: [
      'janv.',
      'févr.',
      'mars',
      'avr.',
      'mai',
      'juin',
      'juil.',
      'août',
      'sept.',
      'oct.',
      'nov.',
      'déc.',
    ],
  });
  try {
    expect(
      (format(bound).xAxis as Axis).axisLabel?.formatter?.('2003-01'),
    ).toBe('janv. 2003');
  } finally {
    registry.remove('%b %Y');
    registry.setD3Format(locale);
  }
});
