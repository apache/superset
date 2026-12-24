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
import { t } from '@apache-superset/core/translation';
import { QueryFormData } from '@superset-ui/core';
import { Dataset } from '@superset-ui/chart-controls';
import { checkCompatibility, checkTimeGrainSupport } from './compatibility';
import { fetchDatasetMetadata } from './datasetMetadata';
import { filterExtraFormDataForDatasetB } from './filterExtraFormData';
import { MixedTimeseriesRequestPlanner } from './planner';
import { MultiDatasetValidationError } from './types';

/** The two single-dataset requests of a multi-dataset chart. */
export interface MultiDatasetRequests {
  /** Form data for Query A against Dataset A. */
  requestA: QueryFormData;
  /** Form data for Query B against Dataset B. */
  requestB: QueryFormData;
  /** Dataset B's metadata, as used by the checks. */
  datasetB: Dataset;
}

/**
 * Runs every check that can be done before a request is sent, and returns the
 * two requests when they all pass.
 *
 * 1. The configuration is complete (`planner.validate`).
 * 2. Dataset A and B metadata are loaded, using the caller's Dataset A
 *    metadata when available and the explore API as a fallback.
 * 3. The two X-axes can be combined and Dataset B's database supports the
 *    time grain (`checkCompatibility`, `checkTimeGrainSupport`).
 *
 * `datasetA` is Dataset A's metadata when the caller has it. When it is absent,
 * the same cached loader used for Dataset B retrieves it before validation.
 *
 * @throws MultiDatasetValidationError listing every problem found
 */
export async function prepareMultiDatasetRequests(
  formData: QueryFormData,
  datasetA?: Pick<Dataset, 'columns'> | null,
): Promise<MultiDatasetRequests> {
  const planner = new MixedTimeseriesRequestPlanner(formData);
  planner.validate();

  const data = formData as Record<string, unknown>;
  let resolvedDatasetA = datasetA;
  if (!resolvedDatasetA) {
    try {
      resolvedDatasetA = await fetchDatasetMetadata(data.datasource as string);
    } catch {
      throw new MultiDatasetValidationError([
        t('Could not load the metadata of Dataset A.'),
      ]);
    }
  }

  let datasetB: Dataset;
  try {
    datasetB = await fetchDatasetMetadata(data.datasource_b as string);
  } catch {
    throw new MultiDatasetValidationError([
      t('Could not load the metadata of Dataset B.'),
    ]);
  }

  const errors = [
    ...checkCompatibility(resolvedDatasetA, datasetB, formData),
    ...checkTimeGrainSupport(datasetB, data.time_grain_sqla),
  ];
  if (errors.length > 0) {
    throw new MultiDatasetValidationError(errors);
  }

  return {
    requestA: planner.buildRequestA(),
    // Dashboard extra_form_data is authored against Dataset A. Keep only the
    // filters whose columns exist on Dataset B so a missing column cannot fail
    // Query B and take the whole chart down.
    requestB: filterExtraFormDataForDatasetB(planner.buildRequestB(), datasetB),
    datasetB,
  };
}
