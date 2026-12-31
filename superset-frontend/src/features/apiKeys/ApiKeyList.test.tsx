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
import { render, screen, within } from 'spec/helpers/testing-library';
import { ApiKeyList } from './ApiKeyList';

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

test('shows stored scope counts without promising RBAC-only access', async () => {
  SupersetClient.configure().init();
  fetchMock.get('glob:*/api/v1/security/api_keys/', {
    result: [
      { uuid: '1', name: 'Unscoped', scopes: null },
      {
        uuid: '2',
        name: 'Scoped',
        scopes: 'superset:dashboard:read,superset:chart:write',
      },
    ],
  });

  render(<ApiKeyList />, { useRedux: true });

  const empty = await screen.findByRole('row', { name: /Unscoped/ });
  expect(within(empty).getByText('No scopes')).toBeInTheDocument();
  const scoped = screen.getByRole('row', { name: /Scoped/ });
  expect(within(scoped).getByText('2 MCP scopes')).toBeInTheDocument();
});
