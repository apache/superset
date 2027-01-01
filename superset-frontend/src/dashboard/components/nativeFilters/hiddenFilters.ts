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
import { useMemo } from 'react';
import { useSelector } from 'react-redux';
import {
  Divider,
  FeatureFlag,
  Filter,
  isFeatureEnabled,
  NativeFilterType,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { RootState } from 'src/dashboard/types';
import { useFilters } from './FilterBar/state';
import { useSelectFiltersInScope } from './state';

export const isHiddenNativeFiltersEnabled = (): boolean =>
  isFeatureEnabled(FeatureFlag.HiddenNativeFilters);

/** Help text shown wherever the hide control appears. */
export const getHiddenFilterHelpText = (): string =>
  t(
    "Viewers won't see or change this filter. It still applies to charts. This isn't a security control; use row-level security to restrict data.",
  );

/**
 * True when the feature flag is on and the filter is marked hidden. With the
 * flag off a stored `hidden` value is ignored.
 */
export const isFilterHidden = (filter: {
  type?: string;
  hidden?: boolean;
}): boolean =>
  isHiddenNativeFiltersEnabled() &&
  filter.type === NativeFilterType.NativeFilter &&
  filter.hidden === true;

/**
 * True when the current user should see the dashboard as a viewer does:
 * either they cannot edit it, or an editor turned on "View as viewer".
 */
export const useIsViewerView = (): boolean => {
  const canEdit = useSelector<RootState, boolean>(({ dashboardInfo }) =>
    Boolean(dashboardInfo?.dash_edit_perm),
  );
  const previewAsViewer = useSelector<RootState, boolean>(state =>
    Boolean(state.dashboardState?.previewAsViewer),
  );
  return !canEdit || previewAsViewer;
};

/** Removes hidden filters from a list when the user sees a viewer's view. */
export const useVisibleFilters = <T extends Filter | Divider>(
  filters: T[],
): T[] => {
  const isViewerView = useIsViewerView();
  return useMemo(
    () =>
      isViewerView && isHiddenNativeFiltersEnabled()
        ? filters.filter(filter => !isFilterHidden(filter))
        : filters,
    [filters, isViewerView],
  );
};

export type HiddenFiltersSummary = {
  /** Hidden filters that apply to the tabs currently in view. */
  hiddenInScopeCount: number;
  /** All hidden filters on the dashboard, regardless of tab scope. */
  hiddenTotalCount: number;
  canEdit: boolean;
  isViewerView: boolean;
};

export const useHiddenFiltersSummary = (): HiddenFiltersSummary => {
  const filters = useFilters();
  const canEdit = useSelector<RootState, boolean>(({ dashboardInfo }) =>
    Boolean(dashboardInfo?.dash_edit_perm),
  );
  const isViewerView = useIsViewerView();
  const nativeFilters = useMemo(
    () =>
      (Object.values(filters) as (Filter | Divider)[]).filter(isFilterHidden),
    [filters],
  );
  const [inScope] = useSelectFiltersInScope(nativeFilters);
  return {
    hiddenInScopeCount: inScope.length,
    hiddenTotalCount: nativeFilters.length,
    canEdit,
    isViewerView,
  };
};
