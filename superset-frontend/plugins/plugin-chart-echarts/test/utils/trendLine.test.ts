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
import {
  DTTM_ALIAS,
  TimeseriesChartDataResponseResult,
} from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import type { SeriesOption } from 'echarts';
import { splitTrendLines, transformTrendLine } from '../../src/utils/trendLine';

const queryData = (data: unknown[], label_map = {}) =>
  ({ data, label_map }) as unknown as TimeseriesChartDataResponseResult;

test('splitTrendLines keeps only the plotted values in the data and label map', () => {
  const { data, labelMap, trendLines } = splitTrendLines(
    queryData(
      [
        { ds: 1, 'sum, East': 10, 'sum, East__linear_trend': 12 },
        { ds: 2, 'sum, East': 30, 'sum, East__linear_trend': 28 },
      ],
      {
        'sum, East': ['sum', 'East'],
        'sum, East__linear_trend': ['sum', 'East__linear_trend'],
      },
    ),
    { xAxis: 'ds' },
  );
  expect(data).toEqual([
    { ds: 1, 'sum, East': 10 },
    { ds: 2, 'sum, East': 30 },
  ]);
  expect(labelMap).toEqual({ 'sum, East': ['sum', 'East'] });
  expect([...trendLines.keys()]).toEqual(['sum, East']);
  expect([...trendLines.get('sum, East')!]).toEqual([
    [1, 12],
    [2, 28],
  ]);
});

test('splitTrendLines names a trend line after its verbose series name', () => {
  const { trendLines } = splitTrendLines(
    queryData([{ [DTTM_ALIAS]: 1, sum__num: 10, sum__num__linear_trend: 12 }]),
    { verboseMap: { sum__num: 'Births' } },
  );
  expect([...trendLines.keys()]).toEqual(['Births']);
});

test('splitTrendLines leaves out rows without a trend and reads bigint positions', () => {
  const { trendLines } = splitTrendLines(
    queryData([
      { id: 9007199254740993n, sum: 10, sum__linear_trend: null },
      { id: 9007199254740994n, sum: 10, sum__linear_trend: 12 },
    ]),
    { xAxis: 'id' },
  );
  expect([...trendLines.get('sum')!]).toEqual([[9007199254740994, 12]]);
});

test('splitTrendLines returns results without trend lines as they are', () => {
  const result = queryData([{ ds: 1, other__linear_trend: 10 }], { a: ['a'] });
  const { data, labelMap, trendLines } = splitTrendLines(result, {
    xAxis: 'ds',
  });
  expect(data).toBe(result.data);
  expect(labelMap).toBe(result.label_map);
  expect(trendLines.size).toBe(0);
  expect(splitTrendLines(queryData([]), {}).data).toEqual([]);
});

const parent = {
  id: 'East',
  name: 'East',
  type: 'line',
  yAxisIndex: 1,
  itemStyle: { color: '#123456' },
  lineStyle: { opacity: 0.3 },
} as SeriesOption;
const trendLine = new Map([
  [1, -5],
  [2, 5],
]);

test('transformTrendLine draws a quiet line in the style of its series', () => {
  expect(
    transformTrendLine(
      parent,
      [
        [1, 10],
        [2, null],
        [3, 30],
      ] as SeriesOption['data'],
      trendLine,
      { theme: supersetTheme },
    ),
  ).toEqual({
    id: 'East__linear_trend',
    name: 'East',
    type: 'line',
    yAxisIndex: 1,
    data: [
      [1, -5],
      [2, 5],
      [3, null],
    ],
    silent: true,
    showSymbol: false,
    tooltip: { show: false },
    lineStyle: { color: '#123456', opacity: 0.3, type: 'dashed', width: 2 },
  });
});

test('transformTrendLine swaps the axes of a horizontal chart', () => {
  const line = transformTrendLine(
    parent,
    [
      [10, 1],
      [20, 2],
    ],
    trendLine,
    { isHorizontal: true, theme: supersetTheme },
  );
  expect(line.data).toEqual([
    [-5, 1],
    [5, 2],
  ]);
});

test('transformTrendLine leaves out values without a place on a logarithmic axis', () => {
  const line = transformTrendLine(
    parent,
    [
      [1, 10],
      [2, 20],
    ],
    trendLine,
    { logAxis: true, theme: supersetTheme },
  );
  expect(line.data).toEqual([
    [1, null],
    [2, 5],
  ]);
});

test('transformTrendLine outlines the line on bars', () => {
  // no itemStyle: bars colored by the primary axis
  const line = transformTrendLine(
    { id: 'East', name: 'East', type: 'bar' },
    [[1, 10]],
    trendLine,
    { theme: supersetTheme },
  );
  expect(line).toMatchObject({
    type: 'line',
    lineStyle: {
      color: supersetTheme.colorText,
      shadowColor: supersetTheme.colorBgContainer,
      shadowBlur: 3,
    },
  });
});
