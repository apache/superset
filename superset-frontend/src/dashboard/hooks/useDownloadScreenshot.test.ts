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
import { renderHook, act } from '@testing-library/react';
import { useSelector } from 'react-redux';
import { SupersetClient } from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import { hasStatefulCharts } from 'src/dashboard/util/chartStateConverter';
import { useDownloadScreenshot } from './useDownloadScreenshot';
import { DownloadScreenshotFormat } from '../components/menu/DownloadMenuItems/types';

jest.mock('@superset-ui/core', () => ({
  SupersetClient: {
    post: jest.fn(),
    get: jest.fn(),
  },
  SupersetApiError: class SupersetApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
      super(message);
      this.status = status;
    }
  },
}));

jest.mock('@apache-superset/core/utils', () => ({
  logging: {
    error: jest.fn(),
  },
}));

jest.mock('react-redux', () => ({
  useSelector: jest.fn(() => undefined),
}));

jest.mock('src/components/MessageToasts/withToasts', () => ({
  useToasts: () => ({
    addDangerToast: jest.fn(),
    addSuccessToast: jest.fn(),
    addInfoToast: jest.fn(),
  }),
}));

jest.mock('src/utils/urlUtils', () => ({
  getDashboardUrlParams: jest.fn(() => []),
}));

jest.mock('src/dashboard/util/chartStateConverter', () => ({
  hasStatefulCharts: jest.fn(() => false),
}));

const RETRY_INTERVAL = 3000;
const DASHBOARD_ID = 123;
const CACHE_KEY = 'test-cache-key';
const CHART_STATES = {
  42: {
    vizType: 'ag-grid-table',
    state: { sortModel: [{ colId: 'game', sort: 'desc' }] },
    lastModified: 1,
  },
};

const mockDashboardState = (chartStates: object) =>
  (useSelector as jest.Mock).mockImplementation(selector =>
    selector({
      dashboardState: {
        activeTabs: ['TAB-1'],
        directPathToChild: ['ROOT_ID', 'TAB-1', 'CHART-42'],
        chartStates,
      },
      dataMask: {},
      sliceEntities: { slices: { 42: { viz_type: 'ag-grid-table' } } },
    }),
  );

let createObjectURLDescriptor: PropertyDescriptor | undefined;
let revokeObjectURLDescriptor: PropertyDescriptor | undefined;

const mockPostSuccess = (taskTimeoutSeconds?: number) =>
  (SupersetClient.post as jest.Mock).mockResolvedValue({
    json: {
      cache_key: CACHE_KEY,
      task_timeout_seconds: taskTimeoutSeconds,
    },
  });

const createResponse = (): Response =>
  ({
    headers: { get: () => null },
    blob: () => Promise.resolve(new Blob(['image-data'])),
  }) as unknown as Response;

const notReadyError = () => ({ status: 404 });

const terminalError = () => ({
  status: 404,
  clone: () => ({
    json: () =>
      Promise.resolve({
        message: 'Not found',
        extra: { task_status: 'Error' },
      }),
  }),
});

// Chain several Promise.resolves to drain nested microtasks (.then/.catch/.finally
// in the hook). setImmediate-based flush would stall under fake timers.
const flushPromises = async () => {
  for (let i = 0; i < 10; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await Promise.resolve();
  }
};

const triggerDownload = async () => {
  const { result } = renderHook(() => useDownloadScreenshot(DASHBOARD_ID));
  await act(async () => {
    result.current(DownloadScreenshotFormat.PNG);
    await flushPromises();
  });
  return result;
};

beforeEach(() => {
  createObjectURLDescriptor = Object.getOwnPropertyDescriptor(
    window.URL,
    'createObjectURL',
  );
  revokeObjectURLDescriptor = Object.getOwnPropertyDescriptor(
    window.URL,
    'revokeObjectURL',
  );
  jest.clearAllMocks();
  (useSelector as jest.Mock).mockImplementation(() => undefined);
  (hasStatefulCharts as jest.Mock).mockReturnValue(false);
  // Default: GET hangs so microtask chains don't throw on undefined in tests
  // that only care about POST behavior.
  (SupersetClient.get as jest.Mock).mockReturnValue(new Promise(() => {}));
});

afterEach(() => {
  if (createObjectURLDescriptor) {
    Object.defineProperty(
      window.URL,
      'createObjectURL',
      createObjectURLDescriptor,
    );
  } else {
    Reflect.deleteProperty(window.URL, 'createObjectURL');
  }
  if (revokeObjectURLDescriptor) {
    Object.defineProperty(
      window.URL,
      'revokeObjectURL',
      revokeObjectURLDescriptor,
    );
  } else {
    Reflect.deleteProperty(window.URL, 'revokeObjectURL');
  }
});

test('downloadScreenshot calls API with force=true to ensure fresh screenshots', async () => {
  mockPostSuccess();

  const { result } = renderHook(() => useDownloadScreenshot(DASHBOARD_ID));

  await act(async () => {
    result.current(DownloadScreenshotFormat.PNG);
  });

  expect(SupersetClient.post).toHaveBeenCalledTimes(1);
  const [[callArgs]] = (SupersetClient.post as jest.Mock).mock.calls;

  // Verify that force=true is included in the endpoint URL
  // This prevents regression where stale cached screenshots are returned
  expect(callArgs.endpoint).toContain('force');
  expect(callArgs.endpoint).toMatch(/force[:%]true|force[:%]!t/);
});

test('does not issue overlapping GETs while a previous GET is in-flight', async () => {
  jest.useFakeTimers();
  mockPostSuccess();

  // GET never resolves within the test — simulates a slow screenshot request.
  (SupersetClient.get as jest.Mock).mockImplementation(
    () => new Promise(() => {}),
  );

  await triggerDownload();

  // First (immediate) GET fires right after POST resolves.
  expect(SupersetClient.get).toHaveBeenCalledTimes(1);

  // Advance past several retry intervals while the first GET is still pending.
  await act(async () => {
    jest.advanceTimersByTime(RETRY_INTERVAL * 5);
    await flushPromises();
  });

  // isFetching guard must prevent the interval from stacking new requests.
  expect(SupersetClient.get).toHaveBeenCalledTimes(1);

  jest.clearAllTimers();
  jest.useRealTimers();
});

test('triggers only one download when multiple successful responses race', async () => {
  jest.useFakeTimers();
  mockPostSuccess();

  // First GET returns 404 (not ready), then resolves 200 for every subsequent call.
  // Without the isDownloaded guard any late-arriving 200 would trigger a second click.
  (SupersetClient.get as jest.Mock)
    .mockRejectedValueOnce(notReadyError())
    .mockResolvedValue(createResponse());

  // jsdom does not implement URL.createObjectURL / revokeObjectURL — stub them.
  Object.assign(window.URL, {
    createObjectURL: jest.fn(() => 'blob:mock'),
    revokeObjectURL: jest.fn(),
  });
  const clickSpy = jest
    .spyOn(HTMLAnchorElement.prototype, 'click')
    .mockImplementation(() => {});

  await triggerDownload();

  // Drive several interval ticks so multiple 200 responses could resolve.
  await act(async () => {
    jest.advanceTimersByTime(RETRY_INTERVAL * 5);
    await flushPromises();
  });

  expect(clickSpy).toHaveBeenCalledTimes(1);

  clickSpy.mockRestore();
  jest.clearAllTimers();
  jest.useRealTimers();
});

test('logs cacheKey, dashboardId, and format when retries are exhausted', async () => {
  jest.useFakeTimers();
  mockPostSuccess(6);
  (SupersetClient.get as jest.Mock).mockRejectedValue(notReadyError());

  await triggerDownload();

  // Drive one retry interval at a time so each failed GET has a chance to
  // resolve and increment the retry counter before the next interval fires.
  for (let i = 0; i < 3; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await act(async () => {
      jest.advanceTimersByTime(RETRY_INTERVAL);
      await flushPromises();
    });
  }

  expect(logging.error).toHaveBeenCalledWith('Max retries reached', {
    cacheKey: CACHE_KEY,
    dashboardId: DASHBOARD_ID,
    format: DownloadScreenshotFormat.PNG,
  });

  jest.clearAllTimers();
  jest.useRealTimers();
});

test('stops polling immediately when screenshot generation reaches Error', async () => {
  jest.useFakeTimers();
  mockPostSuccess(720);
  (SupersetClient.get as jest.Mock).mockRejectedValue(terminalError());

  await triggerDownload();

  expect(SupersetClient.get).toHaveBeenCalledTimes(1);
  expect(logging.error).toHaveBeenCalledWith('Screenshot generation failed', {
    cacheKey: CACHE_KEY,
    dashboardId: DASHBOARD_ID,
    format: DownloadScreenshotFormat.PNG,
  });

  await act(async () => {
    jest.advanceTimersByTime(RETRY_INTERVAL * 5);
    await flushPromises();
  });

  expect(SupersetClient.get).toHaveBeenCalledTimes(1);

  jest.clearAllTimers();
  jest.useRealTimers();
});

test('uses the server task budget beyond the previous 90-second limit', async () => {
  jest.useFakeTimers();
  mockPostSuccess(120);
  let getCalls = 0;
  (SupersetClient.get as jest.Mock).mockImplementation(() => {
    getCalls += 1;
    return getCalls > 31
      ? Promise.resolve(createResponse())
      : Promise.reject(notReadyError());
  });
  Object.assign(window.URL, {
    createObjectURL: jest.fn(() => 'blob:mock'),
    revokeObjectURL: jest.fn(),
  });
  const clickSpy = jest
    .spyOn(HTMLAnchorElement.prototype, 'click')
    .mockImplementation(() => {});

  await triggerDownload();

  for (let i = 0; i < 31; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await act(async () => {
      jest.advanceTimersByTime(RETRY_INTERVAL);
      await flushPromises();
    });
  }

  expect(clickSpy).toHaveBeenCalledTimes(1);
  expect(logging.error).not.toHaveBeenCalledWith(
    'Max retries reached',
    expect.anything(),
  );

  clickSpy.mockRestore();
  jest.clearAllTimers();
  jest.useRealTimers();
});

test('logs dashboardId, format, and the error when the initial screenshot request fails', async () => {
  const error = new Error('network down');
  (SupersetClient.post as jest.Mock).mockRejectedValue(error);

  const { result } = renderHook(() => useDownloadScreenshot(DASHBOARD_ID));
  await act(async () => {
    result.current(DownloadScreenshotFormat.PDF);
    await flushPromises();
  });

  expect(logging.error).toHaveBeenCalledWith(
    'Failed to trigger dashboard screenshot',
    { dashboardId: DASHBOARD_ID, format: DownloadScreenshotFormat.PDF, error },
  );
});

test('sends chartStates when the dashboard has stateful charts with saved state', async () => {
  mockPostSuccess();
  mockDashboardState(CHART_STATES);
  (hasStatefulCharts as jest.Mock).mockReturnValue(true);

  await triggerDownload();

  const [[{ jsonPayload }]] = (SupersetClient.post as jest.Mock).mock.calls;
  expect(jsonPayload).toEqual({
    anchor: 'CHART-42',
    activeTabs: ['TAB-1'],
    dataMask: {},
    urlParams: [],
    chartStates: CHART_STATES,
  });
});

test('omits chartStates when the dashboard has no stateful charts', async () => {
  mockPostSuccess();
  mockDashboardState(CHART_STATES);

  await triggerDownload();

  const [[{ jsonPayload }]] = (SupersetClient.post as jest.Mock).mock.calls;
  expect(jsonPayload).not.toHaveProperty('chartStates');
});

test('omits chartStates when no chart state has been saved', async () => {
  mockPostSuccess();
  mockDashboardState({});
  (hasStatefulCharts as jest.Mock).mockReturnValue(true);

  await triggerDownload();

  const [[{ jsonPayload }]] = (SupersetClient.post as jest.Mock).mock.calls;
  expect(jsonPayload).not.toHaveProperty('chartStates');
});
