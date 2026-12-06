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
import ExecutionLog from 'src/pages/ExecutionLogList';
import { render, screen, waitFor } from 'spec/helpers/testing-library';

const executionLogsEndpoint = 'glob:*/api/v1/report/*/log*';
const reportEndpoint = 'glob:*/api/v1/report/*';

fetchMock.delete(executionLogsEndpoint, {});

const mockAnnotations = Array.from({ length: 3 }, (_, i) => ({
  end_dttm: new Date().toISOString,
  error_message: `report ${i} error message`,
  id: i,
  scheduled_dttm: new Date().toISOString,
  start_dttm: new Date().toISOString,
  state: 'Success',
  value: `report ${i} value`,
  uuid: 'f44da495-b067-4645-b463-3be98d5f3206',
}));

fetchMock.get(executionLogsEndpoint, {
  ids: [2, 0, 1],
  result: mockAnnotations,
  count: 3,
});

fetchMock.get(reportEndpoint, {
  id: 1,
  result: { name: 'Test 0' },
});

jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'), // use actual for all non-hook parts
  useParams: () => ({ alertId: '1' }),
}));

const renderAndWait = (props = {}) =>
  render(<ExecutionLog {...props} />, {
    useRedux: true,
    useQueryParams: true,
    useRouter: true,
  });

beforeEach(() => {
  fetchMock.callHistory.clear();
});

test('renders with a ListView', () => {
  renderAndWait();

  expect(screen.getByText('Back to all')).toHaveAttribute(
    'href',
    '/alert/list/',
  );
  expect(screen.getByTestId('execution-log-list-view')).toBeVisible();
});

test('fetches report/alert', async () => {
  renderAndWait();

  await waitFor(() => {
    const callsQ = fetchMock.callHistory.calls(/report\/1/);
    expect(callsQ).toHaveLength(2);
    expect(callsQ[1].url).toMatchInlineSnapshot(
      `"http://localhost/api/v1/report/1"`,
    );
  });
});

test('fetches execution logs', async () => {
  renderAndWait();

  await waitFor(() => {
    const callsQ = fetchMock.callHistory.calls(/report\/1\/log/);
    expect(callsQ).toHaveLength(1);
    expect(callsQ[0].url).toMatchInlineSnapshot(
      `"http://localhost/api/v1/report/1/log/?q=(order_column:start_dttm,order_direction:desc,page:0,page_size:25)"`,
    );
  });
});

test('renders a history link for alerts', () => {
  renderAndWait();

  expect(
    screen.getByRole('link', { name: 'Alert History Chart' }),
  ).toHaveAttribute('href', '/alert/1/log/history/');
});

test('does not render a history link for reports', () => {
  renderAndWait({ isReportEnabled: true });
  expect(
    screen.queryByRole('link', { name: 'Alert History Chart' }),
  ).not.toBeInTheDocument();
});
