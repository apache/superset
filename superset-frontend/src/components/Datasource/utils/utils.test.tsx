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

import { tn } from '@apache-superset/core/translation';
import fetchMock from 'fetch-mock';
import {
  describeColumnSync,
  fetchColumnUsage,
  listColumnUsage,
  mergeColumnUsage,
  updateColumns,
} from '.';

let addSuccessToast: jest.Mock;

beforeEach(() => {
  addSuccessToast = jest.fn();
});

test('adds new columns when prevCols is empty', () => {
  interface Column {
    column_name: string;
    type: string;
    is_dttm: boolean;
  }

  const prevCols: Column[] = [];
  const newCols = [
    { column_name: 'col1', type: 'string', is_dttm: false },
    { column_name: 'col2', type: 'number', is_dttm: true },
  ];
  const result = updateColumns(prevCols, newCols, addSuccessToast);
  expect(result.added.sort()).toEqual(['col1', 'col2'].sort());
  expect(result.modified).toEqual([]);
  expect(result.removed).toEqual([]);
  expect(result.finalColumns).toHaveLength(2);
  // Only the added toast should be fired
  expect(addSuccessToast).toHaveBeenCalledTimes(1);
  expect(addSuccessToast).toHaveBeenCalledWith(
    tn(
      'Added 1 new column to the dataset',
      'Added %s new columns to the dataset',
      2,
      2,
    ),
  );
});

test('modifies columns when type or is_dttm changes', () => {
  const prevCols = [
    { column_name: 'col1', type: 'string', is_dttm: false },
    { column_name: 'col2', type: 'number', is_dttm: false },
  ];
  const newCols = [
    // col1 unchanged
    { column_name: 'col1', type: 'string', is_dttm: false },
    // col2 modified (type changed)
    { column_name: 'col2', type: 'float', is_dttm: false },
  ];
  const result = updateColumns(prevCols, newCols, addSuccessToast);
  expect(result.added).toEqual([]);
  expect(result.modified).toEqual(['col2']);
  // No columns removed
  expect(result.removed).toEqual([]);
  // Final columns: first is unchanged, second is updated
  expect(result.finalColumns).toHaveLength(2);
  const updatedCol2 = (
    result.finalColumns as {
      column_name: string;
      type: string;
      is_dttm: boolean;
    }[]
  ).find(c => c.column_name === 'col2');
  expect(updatedCol2?.type).toBe('float');
  // Modified toast should be fired
  expect(addSuccessToast).toHaveBeenCalledTimes(1);
  expect(addSuccessToast).toHaveBeenCalledWith(
    tn(
      'Modified 1 column in the dataset',
      'Modified %s columns in the dataset',
      1,
      1,
    ),
  );
});

test('removes columns not present in newCols', () => {
  const prevCols = [
    { column_name: 'col1', type: 'string', is_dttm: false },
    { column_name: 'col2', type: 'number', is_dttm: true },
  ];
  const newCols = [
    // Only col2 is present
    { column_name: 'col2', type: 'number', is_dttm: true },
  ];
  const result = updateColumns(prevCols, newCols, addSuccessToast);
  // col1 should be marked as removed
  expect(result.removed).toEqual(['col1']);
  expect(result.added).toEqual([]);
  expect(result.modified).toEqual([]);
  expect(result.finalColumns).toHaveLength(1);
  // Removed toast should be fired
  expect(addSuccessToast).toHaveBeenCalledTimes(1);
  expect(addSuccessToast).toHaveBeenCalledWith(
    tn(
      'Removed 1 column from the dataset',
      'Removed %s columns from the dataset',
      1,
      1,
    ),
  );
});

test('handles combined additions, modifications, and removals', () => {
  const prevCols = [
    { column_name: 'col1', type: 'string', is_dttm: false },
    { column_name: 'col2', type: 'number', is_dttm: false },
    { column_name: 'col3', type: 'number', is_dttm: false },
  ];
  const newCols = [
    // col1 modified
    { column_name: 'col1', type: 'string', is_dttm: true },
    // col2 unchanged
    { column_name: 'col2', type: 'number', is_dttm: false },
    // col4 is a new column
    { column_name: 'col4', type: 'boolean', is_dttm: false },
  ];
  const result = updateColumns(prevCols, newCols, addSuccessToast);
  expect(result.added).toEqual(['col4']);
  expect(result.modified).toEqual(['col1']);
  // col3 is removed since it is missing in newCols and has no expression
  expect(result.removed).toEqual(['col3']);
  expect(result.finalColumns).toHaveLength(3);
  // Three types of changes should fire three separate toasts
  expect(addSuccessToast).toHaveBeenCalledTimes(3);
  expect(addSuccessToast.mock.calls).toEqual([
    [
      tn(
        'Modified 1 column in the dataset',
        'Modified %s columns in the dataset',
        1,
        1,
      ),
    ],
    [
      tn(
        'Removed 1 column from the dataset',
        'Removed %s columns from the dataset',
        1,
        1,
      ),
    ],
    [
      tn(
        'Added 1 new column to the dataset',
        'Added %s new columns to the dataset',
        1,
        1,
      ),
    ],
  ]);
});

test('should not remove columns with expressions', () => {
  const prevCols = [
    { column_name: 'col1', type: 'string', is_dttm: false },
    { column_name: 'col2', type: 'number', is_dttm: false },
    {
      column_name: 'col3',
      type: 'number',
      is_dttm: false,
      expression: 'expr',
    },
  ];
  const newCols = [
    // col1 modified
    { column_name: 'col1', type: 'string', is_dttm: true },
    // col2 unchanged
    { column_name: 'col2', type: 'number', is_dttm: false },
  ];
  const result = updateColumns(prevCols, newCols, addSuccessToast);
  expect(result.added).toEqual([]);
  expect(result.modified).toEqual(['col1']);
  // col3 is not removed since it has an expression
  expect(result.removed).toEqual([]);
  expect(result.finalColumns).toHaveLength(3);
  // Two types of changes should fire two separate toasts
  expect(addSuccessToast).toHaveBeenCalledTimes(1);
  expect(addSuccessToast.mock.calls).toEqual([
    [
      tn(
        'Modified 1 column in the dataset',
        'Modified %s columns in the dataset',
        1,
        1,
      ),
    ],
  ]);
});

test('updateColumns does not count a kept temporal flag as a modification', () => {
  const addSuccessToast = jest.fn();
  // The column was marked temporal in the dataset; the source does not report
  // it as temporal, and the merge keeps the flag, so nothing changes.
  const prevCols = [{ column_name: 'ds', type: 'VARCHAR', is_dttm: true }];
  const newCols = [{ column_name: 'ds', type: 'VARCHAR', is_dttm: false }];
  const result = updateColumns(prevCols, newCols, addSuccessToast);
  expect(result.modified).toEqual([]);
  expect(result.finalColumns).toEqual(prevCols);
  expect(addSuccessToast).not.toHaveBeenCalled();
});

test('updateColumns does not count a null temporal flag as a modification', () => {
  const addSuccessToast = jest.fn();
  const prevCols = [{ column_name: 'num', type: 'BIGINT', is_dttm: false }];
  const newCols = [
    { column_name: 'num', type: 'BIGINT', is_dttm: null as unknown as boolean },
  ];
  const result = updateColumns(prevCols, newCols, addSuccessToast);
  expect(result.modified).toEqual([]);
  expect(addSuccessToast).not.toHaveBeenCalled();
});

test('describeColumnSync lists added, removed and retyped columns', () => {
  const prevCols = [
    { column_name: 'kept', type: 'BIGINT', is_dttm: false },
    { column_name: 'gone', type: 'VARCHAR', is_dttm: false },
    { column_name: 'retyped', type: 'VARCHAR', is_dttm: false },
  ];
  const newCols = [
    { column_name: 'kept', type: 'BIGINT', is_dttm: false },
    { column_name: 'retyped', type: 'DATE', is_dttm: false },
    { column_name: 'fresh', type: 'BIGINT', is_dttm: false },
  ];
  expect(describeColumnSync(prevCols, newCols)).toEqual({
    lines: [
      'Added: fresh',
      'Removed: gone',
      'Changed: retyped (VARCHAR → DATE)',
    ],
    removesMainDttmCol: false,
    affectedColumns: ['gone', 'retyped'],
  });
});

test('describeColumnSync labels a column the source newly reports as temporal', () => {
  const prevCols = [{ column_name: 'ds', type: 'DATE', is_dttm: false }];
  const newCols = [{ column_name: 'ds', type: 'DATE', is_dttm: true }];
  expect(describeColumnSync(prevCols, newCols)).toMatchObject({
    lines: ['Changed: ds (now temporal)'],
    affectedColumns: [],
  });
});

test('describeColumnSync warns when the default datetime column is removed', () => {
  const prevCols = [{ column_name: 'ds', type: 'DATE', is_dttm: true }];
  expect(describeColumnSync(prevCols, [], 'ds')).toEqual({
    lines: [
      'Removed: ds',
      'The default datetime column "ds" will be removed. Choose another default datetime column.',
    ],
    removesMainDttmCol: true,
    affectedColumns: ['ds'],
  });
});

test('describeColumnSync has no lines when the source matches the dataset', () => {
  const cols = [{ column_name: 'ds', type: 'DATE', is_dttm: true }];
  expect(describeColumnSync(cols, cols, 'ds')).toEqual({
    lines: [],
    removesMainDttmCol: false,
    affectedColumns: [],
  });
});

test('listColumnUsage labels each object and links charts and dashboards', () => {
  expect(
    listColumnUsage({
      charts: [{ id: 3, slice_name: 'Sales', columns: { region: 'exact' } }],
      dashboards: [
        {
          id: 5,
          title: 'Overview',
          filters: ['Region', 'Country'],
          columns: { region: 'exact' },
        },
      ],
      metrics: [{ metric_name: 'revenue', columns: { amount: 'possible' } }],
      calculated_columns: [
        {
          column_name: 'double_amount',
          columns: { amount: 'possible', region: 'possible' },
        },
      ],
    }),
  ).toEqual([
    {
      key: 'chart-3',
      label: 'Chart "Sales" (region)',
      href: '/explore/?slice_id=3',
      exact: true,
    },
    {
      key: 'dashboard-5',
      label: 'Dashboard "Overview", filters Region, Country (region)',
      href: '/superset/dashboard/5/',
      exact: true,
    },
    { key: 'metric-revenue', label: 'Metric "revenue" (amount)', exact: false },
    {
      key: 'calculated-double_amount',
      label: 'Calculated column "double_amount" (amount, region)',
      exact: false,
    },
  ]);
});

test('listColumnUsage marks an object exact when any column match is exact', () => {
  const [chart] = listColumnUsage({
    charts: [
      { id: 1, slice_name: 'c', columns: { a: 'possible', b: 'exact' } },
    ],
    dashboards: [],
    metrics: [],
    calculated_columns: [],
  });
  expect(chart.exact).toBe(true);
});

test('mergeColumnUsage combines batches of the same objects', () => {
  const empty = {
    metrics: [],
    calculated_columns: [],
    charts: [],
    dashboards: [],
  };
  expect(
    mergeColumnUsage([
      {
        ...empty,
        charts: [{ id: 1, slice_name: 'c', columns: { a: 'possible' } }],
        dashboards: [
          { id: 2, title: 'd', filters: ['F2'], columns: { a: 'exact' } },
        ],
        metrics: [{ metric_name: 'm', columns: { a: 'possible' } }],
      },
      {
        ...empty,
        charts: [
          { id: 1, slice_name: 'c', columns: { a: 'exact', b: 'possible' } },
        ],
        dashboards: [
          { id: 2, title: 'd', filters: ['F1', 'F2'], columns: { b: 'exact' } },
        ],
        calculated_columns: [{ column_name: 'cc', columns: { b: 'possible' } }],
      },
    ]),
  ).toEqual({
    charts: [
      { id: 1, slice_name: 'c', columns: { a: 'exact', b: 'possible' } },
    ],
    dashboards: [
      {
        id: 2,
        title: 'd',
        filters: ['F1', 'F2'],
        columns: { a: 'exact', b: 'exact' },
      },
    ],
    metrics: [{ metric_name: 'm', columns: { a: 'possible' } }],
    calculated_columns: [{ column_name: 'cc', columns: { b: 'possible' } }],
  });
});

test('mergeColumnUsage keeps an exact match when a later batch says possible', () => {
  const empty = {
    metrics: [],
    calculated_columns: [],
    charts: [],
    dashboards: [],
  };
  const [merged] = mergeColumnUsage([
    { ...empty, charts: [{ id: 1, slice_name: 'c', columns: { a: 'exact' } }] },
    {
      ...empty,
      charts: [{ id: 1, slice_name: 'c', columns: { a: 'possible' } }],
    },
  ]).charts;
  expect(merged.columns).toEqual({ a: 'exact' });
});

test('fetchColumnUsage looks up columns in batches the endpoint accepts', async () => {
  const route = 'glob:*/api/v1/dataset/7/column_usage';
  fetchMock.post(route, ({ options }) => {
    const { columns } = JSON.parse(options.body as string);
    return {
      result: {
        charts: [
          { id: 3, slice_name: 'c', columns: { [columns[0]]: 'exact' } },
        ],
        dashboards: [],
        metrics: [],
        calculated_columns: [],
      },
    };
  });
  const columns = Array.from({ length: 501 }, (_, index) => `col_${index}`);

  const usage = await fetchColumnUsage(7, columns);

  expect(
    fetchMock.callHistory
      .calls(route)
      .map(call => JSON.parse(call.options.body as string).columns.length),
  ).toEqual([500, 1]);
  expect(usage.charts).toEqual([
    { id: 3, slice_name: 'c', columns: { col_0: 'exact', col_500: 'exact' } },
  ]);
  fetchMock.removeRoutes().clearHistory();
});
