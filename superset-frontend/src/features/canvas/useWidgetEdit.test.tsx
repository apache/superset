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
import fetchMock from 'fetch-mock';
import { act, renderHook } from '@testing-library/react';
import { useWidgetEdit } from './useWidgetEdit';

const mockToasts = { addDangerToast: jest.fn() };
jest.mock('src/components/MessageToasts/withToasts', () => ({
  __esModule: true,
  default: (Component: unknown) => Component,
  useToasts: () => mockToasts,
}));

const draftEndpoint = 'glob:*/api/v1/canvas/draft';

beforeEach(() => {
  jest.clearAllMocks();
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

test('an edit is sent as draft operations, and the canvas refetched', async () => {
  fetchMock.patch(draftEndpoint, { result: { revision: 5 } });
  const adopt = jest.fn();
  const reload = jest.fn();
  const { result } = renderHook(() => useWidgetEdit('tok-1', 4, adopt, reload));

  let applied: boolean | undefined;
  await act(async () => {
    applied = await result.current.apply('kpi', {
      name: 'Net revenue',
      props: { numberFormat: '$.2s' },
    });
  });

  expect(applied).toBe(true);
  const [call] = fetchMock.callHistory.calls();
  expect(
    (call.options.headers as Record<string, string>)['x-canvas-draft'],
  ).toBe('tok-1');
  expect(JSON.parse(call.options.body as string)).toEqual({
    revision: 4,
    ops: [
      { op: 'rename', id: 'kpi', name: 'Net revenue' },
      { op: 'set_props', id: 'kpi', props: { numberFormat: '$.2s' } },
    ],
  });
  expect(adopt).toHaveBeenCalledWith(5);
  expect(reload).toHaveBeenCalled();
});

test('a refused edit says why and stays open', async () => {
  fetchMock.patch(draftEndpoint, {
    status: 400,
    body: { message: 'Invalid d3 number format' },
  });
  const reload = jest.fn();
  const { result } = renderHook(() =>
    useWidgetEdit('tok-1', 4, jest.fn(), reload),
  );

  let applied: boolean | undefined;
  await act(async () => {
    applied = await result.current.apply('kpi', { props: {} });
  });

  expect(applied).toBe(false);
  expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
    'Invalid d3 number format',
  );
  expect(reload).not.toHaveBeenCalled();
});

test('no change sends nothing', async () => {
  const { result } = renderHook(() =>
    useWidgetEdit('tok-1', 4, jest.fn(), jest.fn()),
  );

  await act(async () => {
    await result.current.apply('kpi', {});
  });

  expect(fetchMock.callHistory.calls()).toHaveLength(0);
});

test('an edit after the draft went away says so and stays open', async () => {
  const { result } = renderHook(() =>
    useWidgetEdit(undefined, 4, jest.fn(), jest.fn()),
  );

  let applied: boolean | undefined;
  await act(async () => {
    applied = await result.current.apply('kpi', { name: 'Net revenue' });
  });

  expect(applied).toBe(false);
  expect(fetchMock.callHistory.calls()).toHaveLength(0);
  expect(mockToasts.addDangerToast).toHaveBeenCalledWith(
    'The widget could not be changed.',
  );
});
