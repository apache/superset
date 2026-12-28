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
import {
  Behavior,
  ChartMetadata,
  JsonResponse,
  SupersetClient,
  getChartMetadataRegistry,
  getLabelsColorMap,
  isFeatureEnabled,
} from '@superset-ui/core';
import { createMemoryHistory } from 'history';
import {
  hydrateDashboard,
  HydrateDashboardData,
} from 'src/dashboard/actions/hydrate';
import { createStore, applyMiddleware } from 'redux';
import thunk from 'redux-thunk';
import dashboardStateReducer from 'src/dashboard/reducers/dashboardState';
import {
  undoLayoutAction,
  UPDATE_COMPONENTS_PARENTS_LIST,
} from 'src/dashboard/actions/dashboardLayout';
import { waitFor } from 'spec/helpers/testing-library';

import {
  SAVE_DASHBOARD_STARTED,
  saveDashboardRequest,
  SET_OVERRIDE_CONFIRM,
  SET_COPY_REFRESH_ADJUST,
  SET_COPY_ADJUST_CONFIRM,
  fetchCharts,
  onRefresh,
  ON_FILTERS_REFRESH,
  ON_REFRESH,
  ON_REFRESH_SUCCESS,
  TOGGLE_FAVE_STAR,
  TOGGLE_PUBLISHED,
  fetchFaveStar,
  saveFaveStar,
  savePublished,
  addSliceToDashboard,
  SET_UNSAVED_CHANGES,
  SAVE_DASHBOARD_FINISHED,
  SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE,
  SET_DASHBOARD_LABELS_COLORMAP_SYNCED,
  SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCED,
  ensureSyncedLabelsColorMap,
  ensureSyncedSharedLabelsColors,
  resumeDeferredColorRetry,
  persistDashboardLabelsColor,
} from 'src/dashboard/actions/dashboardState';
import dashboardInfoReducer from 'src/dashboard/reducers/dashboardInfo';
import { FilterBarOrientation } from 'src/dashboard/types';
import {
  DASHBOARD_INFO_UPDATED,
  saveFilterBarOrientation,
} from 'src/dashboard/actions/dashboardInfo';
import { getAllowedRefreshOptions } from '../components/RefreshFrequency';
import { refreshChart } from 'src/components/Chart/chartAction';
import undoableLayoutReducer from 'src/dashboard/reducers/undoableDashboardLayout';
import { ADD_TOAST } from 'src/components/MessageToasts/actions';
import { ToastType } from 'src/components/MessageToasts/types';
import {
  DASHBOARD_GRID_ID,
  SAVE_TYPE_OVERWRITE,
  SAVE_TYPE_OVERWRITE_CONFIRMED,
  SAVE_TYPE_NEWDASHBOARD,
  SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
} from 'src/dashboard/util/constants';
import {
  filterId,
  sliceEntitiesForDashboard as sliceEntities,
} from 'spec/fixtures/mockSliceEntities';
import { emptyFilters } from 'spec/fixtures/mockDashboardFilters';
import mockDashboardData from 'spec/fixtures/mockDashboardData';
import { getCrossFiltersConfiguration } from 'src/dashboard/util/crossFilters';
import type { DashboardLayout, RootState } from 'src/dashboard/types';
import { navigateTo, navigateWithState } from 'src/utils/navigationUtils';
import { onDeferred } from 'src/core/deferredWrites';

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  isFeatureEnabled: jest.fn(),
}));

jest.mock('src/components/Chart/chartAction', () => ({
  addChart: jest.fn(() => ({ type: 'MOCK_ADD_CHART' })),
  refreshChart: jest.fn(() => () => Promise.resolve()),
}));

jest.mock('src/utils/navigationUtils', () => ({
  navigateTo: jest.fn(),
  navigateWithState: jest.fn(),
}));

const mockIsFeatureEnabled = isFeatureEnabled as jest.Mock;
const mockNavigateTo = navigateTo as jest.Mock;
const mockNavigateWithState = navigateWithState as jest.Mock;

const mockState = {
  dashboardState: {
    sliceIds: [filterId],
    hasUnsavedChanges: true,
  },
  dashboardInfo: {
    metadata: {
      color_scheme: 'supersetColors',
    },
  },
  sliceEntities,
  dashboardFilters: emptyFilters,
  dashboardLayout: {
    past: [],
    present: mockDashboardData.positions,
    future: {},
  },
  charts: {},
};
const newDashboardData = mockDashboardData;

let postStub: jest.SpyInstance;
let getStub: jest.SpyInstance;
let putStub: jest.SpyInstance;
const updatedCss = '.updated_css_value {\n  color: black;\n}';

beforeEach(() => {
  postStub = jest
    .spyOn(SupersetClient, 'post')
    .mockResolvedValue('the value you want to return' as any);
  getStub = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      result: {
        ...mockDashboardData,
        css: updatedCss,
      },
    },
  } as any);
  putStub = jest.spyOn(SupersetClient, 'put').mockResolvedValue({
    json: {
      result: mockDashboardData,
    },
  } as any);
});
afterEach(() => {
  postStub.mockRestore();
  getStub.mockRestore();
  putStub.mockRestore();
});

function setup(stateOverrides: Record<string, unknown> = {}) {
  const state = { ...mockState, ...stateOverrides };
  const getState = jest.fn(() => state) as unknown as () => any;
  const dispatch = jest.fn();
  return { getState, dispatch, state };
}

test('adding a semantic Table chart refreshes its source without reloading the dashboard', async () => {
  const sourceKey = '2__semantic_view';
  const state = {
    dashboardInfo: { id: 1 },
    datasources: {},
    sliceEntities: {
      slices: {
        2: {
          slice_id: 2,
          form_data: { datasource: sourceKey, viz_type: 'table' },
        },
      },
    },
  } as unknown as RootState;
  const getState = () => state;
  const dispatch: jest.Mock = jest.fn(action =>
    typeof action === 'function' ? action(dispatch, getState) : action,
  );
  getStub.mockResolvedValue({
    json: {
      id: 2,
      uid: 'provider-source-identity',
      type: 'semantic_view',
      columns: [{ column_name: 'country', is_dttm: false }],
    },
  } as unknown as JsonResponse);

  await addSliceToDashboard(2)(dispatch, getState);

  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: 'UPDATE_DASHBOARD_SEMANTIC_DATASET',
      dashboardId: 1,
      sourceKey,
      dataset: expect.objectContaining({ uid: sourceKey }),
    }),
  );
  expect(mockNavigateTo).not.toHaveBeenCalled();
});

test('refreshes the proven semantic snapshot after a saved schema change', async () => {
  const dashboardId = 1;
  const { getState, dispatch } = setup();
  const source = {
    uid: '2__semantic_view',
    type: 'semantic_view',
    columns: [{ column_name: 'event_time', is_dttm: true }],
  };
  putStub.mockResolvedValue({
    json: {
      result: { ...mockDashboardData, json_metadata: '{}' },
      last_modified_time: 0,
    },
  } as unknown as JsonResponse);
  getStub.mockResolvedValue({
    json: { result: [source] },
  } as unknown as JsonResponse);

  await saveDashboardRequest(
    newDashboardData,
    dashboardId,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);
  await waitFor(() =>
    expect(dispatch).toHaveBeenCalledWith(
      expect.objectContaining({
        type: 'REPLACE_DASHBOARD_SEMANTIC_DATASETS',
        dashboardId,
        datasets: [source],
      }),
    ),
  );
  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: 'REPLACE_DASHBOARD_SEMANTIC_DATASETS',
      dashboardId,
      datasets: null,
    }),
  );
});

test('omitted semantic source replaces old snapshot with an empty one', async () => {
  const { getState, dispatch } = setup();
  putStub.mockResolvedValue({
    json: {
      result: { ...mockDashboardData, json_metadata: '{}' },
      last_modified_time: 0,
    },
  } as unknown as JsonResponse);
  getStub.mockResolvedValue({
    json: { result: [] },
  } as unknown as JsonResponse);

  await saveDashboardRequest(
    newDashboardData,
    1,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);
  await waitFor(() =>
    expect(dispatch).toHaveBeenCalledWith(
      expect.objectContaining({
        type: 'REPLACE_DASHBOARD_SEMANTIC_DATASETS',
        dashboardId: 1,
        datasets: [],
      }),
    ),
  );
});

test('failed post-save dataset fetch settles with no proven columns', async () => {
  const { getState, dispatch } = setup();
  putStub.mockResolvedValue({
    json: {
      result: { ...mockDashboardData, json_metadata: '{}' },
      last_modified_time: 0,
    },
  } as unknown as JsonResponse);
  getStub.mockRejectedValue(new Error('datasets unavailable'));

  await saveDashboardRequest(
    newDashboardData,
    1,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);
  await waitFor(() =>
    expect(
      dispatch.mock.calls.filter(
        ([action]) => action.type === 'REPLACE_DASHBOARD_SEMANTIC_DATASETS',
      ),
    ).toHaveLength(2),
  );
  expect(
    dispatch.mock.calls.filter(
      ([action]) => action.type === 'REPLACE_DASHBOARD_SEMANTIC_DATASETS',
    )[1][0],
  ).toEqual(
    expect.objectContaining({
      dashboardId: 1,
      datasets: [],
      isRefreshStart: false,
    }),
  );
});
const findDangerToast = (dispatch: jest.Mock) =>
  dispatch.mock.calls
    .map(call => call[0])
    .find(
      action =>
        action?.type === ADD_TOAST &&
        action.payload.toastType === ToastType.Danger,
    );

test('should dispatch UPDATE_COMPONENTS_PARENTS_LIST action', () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: false },
  });
  const thunk = saveDashboardRequest(newDashboardData, 1, 'save_dash');
  thunk(dispatch, getState);
  expect(dispatch.mock.calls.length).toBe(2);
  expect(dispatch.mock.calls[0][0].type).toBe(UPDATE_COMPONENTS_PARENTS_LIST);
  expect(dispatch.mock.calls[1][0].type).toBe(SAVE_DASHBOARD_STARTED);
});

test('should post dashboard data with updated redux state', () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: false },
  });

  // start with mockDashboardData, it didn't have parents attr
  expect(
    (newDashboardData.positions[DASHBOARD_GRID_ID] as any).parents,
  ).not.toBeDefined();

  // mock redux work: dispatch an event, cause modify redux state
  const mockParentsList = ['ROOT_ID'];
  dispatch.mockImplementation(() => {
    (mockState.dashboardLayout.present[DASHBOARD_GRID_ID] as any).parents =
      mockParentsList;
  });

  // call saveDashboardRequest, it should post dashboard data with updated
  // layout object (with parents attribute)
  const thunk = saveDashboardRequest(newDashboardData, 1, 'save_dash');
  thunk(dispatch, getState);
  expect(postStub.mock.calls.length).toBe(1);
  const [[{ jsonPayload }]] = postStub.mock.calls;
  const parsedJsonMetadata = JSON.parse(jsonPayload.json_metadata);
  expect(parsedJsonMetadata.positions[DASHBOARD_GRID_ID].parents).toStrictEqual(
    mockParentsList,
  );
});

function enableConfirmDashboardDiff() {
  mockIsFeatureEnabled.mockImplementation(
    (feature: string) => feature === 'CONFIRM_DASHBOARD_DIFF',
  );
}

function restoreFeatureFlagMock() {
  mockIsFeatureEnabled.mockRestore();
}

test('dispatches SET_OVERRIDE_CONFIRM when an inspect value has diff', async () => {
  enableConfirmDashboardDiff();
  try {
    const id = 192;
    const { getState, dispatch } = setup();
    const thunk = saveDashboardRequest(
      newDashboardData,
      id,
      SAVE_TYPE_OVERWRITE,
    );
    thunk(dispatch, getState);
    expect(getStub.mock.calls.length).toBe(1);
    expect(postStub.mock.calls.length).toBe(0);
    await waitFor(() =>
      expect(dispatch.mock.calls[2][0].type).toBe(SET_OVERRIDE_CONFIRM),
    );
    expect(dispatch.mock.calls[2][0].overwriteConfirmMetadata.dashboardId).toBe(
      id,
    );
  } finally {
    restoreFeatureFlagMock();
  }
});

test('should post dashboard data with after confirm the overwrite values', async () => {
  enableConfirmDashboardDiff();
  try {
    const id = 192;
    const { getState, dispatch } = setup();
    const confirmedDashboardData = {
      ...newDashboardData,
      css: updatedCss,
    };
    const thunk = saveDashboardRequest(
      confirmedDashboardData,
      id,
      SAVE_TYPE_OVERWRITE_CONFIRMED,
    );
    thunk(dispatch, getState);
    expect(getStub.mock.calls.length).toBe(0);
    expect(postStub.mock.calls.length).toBe(0);
    await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
    const [[{ body }]] = putStub.mock.calls;
    expect(body).toBe(JSON.stringify(confirmedDashboardData));
  } finally {
    restoreFeatureFlagMock();
  }
});

test('warns about the overwrite values when a diff is detected', async () => {
  enableConfirmDashboardDiff();
  try {
    const { getState, dispatch } = setup();
    const thunk = saveDashboardRequest(
      newDashboardData,
      192,
      SAVE_TYPE_OVERWRITE,
    );
    thunk(dispatch, getState);
    await waitFor(() =>
      expect(findDangerToast(dispatch)?.payload.text).toBe(
        'Please confirm the overwrite values.',
      ),
    );
    expect(putStub.mock.calls.length).toBe(0);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('reports the actual error when the overwrite precheck fails', async () => {
  enableConfirmDashboardDiff();
  try {
    getStub.mockRestore();
    getStub = jest
      .spyOn(SupersetClient, 'get')
      .mockRejectedValue(new Error('precheck exploded'));
    const { getState, dispatch } = setup();
    const thunk = saveDashboardRequest(
      newDashboardData,
      192,
      SAVE_TYPE_OVERWRITE,
    );
    thunk(dispatch, getState);
    await waitFor(() =>
      expect(findDangerToast(dispatch)?.payload.text).toContain(
        'precheck exploded',
      ),
    );
    expect(putStub.mock.calls.length).toBe(0);
  } finally {
    restoreFeatureFlagMock();
  }
});

function disableConfirmDashboardDiff() {
  mockIsFeatureEnabled.mockImplementation(() => false);
}

test('never runs the overwrite precheck', async () => {
  disableConfirmDashboardDiff();
  try {
    const { getState, dispatch } = setup();
    const thunk = saveDashboardRequest(
      newDashboardData,
      192,
      SAVE_TYPE_OVERWRITE,
    );
    thunk(dispatch, getState);
    await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
    expect(getStub).not.toHaveBeenCalledWith(
      expect.objectContaining({ endpoint: '/api/v1/dashboard/192' }),
    );
  } finally {
    restoreFeatureFlagMock();
  }
});

test('sends viewers as an id array on overwrite when provided', async () => {
  disableConfirmDashboardDiff();
  try {
    const { getState, dispatch } = setup();
    saveDashboardRequest(
      { ...newDashboardData, viewers: [{ id: 3 }, { id: 4 }] },
      192,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState);
    await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
    const body = JSON.parse(putStub.mock.calls[0][0].body);
    expect(body.viewers).toEqual([3, 4]);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('sends an empty viewers array on overwrite to clear viewers', async () => {
  disableConfirmDashboardDiff();
  try {
    const { getState, dispatch } = setup();
    saveDashboardRequest(
      { ...newDashboardData, viewers: [] },
      192,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState);
    await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
    const body = JSON.parse(putStub.mock.calls[0][0].body);
    expect(body.viewers).toEqual([]);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('omits viewers on overwrite when not provided', async () => {
  disableConfirmDashboardDiff();
  try {
    const { getState, dispatch } = setup();
    saveDashboardRequest(
      newDashboardData,
      192,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState);
    await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
    const body = JSON.parse(putStub.mock.calls[0][0].body);
    expect(body).not.toHaveProperty('viewers');
  } finally {
    restoreFeatureFlagMock();
  }
});

test('omits tags on overwrite when tagging is turned off', async () => {
  disableConfirmDashboardDiff();
  try {
    const { getState, dispatch } = setup();
    saveDashboardRequest(
      { ...newDashboardData, tags: [{ id: 5 }] },
      192,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState);
    await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
    const body = JSON.parse(putStub.mock.calls[0][0].body);
    // any array, even an empty one, replaces the stored custom tags
    expect(body).not.toHaveProperty('tags');
  } finally {
    restoreFeatureFlagMock();
  }
});

test('sends an empty tags array on overwrite to clear tags', async () => {
  mockIsFeatureEnabled.mockImplementation(
    (feature: string) => feature === 'TAGGING_SYSTEM',
  );
  try {
    const { getState, dispatch } = setup();
    saveDashboardRequest(
      { ...newDashboardData, tags: [] },
      192,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState);
    await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
    const body = JSON.parse(putStub.mock.calls[0][0].body);
    expect(body.tags).toEqual([]);
  } finally {
    restoreFeatureFlagMock();
  }
});

// An unexpected failure used to reach the overwrite-confirm handler,
// which reported it as "Please confirm the overwrite values." even with
// the feature flag off, hiding the real error.
test('reports the actual error when the update throws unexpectedly', async () => {
  disableConfirmDashboardDiff();
  try {
    putStub.mockRestore();
    putStub = jest.spyOn(SupersetClient, 'put').mockImplementation(() => {
      throw new Error('unexpected boom');
    });
    const { getState, dispatch } = setup();
    const thunk = saveDashboardRequest(
      newDashboardData,
      192,
      SAVE_TYPE_OVERWRITE,
    );
    thunk(dispatch, getState);
    await waitFor(() =>
      expect(findDangerToast(dispatch)?.payload.text).toContain(
        'unexpected boom',
      ),
    );
  } finally {
    restoreFeatureFlagMock();
  }
});

test('should navigate to the new dashboard after Save As', async () => {
  const newDashboardId = 999;
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });

  postStub.mockRestore();
  postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    response: new Response(),
    json: {
      result: {
        ...mockDashboardData,
        id: newDashboardId,
      },
    },
  });

  const thunk = saveDashboardRequest(
    newDashboardData,
    null as unknown as number,
    SAVE_TYPE_NEWDASHBOARD,
  );
  await thunk(dispatch, getState);

  await waitFor(() => expect(postStub.mock.calls.length).toBe(1));
  expect(mockNavigateTo).toHaveBeenCalledWith(`/dashboard/${newDashboardId}/`);
});

test('Save As sends the cross-filter config with the copy and leaves the source dashboard alone', async () => {
  const sourceDashboardId = 1;
  const vizType = 'interactive_test_chart';
  const chartLayoutItem = (chartId: number) => ({
    children: [],
    id: `CHART-${chartId}`,
    meta: { chartId, width: 4, height: 50 },
    parents: ['ROOT_ID', 'GRID_ID'],
    type: 'CHART',
  });
  const chart = (id: number) => ({ id, form_data: { viz_type: vizType } });
  // The stored chartsInScope values are stale on purpose, so the copy
  // only matches if the configuration is recomputed for the current state.
  const state = {
    ...mockState,
    dashboardInfo: {
      id: sourceDashboardId,
      metadata: {
        color_scheme: 'supersetColors',
        chart_configuration: {
          '1': {
            id: 1,
            crossFilters: {
              scope: { rootPath: ['ROOT_ID'], excluded: [2] },
              chartsInScope: [2],
            },
          },
          '2': {
            id: 2,
            crossFilters: { scope: 'global', chartsInScope: [] },
          },
        },
        global_chart_configuration: {
          scope: { rootPath: ['ROOT_ID'], excluded: [] },
          chartsInScope: [],
        },
      },
    },
    dashboardLayout: {
      past: [],
      present: {
        'CHART-1': chartLayoutItem(1),
        'CHART-2': chartLayoutItem(2),
      },
      future: {},
    },
    charts: { 1: chart(1), 2: chart(2) },
  };
  const getState = jest.fn(() => state) as unknown as () => any;
  const dispatch: jest.Mock = jest.fn(action =>
    typeof action === 'function' ? action(dispatch, getState) : action,
  );
  getChartMetadataRegistry().registerValue(
    vizType,
    new ChartMetadata({
      name: 'interactive test chart',
      thumbnail: '.png',
      behaviors: [Behavior.InteractiveChart],
    }),
  );
  const requestStub = jest
    .spyOn(SupersetClient, 'request')
    .mockResolvedValue({ json: { result: {} } } as any);
  try {
    postStub.mockRestore();
    postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
      json: { result: { id: 999, last_modified_time: 0 } },
    } as any);

    await saveDashboardRequest(
      { ...newDashboardData, duplicate_slices: true },
      sourceDashboardId,
      SAVE_TYPE_NEWDASHBOARD,
    )(dispatch, getState);

    await waitFor(() => expect(mockNavigateTo).toHaveBeenCalled());
    expect(
      dispatch.mock.calls.some(
        ([action]) => action?.type === 'SAVE_CHART_CONFIG_BEGIN',
      ),
    ).toBe(false);
    expect(requestStub).not.toHaveBeenCalled();
    expect(putStub).not.toHaveBeenCalled();
    const [[{ endpoint, jsonPayload }]] = postStub.mock.calls;
    expect(endpoint).toBe(`/api/v1/dashboard/${sourceDashboardId}/copy/`);
    const metadata = JSON.parse(jsonPayload.json_metadata);
    const { chartConfiguration, globalChartConfiguration } =
      getCrossFiltersConfiguration(
        state.dashboardLayout.present as any,
        state.dashboardInfo.metadata as any,
        state.charts as any,
      );
    expect(metadata.chart_configuration).toEqual(chartConfiguration);
    expect(metadata.global_chart_configuration).toEqual(
      globalChartConfiguration,
    );
    expect(metadata.chart_configuration).toEqual({
      '1': {
        id: 1,
        crossFilters: {
          scope: { rootPath: ['ROOT_ID'], excluded: [2] },
          chartsInScope: [],
        },
      },
      '2': {
        id: 2,
        crossFilters: { scope: 'global', chartsInScope: [1] },
      },
    });
    expect(metadata.global_chart_configuration.chartsInScope).toEqual([1, 2]);
  } finally {
    requestStub.mockRestore();
    getChartMetadataRegistry().remove(vizType);
  }
});

test('asks before a Save As that would adjust time ranges', async () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });
  const adjustments = [
    {
      kind: 'filter_default',
      dashboard: 'Copy',
      name: 'Date',
      field: 'default',
      old: null,
      new: 'DATEADD(DATETIME("today"), -14, day) : today',
      old_label: 'No filter',
      new_label: 'Last 14 days',
    },
  ];
  mockNavigateTo.mockClear();
  postStub.mockRestore();
  postStub = jest.spyOn(SupersetClient, 'post').mockRejectedValue(
    new Response(
      JSON.stringify({
        message: "The dashboard time ranges don't fit",
        time_range_adjustments: adjustments,
        time_range_adjustments_fingerprint: 'fingerprint-1',
      }),
      { status: 422 },
    ),
  );

  await saveDashboardRequest(
    newDashboardData,
    7,
    SAVE_TYPE_NEWDASHBOARD,
  )(dispatch, getState);

  await waitFor(() =>
    expect(dispatch).toHaveBeenCalledWith({
      type: SET_COPY_ADJUST_CONFIRM,
      copyAdjustConfirmMetadata: {
        dashboardId: 7,
        data: newDashboardData,
        adjustments,
        fingerprint: 'fingerprint-1',
        changed: false,
      },
    }),
  );
  expect(postStub.mock.calls[0][0].jsonPayload).not.toHaveProperty(
    'adjust_time_ranges',
  );
  expect(mockNavigateTo).not.toHaveBeenCalled();
  expect(
    dispatch.mock.calls.some(
      ([action]) => action?.payload?.toastType === ToastType.Danger,
    ),
  ).toBe(false);
});

test('sends the time range consent on a confirmed Save As', async () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });
  postStub.mockRestore();
  postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    json: { result: { id: 8 } },
  } as any);

  await saveDashboardRequest(
    newDashboardData,
    7,
    SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
    'fingerprint-1',
  )(dispatch, getState);

  expect(postStub.mock.calls[0][0].endpoint).toBe('/api/v1/dashboard/7/copy/');
  expect(postStub.mock.calls[0][0].jsonPayload).toMatchObject({
    adjust_time_ranges: true,
    time_range_adjustments_fingerprint: 'fingerprint-1',
  });
  await waitFor(() =>
    expect(mockNavigateTo).toHaveBeenCalledWith('/dashboard/8/'),
  );
});

test('asks again when a confirmed Save As needs different changes', async () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });
  mockNavigateTo.mockClear();
  postStub.mockRestore();
  postStub = jest.spyOn(SupersetClient, 'post').mockRejectedValue(
    new Response(
      JSON.stringify({
        message: "The dashboard time ranges don't fit",
        time_range_adjustments: [],
        time_range_adjustments_fingerprint: 'fingerprint-2',
      }),
      { status: 422 },
    ),
  );

  await saveDashboardRequest(
    newDashboardData,
    7,
    SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
    'fingerprint-1',
  )(dispatch, getState);

  await waitFor(() =>
    expect(dispatch).toHaveBeenCalledWith(
      expect.objectContaining({
        type: SET_COPY_ADJUST_CONFIRM,
        copyAdjustConfirmMetadata: expect.objectContaining({
          fingerprint: 'fingerprint-2',
          changed: true,
        }),
      }),
    ),
  );
  expect(mockNavigateTo).not.toHaveBeenCalled();
});

// `navigateWithState` regression for the
// dashboard-properties-changed save path. Two assertions in one shape:
//   (a) the emitted path is router-relative (`/dashboard/<id>/`), not
//       the pre-migration `/superset/dashboard/<id>/` literal that under
//       subdirectory deployment would double-prefix to
//       `/superset/superset/dashboard/<id>/`;
//   (b) the `event: 'dashboard_properties_changed'` history-state arg is
//       preserved verbatim. A previous attempt to swap `navigateWithState`
//       for a plain `navigateTo` would silently drop this state object and
//       the dashboard would lose its post-save UX cue.
test('saves dashboard properties via navigateWithState with state preserved', async () => {
  const updatedId = 777;
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });

  mockNavigateWithState.mockClear();
  putStub.mockRestore();
  putStub = jest.spyOn(SupersetClient, 'put').mockResolvedValue({
    json: {
      result: { ...mockDashboardData, id: updatedId, slug: null },
      last_modified_time: 0,
    },
  } as any);

  const thunk = saveDashboardRequest(
    newDashboardData,
    updatedId,
    SAVE_TYPE_OVERWRITE,
  );
  await thunk(dispatch, getState);

  await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
  await waitFor(() => expect(mockNavigateWithState).toHaveBeenCalled());

  expect(mockNavigateWithState).toHaveBeenCalledWith(
    `/dashboard/${updatedId}/`,
    { event: 'dashboard_properties_changed' },
  );
});

// Regression for the reserved-URL-character slug redirect. When the
// submitted slug starts with a reserved character (e.g. `?` or `/`), the
// backend sanitizes it out of the persisted slug
// (BaseDashboardSchema.post_load strips `[^\w\-]`). The post-save redirect
// must therefore be built from the sanitized slug returned in the PUT
// response, not the raw slug the user submitted, or the first render lands
// on a malformed/blank URL (a later reload works because it reads the
// stored, sanitized slug).
test('redirects using the sanitized slug from the PUT response, not the raw submitted slug', async () => {
  const updatedId = 778;
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });

  mockNavigateWithState.mockClear();
  putStub.mockRestore();
  putStub = jest.spyOn(SupersetClient, 'put').mockResolvedValue({
    json: {
      result: { ...mockDashboardData, id: updatedId, slug: 'test' },
      last_modified_time: 0,
    },
  } as any);

  const thunk = saveDashboardRequest(
    { ...newDashboardData, slug: '?test' },
    updatedId,
    SAVE_TYPE_OVERWRITE,
  );
  await thunk(dispatch, getState);

  await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
  await waitFor(() => expect(mockNavigateWithState).toHaveBeenCalled());

  expect(mockNavigateWithState).toHaveBeenCalledWith('/dashboard/test/', {
    event: 'dashboard_properties_changed',
  });
});

// Regression companion: when the PUT response carries no usable slug
// (e.g. a slug composed solely of reserved characters, which
// BaseDashboardSchema.post_load sanitizes down to an empty string rather
// than null), the redirect must fall back to the dashboard id rather
// than emitting `/dashboard//` or echoing the raw submitted slug.
test('redirects using the id when the PUT response slug is empty', async () => {
  const updatedId = 779;
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });

  mockNavigateWithState.mockClear();
  putStub.mockRestore();
  putStub = jest.spyOn(SupersetClient, 'put').mockResolvedValue({
    json: {
      result: { ...mockDashboardData, id: updatedId, slug: '' },
      last_modified_time: 0,
    },
  } as any);

  const thunk = saveDashboardRequest(
    { ...newDashboardData, slug: '?' },
    updatedId,
    SAVE_TYPE_OVERWRITE,
  );
  await thunk(dispatch, getState);

  await waitFor(() => expect(putStub.mock.calls.length).toBe(1));
  await waitFor(() => expect(mockNavigateWithState).toHaveBeenCalled());

  expect(mockNavigateWithState).toHaveBeenCalledWith(
    `/dashboard/${updatedId}/`,
    { event: 'dashboard_properties_changed' },
  );
});

// Exercise the shared mapping through the thunk. Both Superset JSON errors
// and non-JSON proxy/WAF responses preserve the authoritative HTTP status.
test('maps a non-JSON 403 save failure to the permission toast', async () => {
  const { getState, dispatch } = setup();
  putStub.mockRestore();
  putStub = jest.spyOn(SupersetClient, 'put').mockRejectedValue(
    new Response(
      '<html><head><title>403 Forbidden</title></head><body>Forbidden</body></html>',
      {
        status: 403,
        statusText: 'Forbidden',
        headers: { 'Content-Type': 'text/html' },
      },
    ),
  );

  const thunk = saveDashboardRequest(
    newDashboardData,
    192,
    SAVE_TYPE_OVERWRITE,
  );
  await thunk(dispatch, getState);

  await waitFor(() =>
    expect(findDangerToast(dispatch)?.payload.text).toBe(
      'You do not have permission to edit this dashboard',
    ),
  );
});

test('maps a Superset JSON 403 save failure to the permission-denied toast', async () => {
  const { getState, dispatch } = setup();
  putStub.mockRestore();
  putStub = jest.spyOn(SupersetClient, 'put').mockRejectedValue(
    new Response(JSON.stringify({ message: 'Forbidden' }), {
      status: 403,
      statusText: 'FORBIDDEN',
    }),
  );

  const thunk = saveDashboardRequest(
    newDashboardData,
    192,
    SAVE_TYPE_OVERWRITE,
  );
  await thunk(dispatch, getState);

  await waitFor(() =>
    expect(findDangerToast(dispatch)?.payload.text).toBe(
      'You do not have permission to edit this dashboard',
    ),
  );
});

test('fetchCharts returns a Promise that resolves after all refreshes', async () => {
  (refreshChart as jest.Mock).mockClear();
  const { getState } = setup({
    dashboardInfo: {
      metadata: {},
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    return action;
  };
  const chartIds = [1, 2];
  const promise = fetchCharts(chartIds, false, 0, 10)(dispatch, getState);
  await promise;

  expect(refreshChart).toHaveBeenCalledTimes(chartIds.length);
});

test('fetchCharts resolves for staggered refreshes', async () => {
  jest.useFakeTimers();
  (refreshChart as jest.Mock).mockClear();
  const { getState } = setup({
    dashboardInfo: {
      metadata: { stagger_time: 1000, stagger_refresh: true },
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    return action;
  };
  const chartIds = [1, 2, 3];
  const promise = fetchCharts(chartIds, false, 1000, 10)(dispatch, getState);

  jest.runAllTimers();
  await promise;
  jest.useRealTimers();

  expect(refreshChart).toHaveBeenCalledTimes(chartIds.length);
});

test('fetchCharts fires each chart at evenly spaced staggered offsets', async () => {
  jest.useFakeTimers();
  (refreshChart as jest.Mock).mockClear();
  const { getState } = setup({
    dashboardInfo: {
      metadata: { stagger_time: 4000, stagger_refresh: true },
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    return action;
  };
  // refreshTime = max(interval, stagger_time) = 4000;
  // delay between charts = 4000 / (3 - 1) = 2000.
  const chartIds = [1, 2, 3];
  const promise = fetchCharts(chartIds, false, 4000, 10)(dispatch, getState);

  // First chart fires immediately (offset = delay * 0 = 0).
  jest.advanceTimersByTime(0);
  expect(refreshChart).toHaveBeenCalledTimes(1);
  expect((refreshChart as jest.Mock).mock.calls[0][0]).toBe(1);

  // Second chart fires one window later, at t = 2000.
  jest.advanceTimersByTime(2000);
  expect(refreshChart).toHaveBeenCalledTimes(2);
  expect((refreshChart as jest.Mock).mock.calls[1][0]).toBe(2);

  // Nothing fires in between windows.
  jest.advanceTimersByTime(1999);
  expect(refreshChart).toHaveBeenCalledTimes(2);

  // Last chart fires at t = refreshTime = 4000.
  jest.advanceTimersByTime(1);
  expect(refreshChart).toHaveBeenCalledTimes(3);
  expect((refreshChart as jest.Mock).mock.calls[2][0]).toBe(3);

  jest.runAllTimers();
  await promise;
  jest.useRealTimers();
});

test('fetchCharts skips a chart that starts loading before its staggered refresh and reports it to onSkipLoadingChart', async () => {
  jest.useFakeTimers();
  (refreshChart as jest.Mock).mockClear();
  const onSkipLoadingChart = jest.fn();
  const charts: Record<number, Record<string, number | null>> = {
    1: { chartUpdateStartTime: 1, chartUpdateEndTime: 2 },
    2: { chartUpdateStartTime: 1, chartUpdateEndTime: 2 },
  };
  const { getState } = setup({
    charts,
    dashboardInfo: {
      metadata: { stagger_time: 2000, stagger_refresh: true },
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    return action;
  };
  const promise = fetchCharts(
    [1, 2],
    true,
    2000,
    10,
    onSkipLoadingChart,
  )(dispatch, getState);

  jest.advanceTimersByTime(0);
  expect(refreshChart).toHaveBeenCalledTimes(1);
  expect((refreshChart as jest.Mock).mock.calls[0][0]).toBe(1);
  expect(onSkipLoadingChart).not.toHaveBeenCalled();

  charts[2] = { chartUpdateStartTime: Date.now(), chartUpdateEndTime: null };
  jest.runAllTimers();
  await promise;
  jest.useRealTimers();

  expect(refreshChart).toHaveBeenCalledTimes(1);
  expect(onSkipLoadingChart).toHaveBeenCalledTimes(1);
  expect(onSkipLoadingChart).toHaveBeenCalledWith(2);
});

test('fetchCharts refreshes a chart that has been loading for longer than the skip cap', async () => {
  jest.useFakeTimers();
  (refreshChart as jest.Mock).mockClear();
  const onSkipLoadingChart = jest.fn();
  const { getState } = setup({
    charts: {
      1: { chartUpdateStartTime: Date.now() - 61000, chartUpdateEndTime: null },
      2: { chartUpdateStartTime: Date.now() - 30000, chartUpdateEndTime: null },
    },
    dashboardInfo: {
      metadata: { stagger_time: 2000, stagger_refresh: true },
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    return action;
  };
  const promise = fetchCharts(
    [1, 2],
    true,
    2000,
    10,
    onSkipLoadingChart,
  )(dispatch, getState);

  jest.advanceTimersByTime(0);
  expect(refreshChart).toHaveBeenCalledTimes(1);
  expect((refreshChart as jest.Mock).mock.calls[0][0]).toBe(1);

  jest.runAllTimers();
  await promise;
  jest.useRealTimers();

  expect(refreshChart).toHaveBeenCalledTimes(1);
  expect(onSkipLoadingChart).toHaveBeenCalledWith(2);
});

test('fetchCharts rejects for staggered refreshes when any chart refresh fails', async () => {
  jest.useFakeTimers();
  (refreshChart as jest.Mock).mockClear();
  (refreshChart as jest.Mock).mockImplementation(
    (chartKey: number) => () =>
      chartKey === 2
        ? Promise.reject(new Error('refresh failed'))
        : Promise.resolve(),
  );
  const { getState } = setup({
    dashboardInfo: {
      metadata: { stagger_time: 1000, stagger_refresh: true },
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    return action;
  };
  const chartIds = [1, 2, 3];
  const promise = fetchCharts(chartIds, false, 1000, 10)(dispatch, getState);

  jest.runAllTimers();
  await expect(promise).rejects.toThrow('refresh failed');
  jest.useRealTimers();
  (refreshChart as jest.Mock).mockImplementation(() => () => Promise.resolve());
});

test('onRefresh dispatches success and filters refresh by default', async () => {
  const { getState } = setup({
    dashboardInfo: {
      metadata: {},
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatched: { type: string }[] = [];
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    dispatched.push(action as { type: string });
    return action;
  };

  await onRefresh([1], true, 0, 10)(dispatch as never);

  expect(dispatched.map(action => action.type)).toEqual(
    expect.arrayContaining([
      ON_REFRESH,
      ON_REFRESH_SUCCESS,
      ON_FILTERS_REFRESH,
    ]),
  );
});

test('onRefresh skips filter refresh when requested', async () => {
  const { getState } = setup({
    dashboardInfo: {
      metadata: {},
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatched: { type: string }[] = [];
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    dispatched.push(action as { type: string });
    return action;
  };

  await onRefresh([1], true, 0, 10, true)(dispatch as never);

  const dispatchedTypes = dispatched.map(action => action.type);
  expect(dispatchedTypes).toEqual(
    expect.arrayContaining([ON_REFRESH, ON_REFRESH_SUCCESS]),
  );
  expect(dispatchedTypes).not.toContain(ON_FILTERS_REFRESH);
});

test('onRefresh skips ON_REFRESH and filters refresh for lazy-loaded tabs', async () => {
  const { getState } = setup({
    dashboardInfo: {
      metadata: {},
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const dispatched: { type: string }[] = [];
  const dispatch = (action: unknown): unknown => {
    if (typeof action === 'function') {
      return (action as Function)(dispatch, getState);
    }
    dispatched.push(action as { type: string });
    return action;
  };

  await onRefresh([1], true, 0, 10, false, true)(dispatch as never);

  const dispatchedTypes = dispatched.map(action => action.type);
  expect(dispatchedTypes).toContain(ON_REFRESH_SUCCESS);
  expect(dispatchedTypes).not.toContain(ON_REFRESH);
  expect(dispatchedTypes).not.toContain(ON_FILTERS_REFRESH);
});

test('dispatches TOGGLE_FAVE_STAR when the dashboard ID still matches', async () => {
  const id = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  getStub.mockRestore();
  getStub = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: [{ value: true }] },
  } as unknown as JsonResponse);

  await fetchFaveStar(id)(dispatch, getState);

  expect(dispatch).toHaveBeenCalledTimes(1);
  expect(dispatch).toHaveBeenCalledWith({
    type: TOGGLE_FAVE_STAR,
    isStarred: true,
  });
});

test('fetchFaveStar: does NOT dispatch when the dashboard ID changed before the response resolved', async () => {
  const requestedId = 123;
  // User navigated to a different dashboard by the time the response comes back
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id: 456,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  getStub.mockRestore();
  getStub = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: [{ value: true }] },
  } as unknown as JsonResponse);

  await fetchFaveStar(requestedId)(dispatch, getState);

  expect(dispatch).not.toHaveBeenCalled();
});

test('fetchFaveStar: dispatches a danger toast on error when the dashboard ID still matches', async () => {
  const id = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  getStub.mockRestore();
  getStub = jest
    .spyOn(SupersetClient, 'get')
    .mockRejectedValue(new Error('network'));

  await fetchFaveStar(id)(dispatch, getState);

  expect(dispatch).toHaveBeenCalledTimes(1);
  expect(dispatch.mock.calls[0][0]).toEqual(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({
        toastType: ToastType.Danger,
      }),
    }),
  );
});

test('fetchFaveStar: does NOT dispatch a danger toast on error when the dashboard ID changed', async () => {
  const requestedId = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id: 456,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  getStub.mockRestore();
  getStub = jest
    .spyOn(SupersetClient, 'get')
    .mockRejectedValue(new Error('network'));

  await fetchFaveStar(requestedId)(dispatch, getState);

  expect(dispatch).not.toHaveBeenCalled();
});

test('does NOT dispatch a danger toast on 404 error when the dashboard ID still matches', async () => {
  const id = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  getStub.mockRestore();
  getStub = jest.spyOn(SupersetClient, 'get').mockRejectedValue(
    new Response(JSON.stringify({ message: 'Not found' }), {
      status: 404,
    }),
  );

  await fetchFaveStar(id)(dispatch, getState);

  expect(dispatch).not.toHaveBeenCalled();
});

test('dispatches a danger toast on a non-404 error Response when the dashboard ID still matches', async () => {
  const id = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  getStub.mockRestore();
  getStub = jest.spyOn(SupersetClient, 'get').mockRejectedValue(
    new Response(JSON.stringify({ message: 'Server error' }), {
      status: 500,
    }),
  );

  await fetchFaveStar(id)(dispatch, getState);

  expect(dispatch).toHaveBeenCalledTimes(1);
  expect(dispatch.mock.calls[0][0]).toEqual(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({
        toastType: ToastType.Danger,
      }),
    }),
  );
});

let deleteStub: jest.SpyInstance;

function setupDeleteStub() {
  deleteStub = jest
    .spyOn(SupersetClient, 'delete')
    .mockResolvedValue({} as unknown as JsonResponse);
}

function restoreDeleteStub() {
  deleteStub.mockRestore();
}

test('dispatches TOGGLE_FAVE_STAR when the dashboard ID still matches (starring)', async () => {
  setupDeleteStub();
  try {
    const id = 123;
    const { getState, dispatch } = setup({
      dashboardInfo: {
        id,
        metadata: { color_scheme: 'supersetColors' },
      },
    });

    postStub.mockRestore();
    postStub = jest
      .spyOn(SupersetClient, 'post')
      .mockResolvedValue({} as unknown as JsonResponse);

    await saveFaveStar(id, false)(dispatch, getState);

    expect(postStub).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenCalledWith({
      type: TOGGLE_FAVE_STAR,
      isStarred: true,
    });
  } finally {
    restoreDeleteStub();
  }
});

test('dispatches TOGGLE_FAVE_STAR when the dashboard ID still matches (unstarring)', async () => {
  setupDeleteStub();
  try {
    const id = 123;
    const { getState, dispatch } = setup({
      dashboardInfo: {
        id,
        metadata: { color_scheme: 'supersetColors' },
      },
    });

    await saveFaveStar(id, true)(dispatch, getState);

    expect(deleteStub).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenCalledWith({
      type: TOGGLE_FAVE_STAR,
      isStarred: false,
    });
  } finally {
    restoreDeleteStub();
  }
});

test('saveFaveStar: does NOT dispatch when the dashboard ID changed before the response resolved', async () => {
  setupDeleteStub();
  try {
    const requestedId = 123;
    // User navigated to a different dashboard by the time the response comes back
    const { getState, dispatch } = setup({
      dashboardInfo: {
        id: 456,
        metadata: { color_scheme: 'supersetColors' },
      },
    });

    postStub.mockRestore();
    postStub = jest
      .spyOn(SupersetClient, 'post')
      .mockResolvedValue({} as unknown as JsonResponse);

    await saveFaveStar(requestedId, false)(dispatch, getState);

    expect(postStub).toHaveBeenCalledTimes(1);
    expect(dispatch).not.toHaveBeenCalled();
  } finally {
    restoreDeleteStub();
  }
});

test('saveFaveStar: dispatches a danger toast on error when the dashboard ID still matches', async () => {
  setupDeleteStub();
  try {
    const id = 123;
    const { getState, dispatch } = setup({
      dashboardInfo: {
        id,
        metadata: { color_scheme: 'supersetColors' },
      },
    });

    postStub.mockRestore();
    postStub = jest
      .spyOn(SupersetClient, 'post')
      .mockRejectedValue(new Error('network'));

    await saveFaveStar(id, false)(dispatch, getState);

    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch.mock.calls[0][0]).toEqual(
      expect.objectContaining({
        type: ADD_TOAST,
        payload: expect.objectContaining({
          toastType: ToastType.Danger,
        }),
      }),
    );
  } finally {
    restoreDeleteStub();
  }
});

test('saveFaveStar: does NOT dispatch a danger toast on error when the dashboard ID changed', async () => {
  setupDeleteStub();
  try {
    const requestedId = 123;
    const { getState, dispatch } = setup({
      dashboardInfo: {
        id: 456,
        metadata: { color_scheme: 'supersetColors' },
      },
    });

    postStub.mockRestore();
    postStub = jest
      .spyOn(SupersetClient, 'post')
      .mockRejectedValue(new Error('network'));

    await saveFaveStar(requestedId, false)(dispatch, getState);

    expect(dispatch).not.toHaveBeenCalled();
  } finally {
    restoreDeleteStub();
  }
});

test('dispatches success toast and TOGGLE_PUBLISHED when the dashboard ID still matches', async () => {
  const id = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  putStub.mockRestore();
  putStub = jest
    .spyOn(SupersetClient, 'put')
    .mockResolvedValue({} as unknown as JsonResponse);

  await savePublished(id, true)(dispatch, getState);

  expect(dispatch).toHaveBeenCalledTimes(2);
  expect(dispatch.mock.calls[0][0]).toEqual(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({
        toastType: ToastType.Success,
      }),
    }),
  );
  expect(dispatch).toHaveBeenCalledWith({
    type: TOGGLE_PUBLISHED,
    isPublished: true,
  });
});

test('savePublished: does NOT dispatch when the dashboard ID changed before the response resolved', async () => {
  const requestedId = 123;
  // User navigated to a different dashboard by the time the response comes back
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id: 456,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  putStub.mockRestore();
  putStub = jest
    .spyOn(SupersetClient, 'put')
    .mockResolvedValue({} as unknown as JsonResponse);

  await savePublished(requestedId, true)(dispatch, getState);

  expect(putStub).toHaveBeenCalledTimes(1);
  expect(dispatch).not.toHaveBeenCalled();
});

test('savePublished: dispatches a danger toast on error when the dashboard ID still matches', async () => {
  const id = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  putStub.mockRestore();
  putStub = jest
    .spyOn(SupersetClient, 'put')
    .mockRejectedValue(new Error('forbidden'));

  await savePublished(id, true)(dispatch, getState);

  expect(dispatch).toHaveBeenCalledTimes(1);
  expect(dispatch.mock.calls[0][0]).toEqual(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({
        toastType: ToastType.Danger,
      }),
    }),
  );
});

test('savePublished: does NOT dispatch a danger toast on error when the dashboard ID changed', async () => {
  const requestedId = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: {
      id: 456,
      metadata: { color_scheme: 'supersetColors' },
    },
  });

  putStub.mockRestore();
  putStub = jest
    .spyOn(SupersetClient, 'put')
    .mockRejectedValue(new Error('forbidden'));

  await savePublished(requestedId, true)(dispatch, getState);

  expect(dispatch).not.toHaveBeenCalled();
});

test('savePublished shows the permission toast for a non-JSON 403', async () => {
  const id = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: { id, metadata: { color_scheme: 'supersetColors' } },
  });
  putStub.mockRejectedValue(
    new Response('<html><body>Forbidden</body></html>', {
      status: 403,
      headers: { 'Content-Type': 'text/html' },
    }),
  );

  await savePublished(id, true)(dispatch, getState);

  expect(dispatch).toHaveBeenCalledTimes(1);
  expect(dispatch.mock.calls[0][0]).toEqual(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({
        toastType: ToastType.Danger,
        text: 'You do not have permissions to edit this dashboard.',
      }),
    }),
  );
});

const permissionToast = 'You do not have permissions to edit this dashboard.';
test.each([
  [
    422,
    { message: 'Dashboard could not be updated.' },
    'Dashboard could not be updated.',
  ],
  [403, { message: 'Forbidden' }, permissionToast],
  [500, {}, permissionToast],
])(
  'savePublished failing with %i %j shows "%s"',
  async (status, body, text) => {
    const id = 123;
    const { getState, dispatch } = setup({
      dashboardInfo: { id, metadata: { color_scheme: 'supersetColors' } },
    });
    putStub.mockRejectedValue(new Response(JSON.stringify(body), { status }));

    await savePublished(id, true)(dispatch, getState);

    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch.mock.calls[0][0]).toEqual(
      expect.objectContaining({
        type: ADD_TOAST,
        payload: expect.objectContaining({
          toastType: ToastType.Danger,
          text,
        }),
      }),
    );
  },
);

const LIMITS_ENDPOINT = '/api/v1/dashboard/192/time_range_limits/';
const SPAN_90 = {
  max_span: { quantity: 90, time_grain: 'P1D' },
  max_look_back: null,
  max_look_forward: null,
};

async function saveWithLimits(saved: Record<string, unknown>) {
  mockIsFeatureEnabled.mockImplementation(
    (feature: string) => feature === 'TIME_RANGE_LIMITS',
  );
  putStub.mockResolvedValue({
    json: {
      result: {
        ...mockDashboardData,
        json_metadata: JSON.stringify({ time_range_limits: saved }),
      },
    },
  } as unknown as JsonResponse);
  const { getState } = setup({
    timeRangeLimits: {
      status: 'loaded',
      dashboardId: 192,
      request: 0,
      payload: { global: null, dashboard: SPAN_90, datasets: [] },
      charts: {},
    },
  });
  const dispatch: jest.Mock = jest.fn(action =>
    typeof action === 'function' ? action(dispatch, getState) : action,
  );
  await saveDashboardRequest(
    newDashboardData,
    192,
    SAVE_TYPE_OVERWRITE_CONFIRMED,
  )(dispatch, getState);
  await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
  const limitGets = getStub.mock.calls.filter(
    ([{ endpoint }]) => endpoint === LIMITS_ENDPOINT,
  );
  mockIsFeatureEnabled.mockReset();
  return limitGets;
}

test('time range limits: a save that changed the dashboard limit loads them again', async () => {
  const limitGets = await saveWithLimits({
    schema_version: 1,
    ...SPAN_90,
    max_span: { quantity: 30, time_grain: 'P1D' },
  });

  expect(limitGets).toHaveLength(1);
  expect(limitGets[0][0]).toMatchObject({
    timeout: 10000,
    fetchRetryOptions: { retries: 0 },
  });
});

test('time range limits: a save with the same dashboard limit loads nothing', async () => {
  const limitGets = await saveWithLimits({
    schema_version: 1,
    ...SPAN_90,
  });

  expect(limitGets).toHaveLength(0);
});

// A write the server accepted without applying answers 202 with no `result`.
// These tests are flat rather than nested in a `describe`, matching the rest
// of this file.
const DEFERRED_PUT = {
  response: { status: 202 },
  json: {
    deferred: true,
    message: 'Changes saved. Viewers still see the live version.',
    id: 21,
    count: 1,
  },
} as unknown as JsonResponse;

test('a deferred dashboard save does not apply the response it did not get', async () => {
  const { getState, dispatch } = setup();
  putStub.mockResolvedValue(DEFERRED_PUT);
  // This module mock is shared across the file and is not reset between
  // tests, so an earlier save's redirect would read as this one's.
  (navigateWithState as jest.Mock).mockClear();

  // The bug this guards: `result` is absent on a 202, so the success path
  // read `undefined.json_metadata` and the save threw.
  await expect(
    saveDashboardRequest(
      newDashboardData,
      1,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState),
  ).resolves.not.toThrow();

  const types = dispatch.mock.calls.map(([action]: [{ type?: string }]) =>
    typeof action === 'object' && action ? action.type : undefined,
  );
  expect(types).not.toContain('SET_DASHBOARD_METADATA');
  expect(navigateWithState).not.toHaveBeenCalled();
});

test('a deferred dashboard save shows the holder\'s sentence, not "saved"', async () => {
  const { getState, dispatch } = setup();
  putStub.mockResolvedValue(DEFERRED_PUT);

  await saveDashboardRequest(
    newDashboardData,
    1,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);

  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({
        toastType: ToastType.Success,
        text: 'Changes saved. Viewers still see the live version.',
      }),
    }),
  );
  const texts = dispatch.mock.calls
    .map(([action]: [{ payload?: { text?: string } }]) => action?.payload?.text)
    .filter(Boolean);
  expect(texts).not.toContain('This dashboard was saved successfully.');
});

test('a deferred dashboard save settles the editor instead of leaving it dirty', async () => {
  const { getState, dispatch } = setup();
  putStub.mockResolvedValue(DEFERRED_PUT);

  await saveDashboardRequest(
    newDashboardData,
    1,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);

  // Held, not lost. A dashboard left dirty invites a second save, which is a
  // second held write for the same edit.
  expect(dispatch).toHaveBeenCalledWith({
    type: SET_UNSAVED_CHANGES,
    payload: { hasUnsavedChanges: false },
  });
  expect(dispatch).toHaveBeenCalledWith({ type: SAVE_DASHBOARD_FINISHED });
});

test('a deferred dashboard save is announced to listening surfaces', async () => {
  const { getState, dispatch } = setup();
  putStub.mockResolvedValue(DEFERRED_PUT);
  const heard: unknown[] = [];
  const subscription = onDeferred(write => heard.push(write));

  await saveDashboardRequest(
    newDashboardData,
    1,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);
  subscription.dispose();

  // Without this nothing watching the page learns the write was held, so a
  // surface showing the author their own draft never re-reads.
  expect(heard).toEqual([
    {
      message: 'Changes saved. Viewers still see the live version.',
      reference: { id: 21 },
      count: 1,
    },
  ]);
});

test('an applied dashboard save is unaffected by the deferred-write guard', async () => {
  const { getState, dispatch } = setup();
  putStub.mockResolvedValue({
    json: {
      result: { ...mockDashboardData, json_metadata: '{}' },
      last_modified_time: 0,
    },
  } as unknown as JsonResponse);

  await saveDashboardRequest(
    newDashboardData,
    1,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);

  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({
        text: 'This dashboard was saved successfully.',
      }),
    }),
  );
});

test('a held Save As does not navigate to a dashboard that was not created', async () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });
  mockNavigateTo.mockClear();
  postStub.mockRestore();
  postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    response: { status: 202 },
    json: {
      deferred: true,
      message: 'Copy saved as a draft. Nothing has been created yet.',
      id: 21,
    },
  } as unknown as JsonResponse);
  const heard: unknown[] = [];
  const subscription = onDeferred(write => heard.push(write));

  await saveDashboardRequest(
    newDashboardData,
    null as unknown as number,
    SAVE_TYPE_NEWDASHBOARD,
  )(dispatch, getState);
  subscription.dispose();

  // `result?.id` is undefined on a held copy, so the redirect this replaces
  // built `/dashboard/undefined/` and called it a success.
  expect(mockNavigateTo).not.toHaveBeenCalled();
  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({
        text: 'Copy saved as a draft. Nothing has been created yet.',
      }),
    }),
  );
  const texts = dispatch.mock.calls
    .map(([action]: [{ payload?: { text?: string } }]) => action?.payload?.text)
    .filter(Boolean);
  expect(texts).not.toContain('This dashboard was saved successfully.');
  expect(heard).toHaveLength(1);
});

test('a held publish toggle does not move the dashboard to a state the server refused', async () => {
  const id = 123;
  const { getState, dispatch } = setup({
    dashboardInfo: { id, metadata: { color_scheme: 'supersetColors' } },
  });
  putStub.mockRestore();
  putStub = jest.spyOn(SupersetClient, 'put').mockResolvedValue({
    response: { status: 202 },
    json: { deferred: true, message: 'Publish saved for review.', id: 21 },
  } as unknown as JsonResponse);
  const heard: unknown[] = [];
  const subscription = onDeferred(write => heard.push(write));

  await savePublished(id, true)(dispatch, getState);
  subscription.dispose();

  expect(dispatch).toHaveBeenCalledWith(
    expect.objectContaining({
      type: ADD_TOAST,
      payload: expect.objectContaining({ text: 'Publish saved for review.' }),
    }),
  );
  // The pill reads off this; flipping it would show a state the server
  // did not accept.
  expect(
    dispatch.mock.calls.some(
      ([action]: [{ type?: string }]) => action?.type === TOGGLE_PUBLISHED,
    ),
  ).toBe(false);
  expect(heard).toHaveLength(1);
});

const colorsSyncState = () => ({
  dashboardInfo: {
    id: 7,
    dash_edit_perm: true,
    metadata: { color_scheme: 'supersetColors' },
  },
  dashboardState: {
    labelsColorMapMustSync: true,
    sharedLabelsColorsMustSync: false,
  },
});

const colorsRefusal = (code: string, message: string) =>
  new Response(
    JSON.stringify({
      errors: [{ code, field: 'json_metadata.refresh_frequency', message }],
      message: { 'json_metadata.refresh_frequency': [message] },
    }),
    { status: 422, statusText: 'UNPROCESSABLE ENTITY' },
  );

test.each([
  [
    'auto_refresh_prohibited',
    'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".',
  ],
  [
    'below_minimum',
    "The interval must be at least the administrator's minimum of 5 minutes.",
  ],
  [
    'invalid_boundary',
    "The interval must be at least the administrator's minimum of 5 minutes.",
  ],
])(
  'colors sync warns once for %s and stays pending until a successful retry',
  async (code, message) => {
    const { getState, dispatch } = setup(colorsSyncState());
    putStub.mockRestore();
    putStub = jest
      .spyOn(SupersetClient, 'put')
      .mockRejectedValueOnce(colorsRefusal(code, message))
      .mockRejectedValueOnce(colorsRefusal(code, message))
      .mockResolvedValue({} as JsonResponse);
    const sync = () => persistDashboardLabelsColor()(dispatch, getState);
    await Promise.all([sync(), sync()]);
    expect(putStub).toHaveBeenCalledTimes(1);
    await sync();
    expect(putStub).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenCalledWith(
      expect.objectContaining({
        type: ADD_TOAST,
        payload: expect.objectContaining({
          text: expect.stringContaining(message),
        }),
      }),
    );
    const retry = dispatch.mock.calls[0][0].payload.action;
    expect(retry.label).toBe('Retry');
    dispatch.mockImplementationOnce(thunk => thunk(dispatch, getState));
    retry.onClick();
    const warnings = () =>
      dispatch.mock.calls.filter(([action]) => action.type === ADD_TOAST);
    await waitFor(() => expect(warnings()).toHaveLength(2));
    expect(putStub).toHaveBeenCalledTimes(2);
    dispatch.mockImplementationOnce(thunk => thunk(dispatch, getState));
    warnings()[1][0].payload.action.onClick();
    await waitFor(() =>
      expect(dispatch).toHaveBeenCalledWith({
        type: SET_DASHBOARD_LABELS_COLORMAP_SYNCED,
      }),
    );
    expect(putStub).toHaveBeenCalledTimes(3);
    expect(dispatch).toHaveBeenCalledWith({
      type: SET_DASHBOARD_SHARED_LABELS_COLORS_SYNCED,
    });
  },
);

test('a generic retry failure keeps an actionable warning without automatic retries', async () => {
  const { getState, dispatch } = setup(colorsSyncState());
  putStub
    .mockRejectedValueOnce(colorsRefusal('below_minimum', 'Raise the minimum'))
    .mockRejectedValueOnce(new Error('offline'));
  await persistDashboardLabelsColor()(dispatch, getState);
  dispatch.mockImplementationOnce(thunk => thunk(dispatch, getState));
  dispatch.mock.calls[0][0].payload.action.onClick();
  await waitFor(() => expect(putStub).toHaveBeenCalledTimes(2));
  await persistDashboardLabelsColor()(dispatch, getState);
  expect(putStub).toHaveBeenCalledTimes(2);
  expect(
    dispatch.mock.calls.filter(([action]) => action.type === ADD_TOAST),
  ).toHaveLength(2);
  expect(dispatch.mock.calls.at(-1)?.[0].payload.action.label).toBe('Retry');
});

test.each(['editMode', 'hasUnsavedChanges'])(
  'color sync skips drafts during %s including Retry and unload',
  async key => {
    const { getState, dispatch } = setup(colorsSyncState());
    putStub.mockRejectedValueOnce(
      colorsRefusal('below_minimum', 'Raise the minimum'),
    );
    await persistDashboardLabelsColor()(dispatch, getState);
    const retry = dispatch.mock.calls[0][0].payload.action;
    getState().dashboardState[key] = true;
    getState().dashboardInfo.metadata = {
      color_scheme: 'draft',
      label_colors: { A: 'red' },
      map_label_colors: { A: 'red' },
    };
    dispatch.mockImplementationOnce(thunk => thunk(dispatch, getState));
    retry.onClick();
    await persistDashboardLabelsColor()(dispatch, getState);
    expect(putStub).toHaveBeenCalledTimes(1);
  },
);

test('color sync coalesces new maps and never sends authoritative inputs', async () => {
  const { getState, dispatch } = setup(colorsSyncState());
  const info = getState().dashboardInfo;
  info.metadata.color_scheme = 'saved';
  info.metadata.label_colors = { X: 'red' };
  putStub
    .mockImplementationOnce(async () => {
      info.metadata = { ...info.metadata, map_label_colors: { B: 'green' } };
      await persistDashboardLabelsColor()(dispatch, getState);
      info.metadata = { ...info.metadata, map_label_colors: { C: 'blue' } };
      return {};
    })
    .mockImplementationOnce(async () => {
      info.metadata = { ...info.metadata, cross_filters_enabled: false };
      return {};
    });
  await persistDashboardLabelsColor()(dispatch, getState);
  expect(putStub).toHaveBeenCalledTimes(2);
  expect(JSON.parse(putStub.mock.calls[1][0].body)).toEqual({
    color_scheme_domain: [],
    shared_label_colors: [],
    map_label_colors: { C: 'blue' },
  });
  expect(dispatch).toHaveBeenCalledWith({
    type: SET_DASHBOARD_LABELS_COLORMAP_SYNCED,
  });
});

test.each([true, false])(
  'a late color completion ignores a different dashboard on success=%s',
  async success => {
    const { getState, dispatch } = setup(colorsSyncState());
    putStub.mockImplementationOnce(async () => {
      getState().dashboardInfo.id = 2;
      if (!success) throw new Error('offline');
      return {};
    });
    await persistDashboardLabelsColor()(dispatch, getState);
    expect(dispatch).not.toHaveBeenCalled();
  },
);

const removedIntervalRefusal = (adjusted: boolean) =>
  new Response(
    JSON.stringify({
      message: {
        'json_metadata.auto_refresh_policy.maximum_refresh_interval': [
          "6 hours isn't a standard interval. Select one from the list.",
        ],
      },
      errors: [
        {
          field: 'json_metadata.auto_refresh_policy.maximum_refresh_interval',
          code: 'invalid_boundary',
          message:
            "6 hours isn't a standard interval. Select one from the list.",
        },
      ],
      ...(adjusted && {
        refresh_policy_adjustments: [
          {
            field: 'json_metadata.auto_refresh_policy.maximum_refresh_interval',
            old: 21600,
            new: 3600,
          },
        ],
        adjusted_refresh_settings: {
          auto_refresh_policy: { maximum_refresh_interval: 3600 },
          refresh_frequency: 300,
        },
      }),
    }),
    { status: 422 },
  );

test.each([
  [SAVE_TYPE_NEWDASHBOARD, false],
  [SAVE_TYPE_NEWDASHBOARD_ADJUSTED, true],
])(
  'a %s Save As outside the admin refresh limits asks instead of copying',
  async (saveType, changed) => {
    const { getState, dispatch } = setup({
      dashboardState: { hasUnsavedChanges: true },
    });
    mockNavigateTo.mockClear();
    postStub.mockRestore();
    postStub = jest
      .spyOn(SupersetClient, 'post')
      .mockRejectedValue(removedIntervalRefusal(true));

    await saveDashboardRequest(
      newDashboardData,
      13,
      saveType,
    )(dispatch, getState);

    await waitFor(() =>
      expect(dispatch).toHaveBeenCalledWith({
        type: SET_COPY_REFRESH_ADJUST,
        copyRefreshAdjustMetadata: {
          dashboardId: 13,
          data: newDashboardData,
          adjustments: [
            {
              field:
                'json_metadata.auto_refresh_policy.maximum_refresh_interval',
              old: 21600,
              new: 3600,
            },
          ],
          settings: {
            auto_refresh_policy: { maximum_refresh_interval: 3600 },
            refresh_frequency: 300,
          },
          changed,
        },
      }),
    );
    expect(dispatch).toHaveBeenCalledWith({ type: SAVE_DASHBOARD_FINISHED });
    expect(findDangerToast(dispatch)).toBeUndefined();
    expect(mockNavigateTo).not.toHaveBeenCalled();
  },
);

test('a refused Save As with no adjustment shows the error toast', async () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });
  postStub.mockRestore();
  postStub = jest
    .spyOn(SupersetClient, 'post')
    .mockRejectedValue(removedIntervalRefusal(false));

  await saveDashboardRequest(
    newDashboardData,
    13,
    SAVE_TYPE_NEWDASHBOARD,
  )(dispatch, getState);

  await waitFor(() =>
    expect(findDangerToast(dispatch)?.payload.text).toContain(
      "6 hours isn't a standard interval. Select one from the list.",
    ),
  );
  expect(dispatch).not.toHaveBeenCalledWith(
    expect.objectContaining({ type: SET_COPY_REFRESH_ADJUST }),
  );
});

test('an adjusted Save As posts the settings within the limits and opens the copy', async () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });
  mockNavigateTo.mockClear();
  postStub.mockRestore();
  postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    json: { result: { id: 40, last_modified_time: 0 } },
  } as unknown as JsonResponse);
  const settings = {
    auto_refresh_policy: { maximum_refresh_interval: 3600 },
    refresh_frequency: 300,
  };

  await saveDashboardRequest(
    { ...newDashboardData, metadata: settings },
    13,
    SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
  )(dispatch, getState);

  const [[{ endpoint, jsonPayload }]] = postStub.mock.calls;
  expect(endpoint).toBe('/api/v1/dashboard/13/copy/');
  expect(JSON.parse(jsonPayload.json_metadata)).toMatchObject(settings);
  await waitFor(() =>
    expect(mockNavigateTo).toHaveBeenCalledWith('/dashboard/40/'),
  );
});

test('accepting the refresh changes of a copy does not accept its time range changes', async () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: true },
  });
  const adjustments = [{ kind: 'filter_default', name: 'Date' }];
  postStub.mockRestore();
  postStub = jest.spyOn(SupersetClient, 'post').mockRejectedValue(
    new Response(
      JSON.stringify({
        message: "The dashboard time ranges don't fit",
        time_range_adjustments: adjustments,
        time_range_adjustments_fingerprint: 'fingerprint-1',
      }),
      { status: 422 },
    ),
  );
  const data = {
    ...newDashboardData,
    metadata: { refresh_frequency: 300 },
  };

  await saveDashboardRequest(
    data,
    13,
    SAVE_TYPE_NEWDASHBOARD_ADJUSTED,
  )(dispatch, getState);

  const [[{ jsonPayload }]] = postStub.mock.calls;
  expect(jsonPayload).not.toHaveProperty('adjust_time_ranges');
  expect(jsonPayload).not.toHaveProperty('time_range_adjustments_fingerprint');
  await waitFor(() =>
    expect(dispatch).toHaveBeenCalledWith({
      type: SET_COPY_ADJUST_CONFIRM,
      copyAdjustConfirmMetadata: {
        dashboardId: 13,
        data,
        adjustments,
        fingerprint: 'fingerprint-1',
        changed: false,
      },
    }),
  );
});

test.each([SAVE_TYPE_OVERWRITE, SAVE_TYPE_NEWDASHBOARD])(
  'save %s persists new tab URL names from the title without mutating captured positions',
  async saveType => {
    const positions = {
      ROOT_ID: {
        id: 'ROOT_ID',
        type: 'ROOT',
        children: ['TABS-root'],
        meta: {},
      },
      'TABS-root': {
        id: 'TABS-root',
        type: 'TABS',
        children: ['TAB-new'],
        meta: {},
      },
      'TAB-new': {
        id: 'TAB-new',
        type: 'TAB',
        children: [],
        meta: { text: 'EMEA' },
      },
    };
    const state = {
      ...mockState,
      dashboardLayout: {
        past: [] as DashboardLayout[],
        present: positions as DashboardLayout,
        future: [] as DashboardLayout[],
      },
    };
    const getState = () => state as unknown as RootState;
    const dispatch = jest.fn(action => {
      if (action.type === UPDATE_COMPONENTS_PARENTS_LIST) {
        state.dashboardLayout = undoableLayoutReducer(
          state.dashboardLayout,
          action,
        );
      }
    });
    await saveDashboardRequest(
      { ...newDashboardData, positions, metadata: { positions } },
      1,
      saveType,
    )(dispatch, getState);
    const payload: { json_metadata: string } =
      saveType === SAVE_TYPE_OVERWRITE
        ? JSON.parse(putStub.mock.calls[0][0].body)
        : postStub.mock.calls[0][0].jsonPayload;
    const metadata: {
      positions: Record<string, { meta: { urlName?: string } }>;
    } = JSON.parse(payload.json_metadata);
    expect(metadata.positions['TAB-new'].meta.urlName).toBe('emea');
    expect(positions['TAB-new'].meta).toEqual({ text: 'EMEA' });
  },
);

test('Undo after a failed properties-only save preserves unsaved changes', async () => {
  const positions: DashboardLayout = {
    ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TAB-new'], meta: {} },
    'TAB-new': {
      id: 'TAB-new',
      type: 'TAB',
      children: [],
      meta: { text: 'EMEA' },
    },
  };
  const initialState = {
    ...mockState,
    dashboardFilters: {},
    dashboardState: { ...mockState.dashboardState, editMode: true },
    dashboardLayout: { past: [], present: positions, future: [] },
  } as unknown as RootState;
  const store = createStore(
    (
      state: RootState = initialState,
      action: Parameters<typeof dashboardStateReducer>[1],
    ): RootState => ({
      ...state,
      dashboardLayout: undoableLayoutReducer(state.dashboardLayout, action),
      dashboardState: dashboardStateReducer(
        state.dashboardState as unknown as Parameters<
          typeof dashboardStateReducer
        >[0],
        action,
      ) as RootState['dashboardState'],
    }),
    applyMiddleware(thunk),
  );
  putStub.mockRejectedValue({ statusText: 'Save failed' });
  await saveDashboardRequest(
    {
      ...newDashboardData,
      css: 'body { color: red; }',
      positions,
      metadata: { positions },
    },
    1,
    SAVE_TYPE_OVERWRITE,
  )(store.dispatch, store.getState);
  expect(store.getState().dashboardState.editMode).toBe(true);
  expect(store.getState().dashboardState.hasUnsavedChanges).toBe(true);
  undoLayoutAction()(store.dispatch, store.getState);
  expect(store.getState().dashboardState.hasUnsavedChanges).toBe(true);
  expect(store.getState().dashboardLayout.present['TAB-new'].meta.urlName).toBe(
    'emea',
  );
  expect(store.getState().dashboardLayout.past).toHaveLength(0);
});

function setupLabelsColorSync(metadata: Record<string, unknown>) {
  const state = {
    ...mockState,
    dashboardInfo: { id: 1, metadata },
    dashboardState: { labelsColorMapMustSync: false },
  };
  const getState = jest.fn(() => state) as unknown as () => any;
  const dispatch: jest.Mock = jest.fn(action =>
    typeof action === 'function' ? action(dispatch, getState) : action,
  );
  return { getState, dispatch };
}

function storedLabelColors(dispatch: jest.Mock) {
  const updates = dispatch.mock.calls
    .map(([action]) => action)
    .filter(action => action?.type === DASHBOARD_INFO_UPDATED);
  return updates.at(-1)?.newInfo.metadata.map_label_colors;
}

test('ensureSyncedLabelsColorMap pins rendered labels when the stored map is empty', () => {
  jest.useFakeTimers();
  getLabelsColorMap().reset();
  getLabelsColorMap().addSlice('Alpha', '#111111', 1);
  getLabelsColorMap().addSlice('Beta', '#222222', 2);
  const metadata = { map_label_colors: {}, label_colors: {} };
  const { getState, dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata)(dispatch, getState);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors(dispatch)).toEqual({
    Alpha: '#111111',
    Beta: '#222222',
  });
  expect(dispatch).toHaveBeenCalledWith({
    type: SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE,
  });

  getLabelsColorMap().reset();
  jest.useRealTimers();
});

test('ensureSyncedLabelsColorMap keeps stored labels of charts that have not rendered', () => {
  jest.useFakeTimers();
  getLabelsColorMap().reset();
  getLabelsColorMap().addSlice('Alpha', '#111111', 1);
  getLabelsColorMap().addSlice('Beta', '#222222', 1);
  const metadata = {
    map_label_colors: { Alpha: '#111111', Gamma: '#333333' },
    label_colors: {},
  };
  const { getState, dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata)(dispatch, getState);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors(dispatch)).toEqual({
    Alpha: '#111111',
    Beta: '#222222',
    Gamma: '#333333',
  });

  getLabelsColorMap().reset();
  jest.useRealTimers();
});

test('ensureSyncedLabelsColorMap compares against the metadata current when it runs', () => {
  jest.useFakeTimers();
  getLabelsColorMap().reset();
  getLabelsColorMap().addSlice('Alpha', '#aaaaaa', 1);
  const dispatchedMetadata = {
    map_label_colors: { Alpha: '#111111', Gamma: '#333333' },
    label_colors: {},
  };
  const { getState, dispatch } = setupLabelsColorSync(dispatchedMetadata);

  ensureSyncedLabelsColorMap(dispatchedMetadata)(dispatch, getState);
  // a new color scheme replaces the stored map while the sync is pending
  jest.advanceTimersByTime(250);
  getState().dashboardInfo.metadata = {
    map_label_colors: { Alpha: '#aaaaaa', Gamma: '#cccccc' },
    label_colors: {},
  };
  jest.advanceTimersByTime(250);

  // the stale snapshot colors must not be written back
  expect(storedLabelColors(dispatch)).toBeUndefined();
  expect(dispatch).not.toHaveBeenCalledWith({
    type: SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE,
  });

  getLabelsColorMap().reset();
  jest.useRealTimers();
});

test('ensureSyncedLabelsColorMap drops stale stored labels once all charts have rendered', () => {
  jest.useFakeTimers();
  getLabelsColorMap().reset();
  getLabelsColorMap().addSlice('Alpha', '#111111', 1);
  getLabelsColorMap().addSlice('Beta', '#222222', 2);
  const metadata = {
    map_label_colors: { Alpha: '#111111', LastWeek: '#333333' },
    label_colors: {},
  };
  const { getState, dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata, true)(dispatch, getState);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors(dispatch)).toEqual({
    Alpha: '#111111',
    Beta: '#222222',
  });
  expect(dispatch).toHaveBeenCalledWith({
    type: SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE,
  });

  getLabelsColorMap().reset();
  jest.useRealTimers();
});

test('ensureSyncedLabelsColorMap replaces a map that only has stale labels once all charts have rendered', () => {
  jest.useFakeTimers();
  getLabelsColorMap().reset();
  getLabelsColorMap().addSlice('Alpha', '#111111', 1);
  const metadata = {
    map_label_colors: { Alpha: '#111111', LastWeek: '#333333' },
    label_colors: {},
  };
  const { getState, dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata, true)(dispatch, getState);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors(dispatch)).toEqual({ Alpha: '#111111' });

  getLabelsColorMap().reset();
  jest.useRealTimers();
});

test('ensureSyncedLabelsColorMap leaves a synced map alone once all charts have rendered', () => {
  jest.useFakeTimers();
  getLabelsColorMap().reset();
  getLabelsColorMap().addSlice('Alpha', '#111111', 1);
  getLabelsColorMap().addSlice('Custom', '#999999', 1);
  const metadata = {
    map_label_colors: { Alpha: '#111111' },
    label_colors: { Custom: '#999999' },
  };
  const { getState, dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata, true)(dispatch, getState);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors(dispatch)).toBeUndefined();
  expect(dispatch).not.toHaveBeenCalledWith({
    type: SET_DASHBOARD_LABELS_COLORMAP_SYNCABLE,
  });

  getLabelsColorMap().reset();
  jest.useRealTimers();
});

function setupColorPersist(canEdit: boolean) {
  const state = {
    ...mockState,
    dashboardInfo: {
      id: 1,
      dash_edit_perm: canEdit,
      metadata: { map_label_colors: { Alpha: '#111111' } },
    },
    dashboardState: {
      labelsColorMapMustSync: true,
      sharedLabelsColorsMustSync: false,
    },
  };
  const getState = jest.fn(() => state) as unknown as () => any;
  const dispatch = jest.fn();
  return { getState, dispatch };
}

test('persistDashboardLabelsColor stores the colors for users who can edit', async () => {
  const { getState, dispatch } = setupColorPersist(true);

  await persistDashboardLabelsColor()(dispatch, getState);

  expect(putStub).toHaveBeenCalledWith(
    expect.objectContaining({
      endpoint: '/api/v1/dashboard/1/colors?mark_updated=false',
    }),
  );
});

test('persistDashboardLabelsColor skips the request for users who cannot edit', async () => {
  const { getState, dispatch } = setupColorPersist(false);

  await persistDashboardLabelsColor()(dispatch, getState);

  expect(putStub).not.toHaveBeenCalled();
  expect(dispatch).toHaveBeenCalled();
});

const sessionPolicy = {
  auto_refresh_allowed: true,
  minimum_refresh_interval: 60,
  maximum_refresh_interval: 3600,
};
const prohibitedPolicy = {
  auto_refresh_allowed: false,
  minimum_refresh_interval: 60,
  maximum_refresh_interval: 3600,
};

function enableRefreshPolicy(...extraFlags: string[]) {
  mockIsFeatureEnabled.mockImplementation((feature: string) =>
    ['AUTO_REFRESH_POLICY', ...extraFlags].includes(feature),
  );
}

function setupPolicySave({
  policy = sessionPolicy as unknown,
  frequency = 300,
  baselinePolicy = sessionPolicy as unknown,
  baselineFrequency = 300,
  storedPolicy = sessionPolicy as unknown,
  shouldPersistRefreshFrequency = false,
} = {}) {
  getStub.mockRestore();
  getStub = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      result: {
        ...mockDashboardData,
        json_metadata: JSON.stringify({
          auto_refresh_policy: storedPolicy,
          refresh_frequency: 0,
        }),
      },
    },
  } as unknown as JsonResponse);
  const { getState, dispatch, state } = setup({
    dashboardState: { hasUnsavedChanges: true, shouldPersistRefreshFrequency },
    dashboardInfo: {
      id: 192,
      metadata: { auto_refresh_policy: policy, refresh_frequency: frequency },
      refreshSettingsBaseline: {
        auto_refresh_policy: baselinePolicy,
        refresh_frequency: baselineFrequency,
      },
    },
  });
  const data = {
    ...newDashboardData,
    metadata: {
      auto_refresh_policy: policy,
      refresh_frequency: frequency,
      positions: newDashboardData.positions,
    },
  };
  return { getState, dispatch, state, data };
}

const sentMetadata = (call = 0) =>
  JSON.parse(JSON.parse(putStub.mock.calls[call][0].body).json_metadata);

const policyPrecheckCalls = () =>
  getStub.mock.calls.filter(
    ([request]) => request?.endpoint === '/api/v1/dashboard/192',
  );

test('an overwrite with the policy and frequency unchanged sends neither', async () => {
  enableRefreshPolicy();
  try {
    const { getState, dispatch, data } = setupPolicySave();
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata()).not.toHaveProperty('auto_refresh_policy');
    expect(sentMetadata()).not.toHaveProperty('refresh_frequency');
    expect(sentMetadata()).toHaveProperty('positions');
    expect(policyPrecheckCalls()).toHaveLength(0);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('an unchanged policy with reordered keys still counts as unchanged', async () => {
  enableRefreshPolicy();
  try {
    const { getState, dispatch, data } = setupPolicySave({
      policy: {
        maximum_refresh_interval: 3600,
        minimum_refresh_interval: 60,
        auto_refresh_allowed: true,
      },
    });
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata()).not.toHaveProperty('auto_refresh_policy');
  } finally {
    restoreFeatureFlagMock();
  }
});

test('an overwrite sends a policy changed in this session', async () => {
  enableRefreshPolicy();
  try {
    const changed = { ...sessionPolicy, minimum_refresh_interval: 300 };
    const { getState, dispatch, data } = setupPolicySave({ policy: changed });
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata().auto_refresh_policy).toEqual(changed);
    expect(sentMetadata()).not.toHaveProperty('refresh_frequency');
  } finally {
    restoreFeatureFlagMock();
  }
});

test('an overwrite omits a low sibling and default when repairing the longest interval', async () => {
  enableRefreshPolicy();
  try {
    const baseline = {
      minimum_refresh_interval: 10,
      maximum_refresh_interval: 30,
    };
    const { getState, dispatch, data } = setupPolicySave({
      policy: { ...baseline, maximum_refresh_interval: 300 },
      frequency: 30,
      baselinePolicy: baseline,
      baselineFrequency: 30,
      storedPolicy: baseline,
    });
    getState().dashboardInfo.common = {
      conf: { SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT: 60 },
    };
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata().auto_refresh_policy).toEqual({
      maximum_refresh_interval: 300,
    });
    expect(sentMetadata()).not.toHaveProperty('refresh_frequency');
    expect(policyPrecheckCalls()).toHaveLength(1);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('an overwrite sends a frequency changed in this session', async () => {
  enableRefreshPolicy();
  try {
    const { getState, dispatch, data } = setupPolicySave({ frequency: 600 });
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata().refresh_frequency).toBe(600);
    expect(sentMetadata()).not.toHaveProperty('auto_refresh_policy');
  } finally {
    restoreFeatureFlagMock();
  }
});

test('an overwrite sends a frequency the editor chose to persist', async () => {
  enableRefreshPolicy();
  try {
    const { getState, dispatch, data } = setupPolicySave({
      shouldPersistRefreshFrequency: true,
    });
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata().refresh_frequency).toBe(300);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('Save as still sends the policy and frequency with the copy', async () => {
  enableRefreshPolicy();
  try {
    const { getState, dispatch, data } = setupPolicySave();
    postStub.mockRestore();
    postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
      json: { result: { ...mockDashboardData, id: 999 } },
    } as unknown as JsonResponse);
    await saveDashboardRequest(
      data,
      192,
      SAVE_TYPE_NEWDASHBOARD,
    )(dispatch, getState);
    const [[{ jsonPayload }]] = postStub.mock.calls;
    const copied = JSON.parse(jsonPayload.json_metadata);
    expect(copied.auto_refresh_policy).toEqual(sessionPolicy);
    expect(copied.refresh_frequency).toBe(300);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('a merging copy inherits unchanged policy data while the flag is off', async () => {
  disableConfirmDashboardDiff();
  try {
    const legacy = { legacy: [Infinity, false] };
    const { getState, dispatch, data } = setupPolicySave({
      policy: legacy,
      baselinePolicy: legacy,
    });
    postStub.mockRestore();
    postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
      json: { result: { ...mockDashboardData, id: 999 } },
    } as unknown as JsonResponse);
    await saveDashboardRequest(
      data,
      192,
      SAVE_TYPE_NEWDASHBOARD,
    )(dispatch, getState);
    const copied = JSON.parse(
      postStub.mock.calls[0][0].jsonPayload.json_metadata,
    );
    expect(copied).not.toHaveProperty('auto_refresh_policy');
    expect(copied).not.toHaveProperty('refresh_frequency');
  } finally {
    restoreFeatureFlagMock();
  }
});

test('with the flag off an overwrite omits untouched refresh keys without a precheck', async () => {
  disableConfirmDashboardDiff();
  try {
    const { getState, dispatch, data } = setupPolicySave({
      storedPolicy: prohibitedPolicy,
    });
    putStub.mockResolvedValue({
      json: {
        result: {
          ...mockDashboardData,
          json_metadata: JSON.stringify({
            auto_refresh_policy: sessionPolicy,
            refresh_frequency: 300,
          }),
        },
      },
    } as unknown as JsonResponse);
    await saveDashboardRequest(
      data,
      192,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata()).not.toHaveProperty('auto_refresh_policy');
    expect(sentMetadata()).not.toHaveProperty('refresh_frequency');
    expect(policyPrecheckCalls()).toHaveLength(0);
    expect(
      dispatch.mock.calls.some(
        ([action]) =>
          action?.type === DASHBOARD_INFO_UPDATED &&
          Object.hasOwn(action.newInfo ?? {}, 'refreshSettingsBaseline'),
      ),
    ).toBe(true);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('a successful save refreshes the baseline, so the next unchanged save omits the policy again', async () => {
  enableRefreshPolicy();
  try {
    const changed = { ...sessionPolicy, minimum_refresh_interval: 300 };
    const { getState, dispatch, state, data } = setupPolicySave({
      policy: changed,
    });
    putStub.mockImplementation(async ({ body }) => ({
      json: { result: JSON.parse(body) },
    }));
    getStub.mockResolvedValue({
      json: {
        result: {
          json_metadata: JSON.stringify({
            auto_refresh_policy: changed,
            refresh_frequency: 300,
          }),
        },
      },
    } as unknown as JsonResponse);
    await saveDashboardRequest(
      data,
      192,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata(0).auto_refresh_policy).toEqual(changed);
    const baselineUpdate = dispatch.mock.calls
      .map(([action]) => action)
      .find(
        action =>
          action?.type === DASHBOARD_INFO_UPDATED &&
          action.newInfo?.refreshSettingsBaseline,
      );
    expect(baselineUpdate.newInfo.refreshSettingsBaseline).toEqual({
      auto_refresh_policy: changed,
      refresh_frequency: 300,
    });
    (state.dashboardInfo as Record<string, unknown>).refreshSettingsBaseline =
      baselineUpdate.newInfo.refreshSettingsBaseline;

    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(2));
    expect(sentMetadata(1)).not.toHaveProperty('auto_refresh_policy');
    expect(sentMetadata(1)).not.toHaveProperty('refresh_frequency');
  } finally {
    restoreFeatureFlagMock();
  }
});

const staleMessage =
  'Auto-refresh policy was changed by another owner. Reload to see the current setting.';

test('refuses to save a looser policy over a policy another owner changed', async () => {
  enableRefreshPolicy();
  try {
    const { getState, dispatch, data } = setupPolicySave({
      policy: { ...sessionPolicy, maximum_refresh_interval: 21600 },
      storedPolicy: prohibitedPolicy,
    });
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() =>
      expect(findDangerToast(dispatch)?.payload.text).toBe(staleMessage),
    );
    expect(policyPrecheckCalls()).toHaveLength(1);
    expect(putStub).not.toHaveBeenCalled();
    expect(dispatch).toHaveBeenCalledWith({ type: SAVE_DASHBOARD_FINISHED });
  } finally {
    restoreFeatureFlagMock();
  }
});

test('the stale policy check also runs before the overwrite confirmation', async () => {
  enableRefreshPolicy('CONFIRM_DASHBOARD_DIFF');
  try {
    const { getState, dispatch, data } = setupPolicySave({
      policy: { ...sessionPolicy, minimum_refresh_interval: 30 },
      storedPolicy: { ...sessionPolicy, minimum_refresh_interval: 300 },
    });
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() =>
      expect(findDangerToast(dispatch)?.payload.text).toBe(staleMessage),
    );
    expect(putStub).not.toHaveBeenCalled();
    expect(
      dispatch.mock.calls.some(
        ([action]) => action?.type === SET_OVERRIDE_CONFIRM,
      ),
    ).toBe(false);
  } finally {
    restoreFeatureFlagMock();
  }
});

test('saves a policy as strict as one another owner changed', async () => {
  enableRefreshPolicy();
  try {
    const stricter = { ...sessionPolicy, minimum_refresh_interval: 1800 };
    const { getState, dispatch, data } = setupPolicySave({
      policy: stricter,
      storedPolicy: { ...sessionPolicy, minimum_refresh_interval: 300 },
    });
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(policyPrecheckCalls()).toHaveLength(1);
    expect(sentMetadata().auto_refresh_policy).toEqual(stricter);
    expect(findDangerToast(dispatch)).toBeUndefined();
  } finally {
    restoreFeatureFlagMock();
  }
});

test('saves a looser policy when nobody changed the stored one', async () => {
  enableRefreshPolicy();
  try {
    const looser = { ...sessionPolicy, minimum_refresh_interval: 10 };
    const { getState, dispatch, data } = setupPolicySave({ policy: looser });
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() => expect(putStub).toHaveBeenCalledTimes(1));
    expect(sentMetadata().auto_refresh_policy).toEqual(looser);
    expect(findDangerToast(dispatch)).toBeUndefined();
  } finally {
    restoreFeatureFlagMock();
  }
});

test('a failed policy precheck reports the error and does not save', async () => {
  enableRefreshPolicy();
  try {
    const { getState, dispatch, data } = setupPolicySave({
      policy: { ...sessionPolicy, minimum_refresh_interval: 300 },
    });
    getStub.mockRejectedValue(new Error('precheck exploded'));
    saveDashboardRequest(data, 192, SAVE_TYPE_OVERWRITE)(dispatch, getState);
    await waitFor(() =>
      expect(findDangerToast(dispatch)?.payload.text).toContain(
        'precheck exploded',
      ),
    );
    expect(putStub).not.toHaveBeenCalled();
  } finally {
    restoreFeatureFlagMock();
  }
});

function setupEchoSave(
  options: Parameters<typeof setupPolicySave>[0],
  saved: Record<string, unknown>,
) {
  const { getState, dispatch, data } = setupPolicySave(options);
  putStub.mockImplementation(async ({ body }) => ({
    json: { result: JSON.parse(body) },
  }));
  getStub.mockResolvedValue({
    json: { result: { json_metadata: JSON.stringify(saved) } },
  } as unknown as JsonResponse);
  dispatch.mockImplementation(action => {
    if (typeof action === 'function') return action(dispatch, getState);
    if (action.type === DASHBOARD_INFO_UPDATED)
      Object.assign(getState().dashboardInfo, action.newInfo);
    return action;
  });
  const save = () =>
    saveDashboardRequest(
      {
        ...data,
        metadata: { ...data.metadata, ...getState().dashboardInfo.metadata },
      },
      192,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState);
  return { save, getState };
}

test.each([true, false])(
  'a frequency-only PUT echo updates the next save baseline with flag=%s',
  async enabled => {
    if (enabled) enableRefreshPolicy();
    else disableConfirmDashboardDiff();
    try {
      const saved = {
        auto_refresh_policy: sessionPolicy,
        refresh_frequency: 600,
      };
      const { getState, save } = setupEchoSave({ frequency: 600 }, saved);
      await save();
      expect(sentMetadata()).not.toHaveProperty('auto_refresh_policy');
      expect(getState().dashboardInfo.refreshSettingsBaseline).toEqual(saved);
      getState().dashboardInfo.metadata.refresh_frequency = 300;
      await save();
      expect(sentMetadata(1).refresh_frequency).toBe(300);
    } finally {
      restoreFeatureFlagMock();
    }
  },
);

test('an omitted pair adopts the saved co-owner policy before another layout save', async () => {
  enableRefreshPolicy();
  try {
    const saved = {
      auto_refresh_policy: prohibitedPolicy,
      refresh_frequency: 0,
    };
    const { getState, save } = setupEchoSave({}, saved);
    await save();
    expect(getState().dashboardInfo.metadata).toMatchObject(saved);
    expect(getState().dashboardInfo.refreshSettingsBaseline).toEqual(saved);
    await save();
    expect(sentMetadata(1)).not.toHaveProperty('auto_refresh_policy');
    expect(sentMetadata(1)).not.toHaveProperty('refresh_frequency');
  } finally {
    restoreFeatureFlagMock();
  }
});

test.each([true, false])(
  'explicit policy null keeps the saved frequency with flag=%s',
  async enabled => {
    if (enabled) enableRefreshPolicy();
    else disableConfirmDashboardDiff();
    try {
      const saved = {
        refresh_frequency: 300,
        auto_refresh_policy: enabled ? undefined : null,
      };
      const { getState, save } = setupEchoSave({ policy: null }, saved);
      await save();
      expect(sentMetadata().auto_refresh_policy).toBeNull();
      expect(getState().dashboardInfo.refreshSettingsBaseline).toEqual(saved);
      await save();
      expect(sentMetadata(1)).not.toHaveProperty('auto_refresh_policy');
      expect(sentMetadata(1)).not.toHaveProperty('refresh_frequency');
    } finally {
      restoreFeatureFlagMock();
    }
  },
);

test('a failed read-back does not turn a successful PUT into a failure or erase omitted settings', async () => {
  enableRefreshPolicy();
  try {
    const { getState, save } = setupEchoSave({ frequency: 600 }, {});
    getStub.mockRejectedValue(new Error('offline'));
    await save();
    expect(getState().dashboardInfo.refreshSettingsBaseline).toEqual({
      auto_refresh_policy: sessionPolicy,
      refresh_frequency: 600,
    });
    expect(mockNavigateWithState).toHaveBeenCalled();
  } finally {
    restoreFeatureFlagMock();
  }
});

test.each([0, null, undefined])(
  'a layout save distinguishes an applied %s from a stored null default',
  async frequency => {
    enableRefreshPolicy();
    try {
      const { getState, dispatch, data } = setupPolicySave({
        policy: prohibitedPolicy,
        baselinePolicy: prohibitedPolicy,
      });
      getState().dashboardInfo.refreshSettingsBaseline.refresh_frequency = null;
      Object.assign(data.metadata, { refresh_frequency: frequency });
      await saveDashboardRequest(
        data,
        192,
        SAVE_TYPE_OVERWRITE,
      )(dispatch, getState);
      if (frequency === 0) expect(sentMetadata().refresh_frequency).toBe(0);
      else expect(sentMetadata()).not.toHaveProperty('refresh_frequency');
    } finally {
      restoreFeatureFlagMock();
    }
  },
);

test.each([false, true])(
  'a layout save retains the acknowledged orientation with a pending draft=%s',
  async dirty => {
    disableConfirmDashboardDiff();
    const { getState, dispatch, data } = setupPolicySave();
    const state = getState();
    state.dashboardInfo.metadata.filter_bar_orientation =
      FilterBarOrientation.Vertical;
    state.dashboardInfo.filterBarOrientation = FilterBarOrientation.Vertical;
    state.dashboardState = {
      ...state.dashboardState,
      editMode: dirty,
      hasUnsavedChanges: dirty,
    };
    dispatch.mockImplementation(action => {
      if (typeof action === 'function') return action(dispatch, getState);
      state.dashboardInfo = dashboardInfoReducer(state.dashboardInfo, action);
      state.dashboardState = dashboardStateReducer(
        state.dashboardState,
        action,
      );
      return action;
    });
    const request = jest
      .spyOn(SupersetClient, 'request')
      .mockImplementation(async ({ jsonPayload }) => {
        state.dashboardInfo.metadata = {
          ...state.dashboardInfo.metadata,
          timed_refresh_immune_slices: [23],
        };
        return new Response(
          JSON.stringify({ result: jsonPayload, last_modified_time: 123 }),
          { status: 200 },
        );
      });
    try {
      await saveFilterBarOrientation(FilterBarOrientation.Horizontal)(
        dispatch,
        getState,
      );
      expect(state.dashboardInfo.filterBarOrientation).toBe(
        FilterBarOrientation.Horizontal,
      );
      expect(state.dashboardState).toMatchObject({
        hasUnsavedChanges: dirty,
        editMode: dirty,
      });
      state.dashboardState.editMode = true;
      state.dashboardState.hasUnsavedChanges = true;
      await saveDashboardRequest(
        {
          ...data,
          metadata: { ...data.metadata, ...state.dashboardInfo.metadata },
        },
        192,
        SAVE_TYPE_OVERWRITE,
      )(dispatch, getState);
      expect(sentMetadata()).toMatchObject({
        filter_bar_orientation: FilterBarOrientation.Horizontal,
        timed_refresh_immune_slices: [23],
      });
    } finally {
      request.mockRestore();
      restoreFeatureFlagMock();
    }
  },
);

test.each([SAVE_TYPE_OVERWRITE, SAVE_TYPE_NEWDASHBOARD])(
  'a legacy null without a policy produces a valid flag-off %s payload',
  async mode => {
    disableConfirmDashboardDiff();
    try {
      const { getState, dispatch, data } = setupPolicySave();
      postStub.mockResolvedValue({ json: { result: { id: 123 } } });
      delete getState().dashboardInfo.refreshSettingsBaseline;
      const metadata = {
        positions: data.metadata.positions,
        refresh_frequency: null,
      };
      getState().dashboardInfo.metadata = metadata;
      await saveDashboardRequest(
        { ...data, metadata },
        192,
        mode,
      )(dispatch, getState);
      if (mode === SAVE_TYPE_OVERWRITE) {
        expect(sentMetadata()).not.toHaveProperty('refresh_frequency');
      } else {
        expect(
          JSON.parse(postStub.mock.calls[0][0].jsonPayload.json_metadata)
            .refresh_frequency,
        ).toBe(0);
      }
      expect(metadata.refresh_frequency).toBeNull();
    } finally {
      restoreFeatureFlagMock();
    }
  },
);

test.each([
  {
    stored: { auto_refresh_allowed: true, minimum_refresh_interval: 300 },
    policy: { auto_refresh_allowed: true, maximum_refresh_interval: 3600 },
    expected: {
      auto_refresh_allowed: true,
      minimum_refresh_interval: 300,
      maximum_refresh_interval: 3600,
    },
  },
  {
    stored: {
      auto_refresh_allowed: false,
      minimum_refresh_interval: 300,
      maximum_refresh_interval: 1800,
    },
    policy: { maximum_refresh_interval: null },
    expected: { minimum_refresh_interval: 300, maximum_refresh_interval: null },
  },
  {
    stored: { minimum_refresh_interval: 300 },
    policy: null,
    expected: undefined,
  },
  {
    stored: null,
    policy: { maximum_refresh_interval: 3600 },
    expected: { maximum_refresh_interval: 3600 },
  },
])(
  'a successful save retains prechecked bounds after a failed read-back for $policy',
  async ({ stored, policy, expected }) => {
    enableRefreshPolicy();
    try {
      const baselinePolicy = stored?.auto_refresh_allowed
        ? { auto_refresh_allowed: true }
        : stored;
      const frequency = stored?.auto_refresh_allowed === false ? 0 : 300;
      const { getState, save } = setupEchoSave(
        { baselinePolicy, policy, frequency, baselineFrequency: frequency },
        {},
      );
      getStub.mockImplementation(async ({ endpoint }) => {
        if (endpoint.includes('?q=')) throw new Error('offline');
        if (endpoint.endsWith('/datasets')) return { json: { result: [] } };
        return {
          json: {
            result: {
              json_metadata: JSON.stringify({
                auto_refresh_policy: stored,
                refresh_frequency: frequency,
              }),
            },
          },
        };
      });
      await save();
      expect(putStub).toHaveBeenCalledTimes(1);
      expect(sentMetadata().auto_refresh_policy).toEqual(policy);
      expect(getState().dashboardInfo.metadata.auto_refresh_policy).toEqual(
        expected,
      );
      expect(getState().dashboardInfo.refreshSettingsBaseline).toEqual({
        auto_refresh_policy: expected,
        refresh_frequency: frequency,
      });
      if (expected?.minimum_refresh_interval) {
        const options = getAllowedRefreshOptions(
          getState().dashboardInfo.metadata.auto_refresh_policy,
        ).map(({ value }) => value);
        expect(options).toContain(300);
        expect(options).not.toContain(60);
      }
      await save();
      expect(sentMetadata(1)).not.toHaveProperty('auto_refresh_policy');
    } finally {
      restoreFeatureFlagMock();
    }
  },
);

test.each([null, { maximum_refresh_interval: 3600 }])(
  'a disabled policy stays a replacement after a failed read-back for %p',
  async policy => {
    disableConfirmDashboardDiff();
    try {
      const { getState, save } = setupEchoSave({ policy }, {});
      getStub.mockRejectedValue(new Error('offline'));
      await save();
      expect(sentMetadata().auto_refresh_policy).toEqual(policy);
      expect(getState().dashboardInfo.metadata.auto_refresh_policy).toEqual(
        policy,
      );
      expect(
        getState().dashboardInfo.refreshSettingsBaseline.auto_refresh_policy,
      ).toEqual(policy);
    } finally {
      restoreFeatureFlagMock();
    }
  },
);

test.each([{}, undefined])(
  'an in-flight color write cannot follow up with a preview policy of %p',
  async policy => {
    const { getState, dispatch } = setup(colorsSyncState());
    const state = getState();
    const live = {
      auto_refresh_policy: {},
      map_label_colors: { Live: '#112233' },
    };
    state.dashboardInfo.metadata = live;
    putStub.mockImplementationOnce(async () => {
      state.versionHistory = {
        entityType: 'dashboard',
        preview: { versionUuid: 'old' },
      };
      state.dashboardInfo.metadata = {
        auto_refresh_policy: policy,
        map_label_colors: { History: '#112244' },
      };
      return {};
    });
    await persistDashboardLabelsColor()(dispatch, getState);
    expect(dispatch).not.toHaveBeenCalled();
    expect(putStub).toHaveBeenCalledTimes(1);
    state.versionHistory.preview = null;
    state.dashboardState.versionPreview = {};
    await persistDashboardLabelsColor()(dispatch, getState);
    expect(putStub).toHaveBeenCalledTimes(1);
    state.dashboardState.versionPreview = undefined;
    state.dashboardInfo.metadata = {
      ...live,
      map_label_colors: { New: '#334455' },
    };
    await persistDashboardLabelsColor()(dispatch, getState);
    expect(
      putStub.mock.calls.map(
        ([request]) => JSON.parse(request.body).map_label_colors,
      ),
    ).toEqual([live.map_label_colors, { New: '#334455' }]);
  },
);

test('Retry during preview waits for live metadata even when the preview has no policy', async () => {
  const { getState, dispatch } = setup(colorsSyncState());
  putStub.mockRejectedValueOnce(new Error('offline'));
  const sync = () => persistDashboardLabelsColor()(dispatch, getState);
  await sync();
  const retry = dispatch.mock.calls[0][0].payload.action;
  getState().versionHistory = {
    entityType: 'dashboard',
    preview: { versionUuid: 'old' },
  };
  dispatch.mockImplementationOnce(thunk => thunk(dispatch, getState));
  retry.onClick();
  await sync();
  expect(putStub).toHaveBeenCalledTimes(1);
  getState().versionHistory.preview = null;
  dispatch.mockImplementationOnce(thunk => thunk(dispatch, getState));
  resumeDeferredColorRetry()(dispatch, getState);
  expect(putStub).toHaveBeenCalledTimes(2);
});

test('deferred chart color calculations cannot cross into or out of a snapshot', () => {
  jest.useFakeTimers();
  getLabelsColorMap().reset();
  try {
    getLabelsColorMap().addSlice('History', '#123456', 1);
    const metadata = { map_label_colors: {}, shared_label_colors: ['Old'] };
    const { getState, dispatch } = setupLabelsColorSync(metadata);
    const schedule = () => {
      ensureSyncedLabelsColorMap(metadata)(dispatch, getState);
      ensureSyncedSharedLabelsColors(metadata, true)(dispatch, getState);
    };
    schedule();
    getState().dashboardState.versionPreview = {};
    jest.advanceTimersByTime(600);
    schedule();
    getState().dashboardState.versionPreview = undefined;
    jest.advanceTimersByTime(600);
    expect(dispatch).not.toHaveBeenCalled();
  } finally {
    getLabelsColorMap().reset();
    jest.useRealTimers();
  }
});

test.each(['switch', 'exit'])(
  'a flag-off copy of a legacy null uses zero after %s',
  async which => {
    disableConfirmDashboardDiff();
    try {
      const { getState, dispatch, data } = setupPolicySave();
      postStub.mockResolvedValue({ json: { result: { id: 123 } } });
      const state = getState();
      state.user = { userId: 1, roles: {} };
      const load = (
        id: number,
        metadata: Record<string, unknown>,
        versionPreview?: 'snapshot' | 'exit',
      ) => {
        const action = hydrateDashboard({
          history: createMemoryHistory(),
          activeTabs: null,
          chartStates: null,
          charts: [],
          dataMask: {},
          versionPreview,
          dashboard: {
            id,
            dashboard_title: 'Example',
            owners: [],
            metadata,
            position_data: {},
          } as unknown as HydrateDashboardData,
        })(
          jest.fn(action => action),
          getState,
        );
        state.dashboardInfo = dashboardInfoReducer(state.dashboardInfo, action);
        state.dashboardState = dashboardStateReducer(
          state.dashboardState,
          action,
        );
      };
      if (which === 'exit') load(192, { refresh_frequency: null });
      load(
        which === 'exit' ? 192 : 191,
        { refresh_frequency: 0, auto_refresh_policy: {} },
        which === 'exit' ? 'snapshot' : undefined,
      );
      load(
        192,
        { refresh_frequency: null },
        which === 'exit' ? 'exit' : undefined,
      );
      expect(state.dashboardInfo.metadata.refresh_frequency).toBeNull();
      await saveDashboardRequest(
        {
          ...data,
          metadata: {
            ...state.dashboardInfo.metadata,
            positions: data.metadata.positions,
          },
        },
        192,
        SAVE_TYPE_NEWDASHBOARD,
      )(dispatch, getState);
      const sent = JSON.parse(
        postStub.mock.calls[0][0].jsonPayload.json_metadata,
      );
      expect(sent.refresh_frequency).toBe(0);
      expect(state.dashboardInfo.refreshSettingsBaseline).toBeUndefined();
    } finally {
      restoreFeatureFlagMock();
    }
  },
);
