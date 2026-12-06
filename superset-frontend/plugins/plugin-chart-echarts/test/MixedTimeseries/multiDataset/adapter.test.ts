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
  ChartDataResponseResult,
  DataRecord,
  QueryFormData,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { MixedTimeseriesResponseAdapter } from '../../../src/MixedTimeseries/multiDataset/adapter';
import { MultiDatasetResponseError } from '../../../src/MixedTimeseries/multiDataset/types';

const result = (
  overrides: Partial<ChartDataResponseResult> = {},
): ChartDataResponseResult =>
  ({
    data: [],
    colnames: [],
    coltypes: [],
    error: null,
    is_cached: false,
    ...overrides,
  }) as unknown as ChartDataResponseResult;

const resultA = result({
  colnames: ['ds', 'sum(sales)'],
  coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
  data: [{ ds: 1, 'sum(sales)': 10 }],
});

const resultB = result({
  colnames: ['order_date', 'sum(spend)'],
  coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
  data: [
    { order_date: 1, 'sum(spend)': 5 },
    { order_date: 2, 'sum(spend)': 7 },
  ],
});

const formData = (xAxis: string, xAxisB: string) =>
  ({ x_axis: xAxis, x_axis_b: xAxisB }) as unknown as QueryFormData;

test('combineResponses returns [resultA, resultB] in chart order', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formData('ds', 'ds'));
  const sameLabelB = result({
    colnames: ['ds', 'sum(spend)'],
    data: [{ ds: 1, 'sum(spend)': 5 }],
  });
  const combined = adapter.combineResponses([resultA], [sameLabelB]);
  expect(combined).toHaveLength(2);
  expect(combined[0]).toBe(resultA);
  expect(combined[1]).toBe(sameLabelB);
});

test('B X-axis is re-keyed to the A label in rows and colnames', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formData('ds', 'order_date'),
  );
  const [, combinedB] = adapter.combineResponses([resultA], [resultB]);

  expect(combinedB.colnames).toEqual(['ds', 'sum(spend)']);
  expect(combinedB.coltypes).toEqual(resultB.coltypes);
  expect(combinedB.data).toEqual([
    { ds: 1, 'sum(spend)': 5 },
    { ds: 2, 'sum(spend)': 7 },
  ]);
});

test('combineResponses does not mutate its inputs', () => {
  const snapshotB = JSON.parse(JSON.stringify(resultB));
  const adapter = new MixedTimeseriesResponseAdapter(
    formData('ds', 'order_date'),
  );
  adapter.combineResponses([resultA], [resultB]);
  expect(resultB).toEqual(snapshotB);
});

test('re-keying onto an existing B column is rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formData('ds', 'order_date'),
  );
  const clashing = result({
    colnames: ['order_date', 'ds'],
    data: [{ order_date: 1, ds: 'x' }],
  });
  expect(() => adapter.combineResponses([resultA], [clashing])).toThrow(
    MultiDatasetResponseError,
  );
});

test('a response with no result is rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formData('ds', 'ds'));
  expect(() => adapter.validateResponses([], [resultB])).toThrow(
    'Query A returned an unexpected number of results.',
  );
});

test('a response with several results is rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formData('ds', 'ds'));
  expect(() =>
    adapter.validateResponses([resultA], [resultB, resultB]),
  ).toThrow('Query B returned an unexpected number of results.');
});

test('a result carrying an error is rejected with its message', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formData('ds', 'ds'));
  const failed = result({ error: 'relation does not exist' });
  expect(() => adapter.validateResponses([resultA], [failed])).toThrow(
    'Query B failed: relation does not exist',
  );
});

test('a result without data is rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formData('ds', 'ds'));
  const noData = { error: null } as unknown as ChartDataResponseResult;
  expect(() => adapter.validateResponses([noData], [resultB])).toThrow(
    'Query A returned no data.',
  );
});

test('empty data is accepted', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formData('ds', 'ds'));
  expect(() =>
    adapter.validateResponses([resultA], [result({ colnames: ['ds'] })]),
  ).not.toThrow();
});

const formulaFormData = (overrides: Record<string, unknown> = {}) =>
  ({
    x_axis: 'ds',
    x_axis_b: 'order_date',
    metrics: ['sum(sales)'],
    metrics_b: ['sum(spend)'],
    formula_enabled: true,
    formula: 'A - B',
    formula_label: 'Benefit',
    ...overrides,
  }) as unknown as QueryFormData;

const formulaResults = (rowsA: DataRecord[], rowsB: DataRecord[]) => [
  result({
    colnames: ['ds', 'sum(sales)'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    data: rowsA,
  }),
  result({
    colnames: ['ds', 'sum(spend)'],
    coltypes: [GenericDataType.Temporal, GenericDataType.Numeric],
    data: rowsB,
  }),
];

test('applyFormula returns the input unchanged when the formula is disabled', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ formula_enabled: false }),
  );
  const input = formulaResults([{ ds: 1, 'sum(sales)': 10 }], []);
  expect(adapter.applyFormula(input)).toBe(input);
});

test('applyFormula adds the formula column to Query A rows by X value', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const [resultWithFormula, resultB] = adapter.applyFormula(
    formulaResults(
      [
        { ds: 1, 'sum(sales)': 10 },
        { ds: 2, 'sum(sales)': 8 },
      ],
      [
        { ds: 2, 'sum(spend)': 3 },
        { ds: 1, 'sum(spend)': 4 },
      ],
    ),
  );
  expect(resultWithFormula.colnames).toEqual(['ds', 'sum(sales)', 'Benefit']);
  expect(resultWithFormula.coltypes).toEqual([
    GenericDataType.Temporal,
    GenericDataType.Numeric,
    GenericDataType.Numeric,
  ]);
  expect(resultWithFormula.data).toEqual([
    { ds: 1, 'sum(sales)': 10, Benefit: 6 },
    { ds: 2, 'sum(sales)': 8, Benefit: 5 },
  ]);
  expect(resultB.data).toEqual([
    { ds: 2, 'sum(spend)': 3 },
    { ds: 1, 'sum(spend)': 4 },
  ]);
});

test('a bucket missing from Query B is a gap, not zero', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const [resultWithFormula] = adapter.applyFormula(
    formulaResults(
      [
        { ds: 1, 'sum(sales)': 10 },
        { ds: 2, 'sum(sales)': 8 },
      ],
      [{ ds: 1, 'sum(spend)': 4 }],
    ),
  );
  expect(resultWithFormula.data[1]).toEqual({
    ds: 2,
    'sum(sales)': 8,
    Benefit: null,
  });
});

test('a null or missing metric value gives a gap', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const [resultWithFormula] = adapter.applyFormula(
    formulaResults(
      [
        { ds: 1, 'sum(sales)': null },
        { ds: 2, 'sum(sales)': 8 },
      ],
      [
        { ds: 1, 'sum(spend)': 4 },
        { ds: 2, 'sum(spend)': null },
      ],
    ),
  );
  expect(resultWithFormula.data.map(row => row.Benefit)).toEqual([null, null]);
});

test('a division by zero gives a gap', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ formula: 'A / B', formula_label: 'Ratio' }),
  );
  const [resultWithFormula] = adapter.applyFormula(
    formulaResults([{ ds: 1, 'sum(sales)': 10 }], [{ ds: 1, 'sum(spend)': 0 }]),
  );
  expect(resultWithFormula.data[0].Ratio).toBeNull();
});

test('the label falls back to the formula text', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ formula_label: '' }),
  );
  const [resultWithFormula] = adapter.applyFormula(
    formulaResults([{ ds: 1, 'sum(sales)': 10 }], [{ ds: 1, 'sum(spend)': 4 }]),
  );
  expect(resultWithFormula.colnames).toEqual(['ds', 'sum(sales)', 'A - B']);
});

test('an invalid formula is rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ formula: 'A +' }),
  );
  expect(() => adapter.applyFormula(formulaResults([], []))).toThrow(
    MultiDatasetResponseError,
  );
});

test('a formula label that clashes with a Query A column is rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ formula_label: 'sum(sales)' }),
  );
  expect(() => adapter.applyFormula(formulaResults([], []))).toThrow(
    'already used by a column of Query A',
  );
});

test('a side without exactly one metric is rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ metrics_b: ['a', 'b'] }),
  );
  expect(() => adapter.applyFormula(formulaResults([], []))).toThrow(
    'Query B must have exactly one metric to use a formula.',
  );
});

test('duplicate X values in Query B are rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  expect(() =>
    adapter.applyFormula(
      formulaResults(
        [{ ds: 1, 'sum(sales)': 10 }],
        [
          { ds: 1, 'sum(spend)': 4 },
          { ds: 1, 'sum(spend)': 5 },
        ],
      ),
    ),
  ).toThrow('Query B returned more than one row for the same X-axis value.');
});

test('duplicate X values in Query A are rejected', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  expect(() =>
    adapter.applyFormula(
      formulaResults(
        [
          { ds: 1, 'sum(sales)': 10 },
          { ds: 1, 'sum(sales)': 11 },
        ],
        [{ ds: 1, 'sum(spend)': 4 }],
      ),
    ),
  ).toThrow('Query A returned more than one row for the same X-axis value.');
});

test('no shared time points gives all gaps', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const [resultWithFormula] = adapter.applyFormula(
    formulaResults([{ ds: 1, 'sum(sales)': 10 }], [{ ds: 2, 'sum(spend)': 4 }]),
  );
  expect(resultWithFormula.data[0].Benefit).toBeNull();
});

test('applyFormula works on the re-keyed X-axis of Query B', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const combined = adapter.combineResponses(
    [
      result({
        colnames: ['ds', 'sum(sales)'],
        data: [{ ds: 1, 'sum(sales)': 10 }],
      }),
    ],
    [
      result({
        colnames: ['order_date', 'sum(spend)'],
        data: [{ order_date: 1, 'sum(spend)': 4 }],
      }),
    ],
  );
  const [resultWithFormula] = adapter.applyFormula(combined);
  expect(resultWithFormula.data[0].Benefit).toBe(6);
});

test('no shared time points adds a warning with the week-start and time zone hint', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const [resultWithFormula] = adapter.applyFormula(
    formulaResults([{ ds: 1, 'sum(sales)': 10 }], [{ ds: 2, 'sum(spend)': 4 }]),
  );
  expect(resultWithFormula.warning).toBe(
    'Query A and Query B share no time buckets, so the formula has no values. Buckets may start on different days (for example week start) or use different time zones.',
  );
});

test('empty results do not add a no-shared-buckets warning', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const [resultWithFormula] = adapter.applyFormula(formulaResults([], []));
  expect(resultWithFormula.warning).toBeUndefined();
});

test('a row limit hit on Query A adds a warning naming Query A', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ row_limit: 2 }),
  );
  const input = formulaResults(
    [
      { ds: 1, 'sum(sales)': 10 },
      { ds: 2, 'sum(sales)': 8 },
    ],
    [{ ds: 1, 'sum(spend)': 4 }],
  );
  input[0] = { ...input[0], rowcount: 2 };
  const [resultWithFormula] = adapter.applyFormula(input);
  expect(resultWithFormula.warning).toContain('Query A reached its row limit');
});

test('a row limit hit on Query B uses row_limit_b, not row_limit', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ row_limit: 100, row_limit_b: 1 }),
  );
  const input = formulaResults(
    [{ ds: 1, 'sum(sales)': 10 }],
    [{ ds: 1, 'sum(spend)': 4 }],
  );
  input[1] = { ...input[1], rowcount: 1 };
  const [resultWithFormula] = adapter.applyFormula(input);
  expect(resultWithFormula.warning).toContain('Query B reached its row limit');
  expect(resultWithFormula.warning).not.toContain('Query A');
});

test('a row limit that is not reached adds no warning', () => {
  const adapter = new MixedTimeseriesResponseAdapter(
    formulaFormData({ row_limit: 10, row_limit_b: 10 }),
  );
  const input = formulaResults(
    [{ ds: 1, 'sum(sales)': 10 }],
    [{ ds: 1, 'sum(spend)': 4 }],
  );
  input[0] = { ...input[0], rowcount: 1 };
  input[1] = { ...input[1], rowcount: 1 };
  const [resultWithFormula] = adapter.applyFormula(input);
  expect(resultWithFormula.warning).toBeUndefined();
});

test('an existing Query A warning is kept and joined with formula warnings', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const input = formulaResults(
    [{ ds: 1, 'sum(sales)': 10 }],
    [{ ds: 2, 'sum(spend)': 4 }],
  );
  input[0] = {
    ...input[0],
    warning: 'Results were truncated by the database.',
  };
  const [resultWithFormula] = adapter.applyFormula(input);
  expect(resultWithFormula.warning).toBe(
    'Results were truncated by the database. Query A and Query B share no time buckets, so the formula has no values. Buckets may start on different days (for example week start) or use different time zones.',
  );
});

test('an existing Query A warning is kept when the formula adds none', () => {
  const adapter = new MixedTimeseriesResponseAdapter(formulaFormData());
  const input = formulaResults(
    [{ ds: 1, 'sum(sales)': 10 }],
    [{ ds: 1, 'sum(spend)': 4 }],
  );
  input[0] = {
    ...input[0],
    warning: 'Results were truncated by the database.',
  };
  const [resultWithFormula] = adapter.applyFormula(input);
  expect(resultWithFormula.warning).toBe(
    'Results were truncated by the database.',
  );
});
