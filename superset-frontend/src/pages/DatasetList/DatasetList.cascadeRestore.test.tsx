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
import { act, screen, waitFor } from '@testing-library/react';
import rison from 'rison';
import fetchMock from 'fetch-mock';
import { selectPillOption } from 'spec/helpers/testing-library';
import {
  API_ENDPOINTS,
  mockAdminUser,
  renderDatasetList,
  RisonFilter,
  setupMocks,
} from './DatasetList.testHelpers';

// The cascade-clear rules compare a new filter value with the current Type and
// connection. Those must also hold when the filters come from the URL (Back,
// a shared link), not only after the user picks them in this session.

jest.setTimeout(20000);

const layerReader = {
  ...mockAdminUser,
  roles: {
    Admin: [...mockAdminUser.roles.Admin, ['can_read', 'SemanticLayer']],
  },
};

const lastCombinedFilters = (): RisonFilter[] => {
  const urls = fetchMock.callHistory
    .calls()
    .map(call => call.url)
    .filter(url => /\/api\/v1\/datasource\/\?q=/.test(url));
  const query = new URL(
    urls[urls.length - 1],
    'http://localhost',
  ).searchParams.get('q');
  return (rison.decode(query!) as { filters?: RisonFilter[] }).filters ?? [];
};

beforeEach(() => {
  setupMocks();
  window.featureFlags = { SEMANTIC_LAYERS: true } as never;
  fetchMock.get(API_ENDPOINTS.SEMANTIC_LAYERS, {
    result: [{ uuid: 'layer-uuid-1', name: 'Warehouse layer' }],
    count: 1,
  });
});

afterEach(async () => {
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 0));
  });
  window.featureFlags = {} as never;
  window.history.replaceState({}, '', '/');
  fetchMock.clearHistory().removeRoutes();
  jest.restoreAllMocks();
});

test('picking a semantic-layer connection clears a Type = Physical restored from the URL', async () => {
  renderDatasetList(
    layerReader,
    {},
    {},
    '/?filters=(sql:(label:Physical,value:!t))',
  );
  await screen.findByTestId('search-filter-container');
  await waitFor(() => {
    expect(lastCombinedFilters().map(filter => filter.col)).toContain('sql');
  });

  await selectPillOption('Warehouse layer', 'Data connection');

  await waitFor(() => {
    const cols = lastCombinedFilters().map(filter => filter.col);
    expect(cols).toContain('semantic_layer_uuid');
    expect(cols).not.toContain('sql');
  });
});

test('picking Type = Physical clears a semantic-layer connection restored from the URL', async () => {
  renderDatasetList(
    layerReader,
    {},
    {},
    "/?filters=(database:(label:'Warehouse layer',value:'sl:layer-uuid-1'))",
  );
  await screen.findByTestId('search-filter-container');
  await waitFor(() => {
    expect(lastCombinedFilters().map(filter => filter.col)).toContain(
      'semantic_layer_uuid',
    );
  });

  await selectPillOption('Physical', 'Type');

  await waitFor(() => {
    const cols = lastCombinedFilters().map(filter => filter.col);
    expect(cols).toContain('sql');
    expect(cols).not.toContain('semantic_layer_uuid');
  });
});
