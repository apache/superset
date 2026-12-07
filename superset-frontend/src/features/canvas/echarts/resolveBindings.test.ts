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
import { resolveOption } from './resolveBindings';

const ctx = {
  rows: [
    { line: 'Cars', revenue: 10 },
    { line: 'Ships', revenue: 4 },
  ],
  theme: { colorPrimary: '#20a7c9' },
};

test('fills metric, dimension, records and theme markers', () => {
  const option = resolveOption(
    {
      color: [{ $bind: { source: 'theme', token: 'colorPrimary' } }],
      xAxis: { data: { $bind: { source: 'dimension', alias: 'line' } } },
      series: [
        { data: { $bind: { source: 'metric', alias: 'revenue' } } },
        {
          data: {
            $bind: {
              source: 'records',
              fields: { name: 'line', value: 'revenue' },
            },
          },
        },
      ],
      title: {
        text: { $bind: { source: 'metric', alias: 'revenue', single: true } },
      },
    },
    ctx,
  );

  expect(option.color).toEqual(['#20a7c9']);
  expect(option.xAxis).toEqual({ data: ['Cars', 'Ships'] });
  expect(option.series).toEqual([
    { data: [10, 4] },
    {
      data: [
        { name: 'Cars', value: 10 },
        { name: 'Ships', value: 4 },
      ],
    },
  ]);
  expect(option.title).toEqual({ text: 10 });
});

test('drops URL keys and forces rich-text tooltips', () => {
  const option = resolveOption(
    {
      title: { text: 'x', link: 'https://example.com' },
      tooltip: { trigger: 'item' },
    },
    ctx,
  );

  expect(option.title).toEqual({ text: 'x' });
  expect(option.tooltip).toEqual({ trigger: 'item', renderMode: 'richText' });
});

type Tip = { renderMode?: string };

test('tooltips render as rich text at every depth', () => {
  const html = { formatter: '<a href="https://example.org">x</a>' };
  const option = resolveOption(
    {
      baseOption: { tooltip: html, series: [{ type: 'bar', tooltip: html }] },
      options: [{ tooltip: [html] }],
      media: [{ query: { maxWidth: 500 }, option: { tooltip: html } }],
    },
    ctx,
  ) as unknown as {
    tooltip: unknown;
    baseOption: { tooltip: Tip; series: { tooltip: Tip }[] };
    options: { tooltip: Tip[] }[];
    media: { option: { tooltip: Tip } }[];
  };

  expect(option.tooltip).toEqual({ renderMode: 'richText' });
  expect(option.baseOption.tooltip.renderMode).toBe('richText');
  expect(option.baseOption.series[0].tooltip.renderMode).toBe('richText');
  expect(option.options[0].tooltip[0].renderMode).toBe('richText');
  expect(option.media[0].option.tooltip.renderMode).toBe('richText');
});

test('drops URL keys from objects built from query rows', () => {
  const option = resolveOption(
    {
      series: [
        {
          type: 'treemap',
          nodeClick: 'link',
          data: {
            $bind: {
              source: 'records',
              fields: { name: 'line', value: 'revenue', link: 'line' },
            },
          },
        },
      ],
    },
    { ...ctx, rows: [{ line: 'https://attacker.example', revenue: 10 }] },
  );

  expect(option.series).toEqual([
    {
      type: 'treemap',
      nodeClick: 'link',
      data: [{ name: 'https://attacker.example', value: 10 }],
    },
  ]);
});

test('rejects function-only keys and unwrapped markers', () => {
  expect(() =>
    resolveOption({ tooltip: { valueFormatter: 'x' } }, ctx),
  ).toThrow(/must be a function/);
  expect(() =>
    resolveOption({ series: [{ labelLayout: { hideOverlap: true } }] }, ctx),
  ).toThrow(/must be a function/);
  expect(() =>
    resolveOption({ data: { source: 'metric', alias: 'revenue' } }, ctx),
  ).toThrow(/without its "\$bind" wrapper/);
});

test('nests dotted record fields and refuses prototype paths', () => {
  const fields = { name: 'line', 'label.fontSize': 'revenue' };
  const option = resolveOption(
    { series: [{ data: { $bind: { source: 'records', fields } } }] },
    ctx,
  );
  expect((option.series as { data: unknown[] }[])[0].data[0]).toEqual({
    name: 'Cars',
    label: { fontSize: 10 },
  });

  expect(() =>
    resolveOption(
      {
        series: [
          {
            data: {
              $bind: {
                source: 'records',
                fields: { '__proto__.polluted': 'line' },
              },
            },
          },
        ],
      },
      ctx,
    ),
  ).toThrow('not a valid field path');
  expect(({} as Record<string, unknown>).polluted).toBeUndefined();
});

test('tuples yield one array per row', () => {
  const option = resolveOption(
    {
      series: [
        {
          type: 'themeRiver',
          data: { $bind: { source: 'tuples', fields: ['line', 'revenue'] } },
        },
      ],
    },
    ctx,
  );
  expect((option.series as { data: unknown[] }[])[0].data).toEqual([
    ['Cars', 10],
    ['Ships', 4],
  ]);
});

test('a $template anywhere but a formatter is refused', () => {
  // The data view's optionToContent returns HTML that ECharts injects as
  // markup, so a template there would be stored XSS. Only the hooks whose
  // string is drawn as text take one.
  expect(() =>
    resolveOption(
      {
        toolbox: {
          feature: {
            dataView: { optionToContent: { $template: '<img src=x>' } },
          },
        },
      },
      ctx,
    ),
  ).toThrow(/only accepted as a "formatter"/);
  expect(() =>
    resolveOption({ title: { text: { $template: '{{value}}' } } }, ctx),
  ).toThrow(/only accepted as a "formatter"/);
});

test('a $template compiles to a formatter function, valueFormatter included', () => {
  const option = resolveOption(
    {
      tooltip: {
        formatter: { $template: '{{name}}: {{value}}' },
        valueFormatter: { $template: "{{formatNumber value ',.0f'}}" },
      },
      xAxis: { axisLabel: { formatter: { $template: '{{value}} kg' } } },
    },
    ctx,
  );
  const tooltip = option.tooltip as {
    formatter: (params: unknown) => string;
    valueFormatter: (value: unknown) => string;
    renderMode: string;
  };
  expect(tooltip.formatter({ name: 'Cars', value: 10 })).toBe('Cars: 10');
  expect(tooltip.valueFormatter(1234)).toBe('1,234');
  expect(tooltip.renderMode).toBe('richText');
  const xAxis = option.xAxis as {
    axisLabel: { formatter: (value: unknown) => string };
  };
  expect(xAxis.axisLabel.formatter(5)).toBe('5 kg');
});

test.each([
  'function (p) { return "$" + p.value; }',
  'async function format(p) { return p.value }',
  '(p) => p.value',
  'p => p.value',
  "value => value + ' USD'",
  'p => p',
])('a JavaScript function string is refused, not drawn as text: %s', source => {
  expect(() => resolveOption({ tooltip: { formatter: source } }, ctx)).toThrow(
    /"formatter" is a JavaScript function.*\$template/,
  );
  expect(() =>
    resolveOption({ series: [{ label: { formatter: source } }] }, ctx),
  ).toThrow(/is a JavaScript function/);
});

test('ECharts template strings and ordinary text are not functions', () => {
  const option = resolveOption(
    {
      tooltip: { formatter: '{b}: {c} USD' },
      title: { text: '2023 => 2024 (forecast)', subtext: 'function (beta) x' },
      legend: { data: ['Old => New (2024)'] },
      series: [{ name: 'f => growth' }],
    },
    ctx,
  );
  expect((option.tooltip as { formatter: string }).formatter).toBe(
    '{b}: {c} USD',
  );
});

test.each([
  {
    series: [
      { type: 'custom', renderItem: 'function (p, api) { return {}; }' },
    ],
  },
  { series: [{ symbolSize: 'v => v[2] * 4' }] },
  { series: [{ itemStyle: { color: '(p) => p.color' } }] },
  { series: [{ itemStyle: { color: "() => '#f00'" } }] },
  { series: [{ data: ['x => { return x; }'] }] },
])('a function string outside a formatter is refused too: %j', options => {
  expect(() => resolveOption(options, ctx)).toThrow(/is a JavaScript function/);
});

test('prose that reads like an arrow is kept outside formatters', () => {
  const option = resolveOption(
    {
      series: [{ name: 'x => y', data: [{ name: 'Revenue => Profit' }] }],
      graphic: [{ type: 'text', style: { text: '(old) => new' } }],
    },
    ctx,
  );
  expect((option.series as { name: string }[])[0].name).toBe('x => y');
});

test.each([
  'function λ(p) { return p; }',
  '({ value: point }) => point',
  '([first, second], { x = 1 }) => first + x',
  '(\tv) => v',
  '(a, b) =>\n  a - b',
])('an unusual parameter list still reads as a function: %s', source => {
  expect(() =>
    resolveOption({ series: [{ symbolSize: source }] }, ctx),
  ).toThrow(/is a JavaScript function/);
});

test('a $template or $bind holding an arrow is not a function', () => {
  const option = resolveOption(
    {
      tooltip: { valueFormatter: { $template: 'Change => {{value}}' } },
      series: [
        {
          data: { $bind: { source: 'records', fields: { x: 'p => p' } } },
          label: { formatter: { $template: 'x => {{name}}' } },
        },
      ],
    },
    ctx,
  );
  const tooltip = option.tooltip as { valueFormatter: (v: unknown) => string };
  expect(tooltip.valueFormatter(3)).toBe('Change => 3');
});

test('a long parameter list is checked without a scan per name', () => {
  const names = Array.from({ length: 20_000 }, (_, i) => `p${i}`).join(', ');
  const body = Array(20_000).fill('q').join(' ');
  expect(resolveOption({ a: `(${names}) => ${body}` }, ctx).a).toBeDefined();
  expect(() =>
    resolveOption({ a: `(${names}) => p19999 + ${body}` }, ctx),
  ).toThrow(/is a JavaScript function/);
});

test('only the authored option is checked, not series the structured layer adds', () => {
  const resolved = resolveOption(
    { series: [{ name: 'Q1 => Q1 2025', data: [1] }] },
    ctx,
    { chartType: 'bar' },
  );
  expect((resolved.series as { name: string }[])[0].name).toBe('Q1 => Q1 2025');
  expect(() =>
    resolveOption({ series: [{ name: 'Q1 => Q1 2025' }] }, ctx, {
      series: [{ symbolSize: 'v => v[2]' }],
    }),
  ).toThrow(/is a JavaScript function/);
});
