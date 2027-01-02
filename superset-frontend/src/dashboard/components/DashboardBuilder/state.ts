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
import { useSelector, useDispatch } from 'react-redux';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { isAutoSelectSingleValueEnabled } from 'src/filters/components/Select/autoSelect';
import { URL_PARAMS } from 'src/constants';
import { getUrlParam } from 'src/utils/urlUtils';
import { RootState } from 'src/dashboard/types';
import {
  isFeatureEnabled,
  FeatureFlag,
  Filter,
  Divider,
} from '@superset-ui/core';
import {
  useFilters,
  useNativeFiltersDataMask,
} from '../nativeFilters/FilterBar/state';
import {
  useChartCustomizationFromRedux,
  useSelectFiltersInScope,
} from '../nativeFilters/state';
import {
  isFilterHidden,
  useHiddenFiltersSummary,
} from '../nativeFilters/hiddenFilters';
import { toggleNativeFiltersBar } from '../../actions/dashboardState';

export interface UseNativeFiltersResult {
  showDashboard: boolean;
  missingInitialFilters: string[];
  dashboardFiltersOpen: boolean;
  toggleDashboardFiltersOpen: (visible?: boolean) => void;
  nativeFiltersEnabled: boolean;
  hasFilters: boolean;
  /** A viewer has nothing to see in the bar: every filter is hidden and none applies a value. */
  hideBarForViewer?: boolean;
}

export const useNativeFilters = (): UseNativeFiltersResult => {
  const dispatch = useDispatch();

  const [isInitialized, setIsInitialized] = useState(false);

  const showNativeFilters = useSelector<RootState, boolean>(
    () => getUrlParam(URL_PARAMS.showFilters) ?? true,
  );
  const canEdit = useSelector<RootState, boolean>(
    ({ dashboardInfo }) => dashboardInfo.dash_edit_perm,
  );
  const dashboardFiltersOpen = useSelector<RootState, boolean>(
    state => state.dashboardState.nativeFiltersBarOpen ?? false,
  );

  const filters = useFilters();
  const { isViewerView, hiddenTotalCount, hiddenInScopeCount } =
    useHiddenFiltersSummary();
  const filterValues = useMemo(
    () => Object.values(filters) as (Filter | Divider)[],
    [filters],
  );
  const [filtersInScope] = useSelectFiltersInScope(filterValues);
  const expandFilters = getUrlParam(URL_PARAMS.expandFilters);
  const hasNoViewerControls =
    isViewerView &&
    hiddenTotalCount > 0 &&
    Object.values(filters).filter(filter => !isFilterHidden(filter)).length ===
      0;
  const chartCustomizations = useChartCustomizationFromRedux();

  const nativeFiltersEnabled =
    showNativeFilters &&
    (canEdit ||
      (!canEdit &&
        (filterValues.length !== 0 || chartCustomizations.length !== 0)));

  const requiredFirstFilter = useMemo(
    () =>
      filterValues.filter(
        filter =>
          'requiredFirst' in filter &&
          filter.requiredFirst === true &&
          filter.filterType !== 'filter_time',
      ),
    [filterValues],
  );
  const dataMask = useNativeFiltersDataMask();
  const [autoSelectTimedOut, setAutoSelectTimedOut] = useState(false);
  const pendingAutoSelectFilters = useMemo(
    () =>
      filtersInScope.filter(
        filter =>
          isAutoSelectSingleValueEnabled(
            filter.filterType,
            filter.controlValues,
          ) &&
          dataMask[filter.id]?.filterState?.value === undefined &&
          (!dataMask[filter.id]?.filterState?.autoSelectEvaluated ||
            !!dataMask[filter.id]?.filterState?.autoSelectPending),
      ),
    [filtersInScope, dataMask],
  );
  const hasPendingAutoSelect = pendingAutoSelectFilters.length > 0;
  useEffect(() => {
    if (isInitialized || !hasPendingAutoSelect || autoSelectTimedOut)
      return undefined;
    // A failed or invisible option loader must not block charts indefinitely.
    const timer = setTimeout(() => setAutoSelectTimedOut(true), 30000);
    return () => clearTimeout(timer);
  }, [isInitialized, hasPendingAutoSelect, autoSelectTimedOut]);

  const missingInitialFilters = useMemo(
    () =>
      [
        ...requiredFirstFilter.filter(
          ({ id }) => dataMask[id]?.filterState?.value === undefined,
        ),
        ...(isInitialized || autoSelectTimedOut
          ? []
          : pendingAutoSelectFilters),
      ]
        .map(({ name }) => name)
        .filter((name): name is string => name !== undefined),
    [
      isInitialized,
      requiredFirstFilter,
      dataMask,
      autoSelectTimedOut,
      pendingAutoSelectFilters,
    ],
  );

  const showDashboard =
    isInitialized ||
    !nativeFiltersEnabled ||
    missingInitialFilters.length === 0;

  const toggleDashboardFiltersOpen = useCallback(
    (visible?: boolean) => {
      const newState = visible ?? !dashboardFiltersOpen;
      dispatch(toggleNativeFiltersBar(newState));
    },
    [dispatch, dashboardFiltersOpen],
  );

  useEffect(() => {
    if (
      (isFeatureEnabled(FeatureFlag.FilterBarClosedByDefault) &&
        expandFilters === null) ||
      expandFilters === false ||
      (hasNoViewerControls && chartCustomizations.length === 0) ||
      (filterValues.length === 0 &&
        chartCustomizations.length === 0 &&
        nativeFiltersEnabled)
    ) {
      dispatch(toggleNativeFiltersBar(false));
    } else {
      dispatch(toggleNativeFiltersBar(true));
    }
  }, [
    dispatch,
    filterValues.length,
    chartCustomizations.length,
    hasNoViewerControls,
    expandFilters,
    nativeFiltersEnabled,
  ]);

  useEffect(() => {
    if (showDashboard) {
      setIsInitialized(true);
    }
  }, [showDashboard]);

  return {
    showDashboard,
    missingInitialFilters,
    dashboardFiltersOpen,
    toggleDashboardFiltersOpen,
    nativeFiltersEnabled,
    hasFilters: filterValues.length > 0 || chartCustomizations.length > 0,
    hideBarForViewer:
      hasNoViewerControls &&
      chartCustomizations.length === 0 &&
      hiddenInScopeCount === 0,
  };
};
