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
import { SupersetClient, type DataMask } from '@superset-ui/core';
import JSONbig from 'json-bigint';
import type { AnyAction } from 'redux';
import type { ThunkAction, ThunkDispatch } from 'redux-thunk';
import { removeDataMask, updateDataMask } from 'src/dataMask/actions';
import { logEvent } from 'src/logger/actions';
import {
  LOG_ACTIONS_DASHBOARD_VIEW_APPLIED,
  LOG_ACTIONS_DASHBOARD_VIEW_PARTIAL_APPLY,
} from 'src/logger/LogUtils';
import { areObjectsEqual } from 'src/reduxUtils';
import {
  releaseFilterKeyPublish,
  subscribeViewerFilterChange,
} from 'src/dashboard/util/sharedFilterStateHold';
import type { RootState } from '../types';
import type {
  ResolvedSavedView,
  SavedView,
  SavedViewApplySource,
} from '../components/nativeFilters/FilterBar/SavedViews/types';
import {
  getDataMaskForView,
  getNativeFilterSelections,
  hasChangesFromView,
} from '../components/nativeFilters/FilterBar/SavedViews/utils';
import {
  DEFAULT_VIEW_BANNER_DISMISSED,
  PARTIAL_APPLY_DISMISSED,
  SAVED_VIEW_ACTIVATED,
  SAVED_VIEW_APPLY_STARTED,
  SAVED_VIEW_REMOVED,
  SAVED_VIEW_UPSERTED,
  SAVED_VIEWS_LOADED,
  type SavedViewsAction,
} from '../reducers/savedViews';

type SavedViewsThunk<R = void> = ThunkAction<
  Promise<R>,
  RootState,
  unknown,
  AnyAction
>;

let nextApplyRequestId = 0;

const endpoint = (dashboardId: number, suffix = '') =>
  `/api/v1/dashboard/${dashboardId}/saved_views/${suffix}`;

export async function fetchSavedViews(
  dashboardId: number,
  signal?: AbortSignal,
): Promise<{ views: SavedView[]; maxCount: number }> {
  const { json } = await SupersetClient.get({
    parseMethod: 'json-bigint',
    endpoint: endpoint(dashboardId),
    signal,
  });
  return { views: json.result ?? [], maxCount: json.max_count };
}

/**
 * Resolve a view against the dashboard as it is now. `refresh` re-reads a
 * filter column once when a saved value is missing from its cached values;
 * only an explicit apply sets it, so the default view check on every load
 * never forces a datasource query.
 */
export async function fetchResolvedSavedView(
  dashboardId: number,
  viewId: string,
  { signal, refresh = false }: { signal?: AbortSignal; refresh?: boolean } = {},
): Promise<ResolvedSavedView> {
  const { json } = await SupersetClient.get({
    parseMethod: 'json-bigint',
    endpoint: endpoint(
      dashboardId,
      `${viewId}/resolved${refresh ? '?refresh=true' : ''}`,
    ),
    signal,
  });
  return json.result;
}

/**
 * Read the user's stored default without waiting for datasource validation.
 * Return the list too so the picker can reuse it during dashboard loading.
 */
export type SavedViewsList = {
  views: SavedView[];
  maxCount: number;
  defaultView: SavedView | null;
};

export async function fetchDefaultSavedView(
  dashboardId: number,
  signal?: AbortSignal,
): Promise<SavedViewsList> {
  const { views, maxCount } = await fetchSavedViews(dashboardId, signal);
  return {
    views,
    maxCount,
    defaultView: views.find(view => view.is_default) ?? null,
  };
}

export const savedViewsLoaded = (
  dashboardId: number,
  views: SavedView[],
  maxCount: number,
): SavedViewsAction => ({
  type: SAVED_VIEWS_LOADED,
  dashboardId,
  views,
  maxCount,
});

export const savedViewActivated = (
  dashboardId: number,
  resolved: ResolvedSavedView | null,
  openedWithDefault = false,
): SavedViewsAction => ({
  type: SAVED_VIEW_ACTIVATED,
  dashboardId,
  viewId: resolved?.view.id ?? null,
  selections: resolved?.data_mask ?? null,
  openedWithDefault,
  partialApply:
    resolved && resolved.skipped.length
      ? {
          viewId: resolved.view.id,
          viewName: resolved.view.name,
          skipped: resolved.skipped,
        }
      : null,
});

export const dismissDefaultViewBanner = (): SavedViewsAction => ({
  type: DEFAULT_VIEW_BANNER_DISMISSED,
});

export const dismissPartialApply = (): SavedViewsAction => ({
  type: PARTIAL_APPLY_DISMISSED,
});

/** Log that a view was applied, and which of its selections were skipped. */
export const logViewApplied =
  (
    dashboardId: number,
    resolved: ResolvedSavedView,
    applySource: SavedViewApplySource,
  ) =>
  (dispatch: ThunkDispatch<RootState, unknown, AnyAction>) => {
    // IDs and counts only: filter values never go into an event.
    const payload = {
      dashboard_id: dashboardId,
      view_id: resolved.view.id,
      apply_source: applySource,
    };
    dispatch(logEvent(LOG_ACTIONS_DASHBOARD_VIEW_APPLIED, payload));
    if (resolved.skipped.length) {
      dispatch(
        logEvent(LOG_ACTIONS_DASHBOARD_VIEW_PARTIAL_APPLY, {
          ...payload,
          skipped_count: resolved.skipped.length,
        }),
      );
    }
  };

/** Replace every native filter's applied selection, as a filter change. */
const applySelections =
  (selections: Record<string, DataMask>) =>
  (
    dispatch: ThunkDispatch<RootState, unknown, AnyAction>,
    getState: () => RootState,
  ) => {
    const masks = getDataMaskForView(
      getState().nativeFilters.filters,
      selections,
    );
    // A shared link's state must not be re-applied over the chosen view.
    releaseFilterKeyPublish();
    Object.entries(masks).forEach(([filterId, mask]) => {
      // Remove first: updateDataMask merges rather than replaces.
      dispatch(removeDataMask(filterId));
      dispatch(updateDataMask(filterId, mask));
    });
  };

export const applyDashboardDefault =
  (dashboardId: number): ThunkAction<void, RootState, unknown, AnyAction> =>
  dispatch => {
    nextApplyRequestId += 1;
    dispatch({
      type: SAVED_VIEW_APPLY_STARTED,
      dashboardId,
      requestId: nextApplyRequestId,
    });
    dispatch(applySelections({}));
    dispatch(savedViewActivated(dashboardId, null));
  };

export const loadSavedViews =
  (dashboardId: number): SavedViewsThunk =>
  async (dispatch, getState) => {
    const state = getState().dashboardSavedViews;
    if (state?.loaded && state.dashboardId === dashboardId) return;
    const { views, maxCount } = await fetchSavedViews(dashboardId);
    const current = getState().dashboardSavedViews;
    // A list requested before a save/delete must not erase that newer result.
    if (current?.dashboardId === dashboardId && current.views !== state?.views)
      return;
    if (getState().dashboardInfo.id === dashboardId) {
      if (
        current?.activeViewId &&
        !views.some(view => view.id === current.activeViewId)
      ) {
        dispatch(applyDashboardDefault(dashboardId));
      }
      dispatch(savedViewsLoaded(dashboardId, views, maxCount));
    }
  };

export const applySavedView =
  (dashboardId: number, viewId: string): SavedViewsThunk<ResolvedSavedView> =>
  async (dispatch, getState) => {
    nextApplyRequestId += 1;
    const requestId = nextApplyRequestId;
    dispatch({
      type: SAVED_VIEW_APPLY_STARTED,
      dashboardId,
      requestId,
      viewId,
    });
    const initialSelections = getNativeFilterSelections(
      getState().nativeFilters.filters,
      getState().dataMask,
    );
    const resolved = await fetchResolvedSavedView(dashboardId, viewId, {
      refresh: true,
    });
    // A slower request must not override a later choice or another dashboard.
    if (
      getState().dashboardInfo.id !== dashboardId ||
      getState().dashboardSavedViews?.applyRequestId !== requestId ||
      !areObjectsEqual(
        initialSelections,
        getNativeFilterSelections(
          getState().nativeFilters.filters,
          getState().dataMask,
        ),
      )
    )
      return resolved;
    dispatch(applySelections(resolved.data_mask));
    dispatch(savedViewActivated(dashboardId, resolved));
    dispatch(logViewApplied(dashboardId, resolved, 'picker'));
    return resolved;
  };

/** Validate the opening default without blocking hydration or replacing a later choice. */
export const checkDefaultSavedView =
  (dashboardId: number, viewId: string, signal: AbortSignal): SavedViewsThunk =>
  async (dispatch, getState) => {
    const initial = getState().dashboardSavedViews;
    const resolved = await fetchResolvedSavedView(dashboardId, viewId, {
      signal,
    });
    const state = getState();
    const current = state.dashboardSavedViews;
    if (
      signal.aborted ||
      state.dashboardInfo.id !== dashboardId ||
      current?.activeViewId !== viewId ||
      current.applyRequestId !== initial?.applyRequestId ||
      current.activeSelections !== initial?.activeSelections ||
      hasChangesFromView(
        state.nativeFilters.filters,
        state.dataMask,
        current.activeSelections,
      )
    )
      return;
    if (resolved.skipped.length) {
      dispatch(applySelections(resolved.data_mask));
      dispatch(
        savedViewActivated(dashboardId, resolved, current.openedWithDefault),
      );
      dispatch(
        logEvent(LOG_ACTIONS_DASHBOARD_VIEW_PARTIAL_APPLY, {
          dashboard_id: dashboardId,
          view_id: viewId,
          apply_source: 'default_on_load',
          skipped_count: resolved.skipped.length,
        }),
      );
    }
  };

/**
 * Show the dashboard with the user's default view. `applyFilters` is set when
 * the dashboard hydrated before the default was known, so its selections are
 * applied as a filter change; otherwise hydration already used them.
 */
export const openDefaultSavedView =
  (
    dashboardId: number,
    view: SavedView,
    signal: AbortSignal,
    applyFilters = false,
  ): SavedViewsThunk =>
  async dispatch => {
    const resolved: ResolvedSavedView = {
      view,
      data_mask: view.data_mask,
      skipped: [],
    };
    if (applyFilters) dispatch(applySelections(view.data_mask));
    dispatch(savedViewActivated(dashboardId, resolved, true));
    dispatch(logViewApplied(dashboardId, resolved, 'default_on_load'));
    await dispatch(checkDefaultSavedView(dashboardId, view.id, signal));
  };

/**
 * Called right after hydration when the views list is still loading: take in
 * the list once it arrives and open the default view, unless the viewer
 * changed a filter or picked a view in the meantime.
 */
export const openDefaultSavedViewWhenListed =
  (
    dashboardId: number,
    listRequest: Promise<SavedViewsList | null>,
    signal: AbortSignal,
  ): SavedViewsThunk =>
  async (dispatch, getState) => {
    const forDashboard = (state: RootState) =>
      state.dashboardSavedViews?.dashboardId === dashboardId
        ? state.dashboardSavedViews
        : null;
    const initial = forDashboard(getState());
    let viewerChangedFilters = false;
    const unsubscribe = subscribeViewerFilterChange(() => {
      viewerChangedFilters = true;
    });
    let list: SavedViewsList | null;
    try {
      list = await listRequest;
    } finally {
      unsubscribe();
    }
    const state = getState();
    if (!list || signal.aborted || state.dashboardInfo.id !== dashboardId)
      return;
    const current = forDashboard(state);
    // A write invalidates both the list and its default, even before the
    // picker finishes loading. A concurrent picker read alone does not.
    if (current?.mutationVersion !== initial?.mutationVersion) return;
    if (!current?.loaded) {
      dispatch(savedViewsLoaded(dashboardId, list.views, list.maxCount));
    }
    if (
      !list.defaultView ||
      viewerChangedFilters ||
      current?.applyRequestId !== initial?.applyRequestId
    )
      return;
    await dispatch(
      openDefaultSavedView(dashboardId, list.defaultView, signal, true),
    );
  };

// Write exact JSON numbers: quoting BigInts would turn numeric selections
// into strings that cannot match the column values during resolution.
const viewRequest = (payload: Record<string, unknown>) => ({
  body: JSONbig.stringify(payload),
  headers: { 'Content-Type': 'application/json' },
  parseMethod: 'json-bigint' as const,
});

const putView = async (
  dashboardId: number,
  viewId: string,
  payload: Record<string, unknown>,
): Promise<SavedView> => {
  const { json } = await SupersetClient.put({
    endpoint: endpoint(dashboardId, viewId),
    ...viewRequest(payload),
  });
  return json.result;
};

/** Save the applied filters as a new view and make it the current one. */
export const createSavedView =
  (
    dashboardId: number,
    name: string,
    isDefault: boolean,
  ): SavedViewsThunk<SavedView> =>
  async (dispatch, getState) => {
    const {
      nativeFilters,
      dataMask,
      dashboardSavedViews: initial,
    } = getState();
    const { json } = await SupersetClient.post({
      endpoint: endpoint(dashboardId),
      ...viewRequest({
        name,
        is_default: isDefault,
        data_mask: getNativeFilterSelections(nativeFilters.filters, dataMask),
      }),
    });
    const view: SavedView = json.result;
    if (getState().dashboardInfo.id !== dashboardId) return view;
    const current = getState().dashboardSavedViews;
    dispatch({ type: SAVED_VIEW_UPSERTED, dashboardId, view });
    // Saving records the captured filters, but a later picker choice wins.
    if (
      current?.activeViewId !== initial?.activeViewId ||
      current?.activeSelections !== initial?.activeSelections ||
      current?.applyRequestId !== initial?.applyRequestId
    )
      return view;
    dispatch({
      type: SAVED_VIEW_ACTIVATED,
      dashboardId,
      viewId: view.id,
      selections: view.data_mask,
    });
    return view;
  };

/** Replace a view's selections with the applied filters. */
export const updateSavedViewFilters =
  (dashboardId: number, viewId: string): SavedViewsThunk<SavedView> =>
  async (dispatch, getState) => {
    const { nativeFilters, dataMask } = getState();
    const view = await putView(dashboardId, viewId, {
      data_mask: getNativeFilterSelections(nativeFilters.filters, dataMask),
    });
    if (getState().dashboardInfo.id !== dashboardId) return view;
    dispatch({ type: SAVED_VIEW_UPSERTED, dashboardId, view });
    if (getState().dashboardSavedViews?.partialApply?.viewId === viewId) {
      dispatch(dismissPartialApply());
    }
    return view;
  };

export const renameSavedView =
  (dashboardId: number, viewId: string, name: string): SavedViewsThunk =>
  async (dispatch, getState) => {
    const view = await putView(dashboardId, viewId, { name });
    if (getState().dashboardInfo.id !== dashboardId) return;
    dispatch({ type: SAVED_VIEW_UPSERTED, dashboardId, view });
  };

export const setDefaultSavedView =
  (dashboardId: number, viewId: string, isDefault: boolean): SavedViewsThunk =>
  async (dispatch, getState) => {
    const view = await putView(dashboardId, viewId, { is_default: isDefault });
    if (getState().dashboardInfo.id !== dashboardId) return;
    dispatch({ type: SAVED_VIEW_UPSERTED, dashboardId, view });
  };

export const deleteSavedView =
  (dashboardId: number, viewId: string): SavedViewsThunk =>
  async (dispatch, getState) => {
    await SupersetClient.delete({ endpoint: endpoint(dashboardId, viewId) });
    if (getState().dashboardInfo.id !== dashboardId) return;
    if (getState().dashboardSavedViews?.activeViewId === viewId) {
      dispatch(applyDashboardDefault(dashboardId));
    }
    dispatch({ type: SAVED_VIEW_REMOVED, dashboardId, viewId });
  };
