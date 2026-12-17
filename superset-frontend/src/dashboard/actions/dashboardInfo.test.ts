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
import { SupersetClient } from '@superset-ui/core';
import { ADD_TOAST } from 'src/components/MessageToasts/actions';
import dashboardStateReducer from '../reducers/dashboardState';
import dashboardInfoReducer from '../reducers/dashboardInfo';
import { getAllowedRefreshOptions } from '../components/RefreshFrequency';
import { FilterBarOrientation, RootState } from 'src/dashboard/types';
import {
  dashboardSaveSucceeded,
  saveChartConfiguration,
  saveCrossFiltersSetting,
  saveFilterBarOrientation,
  SAVE_CHART_CONFIG_COMPLETE,
  SAVE_CHART_CONFIG_FAIL,
} from './dashboardInfo';

afterEach(() => jest.restoreAllMocks());

const getState = () =>
  ({ dashboardInfo: { id: 1, metadata: {} } }) as RootState;

test('successful cross-filter scoping save refreshes dashboard version history', async () => {
  const request = jest.spyOn(SupersetClient, 'request').mockResolvedValue(
    new Response(
      JSON.stringify({
        result: { json_metadata: '{}' },
        last_modified_time: 123,
      }),
      { status: 200 },
    ),
  );
  const dispatch = jest.fn();

  await saveChartConfiguration({})(dispatch, getState);

  expect(request).toHaveBeenCalledWith(
    expect.objectContaining({
      method: 'PUT',
      endpoint: '/api/v1/dashboard/1',
    }),
  );
  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({ type: SAVE_CHART_CONFIG_COMPLETE }),
  );
  expect(dispatch).toHaveBeenCalledWith(dashboardSaveSucceeded(1));
});

test('failed cross-filter scoping save does not refresh dashboard version history', async () => {
  jest
    .spyOn(SupersetClient, 'request')
    .mockRejectedValue(new Error('save failed'));
  const dispatch = jest.fn();

  await saveChartConfiguration({})(dispatch, getState);

  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({ type: SAVE_CHART_CONFIG_FAIL }),
  );
  expect(dispatch).not.toHaveBeenCalledWith(dashboardSaveSucceeded(1));
});

const PROHIBITED =
  'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".';

const refusal = () =>
  new Response(
    JSON.stringify({
      errors: [
        {
          code: 'auto_refresh_prohibited',
          field: 'json_metadata.refresh_frequency',
          message: PROHIBITED,
        },
      ],
      message: { 'json_metadata.refresh_frequency': [PROHIBITED] },
    }),
    { status: 422, statusText: 'UNPROCESSABLE ENTITY' },
  );

const serverError = () =>
  new Response(JSON.stringify({ message: 'Fatal error' }), {
    status: 500,
    statusText: 'INTERNAL SERVER ERROR',
  });

const toast = (text: string) =>
  expect.objectContaining({
    type: ADD_TOAST,
    payload: expect.objectContaining({ text }),
  });

const settingsState = () =>
  ({
    dashboardInfo: { id: 1, metadata: {}, crossFiltersEnabled: true },
  }) as unknown as RootState;

test('refused cross-filter scoping save shows the server reason', async () => {
  jest.spyOn(SupersetClient, 'request').mockRejectedValue(refusal());
  const dispatch = jest.fn();

  await saveChartConfiguration({})(dispatch, getState);

  expect(dispatch).toHaveBeenCalledWith(
    toast(`Sorry, there was an error saving this dashboard: ${PROHIBITED}`),
  );
});

test('cross-filter scoping save keeps the generic toast on a server error', async () => {
  jest.spyOn(SupersetClient, 'request').mockRejectedValue(serverError());
  const dispatch = jest.fn();

  await saveChartConfiguration({})(dispatch, getState);

  expect(dispatch).toHaveBeenCalledWith(
    toast('Failed to save cross-filter scoping'),
  );
});

test('refused cross-filters setting save shows the server reason', async () => {
  jest.spyOn(SupersetClient, 'request').mockRejectedValue(refusal());
  const dispatch = jest.fn();

  await expect(
    saveCrossFiltersSetting(false)(dispatch, settingsState),
  ).rejects.toBeDefined();

  expect(dispatch).toHaveBeenCalledWith(
    toast(`Sorry, there was an error saving this dashboard: ${PROHIBITED}`),
  );
});

test('cross-filters setting save keeps the generic toast on a server error', async () => {
  jest.spyOn(SupersetClient, 'request').mockRejectedValue(serverError());
  const dispatch = jest.fn();

  await expect(
    saveCrossFiltersSetting(false)(dispatch, settingsState),
  ).rejects.toBeDefined();

  expect(dispatch).toHaveBeenCalledWith(
    toast('Failed to save cross-filters setting'),
  );
});

test('refused filter bar orientation save shows the server reason, not the status text', async () => {
  jest.spyOn(SupersetClient, 'request').mockRejectedValue(refusal());
  const dispatch = jest.fn();

  await expect(
    saveFilterBarOrientation(FilterBarOrientation.Horizontal)(
      dispatch,
      settingsState,
    ),
  ).rejects.toBeDefined();

  expect(dispatch).toHaveBeenCalledWith(
    toast(`Sorry, there was an error saving this dashboard: ${PROHIBITED}`),
  );
});

test('partial settings echoes keep the latest colors and viewer policy', async () => {
  const state = settingsState();
  state.dashboardState = {
    ...state.dashboardState,
    editMode: true,
    hasUnsavedChanges: true,
  };
  const saved = {
    auto_refresh_policy: { auto_refresh_allowed: false },
    refresh_frequency: 0,
    timed_refresh_immune_slices: [1],
  };
  const updates: unknown[] = [];
  jest
    .spyOn(SupersetClient, 'request')
    .mockImplementation(async ({ jsonPayload }) => {
      if (!jsonPayload || typeof jsonPayload === 'string') {
        throw new Error('Expected dashboard metadata in the PUT payload');
      }
      updates.push(JSON.parse(String(jsonPayload.json_metadata)));
      state.dashboardInfo.metadata = {
        ...state.dashboardInfo.metadata,
        ...saved,
        map_label_colors: { A: '#abcdef' },
      };
      return new Response(
        JSON.stringify({ result: jsonPayload, last_modified_time: 123 }),
        { status: 200 },
      );
    });
  const dispatch = jest.fn(action => {
    state.dashboardState = dashboardStateReducer(
      {
        editMode: state.dashboardState.editMode,
        hasUnsavedChanges: state.dashboardState.hasUnsavedChanges,
      },
      action,
    ) as RootState['dashboardState'];
    state.dashboardInfo = dashboardInfoReducer(
      state.dashboardInfo,
      action,
    ) as RootState['dashboardInfo'];
    return action;
  });
  for (const save of [
    saveChartConfiguration({ chartConfiguration: {} }),
    saveFilterBarOrientation(FilterBarOrientation.Horizontal),
    saveCrossFiltersSetting(false),
  ]) {
    state.dashboardInfo.metadata = {
      ...state.dashboardInfo.metadata,
      ...saved,
    };
    await save(dispatch, () => state);
    expect(state.dashboardInfo.metadata).toMatchObject({
      ...saved,
      map_label_colors: { A: '#abcdef' },
    });
    expect(state.dashboardState.hasUnsavedChanges).toBe(true);
    expect(
      getAllowedRefreshOptions(
        state.dashboardInfo.metadata.auto_refresh_policy,
      ),
    ).toEqual([]);
  }
  expect(updates).toEqual([
    { chart_configuration: {} },
    { filter_bar_orientation: FilterBarOrientation.Horizontal },
    { cross_filters_enabled: false },
  ]);
});
