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

/**
 * Decides whether a sequential generator can be skipped.
 *
 * Pure so the outcomes can be tested without running a generator. The reason
 * strings are what the wrapper prints next to "regenerating...".
 *
 * @param {object} state
 * @param {boolean} state.force - `--force` was passed
 * @param {boolean} state.hasOutputs - every declared output exists
 * @param {string|undefined} state.cachedOutputHash - recorded hash of the
 *   `verifyContent` files; absent in older (bare string) cache entries
 * @param {boolean} state.inputsMatch - input hash equals the cached one
 * @param {boolean} state.outputsMatch - outputs exist and their content hash
 *   equals the recorded one
 * @returns {{skip: boolean, reason: string|null}} `reason` is null on a skip
 */
export function decideSkip({
  force,
  hasOutputs,
  cachedOutputHash,
  inputsMatch,
  outputsMatch,
}) {
  if (!force && inputsMatch && outputsMatch) {
    return { skip: true, reason: null };
  }
  const reason = force
    ? 'forced'
    : !hasOutputs
      ? 'output missing'
      : !cachedOutputHash
        ? 'no recorded output hash'
        : !inputsMatch
          ? 'inputs changed'
          : 'output changed since last run';
  return { skip: false, reason };
}
