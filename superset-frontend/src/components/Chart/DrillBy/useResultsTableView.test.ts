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
import {
  render,
  screen,
  userEvent,
  within,
  waitFor,
} from 'spec/helpers/testing-library';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import { useResultsTableView } from './useResultsTableView';
import { QueryData } from '@superset-ui/core';

beforeAll(() => {
  setupAGGridModules();
});

const MOCK_CHART_DATA_RESULT: QueryData[] = [
  {
    colnames: ['name', 'sum__num'],
    collabels: ['Name', 'Sum'],
    coltypes: [1, 0],
    data: [
      {
        name: 'Michael',
        sum__num: 2467063,
      },
      {
        name: 'Christopher',
        sum__num: 1725265,
      },
      {
        name: 'David',
        sum__num: 1570516,
      },
      {
        name: 'James',
        sum__num: 1506025,
      },
    ],
  },
  {
    colnames: ['gender', 'year', 'count'],
    collabels: ['Gender', 'Year', 'Count'],
    coltypes: [1, 0, 0],
    data: [
      {
        gender: 'boy',
        year: 2000,
        count: 1000,
      },
      {
        gender: 'girl',
        year: 2000,
        count: 2000,
      },
    ],
  },
];

test('Displays results table for 1 query', async () => {
  const { result } = renderHook(() =>
    useResultsTableView(MOCK_CHART_DATA_RESULT.slice(0, 1), '1__table', true),
  );
  render(result.current, { useRedux: true });
  expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
  // AG Grid commits its header and rows after the initial render, which React
  // 19 defers.
  expect(await screen.findByText('Name')).toBeInTheDocument();
  expect(screen.getByText('Sum')).toBeInTheDocument();
  expect(await screen.findByText('Michael')).toBeInTheDocument();
});

test('Displays results for 2 queries', async () => {
  const { result } = renderHook(() =>
    useResultsTableView(MOCK_CHART_DATA_RESULT, '1__table', true),
  );
  render(result.current, { useRedux: true });

  const tablistElement = screen.getByRole('tablist');
  expect(tablistElement).toBeInTheDocument();
  expect(within(tablistElement).getByText('Results 1')).toBeInTheDocument();
  expect(within(tablistElement).getByText('Results 2')).toBeInTheDocument();

  expect(await screen.findByText('Michael')).toBeInTheDocument();

  await userEvent.click(screen.getByText('Results 2'));

  await waitFor(() => {
    expect(screen.getByText('Gender')).toBeInTheDocument();
  });
  expect(await screen.findByText('boy')).toBeInTheDocument();
});

const MOCK_CHART_DATA_RESULT_WITH_ROWCOUNTS = [
  { ...MOCK_CHART_DATA_RESULT[0], rowcount: 4, sql_rowcount: 57 },
  { ...MOCK_CHART_DATA_RESULT[1], rowcount: 2, sql_rowcount: 42 },
];

test('Uses rowcount instead of sql_rowcount for 1 query', () => {
  const { result } = renderHook(() =>
    useResultsTableView(
      MOCK_CHART_DATA_RESULT_WITH_ROWCOUNTS.slice(0, 1),
      '1__table',
      true,
    ),
  );
  render(result.current, { useRedux: true });

  expect(screen.getByText('4 rows')).toBeInTheDocument();
  expect(screen.queryByText('57 rows')).not.toBeInTheDocument();
});

test('Uses rowcount instead of sql_rowcount for each of multiple queries', async () => {
  const { result } = renderHook(() =>
    useResultsTableView(
      MOCK_CHART_DATA_RESULT_WITH_ROWCOUNTS,
      '1__table',
      true,
    ),
  );
  render(result.current, { useRedux: true });

  expect(screen.getByText('4 rows')).toBeInTheDocument();
  expect(screen.queryByText('57 rows')).not.toBeInTheDocument();

  await userEvent.click(screen.getByText('Results 2'));

  await waitFor(() => {
    expect(screen.getByText('2 rows')).toBeInTheDocument();
  });
  expect(screen.queryByText('42 rows')).not.toBeInTheDocument();
});

test('Shows dataset labels instead of raw column and metric names', async () => {
  const columnDisplayNames = {
    name: 'First Name',
    sum__num: 'Total Births',
    gender: 'Gender',
  };
  // Backend `collabels` take precedence, so leave them out to exercise the
  // dataset display-name fallback.
  const resultWithoutCollabels = MOCK_CHART_DATA_RESULT.map(
    ({ collabels: _collabels, ...rest }) => rest,
  );
  const { result } = renderHook(() =>
    useResultsTableView(
      resultWithoutCollabels,
      '1__table',
      true,
      undefined,
      undefined,
      undefined,
      columnDisplayNames,
    ),
  );
  render(result.current, { useRedux: true });

  expect(await screen.findByText('First Name')).toBeInTheDocument();
  expect(screen.getByText('Total Births')).toBeInTheDocument();
  expect(screen.queryByText('sum__num')).not.toBeInTheDocument();

  await userEvent.click(screen.getByText('Results 2'));

  await waitFor(() => {
    expect(screen.getByText('Gender')).toBeInTheDocument();
  });
  // No label for this column, so the raw name stays.
  expect(screen.getByText('year')).toBeInTheDocument();
});
