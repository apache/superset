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
import {
  render,
  screen,
  waitFor,
  fireEvent,
  cleanup,
  userEvent,
  act,
  defaultStore as store,
} from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import { SupersetClient } from '@superset-ui/core';
import { Constants } from '@superset-ui/core/components';
import { getErrorMessageComponentRegistry } from 'src/components/ErrorMessage';
import mockDatasource from 'spec/fixtures/mockDatasource';
import React from 'react';
import DatasourceModalComponent, { buildExtraJsonObject } from '.';

// Cast to accept partial mock props in tests
const DatasourceModal = DatasourceModalComponent as unknown as React.FC<
  Record<string, any>
>;

// Define your constants here
const SAVE_ENDPOINT = 'glob:*/api/v1/dataset/7';
const SAVE_PAYLOAD = { new: 'data' };
const SAVE_DATASOURCE_ENDPOINT = 'glob:*/api/v1/dataset/7?override_columns=*';
const GET_DATASOURCE_ENDPOINT = 'glob:*/api/v1/dataset/7';
const GET_DATABASE_ENDPOINT = 'glob:*/api/v1/database/?q=*';
const SOURCE_COLUMNS_ENDPOINT = 'glob:*/datasource/external_metadata_by_name/*';

const mockedProps = {
  datasource: mockDatasource['7__table'],
  addSuccessToast: () => {},
  addDangerToast: () => {},
  onChange: () => {},
  onHide: () => {},
  show: true,
  onDatasourceSave: jest.fn(),
};

let container: HTMLElement;
const routeProps = {
  history: {},
  location: {},
  match: {},
};
async function renderAndWait(props = mockedProps) {
  const { container: renderedContainer } = render(
    <DatasourceModal {...props} {...routeProps} />,
    { store, useRouter: true },
  );

  container = renderedContainer;
}

// A modal that wasn't handed an `etag` reads the dataset itself and can't save
// until that lands, so tests must wait before acting on the Save button.
async function waitForSaveEnabled() {
  await waitFor(() =>
    expect(screen.getByTestId('datasource-modal-save')).toBeEnabled(),
  );
}

beforeEach(async () => {
  fetchMock.clearHistory().removeRoutes();
  cleanup();
  fetchMock.post(SAVE_ENDPOINT, SAVE_PAYLOAD);
  fetchMock.put(SAVE_DATASOURCE_ENDPOINT, {});
  fetchMock.get(GET_DATASOURCE_ENDPOINT, { result: {} });
  fetchMock.get(GET_DATABASE_ENDPOINT, { result: [] });
  renderAndWait();
  await waitForSaveEnabled();
});

afterEach(() => {
  jest.useRealTimers();
});

test('renders', async () => {
  expect(container).toBeDefined();
});

test('renders the component', () => {
  expect(screen.getByText('Edit Dataset')).toBeInTheDocument();
});

test('renders a Modal', async () => {
  expect(screen.getByRole('dialog')).toBeInTheDocument();
});

test('renders a DatasourceEditor', async () => {
  expect(screen.getByTestId('datasource-editor')).toBeInTheDocument();
});

test('disables the save button when the datasource is managed externally', () => {
  // the render is currently in a before operation, so it needs to be cleaned up
  // we could alternatively move all the renders back into the tests or find a better
  // way to automatically render but still allow to pass in props with the tests
  cleanup();

  renderAndWait({
    ...mockedProps,
    datasource: { ...mockedProps.datasource, is_managed_externally: true },
  });
  const saveButton = screen.getByTestId('datasource-modal-save');
  expect(saveButton).toBeDisabled();
});

test('calls the onDatasourceSave function when the save button is clicked', async () => {
  cleanup();
  const onDatasourceSave = jest.fn();

  renderAndWait({
    ...mockedProps,
    onDatasourceSave:
      onDatasourceSave as unknown as typeof mockedProps.onDatasourceSave,
  });
  await waitForSaveEnabled();
  const saveButton = screen.getByTestId('datasource-modal-save');
  fireEvent.click(saveButton);
  const okButton = await screen.findByRole('button', { name: 'Confirm' });
  fireEvent.click(okButton);
  await waitFor(() => {
    expect(onDatasourceSave).toHaveBeenCalled();
  });
  const putCall = fetchMock.callHistory
    .calls()
    .find(
      call =>
        call.url.includes('/api/v1/dataset/7') &&
        call.options?.method === 'put',
    );
  expect(JSON.parse(putCall?.options?.body as string).editors).toEqual([1]);
});

test('sends a cleared default datetime column as null so the save clears it', async () => {
  cleanup();
  const onDatasourceSave = jest.fn();

  // Clearing the Select in the editor leaves `main_dttm_col` undefined.
  const { main_dttm_col: _cleared, ...clearedDatasource } =
    mockedProps.datasource;
  renderAndWait({
    ...mockedProps,
    datasource: clearedDatasource as typeof mockedProps.datasource,
    onDatasourceSave:
      onDatasourceSave as unknown as typeof mockedProps.onDatasourceSave,
  });
  await waitForSaveEnabled();
  fireEvent.click(screen.getByTestId('datasource-modal-save'));
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));
  await waitFor(() => {
    expect(onDatasourceSave).toHaveBeenCalled();
  });
  const putCall = fetchMock.callHistory
    .calls()
    .find(
      call =>
        call.url.includes('/api/v1/dataset/7') &&
        call.options?.method === 'put',
    );
  const body = JSON.parse(putCall?.options?.body as string);
  expect(body).toHaveProperty('main_dttm_col', null);
});

test('saves dataset certification from Settings without dropping Extra metadata', async () => {
  cleanup();
  renderAndWait({
    ...mockedProps,
    datasource: {
      ...mockedProps.datasource,
      extra: JSON.stringify({
        custom_key: { enabled: true },
        warning_markdown: 'Use only finalized records',
      }),
    } as typeof mockedProps.datasource & { extra: string },
  });

  await userEvent.click(await screen.findByRole('tab', { name: 'Settings' }));

  const defaultUrlLabel = await screen.findByText('Default URL');
  const defaultUrl = defaultUrlLabel
    .closest('.ant-form-item')
    ?.querySelector('input');
  expect(defaultUrl).not.toBeNull();
  const certifiedBy = await screen.findByPlaceholderText('Certified by');
  const details = screen.getByPlaceholderText('Certification details');

  jest.useFakeTimers();
  fireEvent.change(defaultUrl as HTMLInputElement, {
    target: { value: '/dashboard/7/' },
  });
  fireEvent.change(certifiedBy, { target: { value: 'E2E Team' } });
  fireEvent.change(details, {
    target: { value: 'Reviewed for production' },
  });
  act(() => {
    jest.advanceTimersByTime(Constants.FAST_DEBOUNCE);
  });
  jest.useRealTimers();

  fireEvent.click(screen.getByTestId('datasource-modal-save'));
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));

  await waitFor(() => {
    const putCall = fetchMock.callHistory
      .calls()
      .find(
        call =>
          call.url.includes('/api/v1/dataset/7') &&
          call.options?.method === 'put',
      );
    expect(putCall).toBeDefined();

    const payload = JSON.parse(putCall?.options?.body as string);
    expect(payload.default_endpoint).toBe('/dashboard/7/');
    expect(JSON.parse(payload.extra)).toEqual({
      custom_key: { enabled: true },
      warning_markdown: 'Use only finalized records',
      certification: {
        certified_by: 'E2E Team',
        details: 'Reviewed for production',
      },
    });
  });
});

test('shows existing dataset certification in Settings', async () => {
  cleanup();
  renderAndWait({
    ...mockedProps,
    datasource: {
      ...mockedProps.datasource,
      extra: JSON.stringify({
        certification: {
          certified_by: 'Data Platform Team',
          details: 'Source of truth',
        },
      }),
    } as typeof mockedProps.datasource & { extra: string },
  });

  await userEvent.click(await screen.findByRole('tab', { name: 'Settings' }));

  expect(await screen.findByPlaceholderText('Certified by')).toHaveValue(
    'Data Platform Team',
  );
  expect(screen.getByPlaceholderText('Certification details')).toHaveValue(
    'Source of truth',
  );
});

test('disables save while a column sync preview is open', async () => {
  fetchMock.get(SOURCE_COLUMNS_ENDPOINT, [
    { column_name: 'brand_new', type: 'VARCHAR', is_dttm: false },
  ]);
  await waitForSaveEnabled();
  await userEvent.click(screen.getByTestId('collection-tab-Columns'));
  await userEvent.click(
    screen.getByRole('button', { name: /sync columns from source/i }),
  );
  await screen.findByText(/review the changes from the source/i);

  const saveButton = screen.getByTestId('datasource-modal-save');
  expect(saveButton).toBeDisabled();
  await userEvent.hover(saveButton.parentElement as HTMLElement);
  expect(
    await screen.findByText(
      'Apply or Discard the changes from "Sync columns from source" first.',
    ),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByRole('button', { name: 'Discard' }));
  await waitFor(() =>
    expect(screen.getByTestId('datasource-modal-save')).toBeEnabled(),
  );
});

test('should render error dialog', async () => {
  const putSpy = jest
    .spyOn(SupersetClient, 'put')
    .mockRejectedValue(new Error('Something went wrong'));

  const saveButton = screen.getByTestId('datasource-modal-save');
  fireEvent.click(saveButton);
  const okButton = await screen.findByRole('button', { name: 'Confirm' });
  fireEvent.click(okButton);

  const errorElements = await screen.findAllByText('Error saving dataset');
  const errorDiv = errorElements.find(el => el.closest('div'));
  expect(errorDiv).toBeInTheDocument();
  putSpy.mockRestore();
});

test('sends the supplied etag as If-Match so a stale save is refused', async () => {
  cleanup();
  renderAndWait({ ...mockedProps, etag: '"v1"' } as typeof mockedProps);

  fireEvent.click(screen.getByTestId('datasource-modal-save'));
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));

  await waitFor(() => {
    const putCall = fetchMock.callHistory
      .calls()
      .find(call => call.options?.method === 'put');
    expect(
      new Headers(putCall?.options?.headers as HeadersInit).get('If-Match'),
    ).toEqual('"v1"');
  });
});

test('reads the etag from the dataset when the caller supplies none', async () => {
  cleanup();
  fetchMock.clearHistory().removeRoutes();
  fetchMock.put(SAVE_DATASOURCE_ENDPOINT, {});
  fetchMock.get(GET_DATASOURCE_ENDPOINT, {
    body: { result: {} },
    headers: { ETag: '"v2"' },
  });
  fetchMock.get(GET_DATABASE_ENDPOINT, { result: [] });

  renderAndWait();

  // The form is seeded from the same read as the validator, so saving is
  // unavailable until it lands.
  expect(screen.getByTestId('datasource-modal-save')).toBeDisabled();
  await screen.findByTestId('datasource-editor');

  fireEvent.click(screen.getByTestId('datasource-modal-save'));
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));

  await waitFor(() => {
    const putCall = fetchMock.callHistory
      .calls()
      .find(call => call.options?.method === 'put');
    expect(
      new Headers(putCall?.options?.headers as HeadersInit).get('If-Match'),
    ).toEqual('"v2"');
  });
});

test('never saves unguarded while the validator read is in flight', async () => {
  cleanup();
  fetchMock.clearHistory().removeRoutes();
  fetchMock.put(SAVE_DATASOURCE_ENDPOINT, {});
  // A read that never resolves: the save path must stay closed rather than
  // fall through to an unconditional PUT.
  fetchMock.get(GET_DATASOURCE_ENDPOINT, new Promise(() => {}));
  fetchMock.get(GET_DATABASE_ENDPOINT, { result: [] });

  renderAndWait();

  const saveButton = await screen.findByTestId('datasource-modal-save');
  expect(saveButton).toBeDisabled();
  fireEvent.click(saveButton);

  expect(
    fetchMock.callHistory.calls().find(call => call.options?.method === 'put'),
  ).toBeUndefined();
});

test('shows a conflict dialog instead of a generic error on 412', async () => {
  const putSpy = jest
    .spyOn(SupersetClient, 'put')
    .mockRejectedValue(new Response('', { status: 412 }));

  try {
    fireEvent.click(screen.getByTestId('datasource-modal-save'));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));

    const conflictElements = await screen.findAllByText(
      'Dataset changed since you opened it',
    );
    expect(conflictElements.length).toBeGreaterThan(0);
    expect(screen.queryByText('Error saving dataset')).not.toBeInTheDocument();
  } finally {
    putSpy.mockRestore();
  }
});

test('a save whose column refresh failed says it saved and can be saved again', async () => {
  // The update commits before the column refresh runs. The 422 says so, and
  // carries the ETag of the version the update wrote.
  const putSpy = jest.spyOn(SupersetClient, 'put').mockRejectedValueOnce(
    new Response(
      JSON.stringify({
        message:
          'The dataset was saved, but its columns could not be refreshed ' +
          'from its SQL: no such column: no_such_col',
        saved: true,
      }),
      { status: 422, headers: { ETag: '"v2"' } },
    ),
  );
  const onHide = jest.fn();
  cleanup();
  renderAndWait({ ...mockedProps, onHide, etag: '"v1"' } as typeof mockedProps);

  try {
    fireEvent.click(screen.getByTestId('datasource-modal-save'));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));

    expect(
      (await screen.findAllByText('Dataset saved, columns not refreshed'))
        .length,
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByText(/no such column: no_such_col/).length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText('Error saving dataset')).not.toBeInTheDocument();
    // The editor stays open so the SQL can be fixed.
    expect(onHide).not.toHaveBeenCalled();

    // Saving again sends the saved version's ETag, not the one the modal
    // opened with, so it isn't refused as a stale tab.
    putSpy.mockClear();
    fireEvent.click(screen.getByTestId('datasource-modal-save'));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(1));
    expect(putSpy.mock.calls[0][0].headers).toEqual({ 'If-Match': '"v2"' });
  } finally {
    putSpy.mockRestore();
  }
});

test('a saved edit whose refresh failed for another reason is not a failed save', async () => {
  // Failures other than the dataset's SQL keep the SIP-40 error body, with
  // `saved` and the saved version's ETag added.
  const putSpy = jest.spyOn(SupersetClient, 'put').mockRejectedValueOnce(
    new Response(
      JSON.stringify({
        errors: [
          {
            message: 'unable to open database file',
            error_type: 'GENERIC_DB_ENGINE_ERROR',
            level: 'error',
            extra: {},
          },
        ],
        saved: true,
      }),
      { status: 400, headers: { ETag: '"v2"' } },
    ),
  );
  // Some errors, such as an OAuth2 redirect, need their own component.
  const registry = getErrorMessageComponentRegistry();
  registry.registerValue('GENERIC_DB_ENGINE_ERROR', ({ error }) => (
    <div>Custom: {error.message}</div>
  ));
  cleanup();
  renderAndWait({ ...mockedProps, etag: '"v1"' } as typeof mockedProps);

  try {
    fireEvent.click(screen.getByTestId('datasource-modal-save'));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));

    expect(
      (await screen.findAllByText('Dataset saved, columns not refreshed'))
        .length,
    ).toBeGreaterThan(0);
    expect(
      screen.getAllByText('Custom: unable to open database file').length,
    ).toBeGreaterThan(0);
    expect(screen.queryByText('Error saving dataset')).not.toBeInTheDocument();

    putSpy.mockClear();
    fireEvent.click(screen.getByTestId('datasource-modal-save'));
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(1));
    expect(putSpy.mock.calls[0][0].headers).toEqual({ 'If-Match': '"v2"' });
  } finally {
    registry.remove('GENERIC_DB_ENGINE_ERROR');
    putSpy.mockRestore();
  }
});

test('does not offer a column sync for a physical dataset', async () => {
  // The API reports a physical dataset's SQL as `null`; the editor emits `''`
  // on its first change, which must not read as a SQL change.
  cleanup();
  fetchMock.clearHistory().removeRoutes();
  fetchMock.post(SAVE_ENDPOINT, SAVE_PAYLOAD);
  fetchMock.put(SAVE_DATASOURCE_ENDPOINT, {});
  fetchMock.get(GET_DATASOURCE_ENDPOINT, { result: {} });
  fetchMock.get(GET_DATABASE_ENDPOINT, { result: [] });

  render(
    <DatasourceModal
      {...mockedProps}
      datasource={{ ...mockedProps.datasource, sql: null }}
      etag='"v1"'
    />,
    { store, useRouter: true },
  );

  await userEvent.click(await screen.findByRole('tab', { name: 'Settings' }));
  const certifiedBy = await screen.findByPlaceholderText('Certified by');
  jest.useFakeTimers();
  fireEvent.change(certifiedBy, { target: { value: 'E2E Team' } });
  act(() => {
    jest.advanceTimersByTime(Constants.FAST_DEBOUNCE);
  });
  jest.useRealTimers();

  await waitForSaveEnabled();
  fireEvent.click(screen.getByTestId('datasource-modal-save'));

  await waitFor(() => {
    expect(screen.getByText('Confirm save')).toBeInTheDocument();
  });
  expect(
    screen.queryByText('Automatically sync columns'),
  ).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));

  await waitFor(() => {
    const putCalls = fetchMock.callHistory
      .calls()
      .filter(
        call =>
          call.url.includes('/api/v1/dataset/7') &&
          call.options?.method === 'put',
      );
    expect(putCalls.length).toBeGreaterThan(0);
    expect(putCalls[putCalls.length - 1].url).toContain(
      'override_columns=false',
    );
  });
});

test('does not offer a column sync when its own read reports null SQL', async () => {
  // The caller's snapshot still holds SQL, but the read this modal edits
  // against says the dataset is physical; that read is the baseline.
  cleanup();
  fetchMock.clearHistory().removeRoutes();
  fetchMock.post(SAVE_ENDPOINT, SAVE_PAYLOAD);
  fetchMock.put(SAVE_DATASOURCE_ENDPOINT, {});
  fetchMock.get(GET_DATASOURCE_ENDPOINT, {
    body: { result: { ...mockedProps.datasource, sql: null } },
    headers: { ETag: '"v2"' },
  });
  fetchMock.get(GET_DATABASE_ENDPOINT, { result: [] });

  render(
    <DatasourceModal
      {...mockedProps}
      datasource={{
        ...mockedProps.datasource,
        sql: 'SELECT * FROM stale_table',
      }}
    />,
    { store, useRouter: true },
  );

  await waitForSaveEnabled();
  fireEvent.click(screen.getByTestId('datasource-modal-save'));

  await waitFor(() => {
    expect(screen.getByText('Confirm save')).toBeInTheDocument();
  });
  expect(
    screen.queryByText('Automatically sync columns'),
  ).not.toBeInTheDocument();
});

test('does not sync columns once a SQL change is reverted', async () => {
  cleanup();
  fetchMock.clearHistory().removeRoutes();
  fetchMock.post(SAVE_ENDPOINT, SAVE_PAYLOAD);
  fetchMock.put(SAVE_DATASOURCE_ENDPOINT, {});
  fetchMock.get(GET_DATASOURCE_ENDPOINT, { result: {} });
  fetchMock.get(GET_DATABASE_ENDPOINT, { result: [] });
  const original = {
    ...mockedProps.datasource,
    sql: 'SELECT * FROM original_table',
  };

  const { rerender } = render(
    <DatasourceModal {...mockedProps} datasource={original} etag='"v1"' />,
    { store, useRouter: true },
  );
  // A SQL change ticks the sync checkbox; changing it back hides it.
  rerender(
    <DatasourceModal
      {...mockedProps}
      datasource={{ ...original, sql: 'SELECT * FROM new_table' }}
      etag='"v1"'
    />,
  );
  rerender(
    <DatasourceModal {...mockedProps} datasource={original} etag='"v1"' />,
  );

  await waitForSaveEnabled();
  fireEvent.click(screen.getByTestId('datasource-modal-save'));
  await waitFor(() => {
    expect(screen.getByText('Confirm save')).toBeInTheDocument();
  });
  expect(
    screen.queryByText('Automatically sync columns'),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));

  await waitFor(() => {
    const putCalls = fetchMock.callHistory
      .calls()
      .filter(
        call =>
          call.url.includes('/api/v1/dataset/7') &&
          call.options?.method === 'put',
      );
    expect(putCalls.length).toBeGreaterThan(0);
    expect(putCalls[putCalls.length - 1].url).toContain(
      'override_columns=false',
    );
  });
});

test('shows sync columns checkbox when SQL changes', async () => {
  cleanup();
  const datasourceWithSQL = {
    ...mockedProps.datasource,
    sql: 'SELECT * FROM original_table',
  };
  const modifiedDatasource = {
    ...datasourceWithSQL,
    sql: 'SELECT * FROM new_table', // Different SQL to trigger checkbox
  };

  const { rerender } = render(
    <DatasourceModal
      {...mockedProps}
      datasource={datasourceWithSQL}
      etag='"v1"'
    />,
    { store, useRouter: true },
  );

  // Update with modified SQL
  rerender(
    <DatasourceModal
      {...mockedProps}
      datasource={modifiedDatasource}
      etag='"v1"'
    />,
  );

  await waitForSaveEnabled();
  const saveButton = screen.getByTestId('datasource-modal-save');
  fireEvent.click(saveButton);

  // Wait for confirmation modal to appear
  await waitFor(() => {
    expect(screen.getByText('Confirm save')).toBeInTheDocument();
  });

  // Checkbox should be present and checked by default when SQL changes
  const checkbox = await screen.findByRole('checkbox');
  expect(checkbox).toBeInTheDocument();
  expect(checkbox).toBeChecked();

  // Should show the sync columns message
  expect(screen.getByText('Automatically sync columns')).toBeInTheDocument();
});

test('syncs columns when checkbox is checked and submits with override_columns=true', async () => {
  const datasourceWithSQL = {
    ...mockedProps.datasource,
    sql: 'SELECT * FROM original_table',
  };
  const modifiedDatasource = {
    ...datasourceWithSQL,
    sql: 'SELECT * FROM new_table',
  };

  // Render with the initial datasource
  cleanup();
  fetchMock.clearHistory().removeRoutes();
  fetchMock.post(SAVE_ENDPOINT, SAVE_PAYLOAD);
  fetchMock.put(SAVE_DATASOURCE_ENDPOINT, {});
  fetchMock.get(GET_DATASOURCE_ENDPOINT, { result: {} });
  fetchMock.get(GET_DATABASE_ENDPOINT, { result: [] });

  const { rerender } = render(
    <DatasourceModal
      {...mockedProps}
      datasource={datasourceWithSQL}
      etag='"v1"'
    />,
    { store, useRouter: true },
  );

  // Update with modified SQL to trigger checkbox
  rerender(
    <DatasourceModal
      {...mockedProps}
      datasource={modifiedDatasource}
      etag='"v1"'
    />,
  );

  await waitForSaveEnabled();
  const saveButton = screen.getByTestId('datasource-modal-save');
  fireEvent.click(saveButton);

  // Wait for confirmation modal to appear
  await waitFor(() => {
    expect(screen.getByText('Confirm save')).toBeInTheDocument();
  });

  // Checkbox should be present and checked by default when SQL changes
  const checkbox = await screen.findByRole('checkbox');
  expect(checkbox).toBeChecked();

  // Click OK to submit
  const okButton = screen.getByRole('button', { name: 'Confirm' });
  fireEvent.click(okButton);

  // Verify the PUT request was made with override_columns=true
  await waitFor(() => {
    const putCalls = fetchMock.callHistory
      .calls()
      .filter(
        call =>
          call.url.includes('/api/v1/dataset/7') &&
          call.url.includes('override_columns') &&
          call.options?.method === 'put',
      );
    expect(putCalls.length).toBeGreaterThan(0);
    expect(putCalls[putCalls.length - 1].url).toContain(
      'override_columns=true',
    );
  });
});

test('does not sync columns when checkbox is unchecked and submits with override_columns=false', async () => {
  const datasourceWithSQL = {
    ...mockedProps.datasource,
    sql: 'SELECT * FROM original_table',
  };
  const modifiedDatasource = {
    ...datasourceWithSQL,
    sql: 'SELECT * FROM new_table',
  };

  // Render with the initial datasource
  cleanup();
  fetchMock.clearHistory().removeRoutes();
  fetchMock.post(SAVE_ENDPOINT, SAVE_PAYLOAD);
  fetchMock.put(SAVE_DATASOURCE_ENDPOINT, {});
  fetchMock.get(GET_DATASOURCE_ENDPOINT, { result: {} });
  fetchMock.get(GET_DATABASE_ENDPOINT, { result: [] });

  const { rerender } = render(
    <DatasourceModal
      {...mockedProps}
      datasource={datasourceWithSQL}
      etag='"v1"'
    />,
    { store, useRouter: true },
  );

  // Update with modified SQL to trigger checkbox
  rerender(
    <DatasourceModal
      {...mockedProps}
      datasource={modifiedDatasource}
      etag='"v1"'
    />,
  );

  await waitForSaveEnabled();
  const saveButton = screen.getByTestId('datasource-modal-save');
  fireEvent.click(saveButton);

  // Wait for confirmation modal to appear
  await waitFor(() => {
    expect(screen.getByText('Confirm save')).toBeInTheDocument();
  });

  // Checkbox should be present and checked by default when SQL changes
  const checkbox = await screen.findByRole('checkbox');
  expect(checkbox).toBeChecked();

  // Uncheck the checkbox
  fireEvent.click(checkbox);

  // Verify checkbox is now unchecked
  expect(checkbox).not.toBeChecked();

  // Click OK to submit
  const okButton = screen.getByRole('button', { name: 'Confirm' });
  fireEvent.click(okButton);

  // Verify the PUT request was made with override_columns=false
  await waitFor(() => {
    const putCalls = fetchMock.callHistory
      .calls()
      .filter(
        call =>
          call.url.includes('/api/v1/dataset/7') &&
          call.url.includes('override_columns') &&
          call.options?.method === 'put',
      );
    expect(putCalls.length).toBeGreaterThan(0);
    expect(putCalls[putCalls.length - 1].url).toContain(
      'override_columns=false',
    );
  });
});

test('returns "{}" for an item with no warning and no certification', () => {
  expect(buildExtraJsonObject({} as any)).toBe('{}');
});

test('drops warning_markdown when its value is null', () => {
  expect(buildExtraJsonObject({ warning_markdown: null } as any)).toBe('{}');
});

test('drops warning_markdown when its value is an empty string', () => {
  expect(buildExtraJsonObject({ warning_markdown: '' } as any)).toBe('{}');
});

test('preserves a non-empty warning_markdown verbatim', () => {
  expect(buildExtraJsonObject({ warning_markdown: '⚠ caveat' } as any)).toBe(
    '{"warning_markdown":"⚠ caveat"}',
  );
});

test('preserves certification and drops null warning_markdown', () => {
  expect(
    buildExtraJsonObject({
      certified_by: 'data-team',
      certification_details: 'verified',
      warning_markdown: null,
    } as any),
  ).toBe('{"certification":{"certified_by":"data-team","details":"verified"}}');
});
