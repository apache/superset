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
import { QueryFormData } from '@superset-ui/core';
import { Dataset } from '@superset-ui/chart-controls';
import { fetchSecondaryDataset } from '../../../src/MixedTimeseries/multiDataset/datasetMetadata';
import { prepareMultiDatasetRequests } from '../../../src/MixedTimeseries/multiDataset/prepare';
import { MultiDatasetValidationError } from '../../../src/MixedTimeseries/multiDataset/types';

jest.mock('../../../src/MixedTimeseries/multiDataset/datasetMetadata', () => ({
  fetchSecondaryDataset: jest.fn(),
  secondaryDatasetCache: new Map(),
}));

const mockedFetch = fetchSecondaryDataset as jest.MockedFunction<
  typeof fetchSecondaryDataset
>;

const datasetA = {
  columns: [
    { column_name: 'ds', is_dttm: true },
    { column_name: 'region', is_dttm: false },
  ],
} as unknown as Dataset;

const datasetB = {
  columns: [
    { column_name: 'order_date', is_dttm: true },
    { column_name: 'country', is_dttm: false },
  ],
  time_grain_sqla: [
    ['P1D', 'Day'],
    ['P1M', 'Month'],
  ],
} as unknown as Dataset;

const formData = (overrides: Record<string, unknown> = {}) =>
  ({
    viz_type: 'mixed_timeseries',
    datasource: '1__table',
    use_secondary_dataset: true,
    datasource_b: '2__table',
    x_axis: 'ds',
    x_axis_b: 'order_date',
    time_grain_sqla: 'P1D',
    ...overrides,
  }) as unknown as QueryFormData;

const errorsOf = async (promise: Promise<unknown>): Promise<string[]> => {
  try {
    await promise;
  } catch (error) {
    expect(error).toBeInstanceOf(MultiDatasetValidationError);
    return (error as MultiDatasetValidationError).errors;
  }
  throw new Error('expected the promise to reject');
};

beforeEach(() => {
  mockedFetch.mockReset();
});

test('returns both stamped requests and Dataset B when every check passes', async () => {
  mockedFetch.mockResolvedValue(datasetB);

  const result = await prepareMultiDatasetRequests(formData(), datasetA);

  expect(mockedFetch).toHaveBeenCalledWith('2__table');
  expect(result.datasetB).toBe(datasetB);
  expect((result.requestA as Record<string, unknown>)._mixed_target).toBe('A');
  expect((result.requestB as Record<string, unknown>)._mixed_target).toBe('B');
});

test('an incomplete configuration is reported without loading Dataset B', async () => {
  const errors = await errorsOf(
    prepareMultiDatasetRequests(formData({ x_axis_b: undefined }), datasetA),
  );

  expect(errors).toEqual(['Select an X-axis for Query B']);
  expect(mockedFetch).not.toHaveBeenCalled();
});

test('a Dataset B that cannot be loaded is reported', async () => {
  mockedFetch.mockRejectedValue(new Error('404'));

  const errors = await errorsOf(
    prepareMultiDatasetRequests(formData(), datasetA),
  );

  expect(errors).toEqual(['Could not load the metadata of Dataset B.']);
});

test('an incompatible X-axis pair is reported', async () => {
  mockedFetch.mockResolvedValue(datasetB);

  const errors = await errorsOf(
    prepareMultiDatasetRequests(formData({ x_axis_b: 'country' }), datasetA),
  );

  expect(errors).toEqual([
    'The X-axis of Query A is temporal but "country" in Dataset B is not.',
  ]);
});

test('a time grain the Dataset B database lacks is reported', async () => {
  mockedFetch.mockResolvedValue(datasetB);

  const errors = await errorsOf(
    prepareMultiDatasetRequests(formData({ time_grain_sqla: 'P1W' }), datasetA),
  );

  expect(errors).toHaveLength(1);
  expect(errors[0]).toContain('does not support the time grain "P1W"');
});

test('compatibility and time grain problems are reported together', async () => {
  mockedFetch.mockResolvedValue(datasetB);

  const errors = await errorsOf(
    prepareMultiDatasetRequests(
      formData({ x_axis_b: 'country', time_grain_sqla: 'P1W' }),
      datasetA,
    ),
  );

  expect(errors).toHaveLength(2);
});

test('without Dataset A metadata only the Dataset B checks run', async () => {
  mockedFetch.mockResolvedValue(datasetB);

  await expect(
    prepareMultiDatasetRequests(formData(), null),
  ).resolves.toBeDefined();

  const errors = await errorsOf(
    prepareMultiDatasetRequests(formData({ x_axis_b: 'nope' }), undefined),
  );
  expect(errors).toEqual(['Column "nope" was not found in Dataset B.']);
});
