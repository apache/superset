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
import { MultiDatasetValidationError } from './types';

type LooseFormData = Record<string, unknown>;

function hasDatasourceUid(value: unknown): boolean {
  return typeof value === 'string' && value.length > 0;
}

/** Returns whether the chart is configured to use a second dataset. */
export function isSecondaryDatasetRequested(
  formData: QueryFormData | Record<string, unknown> | null | undefined,
): boolean {
  return Boolean(
    (formData as LooseFormData | null | undefined)?.use_secondary_dataset,
  );
}

/**
 * Returns whether Query B has its own dataset selected.
 */
export function isSecondaryDatasetConfigured(
  formData: QueryFormData | Record<string, unknown> | null | undefined,
): boolean {
  return hasDatasourceUid(
    (formData as LooseFormData | null | undefined)?.datasource_b,
  );
}

/**
 * Returns whether the form data describes a Mixed Timeseries chart whose
 * Query B runs against its own dataset.
 */
export function isMultiDatasetMode(
  formData: QueryFormData | Record<string, unknown>,
): boolean {
  return (
    isSecondaryDatasetRequested(formData) &&
    isSecondaryDatasetConfigured(formData)
  );
}

/**
 * Returns whether the switch is on but Dataset B is missing, which must
 * not fall back to running Query B against Dataset A.
 */
export function isIncompleteSecondaryDataset(
  formData: QueryFormData | Record<string, unknown> | null | undefined,
): boolean {
  return (
    isSecondaryDatasetRequested(formData) &&
    !isSecondaryDatasetConfigured(formData)
  );
}

/** Error raised when Query B is asked to run without a Dataset B. */
export function incompleteSecondaryDatasetError(): MultiDatasetValidationError {
  return new MultiDatasetValidationError([t('Select Dataset B')]);
}

/**
 * Throws when the secondary-dataset switch is on and Dataset B is empty.
 */
export function assertSecondaryDatasetComplete(
  formData: QueryFormData | Record<string, unknown>,
): void {
  if (isIncompleteSecondaryDataset(formData)) {
    throw incompleteSecondaryDatasetError();
  }
}
