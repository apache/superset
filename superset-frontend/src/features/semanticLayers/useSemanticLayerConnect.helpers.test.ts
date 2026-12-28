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
  describeSaveError,
  semanticLayerView,
} from './useSemanticLayerConnect';

const acme = { id: 'acme', name: 'Acme semantic layer', short_name: 'Acme' };

test.each([
  ['type', false, 'picker'],
  ['config', false, 'create'],
  ['connected', false, 'connected'],
  ['type', true, 'edit'],
  ['config', true, 'edit'],
  ['connected', true, 'connected'],
] as const)(
  'step %s with edit mode %s shows the %s view',
  (step, isEditMode, view) => {
    expect(semanticLayerView(step, isEditMode)).toBe(view);
  },
);

test('a save failure with a reason names the provider', () => {
  expect(describeSaveError('bad token', acme, false)).toBe(
    "Couldn't connect to Acme: bad token",
  );
});

test('a save failure without a known provider shows the reason alone', () => {
  expect(describeSaveError('bad token', undefined, true)).toBe('bad token');
});

test('a save failure without a reason says whether it created or updated', () => {
  expect(describeSaveError(undefined, acme, false)).toBe(
    'An error occurred while creating the semantic layer',
  );
  expect(describeSaveError('', acme, true)).toBe(
    'An error occurred while updating the semantic layer',
  );
});
