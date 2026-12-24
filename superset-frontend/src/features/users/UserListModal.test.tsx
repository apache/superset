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
  fireEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import type { UserObject } from 'src/pages/UsersList/types';
import { UserListAddModal, UserListEditModal } from './UserListModal';

const mockToasts = { addDangerToast: jest.fn(), addSuccessToast: jest.fn() };

jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: <T,>(Component: T) => Component,
  useToasts: () => mockToasts,
}));

const userEndpoint = 'glob:*/api/v1/security/users/7';
const user: UserObject = {
  id: 7,
  active: true,
  changed_by: null,
  changed_on: '',
  created_by: null,
  created_on: '',
  email: 'jane@example.com',
  fail_login_count: 0,
  first_name: 'Jane',
  last_name: 'Doe',
  last_login: '',
  login_count: 0,
  roles: [{ id: 1, name: 'Admin' }],
  username: 'jane',
  groups: [],
};
const props = {
  show: true,
  onHide: jest.fn(),
  onSave: jest.fn(),
  roles: [{ id: 1, name: 'Admin' }],
  groups: [],
  user,
};

const newPasswordInput = () =>
  screen.getByPlaceholderText('Enter a new password');
const confirmPasswordInput = () =>
  screen.getByPlaceholderText('Confirm the new password');
const saveButton = () => screen.getByTestId('form-modal-save-button');

const lastPutPayload = () =>
  JSON.parse(
    fetchMock.callHistory.calls(userEndpoint)[0].options?.body as string,
  );

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  jest.clearAllMocks();
});

test('edit mode offers optional new password fields', () => {
  render(<UserListEditModal {...props} />);

  expect(newPasswordInput()).toBeInTheDocument();
  expect(confirmPasswordInput()).toBeInTheDocument();
  expect(
    screen.getByText('Leave blank to keep the current password'),
  ).toBeInTheDocument();
});

test('saving without a new password leaves the password out of the payload', async () => {
  fetchMock.put(userEndpoint, { status: 200, body: {} });
  render(<UserListEditModal {...props} />);

  fireEvent.change(screen.getByPlaceholderText("Enter the user's last name"), {
    target: { value: 'Smith' },
  });
  await waitFor(() => expect(saveButton()).toBeEnabled());
  fireEvent.click(saveButton());

  await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1));
  const payload = lastPutPayload();
  expect(payload.last_name).toBe('Smith');
  expect(payload).not.toHaveProperty('password');
  expect(payload).not.toHaveProperty('confirmPassword');
});

test('saving with a confirmed new password sends it without the confirmation', async () => {
  fetchMock.put(userEndpoint, { status: 200, body: {} });
  render(<UserListEditModal {...props} />);

  fireEvent.change(newPasswordInput(), {
    target: { value: 'BrandNewPassw0rd!' },
  });
  fireEvent.change(confirmPasswordInput(), {
    target: { value: 'BrandNewPassw0rd!' },
  });
  await waitFor(() => expect(saveButton()).toBeEnabled());
  fireEvent.click(saveButton());

  await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1));
  const payload = lastPutPayload();
  expect(payload.password).toBe('BrandNewPassw0rd!');
  expect(payload).not.toHaveProperty('confirmPassword');
  expect(mockToasts.addSuccessToast).toHaveBeenCalledWith(
    'The user has been updated successfully.',
  );
});

test('a mismatched confirmation blocks saving', async () => {
  fetchMock.put(userEndpoint, { status: 200, body: {} });
  render(<UserListEditModal {...props} />);

  fireEvent.change(newPasswordInput(), {
    target: { value: 'BrandNewPassw0rd!' },
  });
  fireEvent.change(confirmPasswordInput(), {
    target: { value: 'SomethingElse1!' },
  });

  expect(
    await screen.findByText('Passwords do not match!'),
  ).toBeInTheDocument();
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(fetchMock.callHistory.calls(userEndpoint)).toHaveLength(0);
});

test('a confirmation typed without a new password points at the empty field', async () => {
  fetchMock.put(userEndpoint, { status: 200, body: {} });
  render(<UserListEditModal {...props} />);

  fireEvent.change(confirmPasswordInput(), {
    target: { value: 'SomethingElse1!' },
  });

  expect(
    await screen.findByText('Please enter a new password'),
  ).toBeInTheDocument();
  expect(screen.queryByText('Passwords do not match!')).not.toBeInTheDocument();
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(fetchMock.callHistory.calls(userEndpoint)).toHaveLength(0);
});

const auditedUser: UserObject = {
  ...user,
  last_login: '2026-11-20T09:15:30.123456',
  login_count: 12,
  fail_login_count: 3,
  created_on: '2026-01-05T08:00:00.000000',
  created_by: { id: 1, first_name: 'Ada', last_name: 'Lovelace' },
  changed_on: '2026-11-18T17:45:10.000000',
  changed_by: { id: 2, first_name: 'Grace', last_name: 'Hopper' },
};

const expandAuditInfo = () =>
  fireEvent.click(screen.getByRole('button', { name: 'Audit info' }));

test('edit mode shows the audit info as read-only text', () => {
  render(<UserListEditModal {...props} user={auditedUser} />);

  expect(screen.queryByText('Ada Lovelace')).not.toBeInTheDocument();
  expandAuditInfo();

  [
    ['Last login', '11/20/2026 9:15:30 AM'],
    ['Login count', '12'],
    ['Fail login count', '3'],
    ['Created on', '01/05/2026 8:00:00 AM'],
    ['Created by', 'Ada Lovelace'],
    ['Changed on', '11/18/2026 5:45:10 PM'],
    ['Changed by', 'Grace Hopper'],
  ].forEach(([label, value]) => {
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.getByText(value)).toBeInTheDocument();
  });
  expect(screen.queryByDisplayValue('Ada Lovelace')).not.toBeInTheDocument();
  expect(screen.queryByDisplayValue('12')).not.toBeInTheDocument();
});

test('audit info falls back for a user that never logged in and has no creator', () => {
  render(
    <UserListEditModal
      {...props}
      user={{
        ...user,
        last_login: null,
        login_count: null,
        fail_login_count: null,
        created_on: null,
        created_by: null,
        changed_on: null,
        changed_by: null,
      }}
    />,
  );
  expandAuditInfo();

  expect(screen.getAllByText('N/A')).toHaveLength(5);
  expect(screen.getAllByText('0')).toHaveLength(2);
});

test('audit fields stay out of the update payload', async () => {
  fetchMock.put(userEndpoint, { status: 200, body: {} });
  render(<UserListEditModal {...props} user={auditedUser} />);
  expandAuditInfo();

  fireEvent.change(screen.getByPlaceholderText("Enter the user's last name"), {
    target: { value: 'Smith' },
  });
  await waitFor(() => expect(saveButton()).toBeEnabled());
  fireEvent.click(saveButton());

  await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1));
  expect(Object.keys(lastPutPayload()).sort()).toEqual([
    'active',
    'email',
    'first_name',
    'groups',
    'last_name',
    'roles',
    'username',
  ]);
});

test('add mode has no audit info', () => {
  render(<UserListAddModal {...props} />);

  expect(screen.queryByText('Audit info')).not.toBeInTheDocument();
});

test('a new password without confirmation blocks saving', async () => {
  fetchMock.put(userEndpoint, { status: 200, body: {} });
  render(<UserListEditModal {...props} />);

  fireEvent.change(newPasswordInput(), {
    target: { value: 'BrandNewPassw0rd!' },
  });
  await waitFor(() => expect(saveButton()).toBeEnabled());
  fireEvent.click(saveButton());

  expect(
    await screen.findByText('Please confirm your password'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(userEndpoint)).toHaveLength(0);
  expect(props.onSave).not.toHaveBeenCalled();
});
