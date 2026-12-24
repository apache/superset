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
import {
  assertSecondaryDatasetComplete,
  isIncompleteSecondaryDataset,
  isMultiDatasetMode,
  isSecondaryDatasetConfigured,
  isSecondaryDatasetRequested,
} from '../../../src/MixedTimeseries/multiDataset/mode';
import { MultiDatasetValidationError } from '../../../src/MixedTimeseries/multiDataset/types';

const complete = {
  datasource: '1__table',
  viz_type: 'mixed_timeseries',
  use_secondary_dataset: true,
  datasource_b: '2__table',
} as unknown as QueryFormData;

test('the secondary-dataset switch is the request, Dataset B is the configuration', () => {
  expect(isSecondaryDatasetRequested(complete)).toBe(true);
  expect(isSecondaryDatasetConfigured(complete)).toBe(true);
  expect(isMultiDatasetMode(complete)).toBe(true);
  expect(isIncompleteSecondaryDataset(complete)).toBe(false);
});

test('an enabled switch with no Dataset B is incomplete, not single-dataset', () => {
  const incomplete = {
    ...complete,
    datasource_b: '',
  } as QueryFormData;
  expect(isSecondaryDatasetRequested(incomplete)).toBe(true);
  expect(isMultiDatasetMode(incomplete)).toBe(false);
  expect(isIncompleteSecondaryDataset(incomplete)).toBe(true);
  expect(() => assertSecondaryDatasetComplete(incomplete)).toThrow(
    MultiDatasetValidationError,
  );
  expect(() => assertSecondaryDatasetComplete(incomplete)).toThrow(
    'Select Dataset B',
  );
});
