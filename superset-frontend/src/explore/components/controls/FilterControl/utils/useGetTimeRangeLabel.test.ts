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
import { act, renderHook, waitFor } from '@testing-library/react';
import { NO_TIME_RANGE, fetchTimeRange } from '@superset-ui/core';
import { Operators } from 'src/explore/constants';
import { useGetTimeRangeLabel } from './useGetTimeRangeLabel';
import AdhocFilter from '../AdhocFilter';
import { Clauses, ExpressionTypes } from '../types';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  fetchTimeRange: jest.fn(),
}));

const mockedFetchTimeRange = fetchTimeRange as jest.Mock;

beforeEach(() => {
  mockedFetchTimeRange.mockReset();
});

test('should return empty object if operator is not TEMPORAL_RANGE', () => {
  const adhocFilter = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'value',
    operator: '>',
    comparator: '10',
    clause: Clauses.Where,
  });
  const { result } = renderHook(() => useGetTimeRangeLabel(adhocFilter));
  expect(result.current).toEqual({});
});

test('should return empty object if expressionType is SQL', () => {
  const adhocFilter = new AdhocFilter({
    expressionType: ExpressionTypes.Sql,
    subject: 'temporal column',
    operator: Operators.TemporalRange,
    comparator: 'Last week',
    clause: Clauses.Where,
  });
  const { result } = renderHook(() => useGetTimeRangeLabel(adhocFilter));
  expect(result.current).toEqual({});
});

test('should get "No filter" label', () => {
  const adhocFilter = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'temporal column',
    operator: Operators.TemporalRange,
    comparator: NO_TIME_RANGE,
    clause: Clauses.Where,
  });
  const { result } = renderHook(() => useGetTimeRangeLabel(adhocFilter));
  expect(result.current).toEqual({
    actualTimeRange: 'temporal column (No filter)',
    title: 'No filter',
  });
});

test('should get actualTimeRange and title', async () => {
  mockedFetchTimeRange.mockResolvedValue({ value: 'MOCK TIME' });

  const adhocFilter = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'temporal column',
    operator: Operators.TemporalRange,
    comparator: 'Last week',
    clause: Clauses.Where,
  });

  const { result } = renderHook(() => useGetTimeRangeLabel(adhocFilter));
  await waitFor(() => {
    expect(result.current).toEqual({
      actualTimeRange: 'MOCK TIME',
      title: 'Last week',
    });
  });
});

test('should get actualTimeRange and title when gets an error', async () => {
  mockedFetchTimeRange.mockResolvedValue({ error: 'MOCK ERROR' });

  const adhocFilter = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'temporal column',
    operator: Operators.TemporalRange,
    comparator: 'Last week',
    clause: Clauses.Where,
  });

  const { result } = renderHook(() => useGetTimeRangeLabel(adhocFilter));
  await waitFor(() => {
    expect(result.current).toEqual({
      actualTimeRange: 'temporal column (Last week)',
      title: 'MOCK ERROR',
    });
  });
});

const dataset = { id: 7, type: 'table' };

const temporalFilter = (comparator: string) =>
  new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'temporal column',
    operator: Operators.TemporalRange,
    comparator,
    clause: Clauses.Where,
  });

test('a passed dataset does not retrigger a successful fetch on rerender', async () => {
  mockedFetchTimeRange.mockResolvedValue({ value: 'MOCK TIME' });
  const adhocFilter = temporalFilter('Last week');
  const { result, rerender } = renderHook(
    ({ datasource }) => useGetTimeRangeLabel(adhocFilter, datasource),
    { initialProps: { datasource: { ...dataset } } },
  );
  await waitFor(() => {
    expect(result.current).toEqual({
      actualTimeRange: 'MOCK TIME',
      title: 'Last week',
    });
  });
  expect(mockedFetchTimeRange).toHaveBeenCalledTimes(1);
  expect(mockedFetchTimeRange).toHaveBeenCalledWith(
    'Last week',
    'temporal column',
    undefined,
    undefined,
    dataset,
  );

  rerender({ datasource: { ...dataset } });
  rerender({ datasource: { ...dataset } });
  await waitFor(() => expect(result.current.title).toBe('Last week'));
  expect(mockedFetchTimeRange).toHaveBeenCalledTimes(1);
});

test('a passed dataset does not retrigger a fetch error on rerender', async () => {
  mockedFetchTimeRange.mockResolvedValue({ error: 'MOCK ERROR' });
  const adhocFilter = temporalFilter('Last week');
  const { result, rerender } = renderHook(
    ({ datasource }) => useGetTimeRangeLabel(adhocFilter, datasource),
    { initialProps: { datasource: { ...dataset } } },
  );
  await waitFor(() => {
    expect(result.current).toEqual({
      actualTimeRange: 'temporal column (Last week)',
      title: 'MOCK ERROR',
    });
  });
  expect(mockedFetchTimeRange).toHaveBeenCalledTimes(1);

  rerender({ datasource: { ...dataset } });
  rerender({ datasource: { ...dataset } });
  await waitFor(() => expect(result.current.title).toBe('MOCK ERROR'));
  expect(mockedFetchTimeRange).toHaveBeenCalledTimes(1);
});

test('a passed dataset does not retrigger work for "No filter" on rerender', () => {
  const adhocFilter = temporalFilter(NO_TIME_RANGE);
  const { result, rerender } = renderHook(
    ({ datasource }) => useGetTimeRangeLabel(adhocFilter, datasource),
    { initialProps: { datasource: { ...dataset } } },
  );
  expect(result.current).toEqual({
    actualTimeRange: 'temporal column (No filter)',
    title: 'No filter',
  });
  expect(mockedFetchTimeRange).not.toHaveBeenCalled();

  rerender({ datasource: { ...dataset } });
  expect(result.current).toEqual({
    actualTimeRange: 'temporal column (No filter)',
    title: 'No filter',
  });
  expect(mockedFetchTimeRange).not.toHaveBeenCalled();
});

test('a passed dataset does not retrigger work for a non-temporal filter on rerender', () => {
  const adhocFilter = new AdhocFilter({
    expressionType: ExpressionTypes.Simple,
    subject: 'value',
    operator: '>',
    comparator: '10',
    clause: Clauses.Where,
  });
  const { result, rerender } = renderHook(
    ({ datasource }) => useGetTimeRangeLabel(adhocFilter, datasource),
    { initialProps: { datasource: { ...dataset } } },
  );
  expect(result.current).toEqual({});
  expect(mockedFetchTimeRange).not.toHaveBeenCalled();

  rerender({ datasource: { ...dataset } });
  expect(result.current).toEqual({});
  expect(mockedFetchTimeRange).not.toHaveBeenCalled();
});

test('another dataset resolves the same range again and replaces the label', async () => {
  mockedFetchTimeRange.mockImplementation(
    async (_range, _subject, _shifts, _format, datasource) => ({
      value: `table ${datasource.id}`,
    }),
  );
  const adhocFilter = temporalFilter('Current day');
  const { result, rerender } = renderHook(
    ({ id }) => useGetTimeRangeLabel(adhocFilter, { id, type: 'table' }),
    { initialProps: { id: 1 } },
  );
  await waitFor(() => expect(result.current.actualTimeRange).toBe('table 1'));

  rerender({ id: 2 });
  await waitFor(() => expect(result.current.actualTimeRange).toBe('table 2'));
  expect(result.current.title).toBe('Current day');
  expect(mockedFetchTimeRange).toHaveBeenCalledTimes(2);

  rerender({ id: 2 });
  await waitFor(() => expect(result.current.actualTimeRange).toBe('table 2'));
  expect(mockedFetchTimeRange).toHaveBeenCalledTimes(2);
});

test('a late response for the previous dataset does not replace the label', async () => {
  const resolvers: Record<number, (answer: { value: string }) => void> = {};
  mockedFetchTimeRange.mockImplementation(
    (_range, _subject, _shifts, _format, datasource) =>
      new Promise(resolve => {
        resolvers[datasource.id] = resolve;
      }),
  );
  const adhocFilter = temporalFilter('Current day');
  const { result, rerender } = renderHook(
    ({ id }) => useGetTimeRangeLabel(adhocFilter, { id, type: 'table' }),
    { initialProps: { id: 1 } },
  );
  rerender({ id: 2 });

  await act(async () => resolvers[2]({ value: 'table 2' }));
  expect(result.current.actualTimeRange).toBe('table 2');
  await act(async () => resolvers[1]({ value: 'table 1' }));
  expect(result.current.actualTimeRange).toBe('table 2');
});

test('another column with the same range replaces the label', async () => {
  mockedFetchTimeRange.mockImplementation(async (_range, subject) => ({
    value: `range on ${subject}`,
  }));
  const filterOn = (subject: string) =>
    new AdhocFilter({
      expressionType: ExpressionTypes.Simple,
      subject,
      operator: Operators.TemporalRange,
      comparator: 'Current day',
      clause: Clauses.Where,
    });
  const { result, rerender } = renderHook(
    ({ adhocFilter }) => useGetTimeRangeLabel(adhocFilter, dataset),
    { initialProps: { adhocFilter: filterOn('created') } },
  );
  await waitFor(() =>
    expect(result.current.actualTimeRange).toBe('range on created'),
  );

  rerender({ adhocFilter: filterOn('updated') });
  await waitFor(() =>
    expect(result.current.actualTimeRange).toBe('range on updated'),
  );
});
