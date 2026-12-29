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
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import ConvertToCanvasModal from '.';

const mockHistoryPush = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useHistory: () => ({ push: mockHistoryPush }),
}));

const ENDPOINT = 'glob:*/api/v1/canvas/from_dashboard/7';

beforeEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  mockHistoryPush.mockClear();
});

const setup = () =>
  render(
    <ConvertToCanvasModal
      dashboardId={7}
      dashboardTitle="Sales"
      show
      onHide={jest.fn()}
    />,
    { useRedux: true, useRouter: true },
  );

test('creates the canvas with the given title and lists what was left out', async () => {
  fetchMock.post(ENDPOINT, {
    status: 201,
    body: {
      id: 42,
      uuid: 'u',
      report: [
        { code: 'unsupported_filter', message: 'Filter "When" left out.' },
      ],
    },
  });
  setup();

  const input = screen.getByRole('textbox', { name: 'Canvas title' });
  expect(input).toHaveValue('Sales');
  await userEvent.clear(input);
  await userEvent.type(input, 'Sales canvas');
  await userEvent.click(screen.getByRole('button', { name: 'Create canvas' }));

  expect(
    await screen.findByTestId('convert-to-canvas-result'),
  ).toBeInTheDocument();
  expect(screen.getByText('Filter "When" left out.')).toBeInTheDocument();
  const [call] = fetchMock.callHistory.calls(ENDPOINT);
  expect(JSON.parse(call.options.body as string)).toEqual({
    title: 'Sales canvas',
  });

  await userEvent.click(screen.getByRole('button', { name: 'Open canvas' }));
  expect(mockHistoryPush).toHaveBeenCalledWith('/canvas/42/');
});

test('says so when everything was carried over', async () => {
  fetchMock.post(ENDPOINT, {
    status: 201,
    body: { id: 1, uuid: 'u', report: [] },
  });
  setup();

  await userEvent.click(screen.getByRole('button', { name: 'Create canvas' }));

  expect(
    await screen.findByText(
      'The canvas is ready. Everything on the dashboard was carried over.',
    ),
  ).toBeInTheDocument();
});

test('a name already in use is a note, not something left out', async () => {
  fetchMock.post(ENDPOINT, {
    status: 201,
    body: {
      id: 1,
      uuid: 'u',
      report: [],
      notices: [
        {
          code: 'duplicate_title',
          message: "You can already see a canvas named 'Sales'.",
        },
      ],
    },
  });
  setup();

  await userEvent.click(screen.getByRole('button', { name: 'Create canvas' }));

  expect(
    await screen.findByText(
      'The canvas is ready. Everything on the dashboard was carried over.',
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText("You can already see a canvas named 'Sales'."),
  ).toBeInTheDocument();
});

test('shows the server error and keeps the form', async () => {
  fetchMock.post(ENDPOINT, { status: 403, body: { message: 'Forbidden' } });
  setup();

  await userEvent.click(screen.getByRole('button', { name: 'Create canvas' }));

  await waitFor(() =>
    expect(screen.getByText('Forbidden')).toBeInTheDocument(),
  );
  expect(
    screen.getByRole('textbox', { name: 'Canvas title' }),
  ).toBeInTheDocument();
  expect(mockHistoryPush).not.toHaveBeenCalled();
});

test('cannot create a canvas without a title', async () => {
  setup();

  await userEvent.clear(screen.getByRole('textbox', { name: 'Canvas title' }));

  expect(screen.getByRole('button', { name: 'Create canvas' })).toBeDisabled();
});
