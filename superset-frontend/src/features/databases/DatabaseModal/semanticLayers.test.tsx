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
  fireEvent,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import DatabaseModal from './index';

const mockHistoryPush = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useHistory: () => ({ push: mockHistoryPush }),
}));

// A provider form that is valid as soon as it renders.
jest.mock('@jsonforms/react', () => {
  const { useEffect: mockUseEffect } = jest.requireActual('react');
  return {
    ...jest.requireActual('@jsonforms/react'),
    JsonForms: ({
      onChange,
      readonly,
    }: {
      onChange: (value: { data: object; errors: unknown[] }) => void;
      readonly?: boolean;
    }) => {
      mockUseEffect(
        () => onChange({ data: { account: 'acme' }, errors: [] }),
        [],
      );
      return <input aria-label="Account" readOnly disabled={readonly} />;
    },
  };
});

const TYPES_ENDPOINT = 'glob:*/api/v1/semantic_layer/types';
const SCHEMA_ENDPOINT = 'glob:*/api/v1/semantic_layer/schema/configuration';
const CREATE_ENDPOINT = 'glob:*/api/v1/semantic_layer/';
const LAYER_ENDPOINT = 'glob:*/api/v1/semantic_layer/layer-1';
const AVAILABLE_DB_ENDPOINT = 'glob:*/api/v1/database/available*';

const schema = {
  type: 'object',
  properties: { account: { type: 'string', title: 'Account' } },
};

const baseProps = {
  show: true,
  databaseId: undefined,
  dbEngine: undefined,
  onHide: jest.fn(),
};

beforeEach(() => {
  fetchMock.clearHistory().removeRoutes();
  mockHistoryPush.mockReset();
  baseProps.onHide.mockReset();
  fetchMock.get(TYPES_ENDPOINT, {
    result: [
      {
        id: 'acme',
        name: 'Acme semantic layer',
        description: 'Uses an Acme service account.',
        short_name: 'Acme',
        logo_url: null,
      },
    ],
  });
  fetchMock.post(SCHEMA_ENDPOINT, { result: schema });
  fetchMock.post(CREATE_ENDPOINT, { result: { uuid: 'layer-1' } });
  fetchMock.get(LAYER_ENDPOINT, {
    result: {
      name: 'Acme',
      type: 'acme',
      configuration: { account: 'acme' },
    },
  });
  fetchMock.put(LAYER_ENDPOINT, { result: {} });
  fetchMock.get(AVAILABLE_DB_ENDPOINT, { databases: [] });
});

const DATASET_WRITER = {
  user: { roles: { Alpha: [['can_write', 'Dataset']] } },
};

const renderModal = (
  props: Record<string, unknown> = {},
  initialState: object = DATASET_WRITER,
) =>
  render(<DatabaseModal {...baseProps} {...props} />, {
    useRedux: true,
    initialState,
  });

async function connectAcme(
  props: Record<string, unknown> = {},
  initialState?: object,
) {
  renderModal({ kind: 'semantic_layer', ...props }, initialState);
  fireEvent.click(await screen.findByRole('button', { name: 'Acme' }));
  const connect = await screen.findByRole('button', { name: 'Connect' });
  await waitFor(() => expect(connect).toBeEnabled());
  fireEvent.click(connect);
  return screen.findByText('Semantic layer connected');
}

test('kind="semantic_layer" opens a semantic layer picker, not the database one', async () => {
  renderModal({ kind: 'semantic_layer' });
  expect(
    await screen.findByText('Select a semantic layer to connect'),
  ).toBeInTheDocument();
  expect(screen.getByText('Connect a semantic layer')).toBeInTheDocument();
  expect(
    await screen.findByRole('button', { name: 'Acme' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByText('Import database from file'),
  ).not.toBeInTheDocument();
  expect(fetchMock.callHistory.calls(AVAILABLE_DB_ENDPOINT)).toHaveLength(0);
});

test('the default kind connects a database and never lists semantic layers', async () => {
  renderModal();
  expect(
    await screen.findByText('Select a database to connect'),
  ).toBeInTheDocument();
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(AVAILABLE_DB_ENDPOINT)).toHaveLength(1),
  );
  expect(fetchMock.callHistory.calls(TYPES_ENDPOINT)).toHaveLength(0);
});

test('picking a provider opens step 2 with its short name and display name', async () => {
  renderModal({ kind: 'semantic_layer' });
  fireEvent.click(await screen.findByRole('button', { name: 'Acme' }));
  expect(
    await screen.findByText('Enter your Acme connection details'),
  ).toBeInTheDocument();
  expect(screen.getByText('STEP 2 OF 3')).toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: 'Display Name' })).toHaveValue(
    'Acme',
  );
  expect(screen.getByText('Uses an Acme service account.')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Back' }));
  expect(
    await screen.findByText('Select a semantic layer to connect'),
  ).toBeInTheDocument();
});

test('initialType opens directly on that provider form', async () => {
  renderModal({ kind: 'semantic_layer', initialType: 'acme' });
  expect(
    await screen.findByText('Enter your Acme connection details'),
  ).toBeInTheDocument();
});

test('a create ends on the finish step instead of closing', async () => {
  const onSemanticLayerChange = jest.fn();
  expect(await connectAcme({ onSemanticLayerChange })).toBeInTheDocument();
  expect(screen.getByText('STEP 3 OF 3')).toBeInTheDocument();
  expect(onSemanticLayerChange).toHaveBeenCalledTimes(1);
  expect(baseProps.onHide).not.toHaveBeenCalled();
  const [, request] = fetchMock.callHistory.lastCall(CREATE_ENDPOINT)!.args as [
    string,
    { body: string },
  ];
  expect(JSON.parse(request.body)).toEqual({
    name: 'Acme',
    type: 'acme',
    configuration: { account: 'acme' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Finish' }));
  expect(baseProps.onHide).toHaveBeenCalledTimes(1);
});

test('"Add semantic views" opens the new semantic view dialog for the new layer', async () => {
  await connectAcme();
  fireEvent.click(screen.getByRole('button', { name: 'Add semantic views' }));
  expect(baseProps.onHide).toHaveBeenCalledTimes(1);
  expect(mockHistoryPush).toHaveBeenCalledWith(
    '/tablemodelview/list/?create=semantic_view&semantic_layer=layer-1',
  );
});

test('"Add semantic views" is hidden from someone who cannot create datasets', async () => {
  await connectAcme({}, { user: { roles: {} } });
  expect(
    screen.queryByRole('button', { name: 'Add semantic views' }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText(
      'Add semantic views to chart its metrics and dimensions.',
    ),
  ).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Finish' })).toBeEnabled();
});

test('a host callback keeps "Add semantic views" without dataset access', async () => {
  const onSemanticLayerConnected = jest.fn();
  await connectAcme({ onSemanticLayerConnected }, { user: { roles: {} } });
  fireEvent.click(screen.getByRole('button', { name: 'Add semantic views' }));
  expect(onSemanticLayerConnected).toHaveBeenCalledWith('layer-1');
});

test('a host can take over the finish step actions', async () => {
  const onSemanticLayerConnected = jest.fn();
  await connectAcme({ onSemanticLayerConnected });
  fireEvent.click(screen.getByRole('button', { name: 'Add semantic views' }));
  fireEvent.click(screen.getByRole('button', { name: 'Finish' }));
  expect(onSemanticLayerConnected.mock.calls).toEqual([
    ['layer-1'],
    ['layer-1'],
  ]);
  expect(mockHistoryPush).not.toHaveBeenCalled();
});

test('Back from the finish step edits the layer just created', async () => {
  await connectAcme();
  fireEvent.click(screen.getByRole('button', { name: 'Back' }));
  // The layer exists, so this saves it rather than connecting another.
  const save = await screen.findByRole('button', { name: 'Save' });
  expect(
    screen.queryByRole('button', { name: 'Connect' }),
  ).not.toBeInTheDocument();
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.change(screen.getByRole('textbox', { name: 'Display Name' }), {
    target: { value: 'Acme prod' },
  });
  fireEvent.click(save);
  expect(
    await screen.findByText('Semantic layer connected'),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.calls(CREATE_ENDPOINT)).toHaveLength(1);
  const [, request] = fetchMock.callHistory.lastCall(LAYER_ENDPOINT)!.args as [
    string,
    { body: string; method: string },
  ];
  expect(request.method).toBe('PUT');
  expect(JSON.parse(request.body)).toEqual({
    name: 'Acme prod',
    configuration: { account: 'acme' },
  });
});

test('editing a semantic layer uses Basic and Advanced tabs like a database', async () => {
  renderModal({ semanticLayerUuid: 'layer-1' });
  expect(await screen.findByRole('tab', { name: 'Basic' })).toBeInTheDocument();
  expect(screen.getByText('Edit semantic layer')).toBeInTheDocument();
  expect(screen.getByRole('textbox', { name: 'Display Name' })).toHaveValue(
    'Acme',
  );
  expect(
    screen.queryByText('Select a semantic layer to connect'),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: 'Advanced' }));
  expect(
    await screen.findByRole('button', { name: 'Reload metadata' }),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument();
  // The footer's Close, beside the modal's own close icon.
  expect(screen.getAllByRole('button', { name: 'Close' })).toHaveLength(2);
});

test('Back is disabled while a create is in flight', async () => {
  let finishCreate!: (value: unknown) => void;
  fetchMock.removeRoutes();
  fetchMock.get(TYPES_ENDPOINT, {
    result: [{ id: 'acme', name: 'Acme semantic layer', short_name: 'Acme' }],
  });
  fetchMock.post(SCHEMA_ENDPOINT, { result: schema });
  fetchMock.post(
    CREATE_ENDPOINT,
    () =>
      new Promise(resolve => {
        finishCreate = resolve;
      }),
  );
  renderModal({ kind: 'semantic_layer' });
  fireEvent.click(await screen.findByRole('button', { name: 'Acme' }));
  const connect = await screen.findByRole('button', { name: 'Connect' });
  await waitFor(() => expect(connect).toBeEnabled());
  fireEvent.click(connect);
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(CREATE_ENDPOINT)).toHaveLength(1),
  );
  expect(screen.getByRole('button', { name: 'Back' })).toBeDisabled();
  // The request already holds the form values, so the form is locked.
  expect(screen.getByRole('textbox', { name: 'Display Name' })).toBeDisabled();
  expect(screen.getByRole('textbox', { name: 'Account' })).toBeDisabled();
  finishCreate({ result: { uuid: 'layer-1' } });
  expect(
    await screen.findByText('Semantic layer connected'),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Finish' })).toBeEnabled();
});

test('a failed save from the Advanced tab shows its error on the Basic tab', async () => {
  fetchMock.removeRoutes();
  fetchMock.get(TYPES_ENDPOINT, {
    result: [{ id: 'acme', name: 'Acme semantic layer', short_name: 'Acme' }],
  });
  fetchMock.post(SCHEMA_ENDPOINT, { result: schema });
  fetchMock.get(LAYER_ENDPOINT, {
    result: { name: 'Acme', type: 'acme', configuration: { account: 'acme' } },
  });
  fetchMock.put(LAYER_ENDPOINT, {
    status: 422,
    body: { message: 'Name already exists: Acme' },
  });
  renderModal({ semanticLayerUuid: 'layer-1' });
  fireEvent.click(await screen.findByRole('tab', { name: 'Advanced' }));
  const save = screen.getByRole('button', { name: 'Save' });
  await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save);
  expect(await screen.findByRole('alert')).toHaveTextContent(
    'Name already exists: Acme',
  );
  expect(screen.getByRole('tab', { name: 'Basic' })).toHaveAttribute(
    'aria-selected',
    'true',
  );
});

test('a failed database list shows an error with Try again on the shared picker', async () => {
  fetchMock.removeRoutes();
  fetchMock.get(TYPES_ENDPOINT, {
    result: [{ id: 'acme', name: 'Acme semantic layer', short_name: 'Acme' }],
  });
  fetchMock.get(AVAILABLE_DB_ENDPOINT, 500, { repeat: 1 });
  let finishRetry!: (value: unknown) => void;
  fetchMock.get(
    AVAILABLE_DB_ENDPOINT,
    () =>
      new Promise(resolve => {
        finishRetry = resolve;
      }),
  );
  renderModal({
    kind: 'connection',
    canConnectDatabase: true,
    canConnectSemanticLayer: true,
  });
  expect(
    await screen.findByText(
      'Unable to load databases. Try again or ask your administrator for help.',
    ),
  ).toBeInTheDocument();
  // An empty list would only offer "Other", so it's hidden with the error.
  expect(
    screen.queryByText('Or choose from all databases'),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  // The retry shows it is loading instead of an empty picker.
  expect(await screen.findByTestId('loading-indicator')).toBeInTheDocument();
  finishRetry({
    databases: [{ name: 'PostgreSQL', engine: 'postgresql', preferred: true }],
  });
  expect(
    await screen.findByRole('button', { name: 'PostgreSQL' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByText(
      'Unable to load databases. Try again or ask your administrator for help.',
    ),
  ).not.toBeInTheDocument();
});

test('an engine shortcut that matches no available engine falls back to the shared picker', async () => {
  renderModal({
    kind: 'connection',
    canConnectDatabase: true,
    canConnectSemanticLayer: true,
    dbEngine: 'NotInstalled',
  });
  // The semantic layer types load instead of waiting on a shortcut that
  // never takes effect.
  expect(
    await screen.findByRole('button', { name: 'Acme' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByText('Loading semantic layer types…'),
  ).not.toBeInTheDocument();
});

test('a retry that finds the shortcut engine keeps the picker the user is on', async () => {
  fetchMock.removeRoutes();
  fetchMock.get(TYPES_ENDPOINT, {
    result: [{ id: 'acme', name: 'Acme semantic layer', short_name: 'Acme' }],
  });
  fetchMock.post(SCHEMA_ENDPOINT, { result: schema });
  fetchMock.get(AVAILABLE_DB_ENDPOINT, 500, { repeat: 1 });
  fetchMock.get(AVAILABLE_DB_ENDPOINT, {
    databases: [{ name: 'PostgreSQL', engine: 'postgresql', preferred: true }],
  });
  renderModal({
    kind: 'connection',
    canConnectDatabase: true,
    canConnectSemanticLayer: true,
    dbEngine: 'PostgreSQL',
  });
  fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
  expect(
    await screen.findByRole('button', { name: 'PostgreSQL' }),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Acme' })).toBeInTheDocument();
  expect(
    screen.queryByText(/Enter the required PostgreSQL credentials/),
  ).not.toBeInTheDocument();
});
