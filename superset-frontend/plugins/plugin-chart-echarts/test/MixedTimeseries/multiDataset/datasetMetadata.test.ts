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
import { SupersetClient } from '@superset-ui/core';
import { Dataset } from '@superset-ui/chart-controls';
import {
  datasetMetadataCache,
  fetchDatasetMetadata,
  loadSecondaryDatasetOptions,
} from '../../../src/MixedTimeseries/multiDataset/datasetMetadata';

const dataset = { id: 42, table_name: 'orders' } as Dataset;

beforeEach(() => {
  datasetMetadataCache.clear();
  jest.restoreAllMocks();
});

test('fetchDatasetMetadata returns a cached dataset without calling the API', async () => {
  datasetMetadataCache.set('42__table', dataset);
  const getSpy = jest.spyOn(SupersetClient, 'get');

  await expect(fetchDatasetMetadata('42__table')).resolves.toBe(dataset);
  expect(getSpy).not.toHaveBeenCalled();
});

test('fetchDatasetMetadata loads, caches, and reuses an in-flight request', async () => {
  let resolveRequest: (value: {
    json: { result: { dataset: Dataset } };
  }) => void = () => undefined;
  const pending = new Promise<{ json: { result: { dataset: Dataset } } }>(
    resolve => {
      resolveRequest = resolve;
    },
  );
  const getSpy = jest
    .spyOn(SupersetClient, 'get')
    .mockReturnValue(pending as never);

  const first = fetchDatasetMetadata('7__table');
  const second = fetchDatasetMetadata('7__table');
  expect(getSpy).toHaveBeenCalledTimes(1);
  expect(getSpy).toHaveBeenCalledWith({
    endpoint: '/api/v1/explore/?datasource_id=7&datasource_type=table',
  });

  resolveRequest({ json: { result: { dataset } } });
  await expect(first).resolves.toBe(dataset);
  await expect(second).resolves.toBe(dataset);
  expect(datasetMetadataCache.get('7__table')).toBe(dataset);

  await expect(fetchDatasetMetadata('7__table')).resolves.toBe(dataset);
  expect(getSpy).toHaveBeenCalledTimes(1);
});

test('fetchDatasetMetadata defaults a missing type to table', async () => {
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: { dataset } },
  } as never);

  await expect(fetchDatasetMetadata('9')).resolves.toBe(dataset);
  expect(SupersetClient.get).toHaveBeenCalledWith({
    endpoint: '/api/v1/explore/?datasource_id=9&datasource_type=table',
  });
});

test('fetchDatasetMetadata throws when the explore response has no dataset', async () => {
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: { result: {} },
  } as never);

  await expect(fetchDatasetMetadata('3__table')).rejects.toThrow(
    'No dataset metadata returned for 3__table',
  );
  expect(datasetMetadataCache.has('3__table')).toBe(false);
});

test('loadSecondaryDatasetOptions maps dataset search results', async () => {
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {
      count: 2,
      result: [
        {
          id: 1,
          table_name: 'orders',
          schema: 'public',
          datasource_type: 'table',
        },
        { id: 2, table_name: 'events' },
      ],
    },
  } as never);

  await expect(loadSecondaryDatasetOptions("o'!", 0, 25)).resolves.toEqual({
    data: [
      {
        value: '1__table',
        label: 'orders (public)',
        table_name: 'orders',
      },
      {
        value: '2__table',
        label: 'events',
        table_name: 'events',
      },
    ],
    totalCount: 2,
  });

  const endpoint = (SupersetClient.get as jest.Mock).mock.calls[0][0]
    .endpoint as string;
  expect(endpoint).toContain('/api/v1/dataset/?q=');
  // rison escapes ! and ' in the search term
  expect(decodeURIComponent(endpoint)).toContain("value:'o!'!!'");
});

test('loadSecondaryDatasetOptions tolerates an empty payload', async () => {
  jest.spyOn(SupersetClient, 'get').mockResolvedValue({
    json: {},
  } as never);

  await expect(loadSecondaryDatasetOptions('', 1, 10)).resolves.toEqual({
    data: [],
    totalCount: 0,
  });
});
