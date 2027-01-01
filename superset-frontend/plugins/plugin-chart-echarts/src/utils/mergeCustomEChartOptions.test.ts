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

import { mergeCustomEChartOptions } from './mergeCustomEChartOptions';
import type { CustomEChartOptions } from './eChartOptionsSchema';
import { safeParseEChartOptions } from './safeEChartOptionsParser';

test('mergeCustomEChartOptions returns base options when custom is undefined', () => {
  const base = { title: { text: 'Base Title' } };
  const result = mergeCustomEChartOptions(base, undefined);

  expect(result).toEqual(base);
});

test('mergeCustomEChartOptions merges simple properties', () => {
  const base = { backgroundColor: '#fff' };
  const custom: CustomEChartOptions = { backgroundColor: '#000' };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.backgroundColor).toBe('#000');
});

test('mergeCustomEChartOptions deep merges nested objects', () => {
  const base = {
    title: {
      text: 'Base Title',
      textStyle: {
        color: '#333',
        fontSize: 14,
      },
    },
  };
  const custom: CustomEChartOptions = {
    title: {
      textStyle: {
        color: '#ff0000',
      },
    },
  };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.title).toEqual({
    text: 'Base Title',
    textStyle: {
      color: '#ff0000',
      fontSize: 14,
    },
  });
});

test('mergeCustomEChartOptions replaces arrays entirely', () => {
  const base = {
    dataZoom: [{ type: 'inside' }],
  };
  const custom: CustomEChartOptions = {
    dataZoom: [{ type: 'slider' }, { type: 'inside', start: 50 }],
  };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.dataZoom).toEqual([
    { type: 'slider' },
    { type: 'inside', start: 50 },
  ]);
});

test('mergeCustomEChartOptions merges series entries into every series with the same name', () => {
  const base = {
    series: [
      { id: 'plan', name: 'Plan', data: [1, 2], itemStyle: { color: '#111' } },
      { id: 'actual', name: 'Actual', data: [3, 4] },
      { id: 'plan-band', name: 'Plan', data: [5, 6] },
    ],
  };
  const custom: CustomEChartOptions = {
    series: [
      { id: 'x', name: 'Plan', itemStyle: { borderType: 'dashed' } },
      { name: 'Actual', itemStyle: { decal: { symbol: 'rect' } } },
    ],
  };

  expect(mergeCustomEChartOptions(base, custom).series).toEqual([
    { ...base.series[0], itemStyle: { color: '#111', borderType: 'dashed' } },
    { ...base.series[1], itemStyle: { decal: { symbol: 'rect' } } },
    { ...base.series[2], itemStyle: { borderType: 'dashed' } },
  ]);
});

test('mergeCustomEChartOptions ignores series entries that match no series', () => {
  const base = {
    series: [{ name: 'Plan', data: [1, 2] }, { data: [3, 4] }],
  };
  const custom: CustomEChartOptions = {
    series: [
      { name: 'Missing', itemStyle: { opacity: 0.5 } },
      { itemStyle: { opacity: 0.1 } },
    ],
  };

  expect(mergeCustomEChartOptions(base, custom).series).toEqual(base.series);
});

test('mergeCustomEChartOptions keeps the generated series when the series array is empty', () => {
  const base = { series: [{ name: 'Plan', data: [1, 2] }] };

  expect(mergeCustomEChartOptions(base, { series: [] }).series).toEqual(
    base.series,
  );
});

test('a parsed series array styles the named series and keeps the generated data', () => {
  const base = {
    series: [
      { name: 'Plan', data: [1, 2] },
      { name: 'Actual', data: [3, 4] },
    ],
  };
  const custom = safeParseEChartOptions(
    "{ series: [{ name: 'Plan', data: [9], itemStyle: { opacity: 0.5 } }] }",
  );

  expect(mergeCustomEChartOptions(base, custom).series).toEqual([
    { ...base.series[0], itemStyle: { opacity: 0.5 } },
    base.series[1],
  ]);
});

test('mergeCustomEChartOptions keeps chart-generated markLines when merging series entries', () => {
  const annotation = { data: [{ yAxis: 100 }], silent: true };
  const base = {
    series: [{ name: 'Target', markLine: annotation }, { name: 'Sales' }],
  };
  const markLine = { data: [{ type: 'average' as const }] };
  const label = { show: true };
  const custom: CustomEChartOptions = {
    series: [
      { name: 'Target', markLine, label },
      { name: 'Sales', markLine },
    ],
  };

  expect(mergeCustomEChartOptions(base, custom).series).toEqual([
    { name: 'Target', markLine: annotation, label },
    { name: 'Sales', markLine },
  ]);
});

test('mergeCustomEChartOptions lets later series entries override earlier ones with the same name', () => {
  const base = {
    series: [
      { name: 'Sales' },
      { name: 'Sales', markLine: { data: [{ yAxis: 100 }] } },
    ],
  };
  const custom: CustomEChartOptions = {
    series: [
      {
        name: 'Sales',
        itemStyle: { opacity: 0.5 },
        markLine: { silent: true, data: [{ type: 'min' }] },
      },
      {
        name: 'Sales',
        itemStyle: { opacity: 0.8 },
        markLine: { data: [{ type: 'max' }] },
      },
    ],
  };

  expect(mergeCustomEChartOptions(base, custom).series).toEqual([
    {
      name: 'Sales',
      itemStyle: { opacity: 0.8 },
      markLine: { silent: true, data: [{ type: 'max' }] },
    },
    {
      name: 'Sales',
      itemStyle: { opacity: 0.8 },
      markLine: { data: [{ yAxis: 100 }] },
    },
  ]);
});

test('mergeCustomEChartOptions merges a series object into every series', () => {
  const base = {
    series: [
      { name: 'A', type: 'bar', data: [1, 2], itemStyle: { color: '#111' } },
      { name: 'B', type: 'line', data: [3, 4] },
    ],
  };
  const custom: CustomEChartOptions = {
    series: {
      itemStyle: { borderType: 'dashed', decal: { symbol: 'rect' } },
    },
  };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.series).toEqual([
    {
      name: 'A',
      type: 'bar',
      data: [1, 2],
      itemStyle: {
        color: '#111',
        borderType: 'dashed',
        decal: { symbol: 'rect' },
      },
    },
    {
      name: 'B',
      type: 'line',
      data: [3, 4],
      itemStyle: { borderType: 'dashed', decal: { symbol: 'rect' } },
    },
  ]);
});

test('mergeCustomEChartOptions keeps series names and ids when merging a series object', () => {
  const base = {
    series: [
      { id: 'a', name: 'A', type: 'line' },
      { id: 'b', name: 'B', type: 'line' },
    ],
  };
  const custom: CustomEChartOptions = {
    series: { id: 'x', name: 'X', lineStyle: { type: 'dashed' } },
  };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.series).toEqual([
    { id: 'a', name: 'A', type: 'line', lineStyle: { type: 'dashed' } },
    { id: 'b', name: 'B', type: 'line', lineStyle: { type: 'dashed' } },
  ]);
});

test('mergeCustomEChartOptions replaces other arrays with an object', () => {
  const base = {
    dataZoom: [{ type: 'inside' }, { type: 'slider' }],
  };
  const custom: CustomEChartOptions = {
    dataZoom: { type: 'slider', bottom: 10 },
  };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.dataZoom).toEqual({ type: 'slider', bottom: 10 });
});

test('mergeCustomEChartOptions does not mutate original base object', () => {
  const base = {
    title: { text: 'Original' },
    grid: { top: 10 },
  };
  const originalBase = JSON.parse(JSON.stringify(base));
  const custom: CustomEChartOptions = {
    title: { text: 'Modified' },
  };

  mergeCustomEChartOptions(base, custom);

  expect(base).toEqual(originalBase);
});

test('mergeCustomEChartOptions handles complex nested structures', () => {
  const base = {
    grid: { left: '3%', right: '4%', bottom: '3%', containLabel: true },
    xAxis: { type: 'category', axisLine: { lineStyle: { color: '#999' } } },
    yAxis: { type: 'value', splitLine: { lineStyle: { type: 'solid' } } },
    tooltip: { trigger: 'axis' },
  };
  const custom: CustomEChartOptions = {
    grid: { top: 50 },
    xAxis: { axisLine: { lineStyle: { width: 2 } } },
    tooltip: { backgroundColor: 'rgba(0,0,0,0.8)' },
  };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.grid).toEqual({
    left: '3%',
    right: '4%',
    bottom: '3%',
    containLabel: true,
    top: 50,
  });
  expect(result.xAxis).toEqual({
    type: 'category',
    axisLine: { lineStyle: { color: '#999', width: 2 } },
  });
  expect(result.tooltip).toEqual({
    trigger: 'axis',
    backgroundColor: 'rgba(0,0,0,0.8)',
  });
});

test('mergeCustomEChartOptions handles null values in custom options', () => {
  const base = { title: { text: 'Title' }, legend: { show: true } };
  const custom: CustomEChartOptions = { title: { text: 'New Title' } };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.title).toEqual({ text: 'New Title' });
  expect(result.legend).toEqual({ show: true });
});

test('mergeCustomEChartOptions adds new properties from custom', () => {
  const base = { title: { text: 'Title' } };
  const custom: CustomEChartOptions = {
    legend: { show: true, orient: 'horizontal' },
  };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.title).toEqual({ text: 'Title' });
  expect(result.legend).toEqual({ show: true, orient: 'horizontal' });
});

test('mergeCustomEChartOptions handles empty custom options', () => {
  const base = { title: { text: 'Title' } };
  const custom: CustomEChartOptions = {};

  const result = mergeCustomEChartOptions(base, custom);

  expect(result).toEqual(base);
});

test('applies a shared average markLine to each series and preserves its identity', () => {
  const base = {
    series: [
      { id: 'a', name: 'A', data: [1, 3] },
      { id: 'b', name: 'B', data: [5, 9] },
    ],
  };
  const markLine = { data: [{ type: 'average' as const }] };
  const custom = { series: { id: 'shared', name: 'Shared', markLine } };

  expect(mergeCustomEChartOptions(base, custom).series).toEqual([
    { ...base.series[0], markLine },
    { ...base.series[1], markLine },
  ]);
});

test('preserves chart-generated markLines while applying other shared options', () => {
  const annotation = { data: [{ yAxis: 100 }], silent: true };
  const base = {
    series: [{ name: 'Target', markLine: annotation }, { name: 'Sales' }],
  };
  const markLine = { data: [{ type: 'average' as const }] };
  const label = { show: true };
  const custom = { series: { markLine, label } };

  const result = mergeCustomEChartOptions(base, custom);

  expect(result.series[0].markLine).toBe(annotation);
  expect(result.series).toEqual([
    {
      name: 'Target',
      markLine: { data: [{ yAxis: 100 }], silent: true },
      label,
    },
    { name: 'Sales', markLine, label },
  ]);
});

test('a parsed average markLine is applied to each series', () => {
  const base = {
    series: [
      { name: 'A', data: [1, 3] },
      { name: 'B', data: [5, 9] },
    ],
  };
  const custom = safeParseEChartOptions(
    "{ series: { markLine: { data: [{ type: 'average', name: 'Avg' }] } } }",
  );
  const markLine = { data: [{ type: 'average', name: 'Avg' }] };

  expect(mergeCustomEChartOptions(base, custom).series).toEqual([
    { ...base.series[0], markLine },
    { ...base.series[1], markLine },
  ]);
});
