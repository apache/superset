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
import type { SavedView } from '../components/nativeFilters/FilterBar/SavedViews/types';
import savedViewsReducer, {
  initialSavedViewsState,
  SAVED_VIEW_ACTIVATED,
  SAVED_VIEW_REMOVED,
  SAVED_VIEW_UPSERTED,
  SAVED_VIEWS_LOADED,
} from './savedViews';

const view = (id: string, name: string, isDefault = false): SavedView => ({
  id,
  name,
  is_default: isDefault,
  data_mask: {},
  filter_names: {},
  changed_on: null,
});

const loaded = savedViewsReducer(initialSavedViewsState, {
  type: SAVED_VIEWS_LOADED,
  dashboardId: 1,
  views: [view('b', 'beta', true), view('a', 'Alpha')],
  maxCount: 25,
});

test('views are kept sorted by name', () => {
  expect(loaded.views.map(item => item.name)).toEqual(['Alpha', 'beta']);
  expect(loaded.loaded).toBe(true);
});

test('a new default view unsets the previous one', () => {
  const state = savedViewsReducer(loaded, {
    type: SAVED_VIEW_UPSERTED,
    dashboardId: 1,
    view: view('c', 'Gamma', true),
  });
  expect(
    state.views.filter(item => item.is_default).map(item => item.id),
  ).toEqual(['c']);
});

test('removing the active view returns to the dashboard default', () => {
  const active = savedViewsReducer(loaded, {
    type: SAVED_VIEW_ACTIVATED,
    dashboardId: 1,
    viewId: 'a',
    openedWithDefault: true,
  });
  expect(active.activeViewId).toBe('a');
  const removed = savedViewsReducer(active, {
    type: SAVED_VIEW_REMOVED,
    dashboardId: 1,
    viewId: 'a',
  });
  expect(removed.activeViewId).toBeNull();
  expect(removed.openedWithDefault).toBe(false);
  expect(removed.views.map(item => item.id)).toEqual(['b']);
});

test('removing the active view clears its applied selections', () => {
  const selections = { NATIVE_FILTER_1: { filterState: { value: ['EMEA'] } } };
  const active = savedViewsReducer(loaded, {
    type: SAVED_VIEW_ACTIVATED,
    dashboardId: 1,
    viewId: 'a',
    selections,
  });
  expect(active.activeSelections).toEqual(selections);
  const removedOther = savedViewsReducer(active, {
    type: SAVED_VIEW_REMOVED,
    dashboardId: 1,
    viewId: 'b',
  });
  expect(removedOther.activeSelections).toEqual(selections);
  const removed = savedViewsReducer(active, {
    type: SAVED_VIEW_REMOVED,
    dashboardId: 1,
    viewId: 'a',
  });
  expect(removed.activeSelections).toBeNull();
});

test('another dashboard starts from a clean state', () => {
  const active = savedViewsReducer(loaded, {
    type: SAVED_VIEW_ACTIVATED,
    dashboardId: 1,
    viewId: 'a',
  });
  const other = savedViewsReducer(active, {
    type: SAVED_VIEWS_LOADED,
    dashboardId: 2,
    views: [],
    maxCount: 25,
  });
  expect(other).toEqual({
    ...initialSavedViewsState,
    dashboardId: 2,
    loaded: true,
  });
});

test('saving before a new dashboard list loads does not retain the previous dashboard views', () => {
  const state = savedViewsReducer(loaded, {
    type: SAVED_VIEW_UPSERTED,
    dashboardId: 2,
    view: view('c', 'New'),
  });
  expect(state.dashboardId).toBe(2);
  expect(state.views.map(item => item.id)).toEqual(['c']);
});

test('renaming the active view keeps the selections that were applied', () => {
  const stored = {
    ...view('a', 'Alpha'),
    data_mask: {
      region: { filterState: { value: ['East', 'Atlantis'] } },
    },
  };
  const applied = { region: { filterState: { value: ['East'] } } };
  const active = savedViewsReducer(
    savedViewsReducer(loaded, {
      type: SAVED_VIEW_UPSERTED,
      dashboardId: 1,
      view: stored,
    }),
    {
      type: SAVED_VIEW_ACTIVATED,
      dashboardId: 1,
      viewId: 'a',
      selections: applied,
    },
  );
  const renamed = savedViewsReducer(active, {
    type: SAVED_VIEW_UPSERTED,
    dashboardId: 1,
    view: { ...stored, name: 'Renamed', is_default: true },
  });
  expect(renamed.activeSelections).toBe(applied);
  const updated = savedViewsReducer(renamed, {
    type: SAVED_VIEW_UPSERTED,
    dashboardId: 1,
    view: { ...stored, data_mask: applied },
  });
  expect(updated.activeSelections).toEqual(applied);
});
