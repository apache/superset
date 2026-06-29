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
import { waitFor } from 'spec/helpers/testing-library';

import {
  saveDashboardRequest,
  fetchCharts,
  onRefresh,
  addSliceToDashboard,
  ensureSyncedLabelsColorMap,
  persistDashboardLabelsColor,
} from 'src/dashboard/actions/dashboardState';
import { refreshChart } from 'src/components/Chart/chartAction';
import { ADD_TOAST } from 'src/components/MessageToasts/actions';
import { ToastType } from 'src/components/MessageToasts/types';
import {
  useDashboardInfoStore,
  useDashboardLayoutStore,
  useDashboardSlicesStore,
  useDashboardStateStore,
} from 'src/dashboard/stores';
import {
  clearLayoutHistory,
  undoLayout,
} from 'src/dashboard/stores/dashboardLayout/actions';
import {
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
import type {
  DashboardInfo,
  DashboardLayout,
  RootState,
  Slice,
} from 'src/dashboard/types';
import { queryClient } from 'src/queries/queryClient';
import { dashboardKeys } from 'src/dashboard/queries/keys';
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
  dashboardFilters: emptyFilters,
  datasources: {},
  charts: {},
};
const newDashboardData = mockDashboardData;

let postStub: jest.SpyInstance;
let getStub: jest.SpyInstance;
let putStub: jest.SpyInstance;
const updatedCss = '.updated_css_value {\n  color: black;\n}';

beforeEach(() => {
  jest.clearAllMocks();
  mockIsFeatureEnabled.mockReset();
  postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
    json: { result: mockDashboardData },
  } as unknown as JsonResponse);
  getStub = jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      result: {
        ...mockDashboardData,
        css: updatedCss,
      },
    },
  } as unknown as JsonResponse);
  putStub = jest.spyOn(SupersetClient, 'put').mockResolvedValue({
    json: {
      result: mockDashboardData,
    },
  } as unknown as JsonResponse);
});
afterEach(() => {
  postStub.mockRestore();
  getStub.mockRestore();
  putStub.mockRestore();
});

// Dashboard slices live in Zustand stores; `getState` only carries what is
// left in Redux.
function setup({
  dashboardState,
  dashboardInfo,
  ...reduxOverrides
}: {
  dashboardState?: Partial<ReturnType<typeof useDashboardStateStore.getState>>;
  dashboardInfo?: Record<string, unknown>;
  charts?: object;
  timeRangeLimits?: object;
} = {}) {
  useDashboardStateStore.setState({
    sliceIds: [filterId],
    hasUnsavedChanges: true,
    ...dashboardState,
  });
  useDashboardInfoStore.setState({
    dashboardInfo: (dashboardInfo ?? {
      metadata: { color_scheme: 'supersetColors' },
    }) as unknown as DashboardInfo,
  });
  useDashboardSlicesStore
    .getState()
    .setSlices(sliceEntities.slices as unknown as Record<number, Slice>);
  useDashboardLayoutStore.setState({
    layout: mockDashboardData.positions as unknown as DashboardLayout,
  });
  const state = { ...mockState, ...reduxOverrides };
  const getState = jest.fn(() => state) as unknown as () => RootState;
  const dispatch: jest.Mock = jest.fn(action =>
    typeof action === 'function' ? action(dispatch, getState) : action,
  );
  return { getState, dispatch, state };
}

const spyReplaceSemanticDatasets = () => {
  const spy = jest.fn(useDashboardInfoStore.getState().replaceSemanticDatasets);
  useDashboardInfoStore.setState({ replaceSemanticDatasets: spy });
  return spy;
};

test('adding a semantic Table chart refreshes its source without reloading the dashboard', async () => {
  const sourceKey = '2__semantic_view';
  const { getState, dispatch } = setup({ dashboardInfo: { id: 1 } });
  useDashboardSlicesStore.getState().setSlices({
    2: {
      slice_id: 2,
      form_data: { datasource: sourceKey, viz_type: 'table' },
    },
  } as unknown as Record<number, Slice>);
  getStub.mockResolvedValue({
    json: {
      id: 2,
      uid: 'provider-source-identity',
      type: 'semantic_view',
      columns: [{ column_name: 'country', is_dttm: false }],
    },
  } as unknown as JsonResponse);

  await addSliceToDashboard(2)(dispatch);

  expect(getState).toBeDefined();
  expect(
    useDashboardInfoStore.getState().dashboardInfo.semanticDatasets?.datasets,
  ).toEqual([expect.objectContaining({ uid: sourceKey })]);
  expect(mockNavigateTo).not.toHaveBeenCalled();
});

const savedResponse = {
  json: {
    result: { ...mockDashboardData, json_metadata: '{}' },
    last_modified_time: 0,
  },
} as unknown as JsonResponse;

test('refreshes the proven semantic snapshot after a saved schema change', async () => {
  const dashboardId = 1;
  const { getState, dispatch } = setup();
  const replaceSemanticDatasets = spyReplaceSemanticDatasets();
  const source = {
    uid: '2__semantic_view',
    type: 'semantic_view',
    columns: [{ column_name: 'event_time', is_dttm: true }],
  };
  putStub.mockResolvedValue(savedResponse);
  getStub.mockResolvedValue({
    json: { result: [source] },
  } as unknown as JsonResponse);

  await saveDashboardRequest(
    newDashboardData,
    dashboardId,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);
  await waitFor(() =>
    expect(replaceSemanticDatasets).toHaveBeenCalledWith(
      dashboardId,
      [source],
      expect.any(String),
      false,
      undefined,
    ),
  );
  expect(replaceSemanticDatasets).toHaveBeenCalledWith(
    dashboardId,
    null,
    expect.any(String),
    true,
    undefined,
  );
});

test('omitted semantic source replaces old snapshot with an empty one', async () => {
  const { getState, dispatch } = setup();
  const replaceSemanticDatasets = spyReplaceSemanticDatasets();
  putStub.mockResolvedValue(savedResponse);
  getStub.mockResolvedValue({
    json: { result: [] },
  } as unknown as JsonResponse);

  await saveDashboardRequest(
    newDashboardData,
    1,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);
  await waitFor(() =>
    expect(replaceSemanticDatasets).toHaveBeenCalledWith(
      1,
      [],
      expect.any(String),
      false,
      undefined,
    ),
  );
});

test('failed post-save dataset fetch settles with no proven columns', async () => {
  const { getState, dispatch } = setup();
  const replaceSemanticDatasets = spyReplaceSemanticDatasets();
  putStub.mockResolvedValue(savedResponse);
  getStub.mockRejectedValue(new Error('datasets unavailable'));

  await saveDashboardRequest(
    newDashboardData,
    1,
    SAVE_TYPE_OVERWRITE,
  )(dispatch, getState);
  await waitFor(() => expect(replaceSemanticDatasets).toHaveBeenCalledTimes(2));
  expect(replaceSemanticDatasets.mock.calls[1]).toEqual([
    1,
    [],
    expect.any(String),
    false,
    undefined,
  ]);
});

const findDangerToast = (dispatch: jest.Mock) =>
  dispatch.mock.calls
    .map(call => call[0])
    .find(
      action =>
        action?.type === ADD_TOAST &&
        action.payload.toastType === ToastType.Danger,
    );

test('starts the save by flagging the dashboard as saving', () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: false, dashboardIsSaving: false },
  });
  saveDashboardRequest(newDashboardData, 1, 'save_dash')(dispatch, getState);
  expect(useDashboardStateStore.getState().dashboardIsSaving).toBe(true);
});

test('posts dashboard data with serialized positions on save', () => {
  const { getState, dispatch } = setup({
    dashboardState: { hasUnsavedChanges: false },
  });
  saveDashboardRequest(newDashboardData, 1, 'save_dash')(dispatch, getState);
  expect(postStub).toHaveBeenCalledTimes(1);
  const [[{ jsonPayload }]] = postStub.mock.calls;
  // The whole positions tree (parents, children, meta) must round-trip.
  expect(JSON.parse(jsonPayload.json_metadata).positions).toEqual(
    newDashboardData.positions,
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

test('stores the overwrite metadata when an inspect value has diff', async () => {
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
      expect(
        useDashboardStateStore.getState().overwriteConfirmMetadata?.dashboardId,
      ).toBe(id),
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
    await expect(thunk(dispatch, getState)).rejects.toThrow();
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
    await expect(thunk(dispatch, getState)).rejects.toThrow();
    await waitFor(() =>
      expect(findDangerToast(dispatch)?.payload.text).toContain(
        'unexpected boom',
      ),
    );
  } finally {
    restoreFeatureFlagMock();
  }
});

test('rejects when the PUT fails so callers can detect save failure', async () => {
  const { getState, dispatch } = setup();
  putStub.mockRejectedValue(new Response('500', { status: 500 }));

  await expect(
    saveDashboardRequest(
      newDashboardData,
      1,
      SAVE_TYPE_OVERWRITE_CONFIRMED,
    )(dispatch, getState),
  ).rejects.toBeDefined();
  expect(putStub).toHaveBeenCalledTimes(1);
});

test('rejects when the copy POST fails so a failed Save As is not treated as success', async () => {
  const { getState, dispatch } = setup();
  postStub.mockRejectedValue(new Response('500', { status: 500 }));

  await expect(
    saveDashboardRequest(
      newDashboardData,
      1,
      SAVE_TYPE_NEWDASHBOARD,
    )(dispatch, getState),
  ).rejects.toBeDefined();
  expect(postStub).toHaveBeenCalledTimes(1);
});

test('invalidates the detail cache on a successful in-place save', async () => {
  // In-place saves run through this thunk, so detail invalidation lives here
  // to keep OverwriteConfirmModal's direct dispatch consistent with
  // useSaveDashboard.
  const id = 192;
  const { getState, dispatch } = setup();
  const invalidateSpy = jest.spyOn(queryClient, 'invalidateQueries');

  await saveDashboardRequest(
    newDashboardData,
    id,
    SAVE_TYPE_OVERWRITE_CONFIRMED,
  )(dispatch, getState);

  expect(invalidateSpy).toHaveBeenCalledWith({
    queryKey: dashboardKeys.detail(id),
  });
  invalidateSpy.mockRestore();
});

test('rebaselines the discard snapshot to the saved state on an in-place save', async () => {
  // The live stores hold the saved state after a save, so the snapshot is
  // rebaselined to it (not dropped) and a later discard stays in place.
  const id = 192;
  const { getState, dispatch } = setup();
  queryClient.setQueryData(dashboardKeys.hydrationPayload(id), {
    dashboardLayout: { present: { OLD: { id: 'OLD' } } },
    sliceEntities: { slices: {} },
    zustandStateSeed: { hasUnsavedChanges: true },
  });
  useDashboardLayoutStore.setState({
    layout: { NEW: { id: 'NEW' } } as unknown as DashboardLayout,
  });

  await saveDashboardRequest(
    newDashboardData,
    id,
    SAVE_TYPE_OVERWRITE_CONFIRMED,
  )(dispatch, getState);

  const snapshot = queryClient.getQueryData(
    dashboardKeys.hydrationPayload(id),
  ) as { dashboardLayout: { present: Record<string, unknown> } };
  expect(snapshot.dashboardLayout.present).toEqual({ NEW: { id: 'NEW' } });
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
  const sourceMetadata = {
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
        crossFilters: { scope: 'global' as const, chartsInScope: [] },
      },
    },
    global_chart_configuration: {
      scope: { rootPath: ['ROOT_ID'], excluded: [] },
      chartsInScope: [],
    },
  };
  const layout = {
    'CHART-1': chartLayoutItem(1),
    'CHART-2': chartLayoutItem(2),
  } as unknown as DashboardLayout;
  const charts = { 1: chart(1), 2: chart(2) };
  const { getState, dispatch } = setup({
    charts,
    dashboardInfo: { id: sourceDashboardId, metadata: sourceMetadata },
  });
  useDashboardLayoutStore.setState({ layout });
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
    .mockResolvedValue({ json: { result: {} } } as unknown as JsonResponse);
  try {
    postStub.mockRestore();
    postStub = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
      json: { result: { id: 999, last_modified_time: 0 } },
    } as unknown as JsonResponse);

    await saveDashboardRequest(
      { ...newDashboardData, duplicate_slices: true },
      sourceDashboardId,
      SAVE_TYPE_NEWDASHBOARD,
    )(dispatch, getState);

    await waitFor(() => expect(mockNavigateTo).toHaveBeenCalled());
    expect(useDashboardInfoStore.getState().dashboardInfo.metadata).toBe(
      sourceMetadata,
    );
    expect(requestStub).not.toHaveBeenCalled();
    expect(putStub).not.toHaveBeenCalled();
    const [[{ endpoint, jsonPayload }]] = postStub.mock.calls;
    expect(endpoint).toBe(`/api/v1/dashboard/${sourceDashboardId}/copy/`);
    const metadata = JSON.parse(jsonPayload.json_metadata);
    const { chartConfiguration, globalChartConfiguration } =
      getCrossFiltersConfiguration(
        layout,
        sourceMetadata,
        charts as unknown as RootState['charts'],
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
    expect(useDashboardStateStore.getState().copyAdjustConfirmMetadata).toEqual(
      {
        dashboardId: 7,
        data: newDashboardData,
        adjustments,
        fingerprint: 'fingerprint-1',
        changed: false,
      },
    ),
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
  } as unknown as JsonResponse);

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
    expect(useDashboardStateStore.getState().copyAdjustConfirmMetadata).toEqual(
      expect.objectContaining({
        fingerprint: 'fingerprint-2',
        changed: true,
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
  } as unknown as JsonResponse);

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
  } as unknown as JsonResponse);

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
  } as unknown as JsonResponse);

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
  await expect(thunk(dispatch, getState)).rejects.toBeDefined();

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
  await expect(thunk(dispatch, getState)).rejects.toBeDefined();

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
      return (action as (...args: unknown[]) => unknown)(dispatch, getState);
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
      return (action as (...args: unknown[]) => unknown)(dispatch, getState);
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
      return (action as (...args: unknown[]) => unknown)(dispatch, getState);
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
      return (action as (...args: unknown[]) => unknown)(dispatch, getState);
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
      return (action as (...args: unknown[]) => unknown)(dispatch, getState);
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
      return (action as (...args: unknown[]) => unknown)(dispatch, getState);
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

function setupRefresh() {
  const context = setup({
    dashboardState: { isFiltersRefreshing: false },
    dashboardInfo: {
      metadata: {},
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
    },
  });
  const recordRefreshTime = jest.fn(
    useDashboardStateStore.getState().recordRefreshTime,
  );
  useDashboardStateStore.setState({ recordRefreshTime });
  return { ...context, recordRefreshTime };
}

test('onRefresh marks refresh complete and triggers filters refresh by default', async () => {
  const { dispatch, recordRefreshTime } = setupRefresh();

  await onRefresh([1], true, 0, 10)(dispatch);

  expect(recordRefreshTime).toHaveBeenCalledTimes(1);
  expect(useDashboardStateStore.getState().isRefreshing).toBe(false);
  expect(useDashboardStateStore.getState().isFiltersRefreshing).toBe(true);
  expect(useDashboardStateStore.getState().isFiltersRefreshForced).toBe(true);
});

test('onRefresh skips filter refresh when requested', async () => {
  const { dispatch, recordRefreshTime } = setupRefresh();

  await onRefresh([1], true, 0, 10, true)(dispatch);

  expect(recordRefreshTime).toHaveBeenCalledTimes(1);
  expect(useDashboardStateStore.getState().isRefreshing).toBe(false);
  expect(useDashboardStateStore.getState().isFiltersRefreshing).toBe(false);
});

test('onRefresh skips the refresh record and filters refresh for lazy-loaded tabs', async () => {
  const { dispatch, recordRefreshTime } = setupRefresh();

  await onRefresh([1], true, 0, 10, false, true)(dispatch);

  expect(recordRefreshTime).not.toHaveBeenCalled();
  expect(useDashboardStateStore.getState().isRefreshing).toBe(false);
  expect(useDashboardStateStore.getState().isFiltersRefreshing).toBe(false);
});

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

  const { metadata } = useDashboardInfoStore.getState().dashboardInfo;

  // The bug this guards: `result` is absent on a 202, so the success path
  // read `undefined.json_metadata` and the save threw.
  await expect(
    saveDashboardRequest(
      newDashboardData,
      1,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState),
  ).resolves.not.toThrow();

  expect(useDashboardInfoStore.getState().dashboardInfo.metadata).toBe(
    metadata,
  );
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
  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(false);
  expect(useDashboardStateStore.getState().dashboardIsSaving).toBe(false);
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
    const { getState, dispatch } = setup();
    useDashboardLayoutStore.setState({
      layout: positions as unknown as DashboardLayout,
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
  const positions = {
    ROOT_ID: { id: 'ROOT_ID', type: 'ROOT', children: ['TAB-new'], meta: {} },
    'TAB-new': {
      id: 'TAB-new',
      type: 'TAB',
      children: [],
      meta: { text: 'EMEA' },
    },
  } as unknown as DashboardLayout;
  const { getState, dispatch } = setup({ dashboardState: { editMode: true } });
  useDashboardLayoutStore.setState({ layout: positions });
  clearLayoutHistory();
  putStub.mockRejectedValue({ statusText: 'Save failed' });

  await expect(
    saveDashboardRequest(
      {
        ...newDashboardData,
        css: 'body { color: red; }',
        positions,
        metadata: { positions },
      },
      1,
      SAVE_TYPE_OVERWRITE,
    )(dispatch, getState),
  ).rejects.toBeDefined();
  expect(useDashboardStateStore.getState().editMode).toBe(true);
  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(true);

  undoLayout();

  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(true);
  expect(
    useDashboardLayoutStore.getState().layout['TAB-new'].meta.urlName,
  ).toBe('emea');
  expect(useDashboardLayoutStore.temporal.getState().pastStates).toHaveLength(
    0,
  );
});

function setupLabelsColorSync(metadata: Record<string, unknown>) {
  return setup({
    dashboardState: { labelsColorMapMustSync: false },
    dashboardInfo: { id: 1, metadata },
  });
}

const storedMetadata = () =>
  useDashboardInfoStore.getState().dashboardInfo.metadata;

const storedLabelColors = () =>
  (storedMetadata() as unknown as { map_label_colors: object })
    .map_label_colors;

test('ensureSyncedLabelsColorMap pins rendered labels when the stored map is empty', () => {
  jest.useFakeTimers();
  getLabelsColorMap().reset();
  getLabelsColorMap().addSlice('Alpha', '#111111', 1);
  getLabelsColorMap().addSlice('Beta', '#222222', 2);
  const metadata = { map_label_colors: {}, label_colors: {} };
  const { dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata)(dispatch);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors()).toEqual({
    Alpha: '#111111',
    Beta: '#222222',
  });
  expect(useDashboardStateStore.getState().labelsColorMapMustSync).toBe(true);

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
  const { dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata)(dispatch);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors()).toEqual({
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
  const { dispatch } = setupLabelsColorSync(dispatchedMetadata);

  ensureSyncedLabelsColorMap(dispatchedMetadata)(dispatch);
  // a new color scheme replaces the stored map while the sync is pending
  jest.advanceTimersByTime(250);
  const replaced = {
    map_label_colors: { Alpha: '#aaaaaa', Gamma: '#cccccc' },
    label_colors: {},
  };
  useDashboardInfoStore.setState({
    dashboardInfo: { id: 1, metadata: replaced } as unknown as DashboardInfo,
  });
  jest.advanceTimersByTime(250);

  // the stale snapshot colors must not be written back
  expect(storedMetadata()).toBe(replaced);
  expect(useDashboardStateStore.getState().labelsColorMapMustSync).toBe(false);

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
  const { dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata, true)(dispatch);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors()).toEqual({
    Alpha: '#111111',
    Beta: '#222222',
  });
  expect(useDashboardStateStore.getState().labelsColorMapMustSync).toBe(true);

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
  const { dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata, true)(dispatch);
  jest.advanceTimersByTime(500);

  expect(storedLabelColors()).toEqual({ Alpha: '#111111' });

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
  const { dispatch } = setupLabelsColorSync(metadata);

  ensureSyncedLabelsColorMap(metadata, true)(dispatch);
  jest.advanceTimersByTime(500);

  expect(storedMetadata()).toBe(metadata);
  expect(useDashboardStateStore.getState().labelsColorMapMustSync).toBe(false);

  getLabelsColorMap().reset();
  jest.useRealTimers();
});

function setupColorPersist(canEdit: boolean) {
  setup({
    dashboardState: {
      labelsColorMapMustSync: true,
      sharedLabelsColorsMustSync: false,
    },
    dashboardInfo: {
      id: 1,
      dash_edit_perm: canEdit,
      metadata: { map_label_colors: { Alpha: '#111111' } },
    },
  });
}

test('persistDashboardLabelsColor stores the colors for users who can edit', async () => {
  setupColorPersist(true);

  await persistDashboardLabelsColor()();

  expect(putStub).toHaveBeenCalledWith(
    expect.objectContaining({
      endpoint: '/api/v1/dashboard/1/colors?mark_updated=false',
    }),
  );
});

test('persistDashboardLabelsColor skips the request for users who cannot edit', async () => {
  setupColorPersist(false);

  await persistDashboardLabelsColor()();

  expect(putStub).not.toHaveBeenCalled();
  expect(useDashboardStateStore.getState().labelsColorMapMustSync).toBe(false);
});
