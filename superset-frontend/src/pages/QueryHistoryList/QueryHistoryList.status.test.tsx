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
import fetchMock from 'fetch-mock';
import { MemoryRouter } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import { render, screen, userEvent } from 'spec/helpers/testing-library';
import QueryHistoryList from '.';

jest.setTimeout(30000);

const baseQuery = {
  id: 1,
  changed_on: '2026-01-01T00:00:00',
  database: { database_name: 'examples' },
  schema: 'public',
  sql: 'SELECT 1',
  executed_sql: null,
  sql_tables: [],
  status: 'success',
  error_message: null,
  tab_name: 'Untitled Query 1',
  user: { first_name: 'admin', id: 1, last_name: 'user', username: 'admin' },
  start_time: 1767225600000,
  start_running_time: null,
  end_time: 1767225601000,
  rows: 10,
  tmp_table_name: '',
  tracking_url: '',
};

const mockQueryResponse = (overrides: Record<string, unknown>) => {
  fetchMock.get('glob:*/api/v1/query/_info*', { permissions: ['can_read'] });
  fetchMock.get('glob:*/api/v1/query/?*', {
    ids: [1],
    result: [{ ...baseQuery, ...overrides }],
    count: 1,
  });
  fetchMock.get('glob:*', { result: [], count: 0 });
};

const renderList = () =>
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <QueryHistoryList />
      </QueryParamProvider>
    </MemoryRouter>,
    { useRedux: true, initialState: { user: {} } },
  );

const hoverStatusIcon = async () => {
  await screen.findByText('Untitled Query 1');
  const table = screen.getByTestId('listview-table');
  const statusCell = table.querySelector(
    'tbody tr:not(.ant-table-measure-row) td',
  ) as HTMLElement;
  await userEvent.hover(statusCell.querySelector('span') as HTMLElement);
};

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

test.each([
  ['success', 'Success'],
  ['failed', 'Failed'],
  ['stopped', 'Stopped'],
  ['running', 'Running'],
  ['timed_out', 'Timed out'],
  ['pending', 'Scheduled'],
  ['scheduled', 'Scheduled'],
])('labels the %s status as "%s"', async (status, label) => {
  mockQueryResponse({ status });
  renderList();
  await hoverStatusIcon();
  expect(await screen.findByRole('tooltip')).toHaveTextContent(label);
  if (status === 'stopped') {
    expect(screen.getByRole('tooltip')).not.toHaveTextContent('Failed');
  }
  if (status === 'timed_out') {
    expect(screen.getByRole('tooltip')).not.toHaveTextContent('Offline');
  }
});

test('shows the error message next to the status label when present', async () => {
  mockQueryResponse({
    status: 'timed_out',
    error_message: 'Query exceeded the deadline of 30 seconds',
  });
  renderList();
  await hoverStatusIcon();
  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toHaveTextContent('Timed out');
  expect(tooltip).toHaveTextContent(
    'Query exceeded the deadline of 30 seconds',
  );
});
