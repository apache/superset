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
import { useState } from 'react';
import thunk from 'redux-thunk';
import createMockStore from 'redux-mock-store';
import { fireEvent, render, waitFor } from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import { ADD_TOAST } from 'src/components/MessageToasts/actions';
import { ToastType } from 'src/components/MessageToasts/types';
import {
  FileEncryptedExtraFields,
  ImportResourceName,
} from 'src/views/CRUD/types';
import type { ImportModelsModalProps } from './types';
import { ImportModal } from '.';

const mockStore = createMockStore([thunk]);
const store = mockStore({});

const DATABASE_IMPORT_URL = 'glob:*/api/v1/database/import/';
fetchMock.post(
  DATABASE_IMPORT_URL,
  { result: 'OK' },
  { name: 'database-import-default' },
);

const requiredProps = {
  resourceName: 'database' as ImportResourceName,
  resourceLabel: 'database',
  passwordsNeededMessage: 'Passwords are needed',
  confirmOverwriteMessage: 'Database exists',
  addDangerToast: () => {},
  addSuccessToast: () => {},
  onModelImport: () => {},
  show: true,
  onHide: () => {},
};

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  fetchMock.post(
    DATABASE_IMPORT_URL,
    { result: 'OK' },
    { name: 'database-import-default' },
  );
  store.clearActions();
  jest.clearAllMocks();
});

const setup = (overrides: Partial<ImportModelsModalProps> = {}) =>
  render(<ImportModal {...requiredProps} {...overrides} />, { store });

test('renders', () => {
  const { container } = setup();
  expect(container).toBeInTheDocument();
});

test('renders a Modal', () => {
  const { getByTestId } = setup();
  expect(getByTestId('model-modal')).toBeInTheDocument();
});

test('renders "Import database" header', () => {
  const { getByText } = setup();
  expect(getByText('Import database')).toBeInTheDocument();
});

test('renders a file input field', () => {
  setup();
  expect(document.querySelector('input[type="file"]')).toBeInTheDocument();
});

test('should render the close, file, import and cancel buttons', () => {
  setup();
  expect(document.querySelectorAll('button')).toHaveLength(4);
});

test('should render the import button initially disabled', () => {
  const { getByRole } = setup();
  expect(getByRole('button', { name: 'Import' })).toBeDisabled();
});

test('should render the import button enabled when a file is selected', async () => {
  const file = new File([new ArrayBuffer(1)], 'model_export.zip');
  const { getByTestId, getByRole } = setup();
  await waitFor(() =>
    fireEvent.change(getByTestId('model-file-input'), {
      target: {
        files: [file],
      },
    }),
  );
  expect(getByRole('button', { name: 'Import' })).toBeEnabled();
});

test('should POST with request header `Accept: application/json`', async () => {
  const file = new File([new ArrayBuffer(1)], 'model_export.zip');
  const { getByTestId, getByRole } = setup();
  await waitFor(() =>
    fireEvent.change(getByTestId('model-file-input'), {
      target: {
        files: [file],
      },
    }),
  );
  fireEvent.click(getByRole('button', { name: 'Import' }));
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(DATABASE_IMPORT_URL)).toHaveLength(1),
  );
  expect(
    fetchMock.callHistory.calls(DATABASE_IMPORT_URL)[0].options?.headers,
  ).toStrictEqual({
    accept: 'application/json',
    'x-csrftoken': '1234',
  });
});

test('should render password fields when needed for import', () => {
  setup({ passwordFields: ['databases/examples.yaml'] });
  expect(document.querySelector('input[type="password"]')).toBeInTheDocument();
});

test('should render ssh_tunnel password fields when needed for import', () => {
  const { getByTestId } = setup({
    sshTunnelPasswordFields: ['databases/examples.yaml'],
  });
  expect(getByTestId('ssh_tunnel_password')).toBeInTheDocument();
});

test('should render ssh_tunnel private_key fields when needed for import', () => {
  const { getByTestId } = setup({
    sshTunnelPrivateKeyFields: ['databases/examples.yaml'],
  });
  expect(getByTestId('ssh_tunnel_private_key')).toBeInTheDocument();
});

test('should render ssh_tunnel private_key_password fields when needed for import', () => {
  const { getByTestId } = setup({
    sshTunnelPrivateKeyPasswordFields: ['databases/examples.yaml'],
  });
  expect(getByTestId('ssh_tunnel_private_key_password')).toBeInTheDocument();
});

test('should render encrypted extra secret fields when needed for import', () => {
  const { getByTestId } = setup({
    encryptedExtraFields: [
      {
        fileName: 'databases/examples.yaml',
        fields: [
          {
            path: '$.credentials_info.private_key',
            label: 'Service Account Private Key',
          },
        ],
      },
    ],
  });
  expect(getByTestId('encrypted_extra_secret')).toBeInTheDocument();
});

test('should keep the newlines of a private key but hide other secrets', () => {
  const { getAllByTestId } = setup({
    encryptedExtraFields: [
      {
        fileName: 'databases/examples.yaml',
        fields: [
          {
            path: '$.embedded_credentials.privatekey_body',
            label: 'Embedded Fallback Private Key',
          },
          {
            path: '$.embedded_credentials.privatekey_pass',
            label: 'Embedded Fallback Private Key Password',
          },
        ],
      },
    ],
  });
  const [key, passphrase] = getAllByTestId('encrypted_extra_secret');
  expect(key.tagName).toBe('TEXTAREA');
  expect(passphrase).toHaveAttribute('type', 'password');
});

test('should render multiple encrypted extra secret fields for multiple files', () => {
  const { getAllByTestId } = setup({
    encryptedExtraFields: [
      {
        fileName: 'databases/bigquery.yaml',
        fields: [
          {
            path: '$.credentials_info.private_key',
            label: 'Service Account Private Key',
          },
        ],
      },
      {
        fileName: 'databases/snowflake.yaml',
        fields: [
          { path: '$.auth_params.privatekey_body', label: 'Private Key Body' },
          {
            path: '$.auth_params.privatekey_pass',
            label: 'Private Key Password',
          },
        ],
      },
    ],
  });
  expect(getAllByTestId('encrypted_extra_secret')).toHaveLength(3);
});

test('shows recovery instructions and permits retry after an import failure', async () => {
  const endpoint = 'glob:*/api/v1/dashboard/import/';
  const recovery =
    'Could not import databases/example.yaml. Check the database credentials, then retry. Reference: test-reference';
  fetchMock.postOnce(endpoint, {
    status: 400,
    body: {
      errors: [
        {
          message: recovery,
          error_type: 'GENERIC_COMMAND_ERROR',
          level: 'error',
          extra: {},
        },
      ],
    },
  });
  const onModelImport = jest.fn();
  const { getByTestId, getByRole, findByText, queryByText } = setup({
    resourceName: 'dashboard',
    resourceLabel: 'dashboard',
    onModelImport,
  });
  fireEvent.change(getByTestId('model-file-input'), {
    target: { files: [new File(['test'], 'dashboard.zip')] },
  });
  await waitFor(() =>
    expect(getByRole('button', { name: 'Import' })).toBeEnabled(),
  );
  fireEvent.click(getByRole('button', { name: 'Import' }));
  expect(
    await findByText(
      `An error occurred while importing dashboard: ${recovery}`,
    ),
  ).toBeInTheDocument();
  expect(queryByText(/Please re-export/)).not.toBeInTheDocument();
  await waitFor(() =>
    expect(getByRole('button', { name: 'Import' })).toBeEnabled(),
  );
  expect(getByTestId('model-file-input')).not.toBeDisabled();
  expect(onModelImport).not.toHaveBeenCalled();

  fetchMock.postOnce(endpoint, { result: 'OK' });
  fireEvent.click(getByRole('button', { name: 'Import' }));
  await waitFor(() => expect(onModelImport).toHaveBeenCalledTimes(1));
  expect(queryByText(/test-reference/)).not.toBeInTheDocument();
});

const adjustmentsPrompt = (weeks = 12, fingerprint = 'fingerprint-12') => {
  const identity = {
    dashboard: 'Sales',
    dashboard_key: 'sales-uuid',
    file: 'dashboards/sales.yaml',
  };
  return {
    errors: [
      {
        message: "The dashboard time ranges don't fit the time range limits.",
        error_type: 'GENERIC_COMMAND_ERROR',
        extra: {
          'dashboards/sales.yaml': {
            time_range_adjustments: [
              {
                ...identity,
                kind: 'time_range_limit',
                name: 'Sales',
                filter_id: null,
                field: 'max_span',
                old: { quantity: 20, time_grain: 'P1W' },
                new: { quantity: weeks, time_grain: 'P1W' },
                old_label: '20 weeks',
                new_label: `${weeks} weeks`,
              },
              {
                ...identity,
                kind: 'filter_default',
                name: 'Date',
                filter_id: 'NATIVE_FILTER-date',
                field: 'default',
                old: null,
                new: 'DATEADD(DATETIME("today"), -14, day) : today',
                old_label: 'No filter',
                new_label: 'Last 14 days',
              },
            ],
          },
          time_range_adjustments_fingerprint: fingerprint,
        },
      },
    ],
  };
};
const ADJUSTMENTS_PROMPT = adjustmentsPrompt();

const selectDashboardFile = async (
  getByTestId: (id: string) => HTMLElement,
  getByRole: (role: string, options: { name: string }) => HTMLElement,
) => {
  fireEvent.change(getByTestId('model-file-input'), {
    target: { files: [new File(['bundle'], 'dashboard.zip')] },
  });
  await waitFor(() =>
    expect(getByRole('button', { name: 'Import' })).toBeEnabled(),
  );
};

test('asks before adjusting time ranges and imports with the adjustments on confirm', async () => {
  const endpoint = 'glob:*/api/v1/dashboard/import/';
  fetchMock.postOnce(endpoint, { status: 422, body: ADJUSTMENTS_PROMPT });
  const onModelImport = jest.fn();
  const { getByTestId, getByRole, findByRole, getByText, queryByText } = setup({
    resourceName: 'dashboard',
    resourceLabel: 'dashboard',
    onModelImport,
  });
  await selectDashboardFile(getByTestId, getByRole);

  fireEvent.click(getByRole('button', { name: 'Import' }));

  const confirm = await findByRole('button', { name: 'Adjust and import' });
  expect(
    getByText('Dashboard "Sales" (dashboards/sales.yaml)'),
  ).toBeInTheDocument();
  expect(
    getByText('Time range limit "Maximum span": "20 weeks" → "12 weeks"'),
  ).toBeInTheDocument();
  expect(
    getByText('Time range filter "Date": default "No filter" → "Last 14 days"'),
  ).toBeInTheDocument();
  expect(queryByText(/An error occurred/)).not.toBeInTheDocument();
  expect(queryByText(/changed since you reviewed/)).not.toBeInTheDocument();
  expect(onModelImport).not.toHaveBeenCalled();
  const first = fetchMock.callHistory.lastCall(endpoint)?.options
    .body as FormData;
  expect(first.get('adjust_time_ranges')).toBeNull();

  fetchMock.postOnce(endpoint, { result: 'OK' });
  fireEvent.click(confirm);

  await waitFor(() => expect(onModelImport).toHaveBeenCalledTimes(1));
  expect(fetchMock.callHistory.calls(endpoint)).toHaveLength(2);
  const second = fetchMock.callHistory.lastCall(endpoint)?.options
    .body as FormData;
  expect(second.get('adjust_time_ranges')).toBe('true');
  expect(second.get('time_range_adjustments_fingerprint')).toBe(
    'fingerprint-12',
  );
});

test('shows the new list when the changes differ from the reviewed ones', async () => {
  const endpoint = 'glob:*/api/v1/dashboard/import/';
  fetchMock.postOnce(endpoint, { status: 422, body: ADJUSTMENTS_PROMPT });
  const onModelImport = jest.fn();
  const { getByTestId, getByRole, findByRole, findByText, queryByText } = setup(
    {
      resourceName: 'dashboard',
      resourceLabel: 'dashboard',
      onModelImport,
    },
  );
  await selectDashboardFile(getByTestId, getByRole);
  fireEvent.click(getByRole('button', { name: 'Import' }));
  fetchMock.postOnce(endpoint, {
    status: 422,
    body: adjustmentsPrompt(10, 'fingerprint-10'),
  });

  fireEvent.click(await findByRole('button', { name: 'Adjust and import' }));

  expect(
    await findByText(
      'Time range limit "Maximum span": "20 weeks" → "10 weeks"',
    ),
  ).toBeInTheDocument();
  expect(
    queryByText('Time range limit "Maximum span": "20 weeks" → "12 weeks"'),
  ).not.toBeInTheDocument();
  expect(
    queryByText(
      'The changes needed changed since you reviewed them. Review the new list.',
    ),
  ).toBeInTheDocument();
  expect(onModelImport).not.toHaveBeenCalled();
  fetchMock.postOnce(endpoint, { result: 'OK' });

  fireEvent.click(getByRole('button', { name: 'Adjust and import' }));

  await waitFor(() => expect(onModelImport).toHaveBeenCalledTimes(1));
  const fingerprints = fetchMock.callHistory
    .calls(endpoint)
    .map(call =>
      (call.options.body as FormData).get('time_range_adjustments_fingerprint'),
    );
  expect(fingerprints).toEqual([null, 'fingerprint-12', 'fingerprint-10']);
});

test('imports nothing when the time range adjustments are cancelled', async () => {
  const endpoint = 'glob:*/api/v1/dashboard/import/';
  fetchMock.postOnce(endpoint, { status: 422, body: ADJUSTMENTS_PROMPT });
  const onModelImport = jest.fn();
  const onHide = jest.fn();
  const { getByTestId, getByRole, findByRole } = setup({
    resourceName: 'dashboard',
    resourceLabel: 'dashboard',
    onModelImport,
    onHide,
  });
  await selectDashboardFile(getByTestId, getByRole);
  fireEvent.click(getByRole('button', { name: 'Import' }));
  await findByRole('button', { name: 'Adjust and import' });

  fireEvent.click(getByRole('button', { name: 'Cancel' }));

  expect(onHide).toHaveBeenCalledTimes(1);
  expect(onModelImport).not.toHaveBeenCalled();
  expect(fetchMock.callHistory.calls(endpoint)).toHaveLength(1);
});

test('asks for the overwrite first and keeps it when asking for the adjustments', async () => {
  const endpoint = 'glob:*/api/v1/dashboard/import/';
  fetchMock.postOnce(endpoint, {
    status: 422,
    body: {
      errors: [
        {
          message: 'Error importing dashboard',
          error_type: 'GENERIC_COMMAND_ERROR',
          extra: {
            'dashboards/sales.yaml':
              'Dashboard already exists and `overwrite=true` was not passed',
          },
        },
      ],
    },
  });
  const onModelImport = jest.fn();
  const { getByTestId, getByRole, findByRole, findByTestId } = setup({
    resourceName: 'dashboard',
    resourceLabel: 'dashboard',
    onModelImport,
  });
  await selectDashboardFile(getByTestId, getByRole);
  fireEvent.click(getByRole('button', { name: 'Import' }));
  fireEvent.change(await findByTestId('overwrite-modal-input'), {
    target: { value: 'OVERWRITE' },
  });
  fetchMock.postOnce(endpoint, { status: 422, body: ADJUSTMENTS_PROMPT });
  fireEvent.click(getByRole('button', { name: 'Overwrite' }));
  const confirm = await findByRole('button', { name: 'Adjust and import' });
  fetchMock.postOnce(endpoint, { result: 'OK' });

  fireEvent.click(confirm);

  await waitFor(() => expect(onModelImport).toHaveBeenCalledTimes(1));
  const bodies = fetchMock.callHistory
    .calls(endpoint)
    .map(call => call.options.body as FormData);
  expect(bodies.map(body => body.get('overwrite'))).toEqual([
    null,
    'true',
    'true',
  ]);
  expect(bodies.map(body => body.get('adjust_time_ranges'))).toEqual([
    null,
    null,
    'true',
  ]);
});

test('says what overwriting all assets deletes and sends overwrite_all when ticked', async () => {
  const endpoint = 'glob:*/api/v1/dashboard/import/';
  fetchMock.postOnce(endpoint, {
    status: 422,
    body: {
      errors: [
        {
          message: 'Error importing dashboard',
          error_type: 'GENERIC_COMMAND_ERROR',
          extra: {
            'dashboards/sales.yaml':
              'Dashboard already exists and `overwrite=true` was not passed',
          },
        },
      ],
    },
  });
  const onModelImport = jest.fn();
  const { getByTestId, getByRole, findByRole } = setup({
    resourceName: 'dashboard',
    resourceLabel: 'dashboard',
    onModelImport,
  });
  await selectDashboardFile(getByTestId, getByRole);
  fireEvent.click(getByRole('button', { name: 'Import' }));
  const overwriteAll = await findByRole('checkbox', {
    name: /annotation layers\). Dataset columns, metrics and annotations missing from the file are deleted\./,
  });
  fireEvent.click(overwriteAll);
  fireEvent.change(getByTestId('overwrite-modal-input'), {
    target: { value: 'OVERWRITE' },
  });
  fetchMock.postOnce(endpoint, { result: 'OK' });

  fireEvent.click(getByRole('button', { name: 'Overwrite' }));

  await waitFor(() => expect(onModelImport).toHaveBeenCalledTimes(1));
  const body = fetchMock.callHistory.lastCall(endpoint)?.options
    .body as FormData;
  expect(body.get('overwrite')).toBe('true');
  expect(body.get('overwrite_all')).toBe('true');
});

test('lets the import continue when the reviewed changes are no longer needed', async () => {
  const endpoint = 'glob:*/api/v1/dashboard/import/';
  fetchMock.postOnce(endpoint, { status: 422, body: ADJUSTMENTS_PROMPT });
  const onModelImport = jest.fn();
  const { getByTestId, getByRole, findByRole, findByText, queryByText } = setup(
    {
      resourceName: 'dashboard',
      resourceLabel: 'dashboard',
      onModelImport,
    },
  );
  await selectDashboardFile(getByTestId, getByRole);
  fireEvent.click(getByRole('button', { name: 'Import' }));
  fetchMock.postOnce(endpoint, {
    status: 422,
    body: {
      errors: [
        {
          message: 'The time range changes you agreed to are no longer needed.',
          error_type: 'GENERIC_COMMAND_ERROR',
          extra: { time_range_adjustments_fingerprint: 'fingerprint-empty' },
        },
      ],
    },
  });

  fireEvent.click(await findByRole('button', { name: 'Adjust and import' }));

  expect(
    await findByText(
      'The changes needed changed since you reviewed them. No changes are needed any more.',
    ),
  ).toBeInTheDocument();
  expect(queryByText(/An error occurred/)).not.toBeInTheDocument();
  expect(queryByText(/Time range limit/)).not.toBeInTheDocument();
  fetchMock.postOnce(endpoint, { result: 'OK' });

  fireEvent.click(getByRole('button', { name: 'Import' }));

  await waitFor(() => expect(onModelImport).toHaveBeenCalledTimes(1));
  const last = fetchMock.callHistory.lastCall(endpoint)?.options
    .body as FormData;
  expect(last.get('adjust_time_ranges')).toBe('true');
  expect(last.get('time_range_adjustments_fingerprint')).toBe(
    'fingerprint-empty',
  );
});

function StatefulImportModal() {
  const [passwordFields, setPasswordFields] = useState<string[]>([]);
  const [sshTunnelPasswordFields, setSSHTunnelPasswordFields] = useState<
    string[]
  >([]);
  const [sshTunnelPrivateKeyFields, setSSHTunnelPrivateKeyFields] = useState<
    string[]
  >([]);
  const [
    sshTunnelPrivateKeyPasswordFields,
    setSSHTunnelPrivateKeyPasswordFields,
  ] = useState<string[]>([]);
  const [encryptedExtraFields, setEncryptedExtraFields] = useState<
    FileEncryptedExtraFields[]
  >([]);
  return (
    <ImportModal
      {...requiredProps}
      resourceName="dashboard"
      resourceLabel="dashboard"
      {...{
        passwordFields,
        setPasswordFields,
        sshTunnelPasswordFields,
        setSSHTunnelPasswordFields,
        sshTunnelPrivateKeyFields,
        setSSHTunnelPrivateKeyFields,
        sshTunnelPrivateKeyPasswordFields,
        setSSHTunnelPrivateKeyPasswordFields,
        encryptedExtraFields,
        setEncryptedExtraFields,
      }}
    />
  );
}

test.each(['replace', 'remove'])(
  'clears credentials and overwrite state when the file changes: %s',
  async action => {
    const endpoint = 'glob:*/api/v1/dashboard/import/';
    const prompt = {
      errors: [
        {
          message: 'Validation failed',
          error_type: 'GENERIC_COMMAND_ERROR',
          extra: {
            'databases/examples.yaml': {
              _schema: [
                'Must provide a password for the database',
                'Must provide a password for the ssh tunnel',
                'Must provide a private key for the ssh tunnel',
                'Must provide a private key password for the ssh tunnel',
                'Must provide value for masked_encrypted_extra field: $.token (Token)',
              ],
            },
            'dashboards/example.yaml':
              'Dashboard already exists and `overwrite=true` was not passed',
          },
        },
      ],
    };
    fetchMock.postOnce(endpoint, { status: 400, body: prompt });
    const { getByTestId, getByRole, findByTestId, findByText, queryByText } =
      render(<StatefulImportModal />, { store });
    const selectFile = (name: string) =>
      fireEvent.change(getByTestId('model-file-input'), {
        target: { files: [new File(['bundle'], name)] },
      });
    selectFile('first.zip');
    await waitFor(() =>
      expect(getByRole('button', { name: 'Import' })).toBeEnabled(),
    );
    fireEvent.click(getByRole('button', { name: 'Import' }));
    await findByTestId('ssh_tunnel_password');
    const password = document.querySelector(
      'input[name="password-databases/examples.yaml"]',
    )!;
    fireEvent.change(password, { target: { value: 'old-password' } });
    for (const id of [
      'ssh_tunnel_password',
      'ssh_tunnel_private_key',
      'ssh_tunnel_private_key_password',
      'encrypted_extra_secret',
    ]) {
      fireEvent.change(getByTestId(id), { target: { value: 'old-secret' } });
    }
    fireEvent.change(getByTestId('overwrite-modal-input'), {
      target: { value: 'OVERWRITE' },
    });
    fetchMock.postOnce(endpoint, {
      status: 400,
      body: {
        errors: [
          { message: 'Connection failed. Check credentials.', extra: {} },
        ],
      },
    });
    fireEvent.click(getByRole('button', { name: 'Overwrite' }));
    await findByText(/Connection failed. Check credentials./);
    expect(
      queryByText(/Database driver for importing/),
    ).not.toBeInTheDocument();
    if (action === 'remove') {
      fireEvent.click(getByRole('button', { name: /remove file/i }));
      await waitFor(() =>
        expect(getByRole('button', { name: 'Import' })).toBeDisabled(),
      );
    }
    selectFile('second.zip');
    await waitFor(() =>
      expect(getByRole('button', { name: 'Import' })).toBeEnabled(),
    );
    expect(queryByText(/Connection failed/)).not.toBeInTheDocument();
    expect(
      document.querySelector('input[name="password-databases/examples.yaml"]'),
    ).not.toBeInTheDocument();
    fetchMock.postOnce(endpoint, { result: 'OK' });
    fireEvent.click(getByRole('button', { name: 'Import' }));
    await waitFor(() =>
      expect(fetchMock.callHistory.calls(endpoint)).toHaveLength(3),
    );
    const body = fetchMock.callHistory.lastCall(endpoint)?.options
      .body as FormData;
    for (const key of [
      'passwords',
      'ssh_tunnel_passwords',
      'ssh_tunnel_private_keys',
      'ssh_tunnel_private_key_passwords',
      'encrypted_extra_secrets',
    ]) {
      expect(JSON.parse((body.get(key) as string) || '{}')).toEqual({});
    }
    expect(body.get('overwrite')).not.toBe('true');
    expect(body.get('overwrite_all')).not.toBe('true');
  },
);

test.each([
  'chart',
  'database',
  'dataset',
  'saved_query',
] as ImportResourceName[])(
  'does not add generic recovery guidance to the server message for %s imports',
  async resourceName => {
    const endpoint = `glob:*/api/v1/${resourceName}/import/`;
    const message =
      'Could not import charts/a.yaml. Ask the asset owner or an administrator for the required access, then retry. Reference: abc123';
    fetchMock.removeRoute('database-import-default');
    fetchMock.postOnce(endpoint, {
      status: 403,
      body: { errors: [{ message, extra: {} }] },
    });
    const { getByTestId, getByRole, findByText, queryByText } = setup({
      resourceName,
    });
    fireEvent.change(getByTestId('model-file-input'), {
      target: { files: [new File(['bundle'], 'bundle.zip')] },
    });
    await waitFor(() =>
      expect(getByRole('button', { name: 'Import' })).toBeEnabled(),
    );
    fireEvent.click(getByRole('button', { name: 'Import' }));
    await findByText(/Reference: abc123/);
    expect(
      queryByText(/Check the import file and destination connection settings/),
    ).not.toBeInTheDocument();
  },
);

test.each(['theme'] as ImportResourceName[])(
  'keeps recovery guidance for %s imports',
  async resourceName => {
    const endpoint = `glob:*/api/v1/${resourceName}/import/`;
    fetchMock.removeRoute('database-import-default');
    fetchMock.postOnce(endpoint, {
      status: 500,
      body: {
        errors: [{ message: 'Import failed for an unknown reason', extra: {} }],
      },
    });
    const { getByTestId, getByRole, findByText } = setup({ resourceName });
    fireEvent.change(getByTestId('model-file-input'), {
      target: { files: [new File(['bundle'], 'bundle.zip')] },
    });
    await waitFor(() =>
      expect(getByRole('button', { name: 'Import' })).toBeEnabled(),
    );
    fireEvent.click(getByRole('button', { name: 'Import' }));
    await findByText(
      /Check the import file and destination connection settings/,
    );
  },
);

const DASHBOARD_IMPORT_URL = 'glob:*/api/v1/dashboard/import/';
const UNKNOWN_FIELD_ERRORS = {
  errors: [
    {
      message: 'Error importing dashboard',
      error_type: 'GENERIC_COMMAND_ERROR',
      extra: {
        'dashboards/example.yaml':
          'Dashboard already exists and `overwrite=true` was not passed',
        unknown_fields: ['databases/examples.yaml: cluster'],
        issue_codes: [{ code: 1010, message: 'Issue 1010' }],
      },
    },
  ],
};

const selectAndImport = async (
  utils: ReturnType<typeof render>,
  fileName = 'dashboard.zip',
) => {
  fireEvent.change(utils.getByTestId('model-file-input'), {
    target: { files: [new File(['bundle'], fileName)] },
  });
  await waitFor(() =>
    expect(utils.getByRole('button', { name: 'Import' })).toBeEnabled(),
  );
  fireEvent.click(utils.getByRole('button', { name: 'Import' }));
};

const importDashboard = async (props: Partial<ImportModelsModalProps> = {}) => {
  const utils = setup({
    resourceName: 'dashboard',
    resourceLabel: 'dashboard',
    ...props,
  });
  await selectAndImport(utils);
  return utils;
};

test('shows unknown fields, the overwrite prompt and password fields from one response', async () => {
  fetchMock.postOnce(DASHBOARD_IMPORT_URL, {
    status: 422,
    body: {
      errors: [
        {
          ...UNKNOWN_FIELD_ERRORS.errors[0],
          extra: {
            ...UNKNOWN_FIELD_ERRORS.errors[0].extra,
            'databases/examples.yaml': {
              _schema: ['Must provide a password for the database'],
            },
          },
        },
      ],
    },
  });
  // Password fields live in the parent's state, so render the stateful wrapper.
  const utils = render(<StatefulImportModal />, { store });
  await selectAndImport(utils);
  const { findByTestId, getByTestId, getByRole, getByText, queryByText } =
    utils;

  expect(await findByTestId('unknown-fields-list')).toHaveTextContent(
    'databases/examples.yaml: cluster',
  );
  expect(
    getByText(
      'This file contains fields this version of Superset does not recognize',
    ),
  ).toBeInTheDocument();
  expect(
    getByRole('checkbox', { name: /Ignore unrecognized fields/ }),
  ).toBeInTheDocument();
  expect(getByTestId('overwrite-modal-input')).toBeInTheDocument();
  expect(getByText('Database passwords')).toBeInTheDocument();
  expect(
    document.querySelector('input[name="password-databases/examples.yaml"]'),
  ).toBeInTheDocument();
  expect(
    queryByText(/An error occurred while importing/),
  ).not.toBeInTheDocument();
});

test('keeps the button disabled until unknown fields are ignored and OVERWRITE is typed, then resubmits with both flags', async () => {
  fetchMock.postOnce(DASHBOARD_IMPORT_URL, {
    status: 422,
    body: UNKNOWN_FIELD_ERRORS,
  });
  const { findByTestId, getByTestId, getByRole } = await importDashboard();
  await findByTestId('unknown-fields-list');
  const overwriteButton = () => getByRole('button', { name: 'Overwrite' });
  expect(overwriteButton()).toBeDisabled();

  fireEvent.change(getByTestId('overwrite-modal-input'), {
    target: { value: 'OVERWRITE' },
  });
  expect(overwriteButton()).toBeDisabled();

  fireEvent.click(
    getByRole('checkbox', { name: /Ignore unrecognized fields/ }),
  );
  expect(overwriteButton()).toBeEnabled();

  fetchMock.postOnce(DASHBOARD_IMPORT_URL, { message: 'OK', warnings: [] });
  fireEvent.click(overwriteButton());
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(DASHBOARD_IMPORT_URL)).toHaveLength(2),
  );
  const body = fetchMock.callHistory.lastCall(DASHBOARD_IMPORT_URL)?.options
    .body as FormData;
  expect(body.get('ignore_unknown_fields')).toBe('true');
  expect(body.get('overwrite')).toBe('true');
});

test.each([
  { warnings: [], toasts: [] },
  {
    warnings: [
      'databases/examples.yaml: cluster',
      'databases/examples.yaml: python_date_format_by_column_name',
    ],
    toasts: [
      'Imported, but skipped fields not recognized by this version of Superset: databases/examples.yaml: cluster, databases/examples.yaml: python_date_format_by_column_name',
    ],
  },
  {
    warnings: [
      "canvas 'Exec overview': widget 123 referenced by the canvas does not exist in this environment and is not in the bundle; kept as a placeholder",
    ],
    toasts: [
      "Imported with warnings: canvas 'Exec overview': widget 123 referenced by the canvas does not exist in this environment and is not in the bundle; kept as a placeholder",
    ],
  },
  {
    warnings: [
      'canvases/exec.yaml: future_field',
      "canvas 'Exec overview': chart 456 referenced by the canvas does not exist in this environment and is not in the bundle; kept as a placeholder",
    ],
    toasts: [
      'Imported, but skipped fields not recognized by this version of Superset: canvases/exec.yaml: future_field',
      "Imported with warnings: canvas 'Exec overview': chart 456 referenced by the canvas does not exist in this environment and is not in the bundle; kept as a placeholder",
    ],
  },
])('shows warning toasts by kind: $warnings', async ({ warnings, toasts }) => {
  const onModelImport = jest.fn();
  fetchMock.postOnce(DASHBOARD_IMPORT_URL, { message: 'OK', warnings });
  await importDashboard({ onModelImport });
  await waitFor(() => expect(onModelImport).toHaveBeenCalledTimes(1));

  const added = store
    .getActions()
    .filter(action => action.type === ADD_TOAST)
    .map(action => action.payload);
  expect(added.map(toast => toast.text)).toEqual(toasts);
  added.forEach(toast => expect(toast.toastType).toBe(ToastType.Warning));
});

test('treats unknown fields alongside a real error in a file as fatal', async () => {
  fetchMock.postOnce(DASHBOARD_IMPORT_URL, {
    status: 422,
    body: {
      errors: [
        {
          message: 'Error importing dashboard',
          error_type: 'GENERIC_COMMAND_ERROR',
          extra: {
            'databases/examples.yaml': { uuid: ['Not a valid UUID.'] },
            unknown_fields: ['databases/examples.yaml: cluster'],
          },
        },
      ],
    },
  });
  const { findByText, queryByTestId } = await importDashboard();
  expect(
    await findByText(/An error occurred while importing dashboard/),
  ).toBeInTheDocument();
  expect(queryByTestId('unknown-fields-list')).not.toBeInTheDocument();
});

test('clears the unknown fields and overwrite prompt when the modal is closed and reopened', async () => {
  fetchMock.postOnce(DASHBOARD_IMPORT_URL, {
    status: 422,
    body: UNKNOWN_FIELD_ERRORS,
  });
  const props = {
    ...requiredProps,
    resourceName: 'dashboard' as ImportResourceName,
    resourceLabel: 'dashboard',
  };
  const utils = render(<ImportModal {...props} />, { store });
  await selectAndImport(utils);
  const { findByTestId, getByRole, queryByTestId, queryByRole, rerender } =
    utils;
  await findByTestId('unknown-fields-list');

  fireEvent.click(getByRole('button', { name: 'Cancel' }));
  rerender(<ImportModal {...props} show={false} />);
  rerender(<ImportModal {...props} show />);

  expect(queryByTestId('unknown-fields-list')).not.toBeInTheDocument();
  expect(
    queryByRole('checkbox', { name: /Ignore unrecognized fields/ }),
  ).not.toBeInTheDocument();
  expect(queryByTestId('overwrite-modal-input')).not.toBeInTheDocument();
});

test('clears the ignore checkbox when a different file is selected', async () => {
  fetchMock.postOnce(DASHBOARD_IMPORT_URL, {
    status: 422,
    body: UNKNOWN_FIELD_ERRORS,
  });
  const utils = await importDashboard();
  const { findByTestId, getByRole, queryByTestId } = utils;
  await findByTestId('unknown-fields-list');
  fireEvent.click(
    getByRole('checkbox', { name: /Ignore unrecognized fields/ }),
  );

  fetchMock.postOnce(DASHBOARD_IMPORT_URL, { message: 'OK' });
  await selectAndImport(utils, 'other.zip');
  expect(queryByTestId('unknown-fields-list')).not.toBeInTheDocument();
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(DASHBOARD_IMPORT_URL)).toHaveLength(2),
  );
  const body = fetchMock.callHistory.lastCall(DASHBOARD_IMPORT_URL)?.options
    .body as FormData;
  expect(body.get('ignore_unknown_fields')).toBeNull();
});
