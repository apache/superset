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
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import Doctor from 'src/pages/Doctor';

const mockAddDangerToast = jest.fn();
jest.mock('src/components/MessageToasts/withToasts', () => ({
  useToasts: () => ({ addDangerToast: mockAddDangerToast }),
}));

const doctorEndpoint = 'glob:*/api/v1/doctor/';

const renderDoctor = () =>
  render(
    <MemoryRouter>
      <Doctor />
    </MemoryRouter>,
    { useRedux: true },
  );

beforeEach(() => {
  fetchMock.removeRoutes().clearHistory();
  fetchMock.get(doctorEndpoint, {
    generated_at: '2026-12-09T00:00:00+00:00',
    results: [
      {
        status: 'warn',
        message: 'DATA_CACHE_CONFIG uses NullCache.',
        fix: 'Use RedisCache.',
        check: 'cache-backends',
        area: 'Cache',
      },
      {
        status: 'ok',
        message: 'GLOBAL_ASYNC_QUERIES is off.',
        fix: '',
        check: 'async-queries',
        area: 'Async',
      },
    ],
  });
});

afterEach(() => {
  fetchMock.removeRoutes().clearHistory();
});

test('groups results by area with status, message and fix', async () => {
  renderDoctor();

  expect(
    await screen.findByText('DATA_CACHE_CONFIG uses NullCache.'),
  ).toBeInTheDocument();
  expect(screen.getByText('Cache')).toBeInTheDocument();
  expect(screen.getByText('Async')).toBeInTheDocument();
  expect(screen.getByText('warn')).toBeInTheDocument();
  expect(screen.getByText('Fix: Use RedisCache.')).toBeInTheDocument();
  expect(
    screen.getByRole('button', { name: 'Export for review' }),
  ).toBeInTheDocument();
});

test('Refresh runs the checks again', async () => {
  renderDoctor();
  await screen.findByText('GLOBAL_ASYNC_QUERIES is off.');

  await userEvent.click(screen.getByRole('button', { name: 'Refresh' }));

  await waitFor(() =>
    expect(fetchMock.callHistory.calls(doctorEndpoint)).toHaveLength(2),
  );
  expect(
    await screen.findByText('GLOBAL_ASYNC_QUERIES is off.'),
  ).toBeInTheDocument();
});

test('a failed export shows a toast and stays on the page', async () => {
  fetchMock.get('glob:*/api/v1/doctor/export/', 500);
  renderDoctor();
  await screen.findByText('GLOBAL_ASYNC_QUERIES is off.');

  await userEvent.click(
    screen.getByRole('button', { name: 'Export for review' }),
  );

  await waitFor(() =>
    expect(mockAddDangerToast).toHaveBeenCalledWith(
      expect.stringContaining('Could not export the report'),
    ),
  );
  expect(screen.getByText('GLOBAL_ASYNC_QUERIES is off.')).toBeInTheDocument();
});
