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
import { JsonObject, QueryFormData } from '@superset-ui/core';
import chartReducer, { chart } from 'src/components/Chart/chartReducer';
import * as actions from 'src/components/Chart/chartAction';
import { HYDRATE_DASHBOARD } from 'src/dashboard/actions/hydrate';
import { ChartState } from 'src/explore/types';

const chartKey = 1;
let testChart: ChartState;
let charts: Record<number, ChartState>;
beforeEach(() => {
  testChart = {
    ...chart,
    id: chartKey,
  };
  charts = { [chartKey]: testChart };
});

test('should update endtime on fail', () => {
  const newState = chartReducer(charts, actions.chartUpdateStopped(chartKey));
  expect(newState[chartKey].chartUpdateEndTime).toBeGreaterThan(0);
  expect(newState[chartKey].chartStatus).toEqual('stopped');
});

test('should handle chartUpdateStopped without queryController', () => {
  const newState = chartReducer(charts, actions.chartUpdateStopped(chartKey));
  expect(newState[chartKey].chartStatus).toEqual('stopped');
  expect(newState[chartKey].chartAlert).toContain('Updating chart was stopped');
  expect(newState[chartKey].chartUpdateEndTime).toBeGreaterThan(0);
});

test('chartUpdateStopped sets state correctly', () => {
  const chartsWithController = {
    [chartKey]: {
      ...testChart,
      queryController: new AbortController(),
    },
  };
  const newState = chartReducer(
    chartsWithController,
    actions.chartUpdateStopped(chartKey),
  );
  // Verify the chart status and alert are set
  expect(newState[chartKey].chartStatus).toEqual('stopped');
  expect(newState[chartKey].chartAlert).toContain('Updating chart was stopped');
});

test('a stop for a run the chart no longer holds is ignored', () => {
  const abortedRun = new AbortController();
  const running = chartReducer(
    charts,
    actions.chartUpdateStarted(abortedRun, {}, chartKey, 'aborted-run'),
  );
  const lateStop = actions.chartUpdateStopped(chartKey, abortedRun);

  // Leaving a dashboard aborts its runs, and the next dashboard, holding the
  // same chart, can hydrate before the abort is reported.
  const hydrated = chartReducer(running, {
    type: HYDRATE_DASHBOARD,
    data: { charts: { [chartKey]: testChart } },
  });
  expect(chartReducer(hydrated, lateStop)[chartKey]).toEqual(testChart);

  // A newer run replaced it.
  const replaced = chartReducer(
    running,
    actions.chartUpdateStarted(
      new AbortController(),
      {},
      chartKey,
      'newer-run',
    ),
  );
  expect(chartReducer(replaced, lateStop)[chartKey]).toEqual(
    replaced[chartKey],
  );

  // The run the chart does hold still stops, once.
  const stopped = chartReducer(running, lateStop);
  expect(stopped[chartKey].chartStatus).toEqual('stopped');
  expect(stopped[chartKey].queryController).toBeNull();
  expect(chartReducer(stopped, lateStop)[chartKey]).toEqual(stopped[chartKey]);
});

test('chartUpdateStarted stores latestQueryId in state', () => {
  const queryController = new AbortController();
  const latestQueryId = 'abc123';
  const newState = chartReducer(
    charts,
    actions.chartUpdateStarted(queryController, {}, chartKey, latestQueryId),
  );
  expect(newState[chartKey].latestQueryId).toEqual(latestQueryId);
  expect(newState[chartKey].queryController).toBe(queryController);
  expect(newState[chartKey].chartStatus).toEqual('loading');
});

test('should update endtime on timeout', () => {
  const newState = chartReducer(
    charts,
    actions.chartUpdateFailed(
      [
        {
          statusText: 'timeout',
          error: 'Request timed out',
          errors: [
            {
              error_type: 'FRONTEND_TIMEOUT_ERROR',
              extra: { timeout: 1 },
              level: 'error',
              message: 'Request timed out',
            },
          ],
        } as JsonObject,
      ],
      chartKey,
    ),
  );
  expect(newState[chartKey].chartUpdateEndTime).toBeGreaterThan(0);
  expect(newState[chartKey].chartStatus).toEqual('failed');
});

test('ignores an action for a chart that is no longer in state', () => {
  const action = actions.chartUpdateStopped(999, new AbortController());
  expect(() => chartReducer(charts, action)).not.toThrow();
  expect(chartReducer(charts, action)).toEqual(charts);
});

test('still adds a chart that is not yet in state', () => {
  const newChartKey = 2;
  const newState = chartReducer(
    charts,
    actions.addChart({ ...chart, id: newChartKey }, newChartKey),
  );
  expect(newState[newChartKey].id).toEqual(newChartKey);
  expect(newState[chartKey]).toEqual(testChart);
});

test('CHART_UPDATE_SUCCEEDED leaves the chart definition untouched', () => {
  const definition = { slice_id: chartKey, metric: 'count' };
  const newState = chartReducer(
    {
      [chartKey]: {
        ...testChart,
        form_data: definition,
        latestQueryFormData: {
          ...definition,
          extra_form_data: { time_range: 'Last week' },
        },
      },
    },
    actions.chartUpdateSucceeded([], chartKey),
  );
  expect(newState[chartKey].form_data).toBe(definition);
});

test('UPDATE_CHART_FORM_DATA replaces the chart definition and leaves the last query alone', () => {
  const latestQueryFormData = {
    slice_id: chartKey,
    viz_type: 'table',
    groupby: ['country'],
    extra_form_data: { time_range: 'Last week' },
  };
  const definition = {
    slice_id: chartKey,
    viz_type: 'big_number_total',
    metric: 'count',
  };
  const newState = chartReducer(
    {
      [chartKey]: {
        ...testChart,
        form_data: {
          slice_id: chartKey,
          viz_type: 'table',
          groupby: ['country'],
        },
        latestQueryFormData,
      },
    },
    actions.updateChartFormData(
      definition as unknown as QueryFormData,
      chartKey,
    ),
  );
  expect(newState[chartKey].form_data).toBe(definition);
  expect(newState[chartKey].latestQueryFormData).toBe(latestQueryFormData);
});
