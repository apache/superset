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
import buildQuery from '../../src/Pie/buildQuery';

const formData = {
  datasource: '5__table',
  granularity_sqla: 'ds',
  metric: 'foo',
  groupby: ['bar'],
  viz_type: 'my_chart',
};

test('Pie buildQuery should build query fields from form data', () => {
  const queryContext = buildQuery(formData);
  const [query] = queryContext.queries;
  expect(query.metrics).toEqual(['foo']);
  expect(query.columns).toEqual(['bar']);
});

test('groups the rows beyond the row limit as "Others" when asked to', () => {
  const [query] = buildQuery({
    ...formData,
    groupby: ['bar', 'baz'],
    row_limit: 10,
    group_others_when_limit_reached: true,
  }).queries;

  expect(query).toEqual(
    expect.objectContaining({
      columns: ['bar', 'baz'],
      // The largest ten groups by the chart's metric are kept as they are...
      series_columns: ['bar', 'baz'],
      series_limit: 10,
      series_limit_metric: 'foo',
      group_others_when_limit_reached: true,
      // ...and one more row holds the others.
      row_limit: 11,
    }),
  );
});

test('ranks the kept groups by an ad hoc metric too', () => {
  const metric = {
    expressionType: 'SQL' as const,
    sqlExpression: 'SUM(views)',
    label: 'Views',
  };
  const [query] = buildQuery({
    ...formData,
    metric,
    row_limit: '5',
    group_others_when_limit_reached: true,
  }).queries;

  expect(query.series_limit_metric).toEqual(metric);
  expect(query.series_limit).toBe(5);
  expect(query.row_limit).toBe(6);
});

test('leaves the query as it was without "Group remaining as Others"', () => {
  const [query] = buildQuery({ ...formData, row_limit: 10 }).queries;

  expect(query.row_limit).toBe(10);
  expect(query.series_columns).toBeUndefined();
  expect(query.series_limit).toBe(0);
  expect(query.group_others_when_limit_reached).toBe(false);
});

test.each([
  ['no row limit', { row_limit: undefined }],
  ['a row limit of 0', { row_limit: 0 }],
  ['a row limit that is not a whole number', { row_limit: 2.5 }],
  ['no dimension', { row_limit: 10, groupby: [] }],
])('does not group "Others" with %s', (_, overrides) => {
  const [query] = buildQuery({
    ...formData,
    group_others_when_limit_reached: true,
    // A series limit left over from another chart type must not bring the
    // grouping back.
    series_limit: 3,
    ...overrides,
  }).queries;

  expect(query.group_others_when_limit_reached).toBe(false);
  expect(query.series_columns).toBeUndefined();
  expect(query.row_limit).toBe(overrides.row_limit);
});
