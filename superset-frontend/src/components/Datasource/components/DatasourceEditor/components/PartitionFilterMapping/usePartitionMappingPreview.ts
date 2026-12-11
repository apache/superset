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
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  SupersetClient,
  getClientErrorObject,
  selectClientErrorMessage,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { useDebounceValue } from 'src/hooks/useDebounceValue';
import type { PartitionMappingPreview } from './types';
import { transformCanPreview } from './utils';

interface PreviewRequest {
  datasetId?: number;
  mappedColumn: string;
  partitionColumn: string;
  valueTransform: string;
  sampleValues: string[];
  operator: string;
  /**
   * Preview a time range from `sampleValues[0]` to this instead of one
   * operator: one request resolves both bounds the way a chart's time range
   * does.
   */
  rangeEnd?: string;
  isMonotonic: boolean;
  /**
   * Whether both mapped and partition column exist in the *saved* dataset.
   *
   * The endpoint belongs to the saved dataset and resolves these names against
   * its persisted columns, while the editor validates against its unsaved
   * state. Mapping onto a column that has only been synced from source, not
   * saved, therefore had the editor accept it while the preview reported that
   * the column does not exist -- a valid candidate shown as broken.
   */
  columnsAreSaved: boolean;
  /** Skip entirely when the section isn't showing a mapping. */
  enabled: boolean;
}

/** How long a rate-limited example waits before asking again. */
const RATE_LIMIT_RETRY_MS = 15000;

/**
 * Preview the predicate a transform would emit, debounced.
 *
 * The endpoint fires a real warehouse query, so the transform is debounced
 * before it leaves the browser, and a transform that cannot work is not sent at
 * all. Neither is a guard -- the server keeps a per-user, per-dataset budget of
 * its own, and remains the authority on whether a transform is usable. The
 * point is that a half-written transform should not spend that budget and leave
 * none for the finished one.
 */
export function usePartitionMappingPreview({
  datasetId,
  mappedColumn,
  partitionColumn,
  valueTransform,
  sampleValues,
  operator,
  rangeEnd,
  isMonotonic,
  enabled,
  columnsAreSaved,
}: PreviewRequest) {
  const [preview, setPreview] = useState<PartitionMappingPreview | null>(null);
  const [loading, setLoading] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  // Over the per-user budget. The last example stays up, and the request is
  // asked again on its own once the window has had time to move on.
  const [rateLimited, setRateLimited] = useState(false);
  const [retryCount, setRetryCount] = useState(0);
  // Which request the displayed state belongs to. `AbortController` alone is
  // not enough: aborting settles nothing, so a handler still runs and has to
  // ask whether it is still the current one. See the effect below.
  const latestRequest = useRef(0);

  const debouncedTransform = useDebounceValue(valueTransform, 500);
  // `sampleValues` is a fresh array on every render, so depending on it
  // directly would refire the effect -- and spend the preview budget -- on
  // every keystroke elsewhere in the row. Depend on its serialized form and
  // hand the effect a value whose identity tracks that same key.
  const sampleKey = JSON.stringify(sampleValues);
  const samples = useMemo<string[]>(() => JSON.parse(sampleKey), [sampleKey]);

  useEffect(() => {
    const transform = debouncedTransform?.trim();
    // Claimed before the early return as well, so a request already in flight
    // cannot come back and overwrite what this run decided.
    latestRequest.current += 1;
    const requestId = latestRequest.current;
    setRequestError(null);
    setRateLimited(false);

    if (
      enabled &&
      datasetId &&
      mappedColumn &&
      !columnsAreSaved &&
      transformCanPreview(transform, mappedColumn, partitionColumn)
    ) {
      // Answered without asking: the endpoint would resolve these names
      // against the saved dataset and report a column that does not exist
      // there yet. Said plainly rather than guessed at -- sending the
      // candidate columns instead would have the probe build SQL from
      // whatever the client claims their types are.
      setPreview({
        valid: false,
        reason: 'unsaved',
        error: t(
          'Save the dataset to preview this mapping. The preview runs against the saved columns, and this mapping uses one that has not been saved yet.',
        ),
      });
      setLoading(false);
      return undefined;
    }

    if (
      !enabled ||
      !datasetId ||
      !mappedColumn ||
      !columnsAreSaved ||
      !transformCanPreview(transform, mappedColumn, partitionColumn)
    ) {
      setPreview(null);
      // The spinner belongs to a request this run has just superseded. Its own
      // handlers see the abort and stop short of clearing it, so clearing it
      // here is the only thing that does -- otherwise clearing the transform
      // mid-flight left the panel spinning for good.
      setLoading(false);
      return undefined;
    }

    const controller = new AbortController();
    // The previous answer stays on screen, dimmed, until this one lands: a
    // spinner in its place makes the example jump on every keystroke.
    setLoading(true);

    SupersetClient.post({
      endpoint: `/api/v1/dataset/${datasetId}/partition_mapping/preview/`,
      jsonPayload: {
        mapped_column: mappedColumn,
        // The candidate, not the saved one: the owner is previewing a mapping
        // they have not committed yet.
        partition_column: partitionColumn,
        value_transform: transform,
        sample_values: samples,
        operator,
        is_monotonic: isMonotonic,
        ...(rangeEnd ? { range_end: rangeEnd } : {}),
      },
      signal: controller.signal,
    })
      .then(({ json }) => {
        // This hits a live warehouse query, so responses can arrive out of
        // order. Without this an older one overwrites the current preview and
        // reports "Valid" for a transform the input no longer holds.
        if (requestId !== latestRequest.current) {
          return;
        }
        setPreview(json.result as PartitionMappingPreview);
      })
      .catch(async error => {
        if (requestId !== latestRequest.current) {
          return;
        }
        const clientError = await getClientErrorObject(error);
        // Asked again: normalizing the error reads the response body, so a
        // newer request can resolve while this one is still in that await, and
        // writing then put a stale error over a current valid preview -- the
        // panel reporting a failure for the transform the box no longer holds.
        if (requestId !== latestRequest.current) {
          return;
        }
        if (clientError.status === 429) {
          setRateLimited(true);
          return;
        }
        setPreview(null);
        setRequestError(
          selectClientErrorMessage(
            clientError,
            t('The example could not be loaded. Try again.'),
          ),
        );
      })
      .finally(() => {
        if (requestId === latestRequest.current) {
          setLoading(false);
        }
      });

    return () => controller.abort();
  }, [
    datasetId,
    mappedColumn,
    partitionColumn,
    debouncedTransform,
    samples,
    operator,
    rangeEnd,
    isMonotonic,
    enabled,
    columnsAreSaved,
    retryCount,
  ]);

  useEffect(() => {
    if (!rateLimited) {
      return undefined;
    }
    const timer = setTimeout(
      () => setRetryCount(count => count + 1),
      RATE_LIMIT_RETRY_MS,
    );
    return () => clearTimeout(timer);
  }, [rateLimited]);

  return {
    preview,
    loading,
    requestError,
    rateLimited,
    retry: () => setRetryCount(count => count + 1),
  };
}
