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
import { isFeatureEnabled } from '@superset-ui/core';
import {
  applyMiddleware,
  combineReducers,
  legacy_createStore as createStore,
  type Reducer,
} from 'redux';
import explore from 'src/explore/reducers/exploreReducer';
import { setControlValue } from 'src/explore/actions/exploreActions';
import { versionSessionLogMiddleware } from './sessionLogMiddleware';
import versionHistory, {
  selectVersionSessionLog,
  APPEND_VERSION_SESSION_LOG,
  CLEAR_VERSION_SESSION_LOG,
  INVALIDATE_CHART_NORMALIZATION_CONTROLS,
} from './reducer';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

const mockedIsFeatureEnabled = isFeatureEnabled as jest.Mock;

const buildStore = (state: object = {}) => ({
  getState: jest.fn(() => state),
  dispatch: jest.fn(),
});

const run = (
  store: ReturnType<typeof buildStore>,
  action: object,
  nextState?: object,
) => {
  const next = jest.fn(value => {
    if (nextState) store.getState.mockReturnValue(nextState);
    return value;
  });
  versionSessionLogMiddleware(store)(next)(action);
  return next;
};

beforeEach(() => {
  jest.clearAllMocks();
  mockedIsFeatureEnabled.mockReturnValue(true);
});

test('logs a session entry with the control label on SET_FIELD_VALUE', () => {
  const store = buildStore({
    user: { firstName: 'Ada', lastName: 'Lovelace' },
    explore: { controls: { metrics: { label: 'Metrics' } } },
  });
  run(
    store,
    { type: 'SET_FIELD_VALUE', controlName: 'metrics', value: ['count'] },
    {
      ...store.getState(),
      explore: {
        controls: { metrics: { label: 'Metrics', value: ['count'] } },
        form_data: { metrics: ['count'] },
      },
    },
  );
  expect(store.dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: APPEND_VERSION_SESSION_LOG,
      entry: expect.objectContaining({
        label: "Changed 'Metrics'",
        controlName: 'metrics',
        user: 'Ada Lovelace',
      }),
    }),
  );
});

test('falls back to a humanized control name when no label exists', () => {
  const store = buildStore({ explore: { controls: {} } });
  run(
    store,
    { type: 'SET_FIELD_VALUE', controlName: 'row_limit', value: 10 },
    {
      explore: { controls: {}, form_data: { row_limit: 10 } },
    },
  );
  expect(store.dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      entry: expect.objectContaining({
        label: "Changed 'row limit'",
        user: null,
      }),
    }),
  );
});

test('programmatic writes invalidate normalization without logging an edit', async () => {
  // Effects rewrite controls with no user gesture (transferred-control
  // cleanup after load, derived margins); logging them would report unsaved
  // edits the user never made. Built with the REAL action creator so the
  // `programmatic` key is pinned across modules — a rename on either side
  // fails here rather than silently reviving phantom entries.
  const { setControlValue } =
    await import('src/explore/actions/exploreActions');
  const store = buildStore({
    explore: { controls: { metrics: { label: 'Metrics' } } },
  });
  run(
    store,
    setControlValue('metrics', ['sum'], undefined, { programmatic: true }),
    { explore: { form_data: { metrics: ['sum'] } } },
  );
  expect(store.dispatch).toHaveBeenCalledTimes(1);
  expect(store.dispatch).toHaveBeenCalledWith({
    type: INVALIDATE_CHART_NORMALIZATION_CONTROLS,
    controls: ['metrics'],
  });

  // The same creator without the mark still logs.
  store.dispatch.mockClear();
  run(store, setControlValue('metrics', ['count']), {
    explore: { form_data: { metrics: ['count'] } },
  });
  expect(store.dispatch).toHaveBeenCalledWith(
    expect.objectContaining({ type: APPEND_VERSION_SESSION_LOG }),
  );
});

test('a write matching the hydrated default preserves normalization', async () => {
  const { setControlValue } =
    await import('src/explore/actions/exploreActions');
  const store = buildStore({
    explore: {
      controls: { show_totals: { label: 'Show totals' } },
      form_data: { show_totals: false },
    },
    versionHistory: {
      chartNormalization: {
        chartId: 7,
        hydrationSessionId: 'hydration-a',
        saveAttemptId: null,
        invalidatedControls: {},
        transitions: {
          show_totals: {
            control: 'show_totals',
            from_present: false,
            to_present: true,
            to_value: false,
          },
        },
      },
    },
  });

  run(
    store,
    setControlValue('show_totals', false, undefined, { programmatic: true }),
  );

  expect(store.dispatch).not.toHaveBeenCalled();
});

test('clears the session log when the explore page hydrates', () => {
  const store = buildStore();
  run(store, { type: 'HYDRATE_EXPLORE', data: {} });
  expect(store.dispatch).toHaveBeenCalledWith({
    type: CLEAR_VERSION_SESSION_LOG,
  });
});

test('a chart rename is logged as an unsaved change', () => {
  // Renames travel through UPDATE_CHART_TITLE, not SET_FIELD_VALUE; without
  // this the restore gate's dirty signal missed them and a restore silently
  // discarded the rename.
  const store = buildStore({
    user: { firstName: 'Ada', lastName: 'Lovelace' },
  });
  run(store, { type: 'UPDATE_CHART_TITLE', sliceName: 'New name' });
  expect(store.dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: APPEND_VERSION_SESSION_LOG,
      entry: expect.objectContaining({
        label: 'Renamed chart',
        controlName: 'slice_name',
        user: 'Ada Lovelace',
      }),
    }),
  );
});

test('a dataset reconciliation is logged as an unsaved change', async () => {
  // Editing a dataset in place reconciles the chart's form data against the
  // new columns but dispatches nothing the control branches record — only a
  // *swap* emits its own control change. Without this the restore gate saw
  // an empty log while the form had changed, and a restore discarded the
  // reconciled values with no warning. Built with the REAL action creator so
  // the shape is pinned across modules.
  const { updateFormDataByDatasource } =
    await import('src/explore/actions/exploreActions');
  const store = buildStore({
    user: { firstName: 'Ada', lastName: 'Lovelace' },
    explore: { controls: { datasource: { label: 'Dataset' } } },
  });
  const datasource = { id: 1, type: 'table' } as never;
  run(store, updateFormDataByDatasource(datasource, datasource));
  expect(store.dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: APPEND_VERSION_SESSION_LOG,
      entry: expect.objectContaining({
        label: "Changed 'Dataset'",
        controlName: 'datasource',
        user: 'Ada Lovelace',
      }),
    }),
  );
});

test('a browser history step is logged as an unsaved change', async () => {
  // Explore's own history entries carry chart state, so a back/forward
  // between them is an undo/redo that rebuilds the whole control map without
  // emitting a single control change. Unrecorded, a save (which clears the
  // log) followed by a step back to the pre-save controls left the restore
  // gate seeing a clean form that had in fact moved — and the restore
  // discarded it silently. Built with the REAL action creator: the constant
  // is named SET_EXPLORE_CONTROLS but its literal is
  // 'UPDATE_EXPLORE_CONTROLS'.
  const { setExploreControls } =
    await import('src/explore/actions/exploreActions');
  const store = buildStore({
    user: { firstName: 'Ada', lastName: 'Lovelace' },
  });
  run(store, setExploreControls({ viz_type: 'table' } as never));
  expect(store.dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: APPEND_VERSION_SESSION_LOG,
      entry: expect.objectContaining({
        label: 'Undid or redid a change',
        controlName: '__history__',
        user: 'Ada Lovelace',
      }),
    }),
  );
});

test('a history step cannot collapse into an adjacent control entry', async () => {
  // Collapsing is by controlName, so the sentinel must not collide with a
  // real control — otherwise a history step would silently replace the
  // preceding genuine edit rather than adding to it.
  const { setExploreControls } =
    await import('src/explore/actions/exploreActions');
  const store = buildStore({ explore: { controls: {} } });
  run(store, setExploreControls({} as never));
  const [[{ entry }]] = store.dispatch.mock.calls;
  expect(entry.controlName).not.toMatch(/^[a-z]/);
});

test('does nothing when the feature flag is disabled', () => {
  mockedIsFeatureEnabled.mockReturnValue(false);
  const store = buildStore();
  run(store, { type: 'SET_FIELD_VALUE', controlName: 'metrics', value: [] });
  expect(store.dispatch).not.toHaveBeenCalled();
});

test('passes every action through to the next middleware', () => {
  const store = buildStore();
  const action = { type: 'UNRELATED' };
  const next = run(store, action);
  expect(next).toHaveBeenCalledWith(action);
  expect(store.dispatch).not.toHaveBeenCalled();
});

test('inlined action-type literals match the real explore constants', async () => {
  // The middleware inlines these to keep explore out of the global
  // bundle; a rename in explore must fail here, not silently kill the
  // session log. Test code can afford the real imports.
  const middleware = await import('./sessionLogMiddleware');
  const exploreActions = await import('src/explore/actions/exploreActions');
  const hydrateExplore = await import('src/explore/actions/hydrateExplore');
  expect(middleware.SET_FIELD_VALUE).toBe(exploreActions.SET_FIELD_VALUE);
  expect(middleware.UPDATE_CHART_TITLE).toBe(exploreActions.UPDATE_CHART_TITLE);
  expect(middleware.UPDATE_FORM_DATA_BY_DATASOURCE).toBe(
    exploreActions.UPDATE_FORM_DATA_BY_DATASOURCE,
  );
  expect(middleware.SET_EXPLORE_CONTROLS).toBe(
    exploreActions.SET_EXPLORE_CONTROLS,
  );
  expect(middleware.HYDRATE_EXPLORE).toBe(hydrateExplore.HYDRATE_EXPLORE);
});

test.each([
  ['missing to undefined', {}, { x_axis_sort: undefined }],
  ['undefined to missing', { x_axis_sort: undefined }, {}],
  ['null to empty string', { x_axis_sort: null }, { x_axis_sort: '' }],
  ['empty array to empty object', { x_axis_sort: [] }, { x_axis_sort: {} }],
  ['same scalar', { x_axis_sort: 'name' }, { x_axis_sort: 'name' }],
  [
    'equal objects',
    { x_axis_sort: { column: 'name' } },
    { x_axis_sort: { column: 'name' } },
  ],
])('does not log an unchanged control value: %s', (_label, before, after) => {
  const store = buildStore({ explore: { form_data: before } });
  run(
    store,
    { type: 'SET_FIELD_VALUE', controlName: 'x_axis_sort' },
    {
      explore: { form_data: after },
    },
  );
  expect(store.dispatch).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: APPEND_VERSION_SESSION_LOG }),
  );
  expect(store.dispatch).toHaveBeenCalledWith({
    type: INVALIDATE_CHART_NORMALIZATION_CONTROLS,
    controls: ['x_axis_sort'],
  });
});

test('logs a dependent-control change even when the named value stays equal', () => {
  const store = buildStore({
    explore: { form_data: { x_axis: 'date', x_axis_sort: 'name' } },
  });
  run(
    store,
    { type: 'SET_FIELD_VALUE', controlName: 'x_axis', value: 'date' },
    {
      explore: { form_data: { x_axis: 'date', x_axis_sort: undefined } },
    },
  );
  expect(store.dispatch).toHaveBeenCalledWith(
    expect.objectContaining({ type: APPEND_VERSION_SESSION_LOG }),
  );
});

test('chart-triggered control writes skip no-ops but record real changes', async () => {
  const { setControlValue } =
    await import('src/explore/actions/exploreActions');
  const store = buildStore({ explore: { form_data: {} } });
  // Explore's chart hook calls this action creator with just name and value.
  run(store, setControlValue('x_axis_sort', undefined), {
    explore: { form_data: { x_axis_sort: undefined } },
  });
  expect(store.dispatch).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: APPEND_VERSION_SESSION_LOG }),
  );
  run(store, setControlValue('x_axis_sort', 'name'), {
    explore: { form_data: { x_axis_sort: 'name' } },
  });
  expect(store.dispatch).toHaveBeenCalledWith(
    expect.objectContaining({ type: APPEND_VERSION_SESSION_LOG }),
  );
});

test.each([
  {
    label: 'clearing a control holding its default',
    before: 10,
    formData: {},
    value: '',
    expected: 1,
  },
  {
    label: 're-picking after Back/Forward',
    before: 100,
    formData: { row_limit: 500 },
    value: 500,
    expected: 1,
  },
  {
    label: 'echoing a default absent from form data',
    before: 10,
    formData: {},
    value: 10,
    expected: 0,
  },
  {
    label: 'resolving an undefined write to the same default',
    before: 10,
    formData: {},
    value: undefined,
    expected: 0,
  },
])(
  '$label uses reducer-resolved control values',
  ({ before, formData, value, expected }) => {
    const reducer = combineReducers({ explore, versionHistory }) as Reducer;
    const store = createStore(
      reducer,
      {
        explore: {
          form_data: { viz_type: 'table', ...formData },
          controls: { row_limit: { value: before, default: 10 } },
        },
      },
      applyMiddleware(versionSessionLogMiddleware),
    );
    store.dispatch(setControlValue('row_limit', value));
    expect(selectVersionSessionLog(store.getState())).toHaveLength(expected);
  },
);

test('logs a reducer-derived sibling change with unchanged form data', () => {
  const reducer = combineReducers({ explore, versionHistory }) as Reducer;
  const store = createStore(
    reducer,
    {
      explore: {
        form_data: {
          viz_type: 'table',
          row_limit: 100,
          time_format: 'smart_date',
        },
        controls: {
          row_limit: { value: 100, rerender: ['time_format'] },
          time_format: {
            value: '',
            mapStateToProps: () => ({ value: 'smart_date' }),
          },
        },
      },
    },
    applyMiddleware(versionSessionLogMiddleware),
  );
  store.dispatch(setControlValue('row_limit', 100));
  expect(selectVersionSessionLog(store.getState())).toHaveLength(1);
});
