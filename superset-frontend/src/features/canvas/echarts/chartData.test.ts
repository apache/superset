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
import fs from 'fs';
import path from 'path';
import fetchMock from 'fetch-mock';
import { GenericDataType } from '@apache-superset/core/common';
import {
  datasourceOf,
  fetchPlacementData,
  runtimeFilters,
  formatTemporal,
  withTemporalValues,
} from './chartData';

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

// Read rather than imported: `tsconfig.json`'s `include` does not take `.json`
// files into the program.
const runtimeFilterCases = JSON.parse(
  fs.readFileSync(path.join(__dirname, 'runtimeFilterCases.json'), 'utf8'),
) as { value: unknown; expected: object | null }[];

test('sends the select filter values that have a selection', () => {
  expect(
    runtimeFilters([
      {
        value: { datasetId: 13, column: 'country', values: ['USA', 'France'] },
      },
      { value: { datasetId: 7, column: 'deal_size', values: [] } },
      { value: null },
      { value: 'not a select filter' },
    ]),
  ).toEqual([{ datasetId: 13, column: 'country', values: ['USA', 'France'] }]);
});

test('sends the time range filter values that have a range', () => {
  expect(
    runtimeFilters([
      {
        value: { datasetId: 13, column: 'order_date', timeRange: 'Last month' },
      },
      { value: { datasetId: 7, column: 'order_date', timeRange: '' } },
      { value: { datasetId: 7, column: 'order_date' } },
    ]),
  ).toEqual([{ datasetId: 13, column: 'order_date', timeRange: 'Last month' }]);
});

test('sends a time range on a semantic view dimension, with its selection version', () => {
  expect(
    runtimeFilters([
      {
        value: {
          semanticViewId: 4,
          semanticSelectionVersion: 'v1',
          column: 'order_date',
          timeRange: 'Last month',
        },
      },
      {
        value: {
          datasetId: 13,
          semanticSelectionVersion: 'v1',
          column: 'order_date',
          timeRange: 'Last month',
        },
      },
    ]),
  ).toEqual([
    {
      semanticViewId: 4,
      semanticSelectionVersion: 'v1',
      column: 'order_date',
      timeRange: 'Last month',
    },
    { datasetId: 13, column: 'order_date', timeRange: 'Last month' },
  ]);
});

test('drops filter values not yet bound to a dataset column', () => {
  expect(
    runtimeFilters([
      { value: { datasetId: NaN, column: '', timeRange: 'Last week' } },
      { value: { datasetId: 13, column: '', timeRange: 'Last month' } },
      { value: { datasetId: NaN, column: '', values: ['USA'] } },
    ]),
  ).toEqual([]);
});

test('sends semantic view filter values, and drops values without one source', () => {
  expect(
    runtimeFilters([
      { value: { semanticViewId: 4, column: 'country', values: ['USA'] } },
      {
        value: {
          datasetId: 13,
          semanticViewId: 4,
          column: 'country',
          values: ['USA'],
        },
      },
      { value: { column: 'country', values: ['USA'] } },
    ]),
  ).toEqual([{ semanticViewId: 4, column: 'country', values: ['USA'] }]);
});

test('names the source of a binding as Superset names datasources', () => {
  expect(datasourceOf({ datasetId: 13 })).toBe('13__table');
  expect(datasourceOf({ semanticViewId: 4 })).toBe('4__semantic_view');
  expect(datasourceOf({})).toBeUndefined();
  expect(datasourceOf(undefined)).toBeUndefined();
});

test('runtimeFilters matches the shared cases', () => {
  expect(runtimeFilterCases.length).toBeGreaterThan(10);
  runtimeFilterCases.forEach(({ value, expected }) => {
    expect(runtimeFilters([{ value }])).toEqual(
      expected === null ? [] : [expected],
    );
  });
});

test('reads the placement data route, with the draft token in a header', async () => {
  const endpoint = 'glob:*/api/v1/canvas/7/placement/revenue%2F1/data';
  fetchMock.post(endpoint, {
    result: {
      datasets: [
        {
          name: 'main',
          row_count: 1,
          inline_data: [{ revenue: 3 }],
          query: 'SELECT 1',
          language: 'sql',
        },
      ],
    },
  });

  const data = await fetchPlacementData({
    canvasId: 7,
    placementId: 'revenue/1',
    draftToken: 'abc',
    filters: [{ datasetId: 13, column: 'country', values: ['USA'] }],
  });

  expect(data).toEqual({
    rows: [{ revenue: 3 }],
    coltypes: {},
    query: 'SELECT 1',
    language: 'sql',
  });
  const call = fetchMock.callHistory.lastCall(endpoint);
  expect(
    new Headers(call?.options.headers as HeadersInit).get('X-Canvas-Draft'),
  ).toBe('abc');
  expect(JSON.parse(call?.options.body as string)).toEqual({
    runtime_filters: [{ datasetId: 13, column: 'country', values: ['USA'] }],
  });
  fetchMock.removeRoutes();
});

test('temporal columns read as dates, and nothing else changes', () => {
  expect(
    withTemporalValues(
      [
        { ds: Date.UTC(2024, 0, 31), at: Date.UTC(2024, 0, 31, 9, 30), n: 5 },
        { ds: null, at: Date.UTC(2024, 1, 1), n: 6 },
      ],
      {
        ds: GenericDataType.Temporal,
        at: GenericDataType.Temporal,
        n: GenericDataType.Numeric,
      },
    ),
  ).toEqual([
    { ds: '2024-01-31', at: '2024-01-31 09:30:00', n: 5 },
    { ds: null, at: '2024-02-01', n: 6 },
  ]);
});

test.each([
  ['P1Y', Date.UTC(2024, 0, 1), '2024'],
  ['P3M', Date.UTC(2024, 0, 1), '2024 Q1'],
  ['P3M', Date.UTC(2024, 9, 1), '2024 Q4'],
  ['P1M', Date.UTC(2024, 1, 1), '2024-02'],
  ['P1W', Date.UTC(2024, 1, 5), '2024-02-05'],
  ['P1D', Date.UTC(2024, 1, 5), '2024-02-05'],
  ['PT1H', Date.UTC(2024, 1, 5, 13), '2024-02-05 13:00'],
] as const)('a %s period reads as its grain: %s', (grain, value, label) => {
  expect(formatTemporal(value, grain)).toBe(label);
});

test.each([
  ['P1Y', Date.UTC(2023, 11, 31, 19), '2023-12-31 19:00:00'],
  ['P3M', Date.UTC(2024, 2, 31, 19), '2024-03-31 19:00:00'],
  ['P1M', Date.UTC(2024, 1, 29, 19), '2024-02-29 19:00:00'],
  ['P1D', Date.UTC(2024, 1, 4, 19), '2024-02-04 19:00:00'],
  ['PT1H', Date.UTC(2024, 1, 5, 13, 30), '2024-02-05 13:30:00'],
] as const)(
  'a %s value off its period start keeps its full timestamp',
  (grain, value, label) => {
    expect(formatTemporal(value, grain)).toBe(label);
  },
);

test('only the grained column reads as its grain', () => {
  expect(
    withTemporalValues(
      [{ month: Date.UTC(2024, 2, 1), at: Date.UTC(2024, 2, 1) }],
      { month: GenericDataType.Temporal, at: GenericDataType.Temporal },
      { column: 'month', grain: 'P1M' },
    ),
  ).toEqual([{ month: '2024-03', at: '2024-03-01' }]);
});

test.each([
  undefined,
  {},
  {
    amount: {
      role: 'metric',
      verbose_name: 'Amount',
      d3format: ',.2f',
      currency: { symbol: 'EUR', symbolPosition: 'suffix' },
    },
  },
])(
  'passes optional display metadata through without formatting values (%p)',
  async fields => {
    const endpoint = 'glob:*/api/v1/canvas/7/placement/metadata/data';
    const rows = [
      { amount: 10032628.85 },
      { amount: 1200000 },
      { amount: -1 },
      { amount: 0 },
      { amount: null },
    ];
    fetchMock.post(endpoint, {
      result: {
        datasets: [
          {
            inline_data: rows,
            fields,
            coltypes: { amount: GenericDataType.Numeric },
          },
        ],
      },
    });
    const data = await fetchPlacementData({
      canvasId: 7,
      placementId: 'metadata',
      filters: [],
    });
    expect(data.rows).toEqual(rows);
    expect(data.fields).toEqual(fields);
  },
);

test('keeps field metadata when the query returns no rows', async () => {
  const fields = { region: { role: 'dimension', verbose_name: 'Region' } };
  fetchMock.post('glob:*/api/v1/canvas/7/placement/empty/data', {
    result: { datasets: [{ inline_data: [], fields }] },
  });
  const data = await fetchPlacementData({
    canvasId: 7,
    placementId: 'empty',
    filters: [],
  });
  expect(data.fields).toEqual(fields);
  expect(data.rows).toEqual([]);
});

test.each([
  ['P1M', GenericDataType.Temporal, { month: '%b %Y' }],
  ['P1M', GenericDataType.String, undefined],
  ['P1M', undefined, undefined],
  ['P1Y', GenericDataType.Temporal, undefined],
  ['P3M', GenericDataType.Temporal, undefined],
  ['P1D', GenericDataType.Temporal, undefined],
  ['P1W', GenericDataType.Temporal, undefined],
  ['PT1H', GenericDataType.Temporal, undefined],
  [undefined, GenericDataType.Temporal, undefined],
] as const)(
  'only typed monthly bindings get presentation metadata (%s, %s)',
  async (grain, type, expected) => {
    const fields = { month: { role: 'dimension', verbose_name: 'Month' } };
    fetchMock.post('glob:*/api/v1/canvas/7/placement/months/data', {
      result: {
        datasets: [{ inline_data: [], coltypes: { month: type }, fields }],
      },
    });
    const data = await fetchPlacementData({
      canvasId: 7,
      placementId: 'months',
      filters: [],
      grained: grain ? { column: 'month', grain } : undefined,
    });
    expect(data.monthlyFormats).toEqual(expected);
    expect(data.fields).toEqual(fields);
  },
);

test('monthly values retain descending query order, missing months and UTC offsets', async () => {
  const rows = [
    { month: Date.parse('2003-03-01T01:00:00+01:00'), value: 3 },
    { month: Date.parse('2003-01-01T00:00:00Z'), value: 2 },
    { month: Date.parse('2002-12-01T00:00:00Z'), value: 1 },
    { month: Date.parse('2002-12-01T00:00:00+05:00'), value: 0 },
  ];
  fetchMock.post('glob:*/api/v1/canvas/7/placement/months/data', {
    result: {
      datasets: [
        { inline_data: rows, coltypes: { month: GenericDataType.Temporal } },
      ],
    },
  });
  const data = await fetchPlacementData({
    canvasId: 7,
    placementId: 'months',
    filters: [],
    grained: { column: 'month', grain: 'P1M' },
  });
  expect(data.rows).toEqual([
    { month: '2003-03', value: 3 },
    { month: '2003-01', value: 2 },
    { month: '2002-12', value: 1 },
    { month: '2002-11-30 19:00:00', value: 0 },
  ]);
  expect(data.monthlyFormats).toEqual({ month: '%b %Y' });
});
