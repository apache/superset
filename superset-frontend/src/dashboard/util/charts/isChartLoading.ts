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
export interface ChartLoadTimestamps {
  chartUpdateStartTime?: number;
  chartUpdateEndTime?: number | null;
}

export interface AutoRefreshSkipState {
  charts: Record<string, ChartLoadTimestamps | undefined>;
  dashboardInfo: {
    common?: { conf?: { SUPERSET_WEBSERVER_TIMEOUT?: unknown } };
  };
  dashboardState?: { refreshFrequency?: number };
}

/**
 * True while a chart-data request for the chart is open: it has started and
 * has not yet succeeded, failed, timed out or been stopped. With
 * `maxLoadingMs`, a request open for longer than that no longer counts.
 */
export default function isChartLoading(
  chart?: ChartLoadTimestamps,
  maxLoadingMs = Infinity,
): boolean {
  const start = chart?.chartUpdateStartTime ?? 0;
  const end = chart?.chartUpdateEndTime ?? 0;
  return start > end && Date.now() - start <= maxLoadingMs;
}

/**
 * How long an automatic refresh leaves a loading chart alone: the larger of
 * the request timeout and the refresh interval. A chart loading for longer is
 * treated as stuck (for example a lost async-query result) and is queried again.
 */
export function getAutoRefreshSkipCapMs(state: AutoRefreshSkipState): number {
  const timeout =
    Number(state.dashboardInfo.common?.conf?.SUPERSET_WEBSERVER_TIMEOUT) || 0;
  const refreshFrequency = Number(state.dashboardState?.refreshFrequency) || 0;
  const capMs = Math.max(timeout, refreshFrequency) * 1000;
  return capMs > 0 ? capMs : Infinity;
}

/**
 * True when an automatic refresh should leave the chart out because its
 * current request is still open and has not passed the skip cap.
 */
export function shouldAutoRefreshSkipChart(
  state: AutoRefreshSkipState,
  chartId: number,
): boolean {
  return isChartLoading(state.charts[chartId], getAutoRefreshSkipCapMs(state));
}
