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
import { useEffect, useMemo } from 'react';
import { useDispatch, useSelector } from 'react-redux';
import type { AnyAction } from 'redux';
import type { ThunkDispatch } from 'redux-thunk';
import {
  FeatureFlag,
  isFeatureEnabled,
  type DataMaskStateWithId,
  type Filters,
} from '@superset-ui/core';
import { findPermission } from 'src/utils/findPermission';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import { DASHBOARD_HEADER_ID } from 'src/dashboard/util/constants';
import { loadSavedViews } from 'src/dashboard/actions/savedViews';
import { initialSavedViewsState } from 'src/dashboard/reducers/savedViews';
import type { RootState } from 'src/dashboard/types';
import type { SavedView, SavedViewsState } from './types';
import { hasChangesFromView } from './utils';

export type SavedViewsDispatch = ThunkDispatch<RootState, unknown, AnyAction>;

/**
 * Saved views need a signed-in user who owns them, so they are hidden for
 * anonymous visitors and embedded (guest token) dashboards.
 */
export function useSavedViewsAvailable(): boolean {
  const user = useSelector((state: RootState) => state.user);
  return (
    isFeatureEnabled(FeatureFlag.DashboardSavedViews) &&
    user?.userId != null &&
    findPermission('can_read', 'DashboardSavedView', user.roles) &&
    findPermission('can_write', 'DashboardSavedView', user.roles) &&
    !isEmbedded()
  );
}

export type SavedViewsContext = SavedViewsState & {
  available: boolean;
  dashboardId: number;
  dashboardTitle: string;
  filters: Filters;
  dataMask: DataMaskStateWithId;
  activeView: SavedView | null;
  /** Whether the applied filters differ from the current view's. */
  isDirty: boolean;
  dispatch: SavedViewsDispatch;
};

export function useSavedViews(): SavedViewsContext {
  const dispatch = useDispatch<SavedViewsDispatch>();
  const available = useSavedViewsAvailable();
  const dashboardId = useSelector<RootState, number>(
    state => state.dashboardInfo.id,
  );
  const dashboardTitle = useSelector<RootState, string>(state =>
    String(
      state.dashboardLayout?.present?.[DASHBOARD_HEADER_ID]?.meta?.text ?? '',
    ),
  );
  const filters = useSelector<RootState, Filters>(
    state => state.nativeFilters.filters,
  );
  const dataMask = useSelector<RootState, DataMaskStateWithId>(
    state => state.dataMask,
  );
  const savedViews = useSelector<RootState, SavedViewsState>(
    state => state.dashboardSavedViews ?? initialSavedViewsState,
  );
  const onThisDashboard = savedViews.dashboardId === dashboardId;
  const state = onThisDashboard
    ? savedViews
    : { ...initialSavedViewsState, dashboardId };

  useEffect(() => {
    if (available && dashboardId) {
      dispatch(loadSavedViews(dashboardId)).catch(() => {
        // The picker still offers saving when the list cannot be loaded.
      });
    }
  }, [available, dashboardId, dispatch]);

  const activeView = useMemo(
    () => state.views.find(view => view.id === state.activeViewId) ?? null,
    [state.views, state.activeViewId],
  );
  const isDirty = useMemo(
    () =>
      available &&
      hasChangesFromView(
        filters,
        dataMask,
        activeView ? (state.activeSelections ?? activeView.data_mask) : null,
      ),
    [available, filters, dataMask, activeView, state.activeSelections],
  );

  return {
    ...state,
    available,
    dashboardId,
    dashboardTitle,
    filters,
    dataMask,
    activeView,
    isDirty,
    dispatch,
  };
}
