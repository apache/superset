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
import { useSelector } from 'react-redux';
import { RootState } from 'src/dashboard/types';
import { ResultsPaneOnDashboard } from 'src/explore/components/DataTablesPane';
import { ResultsPaneProps } from 'src/explore/components/DataTablesPane/types';

type ChartResultsPaneProps = Omit<
  ResultsPaneProps,
  'isRequest' | 'queriesResponse' | 'queryForce'
> & { chartId: number };

/**
 * The content of "View as table": the data the chart loaded.
 *
 * It reads the chart from the store, because the menu around it stops passing
 * on new props once it is closed.
 */
export const ChartResultsPane = ({
  chartId,
  ...paneProps
}: ChartResultsPaneProps) => {
  const chart = useSelector((state: RootState) => state.charts?.[chartId]);

  // The chart keeps its last response while a new query runs, after a query was
  // stopped and while it waits for a valid time range. That response can belong
  // to earlier filters: wait for a running query, and otherwise let the pane
  // request the rows itself.
  const isQueryRunning =
    !!chart?.chartUpdateStartTime && chart.chartUpdateEndTime === null;
  const isOutdated =
    chart?.chartStatus === 'loading' || chart?.chartStatus === 'stopped';
  const queriesResponse = isOutdated ? undefined : chart?.queriesResponse;

  return (
    <ResultsPaneOnDashboard
      {...paneProps}
      isRequest={!isQueryRunning}
      queriesResponse={queriesResponse}
      // The server caches rows the pane requests itself apart from the chart's,
      // so fresh chart data needs a fresh request.
      queryForce={!!queriesResponse?.[0]?.data && !queriesResponse[0].is_cached}
    />
  );
};
