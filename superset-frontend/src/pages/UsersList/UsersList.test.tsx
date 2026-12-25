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
  selectPillOption,
} from 'spec/helpers/testing-library';
import { MemoryRouter } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import getBootstrapData from 'src/utils/getBootstrapData';
import UsersList from './index';

const mockStore = createMockStore([thunk]);
const store = mockStore({});

const rolesEndpoint = 'glob:*/security/roles/?*';
const usersEndpoint = 'glob:*/security/users/?*';
const groupsEndpoint = 'glob:*/security/groups/*';
const adminPasswordResetEndpoint = 'glob:*/security/password_recovery/admin/*';

const mockRoles = Array.from({ length: 3 }, (_, i) => ({
  id: i,
  name: `role ${i}`,
  user_ids: [i, i + 1],
  permission_ids: [i, i + 1, i + 2],
}));

const mockUsers = Array.from({ length: 5 }, (_, i) => ({
  active: true,
  changed_by: { id: 1 },
  changed_on: new Date(2025, 2, 25, 11, 4, 32 + i).toISOString(),
  created_by: { id: 1 },
  created_on: new Date(2025, 2, 25, 11, 4, 32 + i).toISOString(),
  email: `user${i}@example.com`,
  fail_login_count: null,
  first_name: `User${i}`,
  id: i + 1,
  last_login: null,
  last_name: `Test${i}`,
  login_count: null,
  roles: [{ id: i % 3, name: `role ${i % 3}` }],
  username: `user${i}`,
}));

const usersResponse = {
  ids: [2, 0, 1, 3, 4],
  result: mockUsers,
  count: 5,
};

fetchMock.get(usersEndpoint, usersResponse, { name: usersEndpoint });

fetchMock.get(rolesEndpoint, {
  ids: [2, 0, 1],
  result: mockRoles,
  count: 3,
});

fetchMock.get(groupsEndpoint, { result: [] });

const mockAdminResetResponse = (response: object) => {
  fetchMock.removeRoute('admin-password-reset');
  fetchMock.post(adminPasswordResetEndpoint, response, {
    name: 'admin-password-reset',
  });
};

mockAdminResetResponse({
  message: 'A password reset link has been sent to the user.',
});
const mockToasts = {
  addDangerToast: jest.fn(),
  addSuccessToast: jest.fn(),
  addInfoToast: jest.fn(),
  addWarningToast: jest.fn(),
};
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  ...jest.requireActual('src/components/MessageToasts/withToasts'),
  useToasts: () => mockToasts,
}));

jest.mock('src/dashboard/util/permissionUtils', () => ({
  ...jest.requireActual('src/dashboard/util/permissionUtils'),
  isUserAdmin: jest.fn(() => true),
}));

// Password recovery off by default; tests that cover the reset action
// switch it on with mockGetBootstrapData.
const mockBootstrapData = {
  common: {
    conf: {
      AUTH_TYPE: 1,
      PASSWORD_RECOVERY_ENABLED: false,
    },
    feature_flags: {},
  },
};

jest.mock('src/utils/getBootstrapData', () => ({
  __esModule: true,
  // The default is inlined: the factory runs when the module is first
  // required, which happens while this file's imports are evaluated, before
  // any const declared below is initialized.
  default: jest.fn(() => ({
    common: {
      conf: {
        AUTH_TYPE: 1,
        PASSWORD_RECOVERY_ENABLED: false,
      },
      feature_flags: {},
    },
  })),
}));

const mockGetBootstrapData = getBootstrapData as jest.Mock;

const enablePasswordRecovery = () => {
  mockGetBootstrapData.mockReturnValue({
    common: {
      conf: {
        AUTH_TYPE: 1,
        PASSWORD_RECOVERY_ENABLED: true,
      },
      feature_flags: {},
    },
  });
};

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

async function renderAndWait(initialEntries?: string[]) {
  const mounted = act(async () => {
    const mockedProps = {};
    render(
      <MemoryRouter initialEntries={initialEntries}>
        <QueryParamProvider adapter={ReactRouter5Adapter}>
          <UsersList user={mockUser} {...mockedProps} />
        </QueryParamProvider>
      </MemoryRouter>,
      { useRedux: true, store },
    );
  });
  return mounted;
}

type UsersQuery = {
  page: number;
  filters?: { col: string; opr: string; value: unknown }[];
};

function latestUsersQuery(): UsersQuery {
  const calls = fetchMock.callHistory.calls(usersEndpoint);
  const { url } = calls[calls.length - 1];
  return rison.decode(new URL(url).searchParams.get('q')!) as UsersQuery;
}

const searchSmith = { col: 'username', opr: 'user_all_text', value: 'smith' };

beforeEach(() => {
  fetchMock.clearHistory();
  store.clearActions();
  Object.values(mockToasts).forEach(mock => mock.mockClear());
  mockGetBootstrapData.mockReturnValue(mockBootstrapData);
  mockAdminResetResponse({
    message: 'A password reset link has been sent to the user.',
  });
});

async function bulkDeleteFirstTwoUsers() {
  fireEvent.click(screen.getByRole('button', { name: 'Bulk select' }));
  await screen.findByTestId('bulk-select-controls');
  const table = screen.getByRole('table');
  const rowCheckboxes = within(table).getAllByRole('checkbox');
  // The first checkbox selects every row; pick the first two users only.
  fireEvent.click(rowCheckboxes[1]);
  fireEvent.click(rowCheckboxes[2]);
  fireEvent.click(await screen.findByTestId('bulk-select-action'));
  await userEvent.type(screen.getByTestId('delete-modal-input'), 'DELETE');
  fireEvent.click(
    within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }),
  );
}

function listIsLoading() {
  return screen.queryAllByTestId('loading-indicator').length > 0;
}

afterEach(() => {
  fetchMock.removeRoutes({ names: ['delete-user-1', 'delete-user-2'] });
});

test('renders', async () => {
  await renderAndWait();
  expect(await screen.findByText('List Users')).toBeInTheDocument();
});

test('fetches users on load', async () => {
  await renderAndWait();
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(usersEndpoint);
    expect(calls.length).toBeGreaterThan(0);
  });
});

test('hides the reset password action when recovery is disabled', async () => {
  await renderAndWait();

  const table = screen.getByRole('table');
  expect(
    within(table).queryByTestId('user-list-reset-password-action'),
  ).not.toBeInTheDocument();
});

test('shows the reset password action when recovery is enabled', async () => {
  enablePasswordRecovery();
  await renderAndWait();

  const table = screen.getByRole('table');
  expect(
    within(table).queryAllByTestId('user-list-reset-password-action'),
  ).toHaveLength(5);
});

test('sends a reset email after confirming', async () => {
  enablePasswordRecovery();
  await renderAndWait();

  const table = screen.getByRole('table');
  const [resetAction] = within(table).queryAllByTestId(
    'user-list-reset-password-action',
  );
  fireEvent.click(resetAction);

  expect(screen.getByText('Send password reset email?')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Send email' }));

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(adminPasswordResetEndpoint),
    ).toHaveLength(1);
  });
  const lastCall = fetchMock.callHistory.lastCall(adminPasswordResetEndpoint);
  const { user_id } = JSON.parse(lastCall?.options?.body as string);
  expect([1, 2, 3, 4, 5]).toContain(user_id);
  expect(mockToasts.addSuccessToast).toHaveBeenCalledWith(
    `Password reset email sent to user${user_id - 1}@example.com`,
  );
  expect(
    screen.queryByText('Send password reset email?'),
  ).not.toBeInTheDocument();
});

test('sends only one reset email when the send button is clicked twice', async () => {
  enablePasswordRecovery();
  await renderAndWait();

  const table = screen.getByRole('table');
  const [resetAction] = within(table).queryAllByTestId(
    'user-list-reset-password-action',
  );
  fireEvent.click(resetAction);

  const sendButton = screen.getByRole('button', { name: 'Send email' });
  fireEvent.click(sendButton);
  fireEvent.click(sendButton);

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(adminPasswordResetEndpoint),
    ).toHaveLength(1);
  });
});

test('a slow reset request does not close another user dialog', async () => {
  enablePasswordRecovery();
  let finishReset: () => void = () => {};
  const resetDone = new Promise<void>(resolve => {
    finishReset = resolve;
  });
  fetchMock.removeRoute('admin-password-reset');
  fetchMock.post(
    adminPasswordResetEndpoint,
    () =>
      resetDone.then(() => ({
        message: 'A password reset link has been sent to the user.',
      })),
    { name: 'admin-password-reset' },
  );
  await renderAndWait();

  const table = screen.getByRole('table');
  const [firstAction, secondAction] = within(table).queryAllByTestId(
    'user-list-reset-password-action',
  );
  fireEvent.click(firstAction);
  const firstDialogText = screen.getByRole('dialog').textContent;
  fireEvent.click(screen.getByRole('button', { name: 'Send email' }));
  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(adminPasswordResetEndpoint),
    ).toHaveLength(1);
  });

  // Cancel still works while the request is in flight; opening the second
  // user's dialog must not inherit the first request's spinner, and its
  // completion must not close this dialog.
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  fireEvent.click(secondAction);
  expect(screen.getByText('Send password reset email?')).toBeInTheDocument();
  const secondDialogText = screen.getByRole('dialog').textContent;
  expect(secondDialogText).not.toEqual(firstDialogText);
  expect(screen.getByRole('button', { name: 'Send email' })).toBeDisabled();

  await act(async () => {
    finishReset();
  });

  expect(screen.getByText('Send password reset email?')).toBeInTheDocument();
  expect(screen.getByRole('dialog').textContent).toEqual(secondDialogText);
  await waitFor(() => {
    expect(screen.getByRole('button', { name: 'Send email' })).toBeEnabled();
  });
  expect(mockToasts.addSuccessToast).toHaveBeenCalledTimes(1);
});

test('shows an error toast when the reset request fails', async () => {
  enablePasswordRecovery();
  mockAdminResetResponse({
    status: 400,
    body: { message: 'This user account is not active.' },
  });
  await renderAndWait();

  const table = screen.getByRole('table');
  const [resetAction] = within(table).queryAllByTestId(
    'user-list-reset-password-action',
  );
  fireEvent.click(resetAction);
  fireEvent.click(screen.getByRole('button', { name: 'Send email' }));

  await waitFor(() => {
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      'This user account is not active.',
    );
  });
});

test('fetches roles on load', async () => {
  await renderAndWait();
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(rolesEndpoint);
    expect(calls.length).toBeGreaterThan(0);
  });
});

test('renders filters options', async () => {
  await renderAndWait();

  expect(screen.getAllByTestId('filters-search')).toHaveLength(1);
  expect(screen.getByRole('textbox', { name: 'Search' })).toHaveAttribute(
    'placeholder',
    'Search users',
  );

  // Select and datetime filters render as compact pill buttons
  const pills = screen.getAllByTestId('compact-filter-pill');
  const pillLabels = pills.map(p => p.textContent ?? '');
  expect(pillLabels.some(l => /roles/i.test(l))).toBe(true);
  expect(pillLabels.some(l => /is active\?/i.test(l))).toBe(true);
});

test('global search asks the server to match any user column', async () => {
  await renderAndWait();

  await userEvent.type(
    screen.getByRole('textbox', { name: 'Search' }),
    '  smith {Enter}',
  );

  await waitFor(() =>
    expect(latestUsersQuery().filters).toEqual([searchSmith]),
  );
});

test('global search and field filters are sent together and cleared independently', async () => {
  await renderAndWait();
  const search = screen.getByRole('textbox', { name: 'Search' });

  await userEvent.type(search, 'smith{Enter}');
  await selectPillOption('No', 'Is active?');
  await waitFor(() =>
    expect(latestUsersQuery().filters).toEqual([
      searchSmith,
      { col: 'active', opr: 'eq', value: false },
    ]),
  );

  await userEvent.clear(search);
  await waitFor(() =>
    expect(latestUsersQuery().filters).toEqual([
      { col: 'active', opr: 'eq', value: false },
    ]),
  );

  await userEvent.type(search, 'smith{Enter}');
  await userEvent.click(
    screen.getByRole('button', { name: /clear is active\? filter/i }),
  );
  await waitFor(() =>
    expect(latestUsersQuery().filters).toEqual([searchSmith]),
  );
  expect(search).toHaveValue('smith');
});

test('a whitespace-only search does not filter', async () => {
  await renderAndWait();

  await userEvent.type(
    screen.getByRole('textbox', { name: 'Search' }),
    '   {Enter}',
  );

  // The blank term refetches, and no request carries a filter.
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(usersEndpoint).length).toBeGreaterThan(
      1,
    ),
  );
  fetchMock.callHistory.calls(usersEndpoint).forEach(({ url }) => {
    const query = rison.decode(new URL(url).searchParams.get('q')!);
    expect(query).not.toHaveProperty('filters');
  });
});

test('searching from a later page starts over from the first page', async () => {
  // Enough users for three pages of 25.
  fetchMock.modifyRoute(usersEndpoint, {
    response: { ...usersResponse, count: 60 },
  });
  try {
    await renderAndWait(['/users/?pageIndex=2']);
    await waitFor(() => expect(latestUsersQuery().page).toBe(2));

    await userEvent.type(
      screen.getByRole('textbox', { name: 'Search' }),
      'smith{Enter}',
    );

    await waitFor(() =>
      expect(latestUsersQuery()).toEqual(
        expect.objectContaining({ page: 0, filters: [searchSmith] }),
      ),
    );
  } finally {
    fetchMock.modifyRoute(usersEndpoint, { response: usersResponse });
  }
});

test('renders correct list columns', async () => {
  await renderAndWait();

  const table = screen.getByRole('table');
  expect(table).toBeInTheDocument();

  const fnameColumn = await within(table).findByTitle('First name');
  const lnameColumn = await within(table).findByTitle('Last name');
  const usernameColumn = await within(table).findByTitle('Username');
  const emailColumn = await within(table).findByTitle('Email');
  const rolesColumn = await within(table).findByTitle('Roles');
  const actionsColumn = await within(table).findByTitle('Actions');
  const activeColumn = await within(table).findByTitle('Is active?');

  expect(fnameColumn).toBeInTheDocument();
  expect(lnameColumn).toBeInTheDocument();
  expect(usernameColumn).toBeInTheDocument();
  expect(emailColumn).toBeInTheDocument();
  expect(rolesColumn).toBeInTheDocument();
  expect(activeColumn).toBeInTheDocument();
  expect(actionsColumn).toBeInTheDocument();
});

test('opens add modal when Add User button is clicked', async () => {
  await renderAndWait();

  const addButton = screen.getByTestId('add-user-button');
  fireEvent.click(addButton);

  expect(screen.queryByTestId('Add User-modal')).toBeInTheDocument();
});

test('open edit modal when edit button is clicked', async () => {
  await renderAndWait();

  const table = screen.getByRole('table');
  expect(table).toBeInTheDocument();
  const [editAction] = within(table).queryAllByTestId('user-list-edit-action');
  expect(editAction).toBeInTheDocument();
  fireEvent.click(editAction);
  expect(screen.queryByTestId('Edit User-modal')).toBeInTheDocument();
});

test('shows why the server refused to delete a user', async () => {
  fetchMock.delete(
    'glob:*/api/v1/security/users/1',
    { status: 422, body: { message: 'You cannot delete your own account.' } },
    { name: 'delete-user' },
  );
  await renderAndWait();

  const table = screen.getByRole('table');
  fireEvent.click(within(table).getAllByTestId('role-list-delete-action')[0]);
  await userEvent.type(screen.getByTestId('delete-modal-input'), 'DELETE');
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }));

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      'There was an issue deleting user0: You cannot delete your own account.',
    ),
  );
  fetchMock.removeRoute('delete-user');
});

test('bulk delete sends one delete request at a time', async () => {
  let finishFirstDelete: () => void = () => {};
  const firstDeleteDone = new Promise<void>(resolve => {
    finishFirstDelete = resolve;
  });
  fetchMock.delete(
    'glob:*/api/v1/security/users/1',
    () => firstDeleteDone.then(() => ({ message: 'OK' })),
    { name: 'delete-user-1' },
  );
  fetchMock.delete(
    'glob:*/api/v1/security/users/2',
    { message: 'OK' },
    { name: 'delete-user-2' },
  );
  await renderAndWait();
  await bulkDeleteFirstTwoUsers();

  await waitFor(() =>
    expect(fetchMock.callHistory.calls('delete-user-1')).toHaveLength(1),
  );
  expect(fetchMock.callHistory.calls('delete-user-2')).toHaveLength(0);
  // The list shows it's busy while the deletes are still going out.
  expect(listIsLoading()).toBe(true);

  finishFirstDelete();
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('delete-user-2')).toHaveLength(1),
  );
  await waitFor(() => expect(listIsLoading()).toBe(false));
});

test('bulk delete keeps going after a delete fails', async () => {
  fetchMock.delete(
    'glob:*/api/v1/security/users/1',
    { status: 422, body: { message: 'You cannot delete your own account.' } },
    { name: 'delete-user-1' },
  );
  fetchMock.delete(
    'glob:*/api/v1/security/users/2',
    { message: 'OK' },
    { name: 'delete-user-2' },
  );
  await renderAndWait();
  await bulkDeleteFirstTwoUsers();

  await waitFor(() =>
    expect(mockToasts.addSuccessToast).toHaveBeenCalledWith(
      'Deleted users: user1',
    ),
  );
  expect(fetchMock.callHistory.calls('delete-user-2')).toHaveLength(1);
  expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
    'There was an issue deleting user0: You cannot delete your own account.',
  );
});

test('bulk delete keeps going when a failed response body cannot be read', async () => {
  // The connection drops after the 500's headers arrive, so reading the
  // body fails.
  fetchMock.delete(
    'glob:*/api/v1/security/users/1',
    () =>
      new Response(
        new ReadableStream({
          start(controller) {
            controller.error(new TypeError('terminated'));
          },
        }),
        { status: 500, statusText: 'INTERNAL SERVER ERROR' },
      ),
    { name: 'delete-user-1' },
  );
  fetchMock.delete(
    'glob:*/api/v1/security/users/2',
    { message: 'OK' },
    { name: 'delete-user-2' },
  );
  await renderAndWait();
  await bulkDeleteFirstTwoUsers();

  await waitFor(() =>
    expect(fetchMock.callHistory.calls('delete-user-2')).toHaveLength(1),
  );
  await waitFor(() =>
    expect(mockToasts.addSuccessToast).toHaveBeenCalledWith(
      'Deleted users: user1',
    ),
  );
  expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
    'There was an issue deleting user0: Server error',
  );
});
