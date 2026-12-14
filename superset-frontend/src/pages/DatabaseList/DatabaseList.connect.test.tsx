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
import { ComponentType } from 'react';
import { configureStore } from '@reduxjs/toolkit';
import { render, screen, waitFor } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import DatabaseList from 'src/pages/DatabaseList';

jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: <P extends object>(Component: ComponentType<P>) => Component,
}));

jest.mock('@jsonforms/react', () => ({
  ...jest.requireActual('@jsonforms/react'),
  JsonForms: () => <input aria-label="Account" readOnly />,
}));

/**
 * The Data connections list has one "+ Data connection" button. It opens a
 * single picker with databases and semantic layers, limited to what the user
 * may connect. `?connect=<type>` opens a semantic layer provider's form.
 */

const TYPES_ENDPOINT = 'glob:*/api/v1/semantic_layer/types';

type Perm = [string, string];

const DATABASE_WRITER: Perm[] = [
  ['can_read', 'Database'],
  ['can_write', 'Database'],
];
const LAYER_WRITER: Perm[] = [
  ['can_read', 'SemanticLayer'],
  ['can_write', 'SemanticLayer'],
];

const userWith = (perms: Perm[]) => ({
  userId: 1,
  firstName: 'Admin',
  lastName: 'User',
  roles: { Admin: perms },
  permissions: {},
  isActive: true,
  email: 'admin@example.com',
  createdOn: '2026-01-01T00:00:00',
});

const setupMocks = (
  databasePermissions: string[],
  info: () => unknown = () => ({ permissions: databasePermissions }),
) => {
  fetchMock.get('glob:*/api/v1/database/_info*', info);
  fetchMock.get('glob:*/api/v1/database/?q=*', { result: [], count: 0 });
  fetchMock.get('glob:*/api/v1/database/related/*', { result: [], count: 0 });
  fetchMock.get('glob:*/api/v1/semantic_layer/connections/*', {
    result: [],
    count: 0,
  });
  fetchMock.get('glob:*/api/v1/database/available*', {
    databases: [
      {
        engine: 'postgresql',
        name: 'PostgreSQL',
        preferred: true,
        engine_information: {
          supports_file_upload: true,
          disable_ssh_tunneling: false,
        },
      },
    ],
  });
  fetchMock.get(TYPES_ENDPOINT, {
    result: [{ id: 'acme', name: 'Acme semantic layer', short_name: 'Acme' }],
  });
  fetchMock.post('glob:*/api/v1/semantic_layer/schema/configuration', {
    result: { type: 'object', properties: {} },
  });
};

const renderList = (perms: Perm[]) => {
  const user = userWith(perms);
  const store = configureStore({
    reducer: {
      user: (state = user) => state,
      common: (
        state = {
          conf: {
            CSV_EXTENSIONS: ['csv'],
            EXCEL_EXTENSIONS: ['xls'],
            COLUMNAR_EXTENSIONS: ['parquet'],
            ALLOWED_EXTENSIONS: ['csv', 'xls', 'parquet'],
            SYNC_DB_PERMISSIONS_IN_ASYNC_MODE: false,
          },
        },
      ) => state,
    },
    middleware: getDefaultMiddleware =>
      getDefaultMiddleware({ serializableCheck: false, immutableCheck: false }),
  });
  return render(
    <DatabaseList
      user={user}
      addDangerToast={jest.fn()}
      addSuccessToast={jest.fn()}
    />,
    { store, useQueryParams: true, useRouter: true },
  );
};

beforeEach(() => {
  window.featureFlags = { SEMANTIC_LAYERS: true } as never;
  window.history.replaceState({}, '', '/databaseview/list/');
});

afterEach(() => {
  window.featureFlags = {} as never;
  window.history.replaceState({}, '', '/');
  fetchMock.clearHistory().removeRoutes();
});

test('one "+ Data connection" button opens the shared picker', async () => {
  setupMocks(['can_read', 'can_write']);
  renderList([...DATABASE_WRITER, ...LAYER_WRITER]);
  const button = await screen.findByTestId('btn-create-database');
  expect(button).toHaveTextContent('Data connection');
  expect(screen.queryByTestId('btn-create-new')).not.toBeInTheDocument();
  await userEvent.click(button);
  expect(
    await screen.findByText('Select a database or semantic layer to connect'),
  ).toBeInTheDocument();
  expect(
    await screen.findByRole('button', { name: 'Acme' }),
  ).toBeInTheDocument();
  expect(
    await screen.findByRole('button', { name: 'PostgreSQL' }),
  ).toBeInTheDocument();
});

test('a semantic-layer-only writer gets a picker with only semantic layers', async () => {
  setupMocks([]);
  renderList(LAYER_WRITER);
  await userEvent.click(await screen.findByTestId('btn-create-database'));
  expect(
    await screen.findByText('Select a semantic layer to connect'),
  ).toBeInTheDocument();
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/database/available*'),
  ).toHaveLength(0);
});

test('a database-only writer gets a picker with only databases', async () => {
  setupMocks(['can_read', 'can_write']);
  renderList(DATABASE_WRITER);
  await userEvent.click(await screen.findByTestId('btn-create-database'));
  expect(
    await screen.findByText('Select a database to connect'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
});

test('without the flag the button connects a database, as before', async () => {
  window.featureFlags = {} as never;
  setupMocks(['can_read', 'can_write']);
  renderList([...DATABASE_WRITER, ...LAYER_WRITER]);
  const button = await screen.findByTestId('btn-create-database');
  expect(button).toHaveTextContent('Database');
  await userEvent.click(button);
  expect(
    await screen.findByText('Select a database to connect'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
});

test('a reader without write access gets no button', async () => {
  setupMocks(['can_read']);
  renderList([
    ['can_read', 'Database'],
    ['can_read', 'SemanticLayer'],
  ]);
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/semantic_layer/connections/*')
        .length,
    ).toBeGreaterThan(0),
  );
  expect(screen.queryByTestId('btn-create-database')).not.toBeInTheDocument();
});

test('?connect=<type> opens that semantic layer form and clears the parameter', async () => {
  window.history.replaceState({}, '', '/databaseview/list/?connect=acme');
  setupMocks(['can_read', 'can_write']);
  renderList([...DATABASE_WRITER, ...LAYER_WRITER]);
  expect(
    await screen.findByText('Enter your Acme connection details'),
  ).toBeInTheDocument();
  await waitFor(() => expect(window.location.search).not.toContain('connect='));
});

test('?connect=<type> is ignored without semantic layer write access', async () => {
  window.history.replaceState({}, '', '/databaseview/list/?connect=acme');
  setupMocks(['can_read', 'can_write']);
  renderList(DATABASE_WRITER);
  await screen.findByTestId('btn-create-database');
  expect(
    screen.queryByText('Enter your Acme connection details'),
  ).not.toBeInTheDocument();
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
});

test('?connect=<type> is ignored without the flag', async () => {
  window.featureFlags = {} as never;
  window.history.replaceState({}, '', '/databaseview/list/?connect=acme');
  setupMocks(['can_read', 'can_write']);
  renderList([...DATABASE_WRITER, ...LAYER_WRITER]);
  await screen.findByTestId('btn-create-database');
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
  expect(window.location.search).toContain('connect=acme');
});

test('?connect=<type> opens the shared picker before the permissions request returns', async () => {
  window.history.replaceState({}, '', '/databaseview/list/?connect=acme');
  let finishInfo!: (value: unknown) => void;
  setupMocks(
    ['can_read', 'can_write'],
    () =>
      new Promise(resolve => {
        finishInfo = resolve;
      }),
  );
  renderList([...DATABASE_WRITER, ...LAYER_WRITER]);
  expect(
    await screen.findByText('Enter your Acme connection details'),
  ).toBeInTheDocument();
  await waitFor(() => expect(finishInfo).toBeDefined());
  const available = 'glob:*/api/v1/database/available*';
  // Database engines load for the shared picker from the first render.
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(available)).toHaveLength(1),
  );
  finishInfo({ permissions: ['can_read', 'can_write'] });
  await screen.findByTestId('btn-create-database');
  expect(fetchMock.callHistory.calls(available)).toHaveLength(1);
});

test('semantic layer write access without read access does not offer semantic layers', async () => {
  setupMocks(['can_read', 'can_write']);
  renderList([...DATABASE_WRITER, ['can_write', 'SemanticLayer']]);
  await userEvent.click(await screen.findByTestId('btn-create-database'));
  // The provider list needs can_read, so the picker offers databases only.
  expect(
    await screen.findByText('Select a database to connect'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
});

test('database write access without read access does not offer databases', async () => {
  setupMocks([]);
  renderList([['can_write', 'Database'], ...LAYER_WRITER]);
  await userEvent.click(await screen.findByTestId('btn-create-database'));
  // The engine list needs can_read, so the picker offers semantic layers only.
  expect(
    await screen.findByText('Select a semantic layer to connect'),
  ).toBeInTheDocument();
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/database/available*'),
  ).toHaveLength(0);
});

test('a database writer gets the button before the permissions request returns', async () => {
  setupMocks(['can_read', 'can_write'], () => new Promise(() => {}));
  renderList(DATABASE_WRITER);
  expect(await screen.findByTestId('btn-create-database')).toBeInTheDocument();
});
