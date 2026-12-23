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
import { render, screen, waitFor, within } from 'spec/helpers/testing-library';
import userEvent from '@testing-library/user-event';
import { GroupListAddModal, GroupListEditModal } from './GroupListModal';
import { fetchUserOptions, toUserSelectOption, updateGroup } from './utils';

jest.mock('./utils', () => ({
  ...jest.requireActual('./utils'),
  fetchUserOptions: jest.fn(),
  updateGroup: jest.fn(),
}));

const mockToasts = { addDangerToast: jest.fn(), addSuccessToast: jest.fn() };
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (Component: unknown) => Component,
  useToasts: () => mockToasts,
}));

const props = {
  show: true,
  onHide: jest.fn(),
  onSave: jest.fn(),
  roles: [],
};

test('Users picker shows a user matched by email with the email under their name', async () => {
  // The server matches email, but the option label is the display name, so
  // the picker has to re-filter on the option's plain-text name and email
  // props and show the email, or the match is hidden or unexplained.
  jest
    .mocked(fetchUserOptions)
    .mockImplementation(async (filterValue: string) =>
      filterValue === 'jane@example.com'
        ? {
            data: [
              toUserSelectOption({
                id: 7,
                username: 'jsmith',
                first_name: 'Jane',
                last_name: 'Smith',
                email: 'jane@example.com',
              }),
            ],
            totalCount: 1,
          }
        : // totalCount must exceed the empty initial page here, otherwise
          // AsyncSelect marks allValuesLoaded and short-circuits every
          // later fetch, including the search request this test depends on.
          { data: [], totalCount: 1 },
    );

  render(<GroupListAddModal {...props} />);
  const combobox = screen.getByRole('combobox', { name: /users/i });
  await userEvent.click(combobox);
  await userEvent.type(combobox, 'jane@example.com', { delay: 10 });

  await waitFor(() =>
    expect(fetchUserOptions).toHaveBeenCalledWith(
      'jane@example.com',
      expect.anything(),
      expect.anything(),
      expect.anything(),
    ),
  );
  const dropdown = within(document.querySelector('.ant-select-dropdown-list')!);
  expect(await dropdown.findByText('Jane Smith')).toBeInTheDocument();
  expect(dropdown.getByText('jane@example.com')).toBeInTheDocument();
});

test('Users picker shows a user matched by username even though neither line shows it', async () => {
  // The server matches username, but the option shows only the display name
  // and email. The client-side re-filter must also check the username prop,
  // or a user found by an opaque SSO username is hidden.
  jest
    .mocked(fetchUserOptions)
    .mockImplementation(async (filterValue: string) =>
      filterValue === '00f09b2e'
        ? {
            data: [
              toUserSelectOption({
                id: 8,
                username: '00f09b2e-f4fb-48a3-80fc-53ccd9528021',
                first_name: 'Bob',
                last_name: 'Jones',
                email: 'bob.jones@corp.example.org',
              }),
            ],
            totalCount: 1,
          }
        : { data: [], totalCount: 1 },
    );

  render(<GroupListAddModal {...props} />);
  const combobox = screen.getByRole('combobox', { name: /users/i });
  await userEvent.click(combobox);
  await userEvent.type(combobox, '00f09b2e', { delay: 10 });

  await waitFor(() =>
    expect(fetchUserOptions).toHaveBeenCalledWith(
      '00f09b2e',
      expect.anything(),
      expect.anything(),
      expect.anything(),
    ),
  );
  const dropdown = within(document.querySelector('.ant-select-dropdown-list')!);
  expect(await dropdown.findByText('Bob Jones')).toBeInTheDocument();
  expect(dropdown.getByText('bob.jones@corp.example.org')).toBeInTheDocument();
  expect(dropdown.queryByText(/00f09b2e/)).not.toBeInTheDocument();
});

test('Users picker orders users by display name rather than by id', async () => {
  // Ids 1, 2, 3 are Zoe, Amy, Max. AsyncSelect's default comparator ranks only
  // string labels and falls back to the option value, so without
  // userOptionSortComparator the React-element labels render in id order.
  jest.mocked(fetchUserOptions).mockResolvedValue({
    data: [
      toUserSelectOption({ id: 1, username: 'zoe', first_name: 'Zoe' }),
      toUserSelectOption({ id: 2, username: 'amy', first_name: 'Amy' }),
      toUserSelectOption({ id: 3, username: 'max', first_name: 'Max' }),
    ],
    totalCount: 3,
  });

  render(<GroupListAddModal {...props} />);
  const combobox = screen.getByRole('combobox', { name: /users/i });
  await userEvent.click(combobox);

  const optionTitles = () =>
    Array.from(
      document.querySelectorAll('.ant-select-dropdown .ant-select-item-option'),
    ).map(option => option.getAttribute('title'));
  await waitFor(() => expect(optionTitles()).toHaveLength(3));
  expect(optionTitles()).toEqual(['Amy', 'Max', 'Zoe']);
});

test('Users picker options are announced by name rather than by user id', async () => {
  // The virtualized option list derives an aria-label only from a string
  // label, so a React-element label would leave the numeric id as the name.
  jest.mocked(fetchUserOptions).mockResolvedValue({
    data: [toUserSelectOption({ id: 42, username: 'amy', first_name: 'Amy' })],
    totalCount: 1,
  });

  render(<GroupListAddModal {...props} />);
  const combobox = screen.getByRole('combobox', { name: /users/i });
  await userEvent.click(combobox);

  expect(
    await screen.findByRole('option', { name: 'Amy' }),
  ).toBeInTheDocument();
  expect(screen.queryByRole('option', { name: '42' })).not.toBeInTheDocument();
});

test('Edit modal keeps a preselected user outside the first page named and searchable by email', async () => {
  // A member missing from the fetched page is rebuilt by AsyncSelect from the
  // selected value, which has to keep the full user option: the React label
  // gives the virtualized list no accessible name of its own, and the email
  // search relies on its filter props.
  jest.mocked(fetchUserOptions).mockResolvedValue({
    data: [toUserSelectOption({ id: 1, username: 'zoe', first_name: 'Zoe' })],
    totalCount: 50,
  });
  const group = {
    id: 9,
    name: 'analysts',
    label: 'Analysts',
    description: '',
    roles: [],
    users: [
      {
        id: 42,
        username: 'amy',
        first_name: 'Amy',
        last_name: '',
        email: 'aadams@example.com',
      },
    ],
  };

  render(<GroupListEditModal {...props} group={group} />);
  const combobox = screen.getByRole('combobox', { name: /users/i });
  await userEvent.click(combobox);

  expect(
    await screen.findByRole('option', { name: 'Amy' }),
  ).toBeInTheDocument();
  expect(screen.queryByRole('option', { name: '42' })).not.toBeInTheDocument();

  await userEvent.type(combobox, 'aadams@', { delay: 10 });
  await waitFor(() =>
    expect(
      screen.queryByRole('option', { name: 'Zoe' }),
    ).not.toBeInTheDocument(),
  );
  expect(screen.getByRole('option', { name: 'Amy' })).toBeInTheDocument();
});

const savedGroup = {
  id: 9,
  name: 'analysts',
  label: 'Analysts',
  description: '',
  roles: [],
  users: [],
};

const saveWithANewLabel = async () => {
  // Save stays disabled until a field changes.
  await userEvent.type(
    screen.getByPlaceholderText("Enter the group's label"),
    ' team',
  );
  await waitFor(() =>
    expect(screen.getByTestId('form-modal-save-button')).toBeEnabled(),
  );
  await userEvent.click(screen.getByTestId('form-modal-save-button'));
};

test('Edit modal shows the reason the server gave for refusing the save', async () => {
  const refusal =
    'Superset needs at least one active administrator, and this change would leave none.';
  jest.mocked(fetchUserOptions).mockResolvedValue({ data: [], totalCount: 0 });
  jest
    .mocked(updateGroup)
    .mockRejectedValueOnce(
      new Response(JSON.stringify({ message: refusal }), { status: 422 }),
    );

  render(<GroupListEditModal {...props} group={savedGroup} />);
  await saveWithANewLabel();

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(refusal),
  );
});

test('Edit modal keeps its own message for a database error', async () => {
  jest.mocked(fetchUserOptions).mockResolvedValue({ data: [], totalCount: 0 });
  jest.mocked(updateGroup).mockRejectedValueOnce(
    new Response(
      JSON.stringify({
        message:
          'duplicate key value violates unique constraint "ab_group_name_key"',
      }),
      { status: 422 },
    ),
  );

  render(<GroupListEditModal {...props} group={savedGroup} />);
  await saveWithANewLabel();

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      'This name is already taken. Please choose another one.',
    ),
  );
});
