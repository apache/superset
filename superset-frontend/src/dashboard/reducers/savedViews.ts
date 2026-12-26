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
import { isEqual } from 'lodash-es';
import type { DataMask } from '@superset-ui/core';
import type {
  PartialApply,
  SavedView,
  SavedViewsState,
} from '../components/nativeFilters/FilterBar/SavedViews/types';

export const SAVED_VIEWS_LOADED = 'SAVED_VIEWS_LOADED';
export const SAVED_VIEW_UPSERTED = 'SAVED_VIEW_UPSERTED';
export const SAVED_VIEW_REMOVED = 'SAVED_VIEW_REMOVED';
export const SAVED_VIEW_ACTIVATED = 'SAVED_VIEW_ACTIVATED';
export const SAVED_VIEW_APPLY_STARTED = 'SAVED_VIEW_APPLY_STARTED';
export const DEFAULT_VIEW_BANNER_DISMISSED = 'DEFAULT_VIEW_BANNER_DISMISSED';
export const PARTIAL_APPLY_DISMISSED = 'PARTIAL_APPLY_DISMISSED';

export type SavedViewsAction =
  | {
      type: typeof SAVED_VIEW_APPLY_STARTED;
      dashboardId: number;
      requestId: number;
      /** The view being applied; absent for the dashboard default. */
      viewId?: string;
    }
  | {
      type: typeof SAVED_VIEWS_LOADED;
      dashboardId: number;
      views: SavedView[];
      maxCount: number;
    }
  | { type: typeof SAVED_VIEW_UPSERTED; dashboardId: number; view: SavedView }
  | { type: typeof SAVED_VIEW_REMOVED; dashboardId: number; viewId: string }
  | {
      type: typeof SAVED_VIEW_ACTIVATED;
      dashboardId: number;
      viewId: string | null;
      selections?: Record<string, DataMask> | null;
      openedWithDefault?: boolean;
      partialApply?: PartialApply | null;
    }
  | { type: typeof DEFAULT_VIEW_BANNER_DISMISSED }
  | { type: typeof PARTIAL_APPLY_DISMISSED };

export const initialSavedViewsState: SavedViewsState = {
  dashboardId: null,
  loaded: false,
  views: [],
  maxCount: 25,
  activeViewId: null,
  activeSelections: null,
  openedWithDefault: false,
  partialApply: null,
};

const sortViews = (views: SavedView[]) =>
  [...views].sort((a, b) =>
    a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }),
  );

/** Moving to another dashboard forgets the previous one's views. */
const forDashboard = (
  state: SavedViewsState,
  dashboardId: number,
): SavedViewsState =>
  state.dashboardId === dashboardId
    ? state
    : { ...initialSavedViewsState, dashboardId };

export default function savedViewsReducer(
  state: SavedViewsState = initialSavedViewsState,
  action: SavedViewsAction,
): SavedViewsState {
  switch (action.type) {
    case SAVED_VIEW_APPLY_STARTED:
      return {
        ...forDashboard(state, action.dashboardId),
        applyRequestId: action.requestId,
        applyViewId: action.viewId,
      };
    case SAVED_VIEWS_LOADED: {
      const current = forDashboard(state, action.dashboardId);
      const views = sortViews(action.views);
      return {
        ...current,
        loaded: true,
        views,
        maxCount: action.maxCount,
        ...(views.some(view => view.id === current.activeViewId)
          ? {}
          : { activeViewId: null, activeSelections: null }),
      };
    }
    case SAVED_VIEW_UPSERTED: {
      const current = forDashboard(state, action.dashboardId);
      const previous = current.views.find(view => view.id === action.view.id);
      const others = current.views
        .filter(view => view.id !== action.view.id)
        .map(view =>
          action.view.is_default && view.is_default
            ? { ...view, is_default: false }
            : view,
        );
      return {
        ...current,
        mutationVersion: (current.mutationVersion ?? 0) + 1,
        views: sortViews([...others, action.view]),
        // A rename or default change keeps the selections as they were
        // applied, which may omit values skipped on a partial apply.
        activeSelections:
          current.activeViewId === action.view.id &&
          !isEqual(previous?.data_mask, action.view.data_mask)
            ? action.view.data_mask
            : current.activeSelections,
      };
    }
    case SAVED_VIEW_REMOVED:
      if (state.dashboardId !== action.dashboardId) return state;
      return {
        ...state,
        // An apply still in flight for the removed view must not activate it.
        ...(state.applyViewId === action.viewId
          ? { applyRequestId: undefined, applyViewId: undefined }
          : {}),
        mutationVersion: (state.mutationVersion ?? 0) + 1,
        views: state.views.filter(view => view.id !== action.viewId),
        activeViewId:
          state.activeViewId === action.viewId ? null : state.activeViewId,
        activeSelections:
          state.activeViewId === action.viewId ? null : state.activeSelections,
        openedWithDefault:
          state.activeViewId === action.viewId
            ? false
            : state.openedWithDefault,
        partialApply:
          state.partialApply?.viewId === action.viewId
            ? null
            : state.partialApply,
      };
    case SAVED_VIEW_ACTIVATED:
      return {
        ...forDashboard(state, action.dashboardId),
        applyRequestId: undefined,
        applyViewId: undefined,
        activeViewId: action.viewId,
        activeSelections: action.viewId ? (action.selections ?? null) : null,
        openedWithDefault: action.openedWithDefault ?? false,
        partialApply: action.partialApply ?? null,
      };
    case DEFAULT_VIEW_BANNER_DISMISSED:
      return { ...state, openedWithDefault: false };
    case PARTIAL_APPLY_DISMISSED:
      return { ...state, partialApply: null };
    default:
      return state;
  }
}
