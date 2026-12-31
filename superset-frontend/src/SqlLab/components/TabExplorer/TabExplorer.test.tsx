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
import {
  initialState,
  defaultQueryEditor,
  extraQueryEditor2,
} from 'src/SqlLab/fixtures';
import TabExplorer from '.';

jest.mock('../TableExploreTree', () => ({
  __esModule: true,
  default: () => <div data-test="mock-table-explore-tree" />,
}));

const originalLocation = window.location;

beforeEach(() => {
  fetchMock.get('glob:*/api/v1/database/?*', { result: [] });
  fetchMock.get('glob:*/api/v1/database/*/catalogs/?*', {
    count: 0,
    result: [],
  });
  fetchMock.get('glob:*/api/v1/database/3/schemas/?*', {
    error: 'Unauthorized',
  });
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  Object.defineProperty(window, 'location', {
    value: originalLocation,
    writable: true,
  });
});

test('renders the database selector and the table explore tree', () => {
  render(<TabExplorer queryEditorId={defaultQueryEditor.id} />, {
    useRedux: true,
    initialState,
  });

  expect(screen.getByTestId('DatabaseSelector')).toBeInTheDocument();
  expect(screen.getByTestId('mock-table-explore-tree')).toBeInTheDocument();
  expect(screen.queryByText('Reset state')).not.toBeInTheDocument();
});

test('shows a reset button only when ?reset=1', async () => {
  Object.defineProperty(window, 'location', {
    value: { ...originalLocation, search: '?reset=1' },
    writable: true,
  });

  render(<TabExplorer queryEditorId={defaultQueryEditor.id} />, {
    useRedux: true,
    initialState,
  });

  const resetButton = screen.getByText('Reset state');
  expect(resetButton).toBeInTheDocument();
  await userEvent.click(resetButton);
});

test('shows "No compatible schema found" when the schemas API errors', async () => {
  render(<TabExplorer queryEditorId={extraQueryEditor2.id} />, {
    useRedux: true,
    initialState: {
      ...initialState,
      sqlLab: {
        ...initialState.sqlLab,
        queryEditors: [{ ...extraQueryEditor2, dbId: 3, schema: undefined }],
        databases: {
          3: { id: 3, database_name: 'unauth_db', backend: 'minervasql' },
        },
      },
    },
  });

  await userEvent.click(screen.getByTestId('DatabaseSelector'));
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/database/3/schemas/?*').length,
    ).toBeGreaterThanOrEqual(1),
  );
  await userEvent.click(
    screen.getByRole('combobox', { name: 'Select schema' }),
  );

  expect(
    await screen.findByText('No compatible schema found'),
  ).toBeInTheDocument();
});
