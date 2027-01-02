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
  act,
  fireEvent,
  render,
  screen,
  selectOption,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import type { ImportModelsModalProps } from 'src/components/ImportModal';
import { MemoryRouter } from 'react-router-dom';
import { QueryParamProvider } from 'use-query-params';
import { ReactRouter5Adapter } from 'use-query-params/adapters/react-router-5';
import CanvasList from '.';

const mockPush = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  // Keep the real history (use-query-params reads its location); stub push.
  useHistory: () => ({
    ...jest.requireActual('react-router-dom').useHistory(),
    push: mockPush,
  }),
}));
// Capture the props CanvasList hands the import modal: the modal
// reports the database passwords a bundle needs through the setters
// it is given and reads the fields back to render the inputs, so
// the wiring itself is what a regression here would break.
const mockImportModalProps: ImportModelsModalProps[] = [];
// Mock the modal's own module, not the `src/components` barrel:
// spreading `jest.requireActual('src/components')` loads the whole
// barrel from inside the mock factory, which cycles back into the
// modules under test and can leave their imports undefined.
jest.mock('src/components/ImportModal', () => ({
  ImportModal: (props: ImportModelsModalProps) => {
    mockImportModalProps.push(props);
    return props.show ? <dialog open /> : null;
  },
}));
jest.mock('src/middleware/realtime', () => ({
  connectRealtime: jest.fn(),
  subscribeRealtime: jest.fn(() => jest.fn()),
  subscribeRealtimeOpen: jest.fn(() => jest.fn()),
  subscribeRealtimeState: jest.fn(() => jest.fn()),
}));

const canvases = [0, 1].map(id => ({
  id,
  title: `canvas ${id}`,
  url: `/canvas/${id}/`,
  editors: [],
  changed_on_delta_humanized: '1 day ago',
  changed_by: { first_name: 'user', last_name: `${id}` },
  can_edit: true,
}));

beforeEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  mockPush.mockReset();
  mockImportModalProps.length = 0;
  fetchMock.get('glob:*/api/v1/canvas/_info*', {
    permissions: ['can_write'],
  });
  fetchMock.get('glob:*/api/v1/canvas/related/*', { count: 0, result: [] });
  fetchMock.get('glob:*/api/v1/canvas/?*', { result: canvases, count: 2 });
});

const renderList = () =>
  render(
    <MemoryRouter>
      <QueryParamProvider adapter={ReactRouter5Adapter}>
        <CanvasList user={{ userId: 1, firstName: 'a', lastName: 'b' }} />
      </QueryParamProvider>
    </MemoryRouter>,
    { useRedux: true },
  );

test('lists canvases linking to their pages', async () => {
  renderList();

  const link = await screen.findByRole('link', { name: 'canvas 1' });
  expect(link).toHaveAttribute('href', '/canvas/1/');
  expect(screen.getByText('canvas 0')).toBeInTheDocument();
});

test('offers sharing and deletion only on the canvases the user may change', async () => {
  // A viewer of canvas 1 whose role still has can_write: its share form would
  // open, and saving it would be refused.
  fetchMock.removeRoutes();
  fetchMock.get('glob:*/api/v1/canvas/_info*', {
    permissions: ['can_write'],
  });
  fetchMock.get('glob:*/api/v1/canvas/related/*', { count: 0, result: [] });
  fetchMock.get('glob:*/api/v1/canvas/?*', {
    result: [canvases[0], { ...canvases[1], can_edit: false }],
    count: 2,
  });
  renderList();

  await screen.findByRole('link', { name: 'canvas 1' });

  const edited = screen.getByRole('row', { name: /canvas 0/ });
  const viewed = screen.getByRole('row', { name: /canvas 1/ });
  expect(within(edited).getByTestId('share-action')).toBeInTheDocument();
  expect(within(edited).getByTestId('delete-action')).toBeInTheDocument();
  expect(within(viewed).queryByTestId('share-action')).not.toBeInTheDocument();
  expect(within(viewed).queryByTestId('delete-action')).not.toBeInTheDocument();
});

test('names a new canvas, then opens it', async () => {
  fetchMock.post('glob:*/api/v1/canvas/', { id: 42, result: {} });
  renderList();

  fireEvent.click(await screen.findByText('Canvas'));
  fireEvent.change(await screen.findByTestId('new-canvas-title'), {
    target: { value: '  Exec overview ' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Create' }));

  await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/canvas/42/'));
  const [call] = fetchMock.callHistory.calls('glob:*/api/v1/canvas/', {
    method: 'POST',
  });
  expect(JSON.parse(call.options.body as string)).toEqual({
    title: 'Exec overview',
  });
});

test('a canvas created without a name is untitled', async () => {
  fetchMock.post('glob:*/api/v1/canvas/', { id: 42, result: {} });
  renderList();

  fireEvent.click(await screen.findByText('Canvas'));
  fireEvent.click(await screen.findByRole('button', { name: 'Create' }));

  await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/canvas/42/'));
  const [call] = fetchMock.callHistory.calls('glob:*/api/v1/canvas/', {
    method: 'POST',
  });
  expect(JSON.parse(call.options.body as string)).toEqual({
    title: 'Untitled canvas',
  });
});

test('deletes a canvas after confirmation', async () => {
  fetchMock.delete('glob:*/api/v1/canvas/0', { message: 'OK' });
  renderList();

  const [deleteButton] = await screen.findAllByTestId('delete-action');
  fireEvent.click(deleteButton);
  expect(await screen.findByRole('dialog')).toHaveTextContent(
    'This deletes the canvas for everyone',
  );
  fireEvent.change(await screen.findByTestId('delete-modal-input'), {
    target: { value: 'DELETE' },
  });
  fireEvent.click(await screen.findByTestId('modal-confirm-button'));

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/canvas/0', {
        method: 'DELETE',
      }),
    ).toHaveLength(1),
  );
});

const holdCreate = () => {
  let release: (value: unknown) => void = () => {};
  const reply = new Promise(resolve => {
    release = resolve;
  });
  fetchMock.post('glob:*/api/v1/canvas/', () => reply);
  return release;
};

test('a second submit while creating does not create another canvas', async () => {
  const release = holdCreate();
  renderList();

  fireEvent.click(await screen.findByText('Canvas'));
  const input = await screen.findByTestId('new-canvas-title');
  fireEvent.keyDown(input, { key: 'Enter', keyCode: 13 });
  fireEvent.keyDown(input, { key: 'Enter', keyCode: 13 });
  fireEvent.click(screen.getByRole('button', { name: /Create/ }));

  release({ id: 42, result: {} });
  await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/canvas/42/'));
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/canvas/', { method: 'POST' }),
  ).toHaveLength(1);
});

test('closing the modal while creating stays on the list', async () => {
  const release = holdCreate();
  renderList();

  fireEvent.click(await screen.findByText('Canvas'));
  fireEvent.click(await screen.findByRole('button', { name: /Create/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

  release({ id: 42, result: {} });
  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/canvas/?*', {
        method: 'GET',
      }).length,
    ).toBeGreaterThan(1),
  );
  expect(mockPush).not.toHaveBeenCalled();
});

test('reopening the modal mounts a fresh title input, so it autofocuses again', async () => {
  renderList();

  fireEvent.click(await screen.findByText('Canvas'));
  const first = await screen.findByTestId('new-canvas-title');
  fireEvent.change(first, { target: { value: 'Draft name' } });
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  await waitFor(() => expect(first).not.toBeInTheDocument());

  fireEvent.click(screen.getByText('Canvas'));
  const second = await screen.findByTestId('new-canvas-title');
  expect(second).toHaveValue('');
});

test('shares a canvas by setting its editors from the list row', async () => {
  // Re-register from scratch: the shared setup answers every related/* call
  // with an empty result, which would leave the picker with no option.
  fetchMock.removeRoutes();
  fetchMock.get('glob:*/api/v1/canvas/_info*', {
    permissions: ['can_write'],
  });
  // The share form reads the canvas itself before it will save; registered
  // ahead of the list route, which would otherwise match this path too.
  fetchMock.get('glob:*/api/v1/canvas/0', {
    result: { editors: [], viewers: [] },
  });
  fetchMock.get('glob:*/api/v1/canvas/?*', { result: canvases, count: 2 });
  fetchMock.get('glob:*/api/v1/canvas/related/editors*', {
    count: 1,
    result: [{ value: 7, text: 'Alice', extra: { type: 1, active: true } }],
  });
  fetchMock.get('glob:*/api/v1/canvas/related/*', { count: 0, result: [] });
  fetchMock.put('glob:*/api/v1/canvas/0', { result: {} });
  renderList();

  const [shareButton] = await screen.findAllByTestId('share-action');
  fireEvent.click(shareButton);

  expect(await screen.findByRole('dialog')).toBeInTheDocument();
  await selectOption('Alice', 'Editors');
  fireEvent.click(await screen.findByTestId('modal-confirm-button'));

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/canvas/0', { method: 'PUT' }),
    ).toHaveLength(1),
  );
  const [call] = fetchMock.callHistory.calls('glob:*/api/v1/canvas/0', {
    method: 'PUT',
  });
  expect(JSON.parse(call.options.body as string)).toEqual({ editors: [7] });
});

test('offers import and per-row export with write and export permissions', async () => {
  fetchMock.removeRoutes();
  fetchMock.get('glob:*/api/v1/canvas/_info*', {
    permissions: ['can_write', 'can_export'],
  });
  fetchMock.get('glob:*/api/v1/canvas/related/*', { count: 0, result: [] });
  fetchMock.get('glob:*/api/v1/canvas/?*', { result: canvases, count: 2 });
  renderList();

  await screen.findByRole('link', { name: 'canvas 1' });
  expect(await screen.findAllByTestId('export-action')).toHaveLength(2);

  fireEvent.click(screen.getByTestId('import-button'));
  expect(await screen.findByRole('dialog')).toBeInTheDocument();
});

test('keeps the import modal password and SSH tunnel fields in state', async () => {
  // A bundle whose database needs a password stops at the modal's
  // password prompt; the fields it asks for must round-trip through
  // CanvasList state, as they do on DashboardList, or no password
  // input ever renders and the import cannot continue.
  renderList();

  await screen.findByRole('link', { name: 'canvas 1' });
  fireEvent.click(screen.getByTestId('import-button'));
  await screen.findByRole('dialog');

  const latest = () => mockImportModalProps[mockImportModalProps.length - 1];
  const file = 'databases/examples.yaml';
  const rounds: Array<
    [() => string[] | undefined, ((fields: string[]) => void) | undefined]
  > = [
    [() => latest().passwordFields, latest().setPasswordFields],
    [
      () => latest().sshTunnelPasswordFields,
      latest().setSSHTunnelPasswordFields,
    ],
    [
      () => latest().sshTunnelPrivateKeyFields,
      latest().setSSHTunnelPrivateKeyFields,
    ],
    [
      () => latest().sshTunnelPrivateKeyPasswordFields,
      latest().setSSHTunnelPrivateKeyPasswordFields,
    ],
  ];
  rounds.forEach(([fields, setFields]) => {
    expect(fields()).toEqual([]);
    expect(setFields).toBeInstanceOf(Function);
    act(() => setFields?.([file]));
    expect(fields()).toEqual([file]);
  });
  expect(latest().encryptedExtraFields).toEqual([]);
  expect(latest().setEncryptedExtraFields).toBeInstanceOf(Function);
  act(() =>
    latest().setEncryptedExtraFields?.([{ fileName: file, fields: [] }]),
  );
  expect(latest().encryptedExtraFields).toEqual([
    { fileName: file, fields: [] },
  ]);
});

test('offers duplicate only to editors, then opens the copy', async () => {
  fetchMock.removeRoutes();
  fetchMock.get('glob:*/api/v1/canvas/_info*', {
    permissions: ['can_write'],
  });
  fetchMock.get('glob:*/api/v1/canvas/related/*', { count: 0, result: [] });
  fetchMock.get('glob:*/api/v1/canvas/?*', {
    result: [canvases[0], { ...canvases[1], can_edit: false }],
    count: 2,
  });
  fetchMock.post('glob:*/api/v1/canvas/0/duplicate', { id: 42 });
  renderList();

  await screen.findByRole('link', { name: 'canvas 1' });
  const viewed = screen.getByRole('row', { name: /canvas 1/ });
  expect(
    within(viewed).queryByTestId('duplicate-action'),
  ).not.toBeInTheDocument();
  expect(within(viewed).queryByTestId('share-action')).not.toBeInTheDocument();
  expect(within(viewed).queryByTestId('delete-action')).not.toBeInTheDocument();

  const edited = screen.getByRole('row', { name: /canvas 0/ });
  fireEvent.click(within(edited).getByTestId('duplicate-action'));

  await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/canvas/42/'));
});

test('a second duplicate click while one is in flight makes no second copy', async () => {
  let resolveDuplicate: (value: unknown) => void = () => {};
  const reply = new Promise(resolve => {
    resolveDuplicate = resolve;
  });
  fetchMock.post('glob:*/api/v1/canvas/0/duplicate', () => reply);
  renderList();

  await screen.findByRole('link', { name: 'canvas 0' });
  const row = screen.getByRole('row', { name: /canvas 0/ });
  const action = within(row).getByTestId('duplicate-action');
  fireEvent.click(action);
  fireEvent.click(action);

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/canvas/0/duplicate'),
    ).toHaveLength(1),
  );
  resolveDuplicate({ id: 42 });
  await waitFor(() => expect(mockPush).toHaveBeenCalledWith('/canvas/42/'));
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/canvas/0/duplicate'),
  ).toHaveLength(1);
});
