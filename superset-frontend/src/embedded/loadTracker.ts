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

import { NativeFilterType } from '@superset-ui/core';
import type {
  ActiveTabs,
  Chart,
  DashboardLayout,
  LayoutItem,
  RootState,
} from 'src/dashboard/types';
import {
  CHART_TYPE,
  TAB_TYPE,
  TABS_TYPE,
} from 'src/dashboard/util/componentTypes';

/**
 * loading: still waiting on the dashboard, its native filters or its charts;
 * partial: done with failures; ready: all loaded; failed: the dashboard
 * itself could not load (e.g. a guest token without access), or a filter it
 * waits on before rendering failed.
 */
export type DashboardLoadStatus = 'loading' | 'ready' | 'partial' | 'failed';

/** Sent by observeDashboardLoad and returned by getDashboardLoadState. */
export interface DashboardLoadState {
  status: DashboardLoadStatus;
  totalCharts: number;
  loadedCharts: number;
  failedCharts: number;
}

/** Sent by observeChartFailure, once per failed chart. */
export interface ChartFailure {
  chartId: number;
  chartName: string;
  errorMessage: string;
}

/** The parts of the Redux store the tracker reads to determine the dashboard's load state. */
export type LoadTrackerInput = Pick<
  RootState,
  | 'charts'
  | 'dashboardLayout'
  | 'dashboardState'
  | 'dashboardInfo'
  | 'sliceEntities'
  | 'nativeFilters'
  | 'dataMask'
> & {
  /** Set when the dashboard itself failed to load; that is not in the store. */
  dashboardLoadFailed?: boolean;
  /**
   * Set when the filter bar is turned off (`show_filters=false`, e.g. the
   * SDK's `filters: { visible: false }`). The filter bar is what applies a
   * filter's value, so without it no value will ever be applied.
   */
  filterBarHidden?: boolean;
  /** Ids of native filters whose own query failed, so they cannot apply a value. */
  failedNativeFilterIds?: ReadonlySet<string>;
};

/** What the tracker remembers between store updates. */
export interface TrackerState {
  lastStatus: DashboardLoadStatus;
  /** Chart id -> start time of the failed query already reported for it. */
  reportedFailures: Map<number, number>;
}

type ChartGroup = 'loaded' | 'failed' | 'waiting';

// `success` (data arrived) counts as loaded, not only `rendered`: with
// DASHBOARD_VIRTUALIZATION (on by default, also when embedded) charts below
// the viewport fetch their data but are not drawn until scrolled into view,
// so waiting for `rendered` would hold the dashboard at 'loading'. If drawing
// then fails, the chart turns `failed` and the status moves to 'partial'.
// `stopped` means the query was cancelled, which is finished but not an error.
const LOADED_STATUSES = ['success', 'rendered', 'stopped'];

/**
 * Sorts a chart into one of three groups: loaded, failed or waiting.
 */
function getChartGroup(chart: Chart | undefined): ChartGroup {
  const status = chart?.chartStatus;
  if (status === 'failed') return 'failed';
  if (status && LOADED_STATUSES.includes(status)) return 'loaded';
  return 'waiting';
}

/** Returns true if the item sits inside a tab that is not open. */
function isInClosedTab(
  item: LayoutItem,
  layout: DashboardLayout,
  openTabs: Set<string>,
): boolean {
  // items `parents` field lists everything the chart sits inside (e.g. ROOT_ID, TABS-1,
  // TAB-A, ROW-1). The chart is considered hidden if any of them is a closed tab.
  return (item.parents ?? []).some(parentId => {
    const isTab = layout[parentId]?.type === TAB_TYPE;
    return isTab && !openTabs.has(parentId);
  });
}

/** Returns the ids of the charts in the open tab(s), each id once.
 *  This function returns charts the user can see, not all charts in the layout.
 */
export function getVisibleChartIds(
  layout: DashboardLayout,
  activeTabs: ActiveTabs,
): number[] {
  const openTabs = new Set(activeTabs);
  const chartIds = new Set<number>();

  // Go through the layout and find all charts that are not inside a closed tab.
  Object.values(layout).forEach(item => {
    const chartId = item?.meta?.chartId;
    if (item?.type !== CHART_TYPE || !chartId) return;

    // If the chart is not inside a closed tab, add it to the set of visible charts.
    if (!isInClosedTab(item, layout, openTabs)) {
      chartIds.add(chartId);
    }
  });

  // Return the chart ids of the visible charts
  return Array.from(chartIds);
}

/**
 * The open tabs. `activeTabs` is filled in by each Tabs component as it
 * mounts, and not at all for a tab bar that is hidden (`hideTab`, report
 * mode). For each tab bar with no open tab in `activeTabs`, use the tab the
 * dashboard shows: the one on the deep-link path, else the first.
 */
function getOpenTabs(state: LoadTrackerInput): string[] {
  const layout = state.dashboardLayout?.present ?? {};
  const activeTabs = state.dashboardState?.activeTabs ?? [];
  const active = new Set(activeTabs);
  const onPath = new Set(state.dashboardState?.directPathToChild ?? []);
  const fallbacks = Object.values(layout).flatMap(item => {
    const tabIds = item?.type === TABS_TYPE ? (item.children ?? []) : [];
    if (!tabIds.length || tabIds.some(id => active.has(id))) return [];
    return [tabIds.find(id => onPath.has(id)) ?? tabIds[0]];
  });
  return [...activeTabs, ...fallbacks];
}

/**
 * Reads the layout and open tabs from the store and returns the visible chart
 * ids. Charts with no entry in `state.charts` are left out: the layout and the
 * chart entries arrive together when the dashboard loads, so a layout chart
 * without an entry will never load and would keep the dashboard at 'loading'
 * forever.
 */
function getVisibleCharts(state: LoadTrackerInput): number[] {
  const layout = state.dashboardLayout?.present ?? {};
  return getVisibleChartIds(layout, getOpenTabs(state)).filter(
    chartId => state.charts?.[chartId] !== undefined,
  );
}

/**
 * Whether a native filter's value is a real selection. `[]` and the
 * `[null, null]` cleared range are empty; `[null]` (a selected NULL) and
 * `[null, 5]` (an open-ended range) are values. Narrower than the dataMask
 * reducer's check, which also treats `[null]` as empty.
 */
function hasFilterValue(value: unknown): boolean {
  return (
    value !== undefined &&
    value !== null &&
    !(
      Array.isArray(value) &&
      (value.length === 0 ||
        (value.length === 2 && value.every(v => v === null)))
    )
  );
}

/**
 * Returns true while a native filter has a value (e.g. its default) that has
 * not been turned into a query filter yet. The filter bar applies it once the
 * filter has loaded, which makes the charts query again, so the charts'
 * first results would be unfiltered.
 *
 * A filter that can never apply its value counts as settled, so it does not
 * hold the dashboard at 'loading' forever: every filter when the filter bar
 * is turned off, and a filter whose own query failed (the filter bar shows
 * its error instead of the control).
 */
function hasPendingNativeFilters(state: LoadTrackerInput): boolean {
  if (state.filterBarHidden) return false;
  // A filter scoped only to charts that are not visible (e.g. in a closed
  // tab) is not loaded by the filter bar until it comes into scope, and it
  // cannot change the visible charts, so it is not waited for. Until
  // `chartsInScope` is computed after the first render, wait on every filter.
  const visibleChartIds = new Set(getVisibleCharts(state));
  return Object.values(state.nativeFilters?.filters ?? {}).some(filter => {
    if (filter?.type !== NativeFilterType.NativeFilter) return false;
    if (state.failedNativeFilterIds?.has(filter.id)) return false;
    if (
      Array.isArray(filter.chartsInScope) &&
      !filter.chartsInScope.some(chartId => visibleChartIds.has(chartId))
    ) {
      return false;
    }
    const mask = state.dataMask?.[filter.id];
    // defaultToFirstItem has no value until its options query picks one
    // (null if there are no options).
    if (
      filter.controlValues?.defaultToFirstItem &&
      mask?.filterState?.value === undefined
    ) {
      return true;
    }
    return (
      hasFilterValue(mask?.filterState?.value) &&
      Object.keys(mask?.extraFormData ?? {}).length === 0
    );
  });
}

/**
 * Returns true when a failed filter is holding the whole dashboard back. The
 * dashboard waits for every `requiredFirst` filter (e.g. "Select first filter
 * value by default") to have a value before it renders (`useNativeFilters`),
 * so if that filter's query failed the charts never query and it can't
 * recover on its own.
 */
function hasBlockingFailedFilter(state: LoadTrackerInput): boolean {
  // With the filter bar off nothing will ever pick the value, so the
  // dashboard shows "Unable to load dashboard" in place of its charts.
  if (!state.failedNativeFilterIds?.size && !state.filterBarHidden) {
    return false;
  }
  return Object.values(state.nativeFilters?.filters ?? {}).some(
    filter =>
      filter?.type === NativeFilterType.NativeFilter &&
      filter.requiredFirst === true &&
      filter.filterType !== 'filter_time' &&
      (state.filterBarHidden || state.failedNativeFilterIds?.has(filter.id)) &&
      state.dataMask?.[filter.id]?.filterState?.value === undefined,
  );
}

/** Counts the visible charts and works out the dashboard status. */
export function summarizeLoadState(
  state: LoadTrackerInput,
): DashboardLoadState {
  if (state.dashboardLoadFailed || hasBlockingFailedFilter(state)) {
    return {
      status: 'failed',
      totalCharts: 0,
      loadedCharts: 0,
      failedCharts: 0,
    };
  }

  // No dashboard id means the dashboard hasn't loaded yet. Its layout is
  // still empty, which would otherwise look like "ready".
  // Likewise, a dashboard with tabs but no open tab yet (a deep link, or a
  // permalink saved with no active tabs) is waiting for the Tabs component
  // to pick one; until then every chart looks hidden.
  const hasTabs = Object.values(state.dashboardLayout?.present ?? {}).some(
    item => item?.type === TAB_TYPE,
  );
  const noOpenTab = !getOpenTabs(state).length;
  if (!state.dashboardInfo?.id || (hasTabs && noOpenTab)) {
    return {
      status: 'loading',
      totalCharts: 0,
      loadedCharts: 0,
      failedCharts: 0,
    };
  }

  // Count the visible charts and how many are loaded, failed or waiting.
  const chartIds = getVisibleCharts(state);
  let loadedCharts = 0;
  let failedCharts = 0;
  let waitingCharts = 0;

  chartIds.forEach(chartId => {
    const group = getChartGroup(state.charts[chartId]);
    if (group === 'loaded') {
      loadedCharts += 1;
    } else if (group === 'failed') {
      failedCharts += 1;
    } else {
      waitingCharts += 1;
    }
  });

  // Decide the overall dashboard status based on the counts. Charts that
  // finished before the native filters were applied will query again, so
  // the dashboard is not done until the filters are.
  let status: DashboardLoadStatus;
  if (waitingCharts > 0 || hasPendingNativeFilters(state)) {
    status = 'loading';
  } else if (failedCharts > 0) {
    status = 'partial';
  } else {
    status = 'ready';
  }

  // Return the summary of the dashboard's load state.
  return {
    status,
    totalCharts: chartIds.length,
    loadedCharts,
    failedCharts,
  };
}

/** Returns the chart's name, preferring a name set on the dashboard. */
function getChartName(state: LoadTrackerInput, chartId: number): string {
  // A chart placed more than once can have a different name on each copy,
  // so use the copy that isn't inside a closed tab.
  const layout = state.dashboardLayout.present;
  const openTabs = new Set(getOpenTabs(state));
  const chartItem = Object.values(layout).find(
    item =>
      item.type === CHART_TYPE &&
      item.meta.chartId === chartId &&
      !isInClosedTab(item, layout, openTabs),
  );
  // Same order ChartHolder uses for the label: the dashboard override, then
  // the name stored on the layout item. The saved slice name is a fallback
  // for when the layout has no name.
  const dashboardName = chartItem?.meta.sliceNameOverride;
  const layoutName = chartItem?.meta.sliceName;
  const savedName = state.sliceEntities.slices[chartId]?.slice_name;
  return dashboardName || layoutName || savedName || `Chart ${chartId}`;
}

/** Builds the failure message for one chart. */
function toChartFailure(
  state: LoadTrackerInput,
  chartId: number,
): ChartFailure {
  return {
    chartId,
    chartName: getChartName(state, chartId),
    errorMessage: state.charts[chartId]?.chartAlert || 'Unknown error',
  };
}

/**
 * Works out which messages to send after a store update. Pass the previous
 * `next` back in as `prev` (undefined on the first call).
 */
export function advanceTracker(
  prev: TrackerState | undefined,
  state: LoadTrackerInput,
): {
  next: TrackerState;
  loadEvent: DashboardLoadState | null;
  failures: ChartFailure[];
} {
  // Summarize the dashboard's load state and compare it to the previous state.
  const summary = summarizeLoadState(state);
  const isFirstCall = prev === undefined;

  // Copy the map so the previous state is never changed.
  const reportedFailures = new Map<number, number>(prev?.reportedFailures);

  // Report each failed query once. A chart's chartUpdateStartTime changes
  // every time it re-queries, so a chart that reloads and fails again is
  // reported again, while one that simply stays failed (e.g. while the user
  // switches tabs) is not.
  const failures: ChartFailure[] = [];
  if (state.dashboardInfo?.id) {
    getVisibleCharts(state).forEach(chartId => {
      const chart = state.charts[chartId];
      const hasFailed = getChartGroup(chart) === 'failed';
      const queryStartTime = chart?.chartUpdateStartTime ?? 0;
      const alreadyReported = reportedFailures.get(chartId) === queryStartTime;
      if (hasFailed && !alreadyReported) {
        reportedFailures.set(chartId, queryStartTime);
        failures.push(toChartFailure(state, chartId));
      }
    });
  }

  // Only send a load message when the status changes (always on the first call).
  let loadEvent: DashboardLoadState | null = null;
  if (isFirstCall || prev.lastStatus !== summary.status) {
    loadEvent = summary;
  }

  // Return the new tracker state, any load message and any new failures.
  return {
    next: { lastStatus: summary.status, reportedFailures },
    loadEvent,
    failures,
  };
}
