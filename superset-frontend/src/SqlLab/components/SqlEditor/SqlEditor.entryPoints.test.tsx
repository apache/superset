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
import type { editors } from '@apache-superset/core';
import { isFeatureEnabled, FeatureFlag, QueryState } from '@superset-ui/core';
import { useSelector } from 'react-redux';
import fetchMock from 'fetch-mock';
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import reducers from 'spec/helpers/reducerIndex';
import { setupStore, type AppDispatch } from 'src/views/store';
import {
  initialState,
  defaultQueryEditor,
  successfulQuery,
} from 'src/SqlLab/fixtures';
import {
  queryEditorSetSelectedText,
  setDatabases,
  removeQueryEditor,
  refreshQueries,
  startQuery,
  syncQueryEditor,
} from 'src/SqlLab/actions/sqlLab';
import type { QueryEditor, SqlLabRootState } from 'src/SqlLab/types';
import { clearQueryEditors } from 'src/SqlLab/utils/reduxStateToLocalStorageHelper';
import { detectOS } from 'src/utils/common';
import SqlEditor from '.';
import TabbedSqlEditors from '../TabbedSqlEditors';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));
jest.mock('react-virtualized-auto-sizer', () => ({
  AutoSizer: ({
    renderProp,
  }: {
    renderProp: (size: { height: number }) => React.ReactNode;
  }) => renderProp({ height: 500 }),
}));
jest.mock('src/components/DatabaseSelector', () => ({
  DatabaseSelector: () => <div />,
}));

let mockCursor = { line: 0, column: 0 };
const mockSetSelection = jest.fn();
const mockMoveCursor = jest.fn();
const mockScrollToLine = jest.fn();
jest.mock('src/core/editors', () => ({
  ...jest.requireActual('src/core/editors'),
  EditorHost: ({ value, hotkeys, onChange }: editors.EditorProps) => {
    const handle: editors.EditorHandle = {
      getValue: () => value,
      getCursorPosition: () => mockCursor,
      setSelection: mockSetSelection,
      moveCursorToPosition: mockMoveCursor,
      scrollToLine: mockScrollToLine,
      focus: jest.fn(),
      setValue: jest.fn(),
      getSelections: () => [],
      getSelectedText: () => '',
      insertText: jest.fn(),
      executeCommand: jest.fn(),
      setAnnotations: jest.fn(),
      clearAnnotations: jest.fn(),
      resize: jest.fn(),
      registerCompletionProvider: () => ({ dispose: jest.fn() }),
      onDidChangeContent: () => ({ dispose: jest.fn() }),
    };
    return (
      <textarea
        aria-label="SQL editor"
        value={value}
        onChange={event => onChange?.(event.target.value)}
        onKeyDown={event => {
          const key = [
            event.ctrlKey ? 'ctrl' : '',
            event.shiftKey ? 'shift' : '',
            event.key.toLowerCase(),
          ]
            .filter(Boolean)
            .join('+');
          hotkeys?.find(hotkey => hotkey.key === key)?.exec(handle);
        }}
      />
    );
  },
}));

/** Render the real active-editor wiring as Redux opens or switches SQL Lab tabs. */
function ActiveEditor() {
  const editor = useSelector((state: SqlLabRootState) =>
    state.sqlLab.queryEditors.find(
      qe => qe.id === state.sqlLab.tabHistory.slice(-1)[0],
    ),
  );
  return editor ? (
    <SqlEditor
      key={editor.id}
      queryEditor={editor}
      defaultQueryLimit={1000}
      maxRow={100000}
      displayLimit={100}
      saveQueryWarning={null}
      scheduleQueryWarning={null}
    />
  ) : null;
}

const historyQuery = {
  ...successfulQuery,
  id: 'historical',
  sqlEditorId: defaultQueryEditor.id,
  dbId: 2,
  catalog: 'historical_catalog',
  schema: 'historical_schema',
  sql: 'SELECT 99',
  queryLimit: 9999,
  templateParams: '{"origin":"history"}',
  runAsync: true,
};

/** Use the application reducer and HTTP clients; mock only editor rendering. */
function setup(
  sql: string,
  mode: 'editor' | 'history' | 'persisted-history' | 'automatic' = 'editor',
) {
  const store = setupStore({
    disableDebugger: true,
    rootReducers: reducers,
    initialState: {
      ...initialState,
      sqlLab: {
        ...initialState.sqlLab,
        queryEditors: [
          {
            ...defaultQueryEditor,
            sql,
            queryLimit: 42,
            autorun: mode === 'automatic',
            templateParams: mode.includes('history')
              ? '{"origin":"active"}'
              : '{}',
            ...(mode === 'persisted-history' && {
              inLocalStorage: false,
              loaded: true,
              tabViewId: '11',
            }),
          },
        ],
        queries: mode.includes('history')
          ? {
              [historyQuery.id]: {
                ...historyQuery,
                ...(mode === 'persisted-history' && { sqlEditorId: '11' }),
              },
            }
          : {},
        databases: {
          2: {
            id: 2,
            backend: 'postgresql',
            allow_run_async: false,
            allows_cost_estimate: true,
            query_warning_state: 'ready',
            engine_information: { query_cost_warning_metric: 'total_cost' },
            query_cost_warning: {
              enabled: true,
              metric: 'total_cost',
              threshold: 10,
            },
          },
          [defaultQueryEditor.dbId!]: {
            id: defaultQueryEditor.dbId,
            backend: 'postgresql',
            allow_run_async: false,
            allows_cost_estimate: true,
            query_warning_state: 'ready',
            engine_information: { query_cost_warning_metric: 'total_cost' },
            query_cost_warning: {
              enabled: true,
              metric: 'total_cost',
              threshold: 10,
            },
          },
        },
      },
    },
  });
  render(mode.includes('history') ? <TabbedSqlEditors /> : <ActiveEditor />, {
    store,
    useRedux: true,
  });
  return store;
}
const warning = {
  action: 'confirm',
  reason: 'warning',
  message: 'Above threshold',
  details: [
    { label: 'Estimated planner cost', value: '12.5 planner cost units' },
    { label: 'Warning threshold', value: '10 planner cost units' },
  ],
};
const estimates = () => fetchMock.callHistory.calls('check');
const executions = () => fetchMock.callHistory.calls('execution');

beforeEach(() => {
  jest
    .mocked(isFeatureEnabled)
    .mockImplementation(flag => flag === FeatureFlag.EstimateQueryCost);
  mockSetSelection.mockClear();
  mockMoveCursor.mockClear();
  mockScrollToLine.mockClear();
  mockCursor = { line: 0, column: 0 };
  fetchMock.post('glob:*/log/*', 200);
  fetchMock.get('glob:*/api/v1/database/*/function_names/', {
    function_names: [],
  });
  fetchMock.get('glob:*/api/v1/database/*', { result: [] });
  fetchMock.post(
    'glob:*/api/v1/sqllab/warning/',
    {
      result: warning,
      prepared_query_id: '5148e631-18c4-4bb8-97d1-e8d161bc086e',
    },
    { name: 'check' },
  );
  fetchMock.post(
    'glob:*/api/v1/sqllab/execute/*',
    { data: [], columns: [] },
    { name: 'execution' },
  );
  fetchMock.delete('glob:*/api/v1/sqllab/warning/*', {}, { name: 'discard' });
});
afterEach(async () => {
  // Unmount can start an authenticated discard request before fetch is called.
  await act(async () => cleanup());
  await fetchMock.callHistory.flush(true);
  fetchMock.clearHistory().removeRoutes();
});

test.each([
  {
    sql: "SELECT ';' AS delimiter; SELECT 2;",
    cursor: { line: 0, column: 3 },
    expected: "SELECT ';' AS delimiter;",
  },
  {
    sql: 'SELECT 1 /* ;\n */ + 2; SELECT 3;',
    cursor: { line: 1, column: 5 },
    expected: 'SELECT 1 /* ;\n */ + 2;',
  },
  {
    sql: 'SELECT 1; SELECT 2;',
    cursor: { line: 0, column: 8 },
    expected: 'SELECT 1;',
  },
  {
    sql: 'SELECT 1\n; SELECT 2;',
    cursor: { line: 1, column: 0 },
    expected: 'SELECT 1\n;',
  },
  {
    sql: 'SELECT 1; SELECT 2;',
    cursor: { line: 0, column: 14 },
    expected: ' SELECT 2;',
  },
  {
    sql: 'SELECT 1;\n\nSELECT\n  2',
    cursor: { line: 3, column: 2 },
    expected: 'SELECT\n  2',
  },
  { sql: '\n\nSELECT 2', cursor: { line: 2, column: 4 }, expected: 'SELECT 2' },
])(
  'current-statement shortcut at $cursor.line:$cursor.column captures $expected',
  async ({ sql, cursor, expected }) => {
    mockCursor = cursor;
    setup(sql);
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'SQL editor' }), {
      key: 'Enter',
      ctrlKey: true,
      shiftKey: true,
    });
    await screen.findByRole('dialog');
    expect(JSON.parse(String(estimates()[0].options.body))).toMatchObject({
      sql: expected,
      query_limit: 42,
    });
    expect(executions()).toHaveLength(0);
    expect(mockSetSelection).not.toHaveBeenCalled();
    expect(mockMoveCursor).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Run anyway' }));
    await waitFor(() => expect(executions()).toHaveLength(1));
    expect(JSON.parse(String(executions()[0].options.body))).toMatchObject({
      sql: expected,
      queryLimit: 42,
    });
  },
);

test('current-statement Run preserves an existing selection and cancel executes nothing', async () => {
  const store = setup('SELECT 1; SELECT 2;');
  mockCursor = { line: 0, column: 14 };
  act(() => {
    store.dispatch(queryEditorSetSelectedText(defaultQueryEditor, 'SELECT 1'));
  });
  fireEvent.keyDown(screen.getByRole('textbox', { name: 'SQL editor' }), {
    key: 'Enter',
    ctrlKey: true,
    shiftKey: true,
  });
  await screen.findByRole('dialog');
  expect(JSON.parse(String(estimates()[0].options.body)).sql).toBe(
    ' SELECT 2;',
  );
  expect(store.getState().sqlLab.unsavedQueryEditor.selectedText).toBe(
    'SELECT 1',
  );
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  });
  expect(executions()).toHaveLength(0);
  expect(mockSetSelection).not.toHaveBeenCalled();
});

test.each([
  { messageOnly: false, executionFails: false },
  { messageOnly: true, executionFails: false },
  { messageOnly: true, executionFails: true },
])(
  'keyboard Run confirms captured SQL (message-only=$messageOnly, execution-error=$executionFails)',
  async ({ messageOnly, executionFails }) => {
    const store = setup('SELECT 1; SELECT 2;');
    if (messageOnly) {
      jest.mocked(isFeatureEnabled).mockReturnValue(false);
      const database = {
        ...store.getState().sqlLab.databases[defaultQueryEditor.dbId!],
        id: defaultQueryEditor.dbId!,
        allow_run_async: false,
        allows_cost_estimate: false,
        query_warning_state: 'ready' as const,
        query_cost_warning: { enabled: true },
        engine_information: {
          query_warning_supported: true,
          query_cost_warning_metric: null,
        },
      };
      act(() => {
        store.dispatch(setDatabases([database]));
      });
      fetchMock.modifyRoute('check', {
        response: {
          prepared_query_id: '5148e631-18c4-4bb8-97d1-e8d161bc086e',
          result: {
            action: 'confirm',
            reason: 'warning',
            message: 'Review this query.',
          },
        },
      });
    }
    if (executionFails) {
      fetchMock.modifyRoute('execution', {
        response: { status: 500, body: { message: 'Execution failed' } },
      });
    }
    act(() => {
      store.dispatch(
        queryEditorSetSelectedText(defaultQueryEditor, 'SELECT 2'),
      );
    });
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'SQL editor' }), {
      key: 'Enter',
      ctrlKey: true,
    });
    await screen.findByRole('dialog', { name: 'Query warning' });
    expect(JSON.parse(String(estimates()[0].options.body)).sql).toBe(
      'SELECT 2',
    );
    expect(executions()).toHaveLength(0);
    if (messageOnly) {
      expect(screen.getByText('Review this query.')).toBeInTheDocument();
      expect(screen.queryByText('Warning threshold')).not.toBeInTheDocument();
    }
    const continueButton = screen.getByRole('button', { name: 'Run anyway' });
    fireEvent.click(continueButton);
    fireEvent.click(continueButton);
    await waitFor(() => expect(executions()).toHaveLength(1));
    expect(JSON.parse(String(executions()[0].options.body)).sql).toBe(
      'SELECT 2',
    );
    if (executionFails) {
      await waitFor(() =>
        expect(Object.values(store.getState().sqlLab.queries)).toEqual([
          expect.objectContaining({
            sql: 'SELECT 2',
            state: 'failed',
            errorMessage: 'Execution failed',
          }),
        ]),
      );
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(estimates()).toHaveLength(1);
      expect(executions()).toHaveLength(1);
    }
  },
);

function setupWithoutWarnings(sql: string) {
  const store = setup(sql);
  act(() => {
    store.dispatch(
      setDatabases([
        {
          ...store.getState().sqlLab.databases[defaultQueryEditor.dbId!],
          id: defaultQueryEditor.dbId!,
          query_warning_state: 'disabled',
          query_cost_warning: { enabled: false },
        },
      ]),
    );
  });
}

test.each([
  {
    sql: 'SELECT 1; -- ; nothing to run',
    cursor: { line: 0, column: 17 },
    warnings: true,
  },
  {
    sql: 'SELECT 1; /* ; */',
    cursor: { line: 0, column: 13 },
    warnings: false,
  },
  { sql: 'SELECT 1;\n', cursor: { line: 1, column: 0 }, warnings: true },
  { sql: 'SELECT 1;\n', cursor: { line: 1, column: 0 }, warnings: false },
  { sql: 'SELECT 1;', cursor: { line: 0, column: 9 }, warnings: false },
  { sql: 'SELECT 1;\n  ', cursor: { line: 1, column: 2 }, warnings: true },
  {
    sql: 'SELECT 1;; SELECT 2;',
    cursor: { line: 0, column: 9 },
    warnings: false,
  },
])(
  'current-statement shortcut ignores an empty statement in "$sql" (warnings=$warnings)',
  async ({ sql, cursor, warnings }) => {
    mockCursor = cursor;
    if (warnings) {
      setup(sql);
    } else {
      setupWithoutWarnings(sql);
    }
    await act(async () => {
      fireEvent.keyDown(screen.getByRole('textbox', { name: 'SQL editor' }), {
        key: 'Enter',
        ctrlKey: true,
        shiftKey: true,
      });
    });
    expect(estimates()).toHaveLength(0);
    expect(executions()).toHaveLength(0);
  },
);

test('current-statement Run still executes directly when warnings are off without changing selection', async () => {
  setupWithoutWarnings("SELECT 1; SELECT ';' AS value; SELECT 3;");
  mockCursor = { line: 0, column: 14 };
  fireEvent.keyDown(screen.getByRole('textbox', { name: 'SQL editor' }), {
    key: 'Enter',
    ctrlKey: true,
    shiftKey: true,
  });
  await waitFor(() => expect(executions()).toHaveLength(1));
  expect(JSON.parse(String(executions()[0].options.body)).sql).toBe(
    " SELECT ';' AS value;",
  );
  expect(estimates()).toHaveLength(0);
  expect(mockSetSelection).not.toHaveBeenCalled();
});

/** Start from the real QueryHistory row, action, reducer, and tab renderer. */
async function rerunFromHistory() {
  const store = setup('SELECT 1', 'history');
  fireEvent.click(await screen.findByRole('tab', { name: 'Query history' }));
  fireEvent.click(
    await within(
      await screen.findByRole('tabpanel', { name: 'Query history' }),
    ).findByTestId('plus-circle'),
  );
  await screen.findByRole('tab', {
    name: /Copy of Untitled Query 1/,
    selected: true,
  });
  return store;
}

test('history action opens a tab, checks its effective inputs, and executes that request once', async () => {
  fetchMock.modifyRoute('check', {
    response: {
      prepared_query_id: 'history-preparation',
      result: {
        ...warning,
        reason: 'unavailable',
        message: 'The estimate is unavailable.',
      },
    },
  });
  const store = await rerunFromHistory();
  await screen.findByRole('dialog');
  const checked = JSON.parse(String(estimates()[0].options.body));
  expect(checked).toEqual({
    database_id: 2,
    catalog: 'historical_catalog',
    schema: 'historical_schema',
    sql: 'SELECT 99',
    query_limit: 42,
    template_params: { origin: 'active' },
    execution: {
      client_id: expect.any(String),
      database_id: 2,
      catalog: 'historical_catalog',
      schema: 'historical_schema',
      sql: 'SELECT 99',
      queryLimit: 42,
      templateParams: '{"origin":"active"}',
      runAsync: false,
      sql_editor_id: expect.any(String),
      tab: 'Copy of Untitled Query 1',
      tmp_table_name: '',
      select_as_cta: false,
      ctas_method: 'TABLE',
      expand_data: true,
    },
  });
  expect(executions()).toHaveLength(0);
  const cloned = store
    .getState()
    .sqlLab.queryEditors.find(
      (qe: QueryEditor) =>
        qe.id === store.getState().sqlLab.tabHistory.slice(-1)[0],
    );
  expect(cloned?.id).not.toBe(defaultQueryEditor.id);
  fireEvent.click(screen.getByRole('button', { name: 'Run anyway' }));
  await waitFor(() => expect(executions()).toHaveLength(1));
  expect(JSON.parse(String(executions()[0].options.body))).toEqual({
    ...checked.execution,
    prepared_query_id: 'history-preparation',
    sql: checked.sql,
    database_id: checked.database_id,
    catalog: checked.catalog,
    schema: checked.schema,
    queryLimit: checked.query_limit,
    templateParams: '{"origin":"active"}',
    runAsync: false,
    sql_editor_id: cloned?.id,
  });
  expect(estimates()).toHaveLength(1);
});

test('cancelling history rerun confirmation keeps the new tab and never executes', async () => {
  const store = await rerunFromHistory();
  await screen.findByRole('dialog');
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  });
  expect(executions()).toHaveLength(0);
  expect(store.getState().sqlLab.tabHistory.slice(-1)[0]).not.toBe(
    defaultQueryEditor.id,
  );
});

test.each(['button', 'shortcut'])(
  'history rerun Stop via %s ignores a late check',
  async method => {
    let finish: (body: object) => void = () => {};
    const pending = new Promise<object>(resolve => {
      finish = resolve;
    });
    fetchMock.modifyRoute('check', { response: () => pending });
    await rerunFromHistory();
    expect(await screen.findByRole('button', { name: /Stop$/ })).toBeEnabled();
    expect(executions()).toHaveLength(0);
    if (method === 'button') {
      fireEvent.click(screen.getByRole('button', { name: /Stop$/ }));
    } else {
      fireEvent.keyDown(screen.getByRole('textbox', { name: 'SQL editor' }), {
        key: 'e',
        ctrlKey: true,
      });
    }
    await act(async () => {
      finish({ result: { action: 'proceed' } });
      await fetchMock.callHistory.flush(true);
    });
    expect(executions()).toHaveLength(0);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  },
);

test('the stop shortcut cancels a pending check and ignores its late result', async () => {
  let finish: (body: object) => void = () => {};
  const pending = new Promise<object>(resolve => {
    finish = resolve;
  });
  fetchMock.modifyRoute('check', { response: () => pending });
  setup('SELECT 1');
  const editor = screen.getByRole('textbox', { name: 'SQL editor' });
  fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });
  expect(await screen.findByRole('button', { name: /Stop$/ })).toBeEnabled();
  fireEvent.keyDown(editor, {
    key: detectOS() === 'MacOS' ? 'x' : 'e',
    ctrlKey: true,
  });
  expect(
    screen.queryByRole('button', { name: /Stop$/ }),
  ).not.toBeInTheDocument();
  await act(async () => {
    finish({ result: { action: 'proceed' } });
    await fetchMock.callHistory.flush(true);
  });
  expect(estimates()).toHaveLength(1);
  expect(executions()).toHaveLength(0);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

/** Keep an earlier execution in the real store while another Run is assessed. */
function setupEarlierExecution(state = QueryState.Running) {
  const store = setup('SELECT 1');
  const query = {
    ...successfulQuery,
    id: 'earlier-execution',
    sqlEditorId: defaultQueryEditor.id,
    sql: 'SELECT 0',
    changed_on: new Date().toISOString(),
  };
  act(() => {
    store.dispatch(startQuery(query));
    store.dispatch(refreshQueries({ [query.id]: { ...query, state } }));
  });
  fetchMock.post('glob:*/api/v1/query/stop', {}, { name: 'stop' });
  return { store, query };
}

test.each([
  ['button', QueryState.Running],
  ['shortcut', QueryState.Running],
  ['button', QueryState.Pending],
] as const)(
  'Stop via %s cancels the warning check without stopping an earlier %s query',
  async (method, state) => {
    let finish!: (body: object) => void;
    const pending = new Promise<object>(resolve => {
      finish = resolve;
    });
    fetchMock.modifyRoute('check', { response: () => pending });
    const { store, query } = setupEarlierExecution(state);
    const editor = screen.getByRole('textbox', { name: 'SQL editor' });
    fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });
    await waitFor(() => expect(estimates()).toHaveLength(1));
    if (method === 'button') {
      fireEvent.click(screen.getByRole('button', { name: /Stop$/ }));
    } else {
      fireEvent.keyDown(editor, {
        key: detectOS() === 'MacOS' ? 'x' : 'e',
        ctrlKey: true,
      });
    }
    await act(async () => {
      finish({ result: { action: 'proceed' } });
      await fetchMock.callHistory.flush(true);
    });
    const [check] = estimates();
    const { execution } = JSON.parse(check.options.body as string);
    expect(execution.client_id).not.toBe(query.id);
    expect(
      fetchMock.callHistory
        .calls('discard')
        .map(call => new URL(call.url).pathname),
    ).toEqual([
      `/api/v1/sqllab/warning/${execution.client_id}`,
      `/api/v1/sqllab/warning/${execution.client_id}`,
    ]);
    expect(fetchMock.callHistory.calls('stop')).toHaveLength(0);
    expect(store.getState().sqlLab.queries[query.id].state).toBe(state);
    expect(executions()).toHaveLength(0);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // Once the warning attempt is gone, Stop targets the earlier execution.
    fireEvent.click(screen.getByRole('button', { name: /Stop$/ }));
    await waitFor(() =>
      expect(store.getState().sqlLab.queries[query.id].state).toBe(
        QueryState.Stopped,
      ),
    );
    const stops = fetchMock.callHistory.calls('stop');
    expect(stops).toHaveLength(1);
    expect(JSON.parse(stops[0].options.body as string)).toEqual({
      client_id: query.id,
    });
  },
);

test.each(['Cancel', 'shortcut'])(
  '%s dismisses a warning confirmation without stopping an earlier execution',
  async method => {
    const { store, query } = setupEarlierExecution();
    const editor = screen.getByRole('textbox', { name: 'SQL editor' });
    fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });
    const dialog = await screen.findByRole('dialog');
    if (method === 'Cancel') {
      fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    } else {
      fireEvent.keyDown(editor, {
        key: detectOS() === 'MacOS' ? 'x' : 'e',
        ctrlKey: true,
      });
    }
    await act(async () => fetchMock.callHistory.flush(true));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(fetchMock.callHistory.calls('discard')).toHaveLength(1);
    expect(fetchMock.callHistory.calls('stop')).toHaveLength(0);
    expect(store.getState().sqlLab.queries[query.id].state).toBe(
      QueryState.Running,
    );
    expect(executions()).toHaveLength(0);
  },
);

test.each([true, false])(
  'page exit respects cancel_query_on_windows_unload=%s with a warning check pending',
  async cancelOnUnload => {
    let finish!: (body: object) => void;
    const pending = new Promise<object>(resolve => {
      finish = resolve;
    });
    fetchMock.modifyRoute('check', { response: () => pending });
    const { store, query } = setupEarlierExecution();
    act(() => {
      const database =
        store.getState().sqlLab.databases[defaultQueryEditor.dbId!];
      store.dispatch(
        setDatabases([
          {
            ...database,
            extra: JSON.stringify({
              cancel_query_on_windows_unload: cancelOnUnload,
            }),
          },
        ]),
      );
    });
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'SQL editor' }), {
      key: 'Enter',
      ctrlKey: true,
    });
    await waitFor(() => expect(estimates()).toHaveLength(1));
    const event = new Event('beforeunload', { cancelable: true });
    fireEvent(window, event);
    await act(async () => {
      finish({ result: warning, prepared_query_id: 'prepared-warning' });
      await fetchMock.callHistory.flush(true);
    });
    expect(event.defaultPrevented).toBe(cancelOnUnload);
    expect(fetchMock.callHistory.calls('stop')).toHaveLength(
      cancelOnUnload ? 1 : 0,
    );
    expect(store.getState().sqlLab.queries[query.id].state).toBe(
      cancelOnUnload ? QueryState.Stopped : QueryState.Running,
    );
    expect(executions()).toHaveLength(0);
    if (cancelOnUnload) {
      expect(fetchMock.callHistory.calls('discard').length).toBeGreaterThan(0);
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    } else {
      expect(fetchMock.callHistory.calls('discard')).toHaveLength(0);
      expect(screen.getByRole('dialog')).toHaveTextContent(warning.message);
    }
  },
);

test('ordinary autorun retains its existing direct execution path', async () => {
  setup('SELECT 1', 'automatic');
  await waitFor(() => expect(executions()).toHaveLength(1));
  expect(estimates()).toHaveLength(0);
});

test('explicit history intent survives the existing editor persistence filter', () => {
  expect(
    clearQueryEditors([
      { ...defaultQueryEditor, autorun: true, autorunSource: 'history' },
    ])[0],
  ).toMatchObject({ autorun: true, autorunSource: 'history' });
});

test.each(['disabled', 'proceed', 'confirm', 'close'])(
  'persisted history rerun starts before autosave and handles %s after switching tabs',
  async outcome => {
    jest
      .mocked(isFeatureEnabled)
      .mockImplementation(flag =>
        [
          FeatureFlag.EstimateQueryCost,
          FeatureFlag.SqllabBackendPersistence,
        ].includes(flag),
      );
    fetchMock.get('glob:*/api/v1/query/*', { count: 0, result: [] });
    fetchMock.post('glob:*/tabstateview/*/migrate_query', 200);
    let finishSave!: (value: { id: number }) => void;
    fetchMock.post(
      'glob:*/tabstateview/',
      () =>
        new Promise(resolve => {
          finishSave = resolve;
        }),
      { name: 'save-tab' },
    );
    let finishCheck!: (value: object) => void;
    fetchMock.modifyRoute('check', {
      response: () =>
        new Promise(resolve => {
          finishCheck = resolve;
        }),
    });
    const store = setup('SELECT 1', 'persisted-history');
    if (outcome === 'disabled') {
      act(() => {
        store.dispatch(
          setDatabases([
            {
              ...store.getState().sqlLab.databases[2],
              query_warning_state: 'disabled',
            },
          ]),
        );
      });
    }
    fireEvent.click(await screen.findByRole('tab', { name: 'Query history' }));
    fireEvent.click(
      await within(
        await screen.findByRole('tabpanel', { name: 'Query history' }),
      ).findByTestId('plus-circle'),
    );
    await screen.findByRole('tab', {
      name: /Copy of Untitled Query 1/,
      selected: true,
    });
    // No timer or manual persistence dispatch should be needed to start Run.
    await waitFor(() =>
      expect(outcome === 'disabled' ? executions() : estimates()).toHaveLength(
        1,
      ),
    );
    const editor = store
      .getState()
      .sqlLab.queryEditors.find(
        (qe: QueryEditor) =>
          qe.id === store.getState().sqlLab.tabHistory.slice(-1)[0],
      );
    if (!editor) throw new Error('Expected the history tab');
    let saving!: Promise<unknown>;
    act(() => {
      saving = (store.dispatch as AppDispatch)(syncQueryEditor(editor));
    });
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('save-tab')).toHaveLength(1),
    );
    fireEvent.click(screen.getByRole('tab', { name: /^Untitled Query 1/ }));
    if (outcome === 'close') {
      act(() => {
        store.dispatch(removeQueryEditor(editor));
      });
    }
    await act(async () => {
      finishSave({ id: 123 });
      await saving;
    });
    if (outcome !== 'disabled') {
      await act(async () => {
        finishCheck({
          result: outcome === 'confirm' ? warning : { action: 'proceed' },
          prepared_query_id: 'history-preparation',
        });
        await fetchMock.callHistory.flush(true);
      });
    }
    if (outcome === 'confirm') {
      await screen.findByRole('dialog');
      fireEvent.click(screen.getByRole('button', { name: 'Run anyway' }));
    }
    expect(estimates()).toHaveLength(outcome === 'disabled' ? 0 : 1);
    if (outcome === 'close') {
      expect(executions()).toHaveLength(0);
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    } else {
      await waitFor(() => expect(executions()).toHaveLength(1));
      expect(JSON.parse(String(executions()[0].options.body))).toMatchObject({
        sql_editor_id: outcome === 'disabled' ? editor.id : '123',
        sql: 'SELECT 99',
        queryLimit: 42,
        templateParams: '{"origin":"active"}',
      });
    }
    expect(store.getState().sqlLab.tabHistory.slice(-1)).toEqual([
      defaultQueryEditor.id,
    ]);
  },
);

test('an estimate timeout is displayed without triggering the execution retry', async () => {
  const message = 'Your session timed out';
  fetchMock.modifyRoute('check', {
    response: {
      status: 400,
      body: {
        errors: [
          {
            message,
            error_type: 'GENERIC_DB_ENGINE_ERROR',
            level: 'error',
            extra: { engine_name: 'PostgreSQL' },
          },
        ],
      },
    },
  });
  setup('SELECT 1');
  fireEvent.keyDown(screen.getByRole('textbox', { name: 'SQL editor' }), {
    key: 'Enter',
    ctrlKey: true,
  });
  expect(await screen.findByText(message)).toBeInTheDocument();
  await act(async () => {
    await fetchMock.callHistory.flush(true);
  });
  expect(executions()).toHaveLength(0);
});
