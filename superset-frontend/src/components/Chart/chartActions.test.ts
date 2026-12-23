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
import URI from 'urijs';
import fetchMock from 'fetch-mock';

import {
  FeatureFlag,
  SupersetClient,
  getChartMetadataRegistry,
  getChartBuildQueryRegistry,
  QueryFormData,
  JsonObject,
  QueryData,
  AnnotationLayer,
  AnnotationType,
  AnnotationSourceType,
  AnnotationStyle,
} from '@superset-ui/core';
import { prepareMultiDatasetRequests } from '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/prepare';
import { MultiDatasetValidationError } from '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/types';
import * as toastActions from 'src/components/MessageToasts/actions';
import * as exploreUtils from 'src/explore/exploreUtils';
import * as actions from 'src/components/Chart/chartAction';
import * as asyncEvent from 'src/middleware/asyncEvent';
import { handleChartDataResponse } from 'src/components/Chart/chartAction';
import * as dataMaskActions from 'src/dataMask/actions';

import configureMockStore from 'redux-mock-store';
import { waitFor } from 'spec/helpers/testing-library';
import thunk from 'redux-thunk';
import { initialState } from 'src/SqlLab/fixtures';

/** A 200 response never re-issues, so the refetch must not be called. */
const neverRefetch = () =>
  Promise.reject(new Error('refetch should not be called'));

interface MockState {
  charts: {
    [key: string]: {
      latestQueryFormData?: {
        time_grain_sqla?: string;
        granularity_sqla?: string;
      };
      queryController?: AbortController;
    };
  };
  common: {
    conf: {
      SUPERSET_WEBSERVER_TIMEOUT?: number;
    };
  };
}

const middlewares = [thunk];
const mockStore = configureMockStore(middlewares);

const mockGetState = (): MockState => ({
  charts: {
    chartKey: {
      latestQueryFormData: {
        time_grain_sqla: 'P1D',
        granularity_sqla: 'Date',
      },
    },
  },
  common: {
    conf: {},
  },
});

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  getColumnLabel: (column: unknown) =>
    typeof column === 'string' ? column : String(column),
  getChartMetadataRegistry: jest.fn(),
  getChartBuildQueryRegistry: jest.fn(),
}));

jest.mock(
  '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/prepare',
  () => ({
    ...jest.requireActual(
      '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/prepare',
    ),
    prepareMultiDatasetRequests: jest.fn(),
  }),
);

const mockedPrepareMultiDatasetRequests =
  prepareMultiDatasetRequests as jest.MockedFunction<
    typeof prepareMultiDatasetRequests
  >;
const mockedGetChartMetadataRegistry =
  getChartMetadataRegistry as jest.MockedFunction<
    typeof getChartMetadataRegistry
  >;
const mockedGetChartBuildQueryRegistry =
  getChartBuildQueryRegistry as jest.MockedFunction<
    typeof getChartBuildQueryRegistry
  >;

const MOCK_URL = '/mockURL';
let dispatch: jest.Mock;
let getExploreUrlStub: jest.SpyInstance;
let getChartDataUriStub: jest.SpyInstance;
let buildV1ChartDataPayloadStub: jest.SpyInstance;
let waitForAsyncDataStub: jest.SpyInstance;
let fakeMetadata: { viz_type?: string };

beforeAll(() => {
  fetchMock.get('glob:*api/v1/security/csrf_token/*', { result: '1234' });
});

const setupDefaultFetchMock = (): void => {
  fetchMock.post(`glob:*${MOCK_URL}*`, { json: {} }, { name: MOCK_URL });
};

// These hooks used to live inside describe blocks. A file-level beforeEach
// applies to every test, so the async 202 route and the v1 metadata must be
// opted into by the tests that need them.
const setupChartActionTest = (): void => {
  setupDefaultFetchMock();
  dispatch = jest.fn();
  getExploreUrlStub = jest
    .spyOn(exploreUtils, 'getExploreUrl')
    .mockImplementation(() => MOCK_URL);
  getChartDataUriStub = jest
    .spyOn(exploreUtils, 'getChartDataUri')
    .mockImplementation(({ qs }: { qs?: Record<string, unknown> }) =>
      URI(MOCK_URL).query(qs || {}),
    );
  buildV1ChartDataPayloadStub = jest
    .spyOn(exploreUtils, 'buildV1ChartDataPayload')
    .mockResolvedValue({
      some_param: 'fake query!',
      result_type: 'full',
      result_format: 'json',
    } as unknown as Awaited<
      ReturnType<typeof exploreUtils.buildV1ChartDataPayload>
    >);
  fakeMetadata = {};
  mockedGetChartMetadataRegistry.mockImplementation(
    () =>
      ({
        get: () => fakeMetadata,
      }) as unknown as ReturnType<typeof getChartMetadataRegistry>,
  );
  mockedGetChartBuildQueryRegistry.mockImplementation(
    () =>
      ({
        get: () => () => ({
          some_param: 'fake query!',
          result_type: 'full',
          result_format: 'json',
        }),
      }) as unknown as ReturnType<typeof getChartBuildQueryRegistry>,
  );
  waitForAsyncDataStub = jest
    .spyOn(asyncEvent, 'waitForAsyncData')
    // New contract: resolve by invoking the caller-provided refetch thunk,
    // forwarding the job's task_ids as the per-query forced-refresh nonces.
    .mockImplementation(
      (job: unknown, refetch: (nonces?: string[]) => Promise<unknown>) =>
        refetch((job as asyncEvent.AsyncJob)?.task_ids),
    );
};

const teardownChartActionTest = (): void => {
  getExploreUrlStub.mockRestore();
  getChartDataUriStub.mockRestore();
  buildV1ChartDataPayloadStub.mockRestore();
  fetchMock.clearHistory().removeRoutes();
  waitForAsyncDataStub.mockRestore();

  (
    global as unknown as { featureFlags: Record<string, boolean> }
  ).featureFlags = {
    [FeatureFlag.GlobalAsyncQueries]: false,
  };
};

const useV1ChartMetadata = (): void => {
  fakeMetadata = { viz_type: 'my_viz' };
};

const useAsyncChartDataRoute = (): void => {
  (
    global as unknown as { featureFlags: Record<string, boolean> }
  ).featureFlags = {
    [FeatureFlag.GlobalAsyncQueries]: true,
  };
  // Simulate the server dispatching the query asynchronously so
  // handleChartDataResponse delegates to waitForAsyncData.
  fetchMock.removeRoute(MOCK_URL);
  fetchMock.post(
    `glob:*${MOCK_URL}*`,
    { status: 202, body: { task_ids: ['task-1'] } },
    { name: MOCK_URL },
  );
};

const restoreDefaultChartDataRoute = (): void => {
  fetchMock.removeRoute(MOCK_URL);
  setupDefaultFetchMock();
};

const runChartActionTest = async (
  fn: () => Promise<void>,
  options?: { v1?: boolean; asyncQuery?: boolean; clearMocks?: boolean },
): Promise<void> => {
  setupChartActionTest();
  if (options?.v1) {
    useV1ChartMetadata();
  }
  if (options?.asyncQuery) {
    useAsyncChartDataRoute();
  }
  if (options?.clearMocks) {
    jest.clearAllMocks();
  }
  try {
    await fn();
  } finally {
    if (options?.asyncQuery) {
      restoreDefaultChartDataRoute();
    }
    teardownChartActionTest();
  }
};

test('should drop stale success dispatches when a newer controller has replaced ours in state', async () => {
  await runChartActionTest(async () => {
    const chartKey = 'stale_success_test';
    const formData: Partial<QueryFormData> = {
      slice_id: 456,
      datasource: 'table__1',
      viz_type: 'table',
    };
    // A controller belonging to a *newer* in-flight request, already stored
    // in state by the time this thunk's response resolves.
    const newerController = new AbortController();
    const state: MockState = {
      charts: {
        [chartKey]: {
          queryController: newerController,
        },
      },
      common: {
        conf: {
          SUPERSET_WEBSERVER_TIMEOUT: 60,
        },
      },
    };
    const getState = jest.fn(() => state);
    const dispatchMock = jest.fn();
    const getChartDataRequestSpy = jest
      .spyOn(actions, 'getChartDataRequest')
      .mockResolvedValue({
        response: { status: 200 } as Response,
        json: { result: [{ data: [{ stale: true }] }] },
      });
    const handleChartDataResponseSpy = jest
      .spyOn(actions, 'handleChartDataResponse')
      .mockResolvedValue([{ data: [{ stale: true }] }]);
    const updateDataMaskSpy = jest
      .spyOn(dataMaskActions, 'updateDataMask')
      .mockReturnValue({ type: 'UPDATE_DATA_MASK' } as ReturnType<
        typeof dataMaskActions.updateDataMask
      >);
    const getQuerySettingsStub = jest
      .spyOn(exploreUtils, 'getQuerySettings')
      .mockReturnValue([false, () => {}] as unknown as ReturnType<
        typeof exploreUtils.getQuerySettings
      >);

    try {
      const thunkAction = actions.exploreJSON(
        formData as QueryFormData,
        false,
        undefined,
        chartKey,
      );
      await thunkAction(
        dispatchMock as unknown as actions.ChartThunkDispatch,
        getState as unknown as () => actions.RootState,
        undefined,
      );

      // CHART_UPDATE_STARTED is fine (it ran before the gate),
      // but CHART_UPDATE_SUCCEEDED must NOT have fired with the stale data.
      const dispatchedTypes = dispatchMock.mock.calls.map(
        ([action]) => action?.type,
      );
      expect(dispatchedTypes).toContain(actions.CHART_UPDATE_STARTED);
      expect(dispatchedTypes).not.toContain(actions.CHART_UPDATE_SUCCEEDED);
    } finally {
      getChartDataRequestSpy.mockRestore();
      handleChartDataResponseSpy.mockRestore();
      updateDataMaskSpy.mockRestore();
      getQuerySettingsStub.mockRestore();
    }
  });
});

test('should defer abort of previous controller to avoid Redux state mutation', async () => {
  await runChartActionTest(async () => {
    jest.useFakeTimers();
    const chartKey = 'defer_abort_test';
    const formData: Partial<QueryFormData> = {
      slice_id: 123,
      datasource: 'table__1',
      viz_type: 'table',
    };
    const oldController = new AbortController();
    const abortSpy = jest.spyOn(oldController, 'abort');
    const state: MockState = {
      charts: {
        [chartKey]: {
          queryController: oldController,
        },
      },
      common: {
        conf: {
          SUPERSET_WEBSERVER_TIMEOUT: 60,
        },
      },
    };
    const getState = jest.fn(() => state);
    const dispatchMock = jest.fn();
    const getChartDataRequestSpy = jest
      .spyOn(actions, 'getChartDataRequest')
      .mockResolvedValue({
        response: { status: 200 } as Response,
        json: { result: [] },
      });
    const handleChartDataResponseSpy = jest
      .spyOn(actions, 'handleChartDataResponse')
      .mockResolvedValue([]);
    const updateDataMaskSpy = jest
      .spyOn(dataMaskActions, 'updateDataMask')
      .mockReturnValue({ type: 'UPDATE_DATA_MASK' } as ReturnType<
        typeof dataMaskActions.updateDataMask
      >);
    const getQuerySettingsStub = jest
      .spyOn(exploreUtils, 'getQuerySettings')
      .mockReturnValue([false, () => {}] as unknown as ReturnType<
        typeof exploreUtils.getQuerySettings
      >);

    try {
      const thunkAction = actions.exploreJSON(
        formData as QueryFormData,
        false,
        undefined,
        chartKey,
      );
      const promise = thunkAction(
        dispatchMock as unknown as actions.ChartThunkDispatch,
        getState as unknown as () => actions.RootState,
        undefined,
      );

      expect(abortSpy).not.toHaveBeenCalled();
      expect(oldController.signal.aborted).toBe(false);

      jest.runOnlyPendingTimers();

      expect(abortSpy).toHaveBeenCalledTimes(1);
      expect(oldController.signal.aborted).toBe(true);

      await promise;
    } finally {
      getChartDataRequestSpy.mockRestore();
      handleChartDataResponseSpy.mockRestore();
      updateDataMaskSpy.mockRestore();
      getQuerySettingsStub.mockRestore();
      abortSpy.mockRestore();
      jest.useRealTimers();
    }
  });
});

test('should query with the built query', async () => {
  await runChartActionTest(
    async () => {
      const actionThunk = actions.postChartFormData(
        {} as QueryFormData,
        false,
        undefined,
        undefined,
      );
      await actionThunk(
        dispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      expect(fetchMock.callHistory.calls(MOCK_URL)).toHaveLength(1);
      expect(fetchMock.callHistory.calls(MOCK_URL)[0].options.body).toBe(
        JSON.stringify({
          some_param: 'fake query!',
          result_type: 'full',
          result_format: 'json',
        }),
      );
      expect(dispatch.mock.calls[0][0].type).toBe(actions.CHART_UPDATE_STARTED);
    },
    { v1: true },
  );
});

test('should handle the bigint without regression', async () => {
  await runChartActionTest(
    async () => {
      getChartDataUriStub.mockRestore();
      const mockBigIntUrl = '/mock/chart/data/bigint';
      const expectedBigNumber = '9223372036854775807';
      fetchMock.post(mockBigIntUrl, `{ "value": ${expectedBigNumber} }`, {
        name: mockBigIntUrl,
      });
      getChartDataUriStub = jest
        .spyOn(exploreUtils, 'getChartDataUri')
        .mockImplementation(() => URI(mockBigIntUrl));

      const { json } = await actions.getChartDataRequest({
        formData: fakeMetadata as QueryFormData,
      });

      expect(fetchMock.callHistory.calls(mockBigIntUrl)).toHaveLength(1);
      expect((json as JsonObject).value.toString()).toEqual(expectedBigNumber);
    },
    { v1: true },
  );
});

test('should send BigInt filter values in the chart data request body', async () => {
  await runChartActionTest(
    async () => {
      buildV1ChartDataPayloadStub.mockResolvedValue({
        queries: [
          { filters: [{ col: 'id', op: 'IN', val: [284093548321816582n] }] },
        ],
      } as unknown as Awaited<
        ReturnType<typeof exploreUtils.buildV1ChartDataPayload>
      >);

      await actions.getChartDataRequest({
        formData: fakeMetadata as QueryFormData,
      });

      expect(fetchMock.callHistory.calls(MOCK_URL)).toHaveLength(1);
      expect(fetchMock.callHistory.calls(MOCK_URL)[0].options.body).toBe(
        '{"queries":[{"filters":[{"col":"id","op":"IN","val":["284093548321816582"]}]}]}',
      );
    },
    { v1: true },
  );
});

test('handleChartDataResponse should return result if GlobalAsyncQueries flag is disabled', async () => {
  await runChartActionTest(
    async () => {
      const result = await handleChartDataResponse(
        { status: 200 } as Response,
        {
          result: [
            1, 2, 3,
          ] as unknown as actions.ChartDataRequestResponse['json']['result'],
        },
        neverRefetch,
      );
      expect(result).toEqual([1, 2, 3]);
    },
    { v1: true },
  );
});

test('handleChartDataResponse should handle responses when GlobalAsyncQueries flag is enabled and results are returned synchronously', async () => {
  await runChartActionTest(
    async () => {
      (
        global as unknown as { featureFlags: Record<string, boolean> }
      ).featureFlags = {
        [FeatureFlag.GlobalAsyncQueries]: true,
      };
      const result = await handleChartDataResponse(
        { status: 200 } as Response,
        {
          result: [
            1, 2, 3,
          ] as unknown as actions.ChartDataRequestResponse['json']['result'],
        },
        neverRefetch,
      );
      expect(result).toEqual([1, 2, 3]);
    },
    { v1: true },
  );
});

test('handleChartDataResponse should handle responses when GlobalAsyncQueries flag is enabled and query is running asynchronously', async () => {
  await runChartActionTest(
    async () => {
      (
        global as unknown as { featureFlags: Record<string, boolean> }
      ).featureFlags = {
        [FeatureFlag.GlobalAsyncQueries]: true,
      };
      // On 202 the body is the async job ({task_ids}); once the tasks resolve
      // (stubbed waitForAsyncData invokes the refetch), the re-request returns
      // the cached data.
      const refetch = jest
        .fn()
        .mockResolvedValue([1, 2, 3] as unknown as QueryData[]);
      const result = await handleChartDataResponse(
        { status: 202 } as Response,
        {
          task_ids: ['task-1'],
        } as unknown as actions.ChartDataRequestResponse['json'],
        refetch,
      );
      expect(refetch).toHaveBeenCalledTimes(1);
      expect(result).toEqual([1, 2, 3]);
    },
    { v1: true },
  );
});

test('dispatches addWarningToast when a query response includes a warning', async () => {
  await runChartActionTest(
    async () => {
      const warningMessage =
        'Results truncated to 1,000 rows due to memory constraints.';
      fetchMock.removeRoute(MOCK_URL);
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        { result: [{ warning: warningMessage }] },
        { name: MOCK_URL },
      );
      const addWarningToastSpy = jest.spyOn(toastActions, 'addWarningToast');

      const actionThunk = actions.postChartFormData(
        { viz_type: 'my_viz' } as QueryFormData,
        false,
        undefined,
        undefined,
      );
      await actionThunk(
        dispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      expect(addWarningToastSpy).toHaveBeenCalledWith(warningMessage, {
        noDuplicate: true,
      });
      addWarningToastSpy.mockRestore();
      fetchMock.removeRoute(MOCK_URL);
      setupDefaultFetchMock();
    },
    { v1: true },
  );
});

test('does not dispatch addWarningToast when no query response has a warning', async () => {
  await runChartActionTest(
    async () => {
      const addWarningToastSpy = jest.spyOn(toastActions, 'addWarningToast');

      const actionThunk = actions.postChartFormData(
        { viz_type: 'my_viz' } as QueryFormData,
        false,
        undefined,
        undefined,
      );
      await actionThunk(
        dispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      expect(addWarningToastSpy).not.toHaveBeenCalled();
      addWarningToastSpy.mockRestore();
    },
    { v1: true },
  );
});

test('dispatches CHART_UPDATE_FAILED with the array as-is when waitForAsyncData rejects with an array of client error objects', async () => {
  await runChartActionTest(
    async () => {
      const clientErrors = [{ error: 'cached-data fetch failed' }];
      waitForAsyncDataStub.mockImplementation(() =>
        Promise.reject(clientErrors),
      );

      const actionThunk = actions.postChartFormData(
        { viz_type: 'my_viz' } as QueryFormData,
        false,
        undefined,
        undefined,
      );
      await actionThunk(
        dispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      const updateFailedAction = dispatch.mock.calls.find(
        ([action]) => action?.type === actions.CHART_UPDATE_FAILED,
      )?.[0];
      expect(updateFailedAction).toBeDefined();
      expect(updateFailedAction.queriesResponse).toEqual(clientErrors);
    },
    { v1: true, asyncQuery: true },
  );
});

test('dispatches CHART_UPDATE_FAILED wrapping the error object when waitForAsyncData rejects with a normalized async-event error', async () => {
  await runChartActionTest(
    async () => {
      const asyncEventError = { error: 'query failed', errors: [] };
      waitForAsyncDataStub.mockImplementation(() =>
        Promise.reject(asyncEventError),
      );

      const actionThunk = actions.postChartFormData(
        { viz_type: 'my_viz' } as QueryFormData,
        false,
        undefined,
        undefined,
      );
      await actionThunk(
        dispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      const updateFailedAction = dispatch.mock.calls.find(
        ([action]) => action?.type === actions.CHART_UPDATE_FAILED,
      )?.[0];
      expect(updateFailedAction).toBeDefined();
      expect(updateFailedAction.queriesResponse).toEqual([asyncEventError]);
    },
    { v1: true, asyncQuery: true },
  );
});

test('dispatches CHART_UPDATE_FAILED with a parsed error when the pre-cache probe rejects with a raw Response', async () => {
  await runChartActionTest(
    async () => {
      const rawResponse = new Response(
        JSON.stringify({ message: 'validation failed' }),
        { status: 400, statusText: 'Bad Request' },
      );
      waitForAsyncDataStub.mockImplementation(() =>
        Promise.reject(rawResponse),
      );

      const actionThunk = actions.postChartFormData(
        { viz_type: 'my_viz' } as QueryFormData,
        false,
        undefined,
        undefined,
      );
      await actionThunk(
        dispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      const updateFailedAction = dispatch.mock.calls.find(
        ([action]) => action?.type === actions.CHART_UPDATE_FAILED,
      )?.[0];
      expect(updateFailedAction).toBeDefined();
      expect(updateFailedAction.queriesResponse[0].error).toBe(
        'validation failed',
      );
    },
    { v1: true, asyncQuery: true },
  );
});

test('shows the time range limit error of the re-sent request after a task fails on the limits', async () => {
  await runChartActionTest(
    async () => {
      const limitError = {
        error_type: 'TIME_RANGE_LIMIT_ERROR',
        message: "Range can't be longer than 7 days. This one is 30 days.",
        level: 'error',
        extra: { reason_code: 'MAX_SPAN_EXCEEDED', rule: 'max_span' },
      };
      fetchMock.removeRoute(MOCK_URL);
      let calls = 0;
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        () => {
          calls += 1;
          return calls === 1
            ? { status: 202, body: { task_ids: ['task-1'] } }
            : { status: 400, body: { errors: [limitError] } };
        },
        { name: MOCK_URL },
      );
      waitForAsyncDataStub.mockImplementation(
        (_job: unknown, refetch: () => Promise<unknown>) => refetch(),
      );

      const actionThunk = actions.postChartFormData(
        { viz_type: 'my_viz' } as QueryFormData,
        false,
        undefined,
        undefined,
      );
      await actionThunk(
        dispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      expect(calls).toBe(2);
      const updateFailedAction = dispatch.mock.calls.find(
        ([action]) => action?.type === actions.CHART_UPDATE_FAILED,
      )?.[0];
      expect(updateFailedAction).toBeDefined();
      expect(updateFailedAction.queriesResponse[0].errors).toEqual([
        limitError,
      ]);
    },
    { v1: true, asyncQuery: true },
  );
});

test('rejects rather than treating a repeat 202 body as chart data', async () => {
  await runChartActionTest(
    async () => {
      // Regression: the post-completion re-issue is always synchronous, so a
      // 202 body ({task_ids}) can never reach a consumer as if it were rows.
      // The route mocked above answers 202 for every POST.
      await expect(
        actions.requestChartDataResolved({
          formData: { viz_type: 'my_viz' } as QueryFormData,
        }),
      ).rejects.toThrow('unexpected response status (202)');

      // The initial async submit plus exactly one synchronous re-issue.
      const history = fetchMock.callHistory.calls(`glob:*${MOCK_URL}*`);
      expect(history).toHaveLength(2);
      expect(String(history[1].options.body)).not.toContain('async_mode');

      // The initial async submit carries this tab's id, so the backend can
      // ref-count the tab as a consumer of the (shared) chart-data task.
      const initialBody = JSON.parse(String(history[0].options.body));
      expect(initialBody.async_mode).toBe(true);
      expect(typeof initialBody.tab_id).toBe('string');
      expect(initialBody.tab_id.length).toBeGreaterThan(0);
      // A non-forced read-back is marked too (as a query arg, so an older
      // backend ignores it); the submit is not.
      expect(history[0].url).not.toContain('async_read_back');
      expect(history[1].url).toContain('async_read_back=true');
      expect(String(history[1].options.body)).not.toContain('async_read_back');
    },
    { v1: true, asyncQuery: true },
  );
});

test('re-issues synchronously after async completion, reading the warm cache', async () => {
  await runChartActionTest(
    async () => {
      // 1: initial async request → 202; 2: the post-completion re-issue is
      // synchronous and returns the payload inline (200). No third call and no
      // second background task.
      fetchMock.removeRoute(MOCK_URL);
      let calls = 0;
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        () => {
          calls += 1;
          return calls === 1
            ? { status: 202, body: { task_ids: ['task-1'] } }
            : { status: 200, body: { result: [{ data: [1, 2, 3] }] } };
        },
        { name: MOCK_URL },
      );

      const actionThunk = actions.postChartFormData(
        { viz_type: 'my_viz' } as QueryFormData,
        true, // force: the async task computes fresh, the re-issue reads its result
        undefined,
        undefined,
      );
      await actionThunk(
        dispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      // Exactly two requests: the async submit, then one synchronous re-issue —
      // no repeat-202 loop and no duplicate background task.
      expect(calls).toBe(2);
      const history = fetchMock.callHistory.calls(`glob:*${MOCK_URL}*`);
      expect(history).toHaveLength(2);
      // Both requests keep force=true — server-side dedup (the force nonce), not
      // a client-flipped force, is what prevents the re-issue from recomputing.
      expect(history[0].url).toContain('force=true');
      expect(history[1].url).toContain('force=true');
      // The submit opts into async; the re-issue is synchronous (no new GTF task).
      expect(String(history[0].options.body)).toContain('async_mode');
      expect(String(history[1].options.body)).not.toContain('async_mode');
      // Only the read-back carries the event-log marker, so it is not counted
      // as an independent cache hit.
      expect(history[0].url).not.toContain('async_read_back');
      expect(history[1].url).toContain('async_read_back=true');
      // The forced-refresh nonce IS the async task's UUID: the submit carries
      // none (the worker stamps each query with its own task id and records the
      // marker), and the synchronous re-issue carries the 202's task_ids as the
      // per-query force nonces, so the server reads back instead of recomputing.
      const forceCalls = buildV1ChartDataPayloadStub.mock.calls.filter(
        ([arg]) => (arg as { force?: boolean }).force === true,
      );
      expect(forceCalls).toHaveLength(2);
      const submitNonces = (forceCalls[0][0] as { queryForceNonces?: string[] })
        .queryForceNonces;
      const reissueNonces = (
        forceCalls[1][0] as { queryForceNonces?: string[] }
      ).queryForceNonces;
      expect(submitNonces).toBeUndefined();
      expect(reissueNonces).toEqual(['task-1']);

      const succeeded = dispatch.mock.calls.find(
        ([action]) => action?.type === actions.CHART_UPDATE_SUCCEEDED,
      )?.[0];
      expect(succeeded).toBeDefined();
    },
    { v1: true, asyncQuery: true },
  );
});

const mockDispatch = jest.fn();

test('should dispatch annotationQueryStarted and annotationQuerySuccess on successful query', async () => {
  await runChartActionTest(
    async () => {
      const annotation = {
        name: 'Holidays',
        annotationType: AnnotationType.Event,
        sourceType: AnnotationSourceType.Native,
        color: null,
        opacity: undefined,
        style: AnnotationStyle.Solid,
        width: 1,
        showMarkers: false,
        hideLine: false,
        value: 1,
        overrides: {
          time_range: null,
        },
        show: true,
        showLabel: false,
        titleColumn: '',
        descriptionColumns: [],
        timeColumn: '',
        intervalEndColumn: '',
      } as AnnotationLayer;
      const key = undefined;

      const postSpy = jest.spyOn(SupersetClient, 'post');
      postSpy.mockImplementation(
        () =>
          Promise.resolve({ json: { result: [] } }) as unknown as ReturnType<
            typeof SupersetClient.post
          >,
      );
      const buildV1ChartDataPayloadSpy = jest.spyOn(
        exploreUtils,
        'buildV1ChartDataPayload',
      );

      const queryFunc = actions.runAnnotationQuery({ annotation, key });
      await queryFunc(
        mockDispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );

      expect(buildV1ChartDataPayloadSpy).toHaveBeenCalledWith({
        formData: {
          granularity: 'Date',
          granularity_sqla: 'Date',
          time_grain_sqla: 'P1D',
        },
        force: false,
        resultFormat: 'json',
        resultType: 'full',
      });
    },
    { clearMocks: true },
  );
});

test('should use the timeout from arguments when given', async () => {
  jest.clearAllMocks();
  const postSpy = jest.spyOn(SupersetClient, 'post');
  postSpy.mockImplementation(
    () =>
      Promise.resolve({ json: { result: [] } }) as unknown as ReturnType<
        typeof SupersetClient.post
      >,
  );
  const timeout = 10; // Set the timeout value here
  const formData: Partial<QueryFormData> = { datasource: 'table__1' }; // Set the formData here
  const key = 'chartKey'; // Set the chart key here

  const store = mockStore(initialState);
  await store.dispatch(
    actions.runAnnotationQuery({
      annotation: {
        value: 'annotationValue',
        sourceType: AnnotationSourceType.Native,
        overrides: {},
      } as unknown as AnnotationLayer,
      timeout,
      formData: formData as QueryFormData,
      key,
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
    }) as any,
  );

  const expectedPayload = {
    url: expect.any(String) as string,
    signal: expect.any(AbortSignal) as AbortSignal,
    timeout: timeout * 1000,
    headers: { 'Content-Type': 'application/json' },
    jsonPayload: expect.any(Object) as JsonObject,
  };

  expect(postSpy).toHaveBeenCalledWith(expectedPayload);
});

test('should use the timeout from common.conf when not passed as an argument', async () => {
  jest.clearAllMocks();
  const postSpy = jest.spyOn(SupersetClient, 'post');
  postSpy.mockImplementation(
    () =>
      Promise.resolve({ json: { result: [] } }) as unknown as ReturnType<
        typeof SupersetClient.post
      >,
  );
  const formData: Partial<QueryFormData> = { datasource: 'table__1' }; // Set the formData here
  const key = 'chartKey'; // Set the chart key here

  const store = mockStore(initialState);
  await store.dispatch(
    actions.runAnnotationQuery({
      annotation: {
        value: 'annotationValue',
        sourceType: AnnotationSourceType.Native,
        overrides: {},
      } as unknown as AnnotationLayer,
      timeout: undefined,
      formData: formData as QueryFormData,
      key,
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
    }) as any,
  );

  const expectedPayload = {
    url: expect.any(String) as string,
    signal: expect.any(AbortSignal) as AbortSignal,
    timeout:
      (
        initialState.common.conf as unknown as {
          SUPERSET_WEBSERVER_TIMEOUT: number;
        }
      ).SUPERSET_WEBSERVER_TIMEOUT * 1000,
    headers: { 'Content-Type': 'application/json' },
    jsonPayload: expect.any(Object) as JsonObject,
  };

  expect(postSpy).toHaveBeenCalledWith(expectedPayload);
});

// A chart whose form_data the API withheld (the viewer cannot read it) has no
// datasource. Querying it used to throw while building the query context, after
// the chart was already marked as loading, so it spun forever.
test('exploreJSON fails a chart without a datasource with an access error instead of hanging', async () => {
  const dispatchMock = jest.fn();
  const getState = jest.fn(() => ({
    charts: {},
    common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
  }));
  const getChartDataRequestSpy = jest.spyOn(actions, 'getChartDataRequest');

  try {
    const result = await actions.exploreJSON(
      { slice_id: 9 } as unknown as QueryFormData,
      false,
      undefined,
      9,
    )(
      dispatchMock as unknown as actions.ChartThunkDispatch,
      getState as unknown as () => actions.RootState,
      undefined,
    );

    expect(result).toEqual([]);
    expect(getChartDataRequestSpy).not.toHaveBeenCalled();
    const dispatched = dispatchMock.mock.calls.map(([action]) => action);
    const clearTrigger = dispatched.find(
      action => action.type === actions.TRIGGER_QUERY && action.value === false,
    );
    const failure = dispatched.find(
      action => action.type === actions.CHART_UPDATE_FAILED,
    );
    expect(clearTrigger).toBeDefined();
    expect(clearTrigger.key).toBe(9);
    expect(failure).toBeDefined();
    expect(failure.key).toBe(9);
    expect(failure.queriesResponse[0].errors[0].error_type).toBe(
      'CHART_SECURITY_ACCESS_ERROR',
    );
    // Failure must win over TRIGGER_QUERY(false), which also sets loading.
    expect(dispatched.indexOf(clearTrigger) < dispatched.indexOf(failure)).toBe(
      true,
    );
  } finally {
    getChartDataRequestSpy.mockRestore();
  }
});

test('exploreJSON aborts a query already running for a chart that turns out to have no datasource', async () => {
  const pending = new AbortController();
  const dispatchMock = jest.fn();
  const getState = jest.fn(() => ({
    charts: { 9: { queryController: pending } },
    common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
  }));

  await actions.exploreJSON(
    { slice_id: 9 } as unknown as QueryFormData,
    false,
    undefined,
    9,
  )(
    dispatchMock as unknown as actions.ChartThunkDispatch,
    getState as unknown as () => actions.RootState,
    undefined,
  );

  // The late response of the in-flight request is then dropped as stale,
  // rather than overwriting the access error.
  expect(pending.signal.aborted).toBe(true);
  const dispatched = dispatchMock.mock.calls.map(([action]) => action);
  const clearTrigger = dispatched.find(
    action => action.type === actions.TRIGGER_QUERY && action.value === false,
  );
  const failure = dispatched.find(
    action => action.type === actions.CHART_UPDATE_FAILED,
  );
  expect(clearTrigger).toBeDefined();
  expect(failure).toBeDefined();
  expect(dispatched.indexOf(clearTrigger) < dispatched.indexOf(failure)).toBe(
    true,
  );
});

// Mixed Timeseries charts whose Query B has its own dataset are checked before
// anything is sent to the backend.
const multiDatasetFormData = {
  viz_type: 'mixed_timeseries',
  datasource: '1__table',
  use_secondary_dataset: true,
  datasource_b: '2__table',
  x_axis: 'ds',
  x_axis_b: 'order_date',
  slice_id: 11,
} as unknown as QueryFormData;

const runMultiDatasetExploreJSON = async (
  dispatchMock: jest.Mock,
  formData: QueryFormData = multiDatasetFormData,
): Promise<unknown[]> => {
  mockedPrepareMultiDatasetRequests.mockClear();
  const charts: Record<string, { queryController?: AbortController }> = {};
  // Mimic the store: the controller stored by `chartUpdateStarted` is what
  // tells `exploreJSON` the run is still the latest one for the chart.
  dispatchMock.mockImplementation(action => {
    if (action?.type === actions.CHART_UPDATE_STARTED) {
      charts[action.key] = { queryController: action.queryController };
    }
  });
  const getState = jest.fn(() => ({
    charts,
    explore: {},
    datasources: {},
    common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
  }));
  return actions.exploreJSON(
    formData,
    false,
    undefined,
    11,
  )(
    dispatchMock as unknown as actions.ChartThunkDispatch,
    getState as unknown as () => actions.RootState,
    undefined,
  );
};

test('exploreJSON reports an incompatible Query B dataset as a chart error without querying', async () => {
  mockedPrepareMultiDatasetRequests.mockRejectedValueOnce(
    new MultiDatasetValidationError([
      'Dataset B has no column "ds".',
      'Time grain is not supported.',
    ]),
  );
  const dispatchMock = jest.fn();
  const buildPayloadSpy = jest.spyOn(exploreUtils, 'buildV1ChartDataPayload');

  try {
    const result = await runMultiDatasetExploreJSON(dispatchMock);

    expect(result).toEqual([]);
    expect(buildPayloadSpy).not.toHaveBeenCalled();
    const dispatched = dispatchMock.mock.calls.map(([action]) => action);
    const clearTrigger = dispatched.find(
      action => action.type === actions.TRIGGER_QUERY && action.value === false,
    );
    expect(clearTrigger).toBeDefined();
    expect(clearTrigger.key).toBe(11);
    const failure = dispatched.find(
      action => action.type === actions.CHART_UPDATE_FAILED,
    );
    expect(failure).toBeDefined();
    expect(failure.key).toBe(11);
    expect(failure.queriesResponse[0].error).toBe(
      'Dataset B has no column "ds". Time grain is not supported.',
    );
    expect(failure.queriesResponse[0].errors[0].error_type).toBe(
      'GENERIC_COMMAND_ERROR',
    );
    // Failure must win over TRIGGER_QUERY(false), which also sets loading.
    expect(dispatched.indexOf(clearTrigger) < dispatched.indexOf(failure)).toBe(
      true,
    );
  } finally {
    buildPayloadSpy.mockRestore();
  }
});

test('exploreJSON reports a Query B dataset that cannot be loaded as a chart error', async () => {
  mockedPrepareMultiDatasetRequests.mockRejectedValueOnce(
    new Error('network down'),
  );
  const dispatchMock = jest.fn();
  const buildPayloadSpy = jest.spyOn(exploreUtils, 'buildV1ChartDataPayload');

  try {
    await runMultiDatasetExploreJSON(dispatchMock);

    expect(buildPayloadSpy).not.toHaveBeenCalled();
    const dispatched = dispatchMock.mock.calls.map(([action]) => action);
    expect(
      dispatched.some(
        action =>
          action.type === actions.TRIGGER_QUERY && action.value === false,
      ),
    ).toBe(true);
    const failure = dispatched.find(
      action => action.type === actions.CHART_UPDATE_FAILED,
    );
    expect(failure.queriesResponse[0].error).toBe(
      'Could not check the Query B dataset.',
    );
  } finally {
    buildPayloadSpy.mockRestore();
  }
});

test('exploreJSON clears triggerQuery when the formula is empty so Chart does not re-fire', async () => {
  // Empty formula is the browser case that froze Explore: validation failed
  // on the early return without clearing triggerQuery, and Chart's effect
  // kept calling exploreJSON in a tight loop.
  mockedPrepareMultiDatasetRequests.mockRejectedValueOnce(
    new MultiDatasetValidationError([
      'Formula is invalid: Unexpected end of formula',
    ]),
  );
  const dispatchMock = jest.fn();

  await runMultiDatasetExploreJSON(dispatchMock, {
    ...multiDatasetFormData,
    formula_enabled: true,
    formula: '',
  });

  const dispatched = dispatchMock.mock.calls.map(([action]) => action);
  expect(
    dispatched.some(
      action => action.type === actions.TRIGGER_QUERY && action.value === false,
    ),
  ).toBe(true);
  const failure = dispatched.find(
    action => action.type === actions.CHART_UPDATE_FAILED,
  );
  expect(failure.queriesResponse[0].error).toMatch(/Formula is invalid/);
});

test('exploreJSON requests both datasets and combines their responses in A-B order', async () => {
  jest.restoreAllMocks();
  await runChartActionTest(
    async () => {
      const requestA = {
        ...multiDatasetFormData,
        _mixed_target: 'A',
      } as QueryFormData;
      const requestB = {
        ...multiDatasetFormData,
        _mixed_target: 'B',
      } as QueryFormData;
      mockedPrepareMultiDatasetRequests.mockResolvedValueOnce({
        requestA,
        requestB,
        datasetB: {},
      } as Awaited<ReturnType<typeof prepareMultiDatasetRequests>>);
      buildV1ChartDataPayloadStub.mockImplementation(async ({ formData }) => ({
        target: (formData as QueryFormData & { _mixed_target?: string })
          ._mixed_target,
        result_format: 'json',
        result_type: 'full',
      }));
      fetchMock.removeRoute(MOCK_URL);
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        ({ options }) => {
          const { target } = JSON.parse(String(options.body));
          return {
            result: [
              target === 'A'
                ? {
                    data: [{ ds: '2026-01-01', revenue: 10 }],
                    colnames: ['ds', 'revenue'],
                    coltypes: [2, 0],
                    error: null,
                    is_cached: false,
                    rowcount: 1,
                  }
                : {
                    data: [{ order_date: '2026-01-01', spend: 5 }],
                    colnames: ['order_date', 'spend'],
                    coltypes: [2, 0],
                    error: null,
                    is_cached: false,
                    rowcount: 1,
                  },
            ],
          };
        },
        { name: MOCK_URL },
      );
      const dispatchMock = jest.fn();

      await runMultiDatasetExploreJSON(dispatchMock);

      expect(mockedPrepareMultiDatasetRequests).toHaveBeenCalledTimes(1);
      expect(buildV1ChartDataPayloadStub).toHaveBeenCalledTimes(2);
      expect(buildV1ChartDataPayloadStub.mock.calls[0][0].formData).toBe(
        requestA,
      );
      expect(buildV1ChartDataPayloadStub.mock.calls[1][0].formData).toBe(
        requestB,
      );
      expect(buildV1ChartDataPayloadStub.mock.calls[0][0].clientId).toEqual(
        expect.any(String),
      );
      expect(buildV1ChartDataPayloadStub.mock.calls[1][0].clientId).toEqual(
        expect.any(String),
      );
      expect(buildV1ChartDataPayloadStub.mock.calls[0][0].clientId).not.toBe(
        buildV1ChartDataPayloadStub.mock.calls[1][0].clientId,
      );
      expect(buildV1ChartDataPayloadStub.mock.calls[0][0].setDataMask).not.toBe(
        buildV1ChartDataPayloadStub.mock.calls[1][0].setDataMask,
      );
      const requests = fetchMock.callHistory
        .calls()
        .filter(request => request.url.includes(MOCK_URL));
      expect(requests).toHaveLength(2);
      expect(requests[0].options.signal).toBe(requests[1].options.signal);

      const success = dispatchMock.mock.calls
        .map(([action]) => action)
        .find(action => action.type === actions.CHART_UPDATE_SUCCEEDED);
      if (!success) {
        throw new Error('Expected the combined chart request to succeed');
      }
      expect(success.queriesResponse).toHaveLength(2);
      expect(success.queriesResponse[0].data).toEqual([
        { ds: '2026-01-01', revenue: 10 },
      ]);
      expect(success.queriesResponse[1].colnames).toEqual(['ds', 'spend']);
      expect(success.queriesResponse[1].data).toEqual([
        { ds: '2026-01-01', spend: 5 },
      ]);
    },
    { v1: true },
  );
});

test('exploreJSON preserves the legacy single request when multi-dataset mode is off', async () => {
  const dispatchMock = jest.fn();
  const legacyFormData = {
    ...multiDatasetFormData,
    use_secondary_dataset: false,
  } as QueryFormData;
  const buildPayloadSpy = jest
    .spyOn(exploreUtils, 'buildV1ChartDataPayload')
    .mockRejectedValue(new Error('stop after dispatch'));

  try {
    await runMultiDatasetExploreJSON(dispatchMock, legacyFormData);

    expect(mockedPrepareMultiDatasetRequests).not.toHaveBeenCalled();
    expect(buildPayloadSpy).toHaveBeenCalledTimes(1);
    expect(buildPayloadSpy.mock.calls[0][0].formData).toBe(legacyFormData);
  } finally {
    buildPayloadSpy.mockRestore();
  }
});

// Dual-request behaviour: failure, abort and async execution of the A and B
// requests that a multi-dataset chart sends together.
const multiDatasetResult = (
  colnames: string[],
  row: Record<string, unknown>,
) => ({
  data: [row],
  colnames,
  coltypes: [2, 0],
  error: null,
  is_cached: false,
  rowcount: 1,
});

/** Resolves once `count` chart-data requests have reached the network layer. */
const waitForChartDataRequests = async (count: number): Promise<void> => {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    if (
      fetchMock.callHistory
        .calls()
        .filter(request => request.url.includes(MOCK_URL)).length >= count
    ) {
      return;
    }
    // eslint-disable-next-line no-await-in-loop
    await new Promise(resolve => {
      setTimeout(resolve, 5);
    });
  }
  throw new Error(`Expected ${count} chart data requests`);
};

const stubMultiDatasetRequests = (): void => {
  mockedPrepareMultiDatasetRequests.mockResolvedValueOnce({
    requestA: { ...multiDatasetFormData, _mixed_target: 'A' },
    requestB: { ...multiDatasetFormData, _mixed_target: 'B' },
    datasetB: {},
  } as unknown as Awaited<ReturnType<typeof prepareMultiDatasetRequests>>);
  buildV1ChartDataPayloadStub.mockImplementation(async ({ formData }) => ({
    target: (formData as QueryFormData & { _mixed_target?: string })
      ._mixed_target,
    result_format: 'json',
    result_type: 'full',
  }));
};

const dispatchedTypes = (dispatchMock: jest.Mock): string[] =>
  dispatchMock.mock.calls.map(([action]) => action?.type);

test('exploreJSON reports the real error when one dataset request fails without aborting the sibling', async () => {
  jest.restoreAllMocks();
  await runChartActionTest(
    async () => {
      stubMultiDatasetRequests();
      fetchMock.removeRoute(MOCK_URL);
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        ({ options }) => {
          const { target } = JSON.parse(String(options.body));
          // B stays pending: a failure must not abort the sibling (AbortError
          // overlay). Promise.all still settles on A's rejection.
          return target === 'A'
            ? {
                status: 500,
                body: { errors: [{ message: 'Dataset A failed' }] },
              }
            : new Promise<never>(() => {});
        },
        { name: MOCK_URL },
      );
      const dispatchMock = jest.fn();

      await runMultiDatasetExploreJSON(dispatchMock);

      const requests = fetchMock.callHistory
        .calls()
        .filter(request => request.url.includes(MOCK_URL));
      expect(requests).toHaveLength(2);
      expect(requests[0].options.signal?.aborted).toBe(false);
      expect(requests[1].options.signal?.aborted).toBe(false);
      const types = dispatchedTypes(dispatchMock);
      expect(types).toContain(actions.CHART_UPDATE_FAILED);
      expect(types).not.toContain(actions.CHART_UPDATE_SUCCEEDED);
      expect(types).not.toContain(actions.CHART_UPDATE_STOPPED);
    },
    { v1: true },
  );
});

test('exploreJSON cancels both dataset requests when the chart run is stopped', async () => {
  jest.restoreAllMocks();
  await runChartActionTest(
    async () => {
      stubMultiDatasetRequests();
      fetchMock.removeRoute(MOCK_URL);
      fetchMock.post(`glob:*${MOCK_URL}*`, () => new Promise<never>(() => {}), {
        name: MOCK_URL,
      });
      const dispatchMock = jest.fn();

      const run = runMultiDatasetExploreJSON(dispatchMock);
      await waitForChartDataRequests(2);
      const started = dispatchMock.mock.calls
        .map(([action]) => action)
        .find(action => action?.type === actions.CHART_UPDATE_STARTED);
      started.queryController.abort();
      // fetch-retry retries a rejected fetch (3 retries, 1s apart) before the
      // abort error surfaces, so the run settles after about 3s.
      await run;

      const requests = fetchMock.callHistory
        .calls()
        .filter(request => request.url.includes(MOCK_URL));
      expect(requests[0].options.signal?.aborted).toBe(true);
      expect(requests[1].options.signal?.aborted).toBe(true);
      const types = dispatchedTypes(dispatchMock);
      expect(types).toContain(actions.CHART_UPDATE_STOPPED);
      expect(types).not.toContain(actions.CHART_UPDATE_FAILED);
      expect(types).not.toContain(actions.CHART_UPDATE_SUCCEEDED);
    },
    { v1: true },
  );
});

test('exploreJSON runs both dataset requests through the async task flow and combines them', async () => {
  jest.restoreAllMocks();
  await runChartActionTest(
    async () => {
      stubMultiDatasetRequests();
      const calls: Record<string, number> = { A: 0, B: 0 };
      fetchMock.removeRoute(MOCK_URL);
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        ({ options }) => {
          const { target } = JSON.parse(String(options.body));
          calls[target] += 1;
          // First call is the async submit (202), second the sync read-back.
          if (calls[target] === 1) {
            return { status: 202, body: { task_ids: [`task-${target}`] } };
          }
          return {
            status: 200,
            body: {
              result: [
                target === 'A'
                  ? multiDatasetResult(['ds', 'revenue'], {
                      ds: '2026-01-01',
                      revenue: 10,
                    })
                  : multiDatasetResult(['order_date', 'spend'], {
                      order_date: '2026-01-01',
                      spend: 5,
                    }),
              ],
            },
          };
        },
        { name: MOCK_URL },
      );
      (
        global as unknown as { featureFlags: Record<string, boolean> }
      ).featureFlags = { [FeatureFlag.GlobalAsyncQueries]: true };
      const dispatchMock = jest.fn();

      await runMultiDatasetExploreJSON(dispatchMock);

      // One task chain per dataset, both awaited under the shared pair signal.
      expect(calls).toEqual({ A: 2, B: 2 });
      expect(waitForAsyncDataStub).toHaveBeenCalledTimes(2);
      const jobs = waitForAsyncDataStub.mock.calls.map(([job]) => job);
      expect(jobs).toEqual([
        { task_ids: ['task-A'] },
        { task_ids: ['task-B'] },
      ]);
      expect(waitForAsyncDataStub.mock.calls[0][2]).toBe(
        waitForAsyncDataStub.mock.calls[1][2],
      );
      const success = dispatchMock.mock.calls
        .map(([action]) => action)
        .find(action => action?.type === actions.CHART_UPDATE_SUCCEEDED);
      expect(success).toBeDefined();
      expect(success.queriesResponse[0].data).toEqual([
        { ds: '2026-01-01', revenue: 10 },
      ]);
      expect(success.queriesResponse[1].data).toEqual([
        { ds: '2026-01-01', spend: 5 },
      ]);
    },
    { v1: true },
  );
});

test('exploreJSON reports an async task failure without aborting the sibling wait', async () => {
  jest.restoreAllMocks();
  await runChartActionTest(
    async () => {
      stubMultiDatasetRequests();
      fetchMock.removeRoute(MOCK_URL);
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        ({ options }) => {
          const { target } = JSON.parse(String(options.body));
          return { status: 202, body: { task_ids: [`task-${target}`] } };
        },
        { name: MOCK_URL },
      );
      (
        global as unknown as { featureFlags: Record<string, boolean> }
      ).featureFlags = { [FeatureFlag.GlobalAsyncQueries]: true };
      let waitSignal: AbortSignal | undefined;
      waitForAsyncDataStub.mockImplementation(
        (job: unknown, _refetch: unknown, signal?: AbortSignal) => {
          waitSignal = signal;
          const { task_ids: taskIds } = job as asyncEvent.AsyncJob;
          // B never settles; a failure must not abort it (AbortError overlay).
          return taskIds[0] === 'task-A'
            ? Promise.reject({ error: 'Task A failed', errors: [] })
            : new Promise<never>(() => {});
        },
      );
      const dispatchMock = jest.fn();

      await runMultiDatasetExploreJSON(dispatchMock);

      expect(waitSignal?.aborted).toBe(false);
      const failure = dispatchMock.mock.calls
        .map(([action]) => action)
        .find(action => action?.type === actions.CHART_UPDATE_FAILED);
      expect(failure.queriesResponse[0].error).toBe('Task A failed');
      expect(dispatchedTypes(dispatchMock)).not.toContain(
        actions.CHART_UPDATE_STOPPED,
      );
    },
    { v1: true },
  );
});

test('exploreJSON shows the formula warning as a toast when the buckets do not align', async () => {
  jest.restoreAllMocks();
  await runChartActionTest(
    async () => {
      stubMultiDatasetRequests();
      fetchMock.removeRoute(MOCK_URL);
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        ({ options }) => {
          const { target } = JSON.parse(String(options.body));
          return {
            result: [
              target === 'A'
                ? multiDatasetResult(['ds', 'revenue'], {
                    ds: '2026-01-01',
                    revenue: 10,
                  })
                : multiDatasetResult(['order_date', 'spend'], {
                    order_date: '2026-01-08',
                    spend: 5,
                  }),
            ],
          };
        },
        { name: MOCK_URL },
      );
      const addWarningToastSpy = jest.spyOn(toastActions, 'addWarningToast');
      const dispatchMock = jest.fn();

      try {
        await runMultiDatasetExploreJSON(dispatchMock, {
          ...multiDatasetFormData,
          metrics: ['revenue'],
          metrics_b: ['spend'],
          formula_enabled: true,
          formula: 'A - B',
          formula_label: 'Benefit',
        } as QueryFormData);

        expect(addWarningToastSpy).toHaveBeenCalledWith(
          'Query A and Query B share no time buckets, so the formula has no values. Buckets may start on different days (for example week start) or use different time zones.',
          { noDuplicate: true },
        );
      } finally {
        addWarningToastSpy.mockRestore();
      }
    },
    { v1: true },
  );
});

test('exploreJSON reports a Query B AVG-on-string 400 instead of an AbortError overlay', async () => {
  jest.restoreAllMocks();
  await runChartActionTest(
    async () => {
      stubMultiDatasetRequests();
      fetchMock.removeRoute(MOCK_URL);
      const avgOnTextMessage =
        'Error: function avg(text) does not exist\nLINE 1: ... AVG("DEPT_..."\nHINT:  No function matches the given name and argument types.';
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        ({ options }) => {
          const { target } = JSON.parse(String(options.body));
          // Dataset B returns the real backend shape for AVG on a string
          // column. Dataset A stays pending; the failure must not abort it.
          return target === 'B'
            ? {
                status: 400,
                body: { message: avgOnTextMessage },
              }
            : new Promise<never>(() => {});
        },
        { name: MOCK_URL },
      );
      const dispatchMock = jest.fn();

      await runMultiDatasetExploreJSON(dispatchMock);

      const types = dispatchedTypes(dispatchMock);
      expect(types).toContain(actions.CHART_UPDATE_FAILED);
      expect(types).not.toContain(actions.CHART_UPDATE_STOPPED);
      const failure = dispatchMock.mock.calls
        .map(([action]) => action)
        .find(action => action?.type === actions.CHART_UPDATE_FAILED);
      expect(failure.queriesResponse[0].error).toContain(
        'function avg(text) does not exist',
      );
    },
    { v1: true },
  );
});

test('exploreJSON refuses an enabled secondary dataset with no Dataset B', async () => {
  const dispatchMock = jest.fn();
  const buildPayloadSpy = jest.spyOn(exploreUtils, 'buildV1ChartDataPayload');

  try {
    const result = await runMultiDatasetExploreJSON(dispatchMock, {
      ...multiDatasetFormData,
      datasource_b: '',
    });

    expect(result).toEqual([]);
    expect(buildPayloadSpy).not.toHaveBeenCalled();
    expect(mockedPrepareMultiDatasetRequests).not.toHaveBeenCalled();
    const dispatched = dispatchMock.mock.calls.map(([action]) => action);
    const failure = dispatched.find(
      action => action.type === actions.CHART_UPDATE_FAILED,
    );
    expect(failure.queriesResponse[0].error).toBe('Select Dataset B');
  } finally {
    buildPayloadSpy.mockRestore();
  }
});

test('runAnnotationQuery refuses a two-dataset chart instead of querying Dataset A', async () => {
  await runChartActionTest(
    async () => {
      const postSpy = jest.spyOn(SupersetClient, 'post');
      const annotation = {
        name: 'Holidays',
        annotationType: AnnotationType.Event,
        sourceType: AnnotationSourceType.Native,
        value: 1,
      } as AnnotationLayer;
      await actions.runAnnotationQuery({
        annotation,
        formData: multiDatasetFormData,
        key: 'chartKey',
      })(
        mockDispatch as unknown as actions.ChartThunkDispatch,
        mockGetState as unknown as () => actions.RootState,
        undefined,
      );
      expect(postSpy).not.toHaveBeenCalled();
      expect(mockDispatch).toHaveBeenCalledWith(
        expect.objectContaining({
          type: actions.ANNOTATION_QUERY_FAILED,
        }),
      );
      postSpy.mockRestore();
    },
    { clearMocks: true },
  );
});

test('getChartDataRequest fans a two-dataset chart out to both datasets', async () => {
  await runChartActionTest(
    async () => {
      buildV1ChartDataPayloadStub.mockImplementation(async ({ formData }) => ({
        datasource: { id: 1, type: 'table' },
        queries: [],
        form_data: formData,
      }));
      fetchMock.removeRoute(MOCK_URL);
      fetchMock.post(
        `glob:*${MOCK_URL}*`,
        ({ options }) => {
          const { form_data: half } = JSON.parse(String(options.body));
          return {
            result: [
              { query: `SELECT ${half._mixed_target}`, language: 'sql' },
            ],
          };
        },
        { name: MOCK_URL },
      );

      const { json } = await actions.getChartDataRequest({
        formData: multiDatasetFormData,
        resultFormat: 'json',
        resultType: 'query',
      });

      expect(buildV1ChartDataPayloadStub).toHaveBeenCalledTimes(2);
      expect(buildV1ChartDataPayloadStub.mock.calls[0][0].formData).toEqual(
        expect.objectContaining({ _mixed_target: 'A' }),
      );
      expect(buildV1ChartDataPayloadStub.mock.calls[1][0].formData).toEqual(
        expect.objectContaining({ _mixed_target: 'B' }),
      );
      expect(json.result).toEqual([
        { query: 'SELECT A', language: 'sql' },
        { query: 'SELECT B', language: 'sql' },
      ]);
    },
    { v1: true },
  );
});

test('redirectSQLLab refuses a two-dataset chart instead of opening Query A SQL', async () => {
  await runChartActionTest(
    async () => {
      const postSpy = jest.spyOn(SupersetClient, 'post');
      const addDangerToastSpy = jest.spyOn(toastActions, 'addDangerToast');
      const history = { push: jest.fn() };

      try {
        actions.redirectSQLLab(
          multiDatasetFormData,
          history as unknown as Parameters<typeof actions.redirectSQLLab>[1],
        )(
          dispatch as unknown as actions.ChartThunkDispatch,
          mockGetState as unknown as () => actions.RootState,
          undefined,
        );

        expect(postSpy).not.toHaveBeenCalled();
        expect(addDangerToastSpy).toHaveBeenCalledWith(
          'This chart uses two datasets and cannot be served as a single result. Query A and Query B run against different datasets.',
        );
        expect(history.push).not.toHaveBeenCalled();
      } finally {
        addDangerToastSpy.mockRestore();
        postSpy.mockRestore();
      }
    },
    { v1: true },
  );
});

test('redirectSQLLab shows a toast instead of opening SQL Lab when the response has no query', async () => {
  await runChartActionTest(
    async () => {
      // Roles without "can view query on Dashboard" get the result without
      // the generated SQL.
      const postSpy = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
        json: { result: [{ language: 'sql' }] },
      } as unknown as Awaited<ReturnType<typeof SupersetClient.post>>);
      const addDangerToastSpy = jest.spyOn(toastActions, 'addDangerToast');
      const history = { push: jest.fn() };

      try {
        actions.redirectSQLLab(
          { viz_type: 'my_viz', datasource: '1__table' } as QueryFormData,
          history as unknown as Parameters<typeof actions.redirectSQLLab>[1],
        )(
          dispatch as unknown as actions.ChartThunkDispatch,
          mockGetState as unknown as () => actions.RootState,
          undefined,
        );

        await waitFor(() =>
          expect(
            addDangerToastSpy.mock.calls.length +
              history.push.mock.calls.length,
          ).toBeGreaterThan(0),
        );

        expect(postSpy).toHaveBeenCalled();
        expect(addDangerToastSpy).toHaveBeenCalledWith('No SQL query found');
        expect(history.push).not.toHaveBeenCalled();
      } finally {
        addDangerToastSpy.mockRestore();
        postSpy.mockRestore();
      }
    },
    { v1: true },
  );
});

test.each([
  ['a signed-in user', { userId: 1 }, true],
  // Guests and anonymous viewers have no user id to register a run under.
  ['a viewer without a user id', { username: 'guest_user' }, false],
  ['no user in state', undefined, false],
])(
  'exploreJSON on a dashboard sends a stoppable client_id only when the backend can use it: %s',
  async (_, user, sendsClientId) => {
    setupChartActionTest();
    buildV1ChartDataPayloadStub.mockRestore();
    mockedGetChartBuildQueryRegistry.mockImplementation(
      () =>
        ({ get: () => () => ({ queries: [] }) }) as unknown as ReturnType<
          typeof getChartBuildQueryRegistry
        >,
    );
    const postSpy = jest.spyOn(SupersetClient, 'post').mockResolvedValue({
      response: { status: 200 },
      json: { result: [] },
    } as unknown as Awaited<ReturnType<typeof SupersetClient.post>>);
    postSpy.mockClear();
    try {
      const dispatchMock = jest.fn();
      const state = {
        charts: {},
        common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
        user,
      };
      await actions.exploreJSON(
        {
          slice_id: 9,
          datasource: 'table__1',
          viz_type: 'my_viz',
        } as unknown as QueryFormData,
        false,
        undefined,
        9,
        3,
      )(
        dispatchMock as unknown as actions.ChartThunkDispatch,
        (() => state) as unknown as () => actions.RootState,
        undefined,
      );

      expect(postSpy).toHaveBeenCalledTimes(1);
      const [[{ url, body }]] = postSpy.mock.calls;
      expect(url).toContain('dashboard_id=3');
      const { client_id: clientId } = JSON.parse(body as string);
      // The same id has to be in state, where leaving the dashboard reads it.
      const started = dispatchMock.mock.calls
        .map(([action]) => action)
        .find(action => action?.type === actions.CHART_UPDATE_STARTED);
      expect(started.latestQueryId).toBe(clientId);
      if (sendsClientId) {
        expect(clientId).toEqual(expect.any(String));
      } else {
        expect(clientId).toBeUndefined();
      }
    } finally {
      postSpy.mockRestore();
      teardownChartActionTest();
    }
  },
);
