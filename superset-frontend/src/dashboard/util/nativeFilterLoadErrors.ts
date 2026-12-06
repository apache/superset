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

// Native filters whose own query failed. The filter bar shows an error in
// place of such a filter, so its value (e.g. a default) is never applied.
// This lives in component state, not the store, so it is collected here for
// the embedded load tracker, which would otherwise wait on those filters.
// Every change makes a new Set, so readers can compare by reference.
let failedFilterIds: ReadonlySet<string> = new Set();
const listeners = new Set<() => void>();

const update = (next: Set<string>) => {
  failedFilterIds = next;
  listeners.forEach(listener => listener());
};

/** Records that the filter's query failed. */
export const markNativeFilterLoadError = (filterId: string) => {
  if (failedFilterIds.has(filterId)) return;
  update(new Set(failedFilterIds).add(filterId));
};

/** Clears the record, e.g. when the filter is retried or unmounts. */
export const clearNativeFilterLoadError = (filterId: string) => {
  if (!failedFilterIds.has(filterId)) return;
  const next = new Set(failedFilterIds);
  next.delete(filterId);
  update(next);
};

/** Ids of the native filters whose query failed. */
export const getNativeFilterLoadErrors = () => failedFilterIds;

/** Calls `listener` whenever the set changes. Returns unsubscribe. */
export const subscribeNativeFilterLoadErrors = (listener: () => void) => {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};
