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
// ParentSize uses resize observer so the dashboard will update size
// when its container size changes, due to e.g., builder side panel opening
import {
  FC,
  FocusEvent as ReactFocusEvent,
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { useDispatch, useSelector, shallowEqual } from 'react-redux';
import type { AppDispatch } from 'src/views/store';
import { createSelector } from '@reduxjs/toolkit';
import { isEqual } from 'lodash-es';
import {
  FeatureFlag,
  isFeatureEnabled,
  ChartCustomizationConfiguration,
  ChartCustomizationType,
  LabelsColorMapSource,
  NativeFilterType,
  getLabelsColorMap,
} from '@superset-ui/core';
import { useParentSize } from '@visx/responsive';
import Tabs from '@superset-ui/core/components/Tabs';
import DashboardGrid from 'src/dashboard/containers/DashboardGrid';
import {
  DashboardInfo,
  DashboardLayout,
  LayoutItem,
  RootState,
} from 'src/dashboard/types';
import {
  DASHBOARD_GRID_ID,
  DASHBOARD_ROOT_DEPTH,
} from 'src/dashboard/util/constants';
import findTabIndexByComponentId from 'src/dashboard/util/findTabIndexByComponentId';
import { setInScopeStatusOfFilters } from 'src/dashboard/actions/nativeFilters';
import { setInScopeStatusOfCustomizations } from 'src/dashboard/actions/chartCustomizationActions';
import { useChartIds } from 'src/dashboard/util/charts/useChartIds';
import {
  applyDashboardLabelsColorOnLoad,
  updateDashboardLabelsColor,
  canSyncDashboardColors,
  resumeDeferredColorRetry,
  persistDashboardLabelsColor,
  ensureSyncedSharedLabelsColors,
  ensureSyncedLabelsColorMap,
} from 'src/dashboard/actions/dashboardState';
import { getColorNamespace, resetColors } from 'src/utils/colorScheme';
import { calculateScopes } from 'src/dashboard/util/calculateScopes';
import { createChartLayoutItemMap } from 'src/dashboard/util/getChartIdsInFilterScope';
import {
  isLegacyChartCustomizationFormat,
  migrateChartCustomization,
} from 'src/dashboard/util/migrateChartCustomization';
import { NATIVE_FILTER_DIVIDER_PREFIX } from '../nativeFilters/FiltersConfigModal/utils';
import { selectFilterConfiguration } from '../nativeFilters/state';
import { getRootLevelTabsComponent } from './utils';

type DashboardContainerProps = {
  topLevelTabs?: LayoutItem;
};

interface ScopeData {
  chartsInScope: number[];
  tabsInScope: string[];
}

interface FilterScopeData extends ScopeData {
  filterId: string;
}

interface CustomizationScopeData extends ScopeData {
  customizationId: string;
}

function normalizeChartCustomizationsForScopeCalculation(
  chartCustomizations: ChartCustomizationConfiguration,
  chartIds: number[],
): ChartCustomizationConfiguration {
  const truthyCustomizations = chartCustomizations.filter(Boolean);

  if (!truthyCustomizations.some(isLegacyChartCustomizationFormat)) {
    return truthyCustomizations;
  }

  return truthyCustomizations.map(item => {
    if (!isLegacyChartCustomizationFormat(item)) {
      return item;
    }

    const migratedCustomization = migrateChartCustomization(item);

    if (!item.chartId) {
      return migratedCustomization;
    }

    return {
      ...migratedCustomization,
      // Legacy items could target a single chart without an explicit scope.
      // Preserve that targeting before calculateScopes recomputes chartsInScope.
      scope: {
        ...migratedCustomization.scope,
        excluded: chartIds.filter(chartId => chartId !== item.chartId),
      },
    };
  });
}

export const renderedChartIdsSelector: (state: RootState) => number[] =
  createSelector([(state: RootState) => state.charts], charts =>
    Object.values(charts)
      .filter(chart => chart.chartStatus === 'rendered')
      .map(chart => chart.id),
  );

const useRenderedChartIds = () => {
  const renderedChartIds = useSelector<RootState, number[]>(
    renderedChartIdsSelector,
    shallowEqual,
  );
  return renderedChartIds;
};

const isFilterValueSet = (value: unknown): boolean =>
  value !== undefined &&
  value !== null &&
  !(Array.isArray(value) && value.length === 0);

/**
 * True when a native filter (including a default value) or a cross-filter
 * has a value, or applies filters without one (unmatched URL filters, an
 * empty Select with the empty-filter option), i.e. rendered charts may not
 * show every label.
 */
export const hasActiveFiltersSelector = (state: RootState): boolean =>
  Object.values(state.dataMask ?? {}).some(
    mask =>
      isFilterValueSet(mask?.filterState?.value) ||
      Boolean(mask?.extraFormData?.filters?.length) ||
      Boolean(mask?.extraFormData?.adhoc_filters?.length),
  );

const TOP_OF_PAGE_RANGE = 220;

const DashboardContainer: FC<DashboardContainerProps> = ({ topLevelTabs }) => {
  const dispatch = useDispatch<AppDispatch>();

  const dashboardLayout = useSelector<RootState, DashboardLayout>(
    state => state.dashboardLayout.present,
  );
  const dashboardInfo = useSelector<RootState, DashboardInfo>(
    state => state.dashboardInfo,
  );
  const filterItems = useSelector(selectFilterConfiguration);
  const nativeFilters = useSelector<
    RootState,
    RootState['nativeFilters']['filters']
  >(state => state.nativeFilters.filters);
  const chartCustomizations = useSelector<
    RootState,
    ChartCustomizationConfiguration
  >(
    state => state.dashboardInfo?.metadata?.chart_customization_config || [],
    shallowEqual,
  );
  const directPathToChild = useSelector<RootState, string[]>(
    state => state.dashboardState.directPathToChild,
  );
  const activeTabs = useSelector(
    (state: RootState) => state.dashboardState.activeTabs,
  );
  const chartIds = useChartIds();

  const renderedChartIds = useRenderedChartIds();
  const hasActiveFilters = useSelector<RootState, boolean>(
    hasActiveFiltersSelector,
  );

  const [colorInitializedDashboardId, setColorInitializedDashboardId] =
    useState<number | null>(null);
  const isSnapshot = useSelector((state: RootState) =>
    Boolean(state.dashboardState.versionPreview),
  );
  const dashboardLabelsColorInitiated =
    !isSnapshot && colorInitializedDashboardId === dashboardInfo?.id;
  const prevRenderedChartIds = useRef<number[]>([]);
  const prevTabIndexRef = useRef<number>();
  const prevFilterScopesRef = useRef<FilterScopeData[]>([]);
  const prevCustomizationScopesRef = useRef<CustomizationScopeData[]>([]);
  const tabIndex = useMemo(() => {
    const nextTabIndex = findTabIndexByComponentId({
      currentComponent: getRootLevelTabsComponent(dashboardLayout),
      directPathToChild,
    });

    if (nextTabIndex === -1) {
      const activeTabIndex = topLevelTabs?.children.findIndex(tabId =>
        activeTabs?.includes(tabId),
      );
      if (activeTabIndex !== undefined && activeTabIndex !== -1) {
        return activeTabIndex;
      }
      return prevTabIndexRef.current ?? 0;
    }
    prevTabIndexRef.current = nextTabIndex;
    return nextTabIndex;
  }, [dashboardLayout, directPathToChild, activeTabs, topLevelTabs]);
  // when all charts have rendered, enforce fresh shared labels
  const shouldForceFreshSharedLabelsColors =
    dashboardLabelsColorInitiated &&
    renderedChartIds.length > 0 &&
    chartIds.length === renderedChartIds.length &&
    prevRenderedChartIds.current.length < renderedChartIds.length;

  const canSyncColors = useSelector(canSyncDashboardColors);
  useEffect(() => {
    if (canSyncColors) dispatch(resumeDeferredColorRetry());
  }, [canSyncColors, dispatch]);

  // Surface policy refusals while the editor can still act. A refusal
  // leaves the pending flag set, so it cannot schedule its own retry.
  const pendingPolicyColors = useSelector((state: RootState) =>
    Boolean(
      state.dashboardInfo.dash_edit_perm &&
      state.dashboardInfo.metadata?.auto_refresh_policy != null &&
      (state.dashboardState.labelsColorMapMustSync ||
        state.dashboardState.sharedLabelsColorsMustSync),
    ),
  );
  useEffect(() => {
    if (
      !canSyncColors ||
      !pendingPolicyColors ||
      !isFeatureEnabled(FeatureFlag.AutoRefreshPolicy)
    )
      return undefined;
    const timer = setTimeout(() => {
      dispatch(persistDashboardLabelsColor());
    }, 1000);
    return () => clearTimeout(timer);
  }, [canSyncColors, dashboardInfo.id, dispatch, pendingPolicyColors]);

  const onBeforeUnload = useCallback(() => {
    dispatch(persistDashboardLabelsColor());
    resetColors(getColorNamespace(dashboardInfo?.metadata?.color_namespace));
    prevRenderedChartIds.current = [];
  }, [dashboardInfo?.metadata?.color_namespace, dispatch]);

  const chartLayoutItemMap = useMemo(
    () => createChartLayoutItemMap(Object.values(dashboardLayout)),
    [dashboardLayout],
  );

  useEffect(() => {
    if (filterItems.length === 0) {
      return;
    }

    const scopes = calculateScopes(
      filterItems,
      chartIds,
      chartLayoutItemMap,
      item =>
        item.id.startsWith(NATIVE_FILTER_DIVIDER_PREFIX) ||
        item.type === NativeFilterType.Divider,
    ).map(scope => ({
      filterId: scope.id,
      chartsInScope: scope.chartsInScope,
      tabsInScope: scope.tabsInScope,
    }));

    // Hydration can replace the store's scopes after the last calculation.
    // The reducer keeps the last scope per filter id.
    const latestScopes = new Map(
      scopes.map(scope => [scope.filterId, scope] as const),
    );
    const storeIsStale = Array.from(latestScopes.values()).some(scope => {
      const stored = nativeFilters[scope.filterId];
      return (
        stored &&
        stored.type !== ChartCustomizationType.ChartCustomization &&
        stored.type !== ChartCustomizationType.Divider &&
        (!isEqual(stored.chartsInScope, scope.chartsInScope) ||
          !isEqual(stored.tabsInScope, scope.tabsInScope))
      );
    });

    if (storeIsStale || !isEqual(scopes, prevFilterScopesRef.current)) {
      prevFilterScopesRef.current = scopes;
      dispatch(setInScopeStatusOfFilters(scopes));
    }
  }, [chartIds, filterItems, nativeFilters, chartLayoutItemMap, dispatch]);

  useEffect(() => {
    if (chartCustomizations.length === 0) {
      return;
    }

    const normalizedCustomizations =
      normalizeChartCustomizationsForScopeCalculation(
        chartCustomizations,
        chartIds,
      );

    const scopes = calculateScopes(
      normalizedCustomizations,
      chartIds,
      chartLayoutItemMap,
      item => item.type === ChartCustomizationType.Divider,
    ).map(scope => ({
      customizationId: scope.id,
      chartsInScope: scope.chartsInScope,
      tabsInScope: scope.tabsInScope,
    }));

    const latestScopes = new Map(
      scopes.map(scope => [scope.customizationId, scope] as const),
    );
    const storeIsStale = Array.from(latestScopes.values()).some(scope => {
      const stored = nativeFilters[scope.customizationId];
      return (
        (stored?.type === ChartCustomizationType.ChartCustomization ||
          stored?.type === ChartCustomizationType.Divider) &&
        (!isEqual(stored.chartsInScope, scope.chartsInScope) ||
          !isEqual(stored.tabsInScope, scope.tabsInScope))
      );
    });

    if (storeIsStale || !isEqual(scopes, prevCustomizationScopesRef.current)) {
      prevCustomizationScopesRef.current = scopes;
      dispatch(setInScopeStatusOfCustomizations(scopes));
    }
  }, [
    chartIds,
    chartCustomizations,
    nativeFilters,
    chartLayoutItemMap,
    dispatch,
  ]);

  const childIds: string[] = useMemo(
    () => (topLevelTabs ? topLevelTabs.children : [DASHBOARD_GRID_ID]),
    [topLevelTabs],
  );
  const min = Math.min(tabIndex, childIds.length - 1);
  const activeKey = min === 0 ? DASHBOARD_GRID_ID : min.toString();

  useEffect(() => {
    if (shouldForceFreshSharedLabelsColors) {
      // all available charts have rendered, enforce freshest shared label colors
      dispatch(ensureSyncedSharedLabelsColors(dashboardInfo.metadata, true));
    }
  }, [dashboardInfo.metadata, dispatch, shouldForceFreshSharedLabelsColors]);

  useEffect(() => {
    // verify freshness of color map
    // when charts render to catch new labels
    const numRenderedCharts = renderedChartIds.length;

    if (
      dashboardLabelsColorInitiated &&
      numRenderedCharts > 0 &&
      prevRenderedChartIds.current.length < numRenderedCharts
    ) {
      const newRenderedChartIds = renderedChartIds.filter(
        id => !prevRenderedChartIds.current.includes(id),
      );
      prevRenderedChartIds.current = renderedChartIds;
      dispatch(updateDashboardLabelsColor(newRenderedChartIds));
      // new data may have appeared in the map (data changes)
      // or new slices may have appeared while changing tabs.
      // once all charts have rendered, drop labels no chart renders anymore,
      // unless a filter is applied: filtered-out labels are still in use
      dispatch(
        ensureSyncedLabelsColorMap(
          dashboardInfo.metadata,
          shouldForceFreshSharedLabelsColors && !hasActiveFilters,
        ),
      );

      if (!shouldForceFreshSharedLabelsColors) {
        dispatch(ensureSyncedSharedLabelsColors(dashboardInfo.metadata));
      }
    }
  }, [
    renderedChartIds,
    dispatch,
    dashboardLabelsColorInitiated,
    dashboardInfo.metadata,
    shouldForceFreshSharedLabelsColors,
    hasActiveFilters,
  ]);

  useEffect(() => {
    const labelsColorMap = getLabelsColorMap();
    labelsColorMap.source = LabelsColorMapSource.Dashboard;

    if (isSnapshot) {
      setColorInitializedDashboardId(null);
      return () =>
        resetColors(getColorNamespace(dashboardInfo.metadata?.color_namespace));
    }
    if (dashboardInfo?.id && !dashboardLabelsColorInitiated) {
      dispatch(applyDashboardLabelsColorOnLoad(dashboardInfo.metadata));
      // apply labels color as dictated by stored metadata (if any)
      setColorInitializedDashboardId(dashboardInfo.id);
    }

    return () => {
      onBeforeUnload();
    };

    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardInfo?.id, dispatch, isSnapshot]);

  useEffect(() => {
    window.addEventListener('beforeunload', onBeforeUnload);

    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload);
    };
  }, [onBeforeUnload]);

  const renderTabBar = useCallback(() => <></>, []);
  const handleFocus = useCallback((e: ReactFocusEvent<HTMLElement>) => {
    if (
      // prevent scrolling when tabbing to the tab pane
      e.target.classList.contains('ant-tabs-content') &&
      window.scrollY < TOP_OF_PAGE_RANGE
    ) {
      // prevent window from jumping down when tabbing
      // if already at the top of the page
      // to help with accessibility when using keyboard navigation
      window.scrollTo(window.scrollX, 0);
    }
  }, []);

  const renderParentSizeChildren = useCallback(
    ({ width }: { width: number }) => {
      const tabItems = childIds.map((id, index) => ({
        key: index === 0 ? DASHBOARD_GRID_ID : index.toString(),
        label: null,
        children: (
          <DashboardGrid
            gridComponent={dashboardLayout[id]}
            depth={DASHBOARD_ROOT_DEPTH + 1}
            width={width}
            isComponentVisible={index === tabIndex}
          />
        ),
      }));

      return (
        <Tabs
          id={DASHBOARD_GRID_ID}
          activeKey={activeKey}
          renderTabBar={renderTabBar}
          animated={false}
          allowOverflow
          fullHeight
          onFocus={handleFocus}
          items={tabItems}
          tabBarStyle={{ paddingLeft: 0 }}
        />
      );
    },
    [activeKey, childIds, dashboardLayout, handleFocus, renderTabBar, tabIndex],
  );

  // Hook form, not <ParentSize>: @visx 4.0.0's component clips content taller
  // than the viewport, which breaks dashboard page scrolling.
  const { parentRef, width } = useParentSize();

  return (
    <div className="grid-container" data-test="grid-container" ref={parentRef}>
      {/* Defer the grid until hydration and color initialization complete,
          before cached charts consume their color scales on first render. */}
      {dashboardLabelsColorInitiated && renderParentSizeChildren({ width })}
    </div>
  );
};

export default memo(DashboardContainer);
