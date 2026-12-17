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
import { renderHook, waitFor } from '@testing-library/react';
import fetchMock from 'fetch-mock';
import { SupersetClient } from '@superset-ui/core';
import { useConfiguredDestinations } from './useConfiguredDestinations';

const endpoint = '/api/v1/report/sftp_servers/';
const route = `glob:*${endpoint}`;
const destinations = [
  { key: 'finance', label: 'Finance drop' },
  { key: 'ops', label: 'Operations' },
];

beforeAll(() => {
  SupersetClient.configure().init();
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
});

test('loads the destinations and finds the selected one', async () => {
  fetchMock.get(route, { result: destinations });
  const { result } = renderHook(() =>
    useConfiguredDestinations(endpoint, 'ops', ({ key, label }) =>
      key === 'ops' ? `${label} (team)` : label,
    ),
  );
  expect(result.current.loading).toBe(true);
  expect(result.current.options).toEqual([
    { value: 'ops', label: 'ops', disabled: false },
  ]);
  await waitFor(() => expect(result.current.loading).toBe(false));
  expect(result.current.selected).toEqual(destinations[1]);
  expect(result.current.unavailable).toBe(false);
  expect(result.current.options).toEqual([
    { value: 'finance', label: 'Finance drop', disabled: false },
    { value: 'ops', label: 'Operations (team)', disabled: false },
  ]);
});

test('keeps a saved destination that is no longer configured', async () => {
  fetchMock.get(route, { result: destinations });
  const { result } = renderHook(() =>
    useConfiguredDestinations(endpoint, 'old'),
  );
  await waitFor(() => expect(result.current.unavailable).toBe(true));
  expect(result.current.options[2]).toEqual({
    value: 'old',
    label: 'old (Unavailable)',
    disabled: true,
  });
});

test('does not call a saved destination unavailable when loading fails', async () => {
  fetchMock.get(route, 500);
  const { result } = renderHook(() =>
    useConfiguredDestinations(endpoint, 'ops'),
  );
  await waitFor(() => expect(result.current.loadFailed).toBe(true));
  expect(result.current.unavailable).toBe(false);
  expect(result.current.options).toEqual([
    { value: 'ops', label: 'ops', disabled: false },
  ]);
});
