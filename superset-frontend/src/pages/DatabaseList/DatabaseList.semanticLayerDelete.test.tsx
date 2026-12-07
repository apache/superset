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
import rison from 'rison';
import { configureStore } from '@reduxjs/toolkit';
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import DatabaseList from 'src/pages/DatabaseList';
import { ComponentType } from 'react';

jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: <P extends object>(Component: ComponentType<P>) => Component,
}));

/**
 * A semantic layer cannot be deleted while it contains semantic views, as a
 * database cannot while it has datasets. These tests pin the delete
 * confirmation: the layer's views are counted and named, the delete is blocked
 * while any remain, and a failed lookup still opens the modal so the server
 * can decide.
 */

const SL_UUID = '6a000000-0000-4000-8000-000000000001';
const SL_UUID_B = '6b000000-0000-4000-8000-000000000002';

const semanticLayerRow = {
  source_type: 'semantic_layer',
  uuid: SL_UUID,
  database_name: 'Demo Semantic Layer',
  backend: 'Demo',
  sl_type: 'demo',
  description: null,
  allow_run_async: null,
  allow_dml: null,
  allow_file_upload: null,
  expose_in_sqllab: null,
  changed_on_delta_humanized: 'a day ago',
  changed_by: null,
};

const semanticLayerRowB = {
  ...semanticLayerRow,
  uuid: SL_UUID_B,
  database_name: 'Second Semantic Layer',
};

const CONNECTIONS_ROUTE = 'glob:*/api/v1/semantic_layer/connections/*';
const DATASOURCE_ROUTE = 'glob:*/api/v1/datasource/?*';
const DELETE_ROUTE = `glob:*/api/v1/semantic_layer/${SL_UUID}`;

const mockUser = {
  userId: 1,
  firstName: 'Admin',
  lastName: 'User',
  roles: {
    Admin: [
      ['can_read', 'Database'],
      ['can_write', 'Database'],
      ['can_read', 'SemanticLayer'],
      ['can_write', 'SemanticLayer'],
    ],
  },
  permissions: {},
  isActive: true,
  email: 'admin@example.com',
  createdOn: '2026-01-01T00:00:00',
};

const dependentView = (id: number, name: string) => ({
  id,
  table_name: name,
  kind: 'semantic_view',
  source_type: 'semantic_layer',
});

const setupMocks = ({
  dependents,
  dependentsError = false,
  rows = [semanticLayerRow],
  permissions = ['can_read', 'can_write', 'can_export'],
  uploadResponse = { result: [], count: 0 },
  deleteError,
}: {
  dependents: { id: number; table_name: string }[];
  dependentsError?: boolean;
  deleteError?: string;
  rows?: (typeof semanticLayerRow)[];
  permissions?: string[];
  uploadResponse?:
    | number
    | {
        result: { engine_information: { supports_file_upload: boolean } }[];
        count: number;
      };
}) => {
  fetchMock.clearHistory().removeRoutes();
  fetchMock.get('glob:*/api/v1/database/_info*', {
    permissions,
  });
  fetchMock.get('glob:*/api/v1/database/?q=*', uploadResponse);
  fetchMock.get('glob:*/api/v1/database/upload_formats/', {
    result: [
      { id: 'csv', name: 'CSV', extensions: ['csv'] },
      { id: 'acme.sqlite', name: 'SQLite', extensions: ['sqlite'] },
    ],
  });
  fetchMock.get('glob:*/api/v1/database/related/*', { result: [], count: 0 });
  fetchMock.get(CONNECTIONS_ROUTE, {
    result: rows,
    count: rows.length,
  });
  if (dependentsError) {
    fetchMock.get(DATASOURCE_ROUTE, 500, { name: DATASOURCE_ROUTE });
  } else {
    fetchMock.get(
      DATASOURCE_ROUTE,
      { result: dependents, count: dependents.length },
      { name: DATASOURCE_ROUTE },
    );
  }
  fetchMock.delete(
    DELETE_ROUTE,
    deleteError ? { status: 422, body: { message: deleteError } } : {},
  );
};

const renderDatabaseList = (user = mockUser, addDangerToast = jest.fn()) => {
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
      addDangerToast={addDangerToast}
      addSuccessToast={jest.fn()}
    />,
    {
      store,
      useQueryParams: true,
      useRouter: true,
    },
  );
};

const openDeleteModal = async () => {
  const deleteButton = await screen.findByTestId('Delete');
  await userEvent.click(deleteButton);
  return screen.findByRole('dialog');
};

beforeEach(() => {
  window.featureFlags = { SEMANTIC_LAYERS: true } as never;
});

afterEach(() => {
  window.featureFlags = {} as never;
  fetchMock.clearHistory();
  fetchMock.removeRoutes();
});

test('delete confirmation names the layer views and blocks the delete', async () => {
  setupMocks({
    dependents: [
      dependentView(1, 'marketing'),
      dependentView(2, 'sales'),
      dependentView(3, 'orders'),
    ],
  });
  renderDatabaseList();

  const dialog = await openDeleteModal();
  expect(dialog).not.toHaveTextContent('Deletion is blocked');

  expect(
    within(dialog).getByText(
      'This semantic layer cannot be deleted because it still contains 3 semantic views. Delete them first.',
    ),
  ).toBeInTheDocument();
  expect(
    within(dialog).getByText('Semantic views in this layer'),
  ).toBeInTheDocument();
  expect(within(dialog).getByTestId('delete-modal-input')).toBeDisabled();
  expect(within(dialog).getByRole('button', { name: 'Delete' })).toBeDisabled();
  expect(dialog).not.toHaveTextContent('Are you sure you want to delete');
  expect(within(dialog).getByText('marketing')).toBeInTheDocument();
  expect(within(dialog).getByText('sales')).toBeInTheDocument();
  expect(within(dialog).getByText('orders')).toBeInTheDocument();

  // The dependent lookup must target this layer's views.
  const lookupCalls = fetchMock.callHistory.calls(DATASOURCE_ROUTE);
  expect(lookupCalls).toHaveLength(1);
  const q = new URL(lookupCalls[0].url).searchParams.get('q') as string;
  expect(rison.decode(q)).toMatchObject({
    filters: [{ col: 'semantic_layer_uuid', opr: 'eq', value: SL_UUID }],
  });
});

test('a single dependent view is announced in the singular', async () => {
  setupMocks({ dependents: [dependentView(1, 'marketing')] });
  renderDatabaseList();

  const dialog = await openDeleteModal();

  expect(
    within(dialog).getByText(
      'This semantic layer cannot be deleted because it still contains 1 semantic view. Delete it first.',
    ),
  ).toBeInTheDocument();
});

test('a genuinely empty layer says so instead of warning about nonexistent views', async () => {
  // A successful count === 0 is always genuinely empty, never
  // access-filtering: a layer is only reachable when its perm is granted,
  // and the dependent-view count ORs on that same perm.
  setupMocks({ dependents: [] });
  renderDatabaseList();

  const dialog = await openDeleteModal();
  expect(dialog).toHaveTextContent('This cannot be undone.');
  expect(dialog).not.toHaveTextContent('Deletion is blocked');

  expect(
    within(dialog).getByText(
      'This semantic layer contains no semantic views. This cannot be undone.',
    ),
  ).toBeInTheDocument();
  expect(
    within(dialog).queryByText(
      /charts built on those views will stop working/i,
    ),
  ).not.toBeInTheDocument();
  expect(
    within(dialog).queryByText('Semantic views in this layer'),
  ).not.toBeInTheDocument();
  expect(within(dialog).getByTestId('delete-modal-input')).toBeEnabled();
});

test('a counted response with an empty name page keeps the count but omits the list', async () => {
  setupMocks({ dependents: [] });
  fetchMock.removeRoutes({ names: [DATASOURCE_ROUTE] });
  fetchMock.get(
    DATASOURCE_ROUTE,
    { result: [], count: 3 },
    { name: DATASOURCE_ROUTE },
  );
  renderDatabaseList();

  const dialog = await openDeleteModal();

  expect(
    within(dialog).getByText(
      'This semantic layer cannot be deleted because it still contains 3 semantic views. Delete them first.',
    ),
  ).toBeInTheDocument();
  expect(
    within(dialog).queryByText('Semantic views in this layer'),
  ).not.toBeInTheDocument();
});

test('archived views also block the delete and point at Recently Archived', async () => {
  window.featureFlags = { SEMANTIC_LAYERS: true, SOFT_DELETE: true } as never;
  setupMocks({ dependents: [] });
  const archivedRoute = 'glob:*/api/v1/semantic_view/?q=*';
  fetchMock.get(archivedRoute, { result: [], count: 2 });
  renderDatabaseList();

  const dialog = await openDeleteModal();

  expect(
    await within(dialog).findByText(
      'This semantic layer cannot be deleted because it still contains 2 archived semantic views. Open Recently Archived and delete them permanently first.',
    ),
  ).toBeInTheDocument();
  expect(within(dialog).getByTestId('delete-modal-input')).toBeDisabled();
  const q = new URL(
    fetchMock.callHistory.calls(archivedRoute)[0].url,
  ).searchParams.get('q') as string;
  expect(rison.decode(q)).toMatchObject({
    filters: [
      { col: 'semantic_layer_uuid', opr: 'eq', value: SL_UUID },
      { col: 'id', opr: 'semantic_view_deleted_state', value: 'only' },
    ],
  });
});

test('a failed view lookup still opens the modal and leaves the decision to the server', async () => {
  setupMocks({ dependents: [], dependentsError: true });
  renderDatabaseList();

  const dialog = await openDeleteModal();

  expect(
    within(dialog).getByText(
      'A semantic layer cannot be deleted while it contains semantic views. Its semantic views could not be listed.',
    ),
  ).toBeInTheDocument();
  expect(within(dialog).getByTestId('delete-modal-input')).toBeEnabled();
});

test('the overflow footer reports dependent views beyond the listed page', async () => {
  // The lookup pages at 10 names; the count is the full total.
  setupMocks({ dependents: [] });
  fetchMock.removeRoutes({ names: [DATASOURCE_ROUTE] });
  fetchMock.get(
    DATASOURCE_ROUTE,
    {
      result: Array.from({ length: 10 }, (_, i) =>
        dependentView(i + 1, `view_${i + 1}`),
      ),
      count: 12,
    },
    { name: DATASOURCE_ROUTE },
  );
  renderDatabaseList();

  const dialog = await openDeleteModal();

  expect(
    within(dialog).getByText(
      'This semantic layer cannot be deleted because it still contains 12 semantic views. Delete them first.',
    ),
  ).toBeInTheDocument();
  expect(within(dialog).getByText('view_10')).toBeInTheDocument();
  expect(within(dialog).getByText('... and 2 others')).toBeInTheDocument();
});

test('the overflow footer uses the singular for one unlisted view', async () => {
  setupMocks({ dependents: [] });
  fetchMock.removeRoutes({ names: [DATASOURCE_ROUTE] });
  fetchMock.get(
    DATASOURCE_ROUTE,
    {
      result: Array.from({ length: 10 }, (_, i) =>
        dependentView(i + 1, `view_${i + 1}`),
      ),
      count: 11,
    },
    { name: DATASOURCE_ROUTE },
  );
  renderDatabaseList();

  const dialog = await openDeleteModal();

  expect(within(dialog).getByText('... and 1 other')).toBeInTheDocument();
});

test('a pending lookup disables repeated delete requests and shows progress', async () => {
  setupMocks({ dependents: [dependentView(1, 'marketing')] });
  fetchMock.removeRoutes({ names: [DATASOURCE_ROUTE] });
  let releaseLookup: () => void = () => {};
  const lookupGate = new Promise<void>(resolve => {
    releaseLookup = resolve;
  });
  fetchMock.get(
    DATASOURCE_ROUTE,
    async () => {
      await lookupGate;
      return { result: [dependentView(1, 'marketing')], count: 1 };
    },
    { name: DATASOURCE_ROUTE },
  );
  renderDatabaseList();

  const deleteButton = await screen.findByTestId('Delete');
  await userEvent.click(deleteButton);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  await waitFor(() => {
    expect(screen.getByTestId('Delete')).toHaveAttribute(
      'aria-disabled',
      'true',
    );
  });
  expect(screen.getByTestId('Delete')).toHaveAccessibleName(
    'Loading dependent semantic views',
  );

  await userEvent.click(screen.getByTestId('Delete'));
  expect(fetchMock.callHistory.calls(DATASOURCE_ROUTE)).toHaveLength(1);

  releaseLookup();
  expect(await screen.findByRole('dialog')).toBeInTheDocument();
});

test("a stale lookup resolving late cannot replace a newer row's modal", async () => {
  // Click Delete on layer A (its lookup hangs), then on layer B (resolves
  // immediately). When A's lookup finally resolves, the generation guard must
  // drop it: the modal keeps showing B's preview.
  setupMocks({
    dependents: [],
    rows: [semanticLayerRow, semanticLayerRowB],
  });
  fetchMock.removeRoutes({ names: [DATASOURCE_ROUTE] });
  let releaseFirstLookup: () => void = () => {};
  const firstLookupGate = new Promise<void>(resolve => {
    releaseFirstLookup = resolve;
  });
  fetchMock.get(
    DATASOURCE_ROUTE,
    async ({ url }) => {
      // The layer uuid rides in the rison-encoded `q` filter and its
      // characters survive URL encoding, so a substring check is enough to
      // tell the two lookups apart.
      if (url.includes(SL_UUID)) {
        await firstLookupGate;
        return { result: [dependentView(1, 'stale_view')], count: 1 };
      }
      return { result: [dependentView(2, 'fresh_view')], count: 1 };
    },
    { name: DATASOURCE_ROUTE },
  );
  renderDatabaseList();

  const deleteButtons = await screen.findAllByTestId('Delete');
  expect(deleteButtons).toHaveLength(2);

  // fireEvent, not userEvent: userEvent's hover step re-renders the row
  // (tooltip) and detaches the pressed node mid-sequence when the table has
  // multiple rows, so its click never reaches the handler.
  fireEvent.click(deleteButtons[0]);
  await waitFor(() => {
    expect(screen.getAllByTestId('Delete')[0]).toHaveAttribute(
      'aria-disabled',
      'true',
    );
  });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

  fireEvent.click(screen.getAllByTestId('Delete')[1]);
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByText('fresh_view')).toBeInTheDocument();

  await act(async () => {
    releaseFirstLookup();
    await new Promise(resolve => {
      setTimeout(resolve, 0);
    });
  });

  expect(
    within(screen.getByRole('dialog')).getByText('fresh_view'),
  ).toBeInTheDocument();
  expect(screen.queryByText('stale_view')).not.toBeInTheDocument();
});

test('a server refusal is reported without closing the dialog', async () => {
  setupMocks({
    dependents: [],
    deleteError:
      'This semantic layer still contains 1 semantic view. Delete it before deleting the semantic layer.',
  });
  const addDangerToast = jest.fn();
  renderDatabaseList(mockUser, addDangerToast);
  const dialog = await openDeleteModal();
  await userEvent.type(
    within(dialog).getByTestId('delete-modal-input'),
    'DELETE',
  );
  await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
  await waitFor(() => {
    expect(addDangerToast).toHaveBeenCalledWith(
      'There was an issue deleting Demo Semantic Layer: This semantic layer still contains 1 semantic view. Delete it before deleting the semantic layer.',
    );
  });
  // The dialog recounts the layer's views after the refusal.
  await waitFor(() => {
    expect(fetchMock.callHistory.calls(DATASOURCE_ROUTE)).toHaveLength(2);
  });
  expect(await screen.findByRole('dialog')).toBeInTheDocument();
});

test('confirming the modal deletes an empty semantic layer', async () => {
  setupMocks({ dependents: [] });
  renderDatabaseList();

  const dialog = await openDeleteModal();

  await userEvent.type(
    within(dialog).getByTestId('delete-modal-input'),
    'DELETE',
  );
  await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(DELETE_ROUTE)).toHaveLength(1);
  });
});

test('database write does not offer edit or delete for semantic layers', async () => {
  setupMocks({ dependents: [] });
  renderDatabaseList({
    ...mockUser,
    roles: {
      Admin: [
        ['can_read', 'Database'],
        ['can_write', 'Database'],
        ['can_read', 'SemanticLayer'],
      ],
    },
  });
  await screen.findByText('Demo Semantic Layer');
  expect(screen.queryByTestId('Delete')).not.toBeInTheDocument();
  expect(screen.queryByTestId('Edit')).not.toBeInTheDocument();
});

test('layer-only writer gets layer actions without requesting Database endpoints', async () => {
  setupMocks({ dependents: [] });
  renderDatabaseList({
    ...mockUser,
    roles: {
      Admin: [
        ['can_read', 'SemanticLayer'],
        ['can_write', 'SemanticLayer'],
      ],
    },
  });
  await screen.findByTestId('Delete');
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/database/_info*'),
  ).toHaveLength(0);
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/database/?q=*'),
  ).toHaveLength(0);
});

test('export-only database reader sees the Export action column', async () => {
  const databaseRow = {
    ...semanticLayerRow,
    source_type: 'database',
    id: 42,
    database_name: 'Export database',
  };
  setupMocks({
    dependents: [],
    rows: [databaseRow],
    permissions: ['can_read', 'can_export'],
  });
  renderDatabaseList({
    ...mockUser,
    roles: {
      Admin: [
        ['can_read', 'Database'],
        ['can_export', 'Database'],
        ['can_read', 'SemanticLayer'],
      ],
    },
  });
  await screen.findByText('Export database');
  expect(await screen.findByTestId('database-export')).toBeInTheDocument();
  expect(screen.queryByTestId('database-edit')).not.toBeInTheDocument();
  expect(screen.queryByTestId('database-delete')).not.toBeInTheDocument();
});

test.each([true, false])(
  'authorized upload capability respects engine support: %s',
  async supportsUpload => {
    setupMocks({
      dependents: [],
      uploadResponse: {
        result: [
          { engine_information: { supports_file_upload: supportsUpload } },
        ],
        count: 1,
      },
    });
    renderDatabaseList({
      ...mockUser,
      roles: { Admin: [...mockUser.roles.Admin, ['can_upload', 'Database']] },
    });
    await screen.findByText('Demo Semantic Layer');
    if (supportsUpload) {
      await userEvent.click(await screen.findByText('Upload file to database'));
      expect(
        await screen.findByRole('menuitem', { name: 'Upload CSV' }),
      ).not.toHaveAttribute('aria-disabled', 'true');
      expect(
        screen.getByRole('menuitem', { name: 'Upload SQLite' }),
      ).not.toHaveAttribute('aria-disabled', 'true');
    } else {
      expect(
        screen.queryByText('Upload file to database'),
      ).not.toBeInTheDocument();
    }
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/database/?q=*'),
    ).toHaveLength(1);
  },
);

test('failed authorized upload lookup leaves uploads disabled', async () => {
  setupMocks({ dependents: [], uploadResponse: 403 });
  renderDatabaseList({
    ...mockUser,
    roles: { Admin: [...mockUser.roles.Admin, ['can_upload', 'Database']] },
  });
  await screen.findByText('Demo Semantic Layer');
  expect(screen.queryByText('Upload file to database')).not.toBeInTheDocument();
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/database/?q=*'),
  ).toHaveLength(1);
});

test('a layer created after Cancel refreshes the Connections list', async () => {
  setupMocks({ dependents: [], rows: [] });
  fetchMock.get('glob:*/api/v1/semantic_layer/types', {
    result: [{ id: 'example', name: 'Example provider' }],
  });
  fetchMock.post('glob:*/api/v1/semantic_layer/schema/configuration', {
    result: { type: 'object', properties: {} },
  });
  let finishCreate!: (value: { result: { uuid: string } }) => void;
  fetchMock.post(
    'glob:*/api/v1/semantic_layer/',
    () =>
      new Promise(resolve => {
        finishCreate = resolve;
      }),
  );
  renderDatabaseList();
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length,
    ).toBeGreaterThan(0),
  );
  const initialLoads = fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length;

  await userEvent.click(screen.getByTestId('btn-create-new'));
  await userEvent.click(
    await screen.findByRole('menuitem', { name: 'Semantic Layer' }),
  );
  const typePicker = await screen.findByRole('combobox', {
    name: 'Semantic layer type',
  });
  await waitFor(() => expect(typePicker).toBeEnabled());
  fireEvent.mouseDown(typePicker);
  await userEvent.click(
    await screen.findByText('Example provider', {
      selector: '.ant-select-item-option-content',
    }),
  );
  await userEvent.click(screen.getByRole('button', { name: 'Add' }));
  const create = await screen.findByRole('button', { name: 'Create' });
  await waitFor(() => expect(create).toBeEnabled());
  await userEvent.click(create);
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/semantic_layer/'),
    ).toHaveLength(1),
  );
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length,
    ).toBeGreaterThan(initialLoads),
  );
  const loadsBeforeCreate =
    fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length;

  await act(async () => finishCreate({ result: { uuid: 'new-layer' } }));
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length,
    ).toBeGreaterThan(loadsBeforeCreate),
  );
});

test('a layer updated after Cancel refreshes the Connections list again', async () => {
  setupMocks({ dependents: [] });
  fetchMock.get('glob:*/api/v1/semantic_layer/types', {
    result: [{ id: 'demo', name: 'Demo provider' }],
  });
  fetchMock.get(`glob:*/api/v1/semantic_layer/${SL_UUID}`, {
    result: {
      name: semanticLayerRow.database_name,
      type: 'demo',
      configuration: {},
    },
  });
  fetchMock.post('glob:*/api/v1/semantic_layer/schema/configuration', {
    result: { type: 'object', properties: {} },
  });
  let finishUpdate!: (value: { result: object }) => void;
  const updateRoute = `glob:*/api/v1/semantic_layer/${SL_UUID}`;
  fetchMock.put(
    updateRoute,
    () =>
      new Promise(resolve => {
        finishUpdate = resolve;
      }),
  );

  renderDatabaseList();
  await screen.findByText(semanticLayerRow.database_name);
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length,
    ).toBeGreaterThan(0),
  );
  await userEvent.click(await screen.findByTestId('Edit'));
  const name = await screen.findByPlaceholderText('Name of the semantic layer');
  await userEvent.clear(name);
  await userEvent.type(name, 'Updated Semantic Layer');
  const save = screen.getByRole('button', { name: 'Save' });
  await waitFor(() => expect(save).toBeEnabled());
  await userEvent.click(save);
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(updateRoute, { method: 'PUT' }),
    ).toHaveLength(1),
  );

  const loadsBeforeCancel =
    fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length;
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length,
    ).toBeGreaterThan(loadsBeforeCancel),
  );
  const loadsAfterCancel =
    fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length;

  await act(async () => finishUpdate({ result: {} }));
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls(CONNECTIONS_ROUTE).length,
    ).toBeGreaterThan(loadsAfterCancel),
  );
});
