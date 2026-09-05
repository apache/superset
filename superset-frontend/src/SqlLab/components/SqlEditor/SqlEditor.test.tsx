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
import { FocusEventHandler } from 'react';
import {
  isFeatureEnabled,
  getExtensionsRegistry,
  FeatureFlag,
  QueryState,
} from '@superset-ui/core';
import {
  act,
  cleanup,
  fireEvent,
  render,
  waitFor,
} from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import Mousetrap from 'mousetrap';
import reducers from 'spec/helpers/reducerIndex';
import { setupStore } from 'src/views/store';
import {
  initialState,
  queries,
  table,
  defaultQueryEditor,
  extraQueryEditor1,
} from 'src/SqlLab/fixtures';
import ResultSet from 'src/SqlLab/components/ResultSet';
import { api } from 'src/hooks/apiResources/queryApi';
import setupCodeOverrides from 'src/setup/setupCodeOverrides';
import { views } from 'src/core';
import { ViewLocations } from 'src/core/viewLocations';
import type { Action, Middleware, Store } from 'redux';
import { useExtensionsReady } from 'src/extensions/useExtensionsReady';
import {
  registerTestView,
  registerTestViewContainer,
  cleanupExtensions,
} from 'spec/helpers/extensionTestHelpers';
import { resetLeftBarViews } from 'src/SqlLab/components/SqlEditorLeftBar/builtins';
import { resetLeftBarLayoutState } from 'src/SqlLab/hooks/useLeftBarLayout';
import { TAB_EXPLORER_ID } from 'src/SqlLab/hooks/useManageableLeftBarEntries';
import SqlEditor, { Props } from '.';

jest.mock('react-virtualized-auto-sizer', () => ({
  AutoSizer: ({
    renderProp,
  }: {
    renderProp: (params: { height: number }) => React.ReactChild;
  }) => renderProp({ height: 500 }),
}));
jest.mock('@superset-ui/core/components/AsyncAceEditor', () => ({
  ...jest.requireActual('@superset-ui/core/components/AsyncAceEditor'),
  FullSQLEditor: ({
    onChange,
    onBlur,
    value,
  }: {
    onChange: (value: string) => void;
    onBlur: FocusEventHandler<HTMLTextAreaElement>;
    value: string;
  }) => (
    <textarea
      data-test="react-ace"
      onChange={evt => onChange(evt.target.value)}
      onBlur={onBlur}
      value={value}
    />
  ),
}));
jest.mock('src/SqlLab/components/ResultSet', () => jest.fn());

jest.mock('src/components/DatabaseSelector', () => ({
  __esModule: true,
  DatabaseSelector: ({ sqlLabMode }: { sqlLabMode?: boolean }) => (
    <div data-test="mock-database-selector" data-sqllab-mode={sqlLabMode}>
      Mock DatabaseSelector
    </div>
  ),
}));

jest.mock('src/SqlLab/components/DatabaseSelectorPopover', () => ({
  __esModule: true,
  default: ({ compact }: { compact?: boolean }) => (
    <div data-test="database-selector-trigger" data-compact={compact} />
  ),
}));

fetchMock.get('glob:*/api/v1/database/*/function_names/', {
  function_names: [],
});
fetchMock.get('glob:*/api/v1/database/*', { result: [] });
fetchMock.get('glob:*/api/v1/database/*/tables/*', { options: [] });
fetchMock.get('glob:*/tabstateview/*', defaultQueryEditor);
fetchMock.post('glob:*/sqllab/execute/*', { result: [] });

let store: Store;
let actions: Action[];
const latestQuery = {
  ...queries[0],
  sqlEditorId: defaultQueryEditor.id,
};
const mockInitialState = {
  ...initialState,
  sqlLab: {
    ...initialState.sqlLab,
    queries: {
      [latestQuery.id]: { ...latestQuery, startDttm: new Date().getTime() },
    },
    databases: {
      1991: {
        allow_ctas: false,
        allow_cvas: false,
        allow_dml: false,
        allow_file_upload: false,
        allow_run_async: false,
        backend: 'postgresql',
        database_name: 'examples',
        expose_in_sqllab: true,
        force_ctas_schema: null,
        id: 1,
      },
    },
    unsavedQueryEditor: {
      id: defaultQueryEditor.id,
      dbId: 1991,
      latestQueryId: latestQuery.id,
    },
  },
};

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));
const mockIsFeatureEnabled = isFeatureEnabled as jest.Mock;

jest.mock('src/extensions/useExtensionsReady', () => ({
  useExtensionsReady: jest.fn(() => true),
}));
const mockUseExtensionsReady = useExtensionsReady as jest.Mock;

const setup = (props: Props, store: Store) =>
  render(<SqlEditor {...props} />, {
    useRedux: true,
    ...(store && { store }),
  });

const logAction: Middleware = () => next => action => {
  if (typeof action === 'function') {
    return next(action);
  }
  actions.push(action);
  return next(action);
};

const createStore = (initState: object) =>
  setupStore({
    disableDebugger: true,
    initialState: initState,
    rootReducers: reducers,
    middleware: getDefaultMiddleware =>
      getDefaultMiddleware().concat(api.middleware, logAction),
  });

beforeAll(() => {
  jest.setTimeout(30000);
});

afterEach(async () => {
  cleanupExtensions();
  cleanup();
  await new Promise(resolve => setTimeout(resolve, 0));
});

const mockedProps = {
  queryEditor: initialState.sqlLab.queryEditors[0],
  tables: [table],
  getHeight: () => '100px',
  editorQueries: [],
  dataPreviewQueries: [],
  defaultQueryLimit: 1000,
  maxRow: 100000,
  displayLimit: 100,
  saveQueryWarning: '',
  scheduleQueryWarning: '',
};

beforeEach(() => {
  store = createStore(mockInitialState);
  actions = [];

  (ResultSet as unknown as jest.Mock).mockClear();
  (ResultSet as unknown as jest.Mock).mockImplementation(() => (
    <div data-test="mock-result-set" />
  ));
});

afterEach(() => {
  act(() => {
    store.dispatch(api.util.resetApiState());
  });
});

test('does not render SqlEditor if no db selected', async () => {
  const [, , queryEditor] = initialState.sqlLab.queryEditors;
  const { findByText } = setup({ ...mockedProps, queryEditor }, store);
  expect(
    await findByText('Select a database to write a query'),
  ).toBeInTheDocument();
});

test('renders db unavailable message', async () => {
  const [, queryEditor] = initialState.sqlLab.queryEditors;
  const { findByText } = setup({ ...mockedProps, queryEditor }, store);
  expect(
    await findByText(
      'The database that was used to generate this query could not be found',
    ),
  ).toBeInTheDocument();
});

// Update other similar tests with timeouts
test('render an EditorWrapper', async () => {
  const { findByTestId, unmount } = setup(mockedProps, store);

  await waitFor(
    () => expect(findByTestId('react-ace')).resolves.toBeInTheDocument(),
    { timeout: 10000 },
  );

  unmount();
}, 15000);

test('skip rendering an EditorWrapper when the current tab is inactive', async () => {
  const { queryByTestId } = setup(
    {
      ...mockedProps,
      queryEditor: initialState.sqlLab.queryEditors[1],
    },
    store,
  );
  expect(queryByTestId('react-ace')).not.toBeInTheDocument();
});

test('avoids rerendering EditorLeftBar and ResultSet while typing', async () => {
  const { findByTestId } = setup(mockedProps, store);
  const editor = await findByTestId('react-ace');
  const sql = 'select *';
  const renderCountForSouthPane = (ResultSet as unknown as jest.Mock).mock.calls
    .length;
  expect(ResultSet).toHaveBeenCalledTimes(renderCountForSouthPane);
  fireEvent.change(editor, { target: { value: sql } });
  expect(ResultSet).toHaveBeenCalledTimes(renderCountForSouthPane);
});

test('renders sql from unsaved change', async () => {
  const expectedSql = 'SELECT updated_column\nFROM updated_table\nWHERE';
  store = createStore({
    ...initialState,
    sqlLab: {
      ...initialState.sqlLab,
      databases: {
        2023: {
          allow_ctas: false,
          allow_cvas: false,
          allow_dml: false,
          allow_file_upload: false,
          allow_run_async: false,
          backend: 'postgresql',
          database_name: 'examples',
          expose_in_sqllab: true,
          force_ctas_schema: null,
          id: 1,
        },
      },
      unsavedQueryEditor: {
        id: defaultQueryEditor.id,
        dbId: 2023,
        sql: expectedSql,
      },
    },
  });
  const { findByTestId } = setup(mockedProps, store);

  const editor = await findByTestId('react-ace');
  expect(editor).toHaveValue(expectedSql);
});

test('render a SouthPane', async () => {
  const { findByTestId } = setup(mockedProps, store);
  expect(await findByTestId('mock-result-set')).toBeInTheDocument();
});

test('runs query action with ctas false', async () => {
  store = createStore({
    ...initialState,
    sqlLab: {
      ...initialState.sqlLab,
      databases: {
        5667: {
          allow_ctas: false,
          allow_cvas: false,
          allow_dml: false,
          allow_file_upload: false,
          allow_run_async: true,
          backend: 'postgresql',
          database_name: 'examples',
          expose_in_sqllab: true,
          force_ctas_schema: null,
          id: 1,
        },
      },
      unsavedQueryEditor: {
        id: defaultQueryEditor.id,
        dbId: 5667,
        sql: 'expectedSql',
      },
    },
  });
  const { findByTestId } = setup(mockedProps, store);
  const runButton = await findByTestId('run-query-action');
  fireEvent.click(runButton);
  await waitFor(() =>
    expect(actions).toContainEqual({
      type: 'START_QUERY',
      query: expect.objectContaining({
        ctas: false,
        sqlEditorId: defaultQueryEditor.id,
      }),
    }),
  );
});

test('render a Limit Dropdown', async () => {
  const defaultQueryLimit = 101;
  const updatedProps = { ...mockedProps, defaultQueryLimit };
  const { findByText } = setup(updatedProps, store);
  fireEvent.click(await findByText('Limit'));
  expect(await findByText('10 000')).toBeInTheDocument();
});

const setupWithLatestQuery = (overrides: Partial<typeof latestQuery>) =>
  setup(
    mockedProps,
    createStore({
      ...mockInitialState,
      sqlLab: {
        ...mockInitialState.sqlLab,
        queries: {
          [latestQuery.id]: { ...latestQuery, ...overrides },
        },
        databases: {
          1991: {
            ...mockInitialState.sqlLab.databases[1991],
            allows_virtual_table_explore: true,
          },
        },
      },
    }),
  );

// findByRole('button', { name }) walks every stylesheet rule via nwsapi to
// compute the accessible name, which can crash on an unrelated antd Tabs
// "more" button style; findByLabelText matches the same aria-label without
// that traversal.
test('enables the save dataset button when the latest query succeeded', async () => {
  const { findByLabelText } = setupWithLatestQuery({
    state: QueryState.Success,
    sql: mockedProps.queryEditor.sql,
  });
  expect(await findByLabelText('Save dataset')).toBeEnabled();
});

test('disables the save dataset button when the latest query failed', async () => {
  const { findByLabelText } = setupWithLatestQuery({
    state: QueryState.Failed,
    results: undefined,
  });
  expect(await findByLabelText('Save dataset')).toBeDisabled();
});

test('disables the save dataset button when the results are not loaded', async () => {
  const { findByLabelText } = setupWithLatestQuery({
    state: QueryState.Success,
    results: undefined,
  });
  expect(await findByLabelText('Save dataset')).toBeDisabled();
});

test('renders an Extension if provided', async () => {
  const extensionsRegistry = getExtensionsRegistry();

  extensionsRegistry.set('sqleditor.extension.form', () => (
    <>sqleditor.extension.form extension component</>
  ));

  setupCodeOverrides();
  const { findByText } = setup(mockedProps, store);
  expect(
    await findByText('sqleditor.extension.form extension component'),
  ).toBeInTheDocument();
});

// The fixture has no tabViewId, so the component falls back to the id;
// mirror that here to derive the same per-tab persistence key.
const northPaneStorageKey = (queryEditorId: string) =>
  `sqllab.northPaneView.${queryEditorId}`;

const registerTestNorthPaneView = () =>
  views.registerView(
    { id: 'test.northPane', name: 'Test North Pane' },
    ViewLocations.sqllab.northPane,
    () => <div data-test="np-view">NorthPane content</div>,
  );

test('renders a registered northPane view in place of the editor', async () => {
  const { queryEditor } = mockedProps;
  const storageKey = northPaneStorageKey(queryEditor.id);
  localStorage.setItem(storageKey, 'test.northPane');
  const disposable = registerTestNorthPaneView();

  const bind = jest.spyOn(Mousetrap, 'bind');
  try {
    const { findByTestId, queryByTestId } = setup(mockedProps, store);
    expect(await findByTestId('np-view')).toBeInTheDocument();
    expect(document.getElementById('js-sql-toolbar')).not.toBeInTheDocument();
    expect(bind).not.toHaveBeenCalledWith('ctrl+enter', expect.any(Function));
    // The default SQL editor pane is replaced, not rendered alongside.
    expect(queryByTestId('react-ace')).not.toBeInTheDocument();
  } finally {
    bind.mockRestore();
    disposable.dispose();
    localStorage.removeItem(storageKey);
  }
});

test('opens the northPane view carried on the query editor and persists the per-tab key', async () => {
  const { queryEditor } = mockedProps;
  const storageKey = northPaneStorageKey(queryEditor.id);
  const disposable = registerTestNorthPaneView();

  try {
    // createTab({ northPaneViewId }) stamps the view onto the tab's own
    // state, so nothing shared between tabs is involved.
    const { findByTestId, queryByTestId } = setup(
      {
        ...mockedProps,
        queryEditor: { ...queryEditor, northPaneViewId: 'test.northPane' },
      },
      store,
    );
    expect(await findByTestId('np-view')).toBeInTheDocument();
    expect(queryByTestId('react-ace')).not.toBeInTheDocument();
    // The chosen view is persisted under the per-tab key so it survives a
    // reload that rehydrates the editor without the field.
    expect(localStorage.getItem(storageKey)).toEqual('test.northPane');
  } finally {
    disposable.dispose();
    localStorage.removeItem(storageKey);
  }
});

test('does not open a northPane view requested for a different tab', () => {
  const { queryEditor } = mockedProps;
  const storageKey = northPaneStorageKey(queryEditor.id);
  const disposable = registerTestNorthPaneView();
  // Another tab was created with the view; this one mounts as a plain tab
  // (as happens when a reload restores several tabs at once).
  const otherTabStore = createStore({
    ...mockInitialState,
    sqlLab: {
      ...mockInitialState.sqlLab,
      queryEditors: mockInitialState.sqlLab.queryEditors.map(qe =>
        qe.id === extraQueryEditor1.id
          ? { ...qe, northPaneViewId: 'test.northPane' }
          : qe,
      ),
      tabHistory: [extraQueryEditor1.id],
    },
  });

  try {
    const { container, queryByTestId } = setup(mockedProps, otherTabStore);
    expect(container.querySelector('.north-pane')).toBeInTheDocument();
    expect(queryByTestId('np-view')).not.toBeInTheDocument();
    expect(localStorage.getItem(storageKey)).toBeNull();
  } finally {
    disposable.dispose();
    localStorage.removeItem(storageKey);
  }
});

test('shows a loading state, not a runnable editor, while the extension view is still loading', async () => {
  const { queryEditor } = mockedProps;
  const storageKey = northPaneStorageKey(queryEditor.id);
  // After a reload the tab remembers its view, but the extension providing
  // it hasn't registered yet.
  localStorage.setItem(storageKey, 'test.northPane');
  mockUseExtensionsReady.mockReturnValue(false);

  const bind = jest.spyOn(Mousetrap, 'bind');
  try {
    const { findByTestId, queryByTestId } = setup(mockedProps, store);
    expect(await findByTestId('loading-indicator')).toBeInTheDocument();
    expect(queryByTestId('react-ace')).not.toBeInTheDocument();
    expect(document.getElementById('js-sql-toolbar')).not.toBeInTheDocument();
    expect(bind).not.toHaveBeenCalledWith('ctrl+enter', expect.any(Function));
  } finally {
    bind.mockRestore();
    mockUseExtensionsReady.mockReturnValue(true);
    localStorage.removeItem(storageKey);
  }
});

test('falls back to the query pane once extensions load without the view', async () => {
  const { queryEditor } = mockedProps;
  const storageKey = northPaneStorageKey(queryEditor.id);
  localStorage.setItem(storageKey, 'test.northPane');

  try {
    const { findByTestId, queryByTestId } = setup(mockedProps, store);
    expect(await findByTestId('react-ace')).toBeInTheDocument();
    expect(queryByTestId('loading-indicator')).not.toBeInTheDocument();
  } finally {
    localStorage.removeItem(storageKey);
  }
});

test('sends the catalog and schema to the endpoint', async () => {
  mockIsFeatureEnabled.mockImplementation(
    featureFlag => featureFlag === FeatureFlag.EstimateQueryCost,
  );
  try {
    const estimateApi = 'http://localhost/api/v1/sqllab/estimate/';
    fetchMock.post(estimateApi, {});

    store = createStore({
      ...initialState,
      sqlLab: {
        ...initialState.sqlLab,
        databases: {
          2023: {
            allow_ctas: false,
            allow_cvas: false,
            allow_dml: false,
            allow_file_upload: false,
            allow_run_async: false,
            backend: 'postgresql',
            database_name: 'examples',
            expose_in_sqllab: true,
            force_ctas_schema: null,
            id: 1,
            allows_cost_estimate: true,
          },
        },
        unsavedQueryEditor: {
          id: defaultQueryEditor.id,
          dbId: 2023,
          sql: 'SELECT * FROM t',
          schema: 'public',
          catalog: 'prod',
        },
      },
    });
    const { findByLabelText } = setup(mockedProps, store);
    const button = await findByLabelText('Estimate cost');
    expect(button).toBeInTheDocument();

    // click button
    fireEvent.click(button);
    await waitFor(() => {
      expect(fetchMock.callHistory.lastCall()?.url).toEqual(estimateApi);
      expect(fetchMock.callHistory.lastCall()?.options).toEqual(
        expect.objectContaining({
          body: JSON.stringify({
            database_id: 2023,
            catalog: 'prod',
            schema: 'public',
            sql: 'SELECT * FROM t',
            template_params: {},
          }),
          cache: 'default',
          credentials: 'same-origin',
          headers: {
            accept: 'application/json',
            'content-type': 'application/json',
            'x-csrftoken': '1234',
          },
          method: 'post',
          mode: 'same-origin',
          redirect: 'follow',
          signal: undefined,
        }),
      );
    });
  } finally {
    mockIsFeatureEnabled.mockClear();
  }
});

test('should render loading state when its Editor is not loaded', async () => {
  mockIsFeatureEnabled.mockImplementation(
    featureFlag => featureFlag === FeatureFlag.SqllabBackendPersistence,
  );
  try {
    const switchTabApi = `glob:*/tabstateview/${defaultQueryEditor.id}/activate`;
    fetchMock.post(switchTabApi, {});
    const { getByTestId } = setup(
      {
        ...mockedProps,
        queryEditor: {
          ...mockedProps.queryEditor,
          loaded: false,
        },
      },
      store,
    );
    const indicator = getByTestId('sqlEditor-loading');
    expect(indicator).toBeInTheDocument();
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('glob:*/tabstateview/*').length).toBe(
        1,
      ),
    );
    // it will be called from EditorAutoSync
    expect(fetchMock.callHistory.calls(switchTabApi).length).toBe(0);
  } finally {
    mockIsFeatureEnabled.mockClear();
  }
});

const registerLeftBarExtension = (id: string) => {
  registerTestViewContainer(
    ViewLocations.sqllab.leftSidebar,
    id,
    id,
    () => null,
  );
  registerTestView(id, id, id, () => <div>{id}</div>);
};

const compactDatabaseSelector = () =>
  document.querySelector('.north-pane [data-test="database-selector-trigger"]');

const prepareLeftBarTest = () => {
  mockUseExtensionsReady.mockReturnValue(true);
  mockIsFeatureEnabled.mockImplementation(() => false);
  resetLeftBarViews();
  resetLeftBarLayoutState();
};

test('compact selector is absent while the Explorer is on screen', async () => {
  prepareLeftBarTest();
  registerLeftBarExtension('ext.panel');
  const { findByTestId } = setup(mockedProps, store);
  await findByTestId('react-ace');

  expect(compactDatabaseSelector()).toBeNull();
});

test('compact selector appears when the rail collapses the sidebar', async () => {
  prepareLeftBarTest();
  registerLeftBarExtension('ext.panel');
  resetLeftBarLayoutState({
    activeViewId: TAB_EXPLORER_ID,
    contentCollapsed: true,
  });
  const { findByTestId } = setup(mockedProps, store);
  await findByTestId('react-ace');

  expect(compactDatabaseSelector()).not.toBeNull();
});

test('compact selector appears when another panel is active in place of the Explorer', async () => {
  prepareLeftBarTest();
  registerLeftBarExtension('ext.panel');
  resetLeftBarLayoutState({ activeViewId: 'ext.panel' });
  const { findByTestId } = setup(mockedProps, store);
  await findByTestId('react-ace');

  expect(compactDatabaseSelector()).not.toBeNull();
});

const missingDatabaseProps = {
  ...mockedProps,
  queryEditor: initialState.sqlLab.queryEditors[1],
};

test('empty state shows the compact database selector when the Explorer is hidden', async () => {
  prepareLeftBarTest();
  registerLeftBarExtension('ext.panel');
  resetLeftBarLayoutState({
    activeViewId: TAB_EXPLORER_ID,
    contentCollapsed: true,
  });
  const { findByText } = setup(missingDatabaseProps, store);
  await findByText(
    'The database that was used to generate this query could not be found',
  );

  expect(compactDatabaseSelector()).not.toBeNull();
});

test('empty state shows no compact selector while the Explorer is on screen', async () => {
  prepareLeftBarTest();
  registerLeftBarExtension('ext.panel');
  const { findByText } = setup(missingDatabaseProps, store);
  await findByText(
    'The database that was used to generate this query could not be found',
  );

  expect(compactDatabaseSelector()).toBeNull();
});

test('no-SQL empty state shows the compact database selector when the Explorer is hidden', async () => {
  prepareLeftBarTest();
  registerLeftBarExtension('ext.panel');
  resetLeftBarLayoutState({
    activeViewId: TAB_EXPLORER_ID,
    contentCollapsed: true,
  });
  const [, , noDatabaseEditor] = initialState.sqlLab.queryEditors;
  const { findByText } = setup(
    { ...mockedProps, queryEditor: noDatabaseEditor },
    store,
  );
  await findByText('Select a database to write a query');

  expect(
    document.querySelector('[data-test="database-selector-trigger"]'),
  ).not.toBeNull();
});
