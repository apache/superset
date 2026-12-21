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
  clientId?: string;
  controller?: AbortController | null;
}

type ChartRunState = Pick<
  ChartState,
  'chartStatus' | 'chartUpdateEndTime' | 'latestQueryId' | 'queryController'
>;

/**
 * The query a chart is still waiting on, or null when nothing is in flight.
 *
 * A run is in flight from CHART_UPDATE_STARTED (which clears
 * `chartUpdateEndTime`) until it succeeds, fails or stops. Checking 'loading'
 * alone would also match a queued trigger that still carries the previous,
 * finished run's id.
 */
export function getRunningChartQuery(
  chart: Partial<ChartRunState> | null | undefined,
): RunningChartQuery | null {
  if (chart?.chartStatus !== 'loading' || chart.chartUpdateEndTime !== null) {
    return null;
  }
  return { clientId: chart.latestQueryId, controller: chart.queryController };
}

/**
 * Stop the given chart queries when the page is left (`pagehide`) or the
 * calling component unmounts: abort each request and ask the backend to
 * cancel its database query, so nothing keeps running with nobody waiting for
 * the result.
 *
 * `getRunningQueries` is read at leave time, so it should return the queries
 * in flight right then (see `getRunningChartQuery`). The backend only
 * registers a cancel entry when the engine can cancel; on other engines the
 * stop call simply reports nothing stopped.
 */
export default function useStopChartQueriesOnLeave(
  getRunningQueries: () => RunningChartQuery[],
): void {
  // Keeps the listeners below reading the latest getter without
  // re-registering them on every render.
  const getRunningQueriesRef = useRef(getRunningQueries);
  getRunningQueriesRef.current = getRunningQueries;

  useEffect(() => {
    // `pagehide` and the unmount can both fire before the store records the
    // aborted runs as stopped; stop each run once.
    const stoppedClientIds = new Set<string>();
    const stopRunningQueries = () => {
      getRunningQueriesRef.current().forEach(({ clientId, controller }) => {
        controller?.abort();
        if (!clientId || stoppedClientIds.has(clientId)) {
          return;
        }
        stoppedClientIds.add(clientId);
        // keepalive lets the request finish after the page is gone
        stopChartQuery(clientId, { keepalive: true }).catch(
          (error: unknown) => {
            logging.error('Failed to stop chart query', error);
          },
        );
      });
    };
    window.addEventListener('pagehide', stopRunningQueries);
    return () => {
      window.removeEventListener('pagehide', stopRunningQueries);
      stopRunningQueries();
    };
  }, []);
}
