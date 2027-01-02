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
} from 'spec/helpers/testing-library';
import { MemoryRouter } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import GroupsList from './index';

const mockStore = createMockStore([thunk]);
const store = mockStore({});

const mockUser = {
  userId: 1,
  firstName: 'Admin',
  lastName: 'User',
  roles: [{ id: 1, name: 'Admin' }],
};

const rolesEndpoint = 'glob:*/security/roles/?*';
const usersEndpoint = 'glob:*/security/users/?*';
const groupsEndpoint = 'glob:*/security/groups/*';

const mockRoles = Array.from({ length: 3 }, (_, i) => ({
  id: i,
  name: `role ${i}`,
}));

const mockUsers = Array.from({ length: 3 }, (_, i) => ({
  id: i,
  username: `user${i}`,
}));

fetchMock.get(usersEndpoint, {
  result: mockUsers,
  count: 3,
});

fetchMock.get(rolesEndpoint, {
  result: mockRoles,
  count: 3,
});

fetchMock.get(groupsEndpoint, { result: [] }, { name: groupsEndpoint });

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
  isUserAdmin: () => true,
}));

const renderComponent = async () => {
  await act(async () => {
    render(
      <MemoryRouter>
        <QueryParamProvider adapter={ReactRouter5Adapter}>
          <GroupsList user={mockUser} />
        </QueryParamProvider>
      </MemoryRouter>,
      { useRedux: true, store },
    );
  });
};

beforeEach(() => {
  fetchMock.clearHistory();
});

test('renders the page', async () => {
  await renderComponent();
  expect(await screen.findByText('List Groups')).toBeInTheDocument();
});

test('fetches roles on load', async () => {
  await renderComponent();
  await waitFor(() => {
    expect(fetchMock.callHistory.calls(rolesEndpoint).length).toBeGreaterThan(
      0,
    );
  });
});

test('renders add group button and triggers modal', async () => {
  await renderComponent();
  const addButton = screen.getByTestId('add-group-button');
  fireEvent.click(addButton);
  expect(await screen.findByTestId('Add Group-modal')).toBeInTheDocument();
});

test('renders actions column for admin', async () => {
  await renderComponent();
  expect(screen.getAllByText('Actions')[0]).toBeInTheDocument();
});

test('renders the filters correctly', async () => {
  await renderComponent();

  expect(screen.getAllByTestId('filters-search')).toHaveLength(1);
  expect(screen.getByRole('textbox', { name: 'Search' })).toHaveAttribute(
    'placeholder',
    'Search groups',
  );

  // Select filters render as compact pill buttons
  const pills = screen.getAllByTestId('compact-filter-pill');
  const pillLabels = pills.map(p => p.textContent ?? '');
  expect(pillLabels.some(l => /roles/i.test(l))).toBe(true);
  expect(pillLabels.some(l => /users/i.test(l))).toBe(true);
});

test('global search asks the server to match name, label or description', async () => {
  await renderComponent();

  await userEvent.type(
    screen.getByRole('textbox', { name: 'Search' }),
    'finance{Enter}',
  );

  await waitFor(() => {
    const listCalls = fetchMock.callHistory
      .calls(groupsEndpoint)
      .filter(({ url }) => url.includes('/security/groups/?q='));
    const { url } = listCalls[listCalls.length - 1];
    expect(rison.decode(new URL(url).searchParams.get('q')!)).toMatchObject({
      filters: [{ col: 'name', opr: 'group_all_text', value: 'finance' }],
    });
  });
});

test('renders correct columns in the table', async () => {
  await renderComponent();
  const table = screen.getByRole('table');

  expect(await within(table).findByTitle('Name')).toBeInTheDocument();
  expect(await within(table).findByTitle('Label')).toBeInTheDocument();
  expect(await within(table).findByTitle('Roles')).toBeInTheDocument();
});

test('opens add group modal on button click', async () => {
  await renderComponent();
  const addButton = screen.getByTestId('add-group-button');
  fireEvent.click(addButton);

  expect(await screen.findByTestId('Add Group-modal')).toBeInTheDocument();
});

test('opens edit modal on edit button click', async () => {
  fetchMock.removeRoute(groupsEndpoint);
  fetchMock.get('glob:*/security/groups/?*', {
    result: [
      {
        id: 1,
        name: 'Editors',
        label: 'editors',
        description: 'Group for editors',
        roles: mockRoles,
        users: mockUsers,
      },
    ],
    count: 1,
  });

  await renderComponent();

  const editButtons = await screen.findAllByTestId('group-list-edit-action');
  fireEvent.click(editButtons[0]);

  expect(await screen.findByTestId('Edit Group-modal')).toBeInTheDocument();
});

test('shows why the server refused to delete a group', async () => {
  const refusal =
    'Superset needs at least one active administrator, and this change would leave none.';
  fetchMock.removeRoutes();
  fetchMock.get('glob:*/security/groups/?*', {
    result: [
      {
        id: 1,
        name: 'Editors',
        label: 'editors',
        description: 'Group for editors',
        roles: mockRoles,
        users: mockUsers,
      },
    ],
    count: 1,
  });
  fetchMock.delete('glob:*/api/v1/security/groups/1', {
    status: 422,
    body: { message: refusal },
  });

  await renderComponent();

  const deleteButtons = await screen.findAllByTestId(
    'group-list-delete-action',
  );
  fireEvent.click(deleteButtons[0]);
  await userEvent.type(screen.getByTestId('delete-modal-input'), 'DELETE');
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }));

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      `There was an issue deleting Editors: ${refusal}`,
    ),
  );
});
