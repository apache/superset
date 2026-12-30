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
import { SupersetClient } from '@superset-ui/core';
import { exportChart } from '.';

// Uses the real SupersetClient so the app's retry options are exercised end
// to end; only the chart registries and the file download are stubbed.
jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  getChartBuildQueryRegistry: jest.fn().mockReturnValue({
    get: jest.fn().mockReturnValue(() => () => ({})),
  }),
  getChartMetadataRegistry: jest.fn().mockReturnValue({
    get: jest.fn().mockReturnValue({ parseMethod: 'json' }),
  }),
}));

jest.mock('src/utils/export', () => ({
  ...jest.requireActual('src/utils/export'),
  downloadBlob: jest.fn(),
}));

const chartDataUrl = 'glob:*/api/v1/chart/data';
const formData = { datasource: '1__table', viz_type: 'table' };

beforeAll(() => fetchMock.mockGlobal());
afterAll(() => fetchMock.hardReset());

beforeEach(async () => {
  fetchMock.clearHistory().removeRoutes();
  SupersetClient.reset();
  // Same retry policy setupClient applies to every request by default.
  SupersetClient.configure({
    protocol: 'http:',
    host: 'localhost',
    csrfToken: 'token',
    fetchRetryOptions: { retries: 3, retryDelay: 0, retryOn: [502, 503, 504] },
  });
  await SupersetClient.init();
});

test.each(['xlsx', 'csv'])(
  '%s export that fails with a network error runs once, not once per retry',
  async resultFormat => {
    fetchMock.post(chartDataUrl, { throws: new TypeError('Failed to fetch') });

    await expect(exportChart({ formData, resultFormat })).rejects.toThrow(
      'Failed to fetch',
    );
    expect(fetchMock.callHistory.calls(chartDataUrl)).toHaveLength(1);
  },
);

test('export that fails with a gateway timeout runs once', async () => {
  fetchMock.post(chartDataUrl, { status: 504, body: 'timeout' });

  await expect(
    exportChart({ formData, resultFormat: 'xlsx' }),
  ).rejects.toMatchObject({ status: 504 });
  expect(fetchMock.callHistory.calls(chartDataUrl)).toHaveLength(1);
});
