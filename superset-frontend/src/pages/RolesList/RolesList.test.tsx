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
import userEvent from '@testing-library/user-event';
import createMockStore from 'redux-mock-store';
import thunk from 'redux-thunk';
import {
  render,
  screen,
  fireEvent,
  waitFor,
  act,
  within,
} from 'spec/helpers/testing-library';
import { MemoryRouter } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import RolesList from './index';

// Render the page itself so the toast callbacks the tests pass are used.
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (Component: any) => Component,
  useToasts: () => ({ addDangerToast: jest.fn(), addSuccessToast: jest.fn() }),
}));

const mockStore = createMockStore([thunk]);
const store = mockStore({});

const rolesEndpoint = 'glob:*/security/roles/search/?*';
const roleEndpoint = 'glob:*/api/v1/security/roles/*';
const exportEndpoint = 'glob:*/api/v1/security/roles/export*';
const permissionsEndpoint = 'glob:*/api/v1/security/permissions-resources/?*';
const groupsEndpoint = 'glob:*/api/v1/security/groups/?*';
const usersEndpoint = 'glob:*/api/v1/security/users/?*';

const mockRoles = Array.from({ length: 3 }, (_, i) => ({
  id: i,
  name: `role ${i}`,
  user_ids: [i, i + 1],
  permission_ids: [i, i + 1, i + 2],
  group_ids: [i, i + 10],
}));

const mockExportedRoles = [
  {
    name: 'role 0',
    permissions: [
      { permission: { name: 'can_read' }, view_menu: { name: 'Dashboard' } },
    ],
  },
];

const mockUsers = Array.from({ length: 5 }, (_, i) => ({
  id: i,
  username: `user_${i}`,
  first_name: `User`,
  last_name: `${i}`,
  roles: [
    {
      id: 1,
    },
  ],
}));

const mockUser = {
  userId: 1,
  firstName: 'Admin',
  lastName: 'User',
  roles: [
    {
      id: 1,
      name: 'Admin',
    },
  ],
};

// The page is exported wrapped in withToasts, which would replace the toast
// props a test passes in.
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (Component: unknown) => Component,
  useToasts: () => ({ addDangerToast: jest.fn(), addSuccessToast: jest.fn() }),
}));

jest.mock('src/dashboard/util/permissionUtils', () => ({
  ...jest.requireActual('src/dashboard/util/permissionUtils'),
  isUserAdmin: jest.fn(() => true),
}));

fetchMock.get(rolesEndpoint, {
  ids: [2, 0, 1],
  result: mockRoles,
  count: 3,
});
fetchMock.get(exportEndpoint, {
  result: mockExportedRoles,
});

fetchMock.get(usersEndpoint, {
  count: mockUsers.length,
  result: mockUsers,
});
fetchMock.get(permissionsEndpoint, {
  count: 0,
  result: [],
});
fetchMock.get(groupsEndpoint, {
  count: 0,
  result: [],
});

fetchMock.delete(roleEndpoint, {}, { name: 'delete-role' });
fetchMock.put(roleEndpoint, {});

async function renderAndWait(
  addSuccessToast: (message: string) => void = () => {},
) {
  const mounted = act(async () => {
    const mockedProps = {};
    render(
      <MemoryRouter>
        <QueryParamProvider adapter={ReactRouter5Adapter}>
          <RolesList
            user={mockUser}
            addDangerToast={() => {}}
            addSuccessToast={addSuccessToast}
            {...mockedProps}
          />
        </QueryParamProvider>
      </MemoryRouter>,
      { useRedux: true, store },
    );
  });
  return mounted;
}
beforeEach(() => {
  fetchMock.clearHistory();
});

afterEach(() => {
  jest.restoreAllMocks();
});

test('renders', async () => {
  await renderAndWait();
  expect(await screen.findByText('List Roles')).toBeInTheDocument();
});

test('fetches roles on load', async () => {
  await renderAndWait();
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(rolesEndpoint);
    expect(calls.length).toBeGreaterThan(0);
  });
});

test('does not fetch permissions or groups on load', async () => {
  await renderAndWait();
  await waitFor(() => {
    const permissionCalls = fetchMock.callHistory.calls(permissionsEndpoint);
    const groupCalls = fetchMock.callHistory.calls(groupsEndpoint);
    expect(permissionCalls.length).toBe(0);
    expect(groupCalls.length).toBe(0);
  });
});

test('renders filters options', async () => {
  await renderAndWait();

  // Compact filter UI: one search input for "Name" and 3 select pills
  // (Users, Permissions, Groups).
  expect(screen.getByTestId('filters-search')).toBeInTheDocument();
  const selectContainers = screen.getAllByTestId('select-filter-container');
  expect(selectContainers).toHaveLength(3);
});

test('renders correct list columns', async () => {
  await renderAndWait();

  const table = screen.getByRole('table');
  expect(table).toBeInTheDocument();

  const nameColumn = await within(table).findByTitle('Name');
  const actionsColumn = await within(table).findByTitle('Actions');

  expect(nameColumn).toBeInTheDocument();
  expect(actionsColumn).toBeInTheDocument();
});

test('opens add modal when Add Role button is clicked', async () => {
  await renderAndWait();

  const addButton = screen.getByTestId('add-role-button');
  fireEvent.click(addButton);

  expect(screen.queryByTestId('Add Role-modal')).toBeInTheDocument();
});

test('open duplicate modal when duplicate button is clicked', async () => {
  await renderAndWait();

  const table = screen.getByRole('table');
  expect(table).toBeInTheDocument();
  const [duplicateAction] = within(table).queryAllByTestId(
    'role-list-duplicate-action',
  );
  expect(duplicateAction).toBeInTheDocument();
  fireEvent.click(duplicateAction);
  expect(
    screen.queryByTestId('Duplicate role role 0-modal'),
  ).toBeInTheDocument();
});

test('open edit modal when edit button is clicked', async () => {
  await renderAndWait();

  const table = screen.getByRole('table');
  expect(table).toBeInTheDocument();
  const [editAction] = within(table).queryAllByTestId('role-list-edit-action');
  expect(editAction).toBeInTheDocument();
  fireEvent.click(editAction);
  expect(screen.queryByTestId('Edit Role-modal')).toBeInTheDocument();
});

test('shows why the server refused to delete a role', async () => {
  const refusal =
    'Superset needs at least one active administrator, and this change would leave none.';
  fetchMock.removeRoutes({ names: ['delete-role'] });
  fetchMock.delete(
    roleEndpoint,
    { status: 422, body: { message: refusal } },
    { name: 'delete-role' },
  );
  const addDangerToast = jest.fn();
  await act(async () => {
    render(
      <MemoryRouter>
        <QueryParamProvider adapter={ReactRouter5Adapter}>
          <RolesList
            user={mockUser}
            addDangerToast={addDangerToast}
            addSuccessToast={() => {}}
          />
        </QueryParamProvider>
      </MemoryRouter>,
      { useRedux: true, store },
    );
  });

  const table = screen.getByRole('table');
  fireEvent.click(within(table).getAllByTestId('role-list-delete-action')[0]);
  await userEvent.type(screen.getByTestId('delete-modal-input'), 'DELETE');
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }));

  await waitFor(() =>
    expect(addDangerToast).toHaveBeenCalledWith(
      `There was an issue deleting role 0: ${refusal}`,
    ),
  );
  fetchMock.removeRoutes({ names: ['delete-role'] });
  fetchMock.delete(roleEndpoint, {}, { name: 'delete-role' });
});

test('opens the import modal when the import button is clicked', async () => {
  await renderAndWait();

  fireEvent.click(screen.getByTestId('import-roles-button'));

  expect(await screen.findByText('Import roles')).toBeInTheDocument();
});

test('exports only the selected roles', async () => {
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;
  Object.assign(URL, {
    createObjectURL: jest.fn(() => 'blob:roles'),
    revokeObjectURL: jest.fn(),
  });
  const clickSpy = jest
    .spyOn(HTMLAnchorElement.prototype, 'click')
    .mockImplementation(() => {});

  try {
    await renderAndWait();
    fireEvent.click(screen.getByText('Bulk select'));

    const checkboxes = await screen.findAllByRole('checkbox');
    // The first checkbox is the header "select all" toggle.
    fireEvent.click(checkboxes[1]);
    fireEvent.click(checkboxes[2]);

    fireEvent.click(await screen.findByRole('button', { name: 'Export' }));

    await waitFor(() => {
      const [call] = fetchMock.callHistory.calls(exportEndpoint);
      expect(call).toBeDefined();
      const ids = new URL(call.url).searchParams.get('ids');
      expect(ids).not.toBeNull();
      expect(new Set(ids?.split(','))).toEqual(new Set(['0', '1']));
    });
  } finally {
    Object.assign(URL, {
      createObjectURL: originalCreateObjectURL,
      revokeObjectURL: originalRevokeObjectURL,
    });
    clickSpy.mockRestore();
  }
});

const readBlobText = (blob: Blob) =>
  new Promise<string>(resolve => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as string);
    reader.readAsText(blob);
  });

test('exports all roles when the export all button is clicked', async () => {
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;
  const createObjectURL = jest.fn((_blob: Blob) => 'blob:roles');
  const revokeObjectURL = jest.fn();
  Object.assign(URL, { createObjectURL, revokeObjectURL });
  const clickSpy = jest
    .spyOn(HTMLAnchorElement.prototype, 'click')
    .mockImplementation(() => {});
  const addSuccessToast = jest.fn();

  try {
    await renderAndWait(addSuccessToast);
    fireEvent.click(screen.getByTestId('export-all-roles-button'));

    await waitFor(() => {
      expect(fetchMock.callHistory.calls(exportEndpoint)).toHaveLength(1);
      expect(createObjectURL).toHaveBeenCalled();
      expect(revokeObjectURL).toHaveBeenCalled();
      expect(addSuccessToast).toHaveBeenCalledWith('Exported 1 role(s)');
    });

    // The exported file must be the bare roles array, not the API envelope.
    const [[blob]] = createObjectURL.mock.calls;
    expect(JSON.parse(await readBlobText(blob))).toEqual(mockExportedRoles);
  } finally {
    Object.assign(URL, {
      createObjectURL: originalCreateObjectURL,
      revokeObjectURL: originalRevokeObjectURL,
    });
    clickSpy.mockRestore();
  }
});
