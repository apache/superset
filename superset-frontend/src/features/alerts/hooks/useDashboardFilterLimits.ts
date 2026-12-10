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
import { useCallback, useEffect, useMemo, useState } from 'react';
import rison from 'rison';
import {
  FeatureFlag,
  isFeatureEnabled,
  SupersetClient,
  type TimeRangeLimits,
} from '@superset-ui/core';
import { useDebounceValue } from 'src/hooks/useDebounceValue';
import {
  dashboardFilterLimits,
  type DashboardLimitsPayload,
  hasLimits,
  LIMIT_REQUEST_OPTIONS,
} from 'src/utils/timeRangeLimits';

/** The limits of one Time Range filter of the report. */
export type ReportFilterLimits =
  | { status: 'off' }
  | { status: 'loading' }
  | { status: 'unavailable' }
  | { status: 'on'; limits: TimeRangeLimits };

/**
 * A chart the report renders: its dataset id, `null` when its datasource isn't
 * a dataset, `'unknown'` when its dataset can't be known.
 */
type RenderedChart = number | null | 'unknown';

/** The server's answer to which charts the report renders. */
export type ReportCharts = {
  charts: Map<number, RenderedChart>;
  knownCharts: Set<number>;
  missingRendered: boolean;
};

type Loaded =
  | { status: 'loading' }
  | { status: 'failed' }
  | { status: 'loaded'; payload: DashboardLimitsPayload };

type ReportChartsState =
  | { status: 'failed' }
  | { status: 'loaded'; reportCharts: ReportCharts };

const OFF: ReportFilterLimits = { status: 'off' };
const LOADING: ReportFilterLimits = { status: 'loading' };
const UNAVAILABLE: ReportFilterLimits = { status: 'unavailable' };

class IncompleteResponse extends Error {}

const isObject = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);

const getResult = (endpoint: string) =>
  SupersetClient.get({ endpoint, ...LIMIT_REQUEST_OPTIONS }).then(
    ({ json }): unknown => (isObject(json) ? json.result : undefined),
  );

function limitsPayload(result: unknown): DashboardLimitsPayload {
  if (
    !isObject(result) ||
    !('global' in result) ||
    !('dashboard' in result) ||
    !Array.isArray(result.datasets)
  ) {
    throw new IncompleteResponse();
  }
  return result as DashboardLimitsPayload;
}

const isRenderedChart = (value: unknown): value is RenderedChart =>
  value === null || value === 'unknown' || Number.isInteger(value);

function reportChartsOf(result: unknown): ReportCharts {
  if (
    !isObject(result) ||
    !isObject(result.charts) ||
    !Array.isArray(result.known_charts) ||
    !result.known_charts.every(Number.isInteger) ||
    typeof result.missing_rendered !== 'boolean'
  ) {
    throw new IncompleteResponse();
  }
  const charts = new Map<number, RenderedChart>();
  for (const [chartId, value] of Object.entries(result.charts)) {
    if (!isRenderedChart(value)) {
      throw new IncompleteResponse();
    }
    charts.set(Number(chartId), value);
  }
  return {
    charts,
    knownCharts: new Set(result.known_charts as number[]),
    missingRendered: result.missing_rendered,
  };
}

/**
 * The keys of a report's `extra.dashboard` that pick the tabs it renders. An
 * `anchor` key that isn't a string still hides `hash`, so it is sent as null.
 */
export function reportTabState(dashboardState: unknown) {
  const state: Record<string, unknown> = {};
  if (!isObject(dashboardState)) {
    return state;
  }
  const { activeTabs, anchor, hash } = dashboardState;
  if (
    Array.isArray(activeTabs) &&
    activeTabs.every(tab => typeof tab === 'string')
  ) {
    state.activeTabs = activeTabs;
  }
  if (Object.hasOwn(dashboardState, 'anchor')) {
    state.anchor = typeof anchor === 'string' ? anchor : null;
  }
  if (typeof hash === 'string') {
    state.hash = hash;
  }
  return state;
}

/**
 * The dataset ids of the charts in `chartsInScope` (every chart when there is
 * no scope) the report renders, or `null` when one of them has no known
 * dataset. A scoped id the server doesn't know renders where a chart missing
 * from the layout does.
 */
export function renderedDatasetIds(
  { charts, knownCharts, missingRendered }: ReportCharts,
  chartsInScope: number[] | undefined,
) {
  const rendered = chartsInScope
    ? chartsInScope.flatMap((chartId): RenderedChart[] => {
        if (charts.has(chartId)) {
          return [charts.get(chartId) as RenderedChart];
        }
        return !knownCharts.has(chartId) && missingRendered ? ['unknown'] : [];
      })
    : [...charts.values()];
  const datasetIds = new Set<number>();
  for (const datasetId of rendered) {
    if (datasetId === 'unknown') {
      return null;
    }
    if (datasetId !== null) {
      datasetIds.add(datasetId);
    }
  }
  return datasetIds;
}

/**
 * The limits of a report's dashboard Time Range filters (flag on only), as the
 * dashboard's own filter bar checks them: the global and dashboard policies
 * and the policies of the datasets of the charts in a filter's scope that the
 * report renders, which the server works out from the report's tabs. Limits
 * that can't be loaded or come back incomplete, a dataset policy that failed
 * and a rendered chart in scope without a known dataset make the filter
 * `unavailable`; `retry` loads them again. A tab change keeps the last answer
 * until the new one arrives. With no `dashboardId` (no dashboard, or not a
 * report) every filter is `off`.
 */
export default function useDashboardFilterLimits(
  dashboardId: number | undefined,
  dashboardState: unknown,
) {
  const enabled =
    !!dashboardId && isFeatureEnabled(FeatureFlag.TimeRangeLimits);
  const [attempt, setAttempt] = useState(0);
  const [loaded, setLoaded] = useState<
    Loaded & { dashboardId?: number; attempt?: number }
  >({ status: 'loading' });
  const [reportCharts, setReportCharts] = useState<
    ReportChartsState & { dashboardId: number; attempt: number }
  >();
  const tabState = useDebounceValue(
    JSON.stringify(reportTabState(dashboardState)),
  );

  useEffect(() => {
    if (!enabled || !dashboardId) {
      return undefined;
    }
    let active = true;
    setLoaded({ status: 'loading', dashboardId, attempt });
    getResult(`/api/v1/dashboard/${dashboardId}/time_range_limits/`)
      .then(result => {
        if (active) {
          setLoaded({
            status: 'loaded',
            payload: limitsPayload(result),
            dashboardId,
            attempt,
          });
        }
      })
      .catch(() => {
        if (active) {
          setLoaded({ status: 'failed', dashboardId, attempt });
        }
      });
    return () => {
      active = false;
    };
  }, [enabled, dashboardId, attempt]);

  const needsCharts =
    enabled &&
    loaded.status === 'loaded' &&
    loaded.dashboardId === dashboardId &&
    loaded.attempt === attempt &&
    loaded.payload.datasets.length > 0;

  useEffect(() => {
    if (!needsCharts || !dashboardId) {
      return undefined;
    }
    let active = true;
    const q = rison.encode({ dashboard_state: JSON.parse(tabState) });
    getResult(
      `/api/v1/dashboard/${dashboardId}/time_range_limits/report_charts/?q=${encodeURIComponent(q)}`,
    )
      .then(result => {
        if (active) {
          setReportCharts({
            status: 'loaded',
            reportCharts: reportChartsOf(result),
            dashboardId,
            attempt,
          });
        }
      })
      .catch(() => {
        if (active) {
          setReportCharts({ status: 'failed', dashboardId, attempt });
        }
      });
    return () => {
      active = false;
    };
  }, [needsCharts, dashboardId, attempt, tabState]);

  const retry = useCallback(() => setAttempt(current => current + 1), []);

  const currentCharts = useMemo(
    () =>
      reportCharts?.dashboardId === dashboardId &&
      reportCharts?.attempt === attempt
        ? reportCharts
        : undefined,
    [reportCharts, dashboardId, attempt],
  );

  const limitsFor = useCallback(
    (chartsInScope: number[] | undefined): ReportFilterLimits => {
      if (!enabled) {
        return OFF;
      }
      if (loaded.dashboardId !== dashboardId || loaded.status === 'loading') {
        return LOADING;
      }
      if (loaded.status === 'failed') {
        return UNAVAILABLE;
      }
      const { payload } = loaded;
      let datasetIds: Set<number> | null = null;
      if (payload.datasets.length) {
        if (!currentCharts) {
          return LOADING;
        }
        if (currentCharts.status === 'failed') {
          return UNAVAILABLE;
        }
        datasetIds = renderedDatasetIds(
          currentCharts.reportCharts,
          chartsInScope,
        );
        if (
          !datasetIds ||
          payload.datasets.some(
            dataset => dataset.error && datasetIds?.has(dataset.id),
          )
        ) {
          return UNAVAILABLE;
        }
      }
      const limits = dashboardFilterLimits(payload, dashboardId, datasetIds);
      return hasLimits(limits.levels) ? { status: 'on', limits } : OFF;
    },
    [enabled, loaded, dashboardId, currentCharts],
  );

  return { limitsFor, retry };
}
