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
import type { FieldMetadata } from './chartData';
import { seriesFieldFormats } from './fieldFormats';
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

const usd: FieldMetadata = {
  role: 'metric',
  d3format: ',.2f',
  currency: { symbol: 'USD', symbolPosition: 'prefix' },
};
const eur: FieldMetadata = {
  ...usd,
  currency: { symbol: 'EUR', symbolPosition: 'suffix' },
};
const rawOption = {
  xAxis: { type: 'category', data: ['a'] },
  yAxis: { type: 'value' },
  tooltip: { trigger: 'axis' },
  series: [{ type: 'bar', data: [1200000], label: { show: true } }],
};

test('saved metadata formats default labels, series tooltips and compatible axes', () => {
  const option = withNumberFormats(rawOption, [usd]);
  const [series] = seriesOf(option);
  expect(labelFormatter(series)({ value: 1200000 })).toBe('$ 1,200,000.00');
  expect(((series.tooltip as Rec).valueFormatter as Fn)(1200000)).toBe(
    '$ 1,200,000.00',
  );
  expect(
    ((option.yAxis as Rec).axisLabel as { formatter: Fn }).formatter(1200000),
  ).toBe('$ 1,200,000.00');
});

test('mixed currencies share a neutral axis but preserve each series tooltip', () => {
  const option = withNumberFormats(
    { ...rawOption, series: [rawOption.series[0], rawOption.series[0]] },
    [usd, eur],
  );
  expect(
    ((option.yAxis as Rec).axisLabel as { formatter: Fn }).formatter(1200000),
  ).toBe('1.2M');
  expect(
    seriesOf(option).map(s =>
      ((s.tooltip as Rec).valueFormatter as Fn)(1200000),
    ),
  ).toEqual(['$ 1,200,000.00', '1,200,000.00 €']);
});

test.each(['boxplot', 'candlestick'])(
  'a %s on the same value axis keeps the axis neutral',
  type => {
    const option = withNumberFormats(
      { ...rawOption, series: [rawOption.series[0], { type, data: [[1, 2]] }] },
      [usd, undefined],
    );
    expect(
      ((option.yAxis as Rec).axisLabel as { formatter: Fn }).formatter(1200000),
    ).toBe('1.2M');
  },
);

test('a series off the grid, such as a pie, leaves the axis format alone', () => {
  const option = withNumberFormats(
    { ...rawOption, series: [rawOption.series[0], { type: 'pie', data: [1] }] },
    [usd, undefined],
  );
  expect(
    ((option.yAxis as Rec).axisLabel as { formatter: Fn }).formatter(1200000),
  ).toBe('$ 1,200,000.00');
});

test('author templates and explicit functions do not inherit symbols or precision', () => {
  const option = withNumberFormats(
    {
      ...rawOption,
      yAxis: { type: 'value', axisLabel: { formatter: '${value}' } },
      tooltip: { formatter: '{c} USD' },
      series: [{ ...rawOption.series[0], label: { formatter: '${c}' } }],
    },
    [usd],
  );
  expect(labelFormatter(seriesOf(option)[0])({ value: 1200000 })).toBe('$1.2M');
  expect(
    ((option.yAxis as Rec).axisLabel as { formatter: Fn }).formatter(1200000),
  ).toBe('$1.2M');
  expect(seriesOf(option)[0].tooltip).toBeUndefined();
  expect(((option.tooltip as Rec).formatter as Fn)({ value: 1200000 })).toBe(
    '1.2M USD',
  );
});

test('lineage comes only from scalar metric binds, not names, tuples or ad-hoc labels', () => {
  const series = [
    {
      name: 'renamed',
      data: { $bind: { source: 'metric', alias: 'revenue' } },
    },
    { name: 'revenue', data: [1200000] },
    { data: { $bind: { source: 'dimension', alias: 'revenue' } } },
    { data: { $bind: { source: 'tuples', fields: ['year', 'revenue'] } } },
    { data: { $bind: { source: 'metric', alias: 'adhoc' } } },
  ];
  expect(seriesFieldFormats({ series }, { revenue: usd })).toEqual([
    usd,
    undefined,
    undefined,
    undefined,
    undefined,
  ]);
});

test('scalar record value bindings inherit, but hierarchical records do not', () => {
  const record = {
    type: 'pie',
    data: {
      $bind: {
        source: 'records',
        fields: { name: 'country', value: 'revenue' },
      },
    },
  };
  expect(seriesFieldFormats({ series: [record] }, { revenue: usd })).toEqual([
    usd,
  ]);
  expect(
    seriesFieldFormats(
      {
        series: [
          {
            ...record,
            data: {
              $bind: {
                source: 'records',
                fields: { value: 'revenue', children: 'children' },
              },
            },
          },
        ],
      },
      { revenue: usd },
    ),
  ).toEqual([undefined]);
});

test('dual axes resolve currencies independently and offset defaults retain full precision', () => {
  const option = withNumberFormats(
    {
      ...rawOption,
      yAxis: [{ type: 'value' }, { type: 'value', scale: true }],
      series: [rawOption.series[0], { ...rawOption.series[0], yAxisIndex: 1 }],
    },
    [
      usd,
      { role: 'metric', currency: { symbol: 'EUR', symbolPosition: 'suffix' } },
    ],
  );
  const axes = option.yAxis as Rec[];
  expect((axes[0].axisLabel as { formatter: Fn }).formatter(1200000)).toBe(
    '$ 1,200,000.00',
  );
  expect((axes[1].axisLabel as { formatter: Fn }).formatter(1200000)).toBe(
    '1,200,000 €',
  );
});

test('a raw time x-axis does not block saved y-axis units', () => {
  const option = withNumberFormats(
    {
      xAxis: { type: 'time' },
      yAxis: { type: 'value' },
      series: [{ type: 'line', data: [1200000] }],
    },
    [
      {
        role: 'metric',
        d3format: ',.0f',
        currency: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    ],
  );
  expect(
    (
      option.yAxis as { axisLabel: { formatter: (value: number) => string } }
    ).axisLabel.formatter(1200000),
  ).toBe('$ 1,200,000');
});

test.each([
  ['SMART_NUMBER', '2,016', '2,018'],
  ['.3s', '2,016', '2,018'],
  ['$,.3s', '$2,016', '$2,018'],
])(
  'an offset axis drops a saved %s compaction so ticks stay distinct',
  (d3format, first, second) => {
    const option = withNumberFormats(
      {
        yAxis: { type: 'value', scale: true },
        series: [{ type: 'line', data: [2016, 2018] }],
      },
      [{ role: 'metric', d3format }],
    );
    const { formatter } = (option.yAxis as Rec).axisLabel as { formatter: Fn };
    expect(formatter(2016)).toBe(first);
    expect(formatter(2018)).toBe(second);
  },
);

test('an offset axis keeps a saved currency without compaction', () => {
  const option = withNumberFormats(
    {
      yAxis: { type: 'value', min: 1000000 },
      series: [{ type: 'line', data: [1200000] }],
    },
    [
      {
        role: 'metric',
        d3format: '.3s',
        currency: { symbol: 'USD', symbolPosition: 'prefix' },
      },
    ],
  );
  const { formatter } = (option.yAxis as Rec).axisLabel as { formatter: Fn };
  expect(formatter(1200000)).toBe('$ 1,200,000');
});
