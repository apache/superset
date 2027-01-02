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
import { Filter, makeApi, NativeFilterType } from '@superset-ui/core';
import { LOG_EVENT } from 'src/logger/actions';
import {
  LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_DISABLED,
  LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_ENABLED,
} from 'src/logger/LogUtils';
import { RootState } from 'src/dashboard/types';
import { setFilterConfiguration } from './nativeFilters';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  makeApi: jest.fn(),
}));

const buildFilter = (
  id: string,
  controlValues: Record<string, unknown>,
): Filter => ({
  id,
  name: id,
  filterType: 'filter_select',
  targets: [{ datasetId: 1, column: { name: 'rep' } }],
  defaultDataMask: {},
  controlValues,
  cascadeParentIds: [],
  scope: { rootPath: ['ROOT_ID'], excluded: [] },
  type: NativeFilterType.NativeFilter,
  description: '',
});

const saveFilters = async (
  oldFilters: Record<string, Filter>,
  modified: Filter[],
) => {
  (makeApi as jest.Mock).mockReturnValue(
    jest.fn().mockResolvedValue({ result: modified }),
  );
  const dispatch = jest.fn();
  const getState = () =>
    ({
      dashboardInfo: { id: 1 },
      nativeFilters: { filters: oldFilters },
    }) as unknown as RootState;
  await setFilterConfiguration({ modified, deleted: [], reordered: [] })(
    dispatch,
    getState,
  );
  return dispatch.mock.calls
    .map(([action]) => action)
    .filter(action => action?.type === LOG_EVENT)
    .map(action => action.payload);
};

test('logs when a filter turns auto-select on or off', async () => {
  const events = await saveFilters(
    {
      turnedOn: buildFilter('turnedOn', {}),
      turnedOff: buildFilter('turnedOff', { autoSelectSingleValue: true }),
      unchanged: buildFilter('unchanged', { autoSelectSingleValue: true }),
    },
    [
      buildFilter('turnedOn', { autoSelectSingleValue: true }),
      buildFilter('turnedOff', { autoSelectSingleValue: false }),
      buildFilter('unchanged', { autoSelectSingleValue: true }),
    ],
  );

  expect(events).toEqual([
    {
      eventName: LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_ENABLED,
      eventData: { filter_id: 'turnedOn' },
    },
    {
      eventName: LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_DISABLED,
      eventData: { filter_id: 'turnedOff' },
    },
  ]);
});

test('logs a new filter created with auto-select on', async () => {
  const events = await saveFilters({}, [
    buildFilter('created', { autoSelectSingleValue: true }),
  ]);

  expect(events).toEqual([
    {
      eventName: LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_ENABLED,
      eventData: { filter_id: 'created' },
    },
  ]);
});

test('drops a chart value for a filter that was edited or deleted', async () => {
  const modified = [buildFilter('edited', {})];
  (makeApi as jest.Mock).mockReturnValue(
    jest.fn().mockResolvedValue({ result: modified }),
  );
  const dispatch = jest.fn();
  const getState = () =>
    ({
      dashboardInfo: { id: 1 },
      nativeFilters: { filters: {} },
      dashboardState: {
        chartFilterOverrides: {
          7: { edited: {}, removed: {}, kept: {} },
          8: { kept: {} },
        },
      },
    }) as unknown as RootState;

  await setFilterConfiguration({
    modified,
    deleted: ['removed'],
    reordered: [],
  })(dispatch, getState);

  const resets = dispatch.mock.calls
    .map(([action]) => action)
    .filter(action => action?.type === 'SET_CHART_FILTER_OVERRIDE')
    .map(({ chartId, filterId }) => [chartId, filterId]);
  expect(resets).toEqual([
    [7, 'edited'],
    [7, 'removed'],
  ]);
});
