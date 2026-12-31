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
import { JsonObject, VizType } from '@superset-ui/core';
import { setupAGGridModules } from '@superset-ui/core/components/ThemedAgGridReact';
import { render, waitFor } from 'spec/helpers/testing-library';
import { getChartDataRequest } from 'src/components/Chart/chartAction';
import { registerChartStateConverter } from 'src/dashboard/util/chartStateConverter';
import { LocalStorageKeys, setItem } from 'src/utils/localStorageHelpers';
import { convertAgGridStateToOwnState } from '../../../../plugins/plugin-chart-ag-grid-table/src/stateConversion';
import ExploreChartPanel, { ExploreChartPanelProps } from './index';

jest.mock('src/components/Chart/ChartContainer', () => ({
  __esModule: true,
  default: () => <div data-test="chart-container" />,
}));
jest.mock('src/components/Chart/chartAction', () => ({
  ...jest.requireActual('src/components/Chart/chartAction'),
  getChartDataRequest: jest.fn(),
}));

const mockedGetChartDataRequest = getChartDataRequest as jest.Mock;

const createFormData = (columns: string[]) => ({
  viz_type: VizType.TableAgGrid,
  datasource: '1__table',
  all_columns: columns,
  row_limit: 1000,
  server_pagination: true,
});

const createResult = () => [
  { colnames: ['genre'], coltypes: [1], data: [{ genre: 'Action' }] },
];

const createProps = (chart: JsonObject, props: JsonObject = {}) =>
  ({
    actions: { setForceQuery: jest.fn() },
    vizType: VizType.TableAgGrid,
    datasource: { type: 'table', columns: [], metrics: [], verbose_map: {} },
    ...props,
    chart: { id: 1, chartStatus: 'success', ...chart },
  }) as unknown as ExploreChartPanelProps;

beforeAll(() => {
  setupAGGridModules();
});

beforeEach(() => {
  setItem(LocalStorageKeys.IsDatapanelOpen, true);
  mockedGetChartDataRequest.mockReset();
  mockedGetChartDataRequest.mockResolvedValue({
    json: { result: createResult() },
  });
});

test('Results requests the updated query when the last changed control only affects the display', async () => {
  const before = createFormData(['genre', 'year']);
  const after = createFormData(['genre']);
  const queriesResponse = createResult();
  const { rerender } = render(
    <ExploreChartPanel
      {...createProps({ latestQueryFormData: before, queriesResponse })}
    />,
    { useRedux: true },
  );
  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(1),
  );

  // "Update chart", after a column was removed and then a display option changed
  rerender(
    <ExploreChartPanel
      {...createProps(
        {
          latestQueryFormData: after,
          queriesResponse,
          chartStatus: 'loading',
        },
        { triggerRender: true },
      )}
    />,
  );
  rerender(
    <ExploreChartPanel
      {...createProps(
        { latestQueryFormData: after, queriesResponse: createResult() },
        { triggerRender: true },
      )}
    />,
  );

  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenCalledTimes(2),
  );
  expect(
    mockedGetChartDataRequest.mock.calls.map(
      ([{ formData }]) => formData.all_columns,
    ),
  ).toEqual([['genre', 'year'], ['genre']]);
});

test('Results has the sort order that a permalink restored in the chart', async () => {
  registerChartStateConverter(
    VizType.TableAgGrid,
    convertAgGridStateToOwnState,
  );
  render(
    <ExploreChartPanel
      {...createProps({
        latestQueryFormData: createFormData(['genre']),
        queriesResponse: createResult(),
      })}
    />,
    {
      useRedux: true,
      initialState: {
        explore: {
          chartStates: {
            1: {
              state: {
                serverPagination: true,
                sortModel: [{ colId: 'genre', sort: 'desc' }],
              },
            },
          },
        },
      },
    },
  );

  await waitFor(() =>
    expect(mockedGetChartDataRequest).toHaveBeenCalledWith(
      expect.objectContaining({
        ownState: expect.objectContaining({
          sortBy: [expect.objectContaining({ key: 'genre', desc: true })],
        }),
      }),
    ),
  );
});
