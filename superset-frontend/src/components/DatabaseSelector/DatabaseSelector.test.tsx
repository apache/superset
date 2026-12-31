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
import {
  act,
  createEvent,
  createStore,
  defaultStore as store,
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { addTranslation } from '@apache-superset/core/translation';
import { ToastType } from 'src/components/MessageToasts/types';
import { api } from 'src/hooks/apiResources/queryApi';
import { EmptyState } from '@superset-ui/core/components';
import { DatabaseSelector, DatabaseSelectorPopover } from '.';
import type { DatabaseSelectorProps } from './types';

const createProps = (): DatabaseSelectorProps => ({
  db: {
    id: 1,
    database_name: 'test',
    backend: 'test-postgresql',
  },
  formMode: false,
  isDatabaseSelectEnabled: true,
  readOnly: false,
  catalog: null,
  schema: 'public',
  sqlLabMode: false,
  getDbList: jest.fn(),
  handleError: jest.fn(),
  onDbChange: jest.fn(),
  onSchemaChange: jest.fn(),
});

const fakeDatabaseApiResult = {
  count: 2,
  description_columns: {},
  ids: [1, 2],
  label_columns: {
    allow_file_upload: 'Allow Csv Upload',
    allow_ctas: 'Allow Ctas',
    allow_cvas: 'Allow Cvas',
    allow_dml: 'Allow DDL and DML',
    allow_run_async: 'Allow Run Async',
    allows_cost_estimate: 'Allows Cost Estimate',
    allows_subquery: 'Allows Subquery',
    allows_virtual_table_explore: 'Allows Virtual Table Explore',
    disable_data_preview: 'Disables SQL Lab Data Preview',
    disable_drill_to_detail: 'Disable Drill To Detail',
    backend: 'Backend',
    changed_on: 'Changed On',
    changed_on_delta_humanized: 'Changed On Delta Humanized',
    'created_by.first_name': 'Created By First Name',
    'created_by.last_name': 'Created By Last Name',
    database_name: 'Database Name',
    explore_database_id: 'Explore Database Id',
    expose_in_sqllab: 'Expose In Sqllab',
    force_ctas_schema: 'Force Ctas Schema',
    id: 'Id',
  },
  list_columns: [
    'allow_file_upload',
    'allow_ctas',
    'allow_cvas',
    'allow_dml',
    'allow_run_async',
    'allows_cost_estimate',
    'allows_subquery',
    'allows_virtual_table_explore',
    'disable_data_preview',
    'disable_drill_to_detail',
    'backend',
    'changed_on',
    'changed_on_delta_humanized',
    'created_by.first_name',
    'created_by.last_name',
    'database_name',
    'explore_database_id',
    'expose_in_sqllab',
    'force_ctas_schema',
    'id',
  ],
  list_title: 'List Database',
  order_columns: [
    'allow_file_upload',
    'allow_dml',
    'allow_run_async',
    'changed_on',
    'changed_on_delta_humanized',
    'created_by.first_name',
    'database_name',
    'expose_in_sqllab',
  ],
  result: [
    {
      allow_file_upload: false,
      allow_ctas: false,
      allow_cvas: false,
      allow_dml: false,
      allow_run_async: false,
      allows_cost_estimate: null,
      allows_subquery: true,
      allows_virtual_table_explore: true,
      disable_data_preview: false,
      disable_drill_to_detail: false,
      backend: 'postgresql',
      changed_on: '2021-03-09T19:02:07.141095',
      changed_on_delta_humanized: 'a day ago',
      created_by: null,
      database_name: 'test-postgres',
      explore_database_id: 1,
      expose_in_sqllab: true,
      force_ctas_schema: null,
      id: 1,
    },
    {
      allow_csv_upload: false,
      allow_ctas: false,
      allow_cvas: false,
      allow_dml: false,
      allow_run_async: false,
      allows_cost_estimate: null,
      allows_subquery: true,
      allows_virtual_table_explore: true,
      disable_data_preview: false,
      disable_drill_to_detail: false,
      backend: 'mysql',
      changed_on: '2021-03-09T19:02:07.141095',
      changed_on_delta_humanized: 'a day ago',
      created_by: null,
      database_name: 'test-mysql',
      explore_database_id: 1,
      expose_in_sqllab: true,
      force_ctas_schema: null,
      id: 2,
    },
  ],
};

const fakeDatabaseApiResultInReverseOrder = {
  ...fakeDatabaseApiResult,
  ids: [2, 1],
  result: [...fakeDatabaseApiResult.result].reverse(),
};

const fakeSchemaApiResult = {
  count: 2,
  result: ['information_schema', 'public'],
};

const fakeCatalogApiResult = {
  count: 0,
  result: [],
};

const fakeFunctionNamesApiResult = {
  function_names: [],
};

const databaseApiRoute =
  'glob:*/api/v1/database/?*order_column:database_name,order_direction*';
const catalogApiRoute = 'glob:*/api/v1/database/*/catalogs/?*';
const schemaApiRoute = 'glob:*/api/v1/database/*/schemas/?*';
const tablesApiRoute = 'glob:*/api/v1/database/*/tables/*';

function setupFetchMock() {
  fetchMock.get(databaseApiRoute, fakeDatabaseApiResult, {
    name: databaseApiRoute,
  });
  fetchMock.get(catalogApiRoute, fakeCatalogApiResult, {
    name: catalogApiRoute,
  });
  fetchMock.get(schemaApiRoute, fakeSchemaApiResult, {
    name: schemaApiRoute,
  });
  fetchMock.get(tablesApiRoute, fakeFunctionNamesApiResult);
}

beforeEach(() => {
  setupFetchMock();
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  act(() => {
    store.dispatch(api.util.resetApiState());
  });
});

test('Should render', async () => {
  const props = createProps();
  render(<DatabaseSelector {...props} />, { useRedux: true, store });
  expect(await screen.findByTestId('DatabaseSelector')).toBeInTheDocument();
});

test('Refresh should work', async () => {
  const props = createProps();

  render(<DatabaseSelector {...props} />, { useRedux: true, store });

  expect(fetchMock.callHistory.calls(schemaApiRoute).length).toBe(0);

  const select = screen.getByRole('combobox', {
    name: 'Select schema: public',
  });

  await userEvent.click(select);

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(databaseApiRoute).length).toBe(1);
    expect(fetchMock.callHistory.calls(schemaApiRoute).length).toBe(1);
    expect(props.handleError).toHaveBeenCalledTimes(0);
    expect(props.onDbChange).toHaveBeenCalledTimes(0);
    expect(props.onSchemaChange).toHaveBeenCalledTimes(0);
  });

  // click schema reload
  await userEvent.click(screen.getByRole('button', { name: 'sync' }));

  await waitFor(() => {
    expect(fetchMock.callHistory.calls(databaseApiRoute).length).toBe(1);
    expect(fetchMock.callHistory.calls(schemaApiRoute).length).toBe(2);
    expect(props.handleError).toHaveBeenCalledTimes(0);
    expect(props.onDbChange).toHaveBeenCalledTimes(0);
    expect(props.onSchemaChange).toHaveBeenCalledTimes(0);
  });
});

test.each([
  ['catalogs', catalogApiRoute, 0],
  ['schemas', schemaApiRoute, 1],
])(
  'shows a translated toast after refreshing the %s',
  async (_name, route, buttonIndex) => {
    addTranslation('List updated', ['Liste mise à jour']);
    const toastStore = createStore({}, reducerIndex);
    render(
      <DatabaseSelector
        {...createProps()}
        db={{
          id: 1,
          database_name: 'test',
          backend: 'test-postgresql',
          allow_multi_catalog: true,
        }}
      />,
      { useRedux: true, store: toastStore },
    );
    await waitFor(() =>
      expect(fetchMock.callHistory.calls(route)).toHaveLength(1),
    );

    await userEvent.click(
      screen.getAllByRole('button', { name: 'sync' })[buttonIndex],
    );

    await waitFor(() =>
      expect(
        (toastStore.getState() as Record<string, unknown>).messageToasts,
      ).toEqual([
        expect.objectContaining({
          toastType: ToastType.Success,
          text: 'Liste mise à jour',
        }),
      ]),
    );
  },
);

test('Should database select display options', async () => {
  const props = createProps();
  render(<DatabaseSelector {...props} />, { useRedux: true, store });
  const select = screen.getByRole('combobox', {
    name: 'Select database or type to search databases',
  });
  expect(select).toBeInTheDocument();
  await userEvent.click(select);
  expect(await screen.findByText('test-mysql')).toBeInTheDocument();
});

test('should display options in order of the api response', async () => {
  fetchMock.removeRoute(databaseApiRoute);
  fetchMock.get(databaseApiRoute, fakeDatabaseApiResultInReverseOrder, {
    name: databaseApiRoute,
  });
  const props = createProps();
  render(<DatabaseSelector {...props} db={undefined} />, {
    useRedux: true,
    store,
  });
  const select = screen.getByRole('combobox', {
    name: 'Select database or type to search databases',
  });
  expect(select).toBeInTheDocument();
  await userEvent.click(select);
  const options = await screen.findAllByRole('option');

  expect(options[0]).toHaveTextContent(
    `${fakeDatabaseApiResultInReverseOrder.result[0].id}`,
  );
  expect(options[1]).toHaveTextContent(
    `${fakeDatabaseApiResultInReverseOrder.result[1].id}`,
  );
});

test('Should fetch the search keyword when total count exceeds initial options', async () => {
  fetchMock.removeRoute(databaseApiRoute);
  fetchMock.get(
    databaseApiRoute,
    {
      ...fakeDatabaseApiResult,
      count: fakeDatabaseApiResult.result.length + 1,
    },
    { name: databaseApiRoute },
  );

  const props = createProps();
  render(<DatabaseSelector {...props} />, { useRedux: true, store });
  const select = screen.getByRole('combobox', {
    name: 'Select database or type to search databases',
  });
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(databaseApiRoute)).toHaveLength(1),
  );
  expect(select).toBeInTheDocument();
  await userEvent.type(select, 'keywordtest');
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(databaseApiRoute)).toHaveLength(2),
  );
  expect(fetchMock.callHistory.calls(databaseApiRoute)[1].url).toContain(
    'keywordtest',
  );
});

test('keeps special characters in the database search', async () => {
  // `databaseApiRoute` matches the raw query, so it misses an encoded search.
  const databaseListRoute = 'glob:*/api/v1/database/?q=*';
  fetchMock.removeRoute(databaseApiRoute);
  fetchMock.get(databaseListRoute, {
    ...fakeDatabaseApiResult,
    count: fakeDatabaseApiResult.result.length + 1,
  });

  render(<DatabaseSelector {...createProps()} />, { useRedux: true, store });
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(databaseListRoute)).toHaveLength(1),
  );
  await userEvent.type(
    screen.getByRole('combobox', {
      name: 'Select database or type to search databases',
    }),
    'R&D #1 C++',
  );

  await waitFor(() => {
    const searches = fetchMock.callHistory
      .calls(databaseListRoute)
      .map(({ url }) => rison.decode(new URL(url).searchParams.get('q')!));
    expect(searches).toContainEqual(
      expect.objectContaining({
        filters: expect.arrayContaining([
          { col: 'database_name', opr: 'ct', value: 'R&D #1 C++' },
        ]),
      }),
    );
  });
});

test('should show empty state if there are no options', async () => {
  fetchMock.removeRoutes();
  fetchMock.get(databaseApiRoute, { result: [] });
  fetchMock.get(schemaApiRoute, { result: [] });
  fetchMock.get(tablesApiRoute, { result: [] });
  const props = createProps();
  render(
    <DatabaseSelector
      {...props}
      db={undefined}
      emptyState={<EmptyState size="small" title="empty" />}
    />,
    { useRedux: true, store },
  );
  const select = screen.getByRole('combobox', {
    name: 'Select database or type to search databases',
  });
  await userEvent.click(select);
  const emptystate = await screen.findByText('empty');
  expect(emptystate).toBeInTheDocument();
  expect(screen.queryByText('test-mysql')).not.toBeInTheDocument();
});

test('Should schema select display options', async () => {
  const props = createProps();
  render(<DatabaseSelector {...props} />, { useRedux: true, store });
  const select = screen.getByRole('combobox', {
    name: 'Select schema: public',
  });
  expect(select).toBeInTheDocument();
  await userEvent.click(select);
  await waitFor(() => {
    expect(screen.queryByText('Loading...')).not.toBeInTheDocument();
  });
  const publicOption = await screen.findByRole('option', { name: 'public' });
  expect(publicOption).toBeInTheDocument();

  const infoSchemaOption = await screen.findByRole('option', {
    name: 'information_schema',
  });
  expect(infoSchemaOption).toBeInTheDocument();
});

test('shows decoded catalog dots while selecting the encoded value', async () => {
  fetchMock.removeRoute(catalogApiRoute);
  fetchMock.get(catalogApiRoute, {
    result: ['demo%2Emetrics', 'shared'],
  });
  const props = createProps();
  const onCatalogChange = jest.fn();
  render(
    <DatabaseSelector
      {...props}
      db={{
        id: 1,
        database_name: 'postgres',
        backend: 'postgresql',
        allow_multi_catalog: true,
      }}
      onCatalogChange={onCatalogChange}
    />,
    { useRedux: true, store },
  );

  await waitFor(() =>
    expect(fetchMock.callHistory.calls(catalogApiRoute)).toHaveLength(1),
  );
  await userEvent.click(
    screen.getByRole('combobox', {
      name: 'Select catalog or type to search catalogs',
    }),
  );
  await userEvent.click(
    await screen.findByRole('option', { name: 'demo.metrics' }),
  );
  expect(onCatalogChange).toHaveBeenCalledWith('demo%2Emetrics');
});

test('shows decoded schema dots for a preselected and newly selected value', async () => {
  fetchMock.removeRoute(schemaApiRoute);
  fetchMock.get(schemaApiRoute, {
    result: ['feature%2Ffoo%2Emain', 'other%2Ebranch'],
  });
  const props = createProps();
  const onSchemaChange = jest.fn();
  render(
    <DatabaseSelector
      {...props}
      schema="feature%2Ffoo%2Emain"
      onSchemaChange={onSchemaChange}
    />,
    { useRedux: true, store },
  );

  await waitFor(() =>
    expect(fetchMock.callHistory.calls(schemaApiRoute)).toHaveLength(1),
  );
  await userEvent.click(
    screen.getByRole('combobox', {
      name: 'Select schema: feature%2Ffoo.main',
    }),
  );
  await userEvent.click(
    await screen.findByRole('option', { name: 'other.branch' }),
  );
  expect(onSchemaChange).toHaveBeenCalledWith('other%2Ebranch');
});

test('Sends the correct db when changing the database', async () => {
  const props = createProps();
  render(<DatabaseSelector {...props} />, { useRedux: true, store });
  const select = screen.getByRole('combobox', {
    name: 'Select database or type to search databases',
  });
  expect(select).toBeInTheDocument();
  await userEvent.click(select);
  await userEvent.click(await screen.findByText('test-mysql'));
  await waitFor(() =>
    expect(props.onDbChange).toHaveBeenCalledWith(
      expect.objectContaining({
        value: 2,
        database_name: 'test-mysql',
        backend: 'mysql',
      }),
    ),
  );
});

test('clears the schema error banner after an invalidateTags-driven refetch', async () => {
  // Regression test for the OAuth2 crud symptom (follow-up to PR #41101).
  // The schema fetch fails and shows an error banner held in DatabaseSelector's
  // local `errorPayload` state. After the OAuth2 redirect completes,
  // OAuth2RedirectMessage dispatches invalidateTags, which refetches the
  // subscribed schemas query. The banner must disappear once the refetch
  // succeeds — previously it lingered because useSchemas only fired onSuccess
  // through its lazy trigger, not on the subscribed refetch.
  fetchMock.removeRoutes().clearHistory();
  fetchMock.get(databaseApiRoute, fakeDatabaseApiResult, {
    name: databaseApiRoute,
  });
  fetchMock.get(catalogApiRoute, fakeCatalogApiResult);
  fetchMock.get(tablesApiRoute, fakeFunctionNamesApiResult);
  let failSchemas = true;
  fetchMock.get(schemaApiRoute, () =>
    failSchemas
      ? {
          status: 500,
          body: {
            errors: [
              {
                error_type: 'GENERIC_DB_ENGINE_ERROR',
                level: 'error',
                message: 'Schemas could not be loaded',
                extra: {},
              },
            ],
          },
        }
      : fakeSchemaApiResult,
  );

  const props = createProps();
  render(<DatabaseSelector {...props} />, { useRedux: true, store });

  // The error banner appears once the initial schemas fetch fails.
  expect(await screen.findByText('Unexpected error')).toBeInTheDocument();

  // Simulate the OAuth2 redirect completing: the stored token makes the next
  // fetch succeed, and the redirect handler invalidates the Schemas tag.
  failSchemas = false;
  act(() => {
    store.dispatch(api.util.invalidateTags([{ type: 'Schemas', id: 'LIST' }]));
  });

  // The subscribed query refetches successfully and the banner is cleared.
  await waitFor(() =>
    expect(screen.queryByText('Unexpected error')).not.toBeInTheDocument(),
  );
});

test('Sends the correct schema when changing the schema', async () => {
  const props = createProps();
  const { rerender } = render(<DatabaseSelector {...props} db={null} />, {
    useRedux: true,
    store,
  });
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(databaseApiRoute).length).toBe(1),
  );
  rerender(<DatabaseSelector {...props} />);
  expect(props.onSchemaChange).toHaveBeenCalledTimes(0);
  const select = screen.getByRole('combobox', {
    name: 'Select schema: public',
  });
  expect(select).toBeInTheDocument();
  await userEvent.click(select);
  const schemaOption = await screen.findByText('information_schema');
  await userEvent.click(schemaOption);
  await waitFor(() =>
    expect(props.onSchemaChange).toHaveBeenCalledWith('information_schema'),
  );
  expect(props.onSchemaChange).toHaveBeenCalledTimes(1);
});

test('should include expose_in_sqllab filter when filterBySqlLab is true', async () => {
  const props = createProps();
  render(<DatabaseSelector {...props} sqlLabMode={false} filterBySqlLab />, {
    useRedux: true,
    store,
  });
  const select = screen.getByRole('combobox', {
    name: 'Select database or type to search databases',
  });
  await userEvent.click(select);
  await waitFor(() => {
    const calls = fetchMock.callHistory.calls(databaseApiRoute);
    expect(calls.length).toBeGreaterThanOrEqual(1);
    const lastCall = calls[calls.length - 1];
    expect(lastCall.url).toContain('expose_in_sqllab');
  });
});

test('popover keeps schema edits staged and discards them on cancel', async () => {
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} />, { useRedux: true, store });
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  const dialog = within(
    await screen.findByRole('group', { name: 'Select Database and Schema' }),
  );
  await userEvent.click(
    dialog.getByRole('combobox', { name: /^Select schema/ }),
  );
  await userEvent.click(
    await screen.findByText('information_schema', { exact: true }),
  );
  expect(props.onSchemaChange).not.toHaveBeenCalled();
  await userEvent.click(dialog.getByRole('button', { name: 'Cancel' }));
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  expect(
    await within(
      await screen.findByRole('group', { name: 'Select Database and Schema' }),
    ).findByRole('combobox', {
      name: 'Select schema: public',
    }),
  ).toBeInTheDocument();
});

test('popover applies a new database and its schema only after confirmation', async () => {
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} />, { useRedux: true, store });
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  const dialog = within(
    await screen.findByRole('group', { name: 'Select Database and Schema' }),
  );
  await userEvent.click(
    dialog.getByRole('combobox', {
      name: /Select database or type to search databases/,
    }),
  );
  await userEvent.click(await screen.findByText('test-mysql', { exact: true }));
  await userEvent.click(
    dialog.getByRole('combobox', { name: /^Select schema/ }),
  );
  await userEvent.click(await screen.findByRole('option', { name: 'public' }));
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
  await userEvent.click(dialog.getByRole('button', { name: 'Select' }));
  expect(props.onDbChange).toHaveBeenCalledWith(
    expect.objectContaining({ id: 2 }),
  );
  expect(props.onSchemaChange).toHaveBeenCalledWith('public');
  expect(
    fetchMock.callHistory.calls(databaseApiRoute).at(-1)?.url,
  ).not.toContain('expose_in_sqllab');
});

test('confirming an unchanged popover selection preserves the current source', async () => {
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} />, { useRedux: true, store });
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  await userEvent.click(
    within(
      await screen.findByRole('group', { name: 'Select Database and Schema' }),
    ).getByRole('button', {
      name: 'Select',
    }),
  );
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
});

test('clicking outside the popover dismisses the draft without changing the source', async () => {
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} />, { useRedux: true, store });
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  const popover = await screen.findByRole('group', {
    name: 'Select Database and Schema',
  });
  await userEvent.click(
    within(popover).getByRole('combobox', { name: /^Select schema/ }),
  );
  await userEvent.click(
    await screen.findByText('information_schema', { exact: true }),
  );
  await userEvent.click(document.body);
  await waitFor(() => expect(popover).not.toBeVisible());
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
});

test('an empty selector opens from the keyboard and requires a connection before applying', async () => {
  const props = createProps();
  render(
    <DatabaseSelectorPopover {...props} db={undefined} schema={undefined} />,
    {
      useRedux: true,
      store,
    },
  );
  screen.getByTestId('DatabaseSelector').focus();
  await userEvent.keyboard('{Enter}');
  const popover = within(
    await screen.findByRole('group', { name: 'Select Database and Schema' }),
  );
  expect(popover.getByRole('button', { name: 'Select' })).toBeDisabled();
  await userEvent.click(
    popover.getByRole('combobox', {
      name: /Select database or type to search databases/,
    }),
  );
  await userEvent.click(await screen.findByText('test-mysql', { exact: true }));
  await userEvent.click(popover.getByRole('button', { name: 'Select' }));
  expect(props.onDbChange).toHaveBeenCalledWith(
    expect.objectContaining({ id: 2 }),
  );
});

test('trigger auto-selects a single schema without opening the popover', async () => {
  fetchMock.removeRoute(schemaApiRoute);
  fetchMock.get(schemaApiRoute, {
    result: ['only_schema'],
  });
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} schema={undefined} />, {
    useRedux: true,
    store,
  });
  await waitFor(() =>
    expect(props.onSchemaChange).toHaveBeenCalledWith('only_schema'),
  );
});

test('does not throw or call onDbChange when pasting unmatched text into an empty database select', async () => {
  const props = {
    ...createProps(),
    db: null,
    schema: undefined,
  };
  render(<DatabaseSelector {...props} sqlLabMode={false} filterBySqlLab />, {
    useRedux: true,
    store,
  });
  const select = screen.getByRole('combobox', {
    name: 'Select database or type to search databases',
  });
  await userEvent.click(select);
  await screen.findByText('test-postgres');
  const paste = createEvent.paste(select, {
    clipboardData: {
      getData: () => 'abc',
    },
  });
  fireEvent(select, paste);
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  expect(props.onDbChange).not.toHaveBeenCalled();
});

test('does not reset schema or call onDbChange when pasting unmatched text with a selected database', async () => {
  const props = createProps();
  render(<DatabaseSelector {...props} sqlLabMode={false} />, {
    useRedux: true,
    store,
  });
  const select = screen.getByRole('combobox', {
    name: /Select database or type to search databases/i,
  });
  await userEvent.click(select);
  await screen.findByText('test-postgres');
  const paste = createEvent.paste(select, {
    clipboardData: {
      getData: () => 'abc',
    },
  });
  fireEvent(select, paste);
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
});

test('popover keeps schema edits staged and discards them on cancel', async () => {
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} />, { useRedux: true, store });
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  const dialog = within(
    await screen.findByRole('group', { name: 'Select Database and Schema' }),
  );
  await userEvent.click(
    dialog.getByRole('combobox', { name: /^Select schema/ }),
  );
  await userEvent.click(
    await screen.findByText('information_schema', { exact: true }),
  );
  expect(props.onSchemaChange).not.toHaveBeenCalled();
  await userEvent.click(dialog.getByRole('button', { name: 'Cancel' }));
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  expect(
    await within(
      await screen.findByRole('group', { name: 'Select Database and Schema' }),
    ).findByRole('combobox', {
      name: 'Select schema: public',
    }),
  ).toBeInTheDocument();
});

test('popover applies a new database and its schema only after confirmation', async () => {
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} />, { useRedux: true, store });
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  const dialog = within(
    await screen.findByRole('group', { name: 'Select Database and Schema' }),
  );
  await userEvent.click(
    dialog.getByRole('combobox', {
      name: /Select database or type to search databases/,
    }),
  );
  await userEvent.click(await screen.findByText('test-mysql', { exact: true }));
  await userEvent.click(
    dialog.getByRole('combobox', { name: /^Select schema/ }),
  );
  await userEvent.click(await screen.findByRole('option', { name: 'public' }));
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
  await userEvent.click(dialog.getByRole('button', { name: 'Select' }));
  expect(props.onDbChange).toHaveBeenCalledWith(
    expect.objectContaining({ id: 2 }),
  );
  expect(props.onSchemaChange).toHaveBeenCalledWith('public');
  expect(
    fetchMock.callHistory.calls(databaseApiRoute).at(-1)?.url,
  ).not.toContain('expose_in_sqllab');
});

test('confirming an unchanged popover selection preserves the current source', async () => {
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} />, { useRedux: true, store });
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  await userEvent.click(
    within(
      await screen.findByRole('group', { name: 'Select Database and Schema' }),
    ).getByRole('button', {
      name: 'Select',
    }),
  );
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
});

test('clicking outside the popover dismisses the draft without changing the source', async () => {
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} />, { useRedux: true, store });
  await userEvent.click(screen.getByTestId('database-selector-trigger'));
  const popover = await screen.findByRole('group', {
    name: 'Select Database and Schema',
  });
  await userEvent.click(
    within(popover).getByRole('combobox', { name: /^Select schema/ }),
  );
  await userEvent.click(
    await screen.findByText('information_schema', { exact: true }),
  );
  await userEvent.click(document.body);
  await waitFor(() => expect(popover).not.toBeVisible());
  expect(props.onDbChange).not.toHaveBeenCalled();
  expect(props.onSchemaChange).not.toHaveBeenCalled();
});

test('an empty selector opens from the keyboard and requires a connection before applying', async () => {
  const props = createProps();
  render(
    <DatabaseSelectorPopover {...props} db={undefined} schema={undefined} />,
    {
      useRedux: true,
      store,
    },
  );
  screen.getByTestId('DatabaseSelector').focus();
  await userEvent.keyboard('{Enter}');
  const popover = within(
    await screen.findByRole('group', { name: 'Select Database and Schema' }),
  );
  expect(popover.getByRole('button', { name: 'Select' })).toBeDisabled();
  await userEvent.click(
    popover.getByRole('combobox', {
      name: /Select database or type to search databases/,
    }),
  );
  await userEvent.click(await screen.findByText('test-mysql', { exact: true }));
  await userEvent.click(popover.getByRole('button', { name: 'Select' }));
  expect(props.onDbChange).toHaveBeenCalledWith(
    expect.objectContaining({ id: 2 }),
  );
});

test('trigger auto-selects a single schema without opening the popover', async () => {
  fetchMock.removeRoute(schemaApiRoute);
  fetchMock.get(schemaApiRoute, {
    result: ['only_schema'],
  });
  const props = createProps();
  render(<DatabaseSelectorPopover {...props} schema={undefined} />, {
    useRedux: true,
    store,
  });
  await waitFor(() =>
    expect(props.onSchemaChange).toHaveBeenCalledWith('only_schema'),
  );
});
