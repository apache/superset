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
import { ErrorTypeEnum } from '@superset-ui/core';
import {
  getErrorMessageComponentRegistry,
  OAuth2RedirectMessage,
} from 'src/components/ErrorMessage';
import {
  createStore,
  render,
  screen,
  waitFor,
  userEvent,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import Footer from 'src/features/datasets/AddDataset/Footer';
import { SKIP_LIST_VIEW_STATE_RESTORE } from 'src/components/ListView/useListViewStatePersistence';

const mockHistoryPush = jest.fn();
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useHistory: () => ({
    push: mockHistoryPush,
  }),
}));

// Mock the API call
const mockCreateResource = jest.fn();
jest.mock('src/views/CRUD/hooks', () => ({
  useSingleViewResource: () => ({
    createResource: mockCreateResource,
    state: { loading: false },
  }),
  getDatabaseDocumentationLinks: () => ({
    support:
      'https://superset.apache.org/user-docs/databases/#installing-database-drivers',
  }),
}));

const mockedProps = {
  url: 'realwebsite.com',
};

const mockPropsWithDataset = {
  url: 'realwebsite.com',
  datasetObject: {
    db: {
      id: '1',
      database_name: 'examples',
    },
    editors: [1, 2, 3],
    schema: 'public',
    dataset_name: 'Untitled',
    table_name: 'real_info',
  },
  hasColumns: true,
};

beforeEach(() => {
  jest.clearAllMocks();
});

test('renders a Footer with a cancel button and a disabled create button', () => {
  render(<Footer {...mockedProps} />, { useRedux: true });

  const saveButton = screen.getByRole('button', {
    name: /Cancel/i,
  });

  const createButton = screen.getByRole('button', {
    name: /Create and explore dataset/i,
  });

  expect(saveButton).toBeVisible();
  expect(createButton).toBeDisabled();
});

test('renders a Create Dataset dropdown button when a table is selected', () => {
  render(<Footer {...mockPropsWithDataset} />, { useRedux: true });

  const createButton = screen.getByRole('button', {
    name: /Create and explore dataset/i,
  });

  expect(createButton).toBeEnabled();

  // Check that it's a dropdown button with the correct text
  expect(createButton).toHaveTextContent('Create and explore dataset');

  // Check for the dropdown arrow
  const dropdownArrow = screen.getByRole('img', { hidden: true });
  expect(dropdownArrow).toBeInTheDocument();
});

test('create button becomes disabled when table already has a dataset', () => {
  render(<Footer datasets={['real_info']} {...mockPropsWithDataset} />, {
    useRedux: true,
  });

  const createButton = screen.getByRole('button', {
    name: /Create and explore dataset/i,
  });

  expect(createButton).toBeDisabled();
});

test('shows dropdown menu when dropdown arrow is clicked', async () => {
  render(<Footer {...mockPropsWithDataset} />, { useRedux: true });

  // Find and click the dropdown trigger (the arrow part)
  const dropdownTrigger = screen.getByRole('button', { name: 'down' });
  await userEvent.click(dropdownTrigger);

  // Check that the dropdown menu option is visible
  await waitFor(() => {
    expect(screen.getByText('Create dataset')).toBeVisible();
  });
});

test('navigates to chart creation when main button is clicked', async () => {
  mockCreateResource.mockResolvedValue(42); // Mock successful dataset creation

  render(<Footer {...mockPropsWithDataset} />, { useRedux: true });

  const createButton = screen.getByRole('button', {
    name: /Create and explore dataset/i,
  });

  await userEvent.click(createButton);

  await waitFor(() => {
    expect(mockCreateResource).toHaveBeenCalledWith({
      database: '1',
      catalog: undefined,
      schema: 'public',
      table_name: 'real_info',
    });
    // Redirect by ID: the table name can match datasets elsewhere.
    expect(mockHistoryPush).toHaveBeenCalledWith('/chart/add/?dataset_id=42');
    expect(mockHistoryPush).not.toHaveBeenCalledWith(
      expect.stringContaining('real_info'),
    );
  });
});

test('shows the saved toast before redirecting to chart creation', async () => {
  mockCreateResource.mockResolvedValue(42);
  const store = createStore({}, reducerIndex);

  render(<Footer {...mockPropsWithDataset} />, { store });

  await userEvent.click(
    screen.getByRole('button', { name: /Create and explore dataset/i }),
  );

  await waitFor(() => {
    expect(mockHistoryPush).toHaveBeenCalledWith('/chart/add/?dataset_id=42');
  });
  expect(
    (store.getState() as unknown as { messageToasts: unknown }).messageToasts,
  ).toEqual([expect.objectContaining({ text: 'The dataset has been saved' })]);
});

test('navigates to dataset list when "Create dataset" menu option is clicked', async () => {
  mockCreateResource.mockResolvedValue(123);

  render(<Footer {...mockPropsWithDataset} />, { useRedux: true });

  // Open dropdown menu
  const dropdownTrigger = screen.getByRole('button', { name: 'down' });
  await userEvent.click(dropdownTrigger);

  // Click the "Create dataset" option
  await userEvent.click(await screen.findByText('Create dataset'));

  await waitFor(() => {
    expect(mockCreateResource).toHaveBeenCalledWith({
      database: '1',
      catalog: undefined,
      schema: 'public',
      table_name: 'real_info',
    });
    expect(mockHistoryPush).toHaveBeenCalledWith(
      '/tablemodelview/list/',
      SKIP_LIST_VIEW_STATE_RESTORE,
    );
  });
});

test('handles dataset creation failure gracefully', async () => {
  mockCreateResource.mockResolvedValue(null); // Mock failed dataset creation

  render(<Footer {...mockPropsWithDataset} />, { useRedux: true });

  const createButton = screen.getByRole('button', {
    name: /Create and explore dataset/i,
  });

  await userEvent.click(createButton);

  await waitFor(() => {
    expect(mockCreateResource).toHaveBeenCalled();
    // Should not navigate if creation failed
    expect(mockHistoryPush).not.toHaveBeenCalled();
  });
});

test('passes correct data to createResource with catalog', async () => {
  const mockPropsWithCatalog = {
    ...mockPropsWithDataset,
    datasetObject: {
      ...mockPropsWithDataset.datasetObject,
      catalog: 'test_catalog',
    },
  };

  mockCreateResource.mockResolvedValue(456);

  render(<Footer {...mockPropsWithCatalog} />, { useRedux: true });

  const createButton = screen.getByRole('button', {
    name: /Create and explore dataset/i,
  });

  await userEvent.click(createButton);

  await waitFor(() => {
    expect(mockCreateResource).toHaveBeenCalledWith({
      database: '1',
      catalog: 'test_catalog',
      schema: 'public',
      table_name: 'real_info',
    });
  });
});

test('submits one bulk request and shows mixed results without opening a chart', async () => {
  mockHistoryPush.mockClear();
  fetchMock.post('glob:*/api/v1/dataset/bulk', {
    results: [
      {
        schema: 'public',
        table_name: 'customers',
        status: 'created',
        uuid: 'uuid',
        message: '',
      },
      {
        schema: 'public',
        table_name: 'orders',
        status: 'skipped',
        uuid: null,
        message: 'Dataset already exists.',
      },
      {
        schema: 'public',
        table_name: 'products',
        status: 'failed',
        uuid: null,
        message: 'Access denied',
      },
    ],
  });
  render(
    <Footer
      {...mockPropsWithDataset}
      hasColumns={false}
      datasetObject={{
        ...mockPropsWithDataset.datasetObject,
        table_name: null,
        table_names: ['customers', 'orders', 'products'],
      }}
    />,
    { useRedux: true },
  );
  await userEvent.click(
    screen.getByRole('button', { name: 'Create datasets' }),
  );
  await waitFor(() => {
    expect(screen.getByText('Dataset registration results')).toBeVisible();
  });
  expect(screen.getByText('Created')).toBeVisible();
  expect(screen.getByText('Skipped')).toBeVisible();
  expect(screen.getByText('Access denied')).toBeVisible();
  expect(mockHistoryPush).not.toHaveBeenCalled();
  const call = fetchMock.callHistory.lastCall('glob:*/api/v1/dataset/bulk');
  expect(JSON.parse(String(call?.options.body))).toEqual({
    database: '1',
    tables: [
      { schema: 'public', table_name: 'customers' },
      { schema: 'public', table_name: 'orders' },
      { schema: 'public', table_name: 'products' },
    ],
  });
  await userEvent.click(screen.getByRole('button', { name: 'View datasets' }));
  expect(mockHistoryPush).toHaveBeenCalledWith('/tablemodelview/list/');
  fetchMock.removeRoutes().clearHistory();
});

test('disables bulk registration when more than 100 tables are selected', () => {
  render(
    <Footer
      {...mockPropsWithDataset}
      datasetObject={{
        ...mockPropsWithDataset.datasetObject,
        table_names: Array.from(
          { length: 101 },
          (_, index) => `table_${index}`,
        ),
      }}
    />,
    { useRedux: true },
  );
  expect(
    screen.getByRole('button', { name: 'Create datasets' }),
  ).toBeDisabled();
});

test('registers identically named tables in separate schemas and preserves partial failures', async () => {
  mockHistoryPush.mockClear();
  const onRegistered = jest.fn();
  fetchMock.post('glob:*/api/v1/dataset/bulk', {
    results: [
      {
        schema: 'public',
        table_name: 'orders',
        status: 'created',
        uuid: 'uuid',
        message: '',
      },
      {
        schema: 'sales',
        table_name: 'orders',
        status: 'failed',
        uuid: null,
        message: 'Access denied',
      },
    ],
  });
  render(
    <Footer
      {...mockPropsWithDataset}
      onRegistered={onRegistered}
      datasetObject={{
        ...mockPropsWithDataset.datasetObject,
        table_name: null,
        selected_tables: [
          { schema: 'public', table_name: 'orders' },
          { schema: 'sales', table_name: 'orders' },
        ],
      }}
    />,
    { useRedux: true },
  );
  await userEvent.click(
    screen.getByRole('button', { name: 'Create datasets' }),
  );
  await waitFor(() =>
    expect(screen.getByText('1 created, 0 skipped, 1 failed')).toBeVisible(),
  );
  expect(screen.getByText('public')).toBeVisible();
  expect(screen.getByText('sales')).toBeVisible();
  expect(screen.getByText('Access denied')).toBeVisible();
  expect(
    fetchMock.callHistory.calls('glob:*/api/v1/dataset/bulk'),
  ).toHaveLength(1);
  expect(onRegistered).toHaveBeenCalledTimes(1);
  expect(mockHistoryPush).not.toHaveBeenCalled();
  fetchMock.removeRoutes().clearHistory();
});

test('prunes created and skipped tables while keeping failed tables selected', async () => {
  const onUpdateSelectedTables = jest.fn();
  fetchMock.post('glob:*/api/v1/dataset/bulk', {
    results: [
      {
        schema: 'public',
        table_name: 'customers',
        status: 'created',
        uuid: 'uuid',
        message: '',
      },
      {
        schema: 'public',
        table_name: 'orders',
        status: 'skipped',
        uuid: null,
        message: 'Dataset already exists.',
      },
      {
        schema: 'public',
        table_name: 'products',
        status: 'failed',
        uuid: null,
        message: 'Access denied',
      },
    ],
  });
  render(
    <Footer
      {...mockPropsWithDataset}
      onUpdateSelectedTables={onUpdateSelectedTables}
      datasetObject={{
        ...mockPropsWithDataset.datasetObject,
        table_name: null,
        selected_tables: [
          { schema: 'public', table_name: 'customers' },
          { schema: 'public', table_name: 'orders' },
          { schema: 'public', table_name: 'products' },
        ],
      }}
    />,
    { useRedux: true },
  );
  await userEvent.click(
    screen.getByRole('button', { name: 'Create datasets' }),
  );
  await waitFor(() =>
    expect(onUpdateSelectedTables).toHaveBeenCalledWith([
      { schema: 'public', table_name: 'products' },
    ]),
  );
  fetchMock.removeRoutes().clearHistory();
});

test('disables bulk creation when all selected tables already have datasets', () => {
  render(
    <Footer
      {...mockPropsWithDataset}
      allSelectedExist
      datasetObject={{
        ...mockPropsWithDataset.datasetObject,
        table_name: null,
        selected_tables: [
          { schema: 'public', table_name: 'customers' },
          { schema: 'public', table_name: 'orders' },
        ],
      }}
    />,
    { useRedux: true },
  );
  expect(
    screen.getByRole('button', { name: 'Create datasets' }),
  ).toBeDisabled();
});

test('does not restore stale failed references if the database changes mid-request', async () => {
  let resolveRequest!: (value: unknown) => void;
  fetchMock.post(
    'glob:*/api/v1/dataset/bulk',
    () =>
      new Promise(resolve => {
        resolveRequest = resolve;
      }),
  );
  const onUpdateSelectedTables = jest.fn();
  const onRegistered = jest.fn();
  const initialDataset = {
    ...mockPropsWithDataset.datasetObject,
    table_name: null,
    selected_tables: [
      { schema: 'public', table_name: 'customers' },
      { schema: 'public', table_name: 'orders' },
    ],
  };
  const { rerender } = render(
    <Footer
      {...mockPropsWithDataset}
      onUpdateSelectedTables={onUpdateSelectedTables}
      onRegistered={onRegistered}
      datasetObject={initialDataset}
    />,
    { useRedux: true },
  );

  await userEvent.click(
    screen.getByRole('button', { name: 'Create datasets' }),
  );

  rerender(
    <Footer
      {...mockPropsWithDataset}
      onUpdateSelectedTables={onUpdateSelectedTables}
      onRegistered={onRegistered}
      datasetObject={{
        ...initialDataset,
        db: { ...initialDataset.db, id: 2, database_name: 'other' },
        selected_tables: [],
      }}
    />,
  );

  resolveRequest({
    results: [
      {
        schema: 'public',
        table_name: 'customers',
        status: 'failed',
        uuid: null,
        message: 'Failed',
      },
      {
        schema: 'public',
        table_name: 'orders',
        status: 'failed',
        uuid: null,
        message: 'Failed',
      },
    ],
  });

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/dataset/bulk'),
    ).toHaveLength(1),
  );
  expect(onUpdateSelectedTables).not.toHaveBeenCalled();
  expect(onRegistered).not.toHaveBeenCalled();
  fetchMock.removeRoutes().clearHistory();
});

test('preserves empty-string schema on single save when schemas are supported', async () => {
  mockCreateResource.mockResolvedValue(55);
  render(
    <Footer
      {...mockPropsWithDataset}
      datasetObject={{
        ...mockPropsWithDataset.datasetObject,
        db: {
          ...mockPropsWithDataset.datasetObject.db,
          supports_schemas: true,
        },
        schema: '',
      }}
    />,
    { useRedux: true },
  );

  await userEvent.click(
    screen.getByRole('button', { name: /Create and explore dataset/i }),
  );

  await waitFor(() => {
    expect(mockCreateResource).toHaveBeenCalledWith({
      database: '1',
      catalog: undefined,
      schema: '',
      table_name: 'real_info',
    });
  });
});

test('preserves empty-string schema on bulk save when schemas are supported', async () => {
  fetchMock.post('glob:*/api/v1/dataset/bulk', {
    results: [
      {
        schema: '',
        table_name: 'customers',
        status: 'created',
        uuid: 'u1',
        message: '',
      },
      {
        schema: '',
        table_name: 'orders',
        status: 'created',
        uuid: 'u2',
        message: '',
      },
    ],
  });
  render(
    <Footer
      {...mockPropsWithDataset}
      datasetObject={{
        ...mockPropsWithDataset.datasetObject,
        db: {
          ...mockPropsWithDataset.datasetObject.db,
          supports_schemas: true,
        },
        table_name: null,
        selected_tables: [
          { schema: '', table_name: 'customers' },
          { schema: '', table_name: 'orders' },
        ],
      }}
    />,
    { useRedux: true },
  );

  await userEvent.click(
    screen.getByRole('button', { name: 'Create datasets' }),
  );

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/dataset/bulk'),
    ).toHaveLength(1),
  );
  const call = fetchMock.callHistory.lastCall('glob:*/api/v1/dataset/bulk');
  expect(JSON.parse(String(call?.options.body))).toEqual({
    database: '1',
    tables: [
      { schema: '', table_name: 'customers' },
      { schema: '', table_name: 'orders' },
    ],
  });
  fetchMock.removeRoutes().clearHistory();
});

test('surfaces OAuth2RedirectError instead of masking it as a generic bulk failure', async () => {
  const registry = getErrorMessageComponentRegistry();
  registry.registerValue(ErrorTypeEnum.OAUTH2_REDIRECT, OAuth2RedirectMessage);
  fetchMock.post('glob:*/api/v1/dataset/bulk', {
    status: 403,
    body: {
      errors: [
        {
          error_type: ErrorTypeEnum.OAUTH2_REDIRECT,
          message: 'You need to authorize access to the database.',
          level: 'error',
          extra: {
            url: 'https://accounts.example.com/auth',
            tab_id: 'tab-1',
            redirect_uri: 'https://superset.example.com/oauth2',
          },
        },
      ],
    },
  });
  const onUpdateSelectedTables = jest.fn();
  render(
    <Footer
      {...mockPropsWithDataset}
      onUpdateSelectedTables={onUpdateSelectedTables}
      datasetObject={{
        ...mockPropsWithDataset.datasetObject,
        table_name: null,
        selected_tables: [
          { schema: 'public', table_name: 'customers' },
          { schema: 'public', table_name: 'orders' },
        ],
      }}
    />,
    {
      useRedux: true,
      initialState: {
        charts: {},
        dashboardInfo: {},
        explore: {},
        sqlLab: {
          queries: {},
          queryEditors: [],
          tabHistory: [],
        },
      },
    },
  );

  await userEvent.click(
    screen.getByRole('button', { name: 'Create datasets' }),
  );

  expect(await screen.findByText('Authorization needed')).toBeVisible();
  expect(
    screen.getByRole('link', { name: 'provide authorization' }),
  ).toHaveAttribute('href', 'https://accounts.example.com/auth');
  expect(
    screen.queryByText(
      'Request failed. Check the dataset list before retrying.',
    ),
  ).not.toBeInTheDocument();
  expect(onUpdateSelectedTables).not.toHaveBeenCalled();
  registry.remove(ErrorTypeEnum.OAUTH2_REDIRECT);
  fetchMock.removeRoutes().clearHistory();
});

test('retries the batch Create was clicked on after OAuth2, even if the selection changed', async () => {
  const registry = getErrorMessageComponentRegistry();
  registry.registerValue(ErrorTypeEnum.OAUTH2_REDIRECT, OAuth2RedirectMessage);
  let bulkCalls = 0;
  fetchMock.post('glob:*/api/v1/dataset/bulk', () => {
    bulkCalls += 1;
    if (bulkCalls === 1) {
      return {
        status: 403,
        body: {
          errors: [
            {
              error_type: ErrorTypeEnum.OAUTH2_REDIRECT,
              message: 'You need to authorize access to the database.',
              level: 'error',
              extra: {
                url: 'https://accounts.example.com/auth',
                tab_id: 'tab-retry',
                redirect_uri: 'http://localhost/oauth2',
              },
            },
          ],
        },
      };
    }
    return { results: [] };
  });
  const initialState = {
    charts: {},
    dashboardInfo: {},
    explore: {},
    sqlLab: { queries: {}, queryEditors: [], tabHistory: [] },
  };
  const initialDataset = {
    ...mockPropsWithDataset.datasetObject,
    table_name: null,
    selected_tables: [
      { schema: 'public', table_name: 'customers' },
      { schema: 'public', table_name: 'orders' },
    ],
  };
  const { rerender } = render(
    <Footer {...mockPropsWithDataset} datasetObject={initialDataset} />,
    { useRedux: true, initialState },
  );

  await userEvent.click(
    screen.getByRole('button', { name: 'Create datasets' }),
  );
  expect(await screen.findByText('Authorization needed')).toBeVisible();

  rerender(
    <Footer
      {...mockPropsWithDataset}
      datasetObject={{
        ...initialDataset,
        selected_tables: [
          { schema: 'public', table_name: 'products' },
          { schema: 'public', table_name: 'invoices' },
        ],
      }}
    />,
  );

  window.dispatchEvent(
    new StorageEvent('storage', {
      key: 'oauth2_auth_complete',
      newValue: JSON.stringify({ tabId: 'tab-retry' }),
    }),
  );

  await waitFor(() =>
    expect(
      fetchMock.callHistory.calls('glob:*/api/v1/dataset/bulk'),
    ).toHaveLength(2),
  );
  const retry = fetchMock.callHistory.lastCall('glob:*/api/v1/dataset/bulk');
  expect(JSON.parse(String(retry?.options.body)).tables).toEqual([
    { schema: 'public', table_name: 'customers' },
    { schema: 'public', table_name: 'orders' },
  ]);
  registry.remove(ErrorTypeEnum.OAUTH2_REDIRECT);
  fetchMock.removeRoutes().clearHistory();
});
