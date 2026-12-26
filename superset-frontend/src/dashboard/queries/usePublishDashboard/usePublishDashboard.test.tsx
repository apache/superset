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
import { ReactNode } from 'react';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import { SupersetClient } from '@superset-ui/core';
import {
  useDashboardStateStore,
  useDashboardInfoStore,
  useDashboardLayoutStore,
  useDashboardSlicesStore,
} from 'src/dashboard/stores';
import type { DashboardInfo } from 'src/dashboard/types';
import { queryClient } from 'src/queries/queryClient';
import { onDeferred } from 'src/core/deferredWrites';
import { dashboardKeys } from '../keys';
import { usePublishDashboard } from './usePublishDashboard';

jest.unmock('zustand');

const mockAddSuccessToast = jest.fn();
const mockAddDangerToast = jest.fn();
jest.mock('src/components/MessageToasts/withToasts', () => ({
  useToasts: () => ({
    addSuccessToast: mockAddSuccessToast,
    addDangerToast: mockAddDangerToast,
  }),
}));

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
);

function setCurrentDashboard(id: number) {
  useDashboardInfoStore.setState({
    dashboardInfo: { id } as unknown as DashboardInfo,
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  useDashboardStateStore.setState({ isPublished: false });
  useDashboardLayoutStore.setState({ layout: {} });
  useDashboardSlicesStore.setState({ slices: {} });
});

test('sets published and shows a success toast when the dashboard ID still matches', async () => {
  const id = 123;
  setCurrentDashboard(id);
  const put = jest.spyOn(SupersetClient, 'put').mockResolvedValue({} as never);

  const { result } = renderHook(() => usePublishDashboard(id), { wrapper });
  result.current.mutate(true);

  await waitFor(() =>
    expect(useDashboardStateStore.getState().isPublished).toBe(true),
  );
  expect(mockAddSuccessToast).toHaveBeenCalledTimes(1);
  put.mockRestore();
});

test('a held publish toggle does not move the dashboard to a state the server refused', async () => {
  const id = 123;
  setCurrentDashboard(id);
  const put = jest.spyOn(SupersetClient, 'put').mockResolvedValue({
    response: { status: 202 },
    json: { deferred: true, message: 'Publish saved for review.', id: 21 },
  } as never);
  const heard: unknown[] = [];
  const subscription = onDeferred(write => heard.push(write));

  const { result } = renderHook(() => usePublishDashboard(id), { wrapper });
  result.current.mutate(true);

  await waitFor(() =>
    expect(mockAddSuccessToast).toHaveBeenCalledWith(
      'Publish saved for review.',
    ),
  );
  subscription.dispose();
  // The pill reads off this; flipping it would show a state the server
  // did not accept.
  expect(useDashboardStateStore.getState().isPublished).toBe(false);
  expect(heard).toHaveLength(1);
  put.mockRestore();
});

test('publish patches only isPublished in the snapshot, not unsaved layout/slice edits (W2)', async () => {
  const id = 123;
  setCurrentDashboard(id);
  // Baseline discard snapshot: empty layout/slices.
  queryClient.setQueryData(dashboardKeys.hydrationPayload(id), {
    dashboardInfo: { id },
    dashboardLayout: { past: [], present: {}, future: [] },
    sliceEntities: { slices: {} },
    zustandStateSeed: { isPublished: false },
  });
  // Simulate unsaved edits made in edit mode while the publish PUT is in flight.
  useDashboardLayoutStore.setState({
    layout: { 'CHART-1': { id: 'CHART-1' } } as never,
  });
  useDashboardSlicesStore.setState({
    slices: { 1: { slice_id: 1 } } as never,
  });
  const put = jest.spyOn(SupersetClient, 'put').mockResolvedValue({} as never);

  const { result } = renderHook(() => usePublishDashboard(id), { wrapper });
  result.current.mutate(true);

  await waitFor(() =>
    expect(useDashboardStateStore.getState().isPublished).toBe(true),
  );
  const snapshot = queryClient.getQueryData(
    dashboardKeys.hydrationPayload(id),
  ) as {
    zustandStateSeed: { isPublished: boolean };
    dashboardLayout: { present: Record<string, unknown> };
    sliceEntities: { slices: Record<string, unknown> };
  };
  expect(snapshot.zustandStateSeed.isPublished).toBe(true);
  // The unsaved edits must NOT be baked into the discard baseline.
  expect(snapshot.dashboardLayout.present).toEqual({});
  expect(snapshot.sliceEntities.slices).toEqual({});
  put.mockRestore();
});

test('does NOT update when the dashboard ID changed before the response resolved', async () => {
  const requestedId = 123;
  setCurrentDashboard(456);
  const put = jest.spyOn(SupersetClient, 'put').mockResolvedValue({} as never);

  const { result } = renderHook(() => usePublishDashboard(requestedId), {
    wrapper,
  });
  result.current.mutate(true);

  await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
  expect(mockAddSuccessToast).not.toHaveBeenCalled();
  expect(useDashboardStateStore.getState().isPublished).toBe(false);
  put.mockRestore();
});

test('shows a danger toast on error when the dashboard ID still matches', async () => {
  const id = 123;
  setCurrentDashboard(id);
  const put = jest
    .spyOn(SupersetClient, 'put')
    .mockRejectedValue(new Error('forbidden'));

  const { result } = renderHook(() => usePublishDashboard(id), { wrapper });
  result.current.mutate(true);

  await waitFor(() => expect(mockAddDangerToast).toHaveBeenCalledTimes(1));
  put.mockRestore();
});

test('does NOT show a danger toast on error when the dashboard ID changed', async () => {
  const requestedId = 123;
  setCurrentDashboard(456);
  const put = jest
    .spyOn(SupersetClient, 'put')
    .mockRejectedValue(new Error('forbidden'));

  const { result } = renderHook(() => usePublishDashboard(requestedId), {
    wrapper,
  });
  result.current.mutate(true);

  await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
  expect(mockAddDangerToast).not.toHaveBeenCalled();
  put.mockRestore();
});

// Ported from the retired savePublished thunk tests: the toast prefers the
// server's own message and falls back to the permission text.
const permissionToast = 'You do not have permissions to edit this dashboard.';

test('shows the permission toast for a non-JSON 403', async () => {
  const id = 123;
  setCurrentDashboard(id);
  const put = jest.spyOn(SupersetClient, 'put').mockRejectedValue(
    new Response('<html><body>Forbidden</body></html>', {
      status: 403,
      headers: { 'Content-Type': 'text/html' },
    }),
  );

  const { result } = renderHook(() => usePublishDashboard(id), { wrapper });
  result.current.mutate(true);

  await waitFor(() => expect(mockAddDangerToast).toHaveBeenCalledTimes(1));
  expect(mockAddDangerToast).toHaveBeenCalledWith(permissionToast);
  put.mockRestore();
});

test.each([
  [
    422,
    { message: 'Dashboard could not be updated.' },
    'Dashboard could not be updated.',
  ],
  [403, { message: 'Forbidden' }, permissionToast],
  [500, {}, permissionToast],
])('publish failing with %i %j shows "%s"', async (status, body, text) => {
  const id = 123;
  setCurrentDashboard(id);
  const put = jest
    .spyOn(SupersetClient, 'put')
    .mockRejectedValue(new Response(JSON.stringify(body), { status }));

  const { result } = renderHook(() => usePublishDashboard(id), { wrapper });
  result.current.mutate(true);

  await waitFor(() => expect(mockAddDangerToast).toHaveBeenCalledTimes(1));
  expect(mockAddDangerToast).toHaveBeenCalledWith(text);
  put.mockRestore();
});
