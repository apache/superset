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
import { applyMiddleware, createStore } from 'redux';
import thunk from 'redux-thunk';
import { renderHook, act } from '@testing-library/react';
import {
  FeatureFlag,
  getClientErrorObject,
  isFeatureEnabled,
} from '@superset-ui/core';
import fetchMock from 'fetch-mock';
import { createWrapper, waitFor } from 'spec/helpers/testing-library';
import {
  initialState,
  defaultQueryEditor,
  successfulQuery,
} from 'src/SqlLab/fixtures';
import { DEFAULT_BOOTSTRAP_DATA } from 'src/constants';
import { ADD_TOAST } from 'src/components/MessageToasts/actions';
import { ToastType } from 'src/components/MessageToasts/types';
import type { SqlLabRootState } from 'src/SqlLab/types';
import type { AppDispatch } from 'src/views/store';
import sqlLabReducer from 'src/SqlLab/reducers/sqlLab';
import {
  QUERY_EDITOR_SET_CATALOG,
  QUERY_EDITOR_SET_QUERY_LIMIT,
  QUERY_EDITOR_SET_SCHEMA,
  QUERY_EDITOR_SET_SELECTED_TEXT,
  QUERY_EDITOR_SET_SQL,
  QUERY_EDITOR_SET_TEMPLATE_PARAMS,
  QUERY_EDITOR_SETDB,
  queryEditorSetCursorPosition,
  queryEditorSetTitle,
  SET_DATABASES,
  SqlLabAction,
  syncQueryEditor,
} from 'src/SqlLab/actions/sqlLab';
import useQueryCostWarning from './useQueryCostWarning';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
  getClientErrorObject: jest.fn(
    jest.requireActual('@superset-ui/core').getClientErrorObject,
  ),
}));
const featureEnabled = jest.mocked(isFeatureEnabled);
const endpoint = 'glob:*/api/v1/sqllab/warning/*';
const executeEndpoint = 'glob:*/api/v1/sqllab/execute/*';
const preparationId = '5148e631-18c4-4bb8-97d1-e8d161bc086e';
const warning = {
  action: 'confirm',
  reason: 'warning',
  message: 'Above threshold',
  details: [
    { label: 'Estimated planner cost', value: '12.5 planner cost units' },
    { label: 'Warning threshold', value: '10 planner cost units' },
  ],
};

/** Control an estimate independently of the editor and execution response. */
function setup() {
  const resolvers: Array<(result: object) => void> = [];
  const responses = [0, 1].map(
    index =>
      new Promise<object>(resolve => {
        resolvers[index] = resolve;
      }),
  );
  fetchMock.delete(
    'glob:*/api/v1/sqllab/warning/*',
    {},
    { name: 'warning-discard' },
  );
  let requestIndex = 0;
  fetchMock.post(
    endpoint,
    () => {
      const response = responses[requestIndex];
      requestIndex += 1;
      return response;
    },
    {
      name: 'warning-check',
    },
  );
  fetchMock.post(
    executeEndpoint,
    { data: [], columns: [] },
    { name: 'warning-execute' },
  );
  const editor = {
    ...defaultQueryEditor,
    sql: 'SELECT 1',
    selectedText: '',
    templateParams: '{}',
    queryLimit: 0,
    inLocalStorage: true,
  };
  const state: SqlLabRootState = {
    ...initialState,
    localStorageUsageInKilobytes: 0,
    user: {
      ...initialState.user,
      isAnonymous: false,
      groups: [],
      roles: { Admin: [] },
    },
    common: {
      ...DEFAULT_BOOTSTRAP_DATA.common,
      conf: initialState.common.conf,
    },
    sqlLab: {
      ...initialState.sqlLab,
      dbConnect: false,
      errorMessage: null,
      editorTabLastUpdatedAt: 0,
      lastUpdatedActiveTab: '',
      queryEditors: [editor],
      queries: {},
      tables: [],
      unsavedQueryEditor: {},
      tabHistory: [editor.id],
      databases: {
        [editor.dbId!]: {
          id: editor.dbId,
          allow_run_async: false,
          allows_cost_estimate: true,
          query_warning_state: 'ready',
          query_cost_warning: {
            enabled: true,
            metric: 'total_cost',
            threshold: 10,
          },
          engine_information: { query_cost_warning_metric: 'total_cost' },
        },
      },
    },
  };
  const reducer = jest.fn(
    (
      currentState = state,
      action: SqlLabAction & { state?: SqlLabRootState },
    ): SqlLabRootState =>
      action.type === 'REPLACE' && action.state
        ? action.state
        : {
            ...currentState,
            sqlLab: sqlLabReducer(currentState.sqlLab, action),
          },
  );
  const store = createStore(reducer, state, applyMiddleware(thunk));
  const hook = renderHook(
    ({ limit = 1000 }) => useQueryCostWarning(editor, limit),
    {
      initialProps: { limit: 1000 },
      wrapper: createWrapper({ useRedux: true, store }),
    },
  );
  const replace = (change: (state: SqlLabRootState) => SqlLabRootState) =>
    act(() => {
      store.dispatch({ type: 'REPLACE', state: change(store.getState()) });
    });
  const finish = async (
    result: object,
    index = 0,
    preparedQueryId = preparationId,
  ) =>
    act(async () => {
      resolvers[index]({
        result,
        ...(preparedQueryId ? { prepared_query_id: preparedQueryId } : {}),
      });
      await new Promise(resolve => setTimeout(resolve, 0));
    });
  const start = () =>
    act(() => {
      hook.result.current.start();
    });
  const executions = () => fetchMock.callHistory.calls('warning-execute');
  return {
    ...hook,
    replace,
    finish,
    start,
    executions,
    editor,
    store,
    reducer,
  };
}

beforeEach(() => {
  featureEnabled.mockImplementation(
    flag => flag === FeatureFlag.EstimateQueryCost,
  );
});
afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  featureEnabled.mockReset();
});

test('proceed executes a captured request once', async () => {
  const h = setup();
  h.replace(state => ({
    ...state,
    sqlLab: {
      ...state.sqlLab,
      unsavedQueryEditor: {
        id: h.editor.id,
        sql: 'SELECT 99',
        selectedText: 'SELECT 2',
        catalog: 'catalog',
        schema: 'schema',
        templateParams: '{"x":2}',
        queryLimit: 25,
      },
    },
  }));
  h.start();
  h.start();
  expect(h.result.current.checking).toBe(true);
  await h.finish({ action: 'proceed' });
  await waitFor(() => expect(h.executions()).toHaveLength(1));
  const checked = JSON.parse(
    String(fetchMock.callHistory.calls('warning-check')[0].options.body),
  );
  const executed = JSON.parse(String(h.executions()[0].options.body));
  expect(checked).toEqual({
    execution: expect.objectContaining({
      sql: 'SELECT 2',
      catalog: 'catalog',
      schema: 'schema',
      queryLimit: 25,
    }),
    database_id: h.editor.dbId,
    sql: 'SELECT 2',
    catalog: 'catalog',
    schema: 'schema',
    template_params: { x: 2 },
    query_limit: 25,
  });
  expect(executed).toMatchObject({
    database_id: checked.database_id,
    sql: checked.sql,
    catalog: checked.catalog,
    schema: checked.schema,
    queryLimit: checked.query_limit,
    templateParams: '{"x":2}',
    runAsync: false,
  });
  expect(h.result.current.checking).toBe(false);
});

test.each([
  'before Run',
  'checking/proceed',
  'checking/confirm',
  'confirmation',
])(
  'tab persistence finishing %s preserves Run and uses the persisted tab ID',
  async phase => {
    const h = setup();
    let finishSave!: (value: { id: number }) => void;
    fetchMock.get(`glob:*/api/v1/database/${h.editor.dbId}`, {});
    fetchMock.post(
      'glob:*/tabstateview/',
      () =>
        new Promise(resolve => {
          finishSave = resolve;
        }),
      { name: 'save-tab' },
    );
    let saving: Promise<unknown>;
    act(() => {
      saving = (h.store.dispatch as AppDispatch)(syncQueryEditor(h.editor));
    });
    await waitFor(() =>
      expect(fetchMock.callHistory.calls('save-tab')).toHaveLength(1),
    );
    if (phase !== 'before Run') h.start();
    if (phase === 'confirmation') await h.finish(warning);
    await act(async () => {
      finishSave({ id: 12345 });
      await saving;
    });
    expect(h.store.getState().sqlLab.queryEditors[0]).toMatchObject({
      id: h.editor.id,
      immutableId: h.editor.immutableId,
      tabViewId: '12345',
      inLocalStorage: false,
    });
    if (phase === 'before Run') h.start();
    if (phase !== 'confirmation') {
      await h.finish(
        phase === 'checking/confirm' ? warning : { action: 'proceed' },
      );
    }
    if (phase === 'confirmation' || phase === 'checking/confirm') {
      expect(h.result.current.confirmation).toEqual(warning);
      act(() => {
        h.result.current.continueRun();
        h.result.current.continueRun();
      });
    }
    await waitFor(() => expect(h.executions()).toHaveLength(1));
    expect(fetchMock.callHistory.calls('warning-check')).toHaveLength(1);
    expect(JSON.parse(String(h.executions()[0].options.body))).toMatchObject({
      sql_editor_id: '12345',
      database_id: h.editor.dbId,
      sql: h.editor.sql,
      catalog: h.editor.catalog,
      schema: h.editor.schema,
      queryLimit: 1000,
      runAsync: false,
    });
  },
);

test.each(['rename', 'cursor', 'rule key order'])(
  '%s does not invalidate an unchanged query',
  async change => {
    const h = setup();
    h.start();
    await h.finish(warning);
    act(() => {
      if (change === 'rename') {
        h.store.dispatch(queryEditorSetTitle(h.editor, 'Renamed', h.editor.id));
      } else if (change === 'cursor') {
        h.store.dispatch(
          queryEditorSetCursorPosition(h.editor, { row: 0, column: 2 }),
        );
      } else {
        h.store.dispatch({
          type: SET_DATABASES,
          databases: [
            {
              ...h.store.getState().sqlLab.databases[h.editor.dbId!],
              query_cost_warning: {
                threshold: 10,
                metric: 'total_cost',
                enabled: true,
              },
            },
          ],
        });
      }
    });
    expect(h.result.current.confirmation).toEqual(warning);
    act(() => h.result.current.continueRun());
    await waitFor(() => expect(h.executions()).toHaveLength(1));
    expect(JSON.parse(String(h.executions()[0].options.body))).toMatchObject({
      sql: h.editor.sql,
      tab: change === 'rename' ? 'Renamed' : h.editor.name,
    });
  },
);

test.each([
  { reason: 'warning', runAsync: false, details: warning.details },
  { reason: 'warning', runAsync: true, details: warning.details },
  { reason: 'unavailable', runAsync: false, details: undefined },
  { reason: 'unavailable', runAsync: false, details: warning.details },
])(
  'requires confirmation for $reason with runAsync=$runAsync and continues once',
  async ({ reason, runAsync, details }) => {
    const h = setup();
    h.replace(state => ({
      ...state,
      sqlLab: {
        ...state.sqlLab,
        databases: {
          ...state.sqlLab.databases,
          [h.editor.dbId!]: {
            ...state.sqlLab.databases[h.editor.dbId!],
            allow_run_async: runAsync,
          },
        },
        unsavedQueryEditor: {
          id: h.editor.id,
          sql: 'SELECT 42',
          catalog: 'catalog',
          schema: 'schema',
          queryLimit: 25,
        },
      },
    }));
    h.start();
    expect(h.executions()).toHaveLength(0);
    await h.finish({
      ...warning,
      reason,
      details,
    });
    expect(h.executions()).toHaveLength(0);
    expect(h.result.current.confirmation?.reason).toBe(reason);
    h.start();
    expect(fetchMock.callHistory.calls('warning-check')).toHaveLength(1);
    act(() => {
      h.result.current.continueRun();
      h.result.current.continueRun();
    });
    await waitFor(() => expect(h.executions()).toHaveLength(1));
    const checked = JSON.parse(
      String(fetchMock.callHistory.calls('warning-check')[0].options.body),
    );
    expect(checked).toMatchObject({
      database_id: h.editor.dbId,
      sql: 'SELECT 42',
      catalog: 'catalog',
      schema: 'schema',
      query_limit: 25,
    });
    expect(JSON.parse(String(h.executions()[0].options.body))).toMatchObject({
      database_id: checked.database_id,
      sql: checked.sql,
      catalog: checked.catalog,
      schema: checked.schema,
      queryLimit: checked.query_limit,
      runAsync,
      prepared_query_id: preparationId,
    });
    expect(h.result.current.confirmation).toBeUndefined();
  },
);

test.each(['checking', 'dialog'])(
  'cancels during %s and ignores late results',
  async stage => {
    const h = setup();
    h.start();
    if (stage === 'dialog') await h.finish(warning);
    act(() => h.result.current.cancel());
    if (stage === 'checking') await h.finish({ action: 'proceed' });
    await act(async () => h.result.current.continueRun());
    expect(h.executions()).toHaveLength(0);
    expect(h.result.current.checking).toBe(false);
    expect(h.result.current.confirmation).toBeUndefined();
  },
);

test('a cancelled response cannot replace a newer attempt', async () => {
  const h = setup();
  h.start();
  act(() => h.result.current.cancel());
  h.start();
  await h.finish({ action: 'proceed' });
  expect(h.result.current.checking).toBe(true);
  expect(h.result.current.confirmation).toBeUndefined();
  expect(h.executions()).toHaveLength(0);
  await h.finish(warning, 1);
  expect(h.result.current.confirmation?.reason).toBe('warning');
  act(() => h.result.current.continueRun());
  await waitFor(() => expect(h.executions()).toHaveLength(1));
});

test('a late error cannot dismiss a newer confirmation or show a stale toast', async () => {
  const h = setup();
  let resolveError: (error: { error: string }) => void;
  const parseError = jest.mocked(getClientErrorObject).mockClear();
  parseError.mockReturnValueOnce(
    new Promise(resolve => {
      resolveError = resolve;
    }),
  );
  fetchMock.modifyRoute('warning-check', {
    response: { status: 400, body: { message: 'Old check failed' } },
  });
  h.start();
  await waitFor(() => expect(parseError).toHaveBeenCalledTimes(1));
  act(() => h.result.current.cancel());
  fetchMock.modifyRoute('warning-check', {
    response: {
      body: { result: warning, prepared_query_id: preparationId },
    },
  });
  h.start();
  await waitFor(() => expect(h.result.current.confirmation).toEqual(warning));
  await act(async () => resolveError({ error: 'Old check failed' }));
  expect(h.result.current.confirmation).toEqual(warning);
  expect(h.reducer).not.toHaveBeenCalledWith(
    expect.anything(),
    expect.objectContaining({ type: ADD_TOAST }),
  );
  expect(h.executions()).toHaveLength(0);
  act(() => h.result.current.continueRun());
  await waitFor(() => expect(h.executions()).toHaveLength(1));
});

test.each(
  [
    { type: QUERY_EDITOR_SET_SQL, sql: 'SELECT 3' },
    { type: QUERY_EDITOR_SET_SELECTED_TEXT, sql: 'SELECT 4' },
    { type: QUERY_EDITOR_SETDB, dbId: 99 },
    { type: QUERY_EDITOR_SET_CATALOG, catalog: 'other' },
    { type: QUERY_EDITOR_SET_SCHEMA, schema: 'other' },
    { type: QUERY_EDITOR_SET_TEMPLATE_PARAMS, templateParams: '{"x":1}' },
    { type: QUERY_EDITOR_SET_QUERY_LIMIT, queryLimit: 50 },
  ].flatMap(change =>
    [false, true].map(confirmed => ({ ...change, confirmed })),
  ),
)(
  'executes captured inputs after $type changes, confirmation displayed: $confirmed',
  async ({ confirmed, ...change }) => {
    const h = setup();
    // The other connection has the same warning settings; only its ID differs.
    h.replace(state => ({
      ...state,
      sqlLab: {
        ...state.sqlLab,
        databases: {
          ...state.sqlLab.databases,
          99: { ...state.sqlLab.databases[h.editor.dbId!], id: 99 },
        },
      },
    }));
    h.start();
    expect(h.result.current.checking).toBe(true);
    if (confirmed) await h.finish(warning);
    act(() => h.store.dispatch({ ...change, queryEditor: h.editor }));
    if (!confirmed) await h.finish(warning);
    await act(async () => h.result.current.continueRun());
    await waitFor(() => expect(h.executions()).toHaveLength(1));
    const checked = JSON.parse(
      String(fetchMock.callHistory.calls('warning-check')[0].options.body),
    );
    expect(JSON.parse(String(h.executions()[0].options.body))).toEqual({
      ...checked.execution,
      prepared_query_id: preparationId,
    });
  },
);

test.each(
  ['async', 'rule', 'audience', 'state', 'tab'].flatMap(field =>
    [false, true].map(confirmed => ({ field, confirmed })),
  ),
)(
  'preserves captured inputs after $field changes with confirmation displayed: $confirmed',
  async ({ field, confirmed }) => {
    const h = setup();
    h.start();
    if (confirmed) await h.finish(warning);
    h.replace(state => ({
      ...state,
      sqlLab: {
        ...state.sqlLab,
        ...(field === 'tab'
          ? { tabHistory: ['other'] }
          : {
              databases: {
                ...state.sqlLab.databases,
                [h.editor.dbId!]: {
                  ...state.sqlLab.databases[h.editor.dbId!],
                  ...(field === 'async' && { allow_run_async: true }),
                  ...(field === 'rule' && {
                    query_cost_warning: { enabled: false },
                  }),
                  ...(field === 'audience' && {
                    query_cost_warning: {
                      ...state.sqlLab.databases[h.editor.dbId!]
                        .query_cost_warning!,
                      all_users: true,
                    },
                  }),
                  ...(field === 'state' && {
                    query_warning_state: 'disabled' as const,
                  }),
                },
              },
            }),
      },
    }));
    if (!confirmed) await h.finish({ action: 'proceed' });
    await act(async () => h.result.current.continueRun());
    await waitFor(() => expect(h.executions()).toHaveLength(1));
    const checked = JSON.parse(
      String(fetchMock.callHistory.calls('warning-check')[0].options.body),
    );
    expect(JSON.parse(String(h.executions()[0].options.body))).toEqual({
      ...checked.execution,
      prepared_query_id: preparationId,
    });
  },
);

test('preserves the captured limit after a default limit change', async () => {
  const h = setup();
  h.start();
  h.rerender({ limit: 2000 });
  await h.finish({ action: 'proceed' });
  await act(async () => {
    await fetchMock.callHistory.flush(true);
  });
  expect(h.executions()).toHaveLength(1);
  expect(JSON.parse(String(h.executions()[0].options.body))).toMatchObject({
    queryLimit: 1000,
  });
  expect(h.result.current.confirmation).toBeUndefined();
  expect(h.result.current.checking).toBe(false);
});

test('confirmation stays attached to the original editor after switching tabs', async () => {
  const h = setup();
  h.start();
  await h.finish(warning);
  const { continueRun } = h.result.current;
  h.replace(state => ({
    ...state,
    sqlLab: {
      ...state.sqlLab,
      queryEditors: [
        ...state.sqlLab.queryEditors,
        { ...h.editor, id: 'other', immutableId: 'other', name: 'Other tab' },
      ],
      tabHistory: [h.editor.id, 'other'],
      unsavedQueryEditor: { id: 'other', sql: 'SELECT 99' },
    },
  }));
  await act(async () => continueRun());
  expect(h.result.current.confirmation).toBeUndefined();
  await waitFor(() => expect(h.executions()).toHaveLength(1));
  expect(JSON.parse(String(h.executions()[0].options.body))).toMatchObject({
    sql_editor_id: h.editor.id,
    tab: h.editor.name,
    sql: h.editor.sql,
  });
  const queries = Object.values(h.store.getState().sqlLab.queries);
  expect(queries).toHaveLength(1);
  expect(queries[0]).toMatchObject({ sqlEditorId: h.editor.id });
  expect(h.store.getState().sqlLab.tabHistory.slice(-1)).toEqual(['other']);
});

test.each(['unmounted', 'removed'])(
  '%s editors ignore a late response',
  async lifecycle => {
    const h = setup();
    h.start();
    if (lifecycle === 'unmounted') h.unmount();
    else
      h.replace(state => ({
        ...state,
        sqlLab: { ...state.sqlLab, queryEditors: [] },
      }));
    await h.finish({ action: 'proceed' });
    await act(async () => {
      await fetchMock.callHistory.flush(true);
    });
    expect(h.executions()).toHaveLength(0);
  },
);

test.each([
  {},
  [],
  { action: 'bogus' },
  { status: 'disabled' },
  { ...warning, action: undefined },
  { ...warning, reason: 'bogus' },
  { ...warning, message: undefined },
  { ...warning, message: '' },
  { ...warning, message: '  ' },
  { ...warning, details: null },
  { ...warning, details: {} },
  { ...warning, details: [null] },
  { ...warning, details: [{ label: 'Estimate', value: 12 }] },
  { ...warning, details: [{ label: 1, value: '12' }] },
])(
  'malformed response %j reports an error and never executes',
  async result => {
    const h = setup();
    h.start();
    await h.finish(result);
    expect(h.executions()).toHaveLength(0);
    expect(h.result.current.checking).toBe(false);
    expect(h.result.current.confirmation).toBeUndefined();
    expect(h.reducer).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        type: ADD_TOAST,
        payload: expect.objectContaining({
          toastType: ToastType.Danger,
          text: 'The query warning response was invalid.',
        }),
      }),
    );
  },
);

test.each([undefined, null, '', 42])(
  'confirmation with preparation ID %j is rejected without executing',
  async preparedQueryId => {
    const h = setup();
    fetchMock.modifyRoute('warning-check', {
      response: { result: warning, prepared_query_id: preparedQueryId },
    });
    h.start();
    await waitFor(() => expect(h.result.current.checking).toBe(false));
    act(() => h.result.current.continueRun());
    expect(h.executions()).toHaveLength(0);
    expect(h.result.current.confirmation).toBeUndefined();
    expect(h.reducer).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        type: ADD_TOAST,
        payload: expect.objectContaining({
          toastType: ToastType.Danger,
          text: 'The query warning response was invalid.',
        }),
      }),
    );
    expect(fetchMock.callHistory.calls('warning-discard')).toHaveLength(1);
  },
);

test('an inactive server check can proceed without a preparation', async () => {
  const h = setup();
  fetchMock.modifyRoute('warning-check', {
    response: { result: { action: 'proceed' } },
  });
  h.start();
  await waitFor(() => expect(h.executions()).toHaveLength(1));
  const executed = JSON.parse(String(h.executions()[0].options.body));
  expect(executed).not.toHaveProperty('prepared_query_id');
});

test('an estimate error preserves the saved tab result until the next execution', async () => {
  const h = setup();
  h.replace(state => ({
    ...state,
    sqlLab: {
      ...state.sqlLab,
      queries: { [successfulQuery.id]: successfulQuery },
      queryEditors: [
        {
          ...h.editor,
          inLocalStorage: false,
          tabViewId: '42',
          latestQueryId: successfulQuery.id,
        },
      ],
    },
  }));
  const before = h.store.getState().sqlLab;
  const errors = [
    {
      error_type: 'GENERIC_DB_ENGINE_ERROR',
      level: 'error',
      message: 'relation "missing" does not exist',
      extra: { engine_name: 'PostgreSQL' },
    },
  ];
  fetchMock.modifyRoute('warning-check', {
    response: { status: 400, body: { errors } },
  });
  h.start();
  await waitFor(() => expect(h.result.current.checking).toBe(false));
  const { queries, activeSouthPaneTab, unsavedQueryEditor } =
    h.store.getState().sqlLab;
  expect(activeSouthPaneTab).toBe('Results');
  expect(h.result.current.warningError?.errors).toEqual(errors);
  expect(queries).toEqual(before.queries);
  expect(unsavedQueryEditor).toEqual(before.unsavedQueryEditor);
  expect(h.store.getState().sqlLab.queryEditors).toEqual(before.queryEditors);
  expect(h.executions()).toHaveLength(0);
  expect(h.result.current.confirmation).toBeUndefined();
  expect(h.reducer).not.toHaveBeenCalledWith(
    expect.anything(),
    expect.objectContaining({ type: ADD_TOAST }),
  );
  fetchMock.modifyRoute('warning-check', {
    response: { result: { action: 'proceed' } },
  });
  h.start();
  await waitFor(() => expect(h.executions()).toHaveLength(1));
  expect(h.result.current.warningError).toBeUndefined();
});

test.each([403, 400, 500])(
  'HTTP %s remains an error and never executes',
  async status => {
    const h = setup();
    fetchMock.modifyRoute('warning-check', {
      response: {
        status,
        body:
          status === 400
            ? { errors: [{ message: 'Check failed' }] }
            : { message: 'Check failed' },
      },
    });
    h.start();
    await waitFor(() => expect(h.result.current.checking).toBe(false));
    expect(h.executions()).toHaveLength(0);
    expect(h.result.current.confirmation).toBeUndefined();
    expect(h.reducer).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        type: ADD_TOAST,
        payload: expect.objectContaining({
          toastType: ToastType.Danger,
          text: 'Check failed',
        }),
      }),
    );
  },
);

test.each([
  { status: 500, text: 'Internal Server Error' },
  { status: 599, text: 'Query warning check failed.' },
])(
  'HTTP $status without an error message reports "$text" and never executes',
  async ({ status, text }) => {
    const h = setup();
    fetchMock.modifyRoute('warning-check', {
      response: { status, body: {} },
    });
    h.start();
    await waitFor(() => expect(h.result.current.checking).toBe(false));
    expect(h.executions()).toHaveLength(0);
    expect(h.result.current.confirmation).toBeUndefined();
    expect(h.reducer).toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({
        type: ADD_TOAST,
        payload: expect.objectContaining({
          toastType: ToastType.Danger,
          text,
        }),
      }),
    );
  },
);

test.each(['disabled', 'unsupported', 'ctas', 'automatic'])(
  'known inactive %s keeps the existing execution path',
  async reason => {
    const h = setup();
    if (reason === 'disabled' || reason === 'unsupported') {
      h.replace(state => ({
        ...state,
        sqlLab: {
          ...state.sqlLab,
          databases: {
            [h.editor.dbId!]: {
              ...state.sqlLab.databases[h.editor.dbId!],
              query_warning_state: reason,
            },
          },
        },
      }));
    }
    act(() => {
      h.result.current.start(
        reason === 'ctas' ? 'warning_output' : '',
        reason === 'ctas',
        'TABLE',
        reason === 'automatic',
      );
    });
    await waitFor(() => expect(h.executions()).toHaveLength(1));
    expect(fetchMock.callHistory.calls('warning-check')).toHaveLength(0);
    if (reason === 'ctas') {
      expect(JSON.parse(String(h.executions()[0].options.body))).toMatchObject({
        select_as_cta: true,
        tmp_table_name: 'warning_output',
        ctas_method: 'TABLE',
      });
    }
  },
);

test('ready checks do not require numeric estimation prerequisites', async () => {
  const h = setup();
  featureEnabled.mockReturnValue(false);
  h.replace(state => ({
    ...state,
    sqlLab: {
      ...state.sqlLab,
      databases: {
        [h.editor.dbId!]: {
          ...state.sqlLab.databases[h.editor.dbId!],
          allows_cost_estimate: false,
          query_cost_warning: { enabled: true, notice: 'Custom settings' },
          engine_information: {
            query_cost_warning_metric: null,
            query_warning_supported: true,
          },
        },
      },
    },
  }));
  h.start();
  await h.finish({ action: 'proceed' });
  expect(fetchMock.callHistory.calls('warning-check')).toHaveLength(1);
  await waitFor(() => expect(h.executions()).toHaveLength(1));
});

test.each(['invalid', undefined] as const)(
  '%s server state reaches validation and errors never execute',
  async stateValue => {
    const h = setup();
    h.replace(state => ({
      ...state,
      sqlLab: {
        ...state.sqlLab,
        databases: {
          [h.editor.dbId!]: {
            ...state.sqlLab.databases[h.editor.dbId!],
            query_warning_state: stateValue,
            query_cost_warning: { enabled: false },
          },
        },
      },
    }));
    fetchMock.modifyRoute('warning-check', {
      response: {
        status: 400,
        body: { message: 'The saved query cost warning rule is invalid.' },
      },
    });
    h.start();
    await waitFor(() => expect(h.result.current.checking).toBe(false));
    expect(fetchMock.callHistory.calls('warning-check')).toHaveLength(1);
    expect(h.executions()).toHaveLength(0);
    expect(h.result.current.confirmation).toBeUndefined();
  },
);

test('HTTP detail strings remain exact without a numeric parser', async () => {
  const h = setup();
  const details = [
    { label: 'Usage', value: 'Up to 9,007,199,254,740,993,123 bytes' },
    { label: 'Planner cost', value: '0.123456789123456789' },
  ];
  fetchMock.modifyRoute('warning-check', {
    response: {
      body: {
        result: { ...warning, details },
        prepared_query_id: preparationId,
      },
    },
  });
  h.start();
  await waitFor(() =>
    expect(h.result.current.confirmation?.details).toEqual(details),
  );
  expect(h.executions()).toHaveLength(0);
});

test('invalid template JSON is an error before an estimate or execution request', async () => {
  const h = setup();
  h.replace(state => ({
    ...state,
    sqlLab: {
      ...state.sqlLab,
      unsavedQueryEditor: { id: h.editor.id, templateParams: '{invalid' },
    },
  }));
  h.start();
  await waitFor(() => expect(h.result.current.checking).toBe(false));
  expect(fetchMock.callHistory.calls('warning-check')).toHaveLength(0);
  expect(h.executions()).toHaveLength(0);
});

test('confirmation executes the server preparation once without discarding it', async () => {
  const h = setup();
  act(() => {
    h.result.current.start();
  });
  await h.finish(warning, 0, 'prepared-1');
  act(() => {
    h.result.current.continueRun();
    h.result.current.continueRun();
  });
  await waitFor(() => expect(h.executions()).toHaveLength(1));
  const executed = JSON.parse(String(h.executions()[0].options.body));
  expect(executed.prepared_query_id).toBe('prepared-1');
  expect(fetchMock.callHistory.calls('warning-discard')).toHaveLength(0);
});

test.each([200, 500])(
  'cancellation prevents execution even when discard returns %s',
  async status => {
    const h = setup();
    fetchMock.modifyRoute('warning-discard', {
      response: { status, body: {} },
    });
    h.start();
    await h.finish(warning, 0, 'prepared-1');
    act(() => h.result.current.cancel());
    await act(async () => {
      await fetchMock.callHistory.flush(true);
      h.result.current.continueRun();
    });
    expect(fetchMock.callHistory.calls('warning-discard')).toHaveLength(1);
    expect(h.executions()).toHaveLength(0);
    expect(h.result.current.confirmation).toBeUndefined();
    expect(h.reducer).not.toHaveBeenCalledWith(
      expect.anything(),
      expect.objectContaining({ type: ADD_TOAST }),
    );
  },
);

test('a late preparation is discarded after cancellation', async () => {
  const h = setup();
  h.start();
  act(() => h.result.current.cancel());
  await h.finish({ action: 'proceed' }, 0, 'late-preparation');
  expect(h.executions()).toHaveLength(0);
  expect(fetchMock.callHistory.calls('warning-discard')).toHaveLength(2);
});

test('warning preparation receives the same URL context as execution', async () => {
  window.history.replaceState({}, '', '?sample=kept');
  try {
    const h = setup();
    h.start();
    await h.finish(warning, 0, 'prepared-url');
    const [request] = fetchMock.callHistory.calls('warning-check');
    expect(new URL(request.url).searchParams.get('sample')).toBe('kept');
    act(() => h.result.current.continueRun());
    await waitFor(() => expect(h.executions()).toHaveLength(1));
    expect(new URL(h.executions()[0].url).searchParams.get('sample')).toBe(
      'kept',
    );
  } finally {
    window.history.replaceState({}, '', '/');
  }
});
