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

import type { ReactNode } from 'react';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import * as hooks from 'src/views/CRUD/hooks';
import ExecutionLogHistory from './ExecutionLogHistory';
import type { AlertObject, LogObject } from 'src/features/alerts/types';

jest.mock('src/views/CRUD/hooks', () => ({
  useListViewResource: jest.fn(),
  useSingleViewResource: jest.fn(),
}));

jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (Component: unknown) => Component,
}));

jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useParams: () => ({ alertId: '42' }),
}));

jest.mock('src/features/home/SubMenu', () => ({
  __esModule: true,
  default: ({ name }: { name: ReactNode }) => <div>{name}</div>,
}));

jest.mock('src/features/alerts/components/AlertResultHistoryChart', () => ({
  __esModule: true,
  default: ({ points }: { points: Array<[number, number]> }) => (
    <div data-test="history-chart" data-points={JSON.stringify(points)} />
  ),
}));

jest.mock('@superset-ui/core/components', () => ({
  Loading: () => <div>Loading</div>,
  Select: ({
    ariaLabel,
    onChange,
    options,
    value,
  }: {
    ariaLabel: string;
    onChange: (value: number) => void;
    options: Array<{ label: string; value: number }>;
    value: number;
  }) => (
    <select
      aria-label={ariaLabel}
      value={value}
      onChange={event => onChange(Number(event.target.value))}
    >
      {options.map(option => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </select>
  ),
}));

const fetchData = jest.fn();
const fetchResource = jest.fn();
const mockUseListViewResource = hooks.useListViewResource as jest.Mock;
const mockUseSingleViewResource = hooks.useSingleViewResource as jest.Mock;

beforeEach(() => {
  jest.clearAllMocks();
  mockUseListViewResource.mockReturnValue({
    state: {
      loading: false,
      resourceCollection: [],
      resourceCount: 0,
    },
    fetchData,
  });
  mockUseSingleViewResource.mockReturnValue({
    state: {
      loading: false,
      resource: { id: 42, name: 'Test alert' } as AlertObject,
    },
    fetchResource,
  });
});

test('fetches 500 executed runs for the alert and renders the page controls', async () => {
  render(<ExecutionLogHistory />, { useRouter: true, useRedux: true });

  expect(await screen.findByText('Alert: Test alert')).toBeInTheDocument();
  expect(
    screen.getByRole('link', { name: 'Back to execution log' }),
  ).toHaveAttribute('href', '/alert/42/log/');
  const runCountSelect = screen.getByRole('combobox', {
    name: 'Number of runs',
  });
  expect(runCountSelect).toHaveValue('500');
  expect(
    screen.getAllByRole('option').map(option => option.getAttribute('value')),
  ).toEqual(['100', '300', '500']);

  await waitFor(() => {
    expect(fetchData).toHaveBeenCalledWith({
      pageIndex: 0,
      pageSize: 500,
      sortBy: [{ id: 'start_dttm', desc: true }],
      filters: [
        { id: 'state', operator: 'in', value: ['Success', 'Not triggered'] },
      ],
    });
  });
    expect(fetchResource).toHaveBeenCalledWith(42);
});

test('refetches executed runs when the run count changes', async () => {
  render(<ExecutionLogHistory />, { useRouter: true, useRedux: true });

  await waitFor(() => expect(fetchData).toHaveBeenCalledTimes(1));

  await userEvent.selectOptions(
    screen.getByRole('combobox', { name: 'Number of runs' }),
    '100',
  );

  await waitFor(() => {
    expect(fetchData).toHaveBeenLastCalledWith({
      pageIndex: 0,
      pageSize: 100,
      sortBy: [{ id: 'start_dttm', desc: true }],
      filters: [
        { id: 'state', operator: 'in', value: ['Success', 'Not triggered'] },
      ],
    });
  });
});

test('shows an empty state when no valid numeric values exist', () => {
  mockUseListViewResource.mockReturnValue({
    state: {
      loading: false,
      resourceCollection: [
        { start_dttm: '2026-01-01', value: null },
        { start_dttm: 'invalid', value: '12' },
        { start_dttm: '2026-01-03', value: 'not-a-number' },
      ] as unknown as LogObject[],
      resourceCount: 3,
    },
    fetchData,
  });

  render(<ExecutionLogHistory />, { useRouter: true, useRedux: true });

  expect(
    screen.getByText(
      'No past runs with a numeric value yet. The chart appears once the alert has run a few times.',
    ),
  ).toBeInTheDocument();
});

test('renders sorted valid numeric points in the history chart', () => {
  mockUseListViewResource.mockReturnValue({
    state: {
      loading: false,
      resourceCollection: [
        { start_dttm: '2026-01-02T00:00:00Z', value: '20' },
        { start_dttm: '2026-01-01T00:00:00Z', value: '10' },
        { start_dttm: '2026-01-03T00:00:00Z', value: '' },
      ] as unknown as LogObject[],
      resourceCount: 3,
    },
    fetchData,
  });

  render(<ExecutionLogHistory />, { useRouter: true, useRedux: true });

  expect(
    JSON.parse(screen.getByTestId('history-chart').dataset.points ?? '[]'),
  ).toEqual([
    [Date.parse('2026-01-01T00:00:00Z'), 10],
    [Date.parse('2026-01-02T00:00:00Z'), 20],
  ]);
});

test('shows loading while execution logs are loading', () => {
  mockUseListViewResource.mockReturnValue({
    state: {
      loading: true,
      resourceCollection: [],
      resourceCount: 0,
    },
    fetchData,
  });

  render(<ExecutionLogHistory />, { useRouter: true, useRedux: true });

  expect(screen.getByText('Loading')).toBeInTheDocument();
});

test('treats timestamps without a timezone as UTC', () => {
  mockUseListViewResource.mockReturnValue({
    state: {
      loading: false,
      resourceCollection: [
        { start_dttm: '2026-01-01T10:00:00', value: '10' },
      ] as unknown as LogObject[],
      resourceCount: 1,
    },
    fetchData,
  });

  render(<ExecutionLogHistory />, { useRouter: true, useRedux: true });

  expect(
    JSON.parse(screen.getByTestId('history-chart').dataset.points ?? '[]'),
  ).toEqual([[Date.parse('2026-01-01T10:00:00Z'), 10]]);
});