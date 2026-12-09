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
import { SupersetClient } from '@superset-ui/core';
import type { AnyAction } from 'redux';
import type { ThunkAction, ThunkDispatch } from 'redux-thunk';
import savedViewsReducer, {
  initialSavedViewsState,
} from '../reducers/savedViews';
import type { RootState } from '../types';
import {
  applySavedView,
  checkDefaultSavedView,
  savedViewActivated,
  applyDashboardDefault,
  loadSavedViews,
  createSavedView,
  updateSavedViewFilters,
  renameSavedView,
  setDefaultSavedView,
  deleteSavedView,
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

function harness() {
  let state = {
    dashboardInfo: { id: 7 },
    nativeFilters: { filters: {} },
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
