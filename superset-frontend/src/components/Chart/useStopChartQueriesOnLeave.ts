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
import { useEffect, useRef } from 'react';
import { logging } from '@apache-superset/core/utils';
import { stopChartQuery } from 'src/explore/exploreUtils';
import type { ChartState } from 'src/explore/types';

export interface RunningChartQuery {
  chartId?: number;
  clientId?: string;
  /** Cancel id of Query B when a two-dataset chart fans out into two requests. */
  secondaryClientId?: string;
  controller?: AbortController | null;
}

type ChartRunState = Pick<
  ChartState,
  | 'id'
  | 'chartStatus'
  | 'chartUpdateEndTime'
  | 'latestQueryId'
  | 'latestSecondaryQueryId'
  | 'queryController'
>;

export interface StopChartQueriesOnLeaveOptions {
  /**
   * Identifies what the page is showing. When it changes while the component
   * stays mounted (e.g. one dashboard route replaced by another), the queries
   * still running for the previous value are stopped like on unmount.
   */
  leaveKey?: unknown;
  /**
   * Called with the queries a `pagehide` stopped when the browser restores
   * the page from its back/forward cache, so they can be run again.
   */
  onRestore?: (stopped: RunningChartQuery[]) => void;
}

/**
 * The query a chart is still waiting on, or null when nothing is in flight.
 *
 * A run is in flight from CHART_UPDATE_STARTED (which clears
 * `chartUpdateEndTime` and stores the run's controller) until it succeeds,
 * fails or stops. Checking 'loading' alone would also match a queued trigger
 * that still carries the previous, finished run's id, and a chart a dashboard
 * has hydrated but not started (e.g. on a tab not opened yet).
 */
export function getRunningChartQuery(
  chart: Partial<ChartRunState> | null | undefined,
): RunningChartQuery | null {
  if (
    chart?.chartStatus !== 'loading' ||
    chart.chartUpdateEndTime !== null ||
    !chart.queryController
  ) {
    return null;
  }
  const running: RunningChartQuery = {
    chartId: chart.id,
    clientId: chart.latestQueryId,
    controller: chart.queryController,
  };
  if (chart.latestSecondaryQueryId) {
    running.secondaryClientId = chart.latestSecondaryQueryId;
  }
  return running;
}

const logStopError = (error: unknown) => {
  logging.error('Failed to stop chart query', error);
};

/**
 * Stop the given chart queries when the page is left (`pagehide`), the
 * calling component unmounts, or `leaveKey` changes: abort each request and
 * ask the backend to cancel its database query, so nothing keeps running with
 * nobody waiting for the result.
 *
 * `getRunningQueries` is read at leave time, so it should return the queries
 * in flight right then (see `getRunningChartQuery`). For dashboard renders the
 * backend only does the cancel bookkeeping on engines that can cancel a running
 * query (Explore's keep it on every engine); elsewhere the stop call simply
 * reports nothing stopped.
 */
export default function useStopChartQueriesOnLeave(
  getRunningQueries: () => RunningChartQuery[],
  { leaveKey, onRestore }: StopChartQueriesOnLeaveOptions = {},
): void {
  // Keep the listeners below reading the latest callbacks without
  // re-registering them on every render.
  const getRunningQueriesRef = useRef(getRunningQueries);
  getRunningQueriesRef.current = getRunningQueries;
  const onRestoreRef = useRef(onRestore);
  onRestoreRef.current = onRestore;

  useEffect(() => {
    // `pagehide` and the unmount can both fire before the store records the
    // aborted runs as stopped; stop each run once.
    const stoppedClientIds = new Set<string>();
    let stoppedByPageHide: RunningChartQuery[] = [];

    const stopRunningQueries = (): RunningChartQuery[] => {
      const running = getRunningQueriesRef.current();
      running.forEach(({ clientId, secondaryClientId, controller }) => {
        controller?.abort();
        [clientId, secondaryClientId].forEach(id => {
          if (!id || stoppedClientIds.has(id)) {
            return;
          }
          stoppedClientIds.add(id);
          try {
            // keepalive lets the request finish after the page is gone
            stopChartQuery(id, { keepalive: true }).catch(logStopError);
          } catch (error) {
            // Throwing here would leave the remaining queries running.
            logStopError(error);
          }
        });
      });
      return running;
    };
    const onPageHide = () => {
      stoppedByPageHide = [...stoppedByPageHide, ...stopRunningQueries()];
    };
    // `pagehide` also fires when the page enters the back/forward cache. A
    // restored page would otherwise keep showing the stopped charts with
    // nothing running them again.
    const onPageShow = (event: PageTransitionEvent) => {
      if (!event.persisted || stoppedByPageHide.length === 0) {
        return;
      }
      const stopped = stoppedByPageHide;
      stoppedByPageHide = [];
      onRestoreRef.current?.(stopped);
    };

    window.addEventListener('pagehide', onPageHide);
    window.addEventListener('pageshow', onPageShow);
    return () => {
      window.removeEventListener('pagehide', onPageHide);
      window.removeEventListener('pageshow', onPageShow);
      stopRunningQueries();
    };
  }, [leaveKey]);
}
