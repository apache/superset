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

import test from 'node:test';
import assert from 'node:assert/strict';
import { decideSkip } from './generate-if-changed-decision.mjs';

const clean = {
  force: false,
  hasOutputs: true,
  cachedOutputHash: 'abc',
  inputsMatch: true,
  outputsMatch: true,
};

test('skips when inputs and outputs are unchanged', () => {
  assert.deepEqual(decideSkip(clean), { skip: true, reason: null });
});

test('--force regenerates even when everything matches', () => {
  assert.deepEqual(decideSkip({ ...clean, force: true }), {
    skip: false,
    reason: 'forced',
  });
});

test('regenerates when an output is missing', () => {
  assert.deepEqual(
    decideSkip({ ...clean, hasOutputs: false, outputsMatch: false }),
    { skip: false, reason: 'output missing' },
  );
});

test('regenerates once when the cache has no output hash', () => {
  assert.deepEqual(
    decideSkip({ ...clean, cachedOutputHash: undefined, outputsMatch: false }),
    { skip: false, reason: 'no recorded output hash' },
  );
});

test('regenerates when inputs changed', () => {
  assert.deepEqual(decideSkip({ ...clean, inputsMatch: false }), {
    skip: false,
    reason: 'inputs changed',
  });
});

test('regenerates when an output changed since the last run', () => {
  assert.deepEqual(decideSkip({ ...clean, outputsMatch: false }), {
    skip: false,
    reason: 'output changed since last run',
  });
});
