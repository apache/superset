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
import getDashboardUrl from 'src/dashboard/util/getDashboardUrl';
import { DASHBOARD_FILTER_SCOPE_GLOBAL } from 'src/dashboard/reducers/dashboardFilters';
import { DashboardStandaloneMode } from 'src/dashboard/util/constants';

// eslint-disable-next-line no-restricted-globals -- TODO: Migrate from describe blocks
describe('getChartIdsFromLayout', () => {
  const filters = {
    '35_key': {
      values: ['value'],
      scope: DASHBOARD_FILTER_SCOPE_GLOBAL,
    },
  };

  afterEach(() => {
    jest.restoreAllMocks();
  });

  test('should encode filters', () => {
    const url = getDashboardUrl({
      pathname: 'path',
      filters,
      hash: '',
    });
    expect(url).toBe(
      'path?preselect_filters=%7B%2235%22%3A%7B%22key%22%3A%5B%22value%22%5D%7D%7D',
    );
  });

  test('should encode filters with hash', () => {
    const urlWithHash = getDashboardUrl({
      pathname: 'path',
      filters,
      hash: 'iamhashtag',
    });
    expect(urlWithHash).toBe(
      'path?preselect_filters=%7B%2235%22%3A%7B%22key%22%3A%5B%22value%22%5D%7D%7D#iamhashtag',
    );
  });

  test('should encode filters with standalone', () => {
    const urlWithStandalone = getDashboardUrl({
      pathname: 'path',
      filters,
      hash: '',
      standalone: DashboardStandaloneMode.HideNav,
    });
    expect(urlWithStandalone).toBe(
      `path?preselect_filters=%7B%2235%22%3A%7B%22key%22%3A%5B%22value%22%5D%7D%7D&standalone=${DashboardStandaloneMode.HideNav}`,
    );
  });

  test('should encode filters with missing standalone', () => {
    const urlWithStandalone = getDashboardUrl({
      pathname: 'path',
      filters,
      hash: '',
      standalone: null,
    });
    expect(urlWithStandalone).toBe(
      'path?preselect_filters=%7B%2235%22%3A%7B%22key%22%3A%5B%22value%22%5D%7D%7D',
    );
  });

  test('should encode filters with missing filters', () => {
    const urlWithStandalone = getDashboardUrl({
      pathname: 'path',
      filters: {},
      hash: '',
      standalone: DashboardStandaloneMode.HideNav,
    });
    expect(urlWithStandalone).toBe(
      `path?standalone=${DashboardStandaloneMode.HideNav}`,
    );
  });

  test('should preserve unknown filters', () => {
    jest.spyOn(window, 'location', 'get').mockReturnValue({
      ...window.location,
      origin: 'https://localhost',
      search: '?unknown_param=value',
    } as Location);
    const urlWithStandalone = getDashboardUrl({
      pathname: 'path',
      filters: {},
      hash: '',
      standalone: DashboardStandaloneMode.HideNav,
    });
    expect(urlWithStandalone).toBe(
      `path?unknown_param=value&standalone=${DashboardStandaloneMode.HideNav}`,
    );
  });

  test('should pass through a router-relative pathname unchanged', () => {
    const url = getDashboardUrl({
      pathname: '/dashboard/1/',
      filters: {},
      hash: '',
      standalone: DashboardStandaloneMode.HideNav,
    });
    expect(url).toBe(
      `/dashboard/1/?standalone=${DashboardStandaloneMode.HideNav}`,
    );
  });

  test('should process native filters key', () => {
    jest.spyOn(window, 'location', 'get').mockReturnValue({
      ...window.location,
      origin: 'https://localhost',
      search:
        '?preselect_filters=%7B%7D&native_filters_key=024380498jdkjf-2094838',
    } as Location);

    const urlWithNativeFilters = getDashboardUrl({
      pathname: 'path',
      filters: {},
      hash: '',
    });
    expect(urlWithNativeFilters).toBe(
      'path?preselect_filters=%7B%7D&native_filters_key=024380498jdkjf-2094838',
    );
  });
});

test('getDashboardUrl preserves BigInt values in preselect_filters', () => {
  // BigInt is not a JsonValue, but json-bigint produces it for large integers.
  const filtersWithBigInt = {
    '42_region': {
      values: [9007199254740993n, 'north'],
      scope: DASHBOARD_FILTER_SCOPE_GLOBAL,
    },
  } as unknown as Parameters<typeof getDashboardUrl>[0]['filters'];

  const url = getDashboardUrl({
    pathname: 'path',
    filters: filtersWithBigInt,
    hash: '',
  });
  const preselectFilters = new URLSearchParams(url.split('?')[1]).get(
    'preselect_filters',
  );

  expect(JSON.parse(preselectFilters ?? 'null')).toEqual({
    '42': { region: ['9007199254740993', 'north'] },
  });
});
