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
  getSingleOptionValue,
  isAutoSelectSingleValueEnabled,
} from './autoSelect';
import { SelectFilterOperatorType } from './types';

test('auto-select is in effect only on a Value filter with the setting on', () => {
  expect(
    isAutoSelectSingleValueEnabled('filter_select', {
      autoSelectSingleValue: true,
    }),
  ).toBe(true);
  expect(isAutoSelectSingleValueEnabled('filter_select', {})).toBe(false);
  expect(isAutoSelectSingleValueEnabled('filter_select', undefined)).toBe(
    false,
  );
  expect(
    isAutoSelectSingleValueEnabled('filter_range', {
      autoSelectSingleValue: true,
    }),
  ).toBe(false);
});

test.each([
  ['inverse selection', { inverseSelection: true }],
  ['select first value by default', { defaultToFirstItem: true }],
  [
    'a text-matching operator',
    { operatorType: SelectFilterOperatorType.Contains },
  ],
])('auto-select has no effect with %s', (_label, controlValues) => {
  expect(
    isAutoSelectSingleValueEnabled('filter_select', {
      autoSelectSingleValue: true,
      ...controlValues,
    }),
  ).toBe(false);
});

test('the single option is picked when every row holds the same value', () => {
  expect(getSingleOptionValue([{ rep: 'Value A' }], 'rep')).toEqual([
    'Value A',
  ]);
  expect(
    getSingleOptionValue([{ rep: 'Value A' }, { rep: 'Value A' }], 'rep'),
  ).toEqual(['Value A']);
  expect(getSingleOptionValue([{ region: 7 }], 'region')).toEqual([7]);
});

test.each([
  ['no options', []],
  ['several options', [{ rep: 'Value A' }, { rep: 'Value B' }]],
  ['only a NULL option', [{ rep: null }]],
  ['only a blank option', [{ rep: '  ' }]],
])('nothing is picked with %s', (_label, data) => {
  expect(getSingleOptionValue(data, 'rep')).toBeNull();
});

test.each([null, undefined, '', '  '])(
  'ignores an empty option next to the only non-empty value (%s)',
  empty => {
    expect(
      getSingleOptionValue(
        [{ rep: 'Value A' }, empty === undefined ? {} : { rep: empty }],
        'rep',
      ),
    ).toEqual(['Value A']);
  },
);
