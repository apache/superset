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
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSelector } from 'react-redux';
import { DataMaskStateWithId, Divider, Filter } from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { RootState } from 'src/dashboard/types';
import { COLLAPSE_DURATION_MS } from './FilterBar/HiddenFilters/AnimatedCollapse';
import { useFilters } from './FilterBar/state';
import { useSelectFiltersInScope } from './state';
import {
  dataMaskAppliesValue,
  isFilterHidden,
  isHiddenNativeFiltersEnabled,
} from './hiddenFilterUtils';

export { isFilterHidden, isHiddenNativeFiltersEnabled };

/** Help text shown wherever the hide control appears. */
export const getHiddenFilterHelpText = (): string =>
  t(
    "Viewers won't see this filter in the filter bar or be able to change it. It still applies to charts, and it appears in a chart's query (View query, SQL Lab). This isn't a security control; use row-level security to restrict data.",
  );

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
  /** Keep hidden filters in the list, e.g. while they animate out. */
  keepHidden = false,
): T[] => {
  const isViewerView = useIsViewerView();
  return useMemo(
    () =>
      isViewerView && !keepHidden && isHiddenNativeFiltersEnabled()
        ? filters.filter(filter => !isFilterHidden(filter))
        : filters,
    [filters, isViewerView, keepHidden],
  );
};

/**
 * Keeps hidden filters in the rendered list while the viewer preview is
 * switching on, so they can collapse before they leave. `hasToggled` is false
 * until the preview has been switched at least once, so a fresh load does not
 * animate anything.
 */
export const useHiddenFilterPresence = (isViewerView: boolean) => {
  const [keepHiddenRendered, setKeepHiddenRendered] = useState(!isViewerView);
  const [hasToggled, setHasToggled] = useState(false);
  const isFirstRun = useRef(true);
  useEffect(() => {
    if (isFirstRun.current) {
      isFirstRun.current = false;
      return undefined;
    }
    setHasToggled(true);
    if (!isViewerView) {
      setKeepHiddenRendered(true);
      return undefined;
    }
    const timer = setTimeout(
      () => setKeepHiddenRendered(false),
      COLLAPSE_DURATION_MS,
    );
    return () => clearTimeout(timer);
  }, [isViewerView]);
  return { keepHiddenRendered, hasToggled };
};

export type HiddenFiltersSummary = {
  /**
   * Hidden filters in the tabs currently in view that apply a value. This is
   * the only thing viewers learn about them.
   */
  hiddenInScopeCount: number;
  /** All hidden filters on the dashboard, applying a value or not. */
  hiddenTotalCount: number;
  /** Ids of the hidden filters that apply a value, whatever their tab. */
  hiddenAppliedIds: ReadonlySet<string>;
  canEdit: boolean;
  isViewerView: boolean;
};

export const useHiddenFiltersSummary = (): HiddenFiltersSummary => {
  const filters = useFilters();
  const dataMask = useSelector<RootState, DataMaskStateWithId>(
    state => state.dataMask,
  );
  const canEdit = useSelector<RootState, boolean>(({ dashboardInfo }) =>
    Boolean(dashboardInfo?.dash_edit_perm),
  );
  const isViewerView = useIsViewerView();
  const hiddenFilters = useMemo(
    () =>
      (Object.values(filters) as (Filter | Divider)[]).filter(isFilterHidden),
    [filters],
  );
  const [inScope] = useSelectFiltersInScope(hiddenFilters);
  return useMemo(() => {
    const hiddenAppliedIds = new Set(
      hiddenFilters
        .filter(filter => dataMaskAppliesValue(dataMask?.[filter.id]))
        .map(({ id }) => id),
    );
    return {
      hiddenInScopeCount: inScope.filter(({ id }) => hiddenAppliedIds.has(id))
        .length,
      hiddenTotalCount: hiddenFilters.length,
      hiddenAppliedIds,
      canEdit,
      isViewerView,
    };
  }, [hiddenFilters, inScope, dataMask, canEdit, isViewerView]);
};

/** Ids of hidden filters that viewers cannot see; empty for editors. */
export const useViewerLockedFilterIds = (): ReadonlySet<string> => {
  const filters = useFilters();
  const isViewerView = useIsViewerView();
  return useMemo(
    () =>
      new Set(
        isViewerView
          ? (Object.values(filters) as (Filter | Divider)[])
              .filter(isFilterHidden)
              .map(({ id }) => id)
          : [],
      ),
    [filters, isViewerView],
  );
};

/**
 * True when a viewer's chart is narrowed by at least one hidden filter that
 * applies a value. Uses the same count rule as the chart's filter badge.
 */
export const useChartHasHiddenFilters = (chartId: number): boolean => {
  const viewerLockedFilterIds = useViewerLockedFilterIds();
  const nativeFilters = useSelector<RootState, RootState['nativeFilters']>(
    state => state.nativeFilters,
  )?.filters;
  const dataMask = useSelector<RootState, DataMaskStateWithId>(
    state => state.dataMask,
  );
  return useMemo(
    () =>
      [...viewerLockedFilterIds].some(
        id =>
          nativeFilters?.[id]?.chartsInScope?.includes(chartId) &&
          dataMaskAppliesValue(dataMask?.[id]),
      ),
    [viewerLockedFilterIds, nativeFilters, dataMask, chartId],
  );
};
