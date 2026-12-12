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
import { SupersetClient, SupersetClientResponse } from '@superset-ui/core';
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import RoleListImportModal from './RoleListImportModal';
import { clearPermissionSearchCache, fetchPermissionOptions } from './utils';

const IMPORT_ENDPOINT = 'glob:*/api/v1/security/roles/import/';

const mockToasts = {
  addDangerToast: jest.fn(),
  addSuccessToast: jest.fn(),
};

jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (Component: any) => Component,
  useToasts: () => mockToasts,
}));

const setup = (
  props: Partial<Parameters<typeof RoleListImportModal>[0]> = {},
) =>
  render(
    <RoleListImportModal
      show
      onHide={jest.fn()}
      onSave={jest.fn()}
      {...props}
    />,
    { useRedux: true, useTheme: true },
  );

const selectFile = (file: File) =>
  fireEvent.change(screen.getByTestId('role-import-file-input'), {
    target: { files: [file] },
  });

const importButton = () => screen.getByRole('button', { name: 'Import' });

// Holds the import POST until the test settles it, so a response can land
// after the modal has been closed.
const deferImport = () => {
  const deferred = {
    resolve: (_response: SupersetClientResponse) => {},
    reject: (_response: Response) => {},
  };
  jest.spyOn(SupersetClient, 'post').mockImplementation(
    () =>
      new Promise((resolve, reject) => {
        deferred.resolve = resolve;
        deferred.reject = reject;
      }),
  );
  return deferred;
};

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  clearPermissionSearchCache();
  jest.clearAllMocks();
  jest.restoreAllMocks();
});

test('renders the import modal', () => {
  setup();

  expect(screen.getByText('Import roles')).toBeInTheDocument();
  expect(screen.getByTestId('role-import-file-input')).toHaveAttribute(
    'accept',
    '.json,application/json',
  );
});

test('disables the import button until a file is selected', async () => {
  setup();

  expect(importButton()).toBeDisabled();
  selectFile(new File(['[]'], 'roles.json'));
  await waitFor(() => expect(importButton()).toBeEnabled());
});

test('uploads the selected file and reports success', async () => {
  fetchMock.post(IMPORT_ENDPOINT, {
    message: 'Imported 1 new roles, updated 0 roles, and added 2 permissions.',
  });
  const onSave = jest.fn();
  const onHide = jest.fn();
  setup({ onSave, onHide });

  selectFile(new File(['[{"name":"role"}]'], 'roles.json'));
  await waitFor(() => expect(importButton()).toBeEnabled());
  fireEvent.click(importButton());

  await waitFor(() =>
    expect(mockToasts.addSuccessToast).toHaveBeenCalledWith(
      'Imported 1 new roles, updated 0 roles, and added 2 permissions.',
    ),
  );
  expect(onSave).toHaveBeenCalled();
  expect(onHide).toHaveBeenCalled();

  const [call] = fetchMock.callHistory.calls(IMPORT_ENDPOINT);
  const body = call.options.body as FormData;
  expect((body.get('file') as File).name).toBe('roles.json');
});

test('refetches a cached permission search after a successful import', async () => {
  fetchMock.post(IMPORT_ENDPOINT, {});
  const getMock = jest
    .spyOn(SupersetClient, 'get')
    .mockResolvedValue({ json: { count: 0, result: [] } } as any);

  // An earlier search caches the empty result the import is about to change.
  await fetchPermissionOptions('imported permission', 0, 50, jest.fn());
  expect(getMock).toHaveBeenCalledTimes(2);

  setup();
  selectFile(new File(['[{"name":"role"}]'], 'roles.json'));
  await waitFor(() => expect(importButton()).toBeEnabled());
  fireEvent.click(importButton());
  await waitFor(() => expect(mockToasts.addSuccessToast).toHaveBeenCalled());

  // The same search must reach the API again to see the imported permissions.
  getMock.mockClear();
  await fetchPermissionOptions('imported permission', 0, 50, jest.fn());
  expect(getMock).toHaveBeenCalledTimes(2);
});

test('shows the server error when the import fails', async () => {
  fetchMock.post(IMPORT_ENDPOINT, {
    status: 400,
    body: {
      errors: [
        {
          message: 'The uploaded file is not valid JSON.',
          error_type: 'GENERIC_COMMAND_ERROR',
          level: 'warning',
        },
      ],
    },
  });
  const onSave = jest.fn();
  setup({ onSave });

  selectFile(new File(['not json'], 'roles.json'));
  await waitFor(() => expect(importButton()).toBeEnabled());
  fireEvent.click(importButton());

  expect(
    await screen.findByText(
      'An error occurred while importing roles: The uploaded file is not valid JSON.',
    ),
  ).toBeInTheDocument();
  expect(onSave).not.toHaveBeenCalled();
  await waitFor(() => expect(importButton()).toBeEnabled());
});

test('shows nested field errors from the import response', async () => {
  fetchMock.post(IMPORT_ENDPOINT, {
    status: 400,
    body: {
      message: {
        0: { permissions: ['Missing data for required field.'] },
      },
    },
  });
  setup();

  selectFile(new File(['[{"name":"role"}]'], 'roles.json'));
  await waitFor(() => expect(importButton()).toBeEnabled());
  fireEvent.click(importButton());

  expect(
    await screen.findByText(
      'An error occurred while importing roles: roles[0].permissions: Missing data for required field.',
    ),
  ).toBeInTheDocument();
});

test('caps the number of field errors shown', async () => {
  fetchMock.post(IMPORT_ENDPOINT, {
    status: 400,
    body: {
      message: Object.fromEntries(
        Array.from({ length: 8 }, (_, index) => [
          index,
          { name: [`Role ${index} is invalid.`] },
        ]),
      ),
    },
  });
  setup();

  selectFile(new File(['[]'], 'roles.json'));
  await waitFor(() => expect(importButton()).toBeEnabled());
  fireEvent.click(importButton());

  const alert = await screen.findByText(/Role 0 is invalid\./);
  expect(alert).toHaveTextContent('roles[0].name: Role 0 is invalid.');
  expect(alert).toHaveTextContent('roles[4].name: Role 4 is invalid.');
  expect(alert).not.toHaveTextContent('roles[5].name: Role 5 is invalid.');
});

test('clears the selection when the modal is closed', async () => {
  const onHide = jest.fn();
  setup({ onHide });

  selectFile(new File(['[]'], 'roles.json'));
  expect(await screen.findByText('roles.json')).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

  expect(onHide).toHaveBeenCalled();
  await waitFor(() =>
    expect(screen.queryByText('roles.json')).not.toBeInTheDocument(),
  );
});

test('a success that arrives after close leaves the reopened modal alone', async () => {
  const pendingImport = deferImport();
  const onHide = jest.fn();
  const onSave = jest.fn();
  const { rerender } = setup({ onHide, onSave });
  const renderModal = (show: boolean) =>
    rerender(
      <RoleListImportModal show={show} onHide={onHide} onSave={onSave} />,
    );

  selectFile(new File(['[{"name":"role"}]'], 'roles.json'));
  await waitFor(() => expect(importButton()).toBeEnabled());
  fireEvent.click(importButton());

  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  renderModal(false);
  renderModal(true);
  selectFile(new File(['[]'], 'other.json'));
  expect(await screen.findByText('other.json')).toBeInTheDocument();

  pendingImport.resolve({
    json: { message: 'Imported 1 new roles, updated 0 roles.' },
    response: new Response(),
  });

  await waitFor(() =>
    expect(mockToasts.addSuccessToast).toHaveBeenCalledWith(
      'Imported 1 new roles, updated 0 roles.',
    ),
  );
  expect(onSave).toHaveBeenCalled();
  // The late success reports itself but does not hide the reopened modal.
  expect(screen.getByText('other.json')).toBeInTheDocument();
  expect(onHide).toHaveBeenCalledTimes(1);
});

test('a failure that arrives after close is reported as a toast', async () => {
  const pendingImport = deferImport();
  setup();

  selectFile(new File(['[{"name":"role"}]'], 'roles.json'));
  await waitFor(() => expect(importButton()).toBeEnabled());
  fireEvent.click(importButton());

  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  pendingImport.reject(
    new Response(
      JSON.stringify({
        errors: [
          {
            message: 'The uploaded file is not valid JSON.',
            error_type: 'GENERIC_COMMAND_ERROR',
            level: 'warning',
          },
        ],
      }),
      { status: 400, headers: { 'Content-Type': 'application/json' } },
    ),
  );

  await waitFor(() =>
    expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
      'An error occurred while importing roles: The uploaded file is not valid JSON.',
    ),
  );
  expect(
    screen.queryByText(/An error occurred while importing roles/),
  ).not.toBeInTheDocument();
});
