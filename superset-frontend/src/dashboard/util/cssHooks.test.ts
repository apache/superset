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
  getCssClassError,
  getCssHookProps,
  getCssIdError,
  normalizeCssHooks,
} from './cssHooks';

test('returns DOM attributes for well-formed names only', () => {
  expect(getCssHookProps({ cssId: 'sales', cssClass: 'a  b-2 _c' })).toEqual({
    id: 'sales',
    className: 'a b-2 _c',
  });
  expect(getCssHookProps({ cssId: '1st', cssClass: 'ok bad;}name' })).toEqual({
    className: 'ok',
  });
  expect(getCssHookProps({ cssId: 5, cssClass: null })).toEqual({});
  expect(getCssHookProps(undefined)).toEqual({});
});

test('stores trimmed names and leaves out empty ones', () => {
  expect(normalizeCssHooks({ cssId: ' sales ', cssClass: ' a  b ' })).toEqual({
    cssId: 'sales',
    cssClass: 'a b',
  });
  expect(normalizeCssHooks({ cssId: '  ', cssClass: '' })).toEqual({});
  expect(normalizeCssHooks({})).toEqual({});
});

test('rejects malformed and duplicate IDs', () => {
  expect(getCssIdError('sales', ['costs'])).toBeUndefined();
  expect(getCssIdError(undefined, [])).toBeUndefined();
  expect(getCssIdError('two words', [])).toMatch(/^Use letters/);
  expect(getCssIdError('1st', [])).toMatch(/^Use letters/);
  expect(getCssIdError('sales', ['sales'])).toBe(
    'This ID is already used on this dashboard.',
  );
});

test('rejects malformed classes', () => {
  expect(getCssClassError('a b-2 _c')).toBeUndefined();
  expect(getCssClassError('')).toBeUndefined();
  expect(getCssClassError('a .b')).toMatch(/^Separate class names/);
});
