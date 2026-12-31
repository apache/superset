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
import { renderHook } from '@testing-library/react';
import type { IRowNode } from 'ag-grid-community';
import { GenericDataType } from '@apache-superset/core/common';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { ResultsPaneOnDashboard } from '../components';
import { useKeywordFilter } from '../components/useGridResultTable';
import { createResultsPaneOnDashboardProps } from './fixture';

const colnames = ['order_date', 'city', 'amount', 'shipped'];
const coltypes = [
  GenericDataType.Temporal,
  GenericDataType.String,
  GenericDataType.Numeric,
  GenericDataType.Boolean,
];

// The timestamps are 1068854400000, 1074124800000 and 1076803200000
const boston = {
  order_date: Date.UTC(2003, 10, 15),
  city: 'Boston',
  amount: 41,
  shipped: true,
};
const denver = {
  order_date: Date.UTC(2004, 0, 15),
  city: 'Denver',
  amount: 68,
  shipped: false,
};
const chicago = {
  order_date: Date.UTC(2004, 1, 15),
  city: 'Chicago',
  amount: 83,
  shipped: false,
};
const orders = [boston, denver, chicago];

const search = (text: string, rows: Record<string, unknown>[] = orders) => {
  const { result } = renderHook(() =>
    useKeywordFilter(text, colnames, coltypes),
  );
  return rows.filter(data => result.current({ data } as IRowNode));
};

test('finds time values by the date in the table', () => {
  expect(search('2004')).toEqual([denver, chicago]);
  expect(search('2003-11-15 00:00:00')).toEqual([boston]);
});

test('does not match the timestamp behind a date', () => {
  // 68 is the amount of one order, and part of the other two timestamps
  expect(search('68')).toEqual([denver]);
  expect(search('1068854400000')).toEqual([]);
});

test('finds dates that arrive as text', () => {
  const rows = [{ order_date: '2003-11-15' }, { order_date: '2004-01-15' }];
  expect(search('2004', rows)).toEqual([rows[1]]);
});

test('finds text in any case, numbers and booleans', () => {
  expect(search('bosTON')).toEqual([boston]);
  expect(search('83')).toEqual([chicago]);
  expect(search('true')).toEqual([boston]);
  expect(search('False')).toEqual([denver, chicago]);
  expect(search('0', [{ amount: 0 }, { amount: 5 }])).toEqual([{ amount: 0 }]);
});

test('never matches empty cells', () => {
  const row = { order_date: null, city: null, amount: undefined };
  expect(search('n', [row])).toEqual([]);
});

test('ignores values that the table does not show', () => {
  expect(search('denver', [{ city: 'Boston', other: 'Denver' }])).toEqual([]);
});

test('keeps every row without a search text', () => {
  expect(search('')).toEqual(orders);
});

test('filters the results table by the date in a cell', async () => {
  setupAGGridModules();
  const props = createResultsPaneOnDashboardProps({
    sliceId: 301,
    queriesResponse: [
      { colnames, coltypes, collabels: colnames, data: orders, rowcount: 3 },
    ],
  });
  render(<ResultsPaneOnDashboard {...props} />, { useRedux: true });
  expect(await screen.findByText('Boston')).toBeVisible();

  await userEvent.type(screen.getByPlaceholderText('Search'), '2004');

  await waitFor(
    () => expect(screen.queryByText('Boston')).not.toBeInTheDocument(),
    { timeout: 5000 },
  );
  expect(screen.getByText('Denver')).toBeVisible();
  expect(screen.getByText('Chicago')).toBeVisible();
});
