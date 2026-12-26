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
import { SupersetClient, type Filters } from '@superset-ui/core';
import dataMaskReducer from 'src/dataMask/reducer';
import { updateDataMask } from 'src/dataMask/actions';
import type { AnyAction } from 'redux';
import type { ThunkAction, ThunkDispatch } from 'redux-thunk';
import savedViewsReducer, {
  initialSavedViewsState,
} from '../reducers/savedViews';
import type { RootState } from '../types';
import {
  applySavedView,
  fetchSavedViews,
  fetchResolvedSavedView,
  checkDefaultSavedView,
  savedViewsLoaded,
  savedViewActivated,
  applyDashboardDefault,
  loadSavedViews,
  createSavedView,
  updateSavedViewFilters,
  renameSavedView,
  setDefaultSavedView,
  deleteSavedView,
  openDefaultSavedViewWhenListed,
  type SavedViewsList,
} from './savedViews';

const resolved = (id: string) => ({
  view: {
    id,
    name: id,
    data_mask: {},
    filter_names: {},
    is_default: false,
    changed_on: null,
  },
  data_mask: {},
  skipped: [],
});

function harness(filters: Filters = {}) {
  let state = {
    dashboardInfo: { id: 7 },
    nativeFilters: { filters },
    dataMask: {},
    dashboardSavedViews: { ...initialSavedViewsState, dashboardId: 7 },
  } as unknown as RootState;
  const actions: AnyAction[] = [];
  const getState = () => state;
  const dispatch = ((
    action: AnyAction | ThunkAction<unknown, RootState, unknown, AnyAction>,
  ) => {
    if (typeof action === 'function')
      return action(dispatch, getState, undefined);
    actions.push(action);
    state = {
      ...state,
      dataMask: dataMaskReducer(state.dataMask, action),
      dashboardSavedViews: savedViewsReducer(
        state.dashboardSavedViews,
        action as Parameters<typeof savedViewsReducer>[1],
      ),
    };
    return action;
  }) as ThunkDispatch<RootState, unknown, AnyAction>;
  return {
    dispatch,
    getState,
    actions,
    navigate: () => {
      state = { ...state, dashboardInfo: { ...state.dashboardInfo, id: 8 } };
    },
  };
}

function deferred() {
  let complete: (value: unknown) => void = () => {};
  const promise = new Promise<unknown>(resolve => {
    complete = resolve;
  });
  return {
    promise: promise as ReturnType<typeof SupersetClient.get>,
    complete,
  };
}

afterEach(() => jest.restoreAllMocks());

test('a slower view lookup never overrides the latest view choice', async () => {
  const first = deferred();
  const second = deferred();
  jest
    .spyOn(SupersetClient, 'get')
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise);
  const { dispatch, getState } = harness();
  const earlier = dispatch(applySavedView(7, 'first'));
  const later = dispatch(applySavedView(7, 'second'));
  second.complete({ json: { result: resolved('second') } });
  await later;
  first.complete({ json: { result: resolved('first') } });
  await earlier;
  expect(getState().dashboardSavedViews?.activeViewId).toBe('second');
});

test('dashboard default cancels an outstanding view lookup', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
  const { dispatch, getState } = harness();
  const applying = dispatch(applySavedView(7, 'first'));
  await dispatch(applyDashboardDefault(7));
  pending.complete({ json: { result: resolved('first') } });
  await applying;
  expect(getState().dashboardSavedViews?.activeViewId).toBeNull();
});

test('a view lookup cannot apply filters to another dashboard after navigation', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
  const { dispatch, navigate, actions } = harness();
  const applying = dispatch(applySavedView(7, 'first'));
  navigate();
  pending.complete({ json: { result: resolved('first') } });
  await applying;
  expect(actions.map(action => action.type)).toEqual([
    'SAVED_VIEW_APPLY_STARTED',
  ]);
});

test.each(['load', 'create', 'update', 'rename', 'default', 'delete'] as const)(
  '%s response cannot overwrite another dashboard after navigation',
  async operation => {
    const pending = deferred();
    jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
    jest.spyOn(SupersetClient, 'post').mockReturnValue(pending.promise);
    jest.spyOn(SupersetClient, 'put').mockReturnValue(pending.promise);
    jest.spyOn(SupersetClient, 'delete').mockReturnValue(pending.promise);
    const { dispatch, navigate, actions } = harness();
    const requests = {
      load: loadSavedViews(7),
      create: createSavedView(7, 'name', false),
      update: updateSavedViewFilters(7, 'first'),
      rename: renameSavedView(7, 'first', 'name'),
      default: setDefaultSavedView(7, 'first', true),
      delete: deleteSavedView(7, 'first'),
    };
    const request = dispatch(
      requests[operation] as ThunkAction<
        Promise<unknown>,
        RootState,
        unknown,
        AnyAction
      >,
    );
    navigate();
    pending.complete({
      json: {
        result:
          operation === 'load'
            ? [resolved('first').view]
            : resolved('first').view,
        max_count: 25,
      },
    });
    await request;
    expect(actions).toEqual([]);
  },
);

test('a list requested before a save cannot erase the newly saved view', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
  jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    json: { result: resolved('new').view },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.post>>);
  const { dispatch, getState } = harness();
  const loading = dispatch(loadSavedViews(7));
  await dispatch(createSavedView(7, 'new', false));
  pending.complete({ json: { result: [], max_count: 25 } });
  await loading;
  expect(getState().dashboardSavedViews?.views.map(view => view.id)).toEqual([
    'new',
  ]);
  expect(getState().dashboardSavedViews?.activeViewId).toBe('new');
});

test.each(['dashboard default', 'another view', 'navigation', 'abort'])(
  'background default validation cannot override %s',
  async choice => {
    const request = deferred();
    jest.spyOn(SupersetClient, 'get').mockReturnValueOnce(request.promise);
    const { dispatch, actions, navigate } = harness();
    const initial = resolved('first');
    dispatch(savedViewActivated(7, initial, true));
    const controller = new AbortController();
    const pending = dispatch(
      checkDefaultSavedView(7, 'first', controller.signal),
    );
    if (choice === 'dashboard default')
      await dispatch(applyDashboardDefault(7));
    if (choice === 'another view')
      dispatch(savedViewActivated(7, resolved('second')));
    if (choice === 'navigation') navigate();
    if (choice === 'abort') controller.abort();
    const count = actions.length;
    request.complete({
      json: {
        result: {
          ...initial,
          skipped: [
            {
              filter_id: 'gone',
              filter_name: 'Removed',
              reason: 'filter_removed',
              values: [],
            },
          ],
        },
      },
    });
    await pending;
    expect(actions).toHaveLength(count);
  },
);

const regionFilters = {
  region: {
    id: 'region',
    type: 'NATIVE_FILTER',
    name: 'Region',
    filterType: 'filter_select',
    controlValues: {},
    defaultDataMask: { filterState: { value: ['default'] } },
  },
} as unknown as Filters;

test('manual filter changes cancel a pending view lookup', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
  const { dispatch, getState, actions } = harness(regionFilters);
  const applying = dispatch(applySavedView(7, 'first'));
  dispatch(updateDataMask('region', { filterState: { value: ['manual'] } }));
  const count = actions.length;
  pending.complete({ json: { result: resolved('first') } });
  await applying;
  expect(actions).toHaveLength(count);
  expect(getState().dataMask.region.filterState?.value).toEqual(['manual']);
});

test.each([true, false])(
  'deleting a view resets filters only when active: %s',
  async active => {
    jest
      .spyOn(SupersetClient, 'delete')
      .mockResolvedValue(
        {} as Awaited<ReturnType<typeof SupersetClient.delete>>,
      );
    const { dispatch, getState } = harness(regionFilters);
    dispatch(savedViewActivated(7, resolved(active ? 'first' : 'second')));
    dispatch(updateDataMask('region', { filterState: { value: ['saved'] } }));
    await dispatch(deleteSavedView(7, 'first'));
    expect(getState().dataMask.region.filterState?.value).toEqual([
      active ? 'default' : 'saved',
    ]);
    expect(getState().dashboardSavedViews?.activeViewId).toBe(
      active ? null : 'second',
    );
  },
);

test('deleting a view does not reset a different view chosen while deletion is pending', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'delete').mockReturnValue(pending.promise);
  const { dispatch, getState } = harness(regionFilters);
  dispatch(savedViewActivated(7, resolved('first')));
  const deleting = dispatch(deleteSavedView(7, 'first'));
  dispatch(savedViewActivated(7, resolved('second')));
  dispatch(updateDataMask('region', { filterState: { value: ['newer'] } }));
  pending.complete({});
  await deleting;
  expect(getState().dataMask.region.filterState?.value).toEqual(['newer']);
  expect(getState().dashboardSavedViews?.activeViewId).toBe('second');
});

test('background validation preserves an inverse selection with the same values', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
  const { dispatch, getState, actions } = harness(regionFilters);
  const initial = {
    ...resolved('first'),
    data_mask: {
      region: {
        filterState: { value: ['APAC'] },
        extraFormData: {
          filters: [{ col: 'region', op: 'IN' as const, val: ['APAC'] }],
        },
      },
    },
  };
  dispatch(savedViewActivated(7, initial, true));
  dispatch(updateDataMask('region', initial.data_mask.region));
  const checking = dispatch(
    checkDefaultSavedView(7, 'first', new AbortController().signal),
  );
  dispatch(
    updateDataMask('region', {
      filterState: { value: ['APAC'] },
      extraFormData: {
        filters: [{ col: 'region', op: 'NOT IN', val: ['APAC'] }],
      },
    }),
  );
  const count = actions.length;
  pending.complete({
    json: {
      result: {
        ...initial,
        data_mask: {},
        skipped: [
          {
            filter_id: 'region',
            filter_name: 'Region',
            reason: 'values_unavailable',
            values: ['APAC'],
          },
        ],
      },
    },
  });
  await checking;
  expect(actions).toHaveLength(count);
  expect(getState().dataMask.region.extraFormData?.filters?.[0].op).toBe(
    'NOT IN',
  );
});

test('loading a list without the active view restores dashboard defaults', async () => {
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: [], max_count: 25 },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.get>>);
  const { dispatch, getState } = harness(regionFilters);
  dispatch(savedViewActivated(7, resolved('first')));
  dispatch(updateDataMask('region', { filterState: { value: ['saved'] } }));
  await dispatch(loadSavedViews(7));
  expect(getState().dashboardSavedViews?.activeViewId).toBeNull();
  expect(getState().dataMask.region.filterState?.value).toEqual(['default']);
});

test('a failed delete leaves the active view and filters unchanged', async () => {
  jest
    .spyOn(SupersetClient, 'delete')
    .mockRejectedValue(new Error('delete failed'));
  const { dispatch, getState } = harness(regionFilters);
  dispatch(savedViewActivated(7, resolved('first')));
  dispatch(updateDataMask('region', { filterState: { value: ['saved'] } }));
  await expect(dispatch(deleteSavedView(7, 'first'))).rejects.toThrow(
    'delete failed',
  );
  expect(getState().dashboardSavedViews?.activeViewId).toBe('first');
  expect(getState().dataMask.region.filterState?.value).toEqual(['saved']);
});

test('a pending picker cannot replace a newly saved view', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
  jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    json: { result: resolved('new').view },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.post>>);
  const { dispatch, getState } = harness();
  const applying = dispatch(applySavedView(7, 'first'));
  await dispatch(createSavedView(7, 'new', false));
  pending.complete({ json: { result: resolved('first') } });
  await applying;
  expect(getState().dashboardSavedViews?.activeViewId).toBe('new');
});

test('a save response cannot replace a newer picker choice', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'post').mockReturnValue(pending.promise);
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: resolved('second') },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.get>>);
  const { dispatch, getState } = harness();
  const creating = dispatch(createSavedView(7, 'new', false));
  await dispatch(applySavedView(7, 'second'));
  pending.complete({ json: { result: resolved('new').view } });
  await creating;
  expect(getState().dashboardSavedViews?.activeViewId).toBe('second');
  expect(getState().dashboardSavedViews?.views.map(view => view.id)).toContain(
    'new',
  );
});

test('only an explicit apply asks the server to re-read missing values', async () => {
  const get = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: resolved('first') },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.get>>);
  const { dispatch } = harness();
  await dispatch(applySavedView(7, 'first'));
  expect(get).toHaveBeenLastCalledWith(
    expect.objectContaining({
      endpoint: '/api/v1/dashboard/7/saved_views/first/resolved?refresh=true',
    }),
  );
  dispatch(savedViewActivated(7, resolved('first'), true));
  await dispatch(
    checkDefaultSavedView(7, 'first', new AbortController().signal),
  );
  expect(get).toHaveBeenLastCalledWith(
    expect.objectContaining({
      endpoint: '/api/v1/dashboard/7/saved_views/first/resolved',
    }),
  );
});

test('a default listed after hydration replaces a view left active by an earlier visit', async () => {
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: resolved('default') },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.get>>);
  const { dispatch, getState } = harness();
  // Same dashboard opened again in the app: the previous visit's view is
  // still in the store when this visit hydrates.
  dispatch(savedViewActivated(7, resolved('earlier')));
  const defaultView = { ...resolved('default').view, is_default: true };
  await dispatch(
    openDefaultSavedViewWhenListed(
      7,
      Promise.resolve({ views: [defaultView], maxCount: 25, defaultView }),
      new AbortController().signal,
    ),
  );
  expect(getState().dashboardSavedViews).toEqual(
    expect.objectContaining({
      activeViewId: 'default',
      openedWithDefault: true,
      loaded: true,
    }),
  );
});

function pendingDefaultList() {
  const defaultView = { ...resolved('old').view, is_default: true };
  const get = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: resolved(defaultView.id) },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.get>>);
  let complete!: (list: SavedViewsList) => void;
  const list = new Promise<SavedViewsList>(resolve => {
    complete = resolve;
  });
  return {
    defaultView,
    get,
    open: openDefaultSavedViewWhenListed(7, list, new AbortController().signal),
    finish: () => complete({ views: [defaultView], maxCount: 25, defaultView }),
  };
}

test('a late hydration list cannot erase or deactivate a newly saved view', async () => {
  const { dispatch, getState } = harness();
  const saved = resolved('new').view;
  jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    json: { result: saved },
  } as unknown as Awaited<ReturnType<typeof SupersetClient.post>>);
  const pending = pendingDefaultList();
  const opening = dispatch(pending.open);
  await dispatch(createSavedView(7, 'new', false));
  pending.finish();
  await opening;
  expect(pending.get).not.toHaveBeenCalled();
  expect(getState().dashboardSavedViews).toMatchObject({
    views: [saved],
    activeViewId: saved.id,
    openedWithDefault: false,
  });
});

test('a late hydration list cannot reopen a default deleted from the picker', async () => {
  const { dispatch, getState } = harness();
  const pending = pendingDefaultList();
  dispatch(savedViewsLoaded(7, [pending.defaultView], 25));
  jest
    .spyOn(SupersetClient, 'delete')
    .mockResolvedValue({} as Awaited<ReturnType<typeof SupersetClient.delete>>);
  const opening = dispatch(pending.open);
  await dispatch(deleteSavedView(7, pending.defaultView.id));
  pending.finish();
  await opening;
  expect(pending.get).not.toHaveBeenCalled();
  expect(getState().dashboardSavedViews?.activeViewId).toBeNull();
});

test('a concurrent picker read still allows the opening default', async () => {
  const { dispatch, getState } = harness();
  const pending = pendingDefaultList();
  const opening = dispatch(pending.open);
  dispatch(savedViewsLoaded(7, [pending.defaultView], 25));
  pending.finish();
  await opening;
  expect(getState().dashboardSavedViews?.activeViewId).toBe(
    pending.defaultView.id,
  );
});

test('a default listed after hydration never replaces a view picked meanwhile', async () => {
  const pick = deferred();
  const pending = pendingDefaultList();
  pending.get.mockReturnValueOnce(pick.promise);
  const { dispatch, getState } = harness();
  const opening = dispatch(pending.open);
  const picking = dispatch(applySavedView(7, 'picked'));
  pending.finish();
  await opening;
  pick.complete({ json: { result: resolved('picked') } });
  await picking;
  expect(getState().dashboardSavedViews?.activeViewId).toBe('picked');
});

test('saving, updating and reopening a BigInt selection preserves its digits and type', async () => {
  const value = BigInt('9007199254740993');
  const mask = `{"region":{"filterState":{"value":[${value}]}}}`;
  const view = `{"id":"first","name":"Large","data_mask":${mask}}`;
  const url = 'http://localhost/api/v1/dashboard/7/saved_views/';
  fetchMock.mockGlobal();
  SupersetClient.reset();
  SupersetClient.configure({ protocol: 'http:', host: 'localhost' }).init();
  fetchMock.post(url, `{"result":${view}}`);
  fetchMock.put(`${url}first`, `{"result":${view}}`);
  fetchMock.get(url, `{"result":[${view}],"max_count":25}`);
  fetchMock.get(
    `${url}first/resolved`,
    `{"result":{"view":${view},"data_mask":${mask},"skipped":[]}}`,
  );
  try {
    const { dispatch, getState } = harness(regionFilters);
    dispatch(updateDataMask('region', { filterState: { value: [value] } }));
    const saved = await dispatch(createSavedView(7, 'Large', false));
    await dispatch(updateSavedViewFilters(7, 'first'));
    const { views } = await fetchSavedViews(7);
    const applied = await fetchResolvedSavedView(7, 'first');
    for (const item of [
      saved,
      getState().dashboardSavedViews?.views[0],
      views[0],
      applied,
    ]) {
      expect(item?.data_mask.region.filterState?.value).toEqual([value]);
    }
    for (const method of ['POST', 'PUT']) {
      const [call] = fetchMock.callHistory.calls(
        method === 'POST' ? url : `${url}first`,
        { method },
      );
      expect(call.options.body).toContain(`"value":[${value}]`);
    }
  } finally {
    fetchMock.hardReset();
  }
});

test('deleting a view while it is being applied does not activate it', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
  jest
    .spyOn(SupersetClient, 'delete')
    .mockResolvedValue({} as Awaited<ReturnType<typeof SupersetClient.delete>>);
  const { dispatch, getState } = harness();
  dispatch(savedViewActivated(7, resolved('second')));
  const applying = dispatch(applySavedView(7, 'first'));
  await dispatch(deleteSavedView(7, 'first'));
  pending.complete({ json: { result: resolved('first') } });
  await applying;
  expect(getState().dashboardSavedViews?.activeViewId).toBe('second');
});

test('deleting another view keeps a pending apply going', async () => {
  const pending = deferred();
  jest.spyOn(SupersetClient, 'get').mockReturnValue(pending.promise);
  jest
    .spyOn(SupersetClient, 'delete')
    .mockResolvedValue({} as Awaited<ReturnType<typeof SupersetClient.delete>>);
  const { dispatch, getState } = harness();
  const applying = dispatch(applySavedView(7, 'first'));
  await dispatch(deleteSavedView(7, 'other'));
  pending.complete({ json: { result: resolved('first') } });
  await applying;
  expect(getState().dashboardSavedViews?.activeViewId).toBe('first');
});
