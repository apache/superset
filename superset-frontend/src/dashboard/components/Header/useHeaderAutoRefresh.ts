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
import { useCallback, useEffect, useRef } from 'react';
import { useStore } from 'react-redux';
import { ChartState } from 'src/explore/types';
import {
  LOG_ACTIONS_FORCE_REFRESH_DASHBOARD,
  LOG_ACTIONS_PERIODIC_RENDER_DASHBOARD,
} from 'src/logger/LogUtils';
import { useAutoRefreshTabPause } from 'src/dashboard/hooks/useAutoRefreshTabPause';
import { useRealTimeDashboard } from 'src/dashboard/hooks/useRealTimeDashboard';
import { useAutoRefreshContext } from 'src/dashboard/contexts/AutoRefreshContext';
import { AutoRefreshStatus } from 'src/dashboard/types/autoRefresh';
import { shouldAutoRefreshSkipChart } from 'src/dashboard/util/charts/isChartLoading';
import { CHART_TYPE, TAB_TYPE } from 'src/dashboard/util/componentTypes';
import { DASHBOARD_ROOT_ID } from 'src/dashboard/util/constants';
import getChartIdsFromComponent from 'src/dashboard/util/getChartIdsFromComponent';
import type { DashboardLayout } from 'src/dashboard/types';
import {
  useActiveTabs,
  useDashboardConf,
  useDashboardLayout,
} from 'src/dashboard/stores';

// Fallback applied only when the backend does not provide the manual stagger
// value at all (e.g. an older backend that predates the config key, or it is
// set to None). The value shipped in superset/config.py is 0 (staggering off);
// this constant is the window used when the config value is null/undefined.
const DEFAULT_MANUAL_REFRESH_STAGGER_MS = 5000;

type RefreshLogEventPayload = {
  action: string;
  metadata: Record<string, number | boolean>;
};

type ChartCollection = Record<number, ChartState> & Record<string, ChartState>;

// Collects the chart ids visible right now by walking the layout from the
// root and stopping at any TAB that is not active, so charts on hidden tabs
// — including tabs nested inside an active tab — are never collected. Charts
// that sit outside any tab are collected because the walk passes through
// their containers.
const collectVisibleCharts = (
  componentId: string,
  layout: DashboardLayout,
  activeTabs: string[],
  visibleChartIds: Set<number>,
): void => {
  const component = layout[componentId];
  if (!component) {
    return;
  }
  if (component.type === TAB_TYPE && !activeTabs.includes(component.id)) {
    return;
  }
  if (component.type === CHART_TYPE && component.meta?.chartId) {
    visibleChartIds.add(component.meta.chartId);
  }
  component.children?.forEach(childId =>
    collectVisibleCharts(childId, layout, activeTabs, visibleChartIds),
  );
};

type AutoRefreshStoreState = { charts: ChartCollection };

type HeaderAutoRefreshProps = {
  chartIds: number[];
  dashboardId: number;
  refreshFrequency: number;
  timedRefreshImmuneSlices: number[];
  autoRefreshMode?: string;
  isLoading: boolean;
  onRefresh: (
    chartIds: number[],
    force: boolean,
    timeout: number,
    dashboardId: number,
    skipFiltersRefresh?: boolean,
    isLazyLoad?: boolean,
    onSkipLoadingChart?: (chartId: number) => void,
  ) => unknown;
  setRefreshFrequency: (refreshFrequency: number, editMode?: boolean) => void;
  logEvent: (
    eventName: string,
    eventData: Record<string, number | boolean>,
  ) => void;
};

type HeaderAutoRefreshResult = {
  forceRefresh: () => Promise<void>;
  handlePauseToggle: () => void;
  autoRefreshPauseOnInactiveTab: boolean;
  setPauseOnInactiveTab: (pauseOnInactiveTab: boolean) => void;
};

export const useHeaderAutoRefresh = ({
  chartIds,
  dashboardId,
  refreshFrequency,
  timedRefreshImmuneSlices,
  autoRefreshMode,
  isLoading,
  onRefresh,
  setRefreshFrequency,
  logEvent,
}: HeaderAutoRefreshProps): HeaderAutoRefreshResult => {
  const store = useStore<AutoRefreshStoreState>();
  // Read the manual-refresh stagger window from the server config.
  // - missing key (e.g. an older backend) -> fall back to the built-in default
  // - 0 keeps the older behavior where every chart request fires at once
  // - any positive value routes through the staggered branch of fetchCharts
  // A negative or non-finite value is normalized to 0 so a malformed config can
  // never enable staggering implicitly or produce a negative delay.
  const dashboardConf = useDashboardConf();
  const configuredStagger =
    dashboardConf?.SUPERSET_DASHBOARD_MANUAL_REFRESH_STAGGER_MS as
      | number
      | undefined;
  const manualRefreshStaggerMs =
    configuredStagger == null
      ? DEFAULT_MANUAL_REFRESH_STAGGER_MS
      : Number.isFinite(configuredStagger) && configuredStagger > 0
        ? configuredStagger
        : 0;
  const {
    startAutoRefresh,
    removeAutoRefreshChart,
    endAutoRefresh,
    setRefreshInFlight,
  } = useAutoRefreshContext();
  const {
    isPaused,
    setStatus,
    setPaused,
    setPausedByTab,
    recordSuccess,
    recordError,
    setFetchStartTime,
    autoRefreshPauseOnInactiveTab = false,
    setPauseOnInactiveTab,
  } = useRealTimeDashboard();

  const refreshInFlightRef = useRef(false);
  const refreshPromiseRef = useRef<Promise<void> | null>(null);
  const refreshTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const refreshSequenceRef = useRef(0);
  const isPeriodicRefreshStoppedRef = useRef(true);

  const getAutoRefreshCharts = useCallback(() => {
    const skipState = {
      charts: store.getState().charts,
      dashboardInfo: { common: { conf: dashboardConf } },
      dashboardState: { refreshFrequency },
    };
    return chartIds.filter(
      chartId =>
        timedRefreshImmuneSlices.indexOf(chartId) === -1 &&
        !shouldAutoRefreshSkipChart(skipState, chartId),
    );
  }, [
    chartIds,
    dashboardConf,
    refreshFrequency,
    store,
    timedRefreshImmuneSlices,
  ]);

  const executeRefresh = useCallback(
    (
      affectedCharts: number[],
      force = false,
      suppressSpinners = false,
      interval = 0,
      logEventPayload: RefreshLogEventPayload | null = null,
      updateLastRefreshTime = false,
    ): Promise<void> => {
      if (affectedCharts.length === 0) {
        return Promise.resolve();
      }

      if (refreshInFlightRef.current && refreshPromiseRef.current) {
        return refreshPromiseRef.current;
      }

      const { charts: chartsState } = store.getState();
      const chartsToRefresh = affectedCharts.filter(chartId => {
        const chart = chartsState[chartId];
        return (
          chart?.latestQueryFormData &&
          Object.keys(chart.latestQueryFormData).length > 0
        );
      });

      if (chartsToRefresh.length === 0) {
        return Promise.resolve();
      }

      refreshInFlightRef.current = true;
      setRefreshInFlight(true);

      if (logEventPayload) {
        logEvent(logEventPayload.action, logEventPayload.metadata);
      }

      if (suppressSpinners) {
        startAutoRefresh(chartsToRefresh);
        setStatus(AutoRefreshStatus.Fetching);
        setFetchStartTime(Date.now());
      }

      let refreshedCharts = chartsToRefresh;
      const untrackSkippedChart = (chartId: number) => {
        refreshedCharts = refreshedCharts.filter(id => id !== chartId);
        removeAutoRefreshChart(chartId);
      };

      let innerPromise: Promise<unknown>;
      if (!suppressSpinners) {
        innerPromise = Promise.resolve(
          onRefresh(chartsToRefresh, force, interval, dashboardId),
        );
      } else if (updateLastRefreshTime) {
        innerPromise = Promise.resolve(
          onRefresh(chartsToRefresh, force, 0, dashboardId),
        );
      } else {
        innerPromise = Promise.resolve(
          onRefresh(
            chartsToRefresh,
            force,
            interval * 0.2,
            dashboardId,
            false,
            false,
            untrackSkippedChart,
          ),
        );
      }

      const wrappedPromise: Promise<void> = new Promise((resolve, reject) => {
        innerPromise
          .then(() => {
            if (suppressSpinners) {
              const { charts } = store.getState();
              const anyFailed = refreshedCharts.some(
                chartId => charts[chartId]?.chartStatus === 'failed',
              );
              if (anyFailed) {
                const failedChart = refreshedCharts.find(
                  chartId => charts[chartId]?.chartStatus === 'failed',
                );
                if (failedChart !== undefined) {
                  const errorMsg =
                    charts[failedChart]?.chartAlert || 'Chart refresh failed';
                  recordError(errorMsg);
                } else {
                  recordError('Chart refresh failed');
                }
              } else {
                recordSuccess();
              }
              setFetchStartTime(null);
            }

            if (suppressSpinners) {
              requestAnimationFrame(() => {
                endAutoRefresh();
                refreshInFlightRef.current = false;
                refreshPromiseRef.current = null;
                setRefreshInFlight(false);
                resolve();
              });
            } else {
              refreshInFlightRef.current = false;
              refreshPromiseRef.current = null;
              setRefreshInFlight(false);
              resolve();
            }
          })
          .catch(error => {
            if (suppressSpinners) {
              recordError(error?.message || 'Refresh failed');
              setFetchStartTime(null);
              requestAnimationFrame(() => {
                endAutoRefresh();
                refreshInFlightRef.current = false;
                refreshPromiseRef.current = null;
                setRefreshInFlight(false);
                reject(error);
              });
            } else {
              refreshInFlightRef.current = false;
              refreshPromiseRef.current = null;
              setRefreshInFlight(false);
              reject(error);
            }
          });
      });

      refreshPromiseRef.current = wrappedPromise;
      return wrappedPromise;
    },
    [
      dashboardId,
      endAutoRefresh,
      logEvent,
      onRefresh,
      recordError,
      recordSuccess,
      removeAutoRefreshChart,
      setFetchStartTime,
      setRefreshInFlight,
      setStatus,
      startAutoRefresh,
      store,
    ],
  );

  const stopPeriodicRender = useCallback(() => {
    if (refreshTimerRef.current !== null) {
      clearTimeout(refreshTimerRef.current);
      refreshTimerRef.current = null;
    }
    isPeriodicRefreshStoppedRef.current = true;
    refreshSequenceRef.current += 1;
  }, []);

  const startPeriodicRender = useCallback(
    (intervalMs: number) => {
      stopPeriodicRender();

      if (intervalMs <= 0) {
        return;
      }

      isPeriodicRefreshStoppedRef.current = false;
      const sequenceId = refreshSequenceRef.current;

      const runPeriodicRefresh = () => {
        if (
          isPeriodicRefreshStoppedRef.current ||
          refreshSequenceRef.current !== sequenceId
        ) {
          return;
        }

        const tickStartedAt = Date.now();
        const affectedCharts = getAutoRefreshCharts();
        const force = autoRefreshMode !== 'fetch';

        Promise.resolve(
          executeRefresh(
            affectedCharts,
            force,
            true,
            intervalMs,
            {
              action: LOG_ACTIONS_PERIODIC_RENDER_DASHBOARD,
              metadata: {
                interval: intervalMs,
                chartCount: affectedCharts.length,
              },
            },
            false,
          ),
        )
          .catch(() => undefined)
          .finally(() => {
            if (
              isPeriodicRefreshStoppedRef.current ||
              refreshSequenceRef.current !== sequenceId
            ) {
              return;
            }
            const elapsed = Date.now() - tickStartedAt;
            refreshTimerRef.current = setTimeout(
              runPeriodicRefresh,
              intervalMs - (elapsed % intervalMs),
            );
          });
      };

      refreshTimerRef.current = setTimeout(runPeriodicRefresh, intervalMs);
    },
    [autoRefreshMode, executeRefresh, getAutoRefreshCharts, stopPeriodicRender],
  );

  useEffect(() => {
    if (isPaused) {
      stopPeriodicRender();
      return;
    }

    startPeriodicRender(refreshFrequency * 1000);
  }, [isPaused, refreshFrequency, startPeriodicRender, stopPeriodicRender]);

  // Charts on hidden tabs are refreshed by the tab itself when it becomes
  // visible (see Tab.tsx), so a manual Refresh only needs the charts the
  // user can see right now: those on the active tabs (including active
  // nested tabs), plus any chart that is not under a tab at all. When the
  // layout or the active tabs are unavailable, fall back to refreshing
  // every chart.
  const activeTabs = useActiveTabs();
  const layout = useDashboardLayout();
  const getVisibleChartIds = useCallback(
    (allChartIds: number[]): number[] => {
      if (
        !activeTabs ||
        activeTabs.length === 0 ||
        !layout ||
        !layout[DASHBOARD_ROOT_ID]
      ) {
        return allChartIds;
      }
      const visibleTabCharts = new Set<number>();
      collectVisibleCharts(
        DASHBOARD_ROOT_ID,
        layout,
        activeTabs,
        visibleTabCharts,
      );
      const allTabCharts = new Set<number>();
      Object.values(layout).forEach(component => {
        if (component.type === TAB_TYPE) {
          getChartIdsFromComponent(component.id, layout).forEach(chartId =>
            allTabCharts.add(chartId),
          );
        }
      });
      return allChartIds.filter(
        chartId => visibleTabCharts.has(chartId) || !allTabCharts.has(chartId),
      );
    },
    [activeTabs, layout],
  );

  const forceRefresh = useCallback(() => {
    if (refreshInFlightRef.current && refreshPromiseRef.current) {
      return refreshPromiseRef.current;
    }
    if (isLoading) {
      return Promise.resolve();
    }
    const visibleChartIds = getVisibleChartIds(chartIds);
    return executeRefresh(
      visibleChartIds,
      true,
      false,
      manualRefreshStaggerMs,
      {
        action: LOG_ACTIONS_FORCE_REFRESH_DASHBOARD,
        metadata: {
          force: true,
          interval: manualRefreshStaggerMs,
          chartCount: visibleChartIds.length,
        },
      },
    );
  }, [
    chartIds,
    executeRefresh,
    getVisibleChartIds,
    isLoading,
    manualRefreshStaggerMs,
  ]);

  const handlePauseToggle = useCallback(() => {
    if (isPaused) {
      setPaused(false);
      setPausedByTab(false);
      setStatus(AutoRefreshStatus.Idle);
      executeRefresh(getAutoRefreshCharts(), true, true, 0, null, true).finally(
        () => {
          startPeriodicRender(refreshFrequency * 1000);
        },
      );
    } else {
      setPaused(true);
      setStatus(AutoRefreshStatus.Paused);
      stopPeriodicRender();
    }
  }, [
    executeRefresh,
    getAutoRefreshCharts,
    isPaused,
    refreshFrequency,
    setPaused,
    setPausedByTab,
    setStatus,
    startPeriodicRender,
    stopPeriodicRender,
  ]);

  const handleTabVisibilityRefresh = useCallback(() => {
    if (refreshInFlightRef.current && refreshPromiseRef.current) {
      return refreshPromiseRef.current;
    }
    setStatus(AutoRefreshStatus.Idle);
    return executeRefresh(getAutoRefreshCharts(), true, true, 0, null, true);
  }, [executeRefresh, getAutoRefreshCharts, setStatus]);

  const handleRestartTimer = useCallback(() => {
    startPeriodicRender(refreshFrequency * 1000);
  }, [refreshFrequency, startPeriodicRender]);

  const handleStopTimer = useCallback(() => {
    stopPeriodicRender();
  }, [stopPeriodicRender]);

  useAutoRefreshTabPause({
    onRefresh: handleTabVisibilityRefresh,
    onRestartTimer: handleRestartTimer,
    onStopTimer: handleStopTimer,
  });

  useEffect(
    () => () => {
      stopPeriodicRender();
      setRefreshFrequency(0);
    },
    [setRefreshFrequency, stopPeriodicRender],
  );

  return {
    forceRefresh,
    handlePauseToggle,
    autoRefreshPauseOnInactiveTab,
    setPauseOnInactiveTab,
  };
};

export default useHeaderAutoRefresh;
