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
import {
  ChartDataResponseResult,
  QueryData,
  QueryFormData,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import type { Dataset } from '@superset-ui/chart-controls';
// Deep imports avoid the package barrel, which eagerly loads every echarts
// plugin and breaks suites that mock @superset-ui/chart-controls incompletely.
import { MixedTimeseriesResponseAdapter } from '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/adapter';
import { MIXED_TARGET_FIELD } from '@superset-ui/plugin-chart-echarts/MixedTimeseries/buildQuery';
import {
  incompleteSecondaryDatasetError,
  isIncompleteSecondaryDataset,
  isMultiDatasetMode,
  isSecondaryDatasetRequested,
} from '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/mode';
import {
  MultiDatasetRequests,
  prepareMultiDatasetRequests,
} from '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/prepare';

export {
  incompleteSecondaryDatasetError,
  isIncompleteSecondaryDataset,
  isMultiDatasetMode,
} from '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/mode';
export {
  prepareMultiDatasetRequests,
  type MultiDatasetRequests,
} from '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/prepare';
export { MultiDatasetValidationError } from '@superset-ui/plugin-chart-echarts/MixedTimeseries/multiDataset/types';

/** Single-dataset chart-data request used for each half of a multi-dataset chart. */
export type ChartDataRequestFn = (
  formData: QueryFormData,
  signal: AbortSignal,
) => Promise<QueryData[]>;

/**
 * Returns whether this form data still needs to be split into two chart-data
 * requests. Target-stamped halves (`_mixed_target`) are already one request.
 */
export function needsMultiDatasetFanOut(formData: QueryFormData): boolean {
  if (!isMultiDatasetMode(formData)) {
    return false;
  }
  const target = (formData as Record<string, unknown>)[MIXED_TARGET_FIELD];
  return target !== 'A' && target !== 'B';
}

/**
 * Split a two-dataset chart into one form data per dataset. Target-stamped
 * halves and single-dataset charts stay as they are. An enabled switch with
 * no Dataset B is refused so Query B cannot run against Dataset A.
 */
export function splitFormDataForQueryContexts(
  formData: QueryFormData,
): QueryFormData[] {
  if (isIncompleteSecondaryDataset(formData)) {
    throw incompleteSecondaryDatasetError();
  }
  if (!needsMultiDatasetFanOut(formData)) {
    return [formData];
  }
  return [
    { ...formData, [MIXED_TARGET_FIELD]: 'A' } as QueryFormData,
    { ...formData, [MIXED_TARGET_FIELD]: 'B' } as QueryFormData,
  ];
}

/**
 * Error shown when a two-dataset chart would otherwise be served from one
 * QueryContext (CSV/XLSX download, SQL Lab). Those paths cannot include both
 * datasets, so they refuse instead of returning Query A only.
 */
export function getTwoDatasetSingleResultError(
  formData: QueryFormData | Record<string, unknown> | null | undefined,
): string | undefined {
  if (!formData) {
    return undefined;
  }
  if (isIncompleteSecondaryDataset(formData)) {
    return t('Select Dataset B');
  }
  if (!isMultiDatasetMode(formData as QueryFormData)) {
    return undefined;
  }
  return t(
    'This chart uses two datasets and cannot be served as a single result. Query A and Query B run against different datasets.',
  );
}

/** Keys used when a time-range check inspects both halves of a two-dataset chart. */
export function chartRangesKeysForFormData(
  key: string,
  formData: QueryFormData | Record<string, unknown>,
): string[] {
  return needsMultiDatasetFanOut(formData as QueryFormData)
    ? [`${key}:A`, `${key}:B`]
    : [key];
}

export { isSecondaryDatasetRequested };

/**
 * Splits a multi-dataset Mixed Timeseries chart into two chart-data requests
 * (one per dataset), then combines and applies the optional formula.
 *
 * Lives next to the shared chart-data request helper so Explore, dashboards,
 * and any other caller of that helper get the same split — rather than only
 * the Explore-specific thunk.
 */
export async function requestMultiDatasetChartData({
  formData,
  datasetA,
  preparedRequests,
  requestOne,
  signal,
}: {
  formData: QueryFormData;
  datasetA?: Pick<Dataset, 'columns'> | null;
  /** When the caller already validated, reuse that split instead of preparing again. */
  preparedRequests?: MultiDatasetRequests;
  requestOne: ChartDataRequestFn;
  signal?: AbortSignal;
}): Promise<QueryData[]> {
  const { requestA, requestB } =
    preparedRequests ?? (await prepareMultiDatasetRequests(formData, datasetA));

  // Both halves share one signal that follows the caller's controller (Stop /
  // superseded run). Do not abort the sibling when one side fails: that would
  // replace a real backend error with AbortError. Promise.all already rejects
  // on the first failure; a user Stop still aborts both via `signal`.
  const pairController = new AbortController();
  const abortPair = () => pairController.abort();
  let pairFailure: unknown;
  const isPairAbortError = (error: unknown): boolean =>
    !!error &&
    typeof error === 'object' &&
    ((error as { name?: string }).name === 'AbortError' ||
      (error as { statusText?: string }).statusText === 'abort');
  const handlePairRequestError = (error: unknown): Promise<QueryData[]> => {
    if (isPairAbortError(error)) {
      if (pairFailure !== undefined) {
        return Promise.reject(pairFailure);
      }
      return Promise.reject(error);
    }
    if (pairFailure === undefined) {
      pairFailure = error;
    }
    return Promise.reject(error);
  };

  if (signal?.aborted) {
    abortPair();
  } else if (signal) {
    signal.addEventListener('abort', abortPair, { once: true });
  }

  try {
    const [responseA, responseB] = await Promise.all([
      requestOne(requestA, pairController.signal).catch(handlePairRequestError),
      requestOne(requestB, pairController.signal).catch(handlePairRequestError),
    ]);
    const adapter = new MixedTimeseriesResponseAdapter(formData);
    return adapter.applyFormula(
      adapter.combineResponses(
        responseA as ChartDataResponseResult[],
        responseB as ChartDataResponseResult[],
      ),
    );
  } finally {
    signal?.removeEventListener('abort', abortPair);
  }
}
